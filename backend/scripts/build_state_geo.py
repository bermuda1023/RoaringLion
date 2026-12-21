"""Bake US state / territory polygons for hurricane landfall tests.

Reads Census TIGER/Line 2023 state shapefile (CONUS + DC + PR + VI) and writes
``backend/app/exposure/data/state_geo.json.gz``.

    python backend/scripts/build_state_geo.py /path/to/tl_2023_us_state.shp

The API never downloads TIGER at runtime. Rings are stored as [lon, lat] pairs
after Douglas-Peucker simplification (~0.15 nm) so barrier-island landfalls stay
inside the polygon while the host stays inside the process memory cap.
"""

from __future__ import annotations

import gzip
import json
import math
import sys
from pathlib import Path

OUT_PATH = Path(__file__).resolve().parents[1] / "app" / "exposure" / "data" / "state_geo.json.gz"
SIMPLIFY_DEG = 0.0025  # ~0.15 nm
KEEP = {
    "AL", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "ID", "IL", "IN", "IA",
    "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX",
    "UT", "VT", "VA", "WA", "WV", "WI", "WY", "PR", "VI",
}


def _perp_deg(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == 0 and dy == 0:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(pt[0] - (a[0] + t * dx), pt[1] - (a[1] + t * dy))


def _douglas_peucker(pts: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    stack = [(0, len(pts) - 1)]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    while stack:
        start, end = stack.pop()
        worst_i, worst_d = start, -1.0
        for i in range(start + 1, end):
            d = _perp_deg(pts[i], pts[start], pts[end])
            if d > worst_d:
                worst_i, worst_d = i, d
        if worst_d > tol:
            keep[worst_i] = True
            stack.append((start, worst_i))
            stack.append((worst_i, end))
    return [pts[i] for i, flag in enumerate(keep) if flag]


def _round_ring(ring: list) -> list[list[float]]:
    raw = [(float(pt[0]), float(pt[1])) for pt in ring]
    if len(raw) >= 4 and raw[0] == raw[-1]:
        simplified = _douglas_peucker(raw[:-1] + [raw[0]], SIMPLIFY_DEG)
    else:
        simplified = _douglas_peucker(raw, SIMPLIFY_DEG)
    out: list[list[float]] = []
    for lon, lat in simplified:
        pair = [round(lon, 5), round(lat, 5)]
        if not out or out[-1] != pair:
            out.append(pair)
    if out and out[0] != out[-1]:
        out.append(out[0])
    return out


def main(shp_path: Path) -> None:
    import shapefile

    reader = shapefile.Reader(str(shp_path))
    states: dict[str, list] = {}
    for sr in reader.iterShapeRecords():
        rec = sr.record.as_dict()
        usps = rec.get("STUSPS")
        if usps not in KEEP:
            continue
        geom = sr.shape.__geo_interface__
        polys = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
        baked = []
        for poly in polys:
            rings = [_round_ring(ring) for ring in poly]
            rings = [ring for ring in rings if len(ring) >= 4]
            if rings:
                baked.append(rings)
        if baked:
            states[usps] = baked
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT_PATH, "wt", encoding="utf-8") as fh:
        json.dump(
            {"source": "Census TIGER/Line 2023 tl_2023_us_state", "states": states},
            fh,
            separators=(",", ":"),
        )
    print(f"wrote {OUT_PATH} states={len(states)} bytes={OUT_PATH.stat().st_size}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python backend/scripts/build_state_geo.py tl_2023_us_state.shp")
    main(Path(sys.argv[1]))
