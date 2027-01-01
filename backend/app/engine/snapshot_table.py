"""The loss table that a portfolio snapshot sits on.

A snapshot is the event losses of our own book, one value per row of a loss table. Most of
the book is priced on the master table, so most of a snapshot sits on the master's rows. A
programme priced on its own table can hold events the master does not have. Those rows are
kept as rows of their own behind the master's rows, each with its own trial, event, day and
region, so different storms of one year never end up on one row.

`PortfolioSnapshot` is the `(event losses, hash)` pair every snapshot resolver returns, plus
the table those losses sit on. `align_snapshot_inputs` is what a programme fed by a snapshot
uses: it is priced on the snapshot's rows, not on its own loss table.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import numpy as np

from app.engine.sim_generator import YeltTable, rp_keys_for
from app.services.lineage import canonical_hash


@dataclass
class SnapshotTable(YeltTable):
    """Master rows first, then the rows the master does not have. `base` is the master."""

    base: YeltTable | None = field(default=None)


class PortfolioSnapshot(tuple):
    """`(event losses, content hash)`, with the loss table the losses line up with."""

    table: YeltTable

    def __new__(cls, events: np.ndarray, content_hash: str, table: YeltTable) -> "PortfolioSnapshot":
        self = super().__new__(cls, (events, content_hash))
        self.table = table
        return self


class EventMap(dict):
    """Node id to event losses, when those losses sit on another table than the one passed in."""

    table: YeltTable | None = None


def with_event_table(events: dict[str, np.ndarray], table: YeltTable | None) -> dict[str, np.ndarray]:
    if table is None:
        return events
    out = EventMap(events)
    out.table = table
    return out


def event_table(events: Any, default: YeltTable) -> YeltTable:
    """Loss table that the rows of an event map belong to."""
    table = getattr(events, "table", None)
    return default if table is None else table


def same_rows(a: YeltTable, b: YeltTable) -> bool:
    """True when row i of both tables is the same trial, event, day and region."""
    if a is b:
        return True
    if len(a.trial_ids) != len(b.trial_ids) or int(a.num_trials) != int(b.num_trials):
        return False
    return (
        np.array_equal(a.trial_ids, b.trial_ids)
        and np.array_equal(a.event_ids, b.event_ids)
        and np.array_equal(a.day_of_year, b.day_of_year)
        and np.array_equal(a.rp_ids, b.rp_ids)
        and rp_keys_for(a) == rp_keys_for(b)
    )


class RowUnion:
    """Collects rows of other tables behind the rows of a base table, on one key list."""

    def __init__(self, base: YeltTable) -> None:
        self.base = base
        self.keys = list(rp_keys_for(base))
        self._key_id = {key: idx for idx, key in enumerate(self.keys)}
        self._parts: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []
        self.size = len(base.trial_ids)

    def register_keys(self, table: YeltTable) -> None:
        """Register every region-peril key of `table` in this union's key list (even if 0 loss)."""
        for key in rp_keys_for(table):
            if key not in self._key_id:
                self._key_id[key] = len(self.keys)
                self.keys.append(key)

    def key_ids(self, table: YeltTable, rows: np.ndarray | slice) -> np.ndarray:
        """Region-peril ids of the chosen rows in this union's key list. Unknown ids become -1."""
        raw = table.rp_ids[rows]
        keys = rp_keys_for(table)
        if keys == self.keys[: len(keys)]:
            return raw
        lut = np.empty(len(keys) + 1, dtype=np.int32)
        for idx, key in enumerate(keys):
            mapped = self._key_id.get(key)
            if mapped is None:
                mapped = len(self.keys)
                self.keys.append(key)
                self._key_id[key] = mapped
            lut[idx] = mapped
        lut[len(keys)] = -1
        return lut[np.where((raw >= 0) & (raw < len(keys)), raw, len(keys))]

    def add(self, table: YeltTable, rows: np.ndarray | slice) -> slice:
        """Append rows of `table`. Returns where they sit in the union."""
        rp = self.key_ids(table, rows)
        start = self.size
        self._parts.append((table.trial_ids[rows], table.event_ids[rows], table.day_of_year[rows], rp))
        self.size += len(rp)
        return slice(start, self.size)

    def place(self, table: YeltTable, rows: slice, behind: int) -> slice | np.ndarray:
        """Where rows of `table` sit in the union. A row held from row `behind` on is used again.

        The two views of one book add nearly the same rows. Holding them twice doubles the memory.
        """
        from app.services.portfolio_snapshot import _row_key_hash

        def keys(cols: list[np.ndarray]) -> np.ndarray:
            return _row_key_hash(SimpleNamespace(trial_ids=cols[0], event_ids=cols[1], day_of_year=cols[2]), cols[3], slice(None))

        base = self.base
        parts = [(base.trial_ids[behind:], base.event_ids[behind:], base.day_of_year[behind:], base.rp_ids[behind:])]
        size = len(base.trial_ids)
        for part in self._parts:
            if size >= behind:
                parts.append(part)
            size += len(part[0])
        new = [table.trial_ids[rows], table.event_ids[rows], table.day_of_year[rows], self.key_ids(table, rows)]
        held = [np.concatenate(cols) for cols in zip(*parts)]
        if all(np.array_equal(have, want) for have, want in zip(held, new)):
            return slice(behind, self.size)
        if not len(held[0]):
            return self.add(table, rows)
        held_keys, new_keys = keys(held), keys(new)
        order = np.argsort(held_keys, kind="stable")
        pos = np.searchsorted(held_keys, new_keys, side="left", sorter=order)
        hit = order[np.minimum(pos, len(order) - 1)]
        found = np.ones(len(hit), dtype=bool)
        for have, want in zip(held, new):
            found &= have[hit] == want
        spots = behind + hit
        left = np.flatnonzero(~found)
        if left.size:
            spots[left] = np.arange(self.size, self.size + left.size)
            self._parts.append((new[0][left], new[1][left], new[2][left], new[3][left]))
            self.size += int(left.size)
        return spots

    def table(self, losses: np.ndarray, content_hash: str) -> YeltTable:
        """The union as a loss table. Columns are not copied when nothing was added."""
        base = self.base

        def joined(first: np.ndarray, col: int, dtype: Any) -> np.ndarray:
            if not self._parts:
                return first.astype(dtype, copy=False)
            return np.concatenate([first, *(p[col] for p in self._parts)], dtype=dtype, casting="unsafe")

        return SnapshotTable(
            # An id of its own, so a worker is sent these rows and not a reference to the master.
            sim_set_id=f"{base.sim_set_id}+snapshot",
            name=base.name,
            event_catalog_id=base.event_catalog_id,
            num_trials=int(base.num_trials),
            currency=base.currency,
            trial_ids=joined(base.trial_ids, 0, np.uint32),
            event_ids=joined(base.event_ids, 1, np.uint64),
            day_of_year=joined(base.day_of_year, 2, np.uint16),
            rp_ids=joined(base.rp_ids, 3, np.int32),
            losses=losses,
            content_hash=content_hash,
            region_peril_keys=list(self.keys),
            base=base,
        )


