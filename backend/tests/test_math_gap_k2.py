"""F-026 (kernel, part 2): the leftover kernel paths act on the occurrence, and stay fast.

The rule under test
-------------------
An occurrence is the set of loss-table rows that share `(trial_id, event_id)`, on whatever day.
Its rows can sit in different region-perils. Inside a trial, occurrences are taken in day
order, then by the position of their first row.

What is checked here
--------------------
1. ILW option, all four triggers (BINARY, PRO_RATA, SECOND_EVENT, AGGREGATE).
2. `LOSS_SIZE_FILTER`, fused into the term pass and as its own node.
3. `DATE_WINDOW_FILTER` never cuts an occurrence in two.
4. `UPLIFT` node: the additive load is added once per occurrence.
5. Uplift rules (ADJUSTED view): a severity curve, an additive load and a min/max clamp read
   the occurrence, not a single row.
6. `init.sh` builds the optimised kernel.

Every number is compared with a brute-force reference written here in plain Python. The
reference never calls the kernel or the helpers under test. It is checked through
`eval_dag_rust` (inner loop parallel and not, stages fused and not), `eval_dags_batch_rust`
and `evaluate_programme_dag` (with and without metrics, which is the Rust plan and the
Python node loop).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
import roaring_lion_engine as rle

from app.engine.occurrences import build_occurrence_index, uplift_occurrence_rows
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import apply_deal_view, evaluate_programme_dag
from app.models.domain import (
    CurvePoint,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.lineage import LineageRegistry

TOL = dict(rtol=1e-9, atol=1e-9)
RP_KEYS = ["US-FL-WS", "US-SE-WS", "US-TX-WS"]
REPO = Path(__file__).resolve().parents[2]

# ─────────────────────────────────────────────────────────────────────────────
# Test tables. Rows of one occurrence share the day.
# ─────────────────────────────────────────────────────────────────────────────

KINDS = [
    "single",           # one row per occurrence, sorted by (trial, day, event id)
    "split",            # 1-5 rows per occurrence, sorted by (trial, day, event id)
    "interleaved",      # two events on one day whose rows alternate A, B, A, B
    "shuffled",         # rows of a trial in any order (day order is not row order)
    "long_trial",       # trials with far more than 32 rows
    "repeat",           # one event id on two days of the same trial
    "negatives",        # split occurrences with some negative rows
    "unsorted_trials",  # trial ids not in order
]
# The loaders write (trial, day, event id). These kinds are in that order.
LOADER_SORTED = ["single", "split", "long_trial", "repeat", "negatives"]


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


def _make_table(kind: str, seed: int = 2027) -> Table:
    rng = np.random.default_rng(seed + KINDS.index(kind))
    num_trials = 40
    rows: list[tuple[int, int, int, int, float]] = []  # trial, day, event id, rp, loss
    repeat_id = 7_000_000_000_555

    def add_occurrence(t: int, day: int, eid: int, n_rows: int):
        total = float(rng.lognormal(3.0, 1.0))
        w = rng.random(n_rows) + 0.1
        w /= w.sum()
        rps = rng.permutation(len(RP_KEYS))
        # Up to three rows land in different region-perils; more than three reuse one.
        return [(t, day, eid, int(rps[j % len(RP_KEYS)]), total * float(w[j])) for j in range(n_rows)]

    for t in range(1, num_trials + 1):
        if t in (5, 6, 33):
            continue  # empty trials
        k = int(rng.integers(0, 8))
        if kind == "long_trial" and t in (2, 9, 21):
            k = 24
        days = sorted(int(d) for d in rng.integers(1, 366, size=k))
        trial_rows = []
        for d in days:
            eid = int(rng.integers(1, 2**62))
            n_rows = 1 if kind == "single" else int(rng.integers(1, 6))
            trial_rows += add_occurrence(t, d, eid, n_rows)
        if kind == "repeat" and t % 3 == 0:
            trial_rows += add_occurrence(t, 60, repeat_id, 2)
            trial_rows += add_occurrence(t, 61, repeat_id, 3)
        if kind == "interleaved":
            a = add_occurrence(t, 200, int(rng.integers(1, 2**62)), 3)
            b = add_occurrence(t, 200, int(rng.integers(1, 2**62)), 3)
            trial_rows += [a[0], b[0], a[1], b[1], a[2], b[2]]
            trial_rows.sort(key=lambda r: r[1])
        else:
            trial_rows.sort(key=lambda r: (r[1], r[2], r[3]))
        if kind == "shuffled":
            trial_rows = [trial_rows[i] for i in rng.permutation(len(trial_rows))]
        rows += trial_rows
    if kind == "negatives":
        rows = [(t, d, e, rp, (-0.4 * l if rng.random() < 0.15 else l)) for (t, d, e, rp, l) in rows]
    if kind == "unsorted_trials":
        rows = [rows[i] for i in rng.permutation(len(rows))]
    cols = list(zip(*rows))
    return Table(kind, cols[0], cols[2], cols[1], cols[3], cols[4], num_trials)


TABLES = {kind: _make_table(kind) for kind in KINDS}


def test_tables_have_the_shapes_they_claim():
    for kind in LOADER_SORTED:
        tab = TABLES[kind]
        key = list(zip(tab.trial.tolist(), tab.day.tolist(), tab.event.tolist()))
        assert key == sorted(key), kind
    for kind, tab in TABLES.items():
        days_of = {}
        for t, e, d in zip(tab.trial.tolist(), tab.event.tolist(), tab.day.tolist()):
            days_of.setdefault((t, e, d), 0)
            days_of[(t, e, d)] += 1
        if kind != "single":
            assert max(days_of.values()) > 1, kind
    assert np.bincount(TABLES["long_trial"].trial).max() > 32
    assert np.any(np.diff(TABLES["unsorted_trials"].trial.astype(np.int64)) < 0)
    assert np.any(TABLES["negatives"].loss < 0)
    rep = TABLES["repeat"]
    hit = rep.event == 7_000_000_000_555
    assert len({(int(t), int(d)) for t, d in zip(rep.trial[hit], rep.day[hit])}) == 2 * len(set(rep.trial[hit].tolist()))


# ─────────────────────────────────────────────────────────────────────────────
# Brute-force reference (plain Python, one occurrence at a time)
# ─────────────────────────────────────────────────────────────────────────────


def ref_occurrences(tab: Table) -> dict[int, list[list[int]]]:
    """trial id -> row lists of its occurrences, grouped strictly on (trial, event_id), ordered by (min_day, first_row)."""
    by_trial: dict[int, dict[int, list[int]]] = {}
    for i in range(tab.n):
        key = int(tab.event[i])
        by_trial.setdefault(int(tab.trial[i]), {}).setdefault(key, []).append(i)
    out = {}
    for t, groups in by_trial.items():
        occs = sorted(groups.items(), key=lambda kv: (min(int(tab.day[j]) for j in kv[1]), kv[1][0]))
        out[t] = [rows for _key, rows in occs]
    return out


def ref_stream_stats(tab: Table, stream):
    """Annual sum and largest occurrence total (never below zero) of a per-row stream."""
    stream = np.asarray(stream, dtype=np.float64)
    ann = np.zeros(tab.num_trials)
    mx = np.zeros(tab.num_trials)
    for t, occs in ref_occurrences(tab).items():
        totals = [sum(float(stream[i]) for i in rows) for rows in occs]
        ann[t - 1] = sum(totals)
        mx[t - 1] = max([0.0] + totals)
    return ann, mx


def _share_to_rows(losses, rows, amount, out):
    """An occurrence's result goes back to its rows by positive loss; evenly if there is none."""
    if amount == 0.0:
        return
    pos = sum(max(float(losses[i]), 0.0) for i in rows)
    for i in rows:
        out[i] = amount * max(float(losses[i]), 0.0) / pos if pos > 1e-12 else amount / len(rows)


