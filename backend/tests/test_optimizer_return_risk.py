"""Tests for Return / Risk ratio metrics, monotone tail-balanced frontier, and Max Return / TVaR objectives."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

BASE_PAYLOAD = {
    "mode": "FORWARD_PLANNING",
    "granularity": "LAYER",
    "objective": "MAX_EXPECTED_PROFIT",
    "view": "ADJUSTED",
    "totalCapital": 160.0,
    "maxDeployedCollateral": 160.0,
    "maxTvar100M": 95.0,
    "maxTvar250M": 115.0,
    "maxElCapitalRatio": 0.35,
    "regionPerilCaps": [{"regionPerilKey": "US-FL-WS", "maxLimitM": 75.0}],
    "tvarCaps": [],
    "layerBounds": [],
    "minLineSizeShare": 0.0,
    "includeRetroIlwCandidate": True,
    "retroIlwLimitM": 25.0,
    "retroIlwTriggerBn": 40.0,
}


def test_frontier_explorer_exposes_return_risk_ratios_and_is_monotone_without_dips():
    r = client.post("/api/optimizer/explore?num_points=12", json=BASE_PAYLOAD)
    assert r.status_code == 200
    body = r.json()
    frontier = body["frontier"]
    assert len(frontier) == 12

    # A zero tail or standard deviation is a ratio of 0, the same rule as the optimizer.
    def _ratio(profit: float, denominator: float) -> float:
        return (profit / denominator) if denominator > 1e-6 else 0.0

    # Check Return / Risk ratio fields on initial portfolio and every frontier point
    for snap in [body["initialPortfolio"], *(p["metrics"] for p in frontier)]:
        assert snap["stdDevM"] > 0
        assert abs(snap["returnToTvar250"] - snap["riskRewardRatio"]) < 1e-4
        assert abs(snap["returnToTvar100"] - _ratio(snap["expectedProfitM"], snap["tvar100M"])) < 1e-3
        assert abs(snap["returnToTvar250"] - _ratio(snap["expectedProfitM"], snap["tvar250M"])) < 1e-3
        assert abs(snap["returnToTvar500"] - _ratio(snap["expectedProfitM"], snap["tvar500M"])) < 1e-3
        assert abs(snap["returnToTvar1000"] - _ratio(snap["expectedProfitM"], snap["tvar1000M"])) < 1e-3
        assert abs(snap["returnToStdDev"] - _ratio(snap["expectedProfitM"], snap["stdDevM"])) < 2e-3

    # Balanced tail scenario selection eliminates non-monotonic TVaR-250 dips:
    # sorted by actual TVaR-250, expected return must be monotonically non-decreasing.
    feasible = [p for p in frontier if p["status"] in ("Optimal", "Feasible")]
    assert len(feasible) >= 10
    by_tvar = sorted(feasible, key=lambda p: (p["metrics"]["tvar250M"], p["metrics"]["expectedProfitM"]))
    for a, b in zip(by_tvar, by_tvar[1:]):
        assert b["metrics"]["expectedProfitM"] >= a["metrics"]["expectedProfitM"] - 0.05
    # Actual TVaR-250 must closely honor the target cap (no large tail-scenario underestimate)
    for p in feasible:
        assert p["metrics"]["tvar250M"] <= p["targetTvar250M"] * 1.06 + 0.5

    # Peak indices point to the maximum-ratio feasible point for each horizon
    for field, metric in [
        ("peakReturnToTvar100Index", "returnToTvar100"),
        ("peakReturnToTvar250Index", "returnToTvar250"),
        ("peakReturnToTvar1000Index", "returnToTvar1000"),
        ("peakReturnToStdDevIndex", "returnToStdDev"),
    ]:
        pk_idx = body[field]
        assert 0 <= pk_idx < len(frontier)
        pk_val = frontier[pk_idx]["metrics"][metric]
        max_val = max(p["metrics"][metric] for p in feasible)
        assert pk_val >= max_val - 1e-3


def test_single_point_solve_max_return_on_tvar_objectives_respect_constraints():
    # Locked in-force hedges recover whatever the assumed lines are, which pins the knee at a
    # near-flat book; free them so the knee search itself is what is tested.
    payload = {**BASE_PAYLOAD, "lockInForceHedges": False}
    base = client.post("/api/optimizer/solve", json=payload)
    assert base.status_code == 200
    base_body = base.json()
    assert base_body["afterReturnToTvar250"] > 0

    for obj, field in [
        ("MAX_RETURN_ON_TVAR_250", "afterReturnToTvar250"),
        ("MAX_RETURN_ON_TVAR_100", "afterReturnToTvar100"),
        ("MAX_RETURN_ON_TVAR_1000", "afterReturnToTvar1000"),
    ]:
        r = client.post("/api/optimizer/solve", json={**payload, "objective": obj})
        assert r.status_code == 200
        body = r.json()
        assert body["objective"] == obj
        assert body["status"] in ("Optimal", "Feasible")
        # Non-degenerate knee portfolio (does not collapse to w=0)
        assert body["afterExpectedProfitM"] > 5.0
        assert body["afterTvar250M"] > 0.0
        # Strictly beats or matches max-expected-profit on its own Return / TVaR horizon
        assert body[field] >= base_body[field] - 1e-3
        # Honors TVaR-250 cap & FL cap constraints
        assert body["afterTvar250M"] <= BASE_PAYLOAD["maxTvar250M"] * 1.02
        fl_limit = sum(
            d["optimalLimitM"]
            for d in body["deals"]
            if d["direction"] == "ASSUMED" and "farmers" in d["programmeId"]
        )
        assert fl_limit <= 75.5

    # Also verify fractional Dinkelbach works with MILP minLineSizeShare + locked layer
    r_milp = client.post(
        "/api/optimizer/solve",
        json={
            **BASE_PAYLOAD,
            "objective": "MAX_RETURN_ON_TVAR_250",
            "minLineSizeShare": 0.15,
            "layerBounds": [
                {"layerKey": "prog-farmers-us-27::lyr-occ-1", "minShare": 0.4, "maxShare": 0.4, "locked": False}
            ],
        },
    )
    assert r_milp.status_code == 200
    milp_body = r_milp.json()
    assert milp_body["status"] in ("Optimal", "Feasible")
    assert "MILP" in milp_body["solver"]
    occ_row = next(d for d in milp_body["deals"] if d["layerKey"] == "prog-farmers-us-27::lyr-occ-1")
    assert abs(occ_row["optimalShare"] - 0.4) < 1e-3


def test_frontier_explorer_ratio_objectives_recommend_peak_point():
    for obj, peak_field, ratio_metric, solve_field in [
        ("MAX_RETURN_ON_TVAR_250", "peakReturnToTvar250Index", "returnToTvar250", "afterReturnToTvar250"),
        ("MAX_RETURN_ON_TVAR_100", "peakReturnToTvar100Index", "returnToTvar100", "afterReturnToTvar100"),
        ("MAX_RETURN_ON_TVAR_1000", "peakReturnToTvar1000Index", "returnToTvar1000", "afterReturnToTvar1000"),
    ]:
        r_solve = client.post("/api/optimizer/solve", json={**BASE_PAYLOAD, "objective": obj})
        assert r_solve.status_code == 200
        solve_body = r_solve.json()
        assert solve_body["manifest"]["parameters"]["objective"] == obj

        r = client.post("/api/optimizer/explore?num_points=8", json={**BASE_PAYLOAD, "objective": obj})
        assert r.status_code == 200
        body = r.json()
        assert body["manifest"]["parameters"]["objective"] == obj
        rec = body["frontier"][body["recommendedIndex"]]
        assert body["recommendedIndex"] == body[peak_field]
        # /explore matches /solve's fractional LP Return / TVaR ratio on all horizons
        assert abs(rec["metrics"][ratio_metric] - solve_body[solve_field]) < 5e-3


def test_frontier_explorer_recommended_point_respects_tight_tvar_caps():
    r_250 = client.post(
        "/api/optimizer/explore?num_points=8",
        json={**BASE_PAYLOAD, "objective": "MAX_RETURN_ON_TVAR_250", "maxTvar250M": 35.0},
    )
    assert r_250.status_code == 200
    b250 = r_250.json()
    rec250 = b250["frontier"][b250["recommendedIndex"]]
    assert rec250["metrics"]["tvar250M"] <= 35.0 * 1.03 + 0.5

    r_100 = client.post(
        "/api/optimizer/explore?num_points=8",
        json={**BASE_PAYLOAD, "objective": "MAX_RETURN_ON_TVAR_100", "maxTvar100M": 35.0},
    )
    assert r_100.status_code == 200
    b100 = r_100.json()
    rec100 = b100["frontier"][b100["recommendedIndex"]]
    assert rec100["metrics"]["tvar100M"] <= 35.0 * 1.03 + 0.5

    r_ra = client.post(
        "/api/optimizer/explore?num_points=8",
        json={**BASE_PAYLOAD, "objective": "MAX_RISK_ADJUSTED_RETURN", "maxTvar250M": 40.0},
    )
    assert r_ra.status_code == 200
    bra = r_ra.json()
    rec_ra = bra["frontier"][bra["recommendedIndex"]]
    assert rec_ra["metrics"]["tvar250M"] <= 40.0 * 1.03 + 0.5


def _legal_points(frontier: list[dict]) -> list[dict]:
    return [p for p in frontier if p["status"] in ("Optimal", "Feasible")]


def test_every_set_constraint_binds_and_a_breach_is_not_optimal():
    """Collateral frontier: a set 1-in-250 row and a set 1-in-500 row are hard limits."""
    cap_250 = 50.0
    cap_500 = 68.0
    r = client.post(
        "/api/optimizer/explore?num_points=8",
        json={
            **BASE_PAYLOAD,
            "objective": "MAX_RETURN_ON_COLLATERAL",
            "maxTvar250M": cap_250,
            "tvarCaps": [{"returnPeriod": 500, "maxTvarM": cap_500, "regionPerilKey": None}],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    frontier = body["frontier"]
    legal = _legal_points(frontier)
    for p in legal:
        assert p["metrics"]["tvar250M"] <= cap_250 + 0.05
        assert p["metrics"]["tvar500M"] <= cap_500 + 0.05
    rec = frontier[body["recommendedIndex"]]
    if legal:
        assert rec["status"] in ("Optimal", "Feasible")
        assert rec["metrics"]["tvar250M"] <= cap_250 + 0.05
        assert rec["metrics"]["tvar500M"] <= cap_500 + 0.05
    else:
        assert all(p["status"] == "Infeasible" for p in frontier)


def test_removed_or_sentinel_tail_row_does_not_invent_a_cap():
    """Omitted fields, null, and the old 1_000_000 sentinel are not caps."""
    from app.engine.optimizer import OptimizerRequest, TvarCapConstraint

    bare = OptimizerRequest()
    assert bare.max_tvar_100_m is None
    assert bare.max_tvar_250_m is None
    assert bare.tvar_caps == []
    assert bare.region_peril_caps == []
    assert bare.roc_constraints == []
    assert bare.max_el_capital_ratio is None
    assert bare.max_single_cedent_limit_m is None

    for raw in (None, 1_000_000):
        parsed = OptimizerRequest(
            max_tvar_100_m=raw,
            max_tvar_250_m=raw,
            tvar_caps=[TvarCapConstraint(return_period=500, max_tvar_m=1_000_000)],
        )
        assert parsed.max_tvar_100_m is None
        assert parsed.max_tvar_250_m is None
        assert parsed.tvar_caps == []

    kept = OptimizerRequest(max_tvar_100_m=150.0, max_tvar_250_m=115.0)
    assert kept.max_tvar_100_m == pytest.approx(150.0)
    assert kept.max_tvar_250_m == pytest.approx(115.0)

    cases = [
        ({"maxTvar100M": 150.0, "maxTvar250M": None}, True),
        ({"maxTvar100M": 150.0, "maxTvar250M": 1_000_000}, True),
        ({"maxTvar100M": None, "maxTvar250M": None}, False),
        ({"maxTvar100M": 1_000_000, "maxTvar250M": 1_000_000}, False),
        ({}, False),
    ]
    for extra, expect100 in cases:
        payload = {
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 250.0,
            "includeRetroIlwCandidate": False,
            "tvarCaps": [],
            **extra,
        }
        r_base = client.post("/api/optimizer/baseline", json=payload)
        assert r_base.status_code == 200, r_base.text
        keys = {e["key"] for e in r_base.json()["constraintEvaluations"]}
        assert ("max_tvar_100" in keys) is expect100
        assert "max_tvar_250" not in keys
        assert all(not str(e["key"]).startswith("tvar:") for e in r_base.json()["constraintEvaluations"])
        assert all(float(e["targetValue"]) < 999_999 for e in r_base.json()["constraintEvaluations"])


def test_null_tail_caps_let_explore_and_frontier_run_without_a_default_cap():
    """An empty 1-in-100 and 1-in-250 row is not a number error and not the old 110 / 135 cap."""
    from app.engine.optimizer import OptimizerRequest, _tail_row_bounds

    payload = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_RETURN_ON_COLLATERAL",
        "view": "ADJUSTED",
        "totalCapital": 160.0,
        "maxDeployedCollateral": 160.0,
        "maxTvar100M": None,
        "maxTvar250M": None,
        "tvarCaps": [],
        "layerBounds": [],
        "minLineSizeShare": 0.0,
        "includeRetroIlwCandidate": False,
    }
    bound_100, bound_250 = _tail_row_bounds(OptimizerRequest.model_validate(payload))
    assert bound_100 > 1_000_000
    assert bound_250 > 1_000_000

    explore = client.post("/api/optimizer/explore?num_points=4", json=payload)
    assert explore.status_code == 200, explore.text
    frontier = client.post("/api/optimizer/frontier?num_points=4", json=payload)
    assert frontier.status_code == 200, frontier.text

    body = explore.json()
    points = body["frontier"]
    assert len(points) == 4
    recommended = points[body["recommendedIndex"]]
    assert recommended["status"] in ("Optimal", "Feasible")
    recommended_names = [c["name"] for c in recommended["constraints"]]
    assert not any("1-in-100" in name for name in recommended_names)
    assert not any("1-in-250" in name for name in recommended_names)
    for point in points:
        for constraint in point["constraints"]:
            assert "1-in-100" not in constraint["name"]
            assert constraint["limitValue"] not in (110.0, 135.0)

    budgets = [float(p["maxTvar250M"]) for p in frontier.json()]
    assert len(budgets) == 4
    assert 110.0 not in budgets
    assert 135.0 not in budgets
    assert max(budgets) < 999_999


def test_impossible_tail_cap_is_infeasible_not_optimal():
    r = client.post(
        "/api/optimizer/solve",
        json={
            **BASE_PAYLOAD,
            "objective": "MAX_RETURN_ON_COLLATERAL",
            "maxTvar250M": 1.0,
            "layerBounds": [
                {
                    "layerKey": "prog-farmers-us-27::lyr-occ-1",
                    "minShare": 1.0,
                    "maxShare": 1.0,
                    "locked": True,
                }
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "Infeasible"
    assert body["status"] not in ("Optimal", "Feasible")


def test_infeasible_reprice_keeps_current_lines_on_the_original_retro_book(monkeypatch):
    """A failed reprice must not price the current lines on the repriced retro book."""
    import app.engine.optimizer as optimizer

    calls = {"n": 0}
    mutated: dict[str, float | str] = {}
    orig_core = optimizer._solve_core
    orig_build = optimizer._build_vectors

    def wrapped_build(*args, **kwargs):
        items, mat = orig_build(*args, **kwargs)
        for it in items:
            if it.get("retro_market"):
                it["current_share"] = 1.0
                break
        return items, mat

    def wrapped_core(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return orig_core(**kwargs)
        return "HiGHS LP", "Infeasible", np.zeros(len(kwargs["items"])), []

    def wrapped_reprice(items, mat, weights, req, yelt, **_ignored):
        for it in items:
            if it.get("retro_market") and float(it["current_share"]) > 0.5:
                mutated["key"] = it["layer_key"]
                mutated["prem"] = float(it["prem_1x"])
                it["prem_1x"] = 999.0
                it["profit_1x"] = -999.0
                return True
        return False

    monkeypatch.setattr(optimizer, "_build_vectors", wrapped_build)
    monkeypatch.setattr(optimizer, "_solve_core", wrapped_core)
    monkeypatch.setattr(optimizer, "reprice_market_retro", wrapped_reprice)

    r = client.post(
        "/api/optimizer/solve",
        json={
            **BASE_PAYLOAD,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "includeRetroCatXl": False,
            "retroMarketCurves": [
                {"structure": "AGGREGATE", "points": [{"lolPct": lol, "rolPct": 1.0} for lol in (5, 15, 30, 50)]},
                {"structure": "OCCURRENCE", "points": [{"lolPct": lol, "rolPct": 1.0} for lol in (5, 15, 30, 50)]},
            ],
            "maxRetroPremiumM": 3.0,
            "maxRetroLayers": 1,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert calls["n"] == 2
    assert mutated["key"]
    assert body["status"] == "Infeasible"
    row = next(d for d in body["deals"] if d["layerKey"] == mutated["key"])
    assert row["optimalShare"] == pytest.approx(row["currentShare"], abs=1e-3)
    assert row["optimalShare"] > 0.5
    assert row["optimalPremiumM"] / row["optimalShare"] == pytest.approx(float(mutated["prem"]), abs=0.05)
    assert row["optimalPremiumM"] < 100.0


def test_frontier_rebuilds_a_tail_miss_before_marking_it_infeasible(monkeypatch):
    """A full-catalogue tail miss on /frontier is rebuilt, not demoted on the first check."""
    import app.engine.optimizer as optimizer

    state = {"solves": 0, "breaches": 0, "missing": 0, "injected_solve": 0}
    orig_solve = optimizer._solve_handle
    orig_missing = optimizer._missing_tail_trials
    orig_euler = optimizer.rle.euler_cotvar

    def wrapped_solve(handle, **kwargs):
        state["solves"] += 1
        return orig_solve(handle, **kwargs)

    def wrapped_euler(loss, rp):
        var, tv, co = orig_euler(loss, rp)
        # Keep the catalogue tail under every frontier budget so this case is only the set row.
        if float(rp) == 250.0:
            return var, 1.0, co
        return var, tv, co

    def wrapped_breach(*args, **kwargs):
        state["breaches"] += 1
        if state["breaches"] == 1:
            state["injected_solve"] = state["solves"]
            return ["max_tvar_250"]
        return []

    def wrapped_missing(mat, tail_idx, opt_w, top_k=1200):
        state["missing"] += 1
        if mat.shape[1] > len(tail_idx):
            extra = np.setdiff1d(np.arange(mat.shape[1]), tail_idx)[:1]
            if len(extra):
                return extra.astype(np.int64)
        return orig_missing(mat, tail_idx, opt_w, top_k=top_k)

    monkeypatch.setattr(optimizer, "_solve_handle", wrapped_solve)
    monkeypatch.setattr(optimizer.rle, "euler_cotvar", wrapped_euler)
    monkeypatch.setattr(optimizer, "_portfolio_constraint_breaches", wrapped_breach)
    monkeypatch.setattr(optimizer, "_missing_tail_trials", wrapped_missing)

    r = client.post("/api/optimizer/frontier?num_points=6", json=BASE_PAYLOAD)
    assert r.status_code == 200, r.text
    pts = r.json()
    assert state["missing"] >= 1
    assert state["solves"] > 6
    idx = state["injected_solve"] - 1
    assert 0 <= idx < len(pts)
    assert pts[idx]["status"] in ("Optimal", "Feasible")


def test_frontier_rebuilds_a_point_over_its_own_budget_without_a_set_tail_row(monkeypatch):
    """An empty 1-in-250 row still rebuilds a point whose catalogue tail exceeds its budget.

    The only cap is that point's frontier budget. After two rebuilds the point is not Optimal.
    """
    import app.engine.optimizer as optimizer

    state = {"solves": 0, "missing": 0, "euler": 0, "missing_at_solve": []}
    orig_solve = optimizer._solve_handle
    orig_euler = optimizer.rle.euler_cotvar

    def wrapped_solve(handle, **kwargs):
        state["solves"] += 1
        return orig_solve(handle, **kwargs)

    def wrapped_euler(loss, rp):
        var, tv, co = orig_euler(loss, rp)
        if float(rp) == 250.0:
            state["euler"] += 1
            # The first reading is the unbounded probe that sets the grid. Later readings
            # are the catalogue tail of a frontier point, forced above every budget.
            if state["euler"] > 1:
                return var, float(tv) + 10_000.0, co
        return var, tv, co

    def wrapped_missing(mat, tail_idx, opt_w, top_k=600):
        state["missing"] += 1
        state["missing_at_solve"].append(state["solves"])
        if mat.shape[1] > len(tail_idx):
            extra = np.setdiff1d(np.arange(mat.shape[1]), tail_idx)[:1]
            if len(extra):
                return extra.astype(np.int64)
        return np.arange(0, dtype=np.int64)

    monkeypatch.setattr(optimizer, "_solve_handle", wrapped_solve)
    monkeypatch.setattr(optimizer.rle, "euler_cotvar", wrapped_euler)
    monkeypatch.setattr(optimizer, "_missing_tail_trials", wrapped_missing)

    payload = {**BASE_PAYLOAD, "maxTvar100M": None, "maxTvar250M": None, "tvarCaps": []}
    r = client.post("/api/optimizer/frontier?num_points=4", json=payload)
    assert r.status_code == 200, r.text
    pts = r.json()
    assert len(pts) == 4
    # The second rebuild round looks for heavy years only after the first round has solved again.
    assert len(set(state["missing_at_solve"])) >= 2
    over = [p for p in pts if p["actualTvar250M"] > p["maxTvar250M"] + 0.05]
    assert over
    assert all(p["status"] not in ("Optimal", "Feasible") for p in over)


def test_frontier_rebuilds_an_interior_budget_under_a_looser_tail_cap(monkeypatch):
    """A grid budget tighter than the set 1-in-250 row is still that point's cap."""
    import app.engine.optimizer as optimizer

    state = {"solves": 0, "euler": 0, "missing_at_solve": []}
    orig_solve = optimizer._solve_handle
    orig_euler = optimizer.rle.euler_cotvar

    def wrapped_solve(handle, **kwargs):
        state["solves"] += 1
        return orig_solve(handle, **kwargs)

    def wrapped_euler(loss, rp):
        var, tv, co = orig_euler(loss, rp)
        if float(rp) == 250.0:
            state["euler"] += 1
            return var, float(tv) + 10_000.0, co
        return var, tv, co

    def wrapped_breach(*args, **kwargs):
        return []

    def wrapped_missing(mat, tail_idx, opt_w, top_k=600):
        state["missing_at_solve"].append(state["solves"])
        if mat.shape[1] > len(tail_idx):
            extra = np.setdiff1d(np.arange(mat.shape[1]), tail_idx)[:1]
            if len(extra):
                return extra.astype(np.int64)
        return np.arange(0, dtype=np.int64)

    monkeypatch.setattr(optimizer, "_solve_handle", wrapped_solve)
    monkeypatch.setattr(optimizer.rle, "euler_cotvar", wrapped_euler)
    monkeypatch.setattr(optimizer, "_portfolio_constraint_breaches", wrapped_breach)
    monkeypatch.setattr(optimizer, "_missing_tail_trials", wrapped_missing)

    r = client.post("/api/optimizer/frontier?num_points=3", json=BASE_PAYLOAD)
    assert r.status_code == 200, r.text
    pts = r.json()
    assert len(set(state["missing_at_solve"])) >= 2
    interior = [p for p in pts if p["maxTvar250M"] < BASE_PAYLOAD["maxTvar250M"] - 1.0]
    assert interior
    assert all(p["actualTvar250M"] > p["maxTvar250M"] + 0.05 for p in interior)
    assert all(p["status"] not in ("Optimal", "Feasible") for p in interior)


