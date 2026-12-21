"""Stamp a saved result with the engine revisions and the book it was built from.

A saved portfolio, optimizer run, or retro curve with no stamp, or with a stamp
that no longer matches, is out of date. It is not the current result.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.db.database import get_session
from app.db.models import ContractRecord
from app.engine.retro_market import RETRO_ENGINE_REV
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV


def book_fingerprint() -> str:
    """Identity of the deals a saved result was priced against.

    Programme id, version, status, loss file, and signed line. A later edit of
    any of those makes a saved result out of date.
    """
    with get_session() as db:
        rows = db.query(
            ContractRecord.programme_id,
            ContractRecord.version,
            ContractRecord.status,
            ContractRecord.sim_set_id,
            ContractRecord.signed_line,
        ).all()
    parts = sorted(
        f"{row.programme_id}|{row.version}|{row.status}|{row.sim_set_id}|{row.signed_line}"
        for row in rows
    )
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def stamp_result_context(document: dict[str, Any]) -> dict[str, Any]:
    document["solverEngineRev"] = SOLVER_ENGINE_REV
    document["retroEngineRev"] = RETRO_ENGINE_REV
    document["bookFingerprint"] = book_fingerprint()
    return document


def context_is_out_of_date(document: dict | None) -> bool:
    if not isinstance(document, dict):
        return True
    if document.get("solverEngineRev") != SOLVER_ENGINE_REV:
        return True
    if document.get("retroEngineRev") != RETRO_ENGINE_REV:
        return True
    fingerprint = document.get("bookFingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        return True
    return fingerprint != book_fingerprint()
