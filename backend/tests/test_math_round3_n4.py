"""One deal, one set of figures on every surface, and no stale cached result (F-026, third round).

Every money figure is compared with plain numpy that works from the uploaded rows and the typed
terms and never calls the code under test. An occurrence is the rows that share
(trial, event, day).
"""

from __future__ import annotations

import io
import re
from types import SimpleNamespace

import numpy as np
import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.engine.slice_runner import clear_dag_cache
from app.main import CONTRACT_STORE, app

client = TestClient(app)

N = 1000
STATES = ["US-TX-WS", "US-LA-WS"]
A = {"limit": 50.0, "attachment": 60.0, "premium": 6.0, "rate": 0.04}
B = {"limit": 40.0, "attachment": 110.0, "premium": 3.0, "rate": None}
CONTRACT_RATE = 0.12
GBP = 1.27  # plan rate, US dollars for one pound


def ok(res):
    assert res.status_code == 200, (str(res.request.url), res.status_code, res.text[:600])
    return res.json()


def make_rows(seed: int, first_event: int, *, years: int = N) -> list[tuple[int, int, int, str, float]]:
    """Two states per storm, and about a third of the storms hit twice in the year."""
    rng = np.random.default_rng(seed)
    out, event = [], first_event
    for trial in range(1, years + 1):
        for _ in range(int(rng.poisson(1.2))):
            event += 1
            days = [int(rng.integers(1, 180))]
            if rng.random() < 0.35:
                days.append(int(rng.integers(181, 365)))
            for day in days:
                total, split = float(rng.gamma(1.2, 60.0)), float(rng.random())
                out += [(trial, event, day, key, round(total * s, 4)) for key, s in zip(STATES, (split, 1 - split))]
    return out


ROWS = make_rows(5, 1000)


def ref_layer(terms: dict, *, rate: float = 1.0, factor: dict[str, float] | None = None, cut: float = 1.0) -> tuple[float, float]:
    """(expected loss, expected RIP) at 100%: occurrence layer, one reinstatement at 100%.

    `rate` converts the rows first, `cut` scales the terms (a layer typed in another currency).
    Rule 2: occurrences group strictly on (trial, event) across regional days.
    """
    occ: dict[tuple[int, int], float] = {}
    for trial, event, _day, key, loss in ROWS:
        occ[(trial, event)] = occ.get((trial, event), 0.0) + loss * rate * (factor or {}).get(key, 1.0)
    limit, attachment, premium = (terms[k] * cut for k in ("limit", "attachment", "premium"))
    used = np.zeros(N + 1)
    for (trial, _event), loss in occ.items():
        used[trial] += min(max(loss - attachment, 0.0), limit)
    return float(np.minimum(used, 2 * limit).sum() / N), float((premium * np.minimum(used, limit) / limit).sum() / N)


def ref_money(terms: dict, line: float, *, rate: float | None = None, **kw) -> np.ndarray:
    """expected loss, premium, brokerage, RIP, profit at our line."""
    el, rip = ref_layer(terms, **kw)
    brokerage = (CONTRACT_RATE if terms["rate"] is None else terms["rate"]) if rate is None else rate
    premium = terms["premium"] * kw.get("cut", 1.0) * line
    return np.array([el * line, premium, premium * brokerage, rip * line, premium * (1 - brokerage) + (rip - el) * line])


@pytest.fixture(scope="module", autouse=True)
def small_book():
    """The demo book is set aside, so the book holds only the deals a test makes."""
    from sqlalchemy.orm import make_transient

    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.main import _sync_memory_aliases

    with get_session() as db:
        aside = db.query(ContractRecord).all()
        for rec in aside:
            db.delete(rec)
        db.commit()
    for rec in aside:
        make_transient(rec)
    _sync_memory_aliases()
    yield
    with get_session() as db:
        for rec in aside:
            db.merge(rec)
        db.commit()
    _sync_memory_aliases()
    assert len(client.get("/api/contracts").json()) == len(aside)


@pytest.fixture(scope="module")
def table():
    body = "trial_id,event_id,loss_m,day_of_year,region_peril_key\n" + "".join(
        f"{t},{e},{loss},{d},{key}\n" for t, e, d, key, loss in ROWS
    )
    res = client.post(
        "/api/sim-sets/ingest/yelt",
        files={"file": ("n4.csv", body.encode(), "text/csv")},
        data={
            "name": "N4 table", "event_catalog_id": "N4", "num_trials": str(N), "currency": "USD", "loss_col": "loss_m",
            "day_col": "day_of_year", "region_peril_col": "region_peril_key", "loss_unit": "USD_M",
        },
    )
    sim = ok(res)["simSetId"]
    yield sim
    client.delete(f"/api/sim-sets/{sim}")


