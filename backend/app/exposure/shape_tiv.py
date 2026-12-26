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
   (via `county_geo()`), and scan stored location Parquet ONLY for those
   intersecting counties — never scanning or caching the full book's location
   table.
4. Ray-cast candidate locations inside the polygon(s), deduplicating across
   overlapping polygons, and keeping ILW industry exposure strictly excluded.
5. When no location Parquet is stored, report empty in-shape TIV. Do not
   invent jittered county points.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.exposure.edm_lineage import parquet_paths_for_programme
from app.exposure.edm_schema import ERT_PERILS, canonical_peril, net_tiv_column
from app.exposure.edm_store import column_as_pylist, iter_parquet_batches, numeric_or_zero
from app.exposure.hurricane_impact import CountyMeta, county_geo
from app.models.enums import is_outwards_hedge
from app.models.phase1 import ContractFull

# Strict area cap for constrained-shape location queries (matches NWM inundation).
MAX_SHAPE_AREA_DEG2 = 25.0
MAX_BBOX_AREA_DEG2 = 36.0
MAX_POLYGONS = 64
MAX_WORK = 4_000_000


@dataclass(slots=True, frozen=True)
class ShapeLocation:
    lon: float
    lat: float
    tiv_m: float
    client: str
    geoid: str
    programme_id: str = ""
    programme_name: str = ""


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


def _intersecting_counties(
    bbox: tuple[float, float, float, float],
) -> dict[str, CountyMeta]:
    """Return ONLY counties whose centroid window overlaps ``bbox``."""
    west, south, east, north = bbox
    pad = 0.15
    w, s, e, n = west - pad, south - pad, east + pad, north + pad
    out: dict[str, CountyMeta] = {}
    for geoid, meta in county_geo().items():
        if s <= meta.lat <= n and w <= meta.lon <= e:
            out[geoid] = meta
            continue
        if any(s <= lat <= n and w <= lon <= e for lat, lon in meta.samples):
            out[geoid] = meta
    return out


def _tiv_for_row(batch_cols: dict[str, list], index: int, peril: str | None) -> float:
    if peril:
        prefix = canonical_peril(peril)
        col = net_tiv_column(prefix)
        values = batch_cols.get(col) or batch_cols.get(f"{prefix}_TOTAL_TIV") or []
        if index < len(values):
            return max(0.0, numeric_or_zero(values[index]))
        return 0.0
    best = 0.0
    for prefix in ERT_PERILS:
        values = batch_cols.get(net_tiv_column(prefix)) or batch_cols.get(f"{prefix}_TOTAL_TIV") or []
        if index < len(values):
            best = max(best, numeric_or_zero(values[index]))
    return max(0.0, best)


def _iter_locations_for_counties(
    contracts: list[ContractFull],
    target_counties: dict[str, CountyMeta],
    *,
    statuses: set[str] | None = None,
    peril: str | None = None,
    bbox: tuple[float, float, float, float] | None = None,
):
    """Yield location hits from stored Parquet for intersecting counties only."""
    target_geoids = set(target_counties.keys())
    scan_cols = ["LOCID", "LATITUDE", "LONGITUDE", "GEOID", "COUNTYCODE"] + [
        net_tiv_column(p) for p in ERT_PERILS
    ] + [f"{p}_TOTAL_TIV" for p in ERT_PERILS]
    scanned_any = False
    currencies: set[str] = set()

    for c in contracts:
        if statuses and c.status.value not in statuses:
            continue
        if is_outwards_hedge(c):
            continue
        if c.structure.value == "ILW" or "industry" in c.cedent_name.lower():
            continue
        snapshots = parquet_paths_for_programme(c.programme_id, peril=peril, contract=c)
        if not snapshots:
            continue
        for client_key, parquet, currency in snapshots:
            path = Path(parquet)
            if not path.exists():
                continue
            scanned_any = True
            currencies.add(currency or c.currency or "USD")
            client_name = c.cedent_name or client_key
            for batch in iter_parquet_batches(
                path,
                columns=scan_cols,
                bbox=bbox,
                lat_col="LATITUDE",
                lon_col="LONGITUDE",
            ):
                cols = {name: column_as_pylist(batch, name) for name in batch.schema.names}
                lats = cols.get("LATITUDE") or []
                lons = cols.get("LONGITUDE") or []
                geoids = cols.get("GEOID") or [""] * batch.num_rows
                for i in range(batch.num_rows):
                    geoid = str(geoids[i] or "")
                    if not geoid or geoid not in target_geoids:
                        continue
                    tiv_m = _tiv_for_row(cols, i, peril)
                    if tiv_m <= 0:
                        continue
                    yield (
                        ShapeLocation(
                            lon=numeric_or_zero(lons[i] if i < len(lons) else 0.0),
                            lat=numeric_or_zero(lats[i] if i < len(lats) else 0.0),
                            tiv_m=tiv_m,
                            client=client_name,
                            geoid=geoid,
                            programme_id=c.programme_id,
                            programme_name=c.programme_name,
                        ),
                        scanned_any,
                        currencies,
                    )
    yield (None, scanned_any, currencies)


