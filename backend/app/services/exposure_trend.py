"""Persist yearly exposure and the trend basis for one programme.

An empty programme stays empty. Nothing here invents sample years.
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from app.db.database import get_session
from app.db.models import ExposureTrendSettingRecord, YearlyExposureFactorRecord
from app.engine.burn_cost import ExposureTrendBasis
from app.models.common import CamelModel

_BASES = {"NONE", "TIV", "PREMIUM", "POLICY_COUNT", "COMBINED", "CUSTOM"}


class ExposureTrendRow(CamelModel):
    year: int = Field(ge=1900, le=2100)
    policy_count: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    premium_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tiv_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    custom_factor: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    currency: str = Field(default="USD", max_length=8)
    source_filename: str = Field(default="", max_length=300)
    source_document: str = Field(default="", max_length=260)
    source_page: str = Field(default="", max_length=80)
    source_snippet: str = Field(default="", max_length=2000)


class ExposureTrendDocument(CamelModel):
    programme_id: str
    exposure_trend_basis: ExposureTrendBasis = "NONE"
    trend_reference_year: int | None = Field(default=None, ge=1900, le=2100)
    rows: list[ExposureTrendRow] = Field(default_factory=list)


class ExposureTrendSaveRequest(CamelModel):
    programme_id: str
    mode: Literal["replace", "merge"] = "replace"
    exposure_trend_basis: ExposureTrendBasis | None = None
    trend_reference_year: int | None = Field(default=None, ge=1900, le=2100)
    rows: list[ExposureTrendRow] = Field(default_factory=list, max_length=200)


def _basis(raw: str | None) -> ExposureTrendBasis:
    if raw in _BASES:
        return raw  # type: ignore[return-value]
    return "NONE"


def _dedupe(rows: list[ExposureTrendRow]) -> list[ExposureTrendRow]:
    by_year: dict[int, ExposureTrendRow] = {}
    for row in rows:
        by_year[row.year] = row
    return [by_year[year] for year in sorted(by_year)]


def _to_row(record: YearlyExposureFactorRecord) -> ExposureTrendRow:
    return ExposureTrendRow(
        year=record.year,
        policy_count=record.policy_count,
        premium_m=record.premium_m,
        tiv_m=record.tiv_m,
        custom_factor=record.custom_factor,
        currency=(record.currency or "USD")[:8],
        source_filename=record.source_filename or "",
        source_document=record.source_document or "",
        source_page=record.source_page or "",
        source_snippet=record.source_snippet or "",
    )


def _new_record(programme_id: str, row: ExposureTrendRow) -> YearlyExposureFactorRecord:
    return YearlyExposureFactorRecord(
        factor_id=f"exp-{uuid.uuid4().hex[:12]}",
        programme_id=programme_id,
        year=row.year,
        policy_count=row.policy_count,
        premium_m=row.premium_m,
        tiv_m=row.tiv_m,
        custom_factor=row.custom_factor,
        currency=(row.currency or "USD")[:8] or "USD",
        source_filename=(row.source_filename or "")[:300],
        source_document=(row.source_document or "")[:260],
        source_page=(row.source_page or "")[:80],
        source_snippet=(row.source_snippet or "")[:2000],
    )


def _fill_missing(current: YearlyExposureFactorRecord, incoming: ExposureTrendRow) -> None:
    """Merge keeps a stored metric when the incoming year omits it."""
    if incoming.policy_count is not None:
        current.policy_count = incoming.policy_count
    if incoming.premium_m is not None:
        current.premium_m = incoming.premium_m
    if incoming.tiv_m is not None:
        current.tiv_m = incoming.tiv_m
    if incoming.custom_factor is not None:
        current.custom_factor = incoming.custom_factor
    if incoming.currency:
        current.currency = incoming.currency[:8]
    if incoming.source_filename:
        current.source_filename = incoming.source_filename[:300]
    if incoming.source_document:
        current.source_document = incoming.source_document[:260]
    if incoming.source_page:
        current.source_page = incoming.source_page[:80]
    if incoming.source_snippet:
        current.source_snippet = incoming.source_snippet[:2000]


def load_exposure_trend(programme_id: str) -> ExposureTrendDocument:
    with get_session() as db:
        factors = (
            db.query(YearlyExposureFactorRecord)
            .filter(YearlyExposureFactorRecord.programme_id == programme_id)
            .order_by(YearlyExposureFactorRecord.year.asc())
            .all()
        )
        setting = db.get(ExposureTrendSettingRecord, programme_id)
        rows = [_to_row(row) for row in factors]
        basis = _basis(setting.basis if setting else None)
        reference = setting.reference_year if setting else None
    return ExposureTrendDocument(
        programme_id=programme_id,
        exposure_trend_basis=basis,
        trend_reference_year=reference,
        rows=rows,
    )


def save_exposure_trend(req: ExposureTrendSaveRequest) -> ExposureTrendDocument:
    """Replace the programme's years, or upsert by year without deleting the rest."""
    programme_id = req.programme_id
    incoming = _dedupe(req.rows)
    with get_session() as db:
        stored = (
            db.query(YearlyExposureFactorRecord)
            .filter(YearlyExposureFactorRecord.programme_id == programme_id)
            .all()
        )
        before_years = [
            {"year": row.year, "custom_factor": row.custom_factor, "premium_m": row.premium_m, "tiv_m": row.tiv_m}
            for row in stored
        ]
        by_year = {row.year: row for row in stored}
        setting = db.get(ExposureTrendSettingRecord, programme_id)
        if req.mode == "replace":
            for row in stored:
                db.delete(row)
            db.flush()
            for item in incoming:
                db.add(_new_record(programme_id, item))
            basis = _basis(req.exposure_trend_basis)
            reference = req.trend_reference_year
        else:
            for item in incoming:
                current = by_year.get(item.year)
                if current is None:
                    db.add(_new_record(programme_id, item))
                else:
                    _fill_missing(current, item)
            basis = _basis(req.exposure_trend_basis) if req.exposure_trend_basis is not None else _basis(
                setting.basis if setting else None
            )
            reference = req.trend_reference_year if req.trend_reference_year is not None else (
                setting.reference_year if setting else None
            )
        if setting is None:
            db.add(
                ExposureTrendSettingRecord(
                    programme_id=programme_id,
                    basis=basis,
                    reference_year=reference,
                )
            )
        else:
            setting.basis = basis
            setting.reference_year = reference
        from app.services.audit_trail import record_settings_change

        record_settings_change(
            db,
            summary="Exposure trend saved",
            programme_id=programme_id,
            before={"years": before_years},
            after={
                "basis": basis,
                "reference_year": reference,
                "years": [item.model_dump() for item in incoming],
            },
            run_type="EXPOSURE_TREND",
        )
        db.commit()
    return load_exposure_trend(programme_id)


def clear_exposure_trend(programme_id: str) -> None:
    """Test helper. Removes stored years and the trend setting for one programme."""
    with get_session() as db:
        db.query(YearlyExposureFactorRecord).filter(YearlyExposureFactorRecord.programme_id == programme_id).delete()
        db.query(ExposureTrendSettingRecord).filter(ExposureTrendSettingRecord.programme_id == programme_id).delete()
        db.commit()
