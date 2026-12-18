"""Retro market curve pricing and the optional optimizer buy."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.retro_market import RETRO_ENGINE_REV, aggregate_recovery, interpolate_rol_pct, occurrence_recovery
from app.main import app

client = TestClient(app)


def test_unl_snapshot_suggests_a_cheap_hedge_and_skips_an_expensive_one():
    from types import SimpleNamespace

    import numpy as np

    from app.engine.retro_market import rank_unl_hedge_ideas

    # One bad year out of twenty. A cheap curve pays for itself; a 400% rate does not, and the tail relief is small.
    annual = np.zeros(20)
    annual[0] = 50.0
    trial_ids = np.arange(1, 21)
    events = annual.copy()

    def run(rol: float):
        points = [SimpleNamespace(lol_pct=lol, rol_pct=rol) for lol in (5, 15, 30, 50)]
        req = SimpleNamespace(
            include_retro_agg_xl=True,
            include_retro_cat_xl=False,
            retro_market_curves=[SimpleNamespace(structure="AGGREGATE", points=points)],
            min_retro_premium_m=None,
            max_retro_premium_m=None,
            max_retro_layers=None,
            min_retro_rol_pct=None,
            max_retro_rol_pct=None,
        )
        return rank_unl_hedge_ideas(events, trial_ids, 20, req)

    cheap = run(1.0)
    assert cheap["ideas"]
    assert cheap["ideas"][0]["verdict"] == "WORTH_TRYING"
    assert cheap["ideas"][0]["structure"] == "AGGREGATE"
    assert run(400.0)["ideas"] == []


def test_interpolate_rol_holds_the_ends_and_splits_the_middle():
    points = [(5.0, 10.0), (15.0, 30.0), (50.0, 40.0)]
    assert interpolate_rol_pct(points, 0.0) == pytest.approx(10.0)
    assert interpolate_rol_pct(points, 10.0) == pytest.approx(20.0)
    assert interpolate_rol_pct(points, 80.0) == pytest.approx(40.0)


def test_occurrence_recovery_is_below_aggregate_when_a_year_has_two_events():
    annual = np.array([20.0])
    trial_ids = np.array([1, 1])
    event_losses = np.array([10.0, 10.0])
    agg = aggregate_recovery(annual, attachment=12.0, limit=50.0)
    occ = occurrence_recovery(annual, trial_ids, event_losses, attachment=12.0, limit=50.0)
    assert agg[0] == pytest.approx(8.0)
    assert occ[0] == pytest.approx(0.0)


def _curve(rol: float) -> list[dict]:
    points = [{"lolPct": lol, "rolPct": rol} for lol in (5, 15, 30, 50)]
    return [
        {"structure": "AGGREGATE", "points": points},
        {"structure": "OCCURRENCE", "points": points},
    ]


def test_cheap_curve_buys_one_cover_inside_the_spend_and_layer_cap():
    response = client.post(
        "/api/optimizer/solve",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "includeRetroCatXl": False,
            "retroMarketCurves": _curve(1.0),
            "maxRetroPremiumM": 3.0,
            "maxRetroLayers": 1,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] in ("Optimal", "Feasible"), body["status"]
    market = [d for d in body["deals"] if str(d["layerKey"]).startswith("retro-mkt-")]
    assert market and all("aggregate" in d["layerKey"] for d in market)
    bought = [d for d in market if d["optimalShare"] > 0.5]
    assert len(bought) == 1
    assert bought[0]["optimalPremiumM"] <= 3.05


def test_expensive_curve_buys_nothing_when_the_minimums_are_zero():
    response = client.post(
        "/api/optimizer/solve",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(400.0),
            "minRetroPremiumM": 0.0,
            "minRetroLayers": 0,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] in ("Optimal", "Feasible"), body["status"]
    bought = [d for d in body["deals"] if str(d["layerKey"]).startswith("retro-mkt-") and d["optimalShare"] > 1e-3]
    assert bought == []


def _package_req(rol: float, **extra):
    from types import SimpleNamespace

    points = [SimpleNamespace(lol_pct=lol, rol_pct=rol) for lol in (5, 15, 30, 50)]
    base = dict(
        include_retro_agg_xl=True,
        include_retro_cat_xl=False,
        retro_market_curves=[SimpleNamespace(structure="AGGREGATE", points=points)],
        min_retro_premium_m=None,
        max_retro_premium_m=None,
        min_retro_layers=None,
        max_retro_layers=3,
        min_retro_rol_pct=None,
        max_retro_rol_pct=None,
        retro_cost_of_capital_pct=10.0,
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _heavy_tail_book(n: int = 2000):
    rng = np.random.default_rng(7)
    annual = rng.pareto(1.6, n) * 8.0
    return annual, np.arange(1, n + 1)


def test_package_stacks_non_overlapping_layers_and_reports_before_and_after():
    from app.engine.retro_market import build_hedge_package

    events, trial_ids = _heavy_tail_book()
    pkg = build_hedge_package(events, trial_ids, trial_ids.size, _package_req(2.0))
    layers = sorted(pkg["layers"], key=lambda l: l["attachment_m"])
    assert len(layers) >= 2
    for lower, upper in zip(layers, layers[1:]):
        assert upper["attachment_m"] >= lower["exhaust_m"] - 1e-6
    assert any(abs(u["attachment_m"] - l["exhaust_m"]) < 0.11 for l, u in zip(layers, layers[1:]))
    assert [l["stack_position"] for l in layers] == list(range(1, len(layers) + 1))
    assert pkg["premium_m"] == pytest.approx(sum(l["premium_m"] for l in layers), abs=1e-3)
    assert pkg["line_limit_m"] == pytest.approx(sum(l["line_limit_m"] for l in layers), abs=1e-3)
    assert pkg["after"]["tvar250_m"] < pkg["current"]["tvar250_m"]
    assert pkg["current"] == pkg["gross"]


def test_package_respects_spend_cap_and_skips_expensive_curves():
    from app.engine.retro_market import build_hedge_package

    events, trial_ids = _heavy_tail_book()
    capped = build_hedge_package(events, trial_ids, trial_ids.size, _package_req(2.0, max_retro_premium_m=0.6))
    assert capped["layers"]
    assert capped["premium_m"] <= 0.6 + 1e-6
    assert any(l["line_pct"] < 100.0 for l in capped["layers"]) or len(capped["layers"]) == 1

    pricey = build_hedge_package(events, trial_ids, trial_ids.size, _package_req(400.0))
    assert pricey["layers"] == []
    assert pricey["notes"]


def test_package_sizes_on_the_book_net_of_in_force_hedges():
    from app.engine.retro_market import build_hedge_package

    events, trial_ids = _heavy_tail_book()
    in_force = np.clip(events - 20.0, 0.0, 30.0)
    pkg = build_hedge_package(events, trial_ids, trial_ids.size, _package_req(2.0), in_force)
    assert pkg["current"]["expected_loss_m"] == pytest.approx(pkg["gross"]["expected_loss_m"] - float(in_force.mean()), abs=1e-3)
    assert pkg["current"]["tvar250_m"] < pkg["gross"]["tvar250_m"]


def test_retro_ideas_route_nets_in_force_hedges_unless_told_not_to():
    with_hedges = client.post("/api/optimizer/retro-ideas", json={"maxRetroLayers": 2})
    assert with_hedges.status_code == 200, with_hedges.text
    body = with_hedges.json()
    names = {h["programmeId"] for h in body["inForceHedges"]}
    assert "prog-syn-037" in names
    assert any(h["structure"] == "ILW" for h in body["inForceHedges"])
    assert body["inForcePremiumM"] > 0
    pkg = body["package"]
    assert pkg["current"]["tvar250M"] < pkg["gross"]["tvar250M"]
    assert len(pkg["layers"]) <= 2

    without = client.post("/api/optimizer/retro-ideas", json={"maxRetroLayers": 2, "includeInForceHedges": False}).json()
    assert without["inForceHedges"] == []
    assert without["package"]["current"] == without["package"]["gross"]


def test_optimizer_keeps_in_force_hedges_at_their_line_by_default():
    payload = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 400.0,
        "maxTvar100M": 300.0,
        "maxTvar250M": 360.0,
        "includeRetroIlwCandidate": False,
    }
    locked = client.post("/api/optimizer/solve", json=payload).json()
    bound = {d["programmeId"]: d for d in locked["deals"] if d["direction"] != "ASSUMED" and d["programmeId"] in ("prog-syn-037", "prog-syn-036")}
    assert set(bound) == {"prog-syn-037", "prog-syn-036"}
    for d in bound.values():
        assert d["optimalShare"] == pytest.approx(d["currentShare"], abs=1e-6)

    free = client.post("/api/optimizer/solve", json={**payload, "lockInForceHedges": False}).json()
    shares = {d["programmeId"]: d["optimalShare"] for d in free["deals"] if d["programmeId"] in bound}
    assert any(abs(shares[pid] - bound[pid]["currentShare"]) > 1e-3 for pid in bound)


def test_ideas_ignore_package_spend_and_layer_limits():
    from app.engine.retro_market import rank_unl_hedge_ideas

    events, trial_ids = _heavy_tail_book()
    free = rank_unl_hedge_ideas(events, trial_ids, trial_ids.size, _package_req(2.0, max_retro_layers=None))
    limited = rank_unl_hedge_ideas(
        events,
        trial_ids,
        trial_ids.size,
        _package_req(2.0, max_retro_layers=1, min_retro_premium_m=50.0, max_retro_premium_m=0.01),
    )
    assert len(free["ideas"]) >= 2
    assert limited["ideas"] == free["ideas"]


def test_cat_xl_exhaust_needs_one_event_to_use_the_whole_limit():
    from app.engine.retro_market import build_hedge_package

    # Every year has two equal events, so the annual Cat XL recovery can reach the limit
    # without any single event exhausting it.
    rng = np.random.default_rng(11)
    n = 2000
    per_event = rng.pareto(1.6, n) * 6.0
    events = np.repeat(per_event, 2)
    trial_ids = np.repeat(np.arange(1, n + 1), 2)
    req = _package_req(2.0, include_retro_agg_xl=False, include_retro_cat_xl=True)
    req.retro_market_curves[0].structure = "OCCURRENCE"
    pkg = build_hedge_package(events, trial_ids, n, req)
    assert pkg["layers"]
    saw_gap = False
    for layer in pkg["layers"]:
        att, lim = layer["attachment_m"], layer["limit_m"]
        per_event_pct = float(np.mean(per_event >= att + lim - 1e-6)) * 100.0
        annual = 2.0 * np.clip(per_event - att, 0.0, lim)
        annual_pct = float(np.mean(annual >= lim - 1e-6)) * 100.0
        assert layer["exhaust_probability_pct"] == pytest.approx(per_event_pct, abs=0.01)
        saw_gap = saw_gap or annual_pct > per_event_pct + 0.5
    assert saw_gap


def test_reprice_reports_a_recovery_only_change():
    from types import SimpleNamespace

    from app.engine.retro_market import _priced_candidates, reprice_market_retro

    n = 200
    subject = np.zeros(n)
    subject[:20] = 60.0
    yelt = SimpleNamespace(trial_ids=np.arange(1, n + 1), losses=subject.copy())
    req = _package_req(5.0, max_retro_layers=None)
    item = next(
        it for it in _priced_candidates(subject, yelt, req) if not it.get("blocked") and it["cover_limit_m"] == 50.0
    )
    items = [
        item,
        {"direction": "ASSUMED", "layer_key": "a", "retro_market": False},
    ]
    mat = np.vstack([-item["recovery"], subject * 0.5]).astype(np.float32)
    # The flat curve keeps the premium the same while the halved book halves the recovery.
    assert reprice_market_retro(items, mat, np.array([0.0, 1.0]), req, yelt)


def test_explore_enforces_the_retro_layer_cap_on_the_recommended_point():
    response = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(1.0),
            "maxRetroLayers": 1,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    point = body["frontier"][body["recommendedIndex"]]
    bought = [l for l in point["layers"] if str(l["layerKey"]).startswith("retro-mkt-") and l["optimalShare"] > 1e-3]
    assert len(bought) <= 1


def test_failed_layer_cap_resolve_keeps_the_swept_recommended_point(monkeypatch):
    import app.engine.optimizer as opt

    capped_handles: set[int] = set()
    repriced = {"done": False}
    real_build = opt._build_highs_model
    real_solve = opt._solve_handle
    real_reprice = opt.reprice_market_retro

    def reprice(*args, **kwargs):
        repriced["done"] = True
        return real_reprice(*args, **kwargs)

    def build(*, req, **kwargs):
        handle = real_build(req=req, **kwargs)
        if repriced["done"] and req.max_retro_layers is not None:
            capped_handles.add(id(handle))
        return handle

    def solve(handle, **kwargs):
        solver_name, status, w, diags = real_solve(handle, **kwargs)
        if id(handle) in capped_handles:
            return solver_name, "Infeasible", w, diags
        return solver_name, status, w, diags

    monkeypatch.setattr(opt, "reprice_market_retro", reprice)
    monkeypatch.setattr(opt, "_build_highs_model", build)
    monkeypatch.setattr(opt, "_solve_handle", solve)
    response = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(1.0),
            "maxRetroLayers": 1,
        },
    )
    assert response.status_code == 200, response.text
    assert capped_handles, "the recommended point was not re-solved with the layer cap"
    body = response.json()
    assert all(p["status"] in ("Optimal", "Feasible") for p in body["frontier"])


def test_joint_frontier_changes_premium_recovery_and_tail_vs_inwards_only():
    base = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 400.0,
        "maxTvar100M": 300.0,
        "maxTvar250M": 360.0,
        "includeRetroIlwCandidate": False,
    }
    inwards_only = client.post("/api/optimizer/explore?num_points=4", json=base)
    assert inwards_only.status_code == 200, inwards_only.text
    b0 = inwards_only.json()
    pt0 = b0["frontier"][b0["recommendedIndex"]]
    assert pt0.get("retroStack") is None

    joint = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            **base,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(2.0),
            "maxRetroLayers": 2,
        },
    )
    assert joint.status_code == 200, joint.text
    b1 = joint.json()
    pt1 = b1["frontier"][b1["recommendedIndex"]]
    stack = pt1["retroStack"]
    assert stack is not None
    assert len(stack["layers"]) >= 1
    assert len(stack["layers"]) <= 2
    # Frontier metrics include the retro buy: premium, expected recovery, and 1-in-250 tail all change.
    assert pt1["metrics"]["retroPremiumM"] > pt0["metrics"]["retroPremiumM"] + 0.1
    assert pt1["metrics"]["retroExpectedRecoveryM"] > pt0["metrics"]["retroExpectedRecoveryM"] + 0.1
    assert pt1["metrics"]["tvar250M"] < pt0["metrics"]["tvar250M"] - 1.0
    # Curve premium is limit × ROL at the modeled loss-on-line. Cat XL adds the pro-rata
    # reinstatement premium on top (default one reinstatement at 100%). Agg XL does not.
    for layer in stack["layers"]:
        curve_prem = layer["limitM"] * layer["rolPct"] / 100.0 * layer["linePct"] / 100.0
        if layer["structure"] == "OCCURRENCE":
            assert layer["reinstatements"] == pytest.approx(1.0)
            assert layer["reinstatementPct"] == pytest.approx(100.0)
            ceiling = curve_prem * (1.0 + layer["reinstatements"] * layer["reinstatementPct"] / 100.0)
            assert curve_prem - 1e-2 <= layer["premiumM"] <= ceiling + 1e-2
        else:
            assert layer["reinstatements"] is None
            assert layer["premiumM"] == pytest.approx(curve_prem, abs=1e-2)
    # In-force hedges remain in the book by default and are not offered as a new purchase.
    in_force_ids = {h["programmeId"] for h in b1["inForceHedges"]}
    assert "prog-syn-037" in in_force_ids
    for pid in in_force_ids:
        matched = [l for l in pt1["layers"] if l["programmeId"] == pid]
        assert matched
        assert all(l["optimalShare"] == pytest.approx(l["currentShare"], abs=1e-6) for l in matched)
    market_keys = {l["layerKey"] for l in pt1["layers"] if str(l["layerKey"]).startswith("retro-mkt-")}
    assert market_keys.isdisjoint(in_force_ids)


def test_different_inwards_constraints_select_different_outwards_stacks():
    # Use a sloped ROL curve where higher LOL commands a higher ROL, so shrinking the inwards book
    # changes both the optimal retro recoveries and the selected outwards buy.
    sloped = [
        {
            "structure": "AGGREGATE",
            "points": [
                {"lolPct": 2.0, "rolPct": 3.0},
                {"lolPct": 15.0, "rolPct": 8.0},
                {"lolPct": 40.0, "rolPct": 18.0},
            ],
        },
        {
            "structure": "OCCURRENCE",
            "points": [
                {"lolPct": 2.0, "rolPct": 4.0},
                {"lolPct": 15.0, "rolPct": 10.0},
                {"lolPct": 40.0, "rolPct": 24.0},
            ],
        },
    ]
    common = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "includeRetroIlwCandidate": False,
        "suggestRetroFromMarket": True,
        "retroMarketCurves": sloped,
        "maxRetroLayers": 2,
    }
    wide = client.post(
        "/api/optimizer/explore?num_points=4",
        json={**common, "totalCapital": 400.0, "maxTvar100M": 300.0, "maxTvar250M": 360.0},
    )
    assert wide.status_code == 200, wide.text
    tight = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            **common,
            "totalCapital": 140.0,
            "maxTvar100M": 100.0,
            "maxTvar250M": 130.0,
            "maxSingleCedentLimitM": 15.0,
        },
    )
    assert tight.status_code == 200, tight.text

    w_body = wide.json()
    t_body = tight.json()
    w_stack = w_body["frontier"][w_body["recommendedIndex"]]["retroStack"]
    t_stack = t_body["frontier"][t_body["recommendedIndex"]]["retroStack"]
    assert w_stack is not None and t_stack is not None
    # Different inwards constraint sets produce different outwards retro stacks (different layers, spend, or recoveries).
    w_sig = [(l["structure"], l["attachmentM"], l["limitM"], round(l["linePct"], 1), round(l["expectedRecoveryM"], 2)) for l in w_stack["layers"]]
    t_sig = [(l["structure"], l["attachmentM"], l["limitM"], round(l["linePct"], 1), round(l["expectedRecoveryM"], 2)) for l in t_stack["layers"]]
    assert w_sig != t_sig


def test_declining_every_cover_or_toggling_hedges_off_matches_inwards_only():
    base = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 400.0,
        "maxTvar100M": 300.0,
        "maxTvar250M": 360.0,
        "includeRetroIlwCandidate": False,
    }
    inwards_only = client.post("/api/optimizer/explore?num_points=4", json=base).json()
    m0 = inwards_only["frontier"][inwards_only["recommendedIndex"]]["metrics"]

    # Case 1: Both Agg XL and Cat XL switched off
    both_off = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            **base,
            "suggestRetroFromMarket": True,
            "includeRetroAggXl": False,
            "includeRetroCatXl": False,
            "retroMarketCurves": _curve(2.0),
        },
    ).json()
    pt_off = both_off["frontier"][both_off["recommendedIndex"]]
    assert pt_off["retroStack"]["layers"] == []
    assert pt_off["metrics"]["expectedProfitM"] == pytest.approx(m0["expectedProfitM"], abs=1e-2)
    assert pt_off["metrics"]["tvar250M"] == pytest.approx(m0["tvar250M"], abs=1e-2)
    assert pt_off["metrics"]["retroPremiumM"] == pytest.approx(m0["retroPremiumM"], abs=1e-2)

    # Case 2: Curve so expensive (400% ROL) that nothing qualifies
    pricey = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            **base,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(400.0),
            "minRetroLayers": 0,
            "minRetroPremiumM": 0.0,
        },
    ).json()
    pt_pricey = pricey["frontier"][pricey["recommendedIndex"]]
    assert pt_pricey["retroStack"]["layers"] == []
    assert pt_pricey["metrics"]["expectedProfitM"] == pytest.approx(m0["expectedProfitM"], abs=1e-2)
    assert pt_pricey["metrics"]["tvar250M"] == pytest.approx(m0["tvar250M"], abs=1e-2)


def test_confirming_retro_stack_creates_hedge_contracts_and_subsequent_simulation_sees_them():
    before_contracts = client.get("/api/contracts").json()
    before_ids = {c["programmeId"] for c in before_contracts}

    layers_payload = [
        {
            "structure": "OCCURRENCE",
            "attachmentM": 20.0,
            "limitM": 25.0,
            "linePct": 100.0,
            "rolPct": 10.0,
        },
        {
            "structure": "AGGREGATE",
            "attachmentM": 30.0,
            "limitM": 25.0,
            "linePct": 50.0,
            "rolPct": 8.0,
        },
    ]

    # Without confirmation, nothing is created and the book is unchanged.
    rejected = client.post(
        "/api/optimizer/retro-apply",
        json={"layers": layers_payload, "status": "QUOTED", "confirmed": False},
    )
    assert rejected.status_code == 400
    assert {c["programmeId"] for c in client.get("/api/contracts").json()} == before_ids

    # Baseline before adding hedges
    baseline_req = {
        "mode": "CURRENT",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "totalCapital": 400.0,
        "maxTvar100M": 300.0,
        "maxTvar250M": 360.0,
        "includeRetroIlwCandidate": False,
    }
    base_before = client.post("/api/optimizer/explore?num_points=4", json=baseline_req).json()
    init_before = base_before["initialPortfolio"]

    created_ids: list[str] = []
    try:
        applied = client.post(
            "/api/optimizer/retro-apply",
            json={"layers": layers_payload, "status": "QUOTED", "confirmed": True},
        )
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert body["count"] == 2
        assert body["status"] == "QUOTED"
        created_ids = [c["programmeId"] for c in body["createdContracts"]]
        assert len(created_ids) == 2
        assert set(created_ids).isdisjoint(before_ids)

        # Following simulation (inwards-only explore on CURRENT book) sees the new hedge contracts'
        # premium and recoveries immediately on the initial book!
        base_after = client.post("/api/optimizer/explore?num_points=4", json=baseline_req).json()
        init_after = base_after["initialPortfolio"]
        # 25 * 10% * 100% + 25 * 8% * 50% = 2.5 + 1.0 = 3.5M added hedge premium
        assert init_after["retroPremiumM"] == pytest.approx(init_before["retroPremiumM"] + 3.5, abs=0.05)
        assert init_after["retroExpectedRecoveryM"] > init_before["retroExpectedRecoveryM"]
        assert init_after["expectedLossM"] < init_before["expectedLossM"]
        layer_pids = {l["programmeId"] for l in base_after["initialLayers"]}
        assert set(created_ids).issubset(layer_pids)
    finally:
        for pid in created_ids:
            client.delete(f"/api/contracts/{pid}")


def test_summarize_point_retro_stack_keeps_cat_per_event_and_agg_annual_exhaust():
    from types import SimpleNamespace
    from app.engine.retro_market import summarize_point_retro_stack

    # 2000 trials, 2 equal events per year: annual loss = 2 * per_event.
    # For Cat XL (10 xs 10): single event exhausts at >= 20, while annual recovery can reach 10 when per_event >= 15.
    rng = np.random.default_rng(19)
    n = 2000
    per_event = rng.pareto(1.6, n) * 6.0
    events = np.repeat(per_event, 2)
    trial_ids = np.repeat(np.arange(1, n + 1), 2)
    yelt = SimpleNamespace(trial_ids=trial_ids, losses=events)
    annual = 2.0 * per_event

    cat_rec = 2.0 * np.clip(per_event - 10.0, 0.0, 10.0)
    agg_rec = np.clip(annual - 20.0, 0.0, 10.0)
    items = [
        {"layer_key": "a", "direction": "ASSUMED", "retro_market": False, "prem_1x": 5.0, "el_1x": float(annual.mean())},
        {
            "layer_key": "retro-mkt-occurrence-10-xs-10.0",
            "direction": "EXTERNAL_RETRO",
            "retro_market": True,
            "retro_structure": "OCCURRENCE",
            "attachment_m": 10.0,
            "cover_limit_m": 10.0,
            "limit_1x": 10.0,
            "rol_pct": 12.0,
            "prem_1x": 1.2,
            "el_1x": float(cat_rec.mean()),
            "retro_blocked": False,
        },
        {
            "layer_key": "retro-mkt-aggregate-10-xs-20.0",
            "direction": "EXTERNAL_RETRO",
            "retro_market": True,
            "retro_structure": "AGGREGATE",
            "attachment_m": 20.0,
            "cover_limit_m": 10.0,
            "limit_1x": 10.0,
            "rol_pct": 8.0,
            "prem_1x": 0.8,
            "el_1x": float(agg_rec.mean()),
            "retro_blocked": False,
        },
    ]
    mat = np.vstack([annual, -cat_rec, -agg_rec]).astype(np.float32)
    weights = np.array([1.0, 1.0, 1.0], dtype=np.float64)
    req = SimpleNamespace(include_retro_agg_xl=True, include_retro_cat_xl=True, retro_cost_of_capital_pct=10.0)
    stack = summarize_point_retro_stack(items, mat, weights, yelt, req)
    by_struct = {l["structure"]: l for l in stack["layers"]}
    expected_cat_exhaust = float(np.mean(per_event >= 20.0 - 1e-6)) * 100.0
    expected_agg_exhaust = float(np.mean(agg_rec >= 10.0 - 1e-6)) * 100.0
    assert by_struct["OCCURRENCE"]["exhaust_probability_pct"] == pytest.approx(expected_cat_exhaust, abs=0.05)
    assert by_struct["AGGREGATE"]["exhaust_probability_pct"] == pytest.approx(expected_agg_exhaust, abs=0.05)
    assert by_struct["OCCURRENCE"]["premium_m"] == pytest.approx(10.0 * 12.0 / 100.0, abs=1e-4)
    assert by_struct["AGGREGATE"]["premium_m"] == pytest.approx(10.0 * 8.0 / 100.0, abs=1e-4)
    assert stack["retro_engine_rev"] == RETRO_ENGINE_REV


def _sloped_curve() -> list[dict]:
    return [
        {
            "structure": "AGGREGATE",
            "points": [
                {"lolPct": 2.0, "rolPct": 3.0},
                {"lolPct": 15.0, "rolPct": 8.0},
                {"lolPct": 40.0, "rolPct": 18.0},
            ],
        },
        {
            "structure": "OCCURRENCE",
            "points": [
                {"lolPct": 2.0, "rolPct": 4.0},
                {"lolPct": 15.0, "rolPct": 10.0},
                {"lolPct": 40.0, "rolPct": 24.0},
            ],
        },
    ]


def test_frontier_reprices_each_point_from_the_sweep_book(monkeypatch):
    """Each frontier point is repriced from the sweep menu, and its metrics match that reprice."""
    import app.engine.optimizer as opt

    real = opt.reprice_market_retro
    seen: list[tuple[float, ...]] = []

    def wrapped(items, mat, weights, req, yelt, **kwargs):
        if kwargs.get("recenter_attachments", True):
            prem = tuple(
                round(float(it["prem_1x"]), 6)
                for it in items
                if it.get("retro_market") and not it.get("retro_blocked")
            )
            seen.append(prem)
        return real(items, mat, weights, req, yelt, **kwargs)

    monkeypatch.setattr(opt, "reprice_market_retro", wrapped)
    response = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _sloped_curve(),
        },
    )
    assert response.status_code == 200, response.text
    assert len(seen) >= 2
    assert all(row == seen[0] for row in seen), seen

    body = response.json()
    checked = 0
    for pt in body["frontier"]:
        if pt["status"] not in ("Optimal", "Feasible"):
            continue
        stack = pt.get("retroStack") or {}
        if not stack.get("layers"):
            continue
        # The stack and the point's layer rows must describe the same repriced book.
        market = [
            layer
            for layer in pt["layers"]
            if str(layer["layerKey"]).startswith("retro-mkt-") and layer["optimalShare"] > 1e-3
        ]
        checked += 1
        assert stack["premiumM"] == pytest.approx(sum(layer["optimalPremiumM"] for layer in market), abs=0.05)
        assert stack["expectedRecoveryM"] == pytest.approx(sum(layer["optimalElM"] for layer in market), abs=0.15)
    assert checked >= 1


def test_frontier_resolve_keeps_the_layer_cap_on_every_point(monkeypatch):
    """A re-solve after repricing still uses the user's layer cap, including points that were inside it."""
    import app.engine.optimizer as opt

    real_build = opt._build_highs_model
    real_reprice = opt.reprice_market_retro
    state = {"loop": False}
    built: list[int | None] = []

    def reprice(*args, **kwargs):
        state["loop"] = True
        real_reprice(*args, **kwargs)
        return True

    def build(*, req, **kwargs):
        handle = real_build(req=req, **kwargs)
        if state["loop"]:
            built.append(req.max_retro_layers)
        return handle

    monkeypatch.setattr(opt, "reprice_market_retro", reprice)
    monkeypatch.setattr(opt, "_build_highs_model", build)
    response = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MAX_EXPECTED_PROFIT",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(2.0),
            "maxRetroLayers": 12,
        },
    )
    assert response.status_code == 200, response.text
    assert built, "no frontier point was re-solved after repricing"
    assert all(cap == 12 for cap in built), built
    body = response.json()
    for pt in body["frontier"]:
        if pt["status"] not in ("Optimal", "Feasible"):
            continue
        bought = [
            layer
            for layer in pt["layers"]
            if str(layer["layerKey"]).startswith("retro-mkt-") and layer["optimalShare"] > 1e-3
        ]
        assert len(bought) <= 12


