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

from dataclasses import dataclass
from typing import Any, Literal
import uuid

import numpy as np
import roaring_lion_engine as rle
from pydantic import Field

from app.engine.occurrences import OccurrenceIndex, build_occurrence_index, occurrence_index
from app.engine.sim_generator import REGION_PERILS, YeltTable, rp_keys_for
from app.engine.uplift_frequency import frequency_keep_mask, thin_losses_for_rules
from app.models.common import CamelModel
from app.models.domain import CurvePoint, GraphSpec, UpliftRule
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


FrequencyMode = Literal["POISSON", "NEGATIVE_BINOMIAL", "YEAR_BLOCK"]


class YeltReshapeRequest(CamelModel):
    sim_set_id: str
    region_peril_key: str = "ALL"
    severity_factor: float = Field(default=1.0, ge=0.1, le=10.0)
    frequency_factor: float = Field(default=1.0, ge=0.1, le=5.0)
    frequency_mode: FrequencyMode = "POISSON"
    clustering_dispersion: float = Field(default=2.5, ge=1.0, le=20.0)
    oep_targets: list[OepTargetPoint] = Field(default_factory=list)
    aep_targets: list[OepTargetPoint] = Field(default_factory=list)
    seed: int = Field(default=2027, ge=0, le=2_147_483_647)
    save_as_name: str | None = None


class ProgrammeYeltReshapeRequest(CamelModel):
    region_peril_key: str = "ALL"
    severity_factor: float = Field(default=1.0, ge=0.1, le=10.0)
    frequency_factor: float = Field(default=1.0, ge=0.1, le=5.0)
    frequency_mode: FrequencyMode = "POISSON"
    clustering_dispersion: float = Field(default=2.5, ge=1.0, le=20.0)
    oep_targets: list[OepTargetPoint] = Field(default_factory=list)
    aep_targets: list[OepTargetPoint] = Field(default_factory=list)
    seed: int = Field(default=2027, ge=0, le=2_147_483_647)
    apply_to_programme: bool = False


class YeltReshapeResponse(CamelModel):
    sim_set_id: str
    region_peril_key: str
    is_industry_catalog: bool = False
    unit_label: str = "$M"
    frequency_mode: str = "POISSON"
    before_aal: float
    after_aal: float
    before_events: int
    after_events: int
    before_multi_event_yr_pct: float = 0.0
    after_multi_event_yr_pct: float = 0.0
    before_aep_oep_10yr: float = 1.0
    after_aep_oep_10yr: float = 1.0
    curve: list[ReshapeCurveRow] = Field(default_factory=list)
    saved_sim_set_id: str | None = None
    saved_name: str | None = None
    notes: list[str] = Field(default_factory=list)


class LayerElTarget(CamelModel):
    """One occurrence layer the layer-EL fit should match, in $M."""

    attachment: float = Field(ge=0.0)
    limit: float = Field(gt=0.0)
    reinstatements: float | None = None
    target_el: float = Field(ge=0.0)


class CalibrateUpliftRequest(CamelModel):
    programme_id: str
    peril: str
    target_rp_curve: list[OepTargetPoint] = Field(default_factory=list)
    blend_weight_pct: float = Field(default=50.0, ge=0.0, le=100.0)
    apply_to_uplift_set: bool = False
    reset_to_unadjusted: bool = False
    # None: derive from the saved structure filter. A list, including empty, is explicit.
    region_peril_keys: list[str] | None = None
    calibration_mode: Literal["OEP", "LAYER_EL"] = "OEP"
    calibration_source: Literal["PARETO", "MANUAL"] = "MANUAL"
    layers: list[LayerElTarget] = Field(default_factory=list)
    annual_frequency_lambda: float | None = Field(default=None, ge=0.0)
    threshold_m: float | None = Field(default=None, ge=0.0)
    model_vendor: str | None = None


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
    frequency_factor: float | None = None
    calibration_mode: Literal["OEP", "LAYER_EL"] = "OEP"


def _matching_rp_ids(
    region_peril_key: str,
    rp_keys: list[str] | tuple[str, ...] | None = None,
) -> set[int] | None:
    """Resolve `region_peril_key` strictly against the YELT's own `rp_keys` table."""
    key = (region_peril_key or "ALL").strip().upper()
    if not key or key == "ALL":
        return None
    keys = list(rp_keys) if rp_keys is not None else list(REGION_PERILS)
    exact = {idx for idx, rp in enumerate(keys) if str(rp).strip().upper() == key}
    if exact:
        return exact
    # Peril-only match (e.g. "WS", "EQ", "WF") or region prefix (e.g. "US-CA")
    matched = {
        idx
        for idx, rp in enumerate(keys)
        if str(rp).strip().upper().endswith(f"-{key}")
        or str(rp).strip().upper().startswith(f"{key}-")
    }
    return matched


