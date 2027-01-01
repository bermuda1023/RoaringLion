"""Currency and FX gap fixes (F-026).

What these tests pin, in plain words:

1. An industry index is never converted. An ILW trigger is tested in the index's own
   currency. Only the payout is in the contract's currency. The DAG and the standalone
   ILW pricer agree for USD, EUR, GBP and JPY programmes.
2. The house (adjusted) view is applied in the loss table's currency first. The result is
   converted after. A programme cloned into GBP or JPY with every money term scaled by the
   rate gives exactly rate x the USD result, adjusted and unadjusted.
3. An explicit FX node converts only the stream it sits on. Other sources still convert on
   their own. Nothing is converted twice and nothing is missed.
4. A portfolio snapshot source is converted from the reporting currency to the programme's
   currency, and the manifest says so.
5. A book in several currencies is stated in one reporting currency. Rollup, optimizer and
   exports agree. An unknown currency is refused with a 4xx, never summed one-for-one.
6. A loss file's currency is read from the file or typed by the user. When nobody states it,
   that is recorded, nothing is converted on a guess, and the result carries a warning.
7. An unknown or blank currency is refused when a contract is created.
8. Tear sheets print the programme's currency, not a dollar sign.

Every expected number comes from a small reference written here in plain Python or numpy.
The references do not call the engine. In every table built here the rows of one occurrence
share (trial, day, event) and the table is sorted by (trial, day, event).
"""

from __future__ import annotations

import io
import re

import numpy as np
import pytest

from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import evaluate_portfolio_rollup, evaluate_programme_dag
from app.models.domain import (
    CurvePoint,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftRule,
    UpliftSet,
)
from app.models.enums import NodeType, ProgrammeStatus, ViewOfRisk
from app.services.currency import (
    CURRENCY_NOT_STATED,
    FX_PLAN_PROFILE_ID,
    REPORTING_CURRENCY,
    CurrencyError,
    currency_from_header,
    currency_from_values,
    resolve_loss_file_currency,
)
from app.services.lineage import LineageRegistry

# Plan rates, typed here by hand: US dollars per one unit of the currency.
USD_PER = {"USD": 1.0, "EUR": 1.09, "GBP": 1.27, "JPY": 0.0067}


def _rate(src: str, dst: str) -> float:
    """Reference rate: multiply an amount in `src` by this to state it in `dst`."""
    return USD_PER[src] / USD_PER[dst]


# ---------------------------------------------------------------------------
# Small builders
# ---------------------------------------------------------------------------

Row = tuple[int, int, int, int, float]  # trial, day, event id, region-peril index, loss


def _table(rows: list[Row], num_trials: int, currency: str = "USD", sim: str = "p5-sim") -> YeltTable:
    rows = sorted(rows, key=lambda r: (r[0], r[1], r[2]))
    return YeltTable(
        sim_set_id=sim,
        name=sim,
        event_catalog_id="CAT",
        num_trials=num_trials,
        currency=currency,
        trial_ids=np.array([r[0] for r in rows], dtype=np.uint32),
        day_of_year=np.array([r[1] for r in rows], dtype=np.uint16),
        event_ids=np.array([r[2] for r in rows], dtype=np.uint64),
        rp_ids=np.array([r[3] for r in rows], dtype=np.int32),
        losses=np.array([r[4] for r in rows], dtype=np.float64),
        content_hash=f"p5-{sim}-{currency}-{len(rows)}-{sum(r[4] for r in rows):.6f}",
        region_peril_keys=["US-FL-WS", "US-SE-WS"],
    )


def _node(node_id: str, node_type: NodeType, **params) -> GraphNodeSpec:
    return GraphNodeSpec(node_id=node_id, node_type=node_type, label=node_id, params=params)


def _edge(source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=f"{source}>{target}", source=source, target=target)


def _xl(limit: float, attachment: float, premium: float = 5.0) -> dict:
    return dict(
        occLimit=limit,
        occAttachment=attachment,
        placedShare=1.0,
        depositPremium=premium,
        reinstatementsUnlimited=True,
    )


