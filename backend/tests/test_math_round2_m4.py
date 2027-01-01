"""F-026 round 2: running a programme graph on a short event list, and region filters.

Every number is checked against a reference written here in plain Python (loops and
dictionaries). The reference never calls the code under test.

1. As-if runs: a layer whose state the list does not touch pays zero; an unknown key is an error.
2. As-if runs over several years take events in real time order; date windows read the real day.
3. As-if runs convert every row to the programme's currency; FX nodes convert nothing twice.
4. Backtest and reverse stress add one currency only.
5. Zones on a region given as bare state codes plus a country.
6. A filter that keeps nothing: 422 on every route, naming every deal and layer.
7. FX nodes: wrong currencies are refused by name, and the plan is worked out once per graph.
"""

from __future__ import annotations

import json
import uuid
from datetime import date

import numpy as np
import pytest

from app.engine import slice_runner as sr
from app.engine.backtest_scenario import BacktestMatrixRequest, ReverseStressRequest, ScenarioForgeService
from app.engine.backtest_scenario import run_all_direction_backtest
from app.engine.burn_cost import AsIfBurnEventInput, BurnCostRequest, evaluate_burning_cost, group_by_hours_clause
from app.engine.sim_generator import YeltTable
from app.models.domain import (
    CurvePoint,
    DeterministicLossRow,
    DeterministicRunRequest,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.currency import CurrencyError
from app.services.lineage import LineageRegistry
from app.services.region_taxonomy import (
    RegionDefinition,
    RegionTaxonomyConfig,
    bind_region_taxonomy,
    expand_zone_filters_split,
    reset_region_taxonomy_binding,
)

# The plan table, written out here so the reference does not read it from the product.
TO_USD = {"USD": 1.0, "EUR": 1.09, "GBP": 1.27, "JPY": 0.0067}
STATES = ["US-TX-WS", "US-AL-WS", "US-MS-WS", "US-FL-WS"]
GULF = ["US-TX-WS", "US-AL-WS", "US-MS-WS"]
SIM = "sim-r2m4-states"


def rate(src: str, dst: str) -> float:
    return TO_USD[src] / TO_USD[dst]


def gulf_map(areas: list[str], country: str = "US", active: bool = True) -> RegionTaxonomyConfig:
    return RegionTaxonomyConfig(
        active=active,
        regions=[RegionDefinition(region_code="GULF", label="Gulf", country=country, areas=areas)],
        source="saved",
        version=9,
    )


@pytest.fixture(autouse=True)
def _map_off():
    token = bind_region_taxonomy(RegionTaxonomyConfig(active=False, regions=[], source="default", version=1))
    yield
    reset_region_taxonomy_binding(token)


class _map_on:
    def __init__(self, cfg: RegionTaxonomyConfig) -> None:
        self.cfg = cfg

    def __enter__(self):
        self.token = bind_region_taxonomy(self.cfg)

    def __exit__(self, *_exc):
        reset_region_taxonomy_binding(self.token)


@pytest.fixture(scope="module")
def state_sim():
    """A stored state-level loss table in USD (the row only: the as-if run never reads its losses)."""
    from app.db.database import get_session
    from app.db.models import SimSetRecord

    with get_session() as db:
        db.merge(
            SimSetRecord(
                sim_set_id=SIM, name="states", event_catalog_id="R2M4", num_trials=10, total_events=0,
                parquet_path="", content_hash="r2m4", currency="USD",
                region_perils_json=json.dumps(STATES), rp_keys_json=json.dumps(STATES),
            )
        )
        db.commit()
    yield SIM
    with get_session() as db:
        rec = db.get(SimSetRecord, SIM)
        if rec is not None:
            db.delete(rec)
            db.commit()


def node(nid: str, kind: NodeType, **params: object) -> GraphNodeSpec:
    return GraphNodeSpec(node_id=nid, node_type=kind, label=nid, params=params)


def xl(nid: str, limit: float, attachment: float, reinst: float = 20.0, rip: float = 0.0, premium: float = 0.0, share=1.0):
    return node(nid, NodeType.OCC_XL, occLimit=limit, occAttachment=attachment, reinstatements=reinst, ripRate=rip,
                depositPremium=premium, placedShare=share)


def deal(nodes, edges, *, ccy="USD", sim=SIM, pid="P", rules=(), premium=10.0, signed=1.0, inception_date=None, expiry_date=None) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid, cedent_name="C", programme_name=f"Deal {pid}", treaty_year=2027, renewal_period="J27",
        office="BDA", underwriter="UW", broker="B", status=ProgrammeStatus.BOUND, sim_set_id=sim,
        inception_date=inception_date, expiry_date=expiry_date,
        uplift_set=UpliftSet(uplift_set_id=f"u-{pid}", name="u", rules=list(rules)),
        graph=GraphSpec(
            graph_id=f"g-{pid}", name="g", nodes=nodes,
            edges=[GraphEdgeSpec(edge_id=f"{a}-{b}", source=a, target=b, sign=1, weight=1.0) for a, b in edges],
        ),
        written_line=1.0, signed_line=signed, deposit_premium=premium, limit=100.0, rol=0.1, brokerage_pct=0.0,
        collateral_required=0.0, currency=ccy, region_perils=["US-FL-WS"], perils=[],
    )


def loss(i: int, when: str, key: str, amount: float, ccy: str = "USD") -> DeterministicLossRow:
    return DeterministicLossRow(
        loss_id=f"L{i}", event_name=f"E{i}", occurrence_datetime=f"{when}T00:00:00Z", region_peril_key=key,
        ground_up_loss=amount, currency=ccy,
    )


def run(d: ProgrammeDeal, rows, view=ViewOfRisk.UNADJUSTED):
    return sr.evaluate_deterministic_run(
        DeterministicRunRequest(programme_id=d.programme_id, view=view, losses=rows), d, LineageRegistry(persist=False)
    )


