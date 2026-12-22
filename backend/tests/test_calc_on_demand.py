"""Calculations run when a screen needs them, and a repeat view reuses the result."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models.domain import (
    CdfPoint,
    HedgeAccretionSummary,
    PortfolioHedgeComparisonResponse,
    PortfolioRollupResponse,
    RunManifest,
    ViewOfRisk,
)
from app.services.audit_trail import describe_changes
from fastapi.testclient import TestClient

from app.db import database as dbmod
from app.db.database import init_engine
from app.main import app
from app.services.calc_cache import (
    calculation,
    clear_result_cache,
    mark_results_stale,
    result_key,
    serve_cached,
    suppress_routine_records,
)
@pytest.fixture
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'calc.db'}")
    try:
        yield
    finally:
        if dbmod._engine is not None:
            dbmod._engine.dispose()
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def _client() -> TestClient:
    return TestClient(app)


def _events(client: TestClient, **params) -> dict:
    response = client.get("/api/audit/events", params={"limit": 50, **params})
    assert response.status_code == 200, response.text
    return response.json()


def _manifest(run_type: str) -> RunManifest:
    return RunManifest(
        manifest_id=f"man-{run_type.lower()}",
        run_type=run_type,
        created_at=datetime.now(timezone.utc),
        input_hashes={"book": "x"},
        parameters={},
        output_hash="abc",
        breadcrumb=[],
    )


def _comparison(roc: float) -> PortfolioHedgeComparisonResponse:
    rollup = PortfolioRollupResponse(
        portfolio_id="fund",
        portfolio_name="Fund",
        view=ViewOfRisk.ADJUSTED,
        currency="USD",
        num_trials=1,
        compute_ms=1,
        total_capital=160,
        deployed_collateral=1,
        gross_premium=1,
        expected_rip=0,
        expected_loss=0,
        expected_profit=1,
        mean_roc_pct=roc,
        no_event_roc_pct=roc,
        break_even_prob_pct=50,
        portfolio_var_250=1,
        portfolio_tvar_250=1,
        cotvar_sum_check_diff=0,
        cdf_curve=[CdfPoint(cumulative_prob=1, roc_pct=roc)],
        quantiles={"mean": roc},
        guidelines=[],
        layer_allocations=[],
        manifest=_manifest("PORTFOLIO_ROLLUP"),
    )
    return PortfolioHedgeComparisonResponse(
        with_hedges=rollup,
        without_hedges=rollup,
        accretion=HedgeAccretionSummary(
            has_hedges=False,
            hedge_layer_count=0,
            hedge_premium_m=0,
            expected_hedge_recovery_m=0,
            net_hedge_cost_m=0,
            delta_expected_profit_m=0,
            delta_mean_roc_pct=0,
            delta_no_event_roc_pct=0,
            delta_break_even_prob_pct=0,
            delta_var_250_m=0,
            delta_tvar_250_m=0,
            tvar_250_reduction_m=0,
            gross_return_on_tvar_pct=roc,
            net_return_on_tvar_pct=roc,
            delta_return_on_tvar_pct=0,
            guidelines_breached_without=0,
            guidelines_breached_with=0,
            is_accretive=False,
            accretion_verdict="No Active Hedges",
            accretion_reason="test",
        ),
        manifest=_manifest("PORTFOLIO_HEDGE_COMPARISON"),
    )


def test_status_words_match_the_deal_screen():
    changes = describe_changes(
        {"layer-1": {"label": "Aggregate XL — 10m xs 20m", "params": {"status": "QUOTED"}}},
        {"layer-1": {"label": "Aggregate XL — 10m xs 20m", "params": {"status": "NTU"}}},
    )
    assert [(change.before, change.after) for change in changes] == [("Quoted", "NTU")]


def test_a_repeat_view_reuses_the_result_until_the_book_changes():
    clear_result_cache()
    calls: list[float] = []

    def compute(capital: float) -> float:
        calls.append(capital)
        return capital + 1

    first = result_key("portfolio_hedge_comparison", {"capital": 160, "book": "a"})
    assert serve_cached(first, lambda: compute(160)) == 161
    assert serve_cached(first, lambda: compute(160)) == 161
    assert calls == [160]
    mark_results_stale()
    changed = result_key("portfolio_hedge_comparison", {"capital": 160, "book": "b"})
    assert serve_cached(changed, lambda: compute(200)) == 201
    assert calls == [160, 200]


def test_a_nested_rollup_is_not_its_own_routine_row(isolated_db):
    from app.services.lineage import LineageRegistry

    registry = LineageRegistry(persist=True)
    with calculation("Opened Portfolio Returns"):
        with suppress_routine_records():
            registry.record_manifest(
                run_type="PORTFOLIO_ROLLUP",
                input_hashes={"side": "gross"},
                parameters={},
                output_payload={"side": "gross"},
                breadcrumb=[],
            )
            registry.record_manifest(
                run_type="PORTFOLIO_ROLLUP",
                input_hashes={"side": "net"},
                parameters={},
                output_payload={"side": "net"},
                breadcrumb=[],
            )
        registry.record_manifest(
            run_type="PORTFOLIO_HEDGE_COMPARISON",
            input_hashes={"book": "fund"},
            parameters={},
            output_payload={"book": "fund"},
            breadcrumb=[],
        )
    page = _events(_client(), group="routine")
    assert page["total"] == 1
    assert page["items"][0]["eventType"] == "PORTFOLIO_HEDGE_COMPARISON"
    assert page["items"][0]["summary"] == "Opened Portfolio Returns"


def test_opening_portfolio_twice_calculates_once_and_a_status_change_does_not(isolated_db, monkeypatch):
    clear_result_cache()
    calls = {"comparison": 0, "allocation": 0, "backtest": 0}

    def comparison(**_kwargs):
        calls["comparison"] += 1
        from app.main import LINEAGE

        LINEAGE.record_manifest(
            run_type="PORTFOLIO_HEDGE_COMPARISON",
            input_hashes={"n": str(calls["comparison"])},
            parameters={},
            output_payload={"n": calls["comparison"]},
            breadcrumb=[],
        )
        return _comparison(float(calls["comparison"]))

    def allocation(**_kwargs):
        calls["allocation"] += 1
        raise AssertionError("retro allocation started")

    def backtest(**_kwargs):
        calls["backtest"] += 1
        raise AssertionError("backtest started")

    monkeypatch.setattr("app.main.dispatch_portfolio_hedge_comparison", comparison)
    monkeypatch.setattr("app.routes_extended.dispatch_gross_net_allocation", allocation)
    monkeypatch.setattr("app.routes_extended.run_all_direction_backtest", backtest)
    client = _client()
    try:
        first = client.get("/api/portfolio/comparison?totalCapital=160")
        second = client.get("/api/portfolio/comparison?totalCapital=160")
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert calls == {"comparison": 1, "allocation": 0, "backtest": 0}
        assert first.json()["withHedges"]["meanRocPct"] == second.json()["withHedges"]["meanRocPct"]
        routine = _events(client, group="routine")
        assert routine["total"] == 1
        assert routine["items"][0]["summary"] == "Opened Portfolio Returns"
        assert routine["items"][0]["eventType"] == "PORTFOLIO_HEDGE_COMPARISON"

        assert client.get("/api/benchmarks").status_code == 200
        assert client.get("/api/audit/events?group=business&limit=1").status_code == 200
        assert calls["comparison"] == 1

        created = client.post(
            "/api/contracts",
            json={
                "cedentName": "Gulfstar",
                "programmeName": "Gulfstar Aggregate",
                "treatyYear": 2027,
                "renewalPeriod": "J27",
                "status": "QUOTED",
                "limit": 10,
                "attachment": 20,
                "depositPremium": 2,
                "layers": [
                    {"layerCode": "L1", "name": "Aggregate XL", "limit": 10, "attachment": 20, "depositPremium": 2, "signedLine": 1}
                ],
            },
        )
        assert created.status_code == 200, created.text
        deal = created.json()
        layer = client.get(f"/api/contracts/{deal['programmeId']}/layers").json()[0]
        saved = client.put(
            f"/api/contracts/{deal['programmeId']}/layers",
            json={"expectedVersion": deal["version"], "layers": [{"nodeId": layer["nodeId"], "status": "NTU"}]},
        )
        assert saved.status_code == 200, saved.text
        assert calls == {"comparison": 1, "allocation": 0, "backtest": 0}
        assert _events(client, group="routine")["total"] == 1
        status = _events(client, group="business", eventType="STATUS_CHANGE", programmeId=deal["programmeId"])
        assert status["total"] == 1
        assert status["items"][0]["summary"].startswith("Status ")
        assert any(change["before"] == "Quoted" and change["after"] == "NTU" for change in status["items"][0]["changes"])
        edited = _events(client, group="business", eventType="LAYER_EDIT", programmeId=deal["programmeId"])
        assert edited["total"] == 0

        third = client.get("/api/portfolio/comparison?totalCapital=160")
        assert third.status_code == 200, third.text
        assert calls["comparison"] == 2
        assert third.json()["withHedges"]["meanRocPct"] == 2
        assert third.json()["withHedges"]["meanRocPct"] != first.json()["withHedges"]["meanRocPct"]
        assert _events(client, group="routine")["total"] == 2
    finally:
        clear_result_cache()
