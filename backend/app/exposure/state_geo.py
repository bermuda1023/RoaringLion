"""US state and territory geometry for hurricane landfall and impact labels.

Polygons are Census TIGER/Line 2023 rings baked by ``backend/scripts/build_state_geo.py``.
Puerto Rico and the US Virgin Islands are US landfall jurisdictions. The British
Virgin Islands are not.

Landfall records use a short coastal snap because HURDAT2 positions are rounded
and a few US landfall coordinates sit just outside the simplified shoreline:
8 nm for the continental states, 2 nm for PR/VI. The tighter territory snap
keeps Tortola / Virgin Gorda landfalls from being labelled VI.
"""

from __future__ import annotations

import gzip
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path(__file__).resolve().parent / "data"
NM_PER_DEG_LAT = 60.0
CONUS_L_SNAP_NM = 8.0
TERRITORY_L_SNAP_NM = 2.0
TERRITORIES = frozenset({"PR", "VI"})
CROSS_STEP_NM = 4.0
# A densified crossing with no fix inside the state is accepted only when the
# interpolated centre gets at least this far inland. Marco 2020 clips Louisiana
# by about 1 nm and is rejected; Betsy 1956 crosses Puerto Rico by about 20 nm.
CROSS_CONFIRM_NM = 8.0


def _haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(min(1.0, a)))


