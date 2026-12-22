"""Batch 3 of the mathematical audit: burn basis, hypothetical 100% terms, retro chunks,
signed Euler relief, truncated lognormal, surplus and drop-down, and the wind field."""

from __future__ import annotations

import json
from datetime import date

import numpy as np
import pytest

from app.engine.allocation import RetroAllocationRequest, compute_gross_net_retro_allocation
from app.engine.slice_runner import clear_dag_cache
from app.engine.burn_cost import BurnCostRequest, StoredAsIfEvent, evaluate_burning_cost
from app.engine.deal_analytics import (
    _Bucket,
    _RetroCover,
    _added_el,
    _recovery_mean,
    _uplift_on_full_basis,
)
from app.engine.pareto_burn import ParetoFitRequest, ParetoLayerInput, fit_pareto_burn_model
from app.engine.sim_generator import RP_TO_ID, YeltTable
from app.exposure.hurdat2 import (
    KT_TO_MPH,
    TrackPoint,
    _distance_nm,
    holland_wind_kt,
    max_wind_mph_at_point,
)
from app.exposure.hurricane_impact import compute_storm_impact, mph_band
from app.exposure.layer_calc import (
    LayerTerms,
    apply_cascading_period,
    apply_layer,
    layers_from_contract,
)
from app.models.domain import GraphEdgeSpec, GraphNodeSpec, GraphSpec, ProgrammeDeal, UpliftSet
from app.models.enums import (
    ContractDirection,
    InstrumentType,
    NodeType,
    PerilCode,
    ProgrammeStatus,
    StructureType,
    ViewOfRisk,
)
from app.models.phase1 import ContractFull
from app.services.business_planning import HypotheticalLayerSpec, HypotheticalPlanDeal, _build_hypothetical_deal
from app.services.lineage import LineageRegistry


@pytest.fixture(autouse=True)
def _isolated_dag_cache():
    clear_dag_cache()
    yield
    clear_dag_cache()


def _yelt(values: list[float], *, content_hash: str = "b3") -> YeltTable:
    losses = np.asarray(values, dtype=np.float64)
    n = len(losses)
    return YeltTable(
        sim_set_id=content_hash,
        name=content_hash,
        event_catalog_id=content_hash,
        num_trials=n,
        currency="USD",
        trial_ids=np.arange(1, n + 1, dtype=np.uint32),
        event_ids=np.arange(n, dtype=np.uint64),
        day_of_year=np.ones(n, dtype=np.uint16),
        rp_ids=np.full(n, RP_TO_ID["US-FL-WS"], dtype=np.int32),
        losses=losses,
        content_hash=content_hash,
    )


def _deal(
    nodes: list[GraphNodeSpec],
    edges: list[GraphEdgeSpec],
    *,
    programme_id: str = "p",
    signed_line: float = 1.0,
    limit: float = 0.0,
    direction: ContractDirection = ContractDirection.ASSUMED,
    structure: StructureType = StructureType.OCC_XL,
    instrument: InstrumentType = InstrumentType.UNL,
    status: ProgrammeStatus = ProgrammeStatus.BOUND,
) -> ProgrammeDeal:
    return ProgrammeDeal(
        programme_id=programme_id,
        cedent_name="Cedent",
        programme_name="Programme",
        treaty_year=2024,
        renewal_period="J24",
        office="BDA",
        underwriter="U",
        broker="B",
        status=status,
        direction=direction,
        structure=structure,
        instrument=instrument,
        currency="USD",
        sim_set_id="t",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges),
        written_line=signed_line,
        signed_line=signed_line,
        estimated_signed_line=signed_line,
        deposit_premium=0.0,
        limit=limit,
        rol=0.0,
        collateral_required=0.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
        portfolio_snapshot_date="2024-06-01",
    )


def _edge(source: str, target: str) -> GraphEdgeSpec:
    return GraphEdgeSpec(edge_id=f"e-{source}-{target}", source=source, target=target)


