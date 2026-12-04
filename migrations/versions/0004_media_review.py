"""Add media review status, notes and reviewer tracking

Revision ID: 0004_media_review
Revises: 0003_budget_groups
Create Date: 2026-12-04 23:30:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_media_review"
down_revision: Union[str, None] = "0003_budget_groups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("media_files", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("review_status", sa.String(length=20), nullable=False, server_default="PENDING")
        )
        batch_op.add_column(sa.Column("review_notes", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("reviewed_by_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_media_files_review_status", ["review_status"], unique=False)
        batch_op.create_foreign_key(
            "fk_media_files_reviewed_by_id_users",
            "users",
            ["reviewed_by_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("media_files", schema=None) as batch_op:
        batch_op.drop_constraint("fk_media_files_reviewed_by_id_users", type_="foreignkey")
        batch_op.drop_index("ix_media_files_review_status")
        batch_op.drop_column("reviewed_at")
        batch_op.drop_column("reviewed_by_id")
        batch_op.drop_column("review_notes")
        batch_op.drop_column("review_status")
