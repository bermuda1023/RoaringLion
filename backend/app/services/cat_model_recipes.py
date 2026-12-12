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
from app.exposure.catalog import build_client_exposure_detail
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep, ProgrammeDeal
from app.models.enums import ProgrammeStatus, ViewOfRisk, is_hedge_direction
from app.models.phase1 import ContractFull, ContractUpdate
from app.services.contracts import ContractStore, contract_to_programme_deal
from app.services.lineage import LineageRegistry, canonical_hash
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
    edm_database_name: str
    portfolio_nums: list[int] = Field(default_factory=lambda: [1])
    model_version: str = "v23.0"
    event_rate_set: EventRateSet = "LONG_TERM"
    demand_surge: bool = True
    storm_surge: bool = True
    secondary_uncertainty: bool = True
    loss_amplification_factor: float = Field(default=1.0, ge=0.5, le=3.0)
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
    target_peril: str = "WS"  # WS | CS | EQ | WF | ALL
    from_version: str | None = None
    to_version: str = "v24.0"
    event_rate_set_override: EventRateSet | None = None
    demand_surge_override: bool | None = None
    storm_surge_override: bool | None = None
    scope: Literal["BOUND_ONLY", "BOUND_AND_PIPELINE"] = "BOUND_ONLY"
    total_capital_m: float = 450.0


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


class BookRevaluationResponse(CamelModel):
    vendor: str
    target_peril: str
    to_version: str
    scope: str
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
    deals: list[BookRevaluationDealRow] = Field(default_factory=list)
    note: str = ""


# Deterministic vendor-version & setting hazard multipliers relative to baseline v23.0 / v11.0 Long-Term
_MODEL_VERSION_HAZARD: dict[str, dict[str, float]] = {
    "v21.0": {"WS": 0.91, "CS": 0.86, "EQ": 0.96, "WF": 0.84, "DEFAULT": 0.92},
    "v22.0": {"WS": 0.95, "CS": 0.92, "EQ": 0.98, "WF": 0.90, "DEFAULT": 0.95},
    "v23": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "DEFAULT": 1.00},
    "v23.0": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "DEFAULT": 1.00},
    "v24": {"WS": 1.09, "CS": 1.16, "EQ": 1.03, "WF": 1.21, "DEFAULT": 1.10},
    "v24.0": {"WS": 1.09, "CS": 1.16, "EQ": 1.03, "WF": 1.21, "DEFAULT": 1.10},
    "v25.0": {"WS": 1.14, "CS": 1.22, "EQ": 1.05, "WF": 1.28, "DEFAULT": 1.15},
    "v10.0": {"WS": 0.93, "CS": 0.89, "EQ": 0.97, "WF": 0.88, "DEFAULT": 0.93},
    "v11.0": {"WS": 1.00, "CS": 1.00, "EQ": 1.00, "WF": 1.00, "DEFAULT": 1.00},
    "v12.0": {"WS": 1.08, "CS": 1.18, "EQ": 1.04, "WF": 1.24, "DEFAULT": 1.12},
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


