from datetime import date, datetime
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user, require_admin
from app.models.budget import Budget, BudgetMember
from app.models.enums import SegmentStatus, TripStatus, TripType, UserRole
from app.models.trip import Trip, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.common import (
    AnomalyReconstructIn,
    TripCancelIn,
    TripDriverUpdateIn,
    TripEndIn,
    TripForceCloseIn,
    TripRetroactiveIn,
    TripStartIn,
    TripStopIn,
    TripUpdateIn,
)
from app.services import budget_engine, convoy_engine, rental_engine, trip_engine
from app.utils.time import to_rome

router = APIRouter(prefix="/api/trips", tags=["trips"])


def serialize_trip(db: Session, trip: Trip) -> dict:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    vehicle = db.get(Vehicle, trip.vehicle_id)
    segs = list(
        db.scalars(
            select(TripSegment).where(TripSegment.trip_id == trip.id).order_by(TripSegment.segment_index.asc())
        )
    )
    convoy_ids = [s.convoy_id for s in segs if s.convoy_id is not None]
    convoy_map = convoy_engine.get_convoy_summary_map(db, convoy_ids, users_map=users_map) if convoy_ids else {}
    seg_dicts = []
    for s in segs:
        pax_ids = list(
            db.scalars(select(TripPassenger.user_id).where(TripPassenger.segment_id == s.id))
        )
        cinfo = convoy_map.get(s.convoy_id) if s.convoy_id is not None else None
        seg_dicts.append(
            {
                "id": s.id,
                "segment_index": s.segment_index,
                "driver_id": s.driver_id,
                "driver_name": users_map.get(s.driver_id, "Non attribuito") if s.driver_id else "Non attribuito",
                "trip_type": s.trip_type.value,
                "origin": s.origin,
                "destination": s.destination,
                "start_odometer": s.start_odometer,
                "end_odometer": s.end_odometer,
                "distance_km": s.distance_km,
                "started_at": s.started_at,
                "ended_at": s.ended_at,
                "start_photo_id": s.start_photo_id,
                "end_photo_id": s.end_photo_id,
                "status": s.status.value,
                "is_unattributed_gap": s.is_unattributed_gap,
                "cost_status": s.cost_status.value,
                "unit_cost_per_km": str(s.unit_cost_per_km) if s.unit_cost_per_km is not None else None,
                "total_cost": str(s.total_cost) if s.total_cost is not None else None,
                "estimated_unit_cost": str(s.estimated_unit_cost) if s.estimated_unit_cost is not None else None,
                "estimated_cost": str(s.estimated_cost) if s.estimated_cost is not None else None,
                "passenger_ids": pax_ids,
                "passenger_names": [users_map.get(pid, f"#{pid}") for pid in pax_ids],
                "budget_id": s.budget_id,
                "convoy_id": s.convoy_id,
                "convoy_name": cinfo["name"] if cinfo else None,
                "convoy_participants_count": cinfo["participants_count"] if cinfo else None,
                "convoy_vehicles_count": cinfo["vehicles_count"] if cinfo else None,
                "convoy_total_cost": cinfo["total_cost_eur"] if cinfo else None,
                "convoy_estimated_total_cost": cinfo["estimated_total_cost_eur"] if cinfo else None,
                "convoy_participant_names": cinfo["participant_names"] if cinfo else [],
                "notes": s.notes,
            }
        )

    driver_ids: list[int] = []
    for s in segs:
        if s.status != SegmentStatus.CANCELLED and s.driver_id is not None and s.driver_id not in driver_ids:
            driver_ids.append(s.driver_id)
    if not driver_ids and trip.driver_id is not None:
        driver_ids.append(trip.driver_id)
    driver_names = [users_map.get(did, "Non attribuito") for did in driver_ids]

    total_km = (
        (trip.end_odometer - trip.start_odometer)
        if trip.end_odometer is not None
        else None
    )
    return {
        "id": trip.id,
        "trip_number": trip.trip_number,
        "vehicle_id": trip.vehicle_id,
        "vehicle_name": vehicle.name if vehicle else f"#{trip.vehicle_id}",
        "vehicle_plate": vehicle.plate if vehicle else "-",
        "vehicle_is_active": vehicle.is_active if vehicle else True,
        "replaces_vehicle_id": vehicle.replaces_vehicle_id if vehicle else None,
        "driver_id": trip.driver_id,
        "driver_name": users_map.get(trip.driver_id, "Non attribuito") if trip.driver_id else "Non attribuito",
        "driver_ids": driver_ids,
        "driver_names": driver_names,
        "has_multiple_drivers": len(driver_ids) > 1,
        "status": trip.status.value,
        "is_placeholder": trip.is_placeholder,
        "started_at": trip.started_at,
        "ended_at": trip.ended_at,
        "start_odometer": trip.start_odometer,
        "end_odometer": trip.end_odometer,
        "total_km": total_km,
        "start_photo_id": trip.start_photo_id,
        "end_photo_id": trip.end_photo_id,
        "notes": trip.notes,
        "cancel_reason": trip.cancel_reason,
        "force_close_reason": trip.force_close_reason,
        "segments": seg_dicts,
    }


