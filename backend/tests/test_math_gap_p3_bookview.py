"""Book view gaps (F-026): one year map per vendor catalogue, and what follows from it.

Every number checked here is compared with a plain Python / NumPy reference written in
this file. The references do not call the code under test.

Occurrence rule used in every table built here: rows of one occurrence share
(trial_id, event_id, day_of_year) and the table is sorted by (trial, day, event id).
"""

from __future__ import annotations

import time
import uuid
from statistics import NormalDist

import numpy as np
import pytest

from app.engine import trial_map as tm
from app.engine.sim_generator import YeltTable

HOUSE = ["US-FL-WS", "US-SE-WS", "US-TX-WS", "US-CA-EQ"]
WIND = (0, 1, 2)
QUAKE = 3


# ---------------------------------------------------------------------------
# Table builders
# ---------------------------------------------------------------------------


def _catalogue(
    sid: str,
    n: int,
    seed: int,
    *,
    keys: list[str] | None = None,
    cat: str | None = None,
    lam_ws: float = 0.7,
    lam_eq: float = 0.12,
    with_quake: bool = True,
) -> YeltTable:
    """Wind events hit one to three wind regions (one row per region, same trial, event, day).

    Quake events hit one region. Many trials are empty and many hold several events.
    """
    r = np.random.default_rng(seed)
    n_wind = r.poisson(lam_ws, n)
    ev_trial = np.repeat(np.arange(1, n + 1), n_wind)
    ne = len(ev_trial)
    total = r.lognormal(3.0, 1.3, ne)
    day = r.integers(152, 334, ne)
    n_reg = r.integers(1, len(WIND) + 1, ne)
    pick = np.argsort(r.random((ne, len(WIND))), axis=1)
    weight = r.dirichlet(np.ones(len(WIND)), ne)
    used = np.where(np.arange(len(WIND))[None, :] < n_reg[:, None], weight, 0.0)
    denom = used.sum(axis=1)
    t_parts, e_parts, d_parts, r_parts, l_parts = [], [], [], [], []
    eid = np.arange(1, ne + 1)
    for j in range(len(WIND)):
        m = n_reg > j
        t_parts.append(ev_trial[m])
        e_parts.append(eid[m])
        d_parts.append(day[m])
        r_parts.append(np.asarray(WIND)[pick[m, j]])
        l_parts.append(total[m] * weight[m, j] / denom[m])
    if with_quake:
        n_q = r.poisson(lam_eq, n)
        q_trial = np.repeat(np.arange(1, n + 1), n_q)
        nq = len(q_trial)
        t_parts.append(q_trial)
        e_parts.append(np.arange(ne + 1, ne + nq + 1))
        d_parts.append(r.integers(1, 366, nq))
        r_parts.append(np.full(nq, QUAKE))
        l_parts.append(r.lognormal(3.6, 1.5, nq))
    t = np.concatenate(t_parts).astype(np.uint32)
    e = np.concatenate(e_parts).astype(np.uint64)
    d = np.concatenate(d_parts).astype(np.uint16)
    rp = np.concatenate(r_parts).astype(np.int32)
    loss = np.concatenate(l_parts).astype(np.float64)
    order = np.lexsort((rp, e, d, t))
    return YeltTable(
        sim_set_id=sid,
        name=sid,
        event_catalog_id=cat or f"CAT-{sid}",
        num_trials=n,
        currency="USD",
        trial_ids=t[order],
        event_ids=e[order],
        day_of_year=d[order],
        rp_ids=rp[order],
        losses=loss[order],
        content_hash=f"h-{sid}",
        region_peril_keys=list(keys or HOUSE),
    )


def _cedant(cat: YeltTable, sid: str, shares: list[float], seed: int, sigma: float = 0.3) -> YeltTable:
    """A cedant's losses on the vendor catalogue: same trials and event ids, its own share per region."""
    r = np.random.default_rng(seed)
    factor = np.asarray(shares, dtype=np.float64)[cat.rp_ids] * r.lognormal(0.0, sigma, len(cat.losses))
    return YeltTable(
        sim_set_id=sid,
        name=sid,
        event_catalog_id=cat.event_catalog_id,
        num_trials=cat.num_trials,
        currency="USD",
        trial_ids=cat.trial_ids.copy(),
        event_ids=cat.event_ids.copy(),
        day_of_year=cat.day_of_year.copy(),
        rp_ids=cat.rp_ids.copy(),
        losses=cat.losses * factor,
        content_hash=f"h-{sid}",
        region_peril_keys=list(cat.region_peril_keys or HOUSE),
    )


def _rows_where(table: YeltTable, mask: np.ndarray, sid: str) -> YeltTable:
    return YeltTable(
        sim_set_id=sid,
        name=sid,
        event_catalog_id=table.event_catalog_id,
        num_trials=table.num_trials,
        currency=table.currency,
        trial_ids=table.trial_ids[mask].copy(),
        event_ids=table.event_ids[mask].copy(),
        day_of_year=table.day_of_year[mask].copy(),
        rp_ids=table.rp_ids[mask].copy(),
        losses=table.losses[mask].copy(),
        content_hash=f"h-{sid}",
        region_peril_keys=list(table.region_peril_keys or HOUSE),
    )


def _rekey(table: YeltTable, keys: list[str], sid: str) -> YeltTable:
    out = _rows_where(table, np.ones(len(table.losses), dtype=bool), sid)
    out.region_peril_keys = list(keys)
    return out


# ---------------------------------------------------------------------------
# Brute-force references (plain NumPy / Python, no product code)
# ---------------------------------------------------------------------------


def _annual(table: YeltTable, rps: tuple[int, ...] | None = None) -> np.ndarray:
    out = np.zeros(int(table.num_trials))
    for t, rp, loss in zip(table.trial_ids.tolist(), table.rp_ids.tolist(), table.losses.tolist()):
        if rps is None or rp in rps:
            out[t - 1] += loss
    return out


def _rp_quantile(x: np.ndarray, return_period: float) -> float:
    """Loss exceeded once in `return_period` years: the k-th largest year, k = years / return period."""
    xs = np.sort(x)[::-1]
    k = max(1, int(round(len(x) / return_period)))
    return float(xs[k - 1])


def _tvar(x: np.ndarray, return_period: float) -> float:
    xs = np.sort(x)[::-1]
    k = max(1, int(round(len(x) / return_period)))
    return float(xs[:k].mean())


