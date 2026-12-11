from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.idempotency import check_idempotency, save_idempotency_result
from app.middleware.permissions import get_current_user, require_admin
from app.models.accounting import AccountingEntry, Settlement
from app.models.enums import NotificationSeverity, UserRole
from app.models.user import User
from app.schemas.common import AccountingAdjustmentIn, SettlementCancelIn, SettlementCreateIn
from app.services import accounting_engine, budget_engine
from app.services.notification_engine import create_notification
from app.utils.money import format_zar_audit_tag, resolve_monetary_input

router = APIRouter(prefix="/api/accounting", tags=["accounting"])


@router.get("/my-summary")
def my_summary(
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return accounting_engine.get_user_balance_summary(db, current_user.id, budget_id=budget_id)


@router.get("/personal-overview")
def personal_overview(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    return accounting_engine.get_user_personal_overview(db, current_user.id)


@router.get("/group-summary")
def group_summary(
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict:
    return accounting_engine.get_group_balance_summary(db, budget_id=budget_id)


@router.get("/ledger")
def list_ledger(
    user_id: int | None = None,
    budget_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    stmt = select(AccountingEntry).order_by(AccountingEntry.entry_date.desc(), AccountingEntry.id.desc())
    if budget_id is not None:
        stmt = stmt.where(AccountingEntry.budget_id == budget_id)
    if user_id is not None:
        if user_id != current_user.id and current_user.role != UserRole.ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Puoi consultare il dettaglio del solo tuo conto o chiedere a un admin",
            )
        stmt = stmt.where(AccountingEntry.user_id == user_id)
    elif current_user.role != UserRole.ADMIN:
        stmt = stmt.where(AccountingEntry.user_id == current_user.id)

    return [
        {
            "id": e.id,
            "user_id": e.user_id,
            "user_name": users_map.get(e.user_id, "Ente / Lavoro") if e.user_id else "Ente / Lavoro",
            "reference_user_id": e.reference_user_id,
            "reference_user_name": users_map.get(e.reference_user_id) if e.reference_user_id else None,
            "entry_type": e.entry_type.value,
            "amount_eur": str(e.amount_eur),
            "entry_date": e.entry_date,
            "trip_id": e.trip_id,
            "segment_id": e.segment_id,
            "refuel_id": e.refuel_id,
            "settlement_id": e.settlement_id,
            "reverses_entry_id": e.reverses_entry_id,
            "budget_id": e.budget_id,
            "description": e.description,
            "is_reversed": e.is_reversed,
        }
        for e in db.scalars(stmt.limit(max(1, min(limit, 300))))
    ]


@router.get("/settlements")
def list_settlements(
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> list[dict]:
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    stmt = select(Settlement).order_by(Settlement.settlement_date.desc(), Settlement.id.desc())
    if budget_id is not None:
        stmt = stmt.where(Settlement.budget_id == budget_id)
    rows = db.scalars(stmt.limit(100))
    return [
        {
            "id": s.id,
            "from_user_id": s.from_user_id,
            "from_user_name": users_map.get(s.from_user_id, f"#{s.from_user_id}"),
            "to_user_id": s.to_user_id,
            "to_user_name": users_map.get(s.to_user_id, f"#{s.to_user_id}"),
            "amount_eur": str(s.amount_eur),
            "settlement_date": s.settlement_date,
            "payment_method": s.payment_method,
            "budget_id": s.budget_id,
            "notes": s.notes,
            "recorded_by_id": s.recorded_by_id,
            "is_cancelled": s.is_cancelled,
            "cancel_reason": s.cancel_reason,
        }
        for s in rows
    ]


@router.post("/settlements", status_code=status.HTTP_201_CREATED)
def create_settlement(
    payload: SettlementCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    idem_key, req_hash, cached = check_idempotency(db, request, current_user.id, payload.model_dump())
    if cached is not None:
        return cached

    if current_user.role != UserRole.ADMIN and current_user.id not in (payload.from_user_id, payload.to_user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Un volontario può registrare solo pareggiamenti che lo riguardano direttamente",
        )

    if payload.budget_id is not None:
        budget_engine.validate_active_budget(db, payload.budget_id)

    try:
        resolved_eur, orig_curr, orig_amt, used_rate = resolve_monetary_input(
            db,
            amount_eur=payload.amount_eur,
            amount=payload.amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
        )
        zar_tag = format_zar_audit_tag(orig_curr, orig_amt, used_rate)
        notes_with_curr = f"{(payload.notes or '').strip()}{zar_tag}".strip() or None
        settlement = accounting_engine.record_settlement(
            db,
            from_user_id=payload.from_user_id,
            to_user_id=payload.to_user_id,
            amount_eur=resolved_eur,
            payment_method=payload.payment_method,
            notes=notes_with_curr,
            actor_id=current_user.id,
            budget_id=payload.budget_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    from_u = db.get(User, payload.from_user_id)
    to_u = db.get(User, payload.to_user_id)
    target_uid = payload.to_user_id if current_user.id == payload.from_user_id else payload.from_user_id
    create_notification(
        db,
        user_id=target_uid,
        title="Nuovo pareggiamento registrato",
        message=(
            f"{from_u.full_name if from_u else 'Volontario'} → {to_u.full_name if to_u else 'Volontario'}: "
            f"{resolved_eur} €{zar_tag} ({payload.payment_method})"
        ),
        severity=NotificationSeverity.INFO,
        entity_type="settlement",
        entity_id=settlement.id,
    )

    db.commit()
    db.refresh(settlement)
    resp = {
        "id": settlement.id,
        "from_user_id": settlement.from_user_id,
        "to_user_id": settlement.to_user_id,
        "amount_eur": str(settlement.amount_eur),
        "payment_method": settlement.payment_method,
    }
    encoded = jsonable_encoder(resp)
    save_idempotency_result(
        db, idem_key, current_user.id, "POST", request.url.path, req_hash, status.HTTP_201_CREATED, encoded
    )
    return encoded


@router.post("/settlements/{settlement_id}/cancel")
def cancel_settlement(
    settlement_id: int,
    payload: SettlementCancelIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    settlement = db.get(Settlement, settlement_id)
    if not settlement:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pareggiamento non trovato")
    if (
        current_user.role != UserRole.ADMIN
        and current_user.id not in (settlement.from_user_id, settlement.to_user_id, settlement.recorded_by_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Non autorizzato ad annullare questo pareggiamento",
        )
    try:
        updated = accounting_engine.cancel_settlement(
            db,
            settlement_id=settlement_id,
            actor_id=current_user.id,
            reason=payload.reason,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    db.commit()
    return {
        "id": updated.id,
        "is_cancelled": updated.is_cancelled,
        "cancel_reason": updated.cancel_reason,
    }


@router.post("/reimbursements", status_code=status.HTTP_201_CREATED)
def create_reimbursement(
    payload: AccountingAdjustmentIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    if payload.budget_id is not None:
        budget_engine.validate_active_budget(db, payload.budget_id)
    try:
        resolved_eur, orig_curr, orig_amt, used_rate = resolve_monetary_input(
            db,
            amount_eur=payload.amount_eur,
            amount=payload.amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
        )
        zar_tag = format_zar_audit_tag(orig_curr, orig_amt, used_rate)
        entry = accounting_engine.record_reimbursement(
            db,
            user_id=payload.user_id,
            amount_eur=resolved_eur,
            description=f"{payload.description.strip()}{zar_tag}",
            actor_id=admin_user.id,
            budget_id=payload.budget_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.commit()
    return {"id": entry.id, "amount_eur": str(entry.amount_eur), "entry_type": entry.entry_type.value}


@router.post("/common-fund", status_code=status.HTTP_201_CREATED)
def create_common_fund_deposit(
    payload: AccountingAdjustmentIn,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> dict:
    if payload.budget_id is not None:
        budget_engine.validate_active_budget(db, payload.budget_id)
    try:
        resolved_eur, orig_curr, orig_amt, used_rate = resolve_monetary_input(
            db,
            amount_eur=payload.amount_eur,
            amount=payload.amount,
            currency=payload.currency,
            exchange_rate_zar_per_eur=payload.exchange_rate_zar_per_eur,
        )
        zar_tag = format_zar_audit_tag(orig_curr, orig_amt, used_rate)
        entry = accounting_engine.record_common_fund_deposit(
            db,
            user_id=payload.user_id,
            amount_eur=resolved_eur,
            description=f"{payload.description.strip()}{zar_tag}",
            actor_id=admin_user.id,
            budget_id=payload.budget_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.commit()
    return {"id": entry.id, "amount_eur": str(entry.amount_eur), "entry_type": entry.entry_type.value}
