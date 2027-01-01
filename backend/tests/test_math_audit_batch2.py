"""Batch 2 of the mathematical and deep-logic audit.

M-04 structure vocabulary and ILW rate-on-line, M-05 collateral credit parity,
M-06 programme simulation resolution, M-07 partial-deal premium and limit,
M-08 Cat XL subject by book peril, M-11 brokerage and experience blend,
M-12 closed-form RIP premium, M-15 stochastic RIP in risk, M-21 hours
clauses and quota-share collateral release.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import numpy as np
import pytest

from app.engine.allocation import RetroAllocationRequest, compute_gross_net_retro_allocation
from app.engine.burn_cost import group_by_hours_clause
from app.engine.optimizer import (
    OptimizerRequest,
    RetroPackageLayer,
    _build_vectors,
    _compute_portfolio_snapshot,
    _deployed_collateral,
    _loss_covariance,
    _loss_net_of_rip,
    _pnl_covariance,
    _portfolio_constraint_breaches,
    _return_period_roc_pct,
    _solve_max_sharpe_qp,
)
from app.engine.pricing_periods_fx import TechnicalPricingRequest, compute_technical_pricing
from app.engine.retro_market import (
    RETRO_ENGINE_REV,
    _candidate_item,
    active_book_event_losses,
    build_multi_peril_ilw_items,
    build_quota_share_retro_item,
    quota_share_capital_1x,
)
from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.engine.slice_runner import _resolve_prog_yelt, evaluate_portfolio_rollup
from app.models.domain import (
    DeterministicLossRow,
    GraphEdgeSpec,
    GraphNodeSpec,
    GraphSpec,
    ProgrammeDeal,
    UpliftSet,
)
from app.models.enums import (
    ContractDirection,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.services.lineage import LineageRegistry
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV
from app.services.portfolio_snapshot import _accumulate_unl_events, compute_unl_portfolio_events


def _yelt(
    losses: list[float],
    *,
    trials: list[int] | None = None,
    events: list[int] | None = None,
    keys: list[str] | None = None,
    num_trials: int | None = None,
    content_hash: str = "house",
) -> YeltTable:
    n = len(losses)
    trial_ids = trials or list(range(1, n + 1))
    return YeltTable(
        sim_set_id=content_hash,
        name=content_hash,
        event_catalog_id=content_hash,
        num_trials=num_trials if num_trials is not None else (max(trial_ids) if trial_ids else n),
        currency="USD",
        trial_ids=np.asarray(trial_ids, dtype=np.uint32),
        event_ids=np.asarray(events or list(range(1, n + 1)), dtype=np.uint64),
        day_of_year=np.full(n, 200, dtype=np.uint16),
        rp_ids=np.asarray([RP_TO_ID[k] for k in (keys or ["US-FL-WS"] * n)], dtype=np.int32),
        losses=np.asarray(losses, dtype=np.float64),
        content_hash=content_hash,
    )


def _deal(
    nodes: list[GraphNodeSpec],
    edges: list[GraphEdgeSpec],
    **overrides,
) -> ProgrammeDeal:
    deal = ProgrammeDeal(
        programme_id="p",
        cedent_name="Cedent",
        programme_name="Programme",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.ASSUMED,
        structure=StructureType.OCC_XL,
        currency="USD",
        sim_set_id="house",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=0.0,
        limit=0.0,
        rol=0.0,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )
    return deal.model_copy(update=overrides) if overrides else deal


def _xl(node_id: str, limit: float, premium: float, share: float) -> GraphNodeSpec:
    return GraphNodeSpec(
        node_id=node_id,
        node_type=NodeType.OCC_XL,
        label=node_id,
        params={
            "occLimit": limit,
            "occAttachment": 0.0,
            "placedShare": share,
            "depositPremium": premium,
            "reinstatements": 1,
        },
    )


def _source() -> GraphNodeSpec:
    return GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source")


def _edge(edge_id: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=edge_id, source="src", target=target, sign=1, weight=1.0)


def _request(**overrides) -> OptimizerRequest:
    base = dict(
        total_capital=100.0,
        granularity="LAYER",
        view=ViewOfRisk.UNADJUSTED,
        included_statuses=[ProgrammeStatus.QUOTED],
    )
    base.update(overrides)
    return OptimizerRequest(**base)


def _book_row(**overrides) -> dict:
    row = {
        "layer_key": "a",
        "programme_id": "p",
        "layer_id": "a",
        "cedent_name": "Cedent",
        "programme_name": "Programme",
        "layer_name": "A",
        "direction": "ASSUMED",
        "status": "QUOTED",
        "region_perils": ["US-FL-WS"],
        "current_share": 1.0,
        "prem_1x": 4.0,
        "el_1x": 2.0,
        "profit_1x": 2.0,
        "limit_1x": 20.0,
        "capital_1x": 16.0,
        "cover_limit_m": 20.0,
        "layer_structure": "OCCURRENCE",
    }
    row.update(overrides)
    return row


def test_engine_revisions():
    assert SOLVER_ENGINE_REV == 10
    assert RETRO_ENGINE_REV == 10


def test_m04_package_layer_accepts_proportional_and_ilw(monkeypatch):
    common = dict(
        stack_position=1,
        added_step=1,
        attachment_m=0.0,
        limit_m=10.0,
        exhaust_m=10.0,
        line_pct=100.0,
        line_limit_m=10.0,
        lol_pct=100.0,
        rol_pct=20.0,
        premium_m=2.0,
        expected_recovery_m=1.0,
        net_cost_m=1.0,
        tvar250_relief_m=0.0,
        attach_probability_pct=5.0,
        exhaust_probability_pct=1.0,
    )
    assert RetroPackageLayer(structure="PROPORTIONAL", **common).structure == "PROPORTIONAL"
    assert RetroPackageLayer(structure="ILW", **common).structure == "ILW"

    captured: list[float] = []

    def _capture(_yelt_arg, req):
        captured.append(float(req.rol))
        return np.zeros(_yelt_arg.num_trials), np.zeros(0), 0

    monkeypatch.setattr("app.engine.retro_market.evaluate_ilw_trial_payouts", _capture)
    industry = _yelt([50.0, 0.0, 0.0, 0.0], content_hash="industry")
    build_multi_peril_ilw_items(industry)
    assert captured == [0.20, 0.18, 0.14, 0.12, 0.13]
    assert 0.22 not in captured


def test_m05_collateral_credit_matches_across_solver_snapshot_and_catalogue():
    market = _candidate_item(
        structure="OCCURRENCE",
        attachment=10.0,
        limit=50.0,
        rol_pct=10.0,
        recovery=np.zeros(4),
    )
    assert market["limit_1x"] == 0.0
    assert market["cover_limit_m"] == pytest.approx(50.0)
    assert market["contract_limit_1x"] == pytest.approx(50.0)

    assumed = _book_row()
    retro = _book_row(
        layer_key="r",
        layer_id="r",
        layer_name="Retro",
        direction="EXTERNAL_RETRO",
        prem_1x=5.0,
        el_1x=1.0,
        profit_1x=-4.0,
        limit_1x=0.0,
        cover_limit_m=50.0,
        capital_1x=5.0,
        retro_market=True,
    )
    items = [assumed, retro]
    weights = np.array([1.0, 1.0])
    assert _deployed_collateral(items, weights, 0.0) == pytest.approx(21.0)
    credited = _deployed_collateral(items, weights, 0.10)
    assert credited == pytest.approx(16.0)

    mat = np.zeros((2, 4), dtype=np.float64)
    tight = OptimizerRequest(
        total_capital=100.0,
        retro_collateral_credit_pct=10.0,
        max_deployed_collateral=18.0,
        view=ViewOfRisk.UNADJUSTED,
    )
    assert "fund_capital" not in _portfolio_constraint_breaches(tight, items, mat, weights)
    raw_req = tight.model_copy(update={"retro_collateral_credit_pct": 0.0})
    assert "fund_capital" in _portfolio_constraint_breaches(raw_req, items, mat, weights)

    snap, _, _ = _compute_portfolio_snapshot(items, mat, weights, 100.0, retro_collateral_credit_pct=10.0)
    assert snap.deployed_collateral_m == pytest.approx(credited)

    from app.engine.frontier_sweep import _catalogue_metric

    assert _catalogue_metric("collateral", items, mat, weights, tight, None) == pytest.approx(credited)


def test_m06_programmes_use_their_assigned_simulation():
    house = _yelt([1.0, 1.0, 1.0, 1.0], content_hash="house")
    custom = _yelt([40.0, 40.0, 40.0, 40.0], content_hash="storm")
    industry = _yelt([0.0, 0.0, 0.0, 0.0], content_hash="industry")
    missing = _deal([_source(), _xl("a", 100.0, 8.0, 1.0)], [_edge("e", "a")], sim_set_id="missing")
    resolved = _resolve_prog_yelt(missing, house, {"storm": custom}, industry)
    assert resolved.content_hash == "blank-yelt"
    assert resolved.losses.size == 0

    deal = missing.model_copy(update={"sim_set_id": "storm"})
    events, _sig = compute_unl_portfolio_events(
        [deal],
        house,
        ViewOfRisk.UNADJUSTED,
        yelt_by_sim_id={"storm": custom},
    )
    assert float(np.sum(events)) == pytest.approx(160.0)

    house_two = _yelt([1.0, 1.0], events=[7, 8], num_trials=2, content_hash="house")
    extra = np.zeros(2, dtype=np.float64)
    _accumulate_unl_events(
        extra,
        house_two,
        np.array([99.0]),
        _yelt([99.0], events=[9], num_trials=2, content_hash="storm"),
    )
    # A book-view EventID that is not on the house catalogue still lands on that book year.
    assert extra.tolist() == pytest.approx([99.0, 0.0])
    _accumulate_unl_events(
        extra,
        house_two,
        np.array([99.0]),
        _yelt([99.0], trials=[2], events=[8], num_trials=2, content_hash="storm"),
    )
    assert extra.tolist() == pytest.approx([99.0, 99.0])

    items, mat = _build_vectors(
        [deal],
        house,
        industry,
        _request(),
        yelt_by_sim_id={"storm": custom},
    )
    assert items[0]["el_1x"] == pytest.approx(40.0)
    assert float(np.mean(mat[0])) == pytest.approx(40.0)


def test_m07_partial_deal_premium_and_limit_use_placed_layers_only():
    deal = _deal(
        [_source(), _xl("a", 80.0, 40.0, 0.5), _xl("b", 120.0, 30.0, 0.0)],
        [_edge("e1", "a"), _edge("e2", "b")],
        signed_line=0.5,
        deposit_premium=70.0,
        limit=200.0,
    )
    items, _mat = _build_vectors(
        [deal],
        _yelt([10.0, 10.0, 10.0, 10.0]),
        _yelt([0.0, 0.0, 0.0, 0.0], content_hash="industry"),
        _request(granularity="DEAL"),
    )
    assert len(items) == 1
    # One line over both layers, by limit: 80 at 50% and 120 at 0%.
    line = items[0]["current_share"]
    assert line == pytest.approx(0.2)
    # Our money is that of the signed layer alone: half of 40 premium and of 80 limit.
    assert items[0]["prem_1x"] * line == pytest.approx(20.0)
    assert items[0]["limit_1x"] * line == pytest.approx(40.0)


def test_m08_cat_xl_subject_follows_the_active_book_perils():
    yelt = _yelt([10.0, 90.0], keys=["US-FL-WS", "US-CA-EQ"])
    filtered = active_book_event_losses(yelt, [{"direction": "ASSUMED", "region_perils": ["US-FL-WS"]}])
    assert filtered.tolist() == pytest.approx([10.0, 0.0])
    kept = active_book_event_losses(yelt, [{"direction": "ASSUMED", "region_perils": []}])
    assert kept.tolist() == pytest.approx([10.0, 90.0])


def test_m11_brokerage_and_experience_blend_change_income_not_the_loss_vector(monkeypatch):
    layer = _xl("a", 100.0, 10.0, 1.0)
    layer.params["brokeragePct"] = 0.10
    deal = _deal([_source(), layer], [_edge("e", "a")])
    yelt = _yelt([0.0, 0.0, 0.0, 0.0])
    industry = _yelt([0.0, 0.0, 0.0, 0.0], content_hash="industry")
    items, mat = _build_vectors([deal], yelt, industry, _request())
    assert items[0]["prem_1x"] == pytest.approx(10.0)
    assert items[0]["profit_1x"] == pytest.approx(9.0)
    assert float(np.mean(mat[0])) == pytest.approx(0.0)

    rolled = evaluate_portfolio_rollup(
        portfolio_id="book",
        portfolio_name="Book",
        programmes=[deal],
        yelt=yelt,
        view=ViewOfRisk.UNADJUSTED,
        total_capital=100.0,
        lineage=LineageRegistry(persist=False),
    )
    # Net premium 9. Fund yield is 0 until Settings saves a rate.
    assert rolled.expected_profit == pytest.approx(9.0)

    allocated = compute_gross_net_retro_allocation(
        req=RetroAllocationRequest(
            view=ViewOfRisk.UNADJUSTED,
            total_capital=100.0,
            retro_ilw_limit_m=0.0,
            amf_pct=0.0,
            collateral_yield_pct=0.0,
            perf_fee_pct=0.0,
            perf_hurdle_pct=0.0,
        ),
        programmes=[deal],
        yelt=yelt,
        ind_yelt=industry,
        lineage=LineageRegistry(persist=False),
    )
    assert allocated.waterfall.gross_mean_roc_pct == pytest.approx(9.0)

    fit = SimpleNamespace(
        layer_id="a",
        unadjusted_weight=0.0,
        cat_model_weight=0.5,
        hist_burn_weight=0.5,
        pareto_weight=0.0,
        cat_model_el_100_m=0.0,
        hist_burn_el_100_m=10.0,
    )
    monkeypatch.setattr(
        "app.engine.experience_blend.load_fit_map",
        lambda programme_ids: {deal.programme_id: [fit]},
    )
    blended, blended_mat = _build_vectors(
        [deal],
        yelt,
        industry,
        _request(view=ViewOfRisk.ADJUSTED),
    )
    assert blended[0]["el_1x"] == pytest.approx(5.0)
    assert blended[0]["profit_1x"] == pytest.approx(4.0)
    assert float(np.mean(blended_mat[0])) == pytest.approx(0.0)


def test_m12_technical_premium_solves_rip_without_subtracting_it_from_loss():
    priced = compute_technical_pricing(
        TechnicalPricingRequest(
            expected_loss_m=10.0,
            allocated_capital_m=0.0,
            limit_m=100.0,
            target_return_on_capital=0.0,
            brokerage_pct=0.40,
            fronting_and_tax_pct=0.05,
            operating_expense_pct=0.03,
            margin_pct=0.02,
            expected_rip_m=2.0,
            quoted_rol_pct=20.0,
        )
    )
    # Expense load leaves 0.50. RIP is 10% of the quoted premium, so the premium is 10 / 0.60.
    assert priced.technical_premium_m == pytest.approx(round(10.0 / 0.60, 4))
    assert priced.components_m["lessExpectedRip"] == pytest.approx(round(-(2.0 / 20.0) * (10.0 / 0.60), 4))
    assert priced.technical_premium_m != pytest.approx((10.0 - 2.0) / 0.50)

    # Unquoted deals still receive reinstatement credit when expected_rip_ratio is supplied.
    unquoted = compute_technical_pricing(
        TechnicalPricingRequest(
            expected_loss_m=10.0,
            allocated_capital_m=0.0,
            limit_m=100.0,
            target_return_on_capital=0.0,
            brokerage_pct=0.40,
            fronting_and_tax_pct=0.05,
            operating_expense_pct=0.03,
            margin_pct=0.02,
            expected_rip_m=0.0,
            expected_rip_ratio=0.10,
            quoted_rol_pct=None,
        )
    )
    assert unquoted.technical_premium_m == pytest.approx(round(10.0 / 0.60, 4))
    assert unquoted.rate_adequacy_pct is None


def test_m15_covariance_and_return_period_roc_include_trial_rip():
    assumed = _book_row(expected_rip_1x=2.0, profit_1x=4.0, prem_1x=4.0, el_1x=2.0)
    assumed["rip_profit_1x"] = np.array([0.0, 0.0, 0.0, 8.0], dtype=np.float32)
    items = [assumed]
    mat = np.array([[8.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    assert float(_loss_net_of_rip(mat, items)[0, 0]) == pytest.approx(8.0)
    assert float(_loss_net_of_rip(mat, items)[0, 3]) == pytest.approx(-8.0)
    assert float(_pnl_covariance(mat, items)[0, 0]) != pytest.approx(float(_loss_covariance(mat)[0, 0]))

    with_tail = _return_period_roc_pct(
        net_income=4.0,
        yield_m=0.0,
        loss_rp=8.0,
        total_capital=16.0,
        items=items,
        weights=np.array([1.0]),
        port_loss=mat[0],
        return_period=4.0,
        metric="TVAR",
    )
    # The worst trial's RIP is 0, so income falls from the expected 4 by the missing 2.
    assert with_tail == pytest.approx((4.0 - 2.0 - 8.0) / 16.0 * 100.0)
    assert "_var_local_gradient" not in inspect.getsource(_solve_max_sharpe_qp)


def test_m21_hours_clause_groups_by_pcs_or_peril_across_states():
    def row(loss_id, when, key, amount, ref=""):
        return DeterministicLossRow(
            loss_id=loss_id,
            event_name=loss_id,
            occurrence_datetime=when,
            region_peril_key=key,
            ground_up_loss=amount,
            source_ref=ref or None,
        )

    merged = group_by_hours_clause(
        [
            row("fl", "2026-09-01T00:00:00Z", "US-FL-WS", 40.0),
            row("tx", "2026-09-02T00:00:00Z", "US-TX-WS", 60.0),
            row("eq", "2026-09-02T00:00:00Z", "US-CA-EQ", 15.0),
        ],
        72,
    )
    by_name = {item.event_name: item.ground_up_loss for item in merged}
    assert by_name["fl + tx"] == pytest.approx(100.0)
    assert by_name["eq"] == pytest.approx(15.0)

    split = group_by_hours_clause(
        [
            row("a", "2026-09-01T00:00:00Z", "US-FL-WS", 40.0, "PCS-1"),
            row("b", "2026-09-02T00:00:00Z", "US-TX-WS", 60.0, "PCS-2"),
        ],
        72,
    )
    assert len(split) == 2

    one_sided = group_by_hours_clause(
        [
            row("a", "2026-09-01T00:00:00Z", "US-FL-WS", 40.0, "PCS-1"),
            row("b", "2026-09-02T00:00:00Z", "US-TX-WS", 60.0),
        ],
        72,
    )
    assert len(one_sided) == 2

    same = group_by_hours_clause(
        [
            row("a", "2026-09-01T00:00:00Z", "US-FL-WS", 40.0, "PCS-9"),
            row("b", "2026-09-02T00:00:00Z", "US-TX-WS", 60.0, "pcs-9"),
        ],
        72,
    )
    assert len(same) == 1
    assert same[0].ground_up_loss == pytest.approx(100.0)


def test_m21_quota_share_releases_assumed_collateral():
    assert quota_share_capital_1x(10.0, 30.0) == pytest.approx(-20.0)
    built = build_quota_share_retro_item(
        [_book_row(prem_1x=10.0, limit_1x=40.0, capital_1x=30.0)],
        np.array([[5.0, 5.0, 5.0, 5.0]], dtype=np.float64),
        np.array([1.0]),
        SimpleNamespace(retro_qs_ceding_commission_pct=0.0, retro_qs_max_cession_pct=80.0),
    )
    assert built is not None
    assert built["capital_1x"] == pytest.approx(-20.0)
    assert built["prem_1x"] == pytest.approx(10.0)