def _query_locations_for_counties(
    contracts: list[ContractFull],
    target_counties: dict[str, CountyMeta],
    *,
    statuses: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
    peril: str | None = None,
    bbox: tuple[float, float, float, float] | None = None,
) -> tuple[list[ShapeLocation], str, list[str]]:
    """Scan stored location Parquet ONLY for ``target_counties``.

    Kept for callers that still expect a list. Shape counting itself streams
    and does not retain every candidate location.
    """
    del linked_edm_by_prog
    if not target_counties:
        return [], "USD", []
    locs: list[ShapeLocation] = []
    scanned_any = False
    currencies: set[str] = set()
    notes: list[str] = []
    for loc, scanned_any, currencies in _iter_locations_for_counties(
        contracts,
        target_counties,
        statuses=statuses,
        peril=peril,
        bbox=bbox,
    ):
        if loc is not None:
            locs.append(loc)
    if not scanned_any:
        notes.append(
            "No location Parquet is stored for the selected programmes. "
            "In-shape TIV is 0 until an EDM location snapshot is ingested. "
            "Location rows were not invented."
        )
    if len(currencies) > 1:
        notes.append(
            "Exposure spans multiple currencies (" + ", ".join(sorted(currencies))
            + "); in-shape TIV is not combinable and is reported as 0."
        )
        return [], sorted(currencies)[0], notes
    return locs, next(iter(currencies), "USD"), notes


