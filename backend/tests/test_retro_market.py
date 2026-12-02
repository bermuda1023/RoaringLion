"""Retro market curve pricing and the optional optimizer buy."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.retro_market import aggregate_recovery, interpolate_rol_pct, occurrence_recovery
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
