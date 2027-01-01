"""F-026: a line nobody stated is not a signed line.

On an open deal it is stored as 0 ("not signed yet") and the written line stays at 100%, so a
typed estimate counts and a deal with no estimate keeps its figures. A stated line stays.
"""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient

from app.main import CONTRACT_STORE, app
from app.models.intake import IntakeLayerDraft
from app.services.intake_parsers import _extract_layers_from_text, _parse_excel_bytes
from app.services.our_share import programme_our_amount

client = TestClient(app)
MADE: list[str] = []
LAYER = {"limit": 25.0, "attachment": 50.0, "depositPremium": 5.0}


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    yield
    for pid in MADE:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text


def _make(status: str = "SUBMISSION", **fields) -> dict:
    res = client.post("/api/contracts", json={
        "cedentName": "Default Line Re", "programmeName": "Line defaults", "status": status, **LAYER,
        "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": "sim-synth-cat-v1-100k", **fields,
    })
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    return res.json()


def _ours(body: dict) -> tuple[float | None, float | None]:
    amount = programme_our_amount(CONTRACT_STORE.get_contract(body["programmeId"]))
    return amount.our_limit, amount.our_premium


def _layer_params(body: dict) -> list[dict]:
    return [n["params"] for n in body["graph"]["nodes"] if n["nodeType"] == "OCC_XL"]


# What was sent, the share of an open deal, the share of a bound one.
SENT = [
    ({}, 1.0, 1.0),
    ({"estimatedSignedLine": 0.1}, 0.1, 1.0),
    ({"writtenLine": 0.4}, 0.4, 1.0),
    ({"estimatedSignedLine": 0.1, "signedLine": 1.0}, 1.0, 1.0),
    ({"estimatedSignedLine": 0.1, "signedLine": 0.3}, 0.3, 0.3),
]


@pytest.mark.parametrize("sent, open_share, bound_share", SENT)
@pytest.mark.parametrize("layers", [{}, {"layers": [LAYER]}, {"layers": [LAYER, LAYER]}])
def test_a_line_sent_for_the_deal(layers, sent, open_share, bound_share):
    count = len(layers.get("layers", [LAYER]))
    for status, share in (("SUBMISSION", open_share), ("QUOTED", open_share), ("BOUND", bound_share), ("PLANNED", bound_share)):
        body = _make(status, **layers, **sent)
        assert _ours(body) == pytest.approx((25.0 * count * share, 5.0 * count * share)), status
        # Collateral is our limit less our premium, on that same line.
        assert body["collateralRequired"] == pytest.approx(20.0 * count * share), status


def test_what_is_stored_when_no_line_is_sent():
    body = _make("SUBMISSION")
    assert (body["signedLine"], body["writtenLine"]) == (0.0, 1.0)
    assert (body["contractSignedLine"], body["contractWrittenLine"]) == (0.0, 1.0)
    assert [(p.get("placedShare"), p["writtenLine"]) for p in _layer_params(body)] == [(None, 1.0)]
    bound = _make("BOUND")
    assert (bound["signedLine"], bound["contractSignedLine"], _layer_params(bound)[0]["placedShare"]) == (1.0, 1.0, 1.0)


def test_a_line_stated_on_the_layer_stays():
    body = _make("SUBMISSION", layers=[{**LAYER, "signedLine": 1.0, "estimatedSignedLine": 0.1}])
    assert _ours(body)[1] == pytest.approx(5.0)
    body = _make("SUBMISSION", layers=[{**LAYER, "estimatedSignedLine": 0.1}])
    assert _ours(body)[1] == pytest.approx(0.5)


def test_a_deal_made_from_a_graph_takes_its_signed_line_from_the_layers():
    source = _make("QUOTED", layers=[LAYER])
    for own, signed, share in (({"placedShare": 0.3}, 0.3, 0.3), ({"placedShare": None}, 0.0, 0.1)):
        graph = json.loads(json.dumps(source["graph"]).replace(source["programmeId"], f"copy-{signed}"))
        new = {**graph, "nodes": [dict(n) for n in graph["nodes"] if n["nodeType"] != "PRICING_OUTPUT"]}
        new["edges"] = [e for e in graph["edges"] if not e["target"].startswith("px-")]
        for n in new["nodes"]:
            if n["nodeType"] == "OCC_XL":
                n["params"] = {k: v for k, v in {**n["params"], **own}.items() if v is not None}
        body = _make("QUOTED", graph=new, estimatedSignedLine=0.1)
        assert (body["signedLine"], body["contractSignedLine"]) == (signed, signed)
        assert _ours(body)[1] == pytest.approx(5.0 * share)


