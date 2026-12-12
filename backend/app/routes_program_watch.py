"""HTTP surface for programme monitoring.

The periodic runner starts only when the deployment flag is set. This router
does not dial IMAP itself. A tick calls the existing intake poll when the email
source is enabled and credentials are configured. The synthetic door is off
unless the test flag is set.
"""

from __future__ import annotations

from typing import Callable

from fastapi import APIRouter, HTTPException, Query

from app.models.intake import EmailMessageInput
from app.models.program_watch import (
    ProgramWatchEventOut,
    ProgramWatchQueueResult,
    ProgramWatchRejectionOut,
    ProgramWatchSourceOut,
    ProgramWatchSourceUpdate,
    ProgramWatchStatus,
    ProgramWatchTickResult,
)
from app.services.program_watch_scheduler import synthetic_enabled
from app.services.contracts import ContractStore
from app.services.intake import PayloadTooLargeError
from app.services.lineage import LineageRegistry
from app.services.program_watch import ProgramWatchService
from app.services.sim_sets import SimSetStore


def create_program_watch_router(
    *,
    contract_store: ContractStore,
    sim_store: SimSetStore,
    lineage: LineageRegistry,
    base_sim_id: str,
    on_cms_mutated: Callable[[], None] | None = None,
) -> tuple[APIRouter, ProgramWatchService]:
    router = APIRouter(prefix="/api/program-watch", tags=["program-watch"])
    svc = ProgramWatchService(
        contract_store=contract_store,
        sim_store=sim_store,
        lineage=lineage,
        base_sim_id=base_sim_id,
        on_cms_mutated=on_cms_mutated,
    )

    @router.get("/status", response_model=ProgramWatchStatus)
    def watch_status() -> ProgramWatchStatus:
        return svc.status()

    @router.get("/sources", response_model=list[ProgramWatchSourceOut])
    def list_sources() -> list[ProgramWatchSourceOut]:
        return svc.list_sources()

    @router.put("/sources/email", response_model=ProgramWatchSourceOut)
    def set_email_source(body: ProgramWatchSourceUpdate) -> ProgramWatchSourceOut:
        return svc.set_email_enabled(body.enabled)

    @router.put("/sources/folders/{programme_id}", response_model=ProgramWatchSourceOut)
    def set_folder_source(programme_id: str, body: ProgramWatchSourceUpdate) -> ProgramWatchSourceOut:
        try:
            return svc.set_folder_enabled(programme_id, body.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/tick", response_model=ProgramWatchTickResult)
    def tick() -> ProgramWatchTickResult:
        return svc.tick()

    @router.get("/events", response_model=list[ProgramWatchEventOut])
    def list_events(
        kind: str | None = Query(default=None),
        programme_id: str | None = Query(default=None, alias="programmeId"),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> list[ProgramWatchEventOut]:
        if kind is not None and kind not in ("DRAFT_PENDING", "DRAFT_CONFIRMED"):
            raise HTTPException(status_code=422, detail="kind must be DRAFT_PENDING or DRAFT_CONFIRMED.")
        return svc.list_events(kind=kind, programme_id=programme_id, limit=limit)

    @router.get("/rejections", response_model=list[ProgramWatchRejectionOut])
    def list_rejections(
        programme_id: str | None = Query(default=None, alias="programmeId"),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> list[ProgramWatchRejectionOut]:
        return svc.list_rejections(programme_id=programme_id, limit=limit)

    @router.post("/synthetic/email", response_model=ProgramWatchQueueResult)
    def queue_synthetic_email(body: EmailMessageInput) -> ProgramWatchQueueResult:
        """Queue a fixture message. Disabled unless the test flag is set."""
        if not synthetic_enabled():
            raise HTTPException(status_code=404, detail="Synthetic email is disabled.")
        try:
            return svc.queue_synthetic_email(body)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router, svc
