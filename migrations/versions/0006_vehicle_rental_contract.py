"""Add rental contract tracking fields to vehicles

Revision ID: 0006_vehicle_rental_contract
Revises: 0005_workspaces_and_optional_email
Create Date: 2026-12-09 13:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_vehicle_rental_contract"
down_revision: Union[str, None] = "0005_workspaces_and_optional_email"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.add_column(sa.Column("rental_start_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("rental_daily_km_limit", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("rental_start_odometer", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.drop_column("rental_start_odometer")
        batch_op.drop_column("rental_daily_km_limit")
        batch_op.drop_column("rental_start_date")
