"""NASA FIRMS active-fire thermal anomalies + clustered heat footprints.

Ported from ExposureEclipse (`backend/app/services/live_wildfire.py`) to
augment RoaringLion's live wildfire overlay with satellite heat detections
and traced heat shapes. Degrades cleanly to empty lists when FIRMS_MAP_KEY
is unset or NASA FIRMS is unreachable.
"""

from __future__ import annotations

import csv
import hashlib
import math
import os
import time
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.exposure.ttl_cache import iter_bounded_lines

USER_AGENT = "RoaringLion-ExposureEclipse/1.0"
FETCH_TIMEOUT_S = 8
FIRMS_TOTAL_BUDGET_S = 14.0
FIRMS_AREA_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv"
FIRMS_SOURCES: tuple[str, ...] = ("VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "MODIS_NRT")
CONUS_BBOX: tuple[float, float, float, float] = (-125.0, 24.0, -66.5, 50.0)
FIRMS_MAX_WINDOW_DAYS = 5
FIRMS_MAX_DAYS = 30
HEAT_POINT_DISPLAY_CAP = 8000
MAX_STORED_FIRES = 12000
MAX_FIRMS_WINDOW_BYTES = 4 * 1024 * 1024
HEAT_SHAPE_CAP = 2000
HEAT_CLUSTER_GRID_DEG = 0.02
FOOTPRINT_GRID_DEG = 0.01

_CACHE_MAX_ENTRIES = 6
_FIRMS_CACHE: OrderedDict[str, tuple[float, list["ActiveFire"], str | None]] = OrderedDict()
_FIRMS_TTL_S = 30 * 60
_FIRMS_CAPPED_TTL_S = 5 * 60
_CONF_RANK = {"low": 0, "nominal": 1, "high": 2}


@dataclass(slots=True, frozen=True)
class ActiveFire:
    lat: float
    lon: float
    brightness_k: float | None
    frp_mw: float | None
    confidence: str | None
    satellite: str
    source: str
    acquired_at: str


@dataclass(slots=True, frozen=True)
class HeatShape:
    geometry: dict
    detection_count: int
    max_frp_mw: float | None
    sum_frp_mw: float | None
    first_detected_at: str | None
    last_detected_at: str | None


def _as_float(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _confidence_rank(raw: str | None) -> int:
    if raw is None:
        return 1
    v = raw.strip().lower()
    if v in ("l", "low"):
        return 0
    if v in ("n", "nominal"):
        return 1
    if v in ("h", "high"):
        return 2
    try:
        n = float(v)
        return 0 if n < 30 else (1 if n < 80 else 2)
    except ValueError:
        return 1


def _firms_windows(total_days: int) -> list[tuple[int, str | None]]:
    total_days = max(1, min(total_days, FIRMS_MAX_DAYS))
    today = datetime.now(timezone.utc).date()
    windows: list[tuple[int, str | None]] = []
    remaining = total_days
    end = today
    while remaining > 0:
        chunk = min(FIRMS_MAX_WINDOW_DAYS, remaining)
        start = end - timedelta(days=chunk - 1)
        windows.append((chunk, None if end == today else start.isoformat()))
        end = start - timedelta(days=1)
        remaining -= chunk
    return windows


def _cache_get(key: str) -> tuple[list[ActiveFire], str | None] | None:
    hit = _FIRMS_CACHE.get(key)
    if hit is None:
        return None
    expires_at, fires, note = hit
    if time.monotonic() >= expires_at:
        _FIRMS_CACHE.pop(key, None)
        return None
    _FIRMS_CACHE.move_to_end(key)
    return fires, note


def _cache_put(
    key: str,
    value: list[ActiveFire],
    *,
    note: str | None = None,
    ttl_s: float = _FIRMS_TTL_S,
) -> None:
    _FIRMS_CACHE[key] = (time.monotonic() + ttl_s, value, note)
    _FIRMS_CACHE.move_to_end(key)
    while len(_FIRMS_CACHE) > _CACHE_MAX_ENTRIES:
        _FIRMS_CACHE.popitem(last=False)


def fetch_firms_active_fires(
    *,
    map_key: str | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    day_range: int = 1,
    min_confidence: str = "nominal",
    min_frp: float = 0.0,
) -> tuple[list[ActiveFire], str | None]:
    key_val = map_key if map_key is not None else os.environ.get("FIRMS_MAP_KEY")
    if not key_val:
        return [], (
            "NASA FIRMS heat layer inactive: set FIRMS_MAP_KEY to enable "
            "VIIRS/MODIS active-fire thermal anomalies."
        )
    box = bbox or CONUS_BBOX
    day_range = max(1, min(day_range, FIRMS_MAX_DAYS))
    area = ",".join(f"{c:.4f}" for c in box)
    min_rank = _CONF_RANK.get(min_confidence, 1)

    cache_key = (
        f"{hashlib.sha256(key_val.encode()).hexdigest()[:12]}:{area}:"
        f"{day_range}:{min_confidence}:{min_frp}"
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    out: list[ActiveFire] = []
    windows = _firms_windows(day_range)
    expected = len(FIRMS_SOURCES) * len(windows)
    ok = 0
    capped = False
    deadline = time.monotonic() + FIRMS_TOTAL_BUDGET_S

    for source in FIRMS_SOURCES:
        for chunk, start_date in windows:
            budget = min(float(FETCH_TIMEOUT_S), deadline - time.monotonic())
            if budget <= 0:
                break
            url = f"{FIRMS_AREA_URL}/{key_val}/{source}/{area}/{chunk}"
            if start_date:
                url += f"/{start_date}"
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=budget) as r:
                    lines = iter_bounded_lines(r, MAX_FIRMS_WINDOW_BYTES)
                    header_line = next(lines, "")
                    if not header_line or "latitude" not in header_line.lower():
                        continue
                    ok += 1
                    fieldnames = next(csv.reader([header_line]))
                    for row in csv.DictReader(lines, fieldnames=fieldnames):
                        lat = _as_float(row.get("latitude"))
                        lon = _as_float(row.get("longitude"))
                        if lat is None or lon is None:
                            continue
                        if _confidence_rank(row.get("confidence")) < min_rank:
                            continue
                        frp = _as_float(row.get("frp"))
                        if min_frp > 0 and (frp is None or frp < min_frp):
                            continue
                        acq_date = row.get("acq_date") or ""
                        acq_time = (row.get("acq_time") or "0000").zfill(4)
                        out.append(
                            ActiveFire(
                                lat=lat,
                                lon=lon,
                                brightness_k=_as_float(row.get("bright_ti4") or row.get("brightness")),
                                frp_mw=frp,
                                confidence=row.get("confidence") or None,
                                satellite=row.get("satellite") or source,
                                source=source,
                                acquired_at=f"{acq_date}T{acq_time[:2]}:{acq_time[2:]}:00Z" if acq_date else "",
                            )
                        )
                        if len(out) >= MAX_STORED_FIRES:
                            capped = True
                            break
            except Exception:
                continue
            if capped:
                break
        if capped:
            break

    if ok == 0:
        return [], "NASA FIRMS heat layer unavailable (provider did not respond)."
    if capped:
        note = (
            f"NASA FIRMS heat is partial: capped at {MAX_STORED_FIRES:,} detections "
            f"({ok}/{expected} windows scanned)."
        )
        _cache_put(cache_key, out, note=note, ttl_s=_FIRMS_CAPPED_TTL_S)
        return out, note
    if ok < expected:
        covered = round(day_range * ok / expected)
        return out, f"NASA FIRMS heat is partial ({ok}/{expected} windows, ~{covered}d of {day_range}d)."
    _cache_put(cache_key, out, note=None, ttl_s=_FIRMS_TTL_S)
    return out, None


def _cluster_components(
    fires: list[ActiveFire], grid_deg: float,
) -> list[tuple[set[tuple[int, int]], list[ActiveFire]]]:
    cells: dict[tuple[int, int], list[ActiveFire]] = {}
    for a in fires:
        cells.setdefault((math.floor(a.lon / grid_deg), math.floor(a.lat / grid_deg)), []).append(a)
    seen: set[tuple[int, int]] = set()
    comps: list[tuple[set[tuple[int, int]], list[ActiveFire]]] = []
    for start in cells:
        if start in seen:
            continue
        stack = [start]
        seen.add(start)
        comp_cells: set[tuple[int, int]] = set()
        while stack:
            c = stack.pop()
            comp_cells.add(c)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (c[0] + dx, c[1] + dy)
                    if n in cells and n not in seen:
                        seen.add(n)
                        stack.append(n)
        comps.append((comp_cells, [a for c in comp_cells for a in cells[c]]))
    return comps


def _footprint_geometry(pts: list[ActiveFire], g: float = FOOTPRINT_GRID_DEG) -> dict | None:
    cells = {(math.floor(a.lon / g), math.floor(a.lat / g)) for a in pts}
    if not cells:
        return None
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(a: tuple[int, int], b: tuple[int, int]) -> None:
        edges.setdefault(a, []).append(b)

    for (x, y) in cells:
        if (x, y - 1) not in cells:
            add((x, y), (x + 1, y))
        if (x + 1, y) not in cells:
            add((x + 1, y), (x + 1, y + 1))
        if (x, y + 1) not in cells:
            add((x + 1, y + 1), (x, y + 1))
        if (x - 1, y) not in cells:
            add((x, y + 1), (x, y))

    def simplify(ring: list[tuple[int, int]]) -> list[list[float]]:
        out = []
        n = len(ring)
        for i in range(n):
            a, b, c = ring[(i - 1) % n], ring[i], ring[(i + 1) % n]
            if (b[0] - a[0]) * (c[1] - a[1]) != (b[1] - a[1]) * (c[0] - a[0]):
                out.append(b)
        pts_ll = [[round(vx * g, 5), round(vy * g, 5)] for (vx, vy) in (out or ring)]
        if pts_ll and pts_ll[0] != pts_ll[-1]:
            pts_ll.append(pts_ll[0])
        return pts_ll

    rings: list[list[list[float]]] = []
    while edges:
        start = next(iter(edges))
        ring = [start]
        cur = start
        guard = 0
        while True:
            nxts = edges.get(cur)
            if not nxts:
                break
            nxt = nxts.pop()
            if not nxts:
                edges.pop(cur, None)
            ring.append(nxt)
            cur = nxt
            guard += 1
            if cur == start or guard > 100_000:
                break
        if len(ring) >= 4:
            r = simplify(ring[:-1] if ring[0] == ring[-1] else ring)
            if len(r) >= 4:
                rings.append(r)
    if not rings:
        return None

    def signed_area(r: list[list[float]]) -> float:
        return sum(r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1] for i in range(len(r) - 1)) / 2.0

    areas = [signed_area(r) for r in rings]
    outers = [rings[i] for i in range(len(rings)) if areas[i] > 0]
    if not outers:
        return None
    if len(outers) == 1:
        return {"type": "Polygon", "coordinates": [outers[0]]}
    return {"type": "MultiPolygon", "coordinates": [[o] for o in outers]}


def cluster_heat_shapes(
    fires: list[ActiveFire],
    *,
    min_detections: int = 3,
    min_cells: int = 1,
) -> tuple[list[HeatShape], list[ActiveFire]]:
    if not fires:
        return [], []
    kept: list[ActiveFire] = []
    shapes: list[HeatShape] = []
    for comp_cells, pts in _cluster_components(fires, HEAT_CLUSTER_GRID_DEG):
        if len(pts) < min_detections or len(comp_cells) < min_cells:
            continue
        kept.extend(pts)
        geom = _footprint_geometry(pts)
        if geom is None:
            continue
        frps = [a.frp_mw for a in pts if a.frp_mw is not None]
        acqs = sorted(a.acquired_at for a in pts if a.acquired_at)
        shapes.append(
            HeatShape(
                geometry=geom,
                detection_count=len(pts),
                max_frp_mw=max(frps) if frps else None,
                sum_frp_mw=round(sum(frps), 1) if frps else None,
                first_detected_at=acqs[0] if acqs else None,
                last_detected_at=acqs[-1] if acqs else None,
            )
        )
    shapes.sort(key=lambda s: -s.detection_count)
    shapes = shapes[:HEAT_SHAPE_CAP]
    if len(kept) > HEAT_POINT_DISPLAY_CAP:
        stride = len(kept) / HEAT_POINT_DISPLAY_CAP
        kept = [kept[int(i * stride)] for i in range(HEAT_POINT_DISPLAY_CAP)]
    return shapes, kept


__all__ = [
    "ActiveFire",
    "CONUS_BBOX",
    "HeatShape",
    "cluster_heat_shapes",
    "fetch_firms_active_fires",
]
