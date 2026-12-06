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


class LayerDragRow(CamelModel):
    layer_id: str
    layer_name: str
    profit_full: float
    profit_line: float
    in_force_retro_full: float
    in_force_retro_line: float
    retro_exceeds_profit_full: bool
    retro_exceeds_profit_line: bool


class MarginalCase(CamelModel):
    """Portfolio with this deal and the same portfolio without it."""

    without_profit: float
    with_profit: float
    delta_profit: float
    return_improves: bool
    hedge_premium: float
    gross_premium_with: float
    net_premium_with: float
    extra_retro_premium: float
    extra_retro_is_drag: bool
    in_force_retro_share: float
    in_force_retro_exceeds_profit: bool
    ep_deltas: list[EpDeltaPoint]
    with_book: EpPack
    without_book: EpPack


class HorizonMarginal(CamelModel):
    retro_pool: float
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
    solver_basis: str = "AEP"
    solver_note: str
    limitations: list[str]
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
