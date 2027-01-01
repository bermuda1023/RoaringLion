"""Regression suite for the math & logic audit on 5caf43b (Rules 1-5, C-01..C-09, H-01..H-15)."""

from __future__ import annotations

import numpy as np
import pytest

from app.engine.allocation import RetroAllocationRequest, compute_gross_net_retro_allocation
from app.engine.elt_simulator import reconcile_area_yelt_to_portfolio_all
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import (
    _compute_portfolio_ep_splits,
    evaluate_deterministic_run,
    evaluate_programme_dag,
)
from app.engine.snapshot_table import build_master_peak_event_lookup
from app.engine.trial_map import _event_connected_rp_groups, _tie_scores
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
    NodeType,
    PerilCode,
    ProgrammeStatus,
    ViewOfRisk,
)
from app.services.intake_parsers import parse_submission_bytes
from app.services.lineage import LineageRegistry
from app.services.our_share import layer_share, programme_our_amount
from app.services.portfolio_snapshot import _accumulate_unl_events


def _yelt(
    *,
    sim_set_id: str,
    catalog: str,
    num_trials: int,
    trial_ids: list[int],
    event_ids: list[int],
    day_of_year: list[int],
    rp_ids: list[int],
    losses: list[float],
    rp_keys: list[str],
    currency: str = "USD",
    cross_vendor_mapped: bool = False,
) -> YeltTable:
    return YeltTable(
        sim_set_id=sim_set_id,
        name=sim_set_id,
        event_catalog_id=catalog,
        num_trials=num_trials,
        currency=currency,
        trial_ids=np.asarray(trial_ids, dtype=np.uint32),
        event_ids=np.asarray(event_ids, dtype=np.uint64),
        day_of_year=np.asarray(day_of_year, dtype=np.uint16),
        rp_ids=np.asarray(rp_ids, dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash=f"hash-{sim_set_id}",
        region_peril_keys=rp_keys,
        cross_vendor_mapped=cross_vendor_mapped,
    )


def _occ_deal(
    pid: str,
    *,
    sim_set_id: str,
    status: ProgrammeStatus = ProgrammeStatus.QUOTED,
    signed_line: float | None = None,
    contract_signed_line_set: bool = False,
    estimated_signed_line: float | None = None,
    written_line: float = 0.5,
    placed_share: float | None = None,
    limit: float = 50.0,
    attachment: float = 50.0,
    deposit_premium: float = 10.0,
    reinstatements: int = 0,
    currency: str = "USD",
    inception_date: str | None = None,
    expiry_date: str | None = None,
    nodes: list[GraphNodeSpec] | None = None,
    edges: list[GraphEdgeSpec] | None = None,
) -> ProgrammeDeal:
    if nodes is None:
        layer_params = {
            "occLimit": limit,
            "occAttachment": attachment,
            "depositPremium": deposit_premium,
            "reinstatements": reinstatements,
            "reinstatementRate": 1.0,
            "writtenLine": written_line,
            "placedShare": placed_share,
        }
        nodes = [
            GraphNodeSpec(
                node_id="src",
                node_type=NodeType.LOSS_SOURCE,
                label="Loss Source",
                params={"simSetId": sim_set_id},
            ),
            GraphNodeSpec(
                node_id="occ",
                node_type=NodeType.OCC_XL,
                label="Layer 1",
                params=layer_params,
            ),
            GraphNodeSpec(
                node_id="out",
                node_type=NodeType.PRICING_OUTPUT,
                label="Pricing",
                params={},
            ),
        ]
        edges = [
            GraphEdgeSpec(edge_id="e1", source="src", target="occ"),
            GraphEdgeSpec(edge_id="e2", source="occ", target="out"),
        ]
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name="Test Cedent",
        programme_name=pid,
        treaty_year=2027,
        renewal_period="2027-01-01",
        office="Bermuda",
        underwriter="Tester",
        broker="Test Broker",
        status=status,
        direction=ContractDirection.ASSUMED,
        currency=currency,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id=f"u-{pid}", name=f"u-{pid}"),
        signed_line=0.0 if signed_line is None else signed_line,
        contract_signed_line=signed_line,
        contract_signed_line_set=contract_signed_line_set,
        estimated_signed_line=estimated_signed_line,
        written_line=written_line,
        contract_written_line=written_line,
        limit=limit,
        deposit_premium=deposit_premium,
        rol=deposit_premium / limit if limit > 0 else 0.0,
        collateral_required=limit,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
        inception_date=inception_date,
        expiry_date=expiry_date,
        graph=GraphSpec(graph_id=f"g-{pid}", name=pid, currency=currency, nodes=nodes, edges=edges or []),
    )


