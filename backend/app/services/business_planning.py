"""Business Planning service — point-in-time book snapshot, renewal roll-forward,
bulk market cohort assumptions, per-deal & per-layer overrides, hypothetical new deals,
and full Rust-kernel pro-forma evaluation (usable in Compare & Optimizer).
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from contextvars import ContextVar
from datetime import date, datetime
from typing import Any, Callable, Literal

import numpy as np
from pydantic import Field

from app.db.database import get_session
from app.db.models import BusinessPlanRecord
from app.engine.pricing_link import cascade_participation
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_portfolio_rollup
from app.services.calc_cache import mark_results_stale
from app.services.calc_dispatch import dispatch_portfolio_comparison
from app.services.currency import book_currency, fx_rate, programme_currency, shown_currency
from app.services.fund_assumptions import rollup_rate_kwargs
from app.models.common import CamelModel
from app.models.domain import MAX_BROKERAGE_PCT, PortfolioCompareResponse, ProgrammeDeal
from app.models.enums import (
    ContractDirection,
    InstrumentType,
    NodeType,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
    is_hedge_direction,
)
from app.models.phase1 import ContractCreate, ContractFull, ContractLayerSpec
from app.services.contracts import (
    ContractStore,
    _LAYER_TYPES,
    _default_graph_for_contract,
    contract_to_programme_deal,
    smart_label,
)
from app.services.node_labels import node_terms
from app.services.our_share import (
    layer_hundred,
    layer_our_amount,
    layer_share,
    programme_our_amount,
    state_layer_line,
    tranche_node,
)
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.portfolio_snapshot import PortfolioUnlResolver

PlanDisposition = Literal["CARRYOVER", "RENEWED", "NON_RENEWED", "PIPELINE", "NEW_DEAL"]


class MarketCohortRule(CamelModel):
    rule_id: str = Field(default_factory=lambda: f"rule-{uuid.uuid4().hex[:6]}")
    label: str = ""
    renewal_period: str = "ALL"
    region: str = "ALL"
    peril: str = "ALL"
    direction: Literal["ASSUMED", "HEDGE", "ALL"] = "ASSUMED"
    rate_change_pct: float = Field(default=0.0, ge=-95.0, le=500.0, allow_inf_nan=False)
    exposure_growth_pct: float = Field(default=0.0, ge=-90.0, le=500.0, allow_inf_nan=False)
    line_scale_factor: float = Field(default=1.0, ge=0.0, le=10.0, allow_inf_nan=False)
    attachment_shift_pct: float = Field(default=0.0, ge=-95.0, le=500.0, allow_inf_nan=False)


class LayerPlanOverride(CamelModel):
    node_id: str
    excluded: bool = False
    attachment: float | None = Field(default=None, ge=0.0, le=1_000_000.0, allow_inf_nan=False)
    limit: float | None = Field(default=None, gt=0.0, le=1_000_000.0, allow_inf_nan=False)
    rol_pct: float | None = Field(default=None, ge=0.0, le=500.0, allow_inf_nan=False)
    placed_share: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)


class DealPlanOverride(CamelModel):
    programme_id: str
    non_renew: bool = False
    rate_change_pct: float | None = Field(default=None, ge=-95.0, le=500.0, allow_inf_nan=False)
    exposure_growth_pct: float | None = Field(default=None, ge=-90.0, le=500.0, allow_inf_nan=False)
    line_scale_factor: float | None = Field(default=None, ge=0.0, le=10.0, allow_inf_nan=False)
    target_signed_line: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    layer_overrides: list[LayerPlanOverride] = []


class HypotheticalLayerSpec(CamelModel):
    layer_code: str = "L1"
    name: str = ""
    layer_type: Literal["OCC_XL", "AGG_XL", "ILW_OPTION"] = "OCC_XL"
    attachment: float = Field(default=50.0, ge=0.0, le=1_000_000.0, allow_inf_nan=False)
    limit: float = Field(default=25.0, gt=0.0, le=1_000_000.0, allow_inf_nan=False)
    rol_pct: float = Field(default=18.0, ge=0.0, le=500.0, allow_inf_nan=False)
    reinstatements: float = Field(default=1.0, ge=0.0, le=20.0, allow_inf_nan=False)


class HypotheticalPlanDeal(CamelModel):
    deal_id: str = Field(default_factory=lambda: f"plan-deal-{uuid.uuid4().hex[:6]}")
    cedent_name: str
    programme_name: str
    direction: Literal["ASSUMED", "EXTERNAL_RETRO"] = "ASSUMED"
    structure: Literal["OCC_XL", "AGG_XL", "ILW"] = "OCC_XL"
    renewal_period: str = "J28"
    office: str = "BDA"
    region_perils: list[str] = ["US-FL-WS"]
    signed_line: float = Field(default=0.10, ge=0.0, le=1.0, allow_inf_nan=False)
    # Contract brokerage rate for the planned deal. Left out, it takes the same default a new
    # contract gets, so a planned deal and the same deal booked as a contract price alike.
    brokerage_pct: float | None = Field(default=None, ge=0.0, le=MAX_BROKERAGE_PCT, allow_inf_nan=False)
    layers: list[HypotheticalLayerSpec] = []


class BusinessPlanSpec(CamelModel):
    snapshot_date: str = "2027-01-15"
    target_date: str = "2028-01-15"
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    baseline_capital_m: float = Field(default=450.0, gt=0.0, le=1_000_000.0, allow_inf_nan=False)
    target_capital_m: float = Field(default=450.0, gt=0.0, le=1_000_000.0, allow_inf_nan=False)
    include_hedges: bool = True
    include_pipeline: bool = False
    apply_rules_to_carryover: bool = False
    cohort_rules: list[MarketCohortRule] = []
    deal_overrides: list[DealPlanOverride] = []
    hypothetical_deals: list[HypotheticalPlanDeal] = []


class BusinessPlanWrite(CamelModel):
    name: str
    description: str = ""
    spec: BusinessPlanSpec


class BusinessPlanOut(CamelModel):
    plan_id: str
    name: str
    description: str
    spec: BusinessPlanSpec
    content_hash: str
    created_at: datetime
    updated_at: datetime


class BusinessPlanSummary(CamelModel):
    plan_id: str
    name: str
    description: str
    snapshot_date: str
    target_date: str
    view: ViewOfRisk
    target_capital_m: float
    cohort_rule_count: int
    deal_override_count: int
    hypothetical_deal_count: int
    updated_at: datetime


class ProjectedLayerRow(CamelModel):
    node_id: str
    layer_code: str
    layer_name: str
    layer_type: str
    excluded: bool
    baseline_attachment_m: float | None
    projected_attachment_m: float | None
    baseline_limit_1x_m: float
    projected_limit_1x_m: float
    baseline_rol_pct: float
    projected_rol_pct: float
    baseline_share: float
    projected_share: float
    baseline_our_premium_m: float
    projected_our_premium_m: float


class ProjectedDealRow(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    direction: str
    is_hedge: bool
    structure: str
    status: str
    renewal_period: str
    projected_renewal_period: str
    region_perils: list[str]
    inception_date: str
    expiry_date: str
    projected_inception_date: str
    projected_expiry_date: str
    renewal_cycles: int
    disposition: PlanDisposition
    matched_rules: list[str]
    effective_rate_change_pct: float
    effective_exposure_growth_pct: float
    baseline_signed_line: float
    projected_signed_line: float
    baseline_our_limit_m: float
    projected_our_limit_m: float
    baseline_our_premium_m: float
    projected_our_premium_m: float
    baseline_rol_pct: float
    projected_rol_pct: float
    layers: list[ProjectedLayerRow]
    # Currency of the amounts on this row: the plan currency, the same as the totals.
    currency: str = "USD"
    # The deal's own currency. The layer rows and the terms typed in a plan are in it.
    deal_currency: str = "USD"


class BusinessPlanCounts(CamelModel):
    snapshot_deals: int
    carryover_deals: int
    renewed_deals: int
    non_renewed_deals: int
    pipeline_deals: int
    hypothetical_deals: int
    proforma_deals: int


class BusinessPlanEvaluateResponse(CamelModel):
    spec: BusinessPlanSpec
    counts: BusinessPlanCounts
    deals: list[ProjectedDealRow]
    comparison: PortfolioCompareResponse


_RENEWAL_YEAR_RE = re.compile(r"^([A-Za-z]+)(\d{2})$")


def _parse_iso_date(raw: str | None, fallback_year: int, is_end: bool = False) -> date:
    text = (raw or "").strip()
    if text:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    return date(fallback_year, 12, 31) if is_end else date(fallback_year, 1, 1)


def _add_years(d: date, years: int) -> date:
    if years == 0:
        return d
    target_year = d.year + years
    try:
        return d.replace(year=target_year)
    except ValueError:
        # Feb 29 -> Feb 28 in non-leap years
        return d.replace(year=target_year, day=28)


def _roll_renewal_period(period: str, cycles: int) -> str:
    if cycles <= 0 or not period:
        return period
    m = _RENEWAL_YEAR_RE.match(period.strip())
    if not m:
        return period
    prefix, yy = m.group(1), int(m.group(2))
    return f"{prefix}{(yy + cycles) % 100:02d}"


def _rule_matches_deal(rule: MarketCohortRule, deal: ProgrammeDeal) -> bool:
    is_hedge = is_hedge_direction(deal.direction)
    if rule.direction == "ASSUMED" and is_hedge:
        return False
    if rule.direction == "HEDGE" and not is_hedge:
        return False

    rp_filter = (rule.renewal_period or "ALL").strip().upper()
    if rp_filter and rp_filter != "ALL":
        deal_rp = (deal.renewal_period or "").strip().upper()
        # Allow matching exact ("J27") or season prefix ("J" for Jan, "A" for Apr, "M"/"JJ" for Mid-year)
        if deal_rp != rp_filter and not deal_rp.startswith(rp_filter):
            return False

    reg_filter = (rule.region or "ALL").strip().upper()
    if reg_filter and reg_filter != "ALL":
        if not any(rp.upper().startswith(reg_filter) for rp in deal.region_perils):
            return False

    peril_filter = (rule.peril or "ALL").strip().upper()
    if peril_filter and peril_filter != "ALL":
        if not any(rp.upper().endswith(f"-{peril_filter}") or rp.upper() == peril_filter for rp in deal.region_perils):
            return False

    return True


def _opt_float(val: Any) -> float | None:
    if val is None or (isinstance(val, str) and val.strip() == ""):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _layer_param_keys(node_type: NodeType) -> tuple[str | None, str | None]:
    return _LAYER_TYPES.get(node_type, (None, None))


def _scale_tranche_lines(base_deal: ProgrammeDeal, node: Any, scale: float) -> None:
    """Put each tranche of a tower at its own line in use times the plan's scale."""
    tranches = []
    for tranche in node.params.get("layers") or []:
        line = layer_share(base_deal, tranche_node(node, tranche))[0] if isinstance(tranche, dict) else None
        tranches.append(tranche if line is None else {**tranche, "placedShare": min(1.0, max(0.0, line * scale))})
    node.params = {**node.params, "layers": tranches}


