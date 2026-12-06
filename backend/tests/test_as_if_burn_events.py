"""As-if burn event columns, empty industry PCS catalogue, and prior-year matching."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.as_if_burn import save_as_if_burn_events
from app.services.industry_pcs import (
    IndustryPcsEvent,
    industry_pcs_count,
    list_industry_pcs_catalogue,
    replace_industry_pcs_catalogue,
)

client = TestClient(app)


def _event(**overrides):
    body = {
        "year": 2022,
        "eventName": "Hurricane Ian",
        "region": "US-FL",
        "peril": "WS",
        "groundUpLoss": 200,
    }
    body.update(overrides)
    return body


def _by_name(rows, name):
    return next(row for row in rows if row["eventName"] == name)


@pytest.fixture(autouse=True)
def _clear_burn_state():
    replace_industry_pcs_catalogue([])
    save_as_if_burn_events("prog-farmers-us-26", [])
    save_as_if_burn_events("prog-farmers-us-27", [])
    yield
    replace_industry_pcs_catalogue([])
    save_as_if_burn_events("prog-farmers-us-26", [])
    save_as_if_burn_events("prog-farmers-us-27", [])


def test_catalogue_ships_empty_and_region_codes_match_the_filter():
    assert industry_pcs_count() == 0
    assert list_industry_pcs_catalogue() == []
    listed = client.get("/api/burn-cost/region-perils")
    assert listed.status_code == 200
    body = listed.json()
    assert "US-FL-WS" in body["regionPerils"]
    assert "US-FL" in body["regions"]
    assert "WS" in body["perils"]
    assert "EQ" in body["perils"]


def test_benchmark_event_stays_unmapped_without_inventing_a_pcs_id():
    response = client.post(
        "/api/burn-cost/evaluate",
        json={"programmeId": "prog-farmers-us-26", "startYear": 2022, "endYear": 2022, "annualSeverityTrend": 0},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["hasPriorYearBurn"] is False
    ian = _by_name(body["eventRows"], "Hurricane Ian (2022)")
    assert ian["pcsId"] is None
    assert ian["pcsStatus"] == "UNMAPPED"
    assert ian["region"] == "US-FL"
    assert ian["peril"] == "WS"
    assert ian["regionPerilKey"] == "US-FL-WS"
    assert ian["industryLossM"] is None
    assert ian["rawGroundUp"] == pytest.approx(156.0)
    assert ian["structureIncluded"] is True
    stored = client.get("/api/burn-cost/events", params={"programmeId": "prog-farmers-us-26"})
    assert stored.json()["events"] == []


def test_typed_pcs_and_industry_loss_and_filter_inclusion():
    response = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 1994,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [
                _event(eventName="Hurricane Ian", pcsId="PCS 44", industryLossM=1200, groundUpLoss=200),
                _event(eventName="Blank industry", pcsId="PCS 45", year=2021, groundUpLoss=180),
                _event(eventName="California Quake", pcsId="PCS 1", year=1994, region="US-CA", peril="EQ", groundUpLoss=200),
            ],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["hasPriorYearBurn"] is False
    ian = _by_name(body["eventRows"], "Hurricane Ian")
    assert ian["pcsId"] == "PCS 44"
    assert ian["pcsStatus"] == "KNOWN"
    assert ian["industryLossM"] == pytest.approx(1200)
    assert ian["region"] == "US-FL"
    assert ian["peril"] == "WS"
    assert ian["structureIncluded"] is True
    assert ian["cededLoss"] > 0
    blank = _by_name(body["eventRows"], "Blank industry")
    assert blank["pcsStatus"] == "KNOWN"
    assert blank["industryLossM"] is None
    quake = _by_name(body["eventRows"], "California Quake")
    assert quake["region"] == "US-CA"
    assert quake["peril"] == "EQ"
    assert quake["structureIncluded"] is False
    assert quake["cededLoss"] == pytest.approx(0)
    assert quake["trendedGroundUp"] == pytest.approx(200)

    saved = client.get("/api/burn-cost/events", params={"programmeId": "prog-farmers-us-27"}).json()["events"]
    assert _by_name(saved, "Hurricane Ian")["pcsStatus"] == "KNOWN"
    assert _by_name(saved, "Blank industry")["industryLossM"] is None


def test_omitted_pcs_is_unmapped_until_one_catalogue_row_matches():
    omitted = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2022,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [_event(eventName="Hurricane Ian")],
        },
    )
    assert omitted.status_code == 200
    row = omitted.json()["eventRows"][0]
    assert row["pcsId"] is None
    assert row["pcsStatus"] == "UNMAPPED"

    replace_industry_pcs_catalogue(
        [
            IndustryPcsEvent(
                pcs_id="PCS 2258",
                event_name="Hurricane Ian",
                year=2022,
                region="US-FL",
                peril="WS",
                industry_loss_m=54500,
            )
        ]
    )
    estimated = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2022,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [_event(eventName="Hurricane Ian", industryLossM=None)],
        },
    )
    assert estimated.status_code == 200
    hit = estimated.json()["eventRows"][0]
    assert hit["pcsId"] == "PCS 2258"
    assert hit["pcsStatus"] == "ESTIMATED"
    assert hit["industryLossM"] is None

    replace_industry_pcs_catalogue(
        [
            IndustryPcsEvent(pcs_id="PCS 2258", event_name="Hurricane Ian", year=2022),
            IndustryPcsEvent(pcs_id="PCS 9999", event_name="Hurricane Ian", year=2022),
        ]
    )
    ambiguous = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2022,
            "endYear": 2022,
            "events": [_event(eventName="hurricane   ian")],
        },
    )
    assert ambiguous.status_code == 200
    missed = ambiguous.json()["eventRows"][0]
    assert missed["pcsId"] is None
    assert missed["pcsStatus"] == "UNMAPPED"


def test_unknown_region_peril_is_rejected():
    response = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "events": [_event(region="US-FL", peril="EQ")],
        },
    )
    assert response.status_code == 422


def test_prior_year_matches_by_pcs_then_by_name_and_year():
    before = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2018,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [_event(eventName="This Year Ian", pcsId="PCS 44", groundUpLoss=120)],
        },
    )
    assert before.status_code == 200
    assert before.json()["hasPriorYearBurn"] is False
    assert before.json()["eventRows"][0]["priorYearRawGroundUp"] is None

    prior = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-26",
            "startYear": 2018,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [
                _event(eventName="Last Year Ian", pcsId="PCS 44", year=2022, groundUpLoss=100, industryLossM=5000),
                _event(eventName="Hail outbreak", year=2021, region="US-TX", peril="WS", groundUpLoss=40),
                _event(eventName="Same Name", pcsId="PCS 9", year=2020, region="US-SE", peril="WS", groundUpLoss=70),
            ],
        },
    )
    assert prior.status_code == 200
    assert prior.json()["hasPriorYearBurn"] is False

    current = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 2018,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [
                _event(eventName="This Year Ian", pcsId="pcs  44", year=2022, groundUpLoss=120),
                _event(eventName="Hail outbreak", year=2021, region="US-TX", peril="WS", groundUpLoss=55),
                _event(eventName="Same Name", pcsId="PCS 8", year=2020, region="US-SE", peril="WS", groundUpLoss=80),
                _event(eventName="Same Name", year=2019, region="US-SE", peril="WS", groundUpLoss=10),
            ],
        },
    )
    assert current.status_code == 200
    body = current.json()
    assert body["hasPriorYearBurn"] is True
    assert _by_name(body["eventRows"], "This Year Ian")["priorYearRawGroundUp"] == pytest.approx(100)
    assert _by_name(body["eventRows"], "Hail outbreak")["priorYearRawGroundUp"] == pytest.approx(40)
    assert _by_name(body["eventRows"], "Hail outbreak")["pcsStatus"] == "UNMAPPED"
    same_name_rows = [row for row in body["eventRows"] if row["eventName"] == "Same Name"]
    assert len(same_name_rows) == 2
    assert all(row["priorYearRawGroundUp"] is None for row in same_name_rows)


def test_event_outside_the_window_does_not_take_the_prior_match():
    prior = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-26",
            "startYear": 1980,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [_event(eventName="Last Year Ian", pcsId="PCS 44", year=2022, groundUpLoss=100)],
        },
    )
    assert prior.status_code == 200

    current = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": "prog-farmers-us-27",
            "startYear": 1994,
            "endYear": 2022,
            "annualSeverityTrend": 0,
            "events": [
                _event(eventName="Outside Window", pcsId="PCS 44", year=1980, groundUpLoss=10),
                _event(eventName="Visible Ian", pcsId="PCS 44", year=2022, groundUpLoss=120),
            ],
        },
    )
    assert current.status_code == 200
    rows = current.json()["eventRows"]
    assert [row["eventName"] for row in rows] == ["Visible Ian"]
    assert rows[0]["priorYearRawGroundUp"] == pytest.approx(100)
