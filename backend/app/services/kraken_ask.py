"""Contextual Ask Kraken and per-section note drafts.

A section that is on stays as it is until a new submission file arrives for that
programme, then its pending draft is refreshed from the submission text. Off writes
nothing. The pending body can be edited, and accepting appends that exact text to a
note. File refresh uses submission excerpts and, when allowed, public web excerpts.
It does not read location rows.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pydantic import Field
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from app.db.database import get_session
from app.db.models import (
    AiGenerationRecord,
    AiNoteDraftRecord,
    ClaimRecord,
    ContractNoteRecord,
    ContractRecord,
    ProgrammeModelRecipeRecord,
    SubmissionDraftRecord,
    UwMemoRecord,
)
from app.models.common import CamelModel
from app.models.domain import BreadcrumbStep
from app.models.enums import ProgrammeStatus
from app.models.phase1 import ContractFull
from app.services.contracts import ContractStore, contract_layers
from app.services.llm_router import SECTION_KEYS, complete_json_agnostic, consume_provider_error, get_ai_settings

_NO_LOCATION_FILE = "No location file is stored."
_STATE_SOURCE = "exposure.county_rollups"

logger = logging.getLogger(__name__)

FALLBACK_OPENING = "Sourced fallback. No provider response was available."
# The six underwriting-note boxes, in the same order as the section settings.
_MEMO_FIELD = {
    "EXECUTIVE_SUMMARY": "executive_summary",
    "EXPOSURE_TIV": "exposure_tiv_movement",
    "LOSS_EXPERIENCE": "loss_experience_burn",
    "STRUCTURE_PRICING": "structure_pricing_ep",
    "KEY_TERMS": "key_terms_concerns",
    "LINE_SIZING": "recommendation_line_sizing",
}
SECTION_CATEGORY = {
    "EXECUTIVE_SUMMARY": "UNDERWRITING",
    "EXPOSURE_TIV": "MODELING",
    "LOSS_EXPERIENCE": "CLAIMS",
    "STRUCTURE_PRICING": "PRICING",
    "KEY_TERMS": "UNDERWRITING",
    "LINE_SIZING": "UNDERWRITING",
}
SECTION_METRICS = {
    "EXECUTIVE_SUMMARY": ("limitM", "depositPremiumM", "rolPct", "signedLinePct"),
    "EXPOSURE_TIV": (),
    "LOSS_EXPERIENCE": ("claimCount",),
    "STRUCTURE_PRICING": ("limitM", "attachmentM", "depositPremiumM", "rolPct", "rarcTotalPct"),
    "KEY_TERMS": ("hoursClauseHours", "brokeragePct"),
    "LINE_SIZING": ("writtenLinePct", "signedLinePct"),
}
_BOUND = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS}
_NOT_COMPUTED = (
    ("expectedLossM", "Modelled expected loss is not stored on the contract. This comparison does not run the loss model."),
    ("technicalPriceM", "Technical price needs modelled expected loss."),
    ("rateAdequacyPct", "Rate adequacy needs modelled expected loss."),
    ("rateChangePct", "Year-on-year rate-change methods need modelled expected loss on both years."),
)


class KrakenAskError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SourcedMetric(CamelModel):
    key: str
    label: str
    kind: str
    unit: str
    current: float | None = None
    prior: float | None = None
    current_currency: str | None = None
    prior_currency: str | None = None
    delta: float | None = None
    delta_pct: float | None = None
    source: str
    unavailable_reason: str | None = None


class SourcedFact(CamelModel):
    key: str
    label: str
    current: str | None = None
    prior: str | None = None
    source: str


class LayerComparison(CamelModel):
    layer_code: str
    label: str
    match: str
    metrics: list[SourcedMetric] = Field(default_factory=list)


class StateTivChange(CamelModel):
    state: str
    current_tiv_m: float | None = None
    prior_tiv_m: float | None = None
    delta_tiv_m: float | None = None
    delta_pct: float | None = None
    current_currency: str | None = None
    prior_currency: str | None = None
    source: str = "exposure.county_rollups"
    unavailable_reason: str | None = None


class AnchorTotal(CamelModel):
    current_tiv_m: float | None = None
    prior_tiv_m: float | None = None
    delta_tiv_m: float | None = None
    delta_pct: float | None = None
    current_currency: str | None = None
    prior_currency: str | None = None
    source: str = "exposure.county_rollups"
    unavailable_reason: str | None = None


class MissingRegionPeril(CamelModel):
    programme_id: str
    region_peril: str
    tiv_m: float | None = None
    reason: str


class NotComputed(CamelModel):
    key: str
    reason: str


class SourceLabel(CamelModel):
    id: str
    label: str


class PriorBoundComparison(CamelModel):
    current_programme_id: str
    prior_programme_id: str | None = None
    prior_programme_name: str | None = None
    prior_treaty_year: int | None = None
    prior_status: str | None = None
    skipped_prior_ids: list[str] = Field(default_factory=list)
    comparable: bool = False
    currency_note: str | None = None
    unavailable_reason: str | None = None
    metrics: list[SourcedMetric] = Field(default_factory=list)
    layers: list[LayerComparison] = Field(default_factory=list)
    state_changes: list[StateTivChange] = Field(default_factory=list)
    peril_exposure: list[SourcedMetric] = Field(default_factory=list)
    anchor_total: AnchorTotal = Field(default_factory=AnchorTotal)
    unallocated_tiv_m: dict[str, float | None] = Field(default_factory=dict)
    missing_region_perils: list[MissingRegionPeril] = Field(default_factory=list)
    facts: list[SourcedFact] = Field(default_factory=list)
    not_computed: list[NotComputed] = Field(default_factory=list)
    sources: list[SourceLabel] = Field(default_factory=list)


class AiSourceRef(CamelModel):
    id: str
    label: str
    detail: str


class AskKrakenRequest(CamelModel):
    programme_id: str = ""
    section: str = ""
    scope: str = "programme"
    question: str
    # Open programme when the question says "this deal" and does not name another one.
    context_programme_id: str | None = None
    # Tab the user is on, such as cms/notes or exposure/deal.
    screen: str = ""


class NoteRefreshRequest(CamelModel):
    programme_id: str


class NoteRefreshResponse(CamelModel):
    programme_id: str
    draft_ids: list[str] = Field(default_factory=list)
    provider_error: str = ""
    # RUNNING while a refresh is still writing sections. DONE when it has stopped.
    state: str = "DONE"
    completed: int = 0
    total: int = 0


class AskKrakenResponse(CamelModel):
    programme_id: str
    section: str
    scope: str
    question: str
    headline: str
    answer: str
    sourced_fallback: bool
    instruction: str | None = None
    provider_used: str
    model_used: str
    sources: list[AiSourceRef] = Field(default_factory=list)
    comparison: PriorBoundComparison
    manifest_id: str | None = None
    generated_at: str
    wrote_note: bool = False


class ManualDraftRequest(CamelModel):
    programme_id: str
    section: str
    scope: str = "programme"
    question: str = ""


class AcceptDraftRequest(CamelModel):
    author: str = "Underwriter"


class UpdateDraftRequest(CamelModel):
    body: str


class AiNoteDraftOut(CamelModel):
    draft_id: str
    programme_id: str
    prior_programme_id: str | None = None
    section: str
    category: str
    scope: str
    status: str
    body: str
    sourced_fallback: bool
    question: str
    instruction: str | None = None
    headline: str
    sources: list[AiSourceRef] = Field(default_factory=list)
    comparison: PriorBoundComparison
    provider: str
    model: str
    trigger: str
    idempotency_key: str
    supersedes_draft_id: str | None = None
    accepted_note_id: str | None = None
    created_at: str
    updated_at: str


class AiGenerationOut(CamelModel):
    generation_id: str
    programme_id: str
    section: str
    trigger: str
    state: str
    draft_id: str | None = None
    started_at: str
    finished_at: str | None = None


def log_draft_error(programme_id: str, section: str, exc: BaseException, *, trigger: str = "RENEWAL") -> None:
    """Log a drafting failure without note text, prompts, or credentials."""
    logger.warning(
        "note draft failed programme=%s section=%s trigger=%s error=%s",
        programme_id,
        section,
        trigger,
        type(exc).__name__,
    )


def tiv_delta(
    current: float | None,
    prior: float | None,
    *,
    enabled: bool,
) -> tuple[float | None, float | None, str | None]:
    """Return (delta, deltaPct, reason). Missing stays null. A zero prior has no percentage."""
    if not enabled or current is None or prior is None:
        return None, None, None
    delta = round(float(current) - float(prior), 2)
    if abs(float(prior)) < 1e-9:
        return delta, None, "Prior TIV is zero."
    return delta, round((float(current) / float(prior) - 1.0) * 100.0, 4), None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _ccy(value: str | None) -> str:
    return (value or "").strip().upper()


def _check_section(section: str) -> str:
    key = (section or "").strip().upper()
    if key not in SECTION_KEYS:
        raise KrakenAskError(422, f"Unknown section: {section}")
    return key


def _check_scope(scope: str | None) -> str:
    key = (scope or "programme").strip().lower()
    if key not in ("programme", "cedent"):
        raise KrakenAskError(422, "Scope must be programme or cedent.")
    return key


def _require_programme(store: ContractStore, programme_id: str) -> ContractFull:
    programme = store.get_contract(programme_id)
    if programme is None:
        raise KrakenAskError(404, "Contract not found")
    return programme


def _find_prior_bound(store: ContractStore, programme: ContractFull) -> tuple[ContractFull | None, list[str]]:
    skipped: list[str] = []
    seen: set[str] = set()
    cursor = programme.prior_contract_id
    while cursor and cursor not in seen:
        seen.add(cursor)
        prior = store.get_contract(cursor)
        if prior is None:
            break
        if prior.status in _BOUND:
            return prior, skipped
        skipped.append(prior.programme_id)
        cursor = prior.prior_contract_id
    return None, skipped


def _claim_count(programme_id: str) -> int:
    with get_session() as db:
        return int(db.query(ClaimRecord).filter(ClaimRecord.programme_id == programme_id).count())


def _recipe_peril_tiv(programme_id: str) -> dict[str, float] | None:
    with get_session() as db:
        row = db.get(ProgrammeModelRecipeRecord, programme_id)
        if row is None:
            return None
        try:
            raw = json.loads(row.peril_exposure_tiv_json or "{}")
        except json.JSONDecodeError:
            return None
        if not isinstance(raw, dict) or not raw:
            return None
        parsed: dict[str, float] = {}
        for key, value in raw.items():
            try:
                parsed[str(key)] = float(value)
            except (TypeError, ValueError):
                continue
        return parsed or None


def _number_delta(
    current: float | None,
    prior: float | None,
    *,
    money: bool,
    money_ok: bool,
) -> tuple[float | None, float | None, str | None]:
    if current is None or prior is None:
        missing = "missing on the current programme" if current is None else "missing on the prior bound programme"
        if current is None and prior is None:
            missing = "missing on both programmes"
        return None, None, missing
    if money and not money_ok:
        return None, None, "Currencies are not converted."
    delta = round(current - prior, 4)
    if abs(prior) < 1e-9:
        return delta, None, "Prior value is zero."
    return delta, round((current / prior - 1.0) * 100.0, 4), None


def _metric(
    *,
    key: str,
    label: str,
    kind: str,
    unit: str,
    current: float | None,
    prior: float | None,
    source: str,
    current_currency: str,
    prior_currency: str,
    money_ok: bool,
) -> SourcedMetric:
    money = kind == "MONEY"
    delta, delta_pct, reason = _number_delta(current, prior, money=money, money_ok=money_ok)
    return SourcedMetric(
        key=key,
        label=label,
        kind=kind,
        unit=unit,
        current=current,
        prior=prior,
        current_currency=current_currency or None,
        prior_currency=prior_currency or None,
        delta=delta,
        delta_pct=delta_pct,
        source=source,
        unavailable_reason=reason,
    )


def _programme_metrics(current: ContractFull, prior: ContractFull, money_ok: bool) -> list[SourcedMetric]:
    cur_ccy = _ccy(current.currency)
    prior_ccy = _ccy(prior.currency)
    rows = [
        ("limitM", "Limit", "MONEY", "M", float(current.limit), float(prior.limit), "contract.limit"),
        ("attachmentM", "Attachment", "MONEY", "M", float(current.attachment), float(prior.attachment), "contract.attachment"),
        ("depositPremiumM", "Deposit premium", "MONEY", "M", float(current.deposit_premium), float(prior.deposit_premium), "contract.deposit_premium"),
        ("rolPct", "Rate on line", "RATE", "PCT", round(float(current.rol) * 100.0, 4), round(float(prior.rol) * 100.0, 4), "contract.rol"),
        ("writtenLinePct", "Written line", "RATE", "PCT", round(float(current.written_line) * 100.0, 4), round(float(prior.written_line) * 100.0, 4), "contract.written_line"),
        ("signedLinePct", "Signed line", "RATE", "PCT", round(float(current.signed_line) * 100.0, 4), round(float(prior.signed_line) * 100.0, 4), "contract.signed_line"),
        ("brokeragePct", "Brokerage", "RATE", "PCT", round(float(current.brokerage_pct) * 100.0, 4), round(float(prior.brokerage_pct) * 100.0, 4), "contract.brokerage_pct"),
        ("rarcTotalPct", "RARC", "RATE", "PCT", float(current.profile.rarc_total_pct), float(prior.profile.rarc_total_pct), "profile.rarc_total_pct"),
        ("hoursClauseHours", "Hours clause", "COUNT", "COUNT", float(current.hours_clause), float(prior.hours_clause), "contract.hours_clause"),
        ("claimCount", "Stored claims", "COUNT", "COUNT", float(_claim_count(current.programme_id)), float(_claim_count(prior.programme_id)), "claims.count"),
    ]
    return [
        _metric(
            key=key,
            label=label,
            kind=kind,
            unit=unit,
            current=current_value,
            prior=prior_value,
            source=source,
            current_currency=cur_ccy,
            prior_currency=prior_ccy,
            money_ok=money_ok,
        )
        for key, label, kind, unit, current_value, prior_value, source in rows
    ]


def _layer_metrics(current_layer: Any, prior_layer: Any, money_ok: bool, cur_ccy: str, prior_ccy: str) -> list[SourcedMetric]:
    def _value(layer: Any, attr: str, *, pct: bool = False) -> float | None:
        if layer is None:
            return None
        raw = getattr(layer, attr)
        if raw is None:
            return None
        number = float(raw)
        return round(number * 100.0, 4) if pct else number

    specs = [
        ("limitM", "Limit", "MONEY", "M", "limit", False, "layer.limit"),
        ("attachmentM", "Attachment", "MONEY", "M", "attachment", False, "layer.attachment"),
        ("depositPremiumM", "Deposit premium", "MONEY", "M", "deposit_premium", False, "layer.deposit_premium"),
        ("rolPct", "Rate on line", "RATE", "PCT", "rol", True, "layer.rol"),
    ]
    metrics: list[SourcedMetric] = []
    for key, label, kind, unit, attr, pct, source in specs:
        metrics.append(
            _metric(
                key=key,
                label=label,
                kind=kind,
                unit=unit,
                current=_value(current_layer, attr, pct=pct),
                prior=_value(prior_layer, attr, pct=pct),
                source=source,
                current_currency=cur_ccy,
                prior_currency=prior_ccy,
                money_ok=money_ok,
            )
        )
    return metrics


def _match_layers(current: ContractFull, prior: ContractFull, money_ok: bool) -> list[LayerComparison]:
    current_layers = contract_layers(current)
    prior_layers = contract_layers(prior)
    used: set[int] = set()
    pairs: list[tuple[Any, Any]] = []
    for layer in current_layers:
        match_at = None
        for index, other in enumerate(prior_layers):
            if index in used:
                continue
            if layer.layer_code and layer.layer_code == other.layer_code:
                match_at = index
                break
        if match_at is None:
            pairs.append((layer, None))
        else:
            used.add(match_at)
            pairs.append((layer, prior_layers[match_at]))
    for index, other in enumerate(prior_layers):
        if index not in used:
            pairs.append((None, other))
    cur_ccy = _ccy(current.currency)
    prior_ccy = _ccy(prior.currency)
    compared: list[LayerComparison] = []
    for left, right in pairs:
        if left is not None and right is not None:
            match = "BOTH"
        elif left is not None:
            match = "CURRENT_ONLY"
        else:
            match = "PRIOR_ONLY"
        code = (left or right).layer_code or ""
        label = (left or right).label or code
        compared.append(
            LayerComparison(
                layer_code=code,
                label=label,
                match=match,
                metrics=_layer_metrics(left, right, money_ok, cur_ccy, prior_ccy),
            )
        )
    return compared


def _peril_metrics(current: ContractFull, prior: ContractFull, money_ok: bool) -> list[SourcedMetric]:
    current_map = _recipe_peril_tiv(current.programme_id)
    prior_map = _recipe_peril_tiv(prior.programme_id)
    if current_map is None and prior_map is None:
        return []
    cur_ccy = _ccy(current.currency)
    prior_ccy = _ccy(prior.currency)
    keys = sorted(set(current_map or {}) | set(prior_map or {}))
    metrics: list[SourcedMetric] = []
    for key in keys:
        current_value = None if current_map is None or key not in current_map else current_map[key]
        prior_value = None if prior_map is None or key not in prior_map else prior_map[key]
        metric = _metric(
            key=key,
            label=key,
            kind="MONEY",
            unit="M",
            current=current_value,
            prior=prior_value,
            source="programme_model_recipes.peril_exposure_tiv",
            current_currency=cur_ccy,
            prior_currency=prior_ccy,
            money_ok=money_ok,
        )
        if current_map is None or key not in (current_map or {}):
            metric.unavailable_reason = metric.unavailable_reason or "No peril exposure stored on the current programme."
        if prior_map is None or key not in (prior_map or {}):
            metric.unavailable_reason = metric.unavailable_reason or "No peril exposure stored on the prior bound programme."
        metrics.append(metric)
    return metrics


def stored_state_tiv_m(programme_id: str) -> dict[str, float] | None:
    """Sum stored county rollups to a state. None when the programme has no location file."""
    import sys

    from app.exposure.edm_rollups import geography_rows_for_programme

    contract = None
    main_mod = sys.modules.get("app.main")
    c_store = getattr(main_mod, "CONTRACT_STORE", None) if main_mod is not None else None
    if c_store is not None:
        try:
            contract = c_store.get_contract(programme_id)
        except Exception:
            contract = None
    rows = geography_rows_for_programme(programme_id, contract=contract)
    if not rows:
        return None
    best: dict[str, tuple[str, float]] = {}
    for row in rows:
        region = row.region or ""
        if region.startswith("US-") and len(region) >= 5:
            state = region[3:5]
        else:
            state = region or row.geography_id
        tiv = float(row.tiv_m or 0.0)
        prev = best.get(row.geography_id)
        if prev is None or tiv > prev[1]:
            best[row.geography_id] = (state, tiv)
    totals: dict[str, float] = {}
    for state, tiv in best.values():
        if not state:
            continue
        totals[state] = round(totals.get(state, 0.0) + tiv, 2)
    return totals


def _missing_file(programme: ContractFull) -> list[MissingRegionPeril]:
    return [
        MissingRegionPeril(
            programme_id=programme.programme_id,
            region_peril=region_peril,
            tiv_m=None,
            reason=_NO_LOCATION_FILE,
        )
        for region_peril in programme.region_perils
        if region_peril
    ]


def _state_rows(current: ContractFull, prior: ContractFull, money_ok: bool) -> tuple[list[StateTivChange], AnchorTotal, dict[str, float | None], list[MissingRegionPeril]]:
    current_states = stored_state_tiv_m(current.programme_id)
    prior_states = stored_state_tiv_m(prior.programme_id)
    current_known = current_states is not None
    prior_known = prior_states is not None
    enabled = current_known and prior_known and money_ok
    cur_ccy = _ccy(current.currency)
    prior_ccy = _ccy(prior.currency)
    block_reason = None
    if not current_known or not prior_known:
        block_reason = f"State insured value is not available. {_NO_LOCATION_FILE}"
    elif not money_ok:
        block_reason = "Currencies are not converted."
    names = set(current_states or {}) | set(prior_states or {})
    rows: list[StateTivChange] = []
    for name in sorted(names):
        current_value = None if current_states is None else current_states.get(name, 0.0)
        prior_value = None if prior_states is None else prior_states.get(name, 0.0)
        delta, delta_pct, zero_reason = tiv_delta(current_value, prior_value, enabled=enabled)
        rows.append(
            StateTivChange(
                state=name,
                current_tiv_m=current_value,
                prior_tiv_m=prior_value,
                delta_tiv_m=delta,
                delta_pct=delta_pct,
                current_currency=cur_ccy or None,
                prior_currency=prior_ccy or None,
                source=_STATE_SOURCE,
                unavailable_reason=zero_reason or (None if enabled else block_reason),
            )
        )
    current_total = round(sum(current_states.values()), 2) if current_states is not None else None
    prior_total = round(sum(prior_states.values()), 2) if prior_states is not None else None
    total_delta, total_pct, total_zero = tiv_delta(current_total, prior_total, enabled=enabled)
    anchor_total = AnchorTotal(
        current_tiv_m=current_total,
        prior_tiv_m=prior_total,
        delta_tiv_m=total_delta,
        delta_pct=total_pct,
        current_currency=cur_ccy or None,
        prior_currency=prior_ccy or None,
        source=_STATE_SOURCE,
        unavailable_reason=total_zero or (None if enabled else block_reason),
    )
    missing: list[MissingRegionPeril] = []
    if not current_known:
        missing.extend(_missing_file(current))
    if not prior_known:
        missing.extend(_missing_file(prior))
    unallocated = {"current": None, "prior": None}
    return rows, anchor_total, unallocated, missing


def build_comparison(store: ContractStore, programme: ContractFull) -> PriorBoundComparison:
    prior, skipped = _find_prior_bound(store, programme)
    not_computed = [NotComputed(key=key, reason=reason) for key, reason in _NOT_COMPUTED]
    if prior is None:
        return PriorBoundComparison(
            current_programme_id=programme.programme_id,
            skipped_prior_ids=skipped,
            comparable=False,
            unavailable_reason="No prior bound programme on this renewal chain.",
            not_computed=not_computed,
            unallocated_tiv_m={"current": None, "prior": None},
        )
    cur_ccy = _ccy(programme.currency)
    prior_ccy = _ccy(prior.currency)
    if not cur_ccy or not prior_ccy:
        currency_note = "A programme currency is blank, so money figures are not subtracted."
        money_ok = False
    elif cur_ccy != prior_ccy:
        currency_note = f"{cur_ccy} and {prior_ccy} are not converted."
        money_ok = False
    else:
        currency_note = None
        money_ok = True
    metrics = _programme_metrics(programme, prior, money_ok)
    state_changes, anchor_total, unallocated, missing = _state_rows(programme, prior, money_ok)
    sources = [SourceLabel(id=metric.source, label=metric.label) for metric in metrics]
    sources.append(SourceLabel(id=_STATE_SOURCE, label="Stored state TIV"))
    return PriorBoundComparison(
        current_programme_id=programme.programme_id,
        prior_programme_id=prior.programme_id,
        prior_programme_name=prior.programme_name,
        prior_treaty_year=prior.treaty_year,
        prior_status=prior.status.value,
        skipped_prior_ids=skipped,
        comparable=True,
        currency_note=currency_note,
        metrics=metrics,
        layers=_match_layers(programme, prior, money_ok),
        state_changes=state_changes,
        peril_exposure=_peril_metrics(programme, prior, money_ok),
        anchor_total=anchor_total,
        unallocated_tiv_m=unallocated,
        missing_region_perils=missing,
        facts=[
            SourcedFact(key="currency", label="Currency", current=cur_ccy or None, prior=prior_ccy or None, source="contract.currency"),
            SourcedFact(key="structure", label="Structure", current=programme.structure.value, prior=prior.structure.value, source="contract.structure"),
            SourcedFact(key="status", label="Status", current=programme.status.value, prior=prior.status.value, source="contract.status"),
        ],
        not_computed=not_computed,
        sources=sources,
    )


def _qty(value: float) -> str:
    """Up to four decimals, without trailing zeros."""
    text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    if text in ("", "-", "-0"):
        return "0"
    return text


def _money_text(value: float | None, currency: str | None) -> str:
    """Millions, currency code first: USD 50m. A missing amount stays missing."""
    if value is None:
        return "missing"
    sign = "-" if value < 0 else ""
    amount = f"{_qty(abs(value))}m"
    code = (currency or "").strip()
    body = f"{code} {amount}" if code else amount
    return f"{sign}{body}"


def _level_text(metric: SourcedMetric, value: float | None, currency: str | None) -> str:
    if value is None:
        return "missing"
    if metric.kind == "MONEY":
        return _money_text(value, currency)
    if metric.kind == "RATE" or metric.unit == "PCT":
        return f"{_qty(value)}%"
    return _qty(value)


def _change_clause(metric: SourcedMetric) -> str:
    """Rate moves are percentage points. Money moves stay in millions, with a percent beside them."""
    if metric.kind == "RATE" or metric.unit == "PCT":
        if metric.delta is None:
            return f" {metric.unavailable_reason}" if metric.unavailable_reason else ""
        clause = f" Change {_qty(metric.delta)} percentage points."
        if metric.delta_pct is None and metric.unavailable_reason:
            clause += f" {metric.unavailable_reason}"
        return clause
    if metric.kind == "MONEY":
        if metric.delta is None:
            return f" {metric.unavailable_reason}" if metric.unavailable_reason else ""
        change = _money_text(metric.delta, metric.current_currency or metric.prior_currency)
        if metric.delta_pct is None:
            extra = f" {metric.unavailable_reason}" if metric.unavailable_reason else ""
            return f" Change {change}.{extra}"
        return f" Change {change} ({_qty(metric.delta_pct)}%)."
    if metric.delta is None:
        return f" {metric.unavailable_reason}" if metric.unavailable_reason else ""
    if metric.delta_pct is None:
        extra = f" {metric.unavailable_reason}" if metric.unavailable_reason else ""
        return f" Change {_qty(metric.delta)}.{extra}"
    return f" Change {_qty(metric.delta)} ({_qty(metric.delta_pct)}%)."


def _format_metric(metric: SourcedMetric) -> str:
    current = _level_text(metric, metric.current, metric.current_currency)
    prior = _level_text(metric, metric.prior, metric.prior_currency)
    return f"{metric.label}: {current} versus {prior}.{_change_clause(metric)} Source {metric.source}."


def _tiv_sentence(
    label: str,
    *,
    current: float | None,
    prior: float | None,
    delta: float | None,
    delta_pct: float | None,
    current_currency: str | None,
    prior_currency: str | None,
    reason: str | None,
) -> str:
    text = f"{label}: {_money_text(current, current_currency)} versus {_money_text(prior, prior_currency)}."
    if delta is None:
        if reason:
            text += f" {reason}"
    else:
        change = _money_text(delta, current_currency or prior_currency)
        if delta_pct is None:
            text += f" Change {change}."
            if reason:
                text += f" {reason}"
        else:
            text += f" Change {change} ({_qty(delta_pct)}%)."
    return f"{text} Source {_STATE_SOURCE}."


def _fallback_body(section: str, comparison: PriorBoundComparison, instruction: str) -> str:
    lines = [FALLBACK_OPENING]
    if instruction:
        lines.append(f"Section instruction on file: {instruction}")
    if not comparison.comparable:
        lines.append(comparison.unavailable_reason or "No prior bound programme on this renewal chain.")
        return "\n".join(lines)
    if comparison.currency_note:
        lines.append(comparison.currency_note)
    wanted = set(SECTION_METRICS.get(section, ()))
    for metric in comparison.metrics:
        if metric.key in wanted:
            lines.append(_format_metric(metric))
    if section == "EXPOSURE_TIV":
        if comparison.anchor_total.current_tiv_m is None and comparison.anchor_total.prior_tiv_m is None:
            lines.append(comparison.anchor_total.unavailable_reason or "State insured value is not available.")
        else:
            total = comparison.anchor_total
            lines.append(
                _tiv_sentence(
                    "Stored state total",
                    current=total.current_tiv_m,
                    prior=total.prior_tiv_m,
                    delta=total.delta_tiv_m,
                    delta_pct=total.delta_pct,
                    current_currency=total.current_currency,
                    prior_currency=total.prior_currency,
                    reason=total.unavailable_reason,
                )
            )
        for row in comparison.state_changes:
            lines.append(
                _tiv_sentence(
                    row.state,
                    current=row.current_tiv_m,
                    prior=row.prior_tiv_m,
                    delta=row.delta_tiv_m,
                    delta_pct=row.delta_pct,
                    current_currency=row.current_currency,
                    prior_currency=row.prior_currency,
                    reason=row.unavailable_reason,
                )
            )
        for missing in comparison.missing_region_perils:
            lines.append(f"{missing.region_peril} on {missing.programme_id}: {missing.reason}")
    if section == "KEY_TERMS":
        for fact in comparison.facts:
            lines.append(f"{fact.label}: {fact.current} versus {fact.prior}. Source {fact.source}.")
    if section == "STRUCTURE_PRICING":
        for item in comparison.not_computed:
            lines.append(f"{item.key} was not computed. {item.reason}")
    return "\n".join(lines)


def _default_headline(section: str) -> str:
    titles = {
        "EXECUTIVE_SUMMARY": "Executive summary against the prior bound programme",
        "EXPOSURE_TIV": "Exposure and TIV against the prior bound programme",
        "LOSS_EXPERIENCE": "Loss experience against the prior bound programme",
        "STRUCTURE_PRICING": "Structure and pricing against the prior bound programme",
        "KEY_TERMS": "Key terms against the prior bound programme",
        "LINE_SIZING": "Line sizing against the prior bound programme",
    }
    return titles.get(section, "Ask Kraken")


def _note_sources(store: ContractStore, programme_id: str, scope: str) -> list[AiSourceRef]:
    notes = store.list_notes(programme_id, scope=scope)
    return [
        AiSourceRef(id=f"note:{note.note_id}", label=note.category, detail=(note.body or "")[:240])
        for note in notes
    ]


def _compose(
    *,
    programme_id: str,
    section: str,
    instruction: str,
    question: str,
    comparison: PriorBoundComparison,
    note_sources: list[AiSourceRef],
) -> tuple[str, str, str, str, bool]:
    payload = {
        "section": section,
        "instruction": instruction,
        "question": question,
        "notes": [source.model_dump() for source in note_sources],
        "units": {
            "money": "kind MONEY and tiv_m values are millions of the stated currency. Write USD 50m, never 50 USD or USD 50.",
            "rates": "kind RATE values are percentage points. Describe the change with delta in percentage points, never with delta_pct.",
            "counts": "kind COUNT values are counts.",
        },
        "comparison": comparison.model_dump(),
    }
    system_prompt = (
        "You are writing one section of a reinsurance programme note. "
        "Follow the section instruction. Use only figures in the sourced comparison. "
        "Do not invent a missing number or convert currencies. "
        "Money figures are millions of the stated currency. Write USD 50m, never 50 USD or USD 50. "
        "Rate figures are already in percentage points. "
        "Write a rate change from delta as percentage points, never as the relative percent in delta_pct. "
        "A rate moving from 20 to 18 changed by -2 percentage points, not -10%. "
        "Counts stay counts. "
        "Return JSON with keys headline and answer. The answer is the full note body."
    )
    parsed: dict[str, Any] | None = None
    provider = "DATA_SYNTHESIS"
    model = "actuarial-deterministic-v1"
    try:
        parsed, provider, model = complete_json_agnostic(system_prompt=system_prompt, user_payload=payload)
    except Exception:
        parsed = None
    answer = ""
    headline = ""
    if isinstance(parsed, dict):
        answer = str(parsed.get("answer") or "").strip()
        headline = str(parsed.get("headline") or "").strip()
    if answer and provider != "DATA_SYNTHESIS":
        return headline or _default_headline(section), answer, provider, model, False
    return _default_headline(section), _fallback_body(section, comparison, instruction), "DATA_SYNTHESIS", "actuarial-deterministic-v1", True


def _draft_out(row: AiNoteDraftRecord) -> AiNoteDraftOut:
    try:
        sources = [AiSourceRef(**item) for item in json.loads(row.sources_json or "[]")]
    except (json.JSONDecodeError, TypeError, ValueError):
        sources = []
    try:
        comparison = PriorBoundComparison.model_validate(json.loads(row.comparison_json or "{}"))
    except (json.JSONDecodeError, TypeError, ValueError):
        comparison = PriorBoundComparison(current_programme_id=row.programme_id, comparable=False)
    return AiNoteDraftOut(
        draft_id=row.draft_id,
        programme_id=row.programme_id,
        prior_programme_id=row.prior_programme_id,
        section=row.section,
        category=row.category,
        scope=row.scope,
        status=row.status,
        body=row.body,
        sourced_fallback=bool(row.sourced_fallback),
        question=row.question or "",
        instruction=row.instruction or None,
        headline=row.headline,
        sources=sources,
        comparison=comparison,
        provider=row.provider,
        model=row.model,
        trigger=row.trigger,
        idempotency_key=row.idempotency_key,
        supersedes_draft_id=row.supersedes_draft_id,
        accepted_note_id=row.accepted_note_id,
        created_at=_iso(row.created_at),
        updated_at=_iso(row.updated_at),
    )


def _generation_out(row: AiGenerationRecord) -> AiGenerationOut:
    return AiGenerationOut(
        generation_id=row.generation_id,
        programme_id=row.programme_id,
        section=row.section,
        trigger=row.trigger,
        state=row.state,
        draft_id=row.draft_id,
        started_at=_iso(row.started_at),
        finished_at=row.finished_at.isoformat() if row.finished_at else None,
    )


def ask_kraken(store: ContractStore, req: AskKrakenRequest, lineage: Any) -> AskKrakenResponse:
    question = (req.question or "").strip()
    if not question:
        raise KrakenAskError(422, "Question is required.")
    if len(question) > 2000:
        raise KrakenAskError(422, "Question is too long.")
    # A free question has no section. programme_id is the programme on screen.
    # A section is the older comparison draft, which still requires a programme.
    if not (req.section or "").strip():
        from app.services.kraken_platform_ask import ask_platform_question

        open_id = (req.context_programme_id or "").strip() or (req.programme_id or "").strip()
        if open_id and (req.context_programme_id or "").strip() != open_id:
            req = req.model_copy(update={"context_programme_id": open_id})
        return ask_platform_question(store, req, lineage, question)
    section = _check_section(req.section)
    scope = _check_scope(req.scope)
    programme = _require_programme(store, req.programme_id)
    comparison = build_comparison(store, programme)
    instruction = get_ai_settings().section_instructions.get(section, "")
    note_sources = _note_sources(store, programme.programme_id, scope)
    metric_sources = [
        AiSourceRef(id=metric.source, label=metric.label, detail=_format_metric(metric))
        for metric in comparison.metrics
        if metric.key in SECTION_METRICS.get(section, ())
    ]
    if section == "EXPOSURE_TIV":
        metric_sources.append(
            AiSourceRef(
                id=_STATE_SOURCE,
                label="Stored state TIV",
                detail="State totals summed from stored county rollups. Location rows were not read.",
            )
        )
    sources = metric_sources + note_sources
    headline, answer, provider, model, sourced_fallback = _compose(
        programme_id=programme.programme_id,
        section=section,
        instruction=instruction,
        question=question,
        comparison=comparison,
        note_sources=note_sources,
    )
    manifest_id = None
    try:
        manifest = lineage.record_manifest(
            run_type="ASK_KRAKEN",
            input_hashes={"programme_id": programme.programme_id, "section": section},
            parameters={"section": section, "provider": provider, "sourced_fallback": sourced_fallback},
            output_payload={"section": section, "sourcedFallback": sourced_fallback},
            breadcrumb=[
                BreadcrumbStep(entity_type="AI_AGENT", entity_id=programme.programme_id, label=f"Ask Kraken {section}")
            ],
        )
        manifest_id = manifest.manifest_id
    except Exception as exc:
        log_draft_error(programme.programme_id, section, exc)
        manifest_id = None
    return AskKrakenResponse(
        programme_id=programme.programme_id,
        section=section,
        scope=scope,
        question=question,
        headline=headline,
        answer=answer,
        sourced_fallback=sourced_fallback,
        instruction=instruction or None,
        provider_used=provider,
        model_used=model,
        sources=sources,
        comparison=comparison,
        manifest_id=manifest_id,
        generated_at=_now().isoformat(),
        wrote_note=False,
    )


def _insert_manual_draft(
    *,
    programme: ContractFull,
    prior_id: str | None,
    section: str,
    scope: str,
    question: str,
    instruction: str,
    headline: str,
    body: str,
    provider: str,
    model: str,
    sourced_fallback: bool,
    sources: list[AiSourceRef],
    comparison: PriorBoundComparison,
) -> AiNoteDraftOut:
    now = _now()
    draft_id = f"aid-{uuid.uuid4().hex[:8]}"
    with get_session() as db:
        pending = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == programme.programme_id,
                AiNoteDraftRecord.section == section,
                AiNoteDraftRecord.status == "PENDING_REVIEW",
            )
            .order_by(AiNoteDraftRecord.created_at.desc())
            .all()
        )
        supersedes = pending[0].draft_id if pending else None
        for row in pending:
            row.status = "SUPERSEDED"
            row.updated_at = now
        running = (
            db.query(AiGenerationRecord)
            .filter(
                AiGenerationRecord.programme_id == programme.programme_id,
                AiGenerationRecord.section == section,
                AiGenerationRecord.state == "RUNNING",
            )
            .all()
        )
        for generation in running:
            generation.state = "DISCARDED"
            generation.finished_at = now
        draft = AiNoteDraftRecord(
            draft_id=draft_id,
            programme_id=programme.programme_id,
            prior_programme_id=prior_id,
            section=section,
            category=SECTION_CATEGORY[section],
            scope=scope,
            status="PENDING_REVIEW",
            body=body,
            sourced_fallback=sourced_fallback,
            question=question,
            instruction=instruction,
            headline=headline,
            sources_json=json.dumps([source.model_dump() for source in sources]),
            comparison_json=comparison.model_dump_json(),
            provider=provider,
            model=model,
            trigger="MANUAL",
            idempotency_key=f"manual:{programme.programme_id}:{section}:{draft_id}",
            supersedes_draft_id=supersedes,
            created_at=now,
            updated_at=now,
        )
        db.add(draft)
        db.commit()
        db.refresh(draft)
        return _draft_out(draft)


def create_manual_draft(store: ContractStore, req: ManualDraftRequest) -> AiNoteDraftOut:
    section = _check_section(req.section)
    scope = _check_scope(req.scope)
    question = (req.question or "").strip()
    if len(question) > 2000:
        raise KrakenAskError(422, "Question is too long.")
    mode = get_ai_settings().section_modes.get(section, "OFF")
    if mode == "OFF":
        raise KrakenAskError(409, "Note drafts are off for this section.")
    programme = _require_programme(store, req.programme_id)
    comparison = build_comparison(store, programme)
    instruction = get_ai_settings().section_instructions.get(section, "")
    note_sources = _note_sources(store, programme.programme_id, scope)
    headline, body, provider, model, sourced_fallback = _compose(
        programme_id=programme.programme_id,
        section=section,
        instruction=instruction,
        question=question,
        comparison=comparison,
        note_sources=note_sources,
    )
    sources = [
        AiSourceRef(id=metric.source, label=metric.label, detail=_format_metric(metric))
        for metric in comparison.metrics
        if metric.key in SECTION_METRICS.get(section, ())
    ] + note_sources
    prior, _skipped = _find_prior_bound(store, programme)
    return _insert_manual_draft(
        programme=programme,
        prior_id=prior.programme_id if prior else None,
        section=section,
        scope=scope,
        question=question,
        instruction=instruction,
        headline=headline,
        body=body,
        provider=provider,
        model=model,
        sourced_fallback=sourced_fallback,
        sources=sources,
        comparison=comparison,
    )


def list_drafts(programme_id: str, status: str | None, store: ContractStore) -> list[AiNoteDraftOut]:
    _require_programme(store, programme_id)
    if status is not None and status not in ("PENDING_REVIEW", "DISMISSED", "ACCEPTED", "SUPERSEDED"):
        raise KrakenAskError(422, "Unknown draft status.")
    with get_session() as db:
        query = db.query(AiNoteDraftRecord).filter(AiNoteDraftRecord.programme_id == programme_id)
        if status:
            query = query.filter(AiNoteDraftRecord.status == status)
        rows = query.order_by(AiNoteDraftRecord.created_at.desc()).all()
        return [_draft_out(row) for row in rows]


def get_draft(draft_id: str) -> AiNoteDraftOut:
    with get_session() as db:
        row = db.get(AiNoteDraftRecord, draft_id)
        if row is None:
            raise KrakenAskError(404, "Draft not found")
        return _draft_out(row)


def dismiss_draft(draft_id: str) -> AiNoteDraftOut:
    now = _now()
    with get_session() as db:
        row = db.get(AiNoteDraftRecord, draft_id)
        if row is None:
            raise KrakenAskError(404, "Draft not found")
        if row.status == "DISMISSED":
            return _draft_out(row)
        if row.status == "SUPERSEDED":
            raise KrakenAskError(409, "This draft was superseded by a later run.")
        if row.status != "PENDING_REVIEW":
            raise KrakenAskError(409, "This draft was accepted.")
        row.status = "DISMISSED"
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _draft_out(row)


def list_generations(programme_id: str, store: ContractStore) -> list[AiGenerationOut]:
    _require_programme(store, programme_id)
    with get_session() as db:
        rows = (
            db.query(AiGenerationRecord)
            .filter(AiGenerationRecord.programme_id == programme_id)
            .order_by(AiGenerationRecord.started_at.asc())
            .all()
        )
        return [_generation_out(row) for row in rows]


@dataclass(frozen=True)
class WebExcerpt:
    title: str
    url: str
    excerpt: str


def fetch_public_web(query: str) -> list[WebExcerpt]:
    """Public web excerpts for a note section.

    The default does not call the network. A deployment can replace this function.
    Tests pass a fixture instead of calling the live web.
    """
    del query
    return []


_WEB_DENY = re.compile(
    r"\b(?:do not|don't|dont)\s+use\s+the\s+(?:web|internet)\b"
    r"|\bno\s+web\b"
    r"|\bno\s+internet\b"
    r"|\bsubmission\s+only\b"
    r"|\bslip\s+only\b",
    re.IGNORECASE,
)


def instruction_allows_web(instruction: str) -> bool:
    text = instruction or ""
    return bool(re.search(r"\bweb\b|\binternet\b|public source", text, re.IGNORECASE))


def section_may_use_web(section: str, instruction: str) -> bool:
    if _WEB_DENY.search(instruction or ""):
        return False
    if section == "EXECUTIVE_SUMMARY":
        return True
    return instruction_allows_web(instruction)


def _web_for_section(section: str, instruction: str, cedent: str, name: str) -> list[WebExcerpt]:
    if not section_may_use_web(section, instruction):
        return []
    return list(fetch_public_web(f"{cedent} {name}".strip()))


# Stored text only. A note refresh must not re-open the file or send the whole document.
_NOTE_FILE_CHARS = 1600
_NOTE_TOTAL_CHARS = 8000


def _excerpt_from_extracted(raw: str) -> str:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return ""
    if not isinstance(data, dict):
        return ""
    text = str(data.get("rawExcerpt") or data.get("raw_excerpt") or "").strip()
    return text[:_NOTE_FILE_CHARS]


@dataclass
class _StoredDraft:
    """Plain copy of one submission row. The session is closed before the excerpt is used."""

    filename: str
    source_hash: str
    extracted_json: str


def _note_was_edited(row: AiNoteDraftRecord) -> bool:
    return row.updated_at != row.created_at


def _empty_note_body(body: str) -> bool:
    text = (body or "").lower()
    return any(
        marker in text
        for marker in (
            "no figures were extracted",
            "pictures were not read",
            "unread fields were not filled",
            "no submission text is stored",
        )
    )


def _files_fingerprint(files: list[dict[str, str]]) -> str:
    """Changes when a file is added or its stored reading changes. The byte hash alone does not."""
    payload = json.dumps(
        [
            {
                "filename": item.get("filename") or "",
                "sourceHash": item.get("sourceHash") or "",
                "excerpt": item.get("excerpt") or "",
            }
            for item in files
        ],
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def _note_content_key(programme_id: str, section: str, fingerprint: str) -> str:
    return f"files:{programme_id}:{section}:{fingerprint}"


def _note_matches_content(idempotency_key: str, prefix: str) -> bool:
    return idempotency_key == prefix or idempotency_key.startswith(prefix + ":")


def _rewrite_unedited_empty_notes(
    programme_id: str,
    files: list[dict[str, str]],
    settings: Any,
    *,
    cedent: str = "",
    name: str = "",
    fingerprint: str = "",
    errors: list[str] | None = None,
) -> None:
    """Replace a pending fallback that still says nothing was read, unless the reviewer edited it.

    The provider call runs with no database session open.
    """
    with get_session() as db:
        rows = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == programme_id,
                AiNoteDraftRecord.status == "PENDING_REVIEW",
                AiNoteDraftRecord.trigger == "FILES",
            )
            .all()
        )
        pending: list[tuple[str, str, str]] = []
        for row in rows:
            if settings.section_modes.get(row.section) != "ON_NEW_FILES":
                continue
            if _note_was_edited(row) or not _empty_note_body(row.body):
                continue
            pending.append((row.draft_id, row.section, settings.section_instructions.get(row.section, "")))
    for draft_id, section, instruction in pending:
        web = _web_for_section(section, instruction, cedent, name)
        headline, body, provider, model, sourced_fallback, reason, accepted = _compose_from_files(
            section=section,
            instruction=instruction,
            files=files,
            web=web,
        )
        if accepted:
            _write_memo_topic(
                programme_id,
                section,
                body,
                provider=provider,
                fingerprint=fingerprint,
            )
        if reason and errors is not None and reason not in errors:
            errors.append(reason)
        sources_json = json.dumps([source.model_dump() for source in _sources_for_files(files, web)])
        with get_session() as db:
            row = db.get(AiNoteDraftRecord, draft_id)
            if row is None or row.status != "PENDING_REVIEW" or row.trigger != "FILES":
                continue
            if settings.section_modes.get(row.section) != "ON_NEW_FILES":
                continue
            if _note_was_edited(row) or not _empty_note_body(row.body):
                continue
            row.headline = headline
            row.body = body
            row.provider = provider
            row.model = model
            row.sourced_fallback = sourced_fallback
            row.sources_json = sources_json
            if fingerprint:
                new_key = _note_content_key(programme_id, row.section, fingerprint)
                clash = (
                    db.query(AiNoteDraftRecord)
                    .filter(
                        AiNoteDraftRecord.idempotency_key == new_key,
                        AiNoteDraftRecord.draft_id != row.draft_id,
                    )
                    .first()
                )
                if clash is None:
                    row.idempotency_key = new_key
            row.updated_at = row.created_at
            db.commit()


def _submission_files(programme_id: str) -> list[dict[str, str]]:
    """Stored submission text for this programme.

    Uses the excerpt already saved on the file. It does not open the file, parse
    a PDF, or read location rows. A file marked ignored is left out. The session
    is closed before this list is handed to a model call.
    """
    with get_session() as db:
        rows = (
            db.query(SubmissionDraftRecord)
            .filter(
                or_(
                    SubmissionDraftRecord.target_programme_id == programme_id,
                    SubmissionDraftRecord.confirmed_programme_id == programme_id,
                )
            )
            .order_by(SubmissionDraftRecord.created_at.asc())
            .all()
        )
        stored = [
            _StoredDraft(
                filename=row.source_filename or "submission",
                source_hash=row.source_hash or "",
                extracted_json=row.extracted_json or "{}",
            )
            for row in rows
            if not row.ignored_for_notes
        ]
    files = [
        {
            "filename": item.filename,
            "sourceHash": item.source_hash,
            "excerpt": _excerpt_from_extracted(item.extracted_json),
        }
        for item in stored
    ]
    return _bound_note_files(files)


def _bound_note_files(files: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep each excerpt, and the whole note context, inside a fixed character budget."""
    kept: list[dict[str, str]] = []
    used = 0
    for item in files:
        if used >= _NOTE_TOTAL_CHARS:
            break
        excerpt = (item.get("excerpt") or "")[:_NOTE_FILE_CHARS]
        excerpt = excerpt[: max(0, _NOTE_TOTAL_CHARS - used)]
        used += len(excerpt)
        kept.append({**item, "excerpt": excerpt})
    return kept


