"""Validate uploaded YELT/ELT catalogues before they can change AAL, EP, or ILW results.

A YELT normally omits trials with no loss, so a missing trial id is not treated as
truncation. Trial count must be declared, or every trial from 1 to the highest id
must be present. Loss units must be declared or confirmed; a size check may warn
and never rescales.
"""

from __future__ import annotations

import csv
import gzip
import io
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

MAX_UPLOAD_DECOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 GiB cap against gzip bombs


def maybe_decompress_gzip(raw_bytes: bytes, filename: str = "") -> tuple[bytes, str]:
    """Safely decompress `.gz` / `.csv.gz` uploads with a streaming decompression cap."""
    is_gz_magic = len(raw_bytes) >= 2 and raw_bytes[0] == 0x1F and raw_bytes[1] == 0x8B
    lower = (filename or "").lower()
    if not is_gz_magic and not lower.endswith(".gz"):
        return raw_bytes, filename
    out = io.BytesIO()
    total = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes), mode="rb") as gz:
            while True:
                chunk = gz.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_DECOMPRESSED_BYTES:
                    raise CatalogueError(
                        "Decompressed gzip upload exceeds the 1 GiB safety cap. Upload Parquet or split the catalogue."
                    )
                out.write(chunk)
    except CatalogueError:
        raise
    except Exception as exc:
        raise CatalogueError("Gzip upload could not be decompressed. Verify the .gz file is complete.") from exc
    clean_name = filename[:-3] if lower.endswith(".gz") else filename
    return out.getvalue(), clean_name


def validate_csv_not_truncated(raw_bytes: bytes) -> None:
    """Fast O(tail) check rejecting CSVs cut off mid-field on the final line without loading all rows into Python dicts."""
    if not raw_bytes or not raw_bytes.strip():
        raise CatalogueError("The CSV is empty. Upload a YELT or ELT with a header and at least one data row.")
    if raw_bytes.endswith((b"\n", b"\r")):
        return
    # Inspect just the first line (header) and the last non-empty line
    nl_first = raw_bytes.find(b"\n")
    if nl_first == -1:
        raise CatalogueError("The CSV has a header but no data rows. Upload the full catalogue.")
    header_line = raw_bytes[:nl_first].decode("utf-8-sig", errors="replace").strip()
    last_nl = raw_bytes.rfind(b"\n")
    last_line = raw_bytes[last_nl + 1 :].decode("utf-8-sig", errors="replace")
    if not last_line.strip():
        return
    header_cols = next(csv.reader([header_line]))
    last_cols = next(csv.reader([last_line]))
    if len(last_cols) != len(header_cols):
        raise CatalogueError(
            f"Final CSV row has {len(last_cols)} field(s) but the header has {len(header_cols)}. "
            "The file looks truncated or split. Re-export the full catalogue and upload it again."
        )
    if any(c == "" for c in last_cols):
        raise CatalogueError(
            "Final CSV row looks cut off at the end of the file. "
            "Re-export the full catalogue; a truncated last row is not loaded."
        )

from app.engine.sim_generator import RP_TO_ID

# Stored kernel units: cedent catalogues in $M, industry catalogues in $B.
UNIT_USD = "USD"
UNIT_USD_K = "USD_K"
UNIT_USD_M = "USD_M"
UNIT_USD_B = "USD_B"
ALLOWED_UNITS = {UNIT_USD, UNIT_USD_K, UNIT_USD_M, UNIT_USD_B}

# Warn when a declared $M / $B file looks like raw dollars. Never convert from this.
CEDENT_DOLLAR_SCALE_WARN = 10_000.0
INDUSTRY_DOLLAR_SCALE_WARN = 10_000.0

