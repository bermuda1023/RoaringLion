"""Second round of math fixes: kernel, occurrence index and ELT simulator (F-026, m1).

Every number is checked against a reference written here in plain Python or NumPy. The
references do not call the code under test.

1. Severity curves of one rule set read the occurrence's size before any curve was applied.
2. The occurrence cache never waits on its own lock when the garbage collector runs.
3. A trial id outside the table or a loss that is not a number is an error everywhere.
4. Repeat hits of an event stay apart on every ELT path where the day was stated.
5. Book view: a thinly hit region keeps the size of its losses, and its AAL drift is reported.
6. Stored event files: many uploads at once, broken files, names that do not collide.
7. What the ELT model does across deals and in the far tail (written in docs/CONTRACTS.md).
8. Smaller items: warnings in the file's unit, the rate cap, a day left out, one grouping rule.
"""

from __future__ import annotations

import gc
import json
import math
import os
import subprocess
import sys
import textwrap
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pyarrow as pa
import pytest
import roaring_lion_engine as rle

from app.engine import elt_simulator as es
from app.engine import occurrence_groups as og
from app.engine import occurrences as occ
from app.engine import trial_map as tm
from app.engine.sim_generator import YeltTable

BACKEND = Path(__file__).resolve().parents[1]
STATES = ["US-FL-WS", "US-TX-WS", "US-LA-WS", "US-AL-WS", "US-MS-WS", "US-GA-WS", "US-SC-WS", "US-NC-WS"]


def _f(x):
    return np.ascontiguousarray(x, dtype=np.float64)


def _occurrence_dict(trial, event, day, loss) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = defaultdict(float)
    for t, e, v in zip(trial.tolist(), event.tolist(), loss.tolist()):
        out[(t, e)] += v
    return dict(out)


def _layer_el(occs: dict[tuple[int, int], float], num_trials: int, att: float, lim: float) -> float:
    """Expected loss of `lim` xs `att` per occurrence, no annual cap, by hand."""
    return sum(min(max(v - att, 0.0), lim) for v in occs.values()) / num_trials


def _state_rows(num_trials: int, seed: int, regions: int = 4):
    """A table where one event is several rows, and one event id can come on two days of a year."""
    rng = np.random.default_rng(seed)
    rows = []
    for t in range(1, num_trials + 1):
        for _ in range(int(rng.poisson(2.0))):
            e, d = int(rng.integers(1, 9)), int(rng.integers(150, 300))
            hit = rng.choice(regions, size=int(rng.integers(1, regions + 1)), replace=False)
            rows += [(t, e, d, int(r), float(rng.lognormal(3.0, 1.0))) for r in hit]
    rng.shuffle(rows)
    cols = list(zip(*rows))
    return (
        np.array(cols[0], np.uint32), np.array(cols[1], np.uint64), np.array(cols[2], np.uint16),
        np.array(cols[3], np.int32), _f(cols[4]),
    )


# ───────────────────────── 1. severity curves ─────────────────────────


def _rule(rp, curve=(), flat=1.0, add=0.0, lo=None, hi=None):
    return {
        "region_peril_id": rp, "flat_severity_factor": flat, "additive_load": add, "min_loss": lo, "max_loss": hi,
        "curve_points": [{"loss_threshold": x, "factor": y} for x, y in curve],
    }


def _kernel_uplift(table, rules, num_trials):
    t, e, d, rp, loss = table
    return rle.apply_uplifts_and_thin_yelt(loss, e, rp, json.dumps(rules), t, d, num_trials)


def _brute_uplift(table, rules):
    """The written rule, one occurrence at a time (Rule 2: grouped strictly on (trial, event_id))."""
    t, e, d, rp, loss = table
    groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, key in enumerate(zip(t.tolist(), e.tolist())):
        groups[key].append(i)
    out = np.zeros(len(loss))
    for rows in groups.values():
        now = {i: float(loss[i]) for i in rows if loss[i] > 0.0}
        size = None
        for r in rules:
            cover = [i for i in now if r["region_peril_id"] in (-1, int(rp[i]))]
            if not cover:
                continue
            pts = [(c["loss_threshold"], c["factor"]) for c in r["curve_points"]]
            if pts and size is None:
                size = sum(now.values())
            factor = float(np.interp(size, [p[0] for p in pts], [p[1] for p in pts])) if pts else 1.0
            for i in cover:
                now[i] *= r["flat_severity_factor"] * factor
            total = sum(now[i] for i in cover)
            target = total + r["additive_load"]
            if r["min_loss"] is not None:
                target = max(target, r["min_loss"])
            if r["max_loss"] is not None:
                target = min(target, r["max_loss"])
            for i in cover:
                now[i] += (target - total) * (now[i] / total)
        for i, v in now.items():
            out[i] = max(v, 0.0)
    return out


CURVE = [(100.0, 1.0), (200.0, 2.0)]