def _file_fallback_body(
    *,
    instruction: str,
    files: list[dict[str, str]],
    web: list[WebExcerpt],
) -> str:
    lines = [FALLBACK_OPENING, "No figure was invented."]
    if instruction:
        lines.append(f"Section instruction on file: {instruction}")
    if not files:
        lines.append("From the submission: no submission text is stored for this programme.")
    for item in files:
        excerpt = item["excerpt"].strip()
        name = item["filename"]
        if excerpt:
            lines.append(f"From the submission ({name}): {excerpt}")
        else:
            lines.append(f"From the submission ({name}): the file is on file and no figures were extracted.")
    if web:
        for item in web:
            lines.append(f"From the web ({item.url}): {item.excerpt}")
    else:
        lines.append("No public web excerpt was used.")
    return "\n".join(lines)


def _note_system_prompt(*, combined: bool, web_in_prompt: bool) -> str:
    """Crisp Markdown for the six topic boxes.

    Public-web labels are requested only when this prompt actually includes web excerpts.
    A missing fact for a topic is an empty string. Figures that are not in the excerpts stay out.
    """
    if combined:
        opening = (
            "You are writing every enabled section of a reinsurance underwriting committee note in one reply. "
            "Follow each section instruction. "
            "Use only the submission file excerpts"
        )
        opening += " and, for a section that includes web excerpts, those web excerpts. " if web_in_prompt else ". "
    else:
        opening = (
            "You are writing one section of a reinsurance underwriting committee note. "
            "Follow the section instruction. "
            "Use only the submission file excerpts"
        )
        opening += " and the web excerpts included in this prompt. " if web_in_prompt else ". "
    style = (
        "Write crisp, scannable underwriting committee notes in GitHub-Flavored Markdown. "
        "Use short bullet points with a **bold lead-in** instead of a long unbroken paragraph. "
        "Use a Markdown table when the excerpts contain structured numbers, a schedule, "
        "exposure by peril or region, layer metrics, or loss history. "
        "Do not invent a figure, a date, or a name that is not in those excerpts. "
        "Do not start a sentence with 'From the submission:'. "
        "If an excerpt has no figure, do not add one. "
    )
    if web_in_prompt:
        web = (
            "When a fact is taken from a public web excerpt included in this prompt, "
            "mark it with a short Public web context note or a (public web) label. "
            "Do not put that label on facts taken from the submission files. "
            "When a section has no web excerpts, do not mention the public web. "
            "A section instruction that disallows the web still wins: leave its web excerpts unused. "
        )
    else:
        web = "No public web excerpts were provided. Do not use the web, and do not add a public-web label. "
    if combined:
        closing = (
            "Return JSON with key sections, a list of objects with keys section, headline, and answer. "
            "Each answer is only that topic. Set answer to an empty string when the files have nothing for that topic. "
            "Do not pad an answer, and do not copy one topic into another."
        )
    else:
        closing = (
            "Return JSON with keys headline and answer. "
            "answer is only this topic. If the files have no fact for this topic, set answer to an empty string. "
            "Do not pad the answer, and do not repeat text that belongs in another topic."
        )
    return opening + style + web + closing


