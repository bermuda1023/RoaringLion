"""Phase 3: Collateralized Fund Waterfall, Marginal Capital & Retro Cost Allocation (Gross vs Net)."""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from pydantic import Field

import numpy as np
import roaring_lion_engine as rle

from app.engine.ilw import evaluate_ilw_trial_payouts
from app.engine.pricing_link import extract_rollup_layers, link_catalog_for_programmes
from app.engine.sim_generator import YeltTable
from app.engine.slice_runner import _resolve_prog_yelt, book_filter_error, evaluate_programme_dag
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, ProfitBuildUp, ProfitBuildUpLine, ProgrammeDeal, RunManifest
from app.models.enums import ContractDirection, IlwTriggerType, NodeType, ViewOfRisk, is_hedge_direction
from app.models.phase1 import IlwPriceRequest
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.currency import CurrencyError
from app.services.loss_files import RegionFilterError
from app.services.portfolio_snapshot import (
    PortfolioScope,
    apply_scope,
    compute_unl_portfolio_events,
    is_ilw_programme,
    select_snapshot_candidates,
)


class RetroAllocationRequest(CamelModel):
    view: ViewOfRisk = ViewOfRisk.ADJUSTED
    total_capital: float = Field(default=160.0, gt=0, le=1_000_000, allow_inf_nan=False)
    allocation_method: Literal["TAIL_RELIEF_COTVAR", "EXPECTED_RECOVERY", "HYBRID_RECOVERY_TAIL"] = "TAIL_RELIEF_COTVAR"
    hybrid_tail_weight: float = Field(default=0.70, ge=0, le=1, allow_inf_nan=False)
    # Optional retro ILW hedge overlay
    retro_ilw_region_perils: list[str] = ["US-FL-WS"]
    retro_ilw_trigger_bn: float = Field(default=40.0, ge=0, allow_inf_nan=False)
    retro_ilw_limit_m: float = Field(default=25.0, ge=0, le=1_000_000, allow_inf_nan=False)
    retro_ilw_rol: float = Field(default=0.20, ge=0, le=5, allow_inf_nan=False)
    # Collateralized fund fee & holdback waterfall assumptions
    amf_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    perf_fee_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    perf_hurdle_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    collateral_yield_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    holdback_buffer_ratio: float = Field(default=0.25, ge=0, le=1, allow_inf_nan=False)  # Fraction of tail loss trapped


class GrossNetLayerRow(CamelModel):
    programme_id: str
    layer_id: str
    layer_name: str
    cedent_name: str
    gross_premium: float
    gross_el: float
    gross_cotvar_250: float
    gross_mroc_pct: float
    allocated_retro_cost: float
    allocated_retro_recovery: float
    net_retro_leakage: float
    retro_tvar_relief: float
    net_cotvar_250: float
    net_mroc_pct: float
    accretive_net: bool


class FundWaterfallSummary(CamelModel):
    total_capital: float
    gross_premium: float
    expected_rip: float
    retro_premium: float
    expected_retro_recovery: float
    collateral_yield: float
    amf_fee: float
    expected_perf_fee: float
    expected_gross_loss: float
    expected_net_loss: float
    expected_trapped_collateral: float
    gross_mean_roc_pct: float
    net_mean_roc_pct: float
    net_effective_irr_pct: float
    gross_tvar_250: float
    net_tvar_250: float
    expected_net_profit: float = 0.0
    profit_build_up: ProfitBuildUp | None = None


class RecoveryAboveLayerLosses(CamelModel):
    """Overlay recovery that no assumed layer absorbs. This is not a layer."""

    label: str = "Recovery above layer losses"
    expected_recovery: float
    net_expected_loss: float
    gross_cotvar_250: float | None = None
    net_cotvar_250: float | None = None
    cotvar_note: str = (
        "Co-TVaR is blank. This line is not a layer, and the layer Co-TVaR figures are unchanged."
    )