def _deal(
    pid: str,
    nodes: list[GraphNodeSpec],
    edges: list[GraphEdgeSpec],
    currency: str = "USD",
    *,
    sim: str = "p5-sim",
    uplift: UpliftSet | None = None,
    premium: float = 5.0,
    limit: float = 50.0,
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name="P5 Cedent",
        programme_name=f"P5 {pid}",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.BOUND,
        sim_set_id=sim,
        uplift_set=uplift or UpliftSet(uplift_set_id="u-none", name="none", rules=[]),
        graph=GraphSpec(graph_id=f"g-{pid}", name=pid, nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=premium,
        limit=limit,
        rol=premium / limit,
        brokerage_pct=0.0,
        collateral_required=0.0,
        currency=currency,
        region_perils=["US-FL-WS"],
        perils=[],
    )


def _run(deal: ProgrammeDeal, table: YeltTable, view: ViewOfRisk = ViewOfRisk.UNADJUSTED, *, metrics: bool, **kw):
    """One evaluation. `metrics=False` is the fused Rust plan, `metrics=True` the Python walk."""
    return evaluate_programme_dag(
        deal, table, LineageRegistry(persist=False), views=[view], compute_metrics=metrics, **kw
    )


def _annual(deal, table, node: str, view: ViewOfRisk = ViewOfRisk.UNADJUSTED, **kw) -> list[list[float]]:
    """Annual loss by trial for one node, from both evaluation paths."""
    out = []
    for metrics in (False, True):
        _, vecs = _run(deal, table, view, metrics=metrics, **kw)
        out.append([float(x) for x in vecs["annual"][view.value][node]])
    return out


# ---------------------------------------------------------------------------
# Plain references. None of them calls the engine.
# ---------------------------------------------------------------------------


def _ref_occurrences(rows: list[Row], rate: float = 1.0, total_fn=None) -> dict[tuple[int, int, int], float]:
    """Occurrence totals. The total is first adjusted in table currency, then converted."""
    occ: dict[tuple[int, int, int], float] = {}
    for trial, day, event, _rp, loss in rows:
        occ[(trial, day, event)] = occ.get((trial, day, event), 0.0) + loss
    return {key: (total_fn(total) if total_fn else total) * rate for key, total in occ.items()}


def _ref_occ_xl(rows: list[Row], num_trials: int, limit: float, attachment: float, rate: float = 1.0, total_fn=None) -> list[float]:
    """Annual recovery of `limit xs attachment` per occurrence, unlimited reinstatements."""
    annual = [0.0] * num_trials
    for (trial, _day, _event), total in _ref_occurrences(rows, rate, total_fn).items():
        annual[trial - 1] += min(max(total - attachment, 0.0), limit)
    return annual


def _ref_source(rows: list[Row], num_trials: int, rate: float = 1.0, total_fn=None) -> list[float]:
    annual = [0.0] * num_trials
    for (trial, _day, _event), total in _ref_occurrences(rows, rate, total_fn).items():
        annual[trial - 1] += total
    return annual


def _ref_binary_ilw(rows: list[Row], num_trials: int, trigger: float, limit: float) -> list[float]:
    """Binary ILW: the year pays the limit when its largest index occurrence reaches the trigger."""
    largest = [0.0] * num_trials
    for (trial, _day, _event), total in _ref_occurrences(rows).items():
        largest[trial - 1] = max(largest[trial - 1], total)
    return [limit if x >= trigger else 0.0 for x in largest]


def _close(got, want, tol: float = 1e-9) -> None:
    assert len(got) == len(want), (got, want)
    for g, w in zip(got, want):
        assert abs(g - w) <= tol * max(1.0, abs(w)), (got, want)


# Two rows of one occurrence in trial 2 (two region-perils, same day and event id). Trial 4 is empty.
BASE_ROWS: list[Row] = [
    (1, 200, 1, 0, 40.0),
    (2, 210, 5, 0, 60.0),
    (2, 210, 5, 1, 40.0),
    (3, 220, 9, 0, 75.0),
]


# ---------------------------------------------------------------------------
# 1. Industry index and ILW
# ---------------------------------------------------------------------------

# Index in USD bn. Trial 1 is one occurrence split over two rows (30 + 12 = 42).
# Trial 2 sits just under the trigger. Trial 3 is over. Trial 4 has two occurrences of 25
# each: together they pass 40, but neither one does, so a binary cover does not pay.
INDEX_ROWS: list[Row] = [
    (1, 100, 1, 0, 30.0),
    (1, 100, 1, 1, 12.0),
    (2, 150, 2, 0, 39.0),
    (3, 160, 3, 0, 50.0),
    (4, 170, 7, 0, 25.0),
    (4, 190, 8, 0, 25.0),
]


@pytest.mark.parametrize("currency", ["USD", "EUR", "GBP", "JPY"])
def test_ilw_trigger_is_tested_in_index_currency_for_every_programme_currency(currency):
    from app.engine.ilw import evaluate_ilw_trial_payouts
    from app.models.enums import IlwTriggerType
    from app.models.phase1 import IlwPriceRequest

    index = _table(INDEX_ROWS, 5, sim="p5-index")
    # The programme's own table shares the index catalogue row for row. Its losses are not the index.
    own = _table([(t, d, e, rp, 7.0) for t, d, e, rp, _ in INDEX_ROWS], 5, sim="p5-own")
    deal = _deal(
        f"ilw-{currency}",
        [
            _node("idx", NodeType.INDUSTRY_INDEX_SOURCE),
            _node("ilw", NodeType.ILW_OPTION, trigger=40.0, limit=10.0, placedShare=1.0, depositPremium=1.0, triggerType="BINARY"),
        ],
        [_edge("idx", "ilw")],
        currency,
        sim="p5-own",
    )
    # Trigger 40 is in index currency. The payout of 10 is in the contract's currency.
    want = _ref_binary_ilw(INDEX_ROWS, 5, trigger=40.0, limit=10.0)
    assert want == [10.0, 0.0, 10.0, 0.0, 0.0]

    for got in _annual(deal, own, "ilw", industry_yelt=index):
        _close(got, want)

    # The index itself is shown unconverted on both paths.
    for got in _annual(deal, own, "idx", industry_yelt=index):
        _close(got, _ref_source(INDEX_ROWS, 5))

    # The standalone pricer gives the same payouts.
    standalone, _, _ = evaluate_ilw_trial_payouts(
        index,
        IlwPriceRequest(region_perils=["ALL"], trigger_type=IlwTriggerType.BINARY, trigger_bn=40.0, limit_m=10.0, currency=currency),
    )
    _close([float(x) for x in standalone], want)

    # The manifest says the index was left in its own currency.
    response, _ = _run(deal, own, metrics=True, industry_yelt=index)
    hashes = response.manifest.input_hashes
    assert "industry_index_currency" in hashes, hashes
    assert "not converted" in hashes["industry_index_currency"].lower(), hashes


# ---------------------------------------------------------------------------
# 2. House view first, conversion after
# ---------------------------------------------------------------------------


def _curve(x: float) -> float:
    """Factor 1.0 up to 50, 2.0 from 100, straight line between. Thresholds are in table currency."""
    if x <= 50.0:
        return 1.0
    if x >= 100.0:
        return 2.0
    return 1.0 + (x - 50.0) / 50.0


UPLIFT_CASES = {
    "curve": (
        UpliftRule(
            region_peril_key="ALL",
            curve_points=[CurvePoint(loss_threshold=50, factor=1.0), CurvePoint(loss_threshold=100, factor=2.0)],
        ),
        lambda loss: loss * _curve(loss),
    ),
    "additive": (UpliftRule(region_peril_key="ALL", additive_load=5.0), lambda loss: loss + 5.0),
    "max": (UpliftRule(region_peril_key="ALL", max_loss=50.0), lambda loss: min(loss, 50.0)),
    "min": (UpliftRule(region_peril_key="ALL", min_loss=50.0), lambda loss: max(loss, 50.0)),
    "flat": (UpliftRule(region_peril_key="ALL", flat_severity_factor=1.3), lambda loss: loss * 1.3),
}


@pytest.mark.parametrize("case", sorted(UPLIFT_CASES))
@pytest.mark.parametrize("currency", ["USD", "EUR", "GBP", "JPY"])
def test_house_view_is_applied_in_table_currency_then_converted(case, currency):
    rule, total_fn = UPLIFT_CASES[case]
    uplift = UpliftSet(uplift_set_id=f"u-{case}", name=case, content_hash=f"h-{case}", rules=[rule])
    table = _table(BASE_ROWS, 4)
    rate = _rate("USD", currency)
    # Layer 30 xs 50 in USD terms, restated in the programme's currency.
    limit, attachment = 30.0 * rate, 50.0 * rate
    deal = _deal(
        f"up-{case}-{currency}",
        [_node("src", NodeType.LOSS_SOURCE), _node("xl", NodeType.OCC_XL, **_xl(limit, attachment))],
        [_edge("src", "xl")],
        currency,
        uplift=uplift,
    )
    for view, fn in ((ViewOfRisk.ADJUSTED, total_fn), (ViewOfRisk.UNADJUSTED, None)):
        want_src = _ref_source(BASE_ROWS, 4, rate, fn)
        want_xl = _ref_occ_xl(BASE_ROWS, 4, limit, attachment, rate, fn)
        for got in _annual(deal, table, "src", view):
            _close(got, want_src)
        for got in _annual(deal, table, "xl", view):
            _close(got, want_xl)
        # Same deal in USD: the other currency must be exactly rate x the USD answer.
        usd_xl = _ref_occ_xl(BASE_ROWS, 4, 30.0, 50.0, 1.0, fn)
        _close(want_xl, [x * rate for x in usd_xl])


# ---------------------------------------------------------------------------
# 3. Explicit FX node
# ---------------------------------------------------------------------------

# USD losses 109 and 218 are EUR 100 and 200. A EUR 50 xs 80 layer pays 20 and 50.
FX_ROWS: list[Row] = [(1, 100, 101, 0, 109.0), (2, 100, 102, 1, 218.0)]


def test_explicit_fx_node_converts_only_its_own_stream():
    table = _table(FX_ROWS, 4)
    rate = _rate("USD", "EUR")
    want = _ref_occ_xl(FX_ROWS, 4, 50.0, 80.0, rate)
    _close(want, [20.0, 50.0, 0.0, 0.0], 1e-9)

    # Branch A goes through the FX node. Branch B does not. Both must be converted once.
    two_branch = _deal(
        "fx-two-branch",
        [
            _node("srcA", NodeType.LOSS_SOURCE),
            _node("srcB", NodeType.LOSS_SOURCE),
            _node("fx", NodeType.FX_CONVERSION),
            _node("xlA", NodeType.OCC_XL, **_xl(50.0, 80.0)),
            _node("xlB", NodeType.OCC_XL, **_xl(50.0, 80.0)),
        ],
        [_edge("srcA", "fx"), _edge("fx", "xlA"), _edge("srcB", "xlB")],
        "EUR",
    )
    for node in ("xlA", "xlB"):
        for got in _annual(two_branch, table, node):
            _close(got, want)
    response, _ = _run(two_branch, table, metrics=True)
    hashes = response.manifest.input_hashes
    assert hashes.get("fx_profile") == FX_PLAN_PROFILE_ID, hashes
    assert hashes.get("fx_conversion", "").startswith("USD->EUR@0.917431"), hashes
    assert any(k.startswith("fx_node:") for k in hashes), hashes
    assert any(step.entity_type == "FX_CONVERSION" for step in response.manifest.breadcrumb)

    # One source feeding both the FX node and a layer directly: still once each.
    shared = _deal(
        "fx-shared-source",
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("fx", NodeType.FX_CONVERSION),
            _node("xlA", NodeType.OCC_XL, **_xl(50.0, 80.0)),
            _node("xlB", NodeType.OCC_XL, **_xl(50.0, 80.0)),
        ],
        [_edge("src", "fx"), _edge("fx", "xlA"), _edge("src", "xlB")],
        "EUR",
    )
    for node in ("xlA", "xlB"):
        for got in _annual(shared, table, node):
            _close(got, want)

    # The only source feeds the FX node: the node does the conversion, at the rate typed on it.
    typed = _deal(
        "fx-typed-rate",
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("fx", NodeType.FX_CONVERSION, fxRate=0.5),
            _node("xl", NodeType.OCC_XL, **_xl(50.0, 80.0)),
        ],
        [_edge("src", "fx"), _edge("fx", "xl")],
        "EUR",
    )
    for got in _annual(typed, table, "xl"):
        _close(got, _ref_occ_xl(FX_ROWS, 4, 50.0, 80.0, 0.5))
    response, _ = _run(typed, table, metrics=False)
    assert any("0.5" in v for k, v in response.manifest.input_hashes.items() if k.startswith("fx_node:")), response.manifest.input_hashes

    # An FX node that is not wired in changes nothing.
    unwired = _deal(
        "fx-unwired",
        [_node("src", NodeType.LOSS_SOURCE), _node("fx", NodeType.FX_CONVERSION), _node("xl", NodeType.OCC_XL, **_xl(50.0, 80.0))],
        [_edge("src", "xl")],
        "EUR",
    )
    for got in _annual(unwired, table, "xl"):
        _close(got, want)


