"""Initial schema for SCU Fleet & Fuel Logbook

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-04 18:25:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("role", sa.Enum("admin", "volunteer", name="userrole"), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "media_files",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("uuid_filename", sa.String(length=128), nullable=False),
        sa.Column("relative_path", sa.String(length=255), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("uploaded_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("size_bytes > 0", name="ck_media_size_positive"),
        sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("uuid_filename"),
    )
    op.create_index("ix_media_files_uuid_filename", "media_files", ["uuid_filename"], unique=True)

    op.create_table(
        "vehicles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("make", sa.String(length=80), nullable=False),
        sa.Column("model", sa.String(length=80), nullable=False),
        sa.Column("plate", sa.String(length=24), nullable=False),
        sa.Column("current_odometer", sa.Integer(), nullable=False),
        sa.Column("status", sa.Enum("AVAILABLE", "IN_USE", "MAINTENANCE", "UNAVAILABLE", name="vehiclestatus"), nullable=False),
        sa.Column("insurance_expiry", sa.Date(), nullable=True),
        sa.Column("inspection_expiry", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("current_odometer >= 0", name="ck_vehicle_odometer_nonneg"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plate"),
    )
    op.create_index("ix_vehicles_plate", "vehicles", ["plate"], unique=True)
    op.create_index("ix_vehicles_status", "vehicles", ["status"], unique=False)

    op.create_table(
        "vehicle_documents",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("media_file_id", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("uploaded_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["media_file_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vehicle_documents_vehicle_id", "vehicle_documents", ["vehicle_id"], unique=False)

    op.create_table(
        "vehicle_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("odometer", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vehicle_events_vehicle_id", "vehicle_events", ["vehicle_id"], unique=False)

    op.create_table(
        "vehicle_issues",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("reported_by_id", sa.Integer(), nullable=False),
        sa.Column("category", sa.Enum("DAMAGE", "MECHANICAL", "WARNING_LIGHT", "TIRES", "CLEANING", "OTHER", name="issuecategory"), nullable=False),
        sa.Column("priority", sa.Enum("LOW", "MEDIUM", "HIGH", "CRITICAL", name="issuepriority"), nullable=False),
        sa.Column("status", sa.Enum("OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED", name="issuestatus"), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("photo_id", sa.Integer(), nullable=True),
        sa.Column("admin_notes", sa.Text(), nullable=True),
        sa.Column("resolved_by_id", sa.Integer(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reported_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vehicle_issues_reported_by_id", "vehicle_issues", ["reported_by_id"], unique=False)
    op.create_index("ix_vehicle_issues_status", "vehicle_issues", ["status"], unique=False)
    op.create_index("ix_vehicle_issues_vehicle_id", "vehicle_issues", ["vehicle_id"], unique=False)

    op.create_table(
        "refuel_cycles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("start_refuel_id", sa.Integer(), nullable=True),
        sa.Column("end_refuel_id", sa.Integer(), nullable=True),
        sa.Column("start_odometer", sa.Integer(), nullable=False),
        sa.Column("end_odometer", sa.Integer(), nullable=True),
        sa.Column("total_km", sa.Integer(), nullable=True),
        sa.Column("total_amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("total_liters", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("cost_per_km", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("status", sa.Enum("OPEN", "CONSOLIDATED", "ANOMALY", name="cyclestatus"), nullable=False),
        sa.Column("anomaly_reason", sa.Text(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refuel_cycles_status", "refuel_cycles", ["status"], unique=False)
    op.create_index("ix_refuel_cycles_vehicle_id", "refuel_cycles", ["vehicle_id"], unique=False)

    op.create_table(
        "refuels",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("payer_id", sa.Integer(), nullable=False),
        sa.Column("recorded_by_id", sa.Integer(), nullable=False),
        sa.Column("refuel_date", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("odometer", sa.Integer(), nullable=False),
        sa.Column("amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("liters", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("price_per_liter", sa.Numeric(precision=10, scale=4), nullable=False),
        sa.Column("refuel_type", sa.Enum("FULL", "PARTIAL", name="refueltype"), nullable=False),
        sa.Column("status", sa.Enum("ACTIVE", "RECTIFIED", "VOIDED", name="refuelstatus"), nullable=False),
        sa.Column("rectifies_refuel_id", sa.Integer(), nullable=True),
        sa.Column("rectify_reason", sa.Text(), nullable=True),
        sa.Column("receipt_photo_id", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("cycle_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("odometer >= 0", name="ck_refuel_odometer_nonneg"),
        sa.CheckConstraint("amount_eur > 0", name="ck_refuel_amount_positive"),
        sa.CheckConstraint("liters > 0", name="ck_refuel_liters_positive"),
        sa.ForeignKeyConstraint(["cycle_id"], ["refuel_cycles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["payer_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["receipt_photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["recorded_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rectifies_refuel_id"], ["refuels.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refuels_cycle_id", "refuels", ["cycle_id"], unique=False)
    op.create_index("ix_refuels_odometer", "refuels", ["odometer"], unique=False)
    op.create_index("ix_refuels_payer_id", "refuels", ["payer_id"], unique=False)
    op.create_index("ix_refuels_refuel_date", "refuels", ["refuel_date"], unique=False)
    op.create_index("ix_refuels_status", "refuels", ["status"], unique=False)
    op.create_index("ix_refuels_vehicle_id", "refuels", ["vehicle_id"], unique=False)

    op.create_table(
        "trips",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.Enum("ACTIVE", "COMPLETED", "CANCELLED", "FORCE_CLOSED", name="tripstatus"), nullable=False),
        sa.Column("is_placeholder", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_odometer", sa.Integer(), nullable=False),
        sa.Column("end_odometer", sa.Integer(), nullable=True),
        sa.Column("start_photo_id", sa.Integer(), nullable=True),
        sa.Column("end_photo_id", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by_id", sa.Integer(), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("force_closed_by_id", sa.Integer(), nullable=True),
        sa.Column("force_close_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("start_odometer >= 0", name="ck_trip_start_odometer_nonneg"),
        sa.CheckConstraint("end_odometer IS NULL OR end_odometer >= start_odometer", name="ck_trip_end_ge_start"),
        sa.ForeignKeyConstraint(["cancelled_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["driver_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["end_photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["force_closed_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["start_photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_trips_driver_id", "trips", ["driver_id"], unique=False)
    op.create_index("ix_trips_status", "trips", ["status"], unique=False)
    op.create_index("ix_trips_vehicle_id", "trips", ["vehicle_id"], unique=False)
    op.create_index(
        "uq_trips_one_active_per_vehicle",
        "trips",
        ["vehicle_id"],
        unique=True,
        sqlite_where=sa.text("status = 'ACTIVE'"),
    )

    op.create_table(
        "trip_segments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("trip_id", sa.Integer(), nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("segment_index", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=True),
        sa.Column("trip_type", sa.Enum("WORK", "PERSONAL", "UNATTRIBUTED", name="triptype"), nullable=False),
        sa.Column("origin", sa.String(length=200), nullable=False),
        sa.Column("destination", sa.String(length=200), nullable=False),
        sa.Column("start_odometer", sa.Integer(), nullable=False),
        sa.Column("end_odometer", sa.Integer(), nullable=True),
        sa.Column("distance_km", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("start_photo_id", sa.Integer(), nullable=True),
        sa.Column("end_photo_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.Enum("ACTIVE", "COMPLETED", "CANCELLED", name="segmentstatus"), nullable=False),
        sa.Column("is_unattributed_gap", sa.Boolean(), nullable=False),
        sa.Column("refuel_cycle_id", sa.Integer(), nullable=True),
        sa.Column("cost_status", sa.Enum("PROVISIONAL", "CONSOLIDATED", "ANOMALY", "CANCELLED", name="coststatus"), nullable=False),
        sa.Column("unit_cost_per_km", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("total_cost", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("estimated_unit_cost", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("estimated_cost", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.CheckConstraint("start_odometer >= 0", name="ck_seg_start_odometer_nonneg"),
        sa.CheckConstraint("end_odometer IS NULL OR end_odometer >= start_odometer", name="ck_seg_end_ge_start"),
        sa.ForeignKeyConstraint(["driver_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["end_photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["refuel_cycle_id"], ["refuel_cycles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["start_photo_id"], ["media_files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trip_id", "segment_index", name="uq_trip_segment_idx"),
    )
    op.create_index("ix_trip_segments_cost_status", "trip_segments", ["cost_status"], unique=False)
    op.create_index("ix_trip_segments_driver_id", "trip_segments", ["driver_id"], unique=False)
    op.create_index("ix_trip_segments_refuel_cycle_id", "trip_segments", ["refuel_cycle_id"], unique=False)
    op.create_index("ix_trip_segments_status", "trip_segments", ["status"], unique=False)
    op.create_index("ix_trip_segments_trip_id", "trip_segments", ["trip_id"], unique=False)
    op.create_index("ix_trip_segments_trip_type", "trip_segments", ["trip_type"], unique=False)
    op.create_index("ix_trip_segments_vehicle_id", "trip_segments", ["vehicle_id"], unique=False)

    op.create_table(
        "trip_passengers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["segment_id"], ["trip_segments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("segment_id", "user_id", name="uq_segment_passenger"),
    )
    op.create_index("ix_trip_passengers_segment_id", "trip_passengers", ["segment_id"], unique=False)
    op.create_index("ix_trip_passengers_user_id", "trip_passengers", ["user_id"], unique=False)

    op.create_table(
        "odometer_anomalies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("vehicle_id", sa.Integer(), nullable=False),
        sa.Column("reported_by_id", sa.Integer(), nullable=False),
        sa.Column("expected_odometer", sa.Integer(), nullable=False),
        sa.Column("actual_odometer", sa.Integer(), nullable=False),
        sa.Column("gap_km", sa.Integer(), nullable=False),
        sa.Column("placeholder_trip_id", sa.Integer(), nullable=True),
        sa.Column("placeholder_segment_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.Enum("OPEN", "RECONSTRUCTED", "DISMISSED", name="anomalystatus"), nullable=False),
        sa.Column("resolved_by_id", sa.Integer(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("gap_km > 0", name="ck_anomaly_gap_positive"),
        sa.ForeignKeyConstraint(["placeholder_segment_id"], ["trip_segments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["placeholder_trip_id"], ["trips.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reported_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["vehicle_id"], ["vehicles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_odometer_anomalies_status", "odometer_anomalies", ["status"], unique=False)
    op.create_index("ix_odometer_anomalies_vehicle_id", "odometer_anomalies", ["vehicle_id"], unique=False)

    op.create_table(
        "settlements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("from_user_id", sa.Integer(), nullable=False),
        sa.Column("to_user_id", sa.Integer(), nullable=False),
        sa.Column("amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("settlement_date", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("payment_method", sa.String(length=60), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by_id", sa.Integer(), nullable=False),
        sa.Column("is_cancelled", sa.Boolean(), nullable=False),
        sa.Column("cancelled_by_id", sa.Integer(), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.CheckConstraint("amount_eur > 0", name="ck_settlement_amount_positive"),
        sa.CheckConstraint("from_user_id != to_user_id", name="ck_settlement_different_users"),
        sa.ForeignKeyConstraint(["cancelled_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["from_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["recorded_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["to_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_settlements_from_user_id", "settlements", ["from_user_id"], unique=False)
    op.create_index("ix_settlements_to_user_id", "settlements", ["to_user_id"], unique=False)

    op.create_table(
        "accounting_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("reference_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "entry_type",
            sa.Enum(
                "FUEL_ADVANCE",
                "PERSONAL_CONSUMPTION",
                "WORK_CONSUMPTION",
                "REIMBURSEMENT",
                "SETTLEMENT_OUT",
                "SETTLEMENT_IN",
                "COMMON_FUND_DEPOSIT",
                "REVERSAL",
                name="ledgerentrytype",
            ),
            nullable=False,
        ),
        sa.Column("amount_eur", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("entry_date", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("trip_id", sa.Integer(), nullable=True),
        sa.Column("segment_id", sa.Integer(), nullable=True),
        sa.Column("refuel_id", sa.Integer(), nullable=True),
        sa.Column("settlement_id", sa.Integer(), nullable=True),
        sa.Column("reverses_entry_id", sa.Integer(), nullable=True),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("is_reversed", sa.Boolean(), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reference_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["refuel_id"], ["refuels.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reverses_entry_id"], ["accounting_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["segment_id"], ["trip_segments.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["settlement_id"], ["settlements.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_accounting_entries_entry_date", "accounting_entries", ["entry_date"], unique=False)
    op.create_index("ix_accounting_entries_entry_type", "accounting_entries", ["entry_type"], unique=False)
    op.create_index("ix_accounting_entries_is_reversed", "accounting_entries", ["is_reversed"], unique=False)
    op.create_index("ix_accounting_entries_refuel_id", "accounting_entries", ["refuel_id"], unique=False)
    op.create_index("ix_accounting_entries_reverses_entry_id", "accounting_entries", ["reverses_entry_id"], unique=False)
    op.create_index("ix_accounting_entries_segment_id", "accounting_entries", ["segment_id"], unique=False)
    op.create_index("ix_accounting_entries_settlement_id", "accounting_entries", ["settlement_id"], unique=False)
    op.create_index("ix_accounting_entries_trip_id", "accounting_entries", ["trip_id"], unique=False)
    op.create_index("ix_accounting_entries_user_id", "accounting_entries", ["user_id"], unique=False)

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("before_json", sa.Text(), nullable=True),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"], unique=False)
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)
    op.create_index("ix_audit_logs_entity_id", "audit_logs", ["entity_id"], unique=False)
    op.create_index("ix_audit_logs_entity_type", "audit_logs", ["entity_type"], unique=False)
    op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"], unique=False)

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("target_role", sa.String(length=20), nullable=True),
        sa.Column("severity", sa.Enum("INFO", "WARNING", "CRITICAL", name="notificationseverity"), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_is_read", "notifications", ["is_read"], unique=False)
    op.create_index("ix_notifications_target_role", "notifications", ["target_role"], unique=False)
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"], unique=False)

    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_index("ix_idempotency_keys_key", "idempotency_keys", ["key"], unique=True)
    op.create_index("ix_idempotency_keys_user_id", "idempotency_keys", ["user_id"], unique=False)

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_by_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["updated_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
    op.drop_table("idempotency_keys")
    op.drop_table("notifications")
    op.drop_table("audit_logs")
    op.drop_table("accounting_entries")
    op.drop_table("settlements")
    op.drop_table("odometer_anomalies")
    op.drop_table("trip_passengers")
    op.drop_table("trip_segments")
    op.drop_table("trips")
    op.drop_table("refuels")
    op.drop_table("refuel_cycles")
    op.drop_table("vehicle_issues")
    op.drop_table("vehicle_events")
    op.drop_table("vehicle_documents")
    op.drop_table("vehicles")
    op.drop_table("media_files")
    op.drop_table("users")
