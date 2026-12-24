from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accounting import AccountingEntry, Settlement
from app.models.budget import Budget, BudgetMember
from app.models.enums import CostStatus, CycleStatus, LedgerEntryType, SegmentStatus, TripType
from app.models.refuel import Refuel, RefuelCycle
from app.models.system import AppSetting
from app.models.trip import Convoy, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.services import budget_engine, convoy_engine
from app.services.audit_engine import log_audit
from app.utils.money import ZERO, D, format_zar_audit_tag, quantize_eur, split_amount_equally
from app.utils.time import now_rome

WORK_COSTS_SETTING_KEY = "work_costs_charged_to_users"


def is_work_costs_charged_to_users(db: Session) -> bool:
    """
    Indica se i consumi carburante Lavoro/Ente vengono temporaneamente ripartiti
    a carico dei volontari presenti sul viaggio (default True finché l'ente non rimborsa).
    """
    row = db.get(AppSetting, WORK_COSTS_SETTING_KEY)
    if row is None:
        return True
    val = (row.value or "").strip().lower()
    return val not in ("false", "0", "no", "off")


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
        budget_id=original.budget_id,
        description=f"Storno (#{original.id}): {reason}"[:300],
        is_reversed=False,
        created_by_id=actor_id,
    )
    db.add(reversal)
    db.flush()
    return reversal


