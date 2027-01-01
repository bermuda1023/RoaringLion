"""Round 2 (F-026, m5): one deal, one set of numbers on every book surface, and the ILW pricer.

Every money figure is compared with a plain Python reference in this file. The references
read only the rows the test typed and never call the code under test.

An occurrence is the set of rows that share (trial, event id), on whatever day. A repeat hit of an
event in one year has its own (tagged) event id, so it is another occurrence.
"""

from __future__ import annotations

import csv
import io
import re
import uuid

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine import deal_analytics as da
from app.engine.ilw import evaluate_ilw_trial_payouts, price_ilw_with_portfolio_hedge
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_portfolio_rollup, evaluate_programme_dag
from app.main import CONTRACT_STORE, SIM_STORE, app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import (
    ContractDirection,
    IlwTriggerType,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.models.phase1 import IlwPriceRequest
from app.services.currency import CurrencyError, currency_from_values
from app.services.lineage import LineageRegistry
from app.services.portfolio_snapshot import compute_unl_portfolio_events
from app.services.region_taxonomy import (
    RegionDefinition,
    RegionTaxonomyConfig,
    bind_region_taxonomy,
    reset_region_taxonomy_binding,
)

client = TestClient(app)
TAG = uuid.uuid4().hex[:6]
RAW = ViewOfRisk.UNADJUSTED
# The plan rates, typed here by hand: US dollars for one unit.
USD_PER = {"USD": 1.0, "GBP": 1.27, "EUR": 1.09, "JPY": 0.0067}

Row = tuple[int, int, int, str, float]  # trial, event id, day, region-peril, loss


# ---------------------------------------------------------------------------
# References: plain Python on the typed rows
# ---------------------------------------------------------------------------


def occurrences(rows: list[Row], keep: set[str] | None = None, rate: float = 1.0) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = {}
    for trial, event, _day, key, loss in rows:
        if keep is None or key in keep:
            out[(trial, event)] = out.get((trial, event), 0.0) + loss * rate
    return out


def xl(value: float, limit: float, attachment: float) -> float:
    return min(max(value - attachment, 0.0), limit)


def layer_el(rows: list[Row], n: int, limit: float, attachment: float, rate: float = 1.0) -> float:
    return sum(xl(v, limit, attachment) for v in occurrences(rows, rate=rate).values()) / n


def random_rows(n: int, seed: int, keys: list[str], *, first_event: int, repeat: bool = True) -> list[Row]:
    """Several storms a year, one row per region hit. Some storms hit again on another day."""
    rng = np.random.default_rng(seed)
    rows: list[Row] = []
    event = first_event
    for trial in range(1, n + 1):
        for _ in range(int(rng.poisson(1.3))):
            event += 1
            days = [int(rng.integers(1, 180))]
            if repeat and rng.random() < 0.35:
                days.append(int(rng.integers(181, 365)))
            for day in days:
                total = float(rng.gamma(1.2, 60.0))
                share = rng.dirichlet(np.ones(len(keys)))
                rows += [(trial, event, day, key, round(float(total * s), 4)) for key, s in zip(keys, share)]
    return rows


# ---------------------------------------------------------------------------
# Small builders
# ---------------------------------------------------------------------------


def table(rows: list[Row], n: int, sim: str, *, currency: str = "USD", keys: list[str] | None = None) -> YeltTable:
    keys = keys or sorted({r[3] for r in rows})
    rows = sorted(rows, key=lambda r: (r[0], r[2], r[1]))
    return YeltTable(
        sim_set_id=sim,
        name=sim,
        event_catalog_id=f"cat-{sim}",
        num_trials=n,
        currency=currency,
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32),
        event_ids=np.array([r[1] for r in rows], dtype=np.uint64),
        day_of_year=np.array([r[2] for r in rows], dtype=np.uint16),
        rp_ids=np.array([keys.index(r[3]) for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows], dtype=np.float64),
        content_hash=f"m5-{sim}-{currency}-{len(rows)}-{sum(r[4] for r in rows):.6f}",
        region_peril_keys=list(keys),
    )


def node(node_id: str, kind: NodeType, **params) -> GraphNodeSpec:
    return GraphNodeSpec(node_id=node_id, node_type=kind, label=node_id, params=params)


def occ(node_id: str, limit: float, attachment: float, premium: float, **more) -> GraphNodeSpec:
    terms = dict(
        occLimit=limit, occAttachment=attachment, placedShare=1.0, depositPremium=premium, reinstatementsUnlimited=True
    )
    return node(node_id, NodeType.OCC_XL, **{**terms, **more})


def deal(
    pid: str,
    nodes: list[GraphNodeSpec],
    edges: list[tuple[str, str]],
    *,
    sim: str,
    currency: str = "USD",
    hedge: bool = False,
    status: ProgrammeStatus = ProgrammeStatus.BOUND,
    regions: list[str] | None = None,
) -> ProgrammeDeal:
    layer = next(n for n in nodes if n.node_type in (NodeType.OCC_XL, NodeType.ILW_OPTION))
    limit = float(layer.params.get("occLimit") or layer.params.get("limit") or 0.0)
    premium = float(layer.params.get("depositPremium") or 0.0)
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=f"Cedent {pid}",
        programme_name=f"Programme {pid}",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=ContractDirection.EXTERNAL_RETRO if hedge else ContractDirection.ASSUMED,
        structure=StructureType.OCC_XL,
        sim_set_id=sim,
        uplift_set=UpliftSet(uplift_set_id="none", name="none"),
        graph=GraphSpec(
            graph_id=f"g-{pid}",
            name=pid,
            nodes=nodes,
            edges=[GraphEdgeSpec(edge_id=f"{pid}-{a}-{b}", source=a, target=b) for a, b in edges],
        ),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=premium,
        limit=limit,
        rol=premium / limit if limit else 0.0,
        brokerage_pct=0.0,
        collateral_required=0.0,
        currency=currency,
        region_perils=list(regions or []),
        perils=[PerilCode.WS],
    )