def add_to_snapshot(
    snapshot: tuple[np.ndarray, str],
    master: YeltTable,
    events: np.ndarray,
    table: YeltTable,
    content_hash: str,
) -> PortfolioSnapshot:
    """A snapshot plus one more programme, whose `events` sit on `table`."""
    base_events = np.asarray(snapshot[0], dtype=np.float64)
    base_table = getattr(snapshot, "table", None) or master
    values = np.asarray(events, dtype=np.float64)
    if len(values) != len(table.trial_ids) or len(base_events) != len(base_table.trial_ids):
        raise ValueError("A programme's event losses do not line up with its loss table.")
    if same_rows(table, base_table):
        return PortfolioSnapshot(base_events + values, content_hash, base_table)
    rows = np.flatnonzero(values)
    if rows.size == 0:
        return PortfolioSnapshot(base_events, content_hash, base_table)
    _require_book_years(table, base_table)
    union = RowUnion(base_table)
    union.add(table, rows)
    merged = union.table(
        np.concatenate([base_table.losses, np.zeros(rows.size)]),
        canonical_hash({"snapshot_rows": content_hash}),
    )
    # Keep the real master as the base, so its rows stay recognisable.
    merged.base = getattr(base_table, "base", None) or base_table
    return PortfolioSnapshot(np.concatenate([base_events, values[rows]]), content_hash, merged)


def _require_book_years(table: YeltTable, master: YeltTable) -> None:
    if int(table.num_trials) != int(master.num_trials):
        raise ValueError(
            f"Loss table '{table.name or table.sim_set_id}' has {int(table.num_trials):,} years and the book "
            f"has {int(master.num_trials):,}. They cannot be added. Use the table's book view."
        )


