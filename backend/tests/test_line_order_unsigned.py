"""An open deal marked "not signed yet" reads the same on every page; 0% layers count in the deal line."""
from __future__ import annotations

import pytest

import test_line_order_exposure_and_optimizer as tower
from test_line_order_defaults import CONTRACT_STORE, LAYER, MADE, _make, client

# Limit and premium at 100% of one default layer.
LIMIT, PREMIUM = 25.0, 5.0


def _chain(pid: str) -> dict:
    return next(r for r in client.get(f"/api/contracts/{pid}/chain").json() if r["programmeId"] == pid)


@pytest.mark.parametrize("lines, share", [
    ({"writtenLine": 0.4}, 0.4),
    ({"writtenLine": 0.4, "estimatedSignedLine": 0.2}, 0.2),
])
@pytest.mark.parametrize("count", [1, 2])
def test_collateral_and_renewal_history_use_the_line_in_use(lines, share, count):
    body = _make("QUOTED", layers=[dict(LAYER) for _ in range(count)], **lines)
    pid = body["programmeId"]
    assert body["collateralRequired"] == pytest.approx((LIMIT - PREMIUM) * share * count)
    row = _chain(pid)
    assert (row["ourLimit"], row["ourPremium"]) == pytest.approx((LIMIT * share * count, PREMIUM * share * count))
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]
    edit = {"nodeId": layer["nodeId"], "name": "Renamed"}
    assert client.put(f"/api/contracts/{pid}/layers", json={"layers": [edit]}).status_code == 200
    assert CONTRACT_STORE.get_contract(pid).collateral_required == pytest.approx((LIMIT - PREMIUM) * share * count)


def test_a_signed_zero_stays_zero_in_collateral_and_history():
    body = _make("QUOTED", layers=[{**LAYER, "signedLine": 0.0}], signedLine=0.0, writtenLine=0.4)
    assert body["collateralRequired"] == 0.0
    assert _chain(body["programmeId"])["ourLimit"] == 0.0


def test_a_cleared_signed_line_goes_back_to_not_signed():
    pid = _make("QUOTED", signedLine=1.0, estimatedSignedLine=0.2, writtenLine=0.4)["programmeId"]
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]
    assert layer["ourShare"] == 1.0
    res = client.put(f"/api/contracts/{pid}/layers", json={
        "layers": [{"nodeId": layer["nodeId"], "signedLine": None}],
        "expectedVersion": CONTRACT_STORE.get_contract(pid).version,
    })
    assert res.status_code == 200, res.text
    (row,) = client.get(f"/api/contracts/{pid}/layers").json()
    assert (row["signedLine"], row["ourShare"]) == (None, 0.2) and "· not signed" in row["label"]
    assert CONTRACT_STORE.get_contract(pid).collateral_required == pytest.approx((LIMIT - PREMIUM) * 0.2)


def test_an_underwritten_line_on_a_slip_is_the_written_line():
    from app.services.intake_parsers import _extract_layers_from_text

    (layer,) = _extract_layers_from_text("L1: $25m xs $50m premium 5m underwritten line 30%")
    assert (layer.written_line, layer.signed_line) == (0.3, None)


def test_the_label_tells_not_signed_from_signed_at_zero():
    rows = client.get(
        f"/api/contracts/{_make('QUOTED', layers=[{**LAYER, 'signedLine': None}, {**LAYER, 'signedLine': 0.0}])['programmeId']}/layers"
    ).json()
    assert rows[0]["label"].endswith("· not signed") and "0% share" in rows[1]["label"]
    assert "not signed" not in rows[1]["label"]


def test_the_deal_line_counts_a_zero_layer_and_the_layer_list_shows_it():
    pid = tower._make(layers=[{"signedLine": 0.3}, {"signedLine": 0.0}], signedLine=None, writtenLine=0.5)
    (deal,), _mat, _occ = tower._vectors(pid, "DEAL")
    layers, _mat, _occ = tower._vectors(pid, "LAYER")
    assert [i["current_share"] for i in layers] == [0.3, 0.0]
    assert deal["current_share"] == pytest.approx(0.15)
    for key in ("prem_1x", "contract_limit_1x", "el_1x", "profit_1x", "capital_1x"):
        ours = sum(i[key] * i["current_share"] for i in layers)
        assert deal[key] * deal["current_share"] == pytest.approx(ours, abs=1e-6), key
    assert deal["max_valid_share"] == pytest.approx(0.5)  # there the signed layer reaches 100%


def _replay(pid: str) -> dict:
    res = client.post("/api/deterministic/run", json={
        "programmeId": pid, "view": "ADJUSTED", "hoursClause": 72,
        "losses": [{"lossId": "E1", "eventName": "Storm", "occurrenceDatetime": "2027-08-22T12:00:00Z",
                    "regionPerilKey": "US-FL-WS", "groundUpLoss": 90.0}],
    })
    assert res.status_code == 200, res.text
    return res.json()