def test_collateral_keeps_the_line_in_use_after_an_edit():
    body = _make("SUBMISSION", estimatedSignedLine=0.1)
    pid = body["programmeId"]
    res = client.put(f"/api/contracts/{pid}", json={"limit": 45.0})
    assert res.status_code == 200, res.text
    assert CONTRACT_STORE.get_contract(pid).collateral_required == pytest.approx(4.0)
    layer = client.get(f"/api/contracts/{pid}/layers").json()[0]["nodeId"]
    res = client.put(f"/api/contracts/{pid}/layers", json={"layers": [{"nodeId": layer, "limit": 65.0}]})
    assert res.status_code == 200, res.text
    assert CONTRACT_STORE.get_contract(pid).collateral_required == pytest.approx(6.0)


TEXT = [
    ("L1: $25M xs $50M premium $5M", None, 1.0),
    ("L1: $25M xs $50M premium $5M written line 20%", None, 0.2),
    ("L1: $25M xs $50M premium $5M signed line 100%", 1.0, 1.0),
    ("L1: $25M xs $50M premium $5M line 12%", 0.12, 0.12),
]


@pytest.mark.parametrize("line, signed, written", TEXT)
def test_the_line_read_from_text(line, signed, written):
    (layer,) = _extract_layers_from_text(line)
    assert (layer.signed_line, layer.written_line) == (signed, written)


SHEET = [
    ([], [], None, 1.0),
    (["Line"], [None], None, 1.0),
    (["Line"], ["TBC"], None, 1.0),
    (["Line"], ["12%"], 0.12, 0.12),
    (["Signed Line"], ["100%"], 1.0, 1.0),
    (["Written Line"], ["20%"], None, 0.2),
    (["Signed Line", "Written Line"], [None, "20%"], None, 0.2),
    (["Signed Line", "Written Line"], ["10%", "20%"], 0.1, 0.2),
]


@pytest.mark.parametrize("heads, cells, signed, written", SHEET)
def test_the_line_read_from_a_sheet(heads, cells, signed, written):
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["Layer", "Limit", "Attachment", "Premium", *heads])
    book.active.append(["L1", "25m", "50m", "5m", *cells])
    buf = io.BytesIO()
    book.save(buf)
    (layer,) = _parse_excel_bytes(buf.getvalue(), filename="slip.xlsx").extracted.layers
    assert (layer.signed_line, layer.written_line) == (signed, written)
    assert ("line not stated" in layer.name) == (signed is None and written == 1.0)


def test_a_draft_layer_with_no_line_is_not_signed():
    layer = IntakeLayerDraft(limit=25.0, attachment=50.0)
    assert (layer.signed_line, layer.written_line) == (None, 1.0)


def _confirmed(text: str) -> dict:
    drop = client.post("/api/intake/drop-in", files={"file": ("slip.txt", text.encode(), "text/plain")})
    assert drop.status_code == 200, drop.text
    res = client.post(f"/api/intake/drafts/{drop.json()['draftId']}/confirm", json={"mode": "CREATE_NEW", "reviewedMatch": True})
    assert res.status_code == 200, res.text
    MADE.append(res.json()["contract"]["programmeId"])
    return res.json()["contract"]


@pytest.mark.parametrize("line, signed, share", [("", 0.0, 0.1), (" line 100%", 1.0, 1.0), (" line 12%", 0.12, 0.12)])
def test_a_deal_confirmed_from_a_file(line, signed, share):
    head = f"Cedent: File Line {signed} Re\nProgramme: File {signed} 2027\nInception: 2027-01-01\nRegion: US-FL-WS\n"
    body = _confirmed(f"{head}Layer 1: $25M xs $50M premium $5M{line}\n")
    assert body["contractSignedLine"] == signed
    assert _ours(body)[1] == pytest.approx(5.0 * (signed or 1.0))
    res = client.put(f"/api/contracts/{body['programmeId']}", json={"estimatedSignedLine": 0.1})
    assert res.status_code == 200, res.text
    assert _ours(body)[1] == pytest.approx(5.0 * share)


def test_a_file_with_no_layers_leaves_the_deal_unsigned():
    body = _confirmed("Cedent: Bare Line Re\nProgramme: Bare Line 2027\nInception: 2027-06-01\nRegion: US-FL-WS\nNo schedule.\n")
    assert (body["contractSignedLine"], body["contractWrittenLine"]) == (0.0, 1.0)
    pid = body["programmeId"]
    res = client.post(f"/api/contracts/{pid}/layers", json={"name": "Primary", **LAYER, "estimatedSignedLine": 0.1})
    assert res.status_code == 200, res.text
    assert _ours(body)[1] == pytest.approx(0.5)


