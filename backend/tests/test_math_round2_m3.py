"""Shared book view, second round (F-026).

What must hold: events of one vendor catalogue land in one set of book years however the
deals were uploaded; a table joins a catalogue only on real proof; a table tied to the master
is as strongly tied as its report says.

The references are plain NumPy written in this file. They do not call the code under test.
An occurrence is the rows that share (trial_id, event_id, day_of_year).
"""

from __future__ import annotations

import json
import uuid
from statistics import NormalDist

import numpy as np
import pytest

from app.engine import trial_map as tm
from app.engine.sim_generator import YeltTable

BOOK = 100_000
N = 10_000
KEYS = ["US-FL-WS", "US-TX-WS", "US-SE-WS", "US-CA-EQ"]


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def _table(sid, t, e, d, r, loss, *, n=N, keys=None, cat="CAT") -> YeltTable:
    o = np.lexsort((r, e, d, t))
    return YeltTable(
        sim_set_id=sid,
        name=sid,
        event_catalog_id=cat,
        num_trials=n,
        currency="USD",
        trial_ids=np.asarray(t)[o].astype(np.uint32),
        event_ids=np.asarray(e)[o].astype(np.uint64),
        day_of_year=np.asarray(d)[o].astype(np.uint16),
        rp_ids=np.asarray(r)[o].astype(np.int32),
        losses=np.asarray(loss, dtype=np.float64)[o],
        content_hash=f"hash-{sid}",
        region_peril_keys=list(keys or KEYS),
    )


def _events(n: int, seed: int, base: int = 5_000_000) -> dict[str, np.ndarray]:
    """Storms that hit one to three wind regions, and quakes in the fourth region."""
    g = np.random.default_rng(seed)
    tr = np.repeat(np.arange(1, n + 1), g.poisson(1.1, n))
    m = tr.size
    eid, day = base + g.choice(m * 5, m, replace=False), g.integers(160, 320, m)
    size = np.exp(g.normal(1.6, 1.25, m))
    hit = g.random((m, 3)) < np.array([0.55, 0.45, 0.5])
    hit[np.arange(m), g.integers(0, 3, m)] = True
    part = g.gamma(2.0, 1.0, (m, 3)) * hit
    part /= part.sum(axis=1, keepdims=True)
    i, j = np.nonzero(hit)
    tq = np.repeat(np.arange(1, n + 1), g.poisson(0.2, n))
    q = tq.size
    return {
        "t": np.concatenate((tr[i], tq)),
        "e": np.concatenate((eid[i], base * 20 + g.choice(q * 5, q, replace=False))),
        "d": np.concatenate((day[i], g.integers(1, 366, q))),
        "r": np.concatenate((j, np.full(q, 3))),
        "l": np.concatenate((size[i] * part[i, j], np.exp(g.normal(2.0, 1.4, q)))),
    }


def _deal(ev, sid, shares, seed, *, n=N, keep=None, cat="CAT", keys=None) -> YeltTable:
    """One deal on a catalogue: its own share and its own noise on every event."""
    g = np.random.default_rng(seed)
    loss = ev["l"] * np.asarray(shares, float)[ev["r"]] * np.exp(g.normal(0, 0.35, ev["l"].size))
    k = loss > 0
    if keep is not None:
        k &= keep
    return _table(sid, ev["t"][k], ev["e"][k], ev["d"][k], ev["r"][k], loss[k], n=n, cat=cat, keys=keys)


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------


def _annual(t: YeltTable, regions=None) -> np.ndarray:
    k = np.ones(t.losses.size, bool) if regions is None else np.isin(t.rp_ids, regions)
    return np.bincount(t.trial_ids[k].astype(np.int64) - 1, weights=t.losses[k], minlength=t.num_trials)


def _aep(x: np.ndarray, years: int) -> float:
    return float(np.sort(x)[::-1][round(x.size / years) - 1])


