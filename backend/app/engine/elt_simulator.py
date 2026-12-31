"""ELT-to-YELT Monte Carlo Simulator (Rust Rayon accelerated).

Vendor ELTs are simulated onto a persisted catalogue occurrence set
`(trial, EventID, day, z_corr)` so every deal — and every area/state row sharing
the same EventID — shares storm years and correlated shocks.
Secondary uncertainty is a Beta on `[0, Exposure]`. `StdDevC` is a catalogue
shock shared by every deal/area on that EventID and occurrence; `StdDevI` is
drawn independently per deal/area.

Hot inner loops (exact compound-Poisson trial generation, parallel Beta-PPF
inversion, and canonical sorting) execute in the compiled Rust Rayon kernel
(`roaring_lion_engine.simulate_elt_beta_parallel`) with an O(N log N) NumPy
fallback. Supports 450k-row nationwide US EQ ELTs and multi-million-row SCS ELTs.
"""

from __future__ import annotations

import gc
import hashlib
import math
import os
from pathlib import Path
from typing import Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir
from app.engine.sim_generator import REGION_PERILS, YeltTable, rp_keys_for
from app.models.phase1 import EltRowInput
from app.services.lineage import canonical_hash
from app.services.runtime_profile import get_runtime_profile

try:
    import roaring_lion_engine as rle
except Exception:  # pragma: no cover - fallback when extension unavailable
    rle = None

VENDOR_ELT_TRIALS = 100_000
MAX_ELT_ANNUAL_RATE = 1_000.0
_CHUNK_ROWS = 250_000


def effective_max_elt_expected_events() -> int:
    """Profile-aware ceiling on simulated ELT event rows (10M starter_cloud, 100M onprem/enterprise_cloud)."""
    raw = (os.environ.get("KRAKEN_MAX_ELT_SIM_EVENTS") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    prof = get_runtime_profile()
    if prof.profile in ("onprem", "enterprise_cloud"):
        return 100_000_000
    return 10_000_000


def deterministic_non_seasonal_day(event_catalog_id: str, event_id: int) -> int:
    """Deterministic uniform day-of-year (1..365) for non-seasonal perils (e.g. EQ) when rate table omits Day."""
    digest = hashlib.sha256(f"day|{event_catalog_id}|{int(event_id)}".encode("utf-8")).digest()
    return 1 + (int.from_bytes(digest[:4], "little") % 365)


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


def _norm_cdf(z: np.ndarray) -> np.ndarray:
    x = np.asarray(z, dtype=np.float64)
    t = 1.0 / (1.0 + 0.2316419 * np.abs(x))
    d = 0.3989422804014327 * np.exp(-0.5 * x * x)
    p = d * t * (0.319381530 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))
    return np.where(x >= 0.0, 1.0 - p, p)


def _betainc_reg(x: np.ndarray, a: float, b: float) -> np.ndarray:
    x = np.clip(np.asarray(x, dtype=np.float64), 0.0, 1.0)
    swap = x > (a + 1.0) / (a + b + 2.0)
    xx = np.where(swap, 1.0 - x, x)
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
    mu = min(max(mean / cap, 1e-12), 1.0 - 1e-12)
    var = (max(sd, 0.0) / cap) ** 2
    max_var = mu * (1.0 - mu)
    if var <= 1e-22 or max_var <= 1e-22:
        return None
    var = min(var, max_var * 0.999)
    common = mu * (1.0 - mu) / var - 1.0
    if common <= 1e-9:
        return None
    return mu * common, (1.0 - mu) * common, cap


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
    n = int(len(occ["trial_id"]))
    writer = None
    try:
        for start in range(0, max(n, 1), _CHUNK_ROWS):
            end = min(n, start + _CHUNK_ROWS) if n else 0
            chunk_tbl = pa.table({
                "trial_id": pa.array(occ["trial_id"][start:end], type=pa.uint32()),
                "event_id": pa.array(occ["event_id"][start:end], type=pa.uint64()),
                "day_of_year": pa.array(occ["day_of_year"][start:end], type=pa.uint16()),
                "z_corr": pa.array(occ["z_corr"][start:end], type=pa.float64()),
            })
            if writer is None:
                writer = pq.ParquetWriter(path, chunk_tbl.schema, compression="zstd")
            if n:
                writer.write_table(chunk_tbl)
            chunk_tbl = None
            if not n:
                break
    finally:
        if writer is not None:
            writer.close()


