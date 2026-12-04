from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accounting import AccountingEntry, Settlement
from app.models.enums import CostStatus, LedgerEntryType, SegmentStatus, TripType
from app.models.refuel import Refuel
from app.models.trip import TripPassenger, TripSegment
from app.models.user import User
from app.services.audit_engine import log_audit
from app.utils.money import ZERO, D, quantize_eur, split_amount_equally
from app.utils.time import now_rome


def _create_reversal(
    db: Session,
    original: AccountingEntry,
    actor_id: int | None,
    reason: str,
) -> AccountingEntry:
    """Crea una scrittura di storno immutabile e marca la riga originale come stornata."""
    original.is_reversed = True
    reversal = AccountingEntry(
        user_id=original.user_id,
        reference_user_id=original.reference_user_id,
        entry_type=LedgerEntryType.REVERSAL,
        amount_eur=quantize_eur(-D(original.amount_eur)),
        entry_date=now_rome(),
        trip_id=original.trip_id,
        segment_id=original.segment_id,
        refuel_id=original.refuel_id,
        settlement_id=original.settlement_id,
        reverses_entry_id=original.id,
        description=f"Storno (#{original.id}): {reason}"[:300],
        is_reversed=False,
        created_by_id=actor_id,
    )
    db.add(reversal)
    db.flush()
    return reversal


def record_fuel_advance(db: Session, refuel: Refuel, actor_id: int) -> AccountingEntry:
    """Registra l'anticipo carburante sostenuto dal pagatore."""
    entry = AccountingEntry(
        user_id=refuel.payer_id,
        reference_user_id=refuel.payer_id,
        entry_type=LedgerEntryType.FUEL_ADVANCE,
        amount_eur=quantize_eur(refuel.amount_eur),
        entry_date=refuel.refuel_date,
        refuel_id=refuel.id,
        description=f"Anticipo rifornimento #{refuel.id} ({refuel.odometer} km, {refuel.liters} L)",
        created_by_id=actor_id,
    )
    db.add(entry)
    db.flush()
    return entry


def reverse_entries_for_refuel(
    db: Session, refuel_id: int, actor_id: int | None, reason: str
) -> list[AccountingEntry]:
    active = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.refuel_id == refuel_id,
                AccountingEntry.is_reversed.is_(False),
                AccountingEntry.entry_type != LedgerEntryType.REVERSAL,
            )
        )
    )
    return [_create_reversal(db, e, actor_id, reason) for e in active]


def reverse_entries_for_segment(
    db: Session, segment_id: int, actor_id: int | None, reason: str
) -> list[AccountingEntry]:
    active = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.segment_id == segment_id,
                AccountingEntry.is_reversed.is_(False),
                AccountingEntry.entry_type != LedgerEntryType.REVERSAL,
            )
        )
    )
    return [_create_reversal(db, e, actor_id, reason) for e in active]


def reverse_trip_entries(
    db: Session, trip_id: int, actor_id: int | None, reason: str
) -> list[AccountingEntry]:
    active = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.trip_id == trip_id,
                AccountingEntry.is_reversed.is_(False),
                AccountingEntry.entry_type != LedgerEntryType.REVERSAL,
            )
        )
    )
    return [_create_reversal(db, e, actor_id, reason) for e in active]


