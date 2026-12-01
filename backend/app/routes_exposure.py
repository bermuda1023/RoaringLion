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

from typing import Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from app.exposure.catalog import (
    SCENARIO_PRESETS,
    ExposureClientDetail,
    ExposureClientSummary,
    ScenarioPreset,
    build_client_exposure_detail,
    build_portfolio_exposure_rollup,
)
from app.exposure.damage_curves import default_curve_set, load_curve_sets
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
        region_peril: str | None = Query(default=None, alias="regionPeril"),
        office: str | None = Query(default=None),
        search: str | None = Query(default=None),
    ) -> dict:
        contracts = contract_store.list_contracts()
        status_set: set[str] | None = None
        if statuses and statuses.strip().upper() != "ALL":
            status_set = {s.strip().upper() for s in statuses.split(",") if s.strip()}
        return build_portfolio_exposure_rollup(
            contracts,
            statuses=status_set,
            peril=peril,
            region_peril=region_peril,
            office=office,
            search=search,
            linked_edm_by_prog=_edm_map(),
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
        status_u = (status or "").strip().upper()

        out: list[ExposureClientSummary] = []
        for c in contracts:
            if status_u and status_u != "ALL" and c.status.value != status_u:
                continue
            if peril_u and peril_u != "ALL" and peril_u not in {p.value for p in c.perils}:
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
                    **detail.model_dump(exclude={"geographies", "construction_mix", "distance_to_coast_mix", "layers"})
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

    return router
