from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.accounting import AccountingEntry
from app.models.budget import Budget, BudgetMember, BudgetTransaction
from app.models.enums import (
    BudgetTxType,
    CostStatus,
    LedgerEntryType,
    RefuelStatus,
    SegmentStatus,
    TripType,
)
from app.models.refuel import Refuel
from app.models.trip import TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.utils.money import ZERO, D, quantize_eur, split_amount_equally
from app.utils.time import to_rome


def validate_active_budget(db: Session, budget_id: int | None) -> Budget | None:
    if budget_id is None:
        return None
    budget = db.get(Budget, budget_id)
    if not budget or not budget.is_active:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Budget selezionato non trovato o archiviato",
        )
    return budget


def _budget_matches_segment(
    budget: Budget,
    seg: TripSegment,
    *,
    ignore_vehicle: bool = False,
    owned_vehicle_ids: set[int] | None = None,
) -> bool:
    if not ignore_vehicle:
        vids = (
            owned_vehicle_ids
            if owned_vehicle_ids is not None
            else ({budget.vehicle_id} if budget.vehicle_id is not None else set())
        )
        if vids and seg.vehicle_id not in vids:
            return False
    seg_dt = to_rome(seg.started_at)
    if budget.period_start and seg_dt and seg_dt.date() < budget.period_start:
        return False
    if budget.period_end and seg_dt and seg_dt.date() > budget.period_end:
        return False
    return True


def _collect_auto_personal_items(db: Session, budget: Budget, member_ids: list[int]) -> list[dict]:
    """
    Calcola le quote PERSONAL dei membri del gruppo su segmenti privi di budget_id esplicito.
    Se un utente è condiviso tra più budget attivi compatibili (stesso veicolo/periodo),
    ripartisce la quota con split_amount_equally sugli ID budget per evitare doppi conteggi.
    """
    if not budget.auto_track_members_personal or not member_ids:
        return []

    candidate_budgets = list(
        db.scalars(
            select(Budget).where(
                Budget.is_active.is_(True),
                Budget.auto_track_members_personal.is_(True),
            )
        )
    )
    budget_members_map: dict[int, set[int]] = {}
    for cb in candidate_budgets:
        cb_mids = set(db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == cb.id)))
        budget_members_map[cb.id] = cb_mids

    stmt = (
        select(AccountingEntry, TripSegment)
        .join(TripSegment, AccountingEntry.segment_id == TripSegment.id)
        .where(
            AccountingEntry.user_id.in_(member_ids),
            AccountingEntry.entry_type == LedgerEntryType.PERSONAL_CONSUMPTION,
            AccountingEntry.is_reversed.is_(False),
            TripSegment.status == SegmentStatus.COMPLETED,
            TripSegment.cost_status == CostStatus.CONSOLIDATED,
            TripSegment.budget_id.is_(None),
            TripSegment.is_unattributed_gap.is_(False),
        )
        .order_by(AccountingEntry.entry_date.asc(), AccountingEntry.id.asc())
    )

    items: list[dict] = []
    for entry, seg in db.execute(stmt).all():
        if entry.user_id is None or not _budget_matches_segment(budget, seg, ignore_vehicle=True):
            continue

        compatible_ids = [
            cb.id
            for cb in candidate_budgets
            if entry.user_id in budget_members_map.get(cb.id, set()) and _budget_matches_segment(cb, seg, ignore_vehicle=True)
        ]
        if budget.id not in compatible_ids:
            compatible_ids.append(budget.id)

        raw_abs = quantize_eur(abs(D(entry.amount_eur)))
        if raw_abs <= ZERO:
            continue
        shares = split_amount_equally(raw_abs, compatible_ids)
        share_amt = shares.get(budget.id, ZERO)
        if share_amt <= ZERO:
            continue

        items.append(
            {
                "entry_id": entry.id,
                "user_id": entry.user_id,
                "segment_id": seg.id,
                "amount_eur": share_amt,
                "shared_count": len(compatible_ids),
                "date": seg.ended_at or seg.started_at,
                "description": f"{entry.description}" + (f" [quota condivisa 1/{len(compatible_ids)}]" if len(compatible_ids) > 1 else ""),
            }
        )
    return items


def _collect_auto_work_segments(db: Session, budget: Budget, member_ids: list[int]) -> list[TripSegment]:
    if not budget.auto_track_work_costs:
        return []
    owned_vids = get_budget_vehicle_ids(db, budget.id)
    stmt = (
        select(TripSegment)
        .where(
            TripSegment.trip_type == TripType.WORK,
            TripSegment.status == SegmentStatus.COMPLETED,
            TripSegment.cost_status == CostStatus.CONSOLIDATED,
            TripSegment.budget_id.is_(None),
            TripSegment.is_unattributed_gap.is_(False),
        )
        .order_by(TripSegment.started_at.asc(), TripSegment.id.asc())
    )
    if owned_vids:
        stmt = stmt.where(TripSegment.vehicle_id.in_(owned_vids))
    if member_ids:
        stmt = stmt.where(TripSegment.driver_id.in_(member_ids))

    rows: list[TripSegment] = []
    for seg in db.scalars(stmt):
        if seg.total_cost is None:
            continue
        if _budget_matches_segment(budget, seg, owned_vehicle_ids=owned_vids):
            rows.append(seg)
    return rows


