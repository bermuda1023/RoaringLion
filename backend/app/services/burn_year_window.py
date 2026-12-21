"""Persist the burn Start Year and End Year for one programme.

An unsaved programme has no row. The client then defaults End Year to the
current calendar year and Start Year to the earliest actual event year.
"""

from __future__ import annotations

from datetime import date

from pydantic import Field, model_validator

from app.db.database import get_session
from app.db.models import BurnYearWindowRecord
from app.models.common import CamelModel


class BurnYearWindowDocument(CamelModel):
    programme_id: str
    saved: bool = False
    start_year: int | None = Field(default=None, ge=1900, le=2100)
    end_year: int | None = Field(default=None, ge=1900, le=2100)
    annual_severity_trend: float | None = Field(default=None, ge=-0.5, le=1)
    credibility_weight_burn: float | None = Field(default=None, ge=0, le=1)


class BurnYearWindowSaveRequest(CamelModel):
    programme_id: str
    start_year: int = Field(ge=1900, le=2100)
    end_year: int = Field(ge=1900, le=2100)
    annual_severity_trend: float | None = Field(default=None, ge=-0.5, le=1)
    credibility_weight_burn: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _order(self):
        if self.end_year < self.start_year:
            raise ValueError("endYear must be >= startYear")
        return self


def default_burn_window(event_years: list[int], today: date | None = None) -> tuple[int, int]:
    """End year is the calendar year. Start year is the earliest real event.

    No events means both years are the calendar year. A future-only event keeps
    a one-year window on that event so the range stays valid.
    """
    end_year = (today or date.today()).year
    years = [year for year in event_years if isinstance(year, int) and 1900 <= year <= 2100]
    if not years:
        return end_year, end_year
    start_year = min(years)
    if start_year > end_year:
        return start_year, start_year
    return start_year, end_year


def _document(programme_id: str, row: BurnYearWindowRecord | None) -> BurnYearWindowDocument:
    if row is None:
        return BurnYearWindowDocument(programme_id=programme_id, saved=False)
    return BurnYearWindowDocument(
        programme_id=programme_id,
        saved=True,
        start_year=row.start_year,
        end_year=row.end_year,
        annual_severity_trend=row.annual_severity_trend,
        credibility_weight_burn=row.credibility_weight_burn,
    )


def load_burn_year_window(programme_id: str) -> BurnYearWindowDocument:
    with get_session() as db:
        row = db.get(BurnYearWindowRecord, programme_id)
        return _document(programme_id, row)


def save_burn_year_window(req: BurnYearWindowSaveRequest) -> BurnYearWindowDocument:
    with get_session() as db:
        row = db.get(BurnYearWindowRecord, req.programme_id)
        before = None
        if row is not None:
            before = {
                "start_year": row.start_year,
                "end_year": row.end_year,
                "annual_severity_trend": row.annual_severity_trend,
                "credibility_weight_burn": row.credibility_weight_burn,
            }
        if row is None:
            row = BurnYearWindowRecord(
                programme_id=req.programme_id,
                start_year=req.start_year,
                end_year=req.end_year,
                annual_severity_trend=req.annual_severity_trend,
                credibility_weight_burn=req.credibility_weight_burn,
            )
            db.add(row)
        else:
            row.start_year = req.start_year
            row.end_year = req.end_year
            row.annual_severity_trend = req.annual_severity_trend
            row.credibility_weight_burn = req.credibility_weight_burn
        from app.services.audit_trail import record_settings_change

        record_settings_change(
            db,
            summary="Burn year window saved",
            programme_id=req.programme_id,
            before=before,
            after={
                "start_year": req.start_year,
                "end_year": req.end_year,
                "annual_severity_trend": req.annual_severity_trend,
                "credibility_weight_burn": req.credibility_weight_burn,
            },
            run_type="EXPOSURE_TREND",
        )
        db.commit()
        db.refresh(row)
        saved = _document(req.programme_id, row)
    return saved


def clear_burn_year_window(programme_id: str) -> None:
    """Test helper. Removes a saved window so the programme is unsaved again."""
    with get_session() as db:
        db.query(BurnYearWindowRecord).filter(BurnYearWindowRecord.programme_id == programme_id).delete()
        db.commit()