@pytest.fixture()
def make(table):
    made: list[str] = []

    def _make(name="N4", *, status="QUOTED", line=0.35, layers=(("A", A), ("B", B)), own_line=None, rules=(), sim=None, **extra) -> str:
        specs = []
        for code, t in layers:
            spec = {
                "layerCode": code, "name": code, "limit": t["limit"], "attachment": t["attachment"],
                "depositPremium": t["premium"], "reinstatements": 1.0, "ripRate": 1.0,
            }
            if own_line is not None:
                spec["signedLine"] = own_line
            if t["rate"] is not None:
                spec["brokeragePct"] = t["rate"]
            specs.append(spec)
        body = {
            "cedentName": name, "programmeName": name, "status": status, "writtenLine": 0.5, "signedLine": line,
            "simSetId": sim or table, "regionPerils": STATES, "perils": ["WS"], "brokeragePct": CONTRACT_RATE,
            "upliftSet": {"upliftSetId": "n4", "name": "n4", "rules": list(rules)}, "layers": specs, **extra,
        }
        pid = ok(client.post("/api/contracts", json=body))["programmeId"]
        made.append(pid)
        if own_line is None:
            set_params(pid, placedShare=None, writtenLine=None, authorizedLine=None, estimatedSignedLine=None)
        return pid

    yield _make
    for pid in reversed(made):
        client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})


def version(pid: str) -> int:
    return int(CONTRACT_STORE.get_contract(pid).version)


def graph(pid: str) -> dict:
    return ok(client.get(f"/api/programmes/{pid}"))["graph"]


def save_graph(pid: str, g: dict) -> None:
    ok(client.put(f"/api/programmes/{pid}/graph", params={"expectedVersion": version(pid)}, json=g))


def set_params(pid: str, **params) -> None:
    """Set (or with None take off) params of every occurrence layer."""
    g = graph(pid)
    for node in g["nodes"]:
        if node["nodeType"] == "OCC_XL":
            for key, value in params.items():
                node["params"].pop(key, None)
                if value is not None:
                    node["params"][key] = value
    save_graph(pid, g)


def put(pid: str, **fields) -> None:
    ok(client.put(f"/api/contracts/{pid}", json={**fields, "expectedVersion": version(pid)}))


def evaluate(pid: str) -> dict:
    return ok(client.post(f"/api/programmes/{pid}/evaluate"))


def blocks(run: dict, view: str = "UNADJUSTED") -> list[dict]:
    return [n["pricing"] for n in run["views"][view] if n.get("pricing")]


def block_money(run: dict, view: str = "UNADJUSTED") -> np.ndarray:
    keys = ("expectedLoss", "ourPremium", "brokerage", "expectedRip", "expectedProfit")
    return np.array([[b[k] for k in keys] for b in blocks(run, view)]).sum(axis=0)


def figures(run: dict) -> list:
    return [
        [m[k] for k in ("nodeId", "view", "el", "sd", "maxOcc", "maxYear", "expectedRip")]
        + [(b or {}).get("expectedProfit") if (b := m.get("pricing")) else None, [p["tvar"] for p in m["epPoints"]]]
        for view in ("ADJUSTED", "UNADJUSTED")
        for m in run["views"][view]
    ]


def analytics(pid: str) -> dict:
    return ok(client.get(f"/api/programmes/{pid}/deal-analytics"))


def line_money(line: dict) -> np.ndarray:
    return np.array([line[k] for k in ("expectedLoss", "premium", "brokerage", "expectedRip", "expectedProfit")])


# ── cached node results ──────────────────────────────────────────────────────


def check_warm_is_cold(pid: str, want: np.ndarray | None, view: str = "UNADJUSTED") -> None:
    """The cached figures are the right ones, and asking again with nothing changed is a hit."""
    warm = evaluate(pid)
    if want is not None:
        assert block_money(warm, view) == pytest.approx(want, abs=2e-4)
    again = evaluate(pid)
    assert again["cacheHits"] > 0 and again["cacheMisses"] == 0
    clear_dag_cache()
    cold = evaluate(pid)
    assert cold["cacheMisses"] > 0
    assert figures(warm) == figures(again) == figures(cold)


def want_both(line: float, **kw) -> np.ndarray:
    return ref_money(A, line, **kw) + ref_money(B, line, **kw)


def test_every_contract_value_that_moves_a_layer_moves_its_cached_result(make):
    clear_dag_cache()
    pid = make()
    check_warm_is_cold(pid, want_both(0.35))
    for line in (0.6, 0.1):  # the contract's signed line
        put(pid, contractSignedLine=line)
        check_warm_is_cold(pid, want_both(line))
    put(pid, estimatedSignedLine=0.2)  # a signed line beats an estimate
    check_warm_is_cold(pid, want_both(0.1))
    put(pid, contractSignedLine=0.0)  # explicit 0% signed line stays 0% (Rule 1)
    check_warm_is_cold(pid, want_both(0.0))

    # An unsigned open deal (signedLine=None / TBD) follows estimatedSignedLine until status closes.
    open_pid = make("N4 open", line=None)
    for line in (0.2, 0.4):
        put(open_pid, estimatedSignedLine=line)
        check_warm_is_cold(open_pid, want_both(line))
    put(open_pid, contractBrokeragePct=0.2)
    want = ref_money(A, 0.4) + ref_money(B, 0.4, rate=0.2)
    check_warm_is_cold(open_pid, want)
    put(open_pid, status="AUTHORIZED")
    check_warm_is_cold(open_pid, want)
    put(open_pid, status="NTU")  # no longer a quote: the signed line of zero counts, not the estimate
    check_warm_is_cold(open_pid, want_both(0.0))
    put(open_pid, contractSignedLine=0.1)
    check_warm_is_cold(open_pid, ref_money(A, 0.1) + ref_money(B, 0.1, rate=0.2))
    rules = [{"regionPerilKey": "US-TX-WS", "flatSeverityFactor": 1.25}]
    ok(client.put(f"/api/programmes/{open_pid}/uplifts", params={"expectedVersion": version(open_pid)}, json=rules))
    up = {"factor": {"US-TX-WS": 1.25}}
    check_warm_is_cold(open_pid, ref_money(A, 0.1, **up) + ref_money(B, 0.1, rate=0.2, **up), "ADJUSTED")


