"""Map native YELTs onto the 100,000-year book clock and the master catalogue.

Standalone pricing always keeps the uploaded native table so deal EL, OEP, and
AEP stay exact. The book view is a separate Parquet file used for portfolio UNL
and retro roll-up.

How a table gets onto the book years (`map_cross_vendor_to_master`):

- One vendor catalogue has ONE native-year to book-year map (`build_book_year_map`).
  Every table on that catalogue is moved with it, so the same native year, and with
  it the same events, lands in the same book year for every deal.
- Whole native years move. An occurrence (rows sharing trial, event id and day) is
  never split, and the table's own annual-loss distribution is unchanged.
- When N divides 100,000 each native year is used 100000/N times. When it does not,
  years are taken evenly along the ranking of annual loss (each year floor or
  floor + 1 times) and each region-peril is scaled once so its AAL equals native, if that
  takes a factor within `REGION_SCALE_TOLERANCE` of 1. A region hit in a few years only would
  need more; it keeps its loss sizes and its AAL drift is reported (`region_scaling`).
- Region-perils that share an occurrence form a link group. A link group with a
  master match is tied to the master's annual loss by a Gaussian copula at one rho
  (the loss-weighted average of its keys' settings, default 0.70). Groups with no
  master match are not tied.
- When the map has more than one tie to hold (several link groups, or several tables
  that rank the years differently), all ties are drawn together (`_joint_year_match`).
  What a table really got is measured afterwards (`achievedRho` in the report).

`map_to_book_view` is the older single-table mapper. The product path only reaches
it for tables that are already at book length, which it returns as they are.
"""

from __future__ import annotations

import hashlib
import math
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Callable, Sequence

import numpy as np
import roaring_lion_engine as rle

from app.engine.sim_generator import YeltTable, rp_keys_for
from app.services.currency import fx_rate, is_known_currency
from app.services.lineage import canonical_hash

BOOK_TRIALS = 100_000
BOOK_ID_SUFFIX = "-b100k"
DEFAULT_OVERLAP_RHO = 0.70
# Largest change of loss size accepted to keep a region-peril's AAL exact (see
# `region_scaling`). `REGION_SCALE_TOLERANCE` in engine/src/copula.rs is the same number.
REGION_SCALE_TOLERANCE = 0.02
# Part of the signature of a stored book view: views made by another scaling rule are rebuilt.
REGION_SCALE_RULE = f"factor-within-{REGION_SCALE_TOLERANCE:g}-else-keep-loss-sizes"
# Catalogue id of a table merged from parts that were first put on the book years. Its trials are
# book years already, so it must not be mapped again.
BOOK_CLOCK_CATALOG_ID = "BOOK_YEARS_COMPOSITE"


def book_sim_set_id(native_id: str) -> str:
    sid = (native_id or "").strip()
    if sid.endswith(BOOK_ID_SUFFIX):
        return sid
    return f"{sid}{BOOK_ID_SUFFIX}"


def is_book_sim_set_id(sim_set_id: str) -> bool:
    return (sim_set_id or "").endswith(BOOK_ID_SUFFIX)


def annual_losses(table: YeltTable) -> np.ndarray:
    out = np.zeros(int(table.num_trials), dtype=np.float64)
    if table.losses.size:
        np.add.at(out, table.trial_ids.astype(np.int64) - 1, table.losses)
    return out


def _peril_suffix(rp_key: str) -> str:
    parts = (rp_key or "").strip().upper().split("-")
    return parts[-1] if parts else ""


def _occurrence_sorted(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    day_of_year: np.ndarray | None,
) -> bool:
    """True when rows are ordered so that all rows of one occurrence sit next to each other.

    With days: ordered by (trial, day, event id), the order product loaders write.
    Without days: ordered by (trial, event id).
    """
    if trial_ids.size <= 1:
        return True
    t0, t1 = trial_ids[:-1], trial_ids[1:]
    e_ok = event_ids[1:] >= event_ids[:-1]
    if day_of_year is None:
        return bool(np.all((t1 > t0) | ((t1 == t0) & e_ok)))
    d0, d1 = day_of_year[:-1], day_of_year[1:]
    return bool(np.all((t1 > t0) | ((t1 == t0) & ((d1 > d0) | ((d1 == d0) & e_ok)))))