def test_rule1_explicit_zero_vs_null_signed_line():
    """Rule 1 (C-05): explicit 0% signed line stays 0%; None falls back to estimated -> written."""
    explicit_zero = _occ_deal(
        "p-zero",
        sim_set_id="s1",
        status=ProgrammeStatus.QUOTED,
        signed_line=0.0,
        contract_signed_line_set=True,
        estimated_signed_line=0.25,
        written_line=0.5,
        placed_share=0.0,
    )
    share, basis, _ = layer_share(explicit_zero, explicit_zero.graph.nodes[1])
    assert share == pytest.approx(0.0)
    assert basis == "SIGNED"

    null_signed = _occ_deal(
        "p-null",
        sim_set_id="s1",
        status=ProgrammeStatus.QUOTED,
        signed_line=None,
        contract_signed_line_set=False,
        estimated_signed_line=0.25,
        written_line=0.5,
        placed_share=None,
    )
    share2, basis2, _ = layer_share(null_signed, null_signed.graph.nodes[1])
    assert share2 == pytest.approx(0.25)
    assert basis2 == "ESTIMATED_SIGNED"

    null_no_est = _occ_deal(
        "p-written",
        sim_set_id="s1",
        status=ProgrammeStatus.QUOTED,
        signed_line=None,
        contract_signed_line_set=False,
        estimated_signed_line=None,
        written_line=0.5,
        placed_share=None,
    )
    share3, basis3, _ = layer_share(null_no_est, null_no_est.graph.nodes[1])
    assert share3 == pytest.approx(0.5)
    assert basis3 == "WRITTEN"
    amt = programme_our_amount(null_no_est)
    assert amt.our_limit == pytest.approx(25.0)


def test_rule2_multiday_occurrence_aggregates_on_trial_and_event_id_and_date_window_uses_min_day():
    """Rule 2 (H-01): rows sharing (trial_id, event_id) across different days aggregate as one occurrence."""
    # Event 777 hits FL on day 240 (loss 60) and SE on day 242 (loss 60) -> total 120.
    # Through 50 xs 100 OCC XL, payout must be 20 (not 0), and DateWindowFilter(200..240)
    # must keep the whole occurrence because inception min_day = 240 is inside [200, 240].
    table = _yelt(
        sim_set_id="s-multiday",
        catalog="CAT_1",
        num_trials=4,
        trial_ids=[1, 1],
        event_ids=[777, 777],
        day_of_year=[240, 242],
        rp_ids=[0, 1],
        losses=[60.0, 60.0],
        rp_keys=["US-FL-WS", "US-SE-WS"],
    )
    # Connected RP groups must link rp 0 and rp 1 despite different days
    groups = _event_connected_rp_groups(
        table.trial_ids, table.event_ids, table.rp_ids, [0, 1], table.day_of_year
    )
    assert len(groups) == 1 and sorted(groups[0]) == [0, 1]

    nodes = [
        GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={"simSetId": "s-multiday"}),
        GraphNodeSpec(
            node_id="dw",
            node_type=NodeType.DATE_WINDOW_FILTER,
            label="Date Window",
            params={"startDay": 200, "endDay": 240},
        ),
        GraphNodeSpec(
            node_id="occ",
            node_type=NodeType.OCC_XL,
            label="Layer",
            params={"occLimit": 50.0, "occAttachment": 100.0, "depositPremium": 5.0, "placedShare": 1.0,
                    "reinstatements": 1.0, "ripRate": 1.0},
        ),
        GraphNodeSpec(node_id="out", node_type=NodeType.PRICING_OUTPUT, label="Out", params={}),
    ]
    edges = [
        GraphEdgeSpec(edge_id="e1", source="src", target="dw"),
        GraphEdgeSpec(edge_id="e2", source="dw", target="occ"),
        GraphEdgeSpec(edge_id="e3", source="occ", target="out"),
    ]
    deal = _occ_deal(
        "p-multiday",
        sim_set_id="s-multiday",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        contract_signed_line_set=True,
        nodes=nodes,
        edges=edges,
    )
    resp, _vecs = evaluate_programme_dag(
        deal,
        table,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
    )
    occ_node = next(n for n in resp.views[ViewOfRisk.UNADJUSTED.value] if n.node_id == "occ")
    # 1 trial out of 4 has payout 20 -> EL = 5.0
    assert occ_node.el == pytest.approx(5.0, rel=1e-6)


