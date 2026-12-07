"""The Portfolio tab's winning point is a database row, not a process-local copy."""

from __future__ import annotations

import inspect
from datetime import datetime, timezone

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.db import database as dbmod
from app.db.database import init_engine
from app.engine.optimizer import (
    FrontierExplorerPoint,
    FrontierExplorerResponse,
    OptimizedLayerRow,
    OptimizerRequest,
    PortfolioMetricsSnapshot,
    ReturnPeriodStackRow,
)
from app.models.domain import RunManifest
from app.routes_extended import create_extended_router
from app.services.optimizer_portfolios import (
    get_portfolio_result,
    list_portfolio_results,
    register_portfolio_result_routes,
    remember_explored_portfolio,
    store_explored_portfolio,
)


def _metrics() -> PortfolioMetricsSnapshot:
    return PortfolioMetricsSnapshot(
        expected_profit_m=12.5,
        mean_roc_pct=8.0,
        deployed_collateral_m=40.0,
        gross_premium_m=10.0,
        expected_loss_m=4.0,
        el_capital_ratio=0.1,
        risk_reward_ratio=0.14,
        tvar_50_m=20.0,
        tvar_100_m=30.0,
        tvar_250_m=55.0,
        tvar_500_m=70.0,
        tvar_1000_m=90.0,
        var_100_m=25.0,
        var_250_m=40.0,
    )


def _layer() -> OptimizedLayerRow:
    return OptimizedLayerRow(
        layer_key="prog-farmers::lyr",
        programme_id="prog-farmers",
        layer_id="lyr",
        cedent_name="Farmers Group",
        programme_name="Cat XL",
        layer_name="1st",
        direction="ASSUMED",
        status="BOUND",
        region_perils=["US-FL-WS"],
        current_share=0.5,
        optimal_share=0.75,
        delta_share=0.25,
        optimal_limit_m=15.0,
        optimal_premium_m=2.25,
        optimal_el_m=0.8,
        optimal_expected_profit_m=1.45,
        co_tvar_100_m=3.0,
        co_tvar_250_m=6.0,
        co_tvar_250_pct=10.9,
        co_var_250_m=4.0,
        co_var_250_pct=7.3,
    )


def _response() -> FrontierExplorerResponse:
    point = FrontierExplorerPoint(
        point_index=0,
        target_tvar_250_m=55.0,
        status="Optimal",
        solver="HiGHS LP",
        metrics=_metrics(),
        layers=[_layer()],
        constraints=[],
        return_period_contributions=[
            ReturnPeriodStackRow(
                return_period=250,
                total_loss_m=55.0,
                by_layer={"prog-farmers::lyr": 6.0},
            )
        ],
    )
    return FrontierExplorerResponse(
        mode="CURRENT",
        granularity="LAYER",
        view="ADJUSTED",
        compute_ms=1.0,
        initial_portfolio=_metrics(),
        initial_layers=[],
        recommended_index=0,
        frontier=[point, point],
        manifest=RunManifest(
            manifest_id="m-portfolio",
            run_type="PORTFOLIO_OPTIMIZER",
            created_at=datetime.now(timezone.utc),
            input_hashes={},
            parameters={},
            output_hash="abc",
            breadcrumb=[],
        ),
    )


def test_explore_writes_the_winning_point_and_a_new_connection_reads_it(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    url = f"sqlite:///{tmp_path / 'moved.db'}"
    try:
        dbmod._engine = None
        dbmod._SessionLocal = None
        init_engine(url)

        stored = store_explored_portfolio(OptimizerRequest(), _response())
        assert stored is not None
        again = store_explored_portfolio(OptimizerRequest(), _response())
        assert again is not None
        assert again.result_id == stored.result_id
        assert len(list_portfolio_results()) == 1

        detail = get_portfolio_result(stored.result_id)
        assert detail is not None
        assert detail.point["layers"][0]["cedentName"] == "Farmers Group"
        assert detail.point["layers"][0]["optimalLimitM"] == 15.0
        assert detail.point["returnPeriodContributions"][0]["returnPeriod"] == 250
        dumped = str(detail.point)
        assert "geography" not in dumped
        assert "location" not in dumped.lower()
        # One point is stored, not the whole frontier and not a loss vector.
        assert "loss_vec" not in dumped
        assert len(detail.point["layers"]) == 1

        dbmod._engine.dispose()
        dbmod._engine = None
        dbmod._SessionLocal = None
        init_engine(url)

        rows = list_portfolio_results()
        assert [row.result_id for row in rows] == [stored.result_id]
        reread = get_portfolio_result(stored.result_id)
        assert reread is not None
        assert reread.point["layers"][0]["optimalShare"] == 0.75

        router = APIRouter()
        register_portfolio_result_routes(router)
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        listed = client.get("/api/optimizer/portfolios")
        assert listed.status_code == 200
        body = listed.json()
        assert body[0]["resultId"] == stored.result_id
        assert body[0]["label"].startswith("Expected return")
        assert "layers" not in body[0]
        opened = client.get(f"/api/optimizer/portfolios/{stored.result_id}")
        assert opened.status_code == 200
        assert opened.json()["point"]["layers"][0]["cedentName"] == "Farmers Group"

        other = tmp_path / "empty-host.db"
        dbmod._engine.dispose()
        dbmod._engine = None
        dbmod._SessionLocal = None
        init_engine(f"sqlite:///{other}")
        assert list_portfolio_results() == []
    finally:
        if dbmod._engine is not None and dbmod._engine is not original_engine:
            dbmod._engine.dispose()
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def test_explore_route_stores_after_the_result_returns():
    source = inspect.getsource(create_extended_router)
    explore = source.split("def run_frontier_explorer", 1)[1].split("def get_optimizer_baseline", 1)[0]
    assert "remember_explored_portfolio(req, result)" in explore
    assert explore.index("_run_optimizer") < explore.index("remember_explored_portfolio")


def test_a_missing_frontier_is_not_stored():
    assert remember_explored_portfolio(OptimizerRequest(), type("Empty", (), {"frontier": [], "recommended_index": 0})()) is None
