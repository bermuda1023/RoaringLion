"""Phase 2b: Live Claims Service (Versioned Estimate History + Chronological Recovery Statements)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field

from app.db.database import get_session
from app.db.models import ClaimRecord, ClaimVersionRecord
from app.engine.burn_cost import group_by_hours_clause
from app.engine.slice_runner import evaluate_deterministic_run
from app.models.common import CamelModel
from app.models.domain import DeterministicLossRow, DeterministicRunRequest, DeterministicRunResponse, ProgrammeDeal
from app.models.enums import LossSourceType, ViewOfRisk
from app.services.lineage import LineageRegistry


class ClaimCreate(CamelModel):
    claim_no: str
    programme_id: str
    event_name: str
    occurrence_datetime: str
    region_peril_key: str
    ground_up_loss: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    status: Literal["ESTIMATE", "CASE_RESERVE", "PAID", "FINAL", "OPEN"] = "ESTIMATE"
    currency: str = "USD"
    note: str = ""
    source_document: str = ""
    source_page: str = ""
    source_snippet: str = ""
    entered_name: str = ""


class ClaimRevision(CamelModel):
    ground_up_loss: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    status: Literal["ESTIMATE", "CASE_RESERVE", "PAID", "FINAL", "OPEN"]
    note: str = ""
    entered_name: str = ""


ClaimStatus = Literal["ESTIMATE", "CASE_RESERVE", "PAID", "FINAL", "OPEN"]


class ClaimUpdate(CamelModel):
    """Partial update. Omitted fields stay as stored. `layer` is ignored so older clients keep working."""

    claim_no: str | None = None
    event_name: str | None = None
    occurrence_datetime: str | None = None
    region_peril_key: str | None = None
    currency: str | None = None
    ground_up_loss: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    status: ClaimStatus | None = None
    note: str | None = None
    entered_name: str | None = None


class ClaimNotFound(Exception):
    """No claim row for this id."""


class ClaimConflictError(Exception):
    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class ClaimVersionOut(CamelModel):
    version: int
    status: str
    ground_up_loss: float
    note: str
    advised_at: datetime


class ClaimOut(CamelModel):
    claim_id: str
    claim_no: str
    programme_id: str
    event_name: str
    occurrence_datetime: str
    region_peril_key: str
    currency: str
    current_version: int
    latest_status: str
    latest_ground_up_loss: float
    source_document: str = ""
    source_page: str = ""
    source_snippet: str = ""
    versions: list[ClaimVersionOut]


class ClaimBatchImportRequest(CamelModel):
    programme_id: str
    claims: list[ClaimCreate] = Field(default_factory=list, max_length=500)
    entered_name: str = ""


class ClaimBatchImportResponse(CamelModel):
    programme_id: str
    imported_count: int
    skipped_count: int
    claims: list[ClaimOut]


class ClaimsService:
    """Versioned, append-only Live Claims ledger."""

    def _hydrate(self, db, rec: ClaimRecord) -> ClaimOut:
        vers = (
            db.query(ClaimVersionRecord)
            .filter(ClaimVersionRecord.claim_id == rec.claim_id)
            .order_by(ClaimVersionRecord.version.asc())
            .all()
        )
        latest = vers[-1] if vers else None
        return ClaimOut(
            claim_id=rec.claim_id,
            claim_no=rec.claim_no,
            programme_id=rec.programme_id,
            event_name=rec.event_name,
            occurrence_datetime=rec.occurrence_datetime,
            region_peril_key=rec.region_peril_key,
            currency=rec.currency,
            current_version=rec.current_version,
            latest_status=latest.status if latest else "ESTIMATE",
            latest_ground_up_loss=latest.ground_up_loss if latest else 0.0,
            source_document=rec.source_document or "",
            source_page=rec.source_page or "",
            source_snippet=rec.source_snippet or "",
            versions=[
                ClaimVersionOut(
                    version=v.version,
                    status=v.status,
                    ground_up_loss=v.ground_up_loss,
                    note=v.note,
                    advised_at=v.advised_at,
                )
                for v in vers
            ],
        )

    def list_claims(self, programme_id: str | None = None) -> list[ClaimOut]:
        with get_session() as db:
            q = db.query(ClaimRecord)
            if programme_id:
                q = q.filter(ClaimRecord.programme_id == programme_id)
            recs = q.order_by(ClaimRecord.occurrence_datetime.asc()).all()
            return [self._hydrate(db, r) for r in recs]

    def create_claim(self, payload: ClaimCreate) -> ClaimOut:
        cid = f"clm-{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)
        with get_session() as db:
            rec = ClaimRecord(
                claim_id=cid,
                claim_no=payload.claim_no,
                programme_id=payload.programme_id,
                event_name=payload.event_name,
                occurrence_datetime=payload.occurrence_datetime,
                region_peril_key=payload.region_peril_key,
                currency=payload.currency,
                current_version=1,
                source_document=(payload.source_document or "")[:260],
                source_page=(payload.source_page or "")[:80],
                source_snippet=(payload.source_snippet or "")[:2000],
                created_at=now,
            )
            ver = ClaimVersionRecord(
                claim_id=cid,
                version=1,
                status=payload.status,
                ground_up_loss=payload.ground_up_loss,
                note=payload.note,
                advised_at=now,
            )
            db.add(rec)
            db.add(ver)
            from app.services.audit_trail import note_claim

            note_claim(
                db,
                programme_id=payload.programme_id,
                summary=f"Claim {payload.claim_no} added",
                after={
                    "claim_no": payload.claim_no,
                    "event_name": payload.event_name,
                    "ground_up_loss": payload.ground_up_loss,
                    "status": payload.status,
                },
                actor_name=payload.entered_name,
            )
            db.commit()
            return self._hydrate(db, rec)

    def import_claims_batch(
        self,
        programme_id: str,
        payloads: list[ClaimCreate],
        *,
        entered_name: str = "",
    ) -> ClaimBatchImportResponse:
        """Atomically import a batch of claims for one programme with idempotent dedupe.

        Deduplicates both against existing claims for the programme and within the batch
        by `claim_no` (case-insensitive) and by `(occurrence_date, event_name, ground_up_loss)`.
        All inserts commit in a single transaction so a validation or DB error rolls back cleanly.
        """
        now = datetime.now(timezone.utc)
        with get_session() as db:
            existing_recs = (
                db.query(ClaimRecord)
                .filter(ClaimRecord.programme_id == programme_id)
                .all()
            )
            seen_claim_nos: set[str] = {r.claim_no.strip().lower() for r in existing_recs}
            seen_fingerprints: set[tuple[str, str, float]] = set()
            for r in existing_recs:
                latest_ver = (
                    db.query(ClaimVersionRecord)
                    .filter(ClaimVersionRecord.claim_id == r.claim_id)
                    .order_by(ClaimVersionRecord.version.desc())
                    .first()
                )
                gu = round(latest_ver.ground_up_loss, 6) if latest_ver else 0.0
                seen_fingerprints.add(
                    (r.occurrence_datetime[:10], r.event_name.strip().lower(), gu)
                )

            created_recs: list[ClaimRecord] = []
            skipped = 0
            for payload in payloads:
                if payload.programme_id != programme_id:
                    raise ValueError(
                        f"Claim '{payload.claim_no}' targets programme '{payload.programme_id}', "
                        f"expected '{programme_id}'."
                    )
                cno_key = payload.claim_no.strip().lower()
                fp = (
                    payload.occurrence_datetime[:10],
                    payload.event_name.strip().lower(),
                    round(payload.ground_up_loss, 6),
                )
                if cno_key in seen_claim_nos or fp in seen_fingerprints:
                    skipped += 1
                    continue

                seen_claim_nos.add(cno_key)
                seen_fingerprints.add(fp)
                cid = f"clm-{uuid.uuid4().hex[:8]}"
                rec = ClaimRecord(
                    claim_id=cid,
                    claim_no=payload.claim_no,
                    programme_id=programme_id,
                    event_name=payload.event_name,
                    occurrence_datetime=payload.occurrence_datetime,
                    region_peril_key=payload.region_peril_key,
                    currency=payload.currency,
                    current_version=1,
                    source_document=(payload.source_document or "")[:260],
                    source_page=(payload.source_page or "")[:80],
                    source_snippet=(payload.source_snippet or "")[:2000],
                    created_at=now,
                )
                ver = ClaimVersionRecord(
                    claim_id=cid,
                    version=1,
                    status=payload.status,
                    ground_up_loss=payload.ground_up_loss,
                    note=payload.note,
                    advised_at=now,
                )
                db.add(rec)
                db.add(ver)
                created_recs.append(rec)

            if created_recs:
                from app.services.audit_trail import note_claim

                note_claim(
                    db,
                    programme_id=programme_id,
                    summary=f"{len(created_recs)} claim{'s' if len(created_recs) != 1 else ''} imported",
                    after={"imported": len(created_recs), "skipped": skipped},
                    actor_name=entered_name,
                )
            db.commit()
            created_out = [self._hydrate(db, r) for r in created_recs]
            return ClaimBatchImportResponse(
                programme_id=programme_id,
                imported_count=len(created_out),
                skipped_count=skipped,
                claims=created_out,
            )

    def _require_text(self, value: str, *, field: str, max_len: int) -> str:
        text = value.strip()
        if not text or len(text) > max_len:
            raise ValueError(f"{field} must be 1–{max_len} characters")
        return text

    def update_claim(self, claim_id: str, patch: ClaimUpdate) -> ClaimOut:
        """Update any stored claim field. Loss, status, and note append a version when they change."""
        now = datetime.now(timezone.utc)
        changes = patch.model_dump(exclude_unset=True)
        entered = str(changes.pop("entered_name", "") or "").strip()
        with get_session() as db:
            rec = db.get(ClaimRecord, claim_id)
            if not rec:
                raise ClaimNotFound()
            before = {
                "claim_no": rec.claim_no,
                "event_name": rec.event_name,
                "occurrence_datetime": rec.occurrence_datetime,
                "region_peril_key": rec.region_peril_key,
                "currency": rec.currency,
            }
            if "claim_no" in changes:
                claim_no = self._require_text(str(changes["claim_no"] or ""), field="Claim number", max_len=80)
                clash = (
                    db.query(ClaimRecord)
                    .filter(
                        ClaimRecord.programme_id == rec.programme_id,
                        ClaimRecord.claim_no == claim_no,
                        ClaimRecord.claim_id != claim_id,
                    )
                    .first()
                )
                if clash:
                    raise ClaimConflictError(f"Claim {claim_no} already exists for this programme; revise it instead")
                rec.claim_no = claim_no
            if "event_name" in changes:
                rec.event_name = self._require_text(str(changes["event_name"] or ""), field="Event name", max_len=160)
            if "occurrence_datetime" in changes:
                rec.occurrence_datetime = self._require_text(
                    str(changes["occurrence_datetime"] or ""),
                    field="Occurrence date",
                    max_len=40,
                )
            if "region_peril_key" in changes:
                rec.region_peril_key = self._require_text(
                    str(changes["region_peril_key"] or ""),
                    field="Region peril",
                    max_len=40,
                )
            if "currency" in changes:
                rec.currency = self._require_text(str(changes["currency"] or ""), field="Currency", max_len=8)
            latest = (
                db.query(ClaimVersionRecord)
                .filter(ClaimVersionRecord.claim_id == claim_id)
                .order_by(ClaimVersionRecord.version.desc())
                .first()
            )
            previous_loss = latest.ground_up_loss if latest else 0.0
            previous_status = latest.status if latest else "ESTIMATE"
            previous_note = latest.note if latest else ""
            next_loss = float(changes["ground_up_loss"]) if "ground_up_loss" in changes else previous_loss
            next_status = str(changes["status"]) if "status" in changes else previous_status
            next_note = str(changes["note"]).strip() if "note" in changes and changes["note"] is not None else previous_note
            version_changed = (
                latest is None
                or ("ground_up_loss" in changes and round(next_loss, 6) != round(previous_loss, 6))
                or ("status" in changes and next_status != previous_status)
                or ("note" in changes and next_note != previous_note)
            )
            if version_changed:
                rec.current_version = int(rec.current_version or 0) + 1
                db.add(
                    ClaimVersionRecord(
                        claim_id=claim_id,
                        version=rec.current_version,
                        status=next_status,
                        ground_up_loss=next_loss,
                        note=next_note,
                        advised_at=now,
                    )
                )
            after = {
                "claim_no": rec.claim_no,
                "event_name": rec.event_name,
                "occurrence_datetime": rec.occurrence_datetime,
                "region_peril_key": rec.region_peril_key,
                "currency": rec.currency,
                "ground_up_loss": next_loss,
                "status": next_status,
                "note": next_note,
            }
            before = {
                **before,
                "ground_up_loss": previous_loss,
                "status": previous_status,
                "note": previous_note,
            }
            if before != after:
                from app.services.audit_trail import note_claim

                note_claim(
                    db,
                    programme_id=rec.programme_id,
                    summary=f"Claim {rec.claim_no} edited",
                    before=before,
                    after=after,
                    actor_name=entered,
                )
            db.commit()
            return self._hydrate(db, rec)

    def delete_claim(self, claim_id: str, *, entered_name: str = "") -> ClaimOut | None:
        with get_session() as db:
            rec = db.get(ClaimRecord, claim_id)
            if not rec:
                return None
            snapshot = self._hydrate(db, rec)
            from app.services.audit_trail import note_claim

            note_claim(
                db,
                programme_id=rec.programme_id,
                summary=f"Claim {rec.claim_no} deleted",
                before={
                    "claim_no": rec.claim_no,
                    "event_name": rec.event_name,
                    "ground_up_loss": snapshot.latest_ground_up_loss,
                    "status": snapshot.latest_status,
                },
                after={"deleted": True},
                actor_name=entered_name,
            )
            db.query(ClaimVersionRecord).filter(ClaimVersionRecord.claim_id == claim_id).delete(
                synchronize_session=False
            )
            db.delete(rec)
            db.commit()
            return snapshot

    def revise_claim(self, claim_id: str, rev: ClaimRevision) -> ClaimOut | None:
        now = datetime.now(timezone.utc)
        with get_session() as db:
            rec = db.get(ClaimRecord, claim_id)
            if not rec:
                return None
            previous = (
                db.query(ClaimVersionRecord)
                .filter(ClaimVersionRecord.claim_id == claim_id)
                .order_by(ClaimVersionRecord.version.desc())
                .first()
            )
            rec.current_version += 1
            ver = ClaimVersionRecord(
                claim_id=claim_id,
                version=rec.current_version,
                status=rev.status,
                ground_up_loss=rev.ground_up_loss,
                note=rev.note,
                advised_at=now,
            )
            db.add(ver)
            from app.services.audit_trail import note_claim

            note_claim(
                db,
                programme_id=rec.programme_id,
                summary=f"Claim {rec.claim_no} revised",
                before={
                    "ground_up_loss": previous.ground_up_loss if previous else None,
                    "status": previous.status if previous else None,
                    "note": previous.note if previous else "",
                },
                after={"ground_up_loss": rev.ground_up_loss, "status": rev.status, "note": rev.note},
                actor_name=rev.entered_name,
            )
            db.commit()
            return self._hydrate(db, rec)

    def evaluate_claims_for_programme(
        self,
        programme: ProgrammeDeal,
        lineage: LineageRegistry,
        hours_clause: int = 72,
    ) -> DeterministicRunResponse:
        claims = self.list_claims(programme_id=programme.programme_id)
        rows = [
            DeterministicLossRow(
                loss_id=c.claim_id,
                event_name=f"{c.event_name} [{c.claim_no} v{c.current_version}:{c.latest_status}]",
                occurrence_datetime=c.occurrence_datetime,
                region_peril_key=c.region_peril_key,
                ground_up_loss=c.latest_ground_up_loss,
                currency=c.currency,
                source_type=LossSourceType.CLAIM,
                source_ref=f"{c.claim_id}:v{c.current_version}",
            )
            for c in claims
        ]
        grouped = group_by_hours_clause(rows, hours_clause)
        return evaluate_deterministic_run(
            DeterministicRunRequest(
                programme_id=programme.programme_id,
                view=ViewOfRisk.UNADJUSTED,
                hours_clause=hours_clause,
                losses=grouped,
            ),
            programme,
            lineage,
        )
