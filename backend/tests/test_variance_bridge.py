"""Variance bridge attribution and our-share layer rows, without a portfolio YELT."""

from __future__ import annotations

from types import SimpleNamespace

from app.models.domain import GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import ContractDirection, NodeType, PerilCode, ProgrammeStatus, StructureType, ViewOfRisk
from app.services.business_planning import (
    BusinessPlanStore,
    PlanPortfolioKpiPack,
    VarianceBridgeStep,
    _absorb,
    _pack_delta,
    build_variance_layers,
    evaluate_current_vs_planned_variance,
    explain_bound_to_pipeline,
)
from app.services.contracts import ContractStore


def _deal(
    pid: str,
    *,
    status: ProgrammeStatus,
    direction: ContractDirection,
    placed: float | None,
    limit: float,
    premium: float,
    estimated: float | None = None,
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=pid,
        cedent_name=pid,
        programme_name=pid,
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=direction,
        structure=StructureType.OCC_XL,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(
            graph_id=f"{pid}-graph",
            name=pid,
            nodes=[
                GraphNodeSpec(
                    node_id="L1",
                    node_type=NodeType.OCC_XL,
                    label="First XL",
                    params={
                        "labelName": "First XL",
                        "occLimit": limit,
                        "occAttachment": 40.0,
                        "depositPremium": premium,
                        "placedShare": placed,
                        "writtenLine": 0.0 if placed is None else placed,
                    },
                )
            ],
            edges=[],
        ),
        written_line=0.0 if placed is None else placed,
        signed_line=(placed or 0.0) if status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS) else (placed or 0.0),
        contract_signed_line_set=placed is not None,
        estimated_signed_line=estimated,
        deposit_premium=premium,
        limit=limit,
        rol=premium / limit if limit else 0.0,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def test_quoted_hedge_layers_use_estimated_line_for_limit_and_premium():
    quoted = _deal(
        "hedge-q",
        status=ProgrammeStatus.QUOTED,
        direction=ContractDirection.EXTERNAL_RETRO,
        placed=None,  # not signed yet
        limit=25.0,
        premium=4.0,
        estimated=0.5,
    )
    layers = build_variance_layers(quoted, None)
    assert len(layers) == 1
    layer = layers[0]
    assert layer.layer_name == "First XL"
    assert layer.structure.startswith("OCC_XL")
    assert layer.current_share_pct == 50.0
    assert layer.our_limit_m == 12.5
    assert layer.our_premium_m == -2.0


def test_bound_layer_keeps_the_signed_line_when_an_estimate_is_also_stored():
    bound = _deal(
        "long-b",
        status=ProgrammeStatus.BOUND,
        direction=ContractDirection.ASSUMED,
        placed=0.2,
        limit=40.0,
        premium=8.0,
        estimated=0.9,
    )
    layer = build_variance_layers(bound, None)[0]
    assert layer.current_share_pct == 20.0
    assert layer.our_limit_m == 8.0
    assert layer.our_premium_m == 1.6


def test_bridge_steps_close_the_rounded_gap_and_name_hedge_relief():
    bound = PlanPortfolioKpiPack(
        label="Current Bound",
        deal_count=2,
        assumed_count=1,
        hedge_count=1,
        gross_premium_m=10,
        net_premium_m=8,
        expected_loss_m=4,
        expected_profit_m=6,
        mean_roc_pct=1,
        deployed_capital_m=20,
        oep_100_m=7,
        aep_100_m=9,
        tvar_250_m=12,
    )
    pipe = bound.model_copy(
        update={
            "gross_premium_m": 14,
            "expected_loss_m": 1,
            "expected_profit_m": 11,
            "aep_100_m": 5,
            "tvar_250_m": 6,
        }
    )
    mid = bound.model_copy(update={"gross_premium_m": 14, "expected_loss_m": 6, "aep_100_m": 11, "tvar_250_m": 14})
    move = _pack_delta(pipe, bound)
    assumed = _pack_delta(mid, bound)
    hedges = _absorb(move, assumed, _pack_delta(pipe, mid))
    assert abs((assumed["aep_100_m"] + hedges["aep_100_m"]) - move["aep_100_m"]) < 1e-9
    assert hedges["expected_loss_m"] < 0
    assert hedges["aep_100_m"] < 0
    step_assumed = VarianceBridgeStep(
        step_id="PIPELINE_ASSUMED",
        label="Assumed pipeline",
        detail="",
        assumed_count=2,
        hedge_count=0,
        gross_premium_m=assumed["gross_premium_m"],
        expected_loss_m=assumed["expected_loss_m"],
        expected_profit_m=assumed["expected_profit_m"],
        aep_100_m=assumed["aep_100_m"],
        tvar_250_m=assumed["tvar_250_m"],
    )
    step_hedge = VarianceBridgeStep(
        step_id="PIPELINE_HEDGES",
        label="Pipeline outwards hedges",
        detail="",
        assumed_count=0,
        hedge_count=1,
        gross_premium_m=hedges["gross_premium_m"],
        expected_loss_m=hedges["expected_loss_m"],
        expected_profit_m=hedges["expected_profit_m"],
        aep_100_m=hedges["aep_100_m"],
        tvar_250_m=hedges["tvar_250_m"],
    )
    text = explain_bound_to_pipeline(step_assumed, step_hedge)
    assert "outwards" in text.lower()
    assert "subtracts outwards recoveries" in text