def test_repriced_frontier_point_still_maximises_profit_under_another_objective(monkeypatch):
    """A re-solve keeps max expected profit at the point's cap, and still keeps the layer cap."""
    import app.engine.optimizer as opt

    real_build = opt._build_highs_model
    real_reprice = opt.reprice_market_retro
    state = {"loop": False}
    built: list[tuple[str, int | None]] = []

    def reprice(*args, **kwargs):
        state["loop"] = True
        return real_reprice(*args, **kwargs)

    def build(*, req, **kwargs):
        handle = real_build(req=req, **kwargs)
        if state["loop"]:
            built.append((req.objective, req.max_retro_layers))
        return handle

    monkeypatch.setattr(opt, "reprice_market_retro", reprice)
    monkeypatch.setattr(opt, "_build_highs_model", build)
    response = client.post(
        "/api/optimizer/explore?num_points=4",
        json={
            "mode": "CURRENT",
            "granularity": "LAYER",
            "objective": "MIN_TVAR_250",
            "totalCapital": 400.0,
            "maxTvar100M": 300.0,
            "maxTvar250M": 360.0,
            "includeRetroIlwCandidate": False,
            "suggestRetroFromMarket": True,
            "retroMarketCurves": _curve(2.0),
            "maxRetroLayers": 2,
        },
    )
    assert response.status_code == 200, response.text
    assert built, "no frontier point was re-solved after repricing"
    assert all(objective == "MAX_EXPECTED_PROFIT" and cap == 2 for objective, cap in built), built
    body = response.json()
    for pt in body["frontier"]:
        if pt["status"] not in ("Optimal", "Feasible"):
            continue
        bought = [
            layer
            for layer in pt["layers"]
            if str(layer["layerKey"]).startswith("retro-mkt-") and layer["optimalShare"] > 1e-3
        ]
        assert len(bought) <= 2