def by_layer(res) -> dict[str, list[float]]:
    return {s.layer_id: [step.ceded_loss for step in s.steps] for s in res.layer_statements}


def two_state_deal() -> ProgrammeDeal:
    return deal(
        [
            node("src", NodeType.LOSS_SOURCE),
            node("fg", NodeType.REGION_PERIL_FILTER, regionPerils=["GULF-WS"]),
            node("fa", NodeType.REGION_PERIL_FILTER, regionPerils=["US-AL-WS"]),
            xl("gulf", 50.0, 60.0),
            xl("ala", 20.0, 30.0),
        ],
        [("src", "fg"), ("src", "fa"), ("fg", "gulf"), ("fa", "ala")],
    )


# ───────────────────────── 1. short lists and region filters ─────────────────────────


def test_as_if_list_that_misses_a_filtered_state_pays_zero_there(state_sim):
    d = two_state_deal()
    gulf = {"US-TX-WS", "US-AL-WS", "US-MS-WS"}

    def reference(key: str, amount: float) -> dict[str, float]:
        return {
            "gulf": min(max((amount if key in gulf else 0.0) - 60.0, 0.0), 50.0),
            "ala": min(max((amount if key == "US-AL-WS" else 0.0) - 30.0, 0.0), 20.0),
        }

    with _map_on(gulf_map(["US-TX", "US-AL", "US-MS"])):
        for key, amount in (("US-FL-WS", 500.0), ("US-TX-WS", 100.0), ("US-MS-WS", 100.0), ("US-AL-WS", 45.0),
                            ("US-AL-WS", 100.0), ("JP-TY-WS", 300.0), ("us-al-ws", 100.0)):
            got = {k: v[0] for k, v in by_layer(run(d, [loss(1, "2024-09-01", key, amount)])).items()}
            assert got == pytest.approx(reference(key.upper(), amount)), (key, amount)
        # Burn cost and claims use the same run.
        burn = evaluate_burning_cost(
            BurnCostRequest(
                programme_id="P", start_year=2024, end_year=2024, annual_severity_trend=0.0,
                events=[AsIfBurnEventInput(year=2024, event_name="a", region="US-AL", peril="WS", ground_up_loss=100.0,
                                           occurrence_datetime="2024-09-01T00:00:00Z")],
            ),
            d,
            LineageRegistry(persist=False),
        )
        assert burn.yearly_rows[0].ceded_loss == pytest.approx(40.0 + 20.0)
        with pytest.raises(ValueError, match="Unknown region-peril"):
            run(d, [loss(1, "2024-09-01", "US-ZZ-WS", 100.0)])


def test_as_if_filter_on_a_key_nobody_knows_is_an_error_that_names_every_layer(state_sim):
    d = deal(
        [
            node("src", NodeType.LOSS_SOURCE),
            node("f1", NodeType.REGION_PERIL_FILTER, regionPerils=["US-ZZ-WS"]),
            node("f2", NodeType.REGION_PERIL_FILTER, zones=["US-YY"]),
            node("f3", NodeType.REGION_PERIL_FILTER, regionPerils=["US-AL-WS"]),
            xl("one", 50.0, 60.0), xl("two", 50.0, 60.0), xl("fine", 50.0, 60.0),
        ],
        [("src", "f1"), ("src", "f2"), ("src", "f3"), ("f1", "one"), ("f2", "two"), ("f3", "fine")],
    )
    with pytest.raises(sr.RegionFilterError, match="matches nothing on the loss table") as err:
        run(d, [loss(1, "2024-09-01", "US-AL-WS", 100.0)])
    text = str(err.value)
    assert "Deal P" in text and "'one'" in text and "'two'" in text and "'fine'" not in text
    assert "US-ZZ-WS" in text and "US-YY" in text

    # A firm region the map knows, with none of its states on this deal's table: valid, so zero.
    atlantic = deal(
        [node("src", NodeType.LOSS_SOURCE), node("f", NodeType.REGION_PERIL_FILTER, regionPerils=["EAST-WS"]), xl("x", 50, 60)],
        [("src", "f"), ("f", "x")],
    )
    east = RegionTaxonomyConfig(
        active=True, source="saved", version=2,
        regions=[RegionDefinition(region_code="EAST", label="East", country="US", areas=["US-NC", "US-SC"])],
    )
    with _map_on(east):
        assert run(atlantic, [loss(1, "2024-09-01", "US-AL-WS", 500.0)]).total_ceded == 0.0
    # With the map off nothing knows EAST.
    with pytest.raises(sr.RegionFilterError):
        run(atlantic, [loss(1, "2024-09-01", "US-AL-WS", 500.0)])


# ───────────────────────── 2. several years in one list ─────────────────────────


def _walk(rows, limit, attachment, annual):
    """Losses to one layer in the order given, until its total limit is used."""
    used, out = 0.0, []
    for amount in rows:
        paid = min(min(max(amount - attachment, 0.0), limit), annual - used)
        used += paid
        out.append(paid)
    return out


