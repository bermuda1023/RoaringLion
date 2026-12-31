"""Database-backed desk & workbench preferences (replaces browser localStorage/sessionStorage)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.models.common import CamelModel
from app.services.secret_redaction import (
    collect_secret_values,
    invalidate_preference_secret_cache,
    is_secret_field,
    looks_masked,
    mask_secret,
    redact_preference,
    redact_secrets,
    restore_stored_secrets,
    stored_secret_values,
    strip_secret_values,
)


class PreferenceWrite(CamelModel):
    value: Any


class PreferenceOut(CamelModel):
    pref_key: str
    value: Any
    updated_at: datetime | None = None


# Screen layout only. These stay saved for the desk, and they are not audit events.
# Older rows already stored for them are left as they are.
DISPLAY_PREFERENCE_KEYS = frozenset({
    "nav-collapsed",
    "cms-layer-columns",
    "exposure-drawer-height",
    "exposure-pane-widths",
    "pinned-target-plan",
})


def _decode(raw: str) -> Any:
    try:
        return json.loads(raw)
    except Exception:
        return None


def _public_value(pref_key: str, value: Any) -> Any:
    return redact_preference(pref_key, value)


# Internal governance / validated-schema records stored in `desk_preferences` that MUST NEVER
# be read, overwritten, or deleted through the generic `/api/preferences` endpoint.
PROTECTED_SYSTEM_PREFERENCE_KEYS = frozenset({
    "cat_model_connections",
    "kraken_region_taxonomy_v1",
    "fund_assumptions",
    "cat-master-catalog",
})


def is_protected_system_preference(pref_key: str) -> bool:
    clean = (pref_key or "").strip().lower()
    return clean.startswith("kraken_license_") or clean in PROTECTED_SYSTEM_PREFERENCE_KEYS


def _assert_preference_key_permitted(pref_key: str) -> None:
    if is_protected_system_preference(pref_key):
        raise PermissionError(
            f"Preference key '{pref_key}' is a protected governance store and cannot be accessed via /api/preferences."
        )


def list_preferences() -> dict[str, Any]:
    with get_session() as db:
        rows = db.query(DeskPreferenceRecord).all()
        out: dict[str, Any] = {}
        for row in rows:
            if is_protected_system_preference(row.pref_key):
                continue
            out[row.pref_key] = _public_value(row.pref_key, _decode(row.value_json))
        return out


def get_preference(pref_key: str) -> PreferenceOut | None:
    clean = pref_key.strip()
    if not clean:
        return None
    _assert_preference_key_permitted(clean)
    return _read_preference(clean)


def read_governed_preference(pref_key: str) -> PreferenceOut | None:
    """Read a protected record for the service that owns it. Not for a route that takes the key from a caller."""
    clean = pref_key.strip()
    if not clean:
        return None
    return _read_preference(clean)


def _read_preference(clean: str) -> PreferenceOut | None:
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            return None
        return PreferenceOut(
            pref_key=row.pref_key,
            value=_public_value(row.pref_key, _decode(row.value_json)),
            updated_at=row.updated_at,
        )


def _stored_value(pref_key: str) -> Any:
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, pref_key)
        if row is None:
            return None
        return _decode(row.value_json)


def _audit_value(key: str, value: Any) -> Any:
    """A setting is stored as fields. A plain true/false or text keeps its key."""
    if value is None or isinstance(value, (dict, list)):
        return value
    return {key: value}


def save_preference(pref_key: str, value: Any) -> PreferenceOut:
    clean = pref_key.strip()
    if not clean:
        raise ValueError("Preference key is required")
    _assert_preference_key_permitted(clean)
    return _write_preference(clean, value)


def write_governed_preference(pref_key: str, value: Any) -> PreferenceOut:
    """Write a protected record for the service that owns it, after that service has validated the value."""
    clean = pref_key.strip()
    if not clean:
        raise ValueError("Preference key is required")
    return _write_preference(clean, value)


def _write_preference(clean: str, value: Any) -> PreferenceOut:
    from app.services.llm_router import AI_SETTINGS_PREF_KEY, save_ai_settings_preference

    if clean == AI_SETTINGS_PREF_KEY:
        saved = save_ai_settings_preference(value)
        return PreferenceOut(pref_key=clean, value=_public_value(clean, saved), updated_at=None)

    stored = _stored_value(clean)
    to_store = restore_stored_secrets(value, stored)
    if is_secret_field(clean) and isinstance(value, str) and isinstance(stored, str) and stored:
        incoming = value.strip()
        if looks_masked(incoming) or incoming == mask_secret(stored):
            to_store = stored
    own = set(collect_secret_values(stored, clean) if stored is not None else [])
    foreign = [secret for secret in stored_secret_values() if secret not in own]
    to_store = strip_secret_values(to_store, foreign)
    serialized = json.dumps(to_store)
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            row = DeskPreferenceRecord(pref_key=clean, value_json=serialized)
            db.add(row)
        else:
            row.value_json = serialized
        from app.services.audit_trail import record_settings_change
        from app.services.fund_assumptions import FUND_ASSUMPTIONS_PREF_KEY

        if clean != FUND_ASSUMPTIONS_PREF_KEY and clean not in DISPLAY_PREFERENCE_KEYS:
            summary = f"Setting {clean} saved"
            before_value = _audit_value(clean, redact_secrets(stored)) if stored is not None else None
            after_value = _audit_value(clean, redact_secrets(to_store))
            record_settings_change(
                db,
                summary=summary,
                before=before_value,
                after=after_value,
            )
        db.commit()
        db.refresh(row)
        invalidate_preference_secret_cache()
        return PreferenceOut(pref_key=row.pref_key, value=_public_value(row.pref_key, to_store), updated_at=row.updated_at)


def delete_preference(pref_key: str) -> bool:
    clean = pref_key.strip()
    if not clean:
        return False
    _assert_preference_key_permitted(clean)
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        invalidate_preference_secret_cache()
        return True
