"""RMS RDM & Touchstone Results Database direct-pull connector and area-level Arrow ingest.

Enterprise reinsurance desks typically pull loss outputs straight from their internal
Moody's RMS RDM (SQL Server) or Verisk Touchstone Results DB at native Area/State
granularity rather than exporting and uploading CSVs manually.

Design invariants:
- Schema-driven & customer-overrideable: default table/column identifiers follow standard
  RiskLink RDM conventions (`rdm_anls`, `rdm_elt`, `rdm_plt`, `rdm_event`, `rdm_area`) and
  can be overridden in Settings (`rms_rdm_schema_overrides`) as soon as a carrier's exact
  RDM schema documentation is supplied — zero code changes required.
- Strict SQL identifier validation (`^[A-Za-z_][A-Za-z0-9_]{0,63}$` per part, max 2 parts
  `schema.table` for tables and 1 part for columns, no brackets or SQL keywords) plus
  parameterized values prevent SQL injection across every generated query.
- Columnar Arrow/NumPy ingest (`ingest_rdm_elt_table`, `ingest_rdm_plt_table`) preserves
  raw Area/State keys (`US-TX-EQ`, `US-LA-WS`, ...) on disk so the firm's Region Mapping
  Taxonomy aggregates multi-state events dynamically with zero cat-model reruns.
- Supports both HD-model PLTs (period-simulated losses) and DLM ELTs (simulated via the
  compiled Rust Rayon Beta kernel with shared `(trial, EventId, z_corr)` across areas,
  optional non-seasonal uniform days for EQ, and optional reconciliation against an `ALL`
  portfolio ELT so `sum(area_losses) == exact_ALL_loss`).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from typing import Any, Literal

import numpy as np
import pyarrow as pa

from app.db.database import get_session
from app.engine.elt_simulator import (
    VENDOR_ELT_TRIALS,
    elt_content_seed,
    elt_input_warnings,
    reconcile_area_yelt_to_portfolio_all,
    repeat_days_for,
    simulate_elt_arrays_to_yelt,
)
from app.engine.sim_generator import YeltTable
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep
from app.models.enums import SimSetFormat
from app.models.phase1 import SimSetDetail
from app.services.event_rates import join_event_rates_with_day_source, store_event_rate_arrays
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.loss_catalogue import (
    CatalogueError,
    convert_to_stored,
    require_known_region_peril,
    resolve_loss_unit,
    resolve_num_trials,
)
from app.services.loss_files import files_from_keys
from app.services.region_taxonomy import (
    RegionMappingPreviewRequest,
    load_region_taxonomy,
    preview_region_mapping,
)

_SQL_PART_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_FORBIDDEN_SQL_KEYWORDS = frozenset({
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "EXEC",
    "EXECUTE",
    "UNION",
    "WHERE",
    "FROM",
    "JOIN",
    "CREATE",
    "TRUNCATE",
    "GRANT",
    "REVOKE",
    "OPENROWSET",
    "OPENDATASOURCE",
    "XP_CMDSHELL",
})

ALLOWED_RDM_ODBC_DRIVERS = frozenset({
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "ODBC Driver 13 for SQL Server",
    "SQL Server",
    "FreeTDS",
})

_SEASONAL_PERILS = frozenset({"WS", "CS", "SCS", "WT", "WF", "FL"})


def validate_odbc_driver(driver: str) -> str:
    clean = (driver or "").strip() or "ODBC Driver 18 for SQL Server"
    if clean not in ALLOWED_RDM_ODBC_DRIVERS:
        raise ValueError(
            f"Unsupported ODBC driver '{driver}'. Allowed drivers: {', '.join(sorted(ALLOWED_RDM_ODBC_DRIVERS))}."
        )
    return clean


def validate_sql_identifier(value: str, *, field_name: str, allow_schema: bool | None = None) -> str:
    """Validate SQL table/column identifiers strictly without brackets or cross-DB 3-part names."""
    clean = (value or "").strip()
    if not clean:
        raise ValueError(f"Invalid SQL identifier for {field_name}: empty value.")
    is_table = allow_schema if allow_schema is not None else field_name.endswith("_table")
    parts = clean.split(".")
    max_parts = 2 if is_table else 1
    if len(parts) > max_parts:
        raise ValueError(
            f"Invalid SQL identifier for {field_name}: '{value}'. "
            f"{'Use table or schema.table (max 2 parts).' if is_table else 'Column identifiers cannot contain dots.'}"
        )
    for part in parts:
        if not _SQL_PART_RE.match(part) or part.upper() in _FORBIDDEN_SQL_KEYWORDS:
            raise ValueError(
                f"Invalid SQL identifier for {field_name}: '{value}'. "
                "Use unquoted ASCII letters, digits, and underscores only (no brackets, quotes, spaces, or SQL keywords)."
            )
    return ".".join(parts)


class RdmSchemaMapping(CamelModel):
    """Configurable table/column mapping for an internal RMS RDM (SQL Server)."""

    analyses_table: str = "rdm_anls"
    elt_table: str = "rdm_elt"
    plt_table: str = "rdm_plt"
    event_rate_table: str = "rdm_event"
    area_lookup_table: str = "rdm_area"
    analysis_id_col: str = "ANLSID"
    event_id_col: str = "EVENTID"
    period_id_col: str = "PERIODID"
    day_col: str = "EVENTDATE"
    perspective_col: str = "PERSPCODE"
    area_col: str = "AREACODE"
    peril_col: str = "PERILCODE"
    mean_loss_col: str = "MEANLOSS"
    loss_col: str = "LOSS"
    sd_indep_col: str = "STDDEVI"
    sd_corr_col: str = "STDDEVC"
    exposure_col: str = "EXPVALUE"
    rate_col: str = "RATE"

    @classmethod
    def from_overrides(cls, overrides: dict[str, str] | None = None) -> "RdmSchemaMapping":
        base = cls()
        if not overrides:
            return base
        alias_map = {
            "analysesTable": "analyses_table",
            "eltTable": "elt_table",
            "pltTable": "plt_table",
            "eventRateTable": "event_rate_table",
            "areaLookupTable": "area_lookup_table",
            "analysisIdCol": "analysis_id_col",
            "eventIdCol": "event_id_col",
            "periodIdCol": "period_id_col",
            "dayCol": "day_col",
            "perspectiveCol": "perspective_col",
            "areaCol": "area_col",
            "perilCol": "peril_col",
            "meanLossCol": "mean_loss_col",
            "lossCol": "loss_col",
            "sdIndepCol": "sd_indep_col",
            "sdCorrCol": "sd_corr_col",
            "exposureCol": "exposure_col",
            "rateCol": "rate_col",
        }
        updates: dict[str, str] = {}
        valid_fields = set(cls.model_fields.keys())
        for raw_k, raw_v in overrides.items():
            key = alias_map.get(str(raw_k).strip(), str(raw_k).strip())
            if key not in valid_fields:
                raise ValueError(f"Unknown RDM schema override key '{raw_k}'.")
            updates[key] = validate_sql_identifier(str(raw_v), field_name=key)
        merged = base.model_copy(update=updates)
        for fname in valid_fields:
            validate_sql_identifier(str(getattr(merged, fname)), field_name=fname)
        return merged


class RdmPullRequest(CamelModel):
    analysis_id: int
    name: str = ""
    event_catalog_id: str = "RMS_RDM_CATALOG"
    peril: str = "EQ"
    country: str = "US"
    perspective: Literal["GU", "GR", "RL", "RP", "PF", "SS"] = "RL"
    table_kind: Literal["ELT", "PLT"] = "ELT"
    granularity: Literal["AREA", "STATE", "CRESTA", "PORTFOLIO"] = "STATE"
    loss_unit: Literal["USD", "USD_K", "USD_M", "USD_B"] = "USD"
    # Currency of the RDM losses. Left out, the table is recorded as "currency not stated".
    currency: str | None = None
    num_trials: int = VENDOR_ELT_TRIALS
    assign_non_seasonal_days: bool | None = None
    reconcile_area_to_all: bool = False
    dry_run: bool = False
    schema_overrides: dict[str, str] | None = None


def effective_assign_non_seasonal_days(req: RdmPullRequest) -> bool:
    """Resolve non-seasonal day assignment (module function so Cython 3 + Pydantic v2 stay 100% compatible)."""
    if req.assign_non_seasonal_days is not None:
        return bool(req.assign_non_seasonal_days)
    return (req.peril or "").strip().upper() not in _SEASONAL_PERILS


class RdmSchemaStatusResponse(CamelModel):
    configured: bool
    host: str = ""
    database: str = ""
    auth_mode: str = "KERBEROS_AD"
    default_perspective: str = "RL"
    default_granularity: str = "STATE"
    schema_mapping: RdmSchemaMapping
    sample_queries: dict[str, str]
    region_taxonomy_active: bool = False


def build_rdm_elt_query(schema: RdmSchemaMapping, *, include_area: bool = True) -> str:
    """Parameterized SQL Server query extracting area-level or portfolio-level ELT from RDM."""
    area_select = f", e.{schema.area_col} AS area_code" if include_area else ""
    area_filter = (
        f" AND e.{schema.area_col} IS NOT NULL AND UPPER(LTRIM(RTRIM(e.{schema.area_col}))) NOT IN ('ALL', '')"
        if include_area
        else f" AND UPPER(LTRIM(RTRIM(e.{schema.area_col}))) = 'ALL'"
    )
    return (
        f"SELECT e.{schema.event_id_col} AS event_id, "
        f"e.{schema.mean_loss_col} AS mean_loss, "
        f"e.{schema.sd_indep_col} AS sd_indep, "
        f"e.{schema.sd_corr_col} AS sd_corr, "
        f"e.{schema.exposure_col} AS exposure"
        f"{area_select} "
        f"FROM {schema.elt_table} AS e "
        f"WHERE e.{schema.analysis_id_col} = :analysis_id "
        f"AND e.{schema.perspective_col} = :perspective"
        f"{area_filter}"
    )


def build_rdm_plt_query(schema: RdmSchemaMapping, *, include_area: bool = True) -> str:
    """Parameterized SQL Server query extracting area-level or portfolio-level PLT from RDM."""
    area_select = f", p.{schema.area_col} AS area_code" if include_area else ""
    area_filter = (
        f" AND p.{schema.area_col} IS NOT NULL AND UPPER(LTRIM(RTRIM(p.{schema.area_col}))) NOT IN ('ALL', '')"
        if include_area
        else f" AND UPPER(LTRIM(RTRIM(p.{schema.area_col}))) = 'ALL'"
    )
    day_expr = (
        f"DATEPART(dayofyear, p.{schema.day_col})"
        if "DATE" in schema.day_col.upper()
        else f"p.{schema.day_col}"
    )
    return (
        f"SELECT p.{schema.period_id_col} AS trial_id, "
        f"p.{schema.event_id_col} AS event_id, "
        f"{day_expr} AS day_of_year, "
        f"p.{schema.loss_col} AS loss"
        f"{area_select} "
        f"FROM {schema.plt_table} AS p "
        f"WHERE p.{schema.analysis_id_col} = :analysis_id "
        f"AND p.{schema.perspective_col} = :perspective"
        f"{area_filter}"
    )


def build_rdm_rate_query(schema: RdmSchemaMapping, *, include_day: bool = False) -> str:
    if include_day and schema.day_col:
        day_expr = (
            f"DATEPART(dayofyear, r.{schema.day_col})"
            if "DATE" in schema.day_col.upper()
            else f"r.{schema.day_col}"
        )
        return (
            f"SELECT r.{schema.event_id_col} AS event_id, "
            f"r.{schema.rate_col} AS rate, "
            f"{day_expr} AS day_of_year "
            f"FROM {schema.event_rate_table} AS r"
        )
    return (
        f"SELECT r.{schema.event_id_col} AS event_id, "
        f"r.{schema.rate_col} AS rate "
        f"FROM {schema.event_rate_table} AS r"
    )


def _normalize_area_peril_key(area_raw: str, peril: str, *, default_country: str = "US") -> str:
    p = (peril or "").strip().upper()
    if p == "SCS":
        p = "CS"
    a = re.sub(r"[^A-Za-z0-9_-]+", "-", (area_raw or "").strip().upper()).strip("-")
    if not a:
        a = f"{default_country}-ALL"
    elif "-" not in a and len(a) == 2 and a.isalpha() and default_country:
        a = f"{default_country}-{a}"
    if p and not a.endswith(f"-{p}"):
        key = f"{a}-{p}"
    else:
        key = a
    return require_known_region_peril(key, row_label="RDM area-peril")


def _arrow_col_float(tbl: pa.Table, name: str, *, default: float = 0.0) -> np.ndarray:
    if name not in tbl.column_names:
        return np.full(tbl.num_rows, default, dtype=np.float64)
    col = tbl[name].to_numpy(zero_copy_only=False)
    arr = np.asarray(col, dtype=np.float64)
    return np.nan_to_num(arr, nan=default, posinf=np.inf, neginf=-np.inf)


def ingest_rdm_elt_table(
    *,
    sim_store: Any,
    lineage: LineageRegistry,
    elt_table: pa.Table,
    name: str,
    event_catalog_id: str,
    peril: str,
    loss_unit: str = "USD",
    currency: str | None = None,
    vendor: str = "RMS",
    rate_table: pa.Table | None = None,
    all_elt_table: pa.Table | None = None,
    allow_non_seasonal_days: bool = True,
    default_country: str = "US",
    num_trials: int = VENDOR_ELT_TRIALS,
    seed: int = 42,
) -> SimSetDetail:
    """Ingest a columnar PyArrow ELT (optionally area/state-level) directly through Rust Rayon.

    If ``rate_table`` is provided, stores its `(event_id, rate[, day_of_year])` arrays under
    ``event_catalog_id`` before joining. If ``all_elt_table`` is provided alongside an
    area-level ELT, simulates both on the exact same shared occurrence catalog and reconciles
    area losses so `sum(areas) == exact portfolio ALL` on every `(trial_id, event_id)`.
    """
    if elt_table.num_rows == 0:
        raise CatalogueError("RDM ELT result set is empty.")
    # The RDM currency as typed on the pull. Left out, it is recorded as not stated. Never a silent USD.
    from app.services.currency import resolve_loss_file_currency

    try:
        currency, _ccy_notes = resolve_loss_file_currency(currency, None, what=f"'{name}'")
    except ValueError as exc:
        raise CatalogueError(str(exc)) from exc

    unit = resolve_loss_unit(declared=loss_unit, header_unit=None, column_unit=None)
    scale = convert_to_stored(1.0, unit, industry=False)

    if rate_table is not None and rate_table.num_rows > 0:
        r_ev = np.asarray(rate_table["event_id"].to_numpy(zero_copy_only=False), dtype=np.uint64)
        r_rt = np.asarray(rate_table["rate"].to_numpy(zero_copy_only=False), dtype=np.float64)
        r_dy = (
            np.asarray(rate_table["day_of_year"].to_numpy(zero_copy_only=False), dtype=np.int16)
            if "day_of_year" in rate_table.column_names
            else None
        )
        store_event_rate_arrays(
            catalog_id=event_catalog_id,
            event_ids=r_ev,
            rates=r_rt,
            days=r_dy,
            vendor=vendor,
        )

    ev_arr = np.ascontiguousarray(elt_table["event_id"].to_numpy(zero_copy_only=False), dtype=np.uint64)
    mean_raw = _arrow_col_float(elt_table, "mean_loss", default=-1.0)
    if np.any(~np.isfinite(mean_raw)) or np.any(mean_raw < 0.0):
        raise CatalogueError("RDM ELT contains negative or non-finite mean_loss values.")
    mean_arr = np.ascontiguousarray(mean_raw * scale, dtype=np.float64)
    sdi_arr = np.ascontiguousarray(_arrow_col_float(elt_table, "sd_indep", default=0.0) * scale, dtype=np.float64)
    sdc_arr = np.ascontiguousarray(_arrow_col_float(elt_table, "sd_corr", default=0.0) * scale, dtype=np.float64)
    cap_arr = np.ascontiguousarray(_arrow_col_float(elt_table, "exposure", default=0.0) * scale, dtype=np.float64)
    rate_arr = np.ascontiguousarray(_arrow_col_float(elt_table, "rate", default=0.0), dtype=np.float64)
    dy_arr = (
        np.ascontiguousarray(elt_table["day_of_year"].to_numpy(zero_copy_only=False), dtype=np.uint16)
        if "day_of_year" in elt_table.column_names
        else np.zeros(elt_table.num_rows, dtype=np.uint16)
    )

    if "region_peril_key" in elt_table.column_names:
        raw_keys_col = [str(v or "").strip() for v in elt_table["region_peril_key"].to_pylist()]
        key_list: list[str] = []
        key_map: dict[str, int] = {}
        rp_idx: list[int] = []
        for k in raw_keys_col:
            ck = require_known_region_peril(k, row_label="RDM region_peril_key")
            if ck not in key_map:
                key_map[ck] = len(key_list)
                key_list.append(ck)
            rp_idx.append(key_map[ck])
        rp_ids = np.array(rp_idx, dtype=np.int32)
    elif "area_code" in elt_table.column_names:
        raw_areas = [str(v or "").strip() for v in elt_table["area_code"].to_pylist()]
        key_list = []
        key_map = {}
        rp_idx = []
        for a in raw_areas:
            ck = _normalize_area_peril_key(a, peril, default_country=default_country)
            if ck not in key_map:
                key_map[ck] = len(key_list)
                key_list.append(ck)
            rp_idx.append(key_map[ck])
        rp_ids = np.array(rp_idx, dtype=np.int32)
    else:
        ck = _normalize_area_peril_key(f"{default_country}-ALL", peril, default_country=default_country)
        key_list = [ck]
        rp_ids = np.zeros(elt_table.num_rows, dtype=np.int32)

    rate_arr, dy_arr, made_up_days = join_event_rates_with_day_source(
        ev_arr,
        rate_arr,
        dy_arr,
        catalog_id=event_catalog_id,
        require_vendor_day=True,
        allow_non_seasonal_days=allow_non_seasonal_days,
    )

    if not 1 <= int(num_trials) <= 1_000_000:
        raise CatalogueError("numTrials must be between 1 and 1,000,000.")
    eff_trials = int(num_trials)

    sim_id = f"sim-rdm-{uuid.uuid4().hex[:8]}"
    # The per-deal seed comes from the ELT itself, so the same pull always gives the same losses.
    deal_seed = elt_content_seed(
        event_catalog_id=event_catalog_id,
        seed=seed,
        num_trials=eff_trials,
        event_ids=ev_arr,
        annual_rates=rate_arr,
        mean_losses=mean_arr,
        sd_indep=sdi_arr,
        sd_corr=sdc_arr,
        max_losses=cap_arr,
        days=dy_arr,
        rp_ids=rp_ids,
        region_peril_keys=key_list,
    )
    elt_warnings, elt_report = elt_input_warnings(
        event_ids=ev_arr,
        annual_rates=rate_arr,
        mean_losses=mean_arr,
        sd_indep=sdi_arr,
        sd_corr=sdc_arr,
        max_losses=cap_arr,
        rp_ids=rp_ids,
        region_peril_keys=key_list,
        unit_scale=scale,
        unit=unit,
    )
    table, theoretical_aal = simulate_elt_arrays_to_yelt(
        sim_set_id=sim_id,
        name=name,
        event_catalog_id=event_catalog_id,
        event_ids=ev_arr,
        annual_rates=rate_arr,
        mean_losses=mean_arr,
        sd_indep=sdi_arr,
        sd_corr=sdc_arr,
        max_losses=cap_arr,
        days=dy_arr,
        rp_ids=rp_ids,
        region_peril_keys=key_list,
        num_trials=eff_trials,
        currency=currency,
        seed=seed,
        deal_seed=deal_seed,
        allow_non_seasonal_days=allow_non_seasonal_days,
        repeat_days=repeat_days_for(allow_non_seasonal_days),
        assigned_days=made_up_days,
    )

    if all_elt_table is not None and all_elt_table.num_rows > 0:
        all_ev = np.ascontiguousarray(all_elt_table["event_id"].to_numpy(zero_copy_only=False), dtype=np.uint64)
        all_mean = np.ascontiguousarray(_arrow_col_float(all_elt_table, "mean_loss", default=0.0) * scale, dtype=np.float64)
        all_sdi = np.ascontiguousarray(_arrow_col_float(all_elt_table, "sd_indep", default=0.0) * scale, dtype=np.float64)
        all_sdc = np.ascontiguousarray(_arrow_col_float(all_elt_table, "sd_corr", default=0.0) * scale, dtype=np.float64)
        all_cap = np.ascontiguousarray(_arrow_col_float(all_elt_table, "exposure", default=0.0) * scale, dtype=np.float64)
        all_rt = np.ascontiguousarray(_arrow_col_float(all_elt_table, "rate", default=0.0), dtype=np.float64)
        all_dy = (
            np.ascontiguousarray(all_elt_table["day_of_year"].to_numpy(zero_copy_only=False), dtype=np.uint16)
            if "day_of_year" in all_elt_table.column_names
            else np.zeros(all_elt_table.num_rows, dtype=np.uint16)
        )
        all_rt, all_dy, all_made_up_days = join_event_rates_with_day_source(
            all_ev,
            all_rt,
            all_dy,
            catalog_id=event_catalog_id,
            require_vendor_day=True,
            allow_non_seasonal_days=allow_non_seasonal_days,
        )
        all_key = _normalize_area_peril_key(f"{default_country}-ALL", peril, default_country=default_country)
        all_yelt, _ = simulate_elt_arrays_to_yelt(
            sim_set_id=f"{sim_id}-all",
            name=f"{name} (ALL)",
            event_catalog_id=event_catalog_id,
            event_ids=all_ev,
            annual_rates=all_rt,
            mean_losses=all_mean,
            sd_indep=all_sdi,
            sd_corr=all_sdc,
            max_losses=all_cap,
            days=all_dy,
            rp_ids=np.zeros(len(all_ev), dtype=np.int32),
            region_peril_keys=[all_key],
            num_trials=eff_trials,
            currency=currency,
            seed=seed,
            deal_seed=deal_seed,
            allow_non_seasonal_days=allow_non_seasonal_days,
            repeat_days=repeat_days_for(allow_non_seasonal_days),
            assigned_days=all_made_up_days,
        )
        area_caps = {
            (int(ev_arr[idx]), int(rp_ids[idx])): float(cap_arr[idx])
            for idx in range(len(ev_arr))
            if float(cap_arr[idx]) > 0.0 and np.isfinite(float(cap_arr[idx]))
        }
        table = reconcile_area_yelt_to_portfolio_all(table, all_yelt, area_caps=area_caps or None)

    uploaded = files_from_keys(key_list, sim_set_id=sim_id, name=name, vendor=vendor)
    sim_aal = round(float(table.losses.sum()) / max(table.num_trials, 1), 4)
    with get_session() as db:
        rec = sim_store._persist(
            db,
            table,
            SimSetFormat.ELT,
            is_industry=False,
            loss_files=uploaded,
            vendor=vendor,
        )
        manifest = lineage.record_manifest(
            session=db,
            run_type="SIM_SET_INGEST_ELT",
            summary=f"RDM ELT pulled: {name}",
            input_hashes={"rdm_elt": canonical_hash({"rows": elt_table.num_rows, "catalog": event_catalog_id})},
            parameters={
                "source": "RMS_RDM",
                "num_trials": eff_trials,
                "seed": seed,
                "deal_seed": deal_seed,
                "event_catalog_id": event_catalog_id,
                "loss_unit": unit,
                "area_keys": key_list,
                "reconciled_to_all": bool(all_elt_table is not None),
            },
            output_payload={
                "sim_set_id": sim_id,
                "simulated_aal": sim_aal,
                "theoretical_aal": round(theoretical_aal, 4),
                "theoretical_aal_after_exposure_cap": round(float(elt_report["simulated_aal"]), 4),
                "warnings": elt_warnings,
            },
            breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=name, content_hash=table.content_hash)],
        )
        db.commit()
    sim_store.ensure_book_view(sim_id)

    from app.services.sim_sets import _loss_file_models

    return SimSetDetail(
        sim_set_id=rec.sim_set_id,
        name=rec.name,
        source_format=SimSetFormat.ELT,
        event_catalog_id=rec.event_catalog_id,
        num_trials=rec.num_trials,
        total_events=rec.total_events,
        currency=rec.currency,
        region_perils=json.loads(rec.region_perils_json),
        loss_files=_loss_file_models(rec),
        content_hash=rec.content_hash,
        parquet_path=rec.parquet_path,
        is_industry_catalog=False,
        expected_annual_loss=sim_aal,
        warnings=elt_warnings,
        manifest=manifest,
    )


def ingest_rdm_plt_table(
    *,
    sim_store: Any,
    lineage: LineageRegistry,
    plt_table: pa.Table,
    name: str,
    event_catalog_id: str,
    peril: str,
    num_trials: int,
    loss_unit: str = "USD",
    currency: str | None = None,
    vendor: str = "RMS",
    default_country: str = "US",
) -> SimSetDetail:
    """Ingest a columnar PyArrow PLT/YLT (e.g. RMS HD model or Touchstone YLT) preserving Area/State keys."""
    if plt_table.num_rows == 0:
        raise CatalogueError("RDM PLT result set is empty.")
    # The RDM currency as typed on the pull. Left out, it is recorded as not stated. Never a silent USD.
    from app.services.currency import resolve_loss_file_currency

    try:
        currency, _ccy_notes = resolve_loss_file_currency(currency, None, what=f"'{name}'")
    except ValueError as exc:
        raise CatalogueError(str(exc)) from exc

    unit = resolve_loss_unit(declared=loss_unit, header_unit=None, column_unit=None)
    scale = convert_to_stored(1.0, unit, industry=False)

    tr_arr = np.ascontiguousarray(plt_table["trial_id"].to_numpy(zero_copy_only=False), dtype=np.int64)
    ev_arr = np.ascontiguousarray(plt_table["event_id"].to_numpy(zero_copy_only=False), dtype=np.uint64)
    if "day_of_year" in plt_table.column_names:
        dy_col = plt_table["day_of_year"]
        if pa.types.is_temporal(dy_col.type):
            import pyarrow.compute as pc

            dy_arr = np.ascontiguousarray(pc.day_of_year(dy_col).to_numpy(zero_copy_only=False), dtype=np.int64)
        else:
            dy_arr = np.ascontiguousarray(dy_col.to_numpy(zero_copy_only=False), dtype=np.int64)
    else:
        dy_arr = np.ones(plt_table.num_rows, dtype=np.int64)
    loss_raw = _arrow_col_float(plt_table, "loss", default=-1.0)
    if np.any(~np.isfinite(loss_raw)) or np.any(loss_raw < 0.0):
        raise CatalogueError("RDM PLT contains negative or non-finite loss values.")
    if np.any(dy_arr < 1) or np.any(dy_arr > 366):
        raise CatalogueError("RDM PLT day_of_year values must be between 1 and 366.")

    resolved_trials = resolve_num_trials(declared=num_trials, trial_ids=tr_arr.tolist())
    losses = np.ascontiguousarray(loss_raw * scale, dtype=np.float64)

    if "region_peril_key" in plt_table.column_names:
        raw_keys_col = [str(v or "").strip() for v in plt_table["region_peril_key"].to_pylist()]
        key_list: list[str] = []
        key_map: dict[str, int] = {}
        rp_idx: list[int] = []
        for k in raw_keys_col:
            ck = require_known_region_peril(k, row_label="RDM PLT region_peril_key")
            if ck not in key_map:
                key_map[ck] = len(key_list)
                key_list.append(ck)
            rp_idx.append(key_map[ck])
        rp_ids = np.array(rp_idx, dtype=np.int32)
    elif "area_code" in plt_table.column_names:
        raw_areas = [str(v or "").strip() for v in plt_table["area_code"].to_pylist()]
        key_list = []
        key_map = {}
        rp_idx = []
        for a in raw_areas:
            ck = _normalize_area_peril_key(a, peril, default_country=default_country)
            if ck not in key_map:
                key_map[ck] = len(key_list)
                key_list.append(ck)
            rp_idx.append(key_map[ck])
        rp_ids = np.array(rp_idx, dtype=np.int32)
    else:
        ck = _normalize_area_peril_key(f"{default_country}-ALL", peril, default_country=default_country)
        key_list = [ck]
        rp_ids = np.zeros(plt_table.num_rows, dtype=np.int32)

    order = np.lexsort((rp_ids, ev_arr, dy_arr, tr_arr))
    sim_id = f"sim-plt-{uuid.uuid4().hex[:8]}"
    chash = canonical_hash({
        "sim_set_id": sim_id,
        "source": "RMS_RDM_PLT",
        "total_events": int(len(losses)),
        "sum_loss": round(float(losses.sum()), 4),
    })
    table = YeltTable(
        sim_set_id=sim_id,
        name=name,
        event_catalog_id=event_catalog_id,
        num_trials=resolved_trials,
        currency=currency,
        trial_ids=np.ascontiguousarray(tr_arr[order], dtype=np.uint32),
        event_ids=np.ascontiguousarray(ev_arr[order], dtype=np.uint64),
        day_of_year=np.ascontiguousarray(dy_arr[order], dtype=np.uint16),
        rp_ids=np.ascontiguousarray(rp_ids[order], dtype=np.int32),
        losses=np.ascontiguousarray(losses[order], dtype=np.float64),
        content_hash=chash,
        region_peril_keys=key_list,
    )

    uploaded = files_from_keys(key_list, sim_set_id=sim_id, name=name, vendor=vendor)
    aal = round(float(table.losses.sum()) / max(resolved_trials, 1), 4)
    with get_session() as db:
        rec = sim_store._persist(
            db,
            table,
            SimSetFormat.YELT,
            is_industry=False,
            loss_files=uploaded,
            vendor=vendor,
        )
        manifest = lineage.record_manifest(
            session=db,
            run_type="SIM_SET_INGEST_YELT",
            summary=f"RDM PLT pulled: {name}",
            input_hashes={"rdm_plt": chash},
            parameters={
                "source": "RMS_RDM_PLT",
                "num_trials": resolved_trials,
                "event_catalog_id": event_catalog_id,
                "loss_unit": unit,
                "area_keys": key_list,
            },
            output_payload={"sim_set_id": sim_id, "aal": aal, "total_events": int(len(losses))},
            breadcrumb=[BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=name, content_hash=chash)],
        )
        db.commit()
    sim_store.ensure_book_view(sim_id)

    from app.services.sim_sets import _loss_file_models

    return SimSetDetail(
        sim_set_id=rec.sim_set_id,
        name=rec.name,
        source_format=SimSetFormat.YELT,
        event_catalog_id=rec.event_catalog_id,
        num_trials=rec.num_trials,
        total_events=rec.total_events,
        currency=rec.currency,
        region_perils=json.loads(rec.region_perils_json),
        loss_files=_loss_file_models(rec),
        content_hash=rec.content_hash,
        parquet_path=rec.parquet_path,
        is_industry_catalog=False,
        expected_annual_loss=aal,
        manifest=manifest,
    )


def _escape_odbc_val(val: str) -> str:
    """Escape an ODBC connection-string attribute value so `;` or `}` in passwords never inject attributes."""
    return "{" + (val or "").replace("}", "}}") + "}"


def _build_mssql_connection_string(doc: dict[str, Any]) -> str:
    env_host = (os.environ.get("RMS_RDM_HOST") or "").strip()
    doc_host = str(doc.get("rms_rdm_host") or "").strip()
    host = doc_host or env_host
    database = str(doc.get("rms_rdm_database") or os.environ.get("RMS_RDM_DATABASE") or "").strip()
    driver = validate_odbc_driver(str(doc.get("rms_rdm_driver") or "ODBC Driver 18 for SQL Server"))
    auth_mode = str(doc.get("rms_rdm_auth_mode") or "KERBEROS_AD").strip().upper()
    doc_user = str(doc.get("rms_rdm_username") or "").strip()
    doc_pw = str(doc.get("rms_rdm_password") or "").strip()
    # Only transmit env-var SQL credentials when talking to the env-configured host.
    allow_env_creds = not doc_host or (bool(env_host) and doc_host.lower() == env_host.lower())
    username = doc_user or ((os.environ.get("RMS_RDM_USERNAME") or "").strip() if allow_env_creds else "")
    password = doc_pw or ((os.environ.get("RMS_RDM_PASSWORD") or "").strip() if allow_env_creds else "")
    encrypt = "yes" if bool(doc.get("rms_rdm_encrypt", True)) else "no"
    trust_cert = "yes" if bool(doc.get("rms_rdm_trust_server_cert", False)) else "no"

    parts = [
        f"DRIVER={_escape_odbc_val(driver)}",
        f"SERVER={_escape_odbc_val(host)}",
        f"DATABASE={_escape_odbc_val(database)}",
        f"Encrypt={encrypt}",
        f"TrustServerCertificate={trust_cert}",
    ]
    if auth_mode == "SQL_LOGIN" and username:
        parts.append(f"UID={_escape_odbc_val(username)}")
        parts.append(f"PWD={_escape_odbc_val(password)}")
    else:
        parts.append("Trusted_Connection=yes")
    return ";".join(parts)


def get_rdm_schema_status() -> RdmSchemaStatusResponse:
    from app.services.cat_model_connections import get_cat_model_connections

    conn = get_cat_model_connections()
    schema = RdmSchemaMapping.from_overrides(conn.rms_rdm_schema_overrides)
    tax = load_region_taxonomy()
    return RdmSchemaStatusResponse(
        configured=conn.rms_rdm_live_configured,
        host=conn.rms_rdm_host,
        database=conn.rms_rdm_database,
        auth_mode=conn.rms_rdm_auth_mode,
        default_perspective=conn.rms_rdm_default_perspective,
        default_granularity=conn.rms_rdm_default_granularity,
        schema_mapping=schema,
        sample_queries={
            "eltArea": build_rdm_elt_query(schema, include_area=True),
            "eltPortfolio": build_rdm_elt_query(schema, include_area=False),
            "pltArea": build_rdm_plt_query(schema, include_area=True),
            "eventRates": build_rdm_rate_query(schema),
        },
        region_taxonomy_active=tax.active,
    )


def test_rms_rdm_connection(doc: dict[str, Any]):
    from app.services.cat_model_connections import CatModelConnectionTestResponse

    host = str(doc.get("rms_rdm_host") or os.environ.get("RMS_RDM_HOST") or "").strip()
    database = str(doc.get("rms_rdm_database") or os.environ.get("RMS_RDM_DATABASE") or "").strip()
    if not host or not database:
        return CatModelConnectionTestResponse(
            target="RMS_RDM",
            ok=True,
            mode="mock",
            message="No RMS RDM SQL Server host/database configured — running in schema-ready offline mode.",
            detail="Configure RDM Host, Database, and optional table/column overrides when connecting to an internal RMS RDM.",
        )
    try:
        import pyodbc  # type: ignore[import-not-found]
    except ImportError:
        return CatModelConnectionTestResponse(
            target="RMS_RDM",
            ok=False,
            mode="live",
            message=f"RMS RDM target ({host}/{database}) is configured, but pyodbc is not installed in this container.",
            detail="Install unixODBC + ODBC Driver 18 for SQL Server + pyodbc to enable live SQL Server RDM streaming.",
        )
    try:
        conn_str = _build_mssql_connection_string(doc)
        with pyodbc.connect(conn_str, timeout=8) as cn:
            cur = cn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
        return CatModelConnectionTestResponse(
            target="RMS_RDM",
            ok=True,
            mode="live",
            message=f"Connected to RMS RDM SQL Server ({host} / {database}).",
            detail="Read-only connectivity verified; ready to stream ELTs and PLTs at native Area/State granularity.",
        )
    except Exception as exc:
        from app.services.secret_redaction import scrub_text

        return CatModelConnectionTestResponse(
            target="RMS_RDM",
            ok=False,
            mode="live",
            message=f"Could not connect to RMS RDM ({host} / {database}).",
            detail=scrub_text(str(exc)),
        )


def pull_from_rms_rdm(
    req: RdmPullRequest,
    *,
    sim_store: Any,
    lineage: LineageRegistry,
) -> dict[str, Any]:
    """Pull an analysis directly from configured RMS RDM SQL Server (or return a dry-run query plan)."""
    from app.services.cat_model_connections import _load_raw_doc

    doc = _load_raw_doc()
    merged_overrides = dict(doc.get("rms_rdm_schema_overrides") or {})
    if req.schema_overrides:
        merged_overrides.update(req.schema_overrides)
    schema = RdmSchemaMapping.from_overrides(merged_overrides)
    include_area = req.granularity != "PORTFOLIO"
    sql = (
        build_rdm_elt_query(schema, include_area=include_area)
        if req.table_kind == "ELT"
        else build_rdm_plt_query(schema, include_area=include_area)
    )
    rate_sql = build_rdm_rate_query(schema)
    tax = load_region_taxonomy()
    ctry = (req.country or "US").strip().upper() or "US"
    eff_non_seasonal = effective_assign_non_seasonal_days(req)
    sample_keys = (
        [f"US-TX-{req.peril}", f"US-LA-{req.peril}", f"US-AL-{req.peril}", f"US-FL-{req.peril}"]
        if ctry == "US"
        else [f"{ctry}-ALL-{req.peril}"]
    )
    sample_preview = preview_region_mapping(RegionMappingPreviewRequest(keys=sample_keys))

    host = str(doc.get("rms_rdm_host") or os.environ.get("RMS_RDM_HOST") or "").strip()
    database = str(doc.get("rms_rdm_database") or os.environ.get("RMS_RDM_DATABASE") or "").strip()

    if req.dry_run or not (host and database):
        return {
            "mode": "dry_run" if req.dry_run else "unconfigured",
            "configured": bool(host and database),
            "analysisId": req.analysis_id,
            "tableKind": req.table_kind,
            "granularity": req.granularity,
            "perspective": req.perspective,
            "assignNonSeasonalDays": eff_non_seasonal,
            "sql": sql,
            "rateSql": rate_sql,
            "schemaMapping": schema.model_dump(by_alias=True),
            "regionTaxonomyActive": tax.active,
            "regionPreview": sample_preview.model_dump(by_alias=True),
            "message": (
                "Dry-run query plan generated."
                if req.dry_run
                else "RMS RDM SQL Server is not configured yet. Configure host/database in Settings -> Cat Model Connections."
            ),
        }

    try:
        import pyodbc  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ValueError(
            "pyodbc is not installed in this environment. Install unixODBC + ODBC Driver 18 for SQL Server + pyodbc."
        ) from exc

    conn_str = _build_mssql_connection_string(doc)
    sql_odbc = sql.replace(":analysis_id", "?").replace(":perspective", "?")
    display_name = req.name.strip() or f"RMS RDM #{req.analysis_id} ({req.peril} {req.perspective})"

    max_rows_cap = 25_000_000

    def _fetch_arrow(cn, query: str, params: tuple[Any, ...]) -> pa.Table:
        cur = cn.cursor()
        cur.execute(query, params)
        cols = [desc[0] for desc in cur.description]
        str_cols = {"area_code", "region_peril_key", "peril"}
        uint64_cols = {"event_id"}
        int_cols = {"trial_id", "day_of_year"}
        tables: list[pa.Table] = []
        seen_rows = 0
        while True:
            rows = cur.fetchmany(50_000)
            if not rows:
                break
            seen_rows += len(rows)
            if seen_rows > max_rows_cap:
                raise ValueError(f"RDM query exceeded {max_rows_cap:,} row safety cap; narrow perspective or analysisId.")
            col_lists = list(zip(*rows))
            arr_map: dict[str, pa.Array] = {}
            for col_name, col_vals in zip(cols, col_lists):
                if col_name in str_cols:
                    arr_map[col_name] = pa.array(
                        ["" if v is None else str(v) for v in col_vals],
                        type=pa.string(),
                    )
                elif col_name in uint64_cols:
                    parsed_u64: list[int] = []
                    for v in col_vals:
                        if v is None:
                            raise ValueError("RDM result contains NULL event_id.")
                        iv = int(v)
                        if iv < 0:
                            raise ValueError(f"RDM result contains negative event_id ({iv}).")
                        parsed_u64.append(iv)
                    arr_map[col_name] = pa.array(parsed_u64, type=pa.uint64())
                elif col_name in int_cols:
                    arr_map[col_name] = pa.array(
                        [
                            0
                            if v is None
                            else (int(v.timetuple().tm_yday) if col_name == "day_of_year" and hasattr(v, "timetuple") else int(v))
                            for v in col_vals
                        ],
                        type=pa.int64(),
                    )
                else:
                    arr_map[col_name] = pa.array(
                        [0.0 if v is None else float(v) for v in col_vals],
                        type=pa.float64(),
                    )
            tables.append(pa.table(arr_map))
        if not tables:
            return pa.table({
                c: pa.array(
                    [],
                    type=(
                        pa.string()
                        if c in str_cols
                        else (pa.uint64() if c in uint64_cols else (pa.int64() if c in int_cols else pa.float64()))
                    ),
                )
                for c in cols
            })
        return pa.concat_tables(tables) if len(tables) > 1 else tables[0]

    # Checked again here, with a name lookup, because this is the server that is connected to.
    from app.services.cat_model_connections import _validate_endpoint_destination

    _validate_endpoint_destination(
        str(doc.get("rms_rdm_host") or "").strip() or (os.environ.get("RMS_RDM_HOST") or "").strip(),
        field_name="rmsRdmHost",
        sql_server=True,
        connecting=True,
    )
    with pyodbc.connect(conn_str, timeout=30) as cn:
        main_tbl = _fetch_arrow(cn, sql_odbc, (int(req.analysis_id), req.perspective))
        if req.table_kind == "ELT":
            try:
                rate_tbl = _fetch_arrow(cn, build_rdm_rate_query(schema, include_day=True), ())
            except Exception:
                rate_tbl = _fetch_arrow(cn, rate_sql, ())
            all_tbl = None
            if req.reconcile_area_to_all and include_area:
                all_sql = build_rdm_elt_query(schema, include_area=False).replace(":analysis_id", "?").replace(":perspective", "?")
                all_tbl = _fetch_arrow(cn, all_sql, (int(req.analysis_id), req.perspective))
            detail = ingest_rdm_elt_table(
                sim_store=sim_store,
                lineage=lineage,
                elt_table=main_tbl,
                name=display_name,
                event_catalog_id=req.event_catalog_id,
                peril=req.peril,
                loss_unit=req.loss_unit,
                currency=req.currency,
                vendor="RMS",
                rate_table=rate_tbl if rate_tbl.num_rows > 0 else None,
                all_elt_table=all_tbl,
                allow_non_seasonal_days=eff_non_seasonal,
                default_country=ctry,
                num_trials=req.num_trials,
            )
        else:
            detail = ingest_rdm_plt_table(
                sim_store=sim_store,
                lineage=lineage,
                plt_table=main_tbl,
                name=display_name,
                event_catalog_id=req.event_catalog_id,
                peril=req.peril,
                num_trials=req.num_trials,
                loss_unit=req.loss_unit,
                currency=req.currency,
                vendor="RMS",
                default_country=ctry,
            )

    return {
        "mode": "live",
        "configured": True,
        "analysisId": req.analysis_id,
        "simSet": detail.model_dump(by_alias=True),
    }
