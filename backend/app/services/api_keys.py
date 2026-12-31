"""Scoped Machine-to-Machine Service API Key Authentication for Headless Engine Integrations.

Supports enterprise programmatic consumers (internal underwriting workbenches, policy admin
systems, Databricks/Snowflake pipelines, Excel add-ins) without requiring browser SSO cookies
or exposing unauthenticated endpoints:

- Configure keys via `KRAKEN_API_KEYS_JSON` (inline JSON array) or `KRAKEN_API_KEYS_FILE`
  (mounted Docker/Kubernetes secret file).
- Keys may be stored pre-hashed (`"keySha256": "<64 hex>"`) — recommended for production — or
  as raw tokens (`"key": "krk_..."`) which are immediately SHA-256 hashed in memory.
- Constant-time digest verification (`hmac.compare_digest`) across all configured entries.
- Explicit scopes: `read`, `compute`, `write`, `admin` (`admin` grants all scopes).
- Zero database tables added (preserves 50 ORM tables / Alembic head `0008`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

API_KEYS_JSON_ENV = "KRAKEN_API_KEYS_JSON"
API_KEYS_FILE_ENV = "KRAKEN_API_KEYS_FILE"

VALID_SCOPES: frozenset[str] = frozenset({"read", "compute", "write", "admin"})

# Read-only analytical / calculation POST endpoints accessible with the `compute` scope.
_COMPUTE_POST_EXACT: frozenset[str] = frozenset(
    {
        "/api/v1/calculate/dag",
        "/api/v1/calculate/ep",
        "/api/v1/portfolio/rollup",
        "/api/portfolio/rollup",
        "/api/portfolio/rollup/slice",
        "/api/portfolio/compare",
        "/api/portfolio/hedge-comparison",
        "/api/business-plans/evaluate",
        "/api/optimizer/solve",
        "/api/optimizer/frontier",
        "/api/optimizer/explore",
        "/api/optimizer/tail-view",
        "/api/optimizer/baseline",
        "/api/optimizer/retro-ideas",
        "/api/allocation/gross-net",
        "/api/burn-cost/fit-pareto",
        "/api/pricing/technical",
        "/api/ilw/price",
        "/api/deterministic/run",
        "/api/exposure/impact",
        "/api/exposure/hurricanes/impact",
    }
)

_COMPUTE_POST_SUFFIXES: tuple[str, ...] = (
    "/deal-analytics",
    "/tail-basis",
    "/model-yoy-ep",
    "/layer-peril-el",
    "/pricing-preview",
)

# Paths requiring `admin` scope on ALL HTTP methods (including GET/HEAD).
_ADMIN_ALL_METHODS_PREFIXES: tuple[str, ...] = (
    "/api/preferences",
    "/api/settings/cat-model-connections",
    "/api/cat-models/connections",
    "/api/cat-models/rdm",
    "/api/ai/settings",
)

# Paths requiring `admin` scope on mutating methods (POST/PUT/PATCH/DELETE).
_ADMIN_MUTATION_PREFIXES: tuple[str, ...] = (
    "/api/settings",
    "/api/cat-models/master-catalog",
    "/api/directory",
    "/api/master-catalog",
)


@dataclass(frozen=True)
class ApiKeyEntry:
    key_id: str
    name: str
    sha256_digest: bytes
    scopes: frozenset[str]
    enabled: bool = True
    expires_at: datetime | None = None


@dataclass(frozen=True)
class ApiKeyAuthResult:
    authenticated: bool
    status_code: int = 200
    detail: str = ""
    key_id: str = ""
    name: str = ""
    scopes: frozenset[str] = frozenset()
    matched_entry: bool = False


_ENV_CACHE_KEY: tuple[str, tuple[int, int] | None, str] | None = None
_ENV_CACHE_ENTRIES: list[ApiKeyEntry] = []


def _parse_iso_utc(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _parse_entries(raw_json: str) -> list[ApiKeyEntry]:
    if not raw_json.strip():
        return []
    try:
        parsed = json.loads(raw_json)
    except Exception as exc:
        logger.warning("Ignoring malformed KRAKEN_API_KEYS payload: %s", exc)
        return []
    if not isinstance(parsed, list):
        logger.warning("KRAKEN_API_KEYS must be a JSON array of key objects.")
        return []
    entries: list[ApiKeyEntry] = []
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            continue
        key_id = str(item.get("id") or item.get("keyId") or f"svc-{idx + 1}").strip()
        name = str(item.get("name") or key_id).strip()
        enabled = bool(item.get("enabled", True))
        raw_sha = str(item.get("keySha256") or item.get("sha256") or "").strip().lower()
        raw_plain = str(item.get("key") or item.get("secret") or "").strip()
        digest: bytes | None = None
        if raw_sha:
            if raw_sha.startswith("sha256:"):
                raw_sha = raw_sha[7:]
            try:
                cand = bytes.fromhex(raw_sha)
                if len(cand) == 32:
                    digest = cand
            except ValueError:
                logger.warning("Ignoring API key '%s' with invalid SHA-256 hex digest.", key_id)
                continue
        elif raw_plain:
            digest = _hash_token(raw_plain)
        if digest is None:
            continue
        raw_scopes = item.get("scopes")
        if isinstance(raw_scopes, list) and raw_scopes:
            scopes = frozenset(
                str(s).strip().lower()
                for s in raw_scopes
                if str(s).strip().lower() in VALID_SCOPES
            )
        else:
            scopes = frozenset({"read", "compute"})
        if not scopes:
            continue
        try:
            expires_at = _parse_iso_utc(item.get("expiresAt") or item.get("expires_at"))
        except ValueError:
            logger.warning("Ignoring API key '%s' with invalid expiresAt.", key_id)
            continue
        entries.append(
            ApiKeyEntry(
                key_id=key_id,
                name=name,
                sha256_digest=digest,
                scopes=scopes,
                enabled=enabled,
                expires_at=expires_at,
            )
        )
    return entries


def load_configured_api_keys(env: Mapping[str, str] | None = None) -> list[ApiKeyEntry]:
    global _ENV_CACHE_KEY, _ENV_CACHE_ENTRIES
    source = env if env is not None else os.environ
    file_path = (source.get(API_KEYS_FILE_ENV) or "").strip()
    inline_json = (source.get(API_KEYS_JSON_ENV) or "").strip()
    file_sig: tuple[int, int] | None = None
    if file_path:
        try:
            st = os.stat(file_path)
            file_sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            file_sig = None

    cache_key = (file_path, file_sig, inline_json)
    if env is None and _ENV_CACHE_KEY == cache_key:
        return list(_ENV_CACHE_ENTRIES)

    entries: list[ApiKeyEntry] = []
    if file_path and file_sig is not None:
        p = Path(file_path)
        try:
            entries.extend(_parse_entries(p.read_text(encoding="utf-8")))
        except OSError as exc:
            logger.warning("Failed reading %s (%s): %s", API_KEYS_FILE_ENV, p, exc)
    if inline_json:
        entries.extend(_parse_entries(inline_json))
    if env is None:
        _ENV_CACHE_KEY = cache_key
        _ENV_CACHE_ENTRIES = list(entries)
    return entries


def _is_entry_valid_now(entry: ApiKeyEntry, now: datetime) -> bool:
    return entry.enabled and (entry.expires_at is None or now <= entry.expires_at)


def has_configured_api_keys(
    env: Mapping[str, str] | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    check_now = now if now is not None else datetime.now(timezone.utc)
    return any(_is_entry_valid_now(e, check_now) for e in load_configured_api_keys(env))


def api_keys_env_present(env: Mapping[str, str] | None = None) -> bool:
    """True when the operator has pointed the app at any key list, valid or not."""
    source = env if env is not None else os.environ
    return bool((source.get(API_KEYS_FILE_ENV) or "").strip() or (source.get(API_KEYS_JSON_ENV) or "").strip())


def extract_api_key_with_source(headers: Mapping[str, str]) -> tuple[str | None, str]:
    """Extract `(token, source_header)` preferring explicit `X-API-Key` over `Authorization: Bearer`.

    Preferring `X-API-Key` ensures programmatic callers behind an OIDC/OAuth2 reverse proxy
    (which may inject `Authorization: Bearer <oidc-jwt>`) authenticate deterministically with
    their Kraken service key.
    """
    x_key = (headers.get("x-api-key") or headers.get("X-API-Key") or "").strip()
    if x_key:
        return x_key, "x-api-key"
    auth_hdr = (headers.get("authorization") or headers.get("Authorization") or "").strip()
    if auth_hdr:
        parts = auth_hdr.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip(), "authorization"
    return None, ""


def extract_api_key_from_headers(headers: Mapping[str, str]) -> str | None:
    """Extract a service API key from `X-API-Key: <token>` or `Authorization: Bearer <token>`."""
    token, _source = extract_api_key_with_source(headers)
    return token


def required_scope_for_request(method: str, path: str) -> str:
    """Map an HTTP method + path to the minimum API key scope required."""
    m = method.upper()
    clean_path = (path or "/").rstrip("/") or "/"
    if any(
        clean_path == prefix or clean_path.startswith(prefix + "/")
        for prefix in _ADMIN_ALL_METHODS_PREFIXES
    ):
        return "admin"
    if m in {"GET", "HEAD"}:
        return "read"
    if m == "DELETE":
        return "admin"
    if any(
        clean_path == prefix or clean_path.startswith(prefix + "/")
        for prefix in _ADMIN_MUTATION_PREFIXES
    ):
        return "admin"
    if m == "POST" and (
        clean_path in _COMPUTE_POST_EXACT
        or (clean_path.startswith("/api/programmes/") and clean_path.endswith("/evaluate"))
        or any(clean_path.endswith(suffix) for suffix in _COMPUTE_POST_SUFFIXES)
    ):
        return "compute"
    return "write"


def scope_permits(granted: frozenset[str], required: str) -> bool:
    if "admin" in granted:
        return True
    if required in granted:
        return True
    # `write` keys can also invoke calculation endpoints (`compute`).
    if required == "compute" and "write" in granted:
        return True
    return False


def verify_api_key(
    token: str,
    *,
    method: str,
    path: str,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> ApiKeyAuthResult:
    """Verify a presented API key token in constant time and check expiration + scope."""
    clean = (token or "").strip()
    if not clean:
        return ApiKeyAuthResult(authenticated=False, status_code=401, detail="Missing API key.")
    entries = load_configured_api_keys(env)
    if not entries:
        return ApiKeyAuthResult(
            authenticated=False,
            status_code=401,
            detail="API key authentication is not configured on this instance.",
        )

    presented_digest = _hash_token(clean)
    matched: ApiKeyEntry | None = None
    for entry in entries:
        if hmac.compare_digest(presented_digest, entry.sha256_digest) and matched is None:
            matched = entry

    if matched is None:
        return ApiKeyAuthResult(authenticated=False, status_code=401, detail="Invalid API key.")
    if not matched.enabled:
        return ApiKeyAuthResult(
            authenticated=False,
            status_code=403,
            detail="API key is disabled.",
            key_id=matched.key_id,
            name=matched.name,
            matched_entry=True,
        )
    check_now = now if now is not None else datetime.now(timezone.utc)
    if matched.expires_at is not None and check_now > matched.expires_at:
        return ApiKeyAuthResult(
            authenticated=False,
            status_code=401,
            detail="API key has expired.",
            key_id=matched.key_id,
            name=matched.name,
            matched_entry=True,
        )

    req_scope = required_scope_for_request(method, path)
    if not scope_permits(matched.scopes, req_scope):
        return ApiKeyAuthResult(
            authenticated=False,
            status_code=403,
            detail=f"API key '{matched.key_id}' lacks required scope '{req_scope}'.",
            key_id=matched.key_id,
            name=matched.name,
            scopes=matched.scopes,
            matched_entry=True,
        )

    return ApiKeyAuthResult(
        authenticated=True,
        status_code=200,
        key_id=matched.key_id,
        name=matched.name,
        scopes=matched.scopes,
        matched_entry=True,
    )


def api_key_actor_name(key_id: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "-" for ch in (key_id or "service"))
    return f"api:{cleaned[:60]}"


def summarize_api_keys_for_status(
    env: Mapping[str, str] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Safe, secret-free summary for `/api/system/deployment-status`."""
    check_now = now if now is not None else datetime.now(timezone.utc)
    entries = load_configured_api_keys(env)
    active = [e for e in entries if e.enabled]
    valid = [e for e in active if _is_entry_valid_now(e, check_now)]
    return {
        "configured": len(valid) > 0,
        "activeCount": len(active),
        "validCount": len(valid),
        "expiredCount": len(active) - len(valid),
        "totalCount": len(entries),
    }
