"""Programme AIR/RMS model views beside uplift.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-23 19:40:00.000000

ViewOfRisk stays UNADJUSTED/ADJUSTED. model_views_json stores vendor native
and book sim set pointers. sim_set_id remains the active pricing table.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in {col["name"] for col in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("contracts", "model_views_json"):
        op.add_column(
            "contracts",
            sa.Column("model_views_json", sa.Text(), nullable=False, server_default="[]"),
        )
    if not _has_column("contracts", "active_model_view"):
        op.add_column(
            "contracts",
            sa.Column("active_model_view", sa.String(length=8), nullable=True),
        )


def downgrade() -> None:
    if _has_column("contracts", "active_model_view"):
        op.drop_column("contracts", "active_model_view")
    if _has_column("contracts", "model_views_json"):
        op.drop_column("contracts", "model_views_json")
