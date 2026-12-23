"""Vendor event-rate and event-info tables, keyed by catalogue id.

An ELT without a Rate column is paired with the table stored for the same
catalogue. Rates are never invented. Days come from the table when the loss
file has none.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from app.db.database import get_data_dir, get_session
from app.db.models import EventRateTableRecord
from app.services.loss_catalogue import CatalogueError, parse_csv_rows

_EVENT_COLS = {"event_id", "eventid", "event", "evt_id"}
_RATE_COLS = {"annual_rate", "rate", "frequency", "freq", "annual_frequency"}
_DAY_COLS = {"day_of_year", "day", "doy", "event_day", "eventday"}


def _norm_col(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name.strip().lower()).strip("_")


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


def looks_like_event_rate_table(header: list[str]) -> bool:
    cols = {_norm_col(h) for h in header if h and str(h).strip()}
    has_event = bool(cols & _EVENT_COLS)
    has_rate = bool(cols & _RATE_COLS)
    has_loss = bool(cols & {"loss", "loss_amount", "mean_loss", "mean", "gross_loss"})
    has_trial = bool(cols & {"trial_id", "trial", "year", "year_id", "period"})
    return has_event and has_rate and not has_loss and not has_trial


def parse_event_rate_bytes(raw_bytes: bytes, filename: str) -> dict[int, tuple[float, int | None]]:
    """Return event_id -> (annual_rate, day_or_none)."""
    name = (filename or "").lower()
    if name.endswith(".parquet"):
        table = pq.read_table(io.BytesIO(raw_bytes))
        header = list(table.column_names)
        rows = table.to_pylist()
        parsed = [{h: ("" if row.get(h) is None else str(row.get(h))) for h in header} for row in rows]
    else:
        header, parsed = parse_csv_rows(raw_bytes)
    event_col = _find(header, _EVENT_COLS)
    rate_col = _find(header, _RATE_COLS)
    day_col = _find(header, _DAY_COLS)
    if not event_col or not rate_col:
        raise CatalogueError(
            "The event-rate table needs EventID and Rate columns. "
            "Day is optional and is used when the ELT has no day."
        )
    out: dict[int, tuple[float, int | None]] = {}
    for i, row in enumerate(parsed, start=2):
        raw_event = (row.get(event_col) or "").strip()
        raw_rate = (row.get(rate_col) or "").strip()
        try:
            event_id = int(float(raw_event))
            rate = float(raw_rate)
        except ValueError as exc:
            raise CatalogueError(f"Event-rate row {i} has a non-numeric EventID or Rate.") from exc
        if rate < 0 or rate != rate:
            raise CatalogueError(f"Event-rate row {i} has an invalid Rate ({raw_rate}).")
        day: int | None = None
        if day_col:
            raw_day = (row.get(day_col) or "").strip()
            if raw_day:
                try:
                    day = int(float(raw_day))
                except ValueError as exc:
                    raise CatalogueError(f"Event-rate row {i} has a non-numeric Day.") from exc
                if day < 1 or day > 365:
                    raise CatalogueError(f"Event-rate row {i} Day must be between 1 and 365.")
        out[event_id] = (rate, day)
    if not out:
        raise CatalogueError("The event-rate table has no rows.")
    return out


def store_event_rate_table(
    *,
    catalog_id: str,
    raw_bytes: bytes,
    filename: str,
    vendor: str | None = None,
) -> dict[int, tuple[float, int | None]]:
    catalog = (catalog_id or "").strip()
    if not catalog:
        raise CatalogueError("An event-rate table needs a vendor catalogue id.")
    rates = parse_event_rate_bytes(raw_bytes, filename)
    path = _rate_dir() / f"{catalog}.parquet"
    event_ids = list(rates)
    pq.write_table(
        pa.table({
            "event_id": pa.array(event_ids, type=pa.uint64()),
            "rate": pa.array([rates[e][0] for e in event_ids], type=pa.float64()),
            "day_of_year": pa.array(
                [rates[e][1] if rates[e][1] is not None else 0 for e in event_ids],
                type=pa.int16(),
            ),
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
                event_count=len(rates),
            )
        )
        db.commit()
    return rates


def load_event_rate_table(catalog_id: str) -> dict[int, tuple[float, int | None]] | None:
    catalog = (catalog_id or "").strip()
    if not catalog:
        return None
    with get_session() as db:
        rec = db.get(EventRateTableRecord, catalog)
        if rec is None or not rec.parquet_path:
            return None
        path = Path(rec.parquet_path)
    if not path.exists():
        return None
    table = pq.read_table(path)
    out: dict[int, tuple[float, int | None]] = {}
    for event_id, rate, day in zip(
        table["event_id"].to_pylist(),
        table["rate"].to_pylist(),
        table["day_of_year"].to_pylist(),
    ):
        day_i = int(day) if day else None
        out[int(event_id)] = (float(rate), day_i if day_i and day_i > 0 else None)
    return out


def apply_event_rates(
    rows: list,
    *,
    catalog_id: str,
    require_vendor_day: bool,
) -> None:
    """Fill missing Rate and Day from the catalogue table. Mutates rows."""
    table = load_event_rate_table(catalog_id)
    missing_rate = [row for row in rows if row.annual_rate is None or float(row.annual_rate) <= 0]
    if missing_rate and table is None:
        raise CatalogueError(
            "This ELT has no Rate column and no event-rate table is stored for catalogue "
            f"'{catalog_id}'. Upload the matching event-rate table, or add a Rate column. "
            "Rates are not invented."
        )
    for row in rows:
        info = table.get(int(row.event_id)) if table else None
        if row.annual_rate is None or float(row.annual_rate) <= 0:
            if info is None:
                raise CatalogueError(
                    f"EventID {row.event_id} has no Rate, and the event-rate table for "
                    f"catalogue '{catalog_id}' does not contain that EventID."
                )
            row.annual_rate = float(info[0])
        day = int(row.day_of_year or 0)
        if day < 1 or day > 365:
            if info and info[1]:
                row.day_of_year = int(info[1])
            elif require_vendor_day:
                raise CatalogueError(
                    f"EventID {row.event_id} has no day of year. Add a Day column on the ELT "
                    "or on the event-rate / event-info table. Vendor days are not defaulted to 240."
                )
            else:
                row.day_of_year = 240
