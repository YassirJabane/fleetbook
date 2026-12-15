from fastapi import APIRouter, Depends, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user
from app.models.budget import Budget, BudgetMember
from app.models.trip import Convoy, TripSegment
from app.models.user import User
from app.routers.trips import serialize_trip
from app.schemas.common import ConvoyLinkIn, ConvoyStartIn
from app.services import budget_engine, convoy_engine

router = APIRouter(prefix="/api/convoys", tags=["convoys"])


@router.get("")
def list_convoys(
    only_active: bool = False,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    convoys = list(db.scalars(select(Convoy).order_by(Convoy.created_at.desc(), Convoy.id.desc())))
    if not convoys:
        return []
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    summary_map = convoy_engine.get_convoy_summary_map(db, [c.id for c in convoys], users_map=users_map)
    items = [summary_map[c.id] for c in convoys if c.id in summary_map]

    if only_active:
        items = [it for it in items if it["is_active"]]

    if budget_id is not None:
        selected_budget = db.get(Budget, budget_id)
        if not selected_budget:
            return []
        mids = set(db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget_id)))
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        filtered: list[dict] = []
        for it in items:
            seg_ids = [s["segment_id"] for s in it["segments"]]
            if not seg_ids:
                continue
            segs = list(db.scalars(select(TripSegment).where(TripSegment.id.in_(seg_ids))))
            if budget_engine.trip_matches_budget(selected_budget, segs, mids, vids):
                filtered.append(it)
        items = filtered

    return items


@router.post("/start", status_code=status.HTTP_201_CREATED)
def api_start_convoy(
    payload: ConvoyStartIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    convoy, trips, anomalies = convoy_engine.start_convoy_trips(db, actor=current_user, payload=payload)
    summary_map = convoy_engine.get_convoy_summary_map(db, [convoy.id])
    resp = {
        "convoy": summary_map.get(convoy.id, {"id": convoy.id, "name": convoy.name}),
        "trips": [serialize_trip(db, t) for t in trips],
        "anomalies": [
            {
                "id": a.id,
                "vehicle_id": a.vehicle_id,
                "expected_odometer": a.expected_odometer,
                "actual_odometer": a.actual_odometer,
                "gap_km": a.gap_km,
            }
            for a in anomalies
        ],
    }
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.post("/link")
def api_link_segments_to_convoy(
    payload: ConvoyLinkIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    convoy = convoy_engine.link_segments_to_convoy(db, actor=current_user, payload=payload)
    summary_map = convoy_engine.get_convoy_summary_map(db, [convoy.id])
    return {"convoy": summary_map.get(convoy.id, {"id": convoy.id, "name": convoy.name})}


@router.delete("/{convoy_id}/segments/{segment_id}")
def api_unlink_convoy_segment(
    convoy_id: int,
    segment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return convoy_engine.unlink_segment_from_convoy(
        db, convoy_id=convoy_id, segment_id=segment_id, actor=current_user
    )


@router.delete("/{convoy_id}")
def api_dissolve_convoy(
    convoy_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return convoy_engine.dissolve_convoy(db, convoy_id=convoy_id, actor=current_user)