def _pip_ring(lon: float, lat: float, ring: list[list[float]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-18) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_polygon(lat: float, lon: float, rings: list[list[list[float]]]) -> bool:
    if not rings or not _pip_ring(lon, lat, rings[0]):
        return False
    return not any(_pip_ring(lon, lat, hole) for hole in rings[1:])


def _dist_point_seg_nm(lat: float, lon: float, a: list[float], b: list[float]) -> float:
    lat0 = math.radians(lat)
    cos_lat = max(math.cos(lat0), 0.2)

    def xy(pt: list[float]) -> tuple[float, float]:
        return ((pt[0] - lon) * NM_PER_DEG_LAT * cos_lat, (pt[1] - lat) * NM_PER_DEG_LAT)

    ax, ay = xy(a)
    bx, by = xy(b)
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(ax, ay)
    t = max(0.0, min(1.0, ((-ax) * dx + (-ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(ax + t * dx, ay + t * dy)


@lru_cache(maxsize=1)
def _states() -> dict[str, dict[str, Any]]:
    path = DATA_DIR / "state_geo.json.gz"
    if not path.exists():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        raw = json.load(fh)
    out: dict[str, dict[str, Any]] = {}
    for usps, polygons in (raw.get("states") or {}).items():
        west = south = 1e9
        east = north = -1e9
        for poly in polygons:
            for lon, lat in poly[0]:
                west, east = min(west, lon), max(east, lon)
                south, north = min(south, lat), max(north, lat)
        out[usps] = {"polygons": polygons, "bbox": (west, south, east, north)}
    return out


def state_containing(lat: float, lon: float) -> str | None:
    """Return the USPS code whose polygon contains the point, else None."""
    for usps, meta in _states().items():
        west, south, east, north = meta["bbox"]
        if not (south <= lat <= north and west <= lon <= east):
            continue
        if any(_point_in_polygon(lat, lon, poly) for poly in meta["polygons"]):
            return usps
    return None


def nearest_state(lat: float, lon: float, *, max_nm: float) -> tuple[str, float] | None:
    pad = max_nm / 50.0 + 0.05
    best: tuple[str, float] | None = None
    for usps, meta in _states().items():
        west, south, east, north = meta["bbox"]
        if not (south - pad <= lat <= north + pad and west - pad <= lon <= east + pad):
            continue
        dist = 1e9
        for poly in meta["polygons"]:
            ring = poly[0]
            for i in range(len(ring) - 1):
                d = _dist_point_seg_nm(lat, lon, ring[i], ring[i + 1])
                if d < dist:
                    dist = d
        if dist <= max_nm and (best is None or dist < best[1]):
            best = (usps, dist)
    return best


def jurisdiction_for_landfall_record(lat: float, lon: float) -> str | None:
    """Map a HURDAT2 L coordinate to a US state or territory, or None if foreign."""
    inside = state_containing(lat, lon)
    if inside:
        return inside
    conus = nearest_state(lat, lon, max_nm=CONUS_L_SNAP_NM)
    if conus and conus[0] not in TERRITORIES:
        return conus[0]
    territory = nearest_state(lat, lon, max_nm=TERRITORY_L_SNAP_NM)
    if territory and territory[0] in TERRITORIES:
        return territory[0]
    return None


def _densify_segment(
    lat1: float, lon1: float, lat2: float, lon2: float, step_nm: float = CROSS_STEP_NM
) -> list[tuple[float, float]]:
    dist = _haversine_nm(lat1, lon1, lat2, lon2)
    n = max(1, int(math.ceil(dist / step_nm)))
    return [
        (lat1 + (lat2 - lat1) * (i / n), lon1 + (lon2 - lon1) * (i / n))
        for i in range(n + 1)
    ]


def _inland_nm(lat: float, lon: float, usps: str) -> float:
    meta = _states().get(usps)
    if not meta or state_containing(lat, lon) != usps:
        return 0.0
    best = 1e9
    for poly in meta["polygons"]:
        ring = poly[0]
        for i in range(len(ring) - 1):
            dist = _dist_point_seg_nm(lat, lon, ring[i], ring[i + 1])
            if dist < best:
                best = dist
    return 0.0 if best > 1e8 else best


def coastline_crossings(
    track: Iterable[Any],
    *,
    territories_only: bool = False,
) -> list[tuple[str, int, float, float, float, bool]]:
    """Return (state, wind_kt, lat, lon, inland_nm, from_water) on entry to US land.

    ``inland_nm`` is the deepest densified sample inside that state on the
    crossing segment. Wind is interpolated to the coastline sample, not the
    peak wind earlier on the segment. ``from_water`` is true when the centre
    came in from offshore. A later crossing of a state border is not another
    landfall. ``territories_only`` keeps PR/VI crossings and ignores
    continental entry.
    """
    pts = list(track)
    if len(pts) < 2:
        st = state_containing(pts[0].lat, pts[0].lon) if pts else None
        if st and (not territories_only or st in TERRITORIES):
            return [(st, int(pts[0].wind_kt), pts[0].lat, pts[0].lon, _inland_nm(pts[0].lat, pts[0].lon, st), True)]
        return []

    crossings: list[tuple[str, int, float, float, float, bool]] = []
    prev_state = state_containing(pts[0].lat, pts[0].lon)
    if prev_state and (not territories_only or prev_state in TERRITORIES):
        crossings.append(
            (prev_state, int(pts[0].wind_kt), pts[0].lat, pts[0].lon, _inland_nm(pts[0].lat, pts[0].lon, prev_state), True)
        )

    for a, b in zip(pts, pts[1:]):
        samples = _densify_segment(a.lat, a.lon, b.lat, b.lon)
        last = max(len(samples) - 1, 1)
        segment: list[tuple[str, int, float, float, float, bool]] = []
        for i, (lat, lon) in enumerate(samples):
            st = state_containing(lat, lon)
            if st and st != prev_state and (not territories_only or st in TERRITORIES):
                # A fix already on the coast is the landfall wind. Otherwise
                # interpolate, so a decayed inland fix does not set the category
                # and an earlier offshore peak is not used either.
                from_water = prev_state is None
                near = nearest_state(a.lat, a.lon, max_nm=CONUS_L_SNAP_NM)
                if from_water and near and near[0] == st:
                    wind = int(a.wind_kt)
                else:
                    frac = i / last
                    wind = int(round(a.wind_kt + (b.wind_kt - a.wind_kt) * frac))
                segment.append((st, wind, lat, lon, 0.0, from_water))
            if st and segment and segment[-1][0] == st:
                depth = _inland_nm(lat, lon, st)
                prev = segment[-1]
                if depth > prev[4]:
                    segment[-1] = (prev[0], prev[1], prev[2], prev[3], depth, prev[5])
            prev_state = st
        crossings.extend(segment)
    return crossings


def crossing_is_confirmed(state: str, inland_nm: float, track: Iterable[Any]) -> bool:
    """True when a fix is inside the state or the centre went clearly inland."""
    if any(state_containing(pt.lat, pt.lon) == state for pt in track):
        return True
    return inland_nm >= CROSS_CONFIRM_NM


def states_entered_by_track(track: Iterable[Any]) -> list[str]:
    """States whose polygon contains a best-track fix.

    Densified segments are not used here: a straight line between 6-hour fixes
    can clip a peninsula the centre never crossed (Marco 2020, Louisiana).
    """
    found: list[str] = []
    for pt in track:
        st = state_containing(pt.lat, pt.lon)
        if st and st not in found:
            found.append(st)
    return found


def territory_sample_points() -> dict[str, list[tuple[float, float]]]:
    """Sparse sample points for PR/VI, used when county geometry has no VI rows."""
    out: dict[str, list[tuple[float, float]]] = {}
    for usps in TERRITORIES:
        meta = _states().get(usps)
        if not meta:
            continue
        pts: list[tuple[float, float]] = []
        for poly in meta["polygons"]:
            ring = poly[0]
            step = max(1, len(ring) // 12)
            for lon, lat in ring[::step]:
                pts.append((lat, lon))
            # interior-ish: bbox centre if it falls inside
        west, south, east, north = meta["bbox"]
        mid = ((south + north) / 2, (west + east) / 2)
        if state_containing(mid[0], mid[1]) == usps:
            pts.append(mid)
        out[usps] = pts
    return out
