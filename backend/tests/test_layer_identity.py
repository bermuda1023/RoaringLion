"""Layer ids are minted, unique, and stored against their programme."""

from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from app.db.database import get_session
from app.db.models import ContractRecord, IssuedLayerIdRecord
from app.main import app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec
from app.models.enums import NodeType
from app.services.contracts import assign_layer_identities, reconcile_layer_identities
from app.services.lineage import canonical_hash

client = TestClient(app)

_LAYER_ID = re.compile(r"^lyr-(.+)-([0-9a-f]{12})$")


def _create(name: str, layers: list[dict] | None = None):
    payload: dict = {
        "cedentName": f"{name} Mutual",
        "programmeName": f"{name} Cat XL",
        "treatyYear": 2027,
        "renewalPeriod": "AP27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": "QUOTED",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "inceptionDate": "2027-04-01",
        "expiryDate": "2028-03-31",
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "rol": 0.2,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
    }
    if layers is not None:
        payload["layers"] = layers
    return client.post("/api/contracts", json=payload)


def _layer_nodes(programme_id: str) -> list[dict]:
    graph = client.get(f"/api/programmes/{programme_id}").json()["graph"]
    return [n for n in graph["nodes"] if n["nodeType"] in {"OCC_XL", "AGG_XL", "ILW_OPTION"}]


def test_new_layers_are_minted_unique_and_linked_without_a_typed_id():
    created = _create("Minted", [{"name": "Primary", "limit": 25, "attachment": 25}, {"name": "Top", "limit": 40, "attachment": 50}])
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert len(layers) == 2
    ids = []
    for layer in layers:
        assert layer["programmeId"] == pid
        assert layer["layerId"] == layer["nodeId"]
        match = _LAYER_ID.fullmatch(layer["layerId"])
        assert match, layer["layerId"]
        assert match.group(1) == pid
        ids.append(layer["layerId"])
    assert len(set(ids)) == 2

    nodes = _layer_nodes(pid)
    assert {n["nodeId"] for n in nodes} == set(ids)
    assert all(n["params"]["programmeId"] == pid for n in nodes)

    with get_session() as db:
        rows = db.query(IssuedLayerIdRecord).filter(IssuedLayerIdRecord.programme_id == pid).all()
    assert {row.layer_id for row in rows} == set(ids)

    added = client.post(f"/api/contracts/{pid}/layers", json={"name": "Agg", "layerType": "AGG_XL", "limit": 15, "attachment": 90})
    assert added.status_code == 200, added.text
    new_layer = added.json()[-1]
    assert new_layer["layerId"] not in ids
    assert _LAYER_ID.fullmatch(new_layer["layerId"])
    assert new_layer["programmeId"] == pid
    assert new_layer["layerCode"]  # server assigns the human code; the user did not type an id


def test_seed_layer_keeps_its_stable_id_and_stores_the_programme_link():
    layers = client.get("/api/contracts/prog-farmers-us-27/layers").json()
    occ = next(layer for layer in layers if layer["layerCode"] == "L1")
    assert occ["nodeId"] == "lyr-occ-1"
    assert occ["layerId"] == "lyr-occ-1"
    assert occ["programmeId"] == "prog-farmers-us-27"
    node = next(n for n in _layer_nodes("prog-farmers-us-27") if n["nodeId"] == "lyr-occ-1")
    assert node["params"]["programmeId"] == "prog-farmers-us-27"
    with get_session() as db:
        row = db.get(IssuedLayerIdRecord, "lyr-occ-1")
    assert row is not None
    assert row.programme_id == "prog-farmers-us-27"


