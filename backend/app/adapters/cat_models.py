"""Phase 5: Model-Agnostic Cat Model API Orchestrator (RMS IRP, Verisk AIR, KCC RiskInsight, Oasis LMF)."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone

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


class ModelRunRequest(CamelModel):
    vendor: str  # RMS | AIR | KCC | OASIS
    programme_id: str
    edm_database_name: str = ""
    model_version: str = "v23"
    num_trials: int = Field(default=50_000, ge=100, le=200_000)
    currency: str = "USD"
    portfolio_id: str = ""
    perils: list[str] = Field(default_factory=list)
    file_kind: str = ""  # CEDE | CEDE_RPX | CLF | RMS_EDM
    rpx_filename: str | None = None
    clf_filename: str | None = None
    enable_demand_surge: bool = True
    enable_correlation: bool = True
    run_exposure_concentration: bool = True


class ModelRunJob(CamelModel):
    job_id: str
    vendor: str
    model_version: str
    programme_id: str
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
    created_at: datetime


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
        sim_id = f"sim-{self.vendor_name.lower()}-{uuid.uuid4().hex[:8]}"
        table = generate_synthetic_sim_set(
            sim_set_id=sim_id,
            name=f"{self.vendor_name} {req.model_version} — {req.edm_database_name}",
            num_trials=req.num_trials,
            seed=20270000 + self.seed_offset + (abs(hash(req.edm_database_name)) % 10000),
        )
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
            created_at=datetime.now(timezone.utc),
        )


class VeriskTouchstoneAdapter(MockVendorAdapter):
    """Live Verisk Touchstone v13.0 WCF adapter when `VERISK_TOUCHSTONE_HOST` is set; deterministic mock fallback otherwise."""

    def __init__(self, seed_offset: int = 202, cfg: TouchstoneConfig | None = None) -> None:
        super().__init__("AIR", seed_offset)
        self._cfg = cfg

    def run_analysis(self, req: ModelRunRequest, sim_store: SimSetStore, lineage: LineageRegistry) -> ModelRunJob:
        cfg = self._cfg or TouchstoneConfig.from_env()
        if not cfg.is_live_configured:
            return super().run_analysis(req, sim_store, lineage)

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

    def _row_to_job(self, rec: CatModelRunRecord) -> ModelRunJob:
        return ModelRunJob(
            job_id=rec.job_id,
            vendor=rec.vendor,
            model_version=rec.model_version,
            programme_id=rec.programme_id,
            edm_database_name=rec.edm_database_name,
            status=rec.status,
            mode=rec.mode,
            sim_set_id=rec.sim_set_id,
            manifest_id=rec.manifest_id,
            exposure_eclipse_programme_id=rec.exposure_eclipse_programme_id,
            linked_total_tiv_m=rec.linked_total_tiv_m,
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
        with get_session() as db:
            rows = (
                db.query(CatModelRunRecord)
                .order_by(CatModelRunRecord.created_at.desc())
                .all()
            )
            return [self._row_to_job(r) for r in rows]
