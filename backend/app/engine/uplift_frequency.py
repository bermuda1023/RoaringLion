"""Deterministic event thinning for a Pareto frequency factor.

The uplift kernel scales severity. It cannot add events, so a fitted frequency
below 1 thins ground-up losses by event id. The same hash is used in the
layer-EL fit and in the live adjusted view, so the two stay aligned.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np

from app.engine.sim_generator import RP_TO_ID


def frequency_keep_mask(event_ids: np.ndarray, factor: float) -> np.ndarray:
    """Keep a stable share of events. ``factor`` >= 1 keeps every row."""
    n = int(event_ids.shape[0])
    if n == 0 or factor >= 1.0 - 1e-9:
        return np.ones(n, dtype=bool)
    scaled = max(0.05, min(1.0, float(factor)))
    threshold = int(round(scaled * 10_000))
    mixed = (event_ids.astype(np.uint64) * np.uint64(2654435761)) & np.uint64(0xFFFFFFFF)
    return (mixed % np.uint64(10_000)) < np.uint64(threshold)


def thin_losses_for_rules(
    losses: np.ndarray,
    event_ids: np.ndarray,
    rp_ids: np.ndarray,
    rules: list[Any],
    rp_keys: Sequence[str] | None = None,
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
        keep = frequency_keep_mask(event_ids, factor)
        out[mask & ~keep] = 0.0
    return out
