"""Fund yield, fee, and technical pricing assumptions.

One saved document. A missing document means every rate is 0%. A missing
technical-pricing key on an older document means those rates are 0% and have
not been saved. A failure to read the document is an error. Investor-series
fees in fund operations are a different record and are not these assumptions.
"""

from __future__ import annotations

import json
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass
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

_PRICING_FIELDS = (
    ("target_return_on_capital", "targetReturnOnCapital"),
    ("brokerage_pct", "brokeragePct"),
    ("fronting_and_tax_pct", "frontingAndTaxPct"),
    ("operating_expense_pct", "operatingExpensePct"),
    ("margin_pct", "marginPct"),
)

UNSET_TECHNICAL_NOTE = (
    "Target return, fronting and tax, operating expense, and margin are not set. "
    "This is not a full technical price."
)


class FundAssumptionsReadError(RuntimeError):
    """The saved assumptions could not be read. Callers must not treat this as 0%."""


class FundAssumptionRates(CamelModel):
    """Rates as fractions. 0.045 means 4.5%."""

    collateral_yield_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    management_fee_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    performance_fee_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    performance_hurdle_pct: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    target_return_on_capital: float = Field(default=0.0, ge=0, le=2, allow_inf_nan=False)
    brokerage_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    fronting_and_tax_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    operating_expense_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    margin_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)


class FundAssumptionChange(CamelModel):
    change_id: str
    changed_at: str
    entered_name: str = ""
    actor_address: str | None = None
    actor_label: str = "not recorded"
    name_unverified: bool = False
    name_note: str = "No name was entered."
    collateral_yield_pct: float
    management_fee_pct: float
    performance_fee_pct: float
    performance_hurdle_pct: float
    target_return_on_capital: float | None = None
    brokerage_pct: float | None = None
    fronting_and_tax_pct: float | None = None
    operating_expense_pct: float | None = None
    margin_pct: float | None = None


class FundAssumptionsOut(FundAssumptionRates):
    source: Literal["default", "saved"]
    net_yield_pct: float
    technical_assumptions_saved: bool = False
    history: list[FundAssumptionChange] = Field(default_factory=list)


class FundAssumptionsSave(FundAssumptionRates):
    entered_name: str = ""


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


def _pricing_values(raw: dict) -> dict[str, float] | None:
    """Saved technical rates, or None when this document has not stored them.

    A partial set is unreadable. It is not filled with 0%.
    """
    found: dict[str, float] = {}
    for snake, camel in _PRICING_FIELDS:
        if camel in raw or snake in raw:
            found[snake] = raw[camel] if camel in raw else raw[snake]
    if not found:
        return None
    if len(found) != len(_PRICING_FIELDS):
        raise FundAssumptionsReadError("Saved fund assumptions could not be read")
    return found


def _parse_saved(raw_text: str) -> tuple[FundAssumptionRates, bool]:
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise FundAssumptionsReadError("Saved fund assumptions could not be read") from exc
    if not isinstance(raw, dict):
        raise FundAssumptionsReadError("Saved fund assumptions could not be read")
    pricing = _pricing_values(raw)
    try:
        rates = FundAssumptionRates(
            collateral_yield_pct=raw.get("collateralYieldPct", raw.get("collateral_yield_pct", 0.0)),
            management_fee_pct=raw.get("managementFeePct", raw.get("management_fee_pct", 0.0)),
            performance_fee_pct=raw.get("performanceFeePct", raw.get("performance_fee_pct", 0.0)),
            performance_hurdle_pct=raw.get("performanceHurdlePct", raw.get("performance_hurdle_pct", 0.0)),
            **(pricing or {}),
        )
    except Exception as exc:
        raise FundAssumptionsReadError("Saved fund assumptions could not be read") from exc
    return rates, pricing is not None


