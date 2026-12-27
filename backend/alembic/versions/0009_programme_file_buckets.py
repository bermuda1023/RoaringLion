"""Programme file buckets and legal contract stage columns on submission_drafts.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-27 11:05:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0009"
down_revision: Union[str, Sequence[str], None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in {col["name"] for col in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("submission_drafts", "folder_bucket"):
        op.add_column("submission_drafts", sa.Column("folder_bucket", sa.String(length=30), nullable=True))
    if not _has_column("submission_drafts", "contract_stage"):
        op.add_column("submission_drafts", sa.Column("contract_stage", sa.String(length=20), nullable=True))
    if not _has_column("submission_drafts", "contract_stage_source"):
        op.add_column("submission_drafts", sa.Column("contract_stage_source", sa.String(length=20), nullable=True))
    if not _has_column("submission_drafts", "stored_rel_path"):
        op.add_column("submission_drafts", sa.Column("stored_rel_path", sa.String(length=500), nullable=True))


def downgrade() -> None:
    if _has_column("submission_drafts", "stored_rel_path"):
        op.drop_column("submission_drafts", "stored_rel_path")
    if _has_column("submission_drafts", "contract_stage_source"):
        op.drop_column("submission_drafts", "contract_stage_source")
    if _has_column("submission_drafts", "contract_stage"):
        op.drop_column("submission_drafts", "contract_stage")
    if _has_column("submission_drafts", "folder_bucket"):
        op.drop_column("submission_drafts", "folder_bucket")
