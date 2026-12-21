"""Rate change is a comparison of stored premium, ROL, limit, and modelled EL."""

from __future__ import annotations

from app.models.domain import NodeViewMetrics, PricingEconomics
from app.models.enums import NodeType, ViewOfRisk
from app.models.phase1 import ContractLayer
from app.services.rate_change import (
    RateChangeLayer,
    apply_rate_change_basis,
    compare_rate_change,
    layer_rate_points,
)

def _layer(
    layer_id: str,
    *,
    el_pct: float | None,
    rol_pct: float,
    limit: float = 100.0,
    attachment: float = 50.0,
    label: str | None = None,
) -> RateChangeLayer:
    premium = limit * rol_pct / 100.0
    el_m = None if el_pct is None else limit * el_pct / 100.0
    return RateChangeLayer(
        layer_id=layer_id,
        label=label or layer_id,
        limit_m=limit,
        attachment_m=attachment,
        premium_m=premium,
        rol_pct=rol_pct,
        el_m=el_m,
        el_pct=el_pct,
        el_basis=None if el_m is None else "LAYER",
    )


def _method(view, method_id: str):
    return next(method for method in view.methods if method.method_id == method_id)


def test_curve_reads_this_years_el_on_last_years_line():
    prior = [
        _layer("p1", el_pct=10.0, rol_pct=20.0),
        _layer("p2", el_pct=30.0, rol_pct=40.0),
    ]
    current = [
        _layer("c1", el_pct=20.0, rol_pct=36.0, limit=50.0),
        _layer("c2", el_pct=40.0, rol_pct=50.0, limit=10.0),
        _layer("c3", el_pct=None, rol_pct=15.0, limit=20.0),
    ]
    view = compare_rate_change(current, prior, view="ADJUSTED")
    curve = _method(view, "curve-interpolation")
    inside = next(row for row in curve.layers if row.layer_id == "c1")
    outside = next(row for row in curve.layers if row.layer_id == "c2")
    missing = next(row for row in curve.layers if row.layer_id == "c3")

    assert inside.in_headline is True
    assert inside.theoretical_rol_pct == 30.0
    assert inside.theoretical_premium_m == 15.0
    assert inside.premium_m == 18.0
    assert inside.rate_change_pct == 20.0
    assert curve.programme_rate_change_pct == 20.0
    assert curve.this_year_premium_m == 18.0
    assert curve.theoretical_premium_m == 15.0
    assert curve.premium_gap_m == 3.0
    assert "1 of 2 layers" in curve.note

    assert outside.in_headline is False
    assert outside.theoretical_rol_pct == 40.0
    assert "Outside last year's EL range" in (outside.note or "")
    assert missing.el_pct is None
    assert missing.theoretical_premium_m is None
    assert missing.in_headline is False
    power = _method(view, "power-curve")
    assert power.primary is True
    assert curve.primary is False
    assert view.headline_pct == power.programme_rate_change_pct


def test_single_prior_point_holds_rol_flat_and_says_so():
    view = compare_rate_change(
        [_layer("c1", el_pct=12.0, rol_pct=22.0, limit=40.0)],
        [_layer("p1", el_pct=8.0, rol_pct=18.0, limit=25.0)],
        view="UNADJUSTED",
    )
    curve = _method(view, "curve-interpolation")
    row = curve.layers[0]
    assert row.in_headline is True
    assert row.theoretical_rol_pct == 18.0
    assert row.theoretical_premium_m == 7.2
    assert "single EL point" in (row.note or "")
    assert len(view.prior_curve) == 2
    assert {point.rol_pct for point in view.prior_curve} == {18.0}


def test_power_curve_follows_a_square_root_fit():
    # ROL% = sqrt(10) * sqrt(EL%). (10, 10) and (40, 20) sit on that line.
    prior = [
        _layer("p1", el_pct=10.0, rol_pct=10.0),
        _layer("p2", el_pct=40.0, rol_pct=20.0),
    ]
    current = [_layer("c1", el_pct=10.0 * 2.0, rol_pct=20.0)]
    view = compare_rate_change(current, prior, view="ADJUSTED")
    power = _method(view, "power-curve")
    row = power.layers[0]
    assert row.theoretical_rol_pct == 14.1421
    assert row.in_headline is True
    assert power.programme_rate_change_pct is not None
    assert len(view.power_curve) > 2


