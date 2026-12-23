"""Optimizer LPs use the configured core count.

No Modal process and no tokens. Unset ``ROARINGLION_OPTIMIZER_CORES`` keeps
one-thread dual simplex, which is what the 1 CPU API host runs. When the env
var is set, each LP uses HiGHS dual SIP across that many cores (capped by the
CPUs this process can run on) and the published frontier matches the serial run.
An integer model keeps serial dual simplex at each node and, when cores are reserved, uses those cores to search the tree.
"""

from __future__ import annotations

import highspy
import pytest

from app.engine.optimizer import (
    OPTIMIZER_CORES_ENV,
    OptimizerRequest,
    _configure_highs_for_reserved_cores,
    compute_efficient_frontier,
    configured_optimizer_cores,
    explore_efficient_frontier,
    optimizer_thread_count,
)
from app.services.lineage import LineageRegistry
from app.services.seed_data import create_phase0_state
from app.services.sim_sets import build_aligned_industry_catalog

_POINTS = 6


def _portfolio(num_trials: int = 2_000):
    sim_sets, programmes = create_phase0_state(num_trials=num_trials)
    yelt = next(iter(sim_sets.values()))
    return yelt, build_aligned_industry_catalog(yelt), list(programmes.values()), programmes


def _request(**overrides: object) -> OptimizerRequest:
    payload: dict[str, object] = {
        "mode": "FORWARD_PLANNING",
        "granularity": "LAYER",
        "objective": "MAX_EXPECTED_PROFIT",
        "total_capital": 160.0,
        "max_deployed_collateral": 160.0,
        "max_tvar_100_m": 95.0,
        "max_tvar_250_m": 115.0,
    }
    payload.update(overrides)
    return OptimizerRequest(**payload)  # type: ignore[arg-type]


def _highs_options(h: highspy.Highs) -> dict[str, int | str]:
    out: dict[str, int | str] = {}
    for name in ("threads", "simplex_strategy", "simplex_min_concurrency", "simplex_max_concurrency"):
        status, value = h.getOptionValue(name)
        assert int(status) == int(highspy.HighsStatus.kOk)
        out[name] = int(value)
    status, parallel = h.getOptionValue("parallel")
    assert int(status) == int(highspy.HighsStatus.kOk)
    out["parallel"] = str(parallel)
    return out


def test_configured_core_count_defaults_to_one_serial_worker():
    assert configured_optimizer_cores({}) == 1
    assert configured_optimizer_cores({OPTIMIZER_CORES_ENV: ""}) == 1
    assert configured_optimizer_cores({OPTIMIZER_CORES_ENV: "1"}) == 1
    assert configured_optimizer_cores({OPTIMIZER_CORES_ENV: "nope"}) == 1
    assert configured_optimizer_cores({OPTIMIZER_CORES_ENV: "8"}) == 8
    assert optimizer_thread_count({}) == 1


def test_thread_count_does_not_exceed_available_cpus(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 4)
    assert optimizer_thread_count({OPTIMIZER_CORES_ENV: "8"}) == 4
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 16)
    assert optimizer_thread_count({OPTIMIZER_CORES_ENV: "8"}) == 8


def test_lp_solve_sets_sip_across_the_core_count(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 8)
    monkeypatch.setenv(OPTIMIZER_CORES_ENV, "8")
    h = highspy.Highs()
    _configure_highs_for_reserved_cores(h, use_milp=False)
    assert _highs_options(h) == {
        "parallel": "on",
        "threads": 8,
        "simplex_strategy": 2,
        "simplex_min_concurrency": 8,
        "simplex_max_concurrency": 8,
    }


def test_one_core_stays_serial_and_a_milp_searches_on_reserved_cores(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(OPTIMIZER_CORES_ENV, raising=False)
    serial = highspy.Highs()
    before = _highs_options(serial)
    _configure_highs_for_reserved_cores(serial, use_milp=False)
    assert _highs_options(serial) == before
    assert before["threads"] == 0
    assert before["simplex_strategy"] == 1
    assert before["parallel"] == "choose"

    monkeypatch.setenv(OPTIMIZER_CORES_ENV, "8")
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 8)
    milp = highspy.Highs()
    _configure_highs_for_reserved_cores(milp, use_milp=True)
    assert _highs_options(milp) == {
        "parallel": "on",
        "threads": 8,
        "simplex_strategy": 1,
        "simplex_min_concurrency": before["simplex_min_concurrency"],
        "simplex_max_concurrency": before["simplex_max_concurrency"],
    }


