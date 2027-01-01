"""F-026: the line of an open deal is the signed one, else the estimated one, else the written one.

One order on every page. Expected money is the layer's 100% loss and premium times the line, and
the 100% loss is read from a bound twin of the deal, whose line is never in doubt.
"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from app.main import CONTRACT_STORE, app
from app.services.branching import apply_branch_overrides
from app.services.our_share import layer_share, state_layer_line

client = TestClient(app)
MADE: list[str] = []
LIMITS = {"A": (60.0, 40.0, 12.0), "B": (100.0, 100.0, 9.0)}


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _make(status: str, **lines) -> str:
    layers = [
        {"layerCode": c, "name": c, "limit": lim, "attachment": att, "depositPremium": prem, "reinstatements": 1.0, "ripRate": 1.0}
        for c, (lim, att, prem) in LIMITS.items()
    ]
    res = client.post("/api/contracts", json={
        "cedentName": "Order Re", "programmeName": "Line order", "status": status, "currency": "USD", "brokeragePct": 0.1,
        "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": "sim-synth-cat-v1-100k", "layers": layers, **lines,
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return MADE[-1]


@pytest.fixture(scope="module")
def full_loss() -> float:
    """The deal's expected loss at 100%."""
    pid = _make("BOUND", writtenLine=1.0, signedLine=1.0)
    return sum(r["expectedLoss"] for r in client.get(f"/api/contracts/{pid}/layers").json())


@pytest.mark.parametrize(
    "deal_estimate, own, want",
    [
        (0.2, {}, (0.2, "ESTIMATED_SIGNED")),
        (0.2, {"estimatedSignedLine": 0.15}, (0.15, "ESTIMATED_SIGNED")),
        (None, {}, (0.5, "WRITTEN")),
        (None, {"writtenLine": None}, (0.0, "SIGNED")),  # no written line of its own either
        (0.2, {"placedShare": 0.0}, (0.0, "SIGNED")),  # explicit 0% signed stays 0%
    ],
)
def test_an_unsigned_layer_of_a_partly_signed_deal(deal_estimate, own, want):
    deal = NS(status="QUOTED", signed_line=0.25, estimated_signed_line=deal_estimate, written_line=0.5, graph=NS(nodes=[], edges=[]))
    node = NS(node_id="L", node_type="OCC_XL", params={"placedShare": None, "writtenLine": 0.5, **own})
    assert layer_share(deal, node)[:2] == want


# signed (None = TBD, 0.0 = explicit 0%), estimated, written -> the line in use on an open deal
ORDER = [
    (0.3, 0.2, 0.5, 0.3, "SIGNED"),
    (0.3, None, 0.5, 0.3, "SIGNED"),
    (0.0, 0.2, 0.5, 0.0, "SIGNED"),
    (0.0, None, 0.5, 0.0, "SIGNED"),
    (None, 0.2, 0.5, 0.2, "ESTIMATED_SIGNED"),
    (None, 0.0, 0.5, 0.0, "ESTIMATED_SIGNED"),
    (None, None, 0.5, 0.5, "WRITTEN"),
]


@pytest.mark.parametrize("on_layer", [True, False])
@pytest.mark.parametrize("signed, estimated, written, line, basis", ORDER)
def test_the_order_on_an_open_deal_and_only_signed_once_bound(on_layer, signed, estimated, written, line, basis):
    own = {"placedShare": signed, "estimatedSignedLine": estimated, "writtenLine": written} if on_layer else {}
    deal = NS(
        status="QUOTED",
        signed_line=0.0 if (on_layer or signed is None) else signed,
        contract_signed_line_set=(False if (on_layer or signed is None) else True),
        written_line=0.9 if on_layer else written,
        estimated_signed_line=None if on_layer else estimated,
        graph=NS(nodes=[], edges=[]),
    )
    node = NS(node_id="L", node_type="OCC_XL", params=own)
    assert layer_share(deal, node)[:2] == (line, basis)
    for status in ("BOUND", "BOUND_FOR_OPS", "PLANNED"):
        deal.status = status
        assert layer_share(deal, node)[:2] == (0.0 if signed is None else signed, "SIGNED")


@pytest.mark.parametrize("signed, estimated, written, line, basis", ORDER)
def test_every_page_uses_that_line(full_loss, signed, estimated, written, line, basis):
    name = f"Order {signed} {estimated} {written}"
    pid = _make("QUOTED", programmeName=name, signedLine=signed, estimatedSignedLine=estimated, writtenLine=written)
    loss, premium = full_loss * line, 21.0 * line
    rows = client.get(f"/api/contracts/{pid}/layers").json()
    assert {r["ourShare"] for r in rows} == {line}
    seen = {
        "layers": (sum(r["expectedLoss"] for r in rows), sum(r["ourPremium"] for r in rows)),
    }
    run = client.post(f"/api/programmes/{pid}/evaluate").json()["views"]["ADJUSTED"]
    blocks = [n["pricing"] for n in run if n.get("pricing")]
    seen["canvas price"] = (sum(b["expectedLoss"] for b in blocks), sum(b["ourPremium"] for b in blocks))
    layer_nodes = {r["nodeId"] for r in rows}
    seen["canvas layers"] = (sum(n["el"] for n in run if n["nodeId"] in layer_nodes), premium)
    body = client.get(f"/api/programmes/{pid}/deal-analytics").json()
    assert body["lineBasis"] == basis
    row = body["views"]["ADJUSTED"]["programmeLine"]
    seen["analytics"] = (row["expectedLoss"], row["premium"])
    dossier = client.get(f"/api/contracts/{pid}/dossier").json()["pricingLink"]
    seen["dossier"] = (dossier["programmeExpectedLoss"], premium)
    found = client.get("/api/optimizer/candidates", params={"includedStatuses": "QUOTED", "search": name}).json()
    assert [x["programmeId"] for x in found["layers"]] == [pid, pid]
    assert [x["currentShare"] for x in found["layers"]] == pytest.approx([line, line])
    for page, got in seen.items():
        assert got == pytest.approx((loss, premium), abs=2e-3), page