def sync_segment_accounting(
    db: Session,
    segment: TripSegment,
    actor_id: int | None = None,
    reason: str = "Ricalcolo ciclo carburante",
) -> None:
    """
    Sincronizza il ledger contabile per un segmento di viaggio:
    - Se il segmento non è COMPLETED o non è CONSOLIDATED o è un gap non attribuito -> storna eventuali scritture attive.
    - Se WORK -> attribuisce alla contabilità lavorativa (user_id=None, nessun addebito personale).
    - Se PERSONAL -> ripartisce equamente tra guidatore e passeggeri del segmento con arrotondamento ai centesimi.
    Evita storni inutili se le scritture attive corrispondono già esattamente a quelle attese.
    """
    existing_active = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.segment_id == segment.id,
                AccountingEntry.is_reversed.is_(False),
                AccountingEntry.entry_type != LedgerEntryType.REVERSAL,
            )
        )
    )

    should_post = (
        segment.status == SegmentStatus.COMPLETED
        and segment.cost_status == CostStatus.CONSOLIDATED
        and not segment.is_unattributed_gap
        and segment.total_cost is not None
        and quantize_eur(segment.total_cost) > ZERO
        and segment.driver_id is not None
        and segment.trip_type in (TripType.WORK, TripType.PERSONAL)
    )

    if not should_post:
        for entry in existing_active:
            _create_reversal(db, entry, actor_id, reason)
        return

    total_cost = quantize_eur(segment.total_cost)
    desired: list[tuple[int | None, LedgerEntryType, Decimal, str]] = []

    if segment.trip_type == TripType.WORK:
        desired.append(
            (
                None,
                LedgerEntryType.WORK_CONSUMPTION,
                total_cost,
                f"Consumo lavorativo viaggio #{segment.trip_id} seg.{segment.segment_index} ({segment.distance_km} km)",
            )
        )
    else:
        passenger_ids = list(
            db.scalars(
                select(TripPassenger.user_id).where(TripPassenger.segment_id == segment.id)
            )
        )
        assert segment.driver_id is not None
        participants = [segment.driver_id, *passenger_ids]
        shares = split_amount_equally(total_cost, participants)
        n_occ = len(shares)
        for uid, share in shares.items():
            if share > ZERO:
                desired.append(
                    (
                        uid,
                        LedgerEntryType.PERSONAL_CONSUMPTION,
                        -share,
                        f"Quota personale viaggio #{segment.trip_id} seg.{segment.segment_index} (1/{n_occ} di {total_cost} €)",
                    )
                )

    current_sig = sorted(
        (e.user_id, e.entry_type, quantize_eur(e.amount_eur)) for e in existing_active
    )
    desired_sig = sorted(
        (uid, etype, quantize_eur(amt)) for uid, etype, amt, _ in desired
    )

    if current_sig == desired_sig:
        return

    for entry in existing_active:
        _create_reversal(db, entry, actor_id, reason)

    entry_dt = segment.ended_at or segment.started_at or now_rome()
    for uid, etype, amt, desc in desired:
        db.add(
            AccountingEntry(
                user_id=uid,
                reference_user_id=segment.driver_id,
                entry_type=etype,
                amount_eur=amt,
                entry_date=entry_dt,
                trip_id=segment.trip_id,
                segment_id=segment.id,
                description=desc[:300],
                created_by_id=actor_id,
            )
        )
    db.flush()


def record_settlement(
    db: Session,
    *,
    from_user_id: int,
    to_user_id: int,
    amount_eur: Decimal,
    payment_method: str,
    notes: str | None,
    actor_id: int,
    settlement_date: datetime | None = None,
) -> Settlement:
    if from_user_id == to_user_id:
        raise ValueError("Il pagatore e il beneficiario devono essere utenti diversi")
    amt = quantize_eur(amount_eur)
    if amt <= ZERO:
        raise ValueError("L'importo del pareggiamento deve essere positivo")

    from_user = db.get(User, from_user_id)
    to_user = db.get(User, to_user_id)
    if not from_user or not to_user:
        raise ValueError("Utente non trovato per il pareggiamento")

    dt = settlement_date or now_rome()
    settlement = Settlement(
        from_user_id=from_user_id,
        to_user_id=to_user_id,
        amount_eur=amt,
        settlement_date=dt,
        payment_method=payment_method,
        notes=notes,
        recorded_by_id=actor_id,
    )
    db.add(settlement)
    db.flush()

    db.add(
        AccountingEntry(
            user_id=from_user_id,
            reference_user_id=to_user_id,
            entry_type=LedgerEntryType.SETTLEMENT_OUT,
            amount_eur=amt,
            entry_date=dt,
            settlement_id=settlement.id,
            description=f"Pareggiamento versato a {to_user.full_name} ({payment_method})",
            created_by_id=actor_id,
        )
    )
    db.add(
        AccountingEntry(
            user_id=to_user_id,
            reference_user_id=from_user_id,
            entry_type=LedgerEntryType.SETTLEMENT_IN,
            amount_eur=-amt,
            entry_date=dt,
            settlement_id=settlement.id,
            description=f"Pareggiamento ricevuto da {from_user.full_name} ({payment_method})",
            created_by_id=actor_id,
        )
    )
    log_audit(
        db,
        user_id=actor_id,
        action="SETTLEMENT_CREATED",
        entity_type="settlement",
        entity_id=settlement.id,
        after={
            "from_user_id": from_user_id,
            "to_user_id": to_user_id,
            "amount_eur": str(amt),
            "payment_method": payment_method,
        },
        reason=notes,
    )
    db.flush()
    return settlement


def record_reimbursement(
    db: Session,
    *,
    user_id: int,
    amount_eur: Decimal,
    description: str,
    actor_id: int,
    entry_date: datetime | None = None,
) -> AccountingEntry:
    amt = quantize_eur(amount_eur)
    if amt <= ZERO:
        raise ValueError("L'importo del rimborso deve essere positivo")
    target = db.get(User, user_id)
    if not target:
        raise ValueError("Utente destinatario non trovato")

    entry = AccountingEntry(
        user_id=user_id,
        reference_user_id=actor_id,
        entry_type=LedgerEntryType.REIMBURSEMENT,
        amount_eur=-amt,
        entry_date=entry_date or now_rome(),
        description=description[:300],
        created_by_id=actor_id,
    )
    db.add(entry)
    db.flush()
    log_audit(
        db,
        user_id=actor_id,
        action="REIMBURSEMENT_RECORDED",
        entity_type="accounting_entry",
        entity_id=entry.id,
        after={"user_id": user_id, "amount_eur": str(amt), "description": description},
    )
    return entry


