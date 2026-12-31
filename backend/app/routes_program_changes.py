"""HTTP routes for programme change assessment.

The monitor includes this router. This module does not register itself on the
application and does not start email or folder polling.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.models.program_changes import (
    AcceptChangeNoteRequest,
    AssessDraftRequest,
    AssessReadyRequest,
    AssessReadyResult,
    OptInRerunRequest,
    ProgramChangeNoteOut,
    ProgramChangeOut,
)
from app.services import program_changes


def create_program_changes_router() -> APIRouter:
    router = APIRouter(prefix="/api/program-changes", tags=["program-changes"])

    @router.post("/assess", response_model=ProgramChangeOut)
    def assess_draft(payload: AssessDraftRequest) -> ProgramChangeOut:
        try:
            return program_changes.assess_intake_draft(payload.draft_id, enable_rerun=payload.enable_rerun)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/assess-ready", response_model=AssessReadyResult)
    def assess_ready(payload: AssessReadyRequest) -> AssessReadyResult:
        return program_changes.assess_ready_drafts(
            updated_since=payload.updated_since,
            enable_rerun=payload.enable_rerun,
            limit=payload.limit,
        )

    @router.get("", response_model=list[ProgramChangeOut])
    def list_changes(
        programme_id: str = Query(..., alias="programmeId", min_length=1),
        limit: int = Query(default=100, ge=1, le=200),
    ) -> list[ProgramChangeOut]:
        return program_changes.list_program_changes(programme_id, limit=limit)

    @router.get("/{change_id}", response_model=ProgramChangeOut)
    def get_change(change_id: str) -> ProgramChangeOut:
        found = program_changes.get_program_change(change_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Change not found: {change_id}")
        return found

    @router.get("/{change_id}/notes", response_model=list[ProgramChangeNoteOut])
    def list_notes(change_id: str) -> list[ProgramChangeNoteOut]:
        found = program_changes.get_program_change(change_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Change not found: {change_id}")
        return found.notes

    @router.post("/{change_id}/rerun", response_model=ProgramChangeOut)
    def opt_in_rerun(change_id: str, payload: OptInRerunRequest) -> ProgramChangeOut:
        try:
            return program_changes.opt_in_recipe_rerun(
                change_id,
                opt_in=payload.opt_in,
                base_sim_set_id=payload.base_sim_set_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/notes/{note_id}/accept", response_model=ProgramChangeNoteOut)
    def accept_note(note_id: str, payload: AcceptChangeNoteRequest | None = None) -> ProgramChangeNoteOut:
        from app.services.actor_identity import verified_actor_name

        # A signed-in name is the author. A typed one is used only when nobody is signed in.
        author = (verified_actor_name() or (payload.author if payload is not None else "Underwriter"))[:100]
        try:
            return program_changes.accept_change_note(note_id, author=author)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/notes/{note_id}/dismiss", response_model=ProgramChangeNoteOut)
    def dismiss_note(note_id: str) -> ProgramChangeNoteOut:
        try:
            return program_changes.dismiss_change_note(note_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