def compute_budget_summary(db: Session, budget: Budget) -> dict:
    """
    Calcola in modo deterministico (Decimal) stato e disponibilità di un budget,
    supportando la separazione per gruppi anche con utenti condivisi tra più gruppi.
    """
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    member_ids = sorted(
        set(db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget.id)))
    )
    member_names = [users_map.get(uid, f"#{uid}") for uid in member_ids]

    txs = list(
        db.scalars(
            select(BudgetTransaction)
            .where(BudgetTransaction.budget_id == budget.id)
            .order_by(BudgetTransaction.tx_date.desc(), BudgetTransaction.id.desc())
        )
    )

    top_ups = quantize_eur(sum((D(t.amount_eur) for t in txs if t.tx_type == BudgetTxType.TOP_UP), ZERO))
    manual_expenses = quantize_eur(sum((D(t.amount_eur) for t in txs if t.tx_type == BudgetTxType.EXPENSE), ZERO))

    linked_refuels = list(
        db.scalars(
            select(Refuel).where(
                Refuel.budget_id == budget.id,
                Refuel.status == RefuelStatus.ACTIVE,
            )
        )
    )
    linked_refuels_eur = quantize_eur(sum((D(r.amount_eur) for r in linked_refuels), ZERO))

    linked_segments = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.budget_id == budget.id,
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.cost_status == CostStatus.CONSOLIDATED,
            )
        )
    )
    linked_segments_eur = quantize_eur(
        sum((D(s.total_cost) for s in linked_segments if s.total_cost is not None), ZERO)
    )

    auto_work_segs = _collect_auto_work_segments(db, budget, member_ids)
    auto_work_eur = quantize_eur(sum((D(s.total_cost) for s in auto_work_segs if s.total_cost is not None), ZERO))

    auto_personal_items = _collect_auto_personal_items(db, budget, member_ids)
    auto_personal_eur = quantize_eur(sum((item["amount_eur"] for item in auto_personal_items), ZERO))

    member_totals: dict[int, Decimal] = {uid: ZERO for uid in member_ids}
    for item in auto_personal_items:
        uid = item["user_id"]
        member_totals[uid] = quantize_eur(member_totals.get(uid, ZERO) + item["amount_eur"])
    for seg in [*linked_segments, *auto_work_segs]:
        if seg.driver_id in member_totals and seg.total_cost is not None:
            member_totals[seg.driver_id] = quantize_eur(member_totals[seg.driver_id] + D(seg.total_cost))

    allocated = quantize_eur(budget.allocated_amount_eur)
    effective_budget = quantize_eur(allocated + top_ups)
    spent = quantize_eur(
        manual_expenses + linked_refuels_eur + linked_segments_eur + auto_work_eur + auto_personal_eur
    )
    remaining = quantize_eur(effective_budget - spent)

    if effective_budget > ZERO:
        usage_pct = float(((spent / effective_budget) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        if remaining < ZERO:
            status_flag = "EXCEEDED"
        elif usage_pct >= float(budget.alert_threshold_pct):
            status_flag = "WARNING"
        else:
            status_flag = "OK"
    else:
        # Profilo gruppo senza plafond fisso in EUR: non genera falsi allarmi di sforamento
        usage_pct = 0.0
        status_flag = "OK"

    owned_vids = get_budget_vehicle_ids(db, budget.id)
    assigned_vehicles = (
        list(db.scalars(select(Vehicle).where(Vehicle.id.in_(owned_vids)).order_by(Vehicle.id.asc())))
        if owned_vids
        else []
    )
    primary_vehicle = db.get(Vehicle, budget.vehicle_id) if budget.vehicle_id else (assigned_vehicles[0] if assigned_vehicles else None)
    if len(assigned_vehicles) == 1:
        vehicle_display_name = assigned_vehicles[0].name
    elif len(assigned_vehicles) > 1:
        vehicle_display_name = ", ".join(v.name for v in assigned_vehicles)
    else:
        vehicle_display_name = "Tutta la flotta"

    return {
        "id": budget.id,
        "name": budget.name,
        "category": budget.category.value,
        "group_name": budget.group_name,
        "allocated_amount_eur": str(allocated),
        "top_ups_eur": str(top_ups),
        "effective_budget_eur": str(effective_budget),
        "manual_expenses_eur": str(manual_expenses),
        "linked_refuels_eur": str(linked_refuels_eur),
        "linked_segments_eur": str(linked_segments_eur),
        "auto_work_eur": str(auto_work_eur),
        "auto_personal_eur": str(auto_personal_eur),
        "spent_eur": str(spent),
        "remaining_eur": str(remaining),
        "usage_pct": usage_pct,
        "status_flag": status_flag,
        "vehicle_id": budget.vehicle_id,
        "vehicle_name": vehicle_display_name,
        "vehicle_plate": primary_vehicle.plate if primary_vehicle else None,
        "vehicle_ids": [v.id for v in assigned_vehicles],
        "vehicle_names": [v.name for v in assigned_vehicles],
        "vehicles": [{"id": v.id, "name": v.name, "plate": v.plate} for v in assigned_vehicles],
        "period_start": budget.period_start,
        "period_end": budget.period_end,
        "alert_threshold_pct": budget.alert_threshold_pct,
        "auto_track_work_costs": budget.auto_track_work_costs,
        "auto_track_members_personal": budget.auto_track_members_personal,
        "member_ids": member_ids,
        "member_names": member_names,
        "member_breakdown": [
            {"user_id": uid, "full_name": users_map.get(uid, f"#{uid}"), "amount_eur": str(member_totals[uid])}
            for uid in member_ids
        ],
        "notes": budget.notes,
        "is_active": budget.is_active,
        "linked_count": len(txs) + len(linked_refuels) + len(linked_segments),
        "recent_transactions": [
            {
                "id": t.id,
                "tx_type": t.tx_type.value,
                "amount_eur": str(quantize_eur(t.amount_eur)),
                "tx_date": t.tx_date,
                "description": t.description,
                "vehicle_id": t.vehicle_id,
            }
            for t in txs[:10]
        ],
    }


def get_budget_statement_items(db: Session, budget: Budget) -> list[dict]:
    """
    Restituisce tutte le voci cronologiche che compongono il saldo del budget
    (movimenti manuali, rifornimenti collegati, segmenti collegati, auto-track WORK e PERSONAL membri).
    """
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    member_ids = sorted(
        set(db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget.id)))
    )

    events: list[tuple[datetime, int, int, dict]] = []

    txs = list(db.scalars(select(BudgetTransaction).where(BudgetTransaction.budget_id == budget.id)))
    for t in txs:
        dt = to_rome(t.tx_date) or to_rome(t.created_at)
        assert dt is not None
        signed = quantize_eur(D(t.amount_eur) if t.tx_type == BudgetTxType.TOP_UP else -D(t.amount_eur))
        events.append(
            (
                dt,
                1,
                t.id,
                {
                    "dt": dt,
                    "tipo": "Ricarica" if t.tx_type == BudgetTxType.TOP_UP else "Spesa manuale",
                    "descrizione": t.description,
                    "signed_amount": signed,
                },
            )
        )

    for r in db.scalars(select(Refuel).where(Refuel.budget_id == budget.id, Refuel.status == RefuelStatus.ACTIVE)):
        dt = to_rome(r.refuel_date) or to_rome(r.created_at)
        assert dt is not None
        amt = quantize_eur(r.amount_eur)
        payer = users_map.get(r.payer_id, f"#{r.payer_id}")
        events.append(
            (
                dt,
                2,
                r.id,
                {
                    "dt": dt,
                    "tipo": "Rifornimento",
                    "descrizione": f"Rifornimento #{r.id} ({r.odometer} km, pagato da {payer})",
                    "signed_amount": -amt,
                },
            )
        )

    for s in db.scalars(
        select(TripSegment).where(
            TripSegment.budget_id == budget.id,
            TripSegment.status == SegmentStatus.COMPLETED,
            TripSegment.cost_status == CostStatus.CONSOLIDATED,
        )
    ):
        if s.total_cost is None:
            continue
        dt = to_rome(s.ended_at or s.started_at)
        assert dt is not None
        amt = quantize_eur(s.total_cost)
        events.append(
            (
                dt,
                3,
                s.id,
                {
                    "dt": dt,
                    "tipo": f"Viaggio {s.trip_type.value}",
                    "descrizione": f"Viaggio #{s.trip_id} seg.{s.segment_index}: {s.origin} -> {s.destination} ({s.distance_km} km)",
                    "signed_amount": -amt,
                },
            )
        )

    for s in _collect_auto_work_segments(db, budget, member_ids):
        if s.total_cost is None:
            continue
        dt = to_rome(s.ended_at or s.started_at)
        assert dt is not None
        amt = quantize_eur(s.total_cost)
        drv = users_map.get(s.driver_id, "-") if s.driver_id else "-"
        events.append(
            (
                dt,
                4,
                s.id,
                {
                    "dt": dt,
                    "tipo": "Consumo Lavoro (auto)",
                    "descrizione": f"Viaggio #{s.trip_id} seg.{s.segment_index} ({drv}): {s.origin} -> {s.destination}",
                    "signed_amount": -amt,
                },
            )
        )

    for item in _collect_auto_personal_items(db, budget, member_ids):
        dt = to_rome(item["date"])
        assert dt is not None
        uname = users_map.get(item["user_id"], f"#{item['user_id']}")
        events.append(
            (
                dt,
                5,
                item["entry_id"],
                {
                    "dt": dt,
                    "tipo": "Quota Personale Gruppo",
                    "descrizione": f"{uname}: {item['description']}",
                    "signed_amount": -item["amount_eur"],
                },
            )
        )

    events.sort(key=lambda x: (x[0], x[1], x[2]))
    return [ev[3] for ev in events]