def test_multi_year_list_is_worked_through_in_real_time_order(state_sim):
    # Genuinely multi-year treaty (>370 days): terms span continuously across the full term (Rule 4).
    my_term = dict(inception_date="2019-01-01", expiry_date="2025-12-31")
    inuring = deal(
        [node("src", NodeType.LOSS_SOURCE), xl("l1", 100.0, 100.0, 1.0), xl("l2", 60.0, 40.0, 5.0)],
        [("src", "l1"), ("l1", "l2")],
        **my_term,
    )
    tower = deal(
        [node("src", NodeType.LOSS_SOURCE),
         node("t", NodeType.CASCADING_TOWER, placedShare=1.0,
              layers=[{"occLimit": 100.0, "occAttachment": 100.0, "reinstatements": 1.0, "ripRate": 0.0, "placedShare": 1.0}])],
        [("src", "t")],
        **my_term,
    )
    hand = [loss(1, "2022-03-01", "US-FL-WS", 300.0), loss(2, "2023-11-01", "US-FL-WS", 150.0),
            loss(3, "2024-09-01", "US-FL-WS", 300.0)]
    got = by_layer(run(inuring, hand))
    assert got["l1"] == pytest.approx([100.0, 50.0, 50.0]) and got["l2"] == pytest.approx([60.0, 10.0, 10.0])
    assert by_layer(run(tower, hand))["t"] == pytest.approx([100.0, 50.0, 50.0])

    # Standard 1-year treaty: each historical calendar year resets reinstatements independently (Rule 4).
    annual_inuring = deal(
        [node("src", NodeType.LOSS_SOURCE), xl("l1", 100.0, 100.0, 1.0), xl("l2", 60.0, 40.0, 5.0)],
        [("src", "l1"), ("l1", "l2")],
        inception_date="2024-01-01",
        expiry_date="2024-12-31",
    )
    got_annual = by_layer(run(annual_inuring, hand))
    assert got_annual["l1"] == pytest.approx([100.0, 50.0, 100.0])

    rng = np.random.default_rng(4)
    used_up = 0
    for _ in range(60):
        rows = [
            loss(i, date(int(rng.integers(2019, 2025)), int(rng.integers(1, 13)), int(rng.integers(1, 29))).isoformat(),
                 "US-FL-WS", round(float(rng.uniform(80, 320)), 2))
            for i in range(int(rng.integers(2, 8)))
        ]
        ordered = sorted(rows, key=lambda r: r.occurrence_datetime)
        first = _walk([r.ground_up_loss for r in ordered], 100.0, 100.0, 200.0)
        second = _walk(first, 60.0, 40.0, 360.0)
        used_up += sum(first) >= 199.99
        got = by_layer(run(inuring, rows))
        assert got["l1"] == pytest.approx(first, abs=1e-3)
        assert got["l2"] == pytest.approx(second, abs=1e-3)
        assert by_layer(run(tower, rows))["t"] == pytest.approx(first, abs=1e-3)
    assert used_up > 10  # the order matters in many of the lists


def test_date_window_reads_the_real_day_and_event_order_reads_real_time(state_sim):
    d = deal(
        [
            node("src", NodeType.LOSS_SOURCE),
            node("w", NodeType.DATE_WINDOW_FILTER, startDay=152, endDay=334),  # 1 June to 30 November
            node("o", NodeType.EVENT_ORDER_FILTER, minOrder=2),
            xl("season", 100.0, 0.0), xl("later", 1000.0, 0.0), xl("winter", 100.0, 0.0),
            node("w2", NodeType.DATE_WINDOW_FILTER, startDay=335, endDay=59),  # December to February
        ],
        [("src", "w"), ("w", "season"), ("src", "o"), ("o", "later"), ("src", "w2"), ("w2", "winter")],
        inception_date="2022-01-01",
        expiry_date="2024-12-31",
    )
    rows = [loss(1, "2022-09-01", "US-FL-WS", 10.0), loss(2, "2023-01-15", "US-FL-WS", 20.0),
            loss(3, "2023-06-01", "US-FL-WS", 30.0), loss(4, "2024-02-29", "US-FL-WS", 40.0),
            loss(5, "2024-12-05", "US-FL-WS", 50.0)]
    got = by_layer(run(d, rows))
    assert got["season"] == pytest.approx([10.0, 0.0, 30.0, 0.0, 0.0])
    assert got["winter"] == pytest.approx([0.0, 20.0, 0.0, 40.0, 50.0])
    assert got["later"] == pytest.approx([0.0, 20.0, 30.0, 40.0, 50.0])  # all but the first in time


# ───────────────────────── 3. currency of an as-if run ─────────────────────────


@pytest.mark.parametrize("ccy", ["USD", "EUR", "GBP", "JPY"])
def test_as_if_rows_are_converted_to_the_programme_currency(state_sim, ccy):
    scale = rate("USD", ccy)  # the same deal written in `ccy`
    d = deal(
        [node("src", NodeType.LOSS_SOURCE), xl("x", 50 * scale, 80 * scale, 1.0, 1.0, 10 * scale, 0.5)], [("src", "x")], ccy=ccy
    )
    for row_ccy in ("USD", "EUR", "GBP"):
        amount = 100.0 * rate("USD", row_ccy)  # worth 100 USD
        res = run(d, [loss(1, "2024-09-01", "US-FL-WS", amount, row_ccy)])
        # 100 into 50 xs 80 is 20, at a 50% line 10. Reinstatement premium: 20/50 of 10, half = 2.
        assert res.total_ceded == pytest.approx(10.0 * scale, rel=1e-4)
        assert res.total_rip_due == pytest.approx(2.0 * scale, rel=1e-4)
        assert res.total_ground_up == pytest.approx(100.0 * scale, rel=1e-4)
        assert res.layer_statements[0].steps[0].ground_up_loss == pytest.approx(100.0 * scale, rel=1e-4)
        assert res.currency == ccy
        tags = [v for k, v in res.manifest.input_hashes.items() if k.startswith("fx_conversion:")]
        assert bool(tags) == (row_ccy != ccy)
    # Rows in several currencies are added only after they are converted.
    mixed = run(d, [loss(1, "2024-09-01", "US-FL-WS", 60.0, "USD"), loss(2, "2024-10-01", "US-FL-WS", 50.0, "GBP")])
    assert mixed.total_ground_up == pytest.approx(60.0 * scale + 50.0 * rate("GBP", ccy), rel=1e-4)
    with pytest.raises(CurrencyError, match="Deal P.*ZZZ"):
        run(d, [loss(1, "2024-09-01", "US-FL-WS", 60.0, "ZZZ")])


