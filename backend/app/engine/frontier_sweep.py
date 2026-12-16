"""Objective-matched efficient frontier.

Each slice maximises expected underwriting profit at one budget of the risk the
objective is a ratio of, except Sharpe, which minimises variance at one profit
floor. Every other limit the user set stays a hard ceiling on every slice.
"""

from __future__ import annotations

from dataclasses import dataclass

import highspy
import numpy as np

from app.engine.optimizer import (
    ConstraintDiagnostic,
    FrontierExplorerPoint,
    FrontierSweepAxis,
    OptimizerRequest,
    _TVAR_ABS_EPS,
    _active_tvar_cap,
    _build_highs_model,
    _compute_portfolio_snapshot,
    _loss_covariance,
    _missing_for_basis,
    _portfolio_has_integer_decisions,
    _set_max_profit_objective,
    _set_min_collateral_objective,
    _set_min_tvar_objective,
    _solve_handle,
    _solve_max_sharpe_qp,
    _tail_row_bounds,
)
from app.engine.optimizer import RATIO_OBJECTIVE_RP
from app.services.sim_sets import _trim_memory

_LEGAL = ("Optimal", "Feasible")
_MIQP_PROBE: bool | None = None


def sweep_spec(objective: str) -> tuple[str, str]:
    if objective == "MAX_RETURN_ON_TVAR_100":
        return "tvar_100", "1-in-100 AEP TVaR"
    if objective == "MAX_RETURN_ON_TVAR_1000":
        return "tvar_1000", "1-in-1000 AEP TVaR"
    if objective == "MAX_RETURN_ON_COLLATERAL":
        return "collateral", "deployed trust collateral"
    if objective == "MAX_RETURN_ON_STD_DEV":
        return "std_dev", "the standard deviation of annual profit"
    return "tvar_250", "1-in-250 AEP TVaR"


def make_sweep_axis(
    objective: str,
    *,
    anchor_min: float = 0.0,
    anchor_max: float = 0.0,
    sharpe_solver: str = "",
) -> FrontierSweepAxis:
    key, label = sweep_spec(objective)
    return FrontierSweepAxis(
        key=key,  # type: ignore[arg-type]
        label=label,
        anchor_min=round(float(anchor_min), 4),
        anchor_max=round(float(anchor_max), 4),
        sharpe_solver=sharpe_solver,
    )


def budget_slack(budget: float) -> float:
    """Room for catalogue rounding. A true breach is larger than this."""
    return max(_TVAR_ABS_EPS, abs(float(budget)) * 1e-6, 1e-6)


def highs_miqp_supported() -> bool:
    """Whether this HiGHS build solves a convex QP that also has a binary column."""
    global _MIQP_PROBE
    if _MIQP_PROBE is not None:
        return _MIQP_PROBE
    try:
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        h.changeObjectiveSense(highspy.ObjSense.kMinimize)
        h.addVar(0.0, 5.0)
        h.addVar(0.0, 1.0)
        h.changeColIntegrality(1, highspy.HighsVarType.kInteger)
        q_start = np.array([0, 1, 1], dtype=np.int32)
        h.passHessian(
            2,
            1,
            highspy.HessianFormat.kTriangular,
            q_start,
            np.array([0], dtype=np.int32),
            np.array([2.0], dtype=np.float64),
        )
        h.addRow(1.0, highspy.kHighsInf, 1, [0], [1.0])
        h.run()
        _MIQP_PROBE = h.modelStatusToString(h.getModelStatus()) in _LEGAL
        del h
    except Exception:
        _MIQP_PROBE = False
    return _MIQP_PROBE


def realized_metric(axis: str, metrics) -> float:
    if axis == "tvar_100":
        return float(metrics.tvar_100_m)
    if axis == "tvar_1000":
        return float(metrics.tvar_1000_m)
    if axis == "collateral":
        return float(metrics.deployed_collateral_m)
    if axis == "std_dev":
        return float(metrics.std_dev_m)
    return float(metrics.tvar_250_m)


@dataclass
class TracedFrontier:
    points: list[FrontierExplorerPoint]
    weights: list[np.ndarray]
    tail_idx: np.ndarray
    tail_mat: np.ndarray
    sweep_axis: FrontierSweepAxis
    budget_idx: int = 0


def _within(realized: float, budget: float) -> bool:
    return float(realized) <= float(budget) + budget_slack(budget)


def _note(text: str) -> ConstraintDiagnostic:
    return ConstraintDiagnostic(
        name=text,
        limit_value=0.0,
        actual_value=0.0,
        slack=0.0,
        binding=True,
        shadow_price=None,
    )


def _user_bounds(layer_req: OptimizerRequest) -> dict[str, float | None]:
    b100, b250 = _tail_row_bounds(layer_req)
    return {"max_tvar_100_m": b100, "max_tvar_250_m": b250}