def get_budget_vehicle_ids(db: Session, budget_id: int) -> set[int]:
    """Restituisce gli ID veicolo associati al workspace/gruppo includendo i predecessori sostituiti."""
    vids = set(db.scalars(select(Vehicle.id).where(Vehicle.budget_id == budget_id)))
    b = db.get(Budget, budget_id)
    if b and b.vehicle_id is not None:
        vids.add(b.vehicle_id)
    if not vids:
        return vids
    from app.services import rental_engine

    return rental_engine.expand_vehicle_ids_with_predecessors(db, vids)


def trip_matches_budget(
    budget: Budget,
    segments: list[TripSegment],
    member_ids: set[int] | None = None,
    owned_vehicle_ids: set[int] | None = None,
) -> bool:
    """Verifica se un viaggio appartiene al budget (tag esplicito, veicolo workspace o auto-tracking gruppo/lavoro)."""
    mids = member_ids or set()
    vids = owned_vehicle_ids or set()
    for seg in segments:
        if seg.budget_id == budget.id:
            return True
        if seg.budget_id is not None or seg.is_unattributed_gap:
            continue
        if vids and seg.vehicle_id in vids:
            return True
        if budget.auto_track_work_costs and seg.trip_type == TripType.WORK and _budget_matches_segment(budget, seg):
            if not mids or seg.driver_id in mids:
                return True
        if budget.auto_track_members_personal and mids and seg.trip_type == TripType.PERSONAL and _budget_matches_segment(budget, seg, ignore_vehicle=True):
            occupants = {p.user_id for p in seg.passengers}
            if seg.driver_id is not None:
                occupants.add(seg.driver_id)
            if occupants & mids:
                return True
    return False