def _project_existing_deal(
    base_deal: ProgrammeDeal,
    *,
    snapshot_dt: date,
    target_dt: date,
    is_pipeline: bool,
    spec: BusinessPlanSpec,
    override: DealPlanOverride | None,
) -> tuple[ProgrammeDeal | None, ProjectedDealRow]:
    inc_dt = _parse_iso_date(base_deal.inception_date, base_deal.treaty_year, is_end=False)
    exp_dt = _parse_iso_date(base_deal.expiry_date, base_deal.treaty_year, is_end=True)

    cycles = 0
    proj_inc = inc_dt
    proj_exp = exp_dt
    if exp_dt < target_dt:
        while proj_exp < target_dt and cycles < 20:
            cycles += 1
            proj_inc = _add_years(inc_dt, cycles)
            proj_exp = _add_years(exp_dt, cycles)

    if override and override.non_renew:
        disposition: PlanDisposition = "NON_RENEWED"
    elif is_pipeline:
        disposition = "PIPELINE"
    elif cycles > 0:
        disposition = "RENEWED"
    else:
        disposition = "CARRYOVER"

    apply_cohort = disposition in ("RENEWED", "PIPELINE") or (
        disposition == "CARRYOVER" and spec.apply_rules_to_carryover
    )

    rate_mult = 1.0
    exp_mult = 1.0
    line_mult = 1.0
    att_mult = 1.0
    matched_labels: list[str] = []

    if apply_cohort:
        for rule in spec.cohort_rules:
            if _rule_matches_deal(rule, base_deal):
                rate_mult *= 1.0 + rule.rate_change_pct / 100.0
                exp_mult *= 1.0 + rule.exposure_growth_pct / 100.0
                line_mult *= rule.line_scale_factor
                att_mult *= 1.0 + rule.attachment_shift_pct / 100.0
                matched_labels.append(rule.label or f"{rule.region}/{rule.peril} ({rule.rate_change_pct:+.1f}%)")

    eff_rate_pct = (rate_mult - 1.0) * 100.0
    eff_exp_pct = (exp_mult - 1.0) * 100.0
    eff_line_scale = line_mult

    if override is not None:
        if override.rate_change_pct is not None:
            eff_rate_pct = override.rate_change_pct
        if override.exposure_growth_pct is not None:
            eff_exp_pct = override.exposure_growth_pct
        if override.line_scale_factor is not None:
            eff_line_scale = override.line_scale_factor

    # A planned deal in the pipeline uses its signed line only, like a bound one.
    is_open = is_pipeline and base_deal.status != ProgrammeStatus.PLANNED
    base_signed = float((layer_share(base_deal)[0] if is_pipeline else base_deal.signed_line) or 0.0)

    if override is not None and override.target_signed_line is not None:
        proj_deal_signed = min(1.0, max(0.0, float(override.target_signed_line)))
    else:
        proj_deal_signed = min(1.0, max(0.0, base_signed * eff_line_scale))

    layer_ov_map = {lo.node_id: lo for lo in (override.layer_overrides if override else [])}
    projected = copy.deepcopy(base_deal)
    projected.treaty_year = base_deal.treaty_year + cycles
    projected.renewal_period = _roll_renewal_period(base_deal.renewal_period, cycles)
    projected.inception_date = proj_inc.isoformat()
    projected.expiry_date = proj_exp.isoformat()
    projected.signed_line = proj_deal_signed
    projected.contract_signed_line = proj_deal_signed
    if is_pipeline:
        projected.status = ProgrammeStatus.PLANNED

    # Scale source outgoing edges when exposure growth is non-zero so ground-up YELT events
    # re-evaluate through OccXL / AggXL attachment & exhaustion in the Rust kernel.
    exp_factor = max(0.0, 1.0 + eff_exp_pct / 100.0)
    if abs(exp_factor - 1.0) > 1e-9:
        source_ids = {
            n.node_id
            for n in projected.graph.nodes
            if n.node_type in (NodeType.LOSS_SOURCE, NodeType.INDUSTRY_INDEX_SOURCE)
        }
        for edge in projected.graph.edges:
            if edge.source in source_ids:
                edge.weight = float(edge.weight) * exp_factor

    layer_rows: list[ProjectedLayerRow] = []
    excluded_layer_ids: set[str] = set()

    base_our_limit = 0.0
    proj_our_limit = 0.0
    base_our_prem = 0.0
    proj_our_prem = 0.0

    from app.services.layer_bind import layer_counts_in_bound_totals

    # Skip canvas layers that only feed another programme's Pricing Output (`H-12.4`).
    foreign_feeders: set[str] = set()
    own_priced: set[str] = set()
    nodes_by_id = {n.node_id: n for n in projected.graph.nodes}
    for px in projected.graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        cid = str(px.params.get("contractId") or "").strip()
        lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
        if cid == base_deal.programme_id and lid:
            own_priced.add(lid)
        elif cid and cid != base_deal.programme_id:
            for e in projected.graph.edges:
                if e.target == px.node_id and e.source in nodes_by_id and nodes_by_id[e.source].node_type in _LAYER_TYPES:
                    foreign_feeders.add(e.source)
    foreign_feeders -= own_priced

    for idx, node in enumerate(projected.graph.nodes):
        if node.node_type not in _LAYER_TYPES:
            continue
        if node.node_id in foreign_feeders:
            continue
        if not layer_counts_in_bound_totals(base_deal.status, node.params or {}):
            continue
        lim_key, att_key = _layer_param_keys(node.node_type)
        p = dict(node.params)
        # A tower or a surplus has no single limit field: its own 100% figures, not the whole deal's.
        own_limit, own_premium = layer_hundred(node) if lim_key is None else (None, None)
        b_lim = _opt_float(p.get(lim_key)) if lim_key else own_limit
        b_lim_val = b_lim if b_lim is not None else float(base_deal.limit)
        b_att = _opt_float(p.get(att_key)) if att_key else None
        b_prem_1x = own_premium if own_premium is not None else _opt_float(p.get("depositPremium"))
        if b_prem_1x is None:
            b_prem_1x = float(base_deal.deposit_premium)
        b_rol_pct = (b_prem_1x / b_lim_val * 100.0) if b_lim_val > 1e-9 else 0.0
        # The baseline line follows the one share rule, so the plan starts from the line every
        # other screen shows for this deal.
        is_tower = node.node_type == NodeType.CASCADING_TOWER
        b_share = _opt_float(p.get("placedShare")) if is_tower else layer_share(base_deal, node)[0]
        b_share_val = b_share if b_share is not None else base_signed
        # Share of the premium. It differs from the share of the limit only on an open tower
        # whose tranches have different lines.
        b_prem_share = b_share_val
        if is_tower and is_open:
            b_share_val, prem_100, prem_ours, _, _ = cascade_participation(node, base_signed, base_deal)
            b_prem_share = prem_ours / prem_100 if prem_100 > 1e-9 else b_share_val

        lo = layer_ov_map.get(node.node_id)
        is_excluded = disposition == "NON_RENEWED" or bool(lo and lo.excluded)

        p_att = b_att
        if b_att is not None:
            p_att = round(b_att * att_mult, 4)
        if lo and lo.attachment is not None and att_key:
            p_att = float(lo.attachment)

        p_lim_val = float(lo.limit) if (lo and lo.limit is not None) else b_lim_val

        if lo and lo.rol_pct is not None:
            p_rol_pct = float(lo.rol_pct)
        else:
            p_rol_pct = max(0.0, b_rol_pct * (1.0 + eff_rate_pct / 100.0))

        p_prem_1x = round(p_lim_val * (p_rol_pct / 100.0), 6) if p_lim_val > 0 else round(b_prem_1x * (1.0 + eff_rate_pct / 100.0), 6)

        stated_line = bool(lo and lo.placed_share is not None) or bool(override and override.target_signed_line is not None)
        if is_excluded:
            p_share_val = 0.0
        elif lo and lo.placed_share is not None:
            p_share_val = min(1.0, max(0.0, float(lo.placed_share)))
        elif override and override.target_signed_line is not None:
            p_share_val = proj_deal_signed
        else:
            p_share_val = min(1.0, max(0.0, b_share_val * eff_line_scale))
        p_prem_share = p_share_val

        if lim_key and p_lim_val is not None:
            p[lim_key] = p_lim_val
        if att_key and p_att is not None:
            p[att_key] = p_att
        # An ILW pays between trigger and exhaustion. A plan that moves the
        # trigger keeps the same width so exhaustion stays above the trigger.
        if node.node_type == NodeType.ILW_OPTION and p_att is not None:
            exh = _opt_float(p.get("exhaustion"))
            if exh is not None and b_att is not None:
                p["exhaustion"] = round(p_att + max(0.0, exh - b_att), 4)
        p["depositPremium"] = p_prem_1x
        p["placedShare"] = p_share_val
        node.params = p
        # The loss of a tower is priced tranche by tranche, so the line must be on each of them.
        # A bound or planned tower whose line the plan does not change stays as stored.
        if is_tower and not is_excluded:
            if stated_line:
                state_layer_line(node, p_share_val)
            elif is_open or eff_line_scale != 1.0:
                _scale_tranche_lines(base_deal, node, eff_line_scale)
            p = node.params
            if is_open and not stated_line:
                p_share_val, prem_100, prem_ours, _, _ = cascade_participation(node, p_share_val)
                p_prem_share = prem_ours / prem_100 if prem_100 > 1e-9 else p_share_val
                p["placedShare"] = p_share_val
        node.label = smart_label(node.node_type, p, str(p.get("labelName") or node.label))

        if is_excluded:
            excluded_layer_ids.add(node.node_id)

        b_our_l = b_lim_val * b_share_val
        p_our_l = 0.0 if is_excluded else (p_lim_val * p_share_val)
        b_our_p = b_prem_1x * b_prem_share
        p_our_p = 0.0 if is_excluded else (p_prem_1x * p_prem_share)

        base_our_limit += b_our_l
        proj_our_limit += p_our_l
        base_our_prem += b_our_p
        proj_our_prem += p_our_p

        layer_rows.append(
            ProjectedLayerRow(
                node_id=node.node_id,
                layer_code=str(p.get("layerCode") or f"L{idx + 1}"),
                layer_name=str(p.get("labelName") or node.label),
                layer_type=node.node_type.value,
                excluded=is_excluded,
                baseline_attachment_m=round(b_att, 4) if b_att is not None else None,
                projected_attachment_m=round(p_att, 4) if p_att is not None else None,
                baseline_limit_1x_m=round(b_lim_val, 4),
                projected_limit_1x_m=round(p_lim_val, 4),
                baseline_rol_pct=round(b_rol_pct, 4),
                projected_rol_pct=round(p_rol_pct, 4),
                baseline_share=round(b_share_val, 4),
                projected_share=round(p_share_val, 4),
                baseline_our_premium_m=round(b_our_p, 4),
                projected_our_premium_m=round(p_our_p, 4),
            )
        )

    if excluded_layer_ids:
        # Disconnect excluded layers so they contribute 0 loss, 0 RIP, and 0 capital in rollup & optimizer
        drop_px = {
            n.node_id
            for n in projected.graph.nodes
            if n.node_type == NodeType.PRICING_OUTPUT
            and str(n.params.get("layerNodeId") or n.params.get("layerId") or "") in excluded_layer_ids
        }
        remove_ids = excluded_layer_ids | drop_px
        projected.graph.nodes = [n for n in projected.graph.nodes if n.node_id not in remove_ids]
        projected.graph.edges = [
            e for e in projected.graph.edges if e.source not in remove_ids and e.target not in remove_ids
        ]

    active_layers = [lr for lr in layer_rows if not lr.excluded]
    if disposition == "NON_RENEWED" or (layer_rows and not active_layers):
        projected_out: ProgrammeDeal | None = None
        if disposition != "NON_RENEWED":
            disposition = "NON_RENEWED"
    else:
        avg_share = (
            sum(lr.projected_share for lr in active_layers) / len(active_layers)
            if active_layers
            else proj_deal_signed
        )
        proj_lim_1x = sum(lr.projected_limit_1x_m for lr in active_layers)
        proj_prem_1x = sum(
            (lr.projected_our_premium_m / lr.projected_share)
            if lr.projected_share > 1e-6
            else (lr.projected_limit_1x_m * lr.projected_rol_pct / 100.0)
            for lr in active_layers
        )
        projected.signed_line = round(avg_share, 6)
        # Keep ProgrammeDeal.limit & deposit_premium on 100% treaty basis (collateral_required stays signed share)
        projected.limit = round(proj_lim_1x if active_layers else proj_our_limit, 6)
        projected.deposit_premium = round(proj_prem_1x if active_layers else proj_our_prem, 6)
        projected.rol = round(proj_prem_1x / proj_lim_1x, 6) if proj_lim_1x > 1e-9 else (round(proj_our_prem / proj_our_limit, 6) if proj_our_limit > 1e-9 else 0.0)
        projected.collateral_required = round(
            proj_our_prem if projected.is_hedge else max(0.0, proj_our_limit - proj_our_prem),
            6,
        )
        projected.graph.content_hash = canonical_hash(
            {
                "nodes": [n.model_dump() for n in projected.graph.nodes],
                "edges": [e.model_dump() for e in projected.graph.edges],
            }
        )
        projected_out = projected

    if is_open and layer_rows:
        # Same average as the projected line, so a deal the plan does not change shows one line.
        base_signed = sum(lr.baseline_share for lr in layer_rows) / len(layer_rows)
    b_rol_deal = (base_our_prem / base_our_limit * 100.0) if base_our_limit > 1e-9 else float(base_deal.rol * 100.0)
    p_rol_deal = (proj_our_prem / proj_our_limit * 100.0) if proj_our_limit > 1e-9 else 0.0

    row = ProjectedDealRow(
        programme_id=base_deal.programme_id,
        cedent_name=base_deal.cedent_name,
        programme_name=base_deal.programme_name,
        direction=base_deal.direction.value if hasattr(base_deal.direction, "value") else str(base_deal.direction),
        is_hedge=bool(base_deal.is_hedge),
        structure=base_deal.structure.value if hasattr(base_deal.structure, "value") else str(base_deal.structure),
        status=base_deal.status.value if hasattr(base_deal.status, "value") else str(base_deal.status),
        renewal_period=base_deal.renewal_period,
        projected_renewal_period=projected.renewal_period,
        region_perils=list(base_deal.region_perils),
        inception_date=inc_dt.isoformat(),
        expiry_date=exp_dt.isoformat(),
        projected_inception_date=proj_inc.isoformat(),
        projected_expiry_date=proj_exp.isoformat(),
        renewal_cycles=cycles,
        disposition=disposition,
        matched_rules=matched_labels,
        effective_rate_change_pct=round(eff_rate_pct, 3),
        effective_exposure_growth_pct=round(eff_exp_pct, 3),
        baseline_signed_line=round(base_signed, 4),
        projected_signed_line=0.0 if projected_out is None else round(projected.signed_line, 4),
        baseline_our_limit_m=round(base_our_limit, 4),
        projected_our_limit_m=0.0 if projected_out is None else round(proj_our_limit, 4),
        baseline_our_premium_m=round(base_our_prem, 4),
        projected_our_premium_m=0.0 if projected_out is None else round(proj_our_prem, 4),
        baseline_rol_pct=round(b_rol_deal, 3),
        projected_rol_pct=0.0 if projected_out is None else round(p_rol_deal, 3),
        layers=layer_rows,
        currency=programme_currency(base_deal),
        deal_currency=programme_currency(base_deal),
    )
    return projected_out, row