@pytest.mark.parametrize("ccy", ["USD", "EUR", "GBP", "JPY"])
def test_adjusted_as_if_applies_the_uplift_in_the_table_currency(state_sim, ccy):
    rule = UpliftRule(
        region_peril_key="ALL", flat_severity_factor=1.0, additive_load=5.0,
        curve_points=[CurvePoint(loss_threshold=0.0, factor=1.0), CurvePoint(loss_threshold=100.0, factor=1.2)],
    )
    scale = rate("USD", ccy)
    d = deal([node("src", NodeType.LOSS_SOURCE), xl("x", 50 * scale, 80 * scale)], [("src", "x")], ccy=ccy, rules=[rule])
    for row_ccy in ("USD", ccy):
        res = run(d, [loss(1, "2024-09-01", "US-FL-WS", 100.0 * rate("USD", row_ccy), row_ccy)], ViewOfRisk.ADJUSTED)
        # Table currency is USD: 100 x 1.2 + 5 = 125, so 45 in the layer, whatever the deal's currency.
        assert res.total_ceded == pytest.approx(45.0 * scale, rel=1e-4), row_ccy
        assert res.total_ground_up == pytest.approx(100.0 * scale, rel=1e-4)
        assert res.layer_statements[0].total_subject_loss == pytest.approx(125.0 * scale, rel=1e-4)


@pytest.mark.parametrize("params", [{}, {"fromCurrency": "USD", "toCurrency": "GBP"}, {"fxRate": 0.8}, {"rate": 0.8}])
def test_as_if_run_never_converts_twice(state_sim, params):
    d = deal(
        [node("src", NodeType.LOSS_SOURCE), node("fx", NodeType.FX_CONVERSION, **params), xl("x", 100.0, 100.0)],
        [("src", "fx"), ("fx", "x")], ccy="GBP",
    )
    assert run(d, [loss(1, "2024-09-01", "US-FL-WS", 150.0, "GBP")]).total_ceded == pytest.approx(50.0, abs=1e-9)
    usd = run(d, [loss(1, "2024-09-01", "US-FL-WS", 150.0 * 1.27, "USD")])
    assert usd.total_ceded == pytest.approx(50.0, abs=1e-4)


def test_hours_clause_merge_converts_before_it_adds():
    merged = group_by_hours_clause(
        [
            DeterministicLossRow(loss_id="a", event_name="Ian [1]", occurrence_datetime="2024-09-01T00:00:00Z",
                                 region_peril_key="US-FL-WS", ground_up_loss=10.0, currency="GBP"),
            DeterministicLossRow(loss_id="b", event_name="Ian [1]", occurrence_datetime="2024-09-02T00:00:00Z",
                                 region_peril_key="US-FL-WS", ground_up_loss=12.7, currency="USD"),
        ],
        72,
    )
    assert len(merged) == 1 and merged[0].currency == "GBP"
    assert merged[0].ground_up_loss == pytest.approx(20.0)


def test_burn_history_rows_are_converted_to_the_programme_currency(state_sim):
    d = deal([node("src", NodeType.LOSS_SOURCE), xl("x", 50.0, 20.0)], [("src", "x")], ccy="GBP")

    def burn(rows):
        return evaluate_burning_cost(
            BurnCostRequest(programme_id="P", start_year=2023, end_year=2024, annual_severity_trend=0.0, hours_clause=0, custom_own_history=[
                {"year": y, "eventName": f"e{i}", "occurrenceDatetime": f"{y}-09-0{i + 1}T00:00:00Z", "regionPerilKey": "US-FL-WS",
                 "groundUpLoss": amount, "currency": ccy} for i, (y, amount, ccy) in enumerate(rows)]),
            d, LineageRegistry(persist=False),
        )

    # 63.5 USD is 50 GBP (30 in the layer). 40 GBP is 20 in the layer, with the currency given or left out.
    got = burn([(2023, 63.5, "USD"), (2024, 40.0, "GBP"), (2024, 40.0, None)])
    assert got.yearly_rows[0].raw_ground_up == pytest.approx(50.0) and got.yearly_rows[0].ceded_loss == pytest.approx(30.0)
    assert got.yearly_rows[1].raw_ground_up == pytest.approx(80.0) and got.yearly_rows[1].ceded_loss == pytest.approx(40.0)
    with pytest.raises(CurrencyError, match="Deal P"):
        burn([(2023, 63.5, "ZZZ")])


# ───────────────────────── 4. backtest and reverse stress ─────────────────────────


def _book(currencies: list[str]) -> list[ProgrammeDeal]:
    """Three deals worth the same in every set of currencies."""
    out = []
    for i, (ccy, limit, att, premium, line) in enumerate(
        zip(currencies, (50.0, 80.0, 30.0), (20.0, 60.0, 10.0), (9.0, 7.0, 5.0), (0.5, 0.25, 1.0))
    ):
        s = rate("USD", ccy)
        out.append(
            deal([node("src", NodeType.LOSS_SOURCE), xl("x", limit * s, att * s, 1.0, 0.0, premium * s, line)], [("src", "x")],
                 ccy=ccy, pid=f"B{i}", premium=premium * s, signed=line)
        )
    return out


def test_reverse_stress_and_backtest_add_one_currency(state_sim):
    capital, target = 100.0, -5.0
    premium = 9.0 * 0.5 + 7.0 * 0.25 + 5.0 * 1.0

    def fund_loss(event: float) -> float:
        terms = ((50.0, 20.0, 0.5), (80.0, 60.0, 0.25), (30.0, 10.0, 1.0))
        return sum(min(max(event - att, 0.0), lim) * line for lim, att, line in terms)

    lo, hi = 0.1, 6.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if premium - fund_loss(100.0 * mid) <= target / 100.0 * capital else (mid, hi)

    for currencies in (["USD"] * 3, ["GBP", "JPY", "USD"], ["EUR", "EUR", "GBP"]):
        res = ScenarioForgeService().reverse_stress(
            ReverseStressRequest(target_roc_pct=target, total_capital=capital, base_ground_up_m=100.0, seed_region_peril="US-FL-WS"),
            _book(currencies), LineageRegistry(persist=False),
        )
        assert res.currency == "USD"
        assert res.required_multiplier == pytest.approx(hi, abs=2e-4), currencies
        assert res.resulting_portfolio_loss_m == pytest.approx(fund_loss(100.0 * hi), abs=1e-2)
        assert res.breached_target is True
        assert res.scenario.losses[0].currency == "USD"

        back = run_all_direction_backtest(
            req=BacktestMatrixRequest(start_year=2020, end_year=2022, total_capital=capital),
            baseline_programmes=_book(currencies), branch=None, lineage=LineageRegistry(persist=False),
        )
        assert back.currency == "USD"
        assert back.baseline_avg_roc_pct == pytest.approx(premium / capital * 100.0, abs=0.01), currencies
    hashes = back.manifest.input_hashes
    assert hashes["book_currency"] == "USD" and hashes["fx_conversion:GBP"].startswith("GBP->USD@1.27")