def test_retro_apply_rolls_back_when_a_later_layer_fails(monkeypatch):
    from app.services.contracts import ContractStore

    real = ContractStore.create_contract
    calls = {"n": 0}

    def wrapped(self, payload, lineage, **kwargs):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise ValueError("second layer rejected")
        return real(self, payload, lineage, **kwargs)

    monkeypatch.setattr(ContractStore, "create_contract", wrapped)
    before = {c["programmeId"] for c in client.get("/api/contracts").json()}
    response = client.post(
        "/api/optimizer/retro-apply",
        json={
            "confirmed": True,
            "status": "QUOTED",
            "layers": [
                {"structure": "OCCURRENCE", "attachmentM": 10.0, "limitM": 25.0, "linePct": 100.0, "rolPct": 10.0},
                {"structure": "AGGREGATE", "attachmentM": 20.0, "limitM": 25.0, "linePct": 50.0, "rolPct": 8.0},
            ],
        },
    )
    after = {c["programmeId"] for c in client.get("/api/contracts").json()}
    for pid in after - before:
        client.delete(f"/api/contracts/{pid}")
    assert response.status_code == 422, response.text
    assert after == before


def test_cat_xl_defaults_to_one_reinstatement_at_100_percent():
    from types import SimpleNamespace

    from app.engine.optimizer import OptimizerRequest, RetroHedgeIdeasRequest
    from app.engine.retro_market import _priced_candidates, cat_xl_terms

    opt = OptimizerRequest()
    ideas = RetroHedgeIdeasRequest()
    assert opt.cat_xl_reinstatements == pytest.approx(1.0)
    assert opt.cat_xl_reinstatement_pct == pytest.approx(100.0)
    assert ideas.cat_xl_reinstatements == pytest.approx(1.0)
    assert ideas.cat_xl_reinstatement_pct == pytest.approx(100.0)
    assert cat_xl_terms(SimpleNamespace()) == (1.0, 1.0)

    # Four events in one year. Each can use the whole 10m occurrence limit, so the uncapped sum is 40.
    subject = np.array([120.0])
    yelt = SimpleNamespace(trial_ids=np.array([1, 1, 1, 1]), losses=np.full(4, 30.0))
    points = [SimpleNamespace(lol_pct=lol, rol_pct=10.0) for lol in (5, 15, 30, 50)]

    def price(**terms):
        req = SimpleNamespace(
            include_retro_agg_xl=False,
            include_retro_cat_xl=True,
            retro_market_curves=[SimpleNamespace(structure="OCCURRENCE", points=points)],
            min_retro_rol_pct=None,
            max_retro_rol_pct=None,
            **terms,
        )
        rows = [row for row in _priced_candidates(subject, yelt, req, only=[("OCCURRENCE", 0.0, 10.0)]) if not row.get("blocked")]
        assert len(rows) == 1
        return rows[0]

    omitted = price()
    explicit = price(cat_xl_reinstatements=1.0, cat_xl_reinstatement_pct=100.0)
    assert omitted["reinstatements"] == pytest.approx(1.0)
    assert omitted["reinstatement_pct"] == pytest.approx(100.0)
    assert float(omitted["recovery"][0]) == pytest.approx(float(explicit["recovery"][0]))
    assert omitted["prem_1x"] == pytest.approx(explicit["prem_1x"])
    # Original premium is 10m x 10% = 1.0. One full reinstatement at 100% adds the same 1.0.
    assert omitted["prem_1x"] == pytest.approx(2.0)
    # Deployed capital stays the original deposit. Reinstatement premium is a cost, not collateral.
    assert omitted["capital_1x"] == pytest.approx(1.0)


