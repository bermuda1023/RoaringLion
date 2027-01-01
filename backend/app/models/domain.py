"""Core domain models for Phase 0 First Slice."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from pydantic import Field, field_validator, model_validator

from .common import CamelModel
from .enums import (
    ContractDirection,
    InstrumentType,
    LinkType,
    LossSourceType,
    ModelVendor,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)

# The one upper bound for a brokerage rate (fraction of premium). The lower bound is 0.
# Request models and the shared rule function both use this, so no screen can price
# with a rate another screen would reject or clamp.
MAX_BROKERAGE_PCT = 0.9


class BreadcrumbStep(CamelModel):
    entity_type: str
    entity_id: str
    label: str
    version: str | None = None
    content_hash: str | None = None


class LineageLink(CamelModel):
    source_id: str
    target_id: str
    link_type: LinkType
    created_at: datetime


class RunManifest(CamelModel):
    manifest_id: str
    run_type: str
    created_at: datetime
    actor: str = "system"
    engine_version: str = "0.1.0-rust"
    input_hashes: dict[str, str]
    parameters: dict[str, Any]
    output_hash: str
    breadcrumb: list[BreadcrumbStep]


class CurvePoint(CamelModel):
    loss_threshold: float = Field(ge=0, le=1e12, allow_inf_nan=False)
    factor: float = Field(ge=0, le=20, allow_inf_nan=False)


def combine_uplift_factors(growth_factor: float, itv_load: float, le_load: float) -> float:
    """The severity factor the existing kernel applies.

    Growth (including a quota share that was not in the cat model), the
    insurance-to-value load, and the loss adjustment expense (LAE) are recorded
    separately. They combine by multiplication. 1 means that column adds no load.
    """
    return growth_factor * itv_load * le_load


def _split_region_peril_key(key: str) -> tuple[str, str] | None:
    text = str(key or "").strip()
    if not text or text == "ALL" or "-" not in text:
        return None
    region, peril = text.rsplit("-", 1)
    if not region or not peril:
        return None
    return region, peril


class UpliftRule(CamelModel):
    """One house uplift for a region and peril that the loss source actually has.

    ``growth_factor``, ``itv_load``, and ``le_load`` (labeled LAE, loss adjustment expense) are the recorded reasons.
    ``flat_severity_factor`` is their product and is what the kernel multiplies
    into the loss, together with any severity curve and additive load already
    on the rule.
    """

    region_peril_key: str = "ALL"
    region: str | None = None
    peril: str | None = None
    # Optional vendor scope (e.g. "RMS", "AIR"). None means shared across all models (default).
    model_vendor: str | None = None
    growth_factor: float = Field(default=1.0, ge=0, le=20, allow_inf_nan=False)
    itv_load: float = Field(default=1.0, ge=0, le=20, allow_inf_nan=False)
    le_load: float = Field(default=1.0, ge=0, le=20, allow_inf_nan=False)
    flat_severity_factor: float = Field(default=1.0, ge=0, le=20, allow_inf_nan=False)
    curve_points: list[CurvePoint] = []
    additive_load: float = Field(default=0.0, ge=-1e12, le=1e12, allow_inf_nan=False)
    min_loss: float | None = None
    max_loss: float | None = None
    note: str | None = None
    # Set only when the curve was written by Pareto calibration, so the house
    # table can tell it apart from a hand-entered uplift.
    calibration_source: str | None = None
    calibration_mode: str | None = None
    frequency_factor: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="before")
    @classmethod
    def _record_factor_columns(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        for camel, snake in (
            ("regionPerilKey", "region_peril_key"),
            ("modelVendor", "model_vendor"),
            ("growthFactor", "growth_factor"),
            ("itvLoad", "itv_load"),
            ("leLoad", "le_load"),
            ("flatSeverityFactor", "flat_severity_factor"),
            ("curvePoints", "curve_points"),
            ("additiveLoad", "additive_load"),
            ("minLoss", "min_loss"),
            ("maxLoss", "max_loss"),
            ("calibrationSource", "calibration_source"),
            ("calibrationMode", "calibration_mode"),
            ("frequencyFactor", "frequency_factor"),
        ):
            if camel in raw and snake not in raw:
                raw[snake] = raw.pop(camel)
            else:
                raw.pop(camel, None)

        source = raw.get("calibration_source")
        if isinstance(source, str):
            source = source.strip().upper() or None
        raw["calibration_source"] = "PARETO" if source == "PARETO" else None

        mv = raw.get("model_vendor")
        if isinstance(mv, str):
            mv = mv.strip().upper() or None
            if mv == "ALL":
                mv = None
        raw["model_vendor"] = mv

        mode = raw.get("calibration_mode")
        if isinstance(mode, str):
            mode = mode.strip().upper() or None
        raw["calibration_mode"] = mode if raw["calibration_source"] == "PARETO" and mode in ("OEP", "LAYER_EL") else None

        freq = raw.get("frequency_factor")
        if raw["calibration_source"] != "PARETO" or freq is None or freq == "":
            raw["frequency_factor"] = None
        else:
            try:
                number = float(freq)
            except (TypeError, ValueError) as exc:
                raise ValueError("frequency factor must be a number") from exc
            if not math.isfinite(number) or number >= 0.999:
                raw["frequency_factor"] = None
            else:
                raw["frequency_factor"] = max(0.0, min(1.0, number))

        def present(*names: str) -> bool:
            return any(name in raw and raw[name] is not None for name in names)

        def pick(*names: str) -> Any:
            for name in names:
                if name in raw and raw[name] is not None:
                    return raw[name]
            return None

        region = pick("region")
        peril = pick("peril")
        if isinstance(region, str):
            region = region.strip() or None
        if isinstance(peril, str):
            peril = peril.strip() or None
        if region == "ALL" and peril == "ALL":
            raw["region"] = None
            raw["peril"] = None
            raw["region_peril_key"] = "ALL"
        elif region and peril:
            raw["region"] = region
            raw["peril"] = peril
            raw["region_peril_key"] = f"{region}-{peril}"
        else:
            key = str(pick("region_peril_key") or "ALL").strip() or "ALL"
            raw["region_peril_key"] = key
            parts = _split_region_peril_key(key)
            if parts:
                raw["region"] = region or parts[0]
                raw["peril"] = peril or parts[1]

        def as_factor(value: Any, default: float) -> float:
            if value is None:
                return default
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("uplift factors must be numbers") from exc
            return number

        has_component = present("growth_factor", "itv_load", "le_load")
        if not has_component:
            # A rule saved before the three columns existed keeps its single number
            # as the growth factor. ITV and LAE stay at 1, so the applied uplift is unchanged.
            recorded = as_factor(pick("flat_severity_factor"), 1.0)
            raw["growth_factor"] = recorded
            raw["itv_load"] = 1.0
            raw["le_load"] = 1.0
            raw["flat_severity_factor"] = recorded
            return raw

        growth = as_factor(pick("growth_factor"), 1.0)
        itv = as_factor(pick("itv_load"), 1.0)
        le = as_factor(pick("le_load"), 1.0)
        applied = combine_uplift_factors(growth, itv, le)
        if not math.isfinite(applied) or applied < 0 or applied > 20:
            raise ValueError("Combined uplift (growth × ITV × LAE) must be between 0 and 20")
        raw["growth_factor"] = growth
        raw["itv_load"] = itv
        raw["le_load"] = le
        raw["flat_severity_factor"] = applied
        return raw


class ModelView(CamelModel):
    """One vendor loss table on a programme. Uplift stays on ViewOfRisk."""

    vendor: ModelVendor
    native_sim_set_id: str
    book_sim_set_id: str
    region_perils: list[str] = []
    source_format: str = "YELT"


class UpliftSet(CamelModel):
    uplift_set_id: str
    name: str
    version: int = 1
    rules: list[UpliftRule] = []
    content_hash: str = ""


class SimSetSummary(CamelModel):
    sim_set_id: str
    name: str
    event_catalog_id: str
    num_trials: int
    total_events: int
    currency: str
    region_perils: list[str]
    content_hash: str
    book_sim_set_id: str = ""
    # False when nobody stated the table's currency. `currency` is then "XXX" and the table
    # is read as the currency of each programme that uses it, with no conversion.
    currency_stated: bool = True

    @model_validator(mode="after")
    def _v_currency_stated(self) -> SimSetSummary:
        if (self.currency or "").strip().upper() in ("", "XXX"):
            self.currency_stated = False
        return self


class GraphNodeSpec(CamelModel):
    node_id: str
    node_type: NodeType
    label: str
    params: dict[str, Any] = {}
    position: dict[str, float] = {"x": 0.0, "y": 0.0}


class GraphEdgeSpec(CamelModel):
    edge_id: str
    source: str
    target: str
    sign: int = Field(default=1, ge=-1, le=1)  # +1 solid additive, -1 dashed subtractive/inuring
    weight: float = Field(default=1.0, ge=0, le=100, allow_inf_nan=False)

    @field_validator("sign")
    @classmethod
    def _sign_not_zero(cls, v: int) -> int:
        if v == 0:
            raise ValueError("edge sign must be +1 or -1")
        return v


class GraphSpec(CamelModel):
    graph_id: str
    name: str
    version: int = 1
    currency: str = "USD"
    nodes: list[GraphNodeSpec]
    edges: list[GraphEdgeSpec]
    content_hash: str = ""


class ProgrammeDeal(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    treaty_year: int
    renewal_period: str
    office: str
    underwriter: str
    broker: str
    status: ProgrammeStatus
    direction: ContractDirection = ContractDirection.ASSUMED
    is_hedge: bool = False
    is_inwards_retro: bool = False
    # Effective in-place UNL retro flag. Null uses the standard UNL / inwards retro / ILW rule.
    retro_eligible: bool | None = None
    structure: StructureType = StructureType.OCC_XL
    instrument: InstrumentType = InstrumentType.UNL
    inception_date: str | None = None
    expiry_date: str | None = None
    portfolio_snapshot_date: str | None = None
    currency: str = "USD"
    sim_set_id: str
    model_views: list["ModelView"] = []
    active_model_view: str | None = None
    uplift_set: UpliftSet
    graph: GraphSpec
    written_line: float
    signed_line: float
    # Share (0–1) used for a written deal that is not yet signed. Null until set.
    # Bound positions keep using signed_line. This is not profile.estimated_signed_pct.
    estimated_signed_line: float | None = None
    # The contract lines as typed: what a layer with no line of its own uses. `written_line` and
    # `signed_line` above are the limit-weighted averages of the layers. None (an object built by
    # hand) means those two stand in.
    contract_written_line: float | None = None
    contract_signed_line: float | None = None
    contract_signed_line_set: bool | None = None
    deposit_premium: float
    limit: float
    rol: float
    brokerage_pct: float = 0.0
    collateral_required: float
    region_perils: list[str]
    perils: list[PerilCode]
    version: int = 1

    @field_validator("perils", mode="before")
    @classmethod
    def _normalize_legacy_perils(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        valid = {p.value for p in PerilCode}
        out: list[PerilCode] = []
        seen: set[str] = set()
        for item in value:
            code = item.value if isinstance(item, PerilCode) else str(item or "").strip().upper()
            if code == "CY":
                code = "WT"
            if code in valid and code not in seen:
                seen.add(code)
                out.append(PerilCode(code))
        return out


class EpPoint(CamelModel):
    return_period: float
    probability: float
    var: float
    tvar: float


class PricingEconomics(CamelModel):
    """Contract-layer economics flowed through a Pricing Output node against its modelled loss stream."""

    source: str  # LINKED (contract chosen on the node) or UPSTREAM (layer feeding the node)
    # Every money figure of this block is in this currency: the one of the contract that owns the layer.
    currency: str = ""
    contract_id: str
    contract_code: str
    contract_name: str
    direction: str = "ASSUMED"
    is_hedge: bool = False
    layer_id: str = ""
    layer_node_id: str
    layer_code: str = ""
    layer_label: str
    feeder_node_id: str | None = None
    feeder_layer_code: str = ""
    feeder_label: str = ""
    rolls_up: bool = False
    limit: float | None = None
    attachment: float | None = None
    premium: float
    written_line: float
    signed_line: float
    our_limit: float | None = None
    our_premium: float
    brokerage_pct: float
    brokerage: float
    net_premium: float
    expected_loss: float
    expected_rip: float
    expected_profit: float
    loss_ratio: float | None = None
    combined_ratio: float | None = None
    rol: float | None = None
    loss_on_line: float | None = None
    multiple: float | None = None
    tvar_250: float
    return_on_tvar: float | None = None
    technical_price: float | None = None
    rate_adequacy_pct: float | None = None
    technical_assumptions: dict[str, Any] | None = None
    technical_components: dict[str, float] | None = None
    technical_assumptions_unset: bool = False
    technical_price_note: str | None = None
    margin_pct: float | None = None
    warnings: list[str] = []


class RegionPerilContribution(CamelModel):
    region_peril: str
    el: float
    share: float


class NodeViewMetrics(CamelModel):
    node_id: str
    node_label: str
    node_type: NodeType
    view: ViewOfRisk
    currency: str
    el: float
    sd: float
    max_occ: float
    max_year: float
    expected_rip: float = 0.0
    rol: float | None = None
    elr: float | None = None
    ep_points: list[EpPoint] = []
    pricing: PricingEconomics | None = None
    contributions: list[RegionPerilContribution] = Field(default_factory=list)


class DagEvalResponse(CamelModel):
    programme_id: str
    graph_id: str
    graph_version: int
    currency: str
    compute_ms: float
    cache_hits: int = 0
    cache_misses: int = 0
    views: dict[str, list[NodeViewMetrics]]
    manifest: RunManifest
    # Plain-word warnings the user must see, e.g. a loss table whose currency was assumed.
    warnings: list[str] = Field(default_factory=list)


class LayerCotvarPoint(CamelModel):
    standalone_tvar: float
    euler_cotvar: float
    diversification_credit_pct: float
    marginal_roc_pct: float | None = None
    marginal_roc_note: str | None = None


class LayerAllocationRow(CamelModel):
    programme_id: str
    programme_name: str = ""
    layer_id: str
    layer_name: str
    cedent_name: str
    direction: str = "ASSUMED"
    is_hedge: bool = False
    limit: float
    premium: float
    signed_line: float
    el: float | None = None
    no_loss_data: bool = False
    expected_rip: float
    # Brokerage paid on this layer's line premium ($M, 0 on a hedge). None on a row saved
    # before this field existed. premium - brokerage + expected_rip - el = expected_profit.
    brokerage: float | None = None
    expected_profit: float | None = None
    standalone_tvar_250: float
    euler_cotvar_250: float
    diversification_credit_pct: float
    marginal_roc_pct: float | None = None
    marginal_roc_note: str | None = None
    cotvar_by_rp: dict[str, LayerCotvarPoint] = Field(default_factory=dict)


class CdfPoint(CamelModel):
    cumulative_prob: float
    roc_pct: float


class PortfolioEpPoint(CamelModel):
    return_period: float
    probability: float
    oep: float
    oep_tvar: float
    aep: float
    aep_tvar: float


class PortfolioEpSlice(CamelModel):
    key: str
    label: str
    dimension: str  # TOTAL | REGION | PERIL | REGION_PERIL
    aal: float
    sd: float
    max_occ: float
    max_year: float
    ep_points: list[PortfolioEpPoint]


class GuidelineCheck(CamelModel):
    percentile: float
    label: str
    threshold_roc_pct: float
    actual_roc_pct: float
    passed: bool


class ProfitBuildUpLine(CamelModel):
    key: str
    label: str
    amount_m: float
    rate_pct: float | None = None
    capital_m: float | None = None


class ProfitBuildUp(CamelModel):
    label: str
    capital_m: float
    expected_profit_m: float
    lines: list[ProfitBuildUpLine] = []
    note: str | None = None


class PortfolioRollupResponse(CamelModel):
    portfolio_id: str
    portfolio_name: str
    view: ViewOfRisk
    currency: str
    num_trials: int
    compute_ms: float
    include_hedges: bool = True
    hedge_count: int = 0
    total_capital: float
    deployed_collateral: float
    deployed_capital_basis: str = "Hedges included"
    loss_data_incomplete: bool = False
    capital_utilization_pct: float = 0.0
    capital_headroom_m: float = 0.0
    capital_exceeded: bool = False
    gross_premium: float
    hedge_premium: float = 0.0
    net_premium: float = 0.0
    expected_rip: float
    expected_loss: float
    expected_hedge_recovery: float = 0.0
    expected_profit: float
    brokerage: float = 0.0
    profit_build_up: ProfitBuildUp | None = None
    mean_roc_pct: float
    no_event_roc_pct: float
    break_even_prob_pct: float
    return_on_tvar_pct: float = 0.0
    portfolio_var_250: float
    portfolio_tvar_250: float
    cotvar_sum_check_diff: float
    cdf_curve: list[CdfPoint]
    quantiles: dict[str, float]
    guidelines: list[GuidelineCheck]
    ep_curve: list[PortfolioEpPoint] = []
    ep_by_region: list[PortfolioEpSlice] = []
    ep_by_peril: list[PortfolioEpSlice] = []
    ep_by_region_peril: list[PortfolioEpSlice] = []
    layer_allocations: list[LayerAllocationRow]
    manifest: RunManifest
    # Plain-word warnings the user must see, e.g. a loss table whose currency was assumed.
    warnings: list[str] = Field(default_factory=list)


class HedgeAccretionSummary(CamelModel):
    has_hedges: bool
    hedge_layer_count: int
    hedge_premium_m: float
    expected_hedge_recovery_m: float
    net_hedge_cost_m: float
    delta_expected_profit_m: float
    delta_mean_roc_pct: float
    delta_no_event_roc_pct: float
    delta_break_even_prob_pct: float
    delta_var_250_m: float
    delta_tvar_250_m: float
    tvar_250_reduction_m: float
    gross_return_on_tvar_pct: float
    net_return_on_tvar_pct: float
    delta_return_on_tvar_pct: float
    cost_per_dollar_tvar_saved: float | None = None
    guidelines_breached_without: int
    guidelines_breached_with: int
    is_accretive: bool
    accretion_verdict: str
    accretion_reason: str


class PortfolioHedgeComparisonResponse(CamelModel):
    with_hedges: PortfolioRollupResponse
    without_hedges: PortfolioRollupResponse
    accretion: HedgeAccretionSummary
    manifest: RunManifest


class PortfolioSliceSpec(CamelModel):
    label: str = "Portfolio"
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    total_capital: float = Field(default=160.0, gt=0)
    include_hedges: bool = True
    statuses: list[ProgrammeStatus] | None = None
    treaty_years: list[int] | None = None
    renewal_periods: list[str] | None = None
    inception_from: str | None = None
    inception_to: str | None = None
    region_perils: list[str] | None = None
    programme_ids: list[str] | None = None
    business_plan_id: str | None = None
    business_plan_side: str | None = None  # "PROFORMA" (default) | "SNAPSHOT"
    branch_id: str | None = None  # Optional What-If Portfolio Branch / Model-Update Study ID


class PortfolioCompareRequest(CamelModel):
    portfolio_a: PortfolioSliceSpec
    portfolio_b: PortfolioSliceSpec


class EpDeltaPoint(CamelModel):
    return_period: float
    probability: float
    oep_a: float
    oep_b: float
    delta_oep: float
    oep_tvar_a: float
    oep_tvar_b: float
    delta_oep_tvar: float
    aep_a: float
    aep_b: float
    delta_aep: float
    aep_tvar_a: float
    aep_tvar_b: float
    delta_aep_tvar: float


class EpSplitDeltaRow(CamelModel):
    key: str
    label: str
    dimension: str
    aal_a: float
    aal_b: float
    delta_aal: float
    oep_100_a: float
    oep_100_b: float
    delta_oep_100: float
    oep_250_a: float
    oep_250_b: float
    delta_oep_250: float
    aep_100_a: float
    aep_100_b: float
    delta_aep_100: float
    aep_250_a: float
    aep_250_b: float
    delta_aep_250: float
    tvar_250_a: float
    tvar_250_b: float
    delta_tvar_250: float


class PortfolioDeltaSummary(CamelModel):
    programme_count_a: int
    programme_count_b: int
    layer_count_a: int
    layer_count_b: int
    delta_net_premium_m: float
    delta_gross_premium_m: float
    delta_expected_loss_m: float
    delta_expected_profit_m: float
    delta_mean_roc_pct: float
    delta_no_event_roc_pct: float
    delta_break_even_prob_pct: float
    delta_return_on_tvar_pct: float
    delta_var_250_m: float
    delta_tvar_250_m: float
    delta_oep_100_m: float
    delta_oep_250_m: float
    delta_aep_100_m: float
    delta_aep_250_m: float


class PortfolioCompareResponse(CamelModel):
    currency: str
    portfolio_a: PortfolioRollupResponse
    portfolio_b: PortfolioRollupResponse
    programme_count_a: int
    programme_count_b: int
    delta: PortfolioDeltaSummary
    ep_deltas: list[EpDeltaPoint]
    region_deltas: list[EpSplitDeltaRow]
    peril_deltas: list[EpSplitDeltaRow]
    region_peril_deltas: list[EpSplitDeltaRow]
    manifest: RunManifest


class DeterministicLossRow(CamelModel):
    loss_id: str
    event_name: str
    occurrence_datetime: str
    region_peril_key: str
    # $M units: cap at $1tn ground-up for a single occurrence.
    ground_up_loss: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    currency: str = "USD"
    source_type: LossSourceType = LossSourceType.MANUAL
    source_ref: str | None = None


class DeterministicRunRequest(CamelModel):
    programme_id: str
    view: ViewOfRisk = ViewOfRisk.UNADJUSTED
    hours_clause: int = Field(default=72, ge=0, le=8760)
    losses: list[DeterministicLossRow] = Field(max_length=10_000)


class LayerStateSnapshot(CamelModel):
    remaining_agg_limit: float
    agg_deductible_eroded: float
    reinstatements_used: float
    reinstatements_remaining: float | None = None
    exhausted: bool


class DeterministicStepResult(CamelModel):
    loss_id: str
    event_name: str
    occurrence_datetime: str
    region_peril_key: str
    ground_up_loss: float
    subject_loss: float
    loss_to_layer: float
    ceded_loss: float
    rip_due: float
    net_retained: float
    state_before: LayerStateSnapshot
    state_after: LayerStateSnapshot


class DeterministicLayerStatement(CamelModel):
    layer_id: str
    layer_name: str
    layer_type: NodeType
    total_subject_loss: float
    total_ceded_loss: float
    total_rip_due: float
    steps: list[DeterministicStepResult]


class DeterministicRunResponse(CamelModel):
    programme_id: str
    view: ViewOfRisk
    currency: str
    hours_clause: int
    total_ground_up: float
    total_ceded: float
    total_rip_due: float
    total_net_retained: float
    # Layers counted in the totals. 0 with statements present: no layer is linked to pricing.
    layers_in_total: int | None = None
    layer_statements: list[DeterministicLayerStatement]
    manifest: RunManifest