def _oep_aep_by_trial(
    trial_ids: np.ndarray,
    losses: np.ndarray,
    num_trials: int,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Largest occurrence and annual total per trial.

    Rows sharing `(trial_id, event_id, day_of_year)` are one occurrence. The grouping comes
    from `app.engine.occurrences`: a sorted table is grouped in one pass, and the same table
    asked for again reuses the grouping.
    """
    oep = np.zeros(num_trials, dtype=np.float64)
    aep = np.zeros(num_trials, dtype=np.float64)
    if trial_ids.size == 0:
        return oep, aep
    t_idx = trial_ids.astype(np.int64) - 1
    valid = (t_idx >= 0) & (t_idx < num_trials)
    grouped = event_ids is not None and event_ids.size == trial_ids.size
    if day_of_year is not None and day_of_year.size != trial_ids.size:
        day_of_year = None
    if bool(valid.all()):
        # Keep the caller's arrays so a repeat call on the same table reuses its grouping.
        t_v, l_v, ev_v, day_v = trial_ids, losses, (event_ids if grouped else None), day_of_year
    else:
        t_idx = t_idx[valid]
        t_v = trial_ids[valid]
        l_v = losses[valid]
        ev_v = event_ids[valid] if grouped else None
        day_v = day_of_year[valid] if day_of_year is not None else None
    np.add.at(aep, t_idx, l_v)
    if ev_v is not None and t_idx.size > 1:
        return occurrence_index(t_v, ev_v, day_v).max_by_trial(l_v, num_trials), aep
    np.maximum.at(oep, t_idx, l_v)
    return oep, aep


def _rp_value(vec: np.ndarray, rp: float) -> float:
    n = vec.size
    if n == 0:
        return 0.0
    k = max(1, min(n, int(round(n / float(rp)))))
    part = np.partition(vec, n - k)
    return float(part[n - k])


def _multi_event_yr_pct(
    trial_ids: np.ndarray,
    num_trials: int,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> float:
    if trial_ids.size == 0 or num_trials <= 0:
        return 0.0
    t_idx = trial_ids.astype(np.int64) - 1
    valid = (t_idx >= 0) & (t_idx < num_trials)
    if not np.any(valid):
        return 0.0
    t_v = t_idx[valid]
    if event_ids is not None and event_ids.size == trial_ids.size and t_v.size > 1:
        day_v = day_of_year[valid] if day_of_year is not None and day_of_year.size == trial_ids.size else None
        # One count per occurrence (trial, event id, day), not per row.
        t_v = build_occurrence_index(trial_ids[valid], event_ids[valid], day_v).occ_trial
    counts = np.bincount(t_v, minlength=num_trials)
    return float(np.sum(counts >= 2)) / float(num_trials) * 100.0


def _summary_stats_for_reshape(
    trial_ids: np.ndarray,
    losses: np.ndarray,
    num_trials: int,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
) -> tuple[float, float, dict[int, tuple[float, float]]]:
    """Compute `(aal, multi_event_yr_pct, {rp: (oep, aep)})` via Rust Rayon when available."""
    rps_f = [float(rp) for rp in RESHA_RPS]
    if hasattr(rle, "oep_aep_and_rps_rust"):
        ev_arg = (
            np.ascontiguousarray(event_ids, dtype=np.uint64)
            if event_ids is not None and len(event_ids) == len(trial_ids)
            else None
        )
        # Occurrence key is (trial, event id, day); the day only counts with event ids.
        day_arg = (
            np.ascontiguousarray(day_of_year, dtype=np.uint16)
            if ev_arg is not None and day_of_year is not None and len(day_of_year) == len(trial_ids)
            else None
        )
        aal, multi_pct, rp_rows = rle.oep_aep_and_rps_rust(
            np.ascontiguousarray(trial_ids, dtype=np.uint32),
            np.ascontiguousarray(losses, dtype=np.float64),
            int(num_trials),
            rps_f,
            ev_arg,
            day_arg,
        )
        rp_map = {int(round(rp)): (float(oep_v), float(aep_v)) for rp, oep_v, aep_v in rp_rows}
        return float(aal), float(multi_pct), rp_map
    oep_v, aep_v = _oep_aep_by_trial(trial_ids, losses, num_trials, event_ids=event_ids, day_of_year=day_of_year)
    aal_v = float(np.sum(losses)) / float(max(1, num_trials))
    multi_v = _multi_event_yr_pct(trial_ids, num_trials, event_ids=event_ids, day_of_year=day_of_year)
    rp_map = {rp: (_rp_value(oep_v, rp), _rp_value(aep_v, rp)) for rp in RESHA_RPS}
    return aal_v, multi_v, rp_map


def _occurrence_groups(
    t_ids: np.ndarray,
    e_ids: np.ndarray,
    days: np.ndarray,
    rows: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Group the given rows into occurrences: rows that share (trial, event, day).

    Returns ``(rows_in_group_order, group_starts, group_counts)``. Loaders keep a table
    sorted by (trial, day, event), so the rows of one occurrence already sit together
    and no sort is needed; an unsorted table is sorted here.
    """
    if rows.size == 0:
        empty = np.zeros(0, dtype=np.int64)
        return rows.astype(np.int64), empty, empty
    t = t_ids[rows]
    e = e_ids[rows]
    d = days[rows]
    in_order = bool(
        np.all(
            (t[1:] > t[:-1])
            | ((t[1:] == t[:-1]) & ((d[1:] > d[:-1]) | ((d[1:] == d[:-1]) & (e[1:] >= e[:-1]))))
        )
    )
    ordered = rows.astype(np.int64)
    if not in_order:
        order = np.lexsort((e, d, t))
        ordered = ordered[order]
        t, e, d = t[order], e[order], d[order]
    is_new = np.empty(ordered.size, dtype=bool)
    is_new[0] = True
    is_new[1:] = (t[1:] != t[:-1]) | (e[1:] != e[:-1]) | (d[1:] != d[:-1])
    starts = np.flatnonzero(is_new).astype(np.int64)
    counts = np.diff(np.append(starts, ordered.size)).astype(np.int64)
    return ordered, starts, counts


def _occurrence_tag(t: np.ndarray, e: np.ndarray, d: np.ndarray) -> np.ndarray:
    """One 64-bit tag per (trial, event, day). Equal occurrences always get equal tags.

    Two different occurrences can share a tag by chance; the caller only uses a tag to
    ask "might this year already hold this event on this day", and redraws when it might.
    """
    year_day = (t.astype(np.uint64) << np.uint64(16)) | d.astype(np.uint64)
    return (e.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)) ^ (year_day * np.uint64(0xC2B2AE3D27D4EB4F))