def _event_connected_rp_groups(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    rp_ids: np.ndarray,
    unique_rp_ids: list[int],
    day_of_year: np.ndarray | None = None,
) -> list[list[int]]:
    """Group `rp_ids` that ever share an occurrence into connected sets.

    An occurrence is the set of rows that share `(trial_id, event_id, day_of_year)`
    (`(trial_id, event_id)` when no days are given). Two region-perils are in one
    set when some occurrence has rows in both, directly or through a chain.

    The row scan is done in NumPy. Only the distinct region-peril pairs (at most
    R x R) go through the small Python union loop, so the cost does not grow with
    the number of rows that cross regions.
    """
    if len(unique_rp_ids) <= 1 or trial_ids.size <= 1:
        return [[rp] for rp in unique_rp_ids]

    parent = {rp: rp for rp in unique_rp_ids}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    if _occurrence_sorted(trial_ids, event_ids, None):
        t_s, e_s, r_s = trial_ids, event_ids, rp_ids
    else:
        order = np.lexsort((event_ids, trial_ids))
        t_s = trial_ids[order]
        e_s = event_ids[order]
        r_s = rp_ids[order]

    # Rule 2: occurrences group strictly on (trial_id, event_id), so a multi-day event links its regions.
    cross = (t_s[1:] == t_s[:-1]) & (e_s[1:] == e_s[:-1]) & (r_s[1:] != r_s[:-1])
    cross_pos = np.flatnonzero(cross)
    if cross_pos.size > 0:
        uniq = np.asarray(unique_rp_ids, dtype=np.int64)
        n_rp = int(uniq.size)
        left = r_s[cross_pos].astype(np.int64)
        right = r_s[cross_pos + 1].astype(np.int64)
        li = np.minimum(np.searchsorted(uniq, left), n_rp - 1)
        ri = np.minimum(np.searchsorted(uniq, right), n_rp - 1)
        known = (uniq[li] == left) & (uniq[ri] == right)
        codes = li[known] * n_rp + ri[known]
        if n_rp <= 4096:
            seen = np.zeros(n_rp * n_rp, dtype=bool)
            seen[codes] = True
            pair_codes = np.flatnonzero(seen)
        else:
            pair_codes = np.unique(codes)
        for code in pair_codes.tolist():
            _union(int(uniq[code // n_rp]), int(uniq[code % n_rp]))

    groups: dict[int, list[int]] = {}
    for rp in unique_rp_ids:
        groups.setdefault(_find(rp), []).append(rp)
    return [sorted(members) for _, members in sorted(groups.items())]


def _seed_for(*parts: str) -> int:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _year_spans(trial_ids: np.ndarray, num_trials: int) -> tuple[np.ndarray, np.ndarray]:
    starts = np.searchsorted(trial_ids, np.arange(1, num_trials + 1), side="left")
    ends = np.searchsorted(trial_ids, np.arange(1, num_trials + 1), side="right")
    return starts.astype(np.int64), ends.astype(np.int64)


def iman_conover_sources(
    source_annual: np.ndarray,
    target_annual: np.ndarray,
    *,
    rho: float = 1.0,
    seed: int = 1,
) -> np.ndarray:
    """Return, for each destination year, the source-year index to place there.

    rho=1 follows the target rank. 0 < rho < 1 mixes Van der Waerden normal
    scores of the target with independent Gaussian noise. rho=0 is an
    independent permutation (used for non-overlapping perils).
    """
    n = int(len(source_annual))
    if n == 0:
        return np.zeros(0, dtype=np.int32)
    if hasattr(rle, "iman_conover_sources_rust"):
        src_arr = np.ascontiguousarray(source_annual, dtype=np.float64)
        tgt_arr = np.ascontiguousarray(target_annual, dtype=np.float64)
        return np.ascontiguousarray(
            rle.iman_conover_sources_rust(src_arr, tgt_arr, float(rho), int(seed) & 0xFFFFFFFFFFFFFFFF),
            dtype=np.int32,
        )
    src_order = np.argsort(source_annual, kind="stable")
    mix = float(np.clip(rho, 0.0, 1.0))
    if mix >= 1.0 - 1e-12:
        score = np.asarray(target_annual if len(target_annual) == n else np.arange(n), dtype=np.float64)
    elif mix <= 1e-12 or len(target_annual) != n:
        rng = np.random.default_rng(seed)
        score = rng.standard_normal(n)
    else:
        rng = np.random.default_rng(seed)
        # Random tie-break prevents zero-loss years from clustering by trial number.
        tie_noise = rng.random(n)
        order = np.lexsort((tie_noise, np.asarray(target_annual, dtype=np.float64)))
        ranks = np.empty(n, dtype=np.float64)
        ranks[order] = np.arange(n, dtype=np.float64)
        uniforms = (ranks + 0.5) / n
        target_z = _norm_ppf(uniforms)
        noise = rng.standard_normal(n)
        score = mix * target_z + np.sqrt(max(0.0, 1.0 - mix * mix)) * noise
    dest_order = np.argsort(score, kind="stable")
    dest_to_src = np.empty(n, dtype=np.int32)
    dest_to_src[dest_order] = src_order.astype(np.int32)
    return dest_to_src


def _norm_ppf(p: np.ndarray) -> np.ndarray:
    """Acklam inverse normal CDF. NumPy-only so mapping does not need SciPy."""
    x = np.clip(np.asarray(p, dtype=np.float64), 1e-12, 1.0 - 1e-12)
    a = np.array(
        [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02, 1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    )
    b = np.array(
        [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02, 6.680131188771972e01, -1.328068155288572e01]
    )
    c = np.array(
        [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00, -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    )
    d = np.array([7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00])
    plow = 0.02425
    phigh = 1.0 - plow
    out = np.empty_like(x)
    low = x < plow
    high = x > phigh
    mid = ~(low | high)
    if np.any(low):
        q = np.sqrt(-2.0 * np.log(x[low]))
        out[low] = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if np.any(high):
        q = np.sqrt(-2.0 * np.log(1.0 - x[high]))
        out[high] = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if np.any(mid):
        q = x[mid] - 0.5
        r = q * q
        out[mid] = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    return out


def _compute_emit_row_idx(
    trial_ids_in: np.ndarray,
    losses_in: np.ndarray,
    n_native: int,
    source_year_for_dest: np.ndarray,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Return `(dest_trials, row_idx)` for whole-year emission onto destination trials `1..book_trials`."""
    book_trials = int(len(source_year_for_dest))
    if losses_in.size == 0 or book_trials == 0:
        return np.zeros(0, dtype=np.uint32), None
    starts, ends = _year_spans(trial_ids_in, n_native)
    counts = (ends - starts)[source_year_for_dest]
    total = int(counts.sum())
    if total == 0:
        return np.zeros(0, dtype=np.uint32), None
    dest_trials = np.repeat(np.arange(1, book_trials + 1, dtype=np.uint32), counts)
    nz = counts > 0
    nz_counts = counts[nz]
    src_starts = starts[source_year_for_dest[nz]]
    group_starts = np.cumsum(nz_counts) - nz_counts
    offsets = np.arange(total, dtype=np.int64) - np.repeat(group_starts, nz_counts)
    row_idx = np.repeat(src_starts, nz_counts) + offsets
    return dest_trials, row_idx


def _emit_arrays(
    trial_ids_in: np.ndarray,
    event_ids_in: np.ndarray,
    days_in: np.ndarray,
    rp_ids_in: np.ndarray,
    losses_in: np.ndarray,
    n_native: int,
    source_year_for_dest: np.ndarray,
    scale: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized whole-year emission onto destination trials 1..book_trials."""
    dest_trials, row_idx = _compute_emit_row_idx(trial_ids_in, losses_in, n_native, source_year_for_dest)
    if row_idx is None:
        return (
            np.zeros(0, dtype=np.uint32),
            np.zeros(0, dtype=np.uint64),
            np.zeros(0, dtype=np.uint16),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
        )
    emitted_losses = losses_in[row_idx] * scale if abs(scale - 1.0) > 1e-12 else losses_in[row_idx].copy()
    return (
        dest_trials,
        event_ids_in[row_idx].copy(),
        days_in[row_idx].copy(),
        rp_ids_in[row_idx].copy(),
        emitted_losses,
    )


def _emit_years(
    native: YeltTable,
    source_year_for_dest: np.ndarray,
    *,
    sim_set_id: str,
    name: str,
    scale: float,
) -> YeltTable:
    book_trials = int(len(source_year_for_dest))
    native_gl = getattr(native, "group_losses", None)
    valid_gl_keys = (
        sorted(str(gk) for gk, gv in native_gl.items() if len(gv) == len(native.losses))
        if isinstance(native_gl, dict) and native_gl
        else []
    )
    native_sorted = bool(native.trial_ids.size <= 1 or np.all(native.trial_ids[:-1] <= native.trial_ids[1:]))
    emitted_gl: dict[str, np.ndarray] | None = None
    if native_sorted and hasattr(rle, "emit_mapped_years_rust"):
        grp_cols = [np.ascontiguousarray(native_gl[gk], dtype=np.float64) for gk in valid_gl_keys] if valid_gl_keys else None
        trial_ids, event_ids, days, rp_ids, losses, out_groups = rle.emit_mapped_years_rust(
            np.ascontiguousarray(native.trial_ids, dtype=np.uint32),
            np.ascontiguousarray(native.event_ids, dtype=np.uint64),
            np.ascontiguousarray(native.day_of_year, dtype=np.uint16),
            np.ascontiguousarray(native.rp_ids, dtype=np.int32),
            np.ascontiguousarray(native.losses, dtype=np.float64),
            int(native.num_trials),
            np.ascontiguousarray(source_year_for_dest, dtype=np.int32),
            float(scale),
            grp_cols,
        )
        if valid_gl_keys:
            emitted_gl = {
                gk: np.ascontiguousarray(g_arr, dtype=np.float64)
                for gk, g_arr in zip(valid_gl_keys, out_groups)
            }
    else:
        dest_trials, row_idx = _compute_emit_row_idx(
            native.trial_ids, native.losses, int(native.num_trials), source_year_for_dest
        )
        if row_idx is None:
            trial_ids = np.zeros(0, dtype=np.uint32)
            event_ids = np.zeros(0, dtype=np.uint64)
            days = np.zeros(0, dtype=np.uint16)
            rp_ids = np.zeros(0, dtype=np.int32)
            losses = np.zeros(0, dtype=np.float64)
        else:
            trial_ids = dest_trials
            event_ids = native.event_ids[row_idx].copy()
            days = native.day_of_year[row_idx].copy()
            rp_ids = native.rp_ids[row_idx].copy()
            losses = native.losses[row_idx] * scale if abs(scale - 1.0) > 1e-12 else native.losses[row_idx].copy()
        if valid_gl_keys:
            emitted_gl = {}
            for gk in valid_gl_keys:
                gv = native_gl[gk]
                if row_idx is None:
                    emitted_gl[gk] = np.zeros(0, dtype=np.float64)
                else:
                    g_arr = gv[row_idx] * scale if abs(scale - 1.0) > 1e-12 else gv[row_idx].copy()
                    emitted_gl[gk] = np.ascontiguousarray(g_arr, dtype=np.float64)
    native_pvm = getattr(native, "peril_vendor_map", None)
    chash = canonical_hash({
        "sim_set_id": sim_set_id,
        "native": native.content_hash,
        "book_trials": book_trials,
        "scale": round(float(scale), 8),
        "sum_loss": round(float(losses.sum()) if losses.size else 0.0, 4),
        "events": int(len(losses)),
    })
    return YeltTable(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=native.event_catalog_id,
        num_trials=book_trials,
        currency=native.currency,
        trial_ids=trial_ids,
        event_ids=event_ids,
        day_of_year=days,
        rp_ids=rp_ids,
        losses=losses,
        content_hash=chash,
        region_peril_keys=list(native.region_peril_keys) if native.region_peril_keys else None,
        group_losses=emitted_gl,
        peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
    )


def _quantile_source_years(native_annual: np.ndarray, book_trials: int) -> np.ndarray:
    n = int(len(native_annual))
    order = np.argsort(native_annual, kind="stable")
    q = (np.arange(book_trials, dtype=np.float64) + 0.5) / book_trials
    idx = np.minimum(n - 1, (q * n).astype(np.int64))
    return order[idx].astype(np.int32)


def _expand_source_slots(rp_annual: np.ndarray, book_trials: int) -> tuple[np.ndarray, float]:
    n = int(len(rp_annual))
    if n == book_trials:
        return np.arange(n, dtype=np.int32), 1.0
    if book_trials % n == 0:
        return np.repeat(np.arange(n, dtype=np.int32), book_trials // n), 1.0
    slots = _quantile_source_years(rp_annual, book_trials)
    native_aal = float(rp_annual.mean()) if n else 0.0
    mapped_aal = float(rp_annual[slots].mean()) if book_trials else 0.0
    scale = (native_aal / mapped_aal) if mapped_aal > 0.0 else 1.0
    return slots, scale


def map_to_book_view(
    native: YeltTable,
    target: YeltTable | None = None,
    *,
    book_trials: int = BOOK_TRIALS,
    sim_set_id: str | None = None,
    rho: float | None = None,
) -> YeltTable:
    """Build the 100k book view. Native tables already at book length are returned as-is.

    When `target` is absent (or does not match `book_trials`), native years are expanded and
    reordered with an independent per-deal permutation (`rho=0.0`, deal-specific seed) so
    unrelated short tables are never sorted into artificial comonotonicity.
    """
    book_trials = int(book_trials)
    n = int(native.num_trials)
    out_id = sim_set_id or book_sim_set_id(native.sim_set_id)
    out_name = f"{native.name} (100k book view)"
    if n == book_trials:
        if native.sim_set_id == out_id:
            return native
        native_gl = getattr(native, "group_losses", None)
        native_pvm = getattr(native, "peril_vendor_map", None)
        return YeltTable(
            sim_set_id=out_id,
            name=native.name,
            event_catalog_id=native.event_catalog_id,
            num_trials=native.num_trials,
            currency=native.currency,
            trial_ids=native.trial_ids,
            event_ids=native.event_ids,
            day_of_year=native.day_of_year,
            rp_ids=native.rp_ids,
            losses=native.losses,
            content_hash=native.content_hash,
            region_peril_keys=native.region_peril_keys,
            group_losses={str(k): v.copy() for k, v in native_gl.items()} if isinstance(native_gl, dict) and native_gl else None,
            peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
        )
    if n <= 0 or book_trials <= 0:
        raise ValueError("Trial counts must be positive to map a YELT onto the book.")

    native_annual = annual_losses(native)
    has_target = target is not None and int(target.num_trials) == book_trials
    if has_target and target is not None:
        target_annual = annual_losses(target)
        eff_rho = DEFAULT_OVERLAP_RHO if rho is None else float(np.clip(rho, 0.0, 1.0))
        seed = _seed_for(native.sim_set_id, out_id, target.sim_set_id, str(book_trials))
    else:
        target_annual = np.zeros(book_trials, dtype=np.float64)
        eff_rho = 0.0
        seed = _seed_for(native.sim_set_id, out_id, str(book_trials))
    source_slots, scale = _expand_source_slots(native_annual, book_trials)
    dest_to_slot = iman_conover_sources(native_annual[source_slots], target_annual, rho=eff_rho, seed=seed)
    source_year_for_dest = source_slots[dest_to_slot]
    return _emit_years(native, source_year_for_dest, sim_set_id=out_id, name=out_name, scale=scale)


# ---------------------------------------------------------------------------
# Catalogue year map
#
# One vendor catalogue gets ONE map from native year to book year. Every table
# on that catalogue is moved with the same map, so the same native year, and
# with it the same events, lands in the same book year for every deal.
# Whole native years move together, so a table's own annual-loss distribution
# and every occurrence stay as they were.
# ---------------------------------------------------------------------------

# Change this string whenever the mapping rule changes. It is part of the
# book-view cache signature, so stored views from an older rule are rebuilt.
BOOK_MAPPER_VERSION = "catalogue-year-map-v4"

# At most this many link groups get their own tie to the master. Smaller
# groups beyond the limit are pooled into one.
MAX_LINK_GROUPS = 5
# At most this many ties are held by one map. When it is asked to hold more, the smallest are pooled.
MAX_TIES = 24
# Share of ranks, at the top of each link group, that gets half of the rank bins in the year match.
_TAIL_SHARE = 0.05
# Share of a master year's spread that is always left unexplained when ties compete for it.
_TIE_SLACK = 0.10
# Added to the diagonal of every spread, so that two tables with the same annual losses do not stop the sums.
_SPREAD_FLOOR = 1e-3
# A tie further than this from its setting is used to rank the years too, when there is room.
TIE_TOLERANCE = 0.05
# At most this many ties rank the years for one master region. Further tables follow their map.
MAX_RANKS_PER_REGION = 6
# Link groups below this share of a table's loss do not cause a map to be built again.
_MINOR_GROUP_SHARE = 0.02
# Below this the years of a key count as not tied to the master.
_UNTIED_BELOW = 0.10
# The report lists at most this many keys of a table (largest loss first) and says how many are hidden.
REPORT_MAX_KEYS = 60

MATCH_EXACT = "exact"
MATCH_REGION_MAPPING = "region-mapping"
MATCH_COUNTRY_PERIL = "country-peril"
MATCH_SUFFIX = "suffix"
MATCH_NONE = "none"
_GUESSED = (MATCH_COUNTRY_PERIL, MATCH_SUFFIX)


def normalise_rp_key(rp_key: str) -> str:
    """Upper-case a region-peril key and use '-' as the only separator (matching only)."""
    raw = (rp_key or "").strip().upper().replace("_", "-")
    return "-".join(p for p in raw.split("-") if p)


# Bare two-letter areas. A table keyed "FL-WS", "TX-WS", "CA-EQ" uses US states; one keyed
# "JP-EQ", "CA-EQ" uses countries. The second set holds the US state codes that are also the
# ISO code of a country that catastrophe models cover (CA Canada or California, DE Germany or
# Delaware). On their own they are read as the country, never as the state.
_US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT NC ND NE NH NJ NM "
    "NV NY OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY DC PR".split()
)
_STATE_OR_COUNTRY = frozenset("CA DE CO AR IL IN ID MA PA AL".split())
# First key parts that name a group of countries, so sharing one does not mean sharing a country.
_COUNTRY_GROUPS = frozenset("EU EUR EUROPE ASIA APAC LATAM CARIB MENA WORLD WW GLOBAL".split())


def _bare_areas_are_states(norm_keys: list[str]) -> bool:
    """True when a table's two-part keys can only be US states: one sure state and no country code."""
    areas = [parts[0] for parts in (k.split("-") for k in norm_keys) if len(parts) == 2 and len(parts[0]) == 2]
    sure_state = any(a in _US_STATES and a not in _STATE_OR_COUNTRY for a in areas)
    return sure_state and all(a in _US_STATES for a in areas)


def _same_country(toks: list[str], other: list[str]) -> bool:
    """Same first key part. Inside a country group ("EU") the country itself must match when both name one."""
    if toks[0] != other[0]:
        return False
    if toks[0] in _COUNTRY_GROUPS and len(toks) >= 3 and len(other) >= 3:
        return toks[1] == other[1]
    return True


def _split_area_peril(norm_key: str) -> tuple[str, str]:
    parts = norm_key.split("-") if norm_key else []
    if len(parts) >= 2:
        return "-".join(parts[:-1]), parts[-1]
    return "", (parts[0] if parts else "")


class _RegionIndex:
    """The client's region mapping, read as 'region code -> the area codes it covers'."""

    def __init__(self, region_members: dict[str, list[str]] | None) -> None:
        self.members: dict[str, set[str]] = {}
        known: set[str] = set()
        for raw_region, raw_areas in (region_members or {}).items():
            region = normalise_rp_key(str(raw_region))
            if not region:
                continue
            areas = {normalise_rp_key(str(a)) for a in (raw_areas or [])}
            areas.discard("")
            self.members.setdefault(region, set()).update(areas)
            known.add(region)
            known.update(areas)
        # A name without its country prefix ("GULF" for "US-GULF", "TX" for "US-TX")
        # is accepted when exactly one known code ends that way.
        bare: dict[str, set[str]] = {}
        for code in known:
            if "-" in code:
                bare.setdefault(code.split("-", 1)[1], set()).add(code)
        self.alias: dict[str, str] = {
            short: next(iter(full)) for short, full in bare.items() if short not in known and len(full) == 1
        }
        self.known = known

    def footprint(self, area: str, *, as_country: bool = False) -> set[str]:
        """The area itself plus, when it is a client region, every area that region covers.

        `as_country`: the area is a country code, so it is not completed to a US state ("CA" to "US-CA").
        """
        code = area if area in self.known else self.alias.get(area, area)
        if as_country and code != area and code.split("-")[0] not in _COUNTRY_GROUPS:
            code = area
        out = {code}
        out.update(self.members.get(code, ()))
        return out


def resolve_master_links(
    native_keys: list[str],
    master_keys: list[str],
    region_members: dict[str, list[str]] | None = None,
) -> dict[str, tuple[list[str], str]]:
    """For each native region-peril key, the master keys it is tied to and how the tie was found.

    Tried in this order, first hit wins:
    1. exact: the same key is on the master.
    2. region-mapping: same peril, and the two areas overlap under the client's region
       mapping (a client region covers its member areas; "GULF-WS" covering TX, AL, MS
       relates to master "US-TX-WS", and a state relates to the master region that holds it).
    3. country-peril: same country and same peril (the long-standing proxy). "EU" is a group
       of countries: EU-UK and EU-DE are two countries and are not tied; EU-WS covers both.
    4. suffix: the key has no country part and equals a master key once that key's
       country part is dropped ("TX-WS" and "US-TX-WS"), in one country only.
    A bare code that is both a US state and a modelled country ("CA-EQ", "DE-WS") is read as
    the country, unless the table's other bare codes are all US states ("FL-WS", "CA-EQ").
    Rules 3 and 4 are guesses from the name; the report marks them.
    A key with no hit gets an empty list and 'none': it is not tied to the master.
    """
    m_norm = [normalise_rp_key(k) for k in master_keys]
    m_exact: dict[str, str] = {}
    m_parts: list[tuple[str, str, str]] = []  # (area, peril, original key)
    by_country_peril: dict[tuple[str, str], list[tuple[list[str], str]]] = {}
    by_suffix: dict[tuple[str, str], list[str]] = {}
    for orig, nk in zip(master_keys, m_norm):
        if not nk:
            continue
        m_exact.setdefault(nk, orig)
        area, peril = _split_area_peril(nk)
        m_parts.append((area, peril, orig))
        toks = nk.split("-")
        if len(toks) >= 2:
            by_country_peril.setdefault((toks[0], toks[-1]), []).append((toks, orig))
        if len(toks) >= 3:
            by_suffix.setdefault(("-".join(toks[1:-1]), toks[-1]), []).append(orig)

    regions = _RegionIndex(region_members)
    master_foot = [(regions.footprint(area), peril, orig) for area, peril, orig in m_parts if area]

    bare_are_states = _bare_areas_are_states([normalise_rp_key(k) for k in native_keys])
    out: dict[str, tuple[list[str], str]] = {}
    for key in native_keys:
        nk = normalise_rp_key(key)
        if nk in out:
            continue
        if not nk:
            out[nk] = ([], MATCH_NONE)
            continue
        if nk in m_exact:
            out[nk] = ([m_exact[nk]], MATCH_EXACT)
            continue
        area, peril = _split_area_peril(nk)
        as_country = area in _STATE_OR_COUNTRY and not bare_are_states
        hits: list[str] = []
        if area and peril and regions.known:
            foot = regions.footprint(area, as_country=as_country)
            hits = [orig for m_foot, m_peril, orig in master_foot if m_peril == peril and not foot.isdisjoint(m_foot)]
        if hits:
            out[nk] = (sorted(set(hits)), MATCH_REGION_MAPPING)
            continue
        toks = nk.split("-")
        if len(toks) >= 2:
            hits = [orig for m_toks, orig in by_country_peril.get((toks[0], toks[-1]), []) if _same_country(toks, m_toks)]
            if hits:
                out[nk] = (sorted(set(hits)), MATCH_COUNTRY_PERIL)
                continue
        if area and peril:
            cand = by_suffix.get((area, peril), [])
            if as_country:
                cand = [c for c in cand if normalise_rp_key(c).split("-")[0] in _COUNTRY_GROUPS]
            countries = {normalise_rp_key(c).split("-")[0] for c in cand}
            if cand and len(countries) == 1:
                out[nk] = (sorted(set(cand)), MATCH_SUFFIX)
                continue
        out[nk] = ([], MATCH_NONE)
    return out


@dataclass
class BookYearMap:
    """One native-year to book-year map for a vendor catalogue, plus what it was built from."""

    catalogue_key: str
    num_native_trials: int
    book_trials: int
    # For each book year (index 0..book_trials-1) the native year placed there (0-based).
    source_year_for_dest: np.ndarray
    # Per region-peril key of the reference tables: the rho applied and how it was tied to the master.
    key_links: dict[str, dict]
    # The ties the map was built to hold (table, keys, rho applied, master keys).
    link_groups: list[dict]
    reference_ids: list[str]
    master_id: str
    map_hash: str
    # The rho settings the map was built with; the per-table report uses the same ones.
    default_overlap_rho: float = DEFAULT_OVERLAP_RHO
    peril_region_rho: dict[str, float] = field(default_factory=dict)

    def to_payload(self) -> dict:
        """What is stored beside the year array. Per-key rows are left out: a table can hold thousands."""
        return {
            "mapper_version": BOOK_MAPPER_VERSION,
            "catalogue_key": self.catalogue_key,
            "num_native_trials": int(self.num_native_trials),
            "book_trials": int(self.book_trials),
            "reference_ids": list(self.reference_ids),
            "master_id": self.master_id,
            "map_hash": self.map_hash,
            "default_overlap_rho": float(self.default_overlap_rho),
            "peril_region_rho": dict(self.peril_region_rho),
        }

    @classmethod
    def from_payload(cls, payload: dict, source_year_for_dest: np.ndarray) -> "BookYearMap":
        return cls(
            catalogue_key=str(payload.get("catalogue_key") or ""),
            num_native_trials=int(payload.get("num_native_trials") or 0),
            book_trials=int(payload.get("book_trials") or 0),
            source_year_for_dest=np.ascontiguousarray(source_year_for_dest, dtype=np.int32),
            key_links={},
            link_groups=[],
            reference_ids=[str(x) for x in (payload.get("reference_ids") or [])],
            master_id=str(payload.get("master_id") or ""),
            map_hash=str(payload.get("map_hash") or ""),
            default_overlap_rho=float(payload.get("default_overlap_rho", DEFAULT_OVERLAP_RHO)),
            peril_region_rho=dict(payload.get("peril_region_rho") or {}),
        )


def _rng_for(*parts: str) -> np.random.Generator:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def _random_tie_ranks(values: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Ranks 0..n-1 of `values`, equal values ordered at random (not by position)."""
    n = int(len(values))
    shuffled = rng.permutation(n)
    order = shuffled[np.argsort(np.asarray(values)[shuffled], kind="stable")]
    ranks = np.empty(n, dtype=np.int64)
    ranks[order] = np.arange(n, dtype=np.int64)
    return ranks


def _nested_order(rank_cols: list[np.ndarray]) -> np.ndarray:
    """Order items by the first columns in rank bins and, inside those, by the last column.

    Used on both sides of the year match. Bin sizes depend only on the item count and
    the number of columns, so the k-th item of this order on the native side and the
    k-th on the book side sit in the same bin of every column. With one column this
    is a plain sort (the classic rank match).

    Half of the bins of a column cover its top `_TAIL_SHARE` of ranks, so the largest
    years of every column are matched finely; the rest of the ranks share the other half.
    """
    n = int(len(rank_cols[0]))
    g = len(rank_cols)
    if g == 1:
        return np.argsort(rank_cols[0], kind="stable")
    bins = max(2, int(round(n ** (1.0 / g))))
    top_bins = max(1, bins // 2)
    low_bins = max(1, bins - top_bins)
    cell = np.zeros(n, dtype=np.int64)
    for col in rank_cols[:-1]:
        order = np.lexsort((col, cell))
        cell_sorted = cell[order]
        starts = np.flatnonzero(np.concatenate(([True], cell_sorted[1:] != cell_sorted[:-1])))
        sizes = np.diff(np.concatenate((starts, [n])))
        seg = np.repeat(np.arange(len(starts), dtype=np.int64), sizes)
        pos = np.arange(n, dtype=np.int64) - starts[seg]
        size = sizes[seg]
        low = size - np.ceil(size * _TAIL_SHARE).astype(np.int64)
        sub = np.where(
            pos < low,
            (pos * low_bins) // np.maximum(low, 1),
            low_bins + ((pos - low) * top_bins) // np.maximum(size - low, 1),
        )
        new_cell = np.empty(n, dtype=np.int64)
        new_cell[order] = seg * bins + sub
        cell = new_cell
    return np.lexsort((rank_cols[-1], cell))


def _expand_slots(total_annual: np.ndarray, book_trials: int) -> np.ndarray:
    """Which native year fills each of the `book_trials` slots before the slots are reordered.

    N == book: each year once. N divides book: each year book/N times. Otherwise years are
    taken evenly along the ranking of `total_annual`, so every year is used floor(book/N)
    or floor(book/N) + 1 times (0 or 1 times when N is larger than the book).
    """
    n = int(len(total_annual))
    if n == book_trials:
        return np.arange(n, dtype=np.int32)
    if book_trials % n == 0:
        return np.repeat(np.arange(n, dtype=np.int32), book_trials // n)
    return _quantile_source_years(total_annual, book_trials)


_MASTER_PRESENT_CACHE: OrderedDict[tuple[str, str, int], np.ndarray] = OrderedDict()


def _master_present_rp(master: YeltTable) -> np.ndarray:
    """Indices of master region-perils that carry loss. Cached per master content."""
    cache_key = (str(master.sim_set_id), str(master.content_hash), int(master.losses.size))
    hit = _MASTER_PRESENT_CACHE.get(cache_key)
    if hit is not None:
        return hit
    sums = np.bincount(master.rp_ids.astype(np.int64), weights=master.losses) if master.losses.size else np.zeros(0)
    present = np.flatnonzero(sums > 0.0)
    _MASTER_PRESENT_CACHE[cache_key] = present
    while len(_MASTER_PRESENT_CACHE) > 4:
        _MASTER_PRESENT_CACHE.popitem(last=False)
    return present


def _master_key_view(master: YeltTable | None, book_trials: int) -> tuple[list[str], dict[str, int]]:
    """Master keys that carry loss, and key -> master rp index. Empty when the master cannot be used."""
    if master is None or int(master.num_trials) != int(book_trials) or master.losses.size == 0:
        return [], {}
    m_keys = rp_keys_for(master)
    keys: list[str] = []
    index: dict[str, int] = {}
    for idx in _master_present_rp(master).tolist():
        if 0 <= idx < len(m_keys):
            keys.append(m_keys[idx])
            index[m_keys[idx]] = int(idx)
    return keys, index


def _rho_for_key(rho_map: dict[str, float], raw_key: str, default_rho: float) -> float:
    upper = (raw_key or "").strip().upper()
    if upper in rho_map:
        return float(np.clip(rho_map[upper], 0.0, 1.0))
    norm = normalise_rp_key(raw_key)
    if norm in rho_map:
        return float(np.clip(rho_map[norm], 0.0, 1.0))
    return float(np.clip(default_rho, 0.0, 1.0))


# --- what one table asks of the master ------------------------------------------------------


@dataclass
class TableTie:
    """One link group of a table: its keys, its annual loss, and the tie to the master it asks for."""

    norm_keys: list[str]
    raw_keys: list[str]
    master_keys: list[str]  # the matched master keys; empty when the group has no master match
    rho: float  # 0 when the group is not to be tied
    annual: np.ndarray
    loss_share: float
    pooled: bool = False
    guessed: bool = False  # most of its loss is matched to the master by a guess from the name
    standing: float = 1.0  # its loss as a part of the largest tie of its table: 1 for the main region
    amount: float = 0.0  # its loss per year in USD at the plan rate, to compare tables in several currencies
    scores: tuple[np.ndarray, float] | None = field(default=None, repr=False)  # see `_even_scores`


@dataclass
class TableLinks:
    """A table's region-peril keys, how each matches the master, and its link groups.

    This is all the year map needs of a table, so the table itself can be let go.
    """

    sim_set_id: str
    content_hash: str
    num_trials: int
    total_loss: float
    rows: list[dict]  # one per key, in the table's key order
    ties: list[TableTie]  # groups tied to the master, largest loss first
    untied: list[TableTie]  # groups with no master match, or rho 0


def table_links(
    table: YeltTable,
    master: YeltTable | None,
    *,
    book_trials: int = BOOK_TRIALS,
    default_overlap_rho: float = DEFAULT_OVERLAP_RHO,
    peril_region_rho: dict[str, float] | None = None,
    region_members: dict[str, list[str]] | None = None,
) -> TableLinks:
    """Link groups of one table and the tie to the master each of them asks for."""
    n = int(table.num_trials)
    out = TableLinks(str(table.sim_set_id), str(table.content_hash or ""), n, 0.0, [], [], [])
    if table.losses.size == 0:
        return out
    rho_map = {str(k).strip().upper(): float(v) for k, v in (peril_region_rho or {}).items()}
    master_keys, _ = _master_key_view(master, book_trials)

    keys = rp_keys_for(table)
    present = np.flatnonzero(np.bincount(table.rp_ids.astype(np.int64), minlength=len(keys)) > 0)
    lut = np.full(max(len(keys), int(present.max()) + 1), -1, dtype=np.int64)
    key_ids: dict[str, int] = {}
    raw_key_of: list[str] = []
    for idx in present.tolist():
        raw = keys[idx] if 0 <= idx < len(keys) else f"RP-{idx}"
        nk = normalise_rp_key(raw)
        if nk not in key_ids:
            key_ids[nk] = len(raw_key_of)
            raw_key_of.append(raw)
        lut[idx] = key_ids[nk]
    norm_keys = list(key_ids)
    n_keys = len(norm_keys)
    gids = lut[table.rp_ids]
    key_loss = np.bincount(gids, weights=table.losses, minlength=n_keys)
    total = float(table.losses.sum())
    out.total_loss = total
    links = resolve_master_links(norm_keys, master_keys, region_members) if master_keys else {}

    groups = _event_connected_rp_groups(table.trial_ids, table.event_ids, gids, list(range(n_keys)), table.day_of_year)
    rows: list[dict] = [{} for _ in range(n_keys)]
    specs: list[dict] = []
    for group in groups:
        target_keys: set[str] = set()
        num = den = 0.0
        for gid in group:
            hit_keys, kind = links.get(norm_keys[gid], ([], MATCH_NONE))
            configured = _rho_for_key(rho_map, raw_key_of[gid], default_overlap_rho) if hit_keys else 0.0
            rows[gid] = {
                "key": raw_key_of[gid],
                "configuredRho": round(configured, 4),
                "appliedRho": 0.0,
                "match": kind,
                "masterKeys": list(hit_keys),
                "linkGroup": -1,
                "pooled": False,
                "loss": float(key_loss[gid]),
            }
            if hit_keys:
                target_keys.update(hit_keys)
                w = max(float(key_loss[gid]), 1e-12)
                num += w * configured
                den += w
        specs.append(
            {
                "gids": list(group),
                "target_keys": sorted(target_keys),
                "rho": float(num / den) if den > 0.0 else 0.0,
                "weight": float(key_loss[group].sum()),
                "guessed": sum(
                    float(key_loss[gid]) * (1 if rows[gid]["match"] in _GUESSED else -1)
                    for gid in group
                    if rows[gid]["masterKeys"]
                )
                > 0.0,
            }
        )

    linked = [sp for sp in specs if sp["rho"] > 1e-12 and sp["target_keys"]]
    linked_ids = {id(sp) for sp in linked}
    free = [sp for sp in specs if id(sp) not in linked_ids]
    linked.sort(key=lambda sp: (-sp["weight"], sp["gids"][0]))
    if len(linked) > MAX_LINK_GROUPS:
        keep, rest = linked[: MAX_LINK_GROUPS - 1], linked[MAX_LINK_GROUPS - 1 :]
        weights = [max(sp["weight"], 1e-12) for sp in rest]
        linked = keep + [
            {
                "gids": sorted(g for sp in rest for g in sp["gids"]),
                "target_keys": sorted({k for sp in rest for k in sp["target_keys"]}),
                "rho": sum(w * sp["rho"] for w, sp in zip(weights, rest)) / sum(weights),
                "weight": float(sum(sp["weight"] for sp in rest)),
                "guessed": sum(sp["weight"] * (1 if sp["guessed"] else -1) for sp in rest) > 0.0,
                "pooled": True,
            }
        ]

    to_usd = fx_rate(table.currency, "USD") if is_known_currency(table.currency) else 1.0
    # Annual loss per link group, one pass over the rows.
    ordered = linked + free
    col_of_gid = np.empty(n_keys, dtype=np.int64)
    for col, sp in enumerate(ordered):
        col_of_gid[sp["gids"]] = col
    annual = np.bincount(
        col_of_gid[gids] * n + (table.trial_ids.astype(np.int64) - 1),
        weights=table.losses,
        minlength=len(ordered) * n,
    ).reshape(len(ordered), n)
    for col, sp in enumerate(ordered):
        tied = col < len(linked)
        rho = round(float(np.clip(sp["rho"], 0.0, 1.0)), 4) if tied else 0.0
        if tied:
            for gid in sp["gids"]:
                rows[gid].update(appliedRho=rho, linkGroup=col, pooled=bool(sp.get("pooled", False)))
        (out.ties if tied else out.untied).append(
            TableTie(
                norm_keys=[norm_keys[g] for g in sp["gids"]],
                raw_keys=[raw_key_of[g] for g in sp["gids"]],
                master_keys=list(sp["target_keys"]),
                rho=rho,
                annual=annual[col].copy(),
                loss_share=(sp["weight"] / total) if total > 0.0 else 0.0,
                pooled=bool(sp.get("pooled", False)),
                guessed=bool(sp["guessed"]),
                standing=min(1.0, sp["weight"] / max(ordered[0]["weight"], 1e-300)),
                amount=sp["weight"] * to_usd / n,
            )
        )
    out.rows = rows
    return out


@dataclass
class _MasterTarget:
    annual: np.ndarray
    score: np.ndarray
    coefs: np.ndarray

    @property
    def spread(self) -> float:
        """Spread of `score`: 1 when all years differ, small when few years have a loss."""
        return float(np.sqrt(max(float(self.coefs[1]), 1e-12)))


import threading

_MASTER_TARGET_CACHE: OrderedDict[tuple, _MasterTarget] = OrderedDict()
_MASTER_TARGET_LOCK = threading.Lock()


def master_target(master: YeltTable, book_trials: int, master_keys: Sequence[str]) -> _MasterTarget:
    """The master's annual loss over some of its keys, with its normal scores. Cached per master content."""
    cache_key = (str(master.sim_set_id), str(master.content_hash), int(master.losses.size), tuple(master_keys))
    with _MASTER_TARGET_LOCK:
        hit = _MASTER_TARGET_CACHE.get(cache_key)
        if hit is not None:
            _MASTER_TARGET_CACHE.move_to_end(cache_key)
            return hit
    _keys, index = _master_key_view(master, book_trials)
    wanted = np.zeros(int(master.rp_ids.max()) + 1, dtype=bool)
    wanted[[index[k] for k in master_keys if k in index]] = True
    rows = wanted[master.rp_ids]
    annual = np.bincount(
        master.trial_ids[rows].astype(np.int64) - 1, weights=master.losses[rows], minlength=book_trials
    )[:book_trials]
    score, coefs = _tie_scores(annual)
    hit = _MasterTarget(annual, score.astype(np.float32), coefs)
    with _MASTER_TARGET_LOCK:
        _MASTER_TARGET_CACHE[cache_key] = hit
        _MASTER_TARGET_CACHE.move_to_end(cache_key)
        while len(_MASTER_TARGET_CACHE) > 24:
            _MASTER_TARGET_CACHE.popitem(last=False)
    return hit


# --- measuring the tie a table really has ---------------------------------------------------

_HERMITE_TERMS = 24


def _tie_scores(values: np.ndarray, uses: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Normal score of each value, and the Hermite coefficients of that scoring.

    Equal values share one score: the mean of a standard normal over the range of ranks they
    fill. `uses` says how often each value occurs (default once). Years without loss are one
    big group of equal values, which is why a plain rank correlation reads lower than rho.
    """
    n = int(len(values))
    w = np.ones(n) if uses is None else np.asarray(uses, dtype=np.float64)
    order = np.argsort(values, kind="stable")
    v = np.asarray(values)[order]
    new_group = np.concatenate(([True], v[1:] != v[:-1]))
    group = np.cumsum(new_group) - 1
    width = np.bincount(group, weights=w[order])
    cum = np.concatenate(([0.0], np.cumsum(width)))
    cum /= cum[-1]
    z = _norm_ppf(cum)
    z[0], z[-1] = -np.inf, np.inf
    pdf = np.exp(-0.5 * z * z) / np.sqrt(2.0 * np.pi)
    share = np.diff(cum)
    mean = np.where(share > 0.0, (pdf[:-1] - pdf[1:]) / np.where(share > 0.0, share, 1.0), 0.0)
    score = np.empty(n)
    score[order] = mean[group]

    # Coefficients on a coarse cut of the same ranges (1,024 steps); the first one is exact.
    step = np.floor(cum * 1024.0)
    edge = np.concatenate(([True], step[2:] != step[1:-1], [True]))
    ze, pe, ce = z[edge], pdf[edge], cum[edge]
    de = np.diff(ce)
    me = np.where(de > 0.0, (pe[:-1] - pe[1:]) / np.where(de > 0.0, de, 1.0), 0.0)
    ze = np.where(np.isfinite(ze), ze, 0.0)  # the density is 0 there, so the value is not used
    coefs = np.zeros(_HERMITE_TERMS + 1)
    prev, cur = np.zeros_like(ze), np.ones_like(ze)  # the two Hermite polynomials below the current one
    for k in range(1, _HERMITE_TERMS + 1):
        term = cur * pe
        coefs[k] = float(np.sum(me * (term[:-1] - term[1:]))) / np.sqrt(k)
        prev, cur = cur, (ze * cur - np.sqrt(k - 1.0) * prev) / np.sqrt(k)
    coefs[1] = float(np.sum(mean * mean * share))
    return score, coefs


_RHO_GRID = np.linspace(-1.0, 1.0, 801)
_RHO_POWERS = _RHO_GRID[None, :] ** np.arange(_HERMITE_TERMS + 1)[:, None]


class _RhoScale:
    """Turns the mean product of two normal scores into the Gaussian-copula rho that gives it."""

    def __init__(self, coefs_a: np.ndarray, coefs_b: np.ndarray) -> None:
        self.curve = np.maximum.accumulate((coefs_a * coefs_b) @ _RHO_POWERS)

    def rho(self, mean_product: float) -> float:
        if self.curve[-1] - self.curve[0] <= 1e-12:
            return 0.0
        return float(np.interp(mean_product, self.curve, _RHO_GRID))


def achieved_rho(annual: np.ndarray, source_year_for_dest: np.ndarray, target: _MasterTarget) -> float:
    """The Gaussian-copula rho the placed years really have with the master target.

    Read on the same scale as the setting: a table placed by a copula at rho 0.70 measures 0.70
    (sampling error aside), however many years without loss either side has.
    """
    uses = np.bincount(source_year_for_dest, minlength=len(annual))
    score, coefs = _tie_scores(annual, uses)
    mean_product = float(np.mean(score[source_year_for_dest] * target.score))
    return _RhoScale(coefs, target.coefs).rho(mean_product)


# --- which tables rank the years --------------------------------------------------------------

# Where a tie stands in the list: exact matches before name guesses; then the ties that would get
# less than half of their rho before those that would just miss it; then the larger loss first.
RankKey = tuple[bool, bool, float, str, int]


def _rank_keys(links: TableLinks) -> list[RankKey]:
    """Two entries per tie of a table. Not listed: a link group with very little of the table's
    loss, and one with the same loss in every year, which cannot rank anything."""
    return [
        (tie.guessed, second, -tie.amount, links.sim_set_id, j)
        for j, tie in enumerate(links.ties)
        if tie.loss_share >= _MINOR_GROUP_SHARE and float(np.ptp(tie.annual)) > 0.0
        for second in (False, True)
    ]


def _even_scores(tie: TableTie) -> tuple[np.ndarray, float]:
    """Normal score of each native year, equal years alike, scaled to spread 1; and the spread it had.

    The spread is 1 when all years differ and small when few years have a loss.
    """
    if tie.scores is None:
        tie.scores = _unit_spread(*_tie_scores(tie.annual))
    return tie.scores


def _unit_spread(score: np.ndarray, coefs: np.ndarray) -> tuple[np.ndarray, float]:
    spread = float(np.sqrt(max(float(coefs[1]), 1e-12)))
    return (score / spread).astype(np.float32), spread


def _corr(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Mean products of scores with spread 1, row by row."""
    return (np.atleast_2d(a) @ np.atleast_2d(b).T).astype(np.float64) / a.shape[-1]


class _Ranking:
    """The ties that rank the years of one map, picked by going down one list.

    A tie is taken when the ties taken before it would not give it its rho already (less than half
    of it the first time it comes up, see `RankKey`), when it can have a clearly better one beside
    them, and when there is room: `MAX_RANKS_PER_REGION` ties to one master region, `MAX_TIES` in
    all. What is taken thus depends on the set of tables only, not on the order they came in, and
    a tie never takes a place that one further up the list needs.
    """

    def __init__(self, master: YeltTable, book_trials: int, taken: Sequence[TableTie] = ()) -> None:
        self.master, self.book_trials, self.taken = master, book_trials, list(taken)
        self._held: dict[tuple[int, ...], tuple[np.ndarray, np.ndarray]] = {}

    def _target(self, tie: TableTie) -> _MasterTarget:
        return master_target(self.master, self.book_trials, tie.master_keys)

    def _target_corr(self, a: Sequence[TableTie], b: Sequence[TableTie]) -> np.ndarray:
        def one(x: TableTie, y: TableTie) -> float:
            if x.master_keys == y.master_keys:
                return 1.0
            p, q = self._target(x), self._target(y)
            return float(np.dot(p.score, q.score)) / self.book_trials / max(p.spread * q.spread, 1e-12)

        return np.array([[one(x, y) for y in b] for x in a]).reshape(len(a), len(b))

    def _scale(self, ties: Sequence[TableTie]) -> np.ndarray:
        return np.array([_even_scores(tie)[1] * self._target(tie).spread for tie in ties])

    def _can_have(self, ties: Sequence[TableTie]) -> np.ndarray:
        x = np.stack([_even_scores(tie)[0] for tie in ties])
        return _rhos_that_can_hold(
            _corr(x, x),
            self._target_corr(ties, ties),
            np.array([tie.rho for tie in ties]),
            self._scale(ties),
            np.array([tie.standing for tie in ties]),
        )

    def _expected(self, tie: TableTie) -> float:
        """The rho a tie gets on a map that holds the ties taken so far.

        Ties that stand much lower in their own table do not count: they are the first to be cut.
        """
        carry = tuple(i for i, t in enumerate(self.taken) if t.standing >= 0.5 * tie.standing)
        if not carry:
            return 0.0
        ties = [self.taken[i] for i in carry]
        x = np.stack([_even_scores(t)[0] for t in ties])
        if carry not in self._held:
            self._held[carry] = (
                np.linalg.inv(_corr(x, x) + 0.01 * np.eye(len(x))),
                self._can_have(ties) * self._scale(ties),
            )
        inverse, pulls = self._held[carry]
        got = _corr(_even_scores(tie)[0], x)[0] @ inverse @ (pulls * self._target_corr(ties, [tie])[:, 0])
        return float(got) / max(float(self._scale([tie])[0]), 1e-6)

    def wants(self, tie: TableTie, second: bool) -> bool:
        if len(self.taken) >= MAX_TIES or any(tie is t for t in self.taken):
            return False
        if sum(tie.master_keys == t.master_keys for t in self.taken) >= MAX_RANKS_PER_REGION:
            return False
        off = abs(self._expected(tie) - tie.rho)
        if off <= (TIE_TOLERANCE if second else max(TIE_TOLERANCE, 0.5 * tie.rho)):
            return False
        return off - abs(float(self._can_have([*self.taken, tie])[-1]) - tie.rho) > TIE_TOLERANCE

    def take(self, tie: TableTie) -> None:
        self.taken.append(tie)
        self._held = {}


def ties_that_rank(tables: Sequence[TableLinks], master: YeltTable | None, book_trials: int) -> list[RankKey]:
    """The ties whose annual losses rank the years of a catalogue, out of all ties of its tables."""
    if master is None:
        return []
    ranking, out = _Ranking(master, book_trials), []
    for key, tie in sorted(((key, links.ties[key[-1]]) for links in tables for key in _rank_keys(links)), key=lambda x: x[0]):
        if ranking.wants(tie, key[1]):
            ranking.take(tie)
            out.append(key)
    return out


def ties_that_must_rank(
    links: TableLinks, taken: Sequence[tuple[RankKey, TableTie]], master: YeltTable | None, book_trials: int
) -> list[TableTie]:
    """The ties of one more table that would join those that rank the years.

    `taken` is what `ties_that_rank` gave for the other tables. A table that adds nothing changes
    nothing for the others, so the whole list need not be gone through again.
    """
    if master is None:
        return []
    out: dict[int, TableTie] = {}
    for key in sorted(_rank_keys(links)):
        tie = links.ties[key[-1]]
        if _Ranking(master, book_trials, [other for k, other in taken if k < key]).wants(tie, key[1]):
            out[key[-1]] = tie
    return list(out.values())


def only_ties(links: TableLinks, places: Sequence[int]) -> TableLinks:
    """The same table, with only these of its ties to be held by the map."""
    return replace(
        links,
        ties=[tie for j, tie in enumerate(links.ties) if j in places],
        untied=[*links.untied, *(tie for j, tie in enumerate(links.ties) if j not in places)],
    )


def _target_ranks(
    ties: Sequence[TableTie], master: YeltTable, book_trials: int, seed_parts: Sequence[str]
) -> tuple[np.ndarray, list[np.ndarray], np.ndarray]:
    """Which master target each tie has, and the rank of every book year in each of those targets.

    The third result numbers the parts of the master: targets that share a key are one part.

    Years with equal loss (most of all those with none) are ranked at random. Targets that share
    a master key use the same random order, so that a region tied to California and one tied to
    all US quake are not asked to follow two different orders of the same quiet years.
    """
    targets = list(dict.fromkeys(tuple(tie.master_keys) for tie in ties))
    area = list(range(len(targets)))
    for i, keys in enumerate(targets):
        for j in range(i):
            if not set(keys).isdisjoint(targets[j]):
                area = [area[i] if a == area[j] else a for a in area]
    ranks = [
        _random_tie_ranks(
            master_target(master, book_trials, keys).annual,
            _rng_for(*seed_parts, "target", min(k for a, ks in zip(area, targets) if a == area[i] for k in ks)),
        )
        for i, keys in enumerate(targets)
    ]
    return np.array([targets.index(tuple(tie.master_keys)) for tie in ties]), ranks, np.array(area)


def _rhos_that_can_hold(
    x_corr: np.ndarray,
    t_corr: np.ndarray,
    rhos: np.ndarray,
    scale: np.ndarray,
    standing: np.ndarray,
    room: np.ndarray | None = None,
) -> np.ndarray:
    """The rho each tie can have when all are held at once. Equal to `rhos` when they all fit.

    Regions that never share an event cannot all be tied at 0.70 to one master region: a
    master year can follow only so many unrelated series (the squares of their rhos add up to
    at most 1). Regions that move together can, and must then have much the same rho. When the
    ties asked for do not fit, the nearest ones that do are taken, where a miss counts by the
    square of `standing`, the tie's loss as a part of the largest tie of its table: the main
    region of every table counts the same, and the small regions pay.

    `x_corr` and `t_corr` are the correlations of the native scores and of the master scores,
    where years with equal loss have equal scores. Years with no loss have no order, so they
    follow no order of the master, and a tie of `rho` shows up in the scores as `rho * scale`. A
    region with few loss years thus takes little room. `room` is the part of a tie's spread that
    the master may explain (default 1, less a little slack). Rhos, so scaled, fit when what the
    master does not explain, `x_corr - rho rho' t_corr`, is a real spread (positive definite).
    Those rhos form a convex set. The nearest point in it is found by Newton steps on the distance
    plus a wall at the edge of the set, which is made ever thinner.
    """
    scale = np.maximum(np.asarray(scale, dtype=np.float64), 1e-6)
    want = np.minimum(np.asarray(rhos, dtype=np.float64), 0.999) * scale
    g = len(want)
    if room is None:
        room = np.full(g, 1.0 - min(_TIE_SLACK, 0.5 * (1.0 - float(np.max(want)) ** 2)))
    spread = np.sqrt(np.outer(room, room)) * x_corr + _SPREAD_FLOOR * np.eye(g)

    def inside(rho: np.ndarray) -> np.ndarray | None:
        """Cholesky factor of the spread left over, or None when these rhos do not fit."""
        try:
            return np.linalg.cholesky(spread - np.outer(rho, rho) * t_corr)
        except np.linalg.LinAlgError:
            return None

    if inside(want) is not None:
        return want / scale
    weight = (np.maximum(np.asarray(standing, dtype=np.float64), 1e-3) / scale) ** 2
    weight /= weight.max()

    def cost(rho: np.ndarray, factor: np.ndarray, wall: float) -> float:
        # Include box log-barriers on (0, want) so every Newton iterate stays strictly inside
        # BOTH the PSD cone AND the [0, want] box — preventing post-hoc clip from exiting PSD (`H-07.3`).
        box = 0.0
        for i in range(g):
            if want[i] > 1e-12:
                lo_gap = float(rho[i])
                hi_gap = float(want[i] - rho[i])
                if lo_gap <= 0.0 or hi_gap <= 0.0:
                    return float("inf")
                box -= wall * (math.log(lo_gap) + math.log(hi_gap))
        return float(np.sum(weight * (rho - want) ** 2) - 2.0 * wall * np.sum(np.log(np.diag(factor))) + box)

    # Start strictly inside (0, want) and inside the PSD cone.
    rho = np.where(want > 1e-12, 0.5 * want, 0.0)
    factor = inside(rho)
    while factor is None and float(np.max(rho)) > 1e-9:
        rho = 0.5 * rho
        factor = inside(rho)
    if factor is None:
        rho = np.zeros(g)
        factor = inside(rho)
        if factor is None:  # cannot happen with true correlations
            return rho
    active = want > 1e-12
    for wall in 10.0 ** -np.arange(1.0, 7.0):
        for _ in range(30):
            left = np.linalg.inv(spread - np.outer(rho, rho) * t_corr)
            pull = t_corr * rho
            across = pull @ left
            box_grad = np.zeros(g, dtype=np.float64)
            box_hess = np.zeros(g, dtype=np.float64)
            for i in range(g):
                if active[i]:
                    lo_gap = max(float(rho[i]), 1e-15)
                    hi_gap = max(float(want[i] - rho[i]), 1e-15)
                    box_grad[i] = wall * (1.0 / hi_gap - 1.0 / lo_gap)
                    box_hess[i] = wall * (1.0 / (hi_gap * hi_gap) + 1.0 / (lo_gap * lo_gap))
            slope = 2.0 * weight * (rho - want) + 2.0 * wall * (left * t_corr) @ rho + box_grad
            bend = (
                2.0 * np.diag(weight)
                + np.diag(box_hess)
                + 2.0 * wall * (across * across.T + left * (across @ pull.T) + left * t_corr)
            )
            step = -np.linalg.solve(bend, slope)
            step = np.where(active, step, 0.0)
            now, size = cost(rho, factor, wall), 1.0
            while size > 1e-9:
                cand = rho + size * step
                if np.all(~active | ((cand > 0.0) & (cand < want))):
                    factor_new = inside(cand)
                    if factor_new is not None and cost(cand, factor_new, wall) <= now:
                        rho, factor = cand, factor_new
                        break
                size *= 0.5
            if size <= 1e-9 or float(np.max(np.abs(size * step))) < 1e-5:
                break
    clipped = np.clip(rho, 0.0, want)
    if inside(clipped) is None:
        # Safety guarantee: if rounding near the boundary exited the PSD cone, shrink toward 0.
        lo_a, hi_a = 0.0, 1.0
        for _ in range(32):
            mid_a = 0.5 * (lo_a + hi_a)
            if inside(mid_a * clipped) is not None:
                lo_a = mid_a
            else:
                hi_a = mid_a
        clipped = lo_a * clipped
    return clipped / scale


def _joint_year_match(
    x: np.ndarray,
    quiet: Sequence[np.ndarray],
    t: np.ndarray,
    target_of: np.ndarray,
    rhos: np.ndarray,
    together: np.ndarray,
    measure: Callable[[np.ndarray], np.ndarray],
    ask_again: Callable[[np.ndarray, np.ndarray], np.ndarray | None],
    start: np.ndarray,
    rng: np.random.Generator,
) -> np.ndarray:
    """Place native years on book years so that every tie holds at once.

    `x[j]` is the normal score of each slot (a native year) for tie j, `t[i]` the normal score
    of each book year for master target i, `target_of[j]` the target of tie j, `start` a first
    placing (slot for each book year). `together[j, k]` says how much ties j and k move as one,
    and `measure(place)` is the rho each tie really has.

    For one tie, a Gaussian copula at rho makes a placing more likely by exp(pull * x * t) with
    pull = rho / (1 - rho^2). For several ties at once the factors multiply. Two book years swap
    their slots when that makes the placing more likely, and otherwise with the probability
    that keeps the draw fair (Metropolis rule). Whole years swap, so every slot stays used once.
    Extra swaps are tried in the top 1% of each target: those years make the tail of the book.
    The pulls are then corrected by what each tie measures. When more swaps do not help and a tie
    is still short, `ask_again(rhos, got)` is called once. It gives the rhos to go for instead,
    or None to stop.

    `quiet[j]` are the slots where tie j has no loss. All that is known of their scores is that
    they are the lowest ones. Where ties compete, those scores are drawn anew on the way, as the
    copula has them given where the years are now. A fixed order would have to be followed for
    no reason, and would take room from the ties of other regions.
    """
    n = int(len(start))
    place = start.astype(np.int64, copy=True)
    x = x.copy()

    def strength(r: np.ndarray) -> np.ndarray:
        r = np.clip(r, -0.99, 0.999)
        return r / (1.0 - r * r)

    share_out = np.linalg.inv(together + 0.05 * np.eye(len(rhos)))
    pull = np.clip(share_out @ strength(rhos), 0.0, strength(rhos))
    limit = 2.0 * float(np.max(strength(rhos)))

    def pulls() -> list[np.ndarray]:
        """What draws each placed year to each target."""
        out = []
        for i in range(len(t)):
            by_slot = np.zeros(n, dtype=np.float32)
            for j in np.flatnonzero(target_of == i):
                by_slot += np.float32(pull[j]) * x[j]
            out.append(by_slot[place])
        return out

    low = [np.sort(x[j][slots]) for j, slots in enumerate(quiet)]

    def draw_quiet_years() -> None:
        at = np.empty(n, dtype=np.int64)
        at[place] = np.arange(n)
        for j, slots in enumerate(quiet):
            if slots.size:
                score = np.float32(rhos[j]) * t[target_of[j]][at[slots]]
                score += np.float32(np.sqrt(1.0 - min(rhos[j], 1.0) ** 2)) * rng.standard_normal(slots.size, dtype=np.float32)
                x[j][slots[np.argsort(score)]] = low[j]

    draw_quiet_years()
    y = pulls()
    by_target = [np.argsort(col, kind="stable") for col in t]
    top = max(2, n // 100)
    stride = (n - top) // top

    def swap(a: np.ndarray, b: np.ndarray) -> None:
        gain = np.zeros(a.size, dtype=np.float32)
        held = []
        for yi, ti in zip(y, t):
            ya, yb = yi.take(a), yi.take(b)
            held.append((ya, yb))
            gain += (ya - yb) * (ti.take(b) - ti.take(a))
        yes = np.flatnonzero(rng.standard_exponential(a.size, dtype=np.float32) > -gain)
        a, b = a[yes], b[yes]
        pa = place.take(a)
        place[a] = place.take(b)
        place[b] = pa
        for yi, (ya, yb) in zip(y, held):
            yi[a] = yb.take(yes)
            yi[b] = ya.take(yes)

    def pairs(order: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Pairs of book years a random distance apart in the ranking of one target."""
        m = int(order.size)
        gap = int(np.exp(rng.uniform(0.0, np.log(m // 2)))) if m >= 4 else 1
        first = int(rng.integers(0, min(2 * gap, m - 2 * gap + 1)))
        blocks = order[first : first + ((m - first) // (2 * gap)) * 2 * gap].reshape(-1, 2, gap)
        return blocks[:, 0].ravel(), blocks[:, 1].ravel()

    # Stops when the ties are there, or when more swaps no longer bring them closer.
    last, asked_again = np.inf, False
    at_least = max(60, 10 * len(t) ** 2)
    for sweep in range(1, 120 * max(2, len(t)) + 1):
        for _ in range(3):
            swap(*pairs(by_target[int(rng.integers(len(t)))]))
        for _ in range(8):
            swap(*pairs(by_target[int(rng.integers(len(t)))][-top:]))
            order = by_target[int(rng.integers(len(t)))]
            other = order[int(rng.integers(stride)) : n - top : stride][:top]
            high = np.roll(order[n - top :], int(rng.integers(top)))[: other.size]
            swap(high, other)
        if sweep % 15 == 0:
            got = measure(place)
            off = float(np.max(np.abs(rhos - got)))
            if sweep >= at_least and (off < 0.01 or last - off < 0.002):
                fewer = None if asked_again else ask_again(rhos, got)
                if fewer is None:
                    break
                rhos, off, asked_again = fewer, np.inf, True
            last = off
            # Losses are not quite normal, and tables that share events pull on each other's tie:
            # pull more where a tie is too weak and less where it is too strong. Ties that move
            # together share the change.
            pull = np.clip(pull + 0.8 * share_out @ (strength(rhos) - strength(got)), -limit, limit)
            draw_quiet_years()
            y = pulls()
    return place


def build_book_year_map(
    references: Sequence[YeltTable | TableLinks],
    master: YeltTable | None,
    *,
    book_trials: int = BOOK_TRIALS,
    catalogue_key: str = "",
    default_overlap_rho: float = DEFAULT_OVERLAP_RHO,
    peril_region_rho: dict[str, float] | None = None,
    region_members: dict[str, list[str]] | None = None,
) -> BookYearMap:
    """Build the one native-year to book-year map for a vendor catalogue.

    `references` are tables on the catalogue (same trial count), or their `table_links`.
    Their annual losses rank the native years; nothing else of them is used. Rules:

    - Region-perils of a table that ever share an occurrence form one link group.
    - A link group is tied to the master when any of its keys has a master match
      (`resolve_master_links`). Its target is the master's annual loss over the matched
      master keys. Its rho is ONE number: the loss-weighted average of the settings of
      its matched keys (a per-key setting where given, else the default). A group must
      have one rho because its years move as one block.
    - At most `MAX_LINK_GROUPS` groups of a table are tied separately (largest loss first);
      the smaller ones are pooled into one group.
    - Every link group of every reference is one tie. All ties are held by ONE whole-year
      permutation. With one tie this is the exact rank match. With several, a first placing
      in nested rank bins is refined by `_joint_year_match`, which draws the ties together.
      Ties that compete for the same master losses and cannot all hold are cut first, the
      smallest the most (`_rhos_that_can_hold`). `achievedRho` in the report shows what was
      reached.
    - Groups with no master match, or rho 0, are not tied; their years ride along.
    - The order the references are given in does not matter.
    """
    refs = [
        r
        if isinstance(r, TableLinks)
        else table_links(
            r,
            master,
            book_trials=book_trials,
            default_overlap_rho=default_overlap_rho,
            peril_region_rho=peril_region_rho,
            region_members=region_members,
        )
        for r in references
        if r is not None
    ]
    if not refs:
        raise ValueError("At least one reference table is needed to build a catalogue year map.")
    refs.sort(key=lambda r: (r.sim_set_id, r.content_hash))
    n = int(refs[0].num_trials)
    book_trials = int(book_trials)
    if n <= 0 or book_trials <= 0:
        raise ValueError("Trial counts must be positive to map a YELT onto the master book.")
    if any(int(r.num_trials) != n for r in refs):
        raise ValueError("All reference tables of one catalogue must have the same trial count.")
    master_id = master.sim_set_id if master is not None else ""
    ref_ids = [f"{r.sim_set_id}:{r.content_hash}" for r in refs]
    seed_parts = (BOOK_MAPPER_VERSION, catalogue_key, ",".join(ref_ids), master_id, str(n), str(book_trials))

    # Each table counts the same, whatever its size: losses are divided by the table's total.
    total_annual = np.zeros(n, dtype=np.float64)
    ties: list[tuple[str, TableTie]] = []
    key_links: dict[str, dict] = {}
    for ref in refs:
        weight = 1.0 / ref.total_loss if (len(refs) > 1 and ref.total_loss > 0.0) else 1.0
        for tie in [*ref.ties, *ref.untied]:
            total_annual += tie.annual * weight
        ties.extend((ref.sim_set_id, tie) for tie in ref.ties)
        for row in ref.rows:
            key_links.setdefault(normalise_rp_key(row["key"]), {k: v for k, v in row.items() if k != "loss"})
    ties.sort(key=lambda item: (item[1].pooled, -item[1].loss_share))
    if len(ties) > MAX_TIES:
        rest = [tie for _sid, tie in ties[MAX_TIES - 1 :]]
        weights = [max(tie.loss_share, 1e-12) for tie in rest]
        ties = ties[: MAX_TIES - 1] + [
            (
                "",
                TableTie(
                    norm_keys=sorted({k for tie in rest for k in tie.norm_keys}),
                    raw_keys=sorted({k for tie in rest for k in tie.raw_keys}),
                    master_keys=sorted({k for tie in rest for k in tie.master_keys}),
                    rho=round(sum(w * tie.rho for w, tie in zip(weights, rest)) / sum(weights), 4),
                    annual=sum(tie.annual * (w / max(float(tie.annual.sum()), 1e-300)) for w, tie in zip(weights, rest)),
                    loss_share=float(sum(weights)),
                    standing=max(tie.standing for tie in rest),
                    pooled=True,
                ),
            )
        ]
    link_groups = [
        {
            "group": i,
            "table": sid,
            "keys": list(tie.raw_keys),
            "appliedRho": tie.rho,
            "masterKeys": list(tie.master_keys),
            "pooled": tie.pooled,
        }
        for i, (sid, tie) in enumerate(ties)
    ]

    def _finish(source_year_for_dest: np.ndarray) -> BookYearMap:
        years = np.ascontiguousarray(source_year_for_dest, dtype=np.int32)
        return BookYearMap(
            catalogue_key=catalogue_key,
            num_native_trials=n,
            book_trials=book_trials,
            source_year_for_dest=years,
            key_links=key_links,
            link_groups=link_groups,
            reference_ids=[r.sim_set_id for r in refs],
            master_id=master_id,
            map_hash=year_map_hash(catalogue_key, n, book_trials, years),
            default_overlap_rho=float(default_overlap_rho),
            peril_region_rho={str(k): float(v) for k, v in (peril_region_rho or {}).items()},
        )

    slots = _expand_slots(total_annual, book_trials)
    if not ties or master is None:
        return _finish(slots[_rng_for(*seed_parts, "free").permutation(book_trials)])

    # Equal losses (above all the years with none) are ranked at random.
    native_cols = [
        _random_tie_ranks(tie.annual[slots], _rng_for(*seed_parts, "link", sid, ",".join(tie.norm_keys)))
        for sid, tie in ties
    ]
    target_of, target_cols, area = _target_ranks([tie for _sid, tie in ties], master, book_trials, seed_parts)
    uses = np.bincount(slots, minlength=n)
    natives = [_tie_scores(tie.annual, uses) for _sid, tie in ties]
    targets = [master_target(master, book_trials, tie.master_keys) for _sid, tie in ties]
    even, spreads = zip(*(_unit_spread(*found) for found in natives))
    first_of = [int(np.flatnonzero(target_of == i)[0]) for i in range(len(target_cols))]
    even_t = np.stack([_unit_spread(targets[j].score, targets[j].coefs)[0] for j in first_of])
    even_x = np.stack(even)
    x_corr = _corr(even_x * uses / uses.mean(), even_x)
    t_corr = _corr(even_t, even_t)[np.ix_(target_of, target_of)]
    scale = np.array(spreads) * np.array([target.spread for target in targets])
    rhos = wanted = np.array([tie.rho for _sid, tie in ties])
    # A region that is small in one table can be the main region of another. Ties that move
    # together are held or lost together, so each stands as high as the one it moves with.
    standing = np.max(np.array([tie.standing for _sid, tie in ties]) * np.clip(x_corr * t_corr, 0.0, 1.0), axis=1)
    z_of_rank = _norm_ppf((np.arange(book_trials, dtype=np.float64) + 0.5) / book_trials).astype(np.float32)
    x = z_of_rank[np.stack(native_cols)]
    t = z_of_rank[np.stack(target_cols)]
    if len(ties) > 1:
        # What can hold if the years without loss cost nothing, and what holds even if they must
        # follow the master too. The truth is between the two. A main region asks for the first,
        # a small one for not much more than the second, so that it does not weaken a main one.
        at_best = _rhos_that_can_hold(x_corr, t_corr, wanted, scale, standing)
        for_sure = _rhos_that_can_hold(
            _corr(x, x), _corr(t, t)[np.ix_(target_of, target_of)], wanted, np.ones(len(ties)), standing
        )
        rhos = np.minimum(at_best, for_sure + standing**2 * np.maximum(at_best - for_sure, 0.0))

    # A first placing by the largest ties: the first column gets the finest rank bins over all
    # years, each later one is matched inside the bins of the ones before it.
    noise = _rng_for(*seed_parts, "noise").standard_normal((min(3, len(ties)), book_trials))
    scores = [
        rhos[j] * t[target_of[j]] + np.sqrt(max(0.0, 1.0 - float(rhos[j]) ** 2)) * noise[j]
        for j in range(len(noise))
    ]
    book_cols = [np.argsort(np.argsort(score, kind="stable"), kind="stable") for score in scores]
    dest_to_slot = np.empty(book_trials, dtype=np.int64)
    dest_to_slot[_nested_order(book_cols)] = _nested_order(native_cols[:3])
    if len(ties) > 1 and book_trials >= 200:
        curves = [_RhoScale(coefs, target.coefs) for (_score, coefs), target in zip(natives, targets)]
        by_slot = even_x[:, slots]

        def _measure(place: np.ndarray) -> np.ndarray:
            return np.array(
                [
                    curve.rho(float(np.dot(by_slot[j][place], even_t[target_of[j]])) / book_trials * float(scale[j]))
                    for j, curve in enumerate(curves)
                ]
            )

        room = np.ones(len(ties))

        def _ask_again(asked: np.ndarray, got: np.ndarray) -> np.ndarray | None:
            """Share out the room the years turned out to have, where ties of one part of the master fell short."""
            fell_short = False
            for part in np.unique(area):
                mine = np.flatnonzero(area[target_of] == part)
                if float(np.max((asked - got)[mine])) > 0.02:
                    r = np.maximum(got[mine], 0.0) * scale[mine]
                    own = np.ix_(mine, mine)
                    used = np.linalg.solve(x_corr[own] + _SPREAD_FLOOR * np.eye(len(mine)), np.outer(r, r) * t_corr[own])
                    room[mine] = np.minimum(room[mine], max(float(np.max(np.linalg.eigvals(used).real)), 0.01))
                    fell_short = True
            if not fell_short:
                return None
            fewer = _rhos_that_can_hold(x_corr, t_corr, wanted, scale, standing, np.minimum(room, 1.0 - _TIE_SLACK * (room >= 1.0)))
            return fewer if float(np.max(np.abs(fewer - asked))) > 0.01 else None

        crowded = [np.count_nonzero(area[target_of] == area[target_of[j]]) > 1 for j in range(len(ties))]
        quiet = [
            np.flatnonzero(tie.annual[slots] <= 0.0) if crowd else np.empty(0, dtype=np.int64)
            for (_sid, tie), crowd in zip(ties, crowded)
        ]
        dest_to_slot = _joint_year_match(
            x, quiet, t, target_of, rhos, x_corr * t_corr, _measure, _ask_again, dest_to_slot,
            _rng_for(*seed_parts, "joint"),
        )
    return _finish(slots[dest_to_slot])


def year_map_hash(catalogue_key: str, n: int, book_trials: int, source_year_for_dest: np.ndarray) -> str:
    """Hash that names a catalogue year map. Also used to check a map read back from disk."""
    return canonical_hash(
        {
            "mapper": BOOK_MAPPER_VERSION,
            "catalogue": catalogue_key,
            "n": int(n),
            "book": int(book_trials),
            "years": hashlib.sha256(np.ascontiguousarray(source_year_for_dest, dtype=np.int32).tobytes()).hexdigest(),
        }
    )


def _ride_target_keys(tie: TableTie, master_keys: list[str]) -> list[str]:
    """Master keys to measure an unmatched group against: the same perils, else the whole master."""
    perils = {_split_area_peril(k)[1] for k in tie.norm_keys}
    same = [k for k in master_keys if _split_area_peril(normalise_rp_key(k))[1] in perils]
    return same or list(master_keys)


def book_view_report(
    table: YeltTable | TableLinks,
    year_map: BookYearMap,
    master: YeltTable | None = None,
    *,
    region_members: dict[str, list[str]] | None = None,
    native: YeltTable | None = None,
) -> dict:
    """What this table asked of the master and what it got, per region-peril key.

    - `configuredRho`: the per-key setting, or the default.
    - `appliedRho`: the one rho asked for the key's link group (0 when the key is not tied).
    - `achievedRho`: the rho the placed years really have with the master, on the same scale,
      measured for the whole link group. A group with no master match can still move with the
      master, because its years are the catalogue's years; it is measured against the master's
      keys of the same peril.
    - `keysNotTiedToMaster`: keys whose years in fact do not move with the master.
    Tables can hold thousands of keys. The rows with the most loss are listed and the rest counted.

    `lossScale` is what the key's losses are multiplied by in the book view and `aalDrift` is
    how far its book AAL is from its native AAL (0.1 = 10% higher), see `region_scaling`.
    `keysWithAalDrift` lists the keys whose AAL is not kept. Both need the losses: when `table`
    is only its links, pass the table itself as `native`.
    """
    links = (
        table
        if isinstance(table, TableLinks)
        else table_links(
            table,
            master,
            book_trials=year_map.book_trials,
            default_overlap_rho=year_map.default_overlap_rho,
            peril_region_rho=year_map.peril_region_rho,
            region_members=region_members,
        )
    )
    master_keys, _ = _master_key_view(master, year_map.book_trials)
    achieved: dict[str, float] = {}
    by_luck: dict[str, float] = {}  # rho a group can show by luck alone; large when few years have a loss
    if master is not None and master_keys:
        for tie in [*links.ties, *links.untied]:
            target = master_target(master, year_map.book_trials, tie.master_keys or _ride_target_keys(tie, master_keys))
            got = round(achieved_rho(tie.annual, year_map.source_year_for_dest, target), 4)
            achieved.update(dict.fromkeys(tie.norm_keys, got))
            loss_years = max(1, int(np.count_nonzero(tie.annual)))
            by_luck.update(dict.fromkeys(tie.norm_keys, 3.0 / float(np.sqrt(loss_years))))

    rows: list[dict] = []
    untied: list[str] = []
    drifting: list[str] = []
    losses_of = native if native is not None else (table if isinstance(table, YeltTable) else None)
    n = int(links.num_trials)
    scaling: dict[str, tuple[float, float]] = {}
    if losses_of is not None and losses_of.losses.size and n != year_map.book_trials and year_map.book_trials % n != 0:
        factor, drift = region_scaling(
            losses_of.rp_ids, losses_of.losses, losses_of.trial_ids, year_map.source_year_for_dest, n
        )
        keys = rp_keys_for(losses_of)
        scaling = {
            keys[i] if i < len(keys) else f"RP-{i}": (float(factor[i]), float(drift[i])) for i in range(factor.size)
        }
    for entry in sorted(links.rows, key=lambda r: -r["loss"]):
        row = {k: v for k, v in entry.items() if k != "loss"}
        got = achieved.get(normalise_rp_key(row["key"]), 0.0)
        applied = float(row["appliedRho"])
        notes: list[str] = []
        if applied > 0.0:
            tied = got >= min(_UNTIED_BELOW, 0.5 * applied)
            if abs(applied - float(row["configuredRho"])) > 5e-5:
                notes.append("This key shares events with other keys, so one loss-weighted rho is used for the whole group.")
            if abs(got - applied) > TIE_TOLERANCE:
                notes.append("This catalogue's years cannot follow every region and table as closely as asked; the achieved rho is what this key got.")
        else:
            tied = abs(got) >= max(_UNTIED_BELOW, by_luck.get(normalise_rp_key(row["key"]), 0.0))
            if row["match"] == MATCH_NONE and tied:
                notes.append("No master region matches this key by name. Its years follow its catalogue, which is tied to the master.")
            elif row["match"] == MATCH_NONE:
                notes.append("No master region matches this key. It is not tied to the master book.")
            elif tied:
                notes.append("The rho set is 0, but its years follow its catalogue, which is tied to the master.")
            else:
                notes.append("Matched, but the rho applied is 0. It is not tied to the master book.")
        row["achievedRho"] = got
        row["matchIsGuess"] = row["match"] in _GUESSED
        row["note"] = " ".join(notes)
        scale, aal_drift = scaling.get(row["key"], (1.0, 0.0))
        row["lossScale"] = round(scale, 8)
        row["aalDrift"] = round(aal_drift, 6)
        if abs(aal_drift) > 1e-9:
            drifting.append(row["key"])
        if not tied:
            untied.append(row["key"])
        rows.append(row)
    return {
        "catalogueKey": year_map.catalogue_key,
        "mapperVersion": BOOK_MAPPER_VERSION,
        "mapHash": year_map.map_hash,
        "referenceSimSetIds": list(year_map.reference_ids),
        "masterSimSetId": year_map.master_id,
        "keyCount": len(rows),
        "keysHidden": max(0, len(rows) - REPORT_MAX_KEYS),
        "keys": [{**row, "masterKeys": row["masterKeys"][:REPORT_MAX_KEYS]} for row in rows[:REPORT_MAX_KEYS]],
        "keysNotTiedToMaster": untied[:REPORT_MAX_KEYS],
        "keysNotTiedCount": len(untied),
        "keysMatchedByGuess": [row["key"] for row in rows if row["matchIsGuess"]][:REPORT_MAX_KEYS],
        "keysWithAalDrift": drifting[:REPORT_MAX_KEYS],
    }


def region_scaling(
    rp_ids: np.ndarray, losses: np.ndarray, trial_ids: np.ndarray, source_year_for_dest: np.ndarray, num_native: int
) -> tuple[np.ndarray, np.ndarray]:
    """`(factor, drift)` per region-peril id for a table moved with `source_year_for_dest`.

    When the native trial count does not divide the book, native years are not all used the
    same number of times, so a region's average annual loss (AAL) moves. `factor` is what its
    losses are multiplied by. It makes the AAL exact when that takes at most
    `REGION_SCALE_TOLERANCE`; otherwise it is 1, because a single loss must not change size
    (up to about double) only because its region is hit in a few years. `drift` is the
    region's book AAL over its native AAL, less 1, after the factor: 0 where the AAL is exact,
    -1 where no year that hits the region was used.
    """
    n_rp = int(rp_ids.max()) + 1 if rp_ids.size else 0
    uses = np.bincount(source_year_for_dest, minlength=num_native).astype(np.float64)
    rp = rp_ids.astype(np.int64)
    native_aal = np.bincount(rp, weights=losses, minlength=n_rp) / num_native
    book_aal = np.bincount(
        rp, weights=losses * uses[trial_ids.astype(np.int64) - 1], minlength=n_rp
    ) / int(source_year_for_dest.shape[0])
    factor = np.ones(n_rp, dtype=np.float64)
    hit = book_aal > 0.0
    wanted = np.divide(native_aal, book_aal, out=np.ones(n_rp, dtype=np.float64), where=hit)
    near = hit & (np.abs(wanted - 1.0) <= REGION_SCALE_TOLERANCE)
    factor[near] = wanted[near]
    drift = np.divide(book_aal * factor, native_aal, out=np.ones(n_rp, dtype=np.float64), where=native_aal > 0.0) - 1.0
    drift[near] = 0.0
    return factor, drift


def _apply_year_map(
    native: YeltTable,
    year_map: BookYearMap,
    *,
    out_id: str,
    out_name: str,
    master_hash: str,
    cross_vendor_mapped: bool = True,
) -> YeltTable:
    """Move whole native years of `native` onto book years with the catalogue map."""
    n = int(native.num_trials)
    book_trials = int(year_map.book_trials)
    native_gl_raw = getattr(native, "group_losses", None)
    valid_gl: dict[str, np.ndarray] = (
        {str(k): v for k, v in native_gl_raw.items() if len(v) == len(native.losses)}
        if isinstance(native_gl_raw, dict) and native_gl_raw
        else {}
    )
    if _occurrence_sorted(native.trial_ids, native.event_ids, native.day_of_year):
        src_trials, src_events, src_days = native.trial_ids, native.event_ids, native.day_of_year
        src_rps, src_losses, src_gl = native.rp_ids, native.losses, valid_gl
    else:
        s_ord = np.lexsort((native.event_ids, native.day_of_year, native.trial_ids))
        src_trials = native.trial_ids[s_ord]
        src_events = native.event_ids[s_ord]
        src_days = native.day_of_year[s_ord]
        src_rps = native.rp_ids[s_ord]
        src_losses = native.losses[s_ord]
        src_gl = {gk: gv[s_ord] for gk, gv in valid_gl.items()}

    gl_keys = sorted(src_gl.keys())
    source_year_for_dest = np.ascontiguousarray(year_map.source_year_for_dest, dtype=np.int32)
    if hasattr(rle, "emit_mapped_years_rust"):
        gl_cols = [np.ascontiguousarray(src_gl[gk], dtype=np.float64) for gk in gl_keys] if gl_keys else None
        trial_ids, event_ids, days, rp_ids, losses, out_groups = rle.emit_mapped_years_rust(
            np.ascontiguousarray(src_trials, dtype=np.uint32),
            np.ascontiguousarray(src_events, dtype=np.uint64),
            np.ascontiguousarray(src_days, dtype=np.uint16),
            np.ascontiguousarray(src_rps, dtype=np.int32),
            np.ascontiguousarray(src_losses, dtype=np.float64),
            n,
            source_year_for_dest,
            1.0,
            gl_cols,
        )
        trial_ids = np.ascontiguousarray(trial_ids, dtype=np.uint32)
        event_ids = np.ascontiguousarray(event_ids, dtype=np.uint64)
        days = np.ascontiguousarray(days, dtype=np.uint16)
        rp_ids = np.ascontiguousarray(rp_ids, dtype=np.int32)
        losses = np.ascontiguousarray(losses, dtype=np.float64)
        emitted_gl = {gk: np.ascontiguousarray(g, dtype=np.float64) for gk, g in zip(gl_keys, out_groups)}
    else:
        dest_trials, row_idx = _compute_emit_row_idx(src_trials, src_losses, n, source_year_for_dest)
        if row_idx is None:
            trial_ids = np.zeros(0, dtype=np.uint32)
            event_ids = np.zeros(0, dtype=np.uint64)
            days = np.zeros(0, dtype=np.uint16)
            rp_ids = np.zeros(0, dtype=np.int32)
            losses = np.zeros(0, dtype=np.float64)
            emitted_gl = {gk: np.zeros(0, dtype=np.float64) for gk in gl_keys}
        else:
            trial_ids = dest_trials
            event_ids = np.ascontiguousarray(src_events[row_idx], dtype=np.uint64)
            days = np.ascontiguousarray(src_days[row_idx], dtype=np.uint16)
            rp_ids = np.ascontiguousarray(src_rps[row_idx], dtype=np.int32)
            losses = np.ascontiguousarray(src_losses[row_idx], dtype=np.float64)
            emitted_gl = {gk: np.ascontiguousarray(src_gl[gk][row_idx], dtype=np.float64) for gk in gl_keys}

    # When N does not divide the book, native years are not all used the same number of
    # times. Scale each region-peril so its average annual loss equals the native one, unless
    # that would resize its losses by more than `REGION_SCALE_TOLERANCE` (see `region_scaling`).
    scale_by_rp: dict[str, float] = {}
    if losses.size and n != book_trials and book_trials % n != 0:
        factor, _drift = region_scaling(src_rps, src_losses, src_trials, source_year_for_dest, n)
        row_factor = factor[rp_ids]
        losses = losses * row_factor
        emitted_gl = {gk: g * row_factor for gk, g in emitted_gl.items()}
        keys = rp_keys_for(native)
        for idx in np.flatnonzero(np.bincount(rp_ids.astype(np.int64), minlength=factor.size)).tolist():
            scale_by_rp[keys[idx] if 0 <= idx < len(keys) else f"RP-{idx}"] = round(float(factor[idx]), 8)

    native_pvm = getattr(native, "peril_vendor_map", None)
    chash = canonical_hash(
        {
            "sim_set_id": out_id,
            "native": native.content_hash,
            "master": master_hash,
            "book_trials": book_trials,
            "mapper": BOOK_MAPPER_VERSION,
            "year_map": year_map.map_hash,
            "scale_by_rp": scale_by_rp,
            "sum_loss": round(float(losses.sum()) if losses.size else 0.0, 4),
            "events": int(len(losses)),
        }
    )
    return YeltTable(
        sim_set_id=out_id,
        name=out_name,
        event_catalog_id=native.event_catalog_id,
        num_trials=book_trials,
        currency=native.currency,
        trial_ids=trial_ids,
        event_ids=event_ids,
        day_of_year=days,
        rp_ids=rp_ids,
        losses=losses,
        content_hash=chash,
        region_peril_keys=list(native.region_peril_keys) if native.region_peril_keys else None,
        group_losses=emitted_gl if valid_gl else None,
        peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
        cross_vendor_mapped=bool(cross_vendor_mapped),
    )


def map_cross_vendor_to_master(
    native: YeltTable,
    master: YeltTable | None,
    *,
    book_trials: int = BOOK_TRIALS,
    sim_set_id: str | None = None,
    default_overlap_rho: float = DEFAULT_OVERLAP_RHO,
    peril_region_rho: dict[str, float] | None = None,
    same_vendor: bool = False,
    year_map: BookYearMap | None = None,
    region_members: dict[str, list[str]] | None = None,
) -> YeltTable:
    """Map a deal YELT onto the book years with its catalogue's year map.

    Whole native years are moved, so every occurrence and the table's own annual
    distribution are kept. Pass the SAME `year_map` for every table on one vendor
    catalogue (see `build_book_year_map`); then the same native year, and with it the
    same events, lands in the same book year for all of them. When `year_map` is not
    given, a map is built from this table alone: right for a table that is the only
    one on its catalogue, but two tables mapped that way do not share book years.
    """
    book_trials = int(book_trials)
    n = int(native.num_trials)
    out_id = sim_set_id or book_sim_set_id(native.sim_set_id)
    out_name = f"{native.name} (100k master view)"
    if n <= 0 or book_trials <= 0:
        raise ValueError("Trial counts must be positive to map a YELT onto the master book.")
    if same_vendor and n == book_trials:
        return map_to_book_view(native, master, book_trials=book_trials, sim_set_id=out_id, rho=1.0)
    if native.losses.size == 0:
        native_gl = getattr(native, "group_losses", None)
        native_pvm = getattr(native, "peril_vendor_map", None)
        return YeltTable(
            sim_set_id=out_id,
            name=out_name,
            event_catalog_id=native.event_catalog_id,
            num_trials=book_trials,
            currency=native.currency,
            trial_ids=np.zeros(0, dtype=np.uint32),
            event_ids=np.zeros(0, dtype=np.uint64),
            day_of_year=np.zeros(0, dtype=np.uint16),
            rp_ids=np.zeros(0, dtype=np.int32),
            losses=np.zeros(0, dtype=np.float64),
            content_hash=canonical_hash({"sim_set_id": out_id, "native": native.content_hash, "empty": True}),
            region_peril_keys=list(native.region_peril_keys) if native.region_peril_keys else None,
            group_losses={str(k): np.zeros(0, dtype=np.float64) for k in native_gl} if isinstance(native_gl, dict) and native_gl else None,
            peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
        )

    if year_map is None:
        year_map = build_book_year_map(
            [native],
            master,
            book_trials=book_trials,
            catalogue_key=f"{native.event_catalog_id}|{n}",
            default_overlap_rho=default_overlap_rho,
            peril_region_rho=peril_region_rho,
            region_members=region_members,
        )
    if int(year_map.num_native_trials) != n or int(year_map.book_trials) != book_trials:
        raise ValueError(
            "The catalogue year map does not fit this table: "
            f"map is {year_map.num_native_trials} -> {year_map.book_trials} years, "
            f"table is {n} -> {book_trials}."
        )
    return _apply_year_map(
        native,
        year_map,
        out_id=out_id,
        out_name=out_name,
        master_hash=master.content_hash if master is not None else "",
        cross_vendor_mapped=bool(master is not None and not same_vendor),
    )


# ---------------------------------------------------------------------------
# Deciding whether two tables really sit on the same vendor catalogue
#
# Labels alone (vendor, catalogue id, trial count) are not proof: uploads get a default
# catalogue id, and one vendor catalogue can arrive under several ids (one per peril, or a
# merged table). The rule, in this order:
#
# 1. Same source. A table made in the app from a stored table, or a second load of the same
#    rows, belongs with its source. The store knows this (`SimSetStore._join_family`).
# 2. Real event ids. Tables on one catalogue share occurrences: the same event id in the same
#    native trial on the same day, more often than the same table moved on by a few trials does.
# 3. Event ids that follow a rule (year*1000+k, 1, 2, 3, ..., the year itself). Any two such
#    tables agree on (trial, event), so the ids prove nothing. Only the days can, or else the
#    losses: more agreement than between events with the same place inside other years.
#
# Each group of tables keeps a sample of its occurrences, so that 2 and the days of 3 can be
# checked without loading the other tables.
# ---------------------------------------------------------------------------

OCCURRENCE_SKETCH_SIZE = 262_144
# A file without event ids gets ids from one block of this size; the file's content picks the block.
LOADER_EVENT_BLOCK = 1 << 25
_U64_MAX = np.uint64(0xFFFFFFFFFFFFFFFF)
# Trial shifts used to measure how many occurrences two unrelated tables would share by chance.
_CHANCE_SHIFTS = (1, 7, 101, 1009)
# Two log losses this close are one figure, rounded on its way through a file.
_SAME_LOSS = 1e-4


def _occurrence_hashes(trials: np.ndarray, events: np.ndarray, days: np.ndarray | int) -> np.ndarray:
    """One hash per row of its (trial, event, day)."""
    days = np.asarray(days).astype(np.uint64)
    with np.errstate(over="ignore"):
        h = trials.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)
        h ^= events.astype(np.uint64) + np.uint64(0xD1B54A32D192ED03)
        for mult in (0xBF58476D1CE4E5B9, 0x94D049BB133111EB):
            h ^= h >> np.uint64(30)
            h *= np.uint64(mult)
            h ^= h >> np.uint64(27)
            h += days
        h *= np.uint64(0x9E3779B97F4A7C15)
        h ^= h >> np.uint64(31)
    return h


def _event_ids_count_up(table: YeltTable) -> tuple[bool, bool]:
    """(event ids only ever grow from trial to trial, and they do so without large gaps).

    Both: a plain count 1, 2, 3, ... of the events, which says nothing of the catalogue. Only
    the first: a part of such a count, or a real list of events that each occur once.
    """
    t = table.trial_ids
    e = np.ascontiguousarray(table.event_ids, dtype=np.uint64)
    if not _occurrence_sorted(t, e, None):
        order = np.lexsort((e, t))
        t, e = t[order], e[order]
    if np.any(e[1:] < e[:-1]) or np.any((e[1:] == e[:-1]) & (t[1:] != t[:-1])):
        return False, False  # some event id comes back in a later trial: a real event list
    distinct = 1 + int(np.count_nonzero(e[1:] != e[:-1]))
    span = int(e[-1]) - int(e[0]) + 1
    return True, distinct >= 0.5 * span


def _places_inside_year(table: YeltTable, plain_count: bool) -> np.ndarray | None:
    """Each row's place inside its year when the event ids follow a rule, else None (real ids).

    A rule is a plain count, or the year written in the id (year, year*1000+k, k*1000000+year).
    Handles both single-decimal-shift tables and multi-peril tables where different region-perils
    use different decimal shifts (`H-07.1`).
    """
    t, e = table.trial_ids.astype(np.int64), table.event_ids.astype(np.uint64)
    # Blocks are numbered up to 2^27. The low ones are left out: a user's own ids may sit there.
    block = np.uint64(LOADER_EVENT_BLOCK)
    if int(e.min()) >= LOADER_EVENT_BLOCK << 20 and int((e % block).max()) <= LOADER_EVENT_BLOCK // 8:
        return None
    some = np.linspace(0, e.size - 1, num=min(4096, e.size)).astype(np.int64)
    if np.unique(t[some]).size < 4:
        return None  # too few years to see a rule
    if plain_count:
        first = np.full(int(table.num_trials) + 1, _U64_MAX)
        np.minimum.at(first, t, e)
        return (e - first[t]).astype(np.int64)
    width = np.uint64(10 ** len(str(max(1, int(table.num_trials) - 1))))

    def _match_decimal_rule(t_sub: np.ndarray, e_sub: np.ndarray) -> int | None:
        if np.unique(t_sub).size < 4:
            return None
        for digits in range(16):
            low = np.uint64(10**digits)
            year = ((e_sub // low) % width).astype(np.int64)
            gap = (year - t_sub) % int(width)
            if np.mean(gap == np.median(gap)) >= 0.9:
                return digits
        return None

    global_digits = _match_decimal_rule(t[some], e[some])
    if global_digits is not None:
        low = np.uint64(10**global_digits)
        return ((e // low // width) * low + e % low).astype(np.int64)

    # Multi-peril fallback: check each rp_id separately so mixed shifts (e.g. 60% WS year*1000+k,
    # 40% CS year*10000+k) are still recognized as year-embedded rule IDs (`H-07.1`).
    rps = table.rp_ids
    uniq_rps = np.unique(rps)
    if uniq_rps.size > 1:
        matched_rows = 0
        rp_digits: dict[int, int] = {}
        for rp_val in uniq_rps.tolist():
            idx = np.flatnonzero(rps == rp_val)
            if idx.size < 4:
                continue
            sub_idx = idx[np.linspace(0, idx.size - 1, num=min(1024, idx.size)).astype(np.int64)]
            d_hit = _match_decimal_rule(t[sub_idx], e[sub_idx])
            if d_hit is not None:
                rp_digits[int(rp_val)] = d_hit
                matched_rows += int(idx.size)
        if matched_rows >= 0.9 * e.size:
            out_place = np.zeros(e.size, dtype=np.int64)
            for rp_val, d_hit in rp_digits.items():
                mask = rps == rp_val
                low = np.uint64(10**d_hit)
                out_place[mask] = ((e[mask] // low // width) * low + e[mask] % low).astype(np.int64)
            return out_place
    return None


def _swapped(values: np.ndarray, place: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """The values dealt out again at random between rows with the same place inside their year."""
    out = np.empty_like(values)
    out[np.argsort(place, kind="stable")] = values[np.lexsort((rng.random(place.size), place))]
    return out


def occurrence_sketch(table: YeltTable, size: int = OCCURRENCE_SKETCH_SIZE) -> tuple[np.ndarray, bool]:
    """The `size` smallest hashes of the table's distinct occurrences, sorted.

    The flag is True when the sketch holds every occurrence of the table (fewer than `size`).
    """
    if table.losses.size == 0:
        return np.zeros(0, dtype=np.uint64), True
    return _smallest_hashes(_occurrence_hashes(table.trial_ids, table.event_ids, table.day_of_year), size)


def _distinct(h: np.ndarray) -> np.ndarray:
    """The distinct values, sorted. Much faster than `np.unique` on hashes."""
    h = np.sort(h)
    return h[np.concatenate(([True], h[1:] != h[:-1]))] if h.size else h


def _smallest_hashes(h: np.ndarray, size: int) -> tuple[np.ndarray, bool]:
    if h.size <= size:
        distinct = _distinct(h)
        return distinct, bool(distinct.size < size)
    take = min(int(h.size) - 1, size + size // 4)
    while True:
        cut = np.partition(h, take)[take]
        distinct = _distinct(h[h <= cut])
        if distinct.size >= size:
            return distinct[:size], False
        if take >= int(h.size) - 1:
            return distinct, True
        take = min(int(h.size) - 1, take * 4)


def merge_sketches(
    a: np.ndarray,
    a_complete: bool,
    b: np.ndarray,
    b_complete: bool,
    size: int = OCCURRENCE_SKETCH_SIZE,
) -> tuple[np.ndarray, bool]:
    """Sketch of the union of two sets, from their sketches. An empty sketch adds nothing."""
    if a.size == 0 or b.size == 0:
        return (b, b_complete) if a.size == 0 else (a, a_complete)
    cut = _U64_MAX
    if not a_complete:
        cut = min(cut, a[-1])
    if not b_complete:
        cut = min(cut, b[-1])
    union = _distinct(np.concatenate((a[a <= cut], b[b <= cut])))
    complete = bool(a_complete and b_complete and union.size < size)
    return union[:size], complete


def sketch_overlap(a: np.ndarray, a_complete: bool, b: np.ndarray, b_complete: bool) -> float:
    """Estimated share of the smaller set's occurrences that are also in the other set."""
    if a.size == 0 or b.size == 0:
        return 0.0
    cut = _U64_MAX
    if not a_complete:
        cut = min(cut, a[-1])
    if not b_complete:
        cut = min(cut, b[-1])
    sa = a[a <= cut]
    sb = b[b <= cut]
    if sa.size == 0 or sb.size == 0:
        return 0.0
    common = int(np.intersect1d(sa, sb, assume_unique=True).size)
    return max(common / sa.size, common / sb.size)


def _more_than_chance(shared: float, chance: float, part: float, overlap: Callable[[], float]) -> bool:
    """Proof is at least 20 shared above three times the chance level.

    `part` is the part of the set that the sample holds: 20 is scaled to it, and is at least 8.
    Very small tables pass with 4 when that is at least half of them (`overlap`).
    """
    if shared < 4.0:
        return False
    if shared >= max(8.0, 20.0 * part) + 3.0 * chance:
        return True
    return shared >= 4.0 + 3.0 * chance and overlap() >= 0.5


@dataclass
class LossSample:
    """Loss of each (trial, event) of a table, for the smallest hashes of them, and its place in the year."""

    keys: np.ndarray
    losses: np.ndarray
    place: np.ndarray
    complete: bool


def _most_common_ratio(log_ratios: np.ndarray) -> tuple[float, int]:
    """The log ratio that most events have, and how many have it."""
    ratio = np.sort(log_ratios)
    found = np.searchsorted(ratio, ratio + _SAME_LOSS, side="right") - np.arange(ratio.size)
    at = int(np.argmax(found))
    return float(ratio[at + int(found[at]) // 2]), int(found[at])


def same_losses(a: LossSample, b: LossSample) -> bool:
    """True when two tables hold the same losses on the events they share, or losses with one ratio.

    The same file again, its regions added up, or a share of it. Losses that are equal for many
    events anyway (all 1, or a limit) do not count: only events whose loss changes when the
    losses are swapped between years are looked at, and the swapped losses say what chance gives.
    """
    cut = min([_U64_MAX] + [s.keys[-1] for s in (a, b) if s.keys.size and not s.complete])
    _keys, ia, ib = np.intersect1d(a.keys[a.keys <= cut], b.keys[b.keys <= cut], assume_unique=True, return_indices=True)
    if ia.size < 4:
        return False
    log_a, log_b = np.log(a.losses[ia]), np.log(b.losses)
    common, _count = _most_common_ratio(log_a - log_b[ib])
    swapped = _swapped(log_b, b.place, np.random.default_rng(20_270_101))[ib]
    changed = np.abs(swapped - log_b[ib]) > _SAME_LOSS
    shared, chance = (
        float(np.count_nonzero(changed & (np.abs(log_a - x - common) <= _SAME_LOSS))) for x in (log_b[ib], swapped)
    )
    if np.any(changed):
        # The ratio was picked because it is the most common one. Among many events some ratio always
        # comes up a number of times by luck, and the swapped losses show how many.
        _ratio, by_luck = _most_common_ratio(log_a[changed] - swapped[changed])
        chance = max(chance, (by_luck - 1) / 2.0)
    smaller = min(int(np.count_nonzero(s.keys <= cut)) for s in (a, b))
    return _more_than_chance(shared, chance, float(cut) / 2.0**64, lambda: shared / smaller)


class OccurrenceProbe:
    """What one table has to show which catalogue it came from."""

    def __init__(self, table: YeltTable) -> None:
        self._table = table
        self._place: np.ndarray | None = None
        self._tests: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self.sketch, self.complete = np.zeros(0, dtype=np.uint64), True
        self.ids_count_up = False
        if table.losses.size:
            self.ids_count_up, plain_count = _event_ids_count_up(table)
            self._place = _places_inside_year(table, plain_count)
            self._hashes = _occurrence_hashes(table.trial_ids, table.event_ids, table.day_of_year)
            self.sketch, self.complete = _smallest_hashes(self._hashes, OCCURRENCE_SKETCH_SIZE)

    @property
    def ids_follow_a_rule(self) -> bool:
        return self._place is not None

    def rows_mark(self) -> str:
        """A mark that two tables share only when they hold the same rows, in any order."""
        if not self._table.losses.size:
            return ""
        with np.errstate(over="ignore"):
            h = self._hashes ^ (np.ascontiguousarray(self._table.losses, dtype=np.float64).view(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F))
            h ^= h >> np.uint64(29)
            h *= np.uint64(0xBF58476D1CE4E5B9)
            h ^= h >> np.uint64(32)
            return f"rows:{h.size}:{int(h.sum()):x}:{int(np.bitwise_xor.reduce(h)):x}"

    def loss_sample(self) -> LossSample:
        """The table's loss per (trial, event). Rows without a loss are left out: they prove nothing."""
        t, losses = self._table, self._table.losses
        h = _occurrence_hashes(t.trial_ids, t.event_ids, 0)
        keys, complete = _smallest_hashes(h[losses > 0.0], OCCURRENCE_SKETCH_SIZE)
        if not keys.size:
            return LossSample(keys, np.zeros(0), np.zeros(0, dtype=np.int64), True)
        at = np.minimum(np.searchsorted(keys, h), keys.size - 1)
        rows = np.flatnonzero((keys[at] == h) & (losses > 0.0))
        place = np.zeros(keys.size, dtype=np.int64)
        if self._place is not None:
            place[at[rows]] = self._place[rows]
        return LossSample(keys, np.bincount(at[rows], weights=losses[rows], minlength=keys.size), place, complete)

    def _shared(self, hashes: np.ndarray, sketch: np.ndarray, complete: bool) -> int:
        seen = hashes if complete else hashes[hashes <= sketch[-1]]
        pos = np.minimum(np.searchsorted(sketch, seen), sketch.size - 1)
        hit = np.zeros(sketch.size, dtype=bool)
        hit[pos[sketch[pos] == seen]] = True
        return int(np.count_nonzero(hit))

    def _chance_test(self, i: int) -> tuple[np.ndarray, np.ndarray] | None:
        """Two hash lists: what is looked up, and what says how much of that is chance. None when there are no more."""
        if i in self._tests:
            return self._tests[i]
        t = self._table
        if self._place is None:
            shifts = sorted({k % int(t.num_trials) for k in _CHANCE_SHIFTS} - {0})
            if i >= len(shifts):
                return None
            moved = (t.trial_ids.astype(np.int64) - 1 + shifts[i]) % int(t.num_trials) + 1
            test = (self._hashes, _occurrence_hashes(moved, t.event_ids, t.day_of_year))
        elif i >= 3:
            return None
        else:
            order = np.argsort(self._hashes)
            h = self._hashes[order]
            one = order[np.concatenate(([True], h[1:] != h[:-1]))]  # one row per occurrence
            days = t.day_of_year[one]
            other_day = _swapped(days, self._place[one], np.random.default_rng(20_270_101 + i))
            one, other_day = one[other_day != days], other_day[other_day != days]
            test = (self._hashes[one], _occurrence_hashes(t.trial_ids[one], t.event_ids[one], other_day))
        self._tests[i] = test
        return test

    def same_catalogue(self, sketch: np.ndarray, complete: bool) -> bool:
        """True when the occurrences prove that the sketch's tables and this one sit on one catalogue.

        The whole table is looked up in the sketch. With real event ids, chance is what the same
        table moved on by a few trials finds: that breaks every real match and keeps how often
        each event occurs. With ids that follow a rule, chance is what the table finds after its
        days are swapped between events with the same place inside other years, and only events
        whose day changed count on both sides. Days that never change prove nothing.
        """
        if self.sketch.size == 0 or sketch.size == 0:
            return False
        plain = self._shared(self._hashes, sketch, complete)
        if plain < 4:
            return False
        found = []
        while (test := self._chance_test(len(found))) is not None:
            real, by_chance = test
            found.append(
                (plain if real is self._hashes else self._shared(real, sketch, complete), self._shared(by_chance, sketch, complete))
            )
            if plain >= 1000:  # one measure is exact enough
                break
        shared = float(np.mean([real for real, _ in found])) if found else float(plain)
        chance = float(max((by_chance for _, by_chance in found), default=0))
        part = 1.0 if complete else float(sketch[-1]) / 2.0**64
        return _more_than_chance(
            shared, chance, part, lambda: sketch_overlap(self.sketch, self.complete, sketch, complete)
        )
