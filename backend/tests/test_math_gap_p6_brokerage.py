"""Brokerage gaps (F-026): one rule, one bound, the typed contract rate is never overwritten.

Every money figure here is compared with a hand figure worked out in this file from the terms
the test typed (premium, line, brokerage rate). The hand figures do not call the brokerage
code. Expected loss and reinstatement premium are loss-model outputs; they are read from the
layer's own node statistics, except in the small-table test, where plain Python works them out
from the loss rows as well.

Rule under test (docs/CONTRACTS.md section 8 rule 4):
  rate   = the layer's own rate if set, else the contract rate as typed; 0 on a hedge
  profit = our premium - our premium x rate + expected RIP - expected loss      (assumed)
  profit = expected recovery - our premium - expected RIP                       (hedge)
"""

from __future__ import annotations

import csv
import io
import math
import re

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.main import CONTRACT_STORE, app

client = TestClient(app)

FARMERS = "prog-farmers-us-27"
# Typed terms of the test programme. Premium is 100% deposit premium in $M, lines are our share.
L1 = {"premium": 6.0, "line": 0.40, "rate": 0.05}  # carries its own brokerage
L2 = {"premium": 4.0, "line": 0.25, "rate": None}  # no rate of its own: uses the contract rate
CONTRACT_RATE = 0.10
# Figures printed at 4 decimals of $M are compared to this; 6-decimal figures use a tighter one.
TOL_4DP = 2.5e-4
TOL_6DP = 5e-6


# ─────────────────────────────────────────────────────────────────────────────
# Plain-Python reference. Nothing below calls the code under test.
# ─────────────────────────────────────────────────────────────────────────────


def ref_rate(layer_rate, contract_rate, *, hedge: bool) -> float:
    """The documented rule, written out by hand."""
    if hedge:
        return 0.0
    raw = contract_rate if layer_rate is None or layer_rate == "" else layer_rate
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(value) or value < 0.0:
        return 0.0
    return 0.9 if value > 0.9 else value


def ref_layer(terms: dict, el: float, rip: float, *, contract_rate: float = CONTRACT_RATE, hedge: bool = False) -> dict:
    """Our premium, brokerage and profit for one layer from typed terms and its loss statistics."""
    our_premium = terms["premium"] * terms["line"]
    rate = ref_rate(terms["rate"], contract_rate, hedge=hedge)
    brokerage = our_premium * rate
    profit = (el - our_premium - rip) if hedge else (our_premium - brokerage + rip - el)
    return {"our_premium": our_premium, "rate": rate, "brokerage": brokerage, "net": our_premium - brokerage, "profit": profit}


def ref_blend(layers: list[dict], contract_rate: float, *, hedge: bool = False) -> float:
    """Premium-weighted rate over the layers (100% premium weights)."""
    total = sum(l["premium"] for l in layers)
    return sum(l["premium"] * ref_rate(l["rate"], contract_rate, hedge=hedge) for l in layers) / total


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _version(pid: str) -> int:
    return int(CONTRACT_STORE.get_contract(pid).version)


def _contract(pid: str) -> dict:
    return next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)


def _layers(pid: str) -> list[dict]:
    res = client.get(f"/api/contracts/{pid}/layers")
    assert res.status_code == 200, res.text
    return res.json()


def _evaluate(pid: str) -> list[dict]:
    res = client.post(f"/api/programmes/{pid}/evaluate")
    assert res.status_code == 200, res.text
    return res.json()["views"]["ADJUSTED"]