def count_tiv_in_shapes(
    geometries: list[dict],
    contracts: list[ContractFull],
    *,
    labels: list[str] | None = None,
    statuses: set[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
    max_area_deg2: float = MAX_SHAPE_AREA_DEG2,
    peril: str | None = None,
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
        from app.models.domain import BreadcrumbStep
        from app.services.lineage import LineageRegistry

        recorded = LineageRegistry(persist=True).record_manifest(
            run_type="SHAPE_TIV",
            input_hashes={"geometries": "none"},
            parameters={"peril": peril, "maxAreaDeg2": max_area_deg2},
            output_payload={"totalTivM": 0.0, "locationsInside": 0},
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="shape",
                    entity_id="constrained-shape",
                    label="Disaster shape",
                    content_hash="none",
                )
            ],
        )
        return {
            "totalTivM": 0.0,
            "locationsInside": 0,
            "locationsEvaluated": 0,
            "countiesQueried": 0,
            "shapeAreaDeg2": 0.0,
            "maxAreaDeg2": max_area_deg2,
            "currency": "USD",
            "synthetic": False,
            "byClient": [],
            "byProgramme": [],
            "perPolygon": [],
            "notes": ["No valid Polygon/MultiPolygon geometries supplied."],
            "manifestId": recorded.manifest_id,
            "breadcrumb": [step.model_dump(by_alias=True) for step in recorded.breadcrumb],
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

    union_bbox = (u_west, u_south, u_east, u_north)
    target_counties = _intersecting_counties(union_bbox)
    del linked_edm_by_prog

    total_vertices = sum(max(1, _vertex_count(item[1])) for item in valid)
    notes: list[str] = []
    scanned_any = False
    currencies: set[str] = set()
    evaluated = 0
    union_tiv = 0.0
    union_count = 0
    by_client: dict[str, list] = {}
    by_programme: dict[str, dict[str, Any]] = {}
    per_poly_tiv = [0.0] * len(valid)
    per_poly_count = [0] * len(valid)
    seen_union: set[tuple[str, str, str, float, float]] = set()

    if target_counties:
        for loc, scanned_any, currencies in _iter_locations_for_counties(
            contracts,
            target_counties,
            statuses=statuses,
            peril=peril,
            bbox=union_bbox,
        ):
            if loc is None:
                break
            evaluated += 1
            work = evaluated * total_vertices
            if work > MAX_WORK:
                raise ValueError(
                    f"Geometry too expensive ({work:,} ops > {MAX_WORK:,}); simplify the polygon."
                )
            hit_any = False
            for idx, (_orig, geom, (w, s, e, n), _area) in enumerate(valid):
                if w <= loc.lon <= e and s <= loc.lat <= n and point_in_geometry(loc.lon, loc.lat, geom):
                    per_poly_tiv[idx] += loc.tiv_m
                    per_poly_count[idx] += 1
                    hit_any = True
            if hit_any:
                key = (loc.programme_id, loc.client, loc.geoid, loc.lat, loc.lon)
                if key not in seen_union:
                    seen_union.add(key)
                    union_tiv += loc.tiv_m
                    union_count += 1
                    slot = by_client.setdefault(loc.client, [0.0, 0, set()])
                    slot[0] += loc.tiv_m
                    slot[1] += 1
                    if loc.programme_id:
                        slot[2].add(loc.programme_id)
                    if loc.programme_id:
                        prog = by_programme.setdefault(
                            loc.programme_id,
                            {
                                "programmeId": loc.programme_id,
                                "programmeName": loc.programme_name,
                                "cedentName": loc.client,
                                "tivM": 0.0,
                                "locations": 0,
                            },
                        )
                        prog["tivM"] += loc.tiv_m
                        prog["locations"] += 1

    if not scanned_any:
        notes.append(
            "No location Parquet is stored for the selected programmes. "
            "In-shape TIV is 0 until an EDM location snapshot is ingested. "
            "Location rows were not invented."
        )
    if len(currencies) > 1:
        notes.append(
            "Exposure spans multiple currencies (" + ", ".join(sorted(currencies))
            + "); in-shape TIV is not combinable and is reported as 0."
        )
        union_tiv = 0.0
        union_count = 0
        by_client = {}
        by_programme = {}
        per_poly_tiv = [0.0] * len(valid)
        per_poly_count = [0] * len(valid)

    currency = next(iter(currencies), "USD") if len(currencies) <= 1 else sorted(currencies)[0]
    per_poly_out = []
    for idx, (orig_idx, _geom, _bb, area) in enumerate(valid):
        per_poly_out.append(
            {
                "index": orig_idx,
                "label": labels[orig_idx] if labels and orig_idx < len(labels) else f"Shape {orig_idx + 1}",
                "areaDeg2": round(area, 4),
                "totalTivM": round(per_poly_tiv[idx], 2),
                "locationsInside": per_poly_count[idx],
                "currency": currency,
            }
        )

    by_client_list = []
    for name, vals in sorted(by_client.items(), key=lambda kv: -kv[1][0]):
        programme_ids = sorted(vals[2]) if len(vals) > 2 else []
        row = {
            "client": name,
            "tivM": round(vals[0], 2),
            "locations": vals[1],
            "currency": currency,
            "programmeIds": programme_ids,
        }
        if len(programme_ids) == 1:
            row["programmeId"] = programme_ids[0]
        by_client_list.append(row)
    by_programme_list = [
        {
            "programmeId": row["programmeId"],
            "programmeName": row["programmeName"],
            "cedentName": row["cedentName"],
            "tivM": round(row["tivM"], 2),
            "locations": row["locations"],
            "currency": currency,
        }
        for row in sorted(by_programme.values(), key=lambda r: (-r["tivM"], r["cedentName"], r["programmeId"]))
    ]

    from app.models.domain import BreadcrumbStep
    from app.services.lineage import LineageRegistry

    payload_core = {
        "totalTivM": round(union_tiv, 2),
        "locationsInside": union_count,
        "locationsEvaluated": evaluated,
        "countiesQueried": len(target_counties),
    }
    from app.db.database import get_session
    from app.db.models import ExposureSnapshotRecord

    snap_hashes: dict[str, str] = {}
    programme_ids = [c.programme_id for c in contracts]
    if programme_ids:
        with get_session() as db:
            snaps = (
                db.query(ExposureSnapshotRecord)
                .filter(ExposureSnapshotRecord.programme_id.in_(programme_ids))
                .all()
            )
            snap_hashes = {s.snapshot_id: s.content_hash or "" for s in snaps}
    recorded = LineageRegistry(persist=True).record_manifest(
        run_type="SHAPE_TIV",
        input_hashes=snap_hashes or {"shapeAreaDeg2": str(round(total_area, 4))},
        parameters={"peril": peril, "currency": currency, "maxAreaDeg2": max_area_deg2},
        output_payload=payload_core,
        breadcrumb=[
            BreadcrumbStep(
                entity_type="shape",
                entity_id="constrained-shape",
                label="Disaster shape",
                content_hash=next(iter(snap_hashes.values()), str(round(total_area, 4))),
            ),
            *[
                BreadcrumbStep(
                    entity_type="programme",
                    entity_id=c.programme_id,
                    label="Programme",
                    content_hash=next(
                        (
                            snap_hashes[sid]
                            for sid in snap_hashes
                            if snap_hashes[sid]
                        ),
                        None,
                    ),
                )
                for c in contracts
            ],
            *[
                BreadcrumbStep(
                    entity_type="snapshot",
                    entity_id=snap_id,
                    label="Location snapshot",
                    content_hash=content_hash or None,
                )
                for snap_id, content_hash in snap_hashes.items()
            ],
        ],
    )

    return {
        "totalTivM": round(union_tiv, 2),
        "locationsInside": union_count,
        "locationsEvaluated": evaluated,
        "countiesQueried": len(target_counties),
        "shapeAreaDeg2": round(total_area, 4),
        "maxAreaDeg2": max_area_deg2,
        "currency": currency,
        "synthetic": False,
        "peril": peril.strip().upper() if peril else None,
        "byClient": by_client_list,
        "byProgramme": by_programme_list,
        "perPolygon": per_poly_out,
        "notes": notes,
        "locationSource": "edm_parquet" if scanned_any else "none",
        "manifestId": recorded.manifest_id,
        "breadcrumb": [step.model_dump(by_alias=True) for step in recorded.breadcrumb],
    }


__all__ = [
    "MAX_BBOX_AREA_DEG2",
    "MAX_SHAPE_AREA_DEG2",
    "ShapeLocation",
    "count_tiv_in_shapes",
    "geometry_area_deg2",
    "point_in_geometry",
]