def _synthesize_edm_for_contract(c: ContractFull) -> ExposureDatabaseOut:
    """Synthesize a realistic multi-portfolio EDM or CEDE catalog entry from the client's Exposure Eclipse profile."""
    detail = build_client_exposure_detail(c)
    is_air = "EQ" in [p.value for p in c.perils] and "WS" not in [p.value for p in c.perils]
    vendor_fmt: VendorFormat = "AIR_CEDE" if is_air else "RMS_EDM"
    prefix = "CEDE" if vendor_fmt == "AIR_CEDE" else "EDM"
    db_name = detail.edm_database_name or f"{prefix}_{c.programme_id.upper().replace('-', '_')}"
    total_tiv = max(100.0, float(detail.total_tiv_m or 2500.0))
    total_locs = max(500, int(detail.location_count or 25_000))
    perils = [p.value for p in c.perils] or ["WS", "CS", "EQ"]

    # Realistic 4-portfolio internal structure inside the EDM / CEDE seed file
    portfolios = [
        EdmPortfolioItem(
            portfolio_num=1,
            portfolio_code="PORT_1_RES_COAST",
            name="Portfolio 1 — Personal Lines Coastal & Tier-1",
            lob="Personal Property",
            region="US Coastal",
            tiv_m=round(total_tiv * 0.38, 2),
            location_count=int(total_locs * 0.44),
            geocoding_pct=98.6,
            supported_perils=list(dict.fromkeys([*perils, "WS"])),
        ),
        EdmPortfolioItem(
            portfolio_num=2,
            portfolio_code="PORT_2_COMM",
            name="Portfolio 2 — Commercial & Middle-Market Property",
            lob="Commercial Property",
            region="Multi-Region",
            tiv_m=round(total_tiv * 0.27, 2),
            location_count=int(total_locs * 0.19),
            geocoding_pct=97.2,
            supported_perils=list(dict.fromkeys([*perils, "WS", "EQ"])),
        ),
        EdmPortfolioItem(
            portfolio_num=3,
            portfolio_code="PORT_3_HAB_CONDO",
            name="Portfolio 3 — Habitational / High-Value Frame",
            lob="Habitational",
            region="Sunbelt & West",
            tiv_m=round(total_tiv * 0.15, 2),
            location_count=int(total_locs * 0.12),
            geocoding_pct=96.4,
            supported_perils=list(dict.fromkeys([*perils, "WS", "WF"])),
        ),
        EdmPortfolioItem(
            portfolio_num=4,
            portfolio_code="PORT_4_INLAND_SCS",
            name="Portfolio 4 — Inland / Roof-Age & Hail-Deductible Schedule",
            lob="Inland Property (SCS/Hail)",
            region="Midwest & Plains",
            tiv_m=round(total_tiv * 0.20, 2),
            location_count=int(total_locs * 0.25),
            geocoding_pct=95.8,
            supported_perils=["CS", "WS", "WF", "FL"],
        ),
    ]
    c_hash = canonical_hash({"db_name": db_name, "vendor_format": vendor_fmt, "portfolios": [p.model_dump() for p in portfolios]})
    return ExposureDatabaseOut(
        db_name=db_name,
        vendor_format=vendor_fmt,
        cedent_name=c.cedent_name,
        programme_id=c.programme_id,
        valuation_date=c.inception_date or f"{c.treaty_year}-01-01",
        currency=c.currency,
        total_tiv_m=round(sum(p.tiv_m for p in portfolios), 2),
        total_locations=sum(p.location_count for p in portfolios),
        portfolios=portfolios,
        content_hash=c_hash,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


def ensure_exposure_databases_seeded(contracts: list[ContractFull]) -> list[ExposureDatabaseOut]:
    """Ensure every active non-hedge contract has an inspectable multi-portfolio EDM/CEDE record in SQLite/Postgres."""
    with get_session() as db:
        existing = {r.db_name: r for r in db.query(ExposureDatabaseRecord).all()}
        added = False
        for c in contracts:
            if is_hedge_direction(c.direction):
                continue
            synth = _synthesize_edm_for_contract(c)
            if synth.db_name not in existing:
                rec = ExposureDatabaseRecord(
                    db_name=synth.db_name,
                    vendor_format=synth.vendor_format,
                    cedent_name=synth.cedent_name,
                    programme_id=c.programme_id,
                    valuation_date=synth.valuation_date,
                    currency=synth.currency,
                    portfolios_json=json.dumps([p.model_dump() for p in synth.portfolios]),
                    content_hash=synth.content_hash,
                )
                db.add(rec)
                existing[synth.db_name] = rec
                added = True
        if added:
            db.commit()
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


def _compute_peril_tiv_map(
    runs: list[PerilPortfolioRunSpec],
    edms_by_name: dict[str, ExposureDatabaseOut],
) -> tuple[list[PerilPortfolioRunSpec], dict[str, float]]:
    peril_tiv: dict[str, float] = {}
    enriched: list[PerilPortfolioRunSpec] = []
    for r in runs:
        edm = edms_by_name.get(r.edm_database_name)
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


def _default_runs_for_contract(c: ContractFull, edm: ExposureDatabaseOut) -> list[PerilPortfolioRunSpec]:
    perils = [p.value.upper() for p in c.perils] or ["WS"]
    vendor = "AIR" if edm.vendor_format == "AIR_CEDE" else "RMS"
    ver = "v11.0" if vendor == "AIR" else "v23.0"
    runs: list[PerilPortfolioRunSpec] = []
    if "WS" in perils and ("CS" in perils or len(perils) >= 2):
        # Classic split-portfolio setup: Portfolios [1, 2, 3] for Hurricane (WS), Portfolio [4] for SCS (CS) / secondary
        runs.append(
            PerilPortfolioRunSpec(
                run_id=f"prun-{c.programme_id[:8]}-ws",
                perils=["WS"],
                vendor=vendor,
                edm_database_name=edm.db_name,
                portfolio_nums=[1, 2, 3],
                model_version=ver,
                event_rate_set="LONG_TERM",
                demand_surge=True,
                storm_surge=True,
                secondary_uncertainty=True,
            )
        )
        other_perils = [p for p in perils if p != "WS"] or ["CS"]
        runs.append(
            PerilPortfolioRunSpec(
                run_id=f"prun-{c.programme_id[:8]}-sec",
                perils=other_perils,
                vendor=vendor,
                edm_database_name=edm.db_name,
                portfolio_nums=[4] if len(edm.portfolios) >= 4 else [1],
                model_version=ver,
                event_rate_set="LONG_TERM",
                demand_surge=True,
                storm_surge=False,
                secondary_uncertainty=True,
            )
        )
    else:
        runs.append(
            PerilPortfolioRunSpec(
                run_id=f"prun-{c.programme_id[:8]}-all",
                perils=perils,
                vendor=vendor,
                edm_database_name=edm.db_name,
                portfolio_nums=[1, 2, 3],
                model_version=ver,
                event_rate_set="LONG_TERM",
                demand_surge=True,
                storm_surge=("WS" in perils),
                secondary_uncertainty=True,
            )
        )
    return runs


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


def get_or_init_programme_recipe(
    c: ContractFull,
    all_contracts: list[ContractFull],
    lineage: LineageRegistry | None = None,
) -> ProgrammeModelRecipeOut:
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        if rec is not None:
            return _record_to_recipe_out(rec)

        synth_edm = _synthesize_edm_for_contract(c)
        edm = edms.get(synth_edm.db_name, synth_edm)
        runs = _default_runs_for_contract(c, edm)
        runs, tiv_map = _compute_peril_tiv_map(runs, {**edms, edm.db_name: edm})
        r_hash = canonical_hash({"programme_id": c.programme_id, "runs": [r.model_dump() for r in runs]})
        is_bound = c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)
        now = datetime.now(timezone.utc)

        snap_json: str | None = None
        if is_bound:
            snap = BoundModelSnapshot(
                locked_at=now.isoformat(),
                programme_id=c.programme_id,
                treaty_year=c.treaty_year,
                status_at_lock=c.status.value,
                recipe_version=1,
                recipe_hash=r_hash,
                sim_set_id=c.sim_set_id,
                graph_hash=c.graph.content_hash,
                uplift_hash=c.uplift_set.content_hash,
                peril_runs=runs,
                peril_exposure_tiv_m=tiv_map,
            )
            snap_json = snap.model_dump_json()

        rec = ProgrammeModelRecipeRecord(
            programme_id=c.programme_id,
            recipe_version=1,
            status="LOCKED_AT_BIND" if is_bound else "DRAFT",
            peril_runs_json=json.dumps([r.model_dump() for r in runs]),
            peril_exposure_tiv_json=json.dumps(tiv_map),
            composite_sim_set_id=c.sim_set_id,
            content_hash=r_hash,
            bound_snapshot_json=snap_json,
            locked_at=now if is_bound else None,
            updated_at=now,
        )
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return _record_to_recipe_out(rec)


