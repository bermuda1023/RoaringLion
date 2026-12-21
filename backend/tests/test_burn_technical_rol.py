"""Burn's recommended technical rate uses the technical-price function, not a 1.45 load."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.engine.burn_cost import (
    BurnCostRequest,
    TechnicalLayerBasis,
    evaluate_burning_cost,
    recommended_technical_from_blended,
    technical_basis_from_layers,
)
from app.services.fund_assumptions import (
    TechnicalPricingContext,
    bind_technical_pricing_context,
    price_for_deal,
    reset_technical_pricing_context,
)
from app.services.lineage import LineageRegistry
from test_math_audit_batch3 import _deal


def _bind(ctx: TechnicalPricingContext):
    token = bind_technical_pricing_context(ctx)
    return token


def _unsaved_central_brokerage():
    return TechnicalPricingContext(
        target_return_on_capital=0.0,
        brokerage_pct=0.50,
        fronting_and_tax_pct=0.0,
        operating_expense_pct=0.0,
        margin_pct=0.0,
        saved=False,
    )


def _saved_loads():
    return TechnicalPricingContext(
        target_return_on_capital=0.14,
        brokerage_pct=0.50,
        fronting_and_tax_pct=0.03,
        operating_expense_pct=0.02,
        margin_pct=0.03,
        saved=True,
    )


def test_blended_loss_uses_the_technical_price_not_a_145_load():
    token = _bind(_unsaved_central_brokerage())
    try:
        priced = recommended_technical_from_blended(
            10.0,
            [TechnicalLayerBasis(limit_m=100.0, brokerage_pct=0.10, modelled_el_m=8.0)],
        )
        direct = price_for_deal(
            expected_loss_m=10.0,
            allocated_capital_m=0.0,
            limit_m=100.0,
            expected_rip_m=0.0,
            expected_rip_ratio=0.0,
            quoted_rol_pct=None,
            deal_brokerage=0.10,
        )
    finally:
        reset_technical_pricing_context(token)

    assert priced is not None
    assert priced.premium_m == pytest.approx(direct.technical_premium_m)
    assert round(priced.rol_pct, 3) == direct.technical_rol_pct
    # 10 / (1 - 0.10) = 11.1111, so the rate on a limit of 100 is 11.111%.
    # The removed load was 10 * 1.45 / 100 = 14.5%.
    assert priced.rol_pct == pytest.approx(11.111, abs=0.001)
    assert abs(priced.rol_pct - 14.5) > 1.0
    assert priced.premium_m == pytest.approx(11.1111, abs=0.001)
    assert priced.unset is True
    assert priced.note is not None and "not a full technical price" in priced.note
    assert priced.assumptions["brokeragePct"] == pytest.approx(0.10)
    assert priced.assumptions["brokerageSource"] == "deal"
    assert priced.components["expectedLoss"] == pytest.approx(10.0)
    assert priced.components["capitalCharge"] == 0.0


def test_two_layers_differ_from_the_technical_price_only_by_expected_loss():
    token = _bind(_saved_loads())
    try:
        layers = [
            TechnicalLayerBasis(
                limit_m=60.0,
                brokerage_pct=0.10,
                allocated_capital_m=20.0,
                expected_rip_ratio=0.10,
                modelled_el_m=6.0,
            ),
            TechnicalLayerBasis(
                limit_m=40.0,
                brokerage_pct=0.0,
                allocated_capital_m=10.0,
                expected_rip_ratio=0.0,
                modelled_el_m=4.0,
            ),
        ]
        # Modelled total is 10. Blended is 5, so each layer keeps 50% of its modelled loss.
        priced = recommended_technical_from_blended(5.0, layers)
        first = price_for_deal(
            expected_loss_m=3.0,
            allocated_capital_m=20.0,
            limit_m=60.0,
            expected_rip_m=0.0,
            expected_rip_ratio=0.10,
            quoted_rol_pct=None,
            deal_brokerage=0.10,
        )
        second = price_for_deal(
            expected_loss_m=2.0,
            allocated_capital_m=10.0,
            limit_m=40.0,
            expected_rip_m=0.0,
            expected_rip_ratio=0.0,
            quoted_rol_pct=None,
            deal_brokerage=0.0,
        )
    finally:
        reset_technical_pricing_context(token)

    assert priced is not None
    assert priced.premium_m == pytest.approx(first.technical_premium_m + second.technical_premium_m)
    assert priced.rol_pct == pytest.approx(priced.premium_m)
    assert priced.components["expectedLoss"] == pytest.approx(5.0)
    assert priced.components["allocatedCapital"] == pytest.approx(30.0)
    assert priced.unset is False
    assert priced.note is None
    assert priced.assumptions["brokerageSource"] == "deal"
    assert priced.assumptions["targetReturnOnCapital"] == pytest.approx(0.14)
    assert 0.0 < priced.assumptions["brokeragePct"] < 0.10


def test_no_limit_or_no_modelled_loss_leaves_the_rate_unknown():
    token = _bind(_unsaved_central_brokerage())
    try:
        assert recommended_technical_from_blended(10.0, []) is None
        programme = _deal([], [], limit=100.0, signed_line=1.0)
        unknown = evaluate_burning_cost(
            BurnCostRequest(programme_id="p", start_year=2024, end_year=2024, modelled_el=None),
            programme,
            LineageRegistry(persist=False),
            technical_layers=[TechnicalLayerBasis(limit_m=100.0, brokerage_pct=0.10, modelled_el_m=10.0)],
        )
        known = evaluate_burning_cost(
            BurnCostRequest(
                programme_id="p",
                start_year=2024,
                end_year=2024,
                modelled_el=10.0,
                credibility_weight_burn=0.0,
            ),
            programme,
            LineageRegistry(persist=False),
            technical_layers=[TechnicalLayerBasis(limit_m=100.0, brokerage_pct=0.10, modelled_el_m=10.0)],
        )
    finally:
        reset_technical_pricing_context(token)

    assert unknown.recommended_technical_rol_pct is None
    assert unknown.recommended_technical_premium_m is None
    assert unknown.recommended_technical_note is None
    assert known.credibility_blended_el_m == pytest.approx(10.0)
    assert known.recommended_technical_rol_pct == pytest.approx(11.111, abs=0.001)
    assert known.recommended_technical_assumptions_unset is True
    assert "not a full technical price" in (known.recommended_technical_note or "")


def test_basis_keeps_the_brokerage_the_technical_price_used():
    recorded = SimpleNamespace(
        our_limit=50.0,
        brokerage_pct=0.10,
        technical_assumptions={"brokeragePct": 0.0, "brokerageSource": "deal"},
        technical_components={"allocatedCapital": 25.0, "lessExpectedRip": -1.5},
        technical_price=15.0,
        our_premium=20.0,
        expected_rip=2.0,
        expected_loss=8.0,
    )
    basis = technical_basis_from_layers([recorded], hedge=False)
    assert len(basis) == 1
    assert basis[0].brokerage_pct == 0.0
    assert basis[0].allocated_capital_m == pytest.approx(25.0)
    assert basis[0].expected_rip_ratio == pytest.approx(0.1)
    assert basis[0].limit_m == pytest.approx(50.0)
    assert basis[0].modelled_el_m == pytest.approx(8.0)

    stored = SimpleNamespace(
        our_limit=50.0,
        brokerage_pct=0.10,
        technical_assumptions=None,
        technical_components=None,
        technical_price=None,
        our_premium=5.0,
        expected_rip=0.0,
        expected_loss=3.0,
    )
    assert technical_basis_from_layers([stored], hedge=True)[0].brokerage_pct == 0.0
    assert technical_basis_from_layers([stored], hedge=False)[0].brokerage_pct == pytest.approx(0.10)
    blank = SimpleNamespace(our_limit=None, brokerage_pct=0.10)
    assert technical_basis_from_layers([blank], hedge=False) == []