def _build_hypothetical_deal(
    h: HypotheticalPlanDeal,
    *,
    target_dt: date,
    base_sim_id: str,
    ind_sim_id: str,
    all_contracts: list[ContractFull],
) -> tuple[ProgrammeDeal, ProjectedDealRow]:
    prog_id = h.deal_id.strip() or f"plan-deal-{uuid.uuid4().hex[:6]}"
    is_ilw = h.structure == "ILW"
    direction = ContractDirection.EXTERNAL_RETRO if h.direction == "EXTERNAL_RETRO" else ContractDirection.ASSUMED
    structure = (
        StructureType.ILW
        if is_ilw
        else (StructureType.AGG_XL if h.structure == "AGG_XL" else StructureType.OCC_XL)
    )
    instrument = InstrumentType.INDUSTRY_INDEX if is_ilw else InstrumentType.UNL
    sim_id = ind_sim_id if is_ilw else base_sim_id

    raw_layers = h.layers or [
        HypotheticalLayerSpec(
            layer_code="L1",
            name=h.programme_name,
            layer_type="ILW_OPTION" if is_ilw else ("AGG_XL" if h.structure == "AGG_XL" else "OCC_XL"),
            attachment=40.0 if is_ilw else 50.0,
            limit=25.0,
            rol_pct=18.0,
            reinstatements=0.0 if is_ilw or h.structure == "AGG_XL" else 1.0,
        )
    ]

    layer_specs: list[ContractLayerSpec] = []
    layer_rows: list[ProjectedLayerRow] = []
    total_our_limit = 0.0
    total_our_prem = 0.0
    total_limit_100 = 0.0
    total_prem_100 = 0.0

    for idx, lyr in enumerate(raw_layers):
        ltype = "ILW_OPTION" if is_ilw else lyr.layer_type
        prem_1x = round(lyr.limit * (lyr.rol_pct / 100.0), 6)
        our_l = lyr.limit * h.signed_line
        our_p = prem_1x * h.signed_line
        total_our_limit += our_l
        total_our_prem += our_p
        total_limit_100 += float(lyr.limit)
        total_prem_100 += prem_1x
        node_id = f"lyr-{prog_id}" if idx == 0 else f"lyr-{prog_id}-{idx + 1}"
        lname = lyr.name.strip() or f"{lyr.layer_code or f'L{idx + 1}'} {h.programme_name}"

        layer_specs.append(
            ContractLayerSpec(
                layer_code=lyr.layer_code or f"L{idx + 1}",
                name=lname,
                layer_type=ltype,
                limit=lyr.limit,
                attachment=lyr.attachment,
                deposit_premium=prem_1x,
                rol=lyr.rol_pct / 100.0,
                reinstatements=int(round(lyr.reinstatements)),
                rip_rate=1.0,
                written_line=h.signed_line,
                signed_line=h.signed_line,
            )
        )
        layer_rows.append(
            ProjectedLayerRow(
                node_id=node_id,
                layer_code=lyr.layer_code or f"L{idx + 1}",
                layer_name=lname,
                layer_type=ltype,
                excluded=False,
                baseline_attachment_m=None,
                projected_attachment_m=round(lyr.attachment, 4),
                baseline_limit_1x_m=0.0,
                projected_limit_1x_m=round(lyr.limit, 4),
                baseline_rol_pct=0.0,
                projected_rol_pct=round(lyr.rol_pct, 4),
                baseline_share=0.0,
                projected_share=round(h.signed_line, 4),
                baseline_our_premium_m=0.0,
                projected_our_premium_m=round(our_p, 4),
            )
        )

    inc_iso = date(target_dt.year, 1, 1).isoformat()
    exp_iso = date(target_dt.year, 12, 31).isoformat()
    rps = [rp for rp in h.region_perils if rp.strip()] or ["US-FL-WS"]

    create_spec = ContractCreate(
        cedent_name=h.cedent_name.strip() or "Planned Cedent",
        programme_name=h.programme_name.strip() or "Planned Programme",
        treaty_year=target_dt.year,
        renewal_period=h.renewal_period.strip() or f"J{target_dt.year % 100:02d}",
        office=h.office.strip() or "BDA",
        status=ProgrammeStatus.PLANNED,
        direction=direction,
        structure=structure,
        instrument=instrument,
        inception_date=inc_iso,
        expiry_date=exp_iso,
        portfolio_snapshot_date=inc_iso if direction != ContractDirection.ASSUMED and not is_ilw else None,
        written_line=h.signed_line,
        signed_line=h.signed_line,
        limit=round(total_limit_100, 6),
        attachment=raw_layers[0].attachment,
        deposit_premium=round(total_prem_100, 6),
        sim_set_id=sim_id,
        region_perils=rps,
        layers=layer_specs,
        **({} if h.brokerage_pct is None else {"brokerage_pct": h.brokerage_pct}),
    )
    graph = _default_graph_for_contract(create_spec, prog_id, all_contracts=all_contracts)
    graph.content_hash = canonical_hash(
        {
            "nodes": [n.model_dump() for n in graph.nodes],
            "edges": [e.model_dump() for e in graph.edges],
        }
    )

    # ProgrammeDeal.limit and deposit_premium stay on the 100% treaty, the same basis as a
    # carried deal. Our share lives on signed_line and on the layer placedShare. Collateral
    # stays the signed amount.
    is_hedge = is_hedge_direction(direction)
    rol_val = (total_prem_100 / total_limit_100) if total_limit_100 > 1e-9 else 0.0
    collateral = total_our_prem if is_hedge else max(0.0, total_our_limit - total_our_prem)

    deal = ProgrammeDeal(
        programme_id=prog_id,
        cedent_name=create_spec.cedent_name,
        programme_name=create_spec.programme_name,
        treaty_year=target_dt.year,
        renewal_period=create_spec.renewal_period,
        office=create_spec.office,
        underwriter="Business Plan",
        broker="Planned",
        status=ProgrammeStatus.PLANNED,
        direction=direction,
        is_hedge=is_hedge,
        structure=structure,
        instrument=instrument,
        inception_date=inc_iso,
        expiry_date=exp_iso,
        portfolio_snapshot_date=create_spec.portfolio_snapshot_date,
        currency="USD",
        sim_set_id=sim_id,
        uplift_set={
            "upliftSetId": f"uplift-{prog_id}",
            "name": "Default Plan Uplift",
            "version": 1,
            "rules": [],
            "contentHash": "plan-default",
        },
        graph=graph,
        written_line=h.signed_line,
        signed_line=h.signed_line,
        estimated_signed_line=h.signed_line,
        deposit_premium=round(total_prem_100, 6),
        limit=round(total_limit_100, 6),
        rol=round(rol_val, 6),
        # Same brokerage rule as a booked contract: the planned layers carry no rate of their
        # own, so they price at this contract rate (the rule function gives 0 on a hedge).
        brokerage_pct=create_spec.brokerage_pct,
        collateral_required=round(collateral, 6),
        region_perils=rps,
        perils=sorted({rp.split("-")[-1] for rp in rps if "-" in rp}),
    )

    row = ProjectedDealRow(
        programme_id=prog_id,
        cedent_name=deal.cedent_name,
        programme_name=deal.programme_name,
        direction=direction.value,
        is_hedge=is_hedge,
        structure=structure.value,
        status=ProgrammeStatus.PLANNED.value,
        renewal_period=deal.renewal_period,
        projected_renewal_period=deal.renewal_period,
        region_perils=rps,
        inception_date=inc_iso,
        expiry_date=exp_iso,
        projected_inception_date=inc_iso,
        projected_expiry_date=exp_iso,
        renewal_cycles=0,
        disposition="NEW_DEAL",
        matched_rules=[],
        effective_rate_change_pct=0.0,
        effective_exposure_growth_pct=0.0,
        baseline_signed_line=0.0,
        projected_signed_line=round(h.signed_line, 4),
        baseline_our_limit_m=0.0,
        projected_our_limit_m=round(total_our_limit, 4),
        baseline_our_premium_m=0.0,
        projected_our_premium_m=round(total_our_prem, 4),
        baseline_rol_pct=0.0,
        projected_rol_pct=round(rol_val * 100.0, 3),
        layers=layer_rows,
    )
    return deal, row


