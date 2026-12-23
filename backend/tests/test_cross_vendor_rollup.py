"""Phase 5: master catalogue settings, same-vendor UNL EventID match, cross-vendor Iman-Conover roll-up."""

from __future__ import annotations

import numpy as np
from fastapi.testclient import TestClient

from app.engine.sim_generator import YeltTable
from app.engine.trial_map import annual_losses, map_cross_vendor_to_master
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.portfolio_snapshot import compute_unl_portfolio_events

client = TestClient(app)


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    rx = np.argsort(np.argsort(x, kind="stable"), kind="stable").astype(np.float64)
    ry = np.argsort(np.argsort(y, kind="stable"), kind="stable").astype(np.float64)
    rx -= rx.mean()
    ry -= ry.mean()
    denom = float(np.sqrt(np.sum(rx * rx) * np.sum(ry * ry)))
    return float(np.sum(rx * ry) / denom) if denom > 0 else 0.0


def _dense_table(
    n: int,
    losses_by_rp: dict[str, np.ndarray],
    *,
    sim_set_id: str,
    catalog: str,
    event_offset: int = 1,
) -> YeltTable:
    keys = list(losses_by_rp.keys())
    trials: list[np.ndarray] = []
    events: list[np.ndarray] = []
    days: list[np.ndarray] = []
    rps: list[np.ndarray] = []
    losses: list[np.ndarray] = []
    for rp_idx, key in enumerate(keys):
        vec = np.asarray(losses_by_rp[key], dtype=np.float64)
        nz = np.flatnonzero(vec > 0.0)
        trials.append((nz + 1).astype(np.uint32))
        events.append((event_offset + rp_idx * 100_000 + nz).astype(np.uint64))
        days.append(np.full(nz.size, 200 + rp_idx, dtype=np.uint16))
        rps.append(np.full(nz.size, rp_idx, dtype=np.int32))
        losses.append(vec[nz])
    t = np.concatenate(trials) if trials else np.zeros(0, dtype=np.uint32)
    e = np.concatenate(events) if events else np.zeros(0, dtype=np.uint64)
    d = np.concatenate(days) if days else np.zeros(0, dtype=np.uint16)
    r = np.concatenate(rps) if rps else np.zeros(0, dtype=np.int32)
    l = np.concatenate(losses) if losses else np.zeros(0, dtype=np.float64)
    order = np.lexsort((e, d, t))
    return YeltTable(
        sim_set_id=sim_set_id,
        name=sim_set_id,
        event_catalog_id=catalog,
        num_trials=n,
        currency="USD",
        trial_ids=t[order],
        event_ids=e[order],
        day_of_year=d[order],
        rp_ids=r[order],
        losses=l[order],
        content_hash=sim_set_id,
        region_peril_keys=keys,
    )


