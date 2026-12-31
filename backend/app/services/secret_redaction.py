"""Keep stored secrets out of API responses and stop masked writes from replacing them.

Field names that look like credentials are masked wherever they appear in JSON.
A later preference that stores a password, token, or key is covered by the same
rule. Values that are already masks are left alone.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import unquote, urlsplit

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_SECRET_VALUE_RE = re.compile(
    r"(?i)bearer\s+\S+|\bKRL1\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b|\b(?:sk-|xai-|AIza|wk-|ws-|krk_)[A-Za-z0-9_\-]{6,}"
)
_MASK_MARKERS = ("…", "...", "••••", "****", "[redacted]")
_ENV_SECRET_NAMES = (
    "OPENAI_API_KEY",
    "ROARING_LION_OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "ROARING_LION_ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ROARING_LION_GEMINI_API_KEY",
    "XAI_API_KEY",
    "ROARING_LION_XAI_API_KEY",
    "MODAL_API_KEY",
    "ROARING_LION_MODAL_API_KEY",
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "ROARING_LION_MODAL_TOKEN_ID",
    "ROARING_LION_MODAL_TOKEN_SECRET",
    "MODAL_PROXY_TOKEN_ID",
    "MODAL_PROXY_TOKEN_SECRET",
    "ROARING_LION_MODAL_PROXY_TOKEN_ID",
    "ROARING_LION_MODAL_PROXY_TOKEN_SECRET",
    "ROARING_LION_EMAIL_PASSWORD",
    "ROARING_LION_INTAKE_POLL_SECRET",
    "FIRMS_MAP_KEY",
    "DATABASE_URL",
    "ROARING_LION_DB_URL",
    "POSTGRES_PASSWORD",
    "KRAKEN_LICENSE_KEY",
    "KRAKEN_LICENSE_PRIVATE_KEY",
    "KRAKEN_WORKER_SECRET",
    "KRAKEN_AUTH_PROXY_SECRET",
    "RMS_RDM_PASSWORD",
    "RMS_IRP_API_KEY",
    "VERISK_TOUCHSTONE_PASSWORD",
    "VERISK_SYNERGY_CLIENT_SECRET",
)
_CACHED_PREFERENCE_SECRETS: list[str] = []
_PREF_SECRETS_CACHE_TS: float = 0.0
_PREF_SECRETS_TTL_S: float = 2.0
_ORIG_GET_SESSION = get_session
_SAFE_SECRET_FIELDS = frozenset(
    {
        "hasapikey",
        "maskedapikey",
        "maskedkey",
        "haskey",
    }
)


def _norm_field(name: str) -> str:
    return _NON_ALNUM.sub("", str(name or "").lower())


def is_secret_field(name: str) -> bool:
    """True when a JSON field name is a stored credential rather than a flag or mask."""
    norm = _norm_field(name)
    if not norm or norm in _SAFE_SECRET_FIELDS:
        return False
    if norm.startswith("masked") or norm.startswith("has"):
        return False
    if "password" in norm or "passwd" in norm or "secret" in norm:
        return True
    if norm in {
        "apikey",
        "licensekey",
        "token",
        "accesstoken",
        "refreshtoken",
        "privatekey",
        "authorization",
        "credential",
        "credentials",
    }:
        return True
    if norm.endswith("apikey") or norm.endswith("licensekey") or norm.endswith("password") or norm.endswith("secret"):
        return True
    if norm.endswith("token") and norm not in {"nextpagetoken"}:
        return True
    return False


def mask_secret(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if looks_masked(text):
        return text
    if len(text) < 12:
        return "••••"
    if len(text) < 16:
        return f"{text[:2]}••••{text[-2:]}"
    return f"{text[:4]}…{text[-4:]}"


def looks_masked(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    if text in {"••••", "[redacted]"}:
        return True
    return any(marker in text for marker in _MASK_MARKERS)


def redact_preference(pref_key: str, value: Any) -> Any:
    """Mask a preference value, including a bare string stored under a secret name."""
    if is_secret_field(pref_key):
        if isinstance(value, str):
            return mask_secret(value)
        return redact_secrets(value)
    return redact_secrets(value)


def redact_secrets(value: Any) -> Any:
    """Return a copy of ``value`` with secret fields and secret-shaped strings masked."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if is_secret_field(str(key)) and isinstance(item, str):
                out[key] = mask_secret(item)
            else:
                out[key] = redact_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, str) and _SECRET_VALUE_RE.search(value) and not looks_masked(value):
        return _SECRET_VALUE_RE.sub(lambda match: mask_secret(match.group(0)), value)
    return value


