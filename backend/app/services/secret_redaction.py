"""Keep stored secrets out of API responses and stop masked writes from replacing them.

Field names that look like credentials are masked wherever they appear in JSON.
A later preference that stores a password, token, or key is covered by the same
rule. Values that are already masks are left alone.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_SECRET_VALUE_RE = re.compile(
    r"(?i)bearer\s+\S+|\b(?:sk-|xai-|AIza|wk-|ws-)[A-Za-z0-9_\-]{6,}"
)
_MASK_MARKERS = ("…", "...", "••••", "****", "[redacted]")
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
        "token",
        "accesstoken",
        "refreshtoken",
        "privatekey",
        "authorization",
        "credential",
        "credentials",
    }:
        return True
    if norm.endswith("apikey") or norm.endswith("password") or norm.endswith("secret"):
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
    if len(text) <= 8:
        return "••••"
    return f"{text[:4]}…{text[-4:]}"


def looks_masked(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    if text in {"••••", "[redacted]"}:
        return True
    return any(marker in text for marker in _MASK_MARKERS)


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


def collect_secret_values(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if is_secret_field(str(key)) and isinstance(item, str):
                text = item.strip()
                if len(text) >= 8 and not looks_masked(text):
                    found.append(text)
            else:
                found.extend(collect_secret_values(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(collect_secret_values(item))
    return found


def stored_secret_values() -> list[str]:
    """Secret strings currently saved in desk preferences. Callers must not log them."""
    values: list[str] = []
    try:
        with get_session() as db:
            rows = db.query(DeskPreferenceRecord).all()
            for row in rows:
                try:
                    parsed = json.loads(row.value_json)
                except Exception:
                    continue
                values.extend(collect_secret_values(parsed))
    except Exception:
        return []
    # Longest first so a key is replaced before any substring of it.
    unique = sorted(set(values), key=len, reverse=True)
    return unique


def scrub_text(text: str, secrets: list[str] | None = None) -> str:
    cleaned = str(text or "")
    for secret in secrets if secrets is not None else stored_secret_values():
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _SECRET_VALUE_RE.sub("[redacted]", cleaned)
    return cleaned


def scrub_response_body(body: bytes, content_type: str) -> bytes:
    if not body:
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