def test_fx_node_in_a_place_that_would_convert_twice_or_miss_is_refused():
    table = _table(FX_ROWS, 4)
    index = _table([(t, d, e, rp, 45.0) for t, d, e, rp, _ in FX_ROWS], 4, sim="p5-index")
    after_layer = _deal(
        "fx-after-layer",
        [_node("src", NodeType.LOSS_SOURCE), _node("xl", NodeType.OCC_XL, **_xl(50.0, 80.0)), _node("fx", NodeType.FX_CONVERSION)],
        [_edge("src", "xl"), _edge("xl", "fx")],
        "EUR",
    )
    in_series = _deal(
        "fx-in-series",
        [
            _node("src", NodeType.LOSS_SOURCE),
            _node("f1", NodeType.FX_CONVERSION),
            _node("f2", NodeType.FX_CONVERSION),
            _node("xl", NodeType.OCC_XL, **_xl(50.0, 80.0)),
        ],
        [_edge("src", "f1"), _edge("f1", "f2"), _edge("f2", "xl")],
        "EUR",
    )
    on_index = _deal(
        "fx-on-index",
        [
            _node("idx", NodeType.INDUSTRY_INDEX_SOURCE),
            _node("fx", NodeType.FX_CONVERSION),
            _node("ilw", NodeType.ILW_OPTION, trigger=40.0, limit=10.0, placedShare=1.0, depositPremium=1.0, triggerType="BINARY"),
        ],
        [_edge("idx", "fx"), _edge("fx", "ilw")],
        "EUR",
    )
    for deal in (after_layer, in_series, on_index):
        for metrics in (False, True):
            with pytest.raises(CurrencyError):
                _run(deal, table, metrics=metrics, industry_yelt=index)


# ---------------------------------------------------------------------------
# 4. Portfolio snapshot source
# ---------------------------------------------------------------------------


def test_portfolio_snapshot_source_is_converted_from_reporting_currency():
    own = _table([(1, 10, 1, 0, 10.0), (2, 10, 2, 0, 10.0)], 4, sim="p5-own")
    snapshot = np.array([109.0, 218.0])  # reporting currency, one value per row of the table
    for currency in ("USD", "EUR", "GBP"):
        rate = _rate(REPORTING_CURRENCY, currency)
        limit, attachment = 50.0, 80.0
        deal = _deal(
            f"snap-{currency}",
            [_node("pf", NodeType.PORTFOLIO_ROLLUP), _node("xl", NodeType.OCC_XL, **_xl(limit, attachment))],
            [_edge("pf", "xl")],
            currency,
            sim="p5-own",
        )
        want = [min(max(x * rate - attachment, 0.0), limit) for x in (109.0, 218.0)] + [0.0, 0.0]
        for got in _annual(deal, own, "xl", portfolio_unl_resolver=lambda scope, view: (snapshot, "snap-hash")):
            _close(got, want)
        response, _ = _run(deal, own, metrics=True, portfolio_unl_resolver=lambda scope, view: (snapshot, "snap-hash"))
        hashes = response.manifest.input_hashes
        assert hashes.get("portfolio_snapshot_currency") == REPORTING_CURRENCY, hashes
        if currency == REPORTING_CURRENCY:
            assert "portfolio_snapshot_fx" not in hashes, hashes
        else:
            assert hashes.get("portfolio_snapshot_fx", "").startswith(f"{REPORTING_CURRENCY}->{currency}@"), hashes
            assert hashes.get("fx_profile") == FX_PLAN_PROFILE_ID, hashes


# ---------------------------------------------------------------------------
# 5. Mixed-currency book
# ---------------------------------------------------------------------------


def _book_rows(seed: int = 7, num_trials: int = 240) -> list[Row]:
    """A small random book table. Some occurrences are split over two region-perils."""
    rng = np.random.default_rng(seed)
    rows: list[Row] = []
    event = 1000
    for trial in range(1, num_trials + 1):
        for _ in range(int(rng.integers(0, 4))):
            event += 1
            day = int(rng.integers(1, 366))
            loss = float(np.round(rng.gamma(1.2, 60.0), 3))
            if rng.random() < 0.3:
                rows.append((trial, day, event, 0, round(loss * 0.6, 3)))
                rows.append((trial, day, event, 1, round(loss * 0.4, 3)))
            else:
                rows.append((trial, day, event, 0, loss))
    return sorted(rows, key=lambda r: (r[0], r[1], r[2]))


def _book():
    num_trials = 240
    rows = _book_rows(num_trials=num_trials)
    table = _table(rows, num_trials, sim="p5-book")
    usd = _deal(
        "book-usd",
        [_node("src-u", NodeType.LOSS_SOURCE), _node("xl-u", NodeType.OCC_XL, **_xl(60.0, 70.0, premium=6.0))],
        [_edge("src-u", "xl-u")],
        "USD",
        sim="p5-book",
        premium=6.0,
        limit=60.0,
    )
    # Terms are in GBP. The USD table is converted to GBP for this programme.
    gbp = _deal(
        "book-gbp",
        [_node("src-g", NodeType.LOSS_SOURCE), _node("xl-g", NodeType.OCC_XL, **_xl(40.0, 90.0, premium=4.0))],
        [_edge("src-g", "xl-g")],
        "GBP",
        sim="p5-book",
        premium=4.0,
        limit=40.0,
    )
    ref_usd = _ref_occ_xl(rows, num_trials, 60.0, 70.0)
    ref_gbp = _ref_occ_xl(rows, num_trials, 40.0, 90.0, _rate("USD", "GBP"))
    return rows, table, usd, gbp, ref_usd, ref_gbp


def _rollup(programmes, table):
    return evaluate_portfolio_rollup(
        portfolio_id="p5-book",
        portfolio_name="P5 book",
        programmes=programmes,
        yelt=table,
        view=ViewOfRisk.UNADJUSTED,
        total_capital=500.0,
        lineage=LineageRegistry(persist=False),
        all_programmes={p.programme_id: p for p in programmes},
    )


