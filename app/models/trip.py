from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import AnomalyStatus, CostStatus, SegmentStatus, TripStatus, TripType


class Convoy(Base):
    __tablename__ = "convoys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    segments: Mapped[list["TripSegment"]] = relationship(back_populates="convoy")


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("start_odometer >= 0", name="ck_trip_start_odometer_nonneg"),
        CheckConstraint(
            "end_odometer IS NULL OR end_odometer >= start_odometer",
            name="ck_trip_end_ge_start",
        ),
        Index(
            "uq_trips_one_active_per_vehicle",
            "vehicle_id",
            unique=True,
            sqlite_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    trip_number: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    driver_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    status: Mapped[TripStatus] = mapped_column(
        SAEnum(TripStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=TripStatus.ACTIVE,
        index=True,
    )
    is_placeholder: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_odometer: Mapped[int] = mapped_column(Integer, nullable=False)
    end_odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_photo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_files.id", ondelete="SET NULL"), nullable=True
    )
    end_photo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_files.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    force_closed_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    force_close_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    segments: Mapped[list["TripSegment"]] = relationship(
        back_populates="trip",
        order_by="TripSegment.segment_index",
        cascade="all, delete-orphan",
    )


class TripSegment(Base):
    __tablename__ = "trip_segments"
    __table_args__ = (
        CheckConstraint("start_odometer >= 0", name="ck_seg_start_odometer_nonneg"),
        CheckConstraint(
            "end_odometer IS NULL OR end_odometer >= start_odometer",
            name="ck_seg_end_ge_start",
        ),
        UniqueConstraint("trip_id", "segment_index", name="uq_trip_segment_idx"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trip_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True
    )
    vehicle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    driver_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    trip_type: Mapped[TripType] = mapped_column(
        SAEnum(TripType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        index=True,
    )
    origin: Mapped[str] = mapped_column(String(200), nullable=False, default="Sede")
    destination: Mapped[str] = mapped_column(String(200), nullable=False)
    start_odometer: Mapped[int] = mapped_column(Integer, nullable=False)
    end_odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    distance_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_photo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_files.id", ondelete="SET NULL"), nullable=True
    )
    end_photo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_files.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[SegmentStatus] = mapped_column(
        SAEnum(SegmentStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=SegmentStatus.ACTIVE,
        index=True,
    )
    is_unattributed_gap: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    convoy_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("convoys.id", ondelete="SET NULL"), nullable=True, index=True
    )
    refuel_cycle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuel_cycles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    budget_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    cost_status: Mapped[CostStatus] = mapped_column(
        SAEnum(CostStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=CostStatus.PROVISIONAL,
        index=True,
    )
    unit_cost_per_km: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    total_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    estimated_unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    trip: Mapped["Trip"] = relationship(back_populates="segments")
    convoy: Mapped["Convoy | None"] = relationship(back_populates="segments")
    passengers: Mapped[list["TripPassenger"]] = relationship(
        back_populates="segment", cascade="all, delete-orphan"
    )


class TripPassenger(Base):
    __tablename__ = "trip_passengers"
    __table_args__ = (
        UniqueConstraint("segment_id", "user_id", name="uq_segment_passenger"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    segment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trip_segments.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    segment: Mapped["TripSegment"] = relationship(back_populates="passengers")


class OdometerAnomaly(Base):
    __tablename__ = "odometer_anomalies"
    __table_args__ = (
        CheckConstraint("gap_km > 0", name="ck_anomaly_gap_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reported_by_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    expected_odometer: Mapped[int] = mapped_column(Integer, nullable=False)
    actual_odometer: Mapped[int] = mapped_column(Integer, nullable=False)
    gap_km: Mapped[int] = mapped_column(Integer, nullable=False)
    placeholder_trip_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("trips.id", ondelete="SET NULL"), nullable=True
    )
    placeholder_segment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("trip_segments.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[AnomalyStatus] = mapped_column(
        SAEnum(AnomalyStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=AnomalyStatus.OPEN,
        index=True,
    )
    resolved_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
