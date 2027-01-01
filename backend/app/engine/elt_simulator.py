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

Rules (also in docs/CONTRACTS.md):

- One occurrence is one `(trial, EventID, day)`. If an event lands in a trial more
  than once, the first hit keeps the catalogue day and each repeat gets its own day
  (one exception, for a day the platform had to make up: see `repeat_days_for`).
- An event has one rate and one day. Rows that share an EventID are its regions and
  must carry the same rate and day.
- An event split over several rows: each row keeps its own Beta (mean, SD =
  StdDevI + StdDevC, inside `[0, Exposure]`); the rows are tied so the SD of the
  event total is `sqrt(sum StdDevI^2) + sum StdDevC`.
- The stored occurrences are only a shortcut. The answer for an event depends on
  the catalogue seed, the EventID, its rate and its day, never on what was
  simulated before on the same catalogue.
- The same ELT rows in any order give the same loss table. The per-deal seed comes
  from the ELT content (`elt_content_seed`), not from a random draw.
"""

from __future__ import annotations

import gc
import glob
import hashlib
import logging
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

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

try:
    import fcntl
except ImportError:  # pragma: no cover - not a POSIX system
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

VENDOR_ELT_TRIALS = 100_000
# How repeat hits of one event in one trial are dated (see simulate_elt_to_yelt).
REPEAT_OWN_DAY = "own_day"
REPEAT_CATALOGUE_DAY = "catalogue_day"


def repeat_days_for(allow_non_seasonal_days: bool) -> str:
    """How an ELT ingest dates repeat hits of one event inside one trial.

    The rule is `"own_day"`: each repeat gets its own day, so two hits are two
    occurrences. One case is left on the old dating: an event whose day was really
    missing and was made up by the platform (`assign_non_seasonal_days`). So with the
    flag set the caller must also pass `assigned_days`, the rows whose day was made up
    (`join_event_rates_with_day_source`); events that came with a day keep the rule.
    The existing test
    `test_rms_eq_gzip_csv_without_rate_or_day_ingests_via_rust_rayon_when_non_seasonal_opted_in`
    (tests/test_scale_elt_rdm_and_region_taxonomy.py) asserts that every hit of such
    an event carries the assigned day, repeats included. For those events two hits
    in one trial are still merged into one occurrence downstream.
    Once that assertion is changed, return `REPEAT_OWN_DAY` always.
    """
    return REPEAT_CATALOGUE_DAY if allow_non_seasonal_days else REPEAT_OWN_DAY


# One event can occur on at most 365 days of a year, and the number of hits in a year is
# Poisson. At 250 a year the chance of more than 365 hits is about 1 in 10^11 per trial, so a
# rate the cap lets through does not fail later on the day limit.
MAX_ELT_ANNUAL_RATE = 250.0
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
    """File of a catalogue's stored occurrences.

    The name carries a hash of the exact catalogue id, so two ids that differ only in
    special characters do not share a file. The readable part is cut by bytes, because
    that is what a file system limits.
    """
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in event_catalog_id)
    safe = safe.encode("utf-8")[:80].decode("utf-8", errors="ignore")
    tag = hashlib.sha256(event_catalog_id.encode("utf-8")).hexdigest()[:16]
    return _occ_dir() / f"{safe}_{tag}_{seed}_{num_trials}.parquet"


_occ_thread_lock = threading.Lock()


@contextmanager
def _occ_write_lock(path: Path) -> Iterator[None]:
    """One writer at a time for a stored occurrence file, across threads and processes."""
    with _occ_thread_lock:
        if fcntl is None:  # pragma: no cover - not a POSIX system
            yield
            return
        with open(path.with_name(f".{path.name}.lock"), "ab") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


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


# A loss between 0 and `cap` with a given mean cannot have a variance above
# `mean * (cap - mean)`. The Beta fit uses at most this share of that limit.
_MAX_VAR_SHARE = 0.999


def _row_cap(mean_raw: float, total_sd: float, cap_in: float) -> float:
    """Upper bound used for one ELT row (same rule as the Rust kernel).

    With an exposure on the row, that is the bound. With none, the bound is
    `mean + 8 SD`, raised when needed so the asked SD fits under it.
    """
    if cap_in > 0.0 and math.isfinite(cap_in):
        return cap_in
    base = max(mean_raw + 8.0 * total_sd, mean_raw * 1.01)
    if mean_raw > 0.0:
        return max(base, mean_raw + total_sd * total_sd / (_MAX_VAR_SHARE * mean_raw))
    return base


def _largest_sd(mean: float, cap: float) -> float:
    """Largest SD the Beta fit will really use for a loss on [0, cap] with this mean."""
    return math.sqrt(max(_MAX_VAR_SHARE * mean * (cap - mean), 0.0))


def _beta_params(mean: float, sd: float, cap: float) -> tuple[float, float, float] | None:
    # Exposure at or below the mean leaves no room to vary: the loss is the exposure itself.
    if cap <= 0.0 or mean <= 0.0 or mean >= cap:
        return None
    mu = min(max(mean / cap, 1e-12), 1.0 - 1e-12)
    var = (max(sd, 0.0) / cap) ** 2
    max_var = mu * (1.0 - mu)
    if var <= 1e-22 or max_var <= 1e-22:
        return None
    var = min(var, max_var * _MAX_VAR_SHARE)
    common = mu * (1.0 - mu) / var - 1.0
    if common <= 1e-9:
        return None
    return mu * common, (1.0 - mu) * common, cap


def _load_occurrences(path: Path) -> dict[str, np.ndarray] | None:
    """Read the stored occurrences of a catalogue.

    A file written before the rate and catalogue day were stored with each event
    is ignored: it cannot be checked against the ELT, and it may hold repeat hits
    that share a day. It is rebuilt (same trials and shocks) on the next save.

    So is a file that cannot be read. The stored occurrences are only a shortcut: the
    simulation gives the same answer without them, so a broken file must never stop
    an upload.
    """
    if not path.exists():
        return None
    try:
        return _read_occurrences(path)
    except Exception as exc:  # noqa: BLE001 - whatever is wrong with the file, rebuild it
        logger.warning("Stored occurrence file %s cannot be read and will be rebuilt: %s", path.name, exc)
        return None


def _read_occurrences(path: Path) -> dict[str, np.ndarray] | None:
    # The open handle keeps the version it opened, also when another upload replaces the file.
    with open(path, "rb") as handle:
        table = pq.read_table(handle)
    if "annual_rate" not in table.column_names or "catalog_day" not in table.column_names:
        return None
    return {
        "trial_id": np.ascontiguousarray(table["trial_id"].to_numpy(), dtype=np.uint32),
        "event_id": np.ascontiguousarray(table["event_id"].to_numpy(), dtype=np.uint64),
        "day_of_year": np.ascontiguousarray(table["day_of_year"].to_numpy(), dtype=np.uint16),
        "z_corr": np.ascontiguousarray(table["z_corr"].to_numpy(), dtype=np.float64),
        "annual_rate": np.ascontiguousarray(table["annual_rate"].to_numpy(), dtype=np.float64),
        "catalog_day": np.ascontiguousarray(table["catalog_day"].to_numpy(), dtype=np.uint16),
    }


def _save_occurrences(path: Path, occ: dict[str, np.ndarray]) -> None:
    """Write the occurrences, sorted by EventID, through a temporary file of its own name.

    Call it with `_occ_write_lock(path)` held: a temporary file of this path that is
    found here was then left behind by a process that died, and is removed.
    """
    # Only clean up abandoned temporary files when we have an OS file lock (POSIX fcntl) or
    # when the temp file is clearly stale (> 1 hour old) so Windows multi-process writers never
    # unlink each other's in-flight temp parquet files (`H-03.3`).
    now_ts = time.time() if "time" in globals() else 0.0
    for left_over in path.parent.glob(f".{glob.escape(path.name)}.*.tmp"):
        try:
            if fcntl is not None or (now_ts > 0.0 and (now_ts - left_over.stat().st_mtime) > 3600.0):
                left_over.unlink(missing_ok=True)
        except OSError:
            pass
    n = int(len(occ["trial_id"]))
    writer = None
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    done = False
    try:
        for start in range(0, max(n, 1), _CHUNK_ROWS):
            end = min(n, start + _CHUNK_ROWS) if n else 0
            chunk_tbl = pa.table({
                "trial_id": pa.array(occ["trial_id"][start:end], type=pa.uint32()),
                "event_id": pa.array(occ["event_id"][start:end], type=pa.uint64()),
                "day_of_year": pa.array(occ["day_of_year"][start:end], type=pa.uint16()),
                "z_corr": pa.array(occ["z_corr"][start:end], type=pa.float64()),
                "annual_rate": pa.array(occ["annual_rate"][start:end], type=pa.float64()),
                "catalog_day": pa.array(occ["catalog_day"][start:end], type=pa.uint16()),
            })
            if writer is None:
                writer = pq.ParquetWriter(tmp_path, chunk_tbl.schema, compression="zstd")
            if n:
                writer.write_table(chunk_tbl)
            chunk_tbl = None
            if not n:
                break
        if writer is not None:
            writer.close()
            writer = None
            os.replace(tmp_path, path)
            done = True
    finally:
        if writer is not None:
            writer.close()
        if not done and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _event_rate_day(
    event_ids: np.ndarray, annual_rates: np.ndarray, mean_losses: np.ndarray, days: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Sorted unique EventIDs of the rows that will be simulated, with each one's rate and day."""
    active = (annual_rates > 0.0) & (mean_losses > 0.0)
    ev = event_ids[active]
    if len(ev) == 0:
        return np.zeros(0, dtype=np.uint64), np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.uint16)
    u_ev, first = np.unique(ev, return_index=True)
    return u_ev, annual_rates[active][first], days[active][first]


