"""F-026: a new contract line reaches the layers that hold the old one, and the money with it.

Creating a deal writes the contract's line into every layer sent without one. Before this, a later
change of the contract's line changed the figure shown and nothing else. Expected money is worked
out here from the layer's own 100% figures, which do not depend on the line.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.phase1 import ContractUpdate

client = TestClient(app)
MADE: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _layer(code: str, limit: float, attachment: float, premium: float, **lines) -> dict:
    return {"layerCode": code, "name": code, "limit": limit, "attachment": attachment, "depositPremium": premium,
            "reinstatements": 1.0, "ripRate": 1.0, **lines}


def _deal(*layers: dict, **extra) -> str:
    res = client.post("/api/contracts", json={
        "cedentName": "Line Re", "programmeName": "Contract line", "status": "BOUND", "currency": "USD",
        "writtenLine": 0.2, "signedLine": 0.2, "brokeragePct": 0.1, "regionPerils": ["US-FL-WS"], "perils": ["WS"],
        "simSetId": "sim-synth-cat-v1-100k", "layers": list(layers), **extra,
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return MADE[-1]


def _get(pid: str) -> dict:
    return next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)


def _put(pid: str, **body):
    return client.put(f"/api/contracts/{pid}", json={**body, "expectedVersion": _get(pid)["version"]})


def _layers(pid: str) -> dict[str, dict]:
    return {row["layerCode"]: row for row in client.get(f"/api/contracts/{pid}/layers").json()}


def _priced(pid: str) -> dict[str, float]:
    """Expected loss, premium and profit of the deal on four surfaces."""
    out: dict[str, float] = {}
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()["pricingLink"]
    out["dossier profit"] = dossier["programmeExpectedProfit"]
    res = client.post("/api/portfolio/rollup/slice", json={"portfolioName": "line", "view": "ADJUSTED", "totalCapital": 100.0, "programmeIds": [pid]})
    assert res.status_code == 200, res.text
    out["rollup loss"], out["rollup profit"] = res.json()["expectedLoss"], res.json()["expectedProfit"]
    line = client.get(f"/api/programmes/{pid}/deal-analytics").json()["views"]["ADJUSTED"]["programmeLine"]
    out["analytics loss"], out["analytics profit"] = line["expectedLoss"], line["expectedProfit"]
    return out


@pytest.mark.parametrize("field", ["signedLine", "contractSignedLine"])
def test_money_moves_with_the_contract_line_on_every_surface(field):
    pid = _deal(_layer("A", 60.0, 40.0, 12.0), _layer("B", 100.0, 100.0, 9.0))
    before = _priced(pid)
    assert before["rollup loss"] > 0.0
    assert _put(pid, **{field: 0.4}).status_code == 200
    deal, rows, after = _get(pid), _layers(pid), _priced(pid)
    assert deal["signedLine"] == deal["contractSignedLine"] == 0.4
    assert {code: row["signedLine"] for code, row in rows.items()} == {"A": 0.4, "B": 0.4}
    assert rows["A"]["ourPremium"] == pytest.approx(4.8) and rows["B"]["ourPremium"] == pytest.approx(3.6)
    for name, value in before.items():
        assert after[name] == pytest.approx(2.0 * value, abs=5e-4), name
    assert deal["collateralRequired"] == pytest.approx((60.0 - 12.0) * 0.4 + (100.0 - 9.0) * 0.4, abs=1e-6)


def test_a_layer_with_its_own_line_stays_and_the_contract_shows_the_average():
    pid = _deal(_layer("A", 60.0, 40.0, 12.0), _layer("B", 100.0, 100.0, 9.0, signedLine=0.35, writtenLine=0.5))
    assert _put(pid, signedLine=0.4, writtenLine=0.45).status_code == 200
    rows, deal = _layers(pid), _get(pid)
    assert (rows["A"]["signedLine"], rows["A"]["writtenLine"]) == (0.4, 0.45)
    assert (rows["B"]["signedLine"], rows["B"]["writtenLine"]) == (0.35, 0.5)
    assert deal["signedLine"] == pytest.approx((60 * 0.4 + 100 * 0.35) / 160, abs=1e-6)
    assert deal["contractSignedLine"] == 0.4
    assert deal["collateralRequired"] == pytest.approx(48.0 * 0.4 + 91.0 * 0.35, abs=1e-6)
    # The typed line sent again changes nothing, and does not hide the average.
    assert _put(pid, signedLine=0.4).status_code == 200
    assert _get(pid)["signedLine"] == deal["signedLine"] and _layers(pid) == rows


def test_a_line_no_layer_would_follow_is_refused_and_nothing_is_saved():
    pid = _deal(_layer("A", 60.0, 40.0, 12.0, signedLine=0.3), _layer("B", 100.0, 100.0, 9.0, signedLine=0.35))
    version = _get(pid)["version"]
    res = _put(pid, signedLine=0.6)
    assert res.status_code == 422 and "line of its own" in res.text
    assert _get(pid)["version"] == version and _get(pid)["contractSignedLine"] == 0.2
    # The contract figure itself can still be set: it is what the next layer starts from.
    assert _put(pid, contractSignedLine=0.6).status_code == 200
    assert {code: row["signedLine"] for code, row in _layers(pid).items()} == {"A": 0.3, "B": 0.35}


@pytest.mark.parametrize("field", ["signedLine", "writtenLine", "contractSignedLine", "contractWrittenLine"])
@pytest.mark.parametrize("value", [1.4, -0.1])
def test_a_line_outside_0_to_100_percent_is_refused(field, value):
    pid = _deal(_layer("A", 60.0, 40.0, 12.0))
    assert _put(pid, **{field: value}).status_code == 422
    assert json.dumps(_get(pid)).count('"signedLine": 0.2') >= 1


def test_every_tranche_of_a_tower_that_holds_the_contract_line_follows():
    from app.models.domain import GraphNodeSpec, GraphSpec
    from app.models.enums import NodeType
    from app.services.contracts import _move_layers_with_contract_line

    tower = GraphNodeSpec(node_id="t", node_type=NodeType.CASCADING_TOWER, label="t", params={
        "layers": [{"occLimit": 10.0, "placedShare": 0.2}, {"occLimit": 20.0, "placedShare": 0.35}, {"occLimit": 5.0}],
    })
    graph = GraphSpec(graph_id="g", name="g", nodes=[tower], edges=[])
    assert _move_layers_with_contract_line(graph, "signed_line", 0.2, 0.4) == (True, True)
    assert [t.get("placedShare") for t in graph.nodes[0].params["layers"]] == [0.4, 0.35, None]


def test_the_share_printed_in_the_layer_name_follows():
    pid = _deal(_layer("A", 60.0, 40.0, 12.0), _layer("B", 100.0, 100.0, 9.0, signedLine=0.35))

    def names() -> list[str]:
        listed = {row["layerCode"]: row["nodeId"] for row in client.get(f"/api/contracts/{pid}/layers").json()}
        nodes = {n["nodeId"]: n["label"] for n in _get(pid)["graph"]["nodes"]}
        return [nodes[listed["A"]], nodes[listed["B"]]]

    a, b = names()
    assert "20% share" in a and "35% share" in b
    assert _put(pid, signedLine=0.4).status_code == 200
    assert names() == [a.replace("20% share", "40% share"), b]


_CAN_BE_NULL = sorted(
    (field.alias or name) for name, field in ContractUpdate.model_fields.items() if name not in ("expected_version", "programme_id")
)


@pytest.mark.parametrize("field", _CAN_BE_NULL)
def test_null_never_breaks_a_save_or_moves_the_money(field):
    pid = _deal(_layer("A", 60.0, 40.0, 12.0))
    before = _get(pid)
    res = _put(pid, **{field: None})
    assert res.status_code == 200, res.text
    after = _get(pid)
    for key in ("signedLine", "writtenLine", "limit", "attachment", "depositPremium", "rol", "brokeragePct", "collateralRequired", "status"):
        assert after[key] == before[key], key
