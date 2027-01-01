"""Brokerage, our line, and refused numbers (F-026, second round).

The loss table below has several rows per event. Every money figure is compared with plain
Python that works from those rows and the typed terms and never calls the code under test.
An occurrence is the rows that share (trial, event, day).
"""

from __future__ import annotations

import copy
import io
import json
import re
from types import SimpleNamespace

import numpy as np
import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.main import CONTRACT_STORE, app

client = TestClient(app)

# (trial, day, event, region-peril, loss $M). Most events hit two regions, so they have two rows.
ROWS = [
    (1, 240, 101, "US-FL-WS", 18.0),
    (1, 240, 101, "US-SE-WS", 12.0),
    (2, 241, 102, "US-FL-WS", 15.0),
    (2, 250, 103, "US-FL-WS", 8.0),
    (2, 250, 103, "US-SE-WS", 32.0),
    (3, 245, 104, "US-SE-WS", 12.0),
    (4, 242, 105, "US-FL-WS", 25.0),
    (4, 242, 105, "US-SE-WS", 25.0),
    (4, 251, 105, "US-FL-WS", 30.0),
    (4, 251, 105, "US-SE-WS", 20.0),
    (4, 255, 107, "US-FL-WS", 50.0),
]
TRIALS = 8
CONTRACT_RATE = 0.12
# limit, attachment, 100% premium, signed line, own brokerage rate
A = {"limit": 20.0, "attachment": 10.0, "premium": 5.0, "line": 0.30, "rate": 0.04}
B = {"limit": 20.0, "attachment": 30.0, "premium": 4.0, "line": 0.20, "rate": None}
WRITTEN = 0.50
PRINTED = 1.5e-4  # figures printed at 4 decimals


def ref_loss(limit: float, attachment: float, premium: float) -> tuple[float, float]:
    """(expected loss, expected RIP) at 100% for an occurrence layer with one reinstatement at 100%."""
    events: dict[tuple[int, int, int], float] = {}
    for trial, day, event, _region, loss in ROWS:
        events[(trial, event, day)] = events.get((trial, event, day), 0.0) + loss
    used: dict[int, float] = {}
    for (trial, _event, _day), loss in events.items():
        used[trial] = used.get(trial, 0.0) + min(max(loss - attachment, 0.0), limit)
    el = sum(min(u, 2 * limit) for u in used.values()) / TRIALS
    rip = sum(premium * min(u, limit) / limit for u in used.values()) / TRIALS
    return el, rip


def ref_money(terms: dict, line: float, contract_rate: float = CONTRACT_RATE) -> dict:
    el, rip = ref_loss(terms["limit"], terms["attachment"], terms["premium"])
    rate = contract_rate if terms["rate"] is None else terms["rate"]
    premium = terms["premium"] * line
    return {
        "premium": premium,
        "brokerage": premium * rate,
        "el": el * line,
        "rip": rip * line,
        "profit": premium * (1 - rate) + rip * line - el * line,
    }


def total(rows: list[dict]) -> dict:
    return {k: sum(r[k] for r in rows) for k in rows[0]}


@pytest.fixture(scope="module")
def table():
    body = "trial_id,event_id,day_of_year,region_peril_key,loss_m,num_trials\n" + "".join(
        f"{t},{e},{d},{rp},{loss},{TRIALS}\n" for t, d, e, rp, loss in ROWS
    )
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("m6.csv", body.encode(), "text/csv")},
        data={
            "name": "M6 table", "event_catalog_id": "SYNTH_CAT_V1", "num_trials": str(TRIALS), "currency": "USD",
            "trial_col": "trial_id", "event_col": "event_id", "loss_col": "loss_m", "day_col": "day_of_year",
            "region_peril_col": "region_peril_key", "loss_unit": "USD_M",
        },
    )
    assert res.status_code == 200, res.text
    yield res.json()["simSetId"]
    client.delete(f"/api/sim-sets/{res.json()['simSetId']}")


