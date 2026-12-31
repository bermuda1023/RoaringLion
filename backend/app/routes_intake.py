"""FastAPI router for the unified Submission Intake Pipeline (Drop-in, Email, Folder)."""

from __future__ import annotations

import asyncio
import hmac
import os
from typing import Callable

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from pydantic import ValidationError

from app.models.intake import (
    EmailDoorStatus,
    EmailMessageInput,
    EmailPollResult,
    FolderDoorStatus,
    FolderScanResult,
    IntakeClaimsPullRequest,
    IntakeClaimsPullResponse,
    IntakeDoor,
    IntakeDraftStatus,
    IntakeStatusResponse,
    ProgrammeWatchedFolderUpdate,
    FileBucketUpdateRequest,
    FileNotesIgnoreRequest,
    SubmissionConfirmRequest,
    SubmissionConfirmResponse,
    SubmissionDraftOut,
    SubmissionDraftUpdate,
)
from app.models.phase1 import ContractFull
from app.services.contracts import ContractStore
from app.services.intake import (
    DraftValidationError,
    PayloadTooLargeError,
    SubmissionIntakeService,
)
from app.services.intake_gate import acquire_ingest_slot, release_ingest_slot, run_exclusive, schedule_note_refresh
from app.services.intake_parsers import _provider_ready, upload_needs_picture_read
from app.services.lineage import LineageRegistry
from app.services.sim_sets import SimSetStore

CHUNK_SIZE = 256 * 1024  # 256 KB bounded streaming chunks


