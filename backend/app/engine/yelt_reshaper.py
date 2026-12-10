"""Two-Way Seeded YELT Curve Reshaper & Experience/Pareto Uplift Calibrator.

1. `reshape_yelt_curve`: Deterministic, two-way frequency-injection / thinning + severity skewing
   for any Industry ($B) or Programme ($M) YELT Simulation Set. Preserves exact `event_id` and
   `region_peril_id` correlation structure while matching target OEP exceedance probabilities.
2. `calibrate_uplift_curve`: Computes piecewise `UpliftRule.severity_curve` points that skew a
   programme's Adjusted View YELT for a peril to match a fitted Pareto/GPD or Burn return-period
   curve (blended by `blend_weight_pct`), so correlated portfolio rollups, Euler Co-TVaR, and
   the Portfolio Optimizer reflect the underwriter's experience view natively.
"""

from __future__ import annotations

from typing import Any
import uuid

import numpy as np
from pydantic import Field

from app.engine.sim_generator import REGION_PERILS, RP_TO_ID, YeltTable
from app.models.common import CamelModel
from app.models.domain import CurvePoint
from app.services.lineage import canonical_hash


RESHA_RPS: tuple[int, ...] = (2, 5, 10, 25, 50, 100, 250, 500)


class OepTargetPoint(CamelModel):
    return_period: float = Field(gt=1.0, le=10000.0)
    target_loss: float = Field(ge=0.0)


class ReshapeCurveRow(CamelModel):
    return_period: int
    before_oep: float
    after_oep: float
    before_aep: float
    after_aep: float


class YeltReshapeRequest(CamelModel):
    sim_set_id: str
    region_peril_key: str = "ALL"
    severity_factor: float = Field(default=1.0, ge=0.1, le=10.0)
    frequency_factor: float = Field(default=1.0, ge=0.1, le=5.0)
    oep_targets: list[OepTargetPoint] = Field(default_factory=list)
    seed: int = Field(default=2027, ge=0, le=2_147_483_647)
    save_as_name: str | None = None


class YeltReshapeResponse(CamelModel):
    sim_set_id: str
    region_peril_key: str
    is_industry_catalog: bool = False
    unit_label: str = "$M"
    before_aal: float
    after_aal: float
    before_events: int
    after_events: int
    curve: list[ReshapeCurveRow] = Field(default_factory=list)
    saved_sim_set_id: str | None = None
    saved_name: str | None = None
    notes: list[str] = Field(default_factory=list)


class CalibrateUpliftRequest(CamelModel):
    programme_id: str
    peril: str
    target_rp_curve: list[OepTargetPoint] = Field(default_factory=list)
    blend_weight_pct: float = Field(default=50.0, ge=0.0, le=100.0)
    apply_to_uplift_set: bool = False
    reset_to_unadjusted: bool = False


class CalibrateEpRow(CamelModel):
    return_period: int
    unadjusted_oep: float
    current_adjusted_oep: float
    proposed_adjusted_oep: float
    target_oep: float | None = None
    unadjusted_aep: float
    current_adjusted_aep: float
    proposed_adjusted_aep: float


class CalibrateUpliftResponse(CamelModel):
    programme_id: str
    peril: str
    matched_region_perils: list[str] = Field(default_factory=list)
    blend_weight_pct: float
    curve_points: list[CurvePoint] = Field(default_factory=list)
    ep_preview: list[CalibrateEpRow] = Field(default_factory=list)
    unadjusted_aal: float = 0.0
    current_adjusted_aal: float = 0.0
    proposed_adjusted_aal: float = 0.0
    applied: bool = False
    note: str = ""


