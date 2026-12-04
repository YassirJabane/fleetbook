"""Add budgets and budget_transactions tables and budget_id links

Revision ID: 0002_add_budgets
Revises: 0001_initial
Create Date: 2026-12-04 19:03:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_add_budgets"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "category",
            sa.Enum("WORK_FUEL", "PERSONAL_POOL", "MAINTENANCE", "GENERAL", name="budgetcategory"),
            nullable=False,
        ),
        sa.Column("allocated_amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("alert_threshold_pct", sa.Integer(), nullable=False, server_default="80"),
        sa.Column("auto_track_work_costs", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("allocated_amount_eur >= 0", name="ck_budget_allocated_nonneg"),
        sa.CheckConstraint("alert_threshold_pct >= 1 AND alert_threshold_pct <= 100", name="ck_budget_threshold_range"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index("ix_budgets_category", "budgets", ["category"], unique=False)
    op.create_index("ix_budgets_is_active", "budgets", ["is_active"], unique=False)
    op.create_index("ix_budgets_name", "budgets", ["name"], unique=True)
    op.create_index("ix_budgets_vehicle_id", "budgets", ["vehicle_id"], unique=False)

    op.create_table(
        "budget_transactions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("budget_id", sa.Integer(), nullable=False),
        sa.Column("tx_type", sa.Enum("EXPENSE", "TOP_UP", name="budgettxtype"), nullable=False),
        sa.Column("amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("tx_date", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=True),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("amount_eur > 0", name="ck_budget_tx_amount_positive"),
        sa.ForeignKeyConstraint(["budget_id"], ["budgets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_budget_transactions_budget_id", "budget_transactions", ["budget_id"], unique=False)
    op.create_index("ix_budget_transactions_tx_date", "budget_transactions", ["tx_date"], unique=False)
    op.create_index("ix_budget_transactions_tx_type", "budget_transactions", ["tx_type"], unique=False)

    with op.batch_alter_table("refuels", schema=None) as batch_op:
        batch_op.add_column(sa.Column("budget_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_refuels_budget_id", ["budget_id"], unique=False)
        batch_op.create_foreign_key("fk_refuels_budget_id", "budgets", ["budget_id"], ["id"], ondelete="SET NULL")

    with op.batch_alter_table("trip_segments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("budget_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_trip_segments_budget_id", ["budget_id"], unique=False)
        batch_op.create_foreign_key("fk_trip_segments_budget_id", "budgets", ["budget_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    with op.batch_alter_table("trip_segments", schema=None) as batch_op:
        batch_op.drop_constraint("fk_trip_segments_budget_id", type_="foreignkey")
        batch_op.drop_index("ix_trip_segments_budget_id")
        batch_op.drop_column("budget_id")

    with op.batch_alter_table("refuels", schema=None) as batch_op:
        batch_op.drop_constraint("fk_refuels_budget_id", type_="foreignkey")
        batch_op.drop_index("ix_refuels_budget_id")
        batch_op.drop_column("budget_id")

    op.drop_table("budget_transactions")
    op.drop_table("budgets")
