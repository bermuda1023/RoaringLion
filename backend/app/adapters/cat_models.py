"""Phase 5: Model-Agnostic Cat Model API Orchestrator (RMS IRP, Verisk AIR, KCC RiskInsight, Oasis LMF)."""

from __future__ import annotations

import hashlib
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from pydantic import Field

from app.adapters.verisk_touchstone import (
    DetailedLossAnalysisParams,
    TouchstoneConfig,
    VeriskTouchstoneClient,
)
from app.db.database import get_session
from app.db.models import CatModelRunRecord, ContractRecord
from app.engine.sim_generator import generate_synthetic_sim_set
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep
from app.models.enums import SimSetFormat
from app.services.lineage import LineageRegistry
from app.services.sim_sets import SimSetStore


def _filter_yelt_to_perils(table: Any, perils: list[str] | None, *, region_prefix: str | None = None) -> None:
    """Restrict a generated mock YELT strictly to the perils (and optional region) requested for this cat model run."""
    import numpy as np
    from app.engine.sim_generator import REGION_PERILS

    norm = {"SCS": "CS"}
    wanted = {norm.get(str(p or "").strip().upper(), str(p or "").strip().upper()) for p in (perils or [])}
    wanted.discard("")
    wanted.discard("ALL")
    reg = (region_prefix or "").strip().upper()
    if not wanted and not reg:
        return
    rp_list = list(getattr(table, "region_peril_keys", None) or REGION_PERILS)
    keep_indices = {
        idx
        for idx, rp in enumerate(rp_list)
        if (not wanted or norm.get(rp.rsplit("-", 1)[-1].upper(), rp.rsplit("-", 1)[-1].upper()) in wanted)
        and (not reg or rp.upper().startswith(f"{reg}-"))
    }
    if not keep_indices or len(keep_indices) == len(rp_list):
        return
    rp_ids = np.asarray(table.rp_ids)
    mask = np.isin(rp_ids, list(keep_indices))
    if not bool(np.any(mask)):
        return
    table.trial_ids = np.asarray(table.trial_ids)[mask]
    table.event_ids = np.asarray(table.event_ids)[mask]
    table.day_of_year = np.asarray(table.day_of_year)[mask]
    table.rp_ids = rp_ids[mask]
    table.losses = np.asarray(table.losses, dtype=np.float64)[mask]
    table.content_hash = hashlib.sha256(
        f"{table.content_hash}:perils={','.join(sorted(wanted))}:reg={reg}:{len(table.losses)}".encode()
    ).hexdigest()[:32]


class ModelRunRequest(CamelModel):
    vendor: str  # RMS | AIR | KCC | OASIS
    engine: str = ""  # AIR_TOUCHSTONE | AIR_TOUCHSTONE_RE | RMS_IRP
    programme_id: str
    edm_database_name: str = ""
    model_version: str = "v13.0"
    num_trials: int = Field(default=50_000, ge=100, le=200_000)
    currency: str = "USD"
    portfolio_id: str = ""
    portfolio_nums: list[int] = Field(default_factory=list)
    perils: list[str] = Field(default_factory=list)
    file_kind: str = ""  # CEDE | CEDE_RPX | CLF | RMS_EDM
    catalog_mode: str = "STANDARD"  # STANDARD | WSST | HISTORICAL
    sub_perils: list[str] = Field(default_factory=list)
    surge_leakage_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    induced_seismicity: bool = False
    time_dependent_seismicity: bool = False
    on_floodplain: bool = True
    off_floodplain: bool = True
    rpx_filename: str | None = None
    fac_inuring: str = "INURE_BEFORE_TREATIES"
    clf_filename: str | None = None
    multi_year_analysis: bool = False
    enable_demand_surge: bool = True
    enable_correlation: bool = True
    apply_disaggregation: bool = True
    is_ngm: bool = True
    run_exposure_concentration: bool = True
    is_shadow: bool = False
    campaign_id: str | None = None
    campaign_name: str | None = None


class ModelRunJob(CamelModel):
    job_id: str
    vendor: str
    engine: str = ""
    model_version: str
    programme_id: str
    cedent_name: str = ""
    edm_database_name: str
    status: str  # queued | running | completed | failed
    mode: str  # mock | live
    sim_set_id: str | None = None
    manifest_id: str | None = None
    exposure_eclipse_programme_id: str | None = None
    linked_total_tiv_m: float | None = None
    portfolio_id: str | None = None
    perils: list[str] = Field(default_factory=list)
    file_kind: str | None = None
    rpx_filename: str | None = None
    has_exposure: bool = True
    is_shadow: bool = False
    campaign_id: str | None = None
    settings_summary: list[str] = Field(default_factory=list)
    created_at: datetime


