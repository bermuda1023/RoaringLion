"""Experience mix: stored weights, expected profit, and the model basis rate change keeps."""

from __future__ import annotations

import numpy as np
import pytest

import app.db.database as dbmod
from app.db.database import init_engine
from types import SimpleNamespace

from app.engine.experience_blend import (
    economics_expected_loss,
    economics_from_candidates,
    rollup_mix_keys,
    view_economics_el,
    weights_ready,
)
from app.engine.pareto_burn import LayerPerilElFitItem, load_layer_peril_fits, save_layer_peril_fits
from app.engine.pricing_link import PricingLink, compute_pricing_economics


def _fit(**kwargs) -> LayerPerilElFitItem:
    base = dict(
        layer_id="L1",
        peril="WS",
        unadjusted_el_100_m=4.0,
        cat_model_el_100_m=2.0,
        hist_burn_el_100_m=6.0,
        pareto_el_100_m=1.0,
        unadjusted_weight=0.0,
        cat_model_weight=1.0,
        hist_burn_weight=0.0,
        pareto_weight=0.0,
    )
    base.update(kwargs)
    return LayerPerilElFitItem(**base)


def test_weights_must_total_one_before_the_mix_is_used():
    assert weights_ready(0.25, 0.25, 0.25, 0.25)
    assert not weights_ready(0.6, 0.6, 0.0, 0.0)
    fits = [_fit(unadjusted_weight=0.0, cat_model_weight=0.5, hist_burn_weight=0.5, pareto_weight=0.0)]
    # 50% of adjusted 2 and 50% of burn 6, against a live model EL of 2.
    assert economics_expected_loss("p", "L1", 2.0, 1.0, fits=fits) == pytest.approx(4.0)
    over = [_fit(unadjusted_weight=0.6, cat_model_weight=0.6, hist_burn_weight=0.0, pareto_weight=0.0)]
    assert economics_expected_loss("p", "L1", 2.0, 1.0, fits=over) == 2.0
    pure = [_fit()]
    assert economics_expected_loss("p", "L1", 2.4, 1.0, fits=pure) == 2.4


def test_a_missing_source_loss_stays_on_the_model():
    missing_burn = [_fit(cat_model_weight=0.5, hist_burn_weight=0.5, hist_burn_el_100_m=None)]
    assert economics_expected_loss("p", "L1", 2.0, 1.0, fits=missing_burn) == 2.0
    zero_burn = [_fit(cat_model_weight=0.5, hist_burn_weight=0.5, hist_burn_el_100_m=0.0)]
    assert economics_expected_loss("p", "L1", 2.0, 1.0, fits=zero_burn) == pytest.approx(1.0)


def test_linked_layer_uses_the_mix_saved_on_the_modelling_graph():
    local = [_fit(layer_id="feeder", cat_model_weight=0.0, hist_burn_weight=1.0)]
    other = [_fit(layer_id="linked-layer", cat_model_weight=0.0, unadjusted_weight=1.0)]
    mixed = economics_from_candidates(
        [("model-prog", "feeder"), ("other-prog", "linked-layer")],
        2.0,
        1.0,
        fits_by_programme={"model-prog": local, "other-prog": other},
    )
    assert mixed == pytest.approx(6.0)


def test_unadjusted_pricing_view_keeps_the_model_mean(monkeypatch):
    def _must_not_run(*_args, **_kwargs):
        raise AssertionError("the unadjusted view must not read the experience mix")

    monkeypatch.setattr("app.engine.experience_blend.economics_from_candidates", _must_not_run)
    link = PricingLink(
        source="LINKED",
        contract_id="prog-1",
        contract_code="P",
        contract_name="Programme",
        layer_node_id="L1",
        layer_label="Layer",
        limit=10.0,
        attachment=10.0,
        premium=10.0,
        written_line=1.0,
        signed_line=1.0,
        brokerage_pct=0.0,
    )
    ann = np.array([2.0, 2.0])
    result = compute_pricing_economics(link, [], {}, ann, np.zeros(2), 1.0, view="UNADJUSTED")
    assert result.expected_loss == pytest.approx(2.0)
    assert result.loss_on_line == pytest.approx(0.2)
    assert result.expected_profit == pytest.approx(8.0)


