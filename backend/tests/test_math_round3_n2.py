"""Shared book view, third round (F-026).

What must hold: the main region keeps its tie to the master when small regions compete for it;
two catalogues whose event ids follow the same numbering are not joined, one catalogue is;
a file shares a map with itself in every form it can take (reshaped, summed, at a share, one peril
of it), with few rows a year as with many, whatever its event ids; the upload order does not matter
on a very large table, nor for which tables rank the years; and a catalogue with many regional deals
does not rebuild its map on every upload.

The references are plain NumPy written in this file. They do not call the code under test.
An occurrence is the rows that share (trial_id, event_id, day_of_year).
"""

from __future__ import annotations

import uuid
from statistics import NormalDist

import numpy as np
import pytest

from app.engine import trial_map as tm
from app.engine.sim_generator import YeltTable

BOOK = 100_000
N = 10_000
_Z = np.array([NormalDist().inv_cdf((k + 0.5) / BOOK) for k in range(BOOK)])


def _table(t, e, d, r, loss, keys, *, n=N, sid="", cat="CAT") -> YeltTable:
    o = np.lexsort((r, e, d, t))
    sid = sid or f"sim-{uuid.uuid4().hex[:12]}"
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
        content_hash=uuid.uuid4().hex,
        region_peril_keys=list(keys),
    )


def _independent(seed, keys, per_year, log_mean, *, n=N, sid="", cat="CAT") -> YeltTable:
    """A table whose regions never share an event."""
    g = np.random.default_rng(seed)
    cols = []
    for r, (lam, mu) in enumerate(zip(per_year, log_mean)):
        k = int(g.poisson(lam * n))
        cols.append((g.integers(1, n + 1, k), g.integers(1, 366, k), np.full(k, r), np.exp(g.normal(mu, 1.3, k))))
    t, d, r, loss = (np.concatenate([c[i] for c in cols]) for i in range(4))
    return _table(t, seed * 10**9 + np.arange(t.size) * 11, d, r, loss, keys, n=n, sid=sid, cat=cat)


def _annual(t: YeltTable, key: str | None = None) -> np.ndarray:
    k = np.ones(t.losses.size, bool) if key is None else t.rp_ids == list(t.region_peril_keys).index(key)
    return np.bincount(t.trial_ids[k].astype(np.int64) - 1, weights=t.losses[k], minlength=t.num_trials)


def _aep(x, years) -> float:
    return float(np.sort(x)[::-1][round(x.size / years) - 1])


def _tvar(x, years) -> float:
    return float(np.sort(x)[::-1][: round(x.size / years)].mean())


def _largest_occurrence(tables) -> np.ndarray:
    cols = [np.concatenate([np.asarray(getattr(t, c), np.int64) for t in tables]) for c in ("trial_ids", "event_ids", "day_of_year")]
    occ, inv = np.unique(np.stack(cols, axis=1), axis=0, return_inverse=True)
    out = np.zeros(tables[0].num_trials)
    np.maximum.at(out, occ[:, 0] - 1, np.bincount(inv.ravel(), weights=np.concatenate([t.losses for t in tables])))
    return out


def _spearman(a, b) -> float:
    def ranks(x):
        _u, inv, c = np.unique(x, return_inverse=True, return_counts=True)
        end = np.cumsum(c)
        return ((end - c + end - 1) / 2.0)[inv]

    return float(np.corrcoef(ranks(a), ranks(b))[0, 1])


