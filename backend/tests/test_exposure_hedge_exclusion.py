"""Outwards hedges must not inflate Exposure map inwards TIV or footprint lists."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from app.exposure.edm_ingest import ingest_ert_fast_parquet
from app.exposure.shape_tiv import count_tiv_in_shapes
from app.main import app
from app.services.contracts import ContractStore

client = TestClient(app)
_CREATED: list[str] = []

MIAMI = (25.76, -80.19)


def _write_miami_parquet(path: Path, tiv: float) -> Path:
    table = pa.table(
        {
            "LOCID": ["mia-1"],
            "LATITUDE": [MIAMI[0]],
            "LONGITUDE": [MIAMI[1]],
            "STATECODE": ["FL"],
            "COUNTY": ["Miami-Dade"],
            "COUNTYCODE": ["086"],
            "PORTID": ["abcd"],
            "WS_EXPLIM_NET": [tiv],
            "WS_TOTAL_TIV": [tiv],
            "FR_EXPLIM_NET": [tiv],
        }
    )
    pq.write_table(table, path)
    return path


def _create_programme(*, name: str, direction: str, is_hedge: bool) -> str:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": name,
            "programmeName": f"{name} XL",
            "status": "QUOTED",
            "direction": direction,
            "isHedge": is_hedge,
            "structure": "OCC_XL",
            "limit": 25.0,
            "attachment": 5.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    _CREATED.append(pid)
    return pid


def teardown_function():
    while _CREATED:
        pid = _CREATED.pop()
        client.delete(f"/api/contracts/{pid}")


def _miami_poly() -> dict:
    return {
        "type": "Polygon",
        "coordinates": [[
            [-80.40, 25.55],
            [-80.00, 25.55],
            [-80.00, 25.95],
            [-80.40, 25.95],
            [-80.40, 25.55],
        ]],
    }


def test_shape_and_watch_exposure_leave_retired_deals_out_of_all(tmp_path: Path):
    quoted = _create_programme(name="Active Shape Mutual", direction="ASSUMED", is_hedge=False)
    retired = _create_programme(name="Retired Shape Mutual", direction="ASSUMED", is_hedge=False)
    updated = client.put(f"/api/contracts/{retired}", json={"status": "EXPIRED"})
    assert updated.status_code == 200, updated.text
    for pid, name in ((quoted, "Active Shape Mutual"), (retired, "Retired Shape Mutual")):
        ingest_ert_fast_parquet(
            _write_miami_parquet(tmp_path / f"{pid}.parquet", 5_000_000.0),
            edm_name=f"EDM_{pid}_SHAPE",
            programme_id=pid,
            cedent_name=name,
        )
    poly = _miami_poly()
    for endpoint in ("/api/exposure/shape-tiv", "/api/live/watches-warnings/exposure"):
        for extra in ({}, {"statuses": ["ALL"]}):
            res = client.post(endpoint, json={"geometries": [poly], "peril": "WS", **extra})
            assert res.status_code == 200, res.text
            ids = {row["programmeId"] for row in res.json()["byProgramme"]}
            assert quoted in ids
            assert retired not in ids
        named = client.post(endpoint, json={"geometries": [poly], "peril": "WS", "statuses": ["EXPIRED"]})
        assert named.status_code == 200, named.text
        named_ids = {row["programmeId"] for row in named.json()["byProgramme"]}
        assert retired in named_ids
        assert quoted not in named_ids


def test_outwards_hedge_is_excluded_from_shape_tiv_and_drawn_shape_footprint(tmp_path: Path):
    inwards_id = _create_programme(name="Inwards Florida Mutual", direction="ASSUMED", is_hedge=False)
    hedge_id = _create_programme(name="RoaringLion UNL Retro", direction="EXTERNAL_RETRO", is_hedge=True)

    ingest_ert_fast_parquet(
        _write_miami_parquet(tmp_path / "inwards.parquet", 7_000_000.0),
        edm_name=f"EDM_{inwards_id}_SHAPE",
        programme_id=inwards_id,
        cedent_name="Inwards Florida Mutual",
    )
    ingest_ert_fast_parquet(
        _write_miami_parquet(tmp_path / "hedge.parquet", 7_000_000.0),
        edm_name=f"EDM_{hedge_id}_SHAPE",
        programme_id=hedge_id,
        cedent_name="RoaringLion UNL Retro",
    )

    contracts = [c for c in ContractStore().list_contracts() if c.programme_id in {inwards_id, hedge_id}]
    shape = count_tiv_in_shapes([_miami_poly()], contracts, peril="WS")
    assert shape["totalTivM"] == 7.0
    assert {row["programmeId"] for row in shape["byProgramme"]} == {inwards_id}
    assert all(row.get("client") != "RoaringLion UNL Retro" for row in shape["byClient"])
    assert shape["byProgramme"][0]["programmeId"] == inwards_id

    http_shape = client.post(
        "/api/exposure/shape-tiv",
        json={"geometries": [_miami_poly()], "peril": "WS", "statuses": ["QUOTED"]},
    )
    assert http_shape.status_code == 200, http_shape.text
    shape_body = http_shape.json()
    shape_ids = {row["programmeId"] for row in shape_body["byProgramme"]}
    assert inwards_id in shape_ids
    assert hedge_id not in shape_ids
    assert "RoaringLion UNL Retro" not in {row["client"] for row in shape_body["byClient"]}

    drawn = client.post(
        "/api/exposure/drawn-shape-tiv",
        json={"geometry": _miami_poly(), "peril": "WS", "statuses": ["QUOTED"]},
    )
    assert drawn.status_code == 200, drawn.text
    drawn_body = drawn.json()
    drawn_ids = {row["programmeId"] for row in drawn_body["byProgramme"]}
    assert inwards_id in drawn_ids
    assert hedge_id not in drawn_ids
    assert drawn_body["programmesImpacted"] == len(drawn_body["byProgramme"])
    assert all(row["cedentName"] != "RoaringLion UNL Retro" for row in drawn_body["byClient"])
    inwards_row = next(row for row in drawn_body["byProgramme"] if row["programmeId"] == inwards_id)
    assert inwards_row["tivM"] == 7.0
    assert drawn_body["totalTivM"] == 7.0

    geo = client.get(
        "/api/exposure/portfolio/geography/US-FL-12086",
        params={"statuses": "QUOTED"},
    )
    assert geo.status_code == 200, geo.text
    geo_ids = {row["programmeId"] for row in geo.json()["programmes"]}
    assert inwards_id in geo_ids
    assert hedge_id not in geo_ids

    book = client.get("/api/exposure/portfolio", params={"statuses": "QUOTED"}).json()
    book_ids = {row["programmeId"] for row in book["clients"]}
    assert inwards_id in book_ids
    assert hedge_id not in book_ids
    assert "RoaringLion UNL Retro" not in book["availableCedents"]


def test_shape_stress_still_evaluates_hedge_recoveries_without_double_counting_tiv(tmp_path: Path):
    inwards_id = _create_programme(name="Inwards Florida Mutual", direction="ASSUMED", is_hedge=False)
    hedge_id = _create_programme(name="RoaringLion UNL Retro", direction="EXTERNAL_RETRO", is_hedge=True)

    ingest_ert_fast_parquet(
        _write_miami_parquet(tmp_path / "inwards.parquet", 20_000_000.0),
        edm_name=f"EDM_{inwards_id}_SHAPE",
        programme_id=inwards_id,
        cedent_name="Inwards Florida Mutual",
    )
    ingest_ert_fast_parquet(
        _write_miami_parquet(tmp_path / "hedge.parquet", 20_000_000.0),
        edm_name=f"EDM_{hedge_id}_SHAPE",
        programme_id=hedge_id,
        cedent_name="RoaringLion UNL Retro",
    )

    stress = client.post(
        "/api/exposure/portfolio/stress-test",
        json={
            "statuses": ["QUOTED"],
            "eventKind": "SHAPE",
            "eventName": "Miami drawn shape",
            "shapeGeometry": _miami_poly(),
            "shapePerilTiv": "WS",
            "eventPeril": "WS",
            "damageRatio": 0.50,
        },
    )
    assert stress.status_code == 200, stress.text
    body = stress.json()
    by_id = {row["programmeId"]: row for row in body["programmes"]}
    assert inwards_id in by_id
    assert hedge_id in by_id
    assert by_id[hedge_id]["direction"] == "EXTERNAL_RETRO"
    assert by_id[inwards_id]["exposedTivM"] == 20.0
    # Inwards exposure is counted once; the hedge's duplicated locations stay out of book TIV.
    assert body["summary"]["exposedTivM"] == 20.0
    assert body["summary"]["totalGroundUpLossM"] == by_id[inwards_id]["groundUpLossM"]
    assert body["summary"]["retroRecoveryM"] == by_id[hedge_id]["cededLossM"]
    assert body["summary"]["grossCededLossM"] == by_id[inwards_id]["cededLossM"]


def _write_la_wf_parquet(path: Path, tiv: float) -> Path:
    table = pa.table(
        {
            "LOCID": ["la-1"],
            "LATITUDE": [34.05],
            "LONGITUDE": [-118.25],
            "STATECODE": ["CA"],
            "COUNTY": ["Los Angeles"],
            "COUNTYCODE": ["037"],
            "PORTID": ["abcd"],
            "FR_EXPLIM_NET": [tiv],
        }
    )
    pq.write_table(table, path)
    return path


def test_wildfire_radius_excludes_hedge_tiv_but_radius_stress_still_evaluates_hedge(tmp_path: Path):
    inwards = client.post(
        "/api/contracts",
        json={
            "cedentName": "Pacific Wildfire Mutual",
            "programmeName": "CA Wildfire XL",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 25.0,
            "attachment": 5.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-CA-WF"],
            "perils": ["WF"],
        },
    )
    assert inwards.status_code == 200, inwards.text
    inwards_id = inwards.json()["programmeId"]
    _CREATED.append(inwards_id)

    hedge = client.post(
        "/api/contracts",
        json={
            "cedentName": "RoaringLion UNL Retro",
            "programmeName": "CA Wildfire Retro XL",
            "status": "QUOTED",
            "direction": "EXTERNAL_RETRO",
            "isHedge": True,
            "structure": "OCC_XL",
            "limit": 25.0,
            "attachment": 5.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-CA-WF"],
            "perils": ["WF"],
        },
    )
    assert hedge.status_code == 200, hedge.text
    hedge_id = hedge.json()["programmeId"]
    _CREATED.append(hedge_id)

    ingest_ert_fast_parquet(
        _write_la_wf_parquet(tmp_path / "inwards-wf.parquet", 20_000_000.0),
        edm_name=f"EDM_{inwards_id}_WF",
        programme_id=inwards_id,
        cedent_name="Pacific Wildfire Mutual",
    )
    ingest_ert_fast_parquet(
        _write_la_wf_parquet(tmp_path / "hedge-wf.parquet", 20_000_000.0),
        edm_name=f"EDM_{hedge_id}_WF",
        programme_id=hedge_id,
        cedent_name="RoaringLion UNL Retro",
    )

    perimeters = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "LA Canyon Fire", "state": "CA", "acres": 12000},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [-118.6, 33.8], [-117.9, 33.8], [-117.9, 34.3], [-118.6, 34.3], [-118.6, 33.8]
                    ]],
                },
            }
        ],
    }
    radius = client.post(
        "/api/exposure/wildfire/radius-clause",
        json={
            "centerLat": 34.05,
            "centerLon": -118.25,
            "radiusMiles": 150.0,
            "perimeters": perimeters,
            "statuses": ["QUOTED"],
        },
    )
    assert radius.status_code == 200, radius.text
    radius_ids = {row["programmeId"] for row in radius.json()["byProgramme"]}
    assert inwards_id in radius_ids
    assert hedge_id not in radius_ids
    assert radius.json()["summary"]["totalCircleTivM"] == 20.0

    stress = client.post(
        "/api/exposure/portfolio/stress-test",
        json={
            "statuses": ["QUOTED"],
            "eventKind": "WILDFIRE_RADIUS",
            "radiusCenterLat": 34.05,
            "radiusCenterLon": -118.25,
            "radiusMiles": 150.0,
            "radiusPerimeters": perimeters,
            "radiusUseCircleTiv": True,
            "eventPeril": "WF",
            "damageRatio": 0.50,
        },
    )
    assert stress.status_code == 200, stress.text
    by_id = {row["programmeId"]: row for row in stress.json()["programmes"]}
    assert inwards_id in by_id
    assert hedge_id in by_id
    assert by_id[hedge_id]["direction"] == "EXTERNAL_RETRO"
    assert by_id[hedge_id]["exposedTivM"] == 20.0
    assert by_id[hedge_id]["impactStatus"] != "NO_OVERLAP"
    assert stress.json()["summary"]["exposedTivM"] == by_id[inwards_id]["exposedTivM"]
    assert stress.json()["summary"]["retroRecoveryM"] >= by_id[hedge_id]["cededLossM"]
