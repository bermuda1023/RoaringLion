"""Objective-matched efficient frontier.

Each slice maximises expected underwriting profit at one budget of the risk the
objective is a ratio of, except Sharpe, which minimises variance at one profit
floor. Every other limit the user set stays a hard ceiling on every slice.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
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
    _deployed_collateral,
    _fast_var_tvar_multi,
    _income_with_tail_rip,
    _loss_net_of_rip,
    _pnl_covariance,
    _retro_credit_fraction,
    _return_period_roc_pct,
    _missing_for_basis,
    _portfolio_has_integer_decisions,
    _portfolio_loss_vec,
    _set_max_profit_objective,
    _set_min_collateral_objective,
    _set_min_tvar_objective,
    _solve_handle,
    _solve_max_sharpe_qp_enriched,
    _tail_row_bounds,
    _unbounded_tvar_bound,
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
    user_1000 = _whole_book_cap(layer_req)
    return {
        "max_tvar_100_m": b100,
        "max_tvar_250_m": b250,
        "max_tvar_1000_m": user_1000 if user_1000 is not None else _unbounded_tvar_bound(),
        "max_deployed_m": float(layer_req.effective_max_deployed_capital()),
    }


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
    status = h.passHessian(
        n_cols,
        nnz,
        highspy.HessianFormat.kTriangular,
        q_start,
        np.asarray(q_index, dtype=np.int32),
        np.asarray(q_value, dtype=np.float64),
    )
    if int(status) != int(highspy.HighsStatus.kOk):
        raise RuntimeError(f"HiGHS passHessian failed with status {status}")


def _prepare_covariance(mat: np.ndarray, items: list | None = None) -> np.ndarray:
    cov = _pnl_covariance(mat, items)
    cov = 0.5 * (cov + cov.T)
    m = cov.shape[0]
    if m:
        scale = max(1.0, float(np.max(np.diag(cov))))
        cov = cov.copy()
        cov[np.diag_indices(m)] += 1e-9 * scale
    return cov


def _build_variance_qp(handle, layer_req: OptimizerRequest, mat: np.ndarray, cov: np.ndarray):
    """Pure m-variable SPD QP (no singular epigraph columns) with all linear constraints."""
    from app.engine import optimizer as opt

    items = handle.scope_items or []
    m = handle.m
    var_bounds = opt._resolve_item_bounds(layer_req, items)

    h = highspy.Highs()
    if getattr(opt._HIGHS_PARALLEL_WORKER, "active", False):
        h.setOptionValue("output_flag", False)
        h.setOptionValue("parallel", "off")
        h.setOptionValue("threads", 1)
    else:
        qp_threads = opt.optimizer_thread_count()
        opt._ensure_highs_scheduler_threads(h, -1)
        opt._ensure_highs_scheduler_threads(h, qp_threads)
        h.setOptionValue("output_flag", False)
        h.setOptionValue("threads", qp_threads)
    h.changeObjectiveSense(highspy.ObjSense.kMinimize)

    col_lb = np.array([float(lb) for lb, _ub, _lk in var_bounds], dtype=np.float64)
    col_ub = np.array([float(ub) for _lb, ub, _lk in var_bounds], dtype=np.float64)
    h.addVars(m, col_lb, col_ub)
    _pass_hessian(h, m, m, cov)

    assumed_idxs = [i for i, it in enumerate(items) if not opt.is_hedge_direction(it["direction"])]
    retro_credit = _retro_credit_fraction(layer_req)
    cap_idxs: list[int] = []
    cap_coeffs: list[float] = []
    for i in range(m):
        c1x = opt._item_capital_after_retro_credit(items[i], retro_credit)
        if abs(c1x) > 1e-12:
            cap_idxs.append(i)
            cap_coeffs.append(c1x)

    if cap_idxs:
        h.addRow(
            float(layer_req.min_deployed_collateral),
            float(layer_req.effective_max_deployed_capital()),
            len(cap_idxs),
            cap_idxs,
            cap_coeffs,
        )

    retro_market_idxs = [
        i for i, it in enumerate(items)
        if it.get("retro_market") and not it.get("retro_ilw") and not it.get("retro_quota_share")
    ]
    if retro_market_idxs:
        for clique in opt.non_overlapping_cliques(items, retro_market_idxs):
            h.addRow(-highspy.kHighsInf, 1.0, len(clique), clique, [1.0] * len(clique))
    all_retro_idxs = [i for i, it in enumerate(items) if it.get("retro_market")]
    if all_retro_idxs and (layer_req.min_retro_premium_m is not None or layer_req.max_retro_premium_m is not None):
        h.addRow(
            float(layer_req.min_retro_premium_m or 0.0),
            float(layer_req.max_retro_premium_m if layer_req.max_retro_premium_m is not None else 1_000_000.0),
            len(all_retro_idxs),
            all_retro_idxs,
            [float(items[i].get("prem_1x") or 0.0) for i in all_retro_idxs],
        )

    if layer_req.max_el_capital_ratio is not None:
        el_coeffs = [
            -float(items[i]["el_1x"]) if opt.is_hedge_direction(items[i]["direction"]) else float(items[i]["el_1x"])
            for i in range(m)
        ]
        h.addRow(
            -highspy.kHighsInf,
            float(layer_req.max_el_capital_ratio * layer_req.total_capital),
            m,
            list(range(m)),
            el_coeffs,
        )

    for cap in layer_req.region_peril_caps:
        rp_idxs = [
            i
            for i in assumed_idxs
            if opt.layer_in_scope(
                list(items[i]["region_perils"]),
                peril=cap.peril,
                region=cap.region,
                region_peril_key=cap.region_peril_key,
            )
        ]
        if rp_idxs:
            h.addRow(-highspy.kHighsInf, float(cap.max_limit_m), len(rp_idxs), rp_idxs, [float(items[i]["limit_1x"]) for i in rp_idxs])

    if layer_req.max_single_cedent_limit_m is not None:
        by_ced: dict[str, list[int]] = {}
        for i in assumed_idxs:
            by_ced.setdefault(items[i]["cedent_name"], []).append(i)
        for idxs_c in by_ced.values():
            h.addRow(
                -highspy.kHighsInf,
                float(layer_req.max_single_cedent_limit_m),
                len(idxs_c),
                idxs_c,
                [float(items[i]["limit_1x"]) for i in idxs_c],
            )

    spend_idxs = [
        i for i, it in enumerate(items) if opt.is_hedge_direction(it["direction"]) and not var_bounds[i][2]
    ]
    if spend_idxs and assumed_idxs:
        r_idx = spend_idxs + assumed_idxs
        r_val = [float(items[i]["prem_1x"]) for i in spend_idxs] + [
            -float(layer_req.max_retro_spend_pct_gross_prem * items[i]["prem_1x"]) for i in assumed_idxs
        ]
        h.addRow(-highspy.kHighsInf, 0.0, len(r_idx), r_idx, r_val)

    if layer_req.max_aggregate_share_pct is not None and assumed_idxs:
        p_agg = float(layer_req.max_aggregate_share_pct) / 100.0
        agg_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_agg) if items[i].get("layer_structure") == "AGGREGATE" else -p_agg)
            for i in assumed_idxs
        ]
        h.addRow(-highspy.kHighsInf, 0.0, len(assumed_idxs), assumed_idxs, agg_coeffs)
    if layer_req.max_occurrence_share_pct is not None and assumed_idxs:
        p_occ = float(layer_req.max_occurrence_share_pct) / 100.0
        occ_coeffs = [
            float(items[i]["limit_1x"]) * ((1.0 - p_occ) if items[i].get("layer_structure") == "OCCURRENCE" else -p_occ)
            for i in assumed_idxs
        ]
        h.addRow(-highspy.kHighsInf, 0.0, len(assumed_idxs), assumed_idxs, occ_coeffs)

    yield_rate = (
        float(getattr(layer_req, "collateral_yield_pct", 0.0) or 0.0)
        - float(getattr(layer_req, "management_fee_pct", 0.0) or 0.0)
    ) / 100.0
    yield_m = float(layer_req.total_capital) * yield_rate
    for rc in layer_req.roc_constraints:
        if rc.metric == "EXPECTED":
            min_profit_m = (float(rc.min_roc_pct) / 100.0) * float(layer_req.total_capital) - yield_m
            h.addRow(min_profit_m, highspy.kHighsInf, m, list(range(m)), np.asarray(handle.profit_1x, dtype=np.float64).tolist())

    profit_floor_row = int(h.getNumRow())
    h.addRow(
        -1.0e12,
        highspy.kHighsInf,
        m,
        list(range(m)),
        np.asarray(handle.profit_1x, dtype=np.float64).tolist(),
    )
    h.setOptionValue("presolve", "on")
    h.setOptionValue("parallel", "off")
    h.setOptionValue("time_limit", 60.0)
    return h, profit_floor_row, var_bounds


def _solve_min_variance(handle, *, mu: float, layer_req: OptimizerRequest, mat: np.ndarray, w_mat_buf, cov):
    from app.engine import optimizer as opt

    del w_mat_buf
    if handle.use_milp:
        return (
            "HiGHS MIQP unavailable",
            "Infeasible",
            handle.cur_w,
            [_note("HiGHS could not attach a convex Hessian to this integer model. A continuous relaxation was not substituted.")],
        )

    if handle.variance_qp is None:
        if cov is None:
            cov = _prepare_covariance(mat, handle.scope_items)
        handle.variance_qp = _build_variance_qp(handle, layer_req, mat, cov)
        handle.variance_ready = True

    h, profit_floor_row, var_bounds = handle.variance_qp
    m = handle.m
    items = handle.scope_items or []
    occ_mat = handle.occ_mat
    h.changeRowBounds(int(profit_floor_row), float(mu), highspy.kHighsInf)

    cap_100 = _active_tvar_cap(layer_req.max_tvar_100_m)
    cap_250 = _active_tvar_cap(layer_req.max_tvar_250_m)
    rp_rocs = [rc for rc in layer_req.roc_constraints if rc.metric in ("TVAR", "VAR")]
    extra_caps = [
        (tc, opt._scope_idxs(items, peril=tc.peril, region=tc.region, region_peril_key=tc.region_peril_key))
        for tc in layer_req.tvar_caps
    ]
    extra_caps = [(tc, sub) for tc, sub in extra_caps if sub]
    yield_m = float(layer_req.total_capital) * (
        (
            float(getattr(layer_req, "collateral_yield_pct", 0.0) or 0.0)
            - float(getattr(layer_req, "management_fee_pct", 0.0) or 0.0)
        )
        / 100.0
    )
    net_income_1x = np.asarray(handle.net_income_1x, dtype=np.float64)

    status = "Infeasible"
    opt_w = handle.cur_w.copy()
    best_legal_w: np.ndarray | None = None
    best_legal_var = float("inf")
    best_legal_status = "Infeasible"
    temp_var_rows: list[int] = []

    for it_num in range(28):
        h.run()
        status = h.modelStatusToString(h.getModelStatus())
        info = h.getInfo()
        if status not in _LEGAL:
            # Accept a clock-stopped iterate ONLY when HiGHS certifies primal feasibility and bounds hold.
            if "time limit" in status.lower() and int(info.primal_solution_status) == int(highspy.SolutionStatus.kSolutionStatusFeasible):
                status = "Feasible"
            else:
                break
        sol = h.getSolution()
        if len(sol.col_value) < m:
            status = "Infeasible"
            break
        cand_w = np.array(sol.col_value[:m], dtype=np.float64)
        if not np.all(np.isfinite(cand_w)):
            status = "Infeasible"
            break
        # Verify variable bounds and profit floor explicitly
        bounds_ok = all(lb - 1e-4 <= cand_w[i] <= ub + 1e-4 for i, (lb, ub, _) in enumerate(var_bounds))
        if not bounds_ok or _profit(handle, cand_w) + 1e-3 < float(mu):
            status = "Infeasible"
            break
        for i, (lb, ub, _) in enumerate(var_bounds):
            cand_w[i] = float(min(ub, max(lb, cand_w[i])))
        opt_w = cand_w

        aep_loss = _portfolio_loss_vec(mat, opt_w)
        needed_aep_rps: set[float] = set()
        if cap_100 is not None:
            needed_aep_rps.add(100.0)
        if cap_250 is not None:
            needed_aep_rps.add(250.0)
        for tc, sub in extra_caps:
            if tc.basis != "OEP" and len(sub) == m:
                needed_aep_rps.add(float(tc.return_period))
        for rc in rp_rocs:
            if rc.basis != "OEP":
                needed_aep_rps.add(float(rc.return_period or 10.0))
        aep_vt = opt._eval_var_tvar_at_rps(aep_loss, sorted(needed_aep_rps)) if needed_aep_rps else {}

        cuts_added = 0
        if cap_100 is not None and float(aep_vt[100.0][1]) > cap_100 + 1e-3:
            g = opt._tvar_subgradient(mat, aep_loss, 100.0)
            h.addRow(-highspy.kHighsInf, float(cap_100), m, list(range(m)), [float(v) for v in g])
            cuts_added += 1
        if cap_250 is not None and float(aep_vt[250.0][1]) > cap_250 + 1e-3:
            g = opt._tvar_subgradient(mat, aep_loss, 250.0)
            h.addRow(-highspy.kHighsInf, float(cap_250), m, list(range(m)), [float(v) for v in g])
            cuts_added += 1
        for tc, sub in extra_caps:
            rp = float(tc.return_period)
            loss_mat = opt._loss_matrix_for(tc.basis, mat, occ_mat)
            if tc.basis != "OEP" and len(sub) == m:
                scoped_loss = aep_loss
                pair = aep_vt[rp]
            else:
                scoped_loss = opt._scoped_port_loss(loss_mat, opt_w, sub)
                pair = opt._eval_var_tvar_at_rps(scoped_loss, [rp])[rp]
            val = opt.tail_statistic(pair[0], pair[1], tc.measure)
            if float(val) > float(tc.max_tvar_m) + 1e-3:
                sub_mat = loss_mat[sub, :]
                is_local_var = tc.measure == "VAR" and it_num < 10
                g_sub = (
                    opt._var_local_gradient(sub_mat, scoped_loss, opt_w[sub], rp, float(pair[0]))
                    if is_local_var
                    else opt._tvar_subgradient(sub_mat, scoped_loss, rp)
                )
                row_idx = int(h.getNumRow())
                h.addRow(-highspy.kHighsInf, float(tc.max_tvar_m), len(sub), sub, [float(v) for v in g_sub])
                if is_local_var:
                    temp_var_rows.append(row_idx)
                cuts_added += 1
        if rp_rocs:
            net_inc = float(np.dot(opt_w, net_income_1x))
            for rc in rp_rocs:
                rp = float(rc.return_period or 10.0)
                loss_mat = opt._loss_matrix_for(rc.basis, mat, occ_mat)
                if rc.basis == "OEP":
                    port_loss_rc = _portfolio_loss_vec(loss_mat, opt_w)
                    pair = opt._eval_var_tvar_at_rps(port_loss_rc, [rp])[rp]
                else:
                    port_loss_rc = aep_loss
                    pair = aep_vt[rp]
                loss_rp = opt.tail_statistic(pair[0], pair[1], rc.metric)
                act_roc = _return_period_roc_pct(
                    net_income=net_inc,
                    yield_m=yield_m,
                    loss_rp=loss_rp,
                    total_capital=float(layer_req.total_capital),
                    items=items,
                    weights=opt_w,
                    port_loss=port_loss_rc,
                    return_period=rp,
                    metric=rc.metric,
                )
                if act_roc < float(rc.min_roc_pct) - 0.01:
                    is_local_var = rc.metric == "VAR" and it_num < 10
                    g = (
                        opt._var_local_gradient(loss_mat, port_loss_rc, opt_w, rp, float(pair[0]))
                        if is_local_var
                        else opt._tvar_subgradient(loss_mat, port_loss_rc, rp)
                    )
                    rhs = yield_m - (float(rc.min_roc_pct) / 100.0) * float(layer_req.total_capital)
                    row_idx = int(h.getNumRow())
                    income = _income_with_tail_rip(net_income_1x, items, port_loss_rc, rp, rc.metric)
                    h.addRow(-highspy.kHighsInf, rhs, m, list(range(m)), [float(g[i] - income[i]) for i in range(m)])
                    if is_local_var:
                        temp_var_rows.append(row_idx)
                    cuts_added += 1

        breaches = _breaches(layer_req, items, mat, occ_mat, opt_w)
        if not breaches:
            v = float(np.var(aep_loss))
            if v < best_legal_var:
                best_legal_var = v
                best_legal_w = opt_w.copy()
                best_legal_status = status
            if cuts_added == 0:
                break
        elif cuts_added == 0:
            break

    # Remove non-convex local VaR cuts (keep globally valid convex TVaR cuts across slices).
    for row_idx in reversed(temp_var_rows):
        if row_idx < int(h.getNumRow()):
            h.deleteRows(row_idx, row_idx)

    if best_legal_w is not None:
        return "HiGHS QP", best_legal_status, best_legal_w, []
    return "HiGHS QP", "Infeasible", opt_w, []


def _build(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis: str):
    tail_mat = mat[:, tail_idx]
    pre_reprice = bool(getattr(layer_req, "suggest_retro_from_market", False))
    handle = _build_highs_model(
        req=sweep_req,
        items=items,
        mat=mat,
        tail_mat=tail_mat,
        include_tvar_100=axis == "tvar_100" or _active_tvar_cap(layer_req.max_tvar_100_m) is not None,
        include_tvar_1000=axis == "tvar_1000" or _whole_book_cap(layer_req) is not None,
        occ_mat=occ_mat,
        occ_tail=None if occ_mat is None else occ_mat[:, tail_idx],
        mip_rel_gap=0.015 if pre_reprice else 0.005,
        mip_time_limit=12.0 if pre_reprice else 35.0,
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
        management_fee_pct=float(getattr(layer_req, "management_fee_pct", 0.0) or 0.0),
        retro_collateral_credit_pct=float(layer_req.retro_collateral_credit_pct),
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
    """Unrounded full-catalogue risk metric so LP bounds and anchor intervals never suffer display rounding."""
    del buf
    w = np.asarray(weights, dtype=np.float64)
    if axis == "collateral":
        return _deployed_collateral(items, w, _retro_credit_fraction(layer_req))
    if axis == "std_dev":
        if mat.shape[1] == 0:
            return 0.0
        pnl = _portfolio_loss_vec(_loss_net_of_rip(mat, items), w)
        return float(np.std(pnl))
    rp = 100.0 if axis == "tvar_100" else (1000.0 if axis == "tvar_1000" else 250.0)
    return float(_fast_var_tvar_multi(mat, w, [rp])[0][1])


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
    if handle.use_milp:
        from app.engine import optimizer as _opt_warm

        _opt_warm._set_mip_warm_start(handle, w_max)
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
    lex_eps = max(1e-7, abs(b_min) * 1e-7)
    if handle.use_milp:
        from app.engine import optimizer as _opt_lex

        _opt_lex._set_mip_warm_start(handle, w_min)
    solver_lex, status_lex, w_lex, diags_lex = resolve_slice(
        handle, axis=axis, budget=b_min + lex_eps, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf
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
        req, layer_req, items, mat, occ_mat, tail_idx, w_mat_buf, axis, seed_w0=w_max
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

    from app.engine import optimizer as opt

    n_threads = opt.optimizer_thread_count()
    inc_100_flag = axis == "tvar_100" or _active_tvar_cap(layer_req.max_tvar_100_m) is not None
    inc_1000_flag = axis == "tvar_1000" or _whole_book_cap(layer_req) is not None

    if handle.use_milp and n_threads >= 2 and len(work) >= 2:
        # For MILP models, basis warm-starting across slices does not bypass branch-and-bound.
        # Parallelize independent slices across reserved CPU cores and seed each slice with `w_min`,
        # which is guaranteed primal-feasible for every budget >= b_min.
        occ_sub_cur = None if occ_mat is None else occ_mat[:, tail_idx]
        slice_workers = min(n_threads, len(work))
        pre_reprice_slice = bool(getattr(layer_req, "suggest_retro_from_market", False))
        slice_gap = 0.015 if pre_reprice_slice else 0.005
        slice_tlim = 10.0 if pre_reprice_slice else 25.0

        def _solve_milp_slice(item_pair: tuple[int, float]):
            s_idx_w, s_budget_w = item_pair
            opt._HIGHS_PARALLEL_WORKER.active = True
            try:
                loc_h = _build_highs_model(
                    req=sweep_req,
                    items=items,
                    mat=mat,
                    tail_mat=tail_mat,
                    include_tvar_100=inc_100_flag,
                    include_tvar_1000=inc_1000_flag,
                    occ_mat=occ_mat,
                    occ_tail=occ_sub_cur,
                    mip_rel_gap=slice_gap,
                    mip_time_limit=slice_tlim,
                    warm_w=w_min,
                )
                try:
                    sv, st, ow, dg = resolve_slice(
                        loc_h, axis=axis, budget=s_budget_w, layer_req=layer_req, mat=mat, w_mat_buf=None
                    )
                    return s_idx_w, s_budget_w, sv, st, ow, dg
                finally:
                    del loc_h
            finally:
                opt._HIGHS_PARALLEL_WORKER.active = False

        with opt._highs_parallel_worker_pool():
            with ThreadPoolExecutor(max_workers=slice_workers) as pool:
                slice_results = list(pool.map(_solve_milp_slice, work))
        for s_idx, s_budget, solver, status, opt_w, diags in slice_results:
            _store(s_idx, s_budget, solver, status, opt_w, diags)
    else:
        # Sweep sequentially on the shared HiGHS handle for pure LPs (or 1-core hosts) so each
        # slice warm-starts from the previous optimal basis, stays at 1x memory, uses HiGHS's
        # native multi-core SIP solver when cores are reserved, and matches serial bit-for-bit.
        for s_idx, s_budget in work:
            if handle.use_milp:
                opt._set_mip_warm_start(handle, w_min)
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
        if handle.use_milp and n_threads >= 2 and len(violated) >= 2:
            occ_sub_enr = None if occ_mat is None else occ_mat[:, tail_idx]
            enr_workers = min(n_threads, len(violated))

            def _solve_enr_slice(v_tuple: tuple[int, float, np.ndarray]):
                v_idx, v_budget, _v_old = v_tuple
                opt._HIGHS_PARALLEL_WORKER.active = True
                try:
                    loc_h = _build_highs_model(
                        req=sweep_req,
                        items=items,
                        mat=mat,
                        tail_mat=tail_mat,
                        include_tvar_100=inc_100_flag,
                        include_tvar_1000=inc_1000_flag,
                        occ_mat=occ_mat,
                        occ_tail=occ_sub_enr,
                        mip_time_limit=30.0,
                        warm_w=w_min,
                    )
                    try:
                        sv, st, ow, dg = resolve_slice(
                            loc_h, axis=axis, budget=v_budget, layer_req=layer_req, mat=mat, w_mat_buf=None
                        )
                        return v_idx, v_budget, sv, st, ow, dg
                    finally:
                        del loc_h
                finally:
                    opt._HIGHS_PARALLEL_WORKER.active = False

            with opt._highs_parallel_worker_pool():
                with ThreadPoolExecutor(max_workers=enr_workers) as pool:
                    enr_results = list(pool.map(_solve_enr_slice, violated))
        else:
            enr_results = []
            for idx, budget, _old in violated:
                if handle.use_milp:
                    opt._set_mip_warm_start(handle, w_min)
                solver, status, opt_w, diags = resolve_slice(
                    handle, axis=axis, budget=budget, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf
                )
                enr_results.append((idx, budget, solver, status, opt_w, diags))

        for idx, budget, solver, status, opt_w, diags in enr_results:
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


def _ratio_tangency(req, layer_req, items, mat, occ_mat, tail_idx, w_mat_buf, axis: str, *, seed_w0=None):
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
            seed_w0=seed_w0,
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

    def _slot_coord(i: int) -> float:
        pt = points[i]
        if pt is not None and pt.status in _LEGAL:
            return realized_metric(axis, pt.metrics)
        return float(pt.target_budget) if pt is not None else 0.0

    # If tangency coincides with an endpoint, update that endpoint directly instead of
    # overwriting an interior slice and duplicating the endpoint on the curve.
    if n >= 2 and abs(_slot_coord(n - 1) - metric) <= budget_slack(metric):
        slot = n - 1
    elif n >= 2 and abs(_slot_coord(0) - metric) <= budget_slack(metric):
        slot = 0
    else:
        candidates = range(1, n - 1) if n >= 3 else range(n)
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
    cov = _prepare_covariance(mat, items)
    solver_min, status_min, w_min, diags_min = _solve_min_variance(
        handle, mu=-1.0e12, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
    )
    for _ in range(3):
        if status_min not in _LEGAL or not _breaches(layer_req, items, mat, occ_mat, w_min):
            break
        grown = _expand_tail(mat, occ_mat, tail_idx, w_min, top_k=top_k)
        if grown is None:
            break
        tail_idx = grown
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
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
    mu_right_floor = float(mu_max) - max(1e-7, abs(float(mu_max)) * 1e-7)
    solver_right, status_right, w_right, diags_right = _solve_min_variance(
        handle, mu=mu_right_floor, layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
    )
    if status_right not in _LEGAL or _breaches(layer_req, items, mat, occ_mat, w_right):
        solver_right, status_right, w_right, diags_right = solver_max, status_max, w_max, diags_max

    points: list[FrontierExplorerPoint | None] = [None] * len(mu_grid)
    weights: list[np.ndarray | None] = [None] * len(mu_grid)
    violated: list[tuple[int, float, str, np.ndarray]] = []

    def _put(idx: int, mu: float, role: str, solver: str, status: str, opt_w, diags, *, allow_enrich: bool = False) -> None:
        if status in _LEGAL:
            breaches = _breaches(layer_req, items, mat, occ_mat, opt_w)
            tail_miss = any(
                name in ("max_tvar_100", "max_tvar_250") or name.startswith("tvar:") or name.startswith("roc:TVAR")
                for name in breaches
            )
            if allow_enrich and tail_miss:
                violated.append((idx, float(mu), role, np.asarray(opt_w, dtype=np.float64).copy()))
            elif breaches:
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
        _put(idx, float(mu), "", solver, status, opt_w, diags, allow_enrich=True)

    for _ in range(4):
        if not violated:
            break
        missing_batches = [_missing_for_basis(mat, occ_mat, tail_idx, w, top_k=top_k) for _, _, _, w in violated]
        extra = np.unique(np.concatenate(missing_batches)) if missing_batches else np.arange(0, dtype=np.int64)
        if len(extra) == 0:
            break
        tail_idx = np.unique(np.concatenate([tail_idx, extra]))
        handle, tail_mat = _rebuild(layer_req, sweep_req, items, mat, occ_mat, tail_idx, axis, handle)
        still: list[tuple[int, float, str, np.ndarray]] = []
        for idx, mu, role, _old in violated:
            solver, status, opt_w, diags = _solve_min_variance(
                handle, mu=float(mu), layer_req=layer_req, mat=mat, w_mat_buf=w_mat_buf, cov=cov
            )
            breaches = _breaches(layer_req, items, mat, occ_mat, opt_w) if status in _LEGAL else []
            if status in _LEGAL and breaches:
                still.append((idx, float(mu), role, np.asarray(opt_w, dtype=np.float64).copy()))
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
        violated = still
    for idx, _mu, _role, _old in violated:
        pt = points[idx]
        if pt is None or pt.status not in _LEGAL:
            continue
        if _breaches(layer_req, items, mat, occ_mat, weights[idx]):
            points[idx] = pt.model_copy(update={"status": "Infeasible"})

    del handle
    _trim_memory()
    tangency = None
    if not integers:
        solver, status, opt_w, diags, tail_idx = _solve_max_sharpe_qp_enriched(
            req=layer_req, items=items, mat=mat, tail_idx=tail_idx, w_mat_buf=w_mat_buf, occ_mat=occ_mat
        )
        tail_mat = mat[:, tail_idx]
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