def _drop_stale_occurrences(
    occ: dict[str, np.ndarray] | None,
    elt_events: np.ndarray,
    elt_rates: np.ndarray,
    elt_days: np.ndarray,
) -> tuple[dict[str, np.ndarray] | None, bool]:
    """Keep stored occurrences only for events whose rate and day match this ELT.

    An event stored at another rate or day is dropped here, so the kernel draws it
    again at the rate and day of this ELT. Returns (kept occurrences, anything dropped).
    """
    if occ is None or len(occ["event_id"]) == 0 or len(elt_events) == 0:
        return occ, False
    ev = occ["event_id"]
    if len(ev) > 1 and np.any(ev[:-1] > ev[1:]):
        order = np.argsort(ev, kind="stable")
        occ = {k: np.ascontiguousarray(v[order]) for k, v in occ.items()}
        ev = occ["event_id"]
    firsts = np.concatenate(([0], np.flatnonzero(ev[1:] != ev[:-1]) + 1))
    c_ev = ev[firsts]
    c_rate = occ["annual_rate"][firsts]
    c_day = occ["catalog_day"][firsts]
    pos = np.minimum(np.searchsorted(elt_events, c_ev), len(elt_events) - 1)
    found = elt_events[pos] == c_ev
    want_rate = elt_rates[pos]
    rate_differs = np.abs(c_rate - want_rate) > 1e-9 * np.maximum(np.abs(c_rate), np.abs(want_rate))
    stale = found & (rate_differs | (c_day != elt_days[pos]))
    if not np.any(stale):
        return occ, False
    keep = ~np.isin(ev, c_ev[stale])
    return {k: np.ascontiguousarray(v[keep]) for k, v in occ.items()}, True


