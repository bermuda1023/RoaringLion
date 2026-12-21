"""Store the portfolio the optimizer Portfolio tab shows.

The solve still happens where it always did. This module only copies the winning
point into the application database after that result is back on the API host.
It does not run the solver, and it does not read the location table.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy.exc import IntegrityError

from app.db.database import get_session
from app.db.models import OptimizerPortfolioResultRecord
from app.models.common import CamelModel
from app.services.fund_assumptions import load_fund_assumptions, result_is_out_of_date
from app.services.result_context import context_is_out_of_date, stamp_result_context

_log = logging.getLogger(__name__)

_OBJECTIVE_LABELS: dict[str, str] = {
    "MAX_EXPECTED_PROFIT": "Expected return",
    "MAX_RETURN_ON_COLLATERAL": "Return on collateral",
    "MAX_RETURN_ON_TVAR_100": "Profit / 1-in-100 TVaR",
    "MAX_RETURN_ON_TVAR_250": "Profit / 1-in-250 TVaR",
    "MAX_RETURN_ON_TVAR_1000": "Profit / 1-in-1000 TVaR",
    "MIN_TVAR_250": "Min 1-in-250 TVaR",
    "MAX_RISK_ADJUSTED_RETURN": "Profit − λ × TVaR",
    "MAX_RETURN_ON_STD_DEV": "Sharpe",
}


class StoredPortfolioSummary(CamelModel):
    result_id: str
    saved_at: str
    label: str
    objective: str
    point_index: int
    status: str
    expected_profit_m: float
    tvar_250_m: float
    mean_roc_pct: float
    out_of_date: bool = False
    fund_assumptions: dict | None = None


class StoredPortfolioDetail(StoredPortfolioSummary):
    """One stored point, in the shape the Portfolio tab already draws."""

    point: dict[str, Any]


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _label(objective: str, point_index: int) -> str:
    name = _OBJECTIVE_LABELS.get(objective, objective or "Portfolio")
    return f"{name} · point {point_index + 1}"[:120]


def _freshness(payload_json: str) -> tuple[bool, dict | None]:
    current = load_fund_assumptions()
    try:
        point = json.loads(payload_json or "{}")
    except json.JSONDecodeError:
        return True, None
    recorded = point.get("fundAssumptions") if isinstance(point, dict) else None
    stale = result_is_out_of_date(recorded, current) or context_is_out_of_date(point if isinstance(point, dict) else None)
    return stale, recorded if isinstance(recorded, dict) else None


def _summary(rec: OptimizerPortfolioResultRecord, *, out_of_date: bool = False, fund_assumptions: dict | None = None) -> StoredPortfolioSummary:
    saved_at = rec.saved_at
    if saved_at.tzinfo is None:
        saved_at = saved_at.replace(tzinfo=timezone.utc)
    return StoredPortfolioSummary(
        result_id=rec.result_id,
        saved_at=_iso(saved_at),
        label=rec.label,
        objective=rec.objective,
        point_index=rec.point_index,
        status=rec.status,
        expected_profit_m=rec.expected_profit_m,
        tvar_250_m=rec.tvar_250_m,
        mean_roc_pct=rec.mean_roc_pct,
        out_of_date=out_of_date,
        fund_assumptions=fund_assumptions,
    )


def point_document(point: Any) -> dict[str, Any] | None:
    """Copy the fields the Portfolio tab draws. Loss vectors are not on this point."""
    layers = getattr(point, "layers", None) or []
    if not layers:
        return None
    metrics = getattr(point, "metrics", None)
    if metrics is None:
        return None
    expected = _finite(getattr(metrics, "expected_profit_m", None))
    tvar = _finite(getattr(metrics, "tvar_250_m", None))
    roc = _finite(getattr(metrics, "mean_roc_pct", None))
    if expected is None or tvar is None or roc is None:
        return None
    dumped = point.model_dump(mode="json", by_alias=True)
    return {
        "pointIndex": dumped["pointIndex"],
        "targetTvar250M": dumped["targetTvar250M"],
        "status": dumped["status"],
        "solver": dumped["solver"],
        "metrics": dumped["metrics"],
        "layers": dumped["layers"],
        "constraints": [],
        "returnPeriodContributions": dumped.get("returnPeriodContributions") or [],
    }


def store_point(*, objective: str, point: dict[str, Any]) -> StoredPortfolioSummary | None:
    """Insert the point. The same point is the row already stored."""
    try:
        payload = json.dumps(point, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        _log.warning("Optimizer portfolio was not stored because a figure was not finite")
        return None
    digest = hashlib.sha256(f"{objective}\n{payload}".encode()).hexdigest()
    metrics = point.get("metrics") or {}
    expected = _finite(metrics.get("expectedProfitM"))
    tvar = _finite(metrics.get("tvar250M"))
    roc = _finite(metrics.get("meanRocPct"))
    if expected is None or tvar is None or roc is None:
        return None
    point_index = int(point.get("pointIndex") or 0)
    status = str(point.get("status") or "")[:40]
    label = _label(objective, point_index)

    existing = _by_hash(digest)
    if existing is not None:
        return existing

    result_id = "pfl-" + uuid.uuid4().hex[:12]
    saved_at = datetime.now(timezone.utc)
    with get_session() as db:
        db.add(
            OptimizerPortfolioResultRecord(
                result_id=result_id,
                saved_at=saved_at,
                label=label,
                objective=objective[:40],
                content_hash=digest,
                point_index=point_index,
                status=status,
                expected_profit_m=expected,
                tvar_250_m=tvar,
                mean_roc_pct=roc,
                payload_json=payload,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raced = _by_hash(digest)
            if raced is not None:
                return raced
            raise
    stored = _by_hash(digest)
    return stored


def _by_hash(content_hash: str) -> StoredPortfolioSummary | None:
    with get_session() as db:
        rec = (
            db.query(OptimizerPortfolioResultRecord)
            .filter(OptimizerPortfolioResultRecord.content_hash == content_hash)
            .one_or_none()
        )
        return _summary(rec) if rec is not None else None


def store_explored_portfolio(req: Any, result: Any) -> StoredPortfolioSummary | None:
    """Copy the recommended frontier point. Nothing is recomputed."""
    frontier = getattr(result, "frontier", None) or []
    if not frontier:
        return None
    idx = int(getattr(result, "recommended_index", 0) or 0)
    if idx < 0 or idx >= len(frontier):
        idx = 0
    document = point_document(frontier[idx])
    if document is None:
        return None
    recorded = getattr(result, "fund_assumptions", None)
    if isinstance(recorded, dict):
        document["fundAssumptions"] = recorded
    stamp_result_context(document)
    objective = str(getattr(req, "objective", "") or "")
    return store_point(objective=objective, point=document)


def remember_explored_portfolio(req: Any, result: Any) -> str | None:
    """Write the winning point from the API process. A failure does not hide the solve.

    Call this only after the result is back on the API host. The Modal worker
    must not call it: that process has no lasting database.
    """
    try:
        stored = store_explored_portfolio(req, result)
    except Exception:
        _log.exception("Could not store the optimizer portfolio")
        return None
    return stored.result_id if stored is not None else None


def list_portfolio_results() -> list[StoredPortfolioSummary]:
    """Headlines only. The layer rows stay in the payload until one portfolio is opened."""
    with get_session() as db:
        rows = (
            db.query(
                OptimizerPortfolioResultRecord.result_id,
                OptimizerPortfolioResultRecord.saved_at,
                OptimizerPortfolioResultRecord.label,
                OptimizerPortfolioResultRecord.objective,
                OptimizerPortfolioResultRecord.point_index,
                OptimizerPortfolioResultRecord.status,
                OptimizerPortfolioResultRecord.expected_profit_m,
                OptimizerPortfolioResultRecord.tvar_250_m,
                OptimizerPortfolioResultRecord.mean_roc_pct,
            )
            .order_by(
                OptimizerPortfolioResultRecord.saved_at.desc(),
                OptimizerPortfolioResultRecord.result_id.desc(),
            )
            .all()
        )
        payloads = {
            rec.result_id: rec.payload_json
            for rec in db.query(
                OptimizerPortfolioResultRecord.result_id,
                OptimizerPortfolioResultRecord.payload_json,
            ).all()
        }
        out: list[StoredPortfolioSummary] = []
        for row in rows:
            saved_at = row.saved_at
            if saved_at.tzinfo is None:
                saved_at = saved_at.replace(tzinfo=timezone.utc)
            stale, recorded = _freshness(payloads.get(row.result_id, "{}"))
            out.append(
                StoredPortfolioSummary(
                    result_id=row.result_id,
                    saved_at=_iso(saved_at),
                    label=row.label,
                    objective=row.objective,
                    point_index=row.point_index,
                    status=row.status,
                    expected_profit_m=row.expected_profit_m,
                    tvar_250_m=row.tvar_250_m,
                    mean_roc_pct=row.mean_roc_pct,
                    out_of_date=stale,
                    fund_assumptions=recorded,
                )
            )
        return out


def get_portfolio_result(result_id: str) -> StoredPortfolioDetail | None:
    with get_session() as db:
        rec = db.get(OptimizerPortfolioResultRecord, result_id)
        if rec is None:
            return None
        try:
            point = json.loads(rec.payload_json or "{}")
        except json.JSONDecodeError:
            _log.warning("Stored optimizer portfolio %s could not be read", result_id)
            return None
        stale, recorded = _freshness(rec.payload_json)
        summary = _summary(rec, out_of_date=stale, fund_assumptions=recorded)
    return StoredPortfolioDetail(**summary.model_dump(), point=point)


def register_portfolio_result_routes(router: APIRouter) -> None:
    @router.get("/api/optimizer/portfolios", response_model=list[StoredPortfolioSummary])
    def get_stored_portfolios() -> list[StoredPortfolioSummary]:
        return list_portfolio_results()

    @router.get("/api/optimizer/portfolios/{result_id}", response_model=StoredPortfolioDetail)
    def get_stored_portfolio(result_id: str) -> StoredPortfolioDetail:
        stored = get_portfolio_result(result_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="Stored optimizer portfolio not found")
        return stored
