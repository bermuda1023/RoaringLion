"""Math-gap tests for the ELT simulator and the year-mapping kernel (F-026, k3).

Every numeric check compares the product with a reference written here in plain
Python / NumPy that does not call the code under test:

1. An event split over several rows: the SD of the event total follows the RMS rule
   sqrt(sum StdDevI^2) + sum StdDevC, each row keeps its own mean, SD and bounds, and
   a single-row event is still the old formula (checked draw by draw).
2. Two hits of one event in one trial are two occurrences, each with its own event id, all
   the way through an occurrence layer, an event-order filter and OEP.
3. Rows the simulator cannot honour (SD too large for the exposure, exposure below
   the mean) are counted and named for the caller, by the kernel and by the fallback.
4. The NumPy fallback rejects the same inputs and follows the same rules.
5. The same ELT gives the same table, in any row order, and the seed is stored.
6. The methodology page states the rule above.
7. Year mapping: rho = 1 breaks target ties with a seeded draw, and a trial count
   that does not divide the book keeps each region's AAL.
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import roaring_lion_engine as rle

from app.engine import elt_simulator as es
from app.engine.elt_simulator import (
    REPEAT_CATALOGUE_DAY,
    REPEAT_OWN_DAY,
    elt_content_seed,
    elt_input_report,
    elt_input_warnings,
    simulate_elt_arrays_to_yelt,
    simulate_elt_to_yelt,
)
from app.models.phase1 import EltIngestRequest, EltRowInput

_EMPTY = (
    np.zeros(0, dtype=np.uint64),
    np.zeros(0, dtype=np.uint32),
    np.zeros(0, dtype=np.uint16),
    np.zeros(0, dtype=np.float64),
)


def _f(x):
    return np.ascontiguousarray(x, dtype=np.float64)


def kernel_sim(ev, rate, mean, sdi, sdc, cap, day, rp, trials, *, cat_seed=7, deal_seed=11, keys=None):
    """Raw kernel call. Returns ((trial, event, day, rp, loss), (occ trial, event, day, z), stated AAL)."""
    args = [
        np.ascontiguousarray(ev, dtype=np.uint64), _f(rate), _f(mean), _f(sdi), _f(sdc), _f(cap),
        np.ascontiguousarray(day, dtype=np.uint16), np.ascontiguousarray(rp, dtype=np.int32),
        *_EMPTY, int(trials), int(cat_seed), int(deal_seed), 1000.0, 1e9,
    ]
    if keys is not None:
        args.append(np.ascontiguousarray(keys, dtype=np.uint64))
    return rle.simulate_elt_beta_parallel(*args)


def fallback_sim(ev, rate, mean, sdi, sdc, cap, day, rp, trials, *, cat_seed=7, deal_seed=11, keys=None):
    """The NumPy stand-in, called directly."""
    return es._simulate_elt_python_fallback(
        event_ids=np.ascontiguousarray(ev, dtype=np.uint64), annual_rates=_f(rate), mean_losses=_f(mean),
        sd_indep=_f(sdi), sd_corr=_f(sdc), max_losses=_f(cap),
        days=np.ascontiguousarray(day, dtype=np.uint16), rp_ids=np.ascontiguousarray(rp, dtype=np.int32),
        existing_occ=None, num_trials=int(trials), catalog_seed=int(cat_seed), deal_seed=int(deal_seed),
        max_rate=1000.0, max_expected_events=10**9,
        row_keys=None if keys is None else np.ascontiguousarray(keys, dtype=np.uint64),
    )


def occurrence_totals(trial, event, day, loss):
    """Brute force: total and row count of each (trial, event_id) occurrence (Rule 2)."""
    totals: dict[tuple[int, int], list[float]] = {}
    for t, e, x in zip(trial.tolist(), event.tolist(), loss.tolist()):
        slot = totals.setdefault((t, e), [0.0, 0])
        slot[0] += x
        slot[1] += 1
    tot = np.array([v[0] for v in totals.values()])
    cnt = np.array([v[1] for v in totals.values()])
    return tot, cnt


def rms_rule_sd(sdi, sdc) -> float:
    """The rule: independent parts combine by root-sum-of-squares, correlated parts add."""
    return math.sqrt(sum(x * x for x in sdi)) + sum(sdc)


# ─────────────────────────────────────────────────────────────────────────────
# 1. One event split over several region rows
# ─────────────────────────────────────────────────────────────────────────────


def _split_table(sim, k, row_sdi, row_sdc, *, n_events, trials, rate, mean=50.0, cap=200.0):
    ev = np.repeat(np.arange(1, n_events + 1), k)
    n = len(ev)
    rp = np.tile(np.arange(k), n_events)
    (tr, e, d, r, ls), _occ, _aal = sim(
        ev, np.full(n, rate), np.full(n, mean), np.tile(row_sdi, n_events), np.tile(row_sdc, n_events),
        np.full(n, cap), np.full(n, 200), rp, trials,
    )
    return tr, e, d, r, ls


@pytest.mark.parametrize(
    "k, sdi, sdc, n_events, tol",
    [
        (2, 6.0, 6.0, 500, 0.010),    # the old kernel was 1.4% wide here
        (5, 6.0, 6.0, 150, 0.020),    # 6.7% wide
        (10, 6.0, 6.0, 100, 0.025),   # 12.5% wide
        (50, 6.0, 6.0, 30, 0.035),    # 24.7% wide
        (50, 10.0, 2.0, 30, 0.035),   # 49.9% wide
        (10, 12.0, 0.0, 60, 0.025),   # only independent SD: plain root-sum-of-squares
        (10, 0.0, 12.0, 60, 0.025),   # only correlated SD: straight sum
    ],
)
def test_split_event_total_sd_follows_the_rms_rule(k, sdi, sdc, n_events, tol):
    tr, e, d, r, ls = _split_table(
        kernel_sim, k, np.full(k, sdi), np.full(k, sdc), n_events=n_events, trials=20_000, rate=0.02
    )
    tot, cnt = occurrence_totals(tr, e, d, ls)
    assert np.all(cnt == k), "all rows of one occurrence share (trial, event, day)"
    assert len(tot) > 8_000
    rule = rms_rule_sd([sdi] * k, [sdc] * k)
    # Each row keeps its own mean, its own SD = StdDevI + StdDevC, and its bounds.
    for rp in range(min(k, 3)):
        row = ls[r == rp]
        assert row.mean() == pytest.approx(50.0, rel=0.01)
        assert row.std() == pytest.approx(sdi + sdc, rel=0.03)
    assert ls.min() >= 0.0 and ls.max() <= 200.0
    assert tot.mean() == pytest.approx(50.0 * k, rel=0.01)
    assert tot.std() == pytest.approx(rule, rel=tol), f"K={k}: SD of event total {tot.std():.3f} vs rule {rule:.3f}"
    pair = float(np.corrcoef(ls[r == 0], ls[r == 1])[0, 1])
    if sdc == 0.0:
        assert abs(pair) < 0.03, "rows with only independent SD do not move together"
    if sdi == 0.0:
        assert pair > 0.995, "rows with only correlated SD move as one"


def test_split_event_with_uneven_skewed_rows_and_mixed_sd_splits():
    # (a) Uneven split, heavy skew (CV 2): rows are 1x, 2x, 3x and 5x of one shape.
    scale = np.array([1.0, 2.0, 3.0, 5.0])
    n_events, trials, rate = 150, 20_000, 0.05
    ev = np.repeat(np.arange(1, n_events + 1), 4)
    n = len(ev)
    mean, sdi, sdc, cap = 5.0 * scale, 4.0 * scale, 6.0 * scale, 150.0 * scale
    (tr, e, d, r, ls), _o, _a = kernel_sim(
        ev, np.full(n, rate), np.tile(mean, n_events), np.tile(sdi, n_events), np.tile(sdc, n_events),
        np.tile(cap, n_events), np.full(n, 180), np.tile(np.arange(4), n_events), trials,
    )
    tot, cnt = occurrence_totals(tr, e, d, ls)
    assert np.all(cnt == 4)
    for j in range(4):
        row = ls[r == j]
        assert row.mean() == pytest.approx(mean[j], rel=0.03)
        assert row.std() == pytest.approx(sdi[j] + sdc[j], rel=0.04)
        assert row.min() >= 0.0 and row.max() <= cap[j]
    assert tot.std() == pytest.approx(rms_rule_sd(sdi, sdc), rel=0.03)

    # (b) Same total SD per row, different splits between StdDevI and StdDevC.
    row_sdi = np.array([12.0, 12.0, 0.0, 0.0, 6.0, 3.0])
    row_sdc = 12.0 - row_sdi
    tr, e, d, r, ls = _split_table(kernel_sim, 6, row_sdi, row_sdc, n_events=120, trials=20_000, rate=0.03)
    tot, cnt = occurrence_totals(tr, e, d, ls)
    assert np.all(cnt == 6)
    assert tot.std() == pytest.approx(rms_rule_sd(row_sdi, row_sdc), rel=0.02)
    # Rows come out sorted by (trial, day, event, rp), six per occurrence.
    by_occ = ls.reshape(-1, 6)
    assert np.array_equal(r.reshape(-1, 6)[0], np.arange(6))
    corr = np.corrcoef(by_occ.T)
    assert corr[2, 3] > 0.995, "two fully correlated rows move together"
    # The rule adds the pooled independent SD and the correlated SD in a straight line, so every
    # row moves a little with the event. A row follows with q = w + t (1 - w), w = C / (I + C), and
    # one t gives the rule's cross variance. Two rows are tied when both follow: q1 x q2.
    weight, sd = row_sdc / 12.0, np.full(6, 12.0)
    want = rms_rule_sd(row_sdi, row_sdc) ** 2 - float((sd**2).sum())

    def cross(t):
        qs = (weight + t * (1.0 - weight)) * sd
        return float(qs.sum() ** 2 - (qs**2).sum())

    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if cross(mid) < want else (lo, mid)
    follow = weight + lo * (1.0 - weight)
    for i in range(6):
        for j in range(i):
            assert corr[i, j] == pytest.approx(follow[i] * follow[j], abs=0.03), (i, j)
    assert corr[0, 1] < corr[0, 2] < corr[2, 3]
    for j in range(6):
        assert by_occ[:, j].std() == pytest.approx(12.0, rel=0.03)


# A tiny port of the kernel's random number generator, used only to rebuild the
# single-row draws independently (xoshiro256++ seeded through SplitMix64).
_M = (1 << 64) - 1


def _splitmix(x):
    x = (x + 0x9E3779B97F4A7C15) & _M
    z = x
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _M
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _M
    return z ^ (z >> 31)


def _mix2(a, b):
    return _splitmix(a ^ ((b * 0x9E3779B97F4A7C15) & _M))


def _mix3(a, b, c):
    return _splitmix(a ^ ((b * 0x9E3779B97F4A7C15) & _M) ^ ((c * 0xBF58476D1CE4E5B9) & _M))


class _Xoshiro:
    def __init__(self, seed):
        s0 = _splitmix(seed)
        s1 = _splitmix(s0)
        s2 = _splitmix(s1)
        s3 = _splitmix(s2)
        self.s = [s0, s1, s2, s3]

    def u64(self):
        s = self.s
        rot = lambda v, k: ((v << k) | (v >> (64 - k))) & _M  # noqa: E731
        result = (rot((s[0] + s[3]) & _M, 23) + s[0]) & _M
        t = (s[1] << 17) & _M
        s[2] ^= s[0]
        s[3] ^= s[1]
        s[1] ^= s[2]
        s[0] ^= s[3]
        s[2] ^= t
        s[3] = rot(s[3], 45)
        return result

    def uniform(self):
        return ((self.u64() >> 12) + 0.5) / float(1 << 52)

    def below(self, bound):
        x = self.u64() >> 32
        m = x * bound
        low = m & 0xFFFFFFFF
        if low < bound:
            t = ((1 << 32) - bound) % bound
            while low < t:
                x = self.u64() >> 32
                m = x * bound
                low = m & 0xFFFFFFFF
        return m >> 32

    def normal(self):
        u1, u2 = self.uniform(), self.uniform()
        return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)

    def poisson_small(self, lam):
        limit, k, p = math.exp(-lam), 0, 1.0
        while True:
            k += 1
            p *= self.uniform()
            if p <= limit:
                return k - 1


def _beta_quantile_table(a, b, n=400_001):
    """Beta(a, b) CDF on a fine grid, by plain trapezoid integration of the density."""
    x = np.linspace(0.0, 1.0, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        logpdf = (a - 1.0) * np.log(x) + (b - 1.0) * np.log1p(-x)
    pdf = np.exp(logpdf - (math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)))
    pdf[~np.isfinite(pdf)] = 0.0
    cdf = np.concatenate(([0.0], np.cumsum(0.5 * (pdf[1:] + pdf[:-1]) * (x[1] - x[0]))))
    return x, cdf / cdf[-1]


def test_single_row_event_is_still_the_old_formula_draw_by_draw():
    """One row per event: z = sqrt(rho) z_corr + sqrt(1 - rho) z_own with rho = StdDevC / (StdDevI + StdDevC),
    loss = exposure x Beta quantile of Phi(z). Rebuilt here from the seeds, one draw at a time."""
    trials, cat_seed, deal_seed = 2_000, 31, 57
    rows = [  # event id, rate, mean, StdDevI, StdDevC, exposure, day
        (101, 0.0040, 50.0, 6.0, 6.0, 200.0, 200),
        (102, 0.0030, 40.0, 10.0, 2.0, 160.0, 365),
        (103, 0.0045, 30.0, 0.0, 9.0, 120.0, 12),
        (104, 0.0035, 60.0, 14.0, 0.0, 300.0, 90),
    ]
    cols = list(zip(*rows))
    (tr, ev, dy, _rp, ls), (o_tr, o_ev, o_dy, _z), stated = kernel_sim(
        cols[0], cols[1], cols[2], cols[3], cols[4], cols[5], cols[6], [0, 0, 0, 0], trials,
        cat_seed=cat_seed, deal_seed=deal_seed,
    )
    assert stated == pytest.approx(sum(r[1] * r[2] for r in rows), rel=1e-12)

    want: list[tuple[int, int, int, float]] = []
    for i, (eid, rate, mean, sdi, sdc, cap, day) in enumerate(rows):
        rng = _Xoshiro(_mix2(cat_seed, eid))
        total = rng.poisson_small(rate * trials)
        hit_trials = sorted(1 + rng.below(trials) for _ in range(total))
        z_corr = [rng.normal() for _ in range(total)]
        sd = sdi + sdc
        mu = mean / cap
        common = mu * (1.0 - mu) / (sd / cap) ** 2 - 1.0
        grid, cdf = _beta_quantile_table(mu * common, (1.0 - mu) * common)
        rho = sdc / sd
        own = _Xoshiro(_mix3(deal_seed, eid, i))
        rep = 0
        for k in range(total):
            rep = rep + 1 if k > 0 and hit_trials[k] == hit_trials[k - 1] else 0
            z = math.sqrt(rho) * z_corr[k] + math.sqrt(1.0 - rho) * own.normal()
            u = 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
            loss = cap * float(np.interp(u, cdf, grid))
            # The first hit keeps the catalogue day; a repeat moves forward, or back at year end.
            hit_day = day + rep if day + rep <= 365 else day - rep
            want.append((hit_trials[k], hit_day, eid, loss))
    want.sort()
    assert len(want) == len(ls) and len(want) > 20
    assert [w[0] for w in want] == tr.tolist()
    assert [w[1] for w in want] == dy.tolist()
    assert [w[2] for w in want] == ev.tolist()
    assert np.allclose(ls, [w[3] for w in want], rtol=0.0, atol=2e-3), np.max(np.abs(ls - [w[3] for w in want]))
    # One stored occurrence per row.
    assert sorted(zip(o_tr.tolist(), o_dy.tolist(), o_ev.tolist())) == [w[:3] for w in want]


def test_fallback_follows_the_same_split_event_rule():
    k = 5
    tr, e, d, r, ls = _split_table(
        fallback_sim, k, np.full(k, 6.0), np.full(k, 6.0), n_events=6, trials=2_500, rate=1.0
    )
    tot, cnt = occurrence_totals(tr, e, d, ls)
    assert np.all(cnt == k) and len(tot) > 12_000
    assert ls.mean() == pytest.approx(50.0, rel=0.01)
    assert ls.std() == pytest.approx(12.0, rel=0.03)
    assert ls.min() >= 0.0 and ls.max() <= 200.0
    # The old fallback was 6.7% wide here.
    assert tot.std() == pytest.approx(rms_rule_sd([6.0] * k, [6.0] * k), rel=0.03)
    # Mixed rows: same closed-form identity as the kernel's solve.
    for sdi, sdc in (
        ([12.0, 12.0, 0.0, 0.0, 6.0, 3.0], [0.0, 0.0, 12.0, 12.0, 6.0, 9.0]),
        ([1.0, 7.0, 0.5, 30.0, 2.0], [4.0, 0.2, 9.0, 1.0, 0.0]),
        ([0.0, 100.0], [1.0, 0.0]),
    ):
        sdi, sdc = np.array(sdi), np.array(sdc)
        q = es._tie_probabilities(sdi, sdc)
        s = sdi + sdc
        total_var = float(np.sum(s * s) + np.sum(q * s) ** 2 - np.sum((q * s) ** 2))
        assert np.all((q >= 0.0) & (q <= 1.0))
        assert math.sqrt(total_var) == pytest.approx(rms_rule_sd(sdi, sdc), rel=1e-8)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Repeat occurrences
# ─────────────────────────────────────────────────────────────────────────────


def _ref_rp(vec, rp):
    n = len(vec)
    k = min(max(int(round(n / rp)), 1), n)
    return float(np.sort(vec)[n - k])


def _per_occurrence_reference(trial, day, loss, num_trials, *, limit, attach, order, return_periods):
    """Every row is one occurrence. Layer, second-event filter and OEP, the slow way."""
    ann = np.zeros(num_trials)
    oep = np.zeros(num_trials)
    second = np.zeros(len(loss))
    rows_by_trial: dict[int, list[int]] = {}
    for i, t in enumerate(trial.tolist()):
        rows_by_trial.setdefault(t, []).append(i)
    multi = 0
    for t, rows in rows_by_trial.items():
        rows.sort(key=lambda i: (int(day[i]), i))
        ann[t - 1] = sum(min(max(float(loss[i]) - attach, 0.0), limit) for i in rows)
        oep[t - 1] = max(float(loss[i]) for i in rows)
        multi += len(rows) >= 2
        rank = 0
        for i in rows:
            if loss[i] > 0.0:
                rank += 1
                if rank == order:
                    second[i] = loss[i]
    return ann, second, [_ref_rp(oep, rp) for rp in return_periods], 100.0 * multi / num_trials


@pytest.mark.parametrize(
    "label, events",
    [
        ("one event at rate 1.0", [(9001, 1.0, 200)]),
        ("two events at rate 0.25", [(9101, 0.25, 150), (9102, 0.25, 260)]),
    ],
)
def test_repeat_hits_are_separate_occurrences_through_layer_filter_and_oep(label, events):
    trials = 40_000
    n = len(events)
    (tr, ev, dy, _rp, ls), (o_tr, o_ev, o_dy, _z), _aal = kernel_sim(
        [e[0] for e in events], [e[1] for e in events], [20.0] * n, [5.0] * n, [5.0] * n, [50.0] * n,
        [e[2] for e in events], [0] * n, trials,
    )
    # One row per simulated hit, and every hit has a unique (trial, event_id) via bit-62 repeat tagging (Rule 2).
    assert len(ls) == len(o_tr)
    keys = set(zip(tr.tolist(), ev.tolist()))
    assert len(keys) == len(ls), f"{label}: repeat hits must have distinct (trial, event_id)"
    # The number of hits per trial is Poisson, so repeats are common here.
    lam = sum(e[1] for e in events)
    hits = np.bincount(tr, minlength=trials + 1)[1:]
    assert hits.mean() == pytest.approx(lam, rel=0.03)
    for eid, rate, cat_day in events:
        # True catalogue day is preserved across all repeat hits; repeats get bit-62 tagged synthetic event IDs.
        mask = dy == cat_day
        per_trial = np.bincount(tr[mask], minlength=trials + 1)[1:]
        share_repeat = float(np.mean(per_trial >= 2))
        assert share_repeat == pytest.approx(1.0 - math.exp(-rate) * (1.0 + rate), rel=0.08, abs=0.002)
        assert np.all(dy[mask] == cat_day)
    assert ls.max() <= 50.0, "no occurrence is larger than the exposure"

    rps = [10.0, 100.0, 250.0, 1000.0]
    want_ann, want_second, want_oep, want_multi = _per_occurrence_reference(
        tr, dy, ls, trials, limit=15.0, attach=25.0, order=2, return_periods=rps
    )
    occ_xl = {"occ_limit": 15.0, "occ_attachment": 25.0, "occ_franchise": 0.0, "reinstatements": None,
              "rip_rate": 0.0, "deposit_premium": 0.0, "placed_share": 1.0}
    _ev, ann, mx, _rip = rle.eval_occ_xl_yelt(tr, ls, trials, json.dumps(occ_xl), ev, dy)
    assert np.allclose(ann, want_ann, rtol=0.0, atol=1e-9), label
    assert float(want_ann.sum()) > 100.0
    assert mx.max() <= 15.0 + 1e-12
    second = rle.eval_event_order_filter_yelt(
        tr, ls, trials, json.dumps({"min_order": 2, "max_order": 2, "min_loss_threshold": 0.0}), ev, dy
    )
    assert np.allclose(second, want_second, rtol=0.0, atol=1e-12), label
    assert float(want_second.sum()) > 100.0
    _aal2, multi_pct, rows = rle.oep_aep_and_rps_rust(tr, ls, trials, rps, ev, dy)
    assert [row[1] for row in rows] == pytest.approx(want_oep, rel=1e-12)
    assert multi_pct == pytest.approx(want_multi, rel=1e-12)
    assert max(row[1] for row in rows) <= 50.0


def test_repeat_hits_of_a_split_event_keep_their_rows_together():
    # One event at rate 1.0 held as three region rows. An occurrence is three rows on one day.
    trials = 20_000
    (tr, ev, dy, rp, ls), (o_tr, o_ev, o_dy, _z), _aal = kernel_sim(
        [77, 77, 77], [1.0] * 3, [20.0, 10.0, 5.0], [3.0, 2.0, 1.0], [3.0, 2.0, 1.0], [60.0, 30.0, 15.0],
        [365] * 3, [0, 1, 2], trials,
    )
    assert len(ls) == 3 * len(o_tr)
    tot, cnt = occurrence_totals(tr, ev, dy, ls)
    assert len(tot) == len(o_tr) and np.all(cnt == 3)
    # Catalogue day 365 is preserved for all hits; repeats are separated by bit-62 event IDs.
    assert set(dy.tolist()) == {365}
    base_pairs = sorted(
        (t, e & ((1 << 46) - 1) if (e & (1 << 62)) else e)
        for t, e in set(zip(tr.tolist(), ev.tolist()))
    )
    assert sorted(zip(o_tr.tolist(), o_ev.tolist())) == base_pairs
    # The layer sees the occurrence total (35 on average), never two hits added together.
    occ_xl = {"occ_limit": 30.0, "occ_attachment": 40.0, "occ_franchise": 0.0, "reinstatements": None,
              "rip_rate": 0.0, "deposit_premium": 0.0, "placed_share": 1.0}
    _ev, ann, _mx, _rip = rle.eval_occ_xl_yelt(tr, ls, trials, json.dumps(occ_xl), ev, dy)
    keys = list(zip(tr.tolist(), ev.tolist()))
    want = np.zeros(trials)
    seen: dict[tuple[int, int], float] = {}
    for key, x in zip(keys, ls.tolist()):
        seen[key] = seen.get(key, 0.0) + x
    for (t, _e), total in seen.items():
        want[t - 1] += min(max(total - 40.0, 0.0), 30.0)
    assert np.allclose(ann, want, rtol=0.0, atol=1e-9)
    assert want.sum() > 50.0


def test_repeat_days_at_year_end_and_too_many_hits():
    for sim in (kernel_sim, fallback_sim):
        (tr, ev, dy, _rp, ls), _occ, _aal = sim([5], [3.0], [10.0], [0.0], [0.0], [0.0], [366], [0], 300)
        assert len(set(zip(tr.tolist(), ev.tolist()))) == len(ls)
        assert set(dy.tolist()) == {366}
        per_trial = np.bincount(tr, minlength=301)[1:]
        assert per_trial.max() >= 5
        # High-frequency repeats (>365 hits/yr) no longer fail on a 365-day ceiling thanks to bit-62 repeat IDs.
        (tr_hi, ev_hi, dy_hi, _rp_hi, ls_hi), _occ_hi, _aal_hi = sim([5], [400.0], [10.0], [0.0], [0.0], [0.0], [200], [0], 20)
        assert len(set(zip(tr_hi.tolist(), ev_hi.tolist()))) == len(ls_hi)
        assert set(dy_hi.tolist()) == {200}


def test_one_event_cannot_carry_two_rates_or_two_days():
    for sim in (kernel_sim, fallback_sim):
        with pytest.raises(ValueError, match="EventID 5 has two different annual rates"):
            sim([5, 6, 5], [0.01, 0.02, 0.05], [10.0] * 3, [1.0] * 3, [1.0] * 3, [50.0] * 3, [200] * 3, [0, 0, 1], 500)
        with pytest.raises(ValueError, match="EventID 5 has two different days of year"):
            sim([5, 6, 5], [0.01, 0.02, 0.01], [10.0] * 3, [1.0] * 3, [1.0] * 3, [50.0] * 3, [200, 200, 100], [0, 0, 1], 500)


def _one_event_table(cat, rate, day, *, trials=100_000, mean=120.0):
    return simulate_elt_arrays_to_yelt(
        sim_set_id="k3-cache", name="k3 cache", event_catalog_id=cat,
        event_ids=np.array([501], dtype=np.uint64), annual_rates=_f([rate]), mean_losses=_f([mean]),
        sd_indep=_f([10.0]), sd_corr=_f([10.0]), max_losses=_f([600.0]),
        days=np.array([day], dtype=np.uint16), rp_ids=np.array([0], dtype=np.int32),
        region_peril_keys=["US-FL-WS"], num_trials=trials, seed=3, repeat_days=REPEAT_OWN_DAY,
    )


def test_stored_occurrences_never_change_the_answer():
    cat = "K3_CACHE_CAT"
    path = es._occ_path(cat, 3, 100_000)
    path.unlink(missing_ok=True)
    first, _ = _one_event_table(cat, 0.01, 200)
    assert path.exists()
    # Same catalogue and seed, but the event now has another rate and day.
    second, stated = _one_event_table(cat, 0.05, 100)
    assert stated == pytest.approx(6.0)
    assert float(second.losses.sum()) / 100_000 == pytest.approx(6.0, rel=0.04), "AAL follows the new rate"
    assert set(second.day_of_year.tolist()) <= {100, 101, 102}
    assert len(second.losses) == pytest.approx(5_000, rel=0.06)
    # A clean store gives the very same table: the store is only a shortcut.
    path.unlink()
    fresh, _ = _one_event_table(cat, 0.05, 100)
    for name in ("trial_ids", "event_ids", "day_of_year", "rp_ids", "losses"):
        assert np.array_equal(getattr(second, name), getattr(fresh, name)), name
    # Going back to the first rate and day gives the first table again.
    again, _ = _one_event_table(cat, 0.01, 200)
    assert np.array_equal(again.trial_ids, first.trial_ids) and np.array_equal(again.losses, first.losses)
    assert float(first.losses.sum()) / 100_000 == pytest.approx(1.2, rel=0.08)


def test_a_store_written_before_this_fix_is_rebuilt_not_trusted():
    cat = "K3_OLD_STORE_CAT"
    path = es._occ_path(cat, 3, 2_000)
    # Old layout: no rate, no catalogue day, and two hits in trial 7 on the same day.
    pq.write_table(
        pa.table({
            "trial_id": pa.array([7, 7], type=pa.uint32()),
            "event_id": pa.array([501, 501], type=pa.uint64()),
            "day_of_year": pa.array([200, 200], type=pa.uint16()),
            "z_corr": pa.array([0.1, -0.2], type=pa.float64()),
        }),
        path,
    )
    table, _ = _one_event_table(cat, 1.0, 200, trials=2_000, mean=20.0)
    assert len(table.losses) > 1_500, "the two stored hits were not used as the whole event"
    assert len(set(zip(table.trial_ids.tolist(), table.event_ids.tolist()))) == len(table.losses)
    assert set(table.day_of_year.tolist()) == {200}
    stored = pq.read_table(path)
    assert {"annual_rate", "catalog_day"} <= set(stored.column_names)
    assert stored.num_rows == len(table.losses)
    assert set(stored["annual_rate"].to_pylist()) == {1.0} and set(stored["catalog_day"].to_pylist()) == {200}


def test_area_rows_are_reconciled_to_all_one_occurrence_at_a_time():
    from app.engine.sim_generator import YeltTable

    def table(trial, event, day, loss, sid):
        return YeltTable(
            sim_set_id=sid, name=sid, event_catalog_id="C", num_trials=2, currency="USD",
            trial_ids=np.array(trial, dtype=np.uint32), event_ids=np.array(event, dtype=np.uint64),
            day_of_year=np.array(day, dtype=np.uint16), rp_ids=np.zeros(len(loss), dtype=np.int32),
            losses=_f(loss), content_hash=sid, region_peril_keys=["US-TX-EQ"],
        )

    # Trial 1: event 9 (areas 6 + 4, ALL 20) and repeat hit of event 9 (areas 3 + 1, ALL 2).
    rep9 = es._repeat_event_id(9, 1)
    area = table([1, 1, 1, 1, 2], [9, 9, rep9, rep9, 9], [200, 200, 200, 200, 200], [6.0, 4.0, 3.0, 1.0, 5.0], "area")
    whole = table([1, 1, 2], [9, rep9, 9], [200, 200, 200], [20.0, 2.0, 5.0], "all")
    out = es.reconcile_area_yelt_to_portfolio_all(area, whole)
    assert np.allclose(out.losses, [12.0, 8.0, 1.5, 0.5, 5.0])


# ─────────────────────────────────────────────────────────────────────────────
# 3 and 4. Rows that cannot be honoured, and the fallback's checks
# ─────────────────────────────────────────────────────────────────────────────


def _brute_report(rate, mean, sdi, sdc, cap):
    n_sd = n_cap = 0
    first_sd = first_cap = -1
    stated = simulated = 0.0
    for i in range(len(rate)):
        if not (rate[i] > 0.0 and mean[i] > 0.0):
            continue
        stated += rate[i] * mean[i]
        has_cap = cap[i] > 0.0 and math.isfinite(cap[i])
        if has_cap and mean[i] > cap[i]:
            n_cap += 1
            first_cap = i if first_cap < 0 else first_cap
            simulated += rate[i] * cap[i]
            continue
        simulated += rate[i] * mean[i]
        # Largest variance of a loss on [0, cap] with this mean is mean x (cap - mean).
        if has_cap and (sdi[i] + sdc[i]) ** 2 > 0.999 * mean[i] * (cap[i] - mean[i]) * (1.0 + 1e-11):
            n_sd += 1
            first_sd = i if first_sd < 0 else first_sd
    return n_sd, first_sd, n_cap, first_cap, stated, simulated


def test_input_report_matches_brute_force_in_kernel_and_fallback():
    rng = np.random.default_rng(5)
    n = 4_000
    rate = np.where(rng.random(n) < 0.1, 0.0, rng.uniform(0.001, 0.5, n))
    mean = rng.lognormal(3.0, 1.0, n)
    sd = mean * rng.uniform(0.1, 6.0, n)
    share = rng.random(n)
    cap = np.where(rng.random(n) < 0.2, 0.0, mean * rng.uniform(0.2, 12.0, n))
    sdi, sdc = sd * share, sd * (1.0 - share)
    want = _brute_report(rate.tolist(), mean.tolist(), sdi.tolist(), sdc.tolist(), cap.tolist())
    assert want[0] > 100 and want[2] > 100, "the random rows really contain both kinds"
    got_kernel = rle.elt_input_report(rate, mean, sdi, sdc, cap)
    got_numpy = es._elt_input_report_numpy(rate, mean, sdi, sdc, cap)
    for got in (got_kernel, got_numpy):
        assert tuple(got[:4]) == want[:4]
        assert got[4] == pytest.approx(want[4], rel=1e-12) and got[5] == pytest.approx(want[5], rel=1e-12)
    rep = elt_input_report(rate, mean, sdi, sdc, cap)
    assert (rep["sd_cut_rows"], rep["exposure_below_mean_rows"]) == (want[0], want[2])


@pytest.mark.parametrize("sim", [kernel_sim, fallback_sim], ids=["kernel", "fallback"])
def test_cut_rows_are_simulated_as_the_report_says(sim):
    trials = 40_000 if sim is kernel_sim else 4_000
    # Row A: SD 160 asked, but a loss on [0, 200] with mean 50 cannot exceed sqrt(50 x 150) = 86.6.
    (_t, _e, _d, _r, ls), _o, _a = sim([1], [1.0], [50.0], [80.0], [80.0], [200.0], [200], [0], trials)
    limit = math.sqrt(0.999 * 50.0 * 150.0)
    assert ls.mean() == pytest.approx(50.0, rel=0.04)
    assert ls.std() == pytest.approx(limit, rel=0.03)
    assert ls.min() >= 0.0 and ls.max() <= 200.0
    # Row B: exposure 30 below mean 50, rate 2. Every loss is 30; the stated AAL is still 100.
    (_t, _e, _d, _r, ls), _o, stated = sim([2], [2.0], [50.0], [5.0], [5.0], [30.0], [200], [0], trials)
    assert np.all(ls == 30.0)
    assert stated == pytest.approx(100.0)
    assert ls.sum() / trials == pytest.approx(60.0, rel=0.03)
    # Row C: no exposure and a CV of 10. Nothing is cut: the bound is raised to fit the SD.
    (_t, _e, _d, _r, ls), _o, _a = sim([3], [5.0], [5.0], [50.0], [0.0], [0.0], [200], [0], trials)
    assert ls.mean() == pytest.approx(5.0, rel=0.12)
    assert ls.std() == pytest.approx(50.0, rel=0.10)
    assert ls.max() <= 5.0 + 2500.0 / (0.999 * 5.0) + 1e-6


def test_warnings_name_the_first_row_and_both_aals():
    ev = np.array([11, 12, 13, 14], dtype=np.uint64)
    rate, mean = _f([1.0, 1.0, 2.0, 1.0]), _f([50.0, 50.0, 50.0, 5.0])
    sdi, sdc, cap = _f([6.0, 80.0, 1.0, 50.0]), _f([6.0, 80.0, 1.0, 0.0]), _f([200.0, 200.0, 30.0, 0.0])
    msgs, rep = elt_input_warnings(
        event_ids=ev, annual_rates=rate, mean_losses=mean, sd_indep=sdi, sd_corr=sdc, max_losses=cap,
        rp_ids=np.array([0, 1, 0, 1], dtype=np.int32), region_peril_keys=["US-FL-WS", "US-TX-WS"],
    )
    assert rep == {
        "sd_cut_rows": 1, "first_sd_cut_row": 1, "exposure_below_mean_rows": 1,
        "first_exposure_below_mean_row": 2, "stated_aal": 205.0, "simulated_aal": 165.0,
    }
    assert len(msgs) == 2
    assert "EventID 12 (US-TX-WS)" in msgs[0] and "160" in msgs[0] and "86.5" in msgs[0]
    assert "EventID 13 (US-FL-WS)" in msgs[1] and "165.0000" in msgs[1] and "205.0000" in msgs[1]
    clean, _ = elt_input_warnings(
        event_ids=ev[:1], annual_rates=rate[:1], mean_losses=mean[:1], sd_indep=sdi[:1], sd_corr=sdc[:1],
        max_losses=cap[:1],
    )
    assert clean == []


def test_fallback_rejects_what_the_kernel_rejects():
    ok = dict(rate=[0.5], mean=[10.0], sdi=[1.0], sdc=[1.0], cap=[50.0], day=[200])
    bad_cases = [
        ("mean_loss", dict(mean=[float("nan")])),
        ("mean_loss", dict(mean=[float("inf")])),
        ("mean_loss", dict(mean=[-5.0])),
        ("standard deviation", dict(sdi=[float("nan")])),
        ("standard deviation", dict(sdc=[-1.0])),
        ("no day of year", dict(day=[0])),
        ("maximum allowed rate", dict(rate=[5000.0])),
    ]
    for word, change in bad_cases:
        row = {**ok, **change}
        for sim in (kernel_sim, fallback_sim):
            with pytest.raises(ValueError, match=word):
                sim([1], row["rate"], row["mean"], row["sdi"], row["sdc"], row["cap"], row["day"], [0], 200)
    # A negative mean on a row with no rate is still an error in both (the row is not skipped quietly).
    for sim in (kernel_sim, fallback_sim):
        with pytest.raises(ValueError, match="mean_loss"):
            sim([1, 2], [0.5, 0.0], [10.0, -5.0], [1.0, 1.0], [1.0, 1.0], [50.0, 50.0], [200, 200], [0, 0], 200)
    assert "NOT the kernel's" in es._simulate_elt_python_fallback.__doc__


def test_fallback_agrees_with_the_kernel_in_distribution():
    rng = np.random.default_rng(3)
    n = 40
    ev = np.arange(1, n + 1)
    rate = rng.uniform(0.05, 0.4, n)
    mean = rng.uniform(10.0, 60.0, n)
    args = (ev, rate, mean, mean * 0.2, mean * 0.3, mean * 6.0, np.full(n, 200), np.zeros(n, dtype=int), 4_000)
    (k_tr, _e, _d, _r, k_ls), _o, k_aal = kernel_sim(*args)
    (f_tr, _e, _d, _r, f_ls), _o, f_aal = fallback_sim(*args)
    stated = float(np.sum(rate * mean))
    assert k_aal == pytest.approx(stated) and f_aal == pytest.approx(stated)
    assert k_ls.sum() / 4_000 == pytest.approx(stated, rel=0.04)
    assert f_ls.sum() / 4_000 == pytest.approx(stated, rel=0.04)
    assert np.quantile(f_ls, 0.99) == pytest.approx(np.quantile(k_ls, 0.99), rel=0.06)
    # Different random numbers: the two do not give the same rows.
    assert len(k_ls) != len(f_ls) or not np.array_equal(k_tr, f_tr)


# ─────────────────────────────────────────────────────────────────────────────
# 5. Same ELT, same table
# ─────────────────────────────────────────────────────────────────────────────


def _elt_rows(n_events=60, seed=4):
    rng = np.random.default_rng(seed)
    keys = ["US-TX-WS", "US-FL-WS", "US-AL-WS"]
    rows = []
    for i in range(n_events):
        rate = float(rng.uniform(0.002, 0.2))
        day = int(rng.integers(150, 320))
        for key in keys[: 1 + i % 3]:
            mean = float(rng.lognormal(2.5, 0.8))
            rows.append(dict(
                event_id=1000 + i, annual_rate=rate, mean_loss=mean, sd_indep=mean * 0.4, sd_corr=mean * 0.5,
                max_loss=mean * 15.0, region_peril_key=key, day_of_year=day,
            ))
    return rows


def _arrays(rows, key_order):
    idx = {k: i for i, k in enumerate(key_order)}
    return dict(
        event_ids=np.array([r["event_id"] for r in rows], dtype=np.uint64),
        annual_rates=_f([r["annual_rate"] for r in rows]),
        mean_losses=_f([r["mean_loss"] for r in rows]),
        sd_indep=_f([r["sd_indep"] for r in rows]),
        sd_corr=_f([r["sd_corr"] for r in rows]),
        max_losses=_f([r["max_loss"] for r in rows]),
        days=np.array([r["day_of_year"] for r in rows], dtype=np.uint16),
        rp_ids=np.array([idx[r["region_peril_key"]] for r in rows], dtype=np.int32),
        region_peril_keys=list(key_order),
    )


def _same_table(a, b):
    assert a.region_peril_keys == b.region_peril_keys and a.num_trials == b.num_trials
    for name in ("trial_ids", "event_ids", "day_of_year", "rp_ids", "losses"):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name
    # The stored hash also covers the sim set id, so it is compared only for one id.
    if a.sim_set_id == b.sim_set_id:
        assert a.content_hash == b.content_hash


def _store():
    """A sim-set store and lineage registry on the test database (no need to start the whole app)."""
    from app.services.lineage import LineageRegistry
    from app.services.sim_sets import SimSetStore

    return SimSetStore(), LineageRegistry(persist=True)


def test_content_seed_ignores_row_order_and_follows_the_content():
    rows = _elt_rows()
    base = dict(event_catalog_id="K3_SEED_CAT", seed=42, num_trials=20_000)
    s0 = elt_content_seed(**base, **_arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"]))
    assert 0 < s0 < 2**53, "small enough to pass through JSON unchanged"
    shuffled = [rows[i] for i in np.random.default_rng(1).permutation(len(rows))]
    assert elt_content_seed(**base, **_arrays(shuffled, ["US-AL-WS", "US-TX-WS", "US-FL-WS"])) == s0
    # Rows with no rate do not count.
    padded = rows + [dict(rows[0], event_id=99_999, annual_rate=0.0)]
    assert elt_content_seed(**base, **_arrays(padded, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])) == s0
    # Any change to what is simulated changes it.
    seeds = {s0}
    for field, value in (("mean_loss", 1.0001), ("sd_indep", 1.01), ("sd_corr", 1.01), ("max_loss", 1.01), ("annual_rate", 1.01)):
        changed = [dict(r) for r in rows]
        changed[7][field] *= value
        seeds.add(elt_content_seed(**base, **_arrays(changed, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])))
    moved = [dict(r) for r in rows]
    moved[0]["region_peril_key"] = "US-AL-WS"
    seeds.add(elt_content_seed(**base, **_arrays(moved, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])))
    seeds.add(elt_content_seed(**{**base, "seed": 43}, **_arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])))
    seeds.add(elt_content_seed(**{**base, "num_trials": 10_000}, **_arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])))
    assert len(seeds) == 9


def test_same_elt_gives_the_same_table_in_any_row_order():
    rows = _elt_rows()
    common = dict(sim_set_id="k3-same", name="k3", event_catalog_id="K3_SAME_CAT", num_trials=20_000,
                  seed=42, repeat_days=REPEAT_OWN_DAY)
    first, aal = simulate_elt_arrays_to_yelt(**common, **_arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"]))
    again, _ = simulate_elt_arrays_to_yelt(**common, **_arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"]))
    _same_table(first, again)
    shuffled = [rows[i] for i in np.random.default_rng(9).permutation(len(rows))]
    other_order, aal2 = simulate_elt_arrays_to_yelt(**common, **_arrays(shuffled, ["US-AL-WS", "US-TX-WS", "US-FL-WS"]))
    _same_table(first, other_order)
    assert aal2 == pytest.approx(aal, rel=1e-12)
    assert first.region_peril_keys == ["US-AL-WS", "US-FL-WS", "US-TX-WS"]
    assert len(first.losses) > 5_000
    # The table is sorted the way every loader expects.
    order = np.lexsort((first.rp_ids, first.event_ids, first.day_of_year, first.trial_ids))
    assert np.array_equal(order, np.arange(len(order)))
    # Another ELT is another table.
    changed = [dict(r) for r in rows]
    changed[3]["mean_loss"] *= 1.5
    third, _ = simulate_elt_arrays_to_yelt(**common, **_arrays(changed, ["US-TX-WS", "US-FL-WS", "US-AL-WS"]))
    assert third.content_hash != first.content_hash
    # Raw kernel, with row keys: same rows in reverse give the same arrays.
    arr = _arrays(rows, ["US-TX-WS", "US-FL-WS", "US-AL-WS"])
    keys = es._row_keys_for(arr["rp_ids"], arr["region_peril_keys"])
    cols = [arr[k] for k in ("event_ids", "annual_rates", "mean_losses", "sd_indep", "sd_corr", "max_losses", "days", "rp_ids")]
    fwd = kernel_sim(*cols, 20_000, keys=keys)[0]
    rev = kernel_sim(*[c[::-1] for c in cols], 20_000, keys=keys[::-1])[0]
    for a, b in zip(fwd, rev):
        assert np.array_equal(a, b)
    # The fallback is order-independent too.
    small = [c[:12] for c in cols]
    fwd = fallback_sim(*small, 3_000, keys=keys[:12])[0]
    rev = fallback_sim(*[c[::-1] for c in small], 3_000, keys=keys[:12][::-1])[0]
    for a, b in zip(fwd, rev):
        assert np.array_equal(a, b)


def test_upload_twice_and_reordered_gives_the_same_stored_table_and_keeps_the_seed():
    SIM_STORE, LINEAGE = _store()

    rows = _elt_rows(n_events=30, seed=8)
    rows.append(dict(event_id=5000, annual_rate=0.5, mean_loss=50.0, sd_indep=1.0, sd_corr=1.0, max_loss=30.0,
                     region_peril_key="US-FL-WS", day_of_year=250))

    def upload(the_rows):
        req = EltIngestRequest(
            name="K3 repeat upload", event_catalog_id="K3_UPLOAD_CAT", seed=42, loss_unit="USD_M", vendor="RMS",
            rows=[EltRowInput(**r) for r in the_rows],
        )
        detail = SIM_STORE.ingest_elt(req, LINEAGE)
        return detail, SIM_STORE.get_yelt(detail.sim_set_id)

    d1, t1 = upload(rows)
    d2, t2 = upload(rows)
    d3, t3 = upload(rows[::-1])
    assert len({d1.sim_set_id, d2.sim_set_id, d3.sim_set_id}) == 3
    _same_table(t1, t2)
    _same_table(t1, t3)
    seeds = {d.manifest.parameters["deal_seed"] for d in (d1, d2, d3)}
    assert len(seeds) == 1 and isinstance(next(iter(seeds)), int)
    # The seed is in the stored manifest, not only in the reply.
    stored = LINEAGE.get_manifest(d1.manifest.manifest_id)
    assert stored is not None and stored.parameters["deal_seed"] == next(iter(seeds))
    assert json.loads(json.dumps(stored.parameters))["deal_seed"] == float(next(iter(seeds)))
    # The stored seed rebuilds the table.
    rebuilt, _ = simulate_elt_to_yelt(
        sim_set_id="k3-rebuild", name="x", event_catalog_id="K3_UPLOAD_CAT",
        rows=[EltRowInput(**r) for r in rows], seed=42, deal_seed=next(iter(seeds)), repeat_days=REPEAT_OWN_DAY,
    )
    assert np.array_equal(rebuilt.losses, t1.losses) and np.array_equal(rebuilt.trial_ids, t1.trial_ids)
    # The exposure-below-mean row is reported, with both AALs.
    stated = sum(r["annual_rate"] * r["mean_loss"] for r in rows)
    note = next(w for w in d1.warnings if "Exposure below the mean" in w)
    assert "EventID 5000 (US-FL-WS)" in note
    assert f"{stated - 0.5 * 20.0:,.4f}" in note and f"{stated:,.4f}" in note
    assert float(t1.losses.sum()) / t1.num_trials == pytest.approx(stated - 10.0, rel=0.03)
    # Repeat hits in the stored table are separate occurrences via bit-62 event IDs, preserving day 250.
    assert len(set(zip(t1.trial_ids.tolist(), t1.event_ids.tolist(), t1.rp_ids.tolist()))) == len(t1.losses)
    base_ev = np.where((t1.event_ids & np.uint64(1 << 62)) != 0, t1.event_ids & np.uint64((1 << 46) - 1), t1.event_ids)
    mask = base_ev == 5000
    hits = np.bincount(t1.trial_ids[mask], minlength=t1.num_trials + 1)[1:]
    assert float(np.mean(hits >= 2)) == pytest.approx(1.0 - math.exp(-0.5) * 1.5, rel=0.05)
    assert set(t1.day_of_year[mask].tolist()) == {250}
    assert len(set(t1.event_ids[mask].tolist())) >= 2


def test_csv_upload_is_the_same_table_twice_and_in_any_row_order():
    SIM_STORE, LINEAGE = _store()

    rows = _elt_rows(n_events=30, seed=12)
    header = "EventId,Rate,Loss,StdDevI,StdDevC,Exposure,region_peril_key,day_of_year\n"

    def upload(the_rows):
        body = header + "".join(
            f"{r['event_id']},{r['annual_rate']!r},{r['mean_loss']!r},{r['sd_indep']!r},{r['sd_corr']!r},"
            f"{r['max_loss']!r},{r['region_peril_key']},{r['day_of_year']}\n"
            for r in the_rows
        )
        detail = SIM_STORE.ingest_elt_bytes(
            raw_bytes=body.encode("utf-8"), filename="k3.csv", name="K3 csv", event_catalog_id="K3_CSV_CAT",
            currency="USD", lineage=LINEAGE, loss_unit="USD_M", vendor="RMS", seed=42,
        )
        return detail, SIM_STORE.get_yelt(detail.sim_set_id)

    d1, t1 = upload(rows)
    d2, t2 = upload(rows)
    d3, t3 = upload([rows[i] for i in np.random.default_rng(2).permutation(len(rows))])
    _same_table(t1, t2)
    _same_table(t1, t3)
    assert len(t1.losses) > 1_000
    assert len({d.manifest.parameters["deal_seed"] for d in (d1, d2, d3)}) == 1


def test_every_product_call_says_how_repeat_hits_are_dated():
    """`simulate_elt_to_yelt` still defaults to the old dating because an existing test pins it.

    So every call in the product must say which dating it wants, through `repeat_days_for`.
    That helper gives each repeat its own day, except for an upload that asks the platform
    to assign missing days, which a second existing test pins to the old dating.
    """
    app_dir = Path(es.__file__).resolve().parents[1]
    seen = 0
    problems: list[str] = []
    for path in sorted(app_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name not in {"simulate_elt_to_yelt", "simulate_elt_arrays_to_yelt"}:
                continue
            seen += 1
            value = next((k.value for k in node.keywords if k.arg == "repeat_days"), None)
            if path.name == "elt_simulator.py":
                # The rows wrapper forwards its own argument.
                ok = isinstance(value, ast.Name) and value.id == "repeat_days"
            else:
                ok = (
                    isinstance(value, ast.Call)
                    and getattr(value.func, "id", None) == "repeat_days_for"
                    and len(value.args) == 1
                    and getattr(value.args[0], "id", None) == "allow_non_seasonal_days"
                )
            if not ok:
                problems.append(
                    f"{path.relative_to(app_dir)}:{node.lineno} {name} does not pass "
                    "repeat_days=repeat_days_for(allow_non_seasonal_days)"
                )
    assert not problems, "\n".join(problems)
    assert seen >= 5, seen
    assert es.repeat_days_for(False) == REPEAT_OWN_DAY
    # The old dating is what merges repeat hits; the new one keeps them apart.
    rows = [EltRowInput(event_id=1, annual_rate=1.0, mean_loss=10.0, region_peril_key="US-FL-WS", day_of_year=200)]
    kw = dict(sim_set_id="k3-mode", name="x", event_catalog_id="K3_MODE_CAT", rows=rows, num_trials=2_000, seed=1)
    old, _ = simulate_elt_to_yelt(**kw, repeat_days=REPEAT_CATALOGUE_DAY)
    new, _ = simulate_elt_to_yelt(**kw, repeat_days=REPEAT_OWN_DAY)
    assert set(old.day_of_year.tolist()) == {200}
    assert set(new.day_of_year.tolist()) == {200}
    assert np.array_equal(old.trial_ids, new.trial_ids) and len(set(new.event_ids.tolist())) > 2
    with pytest.raises(ValueError, match="repeat_days"):
        simulate_elt_to_yelt(**kw, repeat_days="whatever")


# ─────────────────────────────────────────────────────────────────────────────
# 6. Methodology text
# ─────────────────────────────────────────────────────────────────────────────


def test_methodology_page_and_contract_state_the_rule():
    repo = Path(es.__file__).resolve().parents[3]
    page = (repo / "frontend" / "src" / "components" / "CatModelingMethodology.tsx").read_text(encoding="utf-8")
    assert "hypot(" not in page, "the old root-sum-of-squares wording is gone"
    assert "StdDevI + StdDevC" in page
    assert "sqrt(sum StdDevI²) + sum StdDevC" in page
    contract = (repo / "docs" / "CONTRACTS.md").read_text(encoding="utf-8")
    assert "sqrt(sum StdDevI^2) + sum StdDevC" in contract
    assert "elt_content_seed" in contract


# ─────────────────────────────────────────────────────────────────────────────
# 7. Year mapping
# ─────────────────────────────────────────────────────────────────────────────


def _spearman(a, b):
    """Rank correlation. Equal values get a random order, so ties never look like a trend."""
    rng = np.random.default_rng(12345)
    ra = np.empty(len(a))
    ra[np.lexsort((rng.random(len(a)), a))] = np.arange(len(a))
    rb = np.empty(len(b))
    rb[np.lexsort((rng.random(len(b)), b))] = np.arange(len(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def _reference_rho_one(source, target, rng):
    """rho = 1 the slow way: rank the target with a random tie-break, then match ranks."""
    order = np.lexsort((rng.random(len(target)), target))
    out = np.empty(len(source))
    out[order] = np.sort(source)
    return out


def test_rho_one_breaks_target_ties_with_a_seeded_draw():
    n = 20_000
    rng = np.random.default_rng(21)
    master = np.where(rng.random(n) < 0.86, 0.0, rng.lognormal(3.0, 1.0, n))
    set_a = np.where(rng.random(n) < 0.5, 0.0, rng.lognormal(2.0, 1.0, n))
    set_b = np.where(rng.random(n) < 0.5, 0.0, rng.lognormal(2.0, 1.0, n))
    map_a = rle.iman_conover_sources_rust(set_a, master, 1.0, 101)
    map_b = rle.iman_conover_sources_rust(set_b, master, 1.0, 202)
    assert np.array_equal(map_a, rle.iman_conover_sources_rust(set_a, master, 1.0, 101)), "same seed, same map"
    assert not np.array_equal(map_a, rle.iman_conover_sources_rust(set_a, master, 1.0, 102))
    assert np.array_equal(np.sort(map_a), np.arange(n)), "every source year is used once"
    placed_a, placed_b = set_a[map_a], set_b[map_b]
    # Exact rank match where the master is not tied.
    order = np.argsort(master, kind="stable")
    strict = master[order][1:] > master[order][:-1]
    assert np.all(placed_a[order][1:][strict] >= placed_a[order][:-1][strict])
    zero = master == 0.0
    assert placed_a[~zero].min() >= placed_a[zero].max()
    # Inside the master's no-loss years: not ordered by trial number, and A and B are unrelated.
    trial_no = np.arange(n, dtype=np.float64)
    assert abs(_spearman(placed_a[zero], trial_no[zero])) < 0.03
    assert abs(_spearman(placed_a[zero], placed_b[zero])) < 0.03
    # Against the slow reference: same link between A and B overall and same share of joint loss years.
    ref_a = _reference_rho_one(set_a, master, np.random.default_rng(1))
    ref_b = _reference_rho_one(set_b, master, np.random.default_rng(2))
    assert _spearman(placed_a, placed_b) == pytest.approx(_spearman(ref_a, ref_b), abs=0.03)
    both = float(np.mean((placed_a > 0) & (placed_b > 0)))
    assert both == pytest.approx(float(np.mean((ref_a > 0) & (ref_b > 0))), abs=0.015)
    # With no target there is nothing to follow, so the years are not sorted either.
    free = rle.iman_conover_sources_rust(set_a, np.zeros(0), 1.0, 5)
    assert np.array_equal(np.sort(free), np.arange(n))
    assert abs(_spearman(set_a[free], trial_no)) < 0.03
    # 0 < rho < 1 is the same code as before: a clear but partial link to the master.
    part = rle.iman_conover_sources_rust(set_a, master, 0.7, 101)
    assert 0.15 < _spearman(set_a[part], master) < 0.75


def _native_three_region_table(native, seed=13):
    rng = np.random.default_rng(seed)
    trial, event, day, rp, loss = [], [], [], [], []
    next_event = 1
    for yr in range(1, native + 1):
        for _ in range(int(rng.poisson(1.5))):
            d = int(rng.integers(150, 300))
            for region in range(3):
                if rng.random() < 0.7:
                    trial.append(yr)
                    event.append(next_event)
                    day.append(d)
                    rp.append(region)
                    loss.append(float(rng.lognormal(1.0 + region, 1.0)))
            next_event += 1
    return (
        np.array(trial, dtype=np.uint32), np.array(event, dtype=np.uint64), np.array(day, dtype=np.uint16),
        np.array(rp, dtype=np.int32), _f(loss),
    )


@pytest.mark.parametrize("native, book", [(3_000, 10_000), (6_400, 10_000), (15_000, 10_000)])
def test_trial_count_that_does_not_divide_the_book_keeps_each_region_aal(native, book):
    trial, event, day, rp, loss = _native_three_region_table(native)
    target = np.random.default_rng(1).lognormal(2.0, 1.0, book)
    out = rle.map_cross_vendor_groups_rust(
        trial, event, day, rp, loss, native, book, [([0, 1, 2], 0.7, 99, target)], None
    )
    o_trial, o_event, _o_day, o_rp, o_loss = out[:5]
    assert o_trial.min() >= 1 and o_trial.max() <= book
    for region in range(3):
        native_aal = float(loss[rp == region].sum()) / native
        book_aal = float(o_loss[o_rp == region].sum()) / book
        assert book_aal == pytest.approx(native_aal, rel=1e-9), f"region {region}"
    assert float(o_loss.sum()) / book == pytest.approx(float(loss.sum()) / native, rel=1e-9)
    # Events stay whole: every book copy of an event has the native event's regions.
    native_regions: dict[int, tuple[int, ...]] = {}
    for e, r in zip(event.tolist(), rp.tolist()):
        native_regions[e] = tuple(sorted(native_regions.get(e, ()) + (r,)))
    book_regions: dict[tuple[int, int], tuple[int, ...]] = {}
    for t, e, r in zip(o_trial.tolist(), o_event.tolist(), o_rp.tolist()):
        book_regions[(t, e)] = tuple(sorted(book_regions.get((t, e), ()) + (r,)))
    assert all(regs == native_regions[e] for (_t, e), regs in book_regions.items())
    # The whole-table entry point follows the same rule when it is told the years are not used equally.
    order = np.argsort(np.bincount(trial, weights=loss, minlength=native + 1)[1:], kind="stable")
    slots = order[np.minimum(((np.arange(book) + 0.5) / book * native).astype(np.int64), native - 1)]
    mapped = float(np.bincount(trial, weights=loss, minlength=native + 1)[1:][slots].mean())
    one_factor = (float(loss.sum()) / native) / mapped
    e_out = rle.emit_mapped_years_rust(trial, event, day, rp, loss, native, slots.astype(np.int32), one_factor, None)
    for region in range(3):
        assert float(e_out[4][e_out[3] == region].sum()) / book == pytest.approx(
            float(loss[rp == region].sum()) / native, rel=1e-9
        )


def test_trial_count_that_divides_the_book_is_copied_untouched():
    native, book = 2_500, 10_000
    trial, event, day, rp, loss = _native_three_region_table(native)
    target = np.random.default_rng(1).lognormal(2.0, 1.0, book)
    out = rle.map_cross_vendor_groups_rust(
        trial, event, day, rp, loss, native, book, [([0, 1, 2], 0.7, 99, target)], None
    )
    # Every native row appears exactly four times, bit for bit.
    assert np.array_equal(np.sort(out[4]), np.sort(np.tile(loss, 4)))
