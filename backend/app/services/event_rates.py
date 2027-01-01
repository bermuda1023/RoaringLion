"""Vendor event-rate and event-info tables, keyed by catalogue id.

An ELT without a Rate column is paired with the table stored for the same
catalogue. Rates are never invented. Days come from the table when the loss
file has none (or deterministic uniform 1..365 days when explicitly opted in
for non-seasonal perils such as Earthquake).

Uses columnar Polars/PyArrow ingest and vectorized NumPy searchsorted joins so
500,000+ event RMS 24.0 / AIR rate tables load and join in milliseconds.
"""

from __future__ import annotations

import io
from pathlib import Path
import re

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir, get_session
from app.db.models import EventRateTableRecord
from app.engine.elt_simulator import deterministic_non_seasonal_day
from app.services.loss_catalogue import (
    CatalogueError,
    maybe_decompress_gzip,
    peek_csv_event_col_override,
    polars_series_to_u64,
    validate_csv_not_truncated,
)
from app.services.safe_ids import assert_inside_root, safe_file_id

_EVENT_COLS = {"event_id", "eventid", "event", "evt_id"}
_RATE_COLS = {"annual_rate", "rate", "frequency", "freq", "annual_frequency"}
_DAY_COLS = {"day_of_year", "day", "doy", "event_day", "eventday"}


def _norm_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def _find(header: list[str], candidates: set[str]) -> str | None:
    mapping = {_norm_col(h): h for h in header if h and str(h).strip()}
    for cand in candidates:
        if cand in mapping:
            return mapping[cand]
    return None


def _rate_dir() -> Path:
    path = get_data_dir() / "event_rates"
    path.mkdir(parents=True, exist_ok=True)
    return path


# Same length as the catalogue id column and the occurrence-file name in elt_simulator.
_MAX_CATALOG_ID_LEN = 80


def _safe_catalog_id(catalog_id: str) -> str:
    """The catalogue id names the stored file, so it must be a plain file-safe id."""
    catalog = (catalog_id or "").strip()
    if not catalog:
        raise CatalogueError("An event-rate table needs a vendor catalogue id.")
    try:
        return safe_file_id(catalog, "vendor catalogue id", max_len=_MAX_CATALOG_ID_LEN)
    except ValueError as exc:
        raise CatalogueError(str(exc)) from exc


def _rate_path(catalog: str) -> Path:
    root = _rate_dir()
    path = root / f"{catalog}.parquet"
    try:
        assert_inside_root(path, root, "event-rate table")
    except ValueError as exc:
        raise CatalogueError(str(exc)) from exc
    return path


def looks_like_event_rate_table(header: list[str]) -> bool:
    cols = {_norm_col(h) for h in header if h and str(h).strip()}
    has_event = bool(cols & _EVENT_COLS)
    has_rate = bool(cols & _RATE_COLS)
    has_loss = bool(cols & {"loss", "loss_amount", "mean_loss", "mean", "gross_loss"})
    has_trial = bool(cols & {"trial_id", "trial", "year", "year_id", "period"})
    return has_event and has_rate and not has_loss and not has_trial