def test_a_branch_sets_the_line_of_an_open_deal_also_to_zero():
    pid = _make("QUOTED", signedLine=None, estimatedSignedLine=0.2, writtenLine=0.5)
    deal = CONTRACT_STORE.get_contract(pid)
    for line in (0.35, 0.0):
        moved = apply_branch_overrides([deal], NS(excluded_programme_ids=[], signed_line_overrides={pid: line}, sim_set_overrides={}))[0]
        shares = [layer_share(moved, n)[0] for n in moved.graph.nodes if n.node_type.value == "OCC_XL"]
        assert shares == [line, line] and layer_share(moved)[0] == line
    assert layer_share(deal)[0] == 0.2


def test_the_tail_view_keeps_a_solved_line_of_zero():
    pid = _make("QUOTED", signedLine=None, estimatedSignedLine=0.2, writtenLine=0.5)
    ids = [r["nodeId"] for r in client.get(f"/api/contracts/{pid}/layers").json()]

    def loss(*shares: float) -> float:
        res = client.post("/api/optimizer/tail-view", json={
            "view": "ADJUSTED", "includeInForceHedges": False,
            "layers": [{"programmeId": pid, "layerId": i, "share": s} for i, s in zip(ids, shares)],
        })
        assert res.status_code == 200, res.text
        return max(p["aep"] for p in res.json()["epCurve"])

    first, both = loss(0.4, 0.0), loss(0.4, 0.4)
    assert 0.0 < first < both
    assert loss(0.0, 0.0) == 0.0


def test_each_tranche_of_an_open_tower_has_its_own_line():
    from app.engine.pricing_link import book_participation
    from app.engine.slice_runner import _applied_shares
    from app.models.enums import NodeType

    tower = NS(node_id="T", label="T", node_type=NodeType.CASCADING_TOWER, params={"estimatedSignedLine": 0.2, "layers": [
        {"occLimit": 10.0, "occAttachment": 0.0, "depositPremium": 2.0, "placedShare": 0.4},
        {"occLimit": 30.0, "occAttachment": 10.0, "depositPremium": 3.0, "placedShare": None},
    ]})
    deal = NS(status="QUOTED", signed_line=0.0, contract_signed_line_set=False, estimated_signed_line=None, written_line=0.5, graph=NS(nodes=[tower], edges=[]))
    assert _applied_shares(tower, deal) == [0.4, 0.2]
    share, _, premium, _, limit = book_participation(tower, deal)
    assert (share, premium, limit) == pytest.approx((0.25, 1.4, 10.0))
    state_layer_line(tower, 0.0)
    assert _applied_shares(tower, deal) == [0.0, 0.0]


def test_a_deal_with_every_layer_at_zero_is_not_signed_whatever_the_contract_line_says():
    """Explicit 0% signed line holds 0%; clearing every layer to None unsigns and falls back to written."""
    pid = _make("QUOTED", signedLine=0.35, writtenLine=0.5)
    ids = [r["nodeId"] for r in client.get(f"/api/contracts/{pid}/layers").json()]
    version = client.get(f"/api/contracts/{pid}/dossier").json()["contract"]["version"]
    res_zero = client.put(f"/api/contracts/{pid}/layers", json={"expectedVersion": version, "layers": [{"nodeId": i, "signedLine": 0.0} for i in ids]})
    assert res_zero.status_code == 200, res_zero.text
    rows_zero = client.get(f"/api/contracts/{pid}/layers").json()
    assert [r["ourShare"] for r in rows_zero] == [0.0, 0.0]

    version = client.get(f"/api/contracts/{pid}/dossier").json()["contract"]["version"]
    res = client.put(f"/api/contracts/{pid}/layers", json={"expectedVersion": version, "layers": [{"nodeId": i, "signedLine": None} for i in ids]})
    assert res.status_code == 200, res.text
    rows = client.get(f"/api/contracts/{pid}/layers").json()
    line = client.get(f"/api/programmes/{pid}/deal-analytics").json()["views"]["ADJUSTED"]["programmeLine"]
    written = [(r["writtenLine"], r["ourShare"]) for r in rows]
    assert all(w == s > 0.0 for w, s in written)
    assert sum(r["ourPremium"] for r in rows) == pytest.approx(line["premium"], abs=2e-3)
    assert sum(r["expectedLoss"] for r in rows) == pytest.approx(line["expectedLoss"], abs=2e-3)


def test_a_signed_line_on_a_quoted_hedge_beats_its_estimate():
    from app.models.enums import ContractDirection, ProgrammeStatus
    from app.services.business_planning import build_variance_layers
    from tests.test_variance_bridge import _deal

    hedge = _deal(
        "hedge-signed", status=ProgrammeStatus.QUOTED, direction=ContractDirection.EXTERNAL_RETRO,
        placed=0.3, limit=25.0, premium=4.0, estimated=0.5,
    )
    layer = build_variance_layers(hedge, None)[0]
    assert (layer.current_share_pct, layer.our_limit_m, layer.our_premium_m) == (30.0, 7.5, -1.2)
