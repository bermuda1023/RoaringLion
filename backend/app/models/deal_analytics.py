"""Wire models for structuring-page deal analytics and the optimizer tail-basis view."""

from __future__ import annotations

from pydantic import Field

from app.models.common import CamelModel
from app.models.domain import EpDeltaPoint, PortfolioEpPoint, PortfolioEpSlice


class EpPack(CamelModel):
    """One exceedance curve, with the region / peril splits already on the trials."""

    ep_curve: list[PortfolioEpPoint] = []
    ep_by_region: list[PortfolioEpSlice] = []
    ep_by_peril: list[PortfolioEpSlice] = []
    ep_by_region_peril: list[PortfolioEpSlice] = []
    expected_loss: float = 0.0
    premium: float = 0.0
    brokerage: float = 0.0
    expected_rip: float = 0.0
    expected_profit: float = 0.0


class NodeEp(CamelModel):
    node_id: str
    node_label: str
    node_type: str
    kind: str  # SOURCE | FILTER | LAYER
    note: str
    full: EpPack
    line: EpPack


class RetroCoverRow(CamelModel):
    """One open retro layer, and the expected recovery this deal adds to it."""

    layer_id: str
    layer_name: str
    programme_id: str
    programme_name: str
    cost_per_el: float | None = None
    added_el_full: float
    added_el_line: float
    cost_full: float | None = None
    cost_line: float | None = None


class LayerDragRow(CamelModel):
    """This deal's layer against the upcoming retro purchase."""

    layer_id: str
    layer_name: str
    profit_full: float
    profit_line: float
    added_el_full: float
    added_el_line: float
    retro_cost_full: float | None = None
    retro_cost_line: float | None = None
    accretive_full: bool | None = None
    accretive_line: bool | None = None


class RocReading(CamelModel):
    """One return period of portfolio return on one capital basis."""

    return_period: float
    without_capital: float | None = None
    with_capital: float | None = None
    delta_capital: float | None = None
    without_roc_pct: float | None = None
    with_roc_pct: float | None = None
    delta_bps: float | None = None
    marginal_roc_pct: float | None = None
    capital_reducing: bool = False


class RocSeries(CamelModel):
    """RoC across return periods. `tail` is AEP, OEP, or BOOK for collateral."""

    basis: str
    tail: str
    points: list[RocReading]


class PortfolioRoc(CamelModel):
    """Expected profit and the capital that turns it into a return.

    Profit is the portfolio's expected profit, including a saved experience mix
    on the adjusted view. Capital is the tail already on the year-event curve,
    or deployed collateral when a layer limit (or a hedge premium) is stored.
    """

    without_expected_profit: float
    with_expected_profit: float
    delta_expected_profit: float
    without_collateral: float | None = None
    with_collateral: float | None = None
    collateral_available: bool = False
    series: list[RocSeries] = []


class MarginalCase(CamelModel):
    """Portfolio with this deal and the same portfolio without it."""

    without_profit: float
    with_profit: float
    delta_profit: float
    return_improves: bool
    hedge_premium: float
    gross_premium_with: float
    net_premium_with: float
    ep_deltas: list[EpDeltaPoint]
    with_book: EpPack
    without_book: EpPack
    portfolio_roc: PortfolioRoc


class HorizonMarginal(CamelModel):
    outwards_cost_full: float | None = None
    outwards_cost_line: float | None = None
    added_el_full: float = 0.0
    added_el_line: float = 0.0
    accretive_full: bool | None = None
    accretive_line: bool | None = None
    covers: list[RetroCoverRow] = []
    layers: list[LayerDragRow]
    gross_full: MarginalCase
    gross_line: MarginalCase
    net_full: MarginalCase
    net_line: MarginalCase


class ViewAnalytics(CamelModel):
    programme_full: EpPack
    programme_line: EpPack
    nodes: list[NodeEp]
    current: HorizonMarginal
    planned: HorizonMarginal


class DealAnalyticsResponse(CamelModel):
    programme_id: str
    currency: str
    status: str
    written_line: float
    signed_line: float
    estimated_signed_line: float | None = None
    line_basis: str
    line_basis_label: str
    retro_eligible: bool = True
    # Outwards hedges are not covered by in-place UNL retro, so the toggle does not apply.
    retro_eligibility_applies: bool = True
    solver_basis: str = "AEP"
    solver_note: str
    limitations: list[str]
    # True when every layer is missing its loss file. The packs below still
    # carry the empty-table zero; the screen must say unknown, not that zero.
    no_loss_data: bool = False
    views: dict[str, ViewAnalytics]


class TailViewLayer(CamelModel):
    programme_id: str
    layer_id: str
    share: float = Field(ge=0, le=1)


class TailViewRequest(CamelModel):
    """Read the solved shares on occurrence and aggregate tails. Does not re-solve."""

    view: str = "ADJUSTED"
    layers: list[TailViewLayer] = []
    include_in_force_hedges: bool = True


class TailBasisView(CamelModel):
    solver_basis: str = "AEP"
    note: str
    currency: str
    ep_curve: list[PortfolioEpPoint]
    expected_profit: float = 0.0
    expected_loss: float = 0.0
    premium: float = 0.0