def test_tail_year_cannot_recover_more_than_reinstated_occurrence_limits():
    from app.engine.retro_market import occurrence_recovery

    # Six equal events share one year's subject. Each event is large enough to exhaust the occurrence limit.
    annual = np.array([180.0, 0.0])
    trial_ids = np.array([1, 1, 1, 1, 1, 1])
    event_losses = np.full(6, 30.0)
    limit = 10.0

    def year_recovery(reinstatements: float) -> float:
        recovery = occurrence_recovery(annual, trial_ids, event_losses, 0.0, limit, reinstatements=reinstatements)
        assert recovery[1] == pytest.approx(0.0)
        assert float(recovery[0]) <= (1.0 + reinstatements) * limit + 1e-9
        return float(recovery[0])

    # Zero reinstatements: one limit for the year. One reinstatement: the limit, paid once more.
    assert year_recovery(0.0) == pytest.approx(limit)
    assert year_recovery(1.0) == pytest.approx(2.0 * limit)
    assert year_recovery(2.0) == pytest.approx(3.0 * limit)
    # The default, used when the caller does not pass a count, is one reinstatement.
    assert float(occurrence_recovery(annual, trial_ids, event_losses, 0.0, limit)[0]) == pytest.approx(2.0 * limit)


def test_cat_xl_premium_includes_pro_rata_reinstatement_and_agg_xl_does_not():
    from types import SimpleNamespace

    from app.engine.retro_market import _priced_candidates, expected_reinstatement_premium

    # One event uses 4 of a 10m limit. One reinstatement at 100% is 40% of the original premium.
    subject = np.array([4.0])
    yelt = SimpleNamespace(trial_ids=np.array([1]), losses=np.array([4.0]))
    points = [SimpleNamespace(lol_pct=lol, rol_pct=10.0) for lol in (5, 15, 30, 50)]

    def cover(structure: str, **terms):
        req = SimpleNamespace(
            include_retro_agg_xl=structure == "AGGREGATE",
            include_retro_cat_xl=structure == "OCCURRENCE",
            retro_market_curves=[SimpleNamespace(structure=structure, points=points)],
            min_retro_rol_pct=None,
            max_retro_rol_pct=None,
            **terms,
        )
        rows = [row for row in _priced_candidates(subject, yelt, req, only=[(structure, 0.0, 10.0)]) if not row.get("blocked")]
        assert len(rows) == 1
        return rows[0]

    cat = cover("OCCURRENCE", cat_xl_reinstatements=1.0, cat_xl_reinstatement_pct=100.0)
    deposit = 10.0 * 0.10
    recovery = np.asarray(cat["recovery"], dtype=np.float64)
    rip = expected_reinstatement_premium(recovery, 10.0, deposit, 1.0, 1.0)
    assert float(recovery[0]) == pytest.approx(4.0)
    assert rip == pytest.approx(0.4 * deposit)
    assert cat["prem_1x"] == pytest.approx(deposit + rip)
    assert cat["capital_1x"] == pytest.approx(deposit)

    half = cover("OCCURRENCE", cat_xl_reinstatements=1.0, cat_xl_reinstatement_pct=50.0)
    assert half["prem_1x"] == pytest.approx(deposit + 0.5 * rip)

    # The second limit is not reinstated, so a year that uses two full limits pays one reinstatement, not two.
    exhausted = np.array([20.0])
    full_rip = expected_reinstatement_premium(exhausted, 10.0, deposit, 1.0, 1.0)
    assert full_rip == pytest.approx(deposit)

    agg = cover("AGGREGATE", cat_xl_reinstatements=1.0, cat_xl_reinstatement_pct=100.0)
    assert float(agg["recovery"][0]) == pytest.approx(4.0)
    assert agg["prem_1x"] == pytest.approx(deposit)
    assert agg["capital_1x"] == pytest.approx(deposit)
    assert "reinstatements" not in agg