def test_two_keyed_curves_read_one_size_hand_case():
    table = (np.array([1, 1], np.uint32), np.array([5, 5], np.uint64), np.array([200, 200], np.uint16),
             np.array([0, 1], np.int32), _f([60.0, 60.0]))
    # Size 120 reads the factor 1.2 for both states. Before the fix the second rule read 132.
    for order in ((0, 1), (1, 0)):
        assert _kernel_uplift(table, [_rule(r, CURVE) for r in order], 1).tolist() == pytest.approx([72.0, 72.0])


def test_one_curve_per_region_key_prices_as_one_curve_for_all_and_in_any_order():
    table = _state_rows(400, 3)
    curve = [(20.0, 0.9), (80.0, 1.3), (300.0, 2.0)]
    one_all = _kernel_uplift(table, [_rule(-1, curve)], 400)
    keyed = _kernel_uplift(table, [_rule(r, curve) for r in range(4)], 400)
    back = _kernel_uplift(table, [_rule(r, curve) for r in (3, 1, 0, 2)], 400)
    assert np.allclose(keyed, one_all, rtol=1e-12) and np.allclose(back, one_all, rtol=1e-12)
    assert np.allclose(one_all, _brute_uplift(table, [_rule(-1, curve)]), rtol=1e-12)


@pytest.mark.parametrize("seed", range(4))
def test_mixed_rule_sets_match_a_plain_python_reference(seed):
    table = _state_rows(150, 20 + seed)
    rng = np.random.default_rng(seed)
    rules = []
    for i in range(6):
        pts = sorted((float(rng.uniform(5, 300)), float(rng.uniform(0.6, 2.0))) for _ in range(3))
        rules.append(
            _rule(
                int(rng.integers(-1, 4)), pts if i % 2 else (), float(rng.uniform(0.8, 1.3)),
                float(rng.choice([0.0, 4.0])), None, float(rng.choice([250.0, 400.0])) if rng.random() < 0.3 else None,
            )
        )
    got = _kernel_uplift(table, rules, 150)
    assert np.allclose(got, _brute_uplift(table, rules), rtol=1e-11, atol=1e-11)


# ───────────────────────── 2. the cache lock ─────────────────────────

_STRESS = """
import faulthandler, gc, sys, threading
import numpy as np
faulthandler.dump_traceback_later(40, exit=True)
from app.engine import occurrences as oc
gc.set_threshold(int(sys.argv[1]), 2, 2)

def table(n, base):
    return (np.repeat(np.arange(1, n + 1, dtype=np.uint32), 2),
            np.repeat(np.arange(1, n + 1, dtype=np.uint64) + base, 2), np.full(2 * n, 10, np.uint16))

class Holder: pass

def work(seed):
    live = table(60, seed)
    want = None
    for i in range(3000):
        h = Holder(); h.me = h; h.cols = table(30, i)   # freed only by the collector
        oc.occurrence_index(*h.cols)
        h = None
        keep = []
        for _ in range(4):
            keep.append({}); idx = oc.occurrence_index(*live)
        assert idx.n_occ == 60

threads = [threading.Thread(target=work, args=(s,)) for s in range(3)]
[t.start() for t in threads]; work(9); [t.join() for t in threads]
# A collection while this thread holds the lock, the exact spot that used to hang.
h = Holder(); h.me = h; h.cols = table(30, 7); oc.occurrence_index(*h.cols); h = None
with oc._cache_lock:
    gc.collect()
gc.collect()
keep = table(5, 0); oc.occurrence_index(*keep)
assert not oc._dead and len(oc._cache) == 1, (len(oc._dead), len(oc._cache))
print("done")
"""


@pytest.mark.parametrize("threshold", [3, 2000])
def test_cache_never_waits_for_its_own_lock(threshold):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(BACKEND), *[p for p in sys.path if p]])}
    run = subprocess.run(
        [sys.executable, "-c", _STRESS, str(threshold)], capture_output=True, text=True, timeout=60, env=env, cwd=BACKEND
    )
    assert run.returncode == 0 and run.stdout.strip() == "done", run.stderr[-3000:]


def test_a_new_table_with_a_dead_tables_key_is_not_dropped():
    cols = (np.array([1, 1, 2], np.uint32), np.array([4, 4, 4], np.uint64), np.array([9, 9, 9], np.uint16))
    idx = occ.occurrence_index(*cols)
    key = tuple(id(c) for c in cols)
    other = np.zeros(1)
    import weakref

    occ._drop(key, weakref.ref(other))  # a late call for an older table that had the same key
    assert occ.occurrence_index(*cols) is idx


# ───────────────────────── 3. bad trial ids and losses ─────────────────────────

_OCC = json.dumps({"occ_limit": 100.0, "occ_attachment": 10.0, "occ_franchise": 0.0, "reinstatements": None,
                   "rip_rate": 0.0, "deposit_premium": 0.0, "placed_share": 1.0})