def _compose_from_files(
    *,
    section: str,
    instruction: str,
    files: list[dict[str, str]],
    web: list[WebExcerpt],
) -> tuple[str, str, str, str, bool, str]:
    payload: dict[str, Any] = {
        "section": section,
        "instruction": instruction,
        "submissionFiles": files,
    }
    if web:
        payload["webExcerpts"] = [
            {"title": item.title, "url": item.url, "excerpt": item.excerpt} for item in web
        ]
    system_prompt = _note_system_prompt(combined=False, web_in_prompt=bool(web))
    parsed: dict[str, Any] | None = None
    provider = "DATA_SYNTHESIS"
    model = "actuarial-deterministic-v1"
    reason = ""
    try:
        parsed, provider, model = complete_json_agnostic(
            system_prompt=system_prompt, user_payload=payload
        )
        reason = consume_provider_error()
    except Exception:
        parsed = None
        reason = consume_provider_error()
    # An empty answer is a real reply: this topic has nothing to say. A missing
    # reply is not written into the topic box.
    if isinstance(parsed, dict) and provider != "DATA_SYNTHESIS" and "answer" in parsed:
        answer = str(parsed.get("answer") or "").strip()
        headline = str(parsed.get("headline") or "").strip() or _default_headline(section)
        return headline, answer, provider, model, False, reason, True
    return (
        _default_headline(section),
        _file_fallback_body(instruction=instruction, files=files, web=web),
        "DATA_SYNTHESIS",
        "actuarial-deterministic-v1",
        True,
        reason,
        False,
    )