def _store_occurrences(
    path: Path,
    new_occ: dict[str, np.ndarray],
    elt_events: np.ndarray,
    elt_rates: np.ndarray,
    elt_days: np.ndarray,
) -> None:
    """Add the occurrences just drawn to the stored file of the catalogue.

    The file is read again under the lock, so what another upload stored since this one
    started is kept. Each event is stored once; two uploads that drew the same event at the
    same rate and day drew the same occurrences.
    """
    with _occ_write_lock(path):
        occ, dropped = _drop_stale_occurrences(_load_occurrences(path), elt_events, elt_rates, elt_days)
        if occ is not None and len(occ["event_id"]) > 0:
            fresh = ~np.isin(new_occ["event_id"], occ["event_id"])
            if not np.any(fresh) and not dropped:
                return
            occ = {k: np.concatenate([occ[k], new_occ[k][fresh]]) for k in new_occ}
        else:
            occ = new_occ
        by_event = np.argsort(occ["event_id"], kind="stable")
        _save_occurrences(path, {k: v[by_event] for k, v in occ.items()})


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


def stable_row_key(region_peril_key: str) -> int:
    """A fixed 64-bit number for a region-peril key (the same in every process)."""
    digest = hashlib.sha256(f"rp|{region_peril_key}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little")


def _row_keys_for(rp_ids: np.ndarray, keys: Sequence[str]) -> np.ndarray:
    """One stable number per ELT row, taken from the row's region-peril key."""
    lut = np.array([stable_row_key(str(k)) for k in keys], dtype=np.uint64)
    out = np.empty(len(rp_ids), dtype=np.uint64)
    in_range = (rp_ids >= 0) & (rp_ids < len(lut))
    out[in_range] = lut[rp_ids[in_range]]
    if not np.all(in_range):
        for idx in np.flatnonzero(~in_range).tolist():
            out[idx] = stable_row_key(f"#{int(rp_ids[idx])}")
    return out


def _mix_u64(h: np.ndarray, col: np.ndarray) -> np.ndarray:
    """One round of 64-bit mixing over whole columns (wraps on overflow by design)."""
    h = (h ^ col) * np.uint64(0x9E3779B97F4A7C15)
    h ^= h >> np.uint64(29)
    h = h * np.uint64(0xBF58476D1CE4E5B9)
    h ^= h >> np.uint64(32)
    return h


def _float_bits(values: np.ndarray) -> np.ndarray:
    # `+ 0.0` turns -0.0 into 0.0 so both hash the same.
    return np.ascontiguousarray(np.asarray(values, dtype=np.float64) + 0.0).view(np.uint64)


def elt_content_seed(
    *,
    event_catalog_id: str,
    seed: int,
    num_trials: int,
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    mean_losses: np.ndarray,
    sd_indep: np.ndarray,
    sd_corr: np.ndarray,
    max_losses: np.ndarray,
    days: np.ndarray,
    rp_ids: np.ndarray,
    region_peril_keys: Sequence[str] | None,
) -> int:
    """Per-deal seed taken from what the ELT says, not from a random draw.

    Every row that will be simulated is hashed on its own (EventID, region-peril
    key, rate, mean, StdDevI, StdDevC, exposure, day) and the row hashes are added
    up, so the row order does not matter. The same ELT therefore always gives the
    same seed, and so the same loss table. Rows with no rate or no mean are left out.
    The seed is kept below 2^53 so it survives a round trip through JSON unchanged.
    """
    ev = np.ascontiguousarray(event_ids, dtype=np.uint64)
    rt = np.ascontiguousarray(annual_rates, dtype=np.float64)
    mn = np.ascontiguousarray(mean_losses, dtype=np.float64)
    keys = list(region_peril_keys) if region_peril_keys else list(REGION_PERILS)
    rk = _row_keys_for(np.ascontiguousarray(rp_ids, dtype=np.int32), keys)
    caps = np.asarray(max_losses, dtype=np.float64)
    caps = np.where((caps > 0.0) & np.isfinite(caps), caps, 0.0)
    active = (rt > 0.0) & (mn > 0.0)
    with np.errstate(over="ignore"):
        h = _mix_u64(np.full(int(active.sum()), 0x243F6A8885A308D3, dtype=np.uint64), ev[active])
        h = _mix_u64(h, rk[active])
        for col in (rt, mn, sd_indep, sd_corr, caps):
            h = _mix_u64(h, _float_bits(np.asarray(col, dtype=np.float64)[active]))
        h = _mix_u64(h, np.asarray(days, dtype=np.uint64)[active])
        total = int(h.sum(dtype=np.uint64)) if len(h) else 0
        folded = int(np.bitwise_xor.reduce(h)) if len(h) else 0
    text = f"elt-deal-seed|{event_catalog_id}|{int(seed)}|{int(num_trials)}|{len(h)}|{total}|{folded}"
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little") & ((1 << 53) - 1)


def elt_input_report(
    annual_rates: np.ndarray,
    mean_losses: np.ndarray,
    sd_indep: np.ndarray,
    sd_corr: np.ndarray,
    max_losses: np.ndarray,
) -> dict[str, float | int]:
    """Count the rows the simulator has to cut, and give the AAL it aims at.

    Nothing is rejected. Two kinds of row cannot be simulated as written:

    - `sd_cut_rows`: StdDevI + StdDevC is larger than a loss between 0 and the
      row's exposure can have. The row is simulated at the largest SD that fits.
    - `exposure_below_mean_rows`: the exposure is below the mean. The loss is
      pinned at the exposure, so the simulation aims at `simulated_aal`
      (sum of rate x min(mean, exposure)), not `stated_aal` (sum of rate x mean).

    `first_*_row` is a 0-based row position, or -1. The Rust kernel and the NumPy
    code below apply the same rule.
    """
    rt = np.ascontiguousarray(annual_rates, dtype=np.float64)
    mn = np.ascontiguousarray(mean_losses, dtype=np.float64)
    si = np.ascontiguousarray(sd_indep, dtype=np.float64)
    sc = np.ascontiguousarray(sd_corr, dtype=np.float64)
    mx = np.ascontiguousarray(max_losses, dtype=np.float64)
    if rle is not None and hasattr(rle, "elt_input_report"):
        n_sd, first_sd, n_cap, first_cap, stated, simulated = rle.elt_input_report(rt, mn, si, sc, mx)
    else:
        n_sd, first_sd, n_cap, first_cap, stated, simulated = _elt_input_report_numpy(rt, mn, si, sc, mx)
    return {
        "sd_cut_rows": int(n_sd),
        "first_sd_cut_row": int(first_sd),
        "exposure_below_mean_rows": int(n_cap),
        "first_exposure_below_mean_row": int(first_cap),
        "stated_aal": float(stated),
        "simulated_aal": float(simulated),
    }


