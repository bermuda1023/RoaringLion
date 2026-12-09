"""Phases 8 & 9: Fund Operations (Investors/Series NAV, Reserving, Cash Sub-Ledger), Slip Intake, Alerts, Access Hook."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.db.database import get_session
from app.db.models import (
    FundCashEntryRecord,
    FundEventReserveRecord,
    FundInvestorRecord,
    MarketMarkRecord,
)
from app.models.common import CamelModel


def check_permission(actor: str, action: str, resource: str) -> bool:
    """Single permission/approval hook (allows all by default; Phase 9 enforcement point)."""
    return True


class InvestorSeries(CamelModel):
    series_id: str
    investor_name: str
    share_class: str  # CLASS_A | CLASS_B | SIDE_POCKET
    amf_pct: float
    perf_fee_pct: float
    nav_m: float
    trapped_side_pocket_m: float = 0.0
    dealing_date: str = "2027-01-01"


class EventReserve(CamelModel):
    reserve_id: str
    event_name: str
    programme_id: str
    case_reserve_m: float
    ibnr_m: float
    total_reserve_m: float
    trapped_collateral_m: float
    updated_at: datetime


class CashEntry(CamelModel):
    entry_id: str
    entry_type: str  # PREMIUM_INSTALMENT | RIP_INVOICE | CLAIM_PAYMENT | COLLATERAL_RELEASE
    programme_id: str
    counterparty: str
    amount_m: float
    currency: str = "USD"
    due_date: str
    status: str = "SCHEDULED"


class MarketMark(CamelModel):
    instrument_id: str
    name: str
    instrument_type: str  # ILW | CAT_BOND
    region_peril: str
    indicative_spread_pct: float
    mark_price: float
    as_of_date: str


class SlipIntakeDraft(CamelModel):
    cedent_name: str
    programme_name: str
    limit_m: float
    attachment_m: float
    rol: float
    reinstatements: float
    hours_clause: int
    region_perils: list[str]
    extracted_from_excerpt: str
    requires_human_confirmation: bool = True


class FundOpsStore:
    """Database-backed Fund Operations store (investors, reserves, cash ledger, market marks)."""

    def __init__(self) -> None:
        self._seed_if_empty()

    def _seed_if_empty(self) -> None:
        with get_session() as db:
            if db.query(FundInvestorRecord).count() == 0:
                db.add_all(
                    [
                        FundInvestorRecord(
                            series_id="SER-A-2027",
                            investor_name="Nordic Pension Fund",
                            share_class="CLASS_A",
                            amf_pct=0.015,
                            perf_fee_pct=0.15,
                            nav_m=95.0,
                            trapped_side_pocket_m=4.5,
                            dealing_date="2027-01-01",
                        ),
                        FundInvestorRecord(
                            series_id="SER-B-2027",
                            investor_name="Endowment Alpha LP",
                            share_class="CLASS_B",
                            amf_pct=0.0125,
                            perf_fee_pct=0.125,
                            nav_m=65.0,
                            trapped_side_pocket_m=2.1,
                            dealing_date="2027-01-01",
                        ),
                    ]
                )
            if db.query(FundEventReserveRecord).count() == 0:
                db.add(
                    FundEventReserveRecord(
                        reserve_id="RES-2027-01",
                        event_name="Hurricane Milton (Development)",
                        programme_id="prog-farmers-us-27",
                        case_reserve_m=8.2,
                        ibnr_m=3.4,
                        total_reserve_m=11.6,
                        trapped_collateral_m=14.5,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
            if db.query(FundCashEntryRecord).count() == 0:
                db.add_all(
                    [
                        FundCashEntryRecord(
                            entry_id="CASH-01",
                            entry_type="PREMIUM_INSTALMENT",
                            programme_id="prog-farmers-us-27",
                            counterparty="Broker A",
                            amount_m=4.825,
                            currency="USD",
                            due_date="2027-01-15",
                            status="SETTLED",
                        ),
                        FundCashEntryRecord(
                            entry_id="CASH-02",
                            entry_type="PREMIUM_INSTALMENT",
                            programme_id="prog-farmers-us-27",
                            counterparty="Broker A",
                            amount_m=4.825,
                            currency="USD",
                            due_date="2027-04-15",
                            status="SCHEDULED",
                        ),
                        FundCashEntryRecord(
                            entry_id="CASH-03",
                            entry_type="COLLATERAL_RELEASE",
                            programme_id="prog-eurowind-27",
                            counterparty="Collateral Trust",
                            amount_m=30.0,
                            currency="USD",
                            due_date="2028-01-05",
                            status="SCHEDULED",
                        ),
                    ]
                )
            if db.query(MarketMarkRecord).count() == 0:
                db.add_all(
                    [
                        MarketMarkRecord(
                            instrument_id="MKT-ILW-FL50",
                            name="US FL Wind $50B Binary ILW",
                            instrument_type="ILW",
                            region_peril="US-FL-WS",
                            indicative_spread_pct=19.5,
                            mark_price=100.0,
                            as_of_date="2026-11-19",
                        ),
                        MarketMarkRecord(
                            instrument_id="MKT-CB-CAEQ",
                            name="Golden Gate Re 2027-1 Class A",
                            instrument_type="CAT_BOND",
                            region_peril="US-CA-EQ",
                            indicative_spread_pct=6.8,
                            mark_price=101.25,
                            as_of_date="2026-11-19",
                        ),
                    ]
                )
            db.commit()

    @property
    def investors(self) -> list[InvestorSeries]:
        with get_session() as db:
            rows = db.query(FundInvestorRecord).order_by(FundInvestorRecord.series_id.asc()).all()
            return [
                InvestorSeries(
                    series_id=r.series_id,
                    investor_name=r.investor_name,
                    share_class=r.share_class,
                    amf_pct=r.amf_pct,
                    perf_fee_pct=r.perf_fee_pct,
                    nav_m=r.nav_m,
                    trapped_side_pocket_m=r.trapped_side_pocket_m,
                    dealing_date=r.dealing_date,
                )
                for r in rows
            ]

    @property
    def reserves(self) -> list[EventReserve]:
        with get_session() as db:
            rows = db.query(FundEventReserveRecord).order_by(FundEventReserveRecord.reserve_id.asc()).all()
            return [
                EventReserve(
                    reserve_id=r.reserve_id,
                    event_name=r.event_name,
                    programme_id=r.programme_id,
                    case_reserve_m=r.case_reserve_m,
                    ibnr_m=r.ibnr_m,
                    total_reserve_m=r.total_reserve_m,
                    trapped_collateral_m=r.trapped_collateral_m,
                    updated_at=r.updated_at,
                )
                for r in rows
            ]

    @property
    def cash_entries(self) -> list[CashEntry]:
        with get_session() as db:
            rows = db.query(FundCashEntryRecord).order_by(FundCashEntryRecord.entry_id.asc()).all()
            return [
                CashEntry(
                    entry_id=r.entry_id,
                    entry_type=r.entry_type,
                    programme_id=r.programme_id,
                    counterparty=r.counterparty,
                    amount_m=r.amount_m,
                    currency=r.currency,
                    due_date=r.due_date,
                    status=r.status,
                )
                for r in rows
            ]

    @property
    def market_marks(self) -> list[MarketMark]:
        with get_session() as db:
            rows = db.query(MarketMarkRecord).order_by(MarketMarkRecord.instrument_id.asc()).all()
            return [
                MarketMark(
                    instrument_id=r.instrument_id,
                    name=r.name,
                    instrument_type=r.instrument_type,
                    region_peril=r.region_peril,
                    indicative_spread_pct=r.indicative_spread_pct,
                    mark_price=r.mark_price,
                    as_of_date=r.as_of_date,
                )
                for r in rows
            ]

    def parse_slip_text(self, raw_text: str) -> SlipIntakeDraft:
        """Extract draft reinsurance terms from a broker slip / submission text for human confirmation."""
        lim_m = re.search(r"(\d+(?:\.\d+)?)\s*m\s*(?:xs|x/s|excess)", raw_text, re.I)
        att_m = re.search(r"(?:xs|x/s|excess(?:\s+of)?)\s*\$?(\d+(?:\.\d+)?)\s*m", raw_text, re.I)
        rol_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*rol", raw_text, re.I)
        hrs_m = re.search(r"(\d+)\s*(?:hours|hrs)", raw_text, re.I)
        ced_m = re.search(r"(?:cedent|reinsured)\s*[:\-]\s*([^\n,;]+)", raw_text, re.I)

        rps = []
        if re.search(r"\bFL\b|florida", raw_text, re.I):
            rps.append("US-FL-WS")
        if re.search(r"\bTX\b|texas", raw_text, re.I):
            rps.append("US-TX-WS")
        if re.search(r"\bCA\b|california", raw_text, re.I):
            rps.append("US-CA-EQ")
        if not rps:
            rps = ["US-FL-WS"]

        return SlipIntakeDraft(
            cedent_name=ced_m.group(1).strip() if ced_m else "Parsed Cedent (Confirm)",
            programme_name="Extracted Cat XL Slip Draft",
            limit_m=float(lim_m.group(1)) if lim_m else 25.0,
            attachment_m=float(att_m.group(1)) if att_m else 75.0,
            rol=round(float(rol_m.group(1)) / 100.0, 4) if rol_m else 0.18,
            reinstatements=1.0,
            hours_clause=int(hrs_m.group(1)) if hrs_m else 72,
            region_perils=rps,
            extracted_from_excerpt=raw_text[:240],
            requires_human_confirmation=True,
        )