def _burn(programme: ProgrammeDeal, loss: float) -> object:
    event = StoredAsIfEvent(
        year=2024,
        event_name="Storm",
        occurrence_datetime="2024-09-01T12:00:00Z",
        region="US-FL",
        peril="WS",
        region_peril_key="US-FL-WS",
        ground_up_loss=loss,
    )
    return evaluate_burning_cost(
        BurnCostRequest(
            programme_id=programme.programme_id,
            start_year=2024,
            end_year=2024,
            annual_severity_trend=0.0,
            exposure_growth_factor=1.0,
            on_level_factor=1.0,
        ),
        programme,
        LineageRegistry(persist=False),
        resolved_events=[event],
    )


def _priced_graph(*, placed: float, signed: float, with_pricing: bool) -> ProgrammeDeal:
    nodes = [
        GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
        GraphNodeSpec(
            node_id="qs",
            node_type=NodeType.QUOTA_SHARE,
            label="Inuring QS",
            params={"cessionShare": 1.0, "eventCap": 100.0, "placedShare": placed},
        ),
        GraphNodeSpec(
            node_id="occ",
            node_type=NodeType.OCC_XL,
            label="XL",
            params={"occLimit": 10.0, "occAttachment": 10.0, "placedShare": placed, "reinstatements": 1.0},
        ),
    ]
    edges = [_edge("src", "qs"), _edge("src", "occ")]
    if with_pricing:
        nodes.append(
            GraphNodeSpec(
                node_id="px",
                node_type=NodeType.PRICING_OUTPUT,
                label="Pricing",
                params={"contractId": "p", "layerNodeId": "occ"},
            )
        )
        edges.append(_edge("occ", "px"))
    return _deal(nodes, edges, signed_line=signed, limit=10.0)


def test_m09_priced_layers_use_placed_share_not_the_signed_line():
    full = _burn(_priced_graph(placed=1.0, signed=0.25, with_pricing=True), 30.0)
    # 30 xs 10 pays 10 at a placed share of 1. The inuring QS is not wired, so it is not in the burn.
    assert full.yearly_rows[0].ceded_loss == pytest.approx(10.0)
    assert full.burning_cost_rate_pct == pytest.approx(100.0, abs=0.05)

    fractional = _burn(_priced_graph(placed=0.25, signed=0.25, with_pricing=True), 30.0)
    assert fractional.yearly_rows[0].ceded_loss == pytest.approx(2.5)
    assert fractional.burning_cost_rate_pct == pytest.approx(100.0, abs=0.05)

    legacy = _burn(_priced_graph(placed=1.0, signed=1.0, with_pricing=False), 30.0)
    # No pricing output: the QS (100 of the 30) and the XL (10) both count.
    assert legacy.yearly_rows[0].ceded_loss == pytest.approx(40.0)


def test_m10_hypothetical_stores_the_treaty_limit_and_premium():
    deal, row = _build_hypothetical_deal(
        HypotheticalPlanDeal(
            cedent_name="Planned Cedent",
            programme_name="Planned XL",
            signed_line=0.15,
            layers=[HypotheticalLayerSpec(limit=40.0, rol_pct=22.0, attachment=10.0)],
        ),
        target_dt=date(2028, 1, 1),
        base_sim_id="sim",
        ind_sim_id="ind",
        all_contracts=[],
    )
    assert deal.limit == pytest.approx(40.0)
    assert deal.deposit_premium == pytest.approx(8.8)
    assert row.projected_our_limit_m == pytest.approx(6.0)
    assert row.projected_our_premium_m == pytest.approx(1.32)
    assert deal.collateral_required == pytest.approx(6.0 - 1.32)


def _occ_cover(limit: float = 10.0) -> _RetroCover:
    return _RetroCover(
        layer_id="r",
        layer_name="Retro",
        programme_id="retro",
        programme_name="Retro",
        kind="OCC",
        params_json=json.dumps({
            "occ_limit": limit,
            "occ_attachment": 0.0,
            "occ_franchise": 0.0,
            "reinstatements": None,
            "rip_rate": 0.0,
            "deposit_premium": 0.0,
            "placed_share": 1.0,
        }),
        region_ids=None,
        cost_per_el=None,
    )


