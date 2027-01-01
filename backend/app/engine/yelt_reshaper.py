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

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Literal
import uuid

import numpy as np
import roaring_lion_engine as rle
from pydantic import Field

from app.engine.occurrences import OccurrenceIndex, build_occurrence_index, occurrence_index
from app.engine.sim_generator import REGION_PERILS, YeltTable, rp_keys_for
from app.engine.uplift_frequency import frequency_keep_mask
from app.models.common import CamelModel
from app.models.domain import CurvePoint, GraphSpec, UpliftRule, UpliftSet
from app.models.enums import ViewOfRisk
from app.services.lineage import canonical_hash


RESHA_RPS: tuple[int, ...] = (2, 5, 10, 25, 50, 100, 250, 500)


class OepTargetPoint(CamelModel):
    return_period: float = Field(gt=1.0, le=10000.0)
    target_loss: float = Field(ge=0.0, allow_inf_nan=False)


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

    attachment: float = Field(ge=0.0, allow_inf_nan=False)
    limit: float = Field(gt=0.0, allow_inf_nan=False)
    reinstatements: float | None = None
    target_el: float = Field(ge=0.0, allow_inf_nan=False)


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


class CalibrateLayerRow(CamelModel):
    """Expected loss of one requested layer, at 100%, before and after the proposed uplift."""

    attachment: float
    limit: float
    reinstatements: float | None = None
    unadjusted_el: float
    # The requested target after the blend weight, which is what the fit aims for.
    target_el: float
    proposed_el: float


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
    layer_preview: list[CalibrateLayerRow] = Field(default_factory=list)
    # Amounts in the preview are in `currency` (the deal's). Curve thresholds are in
    # `curve_currency` (the loss table's), because that is how an uplift rule is read.
    currency: str | None = None
    curve_currency: str | None = None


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
    if matched:
        return matched
    # A client-defined region: a pair ("GULF-WS") or the region alone ("GULF") stands for the
    # table keys the firm region map puts there, the same way a structure filter reads it.
    from app.engine.slice_runner import _allowed_rp_keys_for_filter

    for params in ({"regionPerils": [key]}, {"zones": [key]}):
        named = _allowed_rp_keys_for_filter(params, {str(k) for k in keys})
        if named:
            return {idx for idx, rp in enumerate(keys) if str(rp) in named}
    return matched


class ReshapeScopeError(ValueError):
    """The reshape names a region-peril that has no losses on the table."""


def _require_reshape_scope(yelt: YeltTable, region_peril_key: str) -> None:
    """Refuse a reshape of a region-peril the table has no losses for.

    Without this the reshape changes nothing and still saves a copy that looks reshaped.
    """
    keys = [str(k) for k in rp_keys_for(yelt)]
    wanted = _matching_rp_ids(region_peril_key, rp_keys=keys)
    if wanted is None:
        return
    present = {int(i) for i in np.unique(np.asarray(yelt.rp_ids))}
    if wanted & present:
        return
    names = sorted(keys[i] for i in present if 0 <= i < len(keys))
    shown = ", ".join(names[:30]) or "none"
    if len(names) > 30:
        shown += f" and {len(names) - 30} more"
    raise ReshapeScopeError(
        f"The loss table has no losses for {str(region_peril_key).strip()[:80]}, so there is nothing to reshape. "
        f"Region-perils on this table: {shown}."
    )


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
    """Group the given rows into occurrences: rows that share (trial_id, event_id).

    Returns ``(rows_in_group_order, group_starts, group_counts)``. Grouping strictly on
    `(trial_id, event_id)` ensures multi-day storms are never split (`H-01`).
    """
    if rows.size == 0:
        empty = np.zeros(0, dtype=np.int64)
        return rows.astype(np.int64), empty, empty
    t = t_ids[rows]
    e = e_ids[rows]
    in_order = bool(np.all((t[1:] > t[:-1]) | ((t[1:] == t[:-1]) & (e[1:] >= e[:-1]))))
    ordered = rows.astype(np.int64)
    if not in_order:
        order = np.lexsort((e, t))
        ordered = ordered[order]
        t, e = t[order], e[order]
    is_new = np.empty(ordered.size, dtype=bool)
    is_new[0] = True
    is_new[1:] = (t[1:] != t[:-1]) | (e[1:] != e[:-1])
    starts = np.flatnonzero(is_new).astype(np.int64)
    counts = np.diff(np.append(starts, ordered.size)).astype(np.int64)
    return ordered, starts, counts


def _occurrence_tag(t: np.ndarray, e: np.ndarray, _d: np.ndarray | None = None) -> np.ndarray:
    """One 64-bit tag per `(trial_id, event_id)`. Equal occurrences always get equal tags."""
    with np.errstate(over="ignore"):
        return (e.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)) ^ (
            t.astype(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F)
        )


def _holds(blocks: list[np.ndarray], tags: np.ndarray) -> np.ndarray:
    """True where a tag is in one of the sorted tag arrays."""
    found = np.zeros(tags.size, dtype=bool)
    for block in blocks:
        if block.size:
            found |= block[np.minimum(np.searchsorted(block, tags), block.size - 1)] == tags
    return found