def restore_stored_secrets(incoming: Any, stored: Any) -> Any:
    """Keep a stored secret when the writer sends a blank or the mask of that secret."""
    if isinstance(incoming, dict):
        stored_dict = stored if isinstance(stored, dict) else {}
        out = dict(incoming)
        for key, item in incoming.items():
            stored_item = stored_dict.get(key)
            if is_secret_field(str(key)) and isinstance(item, str):
                stored_text = stored_item.strip() if isinstance(stored_item, str) else ""
                incoming_text = item.strip()
                if stored_text and (
                    not incoming_text
                    or looks_masked(incoming_text)
                    or incoming_text == mask_secret(stored_text)
                ):
                    out[key] = stored_text
                else:
                    out[key] = item
            else:
                out[key] = restore_stored_secrets(item, stored_item)
        for key, stored_item in stored_dict.items():
            if key in out:
                continue
            if is_secret_field(str(key)):
                out[key] = stored_item
        return out
    if isinstance(incoming, list) and isinstance(stored, list):
        restored = []
        for index, item in enumerate(incoming):
            stored_item = stored[index] if index < len(stored) else None
            restored.append(restore_stored_secrets(item, stored_item))
        return restored
    return incoming


def collect_secret_values(value: Any, field_name: str = "") -> list[str]:
    found: list[str] = []
    if field_name and is_secret_field(field_name) and isinstance(value, str):
        text = value.strip()
        if text and not looks_masked(text):
            found.append(text)
        return found
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(collect_secret_values(item, str(key)))
    elif isinstance(value, list):
        for item in value:
            found.extend(collect_secret_values(item))
    elif isinstance(value, str) and not looks_masked(value):
        for match in _SECRET_VALUE_RE.findall(value):
            text = match.strip()
            if text:
                found.append(text)
    return found


