"""Exposure attribute slices and the seeded-demo flag.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 23:20:00.000000

County rollups gain the attribute slices written at ingest. Contracts gain
seeded_demo, set by the seeder and cleared by an upload. Existing rows stay.
Nothing is deleted.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in {col["name"] for col in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("contracts", "seeded_demo"):
        op.add_column(
            "contracts",
            sa.Column("seeded_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if not _has_column("exposure_geo_rollups", "attribute_slices_json"):
        op.add_column(
            "exposure_geo_rollups",
            sa.Column("attribute_slices_json", sa.Text(), nullable=False, server_default="[]"),
        )


def downgrade() -> None:
    if _has_column("exposure_geo_rollups", "attribute_slices_json"):
        op.drop_column("exposure_geo_rollups", "attribute_slices_json")
    if _has_column("contracts", "seeded_demo"):
        op.drop_column("contracts", "seeded_demo")
