from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user, require_admin
from app.models.budget import Budget
from app.models.enums import AnomalyStatus, CycleStatus, RefuelStatus, TripStatus, VehicleStatus
from app.models.refuel import Refuel, RefuelCycle
from app.models.trip import OdometerAnomaly, Trip
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleDocument, VehicleEvent
from app.schemas.common import VehicleCreateIn, VehicleDocumentIn, VehicleReplaceIn, VehicleUpdateIn
from app.services import budget_engine, fuel_engine, rental_engine, trip_engine
from app.services.audit_engine import log_audit
from app.utils.money import ZERO, D, quantize_eur, quantize_liters, quantize_unit_cost
from app.utils.time import now_rome

router = APIRouter(prefix="/api/vehicles", tags=["vehicles"])


def _compute_vehicle_fuel_stats(db: Session, v: Vehicle, last_refuel: Refuel | None) -> dict:
    active_refuels = list(
        db.scalars(
            select(Refuel).where(Refuel.vehicle_id == v.id, Refuel.status == RefuelStatus.ACTIVE)
        )
    )
    total_fuel_eur = quantize_eur(sum((D(r.amount_eur) for r in active_refuels), ZERO))
    total_fuel_liters = quantize_liters(sum((D(r.liters) for r in active_refuels), Decimal("0")))

    consolidated = list(
        db.scalars(
            select(RefuelCycle).where(
                RefuelCycle.vehicle_id == v.id,
                RefuelCycle.status == CycleStatus.CONSOLIDATED,
            )
        )
    )
    cons_km = sum(int(c.total_km or 0) for c in consolidated)
    cons_lit = sum((D(c.total_liters) for c in consolidated), Decimal("0"))
    cons_eur = sum((D(c.total_amount_eur) for c in consolidated), ZERO)

    avg_km_per_liter = round(float(Decimal(cons_km) / cons_lit), 2) if cons_km > 0 and cons_lit > Decimal("0") else None
    avg_liters_per_100km = round(float((cons_lit / Decimal(cons_km)) * Decimal("100")), 2) if cons_km > 0 and cons_lit > Decimal("0") else None
    avg_cost_per_km = str(quantize_unit_cost(cons_eur / Decimal(cons_km))) if cons_km > 0 else None
    km_since_last_refuel = max(0, v.current_odometer - last_refuel.odometer) if last_refuel is not None else None

    return {
        "refuels_count": len(active_refuels),
        "cycles_count": len(consolidated),
        "total_fuel_eur": str(total_fuel_eur),
        "total_fuel_liters": str(total_fuel_liters),
        "avg_km_per_liter": avg_km_per_liter,
        "avg_liters_per_100km": avg_liters_per_100km,
        "avg_cost_per_km": avg_cost_per_km,
        "km_since_last_refuel": km_since_last_refuel,
    }