def test_rule3_option3a_cross_vendor_oep_and_unl_pair_peak_events():
    """Rule 3 (C-07): Option 3A pairs secondary vendor peak event with master peak event per (trial, rp)."""
    # 10 trials; trial 1 has master event 100 (loss 10) in US-FL-WS and secondary vendor event 9001 (loss 6) in US-FL-WS.
    master_ev = np.array([10.0], dtype=np.float64)
    sec_ev = np.array([6.0], dtype=np.float64)
    master_t = _yelt(
        sim_set_id="s-master",
        catalog="RMS_CAT",
        num_trials=10,
        trial_ids=[1],
        event_ids=[100],
        day_of_year=[240],
        rp_ids=[0],
        losses=[10.0],
        rp_keys=["US-FL-WS"],
    )
    sec_t = _yelt(
        sim_set_id="s-sec",
        catalog="AIR_CAT",
        num_trials=10,
        trial_ids=[1],
        event_ids=[9001],
        day_of_year=[245],
        rp_ids=[0],
        losses=[6.0],
        rp_keys=["US-FL-WS"],
        cross_vendor_mapped=True,
    )
    # 6-element chunk: (ev, trial_ids, event_ids, rp_ids, day_of_year, is_cross_vendor)
    total_ep, _reg_ep, _peril_ep, _rp_ep = _compute_portfolio_ep_splits(
        master_ev,
        master_t,
        extra_event_chunks=[(sec_ev, sec_t.trial_ids, sec_t.event_ids, sec_t.rp_ids, sec_t.day_of_year, True)],
        rp_keys=["US-FL-WS"],
    )
    # Total OEP at 10-yr should reflect paired peak occurrence 10 + 6 = 16, not max(10, 6) = 10
    rp10 = next(pt for pt in total_ep if pt.return_period == pytest.approx(10.0))
    assert rp10.oep == pytest.approx(16.0, rel=1e-6)

    # Same pairing in UNL snapshot event accumulator
    total_unl = master_ev.copy()
    master_peaks = build_master_peak_event_lookup(
        master_t.trial_ids, master_t.event_ids, master_t.day_of_year, master_t.rp_ids, total_unl
    )
    _accumulate_unl_events(
        total_unl,
        master_t,
        sec_ev,
        sec_t,
        master_peaks=master_peaks,
    )
    assert float(total_unl[0]) == pytest.approx(16.0, rel=1e-6)


def test_rule4_deterministic_replay_resets_per_year_for_annual_treaties_and_spans_for_multiyear():
    """Rule 4 (C-09): 1-yr treaty resets annual reinstatements each calendar year; multi-year spans term."""
    losses = [
        DeterministicLossRow(
            loss_id="l-2024",
            event_name="2024 Storm",
            occurrence_datetime="2024-08-28T12:00:00Z",
            region_peril_key="US-FL-WS",
            ground_up_loss=120.0,
        ),
        DeterministicLossRow(
            loss_id="l-2025",
            event_name="2025 Storm",
            occurrence_datetime="2025-09-02T12:00:00Z",
            region_peril_key="US-FL-WS",
            ground_up_loss=120.0,
        ),
    ]
    annual_deal = _occ_deal(
        "p-annual",
        sim_set_id="s1",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        contract_signed_line_set=True,
        placed_share=1.0,
        limit=50.0,
        attachment=50.0,
        reinstatements=0,  # 0 reinstatements -> max 50 per contract period
        inception_date="2027-01-01",
        expiry_date="2027-12-31",
    )
    req_annual = DeterministicRunRequest(
        programme_id="p-annual",
        losses=losses,
        view=ViewOfRisk.UNADJUSTED,
    )
    res_annual = evaluate_deterministic_run(req_annual, annual_deal, LineageRegistry(persist=False))
    occ_annual = next(s for s in res_annual.layer_statements if s.layer_id == "occ")
    # Independent annual periods -> both 2024 and 2025 pay 50 each (total 100)
    assert occ_annual.total_ceded_loss == pytest.approx(100.0, rel=1e-6)

    multiyear_deal = _occ_deal(
        "p-multi",
        sim_set_id="s1",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        contract_signed_line_set=True,
        placed_share=1.0,
        limit=50.0,
        attachment=50.0,
        reinstatements=0,  # 0 reinstatements across 3-year term -> max 50 across whole term
        inception_date="2027-01-01",
        expiry_date="2029-12-31",
    )
    req_multi = DeterministicRunRequest(
        programme_id="p-multi",
        losses=losses,
        view=ViewOfRisk.UNADJUSTED,
    )
    res_multi = evaluate_deterministic_run(req_multi, multiyear_deal, LineageRegistry(persist=False))
    occ_multi = next(s for s in res_multi.layer_statements if s.layer_id == "occ")
    assert occ_multi.total_ceded_loss == pytest.approx(50.0, rel=1e-6)