def test_reconcile_repairs_missing_and_duplicate_ids_and_keeps_the_unique_one():
    created = _create("Repair")
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    layers = client.get(f"/api/contracts/{pid}/layers").json()
    kept = layers[0]["nodeId"]

    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        assert rec is not None
        graph = GraphSpec(**json.loads(rec.graph_json))
        original = next(n for n in graph.nodes if n.node_id == kept)
        blank = GraphNodeSpec(
            node_id="",
            node_type=NodeType.OCC_XL,
            label="Missing id",
            params={"layerCode": "L9", "occLimit": 5.0, "occAttachment": 5.0, "placedShare": 1.0},
            position={"x": 600, "y": 400},
        )
        duplicate = GraphNodeSpec(
            node_id=kept,
            node_type=NodeType.AGG_XL,
            label="Duplicate id",
            params={"layerCode": "L8", "aggLimit": 5.0, "aggAttachment": 15.0, "placedShare": 1.0},
            position={"x": 600, "y": 540},
        )
        graph.nodes.extend([blank, duplicate])
        graph.edges.append(GraphEdgeSpec(edge_id="e-kept", source=original.node_id, target=kept, sign=1, weight=1.0))
        rec.graph_json = graph.model_dump_json()
        version_before = rec.version
        graph_version_before = graph.version
        db.commit()
        reconcile_layer_identities(db)
        db.refresh(rec)
        repaired = GraphSpec(**json.loads(rec.graph_json))
        assert rec.version == version_before + 1
        assert repaired.version == graph_version_before + 1
        assert rec.content_hash == canonical_hash({
            "programme_id": pid,
            "version": rec.version,
            "graph": repaired.content_hash,
        })

    layer_ids = [n.node_id for n in repaired.nodes if n.node_type in {NodeType.OCC_XL, NodeType.AGG_XL}]
    assert kept in layer_ids
    assert layer_ids.count(kept) == 1
    assert all(layer_ids)
    assert len(layer_ids) == len(set(layer_ids)) == 3
    for node in repaired.nodes:
        if node.node_type in {NodeType.OCC_XL, NodeType.AGG_XL}:
            assert node.params["programmeId"] == pid
            match = _LAYER_ID.fullmatch(node.node_id)
            if node.node_id != kept:
                assert match and match.group(1) == pid
    assert all(edge.target for edge in repaired.edges)


def test_repair_keeps_a_pricing_link_that_belongs_to_another_programme():
    shared = "lyr-shared"
    local = "prog-local"
    other = "prog-other"
    graph = GraphSpec(
        graph_id="g-local",
        name="Local",
        nodes=[
            GraphNodeSpec(
                node_id=shared,
                node_type=NodeType.OCC_XL,
                label="Local copy",
                params={"layerCode": "L1", "occLimit": 10.0, "occAttachment": 10.0},
            ),
            GraphNodeSpec(
                node_id="px-local",
                node_type=NodeType.PRICING_OUTPUT,
                label="Local price",
                params={"contractId": local, "layerNodeId": shared, "layerId": shared},
            ),
            GraphNodeSpec(
                node_id="px-ext",
                node_type=NodeType.PRICING_OUTPUT,
                label="Other programme",
                params={"contractId": other, "layerNodeId": shared, "layerId": shared},
            ),
        ],
        edges=[GraphEdgeSpec(edge_id="e-local", source=shared, target="px-local", sign=1, weight=1.0)],
    )
    assign_layer_identities(
        graph,
        local,
        stored_ids=set(),
        other_owners={shared: other},
        registry={shared: other},
        reserved={shared},
        on_foreign="repair",
    )
    layer = next(n for n in graph.nodes if n.node_type == NodeType.OCC_XL)
    assert layer.node_id != shared
    assert layer.node_id.startswith(f"lyr-{local}-")
    own = next(n for n in graph.nodes if n.node_id == "px-local")
    assert own.params["layerNodeId"] == layer.node_id
    assert own.params["layerId"] == layer.node_id
    external = next(n for n in graph.nodes if n.node_id == "px-ext")
    assert external.params["contractId"] == other
    assert external.params["layerNodeId"] == shared
    assert external.params["layerId"] == shared
    assert graph.edges[0].source == layer.node_id


def test_deleted_layer_id_is_not_reused():
    created = _create("RetireId", [{"name": "Only", "limit": 20, "attachment": 20}])
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    first = client.get(f"/api/contracts/{pid}/layers").json()[0]
    added = client.post(f"/api/contracts/{pid}/layers", json={"name": "Gone", "limit": 10, "attachment": 40})
    assert added.status_code == 200, added.text
    retired = added.json()[-1]["nodeId"]
    assert client.delete(f"/api/contracts/{pid}/layers/{retired}").status_code == 200

    again = client.post(f"/api/contracts/{pid}/layers", json={"name": "Next", "limit": 12, "attachment": 50})
    assert again.status_code == 200, again.text
    fresh = again.json()[-1]["nodeId"]
    assert fresh != retired
    assert fresh != first["nodeId"]

    graph = client.get(f"/api/programmes/{pid}").json()["graph"]
    clone = next(n for n in graph["nodes"] if n["nodeId"] == fresh)
    reused = json.loads(json.dumps(clone))
    reused["nodeId"] = retired
    reused["params"]["layerCode"] = "L9"
    graph["nodes"].append(reused)
    rejected = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert rejected.status_code == 422
    assert "cannot be reused" in rejected.json()["detail"]

    with get_session() as db:
        row = db.get(IssuedLayerIdRecord, retired)
    assert row is not None and row.programme_id == pid
