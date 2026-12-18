"""Batch 1 of the mathematical audit: surplus, drop-down, OEP netting, pro-rata ILW, combination, Euler."""

from __future__ import annotations

import json

import numpy as np
import pytest
import roaring_lion_engine as rle

from app.engine.ilw import evaluate_ilw_trial_payouts
from app.engine.pricing_link import cascade_participation
from app.engine.sim_generator import RP_TO_ID, REGION_PERILS, YeltTable
from app.engine.slice_runner import evaluate_deterministic_run, evaluate_programme_dag
from app.models.domain import (
    DeterministicLossRow,
    DeterministicRunRequest,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftSet,
)
from app.models.enums import ContractDirection, IlwTriggerType, NodeType, PerilCode, ProgrammeStatus, StructureType, ViewOfRisk
from app.models.phase1 import IlwPriceRequest
from app.services.lineage import LineageRegistry


def _deal(nodes: list[GraphNodeSpec], edges: list[GraphEdgeSpec]) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id="p",
        cedent_name="Cedent",
        programme_name="Programme",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        structure=StructureType.OCC_XL,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=0.0,
        limit=0.0,
        rol=0.0,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _yelt(
    losses: list[float],
    *,
    trials: list[int] | None = None,
    events: list[int] | None = None,
    days: list[int] | None = None,
    keys: list[str] | None = None,
    num_trials: int | None = None,
    content_hash: str = "batch1",
) -> YeltTable:
    n = len(losses)
    return YeltTable(
        sim_set_id=content_hash,
        name=content_hash,
        event_catalog_id=content_hash,
        num_trials=num_trials if num_trials is not None else (max(trials) if trials else n),
        currency="USD",
        trial_ids=np.asarray(trials or list(range(1, n + 1)), dtype=np.uint32),
        event_ids=np.asarray(events or list(range(1, n + 1)), dtype=np.uint64),
        day_of_year=np.asarray(days or [1] * n, dtype=np.uint16),
        rp_ids=np.asarray([RP_TO_ID[k] for k in (keys or ["US-FL-WS"] * n)], dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash=content_hash,
    )


def _loss(amount: float, day: int) -> DeterministicLossRow:
    return DeterministicLossRow(
        loss_id=f"l{day}",
        event_name=f"Event {day}",
        occurrence_datetime=f"2027-06-{day:02d}T12:00:00Z",
        region_peril_key="US-FL-WS",
        ground_up_loss=amount,
    )


def test_surplus_share_cedes_a_proportion_of_the_whole_loss():
    """4 lines of 25 on a 125 sum insured cedes 80%, capped at 100, times the placed share."""
    trials = np.array([1, 1, 1, 2, 3], dtype=np.uint32)
    losses = np.array([15.0, 100.0, 200.0, 40.0, 15.0], dtype=np.float64)
    params = json.dumps({
        "retention_line": 25.0,
        "num_lines": 4.0,
        "placed_share": 1.0,
        "subject_sum_insured": 125.0,
    })
    events, annual, _ = rle.eval_surplus_share_yelt(trials, losses, 3, params)
    assert list(np.round(events, 6)) == [12.0, 80.0, 100.0, 32.0, 12.0]
    assert annual[0] == pytest.approx(192.0)

    half = json.dumps({
        "retention_line": 25.0,
        "num_lines": 4.0,
        "placed_share": 0.5,
        "subject_sum_insured": 50.0,
    })
    events, _, _ = rle.eval_surplus_share_yelt(np.array([1], dtype=np.uint32), np.array([40.0]), 1, half)
    # theta = min(4/5, (50-25)/50) = 0.5, payout = min(100, 20) * 0.5 = 10
    assert events[0] == pytest.approx(10.0)

    below = json.dumps({
        "retention_line": 25.0,
        "num_lines": 4.0,
        "placed_share": 1.0,
        "subject_sum_insured": 20.0,
    })
    events, _, _ = rle.eval_surplus_share_yelt(np.array([1], dtype=np.uint32), np.array([40.0]), 1, below)
    assert events[0] == pytest.approx(0.0)
    idle = json.dumps({"retention_line": 0.0, "num_lines": 4.0, "placed_share": 1.0, "subject_sum_insured": 0.0})
    events, _, _ = rle.eval_surplus_share_yelt(np.array([1], dtype=np.uint32), np.array([40.0]), 1, idle)
    assert events[0] == pytest.approx(0.0)


def test_cascading_tower_keeps_the_corridor_then_drops_down():
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    tower = GraphNodeSpec(
        node_id="tower",
        node_type=NodeType.CASCADING_TOWER,
        label="Tower",
        params={
            "layers": [
                {"occLimit": 10.0, "occAttachment": 10.0, "reinstatements": 0, "placedShare": 1.0},
                {"occLimit": 10.0, "occAttachment": 30.0, "reinstatements": 0, "placedShare": 1.0},
            ]
        },
    )
    deal = _deal(
        [src, tower],
        [GraphEdgeSpec(edge_id="e", source="src", target="tower", sign=1, weight=1.0)],
    )
    det = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id="p", losses=[_loss(25.0, 1), _loss(25.0, 2)]),
        deal,
        LineageRegistry(persist=False),
    )
    steps = det.layer_statements[0].steps
    # Event 1 stays inside the $20–$30m corridor. Event 2 drops the upper layer by the $10m already used.
    assert steps[0].ceded_loss == pytest.approx(10.0)
    assert steps[1].ceded_loss == pytest.approx(5.0)

    franchise = GraphNodeSpec(
        node_id="tower",
        node_type=NodeType.CASCADING_TOWER,
        label="Franchise",
        params={
            "layers": [
                {"occLimit": 10.0, "occAttachment": 10.0, "occFranchise": 30.0, "reinstatements": 0, "placedShare": 1.0},
            ]
        },
    )
    deal = _deal(
        [src, franchise],
        [GraphEdgeSpec(edge_id="e", source="src", target="tower", sign=1, weight=1.0)],
    )
    det = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id="p", losses=[_loss(25.0, 1), _loss(40.0, 2)]),
        deal,
        LineageRegistry(persist=False),
    )
    steps = det.layer_statements[0].steps
    assert steps[0].ceded_loss == pytest.approx(0.0)
    assert steps[1].ceded_loss == pytest.approx(10.0)


