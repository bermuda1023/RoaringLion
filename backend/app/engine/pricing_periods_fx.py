"""Phase 7: Technical Pricing Formula, Seasonal Risk-Period Earning, Multi-Currency FX Tables, and Model Change Analysis."""

from __future__ import annotations

from typing import Literal

import numpy as np

from pydantic import Field

from app.engine.sim_generator import YeltTable, rp_keys_for
from app.engine.slice_runner import evaluate_programme_dag
from app.models.common import CamelModel
from app.models.domain import ProgrammeDeal
from app.models.enums import NodeType, ViewOfRisk
from app.services.lineage import LineageRegistry


class TechnicalPricingRequest(CamelModel):
    expected_loss_m: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    allocated_capital_m: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    limit_m: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    expected_rip_m: float = Field(default=0.0, ge=0, le=1_000_000, allow_inf_nan=False)
    expected_rip_ratio: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    # Omitted rates are filled from fund settings. These defaults are 0% and are not a price.
    target_return_on_capital: float = Field(default=0.0, ge=0, le=2, allow_inf_nan=False)
    brokerage_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    fronting_and_tax_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    operating_expense_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    margin_pct: float = Field(default=0.0, ge=0, le=0.9, allow_inf_nan=False)
    quoted_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)


class TechnicalAssumptionUse(CamelModel):
    """Rates that produced one technical price. Fractions. Brokerage may be the deal's."""

    target_return_on_capital: float
    brokerage_pct: float
    fronting_and_tax_pct: float
    operating_expense_pct: float
    margin_pct: float
    brokerage_source: Literal["deal", "central", "request"]
    saved: bool


class TechnicalPricingResponse(CamelModel):
    technical_premium_m: float
    technical_rol_pct: float
    walk_away_rol_pct: float
    rate_adequacy_pct: float | None = None
    components_m: dict[str, float]
    assumptions_unset: bool = False
    note: str | None = None
    technical_assumptions: TechnicalAssumptionUse | None = None


def _premium_load_denominator(expense_ratio: float) -> float:
    denom = 1.0 - expense_ratio
    if denom <= 1e-9:
        raise ValueError(
            "Brokerage, fronting, expenses, and margin use the whole premium, so a technical premium cannot be loaded."
        )
    return denom


def _rip_premium_ratio(req: TechnicalPricingRequest) -> float:
    """RIP as a fraction of deposit premium, independent of quote when `expected_rip_ratio` is supplied.

    Reinstatement premium is proportional to the deposit being solved. When the caller
    passes `expected_rip_ratio` (expected reinstated limit fraction * rip_rate from the
    DAG), unquoted layers still receive exact reinstatement credit. Otherwise falls back
    to `expected_rip_m / quoted_premium` when both a quoted rate and limit are known.
    """
    if req.expected_rip_ratio is not None:
        return max(0.0, float(req.expected_rip_ratio))
    if req.expected_rip_m <= 1e-12 or req.quoted_rol_pct is None or req.limit_m <= 1e-12:
        return 0.0
    quoted = req.limit_m * float(req.quoted_rol_pct) / 100.0
    if quoted <= 1e-12:
        return 0.0
    return max(0.0, req.expected_rip_m / quoted)


def _loaded_premium(numerator: float, expense_denom: float, rip_ratio: float) -> float:
    denom = expense_denom + rip_ratio
    if denom <= 1e-9:
        raise ValueError(
            "Brokerage, fronting, expenses, and margin use the whole premium, so a technical premium cannot be loaded."
        )
    return numerator / denom