def _spec(code: str, t: dict, **extra) -> dict:
    out = {
        "layerCode": code, "name": f"M6 {code}", "limit": t["limit"], "attachment": t["attachment"],
        "depositPremium": t["premium"], "reinstatements": 1.0, "ripRate": 1.0, "writtenLine": WRITTEN, "signedLine": t["line"],
    }
    if t["rate"] is not None:
        out["brokeragePct"] = t["rate"]
    return {**out, **extra}


def _create(sim_set: str, *, name="M6", status="QUOTED", layers=None, **extra) -> dict:
    body = {
        "cedentName": "M6 Re", "programmeName": name, "status": status, "writtenLine": WRITTEN, "signedLine": 0.35,
        "simSetId": sim_set, "regionPerils": ["US-FL-WS", "US-SE-WS"], "perils": ["WS"],
        "upliftSet": {"upliftSetId": "m6-none", "name": "No uplift", "rules": []},
        "layers": layers if layers is not None else [_spec("A", A), _spec("B", B)],
        **extra,
    }
    res = client.post("/api/contracts", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _drop(pid: str) -> None:
    client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})


@pytest.fixture()
def deal(table):
    created = _create(table, brokeragePct=CONTRACT_RATE)
    yield created["programmeId"]
    _drop(created["programmeId"])


def _version(pid: str) -> int:
    return int(CONTRACT_STORE.get_contract(pid).version)


def _contract(pid: str) -> dict:
    return next(c for c in client.get("/api/contracts").json() if c["programmeId"] == pid)


def _layers(pid: str) -> list[dict]:
    res = client.get(f"/api/contracts/{pid}/layers")
    assert res.status_code == 200, res.text
    return res.json()


def _put(pid: str, **patch):
    return client.put(f"/api/contracts/{pid}", json={**patch, "expectedVersion": _version(pid)})


def _graph(pid: str) -> dict:
    return client.get(f"/api/programmes/{pid}").json()["graph"]


def _save_graph(pid: str, graph: dict):
    return client.put(f"/api/programmes/{pid}/graph", params={"expectedVersion": _version(pid)}, json=graph)


def _pricing(pid: str) -> dict[str, dict]:
    res = client.post(f"/api/programmes/{pid}/evaluate")
    assert res.status_code == 200, res.text
    return {n["pricing"]["layerNodeId"]: n["pricing"] for n in res.json()["views"]["ADJUSTED"] if n.get("pricing")}


def _slice(pid: str) -> dict:
    res = client.post(
        "/api/portfolio/rollup/slice",
        json={"portfolioName": "m6", "programmeIds": [pid], "view": "ADJUSTED", "totalCapital": 100.0},
    )
    assert res.status_code == 200, res.text
    return res.json()


# ── a layer with no line of its own ──────────────────────────────────────────


def _add_unlined_layer(pid: str, terms: dict) -> str:
    graph = _graph(pid)
    source = next(n for n in graph["nodes"] if n["nodeType"] == "LOSS_SOURCE")
    graph["nodes"] += [
        {
            "nodeId": "m6-blank", "nodeType": "OCC_XL", "label": "Blank line", "position": {"x": 1, "y": 1},
            "params": {
                "occLimit": terms["limit"], "occAttachment": terms["attachment"], "depositPremium": terms["premium"],
                "reinstatements": 1, "reinstatementRatePct": 100, "ripRate": 1.0, "layerCode": "C",
            },
        },
        {
            "nodeId": "m6-blank-px", "nodeType": "PRICING_OUTPUT", "label": "Price C", "position": {"x": 2, "y": 1},
            "params": {"contractId": pid, "layerNodeId": "m6-blank"},
        },
    ]
    first_layer = next(n["nodeId"] for n in graph["nodes"] if n["nodeType"] == "OCC_XL" and n["nodeId"] != "m6-blank")
    feed = next(e for e in graph["edges"] if e["target"] == first_layer)
    graph["edges"] += [
        {**feed, "edgeId": "m6-e1", "source": feed["source"] or source["nodeId"], "target": "m6-blank"},
        {**feed, "edgeId": "m6-e2", "source": "m6-blank", "target": "m6-blank-px"},
    ]
    res = _save_graph(pid, graph)
    assert res.status_code == 200, res.text
    return "m6-blank"