def test_variance_bridge_splits_pipeline_hedges_from_assumed_deals(monkeypatch):
    from app.main import CONTRACT_STORE

    calls: list[tuple[str, list[str]]] = []

    def fake_rollup(**kwargs):
        programmes = kwargs["programmes"]
        calls.append((kwargs["portfolio_id"], [p.programme_id for p in programmes]))
        assumed = [p for p in programmes if p.direction == ContractDirection.ASSUMED]
        hedges = [p for p in programmes if p.direction != ContractDirection.ASSUMED]
        el = float(len(assumed) - 4 * len(hedges))
        gwp = float(2 * len(assumed))
        aep = float(3 * len(assumed) - 5 * len(hedges))
        points = [
            SimpleNamespace(return_period=rp, aep=aep, oep=aep * 0.8)
            for rp in (10, 25, 50, 100, 250, 500)
        ]
        return SimpleNamespace(
            gross_premium=gwp,
            net_premium=gwp - len(hedges),
            expected_profit=gwp - el,
            expected_loss=el,
            mean_roc_pct=1.0,
            deployed_collateral=float(len(programmes)),
            portfolio_tvar_250=aep * 1.5,
            hedge_premium=float(len(hedges)),
            ep_curve=points,
            layer_allocations=[],
            ep_by_region=[],
            ep_by_peril=[],
            ep_by_region_peril=[],
            cdf_curve=[],
            guidelines=[],
        )

    def fake_plan(spec, **kwargs):
        roll = fake_rollup(portfolio_id="plan", programmes=[])
        roll.gross_premium = 80.0
        roll.net_premium = 70.0
        roll.expected_loss = 15.0
        roll.expected_profit = 40.0
        roll.portfolio_tvar_250 = 30.0
        roll.hedge_premium = 0.0
        for point in roll.ep_curve:
            point.aep = 18.0
            point.oep = 11.0
        return SimpleNamespace(
            comparison=SimpleNamespace(portfolio_a=roll, portfolio_b=fake_rollup(portfolio_id="snap", programmes=[])),
            deals=[],
        )

    monkeypatch.setattr("app.services.business_planning.evaluate_portfolio_rollup", fake_rollup)
    monkeypatch.setattr("app.services.business_planning.evaluate_business_plan", fake_plan)
    monkeypatch.setattr(BusinessPlanStore, "get_plan", lambda self, plan_id: None)
    monkeypatch.setattr(BusinessPlanStore, "list_plans", lambda self: [])

    yelt = SimpleNamespace(sim_set_id="sim", name="s", content_hash="h", num_trials=1)
    result = evaluate_current_vs_planned_variance(
        plan_store=BusinessPlanStore(),
        contract_store=CONTRACT_STORE,
        yelt=yelt,
        industry_yelt=yelt,
        base_sim_id="sim",
        ind_sim_id="sim",
        view=ViewOfRisk.ADJUSTED,
    )

    by_book = {portfolio_id: ids for portfolio_id, ids in calls}
    assert "prog-syn-038" not in by_book["var-bound"]
    assert "prog-syn-038" not in by_book["var-pipe-assumed"]
    assert "prog-syn-038" in by_book["var-pipe"]
    assert "prog-syn-024" in by_book["var-pipe-assumed"]
    assert "prog-syn-037" in by_book["var-bound"]

    steps = {step.step_id: step for step in result.bridge.steps}
    assert steps["PIPELINE_HEDGES"].hedge_count >= 1
    assert steps["PIPELINE_HEDGES"].expected_loss_m < 0
    assert steps["PIPELINE_ASSUMED"].assumed_count >= 1
    assert steps["PIPELINE_ASSUMED"].gross_premium_m > 0
    for field in ("gross_premium_m", "expected_loss_m", "expected_profit_m", "aep_100_m", "tvar_250_m"):
        got = getattr(steps["PIPELINE_ASSUMED"], field) + getattr(steps["PIPELINE_HEDGES"], field)
        want = getattr(result.bound_plus_pipeline, field) - getattr(result.current_bound, field)
        assert abs(got - want) < 1e-6
        gap = (
            getattr(steps["BOUND_DRIFT"], field)
            + getattr(steps["PIPELINE_GAP"], field)
            + getattr(steps["UNWRITTEN_PLAN"], field)
        )
        target = getattr(result.planned_target, field) - getattr(result.bound_plus_pipeline, field)
        assert abs(gap - target) < 1e-6

    hedge = next(row for row in result.deal_rows if row.programme_id == "prog-syn-038")
    assert hedge.is_hedge is True
    assert hedge.layers
    assert hedge.layers[0].our_limit_m > 0
    assert hedge.current_our_gwp_m < 0
    assumed = next(row for row in result.deal_rows if row.programme_id == "prog-syn-024")
    assert assumed.is_hedge is False
    assert len(assumed.layers) >= 1
    assert abs(assumed.current_our_limit_m - sum(layer.our_limit_m for layer in assumed.layers)) < 0.02
    assert abs(assumed.current_our_gwp_m - sum(layer.our_premium_m for layer in assumed.layers)) < 0.02
