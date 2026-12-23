"""Vendor region-peril key order and event-rate tables.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23 18:10:00.000000

Sim sets store the ordered key list that rp_id indexes, so vendor catalogues
such as Hawaii wind are not read as house REGION_PERILS. Event-rate tables
are keyed by vendor catalogue id. Existing rows stay. Nothing is deleted.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0006"
down_revision: Union[str, Sequence[str], None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return False
    return column in {col["name"] for col in insp.get_columns(table)}


def _has_table(table: str) -> bool:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    return table in insp.get_table_names()


def upgrade() -> None:
    if not _has_column("sim_sets", "rp_keys_json"):
        op.add_column(
            "sim_sets",
            sa.Column("rp_keys_json", sa.Text(), nullable=False, server_default="[]"),
        )
    if not _has_table("event_rate_tables"):
        op.create_table(
            "event_rate_tables",
            sa.Column("catalog_id", sa.String(length=80), nullable=False),
            sa.Column("vendor", sa.String(length=40), nullable=True),
            sa.Column("parquet_path", sa.String(length=400), nullable=False),
            sa.Column("event_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("catalog_id"),
        )


def downgrade() -> None:
    if _has_table("event_rate_tables"):
        op.drop_table("event_rate_tables")
    if _has_column("sim_sets", "rp_keys_json"):
        op.drop_column("sim_sets", "rp_keys_json")