def test_power_curve_does_not_mix_occurrence_with_aggregate():
    """35 xs 95 occurrence against last year's occurrence 50 xs 80 and aggregate 35 xs 95.

    Pooling those prior layers fits a line and extrapolates to about -20%. That is not
    the same exposure basis in both years, so it is not the headline.
    """
    current = _layer(
        "occ-35-95",
        el_pct=6.4609,
        rol_pct=22.2857,
        limit=35.0,
        attachment=95.0,
        label="35 xs 95 occurrence",
    ).model_copy(update={"exposure_basis": "OCC_XL"})
    prior_occ = _layer(
        "occ-50-80",
        el_pct=3.6692,
        rol_pct=27.0,
        limit=50.0,
        attachment=80.0,
        label="50 xs 80 occurrence",
    ).model_copy(update={"exposure_basis": "OCC_XL"})
    prior_agg = _layer(
        "agg-35-95",
        el_pct=0.9254,
        rol_pct=25.0,
        limit=35.0,
        attachment=95.0,
        label="35 xs 95 aggregate",
    ).model_copy(update={"exposure_basis": "AGG_XL"})

    pooled = compare_rate_change(
        [current.model_copy(update={"exposure_basis": ""})],
        [
            prior_occ.model_copy(update={"exposure_basis": ""}),
            prior_agg.model_copy(update={"exposure_basis": ""}),
        ],
        view="ADJUSTED",
    )
    pooled_rate = _method(pooled, "power-curve").programme_rate_change_pct
    assert pooled_rate is not None
    assert abs(pooled_rate - (-20.03)) < 0.15

    split = compare_rate_change([current], [prior_occ, prior_agg], view="ADJUSTED")
    power = _method(split, "power-curve")
    assert power.programme_rate_change_pct is None
    assert power.layers[0].in_headline is False
    assert "cannot be calculated" in (power.layers[0].note or "")
    marked, headline, _label, unavailable = apply_rate_change_basis(split, "power-curve")
    assert marked.headline_pct is None
    assert headline is None
    assert unavailable is not None and "cannot be calculated" in unavailable
    assert _method(split, "same-attachment").programme_rate_change_pct is None


def test_power_curve_needs_two_distinct_positive_points():
    view = compare_rate_change(
        [_layer("c1", el_pct=10.0, rol_pct=12.0)],
        [_layer("p1", el_pct=10.0, rol_pct=12.0)],
        view="ADJUSTED",
    )
    power = _method(view, "power-curve")
    assert power.programme_rate_change_pct is None
    assert "two prior layers" in power.note


def test_matched_el_uses_the_nearest_prior_rol_and_shows_the_gap():
    prior = [
        _layer("p-low", el_pct=10.0, rol_pct=20.0, attachment=40.0),
        _layer("p-high", el_pct=30.0, rol_pct=40.0, attachment=80.0),
    ]
    current = [_layer("c1", el_pct=12.0, rol_pct=25.0, limit=80.0, attachment=40.0)]
    view = compare_rate_change(current, prior, view="ADJUSTED")
    matched = _method(view, "matched-el")
    row = matched.layers[0]
    assert row.matched_label == "p-low"
    assert row.el_gap_pts == 2.0
    assert row.theoretical_rol_pct == 20.0
    assert row.theoretical_premium_m == 16.0
    assert row.premium_m == 20.0
    assert row.rate_change_pct == 25.0
    assert "2.00 pts" in (row.note or "")


