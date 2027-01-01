"""RoaringLion FastAPI entrypoint — Phase 0 + Phase 1 (Persistent CMS, Parquet SimSets/ELT, ILW Library, Breadcrumbs)."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from app.db.database import init_engine
from app.exposure.stored_exposure import purge_synthetic_exposure_databases
from app.engine.ilw import evaluate_ilw_trial_payouts, price_ilw_with_portfolio_hedge
from app.engine.snapshot_table import event_table
from app.services.book_tables import active_master_yelt, book_yelts_for_deals
from app.engine.pricing_link import validate_layer_brokerage
from app.engine.slice_runner import (
    evaluate_deterministic_run,
    validate_dag_acyclic,
)
from app.models.deal_analytics import DealAnalyticsResponse, TailBasisView, TailViewRequest
from app.models.domain import (
    BreadcrumbStep,
    DagEvalResponse,
    DeterministicRunRequest,
    DeterministicRunResponse,
    GraphSpec,
    PortfolioCompareRequest,
    PortfolioCompareResponse,
    PortfolioHedgeComparisonResponse,
    PortfolioRollupResponse,
    ProgrammeDeal,
    RunManifest,
    UpliftRule,
)
from app.models.enums import ContractDirection, NodeType, ProgrammeStatus, StructureType, ViewOfRisk, is_hedge_direction
from app.models.phase1 import (
    ContractCreate,
    ContractFull,
    ContractLayer,
    ContractLayerSpec,
    ContractLayersUpdateRequest,
    ContractUpdate,
    EltIngestRequest,
    IlwPriceRequest,
    IlwPriceResponse,
    BindLayerPreview,
    BindLayersRequest,
    PricingBinding,
    RelatedProgramme,
    SimSetDetail,
    SliceRollupRequest,
    StaleManifestInfo,
    YeltFromNodeRequest,
)
from app.services.actor_identity import (
    ActorIdentity,
    ActorNameError,
    NAME_HEADER,
    client_address,
    reset_request_identity,
    set_request_identity,
    validate_actor_name,
)
from app.services.branching import BranchService, apply_branch_overrides
from app.services.business_planning import BusinessPlanStore, build_business_plan_portfolios
from app.services.contract_version import StaleContractVersion
from app.services.contracts import (
    ContractStore,
    contract_layers,
    contract_to_programme_deal,
    enrich_layers_with_loss_ratio,
)
from app.services.graph_templates import GraphTemplate, build_graph_templates
from app.services.fund_assumptions import FundAssumptionsReadError
from app.services.calc_dispatch import (
    dispatch_bound_gross_loss,
    dispatch_deal_analytics,
    dispatch_portfolio_comparison,
    dispatch_portfolio_hedge_comparison,
    dispatch_portfolio_rollup,
    dispatch_programme_dag,
    dispatch_tail_basis,
)
from app.services.heavy_eval import heavy_eval
from app.services.intake_gate import run_exclusive
from app.services.layer_loss_data import layer_no_loss_data
from app.services.lineage import LineageRegistry
from app.services.secret_redaction import scrub_response_body, scrub_text
from app.services.currency import CURRENCY_NOT_STATED
from app.services.node_outputs import node_currency_is_guess, node_yelt_table, resolve_pricing_links, yelt_export_bytes, yelt_summary
from app.services.portfolio_snapshot import (
    candidates_for_scope,
    default_included,
    load_planned_candidates,
    make_snapshot_resolver,
    programme_snapshot_row,
    scope_from_params,
    snapshot_loss_files,
)
from app.services.sim_sets import SimSetStore
from app.adapters.cat_models import CatModelOrchestrator
from app.routes_exposure import create_exposure_router
from app.routes_extended import create_extended_router
from app.jobs import register_background_jobs
from app.routes_intake import create_intake_router
from app.routes_live_weather import create_live_weather_router
from app.routes_public_api import create_public_api_router
from app.services.api_keys import (
    api_key_actor_name,
    api_keys_env_present,
    extract_api_key_from_headers,
    extract_api_key_with_source,
    has_configured_api_keys,
    summarize_api_keys_for_status,
    verify_api_key,
)

logger = logging.getLogger(__name__)

_DISABLE_OPENAPI = (os.environ.get("KRAKEN_DISABLE_OPENAPI_DOCS") or "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_RAW_CORS_ORIGINS = [
    o.strip() for o in (os.environ.get("CORS_ALLOW_ORIGINS") or "").split(",") if o.strip()
]
_CORS_ALLOW_ORIGINS = _RAW_CORS_ORIGINS if _RAW_CORS_ORIGINS else ["*"]

_OPENAPI_TAGS = [
    {
        "name": "v1 · Headless Engine",
        "description": "Stable, versioned REST endpoints for headless pricing, stateless DAG & EP calculations, contract reads, and Rust-batched portfolio rollups.",
    },
    {
        "name": "Contracts & Programmes",
        "description": "Programme CMS ledger, layers, renewals, prior-year linkage, notes, and programme file buckets.",
    },
    {
        "name": "Pricing & DAG Studio",
        "description": "DAG evaluation, uplift sets, experience blending, curve reshaper, deterministic traces, deal analytics, and YoY model EP comparisons.",
    },
    {
        "name": "Portfolio & Rollups",
        "description": "Bound/planned portfolio rollups, Euler Co-TVaR attribution, What-If branches, hedge comparisons, and business planning.",
    },
    {
        "name": "Portfolio Optimizer",
        "description": "HiGHS LP/MILP portfolio optimization, efficient frontier sweeps, and saved optimizer runs.",
    },
    {
        "name": "Loss Sets & ELT",
        "description": "YELT/ELT Parquet ingestion, Rust Rayon ELT simulation, event rate tables, RMS RDM connectors, and region mapping taxonomy.",
    },
    {
        "name": "Exposure & Map",
        "description": "EDM/CEDE location ingestion, geo rollups, hurricane/wildfire footprint impacts, and YoY exposure diffs.",
    },
    {
        "name": "Exports & Tear-Sheets",
        "description": "Formula-driven Excel (.xlsx) and HTML deal tear-sheets, YELT exports, and audit lineage manifests.",
    },
    {
        "name": "System & Governance",
        "description": "Health probes, enterprise deployment diagnostics, license/auth status, and platform settings.",
    },
]

app = FastAPI(
    title="Kraken / RoaringLion Catastrophe Reinsurance Engine API",
    version="0.2.0",
    description=(
        "Headless catastrophe reinsurance pricing, portfolio rollup, and HiGHS LP/MILP optimization API "
        "backed by the compiled Rust + Rayon `roaring_lion_engine` kernel. "
        "Authenticate programmatic integrations via `Authorization: Bearer <api-key>` or `X-API-Key: <api-key>`, "
        "or human sessions via corporate SSO reverse-proxy (`KRAKEN_AUTH_MODE=trusted_proxy`)."
    ),
    openapi_tags=_OPENAPI_TAGS,
    docs_url=None if _DISABLE_OPENAPI else "/docs",
    redoc_url=None if _DISABLE_OPENAPI else "/redoc",
    openapi_url=None if _DISABLE_OPENAPI else "/openapi.json",
)


def _infer_openapi_tag(path: str) -> str:
    p = (path or "").lower()
    if p.startswith("/api/v1/"):
        return "v1 · Headless Engine"
    if p.startswith(("/api/health", "/api/system/", "/api/settings", "/api/directory", "/api/benchmarks")):
        return "System & Governance"
    if p.startswith("/api/exports"):
        return "Exports & Tear-Sheets"
    if p.startswith("/api/optimizer"):
        return "Portfolio Optimizer"
    if p.startswith(("/api/portfolio", "/api/branches", "/api/business-plans", "/api/fund", "/api/retro")):
        return "Portfolio & Rollups"
    if p.startswith(("/api/sim-sets", "/api/cat-models", "/api/master-catalog", "/api/event-rates", "/api/region-taxonomy")):
        return "Loss Sets & ELT"
    if p.startswith(("/api/exposure", "/api/live-weather")):
        return "Exposure & Map"
    if p.startswith(("/api/contracts", "/api/intake", "/api/submissions", "/api/program-watch", "/api/program-changes")):
        return "Contracts & Programmes"
    return "Pricing & DAG Studio"


def _custom_openapi() -> dict[str, Any]:
    if app.openapi_schema is not None:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=_OPENAPI_TAGS,
    )
    comps = schema.setdefault("components", {})
    schemes = comps.setdefault("securitySchemes", {})
    schemes["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "Scoped service API key configured via KRAKEN_API_KEYS_JSON or KRAKEN_API_KEYS_FILE.",
    }
    schemes["ApiKeyHeader"] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "Alternative header for scoped service API keys.",
    }
    schemes["SsoProxyUser"] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-Auth-Request-User",
        "description": "Corporate SSO identity header injected by a trusted reverse proxy (KRAKEN_AUTH_MODE=trusted_proxy).",
    }
    schema["security"] = [
        {"BearerAuth": []},
        {"ApiKeyHeader": []},
        {"SsoProxyUser": []},
    ]
    for path, path_item in (schema.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        inferred = _infer_openapi_tag(path)
        for method_key, op in path_item.items():
            if method_key.lower() not in {"get", "post", "put", "patch", "delete", "head", "options"}:
                continue
            if isinstance(op, dict) and not op.get("tags"):
                op["tags"] = [inferred]
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi  # type: ignore[method-assign]

_LICENSE_EXEMPT_PATHS = frozenset({"/api/health", "/api/system/deployment-status"})
_OPENAPI_DOC_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})


def _is_placeholder_secret(raw: str) -> bool:
    clean = (raw or "").strip()
    return not clean or clean.upper().startswith("CHANGE_ME")


# API answers are data, not pages: nothing in them may load or run anything.
_API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
# The HTML tear-sheets carry their own <style> block and one inline handler, the print button.
# The hash is of the text "window.print()", so no other inline script can run.
_API_HTML_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "script-src 'unsafe-hashes' 'sha256-MguIPR6qNR8D3B+eAlK+bIRTZe8t3wkOY4B/56Me9FU='; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def _apply_security_headers(request: Request, response: Response, request_id: str) -> None:
    response.headers["X-Request-ID"] = request_id
    # The interactive API docs load their script from a CDN, so they are left out. They are off in production.
    if request.url.path not in _OPENAPI_DOC_PATHS:
        is_html = (response.headers.get("content-type") or "").lower().startswith("text/html")
        response.headers.setdefault("Content-Security-Policy", _API_HTML_CSP if is_html else _API_CSP)
        # Book data must not be kept by a browser or a shared cache.
        response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    hsts_forced = (os.environ.get("KRAKEN_ENABLE_HSTS") or "").strip().lower() in {"1", "true", "yes", "on"}
    is_https = request.url.scheme == "https" or (request.headers.get("x-forwarded-proto") or "").lower() == "https"
    if hsts_forced or is_https:
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")


_AUTH_MODE_INVALID = "invalid"
_AUTH_NOT_SET_UP_DETAIL = (
    "Sign-in is not set up, so the API is not serving data. Set KRAKEN_AUTH_MODE=trusted_proxy "
    "(with KRAKEN_AUTH_PROXY_SECRET) or KRAKEN_AUTH_MODE=api_key "
    "(with KRAKEN_API_KEYS_JSON or KRAKEN_API_KEYS_FILE). "
    "For local development only, set KRAKEN_DEV_NO_AUTH=1."
)
_AUTH_MODE_INVALID_DETAIL = (
    "KRAKEN_AUTH_MODE has a value the app does not know, so the API is not serving data. "
    "Use trusted_proxy or api_key."
)


def _raw_auth_mode() -> str:
    return (os.environ.get("KRAKEN_AUTH_MODE") or "none").strip().lower().replace("-", "_")


def _active_auth_mode() -> str:
    raw = _raw_auth_mode()
    if raw in {"trusted_proxy", "proxy", "sso"}:
        return "trusted_proxy"
    if raw in {"api_key", "apikey", "bearer"}:
        return "api_key"
    if raw == "none":
        # A key list with no mode must not leave the API open to a caller who sends no key.
        return "api_key" if api_keys_env_present() else "none"
    # A typo or a guess such as "oidc" must never mean "no sign-in".
    return _AUTH_MODE_INVALID


def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _allow_unauthenticated_lan() -> bool:
    return _env_flag("KRAKEN_ALLOW_UNAUTHENTICATED_LAN")


def _dev_no_auth() -> bool:
    """The developer said, in so many words, to run with no sign-in. Ignored on a locked appliance."""
    from app.services.licensing import APPLIANCE_LOCKED

    return not APPLIANCE_LOCKED and _env_flag("KRAKEN_DEV_NO_AUTH")


def _unauthenticated_allowed() -> bool:
    """With no sign-in mode, serve only when an operator has asked for that explicitly."""
    return _allow_unauthenticated_lan() or _dev_no_auth()


def _trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = (os.environ.get("KRAKEN_TRUSTED_PROXY_CIDRS") or "").strip()
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid CIDR in KRAKEN_TRUSTED_PROXY_CIDRS: %s", token)
    return nets


def _is_auth_configured() -> bool:
    """True when request authentication posture is valid (fail closed on locked appliances)."""
    from app.services.licensing import APPLIANCE_LOCKED

    mode = _active_auth_mode()
    if mode == "trusted_proxy":
        # The shared secret is required. An address list alone is not sign-in: behind the
        # bundled web container every request arrives from the same trusted bridge address.
        return not _is_placeholder_secret((os.environ.get("KRAKEN_AUTH_PROXY_SECRET") or "").strip())
    if mode == "api_key":
        return has_configured_api_keys()
    if mode == _AUTH_MODE_INVALID:
        return False
    if APPLIANCE_LOCKED:
        return _allow_unauthenticated_lan() or has_configured_api_keys()
    return _unauthenticated_allowed()


def _log_auth_posture() -> None:
    """Say once, at start, how callers are checked. An open API is never silent."""
    mode = _active_auth_mode()
    if mode == _AUTH_MODE_INVALID:
        logger.error("KRAKEN_AUTH_MODE is not a known value. Every data request will be refused (503).")
    elif mode != "none":
        logger.info("Sign-in mode: %s (configured: %s).", mode, _is_auth_configured())
    elif _dev_no_auth():
        logger.warning(
            "KRAKEN_DEV_NO_AUTH is set: THE API IS SERVING DATA WITH NO SIGN-IN. "
            "Use this on a developer machine only. Never on a shared or hosted server."
        )
    elif _allow_unauthenticated_lan():
        logger.warning("KRAKEN_ALLOW_UNAUTHENTICATED_LAN is set: the API is serving data with no sign-in.")
    else:
        logger.error(
            "No sign-in mode is set. Every data request will be refused (503) until "
            "KRAKEN_AUTH_MODE=trusted_proxy or api_key is set."
        )


_log_auth_posture()


def _verify_trusted_proxy_origin(request: Request) -> tuple[bool, int, str]:
    """Verify request genuinely arrived via the configured corporate SSO reverse proxy."""
    raw_secret = (os.environ.get("KRAKEN_AUTH_PROXY_SECRET") or "").strip()
    proxy_secret = "" if _is_placeholder_secret(raw_secret) else raw_secret
    proxy_nets = _trusted_proxy_networks()
    if not proxy_secret:
        return (
            False,
            503,
            "KRAKEN_AUTH_MODE=trusted_proxy requires a non-placeholder KRAKEN_AUTH_PROXY_SECRET. "
            "KRAKEN_TRUSTED_PROXY_CIDRS is an extra check on top of the secret, not a replacement.",
        )
    hdr_secret = (request.headers.get("x-kraken-proxy-secret") or "").strip()
    if not hdr_secret or not hmac.compare_digest(proxy_secret.encode("utf-8"), hdr_secret.encode("utf-8")):
        return False, 401, "Untrusted proxy request: invalid or missing X-Kraken-Proxy-Secret."
    if proxy_nets:
        peer_host = (request.client.host if request.client else "") or ""
        try:
            peer_ip = ipaddress.ip_address(peer_host)
        except ValueError:
            return False, 401, "Untrusted proxy request: non-IP socket peer."
        if not any(peer_ip in net for net in proxy_nets):
            return False, 401, "Untrusted proxy request: peer IP is outside KRAKEN_TRUSTED_PROXY_CIDRS."
    return True, 200, ""


def _sso_user_header() -> str:
    """The one header the sign-in proxy puts the user in. No other header is ever read as an identity."""
    return (os.environ.get("KRAKEN_AUTH_USER_HEADER") or "x-auth-request-user").strip().lower()


def _effective_cors_origins() -> list[str]:
    """Determine allowed CORS origins dynamically.

    - Explicit `CORS_ALLOW_ORIGINS` always wins.
    - When unset on locked appliances, authenticated deployments (`trusted_proxy`/`api_key`),
      or enterprise profiles (`onprem`/`enterprise_cloud`), fail closed (`[]`) so arbitrary
      cross-origin callers never receive `Access-Control-Allow-Credentials: true`.
    - Only unauthenticated `starter_cloud` dev/test mode defaults to `["*"]`.
    """
    from app.services.licensing import APPLIANCE_LOCKED
    from app.services.runtime_profile import resolve_profile_name

    env_raw = [o.strip() for o in (os.environ.get("CORS_ALLOW_ORIGINS") or "").split(",") if o.strip()]
    if env_raw:
        return env_raw
    if (
        APPLIANCE_LOCKED
        or _active_auth_mode() != "none"
        or resolve_profile_name() in {"onprem", "enterprise_cloud"}
    ):
        return []
    return ["*"]


def _cors_headers_for_origin(origin: str | None) -> dict[str, str]:
    """Return strict CORS headers, never reflecting untrusted origins when allowlisted or locked."""
    allowed = _effective_cors_origins()
    if not origin:
        return {"Access-Control-Allow-Origin": "*"} if allowed == ["*"] else {}
    if allowed == ["*"] or origin in allowed:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Expose-Headers": "X-Request-ID",
            "Vary": "Origin",
        }
    return {"Vary": "Origin"} if allowed else {}


def _validate_sso_identity(raw: str) -> str:
    """Validate corporate SSO user identity (email / UPN / display name) from a trusted reverse proxy."""
    ident = " ".join((raw or "").split())
    if not ident or len(ident) > 120:
        raise ActorNameError("SSO identity header must be 1-120 characters.")
    if not any(ch.isalnum() for ch in ident):
        raise ActorNameError("SSO identity header must contain alphanumeric characters.")
    for ch in ident:
        if ch.isalnum() or ch in " .'-_@+":
            continue
        raise ActorNameError("SSO identity header contains unsupported characters.")
    return ident


@app.middleware("http")
async def enterprise_governance_middleware(request: Request, call_next):
    """Enforce license, features, seats, SSO proxy trust, and actor identity in one ordered pipeline."""
    from app.services.licensing import (
        APPLIANCE_LOCKED,
        LicenseEntitlementError,
        is_feature_permitted,
        is_license_enforced,
        record_and_enforce_seat,
        required_feature_for_path,
        verify_license,
    )
    from app.services.runtime_profile import resolve_profile_name

    method = request.method.upper()
    is_exempt = method == "OPTIONS" or request.url.path in _LICENSE_EXEMPT_PATHS
    lic = None

    if not is_exempt:
        # 1. Offline cryptographic license, clock-rollback, and feature-flag verification
        if is_license_enforced():
            lic = verify_license(active_profile=resolve_profile_name(), check_clock_hwm=True)
            if not lic.permitted:
                return JSONResponse(
                    status_code=403,
                    content={"detail": lic.reason, "licenseStatus": lic.status},
                )
            req_feat = required_feature_for_path(request.url.path)
            if req_feat and not is_feature_permitted(lic, req_feat):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": f"Enterprise license does not include feature '{req_feat}'.",
                        "licenseStatus": "FEATURE_NOT_LICENSED",
                    },
                )

    # 2. Authentication & Actor Identity (fails closed on locked appliances unless configured)
    auth_mode = _active_auth_mode()
    name: str | None = None
    # True only when the name comes from the sign-in proxy or an API key.
    verified = False
    presented_api_key, key_source = extract_api_key_with_source(request.headers)
    api_keys_enabled = has_configured_api_keys()
    is_openapi_doc_get = (
        not _DISABLE_OPENAPI
        and method in {"GET", "HEAD"}
        and request.url.path in _OPENAPI_DOC_PATHS
        # Keys with no mode set: the operator never chose to publish the API docs, so they need a key too.
        and _raw_auth_mode() != "none"
    )

    if auth_mode == "api_key":
        if not is_exempt and not (is_openapi_doc_get and presented_api_key is None):
            if not api_keys_enabled:
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": (
                            "KRAKEN_AUTH_MODE=api_key requires valid non-expired keys in "
                            "KRAKEN_API_KEYS_JSON or KRAKEN_API_KEYS_FILE."
                        ),
                        "authMode": auth_mode,
                    },
                )
            key_res = verify_api_key(presented_api_key or "", method=method, path=request.url.path)
            if not key_res.authenticated:
                return JSONResponse(status_code=key_res.status_code, content={"detail": key_res.detail})
            name = api_key_actor_name(key_res.key_id)
            verified = True
            if lic is not None and lic.enforced and lic.max_seats is not None:
                try:
                    record_and_enforce_seat(name, lic)
                except LicenseEntitlementError as exc:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": str(exc), "licenseStatus": exc.code},
                    )
    elif auth_mode == "trusted_proxy":
        if not is_exempt:
            used_api_key = False
            if presented_api_key is not None and api_keys_enabled:
                key_res = verify_api_key(presented_api_key, method=method, path=request.url.path)
                if key_res.authenticated:
                    name = api_key_actor_name(key_res.key_id)
                    verified = True
                    used_api_key = True
                    if lic is not None and lic.enforced and lic.max_seats is not None:
                        try:
                            record_and_enforce_seat(name, lic)
                        except LicenseEntitlementError as exc:
                            return JSONResponse(
                                status_code=403,
                                content={"detail": str(exc), "licenseStatus": exc.code},
                            )
                elif key_res.status_code == 403 or key_res.matched_entry or key_source == "x-api-key":
                    # Never fall through to SSO when an explicit X-API-Key was supplied or when
                    # the token matched a configured (disabled/expired/under-scoped) Kraken key.
                    return JSONResponse(status_code=key_res.status_code, content={"detail": key_res.detail})
                else:
                    # Unknown Authorization: Bearer token may be an OIDC JWT forwarded by OAuth2-Proxy/Entra.
                    # Only fall through when the request genuinely originates from the trusted SSO proxy.
                    ok_proxy_probe, _, _ = _verify_trusted_proxy_origin(request)
                    has_sso_hdr = bool((request.headers.get(_sso_user_header()) or "").strip())
                    if not (ok_proxy_probe and has_sso_hdr):
                        return JSONResponse(status_code=key_res.status_code, content={"detail": key_res.detail})
            if not used_api_key:
                ok_proxy, err_status, err_msg = _verify_trusted_proxy_origin(request)
                if not ok_proxy:
                    return JSONResponse(status_code=err_status, content={"detail": err_msg})
                raw_sso = (request.headers.get(_sso_user_header()) or "").strip()
                if not raw_sso:
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Corporate SSO identity header required (KRAKEN_AUTH_MODE=trusted_proxy)."},
                    )
                try:
                    name = _validate_sso_identity(raw_sso)
                except ActorNameError as exc:
                    return JSONResponse(status_code=422, content={"detail": str(exc)})
                verified = True
                if lic is not None and lic.enforced and lic.max_seats is not None:
                    try:
                        record_and_enforce_seat(name, lic)
                    except LicenseEntitlementError as exc:
                        return JSONResponse(
                            status_code=403,
                            content={"detail": str(exc), "licenseStatus": exc.code},
                        )
    else:
        # No sign-in mode. A key list always selects api_key mode above, so no key is checked here.
        if is_exempt:
            pass
        elif auth_mode == _AUTH_MODE_INVALID:
            return JSONResponse(
                status_code=503,
                content={"detail": _AUTH_MODE_INVALID_DETAIL, "authMode": auth_mode},
            )
        elif APPLIANCE_LOCKED and not _allow_unauthenticated_lan():
            return JSONResponse(
                status_code=503,
                content={
                    "detail": (
                        "Enterprise appliance requires authentication. Configure KRAKEN_AUTH_MODE=trusted_proxy "
                        "with KRAKEN_AUTH_PROXY_SECRET, or configure "
                        "KRAKEN_AUTH_MODE=api_key with KRAKEN_API_KEYS_JSON (or set "
                        "KRAKEN_ALLOW_UNAUTHENTICATED_LAN=1 for isolated evaluations)."
                    ),
                    "authMode": auth_mode,
                },
            )
        elif not _unauthenticated_allowed():
            return JSONResponse(
                status_code=503,
                content={"detail": _AUTH_NOT_SET_UP_DETAIL, "authMode": auth_mode},
            )
        else:
            raw_name = request.headers.get(NAME_HEADER)
            if method in {"POST", "PUT", "PATCH", "DELETE"} and raw_name and raw_name.strip():
                try:
                    name = validate_actor_name(raw_name)
                except ActorNameError as exc:
                    return JSONResponse(status_code=422, content={"detail": str(exc)})

    peer = request.client.host if request.client else None
    address = client_address(
        peer=peer,
        forwarded_for=request.headers.get("x-forwarded-for"),
        connecting_ip=request.headers.get("cf-connecting-ip") or request.headers.get("true-client-ip"),
    )
    token = set_request_identity(ActorIdentity(name=name, address=address, verified=verified and bool(name)))
    try:
        return await call_next(request)
    finally:
        reset_request_identity(token)


from app.services.licensing import LicenseEntitlementError


@app.exception_handler(LicenseEntitlementError)
async def _license_entitlement_exceeded(request: Request, exc: LicenseEntitlementError) -> JSONResponse:
    return JSONResponse(
        status_code=403,
        content={"detail": str(exc), "licenseStatus": exc.code},
        headers=_cors_headers_for_origin(request.headers.get("origin")),
    )


from app.services.currency import CurrencyError


@app.exception_handler(CurrencyError)
async def _currency_problem(request: Request, exc: CurrencyError) -> JSONResponse:
    """A currency the rate table cannot convert is the user's to fix: 422 with the reason, never a 500."""
    return JSONResponse(
        status_code=422,
        content={"detail": str(exc)},
        headers=_cors_headers_for_origin(request.headers.get("origin")),
    )


