"""Rollup ownership, a zero placed share, a positive hedge curve, and retro cost per EL."""

from __future__ import annotations

import numpy as np

from app.engine.deal_analytics import build_deal_analytics, tail_basis_view
from app.engine.sim_generator import YeltTable
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import ContractDirection, NodeType, PerilCode, ProgrammeStatus, StructureType, ViewOfRisk


def _yelt(values: list[float]) -> YeltTable:
    losses = np.asarray(values, dtype=np.float64)
    n = len(losses)
    return YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=losses,
        content_hash="t",
    )


def _graph(nodes: list[GraphNodeSpec], edges: list[GraphEdgeSpec]) -> GraphSpec:
    return GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges)


def _deal(
    pid: str,
    *,
    status: ProgrammeStatus,
    direction: ContractDirection,
    graph: GraphSpec,
    structure: StructureType = StructureType.OCC_XL,
    region_perils: list[str] | None = None,
    written: float = 1.0,
    signed: float = 1.0,
    name: str | None = None,
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=name or pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=direction,
        structure=structure,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=graph,
        written_line=written,
        signed_line=signed,
        deposit_premium=0.0,
        limit=0.0,
        rol=0.0,
        collateral_required=0.0,
        region_perils=list(region_perils or []),
        perils=[PerilCode.WS],
    )


def _source() -> GraphNodeSpec:
    return GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss Source", params={})


def _occ(node_id: str, *, premium: float, placed: float, attachment: float = 0.0, written: float = 1.0) -> GraphNodeSpec:
    return GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.OCC_XL,
        label=node_id,
        params={
            "occLimit": 1_000_000.0,
            "occAttachment": attachment,
            "occFranchise": 0.0,
            "reinstatements": 1.0,
            "ripRate": 0.0,
            "depositPremium": premium,
            "placedShare": placed,
            "writtenLine": written,
        },
    )


def _agg(node_id: str, *, premium: float, placed: float) -> GraphNodeSpec:
    return GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.AGG_XL,
        label=node_id,
        params={
            "aggLimit": 1_000_000.0,
            "aggAttachment": 0.0,
            "perEventFranchise": 0.0,
            "depositPremium": premium,
            "placedShare": placed,
            "writtenLine": placed,
        },
    )


def _pricing(node_id: str, source: str, contract_id: str, layer_id: str) -> tuple[GraphNodeSpec, GraphEdgeSpec]:
    node = GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.PRICING_OUTPUT,
        label="Pricing",
        params={"contractId": contract_id, "layerNodeId": layer_id},
    )
    edge = GraphEdgeSpec(edge_id=f"e-{node_id}", source=source, target=node_id)
    return node, edge


def _edge(source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=f"e-{source}-{target}", source=source, target=target)


def _analytics(subject: ProgrammeDeal, book: list[ProgrammeDeal], yelt: YeltTable):
    catalog = {prog.programme_id: prog for prog in book}
    catalog[subject.programme_id] = subject
    return build_deal_analytics(
        subject=subject,
        book=book,
        yelt=yelt,
        industry_yelt=None,
        all_programmes=catalog,
        portfolio_unl_resolver=None,
    )


def _adjusted(body):
    return body.views["ADJUSTED"]


def test_marginal_uses_the_pricing_rollup_not_every_canvas_layer():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    priced, priced_edge = _pricing("px", "kept", "subject", "kept")
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph(
            [_source(), _occ("kept", premium=10.0, placed=1.0), _occ("spare", premium=40.0, placed=1.0), priced],
            [_edge("src", "kept"), _edge("src", "spare"), priced_edge],
        ),
    )
    view = _adjusted(_analytics(subject, [subject], yelt))
    assert view.programme_full.premium == 10.0
    assert view.programme_full.expected_loss == 10.0
    assert view.current.gross_full.with_book.expected_loss == 10.0
    assert view.current.gross_full.without_book.expected_loss == 0.0
    assert len(view.current.layers) == 1


def test_zero_placed_share_drops_premium_with_the_loss():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        signed=0.0,
        graph=_graph([_source(), _occ("lyr", premium=25.0, placed=0.0)], [_edge("src", "lyr")]),
    )
    body = _analytics(subject, [subject], yelt)
    view = _adjusted(body)
    assert view.programme_full.premium == 0.0
    assert view.programme_full.expected_loss == 0.0
    assert view.programme_full.expected_profit == 0.0
    assert view.programme_line.premium == 0.0
    assert view.programme_line.expected_loss == 0.0
    assert any("0%" in line for line in body.limitations)


def test_hedge_curve_keeps_the_recovery_positive():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    subject = _deal(
        "hedge",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.EXTERNAL_RETRO,
        graph=_graph([_source(), _occ("lyr", premium=4.0, placed=1.0)], [_edge("src", "lyr")]),
    )
    view = _adjusted(_analytics(subject, [subject], yelt))
    assert view.programme_full.expected_loss == 10.0
    assert view.programme_full.expected_profit == 6.0
    assert any(point.oep > 0 for point in view.programme_full.ep_curve)
    assert any(point.aep > 0 for point in view.programme_full.ep_curve)
    assert view.current.gross_full.with_book.expected_loss == -10.0