def _slice_bounds(axis: str, budget: float, layer_req: OptimizerRequest) -> dict[str, float | None]:
    bounds = _user_bounds(layer_req)
    if axis == "tvar_250":
        b100, b250 = _tail_row_bounds(layer_req, budget_250=float(budget))
        bounds["max_tvar_100_m"] = b100
        bounds["max_tvar_250_m"] = b250
    elif axis == "tvar_100":
        user = _active_tvar_cap(layer_req.max_tvar_100_m)
        bound = float(budget) if user is None else min(float(budget), user)
        bounds["max_tvar_100_m"] = bound
    elif axis == "tvar_1000":
        user = _whole_book_cap(layer_req)
        bound = float(budget) if user is None else min(float(budget), user)
        bounds["max_tvar_1000_m"] = bound
    elif axis == "collateral":
        bounds["max_deployed_m"] = float(budget)
    return bounds


def _whole_book_cap(layer_req: OptimizerRequest) -> float | None:
    from app.engine.optimizer import _whole_book_aep_tvar_cap

    return _whole_book_aep_tvar_cap(layer_req, 1000.0)


def resolve_slice(
    handle,
    *,
    axis: str,
    budget: float,
    layer_req: OptimizerRequest,
    mat: np.ndarray,
    w_mat_buf: np.ndarray | None,
    cov: np.ndarray | None = None,
):
    """One frontier slice. Sharpe minimises variance at a profit floor. Everything else maximises profit."""
    if axis == "std_dev":
        return _solve_min_variance(
            handle, mu=float(budget), layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
        )
    _set_max_profit_objective(handle)
    bounds = _slice_bounds(axis, budget, layer_req)
    return _solve_handle(
        handle,
        mat=mat,
        w_mat_buf=w_mat_buf,
        restore_var_cuts=True,
        **bounds,
    )


def _pass_hessian(h, m: int, n_cols: int, cov: np.ndarray) -> None:
    q_start = np.zeros(n_cols + 1, dtype=np.int32)
    q_index: list[int] = []
    q_value: list[float] = []
    nnz = 0
    for col in range(m):
        q_start[col] = nnz
        for row in range(col, m):
            value = float(cov[row, col])
            if abs(value) > 1e-14 or row == col:
                q_index.append(row)
                q_value.append(value)
                nnz += 1
    for col in range(m, n_cols + 1):
        q_start[col] = nnz
    h.passHessian(
        n_cols,
        nnz,
        highspy.HessianFormat.kTriangular,
        q_start,
        np.asarray(q_index, dtype=np.int32),
        np.asarray(q_value, dtype=np.float64),
    )


def _prepare_covariance(mat: np.ndarray) -> np.ndarray:
    cov = _loss_covariance(mat)
    cov = 0.5 * (cov + cov.T)
    m = cov.shape[0]
    if m:
        scale = max(1.0, float(np.max(np.diag(cov))))
        cov = cov.copy()
        cov[np.diag_indices(m)] += 1e-9 * scale
    return cov


def _solve_min_variance(handle, *, mu: float, layer_req: OptimizerRequest, mat: np.ndarray, w_mat_buf, cov):
    h = handle.highs
    if not handle.variance_ready:
        if cov is None:
            cov = _prepare_covariance(mat)
        n_cols = int(h.getNumCol())
        h.changeColsCost(n_cols, np.arange(n_cols, dtype=np.int32), np.zeros(n_cols, dtype=np.float64))
        # A free tail-level variable makes the interior-point QP stall. The level sits near the
        # losses, so a wide finite box does not change the minimum.
        loss_scale = float(np.max(np.abs(mat))) if mat.size else 1.0
        alpha_box = max(1.0e6, loss_scale * max(handle.m, 1) * 10.0)
        for alpha_idx in (handle.alpha100_idx, handle.alpha250_idx, handle.alpha1000_idx):
            if alpha_idx is not None:
                h.changeColBounds(int(alpha_idx), -alpha_box, alpha_box)
        # The linear programme may be set to parallel simplex. A convex QP uses the interior-point
        # solver. A mixed-integer QP keeps the MIP solver; forcing the interior point would drop the binaries.
        h.setOptionValue("presolve", "on")
        h.setOptionValue("parallel", "off")
        h.setOptionValue("time_limit", 120.0 if handle.use_milp else 60.0)
        if not handle.use_milp:
            h.setOptionValue("solver", "ipm")
        try:
            _pass_hessian(h, handle.m, n_cols, cov)
        except Exception:
            return (
                "HiGHS MIQP unavailable",
                "Infeasible",
                handle.cur_w,
                [_note("HiGHS could not attach a convex Hessian to this integer model. A continuous relaxation was not substituted.")],
            )
        handle.variance_ready = True
    if handle.profit_floor_row is None:
        handle.profit_floor_row = int(h.getNumRow())
        h.addRow(
            float(mu),
            highspy.kHighsInf,
            handle.m,
            list(range(handle.m)),
            np.asarray(handle.profit_1x, dtype=np.float64).tolist(),
        )
    else:
        h.changeRowBounds(int(handle.profit_floor_row), float(mu), highspy.kHighsInf)
    bounds = _user_bounds(layer_req)
    user_1000 = _whole_book_cap(layer_req)
    if user_1000 is not None:
        bounds["max_tvar_1000_m"] = user_1000
    solver, status, weights, diags = _solve_handle(
        handle,
        mat=mat,
        w_mat_buf=w_mat_buf,
        restore_var_cuts=True,
        **bounds,
    )
    # A clock stop that already has a finite portfolio is the same Feasible result a linear solve keeps.
    # Catalogue checks still reject it when a set row is broken.
    if status not in _LEGAL and "time limit" in status.lower() and np.all(np.isfinite(weights)):
        status = "Feasible"
    if status in _LEGAL and handle.variance_ready:
        solver = "HiGHS MIQP" if handle.use_milp else "HiGHS QP"
    return solver, status, weights, diags


