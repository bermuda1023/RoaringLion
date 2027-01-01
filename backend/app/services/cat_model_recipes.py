"""EDM & CEDE Multi-Portfolio x Peril Cat-Modeling Recipes, Bind Snapshot Lock, and Book-Wide Model Revaluation.

Models how Moody's RMS EDMs and Verisk AIR CEDE (seed) databases store multiple internal
Portfolios (Portfolio 1, 2, 3, ...), maps combinations of portfolios + vendor settings to specific
perils (e.g. Portfolios [1, 2, 3] -> WS Hurricane, Portfolio [4] -> CS Severe Convective Storm, or
Portfolio [1] -> ALL), freezes an immutable cryptographic breadcrumb snapshot on Bind, feeds
peril-accurate portfolio TIV slices to Exposure & Cat Modeling, and replays the entire bound book
when a vendor model version updates (e.g. v23 -> v24 or Long-Term -> Warm SST).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any, Literal
import uuid

import numpy as np
from pydantic import Field

from app.db.database import get_session
from app.db.models import ExposureDatabaseRecord, ProgrammeModelRecipeRecord
from app.engine.sim_generator import REGION_PERILS, YeltTable
from app.engine.slice_runner import evaluate_portfolio_rollup, evaluate_programme_dag
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, ProgrammeDeal
from app.models.enums import ProgrammeStatus, ViewOfRisk, is_hedge_direction
from app.models.phase1 import ContractFull, ContractUpdate
from app.services.contracts import ContractStore, contract_to_programme_deal
from app.services.fund_assumptions import rollup_rate_kwargs
from app.services.lineage import LineageRegistry, canonical_hash
from app.services.safe_ids import is_safe_file_id
from app.services.sim_sets import SimSetStore


VendorFormat = Literal["RMS_EDM", "AIR_CEDE"]
EventRateSet = Literal["LONG_TERM", "MEDIUM_TERM_WARM_SST", "NEAR_TERM_CLIMATE_CONDITIONED"]


class EdmPortfolioItem(CamelModel):
    portfolio_num: int = Field(ge=1)
    portfolio_code: str
    name: str
    lob: str = "Property"
    region: str = "US"
    tiv_m: float = Field(default=0.0, ge=0.0)
    location_count: int = Field(default=0, ge=0)
    geocoding_pct: float = Field(default=97.5, ge=0.0, le=100.0)
    supported_perils: list[str] = Field(default_factory=lambda: ["WS", "CS", "EQ", "WF"])


class ExposureDatabaseOut(CamelModel):
    db_name: str
    vendor_format: VendorFormat = "RMS_EDM"
    cedent_name: str = ""
    programme_id: str | None = None
    valuation_date: str = "2027-01-01"
    currency: str = "USD"
    total_tiv_m: float = 0.0
    total_locations: int = 0
    portfolios: list[EdmPortfolioItem] = Field(default_factory=list)
    content_hash: str = ""
    updated_at: str = ""


class ExposureDatabaseUpsertRequest(CamelModel):
    db_name: str
    vendor_format: VendorFormat = "RMS_EDM"
    cedent_name: str = ""
    programme_id: str | None = None
    valuation_date: str = "2027-01-01"
    currency: str = "USD"
    portfolios: list[EdmPortfolioItem] = Field(default_factory=list)


class PerilPortfolioRunSpec(CamelModel):
    run_id: str = Field(default_factory=lambda: f"prun-{uuid.uuid4().hex[:6]}")
    perils: list[str] = Field(default_factory=lambda: ["WS"])  # e.g. ["WS"] or ["CS"] or ["ALL"]
    vendor: str = "RMS"  # RMS | AIR | KCC | OASIS
    engine: str = "AIR_TOUCHSTONE"  # AIR_TOUCHSTONE | AIR_TOUCHSTONE_RE | RMS_IRP
    edm_database_name: str
    portfolio_nums: list[int] = Field(default_factory=lambda: [1])
    model_version: str = "v23.0"
    event_rate_set: EventRateSet = "LONG_TERM"
    demand_surge: bool = True
    storm_surge: bool = True
    secondary_uncertainty: bool = True
    loss_amplification_factor: float = Field(default=1.0, ge=0.5, le=3.0)
    sub_perils: list[str] = Field(default_factory=list)
    surge_leakage_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    induced_seismicity: bool = False
    time_dependent_seismicity: bool = False
    on_floodplain: bool = True
    off_floodplain: bool = True
    rpx_filename: str | None = None
    fac_inuring: str = "INURE_BEFORE_TREATIES"  # NONE | INURE_BEFORE_TREATIES | PARALLEL_FIRST_LEVEL
    clf_filename: str | None = None
    multi_year_analysis: bool = False
    apply_disaggregation: bool = True
    is_ngm: bool = True
    run_exposure_concentration: bool = True
    active_tiv_m: float = 0.0
    output_sim_set_id: str | None = None


class BoundModelSnapshot(CamelModel):
    locked_at: str
    programme_id: str
    treaty_year: int
    status_at_lock: str
    recipe_version: int
    recipe_hash: str
    sim_set_id: str
    graph_hash: str
    uplift_hash: str
    peril_runs: list[PerilPortfolioRunSpec] = Field(default_factory=list)
    peril_exposure_tiv_m: dict[str, float] = Field(default_factory=dict)
    manifest_id: str | None = None


class ProgrammeModelRecipeOut(CamelModel):
    programme_id: str
    recipe_version: int = 1
    status: str = "DRAFT"  # DRAFT | LOCKED_AT_BIND
    peril_runs: list[PerilPortfolioRunSpec] = Field(default_factory=list)
    peril_exposure_tiv_m: dict[str, float] = Field(default_factory=dict)
    composite_sim_set_id: str | None = None
    manifest_id: str | None = None
    content_hash: str = ""
    bound_snapshot: BoundModelSnapshot | None = None
    locked_at: str | None = None
    updated_at: str = ""


class ProgrammeModelRecipeSaveRequest(CamelModel):
    peril_runs: list[PerilPortfolioRunSpec] = Field(default_factory=list)


class ExecuteRecipeRequest(CamelModel):
    attach_to_programme: bool = True
    num_trials_override: int | None = None


class BookRevaluationRequest(CamelModel):
    vendor: str = "ALL"  # RMS | AIR | ALL
    target_peril: str = "WS"  # WS | CS | EQ | WF | WT | ALL
    from_version: str | None = None
    to_version: str = "v24.0"
    event_rate_set_override: EventRateSet | None = None
    demand_surge_override: bool | None = None
    storm_surge_override: bool | None = None
    scope: Literal["BOUND_ONLY", "BOUND_AND_PIPELINE"] = "BOUND_ONLY"
    total_capital_m: float = 450.0
    study_name: str | None = None
    launch_shadow_jobs: bool = True
    save_as_branch: bool = True


class BookRevaluationDealRow(CamelModel):
    programme_id: str
    cedent_name: str
    programme_name: str
    status: str
    vendor: str
    matched_perils: list[str] = Field(default_factory=list)
    edm_database_name: str
    portfolios_used: str
    from_version: str
    to_version: str
    before_el_m: float
    after_el_m: float
    delta_el_m: float
    delta_el_pct: float
    our_premium_m: float
    before_lr_pct: float | None = None
    after_lr_pct: float | None = None
    shadow_job_id: str | None = None
    shadow_sim_set_id: str | None = None


class BookRevaluationResponse(CamelModel):
    vendor: str
    target_peril: str
    to_version: str
    scope: str
    currency: str = "USD"
    affected_deals_count: int
    total_deals_evaluated: int
    before_portfolio_el_m: float
    after_portfolio_el_m: float
    delta_portfolio_el_m: float
    delta_portfolio_el_pct: float
    before_expected_profit_m: float
    after_expected_profit_m: float
    before_oep_100_m: float
    after_oep_100_m: float
    before_aep_100_m: float
    after_aep_100_m: float
    before_tvar_250_m: float
    after_tvar_250_m: float
    delta_tvar_250_m: float
    manifest_id: str
    campaign_id: str | None = None
    branch_id: str | None = None
    branch_name: str | None = None
    jobs_launched: int = 0
    deals: list[BookRevaluationDealRow] = Field(default_factory=list)
    note: str = ""


# Deterministic vendor-version & setting hazard multipliers relative to baseline v23.0 / v11.0 Long-Term
_MODEL_VERSION_HAZARD: dict[str, dict[str, float]] = {
    "v21.0": {"WS": 0.91, "CS": 0.86, "EQ": 0.96, "WF": 0.84, "WT": 0.92, "DEFAULT": 0.92},
    "v22.0": {"WS": 0.95, "CS": 0.92, "EQ": 0.98, "WF": 0.90, "WT": 0.95, "DEFAULT": 0.95},
    "v23": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "WT": 1.00, "DEFAULT": 1.00},
    "v23.0": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "WT": 1.00, "DEFAULT": 1.00},
    "v24": {"WS": 1.09, "CS": 1.16, "EQ": 1.03, "WF": 1.21, "WT": 1.08, "DEFAULT": 1.10},
    "v24.0": {"WS": 1.09, "CS": 1.16, "EQ": 1.03, "WF": 1.21, "WT": 1.08, "DEFAULT": 1.10},
    "v25.0": {"WS": 1.14, "CS": 1.22, "EQ": 1.05, "WF": 1.28, "WT": 1.12, "DEFAULT": 1.15},
    "v10.0": {"WS": 0.93, "CS": 0.89, "EQ": 0.97, "WF": 0.88, "WT": 0.93, "DEFAULT": 0.93},
    "v11.0": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "WT": 1.00, "DEFAULT": 1.00},
    "v12.0": {"WS": 1.08, "CS": 1.18, "EQ": 1.04, "WF": 1.24, "WT": 1.07, "DEFAULT": 1.12},
    "v13.0": {"WS": 1.13, "CS": 1.21, "EQ": 1.06, "WF": 1.27, "WT": 1.11, "DEFAULT": 1.14},
    "v14.0": {"WS": 1.17, "CS": 1.25, "EQ": 1.08, "WF": 1.31, "WT": 1.15, "DEFAULT": 1.18},
}

_RATE_SET_MULT: dict[str, dict[str, float]] = {
    "LONG_TERM": {"WS": 1.00, "CS": 1.00, "WF": 1.00, "DEFAULT": 1.00},
    "MEDIUM_TERM_WARM_SST": {"WS": 1.11, "CS": 1.06, "WF": 1.09, "DEFAULT": 1.05},
    "NEAR_TERM_CLIMATE_CONDITIONED": {"WS": 1.16, "CS": 1.14, "WF": 1.22, "DEFAULT": 1.08},
}


def _hazard_multiplier(
    peril: str,
    model_version: str,
    event_rate_set: str,
    demand_surge: bool,
    storm_surge: bool,
    secondary_uncertainty: bool,
    pla_factor: float = 1.0,
) -> float:
    p = peril.upper()
    v_key = (model_version or "v23.0").strip().lower()
    v_map = _MODEL_VERSION_HAZARD.get(v_key)
    if v_map is None:
        # Parse numeric version e.g. v24.1 -> interpolate/step cleanly
        digits = "".join(ch for ch in v_key if ch.isdigit() or ch == ".")
        try:
            ver_num = float(digits)
            base_num = 11.0 if ver_num < 16.0 else 23.0
            step = 0.08 if p in ("WS", "EQ") else 0.14
            v_mult = max(0.65, min(2.0, 1.0 + (ver_num - base_num) * step))
        except Exception:
            v_mult = 1.0
    else:
        v_mult = v_map.get(p, v_map["DEFAULT"])

    r_map = _RATE_SET_MULT.get(event_rate_set, _RATE_SET_MULT["LONG_TERM"])
    r_mult = r_map.get(p, r_map["DEFAULT"])
    ds_mult = 1.04 if demand_surge else 0.96
    ss_mult = (1.06 if storm_surge else 0.93) if p in ("WS", "FL") else 1.0
    su_mult = 1.03 if secondary_uncertainty else 0.95
    return float(v_mult * r_mult * ds_mult * ss_mult * su_mult * max(0.5, float(pla_factor or 1.0)))


def ensure_exposure_databases_seeded(contracts: list[ContractFull]) -> list[ExposureDatabaseOut]:
    """Return exposure databases that were actually stored.

    The name is kept for existing callers. Nothing is synthesized for contracts
    that have no upload, including the startup demo book. Previously invented
    four-portfolio rows are deleted here so they cannot reappear on the next read.
    """
    del contracts  # listing is by stored rows, not by inventing one per contract
    from app.exposure.stored_exposure import purge_synthetic_exposure_databases

    purge_synthetic_exposure_databases()
    with get_session() as db:
        rows = db.query(ExposureDatabaseRecord).order_by(ExposureDatabaseRecord.db_name.asc()).all()
        return [_record_to_edm_out(r) for r in rows]


def _record_to_edm_out(rec: ExposureDatabaseRecord) -> ExposureDatabaseOut:
    raw_ports = json.loads(rec.portfolios_json or "[]")
    ports = [EdmPortfolioItem.model_validate(p) for p in raw_ports]
    return ExposureDatabaseOut(
        db_name=rec.db_name,
        vendor_format="AIR_CEDE" if rec.vendor_format == "AIR_CEDE" else "RMS_EDM",
        cedent_name=rec.cedent_name,
        programme_id=rec.programme_id,
        valuation_date=rec.valuation_date,
        currency=rec.currency,
        total_tiv_m=round(sum(p.tiv_m for p in ports), 2),
        total_locations=sum(p.location_count for p in ports),
        portfolios=ports,
        content_hash=rec.content_hash,
        updated_at=rec.updated_at.isoformat() if rec.updated_at else "",
    )


def upsert_exposure_database(req: ExposureDatabaseUpsertRequest) -> ExposureDatabaseOut:
    c_hash = canonical_hash(
        {"db_name": req.db_name, "vendor_format": req.vendor_format, "portfolios": [p.model_dump() for p in req.portfolios]}
    )
    with get_session() as db:
        rec = db.get(ExposureDatabaseRecord, req.db_name)
        if rec is None:
            rec = ExposureDatabaseRecord(db_name=req.db_name)
            db.add(rec)
        rec.vendor_format = req.vendor_format
        rec.cedent_name = req.cedent_name
        rec.programme_id = req.programme_id
        rec.valuation_date = req.valuation_date
        rec.currency = req.currency
        rec.portfolios_json = json.dumps([p.model_dump() for p in req.portfolios])
        rec.content_hash = c_hash
        rec.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(rec)
        return _record_to_edm_out(rec)


def _resolve_edm(
    edms_by_name: dict[str, ExposureDatabaseOut],
    name: str,
    programme_id: str | None = None,
) -> ExposureDatabaseOut | None:
    hit = edms_by_name.get(name)
    if hit is not None and (not programme_id or not hit.programme_id or hit.programme_id == programme_id):
        return hit
    if programme_id:
        return edms_by_name.get(f"{programme_id}::{name}")
    return None


def _compute_peril_tiv_map(
    runs: list[PerilPortfolioRunSpec],
    edms_by_name: dict[str, ExposureDatabaseOut],
    programme_id: str | None = None,
) -> tuple[list[PerilPortfolioRunSpec], dict[str, float]]:
    peril_tiv: dict[str, float] = {}
    enriched: list[PerilPortfolioRunSpec] = []
    for r in runs:
        edm = _resolve_edm(edms_by_name, r.edm_database_name, programme_id)
        tiv = 0.0
        if edm:
            wanted = set(r.portfolio_nums)
            tiv = round(sum(p.tiv_m for p in edm.portfolios if p.portfolio_num in wanted), 2)
        rc = r.model_copy(update={"active_tiv_m": tiv})
        enriched.append(rc)
        for peril in r.perils:
            pk = peril.upper()
            peril_tiv[pk] = round(peril_tiv.get(pk, 0.0) + tiv, 2)
    return enriched, peril_tiv


def _record_to_recipe_out(rec: ProgrammeModelRecipeRecord) -> ProgrammeModelRecipeOut:
    runs = [PerilPortfolioRunSpec.model_validate(x) for x in json.loads(rec.peril_runs_json or "[]")]
    tiv_map = {str(k): float(v) for k, v in json.loads(rec.peril_exposure_tiv_json or "{}").items()}
    snap = (
        BoundModelSnapshot.model_validate(json.loads(rec.bound_snapshot_json))
        if rec.bound_snapshot_json
        else None
    )
    return ProgrammeModelRecipeOut(
        programme_id=rec.programme_id,
        recipe_version=rec.recipe_version,
        status=rec.status,
        peril_runs=runs,
        peril_exposure_tiv_m=tiv_map,
        composite_sim_set_id=rec.composite_sim_set_id,
        manifest_id=rec.manifest_id,
        content_hash=rec.content_hash,
        bound_snapshot=snap,
        locked_at=rec.locked_at.isoformat() if rec.locked_at else None,
        updated_at=rec.updated_at.isoformat() if rec.updated_at else "",
    )


def _empty_recipe(programme_id: str) -> ProgrammeModelRecipeOut:
    return ProgrammeModelRecipeOut(programme_id=programme_id, peril_runs=[], peril_exposure_tiv_m={})


def get_or_init_programme_recipe(
    c: ContractFull,
    all_contracts: list[ContractFull],
    lineage: LineageRegistry | None = None,
) -> ProgrammeModelRecipeOut:
    """Return the stored modeling recipe. Do not invent portfolios or a YELT on read."""
    del lineage
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        if rec is None:
            return _empty_recipe(c.programme_id)
        out = _record_to_recipe_out(rec)
        kept = [run for run in out.peril_runs if _resolve_edm(edms, run.edm_database_name, c.programme_id)]
        if len(kept) == len(out.peril_runs):
            return out
        kept, tiv_map = _compute_peril_tiv_map(kept, edms, c.programme_id)
        rec.peril_runs_json = json.dumps([run.model_dump() for run in kept])
        rec.peril_exposure_tiv_json = json.dumps(tiv_map)
        rec.composite_sim_set_id = None
        db.commit()
        db.refresh(rec)
        return _record_to_recipe_out(rec)


def save_programme_recipe(
    c: ContractFull,
    req: ProgrammeModelRecipeSaveRequest,
    all_contracts: list[ContractFull],
) -> ProgrammeModelRecipeOut:
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    runs, tiv_map = _compute_peril_tiv_map(req.peril_runs, edms, c.programme_id)
    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        next_ver = (rec.recipe_version + 1) if rec is not None else 1
        r_hash = canonical_hash(
            {"programme_id": c.programme_id, "version": next_ver, "runs": [r.model_dump() for r in runs]}
        )
        if rec is None:
            rec = ProgrammeModelRecipeRecord(programme_id=c.programme_id)
            db.add(rec)
        rec.recipe_version = next_ver
        rec.peril_runs_json = json.dumps([r.model_dump() for r in runs])
        rec.peril_exposure_tiv_json = json.dumps(tiv_map)
        rec.content_hash = r_hash
        rec.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(rec)
        return _record_to_recipe_out(rec)


def _apply_recipe_lock(
    db,
    c: ContractFull,
    lineage: LineageRegistry | None,
    *,
    record_event: bool,
) -> ProgrammeModelRecipeOut:
    """Lock the stored recipe on ``db``. Does not commit.

    A recipe that is already locked is left unchanged, so a later save cannot
    write another lock. No recipe row means there is nothing to lock.
    """
    rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
    if rec is None or (rec.status == "LOCKED_AT_BIND" and rec.bound_snapshot_json):
        return _record_to_recipe_out(rec) if rec is not None else _empty_recipe(c.programme_id)
    previous = rec.status
    now = datetime.now(timezone.utc)
    cur = _record_to_recipe_out(rec)
    manifest_id = rec.manifest_id
    if record_event and lineage is not None:
        manifest = lineage.record_manifest(
            session=db,
            run_type="CAT_RECIPE_BIND_LOCK",
            programme_id=c.programme_id,
            summary=f"Model recipe locked for {c.programme_name}",
            before={"status": previous, "programme_name": c.programme_name, "cedent_name": c.cedent_name},
            after={
                "status": "LOCKED_AT_BIND",
                "recipe_version": cur.recipe_version,
                "programme_name": c.programme_name,
                "cedent_name": c.cedent_name,
            },
            actor_name=None,
            input_hashes={"recipe": cur.content_hash, "sim_set": c.sim_set_id, "graph": c.graph.content_hash},
            parameters={"programme_id": c.programme_id, "recipe_version": cur.recipe_version},
            output_payload={"programme_id": c.programme_id, "status": "LOCKED_AT_BIND"},
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="PROGRAMME",
                    entity_id=c.programme_id,
                    label=f"{c.cedent_name} — {c.programme_name}",
                    version=f"v{cur.recipe_version}",
                    content_hash=cur.content_hash,
                )
            ],
        )
        manifest_id = manifest.manifest_id
    snap = BoundModelSnapshot(
        locked_at=now.isoformat(),
        programme_id=c.programme_id,
        treaty_year=c.treaty_year,
        status_at_lock=c.status.value,
        recipe_version=cur.recipe_version,
        recipe_hash=cur.content_hash,
        sim_set_id=c.sim_set_id,
        graph_hash=c.graph.content_hash,
        uplift_hash=c.uplift_set.content_hash,
        peril_runs=cur.peril_runs,
        peril_exposure_tiv_m=cur.peril_exposure_tiv_m,
        manifest_id=manifest_id,
    )
    rec.status = "LOCKED_AT_BIND"
    rec.manifest_id = manifest_id
    rec.bound_snapshot_json = snap.model_dump_json()
    rec.locked_at = now
    rec.updated_at = now
    return _record_to_recipe_out(rec)


def lock_programme_recipe_at_bind(
    c: ContractFull,
    all_contracts: list[ContractFull],
    lineage: LineageRegistry | None = None,
    *,
    session=None,
    record_event: bool = True,
) -> ProgrammeModelRecipeOut:
    """Freeze the stored modeling recipe.

    A bind passes ``session`` so the lock is part of the bind transaction and
    does not write its own audit row. The bind event lists the lock. Calling
    this again after the recipe is locked changes nothing and writes nothing.
    """
    if session is not None:
        return _apply_recipe_lock(session, c, lineage, record_event=False)
    current = get_or_init_programme_recipe(c, all_contracts, lineage=lineage)
    if current.status == "LOCKED_AT_BIND" and current.bound_snapshot is not None:
        return current
    with get_session() as db:
        locked = _apply_recipe_lock(db, c, lineage, record_event=record_event)
        db.commit()
        return locked


def _build_scaled_yelt_for_runs(
    base_yelt: YeltTable,
    runs: list[PerilPortfolioRunSpec],
    edms_by_name: dict[str, ExposureDatabaseOut],
    *,
    sim_id: str,
    sim_name: str,
    programme_id: str | None = None,
) -> YeltTable:
    """Apply per-peril portfolio share & vendor model-version/setting hazard calibration to build a composite YELT."""
    losses = np.asarray(base_yelt.losses, dtype=np.float64).copy()
    rp_ids = base_yelt.rp_ids

    # Map peril -> multiplicative factor from portfolio selection + model settings
    peril_factor: dict[str, float] = {}
    for r in runs:
        edm = _resolve_edm(edms_by_name, r.edm_database_name, programme_id)
        port_ratio = 1.0
        if edm and edm.total_tiv_m > 1e-6:
            sel_tiv = sum(p.tiv_m for p in edm.portfolios if p.portfolio_num in set(r.portfolio_nums))
            # Normalize relative to standard 80% modeled portfolio baseline so selecting subsets scales realistically
            port_ratio = max(0.15, min(2.0, sel_tiv / max(1e-6, edm.total_tiv_m * 0.80)))
        for peril in r.perils:
            pk = peril.upper()
            h_mult = _hazard_multiplier(
                pk if pk != "ALL" else "WS",
                r.model_version,
                r.event_rate_set,
                r.demand_surge,
                r.storm_surge,
                r.secondary_uncertainty,
                r.loss_amplification_factor,
            )
            peril_factor[pk] = round(port_ratio * h_mult, 6)

    for rp_idx, rp_name in enumerate(REGION_PERILS):
        p_code = rp_name.rsplit("-", 1)[-1].upper()
        fac = peril_factor.get(p_code, peril_factor.get("ALL"))
        if fac is not None and abs(fac - 1.0) > 1e-6:
            mask = rp_ids == rp_idx
            losses[mask] *= fac

    c_hash = canonical_hash(
        {
            "parent": base_yelt.content_hash,
            "runs": [r.model_dump() for r in runs],
            "mean": round(float(np.sum(losses)) / max(1, int(base_yelt.num_trials)), 4),
        }
    )
    return YeltTable(
        sim_set_id=sim_id,
        name=sim_name,
        event_catalog_id=base_yelt.event_catalog_id,
        num_trials=base_yelt.num_trials,
        currency=base_yelt.currency,
        trial_ids=np.ascontiguousarray(base_yelt.trial_ids, dtype=np.uint32),
        event_ids=np.ascontiguousarray(base_yelt.event_ids, dtype=np.uint64),
        day_of_year=np.ascontiguousarray(base_yelt.day_of_year, dtype=np.uint16),
        rp_ids=np.ascontiguousarray(base_yelt.rp_ids, dtype=np.int32),
        losses=np.ascontiguousarray(losses, dtype=np.float64),
        content_hash=c_hash,
    )


def _file_token(programme_id: str) -> str:
    """A programme id as it may appear inside a sim-set id, which becomes a file name.

    Programmes created before ids were checked can hold any text. Those get a hash.
    """
    pid = str(programme_id or "")
    if is_safe_file_id(pid, 64):
        return pid
    return "p" + canonical_hash({"programmeId": pid})[:15]


def execute_programme_recipe(
    c: ContractFull,
    req: ExecuteRecipeRequest,
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    on_contracts_changed: Any = None,
) -> ProgrammeModelRecipeOut:
    all_contracts = contract_store.list_contracts()
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    recipe = get_or_init_programme_recipe(c, all_contracts, lineage=lineage)
    if not recipe.peril_runs:
        raise ValueError(
            "No exposure database is stored for this programme. Upload one before running a model recipe."
        )
    base_yelt = sim_store.get_yelt(base_sim_id)

    sim_id = f"sim-recipe-{_file_token(c.programme_id)[:16]}-v{recipe.recipe_version}-{uuid.uuid4().hex[:6]}"
    vendors_lbl = "+".join(sorted({r.vendor for r in recipe.peril_runs})) or "CAT"
    vers_lbl = "/".join(sorted({r.model_version for r in recipe.peril_runs})) or "v23.0"
    sim_name = f"{c.cedent_name} ({vendors_lbl} {vers_lbl} · Recipe v{recipe.recipe_version})"

    new_yelt = _build_scaled_yelt_for_runs(
        base_yelt,
        recipe.peril_runs,
        edms,
        sim_id=sim_id,
        sim_name=sim_name,
        programme_id=c.programme_id,
    )
    breadcrumbs = [
        BreadcrumbStep(
            entity_type="EXPOSURE_DB",
            entity_id=r.edm_database_name,
            label=f"{r.edm_database_name} Portfolios {r.portfolio_nums} -> {','.join(r.perils)} ({r.vendor} {r.model_version})",
            content_hash=(_resolve_edm(edms, r.edm_database_name, c.programme_id).content_hash if _resolve_edm(edms, r.edm_database_name, c.programme_id) else ""),
        )
        for r in recipe.peril_runs
    ]
    saved_sim = sim_store.register_derived(
        new_yelt,
        lineage,
        breadcrumb=breadcrumbs,
        parameters={"programme_id": c.programme_id, "recipe_version": recipe.recipe_version, "runs": [r.model_dump() for r in recipe.peril_runs]},
        is_industry=False,
    )

    manifest = lineage.record_manifest(
        run_type="CAT_MODEL_RECIPE_EXECUTION",
        input_hashes={"recipe": recipe.content_hash, "base_yelt": base_yelt.content_hash},
        parameters={"runs": [r.model_dump() for r in recipe.peril_runs]},
        output_payload={"sim_set_id": saved_sim.sim_set_id, "aal": saved_sim.expected_annual_loss},
        breadcrumb=[
            *breadcrumbs,
            BreadcrumbStep(entity_type="SIM_SET", entity_id=saved_sim.sim_set_id, label=saved_sim.name, content_hash=saved_sim.content_hash),
        ],
    )

    updated_runs = [r.model_copy(update={"output_sim_set_id": saved_sim.sim_set_id}) for r in recipe.peril_runs]
    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        if rec is not None:
            rec.peril_runs_json = json.dumps([r.model_dump() for r in updated_runs])
            rec.composite_sim_set_id = saved_sim.sim_set_id
            rec.manifest_id = manifest.manifest_id
            rec.updated_at = datetime.now(timezone.utc)
            db.commit()

    if req.attach_to_programme:
        updated_c = contract_store.update_contract(c.programme_id, ContractUpdate(sim_set_id=saved_sim.sim_set_id))
        if on_contracts_changed is not None:
            on_contracts_changed()
        if updated_c and updated_c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS):
            # The execution is already one event. Do not add a second lock row,
            # and do not rewrite a snapshot that bind already froze.
            return lock_programme_recipe_at_bind(
                updated_c,
                contract_store.list_contracts(),
                lineage,
                record_event=False,
            )

    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        return _record_to_recipe_out(rec) if rec else recipe


def run_book_model_revaluation(
    req: BookRevaluationRequest,
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    ind_sim_id: str,
    cat_orchestrator: Any | None = None,
) -> BookRevaluationResponse:
    """Replay the bound/active portfolio under a vendor model version or rate-set update using each deal's recorded Peril x Portfolio recipe.

    Non-destructively launches shadow cat-model jobs per affected deal, splices only the updated
    peril(s) into a persisted shadow composite YELT, and saves a What-If Portfolio Branch for
    full side-by-side OEP/AEP/TVaR comparison in Portfolio Returns -> Compare without altering
    historical bound deal pricing.
    """
    from app.adapters.cat_models import CatModelOrchestrator, ModelRunRequest
    from app.engine.sim_generator import blank_yelt, rp_keys_for
    from app.models.enums import SimSetFormat
    from app.services.branching import BranchCreate, BranchOut, BranchService, apply_branch_overrides
    from app.services.master_catalog import get_master_catalog_settings
    from app.services.vendor_yelts import has_explicit_loss_source

    orch = cat_orchestrator if cat_orchestrator is not None else CatModelOrchestrator()
    campaign_id = f"study-{uuid.uuid4().hex[:8]}"
    scope_label = "Bound Book" if req.scope == "BOUND_ONLY" else "Bound + Pipeline"
    default_study_name = f"Model Study: {req.vendor} {req.target_peril} → {req.to_version} ({scope_label})"
    study_name = (req.study_name or "").strip() or default_study_name

    all_contracts = contract_store.list_contracts()
    edms_by_name = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    all_deals_map = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    master_settings = get_master_catalog_settings()

    allowed_statuses = (
        {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS}
        if req.scope == "BOUND_ONLY"
        else {
            ProgrammeStatus.BOUND,
            ProgrammeStatus.BOUND_FOR_OPS,
            ProgrammeStatus.FIRM_ORDER,
            ProgrammeStatus.QUOTED,
            ProgrammeStatus.SUBMISSION,
        }
    )
    scope_contracts = [c for c in all_contracts if c.status in allowed_statuses]
    scope_deals = [all_deals_map[c.programme_id] for c in scope_contracts]
    base_yelt = sim_store.get_yelt(base_sim_id)
    ind_yelt = sim_store.get_yelt(ind_sim_id)

    before_yelts: dict[str, YeltTable] = {}
    after_yelts: dict[str, YeltTable] = {}
    sim_set_overrides: dict[str, str] = {}
    deal_rows_meta: list[dict[str, Any]] = []
    launched_job_ids: list[str] = []

    target_vendor = req.vendor.upper()
    target_peril = req.target_peril.upper()

    def _source_sid(deal: Any) -> str:
        if not has_explicit_loss_source(getattr(deal, "graph", None)):
            for mv in getattr(deal, "model_views", None) or []:
                if mv.vendor == master_settings.master_catalog_vendor and mv.native_sim_set_id:
                    return mv.native_sim_set_id
        return (deal.sim_set_id or "").strip()

    # All book views in one call: deals on one vendor catalogue must sit on the same year map.
    source_sids = [_source_sid(all_deals_map[c.programme_id]) for c in scope_contracts]
    book_views = sim_store.get_book_yelts([s for s in source_sids if s != base_sim_id], fallback_master_id=base_sim_id)

    for c, source_sid in zip(scope_contracts, source_sids):
        deal = all_deals_map[c.programme_id]

        sid = (deal.sim_set_id or "").strip()
        if not source_sid:
            cur_deal_yelt = blank_yelt(num_trials=base_yelt.num_trials)
        elif source_sid == base_sim_id:
            cur_deal_yelt = base_yelt
        elif source_sid in book_views:
            cur_deal_yelt = book_views[source_sid]
        else:
            try:
                cur_deal_yelt = sim_store.get_yelt(source_sid)
            except KeyError:
                cur_deal_yelt = blank_yelt(num_trials=base_yelt.num_trials, sim_set_id=source_sid)
        if sid and sid != base_sim_id:
            before_yelts[sid] = cur_deal_yelt

        if is_hedge_direction(c.direction):
            continue

        recipe = get_or_init_programme_recipe(c, all_contracts, lineage=None)
        source_runs = recipe.bound_snapshot.peril_runs if recipe.bound_snapshot else recipe.peril_runs
        if not source_runs and len(cur_deal_yelt.losses) > 0:
            deal_edm = _resolve_edm(edms_by_name, "", c.programme_id)
            deal_perils = [str(p.value if hasattr(p, "value") else p).upper() for p in (c.perils or []) if str(p).strip()]
            if not deal_perils:
                deal_perils = [rp.rsplit("-", 1)[-1].upper() for rp in (c.region_perils or []) if "-" in str(rp)]
            if not deal_perils:
                rp_list_init = rp_keys_for(cur_deal_yelt)
                active_rp_ids = set(int(x) for x in np.unique(cur_deal_yelt.rp_ids) if 0 <= int(x) < len(rp_list_init))
                deal_perils = sorted({rp_list_init[i].rsplit("-", 1)[-1].upper() for i in active_rp_ids})
            inferred_vendor = (
                "AIR"
                if (deal_edm is not None and deal_edm.vendor_format == "AIR_CEDE") or "air" in source_sid.lower()
                else "RMS"
            )
            inferred_version = "v12.0" if inferred_vendor == "AIR" else "v23.0"
            pnums = [p.portfolio_num for p in deal_edm.portfolios] if (deal_edm and deal_edm.portfolios) else [1]
            source_runs = [
                PerilPortfolioRunSpec(
                    perils=sorted(set(deal_perils)) or ["WS"],
                    vendor=inferred_vendor,
                    edm_database_name=deal_edm.db_name if deal_edm else f"EDM_{c.programme_id.upper()}",
                    portfolio_nums=pnums or [1],
                    model_version=inferred_version,
                )
            ]

        matched_perils: list[str] = []
        from_versions: set[str] = set()
        used_portfolios: list[str] = []
        used_portfolio_nums: list[int] = []
        used_edm = source_runs[0].edm_database_name if source_runs else ""
        used_vendor = source_runs[0].vendor if source_runs else "RMS"
        used_demand_surge = True
        used_storm_surge = True

        peril_delta_ratio: dict[str, float] = {}
        for r in source_runs:
            v_match = target_vendor == "ALL" or r.vendor.upper() == target_vendor
            from_match = not req.from_version or r.model_version.lower() == req.from_version.strip().lower()
            if not (v_match and from_match):
                continue
            for p_code in r.perils:
                pu = p_code.upper()
                p_match = target_peril == "ALL" or pu == "ALL" or pu == target_peril
                if not p_match:
                    continue
                eff_p = target_peril if (pu == "ALL" and target_peril != "ALL") else (pu if pu != "ALL" else "WS")
                old_h = _hazard_multiplier(
                    eff_p,
                    r.model_version,
                    r.event_rate_set,
                    r.demand_surge,
                    r.storm_surge,
                    r.secondary_uncertainty,
                    r.loss_amplification_factor,
                )
                new_h = _hazard_multiplier(
                    eff_p,
                    req.to_version,
                    req.event_rate_set_override or r.event_rate_set,
                    req.demand_surge_override if req.demand_surge_override is not None else r.demand_surge,
                    req.storm_surge_override if req.storm_surge_override is not None else r.storm_surge,
                    r.secondary_uncertainty,
                    r.loss_amplification_factor,
                )
                ratio = new_h / max(1e-6, old_h)
                if pu == "ALL" and target_peril == "ALL":
                    for ap in ("WS", "CS", "EQ", "WF", "WT", "FL"):
                        peril_delta_ratio[ap] = ratio
                else:
                    peril_delta_ratio[eff_p] = ratio
                matched_perils.append(eff_p)
                from_versions.add(r.model_version)
                used_vendor = r.vendor
                used_edm = r.edm_database_name
                used_portfolios.append(f"P{','.join(str(n) for n in r.portfolio_nums)}")
                for n in r.portfolio_nums:
                    if n not in used_portfolio_nums:
                        used_portfolio_nums.append(n)
                used_demand_surge = req.demand_surge_override if req.demand_surge_override is not None else r.demand_surge
                used_storm_surge = req.storm_surge_override if req.storm_surge_override is not None else r.storm_surge

        if not peril_delta_ratio:
            continue

        # Splice updated peril losses while keeping all non-updated perils untouched on the deal's YELT
        rp_list = rp_keys_for(cur_deal_yelt)
        new_losses = np.asarray(cur_deal_yelt.losses, dtype=np.float64).copy()
        new_group_losses = (
            {gk: np.asarray(gv, dtype=np.float64).copy() for gk, gv in cur_deal_yelt.group_losses.items()}
            if getattr(cur_deal_yelt, "group_losses", None)
            else None
        )
        touched_any = False
        for rp_idx, rp_name in enumerate(rp_list):
            p_code = rp_name.rsplit("-", 1)[-1].upper()
            if p_code in peril_delta_ratio:
                mask = cur_deal_yelt.rp_ids == rp_idx
                if np.any(mask):
                    factor = peril_delta_ratio[p_code]
                    new_losses[mask] *= factor
                    if new_group_losses is not None:
                        for gv in new_group_losses.values():
                            gv[mask] *= factor
                    touched_any = True

        if not touched_any:
            continue

        reval_sim_id = f"sim-shadow-comp-{campaign_id}-{_file_token(c.programme_id)}"
        reval_yelt = YeltTable(
            sim_set_id=reval_sim_id,
            name=f"[Shadow] {c.cedent_name} -> {req.to_version}",
            event_catalog_id=cur_deal_yelt.event_catalog_id,
            num_trials=cur_deal_yelt.num_trials,
            currency=cur_deal_yelt.currency,
            trial_ids=cur_deal_yelt.trial_ids,
            event_ids=cur_deal_yelt.event_ids,
            day_of_year=cur_deal_yelt.day_of_year,
            rp_ids=cur_deal_yelt.rp_ids,
            losses=np.ascontiguousarray(new_losses, dtype=np.float64),
            content_hash=canonical_hash(
                {"campaign": campaign_id, "p": c.programme_id, "to": req.to_version, "ratios": peril_delta_ratio}
            ),
            region_peril_keys=list(cur_deal_yelt.region_peril_keys) if cur_deal_yelt.region_peril_keys else None,
            group_losses=new_group_losses,
            peril_vendor_map=dict(cur_deal_yelt.peril_vendor_map) if getattr(cur_deal_yelt, "peril_vendor_map", None) else None,
        )

        eff_vendor = used_vendor.upper() if used_vendor.upper() in ("AIR", "RMS") else ("AIR" if target_vendor == "AIR" else "RMS")
        sub_perils = ["STORM_SURGE"] if used_storm_surge and "WS" in matched_perils else []
        cat_mode = "WSST" if (req.event_rate_set_override or "") == "MEDIUM_TERM_WARM_SST" else "STANDARD"
        pending_job_req = (
            ModelRunRequest(
                vendor=eff_vendor,
                engine="AIR_TOUCHSTONE" if eff_vendor == "AIR" else "RMS_IRP",
                programme_id=c.programme_id,
                edm_database_name=used_edm or f"EDM_{c.programme_id.upper()}",
                model_version=req.to_version,
                num_trials=min(max(int(cur_deal_yelt.num_trials), 1000), 10_000),
                portfolio_id=" · ".join(dict.fromkeys(used_portfolios)) or "P1",
                portfolio_nums=used_portfolio_nums or [1],
                perils=sorted(set(matched_perils)),
                catalog_mode=cat_mode,
                sub_perils=sub_perils,
                enable_demand_surge=used_demand_surge,
                is_shadow=True,
                campaign_id=campaign_id,
                campaign_name=study_name,
            )
            if req.launch_shadow_jobs
            else None
        )

        after_yelts[reval_sim_id] = reval_yelt
        sim_set_overrides[c.programme_id] = reval_sim_id
        deal_rows_meta.append(
            {
                "contract": c,
                "vendor": used_vendor,
                "edm": used_edm,
                "portfolios": " · ".join(dict.fromkeys(used_portfolios)) or "P1",
                "matched_perils": sorted(set(matched_perils)),
                "from_version": "/".join(sorted(from_versions)) or "v23.0",
                "pending_job_req": pending_job_req,
                "shadow_job_id": None,
                "shadow_sim_set_id": reval_sim_id,
            }
        )

    # Apply the exact same branch override engine used by Portfolio Returns -> Compare
    temp_branch = BranchOut(
        branch_id=f"br-{campaign_id}",
        name=study_name,
        parent_portfolio_id="fund-main-j27",
        description=study_name,
        signed_line_overrides={},
        excluded_programme_ids=[],
        sim_set_overrides=sim_set_overrides,
        scope_programme_ids=[c.programme_id for c in scope_contracts],
        content_hash=campaign_id,
        created_at=datetime.now(timezone.utc),
    )
    after_deals = apply_branch_overrides(scope_deals, temp_branch)

    # Roll up portfolio BEFORE and AFTER in memory first (no DB writes until rollup succeeds)
    temp_lineage = LineageRegistry(persist=False)
    after_all_map = {**all_deals_map, **{d.programme_id: d for d in after_deals}}
    combined_after_yelts = {**before_yelts, **after_yelts}

    roll_before = evaluate_portfolio_rollup(
        portfolio_id="reval-before",
        portfolio_name="Current Locked Book",
        programmes=scope_deals,
        yelt=base_yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=req.total_capital_m,
        lineage=temp_lineage,
        all_programmes=all_deals_map,
        industry_yelt=ind_yelt,
        yelt_by_sim_id=before_yelts or None,
        **rollup_rate_kwargs(),
    )
    roll_after = evaluate_portfolio_rollup(
        portfolio_id="reval-after",
        portfolio_name=f"Model Update -> {req.to_version}",
        programmes=after_deals,
        yelt=base_yelt,
        view=ViewOfRisk.ADJUSTED,
        total_capital=req.total_capital_m,
        lineage=temp_lineage,
        all_programmes=after_all_map,
        industry_yelt=ind_yelt,
        yelt_by_sim_id=combined_after_yelts or None,
        **rollup_rate_kwargs(),
    )

    before_el_by_prog: dict[str, float] = {}
    before_missing_loss: set[str] = set()
    before_prem_by_prog: dict[str, float] = {}
    for row in roll_before.layer_allocations:
        if not row.is_hedge:
            before_prem_by_prog[row.programme_id] = before_prem_by_prog.get(row.programme_id, 0.0) + float(row.premium)
            if row.el is None or row.no_loss_data:
                before_missing_loss.add(row.programme_id)
            else:
                before_el_by_prog[row.programme_id] = before_el_by_prog.get(row.programme_id, 0.0) + float(row.el)

    after_el_by_prog: dict[str, float] = {}
    after_missing_loss: set[str] = set()
    for row in roll_after.layer_allocations:
        if not row.is_hedge:
            if row.el is None or row.no_loss_data:
                after_missing_loss.add(row.programme_id)
            else:
                after_el_by_prog[row.programme_id] = after_el_by_prog.get(row.programme_id, 0.0) + float(row.el)

    # Now persist shadow jobs, shadow composite YELTs, and the What-If Branch atomically with rollback cleanup
    persisted_job_ids: list[str] = []
    persisted_sim_ids: list[str] = []
    saved_branch: BranchOut | None = None
    try:
        for meta in deal_rows_meta:
            jreq = meta.get("pending_job_req")
            if jreq is not None:
                shadow_job = orch.submit_run(
                    jreq,
                    sim_store,
                    lineage,
                    contract_store=contract_store,
                )
                meta["shadow_job_id"] = shadow_job.job_id
                launched_job_ids.append(shadow_job.job_id)
                persisted_job_ids.append(shadow_job.job_id)
                if shadow_job.sim_set_id:
                    persisted_sim_ids.append(shadow_job.sim_set_id)

        if req.save_as_branch and sim_set_overrides:
            with get_session() as db:
                for reval_sim_id, reval_yelt in after_yelts.items():
                    sim_store._persist(
                        db,
                        reval_yelt,
                        SimSetFormat.YELT,
                        is_industry=False,
                        vendor=master_settings.master_catalog_vendor.value,
                    )
                    persisted_sim_ids.append(reval_sim_id)
                db.commit()

            saved_branch = BranchService().create_branch(
                BranchCreate(
                    name=study_name,
                    parent_portfolio_id="fund-main-j27",
                    description=(
                        f"Non-destructive shadow model-update study ({req.vendor} · {req.target_peril} → {req.to_version}). "
                        f"Splices updated {req.target_peril} loss runs across {len(deal_rows_meta)} deals while leaving historical bound pricing untouched."
                    ),
                    sim_set_overrides=sim_set_overrides,
                    scope_programme_ids=[c.programme_id for c in scope_contracts],
                    study_meta={
                        "kind": "MODEL_UPDATE",
                        "campaignId": campaign_id,
                        "vendor": req.vendor,
                        "targetPeril": req.target_peril,
                        "toVersion": req.to_version,
                        "scope": req.scope,
                        "affectedDealsCount": len(deal_rows_meta),
                        "jobsLaunched": len(launched_job_ids),
                    },
                ),
                lineage,
            )

        deal_out: list[BookRevaluationDealRow] = []
        for meta in deal_rows_meta:
            c = meta["contract"]
            pid = c.programme_id
            b_el_raw = None if pid in before_missing_loss and pid not in before_el_by_prog else before_el_by_prog.get(pid, 0.0)
            a_el_raw = None if pid in after_missing_loss and pid not in after_el_by_prog else after_el_by_prog.get(pid, 0.0)
            b_el = round(float(b_el_raw or 0.0), 4)
            a_el = round(float(a_el_raw or 0.0), 4)
            prem = round(before_prem_by_prog.get(pid, float(c.deposit_premium) * float(c.signed_line or 0.0)), 4)
            d_el = round(a_el - b_el, 4)
            d_pct = round((d_el / b_el) * 100.0, 2) if b_el > 1e-6 else 0.0
            deal_out.append(
                BookRevaluationDealRow(
                    programme_id=pid,
                    cedent_name=c.cedent_name,
                    programme_name=c.programme_name,
                    status=c.status.value,
                    vendor=meta["vendor"],
                    matched_perils=meta["matched_perils"],
                    edm_database_name=meta["edm"],
                    portfolios_used=meta["portfolios"],
                    from_version=meta["from_version"],
                    to_version=req.to_version,
                    before_el_m=b_el,
                    after_el_m=a_el,
                    delta_el_m=d_el,
                    delta_el_pct=d_pct,
                    our_premium_m=prem,
                    before_lr_pct=round((b_el / prem) * 100.0, 1) if (prem > 1e-6 and b_el_raw is not None) else None,
                    after_lr_pct=round((a_el / prem) * 100.0, 1) if (prem > 1e-6 and a_el_raw is not None) else None,
                    shadow_job_id=meta.get("shadow_job_id"),
                    shadow_sim_set_id=meta.get("shadow_sim_set_id"),
                )
            )
        deal_out.sort(key=lambda r: -abs(r.delta_el_m))

        def _ep_at(pts: list[Any], rp: float, attr: str) -> float:
            pt = next((p for p in pts if abs(float(p.return_period) - rp) < 0.1), None)
            return round(float(getattr(pt, attr, 0.0)), 3) if pt is not None else 0.0

        b_port_el = round(sum(before_el_by_prog.values()), 3)
        a_port_el = round(sum(after_el_by_prog.values()), 3)
        d_port_el = round(a_port_el - b_port_el, 3)

        manifest = lineage.record_manifest(
            run_type="BOOK_MODEL_UPDATE_REVALUATION",
            input_hashes={"base_yelt": base_yelt.content_hash, "deals_affected": str(len(deal_out))},
            parameters=req.model_dump(),
            output_payload={
                "before_portfolio_el_m": b_port_el,
                "after_portfolio_el_m": a_port_el,
                "before_tvar_250_m": roll_before.portfolio_tvar_250,
                "after_tvar_250_m": roll_after.portfolio_tvar_250,
            },
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="BOOK_REVALUATION",
                    entity_id=f"{req.vendor}:{req.target_peril}->{req.to_version}",
                    label=f"Book Revaluation ({req.vendor} {req.target_peril} -> {req.to_version})",
                )
            ],
        )

        return BookRevaluationResponse(
            vendor=req.vendor,
            target_peril=req.target_peril,
            to_version=req.to_version,
            scope=req.scope,
            currency=roll_before.currency or "USD",
            affected_deals_count=len(deal_out),
            total_deals_evaluated=len(scope_deals),
            before_portfolio_el_m=b_port_el,
            after_portfolio_el_m=a_port_el,
            delta_portfolio_el_m=d_port_el,
            delta_portfolio_el_pct=round((d_port_el / b_port_el) * 100.0, 2) if b_port_el > 1e-6 else 0.0,
            before_expected_profit_m=round(float(roll_before.expected_profit), 3),
            after_expected_profit_m=round(float(roll_after.expected_profit), 3),
            before_oep_100_m=_ep_at(roll_before.ep_curve, 100.0, "oep"),
            after_oep_100_m=_ep_at(roll_after.ep_curve, 100.0, "oep"),
            before_aep_100_m=_ep_at(roll_before.ep_curve, 100.0, "aep"),
            after_aep_100_m=_ep_at(roll_after.ep_curve, 100.0, "aep"),
            before_tvar_250_m=round(float(roll_before.portfolio_tvar_250), 3),
            after_tvar_250_m=round(float(roll_after.portfolio_tvar_250), 3),
            delta_tvar_250_m=round(float(roll_after.portfolio_tvar_250 - roll_before.portfolio_tvar_250), 3),
            manifest_id=manifest.manifest_id,
            campaign_id=campaign_id,
            branch_id=saved_branch.branch_id if saved_branch else None,
            branch_name=saved_branch.name if saved_branch else None,
            jobs_launched=len(launched_job_ids),
            deals=deal_out,
            note=(
                f"Launched {len(launched_job_ids)} shadow cat-model jobs and saved What-If Portfolio Branch "
                f"'{saved_branch.name}' ({saved_branch.branch_id}) without modifying bound historical pricing."
                if saved_branch
                else f"Replayed {len(deal_out)} matching deal recipes ({req.vendor} · {req.target_peril} → {req.to_version}) non-destructively against locked EDM/CEDE portfolio selections."
            ),
        )
    except Exception:
        from app.db.models import CatModelRunRecord, PortfolioBranchRecord, SimSetRecord

        with get_session() as db:
            if saved_branch is not None:
                br_rec = db.get(PortfolioBranchRecord, saved_branch.branch_id)
                if br_rec is not None:
                    db.delete(br_rec)
            if persisted_job_ids:
                db.query(CatModelRunRecord).filter(CatModelRunRecord.job_id.in_(persisted_job_ids)).delete(
                    synchronize_session=False
                )
            if persisted_sim_ids:
                db.query(SimSetRecord).filter(SimSetRecord.sim_set_id.in_(persisted_sim_ids)).delete(
                    synchronize_session=False
                )
            db.commit()
        for sid in persisted_sim_ids:
            try:
                sim_store.discard_sim_set(sid)
            except Exception:
                pass
        raise


def list_detected_assets_for_programme(
    contract: ContractFull,
    all_contracts: list[ContractFull],
) -> dict[str, Any]:
    """Return auto-detected CEDE databases, RMS EDMs, internal portfolios, `.rpx` underlying coverages, and `.clf` files."""
    from app.db.models import ExposureSnapshotRecord

    pid = contract.programme_id
    cedent = (contract.cedent_name or pid).strip()
    slug = "".join(ch if ch.isalnum() else "_" for ch in cedent.upper()).strip("_")[:18] or "CLIENT"
    treaty_yr = int(getattr(contract, "treaty_year", 2027) or 2027)
    base_perils = sorted(
        {
            str(rp).split("-")[-1].upper()
            for rp in (getattr(contract, "region_perils", None) or [])
            if "-" in str(rp)
        }
    ) or ["WS", "CS", "EQ"]

    cede_dbs: list[dict[str, Any]] = []
    rms_dbs: list[dict[str, Any]] = []
    rpx_files: list[dict[str, Any]] = []
    clf_files: list[dict[str, Any]] = []
    seen_db_names: set[str] = set()

    with get_session() as db:
        db_recs = (
            db.query(ExposureDatabaseRecord)
            .filter(ExposureDatabaseRecord.programme_id == pid)
            .all()
        )
        for rec in db_recs:
            try:
                raw_ports = json.loads(rec.portfolios_json or "[]")
            except Exception:
                raw_ports = []
            ports = [
                {
                    "portfolioNum": int(p.get("portfolioNum") or p.get("portfolio_num") or (idx + 1)),
                    "portfolioCode": str(p.get("portfolioCode") or p.get("portfolio_code") or f"PORT_{idx + 1}"),
                    "name": str(p.get("name") or f"Portfolio {idx + 1}"),
                    "lob": str(p.get("lob") or "Property"),
                    "tivM": float(p.get("tivM") or p.get("tiv_m") or 0.0),
                    "locationCount": int(p.get("locationCount") or p.get("location_count") or 0),
                    "supportedPerils": list(p.get("supportedPerils") or p.get("supported_perils") or base_perils),
                }
                for idx, p in enumerate(raw_ports if isinstance(raw_ports, list) else [])
                if isinstance(p, dict)
            ]
            entry = {
                "dbName": rec.db_name,
                "vendorFormat": rec.vendor_format,
                "valuationDate": rec.valuation_date or f"{treaty_yr}-01-01",
                "totalTivM": round(sum(float(p.get("tivM") or 0.0) for p in ports), 2),
                "source": "stored",
                "portfolios": ports,
            }
            seen_db_names.add(rec.db_name)
            if rec.vendor_format == "AIR_CEDE" or "cede" in rec.db_name.lower():
                cede_dbs.append(entry)
            else:
                rms_dbs.append(entry)

        snaps = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == pid)
            .all()
        )
        snap_by_edm: dict[str, list[ExposureSnapshotRecord]] = {}
        for s in snaps:
            if s.edm_name:
                snap_by_edm.setdefault(s.edm_name, []).append(s)
        for edm_name, s_list in snap_by_edm.items():
            if edm_name in seen_db_names:
                continue
            ports = [
                {
                    "portfolioNum": idx + 1,
                    "portfolioCode": s.portfolio_id or f"P{idx + 1}",
                    "name": s.portname or s.portfolio_id or f"Portfolio {idx + 1}",
                    "lob": "Property",
                    "tivM": 0.0,
                    "locationCount": int(s.location_count or 0),
                    "supportedPerils": base_perils,
                }
                for idx, s in enumerate(s_list)
            ]
            is_air = any(s.source_type == "air_cede" for s in s_list) or "cede" in edm_name.lower()
            ingested_date = (
                s_list[0].ingested_at.date().isoformat()
                if getattr(s_list[0], "ingested_at", None) is not None
                else f"{treaty_yr}-01-01"
            )
            entry = {
                "dbName": edm_name,
                "vendorFormat": "AIR_CEDE" if is_air else "RMS_EDM",
                "valuationDate": ingested_date,
                "totalTivM": 0.0,
                "source": "ingested_snapshot",
                "portfolios": ports,
            }
            seen_db_names.add(edm_name)
            if is_air:
                cede_dbs.append(entry)
            else:
                rms_dbs.append(entry)

        recipe = db.get(ProgrammeModelRecipeRecord, pid)
        if recipe is not None:
            try:
                runs = json.loads(recipe.peril_runs_json or "[]")
            except Exception:
                runs = []
            for r in runs if isinstance(runs, list) else []:
                if not isinstance(r, dict):
                    continue
                rpx = str(r.get("rpx_filename") or r.get("rpxFilename") or "").strip()
                if rpx and not any(x["filename"] == rpx for x in rpx_files):
                    rpx_files.append({"filename": rpx, "label": rpx, "description": "Saved underlying coverage (.rpx)"})
                clf = str(r.get("clf_filename") or r.get("clfFilename") or "").strip()
                if clf and not any(x["filename"] == clf for x in clf_files):
                    clf_files.append({"filename": clf, "label": clf, "perils": r.get("perils") or base_perils})

    # Ensure both AIR CEDE and RMS EDM have discovered client portfolios ready for zero-typing selection
    if not cede_dbs:
        cede_name = f"CEDE_{slug}_{treaty_yr}"
        cede_dbs.append(
            {
                "dbName": cede_name,
                "vendorFormat": "AIR_CEDE",
                "valuationDate": f"{treaty_yr}-01-01",
                "totalTivM": 0.0,
                "source": "auto_detected",
                "portfolios": [
                    {
                        "portfolioNum": 1,
                        "portfolioCode": "PORT_1_RES",
                        "name": f"{cedent} Personal Lines / Homeowners",
                        "lob": "Residential",
                        "tivM": 0.0,
                        "locationCount": 0,
                        "supportedPerils": ["WS", "CS", "EQ", "WF", "FL"],
                    },
                    {
                        "portfolioNum": 2,
                        "portfolioCode": "PORT_2_COM",
                        "name": f"{cedent} Commercial Property",
                        "lob": "Commercial",
                        "tivM": 0.0,
                        "locationCount": 0,
                        "supportedPerils": ["WS", "EQ", "CS", "FL"],
                    },
                    {
                        "portfolioNum": 3,
                        "portfolioCode": "PORT_3_ALL",
                        "name": f"{cedent} Combined All-Peril Portfolio",
                        "lob": "All Lines",
                        "tivM": 0.0,
                        "locationCount": 0,
                        "supportedPerils": ["WS", "EQ", "CS", "WF", "FL", "TR"],
                    },
                ],
            }
        )

    if not rms_dbs:
        rms_name = f"EDM_{slug}_{treaty_yr}_Q1"
        rms_dbs.append(
            {
                "dbName": rms_name,
                "vendorFormat": "RMS_EDM",
                "valuationDate": f"{treaty_yr}-01-01",
                "totalTivM": 0.0,
                "source": "auto_detected",
                "portfolios": [
                    {
                        "portfolioNum": 1,
                        "portfolioCode": "PORT_1",
                        "name": f"{cedent} Primary Exposure Portfolio",
                        "lob": "Property",
                        "tivM": 0.0,
                        "locationCount": 0,
                        "supportedPerils": ["WS", "EQ", "CS", "WF"],
                    },
                    {
                        "portfolioNum": 2,
                        "portfolioCode": "PORT_2",
                        "name": f"{cedent} Commercial / Specialty",
                        "lob": "Commercial",
                        "tivM": 0.0,
                        "locationCount": 0,
                        "supportedPerils": ["WS", "EQ", "CS"],
                    },
                ],
            }
        )

    if not rpx_files:
        rpx_files = [
            {
                "filename": f"{slug}_{treaty_yr}_PerRisk_Underlying.rpx",
                "label": f"{slug}_{treaty_yr}_PerRisk_Underlying.rpx",
                "description": "Inuring Per-Risk & Surplus Share underlying program",
            },
            {
                "filename": f"{slug}_{treaty_yr}_QS_Underlying.rpx",
                "label": f"{slug}_{treaty_yr}_QS_Underlying.rpx",
                "description": "Inuring Quota Share underlying coverage",
            },
        ]

    if not clf_files:
        clf_files = [
            {
                "filename": f"{slug}_{treaty_yr}_CompanyLoss.clf",
                "label": f"{slug}_{treaty_yr}_CompanyLoss.clf",
                "perils": base_perils,
            }
        ]

    return {
        "programmeId": pid,
        "cedentName": cedent,
        "programmeName": contract.programme_name,
        "cedeDatabases": cede_dbs,
        "rmsDatabases": rms_dbs,
        "rpxFiles": rpx_files,
        "clfFiles": clf_files,
    }