def ref_term(tab: Table, losses, period):
    """Per-row ceded, annual ceded, largest occurrence ceded and reinstatement premium."""
    losses = np.asarray(losses, dtype=np.float64)
    ev = np.zeros(tab.n)
    ann = np.zeros(tab.num_trials)
    mx = np.zeros(tab.num_trials)
    rip = np.zeros(tab.num_trials)
    for t, occs in ref_occurrences(tab).items():
        totals = [sum(float(losses[i]) for i in rows) for rows in occs]
        ceded, r = period(totals)
        ann[t - 1] = sum(ceded)
        mx[t - 1] = max([0.0] + list(ceded))
        rip[t - 1] = r
        for rows, c in zip(occs, ceded):
            _share_to_rows(losses, rows, c, ev)
    return ev, ann, mx, rip


def p_occ_xl(p):
    def period(totals):
        limit, att = p["occ_limit"], p["occ_attachment"]
        k = p.get("reinstatements")
        cap = math.inf if k is None else (1.0 + k) * limit
        rcap = math.inf if k is None else k * limit
        cum, rip, ceded = 0.0, 0.0, []
        for g in totals:
            if g <= 0.0 or g < p.get("occ_franchise", 0.0):
                ceded.append(0.0)
                continue
            take = min(min(max(g - att, 0.0), limit), max(cap - cum, 0.0))
            prev = cum
            cum += take
            if take > 0.0 and p["rip_rate"] > 0.0:
                newly = max(min(cum, rcap) - min(prev, rcap), 0.0)
                rip += newly / limit * p["rip_rate"] * p["deposit_premium"] * p["placed_share"]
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
            target = min(max(cum_subject - p["agg_attachment"], 0.0), p["agg_limit"])
            take = max(target - cum_layer, 0.0)
            cum_layer += take
            ceded.append(take * p["placed_share"])
        return ceded, 0.0

    return period


def ref_ilw(tab: Table, losses, trigger, exhaustion, cap, kind):
    """ILW payout per row, per trial, and the largest occurrence payout per trial."""
    losses = np.asarray(losses, dtype=np.float64)
    if kind == "AGGREGATE":
        ev = np.zeros(tab.n)
        ann = np.zeros(tab.num_trials)
        for t in range(1, tab.num_trials + 1):
            rows = [i for i in range(tab.n) if int(tab.trial[i]) == t]
            total = sum(float(losses[i]) for i in rows)
            if exhaustion > trigger:
                pay = min(max((total - trigger) / (exhaustion - trigger), 0.0), 1.0) * cap
            else:
                pay = cap if total >= trigger else 0.0
            ann[t - 1] = pay
            if total > 1e-12:
                pos = sum(max(float(losses[i]), 0.0) for i in rows)
                if pos > 1e-12:
                    for i in rows:
                        v = max(float(losses[i]), 0.0)
                        ev[i] = pay * v / pos if v > 0.0 else 0.0
        _ann, mx = ref_stream_stats(tab, ev)
        return ev, ann, mx

    def period(totals):
        pays: list[float] = []
        if kind == "PRO_RATA" and exhaustion > trigger:
            used = 0.0
            for g in totals:
                raw = min(max((g - trigger) / (exhaustion - trigger), 0.0), 1.0) * cap
                p = min(raw, max(cap - used, 0.0))
                used += p
                pays.append(p)
        elif kind == "SECOND_EVENT":
            hits = sum(1 for g in totals if g >= trigger)
            pays = [(cap / hits if (hits >= 2 and g >= trigger) else 0.0) for g in totals]
        else:  # BINARY: the first occurrence at or above the trigger pays the cap
            paid = False
            for g in totals:
                hit = (g >= trigger) and not paid
                paid = paid or hit
                pays.append(cap if hit else 0.0)
        return pays, 0.0

    ev, ann, mx, _rip = ref_term(tab, losses, period)
    if kind == "SECOND_EVENT":
        # The annual payout is the cap itself, not the sum of its equal parts.
        ann = np.where(ann > 0.0, cap, 0.0)
    return ev, ann, mx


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


def _day_in_window(day: int, start: int, end: int) -> bool:
    return (start <= day <= end) if start <= end else (day >= start or day <= end)


def ref_date_window(tab: Table, losses, start, end):
    """Keep an occurrence when its inception day (min day across its rows) is in the window. One decision per occurrence."""
    losses = np.asarray(losses, dtype=np.float64)
    out = np.zeros(tab.n)
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            min_day = min(int(tab.day[i]) for i in rows)
            if _day_in_window(min_day, start, end):
                for i in rows:
                    out[i] = losses[i]
    return out


def ref_uplift_node(tab: Table, losses, factor, load):
    """Scale each positive row, add the load once per occurrence, floor the occurrence at zero."""
    losses = np.asarray(losses, dtype=np.float64)
    out = np.zeros(tab.n)
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            live = [i for i in rows if losses[i] > 0.0]
            if not live:
                continue
            scaled = {i: float(losses[i]) * factor for i in live}
            total = sum(scaled.values())
            for i in live:
                share = scaled[i] / total if total > 0.0 else 1.0 / len(live)
                out[i] = max(scaled[i] + load * share, 0.0)
    return out


