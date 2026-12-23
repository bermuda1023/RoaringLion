"""Phase 4: AIR/RMS model views sit beside uplift; sim_set_id stays the pricing pointer."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.models.enums import ViewOfRisk

client = TestClient(app)


def _upload(name: str, vendor: str, catalog: str, loss: float) -> str:
    csv_body = (
        "trial_id,event_id,day_of_year,region_peril_key,loss_amount,num_trials\n"
        f"1,101,200,US-FL-WS,{loss},2\n"
        f"2,102,210,US-FL-WS,{loss + 1},2\n"
    )
    uploaded = client.post(
        "/api/sim-sets/ingest/file",
        files={"file": (f"{name}.csv", csv_body.encode("utf-8"), "text/csv")},
        data={
            "name": name,
            "event_catalog_id": catalog,
            "num_trials": "2",
            "loss_unit": "USD_M",
            "vendor": vendor,
            "region": "US-FL",
            "peril": "WS",
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()["simSetId"]


def test_view_of_risk_stays_uplift_only():
    assert {item.value for item in ViewOfRisk} == {"UNADJUSTED", "ADJUSTED"}


def test_switching_active_model_view_points_sim_set_id_at_native_table():
    rms_id = _upload("RMS FL Wind", "RMS", "RMS_VIEW_CAT", 4.0)
    air_id = _upload("AIR FL Wind", "AIR", "AIR_VIEW_CAT", 7.0)
    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "Model View Cedent",
            "programmeName": "Dual Vendor 2026",
            "treatyYear": 2026,
            "renewalPeriod": "1/1",
            "office": "BDA",
            "underwriter": "UW",
            "broker": "Broker",
            "status": "SUBMISSION",
            "simSetId": rms_id,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    programme_id = body["programmeId"]
    assert body["simSetId"] == rms_id
    vendors = {item["vendor"] for item in body["modelViews"]}
    assert "RMS" in vendors
    assert body["activeModelView"] == "RMS"

    patched = client.put(
        f"/api/contracts/{programme_id}",
        json={"simSetId": air_id, "expectedVersion": body["version"]},
    )
    assert patched.status_code == 200, patched.text
    dual = patched.json()
    vendors = {item["vendor"] for item in dual["modelViews"]}
    assert vendors == {"RMS", "AIR"}
    assert dual["activeModelView"] == "AIR"
    assert dual["simSetId"] == air_id

    switched = client.put(
        f"/api/contracts/{programme_id}",
        json={"activeModelView": "RMS", "expectedVersion": dual["version"]},
    )
    assert switched.status_code == 200, switched.text
    active = switched.json()
    assert active["activeModelView"] == "RMS"
    assert active["simSetId"] == rms_id
    rms_view = next(item for item in active["modelViews"] if item["vendor"] == "RMS")
    assert rms_view["nativeSimSetId"] == rms_id
    assert rms_view["bookSimSetId"]

    programme = client.get(f"/api/programmes/{programme_id}")
    assert programme.status_code == 200
    assert programme.json()["simSetId"] == rms_id
    assert programme.json()["activeModelView"] == "RMS"


def test_peril_override_includes_downstream_pricing_nodes():
    from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec
    from app.models.enums import NodeType
    from app.services.model_views import override_node_ids

    graph = GraphSpec(
        graph_id="g1",
        name="Dual vendor",
        nodes=[
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Loss", params={}),
            GraphNodeSpec(
                node_id="ws",
                node_type=NodeType.REGION_PERIL_FILTER,
                label="WS",
                params={"modelVendor": "AIR"},
            ),
            GraphNodeSpec(node_id="px", node_type=NodeType.PRICING_OUTPUT, label="Price", params={}),
        ],
        edges=[
            GraphEdgeSpec(edge_id="e1", source="src", target="ws"),
            GraphEdgeSpec(edge_id="e2", source="ws", target="px"),
        ],
    )
    assert override_node_ids(graph, "AIR") == {"ws", "px"}
    assert override_node_ids(graph, "RMS") == set()
