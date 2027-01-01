"""Occurrence grouping of a loss table, worked out once and reused.

An occurrence is the set of loss-table rows that share `(trial_id, event_id, day_of_year)`.
Rows of one occurrence can sit in different region-perils (a state-level table grouped into
client regions gives several rows per event). Per-event maths (occurrence terms, filters,
triggers, OEP, frequency edits) acts on the occurrence total, never on a single row.

Occurrences are numbered in trial order, then by day, then by the position of their first row.
Without a day column the key is `(trial_id, event_id)` and the order inside a trial is the
position of the first row.

The Rust kernel holds the same rule in `engine/src/occurrence.rs`.

Trial ids are 1-based. An id below 1, or above the trial count of a per-trial figure, is a
`ValueError`, as in the kernel: such a row belongs to no year.

Key columns (trial, event id, day) must never be edited in place once a table is built: make a
new array instead. `occurrence_index` reuses the grouping of a table it has seen, and it only
looks at a sample of the rows to notice an edit.
"""

from __future__ import annotations

import threading
import weakref
from collections import OrderedDict, deque

import numpy as np


class OccurrenceIndex:
    """Row to occurrence map of one loss table.

    `row_occ` is None when the table is plain: every row is its own occurrence and the rows
    are already in occurrence order. A plain table costs nothing more than the check.
    """

    __slots__ = ("n_rows", "n_occ", "row_occ", "occ_trial", "_sorted_groups", "_trial_runs", "__weakref__")

    def __init__(self, n_rows: int, row_occ: np.ndarray | None, occ_trial: np.ndarray) -> None:
        self.n_rows = int(n_rows)
        self.row_occ = row_occ
        # Zero-based trial index of each occurrence, in occurrence order (so non-decreasing
        # when the trial ids are valid).
        self.occ_trial = occ_trial
        self.n_occ = int(occ_trial.shape[0])
        self._sorted_groups: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
        self._trial_runs: tuple[np.ndarray, np.ndarray] | None = None

    @property
    def is_plain(self) -> bool:
        return self.row_occ is None

    def totals(self, values: np.ndarray) -> np.ndarray:
        """Sum of `values` over the rows of each occurrence, in occurrence order."""
        vals = np.asarray(values, dtype=np.float64)
        if self.row_occ is None:
            return vals
        return np.bincount(self.row_occ, weights=vals, minlength=self.n_occ)

    def per_row(self, occ_values: np.ndarray) -> np.ndarray:
        """Spread one value per occurrence back to its rows."""
        if self.row_occ is None:
            return np.asarray(occ_values)
        return np.asarray(occ_values)[self.row_occ]

    def _runs(self) -> tuple[np.ndarray, np.ndarray]:
        """`(start of each trial's block of occurrences, trial index of that block)`."""
        if self._trial_runs is None:
            t = self.occ_trial
            if t.size == 0:
                starts = np.zeros(0, dtype=np.int64)
            else:
                is_new = np.empty(t.size, dtype=bool)
                is_new[0] = True
                np.not_equal(t[1:], t[:-1], out=is_new[1:])
                starts = np.flatnonzero(is_new)
            self._trial_runs = (starts, t[starts])
        return self._trial_runs

    def _check_trials_fit(self, num_trials: int) -> None:
        if self.n_occ and int(self.occ_trial.max()) >= int(num_trials):
            raise ValueError(
                f"trial_id {int(self.occ_trial.max()) + 1} is outside 1..={int(num_trials)}; "
                "the loss table and its trial count do not match"
            )

    def max_by_trial(self, values: np.ndarray, num_trials: int) -> np.ndarray:
        """Largest occurrence total in each trial (never below zero)."""
        mx = np.zeros(int(num_trials), dtype=np.float64)
        if self.n_occ == 0 or num_trials <= 0:
            return mx
        self._check_trials_fit(num_trials)
        tot = self.totals(values)
        starts, run_trial = self._runs()
        np.maximum.at(mx, run_trial, np.maximum.reduceat(tot, starts))
        return mx

    def count_by_trial(self, num_trials: int) -> np.ndarray:
        """Number of occurrences in each trial."""
        self._check_trials_fit(num_trials)
        return np.bincount(self.occ_trial, minlength=int(num_trials))

    def sorted_groups(self) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        """`(order, starts, grp_idx)` for `np.add.reduceat` users, or None for a plain table.

        `order` lists the rows occurrence by occurrence, `starts` marks where each occurrence
        begins in that order, and `grp_idx` is the occurrence of each position in that order.
        Worked out once per table.
        """
        if self.row_occ is None:
            return None
        if self._sorted_groups is None:
            order = np.argsort(self.row_occ, kind="stable")
            grp_idx = self.row_occ[order]
            starts = np.searchsorted(grp_idx, np.arange(self.n_occ, dtype=np.int64), side="left")
            self._sorted_groups = (order, starts, grp_idx)
        return self._sorted_groups


