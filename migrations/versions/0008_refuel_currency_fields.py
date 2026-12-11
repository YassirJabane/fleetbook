"""Add original currency tracking fields to refuels

Revision ID: 0008_refuel_currency_fields
Revises: 0007_push_subscriptions
Create Date: 2026-12-11 14:30:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_refuel_currency_fields"
down_revision: Union[str, None] = "0007_push_subscriptions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("refuels", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("original_currency", sa.String(length=3), nullable=False, server_default="EUR")
        )
        batch_op.add_column(sa.Column("original_amount", sa.Numeric(12, 2), nullable=True))
        batch_op.add_column(sa.Column("exchange_rate_zar_per_eur", sa.Numeric(12, 6), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("refuels", schema=None) as batch_op:
        batch_op.drop_column("exchange_rate_zar_per_eur")
        batch_op.drop_column("original_amount")
        batch_op.drop_column("original_currency")