def test_same_attachment_ignores_el_and_skips_a_moved_attachment():
    prior = [
        _layer("p1", el_pct=10.0, rol_pct=20.0, attachment=50.0, limit=25.0),
        _layer("p2", el_pct=30.0, rol_pct=12.0, attachment=90.0),
    ]
    current = [
        _layer("same", el_pct=99.0, rol_pct=25.0, attachment=50.0, limit=40.0),
        _layer("moved", el_pct=10.0, rol_pct=25.0, attachment=55.0, limit=40.0),
    ]
    adjusted = compare_rate_change(current, prior, view="ADJUSTED")
    unadjusted = compare_rate_change(
        [
            _layer("same", el_pct=1.0, rol_pct=25.0, attachment=50.0, limit=40.0),
            _layer("moved", el_pct=None, rol_pct=25.0, attachment=55.0, limit=40.0),
        ],
        [
            _layer("p1", el_pct=4.0, rol_pct=20.0, attachment=50.0, limit=25.0),
            _layer("p2", el_pct=8.0, rol_pct=12.0, attachment=90.0),
        ],
        view="UNADJUSTED",
    )
    adj = _method(adjusted, "same-attachment")
    unadj = _method(unadjusted, "same-attachment")
    assert adj.independent_of_uplift is True
    assert adj.uses_expected_loss is False
    assert adj.programme_rate_change_pct == unadj.programme_rate_change_pct == 25.0
    same = next(row for row in adj.layers if row.layer_id == "same")
    moved = next(row for row in adj.layers if row.layer_id == "moved")
    assert same.in_headline is True
    assert same.theoretical_premium_m == 8.0
    assert "Limits differ" in (same.note or "")
    assert moved.in_headline is False
    assert "No prior layer at this attachment" in (moved.note or "")
    assert _method(adjusted, "curve-interpolation").programme_rate_change_pct != _method(
        unadjusted, "curve-interpolation"
    ).programme_rate_change_pct


def test_zero_prior_rol_is_not_a_rate():
    view = compare_rate_change(
        [_layer("c1", el_pct=10.0, rol_pct=15.0)],
        [_layer("p1", el_pct=10.0, rol_pct=0.0)],
        view="ADJUSTED",
    )
    curve = _method(view, "curve-interpolation")
    assert curve.layers[0].in_headline is False
    assert curve.programme_rate_change_pct is None


def test_layer_points_use_priced_loss_on_line_and_do_not_invent_a_zero_line():
    commercial = ContractLayer(
        node_id="lyr-1",
        label="1st",
        node_type="OCC_XL",
        limit=100.0,
        attachment=40.0,
        deposit_premium=20.0,
        rol=0.20,
        written_line=0.5,
        signed_line=0.5,
        expected_loss=999.0,
        linked_pricing_node_id="px-1",
    )
    zero_line = ContractLayer(
        node_id="lyr-0",
        label="Zero line",
        node_type="OCC_XL",
        limit=50.0,
        attachment=10.0,
        deposit_premium=5.0,
        rol=0.10,
        written_line=0.0,
        signed_line=0.0,
        expected_loss=0.0,
    )
    pricing = PricingEconomics(
        source="LINKED",
        contract_id="prog",
        contract_code="RL",
        contract_name="Tower",
        layer_node_id="lyr-1",
        layer_label="1st",
        limit=100.0,
        premium=20.0,
        written_line=0.5,
        signed_line=0.5,
        our_premium=10.0,
        brokerage_pct=0.1,
        brokerage=1.0,
        net_premium=9.0,
        expected_loss=4.0,
        expected_rip=0.0,
        expected_profit=6.0,
        loss_on_line=0.08,
        rol=0.20,
        tvar_250=12.0,
    )
    nodes = [
        NodeViewMetrics(
            node_id="px-1",
            node_label="Price",
            node_type=NodeType.PRICING_OUTPUT,
            view=ViewOfRisk.ADJUSTED,
            currency="USD",
            el=50.0,
            sd=0.0,
            max_occ=0.0,
            max_year=0.0,
            pricing=pricing,
        ),
        NodeViewMetrics(
            node_id="lyr-1",
            node_label="1st",
            node_type=NodeType.OCC_XL,
            view=ViewOfRisk.ADJUSTED,
            currency="USD",
            el=50.0,
            sd=0.0,
            max_occ=0.0,
            max_year=0.0,
        ),
        NodeViewMetrics(
            node_id="lyr-0",
            node_label="Zero line",
            node_type=NodeType.OCC_XL,
            view=ViewOfRisk.ADJUSTED,
            currency="USD",
            el=0.0,
            sd=0.0,
            max_occ=0.0,
            max_year=0.0,
        ),
    ]
    points = {point.layer_id: point for point in layer_rate_points([commercial, zero_line], nodes)}
    assert points["lyr-1"].el_m == 8.0
    assert points["lyr-1"].el_pct == 8.0
    assert points["lyr-1"].el_basis == "PRICING_OUTPUT"
    assert points["lyr-1"].premium_m == 20.0
    assert points["lyr-1"].rol_pct == 20.0
    assert points["lyr-0"].el_m is None
    assert points["lyr-0"].el_basis is None