def align_snapshot_inputs(
    programme: Any,
    yelt: YeltTable,
    views: list[Any],
    industry_yelt: YeltTable | None,
    resolver: Callable[[Any, Any], tuple[np.ndarray, str]],
) -> tuple[YeltTable, YeltTable | None, Callable[[Any, Any], tuple[np.ndarray, str]]]:
    """Put a snapshot-fed programme and its snapshots on one set of rows.

    Returns `(table, industry table, resolver)`. A snapshot-fed programme reads our book, so
    it is priced on the book's rows. Its own loss table is used only when a loss source in
    its graph feeds something, and then its rows are added to the book's rows.
    `table is yelt` means nothing had to change.
    """
    from app.models.enums import NodeType
    from app.services.portfolio_snapshot import scope_from_params

    graph = programme.graph
    scopes = {}
    for node in graph.nodes:
        if node.node_type == NodeType.PORTFOLIO_ROLLUP:
            scope = scope_from_params(
                node.params,
                as_of_fallback=programme.portfolio_snapshot_date,
                exclude_programme_id=programme.programme_id,
            )
            scopes[scope.cache_token()] = scope
    snaps = {(token, view.value): resolver(scope, view) for token, scope in scopes.items() for view in views}

    def serve(aligned: dict[tuple[str, str], tuple[np.ndarray, str]]):
        def _resolve(scope: Any, view: Any) -> tuple[np.ndarray, str]:
            hit = aligned.get((scope.cache_token(), view.value))
            return hit if hit is not None else resolver(scope, view)

        return _resolve

    tables: dict[int, YeltTable] = {}
    for snap in snaps.values():
        table = getattr(snap, "table", None)
        if table is None:
            # A bare vector is taken to line up with the programme's table.
            table = yelt
        if len(snap[0]) != len(table.trial_ids):
            raise ValueError(
                f"The portfolio snapshot ({len(snap[0]):,} values) does not line up with its loss table "
                f"({len(table.trial_ids):,} rows)."
            )
        tables[id(table)] = table
    if all(same_rows(table, yelt) for table in tables.values()):
        return yelt, industry_yelt, serve(snaps)

    first = next(iter(tables.values()))
    base = getattr(first, "base", None) or first
    n_base = len(base.trial_ids)
    fed = {edge.target for edge in graph.edges}
    feeds = {edge.source for edge in graph.edges}
    quiet = {NodeType.PORTFOLIO_ROLLUP, NodeType.PRICING_OUTPUT, NodeType.YELT_OUTPUT, NodeType.EP_OUTPUT}
    if industry_yelt is not None:
        quiet.add(NodeType.INDUSTRY_INDEX_SOURCE)
    needs_own = len(yelt.trial_ids) > 0 and any(
        node.node_id not in fed
        and node.node_type not in quiet
        and (node.node_id in feeds or node.node_type != NodeType.LOSS_SOURCE)
        for node in graph.nodes
    )

    own_on_base = same_rows(yelt, base)
    # Without rows of its own to add, the programme sits on the rows of the first snapshot as they are.
    start = base if needs_own and not own_on_base else first
    union = RowUnion(start)
    own_rows: slice | None = None
    if own_on_base:
        own_rows = slice(0, n_base)
    elif needs_own:
        if int(yelt.num_trials) != int(base.num_trials):
            raise ValueError(
                f"This programme reads both the portfolio snapshot and its own loss table "
                f"'{yelt.name or yelt.sim_set_id}'. The book has {int(base.num_trials):,} years and the table "
                f"has {int(yelt.num_trials):,}, so they cannot be priced together. Disconnect the loss source, "
                "or use a loss table with the book's number of years."
            )
        own_rows = union.add(yelt, slice(None))
    behind = n_base if start is first else union.size
    spots: dict[int, slice | np.ndarray] = {}
    for key, table in tables.items():
        table_base = getattr(table, "base", None) or table
        if not same_rows(table_base, base):
            raise ValueError("The portfolio snapshots of this programme sit on different master loss tables.")
        spots[key] = union.place(table, slice(n_base, None), behind) if table is not table_base else slice(n_base, n_base)

    losses = np.zeros(union.size, dtype=np.float64)
    if own_rows is not None:
        losses[own_rows] = yelt.losses
    table_out = union.table(
        losses,
        canonical_hash({
            "base": base.content_hash,
            "own": yelt.content_hash if own_rows is not None else "",
            "snapshots": sorted(str(snap[1]) for snap in snaps.values()),
        }),
    )
    table_out.base = base  # the real master, so its rows stay recognisable
    # The book snapshot is converted on its own. This is the currency of the programme's own rows.
    table_out.currency = yelt.currency
    if own_rows is not None:
        table_out.peril_vendor_map = yelt.peril_vendor_map
        if yelt.group_losses:
            padded = {}
            for name, values in yelt.group_losses.items():
                padded[name] = np.zeros(union.size, dtype=np.float64)
                padded[name][own_rows] = values
            table_out.group_losses = padded

    industry_out = industry_yelt
    if industry_yelt is not None and any(n.node_type == NodeType.INDUSTRY_INDEX_SOURCE for n in graph.nodes):
        # The index must sit on the same rows as `table_out` without clobbering its own
        # (event_id, day_of_year, rp_id) structure. If `industry_yelt` matches the base or own
        # slice row-for-row, pad it onto `table_out`; otherwise append its rows to `union` so
        # dual-trigger (PORTFOLIO_ROLLUP + INDUSTRY_INDEX_SOURCE) graphs never crash or mix RPs.
        at = own_rows if own_rows is not None else slice(0, n_base)
        same_layout = (
            len(industry_yelt.trial_ids) == len(table_out.trial_ids[at])
            and np.array_equal(industry_yelt.trial_ids, table_out.trial_ids[at])
            and np.array_equal(industry_yelt.event_ids, table_out.event_ids[at])
            and np.array_equal(industry_yelt.day_of_year, table_out.day_of_year[at])
        )
        if same_layout:
            ind_losses = np.zeros(union.size, dtype=np.float64)
            ind_losses[at] = industry_yelt.losses
            ind_rp = np.full(union.size, -1, dtype=np.int32)
            ind_rp[at] = union.key_ids(industry_yelt, slice(None))
            # Refresh table_out.region_peril_keys in case industry_yelt added keys.
            table_out.region_peril_keys = list(union.keys)
            industry_out = replace(
                industry_yelt,
                trial_ids=table_out.trial_ids,
                event_ids=table_out.event_ids,
                day_of_year=table_out.day_of_year,
                rp_ids=ind_rp,
                losses=ind_losses,
                region_peril_keys=list(union.keys),
            )
        elif int(industry_yelt.num_trials) == int(base.num_trials):
            ind_slice = union.add(industry_yelt, slice(None))
            losses = np.concatenate([losses, np.zeros(len(industry_yelt.losses), dtype=np.float64)])
            table_out = union.table(
                losses,
                canonical_hash({
                    "base": base.content_hash,
                    "own": yelt.content_hash if own_rows is not None else "",
                    "ind": industry_yelt.content_hash,
                    "snapshots": sorted(str(snap[1]) for snap in snaps.values()),
                }),
            )
            table_out.base = base
            table_out.currency = yelt.currency
            if own_rows is not None:
                table_out.peril_vendor_map = yelt.peril_vendor_map
                if yelt.group_losses:
                    padded = {}
                    for name, values in yelt.group_losses.items():
                        padded[name] = np.zeros(union.size, dtype=np.float64)
                        padded[name][own_rows] = values
                    table_out.group_losses = padded
            ind_losses = np.zeros(union.size, dtype=np.float64)
            ind_losses[ind_slice] = industry_yelt.losses
            industry_out = replace(
                industry_yelt,
                trial_ids=table_out.trial_ids,
                event_ids=table_out.event_ids,
                day_of_year=table_out.day_of_year,
                rp_ids=table_out.rp_ids,
                losses=ind_losses,
                region_peril_keys=list(union.keys),
            )

    aligned: dict[tuple[str, str], tuple[np.ndarray, str]] = {}
    for key, snap in snaps.items():
        values = np.asarray(snap[0], dtype=np.float64)
        table = getattr(snap, "table", None)
        spot = spots[id(table if table is not None else yelt)]
        if isinstance(spot, slice) and spot.stop == len(values) == union.size:
            aligned[key] = (values, snap[1])  # already on these rows
            continue
        out = np.zeros(union.size, dtype=np.float64)
        out[:n_base] = values[:n_base]
        np.add.at(out, spot, values[n_base:])  # two rows of one key can share a spot
        aligned[key] = (out, snap[1])
    return table_out, industry_out, serve(aligned)


