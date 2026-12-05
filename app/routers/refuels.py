from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.database import begin_immediate, get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user, require_admin
from app.models.accounting import AccountingEntry
from app.models.enums import UserRole
from app.models.refuel import Refuel, RefuelCycle
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.common import RefuelCreateIn, RefuelRectifyIn
from app.services import accounting_engine, budget_engine, fuel_engine, trip_engine
from app.services.audit_engine import log_audit

router = APIRouter(prefix="/api/refuels", tags=["refuels"])


def _serialize_refuel(db: Session, r: Refuel) -> dict:
    v = db.get(Vehicle, r.vehicle_id)
    payer = db.get(User, r.payer_id)
    recorder = db.get(User, r.recorded_by_id)
    return {
        "id": r.id,
        "vehicle_id": r.vehicle_id,
        "vehicle_name": v.name if v else f"#{r.vehicle_id}",
        "vehicle_plate": v.plate if v else "-",
        "payer_id": r.payer_id,
        "payer_name": payer.full_name if payer else f"#{r.payer_id}",
        "recorded_by_id": r.recorded_by_id,
        "recorded_by_name": recorder.full_name if recorder else "-",
        "refuel_date": r.refuel_date,
        "odometer": r.odometer,
        "amount_eur": str(r.amount_eur),
        "liters": str(r.liters),
        "price_per_liter": str(r.price_per_liter),
        "refuel_type": r.refuel_type.value,
        "status": r.status.value,
        "rectifies_refuel_id": r.rectifies_refuel_id,
        "rectify_reason": r.rectify_reason,
        "receipt_photo_id": r.receipt_photo_id,
        "cycle_id": r.cycle_id,
        "budget_id": r.budget_id,
        "notes": r.notes,
    }


@router.get("")
def list_refuels(
    vehicle_id: int | None = None,
    budget_id: int | None = None,
    include_voided: bool = False,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(Refuel).order_by(Refuel.refuel_date.desc(), Refuel.id.desc())
    if vehicle_id is not None:
        stmt = stmt.where(Refuel.vehicle_id == vehicle_id)
    if budget_id is not None:
        owned_vids = set(db.scalars(select(Vehicle.id).where(Vehicle.budget_id == budget_id)))
        if owned_vids:
            stmt = stmt.where(
                or_(
                    Refuel.budget_id == budget_id,
                    (Refuel.budget_id.is_(None) & Refuel.vehicle_id.in_(owned_vids)),
                )
            )
        else:
            stmt = stmt.where(Refuel.budget_id == budget_id)
    rows = []
    for r in db.scalars(stmt):
        if not include_voided and r.status.value != "ACTIVE":
            continue
        rows.append(_serialize_refuel(db, r))
    return rows


@router.get("/cycles")
def list_cycles(
    vehicle_id: int | None = None,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    vehicles = {v.id: v for v in db.scalars(select(Vehicle))}
    stmt = select(RefuelCycle).order_by(RefuelCycle.vehicle_id.asc(), RefuelCycle.start_odometer.desc(), RefuelCycle.id.desc())
    if vehicle_id is not None:
        stmt = stmt.where(RefuelCycle.vehicle_id == vehicle_id)
    if budget_id is not None:
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if not vids:
            return []
        stmt = stmt.where(RefuelCycle.vehicle_id.in_(vids))
    return [
        {
            "id": c.id,
            "vehicle_id": c.vehicle_id,
            "vehicle_name": vehicles[c.vehicle_id].name if c.vehicle_id in vehicles else f"#{c.vehicle_id}",
            "start_odometer": c.start_odometer,
            "end_odometer": c.end_odometer,
            "total_km": c.total_km,
            "total_amount_eur": str(c.total_amount_eur),
            "total_liters": str(c.total_liters),
            "cost_per_km": str(c.cost_per_km) if c.cost_per_km is not None else None,
            "status": c.status.value,
            "anomaly_reason": c.anomaly_reason,
            "closed_at": c.closed_at,
        }
        for c in db.scalars(stmt)
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def api_create_refuel(
    payload: RefuelCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    payer_id = current_user.id
    if payload.payer_id is not None and payload.payer_id != current_user.id:
        if current_user.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo un amministratore può registrare un rifornimento a nome di un altro pagatore",
            )
        payer_id = payload.payer_id

    refuel = fuel_engine.create_refuel(
        db,
        vehicle_id=payload.vehicle_id,
        payer_id=payer_id,
        recorded_by=current_user,
        odometer=payload.odometer,
        amount_eur=payload.amount_eur,
        liters=payload.liters,
        refuel_type=payload.refuel_type,
        refuel_date=payload.refuel_date,
        receipt_photo_id=payload.receipt_photo_id,
        budget_id=payload.budget_id,
        notes=payload.notes,
    )
    resp = {"refuel": _serialize_refuel(db, refuel)}
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.post("/{refuel_id}/rectify")
def api_rectify_refuel(
    refuel_id: int,
    payload: RefuelRectifyIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    original, replacement = fuel_engine.rectify_refuel(
        db,
        refuel_id=refuel_id,
        admin_user=admin_user,
        reason=payload.reason,
        void_only=payload.void_only,
        new_payer_id=payload.new_payer_id,
        new_odometer=payload.new_odometer,
        new_amount_eur=payload.new_amount_eur,
        new_liters=payload.new_liters,
        new_refuel_type=payload.new_refuel_type,
        new_refuel_date=payload.new_refuel_date,
        new_notes=payload.new_notes,
    )
    return {
        "original": _serialize_refuel(db, original),
        "replacement": _serialize_refuel(db, replacement) if replacement else None,
    }


@router.delete("/{refuel_id}")
def api_delete_refuel(
    refuel_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    begin_immediate(db)
    refuel = db.get(Refuel, refuel_id)
    if not refuel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rifornimento non trovato")
    if current_user.role != UserRole.ADMIN and refuel.recorded_by_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato a eliminare questo rifornimento")

    vehicle_id = refuel.vehicle_id
    snapshot = {
        "vehicle_id": vehicle_id,
        "odometer": refuel.odometer,
        "amount_eur": str(refuel.amount_eur),
        "payer_id": refuel.payer_id,
    }

    accounting_engine.reverse_entries_for_refuel(
        db, refuel_id, actor_id=current_user.id, reason=f"Eliminazione rifornimento #{refuel_id}"
    )
    for e in db.scalars(select(AccountingEntry).where(AccountingEntry.refuel_id == refuel_id)):
        e.refuel_id = None
    for other in db.scalars(select(Refuel).where(Refuel.rectifies_refuel_id == refuel_id)):
        other.rectifies_refuel_id = None
    for c in db.scalars(select(RefuelCycle).where((RefuelCycle.start_refuel_id == refuel_id) | (RefuelCycle.end_refuel_id == refuel_id))):
        if c.start_refuel_id == refuel_id:
            c.start_refuel_id = None
        if c.end_refuel_id == refuel_id:
            c.end_refuel_id = None
    db.flush()

    db.delete(refuel)
    db.flush()

    fuel_engine.recalculate_vehicle_cycles(db, vehicle_id, actor_id=current_user.id)

    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is not None:
        trip_engine._recompute_vehicle_odometer(db, vehicle)

    log_audit(
        db,
        user_id=current_user.id,
        action="REFUEL_DELETED",
        entity_type="refuel",
        entity_id=refuel_id,
        before=snapshot,
    )
    db.commit()
    return {"id": refuel_id, "deleted": True}
