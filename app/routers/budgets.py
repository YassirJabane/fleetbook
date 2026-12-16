from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user, require_admin
from app.models.budget import Budget, BudgetMember, BudgetTransaction
from app.models.refuel import Refuel
from app.models.trip import TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.common import BudgetCreateIn, BudgetTxCreateIn, BudgetUpdateIn
from app.services import budget_engine
from app.services.audit_engine import log_audit
from app.utils.money import format_zar_audit_tag, quantize_eur, resolve_monetary_input
from app.utils.time import now_rome

router = APIRouter(prefix="/api/budgets", tags=["budgets"])


def _sync_budget_members(db: Session, budget_id: int, member_ids: list[int]) -> None:
    unique_ids = sorted({int(uid) for uid in member_ids})
    for uid in unique_ids:
        if not db.get(User, uid):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Utente membro #{uid} non trovato",
            )
    existing = list(db.scalars(select(BudgetMember).where(BudgetMember.budget_id == budget_id)))
    for row in existing:
        db.delete(row)
    db.flush()
    for uid in unique_ids:
        db.add(BudgetMember(budget_id=budget_id, user_id=uid))
    db.flush()


def _sync_budget_vehicles(db: Session, budget: Budget, vehicle_ids: list[int]) -> None:
    unique_ids = sorted({int(vid) for vid in vehicle_ids})
    vehicles_by_id: dict[int, Vehicle] = {}
    for vid in unique_ids:
        v = db.get(Vehicle, vid)
        if not v:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Veicolo #{vid} non trovato",
            )
        vehicles_by_id[vid] = v

    for existing_v in db.scalars(select(Vehicle).where(Vehicle.budget_id == budget.id, Vehicle.is_active.is_(True))):
        if existing_v.id not in vehicles_by_id:
            existing_v.budget_id = None

    for vid, v in vehicles_by_id.items():
        for other_b in db.scalars(select(Budget).where(Budget.vehicle_id == vid, Budget.id != budget.id)):
            replacement = db.scalar(
                select(Vehicle.id)
                .where(Vehicle.budget_id == other_b.id, Vehicle.id.notin_(unique_ids))
                .order_by(Vehicle.id.asc())
                .limit(1)
            )
            other_b.vehicle_id = replacement
        v.budget_id = budget.id

    if unique_ids:
        if budget.vehicle_id not in vehicles_by_id:
            budget.vehicle_id = unique_ids[0]
    else:
        budget.vehicle_id = None
    db.flush()


