"""Group loss-table rows into occurrences.

An occurrence is the set of rows that share (trial_id, event_id, day_of_year).
Rows of one occurrence can sit in different region-perils (one storm hitting
three states is three rows). Anything that is "per event" - an occurrence
recovery, the largest event in a year - must act on the occurrence total,
never on a single row.

The same event_id on two different days in one trial is two occurrences.
"""

from __future__ import annotations

import numpy as np


def occurrence_index(
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Number the occurrences of a loss table.

    Returns `(row_group, group_trial_ids)`:
    - `row_group[i]` is the occurrence number of row i (0-based).
    - `group_trial_ids[g]` is the trial id (as stored, normally 1-based) of occurrence g.

    Occurrences are numbered in (trial, day, event id) order. With no event ids
    every row is its own occurrence. With no days the key is (trial, event id).
    """
    trials = np.asarray(trial_ids)
    n = int(trials.shape[0])
    if n == 0:
        return np.zeros(0, dtype=np.int64), trials[:0].copy()
    if event_ids is None:
        return np.arange(n, dtype=np.int64), trials.copy()
    events = np.asarray(event_ids)
    if int(events.shape[0]) != n:
        raise ValueError(f"Event ids ({int(events.shape[0]):,}) do not line up with the loss rows ({n:,}).")
    if day_of_year is None:
        days = np.zeros(n, dtype=np.int64)
    else:
        days = np.asarray(day_of_year)
        if int(days.shape[0]) != n:
            raise ValueError(f"Event days ({int(days.shape[0]):,}) do not line up with the loss rows ({n:,}).")
    if n == 1:
        return np.zeros(1, dtype=np.int64), trials.copy()

    def _new_flags(t: np.ndarray, d: np.ndarray, e: np.ndarray) -> np.ndarray:
        flags = np.empty(n, dtype=bool)
        flags[0] = True
        flags[1:] = (t[1:] != t[:-1]) | (d[1:] != d[:-1]) | (e[1:] != e[:-1])
        return flags

    # Loaders sort by (trial, day, event id). When the table is already in that order,
    # rows of one occurrence sit next to each other and no sort is needed.
    t_up = trials[1:] > trials[:-1]
    t_eq = trials[1:] == trials[:-1]
    d_up = days[1:] > days[:-1]
    d_eq = days[1:] == days[:-1]
    in_order = bool(np.all(t_up | (t_eq & (d_up | (d_eq & (events[1:] >= events[:-1]))))))
    if in_order:
        is_new = _new_flags(trials, days, events)
        return np.cumsum(is_new) - 1, trials[is_new]

    order = np.lexsort((events, days, trials))
    ts = trials[order]
    is_new = _new_flags(ts, days[order], events[order])
    row_group = np.empty(n, dtype=np.int64)
    row_group[order] = np.cumsum(is_new) - 1
    return row_group, ts[is_new]


def occurrence_totals(
    losses: np.ndarray,
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """One total per occurrence: `(group_trial_ids, group_loss)`.

    Row losses are added as they are (a negative row offsets a positive row of the
    same occurrence). The caller decides what to do with a negative total.
    """
    values = np.asarray(losses, dtype=np.float64)
    trials = np.asarray(trial_ids)
    if int(values.shape[0]) != int(trials.shape[0]):
        raise ValueError(
            f"Losses ({int(values.shape[0]):,}) do not line up with the trial ids ({int(trials.shape[0]):,})."
        )
    row_group, group_trials = occurrence_index(trials, event_ids, day_of_year)
    if int(group_trials.shape[0]) == int(values.shape[0]):
        # Nothing is split. Still return the totals in occurrence order.
        out = np.empty_like(values)
        out[row_group] = values
        return group_trials, out
    totals = np.bincount(row_group, weights=values, minlength=int(group_trials.shape[0])).astype(np.float64)
    return group_trials, totals


def largest_occurrence_by_trial(
    losses: np.ndarray,
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None,
    num_trials: int,
) -> np.ndarray:
    """Largest occurrence total in each trial. A trial with no rows is 0."""
    n = max(int(num_trials), 0)
    out = np.zeros(n, dtype=np.float64)
    group_trials, totals = occurrence_totals(losses, trial_ids, event_ids, day_of_year)
    if totals.size == 0 or n == 0:
        return out
    idx = group_trials.astype(np.int64) - 1
    ok = (idx >= 0) & (idx < n)
    if not bool(np.all(ok)):
        idx = idx[ok]
        totals = totals[ok]
    if idx.size == 0:
        return out
    # Start from -inf so a trial whose only occurrence is negative keeps that value,
    # then put empty trials back to 0.
    best = np.full(n, -np.inf, dtype=np.float64)
    np.maximum.at(best, idx, totals)
    seen = np.isfinite(best)
    out[seen] = best[seen]
    return out