_LIGHT_PLAN = json.dumps({"nodes": [{"node_id": "src", "edges": [], "op": {"kind": "LossSource"}, "keep_ann": True,
                                     "keep_rip": False, "keep_ev": False, "keep_mx": False}]})
_ENTRY = {
    "occ_xl": lambda t, e, d, r, v: rle.eval_occ_xl_yelt(t, v, 3, _OCC, e, d),
    "occ_xl per row": lambda t, e, d, r, v: rle.eval_occ_xl_yelt(t, v, 3, _OCC, None, None),
    "oep": lambda t, e, d, r, v: rle.oep_aep_and_rps_rust(t, v, 3, [10.0], e, d),
    "oep per row": lambda t, e, d, r, v: rle.oep_aep_and_rps_rust(t, v, 3, [10.0], None, None),
    "retro batch": lambda t, e, d, r, v: rle.eval_retro_cat_xl_batch(t, v, 3, [(10.0, 50.0, 100.0)], e, d),
    "retro batch per row": lambda t, e, d, r, v: rle.eval_retro_cat_xl_batch(t, v, 3, [(10.0, 50.0, 100.0)], None, None),
    "ep splits": lambda t, e, d, r, v: rle.portfolio_ep_splits(v, t, e, r, 3, [10.0], ["US-FL-WS"], None, d),
    "dag": lambda t, e, d, r, v: rle.eval_dag_rust(_LIGHT_PLAN, t, e, d, r, v, 3, None, True),
    "curve uplift": lambda t, e, d, r, v: rle.apply_uplifts_and_thin_yelt(v, e, r, json.dumps([_rule(-1, CURVE)]), t, d, 3),
}


@pytest.mark.parametrize("name", sorted(_ENTRY))
def test_kernel_refuses_rows_that_belong_to_no_year_and_losses_that_are_not_numbers(name):
    call = _ENTRY[name]
    e, d, r = np.array([1, 2, 3, 4], np.uint64), np.array([10, 20, 30, 40], np.uint16), np.zeros(4, np.int32)
    loss = _f([30.0, 200.0, 99.0, 20.0])
    call(np.array([1, 2, 3, 3], np.uint32), e, d, r, loss)
    for bad in (0, 7):
        with pytest.raises(ValueError, match=rf"trial_id {bad} at row 1"):
            call(np.array([1, bad, 3, 3], np.uint32), e, d, r, loss)
    for bad in (np.nan, np.inf):
        with pytest.raises(ValueError, match="loss at row 2"):
            call(np.array([1, 2, 3, 3], np.uint32), e, d, r, _f([30.0, 200.0, bad, 20.0]))


def test_python_index_refuses_trial_ids_outside_the_table():
    e, d = np.array([1, 2, 2], np.uint64), np.array([1, 2, 2], np.uint16)
    loss = _f([30.0, 99.0, 1.0])
    with pytest.raises(ValueError, match="below 1"):
        occ.build_occurrence_index(np.array([1, 0, 0], np.uint32), e, d)
    for make in (occ.build_occurrence_index, occ.occurrence_index):
        idx = make(np.array([1, 7, 7], np.uint32), e, d)
        with pytest.raises(ValueError, match="outside 1..=3"):
            idx.max_by_trial(loss, 3)
        with pytest.raises(ValueError, match="outside 1..=3"):
            idx.count_by_trial(3)
        assert idx.max_by_trial(loss, 7).tolist() == [30.0, 0, 0, 0, 0, 0, 100.0]
    with pytest.raises(ValueError, match="outside 1..=3"):
        og.largest_occurrence_by_trial(loss, np.array([1, 7, 7], np.uint32), e, d, 3)


@pytest.mark.parametrize("with_days", [True, False])
def test_both_python_modules_group_rows_the_same_way(with_days):
    for seed in range(15):
        t, e, d, _rp, loss = _state_rows(40, 100 + seed)
        if seed % 3 == 0:
            loss = loss - 15.0
        days = d if with_days else None
        ref = _occurrence_dict(t, e, d, loss)
        group, group_trial = og.occurrence_index(t, e, days)
        trials, totals = og.occurrence_totals(loss, t, e, days)
        assert np.array_equal(trials, group_trial) and trials.dtype == t.dtype
        index = occ.build_occurrence_index(t, e, days)
        assert np.array_equal(group, index.row_occ) and np.array_equal(totals, index.totals(loss))
        for i, key in enumerate(zip(t.tolist(), e.tolist())):
            assert totals[group[i]] == pytest.approx(ref[key], abs=1e-9) and trials[group[i]] == key[0]
        want = np.zeros(40)
        for (trial, _e), v in ref.items():
            want[trial - 1] = max(want[trial - 1], v)
        assert np.allclose(og.largest_occurrence_by_trial(loss, t, e, days, 40), want, atol=1e-9)