def _build(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis: str):
    tail_mat = mat[:, tail_idx]
    handle = _build_highs_model(
        req=sweep_req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        include_tvar_100=axis == "tvar_100" or _active_tvar_cap(layer_req.max_tvar_100_m) is not None,
        include_tvar_1000=axis == "tvar_1000" or _whole_book_cap(layer_req) is not None,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None else occ_mat[:, tail_idx],
    )
    return handle, tail_mat


def _breaches(layer_req, items, mat, occ_mat, weights) -> list[str]:
    # Looked up on the module so a test can replace the catalogue check.
    from app.engine import optimizer as opt

    return opt._portfolio_constraint_breaches(
        layer_req,
        items,
        mat,
        weights,
        tvar_100_limit=layer_req.max_tvar_100_m,
        tvar_250_limit=layer_req.max_tvar_250_m,
        occ_mat=occ_mat,
    )


def _shadow(diags, n_scenarios: int) -> dict:
    t250 = t100 = cap_s = None
    for dg in diags:
        if dg.shadow_price is None:
            continue
        if "1-in-250" in dg.name and t250 is None:
            t250 = round(float(dg.shadow_price) * 100.0, 2)
        elif "1-in-100" in dg.name and "1-in-1000" not in dg.name and t100 is None:
            t100 = round(float(dg.shadow_price) * 100.0, 2)
        elif "Deployed Capital" in dg.name and cap_s is None:
            cap_s = round(float(dg.shadow_price) * 100.0, 2)
    return {
        "tail_250_shadow_price_pct": t250,
        "tail_100_shadow_price_pct": t100,
        "capital_shadow_price_pct": cap_s,
        "scenarios_evaluated": int(n_scenarios),
    }


def _point_from(
    *,
    idx: int,
    axis: str,
    budget: float,
    role: str,
    status: str,
    solver: str,
    weights: np.ndarray,
    diags,
    items,
    mat,
    layer_req: OptimizerRequest,
    w_mat_buf,
    n_scenarios: int,
) -> FrontierExplorerPoint:
    snap, layers, stack = _compute_portfolio_snapshot(
        items,
        mat,
        weights,
        layer_req.total_capital,
        w_mat_buf=w_mat_buf,
        collateral_yield_pct=float(layer_req.collateral_yield_pct),
    )
    if axis == "tvar_250":
        target_250 = round(float(budget), 2)
    elif _active_tvar_cap(layer_req.max_tvar_250_m) is not None:
        target_250 = round(float(layer_req.max_tvar_250_m), 2)
    else:
        target_250 = round(float(snap.tvar_250_m), 2)
    return FrontierExplorerPoint(
        point_index=idx,
        target_tvar_250_m=target_250,
        target_budget=round(float(budget), 4),
        point_role=role,
        status=status,
        solver=solver,
        metrics=snap,
        layers=layers,
        constraints=list(diags or []),
        return_period_contributions=stack,
        **_shadow(diags or [], n_scenarios),
    )


def _blank_points(
    num_points: int,
    *,
    axis: str,
    layer_req: OptimizerRequest,
    init_snap,
    init_layers,
    init_stack,
    solver: str,
    note: str,
) -> list[FrontierExplorerPoint]:
    target_250 = round(
        float(layer_req.max_tvar_250_m) if layer_req.max_tvar_250_m is not None else float(init_snap.tvar_250_m),
        2,
    )
    diag = _note(note)
    return [
        FrontierExplorerPoint(
            point_index=idx,
            target_tvar_250_m=target_250,
            target_budget=0.0,
            status="Infeasible",
            solver=solver,
            metrics=init_snap,
            layers=init_layers,
            constraints=[diag],
            return_period_contributions=init_stack,
        )
        for idx in range(num_points)
    ]


@dataclass
class _Anchors:
    w_min: np.ndarray
    w_max: np.ndarray
    b_min: float
    b_max: float
    status_min: str
    status_max: str
    solver_min: str
    solver_max: str
    diags_min: list
    diags_max: list
    tail_idx: np.ndarray
    failed: str = ""