def _build_settings_summary(params: dict) -> list[str]:
    """Build concise, human-readable pills summarizing all cat-model run settings."""
    pills: list[str] = []
    if params.get("is_shadow"):
        cname = str(params.get("campaign_name") or "").strip()
        pills.append(f"SHADOW · {cname[:28]}" if cname else "SHADOW STUDY")
    engine = str(params.get("engine") or "").upper()
    if engine == "AIR_TOUCHSTONE_RE" or str(params.get("file_kind") or "").upper() == "CLF":
        pills.append("Touchstone Re · CLF")
    perils = [str(p).upper() for p in (params.get("perils") or []) if str(p).strip()]
    if perils:
        pills.append("+".join(perils))
    cat = str(params.get("catalog_mode") or "").upper()
    if cat == "WSST":
        pills.append("WSST")
    elif cat == "HISTORICAL":
        pills.append("Historical")
    sub_labels = {
        "STORM_SURGE": "Storm Surge",
        "PRECIP_FLOOD": "Precip Flood",
        "FIRE_FOLLOWING": "Fire Following",
        "SPRINKLER_LEAKAGE": "Sprinkler Leakage",
        "LIQUEFACTION": "Liquefaction",
        "LANDSLIDE": "Landslide",
        "TSUNAMI": "Tsunami",
        "TORNADO": "Tornado",
        "HAIL": "Hail",
        "STRAIGHT_LINE_WINDS": "SLW",
        "SMOKE": "Smoke",
        "FREEZE": "Freeze",
        "SNOW_ICE_LOAD": "Snow/Ice",
        "WINTER_WIND": "Winter Wind",
        "COASTAL_FLOOD": "Coastal Flood",
        "INLAND_FLOOD": "Inland Flood",
    }
    for sp in params.get("sub_perils") or []:
        lbl = sub_labels.get(str(sp).upper())
        if lbl and lbl not in pills:
            pills.append(lbl)
    if params.get("enable_demand_surge"):
        pills.append("Demand Surge")
    if params.get("induced_seismicity"):
        pills.append("Induced EQ")
    if params.get("time_dependent_seismicity"):
        pills.append("Time-Dep EQ")
    if params.get("multi_year_analysis"):
        pills.append("Multi-Year")
    rpx = str(params.get("rpx_filename") or "").strip()
    if rpx:
        pills.append(f"RPX: {rpx}")
    return pills


class CatModelAdapter(ABC):
    vendor_name: str

    @abstractmethod
    def run_analysis(self, req: ModelRunRequest, sim_store: SimSetStore, lineage: LineageRegistry) -> ModelRunJob:
        ...


class MockVendorAdapter(CatModelAdapter):
    """Deterministic mock adapter adhering to the RMS/AIR/KCC/Oasis async run-and-export lifecycle."""

    def __init__(self, vendor_name: str, seed_offset: int) -> None:
        self.vendor_name = vendor_name
        self.seed_offset = seed_offset

    def run_analysis(self, req: ModelRunRequest, sim_store: SimSetStore, lineage: LineageRegistry) -> ModelRunJob:
        job_id = f"job-{self.vendor_name.lower()}-{uuid.uuid4().hex[:8]}"
        sim_prefix = f"sim-shadow-job-{self.vendor_name.lower()}" if req.is_shadow else f"sim-{self.vendor_name.lower()}"
        sim_id = f"{sim_prefix}-{uuid.uuid4().hex[:8]}"
        table = generate_synthetic_sim_set(
            sim_set_id=sim_id,
            name=f"{'[Shadow] ' if req.is_shadow else ''}{self.vendor_name} {req.model_version} — {req.edm_database_name}",
            num_trials=req.num_trials,
            seed=20270000 + self.seed_offset + (abs(hash(f"{req.edm_database_name}:{req.model_version}")) % 10000),
        )
        _filter_yelt_to_perils(table, req.perils)
        with get_session() as db:
            sim_store._persist(db, table, SimSetFormat.YELT, is_industry=False, vendor=self.vendor_name)
            db.commit()

        is_clf = (req.file_kind or "").strip().upper() == "CLF" or bool(req.clf_filename)
        manifest = lineage.record_manifest(
            run_type="CAT_MODEL_API_RUN",
            input_hashes={"edm": req.edm_database_name, "vendor": f"{self.vendor_name}:{req.model_version}"},
            parameters=req.model_dump(),
            output_payload={"sim_set_id": sim_id, "total_events": int(len(table.losses)), "has_exposure": not is_clf},
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="CLF_REF" if is_clf else "EDM_REF",
                    entity_id=req.clf_filename or req.edm_database_name,
                    label=f"{'CLF' if is_clf else 'EDM'} {req.clf_filename or req.edm_database_name}",
                ),
                BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=table.name, content_hash=table.content_hash),
            ],
        )
        return ModelRunJob(
            job_id=job_id,
            vendor=self.vendor_name,
            engine=req.engine or ("AIR_TOUCHSTONE_RE" if is_clf else ("AIR_TOUCHSTONE" if self.vendor_name == "AIR" else "RMS_IRP")),
            model_version=req.model_version,
            programme_id=req.programme_id,
            edm_database_name=req.edm_database_name,
            status="completed",
            mode="mock",
            sim_set_id=sim_id,
            manifest_id=manifest.manifest_id,
            portfolio_id=(req.portfolio_id or "").strip() or None,
            perils=[p.strip().upper() for p in req.perils if str(p).strip()],
            file_kind=(req.file_kind or ("CLF" if is_clf else "")).strip().upper() or None,
            rpx_filename=req.rpx_filename,
            has_exposure=not is_clf,
            is_shadow=bool(req.is_shadow),
            campaign_id=req.campaign_id,
            settings_summary=_build_settings_summary(req.model_dump()),
            created_at=datetime.now(timezone.utc),
        )


