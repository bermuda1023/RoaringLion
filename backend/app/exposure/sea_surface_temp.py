"""Sea-surface temperature (SST) via NOAA JPL MUR / ERDDAP.

Ported from ExposureEclipse (`backend/app/services/sea_surface_temp.py`).
Degrades cleanly to an empty grid when ERDDAP is unreachable (no invented
fallback values when the upstream provider is down).
"""

from __future__ import annotations

import urllib.request
from dataclasses import dataclass

from app.exposure.hurricane_impact import county_geo
from app.exposure.ttl_cache import TtlCache, read_bounded

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
INTENSIFICATION_THRESHOLD_C = 26.5

MUR_BASE = "https://coastwatch.pfeg.noaa.gov/erddap/griddap/jplMURSST41mday.csv"
MUR_TIMEOUT_S = 15
LAND_MASK_RADIUS_NM = 25.0
MAX_MUR_BYTES = 4 * 1024 * 1024
MAX_MUR_CACHE_BYTES = 1 * 1024 * 1024
MAX_SST_POINTS = 4000

_MUR_CACHE: TtlCache[tuple[float, float, float, float, str], str] = TtlCache(
    ttl_s=3600.0, maxsize=4,
)
_MUR_TIME_CACHE: TtlCache[str, str] = TtlCache(ttl_s=6 * 3600.0, maxsize=1)


@dataclass(slots=True, frozen=True)
class SSTPoint:
    lat: float
    lon: float
    temp_c: float
    favorable_for_intensification: bool


def _mur_stride_for_bbox(span_deg: float) -> int:
    if span_deg <= 6:
        return 5
    if span_deg <= 12:
        return 10
    if span_deg <= 25:
        return 25
    if span_deg <= 45:
        return 50
    if span_deg <= 80:
        return 80
    return 120


def latest_mur_time() -> str | None:
    """Newest monthly MUR timestamp published by ERDDAP, or None if the feed is down.

    Live SST must not pin a historical month. A failed lookup is not cached,
    so the next request can try again.
    """
    hit = _MUR_TIME_CACHE.get("latest")
    if hit:
        return hit
    url = f"{MUR_BASE}?time[(last)]"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=MUR_TIMEOUT_S) as r:
            body = read_bounded(r, 64 * 1024).decode("utf-8", errors="replace")
    except Exception:
        return None
    found: str | None = None
    for line in body.splitlines():
        token = line.strip().strip('"')
        if len(token) >= 20 and token[0:4].isdigit() and "T" in token:
            found = token if token.endswith("Z") else token + "Z"
    if not found:
        return None
    _MUR_TIME_CACHE.set("latest", found)
    return found


def _mur_csv(west: float, south: float, east: float, north: float, time_iso: str) -> str | None:
    key = (round(west, 2), round(south, 2), round(east, 2), round(north, 2), time_iso)
    hit = _MUR_CACHE.get(key)
    if hit is not None:
        return hit
    span = max(east - west, north - south)
    stride = _mur_stride_for_bbox(span)
    url = (
        f"{MUR_BASE}?sst[({time_iso})]"
        f"[({south}):{stride}:({north})]"
        f"[({west}):{stride}:({east})]"
    )
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=MUR_TIMEOUT_S) as r:
            raw = read_bounded(r, MAX_MUR_BYTES)
            body = raw.decode("utf-8", errors="replace")
    except Exception:
        return None
    if body and len(raw) <= MAX_MUR_CACHE_BYTES:
        _MUR_CACHE.set(key, body)
    return body


def _is_us_land(lat: float, lon: float, county_grid: dict) -> bool:
    if not (15.0 <= lat <= 50.0 and -125.0 <= lon <= -65.0):
        return False
    deg = LAND_MASK_RADIUS_NM / 50.0
    lat_lo, lat_hi = lat - deg, lat + deg
    lon_lo, lon_hi = lon - deg, lon + deg
    for c in county_grid.values():
        if not (lat_lo <= c.lat <= lat_hi and lon_lo <= c.lon <= lon_hi):
            continue
        dlat = lat - c.lat
        dlon = lon - c.lon
        if (dlat * dlat + dlon * dlon) ** 0.5 * 60 <= LAND_MASK_RADIUS_NM:
            return True
    return False


def _drop_us_land(cells: list[SSTPoint]) -> list[SSTPoint]:
    grid = county_geo()
    if not grid:
        return cells
    return [p for p in cells if not _is_us_land(p.lat, p.lon, grid)]


def sst_field(
    bbox: tuple[float, float, float, float],
    *,
    time_iso: str | None = None,
) -> tuple[list[SSTPoint], str]:
    """Fetch the latest JPL MUR SST field via NOAA ERDDAP.

    ``time_iso`` overrides the lookup for tests. Returns ``(points, "mur")``
    on success, or ``([], "unavailable")`` when the time index or the grid
    cannot be read. A down feed does not invent a historical or synthetic field.
    """
    when = time_iso or latest_mur_time()
    if not when:
        return [], "unavailable"
    west, south, east, north = bbox
    body = _mur_csv(west, south, east, north, when)
    if not body:
        return [], "unavailable"

    pts: list[SSTPoint] = []
    for line in body.splitlines()[2:]:
        cols = line.split(",")
        if len(cols) < 4:
            continue
        try:
            lat = float(cols[1])
            lon = float(cols[2])
            sst_str = cols[3].strip()
            if not sst_str or sst_str == "NaN":
                continue
            t = float(sst_str)
        except ValueError:
            continue
        pts.append(
            SSTPoint(
                lat=round(lat, 3),
                lon=round(lon, 3),
                temp_c=round(t, 2),
                favorable_for_intensification=t >= INTENSIFICATION_THRESHOLD_C,
            )
        )
        if len(pts) >= MAX_SST_POINTS:
            break
    if not pts:
        return [], "unavailable"
    return _drop_us_land(pts), "mur"


def clear_cache() -> None:
    _MUR_CACHE.clear()
    _MUR_TIME_CACHE.clear()


__all__ = [
    "INTENSIFICATION_THRESHOLD_C",
    "SSTPoint",
    "clear_cache",
    "latest_mur_time",
    "sst_field",
]