def _matching_rp_ids(region_peril_key: str) -> set[int] | None:
    key = (region_peril_key or "ALL").strip().upper()
    if not key or key == "ALL":
        return None
    if key in RP_TO_ID:
        return {int(RP_TO_ID[key])}
    # Peril-only match (e.g. "WS", "EQ", "WF") or region prefix (e.g. "US-CA")
    matched = {
        idx
        for idx, rp in enumerate(REGION_PERILS)
        if rp.upper() == key or rp.upper().endswith(f"-{key}") or rp.upper().startswith(f"{key}-")
    }
    return matched


def _oep_aep_by_trial(trial_ids: np.ndarray, losses: np.ndarray, num_trials: int) -> tuple[np.ndarray, np.ndarray]:
    oep = np.zeros(num_trials, dtype=np.float64)
    aep = np.zeros(num_trials, dtype=np.float64)
    if trial_ids.size == 0:
        return oep, aep
    t_idx = trial_ids.astype(np.int64) - 1
    valid = (t_idx >= 0) & (t_idx < num_trials)
    t_idx = t_idx[valid]
    l_v = losses[valid]
    np.maximum.at(oep, t_idx, l_v)
    np.add.at(aep, t_idx, l_v)
    return oep, aep


def _rp_value(vec: np.ndarray, rp: float) -> float:
    n = vec.size
    if n == 0:
        return 0.0
    k = max(1, min(n, int(round(n / float(rp)))))
    part = np.partition(vec, n - k)
    return float(part[n - k])