def _elt_input_report_numpy(
    rt: np.ndarray, mn: np.ndarray, si: np.ndarray, sc: np.ndarray, mx: np.ndarray
) -> tuple[int, int, int, int, float, float]:
    with np.errstate(invalid="ignore"):
        active = (rt > 0.0) & (mn > 0.0) & np.isfinite(rt) & np.isfinite(mn)
        has_cap = active & (mx > 0.0) & np.isfinite(mx)
        below = has_cap & (mn > mx)
        total_sd = np.maximum(si, 0.0) + np.maximum(sc, 0.0)
        limit = np.sqrt(np.maximum(_MAX_VAR_SHARE * mn * (mx - mn), 0.0))
        cut = has_cap & ~below & (total_sd > limit * (1.0 + 1e-12))
    stated = float(np.sum(rt[active] * mn[active]))
    simulated = float(np.sum(rt[active] * np.where(below[active], mx[active], mn[active])))
    first_cut = int(np.flatnonzero(cut)[0]) if np.any(cut) else -1
    first_below = int(np.flatnonzero(below)[0]) if np.any(below) else -1
    return int(cut.sum()), first_cut, int(below.sum()), first_below, stated, simulated


_UNIT_WORDS = {
    "USD": "whole currency units",
    "USD_K": "thousands",
    "USD_M": "millions",
    "USD_B": "billions",
}


def elt_input_warnings(
    *,
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    mean_losses: np.ndarray,
    sd_indep: np.ndarray,
    sd_corr: np.ndarray,
    max_losses: np.ndarray,
    rp_ids: np.ndarray | None = None,
    region_peril_keys: Sequence[str] | None = None,
    unit_scale: float = 1.0,
    unit: str | None = None,
) -> tuple[list[str], dict[str, float | int]]:
    """Plain-word warnings for the rows `elt_input_report` counts, naming the first one.

    Ingest code shows these to the user and stores them with the upload. The columns are in
    stored units; `unit_scale` is the stored value of one unit of the file and `unit` the
    file's declared loss unit, so the amounts are printed as the user wrote them. The
    returned report stays in stored units.
    """
    in_unit = f" Amounts are as in the file, in {_UNIT_WORDS.get(unit, unit)}." if unit else ""

    def _amount(value: float) -> str:
        v = float(value) / unit_scale
        return f"{v:,.0f}" if abs(v) >= 1e6 else f"{v:,.6g}"

    def _aal(value: float) -> str:
        v = float(value) / unit_scale
        if abs(v) >= 1e6:
            return f"{v:,.0f}"
        return f"{v:,.4f}" if abs(v) >= 1.0 or v == 0.0 else f"{v:.4g}"

    report = elt_input_report(annual_rates, mean_losses, sd_indep, sd_corr, max_losses)

    def _label(idx: int) -> str:
        label = f"EventID {int(event_ids[idx])}"
        if rp_ids is not None and region_peril_keys:
            rp = int(rp_ids[idx])
            if 0 <= rp < len(region_peril_keys):
                label += f" ({region_peril_keys[rp]})"
        return label

    out: list[str] = []
    n_sd = int(report["sd_cut_rows"])
    if n_sd:
        i = int(report["first_sd_cut_row"])
        mean, cap = float(mean_losses[i]), float(max_losses[i])
        asked = max(float(sd_indep[i]), 0.0) + max(float(sd_corr[i]), 0.0)
        out.append(
            f"{n_sd:,} ELT row(s) have StdDevI + StdDevC larger than a loss between 0 and Exposure can have. "
            "They were simulated at the largest standard deviation that fits, not the one in the file. "
            f"First: {_label(i)}: mean {_amount(mean)}, StdDevI + StdDevC {_amount(asked)}, "
            f"Exposure {_amount(cap)}, largest possible {_amount(_largest_sd(mean, cap))}.{in_unit}"
        )
    n_cap = int(report["exposure_below_mean_rows"])
    if n_cap:
        i = int(report["first_exposure_below_mean_row"])
        out.append(
            f"{n_cap:,} ELT row(s) have Exposure below the mean loss. Their loss was capped at Exposure, "
            f"so the simulation aims at an annual average loss of {_aal(report['simulated_aal'])}, "
            f"not the {_aal(report['stated_aal'])} the ELT states. "
            f"First: {_label(i)}: mean {_amount(mean_losses[i])}, Exposure {_amount(max_losses[i])}.{in_unit}"
        )
    return out, report