def _curve(points, loss):
    """Piecewise-linear factor by loss size; flat outside the first and last point."""
    if not points:
        return 1.0
    if loss <= points[0][0]:
        return points[0][1]
    if loss >= points[-1][0]:
        return points[-1][1]
    for (x0, f0), (x1, f1) in zip(points, points[1:]):
        if x0 <= loss <= x1:
            return f1 if x1 <= x0 else f0 + (loss - x0) / (x1 - x0) * (f1 - f0)
    return 1.0


_U64 = (1 << 64) - 1


def _keep_occurrence(trial: int, event_id: int, factor: float, *, by_trial: bool) -> bool:
    """Keep or drop by a fixed hash (SplitMix64) of the event id, so a re-run drops the same storms.
    Where event ids come back in other years the year is part of it, so each year is drawn alone."""
    x = event_id ^ ((trial * 0x9E3779B97F4A7C15) & _U64) if by_trial else event_id
    x = (x + 0x9E3779B97F4A7C15) & _U64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _U64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _U64
    return (x ^ (x >> 31)) % 10_000 < round(min(max(factor, 0.0), 1.0) * 10_000)


def ref_uplift_rules(tab: Table, losses, rules):
    """Uplift rules per occurrence.

    For each rule, in order: the size of the occurrence is the current total of its rows; every
    row the rule covers is multiplied by flat factor x curve(size); the additive load is added
    once to the covered total and min/max clamp that covered total; the change is shared across
    the covered rows by positive loss (evenly if there is none). Rows with no positive loss
    stay zero. Thinning comes first: a row the frequency factor removes is not in the size.
    """
    losses = np.asarray(losses, dtype=np.float64)
    out = np.zeros(tab.n)
    years: dict[int, set[int]] = {}
    for t, e in zip(tab.trial.tolist(), tab.event.tolist()):
        years.setdefault(e, set()).add(t)
    by_trial = any(len(ts) > 1 for ts in years.values())

    def kept(i: int) -> bool:
        return all(
            _keep_occurrence(int(tab.trial[i]), int(tab.event[i]), r["freq"], by_trial=by_trial)
            for r in rules
            if r.get("freq") is not None and r["freq"] < 1.0 - 1e-9 and r["rp"] in (-1, int(tab.rp[i]))
        )

    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            cur = {i: float(losses[i]) for i in rows if losses[i] > 0.0 and kept(i)}
            for r in rules:
                cov = [i for i in cur if r["rp"] == -1 or r["rp"] == int(tab.rp[i])]
                if not cov:
                    continue
                size = sum(cur.values())
                mult = _curve(r["curve"], size)
                for i in cov:
                    cur[i] = cur[i] * r["flat"] * mult
                if r["add"] == 0.0 and r["min"] is None and r["max"] is None:
                    continue
                covered = sum(cur[i] for i in cov)
                target = covered + r["add"]
                if r["min"] is not None:
                    target = max(target, r["min"])
                if r["max"] is not None:
                    target = min(target, r["max"])
                if len(cov) == 1:
                    cur[cov[0]] = target
                    continue
                pos = sum(max(cur[i], 0.0) for i in cov)
                change = target - covered
                shares = {i: (max(cur[i], 0.0) / pos if pos > 0.0 else 1.0 / len(cov)) for i in cov}
                for i in cov:
                    cur[i] += change * shares[i]
            for i, v in cur.items():
                out[i] = max(v, 0.0)
    return out


def _close(got, want, what):
    got = np.asarray(got, dtype=np.float64)
    want = np.asarray(want, dtype=np.float64)
    assert got.shape == want.shape, f"{what}: shape {got.shape} vs {want.shape}"
    if not np.allclose(got, want, **TOL):
        bad = int(np.argmax(np.abs(got - want)))
        raise AssertionError(f"{what}: differs at {bad}: got {got[bad]!r}, want {want[bad]!r}")


# ─────────────────────────────────────────────────────────────────────────────
# The DAG used throughout
# ─────────────────────────────────────────────────────────────────────────────

OCC = {"occ_limit": 30.0, "occ_attachment": 12.0, "occ_franchise": 0.0, "reinstatements": 1.0,
       "rip_rate": 1.0, "deposit_premium": 4.0, "placed_share": 0.8}
AGG = {"agg_limit": 60.0, "agg_attachment": 35.0, "per_event_franchise": 3.0,
       "per_event_cap": 45.0, "placed_share": 0.9}
ILW = {
    "ilw_bin": {"trigger": 28.0, "exhaustion": 28.0, "cap": 12.5, "trigger_type": "BINARY"},
    "ilw_pr": {"trigger": 18.0, "exhaustion": 55.0, "cap": 12.5, "trigger_type": "PRO_RATA"},
    "ilw_2nd": {"trigger": 16.0, "exhaustion": 16.0, "cap": 12.5, "trigger_type": "SECOND_EVENT"},
    "ilw_agg": {"trigger": 40.0, "exhaustion": 110.0, "cap": 12.5, "trigger_type": "AGGREGATE"},
    "ilw_agg_step": {"trigger": 60.0, "exhaustion": 60.0, "cap": 12.5, "trigger_type": "AGGREGATE"},
}
LSF = (9.0, 70.0)        # min, max of the occurrence total
LSF_OPEN = (14.0, None)  # no upper bound
DWF = (120, 260)         # days kept
DWF_WRAP = (300, 45)     # a window that wraps over the year end
UPL = (1.15, 4.0)        # factor, additive load
UPL_NEG = (0.9, -6.0)    # a load that takes loss away


def _dag_nodes():
    """(node id, op, source node id)."""
    nodes = [("src", {"kind": "LossSource"}, None)]
    for nid, spec in ILW.items():
        nodes.append((nid, {"kind": "IlwOption", **spec}, "src"))
    nodes += [
        # Loss-size filter straight into a term, and behind other stages.
        ("lsf", {"kind": "LossSizeFilter", "min_loss": LSF[0], "max_loss": LSF[1]}, "src"),
        ("occ_lsf", {"kind": "OccXl", "params": OCC}, "lsf"),
        ("rpf", {"kind": "RegionPerilFilter", "allowed_rp_ids": [0, 2]}, "src"),
        ("lsf_rpf", {"kind": "LossSizeFilter", "min_loss": LSF_OPEN[0], "max_loss": LSF_OPEN[1]}, "rpf"),
        ("agg_lsf_rpf", {"kind": "AggXl", "params": AGG}, "lsf_rpf"),
        # Date window, both shapes.
        ("dwf", {"kind": "DateWindowFilter", "start_day": DWF[0], "end_day": DWF[1]}, "src"),
        ("occ_dwf", {"kind": "OccXl", "params": OCC}, "dwf"),
        ("dwf_wrap", {"kind": "DateWindowFilter", "start_day": DWF_WRAP[0], "end_day": DWF_WRAP[1]}, "src"),
        ("agg_dwf_wrap", {"kind": "AggXl", "params": AGG}, "dwf_wrap"),
        # Uplift with an additive load, then a size filter, then a term: two stages in one
        # chain that both read the occurrence total.
        ("upl", {"kind": "Uplift", "factor": UPL[0], "additive_load": UPL[1]}, "src"),
        ("occ_upl", {"kind": "OccXl", "params": OCC}, "upl"),
        ("upl_neg", {"kind": "Uplift", "factor": UPL_NEG[0], "additive_load": UPL_NEG[1]}, "src"),
        ("lsf_upl_neg", {"kind": "LossSizeFilter", "min_loss": LSF[0], "max_loss": LSF[1]}, "upl_neg"),
        ("fx", {"kind": "FxConversion", "rate": 1.3}, "lsf_upl_neg"),
        ("agg_chain", {"kind": "AggXl", "params": AGG}, "fx"),
        # An ILW behind a size filter.
        ("ilw_2nd_lsf", {"kind": "IlwOption", **ILW["ilw_2nd"]}, "lsf"),
    ]
    return nodes


