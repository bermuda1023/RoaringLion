"""Technical pricing rates live in fund settings and start at 0%."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.db import database as dbmod
from app.db.database import get_session, init_engine
from app.db.models import DeskPreferenceRecord
from app.engine.pricing_periods_fx import TechnicalPricingRequest
from app.engine.retro_market import RETRO_ENGINE_REV
from app.services.calc_dispatch import execute_calc_payload
from app.services.fund_assumptions import (
    FUND_ASSUMPTIONS_PREF_KEY,
    FundAssumptionsReadError,
    FundAssumptionsSave,
    TechnicalPricingContext,
    bind_technical_pricing_context,
    load_fund_assumptions,
    price_for_deal,
    price_technical_request,
    reset_technical_pricing_context,
    save_fund_assumptions,
    technical_context_from_payload,
    technical_result_is_out_of_date,
)
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV


@pytest.fixture
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'tech-fund.db'}")
    try:
        yield
    finally:
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def _price(**overrides):
    values = dict(
        expected_loss_m=10.0,
        allocated_capital_m=0.0,
        limit_m=100.0,
        expected_rip_m=0.0,
        expected_rip_ratio=0.0,
        quoted_rol_pct=20.0,
        deal_brokerage=0.0,
    )
    values.update(overrides)
    return price_for_deal(**values)


def test_request_defaults_are_zero_not_the_old_loads():
    req = TechnicalPricingRequest(expected_loss_m=1, allocated_capital_m=1, limit_m=1)
    assert req.target_return_on_capital == 0
    assert req.brokerage_pct == 0
    assert req.fronting_and_tax_pct == 0
    assert req.operating_expense_pct == 0
    assert req.margin_pct == 0
    assert SOLVER_ENGINE_REV == 10
    assert RETRO_ENGINE_REV == 10


def test_unsaved_settings_price_expected_loss_without_a_full_price_signal(isolated_db):
    loaded = load_fund_assumptions()
    assert loaded.technical_assumptions_saved is False
    priced = _price()
    assert priced.technical_premium_m == pytest.approx(10.0)
    assert priced.technical_rol_pct == pytest.approx(10.0)
    assert priced.rate_adequacy_pct == pytest.approx(200.0)
    assert priced.assumptions_unset is True
    assert priced.note
    assert priced.components_m["capitalCharge"] == 0
    assert priced.components_m["expectedLoss"] == pytest.approx(10.0)
    assert priced.technical_assumptions is not None
    assert priced.technical_assumptions.saved is False


def test_deal_brokerage_beats_the_central_brokerage(isolated_db):
    save_fund_assumptions(
        FundAssumptionsSave(
            target_return_on_capital=0.14,
            brokerage_pct=0.50,
            fronting_and_tax_pct=0.03,
            operating_expense_pct=0.02,
            margin_pct=0.03,
            entered_name="James",
        )
    )
    priced = _price(allocated_capital_m=40.0, quoted_rol_pct=None, deal_brokerage=0.10)
    assert priced.technical_premium_m == pytest.approx(19.0244)
    assert priced.assumptions_unset is False
    assert priced.technical_assumptions is not None
    assert priced.technical_assumptions.brokerage_pct == pytest.approx(0.10)
    assert priced.technical_assumptions.brokerage_source == "deal"
    central = _price(allocated_capital_m=40.0, quoted_rol_pct=None, deal_brokerage=None)
    assert central.technical_premium_m == pytest.approx(37.1429)
    assert central.technical_assumptions is not None
    assert central.technical_assumptions.brokerage_source == "central"


def test_saved_zero_is_a_chosen_full_price(isolated_db):
    save_fund_assumptions(
        FundAssumptionsSave(
            target_return_on_capital=0,
            brokerage_pct=0,
            fronting_and_tax_pct=0,
            operating_expense_pct=0,
            margin_pct=0,
            entered_name="James",
        )
    )
    priced = _price()
    assert priced.technical_premium_m == pytest.approx(10.0)
    assert priced.assumptions_unset is False


def test_old_yield_document_does_not_count_as_saved_technical_rates(isolated_db):
    with get_session() as db:
        db.add(
            DeskPreferenceRecord(
                pref_key=FUND_ASSUMPTIONS_PREF_KEY,
                value_json=json.dumps(
                    {
                        "collateralYieldPct": 0.04,
                        "managementFeePct": 0.01,
                        "performanceFeePct": 0.1,
                        "performanceHurdlePct": 0.05,
                    }
                ),
            )
        )
        db.commit()
    loaded = load_fund_assumptions()
    assert loaded.source == "saved"
    assert loaded.technical_assumptions_saved is False
    assert loaded.target_return_on_capital == 0
    kept = save_fund_assumptions(
        FundAssumptionsSave(collateral_yield_pct=0.05, entered_name="Desk")
    )
    assert kept.technical_assumptions_saved is False
    assert kept.collateral_yield_pct == pytest.approx(0.05)
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, FUND_ASSUMPTIONS_PREF_KEY)
        assert row is not None
        stored = json.loads(row.value_json)
    assert "targetReturnOnCapital" not in stored


def test_a_partial_technical_document_is_unreadable(isolated_db):
    with get_session() as db:
        db.add(
            DeskPreferenceRecord(
                pref_key=FUND_ASSUMPTIONS_PREF_KEY,
                value_json=json.dumps({"targetReturnOnCapital": 0.14, "collateralYieldPct": 0}),
            )
        )
        db.commit()
    with pytest.raises(FundAssumptionsReadError):
        load_fund_assumptions()


def test_omitted_api_rates_use_settings_and_an_explicit_brokerage_stays(isolated_db, tmp_path):
    from app.main import app

    init_engine(f"sqlite:///{tmp_path / 'tech-fund.db'}")
    save_fund_assumptions(
        FundAssumptionsSave(
            brokerage_pct=0.25,
            target_return_on_capital=0,
            fronting_and_tax_pct=0,
            operating_expense_pct=0,
            margin_pct=0,
            entered_name="James",
        )
    )
    client = TestClient(app)
    omitted = client.post(
        "/api/pricing/technical",
        json={"expectedLossM": 10, "allocatedCapitalM": 0, "limitM": 100},
    )
    assert omitted.status_code == 200
    body = omitted.json()
    assert body["technicalPremiumM"] == pytest.approx(13.3333)
    assert body["technicalAssumptions"]["brokerageSource"] == "central"
    assert body["assumptionsUnset"] is False
    explicit = client.post(
        "/api/pricing/technical",
        json={"expectedLossM": 10, "allocatedCapitalM": 0, "limitM": 100, "brokeragePct": 0.05},
    )
    assert explicit.status_code == 200
    explicit_body = explicit.json()
    assert explicit_body["technicalPremiumM"] == pytest.approx(10.5263)
    assert explicit_body["technicalAssumptions"]["brokerageSource"] == "request"
    one_off = price_technical_request(
        TechnicalPricingRequest(
            expected_loss_m=10,
            allocated_capital_m=0,
            limit_m=100,
            target_return_on_capital=0.14,
            fronting_and_tax_pct=0.03,
            operating_expense_pct=0.02,
            margin_pct=0.03,
        )
    )
    assert one_off.technical_assumptions is not None
    assert one_off.technical_assumptions.target_return_on_capital == pytest.approx(0.14)
    assert one_off.assumptions_unset is False


def test_a_worker_payload_without_technical_rates_is_an_error():
    with pytest.raises(FundAssumptionsReadError):
        technical_context_from_payload({})
    with pytest.raises(FundAssumptionsReadError):
        execute_calc_payload({"operation": "programme_dag", "yelt": {}, "programme": {}})


def test_bound_rates_are_the_ones_used(isolated_db):
    ctx = TechnicalPricingContext(
        target_return_on_capital=0.14,
        brokerage_pct=0.50,
        fronting_and_tax_pct=0.03,
        operating_expense_pct=0.02,
        margin_pct=0.03,
        saved=True,
    )
    token = bind_technical_pricing_context(ctx)
    try:
        priced = _price(allocated_capital_m=40.0, quoted_rol_pct=None, deal_brokerage=0.10)
    finally:
        reset_technical_pricing_context(token)
    assert priced.technical_premium_m == pytest.approx(19.0244)
    assert technical_result_is_out_of_date(None, ctx) is True
    assert technical_result_is_out_of_date(ctx.record(), ctx) is False
    changed = TechnicalPricingContext(
        target_return_on_capital=0.0,
        brokerage_pct=0.50,
        fronting_and_tax_pct=0.03,
        operating_expense_pct=0.02,
        margin_pct=0.03,
        saved=True,
    )
    assert technical_result_is_out_of_date(ctx.record(), changed) is True
