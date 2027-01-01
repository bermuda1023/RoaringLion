"""Round 3 (F-026, n1): fund capital and branch figures in one currency, and OEP misses named.

Every expected number comes from plain Python or numpy on rows typed in this file. Each event
hits two or three states, so one occurrence is several rows.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.engine.sim_generator import YeltTable
from app.main import CONTRACT_STORE, LINEAGE, SIM_STORE, app
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import ContractDirection, NodeType, PerilCode, ProgrammeStatus, StructureType, ViewOfRisk
from app.services import calc_dispatch
from app.services.branching import BranchOut, BranchService
from app.services.lineage import LineageRegistry

client = TestClient(app)
USD_PER = {"USD": 1.0, "EUR": 1.09, "GBP": 1.27, "JPY": 0.0067}  # the plan rates, typed by hand
STATES = ["US-FL-WS", "US-GA-WS", "US-SC-WS"]
N = 2000


def rows(seed: int, first_event: int, scale: float = 60.0, rate: float = 1.1):
    """(trial, event, day, state index, loss): each event is split over two or three states."""
    rng = np.random.default_rng(seed)
    out, event = [], first_event
    for trial in range(1, N + 1):
        for _ in range(int(rng.poisson(rate))):
            event += 1
            day, size = int(rng.integers(1, 366)), float(rng.gamma(1.2, scale))
            hit = rng.permutation(3)[: int(rng.integers(2, 4))]
            share = rng.dirichlet(np.ones(len(hit)))
            out += [(trial, event, day, int(s), size * float(w)) for s, w in zip(hit, share)]
    return sorted(out, key=lambda r: (r[0], r[2], r[1]))


def table(rs, currency: str = "USD") -> YeltTable:
    sid = f"sim-n1-{uuid.uuid4().hex[:8]}"
    return YeltTable(
        sim_set_id=sid, name=sid, event_catalog_id=sid, num_trials=N, currency=currency,
        trial_ids=np.array([r[0] for r in rs], dtype=np.uint32), event_ids=np.array([r[1] for r in rs], dtype=np.uint64),
        day_of_year=np.array([r[2] for r in rs], dtype=np.uint16), rp_ids=np.array([r[3] for r in rs], dtype=np.int32),
        losses=np.array([r[4] for r in rs]), content_hash=uuid.uuid4().hex, region_peril_keys=list(STATES),
    )


def annual(rs, limit: float, attachment: float) -> np.ndarray:
    """Year totals of an unlimited-reinstatement layer, on occurrence totals."""
    occ: dict[tuple[int, int, int], float] = {}
    for trial, event, day, _state, loss in rs:
        occ[(trial, event, day)] = occ.get((trial, event, day), 0.0) + loss
    year = np.zeros(N)
    for (trial, _event, _day), total in occ.items():
        year[trial - 1] += min(max(total - attachment, 0.0), limit)
    return year


def tvar_250(year: np.ndarray) -> float:
    return float(np.sort(year)[::-1][: N // 250].mean())


def deal(pid: str, sim: str, currency: str, limit: float, attachment: float, premium: float) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid, cedent_name=f"Cedent {pid}", programme_name=pid, treaty_year=2027, renewal_period="J27",
        office="BDA", underwriter="U", broker="B", status=ProgrammeStatus.BOUND, direction=ContractDirection.ASSUMED,
        structure=StructureType.OCC_XL, sim_set_id=sim, uplift_set=UpliftSet(uplift_set_id="none", name="none"),
        graph=GraphSpec(
            graph_id=f"g-{pid}", name=pid,
            nodes=[
                GraphNodeSpec(node_id=f"src-{pid}", node_type=NodeType.LOSS_SOURCE, label="src", params={}),
                GraphNodeSpec(node_id=f"xl-{pid}", node_type=NodeType.OCC_XL, label="xl", params={
                    "occLimit": limit, "occAttachment": attachment, "placedShare": 1.0, "depositPremium": premium,
                    "reinstatementsUnlimited": True,
                }),
            ],
            edges=[GraphEdgeSpec(edge_id=f"e-{pid}", source=f"src-{pid}", target=f"xl-{pid}")],
        ),
        written_line=1.0, signed_line=1.0, deposit_premium=premium, limit=limit, rol=premium / limit, brokerage_pct=0.0,
        collateral_required=0.0, currency=currency, region_perils=[], perils=[PerilCode.WS],
    )


def saved_deal(sim: str | None, currency: str, limit: float, attachment: float, premium: float, *, status="BOUND", scope=None) -> str:
    tag = uuid.uuid4().hex[:6]
    nodes = [("src", "LOSS_SOURCE", {"simSetId": sim} if sim else {})]
    if scope:
        nodes.append(("flt", "REGION_PERIL_FILTER", {"regionPerils": scope}))
    nodes.append(("xl", "OCC_XL", {
        "occLimit": limit, "occAttachment": attachment, "placedShare": 1.0, "depositPremium": premium,
        "reinstatementsUnlimited": True,
    }))
    nodes.append(("px", "PRICING_OUTPUT", {}))
    res = client.post("/api/contracts", json={
        "cedentName": f"N1 {tag}", "programmeName": f"n1 {currency} {tag}", "treatyYear": 2027, "renewalPeriod": "J27",
        "office": "BDA", "underwriter": "U", "broker": "B", "status": status, "direction": "ASSUMED", "structure": "OCC_XL",
        "currency": currency, "limit": limit, "attachment": attachment, "depositPremium": premium, "rol": premium / limit,
        "writtenLine": 1.0, "signedLine": 1.0, "brokeragePct": 0.0, "collateralRequired": 0.0, "simSetId": sim or "",
        "regionPerils": scope or STATES, "perils": ["WS"], "upliftSet": {"upliftSetId": "n", "name": "n", "rules": []},
        "graph": {
            "graphId": f"g-{tag}", "name": tag,
            "nodes": [{"nodeId": f"{a}-{tag}", "nodeType": t, "label": a, "params": p} for a, t, p in nodes],
            "edges": [{"edgeId": f"{a[0]}-{b[0]}-{tag}", "source": f"{a[0]}-{tag}", "target": f"{b[0]}-{tag}"}
                      for a, b in zip(nodes, nodes[1:])],
        },
    })
    assert res.status_code == 200, res.text
    SAVED.append(res.json()["programmeId"])
    return SAVED[-1]


SAVED: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def deals_removed_at_the_end():
    """Later test files read the whole book, so the deals saved here must not stay in it."""
    yield
    for pid in SAVED:
        res = client.delete(f"/api/contracts/{pid}", params={"purgeCompletely": True, "forceBound": True})
        assert res.status_code == 200, res.text
    SAVED.clear()


@pytest.fixture
def only(monkeypatch):
    """The book the routes see is only the deals named here."""
    real = CONTRACT_STORE.list_contracts

    def keep(*pids: str) -> None:
        monkeypatch.setattr(
            CONTRACT_STORE, "list_contracts", lambda *a, **k: [c for c in real(*a, **k) if c.programme_id in pids]
        )

    return keep


# ───────────────────────── fund capital on reverse stress and backtest ─────────────────────────


@pytest.mark.parametrize("currency", ["USD", "GBP", "JPY"])
def test_reverse_stress_and_backtest_read_fund_capital_in_dollars(only, currency):
    """A deal of 60 xs 30 for 8, in dollars, written in each currency. The answer is the same deal's."""
    k = 1.0 / USD_PER[currency]
    only(saved_deal(None, currency, 60.0 * k, 30.0 * k, 8.0 * k))
    # Target -15% of 200: the loss needed is 8 + 30 = 38, so the event is 68.
    stress = client.post("/api/scenarios/reverse-stress", json={
        "targetRocPct": -15, "totalCapital": 200, "seedRegionPeril": "US-FL-WS", "baseGroundUpM": 100.0 * k,
    }).json()
    assert stress["currency"] == currency
    assert stress["requiredMultiplier"] == pytest.approx(0.68, abs=2e-4)
    assert stress["resultingPortfolioLossM"] * USD_PER[currency] == pytest.approx(38.0, abs=1e-2)
    assert stress["resultingRocPct"] == pytest.approx(-15.0, abs=0.02)
    back = client.post("/api/backtest/matrix", json={"totalCapital": 200}).json()
    assert back["currency"] == currency
    assert back["baselineAvgRocPct"] == pytest.approx(8.0 / 200.0 * 100.0, abs=0.01)
    # The rollup of the same book, for the same number typed.
    book = client.get("/api/portfolio/rollup?view=UNADJUSTED&totalCapital=200").json()
    assert book["totalCapital"] * USD_PER[currency] == pytest.approx(200.0, rel=1e-6)