def record_common_fund_deposit(
    db: Session,
    *,
    user_id: int,
    amount_eur: Decimal,
    description: str,
    actor_id: int,
    entry_date: datetime | None = None,
) -> AccountingEntry:
    amt = quantize_eur(amount_eur)
    if amt <= ZERO:
        raise ValueError("L'importo del versamento deve essere positivo")
    target = db.get(User, user_id)
    if not target:
        raise ValueError("Utente non trovato")

    entry = AccountingEntry(
        user_id=user_id,
        reference_user_id=actor_id,
        entry_type=LedgerEntryType.COMMON_FUND_DEPOSIT,
        amount_eur=amt,
        entry_date=entry_date or now_rome(),
        description=description[:300],
        created_by_id=actor_id,
    )
    db.add(entry)
    db.flush()
    log_audit(
        db,
        user_id=actor_id,
        action="COMMON_FUND_DEPOSIT_RECORDED",
        entity_type="accounting_entry",
        entity_id=entry.id,
        after={"user_id": user_id, "amount_eur": str(amt), "description": description},
    )
    return entry


def get_user_balance_summary(db: Session, user_id: int) -> dict:
    """Ricostruisce integralmente il saldo economico dell'utente dai movimenti del ledger."""
    user = db.get(User, user_id)
    if not user:
        raise ValueError("Utente non trovato")

    entries = list(
        db.scalars(select(AccountingEntry).where(AccountingEntry.user_id == user_id))
    )
    work_entries = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.user_id.is_(None),
                AccountingEntry.entry_type == LedgerEntryType.WORK_CONSUMPTION,
                AccountingEntry.reference_user_id == user_id,
                AccountingEntry.is_reversed.is_(False),
            )
        )
    )

    advances = ZERO
    personal_consumed = ZERO
    reimbursements = ZERO
    settlements_paid = ZERO
    settlements_received = ZERO
    common_fund = ZERO
    net_balance = ZERO

    for e in entries:
        amt = D(e.amount_eur)
        net_balance += amt
        if e.is_reversed or e.entry_type == LedgerEntryType.REVERSAL:
            continue
        if e.entry_type == LedgerEntryType.FUEL_ADVANCE:
            advances += amt
        elif e.entry_type == LedgerEntryType.PERSONAL_CONSUMPTION:
            personal_consumed += abs(amt)
        elif e.entry_type == LedgerEntryType.REIMBURSEMENT:
            reimbursements += abs(amt)
        elif e.entry_type == LedgerEntryType.SETTLEMENT_OUT:
            settlements_paid += amt
        elif e.entry_type == LedgerEntryType.SETTLEMENT_IN:
            settlements_received += abs(amt)
        elif e.entry_type == LedgerEntryType.COMMON_FUND_DEPOSIT:
            common_fund += amt

    work_consumed = sum((D(w.amount_eur) for w in work_entries), ZERO)

    return {
        "user_id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "is_active": user.is_active,
        "fuel_advances": quantize_eur(advances),
        "personal_consumed": quantize_eur(personal_consumed),
        "work_consumed": quantize_eur(work_consumed),
        "reimbursements_received": quantize_eur(reimbursements),
        "settlements_paid": quantize_eur(settlements_paid),
        "settlements_received": quantize_eur(settlements_received),
        "common_fund_deposits": quantize_eur(common_fund),
        "net_balance": quantize_eur(net_balance),
    }


def get_group_balance_summary(db: Session) -> dict:
    users = list(db.scalars(select(User).order_by(User.full_name)))
    user_summaries = [get_user_balance_summary(db, u.id) for u in users]

    work_total = sum(
        (
            D(e.amount_eur)
            for e in db.scalars(
                select(AccountingEntry).where(
                    AccountingEntry.user_id.is_(None),
                    AccountingEntry.entry_type == LedgerEntryType.WORK_CONSUMPTION,
                    AccountingEntry.is_reversed.is_(False),
                )
            )
        ),
        ZERO,
    )

    total_advances = sum((u["fuel_advances"] for u in user_summaries), ZERO)
    total_personal = sum((u["personal_consumed"] for u in user_summaries), ZERO)
    total_reimbursed = sum((u["reimbursements_received"] for u in user_summaries), ZERO)
    total_common_fund = sum((u["common_fund_deposits"] for u in user_summaries), ZERO)
    net_group_position = sum((u["net_balance"] for u in user_summaries), ZERO)

    return {
        "users": user_summaries,
        "total_fuel_advances": quantize_eur(total_advances),
        "total_personal_consumed": quantize_eur(total_personal),
        "total_work_consumed": quantize_eur(work_total),
        "total_reimbursements": quantize_eur(total_reimbursed),
        "total_common_fund_deposits": quantize_eur(total_common_fund),
        "net_group_position": quantize_eur(net_group_position),
    }