from app.services.layer_terms import MissingLayerTerm
from app.services.loss_files import RegionFilterError


@app.exception_handler(MissingLayerTerm)
@app.exception_handler(RegionFilterError)
async def _region_filter_problem(request: Request, exc: ValueError) -> JSONResponse:
    """A zone/peril filter that keeps nothing, or a layer with a term missing, is the user's to fix: 422, never a 500."""
    return JSONResponse(
        status_code=422,
        content={"detail": str(exc)},
        headers=_cors_headers_for_origin(request.headers.get("origin")),
    )


def _json_safe(value: Any) -> Any:
    """The same structure with NaN and infinity written as text, which JSON can carry."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def _request_validation_problem(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422 body. It repeats the input, so a NaN or an oversized number in the
    request could not be written out and became a 500."""
    return JSONResponse(
        status_code=422,
        content={"detail": _json_safe(jsonable_encoder(exc.errors()))},
        headers=_cors_headers_for_origin(request.headers.get("origin")),
    )


@app.exception_handler(FundAssumptionsReadError)
async def _fund_assumptions_unread(_request: Request, exc: FundAssumptionsReadError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Ensure unexpected 500s still return JSON + strict CORS headers without reflecting untrusted origins."""
    from app.services.licensing import APPLIANCE_LOCKED, LicenseEntitlementError

    if isinstance(exc, LicenseEntitlementError):
        return JSONResponse(
            status_code=403,
            content={"detail": str(exc), "licenseStatus": exc.code},
            headers=_cors_headers_for_origin(request.headers.get("origin")),
        )
    logger.error(
        "Unhandled error on %s %s: %s",
        request.method,
        request.url.path,
        scrub_text(f"{type(exc).__name__}: {exc}"),
    )
    headers = _cors_headers_for_origin(request.headers.get("origin"))
    if APPLIANCE_LOCKED:
        detail = "Internal server error. Reference X-Request-ID in appliance logs."
    else:
        detail = scrub_text(f"Internal server error: {type(exc).__name__}: {exc}")
    # This answer is built outside the response middleware, so it sets the same headers itself.
    headers = {
        **headers,
        "Content-Security-Policy": _API_CSP,
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
    }
    return JSONResponse(
        status_code=500,
        content={"detail": detail},
        headers=headers,
    )


@app.middleware("http")
async def _redact_secrets_middleware(request: Request, call_next):
    """Strip stored secrets from every response body and apply S&P 500 security & correlation headers."""
    from app.services.secret_redaction import is_binary_content_type

    raw_req_id = (request.headers.get("x-request-id") or "").strip()
    req_id = (
        raw_req_id[:64]
        if (raw_req_id and all(ch.isalnum() or ch in "-_." for ch in raw_req_id))
        else uuid.uuid4().hex
    )
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    is_keepalive_stream = response.headers.get("x-accel-buffering", "").strip().lower() == "no"

    if is_keepalive_stream or is_binary_content_type(content_type):
        orig_iter = response.body_iterator
        binary_stream = is_binary_content_type(content_type)

        async def _stream_iter():
            async for chunk in orig_iter:
                raw_chunk = chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)
                if binary_stream or not raw_chunk or raw_chunk.strip() == b"":
                    yield raw_chunk
                else:
                    yield scrub_response_body(raw_chunk, content_type)

        headers = dict(response.headers)
        if not binary_stream:
            headers.pop("content-length", None)
        out = StreamingResponse(
            _stream_iter(),
            status_code=response.status_code,
            headers=headers,
            media_type=response.media_type,
            background=response.background,
        )
        _apply_security_headers(request, out, req_id)
        return out

    parts: list[bytes] = []
    async for chunk in response.body_iterator:
        parts.append(chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk))
    body = b"".join(parts)
    redacted = scrub_response_body(body, content_type)
    headers = dict(response.headers)
    headers.pop("content-length", None)
    out = Response(
        content=redacted,
        status_code=response.status_code,
        headers=headers,
        media_type=response.media_type,
        background=response.background,
    )
    _apply_security_headers(request, out, req_id)
    return out


class _DynamicEnterpriseCORSMiddleware:
    """Dynamic ASGI CORS layer that fails closed on locked appliances & authenticated modes when unset."""

    def __init__(self, app_inner: Any) -> None:
        self.app = app_inner

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        req_headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in (scope.get("headers") or [])
        }
        origin = req_headers.get("origin")
        ac_req_method = req_headers.get("access-control-request-method")

        if method == "OPTIONS" and origin and ac_req_method is not None:
            cors_hdrs = _cors_headers_for_origin(origin)
            if "Access-Control-Allow-Origin" in cors_hdrs:
                req_hdr_list = req_headers.get("access-control-request-headers", "")
                cors_hdrs["Access-Control-Allow-Methods"] = "DELETE, GET, HEAD, OPTIONS, PATCH, POST, PUT"
                cors_hdrs["Access-Control-Max-Age"] = "600"
                if req_hdr_list:
                    cors_hdrs["Access-Control-Allow-Headers"] = req_hdr_list
                status_code = 200
                body = b"OK"
            else:
                status_code = 400
                body = b"Disallowed CORS origin"
            cors_hdrs["Content-Type"] = "text/plain; charset=utf-8"
            cors_hdrs["Content-Length"] = str(len(body))
            raw_hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in cors_hdrs.items()]
            await send({"type": "http.response.start", "status": status_code, "headers": raw_hdrs})
            await send({"type": "http.response.body", "body": body})
            return

        cors_extra = _cors_headers_for_origin(origin) if origin else {}

        async def _send_with_cors(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start" and cors_extra:
                existing = list(message.get("headers") or [])
                present = {k.decode("latin-1").lower() for k, _ in existing}
                for hk, hv in cors_extra.items():
                    if hk.lower() not in present:
                        existing.append((hk.lower().encode("latin-1"), hv.encode("latin-1")))
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, _send_with_cors)


# Register dynamic CORS middleware after @app.middleware("http") hooks so CORS wraps outermost
app.add_middleware(_DynamicEnterpriseCORSMiddleware)

# Initialize persistent SQLite/Postgres store + Parquet simulation-set catalog
init_engine()
SIM_STORE = SimSetStore()
CONTRACT_STORE = ContractStore()
LINEAGE = LineageRegistry(persist=True)

if (os.environ.get("KRAKEN_OPENAPI_EXPORT_ONLY") or "").strip() == "1":
    from app.engine.sim_generator import blank_yelt

    _base_yelt = blank_yelt(num_trials=10)
    _base_yelt.sim_set_id = "sim-synth-cat-v1-100k"
    _ind_yelt = blank_yelt(num_trials=10)
    _ind_yelt.sim_set_id = "ind-synth-cat-v1-100k"
    SIM_SETS = {_base_yelt.sim_set_id: _base_yelt, _ind_yelt.sim_set_id: _ind_yelt}
    PROGRAMMES: dict[str, ProgrammeDeal] = {}
else:
    _base_yelt, _ind_yelt = SIM_STORE.ensure_seeded(num_trials=100_000)
    CONTRACT_STORE.ensure_seeded(default_sim_set_id=_base_yelt.sim_set_id)
    purge_synthetic_exposure_databases()
    SIM_SETS = {_base_yelt.sim_set_id: _base_yelt, _ind_yelt.sim_set_id: _ind_yelt}
    PROGRAMMES = {c.programme_id: contract_to_programme_deal(c) for c in CONTRACT_STORE.list_contracts()}


def _sync_memory_aliases() -> None:
    PROGRAMMES.clear()
    for c in CONTRACT_STORE.list_contracts():
        PROGRAMMES[c.programme_id] = contract_to_programme_deal(c)


def _book_snapshot() -> tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]:
    """Every saved programme, for a UNL snapshot rebuilt on the worker. No location rows."""
    deals = [contract_to_programme_deal(c) for c in CONTRACT_STORE.list_contracts()]
    return deals, {deal.programme_id: deal for deal in deals}


def _compute_bound_gross_loss_vector(
    view: ViewOfRisk, currency: str | None = None, fx_out: dict[str, str] | None = None
) -> np.ndarray:
    """Bound assumed book loss by trial. With `currency`, restated in it at the plan rate.

    `fx_out` receives the manifest entries for that restatement (rate and rate table id).
    """
    all_contracts = CONTRACT_STORE.list_contracts()
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    bound = [
        all_deals[c.programme_id]
        for c in all_contracts
        if c.status == ProgrammeStatus.BOUND and c.direction == ContractDirection.ASSUMED and c.structure != StructureType.ILW
    ]
    yelt = _active_master_yelt()
    vec = dispatch_bound_gross_loss(
        bound=bound,
        yelt=yelt,
        view=view,
        all_deals=all_deals,
        yelt_by_sim_id=_book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id) or None,
        industry_yelt=SIM_STORE.get_yelt(_ind_yelt.sim_set_id),
    )
    if currency is not None:
        # The vector comes back in the book currency. A hedge quoted in another currency
        # is compared with the book in the hedge's own currency.
        from app.services.currency import (
            FX_PLAN_PROFILE_ID,
            book_currency,
            fx_rate,
            fx_tag,
            require_known_currency,
            shown_currency,
        )

        target = require_known_currency(currency, what="currency")
        book_ccy = book_currency((p.currency for p in bound), fallback=shown_currency(yelt.currency))
        rate = fx_rate(book_ccy, target)
        if abs(rate - 1.0) > 1e-15:
            vec = np.asarray(vec, dtype=np.float64) * rate
            if fx_out is not None:
                fx_out.update({"portfolio_fx": fx_tag(book_ccy, target, rate), "fx_profile": FX_PLAN_PROFILE_ID})
    return vec


@app.get("/api/health")
def health() -> dict:
    from app.services.optimizer_dispatch import optimizer_compute_status

    non_ind_sims, ind_sims = SIM_STORE.count_visible_sim_sets()
    total_programmes = CONTRACT_STORE.count_all_contracts()
    return {
        "status": "ok",
        "engine": "roaring_lion_engine (rust-rayon)",
        "simSetsLoaded": non_ind_sims,
        "industryCatalogsLoaded": ind_sims,
        "programmesLoaded": total_programmes,
        "optimizerCompute": optimizer_compute_status(),
    }


@app.get("/api/system/deployment-status")
def system_deployment_status() -> dict:
    """Governance-safe diagnostic view of active deployment profile, worker topology, DB dialect, and license."""
    from app.db import database as db_mod
    from app.services.http_worker import (
        is_http_worker_configured,
        page_calc_uses_http_worker,
        worker_uses_shared_storage,
    )
    from app.services.licensing import APPLIANCE_LOCKED, count_active_seats, verify_license
    from app.services.calc_dispatch import page_calc_uses_modal
    from app.services.optimizer_dispatch import is_modal_configured, optimizer_compute_status
    from app.services.runtime_profile import get_runtime_profile

    prof = get_runtime_profile()
    lic = verify_license(active_profile=prof.profile, check_clock_hwm=True)
    if is_http_worker_configured():
        compute_mode = "http_worker"
        page_calc_remote = page_calc_uses_http_worker()
    elif is_modal_configured():
        compute_mode = "modal"
        page_calc_remote = page_calc_uses_modal()
    else:
        compute_mode = "in_process"
        page_calc_remote = False

    dialect = getattr(getattr(db_mod._engine, "dialect", None), "name", "unknown")
    total_programmes = CONTRACT_STORE.count_all_contracts()
    live_programmes = CONTRACT_STORE.count_customer_contracts()
    auth_ok = _is_auth_configured()
    overall = "ok" if (lic.permitted and auth_ok) else ("license_blocked" if not lic.permitted else "auth_unconfigured")
    auth_mode = _active_auth_mode()

    return {
        "status": overall,
        "profile": prof.profile,
        "authMode": auth_mode,
        "authConfigured": auth_ok,
        # True when data is being served to callers who have not signed in.
        "unauthenticatedAccess": auth_mode == "none" and auth_ok,
        "devNoAuth": auth_mode == "none" and _dev_no_auth(),
        "apiKeys": summarize_api_keys_for_status(),
        "headlessApiVersion": "v1",
        "applianceLocked": APPLIANCE_LOCKED,
        "computeMode": compute_mode,
        "pageCalcOffloaded": page_calc_remote,
        "workerSharedStorage": worker_uses_shared_storage(),
        "databaseDialect": dialect,
        "hardware": {
            "hostCpuCores": prof.cpu_cores,
            "hostMemoryGb": prof.memory_gb,
            "optimizerCompute": optimizer_compute_status(),
            "heavyConcurrency": prof.heavy_concurrency,
            "recommendedRayonThreads": prof.recommended_rayon_threads,
            "trimMemoryAfterEval": prof.trim_memory_after_eval,
            "yeltCacheMax": prof.yelt_cache_max,
            "dealAnalyticsCacheMax": prof.deal_analytics_cache_max,
            "dbPoolSize": prof.db_pool_size,
            "dbMaxOverflow": prof.db_max_overflow,
        },
        "usage": {
            "totalProgrammes": total_programmes,
            "customerProgrammes": live_programmes,
            "activeSeats": count_active_seats(),
        },
        "license": lic.to_public_dict(),
    }


# ─────────────────────────── Simulation Sets (YELT / ELT / Industry) ───────────────────────────


@app.get("/api/sim-sets", response_model=list[SimSetDetail])
def list_sim_sets(industry_only: bool | None = Query(default=None, alias="industryOnly")) -> list[SimSetDetail]:
    return SIM_STORE.list_sim_sets(industry_only=industry_only)


@app.post("/api/sim-sets/ingest/yelt", response_model=SimSetDetail)
async def ingest_yelt_upload(
    file: UploadFile = File(...),
    name: str = Form(...),
    event_catalog_id: str = Form("SYNTH_CAT_V1"),
    num_trials: int | None = Form(None),
    # Left out, the currency is read from the file. It is never stamped USD on a guess.
    currency: str | None = Form(None),
    trial_col: str = Form("trial_id"),
    event_col: str = Form("event_id"),
    loss_col: str = Form("loss_amount"),
    day_col: str | None = Form(None),
    region_peril_col: str | None = Form(None),
    default_region_peril: str = Form(""),
    is_industry_catalog: bool = Form(False),
    region: str | None = Form(None),
    peril: str | None = Form(None),
    vendor: str | None = Form(None),
    loss_unit: str | None = Form(None),
    event_rate_file: UploadFile | None = File(None),
) -> SimSetDetail:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file upload")
    if event_rate_file is not None:
        rate_raw = await event_rate_file.read()
        if rate_raw:
            from app.services.event_rates import store_event_rate_table
            try:
                store_event_rate_table(
                    catalog_id=event_catalog_id,
                    raw_bytes=rate_raw,
                    filename=event_rate_file.filename or "event_rates.csv",
                    vendor=vendor,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    if len(raw) > 200_000_000:
        raise HTTPException(status_code=413, detail="Upload exceeds 200 MB limit")
    if num_trials is not None and not 1 <= num_trials <= 1_000_000:
        raise HTTPException(status_code=422, detail="numTrials must be between 1 and 1,000,000")
    def _ingest_yelt() -> SimSetDetail:
        return SIM_STORE.ingest_yelt_bytes(
            raw_bytes=raw,
            filename=file.filename or "upload.csv",
            name=name,
            event_catalog_id=event_catalog_id,
            num_trials=num_trials,
            currency=currency,
            trial_col=trial_col,
            event_col=event_col,
            loss_col=loss_col,
            day_col=day_col,
            region_peril_col=region_peril_col,
            default_region_peril=default_region_peril,
            is_industry_catalog=is_industry_catalog,
            lineage=LINEAGE,
            region=region,
            peril=peril,
            vendor=vendor,
            loss_unit=loss_unit,
        )

    try:
        detail = await asyncio.to_thread(run_exclusive, _ingest_yelt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    SIM_SETS[detail.sim_set_id] = SIM_STORE.get_yelt(detail.sim_set_id)
    from app.services.calc_cache import mark_results_stale

    mark_results_stale()
    return detail


@app.post("/api/sim-sets/event-rates")
async def upload_event_rate_table(
    file: UploadFile = File(...),
    event_catalog_id: str = Form(...),
    vendor: str | None = Form(None),
) -> dict:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty event-rate table")
    from app.services.event_rates import store_event_rate_table
    try:
        rates = store_event_rate_table(
            catalog_id=event_catalog_id,
            raw_bytes=raw,
            filename=file.filename or "event_rates.csv",
            vendor=vendor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"catalogId": event_catalog_id, "eventCount": len(rates)}


@app.post("/api/sim-sets/ingest/file", response_model=SimSetDetail)
async def ingest_loss_file(
    file: UploadFile = File(...),
    name: str = Form(...),
    event_catalog_id: str = Form("SYNTH_CAT_V1"),
    num_trials: int | None = Form(None),
    # Left out, the currency is read from the file. It is never stamped USD on a guess.
    currency: str | None = Form(None),
    trial_col: str = Form(""),
    event_col: str = Form(""),
    loss_col: str = Form(""),
    day_col: str | None = Form(None),
    region_peril_col: str | None = Form(None),
    default_region_peril: str = Form(""),
    is_industry_catalog: bool = Form(False),
    region: str | None = Form(None),
    peril: str | None = Form(None),
    vendor: str | None = Form(None),
    loss_unit: str | None = Form(None),
    assign_non_seasonal_days: bool = Form(False),
    event_rate_file: UploadFile | None = File(None),
) -> SimSetDetail:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file upload")
    if event_rate_file is not None:
        rate_raw = await event_rate_file.read()
        if rate_raw:
            from app.services.event_rates import store_event_rate_table
            try:
                store_event_rate_table(
                    catalog_id=event_catalog_id,
                    raw_bytes=rate_raw,
                    filename=event_rate_file.filename or "event_rates.csv",
                    vendor=vendor,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    from app.models.intake import IntakeFileKind
    from app.services.intake_parsers import classify_modelling_header
    from app.services.loss_catalogue import maybe_decompress_gzip

    if len(raw) > 250_000_000:
        raise HTTPException(status_code=413, detail="Upload exceeds 250 MB compressed limit")
    try:
        decomp_raw, decomp_filename = maybe_decompress_gzip(raw, file.filename or "upload.csv")
        fast_kind, fast_cols = classify_modelling_header(decomp_raw, decomp_filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if fast_kind == IntakeFileKind.ELT:
        def _ingest_elt_fast() -> SimSetDetail:
            return SIM_STORE.ingest_elt_bytes(
                raw_bytes=decomp_raw,
                filename=decomp_filename,
                name=name,
                event_catalog_id=event_catalog_id,
                currency=currency,
                lineage=LINEAGE,
                loss_unit=loss_unit or fast_cols.get("loss_unit"),
                region=region,
                peril=peril,
                vendor=vendor,
                is_industry_catalog=is_industry_catalog,
                event_col=event_col or fast_cols.get("event_col") or "",
                loss_col=loss_col or fast_cols.get("loss_col") or "",
                sd_indep_col=fast_cols.get("sd_indep_col"),
                sd_corr_col=fast_cols.get("sd_corr_col"),
                max_loss_col=fast_cols.get("max_loss_col"),
                day_col=day_col or fast_cols.get("day_col"),
                region_peril_col=region_peril_col or fast_cols.get("region_peril_col"),
                allow_non_seasonal_days=bool(assign_non_seasonal_days),
            )

        try:
            detail = await asyncio.to_thread(run_exclusive, _ingest_elt_fast)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        SIM_SETS[detail.sim_set_id] = SIM_STORE.get_yelt(detail.sim_set_id)
        from app.services.calc_cache import mark_results_stale
        mark_results_stale()
        return detail

    if fast_kind != IntakeFileKind.YELT:
        raise HTTPException(
            status_code=422,
            detail="Upload a CSV, gzip CSV (.csv.gz), or Parquet ELT, PLT, or YELT/YLT. A failed modelling file is not treated as claims.",
        )

    def _ingest_yelt() -> SimSetDetail:
        return SIM_STORE.ingest_yelt_bytes(
            raw_bytes=decomp_raw,
            filename=decomp_filename,
            name=name,
            event_catalog_id=event_catalog_id,
            num_trials=num_trials if num_trials not in (None, 0) else None,
            currency=currency,
            trial_col=trial_col or fast_cols.get("trial_col") or "trial_id",
            event_col=event_col or fast_cols.get("event_col") or "event_id",
            loss_col=loss_col or fast_cols.get("loss_col") or "loss_amount",
            day_col=day_col or fast_cols.get("day_col"),
            region_peril_col=region_peril_col or fast_cols.get("region_peril_col"),
            default_region_peril=default_region_peril,
            is_industry_catalog=is_industry_catalog,
            lineage=LINEAGE,
            region=region,
            peril=peril,
            vendor=vendor,
            loss_unit=loss_unit or fast_cols.get("loss_unit"),
            allow_non_seasonal_days=bool(assign_non_seasonal_days),
        )

    try:
        detail = await asyncio.to_thread(run_exclusive, _ingest_yelt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    SIM_SETS[detail.sim_set_id] = SIM_STORE.get_yelt(detail.sim_set_id)
    from app.services.calc_cache import mark_results_stale
    mark_results_stale()
    return detail


@app.post("/api/sim-sets/ingest/elt", response_model=SimSetDetail)
def ingest_elt(req: EltIngestRequest) -> SimSetDetail:
    if not req.rows:
        raise HTTPException(status_code=422, detail="ELT must contain at least one event row")
    try:
        # One heavy upload at a time, as on the file routes.
        detail = run_exclusive(SIM_STORE.ingest_elt, req, LINEAGE)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    SIM_SETS[detail.sim_set_id] = SIM_STORE.get_yelt(detail.sim_set_id)
    from app.services.calc_cache import mark_results_stale

    mark_results_stale()
    return detail


# ─────────────────────────── Contract Management System (CMS) ───────────────────────────


@app.get("/api/contracts", response_model=list[ContractFull])
def list_contracts(
    status: ProgrammeStatus | None = None,
    direction: ContractDirection | None = None,
    underwriter: str | None = None,
    office: str | None = None,
    renewal_period: str | None = Query(default=None, alias="renewalPeriod"),
    search: str | None = None,
) -> list[ContractFull]:
    return CONTRACT_STORE.list_contracts(
        status=status,
        direction=direction,
        underwriter=underwriter,
        office=office,
        renewal_period=renewal_period,
        search=search,
    )


@app.post("/api/contracts", response_model=ContractFull)
def create_contract(payload: ContractCreate) -> ContractFull:
    if (payload.sim_set_id or "").strip():
        try:
            SIM_STORE.get_yelt(payload.sim_set_id)
        except KeyError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown simSetId: {payload.sim_set_id}") from exc
    try:
        full = CONTRACT_STORE.create_contract(payload, LINEAGE)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _sync_memory_aliases()
    return full


@app.put("/api/contracts/{programme_id}", response_model=ContractFull)
def update_contract(programme_id: str, patch: ContractUpdate) -> ContractFull:
    if patch.sim_set_id is not None:
        try:
            SIM_STORE.get_yelt(patch.sim_set_id)
        except KeyError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown simSetId: {patch.sim_set_id}") from exc
    try:
        full = CONTRACT_STORE.update_contract(programme_id, patch, require_version=True)
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not full:
        raise HTTPException(status_code=404, detail="Contract not found")
    # A bind freezes the model recipe inside its own transaction. Saving a bound
    # deal, including a save that repeats status BOUND, must not lock it again.
    _sync_memory_aliases()
    return full


@app.delete("/api/contracts/{programme_id}")
def delete_contract(
    programme_id: str,
    purge_completely: bool = Query(default=False, alias="purgeCompletely"),
    force_bound: bool = Query(default=False, alias="forceBound"),
) -> dict:
    try:
        retired = CONTRACT_STORE.delete_contract(
            programme_id,
            purge_completely=purge_completely,
            force_bound=force_bound,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if retired is None:
        raise HTTPException(status_code=404, detail="Contract not found")
    _sync_memory_aliases()
    return {
        "deleted": True,
        "programmeId": programme_id,
        "purgedCompletely": purge_completely,
        "retiredIdentifiers": retired,
    }


def _layers_with_loss_ratio(c: ContractFull, *, include_all_links: bool = False) -> list[ContractLayer]:
    layers = contract_layers(c, all_contracts=CONTRACT_STORE.list_contracts() if include_all_links else None)
    if not layers:
        return layers
    try:
        dag_eval, _, _ = _evaluate_contract(c, LineageRegistry(persist=False), views=[ViewOfRisk.ADJUSTED])
        enrich_layers_with_loss_ratio(layers, dag_eval.views.get("ADJUSTED", []), c.programme_id)
    except FundAssumptionsReadError:
        raise
    except Exception:
        # Leave modelled fields None if the graph cannot be evaluated yet (e.g. missing loss source).
        pass
    return layers


@app.get("/api/contracts/{programme_id}/layers", response_model=list[ContractLayer])
def get_contract_layers(programme_id: str) -> list[ContractLayer]:
    c = CONTRACT_STORE.get_contract(programme_id)
    if not c:
        raise HTTPException(status_code=404, detail="Contract not found")
    return _layers_with_loss_ratio(c, include_all_links=True)


@app.put("/api/contracts/{programme_id}/layers", response_model=list[ContractLayer])
def update_contract_layers(programme_id: str, payload: ContractLayersUpdateRequest) -> list[ContractLayer]:
    try:
        c = CONTRACT_STORE.update_layers(
            programme_id,
            payload.layers,
            expected_version=payload.expected_version,
            require_version=True,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from exc
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not c:
        raise HTTPException(status_code=404, detail="Contract not found")
    from app.engine.experience_blend import refresh_saved_peril_el_snapshots

    refresh_saved_peril_el_snapshots(
        c,
        SIM_STORE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    _sync_memory_aliases()
    return _layers_with_loss_ratio(c)


@app.post("/api/contracts/{programme_id}/layers", response_model=list[ContractLayer])
def add_contract_layer(
    programme_id: str,
    spec: ContractLayerSpec,
    expected_version: int | None = Query(default=None, alias="expectedVersion"),
) -> list[ContractLayer]:
    try:
        c = CONTRACT_STORE.add_layer(
            programme_id,
            spec,
            expected_version=expected_version,
            require_version=True,
        )
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not c:
        raise HTTPException(status_code=404, detail="Contract not found")
    from app.engine.experience_blend import refresh_saved_peril_el_snapshots

    refresh_saved_peril_el_snapshots(
        c,
        SIM_STORE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    _sync_memory_aliases()
    return _layers_with_loss_ratio(c)


@app.delete("/api/contracts/{programme_id}/layers/{node_id}", response_model=list[ContractLayer])
def remove_contract_layer(
    programme_id: str,
    node_id: str,
    expected_version: int | None = Query(default=None, alias="expectedVersion"),
) -> list[ContractLayer]:
    try:
        c = CONTRACT_STORE.remove_layer(
            programme_id,
            node_id,
            expected_version=expected_version,
            require_version=True,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc).strip("'\"")) from exc
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not c:
        raise HTTPException(status_code=404, detail="Contract not found")
    from app.engine.experience_blend import refresh_saved_peril_el_snapshots

    refresh_saved_peril_el_snapshots(
        c,
        SIM_STORE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    _sync_memory_aliases()
    return _layers_with_loss_ratio(c)


@app.get("/api/programmes", response_model=list[ProgrammeDeal])
def list_programmes() -> list[ProgrammeDeal]:
    return [contract_to_programme_deal(c) for c in CONTRACT_STORE.list_contracts()]


@app.get("/api/programmes/{programme_id}", response_model=ProgrammeDeal)
def get_programme(programme_id: str) -> ProgrammeDeal:
    c = CONTRACT_STORE.get_contract(programme_id)
    if not c:
        raise HTTPException(status_code=404, detail="Programme not found")
    return contract_to_programme_deal(c)


@app.put("/api/programmes/{programme_id}/uplifts", response_model=ProgrammeDeal)
def update_programme_uplifts(
    programme_id: str,
    rules: list[UpliftRule],
    expected_version: int | None = Query(default=None, alias="expectedVersion"),
) -> ProgrammeDeal:
    try:
        c = CONTRACT_STORE.update_uplifts(
            programme_id,
            rules,
            expected_version=expected_version,
            require_version=True,
        )
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not c:
        raise HTTPException(status_code=404, detail="Programme not found")
    from app.engine.experience_blend import refresh_saved_peril_el_snapshots

    refresh_saved_peril_el_snapshots(
        c,
        SIM_STORE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    _sync_memory_aliases()
    return contract_to_programme_deal(c)


@app.post("/api/programmes/{programme_id}/evaluate", response_model=DagEvalResponse)
def evaluate_programme(
    programme_id: str,
    sim_set_id: str | None = Query(default=None, alias="simSetId"),
    vendor: str | None = Query(default=None, alias="vendor"),
    payload: dict[str, Any] | None = Body(default=None),
) -> DagEvalResponse:
    with heavy_eval():
        c = CONTRACT_STORE.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        c_eval = c
        if isinstance(payload, dict) and isinstance(payload.get("graph"), dict):
            try:
                draft_graph = GraphSpec.model_validate(payload["graph"])
                validate_layer_brokerage(draft_graph, previous=c.graph)
                c_eval = c.model_copy(update={"graph": draft_graph})
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Invalid draft graph: {exc}") from exc
        req_sid = sim_set_id.strip() if (sim_set_id and sim_set_id.strip()) else None
        req_vendor = vendor.strip().upper() if (vendor and vendor.strip()) else None
        try:
            resp, _, _ = _evaluate_contract(
                c_eval,
                LINEAGE,
                requested_vendor=req_vendor,
                requested_sim_set_id=req_sid,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return resp


def _custom_yelts_for_deals(deals: list[ProgrammeDeal], base_sim_id: str) -> dict[str, YeltTable]:
    """Load any deal-specific Simulation Sets (e.g. per-programme reshaped YELTs) distinct from base_sim_id."""
    out: dict[str, YeltTable] = {}
    for d in deals:
        sid = d.sim_set_id
        if sid and sid != base_sim_id and sid not in out:
            try:
                out[sid] = SIM_STORE.get_yelt(sid)
            except KeyError:
                pass
    return out


def _active_master_yelt() -> YeltTable:
    return active_master_yelt(SIM_STORE, _base_yelt.sim_set_id)


def _book_yelts_for_deals(deals: list[ProgrammeDeal], master_sim_id: str) -> dict[str, YeltTable]:
    """Master-aligned book view of each programme's own loss table, keyed by active sim_set_id."""
    return book_yelts_for_deals(
        SIM_STORE, deals, master_sim_id=master_sim_id, base_sim_id=_base_yelt.sim_set_id
    )


@app.get("/api/programmes/{programme_id}/deal-analytics", response_model=DealAnalyticsResponse)
def get_deal_analytics(programme_id: str) -> DealAnalyticsResponse:
    """Programme EP and marginal impact. Aggregates and existing trials only."""
    with heavy_eval():
        c = CONTRACT_STORE.get_contract(programme_id)
        if not c:
            raise HTTPException(status_code=404, detail="Programme not found")
        all_contracts = CONTRACT_STORE.list_contracts()
        all_deals = {row.programme_id: contract_to_programme_deal(row) for row in all_contracts}
        yelt = _active_master_yelt()
        ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
        custom_yelts = _custom_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
        book_yelts = _book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
        try:
            result = dispatch_deal_analytics(
                subject=all_deals[programme_id],
                book=list(all_deals.values()),
                yelt=yelt,
                industry_yelt=ind_yelt,
                all_programmes=all_deals,
                portfolio_unl_resolver=_make_portfolio_unl_resolver(exclude_programme_id=programme_id),
                unl_snapshot_loader=_book_snapshot,
                unl_yelt=yelt,
                exclude_programme_id=programme_id,
                yelt_by_sim_id=custom_yelts or None,
                book_yelt_by_sim_id=book_yelts or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        layer_types = {
            NodeType.OCC_XL,
            NodeType.AGG_XL,
            NodeType.QUOTA_SHARE,
            NodeType.AGG_QUOTA_SHARE,
            NodeType.SURPLUS_SHARE,
            NodeType.ILW_OPTION,
            NodeType.CASCADING_TOWER,
        }
        subj_deal = all_deals.get(programme_id)
        eff_flag_sid = (subj_deal.sim_set_id if subj_deal is not None else None) or c.sim_set_id or ""
        layer_ids = [node.node_id for node in c.graph.nodes if node.node_type in layer_types]
        result.no_loss_data = bool(layer_ids) and all(
            layer_no_loss_data(
                c.graph,
                node_id,
                sim_set_id=eff_flag_sid,
                programme_id=c.programme_id,
                contracts=all_contracts,
            )
            for node_id in layer_ids
        )
        return result


@app.post("/api/optimizer/tail-view", response_model=TailBasisView)
def post_optimizer_tail_view(req: TailViewRequest) -> TailBasisView:
    """Read a solved share vector on the occurrence and aggregate tails. Does not re-solve."""
    try:
        view = ViewOfRisk(req.view)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="view must be ADJUSTED or UNADJUSTED") from exc
    all_contracts = CONTRACT_STORE.list_contracts()
    all_deals = {row.programme_id: contract_to_programme_deal(row) for row in all_contracts}
    shares = {(layer.programme_id, layer.layer_id): layer.share for layer in req.layers}
    yelt = _active_master_yelt()
    ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    custom_yelts = _book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
    try:
        return dispatch_tail_basis(
            programmes=all_deals,
            yelt=yelt,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_make_portfolio_unl_resolver(),
            shares=shares,
            include_in_force_hedges=req.include_in_force_hedges,
            view=view,
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=yelt,
            yelt_by_sim_id=custom_yelts or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _make_portfolio_unl_resolver(*, exclude_programme_id: str | None = None):
    def _plan_loader(plan_id: str):
        deals, status, _name = load_planned_candidates(
            plan_id,
            CONTRACT_STORE.list_contracts(),
            _base_yelt.sim_set_id,
            _ind_yelt.sim_set_id,
        )
        if exclude_programme_id:
            deals = [d for d in deals if d.programme_id != exclude_programme_id]
        return deals, status

    return make_snapshot_resolver(
        load_current=CONTRACT_STORE.list_contracts,
        load_yelt=_active_master_yelt,
        load_industry_yelt=lambda: SIM_STORE.get_yelt(_ind_yelt.sim_set_id),
        plan_loader=_plan_loader,
        load_yelt_by_sim_id=lambda deals: _book_yelts_for_deals(
            [d if hasattr(d, "sim_set_id") else d for d in deals],
            _active_master_yelt().sim_set_id,
        ),
    )


def _evaluate_contract(
    c: ContractFull,
    lineage: LineageRegistry,
    views: list[ViewOfRisk] | None = None,
    *,
    event_node_ids: list[str] | None = None,
    requested_vendor: str | None = None,
    requested_sim_set_id: str | None = None,
):
    prog = contract_to_programme_deal(
        c,
        requested_vendor=requested_vendor,
        requested_sim_set_id=requested_sim_set_id,
        sim_store=SIM_STORE,
    )
    from app.engine.sim_generator import blank_yelt

    if (prog.sim_set_id or "").strip():
        try:
            yelt = SIM_STORE.get_yelt(prog.sim_set_id)
        except KeyError as exc:
            raise HTTPException(status_code=422, detail=f"Unknown simSetId: {prog.sim_set_id}") from exc
    else:
        yelt = blank_yelt(num_trials=_base_yelt.num_trials)
    ind_sim_id = _ind_yelt.sim_set_id
    for node in prog.graph.nodes:
        if node.node_type.value == "INDUSTRY_INDEX_SOURCE":
            custom_id = str(node.params.get("simSetId") or "").strip()
            if custom_id:
                ind_sim_id = custom_id
                break
    try:
        ind_yelt = SIM_STORE.get_yelt(ind_sim_id)
    except KeyError:
        ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    links = resolve_pricing_links(prog.graph, c, CONTRACT_STORE.get_contract)
    unl_resolver = _make_portfolio_unl_resolver(exclude_programme_id=c.programme_id)
    try:
        resp, vecs = dispatch_programme_dag(
            prog,
            yelt,
            lineage,
            views=views,
            industry_yelt=ind_yelt,
            pricing_links=links,
            portfolio_unl_resolver=unl_resolver,
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=_active_master_yelt(),
            exclude_programme_id=c.programme_id,
            return_vectors=event_node_ids is not None,
            event_node_ids=event_node_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    from app.services.model_views import graph_model_vendors, native_id_for_vendor, override_node_ids
    from app.services.vendor_yelts import has_explicit_loss_source

    overrides = [] if (requested_vendor or has_explicit_loss_source(prog.graph)) else graph_model_vendors(prog.graph)
    raw_active = prog.active_model_view or c.active_model_view
    active = (raw_active.value if hasattr(raw_active, "value") else str(raw_active or "")) or ""
    extra = [vendor for vendor in overrides if vendor != active]
    if extra:
        for vendor in extra:
            native = native_id_for_vendor(c.model_views, vendor)
            if not native:
                continue
            try:
                vendor_yelt = SIM_STORE.get_yelt(native)
            except KeyError:
                continue
            vendor_prog = prog.model_copy(update={"sim_set_id": native})
            try:
                vendor_resp, vendor_vecs = dispatch_programme_dag(
                    vendor_prog,
                    vendor_yelt,
                    lineage,
                    views=views,
                    industry_yelt=ind_yelt,
                    pricing_links=links,
                    portfolio_unl_resolver=unl_resolver,
                    unl_snapshot_loader=_book_snapshot,
                    unl_yelt=_active_master_yelt(),
                    exclude_programme_id=c.programme_id,
                    return_vectors=event_node_ids is not None,
                    event_node_ids=event_node_ids,
                )
            except ValueError:
                continue
            override_ids = override_node_ids(prog.graph, vendor)
            for view_key, metrics in vendor_resp.views.items():
                by_id = {item.node_id: item for item in metrics}
                merged = []
                for item in resp.views.get(view_key, []):
                    merged.append(by_id[item.node_id] if item.node_id in override_ids and item.node_id in by_id else item)
                resp.views[view_key] = merged
            if vecs and vendor_vecs:
                for view_key, ev_map in vendor_vecs.get("events", {}).items():
                    dest = vecs.get("events", {}).get(view_key)
                    if dest is None:
                        continue
                    for node_id in override_ids:
                        if node_id in ev_map:
                            dest[node_id] = ev_map[node_id]
    return resp, vecs, yelt


def _node_yelt(
    programme_id: str,
    node_id: str,
    view: ViewOfRisk,
    *,
    sim_set_id: str = "",
    name: str = "",
    for_save: bool = False,
):
    c = CONTRACT_STORE.get_contract(programme_id)
    if not c:
        raise HTTPException(status_code=404, detail="Programme not found")
    node = next((n for n in c.graph.nodes if n.node_id == node_id), None)
    if node is None:
        raise HTTPException(status_code=404, detail="Node not found on the saved graph; save the graph first")
    _, vecs, yelt = _evaluate_contract(
        c,
        LineageRegistry(persist=False),
        views=[view],
        event_node_ids=[node_id],
    )
    yelt = event_table(vecs["events"][view.value], yelt)
    # A saved table is priced again by other deals. When its currency was only guessed, it is
    # saved as not stated, so the guess and its warning go with it.
    guessed = for_save and node_currency_is_guess(c.graph, node_id, yelt)
    table = node_yelt_table(
        yelt,
        vecs["events"][view.value][node_id],
        sim_set_id=sim_set_id or f"node-{node_id}",
        name=name or f"{c.cedent_name} — {node.label}",
        lineage_key={"graph": c.graph.content_hash, "node": node_id, "view": view.value, "sim_set": yelt.content_hash},
        currency=CURRENCY_NOT_STATED if guessed else c.currency,
    )
    return c, node, getattr(yelt, "base", None) or yelt, table


def _yelt_view(params: dict, override: ViewOfRisk | None) -> ViewOfRisk:
    if override is not None:
        return override
    try:
        return ViewOfRisk(str(params.get("view", ViewOfRisk.ADJUSTED.value)))
    except ValueError:
        return ViewOfRisk.ADJUSTED


@app.get("/api/programmes/{programme_id}/nodes/{node_id}/yelt")
def node_yelt_summary(programme_id: str, node_id: str, view: ViewOfRisk | None = None) -> dict:
    c = CONTRACT_STORE.get_contract(programme_id)
    node = next((n for n in c.graph.nodes if n.node_id == node_id), None) if c else None
    v = _yelt_view(node.params if node else {}, view)
    c, node, _, table = _node_yelt(programme_id, node_id, v)
    feeds = [e.source for e in c.graph.edges if e.target == node_id]
    labels = {n.node_id: n.label for n in c.graph.nodes}
    return {
        "programmeId": programme_id,
        "nodeId": node_id,
        "nodeLabel": node.label,
        "view": v.value,
        "inputs": [{"nodeId": f, "label": labels.get(f, f)} for f in feeds],
        "graphVersion": c.graph.version,
        **yelt_summary(table),
    }


@app.get("/api/programmes/{programme_id}/nodes/{node_id}/yelt/export")
def node_yelt_export(
    programme_id: str,
    node_id: str,
    view: ViewOfRisk | None = None,
    fmt: str = Query(default="csv", alias="format", pattern="^(csv|parquet)$"),
) -> Response:
    c = CONTRACT_STORE.get_contract(programme_id)
    node = next((n for n in c.graph.nodes if n.node_id == node_id), None) if c else None
    v = _yelt_view(node.params if node else {}, view)
    c, node, _, table = _node_yelt(programme_id, node_id, v)
    stem = re.sub(r"[^A-Za-z0-9]+", "_", f"{c.profile.unique_code or c.programme_id}_{node.label}_{v.value}").strip("_")
    return Response(
        content=yelt_export_bytes(table, fmt),
        media_type="application/vnd.apache.parquet" if fmt == "parquet" else "text/csv",
        headers={"Content-Disposition": f'attachment; filename="{stem if "YELT" in stem else stem + "_YELT"}.{fmt}"'},
    )


@app.post("/api/programmes/{programme_id}/nodes/{node_id}/yelt/save", response_model=SimSetDetail)
def node_yelt_save(programme_id: str, node_id: str, req: YeltFromNodeRequest) -> SimSetDetail:
    c = CONTRACT_STORE.get_contract(programme_id)
    node = next((n for n in c.graph.nodes if n.node_id == node_id), None) if c else None
    v = _yelt_view(node.params if node else {}, req.view)
    sim_id = f"sim-node-{uuid.uuid4().hex[:10]}"
    c, node, yelt, table = _node_yelt(programme_id, node_id, v, sim_set_id=sim_id, name=(req.name or "").strip(), for_save=True)
    if not len(table.losses):
        raise HTTPException(status_code=422, detail="This node produces no losses, so there is no YELT to save")
    detail = SIM_STORE.register_derived(
        table,
        LINEAGE,
        breadcrumb=[
            BreadcrumbStep(entity_type="SIM_SET", entity_id=yelt.sim_set_id, label=yelt.name, content_hash=yelt.content_hash),
            BreadcrumbStep(entity_type="PROGRAMME", entity_id=c.programme_id, label=f"{c.cedent_name} — {c.programme_name}"),
            BreadcrumbStep(
                entity_type="DAG_GRAPH",
                entity_id=c.graph.graph_id,
                label=f"{c.graph.name} · {node.label}",
                version=f"v{c.graph.version}",
                content_hash=c.graph.content_hash,
            ),
        ],
        parameters={"programme_id": programme_id, "node_id": node_id, "view": v.value},
    )
    if table.currency == CURRENCY_NOT_STATED:
        detail.warnings.append(
            f"The loss table '{yelt.name}' does not state its currency, so this copy does not either. It is "
            "read as the currency of each programme that uses it, with no conversion."
        )
    SIM_SETS[detail.sim_set_id] = table
    return detail


@app.put("/api/programmes/{programme_id}/graph", response_model=ProgrammeDeal)
def update_programme_graph(
    programme_id: str,
    graph: GraphSpec,
    expected_version: int | None = Query(default=None, alias="expectedVersion"),
) -> ProgrammeDeal:
    try:
        validate_dag_acyclic(graph)
        c = CONTRACT_STORE.update_graph(
            programme_id,
            graph,
            expected_version=expected_version,
            require_version=True,
        )
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not c:
        raise HTTPException(status_code=404, detail="Programme not found")
    from app.engine.experience_blend import refresh_saved_peril_el_snapshots

    refresh_saved_peril_el_snapshots(
        c,
        SIM_STORE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    _sync_memory_aliases()
    return contract_to_programme_deal(c)


@app.get("/api/programmes/{programme_id}/bind-preview", response_model=list[BindLayerPreview])
def bind_programme_preview(programme_id: str) -> list[BindLayerPreview]:
    rows = CONTRACT_STORE.bind_preview(programme_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Programme not found")
    return [BindLayerPreview(**row) for row in rows]


@app.post("/api/programmes/{programme_id}/bind")
def bind_programme_snapshot(programme_id: str, payload: BindLayersRequest) -> dict:
    try:
        res = CONTRACT_STORE.bind_deal(
            programme_id,
            LINEAGE,
            layer_ids=payload.layer_ids,
            actor_name=payload.actor_name,
            expected_version=payload.expected_version,
            require_version=True,
        )
    except StaleContractVersion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Bind failed and was rolled back: {exc}") from exc
    if not res:
        raise HTTPException(status_code=404, detail="Programme not found")
    full, manifest_id = res
    _sync_memory_aliases()
    return {"contract": full.model_dump(by_alias=True), "bindManifestId": manifest_id}


@app.get("/api/programmes/{programme_id}/related", response_model=list[RelatedProgramme])
def related_programmes(programme_id: str) -> list[RelatedProgramme]:
    """Renewal-chain neighbours of the open programme. Does not list the whole book."""
    rows = CONTRACT_STORE.related_programmes(programme_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Programme not found")
    return rows


@app.get("/api/pricing-bindings", response_model=list[PricingBinding])
def pricing_bindings() -> list[PricingBinding]:
    """CMS layers that already have a connected pricing output, on any programme."""
    return CONTRACT_STORE.bound_pricing_slots()


@app.get("/api/graph-templates", response_model=list[GraphTemplate])
def list_graph_templates(programme_id: str | None = Query(default=None, alias="programmeId")) -> list[GraphTemplate]:
    """Blank-canvas node types, plus one CMS suggestion per contracted layer.

    Each CMS layer suggestion includes exactly one Pricing Output for that layer.
    """
    contract = CONTRACT_STORE.get_contract(programme_id) if programme_id else None
    prior = CONTRACT_STORE.get_contract(contract.prior_contract_id) if contract and contract.prior_contract_id else None
    bound = {(slot.contract_id, slot.layer_node_id) for slot in CONTRACT_STORE.bound_pricing_slots()}
    return build_graph_templates(contract, prior, bound)


# ─────────────────────────── Background Industry ILW Engine ───────────────────────────


@app.post("/api/ilw/price", response_model=IlwPriceResponse)
def price_ilw(req: IlwPriceRequest) -> IlwPriceResponse:
    try:
        ind_yelt = SIM_STORE.get_yelt(req.industry_sim_set_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    portfolio_fx: dict[str, str] = {}
    try:
        gross_vec = _compute_bound_gross_loss_vector(req.portfolio_view, req.currency, portfolio_fx)
        return price_ilw_with_portfolio_hedge(
            req=req,
            ind_yelt=ind_yelt,
            portfolio_gross_loss_by_trial=gross_vec,
            lineage=LINEAGE,
            portfolio_fx=portfolio_fx,
        )
    except ValueError as exc:
        # A region-peril the industry table does not have, tables with different numbers of
        # years, or a book that cannot be priced. A bad request, not a server fault.
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/ilw/promote", response_model=ContractFull)
def promote_ilw_to_cms(req: IlwPriceRequest) -> ContractFull:
    try:
        full = CONTRACT_STORE.promote_ilw(req, LINEAGE)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _sync_memory_aliases()
    return full


# ─────────────────────────── Portfolio & One-Click Sliced Rollup ───────────────────────────


@app.get("/api/portfolio/rollup", response_model=PortfolioRollupResponse)
def get_portfolio_rollup(
    view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
    total_capital: float = Query(default=160.0, alias="totalCapital", gt=0),
    include_hedges: bool = Query(default=True, alias="includeHedges"),
) -> PortfolioRollupResponse:
    all_contracts = CONTRACT_STORE.list_contracts()
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    bound = [all_deals[c.programme_id] for c in all_contracts if c.status == ProgrammeStatus.BOUND]
    yelt = _active_master_yelt()
    ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    custom_yelts = _book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
    from app.services.calc_cache import calculation

    try:
        with calculation("Portfolio rollup"):
            return dispatch_portfolio_rollup(
            portfolio_id="fund-main-j27",
            portfolio_name="RoaringLion Collateralized Cat Fund — J27",
            programmes=bound,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=LINEAGE,
            all_programmes=all_deals,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_make_portfolio_unl_resolver(),
            include_hedges=include_hedges,
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=yelt,
            yelt_by_sim_id=custom_yelts or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/portfolio/comparison", response_model=PortfolioHedgeComparisonResponse)
def get_portfolio_comparison(
    view: ViewOfRisk = Query(default=ViewOfRisk.ADJUSTED),
    total_capital: float = Query(default=160.0, alias="totalCapital", gt=0),
) -> PortfolioHedgeComparisonResponse:
    all_contracts = CONTRACT_STORE.list_contracts()
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    bound = [all_deals[c.programme_id] for c in all_contracts if c.status == ProgrammeStatus.BOUND]
    yelt = _active_master_yelt()
    ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    custom_yelts = _book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
    from app.services.calc_cache import calculation, content_hash_of, deal_stamp, result_key, serve_cached, yelt_stamp
    from app.services.fund_assumptions import rollup_rate_kwargs

    key = result_key(
        "portfolio_hedge_comparison",
        {
            "view": view.value,
            "total_capital": total_capital,
            "bound": deal_stamp(bound),
            "book": deal_stamp(all_deals.values()),
            "yelt": content_hash_of(yelt),
            "industry": content_hash_of(ind_yelt),
            "extra_yelts": yelt_stamp(custom_yelts),
            "rates": rollup_rate_kwargs(),
        },
    )

    def compute() -> PortfolioHedgeComparisonResponse:
        with calculation("Opened Portfolio Returns"):
            return dispatch_portfolio_hedge_comparison(
            portfolio_id="fund-main-j27",
            portfolio_name="RoaringLion Collateralized Cat Fund — J27",
            programmes=bound,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=LINEAGE,
            all_programmes=all_deals,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_make_portfolio_unl_resolver(),
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=yelt,
            yelt_by_sim_id=custom_yelts or None,
        )

    try:
        return serve_cached(key, compute)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/portfolio/snapshot-info")
def get_portfolio_snapshot_info(
    as_of_date: str | None = Query(default=None, alias="asOfDate"),
    planned_portfolio_id: str | None = Query(default=None, alias="plannedPortfolioId"),
    exclude_contract_id: str | None = Query(default=None, alias="excludeContractId"),
) -> dict:
    all_contracts = CONTRACT_STORE.list_contracts()
    by_id = {c.programme_id: c for c in all_contracts}
    book = "PLANNED" if (planned_portfolio_id or "").strip() else "CURRENT"
    scope = scope_from_params(
        {
            "asOfDate": as_of_date,
            "bookSource": book,
            "plannedPortfolioId": planned_portfolio_id,
        },
        exclude_programme_id=exclude_contract_id,
    )
    candidates, status, plan_name = candidates_for_scope(
        all_contracts,
        scope,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
    )
    rows = [programme_snapshot_row(deal, contract=by_id.get(deal.programme_id)) for deal in candidates]
    rows.sort(key=lambda row: (row["cedentName"], row["programmeId"]))
    visible_for_files = [deal for deal in candidates if default_included(deal)]
    loss_files = snapshot_loss_files(
        visible_for_files,
        as_of_date=scope.as_of_date or (scope.planned_portfolio_id or "planned"),
        fallback_sim_set_id=_base_yelt.sim_set_id,
    )
    return {
        "asOfDate": scope.as_of_date,
        "bookSource": "PLANNED" if book == "PLANNED" else "CURRENT",
        "plannedPortfolioId": scope.planned_portfolio_id,
        "planStatus": status,
        "planName": plan_name,
        "programmeCount": len(rows),
        "includedByDefaultCount": sum(1 for row in rows if row["defaultIncluded"]),
        "programmes": rows,
        "regionPerils": sorted({item["regionPeril"] for item in loss_files}),
        "lossFiles": loss_files,
    }


@app.post("/api/portfolio/rollup/slice", response_model=PortfolioRollupResponse)
def rollup_cms_slice(req: SliceRollupRequest) -> PortfolioRollupResponse:
    selected = CONTRACT_STORE.select_slice(req)
    if not req.include_hedges:
        selected = [c for c in selected if not is_hedge_direction(c.direction)]
    if not selected:
        raise HTTPException(status_code=400, detail="No matching contracts in slice")
    # A hand-picked slice in more than one currency is still refused on this route. The book
    # rollup (GET /api/portfolio/rollup) converts every programme to the reporting currency.
    # tests/test_ilw_hedges_and_portfolio.py pins this refusal, so lifting it is the owner's call.
    slice_ccys = sorted({(c.currency or "USD").strip().upper() for c in selected})
    if len(slice_ccys) > 1:
        raise HTTPException(
            status_code=422,
            detail=(
                f"This slice mixes currencies ({', '.join(slice_ccys)}). Pick programmes in one currency, "
                "or use the book rollup, which converts every programme to the reporting currency."
            ),
        )
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in CONTRACT_STORE.list_contracts()}
    yelt = _active_master_yelt()
    ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    custom_yelts = _book_yelts_for_deals(list(all_deals.values()), yelt.sim_set_id)
    from app.services.calc_cache import calculation

    try:
        with calculation("Slice rollup"):
            return dispatch_portfolio_rollup(
            portfolio_id="slice-rollup",
            portfolio_name=req.portfolio_name,
            programmes=[all_deals[c.programme_id] for c in selected],
            yelt=yelt,
            view=req.view,
            total_capital=req.total_capital,
            lineage=LINEAGE,
            all_programmes=all_deals,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_make_portfolio_unl_resolver(),
            include_hedges=req.include_hedges,
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=yelt,
            yelt_by_sim_id=custom_yelts or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/portfolio/compare/options")
def get_portfolio_compare_options() -> dict:
    """Return available treaty years, statuses, and data-driven comparison presets (YoY, Current vs Plan, etc.)."""
    all_contracts = CONTRACT_STORE.list_contracts()
    years = sorted({c.treaty_year for c in all_contracts}, reverse=True)
    status_counts: dict[str, int] = {}
    for c in all_contracts:
        status_counts[c.status.value] = status_counts.get(c.status.value, 0) + 1
    statuses_out = [
        {"status": s.value, "count": status_counts.get(s.value, 0)}
        for s in ProgrammeStatus
        if status_counts.get(s.value, 0) > 0
    ]
    renewal_periods = sorted({c.renewal_period for c in all_contracts if c.renewal_period})
    region_perils = sorted({rp for c in all_contracts for rp in c.region_perils})

    presets: list[dict] = []
    if years:
        bound_years = sorted(
            {c.treaty_year for c in all_contracts if c.status in (ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS)},
            reverse=True,
        )
        latest_year = bound_years[0] if bound_years else years[0]
        latest_statuses = {c.status.value for c in all_contracts if c.treaty_year == latest_year}
        bound_statuses = [s for s in ("BOUND", "BOUND_FOR_OPS") if s in latest_statuses] or [
            next(iter(sorted(latest_statuses)))
        ]
        plan_statuses = [
            s
            for s in ("BOUND", "BOUND_FOR_OPS", "FIRM_ORDER", "AUTHORIZED", "QUOTED", "PLANNED")
            if s in latest_statuses
        ]
        if len(plan_statuses) > len(bound_statuses):
            presets.append({
                "id": "plan-vs-current",
                "name": f"Plan vs Current ({latest_year})",
                "description": f"{latest_year} Bound + Authorized + Quoted vs {latest_year} Bound",
                "portfolioA": {
                    "label": f"{latest_year} Plan (Bound + Pipeline)",
                    "treatyYears": [latest_year],
                    "statuses": plan_statuses,
                    "includeHedges": True,
                },
                "portfolioB": {
                    "label": f"{latest_year} Current (Bound)",
                    "treatyYears": [latest_year],
                    "statuses": bound_statuses,
                    "includeHedges": True,
                },
            })
        prior_years = [y for y in years if y < latest_year]
        if prior_years:
            prev_year = prior_years[0]
            prev_statuses = sorted({c.status.value for c in all_contracts if c.treaty_year == prev_year})
            presets.append({
                "id": "yoy-book",
                "name": f"YoY Book ({latest_year} vs {prev_year})",
                "description": f"{latest_year} Bound book vs {prev_year} Prior Underwriting Year",
                "portfolioA": {
                    "label": f"{latest_year} Bound Book",
                    "treatyYears": [latest_year],
                    "statuses": bound_statuses,
                    "includeHedges": True,
                },
                "portfolioB": {
                    "label": f"{prev_year} Prior UY",
                    "treatyYears": [prev_year],
                    "statuses": prev_statuses,
                    "includeHedges": True,
                },
            })
            by_id = {c.programme_id: c for c in all_contracts}
            matched_curr: list[str] = []
            matched_prev: list[str] = []
            for c in all_contracts:
                if (
                    c.treaty_year == latest_year
                    and c.status.value in bound_statuses
                    and c.prior_contract_id
                    and c.prior_contract_id in by_id
                ):
                    prior = by_id[c.prior_contract_id]
                    if prior.treaty_year == prev_year and prior.status.value in prev_statuses:
                        matched_curr.append(c.programme_id)
                        matched_prev.append(prior.programme_id)
            if matched_curr:
                presets.append({
                    "id": "yoy-renewals",
                    "name": f"YoY Renewals ({len(matched_curr)} Matched)",
                    "description": f"Same-store comparison of {len(matched_curr)} renewed cedents ({latest_year} vs {prev_year})",
                    "portfolioA": {
                        "label": f"{latest_year} Renewals ({len(matched_curr)})",
                        "treatyYears": [latest_year],
                        "statuses": bound_statuses,
                        "programmeIds": matched_curr,
                        "includeHedges": True,
                    },
                    "portfolioB": {
                        "label": f"{prev_year} Prior Renewals ({len(matched_prev)})",
                        "treatyYears": [prev_year],
                        "statuses": prev_statuses,
                        "programmeIds": matched_prev,
                        "includeHedges": True,
                    },
                })
        presets.append({
            "id": "net-vs-gross",
            "name": f"Net vs Gross ({latest_year} Bound)",
            "description": f"{latest_year} Bound Net of Hedges vs Gross (Long Only)",
            "portfolioA": {
                "label": f"{latest_year} Bound (Net)",
                "treatyYears": [latest_year],
                "statuses": bound_statuses,
                "includeHedges": True,
            },
            "portfolioB": {
                "label": f"{latest_year} Bound (Gross)",
                "treatyYears": [latest_year],
                "statuses": bound_statuses,
                "includeHedges": False,
            },
        })

    saved_plans = BusinessPlanStore().list_plans()
    for bp in saved_plans:
        presets.insert(
            0,
            {
                "id": f"bplan-{bp.plan_id}",
                "name": f"Business Plan: {bp.name}",
                "description": f"Projected Pro-Forma ({bp.target_date}) vs Snapshot ({bp.snapshot_date})",
                "portfolioA": {
                    "label": f"{bp.name} · Pro-Forma ({bp.target_date})",
                    "view": bp.view.value,
                    "totalCapital": bp.target_capital_m,
                    "includeHedges": True,
                    "businessPlanId": bp.plan_id,
                    "businessPlanSide": "PROFORMA",
                },
                "portfolioB": {
                    "label": f"{bp.name} · Snapshot ({bp.snapshot_date})",
                    "view": bp.view.value,
                    "totalCapital": bp.target_capital_m,
                    "includeHedges": True,
                    "businessPlanId": bp.plan_id,
                    "businessPlanSide": "SNAPSHOT",
                },
            },
        )

    saved_branches = BranchService().list_branches()
    for br in saved_branches:
        if br.sim_set_overrides or br.study_meta:
            scope_ids = br.scope_programme_ids or None
            presets.insert(
                0,
                {
                    "id": f"study-{br.branch_id}",
                    "name": br.name,
                    "description": br.description or "Shadow Model-Update Study vs Current As-Bound Book",
                    "portfolioA": {
                        "label": "Current As-Bound Book",
                        "treatyYears": [latest_year] if (years and not scope_ids) else None,
                        "statuses": bound_statuses if not scope_ids else None,
                        "programmeIds": scope_ids,
                        "includeHedges": True,
                    },
                    "portfolioB": {
                        "label": br.name,
                        "includeHedges": True,
                        "branchId": br.branch_id,
                    },
                },
            )

    return {
        "treatyYears": years,
        "statuses": statuses_out,
        "renewalPeriods": renewal_periods,
        "regionPerils": region_perils,
        "presets": presets,
        "businessPlans": [bp.model_dump(by_alias=True) for bp in saved_plans],
        "branches": [br.model_dump(by_alias=True) for br in saved_branches],
        "contracts": [
            {
                "programmeId": c.programme_id,
                "treatyYear": c.treaty_year,
                "status": c.status.value,
                "direction": c.direction.value,
                "isHedge": is_hedge_direction(c.direction),
                "inceptionDate": c.inception_date or f"{c.treaty_year}-01-01",
                "renewalPeriod": c.renewal_period,
            }
            for c in all_contracts
        ],
    }


@app.post("/api/portfolio/compare", response_model=PortfolioCompareResponse)
def compare_portfolios(req: PortfolioCompareRequest) -> PortfolioCompareResponse:
    """Compare two portfolio slices (timelines, statuses, saved Business Plans, hedge basis, or views) side by side."""
    all_contracts = CONTRACT_STORE.list_contracts()
    all_deals = {c.programme_id: contract_to_programme_deal(c) for c in all_contracts}
    plan_store = BusinessPlanStore()

    def _select_for(spec, side_name: str) -> list[ProgrammeDeal]:
        if getattr(spec, "branch_id", None):
            branch = BranchService().get_branch(spec.branch_id)
            if not branch:
                raise HTTPException(status_code=404, detail=f"Portfolio branch '{spec.branch_id}' not found")
            if branch.scope_programme_ids:
                scope_set = set(branch.scope_programme_ids)
                base_contracts = [c for c in all_contracts if c.programme_id in scope_set]
            else:
                slice_req = SliceRollupRequest(
                    portfolio_name=spec.label,
                    view=spec.view,
                    total_capital=spec.total_capital,
                    include_hedges=spec.include_hedges,
                    statuses=spec.statuses or ["BOUND", "BOUND_FOR_OPS"],
                    treaty_years=spec.treaty_years,
                    renewal_periods=spec.renewal_periods,
                    inception_from=spec.inception_from,
                    inception_to=spec.inception_to,
                    region_perils=spec.region_perils,
                    programme_ids=spec.programme_ids,
                )
                base_contracts = CONTRACT_STORE.select_slice(slice_req)
            if not spec.include_hedges:
                base_contracts = [c for c in base_contracts if not is_hedge_direction(c.direction)]
            if not base_contracts:
                raise HTTPException(
                    status_code=422,
                    detail=f"{side_name} ('{spec.label}') matched 0 contracts in What-If Branch '{branch.name}'.",
                )
            base_deals = [all_deals[c.programme_id] for c in base_contracts]
            return apply_branch_overrides(base_deals, branch)

        if spec.business_plan_id:
            plan = plan_store.get_plan(spec.business_plan_id)
            if not plan:
                raise HTTPException(status_code=404, detail=f"Business plan '{spec.business_plan_id}' not found")
            snap_deals, prof_deals, _, _, prof_lookup = build_business_plan_portfolios(
                plan.spec,
                all_contracts,
                base_sim_id=_base_yelt.sim_set_id,
                ind_sim_id=_ind_yelt.sim_set_id,
            )
            all_deals.update(prof_lookup)
            chosen_list = snap_deals if (spec.business_plan_side or "").upper() == "SNAPSHOT" else prof_deals
            if not spec.include_hedges:
                chosen_list = [d for d in chosen_list if not is_hedge_direction(d.direction)]
            if not chosen_list:
                raise HTTPException(
                    status_code=422,
                    detail=f"{side_name} ('{spec.label}') matched 0 deals in Business Plan '{plan.name}'.",
                )
            return chosen_list

        slice_req = SliceRollupRequest(
            portfolio_name=spec.label,
            view=spec.view,
            total_capital=spec.total_capital,
            include_hedges=spec.include_hedges,
            statuses=spec.statuses,
            treaty_years=spec.treaty_years,
            renewal_periods=spec.renewal_periods,
            inception_from=spec.inception_from,
            inception_to=spec.inception_to,
            region_perils=spec.region_perils,
            programme_ids=spec.programme_ids,
        )
        matched = CONTRACT_STORE.select_slice(slice_req)
        if not spec.include_hedges:
            matched = [c for c in matched if not is_hedge_direction(c.direction)]
        if not matched:
            raise HTTPException(
                status_code=422,
                detail=f"{side_name} ('{spec.label}') matched 0 contracts. Adjust treaty year, date range, or status filters.",
            )
        return [all_deals[c.programme_id] for c in matched]

    progs_a = _select_for(req.portfolio_a, "Portfolio A")
    progs_b = _select_for(req.portfolio_b, "Portfolio B")

    yelt = _active_master_yelt()
    ind_yelt = SIM_STORE.get_yelt(_ind_yelt.sim_set_id)
    custom_yelts = _book_yelts_for_deals([*all_deals.values(), *progs_a, *progs_b], yelt.sim_set_id)
    from app.services.calc_cache import calculation, content_hash_of, deal_stamp, result_key, serve_cached, yelt_stamp
    from app.services.fund_assumptions import rollup_rate_kwargs

    key = result_key(
        "portfolio_compare",
        {
            "a": deal_stamp(progs_a),
            "b": deal_stamp(progs_b),
            "book": deal_stamp(all_deals.values()),
            "spec_a": req.portfolio_a.model_dump(mode="json"),
            "spec_b": req.portfolio_b.model_dump(mode="json"),
            "yelt": content_hash_of(yelt),
            "industry": content_hash_of(ind_yelt),
            "extra_yelts": yelt_stamp(custom_yelts),
            "rates": rollup_rate_kwargs(),
        },
    )

    def compute() -> PortfolioCompareResponse:
        with calculation("Run pressed"):
            return dispatch_portfolio_comparison(
            label_a=req.portfolio_a.label,
            programmes_a=progs_a,
            view_a=req.portfolio_a.view,
            total_capital_a=req.portfolio_a.total_capital,
            include_hedges_a=req.portfolio_a.include_hedges,
            label_b=req.portfolio_b.label,
            programmes_b=progs_b,
            view_b=req.portfolio_b.view,
            total_capital_b=req.portfolio_b.total_capital,
            include_hedges_b=req.portfolio_b.include_hedges,
            yelt=yelt,
            lineage=LINEAGE,
            all_programmes=all_deals,
            industry_yelt=ind_yelt,
            portfolio_unl_resolver=_make_portfolio_unl_resolver(),
            unl_snapshot_loader=_book_snapshot,
            unl_yelt=yelt,
            yelt_by_sim_id=custom_yelts or None,
            )

    try:
        return serve_cached(key, compute)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ─────────────────────────── Deterministic & Lineage ───────────────────────────


@app.post("/api/deterministic/run", response_model=DeterministicRunResponse)
def run_deterministic(req: DeterministicRunRequest) -> DeterministicRunResponse:
    c = CONTRACT_STORE.get_contract(req.programme_id)
    if not c:
        raise HTTPException(status_code=404, detail="Programme not found")
    try:
        return evaluate_deterministic_run(req, contract_to_programme_deal(c), LINEAGE)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/lineage/manifests", response_model=list[RunManifest])
def list_manifests() -> list[RunManifest]:
    return LINEAGE.list_manifests()


@app.api_route("/api/lineage/manifests/{manifest_id}", methods=["PUT", "PATCH", "DELETE"])
def manifest_immutable(manifest_id: str) -> None:
    del manifest_id
    raise HTTPException(status_code=405, detail="Business audit records cannot be edited or deleted")


@app.get("/api/audit/events")
def list_audit_events(
    group: str = Query(default="business"),
    programme_id: str | None = Query(default=None, alias="programmeId"),
    deal: str | None = None,
    layer_id: str | None = Query(default=None, alias="layerId"),
    event_type: str | None = Query(default=None, alias="eventType"),
    name: str | None = None,
    date_from: str | None = Query(default=None, alias="dateFrom"),
    date_to: str | None = Query(default=None, alias="dateTo"),
    sort: str = Query(default="createdAt"),
    direction: str = Query(default="desc"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    from app.services.audit_trail import search_audit

    if group not in ("business", "routine"):
        raise HTTPException(status_code=422, detail="group must be business or routine")
    if direction not in ("asc", "desc"):
        raise HTTPException(status_code=422, detail="direction must be asc or desc")
    try:
        page = search_audit(
            group=group,
            programme_id=programme_id,
            deal=deal,
            layer_id=layer_id,
            event_type=event_type,
            name=name,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            direction=direction,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return page.model_dump(by_alias=True)


@app.api_route("/api/audit/events", methods=["POST", "PUT", "PATCH", "DELETE"])
@app.api_route("/api/audit/events/{event_id}", methods=["POST", "PUT", "PATCH", "DELETE"])
def audit_events_immutable(event_id: str | None = None) -> None:
    del event_id
    raise HTTPException(status_code=405, detail="Business audit records cannot be edited or deleted")


@app.get("/api/lineage/manifests/{manifest_id}", response_model=RunManifest)
def get_manifest(manifest_id: str) -> RunManifest:
    m = LINEAGE.get_manifest(manifest_id)
    if not m:
        raise HTTPException(status_code=404, detail="Manifest not found")
    return m


@app.get("/api/lineage/staleness", response_model=list[StaleManifestInfo])
def check_staleness() -> list[StaleManifestInfo]:
    current_hashes = CONTRACT_STORE.current_entity_hashes()
    for s in SIM_STORE.list_sim_sets():
        current_hashes[s.sim_set_id] = s.content_hash
    return LINEAGE.check_staleness(current_hashes)


@app.get("/api/benchmarks")
def get_benchmarks() -> dict:
    bench_file = Path(__file__).resolve().parents[2] / "bench" / "results.json"
    if not bench_file.exists():
        return {"status": "not_run"}
    return json.loads(bench_file.read_text())


CAT_ORCH = CatModelOrchestrator()
try:
    import os as _os
    import sys as _sys

    if not _os.environ.get("PYTEST_CURRENT_TEST") and "pytest" not in _sys.modules:
        from app.adapters.cat_models import seed_mock_air_cede_demo

        seed_mock_air_cede_demo(CONTRACT_STORE, SIM_STORE, LINEAGE, CAT_ORCH)
except Exception:
    pass

app.include_router(
    create_public_api_router(
        contract_store=CONTRACT_STORE,
        sim_store=SIM_STORE,
        lineage=LINEAGE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
        get_auth_mode=_active_auth_mode,
        openapi_enabled=not _DISABLE_OPENAPI,
        get_master_yelt=_active_master_yelt,
        get_book_yelts=_book_yelts_for_deals,
        make_unl_resolver=_make_portfolio_unl_resolver,
        unl_snapshot_loader=_book_snapshot,
    )
)

app.include_router(
    create_extended_router(
        contract_store=CONTRACT_STORE,
        sim_store=SIM_STORE,
        lineage=LINEAGE,
        base_sim_id=_base_yelt.sim_set_id,
        ind_sim_id=_ind_yelt.sim_set_id,
        cat_orch=CAT_ORCH,
        on_contracts_changed=_sync_memory_aliases,
    )
)

app.include_router(
    create_exposure_router(
        contract_store=CONTRACT_STORE,
        lineage=LINEAGE,
        get_linked_edm_map=lambda: CAT_ORCH.linked_edms,
    )
)

app.include_router(
    create_live_weather_router(
        contract_store=CONTRACT_STORE,
        get_linked_edm_map=lambda: CAT_ORCH.linked_edms,
    )
)

app.include_router(
    create_intake_router(
        contract_store=CONTRACT_STORE,
        sim_store=SIM_STORE,
        lineage=LINEAGE,
        base_sim_id=_base_yelt.sim_set_id,
        on_cms_mutated=_sync_memory_aliases,
    )
)

register_background_jobs(
    app,
    contract_store=CONTRACT_STORE,
    sim_store=SIM_STORE,
    lineage=LINEAGE,
    base_sim_id=_base_yelt.sim_set_id,
    on_cms_mutated=_sync_memory_aliases,
)
