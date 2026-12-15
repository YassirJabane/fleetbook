"""Add per-vehicle odometer-ordered trip_number to trips

Revision ID: 0010_trip_number_sequence
Revises: 0009_convoy_and_vehicle_rollover
Create Date: 2026-12-15 23:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_trip_number_sequence"
down_revision: Union[str, None] = "0009_convoy_and_vehicle_rollover"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("trips", schema=None) as batch_op:
        batch_op.add_column(sa.Column("trip_number", sa.Integer(), nullable=True))
        batch_op.create_index("ix_trips_trip_number", ["trip_number"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("trips", schema=None) as batch_op:
        batch_op.drop_index("ix_trips_trip_number")
        batch_op.drop_column("trip_number")
