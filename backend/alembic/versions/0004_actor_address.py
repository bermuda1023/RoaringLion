"""Caller address on business audit rows.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 23:30:00

Nullable columns only. Existing rows are not rewritten and gain no address.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set[str]:
    bind = op.get_bind()
    if table not in sa.inspect(bind).get_table_names():
        return set()
    return {col["name"] for col in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    lineage = _columns("lineage_manifests")
    if "actor_address" not in lineage:
        op.add_column("lineage_manifests", sa.Column("actor_address", sa.String(length=64), nullable=True))
    if "system_job" not in lineage:
        op.add_column("lineage_manifests", sa.Column("system_job", sa.String(length=80), nullable=True))
    indexes = {idx["name"] for idx in sa.inspect(op.get_bind()).get_indexes("lineage_manifests")}
    if "ix_lineage_manifests_actor_address" not in indexes:
        op.create_index(
            "ix_lineage_manifests_actor_address",
            "lineage_manifests",
            ["actor_address"],
            unique=False,
        )
    fund = _columns("fund_assumption_changes")
    if fund and "actor_address" not in fund:
        op.add_column("fund_assumption_changes", sa.Column("actor_address", sa.String(length=64), nullable=True))


def downgrade() -> None:
    fund = _columns("fund_assumption_changes")
    if "actor_address" in fund:
        op.drop_column("fund_assumption_changes", "actor_address")
    indexes = {idx["name"] for idx in sa.inspect(op.get_bind()).get_indexes("lineage_manifests")}
    if "ix_lineage_manifests_actor_address" in indexes:
        op.drop_index("ix_lineage_manifests_actor_address", table_name="lineage_manifests")
    lineage = _columns("lineage_manifests")
    if "system_job" in lineage:
        op.drop_column("lineage_manifests", "system_job")
    if "actor_address" in lineage:
        op.drop_column("lineage_manifests", "actor_address")