def test_mixed_book_rollup_is_stated_in_the_reporting_currency():
    _rows, table, usd, gbp, ref_usd, ref_gbp = _book()
    to_usd = _rate("GBP", "USD")
    el_usd = sum(ref_usd) / len(ref_usd)
    el_gbp = sum(ref_gbp) / len(ref_gbp)
    assert el_usd > 1.0 and el_gbp > 1.0  # the layers are hit, so the check has teeth

    mixed = _rollup([usd, gbp], table)
    assert mixed.currency == REPORTING_CURRENCY
    assert mixed.expected_loss == pytest.approx(el_usd + el_gbp * to_usd, abs=2e-4)
    assert mixed.gross_premium == pytest.approx(6.0 + 4.0 * to_usd, abs=2e-4)
    by_programme = {row.programme_id: row for row in mixed.layer_allocations}
    assert by_programme["book-usd"].el == pytest.approx(el_usd, abs=2e-4)
    assert by_programme["book-usd"].limit == pytest.approx(60.0, abs=1e-9)
    assert by_programme["book-gbp"].el == pytest.approx(el_gbp * to_usd, abs=2e-4)
    assert by_programme["book-gbp"].limit == pytest.approx(40.0 * to_usd, abs=1e-4)
    assert by_programme["book-gbp"].premium == pytest.approx(4.0 * to_usd, abs=1e-4)

    # Tail of the summed book, from the reference annual vectors.
    total = np.array(ref_usd) + np.array(ref_gbp) * to_usd
    worst = np.sort(total)[::-1]
    by_rp = {int(pt.return_period): pt for pt in mixed.ep_curve}
    if 10 in by_rp:
        k = len(total) // 10
        assert by_rp[10].aep_tvar == pytest.approx(float(worst[:k].mean()), rel=1e-6, abs=1e-3)

    hashes = mixed.manifest.input_hashes
    assert hashes.get("book_currency") == REPORTING_CURRENCY, hashes
    assert hashes.get("fx_profile") == FX_PLAN_PROFILE_ID, hashes
    assert hashes.get("fx_conversion:GBP") == "GBP->USD@1.270000", hashes
    assert any(step.entity_type == "FX_CONVERSION" for step in mixed.manifest.breadcrumb)

    # A book in one currency stays in it and nothing is converted.
    only_gbp = _rollup([gbp], table)
    assert only_gbp.currency == "GBP"
    assert only_gbp.expected_loss == pytest.approx(el_gbp, abs=2e-4)
    assert only_gbp.gross_premium == pytest.approx(4.0, abs=1e-9)
    assert not any(k.startswith("fx_conversion:") for k in only_gbp.manifest.input_hashes)

    # The CSV says the currency and the rates. Its column units follow the book currency.
    from app.services.exports import build_portfolio_csv, build_portfolio_tearsheet_html

    csv_mixed = build_portfolio_csv(mixed)
    assert "Currency,USD" in csv_mixed
    assert "GBP->USD@1.270000" in csv_mixed and FX_PLAN_PROFILE_ID in csv_mixed
    csv_gbp = build_portfolio_csv(only_gbp)
    assert "Currency,GBP" in csv_gbp
    assert "(GBP M)" in csv_gbp and "($M)" not in csv_gbp
    html_gbp = build_portfolio_tearsheet_html(only_gbp)
    assert "£" in html_gbp and re.search(r"\$\d", html_gbp) is None
    assert re.search(r"\$\d", build_portfolio_tearsheet_html(mixed)) is not None


def test_optimizer_baseline_and_solve_agree_with_the_rollup_on_a_mixed_book():
    from app.engine.optimizer import OptimizerRequest, compute_optimizer_baseline, solve_portfolio_optimization

    _rows, table, usd, gbp, ref_usd, ref_gbp = _book()
    to_usd = _rate("GBP", "USD")
    el_total = sum(ref_usd) / len(ref_usd) + (sum(ref_gbp) / len(ref_gbp)) * to_usd
    premium_total = 6.0 + 4.0 * to_usd
    index = _table([(t, d, e, rp, 1.0) for t, d, e, rp, _ in _rows], table.num_trials, sim="p5-index")

    for granularity in ("DEAL", "LAYER"):
        req = OptimizerRequest(view=ViewOfRisk.UNADJUSTED, granularity=granularity, total_capital=500.0)
        baseline = compute_optimizer_baseline(req=req, programmes=[usd, gbp], yelt=table, ind_yelt=index)
        assert baseline.currency == REPORTING_CURRENCY
        assert baseline.fx_conversions.get("fx_conversion:GBP") == "GBP->USD@1.270000"
        assert baseline.fx_conversions.get("fx_profile") == FX_PLAN_PROFILE_ID
        assert baseline.expected_loss_m == pytest.approx(el_total, abs=2e-3)
        assert baseline.gross_premium_m == pytest.approx(premium_total, abs=2e-3)

        solved = solve_portfolio_optimization(
            req=req, programmes=[usd, gbp], yelt=table, ind_yelt=index, lineage=LineageRegistry(persist=False)
        )
        assert solved.currency == REPORTING_CURRENCY
        assert solved.before_expected_profit_m == pytest.approx(premium_total - el_total, abs=2e-3)
        assert solved.manifest.input_hashes.get("fx_conversion:GBP") == "GBP->USD@1.270000"
        assert solved.manifest.input_hashes.get("book_currency") == REPORTING_CURRENCY

    rollup = _rollup([usd, gbp], table)
    assert rollup.expected_loss == pytest.approx(el_total, abs=2e-4)


def test_unknown_currency_in_a_book_is_refused_by_name_not_summed():
    from app.engine.optimizer import OptimizerRequest, compute_optimizer_baseline

    _rows, table, usd, gbp, _ref_usd, _ref_gbp = _book()
    bad = gbp.model_copy(update={"currency": "ZZZ", "programme_id": "book-zzz", "programme_name": "P5 unknown currency"})
    with pytest.raises(CurrencyError, match="book-zzz"):
        _rollup([usd, bad], table)
    with pytest.raises(CurrencyError, match="book-zzz"):
        compute_optimizer_baseline(
            req=OptimizerRequest(view=ViewOfRisk.UNADJUSTED),
            programmes=[usd, bad],
            yelt=table,
            ind_yelt=_table([(t, d, e, rp, 1.0) for t, d, e, rp, _ in _rows], table.num_trials, sim="p5-index"),
        )


def test_hedge_snapshot_converts_every_programme_and_drops_none():
    from app.services.portfolio_snapshot import PortfolioScope, compute_unl_portfolio_events, programme_scope_contributions

    rows, table, usd, gbp, ref_usd, ref_gbp = _book()
    to_usd = _rate("GBP", "USD")
    events, _hash = compute_unl_portfolio_events([usd, gbp], table, ViewOfRisk.UNADJUSTED)
    by_trial = np.bincount(table.trial_ids.astype(np.int64) - 1, weights=events, minlength=table.num_trials)
    want = np.array(ref_usd) + np.array(ref_gbp) * to_usd
    np.testing.assert_allclose(by_trial, want, rtol=1e-9, atol=1e-9)

    # The rate is part of the snapshot's identity.
    _, usd_only_hash = compute_unl_portfolio_events([usd], table, ViewOfRisk.UNADJUSTED)
    assert _hash != usd_only_hash

    # One deal's share of a snapshot: a GBP deal is converted, it is not returned as zeros.
    part = programme_scope_contributions(gbp, PortfolioScope(), table, [ViewOfRisk.UNADJUSTED])
    part_by_trial = np.bincount(
        table.trial_ids.astype(np.int64) - 1, weights=part[ViewOfRisk.UNADJUSTED.value], minlength=table.num_trials
    )
    assert float(part_by_trial.sum()) > 1.0
    np.testing.assert_allclose(part_by_trial, np.array(ref_gbp) * to_usd, rtol=1e-9, atol=1e-9)

    bad = gbp.model_copy(update={"currency": "ZZZ", "programme_id": "book-zzz"})
    with pytest.raises(CurrencyError, match="book-zzz"):
        compute_unl_portfolio_events([usd, bad], table, ViewOfRisk.UNADJUSTED)


# ---------------------------------------------------------------------------
# 6. Currency of a loss file
# ---------------------------------------------------------------------------


def test_loss_file_currency_rules():
    # Typed by the user wins. Then the file. Then "not stated", with a warning.
    assert resolve_loss_file_currency("eur", None) == ("EUR", [])
    assert resolve_loss_file_currency(None, "GBP") == ("GBP", [])
    label, warnings = resolve_loss_file_currency(None, None)
    assert label == CURRENCY_NOT_STATED and warnings
    with pytest.raises(CurrencyError):
        resolve_loss_file_currency("USD", "EUR")  # the form and the file disagree
    with pytest.raises(CurrencyError):
        resolve_loss_file_currency("ZZZ", None)

    assert currency_from_values(["EUR", "eur ", "EUR"]) == "EUR"
    with pytest.raises(CurrencyError):
        currency_from_values(["EUR", "USD"])
    with pytest.raises(CurrencyError):
        currency_from_values(["ZZZ"])

    assert currency_from_header("Loss (EUR m)") == "EUR"
    assert currency_from_header("mean_loss_gbp") == "GBP"
    assert currency_from_header("loss_amount") is None


