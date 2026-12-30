"""Persisted Cat Model connection settings (Verisk AIR Touchstone v13, Synergy Studio, Moody's RMS IRP).

Stored in `DeskPreferenceRecord` under key `cat_model_connections`. Secrets (passwords, client
secrets, API keys) are write-only on the wire: GET/PUT responses only return boolean `has*` flags
and never echo raw secrets back to the browser.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Literal

import httpx

from app.adapters.verisk_touchstone import SynergyStudioAuthClient, TouchstoneConfig, VeriskTouchstoneClient
from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.models.common import CamelModel

CAT_MODEL_CONN_PREF_KEY = "cat_model_connections"


class CatModelConnectionsOut(CamelModel):
    # Verisk AIR Touchstone v13 (WCF SOAP + SQL)
    air_host: str = ""
    air_endpoint_path: str = "/FEP/AirServiceFacade.svc"
    air_re_endpoint_path: str = "/FEP/VeriskServiceFacade.svc"
    air_auth_mode: Literal["NTLM", "BASIC", "TOKEN"] = "NTLM"
    air_username: str = ""
    air_has_password: bool = False
    air_license_uid: str = ""
    air_business_unit_sid: int = 1
    air_sql_instance_sid: int = 1
    air_verify_ssl: bool = True
    air_sql_server_uri: str = ""
    air_live_configured: bool = False
    # Verisk Synergy Studio (Cloud REST OAuth2)
    synergy_token_url: str = ""
    synergy_client_id: str = ""
    synergy_has_client_secret: bool = False
    synergy_scope: str = ""
    synergy_live_configured: bool = False
    # Moody's RMS IRP
    rms_base_url: str = ""
    rms_tenant: str = ""
    rms_auth_mode: Literal["API_KEY", "OAUTH2"] = "API_KEY"
    rms_client_id: str = ""
    rms_has_api_key: bool = False
    rms_live_configured: bool = False
    # Moody's RMS RDM (Results Database — SQL Server direct bulk pull)
    rms_rdm_host: str = ""
    rms_rdm_database: str = ""
    rms_rdm_auth_mode: Literal["SQL_LOGIN", "KERBEROS_AD"] = "KERBEROS_AD"
    rms_rdm_username: str = ""
    rms_rdm_has_password: bool = False
    rms_rdm_driver: str = "ODBC Driver 18 for SQL Server"
    rms_rdm_encrypt: bool = True
    rms_rdm_trust_server_cert: bool = False
    rms_rdm_default_perspective: Literal["GU", "GR", "RL", "RP", "PF", "SS"] = "RL"
    rms_rdm_default_granularity: Literal["AREA", "STATE", "CRESTA", "PORTFOLIO"] = "STATE"
    rms_rdm_schema_overrides: dict[str, str] = {}
    rms_rdm_live_configured: bool = False
    # Global primary cat model for portfolio roll-ups, unadjusted view & tail optimization
    primary_rollup_vendor: Literal["RMS", "AIR"] = "RMS"
    # Global default when both AIR CEDE and RMS EDM runs are ticked for the same peril
    default_exposure_source: Literal["RMS", "AIR"] = "RMS"
    updated_at: str = ""


class CatModelConnectionsSaveRequest(CamelModel):
    air_host: str = ""
    air_endpoint_path: str = "/FEP/AirServiceFacade.svc"
    air_re_endpoint_path: str = "/FEP/VeriskServiceFacade.svc"
    air_auth_mode: Literal["NTLM", "BASIC", "TOKEN"] = "NTLM"
    air_username: str = ""
    air_password: str | None = None  # None or "" preserves existing secret unless clear_air_password=True
    clear_air_password: bool = False
    air_license_uid: str = ""
    air_business_unit_sid: int = 1
    air_sql_instance_sid: int = 1
    air_verify_ssl: bool = True
    air_sql_server_uri: str = ""
    synergy_token_url: str = ""
    synergy_client_id: str = ""
    synergy_client_secret: str | None = None
    clear_synergy_secret: bool = False
    synergy_scope: str = ""
    rms_base_url: str = ""
    rms_tenant: str = ""
    rms_auth_mode: Literal["API_KEY", "OAUTH2"] = "API_KEY"
    rms_client_id: str = ""
    rms_api_key: str | None = None
    clear_rms_api_key: bool = False
    rms_rdm_host: str = ""
    rms_rdm_database: str = ""
    rms_rdm_auth_mode: Literal["SQL_LOGIN", "KERBEROS_AD"] = "KERBEROS_AD"
    rms_rdm_username: str = ""
    rms_rdm_password: str | None = None
    clear_rms_rdm_password: bool = False
    rms_rdm_driver: str = "ODBC Driver 18 for SQL Server"
    rms_rdm_encrypt: bool = True
    rms_rdm_trust_server_cert: bool = False
    rms_rdm_default_perspective: Literal["GU", "GR", "RL", "RP", "PF", "SS"] = "RL"
    rms_rdm_default_granularity: Literal["AREA", "STATE", "CRESTA", "PORTFOLIO"] = "STATE"
    rms_rdm_schema_overrides: dict[str, str] | None = None
    primary_rollup_vendor: Literal["RMS", "AIR"] | None = None
    default_exposure_source: Literal["RMS", "AIR"] = "RMS"


class CatModelConnectionTestRequest(CamelModel):
    target: Literal["AIR_TOUCHSTONE", "AIR_SYNERGY", "RMS_IRP", "RMS_RDM"]


class CatModelConnectionTestResponse(CamelModel):
    target: str
    ok: bool
    mode: Literal["live", "mock"]
    message: str
    detail: str = ""


def _load_raw_doc() -> dict[str, Any]:
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, CAT_MODEL_CONN_PREF_KEY)
        if rec is None or not rec.value_json:
            return {}
        try:
            parsed = json.loads(rec.value_json)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}


def _to_out(doc: dict[str, Any]) -> CatModelConnectionsOut:
    air_host = str(doc.get("air_host") or os.environ.get("VERISK_TOUCHSTONE_HOST") or "").strip()
    synergy_url = str(doc.get("synergy_token_url") or os.environ.get("VERISK_SYNERGY_TOKEN_URL") or "").strip()
    synergy_cid = str(doc.get("synergy_client_id") or os.environ.get("VERISK_SYNERGY_CLIENT_ID") or "").strip()
    synergy_sec = str(doc.get("synergy_client_secret") or os.environ.get("VERISK_SYNERGY_CLIENT_SECRET") or "").strip()
    rms_url = str(doc.get("rms_base_url") or os.environ.get("RMS_IRP_BASE_URL") or "").strip()
    rms_key = str(doc.get("rms_api_key") or os.environ.get("RMS_IRP_API_KEY") or "").strip()
    air_pw = str(doc.get("air_password") or os.environ.get("VERISK_TOUCHSTONE_PASSWORD") or "").strip()
    rdm_host = str(doc.get("rms_rdm_host") or os.environ.get("RMS_RDM_HOST") or "").strip()
    rdm_db = str(doc.get("rms_rdm_database") or os.environ.get("RMS_RDM_DATABASE") or "").strip()
    rdm_pw = str(doc.get("rms_rdm_password") or os.environ.get("RMS_RDM_PASSWORD") or "").strip()
    raw_overrides = doc.get("rms_rdm_schema_overrides")
    rdm_overrides = (
        {str(k): str(v) for k, v in raw_overrides.items() if str(k).strip() and str(v).strip()}
        if isinstance(raw_overrides, dict)
        else {}
    )
    persp = str(doc.get("rms_rdm_default_perspective") or "RL").strip().upper()
    if persp not in ("GU", "GR", "RL", "RP", "PF", "SS"):
        persp = "RL"
    gran = str(doc.get("rms_rdm_default_granularity") or "STATE").strip().upper()
    if gran not in ("AREA", "STATE", "CRESTA", "PORTFOLIO"):
        gran = "STATE"
    rdm_auth = "SQL_LOGIN" if str(doc.get("rms_rdm_auth_mode") or "").strip().upper() == "SQL_LOGIN" else "KERBEROS_AD"

    return CatModelConnectionsOut(
        air_host=air_host,
        air_endpoint_path=str(doc.get("air_endpoint_path") or "/FEP/AirServiceFacade.svc"),
        air_re_endpoint_path=str(doc.get("air_re_endpoint_path") or "/FEP/VeriskServiceFacade.svc"),
        air_auth_mode=str(doc.get("air_auth_mode") or "NTLM"),  # type: ignore[arg-type]
        air_username=str(doc.get("air_username") or ""),
        air_has_password=bool(air_pw),
        air_license_uid=str(doc.get("air_license_uid") or os.environ.get("VERISK_TOUCHSTONE_LICENSE_UID") or ""),
        air_business_unit_sid=int(doc.get("air_business_unit_sid") or 1),
        air_sql_instance_sid=int(doc.get("air_sql_instance_sid") or 1),
        air_verify_ssl=bool(doc.get("air_verify_ssl", True)),
        air_sql_server_uri=str(doc.get("air_sql_server_uri") or ""),
        air_live_configured=bool(air_host),
        synergy_token_url=synergy_url,
        synergy_client_id=synergy_cid,
        synergy_has_client_secret=bool(synergy_sec),
        synergy_scope=str(doc.get("synergy_scope") or os.environ.get("VERISK_SYNERGY_SCOPE") or ""),
        synergy_live_configured=bool(synergy_url and synergy_cid and synergy_sec),
        rms_base_url=rms_url,
        rms_tenant=str(doc.get("rms_tenant") or ""),
        rms_auth_mode=str(doc.get("rms_auth_mode") or "API_KEY"),  # type: ignore[arg-type]
        rms_client_id=str(doc.get("rms_client_id") or ""),
        rms_has_api_key=bool(rms_key),
        rms_live_configured=bool(rms_url and rms_key),
        rms_rdm_host=rdm_host,
        rms_rdm_database=rdm_db,
        rms_rdm_auth_mode=rdm_auth,  # type: ignore[arg-type]
        rms_rdm_username=str(doc.get("rms_rdm_username") or os.environ.get("RMS_RDM_USERNAME") or ""),
        rms_rdm_has_password=bool(rdm_pw),
        rms_rdm_driver=str(doc.get("rms_rdm_driver") or "ODBC Driver 18 for SQL Server"),
        rms_rdm_encrypt=bool(doc.get("rms_rdm_encrypt", True)),
        rms_rdm_trust_server_cert=bool(doc.get("rms_rdm_trust_server_cert", False)),
        rms_rdm_default_perspective=persp,  # type: ignore[arg-type]
        rms_rdm_default_granularity=gran,  # type: ignore[arg-type]
        rms_rdm_schema_overrides=rdm_overrides,
        rms_rdm_live_configured=bool(rdm_host and rdm_db),
        primary_rollup_vendor=get_primary_rollup_vendor(doc),
        default_exposure_source=(
            "AIR" if str(doc.get("default_exposure_source") or "RMS").strip().upper() == "AIR" else "RMS"
        ),
        updated_at=str(doc.get("updated_at") or ""),
    )


def get_cat_model_connections() -> CatModelConnectionsOut:
    return _to_out(_load_raw_doc())


def get_primary_rollup_vendor(doc: dict[str, Any] | None = None) -> Literal["RMS", "AIR"]:
    """Firm-wide primary cat model ('RMS' or 'AIR') for portfolio rollups, unadjusted view & tail optimization.

    Synced with MasterCatalogSettings.master_catalog_vendor so Settings and Cat Modeling share one source of truth.
    """
    if isinstance(doc, dict) and doc.get("primary_rollup_vendor") is not None:
        explicit = str(doc.get("primary_rollup_vendor") or "RMS").strip().upper()
        return "AIR" if explicit == "AIR" else "RMS"
    try:
        from app.models.enums import ModelVendor
        from app.services.master_catalog import MASTER_CATALOG_PREF_KEY
        from app.services.preferences import get_preference

        pref = get_preference(MASTER_CATALOG_PREF_KEY)
        if pref is not None and isinstance(pref.value, dict):
            mv = str(pref.value.get("masterCatalogVendor") or pref.value.get("master_catalog_vendor") or "").strip().upper()
            if mv == ModelVendor.AIR.value:
                return "AIR"
            if mv == ModelVendor.RMS.value:
                return "RMS"
    except Exception:
        pass
    try:
        raw_doc = _load_raw_doc() if doc is None else doc
        raw = str(raw_doc.get("primary_rollup_vendor") or "RMS").strip().upper()
        return "AIR" if raw == "AIR" else "RMS"
    except Exception:
        return "RMS"


def get_default_exposure_source() -> Literal["RMS", "AIR"]:
    """Global preference for which vendor exposure DB feeds the map when both AIR CEDE & RMS EDM cover a peril."""
    try:
        raw = str(_load_raw_doc().get("default_exposure_source") or "RMS").strip().upper()
        return "AIR" if raw == "AIR" else "RMS"
    except Exception:
        return "RMS"


def save_cat_model_connections(req: CatModelConnectionsSaveRequest) -> CatModelConnectionsOut:
    prev = _load_raw_doc()
    now = datetime.now(timezone.utc).isoformat()

    air_pw = "" if req.clear_air_password else ((req.air_password or "").strip() or str(prev.get("air_password") or ""))
    syn_sec = (
        ""
        if req.clear_synergy_secret
        else ((req.synergy_client_secret or "").strip() or str(prev.get("synergy_client_secret") or ""))
    )
    rms_key = "" if req.clear_rms_api_key else ((req.rms_api_key or "").strip() or str(prev.get("rms_api_key") or ""))
    rdm_pw = "" if req.clear_rms_rdm_password else ((req.rms_rdm_password or "").strip() or str(prev.get("rms_rdm_password") or ""))
    prev_overrides = prev.get("rms_rdm_schema_overrides") if isinstance(prev.get("rms_rdm_schema_overrides"), dict) else {}
    rdm_overrides = (
        {str(k).strip(): str(v).strip() for k, v in req.rms_rdm_schema_overrides.items() if str(k).strip() and str(v).strip()}
        if req.rms_rdm_schema_overrides is not None
        else dict(prev_overrides)
    )
    if rdm_overrides:
        from app.services.rdm_connector import RdmSchemaMapping

        # Validate SQL table/column override identifiers immediately on save
        RdmSchemaMapping.from_overrides(rdm_overrides)

    doc = {
        "air_host": req.air_host.strip(),
        "air_endpoint_path": req.air_endpoint_path.strip() or "/FEP/AirServiceFacade.svc",
        "air_re_endpoint_path": req.air_re_endpoint_path.strip() or "/FEP/VeriskServiceFacade.svc",
        "air_auth_mode": req.air_auth_mode,
        "air_username": req.air_username.strip(),
        "air_password": air_pw,
        "air_license_uid": req.air_license_uid.strip(),
        "air_business_unit_sid": max(1, int(req.air_business_unit_sid)),
        "air_sql_instance_sid": max(1, int(req.air_sql_instance_sid)),
        "air_verify_ssl": bool(req.air_verify_ssl),
        "air_sql_server_uri": req.air_sql_server_uri.strip(),
        "synergy_token_url": req.synergy_token_url.strip(),
        "synergy_client_id": req.synergy_client_id.strip(),
        "synergy_client_secret": syn_sec,
        "synergy_scope": req.synergy_scope.strip(),
        "rms_base_url": req.rms_base_url.strip(),
        "rms_tenant": req.rms_tenant.strip(),
        "rms_auth_mode": req.rms_auth_mode,
        "rms_client_id": req.rms_client_id.strip(),
        "rms_api_key": rms_key,
        "rms_rdm_host": req.rms_rdm_host.strip(),
        "rms_rdm_database": req.rms_rdm_database.strip(),
        "rms_rdm_auth_mode": req.rms_rdm_auth_mode,
        "rms_rdm_username": req.rms_rdm_username.strip(),
        "rms_rdm_password": rdm_pw,
        "rms_rdm_driver": req.rms_rdm_driver.strip() or "ODBC Driver 18 for SQL Server",
        "rms_rdm_encrypt": bool(req.rms_rdm_encrypt),
        "rms_rdm_trust_server_cert": bool(req.rms_rdm_trust_server_cert),
        "rms_rdm_default_perspective": req.rms_rdm_default_perspective,
        "rms_rdm_default_granularity": req.rms_rdm_default_granularity,
        "rms_rdm_schema_overrides": rdm_overrides,
        "primary_rollup_vendor": (
            ("AIR" if req.primary_rollup_vendor == "AIR" else "RMS")
            if req.primary_rollup_vendor is not None
            else get_primary_rollup_vendor(prev)
        ),
        "default_exposure_source": "AIR" if req.default_exposure_source == "AIR" else "RMS",
        "updated_at": now,
    }
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, CAT_MODEL_CONN_PREF_KEY)
        if rec is None:
            rec = DeskPreferenceRecord(pref_key=CAT_MODEL_CONN_PREF_KEY, value_json=json.dumps(doc))
            db.add(rec)
        else:
            rec.value_json = json.dumps(doc)
        db.commit()
    if req.primary_rollup_vendor in ("RMS", "AIR"):
        try:
            from app.models.enums import ModelVendor
            from app.services.master_catalog import get_master_catalog_settings, save_master_catalog_settings

            cur_mc = get_master_catalog_settings()
            target_vendor = ModelVendor.AIR if req.primary_rollup_vendor == "AIR" else ModelVendor.RMS
            if cur_mc.master_catalog_vendor != target_vendor:
                save_master_catalog_settings(cur_mc.model_copy(update={"master_catalog_vendor": target_vendor}))
        except Exception:
            pass
    try:
        from app.services.calc_cache import mark_results_stale

        mark_results_stale()
    except Exception:
        pass
    return _to_out(doc)


def resolve_touchstone_config() -> TouchstoneConfig:
    """Resolve TouchstoneConfig from saved Settings DB first, falling back to environment variables."""
    env_cfg = TouchstoneConfig.from_env()
    doc = _load_raw_doc()
    host = str(doc.get("air_host") or "").strip() or env_cfg.host
    return TouchstoneConfig(
        host=host,
        endpoint_path=str(doc.get("air_endpoint_path") or "").strip() or env_cfg.endpoint_path,
        business_unit_sid=int(doc.get("air_business_unit_sid") or env_cfg.business_unit_sid or 1),
        sql_instance_sid=int(doc.get("air_sql_instance_sid") or env_cfg.sql_instance_sid or 1),
        license_uid=str(doc.get("air_license_uid") or "").strip() or env_cfg.license_uid,
        verify_ssl=bool(doc.get("air_verify_ssl", env_cfg.verify_ssl)),
        synergy_token_url=str(doc.get("synergy_token_url") or "").strip() or env_cfg.synergy_token_url,
        synergy_client_id=str(doc.get("synergy_client_id") or "").strip() or env_cfg.synergy_client_id,
        synergy_client_secret=str(doc.get("synergy_client_secret") or "").strip() or env_cfg.synergy_client_secret,
        synergy_scope=str(doc.get("synergy_scope") or "").strip() or env_cfg.synergy_scope,
    )


def test_cat_model_connection(target: str) -> CatModelConnectionTestResponse:
    cfg = resolve_touchstone_config()
    doc = _load_raw_doc()

    if target == "AIR_TOUCHSTONE":
        if not cfg.is_live_configured:
            return CatModelConnectionTestResponse(
                target=target,
                ok=True,
                mode="mock",
                message="No Touchstone Host configured — running in deterministic mock mode.",
                detail="Enter your Touchstone server host (e.g. touchstone.company.internal) and save to test live connectivity.",
            )
        try:
            client = VeriskTouchstoneClient(TouchstoneConfig(**{**cfg.__dict__, "timeout_s": 8.0}))
            client.call("GetBusinessUnits", {})
            return CatModelConnectionTestResponse(
                target=target,
                ok=True,
                mode="live",
                message=f"Connected to Touchstone WCF endpoint ({cfg.service_url}).",
                detail="GetBusinessUnits succeeded.",
            )
        except Exception as exc:
            return CatModelConnectionTestResponse(
                target=target,
                ok=False,
                mode="live",
                message=f"Could not reach Touchstone endpoint ({cfg.service_url}).",
                detail=str(exc),
            )

    if target == "AIR_SYNERGY":
        if not (cfg.synergy_token_url and cfg.synergy_client_id and cfg.synergy_client_secret):
            return CatModelConnectionTestResponse(
                target=target,
                ok=True,
                mode="mock",
                message="Synergy Studio OAuth2 credentials not configured.",
                detail="Enter Token URL, Client ID, and Client Secret from apicatalog.verisk.com.",
            )
        try:
            auth = SynergyStudioAuthClient(TouchstoneConfig(**{**cfg.__dict__, "timeout_s": 8.0}))
            auth.get_bearer_token(force_refresh=True)
            return CatModelConnectionTestResponse(
                target=target,
                ok=True,
                mode="live",
                message="OAuth 2.0 Bearer token acquired from Verisk Synergy Studio.",
            )
        except Exception as exc:
            return CatModelConnectionTestResponse(
                target=target,
                ok=False,
                mode="live",
                message="Synergy Studio OAuth 2.0 token request failed.",
                detail=str(exc),
            )

    if target == "RMS_RDM":
        from app.services.rdm_connector import test_rms_rdm_connection

        return test_rms_rdm_connection(doc)

    # RMS_IRP
    rms_url = str(doc.get("rms_base_url") or os.environ.get("RMS_IRP_BASE_URL") or "").strip()
    rms_key = str(doc.get("rms_api_key") or os.environ.get("RMS_IRP_API_KEY") or "").strip()
    if not rms_url:
        return CatModelConnectionTestResponse(
            target=target,
            ok=True,
            mode="mock",
            message="No RMS IRP Base URL configured — running in deterministic mock mode.",
            detail="Add your Moody's RMS IRP URL and API Key when ready.",
        )
    try:
        with httpx.Client(timeout=8.0) as hc:
            headers = {"Authorization": f"Bearer {rms_key}"} if rms_key else {}
            resp = hc.get(rms_url, headers=headers)
            return CatModelConnectionTestResponse(
                target=target,
                ok=resp.status_code < 500,
                mode="live",
                message=f"RMS IRP endpoint responded with HTTP {resp.status_code}.",
            )
    except Exception as exc:
        return CatModelConnectionTestResponse(
            target=target,
            ok=False,
            mode="live",
            message=f"Could not reach RMS IRP endpoint ({rms_url}).",
            detail=str(exc),
        )
