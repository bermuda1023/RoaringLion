"""Book-level master catalogue and per-peril-region rho settings for cross-vendor roll-up."""

from __future__ import annotations

from typing import Any

from pydantic import Field, field_validator

from app.db.database import get_session
from app.db.models import SimSetRecord
from app.engine.trial_map import BOOK_MAPPER_VERSION, BOOK_TRIALS, REGION_SCALE_RULE, is_book_sim_set_id
from app.models.common import CamelModel
from app.models.enums import ModelVendor
from app.services.lineage import canonical_hash
from app.services.model_views import vendor_from_sim
from app.services.preferences import read_governed_preference, write_governed_preference

MASTER_CATALOG_PREF_KEY = "cat-master-catalog"
DEFAULT_OVERLAP_RHO = 0.70
# The settings answer lists at most this many book views, newest first. `bookViewCount` gives them all.
MAX_BOOK_VIEW_REPORTS = 200


class MasterCatalogSettings(CamelModel):
    master_catalog_vendor: ModelVendor = ModelVendor.RMS
    master_catalog_id: str = ""
    default_overlap_rho: float = Field(default=DEFAULT_OVERLAP_RHO, ge=0.0, le=1.0)
    peril_region_rho: dict[str, float] = Field(default_factory=dict)

    @field_validator("master_catalog_id", mode="before")
    @classmethod
    def _strip_catalog_id(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("peril_region_rho", mode="before")
    @classmethod
    def _validate_rho_map(cls, value: Any) -> dict[str, float]:
        if not value:
            return {}
        if not isinstance(value, dict):
            raise ValueError("perilRegionRho must be an object mapping region-peril keys to rho in [0, 1].")
        cleaned: dict[str, float] = {}
        for raw_key, raw_rho in value.items():
            key = str(raw_key or "").strip().upper()
            if not key:
                continue
            rho = float(raw_rho)
            if rho < 0.0 or rho > 1.0:
                raise ValueError(f"rho for {key} must be between 0.0 and 1.0 (got {rho}).")
            cleaned[key] = round(rho, 4)
        return cleaned


class MasterCatalogCandidate(CamelModel):
    sim_set_id: str
    name: str
    event_catalog_id: str
    vendor: str | None = None
    num_trials: int
    region_perils: list[str] = []


class MasterCatalogResponse(MasterCatalogSettings):
    resolved_master_sim_set_id: str
    resolved_master_catalog_id: str
    available_masters: list[MasterCatalogCandidate] = []
    # What each stored book view asked of the master and got: rho per key and keys not tied to it.
    # Each row holds at most `trial_map.REPORT_MAX_KEYS` keys (`keyCount` and `keysHidden` say what is left out).
    book_views: list[dict[str, Any]] = []
    book_view_count: int = 0


def get_master_catalog_settings() -> MasterCatalogSettings:
    pref = read_governed_preference(MASTER_CATALOG_PREF_KEY)
    if pref is None or not isinstance(pref.value, dict):
        return MasterCatalogSettings()
    try:
        return MasterCatalogSettings.model_validate(pref.value)
    except Exception:
        return MasterCatalogSettings()


def save_master_catalog_settings(settings: MasterCatalogSettings) -> MasterCatalogSettings:
    normalized = MasterCatalogSettings.model_validate(settings.model_dump(mode="json"))
    write_governed_preference(MASTER_CATALOG_PREF_KEY, normalized.model_dump(mode="json", by_alias=True))
    try:
        from app.services.calc_cache import mark_results_stale

        mark_results_stale()
    except Exception:
        pass
    return normalized


def rho_for_peril_region(
    settings: MasterCatalogSettings,
    rp_key: str,
    *,
    overlaps: bool,
) -> float:
    if not overlaps:
        return 0.0
    key = (rp_key or "").strip().upper()
    if key in settings.peril_region_rho:
        return float(settings.peril_region_rho[key])
    return float(settings.default_overlap_rho)


def list_master_candidates() -> list[MasterCatalogCandidate]:
    import json

    with get_session() as db:
        rows = (
            db.query(SimSetRecord)
            .filter(SimSetRecord.is_industry_catalog.is_(False))
            .order_by(SimSetRecord.created_at.desc())
            .all()
        )
        out: list[MasterCatalogCandidate] = []
        for rec in rows:
            if is_book_sim_set_id(rec.sim_set_id) or str(rec.sim_set_id or "").startswith("sim-vmerge-"):
                continue
            if int(rec.num_trials) != BOOK_TRIALS:
                continue
            vendor = vendor_from_sim(rec)
            try:
                rps = [str(x) for x in json.loads(rec.region_perils_json or "[]")]
            except Exception:
                rps = []
            out.append(
                MasterCatalogCandidate(
                    sim_set_id=rec.sim_set_id,
                    name=rec.name,
                    event_catalog_id=rec.event_catalog_id,
                    vendor=vendor.value if vendor else None,
                    num_trials=int(rec.num_trials),
                    region_perils=rps,
                )
            )
        return out


def resolve_master_sim_set_id(
    fallback_sim_id: str,
    settings: MasterCatalogSettings | None = None,
) -> str:
    cfg = settings or get_master_catalog_settings()
    wanted = (cfg.master_catalog_id or "").strip()
    if not wanted:
        return fallback_sim_id
    with get_session() as db:
        direct = db.get(SimSetRecord, wanted)
        if direct is not None and int(direct.num_trials) == BOOK_TRIALS:
            return direct.sim_set_id
        matches = (
            db.query(SimSetRecord)
            .filter(
                SimSetRecord.event_catalog_id == wanted,
                SimSetRecord.is_industry_catalog.is_(False),
                SimSetRecord.num_trials == BOOK_TRIALS,
            )
            .order_by(SimSetRecord.created_at.desc())
            .all()
        )
        matches = [
            m
            for m in matches
            if not is_book_sim_set_id(m.sim_set_id) and not str(m.sim_set_id or "").startswith("sim-vmerge-")
        ]
        for rec in matches:
            vendor = vendor_from_sim(rec)
            if vendor == cfg.master_catalog_vendor:
                return rec.sim_set_id
        if matches:
            return matches[0].sim_set_id
    return fallback_sim_id


def book_region_members() -> tuple[dict[str, list[str]], str]:
    """The client's saved region mapping as 'region code -> area codes', and a short signature of it.

    Used by the book mapper to relate a client-defined region (for example GULF covering
    TX, AL, MS) to the master regions it overlaps. Only a mapping the client has saved is
    used; the unsaved starter template is not, so nothing is guessed from a house list.
    It is used whether or not the mapping is switched on for EP splits: that switch is a
    reporting choice and must not move the book view.
    """
    from app.services.region_taxonomy import load_region_taxonomy

    taxonomy = load_region_taxonomy()
    if taxonomy.source != "saved":
        return {}, "none"
    members = {str(r.region_code): [str(a) for a in r.areas] for r in taxonomy.regions}
    return members, canonical_hash(sorted((k, sorted(v)) for k, v in members.items()))


def master_config_signature(
    settings: MasterCatalogSettings,
    resolved_master_sim_set_id: str,
    *,
    region_mapping_sig: str = "",
    master_content_hash: str = "",
) -> str:
    """Signature of everything a stored book view depends on besides its own table.

    It carries the mapper version, so views built by an older mapping rule are rebuilt,
    and the region mapping and master content, so a change to either rebuilds them too.
    """
    return canonical_hash(
        {
            "mapper_version": BOOK_MAPPER_VERSION,
            "region_scale_rule": REGION_SCALE_RULE,
            "vendor": settings.master_catalog_vendor.value,
            "master_sim_set_id": resolved_master_sim_set_id,
            "master_content_hash": master_content_hash,
            "default_overlap_rho": round(float(settings.default_overlap_rho), 4),
            "peril_region_rho": {k: round(float(v), 4) for k, v in sorted(settings.peril_region_rho.items())},
            "region_mapping": region_mapping_sig,
        }
    )


def list_book_view_reports() -> tuple[list[dict[str, Any]], int]:
    """Reports of the newest stored book views, and how many book views there are.

    The answer has a fixed upper size however many tables and region keys have been uploaded.
    """
    import json

    from app.db.database import get_data_dir

    with get_session() as db:
        rows = db.query(SimSetRecord.sim_set_id).order_by(SimSetRecord.created_at.desc()).all()
    ids = [str(row[0]) for row in rows if is_book_sim_set_id(str(row[0]))]
    out: list[dict[str, Any]] = []
    for book_id in ids[:MAX_BOOK_VIEW_REPORTS]:
        meta_path = get_data_dir() / "sim_sets" / f"{book_id}.meta.json"
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        info = payload.get("book_view") if isinstance(payload, dict) else None
        # A view stored by an older version is rebuilt on next use; its report no longer says what will be used.
        if isinstance(info, dict) and info.get("mapperVersion") == BOOK_MAPPER_VERSION:
            out.append({"simSetId": book_id[: -len("-b100k")], "bookSimSetId": book_id, **info})
    return out, len(ids)


def describe_master_catalog(fallback_sim_id: str) -> MasterCatalogResponse:
    cfg = get_master_catalog_settings()
    resolved_id = resolve_master_sim_set_id(fallback_sim_id, cfg)
    resolved_catalog = ""
    with get_session() as db:
        rec = db.get(SimSetRecord, resolved_id)
        if rec is not None:
            resolved_catalog = rec.event_catalog_id
    book_views, book_view_count = list_book_view_reports()
    return MasterCatalogResponse(
        master_catalog_vendor=cfg.master_catalog_vendor,
        master_catalog_id=cfg.master_catalog_id,
        default_overlap_rho=cfg.default_overlap_rho,
        peril_region_rho=cfg.peril_region_rho,
        resolved_master_sim_set_id=resolved_id,
        resolved_master_catalog_id=resolved_catalog,
        available_masters=list_master_candidates(),
        book_views=book_views,
        book_view_count=book_view_count,
    )