def _sources_for_files(files: list[dict[str, str]], web: list[WebExcerpt]) -> list[AiSourceRef]:
    sources = [
        AiSourceRef(
            id=f"submission:{item['sourceHash'] or item['filename']}",
            label="Submission",
            detail=f"{item['filename']}: {item['excerpt'][:240]}",
        )
        for item in files
    ]
    for item in web:
        sources.append(AiSourceRef(id=f"web:{item.url}", label="Public web", detail=item.excerpt[:240]))
    return sources


def _insert_file_draft(
    *,
    programme_id: str,
    section: str,
    source_hash: str,
    headline: str,
    body: str,
    provider: str,
    model: str,
    sourced_fallback: bool,
    instruction: str,
    sources: list[AiSourceRef],
    allow_repeat: bool = False,
) -> str | None:
    """Write one pending draft. The same content key does not rewrite it unless this is an explicit refresh."""
    key = f"files:{programme_id}:{section}:{source_hash}"
    now = _now()
    draft_id = f"aid-{uuid.uuid4().hex[:8]}"
    comparison = PriorBoundComparison(
        current_programme_id=programme_id,
        comparable=False,
        unavailable_reason="Draft refreshed from submission files. No renewal comparison was loaded.",
    )
    with get_session() as db:
        if not allow_repeat:
            existing = db.query(AiNoteDraftRecord).filter(AiNoteDraftRecord.idempotency_key == key).first()
            if existing is not None:
                return None
        pending = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == programme_id,
                AiNoteDraftRecord.section == section,
                AiNoteDraftRecord.status == "PENDING_REVIEW",
            )
            .order_by(AiNoteDraftRecord.created_at.desc())
            .all()
        )
        if any(_note_was_edited(row) for row in pending):
            return None
        supersedes = pending[0].draft_id if pending else None
        for row in pending:
            row.status = "SUPERSEDED"
            row.updated_at = now
        draft = AiNoteDraftRecord(
            draft_id=draft_id,
            programme_id=programme_id,
            prior_programme_id=None,
            section=section,
            category=SECTION_CATEGORY[section],
            scope="programme",
            status="PENDING_REVIEW",
            body=body,
            sourced_fallback=sourced_fallback,
            question="",
            instruction=instruction,
            headline=headline,
            sources_json=json.dumps([source.model_dump() for source in sources]),
            comparison_json=comparison.model_dump_json(),
            provider=provider,
            model=model,
            trigger="FILES",
            idempotency_key=key,
            supersedes_draft_id=supersedes,
            created_at=now,
            updated_at=now,
        )
        db.add(draft)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return None
        return draft_id