@router.get("")
def list_trips(
    vehicle_id: int | None = None,
    include_chain: bool = True,
    driver_id: int | None = None,
    trip_status: TripStatus | None = None,
    trip_type: TripType | None = None,
    budget_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    selected_budget: Budget | None = None
    budget_member_ids: set[int] = set()
    budget_vehicle_ids: set[int] = set()
    if budget_id is not None:
        selected_budget = db.get(Budget, budget_id)
        if not selected_budget:
            return []
        budget_member_ids = set(
            db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget_id))
        )
        budget_vehicle_ids = budget_engine.get_budget_vehicle_ids(db, budget_id)

    target_vids: list[int] = []
    rank: dict[int, int] = {}
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        rank = {vid: idx for idx, vid in enumerate(target_vids)}
        stmt = select(Trip).where(Trip.vehicle_id.in_(target_vids)).order_by(
            Trip.start_odometer.desc(),
            func.coalesce(Trip.end_odometer, Trip.start_odometer).desc(),
            Trip.id.desc(),
        )
    else:
        stmt = select(Trip).order_by(Trip.started_at.desc(), Trip.id.desc())

    if driver_id is not None:
        seg_trip_ids = select(TripSegment.trip_id).where(
            TripSegment.driver_id == driver_id,
            TripSegment.status != SegmentStatus.CANCELLED,
        )
        stmt = stmt.where(or_(Trip.driver_id == driver_id, Trip.id.in_(seg_trip_ids)))
    if trip_status is not None:
        stmt = stmt.where(Trip.status == trip_status)

    out_limit = max(1, min(limit, 500))
    need_full_scan = selected_budget is not None or len(target_vids) > 1 or date_from is not None or date_to is not None or trip_type is not None
    scan_limit = max(out_limit, 500) if need_full_scan else out_limit

    matched_trips: list[Trip] = []
    for t in db.scalars(stmt.limit(scan_limit)):
        t_dt = to_rome(t.started_at)
        if date_from and t_dt and t_dt < to_rome(date_from):
            continue
        if date_to and t_dt and t_dt > to_rome(date_to):
            continue
        if selected_budget is not None and not budget_engine.trip_matches_budget(
            selected_budget, list(t.segments), budget_member_ids, budget_vehicle_ids
        ):
            continue
        if trip_type is not None and not any(s.trip_type == trip_type for s in t.segments):
            continue
        matched_trips.append(t)

    if vehicle_id is not None:
        matched_trips.sort(
            key=lambda t: (
                rank.get(t.vehicle_id, 0),
                t.start_odometer,
                t.end_odometer if t.end_odometer is not None else t.start_odometer,
                t.id,
            ),
            reverse=True,
        )
    else:
        vid_set = {t.vehicle_id for t in matched_trips}
        depth_by_vid = {
            vid: len(rental_engine.get_vehicle_predecessor_chain_ids(db, vid))
            for vid in vid_set
        }
        matched_trips.sort(
            key=lambda t: (
                (to_rome(t.started_at).date() if to_rome(t.started_at) else date.min),
                depth_by_vid.get(t.vehicle_id, 1),
                t.start_odometer,
                t.end_odometer if t.end_odometer is not None else t.start_odometer,
                t.id,
            ),
            reverse=True,
        )

    return [serialize_trip(db, t) for t in matched_trips[:out_limit]]


