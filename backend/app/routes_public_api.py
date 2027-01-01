"""Versioned Public Headless Engine API (`/api/v1/*`).

Provides a clean, stable, strongly-typed integration surface for enterprise licensees who
plug their own underwriting UI, policy admin system, Excel add-in, or Databricks/Python
quant desk directly into the Kraken Rust + HiGHS pricing and portfolio engine:

- `GET  /api/v1/meta`            — engine capabilities, compiled Rust kernels, auth posture, docs links
- `POST /api/v1/calculate/dag`   — 100% stateless DAG pricing (no database mutations)
- `POST /api/v1/calculate/ep`    — 100% stateless EP / VaR / TVaR / OEP / AEP calculation
- `GET  /api/v1/contracts`       — filtered programme catalog read
- `GET  /api/v1/contracts/{id}`  — single programme contract + DAG + uplifts read
- `POST /api/v1/portfolio/rollup`— Rust Rayon batch portfolio rollup + Euler Co-TVaR + EP splits
"""

from __future__ import annotations

import json
from typing import Any, Callable

import numpy as np
import roaring_lion_engine as rle
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from app.engine.pricing_link import validate_layer_brokerage
from app.engine.slice_runner import (
    DEFAULT_RETURN_PERIODS,
    evaluate_portfolio_rollup,
    evaluate_programme_dag,
)
from app.services.calc_dispatch import dispatch_portfolio_rollup
from app.models.common import CamelModel
from app.models.domain import (
    MAX_BROKERAGE_PCT,
    DagEvalResponse,
    EpPoint,
    GraphSpec,
    PortfolioEpPoint,
    PortfolioEpSlice,
    PortfolioRollupResponse,
    ProgrammeDeal,
    UpliftSet,
)
from app.models.enums import (
    ContractDirection,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.models.phase1 import ContractFull
from app.services.api_keys import (
    extract_api_key_from_headers,
    has_configured_api_keys,
    scope_permits,
    summarize_api_keys_for_status,
    verify_api_key,
)
from app.services.contracts import ContractStore, contract_to_programme_deal
from app.services.heavy_eval import heavy_eval
from app.services.lineage import LineageRegistry
from app.services.sim_sets import SimSetStore


class EngineMetaResponse(CamelModel):
    api_version: str = "v1"
    platform_version: str = "0.2.0"
    engine: str = "roaring_lion_engine (rust-rayon)"
    rust_kernels: list[str] = Field(default_factory=list)
    supported_node_types: list[str] = Field(default_factory=list)
    supported_perils: list[str] = Field(default_factory=list)
    supported_views: list[str] = Field(default_factory=list)
    auth_mode: str = "none"
    api_keys_configured: bool = False
    openapi_url: str | None = "/openapi.json"
    swagger_url: str | None = "/docs"
    redoc_url: str | None = "/redoc"


class StatelessDagCalculateRequest(CamelModel):
    """Evaluate an arbitrary treaty DAG against a registered Simulation Set without persisting anything."""

    sim_set_id: str = Field(..., description="Registered YELT / ELT simulation set ID (e.g. `sim-synth-cat-v1-100k`).")
    graph: GraphSpec
    uplift_set: UpliftSet | None = None
    views: list[ViewOfRisk] = Field(default_factory=lambda: [ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED])
    currency: str = "USD"
    written_line: float = Field(default=1.0, ge=0.0, le=1.5)
    signed_line: float = Field(default=1.0, ge=0.0, le=1.5)
    deposit_premium: float = Field(default=0.0, ge=0.0)
    limit: float = Field(default=0.0, ge=0.0)
    brokerage_pct: float = Field(default=0.0, ge=0.0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    industry_sim_set_id: str | None = None
    active_model_view: str | None = None
    programme_id: str = "stateless-ephemeral"
    cedent_name: str = "Stateless Client"
    programme_name: str = "Stateless DAG Evaluation"
    region_perils: list[str] = Field(default_factory=list)
    perils: list[PerilCode] = Field(default_factory=list)


class StatelessEpRequest(CamelModel):
    """Compute exact EP / VaR / TVaR curves from either a registered `simSetId` or raw `trialLosses`."""

    sim_set_id: str | None = Field(default=None, description="Registered simulation set ID to compute OEP/AEP & splits for.")
    trial_losses: list[float] | None = Field(
        default=None,
        description="Raw annual or occurrence trial loss vector (mutually exclusive with `simSetId`).",
    )
    return_periods: list[float] = Field(
        default_factory=lambda: list(DEFAULT_RETURN_PERIODS),
        description="Return periods (years) to compute VaR and TVaR for (all must be > 1.0).",
    )
    include_splits: bool = Field(
        default=True,
        description="When `simSetId` is provided, include region, peril, and region-peril EP slices.",
    )


class StatelessEpResponse(CamelModel):
    source: str
    num_trials: int
    el: float
    sd: float
    max_val: float
    ep_points: list[EpPoint] = Field(default_factory=list)
    oep_aep_curve: list[PortfolioEpPoint] = Field(default_factory=list)
    by_region: list[PortfolioEpSlice] = Field(default_factory=list)
    by_peril: list[PortfolioEpSlice] = Field(default_factory=list)
    by_region_peril: list[PortfolioEpSlice] = Field(default_factory=list)


class V1PortfolioRollupRequest(CamelModel):
    """Headless portfolio rollup request using the Rust Rayon batch DAG executor."""

    portfolio_id: str = "v1-portfolio"
    portfolio_name: str = "Headless Portfolio Rollup"
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    total_capital: float = Field(default=1000.0, gt=0.0)
    include_hedges: bool = True
    programme_ids: list[str] | None = Field(
        default=None,
        description="Explicit list of programme IDs to roll up; omit to roll up all BOUND programmes.",
    )
    persist_manifest: bool = Field(
        default=False,
        description="Set true to store an immutable lineage manifest in the database.",
    )


def create_public_api_router(
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    ind_sim_id: str,
    get_auth_mode: Callable[[], str],
    openapi_enabled: bool,
    get_master_yelt: Callable[[], Any] | None = None,
    get_book_yelts: Callable[[list[ProgrammeDeal], str], dict[str, Any]] | None = None,
    make_unl_resolver: Callable[..., Any] | None = None,
    unl_snapshot_loader: Callable[[], Any] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["v1 · Headless Engine"])

    @router.get(
        "/meta",
        response_model=EngineMetaResponse,
        summary="Engine capabilities and compiled Rust kernel inventory",
    )
    def v1_meta() -> EngineMetaResponse:
        kernels = sorted(name for name in dir(rle) if not name.startswith("_"))
        key_summary = summarize_api_keys_for_status()
        return EngineMetaResponse(
            rust_kernels=kernels,
            supported_node_types=[t.value for t in NodeType],
            supported_perils=[p.value for p in PerilCode],
            supported_views=[v.value for v in ViewOfRisk],
            auth_mode=get_auth_mode(),
            api_keys_configured=bool(key_summary["configured"]),
            openapi_url="/openapi.json" if openapi_enabled else None,
            swagger_url="/docs" if openapi_enabled else None,
            redoc_url="/redoc" if openapi_enabled else None,
        )

    @router.post(
        "/calculate/dag",
        response_model=DagEvalResponse,
        summary="Stateless DAG pricing calculation (no database writes)",
    )
    def v1_calculate_dag(req: StatelessDagCalculateRequest) -> DagEvalResponse:
        if len(req.graph.nodes) > 500 or len(req.graph.edges) > 2000:
            raise HTTPException(
                status_code=422,
                detail="Stateless DAG exceeds maximum allowed size (500 nodes / 2,000 edges).",
            )
        try:
            yelt = sim_store.get_yelt(req.sim_set_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Simulation set '{req.sim_set_id}' not found") from exc

        industry_yelt = None
        if req.industry_sim_set_id:
            try:
                industry_yelt = sim_store.get_yelt(req.industry_sim_set_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail=f"Industry simulation set '{req.industry_sim_set_id}' not found"
                ) from exc
        else:
            try:
                industry_yelt = sim_store.get_yelt(ind_sim_id)
            except KeyError:
                industry_yelt = None

        uplift_set = req.uplift_set or UpliftSet(
            uplift_set_id="stateless-uplift",
            name="Stateless Uplift",
            rules=[],
        )
        ephemeral = ProgrammeDeal(
            programme_id=req.programme_id,
            cedent_name=req.cedent_name,
            programme_name=req.programme_name,
            treaty_year=2027,
            renewal_period="1/1",
            office="API",
            underwriter="Headless API",
            broker="Direct",
            status=ProgrammeStatus.QUOTED,
            direction=ContractDirection.ASSUMED,
            structure=StructureType.OCC_XL,
            currency=req.currency,
            written_line=req.written_line,
            signed_line=req.signed_line,
            deposit_premium=req.deposit_premium,
            limit=req.limit,
            # The contract rate sent with the request: layers with no rate of their own use it.
            brokerage_pct=req.brokerage_pct,
            rol=(req.deposit_premium / req.limit) if req.limit > 0 else 0.0,
            collateral_required=req.limit,
            sim_set_id=req.sim_set_id,
            active_model_view=req.active_model_view,
            region_perils=list(req.region_perils),
            perils=list(req.perils),
            uplift_set=uplift_set,
            graph=req.graph,
        )
        try:
            validate_layer_brokerage(req.graph)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        dedup_views = list(dict.fromkeys(req.views or [ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED]))
        ephemeral_lineage = LineageRegistry(persist=False)
        try:
            with heavy_eval():
                resp, _ = evaluate_programme_dag(
                    ephemeral,
                    yelt,
                    ephemeral_lineage,
                    views=dedup_views,
                    industry_yelt=industry_yelt,
                    compute_metrics=True,
                    need_events=False,
                )
            return resp
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post(
        "/calculate/ep",
        response_model=StatelessEpResponse,
        summary="Stateless EP / VaR / TVaR / OEP / AEP calculation in Rust",
    )
    def v1_calculate_ep(req: StatelessEpRequest) -> StatelessEpResponse:
        raw_rps = req.return_periods if req.return_periods is not None else DEFAULT_RETURN_PERIODS
        if len(raw_rps) > 128:
            raise HTTPException(status_code=422, detail="At most 128 returnPeriods may be requested per call.")
        rps = [float(rp) for rp in raw_rps]
        if not rps or any((not np.isfinite(rp)) or rp <= 1.0 or rp > 1_000_000.0 for rp in rps):
            raise HTTPException(
                status_code=422,
                detail="All returnPeriods must be finite numbers in (1.0, 1,000,000.0].",
            )

        if req.trial_losses is not None and req.sim_set_id:
            raise HTTPException(status_code=422, detail="Specify either simSetId or trialLosses, not both.")
        if req.trial_losses is None and not req.sim_set_id:
            raise HTTPException(status_code=422, detail="Provide either simSetId or trialLosses.")

        if req.trial_losses is not None:
            if len(req.trial_losses) == 0 or len(req.trial_losses) > 1_000_000:
                raise HTTPException(
                    status_code=422,
                    detail="trialLosses must contain between 1 and 1,000,000 finite numbers.",
                )
            with heavy_eval():
                vec = np.ascontiguousarray(req.trial_losses, dtype=np.float64)
                if not np.all(np.isfinite(vec)):
                    raise HTTPException(
                        status_code=422,
                        detail="trialLosses must be a non-empty list of finite numbers.",
                    )
                raw = json.loads(rle.ep_stats(vec, rps))
            return StatelessEpResponse(
                source="trial_losses",
                num_trials=int(vec.size),
                el=round(float(raw["el"]), 4),
                sd=round(float(raw["sd"]), 4),
                max_val=round(float(raw["max_val"]), 4),
                ep_points=[EpPoint(**pt) for pt in raw["ep_points"]],
            )

        sid = str(req.sim_set_id or "").strip()
        try:
            yelt = sim_store.get_yelt(sid)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Simulation set '{sid}' not found") from exc

        from app.engine.sim_generator import rp_keys_for
        from app.services.region_taxonomy import remap_keys_for_ep_splits

        with heavy_eval():
            ann = np.zeros(int(yelt.num_trials), dtype=np.float64)
            if yelt.losses.size:
                np.add.at(ann, yelt.trial_ids.astype(np.int64) - 1, yelt.losses)
            ep_raw = json.loads(rle.ep_stats(np.ascontiguousarray(ann, dtype=np.float64), rps))

            oep_aep_curve: list[PortfolioEpPoint] = []
            by_region: list[PortfolioEpSlice] = []
            by_peril: list[PortfolioEpSlice] = []
            by_region_peril: list[PortfolioEpSlice] = []

            raw_keys = rp_keys_for(yelt)
            mapped_keys, region_names, rp_lut, extra_labels = remap_keys_for_ep_splits(raw_keys)
            all_rps = np.ascontiguousarray(yelt.rp_ids, dtype=np.int32)
            if rp_lut is not None and all_rps.size > 0:
                safe_idx = np.clip(all_rps, 0, max(len(rp_lut) - 1, 0))
                eff_rps = np.ascontiguousarray(
                    np.where((all_rps >= 0) & (all_rps < len(rp_lut)), rp_lut[safe_idx], all_rps),
                    dtype=np.int32,
                )
            else:
                eff_rps = all_rps

            if region_names is not None:
                split_raw = json.loads(
                    rle.portfolio_ep_splits(
                        np.ascontiguousarray(yelt.losses, dtype=np.float64),
                        np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32),
                        np.ascontiguousarray(yelt.event_ids, dtype=np.uint64),
                        eff_rps,
                        int(yelt.num_trials),
                        rps,
                        mapped_keys,
                        region_names,
                        np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
                    )
                )
            else:
                split_raw = json.loads(
                    rle.portfolio_ep_splits(
                        np.ascontiguousarray(yelt.losses, dtype=np.float64),
                        np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32),
                        np.ascontiguousarray(yelt.event_ids, dtype=np.uint64),
                        eff_rps,
                        int(yelt.num_trials),
                        rps,
                        mapped_keys,
                        None,
                        np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
                    )
                )

            def _pts(rows: list[dict[str, Any]]) -> list[PortfolioEpPoint]:
                return [
                    PortfolioEpPoint(
                        return_period=float(p["return_period"]),
                        probability=round(float(p["probability"]), 6),
                        oep=round(float(p["oep"]), 4),
                        oep_tvar=round(float(p["oep_tvar"]), 4),
                        aep=round(float(p["aep"]), 4),
                        aep_tvar=round(float(p["aep_tvar"]), 4),
                    )
                    for p in rows
                ]

            def _slices(rows: list[dict[str, Any]]) -> list[PortfolioEpSlice]:
                return [
                    PortfolioEpSlice(
                        key=str(r["key"]),
                        label=extra_labels.get(str(r["key"]), str(r["key"])),
                        dimension=str(r["dimension"]),
                        aal=round(float(r["aal"]), 4),
                        sd=round(float(r["sd"]), 4),
                        max_occ=round(float(r["max_occ"]), 4),
                        max_year=round(float(r["max_year"]), 4),
                        ep_points=_pts(r["ep_points"]),
                    )
                    for r in rows
                ]

            oep_aep_curve = _pts(split_raw["curve"])
            if req.include_splits:
                by_region = _slices(split_raw["by_region"])
                by_peril = _slices(split_raw["by_peril"])
                by_region_peril = _slices(split_raw["by_region_peril"])

        return StatelessEpResponse(
            source=sid,
            num_trials=int(yelt.num_trials),
            el=round(float(ep_raw["el"]), 4),
            sd=round(float(ep_raw["sd"]), 4),
            max_val=round(float(ep_raw["max_val"]), 4),
            ep_points=[EpPoint(**pt) for pt in ep_raw["ep_points"]],
            oep_aep_curve=oep_aep_curve,
            by_region=by_region,
            by_peril=by_peril,
            by_region_peril=by_region_peril,
        )

    @router.get(
        "/contracts",
        response_model=list[ContractFull],
        summary="List programmes with optional status, cedent, and treatyYear filters",
    )
    def v1_list_contracts(
        status: ProgrammeStatus | None = Query(default=None),
        cedent: str | None = Query(default=None),
        treaty_year: int | None = Query(default=None, alias="treatyYear"),
    ) -> list[ContractFull]:
        rows = contract_store.list_contracts()
        if status is not None:
            rows = [r for r in rows if r.status == status]
        if cedent:
            needle = cedent.strip().lower()
            rows = [r for r in rows if needle in (r.cedent_name or "").lower()]
        if treaty_year is not None:
            rows = [r for r in rows if int(r.treaty_year) == int(treaty_year)]
        return rows

    @router.get(
        "/contracts/{programme_id}",
        response_model=ContractFull,
        summary="Fetch one programme contract with full DAG, layers, and uplifts",
    )
    def v1_get_contract(programme_id: str) -> ContractFull:
        contract = contract_store.get_contract(programme_id)
        if contract is None:
            raise HTTPException(status_code=404, detail=f"Programme '{programme_id}' not found")
        return contract

    @router.post(
        "/portfolio/rollup",
        response_model=PortfolioRollupResponse,
        summary="Run Rust-batched portfolio rollup with Euler Co-TVaR and EP splits",
    )
    def v1_portfolio_rollup(req: V1PortfolioRollupRequest, request: Request) -> PortfolioRollupResponse:
        from app.services.fund_assumptions import rollup_rate_kwargs
        from app.services.master_catalog import resolve_master_sim_set_id

        if req.persist_manifest and has_configured_api_keys():
            presented = extract_api_key_from_headers(request.headers)
            if presented:
                key_res = verify_api_key(presented, method="POST", path="/api/v1/portfolio/rollup")
                if key_res.authenticated and not scope_permits(key_res.scopes, "write"):
                    raise HTTPException(
                        status_code=403,
                        detail=f"API key '{key_res.key_id}' lacks required scope 'write' for persistManifest=true.",
                    )

        all_contracts = contract_store.list_contracts()
        all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
        if req.programme_ids is not None:
            missing = [pid for pid in req.programme_ids if pid not in all_deals]
            if missing:
                raise HTTPException(status_code=404, detail=f"Unknown programme IDs: {missing}")
            selected = [all_deals[pid] for pid in req.programme_ids]
        else:
            selected = [
                all_deals[c.programme_id]
                for c in all_contracts
                if c.status == ProgrammeStatus.BOUND
            ]

        if get_master_yelt is not None:
            yelt = get_master_yelt()
        else:
            master_sim_id = resolve_master_sim_set_id(base_sim_id)
            try:
                yelt = sim_store.get_yelt(master_sim_id)
            except KeyError:
                yelt = sim_store.get_yelt(base_sim_id)
        try:
            ind_yelt = sim_store.get_yelt(ind_sim_id)
        except KeyError:
            ind_yelt = None

        if get_book_yelts is not None:
            yelt_by_sim_id = get_book_yelts(list(all_deals.values()), yelt.sim_set_id)
        else:
            yelt_by_sim_id = {}
            for deal in all_deals.values():
                sid = (deal.sim_set_id or "").strip()
                if sid and sid != yelt.sim_set_id and sid != ind_sim_id and sid not in yelt_by_sim_id:
                    try:
                        yelt_by_sim_id[sid] = sim_store.get_book_yelt(sid)
                    except KeyError:
                        pass

        run_lineage = lineage if req.persist_manifest else LineageRegistry(persist=False)
        unl_resolver = make_unl_resolver() if make_unl_resolver is not None else None
        try:
            if unl_resolver is not None:
                return dispatch_portfolio_rollup(
                    portfolio_id=req.portfolio_id,
                    portfolio_name=req.portfolio_name,
                    programmes=selected,
                    yelt=yelt,
                    view=req.view,
                    total_capital=req.total_capital,
                    lineage=run_lineage,
                    all_programmes=all_deals,
                    industry_yelt=ind_yelt,
                    portfolio_unl_resolver=unl_resolver,
                    include_hedges=req.include_hedges,
                    unl_snapshot_loader=unl_snapshot_loader,
                    unl_yelt=yelt,
                    yelt_by_sim_id=yelt_by_sim_id or None,
                )
            rates = rollup_rate_kwargs()
            with heavy_eval():
                return evaluate_portfolio_rollup(
                    portfolio_id=req.portfolio_id,
                    portfolio_name=req.portfolio_name,
                    programmes=selected,
                    yelt=yelt,
                    view=req.view,
                    total_capital=req.total_capital,
                    lineage=run_lineage,
                    all_programmes=all_deals,
                    industry_yelt=ind_yelt,
                    include_hedges=req.include_hedges,
                    yelt_by_sim_id=yelt_by_sim_id or None,
                    **rates,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router
