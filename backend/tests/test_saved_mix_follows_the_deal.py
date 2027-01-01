"""F-026: a saved mix follows a hedge on the book and a new loss table; no save stores what the list cannot read."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)
MADE: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _deal(attachment: float, *more_layers: dict, **extra) -> str:
    layer = {"layerCode": "A", "name": "A", "limit": 40.0, "attachment": attachment, "depositPremium": 6.0, "reinstatements": 1.0, "ripRate": 1.0}
    res = client.post("/api/contracts", json={
        "cedentName": "Mix Re", "programmeName": "Mix", "status": "QUOTED", "currency": "USD", "writtenLine": 0.5, "signedLine": 0.5,
        "brokeragePct": 0.1, "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": "sim-synth-cat-v1-100k",
        "layers": [layer, *more_layers], **extra,
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return MADE[-1]


def _get(pid: str) -> dict:
    return next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)


def _layer(pid: str) -> dict:
    return client.get(f"/api/contracts/{pid}/layers").json()[0]


BURN = 1.0  # at 100%, typed by hand, so it does not move with the terms


def _save_mix(pid: str) -> dict:
    """60% model loss, 40% burn."""
    layer = _layer(pid)
    fit = {"layerId": layer["nodeId"], "peril": "WS", "catModelEl100M": layer["expectedLoss"] / layer["signedLine"], "unadjustedEl100M": None,
           "histBurnEl100M": BURN, "catModelWeight": 0.6, "histBurnWeight": 0.4, "paretoWeight": 0.0, "unadjustedWeight": 0.0}
    res = client.put(f"/api/programmes/{pid}/peril-el-fits", json={"fits": [fit]})
    assert res.status_code == 200, res.text
    assert _layer(pid)["expectedLoss"] == pytest.approx(_mixed(layer), rel=1e-4)
    return layer


def _mixed(model_only: dict) -> float:
    return 0.6 * model_only["expectedLoss"] + 0.4 * BURN * model_only["signedLine"]


HEDGE = {"direction": "EXTERNAL_RETRO", "structure": "OCC_XL", "portfolioSnapshotDate": "2027-01-01"}


@pytest.mark.parametrize("kind", ["inwards", "hedge of the book"])
def test_a_saved_mix_follows_a_new_attachment(kind):
    extra = HEDGE if kind == "hedge of the book" else {}
    pid, plain = _deal(80.0, **extra), _deal(40.0, **extra)
    assert any(n["nodeType"] == "PORTFOLIO_ROLLUP" for n in _get(pid)["graph"]["nodes"]) == bool(extra)
    first = _save_mix(pid)
    res = client.put(f"/api/contracts/{pid}/layers", json={"expectedVersion": _get(pid)["version"], "layers": [{"nodeId": first["nodeId"], "attachment": 40.0}]})
    assert res.status_code == 200, res.text
    want = _mixed(_layer(plain))
    assert want > _mixed(first) * 1.05
    assert _layer(pid)["expectedLoss"] == pytest.approx(want, rel=1e-4)


def test_a_saved_mix_follows_a_new_loss_table():
    other = next(s["simSetId"] for s in client.get("/api/sim-sets").json() if s["simSetId"] == "ind-synth-cat-v1-100k")
    pid, plain = _deal(20.0), _deal(20.0)
    first = _save_mix(pid)
    for deal in (pid, plain):
        res = client.put(f"/api/contracts/{deal}", json={"simSetId": other, "expectedVersion": _get(deal)["version"]})
        assert res.status_code == 200, res.text
    want = _mixed(_layer(plain))
    assert abs(want - _mixed(first)) > 0.05 * _mixed(first)
    assert _layer(pid)["expectedLoss"] == pytest.approx(want, rel=1e-4)


def test_a_graph_that_cannot_be_read_back_is_refused_and_not_stored():
    pid = _deal(40.0)
    before = _get(pid)
    graph = json.loads(json.dumps(before["graph"]))
    graph["nodes"][0]["position"]["x"] = float("nan")
    res = client.put(f"/api/programmes/{pid}/graph", content=json.dumps({**graph, "expectedVersion": before["version"]}), headers={"content-type": "application/json"}, params={"expectedVersion": before["version"]})
    assert res.status_code == 422, res.text
    assert client.get("/api/contracts").status_code == 200
    assert _get(pid) == before


def test_a_renewal_holds_collateral_layer_by_layer():
    pid = _deal(40.0, {"layerCode": "B", "name": "B", "limit": 100.0, "attachment": 80.0, "depositPremium": 2.0, "reinstatements": 1.0, "ripRate": 1.0, "signedLine": 0.1})
    by_hand = (40.0 - 6.0) * 0.5 + (100.0 - 2.0) * 0.1
    assert _get(pid)["collateralRequired"] == pytest.approx(by_hand, abs=1e-6)
    res = client.post(f"/api/contracts/{pid}/renew", json={"expectedVersion": _get(pid)["version"]})
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    assert res.json()["collateralRequired"] == pytest.approx(by_hand, abs=1e-6)