def _catalogue_metric(axis: str, items, mat, weights, layer_req, buf) -> float:
    snap, _, _ = _compute_portfolio_snapshot(
        items,
        mat,
        weights,
        layer_req.total_capital,
        w_mat_buf=buf,
        collateral_yield_pct=float(layer_req.collateral_yield_pct),
    )
    return realized_metric(axis, snap)


def _profit(handle, weights: np.ndarray) -> float:
    return float(np.dot(np.asarray(weights, dtype=np.float64), np.asarray(handle.profit_1x, dtype=np.float64)))


def trace_matched_frontier(
    *,
    req: OptimizerRequest,
    layer_req: OptimizerRequest,
    items: list[dict],
    mat: np.ndarray,
    occ_mat: np.ndarray | None,
    tail_idx: np.ndarray,
    w_mat_buf: np.ndarray,
    num_points: int,
    init_snap,
    init_layers,
    init_stack,
) -> TracedFrontier:
    axis, _label = sweep_spec(req.objective)
    sweep_req = layer_req.model_copy(
        update={"objective": "MAX_EXPECTED_PROFIT", "min_retro_layers": None, "max_retro_layers": None}
    )
    if axis == "std_dev":
        return _trace_sharpe(
            req=req,
            layer_req=layer_req,
            sweep_req=sweep_req,
            items=items,
            mat=mat,
            occ_mat=occ_mat,
            tail_idx=tail_idx,
            w_mat_buf=w_mat_buf,
            num_points=num_points,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
        )
    return _trace_epsilon(
        req=req,
        layer_req=layer_req,
        sweep_req=sweep_req,
        items=items,
        mat=mat,
        occ_mat=occ_mat,
        tail_idx=tail_idx,
        w_mat_buf=w_mat_buf,
        num_points=num_points,
        init_snap=init_snap,
        init_layers=init_layers,
        init_stack=init_stack,
        axis=axis,
    )


def _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, previous):
    del previous
    _trim_memory()
    return _build(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis)


def _enrichment_top_k(layer_req: OptimizerRequest, n_trials: int) -> int:
    # 1-in-100 TVaR averages the top 1% of trials (1,000 of 100k); smaller return-period caps need more.
    min_rp = 100.0
    for tc in layer_req.tvar_caps:
        if tc.return_period > 0:
            min_rp = min(min_rp, float(tc.return_period))
    needed = int(np.ceil(float(n_trials) / max(min_rp, 1.0))) + 200
    return min(n_trials, max(1200, min(needed, 4000)))


def _expand_tail(mat, occ_mat, tail_idx, weights, *, top_k: int = 1200) -> np.ndarray | None:
    extra = _missing_for_basis(mat, occ_mat, tail_idx, weights, top_k=top_k)
    if len(extra) == 0:
        return None
    return np.unique(np.concatenate([tail_idx, extra]))


def _solve_profit(handle, layer_req, mat, buf):
    _set_max_profit_objective(handle)
    bounds = _user_bounds(layer_req)
    return _solve_handle(handle, mat=mat, w_mat_buf=buf, restore_var_cuts=True, **bounds)


def _solve_min_metric(handle, axis: str, layer_req, mat, buf):
    if axis == "collateral":
        _set_min_collateral_objective(handle)
    elif not _set_min_tvar_objective(handle, axis):
        return "HiGHS LP", "Infeasible", handle.cur_w, [_note("The sweep tail is not in the linear programme.")]
    bounds = _user_bounds(layer_req)
    if axis == "tvar_1000":
        cap = _whole_book_cap(layer_req)
        if cap is not None:
            bounds["max_tvar_1000_m"] = cap
    return _solve_handle(handle, mat=mat, w_mat_buf=buf, restore_var_cuts=True, **bounds)