def save_programme_recipe(
    c: ContractFull,
    req: ProgrammeModelRecipeSaveRequest,
    all_contracts: list[ContractFull],
) -> ProgrammeModelRecipeOut:
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    runs, tiv_map = _compute_peril_tiv_map(req.peril_runs, edms)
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


def lock_programme_recipe_at_bind(
    c: ContractFull,
    all_contracts: list[ContractFull],
    lineage: LineageRegistry,
) -> ProgrammeModelRecipeOut:
    """Freeze an immutable modeling snapshot + lineage breadcrumb when a deal is bound."""
    cur = get_or_init_programme_recipe(c, all_contracts, lineage=lineage)
    now = datetime.now(timezone.utc)
    breadcrumbs = [
        BreadcrumbStep(
            entity_type="EDM_PORTFOLIO_RECIPE",
            entity_id=f"{r.edm_database_name}[{','.join(str(n) for n in r.portfolio_nums)}]",
            label=f"{r.vendor} {r.model_version} ({','.join(r.perils)}) · Portfolios {r.portfolio_nums}",
        )
        for r in cur.peril_runs
    ]
    breadcrumbs.append(
        BreadcrumbStep(
            entity_type="PROGRAMME_BIND_LOCK",
            entity_id=c.programme_id,
            label=f"{c.cedent_name} — {c.programme_name} ({c.status.value})",
            version=f"v{cur.recipe_version}",
            content_hash=cur.content_hash,
        )
    )
    manifest = lineage.record_manifest(
        run_type="CAT_RECIPE_BIND_LOCK",
        input_hashes={
            "recipe": cur.content_hash,
            "sim_set": c.sim_set_id,
            "graph": c.graph.content_hash,
            "uplift": c.uplift_set.content_hash,
        },
        parameters={"peril_runs": [r.model_dump() for r in cur.peril_runs]},
        output_payload={"programme_id": c.programme_id, "peril_exposure_tiv_m": cur.peril_exposure_tiv_m},
        breadcrumb=breadcrumbs,
    )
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
        manifest_id=manifest.manifest_id,
    )
    with get_session() as db:
        rec = db.get(ProgrammeModelRecipeRecord, c.programme_id)
        if rec is not None:
            rec.status = "LOCKED_AT_BIND"
            rec.manifest_id = manifest.manifest_id
            rec.bound_snapshot_json = snap.model_dump_json()
            rec.locked_at = now
            rec.updated_at = now
            db.commit()
            db.refresh(rec)
            return _record_to_recipe_out(rec)
    return cur


