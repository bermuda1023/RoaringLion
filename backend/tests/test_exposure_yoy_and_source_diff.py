"""Regression tests for per-county Year-over-Year exposure diff and map-driven EDM vs CEDE source comparison."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import ExposureDatabaseRecord, ExposureGeoRollupRecord, ExposureSnapshotRecord
from app.exposure.edm_schema import SOURCE_AIR_CEDE, SOURCE_ERT_FAST
from app.main import app

client = TestClient(app)


def _seed_rollup_snapshot(
    *,
    programme_id: str,
    edm_name: str,
    portfolio_id: str,
    source_type: str,
    counties: list[tuple[str, str, str, str, float, int, float, float]],
    peril: str = "WS",
) -> None:
    snap_id = f"snap-test-{hashlib.sha1(f'{programme_id}:{edm_name}:{portfolio_id}'.encode()).hexdigest()[:12]}"
    with get_session() as db:
        cat_key = f"{programme_id}::{edm_name}"
        if db.get(ExposureDatabaseRecord, cat_key) is None and db.get(ExposureDatabaseRecord, edm_name) is None:
            db.add(
                ExposureDatabaseRecord(
                    db_name=cat_key,
                    vendor_format="AIR_CEDE" if source_type == SOURCE_AIR_CEDE else "RMS_EDM",
                    cedent_name="Test YoY Cedent",
                    programme_id=programme_id,
                    valuation_date="2027-01-01",
                    currency="USD",
                    portfolios_json=f'[{{"portfolioNum":1,"portfolioCode":"{portfolio_id}","name":"{portfolio_id}","tivM":{sum(c[4] for c in counties)},"locationCount":{sum(c[5] for c in counties)},"supportedPerils":["{peril}"]}}]',
                    content_hash=hashlib.sha256(cat_key.encode()).hexdigest(),
                )
            )
        if db.get(ExposureSnapshotRecord, snap_id) is None:
            db.add(
                ExposureSnapshotRecord(
                    snapshot_id=snap_id,
                    programme_id=programme_id,
                    client_key=programme_id,
                    edm_name=edm_name,
                    portfolio_id=portfolio_id,
                    portname=portfolio_id,
                    source_type=source_type,
                    parquet_path="",
                    manifest_json="{}",
                    content_hash=hashlib.sha256(snap_id.encode()).hexdigest(),
                    location_count=sum(c[5] for c in counties),
                    currency="USD",
                )
            )
        for gid, geoid, name, state, tiv_m, locs, lat, lon in counties:
            rid = f"roll-{snap_id}-{peril}-{gid}"
            rec = db.get(ExposureGeoRollupRecord, rid)
            if rec is None:
                db.add(
                    ExposureGeoRollupRecord(
                        rollup_id=rid,
                        snapshot_id=snap_id,
                        programme_id=programme_id,
                        edm_name=edm_name,
                        portfolio_id=portfolio_id,
                        peril=peril,
                        grain="county",
                        geography_id=gid,
                        geoid=geoid,
                        name=name,
                        state=state,
                        tiv_m=tiv_m,
                        location_count=locs,
                        lat=lat,
                        lon=lon,
                        currency="USD",
                    )
                )
        db.commit()


@pytest.fixture()
def yoy_and_diff_pair():
    created_ids: list[str] = []
    prior_res = client.post(
        "/api/contracts",
        json={
            "cedentName": "Coastal YoY Mutual",
            "programmeName": "Coastal Wind XL 2026",
            "treatyYear": 2026,
            "renewalPeriod": "J26",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker A",
            "status": "EXPIRED",
            "structure": "OCC_XL",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 8.0,
            "signedLine": 0.5,
            "writtenLine": 0.5,
            "perils": ["WS"],
            "regionPerils": ["US-FL-WS", "US-TX-WS"],
        },
    )
    assert prior_res.status_code == 200, prior_res.text
    prior = prior_res.json()
    prior_id = prior["programmeId"]
    created_ids.append(prior_id)

    cur_res = client.post(
        "/api/contracts",
        json={
            "cedentName": "Coastal YoY Mutual",
            "programmeName": "Coastal Wind XL 2027",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker A",
            "status": "QUOTED",
            "structure": "OCC_XL",
            "limit": 45.0,
            "attachment": 65.0,
            "depositPremium": 9.5,
            "signedLine": 0.5,
            "writtenLine": 0.5,
            "priorContractId": prior_id,
            "perils": ["WS"],
            "regionPerils": ["US-FL-WS", "US-AL-WS"],
        },
    )
    assert cur_res.status_code == 200, cur_res.text
    cur = cur_res.json()
    cur_id = cur["programmeId"]
    created_ids.append(cur_id)

    try:
        yield prior, cur
    finally:
        for pid in reversed(created_ids):
            with get_session() as db:
                db.query(ExposureGeoRollupRecord).filter(ExposureGeoRollupRecord.programme_id == pid).delete()
                db.query(ExposureSnapshotRecord).filter(ExposureSnapshotRecord.programme_id == pid).delete()
                db.query(ExposureDatabaseRecord).filter(ExposureDatabaseRecord.programme_id == pid).delete()
                db.commit()
            client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})


def test_programme_exposure_returns_prior_linkage_and_per_county_yoy_including_dropped_counties(yoy_and_diff_pair):
    prior, cur = yoy_and_diff_pair
    prior_id = prior["programmeId"]
    cur_id = cur["programmeId"]

    # 2026 had Miami-Dade ($200m) + Harris ($300m, dropped in 2027) = $500m
    _seed_rollup_snapshot(
        programme_id=prior_id,
        edm_name="EDM_COASTAL_2026",
        portfolio_id="PORT_1",
        source_type=SOURCE_ERT_FAST,
        counties=[
            ("US-FL-12086", "12086", "Miami-Dade", "FL", 200.0, 500, 25.7617, -80.1918),
            ("US-TX-48201", "48201", "Harris", "TX", 300.0, 750, 29.7604, -95.3698),
        ],
    )
    # 2027 has Miami-Dade ($250m, +25%) + Mobile ($100m, newly added +100%), Harris dropped (-100%)
    _seed_rollup_snapshot(
        programme_id=cur_id,
        edm_name="EDM_COASTAL_2027",
        portfolio_id="PORT_1",
        source_type=SOURCE_ERT_FAST,
        counties=[
            ("US-FL-12086", "12086", "Miami-Dade", "FL", 250.0, 610, 25.7617, -80.1918),
            ("US-AL-01097", "01097", "Mobile", "AL", 100.0, 240, 30.6954, -88.0399),
        ],
    )

    res = client.get(f"/api/exposure/programmes/{cur_id}")
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["priorProgrammeId"] == prior_id
    assert body["priorProgrammeName"] == "Coastal Wind XL 2026"
    assert body["priorTreatyYear"] == 2026
    assert body["priorUniqueCode"] == prior["profile"]["uniqueCode"]
    assert body["totalTivM"] == pytest.approx(350.0)
    assert body["priorTivM"] == pytest.approx(500.0)
    assert body["yoyTivDeltaM"] == pytest.approx(-150.0)
    assert body["yoyTivChangePct"] == pytest.approx(-30.0)

    # Current-year geographies stay clean (no $0 dropped rows polluting normal TIV map)
    cur_by_gid = {g["geographyId"]: g for g in body["geographies"]}
    assert set(cur_by_gid.keys()) == {"US-FL-12086", "US-AL-01097"}
    assert cur_by_gid["US-FL-12086"]["priorTivM"] == pytest.approx(200.0)
    assert cur_by_gid["US-FL-12086"]["yoyDeltaTivM"] == pytest.approx(50.0)
    assert cur_by_gid["US-FL-12086"]["yoyPct"] == pytest.approx(25.0)
    assert cur_by_gid["US-AL-01097"]["priorTivM"] == pytest.approx(0.0)
    assert cur_by_gid["US-AL-01097"]["yoyDeltaTivM"] == pytest.approx(100.0)
    assert cur_by_gid["US-AL-01097"]["yoyPct"] == pytest.approx(100.0)

    # yoyGeographies contains the full spatial union including dropped Harris, TX (-100%)
    yoy_by_gid = {g["geographyId"]: g for g in body["yoyGeographies"]}
    assert set(yoy_by_gid.keys()) == {"US-FL-12086", "US-AL-01097", "US-TX-48201"}
    dropped = yoy_by_gid["US-TX-48201"]
    assert dropped["tivM"] == pytest.approx(0.0)
    assert dropped["priorTivM"] == pytest.approx(300.0)
    assert dropped["yoyDeltaTivM"] == pytest.approx(-300.0)
    assert dropped["yoyPct"] == pytest.approx(-100.0)


def test_compare_sources_returns_map_geographies_with_coordinates_and_clean_names(yoy_and_diff_pair):
    _prior, cur = yoy_and_diff_pair
    cur_id = cur["programmeId"]

    _seed_rollup_snapshot(
        programme_id=cur_id,
        edm_name="EDM_COASTAL_2027_RMS",
        portfolio_id="PORT_1",
        source_type=SOURCE_ERT_FAST,
        counties=[
            ("US-TX-48201", "48201", "Harris, TX", "TX", 475.6, 1200, 29.7604, -95.3698),
            ("US-FL-12086", "12086", "Miami-Dade", "FL", 320.0, 800, 25.7617, -80.1918),
        ],
    )
    _seed_rollup_snapshot(
        programme_id=cur_id,
        edm_name="CEDE_COASTAL_2027_AIR",
        portfolio_id="PORT_1_RES",
        source_type=SOURCE_AIR_CEDE,
        counties=[
            ("US-FL-12086", "12086", "Miami-Dade", "FL", 295.0, 790, 25.7617, -80.1918),
            ("US-AL-01097", "01097", "Mobile", "AL", 98.3, 69, 30.6954, -88.0399),
        ],
    )

    res = client.get(f"/api/exposure/programmes/{cur_id}/compare-sources")
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["comparable"] is True
    assert body["leftEdm"] == "EDM_COASTAL_2027_RMS"
    assert body["rightEdm"] == "CEDE_COASTAL_2027_AIR"
    assert len(body["geographies"]) == 3

    by_gid = {g["geographyId"]: g for g in body["geographies"]}
    # Clean county name (no doubled ', TX, TX')
    assert by_gid["US-TX-48201"]["name"] == "Harris, TX"
    assert by_gid["US-TX-48201"]["deltaTivM"] == pytest.approx(-475.6)
    assert by_gid["US-TX-48201"]["deltaPct"] == pytest.approx(-100.0)
    assert by_gid["US-TX-48201"]["lat"] == pytest.approx(29.7604)
    assert by_gid["US-TX-48201"]["region"] == "US-TX"

    assert by_gid["US-FL-12086"]["name"] == "Miami-Dade, FL"
    assert by_gid["US-FL-12086"]["deltaTivM"] == pytest.approx(-25.0)
    assert by_gid["US-AL-01097"]["deltaTivM"] == pytest.approx(98.3)
    assert by_gid["US-AL-01097"]["deltaPct"] == pytest.approx(100.0)
