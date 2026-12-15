"""Burn year window defaults and SQLite persistence."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from app.main import app
from app.services.burn_year_window import clear_burn_year_window, default_burn_window

client = TestClient(app)
PROGRAMME = "prog-farmers-us-26"


def setup_function():
    clear_burn_year_window(PROGRAMME)


def teardown_function():
    clear_burn_year_window(PROGRAMME)


def test_default_window_uses_current_year_and_earliest_event():
    today = date(2026, 12, 15)
    assert default_burn_window([], today) == (2026, 2026)
    assert default_burn_window([2017, 2022, 2014], today) == (2014, 2026)
    assert default_burn_window([2028], today) == (2028, 2028)


def test_unsaved_programme_stores_no_years():
    loaded = client.get("/api/burn-cost/year-window", params={"programmeId": PROGRAMME})
    assert loaded.status_code == 200
    body = loaded.json()
    assert body["saved"] is False
    assert body["startYear"] is None
    assert body["endYear"] is None
    assert body["annualSeverityTrend"] is None
    assert body["credibilityWeightBurn"] is None
    missing = client.get("/api/burn-cost/year-window", params={"programmeId": "prog-does-not-exist"})
    assert missing.status_code == 404


def test_saved_window_reloads_for_the_programme():
    saved = client.put(
        "/api/burn-cost/year-window",
        json={
            "programmeId": PROGRAMME,
            "startYear": 2004,
            "endYear": 2018,
            "annualSeverityTrend": 0.02,
            "credibilityWeightBurn": 0.4,
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["saved"] is True
    assert body["startYear"] == 2004
    assert body["endYear"] == 2018
    assert body["annualSeverityTrend"] == 0.02
    assert body["credibilityWeightBurn"] == 0.4

    reloaded = client.get("/api/burn-cost/year-window", params={"programmeId": PROGRAMME})
    assert reloaded.status_code == 200
    assert reloaded.json()["startYear"] == 2004
    assert reloaded.json()["endYear"] == 2018

    replaced = client.put(
        "/api/burn-cost/year-window",
        json={"programmeId": PROGRAMME, "startYear": 1998, "endYear": 2020},
    )
    assert replaced.status_code == 200
    assert replaced.json()["startYear"] == 1998
    assert replaced.json()["endYear"] == 2020

    backwards = client.put(
        "/api/burn-cost/year-window",
        json={"programmeId": PROGRAMME, "startYear": 2020, "endYear": 2010},
    )
    assert backwards.status_code == 422