def build_business_plan_portfolios(
    spec: BusinessPlanSpec,
    all_contracts: list[ContractFull],
    *,
    base_sim_id: str,
    ind_sim_id: str,
) -> tuple[list[ProgrammeDeal], list[ProgrammeDeal], list[ProjectedDealRow], BusinessPlanCounts, dict[str, ProgrammeDeal]]:
    """Build (baseline_snapshot_deals, projected_proforma_deals, audit_rows, counts, all_lookup)."""
    fallback_year = datetime.now().year
    snap_dt = _parse_iso_date(spec.snapshot_date, fallback_year, is_end=False)
    targ_dt = _parse_iso_date(spec.target_date, snap_dt.year + 1, is_end=False)

    all_deals_lookup: dict[str, ProgrammeDeal] = {
        c.programme_id: contract_to_programme_deal(c) for c in all_contracts
    }
    override_by_id = {ov.programme_id: ov for ov in spec.deal_overrides}

    snapshot_deals: list[ProgrammeDeal] = []
    proforma_deals: list[ProgrammeDeal] = []
    rows: list[ProjectedDealRow] = []

    in_force_statuses = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.EXPIRED}
    pipeline_statuses = {
        ProgrammeStatus.FIRM_ORDER,
        ProgrammeStatus.AUTHORIZED,
        ProgrammeStatus.QUOTED,
        ProgrammeStatus.PLANNED,
    }

    carryover_cnt = 0
    renewed_cnt = 0
    non_renewed_cnt = 0
    pipeline_cnt = 0

    for c in all_contracts:
        if not spec.include_hedges and is_hedge_direction(c.direction):
            continue
        inc_dt = _parse_iso_date(c.inception_date, c.treaty_year, is_end=False)
        exp_dt = _parse_iso_date(c.expiry_date, c.treaty_year, is_end=True)

        in_snapshot = (
            c.status in in_force_statuses
            and (c.status != ProgrammeStatus.EXPIRED or bool(c.inception_date or c.expiry_date))
            and inc_dt <= snap_dt <= exp_dt
        )
        in_pipeline = (
            not in_snapshot
            and spec.include_pipeline
            and c.status in pipeline_statuses
            and inc_dt <= targ_dt
        )

        if not in_snapshot and not in_pipeline:
            continue

        base_deal = all_deals_lookup[c.programme_id]
        if in_snapshot:
            snapshot_deals.append(base_deal)

        proj_deal, row = _project_existing_deal(
            base_deal,
            snapshot_dt=snap_dt,
            target_dt=targ_dt,
            is_pipeline=in_pipeline,
            spec=spec,
            override=override_by_id.get(c.programme_id),
        )
        rows.append(row)

        if row.disposition == "NON_RENEWED" or proj_deal is None:
            non_renewed_cnt += 1
        else:
            if row.disposition == "CARRYOVER":
                carryover_cnt += 1
            elif row.disposition == "RENEWED":
                renewed_cnt += 1
            elif row.disposition == "PIPELINE":
                pipeline_cnt += 1
            proforma_deals.append(proj_deal)

    hyp_cnt = 0
    for hyp in spec.hypothetical_deals:
        if not spec.include_hedges and hyp.direction == "EXTERNAL_RETRO":
            continue
        h_deal, h_row = _build_hypothetical_deal(
            hyp,
            target_dt=targ_dt,
            base_sim_id=base_sim_id,
            ind_sim_id=ind_sim_id,
            all_contracts=all_contracts,
        )
        proforma_deals.append(h_deal)
        all_deals_lookup[h_deal.programme_id] = h_deal
        rows.append(h_row)
        hyp_cnt += 1

    # Ensure projected lookup points self-linked pricing outputs to their projected graphs
    proforma_lookup = dict(all_deals_lookup)
    for d in proforma_deals:
        proforma_lookup[d.programme_id] = d

    counts = BusinessPlanCounts(
        snapshot_deals=len(snapshot_deals),
        carryover_deals=carryover_cnt,
        renewed_deals=renewed_cnt,
        non_renewed_deals=non_renewed_cnt,
        pipeline_deals=pipeline_cnt,
        hypothetical_deals=hyp_cnt,
        proforma_deals=len(proforma_deals),
    )
    return snapshot_deals, proforma_deals, rows, counts, proforma_lookup