def build_master_peak_event_lookup(
    master_trials: np.ndarray,
    master_events: np.ndarray,
    master_days: np.ndarray,
    master_rps: np.ndarray,
    master_losses: np.ndarray,
) -> dict[tuple[int, int], tuple[int, int]]:
    """Map `(trial_id, rp_id) -> (peak_event_id, peak_day_of_year)` for active master rows.

    Used by Option 3A (`C-07`) cross-vendor peak-event pairing: only `(trial_id, rp_id)` pairs
    where the master book actually carries positive loss enter this lookup, so within-catalogue
    secondary-vendor deals without an active master deal in that `(trial, rp)` keep their exact
    native event IDs untouched.
    """
    nz = np.flatnonzero(np.abs(master_losses) > 1e-12)
    if nz.size == 0:
        return {}
    t = master_trials[nz]
    e = master_events[nz]
    d = master_days[nz]
    r = master_rps[nz]
    v = np.abs(master_losses[nz])
    # Group by (trial, rp, event) to get total event loss per (trial, rp), then pick the peak event.
    order = np.lexsort((e, r, t))
    ts, rs, es, ds, vs = t[order], r[order], e[order], d[order], v[order]
    is_new = np.empty(ts.size, dtype=bool)
    is_new[0] = True
    is_new[1:] = (ts[1:] != ts[:-1]) | (rs[1:] != rs[:-1]) | (es[1:] != es[:-1])
    starts = np.flatnonzero(is_new)
    ev_tot = np.add.reduceat(vs, starts)
    ev_t = ts[starts]
    ev_r = rs[starts]
    ev_e = es[starts]
    ev_d = np.minimum.reduceat(ds, starts)
    # Pick the largest `ev_tot` per (trial, rp) (sorted by (trial, rp) already).
    tr_new = np.empty(ev_t.size, dtype=bool)
    tr_new[0] = True
    tr_new[1:] = (ev_t[1:] != ev_t[:-1]) | (ev_r[1:] != ev_r[:-1])
    tr_starts = np.flatnonzero(tr_new)
    tr_ends = np.append(tr_starts[1:], ev_t.size)
    out: dict[tuple[int, int], tuple[int, int]] = {}
    for s, end in zip(tr_starts.tolist(), tr_ends.tolist()):
        best = s if end - s == 1 else s + int(np.argmax(ev_tot[s:end]))
        out[(int(ev_t[best]), int(ev_r[best]))] = (int(ev_e[best]), int(ev_d[best]))
    return out


