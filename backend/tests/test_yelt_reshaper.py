"""Unit tests for YELT curve reshaper: Poisson, Clustered NegBin, Year-Block, and two-way OEP/AEP targeting."""

from __future__ import annotations

import numpy as np

from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.engine.yelt_reshaper import OepTargetPoint, YeltReshapeRequest, reshape_yelt_curve


def _make_sample_yelt(num_trials: int = 2000, seed: int = 42) -> YeltTable:
    rng = np.random.default_rng(seed)
    ws_id = int(RP_TO_ID["US-FL-WS"])
    eq_id = int(RP_TO_ID["US-CA-EQ"])

    # ~0.6 events/yr for US-FL-WS, ~0.2 events/yr for US-CA-EQ
    n_ws = int(num_trials * 0.6)
    n_eq = int(num_trials * 0.2)
    t_ws = rng.integers(1, num_trials + 1, size=n_ws, dtype=np.uint32)
    t_eq = rng.integers(1, num_trials + 1, size=n_eq, dtype=np.uint32)
    e_ws = rng.integers(1000, 9999, size=n_ws, dtype=np.uint64)
    e_eq = rng.integers(10000, 19999, size=n_eq, dtype=np.uint64)
    d_ws = rng.integers(150, 300, size=n_ws, dtype=np.uint16)
    d_eq = rng.integers(1, 365, size=n_eq, dtype=np.uint16)
    r_ws = np.full(n_ws, ws_id, dtype=np.int32)
    r_eq = np.full(n_eq, eq_id, dtype=np.int32)
    l_ws = rng.lognormal(mean=2.5, sigma=0.7, size=n_ws).astype(np.float64)
    l_eq = rng.lognormal(mean=3.0, sigma=0.8, size=n_eq).astype(np.float64)

    t = np.concatenate([t_ws, t_eq])
    e = np.concatenate([e_ws, e_eq])
    d = np.concatenate([d_ws, d_eq])
    r = np.concatenate([r_ws, r_eq])
    l = np.concatenate([l_ws, l_eq])
    order = np.lexsort((e, d, t))
    return YeltTable(
        sim_set_id="sim-test-1",
        name="Test YELT",
        event_catalog_id="TEST_CAT",
        num_trials=num_trials,
        currency="USD",
        trial_ids=np.ascontiguousarray(t[order], dtype=np.uint32),
        event_ids=np.ascontiguousarray(e[order], dtype=np.uint64),
        day_of_year=np.ascontiguousarray(d[order], dtype=np.uint16),
        rp_ids=np.ascontiguousarray(r[order], dtype=np.int32),
        losses=np.ascontiguousarray(l[order], dtype=np.float64),
        content_hash="test-hash",
    )


def test_poisson_vs_clustered_negbin_frequency():
    yelt = _make_sample_yelt()
    req_pois = YeltReshapeRequest(
        sim_set_id=yelt.sim_set_id,
        region_peril_key="US-FL-WS",
        frequency_factor=2.0,
        frequency_mode="POISSON",
        seed=2027,
    )
    req_nb = YeltReshapeRequest(
        sim_set_id=yelt.sim_set_id,
        region_peril_key="US-FL-WS",
        frequency_factor=2.0,
        frequency_mode="NEGATIVE_BINOMIAL",
        clustering_dispersion=5.0,
        seed=2027,
    )
    tbl_p, resp_p = reshape_yelt_curve(yelt, req_pois)
    tbl_nb, resp_nb = reshape_yelt_curve(yelt, req_nb)

    assert resp_p.after_events == resp_nb.after_events
    assert resp_p.after_events > resp_p.before_events
    # Clustered NegBin produces higher 10yr AEP/OEP or higher AEP tail than uniform Poisson
    aep10_p = next(r.after_aep for r in resp_p.curve if r.return_period == 10)
    aep10_nb = next(r.after_aep for r in resp_nb.curve if r.return_period == 10)
    assert aep10_nb > aep10_p
    assert tbl_nb.event_ids.dtype == np.uint64
    assert tbl_nb.trial_ids.flags["C_CONTIGUOUS"]


def test_year_block_resampling_preserves_event_ids_and_scales_events():
    yelt = _make_sample_yelt()
    req = YeltReshapeRequest(
        sim_set_id=yelt.sim_set_id,
        region_peril_key="US-FL-WS",
        frequency_factor=1.5,
        frequency_mode="YEAR_BLOCK",
        seed=2027,
    )
    tbl, resp = reshape_yelt_curve(yelt, req)
    assert resp.after_events > resp.before_events
    assert resp.after_aal > resp.before_aal
    assert set(tbl.event_ids.tolist()).issubset(set(yelt.event_ids.tolist()))
    assert any("Year-Block" in n for n in resp.notes)


def test_two_way_aep_targeting_hits_targets_up_and_down():
    yelt = _make_sample_yelt()
    # First get baseline 10yr AEP
    _, base_resp = reshape_yelt_curve(
        yelt, YeltReshapeRequest(sim_set_id=yelt.sim_set_id, region_peril_key="US-FL-WS")
    )
    base_aep10 = next(r.before_aep for r in base_resp.curve if r.return_period == 10)
    target_up = round(base_aep10 * 1.4, 2)

    _, up_resp = reshape_yelt_curve(
        yelt,
        YeltReshapeRequest(
            sim_set_id=yelt.sim_set_id,
            region_peril_key="US-FL-WS",
            aep_targets=[OepTargetPoint(return_period=10, target_loss=target_up)],
            seed=2027,
        ),
    )
    after_aep10_up = next(r.after_aep for r in up_resp.curve if r.return_period == 10)
    assert after_aep10_up >= target_up * 0.92
    assert up_resp.after_multi_event_yr_pct >= up_resp.before_multi_event_yr_pct

    # Now thin downward
    target_dn = round(base_aep10 * 0.7, 2)
    _, dn_resp = reshape_yelt_curve(
        yelt,
        YeltReshapeRequest(
            sim_set_id=yelt.sim_set_id,
            region_peril_key="US-FL-WS",
            aep_targets=[OepTargetPoint(return_period=10, target_loss=target_dn)],
            seed=2027,
        ),
    )
    after_aep10_dn = next(r.after_aep for r in dn_resp.curve if r.return_period == 10)
    assert after_aep10_dn < base_aep10