# ───────────────────────── 4. repeat hits ─────────────────────────


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app)


def _upload(client, name, rows, *, box, cat, with_day=True):
    head = "EventID,Rate,Loss,StdDevI,StdDevC,Exposure,region_peril_key" + (",Day" if with_day else "")
    body = "\n".join([head] + [",".join(str(v) for v in r) for r in rows]) + "\n"
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={"name": name, "event_catalog_id": cat, "loss_unit": "USD_M", "vendor": "RMS",
              "assign_non_seasonal_days": "true" if box else "false"},
        files={"file": ("elt.csv", body.encode(), "text/csv")},
    )
    assert res.status_code == 200, res.text
    from app.main import SIM_STORE

    return res.json(), SIM_STORE.get_yelt(res.json()["simSetId"])


def test_upload_with_the_assign_days_box_keeps_repeat_hits_apart_when_days_are_stated(client):
    rows = [(ev, rate, 30 + 5 * k, 10, 10, 200, STATES[k], 100 + ev)
            for ev, rate in ((1, 0.4), (2, 0.25), (3, 0.05)) for k in range(3)]
    _, off = _upload(client, "box off", rows, box=False, cat="M1_BOX_OFF")
    _, on = _upload(client, "box on", rows, box=True, cat="M1_BOX_OFF")
    for name in ("trial_ids", "event_ids", "day_of_year", "rp_ids", "losses"):
        assert np.array_equal(getattr(off, name), getattr(on, name)), name
    # Hits are kept separate via bit-62 repeat event IDs while preserving true catalogue days (Rule 2).
    occs = _occurrence_dict(on.trial_ids, on.event_ids, on.day_of_year, on.losses)
    assert len(occs) == len(on.losses) // 3
    merged_by_day = _occurrence_dict(on.trial_ids, on.day_of_year.astype(np.uint64), on.day_of_year, on.losses)
    assert len(merged_by_day) < 0.95 * len(occs), "the table must hold repeat hits for this test to mean anything"
    el = float(rle.eval_occ_xl_yelt(
        on.trial_ids, on.losses, on.num_trials, _OCC.replace('"occ_attachment": 10.0', '"occ_attachment": 120.0'),
        on.event_ids, on.day_of_year)[1].mean())
    assert el == pytest.approx(_layer_el(occs, on.num_trials, 120.0, 100.0), rel=1e-9)
    assert _layer_el(merged_by_day, on.num_trials, 120.0, 100.0) > 1.15 * el


def test_only_an_event_whose_day_was_made_up_keeps_one_day(client):
    # Event 1 states its day (90), event 2 leaves the cell empty (assigned non-seasonal day).
    # Both keep their day and separate repeat hits via bit-62 repeat event IDs (Rule 2).
    rows = [(1, 0.5, 40, 5, 5, 200, "US-CA-EQ", 90), (2, 0.5, 40, 5, 5, 200, "US-CA-EQ", "")]
    _, table = _upload(client, "mixed", rows, box=True, cat="M1_MIXED")
    one = table.day_of_year == 90
    two = table.day_of_year == es.deterministic_non_seasonal_day("M1_MIXED", 2)
    assert int(one.sum()) + int(two.sum()) == len(table.losses)
    assert len(set(zip(table.trial_ids[one].tolist(), table.event_ids[one].tolist()))) == int(one.sum())
    assert len(set(zip(table.trial_ids[two].tolist(), table.event_ids[two].tolist()))) == int(two.sum())


@pytest.mark.parametrize("reconcile", [False, True])
def test_rdm_pull_of_an_earthquake_table_with_vendor_days_keeps_repeat_hits_apart(reconcile):
    from app.main import LINEAGE, SIM_STORE
    from app.services.rdm_connector import RdmPullRequest, effective_assign_non_seasonal_days, ingest_rdm_elt_table

    box = effective_assign_non_seasonal_days(RdmPullRequest.model_construct(assign_non_seasonal_days=None, peril="EQ"))
    assert box is True  # the pull default for an earthquake table
    col = lambda v, t: pa.array(v, type=t)  # noqa: E731
    elt = pa.table({
        "event_id": col([1, 1, 2, 2], pa.uint64()), "area_code": col(["CA", "WA", "CA", "WA"], pa.string()),
        "mean_loss": col([30.0, 20.0, 50.0, 10.0], pa.float64()), "sd_indep": col([5.0] * 4, pa.float64()),
        "sd_corr": col([5.0] * 4, pa.float64()), "exposure": col([200.0] * 4, pa.float64()),
    })
    whole = pa.table({
        "event_id": col([1, 2], pa.uint64()), "mean_loss": col([50.0, 60.0], pa.float64()),
        "sd_indep": col([7.0] * 2, pa.float64()), "sd_corr": col([10.0] * 2, pa.float64()),
        "exposure": col([400.0] * 2, pa.float64()),
    })
    rates = pa.table({
        "event_id": col([1, 2], pa.uint64()), "rate": col([0.6, 0.3], pa.float64()),
        "day_of_year": col([77, 250], pa.int16()),
    })
    detail = ingest_rdm_elt_table(
        sim_store=SIM_STORE, lineage=LINEAGE, elt_table=elt, name=f"rdm {reconcile}", event_catalog_id="M1_RDM_EQ",
        peril="EQ", loss_unit="USD_M", rate_table=rates, all_elt_table=whole if reconcile else None,
        allow_non_seasonal_days=box, num_trials=10_000,
    )
    y = SIM_STORE.get_yelt(detail.sim_set_id)
    occs = _occurrence_dict(y.trial_ids, y.event_ids, y.day_of_year, y.losses)
    assert len(y.losses) % 2 == 0 and len(occs) == len(y.losses) // 2
    years = _occurrence_dict(y.trial_ids, y.day_of_year.astype(np.uint64), y.day_of_year, y.losses)
    assert len(years) < 0.9 * len(occs)
    assert set(y.day_of_year.tolist()) == {77, 250}


