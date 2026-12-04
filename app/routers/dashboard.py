from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user
from app.models.accounting import AccountingEntry
from app.models.enums import (
    AnomalyStatus,
    CycleStatus,
    IssueStatus,
    SegmentStatus,
    TripStatus,
    TripType,
    UserRole,
)
from app.models.refuel import RefuelCycle
from app.models.trip import OdometerAnomaly, Trip, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle
from app.routers.trips import serialize_trip
from app.routers.vehicles import _serialize_vehicle
from app.services import accounting_engine, budget_engine, trip_engine
from app.models.budget import Budget
from app.utils.time import now_rome

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("")
def get_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    vehicles = [_serialize_vehicle(db, v) for v in db.scalars(select(Vehicle).where(Vehicle.is_active.is_(True)).order_by(Vehicle.id))]
    active_trips = [
        serialize_trip(db, t)
        for t in db.scalars(select(Trip).where(Trip.status == TripStatus.ACTIVE).order_by(Trip.started_at.asc()))
    ]

    # Calcolo km personali e lavorativi dell'utente
    my_segments = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.is_unattributed_gap.is_(False),
            )
        )
    )
    my_personal_km = 0
    my_work_km = 0
    work_km_total = 0
    personal_km_total = 0

    for seg in my_segments:
        dist = seg.distance_km or 0
        if seg.trip_type == TripType.WORK:
            work_km_total += dist
            if seg.driver_id == current_user.id:
                my_work_km += dist
        elif seg.trip_type == TripType.PERSONAL:
            personal_km_total += dist
            is_pax = db.scalar(
                select(TripPassenger.id).where(
                    TripPassenger.segment_id == seg.id,
                    TripPassenger.user_id == current_user.id,
                )
            )
            if seg.driver_id == current_user.id or is_pax is not None:
                my_personal_km += dist

    my_balance = accounting_engine.get_user_balance_summary(db, current_user.id)

    recent_trips = [
        serialize_trip(db, t)
        for t in db.scalars(
            select(Trip)
            .where(Trip.driver_id == current_user.id, Trip.status != TripStatus.CANCELLED)
            .order_by(Trip.started_at.desc())
            .limit(5)
        )
    ]

    recent_entries = [
        {
            "id": e.id,
            "entry_type": e.entry_type.value,
            "amount_eur": str(e.amount_eur),
            "description": e.description,
            "entry_date": e.entry_date,
            "is_reversed": e.is_reversed,
        }
        for e in db.scalars(
            select(AccountingEntry)
            .where(AccountingEntry.user_id == current_user.id)
            .order_by(AccountingEntry.entry_date.desc(), AccountingEntry.id.desc())
            .limit(8)
        )
    ]

    # Avvisi operativi
    alerts: list[dict] = []
    forgotten = trip_engine.get_forgotten_trips(db)
    for ft in forgotten:
        alerts.append(
            {
                "kind": "FORGOTTEN_TRIP",
                "severity": "CRITICAL",
                "title": f"Viaggio #{ft.id} aperto da molto tempo",
                "detail": f"Avviato il {ft.started_at.strftime('%d/%m %H:%M')} sul veicolo #{ft.vehicle_id}",
                "entity_id": ft.id,
            }
        )

    open_anomalies = list(
        db.scalars(select(OdometerAnomaly).where(OdometerAnomaly.status == AnomalyStatus.OPEN))
    )
    for anom in open_anomalies:
        alerts.append(
            {
                "kind": "ODOMETER_ANOMALY",
                "severity": "WARNING",
                "title": f"Discrepanza km (+{anom.gap_km} km)",
                "detail": f"Veicolo #{anom.vehicle_id}: attesi {anom.expected_odometer} km, rilevati {anom.actual_odometer} km",
                "entity_id": anom.id,
            }
        )

    anomaly_cycles = list(
        db.scalars(select(RefuelCycle).where(RefuelCycle.status == CycleStatus.ANOMALY))
    )
    for ac in anomaly_cycles:
        alerts.append(
            {
                "kind": "REFUEL_CYCLE_ANOMALY",
                "severity": "WARNING",
                "title": f"Ciclo carburante da verificare (veicolo #{ac.vehicle_id})",
                "detail": ac.anomaly_reason or "Verifica chilometraggio rifornimenti",
                "entity_id": ac.id,
            }
        )

    from app.models.vehicle import VehicleIssue
    open_issues_count = len(
        list(
            db.scalars(
                select(VehicleIssue.id).where(
                    VehicleIssue.status.in_([IssueStatus.OPEN, IssueStatus.IN_PROGRESS])
                )
            )
        )
    )
    if open_issues_count > 0:
        alerts.append(
            {
                "kind": "OPEN_ISSUES",
                "severity": "INFO",
                "title": f"{open_issues_count} segnalazioni veicolo aperte",
                "detail": "Controlla la sezione Manutenzione per i dettagli.",
                "entity_id": None,
            }
        )

    today = now_rome().date()
    soon = today + timedelta(days=30)
    for v_model in db.scalars(select(Vehicle).where(Vehicle.is_active.is_(True))):
        if v_model.insurance_expiry and v_model.insurance_expiry <= soon:
            alerts.append(
                {
                    "kind": "EXPIRING_DOC",
                    "severity": "CRITICAL" if v_model.insurance_expiry <= today else "WARNING",
                    "title": f"Scadenza assicurazione {v_model.name}",
                    "detail": f"Scadenza: {v_model.insurance_expiry.strftime('%d/%m/%Y')}",
                    "entity_id": v_model.id,
                }
            )
        if v_model.inspection_expiry and v_model.inspection_expiry <= soon:
            alerts.append(
                {
                    "kind": "EXPIRING_DOC",
                    "severity": "CRITICAL" if v_model.inspection_expiry <= today else "WARNING",
                    "title": f"Scadenza revisione {v_model.name}",
                    "detail": f"Scadenza: {v_model.inspection_expiry.strftime('%d/%m/%Y')}",
                    "entity_id": v_model.id,
                }
            )

    for b_model in db.scalars(select(Budget).where(Budget.is_active.is_(True))):
        bsum = budget_engine.compute_budget_summary(db, b_model)
        if bsum["status_flag"] in ("WARNING", "EXCEEDED"):
            alerts.append(
                {
                    "kind": "BUDGET_ALERT",
                    "severity": "CRITICAL" if bsum["status_flag"] == "EXCEEDED" else "WARNING",
                    "title": f"Budget '{bsum['name']}' al {bsum['usage_pct']}%",
                    "detail": f"Speso {bsum['spent_eur']} € su {bsum['effective_budget_eur']} € (residuo {bsum['remaining_eur']} €)",
                    "entity_id": b_model.id,
                }
            )

    global_summary = None
    if current_user.role == UserRole.ADMIN:
        group = accounting_engine.get_group_balance_summary(db)
        global_summary = {
            **group,
            "total_work_km": work_km_total,
            "total_personal_km": personal_km_total,
            "open_anomalies_count": len(open_anomalies),
            "open_issues_count": open_issues_count,
            "forgotten_trips_count": len(forgotten),
        }

    return {
        "user": {
            "id": current_user.id,
            "full_name": current_user.full_name,
            "email": current_user.email,
            "role": current_user.role.value,
        },
        "vehicles": vehicles,
        "active_trips": active_trips,
        "personal_summary": {
            "net_balance": str(my_balance["net_balance"]),
            "fuel_advances": str(my_balance["fuel_advances"]),
            "personal_consumed": str(my_balance["personal_consumed"]),
            "personal_km": my_personal_km,
            "work_km": my_work_km,
            "recent_trips": recent_trips,
            "recent_entries": recent_entries,
        },
        "alerts": alerts,
        "global_summary": global_summary,
        "charts": {
            "km_split": {
                "work": work_km_total,
                "personal": personal_km_total,
            }
        },
    }