def _dump_rates(rates: FundAssumptionRates, *, include_pricing: bool) -> str:
    data = json.loads(rates.model_dump_json(by_alias=True))
    if not include_pricing:
        for _, camel in _PRICING_FIELDS:
            data.pop(camel, None)
    return json.dumps(data)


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
            history = [_fund_change_out(row) for row in history_rows]
            if rec is None or not (rec.value_json or "").strip():
                rates = _zero_rates()
                source: Literal["default", "saved"] = "default"
                technical_saved = False
            else:
                rates, technical_saved = _parse_saved(rec.value_json)
                source = "saved"
    except FundAssumptionsReadError:
        raise
    except Exception as exc:
        raise FundAssumptionsReadError("Fund assumptions could not be read") from exc
    return FundAssumptionsOut(
        **rates.model_dump(),
        source=source,
        net_yield_pct=net_yield_pct(rates),
        technical_assumptions_saved=technical_saved,
        history=history,
    )


def _fund_change_out(row: FundAssumptionChangeRecord) -> FundAssumptionChange:
    from app.services.audit_trail import actor_display

    name, label, unverified, note = actor_display(row.entered_name, None, None, address=row.actor_address)
    return FundAssumptionChange(
        change_id=row.change_id,
        changed_at=_iso(row.changed_at),
        entered_name=name or "",
        actor_address=row.actor_address,
        actor_label=label,
        name_unverified=unverified,
        name_note=note,
        collateral_yield_pct=row.collateral_yield_pct,
        management_fee_pct=row.management_fee_pct,
        performance_fee_pct=row.performance_fee_pct,
        performance_hurdle_pct=row.performance_hurdle_pct,
        target_return_on_capital=row.target_return_on_capital,
        brokerage_pct=row.brokerage_pct,
        fronting_and_tax_pct=row.fronting_and_tax_pct,
        operating_expense_pct=row.operating_expense_pct,
        margin_pct=row.margin_pct,
    )


def save_fund_assumptions(body: FundAssumptionsSave) -> FundAssumptionsOut:
    from app.services.actor_identity import (
        ActorNameError,
        current_identity,
        validate_actor_name,
        verified_actor_name,
    )

    ident = current_identity()
    # A signed-in caller is recorded under the signed-in name. A name typed into the form never replaces it.
    name = verified_actor_name(ident)
    if name is None:
        try:
            name = validate_actor_name(body.entered_name)
        except ActorNameError as exc:
            raise ValueError(str(exc)) from exc
        if name is None and ident is not None and not ident.system_job:
            name = ident.name
    address = None if ident is None or ident.system_job else ident.address
    name = name or ""
    current = load_fund_assumptions()
    explicit = set(body.model_fields_set)
    pricing_explicit = all(snake in explicit for snake, _camel in _PRICING_FIELDS)
    include_pricing = pricing_explicit or current.technical_assumptions_saved
    rates = FundAssumptionRates(
        collateral_yield_pct=body.collateral_yield_pct,
        management_fee_pct=body.management_fee_pct,
        performance_fee_pct=body.performance_fee_pct,
        performance_hurdle_pct=body.performance_hurdle_pct,
        target_return_on_capital=(
            body.target_return_on_capital if pricing_explicit else current.target_return_on_capital
        ),
        brokerage_pct=body.brokerage_pct if pricing_explicit else current.brokerage_pct,
        fronting_and_tax_pct=body.fronting_and_tax_pct if pricing_explicit else current.fronting_and_tax_pct,
        operating_expense_pct=body.operating_expense_pct if pricing_explicit else current.operating_expense_pct,
        margin_pct=body.margin_pct if pricing_explicit else current.margin_pct,
    )
    payload = _dump_rates(rates, include_pricing=include_pricing)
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
                    actor_address=address,
                    collateral_yield_pct=rates.collateral_yield_pct,
                    management_fee_pct=rates.management_fee_pct,
                    performance_fee_pct=rates.performance_fee_pct,
                    performance_hurdle_pct=rates.performance_hurdle_pct,
                    target_return_on_capital=rates.target_return_on_capital if include_pricing else None,
                    brokerage_pct=rates.brokerage_pct if include_pricing else None,
                    fronting_and_tax_pct=rates.fronting_and_tax_pct if include_pricing else None,
                    operating_expense_pct=rates.operating_expense_pct if include_pricing else None,
                    margin_pct=rates.margin_pct if include_pricing else None,
                )
            )
            db.commit()
    except FundAssumptionsReadError:
        raise
    except Exception as exc:
        raise FundAssumptionsReadError("Fund assumptions could not be saved") from exc
    from app.services.calc_cache import mark_results_stale

    mark_results_stale()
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


