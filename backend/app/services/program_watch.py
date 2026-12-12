"""Opt-in programme email and folder monitor.

Reuses SubmissionIntakeService ingest and the intake idempotency keys in
`watched_ingestions`. IMAP is the existing poll, and only when the email source
is enabled and credentials are configured. The periodic runner stays off until
`ROARING_LION_PROGRAM_WATCH_SCHEDULER` is set. Enabling a source does not start
that runner and does not opt into a recipe rerun.

There is no draft-created callback. A tick reads `submission_drafts` for new
pending rows and for confirmed rows, and records one event per intake key.
A failed user file is left where it is. Its fingerprint is stored separately.
"""

from __future__ import annotations

import gc
import hashlib
import imaplib
import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, exists, literal, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import load_only

from app.db.database import get_data_dir, get_session
from app.db.models import SubmissionDraftRecord, WatchedIngestionRecord
from app.models.intake import EmailMessageInput, IntakeDoor, IntakeDraftStatus, IntakeMatchStatus
from app.models.program_watch import (
    ProgramWatchEventOut,
    ProgramWatchQueueResult,
    ProgramWatchRejectionOut,
    ProgramWatchSourceOut,
    ProgramWatchStatus,
    ProgramWatchTickResult,
)
from app.services.contracts import ContractStore
from app.services.intake import (
    MAX_UPLOAD_BYTES,
    PayloadTooLargeError,
    SubmissionIntakeService,
    SUPPORTED_INTAKE_EXTS,
    _read_regular_file_nofollow,
    _safe_lstat_regular_in_root,
    get_submissions_folder_root,
    resolve_safe_watched_folder,
)
from app.services.program_watch_scheduler import (
    ProgramWatchRunner,
    deployment_opt_in,
    synthetic_enabled,
)
from app.services.intake_parsers import MAX_UPLOAD_MB
from app.services.lineage import LineageRegistry
from app.services.program_watch_store import (
    ProgramWatchCursorRecord,
    ProgramWatchEmailTextRecord,
    ProgramWatchEventRecord,
    ProgramWatchRejectionRecord,
    ProgramWatchRetryRecord,
    ProgramWatchSourceRecord,
    ensure_program_watch_schema,
    utcnow,
)
from app.services.sim_sets import SimSetStore

logger = logging.getLogger(__name__)

MAX_EMAIL_MESSAGES_PER_TICK = 5
MAX_FOLDER_PROGRAMMES_PER_TICK = 1
MAX_FOLDER_FILES_PER_TICK = 8
MAX_DRAFTS_PER_TICK = 20
MAX_EMAIL_EXCERPT_CHARS = 2_000
MAX_RETRY_ATTEMPTS = 5
RETRY_BASE_SECONDS = 2
RETRY_CAP_SECONDS = 300
_DRAFT_COLUMNS = (
    SubmissionDraftRecord.draft_id,
    SubmissionDraftRecord.door,
    SubmissionDraftRecord.status,
    SubmissionDraftRecord.target_programme_id,
    SubmissionDraftRecord.confirmed_programme_id,
    SubmissionDraftRecord.group_id,
    SubmissionDraftRecord.group_label,
    SubmissionDraftRecord.source_filename,
    SubmissionDraftRecord.match_status,
    SubmissionDraftRecord.created_at,
    SubmissionDraftRecord.decided_at,
)

_QUOTE_OR_NOISE = re.compile(r"^(>|sent from my iphone|sent from my ipad|get outlook for)", re.I)


def retry_delay_seconds(attempt: int) -> float:
    """Backoff for a transient item. Tests may replace this with a zero delay."""
    power = max(0, attempt - 1)
    return float(min(RETRY_CAP_SECONDS, RETRY_BASE_SECONDS * (2**power)))


def relevant_email_text(subject: str, body: str, attachments: list[tuple[str, bytes]]) -> str | None:
    """Text that is not already the attachment bytes and not a quoted chain.

    Returned only when the message has attachments. A body-only message keeps
    its text on the single `email_body.txt` draft.
    """
    if not attachments:
        return None
    kept: list[str] = []
    subject_norm = " ".join(subject.split()).lower()
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or _QUOTE_OR_NOISE.match(stripped):
            continue
        if " ".join(stripped.split()).lower() == subject_norm:
            continue
        kept.append(stripped)
    text = "\n".join(kept).strip()
    if len(text) > MAX_EMAIL_EXCERPT_CHARS:
        text = text[:MAX_EMAIL_EXCERPT_CHARS]
    if not text:
        return None
    norm = " ".join(text.split()).lower()
    for filename, raw in attachments:
        if Path(filename).suffix.lower() not in {".txt", ".csv"}:
            continue
        att_norm = " ".join(raw.decode("utf-8", errors="ignore").split()).lower()
        if norm and norm in att_norm:
            return None
    return text