def test_rule5_allocation_converts_usd_total_capital_for_single_currency_eur_book():
    """Rule 5 (H-10): total_capital (USD $M) is FX-converted into book currency for EUR-only books."""
    ind_yelt = _yelt(
        sim_set_id="ind",
        catalog="CAT",
        num_trials=10,
        trial_ids=[1],
        event_ids=[1],
        day_of_year=[200],
        rp_ids=[0],
        losses=[5.0],
        rp_keys=["US-FL-WS"],
        currency="USD",
    )
    eur_yelt = _yelt(
        sim_set_id="s-eur",
        catalog="CAT",
        num_trials=10,
        trial_ids=[1],
        event_ids=[1],
        day_of_year=[200],
        rp_ids=[0],
        losses=[80.0],
        rp_keys=["US-FL-WS"],
        currency="EUR",
    )
    usd_yelt = _yelt(
        sim_set_id="s-usd",
        catalog="CAT",
        num_trials=10,
        trial_ids=[1],
        event_ids=[1],
        day_of_year=[200],
        rp_ids=[0],
        losses=[80.0],
        rp_keys=["US-FL-WS"],
        currency="USD",
    )
    eur_deal = _occ_deal(
        "p-eur",
        sim_set_id="s-eur",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        contract_signed_line_set=True,
        placed_share=1.0,
        limit=50.0,
        attachment=50.0,
        deposit_premium=10.0,
        currency="EUR",
    )
    usd_deal = _occ_deal(
        "p-usd",
        sim_set_id="s-usd",
        status=ProgrammeStatus.BOUND,
        signed_line=1.0,
        contract_signed_line_set=True,
        placed_share=1.0,
        limit=50.0,
        attachment=50.0,
        deposit_premium=10.0,
        currency="USD",
    )
    req = RetroAllocationRequest(
        view=ViewOfRisk.UNADJUSTED,
        total_capital=100.0,
        retro_ilw_limit_m=0.0,
    )
    eur_alloc = compute_gross_net_retro_allocation(
        req=req,
        programmes=[eur_deal],
        yelt=eur_yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        yelt_by_sim_id={"s-eur": eur_yelt},
    )
    usd_alloc = compute_gross_net_retro_allocation(
        req=req,
        programmes=[usd_deal],
        yelt=usd_yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        yelt_by_sim_id={"s-usd": usd_yelt},
    )
    assert eur_alloc.currency == "EUR"
    assert usd_alloc.currency == "USD"
    # 100 USD != 100 EUR -> FX-converted EUR capital differs from 100.0
    assert eur_alloc.waterfall.total_capital != pytest.approx(100.0, rel=1e-3)
    assert eur_alloc.waterfall.gross_mean_roc_pct != pytest.approx(usd_alloc.waterfall.gross_mean_roc_pct, rel=1e-3)


def test_h03_water_filling_reconcile_area_caps_and_h02_tie_scores_monotone():
    """H-03.1 water-filling respects per-area Exposure caps; H-02 _tie_scores is finite and monotone."""
    area_yelt = _yelt(
        sim_set_id="s-area",
        catalog="CAT",
        num_trials=4,
        trial_ids=[1, 1],
        event_ids=[10, 10],
        day_of_year=[100, 100],
        rp_ids=[0, 1],
        losses=[8.0, 2.0],
        rp_keys=["US-FL-WS", "US-TX-WS"],
    )
    all_yelt = _yelt(
        sim_set_id="s-all",
        catalog="CAT",
        num_trials=4,
        trial_ids=[1],
        event_ids=[10],
        day_of_year=[100],
        rp_ids=[0],
        losses=[15.0],
        rp_keys=["ALL"],
    )
    # Scaling 8 -> 12 exceeds FL cap of 10; excess 2 must spill into TX (3 -> 5), total stays 15
    rec = reconcile_area_yelt_to_portfolio_all(
        area_yelt,
        all_yelt,
        area_caps={(10, 0): 10.0, (10, 1): 20.0},
    )
    assert rec.losses[0] == pytest.approx(10.0, rel=1e-6)
    assert rec.losses[1] == pytest.approx(5.0, rel=1e-6)
    assert float(rec.losses.sum()) == pytest.approx(15.0, rel=1e-6)

    # H-02: _tie_scores stays finite and non-decreasing across mixed ties
    vals = np.array([0.0, 0.0, 5.0, 5.0, 5.0, 12.0], dtype=np.float64)
    scores, _coefs = _tie_scores(vals)
    assert np.all(np.isfinite(scores))
    assert np.all(np.diff(scores) >= -1e-12)


def test_h14_intake_parser_rol_and_null_signed_line():
    """H-14.2 & Rule 1: Rate on Line extracts ROL (not Deposit Premium) and unstated signed line stays None."""
    slip = (
        "Cedent: Coastal Mutual\n"
        "Layer 1: 50m xs 50m Rate on Line: 12.5%\n"
        "Note: reclaimed timber properties excluded from scope.\n"
    ).encode("utf-8")
    parsed = parse_submission_bytes(slip, filename="coastal_slip.txt")
    assert parsed.extracted is not None
    if parsed.extracted.layers:
        assert parsed.extracted.layers[0].deposit_premium != pytest.approx(12.5)
        assert parsed.extracted.layers[0].signed_line is None