def test_two_deals_with_one_graph_and_two_lines_do_not_share_a_result(make):
    """Same table, same layer terms, same node params. Only the contract line is different."""
    clear_dag_cache()
    first, second = make("N4 first", line=0.35), make("N4 second", line=0.2)
    for _ in range(2):
        assert block_money(evaluate(first)) == pytest.approx(want_both(0.35), abs=2e-4)
        assert block_money(evaluate(second)) == pytest.approx(want_both(0.2), abs=2e-4)


def test_blank_tower_tranche_follows_the_contract_line(make):
    clear_dag_cache()
    pid = make("N4 tower", layers=(("A", A),))
    g = graph(pid)
    layer = next(n for n in g["nodes"] if n["nodeType"] == "OCC_XL")
    layer["nodeType"] = "CASCADING_TOWER"
    layer["params"] = {
        "layerCode": "A",
        "layers": [
            {"occLimit": t["limit"], "occAttachment": t["attachment"], "depositPremium": t["premium"],
             "reinstatements": 1, "ripRate": 1.0, **share}
            for t, share in ((A, {}), (B, {"placedShare": 0.5}))
        ],
    }
    save_graph(pid, g)

    def el() -> float:
        return next(m["el"] for m in evaluate(pid)["views"]["UNADJUSTED"] if m["nodeType"] == "CASCADING_TOWER")

    for line in (0.35, 0.6):
        put(pid, contractSignedLine=line)
        warm = el()
        # the second tranche drops down when the first is used up, so the reference is a cold run
        clear_dag_cache()
        assert warm == el()
    put(pid, contractSignedLine=0.35)
    assert el() < warm


def test_a_cover_on_the_book_follows_a_change_of_line_or_status(make):
    clear_dag_cache()
    deal = make("N4 book deal", status="BOUND", line=0.35)
    hedge_graph = {
        "graphId": "n4-hedge", "name": "n4 hedge",
        "nodes": [
            {"nodeId": "pf", "nodeType": "PORTFOLIO_ROLLUP", "label": "book", "params": {"portfolioFilter": "ALL"}},
            {"nodeId": "xl", "nodeType": "OCC_XL", "label": "cover", "params": {
                "occLimit": 200.0, "occAttachment": 5.0, "placedShare": 1.0, "depositPremium": 4.0, "reinstatements": 1, "ripRate": 1.0}},
        ],
        "edges": [{"edgeId": "n4-1", "source": "pf", "target": "xl"}],
    }
    hedge = make(
        "N4 hedge", status="QUOTED", line=1.0, own_line=1.0, layers=(), isHedge=True, direction="EXTERNAL_RETRO",
        structure="OCC_XL", limit=200.0, attachment=5.0, depositPremium=4.0, brokeragePct=0.0, graph=hedge_graph,
    )

    def el() -> float:
        return next(m["el"] for m in evaluate(hedge)["views"]["UNADJUSTED"] if m["nodeId"] == "xl")

    seen = []
    for change in ({}, {"contractSignedLine": 0.9}, {"contractSignedLine": 0.05}):
        if change:
            put(deal, **change)
        warm = el()
        clear_dag_cache()
        assert warm == el()
        seen.append(warm)
    assert seen[2] < seen[0] < seen[1]


def _plain_deal(pid: str, table_id: str, **kw):
    from app.services.contracts import contract_to_programme_deal

    deal = contract_to_programme_deal(CONTRACT_STORE.get_contract(pid))
    return deal.model_copy(update=kw)


def test_snapshot_hash_names_every_value_its_losses_come_from(make):
    """The hash of a book snapshot is part of other cached results. Two snapshots with different
    losses must never carry one hash."""
    from app.main import SIM_STORE
    from app.models.enums import ProgrammeStatus, ViewOfRisk
    from app.services.portfolio_snapshot import compute_unl_portfolio_events

    pid = make("N4 snapshot")
    deal = _plain_deal(pid, "")
    own = SIM_STORE.get_yelt(deal.sim_set_id)

    def run(**kw):
        events, digest = compute_unl_portfolio_events([deal.model_copy(update=kw)], own, ViewOfRisk.UNADJUSTED)
        return float(events.sum()), digest

    bound = run(status=ProgrammeStatus.BOUND, estimated_signed_line=0.2)
    quoted = run(status=ProgrammeStatus.QUOTED, estimated_signed_line=0.2)
    other = run(status=ProgrammeStatus.QUOTED, estimated_signed_line=0.3)
    assert len({bound[1], quoted[1], other[1]}) == 3
    vendor = run(status=ProgrammeStatus.BOUND, estimated_signed_line=0.2, active_model_view="AIR")
    assert vendor[1] != bound[1]