def compute_technical_pricing(req: TechnicalPricingRequest) -> TechnicalPricingResponse:
    """Technical premium solves P = (EL + capital charge) / (expense load + RIP ratio).

    RIP ratio is expected reinstatement premium divided by the quoted premium, so the
    credit stays proportional to the premium being solved.
    """
    cap_charge = req.allocated_capital_m * req.target_return_on_capital
    expense_ratio = req.brokerage_pct + req.fronting_and_tax_pct + req.operating_expense_pct + req.margin_pct
    expense_denom = _premium_load_denominator(expense_ratio)
    walk_denom = _premium_load_denominator(expense_ratio - req.margin_pct)
    rip_ratio = _rip_premium_ratio(req)
    tech_prem = _loaded_premium(req.expected_loss_m + cap_charge, expense_denom, rip_ratio)
    walk_away_prem = _loaded_premium(req.expected_loss_m + cap_charge * 0.75, walk_denom, rip_ratio)
    tech_rol = (tech_prem / req.limit_m) * 100.0 if req.limit_m > 0 else 0.0
    walk_rol = (walk_away_prem / req.limit_m) * 100.0 if req.limit_m > 0 else 0.0
    adequacy = (req.quoted_rol_pct / tech_rol) * 100.0 if (req.quoted_rol_pct is not None and tech_rol > 1e-6) else None
    rip_credit = rip_ratio * tech_prem

    return TechnicalPricingResponse(
        technical_premium_m=round(tech_prem, 4),
        technical_rol_pct=round(tech_rol, 3),
        walk_away_rol_pct=round(walk_rol, 3),
        rate_adequacy_pct=round(adequacy, 2) if adequacy is not None else None,
        components_m={
            "expectedLoss": round(req.expected_loss_m, 4),
            "allocatedCapital": round(req.allocated_capital_m, 4),
            "capitalCharge": round(cap_charge, 4),
            "lessExpectedRip": round(-rip_credit, 4),
            "expensesAndMargin": round(tech_prem * expense_ratio, 4),
        },
    )


class SeasonalEarningResponse(CamelModel):
    region_peril_key: str
    as_of_day_of_year: int
    earned_risk_pct: float
    unearned_risk_pct: float
    pro_rata_time_pct: float
    monthly_risk_pattern_pct: list[float]


def compute_seasonal_earning(yelt: YeltTable, region_peril_key: str, as_of_day: int) -> SeasonalEarningResponse:
    """Compute seasonal risk-earned % directly from simulation-set day_of_year loss distribution."""
    key_u = (region_peril_key or "ALL").strip().upper()
    if key_u == "ALL":
        mask = np.ones(len(yelt.losses), dtype=bool)
    else:
        yelt_keys = rp_keys_for(yelt)
        key_to_id = {str(k).strip().upper(): idx for idx, k in enumerate(yelt_keys)}
        if key_u not in key_to_id:
            raise ValueError(f"Unknown region-peril: {region_peril_key}")
        mask = yelt.rp_ids == key_to_id[key_u]

    days = yelt.day_of_year[mask]
    losses = yelt.losses[mask]
    total = float(losses.sum())
    if total <= 0.0:
        return SeasonalEarningResponse(
            region_peril_key=region_peril_key,
            as_of_day_of_year=as_of_day,
            earned_risk_pct=round((as_of_day / 365.0) * 100.0, 2),
            unearned_risk_pct=round(((365 - as_of_day) / 365.0) * 100.0, 2),
            pro_rata_time_pct=round((as_of_day / 365.0) * 100.0, 2),
            monthly_risk_pattern_pct=[8.33] * 12,
        )

    earned = float(losses[days <= as_of_day].sum()) / total * 100.0
    monthly = []
    for m in range(12):
        d0, d1 = m * 30 + 1, (m + 1) * 30 if m < 11 else 365
        monthly.append(round(float(losses[(days >= d0) & (days <= d1)].sum()) / total * 100.0, 2))

    return SeasonalEarningResponse(
        region_peril_key=region_peril_key,
        as_of_day_of_year=as_of_day,
        earned_risk_pct=round(earned, 2),
        unearned_risk_pct=round(100.0 - earned, 2),
        pro_rata_time_pct=round((as_of_day / 365.0) * 100.0, 2),
        monthly_risk_pattern_pct=monthly,
    )


