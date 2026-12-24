from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.database import begin_immediate, get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user, require_admin
from app.models.accounting import AccountingEntry
from app.models.enums import CycleStatus, RefuelStatus, UserRole
from app.models.refuel import Refuel, RefuelCycle
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.common import RefuelCreateIn, RefuelRectifyIn
from app.services import accounting_engine, budget_engine, fuel_engine, rental_engine, trip_engine
from app.services.audit_engine import log_audit
from app.utils.money import D, quantize_eur, quantize_price_liter, resolve_monetary_input

router = APIRouter(prefix="/api/refuels", tags=["refuels"])


def _serialize_refuel(
    db: Session,
    r: Refuel,
    *,
    prev_odometer: int | None = None,
    km_since_prev: int | None = None,
    entity_work_credit_eur: Decimal | None = None,
) -> dict:
    v = db.get(Vehicle, r.vehicle_id)
    payer = db.get(User, r.payer_id)
    recorder = db.get(User, r.recorded_by_id)
    orig_curr = r.original_currency or "EUR"
    orig_amt = quantize_eur(r.original_amount if r.original_amount is not None else r.amount_eur)
    orig_ppl = quantize_price_liter(orig_amt / D(r.liters))
    return {
        "id": r.id,
        "vehicle_id": r.vehicle_id,
        "vehicle_name": v.name if v else f"#{r.vehicle_id}",
        "vehicle_plate": v.plate if v else "-",
        "vehicle_is_active": v.is_active if v else True,
        "replaces_vehicle_id": v.replaces_vehicle_id if v else None,
        "payer_id": r.payer_id,
        "payer_name": payer.full_name if payer else f"#{r.payer_id}",
        "recorded_by_id": r.recorded_by_id,
        "recorded_by_name": recorder.full_name if recorder else "-",
        "refuel_date": r.refuel_date,
        "odometer": r.odometer,
        "prev_odometer": prev_odometer,
        "km_since_prev": km_since_prev,
        "amount_eur": str(r.amount_eur),
        "original_currency": orig_curr,
        "original_amount": str(orig_amt),
        "exchange_rate_zar_per_eur": (
            str(r.exchange_rate_zar_per_eur) if r.exchange_rate_zar_per_eur is not None else None
        ),
        "liters": str(r.liters),
        "price_per_liter": str(r.price_per_liter),
        "original_price_per_liter": str(orig_ppl),
        "refuel_type": r.refuel_type.value,
        "status": r.status.value,
        "rectifies_refuel_id": r.rectifies_refuel_id,
        "rectify_reason": r.rectify_reason,
        "receipt_photo_id": r.receipt_photo_id,
        "cycle_id": r.cycle_id,
        "budget_id": r.budget_id,
        "notes": r.notes,
        "entity_work_credit_eur": (
            str(quantize_eur(entity_work_credit_eur))
            if entity_work_credit_eur is not None
            else None
        ),
    }