def test_efficient_frontier_endpoint_exposes_return_to_tvar_250():
    r = client.post("/api/optimizer/frontier?num_points=6", json=BASE_PAYLOAD)
    assert r.status_code == 200
    pts = r.json()
    assert len(pts) == 6
    for p in pts:
        if p["actualTvar250M"] > 0:
            expected = p["expectedProfitM"] / p["actualTvar250M"]
            assert abs(p["returnToTvar250"] - expected) < 1e-3


def test_explore_with_james_tail_caps_does_not_call_a_breach_optimal():
    """Return on collateral, Cat XL tower, 50% bought line, 1-in-100 $50m and 1-in-250 $70m.

    A legal point stays inside both caps. A point over either cap is not Optimal.
    """
    payload = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_RETURN_ON_COLLATERAL",
        "view": "ADJUSTED",
        "totalCapital": 160.0,
        "maxDeployedCollateral": 160.0,
        "maxTvar100M": 50.0,
        "maxTvar250M": 70.0,
        "suggestRetroFromMarket": True,
        "includeRetroAggXl": False,
        "includeRetroCatXl": True,
        "retroStackLayers": True,
        "minRetroLineShare": 0.5,
        "catXlReinstatements": 1.0,
        "catXlReinstatementPct": 100.0,
        "includeRetroIlwCandidate": False,
        "tvarCaps": [],
        "regionPerilCaps": [],
        "layerBounds": [],
    }
    r = client.post("/api/optimizer/explore?num_points=12", json=payload)
    assert r.status_code == 200, r.text
    frontier = r.json()["frontier"]
    assert len(frontier) == 12
    legal = [p for p in frontier if p["status"] in ("Optimal", "Feasible")]
    for p in frontier:
        over_100 = p["metrics"]["tvar100M"] > 50.05
        over_250 = p["metrics"]["tvar250M"] > 70.05
        if over_100 or over_250:
            assert p["status"] not in ("Optimal", "Feasible")
    for p in legal:
        assert p["metrics"]["tvar100M"] <= 50.05
        assert p["metrics"]["tvar250M"] <= 70.05
    if not legal:
        assert all(p["status"] == "Infeasible" for p in frontier)
