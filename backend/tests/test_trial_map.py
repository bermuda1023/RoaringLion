"""Phase 3: short YLT book mapping, native standalone pricing, UNL book views."""

from __future__ import annotations

import numpy as np
from fastapi.testclient import TestClient

from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import _resolve_prog_yelt
from app.engine.trial_map import annual_losses, map_to_book_view
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.portfolio_snapshot import compute_unl_portfolio_events

client = TestClient(app)


def _table(
    annual: list[float],
    *,
    sim_set_id: str = "native",
    events_per_year: int = 1,
) -> YeltTable:
    n = len(annual)
    trial_ids = []
    event_ids = []
    losses = []
    eid = 1
    for year, loss in enumerate(annual, start=1):
        share = loss / events_per_year
        for _ in range(events_per_year):
            trial_ids.append(year)
            event_ids.append(eid)
            losses.append(share)
            eid += 1
    rows = len(losses)
    return YeltTable(
        sim_set_id=sim_set_id,
        name=sim_set_id,
        event_catalog_id="TEST_CAT",
        num_trials=n,
        currency="USD",
        trial_ids=np.asarray(trial_ids, dtype=np.uint32),
        event_ids=np.asarray(event_ids, dtype=np.uint64),
        day_of_year=np.full(rows, 200, dtype=np.uint16),
        rp_ids=np.zeros(rows, dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash=sim_set_id,
        region_peril_keys=["US-FL-WS"],
    )


def _deal(sim_set_id: str) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id="P-SHORT",
        cedent_name="Cedent",
        programme_name="Short YLT",
        treaty_year=2026,
        renewal_period="1/1",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.QUOTED,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u", name="u", rules=[]),
        graph=GraphSpec(
            graph_id="g",
            name="g",
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="src", params={}),
                GraphNodeSpec(
                    node_id="xl",
                    node_type=NodeType.OCC_XL,
                    label="xl",
                    params={
                        "occLimit": 100.0,
                        "occAttachment": 0.0,
                        "placedShare": 1.0,
                        "depositPremium": 1.0,
                        "reinstatements": 1,
                    },
                ),
            ],
            edges=[GraphEdgeSpec(edge_id="e", source="src", target="xl")],
        ),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=1.0,
        limit=100.0,
        rol=0.1,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[],
    )


def test_divisor_map_keeps_annual_multiset_and_is_not_raw_tiling():
    native = _table([1.0, 4.0, 2.0, 8.0], events_per_year=2)
    target = _table([10.0, 1.0, 9.0, 2.0, 8.0, 3.0, 7.0, 4.0], sim_set_id="house")
    book = map_to_book_view(native, target, book_trials=8, sim_set_id="native-b100k")
    native_annual = annual_losses(native)
    book_annual = annual_losses(book)
    assert book.num_trials == 8
    assert sorted(book_annual.tolist()) == sorted(np.repeat(native_annual, 2).tolist())
    tiled = np.tile(native_annual, 2)
    assert not np.array_equal(book_annual, tiled)
    assert float(native.losses.sum()) / native.num_trials == pytest_approx_el(native)
    assert abs(float(book_annual.mean()) - float(native_annual.mean())) < 1e-12
    # Whole years move together: each book year is a copy of one native year.
    starts = np.searchsorted(book.trial_ids, np.arange(1, 9), side="left")
    ends = np.searchsorted(book.trial_ids, np.arange(1, 9), side="right")
    native_blocks = {
        tuple(native.losses[native.trial_ids == year].tolist())
        for year in range(1, 5)
    }
    for year in range(1, 9):
        block = tuple(book.losses[starts[year - 1] : ends[year - 1]].tolist())
        assert block in native_blocks


def pytest_approx_el(table: YeltTable) -> float:
    return float(table.losses.sum()) / table.num_trials


