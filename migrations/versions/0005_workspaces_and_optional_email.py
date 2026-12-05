"""Make users.email optional and add budget_id workspace isolation to vehicles, accounting_entries and settlements

Revision ID: 0005_workspaces_and_optional_email
Revises: 0004_media_review
Create Date: 2026-12-05 10:45:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005_workspaces_and_optional_email"
down_revision: Union[str, None] = "0004_media_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("email", existing_type=sa.String(length=255), nullable=True)

    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.add_column(sa.Column("budget_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_vehicles_budget_id", ["budget_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_vehicles_budget_id", "budgets", ["budget_id"], ["id"], ondelete="SET NULL"
        )

    with op.batch_alter_table("accounting_entries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("budget_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_accounting_entries_budget_id", ["budget_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_accounting_entries_budget_id", "budgets", ["budget_id"], ["id"], ondelete="SET NULL"
        )

    with op.batch_alter_table("settlements", schema=None) as batch_op:
        batch_op.add_column(sa.Column("budget_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_settlements_budget_id", ["budget_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_settlements_budget_id", "budgets", ["budget_id"], ["id"], ondelete="SET NULL"
        )

    op.execute(
        """
        UPDATE vehicles
        SET budget_id = (
            SELECT b.id FROM budgets b
            WHERE b.vehicle_id = vehicles.id AND b.is_active = 1
            ORDER BY b.id ASC LIMIT 1
        )
        WHERE budget_id IS NULL
        """
    )
    op.execute(
        """
        UPDATE accounting_entries
        SET budget_id = COALESCE(
            (SELECT ts.budget_id FROM trip_segments ts WHERE ts.id = accounting_entries.segment_id),
            (SELECT r.budget_id FROM refuels r WHERE r.id = accounting_entries.refuel_id)
        )
        WHERE budget_id IS NULL
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("settlements", schema=None) as batch_op:
        batch_op.drop_constraint("fk_settlements_budget_id", type_="foreignkey")
        batch_op.drop_index("ix_settlements_budget_id")
        batch_op.drop_column("budget_id")

    with op.batch_alter_table("accounting_entries", schema=None) as batch_op:
        batch_op.drop_constraint("fk_accounting_entries_budget_id", type_="foreignkey")
        batch_op.drop_index("ix_accounting_entries_budget_id")
        batch_op.drop_column("budget_id")

    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.drop_constraint("fk_vehicles_budget_id", type_="foreignkey")
        batch_op.drop_index("ix_vehicles_budget_id")
        batch_op.drop_column("budget_id")

    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("email", existing_type=sa.String(length=255), nullable=False)
