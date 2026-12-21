"""Persist solved optimizer points for later comparison.

Saving writes this table only. It does not price, bind, or change a programme.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field, field_validator, model_validator
from sqlalchemy.exc import IntegrityError

from fastapi import APIRouter, HTTPException

from app.db.database import get_session
from app.db.models import OptimizerSavedRunRecord
from app.services.fund_assumptions import load_fund_assumptions, rates_record, result_is_out_of_date
from app.services.result_context import context_is_out_of_date, stamp_result_context
from app.models.common import CamelModel

# Same set as OptimizerObjective. Listed here so saving a run does not import the solver.
OptimizerObjective = Literal[
    "MAX_EXPECTED_PROFIT",
    "MAX_RETURN_ON_COLLATERAL",
    "MAX_RETURN_ON_TVAR_250",
    "MAX_RETURN_ON_TVAR_100",
    "MAX_RETURN_ON_TVAR_1000",
    "MIN_TVAR_250",
    "MAX_RISK_ADJUSTED_RETURN",
    "MAX_RETURN_ON_STD_DEV",
]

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


class SavedRunConstraint(CamelModel):
    kind: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=160)


class SavedLayerBound(CamelModel):
    layer_key: str = Field(min_length=1, max_length=200)
    min_share: float = Field(ge=0, le=1, allow_inf_nan=False)
    max_share: float = Field(ge=0, le=1, allow_inf_nan=False)
    locked: bool = False
    excluded: bool = False


class SavedRunRetro(CamelModel):
    enabled: bool
    include_agg_xl: bool = True
    include_cat_xl: bool = True
    cost_of_capital_pct: float = Field(default=10.0, ge=0, le=100, allow_inf_nan=False)
    min_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    max_premium_m: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    min_layers: int | None = Field(default=None, ge=0, le=12)
    max_layers: int | None = Field(default=None, ge=0, le=12)
    stack_layers: bool = False
    min_line_share: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    min_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    max_rol_pct: float | None = Field(default=None, ge=0, le=500, allow_inf_nan=False)
    cat_xl_reinstatements: float = Field(default=1.0, ge=0, le=20, allow_inf_nan=False)
    cat_xl_reinstatement_pct: float = Field(default=100.0, ge=0, le=500, allow_inf_nan=False)


class SavedRunLayer(CamelModel):
    layer_key: str = Field(min_length=1, max_length=200)
    programme_id: str = ""
    layer_id: str = ""
    cedent_name: str = ""
    programme_name: str = ""
    layer_name: str = ""
    direction: str = "ASSUMED"
    status: str = ""
    current_share: float = Field(ge=0, le=1, allow_inf_nan=False)
    optimal_share: float = Field(ge=0, le=1, allow_inf_nan=False)
    delta_share: float = Field(ge=-1, le=1, allow_inf_nan=False)


class SavedRunMetrics(CamelModel):
    """Figures copied from the solved point. Nothing here is recomputed."""

    expected_profit_m: float = Field(allow_inf_nan=False)
    mean_roc_pct: float = Field(allow_inf_nan=False)
    return_on_collateral_pct: float = Field(default=0.0, allow_inf_nan=False)
    return_to_std_dev: float = Field(default=0.0, allow_inf_nan=False)
    std_dev_m: float = Field(default=0.0, allow_inf_nan=False)
    tvar_100_m: float = Field(allow_inf_nan=False)
    tvar_250_m: float = Field(allow_inf_nan=False)
    return_to_tvar_100: float = Field(default=0.0, allow_inf_nan=False)
    return_to_tvar_250: float = Field(default=0.0, allow_inf_nan=False)
    return_to_tvar_500: float = Field(default=0.0, allow_inf_nan=False)
    return_to_tvar_1000: float = Field(default=0.0, allow_inf_nan=False)
    tvar_50_m: float = Field(default=0.0, allow_inf_nan=False)
    tvar_500_m: float = Field(default=0.0, allow_inf_nan=False)
    tvar_1000_m: float = Field(default=0.0, allow_inf_nan=False)
    var_100_m: float = Field(default=0.0, allow_inf_nan=False)
    var_250_m: float = Field(default=0.0, allow_inf_nan=False)
    deployed_collateral_m: float = Field(default=0.0, allow_inf_nan=False)
    fund_capital_m: float = Field(default=0.0, allow_inf_nan=False)
    capital_utilization_pct: float = Field(default=0.0, allow_inf_nan=False)
    capital_headroom_m: float = Field(default=0.0, allow_inf_nan=False)
    gross_premium_m: float = Field(default=0.0, allow_inf_nan=False)
    net_premium_m: float = Field(default=0.0, allow_inf_nan=False)
    expected_loss_m: float = Field(default=0.0, allow_inf_nan=False)
    el_capital_ratio: float = Field(default=0.0, allow_inf_nan=False)
    risk_reward_ratio: float = Field(default=0.0, allow_inf_nan=False)
    retro_premium_m: float = Field(default=0.0, allow_inf_nan=False)
    retro_expected_recovery_m: float = Field(default=0.0, allow_inf_nan=False)


_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class SaveOptimizerRunRequest(CamelModel):
    label: str = Field(default="", max_length=120)
    client_request_id: str | None = None
    objective: OptimizerObjective
    horizon: Literal["CURRENT", "FORWARD_PLANNING"]
    view: Literal["ADJUSTED", "UNADJUSTED"]
    fund_capital_m: float = Field(gt=0, le=1_000_000, allow_inf_nan=False)
    min_line_share: float = Field(ge=0, le=1, allow_inf_nan=False)
    lock_in_force_hedges: bool
    included_statuses: list[str] | None = None
    layer_bounds: list[SavedLayerBound] = Field(default_factory=list, max_length=2000)
    retro: SavedRunRetro
    constraints: list[SavedRunConstraint] = Field(default_factory=list, max_length=100)
    fund_assumptions: dict | None = None
    entered_name: str | None = None

    @field_validator("included_statuses")
    @classmethod
    def _statuses(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for item in value:
            text = item.strip()
            if not text or len(text) > 40:
                raise ValueError("Status name is missing or too long")
            cleaned.append(text)
        if len(cleaned) > 40:
            raise ValueError("Too many statuses")
        return cleaned

    @field_validator("client_request_id")
    @classmethod
    def _request_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if _REQUEST_ID.fullmatch(text) is None:
            raise ValueError("Save request id is not valid")
        return text

    selected_point_index: int = Field(ge=0, le=100)
    selected_point_status: str = Field(default="", max_length=40)
    selected_target_tvar_250_m: float = Field(default=0.0, allow_inf_nan=False)
    metrics: SavedRunMetrics
    layers: list[SavedRunLayer] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _one_row_per_layer(self):
        keys = [layer.layer_key for layer in self.layers]
        if len(keys) != len(set(keys)):
            raise ValueError("Each layer can appear once in a saved run")
        return self


class SavedOptimizerRun(SaveOptimizerRunRequest):
    run_id: str
    saved_at: str
    out_of_date: bool = False
    solver_engine_rev: int | None = None
    retro_engine_rev: int | None = None
    book_fingerprint: str | None = None


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_label(body: SaveOptimizerRunRequest) -> str:
    name = _OBJECTIVE_LABELS.get(body.objective, body.objective)
    horizon = "Forward" if body.horizon == "FORWARD_PLANNING" else "Current"
    return f"{name} · point {body.selected_point_index + 1} · {horizon}"[:120]


def _stored(run_id: str, saved_at: datetime, body: SaveOptimizerRunRequest) -> SavedOptimizerRun:
    data = body.model_dump(exclude={"entered_name"})
    data["label"] = body.label.strip() or _default_label(body)
    return SavedOptimizerRun(run_id=run_id, saved_at=_iso(saved_at), **data)


def _from_row(rec: OptimizerSavedRunRecord) -> SavedOptimizerRun:
    run = SavedOptimizerRun.model_validate(json.loads(rec.payload_json or "{}"))
    current = load_fund_assumptions()
    stale = result_is_out_of_date(run.fund_assumptions, current) or context_is_out_of_date(
        {
            "solverEngineRev": run.solver_engine_rev,
            "retroEngineRev": run.retro_engine_rev,
            "bookFingerprint": run.book_fingerprint,
        }
    )
    return run.model_copy(update={"out_of_date": stale})


def _find_by_client_request(client_request_id: str) -> SavedOptimizerRun | None:
    with get_session() as db:
        rec = (
            db.query(OptimizerSavedRunRecord)
            .filter(OptimizerSavedRunRecord.client_request_id == client_request_id)
            .one_or_none()
        )
        return _from_row(rec) if rec is not None else None


def save_optimizer_run(body: SaveOptimizerRunRequest) -> SavedOptimizerRun:
    """Store the snapshot. The live book is not read or written.

    The same clientRequestId is one save. A retry of that post returns the run
    already stored instead of inserting a second copy.
    """
    entered = (body.entered_name or "").strip()
    if body.fund_assumptions is None or body.entered_name:
        body = body.model_copy(
            update={
                "fund_assumptions": body.fund_assumptions
                if body.fund_assumptions is not None
                else rates_record(load_fund_assumptions()),
                "entered_name": None,
            }
        )
    if body.client_request_id:
        existing = _find_by_client_request(body.client_request_id)
        if existing is not None:
            return existing
    run_id = "opt-" + uuid.uuid4().hex[:12]
    saved_at = datetime.now(timezone.utc)
    saved = _stored(run_id, saved_at, body)
    payload = saved.model_dump(mode="json", by_alias=True, exclude={"entered_name"})
    stamp_result_context(payload)
    saved = saved.model_copy(
        update={
            "solver_engine_rev": payload["solverEngineRev"],
            "retro_engine_rev": payload["retroEngineRev"],
            "book_fingerprint": payload["bookFingerprint"],
        }
    )
    with get_session() as db:
        db.add(
            OptimizerSavedRunRecord(
                run_id=run_id,
                saved_at=saved_at,
                label=saved.label,
                objective=saved.objective,
                horizon=saved.horizon,
                client_request_id=body.client_request_id,
                payload_json=json.dumps(payload),
            )
        )
        from app.services.audit_trail import note_optimizer_save

        note_optimizer_save(
            db,
            summary=f"Portfolio saved: {saved.label}",
            after={"label": saved.label, "objective": saved.objective, "horizon": saved.horizon},
            actor_name=entered,
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if body.client_request_id:
                raced = _find_by_client_request(body.client_request_id)
                if raced is not None:
                    return raced
            raise
    return saved


def list_saved_runs() -> list[SavedOptimizerRun]:
    with get_session() as db:
        rows = (
            db.query(OptimizerSavedRunRecord)
            .order_by(OptimizerSavedRunRecord.saved_at.desc(), OptimizerSavedRunRecord.run_id.desc())
            .all()
        )
        return [_from_row(row) for row in rows]


def get_saved_run(run_id: str) -> SavedOptimizerRun | None:
    with get_session() as db:
        rec = db.get(OptimizerSavedRunRecord, run_id)
        return _from_row(rec) if rec is not None else None


def register_saved_run_routes(router: APIRouter) -> None:
    """Attach the snapshot routes. They do not price or change a programme."""

    @router.post("/api/optimizer/runs", response_model=SavedOptimizerRun)
    def create_saved_optimizer_run(body: SaveOptimizerRunRequest) -> SavedOptimizerRun:
        return save_optimizer_run(body)

    @router.get("/api/optimizer/runs", response_model=list[SavedOptimizerRun])
    def get_saved_optimizer_runs() -> list[SavedOptimizerRun]:
        return list_saved_runs()

    @router.get("/api/optimizer/runs/{run_id}", response_model=SavedOptimizerRun)
    def get_saved_optimizer_run(run_id: str) -> SavedOptimizerRun:
        saved = get_saved_run(run_id)
        if saved is None:
            raise HTTPException(status_code=404, detail="Saved optimization run not found")
        return saved

    @router.delete("/api/optimizer/runs/{run_id}", response_model=SavedOptimizerRun)
    def remove_saved_optimizer_run(run_id: str) -> SavedOptimizerRun:
        saved = delete_saved_run(run_id)
        if saved is None:
            raise HTTPException(status_code=404, detail="Saved optimization run not found")
        return saved


def delete_saved_run(run_id: str) -> SavedOptimizerRun | None:
    with get_session() as db:
        rec = db.get(OptimizerSavedRunRecord, run_id)
        if rec is None:
            return None
        saved = _from_row(rec)
        db.delete(rec)
        db.commit()
        return saved
