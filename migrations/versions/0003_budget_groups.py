"""Add budget groups, auto_track_members_personal and budget_members table

Revision ID: 0003_budget_groups
Revises: 0002_add_budgets
Create Date: 2026-12-04 20:16:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_budget_groups"
down_revision: Union[str, None] = "0002_add_budgets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("budgets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("group_name", sa.String(length=100), nullable=True))
        batch_op.add_column(
            sa.Column("auto_track_members_personal", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.create_index("ix_budgets_group_name", ["group_name"], unique=False)

    op.create_table(
        "budget_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("budget_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["budget_id"], ["budgets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("budget_id", "user_id", name="uq_budget_member"),
    )
    op.create_index("ix_budget_members_budget_id", "budget_members", ["budget_id"], unique=False)
    op.create_index("ix_budget_members_user_id", "budget_members", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_table("budget_members")
    with op.batch_alter_table("budgets", schema=None) as batch_op:
        batch_op.drop_index("ix_budgets_group_name")
        batch_op.drop_column("auto_track_members_personal")
        batch_op.drop_column("group_name")