STAGE_NODES = {"lsf", "rpf", "lsf_rpf", "dwf", "dwf_wrap", "upl", "upl_neg", "lsf_upl_neg", "fx"}
TERM_NODES = [nid for nid, _op, _src in _dag_nodes() if nid not in STAGE_NODES and nid != "src"]


def _dag_plan(keep: set[str] | None = None, *, keep_ev: bool = True, keep_mx: bool = True) -> str:
    """`keep=None` keeps every node (nothing is fused). A set keeps only those nodes."""
    spec = _dag_nodes()
    index = {nid: i for i, (nid, _op, _src) in enumerate(spec)}
    out = []
    for nid, op, src in spec:
        k = keep is None or nid in keep
        out.append({
            "node_id": nid,
            "edges": [] if src is None else [{"source": index[src], "sign": 1.0, "weight": 1.0}],
            "op": op,
            "keep_ann": k,
            "keep_rip": k,
            "keep_ev": k and keep_ev,
            "keep_mx": k and keep_mx,
        })
    return json.dumps({"nodes": out})


_REF_CACHE: dict[str, dict] = {}


def ref_dag(tab: Table) -> dict[str, dict[str, np.ndarray]]:
    if tab.kind in _REF_CACHE:
        return _REF_CACHE[tab.kind]
    out: dict[str, dict[str, np.ndarray]] = {}

    def stream(nid, values):
        ann, mx = ref_stream_stats(tab, values)
        out[nid] = {"events": np.asarray(values, dtype=np.float64), "annual": ann, "occurrence": mx}

    def term(nid, src, period):
        ev, ann, mx, rip = ref_term(tab, out[src]["events"], period)
        out[nid] = {"events": ev, "annual": ann, "occurrence": mx, "rip": rip}

    def ilw(nid, src, spec):
        ev, ann, mx = ref_ilw(tab, out[src]["events"], spec["trigger"], spec["exhaustion"], spec["cap"], spec["trigger_type"])
        out[nid] = {"events": ev, "annual": ann, "occurrence": mx}

    stream("src", tab.loss)
    for nid, spec in ILW.items():
        ilw(nid, "src", spec)
    stream("lsf", ref_loss_size(tab, tab.loss, *LSF))
    term("occ_lsf", "lsf", p_occ_xl(OCC))
    stream("rpf", np.where((tab.rp == 0) | (tab.rp == 2), tab.loss, 0.0))
    stream("lsf_rpf", ref_loss_size(tab, out["rpf"]["events"], *LSF_OPEN))
    term("agg_lsf_rpf", "lsf_rpf", p_agg_xl(AGG))
    stream("dwf", ref_date_window(tab, tab.loss, *DWF))
    term("occ_dwf", "dwf", p_occ_xl(OCC))
    stream("dwf_wrap", ref_date_window(tab, tab.loss, *DWF_WRAP))
    term("agg_dwf_wrap", "dwf_wrap", p_agg_xl(AGG))
    stream("upl", ref_uplift_node(tab, tab.loss, *UPL))
    term("occ_upl", "upl", p_occ_xl(OCC))
    stream("upl_neg", ref_uplift_node(tab, tab.loss, *UPL_NEG))
    stream("lsf_upl_neg", ref_loss_size(tab, out["upl_neg"]["events"], *LSF))
    stream("fx", out["lsf_upl_neg"]["events"] * 1.3)
    term("agg_chain", "fx", p_agg_xl(AGG))
    ilw("ilw_2nd_lsf", "lsf", ILW["ilw_2nd"])
    _REF_CACHE[tab.kind] = out
    return out


def _check_dag_output(result, want, what, node_ids, *, events=True, occurrence=True):
    ann, rip, ev, mx = (dict(pairs) for pairs in result)
    for nid in node_ids:
        _close(ann[nid], want[nid]["annual"], f"{what} {nid} annual")
        if events:
            _close(ev[nid], want[nid]["events"], f"{what} {nid} per-row")
        if occurrence:
            _close(mx[nid], want[nid]["occurrence"], f"{what} {nid} max occurrence")
        if "rip" in want[nid]:
            _close(rip[nid], want[nid]["rip"], f"{what} {nid} reinstatement premium")


def test_the_reference_dag_really_exercises_each_path():
    """Guard against a test that passes because nothing triggers."""
    want = ref_dag(TABLES["split"])
    for nid in ILW:
        paid = want[nid]["annual"] > 0
        assert 3 <= int(paid.sum()) < TABLES["split"].num_trials, nid
    # A payout that lands on an occurrence with more than one row.
    occs = ref_occurrences(TABLES["split"])
    multi = {i for rows_list in occs.values() for rows in rows_list if len(rows) > 1 for i in rows}
    for nid in ("ilw_bin", "ilw_pr", "ilw_2nd"):
        assert any(want[nid]["events"][i] > 0 for i in multi), nid
    # The size filter drops some occurrences whose rows would each pass or fail differently
    # on their own: a per-row filter gives another answer.
    tab = TABLES["split"]
    per_row = np.where((tab.loss >= LSF[0]) & (tab.loss <= LSF[1]), tab.loss, 0.0)
    assert not np.allclose(per_row, want["lsf"]["events"])
    # The additive load per row gives another answer than once per occurrence.
    per_row_upl = np.where(tab.loss > 0, np.maximum(tab.loss * UPL[0] + UPL[1], 0.0), 0.0)
    assert not np.allclose(per_row_upl, want["upl"]["events"])
    assert 0 < np.count_nonzero(want["dwf"]["events"]) < tab.n
    assert 0 < np.count_nonzero(want["dwf_wrap"]["events"]) < tab.n