def _deal_row_in(row: ProjectedDealRow, target: str) -> ProjectedDealRow:
    """The row with its deal-level amounts in `target`. Layer rows stay in the deal's currency."""
    rate = fx_rate(row.deal_currency, target)
    money = ("baseline_our_limit_m", "projected_our_limit_m", "baseline_our_premium_m", "projected_our_premium_m")
    return row.model_copy(
        update={"currency": target, **{name: round(getattr(row, name) * rate, 4) for name in money}}
    )


# (loss tables by sim set id, currency) a caller that prices several books has already worked
# out. The live-drift report sets it around its one plan run, so the plan stands on the same
# tables and in the same currency as the books it is compared with. Arguments given win.
_SHARED_BASIS: ContextVar[tuple[dict[str, YeltTable] | None, str | None]] = ContextVar(
    "business_plan_shared_basis", default=(None, None)
)


def evaluate_business_plan(
    spec: BusinessPlanSpec,
    *,
    all_contracts: list[ContractFull],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    base_sim_id: str,
    ind_sim_id: str,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    unl_snapshot_loader: Callable[[], tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    target_currency: str | None = None,
) -> BusinessPlanEvaluateResponse:
    """Price the plan against the snapshot book. Everything is stated in one plan currency.

    That is the currency the snapshot and the plan share, else the reporting currency.
    `target_currency` fixes it for a caller that compares more books.
    """
    shared_tables, shared_currency = _SHARED_BASIS.get()
    yelt_by_sim_id = yelt_by_sim_id if yelt_by_sim_id is not None else shared_tables
    target_currency = target_currency or shared_currency
    snapshot_deals, proforma_deals, rows, counts, proforma_lookup = build_business_plan_portfolios(
        spec,
        all_contracts,
        base_sim_id=base_sim_id,
        ind_sim_id=ind_sim_id,
    )

    target = target_currency or book_currency(
        (d.currency for d in [*snapshot_deals, *proforma_deals]), fallback=shown_currency(yelt.currency)
    )
    rows = [_deal_row_in(row, target) for row in rows]

    comparison = dispatch_portfolio_comparison(
        label_a=f"Pro-Forma ({spec.target_date})",
        programmes_a=proforma_deals,
        view_a=spec.view,
        total_capital_a=spec.target_capital_m,
        include_hedges_a=spec.include_hedges,
        label_b=f"Snapshot ({spec.snapshot_date})",
        programmes_b=snapshot_deals,
        view_b=spec.view,
        total_capital_b=spec.baseline_capital_m,
        include_hedges_b=spec.include_hedges,
        yelt=yelt,
        lineage=lineage,
        all_programmes=proforma_lookup,
        industry_yelt=ind_yelt,
        portfolio_unl_resolver=portfolio_unl_resolver,
        unl_snapshot_loader=unl_snapshot_loader,
        unl_yelt=yelt,
        yelt_by_sim_id=yelt_by_sim_id,
        target_currency=target,
    )

    return BusinessPlanEvaluateResponse(
        spec=spec,
        counts=counts,
        deals=rows,
        comparison=comparison,
    )


class BusinessPlanStore:
    """SQLAlchemy persistence for saved Business Plans."""

    def _to_out(self, rec: BusinessPlanRecord) -> BusinessPlanOut:
        spec_dict = json.loads(rec.spec_json or "{}")
        spec = BusinessPlanSpec.model_validate(spec_dict)
        return BusinessPlanOut(
            plan_id=rec.plan_id,
            name=rec.name,
            description=rec.description,
            spec=spec,
            content_hash=rec.content_hash,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    def _to_summary(self, rec: BusinessPlanRecord) -> BusinessPlanSummary:
        out = self._to_out(rec)
        return BusinessPlanSummary(
            plan_id=out.plan_id,
            name=out.name,
            description=out.description,
            snapshot_date=out.spec.snapshot_date,
            target_date=out.spec.target_date,
            view=out.spec.view,
            target_capital_m=out.spec.target_capital_m,
            cohort_rule_count=len(out.spec.cohort_rules),
            deal_override_count=len(out.spec.deal_overrides),
            hypothetical_deal_count=len(out.spec.hypothetical_deals),
            updated_at=out.updated_at,
        )

    def list_plans(self) -> list[BusinessPlanSummary]:
        with get_session() as db:
            recs = db.query(BusinessPlanRecord).order_by(BusinessPlanRecord.updated_at.desc()).all()
            return [self._to_summary(r) for r in recs]

    def get_plan(self, plan_id: str) -> BusinessPlanOut | None:
        with get_session() as db:
            rec = db.get(BusinessPlanRecord, plan_id)
            return self._to_out(rec) if rec else None

    def create_plan(self, payload: BusinessPlanWrite) -> BusinessPlanOut:
        plan_id = f"plan-{uuid.uuid4().hex[:8]}"
        spec_dump = payload.spec.model_dump(by_alias=True)
        spec_json = json.dumps(spec_dump)
        chash = canonical_hash({"name": payload.name.strip(), "spec": spec_dump})
        rec = BusinessPlanRecord(
            plan_id=plan_id,
            name=payload.name.strip() or "Untitled Business Plan",
            description=payload.description.strip(),
            snapshot_date=payload.spec.snapshot_date,
            target_date=payload.spec.target_date,
            view=payload.spec.view.value,
            baseline_capital_m=payload.spec.baseline_capital_m,
            target_capital_m=payload.spec.target_capital_m,
            spec_json=spec_json,
            content_hash=chash,
        )
        with get_session() as db:
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return self._to_out(rec)

    def update_plan(self, plan_id: str, payload: BusinessPlanWrite) -> BusinessPlanOut | None:
        spec_dump = payload.spec.model_dump(by_alias=True)
        spec_json = json.dumps(spec_dump)
        chash = canonical_hash({"name": payload.name.strip(), "spec": spec_dump})
        with get_session() as db:
            rec = db.get(BusinessPlanRecord, plan_id)
            if rec is None:
                return None
            rec.name = payload.name.strip() or rec.name
            rec.description = payload.description.strip()
            rec.snapshot_date = payload.spec.snapshot_date
            rec.target_date = payload.spec.target_date
            rec.view = payload.spec.view.value
            rec.baseline_capital_m = payload.spec.baseline_capital_m
            rec.target_capital_m = payload.spec.target_capital_m
            rec.spec_json = spec_json
            rec.content_hash = chash
            db.commit()
            mark_results_stale()  # a hedge in the book can be written on this plan
            db.refresh(rec)
            return self._to_out(rec)

    def delete_plan(self, plan_id: str) -> bool:
        with get_session() as db:
            rec = db.get(BusinessPlanRecord, plan_id)
            if rec is None:
                return False
            db.delete(rec)
            db.commit()
            mark_results_stale()
            return True


class PlanPortfolioKpiPack(CamelModel):
    label: str
    deal_count: int
    assumed_count: int = 0
    hedge_count: int = 0
    gross_premium_m: float
    net_premium_m: float
    expected_loss_m: float
    expected_loss_incomplete: bool = False
    expected_profit_m: float
    mean_roc_pct: float
    deployed_capital_m: float
    oep_100_m: float
    aep_100_m: float
    tvar_250_m: float


class PlanEpDriftPoint(CamelModel):
    return_period: float
    bound_aep: float
    pipeline_aep: float
    planned_aep: float
    bound_oep: float
    planned_oep: float


class PlanDealLayerRow(CamelModel):
    layer_id: str
    layer_name: str
    structure: str
    current_share_pct: float
    planned_share_pct: float
    our_limit_m: float
    planned_our_limit_m: float
    our_premium_m: float
    planned_our_premium_m: float
    drift_tag: str


class PlanDealDriftRow(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    current_status: str
    planned_disposition: str
    direction: str = "ASSUMED"
    is_hedge: bool = False
    current_signed_pct: float
    planned_signed_pct: float
    current_our_gwp_m: float
    planned_our_gwp_m: float
    delta_gwp_m: float
    current_our_limit_m: float = 0.0
    planned_our_limit_m: float = 0.0
    current_rol_pct: float
    planned_rol_pct: float
    drift_tag: str  # ON_TRACK | UNDER_LINE | OVER_LINE | PIPELINE_PENDING | HYPOTHETICAL_TARGET | UNPLANNED_BOUND
    layers: list[PlanDealLayerRow] = Field(default_factory=list)
    # Currency of every amount on this row and its layers: the same as the totals.
    currency: str = "USD"


class VarianceBridgeStep(CamelModel):
    step_id: str
    label: str
    detail: str
    assumed_count: int = 0
    hedge_count: int = 0
    gross_premium_m: float
    expected_loss_m: float
    expected_profit_m: float
    aep_100_m: float
    tvar_250_m: float


class VarianceBridge(CamelModel):
    explanation: str
    steps: list[VarianceBridgeStep] = Field(default_factory=list)


class BusinessPlanVarianceResponse(CamelModel):
    plan_id: str | None = None
    plan_name: str
    target_date: str
    gwp_achieved_pct: float
    profit_achieved_pct: float
    tvar_utilization_vs_plan_pct: float
    current_bound: PlanPortfolioKpiPack
    bound_plus_pipeline: PlanPortfolioKpiPack
    planned_target: PlanPortfolioKpiPack
    bridge: VarianceBridge
    ep_curve: list[PlanEpDriftPoint] = Field(default_factory=list)
    deal_rows: list[PlanDealDriftRow] = Field(default_factory=list)
    # Currency of every amount in this answer.
    currency: str = "USD"


_BRIDGE_FIELDS = ("gross_premium_m", "expected_loss_m", "expected_profit_m", "aep_100_m", "tvar_250_m")
_BOUND_STATUSES = frozenset({ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS})


def _direction_counts(deals: list[ProgrammeDeal]) -> tuple[int, int]:
    hedges = sum(1 for deal in deals if is_hedge_direction(deal.direction))
    return len(deals) - hedges, hedges


def _plan_direction_counts(rows: list[ProjectedDealRow]) -> tuple[int, int, int]:
    active = [row for row in rows if row.disposition != "NON_RENEWED"]
    hedges = sum(1 for row in active if row.is_hedge)
    return len(active), len(active) - hedges, hedges


def _signed_premium(value: float | None, hedge: bool) -> float:
    amount = float(value or 0.0)
    if hedge:
        amount = -abs(amount)
    return round(amount, 3)


def _programme_our_position(deal: ProgrammeDeal) -> tuple[float, float, float]:
    """Share (0–1), our limit, and signed our premium. Limit and premium use one share."""
    ours = programme_our_amount(deal)
    hedge = is_hedge_direction(deal.direction)
    if ours.share is not None:
        share = float(ours.share)
    else:
        shares = [
            float(layer_our_amount(deal, node).share)
            for node in deal.graph.nodes
            if node.node_type in _LAYER_TYPES and layer_our_amount(deal, node).share is not None
        ]
        share = (sum(shares) / len(shares)) if shares else float(deal.signed_line or 0.0)
    return share, round(float(ours.our_limit or 0.0), 3), _signed_premium(ours.our_premium, hedge)


def _drift_tag(
    *,
    is_bound: bool,
    has_plan: bool,
    current_share: float,
    planned_share: float,
) -> str:
    # A live programme that is not bound is still pipeline, even when the plan
    # leaves it out. Comparing its line with a zero plan share is not an over-line.
    if not is_bound:
        return "PIPELINE_PENDING"
    if is_bound and not has_plan:
        return "UNPLANNED_BOUND"
    if abs(current_share - planned_share) <= 0.005:
        return "ON_TRACK"
    if current_share < planned_share:
        return "UNDER_LINE"
    return "OVER_LINE"


def _layer_structure(node_type: Any, params: dict[str, Any] | None, fallback: str) -> str:
    terms = node_terms(node_type, params or {})
    kind = node_type.value if hasattr(node_type, "value") else str(node_type or fallback)
    if terms:
        return f"{kind} · {terms}"
    return kind or fallback


def build_variance_layers(deal: ProgrammeDeal | None, planned: ProjectedDealRow | None) -> list[PlanDealLayerRow]:
    """Layer rows on the one line rule (`our_share.layer_share`): the signed line when bound or planned,
    otherwise the signed line, else the estimated one, else the written one."""
    hedge = is_hedge_direction(deal.direction) if deal is not None else bool(planned and planned.is_hedge)
    is_bound = deal is not None and deal.status in _BOUND_STATUSES
    plan_layers = list(planned.layers) if planned is not None else []
    plan_by_id = {layer.node_id: layer for layer in plan_layers}
    seen: set[str] = set()
    rows: list[PlanDealLayerRow] = []

    def _append(
        layer_id: str,
        name: str,
        structure: str,
        current_share: float,
        current_limit: float,
        current_premium: float,
        plan_layer: ProjectedLayerRow | None,
    ) -> None:
        if plan_layer is None:
            planned_share = 0.0
            planned_limit = 0.0
            planned_premium = 0.0
        else:
            planned_share = 0.0 if plan_layer.excluded else float(plan_layer.projected_share)
            planned_limit = 0.0 if plan_layer.excluded else round(plan_layer.projected_limit_1x_m * planned_share, 3)
            planned_premium = _signed_premium(0.0 if plan_layer.excluded else plan_layer.projected_our_premium_m, hedge)
        rows.append(
            PlanDealLayerRow(
                layer_id=layer_id,
                layer_name=name,
                structure=structure,
                current_share_pct=round(current_share * 100.0, 2),
                planned_share_pct=round(planned_share * 100.0, 2),
                our_limit_m=round(current_limit, 3),
                planned_our_limit_m=planned_limit,
                our_premium_m=_signed_premium(current_premium, hedge),
                planned_our_premium_m=planned_premium,
                drift_tag=(
                    "HYPOTHETICAL_TARGET"
                    if deal is None
                    else _drift_tag(
                        is_bound=is_bound,
                        has_plan=planned is not None and plan_layer is not None and not plan_layer.excluded,
                        current_share=current_share,
                        planned_share=planned_share,
                    )
                ),
            )
        )

    if deal is not None:
        from app.services.layer_bind import layer_counts_in_bound_totals

        nodes_by_id = {n.node_id: n for n in deal.graph.nodes}
        foreign_feeders: set[str] = set()
        own_priced: set[str] = set()
        for px in deal.graph.nodes:
            if px.node_type != NodeType.PRICING_OUTPUT:
                continue
            cid = str(px.params.get("contractId") or "").strip()
            lid = str(px.params.get("layerNodeId") or px.params.get("layerId") or "").strip()
            if cid == deal.programme_id and lid:
                own_priced.add(lid)
            elif cid and cid != deal.programme_id:
                for e in deal.graph.edges:
                    if e.target == px.node_id and e.source in nodes_by_id and nodes_by_id[e.source].node_type in _LAYER_TYPES:
                        foreign_feeders.add(e.source)
        foreign_feeders -= own_priced

        for node in deal.graph.nodes:
            if node.node_type not in _LAYER_TYPES:
                continue
            if node.node_id in foreign_feeders:
                continue
            if not layer_counts_in_bound_totals(deal.status, node.params or {}):
                continue
            seen.add(node.node_id)
            ours = layer_our_amount(deal, node)
            _append(
                node.node_id,
                str(node.params.get("labelName") or node.label or node.node_id),
                _layer_structure(node.node_type, node.params, node.node_type.value),
                float(ours.share or 0.0),
                float(ours.our_limit or 0.0),
                float(ours.our_premium or 0.0),
                plan_by_id.get(node.node_id),
            )
    for plan_layer in plan_layers:
        if plan_layer.node_id in seen:
            continue
        attachment = plan_layer.projected_attachment_m
        structure = plan_layer.layer_type
        if attachment is not None:
            structure = f"{plan_layer.layer_type} · {plan_layer.projected_limit_1x_m:g}m xs {attachment:g}m"
        _append(
            plan_layer.node_id,
            plan_layer.layer_name or plan_layer.layer_code or plan_layer.node_id,
            structure,
            0.0,
            0.0,
            0.0,
            plan_layer,
        )
    return rows


def _layers_in(rows: list[PlanDealLayerRow], rate: float) -> list[PlanDealLayerRow]:
    """Layer rows with their amounts multiplied by one currency rate."""
    if abs(rate - 1.0) <= 1e-15:
        return rows
    money = ("our_limit_m", "planned_our_limit_m", "our_premium_m", "planned_our_premium_m")
    return [row.model_copy(update={name: round(getattr(row, name) * rate, 3) for name in money}) for row in rows]


def _pack_delta(after: PlanPortfolioKpiPack, before: PlanPortfolioKpiPack) -> dict[str, float]:
    return {field: round(float(getattr(after, field) - getattr(before, field)), 3) for field in _BRIDGE_FIELDS}


def _absorb(total: dict[str, float], *parts: dict[str, float]) -> dict[str, float]:
    """Make the last step close the rounded gap so the displayed bridge adds up."""
    if not parts:
        return dict(total)
    head = parts[:-1]
    tail = dict(parts[-1])
    for field in _BRIDGE_FIELDS:
        used = sum(part[field] for part in head)
        tail[field] = round(total[field] - used, 3)
    return tail


def _bridge_step(
    step_id: str,
    label: str,
    detail: str,
    delta: dict[str, float],
    *,
    assumed_count: int,
    hedge_count: int,
) -> VarianceBridgeStep:
    return VarianceBridgeStep(
        step_id=step_id,
        label=label,
        detail=detail,
        assumed_count=assumed_count,
        hedge_count=hedge_count,
        gross_premium_m=delta["gross_premium_m"],
        expected_loss_m=delta["expected_loss_m"],
        expected_profit_m=delta["expected_profit_m"],
        aep_100_m=delta["aep_100_m"],
        tvar_250_m=delta["tvar_250_m"],
    )


def explain_bound_to_pipeline(assumed: VarianceBridgeStep, hedges: VarianceBridgeStep) -> str:
    """Say why Bound + Pipeline can show a lighter tail than the bound book."""
    sentences: list[str] = []
    hedge_cuts_tail = hedges.hedge_count > 0 and (
        hedges.expected_loss_m < -0.005 or hedges.aep_100_m < -0.005 or hedges.tvar_250_m < -0.005
    )
    if hedge_cuts_tail:
        noun = "hedge recovers" if hedges.hedge_count == 1 else "hedges recover"
        sentences.append(
            f"Bound + Pipeline is lighter in the tail because {hedges.hedge_count} pipeline outwards {noun} "
            f"loss against the book. Expected annual loss moves {hedges.expected_loss_m:+.2f}m, "
            f"1-in-100 AEP {hedges.aep_100_m:+.2f}m, and 1-in-250 TVaR {hedges.tvar_250_m:+.2f}m. "
            "The portfolio rollup subtracts outwards recoveries from net loss. "
            "Hedge premium is a cost and stays out of GWP, so premium can rise while tail loss falls."
        )
    elif hedges.hedge_count:
        noun = "hedge is" if hedges.hedge_count == 1 else "hedges are"
        sentences.append(
            f"{hedges.hedge_count} pipeline outwards {noun} included. "
            f"On this view their expected-loss move is {hedges.expected_loss_m:+.2f}m and "
            f"1-in-100 AEP is {hedges.aep_100_m:+.2f}m."
        )
    if assumed.assumed_count:
        noun = "deal" if assumed.assumed_count == 1 else "deals"
        sentences.append(
            f"{assumed.assumed_count} assumed pipeline {noun} change GWP by {assumed.gross_premium_m:+.2f}m, "
            f"expected annual loss by {assumed.expected_loss_m:+.2f}m, and 1-in-100 AEP by {assumed.aep_100_m:+.2f}m."
        )
    if not sentences:
        return "Current Bound and Bound + Pipeline match on GWP, expected loss, and the tail."
    return " ".join(sentences)


def _release_rollup(rollup: Any) -> None:
    for attr in ("layer_allocations", "ep_by_region", "ep_by_peril", "ep_by_region_peril", "cdf_curve", "guidelines"):
        seq = getattr(rollup, attr, None)
        if isinstance(seq, list):
            seq.clear()


def evaluate_current_vs_planned_variance(
    *,
    plan_store: BusinessPlanStore,
    contract_store: ContractStore,
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    plan_id: str | None = None,
    total_capital_m: float = 450.0,
    view: ViewOfRisk = ViewOfRisk.ADJUSTED,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    base_sim_id: str | None = None,
    ind_sim_id: str | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    unl_snapshot_loader: Callable[[], tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]] | None = None,
) -> BusinessPlanVarianceResponse:
    """Compare Current Live Bound Book and Bound+Pipeline against a Target Business Plan."""
    plan_out: BusinessPlanOut | None = None
    if plan_id:
        plan_out = plan_store.get_plan(plan_id)
    if plan_out is None:
        plans = plan_store.list_plans()
        if plans:
            plan_out = plan_store.get_plan(plans[0].plan_id)

    if plan_out is not None:
        eff_spec = plan_out.spec
        eff_plan_id: str | None = plan_out.plan_id
        eff_plan_name = plan_out.name
    else:
        eff_spec = BusinessPlanSpec(
            snapshot_date="2027-01-01",
            target_date="2027-07-01",
            view=view,
            baseline_capital_m=total_capital_m,
            target_capital_m=total_capital_m,
            cohort_rules=[
                MarketCohortRule(
                    rule_id="default-rate-up",
                    label="Default +5% Renewal Rate Target",
                    rate_change_pct=5.0,
                    line_scale_factor=1.05,
                )
            ],
        )
        eff_plan_id = None
        eff_plan_name = "Indicative +5% Renewal Target Plan (Unsaved Default)"

    cap = float(eff_spec.target_capital_m or total_capital_m or 450.0)
    all_contracts = contract_store.list_contracts()
    sim_base = base_sim_id or yelt.sim_set_id
    ind_table = industry_yelt if industry_yelt is not None else yelt
    sim_ind = ind_sim_id or ind_table.sim_set_id
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    snapshot_deals, proforma_deals, _, _, _ = build_business_plan_portfolios(
        eff_spec,
        all_contracts,
        base_sim_id=sim_base,
        ind_sim_id=sim_ind,
    )
    # One currency for every book compared here: theirs when they share one, else the
    # reporting currency. Otherwise a GBP book would be subtracted from a USD plan.
    live_statuses = {*_BOUND_STATUSES, ProgrammeStatus.FIRM_ORDER, ProgrammeStatus.QUOTED}
    target = book_currency(
        (
            d.currency
            for d in [*snapshot_deals, *proforma_deals, *(x for x in all_deals.values() if x.status in live_statuses)]
        ),
        fallback=shown_currency(getattr(yelt, "currency", None)),
    )
    basis = _SHARED_BASIS.set((yelt_by_sim_id, target))
    try:
        plan_eval = evaluate_business_plan(
            eff_spec,
            all_contracts=all_contracts,
            yelt=yelt,
            ind_yelt=ind_table,
            lineage=LineageRegistry(persist=False),
            base_sim_id=sim_base,
            ind_sim_id=sim_ind,
            portfolio_unl_resolver=portfolio_unl_resolver,
            unl_snapshot_loader=unl_snapshot_loader,
        )
    finally:
        _SHARED_BASIS.reset(basis)

    pipe_statuses = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS, ProgrammeStatus.FIRM_ORDER, ProgrammeStatus.QUOTED}

    bound_deals = [all_deals[c.programme_id] for c in all_contracts if c.status in _BOUND_STATUSES]
    pipe_deals = [all_deals[c.programme_id] for c in all_contracts if c.status in pipe_statuses]
    bound_ids = {deal.programme_id for deal in bound_deals}
    pipe_only = [deal for deal in pipe_deals if deal.programme_id not in bound_ids]
    pipe_assumed = [deal for deal in pipe_only if not is_hedge_direction(deal.direction)]
    pipe_hedges = [deal for deal in pipe_only if is_hedge_direction(deal.direction)]

    proforma_by_id = {deal.programme_id: deal for deal in proforma_deals}

    def _ep_val(pts: list[Any], rp: float, attr: str) -> float:
        pt = next((p for p in pts if abs(float(p.return_period) - rp) < 0.1), None)
        return round(float(getattr(pt, attr, 0.0)), 3) if pt is not None else 0.0

    def _pack(lbl: str, programmes: list[ProgrammeDeal], rollup: Any) -> PlanPortfolioKpiPack:
        assumed, hedges = _direction_counts(programmes)
        # Rollup expected_loss is already net of outwards recoveries (hedge loss is subtracted).
        net_p = float(rollup.net_premium if getattr(rollup, "net_premium", None) is not None else rollup.gross_premium)
        prof = float(getattr(rollup, "expected_net_profit", getattr(rollup, "expected_profit", 0.0)))
        el = float(getattr(rollup, "expected_net_loss", getattr(rollup, "expected_loss", 0.0)))
        loss_incomplete = any(not str(getattr(deal, "sim_set_id", "") or "").strip() for deal in programmes)
        return PlanPortfolioKpiPack(
            label=lbl,
            deal_count=len(programmes),
            assumed_count=assumed,
            hedge_count=hedges,
            gross_premium_m=round(float(rollup.gross_premium), 3),
            net_premium_m=round(net_p, 3),
            expected_loss_m=round(el, 3),
            expected_loss_incomplete=loss_incomplete,
            expected_profit_m=round(prof, 3),
            mean_roc_pct=round(float(rollup.mean_roc_pct), 2),
            deployed_capital_m=round(float(rollup.deployed_collateral), 3),
            oep_100_m=_ep_val(rollup.ep_curve, 100.0, "oep"),
            aep_100_m=_ep_val(rollup.ep_curve, 100.0, "aep"),
            tvar_250_m=round(float(rollup.portfolio_tvar_250), 3),
        )

    return_periods = (10.0, 25.0, 50.0, 100.0, 250.0, 500.0)

    def _ep_map(rollup: Any) -> dict[float, tuple[float, float]]:
        return {rp: (_ep_val(rollup.ep_curve, rp, "aep"), _ep_val(rollup.ep_curve, rp, "oep")) for rp in return_periods}

    def _roll(portfolio_id: str, name: str, programmes: list[ProgrammeDeal], catalog: dict[str, ProgrammeDeal]) -> Any:
        return evaluate_portfolio_rollup(
            portfolio_id=portfolio_id,
            portfolio_name=name,
            programmes=programmes,
            yelt=yelt,
            view=view,
            total_capital=cap,
            lineage=LineageRegistry(persist=False),
            all_programmes=catalog,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            target_currency=target,
            **rollup_rate_kwargs(),
        )

    def _finish(name: str, programmes: list[ProgrammeDeal], rollup: Any) -> tuple[PlanPortfolioKpiPack, dict[float, tuple[float, float]], float]:
        pack = _pack(name, programmes, rollup)
        curve = _ep_map(rollup)
        hedge_premium = round(float(getattr(rollup, "hedge_premium", 0.0) or 0.0), 3)
        _release_rollup(rollup)
        curve_pts = getattr(rollup, "ep_curve", None)
        if isinstance(curve_pts, list):
            curve_pts.clear()
        return pack, curve, hedge_premium

    roll_bound = _roll("var-bound", "Current Bound Book", bound_deals, all_deals)
    pack_bound, bound_ep, bound_hedge_prem = _finish("Current Bound", bound_deals, roll_bound)
    if pipe_only:
        roll_pipe = _roll("var-pipe", "Bound + Pipeline", pipe_deals, all_deals)
        pack_pipe, pipe_ep, pipe_hedge_prem = _finish("Bound + Pipeline", pipe_deals, roll_pipe)
    else:
        pack_pipe = pack_bound.model_copy(update={"label": "Bound + Pipeline"})
        pipe_ep, pipe_hedge_prem = bound_ep, bound_hedge_prem

    # Pro-forma is portfolio A of the plan comparison (snapshot is portfolio B).
    roll_plan = plan_eval.comparison.portfolio_a
    plan_count, plan_assumed, plan_hedges = _plan_direction_counts(list(plan_eval.deals))
    pack_plan = _pack(eff_plan_name, [], roll_plan).model_copy(
        update={
            "deal_count": plan_count,
            "assumed_count": plan_assumed,
            "hedge_count": plan_hedges,
        }
    )
    plan_ep = _ep_map(roll_plan)
    _release_rollup(roll_plan)
    _release_rollup(plan_eval.comparison.portfolio_b)

    if pipe_assumed and pipe_hedges:
        roll_mid = _roll("var-pipe-assumed", "Bound + Assumed Pipeline", [*bound_deals, *pipe_assumed], all_deals)
        pack_mid, _, mid_hedge_prem = _finish("Bound + Assumed Pipeline", [*bound_deals, *pipe_assumed], roll_mid)
    elif pipe_hedges:
        pack_mid, mid_hedge_prem = pack_bound, bound_hedge_prem
    else:
        pack_mid, mid_hedge_prem = pack_pipe, pipe_hedge_prem

    zeros = {field: 0.0 for field in _BRIDGE_FIELDS}
    move_to_pipe = _pack_delta(pack_pipe, pack_bound)
    if pipe_assumed and pipe_hedges:
        assumed_delta = _pack_delta(pack_mid, pack_bound)
        hedge_delta = _absorb(move_to_pipe, assumed_delta, _pack_delta(pack_pipe, pack_mid))
    elif pipe_hedges:
        assumed_delta = dict(zeros)
        hedge_delta = dict(move_to_pipe)
    elif pipe_assumed:
        assumed_delta = dict(move_to_pipe)
        hedge_delta = dict(zeros)
    else:
        assumed_delta = dict(zeros)
        hedge_delta = dict(zeros)

    hedge_cost = round(pipe_hedge_prem - mid_hedge_prem, 3)
    assumed_step = _bridge_step(
        "PIPELINE_ASSUMED",
        "Assumed pipeline",
        "Firm order and quoted assumed programmes added to the bound book, at the live placed line.",
        assumed_delta,
        assumed_count=len(pipe_assumed),
        hedge_count=0,
    )
    hedge_step = _bridge_step(
        "PIPELINE_HEDGES",
        "Pipeline outwards hedges",
        (
            f"Firm order and quoted outwards hedges. Premium cost {hedge_cost:+.2f}m is excluded from GWP. "
            "Recoveries are subtracted from portfolio loss and from the tail."
        ),
        hedge_delta,
        assumed_count=0,
        hedge_count=len(pipe_hedges),
    )

    planned_bound = [proforma_by_id[deal.programme_id] for deal in bound_deals if deal.programme_id in proforma_by_id]
    planned_pipeline = [proforma_by_id[deal.programme_id] for deal in pipe_only if deal.programme_id in proforma_by_id]
    book_drift = [*planned_bound, *pipe_only]
    book_at_plan = [*planned_bound, *planned_pipeline]

    def _plan_catalog(book: list[ProgrammeDeal]) -> dict[str, ProgrammeDeal]:
        catalog = dict(all_deals)
        catalog.update(proforma_by_id)
        for deal in book:
            catalog[deal.programme_id] = deal
        return catalog

    pack_drift, _, _ = _finish(
        "Bound at plan terms",
        book_drift,
        _roll("var-drift", "Bound restated to plan", book_drift, _plan_catalog(book_drift)),
    )
    pack_at_plan, _, _ = _finish(
        "Pipeline at plan terms",
        book_at_plan,
        _roll("var-pipe-plan", "Pipeline restated to plan", book_at_plan, _plan_catalog(book_at_plan)),
    )
    drift_delta = _pack_delta(pack_drift, pack_pipe)
    pipeline_delta = _pack_delta(pack_at_plan, pack_drift)
    gap_total = _pack_delta(pack_plan, pack_pipe)
    unwritten_delta = _absorb(gap_total, drift_delta, pipeline_delta, _pack_delta(pack_plan, pack_at_plan))
    live_forward_ids = bound_ids | {deal.programme_id for deal in pipe_only}
    unwritten = [deal for deal in proforma_deals if deal.programme_id not in live_forward_ids]
    unwritten_assumed, unwritten_hedges = _direction_counts(unwritten)
    drift_assumed, drift_hedges = _direction_counts(bound_deals)
    gap_assumed, gap_hedges = _direction_counts(pipe_only)

    bridge = VarianceBridge(
        explanation=explain_bound_to_pipeline(assumed_step, hedge_step),
        steps=[
            assumed_step,
            hedge_step,
            _bridge_step(
                "BOUND_DRIFT",
                "Underwriting drift on bound deals",
                "Bound programmes restated to the target plan's line, rate, and non-renewals. Pipeline programmes stay at live terms.",
                drift_delta,
                assumed_count=drift_assumed,
                hedge_count=drift_hedges,
            ),
            _bridge_step(
                "PIPELINE_GAP",
                "Pipeline not yet at plan",
                "Live pipeline programmes moved from today's terms onto the plan. A programme the plan leaves out drops out in this step.",
                pipeline_delta,
                assumed_count=gap_assumed,
                hedge_count=gap_hedges,
            ),
            _bridge_step(
                "UNWRITTEN_PLAN",
                "Missing or unwritten plan deals",
                "Hypothetical programmes and other plan deals that are not in the current bound or pipeline book, including planned hedges.",
                unwritten_delta,
                assumed_count=unwritten_assumed,
                hedge_count=unwritten_hedges,
            ),
        ],
    )

    ep_pts = [
        PlanEpDriftPoint(
            return_period=rp,
            bound_aep=bound_ep[rp][0],
            pipeline_aep=pipe_ep[rp][0],
            planned_aep=plan_ep[rp][0],
            bound_oep=bound_ep[rp][1],
            planned_oep=plan_ep[rp][1],
        )
        for rp in return_periods
    ]

    plan_by_id = {d.programme_id: d for d in plan_eval.deals}
    live_by_id = {c.programme_id: c for c in all_contracts}
    all_pids = list(dict.fromkeys([*plan_by_id.keys(), *live_by_id.keys()]))

    drift_rows: list[PlanDealDriftRow] = []
    for pid in all_pids:
        pd = plan_by_id.get(pid)
        lc = live_by_id.get(pid)
        if pd is not None and pd.disposition == "NEW_DEAL":
            hedge = bool(pd.is_hedge)
            planned_gwp = _signed_premium(pd.projected_our_premium_m, hedge)
            drift_rows.append(
                PlanDealDriftRow(
                    programme_id=pid,
                    cedent_name=pd.cedent_name,
                    programme_name=pd.programme_name,
                    current_status="NOT_IN_CMS",
                    planned_disposition=pd.disposition,
                    direction=pd.direction,
                    is_hedge=hedge,
                    current_signed_pct=0.0,
                    planned_signed_pct=round(pd.projected_signed_line * 100.0, 2),
                    current_our_gwp_m=0.0,
                    planned_our_gwp_m=planned_gwp,
                    delta_gwp_m=round(-planned_gwp, 3),
                    current_our_limit_m=0.0,
                    planned_our_limit_m=round(pd.projected_our_limit_m, 3),
                    current_rol_pct=0.0,
                    planned_rol_pct=round(pd.projected_rol_pct, 2),
                    drift_tag="HYPOTHETICAL_TARGET",
                    layers=_layers_in(build_variance_layers(None, pd), fx_rate(pd.deal_currency, target)),
                    currency=target,
                )
            )
            continue

        if lc is None:
            continue
        if lc.status in (ProgrammeStatus.DECLINED, ProgrammeStatus.NTU, ProgrammeStatus.EXPIRED) and pd is None:
            continue

        deal = all_deals[pid]
        hedge = is_hedge_direction(deal.direction)
        is_bound = lc.status in _BOUND_STATUSES
        to_target = fx_rate(programme_currency(deal), target)
        cur_share, cur_limit, cur_gwp = _programme_our_position(deal)
        cur_limit, cur_gwp = round(cur_limit * to_target, 3), round(cur_gwp * to_target, 3)
        cur_rol = float(lc.rol or 0.0) * 100.0

        p_disp = pd.disposition if pd else "UNPLANNED"
        kept = pd is not None and pd.disposition != "NON_RENEWED"
        p_share = float(pd.projected_signed_line) if kept else 0.0
        p_gwp = _signed_premium(pd.projected_our_premium_m, hedge) if kept else 0.0
        p_limit = round(float(pd.projected_our_limit_m), 3) if kept else 0.0
        p_rol = float(pd.projected_rol_pct) if pd else cur_rol
        tag = _drift_tag(
            is_bound=is_bound,
            has_plan=pd is not None,
            current_share=cur_share,
            planned_share=p_share,
        )

        drift_rows.append(
            PlanDealDriftRow(
                programme_id=pid,
                cedent_name=lc.cedent_name,
                programme_name=lc.programme_name,
                current_status=lc.status.value,
                planned_disposition=p_disp,
                direction=deal.direction.value if hasattr(deal.direction, "value") else str(deal.direction),
                is_hedge=hedge,
                current_signed_pct=round(cur_share * 100.0, 2),
                planned_signed_pct=round(p_share * 100.0, 2),
                current_our_gwp_m=cur_gwp,
                planned_our_gwp_m=p_gwp,
                delta_gwp_m=round(cur_gwp - p_gwp, 3),
                current_our_limit_m=cur_limit,
                planned_our_limit_m=p_limit,
                current_rol_pct=round(cur_rol, 2),
                planned_rol_pct=round(p_rol, 2),
                drift_tag=tag,
                layers=_layers_in(build_variance_layers(deal, pd), to_target),
                currency=target,
            )
        )

    drift_rows.sort(key=lambda r: -abs(r.delta_gwp_m))
    gwp_ach = (pack_bound.gross_premium_m / pack_plan.gross_premium_m * 100.0) if pack_plan.gross_premium_m > 1e-6 else 100.0
    prof_ach = (pack_bound.expected_profit_m / pack_plan.expected_profit_m * 100.0) if pack_plan.expected_profit_m > 1e-6 else 100.0
    tvar_ach = (pack_bound.tvar_250_m / pack_plan.tvar_250_m * 100.0) if pack_plan.tvar_250_m > 1e-6 else 100.0

    return BusinessPlanVarianceResponse(
        plan_id=eff_plan_id,
        plan_name=eff_plan_name,
        target_date=eff_spec.target_date,
        gwp_achieved_pct=round(gwp_ach, 1),
        profit_achieved_pct=round(prof_ach, 1),
        tvar_utilization_vs_plan_pct=round(tvar_ach, 1),
        current_bound=pack_bound,
        bound_plus_pipeline=pack_pipe,
        planned_target=pack_plan,
        bridge=bridge,
        ep_curve=ep_pts,
        deal_rows=drift_rows,
        currency=target,
    )