def _slice(pid: str) -> dict:
    res = client.post(
        "/api/portfolio/rollup/slice",
        json={"portfolioName": "p6 brokerage", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _loss_stats(nodes: list[dict], layer_ids: list[str]) -> list[tuple[float, float]]:
    """(expected loss, expected RIP) at our share, from each layer node's own statistics."""
    by_id = {n["nodeId"]: n for n in nodes}
    return [(float(by_id[i]["el"]), float(by_id[i]["expectedRip"])) for i in layer_ids]


def _pricing_by_layer(nodes: list[dict]) -> dict[str, dict]:
    return {n["pricing"]["layerNodeId"]: n["pricing"] for n in nodes if n.get("pricing")}


@pytest.fixture(scope="module")
def farmers() -> dict:
    contract = _contract(FARMERS)
    layers = _layers(FARMERS)
    return {
        "common": {"simSetId": contract["simSetId"], "regionPerils": contract["regionPerils"], "perils": contract["perils"]},
        "geometry": [(layers[0]["limit"], layers[0]["attachment"]), (layers[1]["limit"], layers[1]["attachment"])],
    }


def _layer_specs(farmers: dict, rate1=L1["rate"], rate2=L2["rate"]) -> list[dict]:
    out = []
    for code, terms, rate, (limit, attachment) in (
        ("L1", L1, rate1, farmers["geometry"][0]),
        ("L2", L2, rate2, farmers["geometry"][1]),
    ):
        spec = {
            "layerCode": code,
            "name": f"P6 {code}",
            "limit": limit,
            "attachment": attachment,
            "depositPremium": terms["premium"],
            "reinstatements": 1.0,
            "ripRate": 1.0,
            "writtenLine": 0.5,
            "signedLine": terms["line"],
        }
        if rate is not None:
            spec["brokeragePct"] = rate
        out.append(spec)
    return out


def _create(farmers: dict, name: str, *, direction: str | None = None, contract_rate: float | None = CONTRACT_RATE, layers=None, status="BOUND") -> dict:
    body = {
        "cedentName": "P6 Brokerage Mutual",
        "programmeName": name,
        "status": status,
        "writtenLine": 0.5,
        "signedLine": 0.4,
        "layers": layers if layers is not None else _layer_specs(farmers),
        **farmers["common"],
    }
    if contract_rate is not None:
        body["brokeragePct"] = contract_rate
    if direction:
        body["direction"] = direction
    res = client.post("/api/contracts", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _drop(pid: str) -> None:
    client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})


@pytest.fixture(scope="module")
def mixed(farmers: dict):
    """Assumed programme: contract 10%, L1 5%, L2 blank."""
    created = _create(farmers, "P6 Mixed Rates")
    pid = created["programmeId"]
    yield {"pid": pid, "created": created, "layer_ids": [l["nodeId"] for l in _layers(pid)]}
    _drop(pid)


@pytest.fixture(scope="module")
def hedge(farmers: dict):
    """The same two layers bought as protection."""
    created = _create(farmers, "P6 Hedge", direction="EXTERNAL_RETRO")
    pid = created["programmeId"]
    yield {"pid": pid, "created": created, "layer_ids": [l["nodeId"] for l in _layers(pid)]}
    _drop(pid)


def _hand(pid: str, layer_ids: list[str], *, hedge: bool = False, contract_rate: float = CONTRACT_RATE) -> dict:
    stats = _loss_stats(_evaluate(pid), layer_ids)
    rows = [ref_layer(t, el, rip, contract_rate=contract_rate, hedge=hedge) for t, (el, rip) in zip((L1, L2), stats)]
    return {
        "rows": rows,
        "premium": sum(r["our_premium"] for r in rows),
        "brokerage": sum(r["brokerage"] for r in rows),
        "profit": sum(r["profit"] for r in rows),
        "el": sum(el for el, _ in stats),
        "rip": sum(rip for _, rip in stats),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Item 3: one rule function, one bound
# ─────────────────────────────────────────────────────────────────────────────


def test_rule_function_matches_the_plain_python_rule_on_a_grid():
    from types import SimpleNamespace

    from app.engine.pricing_link import _node_brokerage_pct
    from app.models.domain import MAX_BROKERAGE_PCT

    assert MAX_BROKERAGE_PCT == 0.9
    layer_rates = [None, "", 0, 0.0, 0.05, 0.1, 0.9, 0.95, 1.5, -0.1, float("nan"), "abc", "0.07"]
    contract_rates = [0.0, 0.1, 0.0532, 0.9, 0.95, 2.0, -0.05, float("nan")]
    checked = 0
    for hedge_flag in (False, True):
        for layer_rate in layer_rates:
            for contract_rate in contract_rates:
                params = {} if layer_rate is None else {"brokeragePct": layer_rate}
                got = _node_brokerage_pct(SimpleNamespace(params=params), is_hedge=hedge_flag, default_brokerage=contract_rate)
                want = ref_rate(layer_rate, contract_rate, hedge=hedge_flag)
                assert got == pytest.approx(want, abs=1e-12), (hedge_flag, layer_rate, contract_rate, got, want)
                assert 0.0 <= got <= 0.9
                checked += 1
    assert checked == 2 * len(layer_rates) * len(contract_rates)


def test_layer_list_and_rule_function_agree_on_stored_out_of_range_rates():
    """Older data can hold a rate outside the bound. Both must clamp it the same way."""
    from app.engine.pricing_link import _node_brokerage_pct
    from app.models.domain import GraphNodeSpec, GraphSpec
    from app.models.enums import NodeType
    from app.services.contracts import graph_layers

    for stored_rate, contract_rate in ((None, 0.95), (None, 1.5), (None, -0.1), (None, float("nan")), (0.95, 0.1), ("abc", 0.1), (0.2, 0.1)):
        params = {"occLimit": 10.0, "occAttachment": 5.0, "depositPremium": 2.0, "placedShare": 0.5, "layerCode": "L1"}
        if stored_rate is not None:
            params["brokeragePct"] = stored_rate
        node = GraphNodeSpec(node_id="lyr-x", node_type=NodeType.OCC_XL, label="x", params=params)
        graph = GraphSpec(graph_id="g", name="g", version=1, nodes=[node], edges=[])
        for hedge_flag in (False, True):
            row = graph_layers(graph, 0.5, 0.5, default_brokerage=contract_rate, is_hedge=hedge_flag)[0]
            want = ref_rate(stored_rate, contract_rate, hedge=hedge_flag)
            assert row.brokerage_pct == pytest.approx(want, abs=1e-12)
            assert row.brokerage_pct == _node_brokerage_pct(node, is_hedge=hedge_flag, default_brokerage=contract_rate)
            # our premium 2.0 x 0.5 = 1.0, so net premium is 1 - rate
            assert row.our_net_premium == pytest.approx(1.0 * (1.0 - want), abs=1e-6)
            assert ("brokeragePct" in row.editable) is (not hedge_flag)


def test_contract_rate_outside_0_to_90_percent_is_rejected_everywhere(farmers, mixed):
    pid = mixed["pid"]
    for bad in (0.95, -0.05, 1.5):
        for field in ("brokeragePct", "contractBrokeragePct"):
            res = client.put(f"/api/contracts/{pid}", json={field: bad, "expectedVersion": _version(pid)})
            assert res.status_code == 422, (field, bad, res.text)
    res = client.post(
        "/api/contracts",
        json={"cedentName": "P6", "programmeName": "bad rate", "status": "QUOTED", "brokeragePct": 2.0,
              "layers": _layer_specs(farmers, None, None), **farmers["common"]},
    )
    assert res.status_code == 422, res.text
    layer_id = mixed["layer_ids"][1]
    res = client.put(f"/api/contracts/{pid}/layers", json={"layers": [{"nodeId": layer_id, "brokeragePct": 0.95}], "expectedVersion": _version(pid)})
    assert res.status_code == 422, res.text
    res = client.post(f"/api/contracts/{pid}/layers", params={"expectedVersion": _version(pid)},
                      json={"limit": 10, "attachment": 200, "brokeragePct": 0.95})
    assert res.status_code == 422, res.text
    # Nothing above changed the contract.
    after = _contract(pid)
    assert after["contractBrokeragePct"] == CONTRACT_RATE
    assert [l["brokeragePct"] for l in _layers(pid)] == [0.05, 0.10]

    from pydantic import ValidationError

    from app.routes_public_api import StatelessDagCalculateRequest
    from app.services.business_planning import HypotheticalPlanDeal

    with pytest.raises(ValidationError):
        HypotheticalPlanDeal(cedent_name="x", programme_name="y", brokerage_pct=0.95)
    assert "brokerage_pct" in StatelessDagCalculateRequest.model_fields
    le = [m.le for m in StatelessDagCalculateRequest.model_fields["brokerage_pct"].metadata if hasattr(m, "le")]
    assert le == [0.9]


# ─────────────────────────────────────────────────────────────────────────────
# Item 1: the typed contract rate is never overwritten
# ─────────────────────────────────────────────────────────────────────────────


def _assert_mixed_prices_at_typed_rule(pid: str, layer_ids: list[str]) -> dict:
    hand = _hand(pid, layer_ids)
    # Hand figures that need no loss model at all.
    assert hand["premium"] == pytest.approx(6.0 * 0.40 + 4.0 * 0.25)  # 3.4
    assert hand["brokerage"] == pytest.approx(2.4 * 0.05 + 1.0 * 0.10)  # 0.22
    assert [r["rate"] for r in hand["rows"]] == [0.05, 0.10]

    contract = _contract(pid)
    assert contract["contractBrokeragePct"] == pytest.approx(CONTRACT_RATE, abs=1e-12)
    assert contract["brokeragePct"] == pytest.approx(ref_blend([L1, L2], CONTRACT_RATE), abs=1e-6)  # 0.07, display only

    rows = _layers(pid)
    for row, want in zip(rows, hand["rows"]):
        assert row["brokeragePct"] == pytest.approx(want["rate"], abs=1e-12)
        assert row["ourPremium"] == pytest.approx(want["our_premium"], abs=1e-6)
        assert row["ourNetPremium"] == pytest.approx(want["net"], abs=1e-6)

    nodes = _evaluate(pid)
    pricing = _pricing_by_layer(nodes)
    for layer_id, want in zip(layer_ids, hand["rows"]):
        p = pricing[layer_id]
        assert p["brokeragePct"] == pytest.approx(want["rate"], abs=1e-12)
        assert p["brokerage"] == pytest.approx(want["brokerage"], abs=TOL_6DP)
        assert p["netPremium"] == pytest.approx(want["net"], abs=TOL_6DP)
        assert p["expectedProfit"] == pytest.approx(want["profit"], abs=TOL_4DP)
    assert sum(pricing[i]["expectedProfit"] for i in layer_ids) == pytest.approx(hand["profit"], abs=TOL_4DP)

    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    assert dossier["pricingLink"]["programmeExpectedProfit"] == pytest.approx(hand["profit"], abs=TOL_4DP)
    assert dossier["contract"]["contractBrokeragePct"] == pytest.approx(CONTRACT_RATE, abs=1e-12)

    rollup = _slice(pid)
    assert rollup["brokerage"] == pytest.approx(hand["brokerage"], abs=TOL_4DP)
    assert rollup["expectedProfit"] == pytest.approx(hand["profit"], abs=TOL_4DP)
    return hand


def test_unrated_layer_prices_at_typed_contract_rate_after_create_renames_and_graph_saves(mixed):
    pid, layer_ids = mixed["pid"], mixed["layer_ids"]
    # The create response already carries the typed rate, and the blended figure separately.
    assert mixed["created"]["contractBrokeragePct"] == CONTRACT_RATE
    assert mixed["created"]["brokeragePct"] == pytest.approx(0.07, abs=1e-6)
    before = _assert_mixed_prices_at_typed_rule(pid, layer_ids)

    for i in range(3):
        res = client.put(
            f"/api/contracts/{pid}/layers",
            json={"layers": [{"nodeId": layer_ids[0], "label": f"P6 L1 renamed {i}"}], "expectedVersion": _version(pid)},
        )
        assert res.status_code == 200, res.text
        assert _contract(pid)["contractBrokeragePct"] == CONTRACT_RATE
    for _ in range(2):
        graph = client.get(f"/api/programmes/{pid}").json()["graph"]
        res = client.put(f"/api/programmes/{pid}/graph", params={"expectedVersion": _version(pid)}, json=graph)
        assert res.status_code == 200, res.text
        assert _contract(pid)["contractBrokeragePct"] == CONTRACT_RATE

    after = _assert_mixed_prices_at_typed_rule(pid, layer_ids)
    assert after["profit"] == pytest.approx(before["profit"], abs=1e-9)
    assert after["brokerage"] == pytest.approx(0.22, abs=1e-12)


def test_contract_rate_changes_only_when_the_user_sets_it(mixed):
    pid = mixed["pid"]
    shown = _contract(pid)["brokeragePct"]
    assert shown == pytest.approx(0.07, abs=1e-6)

    # Reading a contract and saving the blended figure back must not replace the typed rate.
    res = client.put(f"/api/contracts/{pid}", json={"brokeragePct": shown, "expectedVersion": _version(pid)})
    assert res.status_code == 200, res.text
    assert _contract(pid)["contractBrokeragePct"] == CONTRACT_RATE
    assert [l["brokeragePct"] for l in _layers(pid)] == [0.05, 0.10]

    # A real change moves the unrated layer and leaves the rated one alone.
    res = client.put(f"/api/contracts/{pid}", json={"brokeragePct": 0.20, "expectedVersion": _version(pid)})
    assert res.status_code == 200, res.text
    body = _contract(pid)
    assert body["contractBrokeragePct"] == 0.20
    assert body["brokeragePct"] == pytest.approx(ref_blend([L1, L2], 0.20), abs=1e-6)  # (6x5% + 4x20%) / 10 = 11%
    rows = _layers(pid)
    assert [l["brokeragePct"] for l in rows] == [0.05, 0.20]
    assert rows[1]["ourNetPremium"] == pytest.approx(4.0 * 0.25 * (1 - 0.20), abs=1e-6)
    rollup = _slice(pid)
    assert rollup["brokerage"] == pytest.approx(2.4 * 0.05 + 1.0 * 0.20, abs=TOL_4DP)

    # A layer edit after that still leaves the typed 20% in place.
    res = client.put(
        f"/api/contracts/{pid}/layers",
        json={"layers": [{"nodeId": mixed["layer_ids"][0], "label": "P6 L1 again"}], "expectedVersion": _version(pid)},
    )
    assert res.status_code == 200, res.text
    assert _contract(pid)["contractBrokeragePct"] == 0.20

    res = client.put(f"/api/contracts/{pid}", json={"contractBrokeragePct": CONTRACT_RATE, "expectedVersion": _version(pid)})
    assert res.status_code == 200, res.text
    assert _contract(pid)["contractBrokeragePct"] == CONTRACT_RATE
    assert [l["brokeragePct"] for l in _layers(pid)] == [0.05, 0.10]


def test_contract_whose_rate_was_already_overwritten_is_frozen_not_made_worse(farmers):
    """Before this fix a save stored the layer average over the typed rate (typed 10% became
    7%, then 5.8%, then 5.32%). The typed number is gone for such a contract. It must now stay
    exactly where it is: same price as the day before the fix, and no further drift."""
    from app.db.database import get_session
    from app.db.models import ContractRecord

    created = _create(farmers, "P6 Legacy Overwritten", status="QUOTED")
    pid = created["programmeId"]
    try:
        stale = 0.0532
        with get_session() as db:
            rec = db.query(ContractRecord).filter(ContractRecord.programme_id == pid).one()
            rec.brokerage_pct = stale
            db.commit()
        layer_ids = [l["nodeId"] for l in _layers(pid)]
        for i in range(3):
            assert _contract(pid)["contractBrokeragePct"] == stale
            assert [l["brokeragePct"] for l in _layers(pid)] == [0.05, stale]
            res = client.put(
                f"/api/contracts/{pid}/layers",
                json={"layers": [{"nodeId": layer_ids[0], "label": f"legacy {i}"}], "expectedVersion": _version(pid)},
            )
            assert res.status_code == 200, res.text
        graph = client.get(f"/api/programmes/{pid}").json()["graph"]
        res = client.put(f"/api/programmes/{pid}/graph", params={"expectedVersion": _version(pid)}, json=graph)
        assert res.status_code == 200, res.text
        assert _contract(pid)["contractBrokeragePct"] == stale
        pricing = _pricing_by_layer(_evaluate(pid))
        assert pricing[layer_ids[1]]["brokerage"] == pytest.approx(4.0 * 0.25 * stale, abs=TOL_6DP)
        assert pricing[layer_ids[0]]["brokerage"] == pytest.approx(6.0 * 0.40 * 0.05, abs=TOL_6DP)
    finally:
        _drop(pid)


def test_all_rated_and_none_rated_programmes_keep_their_figures(farmers):
    """The cases that were already stable must read the same as before."""
    rated = _create(farmers, "P6 All Rated", layers=_layer_specs(farmers, 0.05, 0.15), status="QUOTED")
    none = _create(farmers, "P6 None Rated", layers=_layer_specs(farmers, None, None), contract_rate=None, status="QUOTED")
    try:
        # (6 x 5% + 4 x 15%) / 10 = 9%
        assert rated["brokeragePct"] == pytest.approx(0.09, abs=1e-6)
        assert [l["brokeragePct"] for l in _layers(rated["programmeId"])] == [0.05, 0.15]
        # No rate typed anywhere: the contract default of 10% applies to both layers.
        assert none["contractBrokeragePct"] == 0.10 and none["brokeragePct"] == pytest.approx(0.10, abs=1e-12)
        assert [l["brokeragePct"] for l in _layers(none["programmeId"])] == [0.10, 0.10]
    finally:
        _drop(rated["programmeId"])
        _drop(none["programmeId"])


# ─────────────────────────────────────────────────────────────────────────────
# Every surface against the hand figure (mixed programme)
# ─────────────────────────────────────────────────────────────────────────────


def _exec_summary(xlsx_bytes: bytes) -> tuple[dict, openpyxl.Workbook]:
    """Executive Summary rows by label. A cell that links to another sheet is followed once."""
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)

    def value(sheet: str, ref: str):
        raw = wb[sheet][ref].value
        match = re.fullmatch(r"='([^']+)'!([A-Z]+\d+)", raw) if isinstance(raw, str) else None
        return wb[match.group(1)][match.group(2)].value if match else raw

    out = {}
    for row in wb["Executive Summary"].iter_rows(max_col=3):
        label = row[0].value
        if isinstance(label, str) and label:
            out[label] = (value("Executive Summary", f"B{row[0].row}"), value("Executive Summary", f"C{row[0].row}"), row[1].value, row[2].value)
    return out, wb


def _layer_sheet_rows(wb: openpyxl.Workbook) -> list[dict]:
    ws = wb["Layer Structure"]
    header_row = next(row for row in ws.iter_rows() if "Brok %" in [c.value for c in row])
    headers = [c.value for c in header_row]
    rows = []
    r = header_row[0].row + 1
    while ws.cell(r, 1).value and not str(ws.cell(r, 1).value).startswith("TOTAL"):
        rows.append({h: ws.cell(r, i + 1).value for i, h in enumerate(headers) if h})
        r += 1
    return rows


def test_every_surface_equals_the_hand_figure_for_a_programme_with_mixed_rates(mixed):
    from app.services.deal_analytics_cache import clear_deal_analytics_cache

    clear_deal_analytics_cache()
    pid, layer_ids = mixed["pid"], mixed["layer_ids"]
    hand = _assert_mixed_prices_at_typed_rule(pid, layer_ids)  # layer list, pricing output, dossier, slice rollup

    # Optimizer: profit at 100% times our share, summed over the two layers.
    opt = client.get("/api/optimizer/layers", params={"includedStatuses": ["BOUND"]})
    assert opt.status_code == 200, opt.text
    opt_rows = {r["layerId"]: r for r in opt.json() if r.get("programmeId") == pid}
    assert set(opt_rows) == set(layer_ids)
    opt_profit = sum(float(opt_rows[i]["expectedProfit1xM"]) * float(opt_rows[i]["currentShare"]) for i in layer_ids)
    assert opt_profit == pytest.approx(hand["profit"], abs=TOL_4DP)
    for layer_id, terms, want in zip(layer_ids, (L1, L2), hand["rows"]):
        # 100% profit = premium x (1 - rate) + (RIP - EL) / line
        el, rip = _loss_stats(_evaluate(pid), [layer_id])[0]
        want_1x = terms["premium"] * (1 - want["rate"]) + (rip - el) / terms["line"]
        assert float(opt_rows[layer_id]["expectedProfit1xM"]) == pytest.approx(want_1x, abs=4 * TOL_4DP)

    # Deal analytics.
    da = client.get(f"/api/programmes/{pid}/deal-analytics")
    assert da.status_code == 200, da.text
    view = da.json()["views"]["ADJUSTED"]
    line, full = view["programmeLine"], view["programmeFull"]
    assert line["premium"] == pytest.approx(hand["premium"], abs=TOL_4DP)
    assert line["brokerage"] == pytest.approx(hand["brokerage"], abs=TOL_4DP)
    assert line["expectedProfit"] == pytest.approx(hand["profit"], abs=TOL_4DP)
    # 100% basis: 6 x 5% + 4 x 10% = 0.70 on 10.0 premium
    assert full["premium"] == pytest.approx(10.0, abs=TOL_4DP)
    assert full["brokerage"] == pytest.approx(6.0 * 0.05 + 4.0 * 0.10, abs=TOL_4DP)
    assert full["expectedProfit"] == pytest.approx(
        full["premium"] - 0.70 + full["expectedRip"] - full["expectedLoss"], abs=TOL_4DP
    )

    # HTML tear sheet prints two decimals.
    html = client.get(f"/api/exports/programme-tearsheet/{pid}")
    assert html.status_code == 200, html.text
    assert f"Brok ${hand['brokerage']:.2f}m" in html.text
    assert "Brok $0.70m" in html.text
    shown = re.search(r"Expected Profit \(At Line\)</div>\s*<div class=\"kpi-val\">\$([-0-9.]+)m", html.text)
    assert shown and float(shown.group(1)) == pytest.approx(hand["profit"], abs=0.006)

    # Excel tear sheet: inputs, then the profit formula re-added by hand.
    xls = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
    assert xls.status_code == 200, xls.text
    summary, wb = _exec_summary(xls.content)
    prem_full, prem_line = summary["Deposit Premium"][:2]
    brok_full, brok_line = summary["Less: Brokerage"][:2]
    el_full, el_line = summary["Expected Loss (Adjusted / Mix)"][:2]
    rip_full, rip_line = summary["Expected RIP"][:2]
    assert (prem_full, prem_line) == pytest.approx((10.0, hand["premium"]), abs=TOL_4DP)
    assert (brok_full, brok_line) == pytest.approx((0.70, hand["brokerage"]), abs=TOL_4DP)
    assert summary["Expected Profit"][3].startswith("=C") and "-" in summary["Expected Profit"][3]
    assert prem_line - brok_line + rip_line - el_line == pytest.approx(hand["profit"], abs=2 * TOL_4DP)
    sheet_rows = _layer_sheet_rows(wb)
    assert [row["Brok %"] for row in sheet_rows] == pytest.approx([0.05, 0.10], abs=1e-12)
    for row, terms, want in zip(sheet_rows, (L1, L2), hand["rows"]):
        assert row["Prem 100%"] * row["Our Share"] == pytest.approx(want["our_premium"], abs=1e-9)
        sheet_profit = want["our_premium"] - want["our_premium"] * row["Brok %"] + row["Exp RIP"] - row["Adj EL"]
        assert sheet_profit == pytest.approx(want["profit"], abs=TOL_4DP)

    # Portfolio CSV: this programme's two rows, each re-added.
    csv_res = client.get("/api/exports/portfolio-csv")
    assert csv_res.status_code == 200, csv_res.text
    table = _csv_layer_table(csv_res.text)
    mine = [row for row in table if row["Programme ID"] == pid]
    assert len(mine) == 2
    for row, want in zip(mine, hand["rows"]):
        assert float(row["Premium ($M)"]) == pytest.approx(want["our_premium"], abs=TOL_4DP)
        assert float(row["Brokerage ($M)"]) == pytest.approx(want["brokerage"], abs=TOL_4DP)
        assert float(row["Expected Profit ($M)"]) == pytest.approx(want["profit"], abs=TOL_4DP)


# ─────────────────────────────────────────────────────────────────────────────
# Item 2: hedges
# ─────────────────────────────────────────────────────────────────────────────


def test_hedge_pays_no_brokerage_on_the_layer_list_or_any_profit_surface(hedge):
    pid, layer_ids = hedge["pid"], hedge["layer_ids"]
    hand = _hand(pid, layer_ids, hedge=True)
    assert hand["brokerage"] == 0.0
    assert hand["premium"] == pytest.approx(3.4)
    # Hand profit: expected recovery - premium - expected RIP
    assert hand["profit"] == pytest.approx(hand["el"] - 3.4 - hand["rip"], abs=1e-12)

    # The typed 10% is kept, but a hedge shows and prices 0%.
    contract = _contract(pid)
    assert contract["contractBrokeragePct"] == CONTRACT_RATE
    assert contract["brokeragePct"] == 0.0
    for row, want in zip(_layers(pid), hand["rows"]):
        assert row["brokeragePct"] == 0.0
        assert row["ourNetPremium"] == pytest.approx(want["our_premium"], abs=1e-6)
        assert row["ourNetPremium"] == row["ourPremium"]
        assert "brokeragePct" not in row["editable"]

    pricing = _pricing_by_layer(_evaluate(pid))
    for layer_id, want in zip(layer_ids, hand["rows"]):
        p = pricing[layer_id]
        assert p["brokeragePct"] == 0.0 and p["brokerage"] == 0.0
        assert p["netPremium"] == pytest.approx(want["our_premium"], abs=TOL_6DP)
        assert p["expectedProfit"] == pytest.approx(want["profit"], abs=TOL_4DP)

    dossier = client.get(f"/api/contracts/{pid}/dossier").json()
    assert dossier["pricingLink"]["programmeExpectedProfit"] == pytest.approx(hand["profit"], abs=TOL_4DP)
    rollup = _slice(pid)
    assert rollup["brokerage"] == 0.0
    assert rollup["expectedProfit"] == pytest.approx(hand["profit"], abs=TOL_4DP)
    for row, want in zip(rollup["layerAllocations"], hand["rows"]):
        assert row["brokerage"] == 0.0
        # A hedge row is signed: premium, RIP and EL are negative. Premium - Brokerage + RIP - EL = Profit.
        assert row["premium"] - row["brokerage"] + row["expectedRip"] - row["el"] == pytest.approx(row["expectedProfit"], abs=TOL_4DP)
        assert row["expectedProfit"] == pytest.approx(want["profit"], abs=TOL_4DP)

    html = client.get(f"/api/exports/programme-tearsheet/{pid}")
    assert html.status_code == 200, html.text
    assert "Brok $0.00m" in html.text and "Brok $0.19m" not in html.text and "Brok $0.22m" not in html.text

    xls = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
    assert xls.status_code == 200, xls.text
    summary, wb = _exec_summary(xls.content)
    assert summary["Less: Brokerage"][:2] == (0, 0) or summary["Less: Brokerage"][:2] == pytest.approx((0.0, 0.0))
    el_line, prem_line, rip_line = summary["Expected Loss (Adjusted / Mix)"][1], summary["Deposit Premium"][1], summary["Expected RIP"][1]
    assert el_line - prem_line - rip_line == pytest.approx(hand["profit"], abs=2 * TOL_4DP)
    assert [row["Brok %"] for row in _layer_sheet_rows(wb)] == [0, 0]


# ─────────────────────────────────────────────────────────────────────────────
# Item 4: portfolio CSV and portfolio tear sheet reconcile
# ─────────────────────────────────────────────────────────────────────────────


def _csv_rows(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def _csv_metrics(text: str) -> dict[str, str]:
    return {row[0]: row[1] for row in _csv_rows(text) if len(row) == 2}


def _csv_layer_table(text: str) -> list[dict]:
    rows = _csv_rows(text)
    start = next(i for i, row in enumerate(rows) if row and row[0] == "Programme ID")
    header = rows[start]
    out = []
    for row in rows[start + 1:]:
        if not row:
            break
        out.append(dict(zip(header, row)))
    return out


def test_portfolio_csv_and_tearsheet_print_brokerage_and_add_up(mixed, hedge):
    text = client.get("/api/exports/portfolio-csv").text
    metrics = _csv_metrics(text)
    net, brok = float(metrics["Net Premium ($M)"]), float(metrics["Brokerage ($M)"])
    rip, el, profit = float(metrics["Expected RIP ($M)"]), float(metrics["Expected Loss ($M)"]), float(metrics["Expected Profit ($M)"])
    extra = float(metrics.get("Gross Collateral Yield ($M)", 0.0)) - float(metrics.get("Management Fee ($M)", 0.0))
    # The printed rows now add up to the printed profit (five figures at 4 decimals each).
    assert net - brok + rip - el + extra == pytest.approx(profit, abs=3e-4)
    assert brok > 0.2  # at least this file's own programme; before the fix the row did not exist

    table = _csv_layer_table(text)
    assert table and "Brokerage ($M)" in table[0] and "Expected Profit ($M)" in table[0]
    # The two new columns are the last two, so every older column keeps its position.
    header = next(row for row in _csv_rows(text) if row and row[0] == "Programme ID")
    assert header[-2:] == ["Brokerage ($M)", "Expected Profit ($M)"] and header[12] == "Marginal ROC (%)"
    known = [row for row in table if row["EL ($M)"] != "unknown" and row["Expected Profit ($M)"] not in ("unknown", "")]
    assert len(known) >= 4
    for row in known:
        added = float(row["Premium ($M)"]) - float(row["Brokerage ($M)"]) + float(row["Expected RIP ($M)"]) - float(row["EL ($M)"])
        assert added == pytest.approx(float(row["Expected Profit ($M)"]), abs=TOL_4DP), row
        if row["Direction"] == "Hedge":
            assert float(row["Brokerage ($M)"]) == 0.0
    # Layer brokerage sums to the total brokerage line.
    assert sum(float(row["Brokerage ($M)"]) for row in table) == pytest.approx(brok, abs=len(table) * 5e-5 + 5e-5)
    # Hand check on this file's rows: 2.4 x 5% and 1.0 x 10% for the assumed deal, 0 for the hedge.
    assert [float(r["Brokerage ($M)"]) for r in table if r["Programme ID"] == mixed["pid"]] == pytest.approx([0.12, 0.10], abs=5e-5)
    assert [float(r["Brokerage ($M)"]) for r in table if r["Programme ID"] == hedge["pid"]] == [0.0, 0.0]

    html = client.get("/api/exports/portfolio-tearsheet").text
    assert "Expected Profit Build-Up" in html
    shown = re.search(r"Less: Brokerage</td><td class='num'>-\$([0-9.]+)m", html)
    assert shown and float(shown.group(1)) == pytest.approx(brok, abs=5e-5)
    assert '<th class="num">Brokerage</th>' in html and '<th class="num">Exp Profit</th>' in html


def test_portfolio_csv_keeps_the_formula_guard_on_the_new_columns():
    """A cedent name that starts like a formula is still written as text."""
    from app.models.domain import LayerAllocationRow, PortfolioRollupResponse, RunManifest
    from app.models.enums import ViewOfRisk
    from app.services.exports import build_portfolio_csv

    row = LayerAllocationRow(
        programme_id="prog-x", layer_id="l", layer_name="@SUM(A1)", cedent_name="=cmd|' /C calc'!A0",
        limit=10.0, premium=2.0, signed_line=0.5, el=0.5, expected_rip=0.1, brokerage=0.2, expected_profit=1.4,
        standalone_tvar_250=5.0, euler_cotvar_250=4.0, diversification_credit_pct=20.0, marginal_roc_pct=35.0,
    )
    old_row = row.model_copy(update={"brokerage": None, "layer_name": "saved before the field existed"})
    manifest = RunManifest(
        manifest_id="m", run_type="PORTFOLIO_ROLLUP", created_at="2027-01-01T00:00:00Z", engine_version="t",
        input_hashes={}, parameters={}, output_hash="0" * 16, breadcrumb=[],
    )
    rollup = PortfolioRollupResponse(
        portfolio_id="p", portfolio_name="+1+1", view=ViewOfRisk.ADJUSTED, currency="USD", num_trials=10, compute_ms=1.0,
        total_capital=100.0, deployed_collateral=8.0, gross_premium=4.0, net_premium=4.0, expected_rip=0.2,
        expected_loss=1.0, expected_profit=2.8, brokerage=0.4, mean_roc_pct=2.8, no_event_roc_pct=3.0,
        break_even_prob_pct=90.0, portfolio_var_250=5.0, portfolio_tvar_250=6.0, cotvar_sum_check_diff=0.0,
        cdf_curve=[], quantiles={}, guidelines=[], layer_allocations=[row, old_row], manifest=manifest,
    )
    rows = _csv_rows(build_portfolio_csv(rollup))
    cells = [cell for line in rows for cell in line]
    assert not any(cell.startswith(("=", "+", "@")) for cell in cells), [c for c in cells if c.startswith(("=", "+", "@"))]
    metrics = {line[0]: line[1] for line in rows if len(line) == 2}
    assert float(metrics["Brokerage ($M)"]) == 0.4
    # 4.0 - 0.4 + 0.2 - 1.0 = 2.8
    assert float(metrics["Net Premium ($M)"]) - 0.4 + 0.2 - 1.0 == pytest.approx(float(metrics["Expected Profit ($M)"]))
    table = _csv_layer_table(build_portfolio_csv(rollup))
    assert float(table[0]["Brokerage ($M)"]) == 0.2 and float(table[0]["Expected Profit ($M)"]) == 1.4
    # 2.0 - 0.2 + 0.1 - 0.5 = 1.4
    assert 2.0 - 0.2 + 0.1 - 0.5 == pytest.approx(float(table[0]["Expected Profit ($M)"]))
    # A row saved before the field existed prints an empty brokerage cell, not a made-up 0.
    assert table[1]["Brokerage ($M)"] == ""


# ─────────────────────────────────────────────────────────────────────────────
# Item 5: business-plan hypothetical deals
# ─────────────────────────────────────────────────────────────────────────────


def _plan_deal(farmers: dict, **extra) -> dict:
    limit, attachment = farmers["geometry"][0]
    return {
        "cedentName": "P6 Plan Co",
        "programmeName": "P6 Plan XL",
        "signedLine": 0.4,
        "regionPerils": farmers["common"]["regionPerils"],
        "layers": [{"layerCode": "L1", "attachment": attachment, "limit": limit, "rolPct": 12.0, "reinstatements": 1.0}],
        **extra,
    }


def test_plan_deal_builder_uses_the_contract_rule(farmers):
    from datetime import date

    from app.engine.pricing_link import LAYER_NODE_TYPES, _node_brokerage_pct
    from app.services.business_planning import HypotheticalPlanDeal, _build_hypothetical_deal

    sim_id = farmers["common"]["simSetId"]
    for extra, want in (({}, 0.10), ({"brokeragePct": 0.05}, 0.05), ({"brokeragePct": 0.0}, 0.0), ({"direction": "EXTERNAL_RETRO"}, 0.0)):
        spec = HypotheticalPlanDeal(**_plan_deal(farmers, **extra))
        deal, _row = _build_hypothetical_deal(
            spec, target_dt=date(2028, 1, 15), base_sim_id=sim_id, ind_sim_id=sim_id, all_contracts=CONTRACT_STORE.list_contracts()
        )
        hedge_flag = extra.get("direction") == "EXTERNAL_RETRO"
        layer_nodes = [n for n in deal.graph.nodes if n.node_type in LAYER_NODE_TYPES]
        assert layer_nodes and all(n.params.get("brokeragePct") is None for n in layer_nodes)
        rates = [_node_brokerage_pct(n, is_hedge=hedge_flag, default_brokerage=deal.brokerage_pct) for n in layer_nodes]
        assert rates == [want] * len(layer_nodes), (extra, deal.brokerage_pct, rates)
        assert want == ref_rate(None, extra.get("brokeragePct", 0.10), hedge=hedge_flag)


def test_plan_deal_through_the_api_pays_the_same_brokerage_as_the_booked_contract(farmers):
    limit, attachment = farmers["geometry"][0]
    our_premium = limit * 0.12 * 0.4  # 100% premium is limit x ROL; our line is 40%
    base = {"snapshotDate": "2027-01-15", "targetDate": "2027-01-15"}
    without = client.post("/api/business-plans/evaluate", json=base)
    with_deal = client.post("/api/business-plans/evaluate", json={**base, "hypotheticalDeals": [_plan_deal(farmers)]})
    assert without.status_code == 200 and with_deal.status_code == 200, (without.text[:300], with_deal.text[:300])
    before, after = without.json()["comparison"]["portfolioA"], with_deal.json()["comparison"]["portfolioA"]
    assert after["grossPremium"] - before["grossPremium"] == pytest.approx(our_premium, abs=TOL_4DP)
    # Hand figure: 10% of our premium. Before the fix this difference was 0.
    assert after["brokerage"] - before["brokerage"] == pytest.approx(0.10 * our_premium, abs=TOL_4DP)

    # The same deal entered as a contract, no brokerage typed anywhere.
    booked = client.post(
        "/api/contracts",
        json={"cedentName": "P6 Plan Co", "programmeName": "P6 Plan XL booked", "status": "QUOTED", "writtenLine": 0.4, "signedLine": 0.4,
              "layers": [{"layerCode": "L1", "limit": limit, "attachment": attachment, "depositPremium": limit * 0.12,
                          "reinstatements": 1.0, "ripRate": 1.0, "writtenLine": 0.4, "signedLine": 0.4}],
              **farmers["common"]},
    )
    assert booked.status_code == 200, booked.text
    pid = booked.json()["programmeId"]
    try:
        rollup = _slice(pid)
        assert rollup["brokerage"] == pytest.approx(0.10 * our_premium, abs=TOL_4DP)
        plan_profit = after["expectedProfit"] - before["expectedProfit"]
        assert plan_profit == pytest.approx(rollup["expectedProfit"], abs=4 * TOL_4DP)
        # Hand figure from the booked layer's loss statistics.
        layer_id = _layers(pid)[0]["nodeId"]
        el, rip = _loss_stats(_evaluate(pid), [layer_id])[0]
        assert rollup["expectedProfit"] == pytest.approx(our_premium * 0.90 + rip - el, abs=TOL_4DP)
    finally:
        _drop(pid)


# ─────────────────────────────────────────────────────────────────────────────
# Item 8: Excel fallback when deal analytics failed
# ─────────────────────────────────────────────────────────────────────────────


def test_excel_without_deal_analytics_shows_not_available_instead_of_a_wrong_100pct_profit(mixed, monkeypatch):
    import app.routes_extended as routes_extended

    pid, layer_ids = mixed["pid"], mixed["layer_ids"]
    hand = _hand(pid, layer_ids)

    def boom(*_args, **_kwargs):
        raise RuntimeError("deal analytics is down")

    monkeypatch.setattr(routes_extended, "dispatch_deal_analytics", boom)
    xls = client.get(f"/api/exports/programme-tearsheet/{pid}/excel")
    assert xls.status_code == 200, xls.text
    wb = openpyxl.load_workbook(io.BytesIO(xls.content), data_only=False)
    ws = wb["Executive Summary"]
    cells = {row[0].value: (row[1].value, row[2].value) for row in ws.iter_rows(max_col=3) if isinstance(row[0].value, str)}
    for label in ("Expected Loss (Adjusted / Mix)", "Expected RIP", "Expected Profit", "Upfront Loss Ratio", "Total Loss Ratio", "Loss on Line (LOL)"):
        assert cells[label][0] == "n/a", (label, cells[label])
    # Before the fix the 100% profit cell was a formula that gave premium less brokerage (9.3).
    assert not str(cells["Expected Profit"][0]).startswith("=")
    # The At Line column still works and equals the hand figure, read off the layer sheet.
    assert str(cells["Expected Profit"][1]).startswith("=C")
    rows = _layer_sheet_rows(wb)
    at_line = sum(
        want["our_premium"] - want["our_premium"] * row["Brok %"] + row["Exp RIP"] - row["Adj EL"]
        for row, want in zip(rows, hand["rows"])
    )
    assert at_line == pytest.approx(hand["profit"], abs=2 * TOL_4DP)


# ─────────────────────────────────────────────────────────────────────────────
# Small loss table: loss side worked out in plain Python too
# ─────────────────────────────────────────────────────────────────────────────

# (trial, day, event, loss $M). Sorted by trial, day, event. One row per occurrence. 8 trials.
TINY_ROWS = [
    (1, 240, 101, 30.0),
    (2, 241, 102, 15.0),
    (2, 250, 103, 40.0),
    (3, 245, 104, 12.0),
    (4, 242, 105, 50.0),
    (4, 251, 106, 50.0),
    (4, 255, 107, 50.0),
]
TINY_TRIALS = 8


def _tiny_reference(limit: float, attachment: float, premium: float, line: float, rate: float) -> dict:
    """20 xs 10 occurrence layer with one reinstatement at 100%, by brute force."""
    annual: dict[int, float] = {}
    for trial, _day, _event, loss in TINY_ROWS:
        annual[trial] = annual.get(trial, 0.0) + min(max(loss - attachment, 0.0), limit)
    paid = [min(total, 2.0 * limit) for total in annual.values()]  # original limit plus one reinstatement
    reinstated = [min(total, 1.0 * limit) for total in annual.values()]  # limit that had to be bought back
    el_100 = sum(paid) / TINY_TRIALS
    rip_100 = sum(premium * amount / limit for amount in reinstated) / TINY_TRIALS
    our_premium = premium * line
    return {
        "el": el_100 * line,
        "rip": rip_100 * line,
        "our_premium": our_premium,
        "brokerage": our_premium * rate,
        "profit": our_premium - our_premium * rate + rip_100 * line - el_100 * line,
    }


def test_small_table_programme_profit_equals_a_full_plain_python_figure():
    csv_body = "trial_id,event_id,day_of_year,region_peril_key,loss_m,num_trials\n" + "".join(
        f"{trial},{event},{day},US-FL-WS,{loss},{TINY_TRIALS}\n" for trial, day, event, loss in TINY_ROWS
    )
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("p6_tiny.csv", csv_body.encode("utf-8"), "text/csv")},
        data={
            "name": "P6 tiny brokerage table", "event_catalog_id": "SYNTH_CAT_V1", "num_trials": str(TINY_TRIALS), "currency": "USD",
            "trial_col": "trial_id", "event_col": "event_id", "loss_col": "loss_m", "day_col": "day_of_year",
            "region_peril_col": "region_peril_key", "loss_unit": "USD_M",
        },
    )
    assert res.status_code == 200, res.text
    sim_set_id = res.json()["simSetId"]
    # Ground-up mean by hand: (30 + 15 + 40 + 12 + 150) / 8
    assert res.json()["expectedAnnualLoss"] == pytest.approx(247.0 / 8, abs=1e-6)

    created = client.post(
        "/api/contracts",
        json={
            "cedentName": "P6 Tiny Re", "programmeName": "P6 Tiny", "status": "QUOTED", "writtenLine": 0.5, "signedLine": 0.5,
            "brokeragePct": 0.10, "simSetId": sim_set_id, "regionPerils": ["US-FL-WS"], "perils": ["WS"],
            "upliftSet": {"upliftSetId": "p6-none", "name": "No uplift", "rules": []},
            "layers": [
                {"layerCode": "T1", "limit": 20.0, "attachment": 10.0, "depositPremium": 4.0, "reinstatements": 1.0, "ripRate": 1.0,
                 "writtenLine": 0.5, "signedLine": 0.5},
            ],
        },
    )
    assert created.status_code == 200, created.text
    pid = created.json()["programmeId"]
    try:
        want = _tiny_reference(20.0, 10.0, 4.0, 0.5, 0.10)
        # By hand: paid losses 20, 25, 2, 40 -> EL 87/8 x 50% = 5.4375; reinstated 20, 20, 2, 20 ->
        # RIP 4 x 62/20 / 8 x 50% = 0.775; profit 2.0 - 0.2 + 0.775 - 5.4375 = -2.8625.
        assert (want["el"], want["rip"], want["brokerage"], want["profit"]) == pytest.approx((5.4375, 0.775, 0.2, -2.8625))

        layer = _layers(pid)[0]
        assert layer["brokeragePct"] == 0.10 and layer["ourNetPremium"] == pytest.approx(1.8, abs=1e-6)
        pricing = _pricing_by_layer(_evaluate(pid))[layer["nodeId"]]
        assert pricing["expectedLoss"] == pytest.approx(want["el"], abs=TOL_6DP)
        assert pricing["expectedRip"] == pytest.approx(want["rip"], abs=TOL_6DP)
        assert pricing["brokerage"] == pytest.approx(want["brokerage"], abs=TOL_6DP)
        assert pricing["expectedProfit"] == pytest.approx(want["profit"], abs=TOL_6DP)
        dossier = client.get(f"/api/contracts/{pid}/dossier").json()
        assert dossier["pricingLink"]["programmeExpectedProfit"] == pytest.approx(want["profit"], abs=TOL_6DP)
        rollup = _slice(pid)
        assert rollup["brokerage"] == pytest.approx(want["brokerage"], abs=TOL_4DP)
        assert rollup["expectedProfit"] == pytest.approx(want["profit"], abs=TOL_4DP)
        row = rollup["layerAllocations"][0]
        assert row["brokerage"] == pytest.approx(0.2, abs=5e-5)
        assert row["premium"] - row["brokerage"] + row["expectedRip"] - row["el"] == pytest.approx(row["expectedProfit"], abs=TOL_4DP)
    finally:
        _drop(pid)
        client.delete(f"/api/sim-sets/{sim_set_id}")
