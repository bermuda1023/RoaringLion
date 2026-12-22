"""Estimated signed line, participation basis, and the occurrence view of a solved book."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.engine.deal_analytics import SOLVER_BASIS, participation_basis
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


def test_participation_basis_keeps_bound_on_the_signed_line():
    assert participation_basis("BOUND", 0.2) == ("SIGNED", "Signed line")
    assert participation_basis("BOUND_FOR_OPS", None)[0] == "SIGNED"
    assert participation_basis("QUOTED", 0.18) == ("ESTIMATED_SIGNED", "Estimated signed line")
    assert participation_basis("FIRM_ORDER", None) == ("WRITTEN", "Written line")
    # A declined deal is left out of both books. A stored estimate still names the basis.
    assert participation_basis("DECLINED", None)[0] == "WRITTEN"


def test_estimated_signed_line_roundtrip():
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Lone Star Mutual",
            "programmeName": "Estimated Line XL",
            "status": "QUOTED",
            "writtenLine": 0.15,
            "signedLine": 0.12,
            "regionPerils": ["US-TX-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    pid = body["programmeId"]
    assert body["estimatedSignedLine"] is None

    updated = client.put(f"/api/contracts/{pid}", json={"estimatedSignedLine": 0.11})
    assert updated.status_code == 200, updated.text
    assert updated.json()["estimatedSignedLine"] == 0.11

    programme = client.get(f"/api/programmes/{pid}")
    assert programme.status_code == 200
    assert programme.json()["estimatedSignedLine"] == 0.11

    cleared = client.put(f"/api/contracts/{pid}", json={"estimatedSignedLine": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["estimatedSignedLine"] is None

    rejected = client.put(f"/api/contracts/{pid}", json={"estimatedSignedLine": 1.4})
    assert rejected.status_code == 422


def test_tail_view_is_labeled_aggregate_and_does_not_resolve():
    resp = client.post(
        "/api/optimizer/tail-view",
        json={"view": "ADJUSTED", "layers": [], "includeInForceHedges": False},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["solverBasis"] == SOLVER_BASIS == "AEP"
    assert "does not" in body["note"]
    assert [point["returnPeriod"] for point in body["epCurve"]] == [10, 25, 50, 100, 200, 250, 500, 1000]
    assert {"oep", "aep", "oepTvar", "aepTvar"} <= set(body["epCurve"][0])


def test_japan_typhoon_deal_analytics_has_both_tails_and_the_line():
    resp = client.get("/api/programmes/prog-syn-018/deal-analytics")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["solverBasis"] == "AEP"
    assert body["status"] == "BOUND"
    assert body["lineBasis"] == "SIGNED"
    assert set(body["views"]) == {"UNADJUSTED", "ADJUSTED"}
    adjusted = body["views"]["ADJUSTED"]
    assert [point["returnPeriod"] for point in adjusted["programmeFull"]["epCurve"]] == [
        10, 25, 50, 100, 200, 250, 500, 1000,
    ]
    assert adjusted["programmeFull"]["epCurve"][0]["oep"] >= 0
    assert adjusted["programmeLine"]["epCurve"]
    layers = [node for node in adjusted["nodes"] if node["kind"] == "LAYER"]
    assert len(layers) == 3
    assert any(node["kind"] == "SOURCE" for node in adjusted["nodes"])
    assert any(node["kind"] == "FILTER" for node in adjusted["nodes"])
    current = adjusted["current"]
    assert current["grossFull"]["epDeltas"]
    assert current["netLine"]["epDeltas"]
    assert "withProfit" in current["grossFull"]
    assert len(current["layers"]) == 3
    assert adjusted["programmeFull"]["epByPeril"] or adjusted["programmeFull"]["epByRegion"]