def simple(pid: str, sim: str, limit: float, attachment: float, premium: float, **kw) -> ProgrammeDeal:
    return deal(
        pid,
        [node(f"src-{pid}", NodeType.LOSS_SOURCE), occ(f"xl-{pid}", limit, attachment, premium)],
        [(f"src-{pid}", f"xl-{pid}")],
        sim=sim,
        **kw,
    )


def rollup(programmes, master, tables=None, *, capital: float = 500.0, everyone=None, resolver=None, **kw):
    return evaluate_portfolio_rollup(
        portfolio_id=f"m5-{uuid.uuid4().hex[:6]}",
        portfolio_name="m5",
        programmes=programmes,
        yelt=master,
        view=RAW,
        total_capital=capital,
        lineage=LineageRegistry(persist=False),
        all_programmes={p.programme_id: p for p in (everyone or programmes)},
        yelt_by_sim_id=tables or {},
        portfolio_unl_resolver=resolver,
        **kw,
    )


# ---------------------------------------------------------------------------
# 1. A deal on its own uploaded table: one answer on every surface
# ---------------------------------------------------------------------------

OWN_LINE = 0.4
OWN = {"limit": 50.0, "attachment": 80.0, "premium": 6.0, "brokerage": 0.10}


def _drop(pid: str) -> None:
    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.main import _sync_memory_aliases

    with get_session() as db:
        record = db.get(ContractRecord, pid)
        if record is not None:
            db.delete(record)
            db.commit()
    _sync_memory_aliases()


def _ok(response) -> dict:
    assert response.status_code == 200, response.text[:400]
    return response.json()


def _upload(name: str, rows: list[Row], n: int, currency: str | None = "USD") -> str:
    body = "trial_id,event_id,loss_amount,day,region_peril_key\n" + "".join(
        f"{t},{e},{loss},{d},{key}\n" for t, e, d, key, loss in rows
    )
    data = {
        "name": f"{name} {TAG}",
        "num_trials": str(n),
        "loss_col": "loss_amount",
        "day_col": "day",
        "region_peril_col": "region_peril_key",
        "loss_unit": "USD_M",
    }
    if currency:
        data["currency"] = currency
    return _ok(
        client.post("/api/sim-sets/ingest/yelt", files={"file": ("t.csv", body.encode(), "text/csv")}, data=data)
    )["simSetId"]


def _create(name: str, sim: str, *, line: float = 1.0, currency: str = "USD", status: str = "BOUND") -> str:
    ids = {k: f"{k}-{name}-{TAG}" for k in ("src", "xl", "px")}
    body = {
        "cedentName": f"M5 {name} {TAG}",
        "programmeName": f"M5 {name}",
        "status": status,
        "office": "BDA",
        "direction": "ASSUMED",
        "structure": "OCC_XL",
        "currency": currency,
        "limit": OWN["limit"],
        "attachment": OWN["attachment"],
        "depositPremium": OWN["premium"],
        "rol": OWN["premium"] / OWN["limit"],
        "regionPerils": ["US-GA-WS", "US-AL-WS"],
        "perils": ["WS"],
        "simSetId": sim,
        "writtenLine": line,
        "signedLine": line,
        "treatyYear": 2027,
        "brokeragePct": OWN["brokerage"],
        "graph": {
            "graphId": f"g-{name}-{TAG}",
            "name": name,
            "nodes": [
                {"nodeId": ids["src"], "nodeType": "LOSS_SOURCE", "label": "src", "params": {"simSetId": sim}},
                {
                    "nodeId": ids["xl"],
                    "nodeType": "OCC_XL",
                    "label": "xl",
                    "params": {
                        "occLimit": OWN["limit"],
                        "occAttachment": OWN["attachment"],
                        "placedShare": line,
                        "depositPremium": OWN["premium"],
                        "reinstatementsUnlimited": True,
                    },
                },
                {"nodeId": ids["px"], "nodeType": "PRICING_OUTPUT", "label": "px", "params": {}},
            ],
            "edges": [
                {"edgeId": f"a-{name}-{TAG}", "source": ids["src"], "target": ids["xl"]},
                {"edgeId": f"b-{name}-{TAG}", "source": ids["xl"], "target": ids["px"]},
            ],
        },
    }
    return _ok(client.post("/api/contracts", json=body))["programmeId"]