def test_confirm_writes_cat_xl_reinstatement_terms_and_leaves_in_force_hedges_alone():
    hedge_id = "prog-syn-037"
    before = client.get(f"/api/contracts/{hedge_id}/layers").json()
    assert before

    rejected = client.post(
        "/api/optimizer/retro-apply",
        json={
            "confirmed": False,
            "layers": [
                {
                    "structure": "OCCURRENCE",
                    "attachmentM": 10.0,
                    "limitM": 25.0,
                    "linePct": 100.0,
                    "rolPct": 10.0,
                    "reinstatements": 0,
                    "reinstatementPct": 0,
                }
            ],
        },
    )
    assert rejected.status_code == 400
    assert client.get(f"/api/contracts/{hedge_id}/layers").json() == before

    created_ids: list[str] = []
    try:
        applied = client.post(
            "/api/optimizer/retro-apply",
            json={
                "confirmed": True,
                "status": "QUOTED",
                "layers": [
                    {
                        "structure": "OCCURRENCE",
                        "attachmentM": 10.0,
                        "limitM": 25.0,
                        "linePct": 100.0,
                        "rolPct": 10.0,
                        "reinstatements": 0,
                        "reinstatementPct": 0,
                    },
                    {
                        "structure": "OCCURRENCE",
                        "attachmentM": 40.0,
                        "limitM": 25.0,
                        "linePct": 50.0,
                        "rolPct": 8.0,
                        "reinstatements": 2,
                        "reinstatementPct": 50,
                    },
                    {
                        "structure": "AGGREGATE",
                        "attachmentM": 20.0,
                        "limitM": 25.0,
                        "linePct": 50.0,
                        "rolPct": 8.0,
                        "reinstatements": 3,
                        "reinstatementPct": 100,
                    },
                ],
            },
        )
        assert applied.status_code == 200, applied.text
        created = applied.json()["createdContracts"]
        created_ids = [row["programmeId"] for row in created]
        by_attachment = {row["attachment"]: row["programmeId"] for row in created}

        none = client.get(f"/api/contracts/{by_attachment[10.0]}/layers").json()
        assert none[0]["reinstatements"] == pytest.approx(0.0)
        assert none[0]["ripRate"] == pytest.approx(0.0)
        # Deposit stays the original premium. Reinstatement is a contract term, not folded into the deposit.
        assert none[0]["depositPremium"] == pytest.approx(2.5)

        two = client.get(f"/api/contracts/{by_attachment[40.0]}/layers").json()
        assert two[0]["reinstatements"] == pytest.approx(2.0)
        assert two[0]["ripRate"] == pytest.approx(0.5)
        assert two[0]["depositPremium"] == pytest.approx(2.0)

        agg = client.get(f"/api/contracts/{by_attachment[20.0]}/layers").json()
        assert agg[0]["nodeType"] == "AGG_XL"
        assert agg[0]["reinstatements"] is None
        assert agg[0]["ripRate"] is None

        # An apply that omits the terms still records the default of one reinstatement at 100%.
        omitted = client.post(
            "/api/optimizer/retro-apply",
            json={
                "confirmed": True,
                "status": "QUOTED",
                "layers": [
                    {"structure": "OCCURRENCE", "attachmentM": 15.0, "limitM": 10.0, "linePct": 100.0, "rolPct": 12.0}
                ],
            },
        )
        assert omitted.status_code == 200, omitted.text
        omitted_id = omitted.json()["createdContracts"][0]["programmeId"]
        created_ids.append(omitted_id)
        default_layer = client.get(f"/api/contracts/{omitted_id}/layers").json()[0]
        assert default_layer["reinstatements"] == pytest.approx(1.0)
        assert default_layer["ripRate"] == pytest.approx(1.0)
    finally:
        for pid in created_ids:
            client.delete(f"/api/contracts/{pid}")

    assert client.get(f"/api/contracts/{hedge_id}/layers").json() == before


