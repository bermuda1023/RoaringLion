"""Figure agreement that the screen comparison does not cover on its own."""

from types import SimpleNamespace

import pytest

from app.engine.optimizer import _tail_count
from app.exposure.layer_calc import LayerTerms, apply_aggregate_year
from app.services.layer_terms import MissingLayerTerm, require_priced_terms
from app.services.result_context import context_is_out_of_date


def test_aggregate_year_remembers_the_first_event():
    terms = LayerTerms(deductible=8.0, limit=10.0, share=0.4, layer_type="AGG_XL")
    first, second = apply_aggregate_year([6.0, 7.0], terms)
    assert first.ceded_loss == 0.0
    assert second.loss_to_layer == pytest.approx(5.0)
    assert second.ceded_loss == pytest.approx(2.0)


def test_two_separate_events_do_not_fill_the_aggregate():
    terms = LayerTerms(deductible=8.0, limit=10.0, share=0.4, layer_type="AGG_XL")
    alone = apply_aggregate_year([7.0], terms)
    assert alone[0].ceded_loss == 0.0


def test_missing_reinstatements_are_not_priced():
    node = SimpleNamespace(
        label="Cat XL",
        node_type="OCC_XL",
        params={"occLimit": 10.0, "occAttachment": 5.0, "placedShare": 0.2},
    )
    with pytest.raises(MissingLayerTerm, match="reinstatements"):
        require_priced_terms(node)


def test_unlimited_reinstatements_are_an_explicit_choice():
    node = SimpleNamespace(
        label="Cat XL",
        node_type="OCC_XL",
        params={
            "occLimit": 10.0,
            "placedShare": 0.2,
            "reinstatementsUnlimited": True,
        },
    )
    require_priced_terms(node)


def test_missing_cession_is_not_a_quarter():
    node = SimpleNamespace(
        label="Quota",
        node_type="AGG_QUOTA_SHARE",
        params={"placedShare": 0.5, "aggCap": 50.0},
    )
    with pytest.raises(MissingLayerTerm, match="cession"):
        require_priced_terms(node)


def test_tail_count_rounds_half_away_from_zero():
    # 10 / 4 = 2.5. Python round would call that 2. The kernel calls it 3.
    assert _tail_count(10, 4.0) == 3
    assert _tail_count(100_000, 250.0) == 400


def test_a_saved_result_without_a_book_stamp_is_out_of_date():
    assert context_is_out_of_date({}) is True
    assert context_is_out_of_date({"solverEngineRev": 8, "retroEngineRev": 8}) is True
    assert (
        context_is_out_of_date(
            {"solverEngineRev": 8, "retroEngineRev": 8, "bookFingerprint": "not-this-book"}
        )
        is True
    )
