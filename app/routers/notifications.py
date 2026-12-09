from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.middleware.permissions import get_current_user
from app.models.enums import UserRole
from app.models.system import Notification, PushSubscription
from app.models.user import User
from app.schemas.common import PushSubscribeIn, PushUnsubscribeIn
from app.services.push_engine import ensure_vapid_keys, send_webpush_batch
from app.utils.time import now_utc

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _visible_notifications_stmt(current_user: User):
    filters = [Notification.user_id == current_user.id]
    if current_user.role == UserRole.ADMIN:
        filters.append(Notification.target_role == "admin")
    filters.append(Notification.user_id.is_(None) & Notification.target_role.is_(None))
    return (
        select(Notification)
        .where(or_(*filters))
        .order_by(Notification.created_at.desc(), Notification.id.desc())
    )


def _can_access_notification(current_user: User, notif: Notification) -> bool:
    if notif.user_id == current_user.id:
        return True
    if current_user.role == UserRole.ADMIN and notif.target_role == "admin":
        return True
    if notif.user_id is None and notif.target_role is None:
        return True
    return False


@router.get("")
def list_user_notifications(
    only_unread: bool = False,
    limit: int = 30,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    base_stmt = _visible_notifications_stmt(current_user)
    rows = list(db.scalars(base_stmt.limit(max(1, min(limit, 100)))))
    unread_filters = [Notification.user_id == current_user.id]
    if current_user.role == UserRole.ADMIN:
        unread_filters.append(Notification.target_role == "admin")
    unread_filters.append(Notification.user_id.is_(None) & Notification.target_role.is_(None))
    unread_count = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                or_(*unread_filters),
                Notification.is_read.is_(False),
            )
        )
        or 0
    )
    if only_unread:
        rows = [n for n in rows if not n.is_read]
    return {
        "unread_count": unread_count,
        "items": [
            {
                "id": n.id,
                "severity": n.severity.value,
                "title": n.title,
                "message": n.message,
                "entity_type": n.entity_type,
                "entity_id": n.entity_id,
                "is_read": n.is_read,
                "created_at": n.created_at,
            }
            for n in rows
        ],
    }


@router.post("/read-all")
def mark_all_notifications_read(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    updated = 0
    for notif in db.scalars(_visible_notifications_stmt(current_user).where(Notification.is_read.is_(False))):
        notif.is_read = True
        updated += 1
    db.commit()
    return {"marked_read": updated}


@router.post("/{notification_id}/read")
def mark_my_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    notif = db.get(Notification, notification_id)
    if not notif or not _can_access_notification(current_user, notif):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notifica non trovata")
    notif.is_read = True
    db.commit()
    return {"id": notif.id, "is_read": True}


@router.get("/push/config")
def get_push_config(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    pub_b64, _priv, _subject = ensure_vapid_keys(db, commit_if_created=True)
    subscribed_count = int(
        db.scalar(select(func.count(PushSubscription.id)).where(PushSubscription.user_id == current_user.id)) or 0
    )
    return {
        "supported": True,
        "vapid_public_key": pub_b64,
        "subscribed_count": subscribed_count,
    }


@router.post("/push/subscribe", status_code=status.HTTP_201_CREATED)
def subscribe_push(
    payload: PushSubscribeIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    ensure_vapid_keys(db, commit_if_created=False)
    ua = (request.headers.get("user-agent") or "")[:300] or None
    existing = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == payload.endpoint))
    if existing:
        existing.user_id = current_user.id
        existing.p256dh = payload.keys.p256dh
        existing.auth = payload.keys.auth
        existing.user_agent = ua
        db.commit()
        return {"id": existing.id, "subscribed": True}

    sub = PushSubscription(
        user_id=current_user.id,
        endpoint=payload.endpoint,
        p256dh=payload.keys.p256dh,
        auth=payload.keys.auth,
        user_agent=ua,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return {"id": sub.id, "subscribed": True}


@router.post("/push/unsubscribe")
def unsubscribe_push(
    payload: PushUnsubscribeIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    res = db.execute(
        delete(PushSubscription).where(
            PushSubscription.user_id == current_user.id,
            PushSubscription.endpoint == payload.endpoint,
        )
    )
    db.commit()
    return {"removed": int(res.rowcount or 0)}


@router.post("/push/test")
def test_push_notification(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    subs = [
        {
            "id": s.id,
            "endpoint": s.endpoint,
            "p256dh": s.p256dh,
            "auth": s.auth,
        }
        for s in db.scalars(select(PushSubscription).where(PushSubscription.user_id == current_user.id))
    ]
    if not subs:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nessun dispositivo sottoscritto alle notifiche push per questo utente",
        )
    pub_b64, priv_pem, subject = ensure_vapid_keys(db, commit_if_created=True)
    settings = get_settings()
    result = send_webpush_batch(
        subs,
        {
            "title": "FleetBook — Notifica di prova",
            "body": f"Le notifiche PWA sono attive per {current_user.full_name}!",
            "url": "/profilo",
            "tag": "fleetbook-test",
        },
        pub_b64,
        priv_pem,
        subject,
        dry_run=settings.is_test,
    )
    removed = 0
    if result["gone_ids"]:
        res = db.execute(delete(PushSubscription).where(PushSubscription.id.in_(result["gone_ids"])))
        removed = int(res.rowcount or 0)
    if result["sent_ids"]:
        now: datetime = now_utc()
        for sub in db.scalars(select(PushSubscription).where(PushSubscription.id.in_(result["sent_ids"]))):
            sub.last_used_at = now
    db.commit()
    return {"sent": result["sent"], "failed": result["failed"], "removed": removed}