def test_stack_attachments_add_the_exhaust_of_each_menu_limit_once():
    from app.engine.retro_market import RETRO_LIMITS_M, snap_quote_m, stack_attachments

    assert snap_quote_m(7.9) == 10.0
    assert snap_quote_m(7.5) == 10.0
    assert snap_quote_m(2.4) == 5.0
    assert list(RETRO_LIMITS_M) == [5.0 * i for i in range(1, 11)]
    found = stack_attachments([7.9, 20.0])
    assert found == [10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 55.0, 60.0, 65.0, 70.0]
    # 15 + 5 is not added from an exhaust seed: exhaust points are not stepped up again.
    assert 75.0 not in found
    # 10.4 snaps onto 10, so it is not a second seed.
    assert stack_attachments([10.0, 10.4]) == [10.0, 15.0, 20.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 55.0, 60.0]


def test_stack_flag_puts_exhaust_attachments_on_the_joint_menu():
    from types import SimpleNamespace

    from app.engine.retro_market import build_market_retro_items
    from app.engine.sim_generator import YeltTable

    n = 100
    annual = np.linspace(0.0, 5.0, n)
    annual[80:] = 40.0
    annual[90:] = 90.0
    yelt = YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=annual.astype(np.float64),
        content_hash="t",
    )
    req = SimpleNamespace(
        include_retro_agg_xl=True,
        include_retro_cat_xl=False,
        retro_stack_layers=False,
        retro_market_curves=[],
        min_retro_rol_pct=None,
        max_retro_rol_pct=None,
    )
    plain = build_market_retro_items(annual, yelt, req)
    req.retro_stack_layers = True
    stacked = build_market_retro_items(annual, yelt, req)
    from app.engine.retro_market import RETRO_LIMITS_M

    plain_atts = {round(it["attachment_m"], 1) for it in plain}
    stack_atts = {round(it["attachment_m"], 1) for it in stacked}
    assert set(RETRO_LIMITS_M) == {it["cover_limit_m"] for it in plain}
    assert all(att % 5 == 0 for att in plain_atts)
    assert plain_atts < stack_atts
    assert any(any(abs((a + lim) - b) <= 0.11 for a in plain_atts for lim in RETRO_LIMITS_M) for b in stack_atts)


def test_a_wider_limit_is_priced_from_its_own_loss_on_line():
    from types import SimpleNamespace

    from app.engine.retro_market import _priced_candidates, interpolate_rol_pct
    from app.engine.retro_market import DEFAULT_CURVES
    from app.engine.sim_generator import YeltTable

    n = 100
    annual = np.zeros(n, dtype=np.float64)
    annual[:30] = 20.0
    annual[:10] = 80.0
    yelt = YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=annual,
        content_hash="t",
    )
    req = SimpleNamespace(retro_market_curves=[], cat_xl_reinstatements=0, cat_xl_reinstatement_pct=0)
    rows = [
        row
        for row in _priced_candidates(
            annual, yelt, req, only=[("AGGREGATE", 10.0, 10.0), ("AGGREGATE", 10.0, 50.0)]
        )
        if not row.get("blocked")
    ]
    by_limit = {row["cover_limit_m"]: row for row in rows}
    narrow_lol = by_limit[10.0]["el_1x"] / 10.0 * 100.0
    wide_lol = by_limit[50.0]["el_1x"] / 50.0 * 100.0
    assert wide_lol < narrow_lol
    curve = DEFAULT_CURVES["AGGREGATE"]
    assert by_limit[10.0]["rol_pct"] == pytest.approx(interpolate_rol_pct(curve, narrow_lol))
    assert by_limit[50.0]["rol_pct"] == pytest.approx(interpolate_rol_pct(curve, wide_lol))
    assert by_limit[10.0]["rol_pct"] != pytest.approx(by_limit[50.0]["rol_pct"])


def test_integer_retro_stops_within_half_a_percent_of_the_best_profit():
    import highspy

    from app.engine.optimizer import OptimizerRequest, _build_highs_model

    item = {
        "layer_key": "cover",
        "programme_id": "cover",
        "direction": "EXTERNAL_RETRO",
        "status": "PLANNED",
        "current_share": 0.0,
        "limit_1x": 10.0,
        "prem_1x": 1.0,
        "net_income_1x": -1.0,
        "capital_1x": 1.0,
        "el_1x": 2.0,
        "profit_1x": 1.0,
        "region_perils": [],
        "retro_market": True,
        "retro_blocked": False,
        "retro_structure": "OCCURRENCE",
        "layer_structure": "OCCURRENCE",
        "attachment_m": 10.0,
        "attachment_1x_m": 10.0,
        "cover_limit_m": 10.0,
        "cedent_name": "Retro Market",
    }
    mat = np.zeros((1, 4), dtype=np.float64)
    req = OptimizerRequest(
        total_capital=100.0,
        max_tvar_100_m=1_000.0,
        max_tvar_250_m=1_000.0,
        min_retro_line_share=0.5,
        lock_in_force_hedges=False,
    )
    handle = _build_highs_model(req=req, items=[item], mat=mat, tail_mat=mat[:, :2])
    status, gap = handle.highs.getOptionValue("mip_rel_gap")
    assert int(status) == int(highspy.HighsStatus.kOk)
    assert float(gap) == pytest.approx(0.005)
    status, limit = handle.highs.getOptionValue("time_limit")
    assert int(status) == int(highspy.HighsStatus.kOk)
    assert float(limit) == pytest.approx(120.0)


def test_retro_tower_rejects_two_covers_on_one_band_and_allows_a_stack():
    from app.engine.optimizer import LayerParticipationBound, OptimizerRequest, _build_highs_model

    def cover(key: str, att: float, lim: float) -> dict:
        return {
            "layer_key": key,
            "programme_id": key,
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": lim,
            "prem_1x": 1.0,
            "net_income_1x": -1.0,
            "capital_1x": 1.0,
            "el_1x": 2.0,
            "profit_1x": 1.0,
            "region_perils": [],
            "retro_market": True,
            "retro_blocked": False,
            "retro_structure": "OCCURRENCE",
            "layer_structure": "OCCURRENCE",
            "attachment_m": att,
            "attachment_1x_m": att,
            "cover_limit_m": lim,
            "cedent_name": "Retro Market",
        }

    # $10m xs $10m runs to $20m. $50m xs $10m overlaps it. $10m xs $20m sits on top and only touches.
    items = [cover("narrow", 10.0, 10.0), cover("wide", 10.0, 50.0), cover("above", 20.0, 10.0)]
    mat = np.zeros((3, 8), dtype=np.float64)
    tail = mat[:, :2]

    def solve(stack: bool, keys: list[str], share: float = 0.5, floor: float = 0.5) -> str:
        req = OptimizerRequest(
            total_capital=100.0,
            max_tvar_100_m=1_000.0,
            max_tvar_250_m=1_000.0,
            retro_stack_layers=stack,
            min_retro_line_share=floor,
            lock_in_force_hedges=False,
            layer_bounds=[LayerParticipationBound(layer_key=key, min_share=share, max_share=share) for key in keys],
        )
        handle = _build_highs_model(req=req, items=items, mat=mat, tail_mat=tail)
        handle.highs.run()
        return handle.highs.modelStatusToString(handle.highs.getModelStatus())

    assert solve(True, ["narrow", "wide"]) == "Infeasible"
    assert solve(False, ["narrow", "wide"]) == "Optimal"
    assert solve(True, ["narrow", "above"]) == "Optimal"
    # With the toggle off, two covers on one band still cannot add to more than a 100% line.
    assert solve(False, ["narrow", "wide"], share=0.6) == "Infeasible"
    # The opening rule is that a bought cover is at least half the layer.
    assert solve(False, ["narrow"], share=0.2) == "Infeasible"
    assert solve(False, ["narrow"], share=0.2, floor=0.0) == "Optimal"