def test_cross_linked_layer_is_counted_once_on_the_bound_hedge():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    priced, priced_edge = _pricing("px", "feeder", "target", "lyr-t")
    hedge = _deal(
        "hedge",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.EXTERNAL_RETRO,
        graph=_graph(
            [_source(), _occ("feeder", premium=5.0, placed=1.0), priced],
            [_edge("src", "feeder"), priced_edge],
        ),
    )
    target = _deal(
        "target",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr-t", premium=5.0, placed=1.0)], [_edge("src", "lyr-t")]),
    )
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph(
            [_source(), _occ("quiet", premium=1.0, placed=1.0, attachment=1_000_000.0)],
            [_edge("src", "quiet")],
        ),
    )
    view = _adjusted(_analytics(subject, [subject, hedge, target], yelt))
    # Gross is the assumed book. The bound hedge sits in the net book once, not also in the quoted target's planned gross.
    assert view.current.gross_full.without_book.expected_loss == 0.0
    assert view.current.net_full.without_book.expected_loss == -10.0
    assert view.planned.gross_full.without_book.expected_loss == 0.0
    assert view.planned.net_full.without_book.expected_loss == -10.0


def test_layer_that_rolls_up_only_through_the_subject_stays_in_the_with_book():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    priced, priced_edge = _pricing("px", "feeder", "target", "lyr-t")
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph(
            [_source(), _occ("feeder", premium=8.0, placed=1.0), priced],
            [_edge("src", "feeder"), priced_edge],
        ),
    )
    target = _deal(
        "target",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr-t", premium=8.0, placed=1.0)], [_edge("src", "lyr-t")]),
    )
    view = _adjusted(_analytics(subject, [subject, target], yelt))
    assert view.current.gross_full.without_book.expected_loss == 0.0
    assert view.current.gross_full.with_book.expected_loss == 10.0
    assert view.programme_full.expected_loss == 10.0
    assert view.programme_full.premium == 8.0


def test_tail_view_counts_a_cross_linked_layer_once_as_the_hedge():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    priced, priced_edge = _pricing("px", "feeder", "target", "lyr-t")
    hedge = _deal(
        "hedge",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.EXTERNAL_RETRO,
        graph=_graph(
            [_source(), _occ("feeder", premium=5.0, placed=1.0), priced],
            [_edge("src", "feeder"), priced_edge],
        ),
    )
    target = _deal(
        "target",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr-t", premium=5.0, placed=1.0)], [_edge("src", "lyr-t")]),
    )
    body = tail_basis_view(
        programmes={"hedge": hedge, "target": target},
        yelt=yelt,
        industry_yelt=None,
        portfolio_unl_resolver=None,
        shares={("target", "lyr-t"): 1.0},
        include_in_force_hedges=False,
        view=ViewOfRisk.ADJUSTED,
    )
    assert body.solver_basis == "AEP"
    assert body.expected_loss == -10.0


def test_open_retro_cost_is_added_el_times_the_layers_own_rate():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr", premium=80.0, placed=1.0)], [_edge("src", "lyr")]),
    )
    retro = _deal(
        "retro",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.AGG_XL,
        graph=_graph([_source(), _agg("agg", premium=30.0, placed=1.0)], [_edge("src", "agg")]),
    )
    view = _adjusted(_analytics(subject, [subject, retro], yelt))
    assert len(view.current.covers) == 1
    cover = view.current.covers[0]
    assert cover.programme_id == "retro"
    assert cover.programme_name == "retro"
    assert cover.layer_id == "agg"
    assert cover.cost_per_el == 3.0
    assert cover.added_el_full == 10.0
    assert cover.added_el_line == 10.0
    assert cover.cost_full == 30.0
    assert cover.cost_line == 30.0
    assert view.current.outwards_cost_full == 30.0
    assert view.current.accretive_full is True
    assert view.planned.outwards_cost_line == 30.0
    assert view.planned.accretive_line is True
    assert view.current.layers[0].retro_cost_full == 30.0
    assert view.current.layers[0].accretive_full is True
    assert view.programme_full.expected_profit == 70.0


def test_open_retro_names_the_contract_its_layer_link_opens():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr", premium=80.0, placed=1.0)], [_edge("src", "lyr")]),
    )
    priced, priced_edge = _pricing("px", "feeder", "home", "lyr-home")
    retro = _deal(
        "retro",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.AGG_XL,
        name="Walked Retro",
        graph=_graph(
            [_source(), _occ("feeder", premium=30.0, placed=1.0), priced],
            [_edge("src", "feeder"), priced_edge],
        ),
    )
    home = _deal(
        "home",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        name="Layer Home",
        graph=_graph([_source(), _agg("lyr-home", premium=30.0, placed=1.0)], [_edge("src", "lyr-home")]),
    )
    view = _adjusted(_analytics(subject, [subject, retro, home], yelt))
    assert len(view.current.covers) == 1
    cover = view.current.covers[0]
    assert cover.layer_id == "lyr-home"
    assert cover.programme_id == "home"
    assert cover.programme_name == "Layer Home"


def test_open_retro_without_a_premium_leaves_the_cost_blank():
    yelt = _yelt([10.0, 10.0, 10.0, 10.0])
    subject = _deal(
        "subject",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        graph=_graph([_source(), _occ("lyr", premium=80.0, placed=1.0)], [_edge("src", "lyr")]),
    )
    retro = _deal(
        "retro",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.AGG_XL,
        graph=_graph([_source(), _agg("agg", premium=0.0, placed=1.0)], [_edge("src", "agg")]),
    )
    view = _adjusted(_analytics(subject, [subject, retro], yelt))
    cover = view.current.covers[0]
    assert cover.added_el_full == 10.0
    assert cover.cost_per_el is None
    assert cover.cost_full is None
    assert cover.cost_line is None
    assert view.current.outwards_cost_full is None
    assert view.current.accretive_full is None
    assert view.current.layers[0].added_el_line == 10.0
    assert view.current.layers[0].retro_cost_line is None