@dataclass(frozen=True)
class TechnicalPricingContext:
    """Central technical-pricing rates. `saved` is false until those keys are stored."""

    target_return_on_capital: float
    brokerage_pct: float
    fronting_and_tax_pct: float
    operating_expense_pct: float
    margin_pct: float
    saved: bool

    def record(self) -> dict[str, float | bool]:
        return {
            "targetReturnOnCapital": self.target_return_on_capital,
            "brokeragePct": self.brokerage_pct,
            "frontingAndTaxPct": self.fronting_and_tax_pct,
            "operatingExpensePct": self.operating_expense_pct,
            "marginPct": self.margin_pct,
            "saved": self.saved,
        }


_TECHNICAL_CTX: ContextVar[TechnicalPricingContext | None] = ContextVar("technical_pricing_context", default=None)


def technical_context_from_assumptions(saved: FundAssumptionsOut) -> TechnicalPricingContext:
    return TechnicalPricingContext(
        target_return_on_capital=float(saved.target_return_on_capital),
        brokerage_pct=float(saved.brokerage_pct),
        fronting_and_tax_pct=float(saved.fronting_and_tax_pct),
        operating_expense_pct=float(saved.operating_expense_pct),
        margin_pct=float(saved.margin_pct),
        saved=bool(saved.technical_assumptions_saved),
    )


def technical_pricing_context() -> TechnicalPricingContext:
    """Bound rates for this calculation, otherwise the saved document.

    A read failure raises. It does not become 0%.
    """
    current = _TECHNICAL_CTX.get()
    if current is not None:
        return current
    return technical_context_from_assumptions(load_fund_assumptions())


def bind_technical_pricing_context(ctx: TechnicalPricingContext) -> Token:
    return _TECHNICAL_CTX.set(ctx)


def reset_technical_pricing_context(token: Token) -> None:
    _TECHNICAL_CTX.reset(token)


def technical_context_from_payload(payload: dict) -> TechnicalPricingContext:
    """Rates captured on the API. A missing block is an error, not 0%."""
    raw = payload.get("technicalPricingAssumptions")
    if not isinstance(raw, dict) or "saved" not in raw:
        raise FundAssumptionsReadError("Technical pricing assumptions were not on the calculation")
    try:
        return TechnicalPricingContext(
            target_return_on_capital=float(raw["targetReturnOnCapital"]),
            brokerage_pct=float(raw["brokeragePct"]),
            fronting_and_tax_pct=float(raw["frontingAndTaxPct"]),
            operating_expense_pct=float(raw["operatingExpensePct"]),
            margin_pct=float(raw["marginPct"]),
            saved=bool(raw["saved"]),
        )
    except Exception as exc:
        raise FundAssumptionsReadError("Technical pricing assumptions were not on the calculation") from exc


def resolve_technical_brokerage(stored: float | None, central: float) -> tuple[float, Literal["deal", "central"]]:
    """A brokerage stored on the deal or layer wins. Central applies only when it is absent."""
    if stored is None:
        return float(central), "central"
    value = float(stored)
    if value != value or value < 0.0:
        return 0.0, "deal"
    return min(value, 0.9), "deal"


def _annotate_technical_price(
    priced,
    *,
    target_return_on_capital: float,
    brokerage: float,
    fronting_and_tax_pct: float,
    operating_expense_pct: float,
    margin_pct: float,
    brokerage_source: Literal["deal", "central", "request"],
    saved: bool,
    unset: bool,
):
    from app.engine.pricing_periods_fx import TechnicalAssumptionUse

    return priced.model_copy(
        update={
            "assumptions_unset": unset,
            "note": UNSET_TECHNICAL_NOTE if unset else None,
            "technical_assumptions": TechnicalAssumptionUse(
                target_return_on_capital=target_return_on_capital,
                brokerage_pct=brokerage,
                fronting_and_tax_pct=fronting_and_tax_pct,
                operating_expense_pct=operating_expense_pct,
                margin_pct=margin_pct,
                brokerage_source=brokerage_source,
                saved=saved,
            ),
        }
    )