def _index_occurrences_fast(occ: dict[str, np.ndarray]) -> dict[int, dict[str, np.ndarray]]:
    """O(N log N) grouping of cached occurrences by event_id (avoids O(E*N) quadratic scans)."""
    if len(occ["event_id"]) == 0:
        return {}
    ev = occ["event_id"]
    if len(ev) > 1 and np.any(ev[:-1] > ev[1:]):
        order = np.argsort(ev, kind="mergesort")
        ev = np.ascontiguousarray(ev[order], dtype=np.uint64)
        tr = np.ascontiguousarray(occ["trial_id"][order], dtype=np.uint32)
        dy = np.ascontiguousarray(occ["day_of_year"][order], dtype=np.uint16)
        zc = np.ascontiguousarray(occ["z_corr"][order], dtype=np.float64)
    else:
        tr = occ["trial_id"]
        dy = occ["day_of_year"]
        zc = occ["z_corr"]
    uniq_ev, starts, counts = np.unique(ev, return_index=True, return_counts=True)
    out: dict[int, dict[str, np.ndarray]] = {}
    for u_ev, st, cnt in zip(uniq_ev.tolist(), starts.tolist(), counts.tolist()):
        ed = st + cnt
        out[int(u_ev)] = {
            "trial_id": tr[st:ed],
            "event_id": ev[st:ed],
            "day_of_year": dy[st:ed],
            "z_corr": zc[st:ed],
        }
    return out


