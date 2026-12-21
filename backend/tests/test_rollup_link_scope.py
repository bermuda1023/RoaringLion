"""Bound rollup and a programme's layer list stay inside the requested book.

A Pricing Output may model another programme's CMS layer (a retro graph pricing
an inwards layer, for example). That link must not pull an EXPIRED, DECLINED or
NTU programme into a bound rollup, must not list the foreign layer on the host
programme, and must not hide an expired deal from a slice that asked for it.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.domain import GraphSpec
from app.models.enums import NodeType
from app.services.graph_templates import GraphTemplate, apply_cms_layer_suggestion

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


def _create(name: str, **extra) -> dict:
    body = {
        "cedentName": f"{name} Re",
        "programmeName": f"{name} XL",
        "treatyYear": 2027,
        "renewalPeriod": "J27",
        "office": "BDA",
        "underwriter": "Lead Underwriter",
        "broker": "Broker A",
        "status": "QUOTED",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "limit": 40.0,
        "attachment": 60.0,
        "depositPremium": 8.0,
        "writtenLine": 1.0,
        "signedLine": 1.0,
        "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"],
        "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k",
        **extra,
    }
    res = client.post("/api/contracts", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _put_graph(pid: str, graph: dict) -> dict:
    res = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert res.status_code == 200, res.text
    return res.json()


def _bind(pid: str) -> None:
    firm = client.put(f"/api/contracts/{pid}", json={"status": "FIRM_ORDER"})
    assert firm.status_code == 200, firm.text
    res = client.post(f"/api/programmes/{pid}/bind", json={})
    assert res.status_code == 200, res.text


def _layer_id(deal: dict) -> str:
    return next(n["nodeId"] for n in deal["graph"]["nodes"] if n["nodeType"] == "OCC_XL")


def _unlink_own_pricing(deal: dict) -> dict:
    graph = deal["graph"]
    for node in graph["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT":
            node["params"] = {"unlinked": True, "labelName": "Pricing"}
    return _put_graph(deal["programmeId"], graph)


def _link_host_to_foreign(host: dict, foreign_id: str, foreign_layer: str, *, feeder_limit: float, feeder_premium: float) -> dict:
    graph = host["graph"]
    suffix = host["programmeId"]
    graph["nodes"].append({
        "nodeId": f"lyr-foreign-copy-{suffix}",
        "nodeType": "OCC_XL",
        "label": "Prior copy",
        "params": {
            "layerCode": "L9",
            "occLimit": feeder_limit,
            "occAttachment": 80.0,
            "depositPremium": feeder_premium,
            "placedShare": 1.0,
            "reinstatements": 1.0,
        },
        "position": {"x": 600, "y": 220},
    })
    graph["nodes"].append({
        "nodeId": f"px-foreign-copy-{suffix}",
        "nodeType": "PRICING_OUTPUT",
        "label": "Pricing prior",
        "params": {"contractId": foreign_id, "layerNodeId": foreign_layer, "layerId": foreign_layer},
        "position": {"x": 920, "y": 220},
    })
    graph["edges"].append({
        "edgeId": f"e-foreign-copy-{suffix}",
        "source": f"lyr-foreign-copy-{suffix}",
        "target": f"px-foreign-copy-{suffix}",
        "sign": 1,
        "weight": 1.0,
    })
    return _put_graph(host["programmeId"], graph)


def _rollup_ids(body: dict) -> set[str]:
    return {row["programmeId"] for row in body["layerAllocations"]}


def test_bound_rollup_ignores_a_renewal_link_to_an_expired_prior_year():
    prior = _create("PriorYear", treatyYear=2026, renewalPeriod="J26", limit=50.0, depositPremium=13.5)
    prior_layer = _layer_id(prior)
    _unlink_own_pricing(prior)
    assert client.put(f"/api/contracts/{prior['programmeId']}", json={"status": "EXPIRED"}).status_code == 200

    renewal = _create("RenewalYear", limit=35.0, depositPremium=7.8, signedLine=0.5, attachment=95.0)
    _bind(renewal["programmeId"])
    host = client.get("/api/contracts").json()
    host = next(c for c in host if c["programmeId"] == renewal["programmeId"])
    _link_host_to_foreign(
        host,
        prior["programmeId"],
        prior_layer,
        feeder_limit=50.0,
        feeder_premium=13.5,
    )

    bound = client.get("/api/portfolio/rollup?view=ADJUSTED&totalCapital=160")
    assert bound.status_code == 200, bound.text
    ids = _rollup_ids(bound.json())
    assert renewal["programmeId"] in ids
    assert prior["programmeId"] not in ids

    layers = client.get(f"/api/contracts/{renewal['programmeId']}/layers")
    assert layers.status_code == 200, layers.text
    layer_ids = {row["nodeId"] for row in layers.json()}
    assert _layer_id(renewal) in layer_ids
    assert f"lyr-foreign-copy-{renewal['programmeId']}" not in layer_ids
    assert prior_layer not in layer_ids
    assert all(row["programmeId"] == renewal["programmeId"] for row in layers.json())
    renewal_rows = [row for row in bound.json()["layerAllocations"] if row["programmeId"] == renewal["programmeId"]]
    assert len(renewal_rows) == 1
    assert renewal_rows[0]["layerId"] == _layer_id(renewal)
    assert renewal_rows[0]["limit"] == 17.5  # 35 xs 95 at 50% signed
    assert renewal_rows[0]["premium"] == 3.9  # 7.8 at 50% signed, our share

    listed = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == renewal["programmeId"])
    from app.services.our_share import programme_our_amount
    from app.models.phase1 import ContractFull

    ours = programme_our_amount(ContractFull.model_validate(listed))
    assert ours.our_limit == 17.5
    assert ours.our_premium == 3.9  # gross of brokerage; layers Our Net is 3.51 at 10% brokerage
    layer_rows = layers.json()
    assert sum(row["ourLimit"] or 0.0 for row in layer_rows) == 17.5
    assert sum(row["ourPremium"] or 0.0 for row in layer_rows) == 3.9
    assert sum(row["ourNetPremium"] or 0.0 for row in layer_rows) == 3.51

    linked = client.post(
        f"/api/contracts/{renewal['programmeId']}/link-prior",
        json={"priorContractId": prior["programmeId"]},
    )
    assert linked.status_code == 200, linked.text
    dossier = client.get(f"/api/contracts/{renewal['programmeId']}/dossier")
    assert dossier.status_code == 200, dossier.text
    body = dossier.json()
    assert body["pricingLink"]["programmeExpectedLoss"] == layer_rows[0]["expectedLoss"]
    chain = next(row for row in body["renewalChain"] if row["programmeId"] == renewal["programmeId"])
    assert chain["ourLimit"] == 17.5
    assert chain["ourPremium"] == 3.9
    methods = ((body.get("rateChange") or {}).get("views") or {}).get("ADJUSTED", {}).get("methods") or []
    premiums = {row.get("thisYearPremiumM") for row in methods if row.get("thisYearPremiumM") is not None}
    assert premiums <= {7.8}

    burn = client.post("/api/burn-cost/evaluate", json={"programmeId": renewal["programmeId"]})
    assert burn.status_code == 200, burn.text
    assert burn.json()["modelledElM"] == pytest.approx(body["pricingLink"]["programmeExpectedLoss"], abs=5e-5)

    opt_layers = client.get("/api/optimizer/layers?view=ADJUSTED&mode=CURRENT")
    assert opt_layers.status_code == 200, opt_layers.text
    farmer_layers = [
        row for row in opt_layers.json()
        if row.get("programmeId") == renewal["programmeId"]
    ]
    assert {row["layerId"] for row in farmer_layers} == {_layer_id(renewal)}

    host = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == renewal["programmeId"])
    suffix = renewal["programmeId"]
    host["graph"]["nodes"] = [
        n for n in host["graph"]["nodes"] if n["nodeId"] not in {f"lyr-foreign-copy-{suffix}", f"px-foreign-copy-{suffix}"}
    ]
    host["graph"]["edges"] = [e for e in host["graph"]["edges"] if e["edgeId"] != f"e-foreign-copy-{suffix}"]
    _put_graph(renewal["programmeId"], host["graph"])
    prior_now = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == prior["programmeId"])
    for node in prior_now["graph"]["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT":
            node["params"] = {
                "contractId": prior["programmeId"],
                "layerNodeId": prior_layer,
                "layerId": prior_layer,
                "labelName": "Pricing",
            }
    _put_graph(prior["programmeId"], prior_now["graph"])

    expired = client.post(
        "/api/portfolio/rollup/slice",
        json={
            "portfolioName": "Expired view",
            "statuses": ["EXPIRED"],
            "programmeIds": [prior["programmeId"]],
            "view": "ADJUSTED",
            "totalCapital": 160.0,
        },
    )
    assert expired.status_code == 200, expired.text
    expired_ids = _rollup_ids(expired.json())
    assert prior["programmeId"] in expired_ids
    prior_rows = [row for row in expired.json()["layerAllocations"] if row["programmeId"] == prior["programmeId"]]
    assert len(prior_rows) == 1
    assert prior_rows[0]["layerId"] == prior_layer
    assert prior_rows[0]["premium"] == 13.5  # 100% / signed 100%


def test_bound_rollup_keeps_a_retro_graph_that_prices_an_inwards_layer():
    inwards = _create("InwardsCovered", limit=40.0, depositPremium=8.0)
    inwards_layer = _layer_id(inwards)
    _bind(inwards["programmeId"])
    inwards = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == inwards["programmeId"])

    retro = _create(
        "RetroCover",
        direction="EXTERNAL_RETRO",
        limit=20.0,
        depositPremium=3.0,
        attachment=10.0,
    )
    _bind(retro["programmeId"])
    host = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == retro["programmeId"])
    # Keep the retro programme's own hedge layer, and also price the inwards CMS layer
    # from this hedge graph — the legitimate cross-programme link.
    graph = host["graph"]
    graph["nodes"].append({
        "nodeId": "lyr-inwards-model",
        "nodeType": "OCC_XL",
        "label": "Inwards model",
        "params": {
            "layerCode": "L2",
            "occLimit": 40.0,
            "occAttachment": 60.0,
            "depositPremium": 8.0,
            "placedShare": 1.0,
            "reinstatements": 1.0,
        },
        "position": {"x": 600, "y": 220},
    })
    graph["nodes"].append({
        "nodeId": "px-inwards-model",
        "nodeType": "PRICING_OUTPUT",
        "label": "Pricing inwards",
        "params": {"contractId": inwards["programmeId"], "layerNodeId": inwards_layer, "layerId": inwards_layer},
        "position": {"x": 920, "y": 220},
    })
    graph["edges"].append({
        "edgeId": "e-inwards-model",
        "source": "lyr-inwards-model",
        "target": "px-inwards-model",
        "sign": 1,
        "weight": 1.0,
    })
    refused = client.put(f"/api/programmes/{retro['programmeId']}/graph", json=graph)
    assert refused.status_code == 422, refused.text
    assert "already linked" in refused.json()["detail"]

    retro_layers = client.get(f"/api/contracts/{retro['programmeId']}/layers").json()
    assert {row["nodeId"] for row in retro_layers} == {_layer_id(retro)}
    inwards_layers = client.get(f"/api/contracts/{inwards['programmeId']}/layers").json()
    assert {row["nodeId"] for row in inwards_layers} == {inwards_layer}
    assert inwards_layers[0]["status"] == "BOUND"

    bound = client.get("/api/portfolio/rollup?view=ADJUSTED&totalCapital=500")
    assert bound.status_code == 200, bound.text
    rows = bound.json()["layerAllocations"]
    inwards_rows = [row for row in rows if row["programmeId"] == inwards["programmeId"]]
    retro_rows = [row for row in rows if row["programmeId"] == retro["programmeId"]]
    assert len(inwards_rows) == 1
    assert inwards_rows[0]["layerId"] == inwards_layer
    assert inwards_rows[0]["premium"] == 8.0
    assert len(retro_rows) == 1
    assert retro_rows[0]["isHedge"] is True

    renewed_retro = client.post(f"/api/contracts/{retro['programmeId']}/renew", json={})
    assert renewed_retro.status_code == 200, renewed_retro.text
    kept = [
        n for n in renewed_retro.json()["graph"]["nodes"]
        if n["nodeType"] == "PRICING_OUTPUT"
        and str((n.get("params") or {}).get("contractId") or "") == inwards["programmeId"]
    ]
    assert kept == []


def test_renewal_does_not_keep_a_prior_year_cms_link():
    prior = _create("RenewSource", treatyYear=2026, renewalPeriod="J26", limit=50.0, depositPremium=13.5)
    _bind(prior["programmeId"])
    renewed = client.post(f"/api/contracts/{prior['programmeId']}/renew", json={})
    assert renewed.status_code == 200, renewed.text
    body = renewed.json()
    foreign = [
        n for n in body["graph"]["nodes"]
        if n["nodeType"] == "PRICING_OUTPUT"
        and str((n.get("params") or {}).get("contractId") or "") not in ("", body["programmeId"])
    ]
    assert foreign == []
    own_links = [
        n for n in body["graph"]["nodes"]
        if n["nodeType"] == "PRICING_OUTPUT"
        and (n.get("params") or {}).get("contractId") == body["programmeId"]
    ]
    assert own_links

    prior_now = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == prior["programmeId"])
    prior_layer = _layer_id(prior_now)
    unbound = client.put(f"/api/contracts/{prior['programmeId']}", json={"status": "QUOTED"})
    assert unbound.status_code == 200, unbound.text
    prior_now = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == prior["programmeId"])
    _unlink_own_pricing(prior_now)
    host = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == body["programmeId"])
    _link_host_to_foreign(
        host,
        prior["programmeId"],
        prior_layer,
        feeder_limit=50.0,
        feeder_premium=13.5,
    )
    renewed_again = client.post(f"/api/contracts/{body['programmeId']}/renew", json={})
    assert renewed_again.status_code == 200, renewed_again.text
    kept_foreign = [
        n for n in renewed_again.json()["graph"]["nodes"]
        if n["nodeType"] == "PRICING_OUTPUT"
        and str((n.get("params") or {}).get("contractId") or "") == prior["programmeId"]
    ]
    assert kept_foreign == []

    prior_now = next(c for c in client.get("/api/contracts").json() if c["programmeId"] == prior["programmeId"])
    templates = client.get("/api/graph-templates", params={"programmeId": body["programmeId"]})
    assert templates.status_code == 200, templates.text
    prior_tpl = next(
        t for t in templates.json()
        if t["templateId"].startswith(f"cms-prior-{prior['programmeId']}-")
    )
    assert prior_tpl.get("pricingOutput")
    placed = apply_cms_layer_suggestion(
        GraphSpec.model_validate(body["graph"]),
        GraphTemplate.model_validate(prior_tpl),
    )
    px = next(n for n in placed.graph.nodes if n.node_id == placed.pricing_node_id)
    assert px.params.get("contractId") in (None, "", body["programmeId"])
    assert px.params.get("contractId") != prior["programmeId"]
    assert px.node_type == NodeType.PRICING_OUTPUT
