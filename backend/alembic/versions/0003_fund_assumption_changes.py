"""fund assumption change history

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21 22:45:00.000000

The ORM table landed with fund yield, fees, and technical rates. 0002 only
adds audit columns on lineage manifests, so a fresh Alembic database never
created this table.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "fund_assumption_changes" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "fund_assumption_changes",
        sa.Column("change_id", sa.String(length=40), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entered_name", sa.String(length=120), nullable=False),
        sa.Column("collateral_yield_pct", sa.Float(), nullable=False),
        sa.Column("management_fee_pct", sa.Float(), nullable=False),
        sa.Column("performance_fee_pct", sa.Float(), nullable=False),
        sa.Column("performance_hurdle_pct", sa.Float(), nullable=False),
        sa.Column("target_return_on_capital", sa.Float(), nullable=True),
        sa.Column("brokerage_pct", sa.Float(), nullable=True),
        sa.Column("fronting_and_tax_pct", sa.Float(), nullable=True),
        sa.Column("operating_expense_pct", sa.Float(), nullable=True),
        sa.Column("margin_pct", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("change_id"),
    )
    op.create_index(
        "ix_fund_assumption_changes_changed_at",
        "fund_assumption_changes",
        ["changed_at"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    if "fund_assumption_changes" not in sa.inspect(bind).get_table_names():
        return
    op.drop_index("ix_fund_assumption_changes_changed_at", table_name="fund_assumption_changes")
    op.drop_table("fund_assumption_changes")