def test_cascading_tranches_keep_their_own_placed_shares():
    node = GraphNodeSpec(
        node_id="tower",
        node_type=NodeType.CASCADING_TOWER,
        label="Tower",
        params={
            "layers": [
                {"occLimit": 20.0, "depositPremium": 3.0, "placedShare": 0.0},
                {"occLimit": 20.0, "depositPremium": 2.0, "placedShare": 0.5},
            ]
        },
    )
    share, prem_100, prem_placed, lim_100, lim_placed = cascade_participation(node, 1.0)
    assert share == pytest.approx(0.25)
    assert (prem_100, prem_placed, lim_100, lim_placed) == pytest.approx((5.0, 1.0, 40.0, 10.0))

    blank = GraphNodeSpec(
        node_id="tower",
        node_type=NodeType.CASCADING_TOWER,
        label="Tower",
        params={"layers": [{"occLimit": 10.0, "depositPremium": 1.0}, {"occLimit": 10.0, "depositPremium": 1.0}]},
    )
    share, _, prem_placed, _, lim_placed = cascade_participation(blank, 0.4)
    assert share == pytest.approx(0.4)
    assert prem_placed == pytest.approx(0.8)
    assert lim_placed == pytest.approx(8.0)


def test_portfolio_oep_nets_a_retro_hedge_on_the_same_event():
    events = np.array([10.0, 8.0, -6.0, 5.0], dtype=np.float64)
    trials = np.ones(4, dtype=np.uint32)
    event_ids = np.array([7, 7, 7, 8], dtype=np.uint64)
    rp_ids = np.array(
        [RP_TO_ID["US-FL-WS"], RP_TO_ID["US-TX-WS"], RP_TO_ID["US-FL-WS"], RP_TO_ID["US-FL-WS"]],
        dtype=np.int32,
    )
    raw = json.loads(
        rle.portfolio_ep_splits(events, trials, event_ids, rp_ids, 1, [1.0], list(REGION_PERILS))
    )
    point = raw["curve"][0]
    assert point["oep"] == pytest.approx(12.0)
    assert point["aep"] == pytest.approx(17.0)
    assert point["oep"] <= point["aep"] + 1e-9
    florida = next(row for row in raw["by_region_peril"] if row["key"] == "US-FL-WS")
    assert florida["ep_points"][0]["oep"] == pytest.approx(5.0)
    assert florida["ep_points"][0]["aep"] == pytest.approx(9.0)
    assert florida["ep_points"][0]["oep"] <= florida["ep_points"][0]["aep"] + 1e-9


