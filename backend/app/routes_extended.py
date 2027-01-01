"""Extended FastAPI routers for Phases 2b through 9."""

from __future__ import annotations

import json
import threading
from typing import Any, Callable, Literal

import numpy as np

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.adapters.cat_models import CatModelOrchestrator, ModelRunJob, ModelRunRequest
from app.adapters.exposure_eclipse import BoundDealSyncEvent, ExposureEclipseClient, ExposureProgrammeRef
from app.engine.allocation import RetroAllocationRequest, RetroAllocationResponse
from app.engine.backtest_scenario import (
    BacktestMatrixRequest,
    BacktestMatrixResponse,
    ReverseStressRequest,
    ReverseStressResponse,
    ScenarioCreate,
    ScenarioForgeService,
    ScenarioOut,
    run_all_direction_backtest,
)
from app.engine.burn_cost import (
    AsIfBurnEventsResponse,
    BurnCostRequest,
    BurnCostResponse,
    evaluate_burning_cost,
    resolve_as_if_events,
    technical_basis_from_layers,
)
from app.engine.experience_blend import peril_el_from_events
from app.engine.pareto_burn import (
    LayerElBlendItem,
    LayerElBlendSaveRequest,
    LayerPerilCatElRow,
    LayerPerilElFitItem,
    LayerPerilElFitSaveRequest,
    ParetoFitRequest,
    ParetoFitResponse,
    fit_pareto_burn_model,
    load_layer_el_blends,
    load_layer_peril_fits,
    save_layer_el_blends,
    save_layer_peril_fits,
)
from app.engine.yelt_reshaper import (
    CalibrateUpliftRequest,
    CalibrateUpliftResponse,
    OepTargetPoint,
    ProgrammeYeltReshapeRequest,
    ReshapeScopeError,
    YeltReshapeRequest,
    YeltReshapeResponse,
    calibrate_uplift_curve,
    reshape_yelt_curve,
    resolve_calibration_keys,
    table_to_deal_rate,
    uplift_rules_for_calibration,
)
from app.services.heavy_eval import single_flight
from app.services.uw_memo import (
    UwMemoResponse,
    UwMemoSaveRequest,
    draft_ai_uw_memo,
    load_uw_memo,
    save_uw_memo,
)
from app.services.kraken_ask import (
    AcceptDraftRequest,
    AiGenerationOut,
    AiNoteDraftOut,
    AskKrakenRequest,
    AskKrakenResponse,
    KrakenAskError,
    ManualDraftRequest,
    NoteRefreshRequest,
    NoteRefreshResponse,
    UpdateDraftRequest,
    accept_draft,
    ask_kraken,
    create_manual_draft,
    dismiss_draft,
    get_draft,
    list_drafts,
    list_generations,
    log_draft_error,
    note_refresh_status,
    refresh_notes_now,
    run_renewal_generation,
    schedule_renewal_generations,
    update_draft_body,
)
from app.services.directory_settings import (
    BrokerCompanyUpsert,
    BrokerContactEntry,
    BrokerContactUpsert,
    DirectoryEntry,
    DirectorySettings,
    DirectorySettingsOut,
    get_directory,
    save_directory,
    upsert_broker_company,
    upsert_broker_contact,
)
from app.services.llm_router import (
    AiAgentRunRequest,
    AiAgentRunResponse,
    AiSettingsOut,
    AiSettingsUpdateRequest,
    get_ai_settings,
    run_embedded_ai_agent,
    save_ai_settings,
)
from app.services.cat_model_recipes import (
    BookRevaluationRequest,
    BookRevaluationResponse,
    ExecuteRecipeRequest,
    ExposureDatabaseOut,
    ExposureDatabaseUpsertRequest,
    ProgrammeModelRecipeOut,
    ProgrammeModelRecipeSaveRequest,
    ensure_exposure_databases_seeded,
    execute_programme_recipe,
    get_or_init_programme_recipe,
    lock_programme_recipe_at_bind,
    run_book_model_revaluation,
    save_programme_recipe,
    upsert_exposure_database,
)
from app.engine.sim_generator import REGION_PERILS
from app.engine.snapshot_table import event_table
from app.services.book_tables import active_master_yelt, book_yelts_for_deals
from app.services.currency import book_currency, book_fx_rates
from app.services.as_if_burn import load_as_if_burn_events, save_as_if_burn_events
from app.services.burn_year_window import (
    BurnYearWindowDocument,
    BurnYearWindowSaveRequest,
    load_burn_year_window,
    save_burn_year_window,
)
from app.services.exposure_trend import (
    ExposureTrendDocument,
    ExposureTrendSaveRequest,
    load_exposure_trend,
    save_exposure_trend,
)
from app.services.pcs_catalog import (
    PcsEventRecord,
    PcsMatchRequest,
    PcsMatchResponse,
    load_pcs_catalog,
    match_pcs_events,
    search_pcs_catalog,
)
from app.engine.retro_market import build_hedge_package, rank_unl_hedge_ideas
from app.services.inwards_retro_points import InwardsRetroPoints, list_inwards_retro_points
from app.services.retro_curves import BookRetroCurves, BookRetroCurvesWrite, load_book_retro_curves, save_book_retro_curves
from app.engine.optimizer import (
    FrontierExplorerResponse,
    FrontierPoint,
    OptimizerBaselineResponse,
    OptimizerCandidatesPage,
    OptimizerLayerCatalogItem,
    OptimizerMode,
    OptimizerRequest,
    OptimizerResponse,
    RetroHedgeIdeasRequest,
    RetroHedgeIdeasResponse,
    OptimizerStatusCount,
    _build_vectors,
    compute_optimizer_baseline,
    default_optimizer_statuses,
    list_optimizable_layers,
    optimizer_link_target_statuses,
    resolve_optimizer_statuses,
)
from app.services.optimizer_portfolios import register_portfolio_result_routes, remember_explored_portfolio
from app.services.optimizer_runs import register_saved_run_routes
from app.engine.pricing_periods_fx import (
    DEFAULT_FX_TABLES,
    FxRateTable,
    SeasonalEarningResponse,
    TechnicalPricingRequest,
    TechnicalPricingResponse,
    compute_seasonal_earning,
    convert_currency,
)
from app.services.calc_dispatch import (
    dispatch_deal_analytics,
    dispatch_gross_net_allocation,
    dispatch_model_change,
    dispatch_portfolio_rollup,
    dispatch_programme_dag,
)
from app.engine.synthetic import SyntheticLossRequest, generate_synthetic_freq_sev
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, DeterministicRunResponse, ProgrammeDeal, UpliftRule
from app.db.database import get_session
from app.models.enums import (
    ContractDirection,
    InstrumentType,
    LinkType,
    NodeType,
    PerilCode,
    PlacementType,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
    is_hedge_direction,
)
from app.models.phase1 import (
    ContractCreate,
    ContractLayerSpec,
    ContractFull,
    ContractNoteCreate,
    ContractNoteOut,
    ContractUpdate,
    LinkPriorRequest,
    ProgrammeProfile,
    RenewalChainRow,
    RenewProgrammeRequest,
    SimSetDetail,
)
from app.services.branching import (
    BranchCreate,
    BranchDiffResponse,
    BranchOut,
    BranchService,
    apply_branch_overrides,
)
from app.services.business_planning import (
    BusinessPlanEvaluateResponse,
    BusinessPlanOut,
    BusinessPlanSpec,
    BusinessPlanStore,
    BusinessPlanSummary,
    BusinessPlanVarianceResponse,
    evaluate_current_vs_planned_variance,
    BusinessPlanWrite,
    build_business_plan_portfolios,
    evaluate_business_plan,
)
from app.services.optimizer_dispatch import OptimizerOperation, dispatch_optimizer_run
from app.services.claims import (
    ClaimBatchImportRequest,
    ClaimBatchImportResponse,
    ClaimConflictError,
    ClaimCreate,
    ClaimNotFound,
    ClaimOut,
    ClaimRevision,
    ClaimUpdate,
    ClaimsService,
)
from app.engine.pricing_link import validate_layer_brokerage
from app.services.our_share import contract_signed_line, contract_written_line
from app.services.contracts import (
    ContractStore,
    compute_programme_loss_ratio,
    displayed_programme_rarc,
    enrich_layers_with_loss_ratio,
    contract_layers,
    contract_to_programme_deal,
)
from app.services.rate_change import build_programme_rate_change
from app.services.node_outputs import resolve_pricing_links
from app.services.exports import (
    build_portfolio_csv,
    build_portfolio_tearsheet_html,
    build_programme_tearsheet_html,
    programme_rate_change_line,
)
from app.services.fund_assumptions import (
    FundAssumptionsOut,
    FundAssumptionsSave,
    apply_optimizer_assumptions,
    apply_retro_assumptions,
    load_fund_assumptions,
    optimizer_assumption_record,
    rollup_rate_kwargs,
    save_fund_assumptions,
)
from app.services.fund_ops import CashEntry, EventReserve, FundOpsStore, InvestorSeries, MarketMark, SlipIntakeDraft, check_permission
from app.services.lineage import LineageRegistry
from app.services.node_outputs import resolve_pricing_links
from app.services.preferences import (
    PreferenceOut,
    PreferenceWrite,
    delete_preference,
    get_preference,
    list_preferences,
    save_preference,
)
from app.services.portfolio_snapshot import (
    is_ilw_programme,
    load_planned_candidates,
    make_snapshot_resolver,
    scope_from_params,
    select_in_force_hedges,
    select_unl_snapshot_contracts,
)
from app.services.sim_sets import SimSetStore


class SlipTextPayload(BaseModel):
    rawText: str


class FxConvertPayload(BaseModel):
    amount: float = Field(ge=0, le=1e15, allow_inf_nan=False)
    fromCurrency: str
    toCurrency: str
    profileId: str = "FX-2027-PLAN"


class ModelChangePayload(BaseModel):
    programmeId: str
    oldSimSetId: str
    newSimSetId: str
    view: ViewOfRisk = ViewOfRisk.ADJUSTED


class RetroApplyLayer(CamelModel):
    structure: Literal["AGGREGATE", "OCCURRENCE"]
    attachment_m: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    limit_m: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    line_pct: float = Field(gt=0, le=100, allow_inf_nan=False)
    rol_pct: float = Field(ge=0, le=500, allow_inf_nan=False)
    name: str | None = None
    # Cat XL only. Omitted keeps the contract default of one reinstatement at 100%.
    reinstatements: float | None = Field(default=None, ge=0, le=20)
    reinstatement_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)


class RetroApplyRequest(CamelModel):
    layers: list[RetroApplyLayer] = []
    status: Literal["QUOTED", "BOUND"] = "QUOTED"
    as_of_date: str | None = None
    treaty_year: int = Field(default=2027, ge=2000, le=2100)
    confirmed: bool = False


class RetroAppliedContract(CamelModel):
    programme_id: str
    programme_name: str
    structure: str
    status: str
    signed_line: float
    limit: float
    attachment: float
    deposit_premium: float
    rol: float


class RetroApplyResponse(CamelModel):
    created_contracts: list[RetroAppliedContract]
    count: int
    status: str