def _splitmix64_scalar(x: int) -> int:
    z = (x + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return (z ^ (z >> 31)) & 0xFFFFFFFFFFFFFFFF


def _repeat_event_id(eid: int, rep: int) -> int:
    """Bit-62 tagged synthetic event ID for repeat compound-Poisson hits in one trial (`H-01.2`).

    Matches `engine/src/elt.rs::repeat_event_id`: `rep == 0` keeps `eid`, repeat hits stay
    positive in signed `i64` and keep the true catalogue `day_of_year` intact.
    """
    if rep == 0:
        return eid
    if eid < (1 << 46) and rep < (1 << 16):
        return (1 << 62) | (rep << 46) | eid
    mixed = _splitmix64_scalar(eid ^ ((rep * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF))
    return (mixed & ((1 << 62) - 1)) | (1 << 62)


def _repeat_event_ids(trials_sorted: np.ndarray, event_id: int) -> np.ndarray:
    """Per-hit event IDs for sorted trials of one event (distinct for repeat hits in a trial)."""
    n = int(len(trials_sorted))
    idx = np.arange(n, dtype=np.int64)
    new_trial = np.ones(n, dtype=bool)
    new_trial[1:] = trials_sorted[1:] != trials_sorted[:-1]
    rep = idx - np.maximum.accumulate(np.where(new_trial, idx, 0))
    out = np.full(n, int(event_id), dtype=np.uint64)
    repeat_pos = np.flatnonzero(rep > 0)
    for pos in repeat_pos.tolist():
        out[pos] = _repeat_event_id(int(event_id), int(rep[pos]))
    return out


def _tie_probabilities(sdi: np.ndarray, sdc: np.ndarray) -> np.ndarray:
    """How often each row of a multi-row event follows the event-wide shock.

    Matches `tie_probabilities` in `engine/src/elt.rs`: parameterizes
    `q_j(t) = w_j + t * (1 - w_j)` with `w_j = StdDevC_j / (StdDevI_j + StdDevC_j)` on
    `t in [0, 1]` so fully-correlated rows continuously stay at `q = 1.0` without cliffs and
    mostly-independent rows are never hijacked to `q = 1.0` (`H-02`).
    """
    s = sdi + sdc
    w = np.where(s > 0.0, np.clip(sdc / np.where(s > 0.0, s, 1.0), 0.0, 1.0), 0.0)
    out = w.copy()
    sum_s = float(np.sum(s))
    sum_s2 = float(np.sum(s * s))
    sum_c = float(np.sum(sdc))
    target_sd = math.sqrt(float(np.sum(sdi * sdi))) + sum_c
    want = target_sd * target_sd - sum_s2
    most = sum_s * sum_s - sum_s2
    if not (most > 0.0) or not (sum_c > 0.0):
        return out
    if want >= most * (1.0 - 1e-12):
        out[s > 0.0] = 1.0
        return out

    def cross_at(t: float) -> float:
        q = np.where(s > 0.0, w + t * (1.0 - w), 0.0)
        qs = q * s
        return float(np.sum(qs)) ** 2 - float(np.sum(qs * qs))

    if cross_at(0.0) >= want:
        return out
    lo, hi = 0.0, 1.0
    for _ in range(52):
        mid = 0.5 * (lo + hi)
        if cross_at(mid) < want:
            lo = mid
        else:
            hi = mid
    t = 0.5 * (lo + hi)
    return np.where(s > 0.0, np.clip(w + t * (1.0 - w), 0.0, 1.0), 0.0)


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
    row_keys: np.ndarray | None = None,
) -> tuple[
    tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    float,
]:
    """NumPy stand-in for the Rust kernel, used only when the kernel cannot be imported.

    It applies the same rules as the kernel and rejects the same inputs: the checks
    on mean, rate, day and standard deviation, one rate and one day per EventID, one
    day per occurrence, the split-event rule, and the same handling of exposure.

    Its random numbers are NOT the kernel's. It uses NumPy generators where the
    kernel uses its own, so for the same seeds the two give different trials and
    different losses. They agree in distribution only (same AAL, same SDs, same
    curves up to sampling error). Do not mix tables made by the two on one
    catalogue, and do not expect a table to be reproduced across the two.
    """
    n_rows = len(event_ids)
    total_rate = 0.0
    theoretical_aal = 0.0
    active_idx: list[int] = []
    for i in range(n_rows):
        rate = float(annual_rates[i])
        mean = float(mean_losses[i])
        if not math.isfinite(mean) or mean < 0.0:
            raise ValueError(
                f"ELT EventID {int(event_ids[i])} has an invalid or negative mean_loss ({mean})."
            )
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
        sdi_i, sdc_i = float(sd_indep[i]), float(sd_corr[i])
        if not math.isfinite(sdi_i) or sdi_i < 0.0 or not math.isfinite(sdc_i) or sdc_i < 0.0:
            raise ValueError(
                f"ELT EventID {int(event_ids[i])} has an invalid or negative standard deviation "
                f"(StdDevI {sdi_i}, StdDevC {sdc_i})."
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

    t_parts: list[np.ndarray] = []
    e_parts: list[np.ndarray] = []
    d_parts: list[np.ndarray] = []
    r_parts: list[np.ndarray] = []
    l_parts: list[np.ndarray] = []

    # Rows that share an EventID are the regions of one event.
    active = np.asarray(active_idx, dtype=np.int64)
    by_event = active[np.lexsort((active, event_ids[active]))] if len(active) else active
    ev_sorted = event_ids[by_event] if len(by_event) else np.zeros(0, dtype=np.uint64)
    starts = np.concatenate(([0], np.flatnonzero(ev_sorted[1:] != ev_sorted[:-1]) + 1)) if len(by_event) else np.zeros(0, dtype=np.int64)
    ends = np.concatenate((starts[1:], [len(by_event)])) if len(by_event) else starts

    for gs, ge in zip(starts.tolist(), ends.tolist()):
        rows = by_event[gs:ge]
        first = int(rows[0])
        eid = int(event_ids[first])
        rate = float(annual_rates[first])
        day = int(days[first])
        for other in rows[1:].tolist():
            r1 = float(annual_rates[other])
            if abs(rate - r1) > 1e-9 * max(abs(rate), abs(r1)):
                raise ValueError(
                    f"ELT EventID {eid} has two different annual rates ({rate:g} on row {first + 1} and "
                    f"{r1:g} on row {other + 1}). One event has one rate; rows that share an EventID "
                    "are its regions. Give different events different EventIDs."
                )
            if int(days[other]) != day:
                raise ValueError(
                    f"ELT EventID {eid} has two different days of year ({day} on row {first + 1} and "
                    f"{int(days[other])} on row {other + 1}). One event has one day; rows that share "
                    "an EventID are its regions."
                )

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
        out_ev_occ = _repeat_event_ids(event_occ["trial_id"], eid)

        # Per-row Beta, and the SD each row will really have.
        k = len(rows)
        fits: list[tuple[float, float, float] | None] = []
        means: list[float] = []
        eff_i = np.zeros(k, dtype=np.float64)
        eff_c = np.zeros(k, dtype=np.float64)
        for j, i in enumerate(rows.tolist()):
            sdi = float(sd_indep[i])
            sdc = float(sd_corr[i])
            # Moody's RMS RiskLink/RDM convention: Total StdDev = StdDevI + StdDevC (linear sum, NOT RSS).
            total_sd = sdi + sdc
            mean_raw = float(mean_losses[i])
            cap = _row_cap(mean_raw, total_sd, float(max_losses[i]))
            mean = min(mean_raw, cap)
            params = _beta_params(mean, total_sd, cap)
            fits.append(params)
            means.append(mean)
            if params is not None:
                share = min(total_sd, _largest_sd(mean, cap)) / total_sd
                eff_i[j] = sdi * share
                eff_c[j] = sdc * share
        random_rows = int(np.count_nonzero(eff_i + eff_c > 0.0))
        tie = _tie_probabilities(eff_i, eff_c) if random_rows > 1 else None

        # Stream of the row's own draw: (deal seed, EventID, row key), plus a count for
        # rows of one event that carry the same key. Without row keys the row position
        # is used, so the row order then matters.
        twin = np.zeros(k, dtype=np.int64)
        if row_keys is not None and k > 1:
            order = sorted(
                range(k),
                key=lambda j: (
                    int(row_keys[rows[j]]),
                    float(mean_losses[rows[j]]),
                    float(sd_indep[rows[j]]),
                    float(sd_corr[rows[j]]),
                    float(max_losses[rows[j]]),
                    int(rp_ids[rows[j]]),
                ),
            )
            for p in range(1, k):
                if int(row_keys[rows[order[p]]]) == int(row_keys[rows[order[p - 1]]]):
                    twin[order[p]] = twin[order[p - 1]] + 1

        for j, i in enumerate(rows.tolist()):
            params = fits[j]
            if params is None:
                sev = np.full(total, means[j], dtype=np.float64)
            else:
                a, b, cap_used = params
                stream_key = int(row_keys[i]) if row_keys is not None else int(i)
                row_rng = np.random.default_rng([int(deal_seed), eid, stream_key, int(twin[j])])
                z_i = row_rng.normal(size=total)
                if tie is None:
                    # Event with one row: one normal score mixed from the shared shock and the row's own draw.
                    sdi = float(sd_indep[i])
                    sdc = float(sd_corr[i])
                    total_sd = sdi + sdc
                    rho = 0.0 if total_sd <= 1e-12 else min(max(sdc / total_sd, 0.0), 1.0)
                    z = math.sqrt(rho) * event_occ["z_corr"] + math.sqrt(max(0.0, 1.0 - rho)) * z_i
                else:
                    # Event split over several rows: the row either follows the event-wide shock or takes its own draw.
                    follows = row_rng.random(total) < float(tie[j])
                    z = np.where(follows, event_occ["z_corr"], z_i)
                sev = np.minimum(cap_used * _beta_ppf(_norm_cdf(z), a, b), cap_used)
            t_parts.append(event_occ["trial_id"])
            e_parts.append(out_ev_occ)
            d_parts.append(event_occ["day_of_year"])
            r_parts.append(np.full(total, int(rp_ids[i]), dtype=np.int32))
            l_parts.append(sev)

    if t_parts:
        tr = np.concatenate(t_parts)
        ev = np.concatenate(e_parts)
        dy = np.concatenate(d_parts)
        rp = np.concatenate(r_parts)
        ls = np.concatenate(l_parts)
        order = np.lexsort((ls, rp, ev, dy, tr))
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
    repeat_days: str = REPEAT_OWN_DAY,
    assigned_days: np.ndarray | None = None,
) -> tuple[YeltTable, float]:
    """Simulate columnar NumPy ELT arrays into a canonical YeltTable using Rust Rayon.

    The table does not depend on the order of the ELT rows: region-peril keys are
    put in name order, each row's own draw is seeded from its EventID and key, and
    with `deal_seed=None` the per-deal seed is `elt_content_seed` of the ELT.

    `repeat_days`: `"own_day"` (the rule) gives each repeat hit of an event in one
    trial its own day. `"catalogue_day"` puts every hit back on the catalogue day,
    which merges repeat hits into one occurrence downstream, but only for the events of
    the rows marked in `assigned_days` (one bool per ELT row: the platform made up the
    day). Left out, `"catalogue_day"` covers every event. See `repeat_days_for` and `simulate_elt_to_yelt` for the two existing tests that keep it alive. Product code
    passes `repeat_days=repeat_days_for(...)` and `assigned_days`.

    The second value is the AAL the ELT states (sum of rate x mean). When a row has
    an exposure below its mean the simulation aims lower; `elt_input_warnings`
    reports that and any standard deviation that had to be cut.
    """
    ev_arr = np.ascontiguousarray(event_ids, dtype=np.uint64)
    rt_arr = np.ascontiguousarray(annual_rates, dtype=np.float64)
    mn_arr = np.ascontiguousarray(mean_losses, dtype=np.float64)
    si_arr = np.ascontiguousarray(sd_indep, dtype=np.float64)
    sc_arr = np.ascontiguousarray(sd_corr, dtype=np.float64)
    mx_arr = np.ascontiguousarray(max_losses, dtype=np.float64)
    dy_arr = np.ascontiguousarray(days, dtype=np.uint16).copy()
    rp_arr = np.ascontiguousarray(rp_ids, dtype=np.int32)

    if deal_seed is None:
        deal_seed = elt_content_seed(
            event_catalog_id=event_catalog_id,
            seed=seed,
            num_trials=num_trials,
            event_ids=ev_arr,
            annual_rates=rt_arr,
            mean_losses=mn_arr,
            sd_indep=si_arr,
            sd_corr=sc_arr,
            max_losses=mx_arr,
            days=dy_arr,
            rp_ids=rp_arr,
            region_peril_keys=region_peril_keys,
        )

    # Region-peril keys in name order, so rp_id does not depend on which key came first in the file.
    # The house list is left as it is: its order is fixed and does not come from the file.
    keys = list(region_peril_keys) if region_peril_keys else list(REGION_PERILS)
    if keys != list(REGION_PERILS) and len(rp_arr) > 0 and int(rp_arr.min()) >= 0 and int(rp_arr.max()) < len(keys):
        key_order = sorted(range(len(keys)), key=lambda j: keys[j])
        if key_order != list(range(len(keys))):
            new_id = np.empty(len(keys), dtype=np.int32)
            new_id[key_order] = np.arange(len(keys), dtype=np.int32)
            rp_arr = np.ascontiguousarray(new_id[rp_arr], dtype=np.int32)
            keys = [keys[j] for j in key_order]
    row_keys = _row_keys_for(rp_arr, keys)

    if allow_non_seasonal_days and len(dy_arr) > 0:
        missing_mask = (dy_arr < 1) | (dy_arr > 366)
        if np.any(missing_mask):
            for idx in np.flatnonzero(missing_mask).tolist():
                dy_arr[idx] = deterministic_non_seasonal_day(event_catalog_id, int(ev_arr[idx]))
            if assigned_days is not None:
                assigned_days = np.asarray(assigned_days, dtype=bool) | missing_mask

    catalog_seed = _catalog_seed(event_catalog_id, seed, num_trials)
    eff_deal_seed = int(deal_seed) & ((1 << 63) - 1)
    max_expected = effective_max_elt_expected_events()

    # Stored occurrences are reused only for events whose rate and day match this ELT.
    path = _occ_path(event_catalog_id, seed, num_trials)
    elt_events, elt_rates, elt_days = _event_rate_day(ev_arr, rt_arr, mn_arr, dy_arr)
    existing_occ, dropped_stale = _drop_stale_occurrences(_load_occurrences(path), elt_events, elt_rates, elt_days)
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
            row_keys,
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
            row_keys=row_keys,
        )

    new_tr, new_ev, new_dy, new_zc = new_occ_parts
    if len(new_tr) > 0 or dropped_stale:
        new_ev_arr = np.asarray(new_ev, dtype=np.uint64)
        # Rate and catalogue day of each new occurrence, so a later ELT can be checked against them.
        pos = np.searchsorted(elt_events, new_ev_arr) if len(new_ev_arr) else np.zeros(0, dtype=np.int64)
        new_occ = {
            "trial_id": np.asarray(new_tr, dtype=np.uint32),
            "event_id": new_ev_arr,
            "day_of_year": np.asarray(new_dy, dtype=np.uint16),
            "z_corr": np.asarray(new_zc, dtype=np.float64),
            "annual_rate": elt_rates[pos],
            "catalog_day": elt_days[pos],
        }
        try:
            _store_occurrences(path, new_occ, elt_events, elt_rates, elt_days)
        except OSError as exc:
            # A shortcut for the next upload, not part of this answer.
            logger.warning("Occurrences of catalogue %s were not stored: %s", event_catalog_id, exc)
        new_occ = None

    trial_ids = np.ascontiguousarray(yelt_parts[0], dtype=np.uint32)
    out_event_ids = np.ascontiguousarray(yelt_parts[1], dtype=np.uint64)
    day_of_year = np.ascontiguousarray(yelt_parts[2], dtype=np.uint16)
    out_rp_ids = np.ascontiguousarray(yelt_parts[3], dtype=np.int32)
    losses = np.ascontiguousarray(yelt_parts[4], dtype=np.float64)

    if repeat_days not in (REPEAT_OWN_DAY, REPEAT_CATALOGUE_DAY):
        raise ValueError(f"repeat_days must be '{REPEAT_OWN_DAY}' or '{REPEAT_CATALOGUE_DAY}'.")
    if assigned_days is not None:
        made_up = np.asarray(assigned_days, dtype=bool)
        if made_up.shape != ev_arr.shape:
            raise ValueError("assigned_days must have one value per ELT row.")

    existing_occ = None
    gc.collect()
    try:
        pa.default_memory_pool().release_unused()
    except Exception:
        pass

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


