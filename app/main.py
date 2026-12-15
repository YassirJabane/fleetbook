from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.config import get_settings
from app.database import SessionLocal
from app.routers import (
    accounting,
    admin,
    auth,
    budgets,
    convoys,
    dashboard,
    health,
    issues,
    media,
    notifications,
    onboarding,
    pages,
    refuels,
    reports,
    trips,
    users,
    vehicles,
)
from app.models.enums import TripStatus
from app.models.trip import Trip
from app.services import fuel_engine, trip_engine
from app.utils.logging import configure_logging, get_logger

configure_logging()
logger = get_logger("main")

BASE_DIR = Path(__file__).resolve().parent


def create_app() -> FastAPI:
    settings = get_settings()
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    settings.backups_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not settings.is_test:
            db = SessionLocal()
            try:
                bind = db.get_bind()
                if bind is not None and inspect(bind).has_table("trips"):
                    missing_num = db.scalar(
                        select(Trip.id)
                        .where(
                            Trip.status != TripStatus.CANCELLED,
                            Trip.is_placeholder.is_(False),
                            Trip.trip_number.is_(None),
                        )
                        .limit(1)
                    )
                    if missing_num is not None:
                        vcount = trip_engine.renumber_all_vehicles_trips(db)
                        db.commit()
                        if vcount:
                            logger.info("Progressivi viaggio inizializzati all'avvio", extra={"extra_data": {"vehicles": vcount}})
                if bind is not None and inspect(bind).has_table("refuels"):
                    count = fuel_engine.recalculate_all_vehicles_with_refuels(db)
                    if count:
                        logger.info("Cicli carburante sincronizzati all'avvio", extra={"extra_data": {"vehicles": count}})
            except Exception as exc:
                logger.warning("Sincronizzazione iniziale cicli carburante saltata", extra={"extra_data": {"error": str(exc)}})
            finally:
                db.close()
        yield

    application = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        docs_url="/api/docs" if not settings.is_prod else None,
        redoc_url="/api/redoc" if not settings.is_prod else None,
        openapi_url="/api/openapi.json" if not settings.is_prod else None,
        lifespan=lifespan,
    )

    # Asset statici locali (la cartella uploads NON viene mai montata pubblicamente!)
    application.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    # Header di sicurezza minimi per ogni risposta dietro Cloudflare Tunnel
    @application.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @application.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": "Dati inviati non validi", "errors": exc.errors()},
        )

    @application.exception_handler(IntegrityError)
    async def integrity_exception_handler(_request: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning("Violazione vincolo database", extra={"extra_data": {"error": str(exc.orig)}})
        return JSONResponse(
            status_code=409,
            content={"detail": "Conflitto sui dati o operazione duplicata"},
        )

    @application.exception_handler(SQLAlchemyError)
    async def sqlalchemy_exception_handler(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("Errore database imprevisto", extra={"extra_data": {"error": str(exc)}})
        return JSONResponse(status_code=500, content={"detail": "Errore interno database"})

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Errore non gestito", exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Errore interno del server"})

    application.include_router(health.router)
    application.include_router(onboarding.router)
    application.include_router(auth.router)
    application.include_router(dashboard.router)
    application.include_router(users.router)
    application.include_router(vehicles.router)
    application.include_router(trips.router)
    application.include_router(refuels.router)
    application.include_router(accounting.router)
    application.include_router(budgets.router)
    application.include_router(issues.router)
    application.include_router(media.router)
    application.include_router(reports.router)
    application.include_router(admin.router)
    application.include_router(notifications.router)
    application.include_router(convoys.router)
    application.include_router(pages.router)

    return application


app = create_app()