def _place_clones(
    new_trials: np.ndarray,
    clone_events: np.ndarray,
    clone_days: np.ndarray,
    t_ids: np.ndarray,
    e_ids: np.ndarray,
    days: np.ndarray,
    draw_years,
) -> tuple[np.ndarray, np.ndarray]:
    """Years and days for cloned occurrences, so that no clone lands on an occurrence that is already there.

    A clone that fell into a year which already holds the same event on the same day
    would be read as one bigger event, not as one more event. Such a clone gets a new
    year from ``draw_years``. If a free year cannot be found (very few years), the clone
    moves to the next free day, which makes it a separate occurrence by definition.
    """
    new_trials = new_trials.copy()
    new_days = clone_days.astype(np.uint16).copy()
    n_clones = int(new_trials.size)
    taken = np.sort(_occurrence_tag(t_ids, e_ids, days))
    last = max(int(taken.size) - 1, 0)
    tags = _occurrence_tag(new_trials, clone_events, new_days)
    settled = np.zeros(n_clones, dtype=bool)
    pending = np.arange(n_clones)
    for _ in range(40):
        p_tags = tags[pending]
        if taken.size:
            clash = taken[np.minimum(np.searchsorted(taken, p_tags), last)] == p_tags
        else:
            clash = np.zeros(pending.size, dtype=bool)
        if settled.any():
            clash |= np.isin(p_tags, tags[settled])
        # Among the clones still looking for a year, the first to claim a slot keeps it.
        _, first_pos = np.unique(p_tags, return_index=True)
        repeat = np.ones(pending.size, dtype=bool)
        repeat[first_pos] = False
        clash |= repeat
        settled[pending[~clash]] = True
        pending = pending[clash]
        if pending.size == 0:
            return new_trials, new_days
        new_trials[pending] = draw_years(int(pending.size))
        tags[pending] = _occurrence_tag(new_trials[pending], clone_events[pending], new_days[pending])
    # Not enough free years. Check exactly and move what still collides to a free day.
    used = set(zip(t_ids.tolist(), e_ids.tolist(), days.tolist()))
    used.update(
        zip(new_trials[settled].tolist(), clone_events[settled].tolist(), new_days[settled].tolist())
    )
    for pos in pending.tolist():
        key = (int(new_trials[pos]), int(clone_events[pos]), int(new_days[pos]))
        tries = 0
        while key in used and tries < 365:
            key = (key[0], key[1], key[2] % 365 + 1)
            tries += 1
        used.add(key)
        new_days[pos] = key[2]
    return new_trials, new_days