def test_reverse_stress_passes_deals_the_seed_event_does_not_touch(state_sim):
    alabama = deal(
        [node("src", NodeType.LOSS_SOURCE), node("f", NodeType.REGION_PERIL_FILTER, regionPerils=["US-AL-WS"]), xl("x", 50, 20, premium=2.0)],
        [("src", "f"), ("f", "x")], pid="AL",
    )
    plain = deal([node("src", NodeType.LOSS_SOURCE), xl("x", 50.0, 20.0, premium=2.0)], [("src", "x")], pid="ALL", sim="sim-none")

    def stress(key: str, book):
        return ScenarioForgeService().reverse_stress(
            ReverseStressRequest(target_roc_pct=-90.0, total_capital=100.0, seed_region_peril=key), book,
            LineageRegistry(persist=False),
        )

    # At the top of the search (600) each layer that sees the event pays its full 50.
    assert stress("US-FL-WS", [alabama, plain]).resulting_portfolio_loss_m == pytest.approx(50.0)
    # A state only one deal has modelled is still a valid event for the whole book. Both layers see it,
    # and the smallest event whose loss, less the premium of 2 + 2, is 90 of the 100 capital is the answer.
    both = stress("US-AL-WS", [alabama, plain])
    assert both.resulting_portfolio_loss_m == pytest.approx(94.0, abs=1e-3) and both.breached_target
    bad = [
        deal([node("src", NodeType.LOSS_SOURCE), node("f", NodeType.REGION_PERIL_FILTER, regionPerils=["US-ZZ-WS"]), xl("x", 1, 0)],
             [("src", "f"), ("f", "x")], pid=pid)
        for pid in ("Bad1", "Bad2")
    ]
    with pytest.raises(sr.RegionFilterError) as err:
        stress("US-FL-WS", [bad[0], alabama, bad[1]])
    assert "Deal Bad1" in str(err.value) and "Deal Bad2" in str(err.value) and "Deal AL" not in str(err.value)


# ───────────────────────── 5. bare state codes plus a country ─────────────────────────


def _table(keys: list[str], n_trials: int = 1500, seed: int = 3, currency: str = "USD") -> YeltTable:
    rng = np.random.default_rng(seed)
    rows, event = [], 100
    for trial in range(1, n_trials + 1):
        for _ in range(int(rng.poisson(1.5))):
            event += 1
            day = int(rng.integers(1, 366))
            for rp in rng.choice(len(keys), size=int(rng.integers(1, min(4, len(keys)) + 1)), replace=False):
                rows.append((trial, event, day, int(rp), float(rng.lognormal(2.5, 1.1))))
    rows.sort(key=lambda r: (r[0], r[2], r[1]))
    return YeltTable(
        sim_set_id=SIM, name="t", event_catalog_id="R2M4", num_trials=n_trials, currency=currency,
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32), event_ids=np.array([r[1] for r in rows], dtype=np.uint64),
        day_of_year=np.array([r[2] for r in rows], dtype=np.uint16), rp_ids=np.array([r[3] for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows]), content_hash=f"r2m4-{seed}-{n_trials}-{'-'.join(keys)}-{currency}",
        region_peril_keys=list(keys),
    )


def _filtered_reference(t: YeltTable, keep: set[str], limit: float, attachment: float) -> tuple[float, float]:
    occ: dict[tuple[int, int, int], float] = {}
    for trial, event, day, rp, amount in zip(
        t.trial_ids.tolist(), t.event_ids.tolist(), t.day_of_year.tolist(), t.rp_ids.tolist(), t.losses.tolist()
    ):
        if t.region_peril_keys[rp] in keep:
            occ[(trial, event, day)] = occ.get((trial, event, day), 0.0) + amount
    return sum(occ.values()) / t.num_trials, sum(min(max(v - attachment, 0.0), limit) for v in occ.values()) / t.num_trials


def _filter_deal(params: dict, pid: str = "P") -> ProgrammeDeal:
    return deal(
        [node("src", NodeType.LOSS_SOURCE, lossFiles=[
            {"region": k.rsplit("-", 1)[0], "peril": k.rsplit("-", 1)[1], "regionPeril": k} for k in params.pop("keys")]),
         node("f", NodeType.REGION_PERIL_FILTER, **params), xl("x", 40.0, 25.0, 50.0)],
        [("src", "f"), ("f", "x")], pid=pid,
    )


def _price(t: YeltTable, params: dict, metrics: bool) -> tuple[float, float]:
    _, vecs = sr.evaluate_programme_dag(
        _filter_deal({**params, "keys": t.region_peril_keys}), t, LineageRegistry(persist=False),
        views=[ViewOfRisk.UNADJUSTED], compute_metrics=metrics,
    )
    return float(vecs["annual"]["UNADJUSTED"]["f"].mean()), float(vecs["annual"]["UNADJUSTED"]["x"].mean())


