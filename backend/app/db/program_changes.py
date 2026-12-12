"""Tables for per-programme submission change history.

Imported by the change-assessment service. Startup registration is left to the
monitor: importing this module registers the tables on the shared metadata, and
``ensure_program_change_tables`` creates them if the process already started.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base
from app.db.models import _utcnow


class ProgramChangeRecord(Base):
    """One idempotent assessment of a submission against one programme.

    Financial terms are never stored here as applied values. ``applied_json``
    lists only informational fields this module itself wrote.
    """

    __tablename__ = "program_changes"
    __table_args__ = (
        Index("uq_program_changes_idempotency", "idempotency_key", unique=True),
        Index("ix_program_changes_programme_created", "programme_id", "created_at"),
        Index("ix_program_changes_draft", "draft_id"),
    )

    change_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    draft_id: Mapped[str] = mapped_column(String(80))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    source_hash: Mapped[str] = mapped_column(String(64), default="")
    outcome: Mapped[str] = mapped_column(String(40))
    link_authority: Mapped[str] = mapped_column(String(32))
    match_status: Mapped[str] = mapped_column(String(20), default="")
    door: Mapped[str] = mapped_column(String(20), default="")
    source_filename: Mapped[str] = mapped_column(String(260), default="")
    source_ref: Mapped[str] = mapped_column(String(300), default="")
    source_file_type: Mapped[str] = mapped_column(String(20), default="")
    group_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    items_json: Mapped[str] = mapped_column(Text, default="[]")
    rerun_json: Mapped[str] = mapped_column(Text, default="{}")
    applied_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ProgramChangeNoteRecord(Base):
    """Reviewable note drafted from a change. Not a contract note until accepted."""

    __tablename__ = "program_change_notes"
    __table_args__ = (Index("ix_program_change_notes_change", "change_id"),)

    note_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    change_id: Mapped[str] = mapped_column(String(40))
    programme_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="PENDING_REVIEW")
    category: Mapped[str] = mapped_column(String(30), default="UNDERWRITING")
    body: Mapped[str] = mapped_column(Text, default="")
    accepted_note_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ProgramChangeFieldWriteRecord(Base):
    """Last informational value this module wrote, so a later human value is left alone."""

    __tablename__ = "program_change_field_writes"

    write_id: Mapped[str] = mapped_column(String(180), primary_key=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    field_key: Mapped[str] = mapped_column(String(80))
    applied_value: Mapped[str] = mapped_column(Text, default="")
    change_id: Mapped[str] = mapped_column(String(40))
    source_draft_id: Mapped[str] = mapped_column(String(80))
    source_hash: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ProgramChangeRerunRecord(Base):
    """One opt-in execution for a programme, recipe hash, and applied sim set.

    A successful key is not executed again. Assessment never inserts this row.
    """

    __tablename__ = "program_change_reruns"

    rerun_key: Mapped[str] = mapped_column(String(220), primary_key=True)
    change_id: Mapped[str] = mapped_column(String(40), index=True)
    programme_id: Mapped[str] = mapped_column(String(80), index=True)
    state: Mapped[str] = mapped_column(String(20), default="RUNNING")
    base_sim_set_id: Mapped[str] = mapped_column(String(80), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


def ensure_program_change_tables() -> None:
    """Create the change-assessment tables on the current engine if they are missing."""
    from app.db import database as dbmod

    if dbmod._engine is None:
        dbmod.init_engine()
    bind = dbmod._engine
    ProgramChangeRecord.__table__.create(bind=bind, checkfirst=True)
    ProgramChangeNoteRecord.__table__.create(bind=bind, checkfirst=True)
    ProgramChangeFieldWriteRecord.__table__.create(bind=bind, checkfirst=True)
    ProgramChangeRerunRecord.__table__.create(bind=bind, checkfirst=True)
