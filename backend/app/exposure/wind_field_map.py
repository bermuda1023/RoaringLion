"""Observed IDW surface wind-field heatmap + SFMR recon advection.

Ported from ExposureEclipse (`backend/app/services/wind_field_map.py`).
Blends NOAA NDBC buoys, NWS METAR/ASOS land stations, and Hurricane Hunter
SFMR/flight-level recon fixes into a 0.25-deg IDW wind grid aligned with
Open-Meteo GFS/ECMWF grids for exact cell-to-cell obs-vs-model diffs.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone

from app.exposure.marine_obs import (
    _fetch_latest_obs,
    _nws_stations_in_bbox,
    _spatial_subsample,
    buoys_in_bbox,
)
from app.exposure.ttl_cache import TtlCache


@dataclass(slots=True, frozen=True)
class WindGridCell:
    lat: float
    lon: float
    wind_kt: float
    wind_dir_deg: float | None
    sources: int
    confidence: float
    nearest_obs_km: float | None
    dist_score: float
    count_score: float
    agreement_score: float
    contributor_spread_kt: float | None


@dataclass(slots=True, frozen=True)
class WindObs:
    lat: float
    lon: float
    wind_kt: float
    wind_dir_deg: float | None
    source: str          # "buoy" | "land" | "recon"
    station_id: str
    observed_at: str
    weight: float = 1.0


MAX_AGE_HOURS = 4.0
LOCAL_KILL_MEDIAN_KT = 5.0
LAND_STATION_CAP = 120
LAND_STATION_WORKERS = 8
IDW_POWER = 2.0
IDW_RADIUS_DEG = 3.0
IDW_RADIUS_RECON_DEG = 0.8
NEIGHBOR_RADIUS_DEG = 1.5
OUTLIER_MAX_DEV_KT = 25.0
ABS_MAX_WIND_KT = 200.0
FIXED_STEP_DEG = 0.25
MAX_IDW_CELLS = 3000
_FULL_TRUST_DIST_DEG = 0.5

CORE_RADIUS_NM = 200.0
ADVECT_MAX_AGE_H = 6.0
FRESH_KEEP_H = 1.5
AGE_TAU_H = 3.0
EXTRAP_MAX_H = 3.0

_SURFACE_CACHE: TtlCache[tuple[float, float, float, float], list[WindObs]] = TtlCache(
    ttl_s=15 * 60, maxsize=4,
)


def _choose_idw_step(west: float, south: float, east: float, north: float) -> float:
    span_lat = max(north - south, FIXED_STEP_DEG)
    span_lon = max(east - west, FIXED_STEP_DEG)
    step = FIXED_STEP_DEG
    while step < 2.0:
        nlat = int(span_lat / step) + 1
        nlon = int(span_lon / step) + 1
        if nlat * nlon <= MAX_IDW_CELLS:
            return round(step, 2)
        step = round(step + FIXED_STEP_DEG, 2)
    return 2.0


def _parse_iso(s: str) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _fetch_land_obs_with_meta(
    west: float, south: float, east: float, north: float,
) -> list[tuple[float, float, float, float | None, str, str]]:
    all_in_bbox: list[tuple[str, str, float, float]] = []
    for f in _nws_stations_in_bbox(west, south, east, north):
        geom = f.get("geometry") or {}
        coords = geom.get("coordinates") or [None, None]
        lon, lat = coords[0], coords[1]
        if lat is None or lon is None:
            continue
        if not (south <= lat <= north and west <= lon <= east):
            continue
        props = f.get("properties") or {}
        sid = props.get("stationIdentifier") or ""
        if not sid:
            continue
        all_in_bbox.append((sid, props.get("name") or sid, lat, lon))

    airport_stations = [c for c in all_in_bbox if c[0].startswith("K")][:LAND_STATION_CAP]
    other_stations = [c for c in all_in_bbox if not c[0].startswith("K")]
    remaining = max(0, LAND_STATION_CAP - len(airport_stations))
    other_subset = (
        _spatial_subsample(other_stations, west, south, east, north, remaining)
        if remaining > 0 and other_stations
        else []
    )
    candidates = airport_stations + other_subset
    if not candidates:
        return []

    out: list[tuple[float, float, float, float | None, str, str]] = []
    pool = ThreadPoolExecutor(max_workers=LAND_STATION_WORKERS)
    futures = [
        pool.submit(_fetch_latest_obs, sid, name, lat, lon)
        for sid, name, lat, lon in candidates
    ]
    try:
        for fut in as_completed(futures, timeout=20):
            try:
                rec = fut.result()
            except Exception:
                continue
            if rec is None or rec.wind_kt is None:
                continue
            out.append(
                (
                    rec.lat,
                    rec.lon,
                    float(rec.wind_kt),
                    float(rec.wind_dir_deg) if rec.wind_dir_deg is not None else None,
                    rec.observed_at,
                    rec.station_id,
                )
            )
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def _clean_obs(
    obs: list[tuple[float, float, float, float | None, str, str]],
    now: datetime,
) -> list[tuple[float, float, float, float | None, str]]:
    fresh: list[tuple[float, float, float, float | None, str]] = []
    for lat, lon, kt, dir_deg, iso, source in obs:
        dt = _parse_iso(iso)
        if dt is not None:
            age_h = (now - dt).total_seconds() / 3600.0
            cap = 8.0 if source == "recon" else MAX_AGE_HOURS
            if age_h > cap:
                continue
        if kt > ABS_MAX_WIND_KT:
            continue
        fresh.append((lat, lon, kt, dir_deg, source))

    def _local_median(lat: float, lon: float, exclude_self_kt: float) -> float | None:
        vals = [
            k for (la, lo, k, _d, _s) in fresh
            if abs(la - lat) < NEIGHBOR_RADIUS_DEG
            and abs(lo - lon) < NEIGHBOR_RADIUS_DEG
            and (la, lo, k) != (lat, lon, exclude_self_kt)
        ]
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]

    cleaned: list[tuple[float, float, float, float | None, str]] = []
    for lat, lon, kt, dir_deg, source in fresh:
        if source == "recon":
            cleaned.append((lat, lon, kt, dir_deg, source))
            continue
        local_med = _local_median(lat, lon, kt)
        if kt == 0 and local_med is not None and local_med > LOCAL_KILL_MEDIAN_KT:
            continue
        if local_med is not None and abs(kt - local_med) > OUTLIER_MAX_DEV_KT:
            continue
        cleaned.append((lat, lon, kt, dir_deg, source))
    return cleaned


def _agreement(
    speeds: list[float],
    weights: list[float] | None = None,
) -> tuple[float, float | None]:
    if len(speeds) < 2:
        return 1.0, None
    if weights is None or len(weights) != len(speeds):
        weights = [1.0] * len(speeds)
    wsum = sum(weights)
    if wsum <= 0:
        return 0.0, None
    mean_s = sum(w * s for w, s in zip(weights, speeds)) / wsum
    var = sum(w * (s - mean_s) ** 2 for w, s in zip(weights, speeds)) / wsum
    std = var ** 0.5
    if std <= 5.0:
        score = 1.0
    elif std >= 20.0:
        score = 0.0
    else:
        score = max(0.0, 1.0 - (std - 5.0) / 15.0)
    return score, std


def _cell_confidence_parts(
    nearest_dist_deg: float | None,
    count: int,
    speeds: list[float],
    weights: list[float] | None = None,
) -> tuple[float, float, float, float, float | None]:
    if count <= 0 or nearest_dist_deg is None:
        return 0.0, 0.0, 0.0, 0.0, None
    if nearest_dist_deg <= _FULL_TRUST_DIST_DEG:
        dist_score = 1.0
    elif nearest_dist_deg >= IDW_RADIUS_DEG:
        dist_score = 0.0
    else:
        span = IDW_RADIUS_DEG - _FULL_TRUST_DIST_DEG
        dist_score = max(0.0, 1.0 - (nearest_dist_deg - _FULL_TRUST_DIST_DEG) / span)
    count_score = 0.7 if count == 1 else 1.0
    agreement_score, std = _agreement(speeds, weights)
    composite = dist_score * count_score * agreement_score
    return (
        round(composite, 3),
        round(dist_score, 3),
        round(count_score, 3),
        round(agreement_score, 3),
        round(std, 1) if std is not None else None,
    )


def _bbox_key(
    west: float, south: float, east: float, north: float,
) -> tuple[float, float, float, float]:
    return (round(west, 2), round(south, 2), round(east, 2), round(north, 2))


def _nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat2 - lat1) * 60.0
    mean = math.radians((lat1 + lat2) / 2.0)
    dlon = (lon2 - lon1) * 60.0 * max(math.cos(mean), 0.05)
    return math.hypot(dlat, dlon)


def _center_at(
    centers: list[tuple[datetime, float, float]], when: datetime,
) -> tuple[float, float] | None:
    if not centers:
        return None
    if when <= centers[0][0]:
        if (centers[0][0] - when).total_seconds() <= 1800:
            return centers[0][1], centers[0][2]
        return None
    last_t, last_lat, last_lon = centers[-1]
    if when >= last_t:
        gap_h = (when - last_t).total_seconds() / 3600.0
        if gap_h <= 0.5:
            return last_lat, last_lon
        if gap_h > EXTRAP_MAX_H or len(centers) < 2:
            return None
        prev_t, prev_lat, prev_lon = centers[-2]
        dt_h = (last_t - prev_t).total_seconds() / 3600.0
        if dt_h < 0.25:
            return last_lat, last_lon
        return (
            last_lat + (last_lat - prev_lat) / dt_h * gap_h,
            last_lon + (last_lon - prev_lon) / dt_h * gap_h,
        )
    for i in range(1, len(centers)):
        t0, la0, lo0 = centers[i - 1]
        t1, la1, lo1 = centers[i]
        if t0 <= when <= t1:
            span = (t1 - t0).total_seconds()
            if span <= 0:
                return la1, lo1
            frac = (when - t0).total_seconds() / span
            return la0 + frac * (la1 - la0), lo0 + frac * (lo1 - lo0)
    return None


def advect_recon_obs(
    samples: list[tuple[float, float, float, float | None, str, str]],
    centers: list[tuple[str, float, float]],
    now: datetime,
) -> list[WindObs]:
    parsed: list[tuple[datetime, float, float]] = []
    for iso, lat, lon in centers:
        dt = _parse_iso(iso)
        if dt is not None:
            parsed.append((dt, lat, lon))
    parsed.sort(key=lambda p: p[0])

    out: list[WindObs] = []
    for lat, lon, kt, dir_deg, iso, sid in samples:
        dt = _parse_iso(iso)
        if dt is None:
            continue
        age_h = (now - dt).total_seconds() / 3600.0
        if age_h < -0.25 or age_h > ADVECT_MAX_AGE_H:
            continue
        if age_h < 0:
            age_h = 0.0
        weight = math.exp(-age_h / AGE_TAU_H)
        c_then = _center_at(parsed, dt)
        c_now = _center_at(parsed, now)
        use_lat, use_lon = lat, lon
        if c_then is not None and c_now is not None:
            if _nm(lat, lon, c_then[0], c_then[1]) <= CORE_RADIUS_NM:
                use_lat = lat + (c_now[0] - c_then[0])
                use_lon = lon + (c_now[1] - c_then[1])
            elif age_h > FRESH_KEEP_H:
                continue
        elif age_h > FRESH_KEEP_H:
            continue
        out.append(
            WindObs(
                lat=round(use_lat, 4),
                lon=round(use_lon, 4),
                wind_kt=round(kt, 1),
                wind_dir_deg=dir_deg,
                source="recon",
                station_id=sid,
                observed_at=iso,
                weight=round(weight, 3),
            )
        )
    return out


def interpolate_obs(
    west: float, south: float, east: float, north: float,
    obs: list[WindObs],
    step: float = FIXED_STEP_DEG,
) -> list[WindGridCell]:
    if not obs:
        return []
    precomputed: list[tuple[float, float, float, float | None, float | None, float, float]] = []
    for o in obs:
        u: float | None = None
        v: float | None = None
        if o.wind_dir_deg is not None and o.wind_kt > 0:
            r = math.radians(o.wind_dir_deg)
            u = -o.wind_kt * math.sin(r)
            v = -o.wind_kt * math.cos(r)
        radius = IDW_RADIUS_RECON_DEG if o.source == "recon" else IDW_RADIUS_DEG
        precomputed.append((o.lat, o.lon, o.wind_kt, u, v, radius * radius, max(o.weight, 0.0)))

    cells: list[WindGridCell] = []
    lat = south
    while lat <= north + 1e-9:
        cos_lat = max(math.cos(math.radians(lat)), 0.05)
        lon = west
        while lon <= east + 1e-9:
            weight_sum = 0.0
            speed_sum = 0.0
            u_sum = 0.0
            v_sum = 0.0
            uv_weight_sum = 0.0
            count = 0
            nearest_d2: float | None = None
            local_speeds: list[float] = []
            local_weights: list[float] = []
            all_speeds: list[float] = []
            all_weights: list[float] = []
            local_r2 = _FULL_TRUST_DIST_DEG * _FULL_TRUST_DIST_DEG
            for la, lo, kt, u, v, obs_r_sq, ow in precomputed:
                if ow <= 0:
                    continue
                dlat = la - lat
                dlon = (lo - lon) * cos_lat
                d2 = dlat * dlat + dlon * dlon
                if d2 > obs_r_sq:
                    continue
                w = ow / ((d2 + 0.01) ** (IDW_POWER / 2))
                weight_sum += w
                speed_sum += w * kt
                if u is not None and v is not None:
                    u_sum += w * u
                    v_sum += w * v
                    uv_weight_sum += w
                count += 1
                all_speeds.append(kt)
                all_weights.append(w)
                if d2 <= local_r2:
                    local_speeds.append(kt)
                    local_weights.append(w)
                if nearest_d2 is None or d2 < nearest_d2:
                    nearest_d2 = d2
            if count == 0 or weight_sum <= 0:
                lon += step
                continue
            wind_kt = round(speed_sum / weight_sum, 1)
            wind_dir_deg: float | None = None
            if uv_weight_sum > 0:
                u_mean = u_sum / uv_weight_sum
                v_mean = v_sum / uv_weight_sum
                to_deg = math.degrees(math.atan2(u_mean, v_mean))
                wind_dir_deg = round((to_deg + 180.0) % 360.0, 1)
            nearest_dist = (nearest_d2 ** 0.5) if nearest_d2 is not None else None
            nearest_km = round(nearest_dist * 111.0, 0) if nearest_dist is not None else None
            agree_speeds = local_speeds if local_speeds else all_speeds
            agree_weights = local_weights if local_speeds else all_weights
            composite, dist_s, count_s, agree_s, std = _cell_confidence_parts(
                nearest_dist, count, agree_speeds, agree_weights,
            )
            cells.append(
                WindGridCell(
                    lat=round(lat, 3),
                    lon=round(lon, 3),
                    wind_kt=wind_kt,
                    wind_dir_deg=wind_dir_deg,
                    sources=count,
                    confidence=composite,
                    nearest_obs_km=nearest_km,
                    dist_score=dist_s,
                    count_score=count_s,
                    agreement_score=agree_s,
                    contributor_spread_kt=std,
                )
            )
            lon += step
        lat += step
    return cells


def remember_surface_obs(
    west: float, south: float, east: float, north: float,
    obs: list[WindObs],
) -> None:
    _SURFACE_CACHE.set(
        _bbox_key(west, south, east, north),
        [o for o in obs if o.source != "recon"],
    )


def regrid_with_recon(
    west: float, south: float, east: float, north: float,
    recon_obs: list[WindObs],
) -> tuple[list[WindGridCell], float, list[WindObs]] | None:
    key = _bbox_key(west, south, east, north)
    base = _SURFACE_CACHE.get(key)
    if base is None:
        return None
    _SURFACE_CACHE.set(key, base)
    merged = list(base) + list(recon_obs)
    step = _choose_idw_step(west, south, east, north)
    cells = interpolate_obs(west, south, east, north, merged, step)
    return cells, step, merged


def wind_field_grid(
    west: float, south: float, east: float, north: float,
    *, now: datetime | None = None,
    extra_obs: list[WindObs] | None = None,
) -> tuple[list[WindGridCell], float, list[WindObs]]:
    if now is None:
        now = datetime.now(timezone.utc)

    obs_with_meta: list[tuple[float, float, float, float | None, str, str, str]] = []
    for b in buoys_in_bbox(west, south, east, north):
        if b.wind_kt is None:
            continue
        obs_with_meta.append(
            (
                b.lat,
                b.lon,
                float(b.wind_kt),
                float(b.wind_dir_deg) if b.wind_dir_deg is not None else None,
                b.observed_at,
                "buoy",
                b.station_id,
            )
        )
    obs_with_meta.extend(
        (lat, lon, kt, d, iso, "land", sid)
        for (lat, lon, kt, d, iso, sid) in _fetch_land_obs_with_meta(west, south, east, north)
    )
    if extra_obs:
        for o in extra_obs:
            obs_with_meta.append(
                (o.lat, o.lon, float(o.wind_kt), o.wind_dir_deg, o.observed_at, o.source, o.station_id)
            )

    obs = [(la, lo, kt, d, iso, src) for (la, lo, kt, d, iso, src, _sid) in obs_with_meta]
    step = _choose_idw_step(west, south, east, north)
    cleaned = _clean_obs(obs, now)
    if not cleaned:
        remember_surface_obs(west, south, east, north, [])
        return [], step, []

    meta_by_key: dict[tuple[float, float, float], tuple[str, str, str]] = {}
    weight_by_key: dict[tuple[float, float, float], float] = {}
    for lat, lon, kt, _d, iso, source, sid in obs_with_meta:
        meta_by_key[(lat, lon, kt)] = (source, sid, iso)
    if extra_obs:
        for o in extra_obs:
            weight_by_key[(o.lat, o.lon, float(o.wind_kt))] = o.weight

    obs_pool: list[WindObs] = []
    for lat, lon, kt, d, source in cleaned:
        meta = meta_by_key.get((lat, lon, kt))
        src, sid, iso = meta if meta else (source, "", "")
        obs_pool.append(
            WindObs(
                lat=round(lat, 4),
                lon=round(lon, 4),
                wind_kt=round(kt, 1),
                wind_dir_deg=d,
                source=src,
                station_id=sid,
                observed_at=iso,
                weight=weight_by_key.get((lat, lon, kt), 1.0),
            )
        )

    remember_surface_obs(west, south, east, north, obs_pool)
    cells = interpolate_obs(west, south, east, north, obs_pool, step)
    return cells, step, obs_pool


__all__ = [
    "FIXED_STEP_DEG",
    "WindGridCell",
    "WindObs",
    "advect_recon_obs",
    "interpolate_obs",
    "regrid_with_recon",
    "remember_surface_obs",
    "wind_field_grid",
]