async def _read_request_body(request: Request) -> bytes:
    """Read a JSON body. Submission files are not rejected for size."""
    chunks: list[bytes] = []
    async for chunk in request.stream():
        if not chunk:
            continue
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_upload(upload: UploadFile) -> bytes:
    """Read an UploadFile in chunks. A submission file is not rejected for size."""
    chunks: list[bytes] = []
    while True:
        chunk = await upload.read(CHUNK_SIZE)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def create_intake_router(
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    on_cms_mutated: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/intake", tags=["submission-intake"])
    svc = SubmissionIntakeService(
        contract_store=contract_store,
        sim_store=sim_store,
        lineage=lineage,
        base_sim_id=base_sim_id,
        on_cms_mutated=on_cms_mutated,
    )

    @router.get("/status", response_model=IntakeStatusResponse)
    def intake_status() -> IntakeStatusResponse:
        return svc.get_status()

    # ── Door 1: Drop-in ──

    @router.post("/drop-in", response_model=SubmissionDraftOut)
    async def drop_in_upload(
        file: UploadFile = File(...),
        programme_id: str | None = Form(default=None),
        attach_sim_set_id: str | None = Form(default=None),
        attach: bool = Form(default=False),
        num_trials: int | None = Form(default=None),
        loss_unit: str | None = Form(default=None),
        event_catalog_id: str | None = Form(default=None),
        region: str | None = Form(default=None),
        peril: str | None = Form(default=None),
        vendor: str | None = Form(default=None),
        event_rate_file: UploadFile | None = File(default=None),
        folder_bucket: str | None = Form(default=None),
        contract_stage: str | None = Form(default=None),
        # Currency of an uploaded YELT or ELT. Left out, it is read from the file.
        currency: str | None = Form(default=None),
    ) -> SubmissionDraftOut:
        # Take the single ingest slot before reading the body, so a second upload
        # waits without a second copy of the file in memory. The wait is in a
        # worker thread; this coroutine yields, so health and CORS stay live.
        await asyncio.to_thread(acquire_ingest_slot)
        scheduled = False
        try:
            raw = await _read_upload(file)
            if not raw:
                raise HTTPException(status_code=400, detail="Uploaded file is empty.")
            rate_raw = await event_rate_file.read() if event_rate_file is not None else None
            rate_name = event_rate_file.filename if event_rate_file is not None else None
            try:
                draft = await asyncio.to_thread(
                    lambda: svc.ingest_file(
                        raw_bytes=raw,
                        filename=file.filename or "submission.bin",
                        door=IntakeDoor.DROP_IN,
                        source_ref=f"Drop-in: {file.filename or 'submission.bin'}",
                        target_programme_id=programme_id or None,
                        attach_sim_set_id=attach_sim_set_id or None,
                        attach_to_programme=bool(attach and programme_id),
                        refresh_notes=False,
                        gate_held=True,
                        num_trials=num_trials,
                        loss_unit=loss_unit,
                        event_catalog_id=event_catalog_id,
                        region=region,
                        peril=peril,
                        vendor=vendor,
                        event_rate_bytes=rate_raw or None,
                        event_rate_filename=rate_name,
                        folder_bucket=folder_bucket,
                        contract_stage=contract_stage,
                        loss_currency=currency,
                    )
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            programme_id_for_notes = draft.confirmed_programme_id or draft.target_programme_id
            source_hash = draft.source_hash
            schedule_note_refresh(
                lambda: svc._refresh_note_drafts(programme_id_for_notes, source_hash)
            )
            scheduled = True
            return draft
        finally:
            if not scheduled:
                release_ingest_slot()

    # ── Door 2: Email ──

    @router.get("/email/status", response_model=EmailDoorStatus)
    def email_status() -> EmailDoorStatus:
        return svc.get_email_status()

    @router.post("/email/ingest", response_model=list[SubmissionDraftOut])
    async def email_ingest_message(request: Request) -> list[SubmissionDraftOut]:
        """Ingest an email message (live webhook or fixture test message) through the unified pipeline."""
        raw_body = await _read_request_body(request)
        try:
            msg = EmailMessageInput.model_validate_json(raw_body)
        except ValidationError as exc:
            if any(err.get("type") in ("too_long", "string_too_long") for err in exc.errors()):
                raise HTTPException(status_code=413, detail=str(exc)) from exc
            raise HTTPException(status_code=422, detail=exc.errors()) from exc
        try:
            return await asyncio.to_thread(svc.ingest_email_message, msg)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/email/poll", response_model=EmailPollResult)
    def email_poll(
        x_intake_poll_secret: str | None = Header(default=None, alias="X-Intake-Poll-Secret"),
    ) -> EmailPollResult:
        expected = os.getenv("ROARING_LION_INTAKE_POLL_SECRET", "").strip()
        if not expected:
            raise HTTPException(
                status_code=503,
                detail="Email poll is disabled: ROARING_LION_INTAKE_POLL_SECRET is not configured on the server.",
            )
        provided = (x_intake_poll_secret or "").strip()
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: missing or invalid X-Intake-Poll-Secret header.",
            )
        try:
            return svc.poll_email_inbox()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Email poll failed: {exc}") from exc

    # ── Door 3: Watched Folder ──

    @router.get("/folder/status", response_model=FolderDoorStatus)
    def folder_status() -> FolderDoorStatus:
        return svc.get_folder_status()

    @router.put("/programmes/{programme_id}/watched-folder", response_model=ContractFull)
    def set_watched_folder(programme_id: str, req: ProgrammeWatchedFolderUpdate) -> ContractFull:
        try:
            return svc.set_programme_watched_folder(programme_id, req.watched_folder)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/folder/scan", response_model=FolderScanResult)
    def folder_scan(programme_id: str | None = Query(default=None, alias="programmeId")) -> FolderScanResult:
        return svc.scan_watched_folders(programme_id=programme_id)

    # ── Drafts Queue, Review, Confirm & Discard ──

    @router.get("/drafts", response_model=list[SubmissionDraftOut])
    def list_drafts(
        status: IntakeDraftStatus | None = Query(default=None),
        programme_id: str | None = Query(default=None, alias="programmeId"),
        door: IntakeDoor | None = Query(default=None),
        group_id: str | None = Query(default=None, alias="groupId"),
    ) -> list[SubmissionDraftOut]:
        return svc.list_drafts(status=status, programme_id=programme_id, door=door, group_id=group_id)

    @router.get("/drafts/{draft_id}", response_model=SubmissionDraftOut)
    def get_draft(draft_id: str) -> SubmissionDraftOut:
        d = svc.get_draft(draft_id)
        if not d:
            raise HTTPException(status_code=404, detail="Submission draft not found")
        return d

    @router.patch("/drafts/{draft_id}", response_model=SubmissionDraftOut)
    def update_draft(draft_id: str, patch: SubmissionDraftUpdate) -> SubmissionDraftOut:
        try:
            d = svc.update_draft(draft_id, patch)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not d:
            raise HTTPException(status_code=404, detail="Submission draft not found")
        return d

    @router.post("/drafts/{draft_id}/confirm", response_model=SubmissionConfirmResponse)
    def confirm_draft(draft_id: str, req: SubmissionConfirmRequest | None = None) -> SubmissionConfirmResponse:
        try:
            return svc.confirm_draft(draft_id, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except DraftValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/drafts/{draft_id}/ignore", response_model=SubmissionDraftOut)
    def ignore_draft_for_notes(draft_id: str, req: FileNotesIgnoreRequest) -> SubmissionDraftOut:
        """Leave this file out of AI notes and claims scanning, or include it again."""
        try:
            return svc.set_ignored_for_notes(draft_id, req.ignored)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission draft not found") from exc

    @router.patch("/drafts/{draft_id}/bucket", response_model=SubmissionDraftOut)
    def update_draft_bucket(draft_id: str, req: FileBucketUpdateRequest) -> SubmissionDraftOut:
        """Move a programme file into a folder bucket and/or override its Draft/FOT/Final contract stage."""
        try:
            return svc.update_file_bucket(
                draft_id,
                folder_bucket=req.folder_bucket,
                contract_stage=req.contract_stage,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission draft not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/drafts/{draft_id}/reread", response_model=SubmissionDraftOut)
    async def reread_draft(draft_id: str) -> SubmissionDraftOut:
        """Read a stored file again. Used when a picture read failed."""
        try:
            return await asyncio.to_thread(run_exclusive, svc.reread_draft, draft_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Submission draft not found") from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/drafts/{draft_id}/discard", response_model=SubmissionDraftOut)
    def discard_draft(draft_id: str) -> SubmissionDraftOut:
        try:
            d = svc.discard_draft(draft_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not d:
            raise HTTPException(status_code=404, detail="Submission draft not found")
        return d

    # ── Per-Client Claims Extraction (from ingested submissions or direct upload) ──

    @router.post("/claims/pull", response_model=IntakeClaimsPullResponse)
    def pull_client_claims(req: IntakeClaimsPullRequest) -> IntakeClaimsPullResponse:
        """Start a scan and return while it is still running."""
        return svc.start_claims_pull(
            programme_id=req.programme_id,
            cedent_name=req.cedent_name,
            draft_ids=req.draft_ids,
        )

    @router.get("/claims/pull", response_model=IntakeClaimsPullResponse)
    def get_claims_pull(
        programme_id: str | None = Query(default=None, alias="programmeId"),
        cedent_name: str | None = Query(default=None, alias="cedentName"),
        job_id: str | None = Query(default=None, alias="jobId"),
    ) -> IntakeClaimsPullResponse:
        """Progress for a scan or an uploaded loss run. Idle when none has run."""
        return svc.claims_pull_status(programme_id=programme_id, cedent_name=cedent_name, job_id=job_id)

    @router.post("/claims/extract", response_model=IntakeClaimsPullResponse)
    async def extract_claims_upload(
        file: UploadFile = File(...),
        programme_id: str | None = Form(default=None),
    ) -> IntakeClaimsPullResponse:
        raw = await _read_upload(file)
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        name = file.filename or "claims.bin"

        def _begin() -> IntakeClaimsPullResponse:
            # Picture files, and any file once a provider key is set, run off this
            # request. grok-4 is allowed to finish. A local parse with no key returns here.
            if upload_needs_picture_read(raw, name) or _provider_ready():
                return svc.start_claims_upload(
                    raw_bytes=raw,
                    filename=name,
                    programme_id=programme_id or None,
                )
            return svc.extract_claims_from_upload(
                raw_bytes=raw,
                filename=name,
                programme_id=programme_id or None,
            )

        return await asyncio.to_thread(_begin)

    return router
