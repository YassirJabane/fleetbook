import hashlib
import json
from typing import Any

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.system import IdempotencyKey


def compute_request_hash(payload: Any) -> str:
    serialized = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def check_idempotency(
    db: Session,
    request: Request,
    user_id: int,
    payload: Any,
) -> tuple[str | None, str | None, JSONResponse | None]:
    """
    Verifica la presenza di X-Idempotency-Key.
    Se la chiave esiste già per lo stesso utente:
      - con stesso payload hash -> restituisce la risposta precedente memorizzata;
      - con payload diverso -> solleva 409 Conflict.
    Restituisce (key, req_hash, cached_response).
    """
    key = (request.headers.get("X-Idempotency-Key") or "").strip()
    if not key:
        return None, None, None
    if len(key) > 128:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Idempotency-Key troppo lunga (max 128 caratteri)",
        )

    req_hash = compute_request_hash(payload)
    existing = db.scalar(select(IdempotencyKey).where(IdempotencyKey.key == key))
    if existing is None:
        return key, req_hash, None

    if existing.user_id != user_id or existing.path != request.url.path or existing.request_hash != req_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chiave di idempotenza già utilizzata per una richiesta diversa",
        )

    return (
        key,
        req_hash,
        JSONResponse(
            status_code=existing.status_code,
            content=json.loads(existing.response_body),
            headers={"X-Idempotency-Replayed": "true"},
        ),
    )


def save_idempotency_result(
    db: Session,
    key: str | None,
    user_id: int,
    method: str,
    path: str,
    req_hash: str | None,
    status_code: int,
    response_payload: Any,
) -> None:
    if not key or not req_hash:
        return
    record = IdempotencyKey(
        key=key,
        user_id=user_id,
        method=method,
        path=path,
        request_hash=req_hash,
        status_code=status_code,
        response_body=json.dumps(response_payload, default=str, ensure_ascii=False),
    )
    db.add(record)
    db.commit()