def test_non_divisor_map_scales_aal_to_native():
    native = _table([1.0, 2.0, 6.0])
    target = _table([float(i) for i in range(1, 9)], sim_set_id="house")
    book = map_to_book_view(native, target, book_trials=8, sim_set_id="native-b100k")
    native_aal = float(annual_losses(native).mean())
    book_aal = float(annual_losses(book).mean())
    assert book.num_trials == 8
    assert abs(book_aal - native_aal) < 1e-9
    assert native.num_trials == 3
    assert abs(float(native.losses.sum()) / 3 - native_aal) < 1e-12


def test_resolve_prog_yelt_keeps_short_native_table():
    house = _table([1.0] * 8, sim_set_id="house")
    native = _table([4.0, 5.0, 6.0, 7.0], sim_set_id="storm")
    deal = _deal("storm")
    resolved = _resolve_prog_yelt(deal, house, {"storm": native}, None)
    assert resolved.sim_set_id == "storm"
    assert resolved.num_trials == 4
    assert resolved.losses.size == 4


def test_unl_accepts_100k_book_view_with_vendor_event_ids():
    house = _table([0.0] * 8, sim_set_id="house")
    house = YeltTable(
        sim_set_id="house",
        name="house",
        event_catalog_id="HOUSE",
        num_trials=8,
        currency="USD",
        trial_ids=np.arange(1, 9, dtype=np.uint32),
        event_ids=np.arange(1, 9, dtype=np.uint64),
        day_of_year=np.full(8, 200, dtype=np.uint16),
        rp_ids=np.zeros(8, dtype=np.int32),
        losses=np.zeros(8, dtype=np.float64),
        content_hash="house",
    )
    book = _table([10.0, 0.0, 20.0, 0.0, 30.0, 0.0, 40.0, 0.0], sim_set_id="storm")
    book = YeltTable(
        sim_set_id=book.sim_set_id,
        name=book.name,
        event_catalog_id=book.event_catalog_id,
        num_trials=book.num_trials,
        currency=book.currency,
        trial_ids=book.trial_ids,
        event_ids=book.event_ids + 10_000,
        day_of_year=book.day_of_year,
        rp_ids=book.rp_ids,
        losses=book.losses,
        content_hash=book.content_hash,
        region_peril_keys=book.region_peril_keys,
    )
    deal = _deal("storm")
    events, _sig = compute_unl_portfolio_events(
        [deal],
        house,
        ViewOfRisk.UNADJUSTED,
        yelt_by_sim_id={"storm": book},
    )
    assert float(np.sum(events)) == pytest_approx_sum(book)


def pytest_approx_sum(table: YeltTable) -> float:
    return float(table.losses.sum())


def test_short_ylt_upload_keeps_native_length_and_builds_book_view():
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_amount,num_trials\n"
        "1,101,200,US-FL-WS,4.0,4\n"
        "2,102,210,US-FL-WS,1.0,4\n"
        "3,103,220,US-FL-WS,8.0,4\n"
        "4,104,230,US-FL-WS,2.0,4\n"
    )
    uploaded = client.post(
        "/api/sim-sets/ingest/file",
        files={"file": ("short.csv", csv_body.encode("utf-8"), "text/csv")},
        data={
            "name": "Short AIR YLT",
            "event_catalog_id": "AIR_SHORT_4",
            "num_trials": "4",
            "loss_unit": "USD_M",
            "vendor": "AIR",
            "region": "US-FL",
            "peril": "WS",
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["numTrials"] == 4
    sim_id = body["simSetId"]
    from app.main import SIM_STORE

    native = SIM_STORE.get_yelt(sim_id)
    book = SIM_STORE.get_book_yelt(sim_id)
    assert native.num_trials == 4
    assert book.num_trials == 100_000
    assert abs(float(annual_losses(native).mean()) - float(annual_losses(book).mean())) < 1e-9
    listed = client.get("/api/sim-sets")
    assert listed.status_code == 200
    ids = {row["simSetId"] for row in listed.json()}
    assert sim_id in ids
    assert f"{sim_id}-b100k" not in ids