def test_m16_recovery_sees_extra_chunks_and_full_share_scales_the_uplift():
    yelt = _yelt([0.0, 0.0])
    cover = _occ_cover()
    zeros = np.zeros(2, dtype=np.float64)
    chunk = [(np.asarray([20.0]), np.asarray([1], dtype=np.uint32), np.asarray([1]), yelt.rp_ids[:1])]
    assert _recovery_mean(zeros, cover, yelt) == pytest.approx(0.0)
    assert _recovery_mean(zeros, cover, yelt, chunk) == pytest.approx(5.0)
    added = _added_el(zeros, zeros, cover, yelt, 0.0, None, chunk)
    assert added == pytest.approx(5.0)

    subject = _deal([], [], signed_line=0.5)
    uplift = _Bucket(events=np.asarray([1.0, 1.0]), hedge_recovery=4.0)
    scaled = _uplift_on_full_basis(uplift, subject)
    assert scaled is not None
    assert scaled.events.tolist() == pytest.approx([2.0, 2.0])
    assert scaled.hedge_recovery == pytest.approx(8.0)
    assert uplift.hedge_recovery == pytest.approx(4.0)
    untouched = _uplift_on_full_basis(uplift, _deal([], [], signed_line=1.0))
    assert untouched is uplift


def test_m17_hedge_is_signed_and_relief_is_not_clamped():
    yelt = _yelt([0.0, 0.0, 0.0, 0.0], content_hash="t")
    industry = _yelt([100.0, 100.0, 100.0, 100.0], content_hash="industry")
    assumed = _deal(
        [
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
            GraphNodeSpec(
                node_id="xl",
                node_type=NodeType.OCC_XL,
                label="XL",
                params={"occLimit": 10.0, "occAttachment": 50.0, "placedShare": 1.0, "depositPremium": 10.0, "reinstatements": 1, "status": "BOUND"},
            ),
        ],
        [_edge("src", "xl")],
        programme_id="long",
    )
    hedge = _deal(
        [
            GraphNodeSpec(node_id="ind", node_type=NodeType.INDUSTRY_INDEX_SOURCE, label="Index", params={}),
            GraphNodeSpec(
                node_id="ilw",
                node_type=NodeType.ILW_OPTION,
                label="ILW",
                params={"trigger": 0.0, "limit": 20.0, "placedShare": 1.0, "depositPremium": 5.0, "triggerType": "BINARY", "status": "BOUND"},
            ),
            GraphNodeSpec(node_id="book", node_type=NodeType.PORTFOLIO_ROLLUP, label="Book", params={}),
        ],
        [_edge("ind", "ilw")],
        programme_id="hedge",
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.ILW,
        instrument=InstrumentType.INDUSTRY_INDEX,
    )
    called = {"n": 0}

    def resolver(scope, view):
        called["n"] += 1
        return np.zeros(yelt.num_trials, dtype=np.float64), "snap"

    allocated = compute_gross_net_retro_allocation(
        req=RetroAllocationRequest(
            view=ViewOfRisk.UNADJUSTED,
            total_capital=100.0,
            retro_ilw_limit_m=25.0,
            retro_ilw_trigger_bn=0.0,
            retro_ilw_rol=0.0,
            amf_pct=0.0,
            collateral_yield_pct=0.0,
            perf_fee_pct=0.0,
            perf_hurdle_pct=0.0,
        ),
        programmes=[assumed, hedge],
        yelt=yelt,
        ind_yelt=industry,
        lineage=LineageRegistry(persist=False),
        portfolio_unl_resolver=resolver,
    )
    assert called["n"] >= 1
    by_id = {row.layer_id: row for row in allocated.layers}
    assert by_id["ilw"].gross_premium < 0
    assert by_id["ilw"].gross_el == pytest.approx(-20.0)
    assert by_id["ilw"].retro_tvar_relief == pytest.approx(0.0)
    assert sum(row.allocated_retro_cost for row in allocated.layers) == pytest.approx(0.0)
    # The overlay pays 25 while the assumed layer loses nothing, so that surplus
    # sits on no layer. Layers net of the recovery they received, less the surplus,
    # still equal the net book.
    surplus = allocated.recovery_above_layer_losses
    assert surplus.label == "Recovery above layer losses"
    assert surplus.expected_recovery == pytest.approx(25.0)
    assert surplus.net_expected_loss == pytest.approx(-25.0)
    assert surplus.gross_cotvar_250 is None
    assert surplus.net_cotvar_250 is None
    layers_net = sum(row.gross_el - row.allocated_retro_recovery for row in allocated.layers)
    assert layers_net + surplus.net_expected_loss == pytest.approx(allocated.waterfall.expected_net_loss)