def _trace_epsilon(
    *,
    req,
    layer_req,
    sweep_req,
    items,
    mat,
    occ_mat,
    tail_idx,
    w_mat_buf,
    num_points,
    init_snap,
    init_layers,
    init_stack,
    axis: str,
) -> TracedFrontier:
    handle, tail_mat = _build(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis)

    def _accept(status: str, weights: np.ndarray) -> str:
        if status not in _LEGAL:
            return status
        if _breaches(layer_req, items, mat, occ_mat, weights):
            return "Infeasible"
        return status

    top_k = _enrichment_top_k(layer_req, mat.shape[1])
    # Anchor 2 first: max profit under every set constraint. Enrich while a tail cap is still over.
    solver_max, status_max, w_max, diags_max = _solve_profit(handle, layer_req, mat, w_mat_buf)
    for _ in range(5):
        if status_max not in _LEGAL:
            break
        if not _breaches(layer_req, items, mat, occ_mat, w_max):
            break
        grown = _expand_tail(mat, occ_mat, tail_idx, w_max, top_k=top_k)
        if grown is None:
            break
        tail_idx = grown
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
        solver_max, status_max, w_max, diags_max = _solve_profit(handle, layer_req, mat, w_mat_buf)
    status_max = _accept(status_max, w_max)
    if status_max not in _LEGAL:
        points = _blank_points(
            num_points,
            axis=axis,
            layer_req=layer_req,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
            solver=solver_max,
            note="No portfolio meets every set constraint. Maximising expected profit was infeasible.",
        )
        del handle
        _trim_memory()
        return TracedFrontier(points, [np.array([]) for _ in points], tail_idx, tail_mat, make_sweep_axis(req.objective))

    # Anchor 1: minimise the swept risk under the same constraints.
    solver_min, status_min, w_min, diags_min = _solve_min_metric(handle, axis, layer_req, mat, w_mat_buf)
    if axis.startswith("tvar"):
        for _ in range(2):
            if status_min not in _LEGAL:
                break
            cat_b = _catalogue_metric(axis, items, mat, w_min, layer_req, w_mat_buf)
            lp_obj = float(handle.highs.getInfo().objective_function_value)
            has_breach = bool(_breaches(layer_req, items, mat, occ_mat, w_min))
            if not has_breach and cat_b <= lp_obj + budget_slack(cat_b):
                break
            grown = _expand_tail(mat, occ_mat, tail_idx, w_min, top_k=top_k)
            if grown is None:
                break
            tail_idx = grown
            handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
            solver_min, status_min, w_min, diags_min = _solve_min_metric(handle, axis, layer_req, mat, w_mat_buf)
            solver_max, status_max, w_max, diags_max = _solve_profit(handle, layer_req, mat, w_mat_buf)
            status_max = _accept(status_max, w_max)
            if status_max not in _LEGAL:
                break
    status_min = _accept(status_min, w_min)
    if status_min not in _LEGAL or status_max not in _LEGAL:
        which = "Minimising the swept risk" if status_min not in _LEGAL else "Maximising expected profit"
        points = _blank_points(
            num_points,
            axis=axis,
            layer_req=layer_req,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
            solver=solver_min if status_min not in _LEGAL else solver_max,
            note=f"No portfolio meets every set constraint. {which} was infeasible.",
        )
        del handle
        _trim_memory()
        return TracedFrontier(points, [np.array([]) for _ in points], tail_idx, tail_mat, make_sweep_axis(req.objective))

    b_min = _catalogue_metric(axis, items, mat, w_min, layer_req, w_mat_buf)
    # Lexicographic Anchor 1: among portfolios achieving the minimum swept risk b_min,
    # pick the one with highest expected profit so the left endpoint is Pareto-efficient.
    solver_lex, status_lex, w_lex, diags_lex = resolve_slice(
        handle, axis=axis, budget=b_min, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf
    )
    if status_lex in _LEGAL and not _breaches(layer_req, items, mat, occ_mat, w_lex):
        lex_metric = _catalogue_metric(axis, items, mat, w_lex, layer_req, w_mat_buf)
        if _within(lex_metric, b_min) and _profit(handle, w_lex) > _profit(handle, w_min) + 1e-4:
            solver_min, status_min, w_min, diags_min = solver_lex, status_lex, w_lex, diags_lex
            b_min = min(b_min, lex_metric)

    b_max = _catalogue_metric(axis, items, mat, w_max, layer_req, w_mat_buf)
    p_min = _profit(handle, w_min)
    p_max = _profit(handle, w_max)
    # Keep the left end as the lower risk and the right end as the higher risk.
    if (b_max, p_max) < (b_min, p_min):
        b_min, b_max = b_max, b_min
        w_min, w_max = w_max, w_min
        solver_min, solver_max = solver_max, solver_min
        status_min, status_max = status_max, status_min
        diags_min, diags_max = diags_max, diags_min
        p_min, p_max = p_max, p_min
    if p_max + 1e-3 < p_min or abs(b_max - b_min) <= budget_slack(b_max):
        b_min = b_max
        w_min = w_max
        solver_min, status_min, diags_min = solver_max, status_max, diags_max

    if num_points <= 1 or abs(b_max - b_min) <= budget_slack(b_max):
        grid = np.full(max(num_points, 1), b_max, dtype=np.float64)
    else:
        grid = np.linspace(b_min, b_max, num_points)

    # Exact ratio portfolio, solved on this tail, then the grid is filled around it.
    tangency = _ratio_tangency(
        req, layer_req, items, mat, occ_mat, tail_idx, w_mat_buf, axis
    )
    if tangency is not None and len(tangency[4]) != len(tail_idx):
        tail_idx = tangency[4]
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)

    points: list[FrontierExplorerPoint | None] = [None] * len(grid)
    weights: list[np.ndarray | None] = [None] * len(grid)
    work: list[tuple[int, float]] = []
    for idx, budget in enumerate(grid):
        role = ""
        use_anchor = False
        anchor_w = None
        anchor_status = ""
        anchor_solver = ""
        anchor_diags: list = []
        if abs(float(budget) - b_min) <= budget_slack(b_min) and idx == 0:
            use_anchor = True
            role = "anchor_max" if len(grid) == 1 else "anchor_min"
            anchor_w, anchor_status, anchor_solver, anchor_diags = w_min, status_min, solver_min, diags_min
        elif abs(float(budget) - b_max) <= budget_slack(b_max) and idx == len(grid) - 1:
            use_anchor = True
            role = "anchor_max"
            anchor_w, anchor_status, anchor_solver, anchor_diags = w_max, status_max, solver_max, diags_max
        if use_anchor and anchor_w is not None:
            points[idx] = _point_from(
                idx=idx,
                axis=axis,
                budget=float(budget),
                role=role,
                status=anchor_status,
                solver=anchor_solver,
                weights=anchor_w,
                diags=anchor_diags,
                items=items,
                mat=mat,
                layer_req=layer_req,
                w_mat_buf=w_mat_buf,
                n_scenarios=len(tail_idx),
            )
            weights[idx] = np.asarray(anchor_w, dtype=np.float64).copy()
        else:
            work.append((idx, float(budget)))

    violated: list[tuple[int, float, np.ndarray]] = []

    def _store(idx: int, budget: float, solver: str, status: str, opt_w: np.ndarray, diags) -> None:
        if status in _LEGAL:
            breaches = _breaches(layer_req, items, mat, occ_mat, opt_w)
            metric = _catalogue_metric(axis, items, mat, opt_w, layer_req, w_mat_buf)
            over = not _within(metric, budget)
            tail_miss = over or any(
                name in ("max_tvar_100", "max_tvar_250") or name.startswith("tvar:") for name in breaches
            )
            if tail_miss:
                violated.append((idx, budget, opt_w.copy()))
            elif breaches:
                status = "Infeasible"
        points[idx] = _point_from(
            idx=idx,
            axis=axis,
            budget=budget,
            role="",
            status=status,
            solver=solver,
            weights=opt_w,
            diags=diags,
            items=items,
            mat=mat,
            layer_req=layer_req,
            w_mat_buf=w_mat_buf,
            n_scenarios=len(tail_idx),
        )
        weights[idx] = np.asarray(opt_w, dtype=np.float64).copy()

    # Sweep sequentially on the shared HiGHS handle so each slice warm-starts from the
    # previous optimal basis, stays at 1x memory, uses HiGHS's native multi-core SIP/MIP
    # solver when cores are reserved, and matches the serial run bit-for-bit.
    for s_idx, s_budget in work:
        solver, status, opt_w, diags = resolve_slice(
            handle, axis=axis, budget=s_budget, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf
        )
        _store(s_idx, s_budget, solver, status, opt_w, diags)

    for _ in range(4):
        if not violated:
            break
        missing_batches = [_missing_for_basis(mat, occ_mat, tail_idx, w, top_k=top_k) for _, _, w in violated]
        extra = np.unique(np.concatenate(missing_batches)) if missing_batches else np.arange(0, dtype=np.int64)
        if len(extra) == 0:
            break
        tail_idx = np.unique(np.concatenate([tail_idx, extra]))
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
        still: list[tuple[int, float, np.ndarray]] = []
        for idx, budget, _old in violated:
            solver, status, opt_w, diags = resolve_slice(
                handle, axis=axis, budget=budget, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf
            )
            metric = _catalogue_metric(axis, items, mat, opt_w, layer_req, w_mat_buf) if status in _LEGAL else 0.0
            breaches = _breaches(layer_req, items, mat, occ_mat, opt_w) if status in _LEGAL else []
            over = status in _LEGAL and not _within(metric, budget)
            if status in _LEGAL and (breaches or over):
                still.append((idx, budget, opt_w.copy()))
            if breaches and not over:
                status = "Infeasible"
            points[idx] = _point_from(
                idx=idx,
                axis=axis,
                budget=budget,
                role="",
                status=status,
                solver=solver,
                weights=opt_w,
                diags=diags,
                items=items,
                mat=mat,
                layer_req=layer_req,
                w_mat_buf=w_mat_buf,
                n_scenarios=len(tail_idx),
            )
            weights[idx] = np.asarray(opt_w, dtype=np.float64).copy()
        violated = still
    for idx, budget, _old in violated:
        pt = points[idx]
        if pt is None or pt.status not in _LEGAL:
            continue
        metric = realized_metric(axis, pt.metrics)
        breaches = _breaches(layer_req, items, mat, occ_mat, weights[idx])
        if breaches or not _within(metric, budget):
            points[idx] = pt.model_copy(update={"status": "Infeasible"})

    _insert_tangency(
        points, weights, tangency, axis, items, mat, layer_req, w_mat_buf, len(tail_idx)
    )
    del handle
    _trim_memory()
    paired = [(p, w if w is not None else np.array([])) for p, w in zip(points, weights) if p is not None]
    filled = [p for p, _w in paired]
    filled_w = [w for _p, w in paired]
    budget_idx = next((p.point_index for p in filled if p.point_role == "anchor_max"), len(filled) - 1)
    return TracedFrontier(
        filled,
        filled_w,
        tail_idx,
        tail_mat,
        make_sweep_axis(req.objective, anchor_min=b_min, anchor_max=b_max),
        budget_idx=budget_idx,
    )