class VeriskTouchstoneAdapter(MockVendorAdapter):
    """Live Verisk Touchstone v13.0 WCF adapter when `VERISK_TOUCHSTONE_HOST` is set; deterministic mock fallback otherwise."""

    def __init__(self, seed_offset: int = 202, cfg: TouchstoneConfig | None = None) -> None:
        super().__init__("AIR", seed_offset)
        self._cfg = cfg

    def _mock_touchstone_multiplier(self, req: ModelRunRequest) -> float:
        """Compute realistic directional loss multiplier from Touchstone v13 / Touchstone Re toggles."""
        mult = 1.0
        cat = (req.catalog_mode or "STANDARD").strip().upper()
        perils = {p.strip().upper() for p in (req.perils or [])}
        subs = {s.strip().upper() for s in (req.sub_perils or [])}

        if "WS" in perils or not perils:
            if cat == "WSST":
                mult *= 1.18
            elif cat == "HISTORICAL":
                mult *= 0.85
            if "STORM_SURGE" in subs:
                mult *= 1.09
            if "PRECIP_FLOOD" in subs:
                mult *= 1.04
            if req.surge_leakage_pct > 0:
                mult *= 1.0 + min(0.25, req.surge_leakage_pct * 0.0015)

        if "EQ" in perils:
            if "FIRE_FOLLOWING" in subs:
                mult *= 1.11
            if "SPRINKLER_LEAKAGE" in subs:
                mult *= 1.03
            if subs & {"LIQUEFACTION", "LANDSLIDE", "TSUNAMI"}:
                mult *= 1.06
            if req.time_dependent_seismicity:
                mult *= 1.06
            if req.induced_seismicity:
                mult *= 1.03

        if "CS" in perils:
            scs_count = len(subs & {"TORNADO", "HAIL", "STRAIGHT_LINE_WINDS"})
            if scs_count > 0:
                mult *= 1.0 + 0.03 * scs_count

        if "WF" in perils and "SMOKE" in subs:
            mult *= 1.04

        if req.enable_demand_surge:
            mult *= 1.12

        # Pairing an inuring underlying .rpx treaty reduces net pre-cat subject loss
        if (req.rpx_filename or "").strip():
            mult *= 0.84

        return round(mult, 4)

    def _seed_mock_air_cede_rollups(self, req: ModelRunRequest) -> None:
        """Write realistic mock `air_cede` EC_ByLocation county rollups so Compare EDM vs CEDE works immediately."""
        import hashlib
        from app.db.models import ExposureGeoRollupRecord, ExposureSnapshotRecord
        from app.exposure.edm_schema import SOURCE_AIR_CEDE

        pid = (req.programme_id or "").strip()
        edm_name = (req.edm_database_name or "").strip()
        if not pid or not edm_name:
            return
        port_id = (req.portfolio_id or "").strip() or "PORT_1_RES"
        perils = [p.strip().upper() for p in (req.perils or []) if str(p).strip()] or ["WS"]

        with get_session() as db:
            # Copy baseline county footprints from any existing real RMS rollup on this programme
            # (never from DEMO_* synthetic demo rows), else fall back to realistic US coastal/metro counties
            existing_rows = (
                db.query(ExposureGeoRollupRecord)
                .filter(ExposureGeoRollupRecord.programme_id == pid)
                .filter(ExposureGeoRollupRecord.grain == "county")
                .filter(ExposureGeoRollupRecord.edm_name != edm_name)
                .filter(~ExposureGeoRollupRecord.edm_name.like("DEMO_%"))
                .order_by(ExposureGeoRollupRecord.tiv_m.desc())
                .all()
            )
            county_seed = []
            if existing_rows:
                seen_gids: set[str] = set()
                for r in existing_rows:
                    if not r.geography_id or r.geography_id in seen_gids:
                        continue
                    seen_gids.add(r.geography_id)
                    county_seed.append(
                        (r.geography_id, r.geoid, r.name, r.state, float(r.tiv_m or 0.0), int(r.location_count or 100), float(r.lat or 0.0), float(r.lon or 0.0))
                    )
                    if len(county_seed) >= 24:
                        break
            if not county_seed:
                county_seed = [
                    ("US-FL-12086", "12086", "Miami-Dade", "FL", 1840.0, 4210, 25.7617, -80.1918),
                    ("US-FL-12011", "12011", "Broward", "FL", 1320.0, 3180, 26.1224, -80.1373),
                    ("US-FL-12099", "12099", "Palm Beach", "FL", 980.0, 2240, 26.7153, -80.0534),
                    ("US-FL-12057", "12057", "Hillsborough", "FL", 860.0, 1980, 27.9506, -82.4572),
                    ("US-TX-48201", "48201", "Harris", "TX", 1490.0, 3620, 29.7604, -95.3698),
                    ("US-TX-48167", "48167", "Galveston", "TX", 640.0, 1410, 29.3013, -94.7977),
                    ("US-LA-22071", "22071", "Orleans", "LA", 520.0, 1290, 29.9511, -90.0715),
                    ("US-CA-06037", "06037", "Los Angeles", "CA", 1620.0, 3450, 34.0522, -118.2437),
                    ("US-CA-06075", "06075", "San Francisco", "CA", 890.0, 1740, 37.7749, -122.4194),
                    ("US-SC-45019", "45019", "Charleston", "SC", 470.0, 1120, 32.7765, -79.9311),
                ]

            snap_id = f"snap-air-{hashlib.sha1(f'{pid}:{edm_name}:{port_id}'.encode()).hexdigest()[:12]}"
            snap = db.get(ExposureSnapshotRecord, snap_id)
            total_locs = sum(c[5] for c in county_seed)
            if snap is None:
                snap = ExposureSnapshotRecord(
                    snapshot_id=snap_id,
                    programme_id=pid,
                    client_key=pid,
                    edm_name=edm_name,
                    portfolio_id=port_id,
                    portname=port_id,
                    source_type=SOURCE_AIR_CEDE,
                    parquet_path="",
                    manifest_json="{}",
                    content_hash=hashlib.sha256(f"{pid}:{edm_name}:{port_id}".encode()).hexdigest(),
                    location_count=total_locs,
                    currency=req.currency or "USD",
                )
                db.add(snap)

            # Deterministic county-level AIR vs RMS variance (-6% to +9%) + RPX net reduction if paired
            rpx_factor = 0.88 if (req.rpx_filename or "").strip() else 1.0
            for peril in perils:
                for gid, geoid, name, state, base_tiv, locs, lat, lon in county_seed:
                    h = int(hashlib.md5(f"{edm_name}:{gid}:{peril}".encode()).hexdigest()[:6], 16)
                    variance = 0.94 + (h % 150) / 1000.0  # 0.94 .. 1.089
                    air_tiv = round(base_tiv * variance * rpx_factor, 3)
                    rid = f"roll-{snap_id}-{peril}-{gid}"
                    rec = db.get(ExposureGeoRollupRecord, rid)
                    if rec is None:
                        db.add(
                            ExposureGeoRollupRecord(
                                rollup_id=rid,
                                snapshot_id=snap_id,
                                programme_id=pid,
                                edm_name=edm_name,
                                portfolio_id=port_id,
                                peril=peril,
                                grain="county",
                                geography_id=gid,
                                geoid=geoid,
                                name=name,
                                state=state,
                                tiv_m=air_tiv,
                                location_count=locs,
                                lat=lat,
                                lon=lon,
                                currency=req.currency or "USD",
                            )
                        )
                    else:
                        rec.tiv_m = air_tiv
            db.commit()

    def run_analysis(self, req: ModelRunRequest, sim_store: SimSetStore, lineage: LineageRegistry) -> ModelRunJob:
        if self._cfg is not None:
            cfg = self._cfg
        else:
            from app.services.cat_model_connections import resolve_touchstone_config

            cfg = resolve_touchstone_config()
        if not cfg.is_live_configured:
            import numpy as np

            job_id = f"job-air-{uuid.uuid4().hex[:8]}"
            sim_id = (
                f"sim-shadow-job-air-{uuid.uuid4().hex[:8]}"
                if req.is_shadow
                else f"sim-air-{uuid.uuid4().hex[:8]}"
            )
            is_clf = (req.file_kind or "").strip().upper() == "CLF" or bool(req.clf_filename)
            mult = self._mock_touchstone_multiplier(req)
            table = generate_synthetic_sim_set(
                sim_set_id=sim_id,
                name=f"AIR Touchstone {req.model_version} — {req.edm_database_name}",
                num_trials=req.num_trials,
                seed=20270000 + self.seed_offset + (abs(hash(f"{req.edm_database_name}:{req.portfolio_id}:{req.catalog_mode}")) % 10000),
            )
            _filter_yelt_to_perils(
                table,
                req.perils,
                region_prefix="US" if "US" in (req.programme_id or "").upper() or "FARMERS" in (req.edm_database_name or "").upper() else None,
            )
            if abs(mult - 1.0) > 1e-6 and len(table.losses) > 0:
                table.losses = np.asarray(table.losses, dtype=np.float64) * mult

            with get_session() as db:
                sim_store._persist(db, table, SimSetFormat.YELT, is_industry=False, vendor="AIR")
                db.commit()

            if not req.is_shadow and not is_clf and req.run_exposure_concentration:
                try:
                    self._seed_mock_air_cede_rollups(req)
                except Exception:
                    pass

            manifest = lineage.record_manifest(
                run_type="CAT_MODEL_API_RUN",
                input_hashes={"cede": req.edm_database_name, "vendor": f"AIR:{req.model_version}"},
                parameters={**req.model_dump(), "mock_touchstone_multiplier": mult},
                output_payload={"sim_set_id": sim_id, "total_events": int(len(table.losses)), "has_exposure": not is_clf, "multiplier": mult},
                breadcrumb=[
                    BreadcrumbStep(
                        entity_type="CLF_REF" if is_clf else "CEDE_REF",
                        entity_id=req.clf_filename or req.edm_database_name,
                        label=f"{'CLF' if is_clf else 'CEDE'} {req.clf_filename or req.edm_database_name}",
                    ),
                    BreadcrumbStep(entity_type="SIM_SET", entity_id=sim_id, label=table.name, content_hash=table.content_hash),
                ],
            )
            return ModelRunJob(
                job_id=job_id,
                vendor="AIR",
                engine=req.engine or ("AIR_TOUCHSTONE_RE" if is_clf else "AIR_TOUCHSTONE"),
                model_version=req.model_version,
                programme_id=req.programme_id,
                edm_database_name=req.edm_database_name,
                status="completed",
                mode="mock",
                sim_set_id=sim_id,
                manifest_id=manifest.manifest_id,
                portfolio_id=(req.portfolio_id or "").strip() or None,
                perils=[p.strip().upper() for p in req.perils if str(p).strip()],
                file_kind=(req.file_kind or ("CLF" if is_clf else "CEDE")).strip().upper(),
                rpx_filename=req.rpx_filename,
                has_exposure=not is_clf,
                is_shadow=bool(req.is_shadow),
                campaign_id=req.campaign_id,
                settings_summary=_build_settings_summary(req.model_dump()),
                created_at=datetime.now(timezone.utc),
            )

        client = VeriskTouchstoneClient(cfg)
        is_clf = (req.file_kind or "").strip().upper() == "CLF" or bool(req.clf_filename)
        if is_clf:
            clf_target = req.clf_filename or req.edm_database_name
            activity_sid = client.submit_import_clf(
                clf_file_path=clf_target,
                company_loss_set_name=req.edm_database_name or clf_target,
                currency=req.currency,
            )
            analysis_sid = ""
        else:
            if req.rpx_filename:
                client.import_reinsurance_program_rpx(
                    rpx_file_path=req.rpx_filename,
                    program_name=req.programme_id,
                    exposure_set_name=req.edm_database_name,
                )
            if req.run_exposure_concentration:
                client.submit_exposure_concentration_analysis(
                    exposure_target=req.edm_database_name,
                    currency=req.currency,
                )
            params = DetailedLossAnalysisParams(
                exposure_target=req.edm_database_name,
                event_set_standard_name=req.model_version,
                currency=req.currency,
                enable_demand_surge=req.enable_demand_surge,
                enable_correlation=req.enable_correlation,
            )
            activity_sid, analysis_sid = client.submit_detailed_loss_analysis(params)
        job_id = f"job-air-{activity_sid or uuid.uuid4().hex[:8]}"
        manifest = lineage.record_manifest(
            run_type="CAT_MODEL_API_RUN",
            input_hashes={"cede": req.edm_database_name, "vendor": f"AIR:{req.model_version}"},
            parameters={**req.model_dump(), "touchstone_host": cfg.host, "analysis_sid": analysis_sid},
            output_payload={"activity_sid": activity_sid, "analysis_sid": analysis_sid, "has_exposure": not is_clf},
            breadcrumb=[
                BreadcrumbStep(
                    entity_type="CLF_REF" if is_clf else "CEDE_REF",
                    entity_id=req.clf_filename or req.edm_database_name,
                    label=f"{'CLF' if is_clf else 'CEDE'} {req.clf_filename or req.edm_database_name}",
                ),
                BreadcrumbStep(entity_type="TOUCHSTONE_ACTIVITY", entity_id=activity_sid or job_id, label=f"Touchstone v13 ({req.model_version})"),
            ],
        )
        return ModelRunJob(
            job_id=job_id,
            vendor="AIR",
            engine=req.engine or ("AIR_TOUCHSTONE_RE" if is_clf else "AIR_TOUCHSTONE"),
            model_version=req.model_version,
            programme_id=req.programme_id,
            edm_database_name=req.edm_database_name,
            status="queued",
            mode="live",
            sim_set_id=None,
            manifest_id=manifest.manifest_id,
            portfolio_id=(req.portfolio_id or "").strip() or None,
            perils=[p.strip().upper() for p in req.perils if str(p).strip()],
            file_kind=(req.file_kind or ("CLF" if is_clf else "CEDE")).strip().upper(),
            rpx_filename=req.rpx_filename,
            has_exposure=not is_clf,
            is_shadow=bool(req.is_shadow),
            campaign_id=req.campaign_id,
            settings_summary=_build_settings_summary(req.model_dump()),
            created_at=datetime.now(timezone.utc),
        )


