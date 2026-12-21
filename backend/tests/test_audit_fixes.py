"""Small cases for the functional audit fixes. No full catalogue is generated."""

from __future__ import annotations

import numpy as np
import pytest

from app.db.database import get_database_url
from app.engine.ilw import evaluate_ilw_trial_payouts
from app.engine.pricing_link import extract_rollup_layers
from app.engine.pricing_periods_fx import TechnicalPricingRequest, compute_technical_pricing
from app.engine.sim_generator import RP_TO_ID, YeltTable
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
from app.models.enums import (
    ContractDirection,
    IlwTriggerType,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.models.phase1 import ContractFull, IlwPriceRequest, ProgrammeProfile
from app.services.contracts import validate_pricing_links_one_to_one
from app.services.intake_parsers import _to_millions
from app.services.lineage import LineageRegistry
from app.services.rate_change import build_programme_rate_change


def _graph(nodes: list[GraphNodeSpec], edges: list[GraphEdgeSpec]) -> GraphSpec:
    return GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges)


def _deal(graph: GraphSpec, *, signed: float = 1.0, currency: str = "USD") -> ProgrammeDeal:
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
        currency=currency,
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=graph,
        written_line=signed,
        signed_line=signed,
        deposit_premium=0.0,
        limit=0.0,
        rol=0.0,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def _loss(amount: float, key: str = "US-FL-WS") -> DeterministicLossRow:
    return DeterministicLossRow(
        loss_id="l1",
        event_name="Event",
        occurrence_datetime="2027-06-01T12:00:00Z",
        region_peril_key=key,
        ground_up_loss=amount,
    )


def _yelt(values: list[float], keys: list[str]) -> YeltTable:
    losses = np.asarray(values, dtype=np.float64)
    n = len(losses)
    return YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(1, n + 1, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.array([RP_TO_ID[k] for k in keys], dtype=np.int32),
        losses=losses,
        content_hash="t",
    )


def test_inuring_aggregate_matches_the_stochastic_subject():
    """An aggregate fed by the source and minus the occurrence must not see the gross loss."""
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    occ = GraphNodeSpec(
        node_id="occ",
        node_type=NodeType.OCC_XL,
        label="Occ",
        params={"occLimit": 50.0, "occAttachment": 80.0, "placedShare": 1.0, "depositPremium": 0.0, "reinstatements": 1},
    )
    agg = GraphNodeSpec(
        node_id="agg",
        node_type=NodeType.AGG_XL,
        label="Agg",
        params={"aggLimit": 35.0, "aggAttachment": 95.0, "placedShare": 1.0},
    )
    graph = _graph(
        [src, occ, agg],
        [
            GraphEdgeSpec(edge_id="e1", source="src", target="occ", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id="e2", source="src", target="agg", sign=1, weight=1.0),
            GraphEdgeSpec(edge_id="e3", source="occ", target="agg", sign=-1, weight=1.0),
        ],
    )
    deal = _deal(graph)
    det = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id="p", losses=[_loss(140.0)]),
        deal,
        LineageRegistry(persist=False),
    )
    by_id = {row.layer_id: row for row in det.layer_statements}
    assert by_id["occ"].total_ceded_loss == pytest.approx(50.0)
    assert by_id["agg"].total_ceded_loss == pytest.approx(0.0)

    yelt = _yelt([140.0], ["US-FL-WS"])
    resp, _ = evaluate_programme_dag(deal, yelt, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED])
    metrics = {m.node_id: m.el for m in resp.views["UNADJUSTED"]}
    assert metrics["occ"] == pytest.approx(50.0)
    assert metrics["agg"] == pytest.approx(0.0)


def test_quota_share_is_priced_on_the_deterministic_list():
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    qs = GraphNodeSpec(
        node_id="qs",
        node_type=NodeType.QUOTA_SHARE,
        label="QS",
        params={"cessionShare": 0.5, "placedShare": 1.0},
    )
    deal = _deal(_graph([src, qs], [GraphEdgeSpec(edge_id="e1", source="src", target="qs", sign=1, weight=1.0)]))
    det = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id="p", losses=[_loss(100.0)]),
        deal,
        LineageRegistry(persist=False),
    )
    assert det.layer_statements[0].total_ceded_loss == pytest.approx(50.0)
    step = det.layer_statements[0].steps[0]
    # No aggregate cap, so the limit does not run out. -1 matches the occurrence trace.
    assert step.state_before.remaining_agg_limit == pytest.approx(-1.0)
    assert step.state_after.remaining_agg_limit == pytest.approx(-1.0)
    assert step.state_before.exhausted is False
    assert step.state_after.exhausted is False