class RetroAllocationResponse(CamelModel):
    view: ViewOfRisk
    allocation_method: str
    currency: str
    compute_ms: float
    retro_cost_conservation_error: float
    loss_data_incomplete: bool = False
    waterfall: FundWaterfallSummary
    layers: list[GrossNetLayerRow]
    recovery_above_layer_losses: RecoveryAboveLayerLosses
    manifest: RunManifest


def _allocation_unl_resolver(programmes, all_programmes, yelt, industry_yelt, yelt_by_sim_id):
    """Lazy UNL book for a PORTFOLIO_ROLLUP node. Built here so a worker call does not pickle a closure."""
    cache: dict[str, tuple[np.ndarray, str]] = {}

    def resolve(scope: PortfolioScope, view: ViewOfRisk) -> tuple[np.ndarray, str]:
        key = f"{scope.cache_token()}:{view.value}"
        if key not in cache:
            pool = list((all_programmes or {}).values()) or list(programmes)
            if scope.book_source != "PLANNED":
                pool = select_snapshot_candidates(
                    pool,
                    as_of_date=scope.as_of_date,
                    exclude_programme_id=scope.exclude_programme_id,
                )
            included = apply_scope(pool, scope)
            industry = industry_yelt if any(is_ilw_programme(d.structure, d.instrument) for d in included) else None
            if len(cache) >= 4:
                cache.pop(next(iter(cache)))
            cache[key] = compute_unl_portfolio_events(
                included,
                yelt,
                view,
                all_deals=all_programmes,
                as_of_date=scope.as_of_date,
                industry_yelt=industry,
                scope_token=scope.cache_token(),
                yelt_by_sim_id=yelt_by_sim_id,
            )
        return cache[key]

    return resolve


