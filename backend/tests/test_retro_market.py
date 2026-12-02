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
