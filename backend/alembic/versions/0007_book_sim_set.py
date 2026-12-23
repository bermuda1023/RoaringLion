"""100k book-view pointer on uploaded simulation sets.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23 19:00:00.000000

Short YLTs keep their native length for standalone pricing. The mapped
100,000-year book view is stored as its own sim set; this column points at it.
Existing rows stay. Nothing is deleted.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in {col["name"] for col in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("sim_sets", "book_sim_set_id"):
        op.add_column(
            "sim_sets",
            sa.Column("book_sim_set_id", sa.String(length=80), nullable=False, server_default=""),
        )


def downgrade() -> None:
    if _has_column("sim_sets", "book_sim_set_id"):
        op.drop_column("sim_sets", "book_sim_set_id")