@router.get("/active")
def list_active_trips(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    trips = db.scalars(select(Trip).where(Trip.status == TripStatus.ACTIVE).order_by(Trip.started_at.asc()))
    return [serialize_trip(db, t) for t in trips]


@router.get("/{trip_id}")
def get_trip_detail(
    trip_id: int,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict:
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    return serialize_trip(db, trip)


@router.post("/start", status_code=status.HTTP_201_CREATED)
def api_start_trip(
    payload: TripStartIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    driver = current_user
    if payload.driver_id is not None and payload.driver_id != current_user.id:
        target_driver = db.get(User, payload.driver_id)
        if not target_driver or not target_driver.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Guidatore selezionato non valido o disattivato",
            )
        driver = target_driver

    trip, anomaly = trip_engine.start_trip(
        db,
        vehicle_id=payload.vehicle_id,
        driver=driver,
        actor=current_user,
        start_odometer=payload.start_odometer,
        trip_type=payload.trip_type,
        destination=payload.destination,
        origin=payload.origin,
        passenger_ids=payload.passenger_ids,
        start_photo_id=payload.start_photo_id,
        budget_id=payload.budget_id,
        notes=payload.notes,
        convoy_id=payload.convoy_id,
        create_convoy=payload.create_convoy,
        convoy_name=payload.convoy_name,
    )
    resp = {
        "trip": serialize_trip(db, trip),
        "anomaly": (
            {
                "id": anomaly.id,
                "expected_odometer": anomaly.expected_odometer,
                "actual_odometer": anomaly.actual_odometer,
                "gap_km": anomaly.gap_km,
            }
            if anomaly
            else None
        ),
    }
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.post("/retroactive", status_code=status.HTTP_201_CREATED)
def api_create_retroactive_trip(
    payload: TripRetroactiveIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    driver = current_user
    if payload.driver_id is not None and payload.driver_id != current_user.id:
        target_driver = db.get(User, payload.driver_id)
        if not target_driver:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Guidatore non trovato")
        if not target_driver.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Guidatore selezionato disattivato",
            )
        driver = target_driver

    trip, anomaly = trip_engine.create_retroactive_trip(
        db,
        vehicle_id=payload.vehicle_id,
        driver=driver,
        actor=current_user,
        segments_data=[s.model_dump() for s in payload.segments],
        started_at=payload.started_at,
        ended_at=payload.ended_at,
        start_photo_id=payload.start_photo_id,
        end_photo_id=payload.end_photo_id,
        notes=payload.notes,
    )
    resp = {
        "trip": serialize_trip(db, trip),
        "anomaly": (
            {
                "id": anomaly.id,
                "expected_odometer": anomaly.expected_odometer,
                "actual_odometer": anomaly.actual_odometer,
                "gap_km": anomaly.gap_km,
            }
            if anomaly
            else None
        ),
    }
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.post("/{trip_id}/stop")
def api_add_stop(
    trip_id: int,
    payload: TripStopIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    trip, closed_seg, new_seg = trip_engine.add_intermediate_stop(
        db,
        trip_id=trip_id,
        actor=current_user,
        current_odometer=payload.current_odometer,
        next_destination=payload.next_destination,
        next_trip_type=payload.next_trip_type,
        next_driver_id=payload.next_driver_id,
        next_passenger_ids=payload.next_passenger_ids,
        photo_id=payload.photo_id,
        budget_id=payload.budget_id,
        notes=payload.notes,
        convoy_id=payload.convoy_id,
    )
    resp = {
        "trip": serialize_trip(db, trip),
        "closed_segment_id": closed_seg.id,
        "new_segment_id": new_seg.id,
    }
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_200_OK, encoded
    )
    return encoded


@router.post("/{trip_id}/end")
def api_end_trip(
    trip_id: int,
    payload: TripEndIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    trip = trip_engine.end_trip(
        db,
        trip_id=trip_id,
        actor=current_user,
        end_odometer=payload.end_odometer,
        end_photo_id=payload.end_photo_id,
        notes=payload.notes,
        issue_category=payload.issue_category,
        issue_description=payload.issue_description,
        issue_priority=payload.issue_priority,
    )
    resp = {"trip": serialize_trip(db, trip)}
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_200_OK, encoded
    )
    return encoded


@router.post("/{trip_id}/cancel")
def api_cancel_trip(
    trip_id: int,
    payload: TripCancelIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    trip = trip_engine.cancel_trip(
        db,
        trip_id=trip_id,
        actor=current_user,
        reason=payload.reason,
    )
    return {"trip": serialize_trip(db, trip)}


@router.post("/{trip_id}/force-close")
def api_force_close_trip(
    trip_id: int,
    payload: TripForceCloseIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    trip = trip_engine.force_close_trip(
        db,
        trip_id=trip_id,
        admin_user=admin_user,
        end_odometer=payload.end_odometer,
        reason=payload.reason,
    )
    return {"trip": serialize_trip(db, trip)}


@router.post("/anomalies/{anomaly_id}/reconstruct")
def api_reconstruct_anomaly(
    anomaly_id: int,
    payload: AnomalyReconstructIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    anomaly = trip_engine.reconstruct_odometer_anomaly(
        db,
        anomaly_id=anomaly_id,
        admin_user=admin_user,
        driver_id=payload.driver_id,
        trip_type=payload.trip_type,
        destination=payload.destination,
        passenger_ids=payload.passenger_ids,
        resolution_notes=payload.resolution_notes,
        dismiss=payload.dismiss,
    )
    return {
        "id": anomaly.id,
        "status": anomaly.status.value,
        "resolution_notes": anomaly.resolution_notes,
    }


@router.patch("/{trip_id}/driver")
def api_change_trip_driver(
    trip_id: int,
    payload: TripDriverUpdateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    trip = trip_engine.change_trip_driver(
        db,
        trip_id=trip_id,
        actor=current_user,
        driver_id=payload.driver_id,
    )
    return {"trip": serialize_trip(db, trip)}


@router.patch("/{trip_id}/segments/{segment_id}/driver")
def api_change_segment_driver(
    trip_id: int,
    segment_id: int,
    payload: TripDriverUpdateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    trip = trip_engine.change_segment_driver(
        db,
        trip_id=trip_id,
        segment_id=segment_id,
        actor=current_user,
        driver_id=payload.driver_id,
    )
    return {"trip": serialize_trip(db, trip)}


@router.patch("/{trip_id}")
def api_update_trip(
    trip_id: int,
    payload: TripUpdateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    trip = trip_engine.update_trip(
        db,
        trip_id=trip_id,
        actor=current_user,
        driver_id=payload.driver_id,
        started_at=payload.started_at,
        ended_at=payload.ended_at,
        notes=payload.notes,
        start_photo_id=payload.start_photo_id,
        end_photo_id=payload.end_photo_id,
        clear_start_photo=payload.clear_start_photo,
        clear_end_photo=payload.clear_end_photo,
        segments_data=[s.model_dump() for s in payload.segments] if payload.segments is not None else None,
    )
    return {"trip": serialize_trip(db, trip)}


@router.delete("/{trip_id}")
def api_delete_trip(
    trip_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return trip_engine.delete_trip(db, trip_id=trip_id, actor=current_user)