def compute_gross_net_retro_allocation(
    *,
    req: RetroAllocationRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    portfolio_unl_resolver=None,
) -> RetroAllocationResponse:
    """Compute full Gross vs Net-of-Retro layer economics, Euler Co-TVaR relief, and fund IRR waterfall."""
    t0 = time.perf_counter()
    layer_meta: list[dict[str, Any]] = []
    layer_vecs: list[np.ndarray] = []
    rip_vecs: list[np.ndarray] = []

    resolver = portfolio_unl_resolver or _allocation_unl_resolver(
        programmes, all_programmes, yelt, ind_yelt, yelt_by_sim_id
    )
    ann_by_prog: dict[str, dict[str, np.ndarray]] = {}
    rip_by_prog: dict[str, dict[str, np.ndarray]] = {}
    ordered = [p for p in programmes if not is_hedge_direction(p.direction)] + [
        p for p in programmes if is_hedge_direction(p.direction)
    ]
    for prog in ordered:
        prog_yelt = _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, ind_yelt)
        try:
            _, vecs = evaluate_programme_dag(
                prog,
                prog_yelt,
                LineageRegistry(persist=False),
                views=[req.view],
                industry_yelt=ind_yelt,
                portfolio_unl_resolver=resolver,
            )
        except (RegionFilterError, CurrencyError) as exc:
            tables = ((p, _resolve_prog_yelt(p, yelt, yelt_by_sim_id, ind_yelt)) for p in ordered)
            raise book_filter_error(tables, exc) from exc
        ann_by_prog[prog.programme_id] = vecs["annual"][req.view.value]
        rip_by_prog[prog.programme_id] = vecs["rip"][req.view.value]

    catalog_by_id = link_catalog_for_programmes(programmes, all_programmes)
    fits_by_programme = None
    if req.view == ViewOfRisk.ADJUSTED:
        from app.engine.experience_blend import load_fit_map

        fits_by_programme = load_fit_map(set(catalog_by_id.keys()) | {p.programme_id for p in programmes})
    # One currency for the whole allocation: the programmes' own when they share one, else the
    # reporting currency at the plan rate. An unknown currency is refused by name.
    from app.services.currency import (
        book_currency,
        book_fx_manifest_entries,
        book_fx_rates,
        capital_in_currency,
        convert_rollup_entries,
        shown_currency,
    )

    currency = book_currency((p.currency for p in programmes), fallback=shown_currency(yelt.currency))
    # Fund capital is always entered in reporting currency (USD) and restated in book currency (`H-10.2` / Rule 5).
    eff_capital = capital_in_currency(float(req.total_capital), currency)
    book_fx_rates(programmes, currency)
    alloc_entries = extract_rollup_layers(
        programmes,
        ann_by_prog,
        rip_by_prog,
        all_programmes=catalog_by_id,
        kernel_maps=True,
    )
    ccy_by_pid = {pid: p.currency for pid, p in catalog_by_id.items()}
    ccy_by_pid.update({p.programme_id: p.currency for p in programmes})
    fx_converted = convert_rollup_entries(alloc_entries, ccy_by_pid, currency)
    for entry in alloc_entries:
        sign = -1.0 if entry.is_hedge else 1.0
        loss = np.asarray(entry.loss_vec, dtype=np.float64)
        rip = np.asarray(entry.rip_vec, dtype=np.float64)
        if entry.is_hedge:
            loss = -loss
            if rip.size:
                rip = -rip
        layer_vecs.append(loss)
        rip_vecs.append(rip)
        model_el = float(np.mean(entry.loss_vec)) if len(entry.loss_vec) else 0.0
        blend_delta = 0.0
        rip_blend_delta = 0.0
        if not entry.is_hedge and fits_by_programme and entry.signed_line > 1e-12:
            from app.engine.experience_blend import economics_expected_rip, economics_from_candidates, rollup_mix_keys

            share = float(entry.signed_line)
            entry_prog = catalog_by_id.get(getattr(entry, "source_programme_id", "") or "") or catalog_by_id.get(entry.programme_id)
            # The saved mix is in the programme's currency: blend there, then restate.
            entry_fx = fx_converted.get((entry.programme_id, entry.layer_id), 1.0)
            blended_el = float(
                economics_from_candidates(
                    rollup_mix_keys(entry, entry.programme_id),
                    model_el / entry_fx,
                    share,
                    fits_by_programme,
                    active_vendor=getattr(entry_prog, "active_model_view", None),
                    rates={entry.programme_id: entry.owner_mix_rate},
                )
                * entry_fx
            )
            blend_delta = blended_el - model_el
            max_rip_1x = getattr(entry, "max_rip_1x", None)
            max_rip_line = None if max_rip_1x is None else float(max_rip_1x) * share
            eff_rip = economics_expected_rip(
                float(entry.expected_rip),
                model_el,
                blended_el,
                max_rip=max_rip_line,
                rip_rate_per_loss=float(getattr(entry, "rip_rate_per_loss", 0.0) or 0.0),
                view=req.view.value,
                is_hedge=False,
            )
            rip_blend_delta = eff_rip - float(entry.expected_rip)
        layer_meta.append({
            "programme_id": entry.programme_id,
            "layer_id": entry.layer_id,
            "layer_name": entry.layer_name,
            "cedent_name": entry.cedent_name,
            "premium": sign * float(entry.premium),
            "brokerage_cash": 0.0 if entry.is_hedge else float(entry.premium) * float(entry.brokerage_pct),
            "blend_delta": blend_delta,
            "rip_blend_delta": rip_blend_delta,
            "is_hedge": bool(entry.is_hedge),
        })

    mat = np.vstack(layer_vecs) if layer_vecs else np.zeros((0, yelt.num_trials))
    rip_mat = np.vstack(rip_vecs) if rip_vecs else np.zeros((0, yelt.num_trials))
    m = mat.shape[0]
    gross_port = mat.sum(axis=0)
    port_rip = rip_mat.sum(axis=0)

    # Evaluate retro ILW recovery vector ($M)
    retro_req = IlwPriceRequest(
        name="Portfolio Retro ILW",
        industry_sim_set_id=ind_yelt.sim_set_id,
        region_perils=req.retro_ilw_region_perils,
        trigger_type=IlwTriggerType.BINARY,
        trigger_bn=req.retro_ilw_trigger_bn,
        limit_m=req.retro_ilw_limit_m,
        rol=req.retro_ilw_rol,
        direction=ContractDirection.EXTERNAL_RETRO,
        portfolio_view=req.view,
    )
    retro_rec_vec, _, _ = evaluate_ilw_trial_payouts(ind_yelt, retro_req)
    retro_prem = req.retro_ilw_limit_m * req.retro_ilw_rol
    exp_retro_rec = float(np.mean(retro_rec_vec))
    # A recovery larger than the gross loss stays negative. The layer scale below
    # is still capped at the gross, so one layer is not given more than it lost.
    net_port = gross_port - retro_rec_vec

    # Gross & Net Euler Co-TVaR (1-in-250)
    _, gross_tvar_250, gross_co = rle.euler_cotvar(np.ascontiguousarray(mat, dtype=np.float64), 250.0)
    # Build net layer matrix by proportionally netting overlay ILW recoveries across assumed layers only
    # (existing bound outwards hedges have negative rows in `mat` and must not receive negative ILW recovery).
    assumed_mask = np.array([not m_item.get("is_hedge", False) for m_item in layer_meta], dtype=bool)
    assumed_gross = mat[assumed_mask].sum(axis=0) if np.any(assumed_mask) else np.zeros(yelt.num_trials, dtype=np.float64)
    safe_gross = np.where(assumed_gross > 1e-12, assumed_gross, 1.0)
    rec_ratio = np.where(assumed_gross > 1e-12, np.minimum(retro_rec_vec / safe_gross, 1.0), 0.0)
    net_mat = mat.copy()
    if np.any(assumed_mask):
        net_mat[assumed_mask] = mat[assumed_mask] * (1.0 - rec_ratio[None, :])
    _, net_tvar_250, net_co = rle.euler_cotvar(np.ascontiguousarray(net_mat, dtype=np.float64), 250.0)

    # Per-layer expected recovery and TVaR relief
    if m > 0:
        layer_exp_rec = np.zeros(m, dtype=np.float64)
        if np.any(assumed_mask):
            layer_exp_rec[assumed_mask] = np.mean(mat[assumed_mask] * rec_ratio[None, :], axis=1)
    else:
        layer_exp_rec = np.zeros(0)
    # Per trial, the overlay can pay more than the assumed layers lose. That
    # surplus is not assigned to a layer and is not part of the net book total
    # beyond the recovery already taken in net_port.
    absorbed = np.zeros(yelt.num_trials, dtype=np.float64)
    if m > 0 and np.any(assumed_mask):
        absorbed = np.sum(mat[assumed_mask] * rec_ratio[None, :], axis=0)
    surplus_trial = np.maximum(np.asarray(retro_rec_vec, dtype=np.float64) - absorbed, 0.0)
    surplus_recovery = float(np.mean(surplus_trial)) if surplus_trial.size else 0.0
    # Signed relief: a layer whose net Co-TVaR exceeds its gross Co-TVaR is a credit, not zero.
    layer_tvar_relief = (gross_co - net_co) if m > 0 else np.zeros(0)

    # Allocation weights (guaranteed sum = 1.0, including a negative credit)
    sum_relief = float(np.sum(layer_tvar_relief))
    sum_rec = float(np.sum(layer_exp_rec))
    w_tail = layer_tvar_relief / sum_relief if abs(sum_relief) > 1e-12 else np.full(m, 1.0 / max(m, 1))
    w_rec = layer_exp_rec / sum_rec if sum_rec > 1e-12 else np.full(m, 1.0 / max(m, 1))

    if req.allocation_method == "EXPECTED_RECOVERY":
        weights = w_rec
    elif req.allocation_method == "HYBRID_RECOVERY_TAIL":
        tw = max(0.0, min(1.0, req.hybrid_tail_weight))
        weights = tw * w_tail + (1.0 - tw) * w_rec
    else:
        weights = w_tail

    alloc_retro_cost = weights * retro_prem
    conservation_err = abs(float(np.sum(alloc_retro_cost)) - retro_prem) if m > 0 else 0.0

    rows: list[GrossNetLayerRow] = []
    for i, meta in enumerate(layer_meta):
        g_el = float(np.mean(mat[i])) + float(meta["blend_delta"])
        g_rip = float(np.mean(rip_mat[i])) + float(meta["rip_blend_delta"])
        g_co = float(gross_co[i])
        n_co = float(net_co[i])
        r_cost = float(alloc_retro_cost[i])
        r_rec = float(layer_exp_rec[i])
        g_prof = meta["premium"] - float(meta["brokerage_cash"]) + g_rip - g_el
        n_prof = g_prof - r_cost + r_rec
        g_mroc = (g_prof / g_co) * 100.0 if g_co > 1e-9 else 0.0
        n_mroc = (n_prof / n_co) * 100.0 if n_co > 1e-9 else 0.0
        rows.append(
            GrossNetLayerRow(
                programme_id=meta["programme_id"],
                layer_id=meta["layer_id"],
                layer_name=meta["layer_name"],
                cedent_name=meta["cedent_name"],
                gross_premium=round(meta["premium"], 4),
                gross_el=round(g_el, 4),
                gross_cotvar_250=round(g_co, 4),
                gross_mroc_pct=round(g_mroc, 2),
                allocated_retro_cost=round(r_cost, 4),
                allocated_retro_recovery=round(r_rec, 4),
                net_retro_leakage=round(r_cost - r_rec, 4),
                retro_tvar_relief=round(float(layer_tvar_relief[i]), 4),
                net_cotvar_250=round(n_co, 4),
                net_mroc_pct=round(n_mroc, 2),
                accretive_net=n_mroc >= req.perf_hurdle_pct * 100.0,
            )
        )

    # Collateralized fund waterfall + trapped collateral effective IRR
    gross_prem = sum(m_item["premium"] for m_item in layer_meta)
    brokerage_cash = sum(float(m_item["brokerage_cash"]) for m_item in layer_meta)
    blend_extra = sum(float(m_item["blend_delta"]) for m_item in layer_meta)
    rip_blend_extra = sum(float(m_item["rip_blend_delta"]) for m_item in layer_meta)
    exp_rip = float(np.mean(port_rip)) + rip_blend_extra
    coll_yield = eff_capital * req.collateral_yield_pct
    amf = eff_capital * req.amf_pct

    gross_profit_trial = gross_prem - brokerage_cash + port_rip + rip_blend_extra + coll_yield - amf - gross_port - blend_extra
    net_pre_perf_trial = gross_prem - brokerage_cash + port_rip + rip_blend_extra - retro_prem + coll_yield - amf - net_port - blend_extra
    hurdle_dollars = eff_capital * req.perf_hurdle_pct
    perf_fee_trial = np.maximum(net_pre_perf_trial - hurdle_dollars, 0.0) * req.perf_fee_pct
    net_profit_trial = net_pre_perf_trial - perf_fee_trial

    # Trapped collateral drag: only positive net losses trap collateral (ILW cash gains trap $0, never negative).
    trapped_trial = np.minimum(eff_capital, np.maximum(net_port, 0.0) * req.holdback_buffer_ratio)
    exp_trapped = float(np.mean(trapped_trial))
    net_roc_pct = float(np.mean(net_profit_trial / eff_capital)) * 100.0
    net_irr_pct = (float(np.mean(net_profit_trial)) / (eff_capital + exp_trapped)) * 100.0
    gross_roc_pct = float(np.mean(gross_profit_trial / eff_capital)) * 100.0
    expected_net_profit = float(np.mean(net_profit_trial))
    expected_perf_fee = float(np.mean(perf_fee_trial))
    build_lines: list[ProfitBuildUpLine] = []

    def _add_line(key: str, label: str, amount: float, rate: float | None = None) -> None:
        if abs(amount) < 1e-9:
            return
        build_lines.append(
            ProfitBuildUpLine(
                key=key,
                label=label,
                amount_m=round(amount, 4),
                rate_pct=None if rate is None else round(rate * 100.0, 4),
                capital_m=None if rate is None else round(eff_capital, 4),
            )
        )

    cap_mark = "$" if book_currency == "USD" else f"{book_currency} "
    _add_line("grossPremium", "Gross premium", gross_prem)
    _add_line("brokerage", "Brokerage", -brokerage_cash)
    _add_line("rip", "Reinstatement premium", exp_rip)
    _add_line("retroPremium", "Retro premium", -retro_prem)
    _add_line("retroRecovery", "Expected retro recovery", exp_retro_rec)
    _add_line(
        "collateralYield",
        f"Gross collateral yield on {cap_mark}{eff_capital:.4g}m capital",
        coll_yield,
        req.collateral_yield_pct,
    )
    _add_line(
        "managementFee",
        f"Management fee on {cap_mark}{eff_capital:.4g}m capital",
        -amf,
        req.amf_pct,
    )
    # Use gross loss alongside `+retroRecovery` so `sum(lines) == expected_net_profit` without
    # double-counting retro recoveries (`H-11.2`).
    _add_line("expectedLoss", "Expected gross loss", -float(np.mean(gross_port)) - blend_extra)
    if req.perf_fee_pct:
        _add_line(
            "performanceFee",
            (
                f"Performance fee {req.perf_fee_pct * 100:.4g}% above "
                f"{req.perf_hurdle_pct * 100:.4g}% hurdle on {cap_mark}{eff_capital:.4g}m capital"
            ),
            -expected_perf_fee,
            req.perf_fee_pct,
        )
    profit_build_up = ProfitBuildUp(
        label="Retro profit after fees and retro cost",
        capital_m=round(eff_capital, 4),
        expected_profit_m=round(expected_net_profit, 4),
        lines=build_lines,
    )

    waterfall = FundWaterfallSummary(
        total_capital=round(eff_capital, 4),
        gross_premium=round(gross_prem, 4),
        expected_rip=round(exp_rip, 4),
        retro_premium=round(retro_prem, 4),
        expected_retro_recovery=round(exp_retro_rec, 4),
        collateral_yield=round(coll_yield, 4),
        amf_fee=round(amf, 4),
        expected_perf_fee=round(expected_perf_fee, 4),
        expected_net_profit=round(expected_net_profit, 4),
        profit_build_up=profit_build_up,
        expected_gross_loss=round(float(np.mean(gross_port)), 4),
        expected_net_loss=round(float(np.mean(net_port)), 4),
        expected_trapped_collateral=round(float(np.mean(trapped_trial)), 4),
        gross_mean_roc_pct=round(gross_roc_pct, 2),
        net_mean_roc_pct=round(net_roc_pct, 2),
        net_effective_irr_pct=round(net_irr_pct, 2),
        gross_tvar_250=round(float(gross_tvar_250), 4),
        net_tvar_250=round(float(net_tvar_250), 4),
    )

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    manifest = lineage.record_manifest(
        run_type="GROSS_NET_RETRO_ALLOCATION",
        input_hashes={
            "sim_set": yelt.content_hash,
            "ind_sim_set": ind_yelt.content_hash,
            "req": canonical_hash(req.model_dump()),
            **(book_fx_manifest_entries(programmes, currency) if fx_converted else {}),
        },
        parameters=req.model_dump(),
        output_payload={"net_mean_roc_pct": waterfall.net_mean_roc_pct, "net_tvar_250": waterfall.net_tvar_250},
        breadcrumb=[
            BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
            BreadcrumbStep(entity_type="INDUSTRY_SIM_SET", entity_id=ind_yelt.sim_set_id, label=ind_yelt.name, content_hash=ind_yelt.content_hash),
        ],
    )

    return RetroAllocationResponse(
        view=req.view,
        allocation_method=req.allocation_method,
        currency=currency,
        compute_ms=compute_ms,
        retro_cost_conservation_error=conservation_err,
        waterfall=waterfall,
        layers=rows,
        recovery_above_layer_losses=RecoveryAboveLayerLosses(
            expected_recovery=round(surplus_recovery, 4),
            net_expected_loss=round(-surplus_recovery, 4),
        ),
        loss_data_incomplete=any(
            not str(getattr(p, "sim_set_id", "") or "").strip() for p in programmes
        ),
        manifest=manifest,
    )