@dataclass
class _SectionJob:
    section: str
    instruction: str
    prefix: str
    web: list[WebExcerpt] = field(default_factory=list)


class _RefreshJob:
    """Progress for one manual refresh. The request returns this before the model calls finish."""

    def __init__(self, programme_id: str, total: int) -> None:
        self.programme_id = programme_id
        self._lock = threading.Lock()
        self._state = "RUNNING"
        self._completed = 0
        self._total = total
        self._draft_ids: list[str] = []
        self._provider_error = ""

    def set_total(self, total: int) -> None:
        with self._lock:
            self._total = total
            if self._completed > self._total:
                self._completed = self._total

    def begin_section_steps(self, total: int) -> None:
        """The combined call did not return every section, so count one step per section."""
        with self._lock:
            self._total = total
            self._completed = 0

    def advance(self) -> None:
        with self._lock:
            self._completed = min(self._total, self._completed + 1) if self._total else self._completed + 1

    def is_running(self) -> bool:
        with self._lock:
            return self._state == "RUNNING"

    def finish(self, draft_ids: list[str], error: str) -> None:
        with self._lock:
            self._draft_ids = list(draft_ids)
            self._provider_error = error
            self._completed = self._total
            self._state = "DONE"

    def fail(self, error: str) -> None:
        with self._lock:
            self._provider_error = error
            self._completed = self._total
            self._state = "DONE"

    def snapshot(self) -> NoteRefreshResponse:
        with self._lock:
            return NoteRefreshResponse(
                programme_id=self.programme_id,
                draft_ids=list(self._draft_ids),
                provider_error=self._provider_error,
                state=self._state,
                completed=self._completed,
                total=self._total,
            )


