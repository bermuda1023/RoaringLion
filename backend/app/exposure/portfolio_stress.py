"""Portfolio-wide deterministic stress testing & historical hurricane backtesting engine.

Runs any active/historical hurricane (HURDAT2 or custom Holland/Willoughby wind field),
wildfire, flood, or scenario preset across every programme in the sliced RoaringLion
book simultaneously:
- Evaluates true per-county peak sustained wind (mph) via the Holland/Willoughby radial
  profile along the storm track (cached per unique geography_id for speed).
- Strictly enforces geographic overlap (zero overlap -> $0).
- Evaluates each programme's Structuring Studio REGION_PERIL_FILTER DAG nodes so
  layers behind non-matching filters receive $0 and are tagged `filteredOut: true`.
- Separates ASSUMED treaties from EXTERNAL_RETRO / INTERNAL_CEDED hedges to report
  Gross Assumed Loss, Retro Recoveries, and Net Book Loss.
- Keeps ILW industry-index TIV strictly separate from client/portfolio TIV.
- Produces full slice-and-dice loss-driver rollups by County, State/Region, Programme,
  Cedent, Office, Status, and Structure.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

from pydantic import Field

from app.exposure.attribute_filter import AttributeFilters
from app.exposure.catalog import (
    SCENARIO_PRESETS,
    ExposureGeoRow,
    _attribute_scale_factor,
    _effective_region_perils,
    build_client_exposure_detail,
    geo_matches_region_set,
    industry_index_tiv_m_for_ilw,
)
from app.exposure.damage_curves import lognormal_band, resolve_curve_set
from app.exposure.hurricane_impact import (
    StormImpact,
    cached_storm_impact,
    client_county_tiv,
    county_geo,
    normalize_assumptions,
    price_county,
)
from app.exposure.shape_tiv import (
    _geom_bbox,
    _intersecting_counties,
    _tiv_for_row,
    point_in_geometry,
)
from app.exposure.edm_lineage import parquet_paths_for_programme
from app.exposure.edm_schema import ERT_PERILS, net_tiv_column
from app.exposure.edm_store import column_as_pylist, iter_parquet_batches, numeric_or_zero
from app.exposure.wildfire_radius import (
    WildfireRadiusClauseRequest,
    evaluate_wildfire_radius_clause,
)
from app.exposure.hurdat2 import (
    KT_TO_MPH,
    TrackPoint,
    fetch_hurdat2_catalog,
    affected_states_for_track,
    stress_event_title,
    max_wind_mph_at_point,
    region_perils_for_states,
)
from app.exposure.layer_calc import (
    evaluate_layer_filter_routing,
    layers_from_contract,
    normalize_event_region_perils,
    run_scenario,
)
from app.models.common import CamelModel
from app.models.enums import is_outwards_hedge
from app.models.phase1 import ContractFull


class CustomStormTrackPointIn(CamelModel):
    lat: float
    lon: float
    wind_kt: int = Field(ge=0, le=200)
    pressure_mb: int | None = None
    record_id: str = ""
    status: str = "HU"
    datetime: str = ""


class CustomStormInput(CamelModel):
    storm_id: str = "CUSTOM-STORM"
    name: str = "CUSTOM STORM"
    year: int = 2027
    landfall_state: str | None = None
    peak_wind_kt: int | None = None
    peak_wind_mph: float | None = None
    rmax_nm: float | None = None
    holland_b: float = 1.35
    forward_speed_kt: float = 12.0
    region_perils: list[str] = Field(default_factory=list)
    affected_states: list[str] = Field(default_factory=list)
    track: list[CustomStormTrackPointIn] = Field(default_factory=list)


class PortfolioStressTestRequest(CamelModel):
    # Portfolio slice-and-dice filters (matches /api/exposure/portfolio)
    statuses: list[str] | None = None
    perils: list[str] | None = None
    regions: list[str] | None = None
    offices: list[str] | None = None
    cedents: list[str] | None = None
    search: str | None = None
    occupancies: list[str] | None = None
    constructions: list[str] | None = None
    year_built: list[str] | None = None
    stories: list[str] | None = None
    coastal_bands: list[str] | None = None

    # Event definition
    event_kind: Literal["HURRICANE", "WILDFIRE", "FLOOD", "PRESET", "CUSTOM", "SHAPE", "WILDFIRE_RADIUS"] = "HURRICANE"
    event_name: str | None = None
    storm_id: str | None = None
    custom_storm: CustomStormInput | None = None
    preset_id: str | None = None
    wind_mph: float | None = Field(default=None, ge=0.0, le=250.0)
    damage_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    exposed_fraction: float | None = Field(default=None, ge=0.0, le=1.0)

    # Drawn-shape footprint (event_kind == "SHAPE")
    shape_geometry: dict[str, Any] | None = None
    shape_peril_tiv: str | None = None

    # Wildfire radius clause footprint (event_kind == "WILDFIRE_RADIUS")
    radius_center_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    radius_center_lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    radius_miles: float | None = Field(default=None, gt=0.0, le=1000.0)
    radius_use_circle_tiv: bool = False
    radius_perimeters: dict[str, Any] | None = None

    # Event loss-type tags (auto-inferred if omitted; user-editable for filter-node testing)
    event_peril: str | None = None
    event_regions: list[str] | None = None
    event_region_perils: list[str] | None = None
    curve_set_id: str | None = None
    damage_model: Literal["custom", "pcs"] = "custom"
    by_category: dict[str, dict[str, float]] | None = None


def _filter_contracts(
    contracts: list[ContractFull],
    req: PortfolioStressTestRequest,
) -> list[ContractFull]:
    from app.exposure.status_scope import resolve_exposure_statuses

    status_set, _scope = resolve_exposure_statuses(req.statuses)
    peril_set = {p.strip().upper() for p in req.perils if p.strip()} if req.perils else None
    region_set = {r.strip().upper() for r in req.regions if r.strip()} if req.regions else None
    office_set = {o.strip().upper() for o in req.offices if o.strip()} if req.offices else None
    cedent_set = {c.strip().lower() for c in req.cedents if c.strip()} if req.cedents else None
    search_l = (req.search or "").strip().lower()

    out: list[ContractFull] = []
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
        if peril_set and not {p.value for p in c.perils}.intersection(peril_set):
            continue
        if region_set:
            c_rps = _effective_region_perils(c)
            c_regs = {
                f"{rp.split('-')[0]}-{rp.split('-')[1]}" if len(rp.split("-")) >= 2 else rp
                for rp in c_rps
            }
            if not any(any(cr == r or cr.startswith(r + "-") for r in region_set) for cr in c_regs):
                continue
        out.append(c)
    return out


def _state_code_for_geo(g: ExposureGeoRow) -> str:
    if g.region.startswith("US-") and len(g.region) == 5:
        return g.region[3:]
    return g.region


def _dedup_geos(geos: list[ExposureGeoRow]) -> list[ExposureGeoRow]:
    by_gid: dict[str, ExposureGeoRow] = {}
    for g in geos:
        prev = by_gid.get(g.geography_id)
        if prev is None or g.tiv_m > prev.tiv_m:
            by_gid[g.geography_id] = g
    return list(by_gid.values())


_DEFAULT_SHAPE_DAMAGE_BY_PERIL: dict[str, float] = {
    "CS": 0.20,
    "SCS": 0.20,
    "WF": 0.35,
    "FR": 0.35,
    "FL": 0.12,
    "EQ": 0.15,
    "WS": 0.10,
}


def _shape_county_overlap_map(geom: dict[str, Any]) -> tuple[dict[str, float], list[str]]:
    """Return ({geoid: fraction_inside_shape}, sorted_usps_states) for counties touching `geom`."""
    bbox = _geom_bbox(geom)
    if bbox is None:
        return {}, []
    candidates = _intersecting_counties(bbox)
    fracs: dict[str, float] = {}
    states: set[str] = set()
    w, s, e, n = bbox
    for geoid, meta in candidates.items():
        pts = list(meta.samples) if meta.samples else [(meta.lat, meta.lon)]
        hits = sum(1 for la, lo in pts if w <= lo <= e and s <= la <= n and point_in_geometry(lo, la, geom))
        if hits > 0:
            fracs[geoid] = hits / len(pts)
            if meta.state_usps:
                states.add(meta.state_usps.upper())
        elif w <= meta.lon <= e and s <= meta.lat <= n and point_in_geometry(meta.lon, meta.lat, geom):
            fracs[geoid] = 1.0 / max(1, len(pts))
            if meta.state_usps:
                states.add(meta.state_usps.upper())
    # If the drawn polygon is very narrow (e.g. thin tornado path between county sample points),
    # include the nearest county centroid(s) whose bbox overlaps the polygon bbox with a modest footprint share.
    if not fracs and candidates:
        cx = 0.5 * (w + e)
        cy = 0.5 * (s + n)
        best_geoid = min(
            candidates.keys(),
            key=lambda g: (candidates[g].lat - cy) ** 2 + (candidates[g].lon - cx) ** 2,
        )
        fracs[best_geoid] = 0.15
        if candidates[best_geoid].state_usps:
            states.add(candidates[best_geoid].state_usps.upper())
    return fracs, sorted(states)


def _programme_shape_county_tiv(
    c: ContractFull,
    geom: dict[str, Any],
    shape_bbox: tuple[float, float, float, float],
    county_fracs: dict[str, float],
    unique_geos: list[ExposureGeoRow],
    attr_scale: float,
    peril_tiv: str | None,
    *,
    prefer_county: bool = False,
) -> tuple[list[tuple[ExposureGeoRow, float]], bool]:
    """Return ([(geo_row, exposed_tiv_m)], used_location_parquet) for one programme inside `geom`.

    prefer_county is set when an attribute filter is on. County rows already hold the
    matching insured value, and a location scan would put non-matching locations back in.
    """
    from pathlib import Path

    snapshots = [] if prefer_county else parquet_paths_for_programme(c.programme_id, peril=peril_tiv, contract=c)
    existing = [(ck, p, cur) for ck, p, cur in snapshots if Path(p).exists()]
    c_meta = county_geo()
    if existing and county_fracs:
        scan_cols = ["LOCID", "LATITUDE", "LONGITUDE", "GEOID", "COUNTYCODE"] + [
            net_tiv_column(p) for p in ERT_PERILS
        ] + [f"{p}_TOTAL_TIV" for p in ERT_PERILS]
        by_geoid: dict[str, float] = {}
        w, s, e, n = shape_bbox
        for _ck, parquet_path, _cur in existing:
            for batch in iter_parquet_batches(
                Path(parquet_path),
                columns=scan_cols,
                bbox=shape_bbox,
                lat_col="LATITUDE",
                lon_col="LONGITUDE",
            ):
                cols = {name: column_as_pylist(batch, name) for name in batch.schema.names}
                lats = cols.get("LATITUDE") or []
                lons = cols.get("LONGITUDE") or []
                geoids = cols.get("GEOID") or [""] * batch.num_rows
                for i in range(batch.num_rows):
                    la = numeric_or_zero(lats[i] if i < len(lats) else 0.0)
                    lo = numeric_or_zero(lons[i] if i < len(lons) else 0.0)
                    if not (w <= lo <= e and s <= la <= n):
                        continue
                    if not point_in_geometry(lo, la, geom):
                        continue
                    tiv_m = _tiv_for_row(cols, i, peril_tiv) * attr_scale
                    if tiv_m <= 0:
                        continue
                    geoid = str(geoids[i] or "00000")
                    by_geoid[geoid] = by_geoid.get(geoid, 0.0) + tiv_m
        rows: list[tuple[ExposureGeoRow, float]] = []
        for geoid, tiv_m in by_geoid.items():
            meta = c_meta.get(geoid)
            row = ExposureGeoRow(
                geography_id=f"US-{meta.state_usps}-{geoid}" if meta else geoid,
                name=f"{meta.name}, {meta.state_usps}" if meta else geoid,
                country="US",
                region=f"US-{meta.state_usps}" if meta else "US",
                lat=meta.lat if meta else 0.5 * (shape_bbox[1] + shape_bbox[3]),
                lon=meta.lon if meta else 0.5 * (shape_bbox[0] + shape_bbox[2]),
                region_peril=f"US-{meta.state_usps}-{peril_tiv or 'WS'}" if meta else (peril_tiv or "WS"),
                peril=peril_tiv or "WS",
                tiv_m=round(tiv_m, 4),
                building_m=0.0,
                contents_m=0.0,
                bi_m=0.0,
                location_count=0,
                coastal_band="",
            )
            rows.append((row, tiv_m))
        return rows, True

    # County-level overlap fallback when no location Parquet is stored for this programme
    rows = []
    for g in unique_geos:
        gid = g.geography_id
        geoid_key = gid.split("-")[-1] if "-" in gid else gid
        frac = county_fracs.get(geoid_key, 0.0)
        if frac <= 0.0:
            if point_in_geometry(g.lon, g.lat, geom):
                frac = 1.0
        if frac > 0.0:
            exp_tiv = g.tiv_m * attr_scale * frac
            if exp_tiv > 1e-6:
                rows.append((g, exp_tiv))
    return rows, False


def compute_drawn_shape_tiv(
    *,
    geometry: dict[str, Any],
    contracts: list[ContractFull],
    peril: str | None = None,
    statuses: list[str] | None = None,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Quick in-shape TIV preview across scoped programmes (location Parquet + county fallback)."""
    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise ValueError("shape geometry must be a GeoJSON Polygon or MultiPolygon")
    shape_bbox = _geom_bbox(geometry)
    if shape_bbox is None:
        raise ValueError("shape geometry has no coordinates")
    county_fracs, states = _shape_county_overlap_map(geometry)
    peril_norm = peril.strip().upper() if peril and peril.strip() and peril.strip().upper() != "ALL" else None
    from app.exposure.status_scope import resolve_exposure_statuses

    status_set, _scope = resolve_exposure_statuses(statuses)
    linked_map = linked_edm_by_prog or {}
    by_id = {c.programme_id: c for c in contracts}

    by_client: dict[str, dict[str, Any]] = {}
    by_programme: list[dict[str, Any]] = []
    total_tiv = 0.0
    used_parquet = False
    programmes_hit = 0
    currencies: set[str] = set()

    for c in contracts:
        if status_set and c.status.value not in status_set:
            continue
        if is_outwards_hedge(c):
            continue
        if c.structure.value == "ILW" or "industry" in c.cedent_name.lower():
            continue
        prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = linked_map.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(c, prior_contract=prior, linked_edm_override=edm_ov, linked_job_id=job_id)
        geos = [
            g for g in detail.geographies
            if not peril_norm or (g.peril or "").upper() == peril_norm or (peril_norm == "WF" and (g.peril or "").upper() == "FR")
        ]
        unique_geos = _dedup_geos(geos)
        rows, used_pq = _programme_shape_county_tiv(c, geometry, shape_bbox, county_fracs, unique_geos, 1.0, peril_norm)
        if used_pq:
            used_parquet = True
        prog_tiv = sum(t for _, t in rows)
        if prog_tiv <= 1e-6:
            continue
        currencies.add(detail.currency or c.currency or "USD")
        programmes_hit += 1
        total_tiv += prog_tiv
        slot = by_client.setdefault(
            c.cedent_name,
            {"cedentName": c.cedent_name, "tivM": 0.0, "programmeCount": 0, "programmeIds": []},
        )
        slot["tivM"] += prog_tiv
        slot["programmeCount"] += 1
        slot["programmeIds"].append(c.programme_id)
        by_programme.append(
            {
                "programmeId": c.programme_id,
                "programmeName": c.programme_name,
                "cedentName": c.cedent_name,
                "tivM": round(prog_tiv, 2),
            }
        )

    client_list = []
    for s in sorted(by_client.values(), key=lambda x: (-x["tivM"], x["cedentName"])):
        row = {
            "cedentName": s["cedentName"],
            "tivM": round(s["tivM"], 2),
            "programmeCount": s["programmeCount"],
            "programmeIds": list(s["programmeIds"]),
        }
        if len(s["programmeIds"]) == 1:
            row["programmeId"] = s["programmeIds"][0]
        client_list.append(row)
    by_programme.sort(key=lambda x: (-x["tivM"], x["cedentName"], x["programmeId"]))
    return {
        "currency": next(iter(currencies), "USD") if len(currencies) <= 1 else sorted(currencies)[0],
        "peril": peril_norm,
        "totalTivM": round(total_tiv, 2),
        "programmesImpacted": programmes_hit,
        "countiesTouched": len(county_fracs),
        "statesTouched": states,
        "locationSource": "edm_parquet" if used_parquet else "county_rollup",
        "byClient": client_list,
        "byProgramme": by_programme,
    }