def test_table_with_no_stated_currency_is_not_converted_and_is_flagged():
    stated = _table(FX_ROWS, 4, currency="USD")
    assumed = _table(FX_ROWS, 4, currency=CURRENCY_NOT_STATED, sim="p5-assumed")
    deal = _deal(
        "assumed-eur",
        [_node("src", NodeType.LOSS_SOURCE), _node("xl", NodeType.OCC_XL, **_xl(50.0, 80.0))],
        [_edge("src", "xl")],
        "EUR",
    )
    # Stated USD: converted to EUR.
    for got in _annual(deal, stated, "xl"):
        _close(got, _ref_occ_xl(FX_ROWS, 4, 50.0, 80.0, _rate("USD", "EUR")))
    # Not stated: read as the programme's currency, one for one, and said out loud.
    for got in _annual(deal, assumed, "xl"):
        _close(got, _ref_occ_xl(FX_ROWS, 4, 50.0, 80.0, 1.0))
    for metrics in (False, True):
        response, _ = _run(deal, assumed, metrics=metrics)
        assert response.warnings and "currency" in response.warnings[0].lower(), response.warnings
        hashes = response.manifest.input_hashes
        assert hashes.get("loss_table_currency", "").startswith("ASSUMED"), hashes
        assert "fx_conversion" not in hashes, hashes
        assert any(step.entity_type == "FX_WARNING" for step in response.manifest.breadcrumb)
        clean, _ = _run(deal, stated, metrics=metrics)
        assert clean.warnings == []
        assert clean.manifest.input_hashes.get("fx_conversion", "").startswith("USD->EUR@0.917431")
        assert clean.manifest.input_hashes.get("fx_profile") == FX_PLAN_PROFILE_ID


# ---------------------------------------------------------------------------
# 8. Tear sheets
# ---------------------------------------------------------------------------


def test_tear_sheets_print_the_programme_currency():
    import openpyxl

    from app.services.exports import build_programme_tearsheet_html
    from app.services.tearsheet_excel import build_programme_tearsheet_excel

    table = _table(FX_ROWS, 4)

    def sheets(currency: str):
        deal = _deal(
            f"sheet-{currency}",
            [
                _node(f"src-{currency}", NodeType.LOSS_SOURCE),
                _node(f"xl-{currency}", NodeType.OCC_XL, **_xl(50.0, 80.0)),
                _node(f"px-{currency}", NodeType.PRICING_OUTPUT),
            ],
            [_edge(f"src-{currency}", f"xl-{currency}"), _edge(f"xl-{currency}", f"px-{currency}")],
            currency,
        )
        dag_eval, _ = evaluate_programme_dag(
            deal,
            table,
            LineageRegistry(persist=False),
            views=[ViewOfRisk.UNADJUSTED, ViewOfRisk.ADJUSTED],
            compute_metrics=True,
        )
        page = build_programme_tearsheet_html(deal, dag_eval)
        book = openpyxl.load_workbook(io.BytesIO(build_programme_tearsheet_excel(deal, dag_eval)))
        formats = {
            cell.number_format
            for ws in book.worksheets
            for row in ws.iter_rows()
            for cell in row
            if isinstance(cell.number_format, str)
        }
        return page, formats

    page, formats = sheets("GBP")
    assert "£" in page
    assert re.search(r"\$\s?\d", page) is None, re.findall(r".{20}\$\s?\d.{10}", page)[:3]
    assert any("£" in f for f in formats)
    assert not any("$" in f for f in formats), sorted(f for f in formats if "$" in f)

    page, formats = sheets("JPY")
    assert "¥" in page and re.search(r"\$\s?\d", page) is None
    assert any("¥" in f for f in formats) and not any("$" in f for f in formats)

    # A USD sheet is unchanged: still dollars.
    page, formats = sheets("USD")
    assert re.search(r"\$\d", page) is not None
    assert any("$" in f for f in formats) and not any("£" in f for f in formats)


# ===========================================================================
# The same rules through the API
# ===========================================================================

MASTER_SIM = "sim-synth-cat-v1-100k"
INDUSTRY_SIM = "ind-synth-cat-v1-100k"


class _Api:
    """Test client plus clean-up of every contract this file creates."""

    def __init__(self):
        import uuid

        from fastapi.testclient import TestClient

        from app.main import app

        self.client = TestClient(app, raise_server_exceptions=False)
        self.tag = uuid.uuid4().hex[:6]
        self.created: list[str] = []
        self._n = 0

    def uid(self, stem: str) -> str:
        """Layer and node ids must be unique across the whole store."""
        self._n += 1
        return f"{stem}-{self.tag}-{self._n}"

    def create(self, name: str, currency: str, graph: dict | None = None, *, expect: int = 200, **fields):
        body = {
            "cedentName": "P5 FX Test",
            "programmeName": f"{name} {self.tag}",
            "status": "QUOTED",
            "office": "BDA",
            "direction": "ASSUMED",
            "structure": "OCC_XL",
            "currency": currency,
            "limit": 50.0,
            "attachment": 80.0,
            "depositPremium": 5.0,
            "rol": 0.1,
            "regionPerils": ["US-FL-WS"],
            "perils": ["WS"],
            "simSetId": MASTER_SIM,
            "writtenLine": 1.0,
            "signedLine": 1.0,
            "treatyYear": 2027,
        }
        if graph is not None:
            body["graph"] = graph
        body.update(fields)
        res = self.client.post("/api/contracts", json=body)
        assert res.status_code == expect, res.text[:400]
        if res.status_code != 200:
            return res
        pid = res.json()["programmeId"]
        self.created.append(pid)
        return pid

    def evaluate(self, pid: str) -> dict:
        res = self.client.post(f"/api/programmes/{pid}/evaluate")
        assert res.status_code == 200, res.text[:400]
        return res.json()

    def el(self, pid: str, view: str = "UNADJUSTED") -> dict[str, float]:
        """Expected loss by node label for one view."""
        body = self.evaluate(pid)
        return {row["nodeLabel"]: row["el"] for row in body["views"][view]}

    def drop(self, pid: str) -> None:
        from app.db.database import get_session
        from app.db.models import ContractRecord
        from app.main import _sync_memory_aliases

        with get_session() as db:
            rec = db.get(ContractRecord, pid)
            if rec:
                db.delete(rec)
                db.commit()
        _sync_memory_aliases()
        if pid in self.created:
            self.created.remove(pid)

    def close(self) -> None:
        for pid in list(self.created):
            self.drop(pid)


@pytest.fixture(scope="module")
def api():
    handle = _Api()
    try:
        yield handle
    finally:
        handle.close()


def _graph(api: _Api, nodes: list[tuple[str, str, dict]], edges: list[tuple[str, str]]) -> dict:
    """Graph with store-unique node ids. Labels keep the short names used by the test."""
    ids = {name: api.uid(name) for name, _type, _params in nodes}
    return {
        "graphId": api.uid("g"),
        "name": "p5",
        "nodes": [
            {"nodeId": ids[name], "nodeType": node_type, "label": name, "params": params}
            for name, node_type, params in nodes
        ],
        "edges": [
            {"edgeId": api.uid("e"), "source": ids[a], "target": ids[b]} for a, b in edges
        ],
    }


def _master_occurrences(keep_region_perils: tuple[str, ...] | None = None):
    """Occurrence totals of the stored master table, by plain numpy. Returns (trial, total, trials)."""
    from app.engine.sim_generator import rp_keys_for
    from app.main import SIM_STORE

    table = SIM_STORE.get_yelt(MASTER_SIM)
    trial = table.trial_ids.astype(np.int64)
    day = table.day_of_year.astype(np.int64)
    event = table.event_ids.astype(np.int64)
    loss = table.losses.astype(np.float64)
    if keep_region_perils is not None:
        keys = rp_keys_for(table)
        allowed = [i for i, key in enumerate(keys) if key in keep_region_perils]
        mask = np.isin(table.rp_ids, allowed)
        trial, day, event, loss = trial[mask], day[mask], event[mask], loss[mask]
    order = np.lexsort((event, day, trial))
    trial, day, event, loss = trial[order], day[order], event[order], loss[order]
    first = np.r_[True, (trial[1:] != trial[:-1]) | (day[1:] != day[:-1]) | (event[1:] != event[:-1])]
    starts = np.flatnonzero(first)
    return trial[starts], np.add.reduceat(loss, starts), int(table.num_trials)


