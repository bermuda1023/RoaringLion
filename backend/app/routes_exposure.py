"""Unified Exposure Eclipse (Peril Vista) API routes embedded in RoaringLion.

Serves:
- GET  /api/exposure/portfolio                 -> book-wide exposure map & rollup
- GET  /api/exposure/clients                   -> all RoaringLion clients & programmes with TIV
- GET  /api/exposure/programmes/{programme_id} -> per-deal map geographies, TIV & layers
- GET  /api/exposure/damage-curves             -> PCS-calibrated damage curve sets
- GET  /api/exposure/presets                   -> deterministic storm/event footprint presets
- POST /api/exposure/push-through-layers       -> push TIV & deterministic loss through client layers
- POST /api/calc/layers                        -> Exposure Eclipse-compatible generic XOL layer calc
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import Field

from app.exposure.catalog import (
    SCENARIO_PRESETS,
    ExposureClientDetail,
    ExposureClientSummary,
    ScenarioPreset,
    build_client_exposure_detail,
    build_portfolio_exposure_rollup,
    build_portfolio_geography_detail,
    build_programme_geography_detail,
)
from app.exposure.damage_curves import default_curve_set, load_curve_sets
from app.exposure.hurdat2 import generate_parametric_wind_field
from app.exposure.overlays import (
    build_industry_exposure_payload,
    fetch_live_flood,
    fetch_live_wildfire,
    list_hurricane_tracks,
    load_hazard_grid,
)
from app.exposure.impact_payload import HurricaneImpactRequest, build_hurricane_impact
from app.exposure.portfolio_stress import (
    PortfolioStressTestRequest,
    compute_drawn_shape_tiv,
    run_portfolio_stress_test,
)
from app.exposure.wildfire_radius import (
    WildfireRadiusClauseRequest,
    evaluate_wildfire_radius_clause,
)
from app.exposure.recon import fetch_live_recon
from app.exposure.engine import (
    PushExposureRequest,
    PushExposureResponse,
    push_exposure_through_layers,
)
from app.exposure.layer_calc import (
    DEFAULT_SWEEP_DAMAGE_RATIOS,
    LayerTerms,
    run_scenario,
    run_sweep,
)
from app.models.common import CamelModel
from app.services.contracts import ContractStore
from app.services.lineage import LineageRegistry


# ── Exposure Eclipse-compatible /api/calc/layers wire models ──


class CalcLayerTermsIn(CamelModel):
    deductible: float = Field(ge=0)
    limit: float = Field(gt=0)
    share: float = Field(default=1.0, ge=0.0, le=1.0)
    name: str | None = None


class CalcScenarioIn(CamelModel):
    gross_loss: float | None = Field(default=None, ge=0)
    tiv: float | None = Field(default=None, ge=0)
    damage_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    label: str | None = None


class CalcLayerOutcomeOut(CamelModel):
    name: str | None
    deductible: float
    limit: float
    share: float
    loss_to_layer: float
    ceded_loss: float
    exhausted: bool


class CalcScenarioResultOut(CamelModel):
    label: str | None
    tiv: float | None
    damage_ratio: float | None
    ground_up_loss: float
    layers: list[CalcLayerOutcomeOut]
    total_ceded: float
    cedent_net_loss: float


class LayerCalcRequest(CamelModel):
    layers: list[CalcLayerTermsIn]
    scenarios: list[CalcScenarioIn] = Field(default_factory=list)
    sweep_tiv: float | None = Field(default=None, ge=0)


class WindFieldGenerateRequest(CamelModel):
    storm_id: str | None = None
    name: str | None = None
    landfall_lat: float | None = Field(default=None, ge=-60.0, le=65.0)
    landfall_lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    heading_deg: float = Field(default=330.0, ge=0.0, le=360.0)
    forward_speed_kt: float = Field(default=12.0, ge=1.0, le=50.0)
    peak_wind_kt: int = Field(default=130, ge=34, le=185)
    central_pressure_mb: int | None = Field(default=None, ge=850, le=1020)
    rmax_nm: float | None = Field(default=None, ge=5.0, le=120.0)
    holland_b: float = Field(default=1.35, ge=0.8, le=2.5)


class LayerCalcResponse(CamelModel):
    scenarios: list[CalcScenarioResultOut]


def create_exposure_router(
    *,
    contract_store: ContractStore,
    lineage: LineageRegistry,
    get_linked_edm_map: Callable[[], dict[str, tuple[str, str]]] | None = None,
) -> APIRouter:
    router = APIRouter(tags=["exposure-eclipse"])

    def _edm_map() -> dict[str, tuple[str, str]]:
        return get_linked_edm_map() if get_linked_edm_map else {}

    @router.get("/api/exposure/portfolio")
    def get_portfolio_exposure(
        statuses: str | None = Query(default=None, description="Comma-separated statuses (e.g. BOUND,QUOTED) or ALL"),
        peril: str | None = Query(default=None),
        perils: str | None = Query(default=None, description="Comma-separated perils (e.g. WS,EQ)"),
        region_peril: str | None = Query(default=None, alias="regionPeril"),
        regions: str | None = Query(default=None, description="Comma-separated regions (e.g. US-FL,EU-DE)"),
        office: str | None = Query(default=None),
        offices: str | None = Query(default=None, description="Comma-separated offices (e.g. BDA,LON)"),
        cedents: str | None = Query(default=None, description="Comma-separated cedent names"),
        search: str | None = Query(default=None),
        occupancies: str | None = Query(default=None, description="Comma-separated occupancies (RESIDENTIAL,COMMERCIAL,INDUSTRIAL,AUTO)"),
        constructions: str | None = Query(default=None, description="Comma-separated build materials (Wood,Masonry,Reinforced Concrete,Steel)"),
        year_built: str | None = Query(default=None, alias="yearBuilt", description="Comma-separated property age bands"),
        stories: str | None = Query(default=None, description="Comma-separated story bands"),
        coastal_bands: str | None = Query(default=None, alias="coastalBands", description="Comma-separated distance-to-coast bands"),
    ) -> dict:
        from app.exposure.status_scope import ACTIVE_SCOPE_LABEL, resolve_exposure_statuses

        contracts = contract_store.list_contracts()
        status_set, status_scope = resolve_exposure_statuses(statuses)
        peril_set = {p.strip().upper() for p in perils.split(",") if p.strip()} if perils else None
        region_set = {r.strip().upper() for r in regions.split(",") if r.strip()} if regions else None
        office_set = {o.strip().upper() for o in offices.split(",") if o.strip()} if offices else None
        cedent_set = {c.strip() for c in cedents.split(",") if c.strip()} if cedents else None
        occ_set = {x.strip().upper() for x in occupancies.split(",") if x.strip()} if occupancies else None
        const_set = {x.strip() for x in constructions.split(",") if x.strip()} if constructions else None
        yb_set = {x.strip() for x in year_built.split(",") if x.strip()} if year_built else None
        st_set = {x.strip() for x in stories.split(",") if x.strip()} if stories else None
        coast_set = {x.strip() for x in coastal_bands.split(",") if x.strip()} if coastal_bands else None
        rollup = build_portfolio_exposure_rollup(
            contracts,
            statuses=status_set,
            peril=peril,
            perils=peril_set,
            region_peril=region_peril,
            regions=region_set,
            office=office,
            offices=office_set,
            cedents=cedent_set,
            search=search,
            occupancies=occ_set,
            constructions=const_set,
            year_built=yb_set,
            stories=st_set,
            coastal_bands=coast_set,
            linked_edm_by_prog=_edm_map(),
        )
        rollup["statusScope"] = status_scope
        rollup["statusScopeLabel"] = (
            ACTIVE_SCOPE_LABEL
            if status_scope == "active"
            else "Selected statuses, including expired, declined, or NTU when those are selected."
        )
        return rollup

    @router.get("/api/exposure/portfolio/geography/{geography_id}")
    def get_portfolio_geography_detail(
        geography_id: str,
        statuses: str | None = Query(default=None),
        perils: str | None = Query(default=None),
        regions: str | None = Query(default=None),
        offices: str | None = Query(default=None),
        cedents: str | None = Query(default=None),
        search: str | None = Query(default=None),
        occupancies: str | None = Query(default=None),
        constructions: str | None = Query(default=None),
        year_built: str | None = Query(default=None, alias="yearBuilt"),
        stories: str | None = Query(default=None),
        coastal_bands: str | None = Query(default=None, alias="coastalBands"),
    ) -> dict:
        from app.exposure.status_scope import resolve_exposure_statuses

        contracts = contract_store.list_contracts()
        status_set, _status_scope = resolve_exposure_statuses(statuses)
        peril_set = {p.strip().upper() for p in perils.split(",") if p.strip()} if perils else None
        region_set = {r.strip().upper() for r in regions.split(",") if r.strip()} if regions else None
        office_set = {o.strip().upper() for o in offices.split(",") if o.strip()} if offices else None
        cedent_set = {c.strip() for c in cedents.split(",") if c.strip()} if cedents else None
        occ_set = {x.strip().upper() for x in occupancies.split(",") if x.strip()} if occupancies else None
        const_set = {x.strip() for x in constructions.split(",") if x.strip()} if constructions else None
        yb_set = {x.strip() for x in year_built.split(",") if x.strip()} if year_built else None
        st_set = {x.strip() for x in stories.split(",") if x.strip()} if stories else None
        coast_set = {x.strip() for x in coastal_bands.split(",") if x.strip()} if coastal_bands else None
        return build_portfolio_geography_detail(
            contracts,
            geography_id,
            statuses=status_set,
            perils=peril_set,
            regions=region_set,
            offices=office_set,
            cedents=cedent_set,
            search=search,
            occupancies=occ_set,
            constructions=const_set,
            year_built=yb_set,
            stories=st_set,
            coastal_bands=coast_set,
            linked_edm_by_prog=_edm_map(),
        )

    @router.post("/api/exposure/hurricanes/impact")
    def post_hurricane_impact(req: HurricaneImpactRequest) -> dict:
        """County-level wind-field impact + loss for one deal or the sliced book."""
        if req.scope == "deal" and not req.programme_id:
            raise HTTPException(status_code=422, detail="programmeId is required for deal scope")
        try:
            return build_hurricane_impact(req, contract_store.list_contracts(), linked_edm_by_prog=_edm_map())
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from exc

    @router.post("/api/exposure/portfolio/stress-test")
    def post_portfolio_stress_test(req: PortfolioStressTestRequest) -> dict:
        """Run a deterministic event stress test / backtest across every scoped programme in the book."""
        contracts = contract_store.list_contracts()
        try:
            return run_portfolio_stress_test(req, contracts, linked_edm_by_prog=_edm_map())
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/exposure/drawn-shape-tiv")
    def post_drawn_shape_tiv(payload: dict) -> dict:
        """Compute in-shape TIV across scoped programmes (latched to the active top-bar peril filter)."""
        geom = payload.get("geometry")
        if not isinstance(geom, dict):
            raise HTTPException(status_code=422, detail="geometry (GeoJSON Polygon or MultiPolygon) is required")
        peril = payload.get("peril")
        statuses = payload.get("statuses")
        contracts = contract_store.list_contracts()
        try:
            return compute_drawn_shape_tiv(
                geometry=geom,
                contracts=contracts,
                peril=str(peril) if peril else None,
                statuses=list(statuses) if isinstance(statuses, list) else None,
                linked_edm_by_prog=_edm_map(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/exposure/wildfire/radius-clause")
    def post_wildfire_radius_clause(req: WildfireRadiusClauseRequest) -> dict:
        """Wildfire-only Radius Clause: aggregate TIV under active burning fires within R miles of a map center."""
        contracts = contract_store.list_contracts()
        try:
            return evaluate_wildfire_radius_clause(req, contracts, linked_edm_by_prog=_edm_map())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/exposure/industry")
    def get_industry_exposure(
        segment: str = Query(default="BUNDLED", description="BUNDLED | RESIDENTIAL | COMMERCIAL | AUTO"),
    ) -> dict:
        seg = segment.strip().upper()
        if seg not in {"BUNDLED", "RESIDENTIAL", "COMMERCIAL", "AUTO"}:
            raise HTTPException(status_code=422, detail="segment must be BUNDLED, RESIDENTIAL, COMMERCIAL, or AUTO")
        return build_industry_exposure_payload(seg)  # type: ignore[arg-type]

    @router.get("/api/exposure/overlays/hurricanes")
    def get_hurricane_tracks(
        year_min: int = Query(default=1950, ge=1950, le=2100, alias="yearMin"),
        year_max: int = Query(default=2026, ge=1950, le=2100, alias="yearMax"),
        min_category: int = Query(default=1, ge=-1, le=5, alias="minCategory"),
        landfall_only: bool = Query(default=True, alias="landfallOnly"),
        landfall_states: str | None = Query(default=None, alias="landfallStates"),
        search: str | None = Query(default=None),
        limit: int = Query(default=150, ge=1, le=500),
        include_swaths: bool = Query(default=True, alias="includeSwaths"),
        refresh: bool = Query(default=False),
    ) -> dict:
        if year_max < year_min:
            raise HTTPException(status_code=422, detail="yearMax must be >= yearMin")
        states = (
            {s.strip().upper() for s in landfall_states.split(",") if s.strip()}
            if landfall_states
            else None
        )
        return list_hurricane_tracks(
            year_min=year_min,
            year_max=year_max,
            min_category=min_category,
            landfall_only=landfall_only,
            landfall_states=states,
            search=search,
            limit=limit,
            include_swaths=include_swaths,
            force_refresh=refresh,
        )

    @router.get("/api/exposure/overlays/live-storms")
    def get_live_storms_list() -> dict:
        """PerilVista-compatible live (NHC + JMA) + replay storm picker list."""
        from app.exposure.jma_typhoon import fetch_active_typhoons
        from app.exposure.recon import fetch_active_nhc_storms

        nhc_active = fetch_active_nhc_storms()
        jma_active = [
            {
                "stormId": s.storm_id,
                "name": s.name,
                "nameJp": s.name_jp,
                "year": s.year,
                "classification": s.classification,
                "intensityKt": s.intensity_kt,
                "pressureMb": s.pressure_mb,
                "lat": s.lat,
                "lon": s.lon,
                "isLive": True,
                "agency": "JMA",
                "label": s.label,
            }
            for s in fetch_active_typhoons()
        ]
        active = [*nhc_active, *jma_active]
        replay = [
            {"stormId": "AL142024", "name": "MILTON", "year": 2024, "classification": "HU", "intensityKt": 155, "landfallState": "FL", "landfallCategory": 3, "isLive": False, "label": "Milton (2024 · Cat 3 FL)"},
            {"stormId": "AL092024", "name": "HELENE", "year": 2024, "classification": "HU", "intensityKt": 120, "landfallState": "FL", "landfallCategory": 4, "isLive": False, "label": "Helene (2024 · Cat 4 FL)"},
            {"stormId": "AL092022", "name": "IAN", "year": 2022, "classification": "HU", "intensityKt": 140, "landfallState": "FL", "landfallCategory": 4, "isLive": False, "label": "Ian (2022 · Cat 4 FL)"},
            {"stormId": "AL092021", "name": "IDA", "year": 2021, "classification": "HU", "intensityKt": 130, "landfallState": "LA", "landfallCategory": 4, "isLive": False, "label": "Ida (2021 · Cat 4 LA)"},
            {"stormId": "AL132020", "name": "LAURA", "year": 2020, "classification": "HU", "intensityKt": 130, "landfallState": "LA", "landfallCategory": 4, "isLive": False, "label": "Laura (2020 · Cat 4 LA)"},
            {"stormId": "AL142018", "name": "MICHAEL", "year": 2018, "classification": "HU", "intensityKt": 140, "landfallState": "FL", "landfallCategory": 5, "isLive": False, "label": "Michael (2018 · Cat 5 FL)"},
            {"stormId": "AL112017", "name": "IRMA", "year": 2017, "classification": "HU", "intensityKt": 155, "landfallState": "FL", "landfallCategory": 4, "isLive": False, "label": "Irma (2017 · Cat 4 FL)"},
            {"stormId": "AL092017", "name": "HARVEY", "year": 2017, "classification": "HU", "intensityKt": 115, "landfallState": "TX", "landfallCategory": 4, "isLive": False, "label": "Harvey (2017 · Cat 4 TX)"},
            {"stormId": "AL182012", "name": "SANDY", "year": 2012, "classification": "EX", "intensityKt": 100, "landfallState": "NJ", "landfallCategory": 1, "isLive": False, "label": "Sandy (2012 · Cat 1 NJ)"},
            {"stormId": "AL122005", "name": "KATRINA", "year": 2005, "classification": "HU", "intensityKt": 150, "landfallState": "LA", "landfallCategory": 3, "isLive": False, "label": "Katrina (2005 · Cat 3 LA)"},
            {"stormId": "AL041992", "name": "ANDREW", "year": 1992, "classification": "HU", "intensityKt": 150, "landfallState": "FL", "landfallCategory": 5, "isLive": False, "label": "Andrew (1992 · Cat 5 FL)"},
        ]
        return {
            "active": active,
            "replay": replay,
            "hasActive": len(active) > 0,
            "note": None if active else "No active Atlantic storms right now.",
        }

    @router.get("/api/exposure/overlays/hurricanes/{storm_id}/wind-field")
    def get_hurricane_wind_field(
        storm_id: str,
        rmax_nm: float | None = Query(default=None, ge=5.0, le=120.0, alias="rmaxNm"),
        holland_b: float = Query(default=1.35, ge=0.8, le=2.5, alias="hollandB"),
    ) -> dict:
        return generate_parametric_wind_field(
            storm_id=storm_id,
            rmax_nm=rmax_nm,
            holland_b=holland_b,
        )

    @router.post("/api/exposure/overlays/wind-field/generate")
    def post_generate_wind_field(payload: WindFieldGenerateRequest) -> dict:
        return generate_parametric_wind_field(
            storm_id=payload.storm_id,
            name=payload.name,
            landfall_lat=payload.landfall_lat,
            landfall_lon=payload.landfall_lon,
            heading_deg=payload.heading_deg,
            forward_speed_kt=payload.forward_speed_kt,
            peak_wind_kt=payload.peak_wind_kt,
            central_pressure_mb=payload.central_pressure_mb,
            rmax_nm=payload.rmax_nm,
            holland_b=payload.holland_b,
        )

    @router.get("/api/exposure/overlays/recon")
    def get_live_recon_overlay(
        include_replay_fallback: bool = Query(default=True, alias="includeReplayFallback"),
    ) -> dict:
        return fetch_live_recon(include_replay_fallback=include_replay_fallback)

    @router.get("/api/exposure/overlays/hazards/{hazard}")
    def get_hazard_overlay(hazard: str) -> dict:
        h = hazard.strip().lower()
        if h not in {"tornado", "hail", "wildfire"}:
            raise HTTPException(status_code=422, detail="hazard must be 'tornado', 'hail', or 'wildfire'")
        return load_hazard_grid(h)  # type: ignore[arg-type]

    @router.get("/api/exposure/overlays/wildfire")
    def get_wildfire_overlay(
        include_heat: bool = Query(default=True, alias="includeHeat"),
        day_range: int = Query(default=1, ge=1, le=10, alias="dayRange"),
    ) -> dict:
        return fetch_live_wildfire(include_heat=include_heat, day_range=day_range)

    @router.get("/api/exposure/overlays/flood")
    def get_flood_overlay(
        min_severity: str = Query(default="Minor", alias="minSeverity"),
        bbox: str | None = Query(default=None, description="Optional west,south,east,north (<= 25 sq deg) for NWM inundation"),
        include_inundation: bool = Query(default=False, alias="includeInundation"),
    ) -> dict:
        parsed_bbox: tuple[float, float, float, float] | None = None
        if bbox:
            parts = [p.strip() for p in bbox.split(",")]
            if len(parts) == 4:
                try:
                    parsed_bbox = (float(parts[0]), float(parts[1]), float(parts[2]), float(parts[3]))
                except ValueError:
                    parsed_bbox = None
        return fetch_live_flood(
            min_severity=min_severity,
            bbox=parsed_bbox,
            include_inundation=include_inundation,
        )

    @router.get("/api/exposure/clients", response_model=list[ExposureClientSummary])
    def list_exposure_clients(
        search: str | None = Query(default=None),
        peril: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> list[ExposureClientSummary]:
        contracts = contract_store.list_contracts()
        by_id = {c.programme_id: c for c in contracts}
        linked = _edm_map()
        search_l = (search or "").strip().lower()
        peril_u = (peril or "").strip().upper()
        from app.exposure.status_scope import resolve_exposure_statuses

        status_set, _status_scope = resolve_exposure_statuses(status)
        out: list[ExposureClientSummary] = []
        for c in contracts:
            if c.status.value not in status_set:
                continue
            from app.exposure.edm_schema import expand_peril_filter

            wanted = expand_peril_filter({peril_u} if peril_u and peril_u != "ALL" else None)
            if wanted and not wanted.intersection({p.value for p in c.perils}):
                continue
            if search_l and search_l not in c.cedent_name.lower() and search_l not in c.programme_name.lower() and search_l not in c.programme_id.lower():
                continue
            prior = by_id.get(c.prior_contract_id) if c.prior_contract_id else None
            edm_ov, job_id = linked.get(c.programme_id, (None, None))
            detail = build_client_exposure_detail(
                c,
                prior_contract=prior,
                linked_edm_override=edm_ov,
                linked_job_id=job_id,
            )
            out.append(
                ExposureClientSummary(
                    **detail.model_dump(exclude={"geographies", "yoy_geographies", "construction_mix", "year_built_mix", "stories_mix", "distance_to_coast_mix", "layers"})
                )
            )
        return out

    @router.get("/api/exposure/programmes/{programme_id}", response_model=ExposureClientDetail)
    def get_programme_exposure(programme_id: str) -> ExposureClientDetail:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        prior = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = _edm_map().get(c.programme_id, (None, None))
        return build_client_exposure_detail(
            c,
            prior_contract=prior,
            linked_edm_override=edm_ov,
            linked_job_id=job_id,
        )

    @router.get("/api/exposure/programmes/{programme_id}/geography/{geography_id}")
    def get_programme_geography_detail(
        programme_id: str,
        geography_id: str,
        perils: str | None = Query(default=None),
        regions: str | None = Query(default=None),
        occupancies: str | None = Query(default=None),
        constructions: str | None = Query(default=None),
        year_built: str | None = Query(default=None, alias="yearBuilt"),
        stories: str | None = Query(default=None),
        coastal_bands: str | None = Query(default=None, alias="coastalBands"),
    ) -> dict:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        prior = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = _edm_map().get(c.programme_id, (None, None))
        peril_set = {p.strip().upper() for p in perils.split(",") if p.strip()} if perils else None
        region_set = {r.strip().upper() for r in regions.split(",") if r.strip()} if regions else None
        occ_set = {x.strip().upper() for x in occupancies.split(",") if x.strip()} if occupancies else None
        const_set = {x.strip() for x in constructions.split(",") if x.strip()} if constructions else None
        yb_set = {x.strip() for x in year_built.split(",") if x.strip()} if year_built else None
        st_set = {x.strip() for x in stories.split(",") if x.strip()} if stories else None
        coast_set = {x.strip() for x in coastal_bands.split(",") if x.strip()} if coastal_bands else None
        return build_programme_geography_detail(
            c,
            geography_id,
            prior_contract=prior,
            linked_edm_override=edm_ov,
            linked_job_id=job_id,
            perils=peril_set,
            regions=region_set,
            occupancies=occ_set,
            constructions=const_set,
            year_built=yb_set,
            stories=st_set,
            coastal_bands=coast_set,
        )

    @router.get("/api/exposure/damage-curves")
    def list_damage_curves() -> dict:
        sets = load_curve_sets()
        return {
            "defaultId": default_curve_set().id,
            "curveSets": [cs.to_wire() for cs in sets],
        }

    @router.get("/api/exposure/presets", response_model=list[ScenarioPreset])
    def list_scenario_presets() -> list[ScenarioPreset]:
        return list(SCENARIO_PRESETS)

    @router.post("/api/exposure/push-through-layers", response_model=PushExposureResponse)
    def push_through_layers(req: PushExposureRequest) -> PushExposureResponse:
        c = contract_store.get_contract(req.programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        prior = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        edm_ov, job_id = _edm_map().get(c.programme_id, (None, None))
        try:
            return push_exposure_through_layers(
                req,
                c,
                lineage,
                prior_contract=prior,
                linked_edm_override=edm_ov,
                linked_job_id=job_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/calc/layers", response_model=LayerCalcResponse)
    def calc_layers(payload: LayerCalcRequest) -> LayerCalcResponse:
        """Exposure Eclipse-compatible deterministic XOL layer calculator."""
        if not payload.layers:
            raise HTTPException(status_code=422, detail="layers must be non-empty.")
        if not payload.scenarios and payload.sweep_tiv is None:
            raise HTTPException(
                status_code=422,
                detail="Provide at least one scenario or set sweepTiv to run the default damage-ratio sweep.",
            )
        try:
            terms = [
                LayerTerms(deductible=l.deductible, limit=l.limit, share=l.share, name=l.name)
                for l in payload.layers
            ]
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        results = []
        for s in payload.scenarios:
            try:
                results.append(
                    run_scenario(
                        terms,
                        gross_loss=s.gross_loss,
                        tiv=s.tiv,
                        damage_ratio=s.damage_ratio,
                        label=s.label,
                    )
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        if payload.sweep_tiv is not None:
            results.extend(run_sweep(terms, payload.sweep_tiv, DEFAULT_SWEEP_DAMAGE_RATIOS))

        return LayerCalcResponse(
            scenarios=[
                CalcScenarioResultOut(
                    label=r.label,
                    tiv=r.tiv,
                    damage_ratio=r.damage_ratio,
                    ground_up_loss=r.ground_up_loss,
                    layers=[
                        CalcLayerOutcomeOut(
                            name=o.name,
                            deductible=o.deductible,
                            limit=o.limit,
                            share=o.share,
                            loss_to_layer=o.loss_to_layer,
                            ceded_loss=o.ceded_loss,
                            exhausted=o.exhausted,
                        )
                        for o in r.layers
                    ],
                    total_ceded=r.total_ceded,
                    cedent_net_loss=r.cedent_net_loss,
                )
                for r in results
            ]
        )

    @router.post("/api/exposure/edm/ingest")
    async def post_edm_location_ingest(
        file: UploadFile = File(...),
        edm_name: str = Form(..., alias="edmName"),
        programme_id: str | None = Form(default=None, alias="programmeId"),
        cedent_name: str = Form(default="", alias="cedentName"),
        currency: str = Form(default="USD"),
        valuation_date: str = Form(default="", alias="valuationDate"),
        source_type: str = Form(default="ert_fast_parquet", alias="sourceType"),
        portfolio_id: str | None = Form(default=None, alias="portfolioId"),
        lineage_json: str | None = Form(default=None, alias="lineageJson"),
    ) -> dict:
        """Ingest an ert_fast Location Parquet, persist county/state rollups, and optionally record lineage."""
        from app.exposure.edm_ingest import IngestError, ingest_ert_fast_parquet
        from app.exposure.edm_lineage import save_lineage_links

        suffix = Path(file.filename or "locations.parquet").suffix or ".parquet"
        tmp_path: Path | None = None
        wrote = 0
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    wrote += len(chunk)
            if wrote == 0:
                raise HTTPException(status_code=422, detail="Uploaded Location Parquet is empty.")
            result = ingest_ert_fast_parquet(
                tmp_path,
                edm_name=edm_name,
                programme_id=programme_id,
                cedent_name=cedent_name,
                currency=currency,
                valuation_date=valuation_date,
                source_type=source_type,
                portfolio_id=portfolio_id,
                source_filename=Path(file.filename or "").name,
            )
        except IngestError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except NotImplementedError as exc:
            raise HTTPException(status_code=501, detail=str(exc)) from exc
        except ValueError as exc:
            # For example a location folder already claimed by a different client or EDM name.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

        if lineage_json and programme_id:
            try:
                links = json.loads(lineage_json)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=422, detail="lineageJson must be JSON.") from exc
            if not isinstance(links, list):
                raise HTTPException(status_code=422, detail="lineageJson must be a list of links.")
            try:
                result["lineage"] = save_lineage_links(programme_id, links)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return result

    def _lineage_with_manifest(programme_id: str, *, changed: bool) -> dict:
        from app.exposure.edm_lineage import resolve_programme_lineage
        from app.models.domain import BreadcrumbStep
        from app.services.lineage import LineageRegistry

        payload = resolve_programme_lineage(programme_id)
        hashes = {
            str(link.get("snapshotId") or link.get("edmName") or "link"): str(link.get("contentHash") or "")
            for link in payload["links"]
        }
        breadcrumb = [
            BreadcrumbStep(
                entity_type=str(step.get("entityType") or "programme"),
                entity_id=str(step.get("entityId") or programme_id),
                label=str(step.get("label") or "Programme"),
                content_hash=str(step.get("contentHash") or "") or None,
            )
            for step in payload["breadcrumb"]
        ] or [BreadcrumbStep(entity_type="programme", entity_id=programme_id, label="Programme")]
        registry = LineageRegistry(persist=True)
        kwargs = dict(
            run_type="EXPOSURE_LINKS" if changed else "EXPOSURE_LINEAGE",
            input_hashes=hashes or {"programmeId": programme_id},
            parameters={"mapping": payload["mapping"], "programme_id": programme_id},
            output_payload={"mapping": payload["mapping"], "linkCount": len(payload["links"])},
            breadcrumb=breadcrumb,
            programme_id=programme_id,
            summary="Exposure links saved" if changed else "Exposure lineage read",
        )
        # A repeat page view reuses the manifest for these inputs. A save always records the change.
        recorded = None if changed else registry.find_equivalent(**{k: kwargs[k] for k in ("run_type", "input_hashes", "parameters", "output_payload")})
        if recorded is None:
            recorded = registry.record_manifest(**kwargs)
        payload["manifestId"] = recorded.manifest_id
        payload["breadcrumb"] = [step.model_dump(by_alias=True) for step in recorded.breadcrumb]
        return payload

    @router.get("/api/programmes/{programme_id}/exposure-lineage")
    def get_programme_exposure_lineage(programme_id: str) -> dict:

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        return _lineage_with_manifest(programme_id, changed=False)

    @router.put("/api/programmes/{programme_id}/exposure-lineage")
    def put_programme_exposure_lineage(programme_id: str, payload: dict) -> dict:
        from app.exposure.edm_lineage import save_lineage_links

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        links = payload.get("links") if isinstance(payload, dict) else None
        if not isinstance(links, list):
            raise HTTPException(status_code=422, detail="Body must include a links array.")
        try:
            save_lineage_links(programme_id, links)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _lineage_with_manifest(programme_id, changed=True)

    @router.get("/api/exposure/edm/{edm_name}/rollups")
    def get_edm_rollups(
        edm_name: str,
        grain: str = Query(default="county"),
        peril: str | None = Query(default=None),
        programme_id: str | None = Query(default=None, alias="programmeId"),
    ) -> dict:
        from app.exposure.edm_rollups import list_rollups

        rows = list_rollups(programme_id=programme_id, edm_name=edm_name, grain=grain, peril=peril)
        currency = rows[0]["currency"] if rows else "USD"
        from app.models.domain import BreadcrumbStep
        from app.services.lineage import LineageRegistry

        from app.db.database import get_session
        from app.db.models import ExposureSnapshotRecord

        hashes: dict[str, str] = {}
        with get_session() as db:
            snaps = db.query(ExposureSnapshotRecord).filter(ExposureSnapshotRecord.edm_name == edm_name).all()
            hashes = {s.snapshot_id: s.content_hash or "" for s in snaps}
        registry = LineageRegistry(persist=True)
        rollup_kwargs = dict(
            run_type="EDM_GEO_ROLLUP",
            input_hashes=hashes or {"edmName": edm_name},
            parameters={"grain": grain, "peril": peril, "currency": currency, "programme_id": programme_id},
            output_payload={"rowCount": len(rows), "edmName": edm_name, "grain": grain, "peril": peril},
            programme_id=programme_id,
            summary="Exposure rollup",
        )
        recorded = registry.find_equivalent(
            run_type=rollup_kwargs["run_type"],
            input_hashes=rollup_kwargs["input_hashes"],
            parameters=rollup_kwargs["parameters"],
            output_payload=rollup_kwargs["output_payload"],
        )
        if recorded is None:
            recorded = registry.record_manifest(
            **rollup_kwargs,
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="edm",
                    entity_id=edm_name,
                    label="EDM",
                    content_hash=next(iter(hashes.values()), None),
                ),
                *[
                    BreadcrumbStep(
                        entity_type="snapshot",
                        entity_id=snap_id,
                        label="Location snapshot",
                        content_hash=content_hash or None,
                    )
                    for snap_id, content_hash in hashes.items()
                ],
            ],
        )
        return {
            "edmName": edm_name,
            "grain": grain,
            "peril": peril,
            "currency": currency,
            "rows": rows,
            "locationRowsRead": False,
            "manifestId": recorded.manifest_id,
            "breadcrumb": [step.model_dump(by_alias=True) for step in recorded.breadcrumb],
        }

    @router.get("/api/exposure/programmes/{programme_id}/structuring-breadcrumbs")
    def get_programme_structuring_breadcrumbs(programme_id: str) -> dict:
        """Trace Structuring Studio LOSS_SOURCE runs back to exact (EDM/CEDE, Portfolio, Peril)."""
        from app.exposure.edm_lineage import resolve_structuring_exposure_breadcrumbs

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        return resolve_structuring_exposure_breadcrumbs(c)

    @router.get("/api/exposure/programmes/{programme_id}/compare-sources")
    def get_programme_compare_exposure_sources(
        programme_id: str,
        peril: str | None = Query(default=None),
        left_edm: str | None = Query(default=None, alias="leftEdm"),
        right_edm: str | None = Query(default=None, alias="rightEdm"),
    ) -> dict:
        """Compare two stored exposure databases (e.g. RMS EDM vs AIR CEDE) on the same programme."""
        from app.exposure.edm_rollups import compare_programme_exposure_sources

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        return compare_programme_exposure_sources(
            programme_id,
            peril=peril,
            left_edm=left_edm,
            right_edm=right_edm,
        )

    return router