def _simulate_elt_python_fallback(
    *,
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    mean_losses: np.ndarray,
    sd_indep: np.ndarray,
    sd_corr: np.ndarray,
    max_losses: np.ndarray,
    days: np.ndarray,
    rp_ids: np.ndarray,
    existing_occ: dict[str, np.ndarray] | None,
    num_trials: int,
    catalog_seed: int,
    deal_seed: int,
    max_rate: float,
    max_expected_events: int,
) -> tuple[
    tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    float,
]:
    total_rate = 0.0
    theoretical_aal = 0.0
    active_idx: list[int] = []
    for i in range(len(event_ids)):
        rate = float(annual_rates[i])
        mean = float(mean_losses[i])
        if rate <= 0.0 or mean <= 0.0:
            continue
        if not np.isfinite(rate) or rate > max_rate:
            raise ValueError(
                f"ELT annual_rate ({rate}) exceeds maximum allowed rate ({max_rate:g} events/year)."
            )
        day = int(days[i])
        if day < 1 or day > 366:
            raise ValueError(
                f"ELT EventID {int(event_ids[i])} has no day of year. "
                "Vendor days are not defaulted to 240."
            )
        total_rate += rate
        theoretical_aal += rate * mean
        active_idx.append(i)

    if total_rate * num_trials > max_expected_events:
        raise ValueError(
            f"ELT expected simulated events ({total_rate * num_trials:,.0f}) exceeds maximum allowed ({max_expected_events:,})."
        )

    occ_by_event = _index_occurrences_fast(existing_occ) if existing_occ is not None else {}
    new_occ_parts: list[dict[str, np.ndarray]] = []
    deal_rng = np.random.default_rng(deal_seed)

    t_parts: list[np.ndarray] = []
    e_parts: list[np.ndarray] = []
    d_parts: list[np.ndarray] = []
    r_parts: list[np.ndarray] = []
    l_parts: list[np.ndarray] = []

    for i in active_idx:
        eid = int(event_ids[i])
        rate = float(annual_rates[i])
        day = int(days[i])
        event_occ = occ_by_event.get(eid)
        if event_occ is None:
            rng = _event_rng(catalog_seed, eid)
            total = int(rng.poisson(rate * num_trials))
            if total == 0:
                event_occ = {
                    "trial_id": np.zeros(0, dtype=np.uint32),
                    "event_id": np.zeros(0, dtype=np.uint64),
                    "day_of_year": np.zeros(0, dtype=np.uint16),
                    "z_corr": np.zeros(0, dtype=np.float64),
                }
            else:
                trials = np.sort(rng.integers(1, num_trials + 1, size=total, dtype=np.uint32))
                event_occ = {
                    "trial_id": trials,
                    "event_id": np.full(total, eid, dtype=np.uint64),
                    "day_of_year": np.full(total, day, dtype=np.uint16),
                    "z_corr": rng.normal(size=total),
                }
                new_occ_parts.append(event_occ)
            occ_by_event[eid] = event_occ
        total = int(len(event_occ["trial_id"]))
        if total == 0:
            continue
        sdi = max(0.0, float(sd_indep[i]))
        sdc = max(0.0, float(sd_corr[i]))
        # Moody's RMS RiskLink/RDM convention: Total StdDev = StdDevI + StdDevC (linear sum, NOT RSS).
        total_sd = sdi + sdc
        mean_raw = float(mean_losses[i])
        cap_in = float(max_losses[i])
        cap = cap_in if cap_in > 0.0 and math.isfinite(cap_in) else max(mean_raw + 8.0 * total_sd, mean_raw * 1.01)
        mean = min(mean_raw, cap)
        params = _beta_params(mean, total_sd, cap)
        if params is None:
            sev = np.full(total, mean, dtype=np.float64)
        else:
            a, b, cap_used = params
            rho = 0.0 if total_sd <= 1e-12 else min(max(sdc / total_sd, 0.0), 1.0)
            z_i = deal_rng.normal(size=total)
            z = math.sqrt(rho) * event_occ["z_corr"] + math.sqrt(max(0.0, 1.0 - rho)) * z_i
            sev = np.minimum(cap_used * _beta_ppf(_norm_cdf(z), a, b), cap_used)
        t_parts.append(event_occ["trial_id"])
        e_parts.append(event_occ["event_id"])
        d_parts.append(event_occ["day_of_year"])
        r_parts.append(np.full(total, int(rp_ids[i]), dtype=np.int32))
        l_parts.append(sev)

    if t_parts:
        tr = np.concatenate(t_parts)
        ev = np.concatenate(e_parts)
        dy = np.concatenate(d_parts)
        rp = np.concatenate(r_parts)
        ls = np.concatenate(l_parts)
        order = np.lexsort((rp, ev, dy, tr))
        out_yelt = (
            np.ascontiguousarray(tr[order], dtype=np.uint32),
            np.ascontiguousarray(ev[order], dtype=np.uint64),
            np.ascontiguousarray(dy[order], dtype=np.uint16),
            np.ascontiguousarray(rp[order], dtype=np.int32),
            np.ascontiguousarray(ls[order], dtype=np.float64),
        )
    else:
        out_yelt = (
            np.zeros(0, dtype=np.uint32),
            np.zeros(0, dtype=np.uint64),
            np.zeros(0, dtype=np.uint16),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
        )

    if new_occ_parts:
        out_new_occ = (
            np.ascontiguousarray(np.concatenate([p["trial_id"] for p in new_occ_parts]), dtype=np.uint32),
            np.ascontiguousarray(np.concatenate([p["event_id"] for p in new_occ_parts]), dtype=np.uint64),
            np.ascontiguousarray(np.concatenate([p["day_of_year"] for p in new_occ_parts]), dtype=np.uint16),
            np.ascontiguousarray(np.concatenate([p["z_corr"] for p in new_occ_parts]), dtype=np.float64),
        )
    else:
        out_new_occ = (
            np.zeros(0, dtype=np.uint32),
            np.zeros(0, dtype=np.uint64),
            np.zeros(0, dtype=np.uint16),
            np.zeros(0, dtype=np.float64),
        )
    return out_yelt, out_new_occ, theoretical_aal