def create_extended_router(
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    ind_sim_id: str,
    cat_orch: CatModelOrchestrator | None = None,
    on_contracts_changed: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter()
    claims_svc = ClaimsService()
    branch_svc = BranchService()
    plan_store = BusinessPlanStore()
    forge_svc = ScenarioForgeService()
    cat_orch = cat_orch or CatModelOrchestrator()
    ee_client = ExposureEclipseClient(
        contract_store=contract_store,
        get_linked_edm_map=lambda: cat_orch.linked_edms,
    )
    ops_store = FundOpsStore()

    def _bound_deals():
        return [
            contract_to_programme_deal(c)
            for c in contract_store.list_contracts(status=ProgrammeStatus.BOUND)
            if not is_hedge_direction(c.direction) and c.structure != StructureType.ILW
        ]

    def _bound_all_deals():
        return [
            contract_to_programme_deal(c)
            for c in contract_store.list_contracts(status=ProgrammeStatus.BOUND)
        ]

    def _load_book_deals():
        deals = [contract_to_programme_deal(c) for c in contract_store.list_contracts()]
        return deals, {deal.programme_id: deal for deal in deals}

    def _plan_loader(plan_id: str):
        deals, status, _name = load_planned_candidates(
            plan_id,
            contract_store.list_contracts(),
            base_sim_id,
            ind_sim_id,
        )
        return deals, status

    def _master_yelt():
        return active_master_yelt(sim_store, base_sim_id)

    def _yelts_for(deals: list) -> dict:
        """Master-aligned book view of each programme's own loss table."""
        return book_yelts_for_deals(
            sim_store, deals, master_sim_id=_master_yelt().sim_set_id, base_sim_id=base_sim_id
        )

    def _plan_yelts(contracts: list) -> dict:
        """Book views for a plan: every live deal's table, and the base table its new deals use."""
        return book_yelts_for_deals(
            sim_store,
            contracts,
            master_sim_id=_master_yelt().sim_set_id,
            base_sim_id=base_sim_id,
            extra_sim_ids=(base_sim_id,),
        )

    def _eval_yoy_rate_change_pair(
        cur_c: Any,
        prior_c: Any,
        default_cur_prog: Any = None,
        default_cur_views: Any = None,
    ) -> tuple[Any, Any, str | None]:
        """Evaluate current & prior treaty years on an explicit apples-to-apples single-vendor basis.

        - Never reuses a cross-vendor bridged composite YELT when an explicit vendor (`RMS` / `AIR`) is requested.
        - Under `PRIMARY`, picks the firm primary vendor if both years have it, else automatically selects the
          shared vendor both years actually have so YoY rate change stays genuinely apples-to-apples.
        - If the two years have zero vendor overlap (or an explicitly requested vendor is missing on one year),
          discloses `"{cur_v} vs {prior_v}"` in `resolved_model_vendor` instead of falsely stamping a single vendor.
        """
        from app.engine.sim_generator import blank_yelt
        from app.services.cat_model_connections import get_primary_rollup_vendor
        from app.services.vendor_yelts import collect_ticked_runs, contract_has_vendor

        rc_pref = str(getattr(cur_c.profile, "rate_change_model_vendor", None) or "PRIMARY").strip().upper()
        base_trials = sim_store.get_yelt(base_sim_id).num_trials

        if rc_pref in ("RMS", "AIR"):
            target_v: str | None = rc_pref
        else:
            firm_v = get_primary_rollup_vendor()
            alt_v = "AIR" if firm_v == "RMS" else "RMS"
            if contract_has_vendor(cur_c, firm_v) and contract_has_vendor(prior_c, firm_v):
                target_v = firm_v
            elif contract_has_vendor(cur_c, alt_v) and contract_has_vendor(prior_c, alt_v):
                target_v = alt_v
            else:
                target_v = firm_v

        def _eval_one(tc: Any, req_v: str | None, reuse_prog: Any = None, reuse_views: Any = None) -> tuple[Any, str | None]:
            sel = collect_ticked_runs(tc)
            is_multi_vendor_contract = sel.has_explicit and len(sel.ordered_vendors) > 1
            if (
                reuse_prog is not None
                and reuse_views is not None
                and not is_multi_vendor_contract
                and (
                    not req_v
                    or str(getattr(reuse_prog, "active_model_view", "") or "").strip().upper() == req_v
                )
            ):
                rv = str(getattr(reuse_prog, "active_model_view", "") or "").strip().upper() or req_v
                return reuse_views, rv
            p_deal = contract_to_programme_deal(tc, requested_vendor=req_v, sim_store=sim_store)
            if (p_deal.sim_set_id or "").strip():
                p_yelt = sim_store.programme_yelt(p_deal.sim_set_id, num_trials=base_trials)
            else:
                p_yelt = blank_yelt(num_trials=base_trials)
            p_links = resolve_pricing_links(p_deal.graph, tc, contract_store.get_contract)
            p_eval, _ = dispatch_programme_dag(
                p_deal,
                p_yelt,
                LineageRegistry(persist=False),
                industry_yelt=sim_store.get_yelt(ind_sim_id),
                pricing_links=p_links,
                portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=tc.programme_id),
                need_events=False,
                unl_snapshot_loader=_load_book_deals,
                unl_yelt=_master_yelt(),
                exclude_programme_id=tc.programme_id,
                return_vectors=False,
            )
            act_v = str(getattr(p_deal, "active_model_view", "") or "").strip().upper() or None
            return p_eval.views, act_v

        cur_views, cur_v = _eval_one(cur_c, target_v, default_cur_prog, default_cur_views)
        prior_views, prior_v = _eval_one(prior_c, target_v)

        if cur_v and prior_v and cur_v != prior_v:
            resolved_label: str | None = f"{cur_v} vs {prior_v}"
        else:
            resolved_label = cur_v or prior_v or target_v
        return cur_views, prior_views, resolved_label

    def _make_unl_resolver(*, exclude_programme_id: str | None = None):
        del exclude_programme_id
        return make_snapshot_resolver(
            load_current=contract_store.list_contracts,
            load_yelt=_master_yelt,
            load_industry_yelt=lambda: sim_store.get_yelt(ind_sim_id),
            plan_loader=_plan_loader,
            load_yelt_by_sim_id=_yelts_for,
        )

    def _optimizer_universe(
        mode: OptimizerMode,
        included_statuses: list[ProgrammeStatus] | None,
        *,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        with_ilw_hedges: bool = False,
    ) -> tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal], int]:
        """Non-ILW deals in the selected statuses, filtered (and optionally searched and paged) in SQL.

        Returns the deals, a lookup that also holds the contracts their Pricing Outputs link to, and the
        number of deals matching before paging. `with_ilw_hedges` adds bound ILW hedges, which are
        part of the book being optimized even though ILWs are not offered as assumed candidates.
        """
        contracts, total = contract_store.query_contracts(
            statuses=resolve_optimizer_statuses(mode, included_statuses),
            exclude_structures=[StructureType.ILW],
            search=search,
            order_by="RECENT" if limit is None else "NAME",
            limit=limit,
            offset=offset,
        )
        deals = [contract_to_programme_deal(c) for c in contracts]
        lookup = {d.programme_id: d for d in deals}
        linked_ids = {
            str(n.params.get("contractId") or "").strip()
            for d in deals
            for n in d.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
        } - set(lookup) - {""}
        if linked_ids:
            targets, _ = contract_store.query_contracts(
                statuses=optimizer_link_target_statuses(included_statuses),
                programme_ids=linked_ids,
                exclude_structures=[StructureType.ILW],
            )
            lookup.update({c.programme_id: contract_to_programme_deal(c) for c in targets})
        if with_ilw_hedges:
            statuses = [
                s
                for s in resolve_optimizer_statuses(mode, included_statuses)
                if s in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)
            ]
            if statuses:
                bound, _ = contract_store.query_contracts(statuses=statuses)
                for c in select_in_force_hedges(bound):
                    if c.programme_id in lookup or not is_ilw_programme(c.structure, c.instrument):
                        continue
                    deal = contract_to_programme_deal(c)
                    deals.append(deal)
                    lookup[deal.programme_id] = deal
        return deals, lookup, total

    def _catalog_in_force_hedges(
        mode: OptimizerMode,
        included_statuses: list[ProgrammeStatus] | None,
        view: ViewOfRisk,
        *,
        search: str | None = None,
        currency: str | None = None,
    ) -> list[OptimizerLayerCatalogItem]:
        """In-force retro (UNL and ILW) for the selected statuses. Not a second solver item."""
        statuses = [
            s
            for s in resolve_optimizer_statuses(mode, included_statuses)
            if s in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)
        ]
        if not statuses:
            return []
        bound, _ = contract_store.query_contracts(statuses=statuses, search=search or None, order_by="NAME")
        hedges = [c for c in select_in_force_hedges(bound) if is_hedge_direction(c.direction)]
        if not hedges:
            return []
        deals = [contract_to_programme_deal(c) for c in hedges]
        lookup = {d.programme_id: d for d in deals}
        hedge_ids = set(lookup)
        linked_ids = {
            str(n.params.get("contractId") or "").strip()
            for d in deals
            for n in d.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
        } - set(lookup) - {""}
        if linked_ids:
            targets, _ = contract_store.query_contracts(programme_ids=linked_ids)
            lookup.update({c.programme_id: contract_to_programme_deal(c) for c in targets})
        try:
            layers = list_optimizable_layers(
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                view=view,
                mode=mode,
                included_statuses=statuses,
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
                target_currency=currency,
            )
        except ValueError as exc:
            # A deal the user has to fix. An empty list here would show a book with no hedges.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return [
            layer
            for layer in layers
            if layer.programme_id in hedge_ids
            and layer.layer_key != "cand-retro-ilw-fl"
            and is_hedge_direction(layer.direction)
            and layer.status in (ProgrammeStatus.BOUND.value, ProgrammeStatus.BOUND_FOR_OPS.value)
            and layer.current_share > 1e-9
        ]

    def _catalog_open_hedges(
        mode: OptimizerMode,
        included_statuses: list[ProgrammeStatus] | None,
        view: ViewOfRisk,
        *,
        search: str | None = None,
        currency: str | None = None,
    ) -> list[OptimizerLayerCatalogItem]:
        """Quoted and other selected hedges that are not already in force.

        The assumed page and the in-force pin both leave these out, so a quoted retro
        the solver can resize never appears in the participation list. ILW structures
        stay out: only a bound in-force ILW is a hedge the book already holds.
        """
        statuses = resolve_optimizer_statuses(mode, included_statuses)
        if not statuses:
            return []
        contracts, _ = contract_store.query_contracts(statuses=statuses, search=search or None, order_by="NAME")
        hedges = [
            c
            for c in contracts
            if is_hedge_direction(c.direction) and not is_ilw_programme(c.structure, c.instrument)
        ]
        if not hedges:
            return []
        deals = [contract_to_programme_deal(c) for c in hedges]
        lookup = {d.programme_id: d for d in deals}
        hedge_ids = set(lookup)
        linked_ids = {
            str(n.params.get("contractId") or "").strip()
            for d in deals
            for n in d.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
        } - set(lookup) - {""}
        if linked_ids:
            targets, _ = contract_store.query_contracts(programme_ids=linked_ids)
            lookup.update({c.programme_id: contract_to_programme_deal(c) for c in targets})
        try:
            layers = list_optimizable_layers(
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                view=view,
                mode=mode,
                included_statuses=statuses,
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
                target_currency=currency,
            )
        except ValueError as exc:
            # A deal the user has to fix. An empty list here would show a book with no hedges.
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        held = (ProgrammeStatus.BOUND.value, ProgrammeStatus.BOUND_FOR_OPS.value)
        return [
            layer
            for layer in layers
            if layer.programme_id in hedge_ids
            and layer.layer_key != "cand-retro-ilw-fl"
            and is_hedge_direction(layer.direction)
            and not (layer.status in held and layer.current_share > 1e-9)
        ]

    def _in_force_hedge_recovery(
        as_of_date: str | None,
        view: ViewOfRisk,
        resolver,
    ) -> tuple[np.ndarray | None, list[dict[str, Any]]]:
        """Annual recovery of the hedges in force at the snapshot, at their current lines."""
        clean = (as_of_date or "").strip()
        statuses = [ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS]
        if clean:
            statuses.append(ProgrammeStatus.EXPIRED)
        contracts, _ = contract_store.query_contracts(statuses=statuses)
        hedges = select_in_force_hedges(contracts, as_of_date=clean or None)
        if not hedges:
            return None, []
        deals = [contract_to_programme_deal(c) for c in hedges]
        lookup = {d.programme_id: d for d in deals}
        linked_ids = {
            str(n.params.get("contractId") or "").strip()
            for d in deals
            for n in d.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
        } - set(lookup) - {""}
        if linked_ids:
            targets, _ = contract_store.query_contracts(programme_ids=linked_ids)
            lookup.update({c.programme_id: contract_to_programme_deal(c) for c in targets})
        vec_req = OptimizerRequest(granularity="LAYER", view=view, included_statuses=statuses)
        items, mat = _build_vectors(
            deals,
            _master_yelt(),
            sim_store.get_yelt(ind_sim_id),
            vec_req,
            all_programmes=lookup,
            portfolio_unl_resolver=resolver,
            yelt_by_sim_id=_yelts_for(list(lookup.values())),
        )
        recovery = np.zeros(mat.shape[1], dtype=np.float64)
        by_programme: dict[str, dict[str, Any]] = {}
        structure_of = {c.programme_id: getattr(c.structure, "value", str(c.structure)) for c in hedges}
        for i, it in enumerate(items):
            if not is_hedge_direction(it["direction"]):
                continue
            share = max(0.0, float(it["current_share"]))
            row = -np.asarray(mat[i], dtype=np.float64) * share
            recovery += row
            pid = str(it["programme_id"])
            entry = by_programme.setdefault(
                pid,
                {
                    "programme_id": pid,
                    "name": str(it.get("programme_name") or pid),
                    "structure": structure_of.get(pid, str(it.get("layer_structure") or "")),
                    "status": str(it.get("status") or ""),
                    "line_pct": round(share * 100.0, 2),
                    "premium_m": 0.0,
                    "expected_recovery_m": 0.0,
                },
            )
            entry["premium_m"] = round(entry["premium_m"] + share * float(it.get("prem_1x") or 0.0), 4)
            entry["expected_recovery_m"] = round(entry["expected_recovery_m"] + float(np.mean(row)), 4)
        return recovery, list(by_programme.values())

    def _make_optimizer_unl_resolver():
        """SQL-scoped snapshot resolver for optimizer routes (never calls `list_contracts()`)."""

        def _load_current():
            candidates, _ = contract_store.query_contracts(
                statuses=[ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED],
            )
            return candidates

        return make_snapshot_resolver(
            load_current=_load_current,
            load_yelt=_master_yelt,
            load_industry_yelt=lambda: sim_store.get_yelt(ind_sim_id),
            plan_loader=_plan_loader,
            load_yelt_by_sim_id=_yelts_for,
        )

    def _load_optimizer_unl_deals() -> tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]:
        """Load UNL snapshot candidate deals from SQLite without running local simulation."""
        candidates, _ = contract_store.query_contracts(
            statuses=[ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED],
        )
        unl_deals = [contract_to_programme_deal(c) for c in candidates]
        by_id = {d.programme_id: d for d in unl_deals}
        linked_ids = {
            str(n.params.get("contractId") or "").strip()
            for d in unl_deals
            for n in d.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
        } - set(by_id) - {""}
        linked_deals: dict[str, ProgrammeDeal] = {}
        if linked_ids:
            targets, _ = contract_store.query_contracts(programme_ids=linked_ids)
            linked_deals = {c.programme_id: contract_to_programme_deal(c) for c in targets}
        return unl_deals, linked_deals

    def _plan_optimizer_universe(
        plan_id: str,
        *,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        with_ilw_hedges: bool = False,
    ) -> tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal], int, list[ProgrammeDeal]]:
        plan = plan_store.get_plan(plan_id)
        if not plan:
            raise HTTPException(status_code=404, detail=f"Business plan '{plan_id}' not found")
        _, proforma_deals, _, _, proforma_lookup = build_business_plan_portfolios(
            plan.spec,
            contract_store.list_contracts(),
            base_sim_id=base_sim_id,
            ind_sim_id=ind_sim_id,
        )
        non_ilw = [d for d in proforma_deals if not is_ilw_programme(d.structure, d.instrument)]
        # A plan's new deals are not in the live book. Keep them ahead of the page
        # so the first candidates page still shows the hypothetical that was just added.
        live_ids = {c.programme_id for c in contract_store.list_contracts()}
        non_ilw = [d for d in non_ilw if d.programme_id not in live_ids] + [
            d for d in non_ilw if d.programme_id in live_ids
        ]
        term = (search or "").strip().lower()
        if term:
            filtered = [
                d
                for d in non_ilw
                if term in d.cedent_name.lower()
                or term in d.programme_name.lower()
                or term in d.programme_id.lower()
                or term in (d.broker or "").lower()
            ]
        else:
            filtered = list(non_ilw)
        total = len(filtered)
        paged = filtered[offset : offset + limit] if limit is not None else filtered
        deals = list(paged)
        if with_ilw_hedges:
            for d in proforma_deals:
                if is_hedge_direction(d.direction) and is_ilw_programme(d.structure, d.instrument):
                    if all(x.programme_id != d.programme_id for x in deals):
                        deals.append(d)
        return deals, proforma_lookup, total, non_ilw

    def _stamp_assumptions(result, req: OptimizerRequest):
        record = optimizer_assumption_record(req)
        if hasattr(result, "model_copy"):
            return result.model_copy(update={"fund_assumptions": record})
        return result

    def _run_optimizer(operation: OptimizerOperation, req: OptimizerRequest, *, num_points: int | None = None):
        req = apply_optimizer_assumptions(req)
        if req.business_plan_id:
            deals, lookup, _, _ = _plan_optimizer_universe(req.business_plan_id, with_ilw_hedges=True)
            eff_req = req.model_copy(update={"included_statuses": list(ProgrammeStatus)})
        else:
            deals, lookup, _ = _optimizer_universe(req.mode, req.included_statuses, with_ilw_hedges=True)
            eff_req = req
        try:
            universe = list(deals)
            if lookup:
                universe.extend(lookup.values())
            try:
                snap_deals, snap_linked = _load_optimizer_unl_deals()
                universe.extend(snap_deals)
                universe.extend(snap_linked.values())
            except Exception:
                pass
            result = dispatch_optimizer_run(
                operation=operation,
                req=eff_req,
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                lineage=lineage,
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                unl_snapshot_loader=_load_optimizer_unl_deals,
                num_points=num_points,
                yelt_by_sim_id=_yelts_for(universe),
            )
            if operation == "frontier":
                return result
            return _stamp_assumptions(result, eff_req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _run_with_keepalive(work_fn: Callable[[], Any], *, heartbeat_s: float = 12.0):
        """Run `work_fn` synchronously up to `heartbeat_s`; if still running, stream JSON keepalive spaces.

        Cloud reverse proxies drop HTTP connections that stay silent for 60s, causing clients or
        load balancers to retry and enqueue duplicate jobs. Leading ASCII spaces (`0x20`) are valid
        RFC-8259 JSON whitespace ignored by `res.json()`, keeping the connection alive until the
        JSON payload completes. Fast runs (<12s) and validation errors return synchronously.
        """
        box: dict[str, Any] = {}
        done = threading.Event()

        def _target() -> None:
            try:
                box["result"] = work_fn()
            except BaseException as exc:
                box["error"] = exc
            finally:
                done.set()

        worker = threading.Thread(target=_target, daemon=True)
        worker.start()
        if done.wait(timeout=heartbeat_s):
            if "error" in box:
                raise box["error"]
            return box["result"]

        def _stream():
            yield b" "
            while not done.wait(timeout=heartbeat_s):
                yield b" "
            if "error" in box:
                raise box["error"]
            yield json.dumps(jsonable_encoder(box["result"], by_alias=True)).encode("utf-8")

        return StreamingResponse(
            _stream(),
            media_type="application/json",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ── Phase 2b: Burn Cost & Live Claims ──

    @router.get("/api/burn-cost/region-perils")
    def burn_region_perils(programme_id: str | None = Query(default=None, alias="programmeId")) -> dict[str, Any]:
        """Region and peril codes an as-if event can use: the house list, and with a programme
        also the keys of its own loss table."""
        keys = list(REGION_PERILS)
        if programme_id:
            c = contract_store.get_contract(programme_id)
            if not c:
                raise HTTPException(status_code=404, detail="Programme not found")
            from app.engine.slice_runner import programme_own_rp_keys

            # As-if events need a region and a peril, so a key without both is not offered.
            own = {k for k in programme_own_rp_keys(contract_to_programme_deal(c)) if "-" in k.strip("-")}
            keys += sorted(own - set(keys))
        regions = sorted({key.rsplit("-", 1)[0] for key in keys})
        perils = sorted({key.rsplit("-", 1)[-1] for key in keys})
        return {"regionPerils": keys, "regions": regions, "perils": perils}

    @router.get("/api/burn-cost/events", response_model=AsIfBurnEventsResponse)
    def get_burn_events(programme_id: str = Query(alias="programmeId")) -> AsIfBurnEventsResponse:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        return AsIfBurnEventsResponse(programme_id=programme_id, events=load_as_if_burn_events(programme_id))

    @router.get("/api/burn-cost/exposure", response_model=ExposureTrendDocument)
    def get_exposure_trend(programme_id: str = Query(alias="programmeId")) -> ExposureTrendDocument:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        return load_exposure_trend(programme_id)

    @router.put("/api/burn-cost/exposure", response_model=ExposureTrendDocument)
    def put_exposure_trend(req: ExposureTrendSaveRequest) -> ExposureTrendDocument:
        if not contract_store.get_contract(req.programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        return save_exposure_trend(req)

    @router.get("/api/burn-cost/year-window", response_model=BurnYearWindowDocument)
    def get_burn_year_window(programme_id: str = Query(alias="programmeId")) -> BurnYearWindowDocument:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        return load_burn_year_window(programme_id)

    @router.put("/api/burn-cost/year-window", response_model=BurnYearWindowDocument)
    def put_burn_year_window(req: BurnYearWindowSaveRequest) -> BurnYearWindowDocument:
        if not contract_store.get_contract(req.programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        return save_burn_year_window(req)

    @router.post("/api/burn-cost/evaluate", response_model=BurnCostResponse)
    def run_burn_cost(req: BurnCostRequest) -> BurnCostResponse:
        c = contract_store.get_contract(req.programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        prog = contract_to_programme_deal(c)
        # The same layer expected loss as the layers screen, including industry
        # losses and pricing links. A thinner pass priced hedges differently.
        from app.main import _layers_with_loss_ratio

        enriched_layers = _layers_with_loss_ratio(c, include_all_links=True)
        linked_layers = [layer for layer in enriched_layers if layer.linked_pricing_node_id]
        active_layers = linked_layers if linked_layers else enriched_layers
        missing_loss = bool(active_layers) and all(layer.expected_loss is None for layer in active_layers)
        mod_el = None if missing_loss else sum(layer.expected_loss or 0.0 for layer in active_layers)
        resolved = None
        if req.events is not None:
            try:
                # The programme's own loss-table keys are accepted as well as the house keys.
                resolved = resolve_as_if_events(req.events, prog)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if any(not h.currency and (h.source_ref or "").startswith("claim:") for h in req.custom_own_history or []):
            # A row taken from the claims ledger is in that claim's currency, whatever the deal's is.
            claim_ccy = {f"claim:{cl.claim_id}": cl.currency for cl in claims_svc.list_claims(programme_id=req.programme_id)}
            req = req.model_copy(update={"custom_own_history": [
                h if h.currency else h.model_copy(update={"currency": claim_ccy.get(h.source_ref or "")})
                for h in req.custom_own_history or []
            ]})
        prior = load_as_if_burn_events(c.prior_contract_id) if c.prior_contract_id else []
        from app.models.enums import is_outwards_hedge

        technical_layers = technical_basis_from_layers(active_layers, hedge=is_outwards_hedge(c))
        try:
            result = evaluate_burning_cost(
                req,
                prog,
                lineage,
                modelled_el_override=mod_el,
                resolved_events=resolved,
                prior_events=prior,
                technical_layers=technical_layers,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if resolved is not None:
            save_as_if_burn_events(req.programme_id, resolved)
        if missing_loss or any(layer.no_loss_data for layer in active_layers):
            cleared = {
                "recommended_technical_rol_pct": None,
                "recommended_technical_premium_m": None,
                "recommended_technical_components": None,
                "recommended_technical_assumptions": None,
                "recommended_technical_assumptions_unset": False,
                "recommended_technical_note": None,
            }
            result = result.model_copy(
                update={
                    "no_loss_data": True,
                    "modelled_el_m": None if missing_loss else result.modelled_el_m,
                    "credibility_blended_el_m": None if missing_loss else result.credibility_blended_el_m,
                    **(cleared if missing_loss else {}),
                }
            )
        return result

    @router.get("/api/pcs/events")
    def list_pcs_events(
        year: int | None = Query(default=None, ge=1900, le=2100),
        peril: str | None = Query(default=None),
        q: str | None = Query(default=None),
    ) -> dict[str, Any]:
        catalog = load_pcs_catalog()
        filtered = search_pcs_catalog(year=year, peril=peril, q=q, catalog=catalog)
        return {
            "events": [ev.model_dump(by_alias=True) for ev in filtered],
            "catalogSize": len(catalog),
        }

    @router.post("/api/pcs/match", response_model=PcsMatchResponse)
    def match_pcs(req: PcsMatchRequest) -> PcsMatchResponse:
        return match_pcs_events(req.rows, use_ai=req.use_ai)

    @router.get("/api/claims", response_model=list[ClaimOut])
    def list_claims(programme_id: str | None = Query(default=None, alias="programmeId")) -> list[ClaimOut]:
        return claims_svc.list_claims(programme_id=programme_id)

    @router.post("/api/claims", response_model=ClaimOut)
    def create_claim(payload: ClaimCreate) -> ClaimOut:
        check_permission("underwriter", "create", "claim")
        if not contract_store.get_contract(payload.programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        existing = claims_svc.list_claims(programme_id=payload.programme_id)
        if any(c.claim_no == payload.claim_no for c in existing):
            raise HTTPException(status_code=409, detail=f"Claim {payload.claim_no} already exists for this programme; revise it instead")
        try:
            return claims_svc.create_claim(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/claims/import-batch", response_model=ClaimBatchImportResponse)
    def import_claims_batch(req: ClaimBatchImportRequest) -> ClaimBatchImportResponse:
        check_permission("underwriter", "create", "claim")
        if not contract_store.get_contract(req.programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        try:
            return claims_svc.import_claims_batch(req.programme_id, req.claims, entered_name=req.entered_name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/claims/{claim_id}/revise", response_model=ClaimOut)
    def revise_claim(claim_id: str, rev: ClaimRevision) -> ClaimOut:
        try:
            out = claims_svc.revise_claim(claim_id, rev)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not out:
            raise HTTPException(status_code=404, detail="Claim not found")
        return out

    def _update_claim(claim_id: str, payload: ClaimUpdate) -> ClaimOut:
        check_permission("underwriter", "update", "claim")
        try:
            return claims_svc.update_claim(claim_id, payload)
        except ClaimNotFound:
            raise HTTPException(status_code=404, detail="Claim not found") from None
        except ClaimConflictError as exc:
            raise HTTPException(status_code=409, detail=exc.detail) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.patch("/api/claims/{claim_id}", response_model=ClaimOut)
    def patch_claim(claim_id: str, payload: ClaimUpdate) -> ClaimOut:
        return _update_claim(claim_id, payload)

    @router.put("/api/claims/{claim_id}", response_model=ClaimOut)
    def put_claim(claim_id: str, payload: ClaimUpdate) -> ClaimOut:
        return _update_claim(claim_id, payload)

    @router.delete("/api/claims/{claim_id}", response_model=ClaimOut)
    def delete_claim(claim_id: str, entered_name: str = Query(default="", alias="enteredName")) -> ClaimOut:
        check_permission("underwriter", "delete", "claim")
        try:
            out = claims_svc.delete_claim(claim_id, entered_name=entered_name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not out:
            raise HTTPException(status_code=404, detail="Claim not found")
        return out

    @router.post("/api/claims/evaluate/{programme_id}", response_model=DeterministicRunResponse)
    def evaluate_programme_claims(programme_id: str, hours_clause: int = Query(default=72, ge=0, le=8760)) -> DeterministicRunResponse:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        try:
            return claims_svc.evaluate_claims_for_programme(
                contract_to_programme_deal(c), lineage, hours_clause=hours_clause
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ── Phase 3: Gross vs Net Retro Cost & Benefit Allocation + Waterfall ──

    @router.post("/api/allocation/gross-net", response_model=RetroAllocationResponse)
    def run_gross_net_allocation(req: RetroAllocationRequest) -> RetroAllocationResponse:
        from app.services.calc_cache import calculation, content_hash_of, deal_stamp, result_key, serve_cached, yelt_stamp
        from app.services.fund_assumptions import rollup_rate_kwargs

        req = apply_retro_assumptions(req)
        all_deals = {c.programme_id: contract_to_programme_deal(c) for c in contract_store.list_contracts()}
        bound = _bound_deals()
        yelt = _master_yelt()
        ind_yelt = sim_store.get_yelt(ind_sim_id)
        custom_yelts = _yelts_for([*bound, *all_deals.values()])
        key = result_key(
            "retro_allocation",
            {
                "request": req.model_dump(mode="json"),
                "bound": deal_stamp(bound),
                "book": deal_stamp(all_deals.values()),
                "yelt": content_hash_of(yelt),
                "industry": content_hash_of(ind_yelt),
                "extra_yelts": yelt_stamp(custom_yelts),
                "rates": rollup_rate_kwargs(),
            },
        )

        def compute() -> RetroAllocationResponse:
            with calculation("Run pressed"):
                return dispatch_gross_net_allocation(
                    req=req,
                    programmes=bound,
                    yelt=yelt,
                    ind_yelt=ind_yelt,
                    lineage=lineage,
                    all_programmes=all_deals,
                    yelt_by_sim_id=custom_yelts or None,
                )

        return serve_cached(key, compute)

    # ── Phase 3b: Portfolio Branching, All-Direction Backtest Matrix & Scenario Forge ──

    @router.get("/api/branches", response_model=list[BranchOut])
    def list_branches() -> list[BranchOut]:
        return branch_svc.list_branches()

    @router.post("/api/branches", response_model=BranchOut)
    def create_branch(payload: BranchCreate) -> BranchOut:
        known = {c.programme_id for c in contract_store.list_contracts()}
        unknown = (set(payload.signed_line_overrides) | set(payload.excluded_programme_ids)) - known
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown programme(s) in branch: {sorted(unknown)}")
        return branch_svc.create_branch(payload, lineage)

    @router.post("/api/branches/{branch_id}/diff", response_model=BranchDiffResponse)
    def diff_branch(
        branch_id: str,
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
        total_capital: float = Query(default=160.0, alias="totalCapital", gt=0),
    ) -> BranchDiffResponse:
        from app.services.calc_cache import calculation

        br = branch_svc.get_branch(branch_id)
        if not br:
            raise HTTPException(status_code=404, detail="Branch not found")
        bound_for_branch = _bound_deals()
        branch_deals = apply_branch_overrides(bound_for_branch, br)
        with calculation("Run pressed"):
            return branch_svc.diff_branch(
                branch=br,
                baseline_programmes=bound_for_branch,
                yelt=_master_yelt(),
                view=view,
                total_capital=total_capital,
                lineage=lineage,
                yelt_by_sim_id=_yelts_for([*bound_for_branch, *branch_deals]) or None,
            )

    @router.post("/api/backtest/matrix", response_model=BacktestMatrixResponse)
    def run_backtest_matrix(req: BacktestMatrixRequest) -> BacktestMatrixResponse:
        from app.services.calc_cache import calculation, deal_stamp, result_key, serve_cached

        br = branch_svc.get_branch(req.branch_id) if req.branch_id else None
        if req.branch_id and br is None:
            raise HTTPException(status_code=404, detail="Branch not found")
        rates = rollup_rate_kwargs()
        bound = _bound_deals()
        book = [contract_to_programme_deal(c) for c in contract_store.list_contracts()]
        key = result_key(
            "backtest",
            {
                "request": req.model_dump(mode="json"),
                "bound": deal_stamp(bound),
                "book": deal_stamp(book),
                "branch": None if br is None else getattr(br, "content_hash", None) or br.branch_id,
                "rates": rates,
            },
        )

        def compute() -> BacktestMatrixResponse:
            with calculation("Run pressed"):
                return run_all_direction_backtest(
                    req=req,
                    baseline_programmes=bound,
                    branch=br,
                    lineage=lineage,
                    net_yield_pct=rates["collateral_yield_pct"] - rates["management_fee_pct"],
                )

        return serve_cached(key, compute)

    @router.get("/api/books/{book_id}/retro-market-curves", response_model=BookRetroCurves)
    def get_book_retro_curves(book_id: str) -> BookRetroCurves:
        """The book's saved rate-on-line chart. Missing books start from the default curve."""
        if not book_id.strip():
            raise HTTPException(status_code=404, detail="Book not found")
        return load_book_retro_curves(book_id.strip())

    @router.put("/api/books/{book_id}/retro-market-curves", response_model=BookRetroCurves)
    def put_book_retro_curves(book_id: str, body: BookRetroCurvesWrite) -> BookRetroCurves:
        """Save the chart on the book. This does not bind or change any live programme.

        Creating retro contracts still requires POST /api/optimizer/retro-apply with
        confirmed=true. Binding a programme still requires POST /api/programmes/{id}/bind.
        """
        if not book_id.strip():
            raise HTTPException(status_code=404, detail="Book not found")
        return save_book_retro_curves(book_id.strip(), body)

    @router.get("/api/books/{book_id}/inwards-retro-points", response_model=InwardsRetroPoints)
    def get_inwards_retro_points(book_id: str) -> InwardsRetroPoints:
        """Stored inwards retro layers for the Catastrophe XL chart. Does not run a loss model."""
        if not book_id.strip():
            raise HTTPException(status_code=404, detail="Book not found")
        return list_inwards_retro_points(book_id.strip())

    @router.get("/api/scenarios", response_model=list[ScenarioOut])
    def list_scenarios() -> list[ScenarioOut]:
        return forge_svc.list_scenarios()

    @router.post("/api/scenarios", response_model=ScenarioOut)
    def create_scenario(payload: ScenarioCreate) -> ScenarioOut:
        return forge_svc.create_scenario(payload)

    @router.post("/api/scenarios/reverse-stress", response_model=ReverseStressResponse)
    def run_reverse_stress(req: ReverseStressRequest) -> ReverseStressResponse:
        rates = rollup_rate_kwargs()
        try:
            return forge_svc.reverse_stress(
                req,
                _bound_deals(),
                lineage,
                net_yield_pct=rates["collateral_yield_pct"] - rates["management_fee_pct"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ── Business Planning (Snapshot -> Pro-Forma Target Date Projection) ──

    @router.get("/api/business-plans", response_model=list[BusinessPlanSummary])
    def list_business_plans() -> list[BusinessPlanSummary]:
        return plan_store.list_plans()

    @router.post("/api/business-plans", response_model=BusinessPlanOut)
    def create_business_plan(payload: BusinessPlanWrite) -> BusinessPlanOut:
        return plan_store.create_plan(payload)

    @router.get("/api/business-plans/{plan_id}", response_model=BusinessPlanOut)
    def get_business_plan(plan_id: str) -> BusinessPlanOut:
        found = plan_store.get_plan(plan_id)
        if not found:
            raise HTTPException(status_code=404, detail="Business plan not found")
        return found

    @router.put("/api/business-plans/{plan_id}", response_model=BusinessPlanOut)
    def update_business_plan(plan_id: str, payload: BusinessPlanWrite) -> BusinessPlanOut:
        updated = plan_store.update_plan(plan_id, payload)
        if not updated:
            raise HTTPException(status_code=404, detail="Business plan not found")
        return updated

    @router.delete("/api/business-plans/{plan_id}")
    def delete_business_plan(plan_id: str) -> dict[str, Any]:
        if not plan_store.delete_plan(plan_id):
            raise HTTPException(status_code=404, detail="Business plan not found")
        return {"deleted": True, "planId": plan_id}

    @router.post("/api/business-plans/evaluate", response_model=BusinessPlanEvaluateResponse)
    def evaluate_business_plan_route(spec: BusinessPlanSpec) -> BusinessPlanEvaluateResponse:
        contracts = contract_store.list_contracts()
        try:
            return evaluate_business_plan(
                spec,
                all_contracts=contracts,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                lineage=lineage,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                yelt_by_sim_id=_plan_yelts(contracts) or None,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                unl_snapshot_loader=_load_optimizer_unl_deals,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ── Phase 4: True HiGHS Constrained Portfolio Optimizer & Efficient Frontier ──

    @router.post("/api/optimizer/solve", response_model=OptimizerResponse)
    def run_optimizer(req: OptimizerRequest):
        return _run_with_keepalive(lambda: _run_optimizer("solve", req))

    @router.post("/api/optimizer/frontier", response_model=list[FrontierPoint])
    def run_frontier(req: OptimizerRequest, num_points: int = Query(default=6, ge=2, le=12)):
        return _run_with_keepalive(lambda: _run_optimizer("frontier", req, num_points=num_points))

    @router.get("/api/optimizer/layers", response_model=list[OptimizerLayerCatalogItem])
    def get_optimizer_layers(
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
        mode: OptimizerMode = Query(default="FORWARD_PLANNING"),
        included_statuses: list[ProgrammeStatus] | None = Query(default=None, alias="includedStatuses"),
        business_plan_id: str | None = Query(default=None, alias="businessPlanId"),
    ) -> list[OptimizerLayerCatalogItem]:
        """Every layer of every deal in the selected statuses (or saved Business Plan), unpaged, plus bound ILW hedges.

        Prefer `/api/optimizer/candidates` for a page. This catalog is what book-wide participation
        presets apply to, so an in-force ILW hedge is visible from any page.
        """
        if business_plan_id:
            deals, lookup, _, _ = _plan_optimizer_universe(business_plan_id, with_ilw_hedges=True)
            eff_statuses: list[ProgrammeStatus] | None = list(ProgrammeStatus)
        else:
            deals, lookup, _ = _optimizer_universe(mode, included_statuses or None, with_ilw_hedges=True)
            eff_statuses = included_statuses or None
        try:
            return list_optimizable_layers(
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                view=view,
                mode=mode,
                included_statuses=eff_statuses,
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/optimizer/candidates", response_model=OptimizerCandidatesPage)
    def get_optimizer_candidates(
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
        mode: OptimizerMode = Query(default="FORWARD_PLANNING"),
        included_statuses: list[ProgrammeStatus] | None = Query(default=None, alias="includedStatuses"),
        business_plan_id: str | None = Query(default=None, alias="businessPlanId"),
        search: str = Query(default="", max_length=120),
        limit: int = Query(default=25, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> OptimizerCandidatesPage:
        """One page of the deals a portfolio is built from, with their layers and per-status deal counts."""
        if business_plan_id:
            deals, lookup, matched, all_plan_non_ilw = _plan_optimizer_universe(
                business_plan_id,
                search=search,
                limit=limit,
                offset=offset,
            )
            all_statuses = list(ProgrammeStatus)
            # Same book as the solver: the plan's deals and the ILW hedges it holds.
            plan_currencies = {d.currency for d in all_plan_non_ilw}
            if len(plan_currencies) <= 1:
                plan_book, _, _, _ = _plan_optimizer_universe(business_plan_id, with_ilw_hedges=True)
                plan_currencies.update(d.currency for d in plan_book)
            plan_ccy = book_currency(plan_currencies)
            try:
                layers = list_optimizable_layers(
                    programmes=deals,
                    yelt=_master_yelt(),
                    ind_yelt=sim_store.get_yelt(ind_sim_id),
                    view=view,
                    mode=mode,
                    included_statuses=all_statuses,
                    all_programmes=lookup,
                    portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                    yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
                    target_currency=plan_ccy,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            plan_fx = book_fx_rates(all_plan_non_ilw, plan_ccy)
            plan_counts: dict[ProgrammeStatus, int] = {}
            deployed_cap = 0.0
            max_layer_lim = 0.0
            max_layer_lbl = ""
            cedent_lim: dict[str, float] = {}
            for d in all_plan_non_ilw:
                plan_counts[d.status] = plan_counts.get(d.status, 0) + 1
                to_plan = plan_fx[d.programme_id]
                deployed_cap += float(d.collateral_required) * to_plan
                lim_1x = ((d.limit / d.signed_line) if d.signed_line > 1e-6 else d.limit) * to_plan
                if not d.is_hedge:
                    cedent_lim[d.cedent_name] = cedent_lim.get(d.cedent_name, 0.0) + lim_1x
                    if lim_1x > max_layer_lim:
                        max_layer_lim = lim_1x
                        max_layer_lbl = f"{d.cedent_name} — {d.programme_name}"
            max_ced_name, max_ced_val = ("", 0.0)
            if cedent_lim:
                max_ced_name, max_ced_val = max(cedent_lim.items(), key=lambda kv: kv[1])

            return OptimizerCandidatesPage(
                mode=mode,
                view=view.value,
                included_statuses=all_statuses,
                default_statuses=default_optimizer_statuses(mode),
                uses_default_statuses=True,
                status_counts=[
                    OptimizerStatusCount(
                        status=s,
                        programmes=plan_counts.get(s, 0),
                        included=True,
                        default_included=s in default_optimizer_statuses(mode),
                    )
                    for s in ProgrammeStatus
                ],
                universe_programmes=len(all_plan_non_ilw),
                matched_programmes=matched,
                search=search.strip(),
                limit=limit,
                offset=offset,
                programme_ids=[d.programme_id for d in deals],
                layers=[l for l in layers if l.layer_key != "cand-retro-ilw-fl" and l.direction == "ASSUMED"],
                in_force_hedge_layers=[l for l in layers if l.layer_key != "cand-retro-ilw-fl" and is_hedge_direction(l.direction) and l.current_share > 1e-9],
                open_hedge_layers=[l for l in layers if l.layer_key != "cand-retro-ilw-fl" and is_hedge_direction(l.direction) and l.current_share <= 1e-9],
                retro_candidate=next((l for l in layers if l.layer_key == "cand-retro-ilw-fl"), None),
                universe_deployed_capital_m=round(deployed_cap, 4),
                universe_max_layer_limit_1x_m=round(max_layer_lim, 4),
                universe_max_layer_label=max_layer_lbl,
                universe_max_cedent_limit_1x_m=round(max_ced_val, 4),
                universe_max_cedent_name=max_ced_name,
                currency=plan_ccy,
            )
        chosen = included_statuses or None
        statuses = resolve_optimizer_statuses(mode, chosen)
        defaults = default_optimizer_statuses(mode)
        counts = contract_store.count_by_status(exclude_structures=[StructureType.ILW])
        page_ccy = contract_store.optimizer_universe_currency(statuses)
        deals, lookup, matched = _optimizer_universe(mode, chosen, search=search, limit=limit, offset=offset)
        try:
            layers = list_optimizable_layers(
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                view=view,
                mode=mode,
                included_statuses=chosen,
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
                target_currency=page_ccy,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        # Lightweight column-only SQL summary (selective rollup + currency-safe, zero DAG/YELT eval)
        summary = contract_store.summarize_optimizer_universe(
            statuses=statuses,
            link_target_statuses=optimizer_link_target_statuses(chosen),
            exclude_structures=[StructureType.ILW],
            target_currency=page_ccy,
        )

        return OptimizerCandidatesPage(
            mode=mode,
            view=view.value,
            included_statuses=statuses,
            default_statuses=defaults,
            uses_default_statuses=chosen is None,
            status_counts=[
                OptimizerStatusCount(
                    status=s,
                    programmes=counts.get(s, 0),
                    included=s in statuses,
                    default_included=s in defaults,
                )
                for s in ProgrammeStatus
            ],
            universe_programmes=sum(counts.get(s, 0) for s in statuses),
            matched_programmes=matched,
            search=search.strip(),
            limit=limit,
            offset=offset,
            programme_ids=[d.programme_id for d in deals],
            layers=[l for l in layers if l.layer_key != "cand-retro-ilw-fl" and l.direction == "ASSUMED"],
            in_force_hedge_layers=_catalog_in_force_hedges(mode, chosen, view, search=search.strip() or None, currency=page_ccy),
            open_hedge_layers=_catalog_open_hedges(mode, chosen, view, search=search.strip() or None, currency=page_ccy),
            retro_candidate=next((l for l in layers if l.layer_key == "cand-retro-ilw-fl"), None),
            universe_deployed_capital_m=float(summary["deployed_capital_m"]),
            universe_max_layer_limit_1x_m=float(summary["max_layer_limit_1x_m"]),
            universe_max_layer_label=str(summary["max_layer_label"]),
            universe_max_cedent_limit_1x_m=float(summary["max_cedent_limit_1x_m"]),
            universe_max_cedent_name=str(summary["max_cedent_name"]),
            currency=page_ccy,
        )

    @router.post("/api/optimizer/explore", response_model=FrontierExplorerResponse)
    def run_frontier_explorer(
        req: OptimizerRequest,
        num_points: int = Query(default=12, ge=4, le=20),
    ):
        def _explore_and_remember() -> FrontierExplorerResponse:
            result = _run_optimizer("explore", req, num_points=num_points)
            # The worker returns the point. This process writes it. The worker's disk is not the store.
            remember_explored_portfolio(req, result)
            return result

        return _run_with_keepalive(_explore_and_remember)

    register_saved_run_routes(router)
    register_portfolio_result_routes(router)

    @router.post("/api/optimizer/baseline", response_model=OptimizerBaselineResponse)
    def get_optimizer_baseline(req: OptimizerRequest) -> OptimizerBaselineResponse:
        """Compute exact current-portfolio baseline metrics & pass/breach readouts for configured constraints."""
        if req.business_plan_id:
            deals, lookup, _, _ = _plan_optimizer_universe(req.business_plan_id, with_ilw_hedges=True)
            eff_req = req.model_copy(update={"included_statuses": list(ProgrammeStatus)})
        else:
            deals, lookup, _ = _optimizer_universe(req.mode, req.included_statuses, with_ilw_hedges=True)
            eff_req = req
        try:
            return compute_optimizer_baseline(
                req=eff_req,
                programmes=deals,
                yelt=_master_yelt(),
                ind_yelt=sim_store.get_yelt(ind_sim_id),
                all_programmes=lookup,
                portfolio_unl_resolver=_make_optimizer_unl_resolver(),
                yelt_by_sim_id=_yelts_for([*deals, *lookup.values()]) or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/optimizer/retro-ideas", response_model=RetroHedgeIdeasResponse)
    def retro_hedge_ideas(req: RetroHedgeIdeasRequest) -> RetroHedgeIdeasResponse:
        """One suggested retro package plus single-cover ideas, on the UNL snapshot net of in-force hedges.

        Nothing is bought, and the assumed lines are not re-optimized.
        """
        clean = (req.as_of_date or "").strip()
        statuses = (
            [ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED]
            if clean
            else [ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS]
        )
        candidates, _ = contract_store.query_contracts(statuses=statuses, exclude_structures=[StructureType.ILW])
        snap = select_unl_snapshot_contracts(candidates, as_of_date=clean or None)
        resolver = _make_optimizer_unl_resolver()
        try:
            snapshot = resolver(scope_from_params({"asOfDate": clean or None}), req.view)
            events = snapshot[0]
            in_force_rec, in_force = (
                _in_force_hedge_recovery(clean or None, req.view, resolver)
                if req.include_in_force_hedges
                else (None, [])
            )
            # The snapshot is one value per row of its own loss table: the master's rows, then
            # the rows of programmes on other tables. Use that table's trial, event and day
            # columns so rows of one occurrence are priced as one event.
            subject_yelt = getattr(snapshot, "table", None) or _master_yelt()
            if len(subject_yelt.trial_ids) != len(events):
                raise ValueError(
                    "The portfolio snapshot does not line up with the master loss table "
                    f"({len(events):,} values vs {len(subject_yelt.trial_ids):,} rows)."
                )
            package = build_hedge_package(
                events,
                subject_yelt.trial_ids,
                subject_yelt.num_trials,
                req,
                in_force_rec,
                event_ids=subject_yelt.event_ids,
                day_of_year=subject_yelt.day_of_year,
            )
            ranked = rank_unl_hedge_ideas(
                events,
                subject_yelt.trial_ids,
                subject_yelt.num_trials,
                req,
                in_force_rec,
                event_ids=subject_yelt.event_ids,
                day_of_year=subject_yelt.day_of_year,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return RetroHedgeIdeasResponse(
            as_of_date=clean or None,
            programme_count=len(snap),
            subject_expected_loss_m=ranked["subject_expected_loss_m"],
            subject_tvar250_m=ranked["subject_tvar250_m"],
            considered=ranked["considered"],
            in_force_hedges=in_force,
            in_force_premium_m=round(sum(h["premium_m"] for h in in_force), 4),
            in_force_expected_recovery_m=round(sum(h["expected_recovery_m"] for h in in_force), 4),
            package=package,
            ideas=ranked["ideas"],
        )

    @router.post("/api/optimizer/retro-apply", response_model=RetroApplyResponse)
    def apply_retro_stack(req: RetroApplyRequest) -> RetroApplyResponse:
        """Create real UNL retro hedge contracts from a confirmed optimizer retro stack."""
        if not req.confirmed:
            raise HTTPException(
                status_code=400,
                detail="Confirmation is required before creating retro hedge contracts in the book.",
            )
        if not req.layers:
            raise HTTPException(status_code=422, detail="At least one retro layer is required.")
        if req.status == "BOUND":
            raise HTTPException(
                status_code=422,
                detail=(
                    "Retro apply cannot bind a hedge. Create the layers unbound, move them to "
                    "Authorized or Firm Order, then bind the chosen layers."
                ),
            )

        snapshot_date = (req.as_of_date or "").strip() or f"{req.treaty_year}-01-01"
        renewal_period = f"J{str(req.treaty_year)[-2:]}"
        target_status = ProgrammeStatus(req.status)
        created: list[RetroAppliedContract] = []
        # One transaction: a later layer failure rolls back every contract from this request.
        db = get_session()
        pending: list[Any] = []
        try:
            for layer in req.layers:
                is_agg = layer.structure == "AGGREGATE"
                kind = "Agg XL" if is_agg else "Cat XL"
                signed_line = round(max(0.0, min(1.0, float(layer.line_pct) / 100.0)), 6)
                rol_frac = round(float(layer.rol_pct) / 100.0, 6)
                deposit_prem = round(float(layer.limit_m) * rol_frac, 6)
                prog_name = (layer.name or "").strip() or f"Retro {kind} {layer.limit_m:.0f}M xs {layer.attachment_m:.1f}M"
                # Stamp the priced Cat XL terms onto the new contract only. Agg XL stays annual.
                # The deposit stays the original premium; the kernel charges reinstatement pro rata.
                layer_specs: list[ContractLayerSpec] = []
                if not is_agg and (
                    "reinstatements" in layer.model_fields_set or "reinstatement_pct" in layer.model_fields_set
                ):
                    layer_specs = [
                        ContractLayerSpec(
                            name=prog_name,
                            layer_type="OCC_XL",
                            limit=float(layer.limit_m),
                            attachment=float(layer.attachment_m),
                            deposit_premium=deposit_prem,
                            rol=rol_frac,
                            reinstatements=1.0 if layer.reinstatements is None else float(layer.reinstatements),
                            rip_rate=(
                                1.0
                                if layer.reinstatement_pct is None
                                else round(float(layer.reinstatement_pct) / 100.0, 6)
                            ),
                            written_line=signed_line,
                            signed_line=signed_line,
                            brokerage_pct=0.0,
                        )
                    ]
                payload = ContractCreate(
                    programme_id=None,
                    cedent_name="RoaringLion UNL Book",
                    programme_name=prog_name,
                    treaty_year=req.treaty_year,
                    renewal_period=renewal_period,
                    office="BDA",
                    underwriter="Lead Underwriter",
                    broker="Retro Market",
                    status=target_status,
                    direction=ContractDirection.EXTERNAL_RETRO,
                    is_hedge=True,
                    structure=StructureType.AGG_XL if is_agg else StructureType.OCC_XL,
                    instrument=InstrumentType.UNL,
                    placement=PlacementType.PRIVATE,
                    inception_date=f"{req.treaty_year}-01-01",
                    expiry_date=f"{req.treaty_year}-12-31",
                    portfolio_snapshot_date=snapshot_date,
                    written_line=signed_line,
                    signed_line=signed_line,
                    limit=float(layer.limit_m),
                    attachment=float(layer.attachment_m),
                    deposit_premium=deposit_prem,
                    rol=rol_frac,
                    brokerage_pct=0.0,
                    collateral_required=0.0,
                    currency="USD",
                    sim_set_id=base_sim_id,
                    region_perils=[],
                    perils=[PerilCode.WS, PerilCode.EQ],
                    custom_tags=["Retro", "Hedge", "UNL", "Optimizer"],
                    layers=layer_specs,
                    profile=ProgrammeProfile(
                        legal_entity="RoaringLion Re Transformer",
                        trading_unit="Retro & Hedging",
                        planning_class="UNL Retrocession",
                        new_or_renewal="NEW",
                        cedent_group="RoaringLion Cat Fund (Ceded)",
                        cedent_country="BMU",
                        broker_group="Retro Market",
                        limit_basis="UNL",
                        inuring_note=f"Added from Frontier Explorer joint retro stack ({kind} {layer.limit_m:.0f}M xs {layer.attachment_m:.1f}M at {layer.line_pct:.0f}% line).",
                    ),
                )
                pending.append(
                    contract_store.create_contract(
                        payload,
                        lineage,
                        session=db,
                        commit=False,
                        record_lineage=False,
                    )
                )
            db.commit()
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        for full in pending:
            lineage.add_link(full.programme_id, full.sim_set_id, LinkType.USES_LOSSES)
            lineage.add_link(full.programme_id, full.graph.graph_id, LinkType.USES_STRUCTURE)
            created.append(
                RetroAppliedContract(
                    programme_id=full.programme_id,
                    programme_name=full.programme_name,
                    structure=full.structure.value,
                    status=full.status.value,
                    signed_line=full.signed_line,
                    limit=full.limit,
                    attachment=full.attachment,
                    deposit_premium=full.deposit_premium,
                    rol=full.rol,
                )
            )
        return RetroApplyResponse(
            created_contracts=created,
            count=len(created),
            status=target_status.value,
        )

    # ── Phase 5: Cat Model API Orchestrator & Synthetic Freq-Sev Generator ──

    @router.post("/api/model-runs", response_model=ModelRunJob)
    def trigger_model_run(req: ModelRunRequest) -> ModelRunJob:
        if not contract_store.get_contract(req.programme_id):
            raise HTTPException(status_code=404, detail="Programme not found")
        if not (req.edm_database_name or "").strip():
            raise HTTPException(
                status_code=422,
                detail="No exposure database is stored for this programme. Name the uploaded database before running a model.",
            )
        try:
            return cat_orch.submit_run(req, sim_store, lineage, contract_store=contract_store)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/model-runs", response_model=list[ModelRunJob])
    def list_model_runs() -> list[ModelRunJob]:
        return cat_orch.list_jobs()

    @router.post("/api/synthetic/generate", response_model=SimSetDetail)
    def generate_synthetic(req: SyntheticLossRequest) -> SimSetDetail:
        return generate_synthetic_freq_sev(req, sim_store, lineage)

    # ── Phase 6: Bi-Directional ExposureEclipse Integration ──

    @router.get("/api/integrations/exposure-eclipse/programmes", response_model=list[ExposureProgrammeRef])
    def list_ee_programmes() -> list[ExposureProgrammeRef]:
        return ee_client.list_exposure_programmes()

    @router.post("/api/integrations/exposure-eclipse/sync-bound/{programme_id}", response_model=BoundDealSyncEvent)
    def sync_bound_to_ee(programme_id: str) -> BoundDealSyncEvent:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        return ee_client.record_bound_sync(
            programme_id=c.programme_id,
            ee_programme_id=c.exposure_eclipse_programme_id,
            status=c.status.value,
            signed_line=c.signed_line,
            limit_m=c.limit,
            rol=c.rol,
        )

    # ── Phase 7: Technical Pricing, Seasonal Earning, FX Tables & Model Change ──

    @router.post("/api/pricing/technical", response_model=TechnicalPricingResponse)
    def technical_pricing(req: TechnicalPricingRequest) -> TechnicalPricingResponse:
        from app.services.fund_assumptions import price_technical_request

        try:
            return price_technical_request(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/periods/seasonal", response_model=SeasonalEarningResponse)
    def seasonal_earning(
        region_peril: str = Query(default="US-FL-WS", alias="regionPeril"),
        as_of_day: int = Query(default=270, alias="asOfDay", ge=1, le=365),
    ) -> SeasonalEarningResponse:
        try:
            return compute_seasonal_earning(sim_store.get_yelt(base_sim_id), region_peril, as_of_day)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/fx/tables", response_model=list[FxRateTable])
    def list_fx_tables() -> list[FxRateTable]:
        return list(DEFAULT_FX_TABLES.values())

    @router.post("/api/fx/convert")
    def fx_convert(payload: FxConvertPayload) -> dict:
        try:
            return convert_currency(payload.amount, payload.fromCurrency, payload.toCurrency, payload.profileId)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/model-change/compare")
    def model_change_compare(payload: ModelChangePayload) -> dict:
        c = contract_store.get_contract(payload.programmeId)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        try:
            old_yelt = sim_store.get_yelt(payload.oldSimSetId)
            new_yelt = sim_store.get_yelt(payload.newSimSetId)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return dispatch_model_change(
            contract_to_programme_deal(c),
            old_yelt,
            new_yelt,
            view=payload.view,
        )

    # ── Phases 8 & 9: Fund Ops (Investors, Reserves, Cash, Market Marks), Slip Intake & Alerts ──

    @router.get("/api/fund-ops/investors", response_model=list[InvestorSeries])
    def list_investors() -> list[InvestorSeries]:
        return ops_store.investors

    @router.get("/api/fund-ops/reserves", response_model=list[EventReserve])
    def list_reserves() -> list[EventReserve]:
        return ops_store.reserves

    @router.get("/api/fund-ops/cash", response_model=list[CashEntry])
    def list_cash() -> list[CashEntry]:
        return ops_store.cash_entries

    @router.get("/api/market-marks", response_model=list[MarketMark])
    def list_market_marks() -> list[MarketMark]:
        return ops_store.market_marks

    # ── Database-backed Desk Preferences (replaces browser localStorage/sessionStorage) ──

    @router.get("/api/preferences")
    def get_all_preferences() -> dict[str, Any]:
        return list_preferences()

    @router.get("/api/preferences/{pref_key}", response_model=PreferenceOut)
    def read_preference(pref_key: str) -> PreferenceOut:
        try:
            found = get_preference(pref_key)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if found is None:
            return PreferenceOut(pref_key=pref_key, value=None)
        return found

    @router.put("/api/preferences/{pref_key}", response_model=PreferenceOut)
    def write_preference(pref_key: str, body: PreferenceWrite) -> PreferenceOut:
        try:
            return save_preference(pref_key, body.value)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/preferences/{pref_key}")
    def remove_preference(pref_key: str) -> dict[str, Any]:
        try:
            return {"deleted": delete_preference(pref_key), "prefKey": pref_key}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @router.post("/api/intake/parse-slip", response_model=SlipIntakeDraft)
    def parse_slip(payload: SlipTextPayload) -> SlipIntakeDraft:
        if not payload.rawText.strip():
            raise HTTPException(status_code=422, detail="Slip text is empty")
        return ops_store.parse_slip_text(payload.rawText)

    @router.get("/api/alerts")
    def list_alerts() -> list[dict]:
        stale = lineage.check_staleness(contract_store.current_entity_hashes())
        stale_count = sum(1 for s in stale if s.is_stale)
        alerts = []
        if stale_count > 0:
            alerts.append({"severity": "WARN", "code": "STALE_MANIFESTS", "message": f"{stale_count} historic run manifests are STALE after upstream edits."})
        alerts.append({"severity": "INFO", "code": "ACCESS_HOOK_ACTIVE", "message": "Permission/approval hook active (Phase 9 enforcement ready)."})
        return alerts

    # ── Phase 6 / 9: Excel CSV & Printable PDF Tear-Sheet Exports (Screen = Export via same runners) ──

    def _portfolio_export_rollup(view: ViewOfRisk, total_capital: float, include_hedges: bool):
        """The same rollup the portfolio page shows: master table, each deal on its own book view."""
        from app.services.calc_cache import calculation

        all_deals = {c.programme_id: contract_to_programme_deal(c) for c in contract_store.list_contracts()}
        yelt = _master_yelt()
        try:
            with calculation("Portfolio export"):
                return dispatch_portfolio_rollup(
                    portfolio_id="fund-main-j27",
                    portfolio_name="RoaringLion Collateralized Cat Fund — J27",
                    programmes=_bound_all_deals(),
                    yelt=yelt,
                    view=view,
                    total_capital=total_capital,
                    lineage=lineage,
                    all_programmes=all_deals,
                    industry_yelt=sim_store.get_yelt(ind_sim_id),
                    portfolio_unl_resolver=_make_unl_resolver(),
                    include_hedges=include_hedges,
                    unl_snapshot_loader=_load_book_deals,
                    unl_yelt=yelt,
                    yelt_by_sim_id=_yelts_for(list(all_deals.values())) or None,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/exports/portfolio-csv")
    def export_portfolio_csv(
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
        total_capital: float = Query(default=160.0, alias="totalCapital", gt=0),
        include_hedges: bool = Query(default=True, alias="includeHedges"),
    ) -> PlainTextResponse:
        rollup = _portfolio_export_rollup(view, total_capital, include_hedges)
        csv_body = build_portfolio_csv(rollup)
        return PlainTextResponse(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="roaringlion-portfolio-{view.value.lower()}.csv"'},
        )

    @router.get("/api/exports/portfolio-tearsheet", response_class=HTMLResponse)
    def export_portfolio_tearsheet(
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
        total_capital: float = Query(default=160.0, alias="totalCapital", gt=0),
        include_hedges: bool = Query(default=True, alias="includeHedges"),
    ) -> HTMLResponse:
        rollup = _portfolio_export_rollup(view, total_capital, include_hedges)
        return HTMLResponse(content=build_portfolio_tearsheet_html(rollup))

    def _programme_tearsheet_bundle(
        programme_id: str,
        *,
        include_adjusted_yoy: bool = False,
    ) -> dict[str, Any]:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        prog = contract_to_programme_deal(c)
        links = resolve_pricing_links(prog.graph, c, contract_store.get_contract)
        dag_eval, _ = dispatch_programme_dag(
            prog,
            sim_store.programme_yelt(prog.sim_set_id, num_trials=sim_store.get_yelt(base_sim_id).num_trials),
            lineage,
            industry_yelt=sim_store.get_yelt(ind_sim_id),
            pricing_links=links,
            portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=c.programme_id),
            unl_snapshot_loader=_load_book_deals,
            unl_yelt=_master_yelt(),
            exclude_programme_id=c.programme_id,
            return_vectors=False,
        )
        prior_c = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        rate_change = None
        if prior_c is not None:
            cur_rc_views, prior_rc_views, eff_rc_v = _eval_yoy_rate_change_pair(c, prior_c, prog, dag_eval.views)
            rate_change = build_programme_rate_change(
                c,
                prior_c,
                contract_layers(c, all_contracts=contract_store.list_contracts()),
                contract_layers(prior_c, all_contracts=contract_store.list_contracts()),
                cur_rc_views,
                prior_rc_views,
                resolved_model_vendor=eff_rc_v,
            )
        adjusted = None if rate_change is None else rate_change.views.get("ADJUSTED")
        rate_line = programme_rate_change_line(
            has_prior=prior_c is not None,
            headline_label=None if rate_change is None else rate_change.headline_label,
            headline_pct=None if adjusted is None else adjusted.headline_pct,
            headline_unavailable=None if adjusted is None else adjusted.headline_unavailable,
            stored_rarc_pct=displayed_programme_rarc(
                c.graph,
                deal_status=c.status,
                written_line=contract_written_line(c),
                signed_line=contract_signed_line(c),
                programme_id=c.programme_id,
            ),
        )
        deal_analytics = None
        try:
            all_contracts = contract_store.list_contracts()
            all_deals = {row.programme_id: contract_to_programme_deal(row) for row in all_contracts}
            master_yelt = _master_yelt()
            book_yelts = _yelts_for(list(all_deals.values()))
            # The deal's own figures come from its table as it was loaded, like the pricing page.
            native_yelts = {}
            own_sid = (all_deals[programme_id].sim_set_id or "").strip()
            if own_sid and own_sid != master_yelt.sim_set_id:
                try:
                    native_yelts[own_sid] = sim_store.get_yelt(own_sid)
                except KeyError:
                    pass
            deal_analytics = dispatch_deal_analytics(
                subject=all_deals[programme_id],
                book=list(all_deals.values()),
                yelt=master_yelt,
                industry_yelt=sim_store.get_yelt(ind_sim_id),
                all_programmes=all_deals,
                portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=programme_id),
                unl_snapshot_loader=_load_book_deals,
                unl_yelt=master_yelt,
                exclude_programme_id=programme_id,
                yelt_by_sim_id=native_yelts or None,
                book_yelt_by_sim_id=book_yelts or None,
            )
            layer_types = {
                NodeType.OCC_XL,
                NodeType.AGG_XL,
                NodeType.QUOTA_SHARE,
                NodeType.AGG_QUOTA_SHARE,
                NodeType.SURPLUS_SHARE,
                NodeType.ILW_OPTION,
                NodeType.CASCADING_TOWER,
            }
            from app.services.contracts import layer_no_loss_data

            layer_ids = [node.node_id for node in c.graph.nodes if node.node_type in layer_types]
            deal_analytics.no_loss_data = bool(layer_ids) and all(
                layer_no_loss_data(
                    c.graph,
                    node_id,
                    sim_set_id=c.sim_set_id or "",
                    programme_id=c.programme_id,
                    contracts=all_contracts,
                )
                for node_id in layer_ids
            )
        except Exception:
            deal_analytics = None

        model_yoy_unadj = None
        model_yoy_adj = None
        try:
            from app.services.model_yoy_ep import ModelYoyEpRequest, build_model_yoy_ep

            model_yoy_unadj = build_model_yoy_ep(
                contract=c,
                prior_contract=prior_c,
                req=ModelYoyEpRequest(view="UNADJUSTED"),
                sim_store=sim_store,
                contract_store=contract_store,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                make_unl_resolver=lambda pid: _make_unl_resolver(exclude_programme_id=pid),
                unl_snapshot_loader=_load_book_deals,
            )
            if include_adjusted_yoy:
                model_yoy_adj = build_model_yoy_ep(
                    contract=c,
                    prior_contract=prior_c,
                    req=ModelYoyEpRequest(view="ADJUSTED"),
                    sim_store=sim_store,
                    contract_store=contract_store,
                    base_sim_id=base_sim_id,
                    ind_sim_id=ind_sim_id,
                    make_unl_resolver=lambda pid: _make_unl_resolver(exclude_programme_id=pid),
                    unl_snapshot_loader=_load_book_deals,
                )
        except Exception:
            pass

        experience_fits = load_layer_peril_fits(programme_id)
        return {
            "prog": prog,
            "dag_eval": dag_eval,
            "rate_line": rate_line,
            "deal_analytics": deal_analytics,
            "model_yoy_unadj": model_yoy_unadj,
            "model_yoy_adj": model_yoy_adj,
            "experience_fits": experience_fits,
        }

    @router.get("/api/exports/programme-tearsheet/{programme_id}", response_class=HTMLResponse)
    def export_programme_tearsheet(programme_id: str) -> HTMLResponse:
        bundle = _programme_tearsheet_bundle(programme_id, include_adjusted_yoy=False)
        return HTMLResponse(
            content=build_programme_tearsheet_html(
                bundle["prog"],
                bundle["dag_eval"],
                rate_line=bundle["rate_line"],
                deal_analytics=bundle["deal_analytics"],
                model_yoy_ep=bundle["model_yoy_unadj"],
                excel_url=f"/api/exports/programme-tearsheet/{programme_id}/excel",
            )
        )

    @router.get("/api/exports/programme-tearsheet/{programme_id}/excel")
    def export_programme_tearsheet_excel(programme_id: str) -> Response:
        import re as _re
        from app.services.tearsheet_excel import build_programme_tearsheet_excel

        bundle = _programme_tearsheet_bundle(programme_id, include_adjusted_yoy=True)
        prog = bundle["prog"]
        xlsx_bytes = build_programme_tearsheet_excel(
            prog,
            bundle["dag_eval"],
            rate_line=bundle["rate_line"],
            deal_analytics=bundle["deal_analytics"],
            experience_fits=bundle["experience_fits"],
            model_yoy_unadj=bundle["model_yoy_unadj"],
            model_yoy_adj=bundle["model_yoy_adj"],
        )
        safe_name = _re.sub(r"[^A-Za-z0-9_-]+", "_", f"{prog.cedent_name}_{prog.programme_name}_{prog.treaty_year}").strip("_")
        filename = f"RoaringLion_TearSheet_{safe_name or programme_id}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ── CMS Programme Profile, Underwriting Notes & 360° Linkage Dossier ──

    @router.get("/api/contracts/{programme_id}/notes", response_model=list[ContractNoteOut])
    def list_contract_notes(
        programme_id: str,
        scope: str = Query(default="programme"),
    ) -> list[ContractNoteOut]:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Contract not found")
        return contract_store.list_notes(programme_id, scope="cedent" if scope == "cedent" else "programme")

    @router.post("/api/contracts/{programme_id}/notes", response_model=ContractNoteOut)
    def create_contract_note(programme_id: str, payload: ContractNoteCreate) -> ContractNoteOut:
        if not payload.body.strip():
            raise HTTPException(status_code=422, detail="Note body cannot be empty")
        out = contract_store.add_note(programme_id, payload)
        if not out:
            raise HTTPException(status_code=404, detail="Contract not found")
        return out

    @router.get("/api/contracts/{programme_id}/dossier")
    def get_contract_dossier(programme_id: str) -> dict:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")

        prog = contract_to_programme_deal(c)
        yelt = sim_store.programme_yelt(prog.sim_set_id, num_trials=sim_store.get_yelt(base_sim_id).num_trials)
        pricing_links = resolve_pricing_links(prog.graph, c, contract_store.get_contract)
        dag_eval, current_vectors = dispatch_programme_dag(
            prog,
            yelt,
            LineageRegistry(persist=False),
            industry_yelt=sim_store.get_yelt(ind_sim_id),
            pricing_links=pricing_links,
            portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=c.programme_id),
            unl_snapshot_loader=_load_book_deals,
            unl_yelt=_master_yelt(),
            exclude_programme_id=c.programme_id,
            return_vectors=False,
        )
        del current_vectors
        del yelt
        adj_nodes = dag_eval.views.get("ADJUSTED", [])
        all_contracts = contract_store.list_contracts()
        current_layers = contract_layers(c, all_contracts=all_contracts)
        enriched_layers = enrich_layers_with_loss_ratio(
            [layer.model_copy() for layer in current_layers],
            adj_nodes,
            c.programme_id,
        )
        from app.services.layer_bind import layer_counts_in_bound_totals

        # Deal modelled EL follows the same layers as Our Limit and Our Premium.
        counted_layers = [
            layer
            for layer in enriched_layers
            if layer_counts_in_bound_totals(c.status, {"status": layer.status})
        ]
        programme_loss_ratio = compute_programme_loss_ratio(
            counted_layers,
            adj_nodes,
            c.programme_id,
        )
        linked_layers = [l for l in counted_layers if l.linked_pricing_node_id]
        active_layers = linked_layers if linked_layers else counted_layers
        no_loss_data = bool(active_layers) and all(l.no_loss_data for l in active_layers)
        loss_data_incomplete = any(l.no_loss_data for l in active_layers) and not no_loss_data
        if active_layers and all(l.expected_loss is None for l in active_layers):
            prog_expected_loss = None
        else:
            prog_expected_loss = round(sum(l.expected_loss or 0.0 for l in active_layers), 6)
        if active_layers and all(l.expected_profit is None for l in active_layers):
            prog_expected_profit = None
        else:
            prog_expected_profit = round(sum(l.expected_profit or 0.0 for l in active_layers), 6)
        prog_technical_price = round(sum(l.technical_price or 0.0 for l in active_layers), 4)
        prog_our_premium = sum(l.our_premium for l in active_layers)
        prog_price_unset = any(l.technical_price is not None and l.technical_assumptions_unset for l in active_layers)
        prog_adequacy_pct = (
            round((prog_our_premium / prog_technical_price) * 100.0, 2)
            if prog_technical_price > 1e-6 and prog_our_premium > 0
            else None
        )
        prog_margin_pct = (
            round((prog_expected_profit / prog_our_premium) * 100.0, 2)
            if prog_expected_profit is not None and prog_our_premium > 1e-6
            else None
        )

        # Related programmes for same cedent
        related = [
            {
                "programmeId": other.programme_id,
                "uniqueCode": other.profile.unique_code,
                "programmeName": other.programme_name,
                "treatyYear": other.treaty_year,
                "renewalPeriod": other.renewal_period,
                "inceptionDate": other.inception_date,
                "expiryDate": other.expiry_date,
                "status": other.status.value,
                "limit": other.limit,
                "rol": other.rol,
            }
            for other in all_contracts
            if other.cedent_name == c.cedent_name and other.programme_id != c.programme_id
        ]

        prior_c = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        prior_views = None
        prior_layers: list = []
        cur_rc_views = dag_eval.views
        eff_rc_vendor = getattr(prog, "active_model_view", None)
        if prior_c is not None:
            cur_rc_views, prior_views, eff_rc_vendor = _eval_yoy_rate_change_pair(c, prior_c, prog, dag_eval.views)
            prior_layers = contract_layers(prior_c, all_contracts=all_contracts)
        rate_change = build_programme_rate_change(
            c,
            prior_c,
            current_layers,
            prior_layers,
            cur_rc_views,
            prior_views,
            resolved_model_vendor=eff_rc_vendor,
        )

        # Linked ExposureEclipse programme (embedded unified exposure catalog)
        from app.exposure.catalog import build_client_exposure_detail
        from app.services.fund_assumptions import UNSET_TECHNICAL_NOTE

        edm_ov, linked_job_id = cat_orch.linked_edms.get(c.programme_id, (None, None))
        ee_match = build_client_exposure_detail(
            c,
            prior_contract=prior_c,
            linked_edm_override=edm_ov,
            linked_job_id=linked_job_id,
        ).model_dump(by_alias=True)

        # Linked SimSet + Cat Model API jobs
        sim_detail = next((s.model_dump(by_alias=True) for s in sim_store.list_sim_sets() if s.sim_set_id == c.sim_set_id), None)
        model_jobs = [j.model_dump(by_alias=True) for j in cat_orch.list_jobs() if j.programme_id == programme_id]

        # Linked Claims + Recent Manifests
        claims = claims_svc.list_claims(programme_id=programme_id)
        stale_map = {s.manifest_id: s.is_stale for s in lineage.check_staleness(contract_store.current_entity_hashes())}
        manifests = [
            {
                "manifestId": m.manifest_id,
                "runType": m.run_type,
                "createdAt": m.created_at.isoformat(),
                "outputHash": m.output_hash,
                "isStale": stale_map.get(m.manifest_id, False),
            }
            for m in lineage.list_manifests(limit=40)
            if m.parameters.get("programme_id") == programme_id
            or any(b.entity_id == programme_id for b in m.breadcrumb)
        ][:10]

        return {
            "contract": c.model_dump(by_alias=True),
            "relatedProgrammes": related,
            "renewalChain": [r.model_dump(by_alias=True) for r in contract_store.get_renewal_chain(programme_id)],
            "notes": [n.model_dump(by_alias=True) for n in contract_store.list_notes(programme_id, scope="cedent")],
            "displayedRarcPct": displayed_programme_rarc(
                c.graph,
                deal_status=c.status,
                written_line=contract_written_line(c),
                signed_line=contract_signed_line(c),
                programme_id=c.programme_id,
            ),
            "pricingLink": {
                "graphId": dag_eval.graph_id,
                "graphVersion": dag_eval.graph_version,
                "computeMs": dag_eval.compute_ms,
                "programmeLossRatio": programme_loss_ratio,
                "programmeExpectedLoss": prog_expected_loss,
                "noLossData": no_loss_data,
                "lossDataIncomplete": loss_data_incomplete,
                "programmeExpectedProfit": prog_expected_profit,
                "programmeTechnicalPrice": prog_technical_price,
                "programmeAdequacyPct": prog_adequacy_pct,
                "programmeTechnicalAssumptionsUnset": prog_price_unset,
                "programmeTechnicalPriceNote": UNSET_TECHNICAL_NOTE if prog_price_unset else None,
                "programmeMarginPct": prog_margin_pct,
                "unadjustedNodes": [m.model_dump(by_alias=True) for m in dag_eval.views.get("UNADJUSTED", [])],
                "adjustedNodes": [m.model_dump(by_alias=True) for m in adj_nodes],
            },
            "exposureLink": ee_match,
            "modelingLink": {
                "simSet": sim_detail,
                "upliftSet": c.uplift_set.model_dump(by_alias=True),
                "modelRuns": model_jobs,
            },
            "claimsCount": len(claims),
            "recentManifests": manifests,
            "rateChange": None if rate_change is None else rate_change.model_dump(by_alias=True),
        }

    @router.get("/api/contracts/{programme_id}/chain", response_model=list[RenewalChainRow])
    def get_contract_renewal_chain(programme_id: str) -> list[RenewalChainRow]:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Contract not found")
        return contract_store.get_renewal_chain(programme_id)

    @router.post("/api/contracts/{programme_id}/link-prior", response_model=ContractFull)
    def link_prior_contract(programme_id: str, payload: LinkPriorRequest) -> ContractFull:
        try:
            out = contract_store.link_prior_programme(
                programme_id,
                payload.prior_contract_id,
                lineage,
                expected_version=payload.expected_version,
                require_version=True,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            from app.services.contract_version import StaleContractVersion

            if isinstance(exc, StaleContractVersion):
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if isinstance(exc, ValueError):
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise
        if not out:
            raise HTTPException(status_code=404, detail="Contract not found")
        if on_contracts_changed is not None:
            on_contracts_changed()
        return out

    @router.post("/api/contracts/{programme_id}/renew", response_model=ContractFull)
    def renew_contract_next_year(
        programme_id: str,
        payload: RenewProgrammeRequest,
        background: BackgroundTasks,
    ) -> ContractFull:
        try:
            out = contract_store.renew_programme(programme_id, payload, lineage)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not out:
            raise HTTPException(status_code=404, detail="Contract not found")
        if on_contracts_changed is not None:
            on_contracts_changed()
        try:
            for generation_id in schedule_renewal_generations(out.programme_id, contract_store):
                background.add_task(run_renewal_generation, generation_id)
        except Exception as exc:
            log_draft_error(out.programme_id, "renewal", exc)
        return out

    # ── Structured AI Underwriting Memo ──
    @router.get("/api/programmes/{programme_id}/uw-memo", response_model=UwMemoResponse)
    def get_uw_memo(programme_id: str) -> UwMemoResponse:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Contract not found")
        return load_uw_memo(programme_id)

    @router.put("/api/programmes/{programme_id}/uw-memo", response_model=UwMemoResponse)
    def put_uw_memo(programme_id: str, payload: UwMemoSaveRequest) -> UwMemoResponse:
        if not contract_store.get_contract(programme_id):
            raise HTTPException(status_code=404, detail="Contract not found")
        from app.services.actor_identity import verified_actor_name

        # A signed-in name is the author. A typed one is used only when nobody is signed in.
        res = save_uw_memo(
            programme_id,
            payload.sections,
            provider="MANUAL",
            updated_by=(verified_actor_name() or payload.updated_by)[:120],
        )
        contract_store.advance_workflow_stage(programme_id, "NOTES_DONE")
        return res

    @router.post("/api/programmes/{programme_id}/uw-memo/draft-ai", response_model=UwMemoResponse)
    def post_draft_ai_uw_memo(programme_id: str) -> UwMemoResponse:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        all_contracts = contract_store.list_contracts()
        layers = contract_layers(c, all_contracts=all_contracts)
        prior_c = contract_store.get_contract(c.prior_contract_id) if c.prior_contract_id else None
        burn_events = [e.model_dump(by_alias=True) for e in load_as_if_burn_events(programme_id)]

        # Gather pricing & EP summary from DAG evaluation (enriching layer EL & Loss Ratios)
        ep_summary: dict[str, float] = {}
        dag_views = None
        try:
            from app.services.contracts import enrich_layers_with_loss_ratio

            prog = contract_to_programme_deal(c)
            yelt = sim_store.programme_yelt(prog.sim_set_id, num_trials=sim_store.get_yelt(base_sim_id).num_trials)
            links = resolve_pricing_links(prog.graph, c, contract_store.get_contract)
            dag_eval, _ = dispatch_programme_dag(
                prog,
                yelt,
                LineageRegistry(persist=False),
                industry_yelt=sim_store.get_yelt(ind_sim_id),
                pricing_links=links,
                portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=c.programme_id),
                need_events=False,
                unl_snapshot_loader=_load_book_deals,
                unl_yelt=_master_yelt(),
                exclude_programme_id=c.programme_id,
                return_vectors=False,
            )
            dag_views = dag_eval.views
            adj_nodes = dag_eval.views.get(ViewOfRisk.ADJUSTED) or []
            layers = enrich_layers_with_loss_ratio(layers, adj_nodes, c.programme_id)
            layer_node_ids = {l.node_id for l in layers}
            for n in adj_nodes:
                if n.node_id not in layer_node_ids:
                    continue
                for ep in (n.ep_points or []):
                    if ep.return_period in (10, 50, 100, 250):
                        key = str(int(ep.return_period))
                        ep_summary[key] = round(ep_summary.get(key, 0.0) + float(ep.tvar or ep.var or 0.0), 3)
        except Exception:
            pass

        rate_change = None
        if prior_c is not None and dag_views is not None:
            try:
                cur_rc_views, prior_rc_views, eff_rc_v = _eval_yoy_rate_change_pair(c, prior_c, prog, dag_views)
                rate_change = build_programme_rate_change(
                    c,
                    prior_c,
                    layers,
                    contract_layers(prior_c, all_contracts=all_contracts),
                    cur_rc_views,
                    prior_rc_views,
                    resolved_model_vendor=eff_rc_v,
                )
            except Exception:
                rate_change = None
        adjusted_rate = None if rate_change is None else rate_change.views.get("ADJUSTED")
        stored_rarc = displayed_programme_rarc(
            c.graph,
            deal_status=c.status,
            written_line=contract_written_line(c),
            signed_line=contract_signed_line(c),
            programme_id=c.programme_id,
        )

        ctx = {
            "programmeId": c.programme_id,
            "cedentName": c.cedent_name,
            "programmeName": c.programme_name,
            "underwritingYear": c.treaty_year,
            "status": c.status.value,
            "limitM": c.limit,
            "depositPremiumM": c.deposit_premium,
            "rolPct": round((c.rol or 0.0) * 100.0, 2),
            "headlinePct": None if adjusted_rate is None else adjusted_rate.headline_pct,
            "headlineLabel": None if rate_change is None else rate_change.headline_label,
            "headlineUnavailable": None if adjusted_rate is None else adjusted_rate.headline_unavailable,
            "storedRarcPct": stored_rarc,
            "rarcPct": stored_rarc,
            "noLossData": bool(layers) and all(l.no_loss_data for l in layers),
            "writtenLinePct": round((c.written_line or 0.0) * 100.0, 2),
            "estimatedSignedLinePct": round(c.estimated_signed_line * 100.0, 2) if c.estimated_signed_line is not None else None,
            "signedLinePct": round((c.signed_line or 0.0) * 100.0, 2),
            "regionPerils": getattr(c, "region_perils", []),
            "layers": [l.model_dump(by_alias=True) for l in layers],
            "prior": (
                {
                    "programmeId": prior_c.programme_id,
                    "programmeName": prior_c.programme_name,
                    "underwritingYear": prior_c.treaty_year,
                    "limitM": prior_c.limit,
                    "depositPremiumM": prior_c.deposit_premium,
                }
                if prior_c
                else None
            ),
            "burnEvents": burn_events,
            "epSummary": ep_summary,
        }
        return draft_ai_uw_memo(programme_id, ctx)

    # ── Experience Rating: Pareto / GPD Curve Fitting & Optional Per-Layer EL Blending ──
    @router.post("/api/burn-cost/fit-pareto", response_model=ParetoFitResponse)
    def post_fit_pareto_burn(req: ParetoFitRequest) -> ParetoFitResponse:
        return fit_pareto_burn_model(req)

    @router.get("/api/programmes/{programme_id}/el-blends", response_model=list[LayerElBlendItem])
    def get_layer_el_blends(programme_id: str) -> list[LayerElBlendItem]:
        return load_layer_el_blends(programme_id)

    @router.put("/api/programmes/{programme_id}/el-blends", response_model=list[LayerElBlendItem])
    def put_layer_el_blends(programme_id: str, payload: LayerElBlendSaveRequest) -> list[LayerElBlendItem]:
        return save_layer_el_blends(programme_id, payload.blends)

    @router.get("/api/programmes/{programme_id}/peril-el-fits", response_model=list[LayerPerilElFitItem])
    def get_layer_peril_fits(programme_id: str) -> list[LayerPerilElFitItem]:
        return load_layer_peril_fits(programme_id)

    @router.put("/api/programmes/{programme_id}/peril-el-fits", response_model=list[LayerPerilElFitItem])
    def put_layer_peril_fits(programme_id: str, payload: LayerPerilElFitSaveRequest) -> list[LayerPerilElFitItem]:
        saved = save_layer_peril_fits(programme_id, payload.fits, losses_only=payload.losses_only)
        c_saved = contract_store.get_contract(programme_id)
        if c_saved is not None:
            from app.engine.experience_blend import refresh_saved_peril_el_snapshots

            refresh_saved_peril_el_snapshots(
                c_saved,
                sim_store,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=c_saved.programme_id),
            )
            return load_layer_peril_fits(programme_id)
        return saved

    def _compute_layer_peril_cat_el(
        programme_id: str,
        sim_set_id: str | None,
        vendor: str | None,
        draft_graph_raw: dict[str, Any] | None = None,
    ) -> list[LayerPerilCatElRow]:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        if isinstance(draft_graph_raw, dict):
            from app.models.domain import GraphSpec as _GraphSpec

            try:
                draft = _GraphSpec.model_validate(draft_graph_raw)
                validate_layer_brokerage(draft, previous=c.graph)
                c = c.model_copy(update={"graph": draft})
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Invalid draft graph: {exc}") from exc
        req_sid = sim_set_id.strip() if (sim_set_id and sim_set_id.strip()) else None
        req_vendor = vendor.strip().upper() if (vendor and vendor.strip()) else None
        prog = contract_to_programme_deal(
            c,
            requested_vendor=req_vendor,
            requested_sim_set_id=req_sid,
            sim_store=sim_store,
        )
        base_trials = sim_store.get_yelt(base_sim_id).num_trials
        if (prog.sim_set_id or "").strip():
            yelt = sim_store.programme_yelt(prog.sim_set_id, num_trials=base_trials)
        else:
            from app.engine.sim_generator import blank_yelt

            yelt = blank_yelt(num_trials=base_trials)
        links = resolve_pricing_links(prog.graph, c, contract_store.get_contract)
        dag_eval, vectors = dispatch_programme_dag(
            prog,
            yelt,
            LineageRegistry(persist=False),
            industry_yelt=sim_store.get_yelt(ind_sim_id),
            pricing_links=links,
            portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=c.programme_id),
            need_events=True,
            unl_snapshot_loader=_load_book_deals,
            unl_yelt=_master_yelt(),
            exclude_programme_id=c.programme_id,
            return_vectors=True,
        )
        events = (vectors or {}).get("events", {})
        ev_adj = events.get(ViewOfRisk.ADJUSTED.value, {})
        ev_unadj = events.get(ViewOfRisk.UNADJUSTED.value, {})
        yelt = event_table(ev_adj, yelt)
        num_trials = max(1, int(yelt.num_trials))
        rp_ids = yelt.rp_ids
        from app.engine.sim_generator import rp_keys_for
        from app.services.vendor_yelts import collect_ticked_runs, peril_of_rp_key

        yelt_keys = rp_keys_for(yelt)
        modelled_perils_set: set[str] = set()
        modelled_rps_set: set[str] = set()
        if len(rp_ids) > 0:
            for rp_idx in np.unique(rp_ids):
                if 0 <= int(rp_idx) < len(yelt_keys):
                    rk = str(yelt_keys[int(rp_idx)]).strip().upper()
                    if rk:
                        modelled_rps_set.add(rk)
                    pc = peril_of_rp_key(rk)
                    if pc:
                        modelled_perils_set.add(pc)
        sel_runs = collect_ticked_runs(c)
        eff_v_check = (req_vendor or str(prog.active_model_view or "")).strip().upper()
        if sel_runs.has_explicit and eff_v_check in sel_runs.runs_by_vendor:
            for r_spec in sel_runs.runs_by_vendor[eff_v_check]:
                if r_spec.perils:
                    modelled_perils_set |= {p for p in r_spec.perils if p}
        sorted_modelled_perils = sorted(modelled_perils_set)
        sorted_modelled_rps = sorted(modelled_rps_set)

        all_contracts = contract_store.list_contracts()
        layers = contract_layers(c, all_contracts=all_contracts)
        by_node_id = {lyr.node_id: lyr for lyr in layers}
        layer_node_types = {
            NodeType.OCC_XL,
            NodeType.AGG_XL,
            NodeType.QUOTA_SHARE,
            NodeType.AGG_QUOTA_SHARE,
            NodeType.SURPLUS_SHARE,
            NodeType.ILW_OPTION,
            NodeType.CASCADING_TOWER,
        }
        seen_ids: set[str] = set()
        out: list[LayerPerilCatElRow] = []
        graph_nodes_by_id = {n.node_id: n for n in prog.graph.nodes}

        def _append_layer(node_id: str, share: float, fallback_el: float | None = None) -> None:
            if node_id in seen_ids:
                return
            seen_ids.add(node_id)
            gnode = graph_nodes_by_id.get(node_id)
            from app.engine.experience_blend import cascading_tower_events_100, region_peril_el_from_events

            adj_100_ev = cascading_tower_events_100(gnode, prog, yelt, ev_adj) if gnode is not None else None
            unadj_100_ev = cascading_tower_events_100(gnode, prog, yelt, ev_unadj) if gnode is not None else None
            if adj_100_ev is not None or unadj_100_ev is not None:
                adj_ev_use = adj_100_ev if adj_100_ev is not None else ev_adj.get(node_id)
                unadj_ev_use = unadj_100_ev if unadj_100_ev is not None else ev_unadj.get(node_id)
                total_100, by_peril = peril_el_from_events(
                    adj_ev_use,
                    rp_ids,
                    num_trials,
                    1.0,
                    rp_keys=yelt_keys,
                )
                unadj_total, unadj_by = peril_el_from_events(
                    unadj_ev_use,
                    rp_ids,
                    num_trials,
                    1.0,
                    rp_keys=yelt_keys,
                )
                by_rp = region_peril_el_from_events(adj_ev_use, rp_ids, num_trials, 1.0, rp_keys=yelt_keys)
                unadj_by_rp = region_peril_el_from_events(unadj_ev_use, rp_ids, num_trials, 1.0, rp_keys=yelt_keys)
            else:
                eff_share = float(share) if (share and share > 1e-6) else 1.0
                total_100, by_peril = peril_el_from_events(
                    ev_adj.get(node_id), rp_ids, num_trials, eff_share, rp_keys=yelt_keys
                )
                unadj_total, unadj_by = peril_el_from_events(
                    ev_unadj.get(node_id), rp_ids, num_trials, eff_share, rp_keys=yelt_keys
                )
                by_rp = region_peril_el_from_events(
                    ev_adj.get(node_id), rp_ids, num_trials, eff_share, rp_keys=yelt_keys
                )
                unadj_by_rp = region_peril_el_from_events(
                    ev_unadj.get(node_id), rp_ids, num_trials, eff_share, rp_keys=yelt_keys
                )
            eff_share_fb = float(share) if (share and share > 1e-6) else 1.0
            if total_100 <= 0 and fallback_el is not None and ev_adj.get(node_id) is None:
                total_100 = round(float(fallback_el) / eff_share_fb, 4)
            out.append(
                LayerPerilCatElRow(
                    layer_id=node_id,
                    total_cat_el_100_m=total_100,
                    by_peril=by_peril,
                    unadjusted_total_100_m=unadj_total,
                    unadjusted_by_peril=unadj_by,
                    modelled_perils=sorted_modelled_perils,
                    by_region_peril=by_rp,
                    unadjusted_by_region_peril=unadj_by_rp,
                    modelled_region_perils=sorted_modelled_rps,
                )
            )

        from app.engine.slice_runner import _priced_placed_share

        def _priced_node_share(node_id: str, fallback_share: float) -> float:
            gnode = graph_nodes_by_id.get(node_id)
            if gnode is not None:
                try:
                    ps = float(_priced_placed_share(gnode, programme=prog))
                    if ps > 1e-6:
                        return ps
                except Exception:
                    pass
                raw_share = gnode.params.get("placedShare")
                try:
                    ns = float(raw_share) if raw_share not in (None, "") else 0.0
                except (TypeError, ValueError):
                    ns = 0.0
                if ns > 1.0 + 1e-6:
                    ns = ns / 100.0
                if ns > 1e-6:
                    return ns
            return float(fallback_share) if (fallback_share and fallback_share > 1e-6) else 1.0

        for lyr in layers:
            eff_s = _priced_node_share(lyr.node_id, float(lyr.signed_line or 1.0))
            _append_layer(lyr.node_id, eff_s, lyr.expected_loss)
        for node in prog.graph.nodes:
            if node.node_type not in layer_node_types or node.node_id in seen_ids:
                continue
            linked = by_node_id.get(node.node_id)
            eff_s = _priced_node_share(node.node_id, float(linked.signed_line or 1.0) if linked else 1.0)
            _append_layer(node.node_id, eff_s, linked.expected_loss if linked else None)
        return out

    @router.get("/api/programmes/{programme_id}/layer-peril-el", response_model=list[LayerPerilCatElRow])
    @single_flight
    def get_layer_peril_cat_el(
        programme_id: str,
        sim_set_id: str | None = Query(default=None, alias="simSetId"),
        vendor: str | None = Query(default=None, alias="vendor"),
    ) -> list[LayerPerilCatElRow]:
        """Exact 100%-basis Adjusted & Unadjusted Cat Model EL broken down by peril per graph layer."""
        return _compute_layer_peril_cat_el(programme_id, sim_set_id, vendor)

    @router.post("/api/programmes/{programme_id}/layer-peril-el", response_model=list[LayerPerilCatElRow])
    def post_layer_peril_cat_el(
        programme_id: str,
        sim_set_id: str | None = Query(default=None, alias="simSetId"),
        vendor: str | None = Query(default=None, alias="vendor"),
        payload: dict[str, Any] | None = Body(default=None),
    ) -> list[LayerPerilCatElRow]:
        """Draft-graph-aware 100%-basis Adjusted & Unadjusted Cat Model EL broken down by peril per graph layer."""
        draft_g = payload.get("graph") if isinstance(payload, dict) and isinstance(payload.get("graph"), dict) else None
        return _compute_layer_peril_cat_el(programme_id, sim_set_id, vendor, draft_graph_raw=draft_g)

    @router.post("/api/programmes/{programme_id}/model-yoy-ep")
    def post_model_yoy_ep(
        programme_id: str,
        payload: dict[str, Any] | None = Body(default=None),
    ) -> dict[str, Any]:
        """Year-over-Year raw model EP curves (Total, By Peril, By Region-Peril) for any DAG node."""
        from app.services.model_yoy_ep import ModelYoyEpRequest, build_model_yoy_ep

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        try:
            req = ModelYoyEpRequest.model_validate(payload or {})
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Invalid model YoY EP request: {exc}") from exc
        prior_c = (
            contract_store.get_contract(c.prior_contract_id)
            if getattr(c, "prior_contract_id", None)
            else None
        )
        resp = build_model_yoy_ep(
            contract=c,
            prior_contract=prior_c,
            req=req,
            sim_store=sim_store,
            contract_store=contract_store,
            base_sim_id=base_sim_id,
            ind_sim_id=ind_sim_id,
            make_unl_resolver=lambda pid: _make_unl_resolver(exclude_programme_id=pid),
            unl_snapshot_loader=_load_book_deals,
        )
        return resp.model_dump(by_alias=True, mode="json")

    # ── Two-Way Seeded YELT Curve Reshaper & Experience Uplift Calibration ──
    @router.post("/api/sim-sets/reshape", response_model=YeltReshapeResponse)
    def post_reshape_sim_set(req: YeltReshapeRequest) -> YeltReshapeResponse:
        sim_detail = next((s for s in sim_store.list_sim_sets() if s.sim_set_id == req.sim_set_id), None)
        if sim_detail is None:
            raise HTTPException(status_code=404, detail=f"Simulation Set {req.sim_set_id} not found")
        yelt = sim_store.get_yelt(req.sim_set_id)
        try:
            new_table, resp = reshape_yelt_curve(yelt, req, is_industry=bool(sim_detail.is_industry_catalog))
        except ReshapeScopeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if req.save_as_name and req.save_as_name.strip():
            saved = sim_store.register_derived(
                new_table,
                lineage,
                breadcrumb=[
                    BreadcrumbStep(
                        entity_type="SIM_SET",
                        entity_id=sim_detail.sim_set_id,
                        label=sim_detail.name,
                        content_hash=sim_detail.content_hash,
                    )
                ],
                parameters=req.model_dump(),
                is_industry=bool(sim_detail.is_industry_catalog),
            )
            resp.saved_sim_set_id = saved.sim_set_id
            resp.saved_name = saved.name
        return resp

    @router.post("/api/programmes/{programme_id}/calibrate-uplift", response_model=CalibrateUpliftResponse)
    @single_flight
    def post_calibrate_programme_uplift(programme_id: str, req: CalibrateUpliftRequest) -> CalibrateUpliftResponse:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        prog = contract_to_programme_deal(c)
        if not (prog.sim_set_id or "").strip():
            raise HTTPException(status_code=422, detail="No YELT is stored for this programme.")
        source_pairs = contract_store.uplift_source_pairs(programme_id)
        scope = resolve_calibration_keys(prog.graph, req.peril, req.region_peril_keys, source_pairs)
        if not scope:
            available = ", ".join(sorted(source_pairs)) or "none"
            if req.apply_to_uplift_set:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"No in-scope {req.peril.upper()} region-perils on this structure. "
                        f"Available on the loss source: {available}."
                    ),
                )
            return CalibrateUpliftResponse(
                programme_id=programme_id,
                peril=req.peril.upper(),
                matched_region_perils=[],
                blend_weight_pct=req.blend_weight_pct,
                calibration_mode=req.calibration_mode,
                note="No in-scope region-perils for this peril on the structure.",
            )
        yelt = sim_store.programme_yelt(prog.sim_set_id, num_trials=sim_store.get_yelt(base_sim_id).num_trials)
        from app.engine.slice_runner import _deal_currency, _resolve_eval_vendor, _table_currency, _table_currency_stated

        # The vendor the new rules are saved for, and the vendor the deal is priced under.
        # For a bridged multi-vendor composite YELT (`peril_vendor_map`), calibrate against and
        # save for the peril's actual source vendor (e.g. AIR for bridged CS) so the saved rule
        # is never dead (`C-08`).
        eff_cal_v = (req.model_vendor or "").strip().upper() or None
        if eff_cal_v == "ALL":
            eff_cal_v = None
        pvm = getattr(yelt, "peril_vendor_map", None)
        peril_u = (req.peril or "").strip().upper()
        if peril_u == "SCS":
            peril_u = "CS"
        elif peril_u == "FR":
            peril_u = "WF"
        bridged_v = None
        if isinstance(pvm, dict) and peril_u and peril_u != "ALL":
            bridged_v = str(pvm.get(peril_u) or "").strip().upper() or None
        priced_v = eff_cal_v or bridged_v or _resolve_eval_vendor(prog, yelt)
        if eff_cal_v is None:
            if bridged_v is not None and len(set(pvm.values())) > 1:
                eff_cal_v = bridged_v
            else:
                scope_set = set(scope)
                if any(
                    r.region_peril_key in scope_set and (r.model_vendor or "").strip().upper() == priced_v
                    for r in c.uplift_set.rules
                ):
                    # A rule saved for this vendor would hide a shared one, so the new rule is saved for it too.
                    eff_cal_v = priced_v
        deal_ccy = _deal_currency(prog, yelt)
        table_ccy_stated = _table_currency_stated(yelt)
        table_ccy = _table_currency(yelt) if table_ccy_stated else "XXX"
        fit = calibrate_uplift_curve(
            yelt,
            req.peril,
            req.target_rp_curve,
            req.blend_weight_pct,
            current_rules=list(c.uplift_set.rules),
            reset_to_unadjusted=req.reset_to_unadjusted,
            region_peril_keys=scope,
            calibration_mode=req.calibration_mode,
            layers=req.layers,
            # Only a Pareto rule stores a frequency factor, so only a Pareto fit may use one.
            annual_frequency_lambda=req.annual_frequency_lambda if req.calibration_source == "PARETO" else None,
            threshold_m=req.threshold_m,
            model_vendor=priced_v,
            rule_vendor=eff_cal_v,
            # Targets and layer terms are in the deal's currency; the rule is in the table's.
            fx_rate=table_to_deal_rate(prog, yelt),
        )
        applied = False
        if req.apply_to_uplift_set:
            new_rules = uplift_rules_for_calibration(
                list(c.uplift_set.rules),
                scope,
                fit.curve_points,
                reset=req.reset_to_unadjusted,
                calibration_source=req.calibration_source,
                calibration_mode=fit.calibration_mode,
                frequency_factor=fit.frequency_factor,
                model_vendor=eff_cal_v,
            )
            try:
                updated = contract_store.update_uplifts(programme_id, new_rules)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if updated is None:
                raise HTTPException(status_code=404, detail="Contract not found")
            from app.engine.experience_blend import refresh_saved_peril_el_snapshots

            refresh_saved_peril_el_snapshots(
                updated,
                sim_store,
                base_sim_id=base_sim_id,
                ind_sim_id=ind_sim_id,
                portfolio_unl_resolver=_make_unl_resolver(exclude_programme_id=updated.programme_id),
            )
            if on_contracts_changed is not None:
                on_contracts_changed()
            applied = True
        if req.reset_to_unadjusted:
            note = "Reset the in-scope uplift to unadjusted (1.0×)."
        elif fit.calibration_mode == "LAYER_EL" and fit.frequency_factor is not None:
            note = (
                "Layer expected loss matched on the platform for "
                + ", ".join(scope)
                + f". Frequency scaled to {fit.frequency_factor:.2f}× because a layer attaches below the fit threshold."
            )
        elif fit.calibration_mode == "LAYER_EL":
            note = "Layer expected loss matched on the platform for " + ", ".join(scope) + "."
        else:
            note = "OEP severity curve scoped to " + ", ".join(scope) + "."
        missed = [
            row
            for row in fit.layer_preview
            if abs(row.proposed_el - row.target_el) > max(0.02 * row.target_el, 1e-6)
        ]
        if missed:
            note = note.replace("Layer expected loss matched on the platform", "Layer expected loss fitted", 1)
            note += " Target not met within 2% for " + "; ".join(
                f"{row.limit:g} xs {row.attachment:g} (target {row.target_el:.4g}, fitted {row.proposed_el:.4g})"
                for row in missed
            ) + ". An uplift curve can only multiply a loss by 0.2 to 5."
        if fit.calibration_mode == "OEP" and not req.reset_to_unadjusted:
            # The fit aims for the target after the blend weight, so that is what it is held to.
            weight = req.blend_weight_pct / 100.0
            asked = {p.return_period for p in req.target_rp_curve}
            missed_oep = []
            for row in fit.ep_preview:
                if row.target_oep is None or row.return_period not in asked:
                    continue
                goal = (1.0 - weight) * row.unadjusted_oep + weight * row.target_oep
                if abs(row.proposed_adjusted_oep - goal) > max(0.02 * goal, 1e-3):
                    missed_oep.append(f"1-in-{row.return_period} (target {goal:.4g}, fitted {row.proposed_adjusted_oep:.4g})")
            if missed_oep:
                note += " Target not met within 2% for " + "; ".join(missed_oep)
                note += ". An uplift curve can only multiply a loss by 0.2 to 5, and it is read at the size of the whole event."
        if table_ccy_stated and table_ccy != deal_ccy:
            note += f" Curve thresholds are in {table_ccy}, the loss table's currency. Other amounts are in {deal_ccy}."
        return CalibrateUpliftResponse(
            programme_id=programme_id,
            peril=req.peril.upper(),
            matched_region_perils=scope,
            blend_weight_pct=req.blend_weight_pct,
            curve_points=fit.curve_points,
            ep_preview=fit.ep_preview,
            unadjusted_aal=fit.unadjusted_aal,
            current_adjusted_aal=fit.current_adjusted_aal,
            proposed_adjusted_aal=fit.proposed_adjusted_aal,
            applied=applied,
            note=note,
            frequency_factor=fit.frequency_factor,
            calibration_mode=fit.calibration_mode,
            layer_preview=fit.layer_preview,
            currency=deal_ccy,
            curve_currency=table_ccy,
        )

    @router.post("/api/programmes/{programme_id}/reshape-yelt", response_model=YeltReshapeResponse)
    def post_reshape_programme_yelt(programme_id: str, req: ProgrammeYeltReshapeRequest) -> YeltReshapeResponse:
        """Deal-scoped non-destructive YELT reshape (severity, Poisson / NegBin / Year-Block frequency, OEP & AEP targets).

        When applyToProgramme=True, registers a derived Simulation Set and attaches it ONLY to this
        programme's sim_set_id so every other deal in the portfolio remains untouched and rolls up cleanly.
        """
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        prog = contract_to_programme_deal(c)
        src_sim_id = (prog.sim_set_id or "").strip()
        if not src_sim_id:
            raise HTTPException(status_code=422, detail="No YELT is stored for this programme.")
        sim_detail = next((s for s in sim_store.list_sim_sets() if s.sim_set_id == src_sim_id), None)
        yelt = sim_store.get_yelt(src_sim_id)
        rp_key = (req.region_peril_key or "ALL").strip() or "ALL"
        save_label = (
            f"{c.cedent_name} — {c.programme_name} ({rp_key} · {req.frequency_mode})"
            if req.apply_to_programme
            else None
        )
        # The targets are in the deal's currency and the table is reshaped in its own.
        fx = table_to_deal_rate(prog, yelt)

        def _in_table_currency(points: list[OepTargetPoint]) -> list[OepTargetPoint]:
            return [p.model_copy(update={"target_loss": p.target_loss / fx}) for p in points]

        full_req = YeltReshapeRequest(
            sim_set_id=src_sim_id,
            region_peril_key=rp_key,
            severity_factor=req.severity_factor,
            frequency_factor=req.frequency_factor,
            frequency_mode=req.frequency_mode,
            clustering_dispersion=req.clustering_dispersion,
            oep_targets=_in_table_currency(req.oep_targets),
            aep_targets=_in_table_currency(req.aep_targets),
            seed=req.seed,
            save_as_name=save_label,
        )
        try:
            new_table, resp = reshape_yelt_curve(
                yelt,
                full_req,
                is_industry=bool(sim_detail.is_industry_catalog) if sim_detail else False,
            )
        except ReshapeScopeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if abs(fx - 1.0) > 1e-12:
            resp.before_aal = round(resp.before_aal * fx, 4)
            resp.after_aal = round(resp.after_aal * fx, 4)
            for row in resp.curve:
                row.before_oep, row.after_oep = round(row.before_oep * fx, 3), round(row.after_oep * fx, 3)
                row.before_aep, row.after_aep = round(row.before_aep * fx, 3), round(row.after_aep * fx, 3)
            resp.unit_label = f"{prog.currency} M"
            resp.notes.append(f"Losses above are in {prog.currency}. Targets named in these notes are in {yelt.currency}.")
        if req.apply_to_programme:
            saved = sim_store.register_derived(
                new_table,
                lineage,
                breadcrumb=[
                    BreadcrumbStep(
                        entity_type="SIM_SET",
                        entity_id=yelt.sim_set_id,
                        label=yelt.name,
                        content_hash=yelt.content_hash,
                    ),
                    BreadcrumbStep(
                        entity_type="PROGRAMME",
                        entity_id=c.programme_id,
                        label=f"{c.cedent_name} — {c.programme_name}",
                        content_hash=c.content_hash,
                    ),
                ],
                parameters=full_req.model_dump(),
                is_industry=False,
            )
            contract_store.update_contract(programme_id, ContractUpdate(sim_set_id=saved.sim_set_id))
            if on_contracts_changed is not None:
                on_contracts_changed()
            resp.saved_sim_set_id = saved.sim_set_id
            resp.saved_name = saved.name
        return resp

    @router.post("/api/programmes/{programme_id}/reset-yelt")
    def post_reset_programme_yelt(programme_id: str) -> dict[str, str]:
        """Reset only this programme's Simulation Set back to the default base vendor YELT."""
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        contract_store.update_contract(programme_id, ContractUpdate(sim_set_id=base_sim_id))
        if on_contracts_changed is not None:
            on_contracts_changed()
        return {"programmeId": programme_id, "simSetId": base_sim_id}

    # ── Book-level Master Catalogue & Cross-Vendor Roll-Up settings ──
    @router.get("/api/cat-models/master-catalog")
    def get_cat_master_catalog():
        from app.services.master_catalog import describe_master_catalog

        return describe_master_catalog(base_sim_id)

    @router.put("/api/cat-models/master-catalog")
    def put_cat_master_catalog(req: dict[str, Any]):
        from pydantic import ValidationError
        from app.services.master_catalog import (
            MasterCatalogSettings,
            describe_master_catalog,
            save_master_catalog_settings,
        )

        try:
            settings = MasterCatalogSettings.model_validate(req)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        save_master_catalog_settings(settings)
        sim_store.invalidate_book_views_cache()
        if on_contracts_changed is not None:
            on_contracts_changed()
        return describe_master_catalog(base_sim_id)

    # ── EDM / CEDE Multi-Portfolio x Peril Cat-Modeling Recipes & Book-Wide Model Revaluation ──
    @router.get("/api/cat-models/exposure-dbs", response_model=list[ExposureDatabaseOut])
    def get_cat_exposure_databases() -> list[ExposureDatabaseOut]:
        return ensure_exposure_databases_seeded(contract_store.list_contracts())

    @router.post("/api/cat-models/exposure-dbs", response_model=ExposureDatabaseOut)
    def post_cat_exposure_database(req: ExposureDatabaseUpsertRequest) -> ExposureDatabaseOut:
        return upsert_exposure_database(req)

    @router.get("/api/programmes/{programme_id}/model-recipe", response_model=ProgrammeModelRecipeOut)
    def get_programme_model_recipe(programme_id: str) -> ProgrammeModelRecipeOut:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        return get_or_init_programme_recipe(c, contract_store.list_contracts(), lineage=lineage)

    @router.put("/api/programmes/{programme_id}/model-recipe", response_model=ProgrammeModelRecipeOut)
    def put_programme_model_recipe(programme_id: str, req: ProgrammeModelRecipeSaveRequest) -> ProgrammeModelRecipeOut:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        return save_programme_recipe(c, req, contract_store.list_contracts())

    @router.post("/api/programmes/{programme_id}/model-recipe/execute", response_model=ProgrammeModelRecipeOut)
    def post_execute_programme_model_recipe(
        programme_id: str,
        req: ExecuteRecipeRequest | None = None,
    ) -> ProgrammeModelRecipeOut:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        try:
            out_recipe = execute_programme_recipe(
                c,
                req or ExecuteRecipeRequest(),
                contract_store=contract_store,
                sim_store=sim_store,
                lineage=lineage,
                base_sim_id=base_sim_id,
                on_contracts_changed=on_contracts_changed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        contract_store.advance_workflow_stage(programme_id, "MODELING_BACK")
        return out_recipe

    @router.post("/api/programmes/{programme_id}/model-recipe/lock", response_model=ProgrammeModelRecipeOut)
    def post_lock_programme_model_recipe(programme_id: str) -> ProgrammeModelRecipeOut:
        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Contract not found")
        return lock_programme_recipe_at_bind(c, contract_store.list_contracts(), lineage)

    @router.post("/api/cat-models/book-revaluation", response_model=BookRevaluationResponse)
    def post_book_model_revaluation(req: BookRevaluationRequest) -> BookRevaluationResponse:
        return run_book_model_revaluation(
            req,
            contract_store=contract_store,
            sim_store=sim_store,
            lineage=lineage,
            base_sim_id=base_sim_id,
            ind_sim_id=ind_sim_id,
            cat_orchestrator=cat_orch,
        )

    @router.post("/api/cat-models/detect-files")
    def post_detect_cat_model_files(payload: dict) -> dict:
        """Auto-classify uploaded/downloaded cat-model filenames (CEDE, RPX, CLF, RMS EDM)."""
        from app.adapters.verisk_touchstone import detect_cat_model_files

        filenames = payload.get("filenames") if isinstance(payload, dict) else []
        if not isinstance(filenames, list):
            raise HTTPException(status_code=422, detail="Body must include a filenames list.")
        return detect_cat_model_files([str(f) for f in filenames])

    @router.get("/api/cat-models/programmes/{programme_id}/detected-assets")
    def get_programme_detected_cat_assets(programme_id: str) -> dict:
        """Return auto-detected CEDE/EDM databases, internal portfolios, RPX files, and CLF files for a deal."""
        from app.services.cat_model_recipes import list_detected_assets_for_programme

        c = contract_store.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        return list_detected_assets_for_programme(c, contract_store.list_contracts())

    @router.get("/api/business-plans-variance", response_model=BusinessPlanVarianceResponse)
    def get_business_plan_live_variance(
        plan_id: str | None = Query(default=None, alias="planId"),
        total_capital_m: float = Query(default=450.0, alias="totalCapital", gt=0),
        view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
    ) -> BusinessPlanVarianceResponse:
        base_yelt = _master_yelt()
        ind_yelt = sim_store.get_yelt(ind_sim_id)
        custom_yelts = _plan_yelts(contract_store.list_contracts())
        return evaluate_current_vs_planned_variance(
            plan_store=plan_store,
            contract_store=contract_store,
            yelt=base_yelt,
            industry_yelt=ind_yelt,
            plan_id=plan_id,
            total_capital_m=total_capital_m,
            view=view,
            yelt_by_sim_id=custom_yelts or None,
            base_sim_id=base_sim_id,
            ind_sim_id=ind_sim_id,
            portfolio_unl_resolver=_make_optimizer_unl_resolver(),
            unl_snapshot_loader=_load_optimizer_unl_deals,
        )

    # ── LLM-Agnostic Provider Settings & Embedded Workflow AI Agents ──
    @router.get("/api/ai/settings", response_model=AiSettingsOut)
    def get_desk_ai_settings() -> AiSettingsOut:
        return get_ai_settings()

    @router.put("/api/ai/settings", response_model=AiSettingsOut)
    def put_desk_ai_settings(req: AiSettingsUpdateRequest) -> AiSettingsOut:
        try:
            return save_ai_settings(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/settings/fund-assumptions", response_model=FundAssumptionsOut)
    def get_fund_assumptions() -> FundAssumptionsOut:
        return load_fund_assumptions()

    @router.get("/api/settings/cat-model-connections")
    def get_desk_cat_model_connections() -> dict:
        from app.services.cat_model_connections import get_cat_model_connections

        return get_cat_model_connections().model_dump(by_alias=True)

    @router.put("/api/settings/cat-model-connections")
    def put_desk_cat_model_connections(payload: dict) -> dict:
        from app.services.cat_model_connections import (
            CatModelConnectionsSaveRequest,
            save_cat_model_connections,
        )

        try:
            req = CatModelConnectionsSaveRequest.model_validate(payload)
            saved_out = save_cat_model_connections(req).model_dump(by_alias=True)
            sim_store.invalidate_book_views_cache()
            if on_contracts_changed is not None:
                on_contracts_changed()
            return saved_out
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/settings/cat-model-connections/test")
    def post_test_cat_model_connection(payload: dict) -> dict:
        from app.services.cat_model_connections import (
            CatModelConnectionTestRequest,
            test_cat_model_connection,
        )

        try:
            req = CatModelConnectionTestRequest.model_validate(payload)
            return test_cat_model_connection(req.target).model_dump(by_alias=True)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # ── Licensee-Configurable Area/State -> Firm Region Mapping Taxonomy ──
    @router.get("/api/settings/region-taxonomy")
    def get_region_taxonomy() -> dict:
        from app.services.region_taxonomy import load_region_taxonomy

        return load_region_taxonomy().model_dump(by_alias=True)

    @router.put("/api/settings/region-taxonomy")
    def put_region_taxonomy(payload: dict) -> dict:
        from app.services.region_taxonomy import (
            RegionTaxonomySaveRequest,
            save_region_taxonomy,
        )

        try:
            req = RegionTaxonomySaveRequest.model_validate(payload)
            saved = save_region_taxonomy(req).model_dump(by_alias=True)
            if on_contracts_changed is not None:
                on_contracts_changed()
            return saved
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/settings/region-taxonomy/reset")
    def post_reset_region_taxonomy() -> dict:
        from app.services.region_taxonomy import reset_region_taxonomy

        out = reset_region_taxonomy().model_dump(by_alias=True)
        if on_contracts_changed is not None:
            on_contracts_changed()
        return out

    @router.post("/api/settings/region-taxonomy/preview")
    def post_preview_region_taxonomy(payload: dict) -> dict:
        from app.services.region_taxonomy import (
            RegionMappingPreviewRequest,
            preview_region_mapping,
        )

        try:
            req = RegionMappingPreviewRequest.model_validate(payload)
            return preview_region_mapping(req).model_dump(by_alias=True)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/settings/region-taxonomy/export")
    def get_export_region_taxonomy_csv() -> Response:
        from app.services.region_taxonomy import export_region_taxonomy_csv

        csv_body = export_region_taxonomy_csv()
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="kraken-region-taxonomy.csv"'},
        )

    @router.post("/api/settings/region-taxonomy/import")
    def post_import_region_taxonomy_csv(payload: dict) -> dict:
        from app.services.region_taxonomy import (
            RegionTaxonomySaveRequest,
            load_region_taxonomy,
            parse_region_taxonomy_csv,
            save_region_taxonomy,
        )

        csv_text = str(payload.get("csvText") or payload.get("csv_text") or "")
        save_flag = bool(payload.get("save", False))
        active_flag = payload.get("active")
        try:
            regions = parse_region_taxonomy_csv(csv_text)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if save_flag:
            cur = load_region_taxonomy()
            eff_active = cur.active if active_flag is None else bool(active_flag)
            saved = save_region_taxonomy(RegionTaxonomySaveRequest(active=eff_active, regions=regions))
            if on_contracts_changed is not None:
                on_contracts_changed()
            return saved.model_dump(by_alias=True)
        return {
            "regions": [r.model_dump(by_alias=True) for r in regions],
            "count": len(regions),
        }

    @router.post("/api/sim-sets/{sim_set_id}/aggregate-regions")
    def post_aggregate_sim_set_regions(sim_set_id: str, payload: dict | None = None) -> dict:
        from app.db.models import SimSetRecord
        from app.models.domain import BreadcrumbStep
        from app.services.lineage import canonical_hash
        from app.services.region_taxonomy import aggregate_yelt_by_taxonomy, load_region_taxonomy

        body = payload or {}
        try:
            src_yelt = sim_store.get_yelt(sim_set_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Simulation Set {sim_set_id} not found") from exc
        tax = load_region_taxonomy()
        if not tax.active and not bool(body.get("allowInactive", False)):
            raise HTTPException(
                status_code=422,
                detail="Region Mapping Taxonomy is inactive. Activate Region Mapping in Settings -> Region Mapping before generating a derived regional SimSet.",
            )
        with get_session() as db:
            src_rec = db.get(SimSetRecord, sim_set_id)
            is_industry = bool(src_rec.is_industry_catalog) if src_rec is not None else False
        custom_name = str(body.get("name") or "").strip() or f"{src_yelt.name} (Firm Regions)"
        hash_tag = canonical_hash(
            {
                "src": sim_set_id,
                "src_hash": src_yelt.content_hash,
                "tax_v": tax.version,
                "regions": [(r.region_code, list(r.areas)) for r in tax.regions],
            }
        )[:8]
        new_sid = f"sim-reg-{hash_tag}-v{tax.version}"
        agg_yelt = aggregate_yelt_by_taxonomy(src_yelt, taxonomy=tax, sim_set_id=new_sid, name=custom_name)
        detail = sim_store.register_derived(
            agg_yelt,
            lineage,
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="SIM_SET",
                    entity_id=sim_set_id,
                    label=src_yelt.name,
                    content_hash=src_yelt.content_hash,
                )
            ],
            parameters={"source_sim_set_id": sim_set_id, "region_taxonomy_version": tax.version},
            is_industry=is_industry,
        )
        if not is_industry:
            sim_store.ensure_book_view(detail.sim_set_id)
        return detail.model_dump(by_alias=True)

    # ── RMS RDM / Results Database Direct-Pull Schema & Execution ──
    @router.get("/api/cat-models/rdm/schema")
    def get_rms_rdm_schema() -> dict:
        from app.services.rdm_connector import get_rdm_schema_status

        return get_rdm_schema_status().model_dump(by_alias=True)

    @router.post("/api/cat-models/rdm/pull")
    def post_rms_rdm_pull(payload: dict) -> dict:
        from app.services.calc_cache import mark_results_stale
        from app.services.rdm_connector import RdmPullRequest, pull_from_rms_rdm
        from app.services.secret_redaction import scrub_text

        try:
            req = RdmPullRequest.model_validate(payload)
            out = pull_from_rms_rdm(req, sim_store=sim_store, lineage=lineage)
            if out.get("mode") == "live":
                mark_results_stale()
                if on_contracts_changed is not None:
                    on_contracts_changed()
            return out
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=scrub_text(str(exc))) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"RMS RDM pull failed: {scrub_text(str(exc))}") from exc

    @router.put("/api/settings/fund-assumptions", response_model=FundAssumptionsOut)
    def put_fund_assumptions(req: FundAssumptionsSave) -> FundAssumptionsOut:
        try:
            return save_fund_assumptions(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/settings/directory", response_model=DirectorySettingsOut)
    def get_desk_directory() -> DirectorySettingsOut:
        return get_directory()

    @router.put("/api/settings/directory", response_model=DirectorySettingsOut)
    def put_desk_directory(req: DirectorySettings) -> DirectorySettingsOut:
        try:
            return save_directory(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/settings/directory/broker-companies", response_model=DirectoryEntry)
    def post_desk_broker_company(req: BrokerCompanyUpsert) -> DirectoryEntry:
        try:
            return upsert_broker_company(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/settings/directory/broker-contacts", response_model=BrokerContactEntry)
    def post_desk_broker_contact(req: BrokerContactUpsert) -> BrokerContactEntry:
        try:
            return upsert_broker_contact(req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/ai/agent-run", response_model=AiAgentRunResponse)
    def post_run_ai_agent(req: AiAgentRunRequest) -> AiAgentRunResponse:
        return run_embedded_ai_agent(
            req,
            contract_store=contract_store,
            plan_store=plan_store,
            lineage=lineage,
        )

    def _raise_kraken(exc: KrakenAskError) -> None:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/api/ai/notes/refresh", response_model=NoteRefreshResponse)
    def post_refresh_notes(req: NoteRefreshRequest) -> NoteRefreshResponse:
        """Start a note refresh and return before the model calls finish."""
        try:
            return refresh_notes_now(req.programme_id, contract_store)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.get("/api/ai/notes/refresh", response_model=NoteRefreshResponse)
    def get_refresh_notes(programme_id: str = Query(alias="programmeId")) -> NoteRefreshResponse:
        """Progress for a refresh started on this programme. Idle when none has run."""
        return note_refresh_status(programme_id)

    @router.post("/api/ai/ask", response_model=AskKrakenResponse)
    def post_ask_kraken(req: AskKrakenRequest) -> AskKrakenResponse:
        try:
            return ask_kraken(contract_store, req, lineage)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.post("/api/ai/drafts", response_model=AiNoteDraftOut)
    def post_manual_kraken_draft(req: ManualDraftRequest) -> AiNoteDraftOut:
        try:
            return create_manual_draft(contract_store, req)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.get("/api/ai/drafts", response_model=list[AiNoteDraftOut])
    def get_kraken_drafts(
        programme_id: str = Query(alias="programmeId"),
        status: str | None = None,
    ) -> list[AiNoteDraftOut]:
        try:
            return list_drafts(programme_id, status, contract_store)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.get("/api/ai/drafts/{draft_id}", response_model=AiNoteDraftOut)
    def get_kraken_draft(draft_id: str) -> AiNoteDraftOut:
        try:
            return get_draft(draft_id)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.patch("/api/ai/drafts/{draft_id}", response_model=AiNoteDraftOut)
    def patch_kraken_draft(draft_id: str, req: UpdateDraftRequest) -> AiNoteDraftOut:
        try:
            return update_draft_body(draft_id, req.body)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.post("/api/ai/drafts/{draft_id}/accept", response_model=AiNoteDraftOut)
    def post_accept_kraken_draft(draft_id: str, req: AcceptDraftRequest | None = None) -> AiNoteDraftOut:
        try:
            from app.services.actor_identity import verified_actor_name

            author = (verified_actor_name() or (req.author if req is not None else "Underwriter"))[:100]
            return accept_draft(draft_id, author, contract_store)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.post("/api/ai/drafts/{draft_id}/dismiss", response_model=AiNoteDraftOut)
    def post_dismiss_kraken_draft(draft_id: str) -> AiNoteDraftOut:
        try:
            return dismiss_draft(draft_id)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    @router.get("/api/ai/generations", response_model=list[AiGenerationOut])
    def get_kraken_generations(programme_id: str = Query(alias="programmeId")) -> list[AiGenerationOut]:
        try:
            return list_generations(programme_id, contract_store)
        except KrakenAskError as exc:
            _raise_kraken(exc)

    return router