_UNIT_ALIASES = {
    "usd": UNIT_USD,
    "dollar": UNIT_USD,
    "dollars": UNIT_USD,
    "$": UNIT_USD,
    "usd_k": UNIT_USD_K,
    "usdk": UNIT_USD_K,
    "k": UNIT_USD_K,
    "thousand": UNIT_USD_K,
    "thousands": UNIT_USD_K,
    "$k": UNIT_USD_K,
    "usd_m": UNIT_USD_M,
    "usdm": UNIT_USD_M,
    "m": UNIT_USD_M,
    "million": UNIT_USD_M,
    "millions": UNIT_USD_M,
    "$m": UNIT_USD_M,
    "usd_b": UNIT_USD_B,
    "usdb": UNIT_USD_B,
    "b": UNIT_USD_B,
    "bn": UNIT_USD_B,
    "billion": UNIT_USD_B,
    "billions": UNIT_USD_B,
    "$b": UNIT_USD_B,
}

_HEADER_UNIT = {
    "loss_m": UNIT_USD_M,
    "loss_amount_m": UNIT_USD_M,
    "loss_usd_m": UNIT_USD_M,
    "mean_loss_m": UNIT_USD_M,
    "loss_millions": UNIT_USD_M,
    "loss_usd": UNIT_USD,
    "loss_amount_usd": UNIT_USD,
    "loss_dollars": UNIT_USD,
    "mean_loss_usd": UNIT_USD,
    "loss_k": UNIT_USD_K,
    "loss_usd_k": UNIT_USD_K,
    "loss_amount_k": UNIT_USD_K,
    "mean_loss_k": UNIT_USD_K,
    "mean_loss_usd_k": UNIT_USD_K,
    "loss_b": UNIT_USD_B,
    "loss_bn": UNIT_USD_B,
    "loss_amount_b": UNIT_USD_B,
    "mean_loss_b": UNIT_USD_B,
    "industry_loss_b": UNIT_USD_B,
}

LOSS_COL_ALIASES = {
    "loss_amount",
    "loss",
    "gross_loss",
    "ground_up_loss",
    "gu_loss",
    "amount",
    "loss_m",
    "loss_amount_m",
    "loss_usd_m",
    "loss_millions",
    "loss_usd",
    "loss_amount_usd",
    "loss_dollars",
    "loss_k",
    "loss_usd_k",
    "loss_amount_k",
    "loss_b",
    "loss_bn",
    "loss_amount_b",
    "industry_loss_b",
}

MEAN_COL_ALIASES = {
    "mean_loss",
    "mean",
    "expected_loss",
    "avg_loss",
    "loss_mean",
    "mean_loss_m",
    "mean_loss_usd",
    "mean_loss_k",
    "mean_loss_usd_k",
    "mean_loss_b",
}

TRIAL_COUNT_COLS = {"num_trials", "n_trials", "trial_count", "simulation_years", "n_years"}
UNIT_COLS = {"loss_unit", "loss_units"}


class CatalogueError(ValueError):
    """Rejected catalogue. Message tells the user what is wrong and how to fix it."""


@dataclass
class CatalogueCheck:
    num_trials: int
    loss_unit: str
    losses_stored: list[float]
    warnings: list[str] = field(default_factory=list)
    trial_ids: list[int] = field(default_factory=list)


