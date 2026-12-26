"""Wildfire-only Radius Clause aggregation & deterministic geometry helpers.

Reinsurance wildfire contracts typically include a Radius Clause defining a single
loss occurrence as all fires burning within R miles (e.g. 150 or 200 miles) of a
chosen center point. This module:
- Computes exact haversine distances (statute miles) and generates a geodesic
  circle polygon for map rendering.
- Filters active/burning wildfire perimeters intersecting or lying within R miles
  of the user-selected center point.
- Aggregates Wildfire (WF / FR) client TIV sitting inside burning fires within
  that radius (plus total WF TIV inside the circle for context), using stored
  location-level EDM Parquet when available and county-level exposure as fallback.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from pydantic import Field

from app.exposure.catalog import build_client_exposure_detail
from app.exposure.edm_lineage import parquet_paths_for_programme
from app.exposure.edm_schema import canonical_peril, net_tiv_column
from app.exposure.edm_store import column_as_pylist, iter_parquet_batches, numeric_or_zero
from app.exposure.hurricane_impact import county_geo
from app.exposure.overlays import fetch_live_wildfire
from app.exposure.shape_tiv import (
    _geom_bbox,
    _intersecting_counties,
    point_in_geometry,
)
from app.models.common import CamelModel
from app.models.enums import is_outwards_hedge
from app.models.phase1 import ContractFull

EARTH_RADIUS_MILES = 3958.7613
MILES_PER_DEG_LAT = 69.055
WF_PERILS = frozenset({"WF", "FR"})


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in statute miles between two WGS84 points."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
    return 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(max(0.0, a))))


def geodesic_circle_polygon(
    center_lat: float,
    center_lon: float,
    radius_miles: float,
    *,
    steps: int = 72,
) -> dict[str, Any]:
    """Build a GeoJSON Polygon approximating a circle of `radius_miles` around (center_lat, center_lon)."""
    lat_r = math.radians(center_lat)
    lon_r = math.radians(center_lon)
    ang_dist = max(0.0, float(radius_miles)) / EARTH_RADIUS_MILES
    ring: list[list[float]] = []
    for i in range(steps + 1):
        brg = (2.0 * math.pi * i) / steps
        lat2 = math.asin(
            max(
                -1.0,
                min(
                    1.0,
                    math.sin(lat_r) * math.cos(ang_dist)
                    + math.cos(lat_r) * math.sin(ang_dist) * math.cos(brg),
                ),
            )
        )
        lon2 = lon_r + math.atan2(
            math.sin(brg) * math.sin(ang_dist) * math.cos(lat_r),
            math.cos(ang_dist) - math.sin(lat_r) * math.sin(lat2),
        )
        ring.append([round(math.degrees(lon2), 5), round(math.degrees(lat2), 5)])
    return {"type": "Polygon", "coordinates": [ring]}


def _iter_geom_coords(geom: dict[str, Any]):
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        for ring in coords:
            for pt in ring:
                if len(pt) >= 2:
                    yield float(pt[0]), float(pt[1])
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                for pt in ring:
                    if len(pt) >= 2:
                        yield float(pt[0]), float(pt[1])
    elif gtype == "Point" and len(coords) >= 2:
        yield float(coords[0]), float(coords[1])


def _geom_centroid_and_min_dist_miles(
    geom: dict[str, Any],
    center_lat: float,
    center_lon: float,
) -> tuple[float, float, float]:
    """Return (centroid_lat, centroid_lon, min_distance_miles_to_center)."""
    lons: list[float] = []
    lats: list[float] = []
    min_dist = float("inf")
    for lon, lat in _iter_geom_coords(geom):
        lons.append(lon)
        lats.append(lat)
        d = haversine_miles(center_lat, center_lon, lat, lon)
        if d < min_dist:
            min_dist = d
    if not lats:
        return 0.0, 0.0, float("inf")
    clat = sum(lats) / len(lats)
    clon = sum(lons) / len(lons)
    cdist = haversine_miles(center_lat, center_lon, clat, clon)
    # Also check if center itself lies inside the fire perimeter (distance = 0)
    if geom.get("type") in ("Polygon", "MultiPolygon") and point_in_geometry(center_lon, center_lat, geom):
        min_dist = 0.0
    return clat, clon, min(min_dist, cdist)


def _wf_tiv_from_batch(cols: dict[str, list], idx: int) -> float:
    """Extract Wildfire (WF / FR) net TIV ($M) from an EDM location Parquet batch."""
    best = 0.0
    for code in ("WF", "FR"):
        prefix = canonical_peril(code)
        vals = cols.get(net_tiv_column(prefix)) or cols.get(f"{prefix}_TOTAL_TIV") or []
        if idx < len(vals):
            best = max(best, numeric_or_zero(vals[idx]))
    return max(0.0, best)


def extract_matched_wildfires(
    center_lat: float,
    center_lon: float,
    radius_miles: float,
    perimeters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return all burning wildfire features intersecting or lying within `radius_miles` of center."""
    if perimeters is None:
        wf_data = fetch_live_wildfire(include_heat=True)
        perimeters = wf_data.get("perimeters") or {"type": "FeatureCollection", "features": []}

    features = perimeters.get("features") if isinstance(perimeters, dict) else []
    if not isinstance(features, list):
        features = []

    matched: list[dict[str, Any]] = []
    for idx, feat in enumerate(features):
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry")
        if not isinstance(geom, dict) or geom.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        clat, clon, min_dist = _geom_centroid_and_min_dist_miles(geom, center_lat, center_lon)
        if min_dist <= radius_miles + 1e-6:
            props = feat.get("properties") or {}
            name = str(
                props.get("name")
                or props.get("incidentName")
                or props.get("poly_IncidentName")
                or props.get("fireName")
                or f"Wildfire #{idx + 1}"
            ).strip()
            state = str(props.get("state") or props.get("attr_POOState") or "").replace("US-", "").strip().upper()
            acres = numeric_or_zero(props.get("acres") or props.get("poly_GISAcres") or 0.0)
            containment = props.get("containmentPct") if props.get("containmentPct") is not None else props.get("percentContained")
            matched.append(
                {
                    "fireId": str(props.get("id") or props.get("irwinId") or f"wf-{idx + 1}"),
                    "name": name,
                    "state": state,
                    "acres": round(acres, 1),
                    "containmentPct": round(float(containment), 1) if containment is not None else None,
                    "distanceMiles": round(min_dist, 1),
                    "lat": round(clat, 4),
                    "lon": round(clon, 4),
                    "bbox": _geom_bbox(geom) or (-180.0, -90.0, 180.0, 90.0),
                    "geometry": geom,
                }
            )
    matched.sort(key=lambda f: (f["distanceMiles"], -f["acres"], f["name"]))
    return matched