def made_up_day_warning(event_ids: np.ndarray, made_up: np.ndarray) -> str | None:
    """Warning for rows whose day nobody stated and that were put on day 240, or None."""
    n = int(np.count_nonzero(made_up))
    if n == 0:
        return None
    first = int(np.flatnonzero(made_up)[0])
    return (
        f"{n:,} ELT row(s) state no day of year and the event table has none. They were put on day 240, "
        "so a date window or a second-event term acts on that day, not on a real one. "
        f"First: EventID {int(event_ids[first])}. Add the day to the file or the event table."
    )


def elt_rows_to_arrays(rows: Sequence[EltRowInput]) -> tuple[dict[str, np.ndarray], list[str]]:
    """Turn ELT rows into the column arrays the simulator takes, plus the region-peril keys."""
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

    arrays = {
        "event_ids": event_ids,
        "annual_rates": annual_rates,
        "mean_losses": mean_losses,
        "sd_indep": sd_indep,
        "sd_corr": sd_corr,
        "max_losses": max_losses,
        "days": days,
        "rp_ids": rp_ids,
    }
    return arrays, keys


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
    repeat_days: str = REPEAT_CATALOGUE_DAY,
    assigned_days: np.ndarray | None = None,
) -> tuple[YeltTable, float]:
    """Simulate an ELT row list into a canonical YeltTable.

    Returns (yelt_table, theoretical_elt_aal).

    `repeat_days` MUST be passed by product code as `repeat_days_for(...)` (a test
    in tests/test_math_gap_k3.py checks every call under backend/app), with
    `assigned_days` beside it (see `simulate_elt_arrays_to_yelt`). The default
    here is the old `"catalogue_day"` for one reason only: the existing test
    `test_beta_su_is_deterministic_when_both_sds_are_zero_and_capped_at_exposure`
    (tests/test_air_rms_loss_tables.py) calls this function with defaults and
    asserts that every hit sits on the catalogue day, repeats included. With the
    default, two hits of one event in one trial share (trial, EventID, day) and are
    merged into one occurrence downstream, which is wrong. Once that assertion is
    changed, make `"own_day"` the default and drop the old mode.
    """
    arrays, keys = elt_rows_to_arrays(rows)
    return simulate_elt_arrays_to_yelt(
        sim_set_id=sim_set_id,
        name=name,
        event_catalog_id=event_catalog_id,
        region_peril_keys=keys,
        num_trials=num_trials,
        currency=currency,
        seed=seed,
        deal_seed=deal_seed,
        allow_non_seasonal_days=allow_non_seasonal_days,
        repeat_days=repeat_days,
        assigned_days=assigned_days,
        **arrays,
    )