def test_full_line_tower_rejects_the_overlapping_50m_pair_and_allows_the_exhaust():
    """The screenshot pair: $50m xs $1.6m and $50m xs $7.9m, lines 21% and 79%.

    With the tower on and the bought-cover minimum at 100%, those two share a band, so they
    cannot both be bought. The second cover has to attach at the first exhaust, $51.6m, and
    each bought cover is the whole layer.
    """
    from app.engine.optimizer import LayerParticipationBound, OptimizerRequest, _build_highs_model

    def cover(key: str, att: float) -> dict:
        return {
            "layer_key": key,
            "programme_id": key,
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": 50.0,
            "prem_1x": 1.0,
            "net_income_1x": -1.0,
            "capital_1x": 1.0,
            "el_1x": 2.0,
            "profit_1x": 1.0,
            "region_perils": [],
            "retro_market": True,
            "retro_blocked": False,
            "retro_structure": "OCCURRENCE",
            "layer_structure": "OCCURRENCE",
            "attachment_m": att,
            "attachment_1x_m": att,
            "cover_limit_m": 50.0,
            "cedent_name": "Retro Market",
        }

    items = [cover("low", 1.6), cover("mid", 7.9), cover("above", 51.6)]
    mat = np.zeros((3, 8), dtype=np.float64)
    tail = mat[:, :2]

    def solve(keys: list[str]) -> tuple[str, bool]:
        req = OptimizerRequest(
            total_capital=100.0,
            max_tvar_100_m=1_000.0,
            max_tvar_250_m=1_000.0,
            retro_stack_layers=True,
            min_retro_line_share=1.0,
            lock_in_force_hedges=False,
            layer_bounds=[LayerParticipationBound(layer_key=key, min_share=1.0, max_share=1.0) for key in keys],
        )
        handle = _build_highs_model(req=req, items=items, mat=mat, tail_mat=tail)
        assert handle.use_milp
        handle.highs.run()
        return handle.highs.modelStatusToString(handle.highs.getModelStatus()), handle.use_milp

    assert solve(["low", "mid"])[0] == "Infeasible"
    assert solve(["low", "above"])[0] == "Optimal"
    # A 21% line is not a bought cover when the minimum is the whole layer.
    partial = OptimizerRequest(
        total_capital=100.0,
        max_tvar_100_m=1_000.0,
        max_tvar_250_m=1_000.0,
        retro_stack_layers=True,
        min_retro_line_share=1.0,
        lock_in_force_hedges=False,
        layer_bounds=[LayerParticipationBound(layer_key="low", min_share=0.21, max_share=0.21)],
    )
    handle = _build_highs_model(req=partial, items=items, mat=mat, tail_mat=tail)
    handle.highs.run()
    assert handle.highs.modelStatusToString(handle.highs.getModelStatus()) == "Infeasible"


def test_retro_tower_enforces_no_overlaps_no_gaps_and_no_ghost_bridge():
    """With retro_stack_layers=True, bought covers in a structure must form one contiguous tower.

    - Overlapping pair ($50m xs $5m + $5m xs $25m) -> Infeasible.
    - Non-overlapping pair with a gap ($10m xs $5m + $10m xs $30m) -> Infeasible.
    - Even with min_retro_line_share=0.0, a zero-weight bridge cover ($15m xs $15m at w=0) cannot
      connect a gapped pair ($10m xs $5m + $10m xs $30m) -> Infeasible.
    - Contiguous 2-layer ($50m xs $5m + $5m xs $55m) and 3-layer ($10m xs $5m + $15m xs $15m + $10m xs $30m)
      towers where each upper layer attaches where the lower exhausts -> Optimal.
    """
    from app.engine.optimizer import LayerParticipationBound, OptimizerRequest, _build_highs_model

    def cover(key: str, att: float, lim: float, structure: str = "OCCURRENCE") -> dict:
        return {
            "layer_key": key,
            "programme_id": key,
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": lim,
            "prem_1x": 1.0,
            "net_income_1x": -1.0,
            "capital_1x": 1.0,
            "el_1x": 2.0,
            "profit_1x": 1.0,
            "region_perils": [],
            "retro_market": True,
            "retro_blocked": False,
            "retro_structure": structure,
            "layer_structure": structure,
            "attachment_m": att,
            "attachment_1x_m": att,
            "cover_limit_m": lim,
            "cedent_name": "Retro Market",
        }

    items = [
        cover("c_50_xs_5", 5.0, 50.0),      # [5, 55)
        cover("c_5_xs_25", 25.0, 5.0),      # [25, 30) — overlaps [5, 55)
        cover("c_5_xs_55", 55.0, 5.0),      # [55, 60) — attaches at 55 (contiguous!)
        cover("c_10_xs_5", 5.0, 10.0),      # [5, 15)
        cover("c_15_xs_15", 15.0, 15.0),    # [15, 30) — bridges [5, 15) to [30, 40)
        cover("c_10_xs_30", 30.0, 10.0),    # [30, 40) — gapped from [5, 15) unless bridged
        cover("a_20_xs_10", 10.0, 20.0, structure="AGGREGATE"),  # independent Agg XL group
    ]
    mat = np.zeros((len(items), 8), dtype=np.float64)
    tail = mat[:, :2]

    def solve(bounds: dict[str, tuple[float, float]], *, floor: float = 0.5) -> str:
        req = OptimizerRequest(
            total_capital=100.0,
            max_tvar_100_m=1_000.0,
            max_tvar_250_m=1_000.0,
            retro_stack_layers=True,
            min_retro_line_share=floor,
            lock_in_force_hedges=False,
            layer_bounds=[
                LayerParticipationBound(layer_key=k, min_share=lo, max_share=hi) for k, (lo, hi) in bounds.items()
            ],
        )
        handle = _build_highs_model(req=req, items=items, mat=mat, tail_mat=tail)
        handle.highs.run()
        return handle.highs.modelStatusToString(handle.highs.getModelStatus())

    # Exact screenshot overlap: $50m xs $5m + $5m xs $25m must be infeasible.
    assert solve({"c_50_xs_5": (0.5, 0.5), "c_5_xs_25": (0.5, 0.5)}) == "Infeasible"
    # Contiguous 2-layer Cat XL stack ($50m xs $5m + $5m xs $55m) plus independent Agg XL layer -> Optimal.
    assert solve({"c_50_xs_5": (0.5, 0.5), "c_5_xs_55": (0.5, 0.5), "a_20_xs_10": (0.5, 0.5)}) == "Optimal"
    # Gap between [5, 15) and [30, 40) with bridge forced off -> Infeasible.
    assert solve({"c_10_xs_5": (0.5, 0.5), "c_15_xs_15": (0.0, 0.0), "c_10_xs_30": (0.5, 0.5)}) == "Infeasible"
    # Even with floor=0.0, forcing the bridge to w=0 cannot let a ghost binary y=1 connect the gap.
    assert solve({"c_10_xs_5": (0.5, 0.5), "c_15_xs_15": (0.0, 0.0), "c_10_xs_30": (0.5, 0.5)}, floor=0.0) == "Infeasible"
    # Contiguous 3-layer tower [5, 15) -> [15, 30) -> [30, 40) -> Optimal.
    assert solve({"c_10_xs_5": (0.5, 0.5), "c_15_xs_15": (0.5, 0.5), "c_10_xs_30": (0.5, 0.5)}) == "Optimal"


