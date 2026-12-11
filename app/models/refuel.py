from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.enums import CycleStatus, RefuelStatus, RefuelType


class RefuelCycle(Base):
    __tablename__ = "refuel_cycles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_refuel_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuels.id", ondelete="SET NULL"), nullable=True
    )
    end_refuel_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuels.id", ondelete="SET NULL"), nullable=True
    )
    start_odometer: Mapped[int] = mapped_column(Integer, nullable=False)
    end_odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_km: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_liters: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False, default=Decimal("0.000"))
    cost_per_km: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    status: Mapped[CycleStatus] = mapped_column(
        SAEnum(CycleStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=CycleStatus.OPEN,
        index=True,
    )
    anomaly_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Refuel(Base):
    __tablename__ = "refuels"
    __table_args__ = (
        CheckConstraint("odometer >= 0", name="ck_refuel_odometer_nonneg"),
        CheckConstraint("amount_eur > 0", name="ck_refuel_amount_positive"),
        CheckConstraint("liters > 0", name="ck_refuel_liters_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vehicle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    payer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    recorded_by_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    refuel_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    odometer: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    original_currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="EUR", server_default="EUR"
    )
    original_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    exchange_rate_zar_per_eur: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    liters: Mapped[Decimal] = mapped_column(Numeric(10, 3), nullable=False)
    price_per_liter: Mapped[Decimal] = mapped_column(Numeric(10, 4), nullable=False)
    refuel_type: Mapped[RefuelType] = mapped_column(
        SAEnum(RefuelType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
    )
    status: Mapped[RefuelStatus] = mapped_column(
        SAEnum(RefuelStatus, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=RefuelStatus.ACTIVE,
        index=True,
    )
    rectifies_refuel_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuels.id", ondelete="SET NULL"), nullable=True
    )
    rectify_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    receipt_photo_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_files.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    cycle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuel_cycles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    budget_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