def test_pro_rata_ilw_erodes_the_limit_across_events_in_one_year():
    yelt = _yelt(
        [8.0, 6.0],
        trials=[1, 1],
        events=[2, 1],
        days=[200, 10],
        num_trials=1,
        content_hash="batch1-ilw",
    )
    req = IlwPriceRequest(
        trigger_type=IlwTriggerType.PRO_RATA,
        trigger_bn=0.0,
        exhaustion_bn=10.0,
        limit_m=10.0,
        region_perils=["US-FL-WS"],
    )
    payout, attach, exhaust = evaluate_ilw_trial_payouts(yelt, req)
    # Chronological recoveries are 6 then 4. A single-event maximum would have paid 8.
    assert payout[0] == pytest.approx(10.0)
    assert attach == pytest.approx(100.0)
    assert exhaust == pytest.approx(100.0)

    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    ilw = GraphNodeSpec(
        node_id="ilw",
        node_type=NodeType.ILW_OPTION,
        label="ILW",
        params={
            "trigger": 0.0,
            "exhaustion": 10.0,
            "limit": 10.0,
            "triggerType": "PRO_RATA",
            "placedShare": 1.0,
            "depositPremium": 0.0,
        },
    )
    deal = _deal([src, ilw], [GraphEdgeSpec(edge_id="e", source="src", target="ilw", sign=1, weight=1.0)])
    _, vecs = evaluate_programme_dag(deal, yelt, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED])
    events = np.asarray(vecs["events"]["UNADJUSTED"]["ilw"])
    # Stored second, but it happens first, so it takes 6 and leaves 4 for the later event.
    assert events[1] == pytest.approx(6.0)
    assert events[0] == pytest.approx(4.0)
    assert vecs["annual"]["UNADJUSTED"]["ilw"][0] == pytest.approx(10.0)


def test_combination_lets_a_gain_on_one_event_offset_a_loss_on_another():
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    first = GraphNodeSpec(
        node_id="first",
        node_type=NodeType.EVENT_ORDER_FILTER,
        label="First",
        params={"minOrder": 1, "maxOrder": 1},
    )
    second = GraphNodeSpec(
        node_id="second",
        node_type=NodeType.EVENT_ORDER_FILTER,
        label="Second",
        params={"minOrder": 2},
    )
    combo = GraphNodeSpec(node_id="combo", node_type=NodeType.COMBINATION, label="Net")
    deal = _deal(
        [src, first, second, combo],
        [
            GraphEdgeSpec(edge_id="a", source="src", target="first", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id="b", source="src", target="second", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id="c", source="first", target="combo", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id="d", source="second", target="combo", sign=-1, weight=1.0),
        ],
    )
    yelt = _yelt([10.0, 3.0], trials=[1, 1], events=[1, 2], days=[10, 20], num_trials=1, content_hash="batch1-combo")
    _, vecs = evaluate_programme_dag(deal, yelt, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED])
    events = np.asarray(vecs["events"]["UNADJUSTED"]["combo"])
    assert events[0] == pytest.approx(10.0)
    assert events[1] == pytest.approx(-3.0)
    assert vecs["annual"]["UNADJUSTED"]["combo"][0] == pytest.approx(7.0)


def test_euler_cotvar_splits_a_tied_quantile_and_adds_up():
    matrix = np.array(
        [
            [6.0, 4.0, 2.0, 0.0],
            [4.0, 6.0, 8.0, 0.0],
        ],
        dtype=np.float64,
    )
    var, tvar, co = rle.euler_cotvar(matrix, 2.0)
    assert var == pytest.approx(10.0)
    assert tvar == pytest.approx(10.0)
    assert co[0] == pytest.approx(4.0)
    assert co[1] == pytest.approx(6.0)
    assert float(np.sum(co)) == pytest.approx(tvar)

    capped = np.array([8.0, 8.0, 8.0, 1.0, 0.0], dtype=np.float64)
    same = np.vstack([capped, capped])
    _, tvar, co = rle.euler_cotvar(same, 2.5)
    assert co[0] == pytest.approx(co[1])
    assert float(np.sum(co)) == pytest.approx(tvar)
    flipped = np.vstack([capped[::-1], capped[::-1]])
    _, tvar_flipped, co_flipped = rle.euler_cotvar(flipped, 2.5)
    assert co_flipped[0] == pytest.approx(co[0])
    assert tvar_flipped == pytest.approx(tvar)
