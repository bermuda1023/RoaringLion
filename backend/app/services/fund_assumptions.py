"""Fund yield and fee assumptions.

One saved document. A missing document means every rate is 0%. A failure to
read the document is an error. Investor-series fees in fund operations are a
different record and are not these assumptions.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import Field

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord, FundAssumptionChangeRecord
from app.models.common import CamelModel

FUND_ASSUMPTIONS_PREF_KEY = "fund_assumptions"

_RATE_FIELDS = (
    "collateral_yield_pct",
    "management_fee_pct",
    "performance_fee_pct",
    "performance_hurdle_pct",
)


class FundAssumptionsReadError(RuntimeError):
    """The saved assumptions could not be read. Callers must not treat this as 0%."""


class FundAssumptionRates(CamelModel):
    """Rates as fractions. 0.045 means 4.5%."""

    collateral_yield_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    management_fee_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    performance_fee_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    performance_hurdle_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)


class FundAssumptionChange(CamelModel):
    change_id: str
    changed_at: str
    entered_name: str
    name_unverified: bool = True
    name_note: str = "Name entered, unverified. There is no login."
    collateral_yield_pct: float
    management_fee_pct: float
    performance_fee_pct: float
    performance_hurdle_pct: float


class FundAssumptionsOut(FundAssumptionRates):
    source: Literal["default", "saved"]
    net_yield_pct: float
    history: list[FundAssumptionChange] = Field(default_factory=list)


class FundAssumptionsSave(FundAssumptionRates):
    entered_name: str = Field(min_length=1, max_length=120)


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _zero_rates() -> FundAssumptionRates:
    return FundAssumptionRates()


def net_yield_pct(rates: FundAssumptionRates) -> float:
    return float(rates.collateral_yield_pct) - float(rates.management_fee_pct)


def assumptions_fingerprint(rates: FundAssumptionRates) -> str:
    return "|".join(f"{getattr(rates, name):.10f}" for name in _RATE_FIELDS)


def _parse_saved(raw_text: str) -> FundAssumptionRates:
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise FundAssumptionsReadError("Saved fund assumptions could not be read") from exc
    if not isinstance(raw, dict):
        raise FundAssumptionsReadError("Saved fund assumptions could not be read")
    try:
        return FundAssumptionRates(
            collateral_yield_pct=raw.get("collateralYieldPct", raw.get("collateral_yield_pct", 0.0)),
            management_fee_pct=raw.get("managementFeePct", raw.get("management_fee_pct", 0.0)),
            performance_fee_pct=raw.get("performanceFeePct", raw.get("performance_fee_pct", 0.0)),
            performance_hurdle_pct=raw.get("performanceHurdlePct", raw.get("performance_hurdle_pct", 0.0)),
        )
    except Exception as exc:
        raise FundAssumptionsReadError("Saved fund assumptions could not be read") from exc


def load_fund_assumptions() -> FundAssumptionsOut:
    """Return saved rates, or zeros when nothing has been saved.

    A database or parse failure raises FundAssumptionsReadError.
    """
    try:
        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, FUND_ASSUMPTIONS_PREF_KEY)
            history_rows = (
                db.query(FundAssumptionChangeRecord)
                .order_by(FundAssumptionChangeRecord.changed_at.desc(), FundAssumptionChangeRecord.change_id.desc())
                .all()
            )
            history = [
                FundAssumptionChange(
                    change_id=row.change_id,
                    changed_at=_iso(row.changed_at),
                    entered_name=row.entered_name,
                    collateral_yield_pct=row.collateral_yield_pct,
                    management_fee_pct=row.management_fee_pct,
                    performance_fee_pct=row.performance_fee_pct,
                    performance_hurdle_pct=row.performance_hurdle_pct,
                )
                for row in history_rows
            ]
            if rec is None or not (rec.value_json or "").strip():
                rates = _zero_rates()
                source: Literal["default", "saved"] = "default"
            else:
                rates = _parse_saved(rec.value_json)
                source = "saved"
    except FundAssumptionsReadError:
        raise
    except Exception as exc:
        raise FundAssumptionsReadError("Fund assumptions could not be read") from exc
    return FundAssumptionsOut(
        **rates.model_dump(),
        source=source,
        net_yield_pct=net_yield_pct(rates),
        history=history,
    )


def save_fund_assumptions(body: FundAssumptionsSave) -> FundAssumptionsOut:
    name = body.entered_name.strip()
    if not name:
        raise ValueError("Enter the name to record with this change")
    rates = FundAssumptionRates(
        collateral_yield_pct=body.collateral_yield_pct,
        management_fee_pct=body.management_fee_pct,
        performance_fee_pct=body.performance_fee_pct,
        performance_hurdle_pct=body.performance_hurdle_pct,
    )
    payload = rates.model_dump_json(by_alias=True)
    now = datetime.now(timezone.utc)
    try:
        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, FUND_ASSUMPTIONS_PREF_KEY)
            if rec is None:
                db.add(DeskPreferenceRecord(pref_key=FUND_ASSUMPTIONS_PREF_KEY, value_json=payload))
            else:
                rec.value_json = payload
            db.add(
                FundAssumptionChangeRecord(
                    change_id="fac-" + uuid.uuid4().hex[:12],
                    changed_at=now,
                    entered_name=name[:120],
                    collateral_yield_pct=rates.collateral_yield_pct,
                    management_fee_pct=rates.management_fee_pct,
                    performance_fee_pct=rates.performance_fee_pct,
                    performance_hurdle_pct=rates.performance_hurdle_pct,
                )
            )
            db.commit()
    except Exception as exc:
        raise FundAssumptionsReadError("Fund assumptions could not be saved") from exc
    return load_fund_assumptions()


def rates_record(rates: FundAssumptionRates | FundAssumptionsOut) -> dict[str, float]:
    return {name: float(getattr(rates, name)) for name in _RATE_FIELDS}


def result_is_out_of_date(recorded: Any, current: FundAssumptionRates) -> bool:
    """A result with no recorded assumptions, or different ones, is out of date."""
    if not isinstance(recorded, dict):
        return True
    try:
        saved = FundAssumptionRates(
            collateral_yield_pct=recorded.get("collateralYieldPct", recorded.get("collateral_yield_pct")),
            management_fee_pct=recorded.get("managementFeePct", recorded.get("management_fee_pct")),
            performance_fee_pct=recorded.get("performanceFeePct", recorded.get("performance_fee_pct")),
            performance_hurdle_pct=recorded.get("performanceHurdlePct", recorded.get("performance_hurdle_pct")),
        )
    except Exception:
        return True
    return assumptions_fingerprint(saved) != assumptions_fingerprint(current)


def apply_retro_assumptions(req: Any) -> Any:
    """Fill omitted retro rates from the saved assumptions. An explicit value stays a one-off."""
    saved = load_fund_assumptions()
    updates: dict[str, float] = {}
    mapping = {
        "collateral_yield_pct": saved.collateral_yield_pct,
        "amf_pct": saved.management_fee_pct,
        "perf_fee_pct": saved.performance_fee_pct,
        "perf_hurdle_pct": saved.performance_hurdle_pct,
    }
    fields = getattr(req, "model_fields_set", set())
    for field, value in mapping.items():
        if field not in fields:
            updates[field] = value
    if not updates:
        return req
    return req.model_copy(update=updates)


def apply_optimizer_assumptions(req: Any) -> Any:
    """Fill omitted optimizer rates from the saved assumptions.

    Optimizer rates are percents: 4.5 means 4.5%. Saved settings are fractions.
    """
    saved = load_fund_assumptions()
    updates: dict[str, float] = {}
    mapping = {
        "collateral_yield_pct": saved.collateral_yield_pct * 100.0,
        "management_fee_pct": saved.management_fee_pct * 100.0,
        "performance_fee_pct": saved.performance_fee_pct * 100.0,
        "performance_hurdle_pct": saved.performance_hurdle_pct * 100.0,
    }
    fields = getattr(req, "model_fields_set", set())
    for field, value in mapping.items():
        if field not in fields:
            updates[field] = value
    filled = req.model_copy(update=updates) if updates else req
    return filled


def optimizer_assumption_record(req: Any) -> dict[str, float]:
    """Fractions recorded on a result. Optimizer request rates are percents."""
    return {
        "collateralYieldPct": float(getattr(req, "collateral_yield_pct", 0.0) or 0.0) / 100.0,
        "managementFeePct": float(getattr(req, "management_fee_pct", 0.0) or 0.0) / 100.0,
        "performanceFeePct": float(getattr(req, "performance_fee_pct", 0.0) or 0.0) / 100.0,
        "performanceHurdlePct": float(getattr(req, "performance_hurdle_pct", 0.0) or 0.0) / 100.0,
    }


def rollup_rate_kwargs() -> dict[str, float]:
    saved = load_fund_assumptions()
    return {
        "collateral_yield_pct": saved.collateral_yield_pct,
        "management_fee_pct": saved.management_fee_pct,
        "performance_fee_pct": saved.performance_fee_pct,
        "performance_hurdle_pct": saved.performance_hurdle_pct,
    }