def run_portfolio_stress_test(
    req: PortfolioStressTestRequest,
    contracts: list[ContractFull],
    *,
    linked_edm_by_prog: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run a deterministic event stress test / backtest across every scoped programme in the book."""
    curve, notes = resolve_curve_set(req.curve_set_id)
    scoped_contracts = _filter_contracts(contracts, req)
    by_id = {c.programme_id: c for c in contracts}
    linked_map = linked_edm_by_prog or {}

    # ── 1. Resolve event footprint (HURDAT2 / Custom Storm track / Preset / Wildfire / Flood) ──
    track_pts: tuple[TrackPoint, ...] | None = None
    rmax_override: float | None = None
    holland_b = 1.35
    fwd_speed_kt = 12.0
    event_title = req.event_name or ""
    inferred_peril: str | None = None
    inferred_regions: list[str] = []
    inferred_rps: list[str] = []
    preset = None

    shape_bbox: tuple[float, float, float, float] | None = None
    shape_county_fracs: dict[str, float] = {}
    shape_peril_tiv: str | None = None
    radius_prog_tiv: dict[str, float] = {}
    radius_center_geo: ExposureGeoRow | None = None

    if req.event_kind == "SHAPE":
        if not isinstance(req.shape_geometry, dict) or req.shape_geometry.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError("shapeGeometry (GeoJSON Polygon or MultiPolygon) is required for eventKind='SHAPE'")
        shape_bbox = _geom_bbox(req.shape_geometry)
        if shape_bbox is None:
            raise ValueError("shapeGeometry has no coordinates")
        shape_county_fracs, shape_states = _shape_county_overlap_map(req.shape_geometry)
        raw_tiv_peril = (req.shape_peril_tiv or "").strip().upper()
        shape_peril_tiv = raw_tiv_peril if raw_tiv_peril and raw_tiv_peril != "ALL" else None
        inferred_peril = (req.event_peril or shape_peril_tiv or "CS").strip().upper()
        inferred_regions = [f"US-{st}" for st in shape_states] if shape_states else ["US-MW"]
        inferred_rps = [f"{r}-{inferred_peril}" for r in inferred_regions]
        event_title = event_title or f"Custom {inferred_peril} Shape ({len(shape_county_fracs)} counties)"
    elif req.event_kind == "WILDFIRE_RADIUS":
        if req.radius_center_lat is None or req.radius_center_lon is None:
            raise ValueError("radiusCenterLat and radiusCenterLon are required for eventKind='WILDFIRE_RADIUS'")
        rad_miles = float(req.radius_miles or 150.0)
        wf_res = evaluate_wildfire_radius_clause(
            WildfireRadiusClauseRequest(
                center_lat=req.radius_center_lat,
                center_lon=req.radius_center_lon,
                radius_miles=rad_miles,
                perimeters=req.radius_perimeters,
                statuses=req.statuses,
                offices=req.offices,
                cedents=req.cedents,
                search=req.search,
            ),
            contracts,
            linked_edm_by_prog=linked_map,
            include_hedges=True,
            attr_filters=AttributeFilters(
                occupancies={x.strip().upper() for x in req.occupancies if x.strip()} if req.occupancies else None,
                constructions={x.strip() for x in req.constructions if x.strip()} if req.constructions else None,
                year_built={x.strip() for x in req.year_built if x.strip()} if req.year_built else None,
                stories={x.strip() for x in req.stories if x.strip()} if req.stories else None,
                coastal_bands={x.strip().lower() for x in req.coastal_bands if x.strip()} if req.coastal_bands else None,
            ),
        )
        for prow in wf_res["byProgramme"]:
            tiv_val = float(prow["circleTivM"] if req.radius_use_circle_tiv else prow["burningFireTivM"])
            if tiv_val > 1e-6:
                radius_prog_tiv[prow["programmeId"]] = tiv_val
        matched_states = sorted({f["state"] for f in wf_res["matchedFires"] if f.get("state")})
        inferred_peril = "WF"
        inferred_regions = [f"US-{st}" for st in matched_states] if matched_states else list(req.event_regions or ["US-CA"])
        inferred_rps = [f"{r}-WF" for r in inferred_regions]
        event_title = event_title or f"Wildfire Radius Clause ({rad_miles:.0f} mi · {wf_res['summary']['matchedFireCount']} fires)"
        radius_center_geo = ExposureGeoRow(
            geography_id=f"WF-RAD-{round(req.radius_center_lat, 2)}-{round(req.radius_center_lon, 2)}",
            name=f"Radius Center ({req.radius_center_lat:.2f}, {req.radius_center_lon:.2f})",
            country="US",
            region=inferred_regions[0] if inferred_regions else "US-CA",
            lat=req.radius_center_lat,
            lon=req.radius_center_lon,
            region_peril=inferred_rps[0] if inferred_rps else "US-CA-WF",
            peril="WF",
            tiv_m=0.0,
            building_m=0.0,
            contents_m=0.0,
            bi_m=0.0,
            location_count=0,
            coastal_band="",
        )
    elif req.event_kind == "HURRICANE":
        inferred_peril = "WS"
        if req.custom_storm and req.custom_storm.track:
            cs = req.custom_storm
            track_pts = tuple(
                TrackPoint(
                    datetime_utc=p.datetime or "2027-09-15T12:00:00Z",
                    record_id=p.record_id,
                    status=p.status,
                    lat=p.lat,
                    lon=p.lon,
                    wind_kt=p.wind_kt,
                    pressure_mb=p.pressure_mb,
                )
                for p in cs.track
            )
            rmax_override = cs.rmax_nm
            holland_b = cs.holland_b
            fwd_speed_kt = cs.forward_speed_kt
            event_title = event_title or f"Hurricane {cs.name} ({cs.year})"
            states = list(cs.affected_states) or affected_states_for_track(
                track_pts, landfall_state=cs.landfall_state
            )
            inferred_rps = list(cs.region_perils) or region_perils_for_states(states)
            inferred_regions = sorted({rp.rsplit("-", 1)[0] for rp in inferred_rps if "-" in rp})
        elif req.storm_id:
            catalog, _, _ = fetch_hurdat2_catalog()
            storm = next((s for s in catalog if s.storm_id.upper() == req.storm_id.upper()), None)
            if storm is None:
                raise KeyError(f"Unknown HURDAT2 storm '{req.storm_id}'")
            track_pts = storm.track
            event_title = event_title or stress_event_title(storm)
            states = affected_states_for_track(
                storm.track,
                landfall_state=storm.landfall_state,
                landfall_states=tuple(lf.state for lf in storm.landfalls),
            )
            inferred_rps = region_perils_for_states(states)
            inferred_regions = sorted({rp.rsplit("-", 1)[0] for rp in inferred_rps if "-" in rp})
        else:
            # Default to Ian 2022 if no storm_id specified
            catalog, _, _ = fetch_hurdat2_catalog()
            storm = next((s for s in catalog if s.storm_id == "AL092022"), catalog[0])
            track_pts = storm.track
            event_title = event_title or f"Hurricane {storm.name} ({storm.year})"
            states = affected_states_for_track(
                storm.track,
                landfall_state=storm.landfall_state,
                landfall_states=tuple(lf.state for lf in storm.landfalls),
            )
            inferred_rps = region_perils_for_states(states)
            inferred_regions = sorted({rp.rsplit("-", 1)[0] for rp in inferred_rps if "-" in rp})
    elif req.event_kind == "PRESET":
        preset = next((p for p in SCENARIO_PRESETS if p.preset_id == req.preset_id), None) if req.preset_id else SCENARIO_PRESETS[0]
        if preset is None:
            raise KeyError(f"Unknown preset '{req.preset_id}'")
        event_title = event_title or preset.name
        inferred_peril = preset.peril
        inferred_rps = list(preset.region_perils)
        inferred_regions = sorted({rp.rsplit("-", 1)[0] for rp in preset.region_perils if "-" in rp})
    elif req.event_kind == "WILDFIRE":
        event_title = event_title or "Active Wildfire Footprint"
        inferred_peril = "WF"
        inferred_regions = list(req.event_regions or ["US-CA"])
        inferred_rps = [f"{r}-WF" for r in inferred_regions]
    elif req.event_kind == "FLOOD":
        event_title = event_title or "Active Flood Alert Footprint"
        inferred_peril = "FL"
        inferred_regions = list(req.event_regions or ["US-FL", "US-TX"])
        inferred_rps = [f"{r}-FL" for r in inferred_regions]
    else:
        event_title = event_title or "Custom Portfolio Stress Event"
        inferred_peril = req.event_peril or "WS"
        inferred_regions = list(req.event_regions or ["US-FL"])
        inferred_rps = [f"{r}-{inferred_peril}" for r in inferred_regions]

    ev_peril, ev_regions, ev_rps = normalize_event_region_perils(
        event_peril=req.event_peril or inferred_peril,
        event_regions=req.event_regions if req.event_regions is not None else inferred_regions,
        event_region_perils=req.event_region_perils if req.event_region_perils is not None else (inferred_rps if req.event_regions is None and req.event_peril is None else None),
    )

    # Cache per-geography peak wind speed (mph) across the whole book
    geo_wind_cache: dict[str, float] = {}

    def _wind_mph_for_geo(g: ExposureGeoRow) -> float:
        if g.geography_id in geo_wind_cache:
            return geo_wind_cache[g.geography_id]
        if track_pts is not None:
            w = max_wind_mph_at_point(
                g.lat,
                g.lon,
                track_pts,
                rmax_override_nm=rmax_override,
                holland_b=holland_b,
                forward_speed_kt=fwd_speed_kt,
            )
        else:
            w = 0.0
        geo_wind_cache[g.geography_id] = w
        return w

    # Hurricanes run through the Exposure Eclipse county wind-field engine (area-weighted SSHWS bands).
    assumptions = normalize_assumptions(req.by_category)
    storm_impact: StormImpact | None = None
    if track_pts is not None:
        cache_id = req.storm_id or (req.custom_storm.storm_id if req.custom_storm else "storm")
        storm_impact = cached_storm_impact(cache_id, track_pts, rmax_override_nm=rmax_override)

    # Accumulators for book-level slice-and-dice
    county_accum: dict[str, dict[str, Any]] = {}
    state_accum: dict[str, dict[str, Any]] = {}
    office_accum: dict[str, dict[str, Any]] = {}
    cedent_accum: dict[str, dict[str, Any]] = {}
    status_accum: dict[str, dict[str, Any]] = {}
    structure_accum: dict[str, dict[str, Any]] = {}

    programme_rows: list[dict[str, Any]] = []
    total_book_tiv_m = 0.0
    total_exposed_tiv_m = 0.0
    total_gu_loss_m = 0.0
    gross_ceded_loss_m = 0.0
    retro_recovery_m = 0.0
    programmes_impacted = 0
    programmes_filtered_out = 0
    programmes_no_overlap = 0
    layers_attached_total = 0
    layers_exhausted_total = 0
    layers_filtered_out_total = 0

    ev_region_set = set(ev_regions)
    ev_rp_set = set(ev_rps)
    peril_filter_set = {p.strip().upper() for p in req.perils if p.strip()} if req.perils else None
    region_filter_set = {r.strip().upper() for r in req.regions if r.strip()} if req.regions else None
    occ_set = {x.strip().upper() for x in req.occupancies if x.strip()} if req.occupancies else None
    const_set = {x.strip() for x in req.constructions if x.strip()} if req.constructions else None
    yb_set = {x.strip() for x in req.year_built if x.strip()} if req.year_built else None
    st_set = {x.strip() for x in req.stories if x.strip()} if req.stories else None
    coast_set = {x.strip().lower() for x in req.coastal_bands if x.strip()} if req.coastal_bands else None
    evaluated_count = 0
    attribute_excluded_programmes = 0
    attribute_excluded_tiv_m = 0.0
    occupancy_provided = False
    demo_book_tiv_m = 0.0
    real_book_tiv_m = 0.0

    for c in scoped_contracts:
        prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = linked_map.get(c.programme_id, (None, None))
        detail = build_client_exposure_detail(
            c,
            prior_contract=prior,
            linked_edm_override=edm_ov,
            linked_job_id=job_id,
        )
        from app.exposure.attribute_filter import matched_tiv_m, programme_attribute_result

        attr_filters = AttributeFilters(
            occupancies=occ_set,
            constructions=const_set,
            year_built=yb_set,
            stories=st_set,
            coastal_bands=coast_set,
        )
        filtered_geos = [
            g
            for g in detail.geographies
            if (not peril_filter_set or g.peril in peril_filter_set)
            and geo_matches_region_set(g, region_filter_set)
        ]
        if not filtered_geos and (peril_filter_set or region_filter_set):
            continue
        if attr_filters.enabled:
            unique_probe = _dedup_geos(filtered_geos)
            facts = programme_attribute_result(
                unique_probe,
                attr_filters,
                full_tiv_m=sum(g.tiv_m for g in unique_probe),
            )
            if facts.excluded:
                attribute_excluded_programmes += 1
                attribute_excluded_tiv_m += facts.full_tiv_m
                continue
            kept: list[ExposureGeoRow] = []
            for g in filtered_geos:
                matched = matched_tiv_m(g, attr_filters)
                if matched <= 0:
                    continue
                kept.append(g.model_copy(update={"tiv_m": matched}))
            filtered_geos = kept
            if not filtered_geos:
                attribute_excluded_programmes += 1
                attribute_excluded_tiv_m += facts.full_tiv_m
                continue
        attr_scale = 1.0
        if detail.segment_tiv_m:
            occupancy_provided = True
        evaluated_count += 1
        layer_terms = layers_from_contract(c)
        unique_geos = _dedup_geos(filtered_geos)
        raw_seg = (
            {k: v for k, v in detail.segment_tiv_m.items() if k.upper() in occ_set}
            if occ_set
            else detail.segment_tiv_m
        )
        seg_total = sum(raw_seg.values()) or 1.0
        seg_weights = {seg: val / seg_total for seg, val in raw_seg.items()}

        has_ilw_layer = any(l.is_ilw for l in layer_terms)
        is_pure_ilw = (
            (bool(layer_terms) and all(l.is_ilw for l in layer_terms))
            or (not layer_terms and (c.structure.value == "ILW" or c.instrument.value == "INDUSTRY_INDEX"))
        )
        scoped_prog_tiv_m = sum(g.tiv_m for g in unique_geos) * attr_scale
        is_hedge = is_outwards_hedge(c)
        if not is_hedge:
            total_book_tiv_m += scoped_prog_tiv_m
            if detail.demo_data:
                demo_book_tiv_m += scoped_prog_tiv_m
            else:
                real_book_tiv_m += scoped_prog_tiv_m

        # Per-geography exposure & ground-up loss strictly respecting geographic overlap
        geo_losses: list[tuple[ExposureGeoRow, float, float, float]] = []  # (geo, peak_wind_mph, exp_tiv_m, gu_loss_m)
        prog_peak_wind = 0.0
        if req.event_kind == "SHAPE" and req.shape_geometry is not None and shape_bbox is not None:
            shape_rows, _ = _programme_shape_county_tiv(
                c,
                req.shape_geometry,
                shape_bbox,
                shape_county_fracs,
                unique_geos,
                attr_scale,
                shape_peril_tiv,
                prefer_county=attr_filters.enabled,
            )
            dr_shape = (
                req.damage_ratio
                if req.damage_ratio is not None
                else _DEFAULT_SHAPE_DAMAGE_BY_PERIL.get(ev_peril or "CS", 0.15)
            )
            for row, exp_tiv in shape_rows:
                gu_g = round(exp_tiv * dr_shape, 4)
                geo_losses.append((row, 0.0, round(exp_tiv, 4), gu_g))
        elif req.event_kind == "WILDFIRE_RADIUS" and radius_center_geo is not None:
            # The radius scan already kept only matching locations when a filter is on.
            rad_tiv = radius_prog_tiv.get(c.programme_id, 0.0)
            if rad_tiv > 1e-6:
                dr_wf = req.damage_ratio if req.damage_ratio is not None else 0.35
                gu_g = round(rad_tiv * dr_wf, 4)
                geo_losses.append((radius_center_geo, 0.0, round(rad_tiv, 4), gu_g))
        elif storm_impact is not None:
            county_tiv = client_county_tiv(filtered_geos, raw_seg)
            live_weights = {k: v for k, v in seg_weights.items() if v > 0}
            for ci in storm_impact.counties:
                ct = county_tiv.get(ci.geography_id)
                if ct is None or ct.tiv_m <= 0:
                    continue
                scaled_tiv = ct.tiv_m * attr_scale
                w_mph = round(ci.max_wind_kt * KT_TO_MPH, 1)
                prog_peak_wind = max(prog_peak_wind, w_mph)
                gu_g, _, _ = price_county(
                    scaled_tiv, ci, model=req.damage_model, assumptions=assumptions,
                    curve=curve, segment_weights=live_weights,
                )
                row = SimpleNamespace(
                    geography_id=ci.geography_id,
                    name=f"{ci.name}, {ci.state}",
                    region=f"US-{ci.state}",
                    lat=ci.lat,
                    lon=ci.lon,
                    tiv_m=scaled_tiv,
                )
                geo_losses.append((row, w_mph, scaled_tiv, round(gu_g, 4)))
        for g in unique_geos if (storm_impact is None and req.event_kind not in ("SHAPE", "WILDFIRE_RADIUS")) else ():
            if track_pts is not None:
                w_mph = _wind_mph_for_geo(g)
                if w_mph < 39.1:  # < 34 kt TS -> outside wind field
                    continue
                if w_mph > prog_peak_wind:
                    prog_peak_wind = w_mph
                if seg_weights:
                    dr_geo = sum(w_seg * curve.dr(seg, w_mph) for seg, w_seg in seg_weights.items())
                else:
                    dr_geo = (
                        req.damage_ratio
                        if req.damage_ratio is not None
                        else (preset.default_damage_ratio if preset else 0.04)
                    )
                exp_tiv = g.tiv_m * attr_scale
                gu_g = round(exp_tiv * dr_geo, 4)
                geo_losses.append((g, w_mph, exp_tiv, gu_g))
            else:
                # Region / state match for preset, wildfire, flood, or custom events
                g_reg = g.region.upper()
                from app.exposure.catalog import _expanded_region_set, region_peril_covers

                expanded_events = _expanded_region_set(ev_region_set) if ev_region_set else set()
                matches_region = (
                    g_reg in expanded_events
                    or any(g_reg.startswith(r + "-") for r in expanded_events)
                    or region_peril_covers(g.region_peril, ev_rp_set)
                )
                if not matches_region:
                    continue
                frac = (
                    req.exposed_fraction
                    if req.exposed_fraction is not None
                    else (preset.exposed_fraction if preset else (0.28 if req.event_kind == "WILDFIRE" else 0.25 if req.event_kind == "FLOOD" else 0.45))
                )
                exp_tiv = round(g.tiv_m * attr_scale * frac, 4)
                if req.wind_mph is not None or (preset and preset.wind_mph is not None):
                    w_mph = req.wind_mph if req.wind_mph is not None else float(preset.wind_mph or 0.0)
                    prog_peak_wind = max(prog_peak_wind, w_mph)
                    if seg_weights:
                        dr_geo = sum(w_seg * curve.dr(seg, w_mph) for seg, w_seg in seg_weights.items())
                    else:
                        dr_geo = (
                            req.damage_ratio
                            if req.damage_ratio is not None
                            else (preset.default_damage_ratio if preset else 0.04)
                        )
                else:
                    w_mph = 0.0
                    dr_geo = (
                        req.damage_ratio
                        if req.damage_ratio is not None
                        else (preset.default_damage_ratio if preset else (0.045 if req.event_kind == "WILDFIRE" else 0.03 if req.event_kind == "FLOOD" else 0.04))
                    )
                gu_g = round(exp_tiv * dr_geo, 4)
                geo_losses.append((g, w_mph, exp_tiv, gu_g))

        prog_exp_tiv = round(sum(x[2] for x in geo_losses), 4)
        prog_gu = round(sum(x[3] for x in geo_losses), 4)
        has_overlap = prog_exp_tiv > 0

        # Evaluate Structuring Studio filter nodes for this programme
        filter_routing = evaluate_layer_filter_routing(
            c,
            event_peril=ev_peril,
            event_regions=ev_regions,
            event_region_perils=ev_rps,
        )

        # Evaluate layers (ILW layers strictly use regional industry loss, never client TIV)
        ind_gu: float | None = None
        if has_overlap and (is_pure_ilw or has_ilw_layer):
            ind_tiv = industry_index_tiv_m_for_ilw(c)
            eff_dr = (prog_gu / prog_exp_tiv) if prog_exp_tiv > 0 else 0.0
            ind_gu = round(ind_tiv * min(1.0, prog_exp_tiv / max(detail.total_tiv_m, 1.0)) * eff_dr, 4)

        sc_res = run_scenario(
            layer_terms,
            gross_loss=prog_gu if has_overlap else 0.0,
            tiv=prog_exp_tiv,
            label=event_title,
            industry_gross_loss=ind_gu,
            filter_routing=filter_routing,
        )

        ceded_m = sc_res.total_ceded
        l_filtered = sum(1 for l in sc_res.layers if l.filtered_out)
        l_attached = sum(1 for l in sc_res.layers if not l.filtered_out and l.loss_to_layer > 0)
        l_exhausted = sum(1 for l in sc_res.layers if not l.filtered_out and l.exhausted)

        if not has_overlap:
            impact_status = "NO_OVERLAP"
            programmes_no_overlap += 1
        elif layer_terms and l_filtered == len(layer_terms):
            impact_status = "FILTERED_OUT"
            programmes_filtered_out += 1
        elif l_exhausted > 0:
            impact_status = "EXHAUSTED"
            programmes_impacted += 1
        elif ceded_m > 0:
            impact_status = "ATTACHED"
            programmes_impacted += 1
        else:
            impact_status = "CLEAN"

        layers_attached_total += l_attached
        layers_exhausted_total += l_exhausted
        layers_filtered_out_total += l_filtered

        if not is_hedge:
            total_exposed_tiv_m += prog_exp_tiv
            total_gu_loss_m += prog_gu
            gross_ceded_loss_m += ceded_m
        else:
            retro_recovery_m += ceded_m

        # Attribute programme's ceded loss back to contributing counties/states proportionally to county GU loss
        top_county_name: str | None = None
        if geo_losses:
            geo_losses.sort(key=lambda x: -x[3])
            top_county_name = geo_losses[0][0].name
            signed_ceded = -ceded_m if is_hedge else ceded_m
            for g, w_mph, exp_tiv, gu_g in geo_losses:
                attr_ceded = (signed_ceded * (gu_g / prog_gu)) if prog_gu > 0 else 0.0
                c_slot = county_accum.setdefault(
                    g.geography_id,
                    {
                        "geographyId": g.geography_id,
                        "name": g.name,
                        "state": _state_code_for_geo(g),
                        "region": g.region,
                        "lat": g.lat,
                        "lon": g.lon,
                        "peakWindMph": 0.0,
                        "exposedTivM": 0.0,
                        "groundUpLossM": 0.0,
                        "attributedCededLossM": 0.0,
                        "programmeCount": 0,
                        "cedents": set(),
                    },
                )
                c_slot["peakWindMph"] = max(c_slot["peakWindMph"], w_mph)
                if not is_hedge:
                    c_slot["exposedTivM"] += exp_tiv
                    c_slot["groundUpLossM"] += gu_g
                    c_slot["programmeCount"] += 1
                    c_slot["cedents"].add(c.cedent_name)
                c_slot["attributedCededLossM"] += attr_ceded

                st_code = _state_code_for_geo(g)
                s_slot = state_accum.setdefault(
                    st_code,
                    {
                        "state": st_code,
                        "region": g.region,
                        "peakWindMph": 0.0,
                        "exposedTivM": 0.0,
                        "groundUpLossM": 0.0,
                        "attributedCededLossM": 0.0,
                        "counties": set(),
                        "programmes": set(),
                    },
                )
                s_slot["peakWindMph"] = max(s_slot["peakWindMph"], w_mph)
                if not is_hedge:
                    s_slot["exposedTivM"] += exp_tiv
                    s_slot["groundUpLossM"] += gu_g
                    s_slot["counties"].add(g.geography_id)
                    s_slot["programmes"].add(c.programme_id)
                s_slot["attributedCededLossM"] += attr_ceded

        # Slice-and-dice dimension accumulators
        def _accum_dim(store: dict[str, dict[str, Any]], key: str) -> None:
            slot = store.setdefault(
                key,
                {
                    "key": key,
                    "programmeCount": 0,
                    "impactedCount": 0,
                    "exposedTivM": 0.0,
                    "groundUpLossM": 0.0,
                    "grossCededLossM": 0.0,
                    "retroRecoveryM": 0.0,
                    "netBookLossM": 0.0,
                },
            )
            slot["programmeCount"] += 1
            if ceded_m > 0:
                slot["impactedCount"] += 1
            if not is_hedge:
                slot["exposedTivM"] += prog_exp_tiv
                slot["groundUpLossM"] += prog_gu
                slot["grossCededLossM"] += ceded_m
            else:
                slot["retroRecoveryM"] += ceded_m
            slot["netBookLossM"] = max(0.0, slot["grossCededLossM"] - slot["retroRecoveryM"])

        _accum_dim(office_accum, c.office.upper())
        _accum_dim(cedent_accum, c.cedent_name)
        _accum_dim(status_accum, c.status.value)
        _accum_dim(structure_accum, c.structure.value)

        programme_rows.append(
            {
                "programmeId": c.programme_id,
                "cedentName": c.cedent_name,
                "programmeName": c.programme_name,
                "treatyYear": c.treaty_year,
                "office": c.office,
                "status": c.status.value,
                "direction": c.direction.value,
                "structure": c.structure.value,
                "currency": c.currency,
                "totalTivM": detail.total_tiv_m,
                "demoData": detail.demo_data,
                "exposedTivM": round(prog_exp_tiv, 2),
                "peakWindMph": round(prog_peak_wind, 1),
                "groundUpLossM": round(prog_gu, 2),
                "cededLossM": round(ceded_m, 2),
                "impactStatus": impact_status,
                "layersTotal": len(sc_res.layers),
                "layersAttached": l_attached,
                "layersExhausted": l_exhausted,
                "layersFilteredOut": l_filtered,
                "topCounty": top_county_name,
                "layers": [
                    {
                        "layerId": l.layer_id,
                        "layerCode": l.layer_code,
                        "layerType": l.layer_type,
                        "name": l.name,
                        "deductibleM": l.deductible,
                        "limitM": l.limit,
                        "share": l.share,
                        "lossToLayerM": l.loss_to_layer,
                        "cededLossM": l.ceded_loss,
                        "exhausted": l.exhausted,
                        "filteredOut": l.filtered_out,
                        "filterReason": l.filter_reason,
                    }
                    for l in sc_res.layers
                ],
            }
        )

    net_book_loss_m = round(max(0.0, gross_ceded_loss_m - retro_recovery_m), 2)
    programme_rows.sort(key=lambda r: (-r["cededLossM"], -r["groundUpLossM"], r["cedentName"]))

    # Finalize County & State rankings
    by_county: list[dict[str, Any]] = []
    for slot in sorted(county_accum.values(), key=lambda x: (-x["groundUpLossM"], -x["exposedTivM"])):
        share_pct = round((slot["groundUpLossM"] / total_gu_loss_m) * 100.0, 2) if total_gu_loss_m > 0 else 0.0
        by_county.append(
            {
                "geographyId": slot["geographyId"],
                "name": slot["name"],
                "state": slot["state"],
                "region": slot["region"],
                "lat": slot["lat"],
                "lon": slot["lon"],
                "peakWindMph": round(slot["peakWindMph"], 1),
                "exposedTivM": round(slot["exposedTivM"], 2),
                "groundUpLossM": round(slot["groundUpLossM"], 2),
                "attributedCededLossM": round(slot["attributedCededLossM"], 2),
                "shareOfLossPct": share_pct,
                "programmeCount": slot["programmeCount"],
                "cedents": sorted(slot["cedents"])[:6],
            }
        )

    by_state: list[dict[str, Any]] = []
    for slot in sorted(state_accum.values(), key=lambda x: (-x["groundUpLossM"], -x["exposedTivM"])):
        share_pct = round((slot["groundUpLossM"] / total_gu_loss_m) * 100.0, 2) if total_gu_loss_m > 0 else 0.0
        by_state.append(
            {
                "state": slot["state"],
                "region": slot["region"],
                "peakWindMph": round(slot["peakWindMph"], 1),
                "exposedTivM": round(slot["exposedTivM"], 2),
                "groundUpLossM": round(slot["groundUpLossM"], 2),
                "attributedCededLossM": round(slot["attributedCededLossM"], 2),
                "shareOfLossPct": share_pct,
                "countyCount": len(slot["counties"]),
                "programmeCount": len(slot["programmes"]),
            }
        )

    def _finalize_dim(store: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        rows = sorted(store.values(), key=lambda x: (-x["grossCededLossM"], -x["groundUpLossM"], x["key"]))
        return [
            {
                **r,
                "exposedTivM": round(r["exposedTivM"], 2),
                "groundUpLossM": round(r["groundUpLossM"], 2),
                "grossCededLossM": round(r["grossCededLossM"], 2),
                "retroRecoveryM": round(r["retroRecoveryM"], 2),
                "netBookLossM": round(r["netBookLossM"], 2),
            }
            for r in rows
        ]

    if not occupancy_provided:
        notes.append("Occupancy was not provided. A PCS or occupancy-curve loss is not an occupancy-adjusted result.")
    if demo_book_tiv_m > 0 and real_book_tiv_m > 0:
        notes.append(
            f"Demo data is ${demo_book_tiv_m:,.2f}M of the ${total_book_tiv_m:,.2f}M book. The rest is uploaded exposure."
        )
    elif demo_book_tiv_m > 0:
        notes.append("Demo data. Sample location rows, in the same shape as an upload.")
    return {
        "currency": "USD",
        "eventKind": req.event_kind,
        "eventName": event_title,
        "eventPeril": ev_peril,
        "eventRegions": ev_regions,
        "eventRegionPerils": ev_rps,
        "curveSetId": curve.id,
        "summary": {
            "programmesEvaluated": evaluated_count,
            "programmesImpacted": programmes_impacted,
            "programmesFilteredOut": programmes_filtered_out,
            "programmesNoOverlap": programmes_no_overlap,
            "layersAttached": layers_attached_total,
            "layersExhausted": layers_exhausted_total,
            "layersFilteredOut": layers_filtered_out_total,
            "totalBookTivM": round(total_book_tiv_m, 2),
            "demoTivM": round(demo_book_tiv_m, 2),
            "realTivM": round(real_book_tiv_m, 2),
            "occupancyProvided": occupancy_provided,
            "attributeExclusion": {
                "excludedProgrammeCount": attribute_excluded_programmes,
                "excludedTivM": round(attribute_excluded_tiv_m, 2),
            },
            "exposedTivM": round(total_exposed_tiv_m, 2),
            "totalGroundUpLossM": round(total_gu_loss_m, 2),
            "grossCededLossM": round(gross_ceded_loss_m, 2),
            "retroRecoveryM": round(retro_recovery_m, 2),
            "netBookLossM": net_book_loss_m,
            "lossBandM": lognormal_band(round(total_gu_loss_m, 2), curve.sigma_log_event),
        },
        "byCounty": by_county,
        "byState": by_state,
        "byOffice": _finalize_dim(office_accum),
        "byCedent": _finalize_dim(cedent_accum),
        "byStatus": _finalize_dim(status_accum),
        "byStructure": _finalize_dim(structure_accum),
        "programmes": programme_rows,
        "notes": notes,
    }