def normalize_unit(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = str(raw).strip().lower().replace(" ", "_")
    if not key:
        return None
    if key.upper() in ALLOWED_UNITS:
        return key.upper()
    return _UNIT_ALIASES.get(key)


def unit_from_header(col_name: str | None) -> str | None:
    if not col_name:
        return None
    key = re.sub(r"[^a-z0-9]+", "_", col_name.strip().lower()).strip("_")
    return _HEADER_UNIT.get(key)


def resolve_loss_unit(
    *,
    declared: str | None,
    header_unit: str | None,
    column_unit: str | None,
) -> str:
    declared_n = normalize_unit(declared)
    header_n = normalize_unit(header_unit) if header_unit else None
    column_n = normalize_unit(column_unit) if column_unit else None
    found = [u for u in (declared_n, header_n, column_n) if u]
    if not found:
        raise CatalogueError(
            "Loss units are not declared. Confirm whether amounts are dollars, thousands ($K), "
            "millions ($M), or billions ($B) on the upload form, or name the column loss_m / mean_loss_m "
            "(or add a loss_unit column). Amounts are never rescaled from their size."
        )
    if len(set(found)) > 1:
        raise CatalogueError(
            f"Loss unit declarations disagree ({', '.join(sorted(set(found)))}). "
            "Use one unit on the form, the column name, and any loss_unit column."
        )
    return found[0]


def convert_to_stored(amount: float, unit: str, *, industry: bool) -> float:
    """Convert a declared amount into the stored kernel unit. Never infers unit from size."""
    if industry:
        if unit == UNIT_USD_B:
            return amount
        if unit == UNIT_USD_M:
            return amount / 1_000.0
        if unit == UNIT_USD_K:
            return amount / 1_000_000.0
        if unit == UNIT_USD:
            return amount / 1_000_000_000.0
    else:
        if unit == UNIT_USD_M:
            return amount
        if unit == UNIT_USD_K:
            return amount / 1_000.0
        if unit == UNIT_USD:
            return amount / 1_000_000.0
        if unit == UNIT_USD_B:
            return amount * 1_000.0
    raise CatalogueError(f"Unknown loss unit '{unit}'. Use dollars, $K, $M, or $B.")


def size_warning(losses: Iterable[float], unit: str, *, industry: bool) -> str | None:
    if hasattr(losses, "size") and hasattr(losses, "__array__"):
        import numpy as np

        arr = np.asarray(losses, dtype=np.float64)
        if arr.size == 0:
            return None
        peak = float(np.max(np.abs(arr)))
    else:
        vals = [float(v) for v in losses]
        if not vals:
            return None
        peak = max(abs(v) for v in vals)
    stored_unit = UNIT_USD_B if industry else UNIT_USD_M
    threshold = INDUSTRY_DOLLAR_SCALE_WARN if industry else CEDENT_DOLLAR_SCALE_WARN
    if unit == stored_unit and peak >= threshold:
        shown = "$B" if industry else "$M"
        return (
            f"Largest loss is {peak:,.4g} {shown}, which is unusually large for a declared {shown} catalogue. "
            "If the file is in dollars, re-upload with unit dollars. Amounts were not rescaled."
        )
    if unit == UNIT_USD and peak < 1_000 and peak > 0:
        return (
            f"Largest loss is {peak:,.4g} dollars. If the file is already in millions, re-upload with unit $M. "
            "Amounts were not rescaled."
        )
    return None


def parse_csv_rows(raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """Parse a CSV and reject a truncated last row or ragged records."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    if not text.strip():
        raise CatalogueError("The CSV is empty. Upload a YELT or ELT with a header and at least one data row.")
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise CatalogueError("The CSV is empty. Upload a YELT or ELT with a header and at least one data row.") from exc
    header = [h.strip() for h in header]
    if not header or all(not h for h in header):
        raise CatalogueError("The CSV header is missing. Add column names such as trial_id, event_id, day_of_year, and loss_m.")
    width = len(header)
    rows: list[dict[str, str]] = []
    last_line = 1
    for line_no, raw in enumerate(reader, start=2):
        last_line = line_no
        if not raw or all(not str(c).strip() for c in raw):
            continue
        if len(raw) != width:
            raise CatalogueError(
                f"CSV row {line_no} has {len(raw)} field(s) but the header has {width}. "
                "The file looks truncated or split. Re-export the full catalogue and upload it again."
            )
        rows.append({header[i]: raw[i] for i in range(width)})
    if not rows:
        raise CatalogueError("The CSV has a header but no data rows. Upload the full catalogue.")
    # A file cut mid-line often leaves a short last record; csv still returns it.
    if text and not text.endswith(("\n", "\r")):
        last = rows[-1]
        if any(v == "" for v in last.values()):
            raise CatalogueError(
                f"CSV row {last_line} looks cut off at the end of the file. "
                "Re-export the full catalogue; a truncated last row is not loaded."
            )
    return header, rows


def _norm_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def polars_series_to_u64(series: Any, *, label: str) -> Any:
    """Convert a Polars Series of EventIDs to exact contiguous `np.uint64` without Float64 precision loss."""
    import numpy as np
    import polars as pl

    if series.null_count() > 0:
        raise CatalogueError(f"{label} contains blank or null EventID values.")
    dt = series.dtype
    if dt == pl.UInt64 or dt in (pl.UInt32, pl.UInt16, pl.UInt8):
        return np.ascontiguousarray(series.cast(pl.UInt64, strict=True).to_numpy(), dtype=np.uint64)
    if dt in (pl.Int64, pl.Int32, pl.Int16, pl.Int8, pl.Int128):
        if bool((series < 0).any()):
            raise CatalogueError(f"{label} contains negative EventID values.")
        return np.ascontiguousarray(series.cast(pl.UInt64, strict=True).to_numpy(), dtype=np.uint64)
    if dt in (pl.Utf8, pl.String):
        cleaned = series.str.strip_chars().str.replace(r"^(\d+)\.0+$", "$1")
        if cleaned.null_count() > 0 or bool((cleaned == "").any()):
            raise CatalogueError(f"{label} contains blank EventID values.")
        try:
            u64 = cleaned.cast(pl.UInt64, strict=True)
        except Exception as exc:
            raise CatalogueError(f"{label} contains non-integer, negative, or out-of-range EventID values.") from exc
        return np.ascontiguousarray(u64.to_numpy(), dtype=np.uint64)
    if dt in (pl.Float64, pl.Float32):
        arr = series.cast(pl.Float64).to_numpy()
        if np.any(~np.isfinite(arr)) or np.any(arr < 0) or np.any(np.floor(arr) != arr):
            raise CatalogueError(f"{label} contains non-integer, NaN, or negative EventID values.")
        if np.any(arr > float(1 << 53)):
            raise CatalogueError(
                f"{label} contains floating-point EventIDs above 2^53; export EventID as integer/string."
            )
        return np.ascontiguousarray(arr.astype(np.uint64), dtype=np.uint64)
    try:
        u64 = series.cast(pl.UInt64, strict=True)
        return np.ascontiguousarray(u64.to_numpy(), dtype=np.uint64)
    except Exception as exc:
        raise CatalogueError(f"{label} EventID column could not be parsed as unsigned 64-bit integers.") from exc


def peek_csv_event_col_override(raw_csv: bytes, candidates: set[str], explicit_col: str = "") -> dict[str, Any]:
    """Return `{event_col_header: pl.Utf8}` so Polars CSV reader never infers >i64::MAX EventIDs as Float64."""
    import polars as pl

    nl = raw_csv.find(b"\n")
    first_line = (raw_csv[:nl] if nl != -1 else raw_csv[:16_384]).decode("utf-8-sig", errors="replace")
    try:
        raw_headers = next(csv.reader([first_line]))
    except Exception:
        return {}
    overrides: dict[str, Any] = {}
    exp_clean = (explicit_col or "").strip()
    for raw_h in raw_headers:
        stripped = raw_h.strip()
        if (exp_clean and stripped == exp_clean) or (_norm_col(stripped) in candidates):
            overrides[raw_h] = pl.Utf8
    return overrides


def find_named_col(header: Iterable[str], candidates: set[str]) -> str | None:
    mapping = {_norm_col(h): h for h in header if h and str(h).strip()}
    for cand in candidates:
        if cand in mapping:
            return mapping[cand]
    return None


def declared_trial_count_from_rows(rows: list[dict[str, str]], header: list[str]) -> int | None:
    col = find_named_col(header, TRIAL_COUNT_COLS)
    if not col:
        return None
    values: set[int] = set()
    for i, row in enumerate(rows, start=2):
        raw = (row.get(col) or "").strip()
        if not raw:
            raise CatalogueError(
                f"CSV row {i} has an empty {col}. Put the catalogue trial count on every row, or drop the column and declare the count on the upload form."
            )
        try:
            values.add(int(float(raw)))
        except ValueError as exc:
            raise CatalogueError(f"CSV row {i} has a non-numeric {col} '{raw}'.") from exc
    if len(values) != 1:
        raise CatalogueError(
            f"Column {col} has more than one trial count ({', '.join(str(v) for v in sorted(values)[:6])}). "
            "Use one catalogue length for the whole file."
        )
    n = values.pop()
    if n < 1:
        raise CatalogueError(f"Declared trial count {n} must be at least 1.")
    return n


def declared_unit_from_rows(rows: list[dict[str, str]], header: list[str]) -> str | None:
    col = find_named_col(header, UNIT_COLS)
    if not col:
        return None
    values: set[str] = set()
    for i, row in enumerate(rows, start=2):
        raw = (row.get(col) or "").strip()
        unit = normalize_unit(raw)
        if not unit:
            raise CatalogueError(
                f"CSV row {i} has an unknown loss unit '{raw}'. Use dollars, USD_K, USD_M, or USD_B."
            )
        values.add(unit)
    if len(values) != 1:
        raise CatalogueError("Column loss_unit has more than one unit. Use one unit for the whole file.")
    return values.pop()


def resolve_num_trials(
    *,
    declared: int | None,
    trial_ids: Iterable[int],
    max_allowed: int = 1_000_000,
) -> int:
    ids = [int(t) for t in trial_ids]
    if not ids:
        raise CatalogueError("The catalogue has no trial ids. Upload a YELT with trial_id values starting at 1.")
    lo = min(ids)
    hi = max(ids)
    if lo < 1:
        raise CatalogueError("trial_id values must start at 1. Re-export the catalogue with 1-based simulation years.")
    if hi > max_allowed:
        raise CatalogueError(
            f"trial_id ({hi:,}) exceeds the maximum allowed num_trials ({max_allowed:,})."
        )
    unique = set(ids)
    dense = unique == set(range(1, hi + 1))
    if declared is None:
        if dense:
            return hi
        raise CatalogueError(
            f"This YELT omits some trial ids (highest trial_id is {hi:,}, and not every year from 1 to {hi:,} is present). "
            "A missing trial usually means that year had no loss, so the trial count cannot be inferred. "
            "Declare the catalogue trial count on the upload form or add a num_trials column. "
            "Missing years are then stored as years with no loss."
        )
    n = int(declared)
    if n < 1 or n > max_allowed:
        raise CatalogueError(f"num_trials ({n}) must be between 1 and {max_allowed:,}.")
    if hi > n:
        raise CatalogueError(
            f"trial_id {hi:,} is above the declared trial count ({n:,}). "
            "Raise the declared trial count to the catalogue length, or remove rows past that year."
        )
    return n


def require_finite_non_negative(amount: float, *, row_label: str) -> float:
    if not math.isfinite(amount):
        raise CatalogueError(
            f"{row_label} is not a finite number. Replace blank, NaN, or infinite losses and upload again."
        )
    if amount < 0:
        raise CatalogueError(
            f"{row_label} is negative ({amount}). Catastrophe catalogues store ground-up losses as zero or positive. "
            "Remove recoveries or sign flips and upload again."
        )
    return amount


_VENDOR_RP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,62}$")


def require_known_region_peril(code: str, *, row_label: str) -> str:
    """Accept house codes and vendor region-peril keys such as US-HI-WS.

    Blank codes are rejected. A vendor key is stored as given and is not mapped
    onto US-FL-WS. House REGION_PERILS remains the synthetic book catalogue.
    A key must have a region part and a peril part (GULF-WS, not GULF).
    """
    key = (code or "").strip()
    if not key:
        raise CatalogueError(
            f"{row_label} has no region-peril code. Add a region_peril_key such as US-FL-WS or US-HI-WS, "
            "or declare the region and peril on the upload. Blank codes are not mapped to US-FL-WS."
        )
    if key in RP_TO_ID:
        return key
    if _VENDOR_RP.match(key):
        # Every key is REGION-PERIL. The part after the last hyphen is the peril. A key
        # with no peril part (GULF) cannot be listed as a loss file, picked in a filter,
        # given an uplift or matched to a vendor by peril, so it is turned away here
        # instead of being stored and then priced only under ALL.
        region, _, peril = key.rpartition("-")
        if not region.strip("-") or not peril:
            raise CatalogueError(
                f"{row_label} has region-peril code '{key}' with no peril part. "
                f"Write it as REGION-PERIL, for example {key.strip('-') or 'GULF'}-WS, and upload again. "
                "A code without a peril cannot be listed or filtered."
            )
        return key
    raise CatalogueError(
        f"{row_label} has an unusable region-peril code '{key}'. "
        "Use letters, digits, and - _ . / only. Blank codes are not priced as Florida wind."
    )


def check_yelt_arrays(
    *,
    trial_ids: list[int],
    losses: list[float],
    days: list[int] | None,
    region_perils: list[str] | None,
    declared_trials: int | None,
    declared_unit: str | None,
    header_unit: str | None,
    column_unit: str | None,
    industry: bool,
) -> CatalogueCheck:
    unit = resolve_loss_unit(declared=declared_unit, header_unit=header_unit, column_unit=column_unit)
    num_trials = resolve_num_trials(declared=declared_trials, trial_ids=trial_ids)
    stored: list[float] = []
    for i, raw in enumerate(losses):
        amount = require_finite_non_negative(float(raw), row_label=f"Loss on row {i + 1}")
        stored.append(convert_to_stored(amount, unit, industry=industry))
    if days is not None:
        for i, day in enumerate(days):
            if int(day) < 1 or int(day) > 366:
                raise CatalogueError(f"day_of_year on row {i + 1} must be between 1 and 366.")
    if region_perils is not None:
        for i, code in enumerate(region_perils):
            require_known_region_peril(code, row_label=f"Row {i + 1}")
    warnings: list[str] = []
    warn = size_warning(losses, unit, industry=industry)
    if warn:
        warnings.append(warn)
    return CatalogueCheck(
        num_trials=num_trials,
        loss_unit=unit,
        losses_stored=stored,
        warnings=warnings,
        trial_ids=list(trial_ids),
    )


def check_elt_rows(
    rows: list[Any],
    *,
    declared_unit: str | None,
    header_unit: str | None,
    industry: bool,
    declared_region_peril: str | None = None,
) -> tuple[str, list[str]]:
    unit = resolve_loss_unit(declared=declared_unit, header_unit=header_unit, column_unit=None)
    warnings: list[str] = []
    means: list[float] = []
    for i, row in enumerate(rows, start=1):
        key = getattr(row, "region_peril_key", None) or (row.get("region_peril_key") if isinstance(row, dict) else None)
        if declared_region_peril:
            require_known_region_peril(declared_region_peril, row_label="Declared region-peril")
            if key and str(key).strip() and str(key).strip() != declared_region_peril:
                require_known_region_peril(str(key), row_label=f"ELT row {i}")
        else:
            require_known_region_peril(str(key or ""), row_label=f"ELT row {i}")
        mean = getattr(row, "mean_loss", None)
        if mean is None and isinstance(row, dict):
            mean = row.get("mean_loss")
        amount = require_finite_non_negative(float(mean), row_label=f"ELT mean loss on row {i}")
        means.append(amount)
        for attr, label in (("sd_indep", "sd_indep"), ("sd_corr", "sd_corr")):
            sd = getattr(row, attr, None)
            if sd is None and isinstance(row, dict):
                sd = row.get(attr)
            if sd is None:
                continue
            require_finite_non_negative(float(sd), row_label=f"ELT {label} on row {i}")
        mx = getattr(row, "max_loss", None)
        if mx is None and isinstance(row, dict):
            mx = row.get("max_loss")
        if mx is not None:
            require_finite_non_negative(float(mx), row_label=f"ELT max_loss on row {i}")
    warn = size_warning(means, unit, industry=industry)
    if warn:
        warnings.append(warn)
    return unit, warnings


def convert_elt_row_units(row: Any, unit: str, *, industry: bool) -> None:
    row.mean_loss = convert_to_stored(float(row.mean_loss), unit, industry=industry)
    row.sd_indep = convert_to_stored(float(row.sd_indep or 0.0), unit, industry=industry)
    row.sd_corr = convert_to_stored(float(row.sd_corr or 0.0), unit, industry=industry)
    if row.max_loss is not None:
        row.max_loss = convert_to_stored(float(row.max_loss), unit, industry=industry)