class WildfireRadiusClauseRequest(CamelModel):
    center_lat: float = Field(ge=-90.0, le=90.0)
    center_lon: float = Field(ge=-180.0, le=180.0)
    radius_miles: float = Field(default=150.0, gt=0.0, le=1000.0)
    perimeters: dict[str, Any] | None = None
    statuses: list[str] | None = None
    offices: list[str] | None = None
    cedents: list[str] | None = None
    search: str | None = None


def _row_matches_filters(cols: dict[str, list], idx: int, attr_filters) -> bool:
    if attr_filters is None or not attr_filters.enabled:
        return True
    from app.exposure.attribute_filter import _matches
    from app.exposure.rms_attributes import classify_attribute_row

    def _cell(name: str):
        vals = cols.get(name) or []
        return vals[idx] if idx < len(vals) else None

    labels = classify_attribute_row(
        year=_cell("YEARBUILT"),
        stories=_cell("NUMSTORIES"),
        constr_scheme=_cell("CONSTRSCHEME"),
        constr_code=_cell("CONSTRCODE"),
        occ_scheme=_cell("OCCSCHEME"),
        occ_code=_cell("OCCTYPE"),
        dist_coast=_cell("DISTCOAST"),
    )
    return _matches(labels, attr_filters.active())


def evaluate_wildfire_radius_clause(
    req: WildfireRadiusClauseRequest,
    contracts: list[ContractFull],
    *,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
    include_hedges: bool = False,
    attr_filters=None,
) -> dict[str, Any]:
    """Aggregate Wildfire TIV within `radius_miles` of `(center_lat, center_lon)` by client and programme.

    Reports both:
    - `burningFireTivM`: Wildfire TIV inside active burning fire perimeters within the radius.
    - `circleTivM`: Total Wildfire TIV sitting anywhere inside the radius circle.
    """
    circle_geom = geodesic_circle_polygon(req.center_lat, req.center_lon, req.radius_miles)
    circle_bbox = _geom_bbox(circle_geom)
    if circle_bbox is None:
        raise ValueError("Could not build radius circle geometry")
    matched_fires = extract_matched_wildfires(
        req.center_lat,
        req.center_lon,
        req.radius_miles,
        perimeters=req.perimeters,
    )
    target_counties = _intersecting_counties(circle_bbox)
    target_geoids = set(target_counties.keys())
    c_meta = county_geo()

    from app.exposure.status_scope import resolve_exposure_statuses

    status_set, _scope = resolve_exposure_statuses(req.statuses)
    office_set = {o.strip().upper() for o in req.offices if o.strip()} if req.offices else None
    cedent_set = {c.strip().lower() for c in req.cedents if c.strip()} if req.cedents else None
    search_l = (req.search or "").strip().lower()
    linked_map = linked_edm_by_prog or {}
    by_id = {c.programme_id: c for c in contracts}

    scan_cols = [
        "LOCID",
        "LATITUDE",
        "LONGITUDE",
        "GEOID",
        "COUNTYCODE",
        "YEARBUILT",
        "NUMSTORIES",
        "CONSTRSCHEME",
        "CONSTRCODE",
        "OCCSCHEME",
        "OCCTYPE",
        "DISTCOAST",
    ]
    for p in ("WF", "FR"):
        prefix = canonical_peril(p)
        for col in (net_tiv_column(prefix), f"{prefix}_TOTAL_TIV"):
            if col not in scan_cols:
                scan_cols.append(col)

    by_client: dict[str, dict[str, Any]] = {}
    by_programme: list[dict[str, Any]] = []
    currencies: set[str] = set()
    used_parquet = False

    # Precompute which counties overlap each matched fire (for county-level fallback)
    county_fire_frac: dict[str, tuple[float, list[str]]] = {}
    county_in_circle_frac: dict[str, float] = {}
    for geoid, meta in target_counties.items():
        pts = list(meta.samples) if meta.samples else [(meta.lat, meta.lon)]
        in_circle = sum(1 for la, lo in pts if haversine_miles(req.center_lat, req.center_lon, la, lo) <= req.radius_miles)
        if in_circle > 0:
            county_in_circle_frac[geoid] = in_circle / len(pts)
        if matched_fires and in_circle > 0:
            hit_pts = 0
            hit_names: set[str] = set()
            for la, lo in pts:
                if haversine_miles(req.center_lat, req.center_lon, la, lo) > req.radius_miles:
                    continue
                for fire in matched_fires:
                    fb = fire["bbox"]
                    if fb[0] <= lo <= fb[2] and fb[1] <= la <= fb[3] and point_in_geometry(lo, la, fire["geometry"]):
                        hit_pts += 1
                        hit_names.add(fire["name"])
                        break
            if hit_pts > 0:
                county_fire_frac[geoid] = (hit_pts / len(pts), sorted(hit_names))

    for c in contracts:
        if status_set and c.status.value not in status_set:
            continue
        if office_set and c.office.upper() not in office_set:
            continue
        if cedent_set and c.cedent_name.lower() not in cedent_set:
            continue
        if (
            search_l
            and search_l not in c.cedent_name.lower()
            and search_l not in c.programme_name.lower()
            and search_l not in c.programme_id.lower()
        ):
            continue
        if not include_hedges and is_outwards_hedge(c):
            continue
        if c.structure.value == "ILW" or "industry" in c.cedent_name.lower():
            continue

        prog_fire_tiv = 0.0
        prog_circle_tiv = 0.0
        prog_fire_locs = 0
        prog_circle_locs = 0
        prog_fires_hit: set[str] = set()
        prog_source = "county"

        snapshots = parquet_paths_for_programme(c.programme_id, peril="WF", contract=c)
        existing_snaps = [(ck, p, cur) for ck, p, cur in snapshots if Path(p).exists()]
        if existing_snaps and target_geoids:
            used_parquet = True
            prog_source = "edm_parquet"
            for _ck, parquet_path, cur in existing_snaps:
                currencies.add(cur or c.currency or "USD")
                for batch in iter_parquet_batches(
                    Path(parquet_path),
                    columns=scan_cols,
                    bbox=circle_bbox,
                    lat_col="LATITUDE",
                    lon_col="LONGITUDE",
                ):
                    cols = {name: column_as_pylist(batch, name) for name in batch.schema.names}
                    lats = cols.get("LATITUDE") or []
                    lons = cols.get("LONGITUDE") or []
                    geoids = cols.get("GEOID") or [""] * batch.num_rows
                    for i in range(batch.num_rows):
                        geoid = str(geoids[i] or "")
                        if geoid and geoid not in target_geoids:
                            continue
                        tiv_m = _wf_tiv_from_batch(cols, i)
                        if tiv_m <= 0:
                            continue
                        if not _row_matches_filters(cols, i, attr_filters):
                            continue
                        la = numeric_or_zero(lats[i] if i < len(lats) else 0.0)
                        lo = numeric_or_zero(lons[i] if i < len(lons) else 0.0)
                        if haversine_miles(req.center_lat, req.center_lon, la, lo) > req.radius_miles:
                            continue
                        prog_circle_tiv += tiv_m
                        prog_circle_locs += 1
                        for fire in matched_fires:
                            fb = fire["bbox"]
                            if fb[0] <= lo <= fb[2] and fb[1] <= la <= fb[3] and point_in_geometry(lo, la, fire["geometry"]):
                                prog_fire_tiv += tiv_m
                                prog_fire_locs += 1
                                prog_fires_hit.add(fire["name"])
                                break
        else:
            # County-level fallback for programmes without location Parquet
            prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
            edm_ov, job_id = linked_map.get(c.programme_id, (None, None))
            detail = build_client_exposure_detail(
                c,
                prior_contract=prior,
                linked_edm_override=edm_ov,
                linked_job_id=job_id,
            )
            wf_geos = [g for g in detail.geographies if (g.peril or "").upper() in WF_PERILS]
            if not wf_geos:
                continue
            currencies.add(detail.currency or c.currency or "USD")
            from app.exposure.attribute_filter import matched_tiv_m

            seen_gids: dict[str, float] = {}
            seen_locs: dict[str, int] = {}
            for g in wf_geos:
                # Match by county GEOID (last 5 digits if prefixed) or direct distance
                gid = g.geography_id
                geoid_key = gid.split("-")[-1] if "-" in gid else gid
                tiv_val = matched_tiv_m(g, attr_filters) if attr_filters is not None else g.tiv_m
                if geoid_key in seen_gids:
                    seen_gids[geoid_key] = max(seen_gids[geoid_key], tiv_val)
                    seen_locs[geoid_key] = max(seen_locs[geoid_key], int(g.location_count or 0))
                else:
                    seen_gids[geoid_key] = tiv_val
                    seen_locs[geoid_key] = int(g.location_count or 0)
            for geoid_key, tiv_val in seen_gids.items():
                if tiv_val <= 0:
                    continue
                if geoid_key in county_in_circle_frac:
                    frac_c = county_in_circle_frac[geoid_key]
                    prog_circle_tiv += tiv_val * frac_c
                    prog_circle_locs += max(1, int(round(seen_locs[geoid_key] * frac_c))) if seen_locs[geoid_key] else 0
                elif geoid_key in c_meta:
                    m = c_meta[geoid_key]
                    if haversine_miles(req.center_lat, req.center_lon, m.lat, m.lon) <= req.radius_miles:
                        prog_circle_tiv += tiv_val
                        prog_circle_locs += seen_locs[geoid_key]
                if geoid_key in county_fire_frac:
                    frac_f, fnames = county_fire_frac[geoid_key]
                    prog_fire_tiv += tiv_val * frac_f
                    prog_fire_locs += max(1, int(round(seen_locs[geoid_key] * frac_f))) if seen_locs[geoid_key] else 0
                    prog_fires_hit.update(fnames)

        if prog_circle_tiv <= 1e-6 and prog_fire_tiv <= 1e-6:
            continue

        by_programme.append(
            {
                "programmeId": c.programme_id,
                "cedentName": c.cedent_name,
                "programmeName": c.programme_name,
                "status": c.status.value,
                "burningFireTivM": round(prog_fire_tiv, 2),
                "circleTivM": round(prog_circle_tiv, 2),
                "burningFireLocations": prog_fire_locs,
                "circleLocations": prog_circle_locs,
                "matchedFires": sorted(prog_fires_hit),
                "source": prog_source,
            }
        )

        slot = by_client.setdefault(
            c.cedent_name,
            {
                "cedentName": c.cedent_name,
                "burningFireTivM": 0.0,
                "circleTivM": 0.0,
                "burningFireLocations": 0,
                "circleLocations": 0,
                "programmeCount": 0,
                "matchedFires": set(),
            },
        )
        # Max across programmes/treaty-years of the same cedent avoids double-counting renewals
        slot["burningFireTivM"] += prog_fire_tiv
        slot["circleTivM"] += prog_circle_tiv
        slot["burningFireLocations"] += prog_fire_locs
        slot["circleLocations"] += prog_circle_locs
        slot["programmeCount"] += 1
        slot["matchedFires"].update(prog_fires_hit)

    client_rows = [
        {
            "cedentName": s["cedentName"],
            "burningFireTivM": round(s["burningFireTivM"], 2),
            "circleTivM": round(s["circleTivM"], 2),
            "burningFireLocations": s["burningFireLocations"],
            "circleLocations": s["circleLocations"],
            "programmeCount": s["programmeCount"],
            "matchedFires": sorted(s["matchedFires"]),
        }
        for s in sorted(
            by_client.values(),
            key=lambda x: (-x["burningFireTivM"], -x["circleTivM"], x["cedentName"]),
        )
    ]
    by_programme.sort(key=lambda r: (-r["burningFireTivM"], -r["circleTivM"], r["cedentName"]))

    total_burning_tiv = round(sum(r["burningFireTivM"] for r in client_rows), 2)
    total_circle_tiv = round(sum(r["circleTivM"] for r in client_rows), 2)
    currency = next(iter(currencies), "USD") if len(currencies) <= 1 else sorted(currencies)[0]
    notes: list[str] = []
    if len(currencies) > 1:
        notes.append(
            f"Wildfire exposure spans multiple currencies ({', '.join(sorted(currencies))}); verify FX before combining."
        )
    if not matched_fires:
        notes.append(
            f"No active burning wildfire perimeters fall within {req.radius_miles:.0f} miles of "
            f"({req.center_lat:.3f}, {req.center_lon:.3f}). Circle WF TIV still shows total wildfire exposure inside the radius."
        )

    return {
        "currency": currency,
        "centerLat": round(req.center_lat, 5),
        "centerLon": round(req.center_lon, 5),
        "radiusMiles": round(req.radius_miles, 1),
        "circleGeoJson": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "radiusMiles": round(req.radius_miles, 1),
                        "centerLat": round(req.center_lat, 5),
                        "centerLon": round(req.center_lon, 5),
                    },
                    "geometry": circle_geom,
                }
            ],
        },
        "matchedFires": [
            {k: v for k, v in f.items() if k != "bbox"}
            for f in matched_fires
        ],
        "summary": {
            "matchedFireCount": len(matched_fires),
            "clientsImpacted": sum(1 for r in client_rows if r["burningFireTivM"] > 0),
            "clientsInCircle": len(client_rows),
            "programmesInCircle": len(by_programme),
            "totalBurningFireTivM": total_burning_tiv,
            "totalCircleTivM": total_circle_tiv,
            "locationSource": "edm_parquet" if used_parquet else "county_rollup",
        },
        "byClient": client_rows,
        "byProgramme": by_programme,
        "notes": notes,
    }
