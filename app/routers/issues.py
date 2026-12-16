from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user, require_admin
from app.models.enums import IssueStatus, NotificationSeverity
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent, VehicleIssue
from app.schemas.common import IssueCreateIn, IssueUpdateIn
from app.services import budget_engine, rental_engine
from app.services.audit_engine import log_audit
from app.services.notification_engine import create_notification
from app.utils.time import now_rome

router = APIRouter(prefix="/api/issues", tags=["issues"])


def _serialize_issue(db: Session, issue: VehicleIssue) -> dict:
    v = db.get(Vehicle, issue.vehicle_id)
    rep = db.get(User, issue.reported_by_id)
    return {
        "id": issue.id,
        "vehicle_id": issue.vehicle_id,
        "vehicle_name": v.name if v else f"#{issue.vehicle_id}",
        "vehicle_plate": v.plate if v else "-",
        "reported_by_id": issue.reported_by_id,
        "reported_by_name": rep.full_name if rep else "-",
        "category": issue.category.value,
        "priority": issue.priority.value,
        "status": issue.status.value,
        "description": issue.description,
        "photo_id": issue.photo_id,
        "admin_notes": issue.admin_notes,
        "resolved_at": issue.resolved_at,
        "created_at": issue.created_at,
    }


@router.get("")
def list_issues(
    vehicle_id: int | None = None,
    include_chain: bool = True,
    issue_status: IssueStatus | None = None,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict]:
    stmt = select(VehicleIssue).order_by(VehicleIssue.created_at.desc(), VehicleIssue.id.desc())
    if vehicle_id is not None:
        target_vids = (
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )
        stmt = stmt.where(VehicleIssue.vehicle_id.in_(target_vids))
    if issue_status is not None:
        stmt = stmt.where(VehicleIssue.status == issue_status)
    if budget_id is not None:
        vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        if not vids:
            return []
        stmt = stmt.where(VehicleIssue.vehicle_id.in_(vids))
    return [_serialize_issue(db, i) for i in db.scalars(stmt)]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_issue(
    payload: IssueCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    vehicle = db.get(Vehicle, payload.vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    issue = VehicleIssue(
        vehicle_id=payload.vehicle_id,
        reported_by_id=current_user.id,
        category=payload.category,
        priority=payload.priority,
        status=IssueStatus.OPEN,
        description=payload.description.strip(),
        photo_id=payload.photo_id,
    )
    db.add(issue)
    db.flush()

    db.add(
        VehicleEvent(
            vehicle_id=vehicle.id,
            event_type="ISSUE_REPORTED",
            description=f"Segnalazione ({payload.category.value}): {payload.description.strip()}",
            odometer=vehicle.current_odometer,
            user_id=current_user.id,
        )
    )
    create_notification(
        db,
        target_role="admin",
        severity=NotificationSeverity.WARNING,
        title=f"Nuova segnalazione su {vehicle.name}",
        message=f"[{payload.category.value}] {payload.description.strip()}",
        entity_type="vehicle_issue",
        entity_id=issue.id,
        notify_telegram=True,
    )
    log_audit(
        db,
        user_id=current_user.id,
        action="ISSUE_CREATED",
        entity_type="vehicle_issue",
        entity_id=issue.id,
        after={"vehicle_id": vehicle.id, "category": payload.category.value, "priority": payload.priority.value},
    )
    db.commit()
    db.refresh(issue)
    encoded = jsonable_encoder(_serialize_issue(db, issue))
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.patch("/{issue_id}")
def update_issue(
    issue_id: int,
    payload: IssueUpdateIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    issue = db.get(VehicleIssue, issue_id)
    if not issue:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Segnalazione non trovata")

    before = {"status": issue.status.value, "priority": issue.priority.value}
    if payload.priority is not None:
        issue.priority = payload.priority
    if payload.admin_notes is not None:
        issue.admin_notes = payload.admin_notes
    if payload.status is not None:
        issue.status = payload.status
        if payload.status in (IssueStatus.RESOLVED, IssueStatus.CLOSED):
            issue.resolved_by_id = admin_user.id
            issue.resolved_at = now_rome()

    log_audit(
        db,
        user_id=admin_user.id,
        action="ISSUE_UPDATED",
        entity_type="vehicle_issue",
        entity_id=issue.id,
        before=before,
        after={"status": issue.status.value, "priority": issue.priority.value},
    )
    db.commit()
    db.refresh(issue)
    return _serialize_issue(db, issue)


@router.delete("/{issue_id}")
def delete_issue(
    issue_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    issue = db.get(VehicleIssue, issue_id)
    if not issue:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Segnalazione non trovata")
    if current_user.role.value != "admin" and issue.reported_by_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato a eliminare questa segnalazione")

    snapshot = {
        "vehicle_id": issue.vehicle_id,
        "category": issue.category.value,
        "description": issue.description,
    }
    db.delete(issue)
    log_audit(
        db,
        user_id=current_user.id,
        action="ISSUE_DELETED",
        entity_type="vehicle_issue",
        entity_id=issue_id,
        before=snapshot,
    )
    db.commit()
    return {"id": issue_id, "deleted": True}