def reshape_yelt_curve(
    yelt: YeltTable,
    req: YeltReshapeRequest,
    *,
    is_industry: bool = False,
) -> tuple[YeltTable, YeltReshapeResponse]:
    """Deterministically skew/reshape a YELT by severity, frequency, and/or two-way OEP targets."""
    rng = np.random.default_rng(int(req.seed))
    n_trials = max(1, int(yelt.num_trials))
    rp_filter = _matching_rp_ids(req.region_peril_key)

    t_ids = np.asarray(yelt.trial_ids, dtype=np.uint32).copy()
    e_ids = np.asarray(yelt.event_ids, dtype=np.uint64).copy()
    days = np.asarray(yelt.day_of_year, dtype=np.uint16).copy()
    rp_ids = np.asarray(yelt.rp_ids, dtype=np.int32).copy()
    losses = np.asarray(yelt.losses, dtype=np.float64).copy()

    def _mask(r_arr: np.ndarray) -> np.ndarray:
        if rp_filter is None:
            return np.ones(r_arr.shape[0], dtype=bool)
        return np.isin(r_arr, list(rp_filter))

    before_mask = _mask(rp_ids)
    before_oep_vec, before_aep_vec = _oep_aep_by_trial(t_ids[before_mask], losses[before_mask], n_trials)
    before_aal = float(np.sum(losses[before_mask])) / float(n_trials)
    before_events = int(np.sum(before_mask))

    notes: list[str] = []

    # 1. Severity scaling on matching region-peril events
    if abs(req.severity_factor - 1.0) > 1e-6:
        m = _mask(rp_ids)
        losses[m] *= float(req.severity_factor)
        notes.append(f"Applied {req.severity_factor:.2f}× severity multiplier to {req.region_peril_key}.")

    # 2. Frequency scaling on matching region-peril events
    if abs(req.frequency_factor - 1.0) > 1e-6:
        m_idx = np.flatnonzero(_mask(rp_ids))
        if m_idx.size > 0:
            if req.frequency_factor > 1.0:
                n_add = int(round((req.frequency_factor - 1.0) * m_idx.size))
                if n_add > 0:
                    chosen = rng.choice(m_idx, size=n_add, replace=True)
                    new_trials = rng.integers(1, n_trials + 1, size=n_add, dtype=np.uint32)
                    t_ids = np.concatenate([t_ids, new_trials])
                    e_ids = np.concatenate([e_ids, e_ids[chosen]])
                    days = np.concatenate([days, days[chosen]])
                    rp_ids = np.concatenate([rp_ids, rp_ids[chosen]])
                    losses = np.concatenate([losses, losses[chosen]])
                    notes.append(f"Injected {n_add:,} cloned events ({req.frequency_factor:.2f}× frequency).")
            else:
                keep_prob = float(req.frequency_factor)
                keep_mask = np.ones(losses.shape[0], dtype=bool)
                drop_draw = rng.random(m_idx.size) > keep_prob
                keep_mask[m_idx[drop_draw]] = False
                n_drop = int(np.sum(drop_draw))
                t_ids, e_ids, days, rp_ids, losses = (
                    t_ids[keep_mask],
                    e_ids[keep_mask],
                    days[keep_mask],
                    rp_ids[keep_mask],
                    losses[keep_mask],
                )
                notes.append(f"Thinned {n_drop:,} events ({req.frequency_factor:.2f}× frequency).")

    # 3. Two-way top-down OEP curve-shaping (handles both frequency injection AND thinning)
    if req.oep_targets:
        ordered = sorted(req.oep_targets, key=lambda p: p.target_loss, reverse=True)
        window_high = float("inf")
        for pt in ordered:
            window_low = float(pt.target_loss)
            target_prob = 1.0 / float(pt.return_period)
            m = _mask(rp_ids)
            cur_oep, _ = _oep_aep_by_trial(t_ids[m], losses[m], n_trials)
            cur_count = int(np.sum(cur_oep > window_low))
            target_count = int(round(target_prob * n_trials))
            delta = target_count - cur_count

            if delta > 0:
                # Inject real in-band events into quiet years (OEP < window_low)
                band_idx = np.flatnonzero(m & (losses > window_low) & (losses <= window_high))
                if band_idx.size == 0:
                    # Fallback: allow events >= window_low if upper band was sparse
                    band_idx = np.flatnonzero(m & (losses > window_low))
                quiet_years = np.flatnonzero(cur_oep <= window_low) + 1  # 1-based trial_ids
                if band_idx.size > 0 and quiet_years.size > 0:
                    n_inj = min(delta, int(quiet_years.size))
                    picked_years = rng.choice(quiet_years, size=n_inj, replace=False).astype(np.uint32)
                    picked_ev = rng.choice(band_idx, size=n_inj, replace=(n_inj > band_idx.size))
                    t_ids = np.concatenate([t_ids, picked_years])
                    e_ids = np.concatenate([e_ids, e_ids[picked_ev]])
                    days = np.concatenate([days, days[picked_ev]])
                    rp_ids = np.concatenate([rp_ids, rp_ids[picked_ev]])
                    losses = np.concatenate([losses, losses[picked_ev]])
                    notes.append(
                        f"1-in-{pt.return_period:g}yr ({window_low:g}): injected {n_inj:,} in-band events."
                    )
            elif delta < 0:
                # Thin excess in-band events from years whose OEP sits in (window_low, window_high]
                n_thin = -delta
                cand_years = np.flatnonzero((cur_oep > window_low) & (cur_oep <= window_high)) + 1
                if cand_years.size > 0:
                    n_rm_yrs = min(n_thin, int(cand_years.size))
                    rm_years = set(rng.choice(cand_years, size=n_rm_yrs, replace=False).tolist())
                    keep_mask = ~(
                        m & (losses > window_low) & (losses <= window_high) & np.isin(t_ids, list(rm_years))
                    )
                    t_ids, e_ids, days, rp_ids, losses = (
                        t_ids[keep_mask],
                        e_ids[keep_mask],
                        days[keep_mask],
                        rp_ids[keep_mask],
                        losses[keep_mask],
                    )
                    notes.append(
                        f"1-in-{pt.return_period:g}yr ({window_low:g}): thinned {n_rm_yrs:,} excess exceedance years."
                    )
            window_high = window_low

    # Sort by (trial_id, day_of_year, event_id) for canonical Rust kernel ordering
    order = np.lexsort((e_ids, days, t_ids))
    t_ids = np.ascontiguousarray(t_ids[order], dtype=np.uint32)
    e_ids = np.ascontiguousarray(e_ids[order], dtype=np.uint64)
    days = np.ascontiguousarray(days[order], dtype=np.uint16)
    rp_ids = np.ascontiguousarray(rp_ids[order], dtype=np.int32)
    losses = np.ascontiguousarray(losses[order], dtype=np.float64)

    after_mask = _mask(rp_ids)
    after_oep_vec, after_aep_vec = _oep_aep_by_trial(t_ids[after_mask], losses[after_mask], n_trials)
    after_aal = float(np.sum(losses[after_mask])) / float(n_trials)
    after_events = int(np.sum(after_mask))

    curve_rows = [
        ReshapeCurveRow(
            return_period=rp,
            before_oep=round(_rp_value(before_oep_vec, rp), 3),
            after_oep=round(_rp_value(after_oep_vec, rp), 3),
            before_aep=round(_rp_value(before_aep_vec, rp), 3),
            after_aep=round(_rp_value(after_aep_vec, rp), 3),
        )
        for rp in RESHA_RPS
    ]

    new_id = f"sim-reshaped-{uuid.uuid4().hex[:8]}"
    new_name = (req.save_as_name or f"{yelt.name} (Reshaped {req.region_peril_key})").strip()
    new_hash = canonical_hash(
        {
            "parent": yelt.content_hash,
            "rp": req.region_peril_key,
            "sev": req.severity_factor,
            "freq": req.frequency_factor,
            "targets": [p.model_dump() for p in req.oep_targets],
            "seed": req.seed,
            "after_events": after_events,
            "after_aal": round(after_aal, 4),
        }
    )

    new_table = YeltTable(
        sim_set_id=new_id,
        name=new_name,
        event_catalog_id=yelt.event_catalog_id,
        num_trials=n_trials,
        currency=yelt.currency,
        trial_ids=t_ids,
        event_ids=e_ids,
        day_of_year=days,
        rp_ids=rp_ids,
        losses=losses,
        content_hash=new_hash,
    )

    resp = YeltReshapeResponse(
        sim_set_id=req.sim_set_id,
        region_peril_key=req.region_peril_key,
        is_industry_catalog=is_industry,
        unit_label="$B" if is_industry else "$M",
        before_aal=round(before_aal, 4),
        after_aal=round(after_aal, 4),
        before_events=before_events,
        after_events=after_events,
        curve=curve_rows,
        notes=notes,
    )
    return new_table, resp