_refresh_jobs: dict[str, _RefreshJob] = {}
_refresh_jobs_guard = threading.Lock()


def _edited_memo_fields(programme_id: str) -> set[str]:
    """Topic boxes a person saved by hand. The session is closed before a model call."""
    with get_session() as db:
        row = db.get(UwMemoRecord, programme_id)
        raw = row.note_meta_json if row is not None else "{}"
    try:
        meta = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return set()
    if not isinstance(meta, dict):
        return set()
    return {str(item) for item in (meta.get("edited") or [])}


def _write_memo_topic(
    programme_id: str,
    section: str,
    text: str,
    *,
    provider: str,
    fingerprint: str,
) -> None:
    """Put one topic into the six boxes. A hand-saved box is left as the person wrote it.

    A provider failure must not call this. An empty string is a real answer.
    """
    field = _MEMO_FIELD.get(section)
    if field is None:
        return
    with get_session() as db:
        row = db.get(UwMemoRecord, programme_id)
        if row is None:
            row = UwMemoRecord(programme_id=programme_id, sections_json="{}", note_meta_json="{}")
            db.add(row)
        try:
            sections = json.loads(row.sections_json or "{}")
        except json.JSONDecodeError:
            sections = {}
        if not isinstance(sections, dict):
            sections = {}
        try:
            meta = json.loads(row.note_meta_json or "{}")
        except json.JSONDecodeError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        edited = {str(item) for item in (meta.get("edited") or [])}
        if field in edited:
            return
        written = meta.get("written") if isinstance(meta.get("written"), dict) else {}
        sections[field] = text
        written[field] = {"fingerprint": fingerprint, "text": text}
        meta["written"] = written
        meta["edited"] = sorted(edited)
        row.sections_json = json.dumps(sections)
        row.note_meta_json = json.dumps(meta)
        row.provider = provider or row.provider or "MANUAL"
        row.updated_by = "platform"
        row.updated_at = _now()
        db.commit()


