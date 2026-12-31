"""Map native YELTs onto the 100,000-year book clock and cross-vendor master catalogue.

Standalone pricing always keeps the uploaded native table so deal EL, OEP, and
AEP stay exact. The book view is a separate Parquet file used for portfolio UNL
and retro roll-up.

Same-vendor short tables (N != 100,000):
- When N divides 100,000 (10k, 20k, 25k, 50k), each native year is repeated
  100000/N times so the annual-loss multiset is unchanged, then whole years are
  Iman-Conover reordered onto the target rank. Raw tiling is never left in place.
- When N does not divide 100,000, years are drawn by empirical quantile onto
  100,000 years and losses are scaled once so mapped AAL equals native AAL.

Cross-vendor / single-vendor tables on a different vendor than the active master:
- Each overlapping peril-region (exact region-peril on the master, else same
  peril proxy on the master) maps whole year blocks onto the master target
  vector via a Gaussian copula (Iman-Conover) at configurable rho (default 0.70).
- Non-overlapping perils map independently (rho = 0.0) so they still enter UNL
  without inheriting another peril's tail.
"""

from __future__ import annotations

import hashlib

import numpy as np
import roaring_lion_engine as rle

from app.engine.sim_generator import YeltTable, rp_keys_for
from app.services.lineage import canonical_hash

BOOK_TRIALS = 100_000
BOOK_ID_SUFFIX = "-b100k"
DEFAULT_OVERLAP_RHO = 0.70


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


def _annual_losses_for_rp_indices(table: YeltTable, rp_indices: set[int]) -> np.ndarray:
    out = np.zeros(int(table.num_trials), dtype=np.float64)
    if not table.losses.size or not rp_indices:
        return out
    mask = np.isin(table.rp_ids, list(rp_indices))
    if np.any(mask):
        np.add.at(out, table.trial_ids[mask].astype(np.int64) - 1, table.losses[mask])
    return out


def _peril_suffix(rp_key: str) -> str:
    parts = (rp_key or "").strip().upper().split("-")
    return parts[-1] if parts else ""


def _country_peril_key(rp_key: str) -> tuple[str, str]:
    parts = [p for p in (rp_key or "").strip().upper().split("-") if p]
    if len(parts) >= 2:
        return parts[0], parts[-1]
    if len(parts) == 1:
        return "", parts[0]
    return "", ""