def record_fuel_advance(db: Session, refuel: Refuel, actor_id: int) -> AccountingEntry:
    """Registra l'anticipo carburante sostenuto dal pagatore."""
    eff_budget_id = refuel.budget_id
    if eff_budget_id is None:
        v = db.get(Vehicle, refuel.vehicle_id)
        eff_budget_id = v.budget_id if v else None
    zar_tag = format_zar_audit_tag(
        refuel.original_currency,
        refuel.original_amount if refuel.original_amount is not None else refuel.amount_eur,
        refuel.exchange_rate_zar_per_eur,
    )
    entry = AccountingEntry(
        user_id=refuel.payer_id,
        reference_user_id=refuel.payer_id,
        entry_type=LedgerEntryType.FUEL_ADVANCE,
        amount_eur=quantize_eur(refuel.amount_eur),
        entry_date=refuel.refuel_date,
        refuel_id=refuel.id,
        budget_id=eff_budget_id,
        description=f"Anticipo rifornimento #{refuel.id} ({refuel.odometer} km, {refuel.liters} L){zar_tag}"[:300],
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
        if is_work_costs_charged_to_users(db):
            assert segment.driver_id is not None
            participants = convoy_engine.get_segment_effective_participants(db, segment)
            shares = split_amount_equally(total_cost, participants)
            n_occ = len(shares)
            convoy_prefix = ""
            if segment.convoy_id is not None:
                convoy_segs = convoy_engine.get_convoy_segments(db, segment.convoy_id, trip_type=TripType.WORK)
                if len({s.vehicle_id for s in convoy_segs}) >= 2:
                    convoy = db.get(Convoy, segment.convoy_id)
                    if convoy:
                        convoy_prefix = f"Quota lavoro/ente convoglio '{convoy.name}' "
            base_label = (
                f"{convoy_prefix}viaggio #{segment.trip_id} seg.{segment.segment_index} (1/{n_occ} di {total_cost} €)"
                if convoy_prefix
                else f"Quota lavoro/ente viaggio #{segment.trip_id} seg.{segment.segment_index} (1/{n_occ} di {total_cost} €)"
            )
            for uid, share in shares.items():
                if share > ZERO:
                    desired.append(
                        (
                            uid,
                            LedgerEntryType.WORK_CONSUMPTION,
                            -share,
                            base_label,
                        )
                    )
        else:
            desired.append(
                (
                    None,
                    LedgerEntryType.WORK_CONSUMPTION,
                    total_cost,
                    f"Consumo lavorativo viaggio #{segment.trip_id} seg.{segment.segment_index} ({segment.distance_km} km)",
                )
            )
    else:
        assert segment.driver_id is not None
        participants = convoy_engine.get_segment_effective_participants(db, segment)
        shares = split_amount_equally(total_cost, participants)
        n_occ = len(shares)
        convoy_prefix = ""
        if segment.convoy_id is not None:
            convoy_segs = convoy_engine.get_convoy_segments(db, segment.convoy_id)
            if len({s.vehicle_id for s in convoy_segs}) >= 2:
                convoy = db.get(Convoy, segment.convoy_id)
                if convoy:
                    convoy_prefix = f"Quota convoglio '{convoy.name}' "
        base_label = (
            f"{convoy_prefix}viaggio #{segment.trip_id} seg.{segment.segment_index} (1/{n_occ} di {total_cost} €)"
            if convoy_prefix
            else f"Quota personale viaggio #{segment.trip_id} seg.{segment.segment_index} (1/{n_occ} di {total_cost} €)"
        )
        for uid, share in shares.items():
            if share > ZERO:
                desired.append(
                    (
                        uid,
                        LedgerEntryType.PERSONAL_CONSUMPTION,
                        -share,
                        base_label,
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
    eff_budget_id = segment.budget_id
    if eff_budget_id is None:
        v = db.get(Vehicle, segment.vehicle_id)
        eff_budget_id = v.budget_id if v else None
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
                budget_id=eff_budget_id,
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
    budget_id: int | None = None,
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
        budget_id=budget_id,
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
            budget_id=budget_id,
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
            budget_id=budget_id,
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


def cancel_settlement(
    db: Session,
    *,
    settlement_id: int,
    actor_id: int,
    reason: str,
) -> Settlement:
    settlement = db.get(Settlement, settlement_id)
    if not settlement:
        raise ValueError("Pareggiamento non trovato")
    if settlement.is_cancelled:
        raise RuntimeError("Pareggiamento già annullato")

    clean_reason = reason.strip()
    if len(clean_reason) < 3:
        raise ValueError("Motivazione obbligatoria (almeno 3 caratteri)")

    active_entries = list(
        db.scalars(
            select(AccountingEntry).where(
                AccountingEntry.settlement_id == settlement_id,
                AccountingEntry.is_reversed.is_(False),
                AccountingEntry.entry_type != LedgerEntryType.REVERSAL,
            )
        )
    )
    for entry in active_entries:
        _create_reversal(db, entry, actor_id, f"Annullamento pareggiamento #{settlement_id}: {clean_reason}")

    settlement.is_cancelled = True
    settlement.cancelled_by_id = actor_id
    settlement.cancel_reason = clean_reason

    log_audit(
        db,
        user_id=actor_id,
        action="SETTLEMENT_CANCELLED",
        entity_type="settlement",
        entity_id=settlement.id,
        before={"is_cancelled": False, "amount_eur": str(settlement.amount_eur)},
        after={"is_cancelled": True},
        reason=clean_reason,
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
    budget_id: int | None = None,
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
        budget_id=budget_id,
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
    budget_id: int | None = None,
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
        budget_id=budget_id,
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


def get_user_balance_summary(db: Session, user_id: int, *, budget_id: int | None = None) -> dict:
    """Ricostruisce integralmente il saldo economico dell'utente dai movimenti del ledger (opzionalmente per workspace/gruppo)."""
    user = db.get(User, user_id)
    if not user:
        raise ValueError("Utente non trovato")

    entries_stmt = select(AccountingEntry).where(AccountingEntry.user_id == user_id)
    work_stmt = select(AccountingEntry).where(
        AccountingEntry.user_id.is_(None),
        AccountingEntry.entry_type == LedgerEntryType.WORK_CONSUMPTION,
        AccountingEntry.reference_user_id == user_id,
        AccountingEntry.is_reversed.is_(False),
    )
    if budget_id is not None:
        entries_stmt = entries_stmt.where(AccountingEntry.budget_id == budget_id)
        work_stmt = work_stmt.where(AccountingEntry.budget_id == budget_id)

    entries = list(db.scalars(entries_stmt))
    work_entries = list(db.scalars(work_stmt))

    advances = ZERO
    personal_consumed = ZERO
    work_charged_to_user = ZERO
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
        elif e.entry_type == LedgerEntryType.WORK_CONSUMPTION:
            work_charged_to_user += abs(amt)
        elif e.entry_type == LedgerEntryType.REIMBURSEMENT:
            reimbursements += abs(amt)
        elif e.entry_type == LedgerEntryType.SETTLEMENT_OUT:
            settlements_paid += amt
        elif e.entry_type == LedgerEntryType.SETTLEMENT_IN:
            settlements_received += abs(amt)
        elif e.entry_type == LedgerEntryType.COMMON_FUND_DEPOSIT:
            common_fund += amt

    work_entity_only = sum((D(w.amount_eur) for w in work_entries), ZERO)
    work_consumed = work_charged_to_user + work_entity_only

    return {
        "user_id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "is_active": user.is_active,
        "fuel_advances": quantize_eur(advances),
        "personal_consumed": quantize_eur(personal_consumed),
        "work_consumed": quantize_eur(work_consumed),
        "work_charged_to_user": quantize_eur(work_charged_to_user),
        "work_costs_charged_to_users": is_work_costs_charged_to_users(db),
        "reimbursements_received": quantize_eur(reimbursements),
        "settlements_paid": quantize_eur(settlements_paid),
        "settlements_received": quantize_eur(settlements_received),
        "common_fund_deposits": quantize_eur(common_fund),
        "net_balance": quantize_eur(net_balance),
    }


def _build_entity_reimbursement_summary(
    db: Session,
    *,
    budget_id: int | None,
    scoped_vids: set[int],
    user_summaries: list[dict],
    total_work_consumed: Decimal,
    total_reimbursed: Decimal,
    work_charged_mode: bool,
) -> dict:
    """Costruisce il contatore del credito verso l'ente per pieno/pagatore e per volontario."""
    from app.services import fuel_engine

    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    vehicles_map = {v.id: v for v in db.scalars(select(Vehicle))}

    cycle_stmt = select(RefuelCycle).where(RefuelCycle.status == CycleStatus.CONSOLIDATED)
    if budget_id is not None:
        if scoped_vids:
            cycle_stmt = cycle_stmt.where(RefuelCycle.vehicle_id.in_(scoped_vids))
        else:
            cycle_stmt = cycle_stmt.where(RefuelCycle.id == -1)

    cycles = list(db.scalars(cycle_stmt.order_by(RefuelCycle.closed_at.desc(), RefuelCycle.id.desc())))
    refuel_ids_seen: set[int] = set()
    refuel_budget_map: dict[int, int | None] = {}
    if cycles:
        cids = [c.id for c in cycles]
        for r in db.scalars(select(Refuel).where(Refuel.cycle_id.in_(cids))):
            refuel_budget_map[r.id] = r.budget_id

    by_refuel: list[dict] = []
    payer_agg: dict[int, dict] = {}

    for c in cycles:
        bd = fuel_engine.compute_cycle_breakdown(db, c, users_map=users_map)
        veh = vehicles_map.get(c.vehicle_id)
        for item in bd.get("work_payer_credits", []):
            rid = int(item["refuel_id"])
            if rid in refuel_ids_seen:
                continue
            r_bid = refuel_budget_map.get(rid)
            if budget_id is not None and r_bid is not None and r_bid != budget_id:
                continue
            owed = quantize_eur(D(item["entity_owed_eur"]))
            if owed <= ZERO:
                continue
            refuel_ids_seen.add(rid)
            paid_amt = quantize_eur(D(item["refuel_amount_eur"]))
            by_refuel.append(
                {
                    "refuel_id": rid,
                    "refuel_date": item["refuel_date"],
                    "cycle_id": c.id,
                    "vehicle_id": c.vehicle_id,
                    "vehicle_name": veh.name if veh else f"#{c.vehicle_id}",
                    "vehicle_plate": veh.plate if veh else "-",
                    "payer_id": item["payer_id"],
                    "payer_name": item["payer_name"],
                    "odometer": item["odometer"],
                    "refuel_type": item["refuel_type"],
                    "refuel_amount_eur": str(paid_amt),
                    "work_km": item["work_km"],
                    "cycle_total_km": item["cycle_total_km"],
                    "work_pct": item["work_pct"],
                    "entity_owed_eur": str(owed),
                }
            )
            p_uid = int(item["payer_id"])
            p_bucket = payer_agg.setdefault(
                p_uid,
                {
                    "user_id": p_uid,
                    "full_name": item["payer_name"],
                    "refuels_count": 0,
                    "total_paid_eur": ZERO,
                    "entity_owed_eur": ZERO,
                },
            )
            p_bucket["refuels_count"] += 1
            p_bucket["total_paid_eur"] = quantize_eur(p_bucket["total_paid_eur"] + paid_amt)
            p_bucket["entity_owed_eur"] = quantize_eur(p_bucket["entity_owed_eur"] + owed)

    by_refuel.sort(key=lambda x: (x["refuel_date"], x["refuel_id"]), reverse=True)

    by_payer = [
        {
            "user_id": b["user_id"],
            "full_name": b["full_name"],
            "refuels_count": b["refuels_count"],
            "total_paid_eur": str(b["total_paid_eur"]),
            "entity_owed_eur": str(b["entity_owed_eur"]),
        }
        for b in sorted(payer_agg.values(), key=lambda x: (-x["entity_owed_eur"], x["full_name"]))
    ]

    by_volunteer_burden = [
        {
            "user_id": u["user_id"],
            "full_name": u["full_name"],
            "work_km": u.get("work_km", 0),
            "work_consumed_eur": str(quantize_eur(u["work_consumed"])),
            "work_charged_eur": str(quantize_eur(u["work_charged_to_user"])),
        }
        for u in sorted(
            user_summaries,
            key=lambda x: (-D(x["work_charged_to_user"]), -D(x["work_consumed"]), x["full_name"]),
        )
        if quantize_eur(u["work_consumed"]) > ZERO or quantize_eur(u["work_charged_to_user"]) > ZERO
    ]

    pending = quantize_eur(max(ZERO, total_work_consumed - total_reimbursed))
    return {
        "work_costs_charged_to_users": work_charged_mode,
        "total_work_consumed_eur": str(quantize_eur(total_work_consumed)),
        "total_reimbursed_eur": str(quantize_eur(total_reimbursed)),
        "pending_entity_reimbursement_eur": str(pending),
        "by_refuel": by_refuel,
        "by_payer": by_payer,
        "by_volunteer_burden": by_volunteer_burden,
    }


def get_group_balance_summary(db: Session, *, budget_id: int | None = None) -> dict:
    work_charged_mode = is_work_costs_charged_to_users(db)
    if budget_id is not None:
        member_ids = set(
            db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget_id))
        )
        entry_user_ids = {
            uid
            for uid in db.scalars(
                select(AccountingEntry.user_id).where(
                    AccountingEntry.budget_id == budget_id,
                    AccountingEntry.user_id.is_not(None),
                )
            )
            if uid is not None
        }
        visible_ids = member_ids | entry_user_ids
        if visible_ids:
            users = list(
                db.scalars(
                    select(User).where(User.id.in_(visible_ids)).order_by(User.full_name)
                )
            )
        else:
            users = list(db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.full_name)))
        user_summaries = [get_user_balance_summary(db, u.id, budget_id=budget_id) for u in users]
        work_stmt = select(AccountingEntry).where(
            AccountingEntry.entry_type == LedgerEntryType.WORK_CONSUMPTION,
            AccountingEntry.is_reversed.is_(False),
            AccountingEntry.budget_id == budget_id,
        )
    else:
        users = list(db.scalars(select(User).order_by(User.full_name)))
        user_summaries = [get_user_balance_summary(db, u.id) for u in users]
        work_stmt = select(AccountingEntry).where(
            AccountingEntry.entry_type == LedgerEntryType.WORK_CONSUMPTION,
            AccountingEntry.is_reversed.is_(False),
        )

    work_total = sum((abs(D(e.amount_eur)) for e in db.scalars(work_stmt)), ZERO)

    # Calcolo km pesati e % utilizzo per ciascun utente nello scope selezionato
    selected_budget = db.get(Budget, budget_id) if budget_id is not None else None
    scoped_vids = budget_engine.get_budget_vehicle_ids(db, budget_id) if budget_id is not None else set()
    scoped_members = (
        set(db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget_id)))
        if budget_id is not None
        else set()
    )
    completed_segs = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.is_unattributed_gap.is_(False),
            )
        )
    )
    if budget_id is not None:
        if selected_budget:
            completed_segs = [
                seg
                for seg in completed_segs
                if budget_engine.trip_matches_budget(selected_budget, [seg], scoped_members, scoped_vids)
            ]
        else:
            completed_segs = []

    personal_weighted_by_uid: dict[int, Decimal] = {}
    personal_raw_by_uid: dict[int, int] = {}
    work_weighted_by_uid: dict[int, Decimal] = {}
    total_work_km_all = Decimal("0")

    for seg in completed_segs:
        dist = seg.distance_km or 0
        if dist <= 0:
            continue
        if seg.trip_type == TripType.WORK and seg.driver_id is not None:
            total_work_km_all += Decimal(dist)
            effective_participants = convoy_engine.get_segment_effective_participants(db, seg)
            share_km = Decimal(dist) / Decimal(len(effective_participants))
            for uid in effective_participants:
                work_weighted_by_uid[uid] = work_weighted_by_uid.get(uid, Decimal("0")) + share_km
        elif seg.trip_type == TripType.PERSONAL and seg.driver_id is not None:
            own_participants = set(convoy_engine.get_segment_own_participants(db, seg))
            effective_participants = convoy_engine.get_segment_effective_participants(db, seg)
            share_km = Decimal(dist) / Decimal(len(effective_participants))
            for uid in effective_participants:
                personal_weighted_by_uid[uid] = personal_weighted_by_uid.get(uid, Decimal("0")) + share_km
            for uid in own_participants:
                personal_raw_by_uid[uid] = personal_raw_by_uid.get(uid, 0) + dist

    total_personal_weighted = sum(personal_weighted_by_uid.values(), Decimal("0"))
    total_all_km = total_personal_weighted + total_work_km_all

    for usum in user_summaries:
        uid = usum["user_id"]
        p_w = personal_weighted_by_uid.get(uid, Decimal("0"))
        w_w = work_weighted_by_uid.get(uid, Decimal("0"))
        usum["personal_km"] = float(p_w.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        usum["personal_raw_km"] = personal_raw_by_uid.get(uid, 0)
        usum["work_km"] = float(w_w.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        usum["personal_usage_pct"] = (
            float(((p_w / total_personal_weighted) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if total_personal_weighted > Decimal("0")
            else 0.0
        )
        usum["total_usage_pct"] = (
            float((((p_w + w_w) / total_all_km) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if total_all_km > Decimal("0")
            else 0.0
        )

    # Calcolo pareggiamenti minimi consigliati tra debitori (net < 0) e creditori (net > 0)
    # con split esatto/proporzionale tra Svago (PERSONAL) e Lavoro/Ente (WORK).
    debtors: list[dict] = []
    for u in user_summaries:
        debt = quantize_eur(-D(u["net_balance"]))
        if debt <= ZERO:
            continue
        p_cons = quantize_eur(D(u["personal_consumed"]))
        w_cons = quantize_eur(D(u["work_charged_to_user"]))
        tot_cons = quantize_eur(p_cons + w_cons)
        if w_cons <= ZERO or tot_cons <= ZERO:
            work_rem = ZERO
            personal_rem = debt
        elif debt >= tot_cons:
            work_rem = min(w_cons, debt)
            personal_rem = quantize_eur(debt - work_rem)
        else:
            work_rem = min(quantize_eur((debt * w_cons) / tot_cons), debt, w_cons)
            personal_rem = quantize_eur(debt - work_rem)
        debtors.append(
            {
                "user_id": u["user_id"],
                "full_name": u["full_name"],
                "rem": debt,
                "personal_rem": personal_rem,
                "work_rem": work_rem,
            }
        )

    creditors = [
        {"user_id": u["user_id"], "full_name": u["full_name"], "rem": quantize_eur(D(u["net_balance"]))}
        for u in user_summaries
        if quantize_eur(u["net_balance"]) > ZERO
    ]
    debtors.sort(key=lambda x: (-x["rem"], x["user_id"]))
    creditors.sort(key=lambda x: (-x["rem"], x["user_id"]))

    suggested_settlements: list[dict] = []
    di, ci = 0, 0
    while di < len(debtors) and ci < len(creditors):
        d = debtors[di]
        c = creditors[ci]
        amt = min(d["rem"], c["rem"])
        if amt > ZERO:
            if amt >= d["rem"]:
                w_part = quantize_eur(d["work_rem"])
                p_part = quantize_eur(amt - w_part)
            else:
                w_part = min(quantize_eur((d["work_rem"] * amt) / d["rem"]), amt, d["work_rem"])
                p_part = quantize_eur(amt - w_part)
            suggested_settlements.append(
                {
                    "from_user_id": d["user_id"],
                    "from_user_name": d["full_name"],
                    "to_user_id": c["user_id"],
                    "to_user_name": c["full_name"],
                    "amount_eur": str(quantize_eur(amt)),
                    "personal_amount_eur": str(quantize_eur(p_part)),
                    "work_amount_eur": str(quantize_eur(w_part)),
                    "includes_work_costs": bool(w_part > ZERO),
                }
            )
            d["rem"] = quantize_eur(d["rem"] - amt)
            d["work_rem"] = quantize_eur(max(ZERO, d["work_rem"] - w_part))
            d["personal_rem"] = quantize_eur(max(ZERO, d["personal_rem"] - p_part))
            c["rem"] = quantize_eur(c["rem"] - amt)
        if d["rem"] <= ZERO:
            di += 1
        if c["rem"] <= ZERO:
            ci += 1

    total_advances = sum((u["fuel_advances"] for u in user_summaries), ZERO)
    total_personal = sum((u["personal_consumed"] for u in user_summaries), ZERO)
    total_reimbursed = sum((u["reimbursements_received"] for u in user_summaries), ZERO)
    total_common_fund = sum((u["common_fund_deposits"] for u in user_summaries), ZERO)
    net_group_position = sum((u["net_balance"] for u in user_summaries), ZERO)
    pending_work_reimbursement = quantize_eur(max(ZERO, work_total - total_reimbursed))
    entity_summary = _build_entity_reimbursement_summary(
        db,
        budget_id=budget_id,
        scoped_vids=scoped_vids,
        user_summaries=user_summaries,
        total_work_consumed=work_total,
        total_reimbursed=total_reimbursed,
        work_charged_mode=work_charged_mode,
    )

    return {
        "users": user_summaries,
        "total_fuel_advances": quantize_eur(total_advances),
        "total_personal_consumed": quantize_eur(total_personal),
        "total_work_consumed": quantize_eur(work_total),
        "total_reimbursements": quantize_eur(total_reimbursed),
        "total_common_fund_deposits": quantize_eur(total_common_fund),
        "net_group_position": quantize_eur(net_group_position),
        "pending_work_reimbursement_eur": pending_work_reimbursement,
        "work_costs_charged_to_users": work_charged_mode,
        "entity_summary": entity_summary,
        "suggested_settlements": suggested_settlements,
    }


def get_user_personal_overview(db: Session, user_id: int) -> dict:
    """Riepilogo personale trasversale a tutti gli account/gruppi per la pagina personale comune."""
    user = db.get(User, user_id)
    if not user:
        raise ValueError("Utente non trovato")

    global_bal = get_user_balance_summary(db, user_id)

    completed_segs = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.is_unattributed_gap.is_(False),
            )
        )
    )
    pax_seg_ids = set(
        db.scalars(select(TripPassenger.segment_id).where(TripPassenger.user_id == user_id))
    )
    veh_budget_map = {v.id: v.budget_id for v in db.scalars(select(Vehicle))}

    personal_km_total = 0
    work_km_total = 0
    km_by_budget: dict[int | None, dict[str, int]] = {}

    for seg in completed_segs:
        dist = seg.distance_km or 0
        eff_bid = seg.budget_id if seg.budget_id is not None else veh_budget_map.get(seg.vehicle_id)
        bucket = km_by_budget.setdefault(eff_bid, {"personal_km": 0, "work_km": 0})
        if seg.trip_type == TripType.WORK and (seg.driver_id == user_id or seg.id in pax_seg_ids):
            work_km_total += dist
            bucket["work_km"] += dist
        elif seg.trip_type == TripType.PERSONAL and (seg.driver_id == user_id or seg.id in pax_seg_ids):
            personal_km_total += dist
            bucket["personal_km"] += dist

    budgets = list(db.scalars(select(Budget).order_by(Budget.is_active.desc(), Budget.name.asc())))
    budgets_map = {b.id: b for b in budgets}
    member_budget_ids = set(
        db.scalars(select(BudgetMember.budget_id).where(BudgetMember.user_id == user_id))
    )
    entry_budget_ids = {
        e.budget_id
        for e in db.scalars(select(AccountingEntry).where(AccountingEntry.user_id == user_id))
        if e.budget_id is not None
    }

    relevant_bids = sorted(
        (member_budget_ids | entry_budget_ids | {k for k in km_by_budget.keys() if k is not None})
        & set(budgets_map.keys())
    )

    by_group: list[dict] = []
    for bid in relevant_bids:
        b = budgets_map[bid]
        bsum = get_user_balance_summary(db, user_id, budget_id=bid)
        kinfo = km_by_budget.get(bid, {"personal_km": 0, "work_km": 0})
        by_group.append(
            {
                "budget_id": bid,
                "budget_name": b.name,
                "is_active": b.is_active,
                "personal_km": kinfo["personal_km"],
                "work_km": kinfo["work_km"],
                "fuel_advances": str(bsum["fuel_advances"]),
                "personal_consumed": str(bsum["personal_consumed"]),
                "work_consumed": str(bsum["work_consumed"]),
                "work_charged_to_user": str(bsum["work_charged_to_user"]),
                "net_balance": str(bsum["net_balance"]),
            }
        )

    recent_entries = [
        {
            "id": e.id,
            "entry_type": e.entry_type.value,
            "amount_eur": str(e.amount_eur),
            "description": e.description,
            "entry_date": e.entry_date,
            "is_reversed": e.is_reversed,
            "budget_id": e.budget_id,
            "budget_name": budgets_map[e.budget_id].name if e.budget_id in budgets_map else None,
        }
        for e in db.scalars(
            select(AccountingEntry)
            .where(AccountingEntry.user_id == user_id)
            .order_by(AccountingEntry.entry_date.desc(), AccountingEntry.id.desc())
            .limit(15)
        )
    ]

    return {
        "user": {
            "id": user.id,
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role.value,
        },
        "global_summary": {
            "net_balance": str(global_bal["net_balance"]),
            "fuel_advances": str(global_bal["fuel_advances"]),
            "personal_consumed": str(global_bal["personal_consumed"]),
            "work_consumed": str(global_bal["work_consumed"]),
            "work_charged_to_user": str(global_bal["work_charged_to_user"]),
            "work_costs_charged_to_users": global_bal["work_costs_charged_to_users"],
            "reimbursements_received": str(global_bal["reimbursements_received"]),
            "settlements_paid": str(global_bal["settlements_paid"]),
            "settlements_received": str(global_bal["settlements_received"]),
            "common_fund_deposits": str(global_bal["common_fund_deposits"]),
            "personal_km": personal_km_total,
            "work_km": work_km_total,
        },
        "by_group": by_group,
        "recent_entries": recent_entries,
    }
