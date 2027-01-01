"""Deterministic event thinning for a Pareto frequency factor.

The uplift kernel scales severity. It cannot add events, so a fitted frequency
below 1 thins ground-up losses by event id. The same hash is used in the
layer-EL fit and in the live adjusted view, so the two stay aligned.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np

from app.engine.sim_generator import RP_TO_ID


def _splitmix64(x: np.ndarray) -> np.ndarray:
    """64-bit SplitMix64 mixing matching `engine/src/terms.rs::splitmix64_u64`."""
    with np.errstate(over="ignore"):
        z = x.astype(np.uint64) + np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return z ^ (z >> np.uint64(31))


def _has_cross_trial_event_repeats(trial_ids: np.ndarray, event_ids: np.ndarray) -> bool:
    """True when any `event_id` appears in more than one trial (ELT-simulated / rule-numbered YELTs)."""
    n = int(event_ids.shape[0])
    if n <= 1 or trial_ids.shape[0] != n:
        return False
    order = np.argsort(event_ids, kind="mergesort")
    e = event_ids[order]
    t = trial_ids[order]
    return bool(np.any((e[1:] == e[:-1]) & (t[1:] != t[:-1])))


def frequency_keep_mask(
    event_ids: np.ndarray,
    factor: float,
    trial_ids: np.ndarray | None = None,
) -> np.ndarray:
    """Keep a stable share of events/occurrences. ``factor`` >= 1 keeps every row.

    Matches `engine/src/terms.rs::frequency_keep_event` / `frequency_keep_occurrence`:
    uses full 64-bit SplitMix64, allows `[0.0, 1.0]` thinning, and automatically mixes
    `trial_ids` when the same `event_id` repeats across trials so ELT-simulated catalogues
    never wipe out 100% or 0% of a repeated EventID.
    """
    n = int(event_ids.shape[0])
    if n == 0 or factor >= 1.0 - 1e-9:
        return np.ones(n, dtype=bool)
    scaled = max(0.0, min(1.0, float(factor)))
    if scaled <= 0.0:
        return np.zeros(n, dtype=bool)
    threshold = int(round(scaled * 10_000))
    ev = event_ids.astype(np.uint64)
    if trial_ids is not None and _has_cross_trial_event_repeats(trial_ids, ev):
        with np.errstate(over="ignore"):
            key = ev ^ (trial_ids.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15))
        mixed = _splitmix64(key)
    else:
        mixed = _splitmix64(ev)
    return (mixed % np.uint64(10_000)) < np.uint64(threshold)


def thin_losses_for_rules(
    losses: np.ndarray,
    event_ids: np.ndarray,
    rp_ids: np.ndarray,
    rules: list[Any],
    rp_keys: Sequence[str] | None = None,
    trial_ids: np.ndarray | None = None,
) -> np.ndarray:
    """Zero ground-up losses the frequency factor drops. Other region-perils stay."""
    pending: list[tuple[str, float]] = []
    for rule in rules:
        factor = getattr(rule, "frequency_factor", None)
        if factor is None:
            continue
        value = float(factor)
        if value >= 1.0 - 1e-9:
            continue
        key = str(getattr(rule, "region_peril_key", "ALL") or "ALL").upper()
        pending.append((key, value))
    if not pending:
        return losses
    if losses.shape[0] != event_ids.shape[0] or losses.shape[0] != rp_ids.shape[0]:
        return losses
    key_lookup = (
        {str(k).strip().upper(): idx for idx, k in enumerate(rp_keys)}
        if rp_keys is not None
        else RP_TO_ID
    )
    out = np.array(losses, dtype=np.float64, copy=True)
    for key, factor in pending:
        if key == "ALL":
            mask = np.ones(out.shape[0], dtype=bool)
        else:
            rp_id = key_lookup.get(key)
            if rp_id is None:
                continue
            mask = rp_ids == int(rp_id)
        if not np.any(mask):
            continue
        keep = frequency_keep_mask(event_ids, factor, trial_ids=trial_ids)
        out[mask & ~keep] = 0.0
    return out