def _sections_to_refresh(
    programme_id: str,
    settings: Any,
    fingerprint: str,
    *,
    force: bool,
) -> list[_SectionJob]:
    """Enabled sections that still need a draft. The session closes before any model call."""
    edited_boxes = _edited_memo_fields(programme_id)
    jobs: list[_SectionJob] = []
    for section in SECTION_KEYS:
        if _MEMO_FIELD.get(section) in edited_boxes:
            continue
        if settings.section_modes.get(section) != "ON_NEW_FILES":
            continue
        prefix = _note_content_key(programme_id, section, fingerprint)
        with get_session() as db:
            pending = (
                db.query(AiNoteDraftRecord)
                .filter(
                    AiNoteDraftRecord.programme_id == programme_id,
                    AiNoteDraftRecord.section == section,
                    AiNoteDraftRecord.status == "PENDING_REVIEW",
                )
                .all()
            )
            if any(_note_was_edited(row) for row in pending):
                continue
            if not force and any(_note_matches_content(row.idempotency_key or "", prefix) for row in pending):
                continue
            if not force:
                existing = db.query(AiNoteDraftRecord).filter(AiNoteDraftRecord.idempotency_key == prefix).first()
                if existing is not None:
                    continue
        jobs.append(
            _SectionJob(
                section=section,
                instruction=settings.section_instructions.get(section, ""),
                prefix=prefix,
            )
        )
    return jobs


def _manual_section_count(programme_id: str) -> int:
    """How many enabled sections a click will draft. Edited pending drafts are not counted.

    This reads settings and note rows only. It does not load files or call a model.
    """
    settings = get_ai_settings()
    with get_session() as db:
        pending = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == programme_id,
                AiNoteDraftRecord.status == "PENDING_REVIEW",
            )
            .all()
        )
        edited = {row.section for row in pending if _note_was_edited(row)}
    edited_boxes = _edited_memo_fields(programme_id)
    return sum(
        1
        for section in SECTION_KEYS
        if settings.section_modes.get(section) == "ON_NEW_FILES"
        and section not in edited
        and _MEMO_FIELD.get(section) not in edited_boxes
    )


def _local_file_result(
    section: str,
    instruction: str,
    files: list[dict[str, str]],
    web: list[WebExcerpt],
    reason: str,
) -> tuple[str, str, str, str, bool, str]:
    return (
        _default_headline(section),
        _file_fallback_body(instruction=instruction, files=files, web=web),
        "DATA_SYNTHESIS",
        "actuarial-deterministic-v1",
        True,
        reason,
        False,
    )


def _try_combined_sections(
    jobs: list[_SectionJob],
    files: list[dict[str, str]],
) -> tuple[dict[str, tuple[str, str, str, str, bool, str]] | None, str, bool]:
    """One model call for every section. Returns (by section, reason, failed_call).

    A missing or unusable reply is not a failed call: the caller drafts each section
    on its own. A provider error or timeout is a failed call and is not repeated.
    """
    payload: dict[str, Any] = {
        "submissionFiles": files,
        "sections": [
            {
                "section": job.section,
                "instruction": job.instruction,
                **(
                    {
                        "webExcerpts": [
                            {"title": item.title, "url": item.url, "excerpt": item.excerpt} for item in job.web
                        ]
                    }
                    if job.web
                    else {}
                ),
            }
            for job in jobs
        ],
    }
    system_prompt = _note_system_prompt(combined=True, web_in_prompt=any(job.web for job in jobs))
    parsed: dict[str, Any] | None = None
    provider = "DATA_SYNTHESIS"
    model = "actuarial-deterministic-v1"
    reason = ""
    try:
        parsed, provider, model = complete_json_agnostic(
            system_prompt=system_prompt, user_payload=payload
        )
        reason = consume_provider_error()
    except Exception:
        parsed = None
        reason = consume_provider_error() or "The note refresh stopped."
    found: dict[str, tuple[str, str, str, str, bool, str]] = {}
    raw_sections = parsed.get("sections") if isinstance(parsed, dict) else None
    if isinstance(raw_sections, list):
        for item in raw_sections:
            if not isinstance(item, dict):
                continue
            key = str(item.get("section") or "").strip()
            answer = str(item.get("answer") or "").strip()
            headline = str(item.get("headline") or "").strip()
            if key and "answer" in item and provider != "DATA_SYNTHESIS":
                found[key] = (headline or _default_headline(key), answer, provider, model, False, reason, True)
    if found and all(job.section in found for job in jobs):
        return found, reason, False
    if reason or provider == "DATA_SYNTHESIS" or not isinstance(parsed, dict):
        return None, reason, True
    return None, reason, False


def _draft_section_results(
    jobs: list[_SectionJob],
    files: list[dict[str, str]],
    *,
    force: bool,
    progress: _RefreshJob | None,
) -> tuple[list[tuple[str, str, str, str, bool, str]], list[str]]:
    """Draft every section. One combined call when a click asks for more than one.

    A combined reply that is not a full section list falls back to parallel calls,
    three at a time. A provider error is not repeated once per section.
    """
    errors: list[str] = []
    if force and len(jobs) > 1:
        combined, reason, failed_call = _try_combined_sections(jobs, files)
        if reason and reason not in errors:
            errors.append(reason)
        if combined is not None:
            if progress is not None:
                progress.advance()
            return [combined[job.section] for job in jobs], errors
        if failed_call:
            if progress is not None:
                progress.advance()
            return [
                _local_file_result(job.section, job.instruction, files, job.web, reason) for job in jobs
            ], errors
        if progress is not None:
            progress.begin_section_steps(len(jobs))

    if len(jobs) == 1:
        job = jobs[0]
        result = _compose_from_files(section=job.section, instruction=job.instruction, files=files, web=job.web)
        if progress is not None:
            progress.advance()
        reason = result[5]
        if reason and reason not in errors:
            errors.append(reason)
        return [result], errors

    results: list[tuple[str, str, str, str, bool, str] | None] = [None] * len(jobs)
    workers = min(3, len(jobs))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                _compose_from_files,
                section=job.section,
                instruction=job.instruction,
                files=files,
                web=job.web,
            ): index
            for index, job in enumerate(jobs)
        }
        for fut in as_completed(futures):
            index = futures[fut]
            job = jobs[index]
            try:
                results[index] = fut.result()
            except Exception:
                results[index] = _local_file_result(
                    job.section, job.instruction, files, job.web, "The note refresh stopped."
                )
            if progress is not None:
                progress.advance()
    finished: list[tuple[str, str, str, str, bool, str]] = []
    for result in results:
        assert result is not None
        finished.append(result)
        reason = result[5]
        if reason and reason not in errors:
            errors.append(reason)
    return finished, errors


def _refresh_enabled_notes(
    programme_id: str,
    store: ContractStore,
    *,
    force: bool,
    progress: _RefreshJob | None = None,
) -> tuple[list[str], str]:
    """Refresh ON_NEW_FILES sections from stored file text.

    Automatic runs skip a section whose pending draft already matches the current
    readings. An explicit refresh does not. A reviewer-edited draft is kept either way.
    Location rows are not read, and stored files are not parsed again.
    """
    settings = get_ai_settings()
    programme = store.get_contract(programme_id)
    cedent = programme.cedent_name if programme is not None else ""
    name = programme.programme_name if programme is not None else ""
    files = _submission_files(programme_id)
    fingerprint = _files_fingerprint(files)
    errors: list[str] = []
    if not force:
        _rewrite_unedited_empty_notes(
            programme_id,
            files,
            settings,
            cedent=cedent,
            name=name,
            fingerprint=fingerprint,
            errors=errors,
        )
    jobs = _sections_to_refresh(programme_id, settings, fingerprint, force=force)
    if not jobs:
        if progress is not None:
            progress.set_total(0)
        return [], "; ".join(errors)
    if progress is not None:
        # More than one section starts as one combined call. The step count
        # becomes the section count only if that call is split apart.
        progress.set_total(1 if force and len(jobs) > 1 else len(jobs))
    for job in jobs:
        job.web = _web_for_section(job.section, job.instruction, cedent, name)
    results, draft_errors = _draft_section_results(jobs, files, force=force, progress=progress)
    for reason in draft_errors:
        if reason and reason not in errors:
            errors.append(reason)
    created: list[str] = []
    for job, result in zip(jobs, results):
        headline, body, provider, model, sourced_fallback, _reason, accepted = result
        if accepted and FALLBACK_OPENING not in body:
            _write_memo_topic(
                programme_id,
                job.section,
                body,
                provider=provider,
                fingerprint=fingerprint,
            )
        token = fingerprint if not force else f"{fingerprint}:manual:{uuid.uuid4().hex[:8]}"
        draft_id = _insert_file_draft(
            programme_id=programme_id,
            section=job.section,
            source_hash=token,
            headline=headline,
            body=body,
            provider=provider,
            model=model,
            sourced_fallback=sourced_fallback,
            instruction=job.instruction,
            sources=_sources_for_files(files, job.web),
            allow_repeat=force,
        )
        if draft_id:
            created.append(draft_id)
    return created, "; ".join(errors)


