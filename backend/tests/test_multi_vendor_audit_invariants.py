"""Regression tests for multi-vendor, multi-LOSS_SOURCE, book-grouping, and non-linear blend invariants."""

from __future__ import annotations

from fastapi.testclient import TestClient
import numpy as np
import pytest

from app.engine.experience_blend import (
    economics_expected_loss,
    peril_el_from_events,
    region_peril_contributions,
)
from app.engine.pareto_burn import ExtraModelBlendEntry, LayerPerilElFitItem
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_programme_dag
from app.engine.trial_map import BOOK_TRIALS, map_cross_vendor_to_master, map_to_book_view
from app.engine.uplift_frequency import thin_losses_for_rules
from app.main import SIM_STORE, app
from app.models.domain import (
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import ContractDirection, NodeType, PerilCode, ProgrammeStatus, ViewOfRisk
from app.services.lineage import LineageRegistry
from app.services.vendor_yelts import collect_ticked_runs, ensure_merged_yelt_id


def _make_yelt(
    sim_set_id: str,
    *,
    num_trials: int,
    trial_ids: list[int],
    event_ids: list[int],
    rp_ids: list[int],
    losses: list[float],
    region_peril_keys: list[str] | None = None,
    group_losses: dict[str, np.ndarray] | None = None,
    peril_vendor_map: dict[str, str] | None = None,
) -> YeltTable:
    n = len(losses)
    return YeltTable(
        sim_set_id=sim_set_id,
        name=sim_set_id,
        event_catalog_id="TEST_CAT",
        num_trials=num_trials,
        currency="USD",
        trial_ids=np.asarray(trial_ids, dtype=np.uint32),
        event_ids=np.asarray(event_ids, dtype=np.uint64),
        day_of_year=np.full(n, 200, dtype=np.uint16),
        rp_ids=np.asarray(rp_ids, dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash=f"hash-{sim_set_id}",
        region_peril_keys=region_peril_keys,
        group_losses=group_losses,
        peril_vendor_map=peril_vendor_map,
    )


def test_book_views_preserve_group_losses_and_peril_vendor_map():
    src = _make_yelt(
        "sim-test-10k-grouped",
        num_trials=10,
        trial_ids=[1, 2, 3, 4, 5],
        event_ids=[101, 102, 103, 104, 105],
        rp_ids=[0, 0, 1, 1, 0],
        losses=[10.0, 20.0, 30.0, 40.0, 50.0],
        group_losses={
            "PERSONAL": np.array([10.0, 20.0, 0.0, 0.0, 15.0], dtype=np.float64),
            "COMMERCIAL": np.array([0.0, 0.0, 30.0, 40.0, 35.0], dtype=np.float64),
        },
        peril_vendor_map={"WS": "RMS", "EQ": "AIR"},
    )
    book_rep = map_to_book_view(src, book_trials=100)
    assert book_rep.group_losses is not None
    assert set(book_rep.group_losses.keys()) == {"PERSONAL", "COMMERCIAL"}
    assert book_rep.peril_vendor_map == {"WS": "RMS", "EQ": "AIR"}
    # Mean AAL per group is preserved across 10 -> 100 expansion
    assert float(book_rep.group_losses["PERSONAL"].sum()) / 100.0 == pytest.approx(4.5)
    assert float(book_rep.group_losses["COMMERCIAL"].sum()) / 100.0 == pytest.approx(10.5)

    master = _make_yelt(
        "sim-test-master-100",
        num_trials=100,
        trial_ids=list(range(1, 101)),
        event_ids=list(range(1001, 1101)),
        rp_ids=[0] * 100,
        losses=[float(i % 7) for i in range(100)],
    )
    book_xv = map_cross_vendor_to_master(src, master, book_trials=100, same_vendor=False)
    assert book_xv.group_losses is not None
    assert set(book_xv.group_losses.keys()) == {"PERSONAL", "COMMERCIAL"}
    assert book_xv.peril_vendor_map == {"WS": "RMS", "EQ": "AIR"}
    assert float(book_xv.group_losses["PERSONAL"].sum()) / 100.0 == pytest.approx(4.5)
    assert float(book_xv.group_losses["COMMERCIAL"].sum()) / 100.0 == pytest.approx(10.5)
    # Sum of group streams equals total loss row-by-row
    np.testing.assert_allclose(
        book_xv.group_losses["PERSONAL"] + book_xv.group_losses["COMMERCIAL"],
        book_xv.losses,
    )


def test_multi_loss_source_nodes_do_not_double_count():
    t_pers = _make_yelt(
        "sim-unit-pers-4",
        num_trials=4,
        trial_ids=[1, 2, 3, 4],
        event_ids=[11, 12, 13, 14],
        rp_ids=[0, 0, 0, 0],
        losses=[20.0, 20.0, 20.0, 20.0],
    )
    t_comm = _make_yelt(
        "sim-unit-comm-4",
        num_trials=4,
        trial_ids=[1, 2, 3, 4],
        event_ids=[11, 12, 13, 14],
        rp_ids=[0, 0, 0, 0],
        losses=[30.0, 30.0, 30.0, 30.0],
    )
    SIM_STORE.remember_yelt(t_pers)
    SIM_STORE.remember_yelt(t_comm)

    graph = GraphSpec(
        graph_id="g-multi-src",
        name="Multi Source Test",
        nodes=[
            GraphNodeSpec(
                node_id="src-pers",
                node_type=NodeType.LOSS_SOURCE,
                label="Personal Source",
                params={"selectedJobIds": ["sim-unit-pers-4"], "simSetId": "sim-unit-pers-4", "vendor": "RMS"},
            ),
            GraphNodeSpec(
                node_id="src-comm",
                node_type=NodeType.LOSS_SOURCE,
                label="Commercial Source",
                params={"selectedJobIds": ["sim-unit-comm-4"], "simSetId": "sim-unit-comm-4", "vendor": "RMS"},
            ),
            GraphNodeSpec(
                node_id="lyr-pers",
                node_type=NodeType.OCC_XL,
                label="Personal Layer",
                params={
                    "occAttachment": 0.0,
                    "occLimit": 100.0,
                    "reinstatements": 1,
                    "placedShare": 1.0,
                    "depositPremium": 5.0,
                },
            ),
            GraphNodeSpec(
                node_id="lyr-comm",
                node_type=NodeType.OCC_XL,
                label="Commercial Layer",
                params={
                    "occAttachment": 0.0,
                    "occLimit": 100.0,
                    "reinstatements": 1,
                    "placedShare": 1.0,
                    "depositPremium": 5.0,
                },
            ),
        ],
        edges=[
            GraphEdgeSpec(edge_id="e1", source="src-pers", target="lyr-pers"),
            GraphEdgeSpec(edge_id="e2", source="src-comm", target="lyr-comm"),
        ],
    )
    dummy_prog = ProgrammeDeal(
        programme_id="prog-multi-src-test",
        cedent_name="Test Cedent",
        programme_name="Multi Source",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="Broker A",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        limit=100.0,
        deposit_premium=10.0,
        rol=0.10,
        written_line=1.0,
        signed_line=1.0,
        collateral_required=90.0,
        sim_set_id="sim-unit-pers-4",
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
        uplift_set=UpliftSet(uplift_set_id="u-empty", name="Empty", rules=[]),
        graph=graph,
    )
    sel = collect_ticked_runs(dummy_prog)
    assert sel.has_explicit
    merged_id = ensure_merged_yelt_id(SIM_STORE, "RMS", sel.runs_by_vendor["RMS"])
    merged_yelt = SIM_STORE.get_yelt(merged_id)

    prog_eval = dummy_prog.model_copy(update={"sim_set_id": merged_id})
    resp, _ = evaluate_programme_dag(prog_eval, merged_yelt, LineageRegistry(persist=False))
    by_id = {n.node_id: n.el for n in resp.views[ViewOfRisk.UNADJUSTED]}
    # Each layer receives strictly its own upstream LOSS_SOURCE (20.0 and 30.0), never 50.0 on both!
    assert by_id["lyr-pers"] == pytest.approx(20.0)
    assert by_id["lyr-comm"] == pytest.approx(30.0)


def test_nonlinear_composite_rollup_baseline_eliminates_agg_xl_residual_drift():
    # Counterexample: AGG_XL $10M xs $10M where AIR WS alone = $0 EL, RMS EQ alone = $0 EL,
    # combined composite model_el = $6.0M ($3.0M WS + $3.0M EQ), and user sets 100% Burn ($1.0M WS + $0.5M EQ = $1.5M).
    fits = [
        LayerPerilElFitItem(
            layer_id="L-AGG",
            peril="WS",
            primary_vendor="AIR",
            cat_model_el_100_m=0.0,
            rollup_baseline_el_100_m=3.0,
            hist_burn_el_100_m=1.0,
            cat_model_weight=0.0,
            hist_burn_weight=1.0,
            pareto_weight=0.0,
        ),
        LayerPerilElFitItem(
            layer_id="L-AGG",
            peril="EQ",
            primary_vendor="AIR",
            cat_model_el_100_m=None,
            rollup_baseline_el_100_m=3.0,
            hist_burn_el_100_m=0.5,
            cat_model_weight=0.0,
            hist_burn_weight=1.0,
            pareto_weight=0.0,
            extra_models=[
                ExtraModelBlendEntry(vendor="RMS", cat_model_el_100_m=0.0, cat_model_weight=0.0),
            ],
        ),
    ]
    blended = economics_expected_loss("prog-agg", "L-AGG", 6.0, 1.0, fits=fits, active_vendor="AIR")
    assert blended == pytest.approx(1.5)


def test_custom_rp_keys_are_not_mislabeled_as_florida_wind():
    custom_keys = ["US-CA-EQ"]
    events = np.array([12.0, 8.0], dtype=np.float64)
    rp_ids = np.array([0, 0], dtype=np.int32)

    total_el, by_peril = peril_el_from_events(events, rp_ids, num_trials=2, share=1.0, rp_keys=custom_keys)
    assert total_el == pytest.approx(10.0)
    assert by_peril == {"EQ": 10.0}

    contribs = region_peril_contributions(events, rp_ids, num_trials=2, rp_keys=custom_keys)
    assert contribs == [("US-CA-EQ", 10.0, 1.0)]

    fl_rule = [UpliftRule(region_peril_key="US-FL-WS", calibration_source="PARETO", frequency_factor=0.1)]
    ca_rule = [UpliftRule(region_peril_key="US-CA-EQ", calibration_source="PARETO", frequency_factor=0.5)]
    eids = np.arange(1, 101, dtype=np.uint64)
    losses = np.ones(100, dtype=np.float64)
    rps = np.zeros(100, dtype=np.int32)

    # US-FL-WS rule must not thin rp_id=0 when rp_keys=["US-CA-EQ"]
    untouched = thin_losses_for_rules(losses, eids, rps, fl_rule, rp_keys=custom_keys)
    assert float(untouched.sum()) == pytest.approx(100.0)

    thinned = thin_losses_for_rules(losses, eids, rps, ca_rule, rp_keys=custom_keys)
    assert 30.0 <= float(thinned.sum()) <= 70.0


def test_draft_evaluate_accepts_unsaved_graph_without_mutating_stored_contract():
    client = TestClient(app)
    contracts = client.get("/api/contracts").json()
    assert contracts
    target = next(
        c
        for c in contracts
        if any(n["nodeType"] == "LOSS_SOURCE" for n in c["graph"]["nodes"])
        and not any(n["nodeType"] in ("PORTFOLIO_ROLLUP", "INDUSTRY_INDEX_SOURCE") for n in c["graph"]["nodes"])
    )
    pid = target["programmeId"]
    saved_version = target["version"]

    # Build an unsaved draft graph with an empty explicit LOSS_SOURCE selection -> should evaluate to $0 EL
    draft_graph = dict(target["graph"])
    draft_nodes = []
    for n in draft_graph["nodes"]:
        nc = dict(n)
        if nc["nodeType"] == "LOSS_SOURCE":
            nc["params"] = {**(nc.get("params") or {}), "selectedJobIds": []}
        draft_nodes.append(nc)
    draft_graph["nodes"] = draft_nodes

    eval_res = client.post(f"/api/programmes/{pid}/evaluate", json={"graph": draft_graph})
    assert eval_res.status_code == 200, eval_res.text
    for node_metric in eval_res.json()["views"]["ADJUSTED"]:
        assert node_metric["el"] == pytest.approx(0.0)

    # Stored contract remains untouched
    after = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)
    assert after["version"] == saved_version