def test_leap_year_day_matches_the_catalogue_window():
    """1 March and 31 December keep their non-leap day numbers, so a 1–365 window still sees them."""
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    window = GraphNodeSpec(
        node_id="win",
        node_type=NodeType.DATE_WINDOW_FILTER,
        label="June 1",
        params={"startDay": 152, "endDay": 152},
    )
    occ = GraphNodeSpec(
        node_id="occ",
        node_type=NodeType.OCC_XL,
        label="Occ",
        params={"occLimit": 100.0, "occAttachment": 0.0, "placedShare": 1.0, "reinstatements": 1},
    )
    deal = _deal(
        _graph(
            [src, window, occ],
            [
                GraphEdgeSpec(edge_id="e1", source="src", target="win", sign=1, weight=1.0),
                GraphEdgeSpec(edge_id="e2", source="win", target="occ", sign=1, weight=1.0),
            ],
        )
    )

    def dated(loss_id: str, when: str, amount: float) -> DeterministicLossRow:
        return DeterministicLossRow(
            loss_id=loss_id,
            event_name=loss_id,
            occurrence_datetime=when,
            region_peril_key="US-FL-WS",
            ground_up_loss=amount,
        )

    june = evaluate_deterministic_run(
        DeterministicRunRequest(
            programme_id="p",
            losses=[
                dated("leap-june", "2024-06-01T12:00:00Z", 10.0),
                dated("plain-june", "2023-06-01T12:00:00Z", 10.0),
                dated("june-after", "2024-06-02T12:00:00Z", 10.0),
                dated("leap-nye", "2024-12-31T12:00:00Z", 10.0),
            ],
        ),
        deal,
        LineageRegistry(persist=False),
    )
    assert june.layer_statements[0].total_ceded_loss == pytest.approx(20.0)

    window.params = {"startDay": 60, "endDay": 60}
    march = evaluate_deterministic_run(
        DeterministicRunRequest(
            programme_id="p",
            losses=[
                dated("leap-feb", "2024-02-29T12:00:00Z", 10.0),
                dated("leap-mar", "2024-03-01T12:00:00Z", 10.0),
                dated("plain-mar", "2023-03-01T12:00:00Z", 10.0),
            ],
        ),
        deal,
        LineageRegistry(persist=False),
    )
    assert march.layer_statements[0].total_ceded_loss == pytest.approx(20.0)

    window.params = {"startDay": 1, "endDay": 365}
    full_year = evaluate_deterministic_run(
        DeterministicRunRequest(
            programme_id="p",
            losses=[
                dated("leap-feb", "2024-02-29T12:00:00Z", 10.0),
                dated("leap-mar", "2024-03-01T12:00:00Z", 10.0),
                dated("leap-nye", "2024-12-31T12:00:00Z", 10.0),
            ],
        ),
        deal,
        LineageRegistry(persist=False),
    )
    assert full_year.layer_statements[0].total_ceded_loss == pytest.approx(30.0)
    by_event = {step.event_name: step for step in full_year.layer_statements[0].steps}
    assert by_event["leap-mar"].subject_loss == pytest.approx(10.0)
    assert by_event["leap-nye"].ceded_loss == pytest.approx(10.0)


def _rows(*amounts: float) -> list[DeterministicLossRow]:
    rows = []
    for index, amount in enumerate(amounts, start=1):
        rows.append(
            DeterministicLossRow(
                loss_id=f"l{index}",
                event_name=f"Event {index}",
                occurrence_datetime=f"2027-06-{index:02d}T12:00:00Z",
                region_peril_key="US-FL-WS",
                ground_up_loss=amount,
            )
        )
    return rows


