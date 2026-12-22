"""Layer-level bind: choose layers, refuse ineligible ones, all-or-nothing."""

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
            "layers": [
                {"layerCode": "L1", "name": "Working", "limit": 20.0, "attachment": 20.0, "depositPremium": 4.0, "signedLine": 0.5},
                {"layerCode": "L2", "name": "Top", "limit": 20.0, "attachment": 40.0, "depositPremium": 2.0, "signedLine": 0.5},
            ],
        },
    )
    assert created.status_code == 200, created.text
    return created.json()


def _set_layer_status(programme_id: str, node_id: str, status: str) -> None:
    saved = client.put(
        f"/api/contracts/{programme_id}/layers",
        json={"layers": [{"nodeId": node_id, "status": status}]},
    )
    assert saved.status_code == 200, saved.text


def test_bind_selected_layers_and_leave_declined_layer_unbound():
    deal = _create_two_layer_deal("PartialBind")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert len(layers) == 2
    working = next(row for row in layers if row["layerCode"] == "L1")
    top = next(row for row in layers if row["layerCode"] == "L2")

    refused = client.put(f"/api/contracts/{pid}", json={"status": "BOUND"})
    assert refused.status_code == 422
    assert "does not bind a layer" in refused.json()["detail"]
    assert client.get(f"/api/programmes/{pid}").json()["status"] == "QUOTED"

    _set_layer_status(pid, working["nodeId"], "FIRM_ORDER")
    _set_layer_status(pid, top["nodeId"], "DECLINED")

    preview = {row["nodeId"]: row for row in client.get(f"/api/programmes/{pid}/bind-preview").json()}
    assert preview[working["nodeId"]]["canBind"] is True
    assert preview[top["nodeId"]]["canBind"] is False
    assert "DECLINED" in preview[top["nodeId"]]["reason"]
    assert "Authorized or Firm Order" in preview[top["nodeId"]]["reason"]

    blocked = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"], top["nodeId"]], "actorName": "Alex Binder"},
    )
    assert blocked.status_code == 422
    after_block = {row["nodeId"]: row["status"] for row in client.get(f"/api/contracts/{pid}/layers").json()}
    assert after_block[working["nodeId"]] == "FIRM_ORDER"
    assert after_block[top["nodeId"]] == "DECLINED"
    assert client.get(f"/api/programmes/{pid}").json()["status"] == "QUOTED"

    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text
    body = bound.json()
    assert body["contract"]["status"] == "BOUND"
    statuses = {row["nodeId"]: row["status"] for row in client.get(f"/api/contracts/{pid}/layers").json()}
    assert statuses[working["nodeId"]] == "BOUND"
    assert statuses[top["nodeId"]] == "DECLINED"

    manifest = client.get(f"/api/lineage/manifests/{body['bindManifestId']}").json()
    params = manifest["parameters"]
    assert params["layer_ids"] == [working["nodeId"]]
    assert params["actor_name"] == "Alex Binder"
    assert params["actor_verified"] is False


def test_foreign_pricing_output_cannot_bind_that_layer():
    deal = _create_two_layer_deal("ForeignPrice")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    top = next(row for row in layers if row["layerCode"] == "L2")
    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    for node in graph["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT" and node["params"].get("layerNodeId") == top["nodeId"]:
            node["params"]["contractId"] = "prog-farmers-us-26"
            node["params"]["layerNodeId"] = "lyr-prog-farmers-us-26"
    assert client.put(f"/api/programmes/{pid}/graph", json=graph).status_code == 200
    _set_layer_status(pid, top["nodeId"], "AUTHORIZED")
    preview = next(row for row in client.get(f"/api/programmes/{pid}/bind-preview").json() if row["nodeId"] == top["nodeId"])
    assert preview["canBind"] is False
    assert "prog-farmers-us-26" in preview["reason"]
    refused = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [top["nodeId"]], "actorName": "Alex Binder"},
    )
    assert refused.status_code == 422


def test_bound_layer_cannot_lose_its_pricing_output():
    deal = _create_two_layer_deal("KeepPrice")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = next(row for row in layers if row["layerCode"] == "L1")
    _set_layer_status(pid, working["nodeId"], "FIRM_ORDER")
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text
    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    graph["nodes"] = [
        n for n in graph["nodes"]
        if not (n["nodeType"] == "PRICING_OUTPUT" and n["params"].get("layerNodeId") == working["nodeId"])
    ]
    graph["edges"] = [e for e in graph["edges"] if e["source"] != working["nodeId"] or not str(e["target"]).startswith("px-")]
    refused = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert refused.status_code == 422
    assert "Pricing Output" in refused.json()["detail"]
    still = next(row for row in client.get(f"/api/contracts/{pid}/layers").json() if row["nodeId"] == working["nodeId"])
    assert still["status"] == "BOUND"


def test_renewal_starts_layers_unbound():
    deal = _create_two_layer_deal("RenewUnbound")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = next(row for row in layers if row["layerCode"] == "L1")
    _set_layer_status(pid, working["nodeId"], "AUTHORIZED")
    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text
    source = client.get(f"/api/contracts/{pid}/dossier").json()["contract"]
    source["profile"]["rateChangeBasis"] = "custom"
    source["profile"]["rateChangeCustomPct"] = 4.2
    source["profile"]["rateChangeNote"] = "manual for this year"
    source["profile"]["rateChangeEnteredName"] = "Desk"
    saved = client.put(
        f"/api/contracts/{pid}",
        json={"profile": source["profile"], "expectedVersion": source["version"]},
    )
    assert saved.status_code == 200, saved.text
    renewed = client.post(f"/api/contracts/{pid}/renew", json={"treatyYear": 2028})
    assert renewed.status_code == 200, renewed.text
    body = renewed.json()
    assert body["status"] != "BOUND"
    assert body["profile"]["rateChangeBasis"] == "power-curve"
    assert body["profile"]["rateChangeCustomPct"] is None
    assert body["profile"]["rateChangeNote"] == ""
    assert body["profile"]["rateChangeEnteredName"] == ""
    renewed_layers = client.get(f"/api/contracts/{body['programmeId']}/layers").json()
    assert renewed_layers
    assert all(row["status"] != "BOUND" for row in renewed_layers)


def test_recipe_lock_failure_rolls_bind_back(monkeypatch):
    deal = _create_two_layer_deal("LockFail")
    pid = deal["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    working = next(row for row in layers if row["layerCode"] == "L1")
    _set_layer_status(pid, working["nodeId"], "FIRM_ORDER")

    def boom(*_args, **_kwargs):
        raise RuntimeError("recipe lock failed")

    monkeypatch.setattr("app.services.cat_model_recipes.lock_programme_recipe_at_bind", boom)
    failed = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [working["nodeId"]], "actorName": "Alex Binder"},
    )
    assert failed.status_code == 422
    assert client.get(f"/api/programmes/{pid}").json()["status"] == "QUOTED"
    still = next(row for row in client.get(f"/api/contracts/{pid}/layers").json() if row["nodeId"] == working["nodeId"])
    assert still["status"] == "FIRM_ORDER"