def test_reprice_with_tower_on_never_squashes_stacked_attachments_into_overlap():
    """Regression for Point #1 screenshot: reprice_market_retro(recenter_attachments=True)
    previously scaled attachment_m proportionally while holding limit fixed, turning a valid
    stack ($50m xs $5m + $5m xs $55m) into an overlapping pair ($50m xs $5m + $5m xs $25m),
    and _retro_market_snapshot did not save/restore attachment_m.
    """
    from types import SimpleNamespace

    from app.engine.optimizer import _restore_retro_market_snapshot, _retro_market_snapshot
    from app.engine.retro_market import reprice_market_retro, retro_tower_violations
    from app.engine.sim_generator import YeltTable

    n = 200
    base_loss = np.zeros(n, dtype=np.float64)
    base_loss[:20] = 80.0
    base_loss[20:40] = 40.0
    yelt = YeltTable(
        sim_set_id="t",
        name="t",
        event_catalog_id="t",
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.zeros(n, dtype=np.int32),
        losses=base_loss,
        content_hash="t",
    )
    items = [
        {
            "layer_key": "inwards",
            "programme_id": "inwards",
            "direction": "ASSUMED",
            "status": "BOUND",
            "current_share": 1.0,
            "limit_1x": 100.0,
            "prem_1x": 20.0,
            "el_1x": 10.0,
            "profit_1x": 10.0,
            "capital_1x": 80.0,
            "region_perils": [],
        },
        {
            "layer_key": "cat_base",
            "programme_id": "cat_base",
            "layer_name": "Retro Cat XL 50 xs 5.0",
            "programme_name": "Retro Cat XL 50 xs 5.0",
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": 50.0,
            "cover_limit_m": 50.0,
            "attachment_m": 5.0,
            "attachment_1x_m": 5.0,
            "prem_1x": 5.0,
            "el_1x": 4.0,
            "profit_1x": -1.0,
            "capital_1x": 5.0,
            "net_income_1x": -5.0,
            "retro_market": True,
            "retro_blocked": False,
            "retro_structure": "OCCURRENCE",
            "layer_structure": "OCCURRENCE",
            "region_perils": [],
        },
        {
            "layer_key": "cat_top",
            "programme_id": "cat_top",
            "layer_name": "Retro Cat XL 5 xs 55.0",
            "programme_name": "Retro Cat XL 5 xs 55.0",
            "direction": "EXTERNAL_RETRO",
            "status": "PLANNED",
            "current_share": 0.0,
            "limit_1x": 5.0,
            "cover_limit_m": 5.0,
            "attachment_m": 55.0,
            "attachment_1x_m": 55.0,
            "prem_1x": 0.5,
            "el_1x": 0.4,
            "profit_1x": -0.1,
            "capital_1x": 0.5,
            "net_income_1x": -0.5,
            "retro_market": True,
            "retro_blocked": False,
            "retro_structure": "OCCURRENCE",
            "layer_structure": "OCCURRENCE",
            "region_perils": [],
        },
    ]
    mat = np.zeros((3, n), dtype=np.float32)
    mat[0] = base_loss.astype(np.float32)
    # Simulate a low-risk Point #1 where inwards line is only 35% (large >15% 1-in-10 drop).
    low_point_w = np.array([0.35, 1.0, 1.0], dtype=np.float64)
    req_stack = SimpleNamespace(
        retro_stack_layers=True,
        retro_market_curves=[],
        cat_xl_reinstatements=1.0,
        cat_xl_reinstatement_pct=100.0,
        min_retro_rol_pct=None,
        max_retro_rol_pct=None,
    )
    snap = _retro_market_snapshot(items, mat)
    reprice_market_retro(items, mat, low_point_w, req_stack, yelt, recenter_attachments=True)
    # Tower attachments must stay intact at $5m and $55m (never squashed to $25m!).
    assert items[1]["attachment_m"] == pytest.approx(5.0)
    assert items[2]["attachment_m"] == pytest.approx(55.0)
    assert retro_tower_violations(items, low_point_w) == []

    # Even if attachments were mutated (e.g. non-tower recenter), snapshot restore must restore them.
    items[2]["attachment_m"] = 25.0
    items[2]["attachment_1x_m"] = 25.0
    items[2]["layer_name"] = "Retro Cat XL 5 xs 25.0"
    _restore_retro_market_snapshot(items, mat, snap)
    assert items[2]["attachment_m"] == pytest.approx(55.0)
    assert items[2]["attachment_1x_m"] == pytest.approx(55.0)
    assert items[2]["layer_name"] == "Retro Cat XL 5 xs 55.0"


def test_frontier_and_single_point_tower_stack_never_overlaps_or_gaps():
    """End-to-end: with retro_stack_layers=True, every single-point solve and every legal
    frontier point must have a strictly non-overlapping, contiguous retro tower per structure.
    """
    from app.engine.optimizer import OptimizerRequest, explore_efficient_frontier, solve_portfolio_optimization
    from app.services.lineage import LineageRegistry
    from app.services.seed_data import create_phase0_state
    from app.services.sim_sets import build_aligned_industry_catalog

    sim_sets, programmes = create_phase0_state(num_trials=2_000)
    yelt = next(iter(sim_sets.values()))
    ind_yelt = build_aligned_industry_catalog(yelt)
    deals = list(programmes.values())

    req = OptimizerRequest(
        mode="FORWARD_PLANNING",
        granularity="LAYER",
        objective="MAX_RETURN_ON_TVAR_250",
        total_capital=160.0,
        max_deployed_collateral=160.0,
        max_tvar_100_m=80.0,
        max_tvar_250_m=100.0,
        suggest_retro_from_market=True,
        include_retro_cat_xl=True,
        include_retro_agg_xl=True,
        retro_stack_layers=True,
        min_retro_line_share=0.5,
    )

    def _assert_clean_tower(layers_list) -> None:
        by_struct: dict[str, list[tuple[float, float]]] = {}
        for lyr in layers_list:
            by_struct.setdefault(lyr.structure, []).append((float(lyr.attachment_m), float(lyr.exhaust_m)))
        for struct, bands in by_struct.items():
            bands.sort()
            for (a0, e0), (a1, e1) in zip(bands, bands[1:]):
                assert a1 >= e0 - 1e-3, f"Overlapping {struct} layers: [{a0}, {e0}) and [{a1}, {e1})"
                assert abs(a1 - e0) <= 0.05, f"Gap in {struct} tower: [{a0}, {e0}) -> [{a1}, {e1})"

    single = solve_portfolio_optimization(
        req=req, programmes=deals, yelt=yelt, ind_yelt=ind_yelt, lineage=LineageRegistry(persist=False), all_programmes=programmes
    )
    assert single.status in ("Optimal", "Feasible")
    # Also verify single-point selected market retro deals form a clean non-overlapping contiguous tower.
    single_by_struct: dict[str, list[tuple[float, float]]] = {}
    for row in single.deals:
        if not row.layer_key.startswith("retro-mkt-") or float(row.optimal_share) <= 1e-3:
            continue
        # Key format: retro-mkt-{structure}-{limit}-xs-{attachment}
        parts = row.layer_key.split("-")
        struct_s = parts[2].upper()
        lim_v = float(parts[3])
        att_v = float(parts[5])
        single_by_struct.setdefault(struct_s, []).append((att_v, att_v + lim_v))
    for struct, bands in single_by_struct.items():
        bands.sort()
        for (a0, e0), (a1, e1) in zip(bands, bands[1:]):
            assert a1 >= e0 - 1e-3, f"Single-point overlapping {struct} layers: [{a0}, {e0}) and [{a1}, {e1})"
            assert abs(a1 - e0) <= 0.05, f"Single-point gap in {struct} tower: [{a0}, {e0}) -> [{a1}, {e1})"

    front = explore_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=6,
        all_programmes=programmes,
    )
    assert len(front.frontier) == 6
    for pt in front.frontier:
        if pt.status in ("Optimal", "Feasible") and pt.retro_stack is not None:
            assert pt.retro_stack.tower is True
            _assert_clean_tower(pt.retro_stack.layers)