class CatModelOrchestrator:
    def __init__(self) -> None:
        self.adapters: dict[str, CatModelAdapter] = {
            "RMS": MockVendorAdapter("RMS", 101),
            "AIR": VeriskTouchstoneAdapter(202),
            "KCC": MockVendorAdapter("KCC", 303),
            "OASIS": MockVendorAdapter("OASIS", 404),
        }

    def _row_to_job(
        self,
        rec: CatModelRunRecord,
        *,
        cedent_by_prog: dict[str, str] | None = None,
        params_by_manifest: dict[str, dict] | None = None,
    ) -> ModelRunJob:
        params = (params_by_manifest or {}).get(rec.manifest_id or "", {})
        is_clf = str(params.get("file_kind") or "").upper() == "CLF" or bool(params.get("clf_filename")) or (rec.edm_database_name or "").lower().endswith(".clf")
        return ModelRunJob(
            job_id=rec.job_id,
            vendor=rec.vendor,
            engine=str(params.get("engine") or ("AIR_TOUCHSTONE_RE" if is_clf else ("AIR_TOUCHSTONE" if rec.vendor.upper() == "AIR" else "RMS_IRP"))),
            model_version=rec.model_version,
            programme_id=rec.programme_id,
            cedent_name=(cedent_by_prog or {}).get(rec.programme_id, ""),
            edm_database_name=rec.edm_database_name,
            status=rec.status,
            mode=rec.mode,
            sim_set_id=rec.sim_set_id,
            manifest_id=rec.manifest_id,
            exposure_eclipse_programme_id=rec.exposure_eclipse_programme_id,
            linked_total_tiv_m=rec.linked_total_tiv_m,
            portfolio_id=(str(params.get("portfolio_id") or "").strip() or None),
            perils=[str(p).upper() for p in (params.get("perils") or []) if str(p).strip()],
            file_kind=(str(params.get("file_kind") or "").strip().upper() or ("CLF" if is_clf else None)),
            rpx_filename=(str(params.get("rpx_filename") or "").strip() or None),
            has_exposure=not is_clf,
            is_shadow=bool(params.get("is_shadow")) or str(rec.sim_set_id or "").startswith("sim-shadow-"),
            campaign_id=(str(params.get("campaign_id") or "").strip() or None),
            settings_summary=_build_settings_summary(params),
            created_at=rec.created_at,
        )

    @property
    def jobs(self) -> list[ModelRunJob]:
        return self.list_jobs()

    @property
    def linked_edms(self) -> dict[str, tuple[str, str]]:
        """programme_id -> (edm_database_name, job_id) from persisted cat-model runs (latest wins)."""
        with get_session() as db:
            rows = (
                db.query(CatModelRunRecord)
                .order_by(CatModelRunRecord.created_at.desc())
                .all()
            )
            out: dict[str, tuple[str, str]] = {}
            for rec in rows:
                if str(rec.sim_set_id or "").startswith("sim-shadow-"):
                    continue
                if rec.programme_id and rec.programme_id not in out and rec.edm_database_name:
                    out[rec.programme_id] = (rec.edm_database_name, rec.job_id)
            return out

    def submit_run(
        self,
        req: ModelRunRequest,
        sim_store: SimSetStore,
        lineage: LineageRegistry,
        contract_store=None,
    ) -> ModelRunJob:
        vendor = req.vendor.upper()
        if vendor not in self.adapters:
            raise ValueError(f"Unsupported vendor: {vendor}. Supported: {list(self.adapters.keys())}")
        job = self.adapters[vendor].run_analysis(req, sim_store, lineage)

        if req.is_shadow:
            if contract_store is not None:
                c_for_name = contract_store.get_contract(req.programme_id)
                if c_for_name is not None:
                    job.cedent_name = c_for_name.cedent_name
            with get_session() as db:
                db.add(
                    CatModelRunRecord(
                        job_id=job.job_id,
                        vendor=job.vendor,
                        model_version=job.model_version,
                        programme_id=job.programme_id,
                        edm_database_name=job.edm_database_name,
                        status=job.status,
                        mode=job.mode,
                        sim_set_id=job.sim_set_id,
                        manifest_id=job.manifest_id,
                        exposure_eclipse_programme_id=None,
                        linked_total_tiv_m=None,
                        created_at=job.created_at,
                    )
                )
                db.commit()
            return job

        # Link Exposure Eclipse exposure data for this programme & EDM without bumping
        # contract version or content_hash (read-safe: never binds, amends, or stales manifests)
        if contract_store is not None:
            contract = contract_store.get_contract(req.programme_id)
            if contract is not None:
                from app.exposure.catalog import build_client_exposure_detail, canonical_ee_programme_id

                ee_id = contract.exposure_eclipse_programme_id or canonical_ee_programme_id(contract.programme_id)
                if contract.exposure_eclipse_programme_id != ee_id:
                    with get_session() as db:
                        rec = db.get(ContractRecord, contract.programme_id)
                        if rec is not None:
                            rec.exposure_eclipse_programme_id = ee_id
                            db.commit()
                detail = build_client_exposure_detail(
                    contract,
                    linked_edm_override=req.edm_database_name,
                    linked_job_id=job.job_id,
                )
                job.exposure_eclipse_programme_id = ee_id
                job.linked_total_tiv_m = detail.total_tiv_m

        # Record Loss-to-Exposure lineage breadcrumb automatically when exposure database is present
        is_clf = (req.file_kind or "").strip().upper() == "CLF" or bool(req.clf_filename)
        if not is_clf and req.programme_id and (req.edm_database_name or "").strip():
            try:
                from app.exposure.edm_lineage import save_lineage_links
                from app.exposure.edm_schema import SOURCE_AIR_CEDE, SOURCE_ERT_FAST

                port_id = (req.portfolio_id or "").strip() or req.edm_database_name.strip()
                target_perils = [p.strip().upper() for p in req.perils if str(p).strip()] or ["WS"]
                source_type = SOURCE_AIR_CEDE if vendor == "AIR" else SOURCE_ERT_FAST
                links = [
                    {
                        "edmName": req.edm_database_name.strip(),
                        "portfolioId": port_id,
                        "portname": port_id,
                        "peril": p,
                        "yeltId": job.sim_set_id,
                        "lossRunId": job.job_id,
                        "sourceType": source_type,
                    }
                    for p in target_perils
                ]
                save_lineage_links(req.programme_id, links, replace=False)
            except Exception:
                # Lineage breadcrumb is best-effort and must never fail model run submission
                pass

        # Persist all run settings into the programme's saved modeling recipe so future
        # book-wide model update reruns replay the exact portfolio, RPX, and peril options.
        if contract_store is not None:
            try:
                contract = contract_store.get_contract(req.programme_id)
                if contract is not None:
                    from app.services.cat_model_recipes import (
                        PerilPortfolioRunSpec,
                        ProgrammeModelRecipeSaveRequest,
                        get_or_init_programme_recipe,
                        save_programme_recipe,
                    )

                    existing = get_or_init_programme_recipe(contract, contract_store.list_contracts())
                    rate_set = "MEDIUM_TERM_WARM_SST" if (req.catalog_mode or "").upper() == "WSST" else "LONG_TERM"
                    pnums = [int(n) for n in req.portfolio_nums if int(n) >= 1] or [1]
                    target_perils = [p.strip().upper() for p in req.perils if str(p).strip()] or ["WS"]
                    new_spec = PerilPortfolioRunSpec(
                        perils=target_perils,
                        vendor=vendor,
                        engine=job.engine or ("AIR_TOUCHSTONE_RE" if is_clf else ("AIR_TOUCHSTONE" if vendor == "AIR" else "RMS_IRP")),
                        edm_database_name=req.edm_database_name.strip(),
                        portfolio_nums=pnums,
                        model_version=req.model_version,
                        event_rate_set=rate_set,
                        demand_surge=req.enable_demand_surge,
                        storm_surge="STORM_SURGE" in {s.upper() for s in req.sub_perils},
                        secondary_uncertainty=req.enable_correlation,
                        sub_perils=[s.upper() for s in req.sub_perils],
                        surge_leakage_pct=req.surge_leakage_pct,
                        induced_seismicity=req.induced_seismicity,
                        time_dependent_seismicity=req.time_dependent_seismicity,
                        on_floodplain=req.on_floodplain,
                        off_floodplain=req.off_floodplain,
                        rpx_filename=req.rpx_filename,
                        fac_inuring=req.fac_inuring,
                        clf_filename=req.clf_filename,
                        multi_year_analysis=req.multi_year_analysis,
                        apply_disaggregation=req.apply_disaggregation,
                        is_ngm=req.is_ngm,
                        run_exposure_concentration=req.run_exposure_concentration,
                        output_sim_set_id=job.sim_set_id,
                    )
                    kept = [
                        r
                        for r in existing.peril_runs
                        if not (
                            r.edm_database_name == new_spec.edm_database_name
                            and sorted(r.portfolio_nums) == sorted(new_spec.portfolio_nums)
                            and sorted(r.perils) == sorted(new_spec.perils)
                        )
                    ]
                    save_programme_recipe(
                        contract,
                        ProgrammeModelRecipeSaveRequest(peril_runs=[*kept, new_spec]),
                        contract_store.list_contracts(),
                    )
                    job.cedent_name = contract.cedent_name
            except Exception:
                pass

        with get_session() as db:
            db.add(
                CatModelRunRecord(
                    job_id=job.job_id,
                    vendor=job.vendor,
                    model_version=job.model_version,
                    programme_id=job.programme_id,
                    edm_database_name=job.edm_database_name,
                    status=job.status,
                    mode=job.mode,
                    sim_set_id=job.sim_set_id,
                    manifest_id=job.manifest_id,
                    exposure_eclipse_programme_id=job.exposure_eclipse_programme_id,
                    linked_total_tiv_m=job.linked_total_tiv_m,
                    created_at=job.created_at,
                )
            )
            db.commit()
        return job

    def list_jobs(self) -> list[ModelRunJob]:
        import json as _json
        from app.db.models import LineageManifestRecord

        with get_session() as db:
            rows = (
                db.query(CatModelRunRecord)
                .order_by(CatModelRunRecord.created_at.desc())
                .all()
            )
            prog_ids = {r.programme_id for r in rows if r.programme_id}
            manifest_ids = {r.manifest_id for r in rows if r.manifest_id}
            cedent_by_prog: dict[str, str] = {}
            if prog_ids:
                for c in db.query(ContractRecord).filter(ContractRecord.programme_id.in_(prog_ids)).all():
                    cedent_by_prog[c.programme_id] = c.cedent_name or ""
            params_by_manifest: dict[str, dict] = {}
            if manifest_ids:
                for m in db.query(LineageManifestRecord).filter(LineageManifestRecord.manifest_id.in_(manifest_ids)).all():
                    try:
                        params_by_manifest[m.manifest_id] = _json.loads(m.parameters_json or "{}")
                    except Exception:
                        params_by_manifest[m.manifest_id] = {}
            return [
                self._row_to_job(r, cedent_by_prog=cedent_by_prog, params_by_manifest=params_by_manifest)
                for r in rows
            ]