def _tvar(x: np.ndarray, years: int) -> float:
    return float(np.sort(x)[::-1][: round(x.size / years)].mean())


def _largest_occurrence(tables: list[YeltTable]) -> np.ndarray:
    cols = [np.concatenate([np.asarray(getattr(t, c), np.int64) for t in tables]) for c in ("trial_ids", "event_ids", "day_of_year")]
    loss = np.concatenate([t.losses for t in tables])
    occ, inv = np.unique(np.stack(cols, axis=1), axis=0, return_inverse=True)
    out = np.zeros(tables[0].num_trials)
    np.maximum.at(out, occ[:, 0] - 1, np.bincount(inv.ravel(), weights=loss))
    return out


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    def ranks(x):
        _u, inv, c = np.unique(x, return_inverse=True, return_counts=True)
        end = np.cumsum(c)
        return ((end - c + end - 1) / 2.0)[inv]

    return float(np.corrcoef(ranks(a), ranks(b))[0, 1])


_Z = np.array([NormalDist().inv_cdf((k + 0.5) / BOOK) for k in range(BOOK)])


def _tied_alone(native: np.ndarray, master: np.ndarray, rho: float, seed: int) -> np.ndarray:
    """Annual losses on the book years when only this series is tied, by a Gaussian copula at rho."""
    g = np.random.default_rng(seed)
    years = np.repeat(np.arange(native.size), BOOK // native.size)
    by_loss = years[np.lexsort((g.random(BOOK), native[years]))]
    rank = np.empty(BOOK, np.int64)
    rank[np.lexsort((g.random(BOOK), master))] = np.arange(BOOK)
    score = rho * _Z[rank] + np.sqrt(1 - rho * rho) * g.standard_normal(BOOK)
    out = np.empty(BOOK, np.int64)
    out[np.argsort(score)] = by_loss
    return native[out]


def _assert_combined_kept(natives: list[YeltTable], books: list[YeltTable]) -> None:
    a, b = sum(_annual(t) for t in natives), sum(_annual(t) for t in books)
    oa, ob = _largest_occurrence(natives), _largest_occurrence(books)
    for years in (50, 100, 250):
        assert _aep(b, years) == pytest.approx(_aep(a, years), rel=1e-9)
        assert _tvar(b, years) == pytest.approx(_tvar(a, years), rel=1e-9)
        assert _aep(ob, years) == pytest.approx(_aep(oa, years), rel=1e-9)


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def env():
    from app.db.database import get_session
    from app.models.enums import ModelVendor, SimSetFormat
    from app.services.master_catalog import MasterCatalogSettings, get_master_catalog_settings, save_master_catalog_settings
    from app.services.sim_sets import SimSetStore

    store, tag = SimSetStore(), uuid.uuid4().hex[:8]
    before = get_master_catalog_settings()

    def put(table: YeltTable, vendor: str | None) -> YeltTable:
        with get_session() as db:
            store._persist(db, table, SimSetFormat.YELT, is_industry=False, vendor=vendor)
            db.commit()
        return table

    events = _events(BOOK, 501)
    master = put(_deal(events, f"sim-m3-master-{tag}", [1, 1, 1, 1], 1, n=BOOK, cat="RMS_HOUSE"), "RMS")
    save_master_catalog_settings(
        MasterCatalogSettings(master_catalog_vendor=ModelVendor.RMS, master_catalog_id=master.sim_set_id, default_overlap_rho=0.70)
    )
    store.invalidate_book_views_cache()
    try:
        yield {"store": store, "put": put, "master": master, "events": events, "tag": tag}
    finally:
        store.wait_for_book_view_refresh(30)
        save_master_catalog_settings(before)
        store.invalidate_book_views_cache()


def _views(store, tables: list[YeltTable]) -> list[YeltTable]:
    got = store.get_book_yelts([t.sim_set_id for t in tables])
    return [got[t.sim_set_id] for t in tables]


def _tie(store, sid: str, key: str) -> dict:
    return next(k for k in store.book_view_info(sid)["keys"] if k["key"] == key)


# ---------------------------------------------------------------------------
# One catalogue, one set of book years (#0, #1)
# ---------------------------------------------------------------------------


def test_deal_of_two_files_stays_in_the_years_of_a_deal_of_one_file(env):
    from app.services.vendor_yelts import TickedRunSpec, ensure_merged_yelt_id

    store, put, tag = env["store"], env["put"], env["tag"]
    ev = _events(N, 77)
    wind = ev["r"] < 3
    one = put(_deal(ev, f"sim-m3-one-{tag}", [0.4, 0.2, 0.3, 0.25], 3, cat="AIR_TS"), "AIR")
    w = put(_deal(ev, f"sim-m3-w-{tag}", [0.15, 0.4, 0.25, 0.1], 4, cat="AIR_TS", keep=wind), "AIR")
    q = put(_deal(ev, f"sim-m3-q-{tag}", [0.15, 0.4, 0.25, 0.1], 4, cat="AIR_TS", keep=~wind), "AIR")
    merged_id = ensure_merged_yelt_id(
        store, "AIR", [TickedRunSpec(run_key=x.sim_set_id, vendor="AIR", sim_set_id=x.sim_set_id) for x in (w, q)]
    )
    got = store.get_book_yelts([one.sim_set_id, merged_id])
    _assert_combined_kept([one, w, q], [got[one.sim_set_id], got[merged_id]])


@pytest.mark.parametrize("share", [0.05, 0.20])
def test_deals_sharing_few_events_stay_in_the_same_years(env, share):
    """Two state books that share only the large storms. Every shared occurrence must stay shared."""
    store, put, tag = env["store"], env["put"], env["tag"]
    g = np.random.default_rng(int(share * 100))
    m = 4_600
    both = int(share * m)

    def rows(k, first):
        return g.integers(1, N + 1, k), np.arange(first, first + k) * 7, g.integers(160, 320, k), np.exp(g.normal(1.5, 1.2, k))

    common, a, b = rows(both, 1_000_000), rows(m - both, 2_000_000), rows(m - both, 3_000_000)
    tabs = []
    for name, own, r in (("fl", a, 0), ("tx", b, 1)):
        t, e, d, loss = (np.concatenate((x, y)) for x, y in zip(common, own))
        loss = loss * np.where(np.arange(t.size) < both, 4.0, 1.0)
        tabs.append(put(_table(f"sim-m3-{name}-{both}-{tag}", t, e, d, np.full(t.size, r), loss, cat="AIR_FEW"), "AIR"))
    books = _views(store, tabs)

    def pairs(t):
        return set(zip(t.trial_ids.tolist(), t.event_ids.tolist()))

    assert len(pairs(books[0]) & pairs(books[1])) == 10 * len(pairs(tabs[0]) & pairs(tabs[1]))
    _assert_combined_kept(tabs, books)


# ---------------------------------------------------------------------------
# No proof, no join (#2)
# ---------------------------------------------------------------------------


def test_files_without_event_ids_are_not_taken_for_one_catalogue(env):
    """Two unrelated annual files. Each must get its own tie to the master, as if it came alone."""
    from app.services.lineage import LineageRegistry

    store, master = env["store"], env["master"]
    florida = _annual(master, [0])
    ids, annual = [], []
    for seed in (21, 22):
        g = np.random.default_rng(seed)
        loss = np.where(g.random(N) < 0.35, 0.0, np.exp(g.normal(14.5, 1.3, N)))
        day = g.integers(160, 320, N)
        raw = "Year,Day,Loss\n" + "\n".join(f"{i + 1},{day[i]},{loss[i]:.2f}" for i in range(N))
        detail = store.ingest_yelt_bytes(
            raw_bytes=raw.encode(), filename=f"y{seed}.csv", name=f"y{seed}", event_catalog_id="SYNTH_CAT_V1",
            num_trials=N, currency="USD", trial_col="trial_id", event_col="event_id", loss_col="loss_amount",
            day_col=None, region_peril_col=None, default_region_peril="", is_industry_catalog=False,
            lineage=LineageRegistry(persist=False), region="US-FL", peril="WS", vendor="AIR", loss_unit="dollars",
        )
        ids.append(detail.sim_set_id)
        annual.append(_annual(store.get_yelt(detail.sim_set_id)))
    got = store.get_book_yelts(ids)
    want = _spearman(_tied_alone(annual[1], florida, 0.70, 5), florida)
    for sid in ids:
        assert _spearman(_annual(got[sid]), florida) == pytest.approx(want, abs=0.02)
    assert abs(_spearman(annual[0], annual[1])) < 0.03


def test_row_number_ids_and_small_event_lists_are_not_proof():
    g = np.random.default_rng(3)
    year = np.arange(1, N + 1)

    def numbered(seed):
        s = np.random.default_rng(seed)
        return _table(f"n{seed}", year, year, s.integers(160, 320, N), np.zeros(N, int), np.ones(N))

    def short_list(seed, events):
        s = np.random.default_rng(seed)
        t = np.repeat(year, s.poisson(3, N))
        e = s.integers(1, events + 1, t.size)
        return _table(f"s{seed}", t, e, e * 37 % 365 + 1, np.zeros(t.size, int), np.ones(t.size))

    def joined(a, b):
        p = tm.OccurrenceProbe(a)
        return tm.OccurrenceProbe(b).same_catalogue(p.sketch, p.complete)

    assert not joined(numbered(1), numbered(2))
    assert joined(numbered(1), numbered(1))
    assert not joined(short_list(1, 200), short_list(2, 200))
    # A true overlap of 2% of the occurrences is found beside that level of chance.
    a, b = short_list(1, 2000), short_list(2, 2000)
    k = np.sort(g.choice(a.losses.size, a.losses.size // 50, replace=False))
    both = [np.concatenate((getattr(b, c), getattr(a, c)[k])) for c in ("trial_ids", "event_ids", "day_of_year")]
    assert joined(a, _table("mix", *both, np.zeros(both[0].size, int), np.ones(both[0].size)))


# ---------------------------------------------------------------------------
# The tie to the master (#3, #4)
# ---------------------------------------------------------------------------


def test_both_cedants_get_their_tie_in_either_upload_order(env):
    """Same region keys, few common storms: the map may not serve only the first upload."""
    store, put, tag = env["store"], env["put"], env["tag"]
    florida = _annual(env["master"], [0])
    ev = _events(N, 91)
    event_class = (ev["e"] * 2654435761 % 2**32) / 2**32  # a fixed draw per event
    seen = []
    for order in ("pq", "qp"):
        # The catalogue moves to other ids for the second order, so that the store starts afresh.
        shift = {**ev, "e": ev["e"] + (0 if order == "pq" else 900_000_000)}
        part = {"p": event_class < 0.65, "q": event_class > 0.35}
        tabs = {x: _deal(shift, f"sim-m3-{order}-{x}-{tag}", [0.5, 0, 0, 0], ord(x), cat="AIR_ORDER", keep=part[x]) for x in "pq"}
        for x in order:
            put(tabs[x], "AIR")
            store.ensure_book_view(tabs[x].sim_set_id)
        books = dict(zip("pq", _views(store, [tabs["p"], tabs["q"]])))
        _assert_combined_kept([tabs["p"], tabs["q"]], [books["p"], books["q"]])
        for x in "pq":
            want = _spearman(_tied_alone(_annual(tabs[x]), florida, 0.70, 8), florida)
            got = _spearman(_annual(books[x]), florida)
            assert got == pytest.approx(want, abs=0.03), (order, x)
            assert _tie(store, tabs[x].sim_set_id, "US-FL-WS")["achievedRho"] == pytest.approx(0.70, abs=0.05)
            seen.append(got)
    assert seen[0] == pytest.approx(seen[2], abs=0.02) and seen[1] == pytest.approx(seen[3], abs=0.02)


def test_full_length_table_is_native_only_on_the_masters_own_events(env):
    store, put, tag = env["store"], env["put"], env["tag"]
    florida = _annual(env["master"], [0])
    own = put(_deal(env["events"], f"sim-m3-own-{tag}", [0.1, 0.1, 0.1, 0.1], 7, n=BOOK, cat="ANY_LABEL"), "RMS")
    assert store.book_pointer(own.sim_set_id) == own.sim_set_id

    other = put(_deal(_events(BOOK, 502, 7_000_000), f"sim-m3-other-{tag}", [0.1, 0, 0, 0], 8, n=BOOK, cat="RMS_HOUSE"), "RMS")
    assert abs(_spearman(_annual(other), florida)) < 0.02
    (book,) = _views(store, [other])
    want = _spearman(_tied_alone(_annual(other), florida, 0.70, 9), florida)
    assert _spearman(_annual(book), florida) == pytest.approx(want, abs=0.02)
    assert np.sort(_annual(book)) == pytest.approx(np.sort(_annual(other)))


@pytest.mark.parametrize(("rho", "groups", "low"), [(0.70, 5, 0.03), (0.95, 2, 0.03), (0.95, 5, 0.10)])
def test_several_region_groups_are_tied_together(rho, groups, low):
    """Master plus deal against each group tied alone. 0.95 on five groups is the limit in CONTRACTS.md."""
    keys = ["US-FL-WS", "US-CA-EQ", "JP-KANTO-EQ", "EU-DE-WS", "AU-QLD-WS"][:groups]

    def independent(sid, n, seed):
        g = np.random.default_rng(seed)
        t = [np.repeat(np.arange(1, n + 1), g.poisson(0.5, n)) for _ in keys]
        r = np.repeat(np.arange(groups), [x.size for x in t])
        t = np.concatenate(t)
        loss = np.exp(g.normal(2.0, 1.2, t.size)) * np.array([1.0, 0.8, 0.6, 0.5, 0.4])[r]
        return _table(sid, t, np.arange(t.size) + 1_000, g.integers(1, 366, t.size), r, loss, n=n, keys=keys)

    master, deal = independent("m", BOOK, 101), independent("d", N, 201)
    year_map = tm.build_book_year_map([deal], master, default_overlap_rho=rho)
    book = tm.map_cross_vendor_to_master(deal, master, default_overlap_rho=rho, year_map=year_map)
    report = {k["key"]: k["achievedRho"] for k in tm.book_view_report(deal, year_map, master)["keys"]}
    total = _annual(master)
    want = total.copy()
    for r, key in enumerate(keys):
        m_r, d_r = _annual(master, [r]), _annual(deal, [r])
        alone = _tied_alone(d_r, m_r, rho, 900 + r)
        want += alone
        got_corr, want_corr = _spearman(_annual(book, [r]), m_r), _spearman(alone, m_r)
        # The report must say what was reached, also where that is less than what was asked.
        if abs(report[key] - rho) < 0.01:
            assert got_corr == pytest.approx(want_corr, abs=0.02)
        else:
            as_reported = _spearman(_tied_alone(d_r, m_r, report[key], 950 + r), m_r)
            assert got_corr == pytest.approx(as_reported, abs=0.02)
        assert report[key] > rho - 0.05
    got = total + _annual(book)
    assert -low < _tvar(got, 250) / _tvar(want, 250) - 1 < 0.03
    assert np.sort(_annual(book)) == pytest.approx(np.sort(np.repeat(_annual(deal), BOOK // N)))


# ---------------------------------------------------------------------------
# Map changes (#5, speed #0)
# ---------------------------------------------------------------------------


def test_map_change_reaches_the_other_tables_before_the_next_rollup(env):
    """A new peril changes the map. Siblings are refreshed after the upload, also for a second process."""
    from app.services.sim_sets import SimSetStore

    store, put, tag = env["store"], env["put"], env["tag"]
    ev = _events(N, 33)
    wind = ev["r"] < 3
    a = put(_deal(ev, f"sim-m3-ra-{tag}", [0.4, 0.2, 0.3, 0], 1, cat="AIR_RB", keep=wind), "AIR")
    b = put(_deal(ev, f"sim-m3-rb-{tag}", [0.15, 0.4, 0.25, 0], 2, cat="AIR_RB", keep=wind), "AIR")
    other = SimSetStore()
    first = _views(other, [a, b])
    _assert_combined_kept([a, b], first)

    c = put(_deal(ev, f"sim-m3-rc-{tag}", [0.05, 0.05, 0.05, 0.6], 3, cat="AIR_RB"), "AIR")
    builds = store._year_map_builds
    store.ensure_book_view(c.sim_set_id)
    assert store._year_map_builds == builds + 1
    assert store.wait_for_book_view_refresh(60)
    ctx = store._book_context("sim-synth-cat-v1-100k")
    assert all(store._stored_pointer(t.sim_set_id, ctx) for t in (a, b, c)), "nothing is left for the rollup to build"

    mine, theirs = _views(store, [a, b, c]), _views(other, [a, b, c])
    assert store._year_map_builds == builds + 1
    _assert_combined_kept([a, b, c], mine)
    for x, y in zip(mine, theirs):
        assert np.array_equal(x.trial_ids, y.trial_ids) and np.array_equal(x.losses, y.losses)
    assert not np.array_equal(first[0].trial_ids, mine[0].trial_ids)


def test_table_of_two_vendors_follows_when_a_parts_map_changes(env):
    from app.services.vendor_yelts import TickedRunSpec, ensure_merged_yelt_id

    store, put, tag = env["store"], env["put"], env["tag"]
    ev, ev2 = _events(N, 34), _events(5_000, 35, 9_000_000)
    wind = ev["r"] < 3
    a = put(_deal(ev, f"sim-m3-xa-{tag}", [0.4, 0.2, 0.3, 0], 1, cat="AIR_X", keep=wind), "AIR")
    b = put(_deal(ev, f"sim-m3-xb-{tag}", [0.2, 0.2, 0.3, 0], 2, cat="AIR_X", keep=wind), "AIR")
    r = put(_deal(ev2, f"sim-m3-xr-{tag}", [0, 0, 0, 0.3], 3, n=5_000, cat="RMS_X"), "RMS")
    runs = [TickedRunSpec(run_key=t.sim_set_id, vendor=v, sim_set_id=t.sim_set_id) for t, v in ((a, "AIR"), (r, "RMS"))]
    both = ensure_merged_yelt_id(store, "COMPOSITE", runs, align_cross_vendor_to_book=True)

    def check():
        got = store.get_book_yelts([both, a.sim_set_id, b.sim_set_id, r.sim_set_id])
        parts = _annual(got[a.sim_set_id]) + _annual(got[r.sim_set_id])
        assert _annual(got[both]) == pytest.approx(parts), "the merged table sits on the same book years as its parts"
        return got

    before = check()
    c = put(_deal(ev, f"sim-m3-xc-{tag}", [0.05, 0.05, 0.05, 0.6], 4, cat="AIR_X"), "AIR")
    store.ensure_book_view(c.sim_set_id)
    after = check()
    assert not np.array_equal(before[a.sim_set_id].trial_ids, after[a.sim_set_id].trial_ids)


# ---------------------------------------------------------------------------
# Keys and the report (#6, #9, security #5)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("keys", "master_keys", "want"),
    [
        (["CA-EQ"], ["US-CA-EQ", "US-FL-WS"], [[]]),  # Canada, not California
        (["CA-EQ", "FL-WS"], ["US-CA-EQ", "US-FL-WS"], [["US-CA-EQ"], ["US-FL-WS"]]),  # a list of states
        (["US-CA-EQ"], ["US-CA-EQ"], [["US-CA-EQ"]]),
        (["DE-WS"], ["US-DE-WS"], [[]]),  # Germany, not Delaware
        (["DE-WS"], ["EU-DE-WS", "US-DE-WS"], [["EU-DE-WS"]]),
        (["EU-UK-WS"], ["EU-DE-WS"], [[]]),  # two countries
        (["EU-WS"], ["EU-DE-WS", "EU-UK-WS"], [["EU-DE-WS", "EU-UK-WS"]]),
        (["MX-CA-EQ"], ["US-CA-EQ"], [[]]),
    ],
)
def test_keys_of_two_countries_are_not_tied(keys, master_keys, want):
    got = tm.resolve_master_links(keys, master_keys)
    assert [sorted(got[key][0]) for key in keys] == want


def test_report_says_when_a_client_region_moves_with_the_master(env):
    """No master key has this name, but the deal sits on a catalogue that is tied."""
    store, put, tag = env["store"], env["put"], env["tag"]
    wind_master = _annual(env["master"], [0, 1, 2])
    ev = _events(N, 55)
    wind = ev["r"] < 3
    named = put(_deal(ev, f"sim-m3-kn-{tag}", [0.4, 0.2, 0.3, 0], 1, cat="AIR_K", keep=wind), "AIR")
    client = put(
        _deal(ev, f"sim-m3-kc-{tag}", [0.3, 0.3, 0.3, 0], 2, cat="AIR_K", keep=wind, keys=["EAST-WS", "GULF-WS", "MID-WS", "WEST-EQ"]),
        "AIR",
    )
    _named, book = _views(store, [named, client])
    row = _tie(store, client.sim_set_id, "EAST-WS")
    assert row["match"] == "none" and row["appliedRho"] == 0.0
    # The rho is measured for the link group: the wind regions that share storms.
    real = _spearman(_annual(book, [0, 1, 2]), wind_master)
    assert real > 0.3
    as_reported = _spearman(_tied_alone(_annual(client, [0, 1, 2]), wind_master, row["achievedRho"], 3), wind_master)
    assert real == pytest.approx(as_reported, abs=0.03)
    assert "EAST-WS" not in store.book_view_info(client.sim_set_id)["keysNotTiedToMaster"]


def test_report_of_thousands_of_keys_stays_small(env):
    from app.services.master_catalog import describe_master_catalog

    store, put, tag = env["store"], env["put"], env["tag"]
    g = np.random.default_rng(4)
    n_keys, m = 5_000, 20_000
    keys = [f"ZONE-{i}-{'x' * 30}-WS" for i in range(n_keys)]
    table = _table(
        f"sim-m3-wide-{tag}", g.integers(1, N + 1, m), np.arange(m) * 3 + 11, g.integers(1, 366, m),
        np.arange(m) % n_keys, np.exp(g.normal(1, 1, m)), cat="AIR_WIDE", keys=keys,
    )
    put(table, "AIR")
    store.ensure_book_view(table.sim_set_id)
    info = store.book_view_info(table.sim_set_id)
    assert info["keyCount"] == n_keys and len(info["keys"]) == 60 and info["keysHidden"] == n_keys - 60
    assert info["keysNotTiedCount"] == n_keys and len(info["keysNotTiedToMaster"]) <= 60
    by_key = np.bincount(table.rp_ids, weights=table.losses, minlength=n_keys)
    assert {k["key"] for k in info["keys"]} == {keys[i] for i in np.argsort(by_key)[-60:]}
    views = describe_master_catalog(env["master"].sim_set_id).model_dump(by_alias=True)["bookViews"]
    row = next(v for v in views if v["simSetId"] == table.sim_set_id)
    assert len(json.dumps(row)) < 60_000
