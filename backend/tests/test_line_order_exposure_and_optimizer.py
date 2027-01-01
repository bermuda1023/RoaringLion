"""F-026: the line in use (signed, else estimated, else written) in the exposure engine, in the
deal-level optimizer, and on a tower whose tranches have different lines."""

from __future__ import annotations

import io

import numpy as np
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.engine.optimizer import OptimizerRequest, _build_vectors
from app.exposure.layer_calc import layers_from_contract
from app.main import CONTRACT_STORE, SIM_STORE, app
from app.models.domain import GraphNodeSpec
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.contracts import contract_to_programme_deal

client = TestClient(app)
MADE: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _make(status: str = "QUOTED", layers: list[dict] | None = None, **lines) -> str:
    rows = layers or [{}]
    res = client.post("/api/contracts", json={
        "cedentName": "Tranche Re", "programmeName": f"Lines {len(MADE)}", "status": status, "currency": "USD", "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": "sim-synth-cat-v1-100k", **lines,
        "layers": [
            {"layerCode": f"L{i}", "name": f"L{i}", "limit": 50.0, "attachment": 50.0 * i, "depositPremium": 12.0 - 4.0 * i,
             "reinstatements": 1.0, "ripRate": 1.0, **row}
            for i, row in enumerate(rows)
        ],
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return MADE[-1]


def _make_tower(status: str, first: float | None, second: float | None, **lines) -> tuple[str, str]:
    """A deal whose only layer is a tower of two tranches: 40 xs 40 for 20 and 80 xs 80 for 8."""
    pid = _make(status, **lines)
    deal = CONTRACT_STORE.get_contract(pid)
    node = next(n for n in deal.graph.nodes if n.node_type == NodeType.OCC_XL)
    node.node_type = NodeType.CASCADING_TOWER
    terms = [(40.0, 40.0, 20.0, first), (80.0, 80.0, 8.0, second)]
    node.params = {"layerCode": "L0", "layers": [
        {"occLimit": lim, "occAttachment": att, "depositPremium": prem, "reinstatements": 1.0, "ripRate": 1.0,
         **({} if line is None else {"placedShare": line})}
        for lim, att, prem, line in terms
    ]}
    res = client.put(f"/api/programmes/{pid}/graph", json=deal.graph.model_dump(by_alias=True, mode="json"))
    assert res.status_code == 200, res.text
    return pid, node.node_id


@pytest.mark.parametrize("first, second, estimated, want", [
    (None, None, 0.2, [0.2, 0.2]),
    (0.4, None, 0.2, [0.4, 0.2]),
    (0.4, 0.0, 0.2, [0.4, 0.0]),
    (None, None, None, [0.5, 0.5]),
])
def test_exposure_gives_each_tranche_the_line_in_use(first, second, estimated, want):
    pid, _ = _make_tower("QUOTED", first, second, signedLine=None, estimatedSignedLine=estimated, writtenLine=0.5)
    assert [t.share for t in layers_from_contract(CONTRACT_STORE.get_contract(pid))] == want


def test_exposure_of_a_bound_tower_uses_the_signed_line_only():
    pid, _ = _make_tower("BOUND", 0.4, 0.0, signedLine=0.4, estimatedSignedLine=0.2, writtenLine=0.5)
    assert [t.share for t in layers_from_contract(CONTRACT_STORE.get_contract(pid))] == [0.4, 0.0]


def _vectors(pid: str, granularity: str):
    deal = contract_to_programme_deal(CONTRACT_STORE.get_contract(pid))
    occ: list[np.ndarray] = []
    items, mat = _build_vectors(
        [deal], SIM_STORE.get_yelt("sim-synth-cat-v1-100k"), SIM_STORE.get_yelt("ind-synth-cat-v1-100k"),
        OptimizerRequest(granularity=granularity, view=ViewOfRisk.UNADJUSTED, included_statuses=list(ProgrammeStatus), include_retro_ilw_candidate=False),
        occurrence_holder=occ,
    )
    return items, mat, occ[0]


_MONEY = ("prem_1x", "contract_limit_1x", "capital_1x", "el_1x", "profit_1x", "net_income_1x")


@pytest.mark.parametrize("lines, layers, want", [
    ({"signedLine": None, "estimatedSignedLine": 0.2, "writtenLine": 0.5}, [{}, {}], 0.2),
    ({"signedLine": None, "writtenLine": 0.5}, [{}, {}], 0.5),
    # One layer signed, the other unsigned (None) with no estimate: that one is at its written line.
    ({"signedLine": None, "writtenLine": 0.5}, [{"signedLine": 0.3}, {"signedLine": None}], 0.4),
    # One layer signed, the other unsigned (None) with an estimate.
    ({"signedLine": None, "writtenLine": 0.5}, [{"signedLine": 0.3}, {"signedLine": None, "estimatedSignedLine": 0.1, "brokeragePct": 0.2}], 0.2),
    # Explicit 0% signed line on layer 2 stays 0% (average 0.15).
    ({"signedLine": None, "writtenLine": 0.5}, [{"signedLine": 0.3}, {"signedLine": 0.0}], 0.15),
])
def test_an_open_deal_is_on_one_line_in_the_deal_level_optimizer(lines, layers, want):
    pid = _make(layers=layers, **lines)
    (deal,), deal_mat, deal_occ = _vectors(pid, "DEAL")
    rows, row_mat, row_occ = _vectors(pid, "LAYER")
    assert deal["current_share"] == pytest.approx(want)
    shares = np.array([r["current_share"] for r in rows])
    assert deal["el_1x"] > 0.0
    for key in _MONEY:
        assert deal[key] * want == pytest.approx(sum(r[key] * s for r, s in zip(rows, shares))), key
    assert deal_mat[0] * want == pytest.approx(shares @ row_mat, rel=1e-5)
    assert deal_occ[0] * want == pytest.approx(shares @ row_occ, rel=1e-5)


def test_an_open_deal_with_a_mixed_tower_is_on_one_line_in_the_deal_level_optimizer():
    pid, _ = _make_tower("QUOTED", 0.4, None, signedLine=None, estimatedSignedLine=0.2, writtenLine=0.5)
    (deal,), _mat, _occ = _vectors(pid, "DEAL")
    line = (40.0 * 0.4 + 80.0 * 0.2) / 120.0
    assert deal["current_share"] == pytest.approx(line)
    assert deal["prem_1x"] * line == pytest.approx(20.0 * 0.4 + 8.0 * 0.2)
    assert deal["limit_1x"] * line == pytest.approx(32.0)


def test_a_deal_with_no_line_keeps_a_share_of_zero_and_is_shown_at_full_size():
    pid = _make(layers=[{}, {}], signedLine=None, estimatedSignedLine=0.0, writtenLine=0.5)
    (deal,), mat, _ = _vectors(pid, "DEAL")
    assert deal["current_share"] == 0.0
    assert (deal["prem_1x"], deal["limit_1x"]) == pytest.approx((20.0, 100.0))
    assert mat[0] == pytest.approx(_vectors(_make("BOUND", [{}, {}], signedLine=1.0), "DEAL")[1][0], rel=1e-5)


def _tower_pages(pid: str, node_id: str) -> dict[str, tuple[float, float]]:
    """(expected loss, premium) of the tower on each page."""
    (row,) = client.get(f"/api/contracts/{pid}/layers").json()
    nodes = client.post(f"/api/programmes/{pid}/evaluate").json()["views"]["ADJUSTED"]
    canvas = next(n["el"] for n in nodes if n["nodeId"] == node_id)
    (block,) = [n["pricing"] for n in nodes if n.get("pricing")]
    line = client.get(f"/api/programmes/{pid}/deal-analytics").json()["views"]["ADJUSTED"]["programmeLine"]
    return {
        "canvas": (canvas, row["ourPremium"]),
        "layer row": (row["expectedLoss"], row["ourPremium"]),
        "price": (block["expectedLoss"], block["ourPremium"]),
        "analytics": (line["expectedLoss"], line["premium"]),
    }


def test_every_page_gives_each_tranche_of_an_open_tower_its_own_line():
    pid, node_id = _make_tower("QUOTED", 0.4, None, signedLine=None, estimatedSignedLine=0.2, writtenLine=0.5)
    pages = _tower_pages(pid, node_id)
    loss = pages["canvas"][0]
    assert loss > 0.0
    for page, got in pages.items():
        assert got == pytest.approx((loss, 9.6), abs=2e-3), page
    (row,) = client.get(f"/api/contracts/{pid}/layers").json()
    assert (row["ourLimit"], row["ourShare"]) == pytest.approx((32.0, 32.0 / 120.0), abs=1e-5)
    assert row["signedLine"] == pytest.approx(0.4 * 40.0 / 120.0, abs=1e-5)

    res = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
    assert res.status_code == 200, res.text
    sheet = next(ws for ws in load_workbook(io.BytesIO(res.content)).worksheets if "Layer" in ws.title)
    cells = next(r for r in sheet.iter_rows() if r[1].value == "CASCADING_TOWER")
    assert cells[4].value * cells[6].value == pytest.approx(32.0)
    assert cells[9].value == pytest.approx(9.6)
    assert cells[14].value == pytest.approx(loss, abs=1e-3)


def test_a_tower_on_one_line_and_a_bound_tower_read_as_before():
    pid, node_id = _make_tower("QUOTED", 0.25, 0.25, signedLine=0.25, writtenLine=0.5)
    for page, got in _tower_pages(pid, node_id).items():
        assert got[1] == pytest.approx(7.0), page
    pid, _ = _make_tower("BOUND", 0.4, 0.1, signedLine=0.4, writtenLine=0.5)
    (row,) = client.get(f"/api/contracts/{pid}/layers").json()
    assert (row["signedLine"], row["ourPremium"], row["ourLimit"]) == pytest.approx((0.4, 11.2, 48.0))


@pytest.mark.parametrize("first, second, lines", [
    (0.4, None, {"signedLine": None, "estimatedSignedLine": 0.2, "writtenLine": 0.5}),
    (None, 0.3, {"signedLine": None, "writtenLine": 0.5}),
])
def test_an_open_mixed_tower_has_one_premium_in_the_optimizer_and_in_collateral(first, second, lines):
    pid, _ = _make_tower("QUOTED", first, second, **lines)
    (row,) = client.get(f"/api/contracts/{pid}/layers").json()
    (item,), _mat, _occ = _vectors(pid, "LAYER")
    share = item["current_share"]
    assert item["prem_1x"] * share == pytest.approx(row["ourPremium"], abs=1e-4)
    assert item["contract_limit_1x"] * share == pytest.approx(row["ourLimit"], abs=1e-4)
    assert item["profit_1x"] * share == pytest.approx(row["expectedProfit"], abs=2e-3)
    res = client.put(f"/api/contracts/{pid}/layers", json={"layers": [{"nodeId": row["nodeId"], "name": "Tower"}]})
    assert res.status_code == 200, res.text
    stored = CONTRACT_STORE.get_contract(pid).collateral_required
    assert stored == pytest.approx(row["ourLimit"] - row["ourPremium"], abs=1e-4)


def test_a_tower_with_an_unsigned_step_cannot_be_bound():
    from app.services.layer_bind import has_signed_line

    tower = lambda *shares: GraphNodeSpec(
        node_id="t", node_type=NodeType.CASCADING_TOWER, label="T", params={"layers": [{"placedShare": s} for s in shares]}
    )
    assert has_signed_line(tower(0.4, 0.3))
    assert not has_signed_line(tower(0.0, 0.3)) and not has_signed_line(tower(0.4, 0.0))
