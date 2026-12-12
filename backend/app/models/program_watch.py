"""Wire models for opt-in programme email and folder monitoring.

Credentials are never on these models. The server reads them from its own environment.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models.common import CamelModel

WatchKind = Literal["DRAFT_PENDING", "DRAFT_CONFIRMED"]
SourceKind = Literal["EMAIL", "FOLDER"]
SourceStatus = Literal["DISABLED", "IDLE", "ERROR", "RETRY"]


class ProgramWatchSourceUpdate(CamelModel):
    enabled: bool


class ProgramWatchSourceOut(CamelModel):
    source_id: str
    kind: SourceKind
    programme_id: str | None = None
    enabled: bool
    status: SourceStatus
    last_error: str = ""
    last_tick_at: datetime | None = None


class ProgramWatchStatus(CamelModel):
    """Monitor status. `live_mail` stays false: this process does not open a mailbox."""

    scheduler_active: bool = False
    live_mail: bool = False
    credentials_configured: bool = False
    inbox_address: str | None = None
    provider: str = "NONE"
    email_enabled: bool = False
    sources: list[ProgramWatchSourceOut] = []
    max_messages_per_tick: int
    max_drafts_per_tick: int


class ProgramWatchEventOut(CamelModel):
    event_id: str
    kind: WatchKind
    idempotency_key: str
    programme_id: str | None = None
    confirmed_programme_id: str | None = None
    draft_id: str
    group_id: str | None = None
    group_label: str = ""
    door: str
    source_filename: str = ""
    match_status: str = ""
    subject: str = ""
    email_text: str | None = None
    body_only: bool = False
    created_at: datetime


class ProgramWatchTickResult(CamelModel):
    email_processed: int = 0
    email_failed: int = 0
    email_retried: int = 0
    folders_scanned: int = 0
    files_picked_up: int = 0
    pending_events: int = 0
    confirmed_events: int = 0
    changes_assessed: int = 0
    live_mail: bool = False


class ProgramWatchQueueResult(CamelModel):
    queued: bool
    message_id: str
    spool_name: str = Field(description="Local fixture file name. Not a mailbox id.")