@router.get("")
def list_refuels(
    vehicle_id: int | None = None,
    include_chain: bool = True,
    budget_id: int | None = None,
    include_voided: bool = False,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(Refuel).order_by(Refuel.refuel_date.desc(), Refuel.id.desc())
    rank: dict[int, int] = {}
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        rank = {vid: idx for idx, vid in enumerate(target_vids)}
        stmt = stmt.where(Refuel.vehicle_id.in_(target_vids))
    if budget_id is not None:
        owned_vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if owned_vids:
            stmt = stmt.where(
                or_(
                    Refuel.budget_id == budget_id,
                    (Refuel.budget_id.is_(None) & Refuel.vehicle_id.in_(owned_vids)),
                )
            )
        else:
            stmt = stmt.where(Refuel.budget_id == budget_id)
    filtered = [
        r for r in db.scalars(stmt)
        if include_voided or r.status == RefuelStatus.ACTIVE
    ]
    if vehicle_id is not None:
        filtered.sort(
            key=lambda r: (
                rank.get(r.vehicle_id, 0),
                r.odometer,
                r.refuel_date,
                r.id,
            ),
            reverse=True,
        )
    vids = sorted({r.vehicle_id for r in filtered})
    delta_map: dict[int, tuple[int | None, int | None]] = {}
    if vids:
        vehicles_map = {v.id: v for v in db.scalars(select(Vehicle).where(Vehicle.id.in_(vids)))}
        all_active = list(
            db.scalars(
                select(Refuel)
                .where(Refuel.vehicle_id.in_(vids), Refuel.status == RefuelStatus.ACTIVE)
                .order_by(Refuel.vehicle_id.asc(), Refuel.odometer.asc(), Refuel.refuel_date.asc(), Refuel.id.asc())
            )
        )
        prev_by_vid: dict[int, Refuel] = {}
        for ar in all_active:
            prev_r = prev_by_vid.get(ar.vehicle_id)
            if prev_r is None:
                v_obj = vehicles_map.get(ar.vehicle_id)
                if v_obj and v_obj.rental_start_odometer is not None and v_obj.rental_start_odometer < ar.odometer:
                    delta_map[ar.id] = (v_obj.rental_start_odometer, ar.odometer - v_obj.rental_start_odometer)
                else:
                    delta_map[ar.id] = (None, None)
            else:
                diff = ar.odometer - prev_r.odometer
                delta_map[ar.id] = (prev_r.odometer, diff if diff >= 0 else None)
            prev_by_vid[ar.vehicle_id] = ar

    entity_credits = fuel_engine.compute_refuels_entity_credits(db, filtered)
    rows = []
    for r in filtered:
        prev_odo, km_delta = delta_map.get(r.id, (None, None))
        rows.append(
            _serialize_refuel(
                db,
                r,
                prev_odometer=prev_odo,
                km_since_prev=km_delta,
                entity_work_credit_eur=entity_credits.get(r.id),
            )
        )
    return rows


@router.get("/cycles")
def list_cycles(
    vehicle_id: int | None = None,
    include_chain: bool = True,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    vehicles = {v.id: v for v in db.scalars(select(Vehicle))}
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    stmt = select(RefuelCycle).order_by(RefuelCycle.vehicle_id.asc(), RefuelCycle.start_odometer.desc(), RefuelCycle.id.desc())
    rank: dict[int, int] = {}
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        rank = {vid: idx for idx, vid in enumerate(target_vids)}
        stmt = stmt.where(RefuelCycle.vehicle_id.in_(target_vids))
    if budget_id is not None:
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if not vids:
            return []
        stmt = stmt.where(RefuelCycle.vehicle_id.in_(vids))
    cycles_list = list(db.scalars(stmt))
    if vehicle_id is not None:
        cycles_list.sort(
            key=lambda c: (rank.get(c.vehicle_id, 0), c.start_odometer, c.id),
            reverse=True,
        )
    result = []
    for c in cycles_list:
        v_obj = vehicles.get(c.vehicle_id)
        lit_dec = D(c.total_liters)
        km_per_liter: float | None = None
        liters_per_100km: float | None = None
        if c.status == CycleStatus.CONSOLIDATED and c.total_km and c.total_km > 0 and lit_dec > Decimal("0"):
            km_per_liter = round(float(Decimal(c.total_km) / lit_dec), 2)
            liters_per_100km = round(float((lit_dec / Decimal(c.total_km)) * Decimal("100")), 2)
        live_km_since_start: int | None = None
        if c.status == CycleStatus.OPEN and v_obj is not None:
            live_km_since_start = max(0, v_obj.current_odometer - c.start_odometer)
        result.append(
            {
                "id": c.id,
                "vehicle_id": c.vehicle_id,
                "vehicle_name": v_obj.name if v_obj else f"#{c.vehicle_id}",
                "vehicle_plate": v_obj.plate if v_obj else "-",
                "vehicle_is_active": v_obj.is_active if v_obj else True,
                "replaces_vehicle_id": v_obj.replaces_vehicle_id if v_obj else None,
                "start_odometer": c.start_odometer,
                "end_odometer": c.end_odometer,
                "total_km": c.total_km,
                "live_km_since_start": live_km_since_start,
                "total_amount_eur": str(c.total_amount_eur),
                "total_liters": str(c.total_liters),
                "cost_per_km": str(c.cost_per_km) if c.cost_per_km is not None else None,
                "km_per_liter": km_per_liter,
                "liters_per_100km": liters_per_100km,
                "status": c.status.value,
                "is_initial_cycle": bool(
                    c.start_refuel_id is None and c.end_refuel_id is not None and c.status == CycleStatus.CONSOLIDATED
                ),
                "anomaly_reason": c.anomaly_reason,
                "closed_at": c.closed_at,
                "breakdown": fuel_engine.compute_cycle_breakdown(db, c, users_map=users_map),
            }
        )
    return result


@router.post("/recalculate")
def api_recalculate_cycles(
    vehicle_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    if vehicle_id is not None:
        v = db.get(Vehicle, vehicle_id)
        if not v:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")
        begin_immediate(db)
        fuel_engine.recalculate_vehicle_cycles(db, vehicle_id, actor_id=current_user.id)
        db.commit()
        return {"recalculated_vehicles": 1}
    count = fuel_engine.recalculate_all_vehicles_with_refuels(db)
    return {"recalculated_vehicles": count}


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

    try:
        resolved_eur, orig_curr, orig_amt, used_rate = resolve_monetary_input(
            db,
            amount_eur=payload.amount_eur,
            amount=payload.amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    refuel = fuel_engine.create_refuel(
        db,
        vehicle_id=payload.vehicle_id,
        payer_id=payer_id,
        recorded_by=current_user,
        odometer=payload.odometer,
        amount_eur=resolved_eur,
        original_currency=orig_curr,
        original_amount=orig_amt,
        exchange_rate_zar_per_eur=used_rate,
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
    new_eur = None
    new_orig_curr = None
    new_orig_amt = None
    new_rate = None
    if not payload.void_only and (payload.new_amount is not None or payload.new_amount_eur is not None):
        try:
            new_eur, new_orig_curr, new_orig_amt, new_rate = resolve_monetary_input(
                db,
                amount_eur=payload.new_amount_eur,
                amount=payload.new_amount,
                currency=payload.new_currency or "EUR",
                exchange_rate_zar_per_eur=payload.new_exchange_rate_zar_per_eur,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    original, replacement = fuel_engine.rectify_refuel(
        db,
        refuel_id=refuel_id,
        admin_user=admin_user,
        reason=payload.reason,
        void_only=payload.void_only,
        new_payer_id=payload.new_payer_id,
        new_odometer=payload.new_odometer,
        new_amount_eur=new_eur,
        new_original_currency=new_orig_curr,
        new_original_amount=new_orig_amt,
        new_exchange_rate_zar_per_eur=new_rate,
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