def test_stress_and_backtest_of_a_mixed_book_and_a_one_currency_branch_use_dollars(only):
    usd, gbp = saved_deal(None, "USD", 40.0, 20.0, 5.0), saved_deal(None, "GBP", 60.0, 30.0, 8.0)
    only(usd, gbp)
    branch = client.post("/api/branches", json={"name": "n1 gbp", "excludedProgrammeIds": [usd]}).json()["branchId"]
    back = client.post("/api/backtest/matrix", json={"totalCapital": 200, "branchId": branch}).json()
    assert back["currency"] == "USD"
    assert back["baselineAvgRocPct"] == pytest.approx((5.0 + 8.0 * 1.27) / 200.0 * 100.0, abs=0.01)
    assert back["branchAvgRocPct"] == pytest.approx(8.0 * 1.27 / 200.0 * 100.0, abs=0.01)


# ───────────────────────── branch diff ─────────────────────────


@pytest.fixture(scope="module")
def three_deals():
    """USD 70 xs 20, EUR 50 xs 25 and GBP 60 xs 30, each on its own state-level table."""
    terms = {"U": ("USD", 70.0, 20.0, 9.0), "E": ("EUR", 50.0, 25.0, 7.0), "G": ("GBP", 60.0, 30.0, 8.0)}
    data = {pid: rows(7 + i, 100_000 * (i + 1)) for i, pid in enumerate(terms)}
    tables = {pid: table(data[pid], terms[pid][0]) for pid in terms}
    book = [deal(pid, tables[pid].sim_set_id, *terms[pid]) for pid in terms]
    in_usd = {pid: annual(data[pid], lim, att) * USD_PER[ccy] for pid, (ccy, lim, att, _p) in terms.items()}
    premium = {pid: p * USD_PER[ccy] for pid, (ccy, _l, _a, p) in terms.items()}
    collateral = {pid: (lim - p) * USD_PER[ccy] for pid, (ccy, lim, _a, p) in terms.items()}
    return book, tables, in_usd, premium, collateral