def strip_secret_values(value: Any, secrets: list[str]) -> Any:
    """Replace known secret strings so a copied value is not stored in full."""
    if not secrets:
        return value
    if isinstance(value, dict):
        return {key: strip_secret_values(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [strip_secret_values(item, secrets) for item in value]
    if isinstance(value, str):
        cleaned = value
        for secret in secrets:
            if secret and secret in cleaned:
                cleaned = cleaned.replace(secret, mask_secret(secret))
        return cleaned
    return value


def _environment_secret_values() -> list[str]:
    values: list[str] = []
    for name in _ENV_SECRET_NAMES:
        text = (os.environ.get(name) or "").strip()
        if len(text) >= 4:
            values.append(text)
            if name in ("DATABASE_URL", "ROARING_LION_DB_URL") and "://" in text:
                try:
                    parsed_url = urlsplit(text)
                    if parsed_url.password:
                        for pw_variant in (parsed_url.password, unquote(parsed_url.password)):
                            if len(pw_variant) >= 4:
                                values.append(pw_variant)
                except Exception:
                    pass
    token_id = (
        os.environ.get("ROARING_LION_MODAL_PROXY_TOKEN_ID") or os.environ.get("MODAL_PROXY_TOKEN_ID") or ""
    ).strip()
    token_secret = (
        os.environ.get("ROARING_LION_MODAL_PROXY_TOKEN_SECRET")
        or os.environ.get("MODAL_PROXY_TOKEN_SECRET")
        or ""
    ).strip()
    if token_id and token_secret:
        joined = f"{token_id}.{token_secret}"
        values.append(joined)
    for raw_api_source in (
        os.environ.get("KRAKEN_API_KEYS_JSON") or "",
        _read_optional_file(os.environ.get("KRAKEN_API_KEYS_FILE") or ""),
    ):
        if not raw_api_source.strip():
            continue
        try:
            parsed_keys = json.loads(raw_api_source)
        except Exception:
            continue
        if isinstance(parsed_keys, list):
            for entry in parsed_keys:
                if not isinstance(entry, dict):
                    continue
                for k_field in ("key", "secret"):
                    raw_k = str(entry.get(k_field) or "").strip()
                    if len(raw_k) >= 6:
                        values.append(raw_k)
    return values


def _read_optional_file(path_str: str) -> str:
    clean = path_str.strip()
    if not clean:
        return ""
    try:
        from pathlib import Path

        p = Path(clean)
        if p.is_file():
            return p.read_text(encoding="utf-8")
    except OSError:
        pass
    return ""


def invalidate_preference_secret_cache() -> None:
    """Force the next `stored_secret_values()` call to reload preference secrets from SQL."""
    global _PREF_SECRETS_CACHE_TS
    _PREF_SECRETS_CACHE_TS = 0.0


def stored_secret_values() -> list[str]:
    """Secret strings currently saved in desk preferences. Callers must not log them."""
    global _CACHED_PREFERENCE_SECRETS, _PREF_SECRETS_CACHE_TS
    now_mono = time.monotonic()
    # Bypass TTL if `get_session` was monkeypatched in fault-injection tests.
    use_cache = (
        get_session is _ORIG_GET_SESSION
        and _PREF_SECRETS_CACHE_TS > 0.0
        and (now_mono - _PREF_SECRETS_CACHE_TS) < _PREF_SECRETS_TTL_S
    )
    if use_cache:
        values = list(_CACHED_PREFERENCE_SECRETS)
    else:
        values = []
        try:
            with get_session() as db:
                rows = db.query(DeskPreferenceRecord).all()
                for row in rows:
                    try:
                        parsed = json.loads(row.value_json)
                    except Exception:
                        continue
                    values.extend(collect_secret_values(parsed, row.pref_key))
            _CACHED_PREFERENCE_SECRETS = list(values)
            _PREF_SECRETS_CACHE_TS = now_mono
        except Exception:
            values = list(_CACHED_PREFERENCE_SECRETS)
    values.extend(_environment_secret_values())
    # Longest first so a key is replaced before any substring of it.
    unique = sorted(set(values), key=len, reverse=True)
    return unique


_BINARY_MEDIA_PREFIXES = (
    "application/vnd.openxmlformats",
    "application/vnd.ms-excel",
    "application/octet-stream",
    "application/parquet",
    "application/x-parquet",
    "application/pdf",
    "application/zip",
    "image/",
    "audio/",
    "video/",
)


def is_binary_content_type(content_type: str) -> bool:
    lowered = (content_type or "").strip().lower()
    return any(lowered.startswith(p) for p in _BINARY_MEDIA_PREFIXES)


def scrub_text(text: str, secrets: list[str] | None = None) -> str:
    cleaned = str(text or "")
    for secret in secrets if secrets is not None else stored_secret_values():
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _SECRET_VALUE_RE.sub("[redacted]", cleaned)
    return cleaned


def scrub_response_body(body: bytes, content_type: str) -> bytes:
    if not body or is_binary_content_type(content_type):
        return body
    secrets = stored_secret_values()
    lowered = (content_type or "").lower()
    if "json" in lowered or body[:1] in (b"{", b"["):
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            parsed = None
        if parsed is not None:
            redacted = redact_secrets(parsed)
            dumped = json.dumps(redacted, default=str)
            return scrub_text(dumped, secrets).encode("utf-8")
    try:
        text = body.decode("utf-8")
    except Exception:
        return body
    scrubbed = scrub_text(text, secrets)
    if scrubbed == text:
        return body
    return scrubbed.encode("utf-8")