def test_blank_layer_keeps_the_typed_line_and_applies_it_once(deal):
    blank = {"limit": 10.0, "attachment": 20.0, "premium": 2.0, "line": None, "rate": None}
    node_id = _add_unlined_layer(deal, blank)
    typed = 0.35  # the contract line as typed; the layers average 25%
    want = ref_money(blank, typed)
    everything = total([ref_money(A, 0.30), ref_money(B, 0.20), want])

    def check():
        row = next(l for l in _layers(deal) if l["nodeId"] == node_id)
        assert row["signedLine"] == pytest.approx(typed, abs=1e-9)
        assert row["ourPremium"] == pytest.approx(want["premium"], abs=1e-6)
        price = _pricing(deal)[node_id]
        assert price["expectedLoss"] == pytest.approx(want["el"], abs=1e-5)
        assert price["expectedRip"] == pytest.approx(want["rip"], abs=1e-5)
        assert price["brokerage"] == pytest.approx(want["brokerage"], abs=1e-5)
        assert price["expectedProfit"] == pytest.approx(want["profit"], abs=1e-5)

    check()
    for _ in range(3):  # saving the same graph again moves nothing
        assert _save_graph(deal, _graph(deal)).status_code == 200
    check()
    rollup = _slice(deal)
    assert rollup["expectedLoss"] == pytest.approx(everything["el"], abs=3 * PRINTED)
    assert rollup["expectedProfit"] == pytest.approx(everything["profit"], abs=3 * PRINTED)
    dossier = client.get(f"/api/contracts/{deal}/dossier").json()
    assert dossier["pricingLink"]["programmeExpectedProfit"] == pytest.approx(everything["profit"], abs=3 * PRINTED)

    # Another layer's line does not move this one.
    first = _layers(deal)[0]["nodeId"]
    res = client.put(f"/api/contracts/{deal}/layers", json={"layers": [{"nodeId": first, "signedLine": 0.5}], "expectedVersion": _version(deal)})
    assert res.status_code == 200, res.text
    check()
    assert _contract(deal)["contractSignedLine"] == typed

    # Typing a new contract line does.
    assert _put(deal, contractSignedLine=0.4).status_code == 200
    row = next(l for l in _layers(deal) if l["nodeId"] == node_id)
    assert row["signedLine"] == 0.4 and row["ourPremium"] == pytest.approx(0.8, abs=1e-6)


# ── what brokeragePct means on an update ─────────────────────────────────────


def test_shown_rate_sent_back_never_moves_the_typed_rate(deal):
    shown = (5.0 * 0.04 + 4.0 * 0.12) / 9.0
    assert _contract(deal)["brokeragePct"] == pytest.approx(shown, abs=1e-6)
    assert _put(deal, brokeragePct=_contract(deal)["brokeragePct"]).status_code == 200  # exact echo: nothing changes
    for rounded in (round(shown, 4), round(shown, 3), round(shown, 2), shown + 2e-6):
        res = _put(deal, brokeragePct=rounded)
        assert res.status_code == 422, (rounded, res.text)
        assert "contractBrokeragePct" in res.text
    assert _contract(deal)["contractBrokeragePct"] == CONTRACT_RATE
    assert _put(deal, contractBrokeragePct=round(shown, 4)).status_code == 200  # the one true field takes it
    assert _contract(deal)["contractBrokeragePct"] == round(shown, 4)
    assert _put(deal, brokeragePct=0.2).status_code == 200  # nowhere near the average: clearly a typed rate
    assert _contract(deal)["contractBrokeragePct"] == 0.2


