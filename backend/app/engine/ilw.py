"""Instant ILW Pricing & Portfolio Hedge-Effectiveness Engine over Background Industry YELTs."""

from __future__ import annotations

import json
import time

import numpy as np
import roaring_lion_engine as rle

from app.engine.sim_generator import YeltTable, rp_keys_for
from app.models.domain import BreadcrumbStep
from app.models.enums import ContractDirection, IlwTriggerType
from app.models.phase1 import IlwPriceRequest, IlwPriceResponse
from app.services.lineage import LineageRegistry, canonical_hash


class UnknownRegionPerilError(ValueError):
    """The request names a region-peril the industry table does not have."""


def evaluate_ilw_trial_payouts(ind_yelt: YeltTable, req: IlwPriceRequest) -> tuple[np.ndarray, float, float]:
    """Compute annual ILW payout vector ($M) across all trials, plus attach & exhaust probabilities (%).

    `ind_yelt.losses` are in $B industry loss.
    """
    yelt_keys = rp_keys_for(ind_yelt)
    key_to_id = {str(k).strip().upper(): idx for idx, k in enumerate(yelt_keys)}
    allowed = set(req.region_perils)
    if not allowed or any(str(k).strip().upper() == "ALL" for k in allowed):
        mask = np.ones(len(ind_yelt.losses), dtype=bool)
    else:
        # US-ALL-WS means every US wind key this table has, read from the table's own
        # key list (US-FL-WS, US-TX-WS, ... on the house table; state keys on a state
        # table). Any other code in the same selection stays.
        wanted = {str(k).strip().upper() for k in allowed if str(k).strip()}
        allowed_ids: set[int] = set()
        if "US-ALL-WS" in wanted:
            wanted.discard("US-ALL-WS")
            us_wind = [idx for key, idx in key_to_id.items() if key.startswith("US-") and key.endswith("-WS")]
            if not us_wind:
                raise UnknownRegionPerilError(
                    "US-ALL-WS matches no key on this industry table. "
                    f"The table has: {', '.join(sorted(key_to_id)[:12])}."
                )
            allowed_ids.update(us_wind)
        # A firm-region pair (GULF-WS) also means every state key the active region map puts
        # in that region, the same as in a region-peril filter.
        from app.engine.slice_runner import _explicit_filter_keys

        mapped: set[str] = set()
        for code in sorted(wanted):
            found = {str(k).strip().upper() for k in _explicit_filter_keys([code], list(yelt_keys))}
            if found:
                mapped |= found
                wanted.discard(code)
        allowed_ids.update(key_to_id[k] for k in mapped)
        unknown = sorted(k for k in wanted if k not in key_to_id)
        if unknown:
            raise UnknownRegionPerilError(
                f"Unknown region-peril code(s): {', '.join(unknown[:8])}. "
                f"The table has: {', '.join(sorted(key_to_id)[:12])}."
            )
        allowed_ids.update(key_to_id[k] for k in wanted)
        mask = np.isin(ind_yelt.rp_ids, sorted(allowed_ids))

    ind_vals = np.where(mask, ind_yelt.losses, 0.0)
    n_trials = ind_yelt.num_trials
    trig = req.trigger_bn
    exh = req.exhaustion_bn if (req.exhaustion_bn is not None and req.exhaustion_bn > trig) else trig

    # Collapse multi-row events sharing (trial_id, event_id) before occurrence/trigger checks.
    ev_trials = ind_yelt.trial_ids
    ev_ids = ind_yelt.event_ids
    ev_days = ind_yelt.day_of_year
    ev_vals = ind_vals
    if len(ev_vals) > 1 and req.trigger_type != IlwTriggerType.AGGREGATE:
        te_order = np.lexsort((ev_ids, ev_trials))
        ts = ev_trials[te_order]
        es = ev_ids[te_order]
        is_new = np.empty(len(ts), dtype=bool)
        is_new[0] = True
        is_new[1:] = (ts[1:] != ts[:-1]) | (es[1:] != es[:-1])
        if not np.all(is_new):
            starts = np.flatnonzero(is_new)
            ev_trials = ts[starts]
            ev_ids = es[starts]
            ev_days = ev_days[te_order][starts]
            ev_vals = np.add.reduceat(ind_vals[te_order], starts)

    if req.trigger_type == IlwTriggerType.BINARY:
        # Per-trial max industry event >= trigger => full limit payout
        max_ev = np.zeros(n_trials, dtype=np.float64)
        np.maximum.at(max_ev, ev_trials - 1, ev_vals)
        hit = max_ev >= trig
        payout = np.where(hit, req.limit_m, 0.0)
        attach_prob = float(np.mean(hit)) * 100.0
        exhaust_prob = attach_prob
    elif req.trigger_type == IlwTriggerType.PRO_RATA:
        # Each triggering event recovers on its own index, in catalogue order, until the
        # limit is used up. The year pays min(limit, sum of those recoveries), not the
        # single largest event.
        span = max(exh - trig, 1e-6)
        raw_ev = np.clip((ev_vals - trig) / span, 0.0, 1.0) * req.limit_m
        order = np.lexsort((
            np.arange(len(ev_vals), dtype=np.int64),
            ev_ids,
            ev_days,
            ev_trials,
        ))
        raw_ord = raw_ev[order]
        trial_ord = ev_trials[order]
        change = np.empty(len(raw_ord), dtype=bool)
        if len(raw_ord):
            change[0] = True
            if len(raw_ord) > 1:
                change[1:] = trial_ord[1:] != trial_ord[:-1]
            cs = np.cumsum(raw_ord)
            prev = np.zeros(len(raw_ord), dtype=np.float64)
            if len(raw_ord) > 1:
                prev[1:] = cs[:-1]
            seg = cs - np.maximum.accumulate(np.where(change, prev, 0.0))
            capped = np.minimum(seg, req.limit_m)
            prev_cap = np.zeros(len(raw_ord), dtype=np.float64)
            if len(raw_ord) > 1:
                prev_cap[1:] = capped[:-1]
            prev_cap[change] = 0.0
            pay = np.zeros(len(raw_ord), dtype=np.float64)
            pay[order] = capped - prev_cap
        else:
            pay = raw_ev
        payout = np.bincount(ev_trials - 1, weights=pay, minlength=n_trials)
        attach_prob = float(np.mean(payout > 1e-12)) * 100.0
        exhaust_prob = float(np.mean(payout >= req.limit_m - 1e-9)) * 100.0
    elif req.trigger_type == IlwTriggerType.AGGREGATE:
        ann_ind = np.bincount(ind_yelt.trial_ids - 1, weights=ind_vals, minlength=n_trials)
        if exh > trig:
            frac = np.clip((ann_ind - trig) / (exh - trig), 0.0, 1.0)
            payout = frac * req.limit_m
            attach_prob = float(np.mean(ann_ind > trig)) * 100.0
            exhaust_prob = float(np.mean(ann_ind >= exh)) * 100.0
        else:
            hit = ann_ind >= trig
            payout = np.where(hit, req.limit_m, 0.0)
            attach_prob = float(np.mean(hit)) * 100.0
            exhaust_prob = attach_prob
    else:
        # SECOND_EVENT: triggers only if >= 2 distinct events in the same trial exceed trigger_bn
        exceed_counts = np.bincount(
            ev_trials - 1,
            weights=(ev_vals >= trig).astype(np.float64),
            minlength=n_trials,
        )
        hit = exceed_counts >= 2.0
        payout = np.where(hit, req.limit_m, 0.0)
        attach_prob = float(np.mean(hit)) * 100.0
        exhaust_prob = attach_prob

    return payout, attach_prob, exhaust_prob