def _ratio_tangency(req, layer_req, items, mat, occ_mat, tail_idx, w_mat_buf, axis: str):
    from app.engine import optimizer as opt

    if req.objective == "MAX_RETURN_ON_COLLATERAL":
        solver, status, weights, diags, new_tail = opt._solve_max_return_on_collateral_enriched(
            req=layer_req, items=items, mat=mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
        )
    elif req.objective in RATIO_OBJECTIVE_RP:
        solver, status, weights, diags, new_tail = opt._solve_max_return_on_tvar_enriched(
            req=layer_req,
            items=items,
            mat=mat,
            tail_idx=tail_idx,
            horizon_rp=RATIO_OBJECTIVE_RP[req.objective],
            w_mat_buf=w_mat_buf,
            occ_mat=occ_mat,
        )
    else:
        return None
    if status not in _LEGAL:
        return None
    if _breaches(layer_req, items, mat, occ_mat, weights):
        return None
    return solver, status, weights, diags, new_tail if new_tail is not None else tail_idx


def _insert_tangency(points, weights, tangency, axis, items, mat, layer_req, buf, n_scenarios) -> None:
    if tangency is None:
        return
    solver, status, opt_w, diags, _tail = tangency
    n = len(points)
    if n == 0:
        return
    metric = _catalogue_metric(axis, items, mat, opt_w, layer_req, buf)
    candidates = range(1, n - 1) if n >= 3 else range(n)

    def _slot_coord(i: int) -> float:
        pt = points[i]
        if pt is not None and pt.status in _LEGAL:
            return realized_metric(axis, pt.metrics)
        return float(pt.target_budget) if pt is not None else 0.0

    slot = min(candidates, key=lambda i: abs(_slot_coord(i) - metric))
    points[slot] = _point_from(
        idx=slot,
        axis=axis,
        budget=metric,
        role="tangency",
        status=status,
        solver=solver,
        weights=opt_w,
        diags=diags,
        items=items,
        mat=mat,
        layer_req=layer_req,
        w_mat_buf=buf,
        n_scenarios=n_scenarios,
    )
    weights[slot] = np.asarray(opt_w, dtype=np.float64).copy()