def test_shared_line_erodes_the_full_limit_and_a_tower_uses_its_layers():
    """A 50% ILW line is exhausted once, and a cascading tower does not report the ground-up loss as its limit."""
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    ilw = GraphNodeSpec(
        node_id="ilw",
        node_type=NodeType.ILW_OPTION,
        label="ILW",
        params={"trigger": 40.0, "limit": 25.0, "placedShare": 0.5, "triggerType": "BINARY"},
    )
    tower = GraphNodeSpec(
        node_id="tower",
        node_type=NodeType.CASCADING_TOWER,
        label="Tower",
        params={
            "layers": [
                {"occLimit": 10.0, "occAttachment": 0.0, "reinstatements": 0, "placedShare": 1.0},
                {"occLimit": 20.0, "occAttachment": 10.0, "reinstatements": 0, "placedShare": 1.0},
            ]
        },
    )
    qs = GraphNodeSpec(
        node_id="qs",
        node_type=NodeType.QUOTA_SHARE,
        label="QS",
        params={"cessionShare": 1.0, "aggCap": 100.0, "placedShare": 0.5},
    )
    surplus = GraphNodeSpec(
        node_id="surplus",
        node_type=NodeType.SURPLUS_SHARE,
        label="Surplus",
        params={"retentionLine": 25.0, "numLines": 4.0, "placedShare": 1.0},
    )
    deal = _deal(
        _graph(
            [src, ilw, tower, qs, surplus],
            [
                GraphEdgeSpec(edge_id="e1", source="src", target="ilw", sign=1, weight=1.0),
                GraphEdgeSpec(edge_id="e2", source="src", target="tower", sign=1, weight=1.0),
                GraphEdgeSpec(edge_id="e3", source="src", target="qs", sign=1, weight=1.0),
                GraphEdgeSpec(edge_id="e4", source="src", target="surplus", sign=1, weight=1.0),
            ],
        )
    )
    det = evaluate_deterministic_run(
        DeterministicRunRequest(programme_id="p", losses=_rows(15.0, 100.0)),
        deal,
        LineageRegistry(persist=False),
    )
    by_id = {row.layer_id: row for row in det.layer_statements}

    ilw_steps = by_id["ilw"].steps
    assert ilw_steps[0].ceded_loss == pytest.approx(0.0)
    assert ilw_steps[0].state_after.exhausted is False
    assert ilw_steps[1].ceded_loss == pytest.approx(12.5)
    assert ilw_steps[1].state_before.remaining_agg_limit == pytest.approx(25.0)
    assert ilw_steps[1].state_before.exhausted is False
    assert ilw_steps[1].state_after.remaining_agg_limit == pytest.approx(0.0)
    assert ilw_steps[1].state_after.exhausted is True

    tower_steps = by_id["tower"].steps
    assert tower_steps[0].ceded_loss == pytest.approx(15.0)
    assert tower_steps[0].state_before.remaining_agg_limit == pytest.approx(30.0)
    assert tower_steps[0].state_after.remaining_agg_limit == pytest.approx(15.0)
    assert tower_steps[0].state_after.exhausted is False
    assert tower_steps[1].ceded_loss == pytest.approx(15.0)
    assert tower_steps[1].state_before.remaining_agg_limit == pytest.approx(15.0)
    assert tower_steps[1].state_after.remaining_agg_limit == pytest.approx(0.0)
    assert tower_steps[1].state_after.exhausted is True

    qs_steps = by_id["qs"].steps
    assert qs_steps[0].ceded_loss == pytest.approx(7.5)
    assert qs_steps[0].state_before.remaining_agg_limit == pytest.approx(100.0)
    assert qs_steps[0].state_after.remaining_agg_limit == pytest.approx(85.0)
    assert qs_steps[1].ceded_loss == pytest.approx(42.5)
    assert qs_steps[1].state_before.remaining_agg_limit == pytest.approx(85.0)
    assert qs_steps[1].state_after.remaining_agg_limit == pytest.approx(0.0)
    assert qs_steps[1].state_after.exhausted is True

    surplus_steps = by_id["surplus"].steps
    # 4 lines of 25 on a full treaty cedes 80% , capped at 100. $15 cedes 12; $100 cedes 80.
    assert surplus_steps[0].ceded_loss == pytest.approx(12.0)
    assert surplus_steps[0].state_before.remaining_agg_limit == pytest.approx(-1.0)
    assert surplus_steps[1].ceded_loss == pytest.approx(80.0)
    assert surplus_steps[1].state_after.remaining_agg_limit == pytest.approx(-1.0)
    assert surplus_steps[1].state_after.exhausted is False


def test_unknown_region_peril_is_rejected():
    src = GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")
    occ = GraphNodeSpec(
        node_id="occ",
        node_type=NodeType.OCC_XL,
        label="Occ",
        params={"occLimit": 10.0, "occAttachment": 0.0},
    )
    deal = _deal(_graph([src, occ], [GraphEdgeSpec(edge_id="e1", source="src", target="occ", sign=1, weight=1.0)]))
    with pytest.raises(ValueError, match="Unknown region-peril"):
        evaluate_deterministic_run(
            DeterministicRunRequest(programme_id="p", losses=[_loss(10.0, "US-FL-TRI-WS")]),
            deal,
            LineageRegistry(persist=False),
        )


def test_industry_catalogue_must_line_up():
    node = GraphNodeSpec(node_id="ind", node_type=NodeType.INDUSTRY_INDEX_SOURCE, label="Index")
    deal = _deal(_graph([node], []))
    with pytest.raises(ValueError, match="does not line up"):
        evaluate_programme_dag(
            deal,
            _yelt([40.0], ["US-FL-WS"]),
            LineageRegistry(persist=False),
            views=[ViewOfRisk.UNADJUSTED],
            industry_yelt=_yelt([999.0, 1.0], ["US-FL-WS", "US-FL-WS"]),
        )