def _parse_event_rate_arrays(
    raw_bytes: bytes,
    filename: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Columnar parse returning sorted `(event_id: uint64, rate: float64, day_of_year: int16)`."""
    import polars as pl

    data, clean_name = maybe_decompress_gzip(raw_bytes, filename or "")
    lower = clean_name.lower()
    if lower.endswith(".parquet"):
        df = pl.read_parquet(io.BytesIO(data))
    else:
        validate_csv_not_truncated(data)
        ev_overrides = peek_csv_event_col_override(data, _EVENT_COLS)
        try:
            df = pl.read_csv(
                io.BytesIO(data),
                infer_schema_length=10_000,
                truncate_ragged_lines=False,
                schema_overrides=ev_overrides or None,
            )
        except Exception as exc:
            raise CatalogueError(f"Event-rate CSV could not be parsed cleanly: {exc}") from exc

    header = [str(c).strip() for c in df.columns]
    if header != list(df.columns):
        df = df.rename(dict(zip(df.columns, header)))

    event_col = _find(header, _EVENT_COLS)
    rate_col = _find(header, _RATE_COLS)
    day_col = _find(header, _DAY_COLS)
    if not event_col or not rate_col:
        raise CatalogueError(
            "The event-rate table needs EventID and Rate columns. "
            "Day is optional and is used when the ELT has no day."
        )
    if df.height == 0:
        raise CatalogueError("The event-rate table has no rows.")

    ev_u64 = polars_series_to_u64(df[event_col], label="Event-rate table")
    if df[rate_col].null_count() > 0:
        raise CatalogueError("Event-rate table has a blank or null Rate.")
    try:
        rt_arr = df[rate_col].cast(pl.Float64, strict=True).to_numpy()
    except Exception as exc:
        raise CatalogueError("Event-rate table has a non-numeric Rate.") from exc

    if np.any(~np.isfinite(rt_arr)) or np.any(rt_arr < 0):
        raise CatalogueError("Event-rate table has a negative, NaN, or non-finite Rate.")

    rt_f64 = np.ascontiguousarray(rt_arr, dtype=np.float64)

    if day_col:
        try:
            day_f = df[day_col].cast(pl.Float64, strict=True).fill_null(0.0).to_numpy()
        except Exception as exc:
            raise CatalogueError("Event-rate table has a non-numeric Day.") from exc
        if np.any(~np.isfinite(day_f)):
            raise CatalogueError("Event-rate table has a NaN or infinite Day.")
        nonzero_days = day_f[day_f != 0.0]
        if len(nonzero_days) > 0 and (np.any(nonzero_days < 1) or np.any(nonzero_days > 366)):
            raise CatalogueError("Event-rate table Day must be between 1 and 366.")
        dy_i16 = np.ascontiguousarray(day_f.astype(np.int16), dtype=np.int16)
    else:
        dy_i16 = np.zeros(len(ev_u64), dtype=np.int16)

    # Sort by event_id and deduplicate keeping last occurrence (matches dict overwrite semantics)
    order = np.argsort(ev_u64, kind="mergesort")
    ev_s = ev_u64[order]
    rt_s = rt_f64[order]
    dy_s = dy_i16[order]
    if len(ev_s) > 1 and np.any(ev_s[:-1] == ev_s[1:]):
        keep = np.empty(len(ev_s), dtype=bool)
        keep[:-1] = ev_s[:-1] != ev_s[1:]
        keep[-1] = True
        ev_s = np.ascontiguousarray(ev_s[keep], dtype=np.uint64)
        rt_s = np.ascontiguousarray(rt_s[keep], dtype=np.float64)
        dy_s = np.ascontiguousarray(dy_s[keep], dtype=np.int16)

    return ev_s, rt_s, dy_s


def parse_event_rate_bytes(raw_bytes: bytes, filename: str) -> dict[int, tuple[float, int | None]]:
    """Return event_id -> (annual_rate, day_or_none)."""
    ev_s, rt_s, dy_s = _parse_event_rate_arrays(raw_bytes, filename)
    out: dict[int, tuple[float, int | None]] = {}
    for eid, rate, day in zip(ev_s.tolist(), rt_s.tolist(), dy_s.tolist()):
        out[int(eid)] = (float(rate), int(day) if day > 0 else None)
    return out


class _EventRateSummaryDict(dict):
    """Dict-compatible return handle reporting exact event_count via len() without allocating 500k Python tuples."""

    def __init__(self, total_count: int, sample: dict[int, tuple[float, int | None]]) -> None:
        super().__init__(sample)
        self._total_count = int(total_count)

    def __len__(self) -> int:
        return self._total_count


def store_event_rate_table(
    *,
    catalog_id: str,
    raw_bytes: bytes,
    filename: str,
    vendor: str | None = None,
) -> dict[int, tuple[float, int | None]]:
    catalog = _safe_catalog_id(catalog_id)
    ev_s, rt_s, dy_s = _parse_event_rate_arrays(raw_bytes, filename)
    path = _rate_path(catalog)
    pq.write_table(
        pa.table({
            "event_id": pa.array(ev_s, type=pa.uint64()),
            "rate": pa.array(rt_s, type=pa.float64()),
            "day_of_year": pa.array(dy_s, type=pa.int16()),
        }),
        path,
        compression="zstd",
    )
    with get_session() as db:
        db.merge(
            EventRateTableRecord(
                catalog_id=catalog,
                vendor=(vendor or "").strip() or None,
                parquet_path=str(path),
                event_count=int(len(ev_s)),
            )
        )
        db.commit()
    if len(ev_s) <= 50_000:
        return {
            int(eid): (float(rate), int(day) if day > 0 else None)
            for eid, rate, day in zip(ev_s.tolist(), rt_s.tolist(), dy_s.tolist())
        }
    return _EventRateSummaryDict(
        int(len(ev_s)),
        {int(ev_s[0]): (float(rt_s[0]), int(dy_s[0]) if dy_s[0] > 0 else None)},
    )


def store_event_rate_arrays(
    *,
    catalog_id: str,
    event_ids: np.ndarray,
    rates: np.ndarray,
    days: np.ndarray | None = None,
    vendor: str | None = None,
) -> int:
    """Fast columnar persistence for large vendor event-rate tables (e.g. RDM pulls)."""
    catalog = _safe_catalog_id(catalog_id)
    ev_u64 = np.ascontiguousarray(event_ids, dtype=np.uint64)
    rt_f64 = np.ascontiguousarray(rates, dtype=np.float64)
    dy_i16 = (
        np.ascontiguousarray(days, dtype=np.int16)
        if days is not None
        else np.zeros(len(ev_u64), dtype=np.int16)
    )
    order = np.argsort(ev_u64, kind="mergesort")
    ev_s = np.ascontiguousarray(ev_u64[order], dtype=np.uint64)
    rt_s = np.ascontiguousarray(rt_f64[order], dtype=np.float64)
    dy_s = np.ascontiguousarray(dy_i16[order], dtype=np.int16)
    if len(ev_s) > 1 and np.any(ev_s[:-1] == ev_s[1:]):
        keep = np.empty(len(ev_s), dtype=bool)
        keep[:-1] = ev_s[:-1] != ev_s[1:]
        keep[-1] = True
        ev_s = np.ascontiguousarray(ev_s[keep], dtype=np.uint64)
        rt_s = np.ascontiguousarray(rt_s[keep], dtype=np.float64)
        dy_s = np.ascontiguousarray(dy_s[keep], dtype=np.int16)
    path = _rate_path(catalog)
    pq.write_table(
        pa.table({
            "event_id": pa.array(ev_s, type=pa.uint64()),
            "rate": pa.array(rt_s, type=pa.float64()),
            "day_of_year": pa.array(dy_s, type=pa.int16()),
        }),
        path,
        compression="zstd",
    )
    with get_session() as db:
        db.merge(
            EventRateTableRecord(
                catalog_id=catalog,
                vendor=(vendor or "").strip() or None,
                parquet_path=str(path),
                event_count=int(len(ev_s)),
            )
        )
        db.commit()
    return int(len(ev_s))


def load_event_rate_arrays(
    catalog_id: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return sorted `(event_id: uint64, rate: float64, day_of_year: int16)` or None."""
    catalog = (catalog_id or "").strip()
    if not catalog:
        return None
    with get_session() as db:
        rec = db.get(EventRateTableRecord, catalog)
        if rec is None or not rec.parquet_path:
            return None
        path = Path(rec.parquet_path)
    try:
        # A stored path that points outside the rate folder is never read.
        assert_inside_root(path, _rate_dir(), "event-rate table")
    except ValueError:
        return None
    if not path.exists():
        return None
    table = pq.read_table(path)
    ev = np.ascontiguousarray(table["event_id"].to_numpy(), dtype=np.uint64)
    rt = np.ascontiguousarray(table["rate"].to_numpy(), dtype=np.float64)
    dy = np.ascontiguousarray(table["day_of_year"].to_numpy(), dtype=np.int16)
    if len(ev) > 1 and np.any(ev[:-1] > ev[1:]):
        order = np.argsort(ev, kind="mergesort")
        ev = np.ascontiguousarray(ev[order], dtype=np.uint64)
        rt = np.ascontiguousarray(rt[order], dtype=np.float64)
        dy = np.ascontiguousarray(dy[order], dtype=np.int16)
    return ev, rt, dy


def load_event_rate_table(catalog_id: str) -> dict[int, tuple[float, int | None]] | None:
    arrays = load_event_rate_arrays(catalog_id)
    if arrays is None:
        return None
    ev, rt, dy = arrays
    out: dict[int, tuple[float, int | None]] = {}
    for event_id, rate, day in zip(ev.tolist(), rt.tolist(), dy.tolist()):
        out[int(event_id)] = (float(rate), int(day) if day > 0 else None)
    return out


def join_event_rates_arrays(
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    days: np.ndarray,
    *,
    catalog_id: str,
    require_vendor_day: bool,
    allow_non_seasonal_days: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized O(M log E) join of missing rates and days via np.searchsorted."""
    rates_out, days_out, _made_up = join_event_rates_with_day_source(
        event_ids,
        annual_rates,
        days,
        catalog_id=catalog_id,
        require_vendor_day=require_vendor_day,
        allow_non_seasonal_days=allow_non_seasonal_days,
    )
    return rates_out, days_out


def join_event_rates_with_day_source(
    event_ids: np.ndarray,
    annual_rates: np.ndarray,
    days: np.ndarray,
    *,
    catalog_id: str,
    require_vendor_day: bool,
    allow_non_seasonal_days: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """`join_event_rates_arrays`, plus which rows got a day that neither the file nor the
    event table states (one bool per row: the platform made it up)."""
    ev_arr = np.ascontiguousarray(event_ids, dtype=np.uint64)
    rt_arr = np.array(annual_rates, dtype=np.float64, copy=True)
    dy_arr = np.array(days, dtype=np.uint16, copy=True)

    need_rate = (~np.isfinite(rt_arr)) | (rt_arr <= 0.0)
    need_day = (dy_arr < 1) | (dy_arr > 366)

    tbl = load_event_rate_arrays(catalog_id) if (np.any(need_rate) or np.any(need_day)) else None
    if np.any(need_rate) and tbl is None:
        raise CatalogueError(
            "This ELT has no Rate column and no event-rate table is stored for catalogue "
            f"'{catalog_id}'. Upload the matching event-rate table, or add a Rate column. "
            "Rates are not invented."
        )

    if tbl is not None and len(ev_arr) > 0:
        t_ev, t_rt, t_dy = tbl
        if len(t_ev) == 0:
            if np.any(need_rate):
                first_missing = int(ev_arr[int(np.flatnonzero(need_rate)[0])])
                raise CatalogueError(
                    f"EventID {first_missing} has no Rate, and the event-rate table for "
                    f"catalogue '{catalog_id}' does not contain that EventID."
                )
        else:
            pos = np.searchsorted(t_ev, ev_arr)
            in_bounds = pos < len(t_ev)
            safe_pos = np.where(in_bounds, pos, 0)
            matched = in_bounds & (t_ev[safe_pos] == ev_arr)

            missing_rate_mask = need_rate & (~matched)
            if np.any(missing_rate_mask):
                first_idx = int(np.flatnonzero(missing_rate_mask)[0])
                raise CatalogueError(
                    f"EventID {int(ev_arr[first_idx])} has no Rate, and the event-rate table for "
                    f"catalogue '{catalog_id}' does not contain that EventID."
                )
            fill_r = need_rate & matched
            if np.any(fill_r):
                rt_arr[fill_r] = t_rt[safe_pos[fill_r]]

            fill_d = need_day & matched & (t_dy[safe_pos] > 0)
            if np.any(fill_d):
                dy_arr[fill_d] = t_dy[safe_pos[fill_d]].astype(np.uint16)

    still_no_day = (dy_arr < 1) | (dy_arr > 366)
    if np.any(still_no_day):
        if allow_non_seasonal_days:
            for idx in np.flatnonzero(still_no_day).tolist():
                dy_arr[idx] = deterministic_non_seasonal_day(catalog_id, int(ev_arr[idx]))
        elif require_vendor_day:
            first_idx = int(np.flatnonzero(still_no_day)[0])
            raise CatalogueError(
                f"EventID {int(ev_arr[first_idx])} has no day of year. Add a Day column on the ELT "
                "or on the event-rate / event-info table. Vendor days are not defaulted to 240."
            )
        else:
            dy_arr[still_no_day] = 240

    return rt_arr, dy_arr, still_no_day


def apply_event_rates(
    rows: list,
    *,
    catalog_id: str,
    require_vendor_day: bool,
    allow_non_seasonal_days: bool = False,
) -> np.ndarray:
    """Fill missing Rate and Day from the catalogue table. Mutates rows.

    Returns one bool per row: True where the day was made up by the platform."""
    if not rows:
        return np.zeros(0, dtype=bool)
    ev = np.array([int(r.event_id) for r in rows], dtype=np.uint64)
    rt = np.array([float(r.annual_rate or 0.0) for r in rows], dtype=np.float64)
    dy = np.array([int(r.day_of_year or 0) for r in rows], dtype=np.uint16)
    out_rt, out_dy, made_up = join_event_rates_with_day_source(
        ev,
        rt,
        dy,
        catalog_id=catalog_id,
        require_vendor_day=require_vendor_day,
        allow_non_seasonal_days=allow_non_seasonal_days,
    )
    for row, rate_v, day_v in zip(rows, out_rt.tolist(), out_dy.tolist()):
        row.annual_rate = float(rate_v)
        row.day_of_year = int(day_v)
    return made_up