def reshape_yelt_curve(
    yelt: YeltTable,
    req: YeltReshapeRequest,
    *,
    is_industry: bool = False,
) -> tuple[YeltTable, YeltReshapeResponse]:
    """Deterministically skew/reshape a YELT by severity, frequency (Poisson / NegBin / Year-Block), and two-way OEP/AEP targets."""
    rng = np.random.default_rng(int(req.seed))
    n_trials = max(1, int(yelt.num_trials))
    yelt_keys = rp_keys_for(yelt)
    rp_filter = _matching_rp_ids(req.region_peril_key, rp_keys=yelt_keys)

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
    before_aal, before_multi_pct, before_rp_map = _summary_stats_for_reshape(
        t_ids[before_mask],
        losses[before_mask],
        n_trials,
        event_ids=e_ids[before_mask],
        day_of_year=days[before_mask],
    )
    before_events = int(np.sum(before_mask))
    before_oep_10, before_aep_10 = before_rp_map.get(10, (0.0, 0.0))
    before_aep_oep_10 = (before_aep_10 / before_oep_10) if before_oep_10 > 1e-9 else 1.0

    notes: list[str] = []

    # 1. Severity scaling on matching region-peril events
    if abs(req.severity_factor - 1.0) > 1e-6:
        m = _mask(rp_ids)
        losses[m] *= float(req.severity_factor)
        notes.append(f"Applied {req.severity_factor:.2f}× severity multiplier to {req.region_peril_key}.")

    # 2. Frequency scaling on matching region-peril events
    #    - POISSON: independent uniform trial injection / event-level thinning.
    #      POISSON and NEGATIVE_BINOMIAL act on whole occurrences (see below).
    #    - NEGATIVE_BINOMIAL: Gamma-Poisson clustered injection (overdispersed active burst years)
    #    - YEAR_BLOCK: clones/drops entire active season blocks, preserving intra-year clustering & correlation
    freq_mode = req.frequency_mode or "POISSON"
    if abs(req.frequency_factor - 1.0) > 1e-6:
        m_idx = np.flatnonzero(_mask(rp_ids))
        if m_idx.size > 0:
            if freq_mode == "YEAR_BLOCK":
                m_trials = t_ids[m_idx]
                sort_t = np.argsort(m_trials, kind="mergesort")
                sorted_idx = m_idx[sort_t]
                sorted_trials = m_trials[sort_t]
                active_trials, starts, counts = np.unique(sorted_trials, return_index=True, return_counts=True)
                if req.frequency_factor > 1.0 and active_trials.size > 0:
                    extra_blocks = int(round((req.frequency_factor - 1.0) * active_trials.size))
                    if extra_blocks > 0:
                        active_flag = np.zeros(n_trials, dtype=bool)
                        active_flag[active_trials.astype(np.int64) - 1] = True
                        quiet_trials = (np.flatnonzero(~active_flag) + 1).astype(np.uint32)
                        n_fill = min(extra_blocks, int(quiet_trials.size))
                        dest_parts: list[np.ndarray] = []
                        if n_fill > 0:
                            dest_parts.append(rng.choice(quiet_trials, size=n_fill, replace=False).astype(np.uint32))
                        rem = extra_blocks - n_fill
                        if rem > 0:
                            dest_parts.append(rng.integers(1, n_trials + 1, size=rem, dtype=np.uint32))
                        dest_trials = np.concatenate(dest_parts)
                        donor_pos = rng.integers(0, active_trials.size, size=dest_trials.size)
                        add_t_list: list[np.ndarray] = []
                        add_idx_list: list[np.ndarray] = []
                        for dt, dp in zip(dest_trials, donor_pos):
                            st = int(starts[dp])
                            cnt = int(counts[dp])
                            block = sorted_idx[st : st + cnt]
                            add_idx_list.append(block)
                            add_t_list.append(np.full(cnt, dt, dtype=np.uint32))
                        if add_idx_list:
                            chosen = np.concatenate(add_idx_list)
                            new_trials = np.concatenate(add_t_list)
                            t_ids = np.concatenate([t_ids, new_trials])
                            e_ids = np.concatenate([e_ids, e_ids[chosen]])
                            days = np.concatenate([days, days[chosen]])
                            rp_ids = np.concatenate([rp_ids, rp_ids[chosen]])
                            losses = np.concatenate([losses, losses[chosen]])
                            notes.append(
                                f"Year-Block Resampling ({req.frequency_factor:.2f}×): cloned {extra_blocks:,} active seasons ({chosen.size:,} events), preserving intra-year correlation."
                            )
                elif req.frequency_factor < 1.0 and active_trials.size > 0:
                    n_drop_yrs = int(round((1.0 - req.frequency_factor) * active_trials.size))
                    if n_drop_yrs > 0:
                        drop_yrs = rng.choice(active_trials, size=min(n_drop_yrs, int(active_trials.size)), replace=False)
                        keep_mask = ~(_mask(rp_ids) & np.isin(t_ids, drop_yrs))
                        n_drop = int(np.sum(~keep_mask))
                        t_ids, e_ids, days, rp_ids, losses = (
                            t_ids[keep_mask],
                            e_ids[keep_mask],
                            days[keep_mask],
                            rp_ids[keep_mask],
                            losses[keep_mask],
                        )
                        notes.append(
                            f"Year-Block Resampling ({req.frequency_factor:.2f}×): cleared {n_drop_yrs:,} active seasons ({n_drop:,} events)."
                        )
            elif req.frequency_factor > 1.0:
                # The unit is the occurrence: the matching rows that share
                # (trial, event, day). All of them are cloned together into one new
                # year and keep their day, so a multi-state event is never split.
                occ_rows, occ_starts, occ_counts = _occurrence_groups(t_ids, e_ids, days, m_idx)
                n_occ = int(occ_starts.size)
                n_add = int(round((req.frequency_factor - 1.0) * n_occ))
                if n_add > 0:
                    picked = rng.choice(n_occ, size=n_add, replace=True)
                    probs = None
                    if freq_mode == "NEGATIVE_BINOMIAL" and req.clustering_dispersion > 1.01:
                        mu_add = float(n_add) / float(n_trials)
                        # Exact Gamma-Poisson mixture: Var(N_add)/E[N_add] = 1 + mu_add / k = dispersion
                        gamma_k = max(0.02, min(100.0, mu_add / max(float(req.clustering_dispersion) - 1.0, 0.05)))
                        weights = rng.gamma(shape=gamma_k, scale=1.0, size=n_trials)
                        w_sum = float(np.sum(weights))
                        if w_sum > 0.0 and np.isfinite(w_sum):
                            probs = weights / w_sum
                        notes.append(
                            f"Clustered NegBin ({req.frequency_factor:.2f}×, D={req.clustering_dispersion:.1f}): injected {n_add:,} events into bursty active years."
                        )
                    else:
                        notes.append(f"Injected {n_add:,} cloned events ({req.frequency_factor:.2f}× Poisson frequency).")

                    def _draw_years(size: int) -> np.ndarray:
                        if probs is not None:
                            return (rng.choice(n_trials, size=size, replace=True, p=probs) + 1).astype(np.uint32)
                        return rng.integers(1, n_trials + 1, size=size, dtype=np.uint32)

                    first_row = occ_rows[occ_starts[picked]]
                    new_trials, new_days = _place_clones(
                        _draw_years(n_add), e_ids[first_row], days[first_row], t_ids, e_ids, days, _draw_years
                    )
                    cnt = occ_counts[picked]
                    within = np.arange(int(cnt.sum()), dtype=np.int64) - np.repeat(np.cumsum(cnt) - cnt, cnt)
                    chosen = occ_rows[np.repeat(occ_starts[picked], cnt) + within]
                    t_ids = np.concatenate([t_ids, np.repeat(new_trials, cnt)])
                    e_ids = np.concatenate([e_ids, e_ids[chosen]])
                    days = np.concatenate([days, np.repeat(new_days, cnt)])
                    rp_ids = np.concatenate([rp_ids, rp_ids[chosen]])
                    losses = np.concatenate([losses, losses[chosen]])
            else:
                # Drop whole occurrences: every matching row of a dropped occurrence
                # goes together. The number dropped is the target, not a per-row draw.
                occ_rows, occ_starts, occ_counts = _occurrence_groups(t_ids, e_ids, days, m_idx)
                n_occ = int(occ_starts.size)
                n_drop = min(n_occ, int(round((1.0 - float(req.frequency_factor)) * n_occ)))
                if n_drop > 0:
                    drop_flag = np.zeros(n_occ, dtype=bool)
                    drop_flag[rng.choice(n_occ, size=n_drop, replace=False)] = True
                    keep_mask = np.ones(losses.shape[0], dtype=bool)
                    keep_mask[occ_rows[np.repeat(drop_flag, occ_counts)]] = False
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
            cur_oep, _ = _oep_aep_by_trial(
                t_ids[m], losses[m], n_trials, event_ids=e_ids[m], day_of_year=days[m]
            )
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

    # 4. Two-way top-down AEP curve-shaping (built for Aggregate XL: boosts active years first so multi-event erosion drives AEP)
    if req.aep_targets:
        ordered_aep = sorted(req.aep_targets, key=lambda p: p.target_loss, reverse=True)
        aep_high = float("inf")
        for pt in ordered_aep:
            aep_low = float(pt.target_loss)
            target_prob = 1.0 / float(pt.return_period)
            m = _mask(rp_ids)
            m_idx = np.flatnonzero(m)
            if m_idx.size == 0:
                continue
            _, cur_aep = _oep_aep_by_trial(
                t_ids[m], losses[m], n_trials, event_ids=e_ids[m], day_of_year=days[m]
            )
            cur_count = int(np.sum(cur_aep > aep_low))
            target_count = int(round(target_prob * n_trials))
            delta = target_count - cur_count

            if delta > 0:
                # Prioritize already-active years below aep_low so adding a 2nd/3rd event crosses the AEP threshold naturally
                partial_yrs = (np.flatnonzero((cur_aep > 0.0) & (cur_aep <= aep_low)) + 1).astype(np.uint32)
                zero_yrs = (np.flatnonzero(cur_aep <= 0.0) + 1).astype(np.uint32)
                rng.shuffle(partial_yrs)
                rng.shuffle(zero_yrs)
                cand_yrs = np.concatenate([partial_yrs, zero_yrs])
                n_inj = min(delta, int(cand_yrs.size))
                if n_inj > 0:
                    picked_yrs = cand_yrs[:n_inj]
                    m_losses = losses[m_idx]
                    s_ord = np.argsort(m_losses)
                    s_idx = m_idx[s_ord]
                    s_vals = m_losses[s_ord]
                    n_pool = int(s_vals.size)
                    top_start = max(0, int(n_pool * 0.75))

                    inj_t: list[int] = []
                    inj_ev: list[int] = []
                    for yr in picked_yrs:
                        a0 = float(cur_aep[int(yr) - 1])
                        gap = max(1e-6, aep_low - a0)
                        upper = (aep_high - a0) if np.isfinite(aep_high) else float("inf")
                        lo_pos = int(np.searchsorted(s_vals, gap, side="right"))
                        hi_pos = int(np.searchsorted(s_vals, upper, side="right")) if np.isfinite(upper) else n_pool
                        if hi_pos > lo_pos:
                            pick = int(s_idx[rng.integers(lo_pos, hi_pos)])
                            inj_t.append(int(yr))
                            inj_ev.append(pick)
                        elif lo_pos < n_pool:
                            pick = int(s_idx[rng.integers(lo_pos, n_pool)])
                            inj_t.append(int(yr))
                            inj_ev.append(pick)
                        else:
                            # Single event is smaller than gap: stack top-quartile events until aggregate exceeds aep_low
                            acc = a0
                            for _ in range(4):
                                pick = int(s_idx[rng.integers(top_start, n_pool)])
                                inj_t.append(int(yr))
                                inj_ev.append(pick)
                                acc += float(losses[pick])
                                if acc > aep_low:
                                    break
                    if inj_ev:
                        ev_arr = np.asarray(inj_ev, dtype=np.int64)
                        t_arr = np.asarray(inj_t, dtype=np.uint32)
                        t_ids = np.concatenate([t_ids, t_arr])
                        e_ids = np.concatenate([e_ids, e_ids[ev_arr]])
                        days = np.concatenate([days, days[ev_arr]])
                        rp_ids = np.concatenate([rp_ids, rp_ids[ev_arr]])
                        losses = np.concatenate([losses, losses[ev_arr]])
                        notes.append(
                            f"AEP 1-in-{pt.return_period:g}yr ({aep_low:g}): boosted {n_inj:,} years (+{ev_arr.size:,} events)."
                        )
            elif delta < 0:
                n_thin = -delta
                cand_yrs = (np.flatnonzero((cur_aep > aep_low) & (cur_aep <= aep_high)) + 1).astype(np.uint32)
                if cand_yrs.size > 0:
                    n_rm_yrs = min(n_thin, int(cand_yrs.size))
                    rm_yrs = rng.choice(cand_yrs, size=n_rm_yrs, replace=False)
                    keep_mask = ~(m & np.isin(t_ids, rm_yrs))
                    t_ids, e_ids, days, rp_ids, losses = (
                        t_ids[keep_mask],
                        e_ids[keep_mask],
                        days[keep_mask],
                        rp_ids[keep_mask],
                        losses[keep_mask],
                    )
                    notes.append(
                        f"AEP 1-in-{pt.return_period:g}yr ({aep_low:g}): thinned {n_rm_yrs:,} excess aggregate years."
                    )
            aep_high = aep_low

    # Sort by (trial_id, day_of_year, event_id) for canonical Rust kernel ordering
    if hasattr(rle, "sort_yelt_parallel_rust"):
        t_ids, e_ids, days, rp_ids, losses, _ = rle.sort_yelt_parallel_rust(
            np.ascontiguousarray(t_ids, dtype=np.uint32),
            np.ascontiguousarray(e_ids, dtype=np.uint64),
            np.ascontiguousarray(days, dtype=np.uint16),
            np.ascontiguousarray(rp_ids, dtype=np.int32),
            np.ascontiguousarray(losses, dtype=np.float64),
            int(n_trials),
            None,
        )
    else:
        order = np.lexsort((e_ids, days, t_ids))
        t_ids = np.ascontiguousarray(t_ids[order], dtype=np.uint32)
        e_ids = np.ascontiguousarray(e_ids[order], dtype=np.uint64)
        days = np.ascontiguousarray(days[order], dtype=np.uint16)
        rp_ids = np.ascontiguousarray(rp_ids[order], dtype=np.int32)
        losses = np.ascontiguousarray(losses[order], dtype=np.float64)

    after_mask = _mask(rp_ids)
    after_aal, after_multi_pct, after_rp_map = _summary_stats_for_reshape(
        t_ids[after_mask],
        losses[after_mask],
        n_trials,
        event_ids=e_ids[after_mask],
        day_of_year=days[after_mask],
    )
    after_events = int(np.sum(after_mask))
    after_oep_10, after_aep_10 = after_rp_map.get(10, (0.0, 0.0))
    after_aep_oep_10 = (after_aep_10 / after_oep_10) if after_oep_10 > 1e-9 else 1.0

    curve_rows = [
        ReshapeCurveRow(
            return_period=rp,
            before_oep=round(before_rp_map[rp][0], 3),
            after_oep=round(after_rp_map[rp][0], 3),
            before_aep=round(before_rp_map[rp][1], 3),
            after_aep=round(after_rp_map[rp][1], 3),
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
            "freq_mode": freq_mode,
            "disp": req.clustering_dispersion,
            "oep_targets": [p.model_dump() for p in req.oep_targets],
            "aep_targets": [p.model_dump() for p in req.aep_targets],
            "seed": req.seed,
            "after_events": after_events,
            "after_aal": round(after_aal, 4),
        }
    )

    native_pvm = getattr(yelt, "peril_vendor_map", None)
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
        region_peril_keys=list(yelt.region_peril_keys) if yelt.region_peril_keys else None,
        peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
    )

    resp = YeltReshapeResponse(
        sim_set_id=req.sim_set_id,
        region_peril_key=req.region_peril_key,
        is_industry_catalog=is_industry,
        unit_label="$B" if is_industry else "$M",
        frequency_mode=freq_mode,
        before_aal=round(before_aal, 4),
        after_aal=round(after_aal, 4),
        before_events=before_events,
        after_events=after_events,
        before_multi_event_yr_pct=round(before_multi_pct, 2),
        after_multi_event_yr_pct=round(after_multi_pct, 2),
        before_aep_oep_10yr=round(before_aep_oep_10, 3),
        after_aep_oep_10yr=round(after_aep_oep_10, 3),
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


def _apply_rules_preview(
    losses: np.ndarray,
    rp_ids: np.ndarray,
    rules: list[Any],
    event_ids: np.ndarray | None = None,
    rp_keys: list[str] | tuple[str, ...] | None = None,
) -> np.ndarray:
    out = losses.astype(np.float64).copy()
    for r in rules:
        key = str(getattr(r, "region_peril_key", "ALL") or "ALL").upper()
        if key == "ALL":
            mask = out > 0
        else:
            rp_set = _matching_rp_ids(key, rp_keys=rp_keys)
            mask = (out > 0) & np.isin(rp_ids, list(rp_set or set()))
        if not np.any(mask):
            continue
        flat = float(getattr(r, "flat_severity_factor", 1.0) or 1.0)
        add = float(getattr(r, "additive_load", 0.0) or 0.0)
        c_pts = list(getattr(r, "curve_points", None) or [])
        cf = _interpolate_curve_vec(out[mask], c_pts)
        out[mask] = np.maximum(0.0, out[mask] * flat * cf + add)
    if event_ids is not None:
        out = thin_losses_for_rules(out, event_ids, rp_ids, rules, rp_keys=rp_keys)
    return out


def structure_in_scope_keys(graph: GraphSpec, source_pairs: set[str]) -> set[str] | None:
    """Keys that reach an occurrence or aggregate layer through the structure filter.

    None means no explicit filter is set, so the caller should use the peril's
    keys on the loss source. An empty set means a filter is set and nothing passes.
    """
    from app.engine.slice_runner import _allowed_rp_keys_for_filter
    from app.models.enums import NodeType

    nodes = {node.node_id: node for node in graph.nodes}
    incoming: dict[str, list[str]] = {node.node_id: [] for node in graph.nodes}
    for edge in graph.edges:
        if edge.target in incoming:
            incoming[edge.target].append(edge.source)
    layers = [node for node in graph.nodes if node.node_type in (NodeType.OCC_XL, NodeType.AGG_XL)]
    if not layers:
        return None

    restricting = False
    for layer in layers:
        for src_id in incoming.get(layer.node_id, []):
            src = nodes.get(src_id)
            if src is None or src.node_type != NodeType.REGION_PERIL_FILTER:
                continue
            if _allowed_rp_keys_for_filter(src.params, source_pairs) is not None:
                restricting = True
                break
        if restricting:
            break
    if not restricting:
        return None

    reaching: set[str] = set()
    for key in source_pairs:
        for layer in layers:
            blocked = False
            for src_id in incoming.get(layer.node_id, []):
                src = nodes.get(src_id)
                if src is None or src.node_type != NodeType.REGION_PERIL_FILTER:
                    continue
                allowed = _allowed_rp_keys_for_filter(src.params, source_pairs)
                if allowed is not None and key not in allowed:
                    blocked = True
                    break
            if not blocked:
                reaching.add(key)
                break
    return reaching


def resolve_calibration_keys(
    graph: GraphSpec,
    peril: str,
    requested: list[str] | None,
    source_pairs: set[str],
) -> list[str]:
    """Region-peril keys a calibration may write.

    An explicit list is the active structure filter and is not widened to other
    zones of the same peril. When the list is omitted, use the saved structure
    filter, then the peril's keys on the loss source.
    """
    peril_u = (peril or "ALL").strip().upper() or "ALL"

    source_upper = {str(k).strip().upper(): k for k in source_pairs}

    def for_peril(keys: set[str]) -> list[str]:
        if peril_u == "ALL":
            chosen = set(keys)
        elif peril_u in source_upper:
            chosen = {source_upper[peril_u]} & set(keys)
        else:
            suffix = f"-{peril_u}"
            chosen = {key for key in keys if key.upper().endswith(suffix) or key.upper() == peril_u}
        return sorted(key for key in chosen if key in source_pairs)

    if requested is not None:
        cleaned = {str(key).strip().upper() for key in requested if str(key).strip()}
        return for_peril(cleaned)

    structure = structure_in_scope_keys(graph, source_pairs)
    if structure is None:
        return for_peril(set(source_pairs))
    return for_peril(structure)


def uplift_rules_for_calibration(
    existing: list[UpliftRule],
    target_keys: list[str],
    curve_points: list[CurvePoint],
    *,
    reset: bool,
    calibration_source: str,
    calibration_mode: str,
    frequency_factor: float | None,
    model_vendor: str | None = None,
) -> list[UpliftRule]:
    """Replace rules on the calibrated keys (and vendor scope if set) and leave every other rule alone."""
    target_set = set(target_keys)
    v_clean = (model_vendor or "").strip().upper() or None
    if v_clean == "ALL":
        v_clean = None
    if v_clean:
        kept = [
            rule
            for rule in existing
            if rule.region_peril_key not in target_set
            or ((rule.model_vendor or "").strip().upper() != v_clean)
        ]
    else:
        # Preserve vendor-scoped rules for other models when replacing universal (unscoped) rules
        kept = [
            rule
            for rule in existing
            if rule.region_peril_key not in target_set
            or bool((rule.model_vendor or "").strip())
        ]
    if reset or not curve_points:
        return kept
    stamp = calibration_source == "PARETO"
    note = None
    if stamp:
        kind = "layer EL" if calibration_mode == "LAYER_EL" else "OEP"
        note = f"Pareto-fitted {kind}"
        if frequency_factor is not None and frequency_factor < 0.999:
            note = f"{note}, frequency {frequency_factor:.2f}×"
    for key in target_keys:
        kept.append(
            UpliftRule(
                region_peril_key=key,
                model_vendor=v_clean,
                growth_factor=1.0,
                itv_load=1.0,
                le_load=1.0,
                flat_severity_factor=1.0,
                curve_points=list(curve_points),
                calibration_source="PARETO" if stamp else None,
                calibration_mode=calibration_mode if stamp else None,
                frequency_factor=frequency_factor if stamp else None,
                note=note,
            )
        )
    return kept


def _occurrence_layer_el(
    losses: np.ndarray,
    trial_ids: np.ndarray,
    num_trials: int,
    attachment: float,
    limit: float,
    reinstatements: float | None,
    *,
    event_ids: np.ndarray | None = None,
    day_of_year: np.ndarray | None = None,
    occ: OccurrenceIndex | None = None,
    raw: np.ndarray | None = None,
    annual: np.ndarray | None = None,
    idx: np.ndarray | None = None,
    valid_lo: np.ndarray | None = None,
    valid_hi: np.ndarray | None = None,
) -> float:
    """Occurrence expected loss; rows sharing `(trial_id, event_id, day_of_year)` are summed first.

    `occ` is the table's occurrence grouping. A caller that prices many layers on one table
    passes it so the table is grouped once, not once per call.
    """
    if limit <= 1e-12 or num_trials <= 0 or losses.size == 0:
        return 0.0
    eff_losses = losses
    eff_trials = trial_ids
    if occ is None and event_ids is not None and event_ids.size == losses.size and losses.size > 1:
        occ = occurrence_index(trial_ids, event_ids, day_of_year)
    if occ is not None and not occ.is_plain:
        eff_trials = occ.occ_trial + 1
        eff_losses = occ.totals(losses)
    n_events = int(eff_losses.shape[0])
    if raw is None or raw.shape[0] != n_events:
        raw = np.empty(n_events, dtype=np.float64)
    np.subtract(eff_losses, float(attachment), out=raw)
    np.maximum(raw, 0.0, out=raw)
    np.minimum(raw, float(limit), out=raw)
    if annual is None or annual.shape[0] != num_trials:
        annual = np.zeros(num_trials, dtype=np.float64)
    else:
        annual.fill(0.0)
    if idx is None or idx.shape[0] != n_events:
        idx = np.empty(n_events, dtype=np.int64)
    idx[:] = eff_trials
    idx -= 1
    if valid_lo is None or valid_lo.shape[0] != n_events:
        valid_lo = np.empty(n_events, dtype=bool)
    if valid_hi is None or valid_hi.shape[0] != n_events:
        valid_hi = np.empty(n_events, dtype=bool)
    np.greater_equal(idx, 0, out=valid_lo)
    np.less(idx, num_trials, out=valid_hi)
    np.logical_and(valid_lo, valid_hi, out=valid_lo)
    if np.any(valid_lo):
        np.add.at(annual, idx[valid_lo], raw[valid_lo])
    if reinstatements is not None:
        cap = float(limit) * (1.0 + max(0.0, float(reinstatements)))
        np.minimum(annual, cap, out=annual)
    return float(annual.sum()) / float(num_trials)


def _calibration_knots(layers: list[LayerElTarget]) -> list[float]:
    knots = sorted({round(max(0.0, float(layer.attachment)), 3) for layer in layers})
    if not knots:
        return [0.0]
    if len(knots) <= 8:
        return knots
    keep = {0, len(knots) - 1}
    for slot in range(1, 7):
        keep.add(int(round(slot * (len(knots) - 1) / 7)))
    return [knots[i] for i in sorted(keep)]


def _knot_index(knots: list[float], attachment: float) -> int:
    chosen = 0
    for index, threshold in enumerate(knots):
        if threshold <= attachment + 1e-6:
            chosen = index
    return chosen


def _fit_layer_el_curve(
    losses: np.ndarray,
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    num_trials: int,
    layers: list[LayerElTarget],
    blend_weight: float,
    annual_frequency_lambda: float | None,
    threshold_m: float | None,
    day_of_year: np.ndarray | None = None,
) -> tuple[list[CurvePoint], float | None]:
    """Fit a short severity curve so layer expected loss meets the blended target.

    When a layer attaches below the Pareto threshold, event frequency is thinned
    toward the fitted lambda. The factor cannot exceed 1, because an uplift
    cannot create events.
    """
    usable = [layer for layer in layers if float(layer.limit) > 0 and float(layer.target_el) >= 0]
    if not usable or losses.size == 0 or blend_weight <= 1e-6:
        return [], None

    knots = _calibration_knots(usable)
    factors = np.ones(len(knots), dtype=np.float64)
    w = max(0.0, min(1.0, float(blend_weight)))
    freq = 1.0
    below_threshold = threshold_m is not None and any(float(layer.attachment) + 1e-9 < float(threshold_m) for layer in usable)
    if below_threshold and annual_frequency_lambda is not None and float(annual_frequency_lambda) > 0 and num_trials > 0:
        rate = float(losses.shape[0]) / float(num_trials)
        if rate > 1e-12:
            raw = max(0.05, min(1.0, float(annual_frequency_lambda) / rate))
            freq = 1.0 + w * (raw - 1.0)

    keep = frequency_keep_mask(event_ids, freq) if freq < 0.999 else None
    # Group the table into occurrences once; every layer and every search step reuses it.
    occ = (
        occurrence_index(trial_ids, event_ids, day_of_year)
        if event_ids is not None and event_ids.size == losses.size and losses.size > 1
        else None
    )
    n_events = int(losses.shape[0]) if occ is None or occ.is_plain else occ.n_occ
    raw = np.empty(n_events, dtype=np.float64)
    annual = np.empty(num_trials, dtype=np.float64)
    idx = np.empty(n_events, dtype=np.int64)
    valid_lo = np.empty(n_events, dtype=bool)
    valid_hi = np.empty(n_events, dtype=bool)

    def el_of(source: np.ndarray, layer: LayerElTarget) -> float:
        return _occurrence_layer_el(
            source,
            trial_ids,
            num_trials,
            layer.attachment,
            layer.limit,
            layer.reinstatements,
            event_ids=event_ids,
            occ=occ,
            raw=raw,
            annual=annual,
            idx=idx,
            valid_lo=valid_lo,
            valid_hi=valid_hi,
        )

    base = [el_of(losses, layer) for layer in usable]
    targets = [(1.0 - w) * base_el + w * float(layer.target_el) for base_el, layer in zip(base, usable)]
    owners: list[list[int]] = [[] for _ in knots]
    for index, layer in enumerate(usable):
        owners[_knot_index(knots, float(layer.attachment))].append(index)

    work = np.empty_like(losses)

    def el_at(layer: LayerElTarget) -> float:
        return el_of(work, layer)

    def paint(values: np.ndarray) -> None:
        np.multiply(losses, np.interp(losses, knots, values), out=work)
        np.maximum(work, 0.0, out=work)
        if keep is not None:
            work[~keep] = 0.0

    for _ in range(2):
        for knot_i in range(len(knots) - 1, -1, -1):
            controlled = owners[knot_i]
            if not controlled:
                continue
            lo, hi = 0.2, 5.0
            for _step in range(10):
                mid = (lo + hi) / 2.0
                factors[knot_i] = mid
                paint(factors)
                error = 0.0
                for layer_i in controlled:
                    error += el_at(usable[layer_i]) - targets[layer_i]
                if error > 0:
                    hi = mid
                else:
                    lo = mid
            factors[knot_i] = (lo + hi) / 2.0

    points: list[CurvePoint] = []
    seen: set[float] = set()
    for threshold, factor in zip(knots, factors):
        thr = round(float(threshold), 3)
        if thr in seen:
            continue
        seen.add(thr)
        points.append(CurvePoint(loss_threshold=thr, factor=round(max(0.2, min(5.0, float(factor))), 4)))
    stored_freq = round(freq, 4) if freq < 0.999 else None
    return points, stored_freq


@dataclass
class CalibrationFit:
    matched_region_perils: list[str]
    curve_points: list[CurvePoint]
    ep_preview: list[CalibrateEpRow]
    unadjusted_aal: float
    current_adjusted_aal: float
    proposed_adjusted_aal: float
    frequency_factor: float | None
    calibration_mode: Literal["OEP", "LAYER_EL"]


def calibrate_uplift_curve(
    yelt: YeltTable,
    peril: str,
    target_rp_curve: list[OepTargetPoint],
    blend_weight_pct: float,
    *,
    current_rules: list[Any] | None = None,
    reset_to_unadjusted: bool = False,
    region_peril_keys: list[str] | None = None,
    calibration_mode: Literal["OEP", "LAYER_EL"] = "OEP",
    layers: list[LayerElTarget] | None = None,
    annual_frequency_lambda: float | None = None,
    threshold_m: float | None = None,
) -> CalibrationFit:
    """Piecewise severity curve and an EP preview, scoped to the given region-perils.

    ``region_peril_keys`` limits the events that are fitted. None keeps the
    peril-wide match used before structure filters were applied.
    """
    yelt_keys = rp_keys_for(yelt)
    key_to_id = {str(k).strip().upper(): idx for idx, k in enumerate(yelt_keys)}
    if region_peril_keys is not None:
        matched_rps = [key for key in region_peril_keys if str(key).strip().upper() in key_to_id]
        ids = [int(key_to_id[str(key).strip().upper()]) for key in matched_rps]
        mask = np.isin(yelt.rp_ids, ids) if ids else np.zeros(yelt.losses.shape[0], dtype=bool)
    else:
        rp_filter = _matching_rp_ids(peril, rp_keys=yelt_keys)
        if rp_filter is None:
            matched_rps = list(yelt_keys)
            mask = np.ones(yelt.losses.shape[0], dtype=bool)
        else:
            matched_rps = [yelt_keys[i] for i in sorted(rp_filter) if 0 <= i < len(yelt_keys)]
            mask = np.isin(yelt.rp_ids, list(rp_filter))

    n_trials = max(1, int(yelt.num_trials))
    t_sub = yelt.trial_ids[mask]
    rp_sub = yelt.rp_ids[mask]
    e_sub = yelt.event_ids[mask]
    d_sub = yelt.day_of_year[mask]
    l_unadj = np.asarray(yelt.losses[mask], dtype=np.float64)

    unadj_oep_vec, unadj_aep_vec = _oep_aep_by_trial(t_sub, l_unadj, n_trials, event_ids=e_sub, day_of_year=d_sub)
    unadj_aal = float(np.sum(l_unadj)) / float(n_trials)

    l_cur = _apply_rules_preview(l_unadj, rp_sub, list(current_rules or []), e_sub, rp_keys=yelt_keys)
    cur_oep_vec, cur_aep_vec = _oep_aep_by_trial(t_sub, l_cur, n_trials, event_ids=e_sub, day_of_year=d_sub)
    cur_aal = float(np.sum(l_cur)) / float(n_trials)

    w = max(0.0, min(1.0, float(blend_weight_pct) / 100.0))
    target_by_rp = {int(round(p.return_period)): float(p.target_loss) for p in target_rp_curve}
    layer_targets = list(layers or [])
    mode_used: Literal["OEP", "LAYER_EL"] = "OEP"
    freq_factor: float | None = None
    dedup: list[CurvePoint] = []

    if reset_to_unadjusted:
        l_prop = l_unadj.copy()
    elif calibration_mode == "LAYER_EL" and layer_targets:
        mode_used = "LAYER_EL"
        dedup, freq_factor = _fit_layer_el_curve(
            l_unadj,
            t_sub,
            e_sub,
            n_trials,
            layer_targets,
            w,
            annual_frequency_lambda,
            threshold_m,
            day_of_year=d_sub,
        )
        if dedup:
            l_prop = np.maximum(0.0, l_unadj * _interpolate_curve_vec(l_unadj, dedup))
            if freq_factor is not None and freq_factor < 0.999:
                keep = frequency_keep_mask(e_sub, freq_factor)
                l_prop = l_prop.copy()
                l_prop[~keep] = 0.0
        else:
            l_prop = l_unadj.copy()
    else:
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
        if dedup:
            l_prop = np.maximum(0.0, l_unadj * _interpolate_curve_vec(l_unadj, dedup))
        else:
            l_prop = l_unadj.copy()

    prop_oep_vec, prop_aep_vec = _oep_aep_by_trial(t_sub, l_prop, n_trials, event_ids=e_sub, day_of_year=d_sub)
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
    return CalibrationFit(
        matched_region_perils=matched_rps,
        curve_points=dedup,
        ep_preview=ep_rows,
        unadjusted_aal=round(unadj_aal, 4),
        current_adjusted_aal=round(cur_aal, 4),
        proposed_adjusted_aal=round(prop_aal, 4),
        frequency_factor=freq_factor,
        calibration_mode=mode_used,
    )
