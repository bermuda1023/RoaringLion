"""F-026 region-peril key gaps: every path uses the loss table's own keys.

A client can define its own regions and a loss table can carry its own keys, at state
level, so one event is often several rows. Each numeric check here has its own
brute-force reference in plain Python (dicts and loops over rows) that does not call
the code under test.

An occurrence is the set of rows that share (trial_id, event_id, day_of_year). Every
table built here keeps the rows of one occurrence on one day and is sorted by
(trial, day, event id), the way the product loaders store tables.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.engine import deal_analytics as da
from app.engine.ilw import UnknownRegionPerilError, evaluate_ilw_trial_payouts
from app.engine.sim_generator import REGION_PERILS, YeltTable, blank_yelt, generate_synthetic_sim_set
from app.engine.slice_runner import (
    _allowed_rp_keys_for_filter,
    evaluate_programme_dag,
    region_peril_reaches_layer,
)
from app.engine.synthetic import SyntheticLossRequest, generate_synthetic_freq_sev
from app.engine.yelt_reshaper import YeltReshapeRequest, reshape_yelt_curve
from app.models.domain import BreadcrumbStep, GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import (
    ContractDirection,
    IlwTriggerType,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    SimSetFormat,
    StructureType,
    ViewOfRisk,
)
from app.models.phase1 import IlwPriceRequest
from app.services.lineage import LineageRegistry
from app.services.loss_catalogue import CatalogueError, require_known_region_peril
from app.services.loss_files import load_sim_loss_files, validate_filters_match_loss_files
from app.services.region_taxonomy import (
    RegionDefinition,
    RegionTaxonomyConfig,
    aggregate_yelt_by_taxonomy,
    bind_region_taxonomy,
    reset_region_taxonomy_binding,
)
from app.services.sim_sets import SimSetStore

STATE_KEYS = ["US-MS-WS", "US-TX-WS", "US-CA-EQ", "US-AL-WS", "US-FL-WS"]
GULF_MEMBERS = ["US-TX-WS", "US-AL-WS", "US-MS-WS"]


@pytest.fixture(autouse=True)
def _region_map_off():
    """Each test starts with the firm region map off. A test that needs it binds its own."""
    token = bind_region_taxonomy(RegionTaxonomyConfig(active=False, regions=[], source="default", version=1))
    yield
    reset_region_taxonomy_binding(token)


def _gulf_map():
    return RegionTaxonomyConfig(
        active=True,
        regions=[RegionDefinition(region_code="GULF", label="Gulf", country="US", areas=["US-TX", "US-AL", "US-MS"])],
        source="saved",
        version=3,
    )


def _state_table(
    n_trials: int,
    seed: int,
    *,
    keys: list[str] = STATE_KEYS,
    sim_id: str = "state",
    every_split: bool = False,
    mean_events: float = 1.4,
) -> YeltTable:
    """A state-level table. One event is 1 to 3 rows (2 to 3 when every_split), all on one day."""
    rng = np.random.default_rng(seed)
    rows = []
    event_id = 5000
    for trial in range(1, n_trials + 1):
        if trial % 5 == 0:
            continue
        for _ in range(rng.poisson(mean_events)):
            event_id += 1
            day = int(rng.integers(1, 366))
            n_rows = int(rng.integers(2 if every_split else 1, 4))
            for rp in rng.choice(len(keys), size=min(n_rows, len(keys)), replace=False):
                rows.append((trial, event_id, day, int(rp), float(rng.lognormal(2.0, 1.2))))
    rows.sort(key=lambda r: (r[0], r[2], r[1]))
    arr = np.array(rows)
    return YeltTable(
        sim_set_id=sim_id,
        name="State table",
        event_catalog_id="CAT_X",
        num_trials=n_trials,
        currency="USD",
        trial_ids=arr[:, 0].astype(np.uint32),
        event_ids=arr[:, 1].astype(np.uint64),
        day_of_year=arr[:, 2].astype(np.uint16),
        rp_ids=arr[:, 3].astype(np.int32),
        losses=arr[:, 4].astype(np.float64),
        content_hash=f"{sim_id}-hash",
        region_peril_keys=list(keys),
    )


def _rows(table: YeltTable):
    return zip(
        table.trial_ids.tolist(),
        table.event_ids.tolist(),
        table.day_of_year.tolist(),
        table.rp_ids.tolist(),
        table.losses.tolist(),
    )


def _occurrences(table: YeltTable, keys: list[str] | None = None) -> dict[tuple[int, int, int], list[tuple[int, float]]]:
    """Brute force: rows of each (trial, event, day), optionally only rows with one of ``keys``."""
    own = list(table.region_peril_keys or REGION_PERILS)
    wanted = None if keys is None else {own.index(k) for k in keys if k in own}
    out: dict[tuple[int, int, int], list[tuple[int, float]]] = {}
    for trial, event, day, rp, loss in _rows(table):
        if wanted is None or rp in wanted:
            out.setdefault((trial, event, day), []).append((rp, loss))
    return out


def _occ_total(rows: list[tuple[int, float]]) -> float:
    return sum(loss for _, loss in rows)


def _brute_aal(table: YeltTable, keys: list[str] | None = None) -> float:
    return sum(_occ_total(rows) for rows in _occurrences(table, keys).values()) / table.num_trials


def _brute_occ_layer(table: YeltTable, keys: list[str] | None, attachment: float, limit: float) -> float:
    """Occurrence layer with unlimited reinstatements, on the occurrence total."""
    occs = _occurrences(table, keys)
    return sum(min(max(_occ_total(rows) - attachment, 0.0), limit) for rows in occs.values()) / table.num_trials


def _by_key_aal(table: YeltTable) -> dict[str, float]:
    own = list(table.region_peril_keys or REGION_PERILS)
    out = {k: 0.0 for k in own}
    for _trial, _event, _day, rp, loss in _rows(table):
        out[own[rp]] += loss
    return {k: v / table.num_trials for k, v in out.items()}


def _csv_bytes(table: YeltTable) -> bytes:
    own = list(table.region_peril_keys or REGION_PERILS)
    lines = ["trial_id,event_id,day_of_year,region_peril_key,loss"]
    for trial, event, day, rp, loss in _rows(table):
        lines.append(f"{trial},{event},{day},{own[rp]},{loss!r}")
    return "\n".join(lines).encode()


def _upload(store: SimSetStore, table: YeltTable, *, vendor: str = "RMS", name: str = "state tbl"):
    detail = store.ingest_yelt_bytes(
        raw_bytes=_csv_bytes(table),
        filename="s.csv",
        name=name,
        event_catalog_id="CAT_X",
        num_trials=table.num_trials,
        currency="USD",
        trial_col="trial_id",
        event_col="event_id",
        loss_col="loss",
        day_col="day_of_year",
        region_peril_col="region_peril_key",
        default_region_peril="US-FL-WS",
        is_industry_catalog=False,
        lineage=LineageRegistry(persist=False),
        vendor=vendor,
        loss_unit="M",
    )
    return detail, store.get_yelt(detail.sim_set_id)


def _filter_programme(sim_set_id: str, filter_params: dict, pid: str = "p") -> ProgrammeDeal:
    nodes = [
        GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="S", params={}),
        GraphNodeSpec(node_id="f", node_type=NodeType.REGION_PERIL_FILTER, label="F", params=filter_params),
        GraphNodeSpec(
            node_id="x",
            node_type=NodeType.OCC_XL,
            label="X",
            params={"occLimit": 40.0, "occAttachment": 25.0, "reinstatementsUnlimited": True, "placedShare": 1.0},
        ),
    ]
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name="C",
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="UW",
        broker="B",
        status=ProgrammeStatus.BOUND,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u", name="E", rules=[]),
        graph=GraphSpec(
            graph_id="g-" + pid,
            name=pid,
            nodes=nodes,
            edges=[
                GraphEdgeSpec(edge_id="e1", source="src", target="f"),
                GraphEdgeSpec(edge_id="e2", source="f", target="x"),
            ],
        ),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=10.0,
        limit=40.0,
        rol=0.1,
        brokerage_pct=0.0,
        collateral_required=0.0,
        currency="USD",
        region_perils=["US-TX-WS"],
        perils=[],
    )


def _run_filter(table: YeltTable, filter_params: dict, *, metrics: bool) -> tuple[float, float]:
    """(filter AAL, 40 xs 25 occurrence layer EL). metrics=False is the Rust plan, True the Python walk."""
    programme = _filter_programme(table.sim_set_id, filter_params)
    _resp, vecs = evaluate_programme_dag(
        programme,
        table,
        LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED],
        compute_metrics=metrics,
        need_events=True,
    )
    annual = vecs["annual"]["UNADJUSTED"]
    return float(annual["f"].mean()), float(annual["x"].mean())


# ───────────────────────── 1. Deal analytics: deal on its own state table ─────────────────────────


def _occ_node(node_id: str, limit: float, attachment: float, premium: float) -> GraphNodeSpec:
    return GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.OCC_XL,
        label=node_id,
        params={
            "occLimit": limit,
            "occAttachment": attachment,
            "occFranchise": 0.0,
            "reinstatements": 1.0,
            "ripRate": 0.0,
            "depositPremium": premium,
            "placedShare": 1.0,
            "writtenLine": 1.0,
            "status": "BOUND",
        },
    )


def _deal(pid: str, status, direction, sim_set_id: str, layer: GraphNodeSpec, regions: list[str]) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=direction,
        structure=StructureType.OCC_XL,
        currency="USD",
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(
            graph_id="g-" + pid,
            name=pid,
            nodes=[GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="S", params={}), layer],
            edges=[GraphEdgeSpec(edge_id="e-" + pid, source="src", target=layer.node_id)],
        ),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=0.0,
        limit=0.0,
        rol=0.0,
        collateral_required=0.0,
        region_perils=list(regions),
        perils=[PerilCode.WS],
    )


def _brute_retro_recovery(table: YeltTable, keys: list[str], attachment: float, limit: float, reinstatements: float) -> float:
    """Occurrence cover on the occurrence totals of the named keys, one reinstatement cap per year."""
    by_year: dict[int, float] = {}
    for (trial, _event, _day), rows in _occurrences(table, keys).items():
        by_year[trial] = by_year.get(trial, 0.0) + min(max(_occ_total(rows) - attachment, 0.0), limit)
    return sum(min(v, (reinstatements + 1.0) * limit) for v in by_year.values()) / table.num_trials


def test_deal_on_state_table_keeps_its_keys_against_a_house_book():
    n_trials = 2000
    book = generate_synthetic_sim_set(num_trials=n_trials)
    assert book.region_peril_keys is None  # house-keyed book
    state = _state_table(n_trials, 11, every_split=True)
    truth = _by_key_aal(state)

    for regions in (["US-AL-WS", "US-MS-WS"], ["US-TX-WS", "US-AL-WS", "US-MS-WS"], ["us-al-ws"], ["US-ZZ-WS"], []):
        subject = _deal(
            "subject",
            ProgrammeStatus.BOUND,
            ContractDirection.ASSUMED,
            "state",
            _occ_node("lyr", 1_000_000.0, 0.0, 80.0),
            [],
        )
        retro = _deal(
            "retro",
            ProgrammeStatus.QUOTED,
            ContractDirection.EXTERNAL_RETRO,
            book.sim_set_id,
            _occ_node("r", 30.0, 20.0, 5.0),
            regions,
        )
        body = da.build_deal_analytics(
            subject=subject,
            book=[subject, retro],
            yelt=book,
            industry_yelt=None,
            all_programmes={"subject": subject, "retro": retro},
            portfolio_unl_resolver=None,
            yelt_by_sim_id={"state": state},
        )
        view = body.views["UNADJUSTED"]
        named = [k.upper() for k in regions] or STATE_KEYS
        reference = _brute_retro_recovery(state, named, 20.0, 30.0, 1.0)
        # The open retro sees exactly the deal rows of the regions it names.
        assert view.current.covers[0].added_el_full == pytest.approx(reference, abs=1e-4), regions
        # The with-deal split lists the deal's own keys with their own loss.
        split = {s.key: s.aal for s in view.current.gross_full.with_book.ep_by_region_peril}
        assert set(split) == set(STATE_KEYS)
        for key in STATE_KEYS:
            assert split[key] == pytest.approx(truth[key], abs=1e-4), key

    # A named region that matches no row means the cover sees nothing. It is not "cover everything".
    assert _brute_retro_recovery(state, ["US-ZZ-WS"], 20.0, 30.0, 1.0) == 0.0
    assert _brute_retro_recovery(state, ["US-AL-WS", "US-MS-WS"], 20.0, 30.0, 1.0) > 1.0


def test_retro_scoped_by_a_firm_region_sees_the_member_state_rows():
    n_trials = 2000
    book = generate_synthetic_sim_set(num_trials=n_trials)
    state = _state_table(n_trials, 13, every_split=True)
    subject = _deal(
        "subject", ProgrammeStatus.BOUND, ContractDirection.ASSUMED, "state", _occ_node("lyr", 1_000_000.0, 0.0, 80.0), []
    )
    retro = _deal(
        "retro", ProgrammeStatus.QUOTED, ContractDirection.EXTERNAL_RETRO, book.sim_set_id,
        _occ_node("r", 30.0, 20.0, 5.0), ["GULF-WS"],
    )
    reference = _brute_retro_recovery(state, GULF_MEMBERS, 20.0, 30.0, 1.0)
    assert reference > 1.0

    def added_el() -> float:
        body = da.build_deal_analytics(
            subject=subject,
            book=[subject, retro],
            yelt=book,
            industry_yelt=None,
            all_programmes={"subject": subject, "retro": retro},
            portfolio_unl_resolver=None,
            yelt_by_sim_id={"state": state},
        )
        return body.views["UNADJUSTED"].current.covers[0].added_el_full

    token = bind_region_taxonomy(_gulf_map())
    try:
        assert added_el() == pytest.approx(reference, abs=1e-4)
    finally:
        reset_region_taxonomy_binding(token)
    # Map off: GULF-WS is on no row, so the cover sees nothing (and not everything).
    assert added_el() == 0.0


def test_deal_rows_keep_one_id_per_key_in_the_shared_key_list():
    from types import SimpleNamespace

    book = generate_synthetic_sim_set(num_trials=500)
    deal = _state_table(500, 4)
    entry = SimpleNamespace(
        event_node_id="n", is_hedge=False, event_scale=1.0, premium=10.0,
        loss_vec=np.zeros(1), expected_rip=0.0, limit=0.0, brokerage_pct=0.0,
    )
    bucket = da._empty_bucket(len(book.losses))
    da._accumulate_entry(bucket, entry, {"n": deal.losses.copy()}, deal, book)
    values, _trials, _events, rps, _days = bucket.extra_chunks[0]
    assert int(rps.min()) >= 0  # nothing is unmapped
    shared = da._union_keys(book)
    got: dict[str, float] = {}
    for value, rp in zip(values.tolist(), rps.tolist()):
        got[shared[rp]] = got.get(shared[rp], 0.0) + value
    truth = _by_key_aal(deal)
    assert set(got) == set(STATE_KEYS)
    for key in STATE_KEYS:
        assert got[key] / deal.num_trials == pytest.approx(truth[key], rel=1e-12)
    # House keys keep their house position, so book rows and deal rows agree on them.
    assert shared[: len(REGION_PERILS)] == REGION_PERILS
    ids = da._region_ids(SimpleNamespace(region_perils=["US-AL-WS", "US-MS-WS"]), book)
    assert sorted(shared[i] for i in ids.tolist()) == ["US-AL-WS", "US-MS-WS"]
    assert da._region_ids(SimpleNamespace(region_perils=["ALL"]), book) is None
    assert da._region_ids(SimpleNamespace(region_perils=[]), book) is None
    assert da._region_ids(SimpleNamespace(region_perils=["US-QQ-WS"]), book) is not None


# ───────────────────────── 2. Region filter: firm-region pair, case, matches nothing ─────────────────────────


def test_firm_region_pair_prices_the_state_rows_it_covers():
    store = SimSetStore()
    source = _state_table(3000, 21)
    detail, table = _upload(store, source)
    assert sorted(table.region_peril_keys) == sorted(STATE_KEYS)
    ref_aal = _brute_aal(source, GULF_MEMBERS)
    ref_el = _brute_occ_layer(source, GULF_MEMBERS, 25.0, 40.0)
    assert ref_aal > 5.0 and ref_el > 1.0
    files = load_sim_loss_files()

    token = bind_region_taxonomy(_gulf_map())
    try:
        for params in (
            {"regionPerils": ["GULF-WS"]},
            {"regionPerils": ["gulf-ws"]},
            {"zones": ["GULF"]},
            {"zones": ["GULF"], "perils": ["WS"]},
            {"zones": ["GULF"], "perils": ["ws"]},
        ):
            validate_filters_match_loss_files(_filter_programme(detail.sim_set_id, params).graph, files, detail.sim_set_id)
            for metrics in (False, True):
                aal, el = _run_filter(table, params, metrics=metrics)
                assert aal == pytest.approx(ref_aal, rel=1e-9), (params, metrics)
                assert el == pytest.approx(ref_el, rel=1e-9), (params, metrics)
        universe = set(STATE_KEYS)
        assert _allowed_rp_keys_for_filter({"regionPerils": ["GULF-WS"]}, universe) == set(GULF_MEMBERS)
        # A state pair still means that state only, with the map on.
        assert _allowed_rp_keys_for_filter({"regionPerils": ["US-TX-WS"]}, universe) == {"US-TX-WS"}
        programme = _filter_programme(detail.sim_set_id, {"regionPerils": ["GULF-WS"]})
        assert region_peril_reaches_layer(programme, "US-TX-WS", files) is True
        assert region_peril_reaches_layer(programme, "us-al-ws", files) is True
        assert region_peril_reaches_layer(programme, "US-FL-WS", files) is False
    finally:
        reset_region_taxonomy_binding(token)

    # Map off: the firm pair is on no row. That is an error, never a silent zero.
    for metrics in (False, True):
        with pytest.raises(ValueError, match="matches nothing on the loss table"):
            _run_filter(table, {"regionPerils": ["GULF-WS"]}, metrics=metrics)


def test_explicit_filter_keys_ignore_case_and_a_filter_that_matches_nothing_is_an_error():
    store = SimSetStore()
    source = _state_table(2000, 33)
    detail, table = _upload(store, source)
    files = load_sim_loss_files()
    ref_aal = _brute_aal(source, GULF_MEMBERS)
    ref_el = _brute_occ_layer(source, GULF_MEMBERS, 25.0, 40.0)

    lower = {"regionPerils": [k.lower() for k in GULF_MEMBERS]}
    spaced = {"regionPerils": [f" {k} " for k in GULF_MEMBERS]}
    for params in ({"regionPerils": GULF_MEMBERS}, lower, spaced):
        for metrics in (False, True):
            aal, el = _run_filter(table, params, metrics=metrics)
            assert aal == pytest.approx(ref_aal, rel=1e-9), (params, metrics)
            assert el == pytest.approx(ref_el, rel=1e-9), (params, metrics)
    # Save-time validation and the engine agree on case.
    validate_filters_match_loss_files(_filter_programme(detail.sim_set_id, lower).graph, files, detail.sim_set_id)
    assert _allowed_rp_keys_for_filter(lower, set(STATE_KEYS)) == set(GULF_MEMBERS)

    for params in (
        {"regionPerils": ["US-ZZ-WS"]},
        {"zones": ["US-ZZ"]},
        {"zones": ["US-TX"], "perils": ["EQ"]},
    ):
        for metrics in (False, True):
            with pytest.raises(ValueError, match="matches nothing on the loss table"):
                _run_filter(table, params, metrics=metrics)

    # An explicit empty selection is still allowed and still keeps nothing.
    for metrics in (False, True):
        assert _run_filter(table, {"matchNone": True}, metrics=metrics) == (0.0, 0.0)
    # A loss table with no rows has nothing to price, so the same filter is a plain zero there.
    empty = blank_yelt(num_trials=source.num_trials, sim_set_id=detail.sim_set_id)
    for metrics in (False, True):
        assert _run_filter(empty, {"regionPerils": ["US-AL-WS"]}, metrics=metrics) == (0.0, 0.0)
    # No selection passes everything.
    aal, el = _run_filter(table, {"regionPerils": ["ALL"]}, metrics=False)
    assert aal == pytest.approx(_brute_aal(source), rel=1e-9)
    assert el == pytest.approx(_brute_occ_layer(source, None, 25.0, 40.0), rel=1e-9)


# ───────────────────────── 3. Reshaper frequency: whole occurrences ─────────────────────────


def _brute_oep(table: YeltTable, return_period: int) -> float:
    """Largest occurrence total per year, then the 1-in-N value by rank."""
    worst = [0.0] * table.num_trials
    for (trial, _event, _day), rows in _occurrences(table).items():
        worst[trial - 1] = max(worst[trial - 1], _occ_total(rows))
    worst.sort(reverse=True)
    rank = max(1, min(len(worst), int(round(len(worst) / float(return_period)))))
    return worst[rank - 1]


@pytest.mark.parametrize("mode", ["POISSON", "NEGATIVE_BINOMIAL"])
@pytest.mark.parametrize("factor", [0.5, 0.6, 1.5, 2.0])
def test_frequency_change_clones_and_drops_whole_occurrences(mode, factor):
    n_trials = 6000
    source = _state_table(n_trials, 5, every_split=True, mean_events=1.6)
    before = _occurrences(source)
    assert all(len(rows) >= 2 for rows in before.values())  # every event is split
    rows_of_event = {event: sorted(rows) for (_trial, event, _day), rows in before.items()}
    day_of_event = {event: day for (_trial, event, day) in before}

    out, resp = reshape_yelt_curve(
        source,
        YeltReshapeRequest(sim_set_id="state", region_peril_key="ALL", frequency_factor=factor, frequency_mode=mode, seed=7),
    )
    after = _occurrences(out)

    # Event totals: every occurrence in the output is a whole source event, on its own day.
    for (_trial, event, day), rows in after.items():
        assert sorted(rows) == rows_of_event[event]
        assert day == day_of_event[event]
    # Frequency target: the number of occurrences is the factor times the source count.
    assert abs(len(after) - factor * len(before)) <= 0.5 + 1e-9
    # Occurrence layer: with whole events the expected loss moves with the frequency.
    el_before = _brute_occ_layer(source, None, 30.0, 50.0)
    el_after = _brute_occ_layer(out, None, 30.0, 50.0)
    assert el_after / el_before == pytest.approx(factor, rel=0.04)
    assert _brute_aal(out) / _brute_aal(source) == pytest.approx(factor, rel=0.04)
    # Per-occurrence OEP reported for the new table equals the brute-force curve.
    for row in resp.curve:
        assert row.after_oep == pytest.approx(_brute_oep(out, row.return_period), abs=1e-3)
        assert row.before_oep == pytest.approx(_brute_oep(source, row.return_period), abs=1e-3)
    # The saved table is in loader order and keeps its own keys.
    order_keys = [(trial, day, event) for trial, event, day, _rp, _loss in _rows(out)]
    assert order_keys == sorted(order_keys)
    assert out.region_peril_keys == STATE_KEYS


@pytest.mark.parametrize("factor", [0.5, 1.5])
def test_scoped_frequency_change_moves_the_scoped_rows_of_an_event_together(factor):
    n_trials = 4000
    source = _state_table(n_trials, 9, every_split=True)
    wind = [k for k in STATE_KEYS if k.endswith("-WS")]
    quake = [k for k in STATE_KEYS if k.endswith("-EQ")]
    wind_before = _occurrences(source, wind)
    wind_rows_of_event = {event: sorted(rows) for (_t, event, _d), rows in wind_before.items()}

    out, _resp = reshape_yelt_curve(
        source,
        YeltReshapeRequest(sim_set_id="state", region_peril_key="WS", frequency_factor=factor, frequency_mode="POISSON", seed=3),
    )
    wind_after = _occurrences(out, wind)
    # The wind rows of an event stay together: all of them or none.
    for (_trial, event, _day), rows in wind_after.items():
        assert sorted(rows) == wind_rows_of_event[event]
    assert abs(len(wind_after) - factor * len(wind_before)) <= 0.5 + 1e-9
    # Rows outside the scope are not touched at all.
    assert sorted(_occurrences(out, quake).items()) == sorted(_occurrences(source, quake).items())


def test_clones_never_merge_into_an_occurrence_that_is_already_there():
    # Three years and a 5x factor: there are not enough free years, so clones must
    # take another day instead of doubling an event that is already in the year.
    rows = []
    event_id = 100
    for trial in (1, 2, 3):
        for day in (40, 200):
            event_id += 1
            rows.append((trial, event_id, day, 0, 10.0 + event_id))
            rows.append((trial, event_id, day, 1, 20.0 + event_id))
    arr = np.array(rows)
    source = YeltTable(
        sim_set_id="tiny", name="tiny", event_catalog_id="CAT_X", num_trials=3, currency="USD",
        trial_ids=arr[:, 0].astype(np.uint32), event_ids=arr[:, 1].astype(np.uint64),
        day_of_year=arr[:, 2].astype(np.uint16), rp_ids=arr[:, 3].astype(np.int32),
        losses=arr[:, 4].astype(np.float64), content_hash="tiny", region_peril_keys=["US-TX-WS", "US-AL-WS"],
    )
    rows_of_event = {event: sorted(r) for (_t, event, _d), r in _occurrences(source).items()}
    for mode in ("POISSON", "NEGATIVE_BINOMIAL"):
        out, _ = reshape_yelt_curve(
            source,
            YeltReshapeRequest(sim_set_id="tiny", region_peril_key="ALL", frequency_factor=5.0, frequency_mode=mode, seed=1),
        )
        after = _occurrences(out)
        assert len(after) == 30  # 6 source occurrences x 5
        for (_trial, event, _day), r in after.items():
            base_event = event & ((1 << 46) - 1) if (event & (1 << 62)) else event
            assert sorted(r) == rows_of_event[base_event]


# ───────────────────────── 4. Synthetic generator keeps the requested key ─────────────────────────


@pytest.mark.parametrize("key", ["US-AL-WS", "AU-NSW-WF", "US-TX-WS"])
def test_synthetic_generator_stores_the_requested_key(key):
    store = SimSetStore()
    detail = generate_synthetic_freq_sev(
        SyntheticLossRequest(name=f"Synth {key}", region_peril_key=key, num_trials=2000, seed=11),
        store,
        LineageRegistry(persist=False),
    )
    assert detail.region_perils == [key]
    table = store.get_yelt(detail.sim_set_id)
    assert table.region_peril_keys == [key]
    assert set(_by_key_aal(table)) == {key}
    files = load_sim_loss_files()[detail.sim_set_id]
    assert [f["regionPeril"] for f in files] == [key]

    total_aal = sum(table.losses.tolist()) / table.num_trials
    assert total_aal > 0.0
    aal, _el = _run_filter(table, {"regionPerils": [key]}, metrics=False)
    assert aal == pytest.approx(total_aal, rel=1e-9)
    # The loss is not readable as Florida wind (unless Florida wind was asked for).
    other = "US-FL-WS" if key != "US-FL-WS" else "US-TX-WS"
    with pytest.raises(ValueError, match="matches nothing on the loss table"):
        _run_filter(table, {"regionPerils": [other]}, metrics=False)


def test_synthetic_generator_rejects_a_blank_or_bare_key():
    for bad in ("", "   ", "GULF"):
        with pytest.raises(ValueError):
            SyntheticLossRequest(region_peril_key=bad)


# ───────────────────────── 5. A key with no peril part is rejected on upload ─────────────────────────


def test_region_key_without_a_peril_is_rejected_on_upload():
    with pytest.raises(CatalogueError, match="no peril part"):
        require_known_region_peril("GULF", row_label="Row 1")
    with pytest.raises(CatalogueError, match="no peril part"):
        require_known_region_peril("GULF-", row_label="Row 1")
    assert require_known_region_peril("GULF-WS", row_label="Row 1") == "GULF-WS"
    assert require_known_region_peril("US-HI-WS", row_label="Row 1") == "US-HI-WS"
    for house in REGION_PERILS:
        assert require_known_region_peril(house, row_label="Row 1") == house

    store = SimSetStore()
    bare = _state_table(300, 2, keys=["US-TX-WS", "GULF", "US-AL-WS"], sim_id="bare")
    with pytest.raises(CatalogueError, match="'GULF' with no peril part"):
        _upload(store, bare)
    # The same rows upload once the client region carries its peril, and it can then be filtered.
    fixed = _state_table(300, 2, keys=["US-TX-WS", "GULF-WS", "US-AL-WS"], sim_id="fixed")
    detail, table = _upload(store, fixed)
    assert sorted(detail.region_perils) == ["GULF-WS", "US-AL-WS", "US-TX-WS"]
    aal, el = _run_filter(table, {"regionPerils": ["GULF-WS"]}, metrics=False)
    assert aal == pytest.approx(_brute_aal(fixed, ["GULF-WS"]), rel=1e-9)
    assert el == pytest.approx(_brute_occ_layer(fixed, ["GULF-WS"], 25.0, 40.0), rel=1e-9)
    aal, _el = _run_filter(table, {"zones": ["GULF"]}, metrics=False)
    assert aal == pytest.approx(_brute_aal(fixed, ["GULF-WS"]), rel=1e-9)


# ───────────────────────── 6. Derived tables keep the vendor ─────────────────────────


def _file_vendors(sim_set_id: str) -> dict[str, str | None]:
    return {f["regionPeril"]: f.get("vendor") for f in load_sim_loss_files()[sim_set_id]}


def _record(sim_set_id: str):
    from app.db.database import get_session
    from app.db.models import SimSetRecord

    with get_session() as db:
        return db.get(SimSetRecord, sim_set_id)


def test_reshaped_aggregated_and_saved_tables_keep_the_vendor():
    from app.services.model_views import vendor_from_sim

    store = SimSetStore()
    lineage = LineageRegistry(persist=False)
    source = _state_table(1500, 17)
    detail, table = _upload(store, source, vendor="AIR", name="state upload")
    assert set(_file_vendors(detail.sim_set_id).values()) == {"AIR"}
    crumb = [BreadcrumbStep(entity_type="SIM_SET", entity_id=detail.sim_set_id, label="src", content_hash=detail.content_hash)]

    # Reshape: only US-AL-WS doubles, and every key keeps the vendor.
    reshaped, _resp = reshape_yelt_curve(
        table, YeltReshapeRequest(sim_set_id=detail.sim_set_id, region_peril_key="US-AL-WS", severity_factor=2.0)
    )
    reshaped.name = "what-if copy"
    saved = store.register_derived(reshaped, lineage, breadcrumb=crumb, parameters={})
    assert _file_vendors(saved.sim_set_id) == {k: "AIR" for k in STATE_KEYS}
    assert vendor_from_sim(_record(saved.sim_set_id)).value == "AIR"
    before, after = _by_key_aal(source), _by_key_aal(store.get_yelt(saved.sim_set_id))
    for key in STATE_KEYS:
        assert after[key] == pytest.approx(before[key] * (2.0 if key == "US-AL-WS" else 1.0), rel=1e-9)
    assert saved.currency == "USD" and saved.num_trials == 1500

    # Grouped into firm regions: the new keys are new names, the vendor stays.
    grouped = aggregate_yelt_by_taxonomy(table, taxonomy=_gulf_map(), sim_set_id="sim-reg-p4", name="firm regions")
    saved_grouped = store.register_derived(grouped, lineage, breadcrumb=crumb, parameters={})
    vendors = _file_vendors(saved_grouped.sim_set_id)
    assert set(vendors) == {"GULF-WS", "US-FL-WS", "US-CA-EQ"}
    assert set(vendors.values()) == {"AIR"}
    # Grouping keeps the money: Gulf is the three member states added up.
    assert _by_key_aal(store.get_yelt("sim-reg-p4"))["GULF-WS"] == pytest.approx(
        sum(before[k] for k in GULF_MEMBERS), rel=1e-9
    )

    # A source with two vendors: each key keeps its own.
    mixed = _state_table(400, 23, sim_id="sim-mixed-p4")
    from app.db.database import get_session
    from app.services.loss_files import loss_file

    mixed_files = [
        loss_file(
            sim_set_id="sim-mixed-p4", name="mixed", region=k.rsplit("-", 1)[0], peril=k.rsplit("-", 1)[1],
            vendor="AIR" if k.endswith("-EQ") else "RMS",
        )
        for k in STATE_KEYS
    ]
    with get_session() as db:
        store._persist(db, mixed, SimSetFormat.YELT, is_industry=False, loss_files=mixed_files)
        db.commit()
    copy, _ = reshape_yelt_curve(mixed, YeltReshapeRequest(sim_set_id="sim-mixed-p4", severity_factor=1.1))
    saved_mixed = store.register_derived(
        copy, lineage, parameters={},
        breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id="sim-mixed-p4", label="m", content_hash="h")],
    )
    assert _file_vendors(saved_mixed.sim_set_id) == {k: ("AIR" if k.endswith("-EQ") else "RMS") for k in STATE_KEYS}

    # No source, no vendor: nothing is made up.
    orphan = _state_table(200, 29, sim_id="sim-orphan-p4")
    saved_orphan = store.register_derived(orphan, lineage, breadcrumb=[], parameters={})
    assert set(_file_vendors(saved_orphan.sim_set_id).values()) == {None}


# ───────────────────────── 7. ILW US-wide wind shortcut uses the table's keys ─────────────────────────


def _brute_binary_ilw(table: YeltTable, keys: list[str], trigger: float, limit: float) -> float:
    hit_years = {trial for (trial, _e, _d), rows in _occurrences(table, keys).items() if _occ_total(rows) >= trigger}
    return limit * len(hit_years) / table.num_trials


def _ilw(region_perils: list[str]) -> IlwPriceRequest:
    return IlwPriceRequest(
        name="US wind",
        industry_sim_set_id="ind",
        region_perils=region_perils,
        trigger_type=IlwTriggerType.BINARY,
        trigger_bn=40.0,
        limit_m=25.0,
        rol=0.2,
        direction=ContractDirection.EXTERNAL_RETRO,
    )


def test_ilw_us_all_wind_uses_the_tables_own_keys():
    own_keys = ["US-MS-WS", "US-TX-WS", "US-AL-WS", "US-FL-WS", "US-CA-EQ", "JP-TY-WS"]
    industry = _state_table(4000, 41, keys=own_keys, sim_id="ind")
    us_wind = ["US-MS-WS", "US-TX-WS", "US-AL-WS", "US-FL-WS"]
    reference = _brute_binary_ilw(industry, us_wind, 40.0, 25.0)
    assert reference > 0.5

    payout, _attach, _exhaust = evaluate_ilw_trial_payouts(industry, _ilw(["US-ALL-WS"]))
    assert float(payout.mean()) == pytest.approx(reference, rel=1e-12)
    payout, _, _ = evaluate_ilw_trial_payouts(industry, _ilw(["us-all-ws"]))
    assert float(payout.mean()) == pytest.approx(reference, rel=1e-12)
    # The shortcut adds to, and does not replace, another code in the same selection.
    payout, _, _ = evaluate_ilw_trial_payouts(industry, _ilw(["US-ALL-WS", "US-CA-EQ"]))
    assert float(payout.mean()) == pytest.approx(
        _brute_binary_ilw(industry, us_wind + ["US-CA-EQ"], 40.0, 25.0), rel=1e-12
    )
    # Japanese wind is not US wind.
    assert reference != pytest.approx(_brute_binary_ilw(industry, us_wind + ["JP-TY-WS"], 40.0, 25.0), rel=1e-6)

    with pytest.raises(UnknownRegionPerilError, match="Unknown region-peril"):
        evaluate_ilw_trial_payouts(industry, _ilw(["US-ALL-WS", "US-ZZ-WS"]))
    no_us_wind = _state_table(300, 43, keys=["JP-TY-WS", "US-CA-EQ"], sim_id="ind2")
    with pytest.raises(UnknownRegionPerilError, match="US-ALL-WS matches no key"):
        evaluate_ilw_trial_payouts(no_us_wind, _ilw(["US-ALL-WS"]))

    # House table: the shortcut is still the four house US wind codes.
    house = generate_synthetic_sim_set(num_trials=3000)
    house_wind = ["US-FL-WS", "US-TX-WS", "US-SE-WS", "US-NE-WS"]
    request = _ilw(["US-ALL-WS"])
    request.trigger_bn = 25.0
    payout, _, _ = evaluate_ilw_trial_payouts(house, request)
    assert float(payout.mean()) == pytest.approx(_brute_binary_ilw(house, house_wind, 25.0, 25.0), rel=1e-12)