# ─────────────────────────────────────────────────────────────────────────────
# 1-4 through the Rust DAG: every node kept (nothing fused), and terms only (stages fused)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("parallel_inner", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_eval_dag_rust_every_node_matches_the_reference(kind, parallel_inner):
    tab = TABLES[kind]
    result = rle.eval_dag_rust(_dag_plan(), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, parallel_inner)
    _check_dag_output(result, ref_dag(tab), f"{kind} parallel={parallel_inner}", list(ref_dag(tab)))


@pytest.mark.parametrize("parallel_inner", [True, False])
@pytest.mark.parametrize("kind", KINDS)
def test_eval_dag_rust_with_fused_stages_matches_the_reference(kind, parallel_inner):
    """Only the terms are kept, so every filter and uplift chain is fused into its term."""
    tab = TABLES[kind]
    result = rle.eval_dag_rust(
        _dag_plan(set(TERM_NODES)), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, parallel_inner
    )
    _check_dag_output(result, ref_dag(tab), f"{kind} fused parallel={parallel_inner}", TERM_NODES)


@pytest.mark.parametrize("kind", ["split", "shuffled", "unsorted_trials"])
def test_ilw_without_per_row_output_still_gives_annual_and_largest_occurrence(kind):
    """The per-row payout is skipped when nobody reads it; the totals must not change."""
    tab = TABLES[kind]
    ids = list(ILW) + ["ilw_2nd_lsf"]
    for keep_mx in (True, False):
        result = rle.eval_dag_rust(
            _dag_plan(set(ids), keep_ev=False, keep_mx=keep_mx), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, True
        )
        _check_dag_output(result, ref_dag(tab), f"{kind} no per-row", ids, events=False, occurrence=keep_mx)


def test_eval_dags_batch_rust_matches_the_reference():
    deals = [
        (TABLES["split"], None),
        (TABLES["split"], set(TERM_NODES)),
        (TABLES["split"], {"ilw_2nd", "ilw_bin", "occ_lsf"}),
        (TABLES["shuffled"], set(TERM_NODES)),
        (TABLES["unsorted_trials"], None),
        (TABLES["unsorted_trials"], {"agg_chain", "ilw_pr", "ilw_agg", "occ_upl"}),
        (TABLES["single"], set(TERM_NODES)),
        (TABLES["long_trial"], None),
        (TABLES["repeat"], set(TERM_NODES)),
    ]
    items = [(_dag_plan(keep), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, []) for tab, keep in deals]
    outs = rle.eval_dags_batch_rust(items)
    assert len(outs) == len(deals)
    for (tab, keep), result in zip(deals, outs):
        ids = sorted(keep) if keep is not None else list(ref_dag(tab))
        _check_dag_output(result, ref_dag(tab), f"batch {tab.kind}", ids)


# ─────────────────────────────────────────────────────────────────────────────
# The same through evaluate_programme_dag: Rust plan (no metrics) and Python node loop (metrics)
# ─────────────────────────────────────────────────────────────────────────────


def _occ_params():
    return {"occLimit": OCC["occ_limit"], "occAttachment": OCC["occ_attachment"], "occFranchise": 0.0,
            "reinstatements": OCC["reinstatements"], "ripRate": OCC["rip_rate"],
            "depositPremium": OCC["deposit_premium"], "placedShare": OCC["placed_share"]}


def _agg_params():
    return {"aggLimit": AGG["agg_limit"], "aggAttachment": AGG["agg_attachment"],
            "perEventFranchise": AGG["per_event_franchise"], "perEventCap": AGG["per_event_cap"],
            "placedShare": AGG["placed_share"]}


def _yelt(tab: Table) -> YeltTable:
    return YeltTable(
        sim_set_id=f"sim-k2-{tab.kind}",
        name=f"k2 {tab.kind}",
        event_catalog_id="K2_CAT",
        num_trials=tab.num_trials,
        currency="USD",
        trial_ids=tab.trial,
        event_ids=tab.event,
        day_of_year=tab.day,
        rp_ids=tab.rp,
        losses=tab.loss,
        content_hash=f"k2-{tab.kind}-{float(tab.loss.sum()):.9f}",
        region_peril_keys=list(RP_KEYS),
    )


# The programme graph leaves out the region filter and the FX node: both have their own
# product rules (filter universes, currency tables) that other tests cover.
PROGRAMME_NODES = [
    nid for nid, _op, _src in _dag_nodes() if nid not in ("rpf", "lsf_rpf", "agg_lsf_rpf", "fx", "agg_chain")
] + ["agg_after_upl_neg"]