def test_every_product_call_passes_which_days_were_made_up():
    import ast

    seen = 0
    for path in (BACKEND / "app").rglob("*.py"):
        if path.name == "elt_simulator.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = getattr(getattr(node, "func", None), "attr", getattr(getattr(node, "func", None), "id", None))
            if isinstance(node, ast.Call) and name in {"simulate_elt_to_yelt", "simulate_elt_arrays_to_yelt"}:
                seen += 1
                assert "assigned_days" in {k.arg for k in node.keywords}, f"{path}:{node.lineno}"
    assert seen >= 4


# ───────────────────────── 5. book view of a thinly hit region ─────────────────────────


def _thin_region_table(n: int, thin_years: int, seed: int) -> YeltTable:
    """Florida in most years; Alabama in `thin_years` years only, always as part of a Florida storm."""
    rng = np.random.default_rng(seed)
    t = np.repeat(np.arange(1, n + 1, dtype=np.uint32), rng.poisson(1.2, n))
    e = np.arange(1, len(t) + 1, dtype=np.uint64)
    loss = rng.lognormal(2.0, 1.0, len(t))
    pick = rng.choice(len(t), thin_years, replace=False)
    trial = np.concatenate([t, t[pick]])
    event = np.concatenate([e, e[pick]])
    rp = np.concatenate([np.zeros(len(t), np.int32), np.ones(thin_years, np.int32)])
    ls = np.concatenate([loss, rng.lognormal(5.0, 1.0, thin_years)])
    order = np.lexsort((rp, event, trial))
    return YeltTable(
        sim_set_id=f"thin-{n}-{thin_years}-{seed}", name="thin", event_catalog_id="THIN", num_trials=n, currency="USD",
        trial_ids=trial[order], event_ids=event[order], day_of_year=np.full(len(trial), 200, np.uint16),
        rp_ids=rp[order], losses=ls[order], content_hash=f"{n}-{thin_years}-{seed}",
        region_peril_keys=["US-FL-WS", "US-AL-WS"],
    )


@pytest.mark.parametrize("n", [6_400, 15_000])
def test_book_view_keeps_loss_sizes_in_a_thin_region_and_reports_the_aal_drift(n):
    book_trials = 10_000
    drifts = []
    for seed, thin in enumerate((1, 2, 3, 5)):
        table = _thin_region_table(n, thin, seed)
        ym = tm.build_book_year_map([table], None, book_trials=book_trials)
        book = tm.map_cross_vendor_to_master(table, None, book_trials=book_trials, year_map=ym)
        native = {(e, r): v for e, r, v in zip(table.event_ids.tolist(), table.rp_ids.tolist(), table.losses.tolist())}
        ratio = np.array([v / native[(e, r)] for e, r, v in
                          zip(book.event_ids.tolist(), book.rp_ids.tolist(), book.losses.tolist())])
        rows = {r["key"]: r for r in tm.book_view_report(table, ym)["keys"]}
        for rp, key in enumerate(table.region_peril_keys):
            native_aal = float(table.losses[table.rp_ids == rp].sum()) / n
            book_aal = float(book.losses[book.rp_ids == rp].sum()) / book_trials
            here = ratio[book.rp_ids == rp]
            # No loss changes size by more than 2%, and all of one region by the same factor.
            assert np.all(np.abs(here - 1.0) <= tm.REGION_SCALE_TOLERANCE + 1e-12)
            assert here.size == 0 or np.ptp(here) < 1e-12
            # What the report says is what a hand count gives.
            assert rows[key]["aalDrift"] == pytest.approx(book_aal / native_aal - 1.0, abs=1e-6)
            if here.size:
                assert rows[key]["lossScale"] == pytest.approx(here[0], abs=1e-7)
        assert rows["US-FL-WS"]["aalDrift"] == 0.0
        drifts.append(rows["US-AL-WS"]["aalDrift"])
        listed = tm.book_view_report(table, ym)["keysWithAalDrift"]
        assert listed == (["US-AL-WS"] if abs(drifts[-1]) > 1e-9 else [])
    assert max(abs(x) for x in drifts) > 0.05, drifts  # the thin region really needed a big factor