def _free_slots(blocks: list[np.ndarray], tags: np.ndarray) -> np.ndarray:
    """True where a clone may stay: its slot is free and no earlier clone in the list claims it."""
    _, first_pos = np.unique(tags, return_index=True)
    free = np.zeros(tags.size, dtype=bool)
    free[first_pos] = True
    return free & ~_holds(blocks, tags)


def _move_to_free_events(
    trials: np.ndarray,
    events: np.ndarray,
    blocks: list[np.ndarray],
) -> np.ndarray:
    """Keep each clone's year and day, assigning a bit-62 tagged `repeat_event_id` on collision.

    Prevents cloned occurrences (in POISSON, NEGATIVE_BINOMIAL, YEAR_BLOCK, OEP, or AEP shaping)
    from colliding on `(trial_id, event_id)` and merging into 2x-severity mega-storms (`H-08.4`).
    """
    from app.engine.elt_simulator import _repeat_event_id

    base_events = events.astype(np.uint64)
    new_events = base_events.copy()
    blocks = list(blocks)
    pending = np.arange(int(trials.size))
    rep = 0
    while pending.size > 0 and rep < 512:
        tags = _occurrence_tag(trials[pending], new_events[pending])
        free = _free_slots(blocks, tags)
        blocks.append(np.sort(tags[free]))
        pending = pending[~free]
        if pending.size == 0:
            break
        rep += 1
        for pos in pending.tolist():
            new_events[pos] = _repeat_event_id(int(base_events[pos]), rep)
    return new_events


def _free_events_in_years(
    trials: np.ndarray,
    events: np.ndarray,
    t_ids: np.ndarray,
    e_ids: np.ndarray,
) -> np.ndarray:
    """`_move_to_free_events` against a loss table: only the rows of the clones' own years matter."""
    if trials.size == 0:
        return events.astype(np.uint64)
    top = int(max(int(trials.max()), int(t_ids.max()) if t_ids.size else 0))
    wanted = np.zeros(top + 1, dtype=bool)
    wanted[trials] = True
    near = wanted[t_ids]
    return _move_to_free_events(
        trials, events, [np.sort(_occurrence_tag(t_ids[near], e_ids[near]))]
    )


def _place_clones(
    new_trials: np.ndarray,
    clone_events: np.ndarray,
    clone_days: np.ndarray,
    t_ids: np.ndarray,
    e_ids: np.ndarray,
    days: np.ndarray,
    draw_years,
) -> tuple[np.ndarray, np.ndarray]:
    """Years and collision-free event IDs for cloned occurrences (keeping true `day_of_year`)."""
    new_trials = new_trials.copy()
    new_events = clone_events.astype(np.uint64).copy()
    blocks = [np.sort(_occurrence_tag(t_ids, e_ids))]
    pending = np.arange(int(new_trials.size))
    for _ in range(40):
        tags = _occurrence_tag(new_trials[pending], new_events[pending])
        free = _free_slots(blocks, tags)
        blocks.append(np.sort(tags[free]))
        n_before = int(pending.size)
        pending = pending[~free]
        if pending.size == 0:
            return new_trials, new_events
        new_trials[pending] = draw_years(int(pending.size))
        if n_before > 1000 and n_before - int(pending.size) < 0.02 * n_before:
            break
    if pending.size > 0:
        new_events[pending] = _move_to_free_events(new_trials[pending], new_events[pending], blocks)
    return new_trials, new_events