def test_changing_a_saved_plan_makes_saved_results_stale():
    from app.services.calc_cache import revision

    plan = {"name": "n4 plan", "spec": {"snapshotDate": "2027-01-15", "targetDate": "2027-01-15"}}
    saved = ok(client.post("/api/business-plans", json=plan))
    before = revision()
    ok(client.put(f"/api/business-plans/{saved['planId']}", json={**plan, "name": "n4 plan b"}))
    assert revision() > before
    before = revision()
    ok(client.delete(f"/api/business-plans/{saved['planId']}"))
    assert revision() > before


def test_tear_sheet_uses_the_result_deal_analytics_already_has(make):
    """The book holds another deal on a table of its own, which used to split the two keys."""
    from app.services.deal_analytics_cache import clear_deal_analytics_cache, deal_analytics_cache_stats

    make("N4 other", status="BOUND", line=0.2)
    pid = make("N4 subject", sim="sim-synth-cat-v1-100k", own_line=0.35, regionPerils=["US-FL-WS"])
    set_params(pid, placedShare=None)
    clear_deal_analytics_cache()
    first = analytics(pid)
    entries = deal_analytics_cache_stats()["entries"]
    assert client.get(f"/api/exports/programme-tearsheet/{pid}").status_code == 200
    assert deal_analytics_cache_stats()["entries"] == entries
    put(pid, contractSignedLine=0.7)  # and a real change is never served from it
    moved = analytics(pid)["views"]["UNADJUSTED"]["programmeLine"]["premium"]
    assert moved == pytest.approx(2 * first["views"]["UNADJUSTED"]["programmeLine"]["premium"], abs=1e-3)


# ── one share for a row, and the same one everywhere ─────────────────────────


@pytest.mark.parametrize(
    "contract_signed,own,own_estimate,contract_estimate,line",
    [
        (0.35, None, None, None, 0.35),  # the contract's signed line
        (0.35, None, None, 0.22, 0.35),  # a signed line beats an estimate
        (0.35, None, 0.15, None, 0.35),
        (0.35, 0.30, None, 0.22, 0.30),
        (0.35, 0.30, 0.15, None, 0.30),
        (0.35, 0.0, None, 0.22, 0.0),    # explicit 0% signed line on layer stays 0% (Rule 1)
        (None, None, None, 0.22, 0.22),  # nothing signed: the estimate
        (None, None, 0.15, 0.22, 0.15),
        (None, None, None, None, 0.50),  # no estimate either: the written line
    ],
)
def test_loss_and_premium_of_a_row_use_one_share(make, contract_signed, own, own_estimate, contract_estimate, line):
    pid = make("N4 share", line=contract_signed, **({} if contract_estimate is None else {"estimatedSignedLine": contract_estimate}))
    set_params(pid, placedShare=own, estimatedSignedLine=own_estimate)
    assert block_money(evaluate(pid)) == pytest.approx(want_both(line), abs=2e-4)

    want = want_both(line)
    rows = ok(client.get(f"/api/contracts/{pid}/layers"))
    assert "lossScale" not in rows[0]
    got = [sum(r[k] for r in rows) for k in ("expectedLoss", "ourPremium", "expectedRip", "expectedProfit")]
    assert got == pytest.approx(want[[0, 1, 3, 4]], abs=2e-4)
    link = ok(client.get(f"/api/contracts/{pid}/dossier"))["pricingLink"]
    assert link["programmeExpectedLoss"] == pytest.approx(want[0], abs=2e-4)
    assert link["programmeExpectedProfit"] == pytest.approx(want[4], abs=2e-4)
    assert line_money(analytics(pid)["views"]["UNADJUSTED"]["programmeLine"]) == pytest.approx(want, abs=3e-4)

    book = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/exports/programme-tearsheet/{pid}/excel").content))
    sheet = next(ws for ws in book.worksheets if any(c.value == "Unadj EL" for r in ws.iter_rows() for c in r))
    head = next(r for r in sheet.iter_rows() if any(c.value == "Unadj EL" for c in r))
    col = {c.value: c.column for c in head if c.value}
    loss = sum(
        float(sheet.cell(r, col["Unadj EL"]).value)
        for r in range(head[0].row + 1, head[0].row + 3)
    )
    assert loss == pytest.approx(want[0], abs=3e-4)


# ── a layer priced by another programme ──────────────────────────────────────