def test_kernel_group_mapper_follows_the_same_size_rule():
    table = _thin_region_table(6_400, 2, 1)
    target = np.random.default_rng(1).lognormal(2.0, 1.0, 10_000)
    out = rle.map_cross_vendor_groups_rust(
        table.trial_ids, table.event_ids, table.day_of_year, table.rp_ids, table.losses, 6_400, 10_000,
        [([0, 1], 0.7, 99, target)], None,
    )
    native = {(e, r): v for e, r, v in zip(table.event_ids.tolist(), table.rp_ids.tolist(), table.losses.tolist())}
    ratio = np.array([v / native[(e, r)] for e, r, v in zip(out[1].tolist(), out[3].tolist(), out[4].tolist())])
    assert np.all(ratio[out[3] == 1] == 1.0)
    assert float(out[4][out[3] == 0].sum()) / 10_000 == pytest.approx(
        float(table.losses[table.rp_ids == 0].sum()) / 6_400, rel=1e-9)


# ───────────────────────── 6. stored event files ─────────────────────────


def _sim(cat, events, *, day=200, rate=0.05, trials=3_000, seed=42, keys=("US-FL-WS",), **kw):
    n = len(events) * len(keys)
    base = dict(
        sim_set_id="s", name="s", event_catalog_id=cat, event_ids=np.repeat(np.array(events, np.uint64), len(keys)),
        annual_rates=np.full(n, rate), mean_losses=np.full(n, 50.0), sd_indep=np.full(n, 6.0), sd_corr=np.full(n, 6.0),
        max_losses=np.full(n, 200.0), days=np.full(n, day, np.uint16),
        rp_ids=np.tile(np.arange(len(keys), dtype=np.int32), len(events)), region_peril_keys=list(keys),
        num_trials=trials, seed=seed,
    )
    return es.simulate_elt_arrays_to_yelt(**{**base, **kw})[0]


def _same(a: YeltTable, b: YeltTable) -> None:
    for name in ("trial_ids", "event_ids", "day_of_year", "rp_ids", "losses"):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name


def _own_id(event_id: int) -> int:
    """The id in the file. A repeat hit in one year carries a tag on top of it."""
    return event_id & ((1 << 46) - 1) if event_id & (1 << 62) else event_id


def test_uploads_at_the_same_time_keep_the_stored_file_whole():
    cat = "M1_PARALLEL"
    groups = [list(range(10 * g + 1, 10 * g + 15)) for g in range(12)]  # neighbours share events
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda ev: _sim(cat, ev), groups))
    for ev, table in zip(groups, got):
        _same(table, _sim(cat, ev))
    stored = es._read_occurrences(es._occ_path(cat, 42, 3_000))
    # Nothing one upload stored was lost to another: every event with a hit is there once.
    hit = {_own_id(int(e)) for table in got for e in table.event_ids.tolist()}
    assert set(stored["event_id"].tolist()) == hit
    # Each event was stored once, with exactly the hits a fresh upload of it has.
    es._occ_path(cat, 42, 3_000).unlink()  # so that the upload below draws every hit itself
    alone = _sim(cat, sorted({e for g in groups for e in g}))
    keys = sorted(zip(stored["trial_id"].tolist(), stored["event_id"].tolist()))
    assert keys == sorted(zip(alone.trial_ids.tolist(), (_own_id(e) for e in alone.event_ids.tolist())))
    assert not list(es._occ_dir().glob(".M1_PARALLEL*.tmp"))


_WRITER = """
import sys, numpy as np
from app.engine.elt_simulator import simulate_elt_arrays_to_yelt as sim
p = int(sys.argv[1])
for k in range(8):
    ev = np.arange(100 * p + 10 * k + 1, 100 * p + 10 * k + 11, dtype=np.uint64); n = len(ev)
    sim(sim_set_id="s", name="s", event_catalog_id="M1_PROCS", event_ids=ev, annual_rates=np.full(n, .05),
        mean_losses=np.full(n, 50.), sd_indep=np.full(n, 6.), sd_corr=np.full(n, 6.), max_losses=np.full(n, 200.),
        days=np.full(n, 200, np.uint16), rp_ids=np.zeros(n, np.int32), region_peril_keys=["US-FL-WS"],
        num_trials=3000, seed=42)
"""


