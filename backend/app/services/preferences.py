"""Database-backed desk & workbench preferences (replaces browser localStorage/sessionStorage)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.models.common import CamelModel


class PreferenceWrite(CamelModel):
    value: Any


class PreferenceOut(CamelModel):
    pref_key: str
    value: Any
    updated_at: datetime | None = None


def list_preferences() -> dict[str, Any]:
    with get_session() as db:
        rows = db.query(DeskPreferenceRecord).all()
        out: dict[str, Any] = {}
        for row in rows:
            try:
                out[row.pref_key] = json.loads(row.value_json)
            except Exception:
                out[row.pref_key] = None
        return out


def get_preference(pref_key: str) -> PreferenceOut | None:
    clean = pref_key.strip()
    if not clean:
        return None
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            return None
        try:
            val = json.loads(row.value_json)
        except Exception:
            val = None
        return PreferenceOut(pref_key=row.pref_key, value=val, updated_at=row.updated_at)


def save_preference(pref_key: str, value: Any) -> PreferenceOut:
    clean = pref_key.strip()
    if not clean:
        raise ValueError("Preference key is required")
    serialized = json.dumps(value)
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            row = DeskPreferenceRecord(pref_key=clean, value_json=serialized)
            db.add(row)
        else:
            row.value_json = serialized
        db.commit()
        db.refresh(row)
        return PreferenceOut(pref_key=row.pref_key, value=value, updated_at=row.updated_at)


def delete_preference(pref_key: str) -> bool:
    clean = pref_key.strip()
    if not clean:
        return False
    with get_session() as db:
        row = db.get(DeskPreferenceRecord, clean)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True