def _serialize_vehicle(db: Session, v: Vehicle) -> dict:
    active_trip = db.scalar(
        select(Trip).where(Trip.vehicle_id == v.id, Trip.status == TripStatus.ACTIVE)
    )
    active_driver_name = None
    if active_trip and active_trip.driver_id:
        drv = db.get(User, active_trip.driver_id)
        active_driver_name = drv.full_name if drv else None

    last_refuel = db.scalar(
        select(Refuel)
        .where(Refuel.vehicle_id == v.id, Refuel.status == RefuelStatus.ACTIVE)
        .order_by(Refuel.refuel_date.desc(), Refuel.id.desc())
        .limit(1)
    )
    last_trip = db.scalar(
        select(Trip)
        .where(Trip.vehicle_id == v.id, Trip.status != TripStatus.CANCELLED)
        .order_by(Trip.started_at.desc(), Trip.id.desc())
        .limit(1)
    )

    budget = db.get(Budget, v.budget_id) if v.budget_id else None
    has_open_cycle, open_cycle_km = rental_engine.has_open_fuel_cycle_info(db, v)

    return {
        "id": v.id,
        "name": v.name,
        "make": v.make,
        "model": v.model,
        "plate": v.plate,
        "current_odometer": v.current_odometer,
        "status": v.status.value,
        "insurance_expiry": v.insurance_expiry,
        "inspection_expiry": v.inspection_expiry,
        "rental_start_date": v.rental_start_date,
        "rental_end_date": v.rental_end_date,
        "rental_daily_km_limit": v.rental_daily_km_limit,
        "rental_start_odometer": v.rental_start_odometer,
        "replaces_vehicle_id": v.replaces_vehicle_id,
        "rental_rollover_km_override": v.rental_rollover_km_override,
        "rental_km": rental_engine.compute_rental_km_status(db, v),
        "has_open_fuel_cycle": has_open_cycle,
        "open_cycle_km": open_cycle_km,
        "fuel_stats": _compute_vehicle_fuel_stats(db, v, last_refuel),
        "budget_id": v.budget_id,
        "budget_name": budget.name if budget else None,
        "notes": v.notes,
        "is_active": v.is_active,
        "active_trip": (
            {
                "id": active_trip.id,
                "driver_id": active_trip.driver_id,
                "driver_name": active_driver_name,
                "started_at": active_trip.started_at,
                "start_odometer": active_trip.start_odometer,
            }
            if active_trip
            else None
        ),
        "last_refuel": (
            {
                "id": last_refuel.id,
                "refuel_date": last_refuel.refuel_date,
                "odometer": last_refuel.odometer,
                "amount_eur": str(last_refuel.amount_eur),
                "original_currency": last_refuel.original_currency or "EUR",
                "original_amount": str(
                    quantize_eur(
                        last_refuel.original_amount
                        if last_refuel.original_amount is not None
                        else last_refuel.amount_eur
                    )
                ),
                "liters": str(last_refuel.liters),
                "refuel_type": last_refuel.refuel_type.value,
            }
            if last_refuel
            else None
        ),
        "last_trip": (
            {
                "id": last_trip.id,
                "started_at": last_trip.started_at,
                "ended_at": last_trip.ended_at,
                "status": last_trip.status.value,
            }
            if last_trip
            else None
        ),
    }


