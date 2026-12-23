"""ELT-to-YELT Monte Carlo Simulator.

Vendor ELTs are simulated onto a persisted catalogue occurrence set
`(trial, EventID, day)` so every deal on that catalogue shares storm years.
Secondary uncertainty is a Beta on `[0, Exposure]`. `StdDevC` is a catalogue
shock shared by every deal on that EventID and occurrence; `StdDevI` is drawn
per deal. The synthetic house sample may still call this path; golden tests
check AAL, not the old LogNormal draws.
"""

from __future__ import annotations

import gc
import hashlib
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir
from app.engine.sim_generator import REGION_PERILS, YeltTable
from app.models.phase1 import EltRowInput
from app.services.lineage import canonical_hash

VENDOR_ELT_TRIALS = 100_000
_CHUNK_ROWS = 250_000


def _catalog_seed(event_catalog_id: str, seed: int, num_trials: int) -> int:
    digest = hashlib.sha256(f"{event_catalog_id}|{seed}|{num_trials}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little") % (2**63 - 1)


def _event_rng(catalog_seed: int, event_id: int) -> np.random.Generator:
    mixed = (int(catalog_seed) ^ (int(event_id) * 0x9E3779B97F4A7C15)) & ((1 << 63) - 1)
    return np.random.default_rng(mixed)


def _occ_dir() -> Path:
    path = get_data_dir() / "occurrences"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _occ_path(event_catalog_id: str, seed: int, num_trials: int) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in event_catalog_id)[:80]
    return _occ_dir() / f"{safe}_{seed}_{num_trials}.parquet"


def _norm_ppf(u: np.ndarray) -> np.ndarray:
    """Acklam inverse normal CDF, vectorized. u is clipped inside (0, 1)."""
    u = np.clip(u, 1e-12, 1.0 - 1e-12)
    a = np.array([
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    ])
    b = np.array([
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    ])
    c = np.array([
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    ])
    d = np.array([
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00,
    ])
    plow = 0.02425
    phigh = 1.0 - plow
    out = np.empty_like(u, dtype=np.float64)
    low = u < plow
    high = u > phigh
    mid = ~(low | high)
    if np.any(low):
        q = np.sqrt(-2.0 * np.log(u[low]))
        out[low] = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if np.any(high):
        q = np.sqrt(-2.0 * np.log(1.0 - u[high]))
        out[high] = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if np.any(mid):
        q = u[mid] - 0.5
        r = q * q
        out[mid] = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    return out


