"""NOAA NDBC buoys and NWS METAR/ASOS land station observations.

Ported from ExposureEclipse (`backend/app/services/marine_obs.py`).
Both sources are free, no-auth public feeds and degrade cleanly to empty lists
when unreachable.
"""

from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from app.exposure.ttl_cache import TtlCache, iter_bounded_lines, read_bounded

NWS_USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
NDBC_LATEST_URL = "https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt"
FETCH_TIMEOUT_S = 15
MAX_NDBC_BYTES = 4 * 1024 * 1024
MAX_NWS_BYTES = 2 * 1024 * 1024
_NWS_STATE_MAX_PAGES = 4
_NWS_STATE_CACHE: TtlCache[str, tuple[dict, ...]] = TtlCache(ttl_s=3600.0, maxsize=12)


@dataclass(slots=True, frozen=True)
class BuoyObservation:
    station_id: str
    lat: float
    lon: float
    wind_kt: float | None
    wind_dir_deg: float | None
    gust_kt: float | None
    wave_height_ft: float | None
    pressure_mb: float | None
    air_temp_f: float | None
    water_temp_f: float | None
    observed_at: str


@dataclass(slots=True, frozen=True)
class LandObservation:
    station_id: str
    name: str
    lat: float
    lon: float
    wind_kt: float | None
    wind_dir_deg: float | None
    gust_kt: float | None
    pressure_mb: float | None
    temp_f: float | None
    observed_at: str


def _mps_to_kt(v: float | None) -> float | None:
    return v * 1.94384 if v is not None else None


def _c_to_f(v: float | None) -> float | None:
    return v * 9 / 5 + 32 if v is not None else None


def _m_to_ft(v: float | None) -> float | None:
    return v * 3.28084 if v is not None else None


def _parse_ndbc_float(s: str) -> float | None:
    s = s.strip()
    if not s or s == "MM":
        return None
    try:
        return float(s)
    except ValueError:
        return None


_NDBC_CACHE: dict[str, tuple[float, list[BuoyObservation]]] = {}
_NDBC_CACHE_TTL_S = 8 * 60


def _ndbc_all() -> list[BuoyObservation]:
    now = time.time()
    hit = _NDBC_CACHE.get("all")
    if hit is not None and (now - hit[0]) < _NDBC_CACHE_TTL_S:
        return hit[1]

    req = urllib.request.Request(NDBC_LATEST_URL, headers={"User-Agent": NWS_USER_AGENT})
    out: list[BuoyObservation] = []
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            for line in iter_bounded_lines(r, MAX_NDBC_BYTES):
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) < 21:
                    continue
                try:
                    lat = float(parts[1])
                    lon = float(parts[2])
                    yyyy, mm, dd, hh, mn = parts[3:8]
                    iso = f"{yyyy}-{int(mm):02d}-{int(dd):02d}T{int(hh):02d}:{int(mn):02d}:00Z"
                except (ValueError, IndexError):
                    continue
                out.append(
                    BuoyObservation(
                        station_id=parts[0],
                        lat=lat,
                        lon=lon,
                        wind_kt=_mps_to_kt(_parse_ndbc_float(parts[9])),
                        wind_dir_deg=_parse_ndbc_float(parts[8]),
                        gust_kt=_mps_to_kt(_parse_ndbc_float(parts[10])),
                        wave_height_ft=_m_to_ft(_parse_ndbc_float(parts[11])),
                        pressure_mb=_parse_ndbc_float(parts[15]),
                        air_temp_f=_c_to_f(_parse_ndbc_float(parts[17])),
                        water_temp_f=_c_to_f(_parse_ndbc_float(parts[18])),
                        observed_at=iso,
                    )
                )
    except Exception:
        return hit[1] if hit is not None else []
    if out:
        _NDBC_CACHE["all"] = (now, out)
    return out


def buoys_in_bbox(
    west: float, south: float, east: float, north: float,
) -> list[BuoyObservation]:
    return [
        b for b in _ndbc_all()
        if south <= b.lat <= north and west <= b.lon <= east
    ]


def _nws_get(
    path: str,
    params: dict | None = None,
    *,
    timeout_s: int = FETCH_TIMEOUT_S,
) -> dict | None:
    url = f"https://api.weather.gov{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": NWS_USER_AGENT, "Accept": "application/geo+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            return json.loads(read_bounded(r, MAX_NWS_BYTES).decode("utf-8"))
    except Exception:
        return None