def _save_graph(pid: str, graph: dict) -> None:
    res = client.put(f"/api/programmes/{pid}/graph", json=graph, params={"expectedVersion": graph["version"]})
    assert res.status_code == 200, res.text


def test_a_layer_without_a_pricing_output_still_shows_its_loss():
    graph = _make("QUOTED", layers=[dict(LAYER), dict(LAYER)], signedLine=0.5)
    pid, graph = graph["programmeId"], graph["graph"]
    before = [r["expectedLoss"] for r in client.get(f"/api/contracts/{pid}/layers").json()]
    assert min(before) > 0.0 and _replay(pid)["layersInTotal"] == 2
    last = [n["nodeId"] for n in graph["nodes"] if n["nodeType"] == "PRICING_OUTPUT"][-1]
    graph["nodes"] = [n for n in graph["nodes"] if n["nodeId"] != last]
    graph["edges"] = [e for e in graph["edges"] if last not in (e["source"], e["target"])]
    _save_graph(pid, graph)
    assert [r["expectedLoss"] for r in client.get(f"/api/contracts/{pid}/layers").json()] == pytest.approx(before, abs=1e-3)
    run = _replay(pid)
    assert run["layersInTotal"] == 1 and all(s["totalCededLoss"] > 0.0 for s in run["layerStatements"])


def test_a_storm_on_a_deal_with_only_unlinked_layers_says_so():
    body = _make("QUOTED", signedLine=0.5)
    pid, graph = body["programmeId"], body["graph"]
    for node in graph["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT":
            node["params"] = {"unlinked": True}
    _save_graph(pid, graph)
    run = _replay(pid)
    assert (run["layersInTotal"], run["totalCeded"]) == (0, 0.0)
    assert run["layerStatements"][0]["totalCededLoss"] > 0.0


def _put_layer(pid: str, index: int, **fields) -> None:
    layer = client.get(f"/api/contracts/{pid}/layers").json()[index]
    res = client.put(f"/api/contracts/{pid}/layers", json={
        "layers": [{"nodeId": layer["nodeId"], **fields}],
        "expectedVersion": CONTRACT_STORE.get_contract(pid).version,
    })
    assert res.status_code == 200, res.text


def test_a_rate_change_on_an_unsigned_layer_can_be_saved_and_read():
    pid = _make("QUOTED", layers=[dict(LAYER), dict(LAYER)], signedLine=0.5, writtenLine=0.6)["programmeId"]
    _put_layer(pid, 0, rarcPct=5.0)
    _put_layer(pid, 0, signedLine=None)
    _put_layer(pid, 1, signedLine=None)
    _put_layer(pid, 1, rarcPct=10.0)
    assert _chain(pid)["programmeId"] == pid
    assert client.get("/api/contracts").status_code == 200


@pytest.mark.parametrize("second, collateral", [(0.3, 12.0), (None, 10.0)])
def test_a_premium_edit_or_a_renewal_keeps_collateral_on_the_layers_lines(second, collateral):
    """Lines typed on the layers only: the contract has none, and its estimate is not the deal's line."""
    layers = [{**LAYER, "signedLine": 0.3}, {**LAYER, "signedLine": second}]
    pid = _make("QUOTED", layers=layers, estimatedSignedLine=0.2, writtenLine=0.5)["programmeId"]
    deal = CONTRACT_STORE.get_contract(pid)
    assert deal.collateral_required == pytest.approx(collateral)
    res = client.put(f"/api/contracts/{pid}", json={"depositPremium": 10.0, "expectedVersion": deal.version})
    assert res.status_code == 200, res.text
    assert CONTRACT_STORE.get_contract(pid).collateral_required == pytest.approx(collateral)
    for terms in ({}, {"rol": deal.rol}):
        res = client.post(f"/api/contracts/{pid}/renew", json=terms)
        assert res.status_code == 200, res.text
        MADE.append(res.json()["programmeId"])
        assert CONTRACT_STORE.get_contract(MADE[-1]).collateral_required == pytest.approx(collateral), terms


def test_the_cap_of_a_deal_follows_the_highest_step_of_a_tower():
    from types import SimpleNamespace

    from app.engine.optimizer import _highest_line
    from app.models.domain import NodeType

    node = SimpleNamespace(node_type=NodeType.CASCADING_TOWER, params={"layers": [
        {"occLimit": 40.0, "placedShare": 0.8}, {"occLimit": 40.0, "placedShare": 0.1},
    ]})
    deal = SimpleNamespace(status="QUOTED", signed_line=0.0, estimated_signed_line=None, written_line=1.0)
    assert _highest_line(SimpleNamespace(signed_line=0.45), deal, node) == 0.8