def _master_occ_xl_el(limit: float, attachment: float, rate: float = 1.0, keep: tuple[str, ...] | None = None) -> float:
    """Expected annual recovery of an unlimited-reinstatement occurrence layer on the master table."""
    _trial, totals, num_trials = _master_occurrences(keep)
    return float(np.minimum(np.maximum(totals * rate - attachment, 0.0), limit).sum() / num_trials)


def _xl_params(limit: float, attachment: float, premium: float = 5.0) -> dict:
    return {
        "occLimit": limit,
        "occAttachment": attachment,
        "placedShare": 1.0,
        "depositPremium": premium,
        "reinstatementsUnlimited": True,
    }


def test_api_ilw_pays_the_same_in_every_contract_currency(api):
    from app.main import SIM_STORE

    trigger, limit = 20.0, 25.0
    # Reference from the stored index table: the year pays when its largest occurrence reaches the trigger.
    index = SIM_STORE.get_yelt(INDUSTRY_SIM)
    order = np.lexsort((index.event_ids, index.day_of_year, index.trial_ids))
    trial = index.trial_ids[order].astype(np.int64)
    day = index.day_of_year[order].astype(np.int64)
    event = index.event_ids[order].astype(np.int64)
    first = np.r_[True, (trial[1:] != trial[:-1]) | (day[1:] != day[:-1]) | (event[1:] != event[:-1])]
    starts = np.flatnonzero(first)
    totals = np.add.reduceat(index.losses[order].astype(np.float64), starts)
    largest = np.zeros(index.num_trials)
    np.maximum.at(largest, trial[starts] - 1, totals)
    want = float(np.where(largest >= trigger, limit, 0.0).mean())
    assert 1.0 < want < limit

    book_tvar: dict[str, float] = {}
    for currency in ("USD", "EUR", "GBP", "JPY"):
        graph = _graph(
            api,
            [
                ("idx", "INDUSTRY_INDEX_SOURCE", {"simSetId": INDUSTRY_SIM, "sourceKind": "INDUSTRY_LOSS_RUN"}),
                ("ilw", "ILW_OPTION", {"limit": limit, "trigger": trigger, "triggerType": "BINARY", "placedShare": 1.0, "depositPremium": 2.0}),
            ],
            [("idx", "ilw")],
        )
        pid = api.create(f"ilw {currency}", currency, graph, structure="ILW", limit=limit)
        body = api.evaluate(pid)
        got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
        assert got["ilw"] == pytest.approx(want, abs=1e-4), (currency, got)
        hashes = body["manifest"]["inputHashes"]
        assert "industry_index_currency" in hashes and "fx_conversion" not in hashes, hashes

        priced = api.client.post(
            "/api/ilw/price",
            json={
                "regionPerils": ["ALL"],
                "triggerType": "BINARY",
                "triggerBn": trigger,
                "limitM": limit,
                "rol": 0.1,
                "currency": currency,
                "industrySimSetId": INDUSTRY_SIM,
                "portfolioView": "UNADJUSTED",
            },
        )
        assert priced.status_code == 200, priced.text[:300]
        assert priced.json()["expectedLossM"] == pytest.approx(want, abs=1e-4)
        assert priced.json()["currency"] == currency
        # The hedge figures compare the payout with the book. The book is restated in the ILW's currency.
        book_tvar[currency] = priced.json()["grossPortfolioTvar250M"]
        ilw_hashes = priced.json()["manifest"]["inputHashes"]
        if currency == "USD":
            assert "portfolio_fx" not in ilw_hashes
        else:
            assert ilw_hashes["portfolio_fx"].startswith(f"USD->{currency}@"), ilw_hashes
            assert ilw_hashes["fx_profile"] == FX_PLAN_PROFILE_ID
            rate = _rate("USD", currency)
            assert book_tvar[currency] == pytest.approx(book_tvar["USD"] * rate, abs=6e-5 * rate + 6e-5)

    bad = api.client.post("/api/ilw/price", json={"triggerBn": trigger, "limitM": limit, "currency": "ZZZ"})
    assert bad.status_code == 422, bad.text[:300]


def test_api_programme_cloned_into_gbp_and_jpy_gives_rate_times_the_usd_result(api):
    keep = ("US-FL-WS", "US-TX-WS", "US-SE-WS")
    uplift = {
        "name": "P5 house view",
        "rules": [
            {
                "regionPerilKey": "US-FL-WS",
                "region": "US-FL",
                "peril": "WS",
                "growthFactor": 1.1,
                "flatSeverityFactor": 1.1,
                # Thresholds are in the loss table's currency (USD) for every twin.
                "curvePoints": [
                    {"lossThreshold": 20.0, "factor": 1.18},
                    {"lossThreshold": 100.0, "factor": 1.08},
                    {"lossThreshold": 250.0, "factor": 1.0},
                ],
                "additiveLoad": 2.0,
                "maxLoss": 400.0,
            },
            {"regionPerilKey": "US-TX-WS", "region": "US-TX", "peril": "WS", "flatSeverityFactor": 1.06, "minLoss": 1.0},
        ],
    }

    def twin(currency: str) -> str:
        scale = _rate("USD", currency)
        graph = _graph(
            api,
            [
                ("src", "LOSS_SOURCE", {"simSetId": MASTER_SIM}),
                ("flt", "REGION_PERIL_FILTER", {"regionPerils": list(keep)}),
                ("occ", "OCC_XL", _xl_params(50.0 * scale, 80.0 * scale, 5.0 * scale)),
                (
                    "agg",
                    "AGG_XL",
                    {
                        "aggLimit": 35.0 * scale,
                        "aggAttachment": 95.0 * scale,
                        "perEventFranchise": 10.0 * scale,
                        "perEventCap": 60.0 * scale,
                        "depositPremium": 3.0 * scale,
                        "placedShare": 1.0,
                    },
                ),
            ],
            [("src", "flt"), ("flt", "occ"), ("flt", "agg")],
        )
        return api.create(
            f"twin {currency}",
            currency,
            graph,
            limit=85.0 * scale,
            attachment=80.0 * scale,
            depositPremium=8.0 * scale,
            upliftSet={**uplift, "upliftSetId": api.uid("upl")},
        )

    results = {ccy: api.evaluate(twin(ccy)) for ccy in ("USD", "GBP", "JPY")}
    usd = results["USD"]
    for view in ("UNADJUSTED", "ADJUSTED"):
        base = {row["nodeLabel"]: row["el"] for row in usd["views"][view]}
        assert base["occ"] > 0.5 and base["agg"] > 0.05
        for currency in ("GBP", "JPY"):
            rate = _rate("USD", currency)
            got = {row["nodeLabel"]: row["el"] for row in results[currency]["views"][view]}
            for label in ("src", "flt", "occ", "agg"):
                # Both sides are rounded to four places by the API.
                assert got[label] == pytest.approx(base[label] * rate, abs=6e-5 * rate + 6e-5), (view, currency, label)
    # The house view moves the answer, so the adjusted check is not the unadjusted one twice.
    adj = {row["nodeLabel"]: row["el"] for row in usd["views"]["ADJUSTED"]}
    raw = {row["nodeLabel"]: row["el"] for row in usd["views"]["UNADJUSTED"]}
    assert adj["occ"] > raw["occ"] * 1.02

    # Unadjusted occurrence layer against the table itself.
    for currency in ("USD", "GBP", "JPY"):
        rate = _rate("USD", currency)
        want = _master_occ_xl_el(50.0 * rate, 80.0 * rate, rate, keep)
        got = {row["nodeLabel"]: row["el"] for row in results[currency]["views"]["UNADJUSTED"]}
        assert got["occ"] == pytest.approx(want, abs=6e-5 * max(1.0, rate))
        hashes = results[currency]["manifest"]["inputHashes"]
        if currency == "USD":
            assert "fx_conversion" not in hashes
        else:
            assert hashes["fx_conversion"].startswith(f"USD->{currency}@") and hashes["fx_profile"] == FX_PLAN_PROFILE_ID