def test_m17_layers_absorb_the_overlay_when_assumed_losses_exceed_it():
    yelt = _yelt([80.0, 80.0, 80.0, 80.0], content_hash="t")
    industry = _yelt([100.0, 100.0, 100.0, 100.0], content_hash="industry")
    assumed = _deal(
        [
            GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
            GraphNodeSpec(
                node_id="xl",
                node_type=NodeType.OCC_XL,
                label="XL",
                params={"occLimit": 40.0, "occAttachment": 50.0, "placedShare": 1.0, "depositPremium": 10.0, "reinstatements": 1, "status": "BOUND"},
            ),
        ],
        [_edge("src", "xl")],
        programme_id="long",
    )
    hedge = _deal(
        [
            GraphNodeSpec(node_id="ind", node_type=NodeType.INDUSTRY_INDEX_SOURCE, label="Index", params={}),
            GraphNodeSpec(
                node_id="ilw",
                node_type=NodeType.ILW_OPTION,
                label="ILW",
                params={"trigger": 0.0, "limit": 20.0, "placedShare": 1.0, "depositPremium": 5.0, "triggerType": "BINARY", "status": "BOUND"},
            ),
            GraphNodeSpec(node_id="book", node_type=NodeType.PORTFOLIO_ROLLUP, label="Book", params={}),
        ],
        [_edge("ind", "ilw")],
        programme_id="hedge",
        direction=ContractDirection.EXTERNAL_RETRO,
        structure=StructureType.ILW,
        instrument=InstrumentType.INDUSTRY_INDEX,
    )

    def resolver(scope, view):
        return np.zeros(yelt.num_trials, dtype=np.float64), "snap"

    allocated = compute_gross_net_retro_allocation(
        req=RetroAllocationRequest(
            view=ViewOfRisk.UNADJUSTED,
            total_capital=100.0,
            retro_ilw_limit_m=25.0,
            retro_ilw_trigger_bn=0.0,
            retro_ilw_rol=0.0,
            amf_pct=0.0,
            collateral_yield_pct=0.0,
            perf_fee_pct=0.0,
            perf_hurdle_pct=0.0,
        ),
        programmes=[assumed, hedge],
        yelt=yelt,
        ind_yelt=industry,
        lineage=LineageRegistry(persist=False),
        portfolio_unl_resolver=resolver,
    )
    by_id = {row.layer_id: row for row in allocated.layers}
    assert by_id["xl"].gross_el == pytest.approx(30.0)
    assert by_id["xl"].allocated_retro_recovery == pytest.approx(25.0)
    assert by_id["ilw"].allocated_retro_recovery == pytest.approx(0.0)
    surplus = allocated.recovery_above_layer_losses
    assert surplus.expected_recovery == pytest.approx(0.0)
    assert surplus.net_expected_loss == pytest.approx(0.0)
    layers_net = sum(row.gross_el - row.allocated_retro_recovery for row in allocated.layers)
    assert layers_net + surplus.net_expected_loss == pytest.approx(allocated.waterfall.expected_net_loss)