def build_occurrence_index(
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None = None,
) -> OccurrenceIndex:
    """Group the rows of a loss table into occurrences.

    `event_ids=None` means the caller asks for per-row maths on purpose: every row is its own
    occurrence. `day_of_year=None` groups on `(trial_id, event_id)` only.

    A table sorted by `(trial, day, event id)` (what the loaders write) is handled in one
    pass with no sort. Any other row order is sorted once here.
    """
    t = np.asarray(trial_ids)
    n = int(t.shape[0])
    t0 = t.astype(np.int64) - 1
    if n and int(t0.min()) < 0:
        raise ValueError(f"trial_id {int(t0.min()) + 1} is below 1; trial ids count from 1")
    if event_ids is None or n <= 1:
        return OccurrenceIndex(n, None, t0)
    e = np.asarray(event_ids)
    if e.shape[0] != n:
        raise ValueError(f"event_ids length ({e.shape[0]}) does not match trial_ids length ({n})")
    d = None
    if day_of_year is not None:
        d = np.asarray(day_of_year)
        if d.shape[0] != n:
            raise ValueError(f"day_of_year length ({d.shape[0]}) does not match trial_ids length ({n})")

    # Fast path when rows are already sorted by (trial, event_id) with non-decreasing day within
    # each trial: multi-day occurrences of the same (trial, event_id) are guaranteed adjacent,
    # and the table is already in (trial, min_day, first_row) order.
    t_eq = t[1:] == t[:-1]
    e_gt = e[1:] > e[:-1]
    e_eq = e[1:] == e[:-1]
    same = t_eq & e_eq
    te_after = (t[1:] > t[:-1]) | (t_eq & e_gt)
    day_nondec = True if d is None else bool(((t[1:] > t[:-1]) | (d[1:] >= d[:-1])).all())
    if day_nondec and bool(te_after.all()):
        # Strictly increasing (trial, event_id) and non-decreasing day: one row per occurrence, in order.
        return OccurrenceIndex(n, None, t0)
    if day_nondec and bool((te_after | same).all()):
        # Sorted by (trial, event_id), with multi-row occurrences adjacent and earliest day first.
        is_new = np.empty(n, dtype=bool)
        is_new[0] = True
        np.logical_not(same, out=is_new[1:])
        row_occ = np.cumsum(is_new, dtype=np.int64) - 1
        return OccurrenceIndex(n, row_occ, t0[is_new])

    # General case: group strictly on (trial_id, event_id), never splitting multi-day storms.
    # The stable lexsort keeps the first row of each group in table order at `order[starts]`.
    order = np.lexsort((e, t))
    ts, es = t[order], e[order]
    is_new = np.empty(n, dtype=bool)
    is_new[0] = True
    is_new[1:] = (ts[1:] != ts[:-1]) | (es[1:] != es[:-1])
    starts = np.flatnonzero(is_new)
    grp_sorted = np.cumsum(is_new, dtype=np.int64) - 1
    first_row = order[starts]
    g_trial = t0[first_row]
    # Occurrence order: trial, then earliest day of the occurrence, then first row.
    if d is not None:
        min_day = np.minimum.reduceat(d[order], starts)
        rank_order = np.lexsort((first_row, min_day, g_trial))
    else:
        rank_order = np.lexsort((first_row, g_trial))
    rank = np.empty(starts.shape[0], dtype=np.int64)
    rank[rank_order] = np.arange(starts.shape[0], dtype=np.int64)
    row_occ = np.empty(n, dtype=np.int64)
    row_occ[order] = rank[grp_sorted]
    occ_trial = g_trial[rank_order]
    if starts.shape[0] == n and bool((row_occ == np.arange(n, dtype=np.int64)).all()):
        return OccurrenceIndex(n, None, t0)
    return OccurrenceIndex(n, row_occ, occ_trial)


