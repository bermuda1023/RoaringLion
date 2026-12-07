"""Occurrence constraints use the largest event, not the full-year loss.

An unplaced layer does not keep its 100% largest event after the programme line
is restated. An OEP cap the annual tail understates still asks for another solve,
and frontier and explorer legality judge that cap on the occurrence matrix.
A suggested market cover credits its largest-event recovery, not the whole year.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.engine.optimizer import (
    OptimizerRequest,
    RocConstraint,
    TvarCapConstraint,
    _portfolio_constraint_breaches,
    _restore_retro_market_snapshot,
    _restate_placed_book,
    _retro_market_differs_from_snapshot,
    _retro_market_snapshot,
    _solve_max_return_on_collateral_enriched,
    _solve_max_return_on_tvar_enriched,
    _stack_market_retro,
    _tail_caps_exceeded,
    compute_efficient_frontier,
    explore_efficient_frontier,
)
from app.engine.retro_market import _priced_candidates, occurrence_basis_recovery, reprice_market_retro
from app.engine.sim_generator import YeltTable
from app.services.lineage import LineageRegistry


def _yelt(n: int = 20) -> YeltTable:
    return YeltTable(
        sim_set_id="oep",
        name="oep",
        event_catalog_id="oep",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=np.ones(n, dtype=np.float64),
        content_hash="oep",
    )


def _book(annual: np.ndarray, occurrence: np.ndarray) -> tuple[list[dict], np.ndarray, np.ndarray]:
    item = {
        "layer_key": "L1",
        "programme_id": "P1",
        "layer_id": "L1",
        "cedent_name": "Cedent",
        "programme_name": "Programme",
        "layer_name": "Layer",
        "direction": "ASSUMED",
        "status": "QUOTED",
        "region_perils": ["US-FL-WS"],
        "current_share": 1.0,
        "limit_1x": 20.0,
        "prem_1x": 4.0,
        "net_income_1x": 4.0,
        "capital_1x": 16.0,
        "el_1x": float(np.mean(annual)),
        "profit_1x": 3.0,
        "rol_pct": 20.0,
        "standalone_roc_pct": 18.0,
        "layer_structure": "OCCURRENCE",
        "attachment_1x_m": 5.0,
    }
    mat = np.asarray(annual, dtype=np.float32).reshape(1, -1)
    occ = np.asarray(occurrence, dtype=np.float32).reshape(1, -1)
    return [item], mat, occ


def _request(**overrides: object) -> OptimizerRequest:
    payload: dict[str, object] = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "total_capital": 100.0,
        "min_retro_line_share": 0.0,
        "lock_in_force_hedges": False,
        "max_tvar_100_m": None,
        "max_tvar_250_m": None,
    }
    payload.update(overrides)
    return OptimizerRequest(**payload)  # type: ignore[arg-type]


def test_deal_occurrence_drops_unplaced_layers_and_restates_the_held_line():
    # Placed share 0.4 of a 100% largest event of 10. Unplaced share 0 still holds a 100% event of 50.
    placed = SimpleNamespace(
        signed_line=0.4,
        loss_vec=np.array([4.0, 0.0]),
        occ_vec_1x=np.array([10.0, 0.0]),
    )
    unplaced = SimpleNamespace(
        signed_line=0.0,
        loss_vec=np.array([0.0, 0.0]),
        occ_vec_1x=np.array([50.0, 50.0]),
    )
    annual, occurrence = _restate_placed_book([placed, unplaced], 2, 0.4, with_occurrence=True)
    assert annual is not None and occurrence is not None
    # Annual restates the placed loss of 4 by the 0.4 line, back to 10.
    assert annual[0] == pytest.approx(10.0)
    assert annual[1] == pytest.approx(0.0)
    # Occurrence follows that same share and restatement. The unplaced 50 does not remain.
    assert occurrence[0] == pytest.approx(10.0)
    assert occurrence[1] == pytest.approx(0.0)


def test_tail_enrichment_sees_an_oep_cap_the_annual_tail_understates():
    annual = np.ones(20)
    occurrence = np.ones(20)
    occurrence[:4] = 50.0
    items, mat, occ = _book(annual, occurrence)
    req = _request(tvar_caps=[TvarCapConstraint(return_period=5, max_tvar_m=10.0, basis="OEP")])
    weights = np.array([1.0])
    # Full-year TVaR is 1, under the cap. The four largest events are 50.
    assert _tail_caps_exceeded(req, items, mat, weights) is False
    assert _tail_caps_exceeded(req, items, mat, weights, occ_mat=occ) is True


def test_occurrence_caps_are_judged_on_the_occurrence_matrix():
    annual = np.ones(20)
    occurrence = np.ones(20)
    occurrence[:4] = 50.0
    items, mat, occ = _book(annual, occurrence)
    weights = np.array([1.0])
    cap = TvarCapConstraint(return_period=5, max_tvar_m=10.0, basis="OEP", measure="TVAR")
    var_cap = cap.model_copy(update={"measure": "VAR"})
    roc = RocConstraint(metric="TVAR", return_period=5, min_roc_pct=0.0, basis="OEP")
    var_roc = roc.model_copy(update={"metric": "VAR"})

    for row in (cap, var_cap):
        req = _request(tvar_caps=[row])
        quiet = _portfolio_constraint_breaches(req, items, mat, weights)
        loud = _portfolio_constraint_breaches(req, items, mat, weights, occ_mat=occ)
        assert not any(name.startswith("tvar:") for name in quiet)
        assert any(name.startswith("tvar:") for name in loud)

    for row in (roc, var_roc):
        req = _request(roc_constraints=[row])
        quiet = _portfolio_constraint_breaches(req, items, mat, weights)
        loud = _portfolio_constraint_breaches(req, items, mat, weights, occ_mat=occ)
        assert not any(name.startswith("roc:") for name in quiet)
        assert any(name.startswith("roc:") for name in loud)


def test_frontier_and_exact_solves_pass_the_occurrence_matrix(monkeypatch: pytest.MonkeyPatch):
    annual = np.ones(20)
    occurrence = np.ones(20)
    occurrence[0] = 8.0
    items, mat, occ = _book(annual, occurrence)
    req = _request(tvar_caps=[TvarCapConstraint(return_period=5, max_tvar_m=1_000_000.0, basis="OEP")])

    def fake_build(*_args: object, **_kwargs: object):
        return items, mat, occ

    seen_breaches: list[np.ndarray | None] = []
    seen_collateral: list[np.ndarray | None] = []
    seen_tvar: list[np.ndarray | None] = []
    real_breaches = _portfolio_constraint_breaches
    real_collateral = _solve_max_return_on_collateral_enriched
    real_tvar = _solve_max_return_on_tvar_enriched

    def spy_breaches(*args: object, **kwargs: object):
        seen_breaches.append(kwargs.get("occ_mat"))  # type: ignore[arg-type]
        return real_breaches(*args, **kwargs)  # type: ignore[arg-type]

    def spy_collateral(*args: object, **kwargs: object):
        seen_collateral.append(kwargs.get("occ_mat"))  # type: ignore[arg-type]
        return real_collateral(*args, **kwargs)  # type: ignore[arg-type]

    def spy_tvar(*args: object, **kwargs: object):
        seen_tvar.append(kwargs.get("occ_mat"))  # type: ignore[arg-type]
        return real_tvar(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.engine.optimizer._build_vectors_with_occurrence", fake_build)
    monkeypatch.setattr("app.engine.optimizer._portfolio_constraint_breaches", spy_breaches)
    monkeypatch.setattr("app.engine.optimizer._solve_max_return_on_collateral_enriched", spy_collateral)
    monkeypatch.setattr("app.engine.optimizer._solve_max_return_on_tvar_enriched", spy_tvar)

    lineage = LineageRegistry(persist=False)
    yelt = _yelt()
    compute_efficient_frontier(
        req=req,
        programmes=[],
        yelt=yelt,
        ind_yelt=yelt,
        lineage=lineage,
        num_points=2,
    )
    assert seen_breaches
    assert all(passed is occ for passed in seen_breaches)

    seen_breaches.clear()
    explore_efficient_frontier(
        req=req.model_copy(update={"objective": "MAX_RETURN_ON_COLLATERAL"}),
        programmes=[],
        yelt=yelt,
        ind_yelt=yelt,
        lineage=lineage,
        num_points=2,
    )
    assert seen_collateral and all(passed is occ for passed in seen_collateral)
    assert seen_breaches and all(passed is occ for passed in seen_breaches)

    seen_breaches.clear()
    explore_efficient_frontier(
        req=req.model_copy(update={"objective": "MAX_RETURN_ON_TVAR_250"}),
        programmes=[],
        yelt=yelt,
        ind_yelt=yelt,
        lineage=lineage,
        num_points=2,
    )
    assert seen_tvar and all(passed is occ for passed in seen_tvar)
    assert seen_breaches and all(passed is occ for passed in seen_breaches)


def test_market_retro_occurrence_row_uses_the_largest_event_recovery():
    n = 20
    # Year 1 is two equal events. Every other year is a single small event.
    trial_ids = [1, 1, *range(2, n + 1)]
    losses = [20.0, 20.0, *([1.0] * (n - 1))]
    yelt = YeltTable(
        sim_set_id="oep-retro",
        name="oep-retro",
        event_catalog_id="oep-retro",
        num_trials=n,
        currency="USD",
        trial_ids=np.asarray(trial_ids, dtype=np.uint32),
        event_ids=np.arange(len(trial_ids), dtype=np.uint64),
        day_of_year=np.ones(len(trial_ids), dtype=np.uint16),
        rp_ids=np.zeros(len(trial_ids), dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash="oep-retro",
    )
    annual = np.array([40.0, *([1.0] * (n - 1))])
    items, mat, occ = _book(annual, annual)
    req = _request(
        suggest_retro_from_market=True,
        include_retro_agg_xl=False,
        include_retro_cat_xl=True,
        min_retro_rol_pct=0.0,
        max_retro_rol_pct=500.0,
    )
    stacked, stacked_mat, stacked_occ = _stack_market_retro(items, mat, occ, yelt, req)
    covers = [it for it in stacked if it.get("retro_market") and it.get("retro_structure") == "OCCURRENCE"]
    assert covers
    assert stacked_occ is not None
    # The first year pays two occurrence limits. The occurrence row may credit only one.
    year = 0
    found = False
    for it in covers:
        idx = next(i for i, row in enumerate(stacked) if row["layer_key"] == it["layer_key"])
        annual_recovery = -float(stacked_mat[idx, year])
        occurrence_recovery = -float(stacked_occ[idx, year])
        if annual_recovery > occurrence_recovery + 1e-4:
            found = True
            assert occurrence_recovery == pytest.approx(annual_recovery / 2.0, rel=1e-4)
    assert found


def test_flat_annual_cap_still_reprices_when_the_largest_event_recovery_changes():
    # Every year loses 30. Two events, 18 and 12, each clear a 10 xs 10 cover.
    # With no reinstatement the year still pays one limit, so the annual row stays flat at 10.
    # The largest event pays 8, not that whole limit.
    n = 4
    subject = np.full(n, 30.0)
    trial_ids = np.repeat(np.arange(1, n + 1), 2)
    losses = np.tile([18.0, 12.0], n)
    yelt = _yelt(n)
    yelt.trial_ids = trial_ids.astype(np.uint32)
    yelt.event_ids = np.arange(len(trial_ids), dtype=np.uint64)
    yelt.day_of_year = np.ones(len(trial_ids), dtype=np.uint16)
    yelt.rp_ids = np.zeros(len(trial_ids), dtype=np.int32)
    yelt.losses = losses.astype(np.float64)
    req = _request(
        cat_xl_reinstatements=0.0,
        include_retro_agg_xl=False,
        min_retro_rol_pct=0.0,
        max_retro_rol_pct=500.0,
    )
    priced = next(
        it
        for it in _priced_candidates(subject, yelt, req, only=[("OCCURRENCE", 10.0, 10.0)])
        if not it.get("blocked")
    )
    annual_recovery = np.asarray(priced["recovery"], dtype=np.float64)
    largest = occurrence_basis_recovery(annual_recovery, subject, trial_ids, losses, 10.0, 10.0, "OCCURRENCE")
    assert annual_recovery == pytest.approx(10.0)
    assert largest == pytest.approx(8.0)

    cover = dict(priced)
    assumed = {"direction": "ASSUMED", "retro_market": False, "layer_key": "subject"}
    items = [cover, assumed]
    mat = np.vstack([-annual_recovery, subject]).astype(np.float32)
    # The sweep priced this cover as if the year were one event, so it credited the whole limit.
    occ = np.vstack([-np.full(n, 10.0), subject]).astype(np.float32)
    sweep = _retro_market_snapshot(items, mat, occ)
    weights = np.array([0.0, 1.0])

    assert reprice_market_retro(items, mat, weights, req, yelt, occ_mat=occ)
    assert np.asarray(mat[0], dtype=np.float64) == pytest.approx(-10.0)
    assert np.asarray(occ[0], dtype=np.float64) == pytest.approx(-8.0)
    # The annual row matches the sweep. Only the occurrence row asks for another solve.
    assert _retro_market_differs_from_snapshot(items, mat, sweep, occ)

    # A failed re-solve puts both rows back on the sweep subject.
    _restore_retro_market_snapshot(items, mat, sweep, occ)
    assert np.asarray(mat[0], dtype=np.float64) == pytest.approx(-10.0)
    assert np.asarray(occ[0], dtype=np.float64) == pytest.approx(-10.0)
    assert not _retro_market_differs_from_snapshot(items, mat, sweep, occ)
