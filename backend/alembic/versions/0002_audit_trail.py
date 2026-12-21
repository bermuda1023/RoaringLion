"""Audit search columns on lineage manifests.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-21 22:40:00

Adds nullable columns and indexes. Existing rows keep their actor, parameters,
and breadcrumb. Category and deal id are filled from the event that was already
stored so older bind records can be found. SQLite and Postgres both accept the
nullable ADD COLUMN.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = {
    "category": sa.Column("category", sa.String(length=20), nullable=True),
    "programme_id": sa.Column("programme_id", sa.String(length=80), nullable=True),
    "layer_id": sa.Column("layer_id", sa.String(length=80), nullable=True),
    "layers_json": sa.Column("layers_json", sa.Text(), nullable=True),
    "actor_name": sa.Column("actor_name", sa.String(length=120), nullable=True),
    "summary": sa.Column("summary", sa.Text(), nullable=True),
    "before_json": sa.Column("before_json", sa.Text(), nullable=True),
    "after_json": sa.Column("after_json", sa.Text(), nullable=True),
}

_INDEXES = {
    "ix_lineage_manifests_created_at": ["created_at"],
    "ix_lineage_manifests_category_created": ["category", "created_at"],
    "ix_lineage_manifests_programme_created": ["programme_id", "created_at"],
    "ix_lineage_manifests_layer_id": ["layer_id"],
    "ix_lineage_manifests_actor_name": ["actor_name"],
    "ix_lineage_manifests_run_output": ["run_type", "output_hash"],
}


def _column_names() -> set[str]:
    bind = op.get_bind()
    return {col["name"] for col in sa.inspect(bind).get_columns("lineage_manifests")}


def _index_names() -> set[str]:
    bind = op.get_bind()
    return {idx["name"] for idx in sa.inspect(bind).get_indexes("lineage_manifests")}


def upgrade() -> None:
    present = _column_names()
    for name, column in _COLUMNS.items():
        if name not in present:
            op.add_column("lineage_manifests", column)
    present_indexes = _index_names()
    for name, cols in _INDEXES.items():
        if name not in present_indexes:
            op.create_index(name, "lineage_manifests", cols, unique=False)
    from app.services.audit_trail import backfill_lineage_indexes

    backfill_lineage_indexes(op.get_bind())


def downgrade() -> None:
    present_indexes = _index_names()
    for name in _INDEXES:
        if name in present_indexes:
            op.drop_index(name, table_name="lineage_manifests")
    present = _column_names()
    for name in _COLUMNS:
        if name in present:
            op.drop_column("lineage_manifests", name)
