"""Industry PCS catalogue.

The table ``industry_pcs_events`` ships empty. A later download of about two
decades of PCS events and their industry losses is loaded by calling
``replace_industry_pcs_catalogue``. The burn path never writes that table and
never invents a PCS id.

Lookup seam for an omitted PCS id: ``match_industry_pcs``. It returns a row
only when one catalogue event has the same normalized name and the same year.
An empty catalogue, no hit, or more than one hit returns None.
"""

from __future__ import annotations

import re

from pydantic import Field

from app.db.database import get_session
from app.db.models import IndustryPcsEventRecord
from app.models.common import CamelModel

_PCS_ID_MAX = 40


def normalize_event_name(name: str) -> str:
    """Case-fold and collapse punctuation so a name match is exact, not fuzzy."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).strip()


def normalize_pcs_id(raw: str | None) -> str:
    """Compare PCS ids by case and internal whitespace. Blank stays blank."""
    return re.sub(r"\s+", " ", (raw or "").strip()).casefold()


class IndustryPcsEvent(CamelModel):
    pcs_id: str = Field(min_length=1, max_length=_PCS_ID_MAX)
    event_name: str = Field(min_length=1, max_length=180)
    year: int = Field(ge=1900, le=2100)
    region: str | None = Field(default=None, max_length=40)
    peril: str | None = Field(default=None, max_length=8)
    industry_loss_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)


def _to_event(row: IndustryPcsEventRecord) -> IndustryPcsEvent:
    return IndustryPcsEvent(
        pcs_id=row.pcs_id,
        event_name=row.event_name,
        year=row.year,
        region=row.region,
        peril=row.peril,
        industry_loss_m=row.industry_loss_m,
    )


def industry_pcs_count() -> int:
    """How many catalogue rows are stored. Zero until the download is loaded."""
    with get_session() as db:
        return int(db.query(IndustryPcsEventRecord).count())


def list_industry_pcs_catalogue() -> list[IndustryPcsEvent]:
    """Read the catalogue. This does not load location or exposure tables."""
    with get_session() as db:
        rows = (
            db.query(IndustryPcsEventRecord)
            .order_by(IndustryPcsEventRecord.year, IndustryPcsEventRecord.pcs_id)
            .all()
        )
        return [_to_event(row) for row in rows]


def match_industry_pcs(event_name: str, year: int) -> IndustryPcsEvent | None:
    """Deterministic name-and-year lookup. Never invents a PCS id.

    Returns the single catalogue row whose normalized event name and year
    match. An empty catalogue, no row, or two rows returns None.
    """
    name_key = normalize_event_name(event_name)
    if not name_key:
        return None
    with get_session() as db:
        rows = (
            db.query(IndustryPcsEventRecord)
            .filter(
                IndustryPcsEventRecord.year == year,
                IndustryPcsEventRecord.name_key == name_key,
            )
            .limit(2)
            .all()
        )
        if len(rows) != 1:
            return None
        return _to_event(rows[0])


def replace_industry_pcs_catalogue(events: list[IndustryPcsEvent]) -> int:
    """Replace the industry PCS catalogue.

    This is the load seam for the later download. Nothing calls it at startup,
    so the catalogue ships empty. Duplicate PCS ids are rejected.
    """
    seen: set[str] = set()
    pending: list[IndustryPcsEventRecord] = []
    for ev in events:
        pcs_id = ev.pcs_id.strip()
        if not pcs_id:
            raise ValueError("Industry PCS catalogue row is missing a PCS id")
        if len(pcs_id) > _PCS_ID_MAX:
            raise ValueError("PCS id must be 40 characters or fewer")
        folded = normalize_pcs_id(pcs_id)
        if folded in seen:
            raise ValueError(f"Duplicate PCS id in catalogue load: {pcs_id}")
        seen.add(folded)
        event_name = ev.event_name.strip()
        if not event_name:
            raise ValueError(f"PCS {pcs_id} is missing an event name")
        name_key = normalize_event_name(event_name)
        if not name_key:
            raise ValueError(f"PCS {pcs_id} is missing an event name")
        pending.append(
            IndustryPcsEventRecord(
                pcs_id=pcs_id,
                event_name=event_name,
                name_key=name_key,
                year=ev.year,
                region=(ev.region or "").strip().upper() or None,
                peril=(ev.peril or "").strip().upper() or None,
                industry_loss_m=ev.industry_loss_m,
            )
        )
    with get_session() as db:
        db.query(IndustryPcsEventRecord).delete()
        db.add_all(pending)
        db.commit()
    return len(pending)
