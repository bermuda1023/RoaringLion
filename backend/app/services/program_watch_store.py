"""Tables owned by programme monitoring. Intake tables are not altered here."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProgramWatchSourceRecord(Base):
    __tablename__ = "program_watch_sources"

    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DISABLED")
    last_error: Mapped[str] = mapped_column(String(500), default="")
    last_tick_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProgramWatchRetryRecord(Base):
    __tablename__ = "program_watch_retries"

    item_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    attempt_count: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(500), default="")


class ProgramWatchEmailTextRecord(Base):
    """One excerpt per email group. Attachment drafts do not each store a copy."""

    __tablename__ = "program_watch_email_text"

    group_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    subject: Mapped[str] = mapped_column(String(512), default="")
    excerpt: Mapped[str] = mapped_column(Text, default="")
    body_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)


class ProgramWatchEventRecord(Base):
    __tablename__ = "program_watch_events"

    event_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(480), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    draft_id: Mapped[str] = mapped_column(String(80), index=True)
    group_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    door: Mapped[str] = mapped_column(String(20), default="")
    email_text: Mapped[str] = mapped_column(Text, default="")
    body_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ProgramWatchCursorRecord(Base):
    __tablename__ = "program_watch_cursors"

    cursor_name: Mapped[str] = mapped_column(String(40), primary_key=True)
    row_id: Mapped[str] = mapped_column(String(120), default="")
    stamp: Mapped[str] = mapped_column(String(40), default="")


class ProgramWatchRejectionRecord(Base):
    """Fingerprint of a user file that failed intake. The file itself is not moved or edited."""

    __tablename__ = "program_watch_rejections"

    fingerprint: Mapped[str] = mapped_column(String(480), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    filename: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def ensure_program_watch_schema() -> None:
    """Create monitor tables on the already-open engine. Does not migrate intake columns."""
    from app.db.database import get_session, init_engine

    init_engine()
    session = get_session()
    try:
        Base.metadata.create_all(bind=session.get_bind())
    finally:
        session.close()
