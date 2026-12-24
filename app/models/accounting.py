from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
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
from app.models.enums import LedgerEntryType


class AccountingEntry(Base):
    """
    Ledger contabile append-only.
    Convenzione segno personale (per utente non-NULL):
      +amount: credito verso il gruppo (FUEL_ADVANCE, SETTLEMENT_OUT, COMMON_FUND_DEPOSIT)
      -amount: debito / rimborso ricevuto (PERSONAL_CONSUMPTION, WORK_CONSUMPTION se a carico utenti, REIMBURSEMENT, SETTLEMENT_IN)
      REVERSAL: segno opposto rispetto al movimento stornato.
    Per WORK_CONSUMPTION quando i costi lavoro NON sono addebitati ai volontari user_id è NULL
    (spesa attribuita alla contabilità ente) e amount_eur è positivo; quando invece sono
    temporaneamente a carico dei volontari user_id è valorizzato e amount_eur è negativo,
    con reference_user_id che traccia il guidatore.
    """

    __tablename__ = "accounting_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    reference_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    entry_type: Mapped[LedgerEntryType] = mapped_column(
        SAEnum(LedgerEntryType, values_callable=lambda x: [e.value for e in x]),
        nullable=False,
        index=True,
    )
    amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    entry_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    trip_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("trips.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    segment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("trip_segments.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    refuel_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("refuels.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    settlement_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("settlements.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    reverses_entry_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("accounting_entries.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    budget_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    is_reversed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Settlement(Base):
    __tablename__ = "settlements"
    __table_args__ = (
        CheckConstraint("amount_eur > 0", name="ck_settlement_amount_positive"),
        CheckConstraint("from_user_id != to_user_id", name="ck_settlement_different_users"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    from_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    to_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    settlement_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payment_method: Mapped[str] = mapped_column(String(60), nullable=False, default="Bonifico / Contanti")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    budget_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("budgets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cancelled_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
