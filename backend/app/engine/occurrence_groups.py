"""Occurrence totals for callers that work on whole columns.

Thin calls to `app.engine.occurrences`, which holds the one Python rule for what an
occurrence is: the rows that share (trial_id, event_id, day_of_year).

Anything that is "per event" - an occurrence recovery, the largest event in a year - must act
on the occurrence total, never on a single row.
"""

from __future__ import annotations

import numpy as np

from app.engine.occurrences import OccurrenceIndex
from app.engine.occurrences import occurrence_index as _shared_index


def _index(
    trial_ids: np.ndarray, event_ids: np.ndarray | None, day_of_year: np.ndarray | None
) -> tuple[np.ndarray, OccurrenceIndex]:
    trials = np.asarray(trial_ids)
    n = int(trials.shape[0])
    for what, col in (("Event ids", event_ids), ("Event days", day_of_year)):
        if col is not None and int(np.shape(col)[0]) != n:
            raise ValueError(f"{what} ({int(np.shape(col)[0]):,}) do not line up with the loss rows ({n:,}).")
    return trials, _shared_index(trials, event_ids, day_of_year)


def occurrence_index(
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Number the occurrences of a loss table.

    Returns `(row_group, group_trial_ids)`:
    - `row_group[i]` is the occurrence number of row i (0-based).
    - `group_trial_ids[g]` is the trial id (1-based, as stored) of occurrence g.

    Occurrences are numbered in trial order, then by day, then by their first row. With no
    event ids every row is its own occurrence. With no days the key is (trial, event id).
    """
    trials, index = _index(trial_ids, event_ids, day_of_year)
    row_group = np.arange(index.n_rows, dtype=np.int64) if index.row_occ is None else index.row_occ
    return row_group, (index.occ_trial + 1).astype(trials.dtype)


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
    if int(values.shape[0]) != int(np.shape(trial_ids)[0]):
        raise ValueError(
            f"Losses ({int(values.shape[0]):,}) do not line up with the trial ids ({int(np.shape(trial_ids)[0]):,})."
        )
    trials, index = _index(trial_ids, event_ids, day_of_year)
    totals = index.totals(values)
    # A plain table hands back the input itself: give the caller its own array.
    return (index.occ_trial + 1).astype(trials.dtype), totals.copy() if totals is values else totals


def largest_occurrence_by_trial(
    losses: np.ndarray,
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None,
    num_trials: int,
) -> np.ndarray:
    """Largest occurrence total in each trial, never below zero. A trial with no rows is 0.

    A trial id outside `1..=num_trials` is a `ValueError`.
    """
    _trials, index = _index(trial_ids, event_ids, day_of_year)
    return index.max_by_trial(np.asarray(losses, dtype=np.float64), max(int(num_trials), 0))