def test_layer_points_restate_a_placed_share_and_keep_a_real_zero():
    half = ContractLayer(
        node_id="half",
        label="Half",
        node_type="OCC_XL",
        limit=100.0,
        attachment=20.0,
        deposit_premium=10.0,
        rol=0.10,
        written_line=0.5,
        signed_line=0.5,
    )
    quiet = ContractLayer(
        node_id="quiet",
        label="Quiet",
        node_type="OCC_XL",
        limit=80.0,
        attachment=30.0,
        deposit_premium=8.0,
        rol=0.10,
        written_line=1.0,
        signed_line=1.0,
    )

    def node(node_id: str, el: float) -> NodeViewMetrics:
        return NodeViewMetrics(
            node_id=node_id,
            node_label=node_id,
            node_type=NodeType.OCC_XL,
            view=ViewOfRisk.UNADJUSTED,
            currency="USD",
            el=el,
            sd=0.0,
            max_occ=0.0,
            max_year=0.0,
        )

    points = {point.layer_id: point for point in layer_rate_points([half, quiet], [node("half", 5.0), node("quiet", 0.0)])}
    assert points["half"].el_m == 10.0
    assert points["half"].el_basis == "LAYER"
    assert points["quiet"].el_m == 0.0
    assert points["quiet"].el_pct == 0.0


def test_a_method_that_cannot_be_calculated_is_not_replaced():
    view = compare_rate_change(
        [_layer("c1", el_pct=None, rol_pct=10.0)],
        [_layer("p1", el_pct=10.0, rol_pct=20.0)],
        view="ADJUSTED",
    )
    marked, headline, _label, unavailable = apply_rate_change_basis(view, "power-curve")
    assert headline is None
    assert unavailable is not None
    assert "cannot be calculated" in unavailable
    assert next(method.primary for method in marked.methods if method.method_id == "power-curve") is True
    custom, custom_headline, custom_label, custom_unavailable = apply_rate_change_basis(
        view, "custom", custom_pct=6.1
    )
    assert custom_headline == 6.1
    assert custom_label == "Manual rate change"
    assert custom_unavailable is None
    assert all(method.primary is False for method in custom.methods)


def test_dossier_hides_rate_change_without_a_prior_and_shows_methods_with_one():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    bare = client.get("/api/contracts/prog-syn-002/dossier")
    assert bare.status_code == 200, bare.text
    assert bare.json()["contract"]["priorContractId"] in (None, "")
    assert bare.json()["rateChange"] is None

    linked = client.get("/api/contracts/prog-syn-001/dossier")
    assert linked.status_code == 200, linked.text
    body = linked.json()
    assert body["contract"]["priorContractId"] == "prog-syn-039"
    change = body["rateChange"]
    assert change["priorProgrammeId"] == "prog-syn-039"
    assert change["priorTreatyYear"] == 2026
    assert set(change["views"]) == {"ADJUSTED", "UNADJUSTED"}
    for view_name, view in change["views"].items():
        labels = [method["label"] for method in view["methods"]]
        assert change["basis"] == "power-curve"
        assert labels[0] == "Programme curve (EL% vs ROL%)"
        power = next(method for method in view["methods"] if method["methodId"] == "power-curve")
        assert power["primary"] is True
        assert "Power curve (log EL% vs log ROL%)" in labels
        assert "ROL ratio at the nearest EL%" in labels
        assert "Premium on line at the same attachment" in labels
        assert view["view"] == view_name
        assert any(layer["elM"] is not None for layer in view["currentLayers"])
        assert any(layer["premiumM"] is not None for layer in view["currentLayers"])
        for layer in view["currentLayers"]:
            assert layer["premiumM"] is not None and layer["limitM"] is not None
    assert isinstance(body["contract"]["profile"]["rarcTotalPct"], (int, float))