def test_a_hedge_refuses_a_rate_instead_of_dropping_it(table):
    pid = _create(table, name="M6 hedge", direction="EXTERNAL_RETRO", brokeragePct=CONTRACT_RATE)["programmeId"]
    try:
        assert _put(pid, brokeragePct=0.0).status_code == 422
        assert _put(pid, brokeragePct=0.0, direction="ASSUMED", isHedge=False).status_code == 422
        layer = _layers(pid)[1]["nodeId"]
        res = client.put(f"/api/contracts/{pid}/layers", json={"layers": [{"nodeId": layer, "brokeragePct": 0.3}], "expectedVersion": _version(pid)})
        assert res.status_code == 422, res.text
        assert _put(pid, contractBrokeragePct=0.0, direction="ASSUMED", isHedge=False).status_code == 200
        assert _contract(pid)["contractBrokeragePct"] == 0.0
        assert [l["brokeragePct"] for l in _layers(pid)] == [0.04, 0.0]
    finally:
        _drop(pid)


def test_rate_nobody_typed_comes_from_the_layers_once(table):
    five = [_spec("A", {**A, "rate": 0.05}), _spec("B", {**B, "rate": 0.05})]
    cases = [
        (five, {}, 0.05),
        ([_spec("A", {**A, "rate": 0.05}), _spec("B", {**B, "rate": 0.10})], {}, (5 * 0.05 + 4 * 0.10) / 9),
        (five, {"contractBrokeragePct": 0.11}, 0.11),
        ([_spec("A", {**A, "rate": None}), _spec("B", B)], {}, 0.10),  # no layer carries one: the default
    ]
    for layers, extra, want in cases:
        pid = _create(table, name="M6 derive", layers=layers, **extra)["programmeId"]
        try:
            assert _contract(pid)["contractBrokeragePct"] == pytest.approx(want, abs=1e-6)
            first = _layers(pid)[0]["nodeId"]
            res = client.put(f"/api/contracts/{pid}/layers", json={"layers": [{"nodeId": first, "brokeragePct": 0.5}], "expectedVersion": _version(pid)})
            assert res.status_code == 200, res.text
            assert _contract(pid)["contractBrokeragePct"] == pytest.approx(want, abs=1e-6)
        finally:
            _drop(pid)


# ── a quoted deal shows one set of figures ───────────────────────────────────


