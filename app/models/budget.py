from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.enums import BudgetCategory, BudgetTxType


class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("allocated_amount_eur >= 0", name="ck_budget_allocated_nonneg"),
        CheckConstraint("alert_threshold_pct >= 1 AND alert_threshold_pct <= 100", name="ck_budget_threshold_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    category: Mapped[BudgetCategory] = mapped_column(
        SAEnum(BudgetCategory, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        default=BudgetCategory.GENERAL,
        index=True,
    )
    allocated_amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    vehicle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=80)
    auto_track_work_costs: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_track_members_personal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    group_name: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    transactions: Mapped[list["BudgetTransaction"]] = relationship(
        back_populates="budget", cascade="all, delete-orphan"
    )
    members: Mapped[list["BudgetMember"]] = relationship(
        back_populates="budget", cascade="all, delete-orphan"
    )


class BudgetMember(Base):
    __tablename__ = "budget_members"
    __table_args__ = (
        UniqueConstraint("budget_id", "user_id", name="uq_budget_member"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    budget_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    budget: Mapped["Budget"] = relationship(back_populates="members")


class BudgetTransaction(Base):
    __tablename__ = "budget_transactions"
    __table_args__ = (
        CheckConstraint("amount_eur > 0", name="ck_budget_tx_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    budget_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tx_type: Mapped[BudgetTxType] = mapped_column(
        SAEnum(BudgetTxType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        index=True,
    )
    amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    tx_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    vehicle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("vehicles.id", ondelete="SET NULL"), nullable=True
    )
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    budget: Mapped["Budget"] = relationship(back_populates="transactions")
