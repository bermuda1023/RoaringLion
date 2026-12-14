"""Phase 2b Tests: Hours-Clause Grouping, Historical As-If & Burn Cost, Versioned Live Claims."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.engine.burn_cost import group_by_hours_clause
from app.main import app
from app.models.domain import DeterministicLossRow


def test_hours_clause_grouping_merges_within_window():
    rows = [
        DeterministicLossRow(loss_id="1", event_name="Squall A", occurrence_datetime="2027-09-10T00:00:00Z", region_peril_key="US-FL-WS", ground_up_loss=60.0),
        DeterministicLossRow(loss_id="2", event_name="Squall B", occurrence_datetime="2027-09-12T12:00:00Z", region_peril_key="US-FL-WS", ground_up_loss=40.0),
        DeterministicLossRow(loss_id="3", event_name="Later Storm", occurrence_datetime="2027-09-25T00:00:00Z", region_peril_key="US-FL-WS", ground_up_loss=50.0),
    ]
    grouped = group_by_hours_clause(rows, hours_clause=72)
    assert len(grouped) == 2
    assert grouped[0].ground_up_loss == pytest.approx(100.0)
    assert grouped[1].ground_up_loss == pytest.approx(50.0)


def test_burn_cost_and_live_claims_versioning():
    client = TestClient(app)

    # 1. Historical As-If Burn Cost (1990-2025)
    r_bc = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 1990,
            "endYear": 2025,
            "annualSeverityTrend": 0.03,
            "credibilityWeightBurn": 0.35,
        },
    )
    assert r_bc.status_code == 200
    bc = r_bc.json()
    assert bc["numYears"] == 36
    assert bc["eventRows"] == []
    assert bc["averageAnnualBurnM"] == 0.0
    assert "Andrew" not in r_bc.text
    assert "Northridge" not in r_bc.text
    assert "Katrina" not in r_bc.text
    assert "Wilma" not in r_bc.text
    assert bc["credibilityBlendedElM"] is not None
    assert bc["recommendedTechnicalRolPct"] > 0.0

    # 2. Live Claims intake -> revision (never overwrites v1) -> chronological recovery statement
    r_c1 = client.post(
        "/api/claims",
        json={
            "claimNo": "CLM-2027-001",
            "programmeId": "prog-farmers-us-27",
            "eventName": "Hurricane Delta (FL)",
            "occurrenceDatetime": "2027-09-04T10:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 100.0,
            "status": "ESTIMATE",
            "note": "Initial PCS flash estimate",
        },
    )
    assert r_c1.status_code == 200
    cid = r_c1.json()["claimId"]
    assert r_c1.json()["currentVersion"] == 1

    r_rev = client.post(
        f"/api/claims/{cid}/revise",
        json={"groundUpLoss": 125.0, "status": "CASE_RESERVE", "note": "Cedent bordereaux reserve update"},
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["currentVersion"] == 2
    assert len(r_rev.json()["versions"]) == 2  # v1 preserved!

    r_eval = client.post("/api/claims/evaluate/prog-farmers-us-27")
    assert r_eval.status_code == 200
    assert r_eval.json()["totalCeded"] > 0.0


def _history(name: str, loss: float, year: int = 2018) -> dict:
    return {
        "year": year,
        "eventName": name,
        "occurrenceDatetime": f"{year}-09-14T12:00:00Z",
        "regionPerilKey": "US-TX-WS",
        "groundUpLoss": loss,
    }


def _burn(client: TestClient, history: list[dict]) -> dict:
    response = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2018,
            "endYear": 2018,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": history,
        },
    )
    assert response.status_code == 200
    return response.json()


def test_edit_all_claim_fields_delete_and_recalculate_burn():
    client = TestClient(app)
    created = client.post(
        "/api/claims",
        json={
            "claimNo": "CLM-EDIT-BASE",
            "programmeId": "prog-farmers-us-27",
            "eventName": "Hurricane Original",
            "occurrenceDatetime": "2017-09-10T12:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 80.0,
            "status": "ESTIMATE",
            "currency": "USD",
            "note": "Initial advice",
        },
    )
    assert created.status_code == 200
    cid = created.json()["claimId"]
    other = client.post(
        "/api/claims",
        json={
            "claimNo": "CLM-EDIT-OTHER",
            "programmeId": "prog-farmers-us-27",
            "eventName": "Other storm",
            "occurrenceDatetime": "2019-08-01T12:00:00Z",
            "regionPerilKey": "US-FL-WS",
            "groundUpLoss": 5.0,
            "status": "OPEN",
            "note": "Hold",
        },
    )
    assert other.status_code == 200
    other_id = other.json()["claimId"]
    try:
        patched = client.patch(
            f"/api/claims/{cid}",
            json={
                "claimNo": "CLM-EDIT-ALL",
                "eventName": "Hurricane Edited",
                "occurrenceDatetime": "2018-09-14T08:30:00Z",
                "regionPerilKey": "US-TX-WS",
                "currency": "EUR",
                "groundUpLoss": 42.5,
                "status": "PAID",
                "note": "Updated after bordereau",
                "layer": "L1",
            },
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["claimNo"] == "CLM-EDIT-ALL"
        assert body["eventName"] == "Hurricane Edited"
        assert body["occurrenceDatetime"] == "2018-09-14T08:30:00Z"
        assert body["regionPerilKey"] == "US-TX-WS"
        assert body["currency"] == "EUR"
        assert body["latestStatus"] == "PAID"
        assert body["latestGroundUpLoss"] == pytest.approx(42.5)
        assert body["currentVersion"] == 2
        assert body["versions"][0]["groundUpLoss"] == pytest.approx(80.0)
        assert body["versions"][0]["note"] == "Initial advice"
        assert body["versions"][-1]["note"] == "Updated after bordereau"
        assert body["versions"][-1]["status"] == "PAID"

        renamed = client.put(f"/api/claims/{cid}", json={"eventName": "Hurricane Renamed"})
        assert renamed.status_code == 200
        assert renamed.json()["eventName"] == "Hurricane Renamed"
        assert renamed.json()["currentVersion"] == 2
        assert renamed.json()["latestGroundUpLoss"] == pytest.approx(42.5)
        assert renamed.json()["latestStatus"] == "PAID"
        assert renamed.json()["claimNo"] == "CLM-EDIT-ALL"

        reloaded = TestClient(app).get("/api/claims", params={"programmeId": "prog-farmers-us-27"})
        assert reloaded.status_code == 200
        stored = next(row for row in reloaded.json() if row["claimId"] == cid)
        assert stored["eventName"] == "Hurricane Renamed"
        assert stored["currency"] == "EUR"
        assert stored["latestGroundUpLoss"] == pytest.approx(42.5)

        clash = client.patch(f"/api/claims/{cid}", json={"claimNo": "CLM-EDIT-OTHER"})
        assert clash.status_code == 409
        blank = client.patch(f"/api/claims/{cid}", json={"eventName": "  "})
        assert blank.status_code == 422
        assert client.patch(f"/api/claims/{cid}", json={"groundUpLoss": -1}).status_code == 422

        high = _burn(client, [_history("Hurricane Renamed", 150.0)])
        low = _burn(client, [_history("Hurricane Renamed", 90.0)])
        assert high["eventRows"][0]["rawGroundUp"] == pytest.approx(150.0)
        assert low["eventRows"][0]["rawGroundUp"] == pytest.approx(90.0)
        assert high["yearlyRows"][0]["rawGroundUp"] != low["yearlyRows"][0]["rawGroundUp"]
        assert high["yearlyRows"][0]["cededLoss"] > low["yearlyRows"][0]["cededLoss"]
        assert high["averageAnnualBurnM"] > low["averageAnnualBurnM"]
        cleared = _burn(client, [])
        assert cleared["eventRows"] == []
        assert cleared["yearlyRows"][0]["rawGroundUp"] == pytest.approx(0.0)
        assert cleared["yearlyRows"][0]["eventsCount"] == 0
        assert cleared["averageAnnualBurnM"] < high["averageAnnualBurnM"]

        removed = client.delete(f"/api/claims/{cid}")
        assert removed.status_code == 200
        assert removed.json()["claimId"] == cid
        gone = client.get("/api/claims", params={"programmeId": "prog-farmers-us-27"})
        assert all(row["claimId"] != cid for row in gone.json())
        assert client.delete(f"/api/claims/{cid}").status_code == 404
        assert client.put(f"/api/claims/{cid}", json={"eventName": "Missing"}).status_code == 404
    finally:
        client.delete(f"/api/claims/{cid}")
        client.delete(f"/api/claims/{other_id}")


def test_new_programme_with_no_claims_has_no_fabricated_burn_events():
    client = TestClient(app)
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "American Family",
            "programmeName": "XOL SUBMISSION",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "limit": 25.0,
            "attachment": 50.0,
            "depositPremium": 4.0,
            "regionPerils": ["US-FL-WS"],
        },
    )
    assert created.status_code == 200, created.text
    programme_id = created.json()["programmeId"]

    claims = client.get("/api/claims", params={"programmeId": programme_id})
    assert claims.status_code == 200
    assert claims.json() == []
    notes = client.get(f"/api/contracts/{programme_id}/notes")
    assert notes.status_code == 200
    assert notes.json() == []

    omitted = client.post(
        "/api/burn-cost/evaluate",
        json={"programmeId": programme_id, "startYear": 1990, "endYear": 2025, "annualSeverityTrend": 0.03},
    )
    assert omitted.status_code == 200, omitted.text
    body = omitted.json()
    assert body["eventRows"] == []
    assert body["averageAnnualBurnM"] == 0.0
    assert all(row["eventsCount"] == 0 and row["rawGroundUp"] == 0.0 for row in body["yearlyRows"])
    for name in ("Andrew", "Northridge", "Kobe", "Lothar", "Charley", "Frances", "Katrina", "Wilma"):
        assert name not in omitted.text

    explicit = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": programme_id,
            "startYear": 2018,
            "endYear": 2018,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": [],
        },
    )
    assert explicit.status_code == 200
    assert explicit.json()["eventRows"] == []

    echoed = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": programme_id,
            "startYear": 2018,
            "endYear": 2018,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": [
                {
                    "year": 2018,
                    "eventName": "Real Storm",
                    "occurrenceDatetime": "2018-09-14T12:00:00Z",
                    "regionPerilKey": "US-FL-WS",
                    "groundUpLoss": 150.0,
                    "sourceRef": "claim:abc",
                }
            ],
        },
    )
    assert echoed.status_code == 200, echoed.text
    row = echoed.json()["eventRows"][0]
    assert row["eventName"] == "Real Storm"
    assert row["rawGroundUp"] == pytest.approx(150.0)
    assert row["sourceRef"] == "claim:abc"
    cleared = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": programme_id,
            "startYear": 2018,
            "endYear": 2018,
            "annualSeverityTrend": 0.0,
            "customOwnHistory": [],
        },
    )
    assert cleared.json()["eventRows"] == []
    assert cleared.json()["averageAnnualBurnM"] == 0.0

    backtest = client.post("/api/backtest/matrix", json={"startYear": 1992, "endYear": 1992})
    assert backtest.status_code == 200, backtest.text
    assert backtest.json()["years"][0]["events"] == []
    assert "Andrew" not in backtest.text