def simulate_elt_arrays_to_yelt(
    *,
    sim_set_id: str,
    name: str,
    event_catalog_id: str,
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    mean_losses: np.ndarray,
    sd_indep: np.ndarray,
    sd_corr: np.ndarray,
    max_losses: np.ndarray,
    days: np.ndarray,
    rp_ids: np.ndarray,
    region_peril_keys: list[str],
    num_trials: int = VENDOR_ELT_TRIALS,
    currency: str = "USD",
    seed: int = 42,
    deal_seed: int | None = None,
    allow_non_seasonal_days: bool = False,
) -> tuple[YeltTable, float]:
    """Simulate columnar NumPy ELT arrays into a canonical YeltTable using Rust Rayon."""
    ev_arr = np.ascontiguousarray(event_ids, dtype=np.uint64)
    rt_arr = np.ascontiguousarray(annual_rates, dtype=np.float64)
    mn_arr = np.ascontiguousarray(mean_losses, dtype=np.float64)
    si_arr = np.ascontiguousarray(sd_indep, dtype=np.float64)
    sc_arr = np.ascontiguousarray(sd_corr, dtype=np.float64)
    mx_arr = np.ascontiguousarray(max_losses, dtype=np.float64)
    dy_arr = np.ascontiguousarray(days, dtype=np.uint16).copy()
    rp_arr = np.ascontiguousarray(rp_ids, dtype=np.int32)

    if allow_non_seasonal_days and len(dy_arr) > 0:
        missing_mask = (dy_arr < 1) | (dy_arr > 366)
        if np.any(missing_mask):
            for idx in np.flatnonzero(missing_mask).tolist():
                dy_arr[idx] = deterministic_non_seasonal_day(event_catalog_id, int(ev_arr[idx]))

    catalog_seed = _catalog_seed(event_catalog_id, seed, num_trials)
    eff_deal_seed = int(catalog_seed if deal_seed is None else int(deal_seed)) & ((1 << 63) - 1)
    max_expected = effective_max_elt_expected_events()

    path = _occ_path(event_catalog_id, seed, num_trials)
    existing_occ = _load_occurrences(path)
    if existing_occ is not None and len(existing_occ["event_id"]) > 0:
        ex_ev = existing_occ["event_id"]
        ex_tr = existing_occ["trial_id"]
        ex_dy = existing_occ["day_of_year"]
        ex_zc = existing_occ["z_corr"]
    else:
        ex_ev = np.zeros(0, dtype=np.uint64)
        ex_tr = np.zeros(0, dtype=np.uint32)
        ex_dy = np.zeros(0, dtype=np.uint16)
        ex_zc = np.zeros(0, dtype=np.float64)

    if rle is not None and hasattr(rle, "simulate_elt_beta_parallel"):
        yelt_parts, new_occ_parts, theoretical_aal = rle.simulate_elt_beta_parallel(
            ev_arr,
            rt_arr,
            mn_arr,
            si_arr,
            sc_arr,
            mx_arr,
            dy_arr,
            rp_arr,
            ex_ev,
            ex_tr,
            ex_dy,
            ex_zc,
            int(num_trials),
            int(catalog_seed),
            int(eff_deal_seed),
            float(MAX_ELT_ANNUAL_RATE),
            float(max_expected),
        )
    else:
        yelt_parts, new_occ_parts, theoretical_aal = _simulate_elt_python_fallback(
            event_ids=ev_arr,
            annual_rates=rt_arr,
            mean_losses=mn_arr,
            sd_indep=si_arr,
            sd_corr=sc_arr,
            max_losses=mx_arr,
            days=dy_arr,
            rp_ids=rp_arr,
            existing_occ=existing_occ,
            num_trials=int(num_trials),
            catalog_seed=int(catalog_seed),
            deal_seed=int(eff_deal_seed),
            max_rate=float(MAX_ELT_ANNUAL_RATE),
            max_expected_events=int(max_expected),
        )

    new_tr, new_ev, new_dy, new_zc = new_occ_parts
    if len(new_tr) > 0:
        if len(ex_ev) > 0:
            merged_occ = {
                "trial_id": np.concatenate([ex_tr, np.asarray(new_tr, dtype=np.uint32)]),
                "event_id": np.concatenate([ex_ev, np.asarray(new_ev, dtype=np.uint64)]),
                "day_of_year": np.concatenate([ex_dy, np.asarray(new_dy, dtype=np.uint16)]),
                "z_corr": np.concatenate([ex_zc, np.asarray(new_zc, dtype=np.float64)]),
            }
        else:
            merged_occ = {
                "trial_id": np.asarray(new_tr, dtype=np.uint32),
                "event_id": np.asarray(new_ev, dtype=np.uint64),
                "day_of_year": np.asarray(new_dy, dtype=np.uint16),
                "z_corr": np.asarray(new_zc, dtype=np.float64),
            }
        _save_occurrences(path, merged_occ)
        merged_occ = None

    trial_ids = np.ascontiguousarray(yelt_parts[0], dtype=np.uint32)
    out_event_ids = np.ascontiguousarray(yelt_parts[1], dtype=np.uint64)
    day_of_year = np.ascontiguousarray(yelt_parts[2], dtype=np.uint16)
    out_rp_ids = np.ascontiguousarray(yelt_parts[3], dtype=np.int32)
    losses = np.ascontiguousarray(yelt_parts[4], dtype=np.float64)

    existing_occ = None
    gc.collect()
    try:
        pa.default_memory_pool().release_unused()
    except Exception:
        pass

    keys = list(region_peril_keys) if region_peril_keys else list(REGION_PERILS)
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
        num_trials=int(num_trials),
        currency=currency,
        trial_ids=trial_ids,
        event_ids=out_event_ids,
        day_of_year=day_of_year,
        rp_ids=out_rp_ids,
        losses=losses,
        content_hash=chash,
        region_peril_keys=keys,
    )
    return table, float(theoretical_aal)


