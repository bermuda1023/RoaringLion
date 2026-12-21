"""Fund yield and fee settings are 0% until saved, and a read failure is an error."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import database as dbmod
from app.db.database import get_session, init_engine
from app.db.models import DeskPreferenceRecord
from app.engine.allocation import RetroAllocationRequest
from app.engine.optimizer import OptimizerRequest
from app.services.fund_assumptions import (
    FUND_ASSUMPTIONS_PREF_KEY,
    FundAssumptionsReadError,
    FundAssumptionsSave,
    load_fund_assumptions,
    result_is_out_of_date,
    save_fund_assumptions,
)


@pytest.fixture
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'fund.db'}")
    try:
        yield
    finally:
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def test_missing_fund_assumptions_are_zero(isolated_db):
    loaded = load_fund_assumptions()
    assert loaded.source == "default"
    assert loaded.collateral_yield_pct == 0
    assert loaded.management_fee_pct == 0
    assert loaded.performance_fee_pct == 0
    assert loaded.performance_hurdle_pct == 0
    assert loaded.net_yield_pct == 0
    assert OptimizerRequest().collateral_yield_pct == 0
    assert OptimizerRequest().management_fee_pct == 0
    assert RetroAllocationRequest().collateral_yield_pct == 0
    assert RetroAllocationRequest().amf_pct == 0
    assert RetroAllocationRequest().perf_fee_pct == 0
    assert RetroAllocationRequest().perf_hurdle_pct == 0


def test_save_records_an_unverified_name_and_marks_old_results(isolated_db):
    saved = save_fund_assumptions(
        FundAssumptionsSave(
            collateral_yield_pct=0.045,
            management_fee_pct=0.015,
            performance_fee_pct=0.15,
            performance_hurdle_pct=0.08,
            entered_name="James",
        )
    )
    assert saved.source == "saved"
    assert saved.net_yield_pct == pytest.approx(0.03)
    assert saved.history[0].entered_name == "James"
    assert saved.history[0].name_unverified is True
    assert result_is_out_of_date(None, saved) is True
    assert result_is_out_of_date(
        {
            "collateralYieldPct": 0.045,
            "managementFeePct": 0.015,
            "performanceFeePct": 0.15,
            "performanceHurdlePct": 0.08,
        },
        saved,
    ) is False


def test_unreadable_settings_are_an_error(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("disk")

    monkeypatch.setattr("app.services.fund_assumptions.get_session", _boom)
    with pytest.raises(FundAssumptionsReadError):
        load_fund_assumptions()


def test_settings_route_round_trip(isolated_db, tmp_path):
    from app.main import app

    init_engine(f"sqlite:///{tmp_path / 'fund.db'}")
    client = TestClient(app)
    first = client.get("/api/settings/fund-assumptions")
    assert first.status_code == 200
    assert first.json()["source"] == "default"
    assert first.json()["netYieldPct"] == 0
    saved = client.put(
        "/api/settings/fund-assumptions",
        json={
            "collateralYieldPct": 0.02,
            "managementFeePct": 0.005,
            "performanceFeePct": 0,
            "performanceHurdlePct": 0,
            "enteredName": "Desk",
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["source"] == "saved"
    assert body["netYieldPct"] == pytest.approx(0.015)
    assert body["history"][0]["nameNote"].startswith("Name entered, unverified")
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, FUND_ASSUMPTIONS_PREF_KEY)
        assert row is not None
        assert "0.02" in row.value_json