def _nws_get_absolute(url: str) -> dict | None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": NWS_USER_AGENT, "Accept": "application/geo+json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            return json.loads(read_bounded(r, MAX_NWS_BYTES).decode("utf-8"))
    except Exception:
        return None


_STATE_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "AL": (-88.5, 30.2, -84.9, 35.0), "AR": (-94.6, 33.0, -89.6, 36.5),
    "AZ": (-114.8, 31.3, -109.0, 37.0), "CA": (-124.5, 32.5, -114.1, 42.0),
    "CO": (-109.1, 37.0, -102.0, 41.0), "CT": (-73.8, 40.9, -71.8, 42.1),
    "DC": (-77.15, 38.79, -76.90, 39.00), "DE": (-75.8, 38.4, -75.0, 39.9),
    "FL": (-87.6, 24.5, -80.0, 31.0), "GA": (-85.6, 30.4, -80.8, 35.0),
    "IA": (-96.7, 40.4, -90.1, 43.6), "ID": (-117.3, 42.0, -111.0, 49.0),
    "IL": (-91.6, 36.9, -87.5, 42.6), "IN": (-88.1, 37.8, -84.8, 41.8),
    "KS": (-102.1, 36.9, -94.6, 40.0), "KY": (-89.6, 36.5, -81.9, 39.2),
    "LA": (-94.1, 28.9, -88.8, 33.0), "MA": (-73.5, 41.2, -69.9, 42.9),
    "MD": (-79.5, 37.9, -75.0, 39.7), "ME": (-71.1, 43.0, -66.9, 47.5),
    "MI": (-90.4, 41.7, -82.4, 48.3), "MN": (-97.2, 43.4, -89.5, 49.4),
    "MO": (-95.8, 36.0, -89.1, 40.6), "MS": (-91.7, 30.2, -88.1, 35.0),
    "MT": (-116.1, 44.4, -104.0, 49.0), "NC": (-84.4, 33.8, -75.4, 36.6),
    "ND": (-104.1, 45.9, -96.6, 49.0), "NE": (-104.1, 40.0, -95.3, 43.0),
    "NH": (-72.6, 42.7, -70.6, 45.3), "NJ": (-75.6, 38.9, -73.9, 41.4),
    "NM": (-109.1, 31.3, -103.0, 37.0), "NV": (-120.0, 35.0, -114.0, 42.0),
    "NY": (-79.8, 40.5, -71.9, 45.0), "OH": (-84.8, 38.4, -80.5, 42.0),
    "OK": (-103.0, 33.6, -94.4, 37.0), "OR": (-124.6, 42.0, -116.5, 46.3),
    "PA": (-80.5, 39.7, -74.7, 42.3), "PR": (-67.3, 17.9, -65.2, 18.5),
    "RI": (-71.9, 41.1, -71.1, 42.0), "SC": (-83.4, 32.0, -78.5, 35.2),
    "SD": (-104.1, 42.5, -96.4, 45.9), "TN": (-90.3, 34.9, -81.6, 36.7),
    "TX": (-106.6, 25.8, -93.5, 36.5), "UT": (-114.1, 37.0, -109.0, 42.0),
    "VA": (-83.7, 36.5, -75.2, 39.5), "VT": (-73.4, 42.7, -71.5, 45.0),
    "WA": (-124.8, 45.5, -116.9, 49.0), "WI": (-92.9, 42.5, -86.8, 47.1),
    "WV": (-82.7, 37.2, -77.7, 40.6), "WY": (-111.1, 41.0, -104.1, 45.0),
}


def _states_overlapping_bbox(
    west: float, south: float, east: float, north: float,
) -> list[str]:
    return [
        code
        for code, (w, s, e, n) in _STATE_BBOXES.items()
        if not (e < west or w > east or n < south or s > north)
    ]


def _compact_station_feature(feature: dict) -> dict | None:
    geom = feature.get("geometry") or {}
    coords = geom.get("coordinates") or [None, None]
    if len(coords) < 2 or coords[0] is None or coords[1] is None:
        return None
    props = feature.get("properties") or {}
    sid = props.get("stationIdentifier") or ""
    if not sid:
        return None
    return {
        "geometry": {"coordinates": (float(coords[0]), float(coords[1]))},
        "properties": {"stationIdentifier": str(sid), "name": str(props.get("name") or sid)},
    }