def price_ilw_with_portfolio_hedge(
    *,
    req: IlwPriceRequest,
    ind_yelt: YeltTable,
    portfolio_gross_loss_by_trial: np.ndarray,
    lineage: LineageRegistry,
    portfolio_fx: dict[str, str] | None = None,
) -> IlwPriceResponse:
    """Price an ILW standalone AND quantify exact basis-risk & TVaR hedge impact against a portfolio."""
    t0 = time.perf_counter()
    payout, attach_prob, exhaust_prob = evaluate_ilw_trial_payouts(ind_yelt, req)

    el_m = float(np.mean(payout))
    sd_m = float(np.std(payout))
    prem_m = req.limit_m * req.rol
    elr_pct = (el_m / prem_m) * 100.0 if prem_m > 0 else 0.0

    # Portfolio hedge analytics (exact trial-by-trial correlation on shared event catalogue)
    gross_ep = json.loads(rle.ep_stats(np.ascontiguousarray(portfolio_gross_loss_by_trial, dtype=np.float64), [250.0]))
    gross_tvar_250 = float(gross_ep["ep_points"][0]["tvar"])

    if req.direction == ContractDirection.ASSUMED:
        net_vec = portfolio_gross_loss_by_trial + payout
    else:
        # CEDED / EXTERNAL_RETRO hedge reduces portfolio loss
        net_vec = np.maximum(portfolio_gross_loss_by_trial - payout, 0.0)

    net_ep = json.loads(rle.ep_stats(np.ascontiguousarray(net_vec, dtype=np.float64), [250.0]))
    net_tvar_250 = float(net_ep["ep_points"][0]["tvar"])
    tvar_reduction = gross_tvar_250 - net_tvar_250

    if np.std(portfolio_gross_loss_by_trial) > 1e-12 and sd_m > 1e-12:
        corr = float(np.corrcoef(portfolio_gross_loss_by_trial, payout)[0, 1])
    else:
        corr = 0.0

    # Hedge effectiveness: TVaR saved divided by theoretical max saving (ILW limit)
    hedge_eff = (tvar_reduction / req.limit_m) * 100.0 if req.limit_m > 0 else 0.0
    # Basis risk residual: expected shortfall where portfolio > 1-in-100 VaR yet ILW pays < limit
    p99 = float(np.quantile(portfolio_gross_loss_by_trial, 0.99))
    tail_mask = portfolio_gross_loss_by_trial >= p99
    basis_residual = float(np.mean(np.maximum(req.limit_m - payout[tail_mask], 0.0))) if np.any(tail_mask) else 0.0
    cost_per_tvar = (prem_m / tvar_reduction) if tvar_reduction > 1e-6 else None

    compute_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    req_hash = canonical_hash(req.model_dump())
    manifest = lineage.record_manifest(
        run_type="ILW_PRICE",
        # `portfolio_fx` says how the book was restated in the ILW's currency for the hedge figures.
        input_hashes={"industry_sim_set": ind_yelt.content_hash, "ilw_spec": req_hash, **(portfolio_fx or {})},
        parameters=req.model_dump(),
        output_payload={"el_m": round(el_m, 4), "tvar_250_reduction_m": round(tvar_reduction, 4)},
        breadcrumb=[
            BreadcrumbStep(
                entity_type="INDUSTRY_SIM_SET",
                entity_id=ind_yelt.sim_set_id,
                label=ind_yelt.name,
                content_hash=ind_yelt.content_hash,
            ),
            BreadcrumbStep(
                entity_type="ILW_STRUCTURE",
                entity_id=f"ilw-{req_hash[:8]}",
                label=req.name,
                content_hash=req_hash,
            ),
        ],
    )

    return IlwPriceResponse(
        name=req.name,
        industry_sim_set_id=ind_yelt.sim_set_id,
        event_catalog_id=ind_yelt.event_catalog_id,
        region_perils=req.region_perils,
        trigger_type=req.trigger_type,
        trigger_bn=req.trigger_bn,
        exhaustion_bn=req.exhaustion_bn,
        limit_m=round(req.limit_m, 4),
        premium_m=round(prem_m, 4),
        rol=round(req.rol, 4),
        direction=req.direction,
        currency=req.currency,
        compute_ms=compute_ms,
        attach_prob_pct=round(attach_prob, 3),
        exhaust_prob_pct=round(exhaust_prob, 3),
        expected_loss_m=round(el_m, 4),
        sd_m=round(sd_m, 4),
        elr_pct=round(elr_pct, 2),
        indemnity_index_correlation=round(corr, 4),
        gross_portfolio_tvar_250_m=round(gross_tvar_250, 4),
        net_portfolio_tvar_250_m=round(net_tvar_250, 4),
        tvar_250_reduction_m=round(tvar_reduction, 4),
        hedge_effectiveness_pct=round(hedge_eff, 2),
        basis_risk_residual_m=round(basis_residual, 4),
        cost_per_dollar_tvar_saved=round(cost_per_tvar, 4) if cost_per_tvar is not None else None,
        manifest=manifest,
    )
