"""Assess a stored submission against its programme.

There is no draft-created callback. The monitor polls ``submission_drafts`` and
calls ``assess_intake_draft`` or ``assess_ready_drafts``.

``MATCHED`` while the draft is still pending is an unverified suggestion: the
diff is stored for review and nothing on the programme is written. ``EXPLICIT``
(manual upload, watched folder, or a reviewer patch) and a ``CONFIRMED`` draft
are confirmed choices. Confirmed choices may fill an empty source path and may
add a reviewable note. They do not bind, do not change financial terms, and do
not launch a model job. Ambiguous and unresolved drafts are ignored.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError

from app.db.database import get_session
from app.db.models import ContractNoteRecord, ContractRecord, ProgrammeModelRecipeRecord, SubmissionDraftRecord
from app.db.program_changes import (
    ProgramChangeFieldWriteRecord,
    ProgramChangeNoteRecord,
    ProgramChangeRecord,
    ensure_program_change_tables,
)
from app.models.intake import IntakeExtractedData, IntakeFileKind, IntakeMatchStatus
from app.models.program_changes import (
    AssessReadyResult,
    ChangeItem,
    ProgramChangeNoteOut,
    ProgramChangeOut,
    RerunFlag,
)

_EXTERNAL_PATH = "profile.external_file_path"
_PATH_JSON_KEY = "external_file_path"
_STATED_CONFIDENCE = 0.8
_MONEY_TOLERANCE = 0.01
_NOTE_BODY_LIMIT = 4000
_RECIPE_ENTRY = "execute_programme_recipe"
_RECIPE_MACHINERY = "app.services.cat_model_recipes.execute_programme_recipe"

_FROZEN_COLUMNS = (
    "status",
    "limit",
    "attachment",
    "deposit_premium",
    "rol",
    "written_line",
    "signed_line",
    "estimated_signed_line",
    "brokerage_pct",
    "fronting_fee_pct",
    "collateral_required",
    "currency",
    "sim_set_id",
    "region_perils_json",
    "perils_json",
    "graph_json",
    "ilw_spec_json",
    "custom_tags_json",
)

def assess_intake_draft(draft_id: str, *, enable_rerun: bool = False) -> ProgramChangeOut:
    """Assess one persisted draft. Re-reading the same draft returns the same change."""
    if not draft_id or not str(draft_id).strip():
        raise ValueError("draftId is required")
    ensure_program_change_tables()
    with get_session() as db:
        draft = db.get(SubmissionDraftRecord, draft_id)
        if draft is None:
            raise KeyError(f"Submission draft not found: {draft_id}")
        out = _assess_loaded(db, draft, enable_rerun=bool(enable_rerun))
        db.commit()
        return out


def assess_ready_drafts(
    *,
    updated_since: datetime | None = None,
    enable_rerun: bool = False,
    limit: int = 50,
    after_draft_id: str | None = None,
) -> AssessReadyResult:
    """Assess pending and confirmed drafts in ``updated_at`` order.

    Does not poll a mailbox, scan a folder, or register routes. With only
    ``updated_since``, a draft at that timestamp comes back (``>=``). With
    ``after_draft_id``, the next page is rows after that id at the same
    timestamp, or any newer timestamp, so a full page can move and a later
    confirmation is not left behind. A failed call is the caller's concern:
    this function commits the page or raises before returning. The assessment
    row does not duplicate.
    """
    ensure_program_change_tables()
    capped = max(1, min(int(limit), 200))
    with get_session() as db:
        q = db.query(SubmissionDraftRecord).filter(
            SubmissionDraftRecord.status.in_(("PENDING_REVIEW", "CONFIRMED"))
        )
        if updated_since is not None and after_draft_id:
            q = q.filter(
                or_(
                    SubmissionDraftRecord.updated_at > updated_since,
                    and_(
                        SubmissionDraftRecord.updated_at == updated_since,
                        SubmissionDraftRecord.draft_id > after_draft_id,
                    ),
                )
            )
        elif updated_since is not None:
            q = q.filter(SubmissionDraftRecord.updated_at >= updated_since)
        drafts = (
            q.order_by(SubmissionDraftRecord.updated_at.asc(), SubmissionDraftRecord.draft_id.asc())
            .limit(capped)
            .all()
        )
        changes = [_assess_loaded(db, draft, enable_rerun=bool(enable_rerun)) for draft in drafts]
        db.commit()
        nxt = drafts[-1].updated_at if drafts else None
        return AssessReadyResult(changes=changes, next_updated_at=nxt)


def list_program_changes(programme_id: str, *, limit: int = 100) -> list[ProgramChangeOut]:
    ensure_program_change_tables()
    capped = max(1, min(int(limit), 200))
    with get_session() as db:
        rows = (
            db.query(ProgramChangeRecord)
            .filter(ProgramChangeRecord.programme_id == programme_id)
            .order_by(ProgramChangeRecord.created_at.desc())
            .limit(capped)
            .all()
        )
        return [_to_out(db, row) for row in rows]


def get_program_change(change_id: str) -> ProgramChangeOut | None:
    ensure_program_change_tables()
    with get_session() as db:
        row = db.get(ProgramChangeRecord, change_id)
        return _to_out(db, row) if row else None


def accept_change_note(note_id: str, *, author: str = "Underwriter") -> ProgramChangeNoteOut:
    """Insert one new contract note. Existing notes are not updated."""
    ensure_program_change_tables()
    with get_session() as db:
        note = db.get(ProgramChangeNoteRecord, note_id)
        if note is None:
            raise KeyError(f"Change note not found: {note_id}")
        change = db.get(ProgramChangeRecord, note.change_id)
        if change is None:
            raise KeyError(f"Change not found: {note.change_id}")
        if change.link_authority != "CONFIRMED_CHOICE":
            raise ValueError("Unverified programme suggestion cannot add a note.")
        if note.status == "DISMISSED":
            raise ValueError("This note was dismissed.")
        if note.status == "ACCEPTED" and note.accepted_note_id:
            out = _note_out(note, change)
            return out
        if not note.programme_id:
            raise KeyError("Change note has no programme")
        contract = db.get(ContractRecord, note.programme_id)
        if contract is None:
            raise KeyError(f"Programme not found: {note.programme_id}")
        existing_bodies = {
            row.body: row.note_id
            for row in db.query(ContractNoteRecord).filter(ContractNoteRecord.programme_id == contract.programme_id).all()
        }
        if note.body in existing_bodies:
            note.status = "ACCEPTED"
            note.accepted_note_id = existing_bodies[note.body]
            note.updated_at = _utcnow()
            db.commit()
            return _note_out(note, change)
        stored = ContractNoteRecord(
            note_id=f"note-{uuid.uuid4().hex[:8]}",
            programme_id=contract.programme_id,
            cedent_name=contract.cedent_name,
            author=(author or "Underwriter").strip()[:100] or "Underwriter",
            category=note.category,
            body=note.body,
        )
        db.add(stored)
        note.status = "ACCEPTED"
        note.accepted_note_id = stored.note_id
        note.updated_at = _utcnow()
        db.commit()
        db.refresh(note)
        return _note_out(note, change)


def dismiss_change_note(note_id: str) -> ProgramChangeNoteOut:
    ensure_program_change_tables()
    with get_session() as db:
        note = db.get(ProgramChangeNoteRecord, note_id)
        if note is None:
            raise KeyError(f"Change note not found: {note_id}")
        change = db.get(ProgramChangeRecord, note.change_id)
        if change is None:
            raise KeyError(f"Change not found: {note.change_id}")
        if note.status == "ACCEPTED":
            raise ValueError("This note was accepted.")
        if note.status != "DISMISSED":
            note.status = "DISMISSED"
            note.updated_at = _utcnow()
            db.commit()
            db.refresh(note)
        return _note_out(note, change)


def _assess_loaded(db, draft: SubmissionDraftRecord, *, enable_rerun: bool) -> ProgramChangeOut:
    extracted = _load_extracted(draft.extracted_json)
    authority, programme_id, outcome = _classify(draft)
    content_hash = _content_hash(draft, extracted)
    idem = _idempotency_key(programme_id, draft.draft_id, content_hash, authority)
    existing = (
        db.query(ProgramChangeRecord).filter(ProgramChangeRecord.idempotency_key == idem).one_or_none()
    )
    if existing is not None:
        _maybe_upgrade_rerun(db, existing, enable_rerun=enable_rerun)
        return _to_out(db, existing)

    if outcome is not None:
        row = _new_change(
            draft,
            programme_id=None,
            authority=authority,
            outcome=outcome,
            content_hash=content_hash,
            idem=idem,
            detail=_ignored_detail(outcome),
            items=[],
            rerun=_blocked_or_idle(authority, enable_rerun=enable_rerun, valid=False, keys=[]),
            applied=[],
        )
        return _insert_change(db, row)

    contract = db.get(ContractRecord, programme_id) if programme_id else None
    if contract is None:
        row = _new_change(
            draft,
            programme_id=programme_id,
            authority=authority,
            outcome="PROGRAMME_NOT_FOUND",
            content_hash=content_hash,
            idem=idem,
            detail="The programme named by this submission is not on file.",
            items=[],
            rerun=_blocked_or_idle(authority, enable_rerun=enable_rerun, valid=False, keys=[]),
            applied=[],
        )
        return _insert_change(db, row)

    duplicate = _duplicate_of(db, programme_id, content_hash, authority, draft.draft_id)
    if duplicate is not None:
        row = _new_change(
            draft,
            programme_id=programme_id,
            authority=authority,
            outcome="DUPLICATE",
            content_hash=content_hash,
            idem=idem,
            detail=f"Same submission content was already assessed as {duplicate.change_id}.",
            items=[],
            rerun=_rerun_flag(authority, enable_rerun=False, valid=False, keys=[], outcome="DUPLICATE"),
            applied=[],
        )
        return _insert_change(db, row)

    recipe = db.get(ProgrammeModelRecipeRecord, programme_id)
    items, path_value = _diff(contract, recipe, extracted, draft)
    applied: list[str] = []
    if items:
        if authority == "CONFIRMED_CHOICE" and path_value is not None:
            if _apply_external_path(db, contract, path_value, draft):
                applied.append(_EXTERNAL_PATH)
                for item in items:
                    if item.key == _EXTERNAL_PATH:
                        item.applied = True
                        item.reason = "Source path stored. Financial terms were not changed."
        outcome_value = "CHANGED"
        detail = _changed_detail(authority)
    else:
        outcome_value = "UNCHANGED"
        detail = "Nothing in this submission differs from the programme."

    model_keys = [item.key for item in items if item.kind == "MODEL_INPUT"]
    rerun = _rerun_flag(
        authority,
        enable_rerun=enable_rerun,
        valid=bool(model_keys) and outcome_value == "CHANGED",
        keys=model_keys,
        outcome=outcome_value,
        programme_id=programme_id,
    )
    row = _new_change(
        draft,
        programme_id=programme_id,
        authority=authority,
        outcome=outcome_value,
        content_hash=content_hash,
        idem=idem,
        detail=detail,
        items=items,
        rerun=rerun,
        applied=applied,
    )
    if outcome_value == "CHANGED":
        note = _draft_note(row, contract, items, authority)
        db.add(note)
    return _insert_change(db, row)


def _classify(draft: SubmissionDraftRecord) -> tuple[str, str | None, str | None]:
    """Return authority, programme id, and an ignore outcome when nothing should be assessed."""
    status = (draft.status or "").strip()
    match = (draft.match_status or "").strip()
    if status == "DISCARDED":
        return "DISCARDED", None, "IGNORED_DISCARDED"
    if status == "CONFIRMED" and draft.confirmed_programme_id:
        return "CONFIRMED_CHOICE", draft.confirmed_programme_id, None
    if match == IntakeMatchStatus.AMBIGUOUS.value:
        return "AMBIGUOUS", None, "IGNORED_AMBIGUOUS"
    if match == IntakeMatchStatus.EXPLICIT.value and draft.target_programme_id:
        return "CONFIRMED_CHOICE", draft.target_programme_id, None
    if match == IntakeMatchStatus.MATCHED.value and draft.target_programme_id and status == "PENDING_REVIEW":
        return "SUGGESTED", draft.target_programme_id, None
    if match in ("", IntakeMatchStatus.UNMATCHED.value) and not draft.target_programme_id:
        return "UNRESOLVED", None, "IGNORED_UNRESOLVED"
    if match == "" and draft.target_programme_id:
        # Legacy row, or a manual upload stored before match_status was filled.
        return "CONFIRMED_CHOICE", draft.target_programme_id, None
    return "UNRESOLVED", None, "IGNORED_UNRESOLVED"


def _diff(
    contract: ContractRecord,
    recipe: ProgrammeModelRecipeRecord | None,
    extracted: IntakeExtractedData,
    draft: SubmissionDraftRecord,
) -> tuple[list[ChangeItem], str | None]:
    items: list[ChangeItem] = []
    stated = extracted.field_confidence or {}
    file_type = (draft.source_file_type or "").upper()
    loss_file = file_type in (IntakeFileKind.YELT.value, IntakeFileKind.ELT.value)

    path_value = _path_candidate(contract, draft)
    if path_value is not None:
        current_path = _profile_path(contract.profile_json)
        items.append(
            ChangeItem(
                key=_EXTERNAL_PATH,
                kind="INFORMATIONAL",
                label="External file path",
                current=current_path or None,
                incoming=path_value,
                applied=False,
                source=f"submission:{draft.draft_id}",
                reason="Filled only when the path is empty or was last written by change assessment.",
            )
        )

    if _stated(stated, "broker") or (extracted.broker and extracted.broker.strip().casefold() != "direct"):
        incoming_broker = extracted.broker.strip()
        if incoming_broker and incoming_broker != (contract.broker or ""):
            items.append(
                ChangeItem(
                    key="broker",
                    kind="INFORMATIONAL",
                    label="Broker",
                    current=contract.broker,
                    incoming=incoming_broker,
                    source="submission.broker",
                    reason="Recorded for review. The programme broker is not changed.",
                )
            )

    if _stated(stated, "inceptionDate") and extracted.inception_date and extracted.inception_date != contract.inception_date:
        items.append(
            ChangeItem(
                key="inceptionDate",
                kind="TERMS_REVIEW",
                label="Inception",
                current=contract.inception_date,
                incoming=extracted.inception_date,
                source="submission.inception",
                reason="Contract dates are not changed.",
            )
        )
    if _stated(stated, "inceptionDate") and extracted.expiry_date and extracted.expiry_date != contract.expiry_date:
        items.append(
            ChangeItem(
                key="expiryDate",
                kind="TERMS_REVIEW",
                label="Expiry",
                current=contract.expiry_date,
                incoming=extracted.expiry_date,
                source="submission.expiry",
                reason="Contract dates are not changed.",
            )
        )

    perils_stated = loss_file or _stated(stated, "regionPerils")
    if perils_stated and extracted.perils:
        current_perils = sorted(json.loads(contract.perils_json or "[]"))
        incoming_perils = sorted({p.strip().upper() for p in extracted.perils if p and p.strip()})
        if incoming_perils and incoming_perils != current_perils:
            items.append(
                ChangeItem(
                    key="perils",
                    kind="MODELLING_TREATMENT",
                    label="Perils",
                    current=",".join(current_perils),
                    incoming=",".join(incoming_perils),
                    source="submission.perils",
                    reason=_treatment_reason(recipe),
                )
            )
    if perils_stated and extracted.region_perils:
        current_regions = sorted(json.loads(contract.region_perils_json or "[]"))
        incoming_regions = sorted({rp.strip() for rp in extracted.region_perils if rp and rp.strip() and rp != "ALL"})
        if incoming_regions and incoming_regions != current_regions:
            items.append(
                ChangeItem(
                    key="regionPerils",
                    kind="MODELLING_TREATMENT",
                    label="Region perils",
                    current=",".join(current_regions),
                    incoming=",".join(incoming_regions),
                    source="submission.regionPerils",
                    reason=_treatment_reason(recipe),
                )
            )

    recipe_perils = _recipe_perils(recipe)
    if perils_stated and recipe_perils and extracted.perils:
        incoming_perils = sorted({p.strip().upper() for p in extracted.perils if p and p.strip()})
        if incoming_perils and incoming_perils != recipe_perils:
            items.append(
                ChangeItem(
                    key="recipePerils",
                    kind="MODELLING_TREATMENT",
                    label="Recipe perils",
                    current=",".join(recipe_perils),
                    incoming=",".join(incoming_perils),
                    source="programme_model_recipes.peril_runs",
                    reason=_treatment_reason(recipe),
                )
            )

    if loss_file and draft.sim_set_id and draft.sim_set_id != contract.sim_set_id:
        items.append(
            ChangeItem(
                key="simSetId",
                kind="MODEL_INPUT",
                label="Loss source",
                current=contract.sim_set_id,
                incoming=draft.sim_set_id,
                source=f"submission.{file_type.lower()}",
                reason="Model input differs. The programme loss source is not changed and no job is launched.",
            )
        )

    tiv_item = _tiv_item(contract, recipe, extracted)
    if tiv_item is not None:
        items.append(tiv_item)

    if extracted.layers and _layers_stated(stated, extracted):
        items.extend(_financial_items(contract, extracted))

        loss_conf = stated.get("lossHistory")
        loss_ok = loss_conf is None or (isinstance(loss_conf, (int, float)) and float(loss_conf) >= _STATED_CONFIDENCE)
        if extracted.loss_history and loss_ok and any(row.event_name for row in extracted.loss_history):
            items.append(
                ChangeItem(
                    key="lossHistory",
                    kind="INFORMATIONAL",
                    label="Loss history",
                    current=None,
                    incoming=f"{len(extracted.loss_history)} event(s)",
                    source="submission.lossHistory",
                    reason="Held as a reviewable note. Claims are not written.",
                )
            )

    return items, path_value


def _financial_items(contract: ContractRecord, extracted: IntakeExtractedData) -> list[ChangeItem]:
    items: list[ChangeItem] = []
    incoming_limit = round(sum(layer.limit for layer in extracted.layers), 6)
    if abs(incoming_limit - float(contract.limit or 0.0)) > _MONEY_TOLERANCE:
        items.append(
            ChangeItem(
                key="limitM",
                kind="FINANCIAL_REVIEW",
                label="Limit",
                current=contract.limit,
                incoming=incoming_limit,
                source="submission.layers",
                reason="Financial terms are not changed.",
            )
        )
    incoming_att = round(min(layer.attachment for layer in extracted.layers), 6)
    if abs(incoming_att - float(contract.attachment or 0.0)) > _MONEY_TOLERANCE:
        items.append(
            ChangeItem(
                key="attachmentM",
                kind="FINANCIAL_REVIEW",
                label="Attachment",
                current=contract.attachment,
                incoming=incoming_att,
                source="submission.layers",
                reason="Financial terms are not changed.",
            )
        )
    incoming_prem = round(
        sum(layer.deposit_premium if layer.deposit_premium > 0 else layer.limit * (layer.rol or 0.0) for layer in extracted.layers),
        6,
    )
    if abs(incoming_prem - float(contract.deposit_premium or 0.0)) > _MONEY_TOLERANCE:
        items.append(
            ChangeItem(
                key="depositPremiumM",
                kind="FINANCIAL_REVIEW",
                label="Deposit premium",
                current=contract.deposit_premium,
                incoming=incoming_prem,
                source="submission.layers",
                reason="Financial terms are not changed.",
            )
        )
    return items


def _tiv_item(
    contract: ContractRecord,
    recipe: ProgrammeModelRecipeRecord | None,
    extracted: IntakeExtractedData,
) -> ChangeItem | None:
    stated_rows = [row for row in extracted.exposure_history if row.tiv_m is not None]
    if not stated_rows or recipe is None:
        return None
    latest = max(stated_rows, key=lambda row: row.year)
    try:
        stored = json.loads(recipe.peril_exposure_tiv_json or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(stored, dict) or not stored:
        return None
    numbers = [float(v) for v in stored.values() if isinstance(v, (int, float))]
    if not numbers:
        return None
    prior = round(sum(numbers), 4)
    incoming = float(latest.tiv_m or 0.0)
    programme_ccy = (contract.currency or "").strip().upper()
    incoming_ccy = (latest.currency or programme_ccy).strip().upper()
    if not programme_ccy or not incoming_ccy or programme_ccy != incoming_ccy:
        return ChangeItem(
            key="exposureTivM",
            kind="INFORMATIONAL",
            label="Exposure TIV",
            current=prior,
            incoming=incoming,
            source="submission.exposureHistory",
            reason="Currencies differ or one is blank, so this TIV is not a model-input change.",
        )
    if abs(incoming - prior) <= _MONEY_TOLERANCE:
        return None
    return ChangeItem(
        key="exposureTivM",
        kind="MODEL_INPUT",
        label="Exposure TIV",
        current=prior,
        incoming=round(incoming, 4),
        source="programme_model_recipes.peril_exposure_tiv",
        reason="Compared with the stored peril TIV aggregate. Location rows are not read.",
    )


def _path_candidate(contract: ContractRecord, draft: SubmissionDraftRecord) -> str | None:
    incoming = (draft.source_ref or draft.source_filename or "").strip()[:300]
    if not incoming:
        return None
    current = _profile_path(contract.profile_json)
    if current == incoming:
        return None
    return incoming


def _apply_external_path(db, contract: ContractRecord, incoming: str, draft: SubmissionDraftRecord) -> bool:
    """Write only external_file_path, and only over a blank or our own prior value."""
    frozen = {name: getattr(contract, name) for name in _FROZEN_COLUMNS}
    note_bodies = [
        (row.note_id, row.body)
        for row in db.query(ContractNoteRecord).filter(ContractNoteRecord.programme_id == contract.programme_id).all()
    ]
    raw = _profile_dict(contract.profile_json)
    current = str(raw.get(_PATH_JSON_KEY) or "").strip()
    write_id = f"{contract.programme_id}::{_EXTERNAL_PATH}"
    prior = db.get(ProgramChangeFieldWriteRecord, write_id)
    owned = prior.applied_value if prior is not None else None
    if current and current != (owned or ""):
        return False
    if current == incoming:
        return False
    raw[_PATH_JSON_KEY] = incoming
    contract.profile_json = json.dumps(raw, separators=(",", ":"), sort_keys=True)
    if prior is None:
        prior = ProgramChangeFieldWriteRecord(
            write_id=write_id,
            programme_id=contract.programme_id,
            field_key=_EXTERNAL_PATH,
            applied_value=incoming,
            change_id="",
            source_draft_id=draft.draft_id,
            source_hash=draft.source_hash or "",
        )
        db.add(prior)
    else:
        prior.applied_value = incoming
        prior.source_draft_id = draft.draft_id
        prior.source_hash = draft.source_hash or ""
        prior.updated_at = _utcnow()
    for name, value in frozen.items():
        if getattr(contract, name) != value:
            raise RuntimeError(f"Refusing to change programme field {name}")
    still = [
        (row.note_id, row.body)
        for row in db.query(ContractNoteRecord).filter(ContractNoteRecord.programme_id == contract.programme_id).all()
    ]
    if still != note_bodies:
        raise RuntimeError("Refusing to change existing notes")
    return True


def _maybe_upgrade_rerun(db, row: ProgramChangeRecord, *, enable_rerun: bool) -> None:
    if not enable_rerun or row.link_authority != "CONFIRMED_CHOICE" or row.outcome != "CHANGED":
        return
    current = RerunFlag(**json.loads(row.rerun_json or "{}"))
    if current.state != "REVIEW" or not current.valid:
        return
    upgraded = current.model_copy(
        update={
            "state": "FLAGGED",
            "enabled": True,
            "launched": False,
            "reason": "Model input change is flagged. No job was launched.",
        }
    )
    row.rerun_json = upgraded.model_dump_json()
    row.updated_at = _utcnow()
    db.flush()


def _rerun_flag(
    authority: str,
    *,
    enable_rerun: bool,
    valid: bool,
    keys: list[str],
    outcome: str,
    programme_id: str | None = None,
) -> RerunFlag:
    if authority == "SUGGESTED":
        return RerunFlag(
            state="BLOCKED",
            enabled=enable_rerun,
            launched=False,
            valid=False,
            reason="Unverified match suggestion cannot flag a rerun or launch a job.",
            machinery=_RECIPE_MACHINERY if keys else None,
            entry_point=_RECIPE_ENTRY if keys else None,
            programme_id=programme_id,
            model_input_keys=keys,
        )
    if not valid or outcome != "CHANGED":
        return RerunFlag(
            state="NOT_APPLICABLE",
            enabled=enable_rerun,
            launched=False,
            valid=False,
            reason="No genuine model input change to flag.",
            programme_id=programme_id,
        )
    if not enable_rerun:
        return RerunFlag(
            state="REVIEW",
            enabled=False,
            launched=False,
            valid=True,
            reason="Rerun flagging is off. Review the model input change. No job was launched.",
            machinery=_RECIPE_MACHINERY,
            entry_point=_RECIPE_ENTRY,
            programme_id=programme_id,
            model_input_keys=keys,
        )
    return RerunFlag(
        state="FLAGGED",
        enabled=True,
        launched=False,
        valid=True,
        reason="Model input change is flagged. No job was launched.",
        machinery=_RECIPE_MACHINERY,
        entry_point=_RECIPE_ENTRY,
        programme_id=programme_id,
        model_input_keys=keys,
    )


def _blocked_or_idle(authority: str, *, enable_rerun: bool, valid: bool, keys: list[str]) -> RerunFlag:
    if authority == "SUGGESTED":
        return _rerun_flag(authority, enable_rerun=enable_rerun, valid=valid, keys=keys, outcome="CHANGED")
    return RerunFlag(
        state="NOT_APPLICABLE",
        enabled=enable_rerun,
        launched=False,
        valid=False,
        reason="This submission is not assessed against a programme.",
    )


def _draft_note(
    change: ProgramChangeRecord,
    contract: ContractRecord,
    items: list[ChangeItem],
    authority: str,
) -> ProgramChangeNoteRecord:
    if authority == "SUGGESTED":
        head = "Unverified match suggestion. Nothing on the programme was changed."
    else:
        head = "Confirmed programme choice. Financial terms were not changed."
    lines = [
        head,
        (
            f"Source {change.door} {change.source_filename} ({change.source_hash}) "
            f"draft {change.draft_id}."
        ),
    ]
    for item in items:
        lines.append(
            f"- {item.label}: {item.incoming} versus {item.current}. {item.reason} Source {item.source}."
        )
    category = "MODELING" if any(item.kind in ("MODELLING_TREATMENT", "MODEL_INPUT") for item in items) else "UNDERWRITING"
    body = "\n".join(lines)[:_NOTE_BODY_LIMIT]
    return ProgramChangeNoteRecord(
        note_id=f"pcn-{uuid.uuid4().hex[:12]}",
        change_id=change.change_id,
        programme_id=contract.programme_id,
        status="PENDING_REVIEW",
        category=category,
        body=body,
    )


def _new_change(
    draft: SubmissionDraftRecord,
    *,
    programme_id: str | None,
    authority: str,
    outcome: str,
    content_hash: str,
    idem: str,
    detail: str,
    items: list[ChangeItem],
    rerun: RerunFlag,
    applied: list[str],
) -> ProgramChangeRecord:
    now = _utcnow()
    return ProgramChangeRecord(
        change_id=f"pch-{uuid.uuid4().hex[:12]}",
        programme_id=programme_id,
        draft_id=draft.draft_id,
        idempotency_key=idem,
        content_hash=content_hash,
        source_hash=draft.source_hash or "",
        outcome=outcome,
        link_authority=authority,
        match_status=(draft.match_status or "").strip(),
        door=draft.door or "",
        source_filename=draft.source_filename or "",
        source_ref=(draft.source_ref or "")[:300],
        source_file_type=draft.source_file_type or "",
        group_id=getattr(draft, "group_id", None),
        detail=detail,
        items_json=json.dumps([item.model_dump() for item in items]),
        rerun_json=rerun.model_dump_json(),
        applied_json=json.dumps(applied),
        created_at=now,
        updated_at=now,
    )


def _insert_change(db, row: ProgramChangeRecord) -> ProgramChangeOut:
    if row.applied_json and row.applied_json != "[]":
        write_id = f"{row.programme_id}::{_EXTERNAL_PATH}"
        prior = db.get(ProgramChangeFieldWriteRecord, write_id)
        if prior is not None and not prior.change_id:
            prior.change_id = row.change_id
    savepoint = db.begin_nested()
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        savepoint.rollback()
        found = (
            db.query(ProgramChangeRecord).filter(ProgramChangeRecord.idempotency_key == row.idempotency_key).one()
        )
        return _to_out(db, found)
    savepoint.commit()
    return _to_out(db, row)


def _duplicate_of(db, programme_id: str, content_hash: str, authority: str, draft_id: str) -> ProgramChangeRecord | None:
    return (
        db.query(ProgramChangeRecord)
        .filter(
            ProgramChangeRecord.programme_id == programme_id,
            ProgramChangeRecord.content_hash == content_hash,
            ProgramChangeRecord.link_authority == authority,
            ProgramChangeRecord.draft_id != draft_id,
            ProgramChangeRecord.outcome.in_(("CHANGED", "UNCHANGED")),
        )
        .order_by(ProgramChangeRecord.created_at.asc())
        .first()
    )


def _to_out(db, row: ProgramChangeRecord) -> ProgramChangeOut:
    notes = (
        db.query(ProgramChangeNoteRecord)
        .filter(ProgramChangeNoteRecord.change_id == row.change_id)
        .order_by(ProgramChangeNoteRecord.created_at.asc())
        .all()
    )
    items = [ChangeItem(**item) for item in json.loads(row.items_json or "[]")]
    rerun = RerunFlag(**json.loads(row.rerun_json or "{}"))
    rerun.launched = False
    return ProgramChangeOut(
        change_id=row.change_id,
        programme_id=row.programme_id,
        draft_id=row.draft_id,
        outcome=row.outcome,  # type: ignore[arg-type]
        link_authority=row.link_authority,  # type: ignore[arg-type]
        suggestion_verified=row.link_authority == "CONFIRMED_CHOICE",
        match_status=row.match_status or "",
        door=row.door or "",
        source_filename=row.source_filename or "",
        source_ref=row.source_ref or "",
        source_hash=row.source_hash or "",
        source_file_type=row.source_file_type or "",
        group_id=row.group_id,
        content_hash=row.content_hash or "",
        detail=row.detail or "",
        items=items,
        applied_fields=json.loads(row.applied_json or "[]"),
        terms_changed=False,
        job_launched=False,
        rerun=rerun,
        notes=[_note_out(note, row) for note in notes],
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _note_out(note: ProgramChangeNoteRecord, change: ProgramChangeRecord) -> ProgramChangeNoteOut:
    return ProgramChangeNoteOut(
        note_id=note.note_id,
        change_id=note.change_id,
        programme_id=note.programme_id,
        status=note.status,  # type: ignore[arg-type]
        category=note.category,
        body=note.body,
        link_authority=change.link_authority,  # type: ignore[arg-type]
        suggestion_verified=change.link_authority == "CONFIRMED_CHOICE",
        accepted_note_id=note.accepted_note_id,
        created_at=note.created_at,
        updated_at=note.updated_at,
    )


def _content_hash(draft: SubmissionDraftRecord, extracted: IntakeExtractedData) -> str:
    payload = {
        "simSetId": draft.sim_set_id or "",
        "fileType": draft.source_file_type or "",
        "sourceRef": (draft.source_ref or "")[:300],
        "extracted": extracted.model_dump(mode="json"),
    }
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _idempotency_key(programme_id: str | None, draft_id: str, content_hash: str, authority: str) -> str:
    return f"pch:{(programme_id or '-')}:{draft_id}:{content_hash}:{authority}"


def _load_extracted(raw: str | None) -> IntakeExtractedData:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return IntakeExtractedData(**data)


def _profile_dict(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _profile_path(raw: str | None) -> str:
    return str(_profile_dict(raw).get(_PATH_JSON_KEY) or "").strip()


def _stated(confidence: dict[str, float], key: str) -> bool:
    value = confidence.get(key)
    return isinstance(value, (int, float)) and float(value) >= _STATED_CONFIDENCE


def _layers_stated(confidence: dict[str, float], extracted: IntakeExtractedData) -> bool:
    if not extracted.layers:
        return False
    if "layers" not in confidence:
        return True
    return _stated(confidence, "layers")


def _recipe_perils(recipe: ProgrammeModelRecipeRecord | None) -> list[str]:
    if recipe is None:
        return []
    try:
        runs = json.loads(recipe.peril_runs_json or "[]")
    except json.JSONDecodeError:
        return []
    found: set[str] = set()
    if isinstance(runs, list):
        for run in runs:
            if isinstance(run, dict):
                for peril in run.get("perils") or []:
                    if isinstance(peril, str) and peril.strip():
                        found.add(peril.strip().upper())
    return sorted(found)


def _treatment_reason(recipe: ProgrammeModelRecipeRecord | None) -> str:
    if recipe is not None and (recipe.status or "") == "LOCKED_AT_BIND":
        return "Modelling treatment differs. The bind snapshot stays locked and is not changed."
    return "Modelling treatment differs. The recipe is not changed."


def _changed_detail(authority: str) -> str:
    if authority == "SUGGESTED":
        return "Unverified match suggestion. Programme terms were not changed."
    return "Confirmed programme choice. Financial terms were not changed."


def _ignored_detail(outcome: str) -> str:
    if outcome == "IGNORED_AMBIGUOUS":
        return "Ambiguous programme match is ignored until a person resolves it."
    if outcome == "IGNORED_DISCARDED":
        return "Discarded submission is ignored."
    return "Submission has no single programme to assess."


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)