def test_an_unstated_line_attached_to_a_bound_deal_is_as_before():
    pid = _make("BOUND", signedLine=0.5)["programmeId"]
    text = "Cedent: Default Line Re\nRegion: US-FL-WS\nLayer 2: $25M xs $75M premium $4M\n"
    drop = client.post("/api/intake/drop-in", data={"programme_id": pid}, files={"file": ("more.txt", text.encode(), "text/plain")})
    res = client.post(f"/api/intake/drafts/{drop.json()['draftId']}/confirm", json={"mode": "ATTACH_EXISTING"})
    assert res.status_code == 200, res.text
    assert [p["placedShare"] for p in _layer_params(res.json()["contract"])] == [0.5, 1.0]


@pytest.mark.parametrize("status, sent, line, share", [
    ("QUOTED", {"estimatedSignedLine": 0.1}, None, 0.1),
    ("QUOTED", {}, None, 1.0),
    ("QUOTED", {"signedLine": 0.3}, 0.3, 0.3),
    ("PLANNED", {"signedLine": 0.3}, 1.0, 1.0),
])
def test_a_blank_studio_layer_follows_the_deal(status, sent, line, share):
    body = _make(status, **sent)
    pid = body["programmeId"]
    blanks = [
        t for t in client.get("/api/graph-templates", params={"programmeId": pid}).json()
        if t["source"] == "BLANK" and "placedShare" in t["params"]
    ]
    assert len(blanks) == 6 and {t["params"]["placedShare"] for t in blanks} == {line}
    graph = body["graph"]
    params = next(t["params"] for t in blanks if t["nodeType"] == "OCC_XL")
    for n in graph["nodes"]:
        if n["nodeType"] == "OCC_XL":
            n["params"] = {**params, "layerCode": "L1", "occLimit": 25.0, "occAttachment": 50.0, "depositPremium": 5.0}
    res = client.put(f"/api/programmes/{pid}/graph", json=graph)
    assert res.status_code == 200, res.text
    assert _ours(body)[1] == pytest.approx(5.0 * share)


def test_a_suggested_quota_share_of_an_unsigned_deal_still_cedes():
    res = client.get("/api/graph-templates")
    assert {t["params"]["placedShare"] for t in res.json() if "placedShare" in t["params"]} == {1.0}
    from app.services.graph_templates import _fallback_layer_template

    for sent, cession in (({}, 1.0), ({"estimatedSignedLine": 0.1}, 0.1), ({"signedLine": 0.3}, 0.3)):
        deal = CONTRACT_STORE.get_contract(_make("QUOTED", structure="QUOTA_SHARE", **sent)["programmeId"])
        assert _fallback_layer_template(deal).params["cessionShare"] == cession


def test_the_renewal_of_an_unsigned_deal_keeps_the_written_line():
    for sent, want in (({}, (0.0, 1.0, 20.0)), ({"signedLine": 0.5}, (0.5, 0.5, 10.0))):
        pid = _make("QUOTED", **sent)["programmeId"]
        res = client.post(f"/api/contracts/{pid}/renew", json={})
        assert res.status_code == 200, res.text
        body = res.json()
        MADE.append(body["programmeId"])
        assert (body["signedLine"], body["writtenLine"], body["collateralRequired"]) == want


MIXED = [
    ([{"signedLine": 0.5}, {}], {}, [0.5, 1.0]),
    ([{"signedLine": 0.5}, {"writtenLine": 0.4}], {}, [0.5, 0.4]),
    ([{"signedLine": 0.5}, {"estimatedSignedLine": 0.1}], {}, [0.5, 0.1]),
    ([{"signedLine": 0.5}, {}], {"estimatedSignedLine": 0.1}, [0.5, 0.1]),
    ([{"signedLine": 0.5}, {"signedLine": None}], {}, [0.5, 1.0]),  # None = not signed yet (TBD)
    ([{"signedLine": 0.5}, {"signedLine": 0.0}], {}, [0.5, 0.0]),  # explicit 0% signed stays 0%
]


@pytest.mark.parametrize("own, sent, shares", MIXED)
def test_a_layer_with_no_line_beside_a_signed_one(own, sent, shares):
    pid = _make("QUOTED", layers=[{**LAYER, **lines} for lines in own], **sent)["programmeId"]
    assert [r["ourShare"] for r in client.get(f"/api/contracts/{pid}/layers").json()] == shares
    blanks = client.get("/api/graph-templates", params={"programmeId": pid}).json()
    assert all(
        (t["params"]["placedShare"] is None or t["params"]["placedShare"] > 0)
        for t in blanks
        if t["source"] == "BLANK" and "placedShare" in t["params"]
    )