def test_uploads_from_several_processes_keep_the_stored_file_whole():
    from app.db.database import get_data_dir

    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(BACKEND), *[p for p in sys.path if p]]),
           "ROARING_LION_DATA_DIR": str(get_data_dir())}
    procs = [subprocess.Popen([sys.executable, "-c", _WRITER, str(p)], env=env, cwd=BACKEND, stderr=subprocess.PIPE)
             for p in range(3)]
    for p in procs:
        _, err = p.communicate(timeout=80)
        assert p.returncode == 0, err.decode()[-2000:]
    path = es._occ_path("M1_PROCS", 42, 3_000)
    stored = set(es._read_occurrences(path)["event_id"].tolist())
    table = _sim("M1_PROCS", [100 * p + k for p in range(3) for k in range(1, 81)])
    assert stored == {_own_id(e) for e in table.event_ids.tolist()} and len(stored) > 200


def test_a_broken_stored_file_is_rebuilt_and_changes_nothing():
    good = _sim("M1_BROKEN", [1, 2, 3], rate=0.3)
    path = es._occ_path("M1_BROKEN", 42, 3_000)
    whole = path.read_bytes()
    left_over = path.with_name(f".{path.name}.dead.tmp")
    for junk in (b"", b"not parquet", whole[: len(whole) // 2], whole[:40] + b"\x00" * 200 + whole[240:]):
        path.write_bytes(junk)
        left_over.write_bytes(b"x")
        _same(good, _sim("M1_BROKEN", [1, 2, 3], rate=0.3))
        assert set(es._read_occurrences(path)["event_id"].tolist()) == {1, 2, 3}
        assert not left_over.exists()


def test_json_uploads_at_the_same_time_all_succeed(client):
    def post(i):
        return client.post("/api/sim-sets/ingest/elt", json={
            "name": f"p{i}", "eventCatalogId": "M1_HTTP", "lossUnit": "USD_M", "vendor": "RMS",
            "rows": [{"eventId": 10 * i + k, "annualRate": 0.01, "meanLoss": 5.0, "sdIndep": 1.0, "sdCorr": 1.0,
                      "maxLoss": 20.0, "regionPerilKey": "US-FL-WS", "dayOfYear": 200} for k in range(1, 16)],
        }).status_code

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(post, range(8))) == [200] * 8
    assert post(99) == 200


def test_catalogue_ids_that_look_alike_do_not_share_a_file_and_long_ids_fit():
    alone = _sim("M1 A B", [1, 2, 3], rate=0.3)
    first = _sim("M1_A_B", [1, 2, 3], rate=0.3)
    assert es._occ_path("M1 A B", 42, 3_000) != es._occ_path("M1_A_B", 42, 3_000)
    assert not np.array_equal(alone.trial_ids, first.trial_ids)  # two catalogues, two sets of years
    for cat in ("風" * 80, "é" * 200, "x" * 400, "../../etc/passwd"):
        path = es._occ_path(cat, 42, 100_000)
        assert len(path.name.encode()) < 200 and path.parent == es._occ_dir()
    _sim("風" * 80, [1, 2], rate=0.3)


# ───────────────────────── 7. the ELT model as written in CONTRACTS.md ─────────────────────────


def _totals_by_hit(table: YeltTable) -> np.ndarray:
    key = np.stack([table.trial_ids.astype(np.uint64), table.event_ids.astype(np.uint64)])
    _, inv = np.unique(key, axis=1, return_inverse=True)
    return np.bincount(inv.ravel(), weights=table.losses)


@pytest.mark.parametrize("sdi, sdc, over", [(6.0, 6.0, 0.19), (10.0, 2.0, 0.30), (2.0, 10.0, 0.06)])
def test_one_event_across_deals_is_wider_than_the_rms_sum_by_a_known_amount(sdi, sdc, over):
    """Present behaviour, pinned on purpose: deals share `z_corr` with weight rho, so the pair
    correlation is about rho = C/(I+C), not rho squared. Twenty deals are 6% to 30% wider than
    `sqrt(sum I^2) + sum C`, on the cautious side."""
    deals = [
        _totals_by_hit(_sim(f"M1_X{sdi:g}", [42], rate=0.5, trials=30_000, sd_indep=np.array([sdi]),
                            sd_corr=np.array([sdc]), mean_losses=np.array([50.0 * (1 + 1e-9 * i)])))
        for i in range(20)
    ]
    m = np.array(deals)
    corr = np.corrcoef(m)
    pair = (corr.sum() - 20) / (20 * 19)
    assert pair == pytest.approx(sdc / (sdi + sdc), abs=0.02)
    rule = math.sqrt(20 * sdi**2) + 20 * sdc
    assert m.sum(axis=0).std() / rule - 1.0 == pytest.approx(over, abs=0.025)
    assert m.std(axis=1).mean() == pytest.approx(sdi + sdc, rel=0.02)  # each deal alone is right


def test_event_total_over_ten_states_has_the_right_sd_and_a_heavier_far_tail():
    """Present behaviour, pinned on purpose: only the SD of an event split over rows is matched.
    Against one Beta with the same mean, SD and exposure the 1-in-1,000 total is a few percent to
    about 15% higher."""
    keys = [f"US-{s}-WS" for s in ("FL", "TX", "LA", "AL", "MS", "GA", "SC", "NC", "VA", "MD")]
    table = _sim("M1_TAIL", [7], rate=2.0, trials=40_000, keys=keys, sd_indep=np.full(10, 20.0),
                 sd_corr=np.full(10, 20.0), max_losses=np.full(10, 600.0))
    total = _totals_by_hit(table)
    sd = math.sqrt(10 * 20.0**2) + 10 * 20.0
    assert total.std() == pytest.approx(sd, rel=0.02)
    mu = 500.0 / 6_000.0
    nu = mu * (1 - mu) / (sd / 6_000.0) ** 2 - 1
    ref = np.random.default_rng(5).beta(mu * nu, (1 - mu) * nu, 800_000) * 6_000.0
    ratio = np.quantile(total, [0.9, 0.99, 0.999]) / np.quantile(ref, [0.9, 0.99, 0.999])
    assert 0.95 < ratio[0] < 1.01 and 1.02 < ratio[1] < 1.10 and 1.05 < ratio[2] < 1.20, ratio


# ───────────────────────── 8. smaller items ─────────────────────────


def test_cut_row_warnings_speak_in_the_files_own_unit(client):
    rows = "EventID,Rate,Loss,StdDevI,StdDevC,Exposure,region_peril_key,Day\n" \
           "1,0.1,10,0,0,5,US-FL-WS,200\n2,0.1,10,60,60,100,US-FL-WS,200\n"
    res = client.post(
        "/api/sim-sets/ingest/file",
        data={"name": "units", "event_catalog_id": "M1_UNITS", "loss_unit": "USD", "vendor": "RMS"},
        files={"file": ("elt.csv", rows.encode(), "text/csv")},
    )
    assert res.status_code == 200, res.text
    text = {w.split(" ELT row(s) have ")[1][:8]: w for w in res.json()["warnings"] if " ELT row(s) have " in w}
    assert "mean 10, Exposure 5" in text["Exposure"]
    # 0.1 x 5 + 0.1 x 10 against 0.1 x 10 twice.
    assert "average loss of 1.5000, not the 2.0000" in text["Exposure"]
    assert "mean 10, StdDevI + StdDevC 120, Exposure 100, largest possible 29.985" in text["StdDevI "]
    assert all("whole currency units" in w for w in text.values())


def test_a_rate_the_cap_allows_never_fails_on_the_day_limit():
    from app.services import intake_parsers

    assert intake_parsers.MAX_ELT_ANNUAL_RATE == es.MAX_ELT_ANNUAL_RATE == 250.0
    # Chance of more than 365 hits in one year at the cap, summed by hand.
    log_p = [k * math.log(250.0) - 250.0 - math.lgamma(k + 1) for k in range(366, 900)]
    assert sum(math.exp(v) for v in log_p) * 1_000_000 < 1e-4
    table = _sim("M1_CAP", [1], rate=250.0, trials=400)
    assert len(set(zip(table.trial_ids.tolist(), table.event_ids.tolist()))) == len(table.losses)
    with pytest.raises(ValueError, match="exceeds maximum allowed rate"):
        _sim("M1_CAP", [1], rate=300.0, trials=400)


def test_json_upload_without_a_day_asks_the_event_table_then_warns(client):
    from app.main import SIM_STORE
    from app.services.event_rates import store_event_rate_arrays

    store_event_rate_arrays(catalog_id="M1_DAYS", event_ids=np.array([1], np.uint64), rates=np.array([0.3]),
                            days=np.array([77], np.int16))

    def post(rows):
        return client.post("/api/sim-sets/ingest/elt", json={
            "name": "no day", "eventCatalogId": "M1_DAYS", "lossUnit": "USD_M", "vendor": "RMS",
            "rows": [{"annualRate": 0.01, "meanLoss": 5.0, "regionPerilKey": "US-FL-WS", **r} for r in rows]})

    both = post([{"eventId": 1}, {"eventId": 2}, {"eventId": 3, "dayOfYear": 12}])
    assert both.status_code == 200, both.text
    y = SIM_STORE.get_yelt(both.json()["simSetId"])
    first = {ev: min(y.day_of_year[y.event_ids == ev].tolist()) for ev in (1, 2, 3)}
    assert first == {1: 77, 2: 240, 3: 12}
    notes = [w for w in both.json()["warnings"] if "no day of year" in w]
    assert len(notes) == 1 and notes[0].startswith("1 ELT row(s)") and "EventID 2" in notes[0]
    stated = post([{"eventId": 3, "dayOfYear": 12}])
    assert not [w for w in stated.json()["warnings"] if "no day of year" in w]
    # A day written as 0 is a missing day, and a vendor ELT with one is still refused.
    assert post([{"eventId": 2, "dayOfYear": 0}]).status_code == 422