def test_quoted_deal_shows_the_same_money_on_every_surface(deal):
    from app.services.deal_analytics_cache import clear_deal_analytics_cache

    clear_deal_analytics_cache()
    rows = [ref_money(A, 0.30), ref_money(B, 0.20)]
    want = total(rows)
    # By hand: 5 x 30% + 4 x 20% = 2.3; 1.5 x 4% + 0.8 x 12% = 0.156. At the written line it would be 4.5 and 0.34.
    assert (want["premium"], want["brokerage"]) == pytest.approx((2.3, 0.156))

    price = _pricing(deal)
    assert sum(p["expectedProfit"] for p in price.values()) == pytest.approx(want["profit"], abs=1e-5)
    dossier = client.get(f"/api/contracts/{deal}/dossier").json()
    assert dossier["pricingLink"]["programmeExpectedProfit"] == pytest.approx(want["profit"], abs=PRINTED)
    rollup = _slice(deal)
    assert (rollup["brokerage"], rollup["expectedProfit"]) == pytest.approx((want["brokerage"], want["profit"]), abs=PRINTED)

    opt = client.get("/api/optimizer/layers", params={"includedStatuses": ["QUOTED"]}).json()
    mine = [r for r in opt if r["programmeId"] == deal]
    assert [r["currentShare"] for r in mine] == pytest.approx([0.30, 0.20])
    assert sum(r["premium1xM"] * r["currentShare"] for r in mine) == pytest.approx(want["premium"], abs=PRINTED)

    res = client.get(f"/api/programmes/{deal}/deal-analytics")
    assert res.status_code == 200, res.text
    line = res.json()["views"]["ADJUSTED"]["programmeLine"]
    got = [line[k] for k in ("premium", "brokerage", "expectedLoss", "expectedRip", "expectedProfit")]
    assert got == pytest.approx([want[k] for k in ("premium", "brokerage", "el", "rip", "profit")], abs=PRINTED)

    html = client.get(f"/api/exports/programme-tearsheet/{deal}").text
    assert "Brok $0.16m" in html and "Brok $0.34m" not in html
    shown = re.search(r"Expected Profit \(At Line\)</div>\s*<div class=\"kpi-val\">(-?)\$(-?[0-9.]+)m", html)
    assert shown and float(shown[1] + shown[2]) == pytest.approx(want["profit"], abs=0.006)

    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/exports/programme-tearsheet/{deal}/excel").content))
    sheet = wb["Layer Structure"]
    header = next(r for r in sheet.iter_rows() if "Our Share" in [c.value for c in r])
    col = {c.value: c.column for c in header if c.value}
    shares = [sheet.cell(header[0].row + i, col["Our Share"]).value for i in (1, 2)]
    assert shares == pytest.approx([0.30, 0.20])

    def cell(ref):
        raw = ref.value
        link = re.fullmatch(r"='([^']+)'!([A-Z]+\d+)", raw) if isinstance(raw, str) else None
        return wb[link[1]][link[2]].value if link else raw

    summary = {r[0].value: cell(r[2]) for r in wb["Executive Summary"].iter_rows(max_col=3) if r[0].value}
    assert summary["Deposit Premium"] == pytest.approx(2.3, abs=PRINTED)
    assert summary["Less: Brokerage"] == pytest.approx(0.156, abs=PRINTED)


# ── numbers that are refused ─────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [0.9000001, 5.0, -0.01, "abc", True, [], {}])
def test_bad_layer_rate_in_a_graph_is_refused_everywhere(deal, bad):
    graph = _graph(deal)
    next(n for n in graph["nodes"] if n["nodeType"] == "OCC_XL")["params"]["brokeragePct"] = bad
    before = _version(deal)
    assert _save_graph(deal, graph).status_code == 422
    assert client.post(f"/api/programmes/{deal}/evaluate", json={"graph": graph}).status_code == 422
    assert client.post("/api/v1/calculate/dag", json={"graph": graph, "simSetId": CONTRACT_STORE.get_contract(deal).sim_set_id}).status_code == 422
    assert _version(deal) == before


def test_an_older_stored_rate_can_be_saved_back_unchanged(deal):
    from app.db.database import get_session
    from app.db.models import ContractRecord

    with get_session() as db:
        rec = db.query(ContractRecord).filter(ContractRecord.programme_id == deal).one()
        stored = json.loads(rec.graph_json)
        next(n for n in stored["nodes"] if (n.get("node_type") or n.get("nodeType")) == "OCC_XL")["params"]["brokeragePct"] = 1.5
        rec.graph_json = json.dumps(stored)
        db.commit()
    graph = _graph(deal)
    assert _save_graph(deal, graph).status_code == 200
    worse = copy.deepcopy(graph)
    next(n for n in worse["nodes"] if n["nodeType"] == "OCC_XL")["params"]["brokeragePct"] = 1.6
    assert _save_graph(deal, worse).status_code == 422


