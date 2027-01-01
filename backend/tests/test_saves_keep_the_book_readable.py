"""F-026: one save must not stop the whole book, and a saved mix follows the layer's terms."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)
MADE: list[str] = []
JSON = {"content-type": "application/json"}


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _layer(code: str, limit: float, attachment: float, premium: float, **more) -> dict:
    return {"layerCode": code, "name": code, "limit": limit, "attachment": attachment, "depositPremium": premium,
            "reinstatements": 1.0, "ripRate": 1.0, **more}


def _body(*layers: dict, **extra) -> dict:
    return {
        "cedentName": "Readable Re", "programmeName": "Readable", "status": "BOUND", "currency": "USD",
        "writtenLine": 0.2, "signedLine": 0.2, "brokeragePct": 0.1, "regionPerils": ["US-FL-WS"], "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k", "layers": list(layers), **extra,
    }


def _deal(*layers: dict, **extra) -> str:
    res = client.post("/api/contracts", json=_body(*layers, **extra))
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return MADE[-1]


def _get(pid: str) -> dict:
    return next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)


@pytest.mark.parametrize("field", ['"profile":{"economicInflationPct":NaN}', '"profile":{"economicInflationPct":1e999}', '"customTags":["\\ud800"]'])
def test_a_save_that_cannot_be_read_back_is_refused_and_not_stored(field):
    pid = _deal(_layer("A", 60.0, 40.0, 12.0))
    before = _get(pid)
    res = client.put(f"/api/contracts/{pid}", content='{"expectedVersion":%d,%s}' % (before["version"], field), headers=JSON)
    assert res.status_code == 422, res.text
    assert client.get("/api/contracts").status_code == 200
    assert client.get("/api/programmes").status_code == 200
    assert _get(pid) == before


@pytest.mark.parametrize("field", ['"profile":{"economicInflationPct":NaN}', '"customTags":["\\ud800"]'])
def test_a_new_deal_that_cannot_be_read_back_is_refused(field):
    count = len(client.get("/api/contracts").json())
    body = json.dumps(_body(_layer("A", 60.0, 40.0, 12.0)))[:-1] + "," + field + "}"
    res = client.post("/api/contracts", content=body, headers=JSON)
    if res.status_code == 200:
        MADE.append(res.json()["programmeId"])
    assert res.status_code == 422, res.text
    after = client.get("/api/contracts")
    assert after.status_code == 200 and len(after.json()) == count


def test_a_layer_with_no_reinstatements_gives_a_clear_message_on_its_own_page():
    pid = _deal(_layer("A", 60.0, 40.0, 12.0), status="QUOTED")
    try:
        new = _layer("B", 10.0, 100.0, 1.0, reinstatements=None, writtenLine=0.2, signedLine=0.2, brokeragePct=0.1)
        res = client.post(f"/api/contracts/{pid}/layers", params={"expectedVersion": _get(pid)["version"]}, json=new)
        assert res.status_code == 200, res.text
        page = client.get(f"/api/contracts/{pid}/dossier")
        assert page.status_code == 422 and "reinstatements are missing" in page.json()["detail"]
    finally:
        MADE.remove(pid)
        assert client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True}).status_code == 200


def test_collateral_stays_layer_by_layer_when_nothing_changed():
    pid = _deal(_layer("A", 100.0, 40.0, 40.0, signedLine=0.1), _layer("B", 50.0, 140.0, 1.0, signedLine=0.35))
    by_hand = (100.0 - 40.0) * 0.1 + (50.0 - 1.0) * 0.35
    row = _get(pid)
    assert row["collateralRequired"] == pytest.approx(by_hand, abs=1e-6)
    for body in ({"direction": row["direction"]}, {"signedLine": row["signedLine"], "writtenLine": row["writtenLine"]}):
        res = client.put(f"/api/contracts/{pid}", json={**body, "expectedVersion": _get(pid)["version"]})
        assert res.status_code == 200, res.text
        assert res.json()["collateralRequired"] == pytest.approx(by_hand, abs=1e-6)


def test_a_saved_mix_of_model_losses_follows_a_change_of_attachment():
    pid = _deal(_layer("A", 60.0, 40.0, 12.0))
    plain = _deal(_layer("A", 60.0, 20.0, 12.0))

    def layer(p: str) -> dict:
        return client.get(f"/api/contracts/{p}/layers").json()[0]

    first = layer(pid)
    fit = {"layerId": first["nodeId"], "peril": "WS", "catModelEl100M": first["expectedLoss"] / 0.2, "unadjustedEl100M": None,
           "catModelWeight": 1.0, "histBurnWeight": 0.0, "paretoWeight": 0.0, "unadjustedWeight": 0.0}
    res = client.put(f"/api/programmes/{pid}/peril-el-fits", json={"fits": [fit]})
    assert res.status_code == 200, res.text
    res = client.put(f"/api/contracts/{pid}/layers", json={"expectedVersion": _get(pid)["version"], "layers": [{"nodeId": first["nodeId"], "attachment": 20.0}]})
    assert res.status_code == 200, res.text
    want = layer(plain)["expectedLoss"]
    assert want > first["expectedLoss"] * 1.05
    assert layer(pid)["expectedLoss"] == pytest.approx(want, rel=1e-6)