def _programme(tab: Table, rules: list[UpliftRule] | None = None) -> tuple[ProgrammeDeal, YeltTable]:
    yelt = _yelt(tab)
    nodes = [GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={})]
    edges: list[tuple[str, str]] = []

    def add(nid, node_type, params, src="src"):
        nodes.append(GraphNodeSpec(node_id=nid, node_type=node_type, label=nid, params=params))
        edges.append((src, nid))

    def ilw_params(spec):
        # cap = limit x placed share
        return {"trigger": spec["trigger"], "exhaustion": spec["exhaustion"], "limit": spec["cap"] / 0.5,
                "placedShare": 0.5, "triggerType": spec["trigger_type"]}

    for nid, spec in ILW.items():
        add(nid, NodeType.ILW_OPTION, ilw_params(spec))
    add("lsf", NodeType.LOSS_SIZE_FILTER, {"minLoss": LSF[0], "maxLoss": LSF[1]})
    add("occ_lsf", NodeType.OCC_XL, _occ_params(), src="lsf")
    add("dwf", NodeType.DATE_WINDOW_FILTER, {"startDay": DWF[0], "endDay": DWF[1]})
    add("occ_dwf", NodeType.OCC_XL, _occ_params(), src="dwf")
    add("dwf_wrap", NodeType.DATE_WINDOW_FILTER, {"startDay": DWF_WRAP[0], "endDay": DWF_WRAP[1]})
    add("agg_dwf_wrap", NodeType.AGG_XL, _agg_params(), src="dwf_wrap")
    add("upl", NodeType.UPLIFT, {"factor": UPL[0], "additiveLoad": UPL[1]})
    add("occ_upl", NodeType.OCC_XL, _occ_params(), src="upl")
    add("upl_neg", NodeType.UPLIFT, {"factor": UPL_NEG[0], "additiveLoad": UPL_NEG[1]})
    add("lsf_upl_neg", NodeType.LOSS_SIZE_FILTER, {"minLoss": LSF[0], "maxLoss": LSF[1]}, src="upl_neg")
    add("agg_after_upl_neg", NodeType.AGG_XL, _agg_params(), src="lsf_upl_neg")
    add("ilw_2nd_lsf", NodeType.ILW_OPTION, ilw_params(ILW["ilw_2nd"]), src="lsf")
    deal = ProgrammeDeal(
        programme_id=f"P-K2-{tab.kind}",
        cedent_name="K2 Mutual",
        programme_name=f"k2 {tab.kind}",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        sim_set_id=yelt.sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u-k2", name="k2", rules=list(rules or [])),
        graph=GraphSpec(
            graph_id=f"g-k2-{tab.kind}",
            name=f"k2 {tab.kind}",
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
@pytest.mark.parametrize("kind", KINDS)
def test_evaluate_programme_dag_matches_the_reference(kind, compute_metrics):
    tab = TABLES[kind]
    deal, yelt = _programme(tab)
    want = dict(ref_dag(tab))
    ev, ann, mx, rip = ref_term(tab, want["lsf_upl_neg"]["events"], p_agg_xl(AGG))
    want["agg_after_upl_neg"] = {"events": ev, "annual": ann, "occurrence": mx, "rip": rip}
    _resp, vecs = evaluate_programme_dag(
        deal,
        yelt,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
        compute_metrics=compute_metrics,
        need_events=True,
        need_occurrence=True,
    )
    got_ann, got_ev, got_mx = (vecs[k]["UNADJUSTED"] for k in ("annual", "events", "occurrence"))
    for nid in PROGRAMME_NODES:
        what = f"{kind} metrics={compute_metrics} {nid}"
        _close(got_ann[nid], want[nid]["annual"], f"{what} annual")
        _close(got_ev[nid], want[nid]["events"], f"{what} per-row")
        _close(got_mx[nid], want[nid]["occurrence"], f"{what} max occurrence")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Date window: one decision per occurrence
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("window", [DWF, DWF_WRAP, (61, 61), (1, 60)])
@pytest.mark.parametrize("kind", KINDS)
def test_date_window_keeps_or_drops_an_occurrence_as_a_whole(kind, window):
    """The day is part of the occurrence key, so a per-row day test cannot cut an occurrence."""
    tab = TABLES[kind]
    plan = json.dumps({"nodes": [
        {"node_id": "src", "edges": [], "op": {"kind": "LossSource"}},
        {"node_id": "dwf", "edges": [{"source": 0, "sign": 1.0, "weight": 1.0}],
         "op": {"kind": "DateWindowFilter", "start_day": window[0], "end_day": window[1]}, "keep_ev": True},
    ]})
    _ann, _rip, ev, _mx = rle.eval_dag_rust(plan, tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, True)
    got = dict(ev)["dwf"]
    _close(got, ref_date_window(tab, tab.loss, *window), f"{kind} window {window}")
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            kept = [bool(got[i] == tab.loss[i]) for i in rows if tab.loss[i] != 0.0]
            assert all(kept) or not any(kept), f"{kind}: occurrence rows {rows} were cut in two"


def test_one_event_id_on_two_days_is_one_occurrence_for_the_date_window():
    """Event 777 on day 100 (60) and day 101 (60), window 1-100, then 50 xs 40.

    The two days are one occurrence of 120, dated by its first day. That day is inside the window,
    so it stays whole and pays 50, in either row order. One that starts on day 101 is dropped whole
    (pays 0). Nothing is half kept.
    """
    occ = {"kind": "OccXl", "params": {"occ_limit": 50.0, "occ_attachment": 40.0, "occ_franchise": 0.0,
                                         "reinstatements": None, "rip_rate": 0.0, "deposit_premium": 0.0, "placed_share": 1.0}}
    plan = json.dumps({"nodes": [
        {"node_id": "src", "edges": [], "op": {"kind": "LossSource"}},
        {"node_id": "dwf", "edges": [{"source": 0, "sign": 1.0, "weight": 1.0}],
         "op": {"kind": "DateWindowFilter", "start_day": 1, "end_day": 100}, "keep_ev": True},
        {"node_id": "occ", "edges": [{"source": 1, "sign": 1.0, "weight": 1.0}], "op": occ, "keep_ann": True},
    ]})
    fused = json.loads(plan)
    fused["nodes"][1]["keep_ev"] = False

    def run(days, plan_json):
        ann, _rip, ev, _mx = rle.eval_dag_rust(
            plan_json,
            np.array([1, 1], dtype=np.uint32),
            np.array([777, 777], dtype=np.uint64),
            np.array(days, dtype=np.uint16),
            np.array([0, 1], dtype=np.int32),
            np.array([60.0, 60.0]),
            1,
            None,
            True,
        )
        return float(dict(ann)["occ"][0]), dict(ev).get("dwf")

    for plan_json in (plan, json.dumps(fused)):
        for days in ([100, 101], [101, 100]):
            paid, _ = run(days, plan_json)
            assert paid == pytest.approx(50.0)
        paid, _ = run([100, 100], plan_json)
        assert paid == pytest.approx(50.0)
        paid, _ = run([101, 101], plan_json)
        assert paid == pytest.approx(0.0)
    _, rows = run([100, 101], plan)
    assert rows.tolist() == [60.0, 60.0]


# ─────────────────────────────────────────────────────────────────────────────
# 4. UPLIFT node: the additive load is added once per occurrence
# ─────────────────────────────────────────────────────────────────────────────


def _uplift_plan(factor, load, *, fused):
    return json.dumps({"nodes": [
        {"node_id": "src", "edges": [], "op": {"kind": "LossSource"}},
        {"node_id": "upl", "edges": [{"source": 0, "sign": 1.0, "weight": 1.0}],
         "op": {"kind": "Uplift", "factor": factor, "additive_load": load}, "keep_ev": not fused, "keep_ann": not fused},
        {"node_id": "qs", "edges": [{"source": 1, "sign": 1.0, "weight": 1.0}],
         "op": {"kind": "QuotaShare", "params": {"cession_share": 1.0, "event_cap": None, "agg_cap": None, "placed_share": 1.0}},
         "keep_ev": True, "keep_ann": True},
    ]})


def test_uplift_load_is_added_once_to_an_event_held_in_three_rows():
    """Factor 1, load 5 on one event of 120 held as 60 + 40 + 20: the event becomes 125, not 135."""
    cols = (
        np.array([1, 1, 1, 2], dtype=np.uint32),
        np.array([9, 9, 9, 4], dtype=np.uint64),
        np.array([200, 200, 200, 50], dtype=np.uint16),
        np.array([0, 1, 2, 0], dtype=np.int32),
        np.array([60.0, 40.0, 20.0, 120.0]),
    )
    for fused in (False, True):
        ann, _rip, ev, _mx = rle.eval_dag_rust(_uplift_plan(1.0, 5.0, fused=fused), *cols, 2, None, True)
        # A 100% quota share passes the uplifted stream through, so it shows the fused result.
        rows = dict(ev)["qs"]
        assert rows.tolist() == pytest.approx([62.5, 125.0 * 40 / 120, 125.0 * 20 / 120, 125.0])
        assert dict(ann)["qs"].tolist() == pytest.approx([125.0, 125.0])
    # The same event as one row and as three rows gives the same event total.
    idx = build_occurrence_index(cols[0], cols[1], cols[2])
    py_rows = uplift_occurrence_rows(idx, cols[4], 1.0, 5.0)
    assert py_rows.tolist() == pytest.approx([62.5, 125.0 * 40 / 120, 125.0 * 20 / 120, 125.0])


@pytest.mark.parametrize("factor,load", [UPL, UPL_NEG, (0.0, 3.0), (1.4, 0.0)])
@pytest.mark.parametrize("kind", KINDS)
def test_uplift_node_matches_the_reference_on_rust_and_python(kind, factor, load):
    tab = TABLES[kind]
    want = ref_uplift_node(tab, tab.loss, factor, load)
    for fused in (False, True):
        for par in (True, False):
            _ann, _rip, ev, _mx = rle.eval_dag_rust(
                _uplift_plan(factor, load, fused=fused), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, par
            )
            # The quota share clamps nothing here except negative occurrences, which the
            # uplift has already floored at zero.
            _close(dict(ev)["qs"], want, f"{kind} uplift fused={fused} parallel={par}")
    py_rows = uplift_occurrence_rows(build_occurrence_index(tab.trial, tab.event, tab.day), tab.loss, factor, load)
    _close(py_rows, want, f"{kind} uplift python")
    # Every occurrence total moves by the load exactly once (while it stays above zero).
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            base = sum(float(tab.loss[i]) * factor for i in rows if tab.loss[i] > 0)
            if any(tab.loss[i] > 0 for i in rows):
                assert sum(float(py_rows[i]) for i in rows) == pytest.approx(max(base + load, 0.0), abs=1e-9)


def test_uplift_without_a_load_is_unchanged_row_by_row():
    """A plain factor is the same per row and per occurrence: the bytes must not move."""
    tab = TABLES["split"]
    _ann, _rip, ev, _mx = rle.eval_dag_rust(
        _uplift_plan(1.25, 0.0, fused=False), tab.trial, tab.event, tab.day, tab.rp, tab.loss, tab.num_trials, None, True
    )
    assert np.array_equal(dict(ev)["upl"], np.where(tab.loss > 0.0, np.maximum(tab.loss * 1.25, 0.0), 0.0))


# ─────────────────────────────────────────────────────────────────────────────
# 5. Uplift rules (ADJUSTED view)
# ─────────────────────────────────────────────────────────────────────────────

RULE_SETS = {
    "wildcard_curve": [
        {"rp": -1, "flat": 1.0, "curve": [(20.0, 1.0), (60.0, 1.5), (150.0, 1.8)], "add": 0.0, "min": None, "max": None},
    ],
    "wildcard_load_and_cap": [
        {"rp": -1, "flat": 1.1, "curve": [], "add": 5.0, "min": None, "max": 90.0},
    ],
    "wildcard_floor": [
        {"rp": -1, "flat": 0.8, "curve": [], "add": -4.0, "min": 6.0, "max": None},
    ],
    "keyed_curve_and_load": [
        {"rp": 0, "flat": 1.2, "curve": [(15.0, 1.0), (80.0, 1.6)], "add": 2.0, "min": None, "max": None},
        {"rp": 2, "flat": 0.9, "curve": [], "add": 0.0, "min": 1.5, "max": 40.0},
    ],
    "keyed_then_wildcard": [
        {"rp": 1, "flat": 1.3, "curve": [], "add": 3.0, "min": None, "max": None},
        {"rp": -1, "flat": 1.0, "curve": [(30.0, 1.0), (90.0, 1.4)], "add": 1.0, "min": None, "max": 200.0},
    ],
    "flat_only": [
        {"rp": 0, "flat": 1.35, "curve": [], "add": 0.0, "min": None, "max": None},
        {"rp": -1, "flat": 1.05, "curve": [], "add": 0.0, "min": None, "max": None},
    ],
    "curve_with_thinning": [
        {"rp": -1, "flat": 1.0, "curve": [(25.0, 1.1), (100.0, 1.7)], "add": 0.0, "min": None, "max": None, "freq": 0.6},
    ],
    # Only one region is thinned: its dropped rows must not be in the size the curve reads.
    "curve_with_one_region_thinned": [
        {"rp": -1, "flat": 1.0, "curve": [(25.0, 1.1), (100.0, 1.7)], "add": 0.0, "min": None, "max": None},
        {"rp": 0, "flat": 1.0, "curve": [], "add": 0.0, "min": None, "max": None, "freq": 0.5},
    ],
}


def _rules_json(rules) -> str:
    return json.dumps([
        {
            "region_peril_id": r["rp"],
            "flat_severity_factor": r["flat"],
            "curve_points": [{"loss_threshold": x, "factor": f} for x, f in r["curve"]],
            "additive_load": r["add"],
            "min_loss": r["min"],
            "max_loss": r["max"],
            "frequency_factor": r.get("freq"),
        }
        for r in rules
    ])


def _kernel_uplift(tab: Table, rules, *, per_row: bool = False):
    if per_row:
        return rle.apply_uplifts_and_thin_yelt(tab.loss, tab.event, tab.rp, _rules_json(rules))
    return rle.apply_uplifts_and_thin_yelt(tab.loss, tab.event, tab.rp, _rules_json(rules), tab.trial, tab.day, tab.num_trials)


@pytest.mark.parametrize("name", list(RULE_SETS))
@pytest.mark.parametrize("kind", KINDS)
def test_uplift_rules_match_the_brute_force_reference(kind, name):
    tab = TABLES[kind]
    rules = RULE_SETS[name]
    _close(_kernel_uplift(tab, rules), ref_uplift_rules(tab, tab.loss, rules), f"{kind} {name}")


@pytest.mark.parametrize("name", ["wildcard_curve", "wildcard_load_and_cap", "wildcard_floor"])
@pytest.mark.parametrize("kind", ["split", "interleaved", "shuffled", "repeat", "long_trial", "unsorted_trials"])
def test_a_wildcard_rule_gives_the_event_the_same_total_however_many_rows_hold_it(kind, name):
    """Collapse the table to one row per occurrence and apply the plain per-row formula.

    The occurrence totals of the uplifted split table must equal that, and the rows of an
    occurrence must keep their shares of it.
    """
    tab = TABLES[kind]
    r = RULE_SETS[name][0]
    got = np.asarray(_kernel_uplift(tab, RULE_SETS[name]))
    for _t, occs in ref_occurrences(tab).items():
        for rows in occs:
            total = sum(float(tab.loss[i]) for i in rows)  # these tables have no negative rows
            want = total * r["flat"] * _curve(r["curve"], total) + r["add"]
            if r["min"] is not None:
                want = max(want, r["min"])
            if r["max"] is not None:
                want = min(want, r["max"])
            want = max(want, 0.0)
            assert sum(float(got[i]) for i in rows) == pytest.approx(want, rel=1e-9, abs=1e-9)
            for i in rows:
                assert got[i] == pytest.approx(want * float(tab.loss[i]) / total, rel=1e-9, abs=1e-9)


@pytest.mark.parametrize("name", list(RULE_SETS))
def test_uplift_rules_on_a_one_row_per_occurrence_table_do_not_move_a_bit(name):
    """One row per occurrence: the per-occurrence rule and the old per-row rule are the same."""
    tab = TABLES["single"]
    assert np.array_equal(_kernel_uplift(tab, RULE_SETS[name]), _kernel_uplift(tab, RULE_SETS[name], per_row=True))


def test_flat_factors_stay_exact_on_split_tables():
    tab = TABLES["split"]
    rules = RULE_SETS["flat_only"]
    assert np.array_equal(_kernel_uplift(tab, rules), _kernel_uplift(tab, rules, per_row=True))


def test_review_hand_cases_for_size_based_rules():
    """The two cases from the recheck: a curve and a capped load, one row against two rows."""
    one = Table("one", [1], [5], [200], [0], [120.0], 1)
    two = Table("two", [1, 1], [5, 5], [200, 200], [0, 1], [60.0, 60.0], 1)
    curve = [{"rp": -1, "flat": 1.0, "curve": [(99.999, 1.0), (100.0, 1.5)], "add": 0.0, "min": None, "max": None}]
    assert _kernel_uplift(one, curve).tolist() == pytest.approx([180.0])
    assert _kernel_uplift(two, curve).tolist() == pytest.approx([90.0, 90.0])
    assert _kernel_uplift(two, curve, per_row=True).tolist() == pytest.approx([60.0, 60.0])  # the old answer

    one = Table("one", [1], [5], [200], [0], [150.0], 1)
    two = Table("two", [1, 1], [5, 5], [200, 200], [0, 1], [75.0, 75.0], 1)
    capped = [{"rp": -1, "flat": 1.0, "curve": [], "add": 5.0, "min": None, "max": 100.0}]
    assert _kernel_uplift(one, capped).tolist() == pytest.approx([100.0])
    assert _kernel_uplift(two, capped).tolist() == pytest.approx([50.0, 50.0])
    assert _kernel_uplift(two, capped, per_row=True).tolist() == pytest.approx([80.0, 80.0])  # the old answer

    # A rule keyed to one region-peril reads the size of the whole occurrence, and its load
    # and clamps act on that region-peril's part of it.
    keyed = [{"rp": 0, "flat": 1.0, "curve": [(99.999, 1.0), (100.0, 2.0)], "add": 4.0, "min": None, "max": None}]
    assert _kernel_uplift(two, keyed).tolist() == pytest.approx([154.0, 75.0])


def test_uplift_kernel_rejects_half_given_occurrence_keys():
    tab = TABLES["split"]
    rules = _rules_json(RULE_SETS["wildcard_curve"])
    with pytest.raises(ValueError):
        rle.apply_uplifts_and_thin_yelt(tab.loss, tab.event, tab.rp, rules, tab.trial)
    with pytest.raises(ValueError):
        rle.apply_uplifts_and_thin_yelt(tab.loss, tab.event, tab.rp, rules, None, tab.day)
    with pytest.raises(ValueError):
        rle.apply_uplifts_and_thin_yelt(tab.loss, tab.event, tab.rp, rules, tab.trial, tab.day, tab.num_trials - 30)


@pytest.mark.parametrize("name", ["wildcard_curve", "keyed_curve_and_load", "keyed_then_wildcard", "curve_with_thinning"])
@pytest.mark.parametrize("kind", ["single", "split", "repeat", "long_trial"])
def test_apply_deal_view_uses_the_occurrence_rule(kind, name):
    """The product path (ADJUSTED view) hands the full occurrence key to the kernel."""
    tab = TABLES[kind]
    rules = [
        UpliftRule(
            region_peril_key="ALL" if r["rp"] == -1 else RP_KEYS[r["rp"]],
            flat_severity_factor=r["flat"],
            curve_points=[CurvePoint(loss_threshold=x, factor=f) for x, f in r["curve"]],
            additive_load=r["add"],
            min_loss=r["min"],
            max_loss=r["max"],
            # The model keeps a frequency factor only on a Pareto-calibrated rule.
            calibration_source="PARETO" if r.get("freq") is not None else None,
            calibration_mode="LAYER_EL" if r.get("freq") is not None else None,
            frequency_factor=r.get("freq"),
        )
        for r in RULE_SETS[name]
    ]
    assert [r.frequency_factor for r in rules] == [r.get("freq") for r in RULE_SETS[name]]
    yelt = _yelt(tab)
    got = apply_deal_view(yelt, UpliftSet(uplift_set_id="u", name="u", rules=rules), ViewOfRisk.ADJUSTED)
    _close(got, ref_uplift_rules(tab, tab.loss, RULE_SETS[name]), f"{kind} {name} apply_deal_view")
    untouched = apply_deal_view(yelt, UpliftSet(uplift_set_id="u", name="u", rules=rules), ViewOfRisk.UNADJUSTED)
    assert np.array_equal(untouched, tab.loss)


# ─────────────────────────────────────────────────────────────────────────────
# 6. The local start script builds the optimised kernel
# ─────────────────────────────────────────────────────────────────────────────


def test_init_sh_and_readme_build_the_kernel_in_release_mode():
    """An unoptimised kernel is 4x to 11x slower; every documented build must be --release."""
    for rel in ("init.sh", "README.md"):
        text = (REPO / rel).read_text(encoding="utf-8")
        lines = [ln for ln in text.splitlines() if "maturin develop" in ln or "maturin build" in ln]
        assert lines, f"{rel}: no kernel build line found"
        for ln in lines:
            assert "--release" in ln, f"{rel}: kernel build without --release: {ln.strip()}"
