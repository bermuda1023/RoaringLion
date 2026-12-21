"""ert_fast Location Parquet ingest, lineage, rollups, and disaster-shape scans."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from app.exposure.edm_ingest import ingest_ert_fast_parquet
from app.exposure.edm_lineage import resolve_programme_lineage
from app.exposure.shape_tiv import count_tiv_in_shapes
from app.main import app
from app.services.contracts import ContractStore

client = TestClient(app)
_CREATED: list[str] = []

# Miami-Dade and Harris centroids from the baked county geo table.
MIAMI = (25.76, -80.19)
HOUSTON = (29.76, -95.37)
# Far outside both counties.
PACIFIC = (10.0, -140.0)


def _location_table(rows: list[dict]) -> pa.Table:
    cols = {
        "LOCID": [r["LOCID"] for r in rows],
        "LATITUDE": [r["LATITUDE"] for r in rows],
        "LONGITUDE": [r["LONGITUDE"] for r in rows],
        "STATE": [r.get("STATE", "") for r in rows],
        "STATECODE": [r.get("STATECODE", "") for r in rows],
        "COUNTY": [r.get("COUNTY", "") for r in rows],
        "COUNTYCODE": [r.get("COUNTYCODE", "") for r in rows],
        "PORTID": [r.get("PORTID", "abcd") for r in rows],
        "PORTNUM": [r.get("PORTNUM", "") for r in rows],
        "PORTNAME": [r.get("PORTNAME", "abcd") for r in rows],
        "FR_EXPLIM_NET": [r.get("FR_EXPLIM_NET", 0.0) for r in rows],
        "WS_EXPLIM_NET": [r.get("WS_EXPLIM_NET", 0.0) for r in rows],
        "EQ_EXPLIM_NET": [r.get("EQ_EXPLIM_NET", 0.0) for r in rows],
        "CS_EXPLIM_NET": [r.get("CS_EXPLIM_NET", 0.0) for r in rows],
        "FL_EXPLIM_NET": [r.get("FL_EXPLIM_NET", 0.0) for r in rows],
        "FR_EXPLIM_NET": [r.get("FR_EXPLIM_NET", 0.0) for r in rows],
        "TR_EXPLIM_NET": [r.get("TR_EXPLIM_NET", 0.0) for r in rows],
        "WS_TOTAL_TIV": [r.get("WS_TOTAL_TIV", r.get("WS_EXPLIM_NET", 0.0)) for r in rows],
        "EQ_TOTAL_TIV": [r.get("EQ_TOTAL_TIV", r.get("EQ_EXPLIM_NET", 0.0)) for r in rows],
        "CS_TOTAL_TIV": [r.get("CS_TOTAL_TIV", r.get("CS_EXPLIM_NET", 0.0)) for r in rows],
    }
    return pa.table(cols)


def _write_parquet(path: Path, rows: list[dict]) -> Path:
    pq.write_table(_location_table(rows), path)
    return path


def _create_programme(name: str = "EDM Ingest Cedent", perils: list[str] | None = None) -> str:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": name,
            "programmeName": "Location snapshot XOL",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "limit": 25.0,
            "attachment": 50.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-FL-WS"],
            "perils": perils or ["WS"],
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


def test_ert_fast_ingest_partitions_and_rolls_up_county_state(tmp_path: Path):
    pid = _create_programme("Rollup Cedent")
    parquet = _write_parquet(
        tmp_path / "loc.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATE": "FL",
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTID": "abcd",
                "PORTNAME": "abcd",
                "WS_EXPLIM_NET": 2_000_000.0,
                "EQ_EXPLIM_NET": 500_000.0,
                "CS_EXPLIM_NET": 250_000.0,
            },
            {
                "LOCID": "2",
                "LATITUDE": MIAMI[0] + 0.01,
                "LONGITUDE": MIAMI[1] + 0.01,
                "STATE": "FL",
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTID": "abcd",
                "PORTNAME": "abcd",
                "WS_EXPLIM_NET": 3_000_000.0,
            },
            {
                "LOCID": "3",
                "LATITUDE": HOUSTON[0],
                "LONGITUDE": HOUSTON[1],
                "STATE": "TX",
                "STATECODE": "TX",
                "COUNTY": "Harris",
                "COUNTYCODE": "201",
                "PORTID": "abcd",
                "PORTNAME": "abcd",
                "WS_EXPLIM_NET": 4_000_000.0,
            },
        ],
    )
    result = ingest_ert_fast_parquet(
        parquet,
        edm_name=f"EDM_{pid}",
        programme_id=pid,
        cedent_name="Rollup Cedent",
        currency="USD",
    )
    assert result["locationCount"] == 3
    assert result["snapshots"][0]["portfolioId"] == "abcd"
    assert result["snapshots"][0]["sourceType"] == "ert_fast_parquet"
    assert result["manifestId"]

    counties = client.get(
        f"/api/exposure/edm/EDM_{pid}/rollups",
        params={"grain": "county", "peril": "WS", "programmeId": pid},
    )
    assert counties.status_code == 200, counties.text
    by_geoid = {row["geoid"]: row for row in counties.json()["rows"]}
    assert by_geoid["12086"]["tivM"] == 5.0
    assert by_geoid["12086"]["locationCount"] == 2
    assert by_geoid["48201"]["tivM"] == 4.0
    assert counties.json()["locationRowsRead"] is False

    states = client.get(
        f"/api/exposure/edm/EDM_{pid}/rollups",
        params={"grain": "state", "peril": "WS", "programmeId": pid},
    )
    by_state = {row["state"]: row["tivM"] for row in states.json()["rows"]}
    assert by_state["FL"] == 5.0
    assert by_state["TX"] == 4.0

    exposure = client.get(f"/api/exposure/programmes/{pid}")
    assert exposure.status_code == 200, exposure.text
    body = exposure.json()
    geo_ids = {g["geographyId"] for g in body["geographies"]}
    assert "US-FL-12086" in geo_ids
    assert "US-TX-48201" in geo_ids
    miami = next(g for g in body["geographies"] if g["geographyId"] == "US-FL-12086" and g["peril"] == "WS")
    assert miami["tivM"] == 5.0
    # Max-across-perils at county grain: Miami WS 5 + Harris WS 4
    assert body["totalTivM"] == 9.0
    assert body["locationCount"] == 3


def test_http_ingest_and_one_to_many_lineage(tmp_path: Path):
    pid = _create_programme("Lineage Many")
    parquet = _write_parquet(
        tmp_path / "many.parquet",
        [
            {
                "LOCID": "10",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "12086",
                "PORTID": "abcd",
                "PORTNAME": "abcd",
                "WS_EXPLIM_NET": 1_000_000.0,
                "CS_EXPLIM_NET": 800_000.0,
                "EQ_EXPLIM_NET": 600_000.0,
            }
        ],
    )
    links = [
        {"edmName": f"EDM_{pid}", "portfolioId": "abcd", "peril": "WS", "yeltId": "yelt-hu"},
        {"edmName": f"EDM_{pid}", "portfolioId": "abcd", "peril": "CS", "yeltId": "yelt-scs"},
        {"edmName": f"EDM_{pid}", "portfolioId": "abcd", "peril": "EQ", "yeltId": "yelt-eq"},
    ]
    with parquet.open("rb") as fh:
        uploaded = client.post(
            "/api/exposure/edm/ingest",
            files={"file": ("many.parquet", fh, "application/octet-stream")},
            data={
                "edmName": f"EDM_{pid}",
                "programmeId": pid,
                "cedentName": "Lineage Many",
                "lineageJson": json.dumps(links),
            },
        )
    assert uploaded.status_code == 200, uploaded.text
    lineage = client.get(f"/api/programmes/{pid}/exposure-lineage")
    assert lineage.status_code == 200, lineage.text
    body = lineage.json()
    assert body["mapping"] == "one_to_many"
    assert body["manifestId"]
    assert any(step.get("label") == "Programme" for step in body["breadcrumb"])
    perils = {slot["peril"] for slot in body["portfolios"][0]["perils"]}
    assert perils == {"WS", "CS", "EQ"}
    yelts = {slot["yeltId"] for slot in body["portfolios"][0]["perils"]}
    assert yelts == {"yelt-hu", "yelt-scs", "yelt-eq"}


def test_one_to_one_portfolio_per_peril_yelt(tmp_path: Path):
    pid = _create_programme("Lineage One")
    parquet = _write_parquet(
        tmp_path / "one.parquet",
        [
            {
                "LOCID": "21",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTID": "hu-port",
                "PORTNAME": "Hurricane portfolio",
                "WS_EXPLIM_NET": 1_500_000.0,
            },
            {
                "LOCID": "22",
                "LATITUDE": HOUSTON[0],
                "LONGITUDE": HOUSTON[1],
                "STATECODE": "TX",
                "COUNTYCODE": "201",
                "PORTID": "eq-port",
                "PORTNAME": "EQ portfolio",
                "EQ_EXPLIM_NET": 2_500_000.0,
            },
        ],
    )
    ingest_ert_fast_parquet(
        parquet,
        edm_name=f"EDM_{pid}_ONE",
        programme_id=pid,
        cedent_name="Lineage One",
    )
    saved = client.put(
        f"/api/programmes/{pid}/exposure-lineage",
        json={
            "links": [
                {
                    "edmName": f"EDM_{pid}_ONE",
                    "portfolioId": "hu-port",
                    "peril": "WS",
                    "yeltId": "yelt-hu-only",
                    "lossRunId": "lr-hu",
                },
                {
                    "edmName": f"EDM_{pid}_ONE",
                    "portfolioId": "eq-port",
                    "peril": "EQ",
                    "yeltId": "yelt-eq-only",
                    "lossRunId": "lr-eq",
                },
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["mapping"] == "one_to_one"
    ports = {p["portfolioId"]: p for p in body["portfolios"]}
    assert ports["hu-port"]["perils"][0]["yeltId"] == "yelt-hu-only"
    assert ports["eq-port"]["perils"][0]["lossRunId"] == "lr-eq"


def test_shape_tiv_counts_real_locations_inside_polygon(tmp_path: Path):
    pid = _create_programme("Shape Cedent")
    parquet = _write_parquet(
        tmp_path / "shape.parquet",
        [
            {
                "LOCID": "in",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTID": "abcd",
                "WS_EXPLIM_NET": 7_000_000.0,
            },
            {
                "LOCID": "out",
                "LATITUDE": HOUSTON[0],
                "LONGITUDE": HOUSTON[1],
                "STATECODE": "TX",
                "COUNTY": "Harris",
                "COUNTYCODE": "201",
                "PORTID": "abcd",
                "WS_EXPLIM_NET": 9_000_000.0,
            },
            {
                "LOCID": "ocean",
                "LATITUDE": PACIFIC[0],
                "LONGITUDE": PACIFIC[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTID": "abcd",
                "WS_EXPLIM_NET": 11_000_000.0,
            },
        ],
    )
    ingest_ert_fast_parquet(
        parquet,
        edm_name=f"EDM_{pid}_SHAPE",
        programme_id=pid,
        cedent_name="Shape Cedent",
    )
    contracts = [c for c in ContractStore().list_contracts() if c.programme_id == pid]
    result = count_tiv_in_shapes([_miami_poly()], contracts, peril="WS")
    assert result["synthetic"] is False
    assert result["locationsInside"] == 1
    assert result["totalTivM"] == 7.0
    assert result["byClient"][0]["client"] == "Shape Cedent"
    assert result["byClient"][0]["programmeId"] == pid
    assert result["byProgramme"][0]["programmeId"] == pid

    http = client.post(
        "/api/exposure/shape-tiv",
        json={"geometries": [_miami_poly()], "peril": "WS", "statuses": ["QUOTED"]},
    )
    assert http.status_code == 200, http.text
    assert http.json()["synthetic"] is False
    assert http.json()["totalTivM"] >= 7.0
    clients = {row["client"] for row in http.json()["byClient"]}
    assert "Shape Cedent" in clients


def test_shape_tiv_empty_without_location_parquet_invents_nothing():
    pid = _create_programme("Empty Shape Cedent")
    stored = client.post(
        "/api/cat-models/exposure-dbs",
        json={
            "dbName": f"EDM_{pid}_CATALOG_ONLY",
            "cedentName": "Empty Shape Cedent",
            "programmeId": pid,
            "portfolios": [
                {
                    "portfolioNum": 1,
                    "portfolioCode": "CATALOG_ONLY",
                    "name": "Catalog totals only",
                    "tivM": 250.5,
                    "locationCount": 18,
                }
            ],
        },
    )
    assert stored.status_code == 200, stored.text
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    assert exposure["totalTivM"] == 250.5
    assert exposure["geographies"] == []

    contracts = [c for c in ContractStore().list_contracts() if c.programme_id == pid]
    result = count_tiv_in_shapes([_miami_poly()], contracts)
    assert result["synthetic"] is False
    assert result["totalTivM"] == 0.0
    assert result["locationsInside"] == 0
    assert result["locationsEvaluated"] == 0
    assert any("not invented" in note.lower() or "Location rows were not invented" in note for note in result["notes"])

    http = client.post("/api/exposure/shape-tiv", json={"geometries": [_miami_poly()]})
    assert http.status_code == 200
    assert http.json()["synthetic"] is False
    empty_clients = {row["client"] for row in http.json()["byClient"]}
    assert "Empty Shape Cedent" not in empty_clients


def test_ingest_rejects_parquet_without_tiv_columns(tmp_path: Path):
    path = tmp_path / "bad.parquet"
    pq.write_table(
        pa.table({"LOCID": ["1"], "LATITUDE": [25.0], "LONGITUDE": [-80.0]}),
        path,
    )
    with path.open("rb") as fh:
        bad = client.post(
            "/api/exposure/edm/ingest",
            files={"file": ("bad.parquet", fh, "application/octet-stream")},
            data={"edmName": "EDM_BAD"},
        )
    assert bad.status_code == 422
    assert "TIV" in bad.text


def test_ingest_uses_portnum_for_recipe_tiv(tmp_path: Path):
    pid = _create_programme("Portnum Cedent")
    parquet = _write_parquet(
        tmp_path / "portnum.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTID": "abcd",
                "PORTNUM": 7,
                "PORTNAME": "abcd",
                "WS_EXPLIM_NET": 4_000_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(
        parquet,
        edm_name=f"EDM_{pid}_PORTNUM",
        programme_id=pid,
        cedent_name="Portnum Cedent",
    )
    listed = client.get("/api/cat-models/exposure-dbs").json()
    edm = next(row for row in listed if row["dbName"] == f"EDM_{pid}_PORTNUM")
    assert edm["portfolios"][0]["portfolioNum"] == 7
    assert edm["portfolios"][0]["geocodingPct"] == 100.0
    saved = client.put(
        f"/api/programmes/{pid}/model-recipe",
        json={
            "perilRuns": [
                {
                    "perils": ["WS"],
                    "edmDatabaseName": f"EDM_{pid}_PORTNUM",
                    "portfolioNums": [7],
                }
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["perilRuns"][0]["activeTivM"] == 4.0
    resolved = resolve_programme_lineage(pid)
    assert resolved["links"][0]["portfolioId"] == "7"


def test_existing_rollup_table_gains_currency_column(tmp_path: Path):
    from sqlalchemy import create_engine, inspect, text

    from app.db.database import ensure_exposure_geo_rollup_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE exposure_geo_rollups ("
                "rollup_id VARCHAR(160) PRIMARY KEY, "
                "snapshot_id VARCHAR(80), "
                "programme_id VARCHAR(80), "
                "edm_name VARCHAR(160), "
                "portfolio_id VARCHAR(80), "
                "peril VARCHAR(8), "
                "grain VARCHAR(12), "
                "geography_id VARCHAR(40), "
                "geoid VARCHAR(16), "
                "name VARCHAR(160), "
                "state VARCHAR(8), "
                "tiv_m FLOAT, "
                "location_count INTEGER, "
                "lat FLOAT, "
                "lon FLOAT"
                ")"
            )
        )
    ensure_exposure_geo_rollup_columns(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("exposure_geo_rollups")}
    assert "currency" in cols
    ensure_exposure_geo_rollup_columns(engine)


def test_wf_query_reads_fr_without_rewriting_peril(tmp_path: Path):
    pid = _create_programme("Wildfire Cedent")
    parquet = _write_parquet(
        tmp_path / "wf.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTNUM": 1,
                "FR_EXPLIM_NET": 1_250_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(parquet, edm_name=f"EDM_{pid}_WF", programme_id=pid, cedent_name="Wildfire Cedent")
    rows = client.get(
        f"/api/exposure/edm/EDM_{pid}_WF/rollups",
        params={"grain": "county", "peril": "WF", "programmeId": pid},
    ).json()
    assert rows["rows"]
    assert all(row["peril"] == "FR" for row in rows["rows"])
    saved = client.put(
        f"/api/programmes/{pid}/exposure-lineage",
        json={
            "links": [
                {
                    "edmName": f"EDM_{pid}_WF",
                    "portfolioId": "1",
                    "peril": "WF",
                    "yeltId": "yelt-wf",
                }
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["links"][0]["peril"] == "WF"
    contracts = [c for c in ContractStore().list_contracts() if c.programme_id == pid]
    result = count_tiv_in_shapes([_miami_poly()], contracts, peril="WF")
    assert result["peril"] == "WF"
    assert result["totalTivM"] == 1.25
    assert result["synthetic"] is False


def test_fr_peril_stays_fr(tmp_path: Path):
    pid = _create_programme("Fire Cedent")
    parquet = _write_parquet(
        tmp_path / "fr.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTNUM": 1,
                "FR_EXPLIM_NET": 1_250_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(parquet, edm_name=f"EDM_{pid}_FR", programme_id=pid, cedent_name="Fire Cedent")
    rows = client.get(
        f"/api/exposure/edm/EDM_{pid}_FR/rollups",
        params={"grain": "county", "peril": "FR", "programmeId": pid},
    ).json()
    assert rows["currency"]
    assert rows["manifestId"]
    assert rows["rows"][0]["peril"] == "FR"
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    assert any(g["peril"] == "FR" for g in exposure["geographies"])
    assert all(g["coastalBand"] == "" for g in exposure["geographies"])


def test_ask_county_totals_max_across_perils(tmp_path: Path):
    pid = _create_programme("Ask County Cedent")
    parquet = _write_parquet(
        tmp_path / "ask.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTNUM": 1,
                "WS_EXPLIM_NET": 5_000_000.0,
                "EQ_EXPLIM_NET": 2_000_000.0,
                "FR_EXPLIM_NET": 1_000_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(parquet, edm_name=f"EDM_{pid}_ASK", programme_id=pid, cedent_name="Ask County Cedent")
    listed = client.get("/api/cat-models/exposure-dbs").json()
    edm = next(row for row in listed if row["dbName"] == f"EDM_{pid}_ASK")
    # Ask reads portfolios_json counties; ingest stores max-across-perils, not a peril sum.
    from app.services.kraken_ask_context import _county_totals
    import json as _json
    from app.db.database import get_session
    from app.db.models import ExposureDatabaseRecord

    with get_session() as db:
        rec = db.get(ExposureDatabaseRecord, f"EDM_{pid}_ASK")
        ports = _json.loads(rec.portfolios_json)
    totals = _county_totals(ports[0])
    assert totals["Miami-Dade"] == 5.0
    assert edm["valuationDate"] == ""


def test_recipe_fallback_lineage_still_resolves():
    pid = _create_programme("Recipe Lineage")
    stored = client.post(
        "/api/cat-models/exposure-dbs",
        json={
            "dbName": f"EDM_{pid}_RECIPE",
            "cedentName": "Recipe Lineage",
            "programmeId": pid,
            "portfolios": [
                {"portfolioNum": 1, "portfolioCode": "P1", "name": "One", "tivM": 10, "locationCount": 2}
            ],
        },
    )
    assert stored.status_code == 200, stored.text
    saved = client.put(
        f"/api/programmes/{pid}/model-recipe",
        json={
            "perilRuns": [
                {
                    "perils": ["WS", "CS"],
                    "edmDatabaseName": f"EDM_{pid}_RECIPE",
                    "portfolioNums": [1],
                }
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    resolved = resolve_programme_lineage(pid)
    assert resolved["source"] == "recipe_peril_runs"
    assert resolved["mapping"] == "one_to_many"


def _ingest_miami(tmp_path: Path, pid: str, edm: str, cedent: str, tiv: float, currency: str = "USD", port: str = "1"):
    parquet = _write_parquet(
        tmp_path / f"{edm}-{port}.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTNUM": port,
                "PORTNAME": port,
                "WS_EXPLIM_NET": tiv,
            }
        ],
    )
    return ingest_ert_fast_parquet(
        parquet,
        edm_name=edm,
        programme_id=pid,
        cedent_name=cedent,
        currency=currency,
    )


def test_two_portfolios_same_county_sum_on_map(tmp_path: Path):
    pid = _create_programme("Two Port Cedent")
    parquet = _write_parquet(
        tmp_path / "two.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTNUM": 1,
                "WS_EXPLIM_NET": 5_000_000.0,
            },
            {
                "LOCID": "2",
                "LATITUDE": MIAMI[0] + 0.01,
                "LONGITUDE": MIAMI[1] + 0.01,
                "STATECODE": "FL",
                "COUNTY": "Miami-Dade",
                "COUNTYCODE": "086",
                "PORTNUM": 2,
                "WS_EXPLIM_NET": 3_000_000.0,
            },
        ],
    )
    ingest_ert_fast_parquet(parquet, edm_name=f"EDM_{pid}_TWO", programme_id=pid, cedent_name="Two Port Cedent")
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    miami = next(g for g in exposure["geographies"] if g["geographyId"] == "US-FL-12086" and g["peril"] == "WS")
    assert miami["tivM"] == 8.0
    assert miami["locationCount"] == 2
    assert exposure["totalTivM"] == 8.0
    geo = client.get("/api/exposure/portfolio/geography/US-FL-12086", params={"statuses": "ALL"}).json()
    row = next(p for p in geo["programmes"] if p["programmeId"] == pid)
    assert row["tivM"] == 8.0


def test_programme_exposure_refuses_mixed_currency(tmp_path: Path):
    pid = _create_programme("Mixed Ccy Cedent")
    _ingest_miami(tmp_path, pid, f"EDM_{pid}_USD", "Mixed Ccy Cedent", 5_000_000.0, "USD")
    houston = _write_parquet(
        tmp_path / "eur.parquet",
        [
            {
                "LOCID": "2",
                "LATITUDE": HOUSTON[0],
                "LONGITUDE": HOUSTON[1],
                "STATECODE": "TX",
                "COUNTY": "Harris",
                "COUNTYCODE": "201",
                "PORTNUM": 1,
                "WS_EXPLIM_NET": 4_000_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(
        houston,
        edm_name=f"EDM_{pid}_EUR",
        programme_id=pid,
        cedent_name="Mixed Ccy Cedent",
        currency="EUR",
    )
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    assert exposure["currency"] == "MIXED"
    assert exposure["totalTivM"] == 0.0
    from app.services.kraken_ask_context import _exposure_aggregate

    ask = _exposure_aggregate(pid)
    assert ask["currency"] == "MIXED"
    assert ask["totalTivM"] == 0.0


def test_same_edm_name_two_clients_do_not_overwrite(tmp_path: Path):
    pid_a = _create_programme("Client A Shared")
    pid_b = _create_programme("Client B Shared")
    shared = f"EDM_SHARED_{pid_a}"
    _ingest_miami(tmp_path, pid_a, shared, "Client A Shared", 5_000_000.0)
    _ingest_miami(tmp_path, pid_b, shared, "Client B Shared", 9_000_000.0)
    a = client.get(f"/api/exposure/programmes/{pid_a}").json()
    b = client.get(f"/api/exposure/programmes/{pid_b}").json()
    assert a["totalTivM"] == 5.0
    assert b["totalTivM"] == 9.0

    pid_c = _create_programme("Same Client Two Progs")
    pid_d = _create_programme("Same Client Two Progs")
    shared_same = f"EDM_SAME_{pid_c}"
    _ingest_miami(tmp_path, pid_c, shared_same, "Same Client Two Progs", 5_000_000.0)
    _ingest_miami(tmp_path, pid_d, shared_same, "Same Client Two Progs", 9_000_000.0)
    c = client.get(f"/api/exposure/programmes/{pid_c}").json()
    d = client.get(f"/api/exposure/programmes/{pid_d}").json()
    assert c["totalTivM"] == 5.0
    assert c["geographies"]
    assert d["totalTivM"] == 9.0


def test_map_wf_filter_reads_fr_rollups(tmp_path: Path):
    pid = _create_programme("Fire Map Cedent", perils=["FR"])
    parquet = _write_parquet(
        tmp_path / "firemap.parquet",
        [
            {
                "LOCID": "1",
                "LATITUDE": MIAMI[0],
                "LONGITUDE": MIAMI[1],
                "STATECODE": "FL",
                "COUNTYCODE": "086",
                "PORTNUM": 1,
                "FR_EXPLIM_NET": 1_250_000.0,
            }
        ],
    )
    ingest_ert_fast_parquet(parquet, edm_name=f"EDM_{pid}_FIREMAP", programme_id=pid, cedent_name="Fire Map Cedent")
    exposure = client.get(f"/api/exposure/programmes/{pid}").json()
    assert any(g["peril"] == "FR" for g in exposure["geographies"])
    geo = client.get(
        "/api/exposure/portfolio/geography/US-FL-12086",
        params={"statuses": "ALL", "perils": "WF"},
    ).json()
    ids = {p["programmeId"] for p in geo.get("programmes", [])}
    assert any(g["peril"] == "FR" and g["tivM"] == 1.25 for g in exposure["geographies"])
    assert pid in ids


def test_calculated_exposure_breadcrumbs_include_hashes(tmp_path: Path):
    pid = _create_programme("Hash Cedent")
    ingested = _ingest_miami(tmp_path, pid, f"EDM_{pid}_HASH", "Hash Cedent", 2_000_000.0)
    assert ingested["breadcrumb"]
    assert any(step.get("contentHash") for step in ingested["breadcrumb"])
    saved = client.put(
        f"/api/programmes/{pid}/exposure-lineage",
        json={"links": [{"edmName": f"EDM_{pid}_HASH", "portfolioId": "1", "peril": "WS", "yeltId": "y1"}]},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["manifestId"]
    assert any(step.get("contentHash") for step in body["breadcrumb"])
    rolls = client.get(
        f"/api/exposure/edm/EDM_{pid}_HASH/rollups",
        params={"grain": "county", "programmeId": pid},
    ).json()
    assert rolls["manifestId"]
    assert any(step.get("contentHash") for step in rolls["breadcrumb"])
    empty = client.post("/api/exposure/shape-tiv", json={"geometries": []})
    assert empty.status_code == 200
    assert empty.json()["manifestId"]
    assert empty.json()["breadcrumb"]
    shaped = client.post(
        "/api/exposure/shape-tiv",
        json={"geometries": [_miami_poly()], "peril": "WS", "statuses": ["QUOTED"]},
    )
    assert shaped.status_code == 200
    assert shaped.json()["manifestId"]
    hashes = {step.get("contentHash") for step in shaped.json()["breadcrumb"]}
    assert ingested["contentHash"] in hashes
