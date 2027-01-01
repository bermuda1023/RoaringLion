"""Bounded, streaming-safe parsers for submission intake (YELT/ELT, PDF, Excel, text, pictures).

Heavy document libraries (`pypdf`, `openpyxl`, `Pillow`) are imported lazily inside their
parser functions so startup RSS on 2 GB RAM containers (1400 MB process cap) stays minimal.
Every picture is downscaled to one JPEG before it is sent. One page is decoded at a time,
and that bitmap is released before the next page is opened. Page vision calls then run
together; they only wait on the network.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from app.engine.elt_simulator import MAX_ELT_ANNUAL_RATE
from app.engine.sim_generator import REGION_PERILS
from app.services.loss_catalogue import (
    CatalogueError,
    declared_trial_count_from_rows,
    declared_unit_from_rows,
    maybe_decompress_gzip,
    parse_csv_rows,
    require_known_region_peril,
    unit_from_header,
    validate_csv_not_truncated,
)
from app.models.intake import (
    ExtractedClaimRow,
    IntakeExtractedData,
    IntakeFileKind,
    IntakeLayerDraft,
    IntakeLossHistoryRow,
    YearlyExposureFactor,
)
from app.models.phase1 import EltRowInput

logger = logging.getLogger(__name__)

# Text pages only. Picture pages stay on the smaller vision cap so bitmaps are not piled up.
MAX_PDF_PAGES = 120
MAX_EXCEL_SHEETS = 12
MAX_EXCEL_ROWS_PER_SHEET = 2_000
MAX_EXCEL_COLS = 30
MAX_TEXT_CHARS = 120_000
MAX_ELT_ROWS = 5_000_000
MAX_ELT_EXPECTED_EVENTS = 100_000_000
MIN_YELT_TRIALS = 1
MAX_YELT_TRIALS = 1_000_000

EXCEL_INTAKE_EXTS = {".xlsx", ".xlsm", ".xls"}
TEXT_INTAKE_EXTS = {".txt", ".md", ".markdown", ".text", ".log", ".rst"}
IMAGE_INTAKE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".jpe",
    ".jfif",
    ".webp",
    ".gif",
    ".heic",
    ".heif",
    ".bmp",
    ".tif",
    ".tiff",
    ".avif",
}

_TRIAL_COLS = {"trial_id", "trial", "sim_year", "simulation_year", "year_id", "year", "yearid", "period", "period_id"}
_EVENT_COLS = {"event_id", "eventid", "event", "evt_id"}
_LOSS_COLS = {
    "loss_amount", "loss", "gross_loss", "ground_up_loss", "gu_loss", "amount",
    "loss_m", "loss_amount_m", "loss_usd_m", "loss_millions",
    "loss_usd", "loss_amount_usd", "loss_dollars",
    "loss_k", "loss_usd_k", "loss_amount_k",
    "loss_b", "loss_bn", "loss_amount_b", "industry_loss_b",
}
_DAY_COLS = {"day_of_year", "day", "doy", "event_day"}
_RP_COLS = {"region_peril_key", "region_peril", "regionperil", "peril_region", "zone_peril"}
_RATE_COLS = {"annual_rate", "rate", "frequency", "freq", "annual_frequency"}
_MEAN_COLS = {
    "mean_loss", "mean", "expected_loss", "avg_loss", "loss_mean",
    "mean_loss_m", "mean_loss_usd", "mean_loss_k", "mean_loss_usd_k", "mean_loss_b",
}
_SD_INDEP_COLS = {
    "sd_indep", "sdi", "std_indep", "sd_independent", "stddevi",
    "standard_deviation_independent", "independent_standard_deviation",
}
_SD_CORR_COLS = {
    "sd_corr", "sdc", "std_corr", "sd_correlated", "stddevc",
    "standard_deviation_correlated", "correlated_standard_deviation",
}
_MAX_LOSS_COLS = {"max_loss", "exp_value", "exposure", "max_payout"}

_CANONICAL_RP_SET = set(REGION_PERILS)

_REGION_PERIL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bUS-FL-TRI-WS\b", re.I), "US-FL-TRI-WS"),
    (re.compile(r"\bUS-FL-WS\b|florida\s+(?:wind|hurricane|named\s+storm|cat)", re.I), "US-FL-WS"),
    (re.compile(r"\bUS-TX-WS\b|texas\s+(?:wind|hurricane|gulf)", re.I), "US-TX-WS"),
    (re.compile(r"\bUS-SE-WS\b|southeast\s+(?:wind|hurricane)", re.I), "US-SE-WS"),
    (re.compile(r"\bUS-NE-WS\b|northeast\s+(?:wind|hurricane|storm)", re.I), "US-NE-WS"),
    (re.compile(r"\bUS-CA-EQ\b|california\s+(?:quake|earthquake|eq)", re.I), "US-CA-EQ"),
    (re.compile(r"\bUS-PNW-EQ\b|pacific\s+northwest\s+(?:quake|earthquake|eq)", re.I), "US-PNW-EQ"),
    (re.compile(r"\bUS-MW-CS\b|midwest\s+(?:convective|scs|hail|tornado)", re.I), "US-MW-CS"),
    (re.compile(r"\bUS-CA-WF\b|california\s+wildfire", re.I), "US-CA-WF"),
    (re.compile(r"\bJP-KANTO-EQ\b|(?:japan|tokyo|kanto)\s+(?:quake|earthquake|eq)", re.I), "JP-KANTO-EQ"),
    (re.compile(r"\bJP-TY-WS\b|japan\s+(?:typhoon|wind)", re.I), "JP-TY-WS"),
    (re.compile(r"\bEU-DE-WS\b|(?:europe|european|germany)\s+(?:wind|windstorm)", re.I), "EU-DE-WS"),
    (re.compile(r"\bEU-UK-FL\b|(?:uk|europe)\s+flood", re.I), "EU-UK-FL"),
]

_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


@dataclass
class DetectedYeltSpec:
    trial_col: str
    event_col: str
    loss_col: str
    day_col: str | None
    region_peril_col: str | None
    default_region_peril: str = ""
    num_trials: int | None = None
    # Not set here: the ingest reads the currency from the file itself.
    currency: str | None = None
    loss_unit: str | None = None
    dense_trials: bool = False


@dataclass
class DetectedEltSpec:
    rows: list[EltRowInput]
    # Currency the file itself carries (a currency column or a loss header). None = not stated.
    currency: str | None = None
    num_trials: int = 100_000
    loss_unit: str | None = None
    vendor_elt: bool = False
    needs_rate_table: bool = False


@dataclass
class ParsedSubmissionFile:
    file_kind: IntakeFileKind
    yelt_spec: DetectedYeltSpec | None = None
    elt_spec: DetectedEltSpec | None = None
    extracted: IntakeExtractedData = field(default_factory=IntakeExtractedData)
    overall_confidence: float = 0.5


def _norm_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def _find_col(col_map: dict[str, str], candidates: set[str]) -> str | None:
    for c in candidates:
        if c in col_map:
            return col_map[c]
    return None


def classify_modelling_header(
    raw_bytes: bytes,
    filename: str,
) -> tuple[IntakeFileKind | None, dict[str, Any]]:
    """Header-only O(1) classifier for CSV, .csv.gz, and Parquet ELTs / PLTs / YELTs.

    Avoids materializing millions of Python dicts/Pydantic rows on large vendor uploads
    (e.g. 26 MB / 450k-row RMS EQ ELTs or 200 MB SCS catalogues).
    """
    data, clean_name = maybe_decompress_gzip(raw_bytes, filename or "")
    ext = Path(clean_name).suffix.lower()
    if ext == ".parquet":
        import pyarrow.parquet as pq

        pf = pq.ParquetFile(io.BytesIO(data))
        header = [str(n).strip() for n in pf.schema_arrow.names]
    elif ext == ".csv":
        nl = data.find(b"\n")
        first_line = (data[:nl] if nl != -1 else data[:16_384]).decode("utf-8-sig", errors="replace")
        try:
            header = [h.strip() for h in next(csv.reader([first_line]))]
        except StopIteration:
            return None, {}
    else:
        return None, {}

    if not header or len(header) < 2:
        return None, {}

    col_map = {_norm_col(h): h for h in header if h and h.strip()}
    trial_col = _find_col(col_map, _TRIAL_COLS)
    event_col = _find_col(col_map, _EVENT_COLS)
    loss_col = _find_col(col_map, _LOSS_COLS)
    rate_col = _find_col(col_map, _RATE_COLS)
    mean_col = _find_col(col_map, _MEAN_COLS)
    sd_i_col = _find_col(col_map, _SD_INDEP_COLS)
    sd_c_col = _find_col(col_map, _SD_CORR_COLS)
    max_col = _find_col(col_map, _MAX_LOSS_COLS)
    day_col = _find_col(col_map, _DAY_COLS)
    rp_col = _find_col(col_map, _RP_COLS)
    vendor_elt = _header_is_vendor_elt(col_map) or (
        bool(event_col) and not trial_col and not rate_col and bool(loss_col or mean_col)
    )

    if trial_col and loss_col:
        return IntakeFileKind.YELT, {
            "trial_col": trial_col,
            "event_col": event_col or "",
            "loss_col": loss_col,
            "day_col": day_col,
            "region_peril_col": rp_col,
            "loss_unit": unit_from_header(loss_col),
        }

    if event_col and not trial_col and (mean_col or loss_col) and (
        rate_col or vendor_elt or sd_i_col or sd_c_col or max_col
    ):
        val_col = mean_col or loss_col
        return IntakeFileKind.ELT, {
            "event_col": event_col,
            "rate_col": rate_col,
            "loss_col": val_col,
            "sd_indep_col": sd_i_col,
            "sd_corr_col": sd_c_col,
            "max_loss_col": max_col,
            "day_col": day_col,
            "region_peril_col": rp_col,
            "vendor_elt": bool(vendor_elt or not rate_col),
            "loss_unit": unit_from_header(val_col),
        }

    return None, {}


def _detect_csv_modelling_header_only_yelt(
    raw_bytes: bytes,
    trial_col: str,
    event_col: str,
    loss_col: str,
    day_col: str | None,
    rp_col: str | None,
) -> DetectedYeltSpec:
    import polars as pl

    validate_csv_not_truncated(raw_bytes)
    df = pl.read_csv(io.BytesIO(raw_bytes), n_rows=100, truncate_ragged_lines=False)
    default_rp = ""
    if rp_col and rp_col in df.columns and df.height > 0:
        val = df[rp_col][0]
        if val is not None:
            default_rp = str(val).strip()
    return DetectedYeltSpec(
        trial_col=trial_col,
        event_col=event_col,
        loss_col=loss_col,
        day_col=day_col,
        region_peril_col=rp_col,
        default_region_peril=default_rp,
        num_trials=None,
        loss_unit=unit_from_header(loss_col),
    )


def _header_is_vendor_elt(col_map: dict[str, str]) -> bool:
    names = set(col_map)
    rms_sd = bool(names & {
        "standard_deviation_independent",
        "standard_deviation_correlated",
        "stddevi",
        "stddevc",
    })
    return rms_sd or ("exposure" in names and bool(names & _EVENT_COLS) and bool(names & _LOSS_COLS))


def _looks_like_modelling_header(col_map: dict[str, str]) -> bool:
    names = set(col_map)
    has_event = bool(names & _EVENT_COLS)
    has_trial = bool(names & _TRIAL_COLS)
    has_loss = bool(names & _LOSS_COLS) or bool(names & _MEAN_COLS)
    has_rate = bool(names & _RATE_COLS)
    return (has_event and has_loss) or (has_trial and has_loss) or (has_event and has_rate)


def _rows_currency(header: list[str], rows: list[dict[str, str]], loss_col: str | None) -> str | None:
    """Currency an ELT file carries: one value in a currency column, or a code in the loss header.

    Mixed values are refused. None means the file does not say.
    """
    from app.services.currency import currency_from_header, currency_from_values, find_currency_column

    col = find_currency_column(header)
    found = currency_from_values((row.get(col) for row in rows), what="The ELT") if col else None
    return found or currency_from_header(loss_col)


def _parse_elt_rows(
    parsed_rows: list[dict[str, str]],
    *,
    event_col: str,
    rate_col: str | None,
    val_col: str,
    sd_i_col: str | None,
    sd_c_col: str | None,
    max_col: str | None,
    day_col: str | None,
    rp_col: str | None,
    vendor_elt: bool,
) -> list[EltRowInput]:
    rows: list[EltRowInput] = []
    elt_num_trials = 100_000
    cumulative_rate = 0.0
    if len(parsed_rows) > MAX_ELT_ROWS:
        raise ValueError(
            f"This ELT has more than {MAX_ELT_ROWS:,} rows. Split the catalogue and upload again."
        )
    for idx, row in enumerate(parsed_rows):
        try:
            ev_id = int(float(row[event_col]))
            mean = float(row[val_col])
            rate = float(row[rate_col]) if rate_col else 0.0
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError(
                f"ELT row {idx + 2} has a blank or non-numeric EventID, Rate, or Loss. "
                "Fix the row and upload the full catalogue again."
            ) from exc
        if rate_col and rate <= 0:
            continue
        if mean < 0:
            raise ValueError(
                f"ELT row {idx + 2} has a negative mean_loss ({mean}). "
                "Use zero or positive losses and upload again."
            )
        if rate_col and (not (rate == rate) or rate > MAX_ELT_ANNUAL_RATE):
            raise ValueError(
                f"ELT annual_rate ({rate}) exceeds the maximum allowed rate ({MAX_ELT_ANNUAL_RATE:g} events/year)."
            )
        if rate_col:
            cumulative_rate += rate
            if cumulative_rate * elt_num_trials > MAX_ELT_EXPECTED_EVENTS:
                raise ValueError(
                    f"ELT expected simulated events ({cumulative_rate * elt_num_trials:,.0f}) exceeds the maximum allowed ({MAX_ELT_EXPECTED_EVENTS:,})."
                )
        sdi = _safe_float(row.get(sd_i_col), 0.0) if sd_i_col else 0.0
        sdc = _safe_float(row.get(sd_c_col), 0.0) if sd_c_col else 0.0
        mx = _safe_float(row.get(max_col), None) if max_col else None
        if not rp_col:
            if vendor_elt:
                rp = ""
            else:
                raise ValueError(
                    "The ELT has no region-peril column. Add region_peril_key such as US-FL-WS or US-HI-WS, "
                    "or declare the region and peril on the upload. Rows are not mapped to US-FL-WS by default."
                )
        else:
            rp = str(row.get(rp_col) or "").strip()
            if rp:
                require_known_region_peril(rp, row_label=f"ELT row {idx + 2}")
        if day_col:
            day = int(_safe_float(row.get(day_col), 0.0) or 0)
            if day and not 1 <= day <= 365:
                raise ValueError(f"ELT row {idx + 2}: day_of_year must be between 1 and 365")
        elif vendor_elt:
            # 0 means the event-info table must supply the day. Never default a vendor ELT to 240.
            day = 0
        else:
            day = 240
        rows.append(
            EltRowInput(
                event_id=ev_id,
                annual_rate=rate,
                mean_loss=mean,
                sd_indep=sdi or 0.0,
                sd_corr=sdc or 0.0,
                max_loss=mx,
                region_peril_key=rp,
                day_of_year=day if day else (0 if vendor_elt else 240),
            )
        )
    return rows


def _detect_parquet_modelling(
    raw_bytes: bytes,
) -> tuple[IntakeFileKind | None, DetectedYeltSpec | None, DetectedEltSpec | None]:
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(io.BytesIO(raw_bytes))
    names = list(pf.schema_arrow.names)
    col_map = {_norm_col(n): n for n in names}
    trial_col = _find_col(col_map, _TRIAL_COLS)
    event_col = _find_col(col_map, _EVENT_COLS)
    loss_col = _find_col(col_map, _LOSS_COLS)
    rate_col = _find_col(col_map, _RATE_COLS)
    mean_col = _find_col(col_map, _MEAN_COLS)
    sd_i_col = _find_col(col_map, _SD_INDEP_COLS)
    sd_c_col = _find_col(col_map, _SD_CORR_COLS)
    max_col = _find_col(col_map, _MAX_LOSS_COLS)
    day_col = _find_col(col_map, _DAY_COLS)
    rp_col = _find_col(col_map, _RP_COLS)
    vendor_elt = _header_is_vendor_elt(col_map) or (bool(event_col) and not trial_col and not rate_col)

    if event_col and not trial_col and (rate_col or mean_col or loss_col) and (rate_col or sd_i_col or sd_c_col or max_col or vendor_elt):
        table = pf.read()
        parsed = [
            {name: ("" if row.get(name) is None else str(row.get(name))) for name in names}
            for row in table.to_pylist()
        ]
        del table
        val_col = mean_col or loss_col
        if not val_col:
            raise ValueError("ELT requires EventID and Loss (or mean_loss).")
        rows = _parse_elt_rows(
            parsed,
            event_col=event_col,
            rate_col=rate_col,
            val_col=val_col,
            sd_i_col=sd_i_col,
            sd_c_col=sd_c_col,
            max_col=max_col,
            day_col=day_col,
            rp_col=rp_col,
            vendor_elt=vendor_elt or not rate_col,
        )
        if not rows:
            raise ValueError("The ELT has no usable event rows.")
        header_unit = unit_from_header(val_col)
        return (
            IntakeFileKind.ELT,
            None,
            DetectedEltSpec(
                rows=rows,
                currency=_rows_currency(names, parsed, val_col),
                num_trials=100_000,
                loss_unit=header_unit,
                vendor_elt=True,
                needs_rate_table=not rate_col,
            ),
        )
    if (trial_col or event_col) and loss_col:
        spec = _detect_parquet_yelt(raw_bytes)
        if trial_col:
            spec.trial_col = trial_col
        if event_col:
            spec.event_col = event_col
        spec.loss_col = loss_col
        spec.day_col = day_col
        spec.region_peril_col = rp_col
        return IntakeFileKind.YELT, spec, None
    if _looks_like_modelling_header(col_map):
        raise ValueError(
            "This Parquet file looks like an ELT, PLT, or YELT, but the required columns could not be read. "
            "An ELT needs EventID and Loss, plus Rate or a stored event-rate table. "
            "A failed ELT is not treated as a claims listing."
        )
    return None, None, None


def _detect_parquet_yelt(raw_bytes: bytes) -> DetectedYeltSpec:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(io.BytesIO(raw_bytes))
    names = list(pf.schema_arrow.names)
    col_map = {_norm_col(n): n for n in names}
    trial_col = _find_col(col_map, _TRIAL_COLS) or "trial_id"
    event_col = _find_col(col_map, _EVENT_COLS) or "event_id"
    loss_col = _find_col(col_map, _LOSS_COLS) or "loss_amount"
    day_col = _find_col(col_map, _DAY_COLS)
    rp_col = _find_col(col_map, _RP_COLS)

    max_trial = 0
    if trial_col in names:
        trial_idx = names.index(trial_col)
        stats_found = False
        for rg_i in range(pf.metadata.num_row_groups):
            col_meta = pf.metadata.row_group(rg_i).column(trial_idx)
            if col_meta.is_stats_set and col_meta.statistics is not None and col_meta.statistics.has_min_max:
                rg_max = col_meta.statistics.max
                if rg_max is not None:
                    stats_found = True
                    if int(rg_max) > max_trial:
                        max_trial = int(rg_max)
        if not stats_found and pf.metadata.num_rows > 0:
            tbl = pf.read(columns=[trial_col])
            col_max = pc.max(tbl[trial_col]).as_py()
            if col_max is not None:
                max_trial = int(col_max)
            del tbl
            pa.default_memory_pool().release_unused()

    default_rp = ""
    if rp_col and rp_col in names and pf.metadata.num_rows > 0:
        first_batch = next(pf.iter_batches(batch_size=1, columns=[rp_col]), None)
        if first_batch is not None and first_batch.num_rows > 0:
            rp_val = first_batch.column(0)[0].as_py()
            if rp_val:
                default_rp = str(rp_val).strip()
        pa.default_memory_pool().release_unused()

    if max_trial > MAX_YELT_TRIALS:
        raise ValueError(
            f"YELT Parquet trial_id ({max_trial:,}) exceeds the maximum allowed num_trials ({MAX_YELT_TRIALS:,})."
        )
    declared_trials = None
    count_col = _find_col(col_map, {"num_trials", "n_trials", "trial_count", "simulation_years", "n_years"})
    if count_col and count_col in names and pf.metadata.num_rows > 0:
        tbl = pf.read(columns=[count_col])
        values = {int(v) for v in tbl[count_col].to_pylist() if v is not None}
        del tbl
        pa.default_memory_pool().release_unused()
        if len(values) != 1:
            raise ValueError("Parquet num_trials column must contain one catalogue length.")
        declared_trials = values.pop()
    unit_col = _find_col(col_map, {"loss_unit", "loss_units"})
    declared_unit = unit_from_header(loss_col)
    if unit_col and unit_col in names and pf.metadata.num_rows > 0:
        tbl = pf.read(columns=[unit_col])
        units = {str(v) for v in tbl[unit_col].to_pylist() if v is not None}
        del tbl
        if len(units) != 1:
            raise ValueError("Parquet loss_unit column must contain one unit.")
        declared_unit = declared_unit or units.pop()
    return DetectedYeltSpec(
        trial_col=trial_col,
        event_col=event_col,
        loss_col=loss_col,
        day_col=day_col,
        region_peril_col=rp_col,
        default_region_peril=default_rp,
        num_trials=declared_trials,
        loss_unit=declared_unit,
    )


def _detect_csv_modelling(raw_bytes: bytes) -> tuple[IntakeFileKind | None, DetectedYeltSpec | None, DetectedEltSpec | None]:
    """Inspect CSV header in bounded memory; detect YELT or ELT before any LLM/text extraction."""
    sample = raw_bytes[:65_536].decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(sample))
    try:
        header = next(reader)
    except StopIteration:
        return None, None, None
    if not header or len(header) < 3:
        return None, None, None

    col_map = {_norm_col(h): h for h in header if h and h.strip()}
    trial_col = _find_col(col_map, _TRIAL_COLS)
    event_col = _find_col(col_map, _EVENT_COLS)
    loss_col = _find_col(col_map, _LOSS_COLS)
    rate_col = _find_col(col_map, _RATE_COLS)
    mean_col = _find_col(col_map, _MEAN_COLS)
    day_col = _find_col(col_map, _DAY_COLS)
    rp_col = _find_col(col_map, _RP_COLS)

    # YELT: has trial_id + event_id + loss column
    if trial_col and event_col and loss_col:
        if len(raw_bytes) > 5 * 1024 * 1024:
            return (
                IntakeFileKind.YELT,
                _detect_csv_modelling_header_only_yelt(raw_bytes, trial_col, event_col, loss_col, day_col, rp_col),
                None,
            )
        header_rows, rows = parse_csv_rows(raw_bytes)
        default_rp = ""
        if rp_col and rows[0].get(rp_col):
            default_rp = str(rows[0][rp_col]).strip()
        declared_trials = declared_trial_count_from_rows(rows, header_rows)
        declared_unit = declared_unit_from_rows(rows, header_rows) or unit_from_header(loss_col)
        return (
            IntakeFileKind.YELT,
            DetectedYeltSpec(
                trial_col=trial_col,
                event_col=event_col,
                loss_col=loss_col,
                day_col=day_col,
                region_peril_col=rp_col,
                default_region_peril=default_rp,
                num_trials=declared_trials,
                loss_unit=declared_unit,
            ),
            None,
        )

    sd_i_col = _find_col(col_map, _SD_INDEP_COLS)
    sd_c_col = _find_col(col_map, _SD_CORR_COLS)
    max_col = _find_col(col_map, _MAX_LOSS_COLS)
    vendor_elt = _header_is_vendor_elt(col_map) or (bool(event_col) and not trial_col and not rate_col and bool(loss_col or mean_col))

    # ELT: EventID + Loss/mean. Rate may be absent when an event-rate table will be paired.
    if event_col and not trial_col and (mean_col or loss_col) and (rate_col or vendor_elt or sd_i_col or sd_c_col or max_col):
        val_col = mean_col or loss_col
        assert val_col is not None
        header_rows, parsed_rows = parse_csv_rows(raw_bytes)
        rows = _parse_elt_rows(
            parsed_rows,
            event_col=event_col,
            rate_col=rate_col,
            val_col=val_col,
            sd_i_col=sd_i_col,
            sd_c_col=sd_c_col,
            max_col=max_col,
            day_col=day_col,
            rp_col=rp_col,
            vendor_elt=vendor_elt or not rate_col,
        )
        if rows:
            header_unit = unit_from_header(val_col)
            column_unit = declared_unit_from_rows(parsed_rows, header_rows)
            if header_unit and column_unit and header_unit != column_unit:
                raise ValueError(
                    f"Loss unit declarations disagree ({header_unit}, {column_unit}). "
                    "Use one unit on the column name and any loss_unit column."
                )
            elt_unit = column_unit or header_unit
            return (
                IntakeFileKind.ELT,
                None,
                DetectedEltSpec(
                    rows=rows,
                    currency=_rows_currency(header_rows, parsed_rows, val_col),
                    num_trials=100_000,
                    loss_unit=elt_unit,
                    vendor_elt=vendor_elt or not rate_col,
                    needs_rate_table=not rate_col,
                ),
            )
        raise ValueError("The ELT has no usable event rows.")

    # AIR YLT / RMS PLT: year or period + loss, EventID optional.
    if trial_col and loss_col and not event_col:
        header_rows, rows = parse_csv_rows(raw_bytes)
        declared_trials = declared_trial_count_from_rows(rows, header_rows)
        declared_unit = declared_unit_from_rows(rows, header_rows) or unit_from_header(loss_col)
        default_rp = ""
        if rp_col and rows and rows[0].get(rp_col):
            default_rp = str(rows[0][rp_col]).strip()
        return (
            IntakeFileKind.YELT,
            DetectedYeltSpec(
                trial_col=trial_col,
                event_col="",
                loss_col=loss_col,
                day_col=day_col,
                region_peril_col=rp_col,
                default_region_peril=default_rp,
                num_trials=declared_trials,
                loss_unit=declared_unit,
            ),
            None,
        )

    if _looks_like_modelling_header(col_map):
        raise ValueError(
            "This file looks like an ELT, PLT, or YELT, but the required columns could not be read. "
            "An ELT needs EventID and Loss, plus Rate or a stored event-rate table. "
            "A failed ELT is not treated as a claims listing."
        )

    return None, None, None


def _safe_float(val: Any, default: float | None = 0.0) -> float | None:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    if not s:
        return default
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*([mMbBkK%])?$", s)
    if not m:
        return default
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit == "b":
        return num * 1000.0
    if unit == "k":
        return num / 1000.0
    return num


def _to_millions(raw: Any) -> float | None:
    """Parse a submission amount into $M, on the same scale as the claims extractor.

    A bare number is dollars. Millions, billions, or thousands apply only when the
    cell says so (20m, 1.5bn, 250k).
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if v != v:
            return None
        return round(v / 1_000_000.0, 4)
    s = str(raw).strip().replace(",", "")
    if not s:
        return None
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(m|mm|mn|million|b|bn|billion|k)?", s, re.I)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in ("b", "bn", "billion"):
        return round(num * 1000.0, 4)
    if unit == "k":
        return round(num / 1000.0, 4)
    if unit in ("m", "mm", "mn", "million"):
        return round(num, 4)
    return round(num / 1_000_000.0, 4)