def test_m18_truncated_lognormal_and_annual_reinstatement_cap():
    rng = np.random.default_rng(7)
    parent = rng.lognormal(mean=1.0, sigma=1.1, size=5000)
    threshold = float(np.quantile(parent, 0.75))
    exceedances = [float(x) for x in parent if x >= threshold]
    naive = float(np.std(np.log(exceedances), ddof=1))
    fitted = fit_pareto_burn_model(
        ParetoFitRequest(
            programme_id="p",
            trended_losses=exceedances,
            num_years=20,
            threshold_m=threshold,
            model_family="LOGNORMAL",
            layers=[ParetoLayerInput(layer_id="L", attachment=threshold, limit=50.0)],
        )
    )
    assert fitted.sigma is not None
    assert fitted.sigma > naive + 0.05

    near = fit_pareto_burn_model(
        ParetoFitRequest(
            programme_id="p",
            trended_losses=exceedances,
            num_years=20,
            threshold_m=min(exceedances) * 0.5,
            model_family="LOGNORMAL",
            layers=[],
        )
    )
    naive_all = float(np.std(np.log(exceedances), ddof=1))
    assert near.sigma == pytest.approx(naive_all, abs=0.08)

    heavy = [30.0] * 40
    open_cap = fit_pareto_burn_model(
        ParetoFitRequest(
            programme_id="p",
            trended_losses=heavy,
            num_years=2,
            threshold_m=1.0,
            model_family="PARETO",
            layers=[ParetoLayerInput(layer_id="L", attachment=0.0, limit=10.0, reinstatements=None)],
        )
    )
    closed = fit_pareto_burn_model(
        ParetoFitRequest(
            programme_id="p",
            trended_losses=heavy,
            num_years=2,
            threshold_m=1.0,
            model_family="PARETO",
            layers=[ParetoLayerInput(layer_id="L", attachment=0.0, limit=10.0, reinstatements=0.0)],
        )
    )
    assert open_cap.layers[0].pareto_el_m > 10.0
    assert closed.layers[0].pareto_el_m <= 10.0 + 1e-6

    hist = fit_pareto_burn_model(
        ParetoFitRequest(
            programme_id="p",
            trended_losses=[20.0, 20.0],
            loss_years=[2020, 2020],
            num_years=1,
            threshold_m=1.0,
            model_family="PARETO",
            layers=[ParetoLayerInput(layer_id="L", attachment=0.0, limit=10.0, reinstatements=0.0)],
        )
    )
    assert hist.layers[0].hist_burn_el_m == pytest.approx(10.0)


def test_m19_surplus_franchise_dropdown_and_pricing_wiring():
    surplus = LayerTerms(
        deductible=25.0,
        limit=100.0,
        share=1.0,
        layer_type=NodeType.SURPLUS_SHARE.value,
        num_lines=4.0,
        retention_line=25.0,
        subject_sum_insured=0.0,
    )
    assert apply_layer(15.0, surplus).ceded_loss == pytest.approx(12.0)
    assert apply_layer(100.0, surplus).ceded_loss == pytest.approx(80.0)
    assert apply_layer(200.0, surplus).ceded_loss == pytest.approx(100.0)
    half = LayerTerms(
        deductible=25.0,
        limit=100.0,
        share=0.5,
        layer_type=NodeType.SURPLUS_SHARE.value,
        num_lines=4.0,
        retention_line=25.0,
        subject_sum_insured=50.0,
    )
    assert apply_layer(40.0, half).ceded_loss == pytest.approx(10.0)
    inside = LayerTerms(
        deductible=25.0,
        limit=100.0,
        share=1.0,
        layer_type=NodeType.SURPLUS_SHARE.value,
        num_lines=4.0,
        retention_line=25.0,
        subject_sum_insured=20.0,
    )
    assert apply_layer(40.0, inside).ceded_loss == pytest.approx(0.0)

    franchised = LayerTerms(deductible=10.0, limit=10.0, share=1.0, franchise=30.0)
    assert apply_layer(25.0, franchised).ceded_loss == pytest.approx(0.0)
    assert apply_layer(40.0, franchised).ceded_loss == pytest.approx(10.0)

    tower = [
        LayerTerms(deductible=10.0, limit=10.0, share=1.0, tower_id="t", tower_index=1, reinstatements=0.0),
        LayerTerms(deductible=30.0, limit=10.0, share=1.0, tower_id="t", tower_index=2, reinstatements=0.0),
    ]
    period = apply_cascading_period([25.0, 25.0], tower)
    assert period[0][0].ceded_loss == pytest.approx(10.0)
    assert period[0][1].ceded_loss == pytest.approx(0.0)
    assert period[1][0].ceded_loss == pytest.approx(0.0)
    assert period[1][1].ceded_loss == pytest.approx(5.0)

    contract = _contract_with_layers(priced=True)
    kept = [row.layer_id for row in layers_from_contract(contract)]
    assert kept == ["occ"]
    everything = [row.layer_id for row in layers_from_contract(_contract_with_layers(priced=False))]
    assert everything == ["qs", "occ"]


