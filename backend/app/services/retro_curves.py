"""Persist the retro market chart on a book.

Saving this document does not create contracts, change programme status, or bind
a deal. Those still go through the existing confirm path (retro-apply with
confirmed=true, or POST /api/programmes/{id}/bind).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from pydantic import Field

from app.db.database import get_session
from app.db.models import BookRetroCurveRecord
from app.engine.optimizer import RetroMarketPoint
from app.engine.retro_market import DEFAULT_CURVES, RETRO_ENGINE_REV
from app.models.common import CamelModel
from app.services.optimizer_dispatch import SOLVER_ENGINE_REV
from app.services.result_context import book_fingerprint

UNL_BOOK_ID = "fund-main-j27"


class BookRetroCurvesWrite(CamelModel):
    aggregate: list[RetroMarketPoint] = Field(default_factory=list)
    occurrence: list[RetroMarketPoint] = Field(default_factory=list)


class BookRetroCurves(CamelModel):
    book_id: str
    aggregate: list[RetroMarketPoint]
    occurrence: list[RetroMarketPoint]
    out_of_date: bool = False


def _fallback(structure: str) -> list[RetroMarketPoint]:
    return [RetroMarketPoint(lol_pct=lol, rol_pct=rol) for lol, rol in DEFAULT_CURVES[structure]]


def _normalize(points: list[RetroMarketPoint], structure: str) -> list[RetroMarketPoint]:
    clean = [RetroMarketPoint(lol_pct=p.lol_pct, rol_pct=p.rol_pct) for p in points][:6]
    if len(clean) < 2:
        clean = _fallback(structure)
    clean.sort(key=lambda p: (p.lol_pct, p.rol_pct))
    return clean


def _document(book_id: str, aggregate: list[RetroMarketPoint], occurrence: list[RetroMarketPoint]) -> BookRetroCurves:
    return BookRetroCurves(
        book_id=book_id,
        aggregate=_normalize(aggregate, "AGGREGATE"),
        occurrence=_normalize(occurrence, "OCCURRENCE"),
    )


def _from_row(rec: BookRetroCurveRecord) -> BookRetroCurves:
    raw = json.loads(rec.curves_json or "{}")
    aggregate = [RetroMarketPoint.model_validate(p) for p in raw.get("aggregate") or []]
    occurrence = [RetroMarketPoint.model_validate(p) for p in raw.get("occurrence") or []]
    document = _document(rec.book_id, aggregate, occurrence)
    current = (
        raw.get("solverEngineRev") == SOLVER_ENGINE_REV
        and raw.get("retroEngineRev") == RETRO_ENGINE_REV
        and raw.get("bookFingerprint") == book_fingerprint()
    )
    return document.model_copy(update={"out_of_date": not current})


def load_book_retro_curves(book_id: str) -> BookRetroCurves:
    with get_session() as db:
        rec = db.get(BookRetroCurveRecord, book_id)
        if rec is None:
            return _document(book_id, [], [])
        return _from_row(rec)


def save_book_retro_curves(book_id: str, body: BookRetroCurvesWrite) -> BookRetroCurves:
    """Store the chart for this book. Does not touch contracts."""
    saved = _document(book_id, body.aggregate, body.occurrence)
    payload = json.dumps(
        {
            "aggregate": [p.model_dump(by_alias=True) for p in saved.aggregate],
            "occurrence": [p.model_dump(by_alias=True) for p in saved.occurrence],
            "solverEngineRev": SOLVER_ENGINE_REV,
            "retroEngineRev": RETRO_ENGINE_REV,
            "bookFingerprint": book_fingerprint(),
        }
    )
    with get_session() as db:
        rec = db.get(BookRetroCurveRecord, book_id)
        if rec is None:
            rec = BookRetroCurveRecord(
                book_id=book_id,
                curves_json=payload,
                updated_at=datetime.now(timezone.utc),
            )
            db.add(rec)
        else:
            rec.curves_json = payload
            rec.updated_at = datetime.now(timezone.utc)
        db.commit()
    return saved