def _event_connected_rp_groups(
    trial_ids: np.ndarray,
    event_ids: np.ndarray,
    rp_ids: np.ndarray,
    unique_rp_ids: list[int],
) -> list[list[int]]:
    """Group `rp_ids` that ever share a `(trial_id, event_id)` into atomic components.

    Mapping each connected component with a single destination-year permutation guarantees
    multi-region events (e.g. a hurricane hitting FL + SE under one `event_id`) are never
    torn apart across different book years, while unrelated perils remain separate.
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

    te_sorted = bool(
        np.all(
            (trial_ids[1:] > trial_ids[:-1])
            | ((trial_ids[1:] == trial_ids[:-1]) & (event_ids[1:] >= event_ids[:-1]))
        )
    )
    if te_sorted:
        t_s, e_s, r_s = trial_ids, event_ids, rp_ids
    else:
        order = np.lexsort((event_ids, trial_ids))
        t_s = trial_ids[order]
        e_s = event_ids[order]
        r_s = rp_ids[order]

    cross_pos = np.flatnonzero(
        (t_s[1:] == t_s[:-1]) & (e_s[1:] == e_s[:-1]) & (r_s[1:] != r_s[:-1])
    )
    if cross_pos.size > 0:
        for a, b in zip(r_s[cross_pos].tolist(), r_s[cross_pos + 1].tolist()):
            if a in parent and b in parent:
                _union(int(a), int(b))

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


def map_cross_vendor_to_master(
    native: YeltTable,
    master: YeltTable | None,
    *,
    book_trials: int = BOOK_TRIALS,
    sim_set_id: str | None = None,
    default_overlap_rho: float = DEFAULT_OVERLAP_RHO,
    peril_region_rho: dict[str, float] | None = None,
    same_vendor: bool = False,
) -> YeltTable:
    """Map a deal YELT onto the active master catalogue while preserving multi-region events.

    Region-perils sharing any `(trial_id, event_id)` in `native` are grouped into one atomic
    component so multi-region storms are never split across different book years. Overlapping
    components (exact region-peril on master, else same country+peril proxy) map whole year
    blocks via Iman-Conover at the configured `rho` (default 0.70, never forcing comonotonic
    `rho=1.0` across unrelated short tables). Non-overlapping components map independently
    (`rho=0.0`) with a per-deal deterministic seed.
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

    native_keys = rp_keys_for(native)
    rho_map = {str(k).strip().upper(): float(v) for k, v in (peril_region_rho or {}).items()}

    master_by_key: dict[str, int] = {}
    master_by_country_peril: dict[tuple[str, str], set[int]] = {}
    master_valid = master is not None and int(master.num_trials) == book_trials and master.losses.size > 0
    if master_valid and master is not None:
        m_keys = rp_keys_for(master)
        present_m = set(int(x) for x in np.unique(master.rp_ids))
        for idx in present_m:
            if 0 <= idx < len(m_keys):
                key = m_keys[idx].strip().upper()
                master_by_key[key] = idx
                cp = _country_peril_key(key)
                if cp[0] and cp[1]:
                    master_by_country_peril.setdefault(cp, set()).add(idx)

    native_gl_raw = getattr(native, "group_losses", None)
    valid_native_gl: dict[str, np.ndarray] = (
        {str(k): v for k, v in native_gl_raw.items() if len(v) == len(native.losses)}
        if isinstance(native_gl_raw, dict) and native_gl_raw
        else {}
    )
    meta_map: dict[str, float] = {}
    unique_rp_ids = sorted(int(x) for x in np.unique(native.rp_ids))
    rp_groups = _event_connected_rp_groups(native.trial_ids, native.event_ids, native.rp_ids, unique_rp_ids)
    native_sorted = bool(native.trial_ids.size <= 1 or np.all(native.trial_ids[:-1] <= native.trial_ids[1:]))
    if native_sorted:
        src_trials = native.trial_ids
        src_events = native.event_ids
        src_days = native.day_of_year
        src_rps = native.rp_ids
        src_losses = native.losses
        src_gl = valid_native_gl
    else:
        s_ord = np.lexsort((native.event_ids, native.day_of_year, native.trial_ids))
        src_trials = np.ascontiguousarray(native.trial_ids[s_ord], dtype=np.uint32)
        src_events = np.ascontiguousarray(native.event_ids[s_ord], dtype=np.uint64)
        src_days = np.ascontiguousarray(native.day_of_year[s_ord], dtype=np.uint16)
        src_rps = np.ascontiguousarray(native.rp_ids[s_ord], dtype=np.int32)
        src_losses = np.ascontiguousarray(native.losses[s_ord], dtype=np.float64)
        src_gl = {gk: np.ascontiguousarray(gv[s_ord], dtype=np.float64) for gk, gv in valid_native_gl.items()}

    # Precompute loss weight per native rp_idx so multi-RP groups compute an AAL-weighted rho.
    rp_total_loss: dict[int, float] = {}
    for rp_idx in unique_rp_ids:
        rp_total_loss[rp_idx] = float(src_losses[src_rps == rp_idx].sum())

    def _resolve_group_target(rp_group: list[int]) -> tuple[float, np.ndarray | None, list[str]]:
        group_keys: list[str] = []
        matched_master_indices: set[int] = set()
        weighted_rho_num = 0.0
        weighted_rho_den = 0.0
        for rp_idx in rp_group:
            rp_key = (
                native_keys[rp_idx].strip().upper()
                if 0 <= rp_idx < len(native_keys)
                else f"RP-{rp_idx}"
            )
            group_keys.append(rp_key)
            if not master_valid or master is None:
                continue
            hit: set[int] = set()
            if rp_key in master_by_key:
                hit.add(master_by_key[rp_key])
            else:
                cp = _country_peril_key(rp_key)
                if cp[0] and cp[1] and cp in master_by_country_peril:
                    hit.update(master_by_country_peril[cp])
            if hit:
                matched_master_indices.update(hit)
                w = max(rp_total_loss.get(rp_idx, 0.0), 1e-9)
                r = float(np.clip(rho_map.get(rp_key, default_overlap_rho), 0.0, 1.0))
                weighted_rho_num += w * r
                weighted_rho_den += w
        if matched_master_indices and master is not None:
            tkey = tuple(sorted(matched_master_indices))
            if tkey not in master_target_cache:
                master_target_cache[tkey] = _annual_losses_for_rp_indices(master, matched_master_indices)
            target_annual = master_target_cache[tkey]
            if bool(np.any(target_annual > 0.0)):
                eff_rho = (weighted_rho_num / weighted_rho_den) if weighted_rho_den > 0.0 else float(np.clip(default_overlap_rho, 0.0, 1.0))
                return eff_rho, target_annual, group_keys
        return 0.0, None, group_keys

    master_target_cache: dict[tuple[int, ...], np.ndarray] = {}
    master_id_str = master.sim_set_id if master is not None else ""

    if hasattr(rle, "map_cross_vendor_groups_rust"):
        zero_target = np.zeros(0, dtype=np.float64)
        rust_specs: list[tuple[list[int], float, int, np.ndarray]] = []
        for rp_group in rp_groups:
            eff_rho, target_annual, group_keys = _resolve_group_target(rp_group)
            tgt_vec = (
                np.ascontiguousarray(target_annual, dtype=np.float64)
                if target_annual is not None and eff_rho > 0.0
                else zero_target
            )
            for rk in group_keys:
                meta_map[rk] = round(eff_rho, 4)
            comp_label = ",".join(sorted(group_keys))
            seed_u64 = _seed_for(native.sim_set_id, comp_label, master_id_str)
            rust_specs.append((list(rp_group), eff_rho, int(seed_u64), tgt_vec))

        gl_keys = sorted(src_gl.keys())
        gl_cols = [np.ascontiguousarray(src_gl[gk], dtype=np.float64) for gk in gl_keys] if gl_keys else None
        trial_ids, event_ids, days, rp_ids, losses, out_groups = rle.map_cross_vendor_groups_rust(
            np.ascontiguousarray(src_trials, dtype=np.uint32),
            np.ascontiguousarray(src_events, dtype=np.uint64),
            np.ascontiguousarray(src_days, dtype=np.uint16),
            np.ascontiguousarray(src_rps, dtype=np.int32),
            np.ascontiguousarray(src_losses, dtype=np.float64),
            n,
            book_trials,
            rust_specs,
            gl_cols,
        )
        emitted_gl: dict[str, np.ndarray] | None = (
            {gk: np.ascontiguousarray(gv, dtype=np.float64) for gk, gv in zip(gl_keys, out_groups)}
            if gl_keys
            else None
        )
    else:
        tr_parts: list[np.ndarray] = []
        ev_parts: list[np.ndarray] = []
        day_parts: list[np.ndarray] = []
        rp_parts: list[np.ndarray] = []
        loss_parts: list[np.ndarray] = []
        gl_parts: dict[str, list[np.ndarray]] = {gk: [] for gk in src_gl}

        for rp_group in rp_groups:
            eff_rho, target_annual_fb, group_keys = _resolve_group_target(rp_group)
            for rk in group_keys:
                meta_map[rk] = round(eff_rho, 4)
            mask = (
                src_rps == rp_group[0]
                if len(rp_group) == 1
                else np.isin(src_rps, rp_group)
            )
            sub_trials = src_trials[mask]
            sub_events = src_events[mask]
            sub_days = src_days[mask]
            sub_rps = src_rps[mask]
            sub_losses = src_losses[mask]

            rp_annual = np.zeros(n, dtype=np.float64)
            np.add.at(rp_annual, sub_trials.astype(np.int64) - 1, sub_losses)

            comp_label = ",".join(sorted(group_keys))
            source_slots, scale = _expand_source_slots(rp_annual, book_trials)
            dest_to_slot = iman_conover_sources(
                rp_annual[source_slots],
                target_annual_fb if target_annual_fb is not None else np.zeros(book_trials, dtype=np.float64),
                rho=eff_rho,
                seed=_seed_for(native.sim_set_id, comp_label, master_id_str),
            )
            source_year_for_dest = source_slots[dest_to_slot]
            t_out, row_idx = _compute_emit_row_idx(sub_trials, sub_losses, n, source_year_for_dest)
            if row_idx is not None and len(row_idx) > 0:
                l_out = sub_losses[row_idx] * scale if abs(scale - 1.0) > 1e-12 else sub_losses[row_idx].copy()
                tr_parts.append(t_out)
                ev_parts.append(sub_events[row_idx].copy())
                day_parts.append(sub_days[row_idx].copy())
                rp_parts.append(sub_rps[row_idx].copy())
                loss_parts.append(l_out)
                for gk, gv in src_gl.items():
                    sub_g = gv[mask]
                    g_out = sub_g[row_idx] * scale if abs(scale - 1.0) > 1e-12 else sub_g[row_idx].copy()
                    gl_parts[gk].append(g_out)

        emitted_gl = None
        if not loss_parts:
            trial_ids = np.zeros(0, dtype=np.uint32)
            event_ids = np.zeros(0, dtype=np.uint64)
            days = np.zeros(0, dtype=np.uint16)
            rp_ids = np.zeros(0, dtype=np.int32)
            losses = np.zeros(0, dtype=np.float64)
            if valid_native_gl:
                emitted_gl = {gk: np.zeros(0, dtype=np.float64) for gk in valid_native_gl}
        elif len(loss_parts) == 1:
            trial_ids, event_ids, days, rp_ids, losses = (
                tr_parts[0],
                ev_parts[0],
                day_parts[0],
                rp_parts[0],
                loss_parts[0],
            )
            if valid_native_gl:
                emitted_gl = {gk: np.ascontiguousarray(gl_parts[gk][0], dtype=np.float64) for gk in valid_native_gl}
        else:
            trial_ids = np.concatenate(tr_parts)
            event_ids = np.concatenate(ev_parts)
            days = np.concatenate(day_parts)
            rp_ids = np.concatenate(rp_parts)
            losses = np.concatenate(loss_parts)
            order = np.lexsort((event_ids, days, trial_ids))
            trial_ids = np.ascontiguousarray(trial_ids[order], dtype=np.uint32)
            event_ids = np.ascontiguousarray(event_ids[order], dtype=np.uint64)
            days = np.ascontiguousarray(days[order], dtype=np.uint16)
            rp_ids = np.ascontiguousarray(rp_ids[order], dtype=np.int32)
            losses = np.ascontiguousarray(losses[order], dtype=np.float64)
            if valid_native_gl:
                emitted_gl = {
                    gk: np.ascontiguousarray(np.concatenate(gl_parts[gk])[order], dtype=np.float64)
                    for gk in valid_native_gl
                }

    native_pvm = getattr(native, "peril_vendor_map", None)
    chash = canonical_hash(
        {
            "sim_set_id": out_id,
            "native": native.content_hash,
            "master": master.content_hash if master is not None else "",
            "book_trials": book_trials,
            "rho_by_rp": meta_map,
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
        group_losses=emitted_gl,
        peril_vendor_map=dict(native_pvm) if isinstance(native_pvm, dict) and native_pvm else None,
    )