def refresh_notes_for_new_file(programme_id: str, source_hash: str, store: ContractStore) -> list[str]:
    """Refresh on sections when a file is added or its reading changes.

    The same stored text does not rewrite a section. A new file, or a read that
    newly succeeds, does. An edited pending draft is left as the reviewer saved it.
    Off sections are left untouched. Listing drafts does not call this.
    Location rows are not read.
    """
    file_hash = (source_hash or "").strip()
    if not file_hash or store.get_contract(programme_id) is None:
        return []
    created, _error = _refresh_enabled_notes(programme_id, store, force=False)
    return created


def _run_manual_refresh(programme_id: str, store: ContractStore, job: _RefreshJob) -> None:
    """Draft sections off the request. Each finished section updates the job the UI polls."""
    try:
        created, error = _refresh_enabled_notes(programme_id, store, force=True, progress=job)
        job.finish(created, error)
    except Exception as exc:
        logger.warning("Note refresh stopped: %s", type(exc).__name__)
        job.fail("The note refresh stopped.")


def note_refresh_status(programme_id: str) -> NoteRefreshResponse:
    """Latest refresh for this programme. Idle when a click has not started one."""
    with _refresh_jobs_guard:
        job = _refresh_jobs.get(programme_id)
    if job is None:
        return NoteRefreshResponse(programme_id=programme_id, state="IDLE")
    return job.snapshot()


def refresh_notes_now(programme_id: str, store: ContractStore) -> NoteRefreshResponse:
    """Start a refresh and return while it is still running.

    An explicit click ignores the same-content skip. A reviewer-edited pending
    draft is not replaced. The model calls run on a background thread, so this
    does not hold the request open and does not take the upload slot. A second
    click while the first is still running returns that same progress.
    """
    programme = _require_programme(store, programme_id)
    pid = programme.programme_id
    with _refresh_jobs_guard:
        current = _refresh_jobs.get(pid)
        if current is not None and current.is_running():
            return current.snapshot()
    sections = _manual_section_count(pid)
    # One combined call covers every section, so the first snapshot is a single step.
    total = 1 if sections > 1 else sections
    job = _RefreshJob(pid, total)
    if total == 0:
        job.finish([], "")
        with _refresh_jobs_guard:
            _refresh_jobs[pid] = job
        return job.snapshot()
    with _refresh_jobs_guard:
        current = _refresh_jobs.get(pid)
        if current is not None and current.is_running():
            return current.snapshot()
        _refresh_jobs[pid] = job
    threading.Thread(
        target=_run_manual_refresh,
        args=(pid, store, job),
        daemon=True,
        name="note-refresh",
    ).start()
    return job.snapshot()


def schedule_renewal_generations(programme_id: str, store: ContractStore) -> list[str]:
    """Renewal does not draft notes. A new submission file refreshes a section that is on."""
    del programme_id, store
    return []


def _mark_generation(generation_id: str, state: str, draft_id: str | None = None) -> None:
    with get_session() as db:
        row = db.get(AiGenerationRecord, generation_id)
        if row is None or row.state != "RUNNING":
            return
        row.state = state
        row.draft_id = draft_id
        row.finished_at = _now()
        db.commit()


def _commit_generation_draft(
    generation_id: str,
    *,
    headline: str,
    body: str,
    provider: str,
    model: str,
    sourced_fallback: bool,
    instruction: str,
    sources: list[AiSourceRef],
    comparison: PriorBoundComparison,
) -> None:
    now = _now()
    draft_id = f"aid-{uuid.uuid4().hex[:8]}"
    with get_session() as db:
        generation = db.get(AiGenerationRecord, generation_id)
        if generation is None or generation.state != "RUNNING":
            return
        manual_pending = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == generation.programme_id,
                AiNoteDraftRecord.section == generation.section,
                AiNoteDraftRecord.status == "PENDING_REVIEW",
                AiNoteDraftRecord.trigger == "MANUAL",
            )
            .first()
        )
        decided = (
            db.query(AiNoteDraftRecord)
            .filter(
                AiNoteDraftRecord.programme_id == generation.programme_id,
                AiNoteDraftRecord.section == generation.section,
                AiNoteDraftRecord.status.in_(("ACCEPTED", "DISMISSED")),
            )
            .first()
        )
        existing = (
            db.query(AiNoteDraftRecord)
            .filter(AiNoteDraftRecord.idempotency_key == generation.idempotency_key)
            .first()
        )
        if manual_pending is not None or decided is not None or existing is not None:
            generation.state = "DISCARDED"
            generation.finished_at = now
            db.commit()
            return
        draft = AiNoteDraftRecord(
            draft_id=draft_id,
            programme_id=generation.programme_id,
            prior_programme_id=generation.prior_programme_id,
            section=generation.section,
            category=SECTION_CATEGORY[generation.section],
            scope="programme",
            status="PENDING_REVIEW",
            body=body,
            sourced_fallback=sourced_fallback,
            question="",
            instruction=instruction,
            headline=headline,
            sources_json=json.dumps([source.model_dump() for source in sources]),
            comparison_json=comparison.model_dump_json(),
            provider=provider,
            model=model,
            trigger="RENEWAL",
            idempotency_key=generation.idempotency_key,
            created_at=now,
            updated_at=now,
        )
        db.add(draft)
        generation.state = "FALLBACK" if sourced_fallback else "READY"
        generation.draft_id = draft_id
        generation.finished_at = now
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            _mark_generation(generation_id, "DISCARDED")


def run_renewal_generation(generation_id: str) -> None:
    """Call the provider for one renewal section. Uses a new database session."""
    store = ContractStore()
    programme_id = ""
    section = ""
    try:
        with get_session() as db:
            generation = db.get(AiGenerationRecord, generation_id)
            if generation is None or generation.state != "RUNNING":
                return
            programme_id = generation.programme_id
            section = generation.section
        programme = store.get_contract(programme_id)
        if programme is None:
            _mark_generation(generation_id, "DISCARDED")
            return
        comparison = build_comparison(store, programme)
        instruction = get_ai_settings().section_instructions.get(section, "")
        note_sources = _note_sources(store, programme_id, "programme")
        headline, body, provider, model, sourced_fallback = _compose(
            programme_id=programme_id,
            section=section,
            instruction=instruction,
            question="",
            comparison=comparison,
            note_sources=note_sources,
        )
        sources = [
            AiSourceRef(id=metric.source, label=metric.label, detail=_format_metric(metric))
            for metric in comparison.metrics
            if metric.key in SECTION_METRICS.get(section, ())
        ]
        _commit_generation_draft(
            generation_id,
            headline=headline,
            body=body,
            provider=provider,
            model=model,
            sourced_fallback=sourced_fallback,
            instruction=instruction,
            sources=sources,
            comparison=comparison,
        )
    except Exception as exc:
        log_draft_error(programme_id or "unknown", section or "unknown", exc)
        try:
            _mark_generation(generation_id, "DISCARDED")
        except Exception as mark_exc:
            log_draft_error(programme_id or "unknown", section or "unknown", mark_exc)


def update_draft_body(draft_id: str, body: str) -> AiNoteDraftOut:
    """Replace the pending draft text. Accept then appends this exact text to a note."""
    text = (body or "").strip()
    if not text:
        raise KrakenAskError(422, "Draft text is empty.")
    if len(text) > 20000:
        raise KrakenAskError(422, "Draft text is too long.")
    now = _now()
    with get_session() as db:
        row = db.get(AiNoteDraftRecord, draft_id)
        if row is None:
            raise KrakenAskError(404, "Draft not found")
        if row.status == "SUPERSEDED":
            raise KrakenAskError(409, "This draft was superseded by a later run.")
        if row.status != "PENDING_REVIEW":
            raise KrakenAskError(409, "This draft can no longer be edited.")
        row.body = text
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _draft_out(row)


def accept_draft(draft_id: str, author: str, store: ContractStore) -> AiNoteDraftOut:
    now = _now()
    del store
    with get_session() as db:
        row = db.get(AiNoteDraftRecord, draft_id)
        if row is None:
            raise KrakenAskError(404, "Draft not found")
        if row.status == "ACCEPTED":
            return _draft_out(row)
        if row.status == "SUPERSEDED":
            raise KrakenAskError(409, "This draft was superseded by a later run.")
        if row.status != "PENDING_REVIEW":
            raise KrakenAskError(409, "This draft was dismissed.")
        programme = db.get(ContractRecord, row.programme_id)
        cedent_name = programme.cedent_name if programme is not None else ""
        note_id = f"note-{uuid.uuid4().hex[:8]}"
        db.add(
            ContractNoteRecord(
                note_id=note_id,
                programme_id=row.programme_id,
                cedent_name=cedent_name,
                author=(author or "").strip() or "Underwriter",
                category=row.category,
                body=row.body,
                created_at=now,
            )
        )
        row.status = "ACCEPTED"
        row.accepted_note_id = note_id
        row.updated_at = now
        db.commit()
        db.refresh(row)
        return _draft_out(row)