def seed_mock_air_cede_demo(
    contract_store,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    cat_orch: CatModelOrchestrator,
    programme_id: str = "prog-farmers-us-27",
) -> None:
    """Idempotently seed a realistic mock AIR CEDE database, dual RMS/AIR rollups, and finished Touchstone v13 job."""
    import hashlib
    import json
    from app.db.models import ExposureDatabaseRecord, ExposureGeoRollupRecord, ExposureSnapshotRecord
    from app.exposure.edm_schema import SOURCE_ERT_FAST

    contract = contract_store.get_contract(programme_id)
    if contract is None:
        return

    cede_name = "CEDE_FARMERS_2027_AIR"
    rms_name = "EDM_FARMERS_2027_Q1"

    with get_session() as db:
        already = db.get(ExposureDatabaseRecord, cede_name)
        if already is not None:
            return

        # 1. Register realistic AIR CEDE ExposureDatabaseRecord with 3 internal portfolios
        portfolios = [
            {
                "portfolioNum": 1,
                "portfolioCode": "PORT_1_RES",
                "name": "Farmers Personal Lines / Homeowners",
                "lob": "Residential",
                "region": "US",
                "tivM": 6840.0,
                "locationCount": 14820,
                "geocodingPct": 98.4,
                "supportedPerils": ["WS", "CS", "EQ", "WF", "FL"],
            },
            {
                "portfolioNum": 2,
                "portfolioCode": "PORT_2_COM",
                "name": "Farmers Commercial Property",
                "lob": "Commercial",
                "region": "US",
                "tivM": 3790.0,
                "locationCount": 7250,
                "geocodingPct": 97.9,
                "supportedPerils": ["WS", "EQ", "CS", "FL"],
            },
            {
                "portfolioNum": 3,
                "portfolioCode": "PORT_3_ALL",
                "name": "Farmers Combined All-Peril Portfolio",
                "lob": "All Lines",
                "region": "US",
                "tivM": 10630.0,
                "locationCount": 22070,
                "geocodingPct": 98.2,
                "supportedPerils": ["WS", "EQ", "CS", "WF", "FL", "TR"],
            },
        ]
        db.add(
            ExposureDatabaseRecord(
                db_name=cede_name,
                vendor_format="AIR_CEDE",
                cedent_name=contract.cedent_name,
                programme_id=programme_id,
                valuation_date="2027-01-01",
                currency="USD",
                portfolios_json=json.dumps(portfolios),
                content_hash=hashlib.sha256(f"{programme_id}:{cede_name}".encode()).hexdigest(),
            )
        )

        # 2. Ensure baseline RMS EDM county rollups exist on Farmers 2027 so Compare EDM vs CEDE works immediately
        has_rms_snap = (
            db.query(ExposureSnapshotRecord)
            .filter(ExposureSnapshotRecord.programme_id == programme_id)
            .filter(ExposureSnapshotRecord.edm_name == rms_name)
            .first()
            is not None
        )
        if not has_rms_snap:
            rms_snap_id = "snap-rms-farmers27-demo"
            counties = [
                ("US-FL-12086", "12086", "Miami-Dade", "FL", 1840.0, 4210, 25.7617, -80.1918),
                ("US-FL-12011", "12011", "Broward", "FL", 1320.0, 3180, 26.1224, -80.1373),
                ("US-FL-12099", "12099", "Palm Beach", "FL", 980.0, 2240, 26.7153, -80.0534),
                ("US-FL-12057", "12057", "Hillsborough", "FL", 860.0, 1980, 27.9506, -82.4572),
                ("US-TX-48201", "48201", "Harris", "TX", 1490.0, 3620, 29.7604, -95.3698),
                ("US-TX-48167", "48167", "Galveston", "TX", 640.0, 1410, 29.3013, -94.7977),
                ("US-LA-22071", "22071", "Orleans", "LA", 520.0, 1290, 29.9511, -90.0715),
                ("US-CA-06037", "06037", "Los Angeles", "CA", 1620.0, 3450, 34.0522, -118.2437),
                ("US-CA-06075", "06075", "San Francisco", "CA", 890.0, 1740, 37.7749, -122.4194),
                ("US-SC-45019", "45019", "Charleston", "SC", 470.0, 1120, 32.7765, -79.9311),
            ]
            db.add(
                ExposureSnapshotRecord(
                    snapshot_id=rms_snap_id,
                    programme_id=programme_id,
                    client_key=programme_id,
                    edm_name=rms_name,
                    portfolio_id="PORT_1",
                    portname="PORT_1",
                    source_type=SOURCE_ERT_FAST,
                    parquet_path="",
                    manifest_json="{}",
                    content_hash=hashlib.sha256(f"{programme_id}:{rms_name}".encode()).hexdigest(),
                    location_count=sum(c[5] for c in counties),
                    currency="USD",
                )
            )
            for gid, geoid, name, state, tiv_m, locs, lat, lon in counties:
                for peril in ("WS", "CS", "EQ"):
                    db.add(
                        ExposureGeoRollupRecord(
                            rollup_id=f"roll-{rms_snap_id}-{peril}-{gid}",
                            snapshot_id=rms_snap_id,
                            programme_id=programme_id,
                            edm_name=rms_name,
                            portfolio_id="PORT_1",
                            peril=peril,
                            grain="county",
                            geography_id=gid,
                            geoid=geoid,
                            name=name,
                            state=state,
                            tiv_m=tiv_m,
                            location_count=locs,
                            lat=lat,
                            lon=lon,
                            currency="USD",
                        )
                    )
        db.commit()

    # 3. Launch one finished realistic mock AIR Touchstone v13 job (WSST + Storm Surge + Demand Surge + RPX)
    cat_orch.submit_run(
        ModelRunRequest(
            vendor="AIR",
            engine="AIR_TOUCHSTONE",
            programme_id=programme_id,
            edm_database_name=cede_name,
            model_version="v13.0",
            num_trials=25_000,
            portfolio_id="PORT_1_RES",
            portfolio_nums=[1],
            perils=["WS"],
            file_kind="CEDE_RPX",
            catalog_mode="WSST",
            sub_perils=["STORM_SURGE", "PRECIP_FLOOD"],
            enable_demand_surge=True,
            rpx_filename="FARMERS_2027_PerRisk_Underlying.rpx",
            fac_inuring="INURE_BEFORE_TREATIES",
            run_exposure_concentration=True,
        ),
        sim_store,
        lineage,
        contract_store=contract_store,
    )