@pytest.mark.parametrize("areas", [["TX", "AL", "MS"], ["US-TX", "US-AL", "US-MS"], ["TX", "US-AL", "ms"]])
def test_zone_pick_keeps_every_state_however_the_region_lists_them(areas):
    t = _table(STATES)
    with _map_on(gulf_map(areas)):
        for params, keep in (
            ({"zones": ["GULF"]}, set(GULF)),
            ({"regionPerils": ["GULF-WS"]}, set(GULF)),
            ({"zones": ["GULF"], "perils": ["WS"]}, set(GULF)),
            ({"zones": ["GULF"], "regionPerils": ["US-FL-WS"]}, set(STATES)),
            ({"zones": ["all"]}, set(STATES)),
            ({"regionPerils": ["all"]}, set(STATES)),
        ):
            ref = _filtered_reference(t, keep, 40.0, 25.0)
            for metrics in (False, True):
                assert _price(t, params, metrics) == pytest.approx(ref, rel=1e-9), (params, metrics)


def test_a_state_code_is_not_read_as_a_country():
    """CA in a US region is California. It must not pull in Canadian keys (CA-BC-EQ)."""
    west = RegionTaxonomyConfig(
        active=True, source="saved", version=4,
        regions=[
            RegionDefinition(region_code="WEST", label="West", country="US", areas=["CA", "OR"]),
            RegionDefinition(region_code="CORE", label="Core", country="", areas=["DE", "FR"]),
        ],
    )
    keys = ["US-CA-EQ", "US-OR-EQ", "CA-BC-EQ", "DE-BY-WS"]
    t = _table(keys, seed=8)
    with _map_on(west):
        for metrics in (False, True):
            ref = _filtered_reference(t, {"US-CA-EQ", "US-OR-EQ"}, 40.0, 25.0)
            assert _price(t, {"zones": ["WEST"]}, metrics) == pytest.approx(ref, rel=1e-9)
            # A region that lists countries still takes their sub-regions.
            ref = _filtered_reference(t, {"DE-BY-WS"}, 40.0, 25.0)
            assert _price(t, {"zones": ["CORE"]}, metrics) == pytest.approx(ref, rel=1e-9)
        full, bare = expand_zone_filters_split(["WEST"])
        assert "US-CA" in full and "CA" not in full and "CA" in bare


def test_ilw_reads_a_firm_region_pair_and_synthetic_keys_are_upper_case():
    from app.engine.ilw import UnknownRegionPerilError, evaluate_ilw_trial_payouts
    from app.engine.synthetic import SyntheticLossRequest, generate_synthetic_freq_sev
    from app.models.enums import IlwTriggerType
    from app.models.phase1 import IlwPriceRequest
    from app.services.sim_sets import SimSetStore

    t = _table(STATES, n_trials=600, seed=12)
    occ: dict[tuple[int, int, int], float] = {}
    for trial, event, day, rp, amount in zip(
        t.trial_ids.tolist(), t.event_ids.tolist(), t.day_of_year.tolist(), t.rp_ids.tolist(), t.losses.tolist()
    ):
        if STATES[rp] in GULF:
            occ[(trial, event, day)] = occ.get((trial, event, day), 0.0) + amount
    hit = {key[0] for key, total in occ.items() if total >= 30.0}
    ask = IlwPriceRequest(region_perils=["GULF-WS"], trigger_bn=30.0, limit_m=25.0, trigger_type=IlwTriggerType.BINARY)
    with _map_on(gulf_map(["TX", "AL", "MS"])):
        payout, _, _ = evaluate_ilw_trial_payouts(t, ask)
    assert 0 < len(hit) < 600 and float(payout.sum()) == pytest.approx(25.0 * len(hit))
    with pytest.raises(UnknownRegionPerilError):
        evaluate_ilw_trial_payouts(t, ask)  # map off

    made = generate_synthetic_freq_sev(
        SyntheticLossRequest(name="lower", region_peril_key=" us-al-ws ", num_trials=1000, seed=2), SimSetStore(), LineageRegistry(persist=False)
    )
    assert made.region_perils == ["US-AL-WS"]


# ───────────────────────── 6. one error names every deal at fault ─────────────────────────


def test_batch_error_names_every_deal_and_layer():
    t = _table(STATES, n_trials=50)
    good = [_filter_deal({"regionPerils": ["US-AL-WS"], "keys": STATES}, pid=f"Good{i}") for i in range(3)]
    bad = [_filter_deal({"regionPerils": ["US-HI-WS"], "keys": STATES}, pid=f"Bad{i}") for i in range(2)]
    jobs = [(d, t, ViewOfRisk.UNADJUSTED, None) for d in (good[0], bad[0], good[1], bad[1], good[2])]
    with pytest.raises(sr.RegionFilterError) as err:
        list(sr.evaluate_programmes_batch_rust(jobs))
    text = str(err.value)
    assert "Deal Bad0" in text and "Deal Bad1" in text and "Good" not in text and text.count("layer 'x'") == 2
    assert len(list(sr.evaluate_programmes_batch_rust([j for j in jobs if "Good" in j[0].programme_id]))) == 3


# ───────────────────────── 7. FX nodes ─────────────────────────


def _fx_deal(params: dict, ccy: str) -> ProgrammeDeal:
    return deal([node("src", NodeType.LOSS_SOURCE), node("fx", NodeType.FX_CONVERSION, **params), xl("x", 40.0, 60.0, 50.0)],
                [("src", "fx"), ("fx", "x")], ccy=ccy, pid="FX1")


@pytest.mark.parametrize("params,why", [
    ({"toCurrency": "GBP"}, "converts to GBP"),
    ({"fxRate": 0.9, "toCurrency": "GBP"}, "converts to GBP"),
    ({"fromCurrency": "EUR", "toCurrency": "EUR"}, "converts from EUR"),
    ({"fromCurrency": "ZZZ"}, "converts from ZZZ"),
])
def test_fx_node_with_the_wrong_currencies_is_refused_by_name(params, why):
    t = _table(STATES, n_trials=60)
    for metrics in (False, True):
        with pytest.raises(CurrencyError, match=why) as err:
            sr.evaluate_programme_dag(_fx_deal(params, "EUR"), t, LineageRegistry(persist=False), compute_metrics=metrics)
        assert "Deal FX1" in str(err.value) and "FX1" in str(err.value)