def get_users_group_info_map(db: Session, user_ids: list[int]) -> dict[int, dict]:
    """Restituisce mappa {user_id: {budget_ids, budget_names, default_budget_id}} per gruppi attivi."""
    result: dict[int, dict] = {
        uid: {"budget_ids": [], "budget_names": [], "default_budget_id": None}
        for uid in user_ids
    }
    if not user_ids:
        return result

    rows = db.execute(
        select(BudgetMember.user_id, Budget.id, Budget.name)
        .join(Budget, BudgetMember.budget_id == Budget.id)
        .where(BudgetMember.user_id.in_(user_ids), Budget.is_active.is_(True))
        .order_by(Budget.id.asc())
    ).all()
    for uid, bid, bname in rows:
        entry = result.setdefault(uid, {"budget_ids": [], "budget_names": [], "default_budget_id": None})
        entry["budget_ids"].append(bid)
        entry["budget_names"].append(bname)
        if entry["default_budget_id"] is None:
            entry["default_budget_id"] = bid
    return result


def get_user_group_info(db: Session, user_id: int) -> dict:
    return get_users_group_info_map(db, [user_id]).get(
        user_id, {"budget_ids": [], "budget_names": [], "default_budget_id": None}
    )


def sync_user_budgets(db: Session, user_id: int, budget_ids: list[int]) -> None:
    """Sincronizza l'appartenenza di un utente ai gruppi attivi, preservando eventuali archivi storici."""
    unique_ids = sorted({int(bid) for bid in budget_ids})
    for bid in unique_ids:
        validate_active_budget(db, bid)

    existing_active = list(
        db.scalars(
            select(BudgetMember)
            .join(Budget, BudgetMember.budget_id == Budget.id)
            .where(BudgetMember.user_id == user_id, Budget.is_active.is_(True))
        )
    )
    existing_by_bid = {m.budget_id: m for m in existing_active}
    target_set = set(unique_ids)

    for bid, row in existing_by_bid.items():
        if bid not in target_set:
            db.delete(row)
    db.flush()

    for bid in unique_ids:
        if bid not in existing_by_bid:
            db.add(BudgetMember(budget_id=bid, user_id=user_id))
    db.flush()
