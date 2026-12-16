from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user, require_admin
from app.models.enums import TripType, UserRole
from app.models.user import User
from app.services import export_engine

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/{kind}")
def preview_report(
    kind: Literal["trips", "fuel", "accounting", "admin", "statement"],
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    vehicle_id: int | None = None,
    include_chain: bool = True,
    user_id: int | None = None,
    driver_id: int | None = None,
    trip_type: TripType | None = None,
    destination: str | None = None,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    if kind == "admin" and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo gli amministratori possono generare il report amministrativo")

    effective_user_id = user_id
    if kind == "statement":
        if current_user.role != UserRole.ADMIN:
            if user_id is not None and user_id != current_user.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Puoi consultare solo il tuo estratto conto personale o un budget condiviso",
                )
            if budget_id is None:
                effective_user_id = current_user.id
        st = export_engine.query_statement_report(
            db,
            user_id=effective_user_id,
            budget_id=budget_id,
            date_from=date_from,
            date_to=date_to,
        )
        return {"kind": kind, "count": len(st["rows"]), "rows": st["rows"], "statement": st}

    if kind == "trips":
        rows = export_engine.query_trips_report_rows(
            db,
            date_from=date_from,
            date_to=date_to,
            vehicle_id=vehicle_id,
            include_chain=include_chain,
            user_id=user_id,
            driver_id=driver_id,
            trip_type=trip_type,
            destination=destination,
            budget_id=budget_id,
        )
    elif kind == "fuel":
        rows = export_engine.query_fuel_report_rows(
            db, date_from=date_from, date_to=date_to, vehicle_id=vehicle_id, include_chain=include_chain, budget_id=budget_id
        )
    else:
        rows = export_engine.query_accounting_report_rows(db, budget_id=budget_id)

    return {"kind": kind, "count": len(rows), "rows": rows}


@router.get("/{kind}/{fmt}")
def download_report(
    kind: Literal["trips", "fuel", "accounting", "admin", "statement"],
    fmt: Literal["csv", "pdf"],
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    vehicle_id: int | None = None,
    include_chain: bool = True,
    user_id: int | None = None,
    driver_id: int | None = None,
    trip_type: TripType | None = None,
    destination: str | None = None,
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    if kind == "admin" and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permessi amministratore richiesti")

    effective_user_id = user_id
    if kind == "statement" and current_user.role != UserRole.ADMIN:
        if user_id is not None and user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Puoi scaricare solo il tuo estratto conto personale o un budget condiviso",
            )
        if budget_id is None:
            effective_user_id = current_user.id

    try:
        content, media_type, filename = export_engine.export_report(
            db,
            kind=kind,
            fmt=fmt,
            filters={
                "date_from": date_from,
                "date_to": date_to,
                "vehicle_id": vehicle_id,
                "include_chain": include_chain,
                "user_id": effective_user_id,
                "driver_id": driver_id,
                "trip_type": trip_type,
                "destination": destination,
                "budget_id": budget_id,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
