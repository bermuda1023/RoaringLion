"""Exposure Eclipse live weather, NHC GIS, ATCF spaghetti, SST, JMA, GTWO, NWM,
wildfire climatology, and constrained-shape TIV API routes.

Mounted alongside `routes_exposure.py` in `app/main.py`.
All external feeds degrade cleanly to empty layers when upstream providers are
unreachable — never inventing tracks, advisories, or TIV.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from app.exposure.atcf_adecks import (
    fetch_model_tracks,
    fetch_official_fixes,
    list_available_cycles,
)
from app.exposure.ensemble_envelope import EnsembleEnvelope, build_envelope
from app.exposure.ensemble_risk import (
    ATLANTIC_COASTAL_STATES,
    DEFAULT_STRIKE_THRESHOLD_NM,
    compute_ensemble_risk,
)
from app.exposure.jma_typhoon import (
    JmaStorm,
    fetch_active_typhoons,
    fetch_typhoon,
    is_jma_id,
)
from app.exposure.marine_obs import buoys_in_bbox, land_stations_in_bbox
from app.exposure.nhc_gis import (
    NHCForecastFix,
    fetch_forecast_track,
    fetch_peak_surge,
    fetch_prior_forecast_tracks,
    fetch_track_cone,
    fetch_wind_radii,
)
from app.exposure.nhc_gtwo import GTWO_BASINS, fetch_gtwo
from app.exposure.nhc_watch_warn import split_watches_warnings
from app.exposure.nwm_inundation import (
    InundationUnavailable,
    NWM_ATTRIBUTION,
    NWM_ATTRIBUTION_URL,
    fetch_inundation,
)
from app.exposure.overlays import load_hazard_grid
from app.exposure.recon import fetch_active_nhc_storms, fetch_live_recon
from app.exposure.sea_surface_temp import sst_field
from app.exposure.shape_tiv import MAX_SHAPE_AREA_DEG2, count_tiv_in_shapes
from app.exposure.weather_alerts import AlertFeedUnavailable, fetch_active_alerts
from app.exposure.wind_field_map import (
    FIXED_STEP_DEG,
    WindGridCell,
    WindObs,
    advect_recon_obs,
    regrid_with_recon,
    wind_field_grid,
)
from app.exposure.wind_diff import (
    DIFF_KINDS,
    WindDiffCell,
    choose_ec_gfs_step,
    diff_step_deg,
    ecmwf_minus_gfs,
    obs_minus_model,
)
from app.exposure.wind_forecast import (
    ModelWindGrid,
    daily_forecast,
    fetch_model_shear_grid,
    fetch_model_wind_grid,
    point_forecast,
)
from app.models.common import CamelModel
from app.services.contracts import ContractStore


def _parse_bbox(raw: str) -> tuple[float, float, float, float]:
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=422, detail="bbox must be 'west,south,east,north'")
    try:
        west, south, east, north = (float(p) for p in parts)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="bbox values must be numbers") from exc
    if east <= west or north <= south:
        raise HTTPException(status_code=422, detail="bbox must satisfy west < east and south < north")
    return (west, south, east, north)


def _wind_grid_wire(grid: ModelWindGrid) -> dict[str, Any]:
    return {
        "model": grid.model,
        "stepDeg": grid.step_deg,
        "validTimeUtc": grid.valid_time_utc,
        "rateLimited": grid.rate_limited,
        "cells": [{"lat": c.lat, "lon": c.lon} for c in grid.cells],
        "frames": [
            {
                "hour": f.hour,
                "validTimeUtc": f.valid_time_utc,
                "windKt": f.wind_kt,
                "windDirDeg": f.wind_dir_deg,
            }
            for f in grid.frames
        ],
    }


def _wind_cells_wire(cells: list[WindGridCell]) -> list[dict[str, Any]]:
    return [
        {
            "lat": c.lat,
            "lon": c.lon,
            "windKt": c.wind_kt,
            "windDirDeg": c.wind_dir_deg,
            "sources": c.sources,
            "confidence": c.confidence,
            "nearestObsKm": c.nearest_obs_km,
            "distScore": c.dist_score,
            "countScore": c.count_score,
            "agreementScore": c.agreement_score,
            "contributorSpreadKt": c.contributor_spread_kt,
        }
        for c in cells
    ]


def _wind_diff_wire(cells: list[WindDiffCell]) -> list[dict[str, Any]]:
    return [
        {
            "lat": c.lat,
            "lon": c.lon,
            "windKt": c.wind_kt,
            "windDirDeg": c.wind_dir_deg,
            "sources": c.sources,
            "confidence": c.confidence,
            "nearestObsKm": c.nearest_obs_km,
            "distScore": c.dist_score,
            "countScore": c.count_score,
            "agreementScore": c.agreement_score,
            "contributorSpreadKt": c.contributor_spread_kt,
            "obsKt": c.obs_kt,
            "modelKt": c.model_kt,
            "gfsKt": c.gfs_kt,
            "ecmwfKt": c.ecmwf_kt,
        }
        for c in cells
    ]


def _wind_obs_wire(obs: list[WindObs]) -> list[dict[str, Any]]:
    return [
        {
            "lat": o.lat,
            "lon": o.lon,
            "windKt": o.wind_kt,
            "windDirDeg": o.wind_dir_deg,
            "source": o.source,
            "stationId": o.station_id,
            "observedAt": o.observed_at,
            "weight": o.weight,
        }
        for o in obs
    ]


def _envelope_wire(env: EnsembleEnvelope | None) -> dict[str, Any] | None:
    if env is None:
        return None
    return {
        "membersUsed": env.members_used,
        "ring": [[lon, lat] for lon, lat in env.ring],
        "anchorHulls": {
            str(h): [{"hoursOut": p.hours_out, "lat": p.lat, "lon": p.lon} for p in pts]
            for h, pts in env.anchor_hulls.items()
        },
    }


def _jma_bundle_wire(storm: JmaStorm) -> dict[str, Any]:
    s = storm.summary
    return {
        "storm": {
            "stormId": s.storm_id,
            "name": s.name,
            "nameJp": s.name_jp,
            "year": s.year,
            "classification": s.classification,
            "intensityKt": s.intensity_kt,
            "pressureMb": s.pressure_mb,
            "lat": s.lat,
            "lon": s.lon,
            "isLive": True,
            "agency": "JMA",
            "label": s.label,
        },
        "bbox": list(storm.bbox),
        "jma": {
            "issuedAt": storm.issued_at,
            "typhoonNumber": storm.typhoon_number,
            "categoryJp": storm.category_jp,
            "intensity": storm.intensity,
            "windMs": storm.wind_ms,
            "gustMs": storm.gust_ms,
            "gustKt": storm.gust_kt,
            "galeRanges": storm.gale_ranges,
            "stormRanges": storm.storm_ranges,
            "note": storm.note,
            "observed": [[lon, lat] for lat, lon in storm.observed],
            "fixes": [
                {
                    "hoursOut": f.hours_out,
                    "validTime": f.valid_time,
                    "lat": f.lat,
                    "lon": f.lon,
                    "windKt": f.wind_kt,
                    "windMs": f.wind_ms,
                    "pressureMb": f.pressure_mb,
                    "categoryEn": f.category_en,
                    "categoryJp": f.category_jp,
                    "intensity": f.intensity,
                }
                for f in storm.forecast
            ],
            "circles": [
                {
                    "kind": c.kind,
                    "hoursOut": c.hours_out,
                    "label": c.label,
                    "centerLon": c.center_lon,
                    "centerLat": c.center_lat,
                    "radiusM": c.radius_m,
                    "ring": c.ring,
                }
                for c in storm.circles
            ],
            "paths": [
                {"kind": p.kind, "hoursOut": p.hours_out, "coordinates": p.coordinates}
                for p in storm.paths
            ],
        },
        "forecastTrack": [
            {
                "lat": f.lat,
                "lon": f.lon,
                "windKt": f.wind_kt or 0,
                "hoursOut": f.hours_out,
                "validTime": f.valid_time,
            }
            for f in storm.forecast
        ],
        "priorTracks": [],
        "cone": [],
        "windRadii": [],
        "peakSurge": [],
        "watchesWarnings": [],
        "alerts": [],
        "buoys": [],
        "landStations": [],
        "sst": [],
        "sstSource": "unavailable",
        "windMap": [],
        "windMapMeta": {"stepDeg": FIXED_STEP_DEG, "obsCount": 0},
        "windObs": [],
        "notes": [storm.note],
    }


class ShapeTivItemIn(CamelModel):
    label: str | None = None
    geometry: dict[str, Any]


class ShapeTivRequest(CamelModel):
    geometries: list[dict[str, Any]] = Field(default_factory=list)
    items: list[ShapeTivItemIn] = Field(default_factory=list)
    statuses: list[str] | None = None
    max_area_deg2: float = Field(default=MAX_SHAPE_AREA_DEG2, gt=0.0, le=MAX_SHAPE_AREA_DEG2)
    peril: str | None = None


def _init_utc(yyyymmddhh: str) -> datetime | None:
    try:
        return datetime.strptime(yyyymmddhh, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# NHC KMZ "Valid at" clocks are local civil time, not ISO. Offsets are the
# abbreviations NHC prints on the advisory (EDT, AST, ...).
_TZ_HOURS = {
    "EST": -5, "EDT": -4,
    "CST": -6, "CDT": -5,
    "MST": -7, "MDT": -6,
    "PST": -8, "PDT": -7,
    "AST": -4, "ADT": -3,
    "AKST": -9, "AKDT": -8,
    "HST": -10, "CHST": 10,
    "UTC": 0, "GMT": 0, "Z": 0,
}
# NHC / ATCF id: two basin letters, two-digit storm number, four-digit year (AL092022).
# JMA id: TC and a short run of digits (TC2501). ASCII only, bounded length.
_STORM_ID_RE = re.compile(r"[A-Z]{2}[0-9]{6}|TC[0-9]{1,8}")


def _require_storm_id(storm_id: str) -> str:
    """Upper-cased storm id when it is an NHC or JMA id. Anything else is refused before any outbound call."""
    sid = (storm_id or "").strip().upper()
    if not _STORM_ID_RE.fullmatch(sid):
        raise HTTPException(
            status_code=422,
            detail="Storm id must be an NHC id such as AL092022 or a JMA id such as TC2501.",
        )
    return sid


_NHC_CLOCK_RE = re.compile(
    r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\s+([A-Z]{1,4})\s+"
    r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?"
    r"([A-Za-z]{3})\s+(\d{1,2})\s+(\d{4})",
    re.IGNORECASE,
)
_NAME_DROP = ("HURRICANE", "TROPICAL", "STORM", "CYCLONE", "REPLAY", "INVEST", "DEPRESSION")


def _parse_nhc_clock(raw: str) -> datetime | None:
    """UTC instant from an ISO timestamp or an NHC KMZ local clock string."""
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) >= 16 and text[:4].isdigit() and "T" in text[:20]:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).replace(tzinfo=timezone.utc)
    match = _NHC_CLOCK_RE.search(text)
    if match is None:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    ampm = match.group(3).upper()
    tz_name = match.group(4).upper()
    if tz_name not in _TZ_HOURS or not 1 <= hour <= 12 or minute > 59:
        return None
    if ampm == "PM" and hour != 12:
        hour += 12
    elif ampm == "AM" and hour == 12:
        hour = 0
    try:
        local = datetime.strptime(
            f"{match.group(7)} {match.group(5).title()} {int(match.group(6))} {hour:02d} {minute:02d}",
            "%Y %b %d %H %M",
        )
    except ValueError:
        return None
    return (local - timedelta(hours=_TZ_HOURS[tz_name])).replace(tzinfo=timezone.utc)


def _forecast_advisory_anchor(forecast: list[NHCForecastFix]) -> datetime | None:
    """Advisory time the KMZ track belongs to. Never an a-deck cycle."""
    hour0: datetime | None = None
    fallback: datetime | None = None
    for fix in forecast:
        when = _parse_nhc_clock(fix.valid_time)
        if when is None:
            continue
        if int(fix.hours_out) == 0:
            hour0 = when
            break
        derived = when - timedelta(hours=int(fix.hours_out))
        if fallback is None:
            fallback = derived
    return hour0 or fallback


def motion_centers(
    official: list[Any],
    forecast: list[NHCForecastFix] | None = None,
) -> list[tuple[str, float, float]]:
    """Absolute center positions from official a-deck fixes and the NHC forecast track.

    Official fixes keep their own cycle time. Forecast hours are anchored to the
    KMZ advisory clock, not a newer CARQ cycle. A local "Valid at" string is
    enough when the a-deck is down. Recon advection slides SFMR samples with
    this history.
    """
    pts: dict[str, tuple[str, float, float]] = {}
    for fix in official or []:
        base = _init_utc(str(getattr(fix, "init_cycle", "") or ""))
        if base is None:
            continue
        when = base + timedelta(hours=int(fix.hours_out))
        iso = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        pts[iso] = (iso, float(fix.lat), float(fix.lon))
    track = list(forecast or [])
    anchor = _forecast_advisory_anchor(track)
    if anchor is not None:
        for fix in track:
            when = _parse_nhc_clock(fix.valid_time)
            if when is None:
                when = anchor + timedelta(hours=int(fix.hours_out))
            iso = when.strftime("%Y-%m-%dT%H:%M:%SZ")
            pts.setdefault(iso, (iso, float(fix.lat), float(fix.lon)))
    return [pts[key] for key in sorted(pts)]


def centers_for_storm(storm_id: str) -> list[tuple[str, float, float]]:
    """Official fixes plus the NHC forecast track for one storm. Empty when the feed is down."""
    sid = (storm_id or "").strip().upper()
    if not sid or is_jma_id(sid):
        return []
    try:
        official = fetch_official_fixes(sid)
    except Exception:
        official = []
    try:
        forecast = fetch_forecast_track(
            f"https://www.nhc.noaa.gov/storm_graphics/api/{sid}_TRACK_latest.kmz"
        )
    except Exception:
        forecast = []
    return motion_centers(official, forecast)


def _storm_name_key(raw: str) -> str:
    text = re.sub(r"\(.*?\)", " ", (raw or "").upper())
    text = re.sub(r"[^A-Z0-9 ]", " ", text)
    for word in _NAME_DROP:
        text = text.replace(word, " ")
    return " ".join(text.split())


def _match_storm_id(fix: dict[str, Any], storms: list[dict[str, Any]]) -> str:
    """Storm the aircraft actually flew, not whichever cyclone is listed first."""
    flown = _storm_name_key(str(fix.get("stormName") or ""))
    flown_tokens = set(flown.split())
    named = [s for s in storms if str(s.get("stormId") or "").strip()]
    if flown_tokens:
        for storm in named:
            label_tokens = set(_storm_name_key(str(storm.get("name") or "")).split())
            if label_tokens and (
                label_tokens == flown_tokens
                or label_tokens <= flown_tokens
                or flown_tokens <= label_tokens
            ):
                return str(storm["stormId"]).strip().upper()
    elif len(named) == 1:
        return str(named[0]["stormId"]).strip().upper()
    lat, lon = fix.get("lat"), fix.get("lon")
    if lat is None or lon is None:
        return ""
    ranked: list[tuple[float, str]] = []
    for storm in named:
        slat, slon = storm.get("lat"), storm.get("lon")
        if slat is None or slon is None:
            continue
        dist = (float(lat) - float(slat)) ** 2 + (float(lon) - float(slon)) ** 2
        ranked.append((dist, str(storm["stormId"]).strip().upper()))
    ranked.sort()
    if not ranked:
        return ""
    if len(ranked) == 1 or ranked[0][0] * 4 < ranked[1][0]:
        return ranked[0][1]
    return ""


def _active_storms(recon: dict[str, Any]) -> list[dict[str, Any]]:
    rows = list(recon.get("activeStorms") or [])
    if rows:
        return rows
    try:
        return list(fetch_active_nhc_storms())
    except Exception:
        return []


def advect_live_recon(recon: dict[str, Any], now: datetime) -> list[WindObs]:
    """Slide each SFMR fix with the center track of the storm that was flown."""
    storms = _active_storms(recon)
    groups: dict[str, list[tuple[float, float, float, float | None, str, str]]] = {}
    for fx in recon.get("fixes") or []:
        if fx.get("lat") is None or fx.get("lon") is None or fx.get("surfaceKt") is None:
            continue
        sample = (
            float(fx["lat"]),
            float(fx["lon"]),
            float(fx["surfaceKt"]),
            float(fx["flDirDeg"]) if fx.get("flDirDeg") is not None else None,
            str(fx.get("observedAt") or ""),
            str(fx.get("aircraft") or "RECON"),
        )
        groups.setdefault(_match_storm_id(fx, storms), []).append(sample)
    out: list[WindObs] = []
    cached: dict[str, list[tuple[str, float, float]]] = {}
    for sid, samples in groups.items():
        centers: list[tuple[str, float, float]] = []
        if sid:
            if sid not in cached:
                cached[sid] = centers_for_storm(sid)
            centers = cached[sid]
        out.extend(advect_recon_obs(samples, centers, now))
    return out


def create_live_weather_router(
    *,
    contract_store: ContractStore,
    get_linked_edm_map: Callable[[], dict[str, tuple[str, str]]] | None = None,
) -> APIRouter:
    router = APIRouter(tags=["live-weather"])

    def _edm_map() -> dict[str, tuple[str, str]]:
        return get_linked_edm_map() if get_linked_edm_map else {}

    # ── NWP Wind Grids, 850-200 hPa Shear, Point & Daily Forecasts ──

    @router.get("/api/live/wind-model-grid")
    def get_wind_model_grid(
        bbox: str = Query(..., description="west,south,east,north"),
        model: str = Query(default="gfs", description="gfs | ecmwf"),
        step_deg: float | None = Query(default=None, alias="stepDeg", ge=0.25, le=2.0),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        m = model.strip().lower()
        if m not in {"gfs", "ecmwf"}:
            raise HTTPException(status_code=422, detail="model must be 'gfs' or 'ecmwf'")
        grid = fetch_model_wind_grid(
            west, south, east, north, m, step_deg=step_deg, refresh=refresh,
        )
        return _wind_grid_wire(grid)

    @router.get("/api/live/wind-shear-grid")
    def get_wind_shear_grid(
        bbox: str = Query(..., description="west,south,east,north"),
        model: str = Query(default="gfs", description="gfs | ecmwf"),
        step_deg: float | None = Query(default=None, alias="stepDeg", ge=0.25, le=2.0),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        m = model.strip().lower()
        if m not in {"gfs", "ecmwf"}:
            raise HTTPException(status_code=422, detail="model must be 'gfs' or 'ecmwf'")
        grid = fetch_model_shear_grid(
            west, south, east, north, m, step_deg=step_deg, refresh=refresh,
        )
        return _wind_grid_wire(grid)

    @router.get("/api/live/wind-forecast")
    def get_wind_forecast_point(
        lat: float = Query(..., ge=-90.0, le=90.0),
        lon: float = Query(..., ge=-180.0, le=180.0),
    ) -> dict[str, Any]:
        pf = point_forecast(lat, lon)
        return {
            "lat": pf.lat,
            "lon": pf.lon,
            "fetchedAtUtc": pf.fetched_at_utc,
            "forecasts": [
                {
                    "model": f.model,
                    "validTimeUtc": f.valid_time_utc,
                    "windKt": f.wind_kt,
                    "windDirDeg": f.wind_dir_deg,
                    "windGustKt": f.wind_gust_kt,
                }
                for f in pf.forecasts
            ],
        }

    @router.get("/api/live/daily-forecast")
    def get_daily_forecast_point(
        lat: float = Query(..., ge=-90.0, le=90.0),
        lon: float = Query(..., ge=-180.0, le=180.0),
    ) -> dict[str, Any]:
        df = daily_forecast(lat, lon)
        return {
            "lat": df.lat,
            "lon": df.lon,
            "timezone": df.timezone,
            "fetchedAtUtc": df.fetched_at_utc,
            "models": [
                {
                    "model": m.model,
                    "days": [
                        {
                            "date": d.date,
                            "weatherCode": d.weather_code,
                            "tempMaxF": d.temp_max_f,
                            "tempMinF": d.temp_min_f,
                            "precipIn": d.precip_in,
                            "windMaxKt": d.wind_max_kt,
                            "gustMaxKt": d.gust_max_kt,
                            "windDirDeg": d.wind_dir_deg,
                        }
                        for d in m.days
                    ],
                }
                for m in df.models
            ],
        }

    # ── Observed IDW Wind Field, NDBC Buoys, NWS METAR/ASOS Stations ──

    @router.get("/api/live/wind-field")
    def get_observed_wind_field(
        bbox: str = Query(..., description="west,south,east,north"),
        include_recon: bool = Query(default=True, alias="includeRecon"),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        extra_obs: list[WindObs] = []
        if include_recon:
            recon = fetch_live_recon(include_replay_fallback=False)
            now = datetime.now(timezone.utc)
            extra_obs = advect_live_recon(recon, now)
        cells, step, obs_pool = wind_field_grid(west, south, east, north, extra_obs=extra_obs or None)
        return {
            "bbox": [west, south, east, north],
            "stepDeg": step,
            "cells": _wind_cells_wire(cells),
            "obsPool": _wind_obs_wire(obs_pool),
            "counts": {"cells": len(cells), "obs": len(obs_pool)},
        }

    @router.get("/api/live/wind-diff-grid")
    def get_wind_diff_grid(
        bbox: str = Query(..., description="west,south,east,north"),
        kind: str = Query(..., description="obs-gfs | obs-ecmwf | ec-gfs"),
        include_recon: bool = Query(default=True, alias="includeRecon"),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        mode = kind.strip().lower()
        if mode not in DIFF_KINDS:
            raise HTTPException(status_code=422, detail="kind must be 'obs-gfs', 'obs-ecmwf', or 'ec-gfs'")

        obs_cells: list[WindGridCell] = []
        obs_step: float | None = None
        obs_pool: list[WindObs] = []
        gfs = None
        ecmwf = None

        if mode in {"obs-gfs", "obs-ecmwf"}:
            extra_obs: list[WindObs] = []
            if include_recon:
                recon = fetch_live_recon(include_replay_fallback=False)
                extra_obs = advect_live_recon(recon, datetime.now(timezone.utc))
            obs_cells, obs_step, obs_pool = wind_field_grid(
                west, south, east, north, extra_obs=extra_obs or None,
            )

        if mode in {"obs-gfs", "ec-gfs"}:
            gfs = fetch_model_wind_grid(west, south, east, north, "gfs")
        if mode in {"obs-ecmwf", "ec-gfs"}:
            ecmwf = fetch_model_wind_grid(west, south, east, north, "ecmwf")

        if mode == "obs-gfs":
            cells = obs_minus_model(obs_cells, gfs) if gfs is not None else []
            model_step = gfs.step_deg if gfs is not None else None
        elif mode == "obs-ecmwf":
            cells = obs_minus_model(obs_cells, ecmwf) if ecmwf is not None else []
            model_step = ecmwf.step_deg if ecmwf is not None else None
        else:
            cells = (
                ecmwf_minus_gfs(
                    ecmwf, gfs, west=west, south=south, east=east, north=north,
                )
                if ecmwf is not None and gfs is not None
                else []
            )
            model_step = choose_ec_gfs_step(west, south, east, north)

        rate_limited = bool(
            (gfs is not None and gfs.rate_limited) or (ecmwf is not None and ecmwf.rate_limited)
        )
        return {
            "bbox": [west, south, east, north],
            "kind": mode,
            "stepDeg": diff_step_deg(mode, obs_step, model_step),
            "rateLimited": rate_limited,
            "cells": _wind_diff_wire(cells),
            "obsPool": _wind_obs_wire(obs_pool),
            "counts": {"cells": len(cells), "obs": len(obs_pool)},
        }

    @router.get("/api/live/buoys")
    def get_ndbc_buoys(
        bbox: str = Query(..., description="west,south,east,north"),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        buoys = buoys_in_bbox(west, south, east, north)
        return {
            "bbox": [west, south, east, north],
            "count": len(buoys),
            "buoys": [
                {
                    "stationId": b.station_id,
                    "lat": b.lat,
                    "lon": b.lon,
                    "windKt": round(b.wind_kt, 1) if b.wind_kt is not None else None,
                    "windDirDeg": b.wind_dir_deg,
                    "gustKt": round(b.gust_kt, 1) if b.gust_kt is not None else None,
                    "waveHeightFt": round(b.wave_height_ft, 1) if b.wave_height_ft is not None else None,
                    "pressureMb": b.pressure_mb,
                    "airTempF": round(b.air_temp_f, 1) if b.air_temp_f is not None else None,
                    "waterTempF": round(b.water_temp_f, 1) if b.water_temp_f is not None else None,
                    "observedAt": b.observed_at,
                }
                for b in buoys
            ],
        }

    @router.get("/api/live/land-stations")
    def get_nws_land_stations(
        bbox: str = Query(..., description="west,south,east,north"),
        max_stations: int = Query(default=60, ge=5, le=200, alias="maxStations"),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        stations = land_stations_in_bbox(west, south, east, north, max_stations=max_stations)
        return {
            "bbox": [west, south, east, north],
            "count": len(stations),
            "stations": [
                {
                    "stationId": s.station_id,
                    "name": s.name,
                    "lat": s.lat,
                    "lon": s.lon,
                    "windKt": s.wind_kt,
                    "windDirDeg": s.wind_dir_deg,
                    "gustKt": s.gust_kt,
                    "pressureMb": s.pressure_mb,
                    "tempF": s.temp_f,
                    "observedAt": s.observed_at,
                }
                for s in stations
            ],
        }

    # ── NHC GTWO 7-day Formation Areas ──

    @router.get("/api/live/gtwo")
    def get_gtwo(
        basin: str = Query(default="atl", description="atl | pac | cpac | all"),
    ) -> dict[str, Any]:
        b = basin.strip().lower()
        basins = list(GTWO_BASINS) if b == "all" else [b]
        areas_out: list[dict[str, Any]] = []
        notes: list[str] = []
        issued_note: str | None = None
        for code in basins:
            bundle = fetch_gtwo(code)
            if bundle.issued_note and not issued_note:
                issued_note = bundle.issued_note
            if bundle.note:
                notes.append(bundle.note)
            for a in bundle.areas:
                areas_out.append(
                    {
                        "basin": a.basin,
                        "chancePct": a.chance_pct,
                        "chanceBucket": a.chance_bucket,
                        "label": a.label,
                        "description": a.description,
                        "ring": [[lon, lat] for lon, lat in a.ring],
                        "marker": [a.marker[0], a.marker[1]] if a.marker else None,
                    }
                )
        return {
            "basin": b,
            "count": len(areas_out),
            "issuedNote": issued_note,
            "areas": areas_out,
            "notes": notes,
        }

    # ── SST via NOAA JPL MUR / ERDDAP ──

    @router.get("/api/live/sst")
    def get_sst(
        bbox: str = Query(..., description="west,south,east,north"),
    ) -> dict[str, Any]:
        west, south, east, north = _parse_bbox(bbox)
        pts, source = sst_field((west, south, east, north))
        return {
            "bbox": [west, south, east, north],
            "source": source,
            "count": len(pts),
            "points": [
                {
                    "lat": p.lat,
                    "lon": p.lon,
                    "tempC": p.temp_c,
                    "favorableForIntensification": p.favorable_for_intensification,
                }
                for p in pts
            ],
        }

    # ── JMA Western Pacific Typhoons ──

    @router.get("/api/live/jma-typhoons")
    def get_jma_typhoons(refresh: bool = Query(default=False)) -> dict[str, Any]:
        active = fetch_active_typhoons(refresh=refresh)
        return {
            "count": len(active),
            "typhoons": [
                {
                    "stormId": s.storm_id,
                    "name": s.name,
                    "nameJp": s.name_jp,
                    "year": s.year,
                    "classification": s.classification,
                    "intensityKt": s.intensity_kt,
                    "pressureMb": s.pressure_mb,
                    "lat": s.lat,
                    "lon": s.lon,
                    "isLive": True,
                    "agency": "JMA",
                    "label": s.label,
                }
                for s in active
            ],
        }

    # ── Active Live Storms (NHC + JMA) & Full Storm Bundle ──

    @router.get("/api/live/storms")
    def get_live_storms() -> dict[str, Any]:
        nhc = fetch_active_nhc_storms()
        jma = [
            {
                "stormId": s.storm_id,
                "name": s.name,
                "nameJp": s.name_jp,
                "year": s.year,
                "classification": s.classification,
                "intensityKt": s.intensity_kt,
                "pressureMb": s.pressure_mb,
                "lat": s.lat,
                "lon": s.lon,
                "isLive": True,
                "agency": "JMA",
                "label": s.label,
            }
            for s in fetch_active_typhoons()
        ]
        all_active = [*nhc, *jma]
        return {
            "active": all_active,
            "nhcCount": len(nhc),
            "jmaCount": len(jma),
            "hasActive": len(all_active) > 0,
            "note": None if all_active else "No active NHC or JMA tropical cyclones right now.",
        }

    @router.get("/api/live/storms/{storm_id}")
    def get_live_storm_bundle(
        storm_id: str,
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        sid = _require_storm_id(storm_id)
        if is_jma_id(sid):
            jma_storm = fetch_typhoon(sid, refresh=refresh)
            if jma_storm is None:
                raise HTTPException(status_code=404, detail=f"JMA typhoon '{sid}' not found or unavailable")
            return _jma_bundle_wire(jma_storm)

        # Look up active NHC storm metadata (if active)
        active_list = fetch_active_nhc_storms()
        active_hit = next((s for s in active_list if str(s.get("stormId", "")).upper() == sid), None)
        notes: list[str] = []

        # Pull official fixes from ATCF a-deck and/or NHC KMZ products
        base_api = f"https://www.nhc.noaa.gov/storm_graphics/api/{sid}"
        adv_num = str(active_hit.get("advisoryNumber") or "") if active_hit else ""
        track_url = f"{base_api}_TRACK_latest.kmz"
        cone_url = f"{base_api}_CONE_latest.kmz"
        radii_url = f"{base_api}_WW_latest.kmz"
        surge_url = f"{base_api}_PEAK_SURGE_latest.kml"

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_track = pool.submit(fetch_forecast_track, track_url, refresh=refresh)
            f_cone = pool.submit(fetch_track_cone, cone_url, refresh=refresh)
            f_radii = pool.submit(fetch_wind_radii, radii_url, refresh=refresh)
            f_surge = pool.submit(fetch_peak_surge, surge_url, refresh=refresh)
            f_official = pool.submit(fetch_official_fixes, sid, refresh=refresh)
            f_prior = (
                pool.submit(fetch_prior_forecast_tracks, sid, adv_num)
                if adv_num
                else None
            )

            fc_track = f_track.result()
            cone = f_cone.result()
            wind_radii = f_radii.result()
            peak_surge = f_surge.result()
            official_fixes = f_official.result()
            prior_tracks = f_prior.result() if f_prior else []

        # Compute bounding box around forecast track (or default Gulf/Atlantic box)
        lats = [f.lat for f in fc_track] + [f.lat for f in official_fixes]
        lons = [f.lon for f in fc_track] + [f.lon for f in official_fixes]
        if active_hit and active_hit.get("lat") is not None and active_hit.get("lon") is not None:
            lats.append(float(active_hit["lat"]))
            lons.append(float(active_hit["lon"]))
        if lats and lons:
            bbox = (
                round(max(-180.0, min(lons) - 5.0), 2),
                round(max(-60.0, min(lats) - 4.0), 2),
                round(min(180.0, max(lons) + 5.0), 2),
                round(min(65.0, max(lats) + 4.0), 2),
            )
        else:
            bbox = (-98.0, 18.0, -72.0, 36.0)
            notes.append(f"No active NHC GIS forecast track returned for {sid}.")

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_buoys = pool.submit(buoys_in_bbox, *bbox)
            f_land = pool.submit(land_stations_in_bbox, *bbox, max_stations=50)
            f_sst = pool.submit(sst_field, bbox)
            f_recon = pool.submit(fetch_live_recon, include_replay_fallback=False)
            f_alerts = pool.submit(_safe_alerts, bbox)

            buoys = f_buoys.result()
            land_stations = f_land.result()
            sst_pts, sst_source = f_sst.result()
            recon_data = f_recon.result()
            alerts, alerts_note = f_alerts.result()

        if alerts_note:
            notes.append(alerts_note)

        ww, residual_alerts = split_watches_warnings(alerts)

        # Feed live SFMR recon fixes into observed IDW wind grid
        now = datetime.now(timezone.utc)
        recon_samples = [
            (
                float(fx["lat"]),
                float(fx["lon"]),
                float(fx["surfaceKt"]),
                float(fx["flDirDeg"]) if fx.get("flDirDeg") is not None else None,
                str(fx.get("observedAt") or ""),
                str(fx.get("aircraft") or "RECON"),
            )
            for fx in (recon_data.get("fixes") or [])
            if fx.get("lat") is not None and fx.get("lon") is not None and fx.get("surfaceKt") is not None
        ]
        advected_recon = (
            advect_recon_obs(recon_samples, motion_centers(official_fixes, fc_track), now)
            if recon_samples
            else []
        )
        wind_cells, step_deg, obs_pool = wind_field_grid(
            *bbox, now=now, extra_obs=advected_recon or None,
        )

        return {
            "storm": active_hit or {
                "stormId": sid,
                "name": sid,
                "classification": "TC",
                "intensityKt": fc_track[0].wind_kt if fc_track else 0,
                "lat": fc_track[0].lat if fc_track else None,
                "lon": fc_track[0].lon if fc_track else None,
                "isLive": bool(fc_track),
                "agency": "NHC",
            },
            "bbox": list(bbox),
            "forecastTrack": [
                {
                    "lat": f.lat,
                    "lon": f.lon,
                    "windKt": f.wind_kt,
                    "hoursOut": f.hours_out,
                    "validTime": f.valid_time,
                }
                for f in fc_track
            ],
            "priorTracks": [
                {
                    "advisory": lbl,
                    "fixes": [
                        {
                            "lat": f.lat,
                            "lon": f.lon,
                            "windKt": f.wind_kt,
                            "hoursOut": f.hours_out,
                            "validTime": f.valid_time,
                        }
                        for f in fixes
                    ],
                }
                for lbl, fixes in prior_tracks
            ],
            "cone": [[lon, lat] for lon, lat in cone],
            "windRadii": [
                {"windKt": w, "ring": [[lon, lat] for lon, lat in ring]}
                for w, ring in wind_radii
            ],
            "peakSurge": [
                {
                    "surgeRange": p.surge_range,
                    "color": p.color,
                    "ring": [[lon, lat] for lon, lat in p.coords],
                }
                for p in peak_surge
            ],
            "watchesWarnings": [
                {
                    "alertId": w.alert_id,
                    "event": w.event,
                    "family": w.family,
                    "color": w.color,
                    "rank": w.rank,
                    "headline": w.headline,
                    "severity": w.severity,
                    "areasAffected": w.areas_affected,
                    "geometry": w.geometry,
                }
                for w in ww
            ],
            "alerts": [
                {
                    "alertId": a.alert_id,
                    "event": a.event,
                    "headline": a.headline,
                    "severity": a.severity,
                    "areasAffected": a.areas_affected,
                    "geometry": a.geometry,
                }
                for a in residual_alerts
            ],
            "buoys": [
                {
                    "stationId": b.station_id,
                    "lat": b.lat,
                    "lon": b.lon,
                    "windKt": round(b.wind_kt, 1) if b.wind_kt is not None else None,
                    "windDirDeg": b.wind_dir_deg,
                    "gustKt": round(b.gust_kt, 1) if b.gust_kt is not None else None,
                    "waveHeightFt": round(b.wave_height_ft, 1) if b.wave_height_ft is not None else None,
                    "pressureMb": b.pressure_mb,
                    "observedAt": b.observed_at,
                }
                for b in buoys
            ],
            "landStations": [
                {
                    "stationId": s.station_id,
                    "name": s.name,
                    "lat": s.lat,
                    "lon": s.lon,
                    "windKt": s.wind_kt,
                    "windDirDeg": s.wind_dir_deg,
                    "gustKt": s.gust_kt,
                    "pressureMb": s.pressure_mb,
                    "tempF": s.temp_f,
                    "observedAt": s.observed_at,
                }
                for s in land_stations
            ],
            "sst": [
                {
                    "lat": p.lat,
                    "lon": p.lon,
                    "tempC": p.temp_c,
                    "favorableForIntensification": p.favorable_for_intensification,
                }
                for p in sst_pts
            ],
            "sstSource": sst_source,
            "windMap": _wind_cells_wire(wind_cells),
            "windMapMeta": {"stepDeg": step_deg, "obsCount": len(obs_pool)},
            "windObs": _wind_obs_wire(obs_pool),
            "recon": recon_data,
            "notes": notes,
        }

    @router.get("/api/live/storms/{storm_id}/recon")
    def get_storm_recon_regrid(
        storm_id: str,
        bbox: str | None = Query(default=None, description="west,south,east,north"),
    ) -> dict[str, Any]:
        storm_id = _require_storm_id(storm_id)
        recon = fetch_live_recon(include_replay_fallback=False)
        regrid_cells: list[dict[str, Any]] | None = None
        if bbox:
            west, south, east, north = _parse_bbox(bbox)
            now = datetime.now(timezone.utc)
            samples = [
                (
                    float(fx["lat"]),
                    float(fx["lon"]),
                    float(fx["surfaceKt"]),
                    float(fx["flDirDeg"]) if fx.get("flDirDeg") is not None else None,
                    str(fx.get("observedAt") or ""),
                    str(fx.get("aircraft") or "RECON"),
                )
                for fx in (recon.get("fixes") or [])
                if fx.get("lat") is not None and fx.get("lon") is not None and fx.get("surfaceKt") is not None
            ]
            advected = (
                advect_recon_obs(samples, centers_for_storm(storm_id), now) if samples else []
            )
            regridded = regrid_with_recon(west, south, east, north, advected)
            if regridded is not None:
                regrid_cells = _wind_cells_wire(regridded[0])
        return {
            "stormId": storm_id.upper(),
            "recon": recon,
            "windMap": regrid_cells,
        }

    # ── ATCF a-deck Spaghetti, Ensemble Envelope & County Strike Probability ──

    @router.get("/api/live/storms/{storm_id}/models")
    def get_storm_model_tracks(
        storm_id: str,
        init_cycle: str | None = Query(default=None, alias="initCycle"),
        include_baselines: bool = Query(default=False, alias="includeBaselines"),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        sid = storm_id.strip().upper()
        tracks = fetch_model_tracks(
            sid,
            init_cycle=init_cycle,
            include_baselines=include_baselines,
            refresh=refresh,
        )
        cycles = list_available_cycles(sid, refresh=refresh)
        env = build_envelope(tracks)
        ai_env = build_envelope(tracks, include_families=frozenset({"ai"}), min_members=1)
        return {
            "stormId": sid,
            "availableCycles": cycles,
            "trackCount": len(tracks),
            "tracks": [
                {
                    "techId": t.tech_id,
                    "label": t.label,
                    "family": t.family,
                    "initCycle": t.init_cycle,
                    "fixes": [
                        {
                            "hoursOut": f.hours_out,
                            "lat": f.lat,
                            "lon": f.lon,
                            "windKt": f.wind_kt,
                            "pressureMb": f.pressure_mb,
                        }
                        for f in t.fixes
                    ],
                }
                for t in tracks
            ],
            "envelope": _envelope_wire(env),
            "aiEnvelope": _envelope_wire(ai_env),
        }

    @router.get("/api/live/storms/{storm_id}/ensemble-risk")
    def get_storm_ensemble_risk(
        storm_id: str,
        threshold_nm: float = Query(default=DEFAULT_STRIKE_THRESHOLD_NM, alias="thresholdNm", ge=10.0, le=200.0),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        sid = storm_id.strip().upper()
        tracks = fetch_model_tracks(sid, refresh=refresh)
        risk = compute_ensemble_risk(
            tracks,
            threshold_nm=threshold_nm,
            coastal_states=ATLANTIC_COASTAL_STATES,
        )
        return {
            "stormId": sid,
            "initCycle": risk.init_cycle,
            "ensembleTotal": risk.ensemble_total,
            "thresholdNm": risk.threshold_nm,
            "strikeByCounty": [
                {
                    "geoid": c.geoid,
                    "geographyId": c.geography_id,
                    "name": c.name,
                    "stateUsps": c.state_usps,
                    "centroidLat": c.centroid_lat,
                    "centroidLon": c.centroid_lon,
                    "strikeProbability": c.strike_probability,
                    "memberCount": c.member_count,
                    "ensembleTotal": c.ensemble_total,
                    "maxIntensityKt": c.max_intensity_kt,
                }
                for c in risk.strike_by_county
            ],
            "intensityByLead": [
                {
                    "hoursOut": s.hours_out,
                    "memberCount": s.member_count,
                    "minKt": s.min_kt,
                    "meanKt": s.mean_kt,
                    "maxKt": s.max_kt,
                    "stdKt": s.std_kt,
                }
                for s in risk.intensity_by_lead
            ],
        }

    # ── NOAA NWM Flood Inundation ──

    @router.get("/api/live/flood/inundation")
    def get_flood_inundation(
        bbox: str = Query(..., description="west,south,east,north (<= 25 sq deg)"),
        simplify_deg: float = Query(default=0.001, alias="simplifyDeg", ge=0.0, le=0.05),
    ) -> dict[str, Any]:
        box = _parse_bbox(bbox)
        try:
            bundle = fetch_inundation(bbox=box, simplify_deg=simplify_deg)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except InundationUnavailable as exc:
            return {
                "available": False,
                "source": NWM_ATTRIBUTION,
                "sourceUrl": NWM_ATTRIBUTION_URL,
                "truncated": False,
                "referenceTime": None,
                "inundation": {"type": "FeatureCollection", "features": []},
                "count": 0,
                "notes": [f"NOAA NWM inundation service unavailable: {exc}"],
            }
        return {
            "available": True,
            "source": NWM_ATTRIBUTION,
            "sourceUrl": NWM_ATTRIBUTION_URL,
            "truncated": bundle.truncated,
            "referenceTime": bundle.reference_time,
            "inundation": {"type": "FeatureCollection", "features": bundle.features},
            "count": len(bundle.features),
            "notes": bundle.notes,
        }

    # ── Hazard Climatology Grid (including GET /api/hazards/wildfire) ──

    @router.get("/api/hazards/{hazard}")
    def get_eclipse_hazard_grid(hazard: str) -> dict[str, Any]:
        h = hazard.strip().lower()
        if h not in {"tornado", "hail", "wildfire"}:
            raise HTTPException(status_code=422, detail="hazard must be 'tornado', 'hail', or 'wildfire'")
        return load_hazard_grid(h)  # type: ignore[arg-type]

    # ── Constrained-shape TIV location queries (standing data rule) ──

    def _run_shape_tiv(req: ShapeTivRequest) -> dict[str, Any]:
        geoms: list[dict[str, Any]] = []
        labels: list[str] = []
        if req.items:
            for item in req.items:
                geoms.append(item.geometry)
                labels.append(item.label or f"Shape {len(geoms)}")
        else:
            for g in req.geometries:
                geoms.append(g)
                labels.append(f"Shape {len(geoms)}")
        from app.exposure.status_scope import resolve_exposure_statuses

        # Omitted and All are the active book. A named expired, declined, or NTU status stays in.
        status_set, _scope = resolve_exposure_statuses(req.statuses)
        try:
            return count_tiv_in_shapes(
                geoms,
                contract_store.list_contracts(),
                labels=labels,
                statuses=status_set,
                linked_edm_by_prog=_edm_map(),
                max_area_deg2=req.max_area_deg2,
                peril=req.peril,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/exposure/shape-tiv")
    def post_shape_tiv(req: ShapeTivRequest) -> dict[str, Any]:
        """Constrained-shape client TIV count inside small predefined polygons."""
        return _run_shape_tiv(req)

    @router.post("/api/live/watches-warnings/exposure")
    def post_watches_warnings_exposure(req: ShapeTivRequest) -> dict[str, Any]:
        """Constrained-shape client TIV inside NHC coastal watch/warning polygons."""
        return _run_shape_tiv(req)

    return router


def _safe_alerts(bbox: tuple[float, float, float, float]):
    try:
        return fetch_active_alerts(bbox=bbox), None
    except AlertFeedUnavailable as exc:
        return [], f"NWS active alerts feed unavailable: {exc}"