def _to_fraction(raw: Any, default: float | None = None, *, header_is_pct: bool = False) -> float | None:
    if raw is None:
        return default
    if isinstance(raw, (int, float)):
        v = float(raw)
        # When the column header explicitly denotes percentage points (e.g. `ROL (%)`, `line_pct`),
        # divide every value by 100 so `1` (`1%`) and `0.5` (`0.5%`) don't jump 100x (`H-14.4`).
        if header_is_pct or v > 1.0:
            return round(v / 100.0, 4)
        return round(v, 4)
    s = str(raw).strip()
    if not s:
        return default
    has_pct = "%" in s
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return default
    v = float(m.group(1))
    if has_pct or header_is_pct or v > 1.0:
        return round(v / 100.0, 4)
    return round(v, 4)


def _parse_date_str(text: str) -> str | None:
    s = text.strip()
    m = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\s+(20\d{2})\b", s)
    if m:
        d, mon_s, y = int(m.group(1)), m.group(2).lower(), int(m.group(3))
        mo = _MONTH_MAP.get(mon_s)
        if mo and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.search(r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(20\d{2})\b", s)
    if m:
        mon_s, d, y = m.group(1).lower(), int(m.group(2)), int(m.group(3))
        mo = _MONTH_MAP.get(mon_s)
        if mo and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        mo, d = (a, b) if a <= 12 else (b, a)
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def _renewal_period_from_date(iso_date: str | None) -> tuple[int, str]:
    if not iso_date:
        return 2027, "J27"
    try:
        dt = date.fromisoformat(iso_date)
    except ValueError:
        return 2027, "J27"
    yr = dt.year
    yy = yr % 100
    if dt.month <= 2:
        code = f"J{yy:02d}"
    elif dt.month <= 5:
        code = f"A{yy:02d}"
    elif dt.month <= 8:
        code = f"U{yy:02d}"
    else:
        code = f"O{yy:02d}"
    return yr, code


def _extract_region_perils(text: str) -> tuple[list[str], list[str]]:
    found: list[str] = []
    for pat, rp in _REGION_PERIL_PATTERNS:
        if pat.search(text) and rp not in found:
            found.append(rp)
    # Also catch any explicit canonical region-peril token directly
    for rp in _CANONICAL_RP_SET:
        if re.search(rf"\b{re.escape(rp)}\b", text, re.I) and rp not in found:
            found.append(rp)
    perils: list[str] = []
    for rp in found:
        p = rp.rsplit("-", 1)[-1]
        if p not in perils:
            perils.append(p)
    return found, perils


def _extract_layers_from_text(text: str) -> list[IntakeLayerDraft]:
    layers: list[IntakeLayerDraft] = []
    # Match lines containing "<limit>M xs <attachment>M" or "<limit>m excess of <attachment>m"
    line_pat = re.compile(
        r"(?:(?P<code>(?:L\d+|Layer\s*\d+))[:\s\-|]+)?"
        r"\$?(?P<limit>\d+(?:\.\d+)?)\s*(?:m|mm|mn|million)\s*"
        r"(?:xs|x/s|excess(?:\s+of)?)\s*"
        r"\$?(?P<att>\d+(?:\.\d+)?)\s*(?:m|mm|mn|million)",
        re.I,
    )
    for raw_line in text.splitlines():
        # One space at most between words and no endless numbers, so a broken or hostile slip
        # cannot slow the searches down.
        raw_line = re.sub(r"(\.\d{9})\d+", r"\1", re.sub(r"\s+", " ", raw_line))
        raw_line = re.sub(r"\d{16,}", " ", raw_line)
        m = line_pat.search(raw_line)
        if not m:
            continue
        limit = float(m.group("limit"))
        att = float(m.group("att"))
        if limit <= 0:
            continue
        idx = len(layers) + 1
        raw_code = (m.group("code") or "").strip()
        code = re.sub(r"(?i)^layer\s*", "L", raw_code) if raw_code else f"L{idx}"
        code = code.upper()

        prem_m = re.search(r"(?:prem(?:ium)?|deposit)\s*[:=@]?\s*\$?(\d+(?:\.\d+)?)\s*(?:m|mm|mn|million)?", raw_line, re.I)
        # Match both `ROL` and `Rate on Line` so `Rate on Line: 12.5%` is never misread as signed line (`H-14.1`).
        rol_m = re.search(
            r"(?:\b(?:rol|rate on line)\s*[:=@]?\s*(\d+(?:\.\d+)?)\s*%|(\d+(?:\.\d+)?)\s*%\s*(?:rol|rate on line)\b)",
            raw_line,
            re.I,
        )
        lines_text = raw_line
        if rol_m:
            lines_text = lines_text.replace(rol_m.group(0), " ")
        # Strip non-participation phrases (`Placement Share`, `Quota Share`, `decline`, `baseline`, `guideline`) (`H-14.2`).
        lines_text = re.sub(
            r"\b(?:placement|quota|cession)\s+share\b", " ", lines_text, flags=re.I
        )
        pct = r" ?[:=@]? ?(\d{1,6}(?:\.\d{1,9})?) ?%"
        prefix_pct = r"(\d{1,6}(?:\.\d{1,9})?) ?% ?"
        est_m = re.search(
            r"\b(?:est\.?|estimated|expected) ?(?:signed(?: ?line| ?share)?|line|share)" + pct, lines_text, re.I
        ) or re.search(
            prefix_pct + r"(?:est\.?|estimated|expected) ?(?:signed(?: ?line| ?share)?|line|share)\b", lines_text, re.I
        )
        if est_m:
            lines_text = lines_text.replace(est_m.group(0), " ")
        writ_m = re.search(r"\b(?:under)?written ?(?:line|share)" + pct, lines_text, re.I) or re.search(
            prefix_pct + r"(?:under)?written ?(?:line|share)\b", lines_text, re.I
        )
        if writ_m:
            lines_text = lines_text.replace(writ_m.group(0), " ")
        # Exclude negated words like "unwritten line: 20%" from matching bare "line" as signed line (H-14.2).
        lines_text = re.sub(r"\bun(?:written|signed|placed)\s+(?:line|share)\b" + pct, " ", lines_text, flags=re.I)
        sign_m = re.search(r"\b(?:signed ?(?:line|share)|line|share)" + pct, lines_text, re.I) or re.search(
            prefix_pct + r"signed ?(?:line|share)\b", lines_text, re.I
        )
        agg_m = re.search(r"\b(?:agg|aggregate)\b", raw_line, re.I)

        rol: float | None = None
        if rol_m:
            raw_rol = float(rol_m.group(1) or rol_m.group(2))
            rol = round(raw_rol / 100.0, 4) if raw_rol > 1.0 else round(raw_rol, 4)
        prem = float(prem_m.group(1)) if prem_m else 0.0
        if prem == 0.0 and rol is not None:
            prem = round(limit * rol, 4)
        elif rol is None and prem > 0.0 and limit > 0:
            rol = round(prem / limit, 4)
        # No line, or only a written or estimated one, is not a signed line.
        written, estimated, signed = (
            round(min(1.0, float(m_.group(1)) / 100.0), 4) if m_ else None for m_ in (writ_m, est_m, sign_m)
        )
        if written is None:
            written = 1.0 if signed is None else signed

        layers.append(
            IntakeLayerDraft(
                layer_code=code,
                name=f"Layer {idx} ({limit:g}M xs {att:g}M)",
                layer_type="AGG_XL" if agg_m else "OCC_XL",
                limit=round(limit, 4),
                attachment=round(att, 4),
                deposit_premium=round(prem, 4),
                rol=rol,
                written_line=written,
                estimated_signed_line=estimated,
                signed_line=signed,
                confidence=0.88 if (prem > 0 or rol is not None) else 0.72,
            )
        )
    return layers


def _extract_loss_history_from_text(text: str, default_currency: str = "USD") -> list[IntakeLossHistoryRow]:
    rows: list[IntakeLossHistoryRow] = []
    # Pattern: "2022 Hurricane Ian: $85M" or "2017 - Hurricane Irma - $62.5M"
    pat = re.compile(
        r"\b(?P<year>19\d{2}|20\d{2})\b[\s\-:|]+"
        r"(?P<event>[A-Za-z][A-Za-z0-9\s/()&'.-]{2,60}?)[\s\-:|]+"
        r"\$?(?P<loss>\d+(?:\.\d+)?)\s*(?:m|mm|mn|million)\b",
        re.I,
    )
    seen: set[tuple[int, str]] = set()
    for line in text.splitlines():
        if re.search(r"\b(?:xs|x/s|excess|inception|expiry|limit|attachment)\b", line, re.I):
            continue
        m = pat.search(line)
        if not m:
            continue
        yr = int(m.group("year"))
        ev = m.group("event").strip(" -:|")
        loss = float(m.group("loss"))
        key = (yr, ev.lower())
        if key in seen or loss <= 0:
            continue
        seen.add(key)
        rps, _ = _extract_region_perils(line)
        rows.append(
            IntakeLossHistoryRow(
                year=yr,
                occurrence_date=f"{yr}-09-01",
                event_name=ev,
                ground_up_loss_m=round(loss, 4),
                currency=default_currency,
                region_peril_key=rps[0] if rps else None,
            )
        )
    return rows


def _extract_from_text_blob(
    text: str,
    *,
    filename: str,
    hint_subject: str = "",
    preset_kv: dict[str, str] | None = None,
    preset_layers: list[IntakeLayerDraft] | None = None,
    preset_losses: list[IntakeLossHistoryRow] | None = None,
    preset_exposures: list[YearlyExposureFactor] | None = None,
) -> tuple[IntakeExtractedData, float]:
    kv = {k.lower(): v for k, v in (preset_kv or {}).items()}
    combined = f"{hint_subject}\n{text}" if hint_subject else text
    field_conf: dict[str, float] = {}
    warnings: list[str] = []

    # Cedent
    cedent = kv.get("cedent") or kv.get("reinsured") or kv.get("insured") or ""
    if not cedent:
        m = re.search(r"(?:cedent|reinsured|insured|company)\s*[:\-]\s*([^\n;|]+)", combined, re.I)
        if m:
            cedent = m.group(1).strip()
    if cedent:
        field_conf["cedentName"] = 0.92
    else:
        stem = Path(filename).stem.replace("_", " ").replace("-", " ").strip()
        cedent = stem.split()[0].title() + " Reinsured" if stem else "Unnamed Cedent (Draft)"
        field_conf["cedentName"] = 0.35
        warnings.append("Cedent name was not explicitly labelled; please verify before confirming.")

    # Programme Name
    prog_name = kv.get("programme") or kv.get("program") or kv.get("treaty") or kv.get("programme name") or ""
    if not prog_name:
        m = re.search(r"(?:programme|program|treaty|placement|slip)\s*(?:name)?\s*[:\-]\s*([^\n;|]+)", combined, re.I)
        if m:
            prog_name = m.group(1).strip()
    if prog_name:
        field_conf["programmeName"] = 0.90
    else:
        clean_subj = re.sub(r"^(?:re|fwd|fw)\s*:\s*", "", hint_subject.strip(), flags=re.I)
        prog_name = clean_subj or f"{Path(filename).stem.replace('_', ' ').replace('-', ' ').strip()} Draft"
        field_conf["programmeName"] = 0.48

    # Broker
    broker = kv.get("broker") or kv.get("intermediary") or ""
    if not broker:
        m = re.search(r"(?:broker|intermediary)\s*[:\-]\s*([^\n;|]+)", combined, re.I)
        if m:
            broker = m.group(1).strip()
    broker = broker or "Direct"

    # Currency
    currency = (kv.get("currency") or "").strip().upper()
    if currency not in {"USD", "EUR", "GBP", "JPY", "CAD", "AUD"}:
        m = re.search(r"(?:currency|ccy)\s*[:\-]\s*(USD|EUR|GBP|JPY|CAD|AUD)\b", combined, re.I)
        currency = m.group(1).upper() if m else "USD"

    # Inception & Expiry
    inc_raw = kv.get("inception") or kv.get("inception date") or kv.get("effective") or kv.get("effective date") or ""
    inception_date = _parse_date_str(inc_raw) if inc_raw else None
    if not inception_date:
        m = re.search(r"(?:inception|effective|commencement|period)\s*(?:date)?\s*[:\-]?\s*([^\n;]{4,40})", combined, re.I)
        if m:
            inception_date = _parse_date_str(m.group(1))
    exp_raw = kv.get("expiry") or kv.get("expiry date") or kv.get("expiration") or ""
    expiry_date = _parse_date_str(exp_raw) if exp_raw else None
    if not expiry_date:
        m = re.search(r"(?:expiry|expiration|to)\s*(?:date)?\s*[:\-]?\s*([^\n;]{4,40})", combined, re.I)
        if m:
            expiry_date = _parse_date_str(m.group(1))

    if inception_date:
        treaty_year, renewal_period = _renewal_period_from_date(inception_date)
        field_conf["inceptionDate"] = 0.90
        if not expiry_date:
            try:
                dt = date.fromisoformat(inception_date)
                expiry_date = f"{dt.year}-12-31" if dt.month == 1 and dt.day == 1 else f"{dt.year + 1}-{dt.month:02d}-{dt.day:02d}"
            except ValueError:
                expiry_date = f"{treaty_year}-12-31"
    else:
        treaty_year, renewal_period = 2027, "J27"
        inception_date = "2027-01-01"
        expiry_date = "2027-12-31"
        field_conf["inceptionDate"] = 0.40
        warnings.append("Inception date not detected; defaulted to 2027-01-01.")

    # Region & Peril
    rps, perils = _extract_region_perils(combined)
    if rps:
        field_conf["regionPerils"] = 0.88
    else:
        rps = ["US-FL-WS"]
        perils = ["WS"]
        field_conf["regionPerils"] = 0.35
        warnings.append("Region/peril not explicitly detected; defaulted to US-FL-WS.")

    # Layers
    layers = list(preset_layers or [])
    if not layers:
        layers = _extract_layers_from_text(combined)
    if layers:
        field_conf["layers"] = round(sum(l.confidence for l in layers) / len(layers), 2)
    else:
        field_conf["layers"] = 0.30
        warnings.append("No layer schedule detected; review and add layers before confirming.")

    # Loss history
    loss_history = list(preset_losses or [])
    if not loss_history:
        loss_history = _extract_loss_history_from_text(combined, default_currency=currency)
    field_conf["lossHistory"] = 0.85 if loss_history else 0.50

    # Yearly exposure history (Policy Count, Premium, TIV)
    exposure_history = list(preset_exposures or [])
    if not exposure_history:
        exposure_history = _extract_exposure_from_text_lines(text, filename=filename, default_currency=currency)

    weights = {
        "cedentName": 0.25,
        "programmeName": 0.15,
        "inceptionDate": 0.15,
        "regionPerils": 0.15,
        "layers": 0.25,
        "lossHistory": 0.05,
    }
    overall = round(sum(field_conf.get(k, 0.5) * w for k, w in weights.items()), 2)

    extracted = IntakeExtractedData(
        cedent_name=cedent,
        programme_name=prog_name,
        broker=broker,
        inception_date=inception_date,
        expiry_date=expiry_date,
        treaty_year=treaty_year,
        renewal_period=renewal_period,
        currency=currency,
        region_perils=rps,
        perils=perils,
        layers=layers,
        loss_history=loss_history,
        exposure_history=exposure_history,
        field_confidence=field_conf,
        warnings=warnings,
        raw_excerpt=text[:400].strip(),
    )
    return extracted, overall


# A page this short, or with this little lettering, is a picture. Screenshot
# submissions paint the form inside an image and have no text layer.
_THIN_TEXT_CHARS = 40
_THIN_TEXT_ALNUM = 20
# One picture per call. A slow or failed page does not take its neighbour with it.
# Several of those calls run at once; the combined text stays in page order.
_IMAGE_BATCH = 1
_VISION_WORKERS = 4
# A longer screenshot file is reported as partial instead of being cut off quietly.
# Picture and mixed pages past the first 10 are still read, one bitmap at a time.
_MAX_PICTURE_PAGES = 80
# A downscaled JPEG over this size is named unread. Smaller originals are still shrunk.
_SEND_IMAGE_BYTES = 1_500_000
# Dense PCS tables stay legible. One bitmap is decoded, shrunk, and released.
_DOWNSCALE_MAX_SIDE = 1700
_JPEG_QUALITY = 85
# A header or footer is not a loss table. An embedded picture this large is vision-read.
_SUBSTANTIAL_IMAGE_SIDE = 400
_SUBSTANTIAL_IMAGE_BYTES = 20_000
# One decoded bitmap stays under this. 16 megapixels of RGB is about 48 MB.
_DECODE_MAX_PIXELS = 16_000_000
_PROVIDER_TEXT_CHARS = 8_000
PICTURES_UNREAD_NO_KEY = (
    "The file is stored and the pictures were not read because no AI key is configured."
)
PICTURES_UNREAD = "The file is stored and the pictures were not read."
FIELDS_UNREAD_NO_KEY = (
    "The file is stored and the unread fields were not filled because no AI key is configured."
)
FIELDS_UNREAD = "The file is stored and the unread fields were not filled."
_READING_NOTE = "Filled from the saved AI reading. Confirm the figures before accepting."
_STRUCTURED_SYSTEM = (
    "You are reading a reinsurance submission. "
    "Use only wording that is visible in the text or the attached pictures. "
    "Return JSON with keys answer, cedentName, programmeName, broker, inceptionDate, currency, "
    "regionPerils, layers, and lossHistory. "
    "answer is a verbatim Markdown transcription of every visible line and every table. "
    "Transcribe every row. Never summarize a table and never drop a row to shorten the answer. "
    "Historical loss, claims, and PCS event lists must be Markdown tables with their columns, "
    "including PCS, event history, ultimate loss, net loss, ultimate net incurred, trended loss, "
    "as-if loss, as if loss, event name, event date, year, state, peril, paid, incurred, and reserve. "
    "Also transcribe exposure, premium, and policy-count tables in full. "
    "layers is a list of objects with layerCode, limit, attachment, and depositPremium, in millions. "
    "lossHistory is a list of objects with year, eventName, and groundUpLossM, one object per event row. "
    "Leave a key empty when that value is not visible. Do not invent a figure, a date, or a name."
)
_EDITABLE_FIELDS = (
    "cedent_name",
    "programme_name",
    "broker",
    "inception_date",
    "region_perils",
    "layers",
    "loss_history",
    "raw_excerpt",
)


def picture_excerpt_is_unread(text: str) -> bool:
    return "the pictures were not read" in (text or "").lower()


def _text_is_thin(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < _THIN_TEXT_CHARS:
        return True
    alnum = sum(1 for ch in stripped if ch.isalnum())
    return alnum < _THIN_TEXT_ALNUM


def _page_has_substantial_image(page: Any) -> bool:
    """True when the page embeds a picture large enough to be a table, not a logo."""
    try:
        images = list(page.images)
    except Exception:
        return False
    try:
        for image_file in images:
            width = int(getattr(image_file, "width", 0) or 0)
            height = int(getattr(image_file, "height", 0) or 0)
            data = getattr(image_file, "data", None)
            size = len(data) if isinstance(data, (bytes, bytearray)) else 0
            del data
            if (
                width >= _SUBSTANTIAL_IMAGE_SIDE
                or height >= _SUBSTANTIAL_IMAGE_SIDE
                or size >= _SUBSTANTIAL_IMAGE_BYTES
            ):
                return True
    finally:
        del images
    return False


def _page_needs_vision(page: Any, text: str) -> bool:
    """Picture pages and mixed slides (a text header plus a raster table) are vision-read."""
    if _text_is_thin(text):
        return True
    return _page_has_substantial_image(page)


def _image_kind(blob: bytes) -> str | None:
    if blob[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    if blob[:2] == b"BM":
        return "bmp"
    if blob[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if len(blob) >= 12 and blob[4:8] == b"ftyp":
        brand = blob[8:12]
        if brand in {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}:
            return "heic"
        if brand in {b"avif", b"avis"}:
            return "avif"
    return None


def _pages_phrase(pages: list[int]) -> str:
    ordered = sorted(set(pages))
    if not ordered:
        return ""
    ranges: list[tuple[int, int]] = []
    start = prev = ordered[0]
    for number in ordered[1:]:
        if number == prev + 1:
            prev = number
            continue
        ranges.append((start, prev))
        start = prev = number
    ranges.append((start, prev))
    parts = [str(begin) if begin == end else f"{begin}-{end}" for begin, end in ranges]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _page_warning(pages: list[int], because: str) -> str:
    """Name the pages that were not read, and why."""
    unique = sorted(set(pages))
    if len(unique) == 1:
        return f"Page {unique[0]} was not read because {because}."
    return f"Pages {_pages_phrase(unique)} were not read because {because}."


_PAGE_NOT_READ_RE = re.compile(
    r"\bPages?\s+([0-9][0-9,\sand\-]*?)\s+(?:was|were)\s+not\s+read\b",
    re.IGNORECASE,
)
_PAGE_CAP_NOTE_RE = re.compile(r"Only the first \d+ pages are sent", re.IGNORECASE)


def failed_picture_pages(*texts: str) -> list[int]:
    """Page numbers named as unread. The cap note is not a retry list."""
    found: list[int] = []
    seen: set[int] = set()
    for text in texts:
        for line in (text or "").splitlines():
            if _PAGE_CAP_NOTE_RE.search(line):
                continue
            match = _PAGE_NOT_READ_RE.search(line)
            if match is None:
                continue
            for part in re.split(r"\s*(?:,|and)\s*", match.group(1)):
                token = part.strip()
                if not token:
                    continue
                bounds = token.split("-", 1)
                if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                    start, end = int(bounds[0]), int(bounds[1])
                    if end < start:
                        start, end = end, start
                    numbers = range(start, end + 1)
                elif token.isdigit():
                    numbers = (int(token),)
                else:
                    continue
                for number in numbers:
                    if number < 1 or number > _MAX_PICTURE_PAGES or number in seen:
                        continue
                    seen.add(number)
                    found.append(number)
    return found


def excerpt_without_page_gaps(text: str) -> str:
    """Stored reading with unread-page notes and the unread-picture sentence removed."""
    kept: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _PAGE_NOT_READ_RE.search(stripped) or _PAGE_CAP_NOTE_RE.search(stripped):
            continue
        lowered = stripped.lower()
        if lowered.startswith("the file is stored") or lowered.startswith("the picture was not read"):
            continue
        kept.append(stripped)
    return "\n".join(kept).strip()


def page_gap_lines(text: str) -> list[str]:
    """Lines that name pages the provider did not read."""
    lines: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped and _PAGE_NOT_READ_RE.search(stripped) and not _PAGE_CAP_NOTE_RE.search(stripped):
            lines.append(stripped)
    return lines


def _downscale_image(blob: bytes) -> tuple[str, bytes] | str:
    """Shrink one picture to a JPEG the provider can take. The bitmap is not kept.

    Returns ``(mime, bytes)`` or a reason token: ``too-large``, ``decode``, or ``tiny``.
    Any picture whose header already exceeds the pixel cap, including a JPEG, is
    refused before it is decoded. A JPEG under the cap is drafted down first.
    """
    try:
        from PIL import Image
    except ImportError:
        logger.warning("Pillow is not installed; a large picture cannot be downscaled")
        return "decode"
    previous_limit = Image.MAX_IMAGE_PIXELS
    # Open reads the header. The pixel cap below decides whether the bitmap is decoded.
    Image.MAX_IMAGE_PIXELS = None
    image = None
    converted = None
    try:
        image = Image.open(io.BytesIO(blob))
        width, height = image.size
        if width <= 0 or height <= 0:
            return "decode"
        if width * height > _DECODE_MAX_PIXELS:
            return "too-large"
        if image.format == "JPEG":
            image.draft("RGB", (_DOWNSCALE_MAX_SIDE, _DOWNSCALE_MAX_SIDE))
        image.load()
        if image.width * image.height > _DECODE_MAX_PIXELS:
            return "too-large"
        image.thumbnail((_DOWNSCALE_MAX_SIDE, _DOWNSCALE_MAX_SIDE))
        converted = image if image.mode == "RGB" else image.convert("RGB")
        data = b""
        # 85 keeps small table digits readable. Lower qualities are only for a JPEG
        # that is still over the send cap after the shrink.
        for quality in (_JPEG_QUALITY, 75, 60, 45, 30):
            out = io.BytesIO()
            converted.save(out, format="JPEG", quality=quality)
            data = out.getvalue()
            out.close()
            if len(data) <= _SEND_IMAGE_BYTES:
                break
        if len(data) > _SEND_IMAGE_BYTES:
            return "too-large"
        return "image/jpeg", data
    except Exception as exc:
        if exc.__class__.__name__ == "DecompressionBombError":
            return "too-large"
        logger.warning("Could not downscale a submission picture: %s", type(exc).__name__)
        return "decode"
    finally:
        if converted is not None and converted is not image:
            converted.close()
        if image is not None:
            image.close()
        Image.MAX_IMAGE_PIXELS = previous_limit


_PICTURE_REASON = {
    "tiny": "the picture was too small to use",
    "format": "the picture format is not supported",
    "too-large": "the picture is too large to decode within the memory limit",
    "decode": "the picture could not be decoded",
}


def _prepare_image(blob: bytes) -> tuple[str, bytes] | str:
    """Return a JPEG the provider can take, or a reason token when it cannot.

    Every picture is downscaled to a longest side of 1700px, including one that is
    already under the send cap. The decoded bitmap is released before return.
    """
    if len(blob) < 800:
        return "tiny"
    kind = _image_kind(blob)
    if kind is None:
        return "format"
    return _downscale_image(blob)


def _prepare_standalone_picture(blob: bytes) -> tuple[str, bytes] | str:
    """Prepare one uploaded picture. A format Pillow can open still goes through the downscale path."""
    prepared = _prepare_image(blob)
    if prepared != "format":
        return prepared
    return _downscale_image(blob)


def _pictures_from_page(page: Any, page_number: int) -> tuple[list[tuple[int, str, bytes]], dict[str, list[int]]]:
    """Downscale this page's pictures. The embedded bytes are not retained."""
    try:
        images = list(page.images)
    except Exception as exc:
        logger.warning("Could not list PDF page images: %s", type(exc).__name__)
        if exc.__class__.__name__ == "DecompressionBombError":
            return [], {"the picture is too large to decode within the memory limit": [page_number]}
        return [], {"the picture could not be decoded": [page_number]}
    kept: list[tuple[int, str, bytes]] = []
    reasons: dict[str, list[int]] = {}
    reason_for = {
        "tiny": "the picture was too small to use",
        "format": "the picture format is not supported",
        "too-large": "the picture is too large to decode within the memory limit",
        "decode": "the picture could not be decoded",
    }
    for image_file in images:
        data = getattr(image_file, "data", None)
        blob = bytes(data) if isinstance(data, (bytes, bytearray)) else b""
        prepared = _prepare_image(blob)
        del blob
        if isinstance(prepared, tuple):
            mime, small = prepared
            kept.append((page_number, mime, small))
            continue
        reasons.setdefault(reason_for.get(prepared, reason_for["decode"]), []).append(page_number)
    if kept:
        return kept, {}
    return [], reasons


def _provider_ready() -> bool:
    """True when the platform AI settings will call a provider, including an environment key."""
    from app.services.llm_router import resolve_active_provider

    provider, _model, key, _url = resolve_active_provider()
    return provider != "DATA_SYNTHESIS" and bool(str(key or "").strip())


def _confidence(extracted: IntakeExtractedData, key: str) -> float:
    try:
        return float(extracted.field_confidence.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_placeholder(extracted: IntakeExtractedData, key: str) -> bool:
    return _confidence(extracted, key) < 0.6


def provider_read_needed(extracted: IntakeExtractedData, source_text: str, images: list[tuple[str, bytes]]) -> bool:
    """True when a visible field is still a placeholder and the file has something to read."""
    if images:
        return True
    if sum(1 for ch in source_text if ch.isalnum()) < _THIN_TEXT_ALNUM:
        return False
    if any(_is_placeholder(extracted, key) for key in ("cedentName", "programmeName", "inceptionDate", "regionPerils")):
        return True
    if not extracted.layers and re.search(r"\b(?:limit|xs|excess|attachment)\b", source_text, re.I):
        return True
    if not extracted.loss_history and re.search(r"\b(?:19|20)\d{2}\b", source_text) and re.search(
        r"\b(?:loss|hurricane|claim)\b", source_text, re.I
    ):
        return True
    return False


def extraction_needs_reread(extracted: IntakeExtractedData, file_type: str) -> bool:
    """A pending submission whose visible fields were never read. Modelling files are left alone."""
    if file_type in {"YELT", "ELT"}:
        return False
    if file_type not in {"PDF", "EXCEL", "TEXT", "IMAGE"}:
        return False
    if picture_excerpt_is_unread(extracted.raw_excerpt) or not (extracted.raw_excerpt or "").strip():
        return True
    if any("the ai call failed" in warning.lower() for warning in extracted.warnings):
        return True
    return _confidence(extracted, "cedentName") < 0.6 and not extracted.layers


def preserve_edited_fields(saved: IntakeExtractedData, fresh: IntakeExtractedData) -> IntakeExtractedData:
    """Keep reviewer edits. A new reading may fill only the fields they did not save."""
    for name in saved.edited_fields:
        if hasattr(fresh, name):
            setattr(fresh, name, getattr(saved, name))
    fresh.edited_fields = list(saved.edited_fields)
    return fresh


def _failure_because(reason: str) -> str:
    """The 'because' clause for a page that the provider did not read."""
    text = " ".join((reason or "").split())
    if not text or text.lower() == "the ai call failed":
        return "the AI call failed"
    if text.lower().startswith("the ai call failed"):
        return "the AI call failed" + text[len("the AI call failed") :]
    return f"the AI call failed: {text}"


def _call_provider(
    source_text: str,
    images: list[tuple[str, bytes]],
    pages: list[int] | None = None,
) -> tuple[str, dict[str, Any] | None, str]:
    """One chat call. Returns (ok|no-key|failed, parsed JSON, sanitized reason).

    Does not invent a payload. The reason is empty on success and never contains an API key.
    """
    from app.services.llm_router import complete_json_agnostic, consume_provider_error

    if not _provider_ready():
        return "no-key", None, ""
    snippet = (source_text or "").strip()[:_PROVIDER_TEXT_CHARS]
    payload: dict[str, Any] = {
        "task": "Read the submission text and any attached pictures. Copy only visible values.",
        "text": snippet,
    }
    if pages:
        payload["pages"] = pages
    parsed, provider, _model = complete_json_agnostic(
        system_prompt=_STRUCTURED_SYSTEM,
        user_payload=payload,
        images=images or None,
    )
    reason = consume_provider_error()
    if provider == "DATA_SYNTHESIS" or not isinstance(parsed, dict):
        return "failed", None, reason or "the AI call failed"
    return "ok", parsed, ""


def _append_warning(extracted: IntakeExtractedData, warning: str) -> None:
    if warning and warning not in extracted.warnings:
        extracted.warnings.append(warning)


def _number_in_source(value: float, source: str) -> bool:
    token = f"{value:g}"
    if not token:
        return False
    return re.search(rf"(?<!\d){re.escape(token)}(?!\d)", source) is not None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
        if not match:
            return None
        number = float(match.group(0))
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _name_in_source(name: str, source: str) -> bool:
    cleaned = " ".join(str(name or "").split())
    return len(cleaned) >= 3 and cleaned.lower() in source.lower()


def _date_in_source(iso_date: str, source: str) -> bool:
    if iso_date and iso_date in source:
        return True
    try:
        parsed = date.fromisoformat(iso_date)
    except ValueError:
        return False
    if str(parsed.year) not in source:
        return False
    month = parsed.strftime("%B").lower()
    return month in source.lower() or f"{parsed.month:02d}" in source or str(parsed.day) in source


def _recompute_confidence(extracted: IntakeExtractedData) -> float:
    weights = {
        "cedentName": 0.25,
        "programmeName": 0.15,
        "inceptionDate": 0.15,
        "regionPerils": 0.15,
        "layers": 0.25,
        "lossHistory": 0.05,
    }
    return round(sum(_confidence(extracted, key) * weight for key, weight in weights.items()), 2)


def _apply_provider_fields(
    extracted: IntakeExtractedData,
    reading: dict[str, Any],
    source: str,
    *,
    from_pictures: bool,
) -> bool:
    """Copy provider fields that are still placeholders and that the file supports.

    A picture has no text layer, so a value may come from the model's transcription.
    A text or spreadsheet value has to appear in the file itself. A figure that
    appears only in the model's reply, and not in the file or a picture reading
    we asked for, is dropped.
    """
    changed = False
    answer = str(reading.get("answer") or "").strip()
    visible = f"{source}\n{answer}".strip() if from_pictures else source
    if answer:
        reread, _reread_confidence = _extract_from_text_blob(answer, filename="reading.txt")
        if _is_placeholder(extracted, "cedentName") and not _is_placeholder(reread, "cedentName"):
            if _name_in_source(reread.cedent_name, visible):
                extracted.cedent_name = reread.cedent_name
                extracted.field_confidence["cedentName"] = reread.field_confidence.get("cedentName", 0.8)
                changed = True
        if _is_placeholder(extracted, "programmeName") and not _is_placeholder(reread, "programmeName"):
            if _name_in_source(reread.programme_name, visible):
                extracted.programme_name = reread.programme_name
                extracted.field_confidence["programmeName"] = 0.8
                changed = True
        if _is_placeholder(extracted, "inceptionDate") and not _is_placeholder(reread, "inceptionDate"):
            if reread.inception_date and _date_in_source(reread.inception_date, visible):
                extracted.inception_date = reread.inception_date
                extracted.treaty_year = reread.treaty_year
                extracted.renewal_period = reread.renewal_period
                extracted.field_confidence["inceptionDate"] = 0.8
                changed = True
        if _is_placeholder(extracted, "regionPerils") and not _is_placeholder(reread, "regionPerils"):
            extracted.region_perils = list(reread.region_perils)
            extracted.perils = list(reread.perils)
            extracted.field_confidence["regionPerils"] = 0.8
            changed = True
        if not extracted.layers and reread.layers:
            kept = [
                layer
                for layer in reread.layers
                if _number_in_source(layer.limit, visible) and _number_in_source(layer.attachment, visible)
            ]
            if kept:
                extracted.layers = kept
                extracted.field_confidence["layers"] = reread.field_confidence.get("layers", 0.75)
                changed = True
        if not extracted.loss_history and reread.loss_history:
            kept_losses = [
                row
                for row in reread.loss_history
                if row.year is not None
                and _number_in_source(float(row.year), visible)
                and _number_in_source(row.ground_up_loss_m, visible)
                and _name_in_source(row.event_name, visible)
            ]
            if kept_losses:
                extracted.loss_history = kept_losses
                extracted.field_confidence["lossHistory"] = 0.8
                changed = True

    if _is_placeholder(extracted, "cedentName"):
        name = str(reading.get("cedentName") or reading.get("cedent_name") or "").strip()
        if _name_in_source(name, visible):
            extracted.cedent_name = name
            extracted.field_confidence["cedentName"] = 0.8
            changed = True
    if _is_placeholder(extracted, "programmeName"):
        name = str(reading.get("programmeName") or reading.get("programme_name") or "").strip()
        if _name_in_source(name, visible):
            extracted.programme_name = name
            extracted.field_confidence["programmeName"] = 0.8
            changed = True
    if (extracted.broker or "Direct") == "Direct":
        broker = str(reading.get("broker") or "").strip()
        if broker and broker.lower() != "direct" and _name_in_source(broker, visible):
            extracted.broker = broker
            changed = True
    if _is_placeholder(extracted, "inceptionDate"):
        raw_date = str(reading.get("inceptionDate") or reading.get("inception_date") or "").strip()
        parsed_date = _parse_date_str(raw_date) if raw_date else None
        if parsed_date and _date_in_source(parsed_date, visible):
            extracted.inception_date = parsed_date
            year, period = _renewal_period_from_date(parsed_date)
            extracted.treaty_year = year
            extracted.renewal_period = period
            extracted.field_confidence["inceptionDate"] = 0.8
            changed = True
    if _is_placeholder(extracted, "regionPerils"):
        found, perils = _extract_region_perils(visible)
        if found:
            extracted.region_perils = found
            extracted.perils = perils
            extracted.field_confidence["regionPerils"] = 0.8
            changed = True
    if not extracted.layers:
        layers: list[IntakeLayerDraft] = []
        raw_layers = reading.get("layers")
        if isinstance(raw_layers, list):
            for item in raw_layers:
                if not isinstance(item, dict):
                    continue
                limit = _as_float(item.get("limit"))
                attachment = _as_float(item.get("attachment"))
                if limit is None or limit <= 0 or attachment is None or attachment < 0:
                    continue
                if not _number_in_source(limit, visible) or not _number_in_source(attachment, visible):
                    continue
                premium = _as_float(item.get("depositPremium") if "depositPremium" in item else item.get("deposit_premium"))
                if premium is None or premium < 0 or not _number_in_source(premium, visible):
                    premium = 0.0
                code = str(item.get("layerCode") or item.get("layer_code") or f"L{len(layers) + 1}").strip() or f"L{len(layers) + 1}"
                layers.append(
                    IntakeLayerDraft(
                        layer_code=code[:40],
                        name=f"Layer {len(layers) + 1} ({limit:g}M xs {attachment:g}M)",
                        limit=round(limit, 4),
                        attachment=round(attachment, 4),
                        deposit_premium=round(premium, 4),
                        rol=round(premium / limit, 4) if premium and limit else None,
                        confidence=0.75,
                    )
                )
        if not layers:
            layers = _extract_layers_from_text(visible)
        if layers:
            extracted.layers = layers
            extracted.field_confidence["layers"] = round(sum(layer.confidence for layer in layers) / len(layers), 2)
            changed = True
    if not extracted.loss_history:
        losses: list[IntakeLossHistoryRow] = []
        raw_losses = reading.get("lossHistory") or reading.get("loss_history")
        if isinstance(raw_losses, list):
            for item in raw_losses:
                if not isinstance(item, dict):
                    continue
                year = _as_float(item.get("year"))
                amount = _as_float(item.get("groundUpLossM") if "groundUpLossM" in item else item.get("ground_up_loss_m"))
                event = str(item.get("eventName") or item.get("event_name") or "").strip()
                if year is None or amount is None or amount <= 0 or not event:
                    continue
                year_i = int(year)
                if not _number_in_source(float(year_i), visible) or not _number_in_source(amount, visible):
                    continue
                if not _name_in_source(event, visible):
                    continue
                losses.append(
                    IntakeLossHistoryRow(
                        year=year_i,
                        occurrence_date=f"{year_i}-09-01",
                        event_name=event,
                        ground_up_loss_m=round(amount, 4),
                        currency=extracted.currency or "USD",
                    )
                )
        if not losses:
            losses = _extract_loss_history_from_text(visible, default_currency=extracted.currency or "USD")
        if losses:
            extracted.loss_history = losses
            extracted.field_confidence["lossHistory"] = 0.8
            changed = True
    if answer:
        prior = (extracted.raw_excerpt or "").strip()
        source_strip = source.strip()
        unread = picture_excerpt_is_unread(prior) or prior.startswith("The file is stored")
        if prior and prior != source_strip and answer not in prior and not unread:
            combined = f"{prior}\n{answer}"
        elif source_strip:
            combined = f"{source_strip}\n{answer}"
        else:
            combined = answer
        extracted.raw_excerpt = combined[:MAX_TEXT_CHARS]
    if changed:
        _drop_stale_warnings(extracted)
    return changed


def _drop_stale_warnings(extracted: IntakeExtractedData) -> None:
    """Remove the placeholder warnings for fields a reading has since filled."""
    drop: list[str] = []
    if not _is_placeholder(extracted, "cedentName"):
        drop.append("Cedent name was not explicitly labelled")
    if not _is_placeholder(extracted, "inceptionDate"):
        drop.append("Inception date not detected")
    if not _is_placeholder(extracted, "regionPerils"):
        drop.append("Region/peril not explicitly detected")
    if extracted.layers:
        drop.append("No layer schedule detected")
    if not drop:
        return
    extracted.warnings = [warning for warning in extracted.warnings if not any(warning.startswith(prefix) for prefix in drop)]


def _picture_batches(
    pictures: list[tuple[int, str, bytes]],
) -> list[list[tuple[int, str, bytes]]]:
    return [pictures[start : start + _IMAGE_BATCH] for start in range(0, len(pictures), _IMAGE_BATCH)]


def _remember_failed_pages(bucket: dict[str, list[int]], pages: list[int], reason: str) -> None:
    bucket.setdefault(_failure_because(reason), []).extend(pages)


def _vision_reads(
    source_text: str,
    pictures: list[tuple[int, str, bytes]],
) -> list[tuple[str, dict[str, Any] | None, str, list[int]]]:
    """One provider call per picture. Up to four calls run at once.

    Results stay in picture order. The read timeout is the shared provider
    timeout, so a user-selected model is not cut off. No bitmap is decoded here.
    """
    batches = _picture_batches(pictures)
    if not batches:
        return []

    def run(batch: list[tuple[int, str, bytes]]) -> tuple[str, dict[str, Any] | None, str, list[int]]:
        pages = [page for page, _mime, _data in batch]
        images = [(mime, data) for _page, mime, data in batch]
        status, reading, reason = _call_provider(source_text, images, pages)
        return status, reading, reason, pages

    if len(batches) == 1:
        return [run(batches[0])]

    ordered: list[tuple[str, dict[str, Any] | None, str, list[int]] | None] = [None] * len(batches)
    with ThreadPoolExecutor(max_workers=_VISION_WORKERS) as pool:
        futures = {pool.submit(run, batch): index for index, batch in enumerate(batches)}
        for future in as_completed(futures):
            index = futures[future]
            try:
                ordered[index] = future.result()
            except Exception as exc:
                pages = [page for page, _mime, _data in batches[index]]
                logger.warning("Picture read failed: %s", type(exc).__name__)
                ordered[index] = ("failed", None, "the AI call failed", pages)
    return [item for item in ordered if item is not None]


def fill_placeholders(
    extracted: IntakeExtractedData,
    confidence: float,
    *,
    source_text: str,
    images: list[tuple[int, str, bytes]] | None = None,
) -> tuple[IntakeExtractedData, float]:
    """Ask the saved provider to fill placeholder fields. Local values stay. Nothing is invented.

    Picture pages are sent one at a time, several at once. A failed page is named.
    Later pages still run. Results are applied in page order.
    """
    pictures = list(images or [])
    if not provider_read_needed(extracted, source_text, pictures):
        return extracted, confidence
    image_only = bool(pictures) and not source_text.strip()
    if not pictures:
        status, reading, reason = _call_provider(source_text, [])
        if status == "no-key":
            _append_warning(extracted, FIELDS_UNREAD_NO_KEY)
            return extracted, confidence
        if status != "ok" or reading is None:
            detail = _failure_because(reason)
            if detail == "the AI call failed":
                _append_warning(extracted, FIELDS_UNREAD)
            else:
                _append_warning(extracted, f"{FIELDS_UNREAD.rstrip('.')} ({detail}).")
            return extracted, confidence
        if _apply_provider_fields(extracted, reading, source_text, from_pictures=False):
            _append_warning(extracted, _READING_NOTE)
            confidence = _recompute_confidence(extracted)
        elif not str(reading.get("answer") or "").strip():
            _append_warning(extracted, FIELDS_UNREAD)
        if not extracted.raw_excerpt.strip():
            extracted.raw_excerpt = (source_text or "")[:MAX_TEXT_CHARS]
        return extracted, confidence

    applied = False
    failed_by_reason: dict[str, list[int]] = {}
    saw_failure = False
    for status, reading, reason, pages in _vision_reads(source_text, pictures):
        if status == "no-key":
            sentence = PICTURES_UNREAD_NO_KEY if image_only else FIELDS_UNREAD_NO_KEY
            if image_only:
                extracted.raw_excerpt = sentence
            _append_warning(extracted, sentence)
            return extracted, confidence
        if status != "ok" or reading is None:
            saw_failure = True
            _remember_failed_pages(failed_by_reason, pages, reason)
            continue
        if pages and isinstance(reading, dict):
            answer = str(reading.get("answer") or "").strip()
            if answer and not answer.startswith("[Page "):
                reading = dict(reading)
                reading["answer"] = f"[Page {pages[0]}]\n{answer}"
        if _apply_provider_fields(extracted, reading, source_text, from_pictures=True):
            applied = True
    if applied:
        _append_warning(extracted, _READING_NOTE)
        confidence = _recompute_confidence(extracted)
    elif saw_failure:
        sentence = PICTURES_UNREAD if image_only else FIELDS_UNREAD
        if image_only:
            extracted.raw_excerpt = sentence
        _append_warning(extracted, sentence)
    for because, pages in failed_by_reason.items():
        _append_warning(extracted, _page_warning(pages, because))
    if not extracted.raw_excerpt.strip():
        extracted.raw_excerpt = (source_text or "")[:MAX_TEXT_CHARS]
    return extracted, confidence


def _pdf_parts(
    raw_bytes: bytes,
    *,
    only_pages: set[int] | None = None,
) -> tuple[str, list[tuple[int, str, bytes]], list[str]]:
    """Text layer, downscaled pictures, and pages that could not be prepared.

    One picture is decoded at a time and shrunk to a 1700px JPEG. The bitmap is
    released before the next page is opened. Does not call the provider.
    ``only_pages`` skips every other page so a retry does not decode them.
    """
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    total_pages = len(reader.pages)
    limit = min(total_pages, _MAX_PICTURE_PAGES)
    chunks: list[str] = []
    pictures: list[tuple[int, str, bytes]] = []
    notes: list[str] = []
    gaps: dict[str, list[int]] = {}
    truncated_text = False
    total_chars = 0
    for index in range(limit):
        page_number = index + 1
        if only_pages is not None and page_number not in only_pages:
            continue
        page = reader.pages[index]
        try:
            txt = page.extract_text() or ""
            needs_vision = _page_needs_vision(page, txt)
            # A title or footer stays with the page. The raster table is still sent.
            if txt.strip() and not _text_is_thin(txt):
                piece = f"[Page {page_number}]\n{txt.strip()}"
                if total_chars < MAX_TEXT_CHARS:
                    room = MAX_TEXT_CHARS - total_chars
                    if len(piece) > room:
                        truncated_text = True
                    chunks.append(piece[:room])
                    total_chars += min(len(piece), room)
                else:
                    truncated_text = True
            if needs_vision:
                page_pictures, reasons = _pictures_from_page(page, page_number)
                pictures.extend(page_pictures)
                for reason, pages in reasons.items():
                    gaps.setdefault(reason, []).extend(pages)
            # Later picture pages are still collected. Text past the cap is not.
        finally:
            del page
    for reason, pages in gaps.items():
        notes.append(_page_warning(pages, reason))
    if only_pages is None and total_pages > _MAX_PICTURE_PAGES:
        first = _MAX_PICTURE_PAGES + 1
        if first == total_pages:
            notes.append(f"Page {first} was not read. Only the first {_MAX_PICTURE_PAGES} pages are sent.")
        else:
            notes.append(
                f"Pages {first}-{total_pages} were not read. Only the first {_MAX_PICTURE_PAGES} pages are sent."
            )
    if truncated_text:
        notes.append(f"The text was cut at {MAX_TEXT_CHARS:,} characters. Later text was not read.")
    return "\n".join(chunks).strip(), pictures, notes


def pdf_text_from_bytes(raw_bytes: bytes, *, only_pages: set[int] | None = None) -> str:
    """Text of a PDF. Picture pages are read by the configured AI provider.

    A page with a real text layer is used as-is. Picture pages are downscaled, then
    read several at a time. The combined text stays in page order. A page that
    cannot be read is named in the result. Nothing is invented.
    ``only_pages`` reads just those pages, for a retry that already kept the rest.
    """
    text, pictures, notes = _pdf_parts(raw_bytes, only_pages=only_pages)
    answers: list[str] = []
    vision_pages: list[int] = []
    failed_by_reason: dict[str, list[int]] = {}
    no_key = False
    any_ok = False
    if pictures:
        for status, reading, reason, pages in _vision_reads(text, pictures):
            if status == "no-key":
                no_key = True
                break
            if status != "ok" or not isinstance(reading, dict):
                _remember_failed_pages(failed_by_reason, pages, reason)
                continue
            any_ok = True
            answer = str(reading.get("answer") or "").strip()
            if not answer:
                continue
            if pages:
                vision_pages.append(pages[0])
                if not answer.startswith("[Page "):
                    answer = f"[Page {pages[0]}]\n{answer}"
            answers.append(answer)
    if pictures and no_key and not text.strip():
        line = PICTURES_UNREAD_NO_KEY
    elif pictures and not any_ok and not text.strip():
        line = PICTURES_UNREAD
    elif pictures and no_key:
        notes.append(PICTURES_UNREAD_NO_KEY)
        line = "\n".join(answers)
    elif pictures and not any_ok:
        notes.append(PICTURES_UNREAD)
        line = "\n".join(answers)
    else:
        line = "\n".join(answers)
    for because, pages in failed_by_reason.items():
        notes.append(_page_warning(pages, because))
    vision_line = "Vision pages read: " + (
        ", ".join(str(number) for number in vision_pages) if vision_pages else "none"
    ) + "."
    page_count = _pdf_page_count(raw_bytes)
    count_line = f"Pages in file: {page_count}." if page_count else ""
    # Keep the vision footer even when the transcription is cut, so a later pull
    # can see which picture pages were already read.
    footer = "\n".join(part for part in (vision_line, count_line) if part)
    body = "\n".join(part for part in (text, line, *notes) if part)
    room = max(0, MAX_TEXT_CHARS - len(footer) - 1)
    return f"{body[:room]}\n{footer}".strip()


def _pdf_page_count(raw_bytes: bytes) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(raw_bytes)).pages)
    except Exception:
        return 0


def pdf_text_layer_from_bytes(raw_bytes: bytes) -> str:
    """Text already stored in the PDF. Does not open pictures or call a provider."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    chunks: list[str] = []
    total_chars = 0
    total_pages = len(reader.pages)
    limit = min(total_pages, MAX_PDF_PAGES)
    unread_note = ""
    for index in range(limit):
        page = reader.pages[index]
        try:
            piece = page.extract_text() or ""
        finally:
            del page
        if not piece.strip():
            continue
        piece = f"[Page {index + 1}]\n{piece.strip()}"
        if total_chars >= MAX_TEXT_CHARS:
            unread_note = (
                f"Pages {index + 1}-{total_pages} were not read. "
                f"The text was cut at {MAX_TEXT_CHARS:,} characters."
            )
            break
        room = MAX_TEXT_CHARS - total_chars
        chunks.append(piece[:room])
        total_chars += min(len(piece), room)
        if len(piece) > room:
            unread_note = (
                f"Pages {index + 1}-{total_pages} were not read. "
                f"The text was cut at {MAX_TEXT_CHARS:,} characters."
            )
            break
    if not unread_note and total_pages > limit:
        unread_note = (
            f"Pages {limit + 1}-{total_pages} were not read. "
            f"Only the first {limit} pages of text were read."
        )
    text = "\n".join(chunks).strip()
    if unread_note:
        text = f"{text}\n{unread_note}".strip()
    return text


def _parse_pdf_bytes(raw_bytes: bytes, *, filename: str, hint_subject: str = "") -> ParsedSubmissionFile:
    full_text, pictures, notes = _pdf_parts(raw_bytes)
    extracted, confidence = _extract_from_text_blob(full_text, filename=filename, hint_subject=hint_subject)
    extracted.raw_excerpt = full_text.strip()[:MAX_TEXT_CHARS]
    for note in notes:
        _append_warning(extracted, note)
    extracted, confidence = fill_placeholders(
        extracted,
        confidence,
        source_text=full_text,
        images=pictures,
    )
    if not extracted.raw_excerpt.strip() and notes:
        extracted.raw_excerpt = " ".join(notes)[:MAX_TEXT_CHARS]
    return ParsedSubmissionFile(
        file_kind=IntakeFileKind.PDF,
        extracted=extracted,
        overall_confidence=confidence,
    )


def _parse_excel_bytes(raw_bytes: bytes, *, filename: str, hint_subject: str = "") -> ParsedSubmissionFile:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    kv: dict[str, str] = {}
    layers: list[IntakeLayerDraft] = []
    losses: list[IntakeLossHistoryRow] = []
    exposures: list[YearlyExposureFactor] = []
    text_lines: list[str] = []
    total_chars = 0

    try:
        for sheet_name in wb.sheetnames[:MAX_EXCEL_SHEETS]:
            ws = wb[sheet_name]
            layer_headers: dict[str, int] | None = None
            loss_headers: dict[str, int] | None = None
            sheet_rows: list[list[Any]] = []

            for row_idx, row in enumerate(ws.iter_rows(max_row=MAX_EXCEL_ROWS_PER_SHEET, max_col=MAX_EXCEL_COLS, values_only=True)):
                if row is None:
                    continue
                vals = [v for v in row]
                sheet_rows.append(vals)
                non_empty = [v for v in vals if v is not None and str(v).strip() != ""]
                if not non_empty:
                    layer_headers = None
                    loss_headers = None
                    continue

                # Accumulate bounded text excerpt for general regex extraction (region/peril, broker, etc.)
                if total_chars < MAX_TEXT_CHARS:
                    line_s = " | ".join(str(v).strip() for v in non_empty[:10])
                    text_lines.append(line_s)
                    total_chars += len(line_s) + 1

                # Detect 2-column key-value metadata rows
                if len(non_empty) == 2 and layer_headers is None and loss_headers is None:
                    k_raw = str(non_empty[0]).strip().rstrip(":").lower()
                    v_raw = str(non_empty[1]).strip()
                    if k_raw in {
                        "cedent", "reinsured", "insured", "programme", "program", "programme name",
                        "treaty", "broker", "inception", "inception date", "effective", "effective date",
                        "expiry", "expiry date", "currency", "region", "peril", "region/peril",
                    }:
                        kv[k_raw] = v_raw
                        continue

                norm_cells = [_norm_col(str(v or "")) for v in vals]

                # Check if this row is a Layer Schedule header
                has_limit = any(c in {"limit", "limit_m", "layer_limit"} for c in norm_cells)
                has_att = any(c in {"attachment", "attachment_m", "retention", "excess_of"} for c in norm_cells)
                if has_limit and has_att:
                    layer_headers = {c: i for i, c in enumerate(norm_cells) if c}
                    layer_raw_headers = {i: str(v or "") for i, v in enumerate(vals)}
                    loss_headers = None
                    continue

                # Check if this row is a Loss History header
                has_ev = any(c in {"event", "event_name", "catastrophe", "cat_event", "description"} for c in norm_cells)
                has_loss = any(c in {"loss", "ground_up_loss", "ground_up_loss_m", "loss_m", "incurred", "incurred_loss"} for c in norm_cells)
                if has_ev and has_loss:
                    loss_headers = {c: i for i, c in enumerate(norm_cells) if c}
                    layer_headers = None
                    continue

                # Parse layer row
                if layer_headers is not None:
                    lim_idx = next((layer_headers[k] for k in ("limit", "limit_m", "layer_limit") if k in layer_headers), None)
                    att_idx = next((layer_headers[k] for k in ("attachment", "attachment_m", "retention", "excess_of") if k in layer_headers), None)
                    lim = _to_millions(vals[lim_idx]) if lim_idx is not None and lim_idx < len(vals) else None
                    att = _to_millions(vals[att_idx]) if att_idx is not None and att_idx < len(vals) else None
                    if lim is not None and lim > 0 and att is not None and att >= 0:
                        idx = len(layers) + 1
                        code_idx = next((layer_headers[k] for k in ("layer", "layer_code", "code", "id") if k in layer_headers), None)
                        name_idx = next((layer_headers[k] for k in ("name", "layer_name", "description") if k in layer_headers), None)
                        prem_idx = next((layer_headers[k] for k in ("premium", "deposit_premium", "premium_m", "deposit") if k in layer_headers), None)
                        rol_idx = next((layer_headers[k] for k in ("rol", "rol_pct", "rate_on_line") if k in layer_headers), None)
                        sign_idx = next((layer_headers[k] for k in ("line", "signed_line", "share", "line_pct") if k in layer_headers), None)
                        writ_idx = layer_headers.get("written_line")
                        type_idx = next((layer_headers[k] for k in ("type", "layer_type", "structure") if k in layer_headers), None)

                        raw_code = str(vals[code_idx]).strip() if code_idx is not None and code_idx < len(vals) and vals[code_idx] else f"L{idx}"
                        code = re.sub(r"(?i)^layer\s*", "L", raw_code).upper()
                        name = str(vals[name_idx]).strip() if name_idx is not None and name_idx < len(vals) and vals[name_idx] else f"Layer {idx} ({lim:g}M xs {att:g}M)"
                        prem = _to_millions(vals[prem_idx]) if prem_idx is not None and prem_idx < len(vals) else None
                        def _hdr_is_pct(col_idx: int | None) -> bool:
                            if col_idx is None:
                                return False
                            raw_h = layer_raw_headers.get(col_idx, "") if "layer_raw_headers" in locals() else ""
                            return "%" in raw_h or "pct" in _norm_col(raw_h) or "percent" in raw_h.lower()

                        rol = _to_fraction(vals[rol_idx], None, header_is_pct=_hdr_is_pct(rol_idx)) if rol_idx is not None and rol_idx < len(vals) else None
                        signed = _to_fraction(vals[sign_idx], None, header_is_pct=_hdr_is_pct(sign_idx)) if sign_idx is not None and sign_idx < len(vals) else None
                        written = _to_fraction(vals[writ_idx], None, header_is_pct=_hdr_is_pct(writ_idx)) if writ_idx is not None and writ_idx < len(vals) else None
                        line_stated = signed is not None or written is not None
                        # A signed line the sheet does not state stays None ("not signed yet"); explicit 0 stays 0.0.
                        signed = None if signed is None else min(1.0, max(0.0, signed))
                        written = min(1.0, max(0.0, written if written is not None else (signed if signed is not None else 1.0)))
                        if not line_stated:
                            name = f"{name} — line not stated"
                        if (prem is None or prem == 0.0) and rol is not None:
                            prem = round(lim * rol, 4)
                        elif rol is None and prem and lim > 0:
                            rol = round(prem / lim, 4)
                        raw_type = str(vals[type_idx] or "").upper() if type_idx is not None and type_idx < len(vals) else ""
                        ltype: Any = "AGG_XL" if "AGG" in raw_type else "OCC_XL"

                        layers.append(
                            IntakeLayerDraft(
                                layer_code=code,
                                name=name,
                                layer_type=ltype,
                                limit=lim,
                                attachment=att,
                                deposit_premium=prem or 0.0,
                                rol=rol,
                                written_line=written,
                                signed_line=signed,
                                confidence=0.93 if line_stated else 0.45,
                            )
                        )
                    continue

                # Parse loss history row
                if loss_headers is not None:
                    ev_idx = next((loss_headers[k] for k in ("event", "event_name", "catastrophe", "cat_event", "description") if k in loss_headers), None)
                    loss_idx = next((loss_headers[k] for k in ("loss", "ground_up_loss", "ground_up_loss_m", "loss_m", "incurred", "incurred_loss") if k in loss_headers), None)
                    yr_idx = next((loss_headers[k] for k in ("year", "loss_year", "uw_year", "date") if k in loss_headers), None)
                    rp_idx = next((loss_headers[k] for k in ("region_peril", "region_peril_key", "peril", "region") if k in loss_headers), None)
                    ev_val = str(vals[ev_idx]).strip() if ev_idx is not None and ev_idx < len(vals) and vals[ev_idx] else ""
                    loss_val = _to_millions(vals[loss_idx]) if loss_idx is not None and loss_idx < len(vals) else None
                    if ev_val and loss_val is not None and loss_val > 0:
                        yr: int | None = None
                        occ_dt: str | None = None
                        if yr_idx is not None and yr_idx < len(vals) and vals[yr_idx] is not None:
                            raw_y = str(vals[yr_idx]).strip()
                            ym = re.search(r"(19\d{2}|20\d{2})", raw_y)
                            if ym:
                                yr = int(ym.group(1))
                            occ_dt = _parse_date_str(raw_y) or (f"{yr}-09-01" if yr else None)
                        rp_val = str(vals[rp_idx]).strip() if rp_idx is not None and rp_idx < len(vals) and vals[rp_idx] else None
                        losses.append(
                            IntakeLossHistoryRow(
                                year=yr,
                                occurrence_date=occ_dt,
                                event_name=ev_val,
                                ground_up_loss_m=loss_val,
                                currency=(kv.get("currency") or "USD").upper(),
                                region_peril_key=rp_val,
                            )
                        )
            exposures.extend(
                _extract_exposure_from_tabular_rows(
                    sheet_rows,
                    filename=filename,
                    default_currency=(kv.get("currency") or "USD").upper(),
                )
            )
    finally:
        wb.close()

    full_text = "\n".join(text_lines)
    extracted, confidence = _extract_from_text_blob(
        full_text,
        filename=filename,
        hint_subject=hint_subject,
        preset_kv=kv,
        preset_layers=layers,
        preset_losses=losses,
        preset_exposures=_merge_yearly_exposures(exposures),
    )
    extracted, confidence = fill_placeholders(extracted, confidence, source_text=full_text, images=[])
    return ParsedSubmissionFile(
        file_kind=IntakeFileKind.EXCEL,
        extracted=extracted,
        overall_confidence=confidence,
    )


def _legacy_xls_to_xlsx_bytes(raw_bytes: bytes) -> bytes:
    """Read one legacy workbook into an xlsx byte string. The sheet grid is not a location table."""
    import xlrd
    import openpyxl

    book = xlrd.open_workbook(file_contents=raw_bytes)
    out = openpyxl.Workbook()
    try:
        for index, sheet in enumerate(book.sheets()[:MAX_EXCEL_SHEETS]):
            ws = out.active if index == 0 else out.create_sheet()
            ws.title = (sheet.name or f"Sheet{index + 1}")[:31]
            for row_index in range(min(sheet.nrows, MAX_EXCEL_ROWS_PER_SHEET)):
                vals: list[Any] = []
                for col_index in range(min(sheet.ncols, MAX_EXCEL_COLS)):
                    cell = sheet.cell(row_index, col_index)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            vals.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                        except Exception:
                            vals.append(cell.value)
                    elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        vals.append(None)
                    else:
                        vals.append(cell.value)
                ws.append(vals)
        buf = io.BytesIO()
        out.save(buf)
        return buf.getvalue()
    finally:
        out.close()
        book.release_resources()


def _parse_xls_bytes(raw_bytes: bytes, *, filename: str, hint_subject: str = "") -> ParsedSubmissionFile:
    """Accept a .xls upload. A mislabeled xlsx is read as-is. A BIFF workbook is converted once."""
    if raw_bytes.startswith(b"PK\x03\x04"):
        return _parse_excel_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)
    try:
        converted = _legacy_xls_to_xlsx_bytes(raw_bytes)
    except Exception as exc:
        logger.warning("Could not read legacy workbook '%s': %s", filename, type(exc).__name__)
        extracted, confidence = _extract_from_text_blob("", filename=filename, hint_subject=hint_subject)
        _append_warning(
            extracted,
            "This .xls workbook was stored and could not be read. Save it as .xlsx and upload it again.",
        )
        return ParsedSubmissionFile(
            file_kind=IntakeFileKind.EXCEL,
            extracted=extracted,
            overall_confidence=confidence,
        )
    return _parse_excel_bytes(converted, filename=filename, hint_subject=hint_subject)


def _parse_image_bytes(raw_bytes: bytes, *, filename: str, hint_subject: str = "") -> ParsedSubmissionFile:
    """Read one uploaded picture with the same downscale and provider path as a PDF picture page.

    The decoded bitmap is released before the provider is called. YELT and ELT files never reach here.
    """
    prepared = _prepare_standalone_picture(raw_bytes)
    pictures: list[tuple[int, str, bytes]] = []
    notes: list[str] = []
    if isinstance(prepared, tuple):
        mime, data = prepared
        pictures.append((1, mime, data))
    else:
        notes.append(f"The picture was not read because {_PICTURE_REASON.get(prepared, _PICTURE_REASON['decode'])}.")
    extracted, confidence = _extract_from_text_blob("", filename=filename, hint_subject=hint_subject)
    for note in notes:
        _append_warning(extracted, note)
    extracted, confidence = fill_placeholders(
        extracted,
        confidence,
        source_text="",
        images=pictures,
    )
    del pictures
    if not extracted.raw_excerpt.strip() and notes:
        extracted.raw_excerpt = " ".join(notes)[:2000]
    return ParsedSubmissionFile(
        file_kind=IntakeFileKind.IMAGE,
        extracted=extracted,
        overall_confidence=confidence,
    )


def parse_submission_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
    hint_subject: str = "",
) -> ParsedSubmissionFile:
    """Classify and parse an uploaded submission file in bounded memory.

    YELT and ELT modelling files are detected deterministically and never sent to any LLM.
    A submission file is not rejected for its size.
    """
    raw_bytes, filename = maybe_decompress_gzip(raw_bytes, filename)
    ext = Path(filename).suffix.lower()

    if ext == ".parquet":
        kind, yelt_spec, elt_spec = _detect_parquet_modelling(raw_bytes)
        if kind == IntakeFileKind.YELT and yelt_spec is not None:
            return ParsedSubmissionFile(
                file_kind=IntakeFileKind.YELT,
                yelt_spec=yelt_spec,
                overall_confidence=0.98,
            )
        if kind == IntakeFileKind.ELT and elt_spec is not None:
            return ParsedSubmissionFile(
                file_kind=IntakeFileKind.ELT,
                elt_spec=elt_spec,
                overall_confidence=0.96,
            )
        raise ValueError(
            "This Parquet file is not a recognised ELT, PLT, or YELT. "
            "A failed modelling file is not treated as a claims listing."
        )

    if ext == ".csv":
        kind, yelt_spec, elt_spec = _detect_csv_modelling(raw_bytes)
        if kind == IntakeFileKind.YELT and yelt_spec is not None:
            return ParsedSubmissionFile(
                file_kind=IntakeFileKind.YELT,
                yelt_spec=yelt_spec,
                overall_confidence=0.98,
            )
        if kind == IntakeFileKind.ELT and elt_spec is not None:
            return ParsedSubmissionFile(
                file_kind=IntakeFileKind.ELT,
                elt_spec=elt_spec,
                overall_confidence=0.96,
            )
        sample = raw_bytes[:65_536].decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(sample))
        try:
            header = next(reader)
        except StopIteration:
            header = []
        col_map = {_norm_col(h): h for h in header if h and h.strip()}
        if _looks_like_modelling_header(col_map):
            raise ValueError(
                "This CSV looks like an ELT, PLT, or YELT, but it could not be parsed. "
                "A failed modelling file is not treated as a claims listing."
            )

    if ext == ".pdf":
        return _parse_pdf_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    if ext == ".xls":
        return _parse_xls_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    if ext in (".xlsx", ".xlsm"):
        return _parse_excel_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    if ext in IMAGE_INTAKE_EXTS:
        return _parse_image_bytes(raw_bytes, filename=filename, hint_subject=hint_subject)

    # Plain text / fallback CSV / slip text. Pictures are handled above and are not decoded as text.
    text = raw_bytes[:MAX_TEXT_CHARS].decode("utf-8-sig", errors="replace")
    extracted, confidence = _extract_from_text_blob(text, filename=filename, hint_subject=hint_subject)
    extracted, confidence = fill_placeholders(extracted, confidence, source_text=text, images=[])
    return ParsedSubmissionFile(
        file_kind=IntakeFileKind.TEXT,
        extracted=extracted,
        overall_confidence=confidence,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Flexible, template-agnostic claims extraction (Excel, PDF, CSV, plain text)
# ─────────────────────────────────────────────────────────────────────────────

_CLAIM_DATE_HEADERS = {
    "date", "loss_date", "date_of_loss", "dol", "occurrence_date", "occ_date",
    "event_date", "accident_date", "claim_date", "reported_date", "date_occurred",
    "year", "loss_year", "uw_year", "cat_year", "accident_year", "ay", "yr",
}
_CLAIM_AMOUNT_HEADERS = {
    "amount", "loss", "loss_amount", "ground_up", "ground_up_loss", "ground_up_loss_m",
    "gu_loss", "incurred", "total_incurred", "incurred_loss", "paid", "paid_loss",
    "gross_loss", "gross_incurred", "ultimate", "ultimate_loss", "claim_amount",
    "net_loss", "total_loss", "loss_m", "indemnity", "reserve", "case_reserve",
    "loss_usd", "incurred_usd", "gross_amount", "loss_value", "damage", "losses",
    "ultimate_net_incurred", "trended_loss", "as_if_loss", "net_incurred",
}
_CLAIM_PERIL_HEADERS = {
    "peril", "cause", "cause_of_loss", "col", "hazard", "cat_peril", "event_type",
    "region_peril", "region_peril_key", "peril_region", "peril_cause", "lob",
    "line_of_business", "peril_type", "loss_type", "category",
}
_CLAIM_DESC_HEADERS = {
    "description", "event", "event_name", "catastrophe", "cat_event", "claim_description",
    "loss_description", "storm", "storm_name", "name", "narrative", "remarks", "notes",
    "loss_desc", "claim_desc", "title", "event_description", "details", "summary",
}
_CLAIM_NO_HEADERS = {
    "claim_no", "claim_number", "claim_id", "claim_ref", "ref", "reference",
    "cat_code", "pcs", "pcs_code", "pcs_number", "pcs_no", "pcs_num", "pcs_serial", "pcs_id",
    "claim", "id",
}
_CLAIM_STATUS_HEADERS = {"status", "claim_status", "state", "open_closed"}

_TOTAL_ROW_RE = re.compile(r"^\s*(?:grand\s+)?(?:sub)?total(?:s)?\b|^\s*(?:sum|average|avg|mean)\b", re.I)

_PERIL_CAUSE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(?:hurricane|typhoon|cyclone|named\s+storm|tropical\s+storm|windstorm|wind|gale|derecho)\b", re.I), "Windstorm"),
    (re.compile(r"\b(?:earthquake|quake|seismic|tremor)\b", re.I), "Earthquake"),
    (re.compile(r"\b(?:flood|flooding|storm\s+surge|inundation|flash\s+flood)\b", re.I), "Flood"),
    (re.compile(r"\b(?:wildfire|bushfire|brush\s+fire|forest\s+fire|fire)\b", re.I), "Wildfire"),
    (re.compile(r"\b(?:hail|tornado|convective|scs|thunderstorm|severe\s+storm)\b", re.I), "Convective Storm"),
    (re.compile(r"\b(?:freeze|winter\s+storm|ice\s+storm|blizzard|snow)\b", re.I), "Winter Storm"),
]

_CLAIM_STATUS_TOKENS = {
    "open": "OPEN",
    "closed": "FINAL",
    "final": "FINAL",
    "settled": "FINAL",
    "paid": "PAID",
    "reserve": "CASE_RESERVE",
    "case reserve": "CASE_RESERVE",
    "case_reserve": "CASE_RESERVE",
    "estimate": "ESTIMATE",
    "estimated": "ESTIMATE",
    "ibnr": "ESTIMATE",
}


def _parse_claim_date_value(raw: Any) -> tuple[str | None, int | None]:
    """Parse flexible date or year representations (1900-2099) from Excel cells or text."""
    if raw is None:
        return None, None
    if isinstance(raw, datetime):
        if 1900 <= raw.year <= 2099:
            return raw.date().isoformat(), raw.year
        return None, None
    if isinstance(raw, date):
        if 1900 <= raw.year <= 2099:
            return raw.isoformat(), raw.year
        return None, None
    if isinstance(raw, (int, float)):
        iv = int(raw)
        if 1950 <= iv <= 2099 and abs(float(raw) - iv) < 1e-6:
            return f"{iv:04d}-01-01", iv
        return None, None

    s = str(raw).strip()
    if not s:
        return None, None

    # ISO YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"\b(19\d{2}|20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", y

    # DD Mon YYYY or DD-Mon-YYYY
    m = re.search(r"\b(\d{1,2})[\s\-]+([A-Za-z]{3,9})[\s\-]+(19\d{2}|20\d{2})\b", s)
    if m:
        d, mon_s, y = int(m.group(1)), m.group(2).lower(), int(m.group(3))
        mo = _MONTH_MAP.get(mon_s)
        if mo and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", y

    # Mon DD, YYYY
    m = re.search(r"\b([A-Za-z]{3,9})[\s\-]+(\d{1,2}),?[\s\-]+(19\d{2}|20\d{2})\b", s)
    if m:
        mon_s, d, y = m.group(1).lower(), int(m.group(2)), int(m.group(3))
        mo = _MONTH_MAP.get(mon_s)
        if mo and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", y

    # MM/DD/YYYY or DD/MM/YYYY or MM-DD-YYYY
    m = re.search(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](19\d{2}|20\d{2})\b", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        mo, d = (a, b) if a <= 12 else (b, a)
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", y

    # Standalone 4-digit year
    m = re.fullmatch(r"(19\d{2}|20\d{2})", s)
    if m:
        y = int(m.group(1))
        return f"{y:04d}-01-01", y

    return None, None


def _header_amount_scale(header_text: str) -> str:
    """Detect whether a column header expresses amounts in billions, millions, thousands, or raw currency."""
    h = header_text.lower()
    if re.search(r"(?:^|[\s_($])(?:b|bn|bil|bill|billion|billions)(?:$|[\s_)])|\(\$?b\)", h):
        return "B"
    if re.search(r"(?:^|[\s_($])(?:m|mm|mn|mil|mill|million|millions)(?:$|[\s_)])|\(\$?m\)", h):
        return "M"
    if re.search(r"(?:^|[\s_($])(?:k|000s|thousands?)(?:$|[\s_)])|\(\$?k\)", h):
        return "K"
    if re.search(r"\b(?:usd|eur|gbp|dollars?)\b|\(\$\)", h):
        return "RAW"
    return "AUTO"


def _parse_claim_amount_m(raw: Any, *, header_scale: str = "AUTO") -> float | None:
    """Parse a claim or monetary amount into $M.

    Bare dollar figures are treated as dollars (divided by 1,000,000), never inflated
    into millions. A value is only treated as already in millions/billions when the header
    or cell explicitly specifies millions/billions (or thousands for K).
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if not (v == v) or v <= 0:
            return None
        if header_scale == "B":
            return round(v * 1_000.0, 6)
        if header_scale == "M":
            return round(v, 6)
        if header_scale == "K":
            return round(v / 1_000.0, 6)
        return round(v / 1_000_000.0, 6)

    s = str(raw).strip()
    if not s:
        return None
    # Skip percentages or ratios
    if s.endswith("%"):
        return None
    cleaned = s.replace(",", "")
    m = re.search(
        r"(?:USD|EUR|GBP|CAD|AUD|JPY|\$|€|£)?\s*(\d+(?:\.\d+)?)\s*(b|bn|billion|m|mm|mn|million|k|thousand)?\b",
        cleaned,
        re.I,
    )
    if not m:
        return None
    num = float(m.group(1))
    if num <= 0:
        return None
    unit = (m.group(2) or "").lower()
    if unit in ("b", "bn", "billion"):
        return round(num * 1_000.0, 6)
    if unit in ("m", "mm", "mn", "million"):
        return round(num, 6)
    if unit in ("k", "thousand"):
        return round(num / 1_000.0, 6)
    if header_scale == "B":
        return round(num * 1_000.0, 6)
    if header_scale == "M":
        return round(num, 6)
    if header_scale == "K":
        return round(num / 1_000.0, 6)
    return round(num / 1_000_000.0, 6)


def _detect_peril_cause(text: str) -> str | None:
    for pat, label in _PERIL_CAUSE_PATTERNS:
        if pat.search(text):
            return label
    return None


def _normalize_claim_status(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    return _CLAIM_STATUS_TOKENS.get(s)


def _match_header_role(raw_header: str) -> str | None:
    norm = _norm_col(raw_header)
    if not norm:
        return None
    if norm in _CLAIM_DATE_HEADERS or any(tok in norm for tok in ("loss_date", "date_of_loss", "occ_date", "occurrence_date", "event_date", "accident_date", "loss_year")):
        return "date"
    if norm in _CLAIM_AMOUNT_HEADERS or any(
        tok in norm
        for tok in (
            "incurred",
            "ground_up",
            "gu_loss",
            "gross_loss",
            "paid_loss",
            "claim_amount",
            "loss_amount",
            "ultimate_loss",
            "ultimate_net",
            "total_loss",
            "net_loss",
            "trended_loss",
            "as_if_loss",
            "loss_m",
            "loss_k",
        )
    ):
        return "amount"
    if norm in _CLAIM_PERIL_HEADERS or any(tok in norm for tok in ("cause_of_loss", "peril", "hazard")):
        return "peril"
    if norm in _CLAIM_DESC_HEADERS or any(tok in norm for tok in ("description", "event_name", "catastrophe", "narrative")):
        return "description"
    if (
        norm in _CLAIM_NO_HEADERS
        or "claim_no" in norm
        or "claim_id" in norm
        or "claim_num" in norm
        or norm.startswith("pcs")
    ):
        return "claim_no"
    if norm in _CLAIM_STATUS_HEADERS or "status" in norm:
        return "status"
    return None


_YEAR_ONLY_DATE_HEADERS = {
    "year", "yr", "ay", "loss_year", "cat_year", "uw_year", "accident_year",
}
# Premium, revenue, surplus, and exposure totals are yearly metrics, never claims.
_PORTFOLIO_SUMMARY_RE = re.compile(
    r"\b(?:"
    r"direct\s+premium(?:\s+written)?"
    r"|premium\s+written"
    r"|written\s+premium"
    r"|gross\s+written(?:\s+premium)?"
    r"|earned\s+premium"
    r"|net\s+written\s+premium"
    r"|in[- ]force\s+premium"
    r"|dpw|gwp|nwp|gep"
    r"|policyholder\s+surplus"
    r"|policy\s*holders?\s+surplus"
    r"|shareholders?'\s+equity"
    r"|total\s+revenue"
    r"|net\s+income"
    r"|policy\s+counts?"
    r"|policies\s+in\s+force"
    r"|total\s+insured\s+value"
    r"|tiv"
    r")\b",
    re.I,
)
_EVENT_LOSS_RE = re.compile(
    r"\b(?:"
    r"pcs\s*#?\s*\d"
    r"|hurricane|typhoon|cyclone|earthquake|wildfire|tornado|hailstorm"
    r"|ultimate\s+net\s+incurred"
    r"|ground[\s-]*up(?:\s+loss)?"
    r"|incurred\s+loss"
    r")\b",
    re.I,
)
_PCS_EVENT_LINE_RE = re.compile(
    r"^(?P<year>19\d{2}|20\d{2})\s+"
    r"(?:PCS\s*)?(?P<pcs>\d{3,6})\s+"
    r"(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-](?:19|20)\d{2})\s+"
    r"(?P<state>[A-Z]{2})\s+"
    r"(?P<rest>.+)$",
    re.I,
)
_TRAILING_AMOUNT_RE = re.compile(
    r"(?P<amt>\$?\s*[\d,]+(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?)\s*$",
    re.I,
)
_PREMIUM_YEAR_AMOUNT_RE = re.compile(
    r"\b(19\d{2}|20\d{2})\b(?:\s+[^\s$€£]+){0,3}\s+"
    r"((?:USD|EUR|GBP|\$|€|£)\s*[\d,]+(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?)",
    re.I,
)


def _date_header_rank(header: str) -> int:
    """A real date column outranks a year column when a PCS table has both."""
    if _norm_col(header) in _YEAR_ONLY_DATE_HEADERS:
        return 1
    return 2


def _line_is_portfolio_summary(text: str) -> bool:
    """Direct Premium Written, surplus, revenue, policy count, and TIV lines are not claims."""
    if not text or not _PORTFOLIO_SUMMARY_RE.search(text):
        return False
    if _EVENT_LOSS_RE.search(text):
        return False
    return True


def _pcs_amount_to_millions(token: str) -> float | None:
    """PCS ultimates are either currency (including $17.2B) or a bare number.

    A bare figure of 100,000 or more is dollars. A smaller bare figure is already
    in millions, which is how many event lists print Ultimate Net Incurred.
    """
    if re.search(r"[$€£]|\b(?:b|bn|billion|m|mm|mn|million|k|thousand)\b", token, re.I):
        return _parse_claim_amount_m(token)
    cleaned = token.replace(",", "").replace("$", "").strip()
    try:
        number = float(cleaned)
    except ValueError:
        return None
    if number <= 0 or number != number:
        return None
    if number >= 100_000:
        return round(number / 1_000_000.0, 6)
    return round(number, 6)


def _split_pcs_description(rest: str) -> tuple[str, str | None]:
    body = " ".join(rest.split())
    parts = body.split()
    known = {
        "hurricane", "wind", "windstorm", "flood", "hail", "tornado",
        "wildfire", "earthquake", "fire", "convective",
    }
    if len(parts) >= 2 and parts[-1].lower() in known:
        description = " ".join(parts[:-1]).strip()
        return description or body, _detect_peril_cause(parts[-1])
    return body, _detect_peril_cause(body)


def _claim_from_pcs_event_line(
    line: str,
    *,
    filename: str,
    default_currency: str,
) -> ExtractedClaimRow | None:
    """One Enterprise Historical PCS Event List row: Year, PCS #, Date, State, Description, Peril, Ultimate."""
    if _line_is_portfolio_summary(line):
        return None
    match = _PCS_EVENT_LINE_RE.match(line.strip())
    if not match:
        return None
    amount_match = _TRAILING_AMOUNT_RE.search(match.group("rest"))
    if not amount_match:
        return None
    amount = _pcs_amount_to_millions(amount_match.group("amt"))
    if amount is None or amount <= 0:
        return None
    rest = match.group("rest")[: amount_match.start("amt")].strip(" -|,;")
    description, peril = _split_pcs_description(rest)
    if len(description) < 2:
        return None
    occurrence, year = _parse_claim_date_value(match.group("date"))
    if year is None:
        try:
            year = int(match.group("year"))
        except ValueError:
            return None
    if occurrence is None and year is not None:
        occurrence = f"{year:04d}-01-01"
    state = match.group("state").upper()
    region, _ = _extract_region_perils(f"{state} {description} {peril or ''}")
    return ExtractedClaimRow(
        occurrence_date=occurrence,
        year=year,
        amount_m=amount,
        currency=default_currency,
        peril_cause=peril,
        region_peril_key=region[0] if region else None,
        description=description[:250],
        claim_no=f"PCS {match.group('pcs')}",
        source_filename=filename,
        confidence=0.9,
    )


def _extract_claims_from_tabular_rows(
    rows: list[list[Any]],
    *,
    filename: str,
    default_currency: str = "USD",
) -> list[ExtractedClaimRow]:
    """Extract claims from arbitrary 2D rows (Excel sheet or CSV) without requiring a fixed template."""
    extracted: list[ExtractedClaimRow] = []
    col_roles: dict[str, int] | None = None
    amount_scale = "AUTO"
    in_layer_table = False

    for vals in rows:
        non_empty = [v for v in vals if v is not None and str(v).strip() != ""]
        if not non_empty:
            col_roles = None
            in_layer_table = False
            continue

        first_text = str(non_empty[0]).strip()
        if _TOTAL_ROW_RE.match(first_text):
            continue

        norm_cells = [_norm_col(str(v or "")) for v in vals]

        # Skip layer schedule tables (limit + attachment)
        has_limit = any(c in {"limit", "limit_m", "layer_limit"} for c in norm_cells)
        has_att = any(c in {"attachment", "attachment_m", "retention", "excess_of"} for c in norm_cells)
        if has_limit and has_att:
            in_layer_table = True
            col_roles = None
            continue

        # Skip yearly exposure / trending tables (year + tiv/policy_count/premium without a claim loss column)
        if _is_exposure_header_row(vals):
            in_layer_table = True
            col_roles = None
            continue

        # Detect a claims/loss-run header row
        candidate_roles: dict[str, int] = {}
        candidate_amount_header = ""
        for idx, cell in enumerate(vals):
            if cell is None:
                continue
            cell_s = str(cell).strip()
            if not cell_s or len(cell_s) > 60:
                continue
            role = _match_header_role(cell_s)
            if role == "date" and "date" in candidate_roles:
                previous = str(vals[candidate_roles["date"]] or "")
                if _date_header_rank(cell_s) > _date_header_rank(previous):
                    candidate_roles["date"] = idx
                continue
            if role and role not in candidate_roles:
                candidate_roles[role] = idx
                if role == "amount":
                    candidate_amount_header = cell_s

        if "amount" in candidate_roles and (
            "date" in candidate_roles or "description" in candidate_roles or "peril" in candidate_roles
        ):
            col_roles = candidate_roles
            amount_scale = _header_amount_scale(candidate_amount_header)
            in_layer_table = False
            continue

        if in_layer_table:
            continue

        if col_roles is not None:
            amt_idx = col_roles["amount"]
            amt_raw = vals[amt_idx] if amt_idx < len(vals) else None
            amt_m = _parse_claim_amount_m(amt_raw, header_scale=amount_scale)
            if amt_m is None or amt_m <= 0:
                continue

            occ_date, yr = (None, None)
            if "date" in col_roles and col_roles["date"] < len(vals):
                occ_date, yr = _parse_claim_date_value(vals[col_roles["date"]])

            desc = ""
            if "description" in col_roles and col_roles["description"] < len(vals) and vals[col_roles["description"]] is not None:
                desc = str(vals[col_roles["description"]]).strip()

            peril_raw = ""
            if "peril" in col_roles and col_roles["peril"] < len(vals) and vals[col_roles["peril"]] is not None:
                peril_raw = str(vals[col_roles["peril"]]).strip()

            claim_no = None
            if "claim_no" in col_roles and col_roles["claim_no"] < len(vals) and vals[col_roles["claim_no"]] is not None:
                claim_no = str(vals[col_roles["claim_no"]]).strip() or None

            status = None
            if "status" in col_roles and col_roles["status"] < len(vals):
                status = _normalize_claim_status(vals[col_roles["status"]])

            row_text = " ".join(str(v).strip() for v in non_empty)
            if _line_is_portfolio_summary(row_text):
                continue
            rps, _ = _extract_region_perils(f"{peril_raw} {desc} {row_text}")
            peril_cause = peril_raw or _detect_peril_cause(f"{desc} {row_text}")
            if not desc:
                desc = peril_cause or (f"Claim {claim_no}" if claim_no else "Historical Loss")
            if _TOTAL_ROW_RE.match(desc):
                continue

            extracted.append(
                ExtractedClaimRow(
                    occurrence_date=occ_date,
                    year=yr,
                    amount_m=amt_m,
                    currency=default_currency,
                    peril_cause=peril_cause,
                    region_peril_key=rps[0] if rps else None,
                    description=desc,
                    claim_no=claim_no,
                    status=status,
                    source_filename=filename,
                    confidence=0.90 if (occ_date and desc) else 0.78,
                )
            )
            continue

        # Headerless fallback heuristic: row has date/year + positive amount + descriptive text
        if len(non_empty) >= 3:
            occ_date, yr = None, None
            amt_m: float | None = None
            text_cells: list[str] = []
            for cell in vals:
                if cell is None or str(cell).strip() == "":
                    continue
                if occ_date is None:
                    d_iso, d_yr = _parse_claim_date_value(cell)
                    if d_iso is not None:
                        occ_date, yr = d_iso, d_yr
                        continue
                if amt_m is None:
                    # Only treat explicit currency strings or large numbers as amounts in headerless mode
                    cs = str(cell).strip()
                    if isinstance(cell, (int, float)) and not isinstance(cell, bool) and (float(cell) >= 1_000 or 0.1 <= float(cell) <= 500):
                        amt_m = _parse_claim_amount_m(cell)
                        continue
                    if re.search(r"[\$€£]|(?:\d+(?:\.\d+)?\s*(?:m|mm|mn|million|k)\b)", cs, re.I):
                        amt_m = _parse_claim_amount_m(cs)
                        continue
                text_cells.append(str(cell).strip())

            if occ_date and amt_m and amt_m > 0 and text_cells:
                joined = " ".join(text_cells)
                if _line_is_portfolio_summary(joined) or _line_is_portfolio_summary(" ".join(str(v) for v in vals if v is not None)):
                    continue
                if re.search(r"\b(?:xs|x/s|excess|inception|expiry|attachment|brokerage)\b", joined, re.I):
                    continue
                rps, _ = _extract_region_perils(joined)
                peril_cause = _detect_peril_cause(joined)
                extracted.append(
                    ExtractedClaimRow(
                        occurrence_date=occ_date,
                        year=yr,
                        amount_m=amt_m,
                        currency=default_currency,
                        peril_cause=peril_cause,
                        region_peril_key=rps[0] if rps else None,
                        description=text_cells[0][:160],
                        source_filename=filename,
                        confidence=0.72,
                    )
                )

    return extracted


def _extract_claims_from_text_lines(
    text: str,
    *,
    filename: str,
    default_currency: str = "USD",
) -> list[ExtractedClaimRow]:
    """Extract claim rows from free-form or tabular PDF/text loss runs."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    # Pass 1: Try pipe/tab/multi-space delimited table parsing
    delimited_rows: list[list[Any]] = []
    for ln in lines:
        if "|" in ln:
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) >= 2:
                delimited_rows.append(parts)
                continue
        if "\t" in ln:
            parts = [p.strip() for p in ln.split("\t")]
            if len(parts) >= 2:
                delimited_rows.append(parts)
                continue
        parts = [p.strip() for p in re.split(r"\s{2,}", ln) if p.strip()]
        if len(parts) >= 3:
            delimited_rows.append(parts)

    table_claims = (
        _extract_claims_from_tabular_rows(delimited_rows, filename=filename, default_currency=default_currency)
        if delimited_rows
        else []
    )

    # Pass 2: Flexible line-by-line narrative / semi-structured claim extraction
    date_pat = re.compile(
        r"\b(?:"
        r"(?:19\d{2}|20\d{2})[-/]\d{1,2}[-/]\d{1,2}"
        r"|\d{1,2}[/\-]\d{1,2}[/\-](?:19\d{2}|20\d{2})"
        r"|\d{1,2}[\s\-]+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*[\s\-]+(?:19\d{2}|20\d{2})"
        r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*[\s\-]+\d{1,2},?[\s\-]+(?:19\d{2}|20\d{2})"
        r"|(?:19\d{2}|20\d{2})"
        r")\b",
        re.I,
    )
    amount_pat = re.compile(
        r"(?:"
        r"(?:USD|EUR|GBP|\$|€|£)\s*\d[\d,]*(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?"
        r"|\b\d+(?:\.\d+)?\s*(?:m|mm|mn|million|k|thousand)\b"
        r")",
        re.I,
    )
    claim_no_pat = re.compile(r"\b((?:CLM|CLAIM|CAT|PCS)[-#:\s]*[A-Z0-9-]{2,20})\b", re.I)

    labeled_loss_amount_re = re.compile(
        r"\b(?:loss(?:\s+paid)?|incurred(?:\s+loss)?|paid\s+loss|ground[\s-]*up(?:\s+loss)?|claim(?:\s+amount)?|indemnity|damage)\s*[:=\-]?\s*"
        r"((?:USD|EUR|GBP|\$|€|£)\s*\d[\d,]*(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?|\d+(?:\.\d+)?\s*(?:m|mm|mn|million|k|thousand)\b)",
        re.I,
    )

    narrative_claims: list[ExtractedClaimRow] = []
    for ln in lines:
        if _TOTAL_ROW_RE.match(ln):
            continue
        if _line_is_portfolio_summary(ln):
            continue
        if _PCS_EVENT_LINE_RE.match(ln):
            continue
        if re.search(
            r"\b(?:xs|x/s|excess\s+of|inception|expiry|expiration|attachment|deposit\s+premium|rol|signed\s+line)\b",
            ln,
            re.I,
        ):
            continue

        dm = date_pat.search(ln)
        lm = labeled_loss_amount_re.search(ln)
        am = lm if lm else amount_pat.search(ln)
        if not dm or not am:
            continue

        raw_amt_token = lm.group(1) if lm else am.group(0)
        occ_date, yr = _parse_claim_date_value(dm.group(0))
        amt_m = _parse_claim_amount_m(raw_amt_token)
        if not occ_date or not amt_m or amt_m <= 0:
            continue

        # Remove matched date & amount tokens to isolate description
        remainder = ln[: dm.start()] + " " + ln[dm.end() :]
        remainder = remainder.replace(raw_amt_token, " ")
        cm = claim_no_pat.search(remainder)
        claim_no = cm.group(1).strip() if cm else None
        if cm:
            remainder = remainder[: cm.start()] + " " + remainder[cm.end() :]

        status = None
        for tok, norm_st in _CLAIM_STATUS_TOKENS.items():
            if re.search(rf"\b{re.escape(tok)}\b", remainder, re.I):
                status = norm_st
                break

        desc = re.sub(r"[\s|;:–—-]+", " ", remainder).strip(" -:|,;")
        if len(desc) < 2:
            desc = _detect_peril_cause(ln) or "Historical Loss"
        if _TOTAL_ROW_RE.match(desc):
            continue

        rps, _ = _extract_region_perils(ln)
        peril_cause = _detect_peril_cause(ln)
        narrative_claims.append(
            ExtractedClaimRow(
                occurrence_date=occ_date,
                year=yr,
                amount_m=amt_m,
                currency=default_currency,
                peril_cause=peril_cause,
                region_peril_key=rps[0] if rps else None,
                description=desc[:160],
                claim_no=claim_no,
                status=status,
                source_filename=filename,
                confidence=0.82,
            )
        )

    pcs_claims = [
        row
        for row in (
            _claim_from_pcs_event_line(ln, filename=filename, default_currency=default_currency)
            for ln in lines
        )
        if row is not None
    ]

    # Prefer PCS rows and table rows, then any additional narrative rows.
    combined = list(pcs_claims)
    seen = {
        (c.occurrence_date or str(c.year or ""), round(c.amount_m, 3))
        for c in combined
    }
    for row in table_claims:
        key = (row.occurrence_date or str(row.year or ""), round(row.amount_m, 3))
        if key not in seen:
            seen.add(key)
            combined.append(row)
    for nc in narrative_claims:
        key = (nc.occurrence_date or str(nc.year or ""), round(nc.amount_m, 3))
        if key not in seen:
            seen.add(key)
            combined.append(nc)
    return combined


# ─────────────────────────────────────────────────────────────────────────────
# Historical Yearly Exposure Extraction (Policy Count, Premium, TIV)
# ─────────────────────────────────────────────────────────────────────────────

_EXP_YEAR_HEADERS = {
    "year", "yr", "calendar_year", "uw_year", "underwriting_year", "policy_year",
    "accident_year", "ay", "py", "uy", "exposure_year", "treaty_year",
}
_EXP_POLICY_HEADERS = {
    "policy_count", "policies", "num_policies", "no_of_policies", "number_of_policies",
    "policies_in_force", "pif", "risk_count", "risks", "policy_cnt", "pol_count",
    "in_force_policies", "policy_counts", "count_of_policies",
}
_EXP_PREMIUM_HEADERS = {
    "premium", "gross_premium", "written_premium", "gross_written_premium", "gwp",
    "earned_premium", "ep", "subject_premium", "in_force_premium", "direct_written_premium",
    "dwp", "premium_m", "premium_k", "premium_b", "premium_usd", "written_premium_m",
    "earned_premium_m", "subject_premium_m", "gwp_m", "ep_m", "on_level_premium",
}
_EXP_TIV_HEADERS = {
    "tiv", "total_insured_value", "insured_value", "total_exposure", "exposure",
    "sum_insured", "tsi", "total_sum_insured", "tiv_m", "tiv_b", "tiv_k", "tiv_usd",
    "insured_values", "exposure_m", "exposure_b", "total_tiv",
}


def _match_exposure_header_role(raw_header: str) -> str | None:
    norm = _norm_col(raw_header)
    if not norm:
        return None
    if norm in _EXP_YEAR_HEADERS:
        return "year"
    if norm in _EXP_POLICY_HEADERS or any(
        tok in norm for tok in ("policy_count", "policies_in_force", "risk_count", "no_of_policies", "num_policies")
    ):
        return "policy_count"
    if norm in _EXP_PREMIUM_HEADERS or (
        "premium" in norm and "deposit" not in norm and "rol" not in norm and "rate" not in norm
    ):
        return "premium"
    if norm in _EXP_TIV_HEADERS or any(
        tok in norm for tok in ("total_insured", "insured_value", "sum_insured", "tiv")
    ):
        return "tiv"
    return None


_EXPLICIT_CLAIM_TABLE_HEADERS = {
    "claim_no", "claim_number", "claim_id", "claim_ref", "claim_status", "claim_date",
    "claim_description", "claim_desc", "loss_date", "date_of_loss", "dol",
    "occurrence_date", "occ_date", "event_date", "event_name", "cat_event",
    "catastrophe", "loss_description", "loss_desc", "cause_of_loss", "peril_cause",
}


def _has_claim_table_headers(vals: list[Any]) -> bool:
    """True if a header row contains a loss-amount header or explicit claim/loss-run headers (not generic state/notes/name/id)."""
    for cell in vals:
        if cell is None:
            continue
        cs = str(cell).strip()
        if not cs or len(cs) > 60:
            continue
        if _match_header_role(cs) == "amount":
            return True
        norm = _norm_col(cs)
        if norm in _EXPLICIT_CLAIM_TABLE_HEADERS or any(
            tok in norm for tok in ("claim_no", "claim_id", "claim_num", "loss_date", "date_of_loss", "event_name", "cause_of_loss")
        ):
            return True
    return False


def _is_exposure_header_row(vals: list[Any]) -> bool:
    """True if a row looks like a yearly exposure/trending table header (not a claims table)."""
    if _has_claim_table_headers(vals):
        return False
    exp_roles: set[str] = set()
    year_cols = 0
    for cell in vals:
        if cell is None:
            continue
        cs = str(cell).strip()
        if not cs or len(cs) > 60:
            continue
        er = _match_exposure_header_role(cs)
        if er:
            exp_roles.add(er)
        if re.fullmatch(r"(19\d{2}|20\d{2})", cs):
            year_cols += 1
    if "year" in exp_roles and bool(exp_roles & {"policy_count", "premium", "tiv"}):
        return True
    if year_cols >= 3:
        return True
    return False


def _parse_policy_count(raw: Any) -> float | None:
    """Parse a policy count as a plain number (supports optional K/M suffix, never divides bare counts by 1e6)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return round(v, 2) if (v == v and v > 0) else None
    s = str(raw).strip().replace(",", "")
    if not s or s.endswith("%"):
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([km])?$", s, re.I)
    if not m:
        return None
    num = float(m.group(1))
    if num <= 0:
        return None
    unit = (m.group(2) or "").lower()
    if unit == "m":
        return round(num * 1_000_000.0, 2)
    if unit == "k":
        return round(num * 1_000.0, 2)
    return round(num, 2)


def _parse_year_cell(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw.year if 1950 <= raw.year <= 2099 else None
    if isinstance(raw, date):
        return raw.year if 1950 <= raw.year <= 2099 else None
    if isinstance(raw, (int, float)):
        iv = int(raw)
        if 1950 <= iv <= 2099 and abs(float(raw) - iv) < 1e-6:
            return iv
        return None
    s = str(raw).strip()
    m = re.fullmatch(r"(?:FY|UY|PY|AY)?\s*(19\d{2}|20\d{2})", s, re.I)
    if m:
        return int(m.group(1))
    iso_m = re.match(r"^(19\d{2}|20\d{2})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s].*)?$", s)
    if iso_m:
        y, mo, d = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        if 1950 <= y <= 2099 and 1 <= mo <= 12 and 1 <= d <= 31:
            return y
    return None


def _merge_yearly_exposures(rows: list[YearlyExposureFactor]) -> list[YearlyExposureFactor]:
    """Merge exposure rows by calendar year, preserving non-null metrics across tables/sheets."""
    by_year: dict[int, YearlyExposureFactor] = {}
    for r in rows:
        existing = by_year.get(r.year)
        if existing is None:
            by_year[r.year] = r
        else:
            by_year[r.year] = existing.model_copy(
                update={
                    "policy_count": existing.policy_count if existing.policy_count is not None else r.policy_count,
                    "premium_m": existing.premium_m if existing.premium_m is not None else r.premium_m,
                    "tiv_m": existing.tiv_m if existing.tiv_m is not None else r.tiv_m,
                    "custom_factor": existing.custom_factor if existing.custom_factor is not None else r.custom_factor,
                    "source_document": existing.source_document or r.source_document,
                    "source_page": existing.source_page or r.source_page,
                    "source_snippet": existing.source_snippet or r.source_snippet,
                    "source_filename": existing.source_filename or r.source_filename,
                    "confidence": max(existing.confidence, r.confidence),
                }
            )
    return [by_year[y] for y in sorted(by_year.keys())]


def _extract_exposure_from_tabular_rows(
    rows: list[list[Any]],
    *,
    filename: str,
    default_currency: str = "USD",
) -> list[YearlyExposureFactor]:
    """Extract yearly Policy Count, Premium ($M), and TIV ($M) from vertical or transposed tables."""
    extracted: list[YearlyExposureFactor] = []

    # Mode A: Vertical table (one row per year)
    col_roles: dict[str, int] | None = None
    col_scales: dict[str, str] = {}

    # Mode B: Transposed table (years across header columns, metrics in rows)
    transposed_years: dict[int, int] | None = None  # col_idx -> year
    transposed_acc: dict[int, dict[str, Any]] = {}

    def _flush_transposed() -> None:
        nonlocal transposed_years, transposed_acc
        for yr, vals_map in transposed_acc.items():
            if any(vals_map.get(k) is not None for k in ("policy_count", "premium_m", "tiv_m")):
                extracted.append(
                    YearlyExposureFactor(
                        year=yr,
                        policy_count=vals_map.get("policy_count"),
                        premium_m=vals_map.get("premium_m"),
                        tiv_m=vals_map.get("tiv_m"),
                        currency=default_currency,
                        source_filename=filename,
                        confidence=0.88,
                    )
                )
        transposed_years = None
        transposed_acc = {}

    for vals in rows:
        non_empty = [v for v in vals if v is not None and str(v).strip() != ""]
        if not non_empty:
            col_roles = None
            col_scales = {}
            if transposed_years is not None:
                _flush_transposed()
            continue

        first_text = str(non_empty[0]).strip()
        if _TOTAL_ROW_RE.match(first_text):
            continue

        # Check transposed header (3+ year columns in one row)
        yr_cols: dict[int, int] = {}
        for idx, cell in enumerate(vals):
            y = _parse_year_cell(cell)
            if y is not None:
                yr_cols[idx] = y
        if len(yr_cols) >= 3:
            if transposed_years is not None:
                _flush_transposed()
            transposed_years = yr_cols
            transposed_acc = {y: {} for y in yr_cols.values()}
            col_roles = None
            continue

        # Never treat a claims/loss-run header as a portfolio-level yearly exposure table
        if _has_claim_table_headers(vals):
            if transposed_years is not None:
                _flush_transposed()
            col_roles = None
            col_scales = {}
            continue

        # Check vertical exposure table header
        cand_roles: dict[str, int] = {}
        cand_scales: dict[str, str] = {}
        for idx, cell in enumerate(vals):
            if cell is None:
                continue
            cs = str(cell).strip()
            if not cs or len(cs) > 60:
                continue
            role = _match_exposure_header_role(cs)
            if role and role not in cand_roles:
                cand_roles[role] = idx
                if role in ("premium", "tiv"):
                    cand_scales[role] = _header_amount_scale(cs)
        if "year" in cand_roles and bool(set(cand_roles.keys()) & {"policy_count", "premium", "tiv"}):
            if transposed_years is not None:
                _flush_transposed()
            col_roles = cand_roles
            col_scales = cand_scales
            continue

        # Consume transposed metric row
        if transposed_years is not None:
            metric_cell = str(vals[0] or "").strip() if vals else ""
            metric_role = _match_exposure_header_role(metric_cell)
            if metric_role in ("policy_count", "premium", "tiv"):
                scale = _header_amount_scale(metric_cell)
                for col_i, yr in transposed_years.items():
                    if col_i >= len(vals):
                        continue
                    cell_val = vals[col_i]
                    if metric_role == "policy_count":
                        pc = _parse_policy_count(cell_val)
                        if pc is not None:
                            transposed_acc[yr]["policy_count"] = pc
                    elif metric_role == "premium":
                        pm = _parse_claim_amount_m(cell_val, header_scale=scale)
                        if pm is not None:
                            transposed_acc[yr]["premium_m"] = pm
                    elif metric_role == "tiv":
                        tm = _parse_claim_amount_m(cell_val, header_scale=scale)
                        if tm is not None:
                            transposed_acc[yr]["tiv_m"] = tm
            continue

        # Consume vertical exposure row
        if col_roles is not None:
            yr_idx = col_roles["year"]
            yr = _parse_year_cell(vals[yr_idx]) if yr_idx < len(vals) else None
            if yr is None:
                continue
            pc = (
                _parse_policy_count(vals[col_roles["policy_count"]])
                if "policy_count" in col_roles and col_roles["policy_count"] < len(vals)
                else None
            )
            pm = (
                _parse_claim_amount_m(vals[col_roles["premium"]], header_scale=col_scales.get("premium", "AUTO"))
                if "premium" in col_roles and col_roles["premium"] < len(vals)
                else None
            )
            tm = (
                _parse_claim_amount_m(vals[col_roles["tiv"]], header_scale=col_scales.get("tiv", "AUTO"))
                if "tiv" in col_roles and col_roles["tiv"] < len(vals)
                else None
            )
            if pc is not None or pm is not None or tm is not None:
                extracted.append(
                    YearlyExposureFactor(
                        year=yr,
                        policy_count=pc,
                        premium_m=pm,
                        tiv_m=tm,
                        currency=default_currency,
                        source_filename=filename,
                        confidence=0.90,
                    )
                )

    if transposed_years is not None:
        _flush_transposed()

    return _merge_yearly_exposures(extracted)


def _extract_exposure_from_text_lines(
    text: str,
    *,
    filename: str,
    default_currency: str = "USD",
) -> list[YearlyExposureFactor]:
    """Extract yearly exposure tables (Policy Count, Premium, TIV) from PDF or plain-text documents."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    delimited_rows: list[list[Any]] = []
    for ln in lines:
        if "|" in ln:
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) >= 2:
                delimited_rows.append(parts)
                continue
        if "\t" in ln:
            parts = [p.strip() for p in ln.split("\t")]
            if len(parts) >= 2:
                delimited_rows.append(parts)
                continue
        parts = [p.strip() for p in re.split(r"\s{2,}", ln) if p.strip()]
        if len(parts) >= 2:
            delimited_rows.append(parts)

    table_rows = (
        _extract_exposure_from_tabular_rows(delimited_rows, filename=filename, default_currency=default_currency)
        if delimited_rows
        else []
    )
    if table_rows:
        return table_rows

    # Inline narrative fallback: e.g. "2022: Policies 45,200, Premium $112.5M, TIV $18.4B"
    inline_rows: list[YearlyExposureFactor] = []
    for ln in lines:
        ym = re.search(r"\b(19\d{2}|20\d{2})\b", ln)
        if not ym:
            continue
        yr = int(ym.group(1))
        pc_m = re.search(r"(?:polic(?:y|ies)(?:\s+count|\s+in\s+force)?|pif|risks?)\s*[:=]?\s*([\d,]+(?:\.\d+)?\s*[km]?)\b", ln, re.I)
        pr_m = re.search(r"(?:(?:gross\s+|written\s+|earned\s+|subject\s+)?premium|gwp)\s*[:=]?\s*((?:USD|EUR|GBP|\$|€|£)?\s*[\d,]+(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?)\b", ln, re.I)
        tv_m = re.search(r"(?:tiv|total\s+insured\s+value|insured\s+value|sum\s+insured)\s*[:=]?\s*((?:USD|EUR|GBP|\$|€|£)?\s*[\d,]+(?:\.\d+)?\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)?)\b", ln, re.I)
        pc = _parse_policy_count(pc_m.group(1)) if pc_m else None
        pm = _parse_claim_amount_m(pr_m.group(1)) if pr_m else None
        tm = _parse_claim_amount_m(tv_m.group(1)) if tv_m else None
        if pc is not None or pm is not None or tm is not None:
            inline_rows.append(
                YearlyExposureFactor(
                    year=yr,
                    policy_count=pc,
                    premium_m=pm,
                    tiv_m=tm,
                    currency=default_currency,
                    source_filename=filename,
                    confidence=0.80,
                )
            )
        if re.search(r"\b(?:direct\s+premium|premium\s+written|written\s+premium|dpw|gwp)\b", ln, re.I):
            for year_match in _PREMIUM_YEAR_AMOUNT_RE.finditer(ln):
                premium = _parse_claim_amount_m(year_match.group(2))
                if premium is None or premium <= 0:
                    continue
                inline_rows.append(
                    YearlyExposureFactor(
                        year=int(year_match.group(1)),
                        premium_m=premium,
                        currency=default_currency,
                        source_filename=filename,
                        confidence=0.84,
                    )
                )
    return _merge_yearly_exposures(inline_rows)


EXPOSURE_AI_RATE_LIMIT_MAX_CALLS = int(os.getenv("ROARING_LION_EXPOSURE_AI_RATE_LIMIT", "10"))
EXPOSURE_AI_RATE_LIMIT_WINDOW_SEC = float(os.getenv("ROARING_LION_EXPOSURE_AI_RATE_WINDOW_SEC", "60"))
EXPOSURE_AI_MAX_SNIPPET_CHARS = 8_000
# One claims call reads this much. Later text is a further call, not discarded.
_CLAIMS_AI_CHUNK_CHARS = 12_000
_CLAIMS_AI_CHUNK_OVERLAP = 500
# Enough for a page of PCS rows. The caller's model is unchanged.
_CLAIMS_AI_MAX_OUTPUT_TOKENS = 8_192

_exposure_ai_rate_lock = threading.Lock()
_exposure_ai_call_timestamps: deque[float] = deque()


def reset_exposure_ai_rate_limit() -> None:
    """Clear the in-memory exposure AI rate-limit window (intended for tests)."""
    with _exposure_ai_rate_lock:
        _exposure_ai_call_timestamps.clear()


def _consume_exposure_ai_rate_limit_slot(
    *,
    max_calls: int | None = None,
    window_sec: float | None = None,
) -> bool:
    """Return True and record a slot if an exposure AI call is permitted within the sliding window."""
    limit = EXPOSURE_AI_RATE_LIMIT_MAX_CALLS if max_calls is None else max_calls
    window = EXPOSURE_AI_RATE_LIMIT_WINDOW_SEC if window_sec is None else window_sec
    if limit <= 0:
        return False
    now = time.monotonic()
    cutoff = now - max(0.0, window)
    with _exposure_ai_rate_lock:
        while _exposure_ai_call_timestamps and _exposure_ai_call_timestamps[0] <= cutoff:
            _exposure_ai_call_timestamps.popleft()
        if len(_exposure_ai_call_timestamps) >= limit:
            return False
        _exposure_ai_call_timestamps.append(now)
        return True


def _positive_metric(raw: Any) -> float | None:
    """A positive exposure figure. Grok often returns the number as a string."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value if value > 0 and value == value else None
    if isinstance(raw, str):
        cleaned = raw.replace(",", "").strip()
        if not cleaned:
            return None
        try:
            value = float(cleaned)
        except ValueError:
            return None
        return value if value > 0 else None
    return None


def _exposure_items_from_ai_payload(parsed: Any, *, depth: int = 0) -> list[Any]:
    """Rows from a provider payload, including a Grok prose reply that wraps JSON."""
    from app.services.llm_router import _extract_json_dict

    if depth > 3:
        return []
    if isinstance(parsed, list):
        return parsed
    if not isinstance(parsed, dict):
        return []
    for key in ("exposureHistory", "exposure_history", "yearlyExposure", "yearly_exposure"):
        value = parsed.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    answer = parsed.get("answer")
    if isinstance(answer, (dict, list)):
        return _exposure_items_from_ai_payload(answer, depth=depth + 1)
    if isinstance(answer, str) and answer.strip():
        nested = _extract_json_dict(answer)
        if isinstance(nested, dict) and nested is not parsed:
            rows = _exposure_items_from_ai_payload(nested, depth=depth + 1)
            if rows:
                return rows
        return _exposure_items_from_embedded_json(answer, depth=depth + 1)
    return []


def _exposure_items_from_embedded_json(text: str, *, depth: int) -> list[Any]:
    """A Grok reply may mention a brace before the JSON object. Take the first object that has rows."""
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            return []
        try:
            value, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        index = start + max(end, 1)
        if isinstance(value, dict):
            rows = _exposure_items_from_ai_payload(value, depth=depth + 1)
            if rows:
                return rows
    return []


def _extract_exposure_with_ai(
    text: str,
    *,
    filename: str,
    default_currency: str = "USD",
) -> list[YearlyExposureFactor]:
    """Optional yearly exposure extractor through the platform AI settings.

    A missing key, a prose reply, or a provider failure returns no rows. The
    caller keeps the deterministic parse.
    """
    from app.services.llm_router import complete_json_agnostic, resolve_active_provider

    provider, _model, key, _url = resolve_active_provider()
    if provider == "DATA_SYNTHESIS" or not str(key or "").strip():
        return []
    if not re.search(r"\b(?:tiv|total\s+insured|policy\s+count|policies|premium|gwp|exposure)\b", text, re.I):
        return []
    if not _consume_exposure_ai_rate_limit_slot():
        logger.warning("Exposure AI extraction rate limit reached for '%s'; falling back to heuristic-only.", filename)
        return []

    snippet = text[:EXPOSURE_AI_MAX_SNIPPET_CHARS]
    system_prompt = (
        "Extract historical yearly exposure metrics (calendar year, policyCount, premiumM in $ millions, tivM in $ millions) "
        "from the reinsurance submission text. Convert raw dollars to $ millions (divide by 1,000,000) and billions to $ millions "
        "(multiply by 1,000). Return strict JSON: "
        "{\"exposureHistory\": [{\"year\": 2022, \"policyCount\": 45000, \"premiumM\": 110.5, \"tivM\": 18400.0}]}. "
        "Return an empty list if no yearly exposure history is present."
    )
    try:
        parsed, used, _used_model = complete_json_agnostic(
            system_prompt=system_prompt,
            user_payload={"text": snippet},
        )
        if used == "DATA_SYNTHESIS" or parsed is None:
            return []
        parsed_rows = _exposure_items_from_ai_payload(parsed)
        out: list[YearlyExposureFactor] = []
        for item in parsed_rows:
            if not isinstance(item, dict):
                continue
            yr = _parse_year_cell(item.get("year"))
            if yr is None:
                continue
            pc = _parse_policy_count(item.get("policyCount") if "policyCount" in item else item.get("policy_count"))
            pm_raw = item.get("premiumM") if "premiumM" in item else item.get("premium_m")
            tm_raw = item.get("tivM") if "tivM" in item else item.get("tiv_m")
            pm = _positive_metric(pm_raw)
            tm = _positive_metric(tm_raw)
            if pc is not None or pm is not None or tm is not None:
                out.append(
                    YearlyExposureFactor(
                        year=yr,
                        policy_count=round(pc, 2) if pc is not None else None,
                        premium_m=round(pm, 4) if pm is not None else None,
                        tiv_m=round(tm, 4) if tm is not None else None,
                        currency=default_currency,
                        source_filename=filename,
                        confidence=0.86,
                    )
                )
        return _merge_yearly_exposures(out)
    except Exception as exc:
        logger.warning(
            "AI exposure extraction failed for '%s' (%s); continuing with heuristic results.",
            filename,
            type(exc).__name__,
        )
        return []


def _ai_loss_millions(raw: Any) -> float | None:
    """A loss the model already expressed in millions, or a figure with a unit suffix."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        return _positive_metric(raw)
    text = str(raw).strip()
    if not text:
        return None
    if re.search(r"\d\s*(?:b|bn|billion|m|mm|mn|million|k|thousand)\b", text, re.I) or re.search(
        r"[$€£]", text
    ):
        return _parse_claim_amount_m(text)
    return _positive_metric(text)


def _claim_items_from_ai_payload(parsed: Any, *, depth: int = 0) -> list[Any]:
    """Claim rows from a provider payload, including a prose reply that wraps JSON."""
    from app.services.llm_router import _extract_json_value

    if depth > 3:
        return []
    if isinstance(parsed, list):
        return parsed
    if not isinstance(parsed, dict):
        return []
    for key in ("claims", "lossHistory", "loss_history", "claimHistory", "claim_history", "events"):
        value = parsed.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    answer = parsed.get("answer")
    if isinstance(answer, (dict, list)):
        return _claim_items_from_ai_payload(answer, depth=depth + 1)
    if isinstance(answer, str) and answer.strip():
        nested = _extract_json_value(answer)
        if isinstance(nested, list):
            return nested
        if isinstance(nested, dict) and nested is not parsed:
            rows = _claim_items_from_ai_payload(nested, depth=depth + 1)
            if rows:
                return rows
        return _claim_items_from_embedded_json(answer, depth=depth + 1)
    return []


def _claim_items_from_embedded_json(text: str, *, depth: int) -> list[Any]:
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            return []
        try:
            value, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        index = start + max(end, 1)
        if isinstance(value, dict):
            rows = _claim_items_from_ai_payload(value, depth=depth + 1)
            if rows:
                return rows
    return []


def _source_page_value(raw: Any) -> str:
    """A page number or a sheet label from a model field."""
    if isinstance(raw, bool) or raw is None:
        return ""
    if isinstance(raw, float) and raw == int(raw):
        raw = int(raw)
    if isinstance(raw, int):
        return str(raw) if raw > 0 else ""
    text = str(raw).strip()
    if text.lower().startswith("page "):
        text = text[5:].strip()
    return text[:80]


_PAGE_MARKER_LINE_RE = re.compile(r"^\[Page (\d+)\]\s*$")
_SHEET_MARKER_LINE_RE = re.compile(r"^\[Sheet: (.+)\]\s*$")
_VISION_PAGES_READ_RE = re.compile(r"Vision pages read:\s*([^\n]+)", re.I)
_LOSS_TABLE_SIGNAL_RE = re.compile(
    r"\b(?:pcs|event history|ultimate loss|net loss|trended loss|as-?if loss|hurricane|typhoon|"
    r"earthquake|wildfire|tornado|hailstorm)\b",
    re.I,
)
_EXPOSURE_ONLY_SIGNAL_RE = re.compile(
    r"\b(?:premium|policy count|policies in force|dpw|written premium|direct premium)\b",
    re.I,
)


def _locate_marked_line(text: str, needles: list[str]) -> tuple[str, str]:
    """Page or sheet label and the verbatim line that contains one of the needles."""
    wanted = [needle.strip().lower() for needle in needles if needle and len(needle.strip()) >= 4]
    page = ""
    for line in (text or "").splitlines():
        stripped = line.strip()
        page_match = _PAGE_MARKER_LINE_RE.match(stripped)
        if page_match:
            page = page_match.group(1)
            continue
        sheet_match = _SHEET_MARKER_LINE_RE.match(stripped)
        if sheet_match:
            page = sheet_match.group(1).strip()
            continue
        if not wanted:
            continue
        lowered = stripped.lower()
        if any(needle in lowered for needle in wanted):
            return page, stripped[:240]
    return "", ""


def stamp_source_provenance(
    claims: list[ExtractedClaimRow],
    exposures: list[YearlyExposureFactor],
    text: str,
    filename: str,
) -> None:
    """Fill document, page, and snippet on every claim and exposure row."""
    for claim in claims:
        if not claim.source_document:
            claim.source_document = filename
        if claim.source_filename and not claim.source_document:
            claim.source_document = claim.source_filename
        if claim.source_page and claim.source_snippet:
            continue
        page, snippet = _locate_marked_line(
            text,
            [claim.description or "", claim.claim_no or "", claim.peril_cause or ""],
        )
        if not claim.source_page:
            claim.source_page = page
        if not claim.source_snippet:
            claim.source_snippet = snippet or (claim.description or "")[:240]
    for exposure in exposures:
        if not exposure.source_document:
            exposure.source_document = exposure.source_filename or filename
        if exposure.source_page and exposure.source_snippet:
            continue
        needles = [str(exposure.year)]
        if exposure.premium_m:
            needles.append(str(int(exposure.premium_m)) if exposure.premium_m >= 100 else "")
        page, snippet = _locate_marked_line(text, needles)
        if not page:
            page, snippet = _locate_exposure_line(text, exposure.year)
        if not exposure.source_page:
            exposure.source_page = page
        if not exposure.source_snippet:
            exposure.source_snippet = snippet


def _locate_exposure_line(text: str, year: int) -> tuple[str, str]:
    page = ""
    year_text = str(year)
    for line in (text or "").splitlines():
        stripped = line.strip()
        page_match = _PAGE_MARKER_LINE_RE.match(stripped)
        if page_match:
            page = page_match.group(1)
            continue
        sheet_match = _SHEET_MARKER_LINE_RE.match(stripped)
        if sheet_match:
            page = sheet_match.group(1).strip()
            continue
        lowered = stripped.lower()
        if year_text in stripped and (
            "premium" in lowered or "polic" in lowered or "tiv" in lowered or "$" in stripped
        ):
            return page, stripped[:240]
    return "", ""


def stored_reading_misses_picture_losses(text: str) -> bool:
    """A saved excerpt has premium or policy counts and was never vision-read for loss tables.

    A finished loss transcription, including one that names PCS or a hurricane, is left as it is.
    ``Vision pages read:`` means a later pull already opened the picture pages.
    """
    body = (text or "").strip()
    if not body or _reading_unusable(body):
        return False
    if _VISION_PAGES_READ_RE.search(body):
        return False
    if _LOSS_TABLE_SIGNAL_RE.search(body):
        return False
    return _EXPOSURE_ONLY_SIGNAL_RE.search(body) is not None


def page_read_summary(text: str) -> tuple[int, int, int, str]:
    """Pages marked, vision pages, file page count, and a sentence for the file badge."""
    marked = sorted({int(number) for number in re.findall(r"\[Page (\d+)\]", text or "")})
    vision: list[int] = []
    match = _VISION_PAGES_READ_RE.search(text or "")
    if match and match.group(1).strip().lower() != "none":
        vision = [int(number) for number in re.findall(r"\d+", match.group(1))]
    file_count = 0
    count_match = re.search(r"Pages in file:\s*(\d+)", text or "", re.I)
    if count_match:
        file_count = int(count_match.group(1))
    elif marked:
        file_count = max(marked)
    errors = [
        line.strip()
        for line in (text or "").splitlines()
        if re.search(r"\b(?:was|were) not read\b", line, re.I)
    ]
    bits: list[str] = []
    if marked:
        bits.append(f"Read {len(marked)} page{'s' if len(marked) != 1 else ''}")
    if vision:
        bits.append(f"{len(vision)} by vision")
    elif "Vision pages read:" in (text or ""):
        bits.append("0 by vision")
    summary = ", ".join(bits)
    if errors:
        summary = (summary + ". " if summary else "") + " ".join(dict.fromkeys(errors))
    return len(marked), len(vision), file_count, summary


def _claim_from_ai_item(
    item: Any,
    *,
    filename: str,
    default_currency: str,
) -> ExtractedClaimRow | None:
    if not isinstance(item, dict):
        return None
    year = _parse_year_cell(item.get("year"))
    occurrence = str(item.get("occurrenceDate") or item.get("occurrence_date") or "").strip()
    if year is None and occurrence:
        year = _parse_year_cell(occurrence)
    amount = None
    for key in (
        "amountM",
        "amount_m",
        "groundUpLossM",
        "ground_up_loss_m",
        "ultimateNetIncurredM",
        "ultimate_net_incurred_m",
        "incurredM",
        "incurred_m",
        "paidM",
        "paid_m",
        "lossM",
        "loss_m",
    ):
        if key in item:
            amount = _ai_loss_millions(item.get(key))
            if amount is not None:
                break
    if amount is None:
        for key in ("ultimateNetIncurred", "ultimate_net_incurred", "incurred", "paid", "groundUpLoss", "ground_up_loss"):
            if key in item:
                amount = _pcs_amount_to_millions(str(item.get(key)))
                if amount is not None:
                    break
    description = str(
        item.get("description") or item.get("eventName") or item.get("event_name") or ""
    ).strip()
    if year is None or amount is None or amount <= 0 or not description:
        return None
    if _line_is_portfolio_summary(description):
        return None
    peril = str(item.get("peril") or item.get("perilCause") or item.get("peril_cause") or "").strip() or None
    region = str(item.get("regionPerilKey") or item.get("region_peril_key") or "").strip() or None
    pcs = str(
        item.get("pcsNumber")
        or item.get("pcs_number")
        or item.get("pcsSerial")
        or item.get("pcs")
        or item.get("claimNo")
        or item.get("claim_no")
        or ""
    ).strip()
    if pcs.isdigit():
        pcs = f"PCS {pcs}"
    source_page = _source_page_value(item.get("sourcePage") if "sourcePage" in item else item.get("source_page"))
    source_snippet = str(item.get("sourceSnippet") or item.get("source_snippet") or "").strip()[:240]
    source_document = str(item.get("sourceDocument") or item.get("source_document") or filename).strip()[:260]
    return ExtractedClaimRow(
        occurrence_date=occurrence[:32] or None,
        year=year,
        amount_m=round(amount, 4),
        currency=str(item.get("currency") or default_currency or "USD")[:8] or default_currency,
        peril_cause=peril[:120] if peril else None,
        region_peril_key=region[:64] if region else None,
        description=description[:250],
        claim_no=pcs[:40] or None,
        source_filename=filename,
        source_document=source_document or filename,
        source_page=source_page,
        source_snippet=source_snippet,
        confidence=0.84,
    )


def _merge_claim_rows(rows: list[ExtractedClaimRow]) -> list[ExtractedClaimRow]:
    """Keep the first row for the same event across chunks and parsers.

    A PCS number plus year and amount is the same event even when one description
    is shorter. Year, description, and amount still collapse a repeated row.
    """
    seen_desc: set[tuple[int | None, str, float]] = set()
    seen_pcs: set[tuple[str, int | None, float]] = set()
    kept: list[ExtractedClaimRow] = []
    for row in rows:
        if _line_is_portfolio_summary(row.description or ""):
            continue
        amount = round(float(row.amount_m), 2)
        desc = re.sub(r"\bpcs\s*#?\s*\d+\b", " ", (row.description or "").lower())
        desc = " ".join(desc.split())
        desc_key = (row.year, desc, amount)
        pcs = " ".join((row.claim_no or "").lower().split())
        pcs_key = (pcs, row.year, amount) if pcs else None
        if desc_key in seen_desc or (pcs_key is not None and pcs_key in seen_pcs):
            continue
        seen_desc.add(desc_key)
        if pcs_key is not None:
            seen_pcs.add(pcs_key)
        kept.append(row)
    return kept


def _chunks_with_page_markers(text: str) -> list[str]:
    """Keep the [Page N] or [Sheet: Name] marker on every chunk, including a later page."""
    chunks = _claims_text_chunks(text)
    labelled: list[str] = []
    for chunk in chunks:
        if re.search(r"\[Page \d+\]|\[Sheet:", chunk):
            labelled.append(chunk)
            continue
        anchor = chunk[:80]
        index = text.find(anchor) if anchor else -1
        head = text[:index] if index > 0 else ""
        markers = list(re.finditer(r"\[(?:Page \d+|Sheet: [^\]]+)\]", head))
        if markers:
            labelled.append(f"{markers[-1].group(0)}\n{chunk}")
        else:
            labelled.append(chunk)
    return labelled


def _claims_text_chunks(text: str) -> list[str]:
    """Split a long submission so a later PCS page is not cut off at 12,000 characters."""
    body = (text or "").strip()
    if not body:
        return []
    size = _CLAIMS_AI_CHUNK_CHARS
    if len(body) <= size:
        return [body]
    overlap = _CLAIMS_AI_CHUNK_OVERLAP
    chunks: list[str] = []
    start = 0
    while start < len(body):
        end = min(len(body), start + size)
        if end < len(body):
            newline = body.rfind("\n", start + size // 2, end)
            if newline > start:
                end = newline
        piece = body[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(body):
            break
        start = max(end - overlap, start + 1)
    return chunks


_CLAIMS_AI_SYSTEM_PROMPT = (
    "Extract historical insurance claims and yearly exposure from this reinsurance submission text. "
    "Return one JSON object with keys claims and exposureHistory. "
    "claims is every individual historical loss row in this part, including an Enterprise Historical PCS Event List, "
    "PCS event lists, event history, ultimate loss, net loss, ultimate net incurred, trended loss, as-if loss, "
    "and as if loss tables. A row may be labelled with PCS, event name, event date, year, state, "
    "peril, paid, incurred, reserve, or ground-up loss. "
    "Each claim has year, occurrenceDate, pcsNumber, state, eventName, description, peril, "
    "amountM (ultimate, net, trended, as-if, incurred, paid, or ground-up loss, in millions), "
    "sourcePage, and sourceSnippet. "
    "sourcePage is the integer from the nearest [Page N] marker, or the name from the nearest "
    "[Sheet: Name] marker. sourceSnippet is the verbatim row. "
    "Include every event row. Do not stop after a sample. Do not drop rows to shorten the JSON. "
    "Do not put premium, Direct Premium Written, DPW, written premium, earned premium, revenue, "
    "policyholder surplus, policy count, or exposure totals into claims. "
    "exposureHistory is yearly portfolio metrics only: year, policyCount, premiumM, tivM, "
    "sourcePage, and sourceSnippet (premium and TIV in millions). Map Direct Premium Written, "
    "written premium, and GWP to exposureHistory premiumM, not to claims. "
    "Use only figures visible in the text. Use empty lists when that section is absent from this part."
)


def _exposure_rows_from_ai_items(
    items: list[Any],
    *,
    filename: str,
    default_currency: str,
) -> list[YearlyExposureFactor]:
    exposures: list[YearlyExposureFactor] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        yr = _parse_year_cell(item.get("year"))
        if yr is None:
            continue
        pc = _parse_policy_count(item.get("policyCount") if "policyCount" in item else item.get("policy_count"))
        pm = _positive_metric(item.get("premiumM") if "premiumM" in item else item.get("premium_m"))
        tm = _positive_metric(item.get("tivM") if "tivM" in item else item.get("tiv_m"))
        if pc is None and pm is None and tm is None:
            continue
        exposures.append(
            YearlyExposureFactor(
                year=yr,
                policy_count=round(pc, 2) if pc is not None else None,
                premium_m=round(pm, 4) if pm is not None else None,
                tiv_m=round(tm, 4) if tm is not None else None,
                currency=default_currency,
                source_filename=filename,
                source_document=str(item.get("sourceDocument") or item.get("source_document") or filename)[:260],
                source_page=_source_page_value(
                    item.get("sourcePage") if "sourcePage" in item else item.get("source_page")
                ),
                source_snippet=str(item.get("sourceSnippet") or item.get("source_snippet") or "")[:240],
                confidence=0.86,
            )
        )
    return exposures


def _extract_claims_and_exposure_with_ai(
    text: str,
    *,
    filename: str,
    default_currency: str = "USD",
) -> tuple[list[ExtractedClaimRow], list[YearlyExposureFactor], str]:
    """Platform AI claims and exposure. Long documents are read in chunks.

    Uses the model selected in AI Settings. A missing key returns no rows.
    A failed chunk is reported. It does not invent a claim from premium text.
    """
    from app.services.llm_router import complete_json_agnostic, consume_provider_error, resolve_active_provider

    provider, _model, key, _url = resolve_active_provider()
    if provider == "DATA_SYNTHESIS" or not str(key or "").strip():
        return [], [], ""
    chunks = _chunks_with_page_markers(text)
    if not chunks:
        return [], [], ""
    claims: list[ExtractedClaimRow] = []
    exposures: list[YearlyExposureFactor] = []
    errors: list[str] = []
    for index, snippet in enumerate(chunks):
        try:
            parsed, used, _used_model = complete_json_agnostic(
                system_prompt=_CLAIMS_AI_SYSTEM_PROMPT,
                user_payload={
                    "text": snippet,
                    "filename": filename,
                    "part": index + 1,
                    "parts": len(chunks),
                },
                max_output_tokens=_CLAIMS_AI_MAX_OUTPUT_TOKENS,
            )
            reason = consume_provider_error()
            if used == "DATA_SYNTHESIS" or parsed is None:
                if reason:
                    errors.append(reason)
                elif parsed is None:
                    errors.append("The AI reply was not usable JSON.")
                continue
            claims.extend(
                row
                for row in (
                    _claim_from_ai_item(item, filename=filename, default_currency=default_currency)
                    for item in _claim_items_from_ai_payload(parsed)
                )
                if row is not None
            )
            exposures.extend(
                _exposure_rows_from_ai_items(
                    _exposure_items_from_ai_payload(parsed),
                    filename=filename,
                    default_currency=default_currency,
                )
            )
        except Exception as exc:
            logger.warning(
                "AI claims extraction failed for '%s' part %s (%s).",
                filename,
                index + 1,
                type(exc).__name__,
            )
            from app.services.llm_router import consume_provider_error as _consume

            errors.append(_consume() or "The AI call failed.")
    unique_errors = list(dict.fromkeys(error for error in errors if error))
    # A failed call stays visible even when another chunk, or the local parser, found rows.
    reported = unique_errors[0] if unique_errors else ""
    return _merge_claim_rows(claims), _merge_yearly_exposures(exposures), reported


def image_text_from_bytes(raw_bytes: bytes) -> str:
    """Read one uploaded picture with the platform AI. The bitmap is released before the call."""
    prepared = _prepare_standalone_picture(raw_bytes)
    if not isinstance(prepared, tuple):
        reason = _PICTURE_REASON.get(prepared, _PICTURE_REASON["decode"])
        return f"The picture was not read because {reason}."
    mime, data = prepared
    try:
        status, reading, reason = _call_provider("", [(mime, data)], [1])
    finally:
        del data
    if status == "no-key":
        return PICTURES_UNREAD_NO_KEY
    if status != "ok" or not isinstance(reading, dict):
        detail = _failure_because(reason)
        if detail == "the AI call failed":
            return PICTURES_UNREAD
        return f"{PICTURES_UNREAD.rstrip('.')} ({detail})."
    return str(reading.get("answer") or "").strip()


def _pdf_has_vision_page(raw_bytes: bytes) -> bool:
    """True when a page is a picture or a text header sitting on a raster table."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_bytes))
    limit = min(len(reader.pages), _MAX_PICTURE_PAGES)
    for index in range(limit):
        page = reader.pages[index]
        try:
            if _page_needs_vision(page, page.extract_text() or ""):
                return True
        finally:
            del page
    return False


def upload_needs_picture_read(raw_bytes: bytes, filename: str) -> bool:
    """True when an upload has no text layer and has to be read from pictures.

    A corrupt PDF is false so the request can fail immediately. A text PDF is false.
    """
    try:
        raw_bytes, filename = maybe_decompress_gzip(raw_bytes, filename)
    except CatalogueError:
        return False
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_INTAKE_EXTS:
        return True
    if ext != ".pdf":
        return False
    try:
        layer = pdf_text_layer_from_bytes(raw_bytes)
    except Exception:
        return False
    return not layer.strip() or _text_is_thin(layer)


def _reading_unusable(text: str) -> bool:
    """True when the saved text is only an unread-picture sentence.

    A real transcription that also names a failed page is still usable. The failed
    page stays in the warnings so it can be retried.
    """
    body = (text or "").strip()
    if not body:
        return True
    if "[Page " in body or "[Sheet:" in body:
        return False
    if picture_excerpt_is_unread(body):
        return True
    return body.startswith("The file is stored") or body.startswith("The picture was not read")


def excerpt_needs_file_reread(text: str) -> bool:
    """True when a saved preview cannot be trusted as the whole submission.

    Ingest used to keep 2,000 characters, and a vision read used to stop with
    ``Pages 3-4 were not read``. Pull Claims has to open the stored file.
    """
    body = (text or "").strip()
    if not body or _reading_unusable(body):
        return True
    lowered = body.lower()
    if "not read" in lowered and ("page" in lowered or "picture" in lowered):
        return True
    if "text was cut" in lowered or "later text was not read" in lowered:
        return True
    return False


def prefer_full_document_text(stored: str, file_text: str) -> str:
    """Use the file text when the saved excerpt is a truncated prefix or an unread-page note."""
    stored_body = "" if _reading_unusable(stored) else (stored or "").strip()
    file_body = "" if _reading_unusable(file_text) else (file_text or "").strip()
    if not file_body:
        return stored_body
    if not stored_body or excerpt_needs_file_reread(stored or ""):
        if _text_is_thin(file_body) and stored_body and not _reading_unusable(stored_body):
            return stored_body
        return file_body
    if len(file_body) <= len(stored_body) + 40:
        return stored_body
    prefix = stored_body[:160]
    if prefix and file_body.startswith(prefix):
        return file_body
    # Older saves cut the excerpt at 2,000 characters, or a picture reading at 12,000.
    if len(stored_body) in {2_000, 12_000}:
        head = stored_body[:80].strip()
        if head and head in file_body[:800]:
            return file_body
    return stored_body


def _unread_pages_note(text: str) -> str:
    for line in (text or "").splitlines():
        lowered = line.lower()
        if "not read" in lowered and "page" in lowered:
            return " ".join(line.split())
    return ""


def extract_claims_and_exposure_from_text(
    text: str,
    *,
    filename: str,
    default_currency: str = "USD",
    allow_exposure_ai: bool = False,
    allow_ai: bool = False,
) -> tuple[list[ExtractedClaimRow], list[YearlyExposureFactor], str | None, list[str]]:
    """Deterministic claims and exposure from text that is already in memory.

    When ``allow_ai`` is set and a provider key is configured, the platform model
    also extracts claims and yearly exposure, in chunks when the text is long.
    Those rows are merged with the deterministic ones. Premium summary lines are
    not claims. A failed model call is returned or attached as a warning.
    """
    warnings: list[str] = []
    body = (text or "").strip()
    if not body:
        return [], [], None, [f"No stored text for '{filename}'."]
    if _reading_unusable(body):
        return [], [], body, []
    unread = _unread_pages_note(body)
    if unread:
        warnings.append(unread)
    claims = _extract_claims_from_text_lines(body, filename=filename, default_currency=default_currency)
    exposures = _extract_exposure_from_text_lines(body, filename=filename, default_currency=default_currency)
    if allow_ai or allow_exposure_ai:
        ai_claims, ai_exposures, provider_error = _extract_claims_and_exposure_with_ai(
            body,
            filename=filename,
            default_currency=default_currency,
        )
        claims = _merge_claim_rows([*claims, *ai_claims])
        exposures = _merge_yearly_exposures([*exposures, *ai_exposures])
        if provider_error and not claims and not exposures:
            return [], [], provider_error, warnings
        if provider_error:
            warnings.append(provider_error)
    else:
        claims = _merge_claim_rows(claims)
    stamp_source_provenance(claims, exposures, body, filename)
    if not claims and not exposures:
        warnings.append(f"No recognizable claim rows were found in '{filename}'.")
    return claims, exposures, None, warnings


def extract_claims_and_exposure_from_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
    default_currency: str = "USD",
    allow_exposure_ai: bool = False,
    allow_ai: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[ExtractedClaimRow], list[YearlyExposureFactor], str | None, list[str]]:
    """Extract claim rows and yearly exposure from an uploaded file.

    Returns `(claims, exposure_history, error_message, warnings)`. Never invents rows on failure.
    A PDF with a text layer is parsed locally. A scanned or image-only PDF, and a picture,
    are read by the platform AI, one page at a time. An empty text layer is not a failure
    by itself.
    """
    if not raw_bytes:
        return [], [], f"Document '{filename}' is empty.", []

    raw_bytes, filename = maybe_decompress_gzip(raw_bytes, filename)
    ext = Path(filename).suffix.lower()
    warnings: list[str] = []
    use_ai = allow_ai or allow_exposure_ai

    def tell(message: str) -> None:
        if on_progress is not None:
            on_progress(message)

    if ext == ".xls" and not raw_bytes.startswith(b"PK\x03\x04"):
        try:
            raw_bytes = _legacy_xls_to_xlsx_bytes(raw_bytes)
        except Exception as exc:
            return [], [], f"Could not parse Excel file '{filename}': {exc}", []
        ext = ".xlsx"
    elif ext == ".xls":
        ext = ".xlsx"

    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        except Exception as exc:
            return [], [], f"Could not parse Excel file '{filename}': {exc}", []

        all_claims: list[ExtractedClaimRow] = []
        all_exposures: list[YearlyExposureFactor] = []
        marked_lines: list[str] = []
        marked_chars = 0
        try:
            for sheet_name in wb.sheetnames[:MAX_EXCEL_SHEETS]:
                ws = wb[sheet_name]
                sheet_rows: list[list[Any]] = []
                marker = f"[Sheet: {sheet_name}]"
                if marked_chars < MAX_TEXT_CHARS:
                    marked_lines.append(marker)
                    marked_chars += len(marker) + 1
                for row in ws.iter_rows(
                    max_row=MAX_EXCEL_ROWS_PER_SHEET,
                    max_col=MAX_EXCEL_COLS,
                    values_only=True,
                ):
                    if row is not None:
                        vals = list(row)
                        sheet_rows.append(vals)
                        if marked_chars < MAX_TEXT_CHARS:
                            non_empty = [str(v).strip() for v in vals if v is not None and str(v).strip() != ""]
                            if non_empty:
                                line = " | ".join(non_empty[:12])
                                marked_lines.append(line)
                                marked_chars += len(line) + 1
                all_claims.extend(
                    _extract_claims_from_tabular_rows(
                        sheet_rows,
                        filename=filename,
                        default_currency=default_currency,
                    )
                )
                all_exposures.extend(
                    _extract_exposure_from_tabular_rows(
                        sheet_rows,
                        filename=filename,
                        default_currency=default_currency,
                    )
                )
        except Exception as exc:
            return [], [], f"Error reading Excel sheets in '{filename}': {exc}", []
        finally:
            wb.close()

        merged_exposures = _merge_yearly_exposures(all_exposures)
        marked_text = "\n".join(marked_lines)
        if use_ai and marked_text.strip():
            tell("Extracting claims & exposure with AI...")
            ai_claims, ai_exposures, provider_error = _extract_claims_and_exposure_with_ai(
                marked_text,
                filename=filename,
                default_currency=default_currency,
            )
            all_claims = _merge_claim_rows([*all_claims, *ai_claims])
            merged_exposures = _merge_yearly_exposures([*merged_exposures, *ai_exposures])
            if provider_error and not all_claims and not merged_exposures:
                return [], [], provider_error, warnings
            if provider_error:
                warnings.append(provider_error)
        stamp_source_provenance(all_claims, merged_exposures, marked_text, filename)
        if not all_claims and not merged_exposures:
            warnings.append(f"No recognizable claim rows were found in Excel file '{filename}'.")
        return all_claims, merged_exposures, None, warnings

    if ext == ".pdf":
        # Text pages stay local. Picture pages and mixed slides (a text header plus a
        # raster loss table) are vision-read here, including pages after the first 10.
        tell(f"Reading {filename}...")
        try:
            if _pdf_has_vision_page(raw_bytes):
                full_text = pdf_text_from_bytes(raw_bytes)
            else:
                full_text = pdf_text_layer_from_bytes(raw_bytes)
        except Exception as exc:
            return [], [], f"Could not parse PDF '{filename}': {exc}", []
        if _reading_unusable(full_text):
            return [], [], (full_text or "").strip() or f"Could not read PDF '{filename}'.", []
        tell("Extracting claims & exposure with AI...")
        return extract_claims_and_exposure_from_text(
            full_text,
            filename=filename,
            default_currency=default_currency,
            allow_ai=use_ai,
        )

    if ext == ".csv":
        try:
            text = raw_bytes[:MAX_TEXT_CHARS].decode("utf-8-sig", errors="replace")
            rows = [r for r in csv.reader(io.StringIO(text))]
        except Exception as exc:
            return [], [], f"Could not parse CSV '{filename}': {exc}", []
        claims = _extract_claims_from_tabular_rows(rows, filename=filename, default_currency=default_currency)
        if not claims:
            claims = _extract_claims_from_text_lines(text, filename=filename, default_currency=default_currency)
        exposures = _extract_exposure_from_tabular_rows(rows, filename=filename, default_currency=default_currency)
        if use_ai:
            tell("Extracting claims & exposure with AI...")
            ai_claims, ai_exposures, err, ai_warnings = extract_claims_and_exposure_from_text(
                text,
                filename=filename,
                default_currency=default_currency,
                allow_ai=True,
            )
            claims = _merge_claim_rows([*claims, *ai_claims])
            exposures = _merge_yearly_exposures([*exposures, *ai_exposures])
            warnings.extend(ai_warnings)
            if err and not claims and not exposures:
                return [], [], err, warnings
        merged = _merge_yearly_exposures(exposures)
        stamp_source_provenance(claims, merged, text, filename)
        if not claims and not merged:
            warnings.append(f"No recognizable claim rows were found in CSV '{filename}'.")
        return claims, merged, None, warnings

    if ext in (".txt", ".tsv", ".log", ".md"):
        text = raw_bytes[:MAX_TEXT_CHARS].decode("utf-8-sig", errors="replace")
        if use_ai:
            tell("Extracting claims & exposure with AI...")
        return extract_claims_and_exposure_from_text(
            text,
            filename=filename,
            default_currency=default_currency,
            allow_ai=use_ai,
        )

    if ext in IMAGE_INTAKE_EXTS:
        tell(f"Reading {filename}...")
        full_text = image_text_from_bytes(raw_bytes)
        if _reading_unusable(full_text):
            return [], [], (full_text or "").strip() or f"Could not read '{filename}'.", []
        tell("Extracting claims & exposure with AI...")
        return extract_claims_and_exposure_from_text(
            full_text,
            filename=filename,
            default_currency=default_currency,
            allow_ai=use_ai,
        )

    return [], [], f"Unsupported file format '{ext or 'unknown'}' for claims extraction (expected Excel, PDF, CSV, TXT, or an image).", []


def extract_claims_from_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
    default_currency: str = "USD",
) -> tuple[list[ExtractedClaimRow], str | None, list[str]]:
    """Backwards-compatible wrapper returning `(claims, error_message, warnings)`."""
    claims, _exposures, err, warnings = extract_claims_and_exposure_from_bytes(
        raw_bytes,
        filename=filename,
        default_currency=default_currency,
    )
    return claims, err, warnings