def test_own_table_deal_has_one_price_on_every_surface():
    from app.main import _compute_bound_gross_loss_vector

    n = 1000
    rows = random_rows(n, 77, ["US-GA-WS", "US-AL-WS"], first_event=700_000)
    el = OWN_LINE * layer_el(rows, n, OWN["limit"], OWN["attachment"])
    premium = OWN_LINE * OWN["premium"]
    brokerage = premium * OWN["brokerage"]
    profit = premium - brokerage - el
    assert el > 1.0
    # The fault this guards: the same layer on the house table has a very different loss.
    house = SIM_STORE.get_yelt("sim-synth-cat-v1-100k")
    _u, inverse = np.unique(
        np.stack([house.trial_ids, house.event_ids]).astype(np.int64), axis=1, return_inverse=True
    )
    on_house = np.clip(np.bincount(inverse.ravel(), weights=house.losses) - OWN["attachment"], 0.0, OWN["limit"])
    assert abs(OWN_LINE * on_house.sum() / house.num_trials - el) > 0.5

    statuses = ["BOUND"]
    book_url = "/api/portfolio/rollup?view=UNADJUSTED&totalCapital=160"
    before_book = _ok(client.get(book_url))
    before_base = _ok(client.post("/api/optimizer/baseline", json={"view": "UNADJUSTED", "includedStatuses": statuses}))
    before_ilw = _compute_bound_gross_loss_vector(RAW)

    pid = _create("own", _upload("own", rows, n), line=OWN_LINE)
    try:
        # Pricing page, and the dossier that quotes it.
        nodes = _ok(client.post(f"/api/programmes/{pid}/evaluate"))["views"]["UNADJUSTED"]
        price = next(x["pricing"] for x in nodes if x.get("pricing"))
        link = _ok(client.get(f"/api/contracts/{pid}/dossier"))["pricingLink"]
        assert link["programmeExpectedLoss"] == pytest.approx(el, abs=1e-4)
        assert link["programmeExpectedProfit"] == pytest.approx(profit, abs=1e-4)

        # Portfolio rollup, its CSV and its tear sheet.
        book = _ok(client.get(book_url))
        row = next(x for x in book["layerAllocations"] if x["programmeId"] == pid)
        assert book["grossPremium"] - before_book["grossPremium"] == pytest.approx(premium, abs=3e-4)
        assert book["expectedLoss"] - before_book["expectedLoss"] == pytest.approx(el, abs=3e-4)
        assert book["expectedProfit"] - before_book["expectedProfit"] == pytest.approx(profit, abs=5e-4)
        text = client.get("/api/exports/portfolio-csv?view=UNADJUSTED&totalCapital=160").text
        lines = list(csv.reader(io.StringIO(text)))
        head = next(x for x in lines if x[:1] == ["Programme ID"])
        printed = dict(zip(head, next(x for x in lines if x[:1] == [pid])))
        sheet = client.get("/api/exports/portfolio-tearsheet?view=UNADJUSTED&totalCapital=160").text
        cells = re.findall(r"<td[^>]*>(.*?)</td>", re.search(rf"<tr><td>M5 own {TAG}</td>.*?</tr>", sheet, re.S).group(0))
        for want in (f"${premium:.2f}m", f"${brokerage:.2f}m", f"${el:.2f}m"):
            assert want in cells, (want, cells)
        assert any(f"{abs(profit):.2f}m" in cell and "-" in cell for cell in cells), cells

        # Business plan.
        plan = _ok(
            client.post("/api/business-plans/evaluate", json={"snapshotDate": "2027-01-15", "targetDate": "2027-01-15"})
        )
        plan_row = next(x for x in plan["comparison"]["portfolioA"]["layerAllocations"] if x["programmeId"] == pid)

        # Deal analytics at our line.
        line = _ok(client.get(f"/api/programmes/{pid}/deal-analytics"))["views"]["UNADJUSTED"]["programmeLine"]

        for name, got in {
            "pricing page": (price["expectedLoss"], price["ourPremium"], price["brokerage"], price["expectedProfit"]),
            "rollup": (row["el"], row["premium"], row["brokerage"], row["expectedProfit"]),
            "csv": tuple(float(printed[k]) for k in ("EL ($M)", "Premium ($M)", "Brokerage ($M)", "Expected Profit ($M)")),
            "business plan": (plan_row["el"], plan_row["premium"], plan_row["brokerage"], plan_row["expectedProfit"]),
            "deal analytics": (line["expectedLoss"], line["premium"], line["brokerage"], line["expectedProfit"]),
        }.items():
            assert got == pytest.approx((el, premium, brokerage, profit), abs=2e-4), name

        # Optimizer: the baseline of the book, the full layer list and one searched page.
        base = _ok(client.post("/api/optimizer/baseline", json={"view": "UNADJUSTED", "includedStatuses": statuses}))
        assert base["expectedLossM"] - before_base["expectedLossM"] == pytest.approx(el, abs=3e-3)
        assert base["expectedProfitM"] - before_base["expectedProfitM"] == pytest.approx(profit, abs=3e-3)
        every = _ok(client.get("/api/optimizer/layers?view=UNADJUSTED&includedStatuses=BOUND"))
        page = _ok(client.get(f"/api/optimizer/candidates?view=UNADJUSTED&includedStatuses=BOUND&search=M5 own {TAG}"))
        for layers in (every if isinstance(every, list) else every["layers"], page["layers"]):
            item = next(x for x in layers if x["programmeId"] == pid)
            assert item["el1xM"] * OWN_LINE == pytest.approx(el, abs=2e-4)
            assert item["expectedProfit1xM"] * OWN_LINE == pytest.approx(profit, abs=2e-4)

        # The book an ILW is measured against.
        after_ilw = _compute_bound_gross_loss_vector(RAW)
        assert len(after_ilw) == len(before_ilw)
        assert after_ilw.mean() - before_ilw.mean() == pytest.approx(el, abs=1e-6)
        worst = np.sort(after_ilw)[::-1]
        ilw = _ok(
            client.post(
                "/api/ilw/price",
                json={"regionPerils": ["US-FL-WS"], "triggerType": "BINARY", "triggerBn": 40.0, "portfolioView": "UNADJUSTED"},
            )
        )
        assert ilw["grossPortfolioTvar250M"] == pytest.approx(worst[: len(worst) // 250].mean(), rel=1e-3)
    finally:
        _drop(pid)


# ---------------------------------------------------------------------------
# 2. The book snapshot a retro cover is priced on
# ---------------------------------------------------------------------------

STATES = ["US-AL-WS", "US-GA-WS"]


def _two_deal_book(n: int = 60):
    master_rows = random_rows(n, 5, ["US-FL-WS", "US-GA-WS"], first_event=10_000)
    own_rows = random_rows(n, 6, STATES, first_event=50_000)
    # One storm that both tables hold: same trial, event, day and region.
    shared = (3, 999, 200, "US-GA-WS")
    master_rows.append((*shared, 90.0))
    own_rows.append((*shared, 70.0))
    master, own = table(master_rows, n, "m5-master"), table(own_rows, n, "m5-own")
    a = simple("a", "m5-master", 60.0, 20.0, 5.0)
    b = simple("b", "m5-own", 40.0, 30.0, 4.0)
    return master_rows, own_rows, master, own, a, b


def _snapshot_reference(master_rows, own_rows) -> dict[tuple[int, int, int, str], float]:
    """Each deal's ceded loss by (trial, event, day, region). An occurrence's loss is spread on its rows."""
    want: dict[tuple[int, int, int, str], float] = {}
    for rows, limit, attachment in ((master_rows, 60.0, 20.0), (own_rows, 40.0, 30.0)):
        totals = occurrences(rows)
        for trial, event, day, key, loss in rows:
            total = totals[(trial, event)]
            paid = xl(total, limit, attachment) * loss / total if total else 0.0
            want[(trial, event, day, key)] = want.get((trial, event, day, key), 0.0) + paid
    return {k: v for k, v in want.items() if v > 1e-9}


def _book_resolver(programmes, master, tables):
    def resolve(_scope, view):
        return compute_unl_portfolio_events(programmes, master, view, yelt_by_sim_id=tables)

    return resolve


def test_snapshot_keeps_the_storms_of_a_year_apart():
    master_rows, own_rows, master, own, a, b = _two_deal_book()
    snapshot = compute_unl_portfolio_events([a, b], master, RAW, yelt_by_sim_id={"m5-own": own})
    events, _hash = snapshot
    rows = getattr(snapshot, "table", master)
    keys = rows.region_peril_keys
    got: dict[tuple[int, int, int, str], float] = {}
    for trial, event, day, rp, loss in zip(
        rows.trial_ids.tolist(), rows.event_ids.tolist(), rows.day_of_year.tolist(), rows.rp_ids.tolist(), events.tolist()
    ):
        if loss:
            got[(trial, event, day, keys[rp])] = got.get((trial, event, day, keys[rp]), 0.0) + loss
    want = _snapshot_reference(master_rows, own_rows)
    assert set(got) == set(want)
    for key, value in want.items():
        assert got[key] == pytest.approx(value, rel=1e-9), key
    assert max(sum(1 for k in want if k[0] == t) for t in range(1, 61)) >= 4  # several storms in one year


@pytest.mark.parametrize("hedge_table", ["m5-master", "m5-own"])
def test_retro_on_the_snapshot_is_priced_storm_by_storm_whatever_table_it_names(hedge_table):
    """A cover on our book reads the book. Its own loss file must not break or change that."""
    master_rows, own_rows, master, own, a, b = _two_deal_book()
    tables = {"m5-own": own}
    cover = deal(
        "cover",
        [node("pf", NodeType.PORTFOLIO_ROLLUP), occ("retro", 25.0, 35.0, 3.0)],
        [("pf", "retro")],
        sim=hedge_table,
        hedge=True,
    )
    totals: dict[tuple[int, int], float] = {}
    for (trial, event, _day, _key), value in _snapshot_reference(master_rows, own_rows).items():
        totals[(trial, event)] = totals.get((trial, event), 0.0) + value
    recovery = sum(xl(v, 25.0, 35.0) for v in totals.values()) / 60
    gross = layer_el(master_rows, 60, 60.0, 20.0) + layer_el(own_rows, 60, 40.0, 30.0)
    assert recovery > 0.5

    book = rollup([a, b, cover], master, tables, resolver=_book_resolver([a, b], master, tables))
    assert book.expected_hedge_recovery == pytest.approx(recovery, abs=1e-4)
    assert book.expected_loss == pytest.approx(gross - recovery, abs=2e-4)
    # The other deals keep their own numbers.
    by_pid = {r.programme_id: r for r in book.layer_allocations}
    assert by_pid["a"].el == pytest.approx(layer_el(master_rows, 60, 60.0, 20.0), abs=1e-4)
    assert by_pid["b"].el == pytest.approx(layer_el(own_rows, 60, 40.0, 30.0), abs=1e-4)
    # The largest storm of the book: the net occurrence curve takes each storm whole.
    worst_by_year = [0.0] * 60
    for (trial, _e), value in totals.items():
        worst_by_year[trial - 1] = max(worst_by_year[trial - 1], value - xl(value, 25.0, 35.0))
    point = next(p for p in book.ep_curve if p.return_period == 10)
    assert point.oep_tvar == pytest.approx(float(np.mean(sorted(worst_by_year)[::-1][:6])), abs=1e-3)


def test_hedge_that_reads_the_book_and_its_own_file_adds_both():
    """Two sources on two tables in one graph: each keeps its own rows."""
    master_rows, own_rows, master, own, a, b = _two_deal_book()
    tables = {"m5-own": own}
    cover = deal(
        "both",
        [
            node("pf", NodeType.PORTFOLIO_ROLLUP),
            node("file", NodeType.LOSS_SOURCE),
            occ("retro", 25.0, 35.0, 3.0),
            occ("plain", 20.0, 50.0, 1.0),
        ],
        [("pf", "retro"), ("file", "plain")],
        sim="m5-own",
        hedge=True,
    )
    _resp, vecs = evaluate_programme_dag(
        cover,
        own,
        LineageRegistry(persist=False),
        views=[RAW],
        portfolio_unl_resolver=_book_resolver([a, b], master, tables),
    )
    annual = vecs["annual"][RAW.value]
    totals: dict[tuple[int, int], float] = {}
    for (trial, event, _day, _key), value in _snapshot_reference(master_rows, own_rows).items():
        totals[(trial, event)] = totals.get((trial, event), 0.0) + value
    assert float(np.mean(annual["retro"])) == pytest.approx(sum(xl(v, 25.0, 35.0) for v in totals.values()) / 60, abs=1e-9)
    assert float(np.mean(annual["plain"])) == pytest.approx(layer_el(own_rows, 60, 20.0, 50.0), abs=1e-9)


def test_programme_whose_table_cannot_be_loaded_says_so_in_the_book():
    master_rows, _own_rows, master, _own, a, b = _two_deal_book()
    book = rollup([a, b], master, {})
    by_pid = {r.programme_id: r for r in book.layer_allocations}
    assert by_pid["a"].el == pytest.approx(layer_el(master_rows, 60, 60.0, 20.0), abs=1e-4)
    assert by_pid["b"].no_loss_data is True
    assert book.loss_data_incomplete is True
    assert any("could not be loaded" in line and "Programme b" in line for line in book.warnings)


# ---------------------------------------------------------------------------
# 3. ILW
# ---------------------------------------------------------------------------


def _ilw_reference(rows: list[Row], n: int, kind: str, trigger: float, exhaustion: float, cap: float) -> float:
    by_year: dict[int, list[float]] = {}
    for (trial, _event), value in occurrences(rows).items():
        by_year.setdefault(trial, []).append(value)
    paid = 0.0
    for storms in by_year.values():
        hits = [v for v in storms if v >= trigger]
        if kind == "BINARY":
            paid += cap if hits else 0.0
        elif kind == "SECOND_EVENT":
            paid += cap if len(hits) >= 2 else 0.0
        else:
            paid += min(cap, sum(cap * xl(v, exhaustion - trigger, trigger) / (exhaustion - trigger) for v in storms))
    return paid / n


@pytest.mark.parametrize("kind", ["BINARY", "PRO_RATA", "SECOND_EVENT"])
def test_ilw_counts_a_repeat_hit_as_two_occurrences_in_both_pricers(kind):
    # Distinct event IDs (e.g. bit-62 tagged repeat hits) count as two occurrences; same (trial, event_id) aggregates.
    hand = [
        (1, 1, 100, "US-FL-WS", 20.0), (1, 1, 100, "US-GA-WS", 10.0),  # 30, then repeat hit with distinct event ID: 30
        (1, (1 << 62) | 1, 250, "US-FL-WS", 30.0),
        (2, 2, 100, "US-FL-WS", 50.0), (2, (1 << 62) | 2, 200, "US-GA-WS", 50.0),  # both over a trigger of 40
        (3, 3, 100, "US-FL-WS", 45.0),
    ]
    n = 400
    for rows, years in ((hand, 4), (random_rows(n, 9, ["US-FL-WS", "US-GA-WS"], first_event=1), n)):
        index = table(rows, years, f"m5-index-{years}")
        want = _ilw_reference(rows, years, kind, 40.0, 80.0, 10.0)
        request = IlwPriceRequest(
            region_perils=["US-ALL-WS"],
            trigger_type=IlwTriggerType(kind),
            trigger_bn=40.0,
            exhaustion_bn=80.0 if kind == "PRO_RATA" else None,
            limit_m=10.0,
        )
        paid, _attach, _exhaust = evaluate_ilw_trial_payouts(index, request)
        assert float(np.mean(paid)) == pytest.approx(want, abs=1e-9)
        option = node(
            "ilw", NodeType.ILW_OPTION, trigger=40.0, exhaustion=80.0, limit=10.0, placedShare=1.0,
            depositPremium=1.0, triggerType=kind,
        )
        graph_deal = deal(
            "ilw", [node("idx", NodeType.INDUSTRY_INDEX_SOURCE), option], [("idx", "ilw")], sim=index.sim_set_id
        )
        _resp, vecs = evaluate_programme_dag(
            graph_deal, index, LineageRegistry(persist=False), views=[RAW], industry_yelt=index
        )
        assert float(np.mean(vecs["annual"][RAW.value]["ilw"])) == pytest.approx(want, abs=1e-9)


def test_us_all_ws_finds_firm_regions_and_refuses_a_key_it_cannot_place():
    n = 300
    rows = random_rows(n, 4, ["US-FL-WS", "GULF-WS", "JP-TY-WS"], first_event=1)
    index = table(rows, n, "m5-grouped")
    request = IlwPriceRequest(region_perils=["US-ALL-WS"], trigger_bn=40.0, limit_m=10.0)
    us_only = [r for r in rows if r[3] != "JP-TY-WS"]
    want = _ilw_reference(us_only, n, "BINARY", 40.0, 80.0, 10.0)
    florida = _ilw_reference([r for r in rows if r[3] == "US-FL-WS"], n, "BINARY", 40.0, 80.0, 10.0)
    assert want > florida + 0.2
    gulf = RegionTaxonomyConfig(
        active=True,
        regions=[RegionDefinition(region_code="GULF", label="Gulf", country="US", areas=["US-TX", "US-AL", "US-MS"])],
        source="saved",
        version=3,
    )
    token = bind_region_taxonomy(gulf)
    try:
        assert float(np.mean(evaluate_ilw_trial_payouts(index, request)[0])) == pytest.approx(want, abs=1e-9)
    finally:
        reset_region_taxonomy_binding(token)
    # No map: nobody can say whether GULF is in the US. That is an error, never a smaller price.
    with pytest.raises(ValueError, match="GULF-WS"):
        evaluate_ilw_trial_payouts(index, request)


def test_ilw_on_an_index_with_another_number_of_years_is_a_clear_error():
    index = table([(1, 1, 100, "US-FL-WS", 50.0)], 20, "m5-short")
    with pytest.raises(ValueError, match="number of years"):
        price_ilw_with_portfolio_hedge(
            req=IlwPriceRequest(region_perils=["US-FL-WS"]),
            ind_yelt=index,
            portfolio_gross_loss_by_trial=np.zeros(100),
            lineage=LineageRegistry(persist=False),
        )


# ---------------------------------------------------------------------------
# 4. Currency of the book
# ---------------------------------------------------------------------------


def _fx_book(other: str):
    n = 200
    rows = random_rows(n, 21, ["US-FL-WS", "US-GA-WS"], first_event=1)
    master = table(rows, n, "m5-fx")
    to_other = 1.0 / USD_PER[other]
    home = simple("home", "m5-fx", 60.0, 40.0, 6.0)
    away = simple("away", "m5-fx", 50.0 * to_other, 30.0 * to_other, 5.0 * to_other, currency=other)
    return n, rows, master, home, away, layer_el(rows, n, 60.0, 40.0), layer_el(rows, n, 50.0, 30.0)


@pytest.mark.parametrize("other", ["GBP", "JPY"])
def test_fund_capital_is_converted_for_a_book_in_one_other_currency(other):
    _n, _rows, master, _home, away, _el_home, el_away = _fx_book(other)
    twin = simple("twin", "m5-fx", 50.0, 30.0, 5.0)
    usd, alone = rollup([twin], master, capital=160.0), rollup([away], master, capital=160.0)
    assert usd.currency == "USD" and alone.currency == other
    assert alone.expected_loss * USD_PER[other] == pytest.approx(el_away, rel=1e-4, abs=2e-4)
    assert alone.total_capital == pytest.approx(160.0 / USD_PER[other], abs=1e-4)
    # Hand figures: collateral = limit less premium, on 160 of dollars.
    assert usd.capital_utilization_pct == pytest.approx(45.0 / 160.0 * 100.0, abs=0.01)
    assert alone.capital_utilization_pct == pytest.approx(45.0 / 160.0 * 100.0, abs=0.01)
    assert alone.mean_roc_pct == pytest.approx((5.0 - el_away) / 160.0 * 100.0, abs=0.01)
    assert alone.capital_exceeded is False


def test_gross_and_net_book_are_compared_in_one_currency():
    """A dollar cover on a sterling book: the net book is in dollars, so the gross book must be too."""
    from app.engine.slice_runner import evaluate_portfolio_hedge_comparison

    n, rows, master, _home, away, _el_home, el_away = _fx_book("GBP")
    cover = simple("cover", "m5-fx", 20.0, 60.0, 2.0, hedge=True)
    both = evaluate_portfolio_hedge_comparison(
        portfolio_id="m5-gross-net",
        portfolio_name="m5",
        programmes=[away, cover],
        yelt=master,
        view=RAW,
        total_capital=160.0,
        lineage=LineageRegistry(persist=False),
        all_programmes={"away": away, "cover": cover},
    )
    assert both.without_hedges.currency == both.with_hedges.currency == "USD"
    assert both.without_hedges.expected_loss == pytest.approx(el_away, abs=2e-4)
    assert both.with_hedges.expected_loss == pytest.approx(el_away - layer_el(rows, n, 20.0, 60.0), abs=3e-4)


def test_rollup_records_every_conversion_and_every_guess():
    from app.services.exports import build_portfolio_csv, build_portfolio_tearsheet_html

    _n, rows, master, home, away, *_ = _fx_book("EUR")
    unknown = table(rows, 200, "m5-unknown", currency="XXX")
    guess = simple("guess", "m5-unknown", 50.0, 30.0, 5.0, currency="EUR")
    typed = deal(
        "typed",
        [node("s", NodeType.LOSS_SOURCE), node("fx", NodeType.FX_CONVERSION, fxRate=0.5), occ("l", 50.0, 30.0, 5.0)],
        [("s", "fx"), ("fx", "l")],
        sim="m5-fx",
        currency="EUR",
    )
    book = rollup([home, away, guess, typed], master, {"m5-unknown": unknown})
    hashes = book.manifest.input_hashes
    assert hashes["away:fx_conversion"] == "USD->EUR@0.917431"
    assert "0.5" in hashes["typed:fx_node:fx"] and "typed on the node" in hashes["typed:fx_node:fx"]
    assert hashes["guess:loss_table_currency"].startswith("ASSUMED EUR")
    assert not any(k.startswith("home:") for k in hashes)
    warning = next(line for line in book.warnings if "does not state its currency" in line)
    assert "Programme guess" in warning
    assert warning in next(x[1] for x in csv.reader(io.StringIO(build_portfolio_csv(book))) if x[:1] == ["Check"])
    assert "does not state its currency" in build_portfolio_tearsheet_html(book)


def _linked_pair(model_ccy: str, owner_ccy: str):
    """A layer owned by one programme and priced on another programme's graph, in another currency."""
    n = 200
    rows = random_rows(n, 33, ["US-FL-WS"], first_event=1)
    master = table(rows, n, "m5-link")
    limit, attachment, premium = 50.0, 40.0, 10.0
    to_model, to_owner = 1.0 / USD_PER[model_ccy], 1.0 / USD_PER[owner_ccy]
    terms = dict(reinstatementsUnlimited=False, reinstatements=2, ripRate=1.0)
    model = deal(
        "model",
        [
            node("src-m", NodeType.LOSS_SOURCE),
            occ("xl-m", limit * to_model, attachment * to_model, premium * to_model, **terms),
            node("px-m", NodeType.PRICING_OUTPUT, contractId="owner", layerNodeId="xl-o"),
        ],
        [("src-m", "xl-m"), ("xl-m", "px-m")],
        sim="m5-link",
        currency=model_ccy,
        status=ProgrammeStatus.QUOTED,
    )
    owner = deal(
        "owner",
        [node("src-o", NodeType.LOSS_SOURCE), occ("xl-o", limit * to_owner, attachment * to_owner, premium * to_owner, **terms)],
        [("src-o", "xl-o")],
        sim="m5-link",
        currency=owner_ccy,
        status=ProgrammeStatus.QUOTED,
    )
    by_year: dict[int, float] = {}
    for (trial, _e), value in occurrences(rows).items():
        by_year[trial] = by_year.get(trial, 0.0) + xl(value, limit, attachment)
    el = sum(min(v, 3 * limit) for v in by_year.values()) / n
    rip = sum(min(v, 2 * limit) / limit * premium for v in by_year.values()) / n
    return master, model, owner, el, rip, premium


@pytest.mark.parametrize("model_ccy,owner_ccy", [("USD", "USD"), ("USD", "JPY"), ("JPY", "GBP"), ("GBP", "USD")])
def test_linked_layer_in_another_currency_has_one_profit(model_ccy, owner_ccy):
    from app.engine.optimizer import list_optimizable_layers

    master, model, owner, el, rip, premium = _linked_pair(model_ccy, owner_ccy)
    assert rip > 0.3
    items = list_optimizable_layers(
        programmes=[model, owner], yelt=master, ind_yelt=master, view=RAW, target_currency="USD"
    )
    item = next(x for x in items if x.programme_id == "owner")
    assert item.currency == "USD"
    assert item.el_1x_m == pytest.approx(el, rel=1e-4, abs=2e-4)
    assert item.expected_profit_1x_m == pytest.approx(premium + rip - el, rel=1e-4, abs=3e-4)


def test_optimizer_list_shows_one_money_whatever_is_on_the_page():
    from app.engine.optimizer import list_optimizable_layers

    _n, _rows, master, home, away, _el_home, el_away = _fx_book("JPY")
    for page in ([home, away], [away]):
        item = next(
            x
            for x in list_optimizable_layers(programmes=page, yelt=master, ind_yelt=master, view=RAW, target_currency="USD")
            if x.programme_id == "away"
        )
        assert (item.limit_1x_m, item.premium_1x_m) == pytest.approx((50.0, 5.0), abs=1e-3)
        assert item.el_1x_m == pytest.approx(el_away, rel=1e-4, abs=2e-4)


def test_optimizer_capital_of_a_mixed_book_is_converted_and_summed():
    """One sterling deal used to turn the whole book's capital and limits into zero."""
    url = "/api/optimizer/candidates?view=UNADJUSTED&includedStatuses=BOUND&limit=1&search=no-such-deal"
    before = _ok(client.get(url))
    pid = _create("mixed-gbp", "sim-synth-cat-v1-100k", line=OWN_LINE, currency="GBP")
    try:
        after = _ok(client.get(url))
    finally:
        _drop(pid)
    assert before["currency"] == after["currency"] == "USD"
    assert before["universeDeployedCapitalM"] > 100.0
    added = (OWN["limit"] - OWN["premium"]) * OWN_LINE * USD_PER["GBP"]
    assert after["universeDeployedCapitalM"] - before["universeDeployedCapitalM"] == pytest.approx(added, abs=0.02)
    assert after["universeMaxLayerLimit1xM"] == before["universeMaxLayerLimit1xM"] > 0.0


def test_ilw_price_route_answers_422_for_an_index_with_another_number_of_years():
    sim = _upload("short index", [(1, 1, 100, "US-FL-WS", 50.0)], 20)
    answer = client.post("/api/ilw/price", json={"industrySimSetId": sim, "regionPerils": ["US-FL-WS"]})
    assert answer.status_code == 422 and "number of years" in answer.text


def test_largest_storm_basis_and_allocation_are_in_the_book_currency():
    """The optimizer's occurrence vectors and the gross/net allocation, on a mixed book."""
    from app.engine.allocation import RetroAllocationRequest, compute_gross_net_retro_allocation
    from app.engine.optimizer import OptimizerRequest, _build_vectors

    n, rows, master, home, away, el_home, el_away = _fx_book("GBP")
    holder: list[np.ndarray] = []
    request = OptimizerRequest(view=RAW, granularity="LAYER", include_retro_ilw_candidate=False)
    items, annual = _build_vectors([home, away], master, master, request, occurrence_holder=holder)
    largest = np.vstack(holder) if holder else None
    assert largest is not None
    at = next(i for i, x in enumerate(items) if x["programme_id"] == "away")
    worst = [0.0] * n
    for (trial, _e), value in occurrences(rows).items():
        worst[trial - 1] = max(worst[trial - 1], xl(value, 50.0, 30.0))
    np.testing.assert_allclose(largest[at], worst, rtol=1e-6, atol=1e-4)
    assert float(annual[at].mean()) == pytest.approx(el_away, rel=1e-6)

    split = compute_gross_net_retro_allocation(
        req=RetroAllocationRequest(view=RAW, retro_ilw_limit_m=0.0),
        programmes=[home, away],
        yelt=master,
        ind_yelt=master,
        lineage=LineageRegistry(persist=False),
    )
    assert split.currency == "USD"
    assert split.waterfall.gross_premium == pytest.approx(11.0, abs=1e-3)
    assert split.waterfall.expected_gross_loss == pytest.approx(el_home + el_away, abs=1e-3)


def test_retro_cover_and_largest_storm_of_an_own_table_deal_join_the_days_of_a_storm():
    """A USD cover against a GBP deal on its own state table, where one storm can hit on two days."""
    from app.services.model_yoy_ep import _largest_occurrence_total

    n = 150
    house_rows = random_rows(n, 1, ["US-FL-WS"], first_event=1)
    own_rows = random_rows(n, 2, STATES, first_event=80_000)
    house, own = table(house_rows, n, "m5-house"), table(own_rows, n, "m5-state")
    # The USD table is read by a GBP deal: every loss is converted, and the cover is in dollars.
    wide = simple("wide", "m5-state", 1e6, 0.0, 80.0, currency="GBP")
    cover = simple("cover", "m5-house", 30.0, 45.0, 5.0, hedge=True, status=ProgrammeStatus.QUOTED, regions=STATES)
    for book in ([wide, cover], [wide, cover, simple("usd", "m5-house", 50.0, 40.0, 5.0)]):
        body = da.build_deal_analytics(
            subject=wide,
            book=book,
            yelt=house,
            industry_yelt=None,
            all_programmes={p.programme_id: p for p in book},
            portfolio_unl_resolver=None,
            yelt_by_sim_id={"m5-state": own},
        )
        # The dollar losses come back to dollars, so the reference needs no rate for a mixed book.
        want = layer_el(own_rows, n, 30.0, 45.0)
        money = 1.0 if body.currency == "USD" else USD_PER[body.currency]
        assert body.views["UNADJUSTED"].current.covers[0].added_el_full * money == pytest.approx(want, abs=3e-4)
    biggest = max(occurrences(own_rows).values())
    by_day: dict[tuple[int, int, int], float] = {}
    for trial, event, day, _key, loss in own_rows:
        by_day[(trial, event, day)] = by_day.get((trial, event, day), 0.0) + loss
    assert biggest > max(by_day.values()) + 1.0  # the data can tell a storm from one of its days
    got = _largest_occurrence_total(own.losses, own.trial_ids, own.event_ids, own.day_of_year)
    assert got == pytest.approx(biggest, abs=1e-4)

    # Book occurrence curve of that deal alone.
    book = rollup([wide], house, {"m5-state": own}, target_currency="USD")
    worst = [0.0] * n
    for (trial, _e), value in occurrences(own_rows).items():
        worst[trial - 1] = max(worst[trial - 1], value)
    point = next(p for p in book.ep_curve if p.return_period == 10)
    assert point.oep_tvar == pytest.approx(float(np.mean(sorted(worst)[::-1][: n // 10])), rel=1e-4)


def test_business_plan_states_rows_and_totals_in_one_currency():
    from app.services.business_planning import BusinessPlanSpec, evaluate_business_plan

    pid = _create("plan-jpy", "sim-synth-cat-v1-100k", currency="JPY")
    try:
        contract = CONTRACT_STORE.get_contract(pid)
        house = SIM_STORE.get_yelt("sim-synth-cat-v1-100k")
        spec = BusinessPlanSpec(snapshot_date="2027-01-15", target_date="2027-01-15")
        for target in (None, "USD"):
            plan = evaluate_business_plan(
                spec,
                all_contracts=[contract],
                yelt=house,
                ind_yelt=SIM_STORE.get_yelt("ind-synth-cat-v1-100k"),
                lineage=LineageRegistry(persist=False),
                base_sim_id="sim-synth-cat-v1-100k",
                ind_sim_id="ind-synth-cat-v1-100k",
                target_currency=target,
            )
            row = plan.deals[0]
            rate = USD_PER["JPY"] if target == "USD" else 1.0
            assert row.currency == plan.comparison.portfolio_a.currency == (target or "JPY")
            assert row.deal_currency == "JPY"
            assert row.projected_our_premium_m == pytest.approx(OWN["premium"] * rate, abs=1e-4)
            assert row.projected_our_limit_m == pytest.approx(OWN["limit"] * rate, abs=1e-4)
            assert plan.comparison.portfolio_a.gross_premium == pytest.approx(OWN["premium"] * rate, abs=2e-4)
    finally:
        _drop(pid)


def test_live_drift_compares_bound_and_plan_on_one_table_and_in_one_currency():
    """Nothing renews before the target date, so the plan of a one-deal book is the book itself."""
    from types import SimpleNamespace

    from app.services.book_tables import book_yelts_for_deals
    from app.services.business_planning import evaluate_current_vs_planned_variance

    n = 1000
    rows = random_rows(n, 55, ["US-GA-WS", "US-AL-WS"], first_event=900_000)
    house_id = "sim-synth-cat-v1-100k"
    yen = _create("drift-jpy", _upload("drift", rows, n, currency="JPY"), currency="JPY")
    dollars = _create("drift-usd", house_id, status="QUOTED")
    try:
        contracts = [CONTRACT_STORE.get_contract(yen), CONTRACT_STORE.get_contract(dollars)]
        report = evaluate_current_vs_planned_variance(
            plan_store=SimpleNamespace(list_plans=lambda: []),
            contract_store=SimpleNamespace(list_contracts=lambda: contracts),
            yelt=SIM_STORE.get_yelt(house_id),
            industry_yelt=SIM_STORE.get_yelt("ind-synth-cat-v1-100k"),
            view=RAW,
            yelt_by_sim_id=book_yelts_for_deals(SIM_STORE, contracts, master_sim_id=house_id, base_sim_id=house_id),
        )
        # The book bound today holds yen only, the pipeline adds a dollar deal: all of it in dollars.
        el = layer_el(rows, n, OWN["limit"], OWN["attachment"]) * USD_PER["JPY"]
        premium = OWN["premium"] * USD_PER["JPY"]
        assert report.currency == "USD"
        assert report.current_bound.gross_premium_m == pytest.approx(premium, abs=1e-3)
        assert report.current_bound.expected_loss_m == pytest.approx(el, abs=1e-3)
        assert report.planned_target.gross_premium_m == pytest.approx(premium, abs=1e-3)
        assert report.planned_target.expected_loss_m == pytest.approx(el, abs=1e-3)
        row = next(r for r in report.deal_rows if r.programme_id == yen)
        assert row.currency == "USD"
        assert (row.current_our_gwp_m, row.planned_our_gwp_m) == pytest.approx((premium, premium), abs=1e-3)
        assert row.layers[0].our_limit_m == pytest.approx(OWN["limit"] * USD_PER["JPY"], abs=1e-3)
    finally:
        _drop(yen)
        _drop(dollars)


def test_currency_of_a_saved_deal_cannot_be_changed_in_silence():
    pid = _create("gbp", "sim-synth-cat-v1-100k", currency="GBP", status="QUOTED")
    try:
        version = CONTRACT_STORE.get_contract(pid).version
        for wanted in ("USD", "ZZZ", "XXX", ""):
            refused = client.put(f"/api/contracts/{pid}", json={"currency": wanted})
            assert refused.status_code == 422, (wanted, refused.text)
            assert "currency" in refused.text.lower()
        held = CONTRACT_STORE.get_contract(pid)
        assert (held.currency, held.version) == ("GBP", version)
        same = client.put(f"/api/contracts/{pid}", json={"currency": "GBP", "underwriter": "New Name"})
        assert same.status_code == 200 and same.json()["underwriter"] == "New Name"
    finally:
        _drop(pid)


def test_saved_node_table_keeps_the_doubt_about_its_currency():
    rows = [(1, 1, 100, "US-GA-WS", 120.0), (2, 2, 100, "US-GA-WS", 90.0)]
    sim = _upload("nocurrency", rows, 10, currency=None)
    pid = _create("nocurrency", sim, currency="EUR", status="QUOTED")
    try:
        saved = _ok(client.post(f"/api/programmes/{pid}/nodes/src-nocurrency-{TAG}/yelt/save", json={"name": "copy"}))
        assert saved["currency"] == "XXX" and saved["currencyStated"] is False
        assert any("does not state its currency" in line for line in saved["warnings"])
    finally:
        _drop(pid)


# ---------------------------------------------------------------------------
# 5. Text from users
# ---------------------------------------------------------------------------


def test_a_currency_code_is_escaped_in_the_tear_sheet():
    from app.services.exports import build_portfolio_tearsheet_html

    _n, _rows, master, home, *_ = _fx_book("GBP")
    book = rollup([home], master).model_copy(update={"currency": "<img src=x onerror=alert(1)>"})
    page = build_portfolio_tearsheet_html(book)
    assert "<img" not in page.lower()


def test_a_wrong_currency_column_gives_a_short_error():
    with pytest.raises(CurrencyError) as caught:
        currency_from_values([f"value-{i}" for i in range(5000)], what="The file")
    assert len(str(caught.value)) < 600
    assert "more" in str(caught.value)