def _keys_for_rows(rows: Sequence[EltRowInput]) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        key = (row.region_peril_key or "").strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys or list(REGION_PERILS)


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
    allow_non_seasonal_days: bool = False,
) -> tuple[YeltTable, float]:
    """Simulate an ELT row list into a canonical YeltTable.

    Returns (yelt_table, theoretical_elt_aal).
    """
    keys = _keys_for_rows(rows)
    key_index = {k: i for i, k in enumerate(keys)}
    n = len(rows)

    event_ids = np.empty(n, dtype=np.uint64)
    annual_rates = np.empty(n, dtype=np.float64)
    mean_losses = np.empty(n, dtype=np.float64)
    sd_indep = np.empty(n, dtype=np.float64)
    sd_corr = np.empty(n, dtype=np.float64)
    max_losses = np.empty(n, dtype=np.float64)
    days = np.empty(n, dtype=np.uint16)
    rp_ids = np.empty(n, dtype=np.int32)

    for i, row in enumerate(rows):
        rate = float(row.annual_rate or 0.0)
        mean = float(row.mean_loss or 0.0)
        key = (row.region_peril_key or "").strip()
        if rate > 0.0 and mean > 0.0 and key not in key_index:
            raise ValueError(
                f"ELT region-peril code '{row.region_peril_key}' is blank. "
                "Declare a region-peril key. Blank codes are not priced as Florida wind."
            )
        event_ids[i] = int(row.event_id)
        annual_rates[i] = rate
        mean_losses[i] = mean
        sd_indep[i] = float(row.sd_indep or 0.0)
        sd_corr[i] = float(row.sd_corr or 0.0)
        mx = row.max_loss
        max_losses[i] = float(mx) if mx is not None and float(mx) > 0.0 else 0.0
        day_i = int(row.day_of_year or 0)
        days[i] = day_i if 0 <= day_i <= 65535 else 0
        rp_ids[i] = key_index.get(key, 0)

    return simulate_elt_arrays_to_yelt(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=event_catalog_id,
        event_ids=event_ids,
        annual_rates=annual_rates,
        mean_losses=mean_losses,
        sd_indep=sd_indep,
        sd_corr=sd_corr,
        max_losses=max_losses,
        days=days,
        rp_ids=rp_ids,
        region_peril_keys=keys,
        num_trials=num_trials,
        currency=currency,
        seed=seed,
        deal_seed=deal_seed,
        allow_non_seasonal_days=allow_non_seasonal_days,
    )


