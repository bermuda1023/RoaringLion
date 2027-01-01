"""F-026 (kernel, part 1): per-occurrence grouping is correct and worked out once per table.

The rule under test
-------------------
An occurrence is the set of loss-table rows that share `(trial_id, event_id)`, on whatever day.
Its rows can sit in different region-perils. Occurrence terms, filters, triggers and OEP act
on the occurrence total. Inside a trial, occurrences are taken in order of their first day, then
by the position of their first row. One event id on two days of one trial is one occurrence.

How it is tested
----------------
Every number is compared with a brute-force reference written here in plain Python. The
reference never calls the kernel or the helpers under test. It is checked through the
single-term entry points, `eval_dag_rust` (inner loop parallel and not), `eval_dags_batch_rust`
and `evaluate_programme_dag` (with and without metrics), on tables with one row per
occurrence, split occurrences, interleaved rows, rows in any order, mostly empty trials,
long trials, a repeat of one event id on two days, negative rows and unsorted trial ids.
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path

import numpy as np
import pytest
import roaring_lion_engine as rle

from app.engine import occurrences as occ_mod
from app.engine import retro_market, slice_runner, yelt_reshaper
from app.engine.occurrences import build_occurrence_index, occurrence_index
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_programme_dag
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.lineage import LineageRegistry

TOL = dict(rtol=1e-9, atol=1e-9)
RP_KEYS = ["US-FL-WS", "US-SE-WS"]

# ─────────────────────────────────────────────────────────────────────────────
# Test tables
# ─────────────────────────────────────────────────────────────────────────────

KINDS = [
    "single",          # one row per occurrence, sorted
    "split",           # 1-5 rows per occurrence, sorted by (trial, day, event id)
    "interleaved",     # two events on one day whose rows alternate A, B, A, B
    "shuffled",        # rows of a trial in any order (day order is not row order)
    "mostly_empty",    # 300 trials, a dozen with rows
    "long_trial",      # trials with far more than 32 rows
    "repeat",          # one event id on two days of the same trial
    "negatives",       # split occurrences with some negative rows
    "unsorted_trials", # trial ids not in order
]


class Table:
    def __init__(self, kind, trial, event, day, rp, loss, num_trials):
        self.kind = kind
        self.trial = np.ascontiguousarray(trial, dtype=np.uint32)
        self.event = np.ascontiguousarray(event, dtype=np.uint64)
        self.day = np.ascontiguousarray(day, dtype=np.uint16)
        self.rp = np.ascontiguousarray(rp, dtype=np.int32)
        self.loss = np.ascontiguousarray(loss, dtype=np.float64)
        self.num_trials = int(num_trials)

    @property
    def n(self):
        return int(self.trial.shape[0])


def _make_table(kind: str, seed: int = 11) -> Table:
    rng = np.random.default_rng(seed + KINDS.index(kind))
    num_trials = 300 if kind == "mostly_empty" else 36
    live = list(range(1, num_trials + 1))
    if kind == "mostly_empty":
        live = sorted(int(x) + 1 for x in rng.choice(num_trials, size=12, replace=False))
    rows: list[tuple[int, int, int, int, float]] = []  # trial, day, event id, rp, loss
    repeat_id = 9_000_000_000_123

    def add_occurrence(t: int, day: int, eid: int, n_rows: int) -> list[tuple[int, int, int, int, float]]:
        total = float(rng.lognormal(3.1, 0.9))
        w = rng.random(n_rows) + 0.1
        w /= w.sum()
        return [(t, day, eid, int(rng.integers(0, 2)), total * float(w[j])) for j in range(n_rows)]

    for t in live:
        k = int(rng.integers(0, 9))
        if kind == "long_trial" and t in (3, 7, 20):
            k = 22
        # Days are drawn with repeats, so two different events can fall on one day.
        days = sorted(int(d) for d in rng.integers(1, 366, size=k))
        trial_rows: list[tuple[int, int, int, int, float]] = []
        for d in days:
            eid = int(rng.integers(1, 2**62))
            n_rows = 1 if kind == "single" else int(rng.integers(1, 6))
            trial_rows += add_occurrence(t, d, eid, n_rows)
        if kind == "repeat" and t % 3 == 0:
            trial_rows += add_occurrence(t, 40, repeat_id, 2)
            trial_rows += add_occurrence(t, 250, repeat_id, 3)
        if kind == "interleaved":
            a = add_occurrence(t, 180, int(rng.integers(1, 2**62)), 3)
            b = add_occurrence(t, 180, int(rng.integers(1, 2**62)), 3)
            trial_rows += [a[0], b[0], a[1], b[1], a[2], b[2]]
            # Sort on (day) only and keep the hand-made order inside the day.
            trial_rows.sort(key=lambda r: r[1])
        else:
            trial_rows.sort(key=lambda r: (r[1], r[2], r[3]))
        if kind == "shuffled":
            trial_rows = [trial_rows[i] for i in rng.permutation(len(trial_rows))]
        rows += trial_rows
    if kind == "negatives":
        rows = [
            (t, d, e, rp, (-0.3 * l if rng.random() < 0.12 else l)) for (t, d, e, rp, l) in rows
        ]
    if kind == "unsorted_trials":
        rows = [rows[i] for i in rng.permutation(len(rows))]
    cols = list(zip(*rows)) if rows else [[], [], [], [], []]
    return Table(kind, cols[0], cols[2], cols[1], cols[3], cols[4], num_trials)


TABLES = {kind: _make_table(kind) for kind in KINDS}


def test_tables_have_the_shapes_they_claim():
    def rows_per_trial(tab):
        return np.bincount(tab.trial, minlength=tab.num_trials + 1)

    assert rows_per_trial(TABLES["long_trial"]).max() > 32
    assert (rows_per_trial(TABLES["mostly_empty"])[1:] == 0).sum() >= 280
    assert np.any(np.diff(TABLES["unsorted_trials"].trial.astype(np.int64)) < 0)
    assert np.all(np.diff(TABLES["shuffled"].trial.astype(np.int64)) >= 0)
    assert np.any(TABLES["negatives"].loss < 0)
    rep = TABLES["repeat"]
    hit = rep.event == 9_000_000_000_123
    assert len({(int(t), int(d)) for t, d in zip(rep.trial[hit], rep.day[hit])}) > len(set(rep.trial[hit].tolist()))
    # Every table except the single-row one really has occurrences on more than one row.
    for kind in KINDS:
        tab = TABLES[kind]
        keys = {(int(t), int(e), int(d)) for t, e, d in zip(tab.trial, tab.event, tab.day)}
        assert (len(keys) < tab.n) == (kind != "single"), kind


# ─────────────────────────────────────────────────────────────────────────────
# Brute-force reference. Plain Python; does not call the kernel.
# ─────────────────────────────────────────────────────────────────────────────


def ref_occurrences(tab: Table, *, per_row: bool = False, use_day: bool = True) -> dict[int, list[list[int]]]:
    """trial id -> row lists of its occurrences, grouped strictly on (trial, event_id), ordered by (min_day, first_row)."""
    by_trial: dict[int, dict[tuple, list[int]]] = {}
    for i in range(tab.n):
        if per_row:
            key = ("row", i)
        else:
            key = (int(tab.event[i]),)
        by_trial.setdefault(int(tab.trial[i]), {}).setdefault(key, []).append(i)
    out: dict[int, list[list[int]]] = {}
    for t, groups in by_trial.items():
        occs = list(groups.items())
        if not per_row:
            occs.sort(key=lambda kv: (min(int(tab.day[j]) for j in kv[1]) if use_day else 0, kv[1][0]))
        out[t] = [rows for _key, rows in occs]
    return out


def p_occ_xl(p):
    def period(totals):
        limit, att, fr = p["occ_limit"], p["occ_attachment"], p.get("occ_franchise", 0.0)
        k = p.get("reinstatements")
        cap = math.inf if k is None else (1.0 + max(k, 0.0)) * limit
        rcap = math.inf if k is None else max(k, 0.0) * limit
        cum, rip, ceded = 0.0, 0.0, []
        for g in totals:
            if g <= 0.0 or g < fr:
                ceded.append(0.0)
                continue
            take = min(min(max(g - att, 0.0), max(limit, 0.0)), max(cap - cum, 0.0))
            prev = cum
            cum += take
            if take > 0.0 and p.get("rip_rate", 0.0) > 0.0 and limit > 0.0:
                newly = max(min(cum, rcap) - min(prev, rcap), 0.0)
                rip += newly / limit * p["rip_rate"] * p.get("deposit_premium", 0.0) * p["placed_share"]
            ceded.append(take * p["placed_share"])
        return ceded, rip

    return period


def p_agg_xl(p):
    def period(totals):
        cum_subject, cum_layer, ceded = 0.0, 0.0, []
        for g in totals:
            if g <= 0.0 or g < p["per_event_franchise"]:
                ceded.append(0.0)
                continue
            cum_subject += g if p["per_event_cap"] is None else min(g, p["per_event_cap"])
            target = min(max(cum_subject - p["agg_attachment"], 0.0), max(p["agg_limit"], 0.0))
            take = max(target - cum_layer, 0.0)
            cum_layer += take
            ceded.append(take * p["placed_share"])
        return ceded, 0.0

    return period


def p_quota_share(p):
    def period(totals):
        agg_cap = math.inf if p["agg_cap"] is None else p["agg_cap"]
        cum, ceded = 0.0, []
        for g in totals:
            if g <= 0.0:
                ceded.append(0.0)
                continue
            raw = g * p["cession_share"]
            if p["event_cap"] is not None:
                raw = min(raw, p["event_cap"])
            take = min(raw, max(agg_cap - cum, 0.0))
            cum += take
            ceded.append(take * p["placed_share"])
        return ceded, 0.0

    return period


def p_surplus(p):
    def period(totals):
        lines, ret = p["num_lines"], p["retention_line"]
        if lines <= 0.0 or ret <= 0.0:
            return [0.0 for _ in totals], 0.0
        full = (lines + 1.0) * ret
        insured = p.get("subject_sum_insured", 0.0) or full
        theta = min(lines / (lines + 1.0), max((insured - ret) / insured, 0.0))
        return [
            (min(lines * ret, theta * g) * p["placed_share"] if g > 0.0 and theta > 0.0 else 0.0)
            for g in totals
        ], 0.0

    return period


def p_cascade(layers):
    def period(totals):
        caps = [
            math.inf if l.get("reinstatements") is None else (1.0 + max(l["reinstatements"], 0.0)) * l["occ_limit"]
            for l in layers
        ]
        used = [0.0] * len(layers)
        rip, ceded = 0.0, []
        for g in totals:
            ev_ceded, eroded_below, cursor = 0.0, 0.0, 0.0
            for i, l in enumerate(layers):
                rem = max(caps[i] - used[i], 0.0) if math.isfinite(caps[i]) else math.inf
                eroded_here = max(caps[i] - rem, 0.0) if math.isfinite(caps[i]) else 0.0
                att = max(l["occ_attachment"], 0.0)
                a_eff = att if i == 0 else max(cursor, max(att - eroded_below, 0.0))
                fr = l.get("occ_franchise", 0.0)
                if not (fr > 0.0 and g < fr):
                    avail = min(max(l["occ_limit"], 0.0), rem)
                    take = min(max(g - a_eff, 0.0), avail) if avail > 1e-12 else 0.0
                    if take > 0.0:
                        prev = used[i]
                        used[i] += take
                        if l.get("rip_rate", 0.0) > 0.0 and l["occ_limit"] > 0.0:
                            k = l.get("reinstatements")
                            rcap = math.inf if k is None else max(k, 0.0) * l["occ_limit"]
                            newly = max(min(used[i], rcap) - min(prev, rcap), 0.0)
                            rip += newly / l["occ_limit"] * l["rip_rate"] * l.get("deposit_premium", 0.0) * l["placed_share"]
                        ev_ceded += take * l["placed_share"]
                    cursor = a_eff + take
                eroded_below += eroded_here
            ceded.append(ev_ceded)
        return ceded, rip

    return period


def ref_term(tab: Table, losses, period, *, per_row: bool = False, use_day: bool = True):
    """Per-row ceded, annual ceded, largest occurrence ceded and reinstatement premium."""
    losses = np.asarray(losses, dtype=np.float64)
    ev = np.zeros(tab.n)
    ann = np.zeros(tab.num_trials)
    mx = np.zeros(tab.num_trials)
    rip = np.zeros(tab.num_trials)
    for t, occs in ref_occurrences(tab, per_row=per_row, use_day=use_day).items():
        totals = [sum(float(losses[i]) for i in rows) for rows in occs]
        ceded, r = period(totals)
        ann[t - 1] = sum(ceded)
        mx[t - 1] = max([0.0] + list(ceded))
        rip[t - 1] = r
        # An occurrence's result goes back to its rows by positive loss; evenly if there is none.
        for rows, c in zip(occs, ceded):
            if c == 0.0:
                continue
            pos = sum(max(float(losses[i]), 0.0) for i in rows)
            for i in rows:
                ev[i] = c * max(float(losses[i]), 0.0) / pos if pos > 1e-12 else c / len(rows)
    return ev, ann, mx, rip


def ref_event_order(tab: Table, losses, p, *, per_row: bool = False):
    losses = np.asarray(losses, dtype=np.float64)
    out = np.zeros(tab.n)
    for _t, occs in ref_occurrences(tab, per_row=per_row).items():
        rank = 0
        for rows in occs:
            total = sum(float(losses[i]) for i in rows)
            if total > 0.0 and total >= p["min_loss_threshold"]:
                rank += 1
                if rank >= p["min_order"] and (p["max_order"] is None or rank <= p["max_order"]):
                    for i in rows:
                        out[i] = losses[i]
    return out


def ref_loss_size(tab: Table, losses, min_loss, max_loss):
    losses = np.asarray(losses, dtype=np.float64)
    out = np.zeros(tab.n)
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            total = sum(float(losses[i]) for i in rows)
            if total >= min_loss and (max_loss is None or total <= max_loss):
                for i in rows:
                    out[i] = losses[i]
    return out


def ref_stream_stats(tab: Table, stream, *, use_day: bool = True):
    """Annual sum and largest occurrence total (never below zero) of a per-row stream."""
    stream = np.asarray(stream, dtype=np.float64)
    ann = np.zeros(tab.num_trials)
    mx = np.zeros(tab.num_trials)
    for i in range(tab.n):
        ann[int(tab.trial[i]) - 1] += float(stream[i])
    for t, occs in ref_occurrences(tab, use_day=use_day).items():
        mx[t - 1] = max([0.0] + [sum(float(stream[i]) for i in rows) for rows in occs])
    return ann, mx


def ref_ilw(tab: Table, losses, trigger, exhaustion, cap, kind):
    losses = np.asarray(losses, dtype=np.float64)

    def period(totals):
        pays, used = [], 0.0
        for g in totals:
            if kind == "PRO_RATA":
                raw = min(max((g - trigger) / (exhaustion - trigger), 0.0), 1.0) * cap
                p = min(raw, max(cap - used, 0.0))
            else:  # BINARY: the first occurrence at or above the trigger pays the cap
                p = cap if (g >= trigger and used == 0.0) else 0.0
            used += p
            pays.append(p)
        return pays, 0.0

    return ref_term(tab, losses, period)


# ─────────────────────────────────────────────────────────────────────────────
# Terms used throughout
# ─────────────────────────────────────────────────────────────────────────────


def _occ(reinstatements, franchise=0.0):
    return {
        "occ_limit": 40.0,
        "occ_attachment": 18.0,
        "occ_franchise": franchise,
        "reinstatements": reinstatements,
        "rip_rate": 1.0,
        "deposit_premium": 5.0,
        "placed_share": 0.8,
    }


OCC_VARIANTS = {
    "occ0": _occ(0.0),
    "occ1": _occ(1.0),
    "occ2": _occ(2.0),
    "occU": _occ(None),
    "occF": _occ(1.0, franchise=35.0),
}
AGG = {"agg_limit": 90.0, "agg_attachment": 40.0, "per_event_franchise": 8.0, "per_event_cap": 60.0, "placed_share": 0.9}
QS = {"cession_share": 0.4, "event_cap": 14.0, "agg_cap": 30.0, "placed_share": 1.0}
SUR = {"retention_line": 25.0, "num_lines": 3.0, "placed_share": 0.75, "subject_sum_insured": 0.0}
CAS = [
    {"occ_limit": 20.0, "occ_attachment": 10.0, "occ_franchise": 0.0, "reinstatements": 1.0, "rip_rate": 1.0, "deposit_premium": 3.0, "placed_share": 1.0},
    {"occ_limit": 30.0, "occ_attachment": 30.0, "occ_franchise": 0.0, "reinstatements": 0.0, "rip_rate": 0.5, "deposit_premium": 2.0, "placed_share": 0.5},
]
EOF_P = {"min_order": 2, "max_order": 3, "min_loss_threshold": 12.0}
LSF = (20.0, 80.0)


def _close(got, want, what):
    got = np.asarray(got, dtype=np.float64)
    want = np.asarray(want, dtype=np.float64)
    assert got.shape == want.shape, f"{what}: shape {got.shape} != {want.shape}"
    assert np.allclose(got, want, **TOL), f"{what}: max diff {np.max(np.abs(got - want)) if got.size else 0}"


# ─────────────────────────────────────────────────────────────────────────────
# 1. Single-term entry points
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_single_term_entry_points_match_the_brute_force_reference(kind):
    tab = TABLES[kind]
    args = (tab.trial, tab.loss, tab.num_trials)
    keys = (tab.event, tab.day)
    worked = 0.0
    for name, p in OCC_VARIANTS.items():
        ev, ann, mx, rip = rle.eval_occ_xl_yelt(*args, json.dumps(p), *keys)
        r_ev, r_ann, r_mx, r_rip = ref_term(tab, tab.loss, p_occ_xl(p))
        _close(ev, r_ev, f"{kind} {name} per-row")
        _close(ann, r_ann, f"{kind} {name} annual")
        _close(mx, r_mx, f"{kind} {name} max occurrence")
        _close(rip, r_rip, f"{kind} {name} reinstatement premium")
        worked += float(r_ann.sum()) + float(r_rip.sum())

    ev, ann, mx = rle.eval_agg_xl_yelt(*args, json.dumps(AGG), *keys)
    r_ev, r_ann, r_mx, _ = ref_term(tab, tab.loss, p_agg_xl(AGG))
    _close(ev, r_ev, f"{kind} agg per-row"), _close(ann, r_ann, f"{kind} agg annual"), _close(mx, r_mx, f"{kind} agg mx")
    worked += float(r_ann.sum())

    ev, ann, mx = rle.eval_quota_share_yelt(*args, json.dumps(QS), *keys)
    r_ev, r_ann, r_mx, _ = ref_term(tab, tab.loss, p_quota_share(QS))
    _close(ev, r_ev, f"{kind} qs per-row"), _close(ann, r_ann, f"{kind} qs annual"), _close(mx, r_mx, f"{kind} qs mx")

    ev, ann, mx = rle.eval_surplus_share_yelt(*args, json.dumps(SUR), *keys)
    r_ev, r_ann, r_mx, _ = ref_term(tab, tab.loss, p_surplus(SUR))
    _close(ev, r_ev, f"{kind} surplus per-row"), _close(ann, r_ann, f"{kind} surplus annual"), _close(mx, r_mx, f"{kind} surplus mx")

    ev, ann, mx, rip = rle.eval_cascading_yelt(*args, json.dumps(CAS), *keys)
    r_ev, r_ann, r_mx, r_rip = ref_term(tab, tab.loss, p_cascade(CAS))
    _close(ev, r_ev, f"{kind} cascade per-row"), _close(ann, r_ann, f"{kind} cascade annual")
    _close(mx, r_mx, f"{kind} cascade mx"), _close(rip, r_rip, f"{kind} cascade rip")

    out = rle.eval_event_order_filter_yelt(*args, json.dumps(EOF_P), *keys)
    _close(out, ref_event_order(tab, tab.loss, EOF_P), f"{kind} event-order filter")
    # The terms really bite on this table: something is ceded and premium is reinstated.
    assert worked > 1.0


@pytest.mark.parametrize("kind", ["split", "repeat", "shuffled"])
def test_leaving_out_event_ids_is_per_row_and_leaving_out_the_day_merges_days(kind):
    tab = TABLES[kind]
    p = OCC_VARIANTS["occ1"]
    # No event ids: the caller asked for per-row terms. Each row is its own occurrence.
    ev, ann, mx, rip = rle.eval_occ_xl_yelt(tab.trial, tab.loss, tab.num_trials, json.dumps(p))
    r = ref_term(tab, tab.loss, p_occ_xl(p), per_row=True)
    for got, want, what in zip((ev, ann, mx, rip), r, ("per-row", "annual", "mx", "rip")):
        _close(got, want, f"{kind} per-row mode {what}")
    # Event ids but no day: key is (trial, event id), order is first-row position.
    ev, ann, mx, rip = rle.eval_occ_xl_yelt(tab.trial, tab.loss, tab.num_trials, json.dumps(p), tab.event)
    r = ref_term(tab, tab.loss, p_occ_xl(p), use_day=False)
    for got, want, what in zip((ev, ann, mx, rip), r, ("per-row", "annual", "mx", "rip")):
        _close(got, want, f"{kind} no-day mode {what}")


def test_repeat_of_one_event_id_on_two_days_is_two_occurrences():
    # Rule 2: rows sharing (trial, event_id) across days aggregate into ONE multi-day occurrence.
    trial = np.array([1, 1, 1, 1], dtype=np.uint32)
    event = np.array([7, 7, 7, 7], dtype=np.uint64)
    day = np.array([10, 10, 200, 200], dtype=np.uint16)
    loss = np.array([30.0, 30.0, 25.0, 25.0])
    p = {"occ_limit": 100.0, "occ_attachment": 40.0, "reinstatements": 5.0, "placed_share": 1.0}
    ev, ann, mx, _ = rle.eval_occ_xl_yelt(trial, loss, 1, json.dumps(p), event, day)
    # 30+30+25+25 = 110 against 100 xs 40 -> 70 ceded pro-rata across the four rows.
    assert ann[0] == pytest.approx(70.0)
    assert mx[0] == pytest.approx(70.0)
    assert np.allclose(ev, loss * (70.0 / 110.0))
    _aal, multi_pct, rows = rle.oep_aep_and_rps_rust(trial, loss, 1, [1.0], event, day)
    assert rows[0][1] == pytest.approx(110.0) and rows[0][2] == pytest.approx(110.0)
    assert multi_pct == pytest.approx(0.0)

    # Distinct event IDs (e.g. bit-62 tagged repeat hit) remain two separate occurrences: 60 and 50 -> 20 + 10 = 30.
    sep_event = np.array([7, 7, (1 << 62) | 7, (1 << 62) | 7], dtype=np.uint64)
    ev2, ann2, mx2, _ = rle.eval_occ_xl_yelt(trial, loss, 1, json.dumps(p), sep_event, day)
    assert ann2[0] == pytest.approx(30.0)
    assert mx2[0] == pytest.approx(20.0)
    assert np.allclose(ev2, [10.0, 10.0, 5.0, 5.0])
    _aal2, multi_pct2, rows2 = rle.oep_aep_and_rps_rust(trial, loss, 1, [1.0], sep_event, day)
    assert rows2[0][1] == pytest.approx(60.0) and rows2[0][2] == pytest.approx(110.0)
    assert multi_pct2 == pytest.approx(100.0)


def test_occurrence_order_follows_the_day_not_the_row_position():
    # Rows arrive late-event first. With one limit and no reinstatement the early event is paid.
    trial = np.array([1, 1, 1], dtype=np.uint32)
    event = np.array([2, 1, 2], dtype=np.uint64)
    day = np.array([300, 20, 300], dtype=np.uint16)
    loss = np.array([40.0, 90.0, 40.0])
    p = {"occ_limit": 50.0, "occ_attachment": 10.0, "reinstatements": 0.0, "placed_share": 1.0}
    ev, ann, _mx, _ = rle.eval_occ_xl_yelt(trial, loss, 1, json.dumps(p), event, day)
    assert np.allclose(ev, [0.0, 50.0, 0.0]) and ann[0] == pytest.approx(50.0)
    # Second-event filter keeps the day-300 occurrence (both of its rows), not the day-20 one.
    out = rle.eval_event_order_filter_yelt(
        trial, loss, 1, json.dumps({"min_order": 2, "max_order": None, "min_loss_threshold": 0.0}), event, day
    )
    assert np.allclose(out, [40.0, 0.0, 40.0])


def test_bad_tables_raise_instead_of_returning_wrong_numbers():
    tab = TABLES["split"]
    p = json.dumps(OCC_VARIANTS["occ1"])
    bad = tab.trial.copy()
    bad[3] = tab.num_trials + 5
    with pytest.raises(ValueError, match="outside 1"):
        rle.eval_occ_xl_yelt(bad, tab.loss, tab.num_trials, p, tab.event, tab.day)
    zero = tab.trial.copy()
    zero[0] = 0
    with pytest.raises(ValueError, match="outside 1"):
        rle.eval_agg_xl_yelt(zero, tab.loss, tab.num_trials, json.dumps(AGG), tab.event, tab.day)
    with pytest.raises(ValueError, match="outside 1"):
        rle.eval_dag_rust(_dag_plan(), bad, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, True)
    with pytest.raises(ValueError, match="outside 1"):
        rle.eval_dags_batch_rust(
            [(_dag_plan(), bad, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, [])] * 2
        )
    # A day column without event ids is a caller mistake, not a silent per-row run.
    with pytest.raises(ValueError):
        rle.eval_occ_xl_yelt(tab.trial, tab.loss, tab.num_trials, p, None, tab.day)
    with pytest.raises(ValueError):
        rle.eval_occ_xl_yelt(tab.trial, tab.loss, tab.num_trials, p, tab.event, tab.day[:-1])
    with pytest.raises(ValueError):
        rle.eval_occ_xl_yelt(tab.trial, tab.loss, tab.num_trials, p, tab.event[:-1], None)


# ─────────────────────────────────────────────────────────────────────────────
# 2. OEP / AEP, retro batch, portfolio EP splits
# ─────────────────────────────────────────────────────────────────────────────


def _ref_rp(vec, rp):
    n = len(vec)
    k = min(max(int(round(n / rp)), 1), n)  # Python rounds half to even, as the kernel does
    return float(np.sort(vec)[n - k])


@pytest.mark.parametrize("kind", KINDS)
def test_oep_aep_use_occurrence_totals(kind):
    tab = TABLES[kind]
    rps = [2.0, 5.0, 10.0, 36.0]
    for per_row, keys in ((False, (tab.event, tab.day)), (True, ())):
        aal, multi_pct, rows = rle.oep_aep_and_rps_rust(tab.trial, tab.loss, tab.num_trials, rps, *keys)
        occs = ref_occurrences(tab, per_row=per_row)
        oep = np.zeros(tab.num_trials)
        aep = np.zeros(tab.num_trials)
        multi = 0
        for t, groups in occs.items():
            totals = [sum(float(tab.loss[i]) for i in g) for g in groups]
            oep[t - 1] = max([0.0] + totals)
            aep[t - 1] = sum(totals)
            multi += sum(1 for v in totals if v > 0.0) >= 2
        assert aal == pytest.approx(float(tab.loss.sum()) / tab.num_trials, rel=1e-12)
        assert multi_pct == pytest.approx(100.0 * multi / tab.num_trials, rel=1e-12)
        for (rp, got_oep, got_aep), want_rp in zip(rows, rps):
            assert rp == want_rp
            assert got_oep == pytest.approx(_ref_rp(oep, rp), rel=1e-9, abs=1e-9), (kind, per_row, rp)
            assert got_aep == pytest.approx(_ref_rp(aep, rp), rel=1e-9, abs=1e-9), (kind, per_row, rp)


@pytest.mark.parametrize("kind", ["single", "split", "shuffled", "repeat", "unsorted_trials"])
def test_retro_cat_xl_batch_collapses_rows_to_occurrences_once(kind):
    tab = TABLES[kind]
    subject = np.maximum(tab.loss, 0.0)
    specs = [(10.0, 30.0, 60.0), (25.0, 50.0, 50.0), (0.0, 15.0, 1e9)]
    got = rle.eval_retro_cat_xl_batch(tab.trial, subject, tab.num_trials, specs, tab.event, tab.day)
    for (att, lim, cap), arr in zip(specs, got):
        want = np.zeros(tab.num_trials)
        for t, groups in ref_occurrences(tab).items():
            for g in groups:
                total = sum(float(subject[i]) for i in g)
                if total > att:
                    want[t - 1] = min(want[t - 1] + min(total - att, lim), cap)
        _close(arr, want, f"{kind} retro batch {att}/{lim}")


def test_portfolio_ep_splits_take_the_day_into_the_occurrence_key():
    # Rule 2: portfolio_ep_splits groups strictly on (trial, event_id), so multi-day events aggregate once.
    tab = TABLES["repeat"]
    args = (tab.loss, tab.trial, tab.event, tab.rp, tab.num_trials, [2.0, 10.0], RP_KEYS)
    with_day = json.loads(rle.portfolio_ep_splits(*args, None, tab.day))
    no_day = json.loads(rle.portfolio_ep_splits(*args))

    largest = max(
        sum(float(tab.loss[i]) for i in g)
        for groups in ref_occurrences(tab, use_day=True).values()
        for g in groups
    )
    assert with_day["by_peril"][0]["max_occ"] == pytest.approx(largest, rel=1e-9)
    assert no_day["by_peril"][0]["max_occ"] == pytest.approx(largest, rel=1e-9)
    _, mx = ref_stream_stats(tab, tab.loss, use_day=True)
    for pt in with_day["curve"]:
        assert pt["oep"] == pytest.approx(_ref_rp(mx, pt["return_period"]), rel=1e-9)


# ─────────────────────────────────────────────────────────────────────────────
# 3. eval_dag_rust and eval_dags_batch_rust
# ─────────────────────────────────────────────────────────────────────────────

_ILW_BIN = {"trigger": 45.0, "exhaustion": 45.0, "cap": 7.0, "trigger_type": "BINARY"}
_ILW_PR = {"trigger": 30.0, "exhaustion": 70.0, "cap": 9.0, "trigger_type": "PRO_RATA"}


def _dag_nodes():
    """(node id, op, source node id). Every node is kept in every output."""
    nodes = [("src", {"kind": "LossSource"}, None)]
    for name, p in OCC_VARIANTS.items():
        nodes.append((name, {"kind": "OccXl", "params": p}, "src"))
    nodes += [
        ("agg", {"kind": "AggXl", "params": AGG}, "src"),
        ("qs", {"kind": "QuotaShare", "params": QS}, "src"),
        ("sur", {"kind": "SurplusShare", "params": SUR}, "src"),
        ("cas", {"kind": "CascadingTower", "layers": CAS}, "src"),
        ("eof", {"kind": "EventOrderFilter", "params": EOF_P}, "src"),
        ("lsf", {"kind": "LossSizeFilter", "min_loss": LSF[0], "max_loss": LSF[1]}, "src"),
        ("upl", {"kind": "Uplift", "factor": 1.25, "additive_load": 0.0}, "src"),
        ("rpf", {"kind": "RegionPerilFilter", "allowed_rp_ids": [0]}, "src"),
        ("occ_after_eof", {"kind": "OccXl", "params": OCC_VARIANTS["occ1"]}, "eof"),
        ("agg_after_lsf", {"kind": "AggXl", "params": AGG}, "lsf"),
        ("occ_after_upl", {"kind": "OccXl", "params": OCC_VARIANTS["occ2"]}, "upl"),
        ("occ_after_rpf", {"kind": "OccXl", "params": OCC_VARIANTS["occU"]}, "rpf"),
        ("ilw_bin", {"kind": "IlwOption", **_ILW_BIN}, "src"),
        ("ilw_pr", {"kind": "IlwOption", **_ILW_PR}, "src"),
    ]
    return nodes


def _dag_plan(only: set[str] | None = None) -> str:
    spec = _dag_nodes()
    index = {nid: i for i, (nid, _op, _src) in enumerate(spec)}
    out = []
    for nid, op, src in spec:
        keep = only is None or nid in only
        out.append(
            {
                "node_id": nid,
                "edges": [] if src is None else [{"source": index[src], "sign": 1.0, "weight": 1.0}],
                "op": op,
                "keep_ann": keep,
                "keep_rip": keep,
                "keep_ev": keep,
                "keep_mx": keep,
            }
        )
    return json.dumps({"nodes": out})


def ref_dag(tab: Table) -> dict[str, dict[str, np.ndarray]]:
    """Reference for every node of `_dag_plan`: events, annual, occurrence and (terms) rip."""
    out: dict[str, dict[str, np.ndarray]] = {}

    def stream(nid, values):
        ann, mx = ref_stream_stats(tab, values)
        out[nid] = {"events": np.asarray(values, dtype=np.float64), "annual": ann, "occurrence": mx}

    def term(nid, src, period):
        ev, ann, mx, rip = ref_term(tab, out[src]["events"], period)
        out[nid] = {"events": ev, "annual": ann, "occurrence": mx, "rip": rip}

    stream("src", tab.loss)
    for name, p in OCC_VARIANTS.items():
        term(name, "src", p_occ_xl(p))
    term("agg", "src", p_agg_xl(AGG))
    term("qs", "src", p_quota_share(QS))
    term("sur", "src", p_surplus(SUR))
    term("cas", "src", p_cascade(CAS))
    stream("eof", ref_event_order(tab, tab.loss, EOF_P))
    stream("lsf", ref_loss_size(tab, tab.loss, *LSF))
    stream("upl", np.where(tab.loss > 0.0, np.maximum(tab.loss * 1.25, 0.0), 0.0))
    stream("rpf", np.where(tab.rp == 0, tab.loss, 0.0))
    term("occ_after_eof", "eof", p_occ_xl(OCC_VARIANTS["occ1"]))
    term("agg_after_lsf", "lsf", p_agg_xl(AGG))
    term("occ_after_upl", "upl", p_occ_xl(OCC_VARIANTS["occ2"]))
    term("occ_after_rpf", "rpf", p_occ_xl(OCC_VARIANTS["occU"]))
    for nid, spec in (("ilw_bin", _ILW_BIN), ("ilw_pr", _ILW_PR)):
        ev, ann, mx, _ = ref_ilw(tab, tab.loss, spec["trigger"], spec["exhaustion"], spec["cap"], spec["trigger_type"])
        out[nid] = {"events": ev, "annual": ann, "occurrence": mx}
    return out


def _check_dag_output(result, want, what, node_ids=None):
    ann, rip, ev, mx = (dict(pairs) for pairs in result)
    ids = node_ids if node_ids is not None else list(want)
    for nid in ids:
        _close(ann[nid], want[nid]["annual"], f"{what} {nid} annual")
        _close(ev[nid], want[nid]["events"], f"{what} {nid} per-row")
        _close(mx[nid], want[nid]["occurrence"], f"{what} {nid} max occurrence")
        if "rip" in want[nid]:
            _close(rip[nid], want[nid]["rip"], f"{what} {nid} reinstatement premium")


@pytest.mark.parametrize("parallel_inner", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_eval_dag_rust_matches_the_reference_for_every_node(kind, parallel_inner):
    tab = TABLES[kind]
    result = rle.eval_dag_rust(
        _dag_plan(), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, parallel_inner
    )
    _check_dag_output(result, ref_dag(tab), f"{kind} parallel_inner={parallel_inner}")


def test_eval_dags_batch_rust_shares_one_grouping_across_deals_and_matches_the_reference():
    a, b, c = TABLES["split"], TABLES["shuffled"], TABLES["unsorted_trials"]
    deals = [
        (a, {"src", "occ1"}),
        (a, {"src", "agg", "occ_after_eof", "eof"}),
        (a, {"cas", "qs", "sur", "lsf", "agg_after_lsf"}),
        (b, None),
        (c, None),
        # A second deal on the table with unsorted trial ids: the one-off sort is shared too.
        (c, {"occ1", "agg", "cas", "occ_after_eof", "eof"}),
        (a, {"occU", "occF", "ilw_bin", "ilw_pr"}),
        (TABLES["single"], None),
        (TABLES["long_trial"], {"occ2", "occ0", "upl", "occ_after_upl", "rpf", "occ_after_rpf"}),
    ]
    items = [
        (_dag_plan(only), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, [])
        for tab, only in deals
    ]
    outs = rle.eval_dags_batch_rust(items)
    assert len(outs) == len(deals)
    refs = {id(tab): ref_dag(tab) for tab, _ in deals}
    for (tab, only), result in zip(deals, outs):
        ids = sorted(only) if only is not None else None
        _check_dag_output(result, refs[id(tab)], f"batch {tab.kind}", ids)


# ─────────────────────────────────────────────────────────────────────────────
# 4. evaluate_programme_dag, with and without metrics
# ─────────────────────────────────────────────────────────────────────────────


def _occ_node_params(p):
    out = {
        "occLimit": p["occ_limit"],
        "occAttachment": p["occ_attachment"],
        "occFranchise": p.get("occ_franchise", 0.0),
        "ripRate": p.get("rip_rate", 0.0),
        "depositPremium": p.get("deposit_premium", 0.0),
        "placedShare": p["placed_share"],
    }
    if p.get("reinstatements") is None:
        out["reinstatementsUnlimited"] = True
    else:
        out["reinstatements"] = p["reinstatements"]
    return out


def _programme(tab: Table) -> tuple[ProgrammeDeal, YeltTable]:
    yelt = YeltTable(
        sim_set_id=f"sim-k1-{tab.kind}",
        name=f"k1 {tab.kind}",
        event_catalog_id="K1_CAT",
        num_trials=tab.num_trials,
        currency="USD",
        trial_ids=tab.trial,
        event_ids=tab.event,
        day_of_year=tab.day,
        rp_ids=tab.rp,
        losses=tab.loss,
        content_hash=f"k1-{tab.kind}-{float(tab.loss.sum()):.9f}",
        region_peril_keys=list(RP_KEYS),
    )
    nodes = [GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={})]
    edges: list[tuple[str, str]] = []

    def add(nid, node_type, params, src="src"):
        nodes.append(GraphNodeSpec(node_id=nid, node_type=node_type, label=nid, params=params))
        edges.append((src, nid))

    for name, p in OCC_VARIANTS.items():
        add(name, NodeType.OCC_XL, _occ_node_params(p))
    add(
        "agg",
        NodeType.AGG_XL,
        {
            "aggLimit": AGG["agg_limit"],
            "aggAttachment": AGG["agg_attachment"],
            "perEventFranchise": AGG["per_event_franchise"],
            "perEventCap": AGG["per_event_cap"],
            "placedShare": AGG["placed_share"],
        },
    )
    add(
        "qs",
        NodeType.QUOTA_SHARE,
        {"cessionShare": QS["cession_share"], "eventCap": QS["event_cap"], "aggCap": QS["agg_cap"], "placedShare": QS["placed_share"]},
    )
    add(
        "sur",
        NodeType.SURPLUS_SHARE,
        {"retentionLine": SUR["retention_line"], "numLines": SUR["num_lines"], "placedShare": SUR["placed_share"]},
    )
    add("cas", NodeType.CASCADING_TOWER, {"layers": [_occ_node_params(l) for l in CAS]})
    add(
        "eof",
        NodeType.EVENT_ORDER_FILTER,
        {"minOrder": EOF_P["min_order"], "maxOrder": EOF_P["max_order"], "minLossThreshold": EOF_P["min_loss_threshold"]},
    )
    add("lsf", NodeType.LOSS_SIZE_FILTER, {"minLoss": LSF[0], "maxLoss": LSF[1]})
    add("upl", NodeType.UPLIFT, {"factor": 1.25, "additiveLoad": 0.0})
    add("occ_after_eof", NodeType.OCC_XL, _occ_node_params(OCC_VARIANTS["occ1"]), src="eof")
    add("agg_after_lsf", NodeType.AGG_XL, dict(nodes[6].params), src="lsf")
    add("occ_after_upl", NodeType.OCC_XL, _occ_node_params(OCC_VARIANTS["occ2"]), src="upl")
    assert nodes[6].node_id == "agg"
    deal = ProgrammeDeal(
        programme_id=f"P-K1-{tab.kind}",
        cedent_name="K1 Mutual",
        programme_name=f"k1 {tab.kind}",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        sim_set_id=yelt.sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u-empty", name="Empty", rules=[]),
        graph=GraphSpec(
            graph_id=f"g-k1-{tab.kind}",
            name=f"k1 {tab.kind}",
            nodes=nodes,
            edges=[GraphEdgeSpec(edge_id=f"e{i}", source=s, target=t) for i, (s, t) in enumerate(edges)],
        ),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=10.0,
        limit=100.0,
        rol=0.10,
        brokerage_pct=0.0,
        collateral_required=0.0,
        currency="USD",
        region_perils=list(RP_KEYS),
        perils=[],
    )
    return deal, yelt


@pytest.mark.parametrize("compute_metrics", [False, True])
@pytest.mark.parametrize("kind", ["single", "split", "interleaved", "shuffled", "long_trial", "repeat", "negatives"])
def test_evaluate_programme_dag_matches_the_reference(kind, compute_metrics):
    tab = TABLES[kind]
    deal, yelt = _programme(tab)
    want = ref_dag(tab)
    resp, vecs = evaluate_programme_dag(
        deal,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
        compute_metrics=compute_metrics,
        need_events=True,
        need_occurrence=True,
    )
    ann, ev, mx, rip = (vecs[k]["UNADJUSTED"] for k in ("annual", "events", "occurrence", "rip"))
    for node in deal.graph.nodes:
        nid = node.node_id
        what = f"{kind} metrics={compute_metrics} {nid}"
        _close(ann[nid], want[nid]["annual"], f"{what} annual")
        _close(ev[nid], want[nid]["events"], f"{what} per-row")
        _close(mx[nid], want[nid]["occurrence"], f"{what} max occurrence")
        if "rip" in want[nid]:
            _close(rip[nid], want[nid]["rip"], f"{what} reinstatement premium")
    if compute_metrics:
        metric = next(m for m in resp.views["UNADJUSTED"] if m.node_id == "occ1")
        # The response rounds expected loss to four decimals.
        assert metric.el == pytest.approx(float(want["occ1"]["annual"].mean()), abs=6e-5)


# ─────────────────────────────────────────────────────────────────────────────
# 5. Python helpers: grouped once per table, same numbers as brute force
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", KINDS)
def test_python_occurrence_index_matches_brute_force(kind):
    tab = TABLES[kind]
    for use_day in (True, False):
        index = build_occurrence_index(tab.trial, tab.event, tab.day if use_day else None)
        groups = ref_occurrences(tab, use_day=use_day)
        want = np.empty(tab.n, dtype=np.int64)
        occ_trial = []
        k = 0
        for t in sorted(groups):
            for rows in groups[t]:
                want[rows] = k
                occ_trial.append(t - 1)
                k += 1
        if index.is_plain:
            assert np.array_equal(want, np.arange(tab.n)), kind
        else:
            assert np.array_equal(index.row_occ, want), kind
            assert np.array_equal(index.occ_trial, np.asarray(occ_trial)), kind
        values = tab.loss
        _ann, mx = ref_stream_stats(tab, values, use_day=use_day)
        _close(index.max_by_trial(values, tab.num_trials), mx, f"{kind} max_by_trial day={use_day}")
        _close(
            slice_runner._max_occ_by_trial(tab.trial, tab.event, values, tab.num_trials, tab.day if use_day else None),
            mx,
            f"{kind} _max_occ_by_trial day={use_day}",
        )


@pytest.mark.parametrize("kind", ["single", "split", "interleaved", "negatives", "mostly_empty", "long_trial"])
def test_a_table_sorted_by_trial_and_event_is_never_sorted_again(kind, monkeypatch):
    """Event ids that grow with the day inside a year: the rows of a storm are then side by side.
    With ids in any other order one sort is needed, as a storm can have rows on several days."""
    tab = _make_table(kind)
    rank: dict[tuple[int, int], int] = {}
    for key in zip(tab.trial.tolist(), tab.event.tolist()):
        rank.setdefault(key, len(rank) + 1)
    tab.event = np.array([rank[k] for k in zip(tab.trial.tolist(), tab.event.tolist())], dtype=np.uint64)
    want = build_occurrence_index(tab.trial, tab.event, tab.day)
    groups = [rows for _t, occs in sorted(ref_occurrences(tab).items()) for rows in occs]
    assert want.n_occ == len(groups)
    if not want.is_plain:
        assert all(set(want.row_occ[rows].tolist()) == {k} for k, rows in enumerate(groups))

    def boom(*_a, **_k):
        raise AssertionError("a sorted loss table must not be sorted again")

    if kind != "interleaved":
        monkeypatch.setattr(np, "lexsort", boom)
        monkeypatch.setattr(np, "argsort", boom)
    got = build_occurrence_index(tab.trial, tab.event, tab.day)
    assert got.is_plain == want.is_plain == (kind == "single")
    if not got.is_plain:
        assert np.array_equal(got.row_occ, want.row_occ)
    slice_runner._max_occ_by_trial(tab.trial, tab.event, tab.loss, tab.num_trials, tab.day)
    yelt_reshaper._oep_aep_by_trial(tab.trial, tab.loss, tab.num_trials, event_ids=tab.event, day_of_year=tab.day)


def test_the_grouping_of_a_table_is_built_once_and_reused(monkeypatch):
    tab = _make_table("split", seed=99)
    builds = []
    real = occ_mod.build_occurrence_index

    def counting(*args, **kwargs):
        builds.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(occ_mod, "build_occurrence_index", counting)
    first = occurrence_index(tab.trial, tab.event, tab.day)
    for _ in range(25):
        assert occurrence_index(tab.trial, tab.event, tab.day) is first
        slice_runner._max_occ_by_trial(tab.trial, tab.event, tab.loss, tab.num_trials, tab.day)
        slice_runner._find_trial_event_groups(tab.trial, tab.event, tab.day)
        yelt_reshaper._oep_aep_by_trial(tab.trial, tab.loss, tab.num_trials, event_ids=tab.event, day_of_year=tab.day)
        retro_market._event_subject(np.ones(tab.num_trials), tab.trial, tab.loss, event_ids=tab.event, day_of_year=tab.day)
    assert len(builds) == 1
    # A column edited in place is noticed: the old grouping is not handed back.
    tab.day[:] = tab.day[::-1].copy()
    assert occurrence_index(tab.trial, tab.event, tab.day) is not first
    assert len(builds) == 2


def test_layer_el_fit_groups_its_table_once(monkeypatch):
    tab = TABLES["split"]
    calls = {"index": 0, "el": 0}
    real_index = yelt_reshaper.occurrence_index
    real_el = yelt_reshaper._occurrence_layer_el

    def counting_index(*a, **k):
        calls["index"] += 1
        return real_index(*a, **k)

    def counting_el(*a, **k):
        calls["el"] += 1
        return real_el(*a, **k)

    monkeypatch.setattr(yelt_reshaper, "occurrence_index", counting_index)
    monkeypatch.setattr(yelt_reshaper, "_occurrence_layer_el", counting_el)
    layers = [
        yelt_reshaper.LayerElTarget(attachment=15.0, limit=20.0, reinstatements=1.0, target_el=2.0),
        yelt_reshaper.LayerElTarget(attachment=35.0, limit=30.0, reinstatements=0.0, target_el=1.0),
    ]
    losses = np.maximum(tab.loss, 0.0)
    points, _freq = yelt_reshaper._fit_layer_el_curve(
        losses, tab.trial, tab.event, tab.num_trials, layers, 1.0, None, None, day_of_year=tab.day
    )
    assert points
    assert calls["el"] > 40, "the fit prices its layers many times"
    assert calls["index"] == 1, "and groups the table once"


@pytest.mark.parametrize("kind", ["single", "split", "shuffled", "repeat", "unsorted_trials"])
def test_reshaper_and_retro_helpers_match_brute_force(kind):
    tab = TABLES[kind]
    groups = ref_occurrences(tab)
    ann_ref, mx_ref = ref_stream_stats(tab, tab.loss)
    oep, aep = yelt_reshaper._oep_aep_by_trial(tab.trial, tab.loss, tab.num_trials, event_ids=tab.event, day_of_year=tab.day)
    _close(oep, mx_ref, f"{kind} _oep_aep_by_trial oep")
    _close(aep, ann_ref, f"{kind} _oep_aep_by_trial aep")

    # Occurrence layer expected loss: 30 xs 15 with one reinstatement.
    att, lim, reinst = 15.0, 30.0, 1.0
    annual = np.zeros(tab.num_trials)
    for t, occs in groups.items():
        paid = sum(min(max(sum(float(tab.loss[i]) for i in rows) - att, 0.0), lim) for rows in occs)
        annual[t - 1] = min(paid, lim * (1.0 + reinst))
    got = yelt_reshaper._occurrence_layer_el(
        tab.loss, tab.trial, tab.num_trials, att, lim, reinst, event_ids=tab.event, day_of_year=tab.day
    )
    assert got == pytest.approx(float(annual.sum()) / tab.num_trials, rel=1e-9, abs=1e-12)

    # Retro: a year's subject is shared across occurrences by occurrence size.
    year_subject = np.linspace(5.0, 50.0, tab.num_trials)
    trials, share = retro_market._event_subject(
        year_subject, tab.trial, tab.loss, event_ids=tab.event, day_of_year=tab.day
    )
    want_t, want_s = [], []
    for t in sorted(groups):
        weights = [sum(max(float(tab.loss[i]), 0.0) for i in rows) for rows in groups[t]]
        total = sum(weights)
        for w in weights:
            want_t.append(t - 1)
            want_s.append(w / total * year_subject[t - 1] if total > 1e-12 else 0.0)
    # A year with a subject but no storm in this table keeps it, as one storm.
    with_loss = {t for t in groups if sum(max(float(tab.loss[i]), 0.0) for rows in groups[t] for i in rows) > 1e-12}
    for t in range(1, tab.num_trials + 1):
        if t not in with_loss:
            want_t.append(t - 1)
            want_s.append(year_subject[t - 1])
    order_got = np.lexsort((share, trials))
    order_want = np.lexsort((np.asarray(want_s), np.asarray(want_t)))
    assert np.array_equal(np.asarray(trials)[order_got], np.asarray(want_t)[order_want])
    _close(np.asarray(share)[order_got], np.asarray(want_s)[order_want], f"{kind} _event_subject")


# ─────────────────────────────────────────────────────────────────────────────
# 6. No product call leaves the event ids or the day out by accident
# ─────────────────────────────────────────────────────────────────────────────

# Kernel function -> number of positional arguments that reaches `day_of_year`.
_NEEDS_KEYS = {
    "eval_occ_xl_yelt": 6,
    "eval_agg_xl_yelt": 6,
    "eval_quota_share_yelt": 6,
    "eval_surplus_share_yelt": 6,
    "eval_event_order_filter_yelt": 6,
    "eval_cascading_yelt": 6,
    "eval_retro_cat_xl_batch": 6,
    "oep_aep_and_rps_rust": 6,
    "portfolio_ep_splits": 9,
}


def test_every_product_call_passes_event_ids_and_day_on_purpose():
    """These kernel functions fall back to per-row terms when the event ids are left out.

    So every call in the product must give the event ids and the day explicitly. A caller
    that wants per-row terms writes `None` there, which makes the choice visible in the code.
    """
    app_dir = Path(slice_runner.__file__).resolve().parents[1]
    seen: dict[str, int] = {name: 0 for name in _NEEDS_KEYS}
    problems: list[str] = []
    for path in sorted(app_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name not in _NEEDS_KEYS:
                continue
            seen[name] += 1
            kw = {k.arg for k in node.keywords}
            n_pos = len(node.args)
            has_day = n_pos >= _NEEDS_KEYS[name] or "day_of_year" in kw
            has_events = n_pos >= _NEEDS_KEYS[name] - 1 or "event_ids" in kw or name == "portfolio_ep_splits"
            if not (has_day and has_events):
                problems.append(f"{path.relative_to(app_dir)}:{node.lineno} {name} leaves out event ids or the day")
    assert not problems, "\n".join(problems)
    # The scan really found the call sites (11 today); a rename must not empty it.
    assert all(count >= 1 for count in seen.values()), seen
    assert sum(seen.values()) >= 11, seen