def _trace_sharpe(
    *,
    req,
    layer_req,
    sweep_req,
    items,
    mat,
    occ_mat,
    tail_idx,
    w_mat_buf,
    num_points,
    init_snap,
    init_layers,
    init_stack,
) -> TracedFrontier:
    axis = "std_dev"
    integers = _portfolio_has_integer_decisions(layer_req, items)
    if integers and not highs_miqp_supported():
        points = _blank_points(
            num_points,
            axis=axis,
            layer_req=layer_req,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
            solver="HiGHS MIQP unavailable",
            note=(
                "This book has an on/off decision, and this HiGHS build did not solve a convex mixed-integer "
                "quadratic programme. The continuous relaxation was not substituted."
            ),
        )
        return TracedFrontier(
            points,
            [np.array([]) for _ in points],
            tail_idx,
            mat[:, tail_idx],
            make_sweep_axis(req.objective, sharpe_solver="miqp_unavailable"),
        )

    top_k = _enrichment_top_k(layer_req, mat.shape[1])
    handle, tail_mat = _build(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis)
    solver_max, status_max, w_max, diags_max = _solve_profit(handle, layer_req, mat, w_mat_buf)
    for _ in range(5):
        if status_max not in _LEGAL or not _breaches(layer_req, items, mat, occ_mat, w_max):
            break
        grown = _expand_tail(mat, occ_mat, tail_idx, w_max, top_k=top_k)
        if grown is None:
            break
        tail_idx = grown
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
        solver_max, status_max, w_max, diags_max = _solve_profit(handle, layer_req, mat, w_mat_buf)
    if status_max in _LEGAL and _breaches(layer_req, items, mat, occ_mat, w_max):
        status_max = "Infeasible"
    if status_max not in _LEGAL:
        points = _blank_points(
            num_points,
            axis=axis,
            layer_req=layer_req,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
            solver=solver_max,
            note="No portfolio meets every set constraint. Maximising expected profit was infeasible.",
        )
        del handle
        _trim_memory()
        return TracedFrontier(
            points,
            [np.array([]) for _ in points],
            tail_idx,
            tail_mat,
            make_sweep_axis(req.objective, sharpe_solver="miqp" if integers else "qp"),
        )

    mu_max = _profit(handle, w_max)
    cov = _prepare_covariance(mat)
    solver_min, status_min, w_min, diags_min = _solve_min_variance(
        handle, mu=-1.0e12, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
    )
    if status_min not in _LEGAL or (status_min in _LEGAL and _breaches(layer_req, items, mat, occ_mat, w_min)):
        if status_min in _LEGAL:
            status_min = "Infeasible"
        note = (
            "HiGHS could not minimise variance on this integer book. A continuous relaxation was not substituted."
            if integers
            else "No portfolio meets every set constraint. Minimising variance was infeasible."
        )
        ready = bool(handle.variance_ready)
        solver_name = "HiGHS MIQP unavailable" if integers and not ready else solver_min
        points = _blank_points(
            num_points,
            axis=axis,
            layer_req=layer_req,
            init_snap=init_snap,
            init_layers=init_layers,
            init_stack=init_stack,
            solver=solver_name,
            note=note,
        )
        del handle
        _trim_memory()
        sharpe_solver = "miqp_unavailable" if integers and not ready else ("miqp" if integers else "qp")
        return TracedFrontier(
            points,
            [np.array([]) for _ in points],
            tail_idx,
            tail_mat,
            make_sweep_axis(req.objective, sharpe_solver=sharpe_solver),
        )

    mu_min = _profit(handle, w_min)
    if mu_max < mu_min:
        mu_min, mu_max = mu_max, mu_min
        w_min, w_max = w_max, w_min
    if num_points <= 1 or abs(mu_max - mu_min) <= max(1e-4, abs(mu_max) * 1e-6):
        mu_grid = np.full(max(num_points, 1), mu_max, dtype=np.float64)
    else:
        mu_grid = np.linspace(mu_min, mu_max, num_points)

    # Right endpoint: minimum variance among portfolios that still earn the maximum profit.
    solver_right, status_right, w_right, diags_right = _solve_min_variance(
        handle, mu=float(mu_max), layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
    )
    if status_right not in _LEGAL or _breaches(layer_req, items, mat, occ_mat, w_right):
        solver_right, status_right, w_right, diags_right = solver_max, status_max, w_max, diags_max

    points: list[FrontierExplorerPoint | None] = [None] * len(mu_grid)
    weights: list[np.ndarray | None] = [None] * len(mu_grid)

    def _put(idx: int, mu: float, role: str, solver: str, status: str, opt_w, diags) -> None:
        if status in _LEGAL and _breaches(layer_req, items, mat, occ_mat, opt_w):
            status = "Infeasible"
        points[idx] = _point_from(
            idx=idx,
            axis=axis,
            budget=float(mu),
            role=role,
            status=status,
            solver=solver,
            weights=opt_w,
            diags=diags,
            items=items,
            mat=mat,
            layer_req=layer_req,
            w_mat_buf=w_mat_buf,
            n_scenarios=len(tail_idx),
        )
        weights[idx] = np.asarray(opt_w, dtype=np.float64).copy()

    for idx, mu in enumerate(mu_grid):
        if idx == 0:
            _put(idx, float(mu_min if abs(mu_grid[0] - mu_min) < 1e-6 else mu), "anchor_min", solver_min, status_min, w_min, diags_min)
            continue
        if idx == len(mu_grid) - 1:
            _put(idx, float(mu_max), "anchor_max", solver_right, status_right, w_right, diags_right)
            continue
        solver, status, opt_w, diags = _solve_min_variance(
            handle, mu=float(mu), layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
        )
        _put(idx, float(mu), "", solver, status, opt_w, diags)

    del handle
    _trim_memory()
    tangency = None
    if not integers:
        solver, status, opt_w, diags = _solve_max_sharpe_qp(
            req=layer_req, items=items, mat=mat, tail_mat=tail_mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
        )
        if status in _LEGAL and not _breaches(layer_req, items, mat, occ_mat, opt_w):
            tangency = (solver, status, opt_w, diags, tail_idx)
            _insert_tangency(points, weights, tangency, axis, items, mat, layer_req, w_mat_buf, len(tail_idx))
            # Every Sharpe slice stores its profit floor in target_budget so retro re-solves keep that floor.
            slot = next(i for i, p in enumerate(points) if p is not None and p.point_role == "tangency")
            mu_tangency = float(points[slot].metrics.expected_profit_m)
            points[slot] = points[slot].model_copy(update={"target_budget": round(mu_tangency, 4)})

    paired = [(p, w if w is not None else np.array([])) for p, w in zip(points, weights) if p is not None]
    filled = [p for p, _w in paired]
    filled_w = [w for _p, w in paired]
    sigma_min = realized_metric(axis, filled[0].metrics) if filled else 0.0
    sigma_max = realized_metric(axis, filled[-1].metrics) if filled else 0.0
    return TracedFrontier(
        filled,
        filled_w,
        tail_idx,
        tail_mat,
        make_sweep_axis(
            req.objective,
            anchor_min=sigma_min,
            anchor_max=sigma_max,
            sharpe_solver="miqp" if integers else "qp",
        ),
        budget_idx=next((p.point_index for p in filled if p.point_role == "anchor_max"), max(0, len(filled) - 1)),
    )
