from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user, require_admin
from app.models.accounting import AccountingEntry
from app.models.enums import SegmentStatus, UserRole
from app.models.trip import Trip, TripSegment
from app.models.user import User
from app.schemas.common import UserCreateIn, UserOut, UserUpdateIn
from app.services import accounting_engine, budget_engine
from app.services.audit_engine import log_audit

router = APIRouter(prefix="/api/users", tags=["users"])


def serialize_user(db: Session, user: User, group_info: dict | None = None) -> dict:
    info = group_info if group_info is not None else budget_engine.get_user_group_info(db, user.id)
    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role,
        "is_active": user.is_active,
        "created_at": user.created_at,
        "budget_ids": info["budget_ids"],
        "budget_names": info["budget_names"],
        "default_budget_id": info["default_budget_id"],
    }


@router.get("/active-list")
def list_active_users_for_selection(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """Elenco sintetico dei volontari attivi per selettori passeggeri/pagatore."""
    users = list(db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.full_name)))
    group_map = budget_engine.get_users_group_info_map(db, [u.id for u in users])
    return [
        {
            "id": u.id,
            "full_name": u.full_name,
            "email": u.email,
            "role": u.role.value,
            "budget_ids": group_map[u.id]["budget_ids"],
            "budget_names": group_map[u.id]["budget_names"],
            "default_budget_id": group_map[u.id]["default_budget_id"],
        }
        for u in users
    ]


@router.get("", response_model=list[UserOut])
def list_all_users(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[dict]:
    users = list(db.scalars(select(User).order_by(User.full_name)))
    group_map = budget_engine.get_users_group_info_map(db, [u.id for u in users])
    return [serialize_user(db, u, group_map[u.id]) for u in users]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> User:
    email = str(payload.email).strip().lower() if payload.email else None
    if email is None and payload.role == UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un amministratore deve avere un'email per accedere",
        )
    if email is not None and db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email già registrata")

    user = User(
        full_name=payload.full_name.strip(),
        email=email,
        role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.flush()
    if payload.budget_ids:
        budget_engine.sync_user_budgets(db, user.id, payload.budget_ids)
    log_audit(
        db,
        user_id=admin.id,
        action="USER_CREATED",
        entity_type="user",
        entity_id=user.id,
        after={
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role.value,
            "budget_ids": payload.budget_ids,
        },
    )
    db.commit()
    db.refresh(user)
    return serialize_user(db, user)


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> User:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utente non trovato")

    before_group_info = budget_engine.get_user_group_info(db, user.id)
    before = {
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role.value,
        "is_active": user.is_active,
        "budget_ids": before_group_info["budget_ids"],
    }
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if "email" in payload.model_fields_set:
        new_email = str(payload.email).strip().lower() if payload.email else None
        if user.id == admin.id and new_email is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Non puoi rimuovere l'email del tuo account amministratore",
            )
        if new_email is not None and db.scalar(
            select(User).where(User.email == new_email, User.id != user_id)
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email già registrata")
        user.email = new_email
    if payload.role is not None:
        if payload.role == UserRole.ADMIN and not user.email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Un amministratore deve avere un'email per accedere",
            )
        user.role = payload.role
    if payload.is_active is not None:
        if user.id == admin.id and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Non puoi disattivare il tuo stesso account amministratore",
            )
        user.is_active = payload.is_active
    if "budget_ids" in payload.model_fields_set and payload.budget_ids is not None:
        budget_engine.sync_user_budgets(db, user.id, payload.budget_ids)

    after_group_info = budget_engine.get_user_group_info(db, user.id)
    log_audit(
        db,
        user_id=admin.id,
        action="USER_UPDATED",
        entity_type="user",
        entity_id=user.id,
        before=before,
        after={
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role.value,
            "is_active": user.is_active,
            "budget_ids": after_group_info["budget_ids"],
        },
    )
    db.commit()
    db.refresh(user)
    return serialize_user(db, user, after_group_info)


@router.post("/{user_id}/deactivate", response_model=UserOut)
def deactivate_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utente non trovato")
    if user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Non puoi disattivare il tuo stesso account",
        )
    user.is_active = False
    log_audit(
        db,
        user_id=admin.id,
        action="USER_DEACTIVATED",
        entity_type="user",
        entity_id=user.id,
        after={"is_active": False},
    )
    db.commit()
    db.refresh(user)
    return serialize_user(db, user)


@router.post("/{user_id}/reactivate", response_model=UserOut)
def reactivate_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utente non trovato")
    user.is_active = True
    log_audit(
        db,
        user_id=admin.id,
        action="USER_REACTIVATED",
        entity_type="user",
        entity_id=user.id,
        after={"is_active": True},
    )
    db.commit()
    db.refresh(user)
    return serialize_user(db, user)


@router.get("/{user_id}/activity")
def get_user_activity(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utente non trovato")

    summary = accounting_engine.get_user_balance_summary(db, user_id)
    user_seg_trip_ids = select(TripSegment.trip_id).where(
        TripSegment.driver_id == user_id,
        TripSegment.status != SegmentStatus.CANCELLED,
    )
    trips = list(
        db.scalars(
            select(Trip)
            .where(or_(Trip.driver_id == user_id, Trip.id.in_(user_seg_trip_ids)))
            .order_by(Trip.started_at.desc())
            .limit(20)
        )
    )
    entries = list(
        db.scalars(
            select(AccountingEntry)
            .where(AccountingEntry.user_id == user_id)
            .order_by(AccountingEntry.entry_date.desc(), AccountingEntry.id.desc())
            .limit(30)
        )
    )
    return {
        "user": {
            "id": user.id,
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role.value,
            "is_active": user.is_active,
        },
        "balance": summary,
        "recent_trips": [
            {
                "id": t.id,
                "vehicle_id": t.vehicle_id,
                "status": t.status.value,
                "start_odometer": t.start_odometer,
                "end_odometer": t.end_odometer,
                "started_at": t.started_at,
                "ended_at": t.ended_at,
            }
            for t in trips
        ],
        "recent_entries": [
            {
                "id": e.id,
                "entry_type": e.entry_type.value,
                "amount_eur": str(e.amount_eur),
                "description": e.description,
                "entry_date": e.entry_date,
                "is_reversed": e.is_reversed,
            }
            for e in entries
        ],
    }