def test_api_fx_node_on_one_branch_leaves_the_other_branch_converted_once(api):
    want = _master_occ_xl_el(50.0, 80.0, _rate("USD", "EUR"))
    unconverted = _master_occ_xl_el(50.0, 80.0, 1.0)
    twice = _master_occ_xl_el(50.0, 80.0, _rate("USD", "EUR") ** 2)
    assert abs(want - unconverted) > 0.05 and abs(want - twice) > 0.05  # the three answers differ

    two_branch = _graph(
        api,
        [
            ("srcA", "LOSS_SOURCE", {"simSetId": MASTER_SIM}),
            ("srcB", "LOSS_SOURCE", {"simSetId": MASTER_SIM}),
            ("fx", "FX_CONVERSION", {}),
            ("xlA", "OCC_XL", _xl_params(50.0, 80.0)),
            ("xlB", "OCC_XL", _xl_params(50.0, 80.0)),
        ],
        [("srcA", "fx"), ("fx", "xlA"), ("srcB", "xlB")],
    )
    body = api.evaluate(api.create("fx two branch", "EUR", two_branch))
    got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
    assert got["xlA"] == pytest.approx(want, abs=1e-4)
    assert got["xlB"] == pytest.approx(want, abs=1e-4)
    hashes = body["manifest"]["inputHashes"]
    assert hashes["fx_profile"] == FX_PLAN_PROFILE_ID
    assert hashes["fx_conversion"].startswith("USD->EUR@0.917431")
    assert any(key.startswith("fx_node:") for key in hashes), hashes

    # The only source feeds the FX node: the node converts, and the rate is still in the manifest.
    explicit = _graph(
        api,
        [
            ("src", "LOSS_SOURCE", {"simSetId": MASTER_SIM}),
            ("fx", "FX_CONVERSION", {}),
            ("xl", "OCC_XL", _xl_params(50.0, 80.0)),
        ],
        [("src", "fx"), ("fx", "xl")],
    )
    body = api.evaluate(api.create("fx explicit", "EUR", explicit))
    got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
    assert got["xl"] == pytest.approx(want, abs=1e-4)
    hashes = body["manifest"]["inputHashes"]
    assert hashes["fx_profile"] == FX_PLAN_PROFILE_ID
    assert any(key.startswith("fx_node:") and "0.917431" in value for key, value in hashes.items()), hashes

    # The canvas offers the node.
    templates = api.client.get("/api/graph-templates")
    if templates.status_code == 200:
        assert any(t.get("nodeType") == "FX_CONVERSION" for t in templates.json())


def _bound_programme(api: _Api, name: str, currency: str, limit: float, attachment: float, premium: float) -> str:
    graph = _graph(
        api,
        [
            ("src", "LOSS_SOURCE", {"simSetId": MASTER_SIM}),
            ("xl", "OCC_XL", _xl_params(limit, attachment, premium)),
            ("px", "PRICING_OUTPUT", {}),
        ],
        [("src", "xl"), ("xl", "px")],
    )
    return api.create(name, currency, graph, status="BOUND", limit=limit, attachment=attachment, depositPremium=premium, rol=premium / limit)


def _book_state(api: _Api) -> dict:
    rollup = api.client.get("/api/portfolio/rollup?view=UNADJUSTED&totalCapital=160")
    assert rollup.status_code == 200, rollup.text[:300]
    # The bound book only, so the optimizer looks at the same deals as the rollup.
    baseline = api.client.post("/api/optimizer/baseline", json={"view": "UNADJUSTED", "includedStatuses": ["BOUND"]})
    assert baseline.status_code == 200, baseline.text[:300]
    return {"rollup": rollup.json(), "baseline": baseline.json()}


def test_api_mixed_currency_book_is_converted_to_one_reporting_currency(api):
    to_usd = _rate("GBP", "USD")
    # A GBP programme on the USD table: 50 xs 80 in GBP, premium 5 GBP.
    el_gbp = _master_occ_xl_el(50.0, 80.0, _rate("USD", "GBP"))
    assert el_gbp > 1.0

    gbp = _bound_programme(api, "book gbp", "GBP", 50.0, 80.0, 5.0)
    mixed = _book_state(api)
    api.drop(gbp)
    # The same risk written in USD: every money term times the rate.
    usd = _bound_programme(api, "book usd twin", "USD", 50.0 * to_usd, 80.0 * to_usd, 5.0 * to_usd)
    twin = _book_state(api)
    api.drop(usd)

    rollup = mixed["rollup"]
    assert rollup["currency"] == REPORTING_CURRENCY
    row = next(r for r in rollup["layerAllocations"] if r["programmeId"] == gbp)
    assert row["el"] == pytest.approx(el_gbp * to_usd, abs=2e-4)
    assert row["limit"] == pytest.approx(50.0 * to_usd, abs=1e-4)
    assert row["premium"] == pytest.approx(5.0 * to_usd, abs=1e-4)
    hashes = rollup["manifest"]["inputHashes"]
    assert hashes.get("book_currency") == REPORTING_CURRENCY, hashes
    assert hashes.get("fx_profile") == FX_PLAN_PROFILE_ID, hashes
    assert hashes.get("fx_conversion:GBP") == "GBP->USD@1.270000", hashes

    # Every book total equals the USD twin's: loss, premium, hedge recovery, profit, tails.
    for key in ("expectedLoss", "grossPremium", "expectedRip", "expectedHedgeRecovery", "expectedProfit", "portfolioTvar250", "deployedCollateral"):
        assert rollup[key] == pytest.approx(twin["rollup"][key], abs=2e-4), key
    twin_row = next(r for r in twin["rollup"]["layerAllocations"] if r["programmeId"] == usd)
    for key in ("el", "limit", "premium", "standaloneTvar250", "eulerCotvar250"):
        assert row[key] == pytest.approx(twin_row[key], abs=2e-4), key

    # The optimizer baseline is in the same currency and gives the twin's numbers.
    baseline = mixed["baseline"]
    assert baseline["currency"] == REPORTING_CURRENCY
    assert baseline["fxConversions"].get("fx_conversion:GBP") == "GBP->USD@1.270000"
    assert baseline["fxConversions"].get("fx_profile") == FX_PLAN_PROFILE_ID
    for key in ("expectedLossM", "grossPremiumM", "expectedProfitM", "deployedCapitalM", "netIncomeM"):
        assert baseline[key] == pytest.approx(twin["baseline"][key], abs=2e-4), key
    assert baseline["tvarByRp"] == pytest.approx(twin["baseline"]["tvarByRp"], abs=2e-4)
    assert twin["baseline"]["fxConversions"] == {}


def test_api_book_with_an_unknown_currency_is_refused_with_4xx(api):
    from app.db.database import get_session
    from app.db.models import ContractRecord
    from app.main import _sync_memory_aliases

    # A contract cannot be created in an unknown currency any more, so plant an old record.
    pid = _bound_programme(api, "book legacy", "USD", 50.0, 80.0, 5.0)
    with get_session() as db:
        rec = db.get(ContractRecord, pid)
        rec.currency = "ZZZ"
        db.commit()
    _sync_memory_aliases()
    try:
        calls = {
            "rollup": api.client.get("/api/portfolio/rollup?view=UNADJUSTED&totalCapital=160"),
            "baseline": api.client.post("/api/optimizer/baseline", json={"view": "UNADJUSTED", "includedStatuses": ["BOUND"]}),
            "csv": api.client.get("/api/exports/portfolio-csv?view=UNADJUSTED&totalCapital=160"),
            "tearsheet": api.client.get("/api/exports/portfolio-tearsheet?view=UNADJUSTED&totalCapital=160"),
            "evaluate": api.client.post(f"/api/programmes/{pid}/evaluate"),
        }
        for name, res in calls.items():
            assert 400 <= res.status_code < 500, (name, res.status_code, res.text[:200])
            assert "ZZZ" in res.text, (name, res.text[:200])
    finally:
        api.drop(pid)