def price_technical_request(req):
    """Fill omitted technical rates from settings. An explicit rate stays a one-off.

    A read failure raises. Unset settings do not paint the result as a full technical price.
    """
    from app.engine.pricing_periods_fx import TechnicalPricingRequest, compute_technical_pricing

    if not isinstance(req, TechnicalPricingRequest):
        req = TechnicalPricingRequest.model_validate(req)
    ctx = technical_pricing_context()
    fields = set(req.model_fields_set)
    mapping = {
        "target_return_on_capital": ctx.target_return_on_capital,
        "brokerage_pct": ctx.brokerage_pct,
        "fronting_and_tax_pct": ctx.fronting_and_tax_pct,
        "operating_expense_pct": ctx.operating_expense_pct,
        "margin_pct": ctx.margin_pct,
    }
    updates = {field: value for field, value in mapping.items() if field not in fields}
    filled = req.model_copy(update=updates) if updates else req
    load_keys = {"target_return_on_capital", "fronting_and_tax_pct", "operating_expense_pct", "margin_pct"}
    unset = not ctx.saved and not load_keys <= fields
    source: Literal["deal", "central", "request"] = "request" if "brokerage_pct" in fields else "central"
    priced = compute_technical_pricing(filled)
    return _annotate_technical_price(
        priced,
        target_return_on_capital=filled.target_return_on_capital,
        brokerage=filled.brokerage_pct,
        fronting_and_tax_pct=filled.fronting_and_tax_pct,
        operating_expense_pct=filled.operating_expense_pct,
        margin_pct=filled.margin_pct,
        brokerage_source=source,
        saved=ctx.saved,
        unset=unset,
    )


def price_for_deal(
    *,
    expected_loss_m: float,
    allocated_capital_m: float,
    limit_m: float,
    expected_rip_m: float,
    expected_rip_ratio: float | None,
    quoted_rol_pct: float | None,
    deal_brokerage: float | None,
):
    """Technical price for one layer. Stored deal brokerage wins over the central brokerage."""
    from app.engine.pricing_periods_fx import TechnicalPricingRequest, compute_technical_pricing

    ctx = technical_pricing_context()
    brokerage, source = resolve_technical_brokerage(deal_brokerage, ctx.brokerage_pct)
    req = TechnicalPricingRequest(
        expected_loss_m=expected_loss_m,
        allocated_capital_m=allocated_capital_m,
        limit_m=limit_m,
        expected_rip_m=expected_rip_m,
        expected_rip_ratio=expected_rip_ratio,
        quoted_rol_pct=quoted_rol_pct,
        target_return_on_capital=ctx.target_return_on_capital,
        brokerage_pct=brokerage,
        fronting_and_tax_pct=ctx.fronting_and_tax_pct,
        operating_expense_pct=ctx.operating_expense_pct,
        margin_pct=ctx.margin_pct,
    )
    priced = compute_technical_pricing(req)
    return _annotate_technical_price(
        priced,
        target_return_on_capital=ctx.target_return_on_capital,
        brokerage=brokerage,
        fronting_and_tax_pct=ctx.fronting_and_tax_pct,
        operating_expense_pct=ctx.operating_expense_pct,
        margin_pct=ctx.margin_pct,
        brokerage_source=source,
        saved=ctx.saved,
        unset=not ctx.saved,
    )


def technical_result_is_out_of_date(recorded: Any, current: TechnicalPricingContext) -> bool:
    """A priced result with no recorded technical rates, or different ones, is out of date."""
    if not isinstance(recorded, dict):
        return True
    try:
        saved_flag = recorded["saved"]
        compared = TechnicalPricingContext(
            target_return_on_capital=float(recorded["targetReturnOnCapital"]),
            brokerage_pct=float(recorded["brokeragePct"]),
            fronting_and_tax_pct=float(recorded["frontingAndTaxPct"]),
            operating_expense_pct=float(recorded["operatingExpensePct"]),
            margin_pct=float(recorded["marginPct"]),
            saved=bool(saved_flag),
        )
    except Exception:
        return True
    if compared.saved != current.saved:
        return True
    return any(
        abs(getattr(compared, name) - getattr(current, name)) > 1e-9
        for name in (
            "target_return_on_capital",
            "brokerage_pct",
            "fronting_and_tax_pct",
            "operating_expense_pct",
            "margin_pct",
        )
    )