def test_a_file_that_states_one_of_two_lines():
    body = _confirmed(
        "Cedent: Two Line Re\nProgramme: Two Line 2027\nInception: 2027-01-01\nRegion: US-FL-WS\n"
        "Layer 1: $25M xs $50M premium $5M\nLayer 2: $25M xs $75M premium $4M line 10%\n"
    )
    assert [(p.get("placedShare"), p["writtenLine"]) for p in _layer_params(body)] == [(None, 1.0), (0.1, 0.1)]


def test_a_layer_with_no_signed_line_cannot_be_bound():
    pid = _make("FIRM_ORDER", layers=[{**LAYER, "writtenLine": 0.4}, {**LAYER, "writtenLine": 0.4}])["programmeId"]
    first, second = client.get(f"/api/contracts/{pid}/layers").json()
    assert all("· not signed" in r["label"] for r in (first, second))
    reply = client.post(f"/api/programmes/{pid}/bind", json={"layerIds": [first["nodeId"]], "actorName": "A Binder"})
    assert reply.status_code == 422 and "signed line is 0%. Enter the signed line first." in reply.text

    edit = [{"nodeId": first["nodeId"], "signedLine": 0.3}]
    assert client.put(f"/api/contracts/{pid}/layers", json={"layers": edit}).status_code == 200
    rows = client.get(f"/api/contracts/{pid}/layers").json()
    assert [r["ourShare"] for r in rows] == [0.3, 0.4]  # signing one layer leaves the other on its written line
    preview = client.get(f"/api/programmes/{pid}/bind-preview").json()
    assert [r["canBind"] for r in preview] == [True, False]


def test_a_renewal_keeps_the_estimated_line():
    pid = _make("QUOTED", writtenLine=0.4, estimatedSignedLine=0.2)["programmeId"]
    before = client.get(f"/api/contracts/{pid}/layers").json()[0]
    res = client.post(f"/api/contracts/{pid}/renew", json={})
    assert res.status_code == 200, res.text
    MADE.append(res.json()["programmeId"])
    after = client.get(f"/api/contracts/{MADE[-1]}/layers").json()[0]
    assert res.json()["estimatedSignedLine"] == 0.2
    assert (after["ourShare"], after["ourPremium"]) == (before["ourShare"], before["ourPremium"])


@pytest.mark.parametrize("words, want", [
    ("written line 40% signed line 20%", (0.4, None, 0.2)),
    ("signed line 20% written line 40%", (0.4, None, 0.2)),
    ("estimated signed line 20%", (1.0, 0.2, None)),
    ("est. signed 20% written line 40%", (0.4, 0.2, None)),
    ("share 15%", (0.15, None, 0.15)),
    ("signed   line :  12.5 %", (0.125, None, 0.125)),
    ("estimated line 20%", (1.0, 0.2, None)),
    ("expected signed line 20%", (1.0, 0.2, None)),
    ("interest signed line 20%", (0.2, None, 0.2)),
    ("signed line 33.3333333333%", (0.3333, None, 0.3333)),
    ("written line 12.5000000000000000%", (0.125, None, None)),
    ("estimated signed line 33.33333333333333333333%", (1.0, 0.3333, None)),
    ("slip signed 100%, our line 10%", (0.1, None, 0.1)),  # the whole placement, then our line
    ("underwritten line 30%", (0.3, None, None)),
])
def test_each_line_named_in_a_slip_is_read_as_itself(words, want):
    body = _confirmed(
        "Cedent: Named Line Re\nProgramme: Named Line 2027\nInception: 2027-01-01\nRegion: US-FL-WS\n"
        f"Layer 1: $25M xs $50M premium $5M {words}\n"
    )
    (params,) = _layer_params(body)
    assert (params["writtenLine"], params.get("estimatedSignedLine"), params.get("placedShare")) == want


@pytest.mark.parametrize("words", ["est signed", "written", "signed line", "est signed line 1", "premium"])
def test_a_slip_full_of_spaces_or_digits_is_read_quickly(words):
    from time import process_time

    start = process_time()
    for filler in (" ", "9", ".9"):
        _extract_layers_from_text(f"Layer 1: $25M xs $50M premium $5M {words} {filler * 100_000}x")
    assert process_time() - start < 2.0