def test_frontier_sweep_uses_configured_cores_and_matches_serial(monkeypatch: pytest.MonkeyPatch):
    yelt, ind_yelt, deals, programmes = _portfolio()
    req = _request()
    monkeypatch.delenv(OPTIMIZER_CORES_ENV, raising=False)
    seen: list[dict[str, int | str]] = []
    real = _configure_highs_for_reserved_cores

    def _spy(h: highspy.Highs, *, use_milp: bool) -> None:
        real(h, use_milp=use_milp)
        seen.append(_highs_options(h))

    monkeypatch.setattr("app.engine.optimizer._configure_highs_for_reserved_cores", _spy)
    serial = compute_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=_POINTS,
        all_programmes=programmes,
    )
    assert seen
    assert {row["threads"] for row in seen} == {0}
    assert {row["simplex_strategy"] for row in seen} == {1}
    assert {row["parallel"] for row in seen} == {"choose"}

    workers = 4
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: workers)
    monkeypatch.setenv(OPTIMIZER_CORES_ENV, str(workers))
    assert optimizer_thread_count() == workers
    seen.clear()
    parallel = compute_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=_POINTS,
        all_programmes=programmes,
    )
    assert seen
    assert {row["parallel"] for row in seen} == {"on"}
    assert {row["threads"] for row in seen} == {workers}
    assert {row["simplex_strategy"] for row in seen} == {2}
    assert {row["simplex_max_concurrency"] for row in seen} == {workers}
    assert [point.model_dump() for point in parallel] == [point.model_dump() for point in serial]


def test_explore_sweep_matches_serial_deals_premiums_and_metrics(monkeypatch: pytest.MonkeyPatch):
    yelt, ind_yelt, deals, programmes = _portfolio()
    req = _request()
    monkeypatch.delenv(OPTIMIZER_CORES_ENV, raising=False)
    serial = explore_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=_POINTS,
        all_programmes=programmes,
    )
    monkeypatch.setenv(OPTIMIZER_CORES_ENV, "4")
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 4)
    parallel = explore_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=_POINTS,
        all_programmes=programmes,
    )

    serial_body = serial.model_dump()
    parallel_body = parallel.model_dump()
    for body in (serial_body, parallel_body):
        body.pop("compute_ms", None)
        body.pop("manifest", None)
    assert parallel_body == serial_body


def test_parallel_retro_milp_explore_respects_caps_and_towers(monkeypatch: pytest.MonkeyPatch):
    yelt, ind_yelt, deals, programmes = _portfolio()
    req = _request(
        objective="MAX_RETURN_ON_TVAR_250",
        suggest_retro_from_market=True,
        retro_stack_layers=True,
        min_retro_line_share=0.5,
    )
    monkeypatch.setenv(OPTIMIZER_CORES_ENV, "4")
    monkeypatch.setattr("app.engine.optimizer._available_cpus", lambda: 4)
    res = explore_efficient_frontier(
        req=req,
        programmes=deals,
        yelt=yelt,
        ind_yelt=ind_yelt,
        lineage=LineageRegistry(persist=False),
        num_points=_POINTS,
        all_programmes=programmes,
    )
    legal = [pt for pt in res.frontier if pt.status in ("Optimal", "Feasible")]
    assert legal
    for pt in legal:
        assert pt.metrics.tvar_250_m <= 115.05
        assert pt.retro_stack is not None
        layers = sorted(pt.retro_stack.layers, key=lambda l: (l.structure, l.attachment_m))
        by_struct: dict[str, list] = {}
        for lyr in layers:
            assert lyr.line_pct >= 49.99
            by_struct.setdefault(lyr.structure, []).append(lyr)
        for group_layers in by_struct.values():
            for lo_l, hi_l in zip(group_layers, group_layers[1:]):
                assert abs(hi_l.attachment_m - lo_l.exhaust_m) <= 0.1
