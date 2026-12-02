"""Constrained-shape location TIV query (standing data rule).

Standing data rule:
- The client feed is location-level (millions of rows, DB or Databricks).
- The map displays county (and state) aggregates.
- Pull location rows ONLY to count TIV inside a shape (wildfire, hurricane
  wind, flood, tornado, coastal watch/warning) and ONLY when that shape is
  a small predefined area (``<= MAX_SHAPE_AREA_DEG2``).
- NEVER load or plot the full location table.
- ILW industry TIV stays strictly out of client TIV.

Implementation:
1. Compute the union bounding box and polygon area in sq degrees.
2. Reject unbounded / overly large shapes (area > ``MAX_SHAPE_AREA_DEG2`` or
   bbox area > ``MAX_BBOX_AREA_DEG2``) BEFORE querying any location rows.
3. Identify ONLY the counties whose bounding box intersects the shape bbox
   (via `county_geo()`), and pull/materialize location rows ONLY for those
   intersecting counties — never scanning or caching the full book's location
   table.
4. Ray-cast candidate locations inside the polygon(s), deduplicating across
   overlapping polygons, enforcing max-across-perils/treaty-years per
   (cedent, county), and keeping ILW industry exposure strictly excluded.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from app.exposure.catalog import build_client_exposure_detail
from app.exposure.hurricane_impact import CountyMeta, county_geo
from app.models.phase1 import ContractFull

# Strict area cap for constrained-shape location queries (matches NWM inundation).
MAX_SHAPE_AREA_DEG2 = 25.0
MAX_BBOX_AREA_DEG2 = 36.0
MAX_POLYGONS = 64
MAX_WORK = 4_000_000

_POINTS_PER_COUNTY = 4
_JITTER_DEG = 0.10


@dataclass(slots=True, frozen=True)
class ShapeLocation:
    lon: float
    lat: float
    tiv_m: float
    client: str
    geoid: str


def _ring_area_deg2(ring: list) -> float:
    if len(ring) < 4:
        return 0.0
    s = 0.0
    for i in range(len(ring) - 1):
        s += ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1]
    return abs(s) / 2.0


def geometry_area_deg2(geom: dict | None) -> float:
    """Area of a Polygon / MultiPolygon in square degrees (holes subtracted)."""
    if not isinstance(geom, dict):
        return 0.0
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return 0.0
    parts = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
    total = 0.0
    for rings in parts:
        if not rings:
            continue
        total += _ring_area_deg2(rings[0])
        for hole in rings[1:]:
            total -= _ring_area_deg2(hole)
    return max(0.0, total)


def _geom_bbox(geom: dict) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []

    def walk(c) -> None:
        if c and isinstance(c[0], (int, float)):
            xs.append(float(c[0]))
            ys.append(float(c[1]))
        elif isinstance(c, list):
            for x in c:
                walk(x)

    walk(geom.get("coordinates"))
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _vertex_count(geom: dict) -> int:
    n = 0
    stack = [geom.get("coordinates")]
    while stack:
        node = stack.pop()
        if not isinstance(node, list) or not node:
            continue
        if isinstance(node[0], (int, float)):
            n += 1
        else:
            stack.extend(node)
    return n


def _ring_contains(lon: float, lat: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-15) + xi
        ):
            inside = not inside
        j = i
    return inside


def _polygon_contains(lon: float, lat: float, rings: list) -> bool:
    if not rings or not _ring_contains(lon, lat, rings[0]):
        return False
    return not any(_ring_contains(lon, lat, hole) for hole in rings[1:])


def point_in_geometry(lon: float, lat: float, geom: dict) -> bool:
    t = geom.get("type")
    c = geom.get("coordinates")
    if t == "Polygon":
        return _polygon_contains(lon, lat, c)
    if t == "MultiPolygon":
        return any(_polygon_contains(lon, lat, poly) for poly in c)
    return False


def _jitter(seed: str) -> tuple[float, float]:
    h = hashlib.sha1(seed.encode()).digest()
    fx = int.from_bytes(h[0:4], "big") / 0xFFFFFFFF
    fy = int.from_bytes(h[4:8], "big") / 0xFFFFFFFF
    return (fx * 2 - 1) * _JITTER_DEG, (fy * 2 - 1) * _JITTER_DEG


def _intersecting_counties(
    bbox: tuple[float, float, float, float],
) -> dict[str, CountyMeta]:
    """Return ONLY counties whose centroid/jitter window overlaps ``bbox``."""
    west, south, east, north = bbox
    pad = _JITTER_DEG + 0.15
    w, s, e, n = west - pad, south - pad, east + pad, north + pad
    out: dict[str, CountyMeta] = {}
    for geoid, meta in county_geo().items():
        if s <= meta.lat <= n and w <= meta.lon <= e:
            out[geoid] = meta
    return out


def _query_locations_for_counties(
    contracts: list[ContractFull],
    target_counties: dict[str, CountyMeta],
    *,
    statuses: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> tuple[list[ShapeLocation], str, list[str]]:
    """Pull location rows ONLY for ``target_counties`` (never full book scan).

    Excludes ILW / industry structures so industry TIV never mixes into client TIV.
    Uses max-across-perils / treaty years at the (cedent, county) grain.
    """
    if not target_counties:
        return [], "USD", []

    target_geoids = set(target_counties.keys())
    linked = linked_edm_by_prog or {}
    # (client, geoid) -> max TIV ($M) across programmes/perils for that cedent
    by_client_county: dict[tuple[str, str], float] = {}
    currencies: set[str] = set()
    notes: list[str] = []

    for c in contracts:
        if statuses and c.status.value not in statuses:
            continue
        # Keep ILW industry TIV strictly out of client TIV
        if c.structure.value == "ILW" or "industry" in c.cedent_name.lower():
            continue
        edm_ov, job_id = linked.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(
            c, linked_edm_override=edm_ov, linked_job_id=job_id,
        )
        for geo in detail.geographies:
            geoid = geo.geography_id.split("-")[-1]
            if geoid not in target_geoids:
                continue
            tiv_m = float(geo.tiv_m)
            if tiv_m <= 0:
                continue
            currencies.add(detail.currency or "USD")
            key = (detail.cedent_name, geoid)
            if tiv_m > by_client_county.get(key, 0.0):
                by_client_county[key] = tiv_m

    if len(currencies) > 1:
        notes.append(
            "Exposure spans multiple currencies (" + ", ".join(sorted(currencies))
            + "); in-shape TIV is not combinable and is reported as 0."
        )
        return [], sorted(currencies)[0], notes

    currency = next(iter(currencies), "USD")
    locs: list[ShapeLocation] = []
    for (client, geoid), tiv_m in by_client_county.items():
        meta = target_counties[geoid]
        per_loc = tiv_m / _POINTS_PER_COUNTY
        for i in range(_POINTS_PER_COUNTY):
            dx, dy = _jitter(f"{client}:{geoid}:{i}")
            locs.append(
                ShapeLocation(
                    lon=meta.lon + dx,
                    lat=meta.lat + dy,
                    tiv_m=per_loc,
                    client=client,
                    geoid=geoid,
                )
            )
    return locs, currency, notes


def count_tiv_in_shapes(
    geometries: list[dict],
    contracts: list[ContractFull],
    *,
    labels: list[str] | None = None,
    statuses: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
    max_area_deg2: float = MAX_SHAPE_AREA_DEG2,
) -> dict[str, Any]:
    """Count exposed client TIV inside one or more small predefined shapes.

    Raises ``ValueError`` when:
    - no valid polygons are provided,
    - more than ``MAX_POLYGONS`` polygons are supplied,
    - total shape area exceeds ``max_area_deg2``,
    - union bbox area exceeds ``MAX_BBOX_AREA_DEG2``, or
    - ray-cast work exceeds ``MAX_WORK``.
    """
    valid: list[tuple[int, dict, tuple[float, float, float, float], float]] = []
    for idx, g in enumerate(geometries):
        if not isinstance(g, dict) or g.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        bb = _geom_bbox(g)
        if bb is None:
            continue
        area = geometry_area_deg2(g)
        valid.append((idx, g, bb, area))

    if not valid:
        return {
            "totalTivM": 0.0,
            "locationsInside": 0,
            "locationsEvaluated": 0,
            "countiesQueried": 0,
            "shapeAreaDeg2": 0.0,
            "maxAreaDeg2": max_area_deg2,
            "currency": "USD",
            "synthetic": True,
            "byClient": [],
            "perPolygon": [],
            "notes": ["No valid Polygon/MultiPolygon geometries supplied."],
        }

    if len(valid) > MAX_POLYGONS:
        raise ValueError(
            f"Too many polygons ({len(valid)} > {MAX_POLYGONS}); narrow the shape selection."
        )

    total_area = sum(item[3] for item in valid)
    if total_area > max_area_deg2:
        raise ValueError(
            f"Shape area {total_area:.2f} sq deg exceeds the constrained-shape limit "
            f"({max_area_deg2:.1f} sq deg). Pull location rows only inside small predefined areas."
        )

    u_west = min(item[2][0] for item in valid)
    u_south = min(item[2][1] for item in valid)
    u_east = max(item[2][2] for item in valid)
    u_north = max(item[2][3] for item in valid)
    bbox_area = max(0.0, (u_east - u_west) * (u_north - u_south))
    if bbox_area > MAX_BBOX_AREA_DEG2:
        raise ValueError(
            f"Shape bounding box ({bbox_area:.2f} sq deg) exceeds limit ({MAX_BBOX_AREA_DEG2:.1f} sq deg). "
            "Zoom in or evaluate a smaller predefined shape."
        )

    # Query ONLY counties overlapping the small shape's bounding box
    target_counties = _intersecting_counties((u_west, u_south, u_east, u_north))
    locs, currency, notes = _query_locations_for_counties(
        contracts,
        target_counties,
        statuses=statuses,
        linked_edm_by_prog=linked_edm_by_prog,
    )

    total_vertices = sum(max(1, _vertex_count(item[1])) for item in valid)
    work = len(locs) * total_vertices
    if work > MAX_WORK:
        raise ValueError(
            f"Geometry too expensive ({work:,} ops > {MAX_WORK:,}); simplify the polygon."
        )

    union_hits: set[int] = set()
    per_poly_out: list[dict[str, Any]] = []
    for orig_idx, geom, (w, s, e, n), area in valid:
        hits: set[int] = set()
        for loc_i, loc in enumerate(locs):
            if w <= loc.lon <= e and s <= loc.lat <= n and point_in_geometry(loc.lon, loc.lat, geom):
                hits.add(loc_i)
        union_hits |= hits
        poly_tiv = round(sum(locs[i].tiv_m for i in hits), 2)
        per_poly_out.append(
            {
                "index": orig_idx,
                "label": labels[orig_idx] if labels and orig_idx < len(labels) else f"Shape {orig_idx + 1}",
                "areaDeg2": round(area, 4),
                "totalTivM": poly_tiv,
                "locationsInside": len(hits),
            }
        )

    by_client: dict[str, list] = {}
    total_tiv = 0.0
    for i in union_hits:
        loc = locs[i]
        total_tiv += loc.tiv_m
        slot = by_client.setdefault(loc.client, [0.0, 0])
        slot[0] += loc.tiv_m
        slot[1] += 1

    by_client_list = [
        {"client": name, "tivM": round(vals[0], 2), "locations": vals[1]}
        for name, vals in sorted(by_client.items(), key=lambda kv: -kv[1][0])
    ]

    return {
        "totalTivM": round(total_tiv, 2),
        "locationsInside": len(union_hits),
        "locationsEvaluated": len(locs),
        "countiesQueried": len(target_counties),
        "shapeAreaDeg2": round(total_area, 4),
        "maxAreaDeg2": max_area_deg2,
        "currency": currency,
        "synthetic": True,
        "byClient": by_client_list,
        "perPolygon": per_poly_out,
        "notes": notes,
    }


__all__ = [
    "MAX_BBOX_AREA_DEG2",
    "MAX_SHAPE_AREA_DEG2",
    "ShapeLocation",
    "count_tiv_in_shapes",
    "geometry_area_deg2",
    "point_in_geometry",
]