def test_unadjusted_view_keeps_the_model_mean():
    fits = [_fit(unadjusted_weight=1.0, cat_model_weight=0.0)]
    assert view_economics_el("UNADJUSTED", "p", "L1", 2.0, fits=fits) == 2.0
    assert view_economics_el("ADJUSTED", "p", "L1", 2.0, fits=fits) == pytest.approx(4.0)


def test_profit_uses_the_mix_and_loss_on_line_stays_on_the_model(monkeypatch):
    monkeypatch.setattr(
        "app.engine.experience_blend.economics_from_candidates",
        lambda *_args, **_kwargs: 8.0,
    )
    link = PricingLink(
        source="LINKED",
        contract_id="prog-1",
        contract_code="P",
        contract_name="Programme",
        layer_node_id="L1",
        layer_label="Layer",
        limit=10.0,
        attachment=10.0,
        premium=10.0,
        written_line=1.0,
        signed_line=1.0,
        brokerage_pct=0.0,
    )
    ann = np.array([2.0, 2.0])
    rip = np.zeros(2)
    result = compute_pricing_economics(link, [], {}, ann, rip, 1.0)
    assert result.expected_loss == pytest.approx(8.0)
    assert result.expected_profit == pytest.approx(2.0)
    assert result.loss_ratio == pytest.approx(0.8)
    assert result.loss_on_line == pytest.approx(0.2)
    assert result.tvar_250 == pytest.approx(1.0)


@pytest.fixture()
def isolated_db(tmp_path):
    original_engine = dbmod._engine
    original_session = dbmod._SessionLocal
    dbmod._engine = None
    dbmod._SessionLocal = None
    init_engine(f"sqlite:///{tmp_path / 'blend.db'}")
    try:
        yield
    finally:
        if dbmod._engine is not None and dbmod._engine is not original_engine:
            dbmod._engine.dispose()
        dbmod._engine = original_engine
        dbmod._SessionLocal = original_session


def test_linked_rollup_does_not_borrow_a_subject_layer_with_the_same_id():
    entry = SimpleNamespace(
        source_programme_id="model",
        feeder_node_id="feeder",
        programme_id="linked",
        layer_id="L1",
    )
    assert rollup_mix_keys(entry, "subject") == [("model", "feeder"), ("linked", "L1")]
    mixed = economics_from_candidates(
        rollup_mix_keys(entry, "subject"),
        2.0,
        1.0,
        fits_by_programme={
            "model": [_fit(layer_id="feeder")],
            "subject": [_fit(layer_id="L1", cat_model_weight=0.0, hist_burn_weight=1.0)],
            "linked": [_fit(layer_id="L1", cat_model_weight=0.0, unadjusted_weight=1.0)],
        },
    )
    assert mixed == pytest.approx(4.0)


def test_saved_weights_are_not_rescaled(isolated_db):
    save_layer_peril_fits(
        "prog-1",
        [
            _fit(
                unadjusted_weight=0.2,
                cat_model_weight=0.6,
                hist_burn_weight=0.6,
                pareto_weight=0.0,
                unadjusted_el_100_m=3.5,
            )
        ],
    )
    loaded = load_layer_peril_fits("prog-1")
    assert len(loaded) == 1
    row = loaded[0]
    assert row.unadjusted_weight == pytest.approx(0.2)
    assert row.cat_model_weight == pytest.approx(0.6)
    assert row.hist_burn_weight == pytest.approx(0.6)
    assert row.pareto_weight == pytest.approx(0.0)
    assert row.unadjusted_el_100_m == pytest.approx(3.5)
    again = load_layer_peril_fits("prog-1")
    assert again[0].cat_model_weight == pytest.approx(0.6)
    save_layer_peril_fits(
        "prog-1",
        [_fit(cat_model_weight=0.0, hist_burn_weight=1.0, cat_model_el_100_m=9.0)],
        losses_only=True,
    )
    refreshed = load_layer_peril_fits("prog-1")
    assert refreshed[0].cat_model_weight == pytest.approx(0.6)
    assert refreshed[0].hist_burn_weight == pytest.approx(0.6)
    assert refreshed[0].cat_model_el_100_m == pytest.approx(9.0)
    save_layer_peril_fits("prog-1", [_fit(layer_id="missing", peril="EQ")], losses_only=True)
    assert [row.layer_id for row in load_layer_peril_fits("prog-1")] == ["L1"]