@pytest.fixture()
def linked(make):
    """The owner (pounds) has no price of its own. The model (dollars) prices the owner's layer."""
    terms = {**A, "rate": 0.07}
    owner = make("N4 owner", own_line=0.25, layers=(("A", terms),), currency="GBP")
    dollars = {"limit": A["limit"] * GBP, "attachment": A["attachment"] * GBP, "premium": A["premium"] * GBP, "rate": 0.07}
    model = make("N4 model", own_line=0.5, layers=(("M", dollars),))
    g = graph(owner)
    layer_id = next(n["nodeId"] for n in g["nodes"] if n["nodeType"] == "OCC_XL")
    gone = {n["nodeId"] for n in g["nodes"] if n["nodeType"] == "PRICING_OUTPUT"}
    g["nodes"] = [n for n in g["nodes"] if n["nodeId"] not in gone]
    g["edges"] = [e for e in g["edges"] if e["target"] not in gone]
    save_graph(owner, g)
    g = graph(model)
    for node in g["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT":
            node["params"] = {"contractId": owner, "layerNodeId": layer_id}
    save_graph(model, g)
    return SimpleNamespace(owner=owner, model=model)


def test_price_block_of_a_linked_layer_is_in_the_owners_currency(linked):
    el, rip = _ref_in_pounds()  # the rows are dollars, the owner's terms are pounds
    want = np.array([el * 0.25, 1.5, 1.5 * 0.07, rip * 0.25, 1.5 * 0.93 + (rip - el) * 0.25])
    run = evaluate(linked.model)
    block = blocks(run)[0]
    assert run["currency"] == "USD" and block["currency"] == "GBP"
    assert block_money(run) == pytest.approx(want, abs=3e-4)
    assert block["lossRatio"] == pytest.approx(want[0] / (want[1] + want[3]), abs=1e-3)
    assert block["warnings"] == []  # 50 xs 60 pounds is 63.5 xs 76.2 dollars: the same layer
    assert block["rateAdequacyPct"] == pytest.approx(block["ourPremium"] / block["technicalPrice"], rel=0.02) or (
        block["rateAdequacyPct"] == pytest.approx(100 * block["ourPremium"] / block["technicalPrice"], rel=0.02)
    )
    note = run["manifest"]["inputHashes"][f"fx_link:{block_node(run)}"]
    assert "USD" in note and "GBP" in note

    # The slice and the optimizer list, in the book's dollars, agree with it.
    row = next(
        x for x in ok(client.get("/api/optimizer/layers", params={"view": "UNADJUSTED", "includedStatuses": "QUOTED"}))
        if x["programmeId"] == linked.owner
    )
    to_row = {"GBP": 1.0, "USD": GBP}[row["currency"]]
    assert row["el1xM"] * row["currentShare"] == pytest.approx(want[0] * to_row, abs=3e-4)


def block_node(run: dict) -> str:
    return next(n["nodeId"] for n in run["views"]["UNADJUSTED"] if n.get("pricing"))


def _ref_in_pounds() -> tuple[float, float]:
    return ref_layer(A, rate=1 / GBP)


def test_analytics_of_a_layer_priced_elsewhere_shows_it_and_says_where(linked):
    el, rip = _ref_in_pounds()
    want = np.array([el * 0.25, 1.5, 1.5 * 0.07, rip * 0.25, 1.5 * 0.93 + (rip - el) * 0.25])
    page = analytics(linked.owner)
    assert page["currency"] == "GBP"
    assert line_money(page["views"]["UNADJUSTED"]["programmeLine"]) == pytest.approx(want, abs=3e-4)
    note = next(x for x in page["limitations"] if "also priced by a Pricing Output" in x)
    assert "N4 model" in note and linked.model in note
    html = client.get(f"/api/exports/programme-tearsheet/{linked.owner}").text
    assert "also priced by a Pricing Output" in html
    # The model's own page has no such note: nobody else prices its layer.
    assert not any("also priced by" in x for x in analytics(linked.model)["limitations"])


def test_a_mix_saved_on_the_owners_layer_is_in_the_owners_currency(linked):
    """Half model, half burn at twice the model loss: 1.5 times the model loss, in pounds."""
    el, _rip = _ref_in_pounds()
    layer = next(n["nodeId"] for n in graph(linked.owner)["nodes"] if n["nodeType"] == "OCC_XL")
    fit = {
        "layerId": layer, "peril": "WS", "catModelEl100M": el, "unadjustedEl100M": el, "histBurnEl100M": 2 * el,
        "catModelWeight": 0.5, "histBurnWeight": 0.5,
    }
    ok(client.put(f"/api/programmes/{linked.owner}/peril-el-fits", json={"fits": [fit]}))
    want = 1.5 * el * 0.25
    assert block_money(evaluate(linked.model), "ADJUSTED")[0] == pytest.approx(want, abs=5e-4)
    assert analytics(linked.owner)["views"]["ADJUSTED"]["programmeLine"]["expectedLoss"] == pytest.approx(want, abs=5e-4)
    row = next(
        x for x in ok(client.get("/api/optimizer/layers", params={"view": "ADJUSTED", "includedStatuses": "QUOTED"}))
        if x["programmeId"] == linked.owner
    )
    assert row["el1xM"] * row["currentShare"] == pytest.approx(want * {"GBP": 1.0, "USD": GBP}[row["currency"]], abs=5e-4)


def test_the_book_keeps_a_linked_layer_when_the_owner_prices_another_one(make):
    """Layer A keeps its own price. Layer B is priced only by a second programme."""
    owner = make("N4 two layers", line=0.4)
    model = make("N4 host", line=0.5, layers=(("M", B),))
    g = graph(owner)
    layer_b = [n["nodeId"] for n in g["nodes"] if n["nodeType"] == "OCC_XL"][1]
    gone = {
        n["nodeId"] for n in g["nodes"]
        if n["nodeType"] == "PRICING_OUTPUT" and any(e["source"] == layer_b and e["target"] == n["nodeId"] for e in g["edges"])
    }
    assert len(gone) == 1
    g["nodes"] = [n for n in g["nodes"] if n["nodeId"] not in gone]
    g["edges"] = [e for e in g["edges"] if e["target"] not in gone]
    save_graph(owner, g)
    g = graph(model)
    for node in g["nodes"]:
        if node["nodeType"] == "PRICING_OUTPUT":
            node["params"] = {"contractId": owner, "layerNodeId": layer_b}
    save_graph(model, g)
    # The planned book with this deal is the same on the owner's page and on the model's page.
    planned = [
        analytics(pid)["views"]["UNADJUSTED"]["planned"]["netLine"]["withProfit"] for pid in (owner, model)
    ]
    assert planned[0] == pytest.approx(planned[1], abs=5e-4)
    assert line_money(analytics(owner)["views"]["UNADJUSTED"]["programmeLine"]) == pytest.approx(ref_money(A, 0.4), abs=3e-4)
    assert any("not priced on this deal's own graph" in x for x in analytics(owner)["limitations"])


def test_tear_sheet_prints_the_technical_price_in_its_own_currency(linked):
    block = blocks(evaluate(linked.model), "ADJUSTED")[0]
    book = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/exports/programme-tearsheet/{linked.model}/excel").content))
    prices = [
        sheet.cell(r, cell.column).value
        for sheet in book.worksheets
        for row in sheet.iter_rows()
        for cell in row
        if cell.value == "Tech Price"
        for r in range(cell.row + 1, cell.row + 4)
    ]
    numbers = [p for p in prices if isinstance(p, (int, float))]
    assert any(p == pytest.approx(block["technicalPrice"] * GBP, abs=2e-3) for p in numbers), (numbers, block["technicalPrice"])


# ── the rows a cover on the book is priced on ────────────────────────────────


def _table(rows, sim: str, years: int):
    from app.engine.sim_generator import YeltTable

    cols = list(zip(*rows))
    return YeltTable(
        sim_set_id=sim, name=sim, event_catalog_id="N4", num_trials=years, currency="USD",
        trial_ids=np.array(cols[0], dtype=np.uint32), event_ids=np.array(cols[1], dtype=np.uint64),
        day_of_year=np.array(cols[2], dtype=np.uint16),
        rp_ids=np.array([STATES.index(k) for k in cols[3]], dtype=np.int32),
        losses=np.array(cols[4], dtype=np.float64), content_hash=f"h-{sim}", region_peril_keys=list(STATES),
    )


def _align(rows_by_view: dict, master, *, own=None, tail_losses):
    """Run the alignment for a cover on the book, each view with its own added rows."""
    from app.engine.snapshot_table import PortfolioSnapshot, RowUnion, align_snapshot_inputs
    from app.models.enums import NodeType, ViewOfRisk
    from app.services.portfolio_snapshot import scope_from_params

    snaps = {}
    for view, rows in rows_by_view.items():
        union = RowUnion(master)
        extra = _table(rows, f"x-{view}", int(master.num_trials))
        union.add(extra, slice(None))
        grown = union.table(np.concatenate([master.losses, np.zeros(len(rows))]), f"t-{view}")
        snaps[view] = PortfolioSnapshot(np.concatenate([master.losses * 0.5, tail_losses[view]]), f"s-{view}", grown)
    nodes = [SimpleNamespace(node_id="pf", node_type=NodeType.PORTFOLIO_ROLLUP, params={})]
    edges = []
    if own is not None:
        nodes += [SimpleNamespace(node_id="src", node_type=NodeType.LOSS_SOURCE, params={}),
                  SimpleNamespace(node_id="xl", node_type=NodeType.OCC_XL, params={})]
        edges = [SimpleNamespace(source="src", target="xl"), SimpleNamespace(source="pf", target="xl")]
    hedge = SimpleNamespace(graph=SimpleNamespace(nodes=nodes, edges=edges), portfolio_snapshot_date=None, programme_id="h")
    views = [ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED]
    table, _index, resolve = align_snapshot_inputs(
        hedge, own if own is not None else master, views, master, lambda _scope, view: snaps[view.value]
    )
    scope = scope_from_params({}, as_of_fallback=None, exclude_programme_id="h")
    return table, {view.value: np.asarray(resolve(scope, view)[0]) for view in views}


def _by_row(table, values) -> dict:
    out: dict = {}
    for t, e, d, k, v in zip(table.trial_ids, table.event_ids, table.day_of_year, table.rp_ids, values):
        if v:
            key = (int(t), int(e), int(d), int(k))
            out[key] = out.get(key, 0.0) + float(v)
    return out


@pytest.mark.parametrize("with_own", [False, True])
def test_two_views_of_the_book_share_rows_and_keep_every_loss(with_own):
    years = 300
    master = _table(make_rows(1, 1, years=years), "master", years)
    added = make_rows(2, 100_000, years=years)
    added += added[:3]  # a table can hold a row twice
    fewer = added[:-40] + make_rows(3, 900_000, years=20)  # the other view: some rows gone, some new
    rng = np.random.default_rng(9)
    rows = {"UNADJUSTED": added, "ADJUSTED": fewer}
    tails = {v: rng.uniform(1.0, 9.0, len(r)) for v, r in rows.items()}
    own = _table(make_rows(4, 500_000, years=years), "own", years) if with_own else None
    table, events = _align(rows, master, own=own, tail_losses=tails)
    for view, extra in rows.items():
        want = _by_row(master, master.losses * 0.5)
        for (t, e, d, k, _loss), value in zip(extra, tails[view]):
            key = (t, e, d, STATES.index(k))
            want[key] = want.get(key, 0.0) + value
        got = _by_row(table, events[view])
        assert got.keys() == want.keys()
        assert all(got[k] == pytest.approx(want[k], rel=1e-12) for k in want)
    distinct = len(master.losses) + (len(own.losses) if own else 0) + len(added) + len(make_rows(3, 900_000, years=20))
    assert len(table.losses) == distinct
    assert table.base is master
    if own is not None:
        assert _by_row(table, table.losses) == pytest.approx(_by_row(own, own.losses))


def test_lining_up_a_cover_with_the_book_does_not_copy_the_book():
    """Thirty deals on tables of their own used to be held several times over."""
    import tracemalloc

    years = 1000
    master = _table(make_rows(1, 1, years=years), "master", years)
    base = make_rows(2, 100_000, years=years)
    added = [(t, e + 10_000_000 * i, d, k, loss) for i in range(30) for t, e, d, k, loss in base]
    tail = np.ones(len(added))
    from app.engine import snapshot_table

    used = {}
    original = snapshot_table.align_snapshot_inputs

    def measured(*args):
        tracemalloc.start()
        try:
            out = original(*args)
            used["kept"], used["peak"] = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return out

    snapshot_table.align_snapshot_inputs = measured
    try:
        table, _events = _align({"UNADJUSTED": added, "ADJUSTED": added}, master, tail_losses={"UNADJUSTED": tail, "ADJUSTED": tail})
    finally:
        snapshot_table.align_snapshot_inputs = original
    rows = len(master.losses) + len(added)
    assert len(table.losses) == rows  # not twice the added rows
    assert used["kept"] < 12 * rows  # one column of losses, not a new copy of the table
    assert used["peak"] < 48 * rows


def test_a_book_snapshot_lets_go_of_each_table_once_it_is_added(make):
    """With `release_tables` the figures are the same to the last digit and no table is held."""
    import gc
    import weakref

    from app.main import SIM_STORE
    from app.models.enums import ViewOfRisk
    from app.services.portfolio_snapshot import compute_unl_portfolio_events

    master = SIM_STORE.get_yelt("sim-synth-cat-v1-100k")
    deal = _plain_deal(make("N4 release", status="BOUND"), "")
    view_id = SIM_STORE.ensure_book_view(deal.sim_set_id)
    held = SIM_STORE.get_yelt(view_id)
    keep, sig = compute_unl_portfolio_events([deal], master, ViewOfRisk.UNADJUSTED, yelt_by_sim_id={deal.sim_set_id: held})
    from dataclasses import replace

    tables = {deal.sim_set_id: replace(held, losses=held.losses.copy())}
    gone = weakref.ref(tables[deal.sim_set_id].losses)
    free = compute_unl_portfolio_events([deal], master, ViewOfRisk.UNADJUSTED, yelt_by_sim_id=tables, release_tables=True)
    gc.collect()
    assert gone() is None and tables == {}
    assert free[1] == sig and np.array_equal(free[0], keep)


def test_a_dead_filter_late_in_a_big_book_is_still_named(make):
    """Deals are priced in batches and let go. A fault in a later batch must still give the clear error."""
    from app.engine.slice_runner import RegionFilterError
    from app.main import SIM_STORE
    from app.models.domain import GraphNodeSpec
    from app.models.enums import NodeType, ViewOfRisk
    from app.services.portfolio_snapshot import compute_unl_portfolio_events

    deal = _plain_deal(make("N4 big", status="BOUND"), "")
    own = SIM_STORE.get_yelt(deal.sim_set_id)
    source = next(n for n in deal.graph.nodes if n.node_type == NodeType.LOSS_SOURCE)
    dead = GraphNodeSpec(node_id="dead", node_type=NodeType.REGION_PERIL_FILTER, label="dead", params={"regionPerils": ["US-ZZ-WS"]})
    edges = [e.model_copy(update={"source": "dead"}) if e.source == source.node_id else e for e in deal.graph.edges]
    edges.append(deal.graph.edges[0].model_copy(update={"edge_id": "to-dead", "source": source.node_id, "target": "dead"}))
    bad = deal.graph.model_copy(update={"nodes": [*deal.graph.nodes, dead], "edges": edges})
    book = [deal.model_copy(update={"programme_id": f"n4-{i:02}"}) for i in range(30)]
    book += [deal.model_copy(update={"programme_id": f"n4-z{i}", "programme_name": f"Faulty {i}", "graph": bad}) for i in range(2)]
    with pytest.raises(RegionFilterError) as err:
        compute_unl_portfolio_events(book, own, ViewOfRisk.UNADJUSTED, release_tables=True)
    assert "Faulty 0" in str(err.value) and "Faulty 1" in str(err.value)


# ── guards for fixes that had no test ────────────────────────────────────────


def test_blank_layer_in_analytics_and_in_the_optimizer_list(make):
    pid = make("N4 blank")
    assert line_money(analytics(pid)["views"]["UNADJUSTED"]["programmeLine"]) == pytest.approx(want_both(0.35), abs=3e-4)
    rows = ok(client.get("/api/optimizer/layers", params={"view": "UNADJUSTED", "includedStatuses": "QUOTED"}))
    rows = sorted((r for r in rows if r["programmeId"] == pid), key=lambda r: r["limit1xM"])
    assert [r["currentShare"] for r in rows] == pytest.approx([0.35, 0.35])
    assert [r["el1xM"] for r in rows] == pytest.approx([ref_layer(B)[0], ref_layer(A)[0]], abs=2e-4)


def test_a_branch_line_moves_a_layer_with_no_line_of_its_own(make):
    from app.services.branching import apply_branch_overrides
    from app.services.our_share import layer_share

    pid = make("N4 branch", status="BOUND", own_line=0.3)
    g = graph(pid)
    blank = [n for n in g["nodes"] if n["nodeType"] == "OCC_XL"][1]
    for key in ("placedShare", "writtenLine", "authorizedLine"):
        blank["params"].pop(key, None)
    save_graph(pid, g)
    saved = ok(client.post("/api/branches", json={"name": "n4", "signedLineOverrides": {pid: 0.7}}))
    branch = SimpleNamespace(
        signed_line_overrides=saved["signedLineOverrides"], excluded_programme_ids=[], sim_set_overrides={}
    )
    deal = _plain_deal(pid, "")
    moved = apply_branch_overrides([deal], branch)[0]
    shares = [layer_share(moved, n)[0] for n in moved.graph.nodes if n.node_type.value == "OCC_XL"]
    assert shares == pytest.approx([0.7, 0.7])
    assert sorted(layer_share(deal, n)[0] for n in deal.graph.nodes if n.node_type.value == "OCC_XL") == pytest.approx([0.3, 0.35])


def test_retro_ideas_read_an_own_table_deal_from_its_own_table(make):
    make("N4 retro", status="BOUND", line=0.35)
    ideas = ok(client.post("/api/optimizer/retro-ideas", json={"view": "UNADJUSTED"}))
    assert ideas["programmeCount"] == 1
    assert ideas["subjectExpectedLossM"] == pytest.approx(want_both(0.35)[0], abs=2e-4)


def test_the_master_table_in_use_goes_to_a_remote_worker(make, table, monkeypatch):
    """Not the default master: the worker rebuilds the book snapshot on what it is sent."""
    import app.main as main
    import app.routes_extended as routes
    import app.services.master_catalog as catalog

    pid = make("N4 master")
    sent = []
    for module in (main, routes):
        real = module.dispatch_programme_dag
        monkeypatch.setattr(
            module, "dispatch_programme_dag",
            lambda *a, _real=real, **kw: (sent.append(kw["unl_yelt"].sim_set_id), _real(*a, **kw))[1],
        )
    monkeypatch.setattr(catalog, "resolve_master_sim_set_id", lambda *_a, **_k: table)
    evaluate(pid)
    ok(client.get(f"/api/contracts/{pid}/dossier"))
    assert client.get(f"/api/exports/programme-tearsheet/{pid}").status_code == 200
    assert len(sent) >= 3 and set(sent) == {table}


def test_tear_sheet_prices_the_deal_on_its_table_as_loaded(make, table, monkeypatch):
    import app.routes_extended as routes

    read, real = {}, routes.dispatch_deal_analytics
    monkeypatch.setattr(routes, "dispatch_deal_analytics", lambda **kw: (read.update(kw["yelt_by_sim_id"]), real(**kw))[1])
    pid = make("N4 sheet")
    text = client.get(f"/api/exports/programme-tearsheet/{pid}").text
    shown = re.search(r"Expected Profit \(At Line\)</div>\s*<div class=\"kpi-val\">([^<]*)", text)[1]
    assert int(read[table].num_trials) == N  # the file's own years, not the book view's 100,000
    profit = want_both(0.35)[4]
    assert f"{abs(profit):.2f}" in shown and ("-" in shown) == (profit < 0)


def test_bad_claims_run_and_bad_draft_rate_are_422(make, monkeypatch):
    from app.services.claims import ClaimsService

    pid = make("N4 refused")

    def refuse(*_a, **_k):
        raise ValueError("the filter matches nothing")

    monkeypatch.setattr(ClaimsService, "evaluate_claims_for_programme", refuse)
    res = client.post(f"/api/claims/evaluate/{pid}")
    assert res.status_code == 422 and "matches nothing" in res.text

    draft = graph(pid)
    next(n for n in draft["nodes"] if n["nodeType"] == "OCC_XL")["params"]["brokeragePct"] = 1.5
    res = client.post(f"/api/programmes/{pid}/layer-peril-el", json={"graph": draft})
    assert res.status_code == 422, res.text[:300]