def test_fx_node_that_agrees_still_prices_right_and_the_plan_is_made_once(monkeypatch):
    t = _table(STATES, n_trials=800)
    ref_rate = rate("USD", "EUR")
    scaled = YeltTable(**{f: getattr(t, f) for f in YeltTable.__dataclass_fields__})
    scaled.losses = t.losses * ref_rate
    ref = _filtered_reference(scaled, set(STATES), 40.0, 60.0)[1]
    for params in ({}, {"fromCurrency": "USD", "toCurrency": "EUR"}, {"fromCurrency": "GBP", "fxRate": ref_rate}):
        for metrics in (False, True):
            _, vecs = sr.evaluate_programme_dag(
                _fx_deal(params, "EUR"), t, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED], compute_metrics=metrics
            )
            assert float(vecs["annual"]["UNADJUSTED"]["x"].mean()) == pytest.approx(ref, rel=1e-9), (params, metrics)

    calls = {"n": 0}
    real = sr._walk_fx_streams

    def counted(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(sr, "_walk_fx_streams", counted)
    for metrics in (False, True):
        seen = []
        for width in (2, 40):
            wide = deal(
                [node("src", NodeType.LOSS_SOURCE)] + [node(f"fx{i}", NodeType.FX_CONVERSION) for i in range(width)]
                + [xl(f"x{i}", 40.0, 60.0) for i in range(width)],
                [("src", f"fx{i}") for i in range(width)] + [(f"fx{i}", f"x{i}") for i in range(width)],
                ccy="EUR",
            )
            calls["n"] = 0
            sr.evaluate_programme_dag(wide, t, LineageRegistry(persist=False), views=[ViewOfRisk.UNADJUSTED], compute_metrics=metrics)
            seen.append(calls["n"])
        assert seen[0] == seen[1] <= 4, seen  # the work does not grow with the number of FX nodes


# ───────────────────────── 8. through the API ─────────────────────────


class _Api:
    def __init__(self) -> None:
        from fastapi.testclient import TestClient

        from app.main import app

        self.client = TestClient(app, raise_server_exceptions=False)
        self.tag = uuid.uuid4().hex[:6]
        self.made: list[str] = []
        self.n = 0

    def graph(self, params: dict, sim: str) -> dict:
        self.n += 1
        ids = {k: f"{k}-{self.tag}-{self.n}" for k in ("src", "flt", "xl", "px")}
        kinds = {
            "src": ("LOSS_SOURCE", {"simSetId": sim}),
            "flt": ("REGION_PERIL_FILTER", params),
            "xl": ("OCC_XL", {"occLimit": 50.0, "occAttachment": 20.0, "placedShare": 1.0, "depositPremium": 5.0,
                              "reinstatements": 1, "ripRate": 1.0}),
            "px": ("PRICING_OUTPUT", {}),
        }
        return {
            "graphId": f"g-{self.tag}-{self.n}", "name": "r2",
            "nodes": [{"nodeId": ids[k], "nodeType": t, "label": f"{k}{self.n}", "params": p} for k, (t, p) in kinds.items()],
            "edges": [{"edgeId": f"e{a}-{self.tag}-{self.n}", "source": ids[a], "target": ids[b]}
                      for a, b in (("src", "flt"), ("flt", "xl"), ("xl", "px"))],
        }

    def create(self, name: str, params: dict, sim: str, *, status: str = "BOUND", currency: str = "USD"):
        res = self.client.post("/api/contracts", json={
            "cedentName": "R2M4", "programmeName": f"{name} {self.tag}", "status": status, "office": "BDA",
            "direction": "ASSUMED", "structure": "OCC_XL", "currency": currency, "limit": 50.0, "attachment": 20.0,
            "depositPremium": 5.0, "rol": 0.1, "regionPerils": ["US-FL-WS"], "perils": ["WS"], "simSetId": sim,
            "writtenLine": 1.0, "signedLine": 1.0, "treatyYear": 2027, "graph": self.graph(params, sim),
        })
        if res.status_code == 200:
            self.made.append(res.json()["programmeId"])
        return res

    def close(self) -> None:
        from app.db.database import get_session
        from app.db.models import ContractRecord
        from app.main import _sync_memory_aliases

        with get_session() as db:
            for pid in self.made:
                rec = db.get(ContractRecord, pid)
                if rec:
                    db.delete(rec)
            db.commit()
        _sync_memory_aliases()


@pytest.fixture()
def api():
    handle = _Api()
    try:
        yield handle
    finally:
        handle.close()


def _stored_table(keys: list[str], name: str) -> str:
    from app.main import SIM_STORE

    t = _table(keys, n_trials=400, seed=len(name))
    lines = ["trial_id,event_id,day_of_year,region_peril_key,loss"] + [
        f"{a},{b},{c},{keys[d]},{e}" for a, b, c, d, e in zip(
            t.trial_ids.tolist(), t.event_ids.tolist(), t.day_of_year.tolist(), t.rp_ids.tolist(), t.losses.tolist())
    ]
    return SIM_STORE.ingest_yelt_bytes(
        raw_bytes="\n".join(lines).encode(), filename="s.csv", name=name, event_catalog_id="R2M4", num_trials=t.num_trials,
        currency="USD", trial_col="trial_id", event_col="event_id", loss_col="loss", day_col="day_of_year",
        region_peril_col="region_peril_key", default_region_peril="US-FL-WS", is_industry_catalog=False,
        lineage=LineageRegistry(persist=False), vendor="RMS", loss_unit="M",
    ).sim_set_id


def test_routes_refuse_a_dead_filter_with_422_and_name_every_deal(api):
    states = _stored_table(["US-GA-WS", "US-AL-WS"], "r2m4 a")
    other = _stored_table(["US-FL-WS", "US-SE-WS"], "r2m4 bb")

    # Create runs the same check as a graph save.
    for params in ({"regionPerils": ["US-ZZ-WS"]}, {"zones": ["US-ZZ"]}, {"zones": ["US-GA"], "perils": ["EQ"]}):
        refused = api.create("bad", params, states, status="QUOTED")
        assert refused.status_code == 422 and "US-" in refused.json()["detail"], refused.text[:300]
    first = api.create("one", {"regionPerils": ["US-AL-WS"]}, states)
    second = api.create("two", {"zones": ["US-GA"]}, states)
    assert (first.status_code, second.status_code) == (200, 200), (first.text[:300], second.text[:300])
    one, two = first.json()["programmeId"], second.json()["programmeId"]

    # Changing the loss table under a filter is refused too, and changes nothing.
    swap = api.client.put(f"/api/contracts/{one}", json={"simSetId": other})
    assert swap.status_code == 422 and "was not changed" in swap.json()["detail"], swap.text[:300]
    assert api.client.post(f"/api/programmes/{one}/reset-yelt").status_code == 422
    assert api.client.get(f"/api/programmes/{one}").json()["simSetId"] == states

    # The as-if picker offers the deal's own keys.
    offered = api.client.get("/api/burn-cost/region-perils", params={"programmeId": one}).json()["regionPerils"]
    assert {"US-GA-WS", "US-AL-WS", "US-FL-WS"} <= set(offered)
    assert "US-GA-WS" not in api.client.get("/api/burn-cost/region-perils").json()["regionPerils"]

    # A claim in the other state is worth zero to the filtered layer, and a claim in USD is converted.
    claim = api.client.post("/api/claims", json={
        "claimNo": f"C-{api.tag}", "programmeId": one, "eventName": "Ga storm", "occurrenceDatetime": "2026-09-05T12:00:00Z",
        "regionPerilKey": "US-GA-WS", "groundUpLoss": 60.0, "status": "CASE_RESERVE"})
    assert claim.status_code == 200, claim.text[:300]
    settled = api.client.post(f"/api/claims/evaluate/{one}")
    assert settled.status_code == 200 and settled.json()["totalCeded"] == 0.0, settled.text[:300]

    # A dollar claim on a sterling deal: 63.5 USD is 50 GBP, so 30 above the 20 attachment. Same in the burn.
    pounds = api.create("gbp", {"regionPerils": ["ALL"]}, states, status="QUOTED", currency="GBP").json()["programmeId"]
    made = api.client.post("/api/claims", json={
        "claimNo": f"G-{api.tag}", "programmeId": pounds, "eventName": "Al storm", "occurrenceDatetime": "2026-09-05T12:00:00Z",
        "regionPerilKey": "US-AL-WS", "groundUpLoss": 63.5, "currency": "USD", "status": "CASE_RESERVE"}).json()
    settled = api.client.post(f"/api/claims/evaluate/{pounds}").json()
    assert settled["totalCeded"] == pytest.approx(30.0, abs=1e-3) and settled["currency"] == "GBP"
    burn = api.client.post("/api/burn-cost/evaluate", json={
        "programmeId": pounds, "startYear": 2026, "endYear": 2026, "annualSeverityTrend": 0.0,
        "customOwnHistory": [{"year": 2026, "eventName": "Al storm", "occurrenceDatetime": "2026-09-05T12:00:00Z",
                              "regionPerilKey": "US-AL-WS", "groundUpLoss": 63.5, "sourceRef": f"claim:{made['claimId']}"}]})
    assert burn.status_code == 200, burn.text[:300]
    assert burn.json()["yearlyRows"][0]["cededLoss"] == pytest.approx(30.0, abs=1e-3)

    # A stored deal can still go stale (older data, a change of region map). Write that state directly.
    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.main import _sync_memory_aliases

    with get_session() as db:
        for pid in (one, two):
            db.get(ContractRecord, pid).sim_set_id = other
            rec = db.get(ContractRecord, pid)
            rec.graph_json = rec.graph_json.replace(states, other)
        db.commit()
    _sync_memory_aliases()
    get, post = api.client.get, api.client.post
    routes = {
        "rollup": lambda: get("/api/portfolio/rollup"),
        "csv": lambda: get("/api/exports/portfolio-csv"),
        "tearsheet": lambda: get("/api/exports/portfolio-tearsheet"),
        "gross-net": lambda: post("/api/allocation/gross-net", json={}),
        "ilw": lambda: post("/api/ilw/price", json={"regionPerils": ["US-FL-WS"], "triggerBn": 20.0, "limitM": 25.0}),
        "optimizer": lambda: post("/api/optimizer/baseline", json={}),
        "stress": lambda: post("/api/scenarios/reverse-stress", json={}),
        "layers": lambda: get("/api/optimizer/layers"),
        "retro ideas": lambda: post("/api/optimizer/retro-ideas", json={}),
        "plan": lambda: post("/api/business-plans/evaluate", json={}),
        "another deal": lambda: get("/api/programmes/prog-syn-001/deal-analytics"),
        "comparison": lambda: get("/api/portfolio/comparison"),
    }
    for name, call in routes.items():
        res = call()
        assert res.status_code == 422, (name, res.status_code, res.text[:300])
        detail = res.json()["detail"]
        assert one in detail and two in detail, (name, detail[:400])
        assert "matches nothing on the loss table" in detail, (name, detail[:400])
    for path in (f"/api/contracts/{one}/dossier", f"/api/exports/programme-tearsheet/{one}",
                 f"/api/exports/programme-tearsheet/{one}/excel", f"/api/programmes/{one}/layer-peril-el"):
        res = get(path)
        assert res.status_code == 422 and one in res.json()["detail"], (path, res.status_code, res.text[:300])
