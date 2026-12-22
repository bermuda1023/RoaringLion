"""Property attributes come from the upload. A file without them stays not provided."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import ContractRecord
from app.exposure.edm_ingest import ingest_ert_fast_parquet
from app.main import app


def test_seed_demo_book_flag_defaults_on(monkeypatch):
    from app.exposure.stored_exposure import seed_demo_book_enabled

    monkeypatch.delenv("ROARING_LION_SEED_DEMO_BOOK", raising=False)
    assert seed_demo_book_enabled() is True
    monkeypatch.setenv("ROARING_LION_SEED_DEMO_BOOK", "off")
    assert seed_demo_book_enabled() is False


client = TestClient(app)
_CREATED: list[str] = []

MIAMI = (25.76, -80.19)
HOUSTON = (29.76, -95.37)


def teardown_function():
    while _CREATED:
        pid = _CREATED.pop()
        client.delete(f"/api/contracts/{pid}")


def _create(name: str) -> str:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": name,
            "programmeName": "Attribute snapshot XOL",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 25.0,
            "attachment": 50.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    _CREATED.append(pid)
    return pid


def _write(path: Path, rows: list[dict]) -> Path:
    cols: dict[str, list] = {}
    keys = list(rows[0].keys())
    for key in keys:
        cols[key] = [row.get(key) for row in rows]
    pq.write_table(pa.table(cols), path)
    return path


def _base_row(**overrides) -> dict:
    row = {
        "LOCID": "1",
        "LATITUDE": MIAMI[0],
        "LONGITUDE": MIAMI[1],
        "STATE": "FL",
        "STATECODE": "FL",
        "COUNTY": "Miami-Dade",
        "COUNTYCODE": "086",
        "PORTID": "port",
        "PORTNUM": "1",
        "PORTNAME": "port",
        "WS_EXPLIM_NET": 2_000_000.0,
        "WS_TOTAL_TIV": 2_000_000.0,
    }
    row.update(overrides)
    return row


def test_upload_with_rms_attributes_filters_real_slices_only(tmp_path: Path):
    pid = _create("Attribute Cedent")
    _write(
        tmp_path / "with.parquet",
        [
            _base_row(
                LOCID="1",
                YEARBUILT=1965,
                NUMSTORIES=2,
                CONSTRSCHEME="RMS",
                CONSTRCODE=1,
                OCCSCHEME="RMS",
                OCCTYPE=1,
                DISTCOAST=0.2,
                WS_EXPLIM_NET=2_000_000.0,
                WS_TOTAL_TIV=2_000_000.0,
            ),
            _base_row(
                LOCID="2",
                LATITUDE=MIAMI[0] + 0.01,
                LONGITUDE=MIAMI[1] + 0.01,
                YEARBUILT=2012,
                NUMSTORIES=12,
                CONSTRSCHEME="RMS",
                CONSTRCODE=4,
                OCCSCHEME="RMS",
                OCCTYPE=2,
                DISTCOAST=12,
                WS_EXPLIM_NET=3_000_000.0,
                WS_TOTAL_TIV=3_000_000.0,
            ),
            _base_row(
                LOCID="3",
                LATITUDE=MIAMI[0] + 0.02,
                LONGITUDE=MIAMI[1] + 0.02,
                YEARBUILT=1980,
                NUMSTORIES=1,
                CONSTRSCHEME="RMS",
                CONSTRCODE=99,
                OCCSCHEME="RMS",
                OCCTYPE=1,
                DISTCOAST=0.0,
                WS_EXPLIM_NET=1_000_000.0,
                WS_TOTAL_TIV=1_000_000.0,
            ),
        ],
    )
    ingest_ert_fast_parquet(
        tmp_path / "with.parquet",
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Attribute Cedent",
    )
    body = client.get(f"/api/exposure/programmes/{pid}").json()
    assert body["demoData"] is False
    assert body["locationCount"] == 3
    assert body["locationCountProvided"] is True
    assert body["totalTivM"] == 6.0
    assert body["constructionMix"]["Wood"] == 2.0
    assert body["constructionMix"]["Steel"] == 3.0
    assert body["constructionMix"]["Unknown (RMS 99)"] == 1.0
    assert body["yearBuiltMix"]["Pre-1970"] == 2.0
    assert body["yearBuiltMix"]["2010+"] == 3.0
    assert body["segmentTivM"]["Residential"] == 3.0
    assert body["segmentTivM"]["Commercial"] == 3.0

    wood = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "ALL", "search": pid, "constructions": "Wood"},
    ).json()
    assert wood["programmeCount"] == 1
    assert wood["totalTivM"] == 2.0
    assert wood["attributeExclusion"]["excludedProgrammeCount"] == 0


def test_upload_without_attributes_is_not_provided_and_a_filter_excludes_it(tmp_path: Path):
    pid = _create("Plain Cedent")
    _write(
        tmp_path / "plain.parquet",
        [
            _base_row(
                LOCID="h1",
                LATITUDE=HOUSTON[0],
                LONGITUDE=HOUSTON[1],
                STATE="TX",
                STATECODE="TX",
                COUNTY="Harris",
                COUNTYCODE="201",
                WS_EXPLIM_NET=4_000_000.0,
                WS_TOTAL_TIV=4_000_000.0,
            )
        ],
    )
    ingest_ert_fast_parquet(
        tmp_path / "plain.parquet",
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Plain Cedent",
    )
    body = client.get(f"/api/exposure/programmes/{pid}").json()
    assert body["demoData"] is False
    assert body["totalTivM"] == 4.0
    assert body["locationCount"] == 1
    assert body["constructionMix"] == {}
    assert body["yearBuiltMix"] == {}
    assert body["segmentTivM"] == {}

    filtered = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "ALL", "search": pid, "constructions": "Wood"},
    ).json()
    assert filtered["totalTivM"] == 0
    assert filtered["attributeExclusion"]["excludedProgrammeCount"] == 1
    assert filtered["attributeExclusion"]["excludedTivM"] == 4.0


def test_mixed_book_labels_demo_and_keeps_real_attributes(tmp_path: Path):
    real_id = _create("Mixed Real Cedent")
    _write(
        tmp_path / "real.parquet",
        [
            _base_row(
                CONSTRSCHEME="RMS",
                CONSTRCODE=1,
                OCCSCHEME="RMS",
                OCCTYPE=1,
                YEARBUILT=2001,
                NUMSTORIES=3,
                WS_EXPLIM_NET=8_000_000.0,
                WS_TOTAL_TIV=8_000_000.0,
            )
        ],
    )
    ingest_ert_fast_parquet(
        tmp_path / "real.parquet",
        edm_name=f"EDM_{real_id}",
        programme_id=real_id,
        cedent_name="Mixed Real Cedent",
    )
    book = client.get("/api/exposure/portfolio", params={"statuses": "ALL"}).json()
    by_id = {row["programmeId"]: row for row in book["clients"]}
    assert by_id["prog-syn-001"]["demoData"] is True
    assert by_id[real_id]["demoData"] is False
    assert book["demoTivM"] > 0
    assert book["realTivM"] >= 8.0
    assert book["demoProgrammeCount"] >= 1
    wood = book["availableByConstructionM"]
    assert wood.get("Wood", 0) >= 8.0

    cleared = _create("Was Demo Cedent")
    with get_session() as db:
        rec = db.get(ContractRecord, cleared)
        assert rec is not None
        rec.seeded_demo = True
        db.commit()
    before = client.get(f"/api/exposure/programmes/{cleared}").json()
    assert before["demoData"] is True
    assert before["constructionMix"] == {}
    _write(
        tmp_path / "cleared.parquet",
        [_base_row(WS_EXPLIM_NET=1_500_000.0, WS_TOTAL_TIV=1_500_000.0)],
    )
    ingest_ert_fast_parquet(
        tmp_path / "cleared.parquet",
        edm_name=f"EDM_{cleared}",
        programme_id=cleared,
        cedent_name="Was Demo Cedent",
    )
    after = client.get(f"/api/exposure/programmes/{cleared}").json()
    assert after["demoData"] is False
    assert after["totalTivM"] == 1.5
    assert after["edmDatabaseName"]


def test_seeded_demo_total_matches_the_county_schedule():
    from app.exposure.catalog import seed_county_targets
    from app.services.contracts import ContractStore

    contract = ContractStore().get_contract("prog-syn-001")
    assert contract is not None
    best: dict[str, float] = {}
    for row in seed_county_targets(contract):
        best[row.geography_id] = max(best.get(row.geography_id, 0.0), float(row.tiv_m))
    body = client.get("/api/exposure/programmes/prog-syn-001").json()
    assert body["demoData"] is True
    assert abs(body["totalTivM"] - round(sum(best.values()), 2)) < 0.05
    assert body["locationCount"] > len(best)
    assert body["constructionMix"]


def test_demo_seed_records_the_system_job_and_no_address():
    from app.db.models import LineageManifestRecord

    with get_session() as db:
        rows = (
            db.query(LineageManifestRecord)
            .filter(LineageManifestRecord.run_type == "EDM_LOCATION_INGEST")
            .all()
        )
    seeded = [row for row in rows if row.system_job == "Demo book"]
    assert seeded
    assert all(row.actor_address is None and row.category == "business" for row in seeded)


def test_user_upload_replaces_the_demo_file_and_records_the_caller(tmp_path: Path):
    from app.db.models import ExposureGeoRollupRecord, LineageManifestRecord
    from app.exposure.demo_locations import write_demo_location_parquet
    from app.exposure.edm_ingest import demo_edm_name
    from app.services.actor_identity import system_actor
    from app.services.contracts import ContractStore

    pid = _create("Replace Demo Cedent")
    contract = ContractStore().get_contract(pid)
    assert contract is not None
    dest = tmp_path / "demo.parquet"
    assert write_demo_location_parquet(contract, dest) > 0
    with system_actor("Demo book"):
        ingest_ert_fast_parquet(
            dest,
            edm_name=demo_edm_name(pid),
            programme_id=pid,
            cedent_name="Replace Demo Cedent",
            keep_demo=True,
        )
    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        assert rec is not None
        rec.seeded_demo = True
        db.commit()
    before = client.get(f"/api/exposure/programmes/{pid}").json()
    assert before["demoData"] is True
    assert before["totalTivM"] > 0

    caller = TestClient(app, client=("8.8.8.8", 50000))
    upload = tmp_path / "real.parquet"
    _write(upload, [_base_row(WS_EXPLIM_NET=1_500_000.0, WS_TOTAL_TIV=1_500_000.0)])
    with upload.open("rb") as fh:
        uploaded = caller.post(
            "/api/exposure/edm/ingest",
            files={"file": ("real.parquet", fh, "application/octet-stream")},
            data={
                "edmName": f"EDM_{pid}",
                "programmeId": pid,
                "cedentName": "Replace Demo Cedent",
            },
            headers={"X-Forwarded-For": "1.1.1.1"},
        )
    assert uploaded.status_code == 200, uploaded.text
    after = client.get(f"/api/exposure/programmes/{pid}").json()
    assert after["demoData"] is False
    assert after["totalTivM"] == 1.5
    assert after["constructionMix"] == {}
    assert after["sourceFileName"] == "real.parquet"
    assert after["ertStatus"] != "ERT_READY"
    with get_session() as db:
        leftover = (
            db.query(ExposureGeoRollupRecord)
            .filter(
                ExposureGeoRollupRecord.programme_id == pid,
                ExposureGeoRollupRecord.edm_name == demo_edm_name(pid),
            )
            .count()
        )
        event = (
            db.query(LineageManifestRecord)
            .filter(
                LineageManifestRecord.programme_id == pid,
                LineageManifestRecord.summary == "Exposure locations uploaded",
            )
            .one()
        )
    assert leftover == 0
    assert event.actor_address == "8.8.8.8"
    assert event.category == "business"
    assert event.system_job is None


def test_full_demo_budget_is_ordinary_buildings():
    import random

    from app.exposure.demo_locations import plan_location_counts, split_location_dollars

    dollars = {f"c{i}": 2_000_000_000 for i in range(100)}
    counts = plan_location_counts(dollars, full=True)
    total = sum(counts.values())
    assert 100_000 <= total <= 250_000
    average = 200_000_000_000 / total
    assert 500_000 < average < 4_000_000
    parts = split_location_dollars(2_000_000_000, counts["c0"], random.Random(1))
    assert sum(parts) == 2_000_000_000
    assert min(parts) > 0
    assert max(parts) < 50_000_000


def test_demo_points_sit_inside_the_county():
    from app.exposure.demo_locations import place_demo_points
    from app.exposure.state_geo import state_containing

    points = place_demo_points("US-FL-12086", 25.7, -80.2, 36)
    assert len(points) == 36
    assert len({(round(lat, 3), round(lon, 3)) for lat, lon in points}) > 1
    assert {state_containing(lat, lon) for lat, lon in points} == {"FL"}


def test_demo_seed_does_not_store_rows_beside_an_upload(tmp_path: Path):
    from app.db.models import ExposureGeoRollupRecord, ExposureSnapshotRecord
    from app.exposure.demo_locations import write_demo_location_parquet
    from app.exposure.edm_ingest import IngestError, demo_edm_name
    from app.services.contracts import ContractStore

    pid = _create("Seed Race Cedent")
    upload = tmp_path / "real.parquet"
    _write(upload, [_base_row(WS_EXPLIM_NET=2_000_000.0, WS_TOTAL_TIV=2_000_000.0)])
    ingest_ert_fast_parquet(
        upload,
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Seed Race Cedent",
        source_filename="real.parquet",
    )
    contract = ContractStore().get_contract(pid)
    assert contract is not None
    dest = tmp_path / "demo.parquet"
    assert write_demo_location_parquet(contract, dest) > 0
    try:
        ingest_ert_fast_parquet(
            dest,
            edm_name=demo_edm_name(pid),
            programme_id=pid,
            cedent_name="Seed Race Cedent",
            keep_demo=True,
        )
        raise AssertionError("demo ingest should refuse a programme that already has an upload")
    except IngestError:
        pass
    body = client.get(f"/api/exposure/programmes/{pid}").json()
    assert body["totalTivM"] == 2.0
    with get_session() as db:
        names = {
            name
            for (name,) in db.query(ExposureSnapshotRecord.edm_name)
            .filter(ExposureSnapshotRecord.programme_id == pid)
            .all()
        }
        demo_rows = (
            db.query(ExposureGeoRollupRecord)
            .filter(
                ExposureGeoRollupRecord.programme_id == pid,
                ExposureGeoRollupRecord.edm_name == demo_edm_name(pid),
            )
            .count()
        )
    assert names == {f"EDM_{pid}"}
    assert demo_rows == 0


def test_failed_upload_keeps_the_demo_file(tmp_path: Path, monkeypatch):
    from app.exposure.demo_locations import write_demo_location_parquet
    from app.exposure.edm_ingest import demo_edm_name
    from app.services.actor_identity import system_actor
    from app.services.contracts import ContractStore

    pid = _create("Failed Upload Cedent")
    contract = ContractStore().get_contract(pid)
    assert contract is not None
    dest = tmp_path / "demo.parquet"
    assert write_demo_location_parquet(contract, dest) > 0
    with system_actor("Demo book"):
        ingest_ert_fast_parquet(
            dest,
            edm_name=demo_edm_name(pid),
            programme_id=pid,
            cedent_name="Failed Upload Cedent",
            keep_demo=True,
        )
    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        assert rec is not None
        rec.seeded_demo = True
        db.commit()
    before = client.get(f"/api/exposure/programmes/{pid}").json()
    assert before["demoData"] is True
    assert before["totalTivM"] > 0

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("app.exposure.edm_ingest.write_manifest", boom)
    upload = tmp_path / "real.parquet"
    _write(upload, [_base_row(WS_EXPLIM_NET=1_500_000.0, WS_TOTAL_TIV=1_500_000.0)])
    try:
        ingest_ert_fast_parquet(
            upload,
            edm_name=f"EDM_{pid}",
            programme_id=pid,
            cedent_name="Failed Upload Cedent",
            source_filename="real.parquet",
        )
        raise AssertionError("upload should fail")
    except RuntimeError:
        pass
    after = client.get(f"/api/exposure/programmes/{pid}").json()
    assert after["demoData"] is True
    assert after["totalTivM"] == before["totalTivM"]
    assert after["locationCount"] == before["locationCount"]


def test_restart_does_not_rewrite_a_stored_demo_file():
    from app.db.models import DeskPreferenceRecord, ExposureSnapshotRecord
    from app.exposure.demo_locations import seed_demo_locations

    with get_session() as db:
        before = {
            row.programme_id: (row.snapshot_id, row.content_hash, row.location_count)
            for row in db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == "prog-syn-001")
            .all()
        }
        pref = db.get(DeskPreferenceRecord, "demo_location_seed_v2")
        if pref is not None:
            db.delete(pref)
            db.commit()
    assert before
    seed_demo_locations()
    with get_session() as db:
        after = {
            row.programme_id: (row.snapshot_id, row.content_hash, row.location_count)
            for row in db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == "prog-syn-001")
            .all()
        }
    assert after == before


def test_portfolio_hides_a_partial_book_while_demo_data_loads(monkeypatch):
    monkeypatch.setattr(
        "app.exposure.catalog._demo_seed_wire",
        lambda: {"running": True, "done": 3, "total": 34},
    )
    body = client.get("/api/exposure/portfolio", params={"statuses": "ALL"}).json()
    assert body["demoSeed"] == {"running": True, "done": 3, "total": 34}
    assert body["totalTivM"] == 0
    assert body["mapFeatures"] == []


def test_automobile_uses_the_auto_damage_curve():
    from app.exposure.damage_curves import resolve_curve_set

    curve, _notes = resolve_curve_set(None)
    assert curve.dr("Automobile", 100) == curve.dr("AUTO", 100)
    assert curve.dr("Automobile", 100) != curve.dr("COMMERCIAL", 100)
    assert curve.dr("Residential", 100) == curve.dr("RESIDENTIAL", 100)


def test_group_region_scopes_state_rows_and_a_miss_is_not_the_whole_deal():
    farmers = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-farmers-us-27",
            "mode": "PRESET",
            "presetId": "preset-ian-2022",
            "exposedFraction": 0.45,
        },
    )
    assert farmers.status_code == 200, farmers.text
    body = farmers.json()
    detail = client.get("/api/exposure/programmes/prog-farmers-us-27").json()
    assert body["totalTivM"] == detail["totalTivM"]
    assert set(body["tivByRegionPerilM"]) >= {"US-FL-WS", "US-TX-WS", "US-SE-WS"}
    scoped = round(sum(body["tivByRegionPerilM"].values()), 2)
    assert abs(scoped - detail["totalTivM"]) < 0.05
    assert abs(body["exposedTivM"] - round(scoped * 0.45, 4)) < 0.05

    southeast = client.post(
        "/api/exposure/push-through-layers",
        json={"programmeId": "prog-syn-006", "mode": "PRESET", "exposedFraction": 0.45},
    )
    assert southeast.status_code == 200, southeast.text
    se = southeast.json()
    se_detail = client.get("/api/exposure/programmes/prog-syn-006").json()
    assert se["tivByRegionPerilM"].get("US-SE-WS") == se_detail["totalTivM"]
    assert abs(se["exposedTivM"] - round(se_detail["totalTivM"] * 0.45, 4)) < 0.05

    missed = client.post(
        "/api/exposure/push-through-layers",
        json={
            "programmeId": "prog-syn-006",
            "mode": "PRESET",
            "regionPerils": ["US-CA-EQ"],
            "exposedFraction": 0.45,
        },
    )
    assert missed.status_code == 200, missed.text
    miss = missed.json()
    assert miss["exposedTivM"] == 0
    assert miss["groundUpLossM"] == 0


def test_auto_filter_matches_automobile_and_a_region_group_keeps_state_deals(tmp_path: Path):
    pid = _create("Auto Filter Cedent")
    _write(
        tmp_path / "auto.parquet",
        [
            _base_row(
                OCCSCHEME="RMS",
                OCCTYPE=4,
                WS_EXPLIM_NET=1_000_000.0,
                WS_TOTAL_TIV=1_000_000.0,
            )
        ],
    )
    ingest_ert_fast_parquet(
        tmp_path / "auto.parquet",
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Auto Filter Cedent",
    )
    auto = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "ALL", "search": pid, "occupancies": "AUTO"},
    ).json()
    assert auto["programmeCount"] == 1
    assert auto["totalTivM"] == 1.0

    grouped = client.get(
        "/api/exposure/portfolio",
        params={"statuses": "ALL", "regions": "US-SE"},
    ).json()
    assert grouped["programmeCount"] >= 1
    assert grouped["totalTivM"] > 0


def test_combined_filter_counts_a_deal_with_no_matching_row(tmp_path: Path):
    pid = _create("Combo Filter Cedent")
    _write(
        tmp_path / "combo.parquet",
        [
            _base_row(
                LOCID="1",
                CONSTRSCHEME="RMS",
                CONSTRCODE=1,
                OCCSCHEME="RMS",
                OCCTYPE=1,
                YEARBUILT=2015,
                WS_EXPLIM_NET=2_000_000.0,
                WS_TOTAL_TIV=2_000_000.0,
            ),
            _base_row(
                LOCID="2",
                LATITUDE=MIAMI[0] + 0.01,
                LONGITUDE=MIAMI[1] + 0.01,
                CONSTRSCHEME="RMS",
                CONSTRCODE=4,
                OCCSCHEME="RMS",
                OCCTYPE=2,
                YEARBUILT=1980,
                WS_EXPLIM_NET=3_000_000.0,
                WS_TOTAL_TIV=3_000_000.0,
            ),
        ],
    )
    ingest_ert_fast_parquet(
        tmp_path / "combo.parquet",
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Combo Filter Cedent",
    )
    stress = client.post(
        "/api/exposure/portfolio/stress-test",
        json={
            "statuses": ["ALL"],
            "search": pid,
            "eventKind": "HURRICANE",
            "stormId": "AL092022",
            "constructions": ["Wood"],
            "occupancies": ["Commercial"],
        },
    )
    assert stress.status_code == 200, stress.text
    exclusion = stress.json()["summary"]["attributeExclusion"]
    assert exclusion["excludedProgrammeCount"] == 1
    assert exclusion["excludedTivM"] == 5.0

    area = client.get(
        "/api/exposure/portfolio/geography/US-FL-12086",
        params={
            "statuses": "ALL",
            "search": pid,
            "constructions": "Wood",
            "occupancies": "Commercial",
        },
    ).json()
    ids = [row.get("programmeId") for row in area.get("programmes") or area.get("byProgramme") or []]
    assert pid not in ids


def test_demo_stress_note_does_not_deny_attributes():
    stress = client.post(
        "/api/exposure/portfolio/stress-test",
        json={"statuses": ["ALL"], "eventKind": "HURRICANE", "stormId": "AL092022"},
    )
    assert stress.status_code == 200, stress.text
    notes = " ".join(stress.json().get("notes") or [])
    assert "Property attributes were not provided" not in notes
    assert "Demo data" in notes


def test_seed_flag_off_does_not_write_demo_flags(monkeypatch):
    from app.db.models import DeskPreferenceRecord
    from app.services.contracts import ContractStore

    with get_session() as db:
        rec = db.get(ContractRecord, "prog-syn-001")
        assert rec is not None
        rec.seeded_demo = False
        pref = db.get(DeskPreferenceRecord, "seeded_demo_origin_v1")
        if pref is not None:
            db.delete(pref)
        db.commit()
    monkeypatch.setenv("ROARING_LION_SEED_DEMO_BOOK", "off")
    ContractStore().ensure_seeded("sim-unused")
    with get_session() as db:
        rec = db.get(ContractRecord, "prog-syn-001")
        assert rec is not None
        assert rec.seeded_demo is False
        rec.seeded_demo = True
        db.commit()


def test_ask_state_total_matches_stored_counties():
    from app.services.kraken_ask import stored_state_tiv_m

    body = client.get("/api/exposure/programmes/prog-syn-001").json()
    best: dict[str, tuple[str, float]] = {}
    for geo in body["geographies"]:
        region = geo.get("region") or ""
        state = region[3:5] if region.startswith("US-") and len(region) >= 5 else region
        prev = best.get(geo["geographyId"])
        if prev is None or geo["tivM"] > prev[1]:
            best[geo["geographyId"]] = (state, geo["tivM"])
    expected: dict[str, float] = {}
    for state, tiv in best.values():
        expected[state] = round(expected.get(state, 0.0) + tiv, 2)
    assert stored_state_tiv_m("prog-syn-001") == expected
    assert expected