def reconcile_area_yelt_to_portfolio_all(
    area_yelt: YeltTable,
    all_yelt: YeltTable,
    *,
    area_caps: dict[tuple[int, int], float] | None = None,
) -> YeltTable:
    """Scale area-level losses so `sum(areas) == portfolio ALL` on every matching occurrence.

    An occurrence is `(trial_id, event_id)`, so two repeat hits of one event in one trial
    (distinguished by bit-62 tagged `repeat_event_id`) are scaled independently without
    breaking on mixed days (`H-01.3`). When `area_caps` (mapping `(base_event_id, rp_id) ->
    max_exposure`) is supplied, water-filling ensures no reconciled state loss ever breaches
    100% of its Exposure TIV (`H-03.1`).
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
                np.ascontiguousarray(area_yelt.day_of_year, dtype=np.uint16),
                np.ascontiguousarray(all_yelt.day_of_year, dtype=np.uint16),
            ),
            dtype=np.float64,
        )
    else:
        all_totals: dict[tuple[int, int], float] = {}
        for t_id, e_id, loss in zip(
            all_yelt.trial_ids.tolist(), all_yelt.event_ids.tolist(), all_yelt.losses.tolist()
        ):
            occ = (int(t_id), int(e_id))
            all_totals[occ] = all_totals.get(occ, 0.0) + float(loss)

        area_totals: dict[tuple[int, int], float] = {}
        area_counts: dict[tuple[int, int], int] = {}
        for t_id, e_id, loss in zip(
            area_yelt.trial_ids.tolist(), area_yelt.event_ids.tolist(), area_yelt.losses.tolist()
        ):
            occ = (int(t_id), int(e_id))
            area_totals[occ] = area_totals.get(occ, 0.0) + float(loss)
            area_counts[occ] = area_counts.get(occ, 0) + 1

        scaled = np.array(area_yelt.losses, dtype=np.float64, copy=True)
        for idx, (t_id, e_id) in enumerate(zip(area_yelt.trial_ids.tolist(), area_yelt.event_ids.tolist())):
            occ = (int(t_id), int(e_id))
            target = all_totals.get(occ)
            if target is None:
                continue
            denom = area_totals.get(occ, 0.0)
            if denom > 1e-15:
                scaled[idx] *= target / denom
            elif target > 0.0:
                cnt = area_counts.get(occ, 0)
                if cnt > 0:
                    scaled[idx] = target / float(cnt)

    # Water-filling Exposure cap enforcement (`H-03.1`): if scaling pushed any state above
    # its Exposure cap, clamp that state to its cap and redistribute the excess pro-rata across
    # uncapped sibling states in the same (trial_id, event_id) occurrence.
    if area_caps:
        occ_rows: dict[tuple[int, int], list[int]] = {}
        t_list = area_yelt.trial_ids.tolist()
        e_list = area_yelt.event_ids.tolist()
        r_list = area_yelt.rp_ids.tolist()
        over_occs: set[tuple[int, int]] = set()
        for idx in range(len(scaled)):
            ev_raw = int(e_list[idx])
            base_ev = ev_raw & ((1 << 46) - 1) if (ev_raw & (1 << 62)) else ev_raw
            cap = area_caps.get((base_ev, int(r_list[idx])))
            if cap is not None and cap > 0.0 and scaled[idx] > cap + 1e-12:
                over_occs.add((int(t_list[idx]), ev_raw))
        if over_occs:
            for idx in range(len(scaled)):
                key = (int(t_list[idx]), int(e_list[idx]))
                if key in over_occs:
                    occ_rows.setdefault(key, []).append(idx)
            for (_t_id, ev_raw), idxs in occ_rows.items():
                base_ev = ev_raw & ((1 << 46) - 1) if (ev_raw & (1 << 62)) else ev_raw
                target = float(sum(scaled[i] for i in idxs))
                caps = [area_caps.get((base_ev, int(r_list[i]))) for i in idxs]
                vals = [float(scaled[i]) for i in idxs]
                locked = [False] * len(idxs)
                for _ in range(len(idxs) + 1):
                    excess = 0.0
                    changed = False
                    for j, (v, c) in enumerate(zip(vals, caps)):
                        if not locked[j] and c is not None and c > 0.0 and v > c + 1e-12:
                            excess += v - c
                            vals[j] = c
                            locked[j] = True
                            changed = True
                    if not changed or excess <= 1e-12:
                        break
                    free = [j for j in range(len(idxs)) if not locked[j]]
                    if not free:
                        break
                    free_sum = sum(vals[j] for j in free)
                    if free_sum > 1e-15:
                        for j in free:
                            vals[j] += excess * (vals[j] / free_sum)
                    else:
                        share = excess / float(len(free))
                        for j in free:
                            vals[j] += share
                # Final safety clamp against individual caps
                for j, i in enumerate(idxs):
                    c = caps[j]
                    scaled[i] = min(vals[j], c) if (c is not None and c > 0.0) else vals[j]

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
