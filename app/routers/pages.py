from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.middleware.authentication import extract_authenticated_email
from app.models.system import AppSetting
from app.models.user import User
from app.services import budget_engine

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
STATIC_DIR = BASE_DIR / "static"

router = APIRouter(tags=["pages"])


@router.get("/", response_class=HTMLResponse)
def app_home(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    settings = get_settings()
    org = db.get(AppSetting, "org_name")
    proj = db.get(AppSetting, "project_name")
    ctx_base = {
        "request": request,
        "app_name": settings.app_name,
        "org_name": org.value if org else settings.org_name,
        "project_name": proj.value if proj else settings.project_name,
        "env": settings.env,
    }

    try:
        auth_email = extract_authenticated_email(request, settings)
    except HTTPException as exc:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                **ctx_base,
                "status_code": exc.status_code,
                "title": "Autenticazione richiesta",
                "message": exc.detail,
            },
            status_code=exc.status_code,
        )

    user_count = db.scalar(select(func.count(User.id))) or 0
    if user_count == 0:
        return templates.TemplateResponse(
            request=request,
            name="onboarding.html",
            context={**ctx_base, "authenticated_email": auth_email},
        )

    user = db.scalar(select(User).where(User.email == auth_email))
    if user is None:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                **ctx_base,
                "status_code": status.HTTP_403_FORBIDDEN,
                "title": "Utente non abilitato",
                "message": f"L'indirizzo {auth_email} è autenticato ma non è ancora censito nell'applicazione. Chiedi all'amministratore di aggiungerti.",
            },
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if not user.is_active:
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                **ctx_base,
                "status_code": status.HTTP_403_FORBIDDEN,
                "title": "Account disattivato",
                "message": "Il tuo account è stato disattivato dall'amministratore.",
            },
            status_code=status.HTTP_403_FORBIDDEN,
        )

    group_info = budget_engine.get_user_group_info(db, user.id)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            **ctx_base,
            "current_user": {
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "role": user.role.value,
                "budget_ids": group_info["budget_ids"],
                "budget_names": group_info["budget_names"],
                "default_budget_id": group_info["default_budget_id"],
            },
        },
    )


@router.get("/manifest.json")
def pwa_manifest() -> FileResponse:
    return FileResponse(
        path=STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/sw.js")
def pwa_service_worker() -> FileResponse:
    return FileResponse(
        path=STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )
