"""F-026 round 3: graph runs, filters, the remote worker and the ILW trigger.

Every number is checked against a reference written here in plain Python. The reference
never calls the code under test.

1. One FX node fed by our book and by a loss file in another currency is refused.
2. An error the user can fix crosses the HTTP worker in its own class; a saved region map counts there at once.
3. A deal that could not run is refused when it is created or changed, and a book error names every deal.
4. The optimizer page never shows a book without hedges because a hedge could not be priced.
5. A promoted ILW keeps its trigger type and its regions: quote and book agree.
6. US-ALL-<peril> is every US key of the table, in either spelling, or an error that names the key.
"""

from __future__ import annotations

import json
import uuid

import httpx
import numpy as np
import pytest

from app.engine.ilw import UnknownRegionPerilError, evaluate_ilw_trial_payouts
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_programme_dag
from app.engine.snapshot_table import PortfolioSnapshot
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import ContractDirection, IlwTriggerType, NodeType, ProgrammeStatus, ViewOfRisk
from app.models.phase1 import IlwPriceRequest
from app.services import http_worker
from app.services.calc_dispatch import dispatch_portfolio_rollup
from app.services.currency import CurrencyError
from app.services.lineage import LineageRegistry
from app.services.loss_files import RegionFilterError
from app.services.region_taxonomy import (
    RegionDefinition,
    RegionTaxonomyConfig,
    bind_region_taxonomy,
    reset_region_taxonomy_binding,
)

RAW = ViewOfRisk.UNADJUSTED
TO_USD = {"USD": 1.0, "EUR": 1.09, "GBP": 1.27, "JPY": 0.0067}
SECRET = "round3-worker-secret"


# ───────────────────────── tables, deals and references ─────────────────────────


def random_rows(years: int, seed: int, keys: list[str], *, first_event: int, scale: float = 60.0) -> list[tuple]:
    """(year, event, day, key, loss). Every event is one row per key, so a storm spans regions."""
    rng = np.random.default_rng(seed)
    rows, event = [], first_event
    for year in range(1, years + 1):
        for _ in range(int(rng.poisson(1.5))):
            event += 1
            day, total = int(rng.integers(1, 366)), float(rng.gamma(1.2, scale))
            shares = rng.dirichlet(np.ones(len(keys)))
            rows += [(year, event, day, key, round(total * s, 4)) for key, s in zip(keys, shares)]
    return rows


def table(rows: list[tuple], years: int, sim: str, keys: list[str], ccy: str = "USD") -> YeltTable:
    rows = sorted(rows, key=lambda r: (r[0], r[2], r[1]))
    return YeltTable(
        sim_set_id=sim, name=sim, event_catalog_id=sim, num_trials=years, currency=ccy,
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32),
        event_ids=np.array([r[1] for r in rows], dtype=np.uint64),
        day_of_year=np.array([r[2] for r in rows], dtype=np.uint16),
        rp_ids=np.array([keys.index(r[3]) for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows], dtype=np.float64),
        content_hash=f"{sim}-{ccy}-{sum(r[4] for r in rows)}", region_peril_keys=list(keys),
    )


def occurrences(rows: list[tuple], rate: float = 1.0) -> dict[tuple, float]:
    totals: dict[tuple, float] = {}
    for year, event, day, _key, loss in rows:
        totals[(year, event, day)] = totals.get((year, event, day), 0.0) + loss * rate
    return totals


def layer_mean(totals: dict[tuple, float], years: int, limit: float, attachment: float) -> float:
    return sum(min(max(v - attachment, 0.0), limit) for v in totals.values()) / years


def ilw_mean(totals: dict[tuple, float], years: int, kind: str, trigger: float, exhaust: float | None, limit: float) -> float:
    by_year: dict[int, list[float]] = {}
    for (year, _event, _day), loss in totals.items():
        by_year.setdefault(year, []).append(loss)
    paid = 0.0
    for losses in by_year.values():
        if kind == "BINARY":
            paid += limit if max(losses) >= trigger else 0.0
        elif kind == "SECOND_EVENT":
            paid += limit if sum(1 for v in losses if v >= trigger) >= 2 else 0.0
        elif kind == "PRO_RATA":
            paid += min(sum(min(max((v - trigger) / (exhaust - trigger), 0.0), 1.0) * limit for v in losses), limit)
        else:
            paid += min(max((sum(losses) - trigger) / (exhaust - trigger), 0.0), 1.0) * limit
    return paid / years


def node(nid: str, kind: NodeType, **params: object) -> GraphNodeSpec:
    return GraphNodeSpec(node_id=nid, node_type=kind, label=nid, params=params)


def deal(nodes, edges, *, ccy="USD", sim="n3-own", pid="N3", direction=ContractDirection.ASSUMED) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid, cedent_name="C", programme_name=f"Deal {pid}", treaty_year=2027, renewal_period="J27",
        office="BDA", underwriter="UW", broker="B", status=ProgrammeStatus.BOUND, sim_set_id=sim, direction=direction,
        uplift_set=UpliftSet(uplift_set_id="none", name="none", rules=[]),
        graph=GraphSpec(
            graph_id=f"g-{pid}", name="g", nodes=nodes,
            edges=[GraphEdgeSpec(edge_id=f"{a}-{b}", source=a, target=b, sign=1, weight=1.0) for a, b in edges],
        ),
        written_line=1.0, signed_line=1.0, deposit_premium=3.0, limit=25.0, rol=0.12, brokerage_pct=0.0,
        collateral_required=0.0, currency=ccy, region_perils=["US-FL-WS"], perils=["WS"],
    )


class region_map:
    """Bind a region map for one block. `None` is the map switched off, with no regions."""

    def __init__(self, *regions: RegionDefinition, active: bool = True) -> None:
        self.config = RegionTaxonomyConfig(active=active, regions=list(regions), source="saved", version=3)

    def __enter__(self) -> None:
        self.token = bind_region_taxonomy(self.config)

    def __exit__(self, *_exc: object) -> None:
        reset_region_taxonomy_binding(self.token)


def region(code: str, areas: list[str], country: str = "US") -> RegionDefinition:
    return RegionDefinition(region_code=code, label=code, country=country, areas=areas)


# ───────────────────────── 1. one FX node, two currencies ─────────────────────────


@pytest.mark.parametrize("file_ccy", ["USD", "JPY", "GBP", "EUR", "XXX"])
def test_one_fx_node_never_converts_the_book_at_the_files_rate(file_ccy):
    years, keys = 60, ["US-FL-WS", "US-GA-WS"]
    book_rows = random_rows(years, 3, keys, first_event=5000, scale=50.0)
    own_usd = random_rows(years, 4, keys, first_event=90000, scale=50.0)
    per_usd = 1.0 / TO_USD.get(file_ccy, 1.0)
    own = table([(t, e, d, k, x * per_usd) for t, e, d, k, x in own_usd], years, "n3-own", keys, file_ccy)
    book = table(book_rows, years, "n3-book", keys)
    want = layer_mean(occurrences(book_rows + own_usd), years, 25.0, 35.0)
    assert want > 1.0

    layer = node("xl", NodeType.OCC_XL, occLimit=25.0, occAttachment=35.0, placedShare=1.0, depositPremium=3.0,
                 reinstatementsUnlimited=True)
    sources = [node("book", NodeType.PORTFOLIO_ROLLUP), node("file", NodeType.LOSS_SOURCE), layer]
    fx, fx2, mix = node("fx", NodeType.FX_CONVERSION), node("fx2", NodeType.FX_CONVERSION), node("mix", NodeType.COMBINATION)

    def run(extra, edges) -> float:
        cover = deal(sources + extra, edges, direction=ContractDirection.EXTERNAL_RETRO)
        _resp, vecs = evaluate_programme_dag(
            cover, own, LineageRegistry(persist=False), views=[RAW],
            portfolio_unl_resolver=lambda _scope, _view: PortfolioSnapshot(book.losses.copy(), "h", book),
        )
        return float(np.mean(vecs["annual"][RAW.value]["xl"]))

    assert run([], [("book", "xl"), ("file", "xl")]) == pytest.approx(want, abs=1e-6)
    shared = [
        ([fx], [("book", "fx"), ("file", "fx"), ("fx", "xl")]),
        ([fx, mix], [("book", "mix"), ("file", "mix"), ("mix", "fx"), ("fx", "xl")]),
    ]
    for extra, edges in shared:
        if file_ccy == "USD":
            assert run(extra, edges) == pytest.approx(want, abs=1e-6)
        else:
            with pytest.raises(CurrencyError, match="different currencies.*Give each stream its own FX node"):
                run(extra, edges)
    if file_ccy != "XXX":
        own_nodes = [("book", "fx"), ("file", "fx2"), ("fx", "xl"), ("fx2", "xl")]
        assert run([fx, fx2], own_nodes) == pytest.approx(want, abs=1e-6)


# ───────────────────────── 2. the HTTP worker ─────────────────────────


@pytest.fixture()
def worker(monkeypatch):
    """The real worker app behind the real client, signatures included. Only the socket is missing."""
    from fastapi.testclient import TestClient

    from app.worker_app import worker_app

    inside = TestClient(worker_app, raise_server_exceptions=False)
    tamper: dict[str, bytes] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        sent = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}
        with inside.stream("POST", request.url.path, content=request.read(), headers=sent) as resp:
            body = b"".join(resp.iter_raw())
            return httpx.Response(resp.status_code, headers=dict(resp.headers), stream=httpx.ByteStream(tamper.get("body", body)))

    class Client(httpx.Client):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(http_worker.httpx, "Client", Client)
    monkeypatch.setenv("KRAKEN_WORKER_SECRET", SECRET)
    monkeypatch.setenv("KRAKEN_WORKER_URL", "http://worker")
    monkeypatch.setenv("KRAKEN_WORKER_PAGE_CALC", "1")
    return tamper


LOCAL = {"KRAKEN_WORKER_URL": ""}
REMOTE = {"KRAKEN_WORKER_URL": "http://worker", "KRAKEN_WORKER_PAGE_CALC": "1", "KRAKEN_WORKER_SECRET": SECRET}


def _rollup(programme: ProgrammeDeal, own: YeltTable, env: dict[str, str]):
    return dispatch_portfolio_rollup(
        portfolio_id="n3", portfolio_name="n3", programmes=[programme], yelt=own, view=RAW, total_capital=100.0,
        lineage=LineageRegistry(persist=False), yelt_by_sim_id={own.sim_set_id: own}, env=env,
    )


def _filtered(pairs: list[str], own: YeltTable, **fx: object) -> ProgrammeDeal:
    files = [{"region": k.rsplit("-", 1)[0], "peril": "WS", "regionPeril": k} for k in own.region_peril_keys]
    nodes = [
        node("src", NodeType.LOSS_SOURCE, lossFiles=files),
        node("flt", NodeType.REGION_PERIL_FILTER, regionPerils=pairs),
        node("xl", NodeType.OCC_XL, occLimit=50.0, occAttachment=20.0, placedShare=1.0, depositPremium=5.0,
             reinstatementsUnlimited=True),
        node("px", NodeType.PRICING_OUTPUT),
    ]
    edges = [("src", "flt"), ("flt", "xl"), ("xl", "px")]
    if fx:
        nodes.append(node("fx", NodeType.FX_CONVERSION, **fx))
        edges = [("src", "flt"), ("flt", "fx"), ("fx", "xl"), ("xl", "px")]
    return deal(nodes, edges, sim=own.sim_set_id)


def test_a_user_error_crosses_the_worker_in_its_own_class(worker):
    keys = ["US-AL-WS", "US-TX-WS"]
    own = table(random_rows(50, 7, keys, first_event=1), 50, "n3-worker", keys)
    cases = [
        (_filtered(["US-ZZ-WS"], own), RegionFilterError, "US-ZZ-WS"),
        (_filtered(["US-AL-WS"], own, toCurrency="JPY"), CurrencyError, "converts to JPY"),
    ]
    with region_map(active=False):
        for programme, kind, words in cases:
            with pytest.raises(ValueError) as local:
                _rollup(programme, own, LOCAL)
            with pytest.raises(ValueError) as remote:
                _rollup(programme, own, REMOTE)
            assert type(local.value) is type(remote.value) is kind
            assert str(local.value) == str(remote.value) and words in str(remote.value)
            assert programme.programme_name in str(remote.value)
        # A healthy deal is the same number both ways.
        good = _filtered(["US-AL-WS"], own)
        assert _rollup(good, own, REMOTE).expected_loss == _rollup(good, own, LOCAL).expected_loss

        # A changed answer fails its signature. It is not taken for a user error.
        worker["body"] = http_worker.pack_wire_body({"user_error": {"kind": "ValueError", "message": "forged"}})
        with pytest.raises(RuntimeError, match="HMAC"):
            _rollup(cases[0][0], own, REMOTE)


def test_only_the_listed_errors_cross_the_wire(monkeypatch):
    def answer(body: dict):
        packed = http_worker.pack_wire_body(body)
        monkeypatch.setattr(http_worker, "_CUSTOM_TRANSPORT_DISPATCHER", lambda *_a: (422, packed))

    for kind in ("SystemExit", "os.system", "builtins.OSError", "", None, ["ValueError"]):
        answer({"user_error": {"kind": kind, "message": "x"}})
        with pytest.raises(RuntimeError, match="HTTP 422"):
            http_worker.invoke_http_worker("/internal/v1/calc", {}, env=REMOTE)
    answer({"detail": "older worker"})
    with pytest.raises(RuntimeError, match="HTTP 422"):
        http_worker.invoke_http_worker("/internal/v1/calc", {}, env=REMOTE)
    answer({"user_error": {"kind": "UnknownRegionPerilError", "message": "US-ZZ-WS"}})
    with pytest.raises(UnknownRegionPerilError, match="US-ZZ-WS"):
        http_worker.invoke_http_worker("/internal/v1/calc", {}, env=REMOTE)
    # A job the worker cannot read is the server's fault, not the user's.
    assert http_worker.pack_user_error(http_worker.WorkerPayloadError("x")) is None
    assert http_worker.pack_user_error(UnicodeDecodeError("utf-8", b"x", 0, 1, "bad")) is None


def test_the_worker_uses_the_region_map_of_the_job_not_of_an_earlier_one(worker):
    keys = ["US-AL-WS", "US-TX-WS", "US-FL-WS"]
    rows = random_rows(200, 11, keys, first_event=1)
    own = table(rows, 200, "n3-stale", keys)
    programme = _filtered(["GULF-WS"], own)

    def want(kept: list[str]) -> float:
        return layer_mean(occurrences([r for r in rows if r[3] in kept]), 200, 50.0, 20.0)

    with region_map(region("GULF", ["US-AL", "US-TX"])):
        assert _rollup(programme, own, REMOTE).expected_loss == pytest.approx(want(keys[:2]), abs=1e-3)
    assert want(keys[:2]) > want(keys[:1]) + 1.0
    with region_map(region("GULF", ["US-AL"])):
        assert _rollup(programme, own, REMOTE).expected_loss == pytest.approx(want(keys[:1]), abs=1e-3)
    with region_map(active=False), pytest.raises(RegionFilterError, match="GULF-WS"):
        _rollup(programme, own, REMOTE)


# ───────────────────────── through the API ─────────────────────────


class Api:
    def __init__(self) -> None:
        from fastapi.testclient import TestClient

        from app.main import app

        self.client = TestClient(app, raise_server_exceptions=False)
        self.tag = uuid.uuid4().hex[:6]
        self.made: list[str] = []

    def upload(self, name: str, keys: list[str], ccy: str = "USD", years: int = 300) -> str:
        rows = random_rows(years, len(name), keys, first_event=1)
        text = "trial_id,event_id,loss_amount,day,region_peril_key\n" + "".join(
            f"{t},{e},{x},{d},{k}\n" for t, e, d, k, x in rows
        )
        res = self.client.post(
            "/api/sim-sets/ingest/yelt", files={"file": ("t.csv", text.encode(), "text/csv")},
            data={"name": name + self.tag, "num_trials": str(years), "loss_col": "loss_amount", "day_col": "day",
                  "region_peril_col": "region_peril_key", "loss_unit": "USD_M", "currency": ccy},
        )
        assert res.status_code == 200, res.text[:300]
        return res.json()["simSetId"]

    def graph(self, sim: str, *, pairs: list[str] | None = None, fx: dict | None = None) -> dict:
        u = uuid.uuid4().hex[:8]
        chain = [("src", "LOSS_SOURCE", {"simSetId": sim})]
        if pairs is not None:
            chain.append(("flt", "REGION_PERIL_FILTER", {"regionPerils": pairs}))
        if fx is not None:
            chain.append(("fx", "FX_CONVERSION", fx))
        chain += [
            ("xl", "OCC_XL", {"occLimit": 50.0, "occAttachment": 20.0, "placedShare": 1.0, "depositPremium": 5.0,
                              "reinstatements": 1, "ripRate": 1.0}),
            ("px", "PRICING_OUTPUT", {}),
        ]
        return {
            "graphId": f"g-{u}", "name": u,
            "nodes": [{"nodeId": f"{a}-{u}", "nodeType": t, "label": a, "params": p} for a, t, p in chain],
            "edges": [{"edgeId": f"{a[0]}{b[0]}-{u}", "source": f"{a[0]}-{u}", "target": f"{b[0]}-{u}"}
                      for a, b in zip(chain, chain[1:])],
        }

    def create(self, name: str, sim: str, **body: object):
        res = self.client.post("/api/contracts", json={
            "cedentName": "N3", "programmeName": f"{name} {self.tag}", "status": "BOUND", "simSetId": sim,
            "limit": 50.0, "attachment": 20.0, "depositPremium": 5.0, "rol": 0.1, "writtenLine": 1.0,
            "signedLine": 1.0, "regionPerils": ["US-TX-WS"], "perils": ["WS"], **body,
        })
        if res.status_code == 200:
            self.made.append(res.json()["programmeId"])
        return res

    def stored_graph(self, pid: str) -> dict:
        return self.client.get(f"/api/programmes/{pid}").json()["graph"]

    def poke(self, pid: str, kind: str, **params: object) -> None:
        """Change a stored graph behind the API, as an older release could have saved it."""
        from app.db.database import get_session
        from app.db.models import ContractRecord
        from app.main import _sync_memory_aliases

        with get_session() as db:
            rec = db.get(ContractRecord, pid)
            graph = json.loads(rec.graph_json)
            hit = [n for n in graph["nodes"] if n["node_type"] == kind]
            assert hit
            for n in hit:
                n["params"].update(params)
            rec.graph_json = json.dumps(graph)
            rec.content_hash = uuid.uuid4().hex
            db.commit()
        _sync_memory_aliases()

    def drop(self, pid: str) -> None:
        from app.db.database import get_session
        from app.db.models import ContractRecord
        from app.main import _sync_memory_aliases

        with get_session() as db:
            rec = db.get(ContractRecord, pid)
            if rec is not None:
                db.delete(rec)
            db.commit()
        _sync_memory_aliases()

    def close(self) -> None:
        for pid in self.made:
            self.drop(pid)


@pytest.fixture()
def api():
    handle = Api()
    try:
        yield handle
    finally:
        handle.close()


ROLLUP = "/api/portfolio/rollup?view=UNADJUSTED&totalCapital=160"


def test_a_bad_fx_node_is_refused_on_create_save_and_table_change(api):
    usd, jpy = api.upload("usd", ["US-TX-WS", "US-LA-WS"]), api.upload("yen", ["US-TX-WS", "US-LA-WS"], "JPY")
    bad = [({"toCurrency": "JPY"}, "converts to JPY"), ({"fromCurrency": "JPY"}, "converts from JPY")]
    for fx, words in bad:
        res = api.create("bad", usd, currency="GBP", graph=api.graph(usd, fx=fx))
        assert res.status_code == 422 and words in res.json()["detail"], res.text[:300]
    res = api.create("good", usd, currency="GBP", status="QUOTED", graph=api.graph(usd, fx={}))
    assert res.status_code == 200, res.text[:300]
    pid = res.json()["programmeId"]
    for fx, words in bad:
        res = api.client.put(f"/api/programmes/{pid}/graph", json=api.graph(usd, fx=fx))
        assert res.status_code == 422 and words in res.json()["detail"], res.text[:300]
    assert api.client.put(f"/api/programmes/{pid}/graph", json=api.graph(usd, fx={"fromCurrency": "USD"})).status_code == 200
    # The node names USD, so a yen table does not fit under it. An index is never converted.
    for change, words in (({"simSetId": jpy}, "losses it is fed are in JPY"), ({"structure": "ILW"}, "industry index")):
        res = api.client.put(f"/api/contracts/{pid}", json=change)
        assert res.status_code == 422 and words in res.json()["detail"] and "was not changed" in res.json()["detail"]
    source = next(n for n in api.stored_graph(pid)["nodes"] if n["nodeType"] == "LOSS_SOURCE")
    assert source["params"]["simSetId"] == usd
    assert api.client.get(ROLLUP).status_code == 200


def test_a_book_run_names_every_deal_with_a_bad_fx_node_or_filter(api):
    usd = api.upload("book", ["US-TX-WS", "US-LA-WS"])
    made = [api.create(n, usd, currency="GBP", graph=api.graph(usd, fx={})).json()["programmeId"] for n in ("one", "two")]
    other = api.create("three", usd, graph=api.graph(usd, pairs=["US-TX-WS"])).json()["programmeId"]
    healthy = api.create("four", usd, graph=api.graph(usd)).json()["programmeId"]
    api.poke(made[0], "FX_CONVERSION", toCurrency="JPY")
    api.poke(made[1], "FX_CONVERSION", fromCurrency="JPY")
    api.poke(other, "REGION_PERIL_FILTER", regionPerils=["US-ZZ-WS"])
    calls = {
        "rollup": lambda: api.client.get(ROLLUP),
        "layers": lambda: api.client.get("/api/optimizer/layers"),
        "ilw": lambda: api.client.post("/api/ilw/price", json={"regionPerils": ["US-FL-WS"]}),
        "analytics": lambda: api.client.get(f"/api/programmes/{healthy}/deal-analytics"),
        "allocation": lambda: api.client.post("/api/allocation/gross-net", json={"view": "UNADJUSTED"}),
    }
    for name, call in calls.items():
        res = call()
        assert res.status_code == 422, (name, res.text[:300])
        for pid in (*made, other):
            assert pid in res.json()["detail"], (name, pid, res.json()["detail"])
    # An edit that does not add the fault still saves.
    assert api.client.put(f"/api/contracts/{made[0]}", json={"direction": "ASSUMED", "broker": "New"}).status_code == 200


def test_the_form_cannot_make_a_deal_on_a_region_its_table_does_not_have(api):
    sim = api.upload("form", ["US-TX-WS", "US-LA-WS"])
    layers = [{"layerCode": "A", "name": "A", "limit": 50, "attachment": 60, "depositPremium": 6}]
    for status in ("BOUND", "QUOTED"):
        res = api.create("bad", sim, status=status, regionPerils=["US-FL-WS"], layers=layers)
        assert res.status_code == 422 and "US-FL-WS" in res.json()["detail"], res.text[:300]
    for pairs in (["us-tx-ws"], ["US-TX-WS", "US-LA-WS"], ["ALL"], []):
        assert api.create("good", sim, regionPerils=pairs, layers=layers).status_code == 200, pairs
    assert api.client.get(ROLLUP).status_code == 200
    # The house catalogue is only a stand-in: a region it does not hold is a deal with no loss data.
    res = api.create("stand-in", "sim-synth-cat-v1-100k", regionPerils=["US-LA-WS"], layers=layers)
    assert res.status_code == 200, res.text[:300]
    unknown = res.json()["programmeId"]
    assert all(l["noLossData"] for l in api.client.get(f"/api/contracts/{unknown}/layers").json())
    res = api.create("half", "sim-synth-cat-v1-100k", regionPerils=["US-FL-WS", "US-LA-WS"], layers=layers)
    assert res.status_code == 422 and "US-LA-WS" in res.json()["detail"], res.text[:300]
    for url in (ROLLUP, "/api/optimizer/layers"):
        assert api.client.get(url).status_code == 200, url
    # Its own table is attached later: one that has the region prices it.
    assert api.client.put(f"/api/contracts/{unknown}", json={"simSetId": sim}).status_code == 200
    assert not any(l["noLossData"] for l in api.client.get(f"/api/contracts/{unknown}/layers").json())
    # The house industry table has no Louisiana key, so this deal cannot become an ILW.
    pid = api.create("switch", sim, regionPerils=["US-LA-WS"], layers=layers).json()["programmeId"]
    res = api.client.put(f"/api/contracts/{pid}", json={"structure": "ILW"})
    assert res.status_code == 422 and "US-LA-WS" in res.json()["detail"], res.text[:300]
    assert api.client.get(ROLLUP).status_code == 200


def test_optimizer_pages_never_hide_the_hedges_behind_a_faulty_deal(api):
    sim = api.upload("pages", ["US-TX-WS", "US-LA-WS"])
    faulty = api.create("AAA", sim, graph=api.graph(sim, pairs=["US-TX-WS"])).json()["programmeId"]
    hedge = {"direction": "EXTERNAL_RETRO", "structure": "OCC_XL", "regionPerils": [], "portfolioSnapshotDate": "2027-06-01"}
    for name, status in (("held", "BOUND"), ("offered", "QUOTED")):
        res = api.create(name, "sim-synth-cat-v1-100k", status=status, **hedge)
        assert res.status_code == 200, res.text[:300]

    def page(offset: int):
        return api.client.get(f"/api/optimizer/candidates?view=UNADJUSTED&limit=1&offset={offset}")

    offsets = (0, 1)
    for offset in offsets:
        body = page(offset).json()
        assert any("held" in l["programmeName"] for l in body["inForceHedgeLayers"]), body["inForceHedgeLayers"]
        assert any("offered" in l["programmeName"] for l in body["openHedgeLayers"]), body["openHedgeLayers"]
    api.poke(faulty, "REGION_PERIL_FILTER", regionPerils=["US-ZZ-WS"])
    for offset in offsets:
        res = page(offset)
        assert res.status_code == 422 and faulty in res.json()["detail"], res.text[:300]


# ───────────────────────── 5. ILW: quote and book ─────────────────────────


@pytest.mark.parametrize(
    ("kind", "trigger", "exhaust", "asked", "kept"),
    [
        ("BINARY", 30.0, None, ["US-FL-WS"], ["US-FL-WS"]),
        ("SECOND_EVENT", 10.0, None, ["US-FL-WS", "US-TX-WS"], ["US-FL-WS", "US-TX-WS"]),
        ("PRO_RATA", 20.0, 90.0, ["US-FL-WS"], ["US-FL-WS"]),
        ("AGGREGATE", 20.0, 90.0, ["US-FL-WS"], ["US-FL-WS"]),
        ("PRO_RATA", 20.0, 90.0, ["US-ALL-WS"], ["US-FL-WS", "US-NE-WS", "US-SE-WS", "US-TX-WS"]),
    ],
)
def test_a_promoted_ilw_pays_what_was_quoted(api, kind, trigger, exhaust, asked, kept):
    from app.engine.sim_generator import rp_keys_for
    from app.main import SIM_STORE

    index = SIM_STORE.get_yelt("ind-synth-cat-v1-100k")
    names = list(rp_keys_for(index))
    wanted = [i for i, k in enumerate(names) if k in kept]
    rows = [
        (t, e, d, "", x) for t, e, d, k, x in zip(
            index.trial_ids.tolist(), index.event_ids.tolist(), index.day_of_year.tolist(), index.rp_ids.tolist(),
            index.losses.tolist())
        if k in wanted
    ]
    want = ilw_mean(occurrences(rows), index.num_trials, kind, trigger, exhaust, 20.0)
    assert want > 0.1
    body = {"regionPerils": asked, "triggerType": kind, "triggerBn": trigger, "exhaustionBn": exhaust, "limitM": 20, "rol": 0.2}
    quote = api.client.post("/api/ilw/price", json=body)
    assert quote.json()["expectedLossM"] == pytest.approx(want, abs=1e-3)
    booked = api.client.post("/api/ilw/promote", json=body)
    assert booked.status_code == 200, booked.text[:300]
    pid = booked.json()["programmeId"]
    api.made.append(pid)
    assert sorted(booked.json()["regionPerils"]) == kept
    option = next(n for n in api.stored_graph(pid)["nodes"] if n["nodeType"] == "ILW_OPTION")
    assert option["params"]["triggerType"] == kind
    run = api.client.post(f"/api/programmes/{pid}/evaluate", json={})
    assert run.status_code == 200, run.text[:300]
    got = next(r["el"] for r in run.json()["views"]["UNADJUSTED"] if r["nodeId"] == option["nodeId"])
    assert got == pytest.approx(want, abs=1e-3)


def test_an_ilw_the_book_cannot_hold_is_refused(api):
    res = api.create("odd", "", structure="ILW", regionPerils=["US-FL-WS"], ilwSpec={"triggerType": "THIRD_EVENT"})
    assert res.status_code == 422 and "THIRD_EVENT" in res.json()["detail"]
    own = api.upload("index", ["US-TX-WS", "US-LA-WS"])
    for asked in (["US-ALL-WS"], ["US-TX-WS"]):
        res = api.client.post("/api/ilw/promote", json={"industrySimSetId": own, "regionPerils": asked, "triggerBn": 30})
        assert res.status_code == 422 and own in res.json()["detail"], res.text[:300]
    res = api.client.post("/api/ilw/promote", json={"regionPerils": ["US-ZZ-WS"], "triggerBn": 30})
    assert res.status_code == 422 and "US-ZZ-WS" in res.json()["detail"]


# ───────────────────────── 6. US-ALL-<peril> ─────────────────────────

FLORIDA = region("FLORIDA", ["US-FL"])
BARE_GULF = region("GULF", ["TX", "LA"])


@pytest.mark.parametrize(
    ("regions", "keys", "in_us"),
    [
        # The map lists Florida only. The other states still count, LA (also Laos) among them.
        ([FLORIDA], ["US-FL-WS", "TX-WS", "LA-WS"], ["US-FL-WS", "TX-WS", "LA-WS"]),
        ([FLORIDA], ["US-FL-WS", "US-TX-WS", "US-LA-WS", "JP-TY-WS"], ["US-FL-WS", "US-TX-WS", "US-LA-WS"]),
        ([FLORIDA], ["tx-ws", "la-ws", "SE-WS", "FL-TRI-WS", "CA-BC-WS", "EU-DE-WS"], ["tx-ws", "la-ws", "SE-WS", "FL-TRI-WS"]),
        # The region says US and lists its states without the prefix.
        ([BARE_GULF], ["US-FL-WS", "GULF-WS", "JP-TY-WS"], ["US-FL-WS", "GULF-WS"]),
        ([BARE_GULF], ["US-FL-WS", "TX-WS", "LA-WS"], ["US-FL-WS", "TX-WS", "LA-WS"]),
        ([BARE_GULF], ["US-FL-WS", "LA-WS", "FR-WS"], ["US-FL-WS", "LA-WS"]),
        # The country of the map is typed by hand.
        ([region("GULF", ["TX", "LA"], "United States")], ["US-FL-WS", "GULF-WS", "TX-WS"], ["US-FL-WS", "GULF-WS", "TX-WS"]),
        # Bare areas of another country that look like states do not turn that country into the US.
        ([region("OZ", ["WA", "NSW"], "AU")], ["US-FL-WS", "WA-WS", "OZ-WS"], ["US-FL-WS"]),
        # No map at all.
        ([], ["US-FL-WS", "TX-WS", "GA-WS", "JP-TY-WS"], ["US-FL-WS", "TX-WS", "GA-WS"]),
    ],
)
@pytest.mark.parametrize("kind", ["BINARY", "PRO_RATA", "SECOND_EVENT", "AGGREGATE"])
def test_us_all_means_every_us_key_in_either_spelling(regions, keys, in_us, kind):
    years = 300
    rows = random_rows(years, 21, keys, first_event=1)
    index = table(rows, years, "n3-index", keys)
    want = ilw_mean(occurrences([r for r in rows if r[3] in in_us]), years, kind, 40.0, 80.0, 10.0)
    request = IlwPriceRequest(
        region_perils=["US-ALL-WS"], trigger_type=IlwTriggerType(kind), trigger_bn=40.0,
        exhaustion_bn=80.0 if kind in ("PRO_RATA", "AGGREGATE") else None, limit_m=10.0,
    )
    with region_map(*regions):
        paid, _attach, _exhaust = evaluate_ilw_trial_payouts(index, request)
    assert float(np.mean(paid)) == pytest.approx(want, abs=1e-9)


@pytest.mark.parametrize(
    ("regions", "keys", "named"),
    [
        ([FLORIDA], ["US-FL-WS", "GULF-WS"], "GULF-WS"),
        ([FLORIDA], ["US-FL-WS", "LA-WS"], "LA-WS"),  # Louisiana or Laos: nothing else in the table says
        ([FLORIDA], ["US-FL-WS", "TX-WS", "FR-WS", "DE-WS"], "DE-WS"),  # Delaware or Germany
        ([FLORIDA], ["US-FL-WS", "PR-WS"], "PR-WS"),
        ([FLORIDA], ["US-FL-WS", "NA-WS"], "NA-WS"),
        ([region("GULF", ["LA", "AL"], "")], ["US-FL-WS", "GULF-WS"], "GULF-WS"),
        ([region("GULF", ["US-TX", "MX-TAM"])], ["US-FL-WS", "GULF-WS"], "GULF-WS"),
        ([region("GULF", ["TX", "LA"], "North America")], ["US-FL-WS", "GULF-WS"], "GULF-WS"),
    ],
)
def test_us_all_names_a_key_it_cannot_place(regions, keys, named):
    index = table(random_rows(50, 22, keys, first_event=1), 50, "n3-unclear", keys)
    with region_map(*regions), pytest.raises(UnknownRegionPerilError, match=named):
        evaluate_ilw_trial_payouts(index, IlwPriceRequest(region_perils=["US-ALL-WS"], trigger_bn=40.0, limit_m=10.0))


def test_us_all_works_for_any_peril():
    keys = ["US-CA-EQ", "WA-EQ", "JP-KANTO-EQ", "US-FL-WS"]
    rows = random_rows(200, 23, keys, first_event=1)
    index = table(rows, 200, "n3-quake", keys)
    want = ilw_mean(occurrences([r for r in rows if r[3] in keys[:2]]), 200, "BINARY", 30.0, None, 10.0)
    with region_map(FLORIDA):
        request = IlwPriceRequest(region_perils=["us-all-eq"], trigger_bn=30.0, limit_m=10.0)
        assert float(np.mean(evaluate_ilw_trial_payouts(index, request)[0])) == pytest.approx(want, abs=1e-9)
        with pytest.raises(UnknownRegionPerilError, match="US-ALL-FL matches no key"):
            request.region_perils = ["US-ALL-FL"]
            evaluate_ilw_trial_payouts(index, request)
