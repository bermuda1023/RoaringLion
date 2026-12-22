"""A new programme with no uploads shows nothing that was not entered.

American Family is the case James hit: creating the programme must not invent an
exposure database, a house YELT, county geographies, or demo-book losses.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _remove_programmes_created_here():
    before = {row["programmeId"] for row in client.get("/api/contracts").json()}
    yield
    for row in client.get("/api/contracts").json():
        if row["programmeId"] not in before:
            client.delete(
                f"/api/contracts/{row['programmeId']}",
                params={"purgeCompletely": True, "forceBound": True},
            )

_SYNTHETIC_PORTFOLIOS = [
    {
        "portfolioNum": 1,
        "portfolioCode": "PORT_1_RES_COAST",
        "name": "Coastal residential",
        "tivM": 12000,
        "locationCount": 40000,
    },
    {
        "portfolioNum": 2,
        "portfolioCode": "PORT_2_COMM",
        "name": "Commercial",
        "tivM": 8000,
        "locationCount": 2000,
    },
    {
        "portfolioNum": 3,
        "portfolioCode": "PORT_3_HAB_CONDO",
        "name": "Habitational",
        "tivM": 3000,
        "locationCount": 900,
    },
    {
        "portfolioNum": 4,
        "portfolioCode": "PORT_4_INLAND_SCS",
        "name": "Inland SCS",
        "tivM": 1500,
        "locationCount": 600,
    },
]


def _create_american_family() -> dict:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "American Family",
            "programmeName": "XOL SUBMISSION",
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
    return created.json()


def test_new_programme_has_no_fabricated_exposure_yelt_claims_or_notes():
    before_dbs = client.get("/api/cat-models/exposure-dbs").json()
    created = _create_american_family()
    pid = created["programmeId"]
    assert created["simSetId"] == ""
    assert pid not in {
        "prog-farmers-us-27",
        "prog-farmers-us-26",
        "prog-pacific-eq-27",
    }

    exposure = client.get(f"/api/exposure/programmes/{pid}")
    assert exposure.status_code == 200, exposure.text
    body = exposure.json()
    assert body["totalTivM"] == 0
    assert body["locationCount"] == 0
    assert body["geographies"] == []
    assert body["granularTivM"] == {}
    assert body["edmDatabaseName"] == ""
    assert body["ertStatus"] == "NO_EXPOSURE"
    assert body["serverName"] == ""
    for name in ("Miami-Dade", "Harris", "PORT_1_RES_COAST", "Los Angeles"):
        assert name not in exposure.text

    dbs = client.get("/api/cat-models/exposure-dbs").json()
    assert not any(row.get("programmeId") == pid for row in dbs)
    assert len(dbs) == len(before_dbs)

    recipe = client.get(f"/api/programmes/{pid}/model-recipe")
    assert recipe.status_code == 200, recipe.text
    assert recipe.json()["perilRuns"] == []
    assert recipe.json()["compositeSimSetId"] in (None, "")
    dbs_after_recipe = client.get("/api/cat-models/exposure-dbs").json()
    assert not any(row.get("programmeId") == pid for row in dbs_after_recipe)

    executed = client.post(f"/api/programmes/{pid}/model-recipe/execute", json={})
    assert executed.status_code == 422
    assert "No exposure database" in executed.text

    dossier = client.get(f"/api/contracts/{pid}/dossier")
    assert dossier.status_code == 200, dossier.text
    link = dossier.json()["exposureLink"]
    assert link["totalTivM"] == 0
    assert link["locationCount"] == 0
    assert link["geographies"] == []
    assert link["edmDatabaseName"] == ""
    assert dossier.json()["notes"] == []
    assert dossier.json()["claimsCount"] == 0
    assert dossier.json()["modelingLink"]["simSet"] is None
    # No loss file is unknown, not a modelled zero.
    pricing = dossier.json()["pricingLink"]
    assert pricing["programmeExpectedLoss"] is None
    assert pricing["noLossData"] is True

    notes = client.get(f"/api/contracts/{pid}/notes")
    assert notes.status_code == 200
    assert notes.json() == []
    claims = client.get("/api/claims", params={"programmeId": pid})
    assert claims.status_code == 200
    assert claims.json() == []

    burn = client.post(
        "/api/burn-cost/evaluate",
        json={"programmeId": pid, "startYear": 1990, "endYear": 2025, "annualSeverityTrend": 0.03},
    )
    assert burn.status_code == 200, burn.text
    assert burn.json()["eventRows"] == []
    assert burn.json()["averageAnnualBurnM"] == 0.0

    evaluated = client.post(f"/api/programmes/{pid}/evaluate")
    assert evaluated.status_code == 200, evaluated.text
    adjusted = evaluated.json()["views"]["ADJUSTED"]
    layers = [node for node in adjusted if node["nodeType"] in {"OCC_XL", "AGG_XL"}]
    assert layers
    assert all(node["el"] == 0.0 for node in layers)
    assert "sim-synth-cat-v1-100k" not in evaluated.text

    missing = client.post("/api/model-runs", json={"vendor": "RMS", "programmeId": pid, "numTrials": 1000})
    assert missing.status_code == 422
    unknown = client.post("/api/model-runs", json={"vendor": "RMS", "programmeId": "nope", "numTrials": 1000})
    assert unknown.status_code == 404

    # The startup demo book still has its own catalog exposure.
    farmers = client.get("/api/exposure/programmes/prog-farmers-us-27")
    assert farmers.status_code == 200
    assert farmers.json()["totalTivM"] > 0
    assert len(farmers.json()["geographies"]) > 0


def test_uploaded_exposure_is_counted_without_invented_counties():
    created = _create_american_family()
    pid = created["programmeId"]
    stored = client.post(
        "/api/cat-models/exposure-dbs",
        json={
            "dbName": f"EDM_{pid}_UPLOADED",
            "cedentName": "American Family",
            "programmeId": pid,
            "portfolios": [
                {
                    "portfolioNum": 1,
                    "portfolioCode": "AF_UPLOAD_1",
                    "name": "Uploaded locations",
                    "tivM": 250.5,
                    "locationCount": 18,
                }
            ],
        },
    )
    assert stored.status_code == 200, stored.text

    exposure = client.get(f"/api/exposure/programmes/{pid}")
    assert exposure.status_code == 200, exposure.text
    body = exposure.json()
    assert body["edmDatabaseName"] == f"EDM_{pid}_UPLOADED"
    assert body["totalTivM"] == 250.5
    assert body["locationCount"] == 18
    assert body["geographies"] == []
    assert body["granularTivM"] == {}
    assert body["ertStatus"] == "UPLOADED"


def test_synthetic_fingerprint_rows_are_purged_on_read():
    created = _create_american_family()
    pid = created["programmeId"]
    planted = client.post(
        "/api/cat-models/exposure-dbs",
        json={
            "dbName": f"EDM_{pid}_SYNTH",
            "cedentName": "American Family",
            "programmeId": pid,
            "portfolios": _SYNTHETIC_PORTFOLIOS,
        },
    )
    assert planted.status_code == 200, planted.text

    listed = client.get("/api/cat-models/exposure-dbs")
    assert listed.status_code == 200
    assert not any(row.get("programmeId") == pid for row in listed.json())
    exposure = client.get(f"/api/exposure/programmes/{pid}")
    assert exposure.json()["totalTivM"] == 0
    assert exposure.json()["locationCount"] == 0
    assert exposure.json()["geographies"] == []