def _occurrence_max(tables: list[YeltTable], n: int) -> np.ndarray:
    """Per trial, the largest occurrence total over all tables. Occurrence = (trial, event, day)."""
    total: dict[tuple[int, int, int], float] = {}
    for tb in tables:
        for t, e, d, loss in zip(
            tb.trial_ids.tolist(), tb.event_ids.tolist(), tb.day_of_year.tolist(), tb.losses.tolist()
        ):
            key = (t, e, d)
            total[key] = total.get(key, 0.0) + loss
    out = np.zeros(n)
    for (t, _e, _d), loss in total.items():
        if loss > out[t - 1]:
            out[t - 1] = loss
    return out


def _avg_ranks(x: np.ndarray) -> np.ndarray:
    _u, inv, cnt = np.unique(np.asarray(x, dtype=np.float64), return_inverse=True, return_counts=True)
    end = np.cumsum(cnt)
    start = end - cnt
    return ((start + end + 1) / 2.0)[inv]


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.corrcoef(_avg_ranks(a), _avg_ranks(b))[0, 1])


def _reference_copula_spearman(native_annual: np.ndarray, target: np.ndarray, rho: float, seed: int) -> float:
    """Rank tie a Gaussian copula at `rho` gives between a short table and a master target.

    Own construction: repeat native years to book length, give every book year the score
    rho * z(target rank, ties broken at random) + sqrt(1 - rho^2) * noise, hand out the
    native years in score order, then measure the rank correlation with the target.
    """
    book = len(target)
    slots = np.repeat(native_annual, book // len(native_annual))
    rng = np.random.default_rng(seed)
    order = np.lexsort((rng.random(book), target))
    rank = np.empty(book)
    rank[order] = np.arange(book)
    inv = NormalDist().inv_cdf
    z = np.asarray([inv((r + 0.5) / book) for r in rank.tolist()])
    score = rho * z + np.sqrt(max(0.0, 1.0 - rho * rho)) * rng.standard_normal(book)
    placed = np.empty(book)
    placed[np.argsort(score, kind="stable")] = np.sort(slots)
    return _spearman(placed, target)


def _brute_groups(trials, events, days, rps, use_days: bool) -> list[list[int]]:
    """Connected sets of region-perils that share an occurrence, by plain dict and union-find."""
    by_occ: dict[tuple, set[int]] = {}
    for t, e, d, rp in zip(trials.tolist(), events.tolist(), days.tolist(), rps.tolist()):
        by_occ.setdefault((t, e, d) if use_days else (t, e), set()).add(rp)
    parent = {rp: rp for rp in set(rps.tolist())}

    def find(x: int) -> int:
        while parent[x] != x:
            x = parent[x]
        return x

    for members in by_occ.values():
        members = sorted(members)
        for other in members[1:]:
            ra, rb = find(members[0]), find(other)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for rp in sorted(parent):
        groups.setdefault(find(rp), []).append(rp)
    return [sorted(v) for _k, v in sorted(groups.items())]


def _event_year_keys(table: YeltTable) -> set[tuple[int, int, int]]:
    return set(zip(table.trial_ids.tolist(), table.event_ids.tolist(), table.day_of_year.tolist()))


# ---------------------------------------------------------------------------
# 1. Tables on one vendor catalogue use ONE year map
# ---------------------------------------------------------------------------

N_SHORT = 2_000
BOOK = 20_000


@pytest.fixture(scope="module")
def master() -> YeltTable:
    return _catalogue("master-20k", BOOK, 101)


@pytest.fixture(scope="module")
def two_cedants() -> tuple[YeltTable, YeltTable]:
    cat = _catalogue("vendor-x", N_SHORT, 202, cat="VENDOR_X")
    c1 = _cedant(cat, "ced-1", [0.10, 0.04, 0.02, 0.05], 11)
    c2 = _cedant(cat, "ced-2", [0.07, 0.06, 0.03, 0.04], 12)
    return c1, c2


def test_same_catalogue_tables_share_one_year_map_and_combined_tail_is_exact(master, two_cedants):
    c1, c2 = two_cedants
    year_map = tm.build_book_year_map([c1], master, book_trials=BOOK, catalogue_key="AIR|VENDOR_X|2000")
    b1 = tm.map_cross_vendor_to_master(c1, master, book_trials=BOOK, year_map=year_map)
    b2 = tm.map_cross_vendor_to_master(c2, master, book_trials=BOOK, year_map=year_map)

    # Reference build of the second cedant's book view from the map alone: book year d
    # holds exactly the rows of native year source_year_for_dest[d], in native order.
    rows_by_year: dict[int, list[int]] = {}
    for i, t in enumerate(c2.trial_ids.tolist()):
        rows_by_year.setdefault(t, []).append(i)
    exp_t, exp_i = [], []
    for d, src in enumerate(year_map.source_year_for_dest.tolist(), start=1):
        for i in rows_by_year.get(src + 1, []):
            exp_t.append(d)
            exp_i.append(i)
    exp_i_arr = np.asarray(exp_i, dtype=np.int64)
    assert np.array_equal(b2.trial_ids, np.asarray(exp_t, dtype=np.uint32))
    assert np.array_equal(b2.event_ids, c2.event_ids[exp_i_arr])
    assert np.array_equal(b2.day_of_year, c2.day_of_year[exp_i_arr])
    assert np.array_equal(b2.rp_ids, c2.rp_ids[exp_i_arr])
    assert np.array_equal(b2.losses, c2.losses[exp_i_arr])

    # Every native year is used the same number of times (2,000 divides 20,000).
    assert np.array_equal(np.bincount(year_map.source_year_for_dest, minlength=N_SHORT), np.full(N_SHORT, 10))

    # The same event sits in the same book year for both cedants.
    k1, k2 = _event_year_keys(b1), _event_year_keys(b2)
    assert len(k1 & k2) / len(k1) == 1.0

    # Native rank correlation between the cedants is kept.
    a1, a2 = _annual(c1), _annual(c2)
    x1, x2 = _annual(b1), _annual(b2)
    assert _spearman(x1, x2) == pytest.approx(_spearman(a1, a2), abs=1e-9)

    # Combined AEP, TVaR and per-occurrence OEP equal the native combined table.
    native_total, book_total = a1 + a2, x1 + x2
    native_occ, book_occ = _occurrence_max([c1, c2], N_SHORT), _occurrence_max([b1, b2], BOOK)
    for rp in (100, 250):
        assert _rp_quantile(book_total, rp) == pytest.approx(_rp_quantile(native_total, rp), rel=1e-12)
        assert _tvar(book_total, rp) == pytest.approx(_tvar(native_total, rp), rel=1e-12)
        assert _rp_quantile(book_occ, rp) == pytest.approx(_rp_quantile(native_occ, rp), rel=1e-12)
    assert book_total.mean() == pytest.approx(native_total.mean(), rel=1e-12)

    # Without the shared map (each table mapped on its own) the events come apart. This is
    # the fault that was reported; it shows the shared map is what fixes it.
    lone = tm.map_cross_vendor_to_master(c2, master, book_trials=BOOK)
    assert len(k1 & _event_year_keys(lone)) / len(k1) < 0.05


def test_tables_on_different_catalogues_keep_the_configured_overlap_rho(master):
    """Each catalogue's wind is tied to the master's wind at rho; rho 0 leaves them unrelated."""
    x = _catalogue("cat-x", N_SHORT, 301, with_quake=False)
    y = _catalogue("cat-y", N_SHORT, 302, with_quake=False)
    master_wind = _annual(master, WIND)
    got = {}
    for table in (x, y):
        book = tm.map_cross_vendor_to_master(table, master, book_trials=BOOK, default_overlap_rho=0.70)
        got[table.sim_set_id] = _annual(book)
        reference = np.mean([_reference_copula_spearman(_annual(table), master_wind, 0.70, s) for s in (1, 2, 3)])
        assert _spearman(got[table.sim_set_id], master_wind) == pytest.approx(reference, abs=0.03)
        assert reference > 0.5
    # Two catalogues, each tied to the master at 0.7, are tied to each other through it.
    assert 0.2 < _spearman(got["cat-x"], got["cat-y"]) < 0.6

    free = tm.map_cross_vendor_to_master(x, master, book_trials=BOOK, default_overlap_rho=0.0)
    assert abs(_spearman(_annual(free), master_wind)) < 0.04


def test_rho_one_fills_master_zero_years_at_random_not_by_trial_number():
    """At rho 1.0 years where the master has no loss must not be filled in trial order."""
    quake_only = _catalogue("m-quake", BOOK, 401, lam_ws=0.0, lam_eq=0.15)
    a = _catalogue("a-quake", N_SHORT, 402, lam_ws=0.0, lam_eq=0.3)
    book = tm.map_cross_vendor_to_master(a, quake_only, book_trials=BOOK, default_overlap_rho=1.0)
    m_annual = _annual(quake_only)
    zero_years = np.flatnonzero(m_annual == 0.0)
    assert zero_years.size > 0.8 * BOOK
    x = _annual(book)
    assert abs(_spearman(x[zero_years], zero_years.astype(float))) < 0.05
    # The tie itself is as tight as ranks allow: the largest book years sit on master loss years.
    top = np.argsort(-x, kind="stable")[: int(0.05 * BOOK)]
    assert np.all(m_annual[top] > 0.0)


# ---------------------------------------------------------------------------
# 3. Region names without a country prefix
# ---------------------------------------------------------------------------

CLIENT_REGIONS = {
    "US-GULF": ["US-TX", "US-AL", "US-MS"],
    "US-SOUTHEAST": ["US-SE", "US-GA"],
}


def test_region_keys_resolve_through_the_client_region_mapping():
    master_keys = ["US-FL-WS", "US-SE-WS", "US-TX-WS", "US-CA-EQ"]
    links = tm.resolve_master_links(
        ["GULF-WS", "Gulf-WS", "US_GULF_WS", "US-GULF-WS", "SOUTHEAST-WS", "TX-WS", "US-FL-WS", "US-HI-WS", "AU-QLD-WS", "GULF-EQ"],
        master_keys,
        CLIENT_REGIONS,
    )
    # GULF covers TX, AL, MS: of those only TX is a master region.
    assert links["GULF-WS"] == (["US-TX-WS"], tm.MATCH_REGION_MAPPING)
    assert links["US-GULF-WS"] == (["US-TX-WS"], tm.MATCH_REGION_MAPPING)
    # Lower case and underscores are the same key.
    assert tm.normalise_rp_key("Gulf-WS") == "GULF-WS"
    assert tm.normalise_rp_key("US_GULF_WS") == "US-GULF-WS"
    # A client region that covers a master region.
    assert links["SOUTHEAST-WS"] == (["US-SE-WS"], tm.MATCH_REGION_MAPPING)
    # A state-level key under a master region the client defined: Georgia sits in US-SE.
    state = tm.resolve_master_links(["US-GA-WS", "GA-WS"], master_keys, {"US-SE": ["US-GA", "US-SC"]})
    assert state["US-GA-WS"] == (["US-SE-WS"], tm.MATCH_REGION_MAPPING)
    assert state["GA-WS"] == (["US-SE-WS"], tm.MATCH_REGION_MAPPING)
    # A bare state name equals the master key once the country part is dropped.
    assert links["TX-WS"][0] == ["US-TX-WS"]
    assert links["US-FL-WS"] == (["US-FL-WS"], tm.MATCH_EXACT)
    # Known country, region not on the master: the long-standing same-country same-peril proxy.
    assert links["US-HI-WS"] == (["US-FL-WS", "US-SE-WS", "US-TX-WS"], tm.MATCH_COUNTRY_PERIL)
    # Other country, or a peril the overlapped master region does not carry: no tie.
    assert links["AU-QLD-WS"] == ([], tm.MATCH_NONE)
    assert links["GULF-EQ"] == ([], tm.MATCH_NONE)

    # Without a client mapping a bare region name cannot be placed. It is reported, not guessed.
    bare = tm.resolve_master_links(["GULF-WS", "TEXAS-WS"], master_keys, None)
    assert bare["GULF-WS"] == ([], tm.MATCH_NONE)
    assert bare["TEXAS-WS"] == ([], tm.MATCH_NONE)


def test_client_named_regions_are_tied_to_the_master_and_untied_keys_are_reported(master):
    wind = _catalogue("client-wind", N_SHORT, 501, with_quake=False)
    named = _rekey(wind, ["FLORIDA-WS", "SOUTHEAST-WS", "GULF-WS", "US-CA-EQ"], "client-named")
    regions = {"US-FLORIDA": ["US-FL"], "US-SOUTHEAST": ["US-SE"], "US-GULF": ["US-TX", "US-AL", "US-MS"]}
    master_wind = _annual(master, WIND)

    ym = tm.build_book_year_map([named], master, book_trials=BOOK, region_members=regions)
    book = tm.map_cross_vendor_to_master(named, master, book_trials=BOOK, year_map=ym)
    reference = np.mean([_reference_copula_spearman(_annual(named), master_wind, 0.70, s) for s in (4, 5, 6)])
    assert _spearman(_annual(book), master_wind) == pytest.approx(reference, abs=0.03)
    report = tm.book_view_report(named, ym, master, region_members=regions)
    by_key = {row["key"]: row for row in report["keys"]}
    assert by_key["GULF-WS"]["masterKeys"] == ["US-TX-WS"]
    assert by_key["GULF-WS"]["match"] == tm.MATCH_REGION_MAPPING
    assert by_key["GULF-WS"]["appliedRho"] == pytest.approx(0.70)
    assert report["keysNotTiedToMaster"] == []

    # Same table, no client mapping: not tied, and every such key is listed for the user.
    ym0 = tm.build_book_year_map([named], master, book_trials=BOOK)
    book0 = tm.map_cross_vendor_to_master(named, master, book_trials=BOOK, year_map=ym0)
    assert abs(_spearman(_annual(book0), master_wind)) < 0.04
    report0 = tm.book_view_report(named, ym0, master)
    assert sorted(report0["keysNotTiedToMaster"]) == ["FLORIDA-WS", "GULF-WS", "SOUTHEAST-WS"]
    assert all(row["appliedRho"] == 0.0 and row["match"] == tm.MATCH_NONE and row["note"] for row in report0["keys"])


# ---------------------------------------------------------------------------
# 4. One rho per link group, and the rho applied is shown
# ---------------------------------------------------------------------------


def test_group_rho_is_the_loss_weighted_average_and_is_reported(master):
    wind = _catalogue("rho-wind", N_SHORT, 601, with_quake=False)
    settings = {"US-FL-WS": 0.95, "US-SE-WS": 0.10}
    default = 0.70

    # Reference: loss-weighted average of the per-key settings (default where none is set).
    loss_by_rp = {rp: 0.0 for rp in WIND}
    for rp, loss in zip(wind.rp_ids.tolist(), wind.losses.tolist()):
        loss_by_rp[rp] += loss
    rho_by_rp = {0: 0.95, 1: 0.10, 2: default}
    expected = sum(loss_by_rp[rp] * rho_by_rp[rp] for rp in WIND) / sum(loss_by_rp.values())

    ym = tm.build_book_year_map(
        [wind], master, book_trials=BOOK, default_overlap_rho=default, peril_region_rho=settings
    )
    assert len(ym.link_groups) == 1
    assert ym.link_groups[0]["appliedRho"] == pytest.approx(expected, abs=5e-5)
    assert sorted(ym.link_groups[0]["keys"]) == ["US-FL-WS", "US-SE-WS", "US-TX-WS"]

    report = tm.book_view_report(wind, ym, master)
    by_key = {row["key"]: row for row in report["keys"]}
    assert {k: by_key[k]["configuredRho"] for k in by_key} == {"US-FL-WS": 0.95, "US-SE-WS": 0.10, "US-TX-WS": 0.70}
    for key in ("US-FL-WS", "US-SE-WS", "US-TX-WS"):
        assert by_key[key]["appliedRho"] == pytest.approx(expected, abs=5e-5)
    # Where the rho applied differs from the key's own setting, the row says why.
    assert by_key["US-FL-WS"]["note"] and by_key["US-SE-WS"]["note"]

    # The tie that results is the one a copula at the blended rho gives, not the one at 0.95.
    book = tm.map_cross_vendor_to_master(wind, master, book_trials=BOOK, year_map=ym)
    master_wind = _annual(master, WIND)
    got = _spearman(_annual(book), master_wind)
    at_blend = np.mean([_reference_copula_spearman(_annual(wind), master_wind, expected, s) for s in (7, 8, 9)])
    at_fl_setting = np.mean([_reference_copula_spearman(_annual(wind), master_wind, 0.95, s) for s in (7, 8, 9)])
    assert got == pytest.approx(at_blend, abs=0.03)
    assert at_fl_setting - got > 0.1


# ---------------------------------------------------------------------------
# 5. Whole-table annual distribution, and trial counts that do not divide
# ---------------------------------------------------------------------------


def test_whole_table_annual_distribution_is_exact_with_several_event_groups(master):
    native = _catalogue("two-groups", N_SHORT, 701)  # a wind group and an independent quake region
    ym = tm.build_book_year_map([native], master, book_trials=BOOK)
    assert len(ym.link_groups) == 2
    book = tm.map_cross_vendor_to_master(native, master, book_trials=BOOK, year_map=ym)

    a, x = _annual(native), _annual(book)
    assert np.array_equal(np.sort(x), np.sort(np.repeat(a, BOOK // N_SHORT)))
    for rp in (10, 100, 250, 1000):
        assert _rp_quantile(x, rp) == _rp_quantile(a, rp)
    # An annual aggregate layer 150 xs 100 on the table has the same expected loss.
    layer = lambda v: float(np.minimum(np.maximum(v - 100.0, 0.0), 150.0).mean())  # noqa: E731
    assert layer(x) == pytest.approx(layer(a), rel=1e-12)
    for rp_idx in range(4):
        assert np.array_equal(
            np.sort(_annual(book, (rp_idx,))), np.sort(np.repeat(_annual(native, (rp_idx,)), BOOK // N_SHORT))
        )

    # Both groups still have their own tie to the master, with one whole-year map.
    wind_ref = np.mean([_reference_copula_spearman(_annual(native, WIND), _annual(master, WIND), 0.7, s) for s in (1, 2)])
    quake_ref = np.mean(
        [_reference_copula_spearman(_annual(native, (QUAKE,)), _annual(master, (QUAKE,)), 0.7, s) for s in (1, 2)]
    )
    wind_got = _spearman(_annual(book, WIND), _annual(master, WIND))
    quake_got = _spearman(_annual(book, (QUAKE,)), _annual(master, (QUAKE,)))
    assert wind_got == pytest.approx(wind_ref, abs=0.05)
    assert quake_got == pytest.approx(quake_ref, abs=0.06)
    # The two perils are not cross-tied.
    assert abs(_spearman(_annual(book, WIND), _annual(master, (QUAKE,)))) < 0.04


def test_more_link_groups_than_the_limit_pools_the_small_ones_and_says_so():
    """Seven perils that never share an event: five ties, the three smallest share the last one."""
    keys = [f"US-R{i}-P{i}" for i in range(7)]
    mean_log = [3.0, 2.6, 2.2, 1.8, 1.4, 1.0, 0.6]  # falling loss size, so the order of groups is known

    def table(sid: str, n: int, seed: int) -> YeltTable:
        r = np.random.default_rng(seed)
        t_parts, e_parts, d_parts, r_parts, l_parts = [], [], [], [], []
        offset = 0
        for k in range(7):
            count = r.poisson(0.4, n)
            t = np.repeat(np.arange(1, n + 1), count)
            t_parts.append(t)
            e_parts.append(np.arange(offset + 1, offset + len(t) + 1))
            offset += len(t)
            d_parts.append(r.integers(1, 366, len(t)))
            r_parts.append(np.full(len(t), k))
            l_parts.append(r.lognormal(mean_log[k], 0.8, len(t)))
        t = np.concatenate(t_parts).astype(np.uint32)
        e = np.concatenate(e_parts).astype(np.uint64)
        d = np.concatenate(d_parts).astype(np.uint16)
        rp = np.concatenate(r_parts).astype(np.int32)
        loss = np.concatenate(l_parts)
        order = np.lexsort((e, d, t))
        return YeltTable(
            sim_set_id=sid, name=sid, event_catalog_id=f"CAT-{sid}", num_trials=n, currency="USD",
            trial_ids=t[order], event_ids=e[order], day_of_year=d[order], rp_ids=rp[order], losses=loss[order],
            content_hash=f"h-{sid}", region_peril_keys=list(keys),
        )

    big_master = table("pool-master", BOOK, 1)
    native = table("pool-native", N_SHORT, 2)
    settings = {keys[4]: 0.9, keys[5]: 0.5, keys[6]: 0.1}
    ym = tm.build_book_year_map([native], big_master, book_trials=BOOK, peril_region_rho=settings)
    assert tm.MAX_LINK_GROUPS == 5 and len(ym.link_groups) == 5
    assert [g["keys"] for g in ym.link_groups[:4]] == [[k] for k in keys[:4]]
    pooled = ym.link_groups[4]
    assert pooled["pooled"] is True and sorted(pooled["keys"]) == keys[4:]

    # Reference for the pooled rho: loss-weighted average over the three pooled keys.
    loss = {k: 0.0 for k in range(7)}
    for rp, value in zip(native.rp_ids.tolist(), native.losses.tolist()):
        loss[rp] += value
    expected = (loss[4] * 0.9 + loss[5] * 0.5 + loss[6] * 0.1) / (loss[4] + loss[5] + loss[6])
    assert pooled["appliedRho"] == pytest.approx(expected, abs=5e-5)
    report = tm.book_view_report(native, ym, big_master)
    rows = {row["key"]: row for row in report["keys"]}
    assert all(rows[k]["pooled"] and rows[k]["appliedRho"] == pytest.approx(expected, abs=5e-5) for k in keys[4:])
    assert all(not rows[k]["pooled"] and rows[k]["appliedRho"] == pytest.approx(0.7) for k in keys[:4])

    # Whole years still move: the table's annual losses are the native ones, ten times each.
    book = tm.map_cross_vendor_to_master(native, big_master, book_trials=BOOK, year_map=ym)
    assert np.array_equal(np.sort(_annual(book)), np.sort(np.repeat(_annual(native), BOOK // N_SHORT)))
    # The four groups tied on their own keep a clear tie to their master region.
    for k in range(4):
        reference = _reference_copula_spearman(_annual(native, (k,)), _annual(big_master, (k,)), 0.7, 60 + k)
        assert _spearman(_annual(book, (k,)), _annual(big_master, (k,))) > 0.75 * reference


@pytest.mark.parametrize("n_native", [3_000, 7_000])
def test_non_dividing_trial_count_keeps_every_region_aal_exact_within_a_known_bound(master, n_native):
    native = _catalogue(f"nd-{n_native}", n_native, 800 + n_native)
    ym = tm.build_book_year_map([native], master, book_trials=BOOK)
    book = tm.map_cross_vendor_to_master(native, master, book_trials=BOOK, year_map=ym)

    # Every native year is used floor(B/N) or floor(B/N) + 1 times.
    q = BOOK // n_native
    uses = np.bincount(ym.source_year_for_dest, minlength=n_native)
    assert set(np.unique(uses).tolist()) <= {q, q + 1}

    # Each region-peril's average annual loss equals the native one.
    for rp_idx in range(4):
        native_aal = float(_annual(native, (rp_idx,)).mean())
        book_aal = float(_annual(book, (rp_idx,)).mean())
        assert book_aal == pytest.approx(native_aal, rel=1e-10)

    # The price is one scale factor per region-peril. It is constant inside a region-peril
    # and bounded by how unevenly years can be used: (B/N)/(q+1) <= factor <= (B/N)/q.
    native_loss = {
        (e, d, rp): loss
        for e, d, rp, loss in zip(
            native.event_ids.tolist(), native.day_of_year.tolist(), native.rp_ids.tolist(), native.losses.tolist()
        )
    }
    factors: dict[int, list[float]] = {}
    for e, d, rp, loss in zip(
        book.event_ids.tolist(), book.day_of_year.tolist(), book.rp_ids.tolist(), book.losses.tolist()
    ):
        factors.setdefault(rp, []).append(loss / native_loss[(e, d, rp)])
    lo, hi = (BOOK / n_native) / (q + 1), (BOOK / n_native) / q
    for rp_idx, vals in factors.items():
        assert max(vals) - min(vals) < 1e-12
        assert lo - 1e-12 <= vals[0] <= hi + 1e-12
        # In practice the factor is within 2% of 1 for regions with many loss years.
        assert abs(vals[0] - 1.0) < 0.02

    # Occurrences stay whole and the table's tail moves by sampling error only.
    native_sets: dict[tuple[int, int], set[int]] = {}
    for e, d, rp in zip(native.event_ids.tolist(), native.day_of_year.tolist(), native.rp_ids.tolist()):
        native_sets.setdefault((e, d), set()).add(rp)
    book_sets: dict[tuple[int, int, int], set[int]] = {}
    for t, e, d, rp in zip(
        book.trial_ids.tolist(), book.event_ids.tolist(), book.day_of_year.tolist(), book.rp_ids.tolist()
    ):
        book_sets.setdefault((t, e, d), set()).add(rp)
    assert all(rps == native_sets[(e, d)] for (_t, e, d), rps in book_sets.items())
    a, x = _annual(native), _annual(book)
    assert _rp_quantile(x, 100) == pytest.approx(_rp_quantile(a, 100), rel=0.03)
    assert _rp_quantile(x, 250) == pytest.approx(_rp_quantile(a, 250), rel=0.05)


def test_same_event_id_on_two_days_stays_two_occurrences(master):
    """Two occurrences of one event id in one trial on different days are both kept, apart."""
    native = YeltTable(
        sim_set_id="two-days",
        name="two-days",
        event_catalog_id="CAT-two-days",
        num_trials=4,
        currency="USD",
        trial_ids=np.asarray([1, 1, 1, 3], dtype=np.uint32),
        event_ids=np.asarray([7, 7, 7, 9], dtype=np.uint64),
        day_of_year=np.asarray([100, 100, 250, 40], dtype=np.uint16),
        rp_ids=np.asarray([0, 1, 0, 2], dtype=np.int32),
        losses=np.asarray([5.0, 3.0, 11.0, 2.0]),
        content_hash="h-two-days",
        region_peril_keys=list(HOUSE),
    )
    book = tm.map_cross_vendor_to_master(native, master, book_trials=BOOK)
    occ: dict[tuple[int, int, int], float] = {}
    for t, e, d, loss in zip(
        book.trial_ids.tolist(), book.event_ids.tolist(), book.day_of_year.tolist(), book.losses.tolist()
    ):
        occ[(t, e, d)] = occ.get((t, e, d), 0.0) + loss
    totals = sorted(occ.values())
    copies = BOOK // 4
    assert totals == sorted([8.0] * copies + [11.0] * copies + [2.0] * copies)
    # Region-perils are grouped by occurrence: rp 0 and rp 1 share one, rp 2 shares none.
    groups = tm._event_connected_rp_groups(
        native.trial_ids, native.event_ids, native.rp_ids, [0, 1, 2], native.day_of_year
    )
    assert groups == [[0, 1], [2]]


# ---------------------------------------------------------------------------
# 6. The grouping step
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("shuffle", [False, True])
def test_grouping_matches_brute_force(seed, shuffle):
    r = np.random.default_rng(seed)
    n_occ = 4_000
    trials = np.sort(r.integers(1, 600, n_occ))
    days = r.integers(1, 366, n_occ)
    events = r.integers(1, 900, n_occ)  # small id range: the same id turns up on other days and trials
    rows = r.integers(1, 4, n_occ)
    family = r.integers(0, 6, n_occ)  # region-perils 3*f .. 3*f+2 share occurrences, families do not
    t = np.repeat(trials, rows).astype(np.uint32)
    d = np.repeat(days, rows).astype(np.uint16)
    e = np.repeat(events, rows).astype(np.uint64)
    rp = (np.repeat(family, rows) * 3 + r.integers(0, 3, len(t))).astype(np.int32)
    order = r.permutation(len(t)) if shuffle else np.lexsort((e, d, t))
    t, d, e, rp = t[order], d[order], e[order], rp[order]
    uniq = sorted(set(rp.tolist()))
    assert tm._event_connected_rp_groups(t, e, rp, uniq, d) == _brute_groups(t, e, d, rp, use_days=False)
    assert tm._event_connected_rp_groups(t, e, rp, uniq) == _brute_groups(t, e, d, rp, use_days=False)


def test_grouping_does_not_loop_over_rows():
    """One million rows across 60 region-perils: the row scan is NumPy, so it stays well under a second."""
    r = np.random.default_rng(5)
    n_ev = 333_334
    trials = np.sort(r.integers(1, 100_001, n_ev)).astype(np.uint32)
    days = r.integers(150, 330, n_ev).astype(np.uint16)
    order = np.lexsort((np.arange(n_ev), days, trials))
    trials, days = trials[order], days[order]
    base = r.integers(0, 60, n_ev)
    t = np.repeat(trials, 3)
    d = np.repeat(days, 3)
    e = np.repeat(np.arange(1, n_ev + 1, dtype=np.uint64), 3)
    rp = ((np.repeat(base, 3) + np.tile(np.arange(3), n_ev)) % 60).astype(np.int32)
    best = np.inf
    for _ in range(3):
        start = time.perf_counter()
        groups = tm._event_connected_rp_groups(t, e, rp, list(range(60)), d)
        best = min(best, time.perf_counter() - start)
    assert groups == [list(range(60))]
    assert best < 1.0


# ---------------------------------------------------------------------------
# Deciding "same catalogue" from the tables themselves
# ---------------------------------------------------------------------------


def test_occurrence_overlap_tells_one_catalogue_from_two(two_cedants):
    c1, c2 = two_cedants
    florida_only = _rows_where(c2, c2.rp_ids == 0, "ced-fl")
    other = _catalogue("vendor-y", N_SHORT, 999, cat="VENDOR_X")  # same label, different events
    other.event_ids = other.event_ids + np.uint64(5_000_000)
    s1, s2, s3, s4 = (tm.occurrence_sketch(tb) for tb in (c1, c2, florida_only, other))

    # Reference: share of the smaller table's (trial, event) pairs found in the other.
    def share(a: YeltTable, b: YeltTable) -> float:
        pa = set(zip(a.trial_ids.tolist(), a.event_ids.tolist()))
        pb = set(zip(b.trial_ids.tolist(), b.event_ids.tolist()))
        return len(pa & pb) / min(len(pa), len(pb))

    assert share(c1, c2) == 1.0 and tm.sketch_overlap(*s1, *s2) == pytest.approx(1.0)
    assert share(c1, florida_only) == 1.0 and tm.sketch_overlap(*s1, *s3) == pytest.approx(1.0)
    assert share(c1, other) == 0.0 and tm.sketch_overlap(*s1, *s4) == 0.0
    merged = tm.merge_sketches(*s3, *s4)
    assert tm.sketch_overlap(*merged, *s1) > 0.2


# ---------------------------------------------------------------------------
# The store: shared maps, stale views, region mapping, several views at once
# ---------------------------------------------------------------------------

STORE_N = 5_000
STORE_BOOK = 100_000


@pytest.fixture(scope="module")
def store_env():
    """A 100k master and helpers on a real store, with the master setting restored afterwards.

    The store is built on its own (same database and files as the app) so the test does
    not pay for starting the whole app.
    """
    from app.db.database import get_session
    from app.models.enums import ModelVendor, SimSetFormat
    from app.services.sim_sets import SimSetStore
    from app.services.master_catalog import (
        MasterCatalogSettings,
        get_master_catalog_settings,
        save_master_catalog_settings,
    )

    SIM_STORE = SimSetStore()
    tag = uuid.uuid4().hex[:8]
    before = get_master_catalog_settings()

    def persist(table: YeltTable, vendor: str) -> YeltTable:
        with get_session() as db:
            SIM_STORE._persist(db, table, SimSetFormat.YELT, is_industry=False, vendor=vendor)
            db.commit()
        return table

    master = persist(_catalogue(f"sim-p3-master-{tag}", STORE_BOOK, 1101, cat=f"RMS_HOUSE_{tag}"), "RMS")
    save_master_catalog_settings(
        MasterCatalogSettings(
            master_catalog_vendor=ModelVendor.RMS, master_catalog_id=master.sim_set_id, default_overlap_rho=0.70
        )
    )
    SIM_STORE.invalidate_book_views_cache()
    try:
        yield {"store": SIM_STORE, "persist": persist, "master": master, "tag": tag}
    finally:
        save_master_catalog_settings(before)
        SIM_STORE.invalidate_book_views_cache()


@pytest.mark.parametrize("vendor", ["AIR", "RMS"])
def test_store_uses_one_year_map_per_vendor_catalogue(store_env, vendor):
    """Another vendor's short tables, and short tables from the master's own vendor, behave the same."""
    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    cat_id = f"{vendor}_V9_{tag}"
    cat = _catalogue(f"cat-{vendor}-{tag}", STORE_N, 1202, cat=cat_id)
    c1 = persist(_cedant(cat, f"sim-p3-{vendor}-c1-{tag}", [0.10, 0.04, 0.02, 0.05], 21), vendor)
    c2 = persist(_cedant(cat, f"sim-p3-{vendor}-c2-{tag}", [0.07, 0.06, 0.03, 0.04], 22), vendor)
    # Same vendor, same catalogue id, same trial count, but different events: not the same catalogue.
    stranger = _catalogue(f"sim-p3-{vendor}-stranger-{tag}", STORE_N, 1203, cat=cat_id, with_quake=False)
    stranger.event_ids = stranger.event_ids + np.uint64(9_000_000)
    persist(stranger, vendor)

    b1 = store.get_book_yelt(c1.sim_set_id)
    b2 = store.get_book_yelt(c2.sim_set_id)
    bs = store.get_book_yelt(stranger.sim_set_id)
    assert b1.num_trials == b2.num_trials == STORE_BOOK

    # Same events in the same book years, native rank correlation kept, combined tail exact.
    k1, k2 = _event_year_keys(b1), _event_year_keys(b2)
    assert len(k1 & k2) / len(k1) == 1.0
    a1, a2, x1, x2 = _annual(c1), _annual(c2), _annual(b1), _annual(b2)
    assert _spearman(x1, x2) == pytest.approx(_spearman(a1, a2), abs=1e-9)
    for rp in (100, 250):
        assert _rp_quantile(x1 + x2, rp) == pytest.approx(_rp_quantile(a1 + a2, rp), rel=1e-12)
        assert _tvar(x1 + x2, rp) == pytest.approx(_tvar(a1 + a2, rp), rel=1e-12)
    native_occ = _occurrence_max([c1, c2], STORE_N)
    book_occ = _occurrence_max([b1, b2], STORE_BOOK)
    assert _rp_quantile(book_occ, 250) == pytest.approx(_rp_quantile(native_occ, 250), rel=1e-12)

    # What was applied is stored with the view and shown.
    info1, info2, info_s = (store.book_view_info(t.sim_set_id) for t in (c1, c2, stranger))
    assert info1["mapHash"] == info2["mapHash"]
    assert info2["referenceSimSetIds"] == [c1.sim_set_id]
    assert {row["key"]: row["appliedRho"] for row in info2["keys"]} == {k: 0.7 for k in HOUSE}
    assert info2["keysNotTiedToMaster"] == []

    # The stranger has its own map, built from itself, and keeps its tie to the master.
    assert info_s["mapHash"] != info1["mapHash"]
    assert info_s["referenceSimSetIds"] == [stranger.sim_set_id]
    master_wind = _annual(master, WIND)
    reference = _reference_copula_spearman(_annual(stranger), master_wind, 0.70, 31)
    assert _spearman(_annual(bs), master_wind) == pytest.approx(reference, abs=0.03)

    # The reports are part of the master-catalogue answer the screen reads.
    from app.services.master_catalog import describe_master_catalog

    listed = {row["simSetId"]: row for row in describe_master_catalog(master.sim_set_id).book_views}
    assert listed[c2.sim_set_id]["mapHash"] == info2["mapHash"]


def test_book_view_built_by_an_older_mapper_is_rebuilt(store_env, monkeypatch):
    from app.db.database import get_session
    from app.models.enums import SimSetFormat
    from app.services import master_catalog as mc
    from app.services.lineage import canonical_hash

    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    native = persist(_catalogue(f"sim-p3-old-{tag}", STORE_N, 1301, cat=f"AIR_OLD_{tag}"), "AIR")
    settings = mc.get_master_catalog_settings()

    # The signature the previous code stored: vendor, master id and rho settings only.
    old_sig = canonical_hash(
        {
            "vendor": settings.master_catalog_vendor.value,
            "master_sim_set_id": master.sim_set_id,
            "default_overlap_rho": round(float(settings.default_overlap_rho), 4),
            "peril_region_rho": {k: round(float(v), 4) for k, v in sorted(settings.peril_region_rho.items())},
        }
    )
    assert mc.master_config_signature(settings, master.sim_set_id) != old_sig
    current = mc.master_config_signature(settings, master.sim_set_id)
    monkeypatch.setattr(mc, "BOOK_MAPPER_VERSION", "some-later-rule")
    assert mc.master_config_signature(settings, master.sim_set_id) != current
    monkeypatch.undo()

    # Plant a stale view: a table that is plainly not the right book view, stored under the
    # book id with the old signature, exactly as a pre-fix data folder would hold it.
    book_id = f"{native.sim_set_id}-b100k"
    stale = _rows_where(native, native.trial_ids <= 10, book_id)
    stale.num_trials = STORE_BOOK
    with get_session() as db:
        store._persist(db, stale, SimSetFormat.DERIVED, is_industry=False, book_sim_set_id=book_id)
        db.commit()
    store._write_book_sig(book_id, old_sig)
    assert float(store.get_yelt(book_id).losses.sum()) < float(native.losses.sum())

    rebuilt = store.get_book_yelt(native.sim_set_id)
    assert _annual(rebuilt).mean() == pytest.approx(_annual(native).mean(), rel=1e-12)
    assert len(rebuilt.losses) == len(native.losses) * (STORE_BOOK // STORE_N)
    # Served from the store on the next call, without another rebuild.
    builds = store._year_map_builds
    assert store.book_pointer(native.sim_set_id) == book_id
    assert store._year_map_builds == builds


def test_views_loaded_together_sit_on_one_map_even_when_it_is_rebuilt_on_the_way(store_env):
    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    cat = _catalogue(f"cat2-{tag}", STORE_N, 1402, cat=f"AIR_V10_{tag}")
    whole = _cedant(cat, f"sim-p3-whole-{tag}", [0.08, 0.05, 0.03, 0.06], 41)
    florida = persist(_rows_where(whole, whole.rp_ids == 0, f"sim-p3-fl-{tag}"), "AIR")
    persist(whole, "AIR")

    # The Florida-only table comes first: the catalogue map is built from it alone.
    first = store.get_book_yelt(florida.sim_set_id)
    info_first = store.book_view_info(florida.sim_set_id)
    assert info_first["referenceSimSetIds"] == [florida.sim_set_id]

    # Loading both: the second table brings regions the map did not know (SE, TX wind, CA quake),
    # so the map is rebuilt with it. Both views returned must sit on the rebuilt map.
    views = store.get_book_yelts([florida.sim_set_id, whole.sim_set_id])
    b_fl, b_whole = views[florida.sim_set_id], views[whole.sim_set_id]
    info_fl, info_whole = store.book_view_info(florida.sim_set_id), store.book_view_info(whole.sim_set_id)
    assert info_fl["mapHash"] == info_whole["mapHash"] != info_first["mapHash"]
    assert info_whole["referenceSimSetIds"] == [florida.sim_set_id, whole.sim_set_id]
    k_fl, k_whole = _event_year_keys(b_fl), _event_year_keys(b_whole)
    assert k_fl <= k_whole
    assert _event_year_keys(first) != k_fl
    # Quake, absent from the first table, now has its own tie to the master.
    quake_row = next(row for row in info_whole["keys"] if row["key"] == "US-CA-EQ")
    assert quake_row["appliedRho"] == pytest.approx(0.7) and quake_row["linkGroup"] >= 0
    assert _spearman(_annual(b_whole, (QUAKE,)), _annual(master, (QUAKE,))) > 0.3
    # Combined table is exact.
    a = _annual(florida) + _annual(whole)
    x = _annual(b_fl) + _annual(b_whole)
    assert _rp_quantile(x, 250) == pytest.approx(_rp_quantile(a, 250), rel=1e-12)


def test_table_that_joins_two_sets_of_tables_puts_them_on_one_map(store_env):
    """Florida-only and quake-only tables share no event. A table that holds both joins them."""
    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    cat = _catalogue(f"cat3-{tag}", STORE_N, 1602, cat=f"AIR_V11_{tag}")
    whole = _cedant(cat, f"sim-p3-join-whole-{tag}", [0.08, 0.05, 0.03, 0.06], 61)
    florida = persist(_rows_where(whole, whole.rp_ids == 0, f"sim-p3-join-fl-{tag}"), "AIR")
    quake = persist(_rows_where(whole, whole.rp_ids == QUAKE, f"sim-p3-join-eq-{tag}"), "AIR")
    persist(whole, "AIR")

    store.get_book_yelt(florida.sim_set_id)
    store.get_book_yelt(quake.sim_set_id)
    apart = [store.book_view_info(t.sim_set_id)["mapHash"] for t in (florida, quake)]
    assert apart[0] != apart[1]

    views = store.get_book_yelts([florida.sim_set_id, quake.sim_set_id, whole.sim_set_id])
    hashes = {store.book_view_info(t.sim_set_id)["mapHash"] for t in (florida, quake, whole)}
    assert len(hashes) == 1 and not hashes & set(apart)
    k_whole = _event_year_keys(views[whole.sim_set_id])
    assert _event_year_keys(views[florida.sim_set_id]) <= k_whole
    assert _event_year_keys(views[quake.sim_set_id]) <= k_whole
    a = _annual(florida) + _annual(quake) + _annual(whole)
    x = sum(_annual(views[t.sim_set_id]) for t in (florida, quake, whole))
    for rp in (100, 250):
        assert _rp_quantile(x, rp) == pytest.approx(_rp_quantile(a, rp), rel=1e-12)


def test_changed_year_map_file_is_not_trusted(store_env):
    """A stored year map that no longer matches its recorded hash is rebuilt, not used."""
    from app.services import sim_sets as ss

    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    cat = _catalogue(f"cat4-{tag}", STORE_N, 1702, cat=f"AIR_V12_{tag}")
    c1 = persist(_cedant(cat, f"sim-p3-tamper-c1-{tag}", [0.10, 0.04, 0.02, 0.05], 71), "AIR")
    c2 = persist(_cedant(cat, f"sim-p3-tamper-c2-{tag}", [0.07, 0.06, 0.03, 0.04], 72), "AIR")
    b1 = store.get_book_yelt(c1.sim_set_id)
    info1 = store.book_view_info(c1.sim_set_id)

    index = store._read_year_map_index(ss._catalogue_key("AIR", cat.event_catalog_id, STORE_N))
    family_id = index["families"][0]["family_id"]
    years_path = store._family_file(family_id, "years")
    good = np.load(years_path)
    np.save(years_path, np.random.default_rng(0).permutation(good))
    store._year_map_memo.clear()

    b2 = store.get_book_yelt(c2.sim_set_id)
    assert store.book_view_info(c2.sim_set_id)["mapHash"] == info1["mapHash"]
    assert np.array_equal(np.load(years_path), good)
    assert _event_year_keys(b1) == _event_year_keys(b2)


def test_store_reads_the_saved_client_region_mapping(store_env):
    from app.services.master_catalog import book_region_members
    from app.services.region_taxonomy import (
        RegionDefinition,
        RegionTaxonomyConfig,
        bind_region_taxonomy,
        reset_region_taxonomy_binding,
    )

    store, persist, master, tag = (store_env[k] for k in ("store", "persist", "master", "tag"))
    wind = _catalogue(f"sim-p3-gulf-{tag}", STORE_N, 1501, cat=f"AIR_GULF_{tag}", with_quake=False)
    named = persist(_rekey(wind, ["FLORIDA-WS", "SOUTHEAST-WS", "GULF-WS", "US-CA-EQ"], wind.sim_set_id), "AIR")

    # The unsaved starter template is not the client's mapping: nothing is read from it.
    token = bind_region_taxonomy(RegionTaxonomyConfig(active=False, regions=[], source="default"))
    try:
        assert book_region_members() == ({}, "none")
        store.get_book_yelt(named.sim_set_id)
        info = store.book_view_info(named.sim_set_id)
        assert sorted(info["keysNotTiedToMaster"]) == ["FLORIDA-WS", "GULF-WS", "SOUTHEAST-WS"]
    finally:
        reset_region_taxonomy_binding(token)

    saved = RegionTaxonomyConfig(
        active=False,
        source="saved",
        regions=[
            RegionDefinition(region_code="US-GULF", label="Gulf", country="US", areas=["US-TX", "US-AL", "US-MS"]),
            RegionDefinition(region_code="US-FLORIDA", label="Florida", country="US", areas=["US-FL"]),
            RegionDefinition(region_code="US-SOUTHEAST", label="Southeast", country="US", areas=["US-SE"]),
        ],
    )
    token = bind_region_taxonomy(saved)
    try:
        members, sig = book_region_members()
        assert members["US-GULF"] == ["US-TX", "US-AL", "US-MS"] and sig != "none"
        # The mapping is part of the view signature, so the stored view is rebuilt.
        book = store.get_book_yelt(named.sim_set_id)
        info = store.book_view_info(named.sim_set_id)
        assert info["keysNotTiedToMaster"] == []
        gulf = next(row for row in info["keys"] if row["key"] == "GULF-WS")
        assert gulf["masterKeys"] == ["US-TX-WS"] and gulf["appliedRho"] == pytest.approx(0.7)
        master_wind = _annual(master, WIND)
        reference = _reference_copula_spearman(_annual(named), master_wind, 0.70, 51)
        assert _spearman(_annual(book), master_wind) == pytest.approx(reference, abs=0.03)
    finally:
        reset_region_taxonomy_binding(token)