def _interpolate_curve_vec(losses: np.ndarray, pts: list[CurvePoint]) -> np.ndarray:
    if not pts or losses.size == 0:
        return np.ones_like(losses, dtype=np.float64)
    xs = np.array([float(p.loss_threshold) for p in pts], dtype=np.float64)
    ys = np.array([float(p.factor) for p in pts], dtype=np.float64)
    return np.interp(losses, xs, ys)


def _apply_rules_preview(losses: np.ndarray, rp_ids: np.ndarray, rules: list[Any]) -> np.ndarray:
    out = losses.astype(np.float64).copy()
    for r in rules:
        key = str(getattr(r, "region_peril_key", "ALL") or "ALL").upper()
        if key == "ALL":
            mask = out > 0
        else:
            rp_set = _matching_rp_ids(key)
            mask = (out > 0) & np.isin(rp_ids, list(rp_set or set()))
        if not np.any(mask):
            continue
        flat = float(getattr(r, "flat_severity_factor", 1.0) or 1.0)
        add = float(getattr(r, "additive_load", 0.0) or 0.0)
        c_pts = list(getattr(r, "curve_points", None) or [])
        cf = _interpolate_curve_vec(out[mask], c_pts)
        out[mask] = np.maximum(0.0, out[mask] * flat * cf + add)
    return out


