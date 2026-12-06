"""Peril and region scope, and which tail number a constraint reads."""

from __future__ import annotations

import numpy as np

from app.engine.constraint_scope import layer_in_scope, scope_is_whole_book, tail_statistic
from app.engine.optimizer import TvarCapConstraint, _eval_var_tvar_at_rps


def test_earthquake_matches_every_earthquake_key_and_california_is_narrower():
    keys = ["US-CA-EQ", "US-PNW-EQ", "US-FL-WS", "US-NE-WS"]
    assert layer_in_scope(keys, peril="EQ")
    assert layer_in_scope(["US-CA-EQ"], peril="EQ", region="US-CA")
    assert not layer_in_scope(["US-PNW-EQ"], peril="EQ", region="US-CA")
    assert layer_in_scope(["US-NE-WS"], peril="WS", region=None)
    assert layer_in_scope(["US-NE-WS"], peril="WS", region="")
    assert not layer_in_scope(["US-CA-EQ"], peril="WS")
    assert layer_in_scope(["US-CA-EQ"], region_peril_key="US-CA-EQ")
    assert not layer_in_scope(["US-PNW-EQ"], region_peril_key="US-CA-EQ")
    assert scope_is_whole_book()
    assert not scope_is_whole_book(peril="EQ")


def test_var_is_the_quantile_and_tvar_is_the_tail_mean_of_the_same_trials():
    losses = np.arange(10, dtype=np.float64)
    pair = _eval_var_tvar_at_rps(losses, [2.0])[2.0]
    assert pair == (5.0, 7.0)
    assert tail_statistic(pair[0], pair[1], "VAR") == 5.0
    assert tail_statistic(pair[0], pair[1], "TVAR") == 7.0
    # A cap of 6 holds for the quantile and is broken by the tail mean.
    assert tail_statistic(pair[0], pair[1], "VAR") <= 6.0
    assert tail_statistic(pair[0], pair[1], "TVAR") > 6.0
    cap = TvarCapConstraint(return_period=100, max_tvar_m=6, measure="VAR")
    assert cap.measure == "VAR"
    assert cap.basis == "AEP"
    default = TvarCapConstraint(return_period=100, max_tvar_m=6)
    assert default.measure == "TVAR"
    assert default.basis == "AEP"