def reconcile_area_yelt_to_portfolio_all(
    area_yelt: YeltTable,
    all_yelt: YeltTable,
) -> YeltTable:
    """Scale area-level event losses so `sum(areas) == portfolio ALL` on every matching `(trial_id, event_id)`.

    Guarantees that breaking a deal into state/area ELTs never introduces portfolio tail
    variance drift relative to the vendor's portfolio-level `ALL` ELT.
    """
    if len(area_yelt.losses) == 0 or len(all_yelt.losses) == 0:
        return area_yelt

    if rle is not None and hasattr(rle, "reconcile_area_yelt_to_all"):
        scaled = np.ascontiguousarray(
            rle.reconcile_area_yelt_to_all(
                np.ascontiguousarray(area_yelt.trial_ids, dtype=np.uint32),
                np.ascontiguousarray(area_yelt.event_ids, dtype=np.uint64),
                np.ascontiguousarray(area_yelt.losses, dtype=np.float64),
                np.ascontiguousarray(all_yelt.trial_ids, dtype=np.uint32),
                np.ascontiguousarray(all_yelt.event_ids, dtype=np.uint64),
                np.ascontiguousarray(all_yelt.losses, dtype=np.float64),
            ),
            dtype=np.float64,
        )
    else:
        all_totals: dict[tuple[int, int], float] = {}
        for t_id, e_id, loss in zip(
            all_yelt.trial_ids.tolist(), all_yelt.event_ids.tolist(), all_yelt.losses.tolist()
        ):
            pair = (int(t_id), int(e_id))
            all_totals[pair] = all_totals.get(pair, 0.0) + float(loss)

        area_totals: dict[tuple[int, int], float] = {}
        for t_id, e_id, loss in zip(
            area_yelt.trial_ids.tolist(), area_yelt.event_ids.tolist(), area_yelt.losses.tolist()
        ):
            pair = (int(t_id), int(e_id))
            area_totals[pair] = area_totals.get(pair, 0.0) + float(loss)

        scaled = np.array(area_yelt.losses, dtype=np.float64, copy=True)
        for idx, (t_id, e_id) in enumerate(zip(area_yelt.trial_ids.tolist(), area_yelt.event_ids.tolist())):
            pair = (int(t_id), int(e_id))
            target = all_totals.get(pair)
            denom = area_totals.get(pair, 0.0)
            if target is not None and denom > 1e-15:
                scaled[idx] *= target / denom

    chash = canonical_hash({
        "sim_set_id": area_yelt.sim_set_id,
        "reconciled_to": all_yelt.content_hash,
        "total_events": int(len(scaled)),
        "sum_loss": round(float(scaled.sum()), 4),
    })
    return YeltTable(
        sim_set_id=area_yelt.sim_set_id,
        name=area_yelt.name,
        event_catalog_id=area_yelt.event_catalog_id,
        num_trials=area_yelt.num_trials,
        currency=area_yelt.currency,
        trial_ids=area_yelt.trial_ids,
        event_ids=area_yelt.event_ids,
        day_of_year=area_yelt.day_of_year,
        rp_ids=area_yelt.rp_ids,
        losses=scaled,
        content_hash=chash,
        region_peril_keys=rp_keys_for(area_yelt),
    )