@pytest.mark.parametrize("raw", ["NaN", "1e400", "-Infinity", "1" + "0" * 400])
def test_numbers_json_cannot_carry_give_422(deal, raw):
    base = {"cedentName": "M6", "programmeName": "x", "status": "QUOTED", "regionPerils": ["US-FL-WS"], "perils": ["WS"]}
    v = _version(deal)
    calls = [
        ("POST", "/api/contracts", json.dumps({**base, "brokeragePct": "@"})),
        ("POST", "/api/contracts", json.dumps({**base, "layers": [_spec("A", A, brokeragePct="@")]})),
        ("PUT", f"/api/contracts/{deal}", json.dumps({"contractBrokeragePct": "@", "expectedVersion": v})),
        ("PUT", f"/api/contracts/{deal}", json.dumps({"brokeragePct": "@", "expectedVersion": v})),
        ("PUT", f"/api/contracts/{deal}", json.dumps({"signedLine": "@", "expectedVersion": v})),
        ("POST", f"/api/contracts/{deal}/layers?expectedVersion={v}", json.dumps({"limit": 10, "attachment": 200, "brokeragePct": "@"})),
        ("PUT", "/api/settings/fund-assumptions", json.dumps({"collateralYieldPct": "@"})),
    ]
    safe = TestClient(app, raise_server_exceptions=False)
    for method, url, body in calls:
        res = safe.request(method, url, content=body.replace('"@"', raw), headers={"content-type": "application/json"})
        assert res.status_code == 422, (method, url, res.status_code, res.text[:200])
        json.loads(res.text, parse_constant=lambda c: pytest.fail(f"{c} in the answer"))
    assert _version(deal) == v


# ── retro rows: trial order is enough ────────────────────────────────────────


def _ref_recovery(rows: list[tuple[int, int, int, float]], limit: float, attachment: float) -> float:
    """Mean yearly recovery, one reinstatement, occurrences found by (trial, event, day)."""
    events: dict[tuple[int, int, int], float] = {}
    for t, e, d, loss in rows:
        events[(t, e, d)] = events.get((t, e, d), 0.0) + loss
    used: dict[int, float] = {}
    for (t, _e, _d), loss in events.items():
        used[t] = used.get(t, 0.0) + min(max(loss - attachment, 0.0), limit)
    return sum(min(u, 2 * limit) for u in used.values()) / 50


def test_retro_rows_sorted_by_trial_alone_give_the_brute_force_recovery():
    from app.engine.deal_analytics import _cover_params, _recovery_mean, _RetroCover, _subject_rows

    rng = np.random.default_rng(6)
    parts = []
    for _ in range(3):
        n = 400
        t = np.sort(rng.integers(1, 51, n)).astype(np.uint32)
        parts.append((rng.uniform(1, 40, n), t, rng.integers(1, 9, n).astype(np.uint64), np.zeros(n, np.int32), rng.integers(1, 6, n).astype(np.uint16)))
    yelt = SimpleNamespace(trial_ids=parts[0][1], event_ids=parts[0][2], day_of_year=parts[0][4], rp_ids=parts[0][3])
    loss, trial, event, day = _subject_rows(parts[0][0], parts[1:], yelt, None)
    assert np.all(np.diff(trial.astype(np.int64)) >= 0)
    rows = [(int(t), int(e), int(d), float(x)) for p in parts for x, t, e, d in zip(p[0], p[1], p[2], p[4])]
    got = sorted((int(t), int(e), int(d), float(x)) for x, t, e, d in zip(loss, trial, event, day))
    assert got == sorted(rows)

    yelt.num_trials = 50
    for limit, attachment in ((30.0, 40.0), (100.0, 20.0)):
        node = SimpleNamespace(
            node_type="OCC_XL",
            params={"occLimit": limit, "occAttachment": attachment, "reinstatements": 1, "ripRate": 1.0, "depositPremium": 1.0},
        )
        kind, params = _cover_params(node, 1.0)
        cover = _RetroCover("l", "l", "p", "p", kind, params, None, None)
        got_mean = _recovery_mean(parts[0][0], cover, yelt, parts[1:])
        assert got_mean == pytest.approx(_ref_recovery(rows, limit, attachment), rel=1e-9)
