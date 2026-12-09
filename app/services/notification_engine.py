import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.enums import NotificationSeverity
from app.models.system import Notification
from app.services.push_engine import dispatch_push_for_notification
from app.utils.logging import get_logger

logger = get_logger("notifications")


def _notification_url(entity_type: str | None) -> str:
    et = (entity_type or "").lower()
    if et in {"issue", "vehicle_issue"}:
        return "/manutenzione"
    if et in {"trip", "trip_segment", "odometer_anomaly", "anomaly"}:
        return "/viaggi"
    if et in {"refuel", "refuel_cycle"}:
        return "/rifornimenti"
    if et in {"settlement", "accounting", "budget"}:
        return "/contabilita"
    return "/"


def send_telegram_alert(title: str, message: str) -> bool:
    """Invia una notifica opzionale su Telegram se configurato. Non solleva eccezioni bloccanti."""
    settings = get_settings()
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return False
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    text = f"[{settings.app_name}] {title}\n{message}"
    try:
        with httpx.Client(timeout=3.5) as client:
            resp = client.post(
                url,
                json={"chat_id": settings.telegram_chat_id, "text": text},
            )
            return resp.status_code == 200
    except Exception as exc:
        logger.warning("Invio Telegram fallito", extra={"extra_data": {"error": str(exc)}})
        return False


def create_notification(
    db: Session,
    *,
    title: str,
    message: str,
    severity: NotificationSeverity = NotificationSeverity.INFO,
    user_id: int | None = None,
    target_role: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
    notify_telegram: bool = False,
    notify_push: bool = True,
) -> Notification:
    notif = Notification(
        user_id=user_id,
        target_role=target_role,
        severity=severity,
        title=title,
        message=message,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    db.add(notif)
    db.flush()
    if notify_telegram:
        send_telegram_alert(title, message)
    if notify_push:
        try:
            dispatch_push_for_notification(
                db,
                title=title,
                body=message,
                url=_notification_url(entity_type),
                tag=f"fleetbook-{entity_type or 'alert'}-{entity_id or notif.id}",
                user_id=user_id,
                target_role=target_role,
            )
        except Exception as exc:
            logger.warning("Dispatch Web Push fallito", extra={"extra_data": {"error": str(exc)}})
    return notif