def _diff(book, tables, **overrides):
    branch = BranchOut(
        branch_id=f"br-{uuid.uuid4().hex[:6]}", name="n1", parent_portfolio_id="fund", description="",
        signed_line_overrides=overrides.get("lines", {}), excluded_programme_ids=overrides.get("out", []),
        content_hash="h", created_at=datetime.now(timezone.utc),
    )
    return BranchService().diff_branch(
        branch=branch, baseline_programmes=book, yelt=tables[book[0].programme_id], view=ViewOfRisk.UNADJUSTED,
        total_capital=200.0, lineage=LineageRegistry(persist=False), yelt_by_sim_id={t.sim_set_id: t for t in tables.values()},
    )


def _check(diff, scale, left, right, in_usd, premium, collateral):
    """`left` and `right`: share of each deal in the baseline and in the branch. `scale`: dollars in one unit."""
    def side(shares):
        loss = sum(in_usd[p] * s for p, s in shares.items())
        return (sum(premium[p] * s for p, s in shares.items()) - float(loss.mean()), tvar_250(loss),
                sum(collateral[p] * s for p, s in shares.items()))

    (profit_a, tvar_a, coll_a), (profit_b, tvar_b, coll_b) = side(left), side(right)
    close = lambda want: pytest.approx(want, rel=1e-4, abs=2e-3)  # noqa: E731
    assert diff.baseline_expected_profit * scale == close(profit_a)
    assert diff.branch_expected_profit * scale == close(profit_b)
    assert diff.delta_expected_profit * scale == close(profit_b - profit_a)
    assert (diff.baseline_tvar_250 * scale, diff.branch_tvar_250 * scale) == (close(tvar_a), close(tvar_b))
    assert diff.delta_tvar_250 * scale == close(tvar_b - tvar_a)
    assert diff.delta_collateral * scale == close(coll_b - coll_a)
    assert diff.baseline_mean_roc_pct == pytest.approx(profit_a / 200.0 * 100.0, abs=0.011)
    assert diff.branch_mean_roc_pct == pytest.approx(profit_b / 200.0 * 100.0, abs=0.011)


