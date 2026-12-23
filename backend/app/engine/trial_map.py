"""Map a native-length YELT onto the 100,000-year book clock.

Standalone pricing keeps the uploaded table. The book view is a separate
Parquet file used for portfolio UNL.

When native N divides 100,000, each native year is repeated 100000/N times
so the annual-loss multiset is unchanged, then whole years are Iman-Conover
reordered onto the target rank. Raw tiling is not left in place: year 1 and
year 10,001 would otherwise be copies.

When N does not divide 100,000, years are drawn by empirical quantile onto
100,000 years and losses are scaled once so mapped AAL equals native AAL.
That book view is for roll-up. Native EP stays on the uploaded table.
"""

from __future__ import annotations

import numpy as np

from app.engine.sim_generator import YeltTable
from app.services.lineage import canonical_hash

BOOK_TRIALS = 100_000
BOOK_ID_SUFFIX = "-b100k"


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

    rho=1 follows the target rank. Lower rho mixes in an independent Gaussian
    score so the book view is not a pure copy of the target order.
    """
    n = int(len(source_annual))
    if n == 0:
        return np.zeros(0, dtype=np.int32)
    src_order = np.argsort(source_annual, kind="stable")
    if rho >= 1.0 - 1e-12 or len(target_annual) != n:
        score = np.asarray(target_annual if len(target_annual) == n else np.arange(n), dtype=np.float64)
    else:
        rng = np.random.default_rng(seed)
        ranks = np.argsort(np.argsort(target_annual, kind="stable"), kind="stable").astype(np.float64)
        # Van der Waerden scores keep the target order at rho=1 and loosen it below that.
        uniforms = (ranks + 0.5) / n
        target_z = _norm_ppf(uniforms)
        noise = rng.standard_normal(n)
        mix = float(np.clip(rho, 0.0, 1.0))
        score = mix * target_z + np.sqrt(max(0.0, 1.0 - mix * mix)) * noise
    dest_order = np.argsort(score, kind="stable")
    dest_to_src = np.empty(n, dtype=np.int32)
    dest_to_src[dest_order] = src_order.astype(np.int32)
    return dest_to_src


def _norm_ppf(p: np.ndarray) -> np.ndarray:
    """Acklam inverse normal CDF. NumPy-only so mapping does not need SciPy."""
    x = np.clip(np.asarray(p, dtype=np.float64), 1e-12, 1.0 - 1e-12)
    # Coefficients from Peter Acklam's rational approximation.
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


def _emit_years(
    native: YeltTable,
    source_year_for_dest: np.ndarray,
    *,
    sim_set_id: str,
    name: str,
    scale: float,
) -> YeltTable:
    n_native = int(native.num_trials)
    book_trials = int(len(source_year_for_dest))
    starts, ends = _year_spans(native.trial_ids, n_native)
    counts = (ends - starts)[source_year_for_dest]
    total = int(counts.sum())
    trial_ids = np.empty(total, dtype=np.uint32)
    event_ids = np.empty(total, dtype=np.uint64)
    days = np.empty(total, dtype=np.uint16)
    rp_ids = np.empty(total, dtype=np.int32)
    losses = np.empty(total, dtype=np.float64)
    cursor = 0
    for dest in range(book_trials):
        src = int(source_year_for_dest[dest])
        lo = int(starts[src])
        hi = int(ends[src])
        width = hi - lo
        if width <= 0:
            continue
        sl = slice(cursor, cursor + width)
        trial_ids[sl] = dest + 1
        event_ids[sl] = native.event_ids[lo:hi]
        days[sl] = native.day_of_year[lo:hi]
        rp_ids[sl] = native.rp_ids[lo:hi]
        losses[sl] = native.losses[lo:hi] * scale
        cursor += width
    if cursor != total:
        trial_ids = trial_ids[:cursor]
        event_ids = event_ids[:cursor]
        days = days[:cursor]
        rp_ids = rp_ids[:cursor]
        losses = losses[:cursor]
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
    )


def _quantile_source_years(native_annual: np.ndarray, book_trials: int) -> np.ndarray:
    n = int(len(native_annual))
    order = np.argsort(native_annual, kind="stable")
    dest = np.empty(book_trials, dtype=np.int32)
    for t in range(book_trials):
        q = (t + 0.5) / book_trials
        idx = min(n - 1, int(q * n))
        dest[t] = int(order[idx])
    return dest


def map_to_book_view(
    native: YeltTable,
    target: YeltTable | None = None,
    *,
    book_trials: int = BOOK_TRIALS,
    sim_set_id: str | None = None,
    rho: float = 1.0,
) -> YeltTable:
    """Build the 100k book view. Native tables already at book length are returned as-is."""
    book_trials = int(book_trials)
    n = int(native.num_trials)
    out_id = sim_set_id or book_sim_set_id(native.sim_set_id)
    out_name = f"{native.name} (100k book view)"
    if n == book_trials:
        if native.sim_set_id == out_id:
            return native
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
        )
    if n <= 0 or book_trials <= 0:
        raise ValueError("Trial counts must be positive to map a YELT onto the book.")

    native_annual = annual_losses(native)
    target_annual = annual_losses(target) if target is not None and int(target.num_trials) == book_trials else np.arange(book_trials, dtype=np.float64)

    if book_trials % n == 0:
        repeats = book_trials // n
        source_slots = np.repeat(np.arange(n, dtype=np.int32), repeats)
        slot_annual = native_annual[source_slots]
        dest_to_slot = iman_conover_sources(slot_annual, target_annual, rho=rho, seed=17)
        source_year_for_dest = source_slots[dest_to_slot]
        scale = 1.0
    else:
        source_year_for_dest = _quantile_source_years(native_annual, book_trials)
        dest_to_src = iman_conover_sources(native_annual[source_year_for_dest], target_annual, rho=rho, seed=17)
        source_year_for_dest = source_year_for_dest[dest_to_src]
        mapped_annual = native_annual[source_year_for_dest]
        native_aal = float(native_annual.mean()) if n else 0.0
        mapped_aal = float(mapped_annual.mean()) if book_trials else 0.0
        scale = (native_aal / mapped_aal) if mapped_aal > 0.0 else 1.0

    return _emit_years(native, source_year_for_dest, sim_set_id=out_id, name=out_name, scale=scale)