@router.get("")
def list_budgets(
    include_inactive: bool = False,
    group_name: str | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(Budget).order_by(Budget.is_active.desc(), Budget.group_name.asc(), Budget.name.asc())
    if not include_inactive:
        stmt = stmt.where(Budget.is_active.is_(True))
    if group_name:
        stmt = stmt.where(func.lower(Budget.group_name) == group_name.strip().lower())
    return [budget_engine.compute_budget_summary(db, b) for b in db.scalars(stmt)]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_budget(
    payload: BudgetCreateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    name = payload.name.strip()
    if db.scalar(select(Budget).where(func.lower(Budget.name) == name.lower())):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Esiste già un budget con questo nome")
    if payload.vehicle_id is not None and not db.get(Vehicle, payload.vehicle_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo associato non trovato")
    if payload.period_start and payload.period_end and payload.period_end < payload.period_start:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="La data fine periodo non può precedere l'inizio")

    try:
        allocated_eur, _curr, _orig, _rate = resolve_monetary_input(
            db,
            amount_eur=payload.allocated_amount_eur,
            amount=payload.allocated_amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
            allow_zero=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    budget = Budget(
        name=name,
        category=payload.category,
        group_name=payload.group_name.strip() if payload.group_name and payload.group_name.strip() else None,
        allocated_amount_eur=allocated_eur,
        vehicle_id=payload.vehicle_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        alert_threshold_pct=payload.alert_threshold_pct,
        auto_track_work_costs=payload.auto_track_work_costs,
        auto_track_members_personal=payload.auto_track_members_personal,
        notes=payload.notes,
        is_active=True,
        created_by_id=admin.id,
    )
    db.add(budget)
    db.flush()
    if payload.member_ids:
        _sync_budget_members(db, budget.id, payload.member_ids)
    if payload.vehicle_ids is not None:
        _sync_budget_vehicles(db, budget, payload.vehicle_ids)

    log_audit(
        db,
        user_id=admin.id,
        action="BUDGET_CREATED",
        entity_type="budget",
        entity_id=budget.id,
        after={
            "name": budget.name,
            "category": budget.category.value,
            "group_name": budget.group_name,
            "allocated_amount_eur": str(budget.allocated_amount_eur),
            "vehicle_id": budget.vehicle_id,
            "vehicle_ids": payload.vehicle_ids,
            "auto_track_work_costs": budget.auto_track_work_costs,
            "auto_track_members_personal": budget.auto_track_members_personal,
            "member_ids": payload.member_ids,
        },
    )
    db.commit()
    db.refresh(budget)
    return budget_engine.compute_budget_summary(db, budget)


@router.patch("/{budget_id}")
def update_budget(
    budget_id: int,
    payload: BudgetUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    budget = db.get(Budget, budget_id)
    if not budget:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget non trovato")

    before = {
        "name": budget.name,
        "allocated_amount_eur": str(budget.allocated_amount_eur),
        "is_active": budget.is_active,
    }
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        old_name = budget.name
        new_name = data["name"].strip()
        other = db.scalar(select(Budget).where(func.lower(Budget.name) == new_name.lower(), Budget.id != budget_id))
        if other:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Esiste già un budget con questo nome")
        budget.name = new_name
        if "group_name" not in data and (not budget.group_name or budget.group_name == old_name):
            budget.group_name = new_name
    if "category" in data and data["category"] is not None:
        budget.category = data["category"]
    if "group_name" in data:
        gn = data["group_name"]
        budget.group_name = gn.strip() if gn and gn.strip() else None
    if (
        ("allocated_amount" in data and data["allocated_amount"] is not None)
        or ("allocated_amount_eur" in data and data["allocated_amount_eur"] is not None)
    ):
        try:
            allocated_eur, _curr, _orig, _rate = resolve_monetary_input(
                db,
                amount_eur=data.get("allocated_amount_eur"),
                amount=data.get("allocated_amount"),
                currency=data.get("currency") or "EUR",
                exchange_rate_zar_per_eur=data.get("exchange_rate_zar_per_eur"),
                allow_zero=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        budget.allocated_amount_eur = allocated_eur
    if "vehicle_id" in data:
        if data["vehicle_id"] is not None and not db.get(Vehicle, data["vehicle_id"]):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo associato non trovato")
        budget.vehicle_id = data["vehicle_id"]
    if "period_start" in data:
        budget.period_start = data["period_start"]
    if "period_end" in data:
        budget.period_end = data["period_end"]
    if budget.period_start and budget.period_end and budget.period_end < budget.period_start:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="La data fine periodo non può precedere l'inizio")
    if "alert_threshold_pct" in data and data["alert_threshold_pct"] is not None:
        budget.alert_threshold_pct = data["alert_threshold_pct"]
    if "auto_track_work_costs" in data and data["auto_track_work_costs"] is not None:
        budget.auto_track_work_costs = data["auto_track_work_costs"]
    if "auto_track_members_personal" in data and data["auto_track_members_personal"] is not None:
        budget.auto_track_members_personal = data["auto_track_members_personal"]
    if "member_ids" in data and data["member_ids"] is not None:
        _sync_budget_members(db, budget.id, data["member_ids"])
    if "vehicle_ids" in data and data["vehicle_ids"] is not None:
        _sync_budget_vehicles(db, budget, data["vehicle_ids"])
    if "notes" in data:
        budget.notes = data["notes"]
    if "is_active" in data and data["is_active"] is not None:
        budget.is_active = data["is_active"]

    log_audit(
        db,
        user_id=admin.id,
        action="BUDGET_UPDATED",
        entity_type="budget",
        entity_id=budget.id,
        before=before,
        after={
            "name": budget.name,
            "allocated_amount_eur": str(budget.allocated_amount_eur),
            "vehicle_id": budget.vehicle_id,
            "vehicle_ids": data.get("vehicle_ids"),
            "is_active": budget.is_active,
        },
    )
    db.commit()
    db.refresh(budget)
    return budget_engine.compute_budget_summary(db, budget)


@router.delete("/{budget_id}")
def delete_or_archive_budget(
    budget_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    budget = db.get(Budget, budget_id)
    if not budget:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget non trovato")

    has_tx = db.scalar(select(func.count(BudgetTransaction.id)).where(BudgetTransaction.budget_id == budget_id)) or 0
    has_ref = db.scalar(select(func.count(Refuel.id)).where(Refuel.budget_id == budget_id)) or 0
    has_seg = db.scalar(select(func.count(TripSegment.id)).where(TripSegment.budget_id == budget_id)) or 0

    if has_tx == 0 and has_ref == 0 and has_seg == 0:
        name = budget.name
        for v in db.scalars(select(Vehicle).where(Vehicle.budget_id == budget_id)):
            v.budget_id = None
        db.delete(budget)
        log_audit(
            db,
            user_id=admin.id,
            action="BUDGET_DELETED",
            entity_type="budget",
            entity_id=budget_id,
            before={"name": name},
        )
        db.commit()
        return {"id": budget_id, "mode": "deleted"}

    budget.is_active = False
    log_audit(
        db,
        user_id=admin.id,
        action="BUDGET_ARCHIVED",
        entity_type="budget",
        entity_id=budget_id,
        after={"is_active": False},
    )
    db.commit()
    return {"id": budget_id, "mode": "archived"}


@router.post("/{budget_id}/transactions", status_code=status.HTTP_201_CREATED)
def add_budget_transaction(
    budget_id: int,
    payload: BudgetTxCreateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    budget = db.get(Budget, budget_id)
    if not budget or not budget.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget non trovato o archiviato")
    if payload.vehicle_id is not None and not db.get(Vehicle, payload.vehicle_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    try:
        amt, orig_curr, orig_amt, used_rate = resolve_monetary_input(
            db,
            amount_eur=payload.amount_eur,
            amount=payload.amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    zar_tag = format_zar_audit_tag(orig_curr, orig_amt, used_rate)
    tx = BudgetTransaction(
        budget_id=budget.id,
        tx_type=payload.tx_type,
        amount_eur=amt,
        tx_date=payload.tx_date or now_rome(),
        description=f"{payload.description.strip()}{zar_tag}"[:300],
        vehicle_id=payload.vehicle_id,
        created_by_id=admin.id,
    )
    db.add(tx)
    db.flush()
    log_audit(
        db,
        user_id=admin.id,
        action="BUDGET_TX_CREATED",
        entity_type="budget_transaction",
        entity_id=tx.id,
        after={
            "budget_id": budget.id,
            "tx_type": tx.tx_type.value,
            "amount_eur": str(amt),
            "description": tx.description,
        },
    )
    db.commit()
    db.refresh(budget)
    return budget_engine.compute_budget_summary(db, budget)