def calibrate_uplift_curve(
    yelt: YeltTable,
    peril: str,
    target_rp_curve: list[OepTargetPoint],
    blend_weight_pct: float,
    *,
    current_rules: list[Any] | None = None,
    reset_to_unadjusted: bool = False,
) -> tuple[list[str], list[CurvePoint], list[CalibrateEpRow], float, float, float]:
    """Compute piecewise severity CurvePoint[] + full before/current/proposed EP preview."""
    rp_filter = _matching_rp_ids(peril)
    if rp_filter is None:
        matched_rps = list(REGION_PERILS)
        mask = np.ones(yelt.losses.shape[0], dtype=bool)
    else:
        matched_rps = [REGION_PERILS[i] for i in sorted(rp_filter) if 0 <= i < len(REGION_PERILS)]
        mask = np.isin(yelt.rp_ids, list(rp_filter))

    n_trials = max(1, int(yelt.num_trials))
    t_sub = yelt.trial_ids[mask]
    rp_sub = yelt.rp_ids[mask]
    l_unadj = np.asarray(yelt.losses[mask], dtype=np.float64)

    unadj_oep_vec, unadj_aep_vec = _oep_aep_by_trial(t_sub, l_unadj, n_trials)
    unadj_aal = float(np.sum(l_unadj)) / float(n_trials)

    l_cur = _apply_rules_preview(l_unadj, rp_sub, list(current_rules or []))
    cur_oep_vec, cur_aep_vec = _oep_aep_by_trial(t_sub, l_cur, n_trials)
    cur_aal = float(np.sum(l_cur)) / float(n_trials)

    w = max(0.0, min(1.0, float(blend_weight_pct) / 100.0))
    target_by_rp = {int(round(p.return_period)): float(p.target_loss) for p in target_rp_curve}

    dedup: list[CurvePoint] = []
    if not reset_to_unadjusted:
        raw_pts: list[tuple[float, float]] = []
        for pt in sorted(target_rp_curve, key=lambda p: p.return_period):
            model_val = _rp_value(unadj_oep_vec, pt.return_period)
            if model_val <= 1e-4:
                continue
            target_val = (1.0 - w) * model_val + w * float(pt.target_loss)
            factor = max(0.2, min(5.0, target_val / model_val))
            raw_pts.append((round(model_val, 3), round(factor, 4)))

        seen_thr: set[float] = set()
        for thr, fac in sorted(raw_pts, key=lambda x: x[0]):
            if thr not in seen_thr:
                seen_thr.add(thr)
                dedup.append(CurvePoint(loss_threshold=thr, factor=fac))

    if reset_to_unadjusted or not dedup:
        l_prop = l_unadj.copy()
    else:
        cf = _interpolate_curve_vec(l_unadj, dedup)
        l_prop = np.maximum(0.0, l_unadj * cf)
    prop_oep_vec, prop_aep_vec = _oep_aep_by_trial(t_sub, l_prop, n_trials)
    prop_aal = float(np.sum(l_prop)) / float(n_trials)

    ep_rows = [
        CalibrateEpRow(
            return_period=rp,
            unadjusted_oep=round(_rp_value(unadj_oep_vec, rp), 3),
            current_adjusted_oep=round(_rp_value(cur_oep_vec, rp), 3),
            proposed_adjusted_oep=round(_rp_value(prop_oep_vec, rp), 3),
            target_oep=round(target_by_rp[rp], 3) if rp in target_by_rp else None,
            unadjusted_aep=round(_rp_value(unadj_aep_vec, rp), 3),
            current_adjusted_aep=round(_rp_value(cur_aep_vec, rp), 3),
            proposed_adjusted_aep=round(_rp_value(prop_aep_vec, rp), 3),
        )
        for rp in RESHA_RPS
    ]
    return matched_rps, dedup, ep_rows, round(unadj_aal, 4), round(cur_aal, 4), round(prop_aal, 4)
