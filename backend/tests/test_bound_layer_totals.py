"""Bound lists and totals count only layers whose own status is Bound."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_two_layer_deal(name: str) -> dict:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": f"{name} Mutual",
            "programmeName": f"{name} Tower",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "status": "QUOTED",
            "limit": 40.0,
            "attachment": 20.0,
            "depositPremium": 6.0,
            "simSetId": "sim-synth-cat-v1-100k",
            "layers": [
                {"layerCode": "L1", "name": "Working", "limit": 20.0, "attachment": 20.0, "depositPremium": 4.0, "signedLine": 1.0},
                {"layerCode": "L2", "name": "Top", "limit": 20.0, "attachment": 40.0, "depositPremium": 2.0, "signedLine": 1.0},
            ],
        },
    )
    assert created.status_code == 200, created.text
    return created.json()


def test_bound_totals_count_only_the_bound_layer():
    deal = _create_two_layer_deal("BoundOnly")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = next(row for row in layers if row["layerCode"] == "L1")
    top = next(row for row in layers if row["layerCode"] == "L2")

    firm = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": working["nodeId"], "status": "FIRM_ORDER"}, {"nodeId": top["nodeId"], "status": "DECLINED"}]},
    )
    assert firm.status_code == 200, firm.text

    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text

    booked = client.get(f"/api/programmes/{pid}").json()
    assert booked["status"] == "BOUND"
    assert booked["limit"] == 20.0
    assert booked["depositPremium"] == 4.0

    statuses = {row["nodeId"]: row["status"] for row in client.get(f"/api/contracts/{pid}/layers").json()}
    assert statuses[working["nodeId"]] == "BOUND"
    assert statuses[top["nodeId"]] == "DECLINED"

    rollup = client.get("/api/portfolio/rollup", params={"view": "ADJUSTED", "includeHedges": False}).json()
    rows = [row for row in rollup["layerAllocations"] if row["programmeId"] == pid]
    assert [row["layerId"] for row in rows] == [working["nodeId"]]
    assert rows[0]["limit"] == 20.0
    assert rows[0]["premium"] == 4.0

    optimizer = client.get("/api/optimizer/layers", params={"mode": "CURRENT"}).json()
    opt_rows = optimizer if isinstance(optimizer, list) else optimizer.get("layers") or optimizer.get("items") or []
    opt_ids = {row.get("layerId") or row.get("layer_id") for row in opt_rows if row.get("programmeId") == pid or row.get("programme_id") == pid}
    assert working["nodeId"] in opt_ids
    assert top["nodeId"] not in opt_ids

    snap = client.get("/api/portfolio/snapshot-info", params={"asOfDate": "2027-01-01"}).json()
    snap_row = next(row for row in snap["programmes"] if row["programmeId"] == pid)
    assert [row["nodeId"] for row in snap_row["layers"]] == [working["nodeId"]]

    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    added = {
        "nodeId": "lyr-added-no-status",
        "nodeType": "OCC_XL",
        "label": "Added",
        "params": {
            "layerCode": "L3",
            "occLimit": 10.0,
            "occAttachment": 60.0,
            "depositPremium": 1.0,
            "placedShare": 1.0,
        },
    }
    graph["nodes"].append(added)
    saved = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert saved.status_code == 200, saved.text
    added_row = next(row for row in client.get(f"/api/contracts/{pid}/layers").json() if row["nodeId"] == "lyr-added-no-status")
    assert added_row["status"] == "QUOTED"
    after_add = client.get(f"/api/programmes/{pid}").json()
    assert after_add["limit"] == 20.0
    assert after_add["depositPremium"] == 4.0

    silent = client.get(f"/api/programmes/{pid}").json()["graph"]
    for node in silent["nodes"]:
        if node["nodeId"] == "lyr-added-no-status":
            node["params"]["status"] = "BOUND"
    refused = client.put(f"/api/programmes/{pid}/graph", json=silent)
    assert refused.status_code == 422
    assert "Use Bind" in refused.json()["detail"]

    unbound = client.put(f"/api/contracts/{pid}", json={"status": "QUOTED"})
    assert unbound.status_code == 200, unbound.text
    restored = unbound.json()
    assert restored["status"] == "QUOTED"
    assert restored["limit"] == 40.0
    assert restored["depositPremium"] == 6.0