def _build_scaled_yelt_for_runs(
    base_yelt: YeltTable,
    runs: list[PerilPortfolioRunSpec],
    edms_by_name: dict[str, ExposureDatabaseOut],
    *,
    sim_id: str,
    sim_name: str,
) -> YeltTable:
    """Apply per-peril portfolio share & vendor model-version/setting hazard calibration to build a composite YELT."""
    losses = np.asarray(base_yelt.losses, dtype=np.float64).copy()
    rp_ids = base_yelt.rp_ids

    # Map peril -> multiplicative factor from portfolio selection + model settings
    peril_factor: dict[str, float] = {}
    for r in runs:
        edm = edms_by_name.get(r.edm_database_name)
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
    base_yelt = sim_store.get_yelt(base_sim_id)

    sim_id = f"sim-recipe-{c.programme_id[:16]}-v{recipe.recipe_version}-{uuid.uuid4().hex[:6]}"
    vendors_lbl = "+".join(sorted({r.vendor for r in recipe.peril_runs})) or "CAT"
    vers_lbl = "/".join(sorted({r.model_version for r in recipe.peril_runs})) or "v23.0"
    sim_name = f"{c.cedent_name} ({vendors_lbl} {vers_lbl} · Recipe v{recipe.recipe_version})"

    new_yelt = _build_scaled_yelt_for_runs(base_yelt, recipe.peril_runs, edms, sim_id=sim_id, sim_name=sim_name)
    breadcrumbs = [
        BreadcrumbStep(
            entity_type="EXPOSURE_DB",
            entity_id=r.edm_database_name,
            label=f"{r.edm_database_name} Portfolios {r.portfolio_nums} -> {','.join(r.perils)} ({r.vendor} {r.model_version})",
            content_hash=edms[r.edm_database_name].content_hash if r.edm_database_name in edms else "",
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
            return lock_programme_recipe_at_bind(updated_c, contract_store.list_contracts(), lineage)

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
) -> BookRevaluationResponse:
    """Replay the bound/active portfolio under a vendor model version or rate-set update using each deal's recorded Peril x Portfolio recipe."""
    all_contracts = contract_store.list_contracts()
    edms = {e.db_name: e for e in ensure_exposure_databases_seeded(all_contracts)}
    all_deals_map = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}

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
    after_deals: list[ProgrammeDeal] = []
    deal_rows_meta: list[dict[str, Any]] = []

    target_vendor = req.vendor.upper()
    target_peril = req.target_peril.upper()

    for c in scope_contracts:
        deal = all_deals_map[c.programme_id]
        try:
            cur_deal_yelt = sim_store.get_yelt(deal.sim_set_id)
        except KeyError:
            cur_deal_yelt = base_yelt
        if deal.sim_set_id != base_sim_id:
            before_yelts[deal.sim_set_id] = cur_deal_yelt

        if is_hedge_direction(c.direction):
            after_deals.append(deal)
            continue

        recipe = get_or_init_programme_recipe(c, all_contracts, lineage=None)
        source_runs = recipe.bound_snapshot.peril_runs if recipe.bound_snapshot else recipe.peril_runs

        matched_perils: list[str] = []
        from_versions: set[str] = set()
        used_portfolios: list[str] = []
        used_edm = source_runs[0].edm_database_name if source_runs else ""
        used_vendor = source_runs[0].vendor if source_runs else "RMS"

        # Compute peril-level ratio between updated settings and recorded settings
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
                    for ap in ("WS", "CS", "EQ", "WF", "FL"):
                        peril_delta_ratio[ap] = ratio
                else:
                    peril_delta_ratio[eff_p] = ratio
                matched_perils.append(eff_p)
                from_versions.add(r.model_version)
                used_vendor = r.vendor
                used_edm = r.edm_database_name
                used_portfolios.append(f"P{','.join(str(n) for n in r.portfolio_nums)}")

        if not peril_delta_ratio:
            after_deals.append(deal)
            continue

        # Scale matching region-peril events in cur_deal_yelt by peril_delta_ratio
        new_losses = np.asarray(cur_deal_yelt.losses, dtype=np.float64).copy()
        touched_any = False
        for rp_idx, rp_name in enumerate(REGION_PERILS):
            p_code = rp_name.rsplit("-", 1)[-1].upper()
            if p_code in peril_delta_ratio:
                mask = cur_deal_yelt.rp_ids == rp_idx
                if np.any(mask):
                    new_losses[mask] *= peril_delta_ratio[p_code]
                    touched_any = True

        if not touched_any:
            after_deals.append(deal)
            continue

        reval_sim_id = f"sim-reval-{c.programme_id}"
        reval_yelt = YeltTable(
            sim_set_id=reval_sim_id,
            name=f"{cur_deal_yelt.name} -> {req.to_version}",
            event_catalog_id=cur_deal_yelt.event_catalog_id,
            num_trials=cur_deal_yelt.num_trials,
            currency=cur_deal_yelt.currency,
            trial_ids=cur_deal_yelt.trial_ids,
            event_ids=cur_deal_yelt.event_ids,
            day_of_year=cur_deal_yelt.day_of_year,
            rp_ids=cur_deal_yelt.rp_ids,
            losses=np.ascontiguousarray(new_losses, dtype=np.float64),
            content_hash=canonical_hash({"p": c.programme_id, "to": req.to_version, "ratios": peril_delta_ratio}),
        )
        after_yelts[reval_sim_id] = reval_yelt
        reval_deal = deal.model_copy(update={"sim_set_id": reval_sim_id})
        after_deals.append(reval_deal)
        deal_rows_meta.append(
            {
                "contract": c,
                "deal_before": deal,
                "deal_after": reval_deal,
                "yelt_before": cur_deal_yelt,
                "yelt_after": reval_yelt,
                "vendor": used_vendor,
                "edm": used_edm,
                "portfolios": " · ".join(dict.fromkeys(used_portfolios)) or "P1",
                "matched_perils": sorted(set(matched_perils)),
                "from_version": "/".join(sorted(from_versions)) or "v23.0",
            }
        )

    # Roll up portfolio BEFORE and AFTER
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
    )

    before_el_by_prog: dict[str, float] = {}
    before_prem_by_prog: dict[str, float] = {}
    for row in roll_before.layer_allocations:
        if not row.is_hedge:
            before_el_by_prog[row.programme_id] = before_el_by_prog.get(row.programme_id, 0.0) + float(row.expected_loss)
            before_prem_by_prog[row.programme_id] = before_prem_by_prog.get(row.programme_id, 0.0) + float(row.premium)

    after_el_by_prog: dict[str, float] = {}
    for row in roll_after.layer_allocations:
        if not row.is_hedge:
            after_el_by_prog[row.programme_id] = after_el_by_prog.get(row.programme_id, 0.0) + float(row.expected_loss)

    deal_out: list[BookRevaluationDealRow] = []
    for meta in deal_rows_meta:
        c = meta["contract"]
        pid = c.programme_id
        b_el = round(before_el_by_prog.get(pid, 0.0), 4)
        a_el = round(after_el_by_prog.get(pid, 0.0), 4)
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
                before_lr_pct=round((b_el / prem) * 100.0, 1) if prem > 1e-6 else None,
                after_lr_pct=round((a_el / prem) * 100.0, 1) if prem > 1e-6 else None,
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
        affected_deals_count=len(deal_out),
        total_deals_evaluated=len(scope_deals),
        before_portfolio_el_m=b_port_el,
        after_portfolio_el_m=a_port_el,
        delta_portfolio_el_m=d_port_el,
        delta_portfolio_el_pct=round((d_port_el / b_port_el) * 100.0, 2) if b_port_el > 1e-6 else 0.0,
        before_expected_profit_m=round(float(roll_before.expected_net_profit), 3),
        after_expected_profit_m=round(float(roll_after.expected_net_profit), 3),
        before_oep_100_m=_ep_at(roll_before.ep_curve, 100.0, "oep"),
        after_oep_100_m=_ep_at(roll_after.ep_curve, 100.0, "oep"),
        before_aep_100_m=_ep_at(roll_before.ep_curve, 100.0, "aep"),
        after_aep_100_m=_ep_at(roll_after.ep_curve, 100.0, "aep"),
        before_tvar_250_m=round(float(roll_before.portfolio_tvar_250), 3),
        after_tvar_250_m=round(float(roll_after.portfolio_tvar_250), 3),
        delta_tvar_250_m=round(float(roll_after.portfolio_tvar_250 - roll_before.portfolio_tvar_250), 3),
        manifest_id=manifest.manifest_id,
        deals=deal_out,
        note=f"Replayed {len(deal_out)} matching deal recipes ({req.vendor} · {req.target_peril} → {req.to_version}) non-destructively against locked EDM/CEDE portfolio selections.",
    )
