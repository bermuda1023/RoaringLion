"""Tests for programme inception/expiry dates, globally unique IDs, hard bind guard, and pricing-node-driven rollup."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_deal(
    name: str,
    *,
    inception_date: str = "2027-04-01",
    expiry_date: str = "2028-03-31",
    status: str = "QUOTED",
    layers: list[dict] | None = None,
    programme_id: str | None = None,
    graph: dict | None = None,
):
    payload: dict = {
        "cedentName": f"{name} Mutual",
        "programmeName": f"{name} Cat XL",
        "treatyYear": 2027,
        "renewalPeriod": "AP27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": status,
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "inceptionDate": inception_date,
        "expiryDate": expiry_date,
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "rol": 0.2,
        "writtenLine": 0.5,
        "signedLine": 0.4,
        "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
    }
    if layers is not None:
        payload["layers"] = layers
    if programme_id is not None:
        payload["programmeId"] = programme_id
    if graph is not None:
        payload["graph"] = graph
    return client.post("/api/contracts", json=payload)


def test_seeded_programmes_have_dates_and_globally_unique_ids():
    contracts = client.get("/api/contracts").json()
    assert len(contracts) >= 10

    seen_prog_ids: set[str] = set()
    seen_layer_ids: dict[str, str] = {}
    layer_types = {"OCC_XL", "AGG_XL", "QUOTA_SHARE", "AGG_QUOTA_SHARE", "SURPLUS_SHARE", "CASCADING_TOWER", "ILW_OPTION"}

    for c in contracts:
        pid = c["programmeId"]
        assert pid not in seen_prog_ids, f"Duplicate programmeId: {pid}"
        seen_prog_ids.add(pid)

        # Every seeded programme has ISO YYYY-MM-DD inception and expiry dates
        inc = c["inceptionDate"]
        exp = c["expiryDate"]
        assert inc and len(inc) == 10 and inc[4] == "-" and inc[7] == "-", f"{pid} missing ISO inceptionDate"
        assert exp and len(exp) == 10 and exp[4] == "-" and exp[7] == "-", f"{pid} missing ISO expiryDate"
        assert exp >= inc, f"{pid} expiryDate {exp} < inceptionDate {inc}"

        # Every layer node across the entire book has a globally unique ID
        for node in c["graph"]["nodes"]:
            if node["nodeType"] in layer_types:
                nid = node["nodeId"]
                assert nid not in seen_layer_ids, f"Duplicate layer ID {nid} on {pid} and {seen_layer_ids[nid]}"
                seen_layer_ids[nid] = pid


def test_inception_and_expiry_dates_round_trip_validation_and_renewal():
    # Invalid format rejected
    bad_fmt = _create_deal("BadFmt", inception_date="01/01/2027")
    assert bad_fmt.status_code == 422

    # Expiry before inception rejected
    bad_order = _create_deal("BadOrder", inception_date="2027-06-01", expiry_date="2027-05-31")
    assert bad_order.status_code == 422

    # Valid create round-trips on contracts, programmes, and dossier
    res = _create_deal("DatesOk", inception_date="2027-06-01", expiry_date="2028-05-31")
    assert res.status_code == 200, res.text
    created = res.json()
    pid = created["programmeId"]
    assert created["inceptionDate"] == "2027-06-01"
    assert created["expiryDate"] == "2028-05-31"

    prog = client.get(f"/api/programmes/{pid}").json()
    assert prog["inceptionDate"] == "2027-06-01"
    assert prog["expiryDate"] == "2028-05-31"

    dossier = client.get(f"/api/contracts/{pid}/dossier").json()["contract"]
    assert dossier["inceptionDate"] == "2027-06-01"
    assert dossier["expiryDate"] == "2028-05-31"

    # Update dates via PUT /api/contracts/{id}
    bad_upd = client.put(f"/api/contracts/{pid}", json={"expiryDate": "2027-05-01"})
    assert bad_upd.status_code == 422

    upd = client.put(
        f"/api/contracts/{pid}",
        json={"inceptionDate": "2027-07-01", "expiryDate": "2028-06-30"},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["inceptionDate"] == "2027-07-01"
    assert upd.json()["expiryDate"] == "2028-06-30"

    # Renewing shifts inception/expiry by +1 year and mints distinct globally unique layer IDs
    ren = client.post(f"/api/contracts/{pid}/renew", json={})
    assert ren.status_code == 200, ren.text
    renewed = ren.json()
    assert renewed["inceptionDate"] == "2028-07-01"
    assert renewed["expiryDate"] == "2029-06-30"
    orig_layers = {l["nodeId"] for l in client.get(f"/api/contracts/{pid}/layers").json()}
    new_layers = {l["nodeId"] for l in client.get(f"/api/contracts/{renewed['programmeId']}/layers").json()}
    assert orig_layers.isdisjoint(new_layers)


def test_unique_programme_and_layer_id_validation_and_pricing_node_link():
    r1 = _create_deal("UniqueA")
    assert r1.status_code == 200, r1.text
    c1 = r1.json()
    pid1 = c1["programmeId"]
    layers1 = client.get(f"/api/contracts/{pid1}/layers").json()
    assert len(layers1) == 1
    lyr1 = layers1[0]
    assert lyr1["programmeId"] == pid1
    assert lyr1["layerId"] == lyr1["nodeId"]
    assert pid1 in lyr1["nodeId"]
    assert lyr1["hasLinkedPricingOutput"] is True

    # Pricing Output shares the same canonical layerId
    px1 = next(n for n in c1["graph"]["nodes"] if n["nodeType"] == "PRICING_OUTPUT")
    assert px1["params"]["layerId"] == lyr1["nodeId"]
    assert px1["params"]["layerNodeId"] == lyr1["nodeId"]
    assert px1["params"]["contractId"] == pid1

    # Duplicate programmeId rejected with 422
    dup_prog = _create_deal("DupProg", programme_id=pid1)
    assert dup_prog.status_code == 422
    assert "already exists" in dup_prog.json()["detail"]

    # Duplicate layerId across programmes rejected on graph update
    r2 = _create_deal("UniqueB")
    assert r2.status_code == 200, r2.text
    c2 = r2.json()
    pid2 = c2["programmeId"]
    g2 = c2["graph"]
    flt2 = next(n["nodeId"] for n in g2["nodes"] if n["nodeType"] == "REGION_PERIL_FILTER")
    g2["nodes"].append({
        "nodeId": lyr1["nodeId"],  # collides with pid1's layer!
        "nodeType": "OCC_XL",
        "label": "Colliding Layer",
        "params": {"layerCode": "L2", "occLimit": 10.0, "occAttachment": 20.0, "depositPremium": 2.0, "placedShare": 1.0},
        "position": {"x": 600, "y": 240},
    })
    g2["edges"].append({"edgeId": "e-collide", "source": flt2, "target": lyr1["nodeId"], "sign": 1, "weight": 1.0})
    collide_res = client.put(f"/api/programmes/{pid2}/graph", json=g2)
    assert collide_res.status_code == 422
    assert "globally unique" in collide_res.json()["detail"]


def test_hard_bind_guard_rejects_unlinked_layer_and_allows_linked():
    r = _create_deal("BindGuard")
    assert r.status_code == 200, r.text
    c = r.json()
    pid = c["programmeId"]
    g = c["graph"]
    lyr_id = next(n["nodeId"] for n in g["nodes"] if n["nodeType"] == "OCC_XL")
    px_node = next(n for n in g["nodes"] if n["nodeType"] == "PRICING_OUTPUT")

    # Remove the Pricing Output node -> layer is now unlinked
    unlinked_g = {
        **g,
        "nodes": [n for n in g["nodes"] if n["nodeId"] != px_node["nodeId"]],
        "edges": [e for e in g["edges"] if e["target"] != px_node["nodeId"]],
    }
    assert client.put(f"/api/programmes/{pid}/graph", json=unlinked_g).status_code == 200

    # Both /bind and PUT status=BOUND must reject with 422
    r_bind = client.post(f"/api/programmes/{pid}/bind")
    assert r_bind.status_code == 422
    assert "Pricing Output" in r_bind.json()["detail"]

    r_put_bound = client.put(f"/api/contracts/{pid}", json={"status": "BOUND"})
    assert r_put_bound.status_code == 422
    assert "Pricing Output" in r_put_bound.json()["detail"]

    # Re-attach Pricing Output node (with incoming edge) -> bind succeeds
    relinked_g = {
        **unlinked_g,
        "nodes": [*unlinked_g["nodes"], px_node],
        "edges": [
            *unlinked_g["edges"],
            {"edgeId": f"e-relink-{lyr_id}", "source": lyr_id, "target": px_node["nodeId"], "sign": 1, "weight": 1.0},
        ],
    }
    assert client.put(f"/api/programmes/{pid}/graph", json=relinked_g).status_code == 200

    r_bind_ok = client.post(f"/api/programmes/{pid}/bind")
    assert r_bind_ok.status_code == 200, r_bind_ok.text
    assert r_bind_ok.json()["contract"]["status"] == "BOUND"


def test_pricing_node_drives_layer_metrics_dossier_and_portfolio_rollup():
    r = _create_deal(
        "PricingDriven",
        layers=[
            {"layerCode": "L1", "name": "Primary XL", "limit": 30.0, "attachment": 50.0, "rol": 0.20, "writtenLine": 0.5, "signedLine": 0.5},
        ],
    )
    assert r.status_code == 200, r.text
    c = r.json()
    pid = c["programmeId"]

    layers = client.get(f"/api/contracts/{pid}/layers").json()
    assert len(layers) == 1
    l1 = layers[0]
    assert l1["expectedLoss"] is not None
    assert l1["expectedProfit"] is not None
    assert l1["technicalPrice"] is not None
    assert l1["rateAdequacyPct"] is not None
    assert l1["marginPct"] is not None

    eval_res = client.post(f"/api/programmes/{pid}/evaluate").json()
    px_metrics = next(m for m in eval_res["views"]["ADJUSTED"] if m["nodeType"] == "PRICING_OUTPUT")
    p = px_metrics["pricing"]
    assert p["layerId"] == l1["nodeId"]
    assert abs(l1["expectedLoss"] - p["expectedLoss"]) < 1e-5
    assert abs(l1["expectedProfit"] - p["expectedProfit"]) < 1e-5
    assert abs(l1["technicalPrice"] - p["technicalPrice"]) < 1e-4
    assert abs(l1["rateAdequacyPct"] - p["rateAdequacyPct"]) < 1e-3
    assert abs(l1["marginPct"] - p["marginPct"]) < 1e-3

    # Dossier pricingLink summary matches linked Pricing Output node
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    pl = dossier["pricingLink"]
    assert abs(pl["programmeExpectedLoss"] - p["expectedLoss"]) < 1e-5
    assert abs(pl["programmeExpectedProfit"] - p["expectedProfit"]) < 1e-5
    assert pl["programmeAdequacyPct"] is not None
    assert pl["programmeMarginPct"] is not None

    # Portfolio slice rollup matches linked Pricing Output node's EL
    rollup = client.post(
        "/api/portfolio/rollup/slice",
        json={"portfolioName": "Pricing Driven Slice", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
    )
    assert rollup.status_code == 200, rollup.text
    body = rollup.json()
    assert len(body["layerAllocations"]) == 1
    assert body["layerAllocations"][0]["layerId"] == l1["nodeId"]
    assert abs(body["layerAllocations"][0]["el"] - p["expectedLoss"]) < 1e-3