class ProgramWatchService:
    def __init__(
        self,
        *,
        contract_store: ContractStore,
        sim_store: SimSetStore,
        lineage: LineageRegistry,
        base_sim_id: str,
        on_cms_mutated=None,
    ) -> None:
        ensure_program_watch_schema()
        self.intake = SubmissionIntakeService(
            contract_store=contract_store,
            sim_store=sim_store,
            lineage=lineage,
            base_sim_id=base_sim_id,
            on_cms_mutated=on_cms_mutated,
        )
        self.contract_store = contract_store
        self._runner = ProgramWatchRunner(self)
        self._excerpt_events_this_tick = 0

    # ── configuration ──

    def status(self) -> ProgramWatchStatus:
        email = self.intake.get_email_status()
        sources = self.list_sources()
        email_row = next((s for s in sources if s.source_id == "email"), None)
        email_enabled = bool(email_row and email_row.enabled)
        return ProgramWatchStatus(
            scheduler_opt_in=deployment_opt_in(),
            scheduler_active=self._runner.running(),
            scheduler_interval_seconds=self._runner.interval_seconds if self._runner.running() else 0,
            live_mail=bool(email.connected and email_enabled),
            credentials_configured=bool(email.connected),
            inbox_address=email.inbox_address,
            provider=email.provider if email.connected else "NONE",
            email_enabled=email_enabled,
            synthetic_enabled=synthetic_enabled(),
            sources=sources,
            max_messages_per_tick=MAX_EMAIL_MESSAGES_PER_TICK,
            max_drafts_per_tick=MAX_DRAFTS_PER_TICK,
        )

    def start_scheduler(self, *, interval_seconds: float | None = None) -> bool:
        """Start the single runner. Enabling a source does not call this."""
        return self._runner.start(interval_seconds=interval_seconds)

    def start_scheduler_if_deployed(self) -> bool:
        """Start only when the deployment flag is set. Source enablement is not that flag."""
        if not deployment_opt_in():
            return False
        return self.start_scheduler()

    def stop_scheduler(self, timeout: float = 5.0) -> None:
        self._runner.stop(timeout=timeout)

    def list_sources(self) -> list[ProgramWatchSourceOut]:
        self._ensure_email_source()
        with get_session() as db:
            rows = db.query(ProgramWatchSourceRecord).order_by(ProgramWatchSourceRecord.source_id).all()
            return [self._source_out(r) for r in rows]

    def set_email_enabled(self, enabled: bool) -> ProgramWatchSourceOut:
        self._ensure_email_source()
        return self._set_enabled("email", enabled)

    def set_folder_enabled(self, programme_id: str, enabled: bool) -> ProgramWatchSourceOut:
        if self.contract_store.get_contract(programme_id) is None:
            raise KeyError(f"Programme not found: {programme_id}")
        source_id = f"folder:{programme_id}"
        with get_session() as db:
            row = db.get(ProgramWatchSourceRecord, source_id)
            if row is None:
                row = ProgramWatchSourceRecord(
                    source_id=source_id,
                    kind="FOLDER",
                    programme_id=programme_id,
                    enabled=enabled,
                    status="IDLE" if enabled else "DISABLED",
                )
                db.add(row)
            else:
                row.enabled = enabled
                row.status = "IDLE" if enabled else "DISABLED"
                if not enabled:
                    row.last_error = ""
            db.commit()
            db.refresh(row)
            return self._source_out(row)

    def queue_synthetic_email(self, msg: EmailMessageInput) -> ProgramWatchQueueResult:
        """Park one fixture message. A later tick ingests it. No socket is opened."""
        message_id = (msg.message_id or "").strip()
        if not message_id:
            raise ValueError("Synthetic email requires messageId so intake idempotency keys stay stable.")
        if len(msg.attachments) > 10:
            raise PayloadTooLargeError("Synthetic email exceeds the attachment count limit.")
        spool = self._spool_dir()
        spool.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:32] + ".queued.json"
        path = spool / name
        raw = msg.model_dump_json()
        if len(raw.encode("utf-8")) > MAX_UPLOAD_BYTES + 1024 * 1024:
            raise PayloadTooLargeError(f"Synthetic email exceeds the {MAX_UPLOAD_MB} MB intake limit.")
        path.write_text(raw, encoding="utf-8")
        return ProgramWatchQueueResult(queued=True, message_id=message_id, spool_name=name)

    def list_events(
        self,
        *,
        kind: str | None = None,
        programme_id: str | None = None,
        limit: int = 50,
    ) -> list[ProgramWatchEventOut]:
        limit = max(1, min(limit, 100))
        with get_session() as db:
            q = db.query(ProgramWatchEventRecord).options(
                load_only(
                    ProgramWatchEventRecord.event_id,
                    ProgramWatchEventRecord.kind,
                    ProgramWatchEventRecord.idempotency_key,
                    ProgramWatchEventRecord.programme_id,
                    ProgramWatchEventRecord.draft_id,
                    ProgramWatchEventRecord.group_id,
                    ProgramWatchEventRecord.door,
                    ProgramWatchEventRecord.email_text,
                    ProgramWatchEventRecord.body_only,
                    ProgramWatchEventRecord.payload_json,
                    ProgramWatchEventRecord.created_at,
                )
            )
            if kind:
                q = q.filter(ProgramWatchEventRecord.kind == kind)
            if programme_id:
                q = q.filter(ProgramWatchEventRecord.programme_id == programme_id)
            rows = q.order_by(ProgramWatchEventRecord.created_at.desc(), ProgramWatchEventRecord.event_id.desc()).limit(limit).all()
            return [self._event_out(r) for r in rows]

    # ── tick ──

    def tick(self) -> ProgramWatchTickResult:
        """One bounded pass. Overlaps are skipped so only one tick runs."""
        if not self._runner.try_lock(1):
            return ProgramWatchTickResult(busy=True)
        try:
            return self._tick_once()
        finally:
            self._runner.unlock()

    def _tick_once(self) -> ProgramWatchTickResult:
        self._excerpt_events_this_tick = 0
        result = ProgramWatchTickResult()
        try:
            processed, failed, retried, live = self._poll_mailbox()
            if synthetic_enabled():
                spool_processed, spool_failed, spool_retried = self._drain_email_spool()
                processed += spool_processed
                failed += spool_failed
                retried += spool_retried
            result.email_processed = processed
            result.email_failed = failed
            result.email_retried = retried
            result.live_mail = live
        except Exception:
            logger.exception("Email pass failed")
            self._mark_source("email", "ERROR", "Email pass failed.")
        try:
            scanned, picked, rejected = self._scan_one_folder()
            result.folders_scanned = scanned
            result.files_picked_up = picked
            result.files_rejected = rejected
        except Exception:
            logger.exception("Folder pass failed")
        try:
            result.pending_events = self._emit_pending() + self._excerpt_events_this_tick
            result.confirmed_events = self._emit_confirmed()
        except Exception:
            logger.exception("Draft event pass failed")
        # Email excerpt events for this tick are already committed, one message
        # at a time. Assessment runs only after that, so every message in the
        # tick is visible together.
        result.changes_assessed = self._assess_changes()
        gc.collect()
        return result

    def _poll_mailbox(self) -> tuple[int, int, int, bool]:
        """Call the existing IMAP poll when the email source is on and credentials exist."""
        if not self._source_enabled("email"):
            return 0, 0, 0, False
        email = self.intake.get_email_status()
        if not email.connected:
            return 0, 0, 0, False
        try:
            polled = self.intake.poll_email_inbox(
                max_messages=MAX_EMAIL_MESSAGES_PER_TICK,
                on_message=self._remember_imap_message,
            )
        except (OSError, OperationalError, imaplib.IMAP4.error) as exc:
            self._schedule_retry("email:imap", str(exc))
            self._mark_source("email", "RETRY", str(exc))
            return 0, 0, 1, False
        self._clear_retry("email:imap")
        if polled.processed_count:
            self._mark_source("email", "IDLE", "")
        return polled.processed_count, 0, 0, bool(polled.connected)

    def _remember_imap_message(
        self,
        *,
        message_id: str,
        subject: str,
        body_text: str,
        attachments: list[tuple[str, bytes]],
        drafts: list,
    ) -> None:
        """Store commentary and commit the excerpt event before the next message.

        Intake calls this after each message is ingested, including when one poll
        returns several messages. Assessment runs only after those commits.
        """
        body_only = not attachments
        excerpt = "" if body_only else (relevant_email_text(subject, body_text, attachments) or "")
        group_id = next((d.group_id for d in drafts if getattr(d, "group_id", None)), None)
        group_id = group_id or self.intake._email_group_id(message_id)
        self._store_email_text(group_id, subject=subject, excerpt=excerpt, body_only=body_only)
        self._commit_excerpt_events(drafts)
        del attachments

    def _drain_email_spool(self) -> tuple[int, int, int]:
        if not synthetic_enabled() or not self._source_enabled("email"):
            return 0, 0, 0
        now = utcnow()
        paths = sorted(self._spool_dir().glob("*.queued.json"))[: MAX_EMAIL_MESSAGES_PER_TICK * 2]
        processed = failed = retried = 0
        examined = 0
        for path in paths:
            if examined >= MAX_EMAIL_MESSAGES_PER_TICK:
                break
            attempt_count, next_attempt_at, last_error = self._retry_state(path.name)
            if next_attempt_at and _as_utc(next_attempt_at) > now:
                retried += 1
                continue
            if attempt_count >= MAX_RETRY_ATTEMPTS:
                self._fail_spool(path, last_error or "Retry limit reached.")
                failed += 1
                examined += 1
                continue
            examined += 1
            try:
                self._ingest_spool_file(path)
            except (PayloadTooLargeError, ValueError, UnicodeError) as exc:
                self._fail_spool(path, str(exc))
                failed += 1
                continue
            except (OSError, OperationalError) as exc:
                self._schedule_retry(path.name, str(exc))
                retried += 1
                self._mark_source("email", "RETRY", str(exc))
                break
            else:
                self._clear_retry(path.name)
                processed += 1
        if processed or failed:
            self._mark_source("email", "IDLE", "")
        return processed, failed, retried

    def _ingest_spool_file(self, path: Path) -> None:
        size = path.stat().st_size
        if size > MAX_UPLOAD_BYTES + 1024 * 1024:
            raise PayloadTooLargeError(f"Spool file exceeds the {MAX_UPLOAD_MB} MB intake limit.")
        msg = EmailMessageInput.model_validate_json(path.read_text(encoding="utf-8"))
        attachments = [(att.filename, _decode_attachment(att.content_base64)) for att in msg.attachments]
        body_only = not attachments
        excerpt = None if body_only else relevant_email_text(msg.subject, msg.body_text, attachments)
        del attachments
        drafts = self.intake.ingest_email_message(msg)
        group_id = next((d.group_id for d in drafts if d.group_id), None)
        if group_id:
            self._store_email_text(group_id, subject=msg.subject, excerpt=excerpt or "", body_only=body_only)
        self._commit_excerpt_events(drafts)
        del drafts
        path.unlink(missing_ok=True)
        gc.collect()

    def _scan_one_folder(self) -> tuple[int, int, int]:
        enabled = self._enabled_folder_programme_ids()
        if not enabled:
            return 0, 0, 0
        programme_id = self._next_folder_programme(enabled)
        source_id = f"folder:{programme_id}"
        contract = self.contract_store.get_contract(programme_id)
        if contract is None or not contract.watched_folder:
            self._mark_source(source_id, "ERROR", "Programme has no watched folder.")
            self._remember_folder_cursor(programme_id)
            return 1, 0, 0
        try:
            picked, rejected = self._ingest_folder_files(programme_id, contract.watched_folder)
        except (OSError, OperationalError) as exc:
            self._schedule_retry(source_id, str(exc))
            self._mark_source(source_id, "RETRY", str(exc))
            return 0, 0, 0
        self._clear_retry(source_id)
        if rejected and picked == 0:
            self._mark_source(source_id, "ERROR", "A file failed intake and was left in place.")
        else:
            self._mark_source(source_id, "IDLE", "")
        self._remember_folder_cursor(programme_id)
        gc.collect()
        return 1, picked, rejected

    def _ingest_folder_files(self, programme_id: str, watched_folder: str) -> tuple[int, int]:
        """Ingest new files with the intake folder key. A failure does not touch the file."""
        cleaned, folder = resolve_safe_watched_folder(watched_folder)
        root = get_submissions_folder_root()
        if not folder.is_dir():
            return 0, 0
        known = self._known_folder_keys(programme_id)
        rejected = self._rejected_fingerprints(programme_id)
        scan_token = uuid.uuid4().hex[:12]
        group_id = "grp-folder-" + hashlib.sha256(f"{programme_id}:{scan_token}".encode()).hexdigest()[:16]
        picked = 0
        rejected_now = 0
        examined = 0
        for path in sorted(folder.iterdir()):
            if examined >= MAX_FOLDER_FILES_PER_TICK:
                break
            if path.name.startswith(".") or path.suffix.lower() not in SUPPORTED_INTAKE_EXTS:
                continue
            st = _safe_lstat_regular_in_root(path, root)
            if st is None or st.st_size > MAX_UPLOAD_BYTES:
                continue
            ext_key = f"folder:{programme_id}:{path.name}:{st.st_mtime_ns}:{st.st_size}"
            if ext_key in known or ext_key in rejected:
                continue
            examined += 1
            read_res = _read_regular_file_nofollow(path, root, MAX_UPLOAD_BYTES)
            if read_res is None:
                continue
            raw, _st_after = read_res
            try:
                draft = self.intake.ingest_file(
                    raw_bytes=raw,
                    filename=path.name,
                    door=IntakeDoor.FOLDER,
                    source_ref=f"{cleaned}/{path.name}",
                    target_programme_id=programme_id,
                    dedup_key=ext_key,
                    group_id=group_id,
                    group_label=cleaned[:300],
                    match_status=IntakeMatchStatus.EXPLICIT.value,
                    skip_auto_match=True,
                    explicit_programme_id=programme_id,
                )
            except (OSError, OperationalError):
                raise
            except Exception as exc:
                self._record_rejection(ext_key, programme_id, path.name, str(exc))
                rejected.add(ext_key)
                rejected_now += 1
                continue
            known.add(ext_key)
            picked += 1
            del draft
            del raw
        return picked, rejected_now

    def list_rejections(self, *, programme_id: str | None = None, limit: int = 50) -> list[ProgramWatchRejectionOut]:
        limit = max(1, min(limit, 100))
        with get_session() as db:
            q = db.query(ProgramWatchRejectionRecord)
            if programme_id:
                q = q.filter(ProgramWatchRejectionRecord.programme_id == programme_id)
            rows = q.order_by(ProgramWatchRejectionRecord.created_at.desc()).limit(limit).all()
            return [
                ProgramWatchRejectionOut(
                    fingerprint=row.fingerprint,
                    programme_id=row.programme_id,
                    filename=row.filename or "",
                    detail=row.detail or "",
                    created_at=row.created_at,
                )
                for row in rows
            ]

    def _assess_changes(self) -> int:
        """Call change assessment. A failed call leaves the cursor where it was.

        The stored stamp is the last successful draft's ``updated_at``. The
        next call keeps other drafts on that timestamp (ids after the last
        one) and any newer ``updated_at``, including a confirmation. A failed
        call does not move the stamp or the id.
        """
        from app.services import program_changes as changes

        stamp, after_id = self._read_assess_cursor()
        try:
            result = changes.assess_ready_drafts(
                updated_since=stamp,
                enable_rerun=False,
                limit=MAX_DRAFTS_PER_TICK,
                after_draft_id=after_id,
            )
        except Exception:
            logger.exception("Change assessment failed; assessment cursor was not moved")
            return 0
        if not result.changes or result.next_updated_at is None:
            return 0
        self._write_assess_cursor(result.next_updated_at, result.changes[-1].draft_id)
        return len(result.changes)

    def _read_assess_cursor(self) -> tuple[datetime | None, str | None]:
        with get_session() as db:
            row = db.get(ProgramWatchCursorRecord, "assess_ready")
            if row is None or not (row.stamp or "").strip():
                return None, None
            try:
                stamp = datetime.fromisoformat(row.stamp)
            except ValueError:
                return None, None
            after = (row.row_id or "").strip() or None
            return stamp, after

    def _write_assess_cursor(self, stamp: datetime, after_draft_id: str) -> None:
        raw = stamp.isoformat()
        with get_session() as db:
            row = db.get(ProgramWatchCursorRecord, "assess_ready")
            if row is None:
                db.add(ProgramWatchCursorRecord(cursor_name="assess_ready", stamp=raw, row_id=after_draft_id))
            else:
                row.stamp = raw
                row.row_id = after_draft_id
            db.commit()

    def _emit_pending(self) -> int:
        emitted = 0
        with get_session() as db:
            rows = self._drafts_missing_event(db, confirmed=False, limit=MAX_DRAFTS_PER_TICK)
            for rec in rows:
                key = self._canonical_key(db, rec.draft_id)
                if not key:
                    continue
                text_row = self._text_row(db, rec.group_id)
                include_text = bool(
                    text_row
                    and text_row.excerpt
                    and not text_row.body_only
                    and key == self._earliest_group_key(db, rec.group_id)
                )
                if self._insert_event(
                    db,
                    key=key,
                    kind="DRAFT_PENDING",
                    rec=rec,
                    email_text=text_row.excerpt if include_text and text_row else "",
                    body_only=bool(text_row and text_row.body_only),
                    programme_id=rec.target_programme_id,
                ):
                    emitted += 1
        return emitted

    def _emit_confirmed(self) -> int:
        emitted = 0
        with get_session() as db:
            rows = self._drafts_missing_event(db, confirmed=True, limit=MAX_DRAFTS_PER_TICK)
            for rec in rows:
                key = self._canonical_key(db, rec.draft_id)
                if not key:
                    continue
                pending_key = key
                if not self._event_exists(db, pending_key):
                    text_row = self._text_row(db, rec.group_id)
                    include_text = bool(
                        text_row
                        and text_row.excerpt
                        and not text_row.body_only
                        and key == self._earliest_group_key(db, rec.group_id)
                    )
                    self._insert_event(
                        db,
                        key=pending_key,
                        kind="DRAFT_PENDING",
                        rec=rec,
                        email_text=text_row.excerpt if include_text and text_row else "",
                        body_only=bool(text_row and text_row.body_only),
                        programme_id=rec.target_programme_id,
                    )
                if self._insert_event(
                    db,
                    key=f"{key}@confirmed",
                    kind="DRAFT_CONFIRMED",
                    rec=rec,
                    email_text="",
                    body_only=False,
                    programme_id=rec.confirmed_programme_id or rec.target_programme_id,
                ):
                    emitted += 1
        return emitted

    # ── persistence helpers ──

    def _drafts_missing_event(self, db, *, confirmed: bool, limit: int) -> list[SubmissionDraftRecord]:
        status = IntakeDraftStatus.CONFIRMED.value if confirmed else IntakeDraftStatus.PENDING_REVIEW.value
        suffix = "@confirmed" if confirmed else ""
        key_match = WatchedIngestionRecord.external_key
        if suffix:
            key_match = WatchedIngestionRecord.external_key.op("||")(literal(suffix))
        already = exists(
            select(ProgramWatchEventRecord.event_id).where(
                and_(
                    ProgramWatchEventRecord.idempotency_key == key_match,
                    WatchedIngestionRecord.draft_id == SubmissionDraftRecord.draft_id,
                    WatchedIngestionRecord.draft_id != "QUARANTINED",
                )
            )
        )
        has_key = exists(
            select(WatchedIngestionRecord.id).where(
                and_(
                    WatchedIngestionRecord.draft_id == SubmissionDraftRecord.draft_id,
                    WatchedIngestionRecord.draft_id != "QUARANTINED",
                )
            )
        )
        order_col = SubmissionDraftRecord.decided_at if confirmed else SubmissionDraftRecord.created_at
        return (
            db.query(SubmissionDraftRecord)
            .options(load_only(*_DRAFT_COLUMNS))
            .filter(
                SubmissionDraftRecord.status == status,
                SubmissionDraftRecord.door.in_([IntakeDoor.EMAIL.value, IntakeDoor.FOLDER.value]),
                has_key,
                ~already,
            )
            .order_by(order_col, SubmissionDraftRecord.draft_id)
            .limit(limit)
            .all()
        )

    def _insert_event(
        self,
        db,
        *,
        key: str,
        kind: str,
        rec: SubmissionDraftRecord,
        email_text: str,
        body_only: bool,
        programme_id: str | None,
    ) -> bool:
        if self._event_exists(db, key):
            return False
        payload = {
            "subject": rec.group_label or "",
            "sourceFilename": rec.source_filename,
            "matchStatus": rec.match_status or "",
            "groupLabel": rec.group_label or "",
            "targetProgrammeId": rec.target_programme_id,
            "confirmedProgrammeId": rec.confirmed_programme_id,
        }
        db.add(
            ProgramWatchEventRecord(
                event_id=f"pwe-{uuid.uuid4().hex[:16]}",
                idempotency_key=key[:480],
                kind=kind,
                programme_id=programme_id,
                draft_id=rec.draft_id,
                group_id=rec.group_id,
                door=rec.door,
                email_text=(email_text or "")[:MAX_EMAIL_EXCERPT_CHARS],
                body_only=body_only,
                payload_json=json.dumps(payload),
                created_at=utcnow(),
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return False
        return True

    def _event_exists(self, db, key: str) -> bool:
        return (
            db.query(ProgramWatchEventRecord.event_id)
            .filter(ProgramWatchEventRecord.idempotency_key == key)
            .first()
            is not None
        )

    def _canonical_key(self, db, draft_id: str) -> str | None:
        row = (
            db.query(WatchedIngestionRecord)
            .filter(
                WatchedIngestionRecord.draft_id == draft_id,
                WatchedIngestionRecord.draft_id != "QUARANTINED",
            )
            .order_by(WatchedIngestionRecord.created_at, WatchedIngestionRecord.id)
            .first()
        )
        return row.external_key if row else None

    def _earliest_group_key(self, db, group_id: str | None) -> str | None:
        if not group_id:
            return None
        draft_ids = [
            r.draft_id
            for r in db.query(SubmissionDraftRecord.draft_id).filter(SubmissionDraftRecord.group_id == group_id).all()
        ]
        if not draft_ids:
            return None
        row = (
            db.query(WatchedIngestionRecord)
            .filter(
                WatchedIngestionRecord.draft_id.in_(draft_ids),
                WatchedIngestionRecord.draft_id != "QUARANTINED",
            )
            .order_by(WatchedIngestionRecord.created_at, WatchedIngestionRecord.id)
            .first()
        )
        return row.external_key if row else None

    def _commit_excerpt_events(self, drafts: list) -> None:
        """Commit one pending event per draft before the caller continues.

        Each draft uses its own transaction, so an earlier message in the same
        tick stays committed if a later one fails.
        """
        for draft in drafts:
            draft_id = getattr(draft, "draft_id", None)
            if not draft_id or draft_id == "QUARANTINED":
                continue
            with get_session() as db:
                rec = db.get(SubmissionDraftRecord, draft_id)
                if rec is None or rec.door != IntakeDoor.EMAIL.value:
                    continue
                key = self._canonical_key(db, draft_id)
                if not key:
                    continue
                text_row = self._text_row(db, rec.group_id)
                include_text = bool(
                    text_row
                    and text_row.excerpt
                    and not text_row.body_only
                    and key == self._earliest_group_key(db, rec.group_id)
                )
                if self._insert_event(
                    db,
                    key=key,
                    kind="DRAFT_PENDING",
                    rec=rec,
                    email_text=text_row.excerpt if include_text and text_row else "",
                    body_only=bool(text_row and text_row.body_only),
                    programme_id=rec.target_programme_id,
                ):
                    self._excerpt_events_this_tick += 1

    def _text_row(self, db, group_id: str | None) -> ProgramWatchEmailTextRecord | None:
        if not group_id:
            return None
        return db.get(ProgramWatchEmailTextRecord, group_id)

    def _store_email_text(self, group_id: str, *, subject: str, excerpt: str, body_only: bool) -> None:
        with get_session() as db:
            row = db.get(ProgramWatchEmailTextRecord, group_id)
            if row is None:
                db.add(
                    ProgramWatchEmailTextRecord(
                        group_id=group_id,
                        subject=(subject or "")[:512],
                        excerpt=(excerpt or "")[:MAX_EMAIL_EXCERPT_CHARS],
                        body_only=body_only,
                    )
                )
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()

    def _known_folder_keys(self, programme_id: str) -> set[str]:
        prefix = f"folder:{programme_id}:"
        safe_id = programme_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_prefix = f"folder:{safe_id}:"
        with get_session() as db:
            return {
                r.external_key
                for r in db.query(WatchedIngestionRecord.external_key)
                .filter(WatchedIngestionRecord.external_key.like(like_prefix + "%", escape="\\"))
                .all()
                if r.external_key.startswith(prefix)
            }

    def _rejected_fingerprints(self, programme_id: str) -> set[str]:
        with get_session() as db:
            rows = (
                db.query(ProgramWatchRejectionRecord.fingerprint)
                .filter(ProgramWatchRejectionRecord.programme_id == programme_id)
                .all()
            )
            return {row.fingerprint for row in rows}

    def _record_rejection(self, fingerprint: str, programme_id: str, filename: str, detail: str) -> None:
        with get_session() as db:
            if db.get(ProgramWatchRejectionRecord, fingerprint[:480]) is not None:
                return
            db.add(
                ProgramWatchRejectionRecord(
                    fingerprint=fingerprint[:480],
                    programme_id=programme_id,
                    filename=(filename or "")[:300],
                    detail=(detail or "")[:500],
                    created_at=utcnow(),
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()

    def _ensure_email_source(self) -> None:
        with get_session() as db:
            if db.get(ProgramWatchSourceRecord, "email") is None:
                db.add(
                    ProgramWatchSourceRecord(
                        source_id="email",
                        kind="EMAIL",
                        programme_id=None,
                        enabled=False,
                        status="DISABLED",
                    )
                )
                try:
                    db.commit()
                except IntegrityError:
                    db.rollback()

    def _set_enabled(self, source_id: str, enabled: bool) -> ProgramWatchSourceOut:
        with get_session() as db:
            row = db.get(ProgramWatchSourceRecord, source_id)
            if row is None:
                raise KeyError(source_id)
            row.enabled = enabled
            row.status = "IDLE" if enabled else "DISABLED"
            if not enabled:
                row.last_error = ""
            db.commit()
            db.refresh(row)
            return self._source_out(row)

    def _source_enabled(self, source_id: str) -> bool:
        with get_session() as db:
            row = db.get(ProgramWatchSourceRecord, source_id)
            return bool(row and row.enabled)

    def _enabled_folder_programme_ids(self) -> list[str]:
        with get_session() as db:
            rows = (
                db.query(ProgramWatchSourceRecord)
                .filter(ProgramWatchSourceRecord.kind == "FOLDER", ProgramWatchSourceRecord.enabled.is_(True))
                .order_by(ProgramWatchSourceRecord.programme_id)
                .all()
            )
            return [r.programme_id for r in rows if r.programme_id]

    def _next_folder_programme(self, enabled: list[str]) -> str:
        with get_session() as db:
            cursor = db.get(ProgramWatchCursorRecord, "folder_rr")
            last = cursor.row_id if cursor else ""
        later = [pid for pid in enabled if pid > last]
        return later[0] if later else enabled[0]

    def _remember_folder_cursor(self, programme_id: str) -> None:
        with get_session() as db:
            row = db.get(ProgramWatchCursorRecord, "folder_rr")
            if row is None:
                db.add(ProgramWatchCursorRecord(cursor_name="folder_rr", row_id=programme_id))
            else:
                row.row_id = programme_id
            db.commit()

    def _mark_source(self, source_id: str, status: str, error: str) -> None:
        with get_session() as db:
            row = db.get(ProgramWatchSourceRecord, source_id)
            if row is None:
                return
            row.status = status
            row.last_error = (error or "")[:500]
            row.last_tick_at = utcnow()
            db.commit()

    def _retry_state(self, item_key: str) -> tuple[int, datetime | None, str]:
        with get_session() as db:
            row = db.get(ProgramWatchRetryRecord, item_key)
            if row is None:
                return 0, None, ""
            return row.attempt_count, row.next_attempt_at, row.last_error or ""

    def _schedule_retry(self, item_key: str, error: str) -> None:
        with get_session() as db:
            row = db.get(ProgramWatchRetryRecord, item_key)
            if row is None:
                row = ProgramWatchRetryRecord(item_key=item_key, attempt_count=0)
                db.add(row)
            row.attempt_count += 1
            row.last_error = (error or "")[:500]
            row.next_attempt_at = utcnow() + timedelta(seconds=retry_delay_seconds(row.attempt_count))
            db.commit()

    def _clear_retry(self, item_key: str) -> None:
        with get_session() as db:
            row = db.get(ProgramWatchRetryRecord, item_key)
            if row is not None:
                db.delete(row)
                db.commit()

    def _fail_spool(self, path: Path, error: str) -> None:
        failed_dir = self._spool_dir() / "failed"
        failed_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.move(str(path), str(failed_dir / path.name))
        self._clear_retry(path.name)
        self._mark_source("email", "ERROR", error)

    def _spool_dir(self) -> Path:
        override = os.getenv("ROARING_LION_PROGRAM_WATCH_SPOOL", "").strip()
        return Path(override) if override else get_data_dir() / "program_watch_spool"

    @staticmethod
    def _source_out(row: ProgramWatchSourceRecord) -> ProgramWatchSourceOut:
        return ProgramWatchSourceOut(
            source_id=row.source_id,
            kind=row.kind,  # type: ignore[arg-type]
            programme_id=row.programme_id,
            enabled=row.enabled,
            status=row.status,  # type: ignore[arg-type]
            last_error=row.last_error or "",
            last_tick_at=row.last_tick_at,
        )

    @staticmethod
    def _event_out(row: ProgramWatchEventRecord) -> ProgramWatchEventOut:
        try:
            payload = json.loads(row.payload_json or "{}")
        except json.JSONDecodeError:
            payload = {}
        text = (row.email_text or "").strip()
        return ProgramWatchEventOut(
            event_id=row.event_id,
            kind=row.kind,  # type: ignore[arg-type]
            idempotency_key=row.idempotency_key,
            programme_id=row.programme_id,
            confirmed_programme_id=payload.get("confirmedProgrammeId"),
            draft_id=row.draft_id,
            group_id=row.group_id,
            group_label=payload.get("groupLabel") or "",
            door=row.door,
            source_filename=payload.get("sourceFilename") or "",
            match_status=payload.get("matchStatus") or "",
            subject=payload.get("subject") or "",
            email_text=text or None,
            body_only=bool(row.body_only),
            created_at=row.created_at,
        )


def _decode_attachment(content_base64: str) -> bytes:
    import base64

    compact = "".join(content_base64.split())
    return base64.b64decode(compact, validate=True)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