def pair_cross_vendor_peak_events(
    trials: np.ndarray,
    events: np.ndarray,
    days: np.ndarray,
    rps: np.ndarray,
    losses: np.ndarray,
    master_peaks: dict[tuple[int, int], tuple[int, int]],
) -> tuple[np.ndarray, np.ndarray]:
    """Option 3A (`C-07`): pair a cross-vendor table's peak event in each `(trial, rp)` with master's.

    Returns `(paired_events, paired_days)`. Only the single peak event of this deal inside each
    `(trial, rp)` that also has an active master peak is re-tagged to master's `(event_id, day)`.
    Smaller secondary storms in the same trial keep their native event IDs so multi-event counts
    and 2nd-event terms stay intact.
    """
    if not master_peaks or trials.size == 0:
        return events, days
    v = np.abs(losses)
    order = np.lexsort((events, rps, trials))
    ts, rs, es, vs = trials[order], rps[order], events[order], v[order]
    is_new = np.empty(ts.size, dtype=bool)
    is_new[0] = True
    is_new[1:] = (ts[1:] != ts[:-1]) | (rs[1:] != rs[:-1]) | (es[1:] != es[:-1])
    starts = np.flatnonzero(is_new)
    ends = np.append(starts[1:], ts.size)
    ev_tot = np.add.reduceat(vs, starts)
    ev_t = ts[starts]
    ev_r = rs[starts]

    tr_new = np.empty(ev_t.size, dtype=bool)
    tr_new[0] = True
    tr_new[1:] = (ev_t[1:] != ev_t[:-1]) | (ev_r[1:] != ev_r[:-1])
    tr_starts = np.flatnonzero(tr_new)
    tr_ends = np.append(tr_starts[1:], ev_t.size)

    new_events: np.ndarray | None = None
    new_days: np.ndarray | None = None
    for s, end in zip(tr_starts.tolist(), tr_ends.tolist()):
        hit = master_peaks.get((int(ev_t[s]), int(ev_r[s])))
        if hit is None:
            continue
        best = s if end - s == 1 else s + int(np.argmax(ev_tot[s:end]))
        m_ev, m_day = hit
        if new_events is None:
            new_events = events.copy()
            new_days = days.copy()
        row_slice = order[starts[best] : ends[best]]
        new_events[row_slice] = m_ev
        new_days[row_slice] = m_day
    if new_events is None or new_days is None:
        return events, days
    return new_events, new_days
