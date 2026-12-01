"""Bake US county centroids + equal-area polygon sample points for hurricane impact.

Mirrors ExposureEclipse ``hurricane_impact.county_centroids`` / ``county_wind.sample_polygons``
but runs offline so the API never downloads the 3 MB us-atlas topojson at runtime.

    python backend/scripts/build_county_geo.py

Writes ``backend/app/exposure/data/county_geo.json.gz``:
    {"counties": [[geoid, usps, name, lat, lon, [[lat, lon], ...]], ...]}
"""

from __future__ import annotations

import gzip
import json
import math
import urllib.request
from pathlib import Path

COUNTIES_TOPO_URL = "https://cdn.jsdelivr.net/npm/us-atlas@3/counties-10m.json"
OUT_PATH = Path(__file__).resolve().parents[1] / "app" / "exposure" / "data" / "county_geo.json.gz"
MAX_SAMPLES = 36

STATE_FIPS_TO_USPS = {
    "01": "AL", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE",
    "11": "DC", "12": "FL", "13": "GA", "16": "ID", "17": "IL", "18": "IN", "19": "IA",
    "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI",
    "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH",
    "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND", "39": "OH", "40": "OK",
    "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX",
    "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY",
    "72": "PR",
}


def _decode_arcs(topology: dict) -> list[list[tuple[float, float]]]:
    sx, sy = topology["transform"]["scale"]
    tx, ty = topology["transform"]["translate"]
    out: list[list[tuple[float, float]]] = []
    for arc in topology["arcs"]:
        x = y = 0
        coords: list[tuple[float, float]] = []
        for dx, dy in arc:
            x += dx
            y += dy
            coords.append((x * sx + tx, y * sy + ty))
        out.append(coords)
    return out


def _resolve_ring(arc_ids: list[int], arcs: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    ring: list[tuple[float, float]] = []
    for i, aid in enumerate(arc_ids):
        coords = list(reversed(arcs[~aid])) if aid < 0 else arcs[aid]
        ring.extend(coords if i == 0 else coords[1:])
    return ring


def _ring_area(ring: list[tuple[float, float]]) -> float:
    a = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        a += x1 * y2 - x2 * y1
    return a * 0.5


def _centroid(outer: list[tuple[float, float]]) -> tuple[float, float]:
    a = cx = cy = 0.0
    n = len(outer)
    for i in range(n):
        x1, y1 = outer[i]
        x2, y2 = outer[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    a *= 0.5
    if abs(a) < 1e-12:
        return sum(p[1] for p in outer) / n, sum(p[0] for p in outer) / n
    return cy / (6.0 * a), cx / (6.0 * a)


def _point_in_ring(lon: float, lat: float, ring: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _samples(polygons: list[list[list[tuple[float, float]]]]) -> list[tuple[float, float]]:
    """Equal-area grid shared across every part of the county (see county_wind.sample_polygons)."""
    area = sum(abs(_ring_area(p[0])) - sum(abs(_ring_area(h)) for h in p[1:]) for p in polygons)
    step = max(0.02, min(math.sqrt(max(area, 1e-8) / 140.0), 0.12))
    pts: list[tuple[float, float]] = []
    for rings in polygons:
        outer, holes = rings[0], rings[1:]
        xs = [p[0] for p in outer]
        ys = [p[1] for p in outer]
        y = min(ys) + step * 0.5
        while y < max(ys):
            x = min(xs) + step * 0.5
            while x < max(xs):
                if _point_in_ring(x, y, outer) and not any(_point_in_ring(x, y, h) for h in holes):
                    pts.append((y, x))
                x += step
            y += step
    if len(pts) > MAX_SAMPLES:
        stride = len(pts) / MAX_SAMPLES
        pts = [pts[int(i * stride)] for i in range(MAX_SAMPLES)]
    return pts


def main() -> None:
    req = urllib.request.Request(COUNTIES_TOPO_URL, headers={"User-Agent": "Kraken-ExposureEclipse/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        topo = json.load(resp)
    arcs = _decode_arcs(topo)
    rows: list[list] = []
    for g in topo["objects"]["counties"]["geometries"]:
        if g.get("type") not in {"Polygon", "MultiPolygon"}:
            continue
        geoid = str(g.get("id", "")).zfill(5)
        usps = STATE_FIPS_TO_USPS.get(geoid[:2])
        if not usps:
            continue
        polys_arcs = [g["arcs"]] if g["type"] == "Polygon" else g["arcs"]
        polygons = [[_resolve_ring(r, arcs) for r in poly] for poly in polys_arcs]
        polygons = [p for p in polygons if p and len(p[0]) >= 3]
        if not polygons:
            continue
        biggest = max(polygons, key=lambda p: abs(_ring_area(p[0])))
        lat, lon = _centroid(biggest[0])
        pts = _samples(polygons)
        if not any(abs(p[0] - lat) < 1e-4 and abs(p[1] - lon) < 1e-4 for p in pts):
            pts.append((lat, lon))
        rows.append([
            geoid,
            usps,
            (g.get("properties") or {}).get("name", ""),
            round(lat, 4),
            round(lon, 4),
            [[round(a, 3), round(b, 3)] for a, b in pts],
        ])
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT_PATH, "wt", encoding="utf-8") as fh:
        json.dump({"source": COUNTIES_TOPO_URL, "maxSamples": MAX_SAMPLES, "counties": rows}, fh, separators=(",", ":"))
    print(f"Wrote {len(rows)} counties -> {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
