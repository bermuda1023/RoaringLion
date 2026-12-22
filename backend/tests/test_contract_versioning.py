"""Expected-version writes for deal, layer, and graph saves."""

from __future__ import annotations

import threading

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

STALE = "This deal was saved from an outdated version"


def _create(name: str) -> dict:
    r = client.post(
        "/api/contracts",
        json={
            "cedentName": f"{name} Mutual",
            "programmeName": f"{name} Cat XL",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "office": "BDA",
            "underwriter": "Lead Underwriter",
            "broker": "Broker A",
            "status": "QUOTED",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "inceptionDate": "2027-01-01",
            "expiryDate": "2027-12-31",
            "limit": 40.0,
            "attachment": 60.0,
            "depositPremium": 8.0,
            "rol": 0.2,
            "writtenLine": 0.5,
            "signedLine": 0.4,
            "brokeragePct": 0.1,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _contract(pid: str) -> dict:
    rows = client.get("/api/contracts").json()
    return next(c for c in rows if c["programmeId"] == pid)


def test_stale_deal_save_is_refused_and_does_not_overwrite():
    created = _create("StaleDeal")
    pid = created["programmeId"]
    version = created["version"]
    first = client.put(f"/api/contracts/{pid}", json={"limit": 21.0, "expectedVersion": version})
    assert first.status_code == 200, first.text
    stale = client.put(f"/api/contracts/{pid}", json={"limit": 42.0, "expectedVersion": version})
    assert stale.status_code == 409, stale.text
    assert STALE in stale.json()["detail"]
    stored = _contract(pid)
    assert stored["limit"] == 21.0
    assert stored["version"] == first.json()["version"]


def test_stale_layer_save_is_refused_and_does_not_overwrite():
    created = _create("StaleLayer")
    pid = created["programmeId"]
    version = created["version"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    node_id = layers[0]["nodeId"]
    first = client.put(
        f"/api/contracts/{pid}/layers",
        json={"expectedVersion": version, "layers": [{"nodeId": node_id, "limit": 11.0}]},
    )
    assert first.status_code == 200, first.text
    current = _contract(pid)
    stale = client.put(
        f"/api/contracts/{pid}/layers",
        json={"expectedVersion": version, "layers": [{"nodeId": node_id, "limit": 22.0}]},
    )
    assert stale.status_code == 409, stale.text
    assert STALE in stale.json()["detail"]
    stored = client.get(f"/api/contracts/{pid}/layers").json()
    assert stored[0]["limit"] == 11.0
    assert _contract(pid)["version"] == current["version"]


def test_stale_graph_save_is_refused_and_does_not_overwrite():
    created = _create("StaleGraph")
    pid = created["programmeId"]
    version = created["version"]
    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    graph_a = {**graph, "name": "GRAPH-A"}
    first = client.put(f"/api/programmes/{pid}/graph?expectedVersion={version}", json=graph_a)
    assert first.status_code == 200, first.text
    graph_b = {**graph, "name": "GRAPH-B"}
    stale = client.put(f"/api/programmes/{pid}/graph?expectedVersion={version}", json=graph_b)
    assert stale.status_code == 409, stale.text
    assert STALE in stale.json()["detail"]
    stored = client.get(f"/api/programmes/{pid}").json()
    assert stored["graph"]["name"] == "GRAPH-A"


def test_two_simultaneous_deal_saves_one_wins_one_is_refused():
    created = _create("RaceDeal")
    pid = created["programmeId"]
    version = created["version"]
    results: list[tuple[float, int, str]] = []

    def save(limit: float) -> None:
        r = client.put(f"/api/contracts/{pid}", json={"limit": limit, "expectedVersion": version})
        detail = r.json().get("detail", "") if r.status_code != 200 else ""
        results.append((limit, r.status_code, detail if isinstance(detail, str) else str(detail)))

    t1 = threading.Thread(target=save, args=(21.0,))
    t2 = threading.Thread(target=save, args=(42.0,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    codes = sorted(code for _, code, _ in results)
    assert codes == [200, 409], results
    refused = next(detail for _, code, detail in results if code == 409)
    assert STALE in refused
    stored = _contract(pid)
    winner = next(limit for limit, code, _ in results if code == 200)
    assert stored["limit"] == winner
    assert stored["version"] == version + 1


def test_save_without_expected_version_is_refused():
    created = _create("NeedVersion")
    pid = created["programmeId"]
    r = client.put(f"/api/contracts/{pid}", json={"limit": 18.0, "expectedVersion": None})
    assert r.status_code == 422, r.text
    assert "expectedVersion" in r.json()["detail"]
    assert _contract(pid)["limit"] == 40.0
