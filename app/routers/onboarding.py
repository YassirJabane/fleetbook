from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import begin_immediate, get_db
from app.middleware.authentication import extract_authenticated_email
from app.models.enums import UserRole, VehicleStatus
from app.models.system import AppSetting
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent
from app.schemas.common import OnboardingBootstrapIn
from app.services.audit_engine import log_audit

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


@router.get("/status")
def onboarding_status(request: Request, db: Session = Depends(get_db)) -> dict:
    user_count = db.scalar(select(func.count(User.id))) or 0
    auth_email: str | None = None
    try:
        auth_email = extract_authenticated_email(request, get_settings())
    except HTTPException:
        auth_email = None
    return {
        "needs_onboarding": user_count == 0,
        "user_count": user_count,
        "authenticated_email": auth_email,
    }


@router.post("/bootstrap", status_code=status.HTTP_201_CREATED)
def bootstrap_first_admin(
    payload: OnboardingBootstrapIn,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    auth_email = extract_authenticated_email(request, settings)

    # In produzione l'email del primo admin deve coincidere con l'identità verificata da Cloudflare Access
    target_email = auth_email
    if not settings.is_prod and payload.email:
        target_email = str(payload.email).strip().lower()

    begin_immediate(db)
    existing_count = db.scalar(select(func.count(User.id))) or 0
    if existing_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Inizializzazione già completata: esiste già almeno un utente.",
        )

    admin = User(
        full_name=payload.full_name.strip(),
        email=target_email,
        role=UserRole.ADMIN,
        is_active=True,
    )
    db.add(admin)
    db.flush()

    db.merge(AppSetting(key="org_name", value=payload.org_name.strip(), updated_by_id=admin.id))
    db.merge(AppSetting(key="project_name", value=payload.project_name.strip(), updated_by_id=admin.id))

    created_vehicles: list[int] = []
    if payload.vehicles is not None:
        seen_plates: set[str] = set()
        for v_in in payload.vehicles:
            plate = v_in.plate.strip().upper()
            if plate in seen_plates:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Targa duplicata nella configurazione iniziale: {plate}",
                )
            seen_plates.add(plate)

        for v_in in payload.vehicles:
            plate = v_in.plate.strip().upper()
            v = Vehicle(
                name=v_in.name.strip(),
                make=v_in.make.strip(),
                model=v_in.model.strip(),
                plate=plate,
                current_odometer=v_in.current_odometer,
                status=VehicleStatus.AVAILABLE,
                notes="Configurato in fase di onboarding",
            )
            db.add(v)
            db.flush()
            db.add(
                VehicleEvent(
                    vehicle_id=v.id,
                    event_type="VEHICLE_CREATED",
                    description=f"Veicolo configurato in onboarding con {v.current_odometer} km iniziali",
                    odometer=v.current_odometer,
                    user_id=admin.id,
                )
            )
            created_vehicles.append(v.id)
    elif payload.create_initial_vehicles:
        defaults = [
            Vehicle(
                name="Veicolo 1",
                make="Fiat",
                model="Panda",
                plate="SCU-001",
                current_odometer=0,
                status=VehicleStatus.AVAILABLE,
                notes="Configurato in fase di inizializzazione (aggiornare targa e km reali)",
            ),
            Vehicle(
                name="Veicolo 2",
                make="Dacia",
                model="Sandero",
                plate="SCU-002",
                current_odometer=0,
                status=VehicleStatus.AVAILABLE,
                notes="Configurato in fase di inizializzazione (aggiornare targa e km reali)",
            ),
        ]
        for v in defaults:
            db.add(v)
            db.flush()
            created_vehicles.append(v.id)

    log_audit(
        db,
        user_id=admin.id,
        action="SYSTEM_BOOTSTRAPPED",
        entity_type="user",
        entity_id=admin.id,
        after={
            "admin_email": admin.email,
            "org_name": payload.org_name.strip(),
            "created_vehicles": created_vehicles,
        },
    )
    db.commit()
    db.refresh(admin)

    payload_out = {
        "message": "Sistema inizializzato con successo",
        "admin": {
            "id": admin.id,
            "full_name": admin.full_name,
            "email": admin.email,
            "role": admin.role.value,
        },
        "created_vehicle_ids": created_vehicles,
    }
    response = JSONResponse(status_code=status.HTTP_201_CREATED, content=payload_out)
    if settings.is_dev:
        response.set_cookie(
            key="DEV_MOCK_EMAIL",
            value=admin.email,
            httponly=True,
            samesite="lax",
            path="/",
        )
    return response
