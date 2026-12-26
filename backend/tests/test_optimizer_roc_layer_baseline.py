"""Tests for Return-on-Capital constraints, layer-level & cat-portfolio constraints, and live baseline readouts."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_baseline_endpoint_matches_solver_before_metrics_and_evaluates_constraints():
    payload = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 250.0,
        "maxTvar100M": 150.0,
        "maxTvar250M": 190.0,
        "maxElCapitalRatio": 0.35,
        "maxSingleCedentLimitM": 40.0,
        "maxSingleLayerLimitM": 20.0,
        "maxSingleLayerCapitalPct": 12.0,
        "maxAggregateSharePct": 30.0,
        "minLayerRolPct": 10.0,
        "rocConstraints": [
            {"metric": "VAR", "returnPeriod": 10, "minRocPct": 0.0},
            {"metric": "TVAR", "returnPeriod": 20, "minRocPct": -10.0},
            {"metric": "EXPECTED", "minRocPct": 5.0},
        ],
        "regionPerilCaps": [{"regionPerilKey": "US-FL-WS", "maxLimitM": 60.0}],
        "tvarCaps": [{"returnPeriod": 500, "maxTvarM": 220.0, "regionPerilKey": None}],
        "includeRetroIlwCandidate": False,
    }

    r_base = client.post("/api/optimizer/baseline", json=payload)
    assert r_base.status_code == 200, r_base.text
    base = r_base.json()

    r_solve = client.post(
        "/api/optimizer/solve",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 250.0,
            "maxTvar100M": 150.0,
            "maxTvar250M": 190.0,
            "includeRetroIlwCandidate": False,
        },
    )
    assert r_solve.status_code == 200, r_solve.text
    solve = r_solve.json()

    # Exact parity with solver's current-portfolio metrics
    assert base["meanRocPct"] == pytest.approx(solve["beforeMeanRocPct"], abs=0.05)
    assert base["tvarByRp"]["100"] == pytest.approx(solve["beforeTvar100M"], abs=0.05)
    assert base["tvarByRp"]["250"] == pytest.approx(solve["beforeTvar250M"], abs=0.05)
    assert base["deployedCapitalM"] == pytest.approx(solve["beforeDeployedCapitalM"], abs=0.05)

    # All standard return periods populated for VaR/TVaR and RoC
    for rp in ("5", "10", "20", "25", "50", "100", "200", "250", "500", "1000"):
        assert rp in base["varByRp"]
        assert rp in base["tvarByRp"]
        assert rp in base["rocVarByRp"]
        assert rp in base["rocTvarByRp"]
        # TVaR >= VaR => TVaR RoC <= VaR RoC
        assert base["tvarByRp"][rp] >= base["varByRp"][rp] - 1e-4
        assert base["rocTvarByRp"][rp] <= base["rocVarByRp"][rp] + 0.05

    # Constraint evaluations cover every configured constraint with exact pass/breach and delta sign
    by_key = {e["key"]: e for e in base["constraintEvaluations"]}
    for expected_key in (
        "fund_capital",
        "max_tvar_100",
        "max_tvar_250",
        "roc:0",
        "roc:1",
        "roc:2",
        "tvar:0",
        "rp_cap:0",
        "el_cap",
        "single_cedent",
        "single_layer_limit",
        "single_layer_capital_pct",
        "max_agg_share",
        "min_layer_rol",
    ):
        assert expected_key in by_key, f"Missing evaluation {expected_key}"
        ev = by_key[expected_key]
        if ev["status"] == "PASS":
            assert ev["delta"] >= -1e-4
        else:
            assert ev["delta"] < 0.0


def test_roc_constraint_1_in_10_var_and_tvar_enforced_by_solver():
    # First solve unconstrained with tight Fund Capital so 1-in-10 RoC is tested under active capital deployment
    unconstrained = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 200.0,
        "maxTvar100M": 300.0,
        "maxTvar250M": 350.0,
        "includeRetroIlwCandidate": True,
    }
    r0 = client.post("/api/optimizer/solve", json=unconstrained)
    assert r0.status_code == 200, r0.text
    assert r0.json()["status"] in ("Optimal", "Feasible")

    # Enforce "> 0% Return on Capital at the 1-in-10yr" (VaR)
    r_var = client.post(
        "/api/optimizer/solve",
        json={
            **unconstrained,
            "rocConstraints": [{"metric": "VAR", "returnPeriod": 10, "minRocPct": 0.0}],
        },
    )
    assert r_var.status_code == 200, r_var.text
    body_var = r_var.json()
    assert body_var["status"] in ("Optimal", "Feasible")
    roc_diag = next(c for c in body_var["constraints"] if "1-in-10 RoC (VaR)" in c["name"])
    assert roc_diag["actualValue"] >= -0.1, f"Expected 1-in-10 VaR RoC >= 0%, got {roc_diag}"

    # Enforce tighter "+2.0% Return on Capital at the 1-in-10yr" (VaR)
    r_var_tight = client.post(
        "/api/optimizer/solve",
        json={
            **unconstrained,
            "rocConstraints": [{"metric": "VAR", "returnPeriod": 10, "minRocPct": 2.0}],
        },
    )
    assert r_var_tight.status_code == 200, r_var_tight.text
    body_tight = r_var_tight.json()
    assert body_tight["status"] in ("Optimal", "Feasible")
    tight_diag = next(c for c in body_tight["constraints"] if "1-in-10 RoC (VaR)" in c["name"])
    assert tight_diag["actualValue"] >= 2.0 - 0.1, f"Expected 1-in-10 VaR RoC >= 2%, got {tight_diag}"

    # Enforce TVaR-based RoC at 1-in-10yr >= 0%
    r_tvar = client.post(
        "/api/optimizer/solve",
        json={
            **unconstrained,
            "rocConstraints": [{"metric": "TVAR", "returnPeriod": 10, "minRocPct": 0.0}],
        },
    )
    assert r_tvar.status_code == 200, r_tvar.text
    body_tvar = r_tvar.json()
    assert body_tvar["status"] in ("Optimal", "Feasible")
    tvar_diag = next(c for c in body_tvar["constraints"] if "1-in-10 RoC (TVaR)" in c["name"])
    assert tvar_diag["actualValue"] >= -0.1, f"Expected 1-in-10 TVaR RoC >= 0%, got {tvar_diag}"

    # Enforce Expected / Mean RoC constraint (capped below unconstrained optimum when collateral yield is 0%)
    unconstrained_mean_roc = float(r0.json().get("afterMeanRocPct") or 0.0)
    target_exp_roc = min(6.0, max(1.0, round(unconstrained_mean_roc - 0.5, 2)))
    r_exp = client.post(
        "/api/optimizer/solve",
        json={
            **unconstrained,
            "rocConstraints": [{"metric": "EXPECTED", "minRocPct": target_exp_roc}],
        },
    )
    assert r_exp.status_code == 200, r_exp.text
    body_exp = r_exp.json()
    assert body_exp["status"] in ("Optimal", "Feasible")
    assert body_exp["afterMeanRocPct"] >= target_exp_roc - 0.05


def test_layer_level_bounds_exclude_limit_premium_and_cat_portfolio_constraints():
    layers = client.get("/api/optimizer/layers?view=ADJUSTED&mode=CURRENT").json()
    assumed = [l for l in layers if l["direction"] == "ASSUMED" and l["limit1xM"] > 5.0 and l["premium1xM"] > 0.5]
    assert len(assumed) >= 4

    single_layer_cap_m = 28.0
    # A locked line is a set row too. Pick one whose current limit already fits the single-layer cap.
    locked_layer = next(
        l for l in assumed if l["currentShare"] * l["limit1xM"] <= single_layer_cap_m + 1e-6
    )
    remaining = [l for l in assumed if l["layerKey"] != locked_layer["layerKey"]]
    excluded_layer = remaining[0]
    limit_bounded_layer = remaining[1]
    prem_bounded_layer = remaining[2]

    max_lim_target = round(limit_bounded_layer["limit1xM"] * 0.25, 4)
    min_lim_target = round(limit_bounded_layer["limit1xM"] * 0.10, 4)
    max_prem_target = round(prem_bounded_layer["premium1xM"] * 0.30, 4)
    min_prem_target = round(prem_bounded_layer["premium1xM"] * 0.05, 4)

    r = client.post(
        "/api/optimizer/solve",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 500.0,
            "maxTvar100M": 350.0,
            "maxTvar250M": 420.0,
            "maxSingleLayerLimitM": single_layer_cap_m,
            "maxSingleLayerCapitalPct": 18.0,
            "includeRetroIlwCandidate": False,
            "layerBounds": [
                {"layerKey": excluded_layer["layerKey"], "excluded": True},
                {"layerKey": locked_layer["layerKey"], "locked": True},
                {
                    "layerKey": limit_bounded_layer["layerKey"],
                    "minLimitM": min_lim_target,
                    "maxLimitM": max_lim_target,
                },
                {
                    "layerKey": prem_bounded_layer["layerKey"],
                    "minPremiumM": min_prem_target,
                    "maxPremiumM": max_prem_target,
                },
            ],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] in ("Optimal", "Feasible"), (
        f"unexpected solver status {body['status']!r}; conflicts={body.get('conflicts')}"
    )

    by_key = {d["layerKey"]: d for d in body["deals"]}
    assert by_key[excluded_layer["layerKey"]]["optimalShare"] == pytest.approx(0.0, abs=1e-4)
    assert by_key[locked_layer["layerKey"]]["optimalShare"] == pytest.approx(
        locked_layer["currentShare"], abs=1e-3
    )
    assert min_lim_target - 0.05 <= by_key[limit_bounded_layer["layerKey"]]["optimalLimitM"] <= max_lim_target + 0.05
    assert min_prem_target - 0.05 <= by_key[prem_bounded_layer["layerKey"]]["optimalPremiumM"] <= max_prem_target + 0.05

    # Portfolio-wide single-layer limit & capital % caps enforced on all non-locked assumed layers
    for d in body["deals"]:
        if d["direction"] != "ASSUMED" or d["layerKey"] == locked_layer["layerKey"]:
            continue
        assert d["optimalLimitM"] <= 28.05
        cap_used = max(0.0, d["optimalLimitM"] - d["optimalPremiumM"])
        assert cap_used <= 500.0 * 0.18 + 0.05


def test_layer_quality_filter_min_rol_zeros_low_rol_layers():
    layers = client.get("/api/optimizer/layers?view=ADJUSTED&mode=CURRENT").json()
    assumed = [l for l in layers if l["direction"] == "ASSUMED"]
    rols = sorted(l["rolPct"] for l in assumed if l["rolPct"] > 0)
    assert len(rols) >= 2
    # Pick a threshold strictly above the lowest ROL layer and strictly below the highest
    threshold_rol = round((rols[0] + rols[-1]) / 2.0, 2)

    r = client.post(
        "/api/optimizer/solve",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 350.0,
            "maxTvar100M": 250.0,
            "maxTvar250M": 300.0,
            "minLayerRolPct": threshold_rol,
            "includeRetroIlwCandidate": False,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] in ("Optimal", "Feasible")

    rol_by_key = {l["layerKey"]: l["rolPct"] for l in assumed}
    for d in body["deals"]:
        if d["direction"] == "ASSUMED" and rol_by_key.get(d["layerKey"], 999.0) < threshold_rol - 0.05:
            assert d["optimalShare"] == pytest.approx(0.0, abs=1e-4)


def test_return_on_collateral_is_profit_over_trust_and_objective_beats_max_profit():
    """Trust collateral is limit − premium. Return on it is underwriting profit / that cash, not fund ROC."""
    payload = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "totalCapital": 400.0,
        "maxTvar100M": 280.0,
        "maxTvar250M": 340.0,
        "includeRetroIlwCandidate": False,
    }
    base = client.post("/api/optimizer/baseline", json=payload)
    assert base.status_code == 200, base.text
    book = base.json()
    if book["deployedCapitalM"] > 0.05:
        assert book["returnOnCollateralPct"] == pytest.approx(
            book["expectedProfitM"] / book["deployedCapitalM"] * 100.0, abs=0.05
        )

    profit = client.post("/api/optimizer/solve", json={**payload, "objective": "MAX_EXPECTED_PROFIT"})
    collateral = client.post("/api/optimizer/solve", json={**payload, "objective": "MAX_RETURN_ON_COLLATERAL"})
    assert profit.status_code == 200, profit.text
    assert collateral.status_code == 200, collateral.text
    profit_body = profit.json()
    collateral_body = collateral.json()
    assert collateral_body["status"] in ("Optimal", "Feasible"), collateral_body["status"]
    assert collateral_body["afterReturnOnCollateralPct"] + 0.15 >= profit_body["afterReturnOnCollateralPct"]