def _tied_alone(native, master, rho, seed) -> np.ndarray:
    """Annual losses on the book years when only this series is tied, by a Gaussian copula at rho."""
    g = np.random.default_rng(seed)
    x = np.repeat(native, BOOK // native.size)
    x = x[np.lexsort((g.random(BOOK), x))]
    rank = np.empty(BOOK, np.int64)
    rank[np.lexsort((g.random(BOOK), master))] = np.arange(BOOK)
    out = np.empty(BOOK)
    out[np.argsort(rho * _Z[rank] + np.sqrt(1 - rho * rho) * g.standard_normal(BOOK))] = x
    return out


def _assert_combined_kept(natives, books) -> None:
    a, b = sum(_annual(t) for t in natives), sum(_annual(t) for t in books)
    oa, ob = _largest_occurrence(natives), _largest_occurrence(books)
    for years in (50, 100, 250):
        assert _aep(b, years) == pytest.approx(_aep(a, years), rel=1e-9)
        assert _tvar(b, years) == pytest.approx(_tvar(a, years), rel=1e-9)
        assert _aep(ob, years) == pytest.approx(_aep(oa, years), rel=1e-9)


MASTER_KEYS = ["US-FL-WS", "US-TX-WS", "US-CA-EQ"]


@pytest.fixture(scope="module")
def master() -> YeltTable:
    return _independent(77, MASTER_KEYS, (0.5, 0.35, 0.25), (2.3, 2.3, 2.3), n=BOOK, sid="sim-n2-master", cat="RMS_N2")


@pytest.fixture(scope="module")
def book(master):
    """The store with this master chosen. Settings are put back afterwards."""
    from app.db.database import get_session
    from app.models.enums import ModelVendor, SimSetFormat
    from app.services.master_catalog import MasterCatalogSettings, get_master_catalog_settings, save_master_catalog_settings
    from app.services.sim_sets import SimSetStore

    store = SimSetStore()

    def put(t: YeltTable, vendor: str = "AIR") -> YeltTable:
        with get_session() as db:
            store._persist(db, t, SimSetFormat.YELT, is_industry=False, vendor=vendor)
            db.commit()
        return t

    before = get_master_catalog_settings()
    put(master, "RMS")
    save_master_catalog_settings(
        MasterCatalogSettings(master_catalog_vendor=ModelVendor.RMS, master_catalog_id=master.sim_set_id, default_overlap_rho=0.7)
    )
    store.invalidate_book_views_cache()
    try:
        yield store, put
    finally:
        store.wait_for_book_view_refresh(60)
        save_master_catalog_settings(before)
        store.invalidate_book_views_cache()


def _family_of(store, sid: str, n: int = N) -> dict:
    return next(f for f in store._read_families(n) if sid in f["members"])


def _views(store, tables) -> list[YeltTable]:
    got = store.get_book_yelts([t.sim_set_id for t in tables])
    return [got[t.sim_set_id] for t in tables]


# --- #0: the main region keeps its tie ------------------------------------------------------


@pytest.mark.parametrize("small", [3, 5])
def test_small_regions_do_not_weaken_the_tie_of_the_main_region(master, small):
    """California is about 90% of the deal. The other states have no key of their own in the master."""
    keys = ["US-CA-EQ", "US-WA-EQ", "US-OR-EQ", "US-NV-EQ", "US-MO-EQ", "US-AK-EQ"][: small + 1]
    quake = _annual(master, "US-CA-EQ")
    low = []
    for seed in (901, 902):
        deal = _independent(seed + small * 10, keys, [0.4] + [0.06] * small, [2.2] + [0.8] * small)
        native = _annual(deal, "US-CA-EQ")
        assert native.sum() > 0.8 * deal.losses.sum()
        year_map = tm.build_book_year_map([deal], master, default_overlap_rho=0.7)
        view = tm.map_cross_vendor_to_master(deal, master, default_overlap_rho=0.7, year_map=year_map)
        got = _annual(view, "US-CA-EQ")
        alone = [_tied_alone(native, quake, 0.7, 40 + k) for k in range(6)]
        assert _spearman(got, quake) == pytest.approx(np.mean([_spearman(x, quake) for x in alone[:2]]), abs=0.025)
        low.append(_tvar(quake + got, 250) / np.mean([_tvar(quake + x, 250) for x in alone]) - 1)
        rows = {k["key"]: k for k in tm.book_view_report(deal, year_map, master)["keys"]}
        assert rows["US-CA-EQ"]["achievedRho"] == pytest.approx(0.7, abs=0.03)
        # The small states pay, and the report says so: a tie at the stated rho gives the same rank
        # correlation. Groups beyond five are tied as one, and the figure is then for their sum.
        groups: dict[int, list[str]] = {}
        for key in keys[1:]:
            groups.setdefault(rows[key]["linkGroup"], []).append(key)
        for members in groups.values():
            stated = rows[members[0]]["achievedRho"]
            assert stated < 0.6
            own, placed = (sum(_annual(x, key) for key in members) for x in (deal, view))
            want = np.mean([_spearman(_tied_alone(own, quake, stated, 70 + k), quake) for k in range(3)])
            assert _spearman(placed, quake) == pytest.approx(want, abs=0.02)
    assert abs(np.mean(low)) < 0.04


# --- #1: ids that follow a rule are not proof, shared events are ----------------------------


def _counted(seed, rule, per_year=2.0):
    """One catalogue's events with ids made from the year and the number of the event in the year."""
    g = np.random.default_rng(seed)
    t = np.repeat(np.arange(1, N + 1), g.poisson(per_year, N))
    k = np.arange(t.size) - np.searchsorted(t, t) + 1
    return t, rule(t, k), g.integers(213, 305, t.size), np.exp(g.normal(1.8, 1.2, t.size))


RULES = {
    "year-first": lambda t, k: t * 1000 + k,
    "year-and-2-digits": lambda t, k: t * 100 + k,
    "year-last": lambda t, k: k * 1_000_000 + t,
}


@pytest.mark.parametrize("name", list(RULES))
def test_two_catalogues_with_the_year_in_the_event_id_stay_apart(book, master, name):
    store, put = book
    tabs = []
    for seed in (31, 32):
        t, e, d, loss = _counted(seed, RULES[name])
        tabs.append(put(_table(t, e, d, np.zeros(t.size, int), loss, ["US-FL-WS"], cat=f"AIR_V{seed}")))
    shared = len(set(zip(tabs[0].trial_ids.tolist(), tabs[0].event_ids.tolist(), tabs[0].day_of_year.tolist()))
                 & set(zip(tabs[1].trial_ids.tolist(), tabs[1].event_ids.tolist(), tabs[1].day_of_year.tolist())))
    assert shared >= 20  # by luck alone
    a, b = (_annual(v) for v in _views(store, tabs))
    assert tabs[1].sim_set_id not in _family_of(store, tabs[0].sim_set_id)["members"]
    wind = _annual(master, "US-FL-WS")
    ref = [[_tied_alone(_annual(t), wind, 0.7, 10 * k + j) for j, t in enumerate(tabs)] for k in range(4)]
    assert _spearman(a, b) == pytest.approx(np.mean([_spearman(*r) for r in ref[:2]]), abs=0.03)
    assert _tvar(a + b, 250) == pytest.approx(np.mean([_tvar(x + y, 250) for x, y in ref]), rel=0.05)


@pytest.mark.parametrize("name", list(RULES))
def test_two_deals_on_one_catalogue_with_such_ids_share_their_years(book, name):
    """The other way round: same ids and same days on a part of the events is real proof."""
    store, put = book
    t, e, d, loss = _counted(41, RULES[name])
    g = np.random.default_rng(42)
    tabs = []
    for _ in range(2):
        keep = g.random(t.size) < 0.3
        tabs.append(put(_table(t[keep], e[keep], d[keep], np.zeros(keep.sum(), int), loss[keep] * np.exp(g.normal(0, 0.3, keep.sum())), ["US-FL-WS"])))
    _assert_combined_kept(tabs, _views(store, tabs))


@pytest.mark.parametrize("loss_years", [0.6, 0.45, 0.1])
def test_year_as_event_id_on_day_one_is_not_proof(book, loss_years):
    store, put = book
    tabs = []
    for seed in (51, 52):
        g = np.random.default_rng(seed + int(100 * loss_years))
        t = np.flatnonzero(g.random(N) < loss_years) + 1
        tabs.append(put(_table(t, t, np.ones(t.size, int), np.zeros(t.size, int), np.exp(g.normal(2, 1.2, t.size)), ["US-FL-WS"])))
    views = _views(store, tabs)
    assert tabs[1].sim_set_id not in _family_of(store, tabs[0].sim_set_id)["members"]
    # Both follow the master, so they lean the same way. In one set of years they would not.
    assert _spearman(_annual(views[0]), _annual(views[1])) > 0.15


# --- #3: a file without event ids belongs with itself ---------------------------------------


def _upload(store, raw: str, name: str, region: str, peril: str) -> YeltTable:
    from app.services.lineage import LineageRegistry

    got = store.ingest_yelt_bytes(
        raw_bytes=raw.encode(), filename=f"{name}.csv", name=name, event_catalog_id="SYNTH_CAT_V1", num_trials=N,
        currency="USD", trial_col="trial_id", event_col="event_id", loss_col="loss_amount", day_col=None,
        region_peril_col=None, default_region_peril="", is_industry_catalog=False, lineage=LineageRegistry(persist=False),
        region=region, peril=peril, vendor="AIR", loss_unit="dollars", allow_non_seasonal_days=True,
    )
    return store.get_yelt(got.sim_set_id)


def _annual_file(seed: int, day: str, share: float) -> str:
    g = np.random.default_rng(seed)
    years = np.flatnonzero(g.random(N) < share) + 1
    losses = np.exp(g.normal(15, 1.2, years.size))
    if day == "one":
        return "Year,Day,Loss\n" + "\n".join(f"{y},1,{x:.2f}" for y, x in zip(years, losses))
    return "Year,Loss\n" + "\n".join(f"{y},{x:.2f}" for y, x in zip(years, losses))


@pytest.mark.parametrize("day", ["one", "filled in"])
def test_file_without_event_ids_shares_its_years_with_itself(book, day):
    from app.services.vendor_yelts import TickedRunSpec, ensure_merged_yelt_id

    store, _put = book
    seed = 600 if day == "one" else 610
    raw = _annual_file(seed, day, 0.6)
    a, b = (_upload(store, raw, f"n2-{day[:3]}-{k}", "US-FL", "WS") for k in "ab")
    _assert_combined_kept([a, b], _views(store, [a, b]))
    # A deal built from that file and a quake file.
    quake = _upload(store, _annual_file(seed + 1, day, 0.3), f"n2-{day[:3]}-q", "US-CA", "EQ")
    both = ensure_merged_yelt_id(
        store, "AIR", [TickedRunSpec(run_key=x.sim_set_id, vendor="AIR", sim_set_id=x.sim_set_id) for x in (a, quake)]
    )
    _assert_combined_kept([a, store.get_yelt(both)], _views(store, [a, store.get_yelt(both)]))
    # Another file of the same kind has nothing in common with it.
    other = _upload(store, _annual_file(seed + 2, day, 0.6), f"n2-{day[:3]}-o", "US-FL", "WS")
    _views(store, [other])
    assert a.sim_set_id not in _family_of(store, other.sim_set_id)["members"]


# --- one catalogue in many forms ------------------------------------------------------------


@pytest.mark.parametrize("rows", [12, 4])
@pytest.mark.parametrize("ids", ["rule", "real"])
def test_few_rows_a_year_on_fixed_days_are_one_catalogue(book, rows, ids):
    """A monthly or quarterly file. Every row sits on the same day in every year, so days prove nothing."""
    store, put = book
    g = np.random.default_rng(700 + rows)
    t, k = np.repeat(np.arange(1, N + 1), rows), np.tile(np.arange(1, rows + 1), N)
    d, loss, zeros = k * (360 // rows) - 15, np.exp(g.normal(1, 1.3, t.size)), np.zeros(t.size, int)
    e = t * 100 + k if ids == "rule" else 10**12 + rows * 10**10 + g.permutation(t.size) * 7
    a = put(_table(t, e, d, zeros, loss, ["US-FL-WS"]))
    if ids == "rule":  # only the losses can tell: the same ones at another share
        b = put(_table(t, e, d, zeros, loss * 0.4, ["US-FL-WS"]))
        other = put(_table(t, e, d, zeros, np.exp(g.normal(1, 1.3, t.size)), ["US-FL-WS"]))
    else:  # another cedant
        b = put(_table(t, e, d, zeros, loss * np.exp(g.normal(0, 0.5, t.size)), ["US-FL-WS"]))
        other = put(_table(t, e + 10**9 * 8, d, zeros, loss, ["US-FL-WS"]))
    _assert_combined_kept([a, b], _views(store, [a, b]))
    _views(store, [other])
    assert other.sim_set_id not in _family_of(store, a.sim_set_id)["members"]


def test_tables_made_from_a_table_keep_its_years(book):
    """Reshape, regional sum, 35% share and one peril of a file whose ids and days say nothing."""
    from app.services.lineage import LineageRegistry
    from app.services.vendor_yelts import TickedRunSpec, ensure_merged_yelt_id

    store, put = book
    t, e, d, loss = _counted(710, RULES["year-first"])
    g = np.random.default_rng(711)
    part, quake = g.random(t.size), g.random(t.size) < 0.4
    # Wind events hit two states. Quakes have Day = 1, as have all rows.
    wind = ~quake
    cols = [np.concatenate(c) for c in (
        (t[wind], t[wind], t[quake]), (e[wind], e[wind], e[quake]),
        (np.zeros(wind.sum(), int), np.ones(wind.sum(), int), np.full(quake.sum(), 2)),
        (loss[wind] * part[wind], loss[wind] * (1 - part[wind]), loss[quake]),
    )]
    day = np.ones(cols[0].size, int)
    whole = put(_table(cols[0], cols[1], day, cols[2], cols[3], MASTER_KEYS))

    def made(table: YeltTable) -> YeltTable:
        store.register_derived(table, LineageRegistry(persist=False), breadcrumb=[], parameters={}, source_sim_set_id=whole.sim_set_id)
        return table

    bent = made(_table(cols[0], cols[1], day, cols[2], cols[3] ** 1.1, MASTER_KEYS))
    summed = made(_table(t[wind], e[wind], np.ones(wind.sum(), int), np.zeros(wind.sum(), int), loss[wind], ["US-FL-WS"]))
    masked = store.get_yelt(ensure_merged_yelt_id(
        store, "AIR", [TickedRunSpec(run_key="r", vendor="AIR", sim_set_id=whole.sim_set_id, perils=frozenset({"EQ"}))]
    ))
    assert masked.losses.size == quake.sum()
    share = put(_table(cols[0], cols[1], day, cols[2], cols[3] * 0.35, MASTER_KEYS))  # a file of its own
    for other in (bent, summed, masked, share):
        _assert_combined_kept([whole, other], _views(store, [whole, other]))


@pytest.mark.parametrize("per_year", [5, 25, 40])
def test_unrelated_busy_catalogues_with_counted_ids_stay_apart(per_year):
    """Many events a year give many rows that agree on year, number and day by luck."""
    tabs = []
    for seed in (720, 721):
        t, e, d, loss = _counted(seed + per_year, RULES["year-first"], per_year)
        d = d[np.lexsort((d, t))]  # events are numbered in the order of the year
        tabs.append(_table(t, e, d, np.zeros(t.size, int), loss, ["US-FL-WS"]))
    sketch, complete = tm.occurrence_sketch(tabs[0])
    probe = tm.OccurrenceProbe(tabs[1])
    assert probe.ids_follow_a_rule
    assert not probe.same_catalogue(sketch, complete)
    assert tm.OccurrenceProbe(tabs[0]).same_catalogue(sketch, complete)


def test_losses_of_large_unrelated_files_do_not_agree_by_luck():
    """750,000 losses a file: some ratio of two losses always comes up many times by luck. Days are all 1."""
    years = 50_000

    def sample(t, k, loss):
        one = np.ones(t.size, int)
        return tm.OccurrenceProbe(_table(t, t * 1000 + k, one, one - 1, loss, ["US-FL-WS"], n=years)).loss_sample()

    files = []
    for j in (5, 6):
        g = np.random.default_rng([1, j])
        t = np.repeat(np.arange(1, years + 1), g.poisson(15.0, years))
        k = np.arange(t.size) - np.searchsorted(t, t) + 1
        files.append((t, k, np.exp(g.normal(11.0, 1.9, t.size))))
    a, b = (sample(*f) for f in files)
    assert not tm.same_losses(a, b)
    assert not tm.same_losses(b, a)
    # The same file at a 35% share, and a hundredth part of it, are still found.
    t, k, loss = files[0]
    part = np.random.default_rng(3).random(t.size) < 0.01
    for other in (sample(t, k, loss * 0.35), sample(t[part], k[part], loss[part])):
        assert tm.same_losses(a, other)
        assert tm.same_losses(other, a)


def test_which_tables_rank_does_not_depend_on_the_upload_order(book, master):
    """Four wind deals with a small quake region each, and a California deal: first or last."""
    store, put = book
    keys = ["US-FL-WS", "US-GA-WS", "US-CA-EQ", "US-WA-EQ", "US-OR-EQ", "US-NV-EQ", "US-UT-EQ"]
    g = np.random.default_rng(730)
    k = g.poisson(0.6 * N)
    t, d, loss = g.integers(1, N + 1, k), g.integers(150, 330, k), np.exp(g.normal(2, 1.3, k))
    found = []
    for turn, california_first in enumerate((True, False)):
        first = (730 + turn) * 10**10
        deals = []
        for j in range(5):
            r = np.random.default_rng(740 + j)
            m = int(r.poisson((0.05 if j < 4 else 0.3) * N))
            own = (r.integers(1, N + 1, m), first + (j + 1) * 10**8 + np.arange(m) * 3, r.integers(1, 366, m), np.exp(r.normal(1.8 if j < 4 else 2.3, 1.3, m)))
            size = (0.5 if j < 4 else 0.1) * loss * r.uniform(0.5, 1.5, k)
            deals.append(_table(*[np.concatenate(x) for x in (
                (t, t, own[0]), (first + np.arange(k) * 7,) * 2 + (own[1],), (d, d, own[2]),
                (np.zeros(k, int), np.ones(k, int), np.full(m, 3 + j if j < 4 else 2)), (size * 0.7, size * 0.3, own[3]),
            )], keys, sid=f"sim-n2-rank-{turn}-{j}"))
        for j in (4, 0, 1, 2, 3) if california_first else range(5):
            put(deals[j])
            store.ensure_book_view(deals[j].sim_set_id)
        store.wait_for_book_view_refresh(60)
        view = _views(store, [deals[4]])[0]
        family = _family_of(store, deals[4].sim_set_id)
        found.append({(key[-2][-1], key[-1]) for key in family["ranking"]})
        tie = {x["key"]: x["achievedRho"] for x in store.book_view_info(deals[4].sim_set_id)["keys"]}["US-CA-EQ"]
        # The small quake regions keep some of the room: California ends up to 0.05 short of 0.70.
        assert tie == pytest.approx(0.7, abs=0.05)
        quake, mine = _annual(master, "US-CA-EQ"), _annual(deals[4], "US-CA-EQ")
        alone = [_tied_alone(mine, quake, 0.7, 50 + i) for i in range(4)]
        assert _spearman(_annual(view, "US-CA-EQ"), quake) == pytest.approx(np.mean([_spearman(x, quake) for x in alone]), abs=0.05)
        assert _tvar(quake + _annual(view, "US-CA-EQ"), 250) == pytest.approx(np.mean([_tvar(quake + x, 250) for x in alone]), rel=0.05)
    assert found[0] == found[1]


def test_two_copies_of_a_table_rank_the_years_together(master):
    """Same annual losses twice: no upload may fail on it, at any rho."""
    a = _independent(750, MASTER_KEYS, (0.5, 0.3, 0.2), (2, 2, 2))
    b = _table(a.trial_ids, a.event_ids, a.day_of_year, a.rp_ids, a.losses, MASTER_KEYS)
    for rho in (0.7, 0.97):
        year_map = tm.build_book_year_map([a, b], master, default_overlap_rho=rho)
        target = tm.master_target(master, BOOK, ["US-FL-WS"])
        assert tm.achieved_rho(_annual(a, "US-FL-WS"), year_map.source_year_for_dest, target) == pytest.approx(rho, abs=0.03)


# --- #4: very large table, either upload order ----------------------------------------------


@pytest.mark.parametrize("large_first", [True, False])
def test_few_shared_storms_are_found_in_a_very_large_table(large_first):
    """A million occurrences against 1,200, of which 200 are shared. Nothing shared is not enough."""
    n, m = BOOK, 1_000_000
    g = np.random.default_rng(7)

    def rows(k, first):
        return g.integers(1, n + 1, k), first + np.arange(k) * 5, g.integers(1, 366, k), np.exp(g.normal(1, 1, k))

    storms, other, own, stranger = rows(200, 10**11), rows(m, 2 * 10**11), rows(1_000, 3 * 10**11), rows(1_200, 4 * 10**11)
    join = lambda a, b: [np.concatenate((x, y)) for x, y in zip(a, b)]  # noqa: E731
    make = lambda c: _table(c[0], c[1], c[2], np.zeros(c[0].size, int), c[3], ["US-FL-WS"], n=n)  # noqa: E731
    large, little, unrelated = make(join(storms, other)), make(join(storms, own)), make(stranger)
    first, second = (large, little) if large_first else (little, large)
    sketch, complete = tm.occurrence_sketch(first)
    assert tm.OccurrenceProbe(second).same_catalogue(sketch, complete)
    first, second = (large, unrelated) if large_first else (unrelated, large)
    sketch, complete = tm.occurrence_sketch(first)
    assert not tm.OccurrenceProbe(second).same_catalogue(sketch, complete)


# --- #2: many regional deals on one catalogue -----------------------------------------------


def test_regional_deals_do_not_rebuild_the_map_on_every_upload(book):
    """Ten deals, each with a 30% window of one catalogue. Counts of work, not seconds."""
    store, put = book
    n = N
    g = np.random.default_rng(3)
    k, q = g.poisson(1.3 * n), g.poisson(0.25 * n)
    t, d = g.integers(1, n + 1, k + q), g.integers(1, 366, k + q)
    e, r = np.arange(k + q) * 13 + 7 * 10**9, np.concatenate((g.integers(0, 2, k), np.full(q, 2)))
    place, size = g.random(k + q), np.exp(g.normal(2, 1.2, k + q))
    before = store._year_map_builds
    tabs, after = [], []
    for _ in range(10):
        keep = np.abs((place - g.random() + 0.5) % 1 - 0.5) < 0.15
        tabs.append(put(_table(t[keep], e[keep], d[keep], r[keep], size[keep] * np.exp(g.normal(0, 0.3, keep.sum())), MASTER_KEYS)))
        store.ensure_book_view(tabs[-1].sim_set_id)
        after.append(store._year_map_builds - before)
    store.wait_for_book_view_refresh(60)
    assert after[-1] <= 6
    assert after[-1] == after[5]  # once enough tables rank the years, an upload builds no map
    family = _family_of(store, tabs[0].sim_set_id)
    assert {x.sim_set_id for x in tabs} <= set(family["members"])
    per_target: dict[tuple, int] = {}
    links = {x.sim_set_id: tm.table_links(x, store.get_yelt("sim-n2-master")) for x in tabs}
    for key in family["ranking"]:
        target = tuple(links[key[-2]].ties[key[-1]].master_keys)
        per_target[target] = per_target.get(target, 0) + 1
    assert max(per_target.values()) <= tm.MAX_RANKS_PER_REGION
    _assert_combined_kept(tabs, _views(store, tabs))


# --- retro covers: the faster loop gives the same amounts -----------------------------------


def test_retro_cover_batch_matches_plain_numpy():
    engine = pytest.importorskip("roaring_lion_engine")
    g = np.random.default_rng(5)
    n = 2_000
    t = np.sort(g.integers(1, n + 1, 20_000)).astype(np.uint32)
    loss = np.exp(g.normal(0, 1.5, t.size))
    covers = [(0.5, 5.0, 8.0), (3.0, 20.0, 25.0), (0.0, 1.0, 1e9), (1.0, 0.0, 5.0)]
    got = engine.eval_retro_cat_xl_batch(t, loss, n, covers)
    for (attach, limit, cap), x in zip(covers, got):
        want = np.minimum(np.bincount(t.astype(np.int64) - 1, weights=np.clip(loss - attach, 0, limit), minlength=n), cap)
        np.testing.assert_allclose(np.asarray(x), want, rtol=1e-12, atol=1e-9)
    for bad in (0, n + 1):
        with pytest.raises(ValueError):
            engine.eval_retro_cat_xl_batch(np.array([1, bad], np.uint32), np.ones(2), n, covers)