def test_api_unknown_or_blank_currency_is_refused_at_create(api):
    for bad in ("ZZZ", "", "   ", "US$"):
        res = api.create("bad currency", bad, expect=422)
        assert "currency" in res.text.lower()
    # Lower case and padding are cleaned, not refused.
    pid = api.create("lower case", " eur ")
    stored = next(c for c in api.client.get("/api/contracts").json() if c["programmeId"] == pid)
    assert stored["currency"] == "EUR"


# Amounts in whole units. Trial 1 has one occurrence split over two region-perils.
INTAKE_ROWS = [
    (1, 200, 11, 60_000_000, "EU-DE-WS"),
    (1, 200, 11, 49_000_000, "US-NE-WS"),
    (1, 250, 12, 30_000_000, "EU-DE-WS"),
    (2, 100, 21, 95_000_000, "EU-DE-WS"),
    (3, 300, 31, 200_000_000, "EU-DE-WS"),
    (3, 310, 32, 85_000_000, "EU-DE-WS"),
]
INTAKE_TRIALS = 8


def _intake_csv(currencies: list[str] | None = None, loss_header: str = "loss_usd") -> bytes:
    """`loss_usd` is the upload template's name for "whole units". It does not state a currency."""
    lines = [f"trial_id,event_id,{loss_header},day,region_peril_key" + (",currency" if currencies else "")]
    for i, (trial, day, event, loss, rp) in enumerate(INTAKE_ROWS):
        line = f"{trial},{event},{loss},{day},{rp}"
        if currencies:
            line += f",{currencies[i % len(currencies)]}"
        lines.append(line)
    return ("\n".join(lines) + "\n").encode()


def _intake_ref(rate: float) -> float:
    """50m xs 80m per occurrence, unlimited reinstatements, amounts in millions."""
    occ: dict[tuple[int, int, int], float] = {}
    for trial, day, event, loss, _rp in INTAKE_ROWS:
        occ[(trial, day, event)] = occ.get((trial, day, event), 0.0) + loss / 1e6 * rate
    return sum(min(max(total - 80.0, 0.0), 50.0) for total in occ.values()) / INTAKE_TRIALS


def _upload(api: _Api, name: str, body: bytes, **form):
    data = {
        "name": f"{name} {api.tag}",
        "num_trials": str(INTAKE_TRIALS),
        "loss_col": "loss_usd",
        "day_col": "day",
        "region_peril_col": "region_peril_key",
    }
    data.update(form)
    return api.client.post("/api/sim-sets/ingest/yelt", files={"file": (f"{name}.csv", body, "text/csv")}, data=data)


def _eur_layer_on(api: _Api, sim_set_id: str, name: str) -> dict:
    graph = _graph(
        api,
        [("src", "LOSS_SOURCE", {"simSetId": sim_set_id}), ("xl", "OCC_XL", _xl_params(50.0, 80.0))],
        [("src", "xl")],
    )
    return api.evaluate(api.create(name, "EUR", graph, simSetId=sim_set_id, regionPerils=["EU-DE-WS"]))


def test_api_loss_file_currency_is_read_typed_or_recorded_as_assumed(api):
    assert _intake_ref(1.0) == pytest.approx(12.375)
    converted = _intake_ref(_rate("USD", "EUR"))
    assert abs(converted - 12.375) > 1.0

    # 1. The file carries its currency in a column: EUR. A EUR programme is not converted.
    res = _upload(api, "p5 eur column", _intake_csv(["EUR"]))
    assert res.status_code == 200, res.text[:300]
    detail = res.json()
    assert detail["currency"] == "EUR" and detail["currencyStated"] is True
    body = _eur_layer_on(api, detail["simSetId"], "eur on eur file")
    got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
    assert got["xl"] == pytest.approx(12.375, abs=1e-4)
    assert "fx_conversion" not in body["manifest"]["inputHashes"]
    assert body["warnings"] == []

    # 2. Nobody states the currency: recorded as not stated, never stamped USD, not converted, and flagged.
    res = _upload(api, "p5 no currency", _intake_csv())
    assert res.status_code == 200, res.text[:300]
    detail = res.json()
    assert detail["currency"] == CURRENCY_NOT_STATED and detail["currencyStated"] is False
    assert any("currency" in w.lower() for w in detail["warnings"]), detail["warnings"]
    body = _eur_layer_on(api, detail["simSetId"], "eur on unstated file")
    got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
    assert got["xl"] == pytest.approx(12.375, abs=1e-4)
    assert body["warnings"] and "currency" in body["warnings"][0].lower()
    hashes = body["manifest"]["inputHashes"]
    assert hashes["loss_table_currency"].startswith("ASSUMED EUR"), hashes
    assert "fx_conversion" not in hashes

    # 3. The currency is typed on the upload: USD. Now the EUR programme is converted, and it says so.
    res = _upload(api, "p5 typed usd", _intake_csv(), currency="usd")
    assert res.status_code == 200, res.text[:300]
    detail = res.json()
    assert detail["currency"] == "USD" and detail["currencyStated"] is True
    body = _eur_layer_on(api, detail["simSetId"], "eur on usd file")
    got = {row["nodeLabel"]: row["el"] for row in body["views"]["UNADJUSTED"]}
    assert got["xl"] == pytest.approx(converted, abs=1e-4)
    hashes = body["manifest"]["inputHashes"]
    assert hashes["fx_conversion"].startswith("USD->EUR@0.917431") and hashes["fx_profile"] == FX_PLAN_PROFILE_ID
    assert body["warnings"] == []

    # 4. A currency in the loss column header is read.
    res = _upload(api, "p5 header gbp", _intake_csv(loss_header="loss_gbp"), loss_col="loss_gbp", loss_unit="USD")
    assert res.status_code == 200, res.text[:300]
    assert res.json()["currency"] == "GBP"

    # 5. Refused, with a 4xx and a reason: mixed currencies, form and file disagreeing, an unknown code.
    for name, payload, form in (
        ("p5 mixed", _intake_csv(["EUR", "USD"]), {}),
        ("p5 clash", _intake_csv(["EUR"]), {"currency": "USD"}),
        ("p5 unknown", _intake_csv(), {"currency": "ZZZ"}),
    ):
        res = _upload(api, name, payload, **form)
        assert 400 <= res.status_code < 500, (name, res.status_code, res.text[:200])
        assert "currenc" in res.text.lower(), (name, res.text[:200])


def test_api_drop_in_accepts_a_typed_currency_and_refuses_a_mixed_file(api):
    from app.main import SIM_STORE

    typed = api.client.post(
        "/api/intake/drop-in",
        files={"file": (f"p5_drop_{api.tag}.csv", _intake_csv(), "text/csv")},
        data={"num_trials": str(INTAKE_TRIALS), "currency": "GBP"},
    )
    assert typed.status_code == 200, typed.text[:300]
    assert SIM_STORE.get_yelt(typed.json()["simSetId"]).currency == "GBP"

    column = api.client.post(
        "/api/intake/drop-in",
        files={"file": (f"p5_drop_eur_{api.tag}.csv", _intake_csv(["EUR"]), "text/csv")},
        data={"num_trials": str(INTAKE_TRIALS)},
    )
    assert column.status_code == 200, column.text[:300]
    assert SIM_STORE.get_yelt(column.json()["simSetId"]).currency == "EUR"

    unstated = api.client.post(
        "/api/intake/drop-in",
        files={"file": (f"p5_drop_none_{api.tag}.csv", _intake_csv(), "text/csv")},
        data={"num_trials": str(INTAKE_TRIALS)},
    )
    assert unstated.status_code == 200, unstated.text[:300]
    assert SIM_STORE.get_yelt(unstated.json()["simSetId"]).currency == CURRENCY_NOT_STATED

    mixed = api.client.post(
        "/api/intake/drop-in",
        files={"file": (f"p5_drop_mixed_{api.tag}.csv", _intake_csv(["EUR", "USD"]), "text/csv")},
        data={"num_trials": str(INTAKE_TRIALS)},
    )
    assert 400 <= mixed.status_code < 500, (mixed.status_code, mixed.text[:200])