def _deal(programme_id: str, sim_set_id: str) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=programme_id,
        cedent_name="Cedent",
        programme_name=programme_id,
        treaty_year=2026,
        renewal_period="1/1",
        office="BDA",
        underwriter="UW",
        broker="Broker",
        status=ProgrammeStatus.BOUND,
        sim_set_id=sim_set_id,
        uplift_set=UpliftSet(uplift_set_id="u", name="u", rules=[]),
        graph=GraphSpec(
            graph_id=f"g-{programme_id}",
            name=programme_id,
            nodes=[
                GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="src", params={}),
                GraphNodeSpec(
                    node_id="xl",
                    node_type=NodeType.OCC_XL,
                    label="xl",
                    params={
                        "occLimit": 1000.0,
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
        limit=1000.0,
        rol=0.1,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[],
    )


def test_cross_vendor_overlap_tracks_rho_and_non_overlap_is_independent():
    rng = np.random.default_rng(42)
    n = 4000
    master_ws = rng.lognormal(mean=1.5, sigma=0.8, size=n)
    master = _dense_table(n, {"US-FL-WS": master_ws}, sim_set_id="rms-master", catalog="RMS_MASTER")

    # AIR deal has overlapping US-FL-WS and non-overlapping US-MW-CS
    air_ws = rng.lognormal(mean=1.2, sigma=0.9, size=n)
    air_cs = rng.lognormal(mean=0.5, sigma=0.7, size=n)
    air = _dense_table(
        n,
        {"US-FL-WS": air_ws, "US-MW-CS": air_cs},
        sim_set_id="air-deal",
        catalog="AIR_CAT",
        event_offset=900_000,
    )

    mapped = map_cross_vendor_to_master(
        air,
        master,
        book_trials=n,
        sim_set_id="air-deal-b100k",
        default_overlap_rho=0.70,
        peril_region_rho={"US-FL-WS": 0.75},
        same_vendor=False,
    )

    # Standalone native loss sum & per-peril annual multiset are preserved
    assert abs(float(mapped.losses.sum()) - float(air.losses.sum())) < 1e-9
    ws_mask = mapped.rp_ids == 0
    cs_mask = mapped.rp_ids == 1
    mapped_ws = np.zeros(n, dtype=np.float64)
    mapped_cs = np.zeros(n, dtype=np.float64)
    np.add.at(mapped_ws, mapped.trial_ids[ws_mask].astype(np.int64) - 1, mapped.losses[ws_mask])
    np.add.at(mapped_cs, mapped.trial_ids[cs_mask].astype(np.int64) - 1, mapped.losses[cs_mask])

    assert np.allclose(np.sort(mapped_ws), np.sort(air_ws))
    assert np.allclose(np.sort(mapped_cs), np.sort(air_cs))

    corr_overlap = _spearman(mapped_ws, master_ws)
    corr_non_overlap = _spearman(mapped_cs, master_ws)
    assert 0.65 <= corr_overlap <= 0.82, f"Expected overlap Spearman near 0.75, got {corr_overlap}"
    assert abs(corr_non_overlap) < 0.06, f"Expected non-overlap independent, got {corr_non_overlap}"


def test_same_vendor_deals_match_trial_event_id_directly_on_master():
    # Two RMS deals on the same master catalogue share exact (trial_id, event_id) pairs
    master = YeltTable(
        sim_set_id="rms-master",
        name="rms-master",
        event_catalog_id="RMS_V23",
        num_trials=4,
        currency="USD",
        trial_ids=np.array([1, 1, 2, 3], dtype=np.uint32),
        event_ids=np.array([73752499, 73752500, 73752501, 73752502], dtype=np.uint64),
        day_of_year=np.array([210, 245, 220, 230], dtype=np.uint16),
        rp_ids=np.zeros(4, dtype=np.int32),
        losses=np.array([10.0, 20.0, 5.0, 15.0], dtype=np.float64),
        content_hash="rms-master",
        region_peril_keys=["US-FL-WS"],
    )
    # Deal B hits only the second event in trial 1 (event 73752500) and trial 3 (event 73752502)
    deal_b_yelt = YeltTable(
        sim_set_id="rms-deal-b",
        name="rms-deal-b",
        event_catalog_id="RMS_V23",
        num_trials=4,
        currency="USD",
        trial_ids=np.array([1, 3], dtype=np.uint32),
        event_ids=np.array([73752500, 73752502], dtype=np.uint64),
        day_of_year=np.array([245, 230], dtype=np.uint16),
        rp_ids=np.zeros(2, dtype=np.int32),
        losses=np.array([33.0, 44.0], dtype=np.float64),
        content_hash="rms-deal-b",
        region_peril_keys=["US-FL-WS"],
    )
    events, _sig = compute_unl_portfolio_events(
        [_deal("P-A", "rms-master"), _deal("P-B", "rms-deal-b")],
        master,
        ViewOfRisk.UNADJUSTED,
        yelt_by_sim_id={"rms-deal-b": deal_b_yelt},
    )
    # Event 73752500 (row 1) gets 20 + 33 = 53 directly; row 0 stays 10 (no fallback onto row 0)
    assert np.allclose(events, np.array([10.0, 53.0, 5.0, 59.0]))


def test_master_catalog_api_round_trip_and_validation():
    res = client.get("/api/cat-models/master-catalog")
    assert res.status_code == 200, res.text
    initial = res.json()
    assert initial["masterCatalogVendor"] in {"RMS", "AIR"}
    assert 0.0 <= initial["defaultOverlapRho"] <= 1.0

    bad = client.put(
        "/api/cat-models/master-catalog",
        json={"masterCatalogVendor": "AIR", "defaultOverlapRho": 1.5, "perilRegionRho": {}},
    )
    assert bad.status_code == 422

    try:
        updated = client.put(
            "/api/cat-models/master-catalog",
            json={
                "masterCatalogVendor": "AIR",
                "masterCatalogId": "",
                "defaultOverlapRho": 0.72,
                "perilRegionRho": {"US-FL-WS": 0.80, "US-CA-EQ": 0.65},
            },
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["masterCatalogVendor"] == "AIR"
        assert abs(body["defaultOverlapRho"] - 0.72) < 1e-6
        assert abs(body["perilRegionRho"]["US-FL-WS"] - 0.80) < 1e-6
        assert abs(body["perilRegionRho"]["US-CA-EQ"] - 0.65) < 1e-6
    finally:
        # Restore default RMS master so other tests see clean state
        client.put(
            "/api/cat-models/master-catalog",
            json={
                "masterCatalogVendor": "RMS",
                "masterCatalogId": "",
                "defaultOverlapRho": 0.70,
                "perilRegionRho": {},
            },
        )