def test_a_branch_left_with_one_currency_is_compared_in_the_currency_of_the_baseline(three_deals):
    book, tables, *reference = three_deals
    diff = _diff(book, tables, out=["U", "E"])
    assert diff.currency == "USD"
    _check(diff, 1.0, {"U": 1, "E": 1, "G": 1}, {"G": 1}, *reference)


def test_a_sterling_book_and_its_branch_stay_in_sterling(three_deals):
    book, tables, *reference = three_deals
    diff = _diff([d for d in book if d.programme_id == "G"], tables, lines={"G": 0.5})
    assert diff.currency == "GBP"
    _check(diff, 1.27, {"G": 1}, {"G": 0.5}, *reference)


def test_a_branch_with_no_deals_left_is_zero_in_the_currency_of_the_baseline(three_deals):
    book, tables, *_ = three_deals
    diff = _diff([d for d in book if d.programme_id == "G"], tables, out=["G"])
    assert diff.currency == "GBP"
    assert diff.branch_expected_profit == diff.branch_collateral == 0.0
    assert diff.delta_collateral == pytest.approx(-52.0, abs=1e-3)


def test_the_branch_diff_route_returns_the_currency(only, three_deals):
    _book, tables, *_ = three_deals
    sims = {pid: SIM_STORE.register_derived(tables[pid], LINEAGE, breadcrumb=[], parameters={}).sim_set_id for pid in "UG"}
    usd, gbp = saved_deal(sims["U"], "USD", 70.0, 20.0, 9.0), saved_deal(sims["G"], "GBP", 60.0, 30.0, 8.0)
    only(usd, gbp)
    branch = client.post("/api/branches", json={"name": "n1 diff", "excludedProgrammeIds": [usd]}).json()["branchId"]
    body = client.post(f"/api/branches/{branch}/diff?view=UNADJUSTED&totalCapital=200").json()
    assert body["currency"] == "USD"
    assert body["baselineCollateral"] == pytest.approx(61.0 + 52.0 * 1.27, abs=1e-3)
    assert body["branchCollateral"] == pytest.approx(52.0 * 1.27, abs=1e-3)
    assert body["deltaCollateral"] == pytest.approx(-61.0, abs=1e-3)


def test_the_worker_gets_the_currency_of_the_comparison(monkeypatch, three_deals):
    """The same rollup through the worker payload, as a page run on the remote worker sends it."""
    book, tables, _in_usd, _premium, collateral = three_deals

    def through_payload(_operation, *, env, run_local, build_payload, hydrate):
        return hydrate(calc_dispatch._run_calc_payload(build_payload()))

    monkeypatch.setattr(calc_dispatch, "_dispatch", through_payload)
    diff = _diff(book, tables, out=["U", "E"])
    assert diff.branch_collateral == pytest.approx(collateral["G"], abs=1e-3)
    assert diff.delta_collateral == pytest.approx(-collateral["U"] - collateral["E"], abs=1e-3)


# ───────────────────────── calibration: an OEP target that is missed ─────────────────────────


