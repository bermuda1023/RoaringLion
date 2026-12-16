"""Objective-matched frontier: exact anchors, hard constraints, and the tangency portfolio.

The book locks a base layer, so the cheapest feasible tail is more than half the
dearest. Every requested slot has to come back feasible. The swept risk is the
objective's own denominator, and every other cap stays a ceiling.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.engine.frontier_sweep import highs_miqp_supported
from app.engine.optimizer import (
    LayerParticipationBound,
    OptimizerRequest,
    RegionPerilCap,
    TvarCapConstraint,
    explore_efficient_frontier,
)
from app.engine.sim_generator import YeltTable
from app.services.lineage import LineageRegistry

N_TRIALS = 2000
N_POINTS = 6
HEAVY = 40


def _yelt() -> YeltTable:
    return YeltTable(
        sim_set_id="axis",
        name="axis",
        event_catalog_id="axis",
        num_trials=N_TRIALS,
        currency="USD",
        trial_ids=np.arange(1, N_TRIALS + 1, dtype=np.uint32),
        event_ids=np.arange(N_TRIALS, dtype=np.uint64),
        day_of_year=np.ones(N_TRIALS, dtype=np.uint16),
        rp_ids=np.zeros(N_TRIALS, dtype=np.int32),
        losses=np.ones(N_TRIALS, dtype=np.float64),
        content_hash="axis",
    )


def _losses(height: float) -> np.ndarray:
    loss = np.zeros(N_TRIALS, dtype=np.float32)
    loss[:HEAVY] = height
    return loss


def _item(key: str, name: str, loss: np.ndarray, *, profit: float, capital: float, limit: float, premium: float, share: float) -> dict:
    return {
        "layer_key": key,
        "programme_id": "P1",
        "layer_id": key,
        "cedent_name": "Cedent",
        "programme_name": "Programme",
        "layer_name": name,
        "direction": "ASSUMED",
        "status": "QUOTED",
        "region_perils": ["US-FL-WS"],
        "current_share": share,
        "limit_1x": limit,
        "prem_1x": premium,
        "net_income_1x": profit,
        "capital_1x": capital,
        "el_1x": float(np.mean(loss)),
        "profit_1x": profit,
        "rol_pct": 20.0,
        "standalone_roc_pct": 18.0,
        "layer_structure": "OCCURRENCE",
        "attachment_1x_m": 5.0,
    }


def _book(*, lock_top: bool = False) -> tuple[list[dict], np.ndarray]:
    base = _item("base", "Base", _losses(50.0), profit=4.0, capital=20.0, limit=25.0, premium=5.0, share=1.0)
    top = _item("top", "Top", _losses(40.0), profit=5.0, capital=16.0, limit=21.0, premium=5.8, share=1.0 if lock_top else 0.0)
    mat = np.vstack([_losses(50.0), _losses(40.0)])
    return [base, top], mat


def _request(objective: str, *, lock_top: bool = False, min_line: float = 0.0, **overrides: object) -> OptimizerRequest:
    bounds = [LayerParticipationBound(layer_key="base", min_share=1.0, max_share=1.0, locked=True)]
    if lock_top:
        bounds.append(LayerParticipationBound(layer_key="top", min_share=1.0, max_share=1.0, locked=True))
    payload: dict[str, object] = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": objective,
        "total_capital": 100.0,
        "min_retro_line_share": 0.0,
        "min_line_size_share": min_line,
        "lock_in_force_hedges": False,
        "suggest_retro": False,
        "max_tvar_100_m": 200.0,
        "max_tvar_250_m": 200.0,
        "max_deployed_collateral": 80.0,
        "layer_bounds": bounds,
        "region_peril_caps": [RegionPerilCap(region_peril_key="US-FL-WS", max_limit_m=80.0)],
        "tvar_caps": [TvarCapConstraint(return_period=1000, max_tvar_m=200.0)],
    }
    payload.update(overrides)
    return OptimizerRequest(**payload)  # type: ignore[arg-type]


def _run(monkeypatch, objective: str, **kwargs: object):
    items, mat = _book(lock_top=bool(kwargs.get("lock_top")))
    req = _request(objective, **kwargs)
    monkeypatch.setattr(
        "app.engine.optimizer._build_vectors_with_occurrence",
        lambda *_a, **_k: (items, mat, None),
    )
    return explore_efficient_frontier(
        req=req,
        programmes=[],
        yelt=_yelt(),
        ind_yelt=_yelt(),
        lineage=LineageRegistry(persist=False),
        num_points=N_POINTS,
    )


def _legal(result) -> list:
    return [p for p in result.frontier if p.status in ("Optimal", "Feasible")]


def _risk(point, key: str) -> float:
    metrics = point.metrics
    if key == "tvar_100":
        return float(metrics.tvar_100_m)
    if key == "tvar_1000":
        return float(metrics.tvar_1000_m)
    if key == "collateral":
        return float(metrics.deployed_collateral_m)
    if key == "std_dev":
        return float(metrics.std_dev_m)
    return float(metrics.tvar_250_m)


def _ratio(point, objective: str) -> float:
    metrics = point.metrics
    if objective == "MAX_RETURN_ON_TVAR_100":
        return float(metrics.return_to_tvar_100)
    if objective == "MAX_RETURN_ON_TVAR_250":
        return float(metrics.return_to_tvar_250)
    if objective == "MAX_RETURN_ON_TVAR_1000":
        return float(metrics.return_to_tvar_1000)
    if objective == "MAX_RETURN_ON_COLLATERAL":
        return float(metrics.return_on_collateral_pct)
    return float(metrics.return_to_std_dev)


def _assert_hard_constraints(points) -> None:
    for point in points:
        metrics = point.metrics
        assert metrics.tvar_100_m <= 200.0 + 0.05
        assert metrics.tvar_250_m <= 200.0 + 0.05
        assert metrics.tvar_1000_m <= 200.0 + 0.05
        assert metrics.deployed_collateral_m <= 80.0 + 0.05
        base = next(row for row in point.layers if row.layer_key == "base")
        assert base.optimal_share == pytest.approx(1.0, abs=1e-3)
        posted = sum(row.optimal_limit_m for row in point.layers)
        assert posted <= 80.0 + 0.05


def _assert_curve(points, key: str) -> None:
    ordered = sorted(points, key=lambda point: (_risk(point, key), point.metrics.expected_profit_m))
    risks = [_risk(point, key) for point in ordered]
    profits = [float(point.metrics.expected_profit_m) for point in ordered]
    for earlier, later in zip(risks, risks[1:]):
        assert later + 1e-4 >= earlier
    for earlier, later in zip(profits, profits[1:]):
        assert later + 0.05 >= earlier
    slopes: list[float] = []
    for left, right in zip(ordered, ordered[1:]):
        dr = _risk(right, key) - _risk(left, key)
        if dr <= 0.05:
            continue
        slopes.append((right.metrics.expected_profit_m - left.metrics.expected_profit_m) / dr)
    for earlier, later in zip(slopes, slopes[1:]):
        assert later <= earlier + 0.05


@pytest.mark.parametrize(
    ("objective", "axis"),
    [
        ("MAX_EXPECTED_PROFIT", "tvar_250"),
        ("MAX_RETURN_ON_TVAR_100", "tvar_100"),
        ("MAX_RETURN_ON_TVAR_250", "tvar_250"),
        ("MAX_RETURN_ON_TVAR_1000", "tvar_1000"),
        ("MAX_RETURN_ON_COLLATERAL", "collateral"),
        ("MAX_RETURN_ON_STD_DEV", "std_dev"),
    ],
)
def test_every_objective_returns_a_full_feasible_matched_frontier(monkeypatch, objective: str, axis: str):
    result = _run(monkeypatch, objective)
    assert result.sweep_axis is not None
    assert result.sweep_axis.key == axis
    legal = _legal(result)
    assert len(result.frontier) == N_POINTS
    assert len(legal) == N_POINTS
    risks = sorted(_risk(point, axis) for point in legal)
    # The locked base keeps the cheap end above half the dear end. No slot is thrown away below it.
    assert risks[0] > 0.5 * risks[-1]
    _assert_hard_constraints(legal)
    _assert_curve(legal, axis)
    if objective.startswith("MAX_RETURN_ON_"):
        tangency = [point for point in legal if point.point_role == "tangency"]
        assert tangency, objective
        best = max(_ratio(point, objective) for point in legal)
        assert _ratio(tangency[0], objective) >= best - 1e-3


def test_a_single_feasible_portfolio_fills_every_slot(monkeypatch):
    result = _run(monkeypatch, "MAX_EXPECTED_PROFIT", lock_top=True)
    legal = _legal(result)
    assert len(legal) == N_POINTS
    profits = {round(point.metrics.expected_profit_m, 2) for point in legal}
    assert len(profits) == 1


def test_an_impossible_tail_cap_is_infeasible_on_every_slot(monkeypatch):
    result = _run(monkeypatch, "MAX_RETURN_ON_TVAR_250", max_tvar_250_m=1.0)
    assert result.frontier
    assert all(point.status == "Infeasible" for point in result.frontier)
    note = " ".join(row.name for point in result.frontier for row in point.constraints)
    assert "No portfolio meets every set constraint" in note


def test_integer_sharpe_is_either_a_real_miqp_or_an_explicit_refusal(monkeypatch):
    result = _run(monkeypatch, "MAX_RETURN_ON_STD_DEV", min_line=0.4)
    assert result.sweep_axis is not None
    if highs_miqp_supported():
        assert result.sweep_axis.sharpe_solver == "miqp"
        legal = _legal(result)
        assert len(legal) == N_POINTS
        for point in legal:
            top = next(row for row in point.layers if row.layer_key == "top")
            assert top.optimal_share == pytest.approx(0.0, abs=1e-3) or top.optimal_share >= 0.4 - 1e-3
            assert "unavailable" not in point.solver.lower()
    else:
        assert result.sweep_axis.sharpe_solver == "miqp_unavailable"
        assert all(point.status == "Infeasible" for point in result.frontier)
        assert all("unavailable" in point.solver.lower() for point in result.frontier)
        note = " ".join(row.name for point in result.frontier for row in point.constraints)
        assert "continuous relaxation was not substituted" in note