@router.get("")
def list_vehicles(
    include_inactive: bool = False,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(Vehicle).order_by(Vehicle.id.asc())
    if not include_inactive:
        stmt = stmt.where(Vehicle.is_active.is_(True))
    if budget_id is not None:
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if not vids:
            return []
        stmt = stmt.where(Vehicle.id.in_(vids))
    return [_serialize_vehicle(db, v) for v in db.scalars(stmt)]


@router.get("/anomalies")
def list_odometer_anomalies(
    only_open: bool = False,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(OdometerAnomaly).order_by(OdometerAnomaly.created_at.desc())
    if only_open:
        stmt = stmt.where(OdometerAnomaly.status == AnomalyStatus.OPEN)
    if budget_id is not None:
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if not vids:
            return []
        stmt = stmt.where(OdometerAnomaly.vehicle_id.in_(vids))
    rows = []
    for a in db.scalars(stmt):
        v = db.get(Vehicle, a.vehicle_id)
        reporter = db.get(User, a.reported_by_id)
        rows.append(
            {
                "id": a.id,
                "vehicle_id": a.vehicle_id,
                "vehicle_name": v.name if v else f"#{a.vehicle_id}",
                "reported_by_id": a.reported_by_id,
                "reported_by_name": reporter.full_name if reporter else "-",
                "expected_odometer": a.expected_odometer,
                "actual_odometer": a.actual_odometer,
                "gap_km": a.gap_km,
                "placeholder_trip_id": a.placeholder_trip_id,
                "placeholder_segment_id": a.placeholder_segment_id,
                "status": a.status.value,
                "resolution_notes": a.resolution_notes,
                "resolved_at": a.resolved_at,
                "created_at": a.created_at,
            }
        )
    return rows


@router.get("/{vehicle_id}")
def get_vehicle_detail(
    vehicle_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict:
    v = db.get(Vehicle, vehicle_id)
    if not v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")
    data = _serialize_vehicle(db, v)
    docs = list(
        db.scalars(select(VehicleDocument).where(VehicleDocument.vehicle_id == v.id).order_by(VehicleDocument.created_at.desc()))
    )
    events = list(
        db.scalars(select(VehicleEvent).where(VehicleEvent.vehicle_id == v.id).order_by(VehicleEvent.created_at.desc()).limit(30))
    )
    data["documents"] = [
        {
            "id": d.id,
            "title": d.title,
            "doc_type": d.doc_type,
            "expiry_date": d.expiry_date,
            "media_file_id": d.media_file_id,
            "notes": d.notes,
            "created_at": d.created_at,
        }
        for d in docs
    ]
    data["events"] = [
        {
            "id": e.id,
            "event_type": e.event_type,
            "description": e.description,
            "odometer": e.odometer,
            "user_id": e.user_id,
            "created_at": e.created_at,
        }
        for e in events
    ]
    return data


@router.post("", status_code=status.HTTP_201_CREATED)
def create_vehicle(
    payload: VehicleCreateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    plate = payload.plate.strip().upper()
    if db.scalar(select(Vehicle).where(Vehicle.plate == plate)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Targa già registrata")

    if payload.budget_id is not None:
        budget_engine.validate_active_budget(db, payload.budget_id)
    if payload.replaces_vehicle_id is not None:
        rental_engine.validate_replacement_link(db, None, payload.replaces_vehicle_id)

    v = Vehicle(
        name=payload.name.strip(),
        make=payload.make.strip(),
        model=payload.model.strip(),
        plate=plate,
        current_odometer=payload.current_odometer,
        status=payload.status,
        insurance_expiry=payload.insurance_expiry,
        inspection_expiry=payload.inspection_expiry,
        rental_start_date=payload.rental_start_date,
        rental_end_date=payload.rental_end_date,
        rental_daily_km_limit=payload.rental_daily_km_limit,
        rental_start_odometer=payload.rental_start_odometer,
        replaces_vehicle_id=payload.replaces_vehicle_id,
        rental_rollover_km_override=payload.rental_rollover_km_override,
        budget_id=payload.budget_id,
        notes=payload.notes,
    )
    db.add(v)
    db.flush()
    if payload.replaces_vehicle_id is not None:
        trip_engine.renumber_vehicle_trips(db, v.id)
    db.add(
        VehicleEvent(
            vehicle_id=v.id,
            event_type="VEHICLE_CREATED",
            description=f"Veicolo {v.name} ({v.plate}) aggiunto alla flotta",
            odometer=v.current_odometer,
            user_id=admin.id,
        )
    )
    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_CREATED",
        entity_type="vehicle",
        entity_id=v.id,
        after={"name": v.name, "plate": v.plate, "odometer": v.current_odometer},
    )
    db.commit()
    db.refresh(v)
    return _serialize_vehicle(db, v)


@router.post("/{vehicle_id}/replace")
def replace_vehicle_mid_rent(
    vehicle_id: int,
    payload: VehicleReplaceIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    old_v, new_v, rollover_km = rental_engine.replace_vehicle(
        db,
        old_vehicle_id=vehicle_id,
        payload=payload,
        admin=admin,
    )
    return {
        "old_vehicle": _serialize_vehicle(db, old_v),
        "new_vehicle": _serialize_vehicle(db, new_v),
        "rollover_km": rollover_km,
    }


@router.patch("/{vehicle_id}")
def update_vehicle(
    vehicle_id: int,
    payload: VehicleUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    v = db.get(Vehicle, vehicle_id)
    if not v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    before = {
        "name": v.name,
        "plate": v.plate,
        "current_odometer": v.current_odometer,
        "status": v.status.value,
        "budget_id": v.budget_id,
    }
    if payload.plate is not None:
        new_plate = payload.plate.strip().upper()
        other = db.scalar(select(Vehicle).where(Vehicle.plate == new_plate, Vehicle.id != vehicle_id))
        if other:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Targa già assegnata a un altro veicolo")
        v.plate = new_plate
    if payload.name is not None:
        v.name = payload.name.strip()
    if payload.make is not None:
        v.make = payload.make.strip()
    if payload.model is not None:
        v.model = payload.model.strip()
    if payload.current_odometer is not None:
        v.current_odometer = payload.current_odometer
    if payload.status is not None:
        v.status = payload.status
    if payload.insurance_expiry is not None:
        v.insurance_expiry = payload.insurance_expiry
    if payload.inspection_expiry is not None:
        v.inspection_expiry = payload.inspection_expiry
    if "rental_start_date" in payload.model_fields_set:
        v.rental_start_date = payload.rental_start_date
    if "rental_end_date" in payload.model_fields_set:
        v.rental_end_date = payload.rental_end_date
    if "rental_daily_km_limit" in payload.model_fields_set:
        v.rental_daily_km_limit = payload.rental_daily_km_limit
    old_rental_start_odo = v.rental_start_odometer
    if "rental_start_odometer" in payload.model_fields_set:
        v.rental_start_odometer = payload.rental_start_odometer
    old_replaces_id = v.replaces_vehicle_id
    replaces_changed = False
    if "replaces_vehicle_id" in payload.model_fields_set:
        rental_engine.validate_replacement_link(db, v.id, payload.replaces_vehicle_id)
        replaces_changed = v.replaces_vehicle_id != payload.replaces_vehicle_id
        v.replaces_vehicle_id = payload.replaces_vehicle_id
    if "rental_rollover_km_override" in payload.model_fields_set:
        v.rental_rollover_km_override = payload.rental_rollover_km_override
    if "budget_id" in payload.model_fields_set:
        if payload.budget_id is not None:
            target_budget = budget_engine.validate_active_budget(db, payload.budget_id)
        else:
            target_budget = None
        v.budget_id = payload.budget_id
        other_stmt = select(Budget).where(Budget.vehicle_id == v.id)
        if payload.budget_id is not None:
            other_stmt = other_stmt.where(Budget.id != payload.budget_id)
        for other_b in db.scalars(other_stmt):
            replacement = db.scalar(
                select(Vehicle.id)
                .where(Vehicle.budget_id == other_b.id, Vehicle.id != v.id)
                .order_by(Vehicle.id.asc())
                .limit(1)
            )
            other_b.vehicle_id = replacement
        if target_budget is not None and target_budget.vehicle_id is None:
            target_budget.vehicle_id = v.id
    if payload.notes is not None:
        v.notes = payload.notes
    if payload.is_active is not None:
        v.is_active = payload.is_active

    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_UPDATED",
        entity_type="vehicle",
        entity_id=v.id,
        before=before,
        after={
            "name": v.name,
            "plate": v.plate,
            "current_odometer": v.current_odometer,
            "status": v.status.value,
            "rental_start_date": v.rental_start_date.isoformat() if v.rental_start_date else None,
            "rental_end_date": v.rental_end_date.isoformat() if v.rental_end_date else None,
            "rental_daily_km_limit": v.rental_daily_km_limit,
            "rental_start_odometer": v.rental_start_odometer,
            "replaces_vehicle_id": v.replaces_vehicle_id,
            "rental_rollover_km_override": v.rental_rollover_km_override,
            "budget_id": v.budget_id,
        },
    )
    if "rental_start_odometer" in payload.model_fields_set and v.rental_start_odometer != old_rental_start_odo:
        db.flush()
        fuel_engine.recalculate_vehicle_cycles(db, v.id, actor_id=admin.id)
    if replaces_changed:
        db.flush()
        trip_engine.renumber_vehicle_trips(db, v.id)
        if old_replaces_id is not None:
            trip_engine.renumber_vehicle_trips(db, old_replaces_id)

    db.commit()
    db.refresh(v)
    return _serialize_vehicle(db, v)


@router.post("/{vehicle_id}/replace")
def replace_vehicle_mid_rent(
    vehicle_id: int,
    payload: VehicleReplaceIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    old_v, new_v, rollover_km = rental_engine.replace_vehicle(
        db,
        old_vehicle_id=vehicle_id,
        payload=payload,
        admin=admin,
    )
    return {
        "old_vehicle": _serialize_vehicle(db, old_v),
        "new_vehicle": _serialize_vehicle(db, new_v),
        "rollover_km": rollover_km,
    }


@router.post("/{vehicle_id}/documents", status_code=status.HTTP_201_CREATED)
def add_vehicle_document(
    vehicle_id: int,
    payload: VehicleDocumentIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    v = db.get(Vehicle, vehicle_id)
    if not v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    doc = VehicleDocument(
        vehicle_id=vehicle_id,
        title=payload.title.strip(),
        doc_type=payload.doc_type.strip().upper(),
        expiry_date=payload.expiry_date,
        media_file_id=payload.media_file_id,
        notes=payload.notes,
        uploaded_by_id=admin.id,
    )
    db.add(doc)
    db.flush()
    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_DOCUMENT_ADDED",
        entity_type="vehicle_document",
        entity_id=doc.id,
        after={"vehicle_id": vehicle_id, "title": doc.title, "doc_type": doc.doc_type},
    )
    db.commit()
    db.refresh(doc)
    return {
        "id": doc.id,
        "vehicle_id": doc.vehicle_id,
        "title": doc.title,
        "doc_type": doc.doc_type,
        "expiry_date": doc.expiry_date,
        "media_file_id": doc.media_file_id,
        "notes": doc.notes,
        "created_at": doc.created_at,
    }


@router.delete("/{vehicle_id}")
def delete_or_archive_vehicle(
    vehicle_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    v = db.get(Vehicle, vehicle_id)
    if not v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    active_trip = db.scalar(
        select(Trip).where(Trip.vehicle_id == vehicle_id, Trip.status == TripStatus.ACTIVE)
    )
    if active_trip is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossibile rimuovere un veicolo con un viaggio attivo in corso",
        )

    trips_count = db.scalar(select(func.count(Trip.id)).where(Trip.vehicle_id == vehicle_id)) or 0
    refuels_count = db.scalar(select(func.count(Refuel.id)).where(Refuel.vehicle_id == vehicle_id)) or 0

    if trips_count == 0 and refuels_count == 0:
        snapshot = {"name": v.name, "plate": v.plate}
        db.delete(v)
        log_audit(
            db,
            user_id=admin.id,
            action="VEHICLE_DELETED",
            entity_type="vehicle",
            entity_id=vehicle_id,
            before=snapshot,
        )
        db.commit()
        return {"id": vehicle_id, "mode": "deleted"}

    v.is_active = False
    v.status = VehicleStatus.UNAVAILABLE
    db.add(
        VehicleEvent(
            vehicle_id=v.id,
            event_type="VEHICLE_ARCHIVED",
            description=f"Veicolo {v.name} ({v.plate}) rimosso dalla flotta attiva (storico conservato)",
            odometer=v.current_odometer,
            user_id=admin.id,
        )
    )
    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_ARCHIVED",
        entity_type="vehicle",
        entity_id=vehicle_id,
        after={"is_active": False, "status": v.status.value},
    )
    db.commit()
    return {"id": vehicle_id, "mode": "archived"}


@router.post("/{vehicle_id}/restore")
def restore_vehicle(
    vehicle_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    v = db.get(Vehicle, vehicle_id)
    if not v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")
    v.is_active = True
    v.status = VehicleStatus.AVAILABLE
    db.add(
        VehicleEvent(
            vehicle_id=v.id,
            event_type="VEHICLE_RESTORED",
            description=f"Veicolo {v.name} ({v.plate}) ripristinato nella flotta attiva",
            odometer=v.current_odometer,
            user_id=admin.id,
        )
    )
    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_RESTORED",
        entity_type="vehicle",
        entity_id=v.id,
        after={"is_active": True, "status": v.status.value},
    )
    db.commit()
    db.refresh(v)
    return _serialize_vehicle(db, v)


@router.post("/{vehicle_id}/replace")
def replace_vehicle_mid_rent(
    vehicle_id: int,
    payload: VehicleReplaceIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    old_v, new_v, rollover_km = rental_engine.replace_vehicle(
        db,
        old_vehicle_id=vehicle_id,
        payload=payload,
        admin=admin,
    )
    return {
        "old_vehicle": _serialize_vehicle(db, old_v),
        "new_vehicle": _serialize_vehicle(db, new_v),
        "rollover_km": rollover_km,
    }