@pytest.fixture(scope="module")
def florida():
    """State rows, and the sorted largest Florida event of each year."""
    rs = rows(3, 900_000, scale=30.0)
    return rs, SIM_STORE.register_derived(table(rs), LINEAGE, breadcrumb=[], parameters={}).sim_set_id


def florida_oep(rs, points=None) -> np.ndarray:
    """Largest Florida amount a year. The factor is read at the whole event's size, all states."""
    whole: dict[tuple[int, int, int], float] = {}
    for trial, event, day, _s, loss in rs:
        whole[(trial, event, day)] = whole.get((trial, event, day), 0.0) + loss
    xs = [p["lossThreshold"] for p in points or []]
    ys = [p["factor"] for p in points or []]
    worst = np.zeros(N)
    for trial, event, day, state, loss in rs:
        if state == 0:
            factor = float(np.interp(whole[(trial, event, day)], xs, ys)) if xs else 1.0
            worst[trial - 1] = max(worst[trial - 1], loss * factor)
    return np.sort(worst)


def at(ordered: np.ndarray, rp: float) -> float:
    return float(ordered[N - int(round(N / rp))])


@pytest.mark.parametrize("currency", ["USD", "GBP"])
@pytest.mark.parametrize(
    "weight,lifts",
    [
        (100, {5: 1.1, 10: 1.2, 25: 1.0, 50: 1.3, 100: 1.25, 250: 1.5}),
        (50, {5: 1.1, 10: 1.2, 25: 1.0, 50: 1.3, 100: 1.25, 250: 1.5}),
        (100, {50: 9.0}),
        (100, {30: 9.0}),
        (100, {50: 1.1}),
    ],
)
def test_the_note_names_every_oep_target_that_was_missed_and_no_other(florida, currency, weight, lifts):
    rs, sim = florida
    k = 1.0 / USD_PER[currency]
    pid = saved_deal(sim, currency, 40.0 * k, 20.0 * k, 3.0 * k, status="QUOTED", scope=["US-FL-WS"])
    raw = florida_oep(rs)
    body = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={
        "programmeId": pid, "peril": "WS", "blendWeightPct": weight, "calibrationMode": "OEP",
        "targetRpCurve": [{"returnPeriod": rp, "targetLoss": lift * at(raw, rp) * k} for rp, lift in lifts.items()],
    }).json()
    got = florida_oep(rs, body["curvePoints"])
    goal = {rp: ((1 - weight / 100) + weight / 100 * lift) * at(raw, rp) for rp, lift in lifts.items()}
    off = {rp: abs(at(got, rp) / goal[rp] - 1.0) for rp in lifts}
    assert all(abs(v - 0.02) > 1e-4 for v in off.values()), "a target on the 2% line would prove nothing"
    missed = {rp for rp, v in off.items() if v > 0.02}
    assert bool(missed) == (lifts != {50: 1.1})
    assert ("Target not met within 2%" in body["note"]) == bool(missed)
    named = {int(rp): (float(t), float(f)) for rp, t, f in re.findall(r"1-in-(\d+) \(target ([\d.]+), fitted ([\d.]+)\)", body["note"])}
    assert set(named) == missed
    for rp, (target, fitted) in named.items():
        assert target == pytest.approx(goal[rp] * k, rel=1e-3)
        assert fitted == pytest.approx(at(got, rp) * k, rel=1e-3)


def test_a_reset_names_no_missed_target(florida):
    rs, sim = florida
    pid = saved_deal(sim, "USD", 40.0, 20.0, 3.0, status="QUOTED", scope=["US-FL-WS"])
    body = client.post(f"/api/programmes/{pid}/calibrate-uplift", json={
        "programmeId": pid, "peril": "WS", "blendWeightPct": 100, "resetToUnadjusted": True,
        "targetRpCurve": [{"returnPeriod": 50, "targetLoss": 9.0 * at(florida_oep(rs), 50)}],
    }).json()
    assert body["note"] == "Reset the in-scope uplift to unadjusted (1.0×)."
