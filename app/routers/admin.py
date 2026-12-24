from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.middleware.permissions import require_admin
from app.models.system import AppSetting, AuditLog, Notification
from app.models.user import User
from app.schemas.common import SettingsUpdateIn
from app.services import accounting_engine, db_repair_engine, fuel_engine, trip_engine
from app.services.audit_engine import log_audit
from app.utils.money import get_default_zar_per_eur, quantize_exchange_rate

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/audit-logs")
def list_audit_logs(
    entity_type: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[dict]:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    return [
        {
            "id": a.id,
            "user_id": a.user_id,
            "user_name": users_map.get(a.user_id, "Sistema") if a.user_id else "Sistema",
            "action": a.action,
            "entity_type": a.entity_type,
            "entity_id": a.entity_id,
            "before_json": a.before_json,
            "after_json": a.after_json,
            "reason": a.reason,
            "created_at": a.created_at,
        }
        for a in db.scalars(stmt.limit(max(1, min(limit, 300))))
    ]


@router.get("/notifications")
def list_notifications(
    only_unread: bool = False,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> list[dict]:
    stmt = select(Notification).order_by(Notification.created_at.desc(), Notification.id.desc())
    if only_unread:
        stmt = stmt.where(Notification.is_read.is_(False))
    return [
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
        for n in db.scalars(stmt.limit(100))
    ]


@router.post("/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict:
    notif = db.get(Notification, notification_id)
    if not notif:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notifica non trovata")
    notif.is_read = True
    db.commit()
    return {"id": notif.id, "is_read": True}


@router.get("/settings")
def get_app_settings(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict:
    cfg = get_settings()
    stored = {s.key: s.value for s in db.scalars(select(AppSetting))}
    return {
        "org_name": stored.get("org_name", cfg.org_name),
        "project_name": stored.get("project_name", cfg.project_name),
        "forgotten_trip_hours": int(stored.get("forgotten_trip_hours", cfg.forgotten_trip_hours)),
        "zar_per_eur": str(get_default_zar_per_eur(db)),
        "work_costs_charged_to_users": accounting_engine.is_work_costs_charged_to_users(db),
        "telegram_configured": bool(cfg.telegram_bot_token and cfg.telegram_chat_id),
        "env": cfg.env,
    }


@router.put("/settings")
def update_app_settings(
    payload: SettingsUpdateIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    allowed_keys = {
        "org_name",
        "project_name",
        "forgotten_trip_hours",
        "zar_per_eur",
        accounting_engine.WORK_COSTS_SETTING_KEY,
    }
    prev_work_charged = accounting_engine.is_work_costs_charged_to_users(db)
    updated = {}
    recalc_needed = False
    for k, v in payload.settings.items():
        if k not in allowed_keys:
            continue
        if k == accounting_engine.WORK_COSTS_SETTING_KEY:
            if isinstance(v, bool):
                new_bool = v
            else:
                new_bool = str(v).strip().lower() not in ("false", "0", "no", "off", "")
            val_str = "true" if new_bool else "false"
            if new_bool != prev_work_charged:
                recalc_needed = True
            db.merge(AppSetting(key=k, value=val_str, updated_by_id=admin.id))
            updated[k] = val_str
            continue
        val_str = str(v).strip()
        if not val_str:
            continue
        if k == "zar_per_eur":
            try:
                rate = quantize_exchange_rate(val_str)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Tasso di cambio ZAR/EUR non valido",
                ) from exc
            if rate <= Decimal("0"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Il tasso di cambio ZAR/EUR deve essere positivo",
                )
            val_str = str(rate.normalize())
        db.merge(AppSetting(key=k, value=val_str, updated_by_id=admin.id))
        updated[k] = val_str
    log_audit(
        db,
        user_id=admin.id,
        action="SETTINGS_UPDATED",
        entity_type="app_setting",
        after=updated,
    )
    db.commit()
    recalculated_vehicles = 0
    if recalc_needed:
        recalculated_vehicles = fuel_engine.recalculate_all_vehicles_with_refuels(db)
    return {"updated": updated, "recalculated_vehicles": recalculated_vehicles}


@router.post("/check-forgotten")
def trigger_forgotten_check(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    count = trip_engine.notify_forgotten_trips(db, actor_id=admin.id)
    return {"notified_count": count}


@router.get("/db-diagnostics")
def get_db_diagnostics(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
) -> dict:
    return db_repair_engine.run_db_diagnostics(db)


@router.post("/db-repair")
def execute_db_repair(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    return db_repair_engine.run_db_repair(db, actor_id=admin.id)
