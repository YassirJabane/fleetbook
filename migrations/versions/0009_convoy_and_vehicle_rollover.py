"""Add convoy mode and mid-rent vehicle replacement rollover fields

Revision ID: 0009_convoy_and_vehicle_rollover
Revises: 0008_refuel_currency_fields
Create Date: 2026-12-15 21:30:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0009_convoy_and_vehicle_rollover"
down_revision: Union[str, None] = "0008_refuel_currency_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "convoys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("destination", sa.String(length=200), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )

    with op.batch_alter_table("trip_segments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("convoy_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_trip_segments_convoy_id", ["convoy_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_trip_segments_convoy_id",
            "convoys",
            ["convoy_id"],
            ["id"],
            ondelete="SET NULL",
        )

    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.add_column(sa.Column("rental_end_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("replaces_vehicle_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("rental_rollover_km_override", sa.Integer(), nullable=True))
        batch_op.create_index("ix_vehicles_replaces_vehicle_id", ["replaces_vehicle_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_vehicles_replaces_vehicle_id",
            "vehicles",
            ["replaces_vehicle_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("vehicles", schema=None) as batch_op:
        batch_op.drop_constraint("fk_vehicles_replaces_vehicle_id", type_="foreignkey")
        batch_op.drop_index("ix_vehicles_replaces_vehicle_id")
        batch_op.drop_column("rental_rollover_km_override")
        batch_op.drop_column("replaces_vehicle_id")
        batch_op.drop_column("rental_end_date")

    with op.batch_alter_table("trip_segments", schema=None) as batch_op:
        batch_op.drop_constraint("fk_trip_segments_convoy_id", type_="foreignkey")
        batch_op.drop_index("ix_trip_segments_convoy_id")
        batch_op.drop_column("convoy_id")

    op.drop_table("convoys")
