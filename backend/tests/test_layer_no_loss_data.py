"""A layer with no loss data can still be bound, and the missing file is flagged."""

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


def _create_blank_loss_deal(name: str) -> dict:
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": f"{name} Mutual",
            "programmeName": f"{name} Occ",
            "treatyYear": 2027,
            "renewalPeriod": "J27",
            "status": "QUOTED",
            "limit": 25.0,
            "attachment": 50.0,
            "depositPremium": 4.0,
            "signedLine": 1.0,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["simSetId"] == ""
    return body


def _house_sim_set_id() -> str:
    rows = client.get("/api/sim-sets").json()
    house = next(row for row in rows if not str(row["simSetId"]).startswith("ind-"))
    return house["simSetId"]


def test_missing_loss_file_is_flagged_and_is_not_a_modelled_zero():
    blank = _create_blank_loss_deal("NoLossFlag")
    blank_layers = client.get(f"/api/contracts/{blank['programmeId']}/layers").json()
    assert blank_layers
    assert all(row["noLossData"] is True for row in blank_layers)

    evaluated = client.post(f"/api/programmes/{blank['programmeId']}/evaluate")
    assert evaluated.status_code == 200, evaluated.text
    blank_el = [
        node["el"]
        for node in evaluated.json()["views"]["ADJUSTED"]
        if node["nodeId"] == blank_layers[0]["nodeId"]
    ]
    assert blank_el == [0.0]

    farmers = client.get("/api/contracts/prog-farmers-us-27/layers").json()
    assert farmers
    assert all(row["noLossData"] is False for row in farmers)

    hedges = [
        row
        for row in client.get("/api/contracts").json()
        if row["structure"] == "ILW" or row["instrument"] == "UNL" and row["direction"] != "ASSUMED"
    ]
    assert hedges
    for hedge in hedges:
        layers = client.get(f"/api/contracts/{hedge['programmeId']}/layers").json()
        assert layers
        assert all(row["noLossData"] is False for row in layers)


def test_flag_clears_once_loss_data_is_attached():
    deal = _create_blank_loss_deal("AttachLoss")
    pid = deal["programmeId"]
    assert client.get(f"/api/contracts/{pid}/layers").json()[0]["noLossData"] is True

    attached = client.put(f"/api/contracts/{pid}", json={"simSetId": _house_sim_set_id()})
    assert attached.status_code == 200, attached.text
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert layers
    assert all(row["noLossData"] is False for row in layers)
    preview = client.get(f"/api/programmes/{pid}/bind-preview").json()
    assert all(row["noLossData"] is False for row in preview)


def test_bind_warns_and_records_a_layer_bound_without_loss_data():
    deal = _create_blank_loss_deal("BindNoLoss")
    pid = deal["programmeId"]
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]

    quoted = client.get(f"/api/programmes/{pid}/bind-preview").json()[0]
    assert quoted["canBind"] is False
    assert quoted["noLossData"] is True
    assert "unknown and not zero" in quoted["noLossDataWarning"]

    saved = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": layer["nodeId"], "status": "FIRM_ORDER"}]},
    )
    assert saved.status_code == 200, saved.text
    preview = client.get(f"/api/programmes/{pid}/bind-preview").json()[0]
    assert preview["canBind"] is True
    assert preview["noLossData"] is True

    bound = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layer["nodeId"]], "actorName": "Alex Binder"},
    )
    assert bound.status_code == 200, bound.text
    manifest = client.get(f"/api/lineage/manifests/{bound.json()['bindManifestId']}").json()
    assert manifest["parameters"]["layers_without_loss_data"] == [layer["nodeId"]]
    assert "unknown and not zero" in manifest["parameters"]["no_loss_data_note"]
    still = client.get(f"/api/contracts/{pid}/layers").json()[0]
    assert still["status"] == "BOUND"
    assert still["noLossData"] is True


def test_no_loss_data_does_not_bypass_pricing_or_status_rules():
    deal = _create_blank_loss_deal("StillBlocked")
    pid = deal["programmeId"]
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]
    refused = client.post(
        f"/api/programmes/{pid}/bind",
        json={"layerIds": [layer["nodeId"]], "actorName": "Alex Binder"},
    )
    assert refused.status_code == 422
    assert "Authorized or Firm Order" in refused.json()["detail"]

    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    dropped = {node["nodeId"] for node in graph["nodes"] if node["nodeType"] == "PRICING_OUTPUT"}
    graph["nodes"] = [node for node in graph["nodes"] if node["nodeId"] not in dropped]
    graph["edges"] = [
        edge for edge in graph["edges"] if edge["source"] not in dropped and edge["target"] not in dropped
    ]
    assert client.put(f"/api/programmes/{pid}/graph", json=graph).status_code == 200
    saved = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": layer["nodeId"], "status": "AUTHORIZED"}]},
    )
    assert saved.status_code == 200, saved.text
    preview = client.get(f"/api/programmes/{pid}/bind-preview").json()[0]
    assert preview["canBind"] is False
    assert preview["noLossData"] is True
    assert "Pricing Output" in preview["reason"]