def _nws_stations_for_state(state: str) -> tuple[dict, ...]:
    hit = _NWS_STATE_CACHE.get(state)
    if hit is not None:
        return hit
    stations: list[dict] = []
    next_url: str | None = None
    for _ in range(_NWS_STATE_MAX_PAGES):
        if next_url is None:
            page = _nws_get("/stations", params={"limit": 500, "state": state})
        else:
            page = _nws_get_absolute(next_url)
        if not page:
            break
        features = page.get("features") or []
        for f in features:
            compact = _compact_station_feature(f)
            if compact is not None:
                stations.append(compact)
        if len(features) < 500:
            break
        next_url = (page.get("pagination") or {}).get("next") or None
        if not next_url:
            break
    out = tuple(stations)
    if out:
        _NWS_STATE_CACHE.set(state, out)
    return out


def _nws_stations_in_bbox(
    west: float, south: float, east: float, north: float,
) -> list[dict]:
    states = _states_overlapping_bbox(west, south, east, north)
    if not states:
        return []
    stations: list[dict] = []
    for state in states:
        stations.extend(_nws_stations_for_state(state))
    return stations


def _nws_speed_to_kt(field: dict | None) -> float | None:
    if not field:
        return None
    v = field.get("value")
    if v is None:
        return None
    unit = (field.get("unitCode") or "").lower()
    if "km_h" in unit or "kilometer" in unit:
        return float(v) * 0.539957
    if "m_s" in unit or "meter" in unit:
        return float(v) * 1.94384
    if "mile" in unit or "mph" in unit:
        return float(v) * 0.868976
    if "kn" in unit:
        return float(v)
    return float(v) * 0.539957


def _fetch_latest_obs(sid: str, name: str, lat: float, lon: float) -> LandObservation | None:
    obs = _nws_get(f"/stations/{sid}/observations/latest", timeout_s=6)
    if not obs:
        return None
    p = obs.get("properties") or {}
    wind_kt = _nws_speed_to_kt(p.get("windSpeed"))
    wind_dir = (p.get("windDirection") or {}).get("value")
    gust_kt = _nws_speed_to_kt(p.get("windGust"))
    pres_pa = (p.get("barometricPressure") or {}).get("value")
    temp_c = (p.get("temperature") or {}).get("value")
    return LandObservation(
        station_id=sid,
        name=name,
        lat=lat,
        lon=lon,
        wind_kt=round(wind_kt, 1) if wind_kt is not None else None,
        wind_dir_deg=float(wind_dir) if wind_dir is not None else None,
        gust_kt=round(gust_kt, 1) if gust_kt is not None else None,
        pressure_mb=round(pres_pa / 100.0, 1) if pres_pa else None,
        temp_f=round(_c_to_f(temp_c), 1) if temp_c is not None else None,
        observed_at=p.get("timestamp") or "",
    )


def _spatial_subsample(
    stations: list[tuple[str, str, float, float]],
    west: float, south: float, east: float, north: float,
    target: int,
) -> list[tuple[str, str, float, float]]:
    if len(stations) <= target:
        return stations
    side = max(2, math.ceil(math.sqrt(target)))
    dw = (east - west) / side
    dh = (north - south) / side
    if dw <= 0 or dh <= 0:
        return stations[:target]
    picked: dict[tuple[int, int], tuple[str, str, float, float]] = {}
    for s in sorted(stations, key=lambda x: x[0]):
        sid, name, lat, lon = s
        ix = min(side - 1, max(0, int((lon - west) / dw)))
        iy = min(side - 1, max(0, int((lat - south) / dh)))
        picked.setdefault((ix, iy), s)
    return list(picked.values())


def land_stations_in_bbox(
    west: float, south: float, east: float, north: float,
    *, max_stations: int = 80,
) -> list[LandObservation]:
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

    # Prefer K-prefixed METAR/ASOS airport stations, then fill with spatially uniform others
    airports = [c for c in all_in_bbox if c[0].startswith("K")]
    others = [c for c in all_in_bbox if not c[0].startswith("K")]
    chosen = _spatial_subsample(airports, west, south, east, north, max_stations)
    rem = max(0, max_stations - len(chosen))
    if rem > 0 and others:
        chosen.extend(_spatial_subsample(others, west, south, east, north, rem))

    out: list[LandObservation] = []
    if not chosen:
        return out
    pool = ThreadPoolExecutor(max_workers=8)
    futures = [
        pool.submit(_fetch_latest_obs, sid, name, lat, lon)
        for sid, name, lat, lon in chosen
    ]
    try:
        for fut in as_completed(futures, timeout=20):
            try:
                rec = fut.result()
                if rec is not None:
                    out.append(rec)
            except Exception:
                continue
    except TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


__all__ = [
    "BuoyObservation",
    "LandObservation",
    "buoys_in_bbox",
    "land_stations_in_bbox",
]
