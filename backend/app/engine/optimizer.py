"""Phase 4 + Frontier Explorer: Multi-Horizon Portfolio Optimizer (HiGHS LP/MILP + Layer-Level Bounds + Dynamic Constraints + Full Euler Attribution)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import math
import os
import threading
import time
from typing import Annotated, Any, Literal

import highspy
import numpy as np
import roaring_lion_engine as rle

_log = logging.getLogger(__name__)
from pydantic import Field, model_validator

from app.engine.ilw import evaluate_ilw_trial_payouts
from app.engine.retro_market import (
    active_book_event_losses,
    build_market_retro_items,
    build_multi_peril_ilw_items,
    build_peril_carved_unl_retro_items,
    build_quota_share_retro_item,
    non_overlapping_cliques,
    occurrence_basis_recovery,
    reprice_market_retro,
    retro_tower_violations,
    subject_annual,
    summarize_point_retro_stack,
    tower_contiguity_groups,
)
from app.engine.pricing_link import LAYER_NODE_TYPES, _layer_share_and_premium, deployed_capital_m, extract_rollup_layers
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import (
    _resolve_prog_yelt,
    evaluate_programme_dag,
    evaluate_programmes_batch_rust,
    validate_dag_acyclic,
)
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, GraphNodeSpec, ProgrammeDeal, RunManifest
from app.models.enums import ContractDirection, IlwTriggerType, NodeType, ProgrammeStatus, ViewOfRisk, is_hedge_direction
from app.models.phase1 import IlwPriceRequest
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.our_share import layer_share, signed_line_only
from app.engine.constraint_scope import layer_in_scope, scope_is_whole_book, scope_phrase, tail_statistic
from app.services.loss_files import split_region_peril
from app.services.portfolio_snapshot import (
    PortfolioScope,
    PortfolioUnlResolver,
    apply_scope,
    compute_unl_portfolio_events,
    is_ilw_programme,
    select_snapshot_candidates,
)
from app.services.sim_sets import _trim_memory

TERM_NODE_TYPES = (
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.CASCADING_TOWER,
)
STACK_RETURN_PERIODS = [2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 250.0, 500.0, 1000.0]

OptimizerMode = Literal["CURRENT", "FORWARD_PLANNING"]
OptimizerObjective = Literal[
    "MAX_EXPECTED_PROFIT",
    "MAX_RETURN_ON_COLLATERAL",
    "MAX_RETURN_ON_TVAR_250",
    "MAX_RETURN_ON_TVAR_100",
    "MAX_RETURN_ON_TVAR_1000",
    "MIN_TVAR_250",
    "MAX_RISK_ADJUSTED_RETURN",
    # Sharpe: expected underwriting profit ÷ std dev of annual profit. Same figure as return_to_std_dev.
    "MAX_RETURN_ON_STD_DEV",
]

RATIO_OBJECTIVE_RP: dict[str, float] = {
    "MAX_RETURN_ON_TVAR_100": 100.0,
    "MAX_RETURN_ON_TVAR_250": 250.0,
    "MAX_RETURN_ON_TVAR_1000": 1000.0,
}

# Deal statuses each horizon mode builds its portfolio from when the request names none.
CURRENT_MODE_STATUSES = frozenset({ProgrammeStatus.QUOTED, ProgrammeStatus.FIRM_ORDER, ProgrammeStatus.BOUND})
FORWARD_MODE_EXCLUDED_STATUSES = frozenset({ProgrammeStatus.DECLINED, ProgrammeStatus.NTU, ProgrammeStatus.EXPIRED})
IN_FORCE_HEDGE_STATUSES = frozenset({ProgrammeStatus.BOUND.value, ProgrammeStatus.BOUND_FOR_OPS.value})
NO_DEALS_MESSAGE = (
    "No programmes match the selected deal statuses, or none of them has a layer that rolls up, "
    "so there is no portfolio to optimize"
)


def default_optimizer_statuses(mode: OptimizerMode) -> list[ProgrammeStatus]:
    """Statuses a mode includes by default, in `ProgrammeStatus` order."""
    if mode == "CURRENT":
        return [s for s in ProgrammeStatus if s in CURRENT_MODE_STATUSES]
    return [s for s in ProgrammeStatus if s not in FORWARD_MODE_EXCLUDED_STATUSES]


def resolve_optimizer_statuses(
    mode: OptimizerMode, included_statuses: list[ProgrammeStatus] | None
) -> list[ProgrammeStatus]:
    """Statuses whose deals form the portfolio: the explicit selection, else the mode's defaults."""
    if included_statuses is None:
        return default_optimizer_statuses(mode)
    chosen = set(included_statuses)
    return [s for s in ProgrammeStatus if s in chosen]


def optimizer_link_target_statuses(included_statuses: list[ProgrammeStatus] | None) -> set[ProgrammeStatus]:
    """Statuses a Pricing Output's linked contract may have for its layer to roll up.

    With an explicit selection a linked layer follows the same filter as every other deal. Without one,
    links resolve as they always have: against every programme that is not declined, NTU or expired.
    """
    if included_statuses is not None:
        return set(included_statuses)
    return set(default_optimizer_statuses("FORWARD_PLANNING"))


class RegionPerilCap(CamelModel):
    region_peril_key: str | None = None
    peril: str | None = None
    region: str | None = None
    max_limit_m: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)

    @model_validator(mode="after")
    def _need_scope(self):
        self.region_peril_key = _blank_code(self.region_peril_key)
        self.peril = _blank_code(self.peril)
        self.region = _blank_code(self.region)
        if scope_is_whole_book(peril=self.peril, region=self.region, region_peril_key=self.region_peril_key):
            raise ValueError("A region-peril cap needs a peril, a region, or a regionPerilKey")
        return self


class LayerParticipationBound(CamelModel):
    layer_key: str
    min_share: float = Field(default=0.0, ge=0, le=1.0, allow_inf_nan=False)
    max_share: float = Field(default=1.0, ge=0, le=1.0, allow_inf_nan=False)
    locked: bool = False
    excluded: bool = False
    min_limit_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_limit_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    min_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)

    @model_validator(mode="after")
    def _check_bound_order(self):
        if not self.locked and not self.excluded:
            if self.min_share > self.max_share:
                raise ValueError(f"minShare must be <= maxShare for {self.layer_key}")
            if self.min_limit_m is not None and self.max_limit_m is not None and self.min_limit_m > self.max_limit_m:
                raise ValueError(f"minLimitM must be <= maxLimitM for {self.layer_key}")
            if (
                self.min_premium_m is not None
                and self.max_premium_m is not None
                and self.min_premium_m > self.max_premium_m
            ):
                raise ValueError(f"minPremiumM must be <= maxPremiumM for {self.layer_key}")
        return self


RocMetricType = Literal["VAR", "TVAR", "EXPECTED"]
BASELINE_ROC_RETURN_PERIODS = [5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 250.0, 500.0, 1000.0]


class RetroMarketPoint(CamelModel):
    lol_pct: float = Field(ge=0, le=200, allow_inf_nan=False)
    rol_pct: float = Field(ge=0, le=500, allow_inf_nan=False)


class RetroMarketCurve(CamelModel):
    structure: Literal["AGGREGATE", "OCCURRENCE"] = "AGGREGATE"
    points: list[RetroMarketPoint] = []


class RetroHedgeIdeasRequest(CamelModel):
    """Hedge ideas against the UNL portfolio at one snapshot. The assumed lines are not re-optimized."""

    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    as_of_date: str | None = None
    include_retro_agg_xl: bool = True
    include_retro_cat_xl: bool = True
    # Cat XL pays the occurrence limit once, then this many times again. 1 at 100% is one full pro-rata reinstatement.
    cat_xl_reinstatements: float = Field(default=1.0, ge=0, le=20)
    cat_xl_reinstatement_pct: float = Field(default=100.0, ge=0, le=500, allow_inf_nan=False)
    retro_market_curves: list[RetroMarketCurve] = []
    min_retro_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_retro_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    min_retro_layers: int | None = Field(default=None, ge=0, le=12)
    max_retro_layers: int | None = Field(default=None, ge=0, le=12)
    min_retro_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    max_retro_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    # Hedges already bought recover first; the package and ideas are sized on what they leave.
    include_in_force_hedges: bool = True
    # A package layer goes in when its net cost is below this rate times the 1-in-250 capital it frees.
    retro_cost_of_capital_pct: float = Field(default=10.0, ge=0, le=100, allow_inf_nan=False)


class RetroInForceHedge(CamelModel):
    programme_id: str
    name: str
    structure: str
    status: str
    line_pct: float
    premium_m: float
    expected_recovery_m: float


class RetroRiskSummary(CamelModel):
    expected_loss_m: float
    var100_m: float
    tvar250_m: float


class RetroPackageLayer(CamelModel):
    structure: Literal["AGGREGATE", "OCCURRENCE", "PROPORTIONAL", "ILW"]
    stack_position: int
    added_step: int
    attachment_m: float
    limit_m: float
    exhaust_m: float
    line_pct: float
    line_limit_m: float
    lol_pct: float
    rol_pct: float
    premium_m: float
    expected_recovery_m: float
    net_cost_m: float
    tvar250_relief_m: float
    attach_probability_pct: float
    exhaust_probability_pct: float
    # Set on Cat XL layers. One reinstatement means the year can pay the occurrence limit twice.
    reinstatements: float | None = None
    reinstatement_pct: float | None = None


class RetroHedgePackage(CamelModel):
    layers: list[RetroPackageLayer] = []
    premium_m: float
    expected_recovery_m: float
    net_cost_m: float
    line_limit_m: float
    gross: RetroRiskSummary
    current: RetroRiskSummary
    after: RetroRiskSummary
    tvar250_relief_m: float
    var100_relief_m: float
    considered: int
    cost_of_capital_pct: float
    notes: list[str] = []
    # What this solve was asked to do. The frontier panel repeats them so a clipped input
    # cannot be mistaken for the rule the programme used.
    tower: bool = False
    min_bought_line_pct: float = 0.0
    # None means the worker that built the package predates the $5m grid and these rules.
    # The response model would otherwise fill tower and the minimum with their defaults.
    retro_engine_rev: int | None = None


class RetroHedgeIdea(CamelModel):
    structure: Literal["AGGREGATE", "OCCURRENCE"]
    limit_m: float
    attachment_m: float
    lol_pct: float
    rol_pct: float
    premium_m: float
    expected_recovery_m: float
    expected_profit_m: float
    tvar250_relief_m: float
    verdict: Literal["WORTH_TRYING", "TAIL_HEDGE"]
    reinstatements: float | None = None
    reinstatement_pct: float | None = None


class RetroHedgeIdeasResponse(CamelModel):
    as_of_date: str | None = None
    programme_count: int
    subject_expected_loss_m: float
    subject_tvar250_m: float
    considered: int
    in_force_hedges: list[RetroInForceHedge] = []
    in_force_premium_m: float = 0.0
    in_force_expected_recovery_m: float = 0.0
    package: RetroHedgePackage | None = None
    ideas: list[RetroHedgeIdea] = []


# A removed Tail VaR row used to be sent as this dollar cap. It is not a limit.
_TVAR_CAP_SENTINEL = 999_999.0
# Constraints sit on the number only. None is its own choice, so an empty row is not rejected as "not a number".
TailCapM = Annotated[float, Field(gt=0, le=1_000_000, allow_inf_nan=False)]
# Catalogue noise on a tail in $m. Not a percentage allowance over the cap.
_TVAR_ABS_EPS = 0.05


def _active_tvar_cap(value: float | None) -> float | None:
    """A set Tail VaR max, or None when the row is empty, removed, or the old sentinel."""
    if value is None:
        return None
    cap = float(value)
    if not math.isfinite(cap) or cap >= _TVAR_CAP_SENTINEL:
        return None
    return cap


def _unbounded_tvar_bound() -> float:
    return float(highspy.kHighsInf)


# What the solver's "OEP" basis really is. The optimizer keeps one largest-event vector per layer,
# so the book figure is those vectors added up at the chosen lines. It is not the largest single
# occurrence for the book: that needs every layer's loss on every occurrence, which the solver
# does not hold. The figure is too high when layers pay on different events, and it can be too low
# when a hedge recovers on a different event from the loss. The true per-occurrence book OEP is
# the tail view (`POST /api/optimizer/tail-view`).
OEP_BASIS_LABEL = "OEP (layer sum)"
OEP_BASIS_DETAIL = "Sum of each layer's own largest event, not the book's largest event."


class RocConstraint(CamelModel):
    metric: RocMetricType = "VAR"
    return_period: float | None = Field(default=10.0, ge=2.0, le=1000.0, allow_inf_nan=False)
    min_roc_pct: float = Field(default=0.0, ge=-100.0, le=200.0, allow_inf_nan=False)
    # AEP is the full-year total the solver already uses. OEP adds up each layer's own largest
    # event in each of those trials (see OEP_BASIS_LABEL). It is not the book's largest occurrence.
    basis: Literal["AEP", "OEP"] = "AEP"

    @model_validator(mode="after")
    def _check_rp(self):
        if self.metric in ("VAR", "TVAR") and self.return_period is None:
            raise ValueError(f"returnPeriod is required for {self.metric} RoC constraint")
        return self


def _blank_code(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class TvarCapConstraint(CamelModel):
    return_period: float = Field(ge=5, le=1000, allow_inf_nan=False)
    max_tvar_m: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    region_peril_key: str | None = None
    peril: str | None = None
    region: str | None = None
    # Default stays TVaR of the full-year total. VaR and OEP select another statistic of the same trials.
    # OEP here is the sum of each layer's own largest event (see OEP_BASIS_LABEL).
    measure: Literal["TVAR", "VAR"] = "TVAR"
    basis: Literal["AEP", "OEP"] = "AEP"

    @model_validator(mode="after")
    def _blank_scope(self):
        self.region_peril_key = _blank_code(self.region_peril_key)
        self.peril = _blank_code(self.peril)
        self.region = _blank_code(self.region)
        return self


class OptimizerRequest(CamelModel):
    mode: OptimizerMode = "CURRENT"
    # Optional saved Business Plan ID; when set, builds the candidate portfolio from the plan's projected pro-forma book.
    business_plan_id: str | None = None
    # Deal statuses to build the portfolio from. None keeps the mode's defaults; any status may be listed.
    included_statuses: list[ProgrammeStatus] | None = None
    granularity: Literal["DEAL", "LAYER"] = "DEAL"
    objective: OptimizerObjective = "MAX_EXPECTED_PROFIT"
    risk_aversion_lambda: float = Field(default=0.15, ge=0, le=2, allow_inf_nan=False)
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    total_capital: float = Field(default=160.0, gt=0, le=1_000_000, allow_inf_nan=False)
    max_deployed_collateral: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    min_deployed_collateral: float = Field(default=0.0, ge=0, le=1_000_000, allow_inf_nan=False)
    # None means that Tail VaR row is not set. The old 1_000_000 figure is the same as None.
    # There is no default 1-in-100 or 1-in-250 cap.
    max_tvar_100_m: TailCapM | None = None
    max_tvar_250_m: TailCapM | None = None
    max_el_capital_ratio: float | None = Field(default=None, gt=0, le=5, allow_inf_nan=False)
    max_single_cedent_limit_m: float | None = Field(default=None, gt=0, le=1_000_000, allow_inf_nan=False)
    max_single_layer_limit_m: float | None = Field(default=None, gt=0, le=1_000_000, allow_inf_nan=False)
    max_single_layer_capital_pct: float | None = Field(default=None, gt=0, le=100.0, allow_inf_nan=False)
    max_aggregate_share_pct: float | None = Field(default=None, ge=0, le=100.0, allow_inf_nan=False)
    max_occurrence_share_pct: float | None = Field(default=None, ge=0, le=100.0, allow_inf_nan=False)
    min_layer_rol_pct: float | None = Field(default=None, ge=0, le=500.0, allow_inf_nan=False)
    min_layer_adequacy_multiple: float | None = Field(default=None, ge=0, le=100.0, allow_inf_nan=False)
    min_layer_standalone_roc_pct: float | None = Field(default=None, ge=-100.0, le=500.0, allow_inf_nan=False)
    min_attachment_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_attachment_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    roc_constraints: list[RocConstraint] = []
    region_peril_caps: list[RegionPerilCap] = []
    tvar_caps: list[TvarCapConstraint] = []
    layer_bounds: list[LayerParticipationBound] = []
    min_line_size_share: float = Field(default=0.0, ge=0, le=1.0, allow_inf_nan=False)  # > 0 activates MILP
    max_line_size_share: float = Field(default=1.0, gt=0, le=1.0, allow_inf_nan=False)
    lock_bound_deals: bool = False
    # Bound hedges stay at their current line unless a layer bound says otherwise.
    lock_in_force_hedges: bool = True
    include_retro_ilw_candidate: bool = False
    retro_ilw_limit_m: float = Field(default=25.0, ge=0, le=1_000_000, allow_inf_nan=False)
    retro_ilw_rol: float = Field(default=0.20, ge=0, le=5, allow_inf_nan=False)
    retro_ilw_trigger_bn: float = Field(default=40.0, ge=0, allow_inf_nan=False)
    suggest_retro_from_market: bool = False
    include_retro_agg_xl: bool = True
    include_retro_cat_xl: bool = True
    # Same Cat XL reinstatement terms as the hedge-ideas request. Agg XL stays one annual limit.
    cat_xl_reinstatements: float = Field(default=1.0, ge=0, le=20)
    cat_xl_reinstatement_pct: float = Field(default=100.0, ge=0, le=500, allow_inf_nan=False)
    retro_market_curves: list[RetroMarketCurve] = []
    min_retro_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_retro_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    min_retro_layers: int | None = Field(default=None, ge=0, le=12)
    max_retro_layers: int | None = Field(default=None, ge=0, le=12)
    min_retro_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    max_retro_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    # When on, same-structure market covers whose bands overlap cannot both be bought, and the
    # menu includes the attachment where a $5m-grid cover would exhaust.
    retro_stack_layers: bool = False
    # A market cover is not bought, or its line is at least this share. Opens at half the layer.
    min_retro_line_share: float = Field(default=0.5, ge=0, le=1.0, allow_inf_nan=False)
    # Full-catalogue mode: when True, include every positive-loss trial in the LP epigraph instead
    # of reduced-tail active-set enrichment. On 8-CPU / 16GB Modal workers the default active-set
    # pool also auto-scales up to 12,000 tail trials with exact convergence checks.
    use_all_scenarios: bool = False
    # Gross collateral yield (%). Net yield is this less the management fee. Missing means 0.
    collateral_yield_pct: float = Field(default=0.0, ge=0.0, le=25.0, allow_inf_nan=False)
    management_fee_pct: float = Field(default=0.0, ge=0.0, le=25.0, allow_inf_nan=False)
    performance_fee_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    performance_hurdle_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    # Additional outwards instruments co-optimized simultaneously with inwards lines.
    include_retro_quota_share: bool = False
    retro_qs_max_cession_pct: float = Field(default=25.0, ge=0.0, le=80.0, allow_inf_nan=False)
    retro_qs_ceding_commission_pct: float = Field(default=25.0, ge=0.0, le=60.0, allow_inf_nan=False)
    include_retro_multi_peril_ilw: bool = False
    include_retro_peril_unl: bool = False
    # Optional collateral relief credit (%) for rated/collateralized UNL retro limit.
    retro_collateral_credit_pct: float = Field(default=0.0, ge=0.0, le=100.0, allow_inf_nan=False)
    retro_cost_of_capital_pct: float = Field(default=10.0, ge=0, le=100, allow_inf_nan=False)
    max_retro_spend_pct_gross_prem: float = Field(default=0.25, ge=0, le=1, allow_inf_nan=False)

    def effective_max_deployed_capital(self) -> float:
        """Fund Capital is always the hard upper ceiling on deployed capital."""
        if self.max_deployed_collateral is not None:
            return min(float(self.total_capital), float(self.max_deployed_collateral))
        return float(self.total_capital)

    @model_validator(mode="after")
    def _check_ranges(self):
        if self.min_deployed_collateral > self.effective_max_deployed_capital():
            raise ValueError("minDeployedCollateral must be <= effective Fund Capital ceiling")
        if self.min_line_size_share > self.max_line_size_share:
            raise ValueError("minLineSizeShare must be <= maxLineSizeShare")
        if (
            self.min_retro_premium_m is not None
            and self.max_retro_premium_m is not None
            and self.min_retro_premium_m > self.max_retro_premium_m
        ):
            raise ValueError("minRetroPremiumM must be <= maxRetroPremiumM")
        if self.min_retro_layers is not None and self.max_retro_layers is not None and self.min_retro_layers > self.max_retro_layers:
            raise ValueError("minRetroLayers must be <= maxRetroLayers")
        if (
            self.min_retro_rol_pct is not None
            and self.max_retro_rol_pct is not None
            and self.min_retro_rol_pct > self.max_retro_rol_pct
        ):
            raise ValueError("minRetroRolPct must be <= maxRetroRolPct")
        if (
            self.min_attachment_m is not None
            and self.max_attachment_m is not None
            and self.min_attachment_m > self.max_attachment_m
        ):
            raise ValueError("minAttachmentM must be <= maxAttachmentM")
        if self.included_statuses is not None:
            if not self.included_statuses:
                raise ValueError("includedStatuses must name at least one status (omit it to use the mode's defaults)")
            self.included_statuses = resolve_optimizer_statuses(self.mode, self.included_statuses)
        # A removed row used to send 1_000_000 so the old default would not re-cap the book.
        # That figure is not a limit, on the dedicated rows or on an extra Tail VaR row.
        self.max_tvar_100_m = _active_tvar_cap(self.max_tvar_100_m)
        self.max_tvar_250_m = _active_tvar_cap(self.max_tvar_250_m)
        self.tvar_caps = [tc for tc in self.tvar_caps if _active_tvar_cap(tc.max_tvar_m) is not None]
        return self


class OptimizerLayerCatalogItem(CamelModel):
    layer_key: str
    programme_id: str
    layer_id: str
    cedent_name: str
    programme_name: str
    layer_name: str
    direction: str
    status: str
    region_perils: list[str]
    current_share: float
    limit_1x_m: float
    premium_1x_m: float
    capital_1x_m: float = 0.0
    el_1x_m: float | None = None
    no_loss_data: bool = False
    expected_profit_1x_m: float | None = None
    rol_pct: float
    layer_structure: str = "OCCURRENCE"
    attachment_1x_m: float | None = None
    adequacy_multiple: float | None = None
    standalone_roc_pct: float = 0.0
    default_min_share: float
    default_max_share: float
    # Every amount on the row is in this currency: the currency of the whole optimizer book.
    currency: str = "USD"


class OptimizerStatusCount(CamelModel):
    status: ProgrammeStatus
    programmes: int
    included: bool
    default_included: bool


class OptimizerCandidatesPage(CamelModel):
    """One page of the deals a portfolio would be built from, with each deal's layers."""

    mode: str
    view: str
    included_statuses: list[ProgrammeStatus]
    default_statuses: list[ProgrammeStatus]
    uses_default_statuses: bool
    status_counts: list[OptimizerStatusCount]
    universe_programmes: int
    matched_programmes: int
    search: str
    limit: int
    offset: int
    programme_ids: list[str]
    layers: list[OptimizerLayerCatalogItem]
    in_force_hedge_layers: list[OptimizerLayerCatalogItem] = Field(default_factory=list)
    open_hedge_layers: list[OptimizerLayerCatalogItem] = Field(default_factory=list)
    retro_candidate: OptimizerLayerCatalogItem | None = None
    universe_deployed_capital_m: float = 0.0
    universe_max_layer_limit_1x_m: float = 0.0
    universe_max_layer_label: str = ""
    universe_max_cedent_limit_1x_m: float = 0.0
    universe_max_cedent_name: str = ""
    # Currency of every amount on the page. It comes from the whole book, not from the page.
    currency: str = "USD"


class ConflictLayerDetail(CamelModel):
    layer_key: str
    programme_id: str
    layer_id: str
    cedent_name: str
    layer_name: str
    min_share: float
    max_share: float
    locked: bool = False
    limit_1x_m: float
    min_limit_m: float
    max_limit_m: float
    capital_1x_m: float = 0.0
    min_capital_m: float = 0.0


class ConstraintConflict(CamelModel):
    kind: Literal[
        "SINGLE_CEDENT_MIN_EXCEEDS_CAP",
        "SINGLE_CEDENT_MILP_BLOCKS_LAYER",
        "SINGLE_CEDENT_CLIPS_LAYER_MAX",
        "SINGLE_CEDENT_CAP_EXCEEDS_LARGEST_MAX",
        "FUND_CAPITAL_MIN_EXCEEDS_CAP",
        "LAYER_BOUND_CONFLICT",
    ]
    severity: Literal["ERROR", "WARNING"]
    cedent_name: str | None = None
    cap_limit_m: float
    required_min_limit_m: float
    max_possible_limit_m: float
    excess_m: float
    message: str
    offending_layers: list[ConflictLayerDetail] = []


class ConstraintBaselineReadout(CamelModel):
    key: str
    label: str
    current_value: float
    target_value: float
    delta: float  # positive = headroom, negative = breach
    unit: Literal["$M", "%", "x", "ratio"]
    comparator: Literal["<=", ">="]
    status: Literal["PASS", "BREACH"]
    detail: str = ""


class OptimizerBaselineResponse(CamelModel):
    mode: str
    view: str
    included_statuses: list[ProgrammeStatus] = []
    fund_capital_m: float
    deployed_capital_m: float
    gross_premium_m: float
    net_income_m: float
    expected_loss_m: float
    expected_profit_m: float
    mean_roc_pct: float
    return_on_collateral_pct: float = 0.0
    el_capital_ratio: float
    var_by_rp: dict[str, float] = {}
    tvar_by_rp: dict[str, float] = {}
    roc_var_by_rp: dict[str, float] = {}
    roc_tvar_by_rp: dict[str, float] = {}
    tvar_by_region_peril_rp: dict[str, float] = {}
    limit_by_region_peril: dict[str, float] = {}
    max_single_cedent_limit_m: float = 0.0
    max_single_cedent_name: str = ""
    max_single_layer_limit_m: float = 0.0
    max_single_layer_capital_m: float = 0.0
    max_single_layer_capital_pct: float = 0.0
    max_single_layer_label: str = ""
    aggregate_share_pct: float = 0.0
    occurrence_share_pct: float = 0.0
    min_active_rol_pct: float | None = None
    min_active_adequacy_multiple: float | None = None
    min_active_standalone_roc_pct: float | None = None
    min_active_attachment_m: float | None = None
    max_active_attachment_m: float | None = None
    retro_spend_pct_gross_prem: float = 0.0
    constraint_evaluations: list[ConstraintBaselineReadout] = []
    compute_ms: float = 0.0
    # Currency every amount is stated in, and the plan rates that got each programme there.
    currency: str = "USD"
    fx_conversions: dict[str, str] = {}


class OptimizedDealRow(CamelModel):
    programme_id: str
    layer_key: str = ""
    layer_name: str = ""
    cedent_name: str
    programme_name: str
    direction: str
    status: str = ""
    current_share: float
    optimal_share: float
    delta_share: float
    optimal_limit_m: float
    optimal_premium_m: float
    optimal_el_m: float
    optimal_expected_profit_m: float


class ConstraintDiagnostic(CamelModel):
    name: str
    limit_value: float
    actual_value: float
    slack: float
    binding: bool
    shadow_price: float | None = None


class OptimizerResponse(CamelModel):
    mode: str
    objective: str = "MAX_EXPECTED_PROFIT"
    solver: str
    status: str
    compute_ms: float
    before_expected_profit_m: float
    after_expected_profit_m: float
    delta_expected_profit_m: float
    before_tvar_100_m: float = 0.0
    after_tvar_100_m: float = 0.0
    before_tvar_250_m: float
    after_tvar_250_m: float
    before_tvar_1000_m: float = 0.0
    after_tvar_1000_m: float = 0.0
    before_return_to_tvar_100: float = 0.0
    after_return_to_tvar_100: float = 0.0
    before_return_to_tvar_250: float = 0.0
    after_return_to_tvar_250: float = 0.0
    before_return_to_tvar_1000: float = 0.0
    after_return_to_tvar_1000: float = 0.0
    before_mean_roc_pct: float
    after_mean_roc_pct: float
    before_return_on_collateral_pct: float = 0.0
    after_return_on_collateral_pct: float = 0.0
    fund_capital_m: float = 0.0
    before_deployed_capital_m: float = 0.0
    after_deployed_capital_m: float = 0.0
    included_statuses: list[ProgrammeStatus] = []
    deals: list[OptimizedDealRow]
    constraints: list[ConstraintDiagnostic]
    conflicts: list[ConstraintConflict] = []
    manifest: RunManifest
    fund_assumptions: dict | None = None
    # Currency every amount is stated in, and the plan rates that got each programme there.
    currency: str = "USD"
    fx_conversions: dict[str, str] = {}


class FrontierPoint(CamelModel):
    max_tvar_250_m: float
    status: str
    expected_profit_m: float
    mean_roc_pct: float
    actual_tvar_250_m: float
    deployed_collateral_m: float
    return_to_tvar_250: float = 0.0


class PortfolioMetricsSnapshot(CamelModel):
    expected_profit_m: float
    mean_roc_pct: float
    deployed_collateral_m: float
    return_on_collateral_pct: float = 0.0
    fund_capital_m: float = 0.0
    capital_utilization_pct: float = 0.0
    capital_headroom_m: float = 0.0
    capital_exceeded: bool = False
    gross_premium_m: float
    retro_premium_m: float = 0.0
    retro_expected_recovery_m: float = 0.0
    net_premium_m: float = 0.0
    expected_loss_m: float
    el_capital_ratio: float
    risk_reward_ratio: float
    std_dev_m: float = 0.0
    return_to_tvar_100: float = 0.0
    return_to_tvar_250: float = 0.0
    return_to_tvar_500: float = 0.0
    return_to_tvar_1000: float = 0.0
    return_to_std_dev: float = 0.0
    tvar_50_m: float
    tvar_100_m: float
    tvar_250_m: float
    tvar_500_m: float
    tvar_1000_m: float
    var_100_m: float
    var_250_m: float


class OptimizedLayerRow(CamelModel):
    layer_key: str
    programme_id: str
    layer_id: str
    cedent_name: str
    programme_name: str
    layer_name: str
    direction: str
    status: str = ""
    region_perils: list[str]
    current_share: float
    optimal_share: float
    delta_share: float
    # Solver limit. A hedge stays 0 here; the treaty limit is contract_limit_1x_m.
    limit_1x_m: float = 0.0
    # Treaty limit and retention for display. Neither is an input to the loss model.
    contract_limit_1x_m: float | None = None
    attachment_1x_m: float | None = None
    layer_structure: str = ""
    # Industry-index trigger in billions. Not retention, and not client or portfolio TIV.
    industry_trigger_bn: float | None = None
    premium_1x_m: float = 0.0
    optimal_limit_m: float
    optimal_premium_m: float
    optimal_capital_m: float = 0.0
    optimal_el_m: float
    optimal_expected_profit_m: float
    co_tvar_100_m: float
    co_tvar_250_m: float
    co_tvar_250_pct: float
    co_var_250_m: float
    co_var_250_pct: float


class ReturnPeriodStackRow(CamelModel):
    return_period: float
    total_loss_m: float
    by_layer: dict[str, float]


class FrontierSweepAxis(CamelModel):
    """Which risk the frontier was stepped along. Other limits stay hard ceilings."""

    key: Literal["tvar_100", "tvar_250", "tvar_1000", "collateral", "std_dev"]
    label: str
    anchor_min: float = 0.0
    anchor_max: float = 0.0
    # Continuous Sharpe is "qp". A book with on/off decisions is "miqp" when HiGHS accepts
    # the convex mixed-integer quadratic programme, or "miqp_unavailable" when it does not.
    # Empty for every objective that is not Sharpe.
    sharpe_solver: str = ""


class FrontierExplorerPoint(CamelModel):
    point_index: int
    target_tvar_250_m: float
    # The coordinate this slice was solved at: a TVaR budget, a collateral budget, or a profit floor.
    target_budget: float = 0.0
    # anchor_min, anchor_max, or tangency. Empty on an ordinary slice.
    point_role: str = ""
    status: str
    solver: str
    metrics: PortfolioMetricsSnapshot
    layers: list[OptimizedLayerRow]
    constraints: list[ConstraintDiagnostic]
    return_period_contributions: list[ReturnPeriodStackRow]
    retro_stack: RetroHedgePackage | None = None
    # Dual shadow prices (LP hurdle rates in %): marginal expected profit per $1M of constraint relief
    tail_250_shadow_price_pct: float | None = None
    tail_100_shadow_price_pct: float | None = None
    capital_shadow_price_pct: float | None = None
    scenarios_evaluated: int | None = None


# Deal-stability classification thresholds (AnalyzeRe-style frontier participation stability).
# Derived strictly from the solver's actual participation vectors across feasible frontier points,
# resolved participation bounds [lb, ub], and current_share (never heuristic deal re-scoring).
#
# Per-deal rule over K feasible frontier points with shares W = [w_1, ..., w_K]:
#   1. Locked / zero-span bounds (locked or ub - lb <= 1e-6) -> UNSTABLE (not solver-decisive).
#   2. Effective tolerances scale down for narrow bands so min/max bands stay disjoint:
#        eff_bound_tol = min(STABILITY_BOUND_TOL, 0.20 * (ub - lb))
#        eff_delta_tol = min(STABILITY_DELTA_TOL, 0.20 * (ub - lb))
#   3. At each feasible frontier point k:
#        at_max[k] = w_k >= ub - eff_bound_tol
#        at_min[k] = w_k <= lb + eff_bound_tol
#        grown[k]  = w_k >= current_share + eff_delta_tol
#        shrunk[k] = w_k <= current_share - eff_delta_tol
#        grow_signal[k]   = (at_max[k] and not shrunk[k]) or grown[k]
#        shrink_signal[k] = (at_min[k] and not grown[k]) or shrunk[k]
#      grow_support   = mean(grow_signal)
#      shrink_support = mean(shrink_signal)
#   4. Dispersion over W:
#        iqr_share = Q3(W) - Q1(W)
#        std_share = pstdev(W) (ddof=0)
#      High dispersion iff iqr_share >= STABILITY_DISPERSION_IQR_CUTOFF
#                       or std_share >= STABILITY_DISPERSION_STD_CUTOFF
#   5. Final classification:
#      - High dispersion -> UNSTABLE
#      - grow_support >= STABILITY_CONSENSUS_FRACTION and shrink_support < 1 - STABILITY_CONSENSUS_FRACTION
#          -> CONSISTENT_GROW
#      - shrink_support >= STABILITY_CONSENSUS_FRACTION and grow_support < 1 - STABILITY_CONSENSUS_FRACTION
#          -> CONSISTENT_SHRINK
#      - Otherwise -> UNSTABLE
STABILITY_BOUND_TOL = 0.02
STABILITY_DELTA_TOL = 0.02
STABILITY_CONSENSUS_FRACTION = 0.70
STABILITY_DISPERSION_IQR_CUTOFF = 0.25
STABILITY_DISPERSION_STD_CUTOFF = 0.30

DealStabilityBucket = Literal["CONSISTENT_GROW", "CONSISTENT_SHRINK", "UNSTABLE"]


class DealStabilityThresholds(CamelModel):
    bound_tolerance: float = STABILITY_BOUND_TOL
    delta_tolerance: float = STABILITY_DELTA_TOL
    consensus_fraction: float = STABILITY_CONSENSUS_FRACTION
    dispersion_iqr_cutoff: float = STABILITY_DISPERSION_IQR_CUTOFF
    dispersion_std_cutoff: float = STABILITY_DISPERSION_STD_CUTOFF


class DealStabilityRow(CamelModel):
    layer_key: str
    programme_id: str
    layer_id: str
    cedent_name: str
    programme_name: str
    layer_name: str
    direction: str
    status: str = ""
    region_perils: list[str]
    classification: DealStabilityBucket
    locked: bool = False
    stability_score: float
    current_share: float
    recommended_share: float
    min_share: float
    median_share: float
    max_share: float
    mean_share: float
    std_share: float
    iqr_share: float
    bound_min_share: float
    bound_max_share: float
    median_delta_share: float
    pct_at_max: float
    pct_at_min: float
    pct_grown: float
    pct_shrunk: float
    grow_support: float
    shrink_support: float
    current_capital_m: float
    mean_optimal_capital_m: float
    current_expected_profit_m: float
    mean_optimal_expected_profit_m: float


class StabilityThemeItem(CamelModel):
    dimension: Literal["CEDENT", "REGION", "PERIL"]
    key: str
    deal_count: int
    deployed_capital_m: float
    share_of_deployed_capital_pct: float
    expected_return_m: float
    share_of_expected_return_pct: float


class StabilityBucketThemes(CamelModel):
    deal_count: int
    deployed_capital_m: float
    share_of_deployed_capital_pct: float
    expected_return_m: float
    share_of_expected_return_pct: float
    top_cedents: list[StabilityThemeItem] = []
    top_regions: list[StabilityThemeItem] = []
    top_perils: list[StabilityThemeItem] = []


class DealStabilitySummary(CamelModel):
    feasible_point_count: int
    total_point_count: int
    consistent_grow_count: int
    consistent_shrink_count: int
    unstable_count: int
    thresholds: DealStabilityThresholds
    grow_themes: StabilityBucketThemes
    shrink_themes: StabilityBucketThemes
    deals: list[DealStabilityRow]


class FrontierExplorerResponse(CamelModel):
    mode: str
    granularity: str
    view: str
    included_statuses: list[ProgrammeStatus] = []
    fund_capital_m: float = 0.0
    compute_ms: float
    initial_portfolio: PortfolioMetricsSnapshot
    initial_layers: list[OptimizedLayerRow]
    recommended_index: int
    peak_return_to_tvar_100_index: int = 0
    peak_return_to_tvar_250_index: int = 0
    peak_return_to_tvar_1000_index: int = 0
    peak_return_to_std_dev_index: int = 0
    sweep_axis: FrontierSweepAxis | None = None
    frontier: list[FrontierExplorerPoint]
    in_force_hedges: list[RetroInForceHedge] = []
    deal_stability: DealStabilitySummary | None = None
    conflicts: list[ConstraintConflict] = []
    manifest: RunManifest
    fund_assumptions: dict | None = None
    # Currency every amount is stated in, and the plan rates that got each programme there.
    currency: str = "USD"
    fx_conversions: dict[str, str] = {}


# A layer recorded at a 0% line (usual for a declined or NTU deal) is "unplaced".
_UNPLACED_SHARE = 1e-9


def _tail_count(n: int, return_period: float) -> int:
    """How many worst years make this return period.

    Half away from zero, matching the Rust kernel. Python round is half to even,
    so a count that lands on .5 was one year short of the kernel.
    """
    raw = (1.0 / float(return_period)) * float(n)
    rounded = math.floor(raw + 0.5) if raw >= 0.0 else math.ceil(raw - 0.5)
    return max(1, min(int(n), int(rounded)))


def _restate_placed_book(
    entries: list[Any],
    n_trials: int,
    programme_signed_line: float,
    *,
    with_occurrence: bool,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Placed annual loss, and the placed largest event, restated to the programme line.

    ``loss_vec`` is already the signed share, and an unplaced layer's share is zero.
    The 100% occurrence vector is scaled by that same share before the programme
    line restates the sum, so an unplaced layer does not keep its full largest event.
    """
    ann = np.zeros(n_trials, dtype=np.float64)
    occ = np.zeros(n_trials, dtype=np.float64) if with_occurrence else None
    for entry in entries:
        loss = np.asarray(entry.loss_vec, dtype=np.float64)
        if loss.shape[0] == n_trials:
            ann += loss
        if occ is None:
            continue
        src = np.asarray(entry.occ_vec_1x, dtype=np.float64)
        if src.shape[0] == n_trials:
            occ += src * float(entry.signed_line)
        elif loss.shape[0] == n_trials:
            occ += loss
    scale = 1.0 / max(float(programme_signed_line), 1e-6)
    ann *= scale
    if occ is not None:
        occ *= scale
    return ann, occ


def _deal_line_in_use(entries: list[Any]) -> float:
    """The line of an open deal: the lines in use on all its layers, weighted by limit. A layer at 0%
    counts with its limit. 0 when no layer has a line."""
    limit_100 = sum(float(e.limit_1x) for e in entries)
    if limit_100 > 1e-9:
        return sum(float(e.limit_1x) * float(e.signed_line) for e in entries) / limit_100
    return sum(float(e.signed_line) for e in entries) / len(entries) if entries else 0.0


def _highest_line(entry: Any, programme: Any, node: Any) -> float:
    """The highest line in use on a layer: on a tower, that of its highest tranche."""
    line = float(entry.signed_line)
    if programme is None or node is None or node.node_type != NodeType.CASCADING_TOWER:
        return line
    from app.services.our_share import tranche_node

    subs = [t for t in (node.params.get("layers") or []) if isinstance(t, dict)]
    # No `[line, *(...)]` here: Cython cannot compile a starred generator.
    return max([line] + [float(layer_share(programme, tranche_node(node, t))[0] or 0.0) for t in subs])


def _is_unplaced(node: GraphNodeSpec, programme_signed_line: float, programme: Any = None) -> bool:
    """True for a layer whose share, as the rollup reads it, is 0%."""
    if node.node_type not in LAYER_NODE_TYPES:
        return False
    return _layer_share_and_premium(node, programme_signed_line, programme=programme)[0] <= _UNPLACED_SHARE


def _at_full_share(node: GraphNodeSpec) -> GraphNodeSpec:
    params = dict(node.params)
    if node.node_type == NodeType.CASCADING_TOWER:
        # An unplaced tower is re-priced at 100% on every tranche, not only the first.
        params["layers"] = [{**l, "placedShare": 1.0} for l in params.get("layers") or []]
    else:
        params["placedShare"] = 1.0
    return node.model_copy(update={"params": params})


def _with_full_share(programme: ProgrammeDeal, layer_ids: frozenset[str] | set[str]) -> ProgrammeDeal:
    nodes = [_at_full_share(n) if n.node_id in layer_ids else n for n in programme.graph.nodes]
    return programme.model_copy(update={"graph": programme.graph.model_copy(update={"nodes": nodes})})


def _evaluate_for_rollup(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    view: ViewOfRisk,
    *,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    snapshot_hashes_out: dict[str, str] | None = None,
    occurrence_out: dict[str, np.ndarray] | None = None,
    pre_eval: tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray]] | None = None,
) -> tuple[ProgrammeDeal, dict[str, np.ndarray], dict[str, np.ndarray], set[str]]:
    """Evaluate a programme's graph and make its unplaced layers scalable.

    Losses come out of the graph at each layer's placed share, and the optimizer restates them to 100%
    by dividing by that share. A layer at a 0% line has no loss to restate, which would leave it with
    premium and no risk. So an unplaced layer is re-run at 100%, together with any unplaced layer
    above it, and the result replaces the zero vectors of that layer and of each Pricing Output its
    loss reaches without passing through another layer (directly, or through a combination). Every
    other node, including a held layer and whatever it feeds, keeps the vectors of the stored graph.

    Returns the programme with its unplaced layers at 100%, the annual and RIP vectors by node, and
    the ids of the unplaced layers, whose current share stays 0.
    """
    if pre_eval is not None:
        ann, rip, pre_occ = pre_eval
        if occurrence_out is not None:
            occurrence_out.update(pre_occ)
    else:
        dag_resp, out = evaluate_programme_dag(
            programme,
            yelt,
            LineageRegistry(persist=False),
            views=[view],
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            compute_metrics=False,
            need_events=False,
            need_occurrence=occurrence_out is not None,
        )
        if snapshot_hashes_out is not None:
            for k, h in dag_resp.manifest.input_hashes.items():
                if k.startswith("portfolio_snapshot:"):
                    snapshot_hashes_out[k] = h
        ann, rip = out["annual"][view.value], out["rip"][view.value]
        if occurrence_out is not None:
            occurrence_out.update(out.get("occurrence", {}).get(view.value, {}))
    unplaced = {n.node_id for n in programme.graph.nodes if _is_unplaced(n, programme.signed_line, programme=programme)}
    if not unplaced:
        return programme, ann, rip, unplaced

    nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    sources: dict[str, list[str]] = {}
    for e in programme.graph.edges:
        sources.setdefault(e.target, []).append(e.source)

    nothing: frozenset[str] = frozenset()
    above: dict[str, frozenset[str]] = {}  # every unplaced layer upstream of a node
    reached_by: dict[str, frozenset[str]] = {}  # unplaced layers whose loss reaches a node layer-free
    ann, rip = dict(ann), dict(rip)
    runs: dict[frozenset[str], dict[str, dict[str, dict[str, np.ndarray]]]] = {}
    for node_id in validate_dag_acyclic(programme.graph):
        srcs = sources.get(node_id, [])
        above[node_id] = nothing.union(*(above[s] | ({s} & unplaced) for s in srcs))
        if node_id in unplaced:
            reached_by[node_id] = frozenset({node_id})
        elif nodes_by_id[node_id].node_type in LAYER_NODE_TYPES:
            reached_by[node_id] = nothing
        else:
            reached_by[node_id] = nothing.union(*(reached_by[s] for s in srcs))
        # Only layers and Pricing Outputs roll up, so other nodes keep the stored graph's vectors.
        rolls_up = node_id in unplaced or nodes_by_id[node_id].node_type == NodeType.PRICING_OUTPUT
        if not (rolls_up and reached_by[node_id]):
            continue
        at_full = reached_by[node_id].union(*(above[z] for z in reached_by[node_id]))
        if at_full not in runs:
            _, runs[at_full] = evaluate_programme_dag(
                _with_full_share(programme, at_full),
                yelt,
                LineageRegistry(persist=False),
                views=[view],
                industry_yelt=industry_yelt,
                portfolio_unl_resolver=portfolio_unl_resolver,
                compute_metrics=False,
                need_events=False,
                need_occurrence=occurrence_out is not None,
            )
        ann[node_id] = runs[at_full]["annual"][view.value][node_id]
        rip[node_id] = runs[at_full]["rip"][view.value][node_id]
        if occurrence_out is not None:
            occurrence_out[node_id] = runs[at_full]["occurrence"][view.value][node_id]
    return _with_full_share(programme, unplaced), ann, rip, unplaced


def _stack_market_retro(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    occ_mat: np.ndarray | None,
    yelt: YeltTable,
    req: OptimizerRequest,
    ind_yelt: YeltTable | None = None,
    *,
    book_ccy: str = "USD",
) -> tuple[list[dict[str, Any]], np.ndarray, np.ndarray | None]:
    """Append suggested market covers (UNL Cat XL / Agg XL, optional Quota Share / Sidecar,
    and optional Multi-Peril Industry ILWs) co-optimized jointly with inwards lines."""
    shares = np.array([float(it["current_share"]) for it in items], dtype=np.float64)
    subject = subject_annual(items, mat, shares)
    market_items = build_market_retro_items(subject, yelt, req, items=items)
    if getattr(req, "include_retro_quota_share", False):
        qs_item = build_quota_share_retro_item(items, mat, shares, req)
        if qs_item is not None:
            market_items.append(qs_item)
    if getattr(req, "include_retro_multi_peril_ilw", False) and ind_yelt is not None:
        market_items.extend(build_multi_peril_ilw_items(ind_yelt, currency=book_ccy))
    if getattr(req, "include_retro_peril_unl", False):
        market_items.extend(build_peril_carved_unl_retro_items(items, mat, shares, yelt, req, currency=book_ccy))
    if not market_items:
        return items, mat, occ_mat
    annual_rows: list[np.ndarray] = []
    occ_rows: list[np.ndarray] = []
    for it in market_items:
        recovery = np.asarray(it.pop("recovery"), dtype=np.float64)
        annual_rows.append(-recovery)
        if occ_mat is not None:
            if it.get("retro_ilw") or it.get("retro_quota_share"):
                occ_rows.append(-recovery)
            else:
                occ_rows.append(
                    -occurrence_basis_recovery(
                        recovery,
                        subject,
                        yelt.trial_ids,
                        active_book_event_losses(yelt, items),
                        float(it.get("attachment_m") or 0.0),
                        float(it.get("cover_limit_m") or it.get("limit_1x") or 0.0),
                        str(it.get("retro_structure") or "AGGREGATE"),
                        event_ids=yelt.event_ids,
                        day_of_year=yelt.day_of_year,
                    )
                )
    mat = np.vstack([mat, np.vstack(annual_rows)]).astype(np.float32)
    if occ_mat is not None:
        occ_mat = np.vstack([occ_mat, np.vstack(occ_rows)]).astype(np.float32)
    items.extend(market_items)
    return items, mat, occ_mat


def _req_in_book_capital(
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    target_currency: str | None = None,
) -> tuple[OptimizerRequest, str]:
    """Convert `req.total_capital` and `req.max_deployed_collateral` from reporting currency (USD) into `book_ccy` (`H-10.2` / Rule 5)."""
    from app.services.currency import capital_in_currency

    book_ccy, _ = optimizer_book_fx(programmes, req, yelt, target_currency)
    updates: dict[str, Any] = {}
    cap_in_book = capital_in_currency(float(req.total_capital), book_ccy)
    if abs(cap_in_book - float(req.total_capital)) > 1e-12:
        updates["total_capital"] = cap_in_book
    if req.max_deployed_collateral is not None:
        mdc_in_book = capital_in_currency(float(req.max_deployed_collateral), book_ccy)
        if abs(mdc_in_book - float(req.max_deployed_collateral)) > 1e-12:
            updates["max_deployed_collateral"] = mdc_in_book
    if not updates:
        return req, book_ccy
    return req.model_copy(update=updates), book_ccy


def optimizer_book_fx(
    programmes: list[ProgrammeDeal],
    req: OptimizerRequest,
    yelt: YeltTable,
    target_currency: str | None = None,
) -> tuple[str, dict[str, str]]:
    """Currency the optimizer states its book in, and what it did to get each programme there.

    Same rule as the portfolio rollup: a book in one currency stays in it, a mixed book is
    converted to the reporting currency at the plan rate. The second value is ready for a
    manifest: `book_currency`, `fx_profile` and one `fx_conversion:<CCY>` per converted
    currency. It is empty when nothing was converted. An unknown currency raises CurrencyError.

    `target_currency` is the book currency worked out by a caller that holds the whole book,
    for when `programmes` is only one page of it.
    """
    from app.services.currency import book_currency, book_fx_manifest_entries, book_fx_rates, shown_currency

    allowed = set(resolve_optimizer_statuses(req.mode, req.included_statuses))
    active = [p for p in programmes if p.status in allowed]
    target = target_currency or book_currency(
        (p.currency for p in active), fallback=shown_currency(yelt.currency)
    )
    rates = book_fx_rates(active, target)
    if all(abs(rate - 1.0) <= 1e-15 for rate in rates.values()):
        return target, {}
    return target, book_fx_manifest_entries(active, target)


def _build_vectors(
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    req: OptimizerRequest,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    snapshot_hashes_out: dict[str, str] | None = None,
    *,
    build_matrix: bool = True,
    occurrence_holder: list[np.ndarray] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    target_currency: str | None = None,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Build 100%-share annual loss vectors (M x N) at either DEAL or LAYER granularity + optional retro ILW.

    `programmes` are the candidate deals; only those whose status is selected (`req.included_statuses`,
    else the mode's defaults) enter the portfolio. `all_programmes` resolves the contract a Pricing Output
    links to, and defaults to `programmes`.
    """
    items: list[dict[str, Any]] = []

    allowed = set(resolve_optimizer_statuses(req.mode, req.included_statuses))
    active_progs = [p for p in programmes if p.status in allowed]
    # Refuse a currency the rate table does not hold before any pricing, naming the programme.
    optimizer_book_fx(programmes, req, yelt, target_currency)
    link_allowed = optimizer_link_target_statuses(req.included_statuses)
    link_source = all_programmes if all_programmes is not None else {p.programme_id: p for p in programmes}
    link_targets = {pid: p for pid, p in link_source.items() if p.status in link_allowed}

    fallback_unl_cache: dict[str, tuple[np.ndarray, str]] = {}

    def _effective_unl_resolver(scope: PortfolioScope, v: ViewOfRisk) -> tuple[np.ndarray, str]:
        if portfolio_unl_resolver is not None:
            return portfolio_unl_resolver(scope, v)
        key = f"{scope.cache_token()}:{v.value}"
        if key not in fallback_unl_cache:
            pool = select_snapshot_candidates(
                list(link_source.values()),
                as_of_date=scope.as_of_date,
                exclude_programme_id=scope.exclude_programme_id,
            )
            included = apply_scope(pool, scope)
            industry = ind_yelt if any(is_ilw_programme(d.structure, d.instrument) for d in included) else None
            if len(fallback_unl_cache) >= 4:
                fallback_unl_cache.pop(next(iter(fallback_unl_cache)))
            fallback_unl_cache[key] = compute_unl_portfolio_events(
                included,
                yelt,
                v,
                all_deals=link_source,
                as_of_date=scope.as_of_date,
                industry_yelt=industry,
                scope_token=scope.cache_token(),
                yelt_by_sim_id=yelt_by_sim_id,
            )
        return fallback_unl_cache[key]

    is_layer_mode = req.granularity == "LAYER"
    has_ilw_cand = bool(req.include_retro_ilw_candidate and req.retro_ilw_limit_m > 0)

    # Evaluate programmes one at a time, extracting each programme's rollup layers immediately
    # so we never hold all programmes' full annual+RIP dicts simultaneously in RAM.
    # Programmes that cross-link another contract (or are cross-linked) are handled in a tiny second pass.
    cross_linked_targets: set[str] = set()
    cross_linkers: set[str] = set()
    for p in active_progs:
        for n in p.graph.nodes:
            if n.node_type == NodeType.PRICING_OUTPUT:
                cid = str(n.params.get("contractId") or "").strip()
                if cid and cid != p.programme_id:
                    cross_linkers.add(p.programme_id)
                    cross_linked_targets.add(cid)
    deferred_ids = cross_linkers | cross_linked_targets

    rollup_entries: list[Any] = []
    deferred_progs: list[ProgrammeDeal] = []
    deferred_ann: dict[str, dict[str, np.ndarray]] = {}
    deferred_rip: dict[str, dict[str, np.ndarray]] = {}
    deferred_occ: dict[str, dict[str, np.ndarray]] = {}
    unplaced_layers: set[tuple[str, str]] = set()
    need_occ = occurrence_holder is not None and build_matrix

    fits_by_programme = None
    if req.view == ViewOfRisk.ADJUSTED:
        from app.engine.experience_blend import load_fit_map

        fits_by_programme = load_fit_map(p.programme_id for p in active_progs)

    # Stream initial DAG evaluations across Rayon-parallel fused batches (dead-output elision skips
    # unused per-event arrays completely). Deals with PORTFOLIO_ROLLUP nodes use `_evaluate_for_rollup`
    # directly so snapshot lineage hashes are captured verbatim.
    opt_jobs: list[tuple[ProgrammeDeal, YeltTable, ViewOfRisk, YeltTable | None]] = [
        (p, _resolve_prog_yelt(p, yelt, yelt_by_sim_id, ind_yelt), req.view, ind_yelt)
        for p in active_progs
    ]
    batch_candidates_idx: list[int] = [
        i
        for i, (p, _py, _v, _ind) in enumerate(opt_jobs)
        if not any(n.node_type == NodeType.PORTFOLIO_ROLLUP for n in p.graph.nodes)
    ]
    batch_jobs_subset = [opt_jobs[i] for i in batch_candidates_idx]

    def _finish_opt_prog(
        p: ProgrammeDeal,
        prog_yelt: YeltTable,
        pre_eval: tuple[dict[str, np.ndarray], dict[str, np.ndarray], dict[str, np.ndarray]] | None,
    ) -> None:
        needs_unl = any(n.node_type == NodeType.PORTFOLIO_ROLLUP for n in p.graph.nodes)
        occ_bucket: dict[str, np.ndarray] | None = {} if need_occ else None
        restated, ann, rip, unplaced = _evaluate_for_rollup(
            p,
            prog_yelt,
            req.view,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_effective_unl_resolver if needs_unl else None,
            snapshot_hashes_out=snapshot_hashes_out,
            occurrence_out=occ_bucket,
            pre_eval=pre_eval,
        )
        unplaced_layers.update((p.programme_id, layer_id) for layer_id in unplaced)
        if p.programme_id in deferred_ids:
            deferred_progs.append(restated)
            deferred_ann[p.programme_id] = ann
            deferred_rip[p.programme_id] = rip
            if occ_bucket is not None:
                deferred_occ[p.programme_id] = occ_bucket
        else:
            local_entries = extract_rollup_layers(
                [restated],
                {p.programme_id: ann},
                {p.programme_id: rip},
                all_programmes=link_targets,
                include_1x=True,
                include_placed=not is_layer_mode,
                include_rip_vecs=build_matrix,
                consume_maps=True,
                occ_by_prog={p.programme_id: occ_bucket} if occ_bucket is not None else None,
                kernel_maps=True,
            )
            rollup_entries.extend(local_entries)

    # Stream batched deals immediately as chunks finish, then evaluate any PORTFOLIO_ROLLUP hedges.
    # Preserves deterministic `active_progs` order by processing non-UNL batches first only if all
    # are non-UNL; otherwise interleave in exact `active_progs` order using a chunked iterator.
    batch_iter = evaluate_programmes_batch_rust(
        batch_jobs_subset,
        need_events=False,
        need_rollup_events=False,
        need_occurrence=need_occ,
        fault_scope=((job[0], job[1]) for job in opt_jobs),
    )
    batch_idx_set = set(batch_candidates_idx)
    for i, (p, prog_yelt, _v, _ind) in enumerate(opt_jobs):
        if i in batch_idx_set:
            _sub_idx, ann_m, rip_m, _ev_m, occ_m = next(batch_iter)
            _finish_opt_prog(p, prog_yelt, (ann_m, rip_m, occ_m))
        else:
            _finish_opt_prog(p, prog_yelt, None)

    if deferred_progs:
        rollup_entries.extend(
            extract_rollup_layers(
                deferred_progs,
                deferred_ann,
                deferred_rip,
                all_programmes=link_targets,
                include_1x=True,
                include_placed=not is_layer_mode,
                include_rip_vecs=build_matrix,
                consume_maps=True,
                occ_by_prog=deferred_occ if need_occ else None,
                kernel_maps=True,
            )
        )
        deferred_ann.clear()
        deferred_rip.clear()
        deferred_occ.clear()

    # State every layer in the book currency before anything is summed or compared.
    from app.services.currency import book_fx_rates as _book_fx_rates, convert_rollup_entries as _convert_entries

    book_ccy, _fx_lineage = optimizer_book_fx(programmes, req, yelt, target_currency)
    ccy_by_pid = {pid: p.currency for pid, p in link_source.items()}
    ccy_by_pid.update({p.programme_id: p.currency for p in active_progs})
    entry_fx = _convert_entries(rollup_entries, ccy_by_pid, book_ccy)
    # Deal mode reads the deposit and limit off the programme, so those need the rate too.
    prog_fx = _book_fx_rates(active_progs, book_ccy)

    # Identify programmes without real loss data: blank sim_set_id OR unresolvable missing table
    # (`content_hash == "blank-yelt"`), excluding PORTFOLIO_ROLLUP hedges priced on the UNL snapshot (`H-11.3`).
    resolved_blank: set[str] = set()
    for p, py, _v, _ind in opt_jobs:
        uses_snapshot = any(n.node_type == NodeType.PORTFOLIO_ROLLUP for n in p.graph.nodes)
        if uses_snapshot:
            continue
        if not str(getattr(p, "sim_set_id", "") or "").strip() or getattr(py, "content_hash", "") == "blank-yelt":
            resolved_blank.add(p.programme_id)
    blank_loss = resolved_blank
    programmes_by_id = {p.programme_id: p for p in active_progs}
    nodes_by_prog = {p.programme_id: {n.node_id: n for n in p.graph.nodes} for p in active_progs}
    for entry in rollup_entries:
        src_pid = getattr(entry, "source_programme_id", "") or entry.programme_id
        entry.no_loss_data = (entry.programme_id in blank_loss) or (src_pid in blank_loss)
        if (
            (entry.programme_id, entry.layer_id) not in unplaced_layers
            and float(entry.signed_line or 0.0) > _UNPLACED_SHARE
        ):
            continue
        # The loss was restated at 100% because the placed share is 0. A quoted
        # deal can still have an estimated line. That line is the participation.
        # A deal with no share at all stays at 0, not 100%.
        prog = programmes_by_id.get(entry.programme_id)
        node = nodes_by_prog.get(entry.programme_id, {}).get(entry.layer_id)
        share = None
        if prog is not None and node is not None:
            share, _, _ = layer_share(prog, node)
        if share is not None and share > _UNPLACED_SHARE:
            entry.signed_line = float(share)
            entry.limit = float(entry.limit_1x) * float(share)
            entry.premium = float(entry.prem_1x) * float(share)
            entry.expected_rip = float(entry.expected_rip_1x) * float(share)
            if len(entry.loss_vec_1x):
                entry.loss_vec = np.asarray(entry.loss_vec_1x, dtype=np.float64) * float(share)
        else:
            entry.signed_line = 0.0
            entry.limit = 0.0
            entry.premium = 0.0
            entry.expected_rip = 0.0
            if len(entry.loss_vec):
                entry.loss_vec = np.zeros_like(entry.loss_vec_1x)

    occ_mat: np.ndarray | None = None
    if is_layer_mode:
        total_rows = len(rollup_entries) + (1 if has_ilw_cand else 0)
        mat = np.empty((total_rows, yelt.num_trials), dtype=np.float32) if build_matrix else np.zeros((0, 0), dtype=np.float32)
        if need_occ:
            occ_mat = np.empty((total_rows, yelt.num_trials), dtype=np.float32)
        row_idx = 0
        for i in range(len(rollup_entries)):
            entry = rollup_entries[i]
            rollup_entries[i] = None
            loss_1x = entry.loss_vec_1x
            raw_model_el_1x = float(np.mean(loss_1x))
            max_valid_share: float | None = None
            if entry.signed_line > _UNPLACED_SHARE and not signed_line_only(programmes_by_id.get(entry.programme_id) or entry):
                # Tranches of an open tower on different lines: the premium goes on the line that
                # the loss and limit are on. Cap `max_valid_share` at `current_share / max(tranche_shares)`
                # so scaling `w` never exceeds 100% share or 100% legal limit/premium on any tranche (`C-04.2`).
                if abs(entry.premium - entry.prem_1x * entry.signed_line) > 1e-9:
                    entry.prem_1x = entry.premium / entry.signed_line
                t_prog = programmes_by_id.get(entry.programme_id)
                t_node = nodes_by_prog.get(entry.programme_id, {}).get(entry.layer_id)
                top = _highest_line(entry, t_prog, t_node)
                if top > float(entry.signed_line) + 1e-9:
                    max_valid_share = min(1.0, float(entry.signed_line) / top)
            entry_prog = programmes_by_id.get(getattr(entry, "source_programme_id", "") or "") or programmes_by_id.get(entry.programme_id)
            el_1x = _adjusted_mean_el(
                entry,
                raw_model_el_1x,
                1.0,
                req.view,
                fits_by_programme,
                active_vendor=getattr(entry_prog, "active_model_view", None),
                fx=entry_fx.get((entry.programme_id, entry.layer_id), 1.0),
            )
            rip_1x = _adjusted_mean_rip(
                entry,
                float(entry.expected_rip_1x),
                raw_model_el_1x,
                el_1x,
                1.0,
                req.view,
            )
            lkey = f"{entry.programme_id}::{entry.layer_id}"
            # Hedge capital and the HiGHS item use limit 0. contract_limit_1x is the
            # treaty limit for the participation list only.
            contract_lim = float(entry.limit_1x)
            lim_1x = 0.0 if entry.is_hedge else contract_lim
            cap_1x = deployed_capital_m(entry.limit_1x, entry.prem_1x, is_hedge=entry.is_hedge)
            net_inc_1x, prof_1x = _income_and_profit(
                entry.prem_1x, rip_1x, el_1x, entry.is_hedge, float(entry.brokerage_pct)
            )
            rol_pct = (entry.prem_1x / lim_1x) * 100.0 if lim_1x > 1e-9 else 0.0
            adequacy_mult = (entry.prem_1x / el_1x) if (not entry.is_hedge and el_1x > 1e-9) else None
            sa_roc_pct = (prof_1x / cap_1x) * 100.0 if cap_1x > 1e-9 else 0.0
            items.append({
                "layer_key": lkey,
                "programme_id": entry.programme_id,
                "layer_id": entry.layer_id,
                "cedent_name": entry.cedent_name,
                "programme_name": entry.programme_name,
                "layer_name": entry.layer_name,
                "direction": entry.direction,
                "status": entry.status,
                "current_share": entry.signed_line,
                "limit_1x": lim_1x,
                "contract_limit_1x": contract_lim,
                "prem_1x": entry.prem_1x,
                "net_income_1x": net_inc_1x,
                "capital_1x": cap_1x,
                "el_1x": el_1x,
                "no_loss_data": bool(getattr(entry, "no_loss_data", False)),
                "profit_1x": prof_1x,
                "rol_pct": rol_pct,
                "adequacy_multiple": adequacy_mult,
                "standalone_roc_pct": sa_roc_pct,
                "layer_structure": entry.layer_structure,
                "attachment_1x_m": entry.attachment_1x_m,
                "region_perils": entry.region_perils,
                **({"max_valid_share": max_valid_share} if max_valid_share is not None else {}),
            })
            if build_matrix:
                _attach_rip_profit(items[-1], entry.rip_vec_1x, yelt.num_trials, is_hedge=entry.is_hedge)
            if build_matrix:
                if entry.is_hedge:
                    mat[row_idx] = -loss_1x
                else:
                    mat[row_idx] = loss_1x
                if occ_mat is not None:
                    src = entry.occ_vec_1x
                    if len(src) == mat.shape[1]:
                        occ_mat[row_idx] = -src if entry.is_hedge else src
                    else:
                        occ_mat[row_idx] = mat[row_idx]
            row_idx += 1
            del entry, loss_1x
        rollup_entries.clear()
    else:
        by_prog: dict[str, list] = {}
        for entry in rollup_entries:
            by_prog.setdefault(entry.programme_id, []).append(entry)
        rollup_entries.clear()
        active_with_entries = [p for p in active_progs if by_prog.get(p.programme_id)]
        total_rows = len(active_with_entries) + (1 if has_ilw_cand else 0)
        mat = np.empty((total_rows, yelt.num_trials), dtype=np.float32) if build_matrix else np.zeros((0, 0), dtype=np.float32)
        if need_occ:
            occ_mat = np.empty((total_rows, yelt.num_trials), dtype=np.float32)
        row_idx = 0
        for p in active_with_entries:
            p_entries = by_prog.pop(p.programme_id)
            ann_total = np.zeros(yelt.num_trials, dtype=np.float64)
            occ_total = np.zeros(yelt.num_trials, dtype=np.float64) if need_occ else None
            # An open deal is restated from its layers, each on the line in use. Any other deal
            # has only its signed line.
            open_deal = not signed_line_only(p)
            deal_line = _deal_line_in_use(p_entries) if open_deal else p.signed_line
            deal_nodes = nodes_by_prog.get(p.programme_id, {})
            top_line = max((_highest_line(e, p, deal_nodes.get(e.layer_id)) for e in p_entries), default=0.0)
            no_line_held = deal_line <= _UNPLACED_SHARE or all(
                entry.signed_line <= _UNPLACED_SHARE for entry in p_entries
            )
            if no_line_held:
                for entry in p_entries:
                    ann_total += entry.loss_vec_1x
                    if occ_total is not None:
                        src = entry.occ_vec_1x
                        occ_total += src if len(src) == yelt.num_trials else entry.loss_vec_1x
                loss_1x = ann_total
                rip_1x = sum(entry.expected_rip_1x for entry in p_entries)
                prem_1x = sum(entry.prem_1x for entry in p_entries)
                lim_1x = sum(entry.limit_1x for entry in p_entries)
                cap_1x = sum(deployed_capital_m(entry.limit_1x, entry.prem_1x, is_hedge=entry.is_hedge) for entry in p_entries)
                premium_entries = p_entries
            else:
                scale = 1.0 / max(deal_line, 1e-6)
                ann_total, placed_occ = _restate_placed_book(
                    p_entries,
                    yelt.num_trials,
                    deal_line,
                    with_occurrence=occ_total is not None,
                )
                if placed_occ is not None:
                    occ_total = placed_occ
                loss_1x = ann_total
                placed = [entry for entry in p_entries if entry.signed_line > _UNPLACED_SHARE]
                # A partly placed deal prices only the layers that were placed.
                # A fully placed deal keeps the programme deposit and limit, which can
                # differ from the sum of the layer deposits.
                if open_deal:
                    rip_1x = sum(entry.expected_rip for entry in placed) * scale
                    prem_1x = sum(entry.premium for entry in placed) * scale
                    lim_1x = sum(entry.limit for entry in placed) * scale
                    cap_1x = sum(deployed_capital_m(entry.limit, entry.premium, is_hedge=entry.is_hedge) for entry in placed) * scale
                    premium_entries = placed
                elif 0 < len(placed) < len(p_entries):
                    rip_1x = sum(entry.expected_rip_1x for entry in placed)
                    prem_1x = sum(entry.prem_1x for entry in placed)
                    lim_1x = sum(entry.limit_1x for entry in placed)
                    cap_1x = sum(
                        deployed_capital_m(entry.limit_1x, entry.prem_1x, is_hedge=entry.is_hedge) for entry in placed
                    )
                    premium_entries = placed
                else:
                    rip_1x = sum(entry.expected_rip for entry in p_entries) * scale
                    prem_1x = float(p.deposit_premium) * prog_fx.get(p.programme_id, 1.0)
                    lim_1x = float(p.limit) * prog_fx.get(p.programme_id, 1.0)
                    cap_1x = sum(deployed_capital_m(entry.limit, entry.premium, is_hedge=entry.is_hedge) for entry in p_entries) * scale
                    premium_entries = p_entries
            el_model = float(np.mean(loss_1x))
            blend_extra = 0.0
            rip_blend_extra = 0.0
            if no_line_held:
                for entry in p_entries:
                    model = float(np.mean(entry.loss_vec_1x)) if len(entry.loss_vec_1x) else 0.0
                    entry_src_prog = programmes_by_id.get(getattr(entry, "source_programme_id", "") or "") or p
                    blended_l = _adjusted_mean_el(
                        entry,
                        model,
                        1.0,
                        req.view,
                        fits_by_programme,
                        active_vendor=getattr(entry_src_prog, "active_model_view", None),
                        fx=entry_fx.get((entry.programme_id, entry.layer_id), 1.0),
                    )
                    blend_extra += blended_l - model
                    rip_blend_extra += (
                        _adjusted_mean_rip(entry, float(entry.expected_rip_1x), model, blended_l, 1.0, req.view)
                        - float(entry.expected_rip_1x)
                    )
            else:
                placed_scale = 1.0 / max(deal_line, 1e-6)
                partly_placed = not open_deal and 0 < len(placed) < len(p_entries)
                for entry in p_entries:
                    if entry.signed_line <= _UNPLACED_SHARE:
                        continue
                    model = float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
                    sh = float(entry.signed_line)
                    entry_src_prog = programmes_by_id.get(getattr(entry, "source_programme_id", "") or "") or p
                    blended = _adjusted_mean_el(
                        entry,
                        model,
                        sh,
                        req.view,
                        fits_by_programme,
                        active_vendor=getattr(entry_src_prog, "active_model_view", None),
                        fx=entry_fx.get((entry.programme_id, entry.layer_id), 1.0),
                    )
                    entry_scale = (1.0 / max(sh, 1e-6)) if partly_placed else placed_scale
                    blend_extra += (blended - model) * entry_scale
                    blended_rip = _adjusted_mean_rip(entry, float(entry.expected_rip), model, blended, sh, req.view)
                    rip_blend_extra += (blended_rip - float(entry.expected_rip)) * entry_scale
            el_1x = max(0.0, el_model + blend_extra)
            rip_1x = max(0.0, rip_1x + rip_blend_extra)
            p_dir = p.direction.value if hasattr(p.direction, "value") else str(p.direction)
            p_is_hedge = bool(getattr(p, "is_hedge", False))
            contract_lim = float(lim_1x)
            eff_lim_1x = 0.0 if p_is_hedge else contract_lim
            deal_brokerage = 0.0 if p_is_hedge else _brokerage_rate(premium_entries, on_our_line=open_deal and not no_line_held)
            net_inc_1x, prof_1x = _income_and_profit(prem_1x, rip_1x, el_1x, p_is_hedge, deal_brokerage)
            rol_pct = (prem_1x / eff_lim_1x) * 100.0 if eff_lim_1x > 1e-9 else 0.0
            adequacy_mult = (prem_1x / el_1x) if (not p_is_hedge and el_1x > 1e-9) else None
            sa_roc_pct = (prof_1x / cap_1x) * 100.0 if cap_1x > 1e-9 else 0.0
            first_struct = p_entries[0].layer_structure if p_entries else "OCCURRENCE"
            atts = [e.attachment_1x_m for e in p_entries if e.attachment_1x_m is not None]
            min_att = min(atts) if atts else None
            items.append({
                "layer_key": p.programme_id,
                "programme_id": p.programme_id,
                "layer_id": p.programme_id,
                "cedent_name": p.cedent_name,
                "programme_name": p.programme_name,
                "layer_name": p.programme_name,
                "direction": p_dir,
                "status": p.status.value,
                "current_share": 0.0 if no_line_held else deal_line,
                # Layers on different lines move together, so the highest one reaches 100% first.
                **(
                    {"max_valid_share": min(1.0, deal_line / top_line)}
                    if open_deal and not no_line_held and top_line > deal_line + 1e-9
                    else {}
                ),
                "limit_1x": eff_lim_1x,
                "contract_limit_1x": contract_lim,
                "prem_1x": prem_1x,
                "net_income_1x": net_inc_1x,
                "capital_1x": cap_1x,
                "el_1x": el_1x,
                "no_loss_data": p.programme_id in blank_loss,
                "profit_1x": prof_1x,
                "rol_pct": rol_pct,
                "adequacy_multiple": adequacy_mult,
                "standalone_roc_pct": sa_roc_pct,
                "layer_structure": first_struct,
                "attachment_1x_m": min_att,
                "region_perils": p.region_perils,
            })
            if build_matrix:
                rip_acc = np.zeros(yelt.num_trials, dtype=np.float64)
                rip_used = False
                if no_line_held:
                    for entry in p_entries:
                        src = np.asarray(entry.rip_vec_1x, dtype=np.float64)
                        if src.shape[0] == yelt.num_trials:
                            rip_acc += src
                            rip_used = True
                else:
                    placed_scale = 1.0 / max(deal_line, 1e-6)
                    for entry in p_entries:
                        if entry.signed_line <= _UNPLACED_SHARE:
                            continue
                        src = np.asarray(entry.rip_vec, dtype=np.float64)
                        if src.shape[0] != yelt.num_trials:
                            src = np.asarray(entry.rip_vec_1x, dtype=np.float64) * float(entry.signed_line)
                        if src.shape[0] == yelt.num_trials:
                            rip_acc += src
                            rip_used = True
                    rip_acc *= placed_scale
                if rip_used:
                    _attach_rip_profit(items[-1], rip_acc, yelt.num_trials, is_hedge=p_is_hedge)
            if build_matrix:
                if p_is_hedge:
                    mat[row_idx] = -loss_1x
                else:
                    mat[row_idx] = loss_1x
                if occ_mat is not None and occ_total is not None:
                    occ_mat[row_idx] = -occ_total if p_is_hedge else occ_total
            row_idx += 1
            del p_entries, loss_1x

    if has_ilw_cand:
        ilw_req = IlwPriceRequest(
            name="Candidate Retro FL ILW",
            industry_sim_set_id=ind_yelt.sim_set_id,
            region_perils=["US-FL-WS"],
            trigger_type=IlwTriggerType.BINARY,
            trigger_bn=req.retro_ilw_trigger_bn,
            limit_m=req.retro_ilw_limit_m,
            rol=req.retro_ilw_rol,
            direction=ContractDirection.EXTERNAL_RETRO,
            portfolio_view=req.view,
        )
        payout, _, _ = evaluate_ilw_trial_payouts(ind_yelt, ilw_req)
        prem_ilw = req.retro_ilw_limit_m * req.retro_ilw_rol
        el_ilw = float(np.mean(payout))
        ilw_label = f"Retro FL ${req.retro_ilw_trigger_bn:g}B Binary ILW"
        cap_ilw = deployed_capital_m(0.0, prem_ilw, is_hedge=True)
        prof_ilw = el_ilw - prem_ilw
        items.append({
            "layer_key": "cand-retro-ilw-fl",
            "programme_id": "cand-retro-ilw-fl",
            "layer_id": "cand-retro-ilw-fl",
            "cedent_name": "ILW Market Hedge",
            "programme_name": ilw_label,
            "layer_name": ilw_label,
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": 0.0,
            # Display only. limit_1x stays 0, so this hedge is still priced at a zero solver limit.
            "contract_limit_1x": float(req.retro_ilw_limit_m),
            "prem_1x": prem_ilw,
            "net_income_1x": -prem_ilw,
            "capital_1x": cap_ilw,
            "el_1x": el_ilw,
            "profit_1x": prof_ilw,
            "rol_pct": req.retro_ilw_rol * 100.0,
            "adequacy_multiple": None,
            "standalone_roc_pct": (prof_ilw / cap_ilw) * 100.0 if cap_ilw > 1e-9 else 0.0,
            "layer_structure": "ILW",
            "attachment_1x_m": None,
            # Display only. Billions of industry loss, not retention and not client or portfolio TIV.
            "industry_trigger_bn": float(req.retro_ilw_trigger_bn),
            "region_perils": ["US-FL-WS"],
        })
        if build_matrix:
            mat[row_idx] = -payout
            if occ_mat is not None:
                occ_mat[row_idx] = mat[row_idx]
        row_idx += 1

    if req.suggest_retro_from_market and build_matrix and mat.size:
        items, mat, occ_mat = _stack_market_retro(items, mat, occ_mat, yelt, req, ind_yelt=ind_yelt, book_ccy=book_ccy)

    if occurrence_holder is not None and occ_mat is not None:
        occurrence_holder.append(occ_mat)
    return items, mat


def list_optimizable_layers(
    *,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    view: ViewOfRisk = ViewOfRisk.ADJUSTED,
    mode: OptimizerMode = "FORWARD_PLANNING",
    included_statuses: list[ProgrammeStatus] | None = None,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    target_currency: str | None = None,
) -> list[OptimizerLayerCatalogItem]:
    """Return every layer-level decision variable with 1x economics and default participation bounds.

    Money is in the book currency. Pass `target_currency` when `programmes` is one page of a
    bigger book, so a layer shows the same money whatever else is on the page.
    """
    req = OptimizerRequest(
        mode=mode,
        granularity="LAYER",
        view=view,
        include_retro_ilw_candidate=False,
        included_statuses=included_statuses,
    )
    items, _ = _build_vectors(
        programmes,
        yelt,
        ind_yelt,
        req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        build_matrix=False,
        yelt_by_sim_id=yelt_by_sim_id,
        target_currency=target_currency,
    )
    currency, _ = optimizer_book_fx(programmes, req, yelt, target_currency)
    out: list[OptimizerLayerCatalogItem] = []
    for it in items:
        display_lim = float(it.get("contract_limit_1x", it["limit_1x"]))
        # Use `contract_limit_1x` (not solver `limit_1x` which is 0 on hedges) so hedges keep their true ROL (`H-11.3`).
        rol_pct = (
            (it["prem_1x"] / display_lim) * 100.0
            if display_lim > 1e-9
            else float(it.get("rol_pct") or 0.0)
        )
        cap_1x = _item_capital_1x(it)
        adeq = it.get("adequacy_multiple")
        att = it.get("attachment_1x_m")
        sa_roc = it.get("standalone_roc_pct")
        if sa_roc is None:
            sa_roc = (float(it["profit_1x"]) / cap_1x) * 100.0 if cap_1x > 1e-9 else 0.0
        unknown_loss = bool(it.get("no_loss_data"))
        out.append(
            OptimizerLayerCatalogItem(
                layer_key=it["layer_key"],
                programme_id=it["programme_id"],
                layer_id=it["layer_id"],
                cedent_name=it["cedent_name"],
                programme_name=it["programme_name"],
                layer_name=it["layer_name"],
                direction=it["direction"],
                status=it["status"],
                region_perils=it["region_perils"],
                current_share=round(it["current_share"], 4),
                limit_1x_m=round(display_lim, 4),
                premium_1x_m=round(it["prem_1x"], 4),
                capital_1x_m=round(cap_1x, 4),
                el_1x_m=None if unknown_loss else round(it["el_1x"], 4),
                no_loss_data=unknown_loss,
                expected_profit_1x_m=None if unknown_loss else round(it["profit_1x"], 4),
                rol_pct=round(rol_pct, 2),
                layer_structure=str(it.get("layer_structure") or "OCCURRENCE"),
                attachment_1x_m=round(float(att), 4) if att is not None else None,
                adequacy_multiple=round(float(adeq), 3) if adeq is not None else None,
                standalone_roc_pct=round(float(sa_roc), 2),
                default_min_share=0.0,
                default_max_share=1.0,
                currency=currency,
            )
        )
    del items
    _trim_memory()
    return out


def return_on_collateral_pct(profit_m: float, collateral_m: float) -> float:
    """Expected underwriting profit as a percent of trust collateral.

    Trust collateral is the cash posted for the line: max(0, limit − premium) on an
    assumed deal, or the premium paid on a hedge. This is not return on fund capital,
    which spreads (profit + a 3% yield on the whole fund) over Fund Capital.
    """
    if collateral_m <= 1e-6:
        return 0.0
    return (profit_m / collateral_m) * 100.0


def _item_capital_1x(it: dict[str, Any]) -> float:
    """Per-100%-share deployed capital needed for an optimizer item: max(0, limit - premium) for assumed, max(0, premium) for hedges."""
    if "capital_1x" in it:
        return float(it["capital_1x"])
    return deployed_capital_m(
        float(it.get("limit_1x", 0.0)),
        float(it.get("prem_1x", 0.0)),
        is_hedge=is_hedge_direction(it.get("direction", "ASSUMED")),
    )


def _item_net_income_1x(it: dict[str, Any]) -> float:
    """Per-100%-share net underwriting income before losses (signed premium + expected RIP)."""
    if "net_income_1x" in it:
        return float(it["net_income_1x"])
    is_hedge = is_hedge_direction(it.get("direction", "ASSUMED"))
    el = float(it.get("el_1x", 0.0))
    prof = float(it.get("profit_1x", 0.0))
    return (prof - el) if is_hedge else (prof + el)


def _retro_credit_fraction(req: Any = None, pct: float | None = None) -> float:
    raw = pct if pct is not None else getattr(req, "retro_collateral_credit_pct", 0.0)
    return max(0.0, min(1.0, float(raw or 0.0) / 100.0))


def _item_capital_after_retro_credit(it: dict[str, Any], credit: float) -> float:
    """Deployed capital net of the rated-retro collateral credit.

    The percentage applies to market XL covers. Industry ILW posts its own collateral.
    Quota share releases assumed collateral inside capital_1x, so it is not credited again.
    """
    c1x = _item_capital_1x(it)
    if credit <= 0.0 or not it.get("retro_market") or it.get("retro_ilw") or it.get("retro_quota_share"):
        return c1x
    cover_lim = float(it.get("cover_limit_m") or it.get("contract_limit_1x") or 0.0)
    return c1x - credit * cover_lim


def _deployed_collateral(items: list[dict[str, Any]], weights: np.ndarray, credit: float = 0.0) -> float:
    return float(
        sum(float(weights[i]) * _item_capital_after_retro_credit(items[i], credit) for i in range(len(items)))
    )


def _tail_indices(port_loss: np.ndarray, return_period: float, metric: str) -> np.ndarray:
    """Trials that define VaR or TVaR. VaR is the least severe of that tail."""
    n = int(port_loss.shape[0])
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    k = _tail_count(n, float(return_period))
    if k >= n:
        chosen = np.arange(n, dtype=np.int64)
    else:
        chosen = np.argpartition(port_loss, n - k)[n - k :]
    if str(metric).upper() == "VAR":
        return np.asarray([int(chosen[int(np.argmin(port_loss[chosen]))])], dtype=np.int64)
    return np.asarray(chosen, dtype=np.int64)


def _rip_income_shift(
    items: list[dict[str, Any]],
    port_loss: np.ndarray,
    return_period: float,
    metric: str,
) -> np.ndarray:
    """Replace each item's expected RIP with RIP on the VaR or TVaR trials.

    Zero when the item has no per-trial RIP. The stored row is already signed:
    positive income on an assumed line, negative on a hedge.
    """
    n = int(port_loss.shape[0])
    shift = np.zeros(len(items), dtype=np.float64)
    if n == 0:
        return shift
    idx = _tail_indices(port_loss, return_period, metric)
    if idx.size == 0:
        return shift
    for i, it in enumerate(items):
        row = it.get("rip_profit_1x")
        if row is None:
            continue
        arr = np.asarray(row, dtype=np.float64)
        if arr.shape[0] != n:
            continue
        shift[i] = float(np.mean(arr[idx])) - float(np.mean(arr))
    return shift


def _return_period_roc_pct(
    *,
    net_income: float,
    yield_m: float,
    loss_rp: float,
    total_capital: float,
    items: list[dict[str, Any]],
    weights: np.ndarray,
    port_loss: np.ndarray,
    return_period: float,
    metric: str,
) -> float:
    if total_capital <= 1e-9:
        return 0.0
    shift = float(np.dot(np.asarray(weights, dtype=np.float64), _rip_income_shift(items, port_loss, return_period, metric)))
    return ((net_income + shift + yield_m - loss_rp) / total_capital) * 100.0


def _income_with_tail_rip(
    net_income_1x: np.ndarray,
    items: list[dict[str, Any]],
    port_loss: np.ndarray,
    return_period: float,
    metric: str,
) -> np.ndarray:
    return np.asarray(net_income_1x, dtype=np.float64) + _rip_income_shift(items, port_loss, return_period, metric)


def _portfolio_rip_vec(items: list[dict[str, Any]], weights: np.ndarray, n_trials: int) -> np.ndarray:
    acc = np.zeros(int(n_trials), dtype=np.float64)
    for i, it in enumerate(items):
        row = it.get("rip_profit_1x")
        if row is None:
            continue
        arr = np.asarray(row, dtype=np.float64)
        if arr.shape[0] != n_trials:
            continue
        w = float(weights[i])
        if abs(w) <= 1e-15:
            continue
        acc += w * arr
    return acc


def _income_and_profit(
    prem_1x: float,
    rip_1x: float,
    el_1x: float,
    is_hedge: bool,
    brokerage_pct: float,
) -> tuple[float, float]:
    """Net income and expected profit. Gross premium stays on the item; brokerage is deducted here."""
    rate = 0.0 if is_hedge else max(0.0, float(brokerage_pct))
    net_prem = float(prem_1x) * (1.0 - rate)
    net_inc = (-net_prem - rip_1x) if is_hedge else (net_prem + rip_1x)
    profit = (el_1x - net_prem - rip_1x) if is_hedge else (net_prem + rip_1x - el_1x)
    return net_inc, profit


def _brokerage_rate(entries: list[Any], *, on_our_line: bool = False) -> float:
    prem = 0.0
    cash = 0.0
    for entry in entries:
        if getattr(entry, "is_hedge", False):
            continue
        layer_prem = float(entry.premium if on_our_line else entry.prem_1x)
        prem += layer_prem
        cash += layer_prem * float(getattr(entry, "brokerage_pct", 0.0) or 0.0)
    if prem <= 1e-12:
        return 0.0
    return cash / prem


def _adjusted_mean_el(
    entry: Any,
    model_el: float,
    share: float,
    view: ViewOfRisk,
    fits: dict | None,
    *,
    active_vendor: str | None = None,
    fx: float = 1.0,
) -> float:
    """Blend the modelled loss with the saved experience mix.

    `fx` is the rate that restated `model_el` in book currency. The saved mix is in the
    programme's own currency, so the blend is done there and the answer is restated.
    """
    if getattr(entry, "is_hedge", False) or view != ViewOfRisk.ADJUSTED or not fits or share <= 1e-12:
        return model_el
    from app.engine.experience_blend import economics_from_candidates, rollup_mix_keys

    return float(
        economics_from_candidates(
            rollup_mix_keys(entry, entry.programme_id),
            model_el / fx,
            share,
            fits,
            active_vendor=active_vendor,
            rates={entry.programme_id: entry.owner_mix_rate},
        )
        * fx
    )


def _adjusted_mean_rip(
    entry: Any,
    model_rip: float,
    model_el: float,
    blended_el: float,
    share: float,
    view: ViewOfRisk,
) -> float:
    if getattr(entry, "is_hedge", False) or view != ViewOfRisk.ADJUSTED or share <= 1e-12:
        return float(model_rip)
    from app.engine.experience_blend import economics_expected_rip

    max_rip_1x = getattr(entry, "max_rip_1x", None)
    max_rip = None if max_rip_1x is None else float(max_rip_1x) * float(share)
    return float(
        economics_expected_rip(
            model_rip,
            model_el,
            blended_el,
            max_rip=max_rip,
            rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
            view=view.value,
            is_hedge=False,
        )
    )


def _attach_rip_profit(item: dict[str, Any], vector: Any, n_trials: int, *, is_hedge: bool) -> None:
    if vector is None:
        return
    arr = np.asarray(vector, dtype=np.float64)
    if arr.ndim != 1 or arr.shape[0] != n_trials:
        return
    if is_hedge:
        arr = -arr
    if float(np.max(np.abs(arr))) <= 1e-8:
        return
    item["rip_profit_1x"] = np.ascontiguousarray(arr, dtype=np.float32)


def _item_filter_reason(req: OptimizerRequest, it: dict[str, Any]) -> str | None:
    """Return a short reason if an assumed layer fails any configured quality or attachment filter."""
    if is_hedge_direction(it.get("direction", "ASSUMED")):
        return None
    lim_1x = float(it.get("limit_1x", 0.0))
    prem_1x = float(it.get("prem_1x", 0.0))
    el_1x = float(it.get("el_1x", 0.0))
    cap_1x = _item_capital_1x(it)
    prof_1x = float(it.get("profit_1x", 0.0))
    rol_pct = float(it["rol_pct"]) if "rol_pct" in it else ((prem_1x / lim_1x) * 100.0 if lim_1x > 1e-9 else 0.0)
    adeq = it.get("adequacy_multiple")
    if adeq is None and el_1x > 1e-9:
        adeq = prem_1x / el_1x
    sa_roc = float(it["standalone_roc_pct"]) if "standalone_roc_pct" in it else ((prof_1x / cap_1x) * 100.0 if cap_1x > 1e-9 else 0.0)
    att = it.get("attachment_1x_m")

    if req.min_layer_rol_pct is not None and rol_pct < float(req.min_layer_rol_pct) - 1e-6:
        return f"ROL {rol_pct:.1f}% < min {req.min_layer_rol_pct:.1f}%"
    if req.min_layer_adequacy_multiple is not None:
        if adeq is not None and float(adeq) < float(req.min_layer_adequacy_multiple) - 1e-6:
            return f"Adequacy {float(adeq):.2f}x < min {req.min_layer_adequacy_multiple:.2f}x"
    if req.min_layer_standalone_roc_pct is not None and sa_roc < float(req.min_layer_standalone_roc_pct) - 1e-6:
        return f"Standalone RoC {sa_roc:.1f}% < min {req.min_layer_standalone_roc_pct:.1f}%"
    if req.min_attachment_m is not None and att is not None and float(att) < float(req.min_attachment_m) - 1e-6:
        return f"Attachment ${float(att):.1f}m < min ${req.min_attachment_m:.1f}m"
    if req.max_attachment_m is not None and att is not None and float(att) > float(req.max_attachment_m) + 1e-6:
        return f"Attachment ${float(att):.1f}m > max ${req.max_attachment_m:.1f}m"
    return None


def _resolve_item_bounds_detailed(
    req: OptimizerRequest, items: list[dict[str, Any]]
) -> list[tuple[float, float, bool, str | None]]:
    """Resolve effective (lb, ub, locked, conflict_reason) per item in [0, 1]."""
    bounds_by_key = {b.layer_key: b for b in req.layer_bounds}
    resolved: list[tuple[float, float, bool, str | None]] = []
    max_default = min(1.0, float(req.max_line_size_share))

    for it in items:
        is_hedge = is_hedge_direction(it["direction"])
        lim_1x = float(it.get("limit_1x", 0.0))
        prem_1x = float(it.get("prem_1x", 0.0))
        cap_1x = _item_capital_1x(it)
        b = bounds_by_key.get(it["layer_key"]) or bounds_by_key.get(it["programme_id"])

        explicit_lock = False
        explicit_exclude = False
        if b is not None:
            if b.excluded:
                lb, ub = 0.0, 0.0
                locked = True
                explicit_exclude = True
            elif b.locked:
                s = min(1.0, max(0.0, float(it["current_share"])))
                lb = ub = s
                locked = True
                explicit_lock = True
            else:
                lb = min(1.0, max(0.0, float(b.min_share)))
                ub = min(1.0, max(0.0, float(b.max_share)))
                if b.min_limit_m is not None and lim_1x > 1e-9:
                    lb = max(lb, float(b.min_limit_m) / lim_1x)
                if b.max_limit_m is not None and lim_1x > 1e-9:
                    ub = min(ub, float(b.max_limit_m) / lim_1x)
                if b.min_premium_m is not None and prem_1x > 1e-9:
                    lb = max(lb, float(b.min_premium_m) / prem_1x)
                if b.max_premium_m is not None and prem_1x > 1e-9:
                    ub = min(ub, float(b.max_premium_m) / prem_1x)
                locked = False
        elif req.lock_bound_deals and it["status"] == "BOUND":
            s = min(1.0, max(0.0, float(it["current_share"])))
            lb = ub = s
            locked = True
            explicit_lock = True
        elif it.get("retro_blocked"):
            lb, ub = 0.0, 0.0
            locked = True
        elif (
            is_hedge
            and req.lock_in_force_hedges
            and not it.get("retro_market")
            and str(it.get("status")) in IN_FORCE_HEDGE_STATUSES
            and float(it["current_share"]) > 1e-9
        ):
            s = min(1.0, max(0.0, float(it["current_share"])))
            lb = ub = s
            locked = True
            explicit_lock = True
        elif is_hedge:
            lb, ub = 0.0, 1.0
            locked = False
        else:
            lb, ub = 0.0, max_default
            locked = False

        conflict_reason: str | None = None
        if not explicit_exclude and not is_hedge:
            # Single-layer limit cap
            if req.max_single_layer_limit_m is not None and lim_1x > 1e-9:
                cap_share = float(req.max_single_layer_limit_m) / lim_1x
                if cap_share < ub:
                    ub = cap_share
                    if lb > ub + 1e-6:
                        conflict_reason = (
                            f"Min share ({lb * 100:.1f}%) exceeds Single Layer Limit cap "
                            f"(${req.max_single_layer_limit_m:.1f}m -> {cap_share * 100:.1f}%)"
                        )
            # Single-layer capital % cap
            if req.max_single_layer_capital_pct is not None and cap_1x > 1e-9:
                cap_m = (float(req.max_single_layer_capital_pct) / 100.0) * float(req.total_capital)
                cap_share = cap_m / cap_1x
                if cap_share < ub:
                    ub = cap_share
                    if lb > ub + 1e-6 and conflict_reason is None:
                        conflict_reason = (
                            f"Min share ({lb * 100:.1f}%) exceeds Single Layer Capital cap "
                            f"({req.max_single_layer_capital_pct:.1f}% = ${cap_m:.1f}m -> {cap_share * 100:.1f}%)"
                        )
            # Layer quality / attachment filters (do not override an explicit lock)
            if not explicit_lock:
                filt_reason = _item_filter_reason(req, it)
                if filt_reason is not None:
                    ub = 0.0
                    if lb > 1e-6 and conflict_reason is None:
                        conflict_reason = f"Min share ({lb * 100:.1f}%) conflicts with filter ({filt_reason})"

        if not explicit_exclude and it.get("max_valid_share") is not None:
            ub = min(ub, float(it["max_valid_share"]))
            if locked and lb > ub:
                lb = ub
        lb = min(1.0, max(0.0, lb))
        ub = min(1.0, max(0.0, ub))
        if lb > ub + 1e-6 and conflict_reason is None:
            conflict_reason = f"Resolved min share ({lb * 100:.1f}%) exceeds max share ({ub * 100:.1f}%)"
        if not locked and conflict_reason is None and abs(ub - lb) < 1e-9:
            locked = True
        resolved.append((lb, ub, locked, conflict_reason))
    return resolved


def _resolve_item_bounds(req: OptimizerRequest, items: list[dict[str, Any]]) -> list[tuple[float, float, bool]]:
    """Resolve effective (lb, ub, locked) participation bounds per item, capped at [0, 1]."""
    detailed = _resolve_item_bounds_detailed(req, items)
    return [(lb, max(lb, ub), locked) for lb, ub, locked, _ in detailed]


def detect_constraint_conflicts(req: OptimizerRequest, items: list[dict[str, Any]]) -> list[ConstraintConflict]:
    """Detect Single-Cedent Max, Fund Capital, and layer bound/filter conflicts."""
    conflicts: list[ConstraintConflict] = []
    detailed_bounds = _resolve_item_bounds_detailed(req, items)
    var_bounds = [(lb, max(lb, ub), locked) for lb, ub, locked, _ in detailed_bounds]
    assumed = [
        (i, it, var_bounds[i])
        for i, it in enumerate(items)
        if not is_hedge_direction(it["direction"])
    ]
    if not assumed:
        return conflicts

    def _detail(it: dict[str, Any], lb: float, ub: float, locked: bool) -> ConflictLayerDetail:
        lim1x = float(it["limit_1x"])
        cap1x = _item_capital_1x(it)
        return ConflictLayerDetail(
            layer_key=it["layer_key"],
            programme_id=it["programme_id"],
            layer_id=it["layer_id"],
            cedent_name=it["cedent_name"],
            layer_name=it["layer_name"],
            min_share=round(lb, 4),
            max_share=round(ub, 4),
            locked=locked,
            limit_1x_m=round(lim1x, 4),
            min_limit_m=round(lb * lim1x, 4),
            max_limit_m=round(ub * lim1x, 4),
            capital_1x_m=round(cap1x, 4),
            min_capital_m=round(lb * cap1x, 4),
        )

    # 0. Per-layer bound / filter inversions
    for it, (lb, ub, locked, reason) in zip(items, detailed_bounds):
        if reason is not None:
            lim1x = float(it["limit_1x"])
            conflicts.append(
                ConstraintConflict(
                    kind="LAYER_BOUND_CONFLICT",
                    severity="ERROR",
                    cedent_name=it["cedent_name"],
                    cap_limit_m=round(ub * lim1x, 2),
                    required_min_limit_m=round(lb * lim1x, 2),
                    max_possible_limit_m=round(ub * lim1x, 2),
                    excess_m=round(max(0.0, (lb - ub) * lim1x), 2),
                    message=f"{it['cedent_name']} · {it['layer_name']}: {reason}.",
                    offending_layers=[_detail(it, lb, ub, locked)],
                )
            )

    # 1. Fund Capital vs minimum required Deployed Capital from layer min/locked bounds (assumed collateral + hedge premium cost)
    eff_cap = req.effective_max_deployed_capital()
    retro_credit = _retro_credit_fraction(req)
    all_entries = [(i, it, var_bounds[i]) for i, it in enumerate(items)]
    min_cap_total = sum(lb * _item_capital_after_retro_credit(it, retro_credit) for _, it, (lb, _, _) in all_entries)
    max_cap_total = sum(ub * _item_capital_after_retro_credit(it, retro_credit) for _, it, (_, ub, _) in all_entries)
    if min_cap_total > eff_cap + 1e-6:
        offending = [
            _detail(it, lb, ub, locked)
            for _, it, (lb, ub, locked) in all_entries
            if lb * _item_capital_1x(it) > 1e-6
        ]
        excess = min_cap_total - eff_cap
        conflicts.append(
            ConstraintConflict(
                kind="FUND_CAPITAL_MIN_EXCEEDS_CAP",
                severity="ERROR",
                cedent_name=None,
                cap_limit_m=round(eff_cap, 2),
                required_min_limit_m=round(min_cap_total, 2),
                max_possible_limit_m=round(max_cap_total, 2),
                excess_m=round(excess, 2),
                message=(
                    f"Minimum required Deployed Capital from layer min/locked bounds (${min_cap_total:.2f}m) "
                    f"exceeds Fund Capital (${eff_cap:.2f}m) by ${excess:.2f}m. "
                    f"Raise Fund Capital or lower highlighted layer Min % bounds."
                ),
                offending_layers=offending,
            )
        )

    # 2. Single-Cedent Max conflicts & inconsistencies
    if req.max_single_cedent_limit_m is not None:
        ced_cap = float(req.max_single_cedent_limit_m)
        by_cedent: dict[str, list[tuple[dict[str, Any], float, float, bool]]] = {}
        for _, it, (lb, ub, locked) in assumed:
            by_cedent.setdefault(it["cedent_name"], []).append((it, lb, ub, locked))

        infeasible_cedents: set[str] = set()
        clipped_layers: list[ConflictLayerDetail] = []
        milp_blocked_layers: list[ConflictLayerDetail] = []

        largest_layer_entry: tuple[float, dict[str, Any], float, float, bool] | None = None
        largest_cedent_entry: tuple[float, str, list[tuple[dict[str, Any], float, float, bool]]] | None = None

        for ced, rows in by_cedent.items():
            ced_min = sum(lb * float(it["limit_1x"]) for it, lb, _, _ in rows)
            ced_max = sum(ub * float(it["limit_1x"]) for it, _, ub, _ in rows)
            if largest_cedent_entry is None or ced_max > largest_cedent_entry[0]:
                largest_cedent_entry = (ced_max, ced, rows)
            for it, lb, ub, locked in rows:
                l_max = ub * float(it["limit_1x"])
                if largest_layer_entry is None or l_max > largest_layer_entry[0]:
                    largest_layer_entry = (l_max, it, lb, ub, locked)

            if ced_min > ced_cap + 1e-6:
                infeasible_cedents.add(ced)
                offending = [_detail(it, lb, ub, locked) for it, lb, ub, locked in rows if lb * float(it["limit_1x"]) > 1e-6]
                excess = ced_min - ced_cap
                conflicts.append(
                    ConstraintConflict(
                        kind="SINGLE_CEDENT_MIN_EXCEEDS_CAP",
                        severity="ERROR",
                        cedent_name=ced,
                        cap_limit_m=round(ced_cap, 2),
                        required_min_limit_m=round(ced_min, 2),
                        max_possible_limit_m=round(ced_max, 2),
                        excess_m=round(excess, 2),
                        message=(
                            f"Single Cedent Max (${ced_cap:.2f}m) conflicts with {ced}: "
                            f"minimum required limit from layer bounds is ${ced_min:.2f}m (+${excess:.2f}m over cap). "
                            f"Lower Min % / unlock the highlighted layer(s) or raise Single Cedent Max to at least ${ced_min:.2f}m."
                        ),
                        offending_layers=offending,
                    )
                )
            else:
                for it, lb, ub, locked in rows:
                    lim1x = float(it["limit_1x"])
                    if (
                        req.min_line_size_share > 1e-6
                        and lb <= 1e-9
                        and ub >= req.min_line_size_share
                        and req.min_line_size_share * lim1x > ced_cap + 1e-6
                    ):
                        milp_blocked_layers.append(_detail(it, lb, ub, locked))
                    if ub * lim1x > ced_cap + 1e-6:
                        clipped_layers.append(_detail(it, lb, ub, locked))

        if milp_blocked_layers:
            names = ", ".join(f"{l.cedent_name} ({l.layer_name})" for l in milp_blocked_layers[:3])
            extra_txt = f" (+{len(milp_blocked_layers) - 3} more)" if len(milp_blocked_layers) > 3 else ""
            worst_milp = max(req.min_line_size_share * l.limit_1x_m for l in milp_blocked_layers)
            conflicts.append(
                ConstraintConflict(
                    kind="SINGLE_CEDENT_MILP_BLOCKS_LAYER",
                    severity="WARNING",
                    cedent_name=milp_blocked_layers[0].cedent_name if len(milp_blocked_layers) == 1 else None,
                    cap_limit_m=round(ced_cap, 2),
                    required_min_limit_m=round(worst_milp, 2),
                    max_possible_limit_m=round(max(l.max_limit_m for l in milp_blocked_layers), 2),
                    excess_m=round(worst_milp - ced_cap, 2),
                    message=(
                        f"MILP Min Line Share ({req.min_line_size_share * 100:.1f}%) exceeds Single Cedent Max (${ced_cap:.2f}m) "
                        f"on {len(milp_blocked_layers)} layer(s) ({names}{extra_txt}), forcing them to 0%."
                    ),
                    offending_layers=milp_blocked_layers,
                )
            )

        if clipped_layers:
            worst = max(clipped_layers, key=lambda l: l.max_limit_m)
            names = ", ".join(f"{l.cedent_name} · {l.layer_name} (max ${l.max_limit_m:.1f}m)" for l in clipped_layers[:3])
            extra_txt = f" (+{len(clipped_layers) - 3} more)" if len(clipped_layers) > 3 else ""
            conflicts.append(
                ConstraintConflict(
                    kind="SINGLE_CEDENT_CLIPS_LAYER_MAX",
                    severity="WARNING",
                    cedent_name=worst.cedent_name if len(clipped_layers) == 1 else None,
                    cap_limit_m=round(ced_cap, 2),
                    required_min_limit_m=round(sum(l.min_limit_m for l in clipped_layers), 2),
                    max_possible_limit_m=round(worst.max_limit_m, 2),
                    excess_m=round(worst.max_limit_m - ced_cap, 2),
                    message=(
                        f"Single Cedent Max (${ced_cap:.2f}m) is tighter than configured Max % on {len(clipped_layers)} layer(s): "
                        f"{names}{extra_txt}. Those layers will be capped below their Max % bound."
                    ),
                    offending_layers=clipped_layers,
                )
            )

        if largest_layer_entry is not None and largest_cedent_entry is not None:
            l_max_val, l_it, l_lb, l_ub, l_locked = largest_layer_entry
            c_max_val, c_name, c_rows = largest_cedent_entry
            if ced_cap > c_max_val + 1e-6:
                offending = [_detail(it, lb, ub, locked) for it, lb, ub, locked in c_rows]
                if not any(o.layer_key == l_it["layer_key"] for o in offending):
                    offending.append(_detail(l_it, l_lb, l_ub, l_locked))
                conflicts.append(
                    ConstraintConflict(
                        kind="SINGLE_CEDENT_CAP_EXCEEDS_LARGEST_MAX",
                        severity="WARNING",
                        cedent_name=c_name,
                        cap_limit_m=round(ced_cap, 2),
                        required_min_limit_m=0.0,
                        max_possible_limit_m=round(c_max_val, 2),
                        excess_m=round(ced_cap - c_max_val, 2),
                        message=(
                            f"Single Cedent Max (${ced_cap:.2f}m) is larger than the largest cedent's max exposure "
                            f"({c_name}: ${c_max_val:.2f}m) and the largest layer's max "
                            f"({l_it['cedent_name']} · {l_it['layer_name']}: ${l_max_val:.2f}m), so this cap cannot bind."
                        ),
                        offending_layers=offending,
                    )
                )

    return conflicts


def _treaty_limit_1x(it: dict[str, Any]) -> float | None:
    """Treaty limit for a frontier row. A hedge's solver limit_1x of 0 is not this figure."""
    raw = it.get("contract_limit_1x")
    if raw is None:
        raw = it.get("limit_1x")
    if raw is None:
        return None
    value = float(raw)
    if value <= 1e-9:
        return None
    return round(value, 4)


def _is_ilw_item(it: dict[str, Any]) -> bool:
    return str(it.get("layer_structure") or "") == "ILW"


def _finite_amount(raw: Any) -> float | None:
    if raw is None:
        return None
    value = float(raw)
    if value != value:
        return None
    return value


def _treaty_attachment_1x(it: dict[str, Any]) -> float | None:
    """Retention in millions. An ILW stores its industry trigger in this field, in billions."""
    if _is_ilw_item(it):
        return None
    value = _finite_amount(it.get("attachment_1x_m"))
    if value is None:
        return None
    return round(value, 4)


def _industry_trigger_bn(it: dict[str, Any]) -> float | None:
    """Industry-index trigger in billions. Not retention, and not client or portfolio TIV."""
    if not _is_ilw_item(it):
        return None
    raw = it.get("industry_trigger_bn")
    if raw is None:
        raw = it.get("attachment_1x_m")
    value = _finite_amount(raw)
    if value is None:
        return None
    return round(value, 4)


def _gross_positive_sum(mat: np.ndarray) -> np.ndarray:
    """Sum positive entries across layers row-by-row without allocating a full-size copy of `mat`."""
    m, n_trials = mat.shape
    total = np.zeros(n_trials, dtype=np.float64)
    for i in range(m):
        row = mat[i]
        if float(row.max()) > 0.0:
            total += np.maximum(row, 0.0)
    return total


def _weighted_mat(mat: np.ndarray, weights: np.ndarray, w_mat_buf: np.ndarray | None) -> np.ndarray:
    """Compute `mat * weights[:, None]` in float64, reusing `w_mat_buf` when supplied."""
    if w_mat_buf is not None and w_mat_buf.shape == mat.shape:
        np.multiply(mat, weights[:, None], out=w_mat_buf, casting="unsafe")
        return w_mat_buf
    return np.ascontiguousarray(mat * weights[:, None], dtype=np.float64)


def _compute_portfolio_snapshot(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    total_capital: float,
    *,
    w_mat_buf: np.ndarray | None = None,
    collateral_yield_pct: float = 0.0,
    management_fee_pct: float = 0.0,
    retro_collateral_credit_pct: float = 0.0,
) -> tuple[PortfolioMetricsSnapshot, list[OptimizedLayerRow], list[ReturnPeriodStackRow]]:
    """Compute exact full-100k metrics, layer Euler Co-TVaR / Co-VaR, and stacked RP attribution via Rust."""
    m, n_trials = mat.shape
    w_mat = _weighted_mat(mat, weights, w_mat_buf)
    port_loss = w_mat.sum(axis=0)

    # Compute every required return period in a single Rust parallel sort.
    multi = rle.euler_cotvar_multi(w_mat, STACK_RETURN_PERIODS)
    by_rp = {rp: res for rp, res in zip(STACK_RETURN_PERIODS, multi)}
    var_50, tvar_50, _ = by_rp[50.0]
    var_100, tvar_100, co_tvar_100 = by_rp[100.0]
    var_250, tvar_250, co_tvar_250 = by_rp[250.0]
    _, tvar_500, _ = by_rp[500.0]
    _, tvar_1000, _ = by_rp[1000.0]

    # Monte Carlo Co-VaR estimator around 1-in-250 VaR (band of 200 trials centered on the VaR rank)
    k_var = max(0, min(n_trials - 1, int(round(0.004 * n_trials)) - 1))
    band_lo = max(0, k_var - 100)
    band_hi = min(n_trials, k_var + 100)
    if band_hi > band_lo and n_trials > 0:
        # Partial partition around the top `band_hi` trials avoids a full O(N log N) Python sort.
        top_k = min(n_trials, band_hi)
        top_idx = np.argpartition(port_loss, n_trials - top_k)[n_trials - top_k :]
        top_sorted = top_idx[np.argsort(port_loss[top_idx])[::-1]]
        band_idx = top_sorted[band_lo:band_hi]
        raw_co_var = w_mat[:, band_idx].mean(axis=1)
    else:
        raw_co_var = np.zeros(m)
    raw_co_var_sum = float(raw_co_var.sum())
    if abs(raw_co_var_sum) > 1e-9 and var_250 > 0:
        co_var_250 = raw_co_var * (float(var_250) / raw_co_var_sum)
    else:
        co_var_250 = np.zeros(m)

    profit_m = float(sum(weights[i] * items[i]["profit_1x"] for i in range(m)))
    yield_m = total_capital * ((float(collateral_yield_pct) - float(management_fee_pct)) / 100.0)
    mean_roc = ((profit_m + yield_m) / total_capital) * 100.0
    deployed = _deployed_collateral(items, weights, _retro_credit_fraction(pct=retro_collateral_credit_pct))
    roc_on_collateral = return_on_collateral_pct(profit_m, deployed)
    cap_util_pct = (deployed / total_capital) * 100.0 if total_capital > 0 else 0.0
    cap_headroom = total_capital - deployed
    cap_exceeded = deployed > total_capital + 1e-6
    gross_prem = float(sum(weights[i] * items[i]["prem_1x"] for i in range(m) if not is_hedge_direction(items[i]["direction"])))
    retro_prem = float(sum(weights[i] * items[i]["prem_1x"] for i in range(m) if is_hedge_direction(items[i]["direction"])))
    retro_rec = float(sum(weights[i] * items[i]["el_1x"] for i in range(m) if is_hedge_direction(items[i]["direction"])))
    net_prem = gross_prem - retro_prem
    exp_loss = float(np.mean(port_loss))
    pnl = port_loss - _portfolio_rip_vec(items, weights, n_trials)
    std_dev = float(np.std(pnl)) if n_trials > 0 else 0.0
    el_cap_ratio = max(0.0, exp_loss) / total_capital
    profit_r = round(profit_m, 4)
    std_dev_r = round(std_dev, 4)
    tvar_50_r = round(float(tvar_50), 4)
    tvar_100_r = round(float(tvar_100), 4)
    tvar_250_r = round(float(tvar_250), 4)
    tvar_500_r = round(float(tvar_500), 4)
    tvar_1000_r = round(float(tvar_1000), 4)
    ret_tvar_100 = (profit_r / tvar_100_r) if tvar_100_r > 1e-6 else 0.0
    ret_tvar_250 = (profit_r / tvar_250_r) if tvar_250_r > 1e-6 else 0.0
    ret_tvar_500 = (profit_r / tvar_500_r) if tvar_500_r > 1e-6 else 0.0
    ret_tvar_1000 = (profit_r / tvar_1000_r) if tvar_1000_r > 1e-6 else 0.0
    ret_std_dev = (profit_r / std_dev_r) if std_dev_r > 1e-6 else 0.0

    snap = PortfolioMetricsSnapshot(
        expected_profit_m=profit_r,
        mean_roc_pct=round(mean_roc, 2),
        deployed_collateral_m=round(deployed, 2),
        return_on_collateral_pct=round(roc_on_collateral, 2),
        fund_capital_m=round(total_capital, 2),
        capital_utilization_pct=round(cap_util_pct, 2),
        capital_headroom_m=round(cap_headroom, 2),
        capital_exceeded=cap_exceeded,
        gross_premium_m=round(gross_prem, 4),
        retro_premium_m=round(retro_prem, 4),
        retro_expected_recovery_m=round(retro_rec, 4),
        net_premium_m=round(net_prem, 4),
        expected_loss_m=round(exp_loss, 4),
        el_capital_ratio=round(el_cap_ratio, 4),
        risk_reward_ratio=round(ret_tvar_250, 4),
        std_dev_m=std_dev_r,
        return_to_tvar_100=round(ret_tvar_100, 4),
        return_to_tvar_250=round(ret_tvar_250, 4),
        return_to_tvar_500=round(ret_tvar_500, 4),
        return_to_tvar_1000=round(ret_tvar_1000, 4),
        return_to_std_dev=round(ret_std_dev, 4),
        tvar_50_m=tvar_50_r,
        tvar_100_m=tvar_100_r,
        tvar_250_m=tvar_250_r,
        tvar_500_m=tvar_500_r,
        tvar_1000_m=tvar_1000_r,
        var_100_m=round(float(var_100), 4),
        var_250_m=round(float(var_250), 4),
    )

    layer_rows: list[OptimizedLayerRow] = []
    for i, it in enumerate(items):
        w = float(weights[i])
        ct250 = float(co_tvar_250[i])
        cv250 = float(co_var_250[i])
        layer_rows.append(
            OptimizedLayerRow(
                layer_key=it["layer_key"],
                programme_id=it["programme_id"],
                layer_id=it["layer_id"],
                cedent_name=it["cedent_name"],
                programme_name=it["programme_name"],
                layer_name=it["layer_name"],
                direction=it["direction"],
                status=it["status"],
                region_perils=it["region_perils"],
                current_share=round(it["current_share"], 4),
                optimal_share=round(w, 4),
                delta_share=round(w - it["current_share"], 4),
                limit_1x_m=round(it["limit_1x"], 4),
                contract_limit_1x_m=_treaty_limit_1x(it),
                attachment_1x_m=_treaty_attachment_1x(it),
                layer_structure=str(it.get("layer_structure") or ""),
                industry_trigger_bn=_industry_trigger_bn(it),
                premium_1x_m=round(it["prem_1x"], 4),
                optimal_limit_m=round(w * it["limit_1x"], 4),
                optimal_premium_m=round(w * it["prem_1x"], 4),
                optimal_capital_m=round(w * _item_capital_1x(it), 4),
                optimal_el_m=round(w * it["el_1x"], 4),
                optimal_expected_profit_m=round(w * it["profit_1x"], 4),
                co_tvar_100_m=round(float(co_tvar_100[i]), 4),
                co_tvar_250_m=round(ct250, 4),
                co_tvar_250_pct=round((ct250 / float(tvar_250)) * 100.0, 2) if float(tvar_250) > 1e-6 else 0.0,
                co_var_250_m=round(cv250, 4),
                co_var_250_pct=round((cv250 / float(var_250)) * 100.0, 2) if float(var_250) > 1e-6 else 0.0,
            )
        )

    name_counts: dict[str, int] = {}
    for it in items:
        name_counts[it["layer_name"]] = name_counts.get(it["layer_name"], 0) + 1
    seen_stack_labels: set[str] = set()
    stack_labels: list[str] = []
    for it in items:
        base = it["layer_name"]
        label = f"{it['cedent_name']} · {base}" if name_counts[base] > 1 else base
        if label in seen_stack_labels:
            label = f"{label} ({it['layer_key']})"
        seen_stack_labels.add(label)
        stack_labels.append(label)

    rp_stack: list[ReturnPeriodStackRow] = []
    for rp in STACK_RETURN_PERIODS:
        _, rp_tvar, rp_co = by_rp[rp]
        rp_stack.append(
            ReturnPeriodStackRow(
                return_period=rp,
                total_loss_m=round(float(rp_tvar), 4),
                by_layer={stack_labels[i]: round(float(rp_co[i]), 4) for i in range(m)},
            )
        )

    return snap, layer_rows, rp_stack


def _select_tail_scenarios(mat: np.ndarray, max_scenarios: int = 3600) -> np.ndarray:
    """Select tail trials covering both aggregate extremes and each individual layer's tail.

    Operates row-by-row over `mat` (avoiding any full `(M, N)` temporary allocation so large books
    stay within tight RAM budgets). Selecting only top trials of equal-weighted gross_sum drops
    standalone tail trials of smaller-limit or lower-frequency perils, causing the LP to
    underestimate their CVaR and producing non-monotonic frontier dips.
    """
    m, n_trials = mat.shape
    if n_trials == 0 or m == 0:
        return np.arange(0, dtype=np.int64)
    if n_trials <= max_scenarios:
        return np.arange(n_trials, dtype=np.int64)

    row_maxes = [float(mat[i].max()) for i in range(m)]
    nz_rows = [i for i, rmax in enumerate(row_maxes) if rmax > 1e-12]
    if not nz_rows:
        return np.arange(min(max_scenarios, n_trials), dtype=np.int64)

    gross_sum = np.zeros(n_trials, dtype=np.float64)
    norm_max = np.zeros(n_trials, dtype=np.float32)
    per_layer_k = max(60, min(500, 2200 // max(1, len(nz_rows))))
    parts: list[np.ndarray] = []

    for r_idx in nz_rows:
        rmax = row_maxes[r_idx]
        pos = np.maximum(mat[r_idx], 0.0)
        gross_sum += pos
        np.maximum(norm_max, pos * np.float32(1.0 / rmax), out=norm_max)
        nz_count = int(np.count_nonzero(pos > 1e-12))
        k = min(per_layer_k, nz_count)
        if k > 0:
            parts.append(np.argpartition(pos, -k)[-k:])

    k_gross = min(1400, n_trials)
    k_norm = min(1400, n_trials)
    parts.append(np.argpartition(gross_sum, -k_gross)[-k_gross:])
    parts.append(np.argpartition(norm_max, -k_norm)[-k_norm:])

    selected = np.unique(np.concatenate(parts))
    if len(selected) > max_scenarios:
        g_max = float(np.max(gross_sum[selected])) or 1.0
        score = (gross_sum[selected] / g_max) + norm_max[selected].astype(np.float64)
        keep = np.argpartition(score, -max_scenarios)[-max_scenarios:]
        selected = np.sort(selected[keep])
    return selected


def _missing_tail_trials(
    mat: np.ndarray,
    tail_idx: np.ndarray,
    opt_w: np.ndarray,
    *,
    top_k: int = 1200,
) -> np.ndarray:
    """Return positive-loss trial indices in the true top-`top_k` portfolio losses absent from `tail_idx`."""
    m, n_trials = mat.shape
    if n_trials == 0 or len(tail_idx) >= n_trials:
        return np.arange(0, dtype=np.int64)
    # Accumulate row-by-row in float64 without upcasting the full float32 `mat` to float64
    port_loss = np.zeros(n_trials, dtype=np.float64)
    for i in range(m):
        w_i = float(opt_w[i])
        if abs(w_i) > 1e-12:
            port_loss += w_i * mat[i]
    k = min(top_k, n_trials)
    top_idx = np.argpartition(port_loss, -k)[-k:]
    top_idx = top_idx[port_loss[top_idx] > 1e-12]
    if len(top_idx) == 0:
        return np.arange(0, dtype=np.int64)
    return np.setdiff1d(top_idx, tail_idx, assume_unique=False)


def _pick_peak_index(
    points: list[FrontierExplorerPoint],
    ratio_attr: str,
    tie_tol: float = 1e-3,
) -> int:
    """Return the feasible frontier point index with peak Return/Risk ratio.

    When multiple portfolios lie on the same initial linear ray (effectively tied within `tie_tol`),
    prefer the larger-return knee rather than an arbitrarily scaled-down portfolio.
    """
    feasible = [p for p in points if p.status in ("Optimal", "Feasible")]
    if not feasible:
        return 0
    best_ratio = max(float(getattr(p.metrics, ratio_attr, 0.0)) for p in feasible)
    near_peak = [p for p in feasible if float(getattr(p.metrics, ratio_attr, 0.0)) >= best_ratio - tie_tol]
    return max(near_peak, key=lambda p: (p.metrics.expected_profit_m, getattr(p.metrics, ratio_attr, 0.0))).point_index


def _portfolio_loss_vec(mat: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Compute exact 1D portfolio annual loss vector row-by-row in float64 (~800KB for 100k trials)."""
    m, n_trials = mat.shape
    port = np.zeros(n_trials, dtype=np.float64)
    for i in range(m):
        w_i = float(weights[i])
        if abs(w_i) > 1e-12:
            port += w_i * mat[i]
    return port


def _eval_var_tvar_at_rps(port_loss: np.ndarray, return_periods: list[float]) -> dict[float, tuple[float, float]]:
    """Compute exact (VaR, TVaR) at each return period matching Rust `compute_euler_cotvar_multi`."""
    n = len(port_loss)
    if n == 0:
        return {float(rp): (0.0, 0.0) for rp in return_periods}
    sorted_desc = np.sort(port_loss)[::-1]
    out: dict[float, tuple[float, float]] = {}
    for rp in return_periods:
        rp_f = float(rp)
        k = _tail_count(n, rp_f)
        var_val = float(sorted_desc[k - 1])
        tvar_val = float(np.mean(sorted_desc[:k]))
        out[rp_f] = (var_val, tvar_val)
    return out


def _tvar_subgradient(mat: np.ndarray, port_loss: np.ndarray, return_period: float) -> np.ndarray:
    """Exact Euler Co-TVaR subgradient g where g^T w = TVaR_rp(L(w)) at w and g^T w' <= TVaR_rp(L(w')) for all w'."""
    m, n = mat.shape
    if n == 0 or m == 0:
        return np.zeros(m, dtype=np.float64)
    k = _tail_count(n, float(return_period))
    if k >= n:
        tail_idx = np.arange(n, dtype=np.int64)
    else:
        tail_idx = np.argpartition(port_loss, n - k)[n - k :]
    grad = np.empty(m, dtype=np.float64)
    for i in range(m):
        grad[i] = float(np.mean(mat[i, tail_idx]))
    return grad


def _var_local_gradient(
    mat: np.ndarray,
    port_loss: np.ndarray,
    weights: np.ndarray,
    return_period: float,
    var_val: float,
) -> np.ndarray:
    """Local Co-VaR linear approximation around the 1-in-rp rank, scaled so dot(grad, weights) == var_val."""
    m, n = mat.shape
    if n == 0 or m == 0:
        return np.zeros(m, dtype=np.float64)
    k = _tail_count(n, float(return_period))
    half = max(15, min(150, int(round(0.0015 * n))))
    lo = max(0, (k - 1) - half)
    hi = min(n, (k - 1) + half + 1)
    top_k = min(n, hi)
    if top_k >= n:
        order = np.argsort(port_loss)[::-1]
        band_idx = order[lo:hi]
    else:
        part = np.argpartition(port_loss, n - top_k)[n - top_k :]
        top_sorted = part[np.argsort(port_loss[part])[::-1]]
        band_idx = top_sorted[lo:hi]
    grad = np.empty(m, dtype=np.float64)
    for i in range(m):
        grad[i] = float(np.mean(mat[i, band_idx]))
    raw_dot = float(np.dot(grad, weights))
    if abs(raw_dot) > 1e-9 and var_val > 1e-9:
        grad *= var_val / raw_dot
    return grad


def _roc_constraint_label(rc: RocConstraint) -> str:
    if rc.metric == "EXPECTED":
        return "Min Expected RoC (%)"
    rp = int(round(float(rc.return_period or 10.0)))
    suffix = "TVaR" if rc.metric == "TVAR" else "VaR"
    basis = f"{OEP_BASIS_LABEL} " if rc.basis == "OEP" else ""
    return f"Min 1-in-{rp} {basis}RoC ({suffix}) (%)"


# Modal sets this to the physical cores reserved for the optimizer function.
# Unset on the API host: that process is 1 CPU and must keep one-thread dual simplex.
OPTIMIZER_CORES_ENV = "ROARINGLION_OPTIMIZER_CORES"
# HiGHS 1.16 simplex_strategy: 1 dual serial, 2 dual SIP, 3 dual PAMI, 4 primal.
# SIP shares each pivot across cores and keeps the serial pivot sequence, so the
# portfolio matches one-core dual simplex. PAMI is a different solver.
_HIGHS_DUAL_SIP = 2


def configured_optimizer_cores(env: Mapping[str, str] | None = None) -> int:
    """Cores a solve may use.

    Unset, blank, unparseable, or values below 2 mean one core. The API host
    leaves the variable unset. The Modal worker sets it to the cores it reserved.
    """
    source = os.environ if env is None else env
    raw = (source.get(OPTIMIZER_CORES_ENV) or "").strip()
    if not raw:
        return 1
    try:
        cores = int(raw)
    except ValueError:
        return 1
    return cores if cores > 1 else 1


def _available_cpus() -> int:
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = os.cpu_count() or 1
    return max(1, affinity)


def optimizer_thread_count(env: Mapping[str, str] | None = None) -> int:
    """Threads HiGHS should use: the requested cores, capped by the CPUs this process can run on.

    Requesting more SIP workers than the machine has makes the same solve much slower.
    """
    cores = configured_optimizer_cores(env)
    if cores <= 1:
        return 1
    return max(1, min(cores, _available_cpus()))


_HIGHS_SCHEDULER_LOCK = threading.Lock()
_HIGHS_SCHEDULER_THREADS: int | None = None
_HIGHS_PARALLEL_WORKER = threading.local()


def _ensure_highs_scheduler_threads(h: highspy.Highs, target_threads: int) -> None:
    """Reset HiGHS's process-global scheduler when the requested thread count changes.

    HiGHS 1.16+ pins its global thread pool to the first thread count it runs with and
    returns HighsStatus.kError (Not Set) if a later model asks for a different count.
    Concurrent frontier workers skip the global reset and inherit the scheduler state
    prepared on the calling thread before launching the pool.
    """
    global _HIGHS_SCHEDULER_THREADS
    if getattr(_HIGHS_PARALLEL_WORKER, "active", False):
        return
    with _HIGHS_SCHEDULER_LOCK:
        if _HIGHS_SCHEDULER_THREADS is not None and _HIGHS_SCHEDULER_THREADS != target_threads:
            h.resetGlobalScheduler(True)
        _HIGHS_SCHEDULER_THREADS = target_threads


@contextmanager
def _highs_parallel_worker_pool():
    """Prepare HiGHS's global scheduler for concurrent single-thread Python workers, then restore."""
    global _HIGHS_SCHEDULER_THREADS
    tmp = highspy.Highs()
    _ensure_highs_scheduler_threads(tmp, 1)
    del tmp
    try:
        yield
    finally:
        with _HIGHS_SCHEDULER_LOCK:
            if _HIGHS_SCHEDULER_THREADS is not None and _HIGHS_SCHEDULER_THREADS != 0:
                tmp_reset = highspy.Highs()
                tmp_reset.resetGlobalScheduler(True)
                del tmp_reset
                _HIGHS_SCHEDULER_THREADS = None


def _configure_highs_for_reserved_cores(h: highspy.Highs, *, use_milp: bool) -> None:
    """Use reserved cores without changing the simplex pivot rule.

    A linear model uses dual SIP, which shares each pivot and keeps the serial
    pivot sequence. An integer model keeps serial dual simplex (strategy 1) at
    every node while enabling parallel MIP tree search across reserved cores.
    Inside a multi-point ThreadPoolExecutor worker (`_HIGHS_PARALLEL_WORKER.active`),
    each worker owns one core and runs an isolated single-thread HiGHS solver.
    """
    if getattr(_HIGHS_PARALLEL_WORKER, "active", False):
        for name, value in (("parallel", "off"), ("threads", 1), ("simplex_strategy", 1)):
            status = h.setOptionValue(name, value)
            if int(status) != int(highspy.HighsStatus.kOk):
                raise RuntimeError(f"HiGHS option {name}={value} was rejected: {status}")
        return
    workers = optimizer_thread_count()
    if use_milp:
        if workers <= 1:
            _ensure_highs_scheduler_threads(h, 0)
            return
        _ensure_highs_scheduler_threads(h, workers)
        options = (
            ("parallel", "on"),
            ("threads", workers),
            ("simplex_strategy", 1),
        )
        for name, value in options:
            status = h.setOptionValue(name, value)
            if int(status) != int(highspy.HighsStatus.kOk):
                raise RuntimeError(f"HiGHS option {name}={value} was rejected: {status}")
        return
    if workers <= 1:
        _ensure_highs_scheduler_threads(h, 0)
        return
    _ensure_highs_scheduler_threads(h, workers)
    # `parallel` defaults to "choose", and HiGHS then keeps one-thread dual simplex.
    # Concurrent SIP runs only when parallel is on and the strategy is SIP.
    options = (
        ("parallel", "on"),
        ("threads", workers),
        ("simplex_strategy", _HIGHS_DUAL_SIP),
        ("simplex_min_concurrency", workers),
        ("simplex_max_concurrency", workers),
    )
    for name, value in options:
        status = h.setOptionValue(name, value)
        if int(status) != int(highspy.HighsStatus.kOk):
            raise RuntimeError(f"HiGHS option {name}={value} was rejected: {status}")


def _fast_var_tvar_multi(mat: np.ndarray, weights: np.ndarray, return_periods: list[float]) -> list[tuple[float, float]]:
    """Compute exact (VaR, TVaR) across all trials without allocating an (M, N) float64 buffer.

    Prefers the compiled Rust Rayon kernel `portfolio_tvar_weighted_f32` when present, falling
    back to a 1D NumPy dot product.
    """
    m, n_trials = mat.shape
    if m == 0 or n_trials == 0 or not return_periods:
        return [(0.0, 0.0) for _ in return_periods]
    rust_fn = getattr(rle, "portfolio_tvar_weighted_f32", None)
    if rust_fn is not None and mat.dtype == np.float32 and mat.flags["C_CONTIGUOUS"]:
        return [
            (float(v), float(tv))
            for v, tv in rust_fn(mat, np.ascontiguousarray(weights, dtype=np.float64), [float(r) for r in return_periods])
        ]
    port_loss = _portfolio_loss_vec(mat, weights)
    res_map = _eval_var_tvar_at_rps(port_loss, return_periods)
    return [res_map[float(rp)] for rp in return_periods]


def _default_max_scenarios(req: OptimizerRequest | None, n_trials: int) -> int:
    """Choose the initial LP scenario pool size based on request mode and worker compute capacity."""
    if req is not None and req.use_all_scenarios:
        return n_trials
    if req is not None and (req.suggest_retro_from_market or _request_uses_integers(req)):
        # Keep MILP node LP relaxations compact across branch-and-bound trees; active-set
        # enrichment against all 100k trials still guarantees 100% exact full-catalogue TVaR caps.
        return min(4_500 if optimizer_thread_count() >= 4 else 3_600, n_trials)
    # On 8-core / 16GB Modal workers, use a deeper initial tail pool (12,000 trials) for pure LPs
    # while keeping 3,600 on 2GB API hosts. Active-set enrichment still guarantees exact 100k TVaR.
    if optimizer_thread_count() >= 4:
        return min(12_000, n_trials)
    return min(3_600, n_trials)


@dataclass
class _HighsModelHandle:
    highs: highspy.Highs
    m: int
    use_milp: bool
    cur_w: np.ndarray
    profit_1x: np.ndarray
    net_income_1x: np.ndarray
    total_capital: float
    named_rows: list[tuple[str, int, float, str | None]]
    tvar_100_row: int | None
    tvar_250_row: int
    s_count: int
    alpha100_idx: int | None
    z100_start: int | None
    inv_100: float
    alpha250_idx: int
    z250_start: int
    inv_250: float
    alpha1000_idx: int | None = None
    z1000_start: int | None = None
    inv_1000: float | None = None
    tvar_1000_row: int | None = None
    user_tvar_1000_m: float | None = None
    deployed_row: int | None = None
    deployed_lb: float = 0.0
    deployed_ub: float = 0.0
    capital_coeff: np.ndarray | None = None
    profit_floor_row: int | None = None
    variance_ready: bool = False
    variance_qp: Any = None
    roc_constraints: list[RocConstraint] | None = None
    user_tvar_100_m: float | None = None
    user_tvar_250_m: float | None = None
    var_caps: list[TvarCapConstraint] | None = None
    extra_alpha_idxs: list[int] | None = None
    scope_items: list[dict[str, Any]] | None = None
    occ_mat: np.ndarray | None = None
    collateral_yield_pct: float = 0.0
    management_fee_pct: float = 0.0
    warm_meta: dict[str, Any] | None = None


def _request_needs_occurrence(req: OptimizerRequest) -> bool:
    """OEP constraints need the largest event in each trial. AEP solves do not allocate that matrix."""
    if any(tc.basis == "OEP" for tc in req.tvar_caps):
        return True
    return any(rc.basis == "OEP" and rc.metric in ("VAR", "TVAR") for rc in req.roc_constraints)


def _scope_idxs(
    items: list[dict[str, Any]],
    *,
    peril: str | None,
    region: str | None,
    region_peril_key: str | None,
) -> list[int]:
    return [
        i
        for i, it in enumerate(items)
        if layer_in_scope(
            list(it.get("region_perils") or []),
            peril=peril,
            region=region,
            region_peril_key=region_peril_key,
        )
    ]


def _scope_label(*, peril: str | None, region: str | None, region_peril_key: str | None) -> str:
    phrase = scope_phrase(peril=peril, region=region, region_peril_key=region_peril_key).strip()
    if phrase.startswith("[") and phrase.endswith("]"):
        return phrase[1:-1]
    return phrase


def _loss_matrix_for(basis: str, mat: np.ndarray, occ_mat: np.ndarray | None) -> np.ndarray:
    """Rows to weight for a tail statistic.

    For OEP each row is that layer's own largest event per trial. Weighting and adding the rows
    gives the sum of per-layer largest events, not the book's largest occurrence (OEP_BASIS_LABEL).
    """
    if basis == "OEP" and occ_mat is not None and occ_mat.shape == mat.shape:
        return occ_mat
    return mat


def _scoped_port_loss(loss_mat: np.ndarray, weights: np.ndarray, idxs: list[int]) -> np.ndarray:
    port = np.zeros(loss_mat.shape[1], dtype=np.float64)
    for i in idxs:
        wi = float(weights[i])
        if abs(wi) > 1e-12:
            port += wi * loss_mat[i]
    return port


def _tail_index_for(
    mat: np.ndarray,
    occ_mat: np.ndarray | None,
    req: OptimizerRequest | None = None,
) -> np.ndarray:
    n_trials = mat.shape[1]
    if req is not None and req.use_all_scenarios:
        # Include every trial where at least one layer has a non-zero loss (identical to all 100k
        # trials in Rockafellar-Uryasev CVaR since zero-loss trials have z_s = 0).
        pos_mask = np.any(np.abs(mat) > 1e-12, axis=0)
        if occ_mat is not None and occ_mat.shape == mat.shape:
            pos_mask |= np.any(np.abs(occ_mat) > 1e-12, axis=0)
        all_pos = np.flatnonzero(pos_mask)
        return all_pos if len(all_pos) > 0 else np.arange(min(1000, n_trials), dtype=np.int64)
    budget = _default_max_scenarios(req, n_trials)
    idx = _select_tail_scenarios(mat, max_scenarios=budget)
    if occ_mat is None:
        return idx
    extra = _select_tail_scenarios(occ_mat, max_scenarios=budget)
    return np.unique(np.concatenate([idx, extra]))


def _missing_for_basis(
    mat: np.ndarray,
    occ_mat: np.ndarray | None,
    tail_idx: np.ndarray,
    weights: np.ndarray,
    *,
    top_k: int = 1200,
) -> np.ndarray:
    missing = _missing_tail_trials(mat, tail_idx, weights, top_k=top_k)
    if occ_mat is None:
        return missing
    extra = _missing_tail_trials(occ_mat, tail_idx, weights, top_k=top_k)
    if len(extra) == 0:
        return missing
    if len(missing) == 0:
        return extra
    return np.unique(np.concatenate([missing, extra]))


def _take_occurrence(holder: list[np.ndarray] | None) -> np.ndarray | None:
    if not holder:
        return None
    return holder[0]


def _build_vectors_with_occurrence(
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    req: OptimizerRequest,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    snapshot_hashes_out: dict[str, str] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> tuple[list[dict[str, Any]], np.ndarray, np.ndarray | None]:
    holder: list[np.ndarray] | None = [] if _request_needs_occurrence(req) else None
    items, mat = _build_vectors(
        programmes,
        yelt,
        ind_yelt,
        req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        snapshot_hashes_out=snapshot_hashes_out,
        occurrence_holder=holder,
        yelt_by_sim_id=yelt_by_sim_id,
    )
    return items, mat, _take_occurrence(holder)


def _request_uses_integers(req: OptimizerRequest) -> bool:
    """True when the programme has a 0/1 decision, before the retro menu is built."""
    return bool(
        req.min_line_size_share > 1e-6
        or req.min_retro_line_share > 1e-6
        or req.retro_stack_layers
        or req.min_retro_layers is not None
        or req.max_retro_layers is not None
    )


def _portfolio_has_integer_decisions(req: OptimizerRequest, items: list[dict[str, Any]]) -> bool:
    """True only when this book actually has an on/off column.

    A retro line floor does not make the programme mixed-integer until the retro menu is in the model.
    A minimum inwards line does.
    """
    if req.min_line_size_share > 1e-6:
        return True
    has_retro = any(it.get("retro_market") and not it.get("retro_blocked") for it in items)
    if not has_retro:
        return False
    return bool(
        req.min_retro_line_share > 1e-6
        or req.retro_stack_layers
        or req.min_retro_layers is not None
        or req.max_retro_layers is not None
    )


def _whole_book_aep_tvar_cap(req: OptimizerRequest, return_period: float) -> float | None:
    """Tightest portfolio-wide AEP TVaR cap at one return period, if a row sets one."""
    caps: list[float] = []
    for tc in req.tvar_caps:
        if tc.measure != "TVAR" or tc.basis != "AEP":
            continue
        if abs(float(tc.return_period) - float(return_period)) > 1e-6:
            continue
        if not scope_is_whole_book(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key):
            continue
        cap = _active_tvar_cap(tc.max_tvar_m)
        if cap is not None:
            caps.append(cap)
    return min(caps) if caps else None


def _tvar_tail_weight(n_trials: int, rp: float) -> float:
    """Exact Rockafellar–Uryasev 1/k weight matching Rust compute_euler_cotvar."""
    k = _tail_count(int(n_trials), float(rp))
    return 1.0 / float(k)


def _append_epigraph_csr_block(
    mat_t: np.ndarray,
    a_col: int,
    z_start: int,
    starts_out: list[np.ndarray],
    indices_out: list[np.ndarray],
    values_out: list[np.ndarray],
    nnz_offset: int,
    col_map: np.ndarray | None = None,
) -> int:
    """Vectorized CSR builder for `sum_i w_i * loss_{s,i} - alpha - z_s <= 0` scenario rows."""
    if mat_t.size == 0:
        return nnz_offset
    mask = np.abs(mat_t) > 1e-12
    counts = mask.sum(axis=1, dtype=np.int32)
    active_s = np.flatnonzero(counts > 0)
    if active_s.size == 0:
        return nnz_offset
    active_mask = mask[active_s]
    active_mat = mat_t[active_s]
    active_counts = counts[active_s]
    row_lens = active_counts + 2
    nnz_block = int(row_lens.sum())
    r_count = int(active_s.size)

    starts = np.empty(r_count, dtype=np.int32)
    starts[0] = 0
    if r_count > 1:
        np.cumsum(row_lens[:-1], out=starts[1:])

    a_pos = starts + active_counts
    z_pos = a_pos + 1
    is_tail = np.zeros(nnz_block, dtype=bool)
    is_tail[a_pos] = True
    is_tail[z_pos] = True
    data_pos = ~is_tail

    _, local_cols = np.nonzero(active_mask)
    indices = np.empty(nnz_block, dtype=np.int32)
    indices[data_pos] = col_map[local_cols] if col_map is not None else local_cols.astype(np.int32, copy=False)
    indices[a_pos] = int(a_col)
    indices[z_pos] = int(z_start) + active_s.astype(np.int32)

    values = np.empty(nnz_block, dtype=np.float64)
    values[data_pos] = active_mat[active_mask]
    values[a_pos] = -1.0
    values[z_pos] = -1.0

    starts_out.append(starts + int(nnz_offset))
    indices_out.append(indices)
    values_out.append(values)
    return int(nnz_offset) + nnz_block


def _set_mip_warm_start(handle: _HighsModelHandle, warm_w: np.ndarray | None) -> None:
    """Seed HiGHS branch-and-bound with a full primal solution derived from `warm_w`."""
    meta = handle.warm_meta
    if not handle.use_milp or warm_w is None or meta is None or len(warm_w) != handle.m:
        return
    num_col = int(handle.highs.getNumCol())
    if num_col != int(meta["total_cols"]):
        return
    col_val = np.zeros(num_col, dtype=np.float64)
    eff_bounds: list[tuple[float, float]] = meta["eff_bounds"]
    w = np.empty(handle.m, dtype=np.float64)
    for i in range(handle.m):
        lb_i, ub_i = eff_bounds[i]
        w[i] = float(np.clip(float(warm_w[i]), lb_i, ub_i))

    if meta["line_milp"]:
        min_ls = float(meta["min_line_size_share"])
        y_start = int(meta["y_start"])
        assumed_semi: set[int] = meta["assumed_semi_set"]
        for i in range(handle.m):
            if i in assumed_semi:
                if w[i] < min_ls - 1e-7:
                    w[i] = 0.0
                    col_val[y_start + i] = 0.0
                else:
                    col_val[y_start + i] = 1.0
            else:
                col_val[y_start + i] = 1.0 if w[i] > 1e-9 else 0.0

    if meta["n_retro_bin"] > 0:
        retro_idxs: list[int] = meta["retro_idxs"]
        retro_y_start = int(meta["retro_y_start"])
        min_act = float(meta["min_active_line"])
        ry_map: dict[int, float] = {}
        for j, item_i in enumerate(retro_idxs):
            if w[item_i] < max(1e-7, min_act - 1e-7):
                w[item_i] = 0.0
                ry = 0.0
            else:
                ry = 1.0
            col_val[retro_y_start + j] = ry
            ry_map[item_i] = ry
        for s_start, att_specs in meta["tower_s_specs"]:
            for a_offset, (out_idxs, in_idxs) in enumerate(att_specs):
                diff = sum(ry_map.get(idx_o, 0.0) for idx_o in out_idxs) - sum(
                    ry_map.get(idx_in, 0.0) for idx_in in in_idxs
                )
                col_val[s_start + a_offset] = max(0.0, min(1.0, diff))

    col_val[: handle.m] = w
    s_count = handle.s_count

    def _fill_cvar(losses: np.ndarray, a_idx: int, z_start: int, inv_rp: float) -> None:
        if s_count == 0:
            col_val[a_idx] = 0.0
            return
        k_eff = min(s_count, max(1, int(round(1.0 / max(inv_rp, 1e-12)))))
        alpha = float(max(0.0, np.partition(losses, s_count - k_eff)[s_count - k_eff]))
        col_val[a_idx] = alpha
        col_val[z_start : z_start + s_count] = np.maximum(0.0, losses - alpha)

    tail_t: np.ndarray = meta["tail_t"]
    occ_t: np.ndarray | None = meta["occ_t"]
    base_losses = tail_t @ w
    if handle.alpha100_idx is not None and handle.z100_start is not None:
        _fill_cvar(base_losses, handle.alpha100_idx, handle.z100_start, handle.inv_100)
    _fill_cvar(base_losses, handle.alpha250_idx, handle.z250_start, handle.inv_250)
    if handle.alpha1000_idx is not None and handle.z1000_start is not None and handle.inv_1000 is not None:
        _fill_cvar(base_losses, handle.alpha1000_idx, handle.z1000_start, float(handle.inv_1000))
    for a_idx, z_start, sub_arr, inv_rp, use_occ in meta["extra_cvar_specs"]:
        src_t = occ_t if (use_occ and occ_t is not None) else tail_t
        sub_losses = src_t[:, sub_arr] @ w[sub_arr]
        _fill_cvar(sub_losses, a_idx, z_start, inv_rp)

    try:
        sol = highspy.HighsSolution()
        sol.col_value = col_val.tolist()
        handle.highs.setSolution(sol)
    except Exception:
        pass


def _build_highs_model(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_mat: np.ndarray,
    include_tvar_100: bool = False,
    include_tvar_1000: bool = False,
    occ_mat: np.ndarray | None = None,
    occ_tail: np.ndarray | None = None,
    mip_rel_gap: float = 0.005,
    mip_time_limit: float = 120.0,
    warm_w: np.ndarray | None = None,
) -> _HighsModelHandle:
    """Build the HiGHS LP/MILP model once so frontier sweeps can update TVaR bounds and warm-start."""
    m, n_trials = mat.shape
    s_count = tail_mat.shape[1]
    cur_w = np.array([it["current_share"] for it in items], dtype=np.float64)
    profit_1x = np.array([float(it["profit_1x"]) for it in items], dtype=np.float64)
    net_income_1x = np.array([_item_net_income_1x(it) for it in items], dtype=np.float64)

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("time_limit", 60.0)

    var_bounds = _resolve_item_bounds(req, items)
    force_retro_buy = (
        (req.min_retro_layers is not None and req.min_retro_layers > 0)
        or (req.min_retro_premium_m is not None and req.min_retro_premium_m > 1e-6)
    )
    dead_retro_set: set[int] = set()
    if not force_retro_buy:
        for i, it in enumerate(items):
            if (
                it.get("retro_market")
                and not it.get("retro_blocked")
                and var_bounds[i][0] <= 1e-12
                and float(it.get("el_1x") or 0.0) <= 1e-9
                and float(it.get("prem_1x") or 0.0) > 1e-9
            ):
                dead_retro_set.add(i)

    retro_idxs = [
        i
        for i, it in enumerate(items)
        if it.get("retro_market") and not it.get("retro_blocked") and i not in dead_retro_set
    ]
    line_milp = req.min_line_size_share > 1e-6
    stack_retro = bool(req.retro_stack_layers) and bool(retro_idxs)
    retro_line_floor = float(req.min_retro_line_share) > 1e-6
    retro_binary = bool(retro_idxs) and (
        stack_retro
        or retro_line_floor
        or req.min_retro_layers is not None
        or req.max_retro_layers is not None
    )
    n_retro_bin = len(retro_idxs) if retro_binary else 0
    use_milp = line_milp or retro_binary
    if use_milp:
        # Stop once any profit still on the table is within mip_rel_gap of the best portfolio found.
        # A feasible stop on the clock is still kept, and named Feasible.
        h.setOptionValue("time_limit", float(mip_time_limit))
        h.setOptionValue("mip_rel_gap", float(mip_rel_gap))
    _configure_highs_for_reserved_cores(h, use_milp=use_milp)

    # Decision variables w_0..w_{m-1} (strictly capped in [0, 1]; Quota Share capped by max cession)
    eff_bounds: list[tuple[float, float]] = []
    for i, it in enumerate(items):
        lb, ub, _ = var_bounds[i]
        if i in dead_retro_set:
            ub = 0.0
            lb = 0.0
        elif it.get("retro_quota_share") and it.get("retro_max_share") is not None:
            ub = min(ub, float(it["retro_max_share"]))
            lb = min(lb, ub)
        eff_bounds.append((float(lb), float(ub)))
        h.addVar(lb, ub)
        if req.objective == "MIN_TVAR_250":
            h.changeColCost(i, 0.0)
        else:
            h.changeColCost(i, -float(it["profit_1x"]))

    # Optional binary indicators y_i for semi-continuous min line size
    y_start = m
    if line_milp:
        for i in range(m):
            h.addVar(0.0, 1.0)
            h.changeColIntegrality(y_start + i, highspy.HighsVarType.kInteger)

    retro_y_start = m + (m if line_milp else 0)
    if n_retro_bin:
        for _ in range(n_retro_bin):
            h.addVar(0.0, 1.0)
            h.changeColIntegrality(retro_y_start + _, highspy.HighsVarType.kInteger)

    # CVaR variables: only allocate 1-in-100 epigraph vars/rows when a 1-in-100 cap or ratio
    # objective is active (cuts LP size by ~45% when 1-in-100 is uncapped).
    user_tvar_100 = _active_tvar_cap(req.max_tvar_100_m)
    need_tvar_100 = include_tvar_100 or (user_tvar_100 is not None) or (req.objective == "MAX_RETURN_ON_TVAR_100")

    inv_100 = _tvar_tail_weight(n_trials, 100.0)
    inv_250 = _tvar_tail_weight(n_trials, 250.0)
    next_var = retro_y_start + n_retro_bin

    alpha100_idx: int | None = None
    z100_start: int | None = None
    if need_tvar_100:
        alpha100_idx = next_var
        z100_start = alpha100_idx + 1
        h.addVars(s_count + 1, np.zeros(s_count + 1, dtype=np.float64), np.full(s_count + 1, highspy.kHighsInf, dtype=np.float64))
        next_var = z100_start + s_count

    alpha250_idx = next_var
    z250_start = alpha250_idx + 1
    h.addVars(s_count + 1, np.zeros(s_count + 1, dtype=np.float64), np.full(s_count + 1, highspy.kHighsInf, dtype=np.float64))
    next_var = z250_start + s_count

    alpha1000_idx: int | None = None
    z1000_start: int | None = None
    inv_1000: float | None = None
    if include_tvar_1000 or req.objective == "MAX_RETURN_ON_TVAR_1000":
        alpha1000_idx = next_var
        z1000_start = alpha1000_idx + 1
        h.addVars(s_count + 1, np.zeros(s_count + 1, dtype=np.float64), np.full(s_count + 1, highspy.kHighsInf, dtype=np.float64))
        inv_1000 = _tvar_tail_weight(n_trials, 1000.0)
        next_var = z1000_start + s_count

    if req.objective == "MIN_TVAR_250":
        h.changeColCost(alpha250_idx, 1.0)
        h.changeColsCost(
            s_count,
            np.arange(z250_start, z250_start + s_count, dtype=np.int32),
            np.full(s_count, inv_250, dtype=np.float64),
        )
    elif req.objective == "MAX_RISK_ADJUSTED_RETURN" and req.risk_aversion_lambda > 0:
        lam = float(req.risk_aversion_lambda)
        h.changeColCost(alpha250_idx, lam)
        h.changeColsCost(
            s_count,
            np.arange(z250_start, z250_start + s_count, dtype=np.int32),
            np.full(s_count, lam * inv_250, dtype=np.float64),
        )

    # Extra tail caps. TVaR keeps the Rockafellar-Uryasev rows. VaR is a cut, not an epigraph.
    # OEP reads the largest-event column of the same scenario. AEP reads the full-year column.
    extra_tvar_specs: list[tuple[TvarCapConstraint, int, int, list[int], float, bool]] = []
    var_caps: list[TvarCapConstraint] = []
    for tc in req.tvar_caps:
        sub_idxs = _scope_idxs(items, peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
        if tc.measure == "VAR":
            if sub_idxs:
                var_caps.append(tc)
            continue
        if not sub_idxs:
            continue
        a_idx = next_var
        z_start = a_idx + 1
        h.addVars(s_count + 1, np.zeros(s_count + 1, dtype=np.float64), np.full(s_count + 1, highspy.kHighsInf, dtype=np.float64))
        next_var = z_start + s_count
        inv_rp = _tvar_tail_weight(n_trials, float(tc.return_period))
        extra_tvar_specs.append((tc, a_idx, z_start, sub_idxs, inv_rp, tc.basis == "OEP"))

    named_rows: list[tuple[str, int, float, str | None]] = []
    row_cursor = 0

    def add_named_row(label: str, lb: float, ub: float, idxs: list[int], vals: list[float], tag: str | None = None) -> int:
        nonlocal row_cursor
        idx = row_cursor
        h.addRow(lb, ub, len(idxs), idxs, vals)
        named_rows.append((label, idx, ub, tag))
        row_cursor += 1
        return idx

    # Semi-continuous linking rows (min line share only; retro on/off binaries are separate)
    assumed_semi_set: set[int] = set()
    if line_milp:
        for i, it in enumerate(items):
            lb_i, ub_i, locked_i = var_bounds[i]
            if not is_hedge_direction(it["direction"]) and not locked_i and lb_i == 0.0 and ub_i >= req.min_line_size_share:
                assumed_semi_set.add(i)
                h.addRow(-highspy.kHighsInf, 0.0, 2, [i, y_start + i], [1.0, -float(ub_i)])
                row_cursor += 1
                h.addRow(-highspy.kHighsInf, 0.0, 2, [i, y_start + i], [-1.0, float(req.min_line_size_share)])
                row_cursor += 1

    # 1. Total Deployed Capital constraint: sum(assumed (limit - premium) * share + hedge capital * share) <= Fund Capital
    # Optional collateral credit for rated/collateralized UNL retro reduces net trust collateral required.
    assumed_idxs = [i for i, it in enumerate(items) if not is_hedge_direction(it["direction"])]
    retro_credit = _retro_credit_fraction(req)
    cap_idxs: list[int] = []
    cap_coeffs: list[float] = []
    for i in range(m):
        c1x = _item_capital_after_retro_credit(items[i], retro_credit)
        if abs(c1x) > 1e-12:
            cap_idxs.append(i)
            cap_coeffs.append(c1x)
    eff_max_cap = req.effective_max_deployed_capital()
    deployed_row: int | None = None
    deployed_lb = float(req.min_deployed_collateral)
    deployed_ub = float(eff_max_cap)
    capital_coeff = np.zeros(m, dtype=np.float64)
    if cap_idxs:
        for col, coeff in zip(cap_idxs, cap_coeffs):
            capital_coeff[col] = float(coeff)
        deployed_row = add_named_row(
            "Deployed Capital <= Fund Capital ($M)",
            deployed_lb,
            deployed_ub,
            cap_idxs,
            cap_coeffs,
            tag="deployed_capital",
        )

    if retro_idxs and not stack_retro:
        # Bands may overlap. At every loss level within a structure, the lines on that band sum to at most 100%.
        for clique in non_overlapping_cliques(items, retro_idxs):
            h.addRow(-highspy.kHighsInf, 1.0, len(clique), clique, [1.0] * len(clique))
            row_cursor += 1
    if retro_idxs and (req.min_retro_premium_m is not None or req.max_retro_premium_m is not None):
        add_named_row(
            "Retro premium spend ($M)",
            float(req.min_retro_premium_m or 0.0),
            float(req.max_retro_premium_m if req.max_retro_premium_m is not None else 1_000_000.0),
            retro_idxs,
            [float(items[i]["prem_1x"]) for i in retro_idxs],
            tag="retro_spend",
        )
    min_active_line = float(req.min_retro_line_share)
    tower_s_specs: list[tuple[int, list[tuple[list[int], list[int]]]]] = []
    if n_retro_bin:
        # A bought cover is at least the stated line. A layer-count minimum or contiguous tower still refuses a dust/zero share
        # so the solver cannot activate a zero-weight ghost bridge layer to jump a tower gap.
        if min_active_line <= 1e-6 and req.min_retro_layers is not None and req.min_retro_layers > 0:
            min_active_line = 0.05
        if min_active_line <= 1e-6 and stack_retro:
            min_active_line = 0.01
        binary_of = {item_i: retro_y_start + j for j, item_i in enumerate(retro_idxs)}
        for j, i in enumerate(retro_idxs):
            h.addRow(-highspy.kHighsInf, 0.0, 2, [i, retro_y_start + j], [1.0, -1.0])
            row_cursor += 1
            if min_active_line > 0.0:
                h.addRow(-highspy.kHighsInf, 0.0, 2, [i, retro_y_start + j], [-1.0, min_active_line])
                row_cursor += 1
        if req.min_retro_layers is not None or req.max_retro_layers is not None:
            add_named_row(
                "Retro covers bought",
                float(req.min_retro_layers or 0),
                float(req.max_retro_layers if req.max_retro_layers is not None else n_retro_bin),
                list(range(retro_y_start, retro_y_start + n_retro_bin)),
                [1.0] * n_retro_bin,
                tag="retro_count",
            )
        if stack_retro:
            # 1. Non-overlap: at most one bought cover on any shared loss band within a tower group.
            for clique in non_overlapping_cliques(items, retro_idxs):
                ys = [binary_of[i] for i in clique]
                h.addRow(-highspy.kHighsInf, 1.0, len(ys), ys, [1.0] * len(ys))
                row_cursor += 1
            # 2. Contiguous stacking ("where one exhausts the other starts"): at most one tower base
            #    per group; every upper layer must attach at the exact exhaust of a selected layer below.
            for _group, by_att in tower_contiguity_groups(items, retro_idxs).items():
                att_keys = sorted(by_att.keys())
                s_start = next_var
                h.addVars(
                    len(att_keys),
                    np.zeros(len(att_keys), dtype=np.float64),
                    np.ones(len(att_keys), dtype=np.float64),
                )
                next_var = s_start + len(att_keys)
                att_io_list: list[tuple[list[int], list[int]]] = []
                for a_offset, att_key in enumerate(att_keys):
                    out_idxs, in_idxs = by_att[att_key]
                    att_io_list.append((out_idxs, in_idxs))
                    r_cols = [binary_of[i] for i in out_idxs] + [binary_of[j] for j in in_idxs] + [s_start + a_offset]
                    r_vals = [1.0] * len(out_idxs) + [-1.0] * len(in_idxs) + [-1.0]
                    h.addRow(-highspy.kHighsInf, 0.0, len(r_cols), r_cols, r_vals)
                    row_cursor += 1
                tower_s_specs.append((s_start, att_io_list))
                h.addRow(
                    -highspy.kHighsInf,
                    1.0,
                    len(att_keys),
                    list(range(s_start, s_start + len(att_keys))),
                    [1.0] * len(att_keys),
                )
                row_cursor += 1

    # 2. 1-in-100 TVaR (Rockafellar-Uryasev) — only added when capped or optimized.
    tvar_100_row: int | None = None
    if alpha100_idx is not None and z100_start is not None:
        tvar_100_row = add_named_row(
            "Max 1-in-100 AEP TVaR ($M)",
            -highspy.kHighsInf,
            user_tvar_100 if user_tvar_100 is not None else _unbounded_tvar_bound(),
            [alpha100_idx] + list(range(z100_start, z100_start + s_count)),
            [1.0] + [inv_100] * s_count,
            tag="tvar_100",
        )

    # 3. 1-in-250 TVaR (Rockafellar-Uryasev). An empty row is unbounded, not a sentinel cap.
    user_tvar_250 = _active_tvar_cap(req.max_tvar_250_m)
    tvar_250_row = add_named_row(
        "Max 1-in-250 AEP TVaR ($M)",
        -highspy.kHighsInf,
        user_tvar_250 if user_tvar_250 is not None else _unbounded_tvar_bound(),
        [alpha250_idx] + list(range(z250_start, z250_start + s_count)),
        [1.0] + [inv_250] * s_count,
        tag="tvar_250",
    )

    tvar_1000_row: int | None = None
    user_tvar_1000: float | None = None
    if alpha1000_idx is not None and z1000_start is not None and inv_1000 is not None:
        user_tvar_1000 = _whole_book_aep_tvar_cap(req, 1000.0)
        tvar_1000_row = add_named_row(
            "Max 1-in-1000 AEP TVaR ($M)",
            -highspy.kHighsInf,
            user_tvar_1000 if user_tvar_1000 is not None else _unbounded_tvar_bound(),
            [alpha1000_idx] + list(range(z1000_start, z1000_start + s_count)),
            [1.0] + [float(inv_1000)] * s_count,
            tag="tvar_1000",
        )

    # 4. EL / Capital Ratio Cap
    if req.max_el_capital_ratio is not None:
        el_coeffs = [
            -float(items[i]["el_1x"]) if is_hedge_direction(items[i]["direction"]) else float(items[i]["el_1x"])
            for i in range(m)
        ]
        add_named_row(
            "Max EL / Capital Ratio",
            -highspy.kHighsInf,
            float(req.max_el_capital_ratio * req.total_capital),
            list(range(m)),
            el_coeffs,
            tag="el_cap",
        )

    # 5. Region-Peril Limit Caps. A layer counts once. Empty region is the whole peril.
    for cap in req.region_peril_caps:
        rp_idxs = [
            i
            for i in assumed_idxs
            if layer_in_scope(
                list(items[i]["region_perils"]),
                peril=cap.peril,
                region=cap.region,
                region_peril_key=cap.region_peril_key,
            )
        ]
        if rp_idxs:
            label = _scope_label(peril=cap.peril, region=cap.region, region_peril_key=cap.region_peril_key) or cap.region_peril_key
            add_named_row(
                f"Region-Peril Cap: {label} ($M)",
                -highspy.kHighsInf,
                float(cap.max_limit_m),
                rp_idxs,
                [float(items[i]["limit_1x"]) for i in rp_idxs],
            )

    # 6. Single-Cedent Concentration Cap
    if req.max_single_cedent_limit_m is not None:
        by_cedent: dict[str, list[int]] = {}
        for i in assumed_idxs:
            by_cedent.setdefault(items[i]["cedent_name"], []).append(i)
        for ced, idxs in by_cedent.items():
            add_named_row(
                f"Single Cedent Cap: {ced} ($M)",
                -highspy.kHighsInf,
                float(req.max_single_cedent_limit_m),
                idxs,
                [float(items[i]["limit_1x"]) for i in idxs],
            )

    # 7. Max Retro Spend (% of Gross Premium). Hedges locked at their line are already bought, so only
    # spend the solver can still choose counts against the cap.
    spend_idxs = [
        i for i, it in enumerate(items) if is_hedge_direction(it["direction"]) and not var_bounds[i][2]
    ]
    if spend_idxs and assumed_idxs:
        r_idx = spend_idxs + assumed_idxs
        r_val = [float(items[i]["prem_1x"]) for i in spend_idxs] + [
            -float(req.max_retro_spend_pct_gross_prem * items[i]["prem_1x"]) for i in assumed_idxs
        ]
        add_named_row("Max Retro Spend (% Gross Prem)", -highspy.kHighsInf, 0.0, r_idx, r_val)

    # 8. Extra dynamic TVaR constraints. AEP TVaR keeps the historical name.
    for tc, a_idx, z_start, _, inv_rp, _use_occ in extra_tvar_specs:
        scope = scope_phrase(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
        if tc.basis == "OEP":
            title = f"Max 1-in-{int(tc.return_period)} {OEP_BASIS_LABEL} TVaR{scope} ($M)"
        else:
            title = f"Max 1-in-{int(tc.return_period)} TVaR{scope} ($M)"
        add_named_row(
            title,
            -highspy.kHighsInf,
            float(tc.max_tvar_m),
            [a_idx] + list(range(z_start, z_start + s_count)),
            [1.0] + [inv_rp] * s_count,
        )

    # 9. Aggregate / Occurrence mix caps (% of total assumed deployed limit)
    if req.max_aggregate_share_pct is not None and assumed_idxs:
        p_agg = float(req.max_aggregate_share_pct) / 100.0
        agg_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_agg) if items[i].get("layer_structure") == "AGGREGATE" else -p_agg)
            for i in assumed_idxs
        ]
        add_named_row(
            f"Max Aggregate Mix ({req.max_aggregate_share_pct:.1f}% Limit)",
            -highspy.kHighsInf,
            0.0,
            assumed_idxs,
            agg_coeffs,
            tag="agg_mix",
        )
    if req.max_occurrence_share_pct is not None and assumed_idxs:
        p_occ = float(req.max_occurrence_share_pct) / 100.0
        occ_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_occ) if items[i].get("layer_structure") == "OCCURRENCE" else -p_occ)
            for i in assumed_idxs
        ]
        add_named_row(
            f"Max Occurrence Mix ({req.max_occurrence_share_pct:.1f}% Limit)",
            -highspy.kHighsInf,
            0.0,
            assumed_idxs,
            occ_coeffs,
            tag="occ_mix",
        )

    # 10. Return-on-Capital (RoC) constraints:
    # - EXPECTED: pure linear constraint on expected profit
    # - TVAR: seed globally valid outer-approximation cuts; refined to exact 100k TVaR via cutting planes
    # - VAR: refined to exact 100k VaR via local Co-VaR cutting planes (+ convex TVaR fallback)
    yield_rate = (
        float(getattr(req, "collateral_yield_pct", 0.0) or 0.0)
        - float(getattr(req, "management_fee_pct", 0.0) or 0.0)
    ) / 100.0
    yield_m = float(req.total_capital) * yield_rate
    for rc in req.roc_constraints:
        if rc.metric == "EXPECTED":
            min_profit_m = (float(rc.min_roc_pct) / 100.0) * float(req.total_capital) - yield_m
            add_named_row(
                _roc_constraint_label(rc),
                min_profit_m,
                highspy.kHighsInf,
                list(range(m)),
                [float(profit_1x[i]) for i in range(m)],
                tag=f"roc_expected:{rc.min_roc_pct}",
            )

    tvar_roc_constraints = [rc for rc in req.roc_constraints if rc.metric == "TVAR"]
    if tvar_roc_constraints and m > 0 and n_trials > 0:
        seed_weights: list[np.ndarray] = []
        if float(np.sum(np.abs(cur_w))) > 1e-6:
            seed_weights.append(cur_w)
        eq_w = np.array([0.0 if is_hedge_direction(it["direction"]) else 1.0 for it in items], dtype=np.float64)
        if float(np.sum(eq_w)) > 1e-6:
            seed_weights.append(eq_w)
        for sw in seed_weights:
            for rc in tvar_roc_constraints:
                rp = float(rc.return_period or 10.0)
                rhs = yield_m - (float(rc.min_roc_pct) / 100.0) * float(req.total_capital)
                loss_mat = _loss_matrix_for(rc.basis, mat, occ_mat)
                s_loss = _portfolio_loss_vec(loss_mat, sw)
                grad = _tvar_subgradient(loss_mat, s_loss, rp)
                coeffs = [float(grad[i] - net_income_1x[i]) for i in range(m)]
                h.addRow(-highspy.kHighsInf, rhs, m, list(range(m)), coeffs)
                row_cursor += 1

    # Vectorized NumPy CSR insertion for all scenario epigraph rows (avoids GIL-bound Python row loops)
    tail_t = np.ascontiguousarray(tail_mat.T, dtype=np.float64)
    occ_t = np.ascontiguousarray(occ_tail.T, dtype=np.float64) if occ_tail is not None else None
    starts_blocks: list[np.ndarray] = []
    indices_blocks: list[np.ndarray] = []
    values_blocks: list[np.ndarray] = []
    nnz_offset = 0

    if alpha100_idx is not None and z100_start is not None:
        nnz_offset = _append_epigraph_csr_block(
            tail_t, alpha100_idx, z100_start, starts_blocks, indices_blocks, values_blocks, nnz_offset
        )
    nnz_offset = _append_epigraph_csr_block(
        tail_t, alpha250_idx, z250_start, starts_blocks, indices_blocks, values_blocks, nnz_offset
    )
    if alpha1000_idx is not None and z1000_start is not None:
        nnz_offset = _append_epigraph_csr_block(
            tail_t, alpha1000_idx, z1000_start, starts_blocks, indices_blocks, values_blocks, nnz_offset
        )
    extra_cvar_specs: list[tuple[int, int, np.ndarray, float, bool]] = []
    if extra_tvar_specs:
        for _, a_idx, z_start, sub_idxs, inv_rp, use_occ in extra_tvar_specs:
            sub_arr = np.asarray(sub_idxs, dtype=np.int32)
            extra_cvar_specs.append((a_idx, z_start, sub_arr, float(inv_rp), bool(use_occ)))
            src_t = occ_t if (use_occ and occ_t is not None) else tail_t
            nnz_offset = _append_epigraph_csr_block(
                src_t[:, sub_arr],
                a_idx,
                z_start,
                starts_blocks,
                indices_blocks,
                values_blocks,
                nnz_offset,
                col_map=sub_arr,
            )

    if starts_blocks:
        all_starts = starts_blocks[0] if len(starts_blocks) == 1 else np.concatenate(starts_blocks)
        all_indices = indices_blocks[0] if len(indices_blocks) == 1 else np.concatenate(indices_blocks)
        all_values = values_blocks[0] if len(values_blocks) == 1 else np.concatenate(values_blocks)
        num_bulk_rows = int(all_starts.size)
        h.addRows(
            num_bulk_rows,
            np.full(num_bulk_rows, -highspy.kHighsInf, dtype=np.float64),
            np.zeros(num_bulk_rows, dtype=np.float64),
            int(all_indices.size),
            all_starts,
            all_indices,
            all_values,
        )
        row_cursor += num_bulk_rows

    warm_meta: dict[str, Any] | None = None
    if use_milp:
        warm_meta = {
            "total_cols": int(next_var),
            "eff_bounds": eff_bounds,
            "line_milp": line_milp,
            "min_line_size_share": float(req.min_line_size_share),
            "y_start": int(y_start),
            "assumed_semi_set": assumed_semi_set,
            "n_retro_bin": int(n_retro_bin),
            "retro_idxs": retro_idxs,
            "retro_y_start": int(retro_y_start),
            "min_active_line": float(min_active_line),
            "tower_s_specs": tower_s_specs,
            "tail_t": tail_t,
            "occ_t": occ_t,
            "extra_cvar_specs": extra_cvar_specs,
        }

    handle = _HighsModelHandle(
        highs=h,
        m=m,
        use_milp=use_milp,
        cur_w=cur_w,
        profit_1x=profit_1x,
        net_income_1x=net_income_1x,
        total_capital=req.total_capital,
        named_rows=named_rows,
        tvar_100_row=tvar_100_row,
        tvar_250_row=tvar_250_row,
        s_count=s_count,
        alpha100_idx=alpha100_idx,
        z100_start=z100_start,
        inv_100=inv_100,
        alpha250_idx=alpha250_idx,
        z250_start=z250_start,
        inv_250=inv_250,
        alpha1000_idx=alpha1000_idx,
        z1000_start=z1000_start,
        inv_1000=inv_1000,
        tvar_1000_row=tvar_1000_row,
        user_tvar_1000_m=user_tvar_1000,
        deployed_row=deployed_row,
        deployed_lb=deployed_lb,
        deployed_ub=deployed_ub,
        capital_coeff=capital_coeff,
        roc_constraints=list(req.roc_constraints),
        user_tvar_100_m=user_tvar_100,
        user_tvar_250_m=user_tvar_250,
        var_caps=var_caps,
        extra_alpha_idxs=[a_idx for _tc, a_idx, _z, _sub, _inv, _occ in extra_tvar_specs],
        scope_items=items,
        occ_mat=occ_mat,
        collateral_yield_pct=float(getattr(req, "collateral_yield_pct", 0.0) or 0.0),
        management_fee_pct=float(getattr(req, "management_fee_pct", 0.0) or 0.0),
        warm_meta=warm_meta,
    )
    if warm_w is not None and use_milp:
        _set_mip_warm_start(handle, warm_w)
    return handle


def _extract_diagnostics(
    handle: _HighsModelHandle,
    *,
    mat: np.ndarray,
    opt_w: np.ndarray,
    sol: Any,
    ub_overrides: dict[int, float] | None = None,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
) -> list[ConstraintDiagnostic]:
    if occ_mat is None:
        occ_mat = handle.occ_mat
    ub_map = ub_overrides or {}
    row_duals = sol.row_dual if (not handle.use_milp and sol is not None) else []
    row_values = sol.row_value if sol is not None else []

    multi = _fast_var_tvar_multi(mat, opt_w, [100.0, 250.0])
    opt_tvar_100 = float(multi[0][1])
    opt_tvar_250 = float(multi[1][1])

    diags: list[ConstraintDiagnostic] = []
    yield_m = handle.total_capital * (
        (float(getattr(handle, "collateral_yield_pct", 0.0) or 0.0) - float(getattr(handle, "management_fee_pct", 0.0) or 0.0))
        / 100.0
    )
    for label, r_idx, orig_ub, tag in handle.named_rows:
        ub = ub_map.get(r_idx, orig_ub)
        raw_act = float(row_values[r_idx]) if r_idx < len(row_values) else 0.0
        act = raw_act if math.isfinite(raw_act) else 0.0
        limit_disp = ub
        if tag == "tvar_100":
            act = opt_tvar_100
        elif tag == "tvar_250":
            act = opt_tvar_250
        elif tag == "tvar_1000":
            act = float(_fast_var_tvar_multi(mat, opt_w, [1000.0])[0][1])
        elif tag == "el_cap":
            act = act / handle.total_capital
            limit_disp = ub / handle.total_capital
        elif tag and tag.startswith("roc_expected:"):
            min_roc_pct = float(tag.split(":", 1)[1])
            act = ((float(np.dot(opt_w, handle.profit_1x)) + yield_m) / handle.total_capital) * 100.0
            limit_disp = min_roc_pct
            slack = act - limit_disp
            shadow = None
            if r_idx < len(row_duals) and not handle.use_milp:
                raw_dual = abs(float(row_duals[r_idx]))
                if math.isfinite(raw_dual):
                    shadow = round(raw_dual, 5)
            diags.append(
                ConstraintDiagnostic(
                    name=label,
                    limit_value=round(limit_disp, 4),
                    actual_value=round(act, 4),
                    slack=round(slack, 4),
                    binding=abs(slack) < 0.25,
                    shadow_price=shadow,
                )
            )
            continue
        if tag in ("tvar_100", "tvar_250", "tvar_1000") and _active_tvar_cap(limit_disp) is None:
            continue
        slack = limit_disp - act
        shadow: float | None = None
        if r_idx < len(row_duals) and not handle.use_milp:
            raw_dual = abs(float(row_duals[r_idx]))
            if math.isfinite(raw_dual):
                shadow = round(raw_dual, 5)
        diags.append(
            ConstraintDiagnostic(
                name=label,
                limit_value=round(limit_disp, 4),
                actual_value=round(act, 4),
                slack=round(slack, 4),
                binding=abs(slack) < (0.01 if tag == "el_cap" else 0.5),
                shadow_price=shadow,
            )
        )

    rp_rocs = [rc for rc in (handle.roc_constraints or []) if rc.metric in ("VAR", "TVAR")]
    if rp_rocs:
        net_inc = float(np.dot(opt_w, handle.net_income_1x))
        aep_rps = sorted({float(rc.return_period or 10.0) for rc in rp_rocs if rc.basis != "OEP"})
        aep_vt = _eval_var_tvar_at_rps(_portfolio_loss_vec(mat, opt_w), aep_rps) if aep_rps else {}
        for rc in rp_rocs:
            rp = float(rc.return_period or 10.0)
            if rc.basis == "OEP":
                roc_loss = _portfolio_loss_vec(_loss_matrix_for("OEP", mat, occ_mat), opt_w)
                pair = _eval_var_tvar_at_rps(roc_loss, [rp])[rp]
            else:
                roc_loss = _portfolio_loss_vec(mat, opt_w)
                pair = aep_vt[rp]
            loss_rp = tail_statistic(pair[0], pair[1], rc.metric)
            act_roc = _return_period_roc_pct(
                net_income=net_inc,
                yield_m=yield_m,
                loss_rp=loss_rp,
                total_capital=handle.total_capital,
                items=handle.scope_items or [],
                weights=opt_w,
                port_loss=roc_loss,
                return_period=rp,
                metric=rc.metric,
            )
            slack = act_roc - float(rc.min_roc_pct)
            diags.append(
                ConstraintDiagnostic(
                    name=_roc_constraint_label(rc),
                    limit_value=round(float(rc.min_roc_pct), 4),
                    actual_value=round(act_roc, 4),
                    slack=round(slack, 4),
                    binding=abs(slack) < 0.25,
                    shadow_price=None,
                )
            )

    return diags


def _enforce_roc_cutting_planes(
    handle: _HighsModelHandle,
    *,
    mat: np.ndarray,
    status_str: str,
    sol: Any,
    opt_w: np.ndarray,
    max_iters: int = 16,
    tol_pct: float = 0.05,
    restore_var_cuts: bool = False,
    occ_mat: np.ndarray | None = None,
) -> tuple[str, Any, np.ndarray, int]:
    if occ_mat is None:
        occ_mat = handle.occ_mat
    """Iteratively add exact TVaR / local Co-VaR cuts until all return-period RoC constraints hold on 100k trials.

    Returns (status_str, sol, opt_w, temp_var_cut_start_row) where temp_var_cut_start_row >= 0
    when temporary VAR cuts were appended and should be deleted after extracting diagnostics.
    """
    rp_rocs = [rc for rc in (handle.roc_constraints or []) if rc.metric in ("VAR", "TVAR")]
    if not rp_rocs or status_str not in ("Optimal", "Feasible"):
        return status_str, sol, opt_w, -1

    h = handle.highs
    m = handle.m
    yield_m = handle.total_capital * ((float(handle.collateral_yield_pct) - float(handle.management_fee_pct)) / 100.0)
    unique_rps = sorted({float(rc.return_period or 10.0) for rc in rp_rocs})
    temp_var_start = h.getNumRow() if restore_var_cuts else -1
    var_cuts_added = 0

    best_feasible_w: np.ndarray | None = None
    best_feasible_sol: Any = None
    best_feasible_status: str | None = None
    best_feasible_profit = -float("inf")

    for it_num in range(max_iters):
        net_inc = float(np.dot(opt_w, handle.net_income_1x))
        aep_loss = _portfolio_loss_vec(mat, opt_w)
        aep_vt = _eval_var_tvar_at_rps(aep_loss, unique_rps)

        violated_cuts: list[tuple[RocConstraint, float, bool, np.ndarray, np.ndarray]] = []
        for rc in rp_rocs:
            rp = float(rc.return_period or 10.0)
            loss_mat = _loss_matrix_for(rc.basis, mat, occ_mat)
            if rc.basis == "OEP":
                port_loss = _portfolio_loss_vec(loss_mat, opt_w)
                pair = _eval_var_tvar_at_rps(port_loss, [rp])[rp]
            else:
                port_loss = aep_loss
                pair = aep_vt[rp]
            loss_rp = tail_statistic(pair[0], pair[1], rc.metric)
            act_roc = _return_period_roc_pct(
                net_income=net_inc,
                yield_m=yield_m,
                loss_rp=loss_rp,
                total_capital=handle.total_capital,
                items=handle.scope_items or [],
                weights=opt_w,
                port_loss=port_loss,
                return_period=rp,
                metric=rc.metric,
            )
            if act_roc < float(rc.min_roc_pct) - tol_pct:
                use_tvar_grad = rc.metric == "TVAR" or it_num >= 8
                violated_cuts.append((rc, loss_rp, use_tvar_grad, loss_mat, port_loss))

        if not violated_cuts:
            prof = float(np.dot(opt_w, handle.profit_1x))
            if prof > best_feasible_profit:
                best_feasible_w = opt_w.copy()
                best_feasible_sol = sol
                best_feasible_status = status_str
                best_feasible_profit = prof
            break

        for rc, loss_rp, use_tvar_grad, loss_mat, port_loss in violated_cuts:
            rp = float(rc.return_period or 10.0)
            rhs = yield_m - (float(rc.min_roc_pct) / 100.0) * handle.total_capital
            if use_tvar_grad:
                grad = _tvar_subgradient(loss_mat, port_loss, rp)
            else:
                grad = _var_local_gradient(loss_mat, port_loss, opt_w, rp, loss_rp)
            income = _income_with_tail_rip(handle.net_income_1x, handle.scope_items or [], port_loss, rp, rc.metric)
            coeffs = [float(grad[i] - income[i]) for i in range(m)]
            h.addRow(-highspy.kHighsInf, rhs, m, list(range(m)), coeffs)
            if rc.metric == "VAR":
                var_cuts_added += 1

        h.run()
        status_str = h.modelStatusToString(h.getModelStatus())
        sol = h.getSolution()
        if status_str not in ("Optimal", "Feasible") or len(sol.col_value) < m:
            if best_feasible_w is not None:
                return best_feasible_status or "Feasible", best_feasible_sol, best_feasible_w, (temp_var_start if var_cuts_added > 0 else -1)
            return status_str, sol, handle.cur_w, (temp_var_start if var_cuts_added > 0 else -1)
        cand_w = np.array(sol.col_value[:m], dtype=np.float64)
        opt_w = cand_w if np.all(np.isfinite(cand_w)) else handle.cur_w

    return status_str, sol, opt_w, (temp_var_start if (restore_var_cuts and var_cuts_added > 0) else -1)


def _enforce_var_cap_cuts(
    handle: _HighsModelHandle,
    *,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    occ_mat: np.ndarray | None,
    status_str: str,
    sol: Any,
    opt_w: np.ndarray,
    max_iters: int = 8,
) -> tuple[str, Any, np.ndarray, int]:
    """VaR is not a Rockafellar-Uryasev epigraph. Cut it with the same local Co-VaR gradient RoC already uses.

    The returned row index is where those cuts start. They are local, so the caller drops them
    before the same model is solved again.
    """
    caps = list(handle.var_caps or [])
    if not caps or status_str not in ("Optimal", "Feasible"):
        return status_str, sol, opt_w, -1
    h = handle.highs
    m = handle.m
    cut_start = h.getNumRow()
    for _ in range(max_iters):
        added = False
        for tc in caps:
            loss_mat = _loss_matrix_for(tc.basis, mat, occ_mat)
            idxs = _scope_idxs(items or [], peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
            if not idxs or loss_mat.shape[1] == 0:
                continue
            port = _scoped_port_loss(loss_mat, opt_w, idxs)
            rp = float(tc.return_period)
            var_v, _tvar_v = _eval_var_tvar_at_rps(port, [rp])[rp]
            if var_v <= float(tc.max_tvar_m) + _TVAR_ABS_EPS:
                continue
            grad = _var_local_gradient(loss_mat, port, opt_w, rp, var_v)
            allowed = set(idxs)
            for i in range(m):
                if i not in allowed:
                    grad[i] = 0.0
            raw = float(np.dot(grad, opt_w))
            if abs(raw) > 1e-9 and var_v > 1e-9:
                grad *= var_v / raw
            h.addRow(-highspy.kHighsInf, float(tc.max_tvar_m), m, list(range(m)), [float(v) for v in grad])
            added = True
        if not added:
            break
        h.run()
        status_str = h.modelStatusToString(h.getModelStatus())
        sol = h.getSolution()
        if status_str not in ("Optimal", "Feasible") or len(sol.col_value) < m:
            break
        candidate = np.array(sol.col_value[:m], dtype=np.float64)
        if not np.all(np.isfinite(candidate)):
            break
        opt_w = candidate
    if h.getNumRow() <= cut_start:
        cut_start = -1
    return status_str, sol, opt_w, cut_start


def _set_linear_costs(handle: _HighsModelHandle, weight_costs: np.ndarray) -> None:
    """Replace the linear objective. Columns after the line shares are zeroed."""
    h = handle.highs
    m = handle.m
    costs = np.asarray(weight_costs, dtype=np.float64)
    h.changeColsCost(m, np.arange(m, dtype=np.int32), costs)
    n_cols = int(h.getNumCol())
    if n_cols > m:
        h.changeColsCost(n_cols - m, np.arange(m, n_cols, dtype=np.int32), np.zeros(n_cols - m, dtype=np.float64))


def _set_max_profit_objective(handle: _HighsModelHandle) -> None:
    _set_linear_costs(handle, -np.asarray(handle.profit_1x, dtype=np.float64))


def _set_min_collateral_objective(handle: _HighsModelHandle) -> None:
    coeff = handle.capital_coeff if handle.capital_coeff is not None else np.zeros(handle.m, dtype=np.float64)
    _set_linear_costs(handle, np.asarray(coeff, dtype=np.float64))


def _set_min_tvar_objective(handle: _HighsModelHandle, axis: str) -> bool:
    """Rockafellar–Uryasev: minimize α + (1 / (p N)) Σ z. Returns False when that tail is not in the model."""
    if axis == "tvar_100":
        alpha, z_start, inv = handle.alpha100_idx, handle.z100_start, handle.inv_100
    elif axis == "tvar_1000":
        alpha, z_start, inv = handle.alpha1000_idx, handle.z1000_start, handle.inv_1000
    else:
        alpha, z_start, inv = handle.alpha250_idx, handle.z250_start, handle.inv_250
    if alpha is None or z_start is None or inv is None:
        return False
    _set_linear_costs(handle, np.zeros(handle.m, dtype=np.float64))
    h = handle.highs
    h.changeColCost(int(alpha), 1.0)
    h.changeColsCost(
        handle.s_count,
        np.arange(int(z_start), int(z_start) + handle.s_count, dtype=np.int32),
        np.full(handle.s_count, float(inv), dtype=np.float64),
    )
    return True


def _solve_handle(
    handle: _HighsModelHandle,
    *,
    mat: np.ndarray,
    max_tvar_100_m: float | None = None,
    max_tvar_250_m: float | None = None,
    max_tvar_1000_m: float | None = None,
    max_deployed_m: float | None = None,
    w_mat_buf: np.ndarray | None = None,
    restore_var_cuts: bool = False,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic]]:
    """Run HiGHS on an existing model handle (optionally updating TVaR or collateral upper bounds)."""
    h = handle.highs
    m = handle.m
    ub_overrides: dict[int, float] = {}

    def _apply_tail_bound(row: int | None, requested: float | None, user_cap: float | None) -> None:
        if row is None or requested is None:
            return
        bound = float(requested)
        cap = _active_tvar_cap(user_cap)
        if cap is not None:
            bound = min(bound, cap)
        if _active_tvar_cap(bound) is None:
            h.changeRowBounds(row, -highspy.kHighsInf, highspy.kHighsInf)
            return
        h.changeRowBounds(row, -highspy.kHighsInf, bound)
        ub_overrides[row] = bound

    def _apply_deployed_bound(requested: float | None) -> None:
        if handle.deployed_row is None or requested is None:
            return
        ub = min(float(requested), float(handle.deployed_ub))
        lb = float(handle.deployed_lb)
        h.changeRowBounds(handle.deployed_row, lb, ub)
        ub_overrides[handle.deployed_row] = ub

    _apply_tail_bound(handle.tvar_100_row, max_tvar_100_m, handle.user_tvar_100_m)
    _apply_tail_bound(handle.tvar_250_row, max_tvar_250_m, handle.user_tvar_250_m)
    _apply_tail_bound(handle.tvar_1000_row, max_tvar_1000_m, handle.user_tvar_1000_m)
    _apply_deployed_bound(max_deployed_m)

    h.run()
    status_str = h.modelStatusToString(h.getModelStatus())
    sol = h.getSolution()
    if len(sol.col_value) >= m:
        candidate_w = np.array(sol.col_value[:m], dtype=np.float64)
        opt_w = candidate_w if np.all(np.isfinite(candidate_w)) else handle.cur_w
    else:
        opt_w = handle.cur_w

    occ_mat = handle.occ_mat
    status_str, sol, opt_w, temp_cut_start = _enforce_roc_cutting_planes(
        handle,
        mat=mat,
        status_str=status_str,
        sol=sol,
        opt_w=opt_w,
        restore_var_cuts=restore_var_cuts,
        occ_mat=occ_mat,
    )
    status_str, sol, opt_w, var_cut_start = _enforce_var_cap_cuts(
        handle,
        items=handle.scope_items or [],
        mat=mat,
        occ_mat=occ_mat,
        status_str=status_str,
        sol=sol,
        opt_w=opt_w,
    )

    diags = _extract_diagnostics(
        handle, mat=mat, opt_w=opt_w, sol=sol, ub_overrides=ub_overrides, w_mat_buf=w_mat_buf, occ_mat=occ_mat
    )
    if var_cut_start >= 0 and h.getNumRow() > var_cut_start:
        h.deleteRows(var_cut_start, h.getNumRow() - 1)
    if temp_cut_start >= 0 and h.getNumRow() > temp_cut_start:
        h.deleteRows(temp_cut_start, h.getNumRow() - 1)
    solver_name = "HiGHS MILP" if handle.use_milp else "HiGHS LP"
    return solver_name, status_str, opt_w, diags


def _solve_max_return_on_collateral(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_mat: np.ndarray,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
    occ_tail: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic]]:
    """Maximize expected underwriting profit / trust collateral.

    Trust collateral is linear in the line: max(0, limit − premium) for an assumed
    deal (cash held in the trust) and the premium paid for a hedge. Dinkelbach's
    method solves the fractional program with linear subproblems, then polishes to
    the largest-profit portfolio that still holds the optimal ratio.
    """
    base_req = req.model_copy(update={"objective": "MAX_EXPECTED_PROFIT"})
    handle = _build_highs_model(
        req=base_req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        occ_mat=occ_mat,
        occ_tail=occ_tail,
        mip_time_limit=25.0,
    )
    h = handle.highs
    m = handle.m
    profit = handle.profit_1x
    retro_credit = _retro_credit_fraction(req)
    capital = np.array([_item_capital_after_retro_credit(it, retro_credit) for it in items], dtype=np.float64)
    solver_name = "HiGHS MILP (Collateral)" if handle.use_milp else "HiGHS LP (Collateral)"

    h.run()
    status_str = h.modelStatusToString(h.getModelStatus())
    sol = h.getSolution()
    if status_str not in ("Optimal", "Feasible") or len(sol.col_value) < m:
        diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
        return solver_name, status_str, handle.cur_w, diags

    w0 = np.array(sol.col_value[:m], dtype=np.float64)
    if not np.all(np.isfinite(w0)):
        diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
        return solver_name, status_str, handle.cur_w, diags

    if any(rc.metric in ("VAR", "TVAR") for rc in (handle.roc_constraints or [])):
        status_str, sol, w0, _ = _enforce_roc_cutting_planes(
            handle, mat=mat, status_str=status_str, sol=sol, opt_w=w0, max_iters=12
        )
        if status_str not in ("Optimal", "Feasible"):
            diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
            return solver_name, status_str, handle.cur_w, diags

    best_w = w0.copy()
    best_sol = sol
    best_status = status_str
    profit0 = float(np.dot(best_w, profit))
    collateral0 = float(np.dot(best_w, capital))
    if profit0 <= 1e-6 or collateral0 <= 1e-6:
        diags = _extract_diagnostics(handle, mat=mat, opt_w=best_w, sol=best_sol, w_mat_buf=w_mat_buf)
        return solver_name, best_status, best_w, diags

    lam = profit0 / collateral0
    best_ratio = lam
    best_profit = profit0

    for _ in range(8):
        for i in range(m):
            h.changeColCost(i, -(float(profit[i]) - lam * float(capital[i])))
        if handle.use_milp:
            _set_mip_warm_start(handle, best_w)
        h.run()
        st = h.modelStatusToString(h.getModelStatus())
        if st not in ("Optimal", "Feasible"):
            break
        cur_sol = h.getSolution()
        if len(cur_sol.col_value) < m:
            break
        w_k = np.array(cur_sol.col_value[:m], dtype=np.float64)
        if not np.all(np.isfinite(w_k)):
            break
        prof_k = float(np.dot(w_k, profit))
        col_k = float(np.dot(w_k, capital))
        if prof_k <= 1e-6 or col_k <= 1e-6:
            break
        if prof_k - lam * col_k <= 1e-5:
            break
        next_lam = prof_k / col_k
        improved = next_lam > best_ratio + 1e-6 or (abs(next_lam - best_ratio) <= 1e-6 and prof_k > best_profit)
        if improved:
            best_w = w_k.copy()
            best_sol = cur_sol
            best_status = st
            best_ratio = next_lam
            best_profit = prof_k
        if next_lam <= lam + 1e-6:
            break
        lam = next_lam

    for i in range(m):
        h.changeColCost(i, -float(profit[i]))
    ratio_lb = max(0.0, best_ratio - 1e-5)
    polish_vals = [float(profit[i]) - ratio_lb * float(capital[i]) for i in range(m)]
    h.addRow(0.0, highspy.kHighsInf, m, list(range(m)), polish_vals)
    if handle.use_milp:
        _set_mip_warm_start(handle, best_w)
    h.run()
    pol_status = h.modelStatusToString(h.getModelStatus())
    if pol_status in ("Optimal", "Feasible"):
        pol_sol = h.getSolution()
        if len(pol_sol.col_value) >= m:
            w_pol = np.array(pol_sol.col_value[:m], dtype=np.float64)
            if np.all(np.isfinite(w_pol)):
                pol_prof = float(np.dot(w_pol, profit))
                pol_col = float(np.dot(w_pol, capital))
                pol_ratio = (pol_prof / pol_col) if pol_col > 1e-6 else 0.0
                if pol_prof > 1e-6 and pol_ratio >= best_ratio - 2e-5 and pol_prof >= best_profit - 1e-4:
                    best_w = w_pol
                    best_sol = pol_sol
                    best_status = pol_status

    if any(rc.metric in ("VAR", "TVAR") for rc in (handle.roc_constraints or [])):
        best_status, best_sol, best_w, _ = _enforce_roc_cutting_planes(
            handle, mat=mat, status_str=best_status, sol=best_sol, opt_w=best_w, max_iters=12
        )
    if handle.var_caps:
        best_status, best_sol, best_w, _ = _enforce_var_cap_cuts(
            handle,
            items=items,
            mat=mat,
            occ_mat=occ_mat,
            status_str=best_status,
            sol=best_sol,
            opt_w=best_w,
        )

    diags = _extract_diagnostics(handle, mat=mat, opt_w=best_w, sol=best_sol, w_mat_buf=w_mat_buf)
    del handle, h
    return solver_name, best_status, best_w, diags


def _tail_row_bounds(req: OptimizerRequest, budget_250: float | None = None) -> tuple[float, float]:
    """HiGHS bounds for one solve.

    A set 1-in-100 row stays at that max. It is not replaced by the 1-in-250 budget.
    A set 1-in-250 row is a ceiling: a frontier budget may be tighter, never looser.
    An empty row is unbounded.
    """
    cap_100 = _active_tvar_cap(req.max_tvar_100_m)
    bound_100 = cap_100 if cap_100 is not None else _unbounded_tvar_bound()
    cap_250 = _active_tvar_cap(req.max_tvar_250_m)
    if budget_250 is None:
        bound_250 = cap_250 if cap_250 is not None else _unbounded_tvar_bound()
    else:
        bound_250 = float(budget_250)
        if cap_250 is not None:
            bound_250 = min(bound_250, cap_250)
    return bound_100, bound_250


def _portfolio_constraint_breaches(
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    *,
    tvar_100_limit: float | None = None,
    tvar_250_limit: float | None = None,
    occ_mat: np.ndarray | None = None,
) -> list[str]:
    """Names of set constraints this book breaks, using the same definitions as the baseline readout.

    Pass the limits that were actually enforced. None means that tail row is not set.
    A breach is over the cap, not within a percentage slack.
    """
    breaches: list[str] = []
    m, n_trials = mat.shape
    w = np.asarray(weights, dtype=np.float64)
    port_loss = _portfolio_loss_vec(mat, w)
    cap_100 = _active_tvar_cap(tvar_100_limit)
    cap_250 = _active_tvar_cap(tvar_250_limit)

    rps: set[float] = set()
    if cap_100 is not None:
        rps.add(100.0)
    if cap_250 is not None:
        rps.add(250.0)
    for tc in req.tvar_caps:
        if scope_is_whole_book(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key) and tc.basis != "OEP":
            rps.add(float(tc.return_period))
    for rc in req.roc_constraints:
        if rc.metric in ("VAR", "TVAR") and rc.return_period is not None:
            rps.add(float(rc.return_period))
    vt = _eval_var_tvar_at_rps(port_loss, sorted(rps)) if rps else {}

    if cap_100 is not None and float(vt[100.0][1]) > cap_100 + _TVAR_ABS_EPS:
        breaches.append("max_tvar_100")
    if cap_250 is not None and float(vt[250.0][1]) > cap_250 + _TVAR_ABS_EPS:
        breaches.append("max_tvar_250")
    for tc in req.tvar_caps:
        rp = float(tc.return_period)
        whole_aep = scope_is_whole_book(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key) and tc.basis != "OEP"
        if whole_aep:
            pair = vt[rp]
        else:
            loss_mat = _loss_matrix_for(tc.basis, mat, occ_mat)
            sub_idxs = _scope_idxs(items, peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
            if sub_idxs and loss_mat.shape[1] > 0:
                pair = _eval_var_tvar_at_rps(_scoped_port_loss(loss_mat, w, sub_idxs), [rp])[rp]
            else:
                pair = (0.0, 0.0)
        tv = tail_statistic(pair[0], pair[1], tc.measure)
        if float(tv) > float(tc.max_tvar_m) + _TVAR_ABS_EPS:
            scope = _scope_label(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
            breaches.append(f"tvar:{int(round(rp))}:{scope}")

    deployed = _deployed_collateral(items, w, _retro_credit_fraction(req))
    if deployed > req.effective_max_deployed_capital() + _TVAR_ABS_EPS:
        breaches.append("fund_capital")
    if deployed + 1e-3 < float(req.min_deployed_collateral):
        breaches.append("min_deployed")

    total_cap = float(req.total_capital)
    if req.max_el_capital_ratio is not None and total_cap > 1e-9:
        expected_loss = float(np.mean(port_loss)) if n_trials > 0 else 0.0
        if max(0.0, expected_loss) / total_cap > float(req.max_el_capital_ratio) + 1e-4:
            breaches.append("el_cap")

    limit_by_rp: dict[str, float] = {}
    cedent_limits: dict[str, float] = {}
    total_assumed_limit = 0.0
    agg_limit = 0.0
    occ_limit = 0.0
    max_layer_lim = 0.0
    max_layer_cap = 0.0
    for i, it in enumerate(items):
        if is_hedge_direction(it["direction"]):
            continue
        held_lim = float(w[i]) * float(it["limit_1x"])
        held_cap = float(w[i]) * _item_capital_1x(it)
        total_assumed_limit += held_lim
        struct = str(it.get("layer_structure") or "OCCURRENCE")
        if struct == "AGGREGATE":
            agg_limit += held_lim
        elif struct == "OCCURRENCE":
            occ_limit += held_lim
        for rpk in it["region_perils"]:
            limit_by_rp[rpk] = limit_by_rp.get(rpk, 0.0) + held_lim
        ced = str(it["cedent_name"])
        cedent_limits[ced] = cedent_limits.get(ced, 0.0) + held_lim
        if held_lim > max_layer_lim:
            max_layer_lim = held_lim
        if held_cap > max_layer_cap:
            max_layer_cap = held_cap
        if float(w[i]) > 1e-6:
            reason = _item_filter_reason(req, it)
            if reason is not None:
                breaches.append(f"filter:{it['layer_key']}")

    for cap in req.region_peril_caps:
        if cap.peril or cap.region:
            held = 0.0
            for i, it in enumerate(items):
                if is_hedge_direction(it["direction"]):
                    continue
                if layer_in_scope(
                    list(it["region_perils"]),
                    peril=cap.peril,
                    region=cap.region,
                    region_peril_key=cap.region_peril_key,
                ):
                    held += float(w[i]) * float(it["limit_1x"])
        else:
            held = limit_by_rp.get(cap.region_peril_key or "", 0.0)
        if held > float(cap.max_limit_m) + _TVAR_ABS_EPS:
            breaches.append(f"rp_cap:{cap.region_peril_key or _scope_label(peril=cap.peril, region=cap.region, region_peril_key=cap.region_peril_key)}")
    if req.max_single_cedent_limit_m is not None and cedent_limits:
        if max(cedent_limits.values()) > float(req.max_single_cedent_limit_m) + _TVAR_ABS_EPS:
            breaches.append("single_cedent")
    if req.max_single_layer_limit_m is not None and max_layer_lim > float(req.max_single_layer_limit_m) + _TVAR_ABS_EPS:
        breaches.append("single_layer_limit")
    if req.max_single_layer_capital_pct is not None and total_cap > 1e-9:
        if (max_layer_cap / total_cap) * 100.0 > float(req.max_single_layer_capital_pct) + 0.05:
            breaches.append("single_layer_capital_pct")
    if req.max_aggregate_share_pct is not None and total_assumed_limit > 1e-9:
        if (agg_limit / total_assumed_limit) * 100.0 > float(req.max_aggregate_share_pct) + 0.05:
            breaches.append("max_agg_share")
    if req.max_occurrence_share_pct is not None and total_assumed_limit > 1e-9:
        if (occ_limit / total_assumed_limit) * 100.0 > float(req.max_occurrence_share_pct) + 0.05:
            breaches.append("max_occ_share")

    yield_m = total_cap * ((float(req.collateral_yield_pct) - float(req.management_fee_pct)) / 100.0)
    net_income = float(sum(float(w[i]) * _item_net_income_1x(items[i]) for i in range(m)))
    expected_profit = float(sum(float(w[i]) * float(items[i]["profit_1x"]) for i in range(m)))
    for rc in req.roc_constraints:
        if rc.metric == "EXPECTED":
            mean_roc = ((expected_profit + yield_m) / total_cap) * 100.0 if total_cap > 1e-9 else 0.0
            if mean_roc + 0.05 < float(rc.min_roc_pct):
                breaches.append("roc:EXPECTED")
        else:
            rp = float(rc.return_period or 10.0)
            if rc.basis == "OEP":
                roc_loss = _portfolio_loss_vec(_loss_matrix_for("OEP", mat, occ_mat), w)
                pair = _eval_var_tvar_at_rps(roc_loss, [rp])[rp]
            else:
                roc_loss = port_loss
                pair = vt[rp]
            loss_rp = tail_statistic(pair[0], pair[1], rc.metric)
            act_roc = _return_period_roc_pct(
                net_income=net_income,
                yield_m=yield_m,
                loss_rp=loss_rp,
                total_capital=total_cap,
                items=items,
                weights=w,
                port_loss=roc_loss,
                return_period=rp,
                metric=rc.metric,
            )
            if act_roc + 0.05 < float(rc.min_roc_pct):
                breaches.append(f"roc:{rc.metric}:{int(round(rp))}")
    if req.retro_stack_layers and retro_tower_violations(items, w):
        breaches.append("retro_tower")
    return breaches


def _tail_caps_exceeded(
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    weights: np.ndarray,
    *,
    tvar_100_limit: float | None = None,
    tvar_250_limit: float | None = None,
    occ_mat: np.ndarray | None = None,
) -> bool:
    return any(
        name == "max_tvar_100" or name == "max_tvar_250" or name.startswith("tvar:")
        for name in _portfolio_constraint_breaches(
            req,
            items,
            mat,
            weights,
            tvar_100_limit=tvar_100_limit,
            tvar_250_limit=tvar_250_limit,
            occ_mat=occ_mat,
        )
    )


def _demote_if_illegal(status: str, breaches: list[str]) -> str:
    if breaches and status in ("Optimal", "Feasible"):
        return "Infeasible"
    return status


_SNAPSHOT_TVAR_FIELDS: dict[float, str] = {
    50.0: "tvar_50_m",
    100.0: "tvar_100_m",
    250.0: "tvar_250_m",
    500.0: "tvar_500_m",
    1000.0: "tvar_1000_m",
}


def _published_tail_over_cap(req: OptimizerRequest, tvar_100: float | None, tvar_250: float | None) -> bool:
    """True when a number the client will display already sits above a set tail row."""
    cap_100 = _active_tvar_cap(req.max_tvar_100_m)
    cap_250 = _active_tvar_cap(req.max_tvar_250_m)
    if cap_100 is not None and tvar_100 is not None and float(tvar_100) > cap_100 + _TVAR_ABS_EPS:
        return True
    if cap_250 is not None and tvar_250 is not None and float(tvar_250) > cap_250 + _TVAR_ABS_EPS:
        return True
    return False


def _published_snapshot_over_set_rows(req: OptimizerRequest, metrics: Any) -> bool:
    """Tail, portfolio-wide TVaR, EL/capital, and collateral rows that the snapshot already carries."""
    if metrics is None:
        return False
    tvar_100 = getattr(metrics, "tvar_100_m", None)
    tvar_250 = getattr(metrics, "tvar_250_m", None)
    if _published_tail_over_cap(
        req,
        None if tvar_100 is None else float(tvar_100),
        None if tvar_250 is None else float(tvar_250),
    ):
        return True
    for tc in req.tvar_caps:
        if (
            not scope_is_whole_book(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
            or tc.measure == "VAR"
            or tc.basis == "OEP"
            or _active_tvar_cap(tc.max_tvar_m) is None
        ):
            continue
        field = _SNAPSHOT_TVAR_FIELDS.get(float(tc.return_period))
        if field is None or not hasattr(metrics, field):
            continue
        if float(getattr(metrics, field)) > float(tc.max_tvar_m) + _TVAR_ABS_EPS:
            return True
    if req.max_el_capital_ratio is not None and hasattr(metrics, "el_capital_ratio"):
        if float(metrics.el_capital_ratio) > float(req.max_el_capital_ratio) + 1e-4:
            return True
    if hasattr(metrics, "deployed_collateral_m"):
        # Already net of retro_collateral_credit_pct. The capital row, the breach
        # check, and this guard all use that same figure.
        deployed = float(metrics.deployed_collateral_m)
        if deployed > req.effective_max_deployed_capital() + _TVAR_ABS_EPS:
            return True
        if deployed + 1e-3 < float(req.min_deployed_collateral):
            return True
    return False


def _with_result_status(obj: Any, status: str) -> Any:
    if hasattr(obj, "model_copy"):
        return obj.model_copy(update={"status": status})
    obj.status = status
    return obj


def _fallback_recommended_index(req: OptimizerRequest, points: list[Any]) -> int:
    legal = [p for p in points if getattr(p, "status", "") in ("Optimal", "Feasible")]
    if not legal:
        return 0
    objective = req.objective
    if objective == "MAX_RETURN_ON_COLLATERAL":
        return _pick_peak_index(points, "return_on_collateral_pct")
    if objective == "MAX_RETURN_ON_TVAR_250":
        return _pick_peak_index(points, "return_to_tvar_250")
    if objective == "MAX_RETURN_ON_TVAR_100":
        return _pick_peak_index(points, "return_to_tvar_100")
    if objective == "MAX_RETURN_ON_TVAR_1000":
        return _pick_peak_index(points, "return_to_tvar_1000")
    if objective == "MIN_TVAR_250":
        return min(legal, key=lambda p: p.metrics.tvar_250_m).point_index
    if objective == "MAX_RISK_ADJUSTED_RETURN":
        return max(
            legal,
            key=lambda p: p.metrics.expected_profit_m - req.risk_aversion_lambda * p.metrics.tvar_250_m,
        ).point_index
    if objective == "MAX_RETURN_ON_STD_DEV":
        return _pick_peak_index(points, "return_to_std_dev")
    return max(legal, key=lambda p: p.metrics.expected_profit_m).point_index


def _published_retro_stack_violates_tower(req: OptimizerRequest, retro_stack: Any) -> bool:
    """True when tower stacking is on and a published retro stack has overlapping or gapped layers."""
    if not req.retro_stack_layers or retro_stack is None:
        return False
    layers = getattr(retro_stack, "layers", None) or []
    by_struct: dict[str, list[tuple[float, float]]] = {}
    for lyr in layers:
        struct = str(getattr(lyr, "structure", "") or "")
        if struct in ("ILW", "PROPORTIONAL"):
            continue
        att = getattr(lyr, "attachment_m", None)
        exh = getattr(lyr, "exhaust_m", None)
        if att is None or exh is None:
            continue
        by_struct.setdefault(struct, []).append((float(att), float(exh)))
    for bands in by_struct.values():
        bands.sort(key=lambda b: (b[0], b[1]))
        for (_a0, e0), (a1, _e1) in zip(bands, bands[1:]):
            if a1 < e0 - 1e-3 or a1 > e0 + 0.05:
                return True
    return False


def guard_returned_optimizer_result(
    operation: str,
    result: Any,
    *,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal] | None = None,
    yelt: YeltTable | None = None,
    ind_yelt: YeltTable | None = None,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
) -> Any:
    """A point over a set row is not Optimal, including a book a stale worker returned.

    The check uses the figures already on the response, which are the ones the screen shows.
    It does not invent a cap for an empty row. Shares are not re-priced here: a second build
    would judge a retro point on the menu's opening rates rather than the book that was solved.
    """
    del programmes, yelt, ind_yelt, all_programmes, portfolio_unl_resolver

    if operation == "solve":
        if getattr(result, "status", "") not in ("Optimal", "Feasible"):
            return result
        if _published_tail_over_cap(
            req,
            getattr(result, "after_tvar_100_m", None),
            getattr(result, "after_tvar_250_m", None),
        ):
            _log.warning("Returned solve breaks a set tail row. Status is Infeasible.")
            return _with_result_status(result, "Infeasible")
        return result

    if operation == "frontier":
        guarded: list[Any] = []
        for pt in result:
            over = False
            if getattr(pt, "status", "") in ("Optimal", "Feasible"):
                actual = getattr(pt, "actual_tvar_250_m", None)
                budget = getattr(pt, "max_tvar_250_m", None)
                over = actual is not None and budget is not None and float(actual) > float(budget) + _TVAR_ABS_EPS
                over = over or _published_tail_over_cap(req, None, None if actual is None else float(actual))
            guarded.append(_with_result_status(pt, "Infeasible") if over else pt)
        return guarded

    if operation != "explore" or not hasattr(result, "frontier"):
        return result

    points: list[Any] = []
    changed = False
    for pt in result.frontier:
        over = False
        if getattr(pt, "status", "") in ("Optimal", "Feasible"):
            over = _published_snapshot_over_set_rows(req, getattr(pt, "metrics", None))
            over = over or _published_retro_stack_violates_tower(req, getattr(pt, "retro_stack", None))
        if over:
            changed = True
            points.append(_with_result_status(pt, "Infeasible"))
        else:
            points.append(pt)
    if not changed:
        return result
    _log.warning("A returned frontier point breaks a set portfolio row. It is not Optimal.")
    rec = int(getattr(result, "recommended_index", 0) or 0)
    if rec >= len(points) or getattr(points[rec], "status", "") not in ("Optimal", "Feasible"):
        rec = _fallback_recommended_index(req, points)
    updates: dict[str, Any] = {
        "frontier": points,
        "recommended_index": rec,
        "peak_return_to_tvar_100_index": _pick_peak_index(points, "return_to_tvar_100"),
        "peak_return_to_tvar_250_index": _pick_peak_index(points, "return_to_tvar_250"),
        "peak_return_to_tvar_1000_index": _pick_peak_index(points, "return_to_tvar_1000"),
        "peak_return_to_std_dev_index": _pick_peak_index(points, "return_to_std_dev"),
    }
    # Stability was counted while the demoted books were still Optimal. Rebuild it from the
    # legal points and the new recommendation, using the bounds already on that summary.
    stability = getattr(result, "deal_stability", None)
    if stability is not None:
        bounds = {
            row.layer_key: (float(row.bound_min_share), float(row.bound_max_share), bool(row.locked))
            for row in getattr(stability, "deals", []) or []
        }
        updates["deal_stability"] = compute_deal_stability(
            initial_layers=list(getattr(result, "initial_layers", []) or []),
            frontier_pts=points,
            resolved_bounds_by_key=bounds,
            recommended_index=rec,
            thresholds=getattr(stability, "thresholds", None),
        )
    if hasattr(result, "model_copy"):
        return result.model_copy(update=updates)
    result.frontier = points
    for key, value in updates.items():
        if key != "frontier":
            setattr(result, key, value)
    return result


def _solve_max_return_on_collateral_enriched(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_idx: np.ndarray,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic], np.ndarray]:
    """Collateral-return solve, re-cutting the tail if the reduced scenarios understate TVaR caps."""
    cur_idx = tail_idx
    solver_name, status_str, opt_w, diags = _solve_max_return_on_collateral(
        req=req,
        items=items,
        mat=mat,
        tail_mat=mat[:, cur_idx],
        w_mat_buf=w_mat_buf,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None else occ_mat[:, cur_idx],
    )
    if status_str in ("Optimal", "Feasible"):
        for _ in range(2):
            if not _tail_caps_exceeded(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            ):
                break
            missing = _missing_for_basis(mat, occ_mat, cur_idx, opt_w, top_k=1200)
            if len(missing) == 0:
                break
            cur_idx = np.unique(np.concatenate([cur_idx, missing]))
            solver_name, status_str, opt_w, diags = _solve_max_return_on_collateral(
                req=req,
                items=items,
                mat=mat,
                tail_mat=mat[:, cur_idx],
                w_mat_buf=w_mat_buf,
                occ_mat=occ_mat,
                occ_tail=None if occ_mat is None else occ_mat[:, cur_idx],
            )
            if status_str not in ("Optimal", "Feasible"):
                break
    if status_str in ("Optimal", "Feasible"):
        status_str = _demote_if_illegal(
            status_str,
            _portfolio_constraint_breaches(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            ),
        )
    return solver_name, status_str, opt_w, diags, cur_idx


def _solve_max_return_on_tvar(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_mat: np.ndarray,
    horizon_rp: float = 250.0,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
    occ_tail: np.ndarray | None = None,
    seed_w0: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic], np.ndarray | None]:
    """Maximize Expected Return / TVaR(horizon_rp) subject to all LP/MILP constraints via Dinkelbach's method.

    Solves the fractional program max (c^T w) / TVaR_rp(w) by iteratively solving the linear
    subproblem max (c^T w - lambda_k * TVaR_rp(w)), then polishes to the maximum-return knee
    achieving the optimal ratio so scale-invariant cones don't collapse to a tiny portfolio.
    Returns a 5th element `probe_w` if an iterate's LP CVaR materially underestimated true 100k TVaR,
    so the caller can enrich the scenario subset with its missing tail trials and re-solve.
    """
    base_req = req.model_copy(update={"objective": "MAX_EXPECTED_PROFIT"})
    pre_reprice_tv = bool(getattr(req, "suggest_retro_from_market", False))
    handle = _build_highs_model(
        req=base_req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        include_tvar_100=(horizon_rp <= 101.0),
        include_tvar_1000=(horizon_rp >= 999.0),
        occ_mat=occ_mat,
        occ_tail=occ_tail,
        mip_rel_gap=0.012 if pre_reprice_tv else 0.005,
        mip_time_limit=12.0 if pre_reprice_tv else 25.0,
        warm_w=seed_w0,
    )
    h = handle.highs
    m = handle.m
    s_count = handle.s_count
    solver_name = "HiGHS MILP (Fractional)" if handle.use_milp else "HiGHS LP (Fractional)"

    if horizon_rp <= 101.0 and handle.alpha100_idx is not None and handle.z100_start is not None:
        a_idx, z_start, inv_rp = handle.alpha100_idx, handle.z100_start, handle.inv_100
    elif horizon_rp >= 999.0 and handle.alpha1000_idx is not None and handle.z1000_start is not None and handle.inv_1000 is not None:
        a_idx, z_start, inv_rp = handle.alpha1000_idx, handle.z1000_start, handle.inv_1000
    else:
        a_idx, z_start, inv_rp = handle.alpha250_idx, handle.z250_start, handle.inv_250

    def _eval_lp_tvar(sol_cols: list[float]) -> float:
        alpha_v = float(sol_cols[a_idx])
        z_sum = float(np.sum(sol_cols[z_start : z_start + s_count]))
        return alpha_v + inv_rp * z_sum

    def _eval_true_tvar(w_vec: np.ndarray) -> float:
        return float(_fast_var_tvar_multi(mat, w_vec, [horizon_rp])[0][1])

    # Iteration 0: reuse caller's max-profit anchor when valid, else solve max expected profit
    if (
        handle.use_milp
        and seed_w0 is not None
        and len(seed_w0) == m
        and np.all(np.isfinite(seed_w0))
        and not any(rc.metric in ("VAR", "TVAR") for rc in (handle.roc_constraints or []))
        and float(np.dot(seed_w0, handle.profit_1x)) > 1e-6
    ):
        w0 = np.asarray(seed_w0, dtype=np.float64).copy()
        status_str = "Optimal"
        sol = h.getSolution()
    else:
        h.run()
        status_str = h.modelStatusToString(h.getModelStatus())
        sol = h.getSolution()
        if status_str not in ("Optimal", "Feasible") or len(sol.col_value) < m:
            diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
            return solver_name, status_str, handle.cur_w, diags, None

        w0 = np.array(sol.col_value[:m], dtype=np.float64)
        if not np.all(np.isfinite(w0)):
            diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
            return solver_name, status_str, handle.cur_w, diags, None

    if any(rc.metric in ("VAR", "TVAR") for rc in (handle.roc_constraints or [])):
        status_str, sol, w0, _ = _enforce_roc_cutting_planes(
            handle, mat=mat, status_str=status_str, sol=sol, opt_w=w0, max_iters=12
        )
        if status_str not in ("Optimal", "Feasible"):
            diags = _extract_diagnostics(handle, mat=mat, opt_w=handle.cur_w, sol=sol, w_mat_buf=w_mat_buf)
            return solver_name, status_str, handle.cur_w, diags, None

    best_w = w0.copy()
    best_sol = sol
    best_status = status_str
    profit0 = float(np.dot(best_w, handle.profit_1x))
    true_tvar0 = _eval_true_tvar(best_w)
    if profit0 <= 1e-6 or true_tvar0 <= 1e-6:
        diags = _extract_diagnostics(handle, mat=mat, opt_w=best_w, sol=best_sol, w_mat_buf=w_mat_buf)
        return solver_name, best_status, best_w, diags, None

    lam = profit0 / true_tvar0
    best_true_ratio = lam
    best_profit = profit0
    underestimated_w: np.ndarray | None = None

    # Dinkelbach iterations (converges superlinearly, typically 3-5 warm-started solves)
    z_col_idxs = np.arange(z_start, z_start + s_count, dtype=np.int32)
    for _ in range(8):
        h.changeColCost(a_idx, lam)
        h.changeColsCost(s_count, z_col_idxs, np.full(s_count, lam * inv_rp, dtype=np.float64))
        if handle.use_milp:
            _set_mip_warm_start(handle, best_w)
        h.run()
        st = h.modelStatusToString(h.getModelStatus())
        if st not in ("Optimal", "Feasible"):
            break
        cur_sol = h.getSolution()
        if len(cur_sol.col_value) < m:
            break
        w_k = np.array(cur_sol.col_value[:m], dtype=np.float64)
        if not np.all(np.isfinite(w_k)):
            break
        prof_k = float(np.dot(w_k, handle.profit_1x))
        lp_tvar_k = _eval_lp_tvar(cur_sol.col_value)
        if prof_k <= 1e-6:
            break
        if lp_tvar_k <= 1e-6:
            # Heavily hedged solution with zero LP tail loss on the reduced scenario set: check full 100k TVaR.
            true_tv_k = _eval_true_tvar(w_k)
            if true_tv_k > 1e-6:
                true_ratio_k = prof_k / true_tv_k
                if true_ratio_k > best_true_ratio + 1e-6 or (
                    abs(true_ratio_k - best_true_ratio) <= 1e-6 and prof_k > best_profit
                ):
                    best_w = w_k.copy()
                    best_sol = cur_sol
                    best_status = st
                    best_true_ratio = true_ratio_k
                    best_profit = prof_k
                underestimated_w = w_k.copy()
            break
        val_k = prof_k - lam * lp_tvar_k
        if val_k > 1e-5:
            next_lam = prof_k / lp_tvar_k
            true_tv_k = _eval_true_tvar(w_k)
            true_ratio_k = (prof_k / true_tv_k) if true_tv_k > 1e-6 else 0.0
            improved_true = true_ratio_k > best_true_ratio + 1e-6 or (
                abs(true_ratio_k - best_true_ratio) <= 1e-6 and prof_k > best_profit
            )
            if improved_true:
                best_w = w_k.copy()
                best_sol = cur_sol
                best_status = st
                best_true_ratio = true_ratio_k
                best_profit = prof_k
            # If the scenario subset materially underestimated CVaR on w_k, signal enrichment on w_k
            if true_tv_k > lp_tvar_k * 1.015 + 0.15:
                underestimated_w = w_k.copy()
            if true_ratio_k < lam - 1e-3:
                underestimated_w = w_k.copy()
                break
            if next_lam <= lam + 1e-6:
                break
            lam = next_lam
        else:
            break

    # Polish step: maximize expected return while keeping LP Return/TVaR >= ratio_lb
    # so scale-invariant regions land on the largest-return knee rather than a shrunken portfolio.
    h.changeColCost(a_idx, 0.0)
    h.changeColsCost(s_count, z_col_idxs, np.zeros(s_count, dtype=np.float64))
    ratio_lb = max(0.0, min(lam, best_true_ratio) - 1e-5)
    idxs = list(range(m)) + [a_idx] + list(range(z_start, z_start + s_count))
    vals = [float(handle.profit_1x[i]) for i in range(m)] + [-ratio_lb] + [-ratio_lb * inv_rp] * s_count
    h.addRow(0.0, highspy.kHighsInf, len(idxs), idxs, vals)
    if handle.use_milp:
        _set_mip_warm_start(handle, best_w)
    h.run()
    pol_status = h.modelStatusToString(h.getModelStatus())
    if pol_status in ("Optimal", "Feasible"):
        pol_sol = h.getSolution()
        if len(pol_sol.col_value) >= m:
            w_pol = np.array(pol_sol.col_value[:m], dtype=np.float64)
            if np.all(np.isfinite(w_pol)):
                pol_prof = float(np.dot(w_pol, handle.profit_1x))
                pol_tv = _eval_true_tvar(w_pol)
                pol_ratio = (pol_prof / pol_tv) if pol_tv > 1e-6 else 0.0
                if pol_prof > 1e-6 and pol_ratio >= best_true_ratio - 2e-5 and pol_prof >= best_profit - 1e-4:
                    best_w = w_pol
                    best_sol = pol_sol
                    best_status = pol_status

    if any(rc.metric in ("VAR", "TVAR") for rc in (handle.roc_constraints or [])):
        best_status, best_sol, best_w, _ = _enforce_roc_cutting_planes(
            handle, mat=mat, status_str=best_status, sol=best_sol, opt_w=best_w, max_iters=12
        )
    if handle.var_caps:
        best_status, best_sol, best_w, _ = _enforce_var_cap_cuts(
            handle,
            items=items,
            mat=mat,
            occ_mat=occ_mat,
            status_str=best_status,
            sol=best_sol,
            opt_w=best_w,
        )

    diags = _extract_diagnostics(handle, mat=mat, opt_w=best_w, sol=best_sol, w_mat_buf=w_mat_buf)
    del handle, h
    return solver_name, best_status, best_w, diags, underestimated_w


def _solve_max_return_on_tvar_enriched(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_idx: np.ndarray,
    horizon_rp: float = 250.0,
    max_rounds: int = 2,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
    seed_w0: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic], np.ndarray]:
    """Run fractional Return/TVaR solve with cutting-plane tail enrichment so true 100k TVaR caps hold."""
    cur_idx = tail_idx
    solver_name, status_str, opt_w, diags, probe_w = _solve_max_return_on_tvar(
        req=req,
        items=items,
        mat=mat,
        tail_mat=mat[:, cur_idx],
        horizon_rp=horizon_rp,
        w_mat_buf=w_mat_buf,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None else occ_mat[:, cur_idx],
        seed_w0=seed_w0,
    )
    for _ in range(max_rounds):
        if status_str not in ("Optimal", "Feasible"):
            break
        violated = _tail_caps_exceeded(
            req,
            items,
            mat,
            opt_w,
            tvar_100_limit=req.max_tvar_100_m,
            tvar_250_limit=req.max_tvar_250_m,
            occ_mat=occ_mat,
        )
        missing_parts: list[np.ndarray] = []
        if probe_w is not None:
            m_probe = _missing_for_basis(mat, occ_mat, cur_idx, probe_w, top_k=1200)
            if len(m_probe) > 0:
                missing_parts.append(m_probe)
        if violated:
            m_opt = _missing_for_basis(mat, occ_mat, cur_idx, opt_w, top_k=1200)
            if len(m_opt) > 0:
                missing_parts.append(m_opt)
        else:
            horizon_k = max(250, int(round(mat.shape[1] / horizon_rp)))
            horizon_missing = _missing_for_basis(mat, occ_mat, cur_idx, opt_w, top_k=horizon_k)
            if len(horizon_missing) > max(10, int(0.03 * horizon_k)):
                missing_parts.append(_missing_for_basis(mat, occ_mat, cur_idx, opt_w, top_k=1200))
        if not missing_parts:
            break
        extra = np.unique(np.concatenate(missing_parts))
        if len(extra) == 0:
            break
        cur_idx = np.unique(np.concatenate([cur_idx, extra]))
        solver_name, status_str, opt_w, diags, probe_w = _solve_max_return_on_tvar(
            req=req,
            items=items,
            mat=mat,
            tail_mat=mat[:, cur_idx],
            horizon_rp=horizon_rp,
            w_mat_buf=w_mat_buf,
            occ_mat=occ_mat,
            occ_tail=None if occ_mat is None else occ_mat[:, cur_idx],
        )
    if status_str in ("Optimal", "Feasible"):
        status_str = _demote_if_illegal(
            status_str,
            _portfolio_constraint_breaches(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            ),
        )
    return solver_name, status_str, opt_w, diags, cur_idx


def _loss_covariance(mat: np.ndarray) -> np.ndarray:
    """Compute exact (M, M) sample covariance matrix of layer annual losses across all trials."""
    m, n = mat.shape
    if m == 0 or n == 0:
        return np.zeros((m, m), dtype=np.float64)
    if rle is not None and hasattr(rle, "loss_covariance_f32"):
        mat_c = np.ascontiguousarray(mat, dtype=np.float32)
        flat = np.asarray(rle.loss_covariance_f32(mat_c), dtype=np.float64)
        return flat.reshape((m, m))
    # NumPy BLAS fallback without allocating full (M, N) float64 if possible: compute in float64 chunks
    means = np.mean(mat, axis=1, dtype=np.float64)
    cov = np.zeros((m, m), dtype=np.float64)
    chunk = 20_000
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        blk = np.asarray(mat[:, start:end], dtype=np.float64) - means[:, None]
        cov += blk @ blk.T
    cov /= float(n)
    return cov


def _loss_net_of_rip(mat: np.ndarray, items: list[dict[str, Any]] | None) -> np.ndarray:
    """Annual loss minus per-trial RIP, so covariance is of underwriting P&L."""
    if not items or mat.size == 0 or mat.ndim != 2:
        return mat
    n = mat.shape[1]
    if not any(it.get("rip_profit_1x") is not None and len(it["rip_profit_1x"]) == n for it in items):
        return mat
    net = np.array(mat, dtype=np.float32, copy=True)
    for i, it in enumerate(items):
        row = it.get("rip_profit_1x")
        if row is None or len(row) != n:
            continue
        net[i] = net[i] - np.asarray(row, dtype=np.float32)
    return net


def _pnl_covariance(mat: np.ndarray, items: list[dict[str, Any]] | None = None) -> np.ndarray:
    return _loss_covariance(_loss_net_of_rip(mat, items))


def _solve_max_sharpe_qp(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_mat: np.ndarray,
    tail_idx: np.ndarray | None = None,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic]]:
    """Exact Charnes-Cooper convex QP solver for Maximum Sharpe Ratio (Expected Profit / Std Dev).

    Transforms max (mu^T w) / sqrt(w^T Sigma w) via y = kappa * w, kappa > 0, mu^T y = 1
    into minimizing 0.5 * y^T Sigma y over the homogenized linear feasible polytope.
    Convex TVaR and RoC constraints are enforced directly on the full trial catalogue via
    exact Euler Co-TVaR Kelley cutting planes g^T y - C * kappa <= 0, keeping the QP
    strictly positive definite in m + 1 variables with zero degenerate epigraph columns.
    """
    del tail_mat, tail_idx, w_mat_buf
    m = len(items)
    cur_w = np.array([float(it["current_share"]) for it in items], dtype=np.float64)
    if m == 0:
        return "HiGHS QP", "Infeasible", cur_w, []

    profit_1x = np.array([float(it["profit_1x"]) for it in items], dtype=np.float64)
    if float(np.max(profit_1x)) <= 1e-9:
        return "HiGHS QP", "Infeasible", cur_w, []

    var_bounds = _resolve_item_bounds(req, items)
    cov = _pnl_covariance(mat, items)
    # Symmetrize & add tiny ridge so HiGHS QP Hessian is strictly PD on y_0..y_{m-1}
    cov = 0.5 * (cov + cov.T)
    diag_scale = max(1.0, float(np.max(np.diag(cov))) if m > 0 else 1.0)
    cov[np.diag_indices(m)] += 1e-9 * diag_scale

    kappa_col = m
    total_cols = m + 1

    h = highspy.Highs()
    qp_threads = optimizer_thread_count()
    _ensure_highs_scheduler_threads(h, -1)
    _ensure_highs_scheduler_threads(h, qp_threads)
    h.setOptionValue("output_flag", False)
    h.setOptionValue("threads", qp_threads)
    h.changeObjectiveSense(highspy.ObjSense.kMinimize)

    col_lb = np.zeros(total_cols, dtype=np.float64)
    col_ub = np.full(total_cols, highspy.kHighsInf, dtype=np.float64)
    col_lb[kappa_col] = 1e-9
    h.addVars(total_cols, col_lb, col_ub)

    # Pass lower-triangular CSC Hessian for y_0..y_{m-1} (zero on kappa)
    q_start = np.zeros(total_cols + 1, dtype=np.int32)
    q_index_list: list[int] = []
    q_value_list: list[float] = []
    nnz = 0
    for j in range(m):
        q_start[j] = nnz
        for i in range(j, m):
            v = float(cov[i, j])
            if abs(v) > 1e-14 or i == j:
                q_index_list.append(i)
                q_value_list.append(v)
                nnz += 1
    for j in range(m, total_cols + 1):
        q_start[j] = nnz
    hess_status = h.passHessian(
        total_cols,
        nnz,
        highspy.HessianFormat.kTriangular,
        q_start,
        np.asarray(q_index_list, dtype=np.int32),
        np.asarray(q_value_list, dtype=np.float64),
    )
    if int(hess_status) != int(highspy.HighsStatus.kOk):
        return "HiGHS QP", "Infeasible", cur_w, []

    row_lbs: list[float] = []
    row_ubs: list[float] = []
    row_starts: list[int] = [0]
    row_idxs: list[int] = []
    row_vals: list[float] = []

    def _add_row(lb: float, ub: float, idxs: list[int], vals: list[float]) -> None:
        row_lbs.append(lb)
        row_ubs.append(ub)
        row_idxs.extend(idxs)
        row_vals.extend(vals)
        row_starts.append(len(row_idxs))

    assumed_idxs = [i for i, it in enumerate(items) if not is_hedge_direction(it["direction"])]
    net_income_1x = np.array([_item_net_income_1x(it) for it in items], dtype=np.float64)

    # 1. Normalization: profit_1x^T y = 1.0
    _add_row(1.0, 1.0, list(range(m)), [float(p) for p in profit_1x])

    # 2. Scaled variable bounds: lb_i * kappa <= y_i <= ub_i * kappa
    for i, (lb_i, ub_i, _) in enumerate(var_bounds):
        _add_row(-highspy.kHighsInf, 0.0, [i, kappa_col], [1.0, -float(ub_i)])
        if lb_i > 1e-12:
            _add_row(0.0, highspy.kHighsInf, [i, kappa_col], [1.0, -float(lb_i)])

    # 3. Fund Capital constraint: min_deployed * kappa <= sum(cap_eff_i * y_i) <= eff_cap * kappa
    retro_credit = _retro_credit_fraction(req)
    cap_eff = [_item_capital_after_retro_credit(it, retro_credit) for it in items]
    eff_cap = req.effective_max_deployed_capital()
    _add_row(-highspy.kHighsInf, 0.0, list(range(m)) + [kappa_col], cap_eff + [-float(eff_cap)])
    min_dep = float(req.min_deployed_collateral)
    if min_dep > 1e-9:
        _add_row(0.0, highspy.kHighsInf, list(range(m)) + [kappa_col], cap_eff + [-min_dep])

    # 4. EL / Capital Ratio Cap
    if req.max_el_capital_ratio is not None:
        el_coeffs = [
            -float(items[i]["el_1x"]) if is_hedge_direction(items[i]["direction"]) else float(items[i]["el_1x"])
            for i in range(m)
        ]
        _add_row(
            -highspy.kHighsInf,
            0.0,
            list(range(m)) + [kappa_col],
            el_coeffs + [-float(req.max_el_capital_ratio * req.total_capital)],
        )

    # 5. Single Cedent Max
    if req.max_single_cedent_limit_m is not None:
        by_ced: dict[str, list[int]] = {}
        for i in assumed_idxs:
            by_ced.setdefault(items[i]["cedent_name"], []).append(i)
        ced_cap = float(req.max_single_cedent_limit_m)
        for idxs_c in by_ced.values():
            _add_row(
                -highspy.kHighsInf,
                0.0,
                idxs_c + [kappa_col],
                [float(items[i]["limit_1x"]) for i in idxs_c] + [-ced_cap],
            )

    # 6. Region-Peril Caps
    for cap in req.region_peril_caps:
        matching = [
            i
            for i in assumed_idxs
            if layer_in_scope(
                list(items[i]["region_perils"]),
                peril=cap.peril,
                region=cap.region,
                region_peril_key=cap.region_peril_key,
            )
        ]
        if matching:
            _add_row(
                -highspy.kHighsInf,
                0.0,
                matching + [kappa_col],
                [float(items[i]["limit_1x"]) for i in matching] + [-float(cap.max_limit_m)],
            )

    # 7. Max Retro Spend (% Gross Premium)
    spend_idxs = [
        i for i, it in enumerate(items) if is_hedge_direction(it["direction"]) and not var_bounds[i][2]
    ]
    if spend_idxs and assumed_idxs:
        _add_row(
            -highspy.kHighsInf,
            0.0,
            spend_idxs + assumed_idxs,
            [float(items[i]["prem_1x"]) for i in spend_idxs]
            + [-float(req.max_retro_spend_pct_gross_prem * items[i]["prem_1x"]) for i in assumed_idxs],
        )

    # 8. Aggregate / Occurrence mix caps (homogeneous in y)
    if req.max_aggregate_share_pct is not None and assumed_idxs:
        p_agg = float(req.max_aggregate_share_pct) / 100.0
        agg_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_agg) if items[i].get("layer_structure") == "AGGREGATE" else -p_agg)
            for i in assumed_idxs
        ]
        _add_row(-highspy.kHighsInf, 0.0, assumed_idxs, agg_coeffs)
    if req.max_occurrence_share_pct is not None and assumed_idxs:
        p_occ = float(req.max_occurrence_share_pct) / 100.0
        occ_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_occ) if items[i].get("layer_structure") == "OCCURRENCE" else -p_occ)
            for i in assumed_idxs
        ]
        _add_row(-highspy.kHighsInf, 0.0, assumed_idxs, occ_coeffs)

    # 9. Retro non-overlapping cliques & premium bounds
    retro_market_idxs = [
        i for i, it in enumerate(items)
        if it.get("retro_market") and not it.get("retro_ilw") and not it.get("retro_quota_share")
    ]
    if retro_market_idxs:
        for clique in non_overlapping_cliques(items, retro_market_idxs):
            _add_row(-highspy.kHighsInf, 0.0, clique + [kappa_col], [1.0] * len(clique) + [-1.0])
    all_retro_idxs = [i for i, it in enumerate(items) if it.get("retro_market")]
    if all_retro_idxs:
        prems_r = [float(items[i].get("prem_1x") or 0.0) for i in all_retro_idxs]
        if req.max_retro_premium_m is not None:
            _add_row(-highspy.kHighsInf, 0.0, all_retro_idxs + [kappa_col], prems_r + [-float(req.max_retro_premium_m)])
        if req.min_retro_premium_m is not None:
            _add_row(0.0, highspy.kHighsInf, all_retro_idxs + [kappa_col], prems_r + [-float(req.min_retro_premium_m)])

    # 10. Homogenized Expected RoC constraints: profit^T y - min_profit_m * kappa >= 0
    yield_rate = (
        float(getattr(req, "collateral_yield_pct", 0.0) or 0.0)
        - float(getattr(req, "management_fee_pct", 0.0) or 0.0)
    ) / 100.0
    yield_m = float(req.total_capital) * yield_rate
    for rc in req.roc_constraints:
        if rc.metric == "EXPECTED":
            min_profit_m = (float(rc.min_roc_pct) / 100.0) * float(req.total_capital) - yield_m
            _add_row(
                0.0,
                highspy.kHighsInf,
                list(range(m)) + [kappa_col],
                [float(p) for p in profit_1x] + [-min_profit_m],
            )

    h.addRows(
        len(row_lbs),
        np.asarray(row_lbs, dtype=np.float64),
        np.asarray(row_ubs, dtype=np.float64),
        len(row_idxs),
        np.asarray(row_starts[:-1], dtype=np.int32),
        np.asarray(row_idxs, dtype=np.int32),
        np.asarray(row_vals, dtype=np.float64),
    )
    h.setOptionValue("presolve", "on")
    h.setOptionValue("parallel", "off")
    h.setOptionValue("time_limit", 60.0)

    cap_100 = _active_tvar_cap(req.max_tvar_100_m)
    cap_250 = _active_tvar_cap(req.max_tvar_250_m)
    rp_rocs = [rc for rc in req.roc_constraints if rc.metric in ("TVAR", "VAR")]
    extra_caps = [
        (tc, _scope_idxs(items, peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key))
        for tc in req.tvar_caps
    ]
    extra_caps = [(tc, sub) for tc, sub in extra_caps if sub]

    # Exact Kelley cutting-plane loop on the full trial catalogue.
    # Every TVaR cut g^T y - cap * kappa <= 0 is globally valid by convexity & positive homogeneity.
    all_cols = list(range(m)) + [kappa_col]
    status_str = "Infeasible"
    opt_w = cur_w.copy()
    best_legal_w: np.ndarray | None = None
    best_legal_sr = -1.0
    best_legal_status = "Infeasible"
    max_cuts = 28

    for it_num in range(max_cuts):
        h.run()
        status_str = h.modelStatusToString(h.getModelStatus())
        if status_str not in ("Optimal", "Feasible"):
            break
        sol = h.getSolution()
        if len(sol.col_value) <= kappa_col:
            status_str = "Infeasible"
            break
        kappa = float(sol.col_value[kappa_col])
        if not np.isfinite(kappa) or kappa <= 1e-12:
            status_str = "Infeasible"
            break
        cand_w = np.array(sol.col_value[:m], dtype=np.float64) / kappa
        if not np.all(np.isfinite(cand_w)):
            status_str = "Infeasible"
            break
        for i, (lb_i, ub_i, _) in enumerate(var_bounds):
            cand_w[i] = float(min(ub_i, max(lb_i, cand_w[i])))
        opt_w = cand_w

        aep_loss = _portfolio_loss_vec(mat, opt_w)
        needed_aep_rps: set[float] = set()
        if cap_100 is not None:
            needed_aep_rps.add(100.0)
        if cap_250 is not None:
            needed_aep_rps.add(250.0)
        for tc, sub in extra_caps:
            if tc.basis != "OEP" and len(sub) == m:
                needed_aep_rps.add(float(tc.return_period))
        for rc in rp_rocs:
            if rc.basis != "OEP":
                needed_aep_rps.add(float(rc.return_period or 10.0))
        aep_vt = _eval_var_tvar_at_rps(aep_loss, sorted(needed_aep_rps)) if needed_aep_rps else {}

        cuts_added = 0
        if cap_100 is not None and float(aep_vt[100.0][1]) > cap_100 + 1e-3:
            g = _tvar_subgradient(mat, aep_loss, 100.0)
            h.addRow(-highspy.kHighsInf, 0.0, total_cols, all_cols, [float(v) for v in g] + [-float(cap_100)])
            cuts_added += 1
        if cap_250 is not None and float(aep_vt[250.0][1]) > cap_250 + 1e-3:
            g = _tvar_subgradient(mat, aep_loss, 250.0)
            h.addRow(-highspy.kHighsInf, 0.0, total_cols, all_cols, [float(v) for v in g] + [-float(cap_250)])
            cuts_added += 1
        for tc, sub in extra_caps:
            rp = float(tc.return_period)
            loss_mat = _loss_matrix_for(tc.basis, mat, occ_mat)
            if tc.basis != "OEP" and len(sub) == m:
                scoped_loss = aep_loss
                pair = aep_vt[rp]
            else:
                scoped_loss = _scoped_port_loss(loss_mat, opt_w, sub)
                pair = _eval_var_tvar_at_rps(scoped_loss, [rp])[rp]
            val = tail_statistic(pair[0], pair[1], tc.measure)
            # VaR is not convex. A local gradient cut is not a valid restriction of this QP.
            # The full-catalogue breach check rejects a book that misses the VaR cap.
            if tc.measure == "VAR":
                continue
            if float(val) > float(tc.max_tvar_m) + 1e-3:
                sub_mat = loss_mat[sub, :]
                g_sub = _tvar_subgradient(sub_mat, scoped_loss, rp)
                h.addRow(
                    -highspy.kHighsInf,
                    0.0,
                    len(sub) + 1,
                    sub + [kappa_col],
                    [float(v) for v in g_sub] + [-float(tc.max_tvar_m)],
                )
                cuts_added += 1
        if rp_rocs:
            net_inc = float(np.dot(opt_w, net_income_1x))
            for rc in rp_rocs:
                rp = float(rc.return_period or 10.0)
                loss_mat = _loss_matrix_for(rc.basis, mat, occ_mat)
                if rc.basis == "OEP":
                    port_loss_rc = _portfolio_loss_vec(loss_mat, opt_w)
                    pair = _eval_var_tvar_at_rps(port_loss_rc, [rp])[rp]
                else:
                    port_loss_rc = aep_loss
                    pair = aep_vt[rp]
                loss_rp = tail_statistic(pair[0], pair[1], rc.metric)
                act_roc = _return_period_roc_pct(
                    net_income=net_inc,
                    yield_m=yield_m,
                    loss_rp=loss_rp,
                    total_capital=float(req.total_capital),
                    items=items,
                    weights=opt_w,
                    port_loss=port_loss_rc,
                    return_period=rp,
                    metric=rc.metric,
                )
                # VaR return-period RoC is checked after the solve. It is not cut with a local gradient.
                if rc.metric == "VAR":
                    continue
                if act_roc < float(rc.min_roc_pct) - 0.01:
                    g = _tvar_subgradient(loss_mat, port_loss_rc, rp)
                    income = _income_with_tail_rip(net_income_1x, items, port_loss_rc, rp, rc.metric)
                    rhs_coeff = yield_m - (float(rc.min_roc_pct) / 100.0) * float(req.total_capital)
                    coeffs = [float(g[i] - income[i]) for i in range(m)] + [-rhs_coeff]
                    h.addRow(-highspy.kHighsInf, 0.0, total_cols, all_cols, coeffs)
                    cuts_added += 1

        breaches = _portfolio_constraint_breaches(
            req,
            items,
            mat,
            opt_w,
            tvar_100_limit=req.max_tvar_100_m,
            tvar_250_limit=req.max_tvar_250_m,
            occ_mat=occ_mat,
        )
        if not breaches:
            pnl = aep_loss - _portfolio_rip_vec(items, opt_w, len(aep_loss))
            sd = float(np.std(pnl))
            sr = float(np.dot(profit_1x, opt_w)) / sd if sd > 1e-9 else 0.0
            if sr > best_legal_sr:
                best_legal_sr = sr
                best_legal_w = opt_w.copy()
                best_legal_status = status_str
            if cuts_added == 0:
                break
        elif cuts_added == 0:
            break

    if best_legal_w is not None:
        return "HiGHS QP", best_legal_status, best_legal_w, []

    breaches = _portfolio_constraint_breaches(
        req,
        items,
        mat,
        opt_w,
        tvar_100_limit=req.max_tvar_100_m,
        tvar_250_limit=req.max_tvar_250_m,
        occ_mat=occ_mat,
    )
    status_str = _demote_if_illegal(status_str, breaches)
    return "HiGHS QP", status_str, opt_w, []


def _solve_max_sharpe_qp_enriched(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_idx: np.ndarray,
    max_rounds: int = 4,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic], np.ndarray]:
    """Run exact full-catalogue Kelley cutting-plane Charnes-Cooper QP."""
    del max_rounds
    solver_name, status_str, opt_w, diags = _solve_max_sharpe_qp(
        req=req, items=items, mat=mat, tail_mat=mat[:, tail_idx], tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
    )
    return solver_name, status_str, opt_w, diags, tail_idx


def _solve_core(
    *,
    req: OptimizerRequest,
    items: list[dict[str, Any]],
    mat: np.ndarray,
    tail_mat: np.ndarray,
    tail_idx: np.ndarray | None = None,
    w_mat_buf: np.ndarray | None = None,
    occ_mat: np.ndarray | None = None,
    warm_w: np.ndarray | None = None,
    mip_time_limit: float = 60.0,
) -> tuple[str, str, np.ndarray, list[ConstraintDiagnostic]]:
    """Run one HiGHS LP/MILP/QP solve over pre-built vectors and return (solver, status, opt_w, diagnostics)."""
    if req.objective == "MAX_RETURN_ON_STD_DEV":
        if _portfolio_has_integer_decisions(req, items):
            from app.engine.frontier_sweep import highs_miqp_supported

            if not highs_miqp_supported():
                cur_w = np.array([float(it["current_share"]) for it in items], dtype=np.float64)
                return (
                    "HiGHS MIQP unavailable",
                    "Infeasible",
                    cur_w,
                    [
                        ConstraintDiagnostic(
                            name=(
                                "This book has an on/off decision, and this HiGHS build did not solve a "
                                "convex mixed-integer quadratic programme. The continuous relaxation was not substituted."
                            ),
                            limit_value=0.0,
                            actual_value=0.0,
                            slack=0.0,
                            binding=True,
                            shadow_price=None,
                        )
                    ],
                )
        if tail_idx is not None:
            qp_solver, qp_status, qp_w, qp_diags, _ = _solve_max_sharpe_qp_enriched(
                req=req, items=items, mat=mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
            )
        else:
            qp_solver, qp_status, qp_w, qp_diags = _solve_max_sharpe_qp(
                req=req, items=items, mat=mat, tail_mat=tail_mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
            )
        return qp_solver, qp_status, qp_w, qp_diags
    if req.objective == "MAX_RETURN_ON_COLLATERAL":
        if tail_idx is None:
            solver_name, status_str, opt_w, diags = _solve_max_return_on_collateral(
                req=req,
                items=items,
                mat=mat,
                tail_mat=tail_mat,
                w_mat_buf=w_mat_buf,
                occ_mat=occ_mat,
                occ_tail=None if occ_mat is None or tail_idx is None else occ_mat[:, tail_idx],
            )
            return solver_name, status_str, opt_w, diags
        solver_name, status_str, opt_w, diags, _ = _solve_max_return_on_collateral_enriched(
            req=req, items=items, mat=mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
        )
        return solver_name, status_str, opt_w, diags

    if req.objective in RATIO_OBJECTIVE_RP:
        rp = RATIO_OBJECTIVE_RP[req.objective]
        if tail_idx is not None:
            solver_name, status_str, opt_w, diags, _ = _solve_max_return_on_tvar_enriched(
                req=req, items=items, mat=mat, tail_idx=tail_idx, horizon_rp=rp, w_mat_buf=w_mat_buf, occ_mat=occ_mat
            )
            return solver_name, status_str, opt_w, diags
        solver_name, status_str, opt_w, diags, _ = _solve_max_return_on_tvar(
            req=req,
            items=items,
            mat=mat,
            tail_mat=tail_mat,
            horizon_rp=rp,
            w_mat_buf=w_mat_buf,
            occ_mat=occ_mat,
            occ_tail=None if occ_mat is None or tail_idx is None else occ_mat[:, tail_idx],
        )
        return solver_name, status_str, opt_w, diags

    cur_idx = tail_idx
    handle = _build_highs_model(
        req=req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None or cur_idx is None else occ_mat[:, cur_idx],
        mip_time_limit=mip_time_limit,
        warm_w=warm_w,
    )
    solver_name, status_str, opt_w, diags = _solve_handle(handle, mat=mat, w_mat_buf=w_mat_buf)
    if cur_idx is not None and status_str in ("Optimal", "Feasible"):
        for _ in range(2):
            if not _tail_caps_exceeded(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            ):
                break
            missing = _missing_for_basis(mat, occ_mat, cur_idx, opt_w, top_k=1200)
            if len(missing) == 0:
                break
            cur_idx = np.unique(np.concatenate([cur_idx, missing]))
            del handle
            handle = _build_highs_model(
                req=req,
                items=items,
                mat=mat,
                tail_mat=mat[:, cur_idx],
                occ_mat=occ_mat,
                occ_tail=None if occ_mat is None else occ_mat[:, cur_idx],
                mip_time_limit=mip_time_limit,
                warm_w=opt_w,
            )
            solver_name, status_str, opt_w, diags = _solve_handle(handle, mat=mat, w_mat_buf=w_mat_buf)
    if status_str in ("Optimal", "Feasible"):
        status_str = _demote_if_illegal(
            status_str,
            _portfolio_constraint_breaches(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            ),
        )
    del handle
    return solver_name, status_str, opt_w, diags


def solve_portfolio_optimization(
    *,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> OptimizerResponse:
    """Solve constrained portfolio optimization via HiGHS LP/MILP with tail-scenario reduction & shadow prices."""
    t0 = time.perf_counter()
    req, _ = _req_in_book_capital(req, programmes, yelt)
    retro_credit = _retro_credit_fraction(req)
    snapshot_hashes: dict[str, str] = {}
    items, mat, occ_mat = _build_vectors_with_occurrence(
        programmes,
        yelt,
        ind_yelt,
        req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        yelt_by_sim_id=yelt_by_sim_id,
        snapshot_hashes_out=snapshot_hashes,
    )
    m, _ = mat.shape
    if not any(not is_hedge_direction(it["direction"]) for it in items):
        raise ValueError(NO_DEALS_MESSAGE)

    cur_w = np.array([it["current_share"] for it in items], dtype=np.float64)
    w_mat_buf = np.empty(mat.shape, dtype=np.float64)
    base_multi = rle.euler_cotvar_multi(_weighted_mat(mat, cur_w, w_mat_buf), [100.0, 250.0, 1000.0])
    base_tvar_100 = float(base_multi[0][1])
    base_tvar_250 = float(base_multi[1][1])
    base_tvar_1000 = float(base_multi[2][1])
    base_profit = float(sum(cur_w[i] * items[i]["profit_1x"] for i in range(m)))
    base_deployed = _deployed_collateral(items, cur_w, retro_credit)
    yield_m = req.total_capital * ((float(req.collateral_yield_pct) - float(req.management_fee_pct)) / 100.0)
    base_roc = ((base_profit + yield_m) / req.total_capital) * 100.0

    conflicts = detect_constraint_conflicts(req, items)
    has_blocking_conflict = any(c.severity == "ERROR" for c in conflicts)
    # Market retro reprice mutates items and mat. An infeasible follow-up must not
    # report the current lines against that other book's prices and recoveries.
    pre_retro: list[dict[str, Any]] | None = None

    if has_blocking_conflict:
        solver_name = "HiGHS MILP" if _request_uses_integers(req) else "HiGHS LP"
        status_str = "Infeasible"
        opt_w = cur_w
        diags = []
    else:
        pre_retro = _retro_market_snapshot(items, mat, occ_mat)
        tail_idx = _tail_index_for(mat, occ_mat, req=req)
        tail_mat = mat[:, tail_idx]
        solver_name, status_str, opt_w, diags = _solve_core(
            req=req,
            items=items,
            mat=mat,
            tail_mat=tail_mat,
            tail_idx=tail_idx,
            w_mat_buf=w_mat_buf,
            occ_mat=occ_mat,
            warm_w=cur_w,
        )
        del tail_mat
        # Damped converged alternating joint inwards + outwards fixed-point loop (up to 5 passes).
        for _j_iter in range(5):
            if status_str not in ("Optimal", "Feasible"):
                break
            prev_w = opt_w.copy()
            w_subj = prev_w if _j_iter == 0 else (0.7 * opt_w + 0.3 * prev_w)
            if not reprice_market_retro(
                items, mat, w_subj, req, yelt, occ_mat=occ_mat, recenter_attachments=(_j_iter == 0)
            ):
                break
            tail_idx = _tail_index_for(mat, occ_mat, req=req)
            tail_mat = mat[:, tail_idx]
            solver_name, status_str, opt_w, diags = _solve_core(
                req=req,
                items=items,
                mat=mat,
                tail_mat=tail_mat,
                tail_idx=tail_idx,
                w_mat_buf=w_mat_buf,
                occ_mat=occ_mat,
                warm_w=prev_w,
                mip_time_limit=25.0 if _j_iter < 4 else 45.0,
            )
            del tail_mat
            if status_str in ("Optimal", "Feasible") and float(np.max(np.abs(opt_w - prev_w))) < 0.005:
                break
        if status_str in ("Optimal", "Feasible"):
            illegal = _portfolio_constraint_breaches(
                req,
                items,
                mat,
                opt_w,
                tvar_100_limit=req.max_tvar_100_m,
                tvar_250_limit=req.max_tvar_250_m,
                occ_mat=occ_mat,
            )
            if illegal:
                status_str = "Infeasible"
                opt_w = cur_w
                diags = []
    if status_str not in ("Optimal", "Feasible"):
        if pre_retro is not None:
            _restore_retro_market_snapshot(items, mat, pre_retro, occ_mat)
        opt_w = cur_w
        diags = []

    opt_multi = rle.euler_cotvar_multi(_weighted_mat(mat, opt_w, w_mat_buf), [100.0, 250.0, 1000.0])
    opt_tvar_100 = float(opt_multi[0][1])
    opt_tvar_250 = float(opt_multi[1][1])
    opt_tvar_1000 = float(opt_multi[2][1])
    del w_mat_buf, mat
    _trim_memory()
    opt_profit = float(sum(opt_w[i] * items[i]["profit_1x"] for i in range(m)))
    opt_deployed = _deployed_collateral(items, opt_w, retro_credit)
    opt_roc = ((opt_profit + yield_m) / req.total_capital) * 100.0

    def _safe_ratio(p: float, tv: float) -> float:
        return round(p / tv, 4) if tv > 1e-6 else 0.0

    deal_rows: list[OptimizedDealRow] = []
    for i, it in enumerate(items):
        w = float(opt_w[i])
        deal_rows.append(
            OptimizedDealRow(
                programme_id=it["programme_id"],
                layer_key=it["layer_key"],
                layer_name=it["layer_name"],
                cedent_name=it["cedent_name"],
                programme_name=it["programme_name"],
                direction=it["direction"],
                status=it["status"],
                current_share=round(it["current_share"], 4),
                optimal_share=round(w, 4),
                delta_share=round(w - it["current_share"], 4),
                optimal_limit_m=round(w * it["limit_1x"], 4),
                optimal_premium_m=round(w * it["prem_1x"], 4),
                optimal_el_m=round(w * it["el_1x"], 4),
                optimal_expected_profit_m=round(w * it["profit_1x"], 4),
            )
        )

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    included_statuses = resolve_optimizer_statuses(req.mode, req.included_statuses)
    solve_input_hashes = {"sim_set": yelt.content_hash, "req": canonical_hash(req.model_dump()), **snapshot_hashes}
    book_ccy, book_fx = optimizer_book_fx(programmes, req, yelt)
    solve_input_hashes.update({"book_currency": book_ccy, **book_fx})
    solve_breadcrumb = [
        BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
        *[
            BreadcrumbStep(
                entity_type="PORTFOLIO_SNAPSHOT",
                entity_id=f"unl-snapshot-{k.split(':', 1)[1]}",
                label=f"UNL Portfolio Snapshot ({k.split(':', 1)[1]})",
                content_hash=h,
            )
            for k, h in sorted(snapshot_hashes.items())
        ],
    ]
    manifest = lineage.record_manifest(
        run_type="PORTFOLIO_OPTIMIZER",
        input_hashes=solve_input_hashes,
        # `included_statuses` is what was asked for (None = the mode's defaults); `effective_statuses` is
        # what that meant at run time, so the record stays readable if the defaults ever change.
        parameters={**req.model_dump(), "effective_statuses": [s.value for s in included_statuses]},
        output_payload={
            "status": status_str,
            "objective": req.objective,
            "after_expected_profit_m": round(opt_profit, 4),
            "after_tvar_250_m": round(opt_tvar_250, 4),
            "after_return_to_tvar_250": _safe_ratio(opt_profit, opt_tvar_250),
        },
        breadcrumb=solve_breadcrumb,
    )

    base_profit_r = round(base_profit, 4)
    opt_profit_r = round(opt_profit, 4)
    base_tvar_100_r = round(base_tvar_100, 4)
    opt_tvar_100_r = round(opt_tvar_100, 4)
    base_tvar_250_r = round(base_tvar_250, 4)
    opt_tvar_250_r = round(opt_tvar_250, 4)
    base_tvar_1000_r = round(base_tvar_1000, 4)
    opt_tvar_1000_r = round(opt_tvar_1000, 4)

    return OptimizerResponse(
        currency=book_ccy,
        fx_conversions=book_fx,
        mode=req.mode,
        objective=req.objective,
        solver=solver_name,
        status=status_str,
        compute_ms=compute_ms,
        before_expected_profit_m=base_profit_r,
        after_expected_profit_m=opt_profit_r,
        delta_expected_profit_m=round(opt_profit - base_profit, 4),
        before_tvar_100_m=base_tvar_100_r,
        after_tvar_100_m=opt_tvar_100_r,
        before_tvar_250_m=base_tvar_250_r,
        after_tvar_250_m=opt_tvar_250_r,
        before_tvar_1000_m=base_tvar_1000_r,
        after_tvar_1000_m=opt_tvar_1000_r,
        before_return_to_tvar_100=_safe_ratio(base_profit_r, base_tvar_100_r),
        after_return_to_tvar_100=_safe_ratio(opt_profit_r, opt_tvar_100_r),
        before_return_to_tvar_250=_safe_ratio(base_profit_r, base_tvar_250_r),
        after_return_to_tvar_250=_safe_ratio(opt_profit_r, opt_tvar_250_r),
        before_return_to_tvar_1000=_safe_ratio(base_profit_r, base_tvar_1000_r),
        after_return_to_tvar_1000=_safe_ratio(opt_profit_r, opt_tvar_1000_r),
        before_mean_roc_pct=round(base_roc, 2),
        after_mean_roc_pct=round(opt_roc, 2),
        before_return_on_collateral_pct=round(return_on_collateral_pct(base_profit, base_deployed), 2),
        after_return_on_collateral_pct=round(return_on_collateral_pct(opt_profit, opt_deployed), 2),
        fund_capital_m=round(req.total_capital, 2),
        before_deployed_capital_m=round(base_deployed, 2),
        after_deployed_capital_m=round(opt_deployed, 2),
        included_statuses=included_statuses,
        deals=deal_rows,
        constraints=diags,
        conflicts=conflicts,
        manifest=manifest,
    )


def compute_efficient_frontier(
    *,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    num_points: int = 6,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> list[FrontierPoint]:
    """Sweep 1-in-250 TVaR budgets to generate the Pareto Efficient Frontier."""
    req, _ = _req_in_book_capital(req, programmes, yelt)
    retro_credit = _retro_credit_fraction(req)
    items, mat, occ_mat = _build_vectors_with_occurrence(
        programmes,
        yelt,
        ind_yelt,
        req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        yelt_by_sim_id=yelt_by_sim_id,
    )
    m, _ = mat.shape
    if not any(not is_hedge_direction(it["direction"]) for it in items):
        raise ValueError(NO_DEALS_MESSAGE)

    tail_idx = _tail_index_for(mat, occ_mat, req=req)
    tail_mat = mat[:, tail_idx]

    def _shadow_hurdles(diags_list: list[ConstraintDiagnostic]) -> dict[str, float | int | None]:
        t250 = None
        t100 = None
        cap_s = None
        for dg in diags_list:
            if dg.shadow_price is None:
                continue
            if "1-in-250" in dg.name and t250 is None:
                t250 = round(float(dg.shadow_price) * 100.0, 2)
            elif "1-in-100" in dg.name and t100 is None:
                t100 = round(float(dg.shadow_price) * 100.0, 2)
            elif "Deployed Capital" in dg.name and cap_s is None:
                cap_s = round(float(dg.shadow_price) * 100.0, 2)
        return {
            "tail_250_shadow_price_pct": t250,
            "tail_100_shadow_price_pct": t100,
            "capital_shadow_price_pct": cap_s,
            "scenarios_evaluated": int(len(tail_idx)),
        }
    sweep_req = req.model_copy(update={"objective": "MAX_EXPECTED_PROFIT"})
    handle = _build_highs_model(
        req=sweep_req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None else occ_mat[:, tail_idx],
    )
    w_mat_buf = np.empty(mat.shape, dtype=np.float64)
    yield_m = req.total_capital * ((float(req.collateral_yield_pct) - float(req.management_fee_pct)) / 100.0)

    user_250 = _active_tvar_cap(req.max_tvar_250_m)
    if user_250 is None:
        b100, b250 = _tail_row_bounds(req)
        _, probe_status, probe_w, _ = _solve_handle(
            handle,
            mat=mat,
            max_tvar_100_m=b100,
            max_tvar_250_m=b250,
            w_mat_buf=w_mat_buf,
            restore_var_cuts=True,
        )
        top = 40.0
        if probe_status in ("Optimal", "Feasible"):
            _, probe_tv, _ = rle.euler_cotvar(_weighted_mat(mat, probe_w, w_mat_buf), 250.0)
            if float(probe_tv) > 5.0:
                top = float(probe_tv)
    else:
        top = user_250
    lo = max(40.0, top * 0.45)
    if top <= lo + 1.0:
        lo = max(5.0, top * 0.35)
        top = max(lo + 5.0, top)
    tvar_grid = np.linspace(lo, top, num_points)
    if user_250 is not None:
        tvar_grid = np.minimum(tvar_grid, user_250)
        tvar_grid[-1] = user_250
    def _slot_fields(cap: float, status_str: str, opt_w: np.ndarray) -> dict[str, float | str]:
        _, opt_tvar_250, _ = rle.euler_cotvar(_weighted_mat(mat, opt_w, w_mat_buf), 250.0)
        opt_profit = float(sum(opt_w[i] * items[i]["profit_1x"] for i in range(m)))
        opt_roc = ((opt_profit + yield_m) / req.total_capital) * 100.0
        dep = _deployed_collateral(items, opt_w, retro_credit)
        ret_tv250 = (opt_profit / float(opt_tvar_250)) if float(opt_tvar_250) > 1e-6 else 0.0
        return {
            "max_tvar_250_m": round(float(cap), 2),
            "status": status_str,
            "expected_profit_m": round(opt_profit, 4),
            "mean_roc_pct": round(opt_roc, 2),
            "actual_tvar_250_m": round(float(opt_tvar_250), 4),
            "deployed_collateral_m": round(dep, 2),
            "return_to_tvar_250": round(ret_tv250, 4),
        }

    def _tail_names(breaches: list[str]) -> bool:
        return any(name == "max_tvar_100" or name == "max_tvar_250" or name.startswith("tvar:") for name in breaches)

    def _over_own_budget(cap: float, actual_tvar_250: float) -> bool:
        # The frontier budget is this point's 1-in-250 cap, whether or not a row is set.
        return float(actual_tvar_250) > float(cap) + _TVAR_ABS_EPS

    slots: list[dict[str, float | str]] = []
    slot_w: list[np.ndarray] = []
    violated: list[tuple[int, float, np.ndarray]] = []
    n_grid_threads = optimizer_thread_count()
    if handle.use_milp and n_grid_threads >= 2 and len(tvar_grid) >= 2:
        grid_workers = min(n_grid_threads, len(tvar_grid))
        occ_sub_init = None if occ_mat is None else occ_mat[:, tail_idx]

        def _solve_frontier_cap_worker(cap_val: float) -> tuple[str, np.ndarray]:
            _HIGHS_PARALLEL_WORKER.active = True
            try:
                loc_h = _build_highs_model(
                    req=sweep_req,
                    items=items,
                    mat=mat,
                    tail_mat=tail_mat,
                    occ_mat=occ_mat,
                    occ_tail=occ_sub_init,
                    mip_time_limit=30.0,
                )
                try:
                    b100_w, b250_w = _tail_row_bounds(req, budget_250=float(cap_val))
                    _, st_w, ow_w, _ = _solve_handle(
                        loc_h,
                        mat=mat,
                        max_tvar_100_m=b100_w,
                        max_tvar_250_m=b250_w,
                        w_mat_buf=None,
                        restore_var_cuts=True,
                    )
                    return st_w, ow_w
                finally:
                    del loc_h
            finally:
                _HIGHS_PARALLEL_WORKER.active = False

        with _highs_parallel_worker_pool():
            with ThreadPoolExecutor(max_workers=grid_workers) as pool:
                grid_results = list(pool.map(_solve_frontier_cap_worker, [float(c) for c in tvar_grid]))
        for cap, (status_str, opt_w) in zip(tvar_grid, grid_results):
            slot = _slot_fields(float(cap), status_str, opt_w)
            if status_str in ("Optimal", "Feasible"):
                breaches = _portfolio_constraint_breaches(
                    req,
                    items,
                    mat,
                    opt_w,
                    tvar_100_limit=req.max_tvar_100_m,
                    tvar_250_limit=req.max_tvar_250_m,
                    occ_mat=occ_mat,
                )
                over_budget = _over_own_budget(float(cap), float(slot["actual_tvar_250_m"]))
                if _tail_names(breaches) or over_budget:
                    violated.append((len(slots), float(cap), opt_w.copy()))
                elif breaches:
                    slot["status"] = "Infeasible"
            slots.append(slot)
            slot_w.append(opt_w.copy())
    else:
        for cap in tvar_grid:
            b100, b250 = _tail_row_bounds(req, budget_250=float(cap))
            _, status_str, opt_w, _ = _solve_handle(
                handle,
                mat=mat,
                max_tvar_100_m=b100,
                max_tvar_250_m=b250,
                w_mat_buf=w_mat_buf,
                restore_var_cuts=True,
            )
            slot = _slot_fields(float(cap), status_str, opt_w)
            if status_str in ("Optimal", "Feasible"):
                breaches = _portfolio_constraint_breaches(
                    req,
                    items,
                    mat,
                    opt_w,
                    tvar_100_limit=req.max_tvar_100_m,
                    tvar_250_limit=req.max_tvar_250_m,
                    occ_mat=occ_mat,
                )
                over_budget = _over_own_budget(float(cap), float(slot["actual_tvar_250_m"]))
                if _tail_names(breaches) or over_budget:
                    violated.append((len(slots), float(cap), opt_w.copy()))
                elif breaches:
                    slot["status"] = "Infeasible"
            slots.append(slot)
            slot_w.append(opt_w.copy())

    for _ in range(2):
        if not violated:
            break
        missing_batches = [_missing_for_basis(mat, occ_mat, tail_idx, w, top_k=600) for _, _, w in violated]
        extra = np.unique(np.concatenate(missing_batches)) if missing_batches else np.arange(0, dtype=np.int64)
        if len(extra) == 0:
            break
        tail_idx = np.unique(np.concatenate([tail_idx, extra]))
        del handle
        handle = _build_highs_model(
            req=sweep_req,
            items=items,
            mat=mat,
            tail_mat=mat[:, tail_idx],
            occ_mat=occ_mat,
            occ_tail=None if occ_mat is None else occ_mat[:, tail_idx],
        )
        still_open: list[tuple[int, float, np.ndarray]] = []
        for idx, cap, _ in violated:
            b100, b250 = _tail_row_bounds(req, budget_250=float(cap))
            _, status_str, opt_w, _ = _solve_handle(
                handle,
                mat=mat,
                max_tvar_100_m=b100,
                max_tvar_250_m=b250,
                w_mat_buf=w_mat_buf,
                restore_var_cuts=True,
            )
            slot = _slot_fields(float(cap), status_str, opt_w)
            if status_str in ("Optimal", "Feasible"):
                breaches = _portfolio_constraint_breaches(
                    req,
                    items,
                    mat,
                    opt_w,
                    tvar_100_limit=req.max_tvar_100_m,
                    tvar_250_limit=req.max_tvar_250_m,
                    occ_mat=occ_mat,
                )
                over_budget = _over_own_budget(float(cap), float(slot["actual_tvar_250_m"]))
                if _tail_names(breaches) or over_budget:
                    still_open.append((idx, float(cap), opt_w.copy()))
                elif breaches:
                    slot["status"] = "Infeasible"
            slots[idx] = slot
            slot_w[idx] = opt_w.copy()
        violated = still_open
    # Two rebuilds. Still over this point's budget, or still breaking a set row, is not optimal.
    for idx, cap, _ in violated:
        if slots[idx]["status"] not in ("Optimal", "Feasible"):
            continue
        breaches = _portfolio_constraint_breaches(
            req,
            items,
            mat,
            slot_w[idx],
            tvar_100_limit=req.max_tvar_100_m,
            tvar_250_limit=req.max_tvar_250_m,
            occ_mat=occ_mat,
        )
        over_budget = _over_own_budget(float(cap), float(slots[idx]["actual_tvar_250_m"]))
        if breaches or over_budget:
            slots[idx]["status"] = "Infeasible"
    points = [FrontierPoint(**slot) for slot in slots]
    w_mat_buf = None
    mat = None
    del handle
    _trim_memory()
    return points


_STABILITY_BUCKET_ORDER: dict[DealStabilityBucket, int] = {
    "CONSISTENT_GROW": 0,
    "CONSISTENT_SHRINK": 1,
    "UNSTABLE": 2,
}


def _extract_regions_and_perils(region_perils: list[str]) -> tuple[list[str], list[str]]:
    regions: list[str] = []
    perils: list[str] = []
    seen_r: set[str] = set()
    seen_p: set[str] = set()
    for rp in region_perils:
        parsed = split_region_peril(rp)
        if parsed is None:
            continue
        reg, per = parsed
        if reg not in seen_r:
            seen_r.add(reg)
            regions.append(reg)
        if per not in seen_p:
            seen_p.add(per)
            perils.append(per)
    if not regions:
        regions = ["MULTI"]
    if not perils:
        perils = ["MULTI"]
    return regions, perils


def _build_bucket_themes(
    bucket_rows: list[DealStabilityRow],
    *,
    use_optimal: bool,
    total_capital_denom: float,
    total_return_denom: float,
    top_n: int = 6,
) -> StabilityBucketThemes:
    """Aggregate cedent, region, and peril concentration from the participation-derived rows.

    For CONSISTENT_GROW (`use_optimal=True`), capital and expected return use the frontier-mean
    optimal deployment and expected profit, divided by the total frontier-mean portfolio values.
    For CONSISTENT_SHRINK (`use_optimal=False`), capital and expected return use the current-book
    exposure being reduced/dropped, divided by the initial portfolio values.
    Multi-region or multi-peril layers apportion capital and return equally across their unique
    regions / perils so dimension sums conserve exact bucket totals without double counting.
    """
    cap_fn = (lambda r: r.mean_optimal_capital_m) if use_optimal else (lambda r: r.current_capital_m)
    ret_fn = (lambda r: r.mean_optimal_expected_profit_m) if use_optimal else (lambda r: r.current_expected_profit_m)

    bucket_cap = sum(cap_fn(r) for r in bucket_rows)
    bucket_ret = sum(ret_fn(r) for r in bucket_rows)
    cap_denom = total_capital_denom if abs(total_capital_denom) > 1e-9 else 0.0
    ret_denom = total_return_denom if abs(total_return_denom) > 1e-9 else 0.0

    ced_acc: dict[str, list[float]] = {}
    reg_acc: dict[str, list[float]] = {}
    per_acc: dict[str, list[float]] = {}

    for r in bucket_rows:
        c_val = cap_fn(r)
        p_val = ret_fn(r)

        ced_key = r.cedent_name or "Unknown"
        acc = ced_acc.setdefault(ced_key, [0.0, 0.0, 0.0])
        acc[0] += 1.0
        acc[1] += c_val
        acc[2] += p_val

        regions, perils = _extract_regions_and_perils(r.region_perils)
        r_weight = 1.0 / len(regions)
        for reg in regions:
            racc = reg_acc.setdefault(reg, [0.0, 0.0, 0.0])
            racc[0] += 1.0
            racc[1] += c_val * r_weight
            racc[2] += p_val * r_weight

        p_weight = 1.0 / len(perils)
        for per in perils:
            pacc = per_acc.setdefault(per, [0.0, 0.0, 0.0])
            pacc[0] += 1.0
            pacc[1] += c_val * p_weight
            pacc[2] += p_val * p_weight

    def _finalize(
        acc_map: dict[str, list[float]],
        dimension: Literal["CEDENT", "REGION", "PERIL"],
    ) -> list[StabilityThemeItem]:
        items_out: list[StabilityThemeItem] = []
        for key, (cnt, cap_sum, ret_sum) in acc_map.items():
            items_out.append(
                StabilityThemeItem(
                    dimension=dimension,
                    key=key,
                    deal_count=int(cnt),
                    deployed_capital_m=round(cap_sum, 4),
                    share_of_deployed_capital_pct=round((cap_sum / cap_denom) * 100.0, 2) if cap_denom else 0.0,
                    expected_return_m=round(ret_sum, 4),
                    share_of_expected_return_pct=round((ret_sum / ret_denom) * 100.0, 2) if ret_denom else 0.0,
                )
            )
        items_out.sort(key=lambda x: (-abs(x.deployed_capital_m), -x.deal_count, x.key))
        return items_out[:top_n]

    return StabilityBucketThemes(
        deal_count=len(bucket_rows),
        deployed_capital_m=round(bucket_cap, 4),
        share_of_deployed_capital_pct=round((bucket_cap / cap_denom) * 100.0, 2) if cap_denom else 0.0,
        expected_return_m=round(bucket_ret, 4),
        share_of_expected_return_pct=round((bucket_ret / ret_denom) * 100.0, 2) if ret_denom else 0.0,
        top_cedents=_finalize(ced_acc, "CEDENT"),
        top_regions=_finalize(reg_acc, "REGION"),
        top_perils=_finalize(per_acc, "PERIL"),
    )


def compute_deal_stability(
    *,
    initial_layers: list[OptimizedLayerRow],
    frontier_pts: list[FrontierExplorerPoint],
    resolved_bounds_by_key: dict[str, tuple[float, float, bool]],
    recommended_index: int = 0,
    thresholds: DealStabilityThresholds | None = None,
) -> DealStabilitySummary:
    """Classify every candidate deal across feasible frontier points from solver participation vectors.

    Operates strictly on the already-computed `OptimizedLayerRow` vectors from the frontier points
    and the initial book (no new dense trial matrices and no independent deal-scoring heuristics).
    """
    th = thresholds or DealStabilityThresholds()
    feasible_pts = [p for p in frontier_pts if p.status in ("Optimal", "Feasible")]
    if not feasible_pts or not initial_layers:
        empty_themes = StabilityBucketThemes(
            deal_count=0,
            deployed_capital_m=0.0,
            share_of_deployed_capital_pct=0.0,
            expected_return_m=0.0,
            share_of_expected_return_pct=0.0,
        )
        return DealStabilitySummary(
            feasible_point_count=len(feasible_pts),
            total_point_count=len(frontier_pts),
            consistent_grow_count=0,
            consistent_shrink_count=0,
            unstable_count=0,
            thresholds=th,
            grow_themes=empty_themes,
            shrink_themes=empty_themes,
            deals=[],
        )

    layers_by_pt = [{l.layer_key: l for l in pt.layers} for pt in feasible_pts]
    rec_layers_by_key: dict[str, OptimizedLayerRow] | None = None
    if 0 <= recommended_index < len(frontier_pts) and frontier_pts[recommended_index].status in ("Optimal", "Feasible"):
        rec_layers_by_key = {l.layer_key: l for l in frontier_pts[recommended_index].layers}

    rows: list[DealStabilityRow] = []
    for init_row in initial_layers:
        key = init_row.layer_key
        lb, ub, locked_flag = resolved_bounds_by_key.get(key, (0.0, 1.0, False))
        bound_span = max(0.0, float(ub) - float(lb))
        is_locked = bool(locked_flag) or bound_span <= 1e-6

        pt_rows = [m[key] for m in layers_by_pt if key in m]
        if not pt_rows:
            continue

        ws = np.array([float(r.optimal_share) for r in pt_rows], dtype=np.float64)
        caps = np.array([float(r.optimal_capital_m) for r in pt_rows], dtype=np.float64)
        profs = np.array([float(r.optimal_expected_profit_m) for r in pt_rows], dtype=np.float64)

        cur_s = float(init_row.current_share)
        min_s = float(np.min(ws))
        med_s = float(np.median(ws))
        max_s = float(np.max(ws))
        mean_s = float(np.mean(ws))
        std_s = float(np.std(ws))
        q1, q3 = np.percentile(ws, [25.0, 75.0])
        iqr_s = float(q3 - q1)
        rec_s = float(rec_layers_by_key[key].optimal_share) if rec_layers_by_key and key in rec_layers_by_key else med_s

        if is_locked:
            pct_at_max = 0.0
            pct_at_min = 0.0
            pct_grown = 0.0
            pct_shrunk = 0.0
            grow_support = 0.0
            shrink_support = 0.0
            classification: DealStabilityBucket = "UNSTABLE"
            stability_score = 0.0
        else:
            eff_btol = min(th.bound_tolerance, bound_span * 0.20)
            eff_dtol = min(th.delta_tolerance, bound_span * 0.20)
            at_max = ws >= (ub - eff_btol)
            at_min = ws <= (lb + eff_btol)
            grown = ws >= (cur_s + eff_dtol)
            shrunk = ws <= (cur_s - eff_dtol)
            grow_sig = (at_max & ~shrunk) | grown
            shrink_sig = (at_min & ~grown) | shrunk

            pct_at_max = float(np.mean(at_max))
            pct_at_min = float(np.mean(at_min))
            pct_grown = float(np.mean(grown))
            pct_shrunk = float(np.mean(shrunk))
            grow_support = float(np.mean(grow_sig))
            shrink_support = float(np.mean(shrink_sig))

            high_dispersion = iqr_s >= th.dispersion_iqr_cutoff or std_s >= th.dispersion_std_cutoff
            if high_dispersion:
                classification = "UNSTABLE"
            elif grow_support >= th.consensus_fraction and shrink_support < (1.0 - th.consensus_fraction):
                classification = "CONSISTENT_GROW"
            elif shrink_support >= th.consensus_fraction and grow_support < (1.0 - th.consensus_fraction):
                classification = "CONSISTENT_SHRINK"
            else:
                classification = "UNSTABLE"

            direction_consensus = max(grow_support, shrink_support)
            stability_score = max(0.0, min(1.0, direction_consensus * max(0.0, 1.0 - std_s)))

        rows.append(
            DealStabilityRow(
                layer_key=key,
                programme_id=init_row.programme_id,
                layer_id=init_row.layer_id,
                cedent_name=init_row.cedent_name,
                programme_name=init_row.programme_name,
                layer_name=init_row.layer_name,
                direction=init_row.direction,
                status=init_row.status,
                region_perils=list(init_row.region_perils),
                classification=classification,
                locked=is_locked,
                stability_score=round(stability_score, 4),
                current_share=round(cur_s, 4),
                recommended_share=round(rec_s, 4),
                min_share=round(min_s, 4),
                median_share=round(med_s, 4),
                max_share=round(max_s, 4),
                mean_share=round(mean_s, 4),
                std_share=round(std_s, 4),
                iqr_share=round(iqr_s, 4),
                bound_min_share=round(float(lb), 4),
                bound_max_share=round(float(ub), 4),
                median_delta_share=round(med_s - cur_s, 4),
                pct_at_max=round(pct_at_max, 4),
                pct_at_min=round(pct_at_min, 4),
                pct_grown=round(pct_grown, 4),
                pct_shrunk=round(pct_shrunk, 4),
                grow_support=round(grow_support, 4),
                shrink_support=round(shrink_support, 4),
                current_capital_m=round(float(init_row.optimal_capital_m), 4),
                mean_optimal_capital_m=round(float(np.mean(caps)), 4),
                current_expected_profit_m=round(float(init_row.optimal_expected_profit_m), 4),
                mean_optimal_expected_profit_m=round(float(np.mean(profs)), 4),
            )
        )

    rows.sort(
        key=lambda r: (
            _STABILITY_BUCKET_ORDER[r.classification],
            -r.stability_score,
            -abs(r.median_delta_share),
            r.layer_key,
        )
    )

    grow_rows = [r for r in rows if r.classification == "CONSISTENT_GROW"]
    shrink_rows = [r for r in rows if r.classification == "CONSISTENT_SHRINK"]
    unstable_rows = [r for r in rows if r.classification == "UNSTABLE"]

    total_mean_opt_cap = sum(r.mean_optimal_capital_m for r in rows)
    total_mean_opt_ret = sum(r.mean_optimal_expected_profit_m for r in rows)
    total_cur_cap = sum(r.current_capital_m for r in rows)
    total_cur_ret = sum(r.current_expected_profit_m for r in rows)

    return DealStabilitySummary(
        feasible_point_count=len(feasible_pts),
        total_point_count=len(frontier_pts),
        consistent_grow_count=len(grow_rows),
        consistent_shrink_count=len(shrink_rows),
        unstable_count=len(unstable_rows),
        thresholds=th,
        grow_themes=_build_bucket_themes(
            grow_rows,
            use_optimal=True,
            total_capital_denom=total_mean_opt_cap,
            total_return_denom=total_mean_opt_ret,
        ),
        shrink_themes=_build_bucket_themes(
            shrink_rows,
            use_optimal=False,
            total_capital_denom=total_cur_cap,
            total_return_denom=total_cur_ret,
        ),
        deals=rows,
    )


def _retro_market_snapshot(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    occ_mat: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """Copy the sweep's market-retro prices and recovery rows so each frontier point can start from them."""
    snap: list[dict[str, Any]] = []
    for i, it in enumerate(items):
        if not it.get("retro_market"):
            continue
        entry: dict[str, Any] = {
            "i": i,
            "attachment_m": float(it.get("attachment_m") or 0.0),
            "attachment_1x_m": float(it.get("attachment_1x_m") or 0.0),
            "layer_name": str(it.get("layer_name") or ""),
            "programme_name": str(it.get("programme_name") or ""),
            "prem_1x": float(it.get("prem_1x") or 0.0),
            "el_1x": float(it.get("el_1x") or 0.0),
            "profit_1x": float(it.get("profit_1x") or 0.0),
            "capital_1x": float(it.get("capital_1x") or 0.0),
            "net_income_1x": float(it.get("net_income_1x") or 0.0),
            "rol_pct": float(it.get("rol_pct") or 0.0),
            "standalone_roc_pct": float(it.get("standalone_roc_pct") or 0.0),
            "retro_blocked": bool(it.get("retro_blocked")),
            "row": np.array(mat[i], copy=True),
        }
        if occ_mat is not None:
            entry["occ_row"] = np.array(occ_mat[i], copy=True)
        snap.append(entry)
    return snap


def _restore_retro_market_snapshot(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    snap: list[dict[str, Any]],
    occ_mat: np.ndarray | None = None,
) -> None:
    """Put the market-retro rows back to the sweep book. The snapshot arrays themselves are not reused."""
    for row in snap:
        it = items[row["i"]]
        it["attachment_m"] = row["attachment_m"]
        it["attachment_1x_m"] = row["attachment_1x_m"]
        it["layer_name"] = row["layer_name"]
        it["programme_name"] = row["programme_name"]
        it["prem_1x"] = row["prem_1x"]
        it["el_1x"] = row["el_1x"]
        it["profit_1x"] = row["profit_1x"]
        it["capital_1x"] = row["capital_1x"]
        it["net_income_1x"] = row["net_income_1x"]
        it["rol_pct"] = row["rol_pct"]
        it["standalone_roc_pct"] = row["standalone_roc_pct"]
        it["retro_blocked"] = row["retro_blocked"]
        mat[row["i"]] = np.array(row["row"], copy=True)
        if occ_mat is not None and "occ_row" in row:
            occ_mat[row["i"]] = np.array(row["occ_row"], copy=True)


def _retro_market_differs_from_snapshot(
    items: list[dict[str, Any]],
    mat: np.ndarray,
    snap: list[dict[str, Any]],
    occ_mat: np.ndarray | None = None,
) -> bool:
    """True when attachment, premium, expected recovery, the annual row, or the largest-event row differs from the sweep."""
    for row in snap:
        it = items[row["i"]]
        if abs(float(it.get("attachment_m") or 0.0) - row["attachment_m"]) > 1e-4:
            return True
        if bool(it.get("retro_blocked")) != row["retro_blocked"]:
            return True
        if abs(float(it.get("prem_1x") or 0.0) - row["prem_1x"]) > 1e-4:
            return True
        if abs(float(it.get("el_1x") or 0.0) - row["el_1x"]) > 1e-4:
            return True
        current = np.asarray(mat[row["i"]], dtype=np.float64)
        if float(np.max(np.abs(current - row["row"]))) > 1e-3:
            return True
        if occ_mat is not None and "occ_row" in row:
            current_occ = np.asarray(occ_mat[row["i"]], dtype=np.float64)
            if float(np.max(np.abs(current_occ - row["occ_row"]))) > 1e-3:
                return True
    return False


def explore_efficient_frontier(
    *,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    num_points: int = 12,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> FrontierExplorerResponse:
    """Build full interactive Pareto Frontier Explorer with per-point layer shares, Euler Co-TVaR, Co-VaR, and RP stacks."""
    from app.engine.frontier_sweep import make_sweep_axis, realized_metric, resolve_slice, trace_matched_frontier

    t0 = time.perf_counter()
    req, _ = _req_in_book_capital(req, programmes, yelt)
    layer_req = req.model_copy(update={"granularity": req.granularity})
    snapshot_hashes: dict[str, str] = {}
    items, mat, occ_mat = _build_vectors_with_occurrence(
        programmes,
        yelt,
        ind_yelt,
        layer_req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        snapshot_hashes_out=snapshot_hashes,
        yelt_by_sim_id=yelt_by_sim_id,
    )
    if not any(not is_hedge_direction(it["direction"]) for it in items):
        raise ValueError(NO_DEALS_MESSAGE)
    included_statuses = resolve_optimizer_statuses(req.mode, req.included_statuses)

    cur_w = np.array([it["current_share"] for it in items], dtype=np.float64)
    w_mat_buf = np.empty(mat.shape, dtype=np.float64)
    init_snap, init_layers, init_rp_stack = _compute_portfolio_snapshot(
        items, mat, cur_w, req.total_capital, w_mat_buf=w_mat_buf, collateral_yield_pct=float(req.collateral_yield_pct), management_fee_pct=float(req.management_fee_pct), retro_collateral_credit_pct=float(req.retro_collateral_credit_pct)
    )

    conflicts = detect_constraint_conflicts(layer_req, items)
    if any(c.severity == "ERROR" for c in conflicts):
        w_mat_buf = None
        mat = None
        _trim_memory()
        solver_name = "HiGHS MILP" if _request_uses_integers(req) else "HiGHS LP"
        infeasible_pts = [
            FrontierExplorerPoint(
                point_index=idx,
                target_tvar_250_m=round(
                    float(req.max_tvar_250_m) if req.max_tvar_250_m is not None else float(init_snap.tvar_250_m),
                    2,
                ),
                status="Infeasible",
                solver=solver_name,
                metrics=init_snap,
                layers=init_layers,
                constraints=[],
                return_period_contributions=init_rp_stack,
            )
            for idx in range(num_points)
        ]
        compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        explore_input_hashes = {"sim_set": yelt.content_hash, "req": canonical_hash(req.model_dump()), **snapshot_hashes}
        book_ccy, book_fx = optimizer_book_fx(programmes, req, yelt)
        explore_input_hashes.update({"book_currency": book_ccy, **book_fx})
        explore_breadcrumb = [
            BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
            *[
                BreadcrumbStep(
                    entity_type="PORTFOLIO_SNAPSHOT",
                    entity_id=f"unl-snapshot-{k.split(':', 1)[1]}",
                    label=f"UNL Portfolio Snapshot ({k.split(':', 1)[1]})",
                    content_hash=h,
                )
                for k, h in sorted(snapshot_hashes.items())
            ],
        ]
        manifest = lineage.record_manifest(
            run_type="FRONTIER_EXPLORER",
            input_hashes=explore_input_hashes,
            parameters={
                "num_points": num_points,
                "granularity": req.granularity,
                "mode": req.mode,
                "objective": req.objective,
                "view": req.view.value,
                "included_statuses": None if req.included_statuses is None else [s.value for s in req.included_statuses],
                "effective_statuses": [s.value for s in included_statuses],
            },
            output_payload={
                "points": len(infeasible_pts),
                "recommended_index": 0,
                "status": "Infeasible",
                "conflict_count": len(conflicts),
            },
            breadcrumb=explore_breadcrumb,
        )
        infeasible_stability = compute_deal_stability(
            initial_layers=init_layers,
            frontier_pts=infeasible_pts,
            resolved_bounds_by_key={},
            recommended_index=0,
        )
        return FrontierExplorerResponse(
            currency=book_ccy,
            fx_conversions=book_fx,
            mode=req.mode,
            granularity=req.granularity,
            view=req.view.value,
            included_statuses=included_statuses,
            fund_capital_m=round(req.total_capital, 2),
            compute_ms=compute_ms,
            initial_portfolio=init_snap,
            initial_layers=init_layers,
            recommended_index=0,
            peak_return_to_tvar_100_index=0,
            peak_return_to_tvar_250_index=0,
            peak_return_to_tvar_1000_index=0,
            peak_return_to_std_dev_index=0,
            frontier=infeasible_pts,
            deal_stability=infeasible_stability,
            conflicts=conflicts,
            sweep_axis=make_sweep_axis(req.objective),
            manifest=manifest,
        )

    tail_idx = _tail_index_for(mat, occ_mat, req=req)
    tail_mat = mat[:, tail_idx]

    def _shadow_hurdles(diags_list: list[ConstraintDiagnostic]) -> dict[str, float | int | None]:
        t250 = None
        t100 = None
        cap_s = None
        for dg in diags_list:
            if dg.shadow_price is None:
                continue
            if "1-in-250" in dg.name and t250 is None:
                t250 = round(float(dg.shadow_price) * 100.0, 2)
            elif "1-in-100" in dg.name and t100 is None:
                t100 = round(float(dg.shadow_price) * 100.0, 2)
            elif "Deployed Capital" in dg.name and cap_s is None:
                cap_s = round(float(dg.shadow_price) * 100.0, 2)
        return {
            "tail_250_shadow_price_pct": t250,
            "tail_100_shadow_price_pct": t100,
            "capital_shadow_price_pct": cap_s,
            "scenarios_evaluated": int(len(tail_idx)),
        }

    traced = trace_matched_frontier(
        req=req,
        layer_req=layer_req,
        items=items,
        mat=mat,
        occ_mat=occ_mat,
        tail_idx=tail_idx,
        w_mat_buf=w_mat_buf,
        num_points=num_points,
        init_snap=init_snap,
        init_layers=init_layers,
        init_stack=init_rp_stack,
    )
    frontier_pts = traced.points
    point_weights = traced.weights
    tail_idx = traced.tail_idx
    tail_mat = traced.tail_mat
    sweep_axis = traced.sweep_axis
    budget_idx = traced.budget_idx
    handle = None

    if req.suggest_retro_from_market and frontier_pts:
        retro_market_idxs = [i for i, it in enumerate(items) if it.get("retro_market")]
        has_layer_counts = bool(retro_market_idxs) and (
            layer_req.min_retro_layers is not None or layer_req.max_retro_layers is not None
        )
        min_rl = int(layer_req.min_retro_layers or 0)
        max_rl = layer_req.max_retro_layers
        # The sweep priced the menu once. Reprice each point from that book, not from the previous point.
        sweep_retro = _retro_market_snapshot(items, mat, occ_mat)
        resolve_req = layer_req.model_copy(
            update={
                "objective": "MAX_EXPECTED_PROFIT",
                "min_retro_layers": layer_req.min_retro_layers,
                "max_retro_layers": layer_req.max_retro_layers,
            }
        )

        def _converge_point_retro(
            idx: int,
            pt: FrontierExplorerPoint,
            init_w: np.ndarray,
            use_local_copy: bool,
            per_worker_threads: int | None,
        ) -> tuple[int, FrontierExplorerPoint, np.ndarray]:
            if pt.status not in ("Optimal", "Feasible"):
                return idx, pt, init_w
            loc_items = [dict(it) for it in items] if use_local_copy else items
            loc_mat = mat.copy() if use_local_copy else mat
            loc_occ = None if occ_mat is None else (occ_mat.copy() if use_local_copy else occ_mat)
            loc_tail_idx = tail_idx.copy()
            _restore_retro_market_snapshot(loc_items, loc_mat, sweep_retro, loc_occ)
            pt_w = init_w.copy()
            if retro_market_idxs:
                reprice_market_retro(
                    loc_items, loc_mat, pt_w, req, yelt, occ_mat=loc_occ, recenter_attachments=True
                )
            differs = _retro_market_differs_from_snapshot(loc_items, loc_mat, sweep_retro, loc_occ)
            bought_cnt = sum(
                1 for i in retro_market_idxs if float(pt_w[i]) > 1e-3 and not loc_items[i].get("retro_blocked")
            )
            violates_count = has_layer_counts and (
                bought_cnt < min_rl or (max_rl is not None and bought_cnt > max_rl)
            )
            # Damped converged joint inwards + outwards fixed-point loop (up to 5 passes):
            # dynamically re-centers attachments on pass 0, applies damping (0.7/0.3) from pass 1
            # to eliminate vertex oscillation, and stops when ||delta w||_inf < 0.5%.
            if retro_market_idxs and (differs or violates_count):
                max_joint_iters = 4
                last_good_w = pt_w.copy()
                last_good_pt = pt
                inc_100 = sweep_axis.key == "tvar_100" or _active_tvar_cap(layer_req.max_tvar_100_m) is not None
                inc_1000 = sweep_axis.key == "tvar_1000"
                axis_rp = 100.0 if sweep_axis.key == "tvar_100" else (1000.0 if sweep_axis.key == "tvar_1000" else 250.0)
                for _j_iter in range(max_joint_iters):
                    if idx == budget_idx and _j_iter == 0:
                        loc_tail_idx = _tail_index_for(loc_mat, loc_occ, req=layer_req)
                    iter_gap = 0.01 if _j_iter == 0 else 0.005
                    iter_time_limit = 10.0 if _j_iter < max_joint_iters - 1 else 18.0

                    def _solve_point_pass(cur_tail_idx: np.ndarray, seed_w: np.ndarray):
                        loc_tail_mat_p = loc_mat[:, cur_tail_idx]
                        loc_handle_p = _build_highs_model(
                            req=resolve_req,
                            items=loc_items,
                            mat=loc_mat,
                            tail_mat=loc_tail_mat_p,
                            include_tvar_100=inc_100,
                            include_tvar_1000=inc_1000,
                            occ_mat=loc_occ,
                            occ_tail=None if loc_occ is None else loc_occ[:, cur_tail_idx],
                            mip_rel_gap=iter_gap,
                            mip_time_limit=iter_time_limit,
                            warm_w=seed_w,
                        )
                        if per_worker_threads is not None and not getattr(_HIGHS_PARALLEL_WORKER, "active", False):
                            if per_worker_threads <= 1:
                                loc_handle_p.highs.setOptionValue("parallel", "off")
                                loc_handle_p.highs.setOptionValue("simplex_strategy", 1)
                            loc_handle_p.highs.setOptionValue("threads", per_worker_threads)
                        try:
                            return resolve_slice(
                                loc_handle_p,
                                axis=sweep_axis.key,
                                budget=float(pt.target_budget),
                                layer_req=layer_req,
                                mat=loc_mat,
                                w_mat_buf=None if use_local_copy else w_mat_buf,
                            )
                        finally:
                            del loc_handle_p

                    solver_name, status_str, opt_w, diags = _solve_point_pass(loc_tail_idx, last_good_w)
                    # Active-set full-100k tail enrichment if the compact MILP tail missed an extreme trial
                    for _enrich_round in range(2):
                        if status_str not in ("Optimal", "Feasible"):
                            break
                        breaches_chk = _portfolio_constraint_breaches(
                            layer_req,
                            loc_items,
                            loc_mat,
                            opt_w,
                            tvar_100_limit=layer_req.max_tvar_100_m,
                            tvar_250_limit=layer_req.max_tvar_250_m,
                            occ_mat=loc_occ,
                        )
                        tail_breach = any(
                            b in ("max_tvar_100", "max_tvar_250") or b.startswith("tvar:") for b in breaches_chk
                        )
                        over_slice_tvar = False
                        if sweep_axis.key.startswith("tvar_"):
                            realized_tv = float(_fast_var_tvar_multi(loc_mat, opt_w, [axis_rp])[0][1])
                            over_slice_tvar = realized_tv > float(pt.target_budget) + max(
                                _TVAR_ABS_EPS, abs(float(pt.target_budget)) * 1e-6
                            )
                        if not tail_breach and not over_slice_tvar:
                            break
                        extra_trials = _missing_for_basis(loc_mat, loc_occ, loc_tail_idx, opt_w, top_k=1200)
                        if len(extra_trials) == 0:
                            break
                        loc_tail_idx = np.unique(np.concatenate([loc_tail_idx, extra_trials]))
                        solver_name, status_str, opt_w, diags = _solve_point_pass(loc_tail_idx, opt_w)

                    if status_str in ("Optimal", "Feasible"):
                        status_str = _demote_if_illegal(
                            status_str,
                            _portfolio_constraint_breaches(
                                layer_req,
                                loc_items,
                                loc_mat,
                                opt_w,
                                tvar_100_limit=layer_req.max_tvar_100_m,
                                tvar_250_limit=layer_req.max_tvar_250_m,
                                occ_mat=loc_occ,
                            ),
                        )
                    if status_str not in ("Optimal", "Feasible"):
                        if _j_iter == 0:
                            _restore_retro_market_snapshot(loc_items, loc_mat, sweep_retro, loc_occ)
                            pt_w = init_w.copy()
                        else:
                            pt_w = last_good_w
                            pt = last_good_pt
                        break

                    max_dw = float(np.max(np.abs(opt_w - last_good_w))) if len(opt_w) == len(last_good_w) else 1.0
                    prev_w = last_good_w
                    last_good_w = opt_w.copy()
                    pt_w = last_good_w
                    snap, layer_rows, rp_stack = _compute_portfolio_snapshot(
                        loc_items, loc_mat, pt_w, req.total_capital, w_mat_buf=None if use_local_copy else w_mat_buf, collateral_yield_pct=float(req.collateral_yield_pct), management_fee_pct=float(req.management_fee_pct), retro_collateral_credit_pct=float(req.retro_collateral_credit_pct)
                    )
                    last_good_pt = FrontierExplorerPoint(
                        point_index=idx,
                        target_tvar_250_m=pt.target_tvar_250_m,
                        target_budget=pt.target_budget,
                        point_role=pt.point_role,
                        status=status_str,
                        solver=solver_name,
                        metrics=snap,
                        layers=layer_rows,
                        constraints=diags,
                        return_period_contributions=rp_stack,
                        **_shadow_hurdles(diags),
                    )
                    pt = last_good_pt

                    if max_dw < 0.005:
                        break
                    w_reprice = pt_w if _j_iter == 0 else (0.7 * pt_w + 0.3 * prev_w)
                    changed_next = reprice_market_retro(
                        loc_items, loc_mat, w_reprice, req, yelt, occ_mat=loc_occ, recenter_attachments=False
                    )
                    if not changed_next:
                        break
            # The last reprice writes premiums even when the move is too small to solve again.
            # Publish that menu so the stack and the layer rows name the same premium.
            if pt.status in ("Optimal", "Feasible") and retro_market_idxs:
                snap, layer_rows, rp_stack = _compute_portfolio_snapshot(
                    loc_items,
                    loc_mat,
                    pt_w,
                    req.total_capital,
                    w_mat_buf=None if use_local_copy else w_mat_buf,
                    collateral_yield_pct=float(req.collateral_yield_pct),
                    management_fee_pct=float(req.management_fee_pct),
                    retro_collateral_credit_pct=float(req.retro_collateral_credit_pct),
                )
                pt = pt.model_copy(
                    update={
                        "metrics": snap,
                        "layers": layer_rows,
                        "return_period_contributions": rp_stack,
                    }
                )
            stack = RetroHedgePackage(**summarize_point_retro_stack(loc_items, loc_mat, pt_w, yelt, req))
            return idx, pt.model_copy(update={"retro_stack": stack}), pt_w

        n_threads = optimizer_thread_count()
        active_pt_count = sum(1 for pt in frontier_pts if pt.status in ("Optimal", "Feasible"))
        retro_workers = min(n_threads, active_pt_count) if n_threads >= 2 and active_pt_count >= 2 else 1
        if retro_workers > 1:
            def _converge_in_worker(idx: int, pt: FrontierExplorerPoint, init_w: np.ndarray):
                _HIGHS_PARALLEL_WORKER.active = True
                try:
                    return _converge_point_retro(idx, pt, init_w, True, 1)
                finally:
                    _HIGHS_PARALLEL_WORKER.active = False

            with _highs_parallel_worker_pool():
                with ThreadPoolExecutor(max_workers=retro_workers) as pool:
                    futs = [
                        pool.submit(_converge_in_worker, idx, pt, point_weights[idx])
                        for idx, pt in enumerate(frontier_pts)
                    ]
                    for fut in futs:
                        r_idx, r_pt, r_w = fut.result()
                        frontier_pts[r_idx] = r_pt
                        point_weights[r_idx] = r_w
        else:
            for idx, pt in enumerate(frontier_pts):
                r_idx, r_pt, r_w = _converge_point_retro(idx, pt, point_weights[idx], False, None)
                frontier_pts[r_idx] = r_pt
                point_weights[r_idx] = r_w

    in_force_by_pid: dict[str, dict[str, Any]] = {}
    for it in items:
        if it.get("retro_market") or not is_hedge_direction(it.get("direction")):
            continue
        if str(it.get("status") or "") not in IN_FORCE_HEDGE_STATUSES:
            continue
        sh = float(it.get("current_share") or 0.0)
        if sh <= 1e-6:
            continue
        pid = str(it["programme_id"])
        entry = in_force_by_pid.setdefault(
            pid,
            {
                "programme_id": pid,
                "name": str(it.get("programme_name") or pid),
                "structure": str(it.get("layer_structure") or "OCCURRENCE"),
                "status": str(it.get("status") or ""),
                "line_pct": round(sh * 100.0, 2),
                "premium_m": 0.0,
                "expected_recovery_m": 0.0,
            },
        )
        entry["premium_m"] = round(entry["premium_m"] + sh * float(it.get("prem_1x") or 0.0), 4)
        entry["expected_recovery_m"] = round(entry["expected_recovery_m"] + sh * float(it.get("el_1x") or 0.0), 4)
    in_force_hedges_out = [RetroInForceHedge(**v) for v in in_force_by_pid.values()]

    w_mat_buf = None
    mat = None
    del tail_mat, handle
    _trim_memory()

    # Feasible slices run from low swept risk to high, so the stepper walks the curve in order.
    axis_key = sweep_axis.key

    def _frontier_order(point: FrontierExplorerPoint) -> tuple:
        legal_point = point.status in ("Optimal", "Feasible")
        metric = realized_metric(axis_key, point.metrics) if legal_point else float(point.target_budget)
        return (0 if legal_point else 1, metric, float(point.target_budget), float(point.metrics.expected_profit_m))

    order = sorted(range(len(frontier_pts)), key=lambda i: _frontier_order(frontier_pts[i]))
    frontier_pts = [frontier_pts[i].model_copy(update={"point_index": new_i}) for new_i, i in enumerate(order)]
    point_weights = [point_weights[i] for i in order]
    exact_ratio_final_idx = next(
        (p.point_index for p in frontier_pts if p.point_role == "tangency" and p.status in ("Optimal", "Feasible")),
        None,
    )
    anchor_max_idx = next(
        (p.point_index for p in frontier_pts if p.point_role == "anchor_max" and p.status in ("Optimal", "Feasible")),
        None,
    )

    peak_100_idx = _pick_peak_index(frontier_pts, "return_to_tvar_100")
    peak_250_idx = _pick_peak_index(frontier_pts, "return_to_tvar_250")
    peak_1000_idx = _pick_peak_index(frontier_pts, "return_to_tvar_1000")
    peak_sd_idx = _pick_peak_index(frontier_pts, "return_to_std_dev")

    # Only a point that met every set constraint is eligible. There is no fallback onto a breach.
    legal = [p for p in frontier_pts if p.status in ("Optimal", "Feasible")]
    exact_ok = (
        exact_ratio_final_idx is not None
        and frontier_pts[exact_ratio_final_idx].status in ("Optimal", "Feasible")
    )

    if req.objective == "MAX_RETURN_ON_COLLATERAL":
        rec_idx = (
            exact_ratio_final_idx
            if exact_ok
            else (_pick_peak_index(legal, "return_on_collateral_pct") if legal else 0)
        )
    elif req.objective == "MAX_RETURN_ON_TVAR_250":
        rec_idx = _pick_peak_index(legal, "return_to_tvar_250") if legal else 0
    elif req.objective == "MAX_RETURN_ON_TVAR_100":
        rec_idx = _pick_peak_index(legal, "return_to_tvar_100") if legal else 0
    elif req.objective == "MAX_RETURN_ON_TVAR_1000":
        rec_idx = _pick_peak_index(legal, "return_to_tvar_1000") if legal else 0
    elif req.objective == "MIN_TVAR_250" and legal:
        rec_idx = min(legal, key=lambda p: p.metrics.tvar_250_m).point_index
    elif req.objective == "MAX_RISK_ADJUSTED_RETURN" and legal:
        rec_idx = max(
            legal,
            key=lambda p: p.metrics.expected_profit_m - req.risk_aversion_lambda * p.metrics.tvar_250_m,
        ).point_index
    elif req.objective == "MAX_RETURN_ON_STD_DEV":
        rec_idx = _pick_peak_index(legal, "return_to_std_dev") if legal else 0
    elif anchor_max_idx is not None:
        rec_idx = anchor_max_idx
    elif legal:
        rec_idx = max(legal, key=lambda p: p.metrics.expected_profit_m).point_index
    else:
        rec_idx = 0

    resolved_bounds_by_key = {
        it["layer_key"]: bound for it, bound in zip(items, _resolve_item_bounds(layer_req, items))
    }
    deal_stability = compute_deal_stability(
        initial_layers=init_layers,
        frontier_pts=frontier_pts,
        resolved_bounds_by_key=resolved_bounds_by_key,
        recommended_index=rec_idx,
    )

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    explore_input_hashes = {"sim_set": yelt.content_hash, "req": canonical_hash(req.model_dump()), **snapshot_hashes}
    book_ccy, book_fx = optimizer_book_fx(programmes, req, yelt)
    explore_input_hashes.update({"book_currency": book_ccy, **book_fx})
    explore_breadcrumb = [
        BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
        *[
            BreadcrumbStep(
                entity_type="PORTFOLIO_SNAPSHOT",
                entity_id=f"unl-snapshot-{k.split(':', 1)[1]}",
                label=f"UNL Portfolio Snapshot ({k.split(':', 1)[1]})",
                content_hash=h,
            )
            for k, h in sorted(snapshot_hashes.items())
        ],
    ]
    manifest = lineage.record_manifest(
        run_type="FRONTIER_EXPLORER",
        input_hashes=explore_input_hashes,
        parameters={
            "num_points": num_points,
            "granularity": req.granularity,
            "mode": req.mode,
            "objective": req.objective,
            "view": req.view.value,
            "included_statuses": None if req.included_statuses is None else [s.value for s in req.included_statuses],
            "effective_statuses": [s.value for s in included_statuses],
        },
        output_payload={
            "points": len(frontier_pts),
            "recommended_index": rec_idx,
            "peak_return_to_tvar_250_index": peak_250_idx,
            "recommended_profit_m": frontier_pts[rec_idx].metrics.expected_profit_m,
            "recommended_tvar_250_m": frontier_pts[rec_idx].metrics.tvar_250_m,
            "recommended_return_to_tvar_250": frontier_pts[rec_idx].metrics.return_to_tvar_250,
            "deal_stability_counts": {
                "consistent_grow": deal_stability.consistent_grow_count,
                "consistent_shrink": deal_stability.consistent_shrink_count,
                "unstable": deal_stability.unstable_count,
            },
        },
        breadcrumb=explore_breadcrumb,
    )

    return FrontierExplorerResponse(
        currency=book_ccy,
        fx_conversions=book_fx,
        mode=req.mode,
        granularity=req.granularity,
        view=req.view.value,
        included_statuses=included_statuses,
        fund_capital_m=round(req.total_capital, 2),
        compute_ms=compute_ms,
        initial_portfolio=init_snap,
        initial_layers=init_layers,
        recommended_index=rec_idx,
        peak_return_to_tvar_100_index=peak_100_idx,
        peak_return_to_tvar_250_index=peak_250_idx,
        peak_return_to_tvar_1000_index=peak_1000_idx,
        peak_return_to_std_dev_index=peak_sd_idx,
        sweep_axis=sweep_axis,
        frontier=frontier_pts,
        in_force_hedges=in_force_hedges_out,
        deal_stability=deal_stability,
        conflicts=conflicts,
        manifest=manifest,
    )


def compute_optimizer_baseline(
    *,
    req: OptimizerRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
) -> OptimizerBaselineResponse:
    """Compute exact current-portfolio baseline metrics & pass/breach readouts for every configured constraint."""
    t0 = time.perf_counter()
    req, _ = _req_in_book_capital(req, programmes, yelt)
    retro_credit = _retro_credit_fraction(req)
    # Current shares of suggested retro covers are zero, so the live readout does not need those columns.
    layer_req = req.model_copy(update={"granularity": "LAYER", "suggest_retro_from_market": False})
    items, mat, occ_mat = _build_vectors_with_occurrence(
        programmes,
        yelt,
        ind_yelt,
        layer_req,
        all_programmes,
        portfolio_unl_resolver=portfolio_unl_resolver,
        yelt_by_sim_id=yelt_by_sim_id,
    )
    m, n_trials = mat.shape
    if not any(not is_hedge_direction(it["direction"]) for it in items):
        raise ValueError(NO_DEALS_MESSAGE)

    included_statuses = resolve_optimizer_statuses(req.mode, req.included_statuses)
    cur_w = np.array([float(it["current_share"]) for it in items], dtype=np.float64)
    port_loss = _portfolio_loss_vec(mat, cur_w)

    # Collect all return periods: standard set + any requested in roc_constraints / tvar_caps
    rp_set: set[float] = set(BASELINE_ROC_RETURN_PERIODS)
    for rc in req.roc_constraints:
        if rc.return_period is not None:
            rp_set.add(float(rc.return_period))
    for tc in req.tvar_caps:
        rp_set.add(float(tc.return_period))
    all_rps = sorted(rp_set)
    vt_map = _eval_var_tvar_at_rps(port_loss, all_rps)

    total_cap = float(req.total_capital)
    yield_m = total_cap * ((float(req.collateral_yield_pct) - float(req.management_fee_pct)) / 100.0)
    net_income_m = float(sum(cur_w[i] * _item_net_income_1x(items[i]) for i in range(m)))
    expected_profit_m = float(sum(cur_w[i] * float(items[i]["profit_1x"]) for i in range(m)))
    deployed_capital_m_val = _deployed_collateral(items, cur_w, retro_credit)
    gross_prem_m = float(
        sum(cur_w[i] * float(items[i]["prem_1x"]) for i in range(m) if not is_hedge_direction(items[i]["direction"]))
    )
    hedge_prem_m = float(
        sum(cur_w[i] * float(items[i]["prem_1x"]) for i in range(m) if is_hedge_direction(items[i]["direction"]))
    )
    expected_loss_m = float(np.mean(port_loss)) if n_trials > 0 else 0.0
    mean_roc_pct = ((expected_profit_m + yield_m) / total_cap) * 100.0
    roc_on_collateral = return_on_collateral_pct(expected_profit_m, deployed_capital_m_val)
    el_cap_ratio = max(0.0, expected_loss_m) / total_cap
    retro_spend_pct = (hedge_prem_m / gross_prem_m) * 100.0 if gross_prem_m > 1e-9 else 0.0

    def _rp_key(rp: float) -> str:
        return str(int(round(rp))) if abs(rp - round(rp)) < 1e-6 else f"{rp:g}"

    var_by_rp: dict[str, float] = {}
    tvar_by_rp: dict[str, float] = {}
    roc_var_by_rp: dict[str, float] = {}
    roc_tvar_by_rp: dict[str, float] = {}
    for rp in all_rps:
        k = _rp_key(rp)
        v_loss, tv_loss = vt_map[rp]
        var_by_rp[k] = round(v_loss, 4)
        tvar_by_rp[k] = round(tv_loss, 4)
        # Include tail-trial RIP shift (`_return_period_roc_pct`) so baseline matches `/solve` (`H-11.3`).
        roc_var_by_rp[k] = round(
            _return_period_roc_pct(
                net_income=net_income_m,
                yield_m=yield_m,
                loss_rp=v_loss,
                total_capital=total_cap,
                items=items,
                weights=cur_w,
                port_loss=port_loss,
                return_period=rp,
                metric="VAR",
            ),
            2,
        )
        roc_tvar_by_rp[k] = round(
            _return_period_roc_pct(
                net_income=net_income_m,
                yield_m=yield_m,
                loss_rp=tv_loss,
                total_capital=total_cap,
                items=items,
                weights=cur_w,
                port_loss=port_loss,
                return_period=rp,
                metric="TVAR",
            ),
            2,
        )

    # Tail caps read VaR or TVaR of the full-year total, or of the largest event, on the layers in scope.
    cap_values: dict[int, float] = {}
    tvar_by_rp_scope: dict[str, float] = {}
    for idx, tc in enumerate(req.tvar_caps):
        rp = float(tc.return_period)
        if scope_is_whole_book(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key) and tc.basis != "OEP":
            k = _rp_key(rp)
            cap_values[idx] = var_by_rp[k] if tc.measure == "VAR" else tvar_by_rp[k]
            continue
        loss_mat = _loss_matrix_for(tc.basis, mat, occ_mat)
        sub_idxs = _scope_idxs(items, peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
        if sub_idxs and loss_mat.shape[1] > 0:
            pair = _eval_var_tvar_at_rps(_scoped_port_loss(loss_mat, cur_w, sub_idxs), [rp])[rp]
            cap_values[idx] = round(tail_statistic(pair[0], pair[1], tc.measure), 4)
        else:
            cap_values[idx] = 0.0
        if tc.region_peril_key and not tc.peril and not tc.region:
            tvar_by_rp_scope[f"{tc.region_peril_key}::{_rp_key(rp)}"] = cap_values[idx]

    oep_roc: dict[int, float] = {}
    oep_rocs = [rc for rc in req.roc_constraints if rc.basis == "OEP" and rc.metric in ("VAR", "TVAR")]
    if oep_rocs and occ_mat is not None:
        oep_loss_vec = _portfolio_loss_vec(occ_mat, cur_w)
        oep_vt = _eval_var_tvar_at_rps(
            oep_loss_vec,
            sorted({float(rc.return_period or 10.0) for rc in oep_rocs}),
        )
        for idx, rc in enumerate(req.roc_constraints):
            if rc.basis != "OEP" or rc.metric not in ("VAR", "TVAR"):
                continue
            rp = float(rc.return_period or 10.0)
            loss_rp = tail_statistic(oep_vt[rp][0], oep_vt[rp][1], rc.metric)
            oep_roc[idx] = round(
                _return_period_roc_pct(
                    net_income=net_income_m,
                    yield_m=yield_m,
                    loss_rp=loss_rp,
                    total_capital=total_cap,
                    items=items,
                    weights=cur_w,
                    port_loss=oep_loss_vec,
                    return_period=rp,
                    metric=rc.metric,
                ),
                2,
            )

    del mat
    if occ_mat is not None:
        del occ_mat
    _trim_memory()

    # Portfolio limit & concentration metrics on current weights
    limit_by_rp: dict[str, float] = {}
    cedent_limits: dict[str, float] = {}
    total_assumed_limit = 0.0
    agg_limit = 0.0
    occ_limit = 0.0
    max_layer_lim = 0.0
    max_layer_cap = 0.0
    max_layer_label = ""
    active_rols: list[float] = []
    active_adeqs: list[float] = []
    active_sa_rocs: list[float] = []
    active_atts: list[float] = []

    for i, it in enumerate(items):
        w = float(cur_w[i])
        if is_hedge_direction(it["direction"]):
            continue
        cur_lim = w * float(it["limit_1x"])
        cur_cap = w * _item_capital_1x(it)
        total_assumed_limit += cur_lim
        struct = str(it.get("layer_structure") or "OCCURRENCE")
        if struct == "AGGREGATE":
            agg_limit += cur_lim
        elif struct == "OCCURRENCE":
            occ_limit += cur_lim
        for rpk in it["region_perils"]:
            limit_by_rp[rpk] = limit_by_rp.get(rpk, 0.0) + cur_lim
        ced = str(it["cedent_name"])
        cedent_limits[ced] = cedent_limits.get(ced, 0.0) + cur_lim
        if cur_lim > max_layer_lim:
            max_layer_lim = cur_lim
            max_layer_label = f"{it['cedent_name']} · {it['layer_name']}"
        if cur_cap > max_layer_cap:
            max_layer_cap = cur_cap
        if w > 1e-6:
            active_rols.append(float(it.get("rol_pct", 0.0)))
            if it.get("adequacy_multiple") is not None:
                active_adeqs.append(float(it["adequacy_multiple"]))
            active_sa_rocs.append(float(it.get("standalone_roc_pct", 0.0)))
            if it.get("attachment_1x_m") is not None:
                active_atts.append(float(it["attachment_1x_m"]))

    max_ced_name = ""
    max_ced_lim = 0.0
    for ced, lim_val in cedent_limits.items():
        if lim_val > max_ced_lim:
            max_ced_lim = lim_val
            max_ced_name = ced

    max_layer_cap_pct = (max_layer_cap / total_cap) * 100.0 if total_cap > 1e-9 else 0.0
    agg_share_pct = (agg_limit / total_assumed_limit) * 100.0 if total_assumed_limit > 1e-9 else 0.0
    occ_share_pct = (occ_limit / total_assumed_limit) * 100.0 if total_assumed_limit > 1e-9 else 0.0

    # Evaluate every configured constraint against current portfolio
    evals: list[ConstraintBaselineReadout] = []

    def _add_le(key: str, label: str, cur_v: float, tgt_v: float, unit: Literal["$M", "%", "x", "ratio"], detail: str = ""):
        delta = tgt_v - cur_v
        evals.append(
            ConstraintBaselineReadout(
                key=key,
                label=label,
                current_value=round(cur_v, 4),
                target_value=round(tgt_v, 4),
                delta=round(delta, 4),
                unit=unit,
                comparator="<=",
                status="PASS" if delta >= -1e-6 else "BREACH",
                detail=detail,
            )
        )

    def _add_ge(key: str, label: str, cur_v: float, tgt_v: float, unit: Literal["$M", "%", "x", "ratio"], detail: str = ""):
        delta = cur_v - tgt_v
        evals.append(
            ConstraintBaselineReadout(
                key=key,
                label=label,
                current_value=round(cur_v, 4),
                target_value=round(tgt_v, 4),
                delta=round(delta, 4),
                unit=unit,
                comparator=">=",
                status="PASS" if delta >= -1e-6 else "BREACH",
                detail=detail,
            )
        )

    eff_cap = req.effective_max_deployed_capital()
    _add_le("fund_capital", "Deployed Capital <= Fund Capital", deployed_capital_m_val, eff_cap, "$M")
    if req.max_tvar_100_m is not None:
        _add_le("max_tvar_100", "Max 1-in-100 TVaR", tvar_by_rp.get("100", 0.0), float(req.max_tvar_100_m), "$M")
    if req.max_tvar_250_m is not None:
        _add_le("max_tvar_250", "Max 1-in-250 TVaR", tvar_by_rp.get("250", 0.0), float(req.max_tvar_250_m), "$M")

    for idx, rc in enumerate(req.roc_constraints):
        if rc.metric == "EXPECTED":
            _add_ge(f"roc:{idx}", _roc_constraint_label(rc), mean_roc_pct, float(rc.min_roc_pct), "%")
        else:
            rpk = _rp_key(float(rc.return_period or 10.0))
            if rc.basis == "OEP":
                cur_roc = oep_roc.get(idx, 0.0)
            else:
                cur_roc = roc_var_by_rp.get(rpk, 0.0) if rc.metric == "VAR" else roc_tvar_by_rp.get(rpk, 0.0)
            _add_ge(
                f"roc:{idx}",
                _roc_constraint_label(rc),
                cur_roc,
                float(rc.min_roc_pct),
                "%",
                detail=OEP_BASIS_DETAIL if rc.basis == "OEP" else "",
            )

    for idx, tc in enumerate(req.tvar_caps):
        rpk = _rp_key(float(tc.return_period))
        scope = scope_phrase(peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key)
        if tc.measure == "VAR" or tc.basis == "OEP":
            word = "VaR" if tc.measure == "VAR" else "TVaR"
            basis = f"{OEP_BASIS_LABEL} " if tc.basis == "OEP" else ""
            lbl = f"Max 1-in-{rpk} {basis}{word}{scope}"
        else:
            lbl = f"Max 1-in-{rpk} TVaR{scope}"
        _add_le(
            f"tvar:{idx}",
            lbl,
            cap_values.get(idx, 0.0),
            float(tc.max_tvar_m),
            "$M",
            detail=OEP_BASIS_DETAIL if tc.basis == "OEP" else "",
        )

    for idx, cap in enumerate(req.region_peril_caps):
        if cap.peril or cap.region or not cap.region_peril_key:
            cur_lim = 0.0
            for i, it in enumerate(items):
                if is_hedge_direction(it["direction"]):
                    continue
                if layer_in_scope(
                    list(it["region_perils"]),
                    peril=cap.peril,
                    region=cap.region,
                    region_peril_key=cap.region_peril_key,
                ):
                    cur_lim += float(cur_w[i]) * float(it["limit_1x"])
            scope_name = _scope_label(peril=cap.peril, region=cap.region, region_peril_key=cap.region_peril_key) or cap.region_peril_key
            lbl = f"Region-Peril Cap: {scope_name}"
        else:
            cur_lim = limit_by_rp.get(cap.region_peril_key, 0.0)
            lbl = f"Region-Peril Cap: {cap.region_peril_key}"
        _add_le(f"rp_cap:{idx}", lbl, cur_lim, float(cap.max_limit_m), "$M")

    if req.max_el_capital_ratio is not None:
        _add_le("el_cap", "Max EL / Capital Ratio", el_cap_ratio, float(req.max_el_capital_ratio), "ratio")

    if req.max_single_cedent_limit_m is not None:
        _add_le(
            "single_cedent",
            "Max Single Cedent Limit",
            max_ced_lim,
            float(req.max_single_cedent_limit_m),
            "$M",
            detail=f"Largest: {max_ced_name}" if max_ced_name else "",
        )

    if req.max_single_layer_limit_m is not None:
        _add_le(
            "single_layer_limit",
            "Max Single Layer Limit",
            max_layer_lim,
            float(req.max_single_layer_limit_m),
            "$M",
            detail=f"Largest: {max_layer_label}" if max_layer_label else "",
        )

    if req.max_single_layer_capital_pct is not None:
        _add_le(
            "single_layer_capital_pct",
            "Max Single Layer Share of Capital",
            max_layer_cap_pct,
            float(req.max_single_layer_capital_pct),
            "%",
            detail=f"Largest: {max_layer_label}" if max_layer_label else "",
        )

    if req.max_aggregate_share_pct is not None:
        _add_le("max_agg_share", "Max Aggregate Mix (% Limit)", agg_share_pct, float(req.max_aggregate_share_pct), "%")

    if req.max_occurrence_share_pct is not None:
        _add_le("max_occ_share", "Max Occurrence Mix (% Limit)", occ_share_pct, float(req.max_occurrence_share_pct), "%")

    if req.min_layer_rol_pct is not None and active_rols:
        n_below = sum(1 for v in active_rols if v < float(req.min_layer_rol_pct) - 1e-6)
        _add_ge(
            "min_layer_rol",
            "Min Layer ROL",
            min(active_rols),
            float(req.min_layer_rol_pct),
            "%",
            detail=f"{n_below} held layer(s) below" if n_below else "All held layers pass",
        )

    if req.min_layer_adequacy_multiple is not None and active_adeqs:
        n_below = sum(1 for v in active_adeqs if v < float(req.min_layer_adequacy_multiple) - 1e-6)
        _add_ge(
            "min_layer_adequacy",
            "Min Layer Adequacy (ROL/LOL)",
            min(active_adeqs),
            float(req.min_layer_adequacy_multiple),
            "x",
            detail=f"{n_below} held layer(s) below" if n_below else "All held layers pass",
        )

    if req.min_layer_standalone_roc_pct is not None and active_sa_rocs:
        n_below = sum(1 for v in active_sa_rocs if v < float(req.min_layer_standalone_roc_pct) - 1e-6)
        _add_ge(
            "min_layer_standalone_roc",
            "Min Layer Standalone RoC",
            min(active_sa_rocs),
            float(req.min_layer_standalone_roc_pct),
            "%",
            detail=f"{n_below} held layer(s) below" if n_below else "All held layers pass",
        )

    if req.min_attachment_m is not None and active_atts:
        n_below = sum(1 for v in active_atts if v < float(req.min_attachment_m) - 1e-6)
        _add_ge(
            "min_attachment",
            "Min Layer Attachment",
            min(active_atts),
            float(req.min_attachment_m),
            "$M",
            detail=f"{n_below} held layer(s) below" if n_below else "All held layers pass",
        )

    if req.max_attachment_m is not None and active_atts:
        n_above = sum(1 for v in active_atts if v > float(req.max_attachment_m) + 1e-6)
        _add_le(
            "max_attachment",
            "Max Layer Attachment",
            max(active_atts),
            float(req.max_attachment_m),
            "$M",
            detail=f"{n_above} held layer(s) above" if n_above else "All held layers pass",
        )

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    book_ccy, book_fx = optimizer_book_fx(programmes, layer_req, yelt)
    return OptimizerBaselineResponse(
        currency=book_ccy,
        fx_conversions=book_fx,
        mode=req.mode,
        view=req.view.value,
        included_statuses=included_statuses,
        fund_capital_m=round(total_cap, 2),
        deployed_capital_m=round(deployed_capital_m_val, 2),
        gross_premium_m=round(gross_prem_m, 4),
        net_income_m=round(net_income_m, 4),
        expected_loss_m=round(expected_loss_m, 4),
        expected_profit_m=round(expected_profit_m, 4),
        mean_roc_pct=round(mean_roc_pct, 2),
        return_on_collateral_pct=round(roc_on_collateral, 2),
        el_capital_ratio=round(el_cap_ratio, 4),
        var_by_rp=var_by_rp,
        tvar_by_rp=tvar_by_rp,
        roc_var_by_rp=roc_var_by_rp,
        roc_tvar_by_rp=roc_tvar_by_rp,
        tvar_by_region_peril_rp=tvar_by_rp_scope,
        limit_by_region_peril={k: round(v, 4) for k, v in limit_by_rp.items()},
        max_single_cedent_limit_m=round(max_ced_lim, 4),
        max_single_cedent_name=max_ced_name,
        max_single_layer_limit_m=round(max_layer_lim, 4),
        max_single_layer_capital_m=round(max_layer_cap, 4),
        max_single_layer_capital_pct=round(max_layer_cap_pct, 2),
        max_single_layer_label=max_layer_label,
        aggregate_share_pct=round(agg_share_pct, 2),
        occurrence_share_pct=round(occ_share_pct, 2),
        min_active_rol_pct=round(min(active_rols), 2) if active_rols else None,
        min_active_adequacy_multiple=round(min(active_adeqs), 3) if active_adeqs else None,
        min_active_standalone_roc_pct=round(min(active_sa_rocs), 2) if active_sa_rocs else None,
        min_active_attachment_m=round(min(active_atts), 2) if active_atts else None,
        max_active_attachment_m=round(max(active_atts), 2) if active_atts else None,
        retro_spend_pct_gross_prem=round(retro_spend_pct, 2),
        constraint_evaluations=evals,
        compute_ms=compute_ms,
    )