def _norm_cdf(z: np.ndarray) -> np.ndarray:
    # Abramowitz-Stegun, sufficient for copula uniforms.
    x = np.asarray(z, dtype=np.float64)
    t = 1.0 / (1.0 + 0.2316419 * np.abs(x))
    d = 0.3989422804014327 * np.exp(-0.5 * x * x)
    p = d * t * (0.319381530 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
    return np.where(x >= 0.0, 1.0 - p, p)


def _betainc_reg(x: np.ndarray, a: float, b: float) -> np.ndarray:
    """Regularized incomplete beta via continued fraction, vectorized over x."""
    x = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    # Use the symmetry I_x(a,b) = 1 - I_{1-x}(b,a) when x is past the mean.
    swap = x > (a + 1.0) / (a + b + 2.0)
    xx = np.where(swap, 1.0 - x, x)
    aa = np.where(swap, b, a)
    bb = np.where(swap, a, b)
    # Scalar a,b per call (one ELT row). Keep arrays for the swapped branch by looping two groups.
    out = np.empty_like(xx)
    for mask, aval, bval in ((~swap, a, b), (swap, b, a)):
        if not np.any(mask):
            continue
        out[mask] = _betainc_cf(xx[mask], float(aval), float(bval))
    return np.where(swap, 1.0 - out, out)


def _betainc_cf(x: np.ndarray, a: float, b: float) -> np.ndarray:
    if a <= 0.0 or b <= 0.0:
        return np.zeros_like(x)
    ln_beta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    front = np.exp(a * np.log(np.clip(x, 1e-300, 1.0)) + b * np.log(np.clip(1.0 - x, 1e-300, 1.0)) - ln_beta) / a
    # Lentz continued fraction
    tiny = 1e-30
    f = np.ones_like(x)
    c = np.ones_like(x)
    d = np.zeros_like(x)
    for m in range(0, 200):
        if m == 0:
            num = np.ones_like(x)
        else:
            k = m // 2
            if m % 2 == 0:
                num = (k * (b - k) * x) / ((a + 2 * k - 1) * (a + 2 * k))
            else:
                num = -((a + k) * (a + b + k) * x) / ((a + 2 * k) * (a + 2 * k + 1))
        d = 1.0 + num * d
        d = np.where(np.abs(d) < tiny, tiny, d)
        d = 1.0 / d
        c = 1.0 + num / c
        c = np.where(np.abs(c) < tiny, tiny, c)
        f *= c * d
        if m > 8 and np.all(np.abs(c * d - 1.0) < 1e-10):
            break
    result = front * (f - 1.0)
    result = np.where(x <= 0.0, 0.0, result)
    result = np.where(x >= 1.0, 1.0, result)
    return np.clip(result, 0.0, 1.0)


def _beta_ppf(u: np.ndarray, a: float, b: float) -> np.ndarray:
    u = np.clip(np.asarray(u, dtype=np.float64), 1e-12, 1.0 - 1e-12)
    lo = np.zeros_like(u)
    hi = np.ones_like(u)
    for _ in range(48):
        mid = 0.5 * (lo + hi)
        cdf = _betainc_reg(mid, a, b)
        lo = np.where(cdf < u, mid, lo)
        hi = np.where(cdf < u, hi, mid)
    return 0.5 * (lo + hi)


def _beta_params(mean: float, sd: float, cap: float) -> tuple[float, float, float] | None:
    if cap <= 0.0 or mean <= 0.0:
        return None
    mu = min(max(mean / cap, 1e-9), 1.0 - 1e-9)
    var = (max(sd, 0.0) / cap) ** 2
    max_var = mu * (1.0 - mu)
    if var <= 1e-18 or max_var <= 1e-18:
        return None
    var = min(var, max_var * 0.999)
    common = mu * (1.0 - mu) / var - 1.0
    if common <= 1e-9:
        return None
    return mu * common, (1.0 - mu) * common, cap


def _keys_for_rows(rows: list[EltRowInput]) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        key = (row.region_peril_key or "").strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys or list(REGION_PERILS)


def _load_occurrences(path: Path) -> dict[str, np.ndarray] | None:
    if not path.exists():
        return None
    table = pq.read_table(path)
    return {
        "trial_id": np.ascontiguousarray(table["trial_id"].to_numpy(), dtype=np.uint32),
        "event_id": np.ascontiguousarray(table["event_id"].to_numpy(), dtype=np.uint64),
        "day_of_year": np.ascontiguousarray(table["day_of_year"].to_numpy(), dtype=np.uint16),
        "z_corr": np.ascontiguousarray(table["z_corr"].to_numpy(), dtype=np.float64),
    }


def _save_occurrences(path: Path, occ: dict[str, np.ndarray]) -> None:
    pq.write_table(
        pa.table({
            "trial_id": pa.array(occ["trial_id"], type=pa.uint32()),
            "event_id": pa.array(occ["event_id"], type=pa.uint64()),
            "day_of_year": pa.array(occ["day_of_year"], type=pa.uint16()),
            "z_corr": pa.array(occ["z_corr"], type=pa.float64()),
        }),
        path,
        compression="zstd",
    )


def _ensure_event_occurrences(
    occ: dict[str, np.ndarray] | None,
    *,
    event_id: int,
    rate: float,
    day: int,
    num_trials: int,
    catalog_seed: int,
) -> dict[str, np.ndarray]:
    if occ is not None and np.any(occ["event_id"] == np.uint64(event_id)):
        return occ
    rng = _event_rng(catalog_seed, event_id)
    counts = rng.poisson(rate, size=num_trials)
    total = int(counts.sum())
    if total == 0:
        trials = np.zeros(0, dtype=np.uint32)
        events = np.zeros(0, dtype=np.uint64)
        days = np.zeros(0, dtype=np.uint16)
        z_corr = np.zeros(0, dtype=np.float64)
    else:
        trials = np.repeat(np.arange(1, num_trials + 1, dtype=np.uint32), counts)
        events = np.full(total, event_id, dtype=np.uint64)
        days = np.full(total, day, dtype=np.uint16)
        z_corr = rng.normal(size=total)
    fresh = {
        "trial_id": trials,
        "event_id": events,
        "day_of_year": days,
        "z_corr": z_corr,
    }
    if occ is None or len(occ["trial_id"]) == 0:
        return fresh
    return {
        "trial_id": np.concatenate([occ["trial_id"], fresh["trial_id"]]),
        "event_id": np.concatenate([occ["event_id"], fresh["event_id"]]),
        "day_of_year": np.concatenate([occ["day_of_year"], fresh["day_of_year"]]),
        "z_corr": np.concatenate([occ["z_corr"], fresh["z_corr"]]),
    }


def simulate_elt_to_yelt(
    *,
    sim_set_id: str,
    name: str,
    event_catalog_id: str,
    rows: list[EltRowInput],
    num_trials: int = VENDOR_ELT_TRIALS,
    currency: str = "USD",
    seed: int = 42,
    deal_seed: int | None = None,
) -> tuple[YeltTable, float]:
    """Simulate an ELT into a canonical YeltTable.

    Returns (yelt_table, theoretical_elt_aal).
    """
    max_rate = 1_000.0
    max_expected_events = 2_000_000
    total_rate = 0.0
    for row in rows:
        rate = float(row.annual_rate or 0.0)
        if rate <= 0.0 or row.mean_loss <= 0.0:
            continue
        if not np.isfinite(rate) or rate > max_rate:
            raise ValueError(
                f"ELT annual_rate ({rate}) exceeds maximum allowed rate ({max_rate:g} events/year)."
            )
        total_rate += rate
    if total_rate * num_trials > max_expected_events:
        raise ValueError(
            f"ELT expected simulated events ({total_rate * num_trials:,.0f}) exceeds maximum allowed ({max_expected_events:,})."
        )

    catalog_seed = _catalog_seed(event_catalog_id, seed, num_trials)
    path = _occ_path(event_catalog_id, seed, num_trials)
    occ = _load_occurrences(path)
    occ_by_event: dict[int, dict[str, np.ndarray]] = {}
    if occ is not None:
        for event_id in np.unique(occ["event_id"]):
            mask = occ["event_id"] == event_id
            occ_by_event[int(event_id)] = {
                "trial_id": np.ascontiguousarray(occ["trial_id"][mask], dtype=np.uint32),
                "event_id": np.ascontiguousarray(occ["event_id"][mask], dtype=np.uint64),
                "day_of_year": np.ascontiguousarray(occ["day_of_year"][mask], dtype=np.uint16),
                "z_corr": np.ascontiguousarray(occ["z_corr"][mask], dtype=np.float64),
            }
        del occ
    keys = _keys_for_rows(rows)
    key_index = {k: i for i, k in enumerate(keys)}

    t_parts: list[np.ndarray] = []
    e_parts: list[np.ndarray] = []
    d_parts: list[np.ndarray] = []
    r_parts: list[np.ndarray] = []
    l_parts: list[np.ndarray] = []
    theoretical_aal = 0.0

    deal_rng = np.random.default_rng(catalog_seed if deal_seed is None else int(deal_seed))

    for row in rows:
        rate = float(row.annual_rate or 0.0)
        if rate <= 0.0 or row.mean_loss <= 0.0:
            continue
        day = int(row.day_of_year or 0)
        if day < 1 or day > 365:
            raise ValueError(
                f"ELT EventID {row.event_id} has no day of year. "
                "Vendor days are not defaulted to 240."
            )
        theoretical_aal += rate * float(row.mean_loss)
        event_occ = occ_by_event.get(int(row.event_id))
        if event_occ is None:
            event_occ = _ensure_event_occurrences(
                None,
                event_id=int(row.event_id),
                rate=rate,
                day=day,
                num_trials=num_trials,
                catalog_seed=catalog_seed,
            )
            occ_by_event[int(row.event_id)] = event_occ
        total = int(len(event_occ["trial_id"]))
        if total == 0:
            continue
        sdi = float(row.sd_indep or 0.0)
        sdc = float(row.sd_corr or 0.0)
        total_sd = float(np.hypot(sdi, sdc))
        cap = float(row.max_loss) if row.max_loss is not None and row.max_loss > 0.0 else 0.0
        if cap <= 0.0:
            cap = max(float(row.mean_loss) + 8.0 * total_sd, float(row.mean_loss) * 1.01)
        mean = min(float(row.mean_loss), cap)
        params = _beta_params(mean, total_sd, cap)
        if params is None:
            sev = np.full(total, mean, dtype=np.float64)
        else:
            a, b, cap_used = params
            var_i = sdi * sdi
            var_c = sdc * sdc
            rho = 0.0 if (var_i + var_c) <= 1e-18 else var_c / (var_i + var_c)
            z_i = deal_rng.normal(size=total)
            z = math.sqrt(rho) * event_occ["z_corr"] + math.sqrt(max(0.0, 1.0 - rho)) * z_i
            u = _norm_cdf(z)
            sev = cap_used * _beta_ppf(u, a, b)
            sev = np.minimum(sev, cap_used)

        key = (row.region_peril_key or "").strip()
        if key not in key_index:
            raise ValueError(
                f"ELT region-peril code '{row.region_peril_key}' is blank. "
                "Declare a region-peril key. Blank codes are not priced as Florida wind."
            )
        t_parts.append(event_occ["trial_id"])
        e_parts.append(event_occ["event_id"])
        d_parts.append(event_occ["day_of_year"])
        r_parts.append(np.full(total, key_index[key], dtype=np.int32))
        l_parts.append(sev)
        if len(l_parts) >= 32:
            t_parts = [np.concatenate(t_parts)]
            e_parts = [np.concatenate(e_parts)]
            d_parts = [np.concatenate(d_parts)]
            r_parts = [np.concatenate(r_parts)]
            l_parts = [np.concatenate(l_parts)]
            gc.collect()

    if occ_by_event:
        parts = list(occ_by_event.values())
        merged = {
            "trial_id": np.concatenate([p["trial_id"] for p in parts]),
            "event_id": np.concatenate([p["event_id"] for p in parts]),
            "day_of_year": np.concatenate([p["day_of_year"] for p in parts]),
            "z_corr": np.concatenate([p["z_corr"] for p in parts]),
        }
        _save_occurrences(path, merged)
        del merged, parts

    if t_parts:
        trial_ids = np.concatenate(t_parts)
        event_ids = np.concatenate(e_parts)
        day_of_year = np.concatenate(d_parts)
        rp_ids = np.concatenate(r_parts)
        losses = np.concatenate(l_parts)
        order = np.lexsort((event_ids, day_of_year, trial_ids))
        trial_ids = np.ascontiguousarray(trial_ids[order], dtype=np.uint32)
        event_ids = np.ascontiguousarray(event_ids[order], dtype=np.uint64)
        day_of_year = np.ascontiguousarray(day_of_year[order], dtype=np.uint16)
        rp_ids = np.ascontiguousarray(rp_ids[order], dtype=np.int32)
        losses = np.ascontiguousarray(losses[order], dtype=np.float64)
    else:
        trial_ids = np.zeros(0, dtype=np.uint32)
        event_ids = np.zeros(0, dtype=np.uint64)
        day_of_year = np.zeros(0, dtype=np.uint16)
        rp_ids = np.zeros(0, dtype=np.int32)
        losses = np.zeros(0, dtype=np.float64)

    # Drop oversized concatenations promptly on the 1400 MB host.
    del t_parts, e_parts, d_parts, r_parts, l_parts, occ_by_event
    gc.collect()
    try:
        pa.default_memory_pool().release_unused()
    except Exception:
        pass
    if len(losses) > _CHUNK_ROWS:
        losses = np.ascontiguousarray(losses, dtype=np.float64)

    chash = canonical_hash({
        "sim_set_id": sim_set_id,
        "num_trials": num_trials,
        "seed": seed,
        "total_events": int(len(losses)),
        "sum_loss": round(float(losses.sum()), 4),
    })
    table = YeltTable(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=event_catalog_id,
        num_trials=num_trials,
        currency=currency,
        trial_ids=trial_ids,
        event_ids=event_ids,
        day_of_year=day_of_year,
        rp_ids=rp_ids,
        losses=losses,
        content_hash=chash,
        region_peril_keys=keys,
    )
    return table, theoretical_aal