def _contract_with_layers(*, priced: bool) -> ContractFull:
    nodes = [
        GraphNodeSpec(node_id="src", node_type=NodeType.LOSS_SOURCE, label="Source", params={}),
        GraphNodeSpec(
            node_id="qs",
            node_type=NodeType.QUOTA_SHARE,
            label="QS",
            params={"cessionShare": 0.5, "eventCap": 20.0, "placedShare": 1.0, "status": "BOUND"},
        ),
        GraphNodeSpec(
            node_id="occ",
            node_type=NodeType.OCC_XL,
            label="XL",
            params={"occLimit": 10.0, "occAttachment": 10.0, "placedShare": 1.0, "occFranchise": 30.0, "status": "BOUND"},
        ),
    ]
    edges = [_edge("src", "qs"), _edge("src", "occ")]
    if priced:
        nodes.append(
            GraphNodeSpec(
                node_id="px",
                node_type=NodeType.PRICING_OUTPUT,
                label="Pricing",
                params={"contractId": "prog", "layerNodeId": "occ"},
            )
        )
        edges.append(_edge("occ", "px"))
    return ContractFull(
        programme_id="prog",
        cedent_name="Cedent",
        programme_name="Tower",
        treaty_year=2027,
        renewal_period="J27",
        office="BDA",
        underwriter="U",
        broker="B",
        status=ProgrammeStatus.BOUND,
        currency="USD",
        sim_set_id="sim",
        uplift_set=UpliftSet(uplift_set_id="u", name="u"),
        graph=GraphSpec(graph_id="g", name="g", nodes=nodes, edges=edges),
        written_line=1.0,
        signed_line=1.0,
        deposit_premium=5.0,
        limit=10.0,
        attachment=10.0,
        rol=0.2,
        collateral_required=5.0,
        region_perils=["US-FL-WS"],
        perils=[PerilCode.WS],
    )


def test_m22_holland_is_continuous_and_the_track_is_interpolated():
    kwargs = dict(bearing_deg=90.0, heading_deg=0.0, forward_speed_kt=12.0)
    at = holland_wind_kt(18.0, 130.0, 18.0, **kwargs)
    just_inside = holland_wind_kt(18.0 - 1e-4, 130.0, 18.0, **kwargs)
    just_outside = holland_wind_kt(18.0 + 0.01, 130.0, 18.0, **kwargs)
    assert just_inside == pytest.approx(at, abs=1e-6)
    assert just_outside == pytest.approx(at, abs=0.05)
    # The old profile jumped by 0.4 of the boost (2.4 kt) at Rmax.
    assert abs(just_outside - at) < 0.5
    # Right-front eyewall peaks at Earth-relative HURDAT2 Vmax (never artificially above it),
    # while the left-rear quadrant drops by the full translational speed Vt.
    assert at == pytest.approx(130.0, abs=1e-6)
    left_rear = holland_wind_kt(18.0, 130.0, 18.0, bearing_deg=270.0, heading_deg=0.0, forward_speed_kt=12.0)
    assert left_rear == pytest.approx(118.0, abs=1e-6)

    core = holland_wind_kt(15.0, 130.0, 18.0)
    mid = holland_wind_kt(60.0, 130.0, 18.0)
    far = holland_wind_kt(300.0, 130.0, 18.0)
    assert core > mid > far == 0

    a = TrackPoint("2022-09-28T12:00:00Z", "", "HU", 27.0, -82.0, 110)
    b = TrackPoint("2022-09-28T18:00:00Z", "", "HU", 28.0, -82.0, 110)
    along = max_wind_mph_at_point(27.5, -82.0, [a, b], rmax_override_nm=12.0)
    endpoint_kt = holland_wind_kt(_distance_nm(27.0, -82.0, 27.5, -82.0), 110.0, 12.0)
    assert along > endpoint_kt * KT_TO_MPH

    assert mph_band(149) == (171, 180)
    assert mph_band(149) != (161, 170)

    ts = TrackPoint("2022-09-27T00:00:00Z", "", "TS", 26.6, -81.9, 50, r34_quads=(40, 40, 40, 40))
    bare = TrackPoint("2022-09-27T00:00:00Z", "", "TS", 26.6, -81.9, 50)
    assert any(row["windKt"] == 50 for row in compute_storm_impact([ts]).footprint)
    assert compute_storm_impact([bare]).footprint == []