def test_us_all_wind_keeps_an_explicit_earthquake_code():
    yelt = _yelt([10.0, 80.0], ["US-FL-WS", "US-CA-EQ"])
    req = IlwPriceRequest(
        name="Mixed",
        industry_sim_set_id="t",
        region_perils=["US-ALL-WS", "US-CA-EQ"],
        trigger_type=IlwTriggerType.BINARY,
        trigger_bn=40.0,
        limit_m=25.0,
        rol=0.2,
        direction=ContractDirection.EXTERNAL_RETRO,
    )
    payout, _, _ = evaluate_ilw_trial_payouts(yelt, req)
    assert float(payout.sum()) == pytest.approx(25.0)
    req.region_perils = ["US-ALL-WS", "US-NOT-A-CODE"]
    with pytest.raises(ValueError, match="Unknown region-peril"):
        evaluate_ilw_trial_payouts(yelt, req)


def test_bare_submission_amount_is_dollars():
    assert _to_millions(50_000) == pytest.approx(0.05)
    assert _to_millions("20m") == pytest.approx(20.0)
    assert _to_millions("1.5bn") == pytest.approx(1500.0)


def test_database_url_is_read_when_the_lion_variable_is_unset(monkeypatch):
    monkeypatch.delenv("ROARING_LION_DB_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://db/roaring")
    assert get_database_url() == "postgresql+psycopg://db/roaring"
    monkeypatch.setenv("DATABASE_URL", "postgresql://db/roaring")
    assert get_database_url() == "postgresql+psycopg://db/roaring"
    monkeypatch.setenv("DATABASE_URL", "postgres://db/roaring")
    assert get_database_url() == "postgresql+psycopg://db/roaring"


def test_technical_premium_uses_the_real_expense_denominator():
    priced = compute_technical_pricing(
        TechnicalPricingRequest(
            expected_loss_m=10.0,
            allocated_capital_m=0.0,
            limit_m=100.0,
            target_return_on_capital=0.0,
            brokerage_pct=0.9,
            fronting_and_tax_pct=0.05,
            operating_expense_pct=0.02,
            margin_pct=0.01,
        )
    )
    assert priced.technical_premium_m == pytest.approx(500.0)
    with pytest.raises(ValueError, match="cannot be loaded"):
        compute_technical_pricing(
            TechnicalPricingRequest(
                expected_loss_m=10.0,
                allocated_capital_m=0.0,
                limit_m=100.0,
                brokerage_pct=0.9,
                fronting_and_tax_pct=0.05,
                operating_expense_pct=0.03,
                margin_pct=0.02,
            )
        )


def test_rate_change_refuses_a_mixed_currency_pair():
    def contract(currency: str, programme_id: str, prior: str | None) -> ContractFull:
        return ContractFull(
            programme_id=programme_id,
            prior_contract_id=prior,
            cedent_name="Cedent",
            programme_name=programme_id,
            treaty_year=2027,
            renewal_period="J27",
            office="BDA",
            underwriter="U",
            broker="B",
            status=ProgrammeStatus.BOUND,
            currency=currency,
            sim_set_id="t",
            uplift_set=UpliftSet(uplift_set_id="u", name="u"),
            graph=_graph([], []),
            profile=ProgrammeProfile(),
        )

    change = build_programme_rate_change(
        contract("USD", "now", "then"),
        contract("EUR", "then", None),
        [],
        [],
        {},
        {},
    )
    assert change is not None
    assert change.unavailable_reason
    assert "EUR" in change.unavailable_reason
    assert change.views == {}


def test_missing_placed_share_scales_to_the_signed_line():
    occ = GraphNodeSpec(
        node_id="occ",
        node_type=NodeType.OCC_XL,
        label="Occ",
        params={"occLimit": 100.0, "occAttachment": 0.0, "depositPremium": 10.0},
    )
    deal = _deal(_graph([occ], []), signed=0.5)
    entries = extract_rollup_layers(
        [deal],
        {"p": {"occ": np.array([4.0])}},
        {"p": {"occ": np.array([0.0])}},
    )
    assert len(entries) == 1
    assert float(entries[0].loss_vec.sum()) == pytest.approx(2.0)
    assert entries[0].premium == pytest.approx(5.0)


def test_pricing_output_without_a_layer_is_not_saved_onto_the_first_layer():
    layer = GraphNodeSpec(
        node_id="first",
        node_type=NodeType.OCC_XL,
        label="First",
        params={"occLimit": 10.0, "occAttachment": 0.0, "layerCode": "L1"},
    )
    target = ContractFull(
        programme_id="target",
        cedent_name="Cedent",
        programme_name="Target",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.QUOTED,
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=_graph([layer], []),
        profile=ProgrammeProfile(unique_code="TGT"),
    )
    pricing = GraphNodeSpec(
        node_id="px",
        node_type=NodeType.PRICING_OUTPUT,
        label="Price",
        params={"contractId": "target"},
    )
    with pytest.raises(ValueError, match="not which layer"):
        validate_pricing_links_one_to_one("studio", _graph([pricing], []), [target])