class FxRateTable(CamelModel):
    profile_id: str
    as_of_date: str
    base_currency: str = "USD"
    rates_to_base: dict[str, float]  # e.g. EUR: 1.09, GBP: 1.27, JPY: 0.0067


DEFAULT_FX_TABLES: dict[str, FxRateTable] = {
    "FX-2027-PLAN": FxRateTable(
        profile_id="FX-2027-PLAN",
        as_of_date="2027-01-01",
        base_currency="USD",
        rates_to_base={
            "USD": 1.0,
            "EUR": 1.09,
            "GBP": 1.27,
            "JPY": 0.0067,
            "AUD": 0.66,
            "CAD": 0.73,
            "CHF": 1.13,
            "NZD": 0.60,
            "BMD": 1.0,
        },
    ),
}


def fx_rate_between(from_ccy: str, to_ccy: str, profile_id: str = "FX-2027-PLAN") -> float:
    """Return exact conversion multiplier from `from_ccy` into `to_ccy` using the named FX profile."""
    src = (from_ccy or "USD").strip().upper()
    dst = (to_ccy or "USD").strip().upper()
    if src == dst:
        return 1.0
    tbl = DEFAULT_FX_TABLES.get(profile_id)
    if not tbl:
        raise ValueError(f"Unknown FX profile: {profile_id}")
    if src not in tbl.rates_to_base or dst not in tbl.rates_to_base:
        raise ValueError(f"Currency pair {src}/{dst} missing from FX profile {profile_id}")
    return float(tbl.rates_to_base[src]) / float(tbl.rates_to_base[dst])


def convert_currency(amount: float, from_ccy: str, to_ccy: str, profile_id: str = "FX-2027-PLAN") -> dict:
    tbl = DEFAULT_FX_TABLES.get(profile_id)
    if not tbl:
        raise ValueError(f"Unknown FX profile: {profile_id}")
    effective_rate = fx_rate_between(from_ccy, to_ccy, profile_id=profile_id)
    converted = amount * effective_rate
    return {
        "amount": round(converted, 4),
        "fromCurrency": from_ccy,
        "toCurrency": to_ccy,
        "effectiveRate": round(effective_rate, 6),
        "profileId": profile_id,
        "asOfDate": tbl.as_of_date,
    }


def compare_model_versions(
    programme: ProgrammeDeal,
    old_yelt: YeltTable,
    new_yelt: YeltTable,
    view: ViewOfRisk = ViewOfRisk.ADJUSTED,
) -> dict:
    """Re-run a programme under old vs new SimSet and report per-layer EL & TVaR movement."""
    r_old, _ = evaluate_programme_dag(programme, old_yelt, LineageRegistry(persist=False), views=[view])
    r_new, _ = evaluate_programme_dag(programme, new_yelt, LineageRegistry(persist=False), views=[view])
    old_map = {m.node_id: m for m in r_old.views[view.value]}
    new_map = {m.node_id: m for m in r_new.views[view.value]}

    diffs = []
    for nid, om in old_map.items():
        nm = new_map[nid]
        if om.node_type in (NodeType.OCC_XL, NodeType.AGG_XL, NodeType.QUOTA_SHARE, NodeType.AGG_QUOTA_SHARE, NodeType.SURPLUS_SHARE):
            pct = ((nm.el - om.el) / om.el) * 100.0 if om.el > 1e-9 else 0.0
            diffs.append({
                "nodeId": nid,
                "label": om.node_label,
                "oldEl": om.el,
                "newEl": nm.el,
                "deltaEl": round(nm.el - om.el, 4),
                "deltaPct": round(pct, 2),
            })
    return {
        "programmeId": programme.programme_id,
        "oldSimSetId": old_yelt.sim_set_id,
        "newSimSetId": new_yelt.sim_set_id,
        "view": view.value,
        "layerMovements": diffs,
    }
