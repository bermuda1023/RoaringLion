"""Wire models for programme change assessment. JSON is camelCase."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models.common import CamelModel

LinkAuthority = Literal["SUGGESTED", "CONFIRMED_CHOICE", "AMBIGUOUS", "UNRESOLVED", "DISCARDED"]
ChangeOutcome = Literal[
    "CHANGED",
    "UNCHANGED",
    "DUPLICATE",
    "IGNORED_AMBIGUOUS",
    "IGNORED_UNRESOLVED",
    "IGNORED_DISCARDED",
    "PROGRAMME_NOT_FOUND",
]
ChangeItemKind = Literal[
    "INFORMATIONAL",
    "TERMS_REVIEW",
    "FINANCIAL_REVIEW",
    "MODELLING_TREATMENT",
    "MODEL_INPUT",
]
RerunState = Literal[
    "REVIEW",
    "FLAGGED",
    "BLOCKED",
    "NOT_APPLICABLE",
    "REFUSED",
    "FAILED",
    "EXECUTED",
    "DUPLICATE",
]
ChangeNoteStatus = Literal["PENDING_REVIEW", "ACCEPTED", "DISMISSED"]


class ChangeItem(CamelModel):
    key: str
    kind: ChangeItemKind
    label: str
    current: str | float | None = None
    incoming: str | float | None = None
    applied: bool = False
    source: str
    reason: str = ""


class RerunFlag(CamelModel):
    state: RerunState
    enabled: bool = False
    launched: bool = False
    valid: bool = False
    opt_in: bool = False
    refusal_code: str | None = None
    reason: str = ""
    machinery: str | None = None
    entry_point: str | None = None
    programme_id: str | None = None
    model_input_keys: list[str] = Field(default_factory=list)


class ProgramChangeNoteOut(CamelModel):
    note_id: str
    change_id: str
    programme_id: str | None = None
    status: ChangeNoteStatus
    category: str
    body: str
    link_authority: LinkAuthority
    suggestion_verified: bool
    accepted_note_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ProgramChangeOut(CamelModel):
    change_id: str
    programme_id: str | None = None
    draft_id: str
    outcome: ChangeOutcome
    link_authority: LinkAuthority
    suggestion_verified: bool
    match_status: str = ""
    door: str = ""
    source_filename: str = ""
    source_ref: str = ""
    source_hash: str = ""
    source_file_type: str = ""
    group_id: str | None = None
    content_hash: str = ""
    detail: str = ""
    items: list[ChangeItem] = Field(default_factory=list)
    applied_fields: list[str] = Field(default_factory=list)
    terms_changed: bool = False
    job_launched: bool = False
    rerun: RerunFlag
    notes: list[ProgramChangeNoteOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AssessDraftRequest(CamelModel):
    draft_id: str = Field(min_length=1, max_length=80)
    enable_rerun: bool = False


class AssessReadyRequest(CamelModel):
    updated_since: datetime | None = None
    enable_rerun: bool = False
    limit: int = Field(default=50, ge=1, le=200)


class AssessReadyResult(CamelModel):
    changes: list[ProgramChangeOut] = Field(default_factory=list)
    next_updated_at: datetime | None = None


class AcceptChangeNoteRequest(CamelModel):
    author: str = Field(default="Underwriter", max_length=100)


class OptInRerunRequest(CamelModel):
    """A flagged label is not enough. ``optIn`` must be true."""

    opt_in: bool = False
    base_sim_set_id: str | None = Field(default=None, max_length=80)
