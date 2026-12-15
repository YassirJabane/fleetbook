import json
from typing import Any

from sqlalchemy.orm import Session

from app.models.system import AuditLog
from app.utils.time import now_rome


def log_audit(
    db: Session,
    *,
    user_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """Registra un evento immutabile nell'audit log."""
    entry = AuditLog(
        user_id=user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before_json=json.dumps(before, default=str, ensure_ascii=False) if before is not None else None,
        after_json=json.dumps(after, default=str, ensure_ascii=False) if after is not None else None,
        reason=reason,
        ip_address=ip_address,
        created_at=now_rome(),
    )
    db.add(entry)
    db.flush()
    return entry