def uplift_occurrence_rows(
    index: OccurrenceIndex,
    values: np.ndarray,
    factor: float,
    additive_load: float,
) -> np.ndarray:
    """`UPLIFT` node on a loss stream: scale, add the load once per occurrence, floor at zero.

    Each positive row is scaled by `factor`. The additive load belongs to the occurrence, not
    to the row: it is added once and shared across the occurrence's positive rows in proportion
    to their scaled loss (evenly when the scaled losses are all zero). Rows with no positive
    loss become zero and take no share. An occurrence with one row gets
    `max(v * factor + additive_load, 0)`. The Rust kernel holds the same rule in
    `engine/src/occurrence.rs` (`uplift_additive_rows`).
    """
    vals = np.asarray(values, dtype=np.float64)
    live = vals > 0.0
    if additive_load == 0.0 or index.row_occ is None:
        # A plain factor is the same per row and per occurrence, and on a plain table every
        # row is its own occurrence.
        return np.where(live, np.maximum(vals * factor + additive_load, 0.0), 0.0)
    scaled = np.where(live, vals * factor, 0.0)
    total = index.per_row(index.totals(scaled))
    n_live = index.per_row(index.totals(live.astype(np.float64)))
    share = np.where(total > 0.0, scaled / np.where(total > 0.0, total, 1.0), 1.0 / np.maximum(n_live, 1.0))
    return np.where(live, np.maximum(scaled + additive_load * share, 0.0), 0.0)


# One index per table, keyed by the identity of its key columns. A column that is replaced
# gives a new key, and an entry is dropped as soon as any of its columns is freed. The sample
# check catches most columns that were edited in place, not all (see the module text).
#
# The garbage collector can free a column at any moment, also while this very thread is inside
# `with _cache_lock`, and it then runs the column's callback on this thread. So the callback
# must never wait for the lock: it puts the dead column on `_dead` and takes the lock only if
# it is free. Whoever holds the lock next clears `_dead`.
_CACHE_MAX = 16
_cache: "OrderedDict[tuple[int, int, int], tuple[tuple, tuple, OccurrenceIndex]]" = OrderedDict()
_cache_lock = threading.Lock()
_dead: "deque[tuple[tuple[int, int, int], weakref.ref]]" = deque()


def _sample(arr: np.ndarray | None) -> tuple:
    if arr is None:
        return ()
    n = int(arr.shape[0])
    if n == 0:
        return (0,)
    step = max(1, n // 61)
    return (n, arr.dtype.str, arr[::step].tobytes(), arr[-1].item())


def _clear_dead() -> None:
    """Drop the entries whose column was freed. The caller holds `_cache_lock`."""
    while True:
        try:
            key, ref = _dead.popleft()
        except IndexError:
            return
        entry = _cache.get(key)
        # A new table can have been given the same key by now: drop only the dead one's entry.
        if entry is not None and any(r is ref for r in entry[0]):
            del _cache[key]


def _drop(key: tuple[int, int, int], ref: weakref.ref) -> None:
    """A cached column was freed. Never waits (see the note above `_cache`)."""
    _dead.append((key, ref))
    if _cache_lock.acquire(blocking=False):
        try:
            _clear_dead()
        finally:
            _cache_lock.release()


def occurrence_index(
    trial_ids: np.ndarray,
    event_ids: np.ndarray | None,
    day_of_year: np.ndarray | None = None,
) -> OccurrenceIndex:
    """`build_occurrence_index` with a small cache, so a table is grouped once and reused."""
    cols = (trial_ids, event_ids, day_of_year)
    if any(col is not None and not isinstance(col, np.ndarray) for col in cols):
        return build_occurrence_index(trial_ids, event_ids, day_of_year)
    key = (id(trial_ids), id(event_ids), id(day_of_year))
    stamp = (_sample(trial_ids), _sample(event_ids), _sample(day_of_year))
    with _cache_lock:
        _clear_dead()
        hit = _cache.get(key)
        if hit is not None:
            refs, old_stamp, index = hit
            alive = all(r is None or r() is col for r, col in zip(refs, cols))
            if alive and old_stamp == stamp:
                _cache.move_to_end(key)
                return index
            _cache.pop(key, None)
    index = build_occurrence_index(trial_ids, event_ids, day_of_year)
    try:
        refs = tuple(None if col is None else weakref.ref(col, lambda r, k=key: _drop(k, r)) for col in cols)
    except TypeError:
        return index
    with _cache_lock:
        _clear_dead()
        _cache[key] = (refs, stamp, index)
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return index
