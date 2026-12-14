"""Yearly exposure and as-if events survive a reload. Empty programmes stay empty."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.services.as_if_burn import save_as_if_burn_events
from app.services.exposure_trend import clear_exposure_trend

client = TestClient(app)
PROGRAMME = "prog-farmers-us-26"


def setup_function():
    clear_exposure_trend(PROGRAMME)
    save_as_if_burn_events(PROGRAMME, [])


def teardown_function():
    clear_exposure_trend(PROGRAMME)
    save_as_if_burn_events(PROGRAMME, [])


def test_new_programme_exposure_is_empty():
    loaded = client.get("/api/burn-cost/exposure", params={"programmeId": PROGRAMME})
    assert loaded.status_code == 200
    body = loaded.json()
    assert body["rows"] == []
    assert body["exposureTrendBasis"] == "NONE"
    assert body["trendReferenceYear"] is None
    missing = client.get("/api/burn-cost/exposure", params={"programmeId": "prog-does-not-exist"})
    assert missing.status_code == 404


def test_exposure_replace_merge_and_reload():
    saved = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": PROGRAMME,
            "mode": "replace",
            "exposureTrendBasis": "TIV",
            "trendReferenceYear": 2020,
            "rows": [
                {"year": 2019, "premiumM": 40, "tivM": 1000, "currency": "USD", "sourceFilename": "loss.xlsx"},
                {"year": 2020, "premiumM": 55, "tivM": 1500, "currency": "USD", "sourceFilename": "loss.xlsx"},
            ],
        },
    )
    assert saved.status_code == 200
    assert [row["year"] for row in saved.json()["rows"]] == [2019, 2020]

    merged = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": PROGRAMME,
            "mode": "merge",
            "exposureTrendBasis": "PREMIUM",
            "trendReferenceYear": 2021,
            "rows": [
                {"year": 2020, "premiumM": 80},
                {"year": 2021, "policyCount": 1200, "sourceFilename": "second.xlsx"},
            ],
        },
    )
    assert merged.status_code == 200
    rows = {row["year"]: row for row in merged.json()["rows"]}
    assert rows[2019]["tivM"] == 1000
    assert rows[2019]["premiumM"] == 40
    assert rows[2020]["premiumM"] == 80
    assert rows[2020]["tivM"] == 1500
    assert rows[2021]["policyCount"] == 1200
    assert merged.json()["exposureTrendBasis"] == "PREMIUM"
    assert merged.json()["trendReferenceYear"] == 2021

    reloaded = client.get("/api/burn-cost/exposure", params={"programmeId": PROGRAMME})
    assert [row["year"] for row in reloaded.json()["rows"]] == [2019, 2020, 2021]

    replaced = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": PROGRAMME,
            "mode": "replace",
            "exposureTrendBasis": "TIV",
            "trendReferenceYear": 2019,
            "rows": [{"year": 2019, "tivM": 1100}],
        },
    )
    assert replaced.status_code == 200
    assert [row["year"] for row in replaced.json()["rows"]] == [2019]
    assert replaced.json()["rows"][0]["premiumM"] is None


def test_exposure_year_keeps_document_page_and_snippet():
    snippet = "Direct Premium Written 2023 $17.2B policy count 1,200"
    saved = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": PROGRAMME,
            "mode": "replace",
            "exposureTrendBasis": "PREMIUM",
            "trendReferenceYear": 2023,
            "rows": [
                {
                    "year": 2023,
                    "premiumM": 17200,
                    "policyCount": 1200,
                    "currency": "USD",
                    "sourceFilename": "Company Update.pdf",
                    "sourceDocument": "Company Update.pdf",
                    "sourcePage": "2",
                    "sourceSnippet": snippet,
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    row = saved.json()["rows"][0]
    assert row["sourceDocument"] == "Company Update.pdf"
    assert row["sourcePage"] == "2"
    assert row["sourceSnippet"] == snippet

    merged = client.put(
        "/api/burn-cost/exposure",
        json={
            "programmeId": PROGRAMME,
            "mode": "merge",
            "rows": [{"year": 2023, "premiumM": 18000}],
        },
    )
    assert merged.status_code == 200, merged.text
    kept = merged.json()["rows"][0]
    assert kept["premiumM"] == 18000
    assert kept["sourceDocument"] == "Company Update.pdf"
    assert kept["sourcePage"] == "2"
    assert kept["sourceSnippet"] == snippet

    reloaded = client.get("/api/burn-cost/exposure", params={"programmeId": PROGRAMME})
    assert reloaded.json()["rows"][0]["sourceSnippet"] == snippet


def test_as_if_events_edit_and_delete_persist():
    created = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": PROGRAMME,
            "startYear": 2010,
            "endYear": 2025,
            "annualSeverityTrend": 0,
            "events": [
                {
                    "year": 2018,
                    "eventName": "Bob",
                    "region": "US-FL",
                    "peril": "WS",
                    "groundUpLoss": 12,
                }
            ],
        },
    )
    assert created.status_code == 200
    stored = client.get("/api/burn-cost/events", params={"programmeId": PROGRAMME})
    assert stored.status_code == 200
    assert stored.json()["events"][0]["eventName"] == "Bob"
    assert stored.json()["events"][0]["groundUpLoss"] == 12

    edited = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": PROGRAMME,
            "startYear": 2010,
            "endYear": 2025,
            "annualSeverityTrend": 0,
            "events": [
                {
                    "year": 2018,
                    "eventName": "Charles",
                    "region": "US-FL",
                    "peril": "WS",
                    "groundUpLoss": 18,
                    "industryLossM": 40,
                }
            ],
        },
    )
    assert edited.status_code == 200
    renamed = client.get("/api/burn-cost/events", params={"programmeId": PROGRAMME}).json()["events"]
    assert len(renamed) == 1
    assert renamed[0]["eventName"] == "Charles"
    assert renamed[0]["groundUpLoss"] == 18
    assert renamed[0]["industryLossM"] == 40

    cleared = client.post(
        "/api/burn-cost/evaluate",
        json={
            "programmeId": PROGRAMME,
            "startYear": 2010,
            "endYear": 2025,
            "annualSeverityTrend": 0,
            "events": [],
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["eventRows"] == []
    assert client.get("/api/burn-cost/events", params={"programmeId": PROGRAMME}).json()["events"] == []