def _rows_of_groups(
    occ_rows: np.ndarray,
    occ_starts: np.ndarray,
    occ_counts: np.ndarray,
    picked: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """``(rows of the picked occurrences, one occurrence after the other; rows per occurrence)``."""
    cnt = occ_counts[picked]
    within = np.arange(int(cnt.sum()), dtype=np.int64) - np.repeat(np.cumsum(cnt) - cnt, cnt)
    return occ_rows[np.repeat(occ_starts[picked], cnt) + within], cnt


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
    _require_reshape_scope(yelt, req.region_peril_key)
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
                            # Guard YEAR_BLOCK clones against (trial_id, event_id) collisions so
                            # duplicate or cross-state blocks never merge into 2x mega-storms (`H-08.4`).
                            blk_rows, blk_starts, blk_counts = _occurrence_groups(
                                new_trials, e_ids[chosen], days[chosen], np.arange(chosen.size, dtype=np.int64)
                            )
                            blk_first = blk_rows[blk_starts]
                            free_ev = _free_events_in_years(
                                new_trials[blk_first], e_ids[chosen[blk_first]], t_ids, e_ids
                            )
                            new_ev = np.empty(chosen.size, dtype=np.uint64)
                            new_ev[blk_rows] = np.repeat(free_ev, blk_counts)
                            t_ids = np.concatenate([t_ids, new_trials])
                            e_ids = np.concatenate([e_ids, new_ev])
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
                    new_trials, new_events = _place_clones(
                        _draw_years(n_add), e_ids[first_row], days[first_row], t_ids, e_ids, days, _draw_years
                    )
                    chosen, cnt = _rows_of_groups(occ_rows, occ_starts, occ_counts, picked)
                    t_ids = np.concatenate([t_ids, np.repeat(new_trials, cnt)])
                    e_ids = np.concatenate([e_ids, np.repeat(new_events, cnt)])
                    days = np.concatenate([days, days[chosen]])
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
    #    The unit is the occurrence (trial, event, day): its size is the total of its matching
    #    rows, and all of those rows are cloned or dropped together.
    if req.oep_targets:
        ordered = sorted(req.oep_targets, key=lambda p: p.target_loss, reverse=True)
        window_high = float("inf")
        for pt in ordered:
            window_low = float(pt.target_loss)
            target_prob = 1.0 / float(pt.return_period)
            m = _mask(rp_ids)
            occ_rows, occ_starts, occ_counts = _occurrence_groups(t_ids, e_ids, days, np.flatnonzero(m))
            occ_total = (
                np.add.reduceat(losses[occ_rows], occ_starts) if occ_rows.size else np.zeros(0, dtype=np.float64)
            )
            occ_first = occ_rows[occ_starts]
            occ_trial = t_ids[occ_first].astype(np.int64)
            cur_oep = np.zeros(n_trials, dtype=np.float64)
            np.maximum.at(cur_oep, occ_trial - 1, occ_total)
            cur_count = int(np.sum(cur_oep > window_low))
            target_count = int(round(target_prob * n_trials))
            delta = target_count - cur_count

            if delta > 0:
                # Inject real in-band events into quiet years (OEP <= window_low).
                # Never fall back to events > window_high, which would corrupt already-fitted tail RPs (`H-08.4`).
                band_occ = np.flatnonzero((occ_total > window_low) & (occ_total <= window_high))
                quiet_years = np.flatnonzero(cur_oep <= window_low) + 1  # 1-based trial_ids
                n_inj = min(delta, int(quiet_years.size)) if band_occ.size else 0
                if n_inj > 0:
                    picked_years = rng.choice(quiet_years, size=n_inj, replace=False).astype(np.uint32)
                    picked_occ = rng.choice(band_occ, size=n_inj, replace=(n_inj > band_occ.size))
                    first_row = occ_first[picked_occ]
                    # Keep true day_of_year and assign collision-free event_id if this year holds the event.
                    new_events = _free_events_in_years(picked_years, e_ids[first_row], t_ids, e_ids)
                    chosen, cnt = _rows_of_groups(occ_rows, occ_starts, occ_counts, picked_occ)
                    t_ids = np.concatenate([t_ids, np.repeat(picked_years, cnt)])
                    e_ids = np.concatenate([e_ids, np.repeat(new_events, cnt)])
                    days = np.concatenate([days, days[chosen]])
                    rp_ids = np.concatenate([rp_ids, rp_ids[chosen]])
                    losses = np.concatenate([losses, losses[chosen]])
                    notes.append(
                        f"1-in-{pt.return_period:g}yr ({window_low:g}): injected {n_inj:,} in-band events."
                    )
                if n_inj < delta:
                    notes.append(
                        f"1-in-{pt.return_period:g}yr ({window_low:g}): target not reached. "
                        f"{cur_count + n_inj:,} of {target_count:,} years are above it; the table has no event to add."
                    )
            elif delta < 0:
                # Thin excess in-band events from years whose OEP sits in (window_low, window_high]
                n_thin = -delta
                cand_years = np.flatnonzero((cur_oep > window_low) & (cur_oep <= window_high)) + 1
                if cand_years.size > 0:
                    n_rm_yrs = min(n_thin, int(cand_years.size))
                    drop_year = np.zeros(n_trials + 1, dtype=bool)
                    drop_year[rng.choice(cand_years, size=n_rm_yrs, replace=False)] = True
                    # The largest event of these years is at most window_high, so this drops every
                    # event above window_low and each of these years ends at or below it.
                    drop_occ = (occ_total > window_low) & drop_year[occ_trial]
                    keep_mask = np.ones(losses.shape[0], dtype=bool)
                    keep_mask[occ_rows[np.repeat(drop_occ, occ_counts)]] = False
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
                    # The pool is the matching occurrences, by total size.
                    occ_rows, occ_starts, occ_counts = _occurrence_groups(t_ids, e_ids, days, m_idx)
                    occ_total = np.add.reduceat(losses[occ_rows], occ_starts)
                    s_idx = np.argsort(occ_total)
                    s_vals = occ_total[s_idx]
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
                        elif not np.isfinite(upper) and lo_pos < n_pool:
                            pick = int(s_idx[rng.integers(lo_pos, n_pool)])
                            inj_t.append(int(yr))
                            inj_ev.append(pick)
                        else:
                            # Single event is smaller than gap (or would breach upper band):
                            # stack smaller events without exceeding `aep_high` (`H-08.4`).
                            acc = a0
                            max_pool = hi_pos if np.isfinite(upper) else n_pool
                            if max_pool > 0:
                                sub_start = min(top_start, max_pool - 1)
                                for _ in range(4):
                                    rem_cap = (aep_high - acc) if np.isfinite(aep_high) else float("inf")
                                    cap_pos = int(np.searchsorted(s_vals[:max_pool], rem_cap, side="right")) if np.isfinite(rem_cap) else max_pool
                                    if cap_pos <= 0:
                                        break
                                    lo_k = min(sub_start, cap_pos - 1)
                                    pick = int(s_idx[rng.integers(lo_k, cap_pos)])
                                    inj_t.append(int(yr))
                                    inj_ev.append(pick)
                                    acc += float(occ_total[pick])
                                    if acc > aep_low:
                                        break
                    if inj_ev:
                        ev_arr = np.asarray(inj_ev, dtype=np.int64)
                        t_arr = np.asarray(inj_t, dtype=np.uint32)
                        first_row = occ_rows[occ_starts[ev_arr]]
                        new_events = _free_events_in_years(t_arr, e_ids[first_row], t_ids, e_ids)
                        chosen, cnt = _rows_of_groups(occ_rows, occ_starts, occ_counts, ev_arr)
                        t_ids = np.concatenate([t_ids, np.repeat(t_arr, cnt)])
                        e_ids = np.concatenate([e_ids, np.repeat(new_events, cnt)])
                        days = np.concatenate([days, days[chosen]])
                        rp_ids = np.concatenate([rp_ids, rp_ids[chosen]])
                        losses = np.concatenate([losses, losses[chosen]])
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


def table_to_deal_rate(programme: Any, yelt: YeltTable) -> float:
    """Number that turns an amount of the loss table into the currency the layers are written in.

    It is the rate pricing uses: the automatic plan rate, or the rate of the graph's own FX
    nodes when wired FX nodes override the conversion rate (`H-08.3`).
    """
    from app.engine.slice_runner import _fx_explicit_only, _fx_node_plans, _programme_fx_rate, _table_currency
    from app.services.currency import CurrencyError, fx_rate_between

    rate, _tag = _programme_fx_rate(programme, yelt)
    fx_plans = _fx_node_plans(programme, yelt)
    wired_rates = {float(plan["rate"]) for plan in fx_plans.values() if plan.get("wired") and "rate" in plan}
    if len(wired_rates) == 1:
        return wired_rates.pop()
    if not _fx_explicit_only(programme.graph):
        return float(rate)
    try:
        return float(fx_rate_between(_table_currency(yelt), programme.currency))
    except ValueError as exc:
        raise CurrencyError(str(exc)) from exc


def _priced_rows(yelt: YeltTable, rules: list[Any], model_vendor: str | None) -> np.ndarray:
    """Losses of the ADJUSTED view under these rules, from the same code that prices a deal."""
    from app.engine.slice_runner import apply_deal_view

    if not rules:
        return np.asarray(yelt.losses, dtype=np.float64)
    uplift = UpliftSet(uplift_set_id="calibration", name="calibration", rules=list(rules))
    return np.asarray(
        apply_deal_view(yelt, uplift, ViewOfRisk.ADJUSTED, model_vendor=model_vendor), dtype=np.float64
    )


def _rows_before_curve(
    yelt: YeltTable,
    rules: list[UpliftRule],
    new_rules: list[UpliftRule],
    model_vendor: str | None,
) -> tuple[np.ndarray, np.ndarray]:
    """What the calibrated curve will work on, per loss row: ``(amount, size)``.

    ``rules`` is the set that will be saved and ``new_rules`` the calibrated ones in it.
    ``amount`` is the row under every other rule of the set. ``size`` is the total of the
    row's occurrence, across all region-perils, as it stands before any curve rule of the set
    is applied. Every curve rule of one set reads that same size, so they do not compound.
    The adjusted row is ``amount * curve(size)``.
    """
    from app.engine.slice_runner import _rules_for_vendor

    fresh = {id(rule) for rule in new_rules}
    effective = _rules_for_vendor(rules, model_vendor)
    others = [rule for rule in effective if id(rule) not in fresh]
    amount = np.maximum(_priced_rows(yelt, others, model_vendor), 0.0)
    before: list[UpliftRule] = []
    for rule in effective:
        if rule.curve_points:
            break
        # Frequency thinning comes after the rules, so it does not change a size.
        before.append(rule.model_copy(update={"frequency_factor": None}))
    one_vendor = replace(yelt, peril_vendor_map=None)
    sized = np.maximum(_priced_rows(one_vendor, before, model_vendor), 0.0)
    occ = occurrence_index(yelt.trial_ids, yelt.event_ids, yelt.day_of_year)
    return amount, occ.per_row(occ.totals(sized))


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


_MIN_FACTOR, _MAX_FACTOR = 0.2, 5.0
_MAX_THRESHOLD = 1e12  # CurvePoint's own limit (supports high-unit currencies such as JPY)


def _calibration_knots(layers: list[LayerElTarget]) -> list[float]:
    knots = sorted({min(round(max(0.0, float(layer.attachment)), 3), _MAX_THRESHOLD) for layer in layers})
    if not knots:
        return [0.0]
    if len(knots) <= 8:
        return knots
    keep = {0, len(knots) - 1}
    for slot in range(1, 7):
        keep.add(int(round(slot * (len(knots) - 1) / 7)))
    return [knots[i] for i in sorted(keep)]


def _knots_on_size(knots: list[float], amount: np.ndarray, size: np.ndarray) -> list[float]:
    """Where the knots sit on the occurrence size the curve is read at.

    Pairs each scoped `amount` with its own occurrence's `size` (sorted by `amount`, NOT
    independently sorting `size` — `H-08.1`), so a knot at attachment `A` lands on the actual
    occurrence size of the storm(s) crossing `A`.
    """
    lossy = amount > 0.0
    if not lossy.any() or np.allclose(amount[lossy], size[lossy], rtol=1e-9, atol=0.0):
        return knots
    amt_l = amount[lossy]
    sz_l = size[lossy]
    order = np.argsort(amt_l, kind="stable")
    by_amount = amt_l[order]
    paired_size = sz_l[order]
    out: list[float] = []
    for knot in knots:
        at = int(np.searchsorted(by_amount, knot, side="right"))
        if at == 0:
            moved = 0.0 if knot <= 0.0 else float(paired_size[0])
        elif at >= by_amount.size:
            moved = float(paired_size[-1]) * knot / float(by_amount[-1])
        else:
            lo_w = max(0, at - 2)
            hi_w = min(paired_size.size, at + 3)
            moved = float(np.median(paired_size[lo_w:hi_w])) if (hi_w - lo_w) >= 3 else float(paired_size[at])
        moved = round(moved, 3)
        if out and moved <= out[-1]:
            moved = round(out[-1] + 0.001, 3)
        out.append(min(moved, _MAX_THRESHOLD))
    return out


def _knot_index(knots: list[float], attachment: float) -> int:
    chosen = 0
    for index, threshold in enumerate(knots):
        # A knot is its attachment rounded to three decimals, so it can sit just above it.
        if threshold <= attachment + 1e-3:
            chosen = index
    return chosen


def _solve_knot_factors(
    start: np.ndarray,
    results: Callable[[np.ndarray], np.ndarray],
    targets: np.ndarray,
) -> np.ndarray:
    """Factors, one per knot, for which ``results(factors)`` meets ``targets`` (one per knot).

    The knots act on each other: an event between two knots reads both factors, and a raised
    event can climb into the next layer. So all factors are solved together (damped
    Gauss-Newton on the relative misses, in log factors, inside the allowed range). Where the
    results do not react to a small change (every event above the layer, say) that has no
    direction to follow, so each knot is then bisected in turn and the joint solve runs again.
    A target that is out of reach leaves its factor at the limit, and the rest are solved
    without it.
    """
    lo, hi = float(np.log(_MIN_FACTOR)), float(np.log(_MAX_FACTOR))
    scale = np.maximum(np.abs(targets), 1e-9)

    def miss(x: np.ndarray) -> np.ndarray:
        return (results(np.exp(x)) - targets) / scale

    def solve(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        x = np.where(too_high, hi, np.where(too_low, lo, x))
        r = miss(x)
        live = ~(too_high | too_low)
        while live.any() and _worst(r, live) > 1e-3:
            x, r = _joint_solve(x, r, live, miss, lo, hi)
            at_limit = (x <= lo + 1e-9) | (x >= hi - 1e-9)
            stuck = live & at_limit & (np.abs(r) > 1e-3)
            if not stuck.any() or not (live & ~stuck).any():
                break
            live &= ~stuck
        return x, r, live

    x = np.clip(np.log(start), lo, hi)
    too_high = too_low = np.zeros(x.size, dtype=bool)
    x, r, live = solve(x)
    if _worst(r, np.ones(x.size, dtype=bool)) > 1e-3:
        # No result can be above what every factor at its largest gives, or below the smallest.
        too_high = miss(np.full(x.size, hi)) < -1e-3
        too_low = miss(np.full(x.size, lo)) > 1e-3
        if (too_high | too_low).any():
            x, r, live = solve(np.clip(np.log(start), lo, hi))
    if live.any() and _worst(r, live) > 1e-3:
        x2, r2, _live = solve(_bisect_each(x, miss, lo, hi))
        if float(np.sum(r2**2)) < float(np.sum(r**2)):
            x = x2
    return np.exp(x)


def _worst(r: np.ndarray, live: np.ndarray) -> float:
    return float(np.max(np.abs(r[live])))


def _bisect_each(x: np.ndarray, miss: Callable[[np.ndarray], np.ndarray], lo: float, hi: float) -> np.ndarray:
    """One knot at a time, largest first. A result never falls when its factor rises.

    With one knot this is the answer. With several it is a better place to start from.
    """
    x = x.copy()
    for k in range(x.size - 1, -1, -1):
        a, b = lo, hi
        for _step in range(18 if x.size == 1 else 10):
            x[k] = (a + b) / 2.0
            gap = float(miss(x)[k])
            if abs(gap) <= 1e-6:
                break
            if gap > 0:
                b = float(x[k])
            else:
                a = float(x[k])
    return x


def _joint_solve(
    x: np.ndarray,
    r: np.ndarray,
    live: np.ndarray,
    miss: Callable[[np.ndarray], np.ndarray],
    lo: float,
    hi: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Damped Gauss-Newton on the live knots. Never returns a worse fit than it was given."""
    damping = 1e-3
    for _step in range(30):
        if _worst(r, live) <= 1e-5:
            break
        slope = np.zeros((x.size, x.size), dtype=np.float64)
        for k in np.flatnonzero(live):
            h = 1e-3 if x[k] + 1e-3 <= hi else -1e-3
            probe = x.copy()
            probe[k] += h
            slope[:, k] = (miss(probe) - r) / h
        part = slope[live]
        grad = part.T @ r[live]
        # A factor at its limit that would only be pushed further out does not take part.
        free = live & ~(((x <= lo + 1e-9) & (grad > 0)) | ((x >= hi - 1e-9) & (grad < 0)))
        if not free.any() or float(np.max(np.abs(grad[free]))) <= 1e-12:
            break
        part = part[:, free]
        normal = part.T @ part
        diag = np.diag(normal) + 1e-9
        improved = False
        while damping <= 1e6:
            step = np.linalg.solve(normal + damping * np.diag(diag), -grad[free])
            trial = x.copy()
            trial[free] = np.clip(x[free] + np.clip(step, -1.0, 1.0), lo, hi)
            r_trial = miss(trial)
            if float(np.sum(r_trial[live] ** 2)) < float(np.sum(r[live] ** 2)) * (1.0 - 1e-3):
                x, r, improved = trial, r_trial, True
                damping = max(damping / 5.0, 1e-9)
                break
            damping *= 5.0
        if not improved:
            break
    return x, r


def _curve_from_knots(knots: list[float], factors: np.ndarray) -> list[CurvePoint]:
    points: list[CurvePoint] = []
    index_by_thr: dict[float, int] = {}
    for threshold, factor in zip(knots, factors):
        thr = round(float(threshold), 3)
        pt = CurvePoint(
            loss_threshold=thr, factor=round(max(_MIN_FACTOR, min(_MAX_FACTOR, float(factor))), 4)
        )
        if thr in index_by_thr:
            # Keep the last factor for any collided threshold so it matches `np.interp` (`H-08.2`).
            points[index_by_thr[thr]] = pt
        else:
            index_by_thr[thr] = len(points)
            points.append(pt)
    return points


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
    *,
    amounts: np.ndarray | None = None,
    sizes: np.ndarray | None = None,
) -> tuple[list[CurvePoint], float | None]:
    """Fit a short severity curve so layer expected loss meets the blended target.

    Everything is per occurrence (trial, event, day), the way the priced view reads a curve:
    the factor is read once at the occurrence's size and applies to all of its rows.
    ``losses`` are the unadjusted rows (the blend starts from their layer expected loss).
    ``amounts`` and ``sizes`` come from `_rows_before_curve`; left out, they are the losses
    themselves and the occurrence totals of ``losses``.

    When a layer attaches below the Pareto threshold, event frequency is thinned
    toward the fitted lambda. The factor cannot exceed 1, because an uplift
    cannot create events.
    """
    usable = [layer for layer in layers if float(layer.limit) > 0 and float(layer.target_el) >= 0]
    if not usable or losses.size == 0 or blend_weight <= 1e-6:
        return [], None

    knots = _calibration_knots(usable)
    w = max(0.0, min(1.0, float(blend_weight)))

    # One entry per occurrence from here on, so each search step is cheap.
    occ = occurrence_index(trial_ids, event_ids, day_of_year)
    base_occ = occ.totals(losses)
    amount_occ = base_occ if amounts is None else occ.totals(amounts)
    amount_occ = np.maximum(amount_occ, 0.0)
    if occ.is_plain:
        occ_event = event_ids
        size_occ = amount_occ if sizes is None else np.asarray(sizes, dtype=np.float64)
    else:
        occ_event = np.empty(occ.n_occ, dtype=event_ids.dtype)
        occ_event[occ.row_occ] = event_ids
        if sizes is None:
            size_occ = np.maximum(base_occ, 0.0)
        else:
            # Every row of an occurrence carries the same size.
            size_occ = np.empty(occ.n_occ, dtype=np.float64)
            size_occ[occ.row_occ] = sizes
    occ_trials = occ.occ_trial + 1

    freq = 1.0
    below_threshold = threshold_m is not None and any(float(layer.attachment) + 1e-9 < float(threshold_m) for layer in usable)
    if below_threshold and annual_frequency_lambda is not None and float(annual_frequency_lambda) > 0 and num_trials > 0:
        # Events a year: occurrences with a loss, not loss-table rows.
        rate = float(np.count_nonzero(base_occ > 0.0)) / float(num_trials)
        if rate > 1e-12:
            raw_freq = max(0.0, min(1.0, float(annual_frequency_lambda) / rate))
            freq = 1.0 + w * (raw_freq - 1.0)
    if freq < 0.999:
        amount_occ = np.where(frequency_keep_mask(occ_event, freq, trial_ids=occ_trials), amount_occ, 0.0)

    # An occurrence that cannot reach the lowest layer even at the largest factor adds nothing.
    lowest = min(float(layer.attachment) for layer in usable)
    curve_at = _knots_on_size(knots, amount_occ, size_occ)
    near = (amount_occ * _MAX_FACTOR > lowest) | (base_occ > lowest)
    base_occ, amount_occ, size_occ, occ_trials = base_occ[near], amount_occ[near], size_occ[near], occ_trials[near]

    n_events = int(amount_occ.shape[0])
    raw = np.empty(n_events, dtype=np.float64)
    annual = np.empty(num_trials, dtype=np.float64)
    idx = np.empty(n_events, dtype=np.int64)
    valid_lo = np.empty(n_events, dtype=bool)
    valid_hi = np.empty(n_events, dtype=bool)

    def el_of(source: np.ndarray, layer: LayerElTarget) -> float:
        return _occurrence_layer_el(
            source,
            occ_trials,
            num_trials,
            layer.attachment,
            layer.limit,
            layer.reinstatements,
            raw=raw,
            annual=annual,
            idx=idx,
            valid_lo=valid_lo,
            valid_hi=valid_hi,
        )

    base = [el_of(base_occ, layer) for layer in usable]
    targets = [(1.0 - w) * base_el + w * float(layer.target_el) for base_el, layer in zip(base, usable)]
    owners: list[list[int]] = [[] for _ in knots]
    for index, layer in enumerate(usable):
        owners[_knot_index(knots, float(layer.attachment))].append(index)

    def layer_el_by_knot(values: np.ndarray) -> np.ndarray:
        work = amount_occ * np.interp(size_occ, curve_at, values)
        return np.array([sum(el_of(work, usable[i]) for i in owned) for owned in owners], dtype=np.float64)

    wanted = np.array([sum(targets[i] for i in owned) for owned in owners], dtype=np.float64)
    factors = _solve_knot_factors(np.ones(len(knots), dtype=np.float64), layer_el_by_knot, wanted)
    stored_freq = round(freq, 4) if freq < 0.999 else None
    return _curve_from_knots(curve_at, factors), stored_freq


def _fit_oep_curve(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    day_of_year: np.ndarray,
    num_trials: int,
    targets: list[OepTargetPoint],
    blend_weight: float,
    unadjusted_oep: np.ndarray,
    amounts: np.ndarray,
    sizes: np.ndarray,
) -> list[CurvePoint]:
    """Severity curve that moves the OEP of the fitted rows to the blended targets.

    One knot per return period, at the occurrence size found there. When the fitted rows are
    whole occurrences and no other rule moves them, target / model is already the answer. When
    they are part of an occurrence, the factor is read at a larger size than the amount it
    multiplies, and the factors are solved for.
    """
    occ = occurrence_index(trial_ids, event_ids, day_of_year)
    amount_occ = occ.totals(amounts)
    size_occ = np.empty(occ.n_occ, dtype=np.float64)
    if occ.is_plain:
        size_occ[:] = sizes
    else:
        size_occ[occ.row_occ] = sizes
    occ_t = occ.occ_trial

    def oep_by_trial(values: np.ndarray) -> np.ndarray:
        out = np.zeros(num_trials, dtype=np.float64)
        if values.size:
            np.maximum.at(out, occ_t, values)
        return out

    amount_oep = oep_by_trial(amount_occ)
    size_oep = oep_by_trial(np.where(amount_occ > 0.0, size_occ, 0.0))
    knots: list[float] = []
    wanted: list[float] = []
    periods: list[float] = []
    start: list[float] = []
    for pt in sorted(targets, key=lambda p: p.return_period):
        model_val = _rp_value(amount_oep, pt.return_period)
        if model_val <= 1e-4:
            continue
        thr = min(round(_rp_value(size_oep, pt.return_period), 3), _MAX_THRESHOLD)
        if knots and thr <= knots[-1]:
            continue
        target = (1.0 - blend_weight) * _rp_value(unadjusted_oep, pt.return_period) + blend_weight * float(
            pt.target_loss
        )
        knots.append(thr)
        wanted.append(target)
        periods.append(float(pt.return_period))
        start.append(round(max(_MIN_FACTOR, min(_MAX_FACTOR, target / model_val)), 4))
    if not knots:
        return []
    factors = np.array(start, dtype=np.float64)

    # The year at the shortest return period never falls below its amount at the smallest factor,
    # so an occurrence below that even at the largest factor never matters.
    near = amount_occ * _MAX_FACTOR >= _MIN_FACTOR * _rp_value(amount_oep, min(periods))
    amount_occ, size_occ, occ_t = amount_occ[near], size_occ[near], occ_t[near]
    # Position of each return period in the sorted years, as in `_rp_value`.
    at = [num_trials - max(1, min(num_trials, int(round(num_trials / rp)))) for rp in periods]

    def oep_at_knots(values: np.ndarray) -> np.ndarray:
        by_trial = oep_by_trial(amount_occ * np.interp(size_occ, knots, values))
        return np.partition(by_trial, sorted(set(at)))[at]

    goal = np.array(wanted, dtype=np.float64)
    if np.any(np.abs(oep_at_knots(factors) - goal) > 1e-3 * np.maximum(goal, 1e-9)):
        factors = _solve_knot_factors(factors, oep_at_knots, goal)
    return _curve_from_knots(knots, factors)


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
    layer_preview: list[CalibrateLayerRow] = field(default_factory=list)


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
    model_vendor: str | None = None,
    rule_vendor: str | None = None,
    fx_rate: float = 1.0,
) -> CalibrationFit:
    """Piecewise severity curve and an EP preview, scoped to the given region-perils.

    ``region_peril_keys`` limits the events that are fitted. None keeps the
    peril-wide match used before structure filters were applied.

    The preview is the priced ADJUSTED view itself: the rules that would be saved
    (``current_rules`` with the calibrated keys replaced) run through `apply_deal_view`.
    ``model_vendor`` is the vendor the deal is priced under and ``rule_vendor`` the vendor the
    new rules are saved for (None = all).

    Targets, layers, threshold and the preview are in the deal's currency. ``fx_rate`` turns a
    loss-table amount into it. The curve is fitted and returned in the table's currency,
    because that is how an uplift rule is read.
    """
    fx = float(fx_rate)
    asked_targets = list(target_rp_curve)
    asked_layers = list(layers or [])
    if abs(fx - 1.0) > 1e-12:
        target_rp_curve = [p.model_copy(update={"target_loss": p.target_loss / fx}) for p in asked_targets]
        layers = [
            layer.model_copy(
                update={
                    "attachment": layer.attachment / fx,
                    "limit": layer.limit / fx,
                    "target_el": layer.target_el / fx,
                }
            )
            for layer in asked_layers
        ]
        threshold_m = None if threshold_m is None else threshold_m / fx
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
    e_sub = yelt.event_ids[mask]
    d_sub = yelt.day_of_year[mask]
    l_unadj = np.asarray(yelt.losses[mask], dtype=np.float64)

    unadj_oep_vec, unadj_aep_vec = _oep_aep_by_trial(t_sub, l_unadj, n_trials, event_ids=e_sub, day_of_year=d_sub)
    unadj_aal = float(np.sum(l_unadj)) / float(n_trials)

    rules_now = list(current_rules or [])
    l_cur = _priced_rows(yelt, rules_now, model_vendor)[mask]
    cur_oep_vec, cur_aep_vec = _oep_aep_by_trial(t_sub, l_cur, n_trials, event_ids=e_sub, day_of_year=d_sub)
    cur_aal = float(np.sum(l_cur)) / float(n_trials)

    w = max(0.0, min(1.0, float(blend_weight_pct) / 100.0))
    target_by_rp = {int(round(p.return_period)): float(p.target_loss) for p in asked_targets}
    layer_targets = list(layers or [])
    mode_used: Literal["OEP", "LAYER_EL"] = "OEP"
    freq_factor: float | None = None
    dedup: list[CurvePoint] = []

    def rules_with(points: list[CurvePoint]) -> list[UpliftRule]:
        return uplift_rules_for_calibration(
            rules_now,
            matched_rps,
            points,
            reset=reset_to_unadjusted,
            calibration_source="PARETO",
            calibration_mode=mode_used,
            frequency_factor=freq_factor,
            model_vendor=rule_vendor,
        )

    if not reset_to_unadjusted and l_unadj.size:
        # A flat curve stands in for the one to fit, to see what the rest of the set does.
        trial_set = rules_with([CurvePoint(loss_threshold=0.0, factor=1.0)])
        amount_all, size_all = _rows_before_curve(
            yelt, trial_set, trial_set[len(trial_set) - len(matched_rps) :], model_vendor
        )
        amounts, sizes = amount_all[mask], size_all[mask]
        if calibration_mode == "LAYER_EL" and layer_targets:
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
                amounts=amounts,
                sizes=sizes,
            )
        else:
            dedup = _fit_oep_curve(
                t_sub, e_sub, d_sub, n_trials, target_rp_curve, w, unadj_oep_vec, amounts, sizes
            )
    l_prop = _priced_rows(yelt, rules_with(dedup), model_vendor)[mask]

    prop_oep_vec, prop_aep_vec = _oep_aep_by_trial(t_sub, l_prop, n_trials, event_ids=e_sub, day_of_year=d_sub)
    prop_aal = float(np.sum(l_prop)) / float(n_trials)

    ep_rows = [
        CalibrateEpRow(
            return_period=rp,
            unadjusted_oep=round(_rp_value(unadj_oep_vec, rp) * fx, 3),
            current_adjusted_oep=round(_rp_value(cur_oep_vec, rp) * fx, 3),
            proposed_adjusted_oep=round(_rp_value(prop_oep_vec, rp) * fx, 3),
            target_oep=round(target_by_rp[rp], 3) if rp in target_by_rp else None,
            unadjusted_aep=round(_rp_value(unadj_aep_vec, rp) * fx, 3),
            current_adjusted_aep=round(_rp_value(cur_aep_vec, rp) * fx, 3),
            proposed_adjusted_aep=round(_rp_value(prop_aep_vec, rp) * fx, 3),
        )
        for rp in sorted({*RESHA_RPS, *target_by_rp})
    ]
    layer_rows: list[CalibrateLayerRow] = []
    if mode_used == "LAYER_EL":
        for asked, layer in zip(asked_layers, layer_targets):
            before_el, after_el = (
                _occurrence_layer_el(
                    rows, t_sub, n_trials, layer.attachment, layer.limit, layer.reinstatements,
                    event_ids=e_sub, day_of_year=d_sub,
                )
                * fx
                for rows in (l_unadj, l_prop)
            )
            layer_rows.append(
                CalibrateLayerRow(
                    attachment=asked.attachment,
                    limit=asked.limit,
                    reinstatements=asked.reinstatements,
                    unadjusted_el=round(before_el, 6),
                    target_el=round((1.0 - w) * before_el + w * asked.target_el, 6),
                    proposed_el=round(after_el, 6),
                )
            )
    return CalibrationFit(
        matched_region_perils=matched_rps,
        curve_points=dedup,
        ep_preview=ep_rows,
        unadjusted_aal=round(unadj_aal * fx, 4),
        current_adjusted_aal=round(cur_aal * fx, 4),
        proposed_adjusted_aal=round(prop_aal * fx, 4),
        frequency_factor=freq_factor,
        calibration_mode=mode_used,
        layer_preview=layer_rows,
    )
