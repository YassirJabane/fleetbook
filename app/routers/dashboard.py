from datetime import timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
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
from app.models.budget import Budget, BudgetMember
from app.utils.money import get_default_zar_per_eur
from app.utils.time import now_rome

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("")
def get_dashboard(
    budget_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    selected_budget: Budget | None = None
    scoped_vids: set[int] = set()
    scoped_members: set[int] = set()
    if budget_id is not None:
        selected_budget = db.get(Budget, budget_id)
        if selected_budget:
            scoped_vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
            scoped_members = set(
                db.scalars(select(BudgetMember.user_id).where(BudgetMember.budget_id == budget_id))
            )

    veh_stmt = select(Vehicle).where(Vehicle.is_active.is_(True)).order_by(Vehicle.id)
    if budget_id is not None:
        if scoped_vids:
            vehicles = [_serialize_vehicle(db, v) for v in db.scalars(veh_stmt.where(Vehicle.id.in_(scoped_vids)))]
        else:
            vehicles = []
    else:
        vehicles = [_serialize_vehicle(db, v) for v in db.scalars(veh_stmt)]

    active_trip_models = list(
        db.scalars(select(Trip).where(Trip.status == TripStatus.ACTIVE).order_by(Trip.started_at.asc()))
    )
    if budget_id is not None:
        if selected_budget:
            active_trip_models = [
                t
                for t in active_trip_models
                if budget_engine.trip_matches_budget(selected_budget, list(t.segments), scoped_members, scoped_vids)
            ]
        else:
            active_trip_models = []
    active_trips = [serialize_trip(db, t) for t in active_trip_models]

    # Calcolo km personali e lavorativi dell'utente
    my_segments = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.is_unattributed_gap.is_(False),
            )
        )
    )
    if budget_id is not None:
        if selected_budget:
            my_segments = [
                seg
                for seg in my_segments
                if budget_engine.trip_matches_budget(selected_budget, [seg], scoped_members, scoped_vids)
            ]
        else:
            my_segments = []

    my_personal_km = 0
    my_work_km = 0
    work_km_total = 0
    personal_km_total = 0

    for seg in my_segments:
        dist = seg.distance_km or 0
        if seg.trip_type == TripType.WORK:
            work_km_total += dist
            is_pax = db.scalar(
                select(TripPassenger.id).where(
                    TripPassenger.segment_id == seg.id,
                    TripPassenger.user_id == current_user.id,
                )
            )
            if seg.driver_id == current_user.id or is_pax is not None:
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

    my_balance = accounting_engine.get_user_balance_summary(db, current_user.id, budget_id=budget_id)

    recent_seg_trip_ids = select(TripSegment.trip_id).where(
        TripSegment.driver_id == current_user.id,
        TripSegment.status != SegmentStatus.CANCELLED,
    )
    recent_trip_candidates = list(
        db.scalars(
            select(Trip)
            .where(
                or_(Trip.driver_id == current_user.id, Trip.id.in_(recent_seg_trip_ids)),
                Trip.status != TripStatus.CANCELLED,
            )
            .order_by(Trip.started_at.desc())
            .limit(30 if budget_id is not None else 5)
        )
    )
    if budget_id is not None:
        if selected_budget:
            recent_trip_candidates = [
                t
                for t in recent_trip_candidates
                if budget_engine.trip_matches_budget(selected_budget, list(t.segments), scoped_members, scoped_vids)
            ][:5]
        else:
            recent_trip_candidates = []
    recent_trips = [serialize_trip(db, t) for t in recent_trip_candidates]

    entry_stmt = select(AccountingEntry).where(AccountingEntry.user_id == current_user.id)
    if budget_id is not None:
        entry_stmt = entry_stmt.where(AccountingEntry.budget_id == budget_id)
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
            entry_stmt.order_by(AccountingEntry.entry_date.desc(), AccountingEntry.id.desc()).limit(8)
        )
    ]

    # Avvisi operativi
    alerts: list[dict] = []
    forgotten = trip_engine.get_forgotten_trips(db)
    if budget_id is not None:
        forgotten = (
            [
                ft
                for ft in forgotten
                if budget_engine.trip_matches_budget(selected_budget, list(ft.segments), scoped_members, scoped_vids)
            ]
            if selected_budget
            else []
        )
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

    anom_stmt = select(OdometerAnomaly).where(OdometerAnomaly.status == AnomalyStatus.OPEN)
    if budget_id is not None:
        open_anomalies = list(db.scalars(anom_stmt.where(OdometerAnomaly.vehicle_id.in_(scoped_vids)))) if scoped_vids else []
    else:
        open_anomalies = list(db.scalars(anom_stmt))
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

    cyc_stmt = select(RefuelCycle).where(RefuelCycle.status == CycleStatus.ANOMALY)
    if budget_id is not None:
        anomaly_cycles = list(db.scalars(cyc_stmt.where(RefuelCycle.vehicle_id.in_(scoped_vids)))) if scoped_vids else []
    else:
        anomaly_cycles = list(db.scalars(cyc_stmt))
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
    issue_stmt = select(VehicleIssue.id).where(
        VehicleIssue.status.in_([IssueStatus.OPEN, IssueStatus.IN_PROGRESS])
    )
    if budget_id is not None:
        open_issues_count = len(list(db.scalars(issue_stmt.where(VehicleIssue.vehicle_id.in_(scoped_vids))))) if scoped_vids else 0
    else:
        open_issues_count = len(list(db.scalars(issue_stmt)))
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
    vdoc_stmt = select(Vehicle).where(Vehicle.is_active.is_(True))
    vdoc_models = (
        list(db.scalars(vdoc_stmt.where(Vehicle.id.in_(scoped_vids))))
        if budget_id is not None and scoped_vids
        else ([] if budget_id is not None else list(db.scalars(vdoc_stmt)))
    )
    for v_model in vdoc_models:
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

    b_alert_stmt = select(Budget).where(Budget.is_active.is_(True))
    if budget_id is not None:
        b_alert_stmt = b_alert_stmt.where(Budget.id == budget_id)
    for b_model in db.scalars(b_alert_stmt):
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

    for veh_item in vehicles:
        rk = veh_item.get("rental_km")
        if rk and rk.get("status") in ("WARNING", "EXCEEDED"):
            rollover_val = rk.get("rollover_km", 0) or 0
            rollover_note = (
                f" (incluso rollover {'+' if rollover_val > 0 else ''}{rollover_val} km)"
                if rollover_val != 0
                else ""
            )
            if rk["status"] == "EXCEEDED":
                alerts.append(
                    {
                        "kind": "RENTAL_KM_ALERT",
                        "severity": "CRITICAL",
                        "title": f"Soglia km rent superata su {veh_item['name']} (+{rk['excess_km']} km)",
                        "detail": f"Percorsi {rk['driven_km']} km su {rk['allowed_km']} km consentiti{rollover_note}.",
                        "entity_id": veh_item["id"],
                    }
                )
            else:
                alerts.append(
                    {
                        "kind": "RENTAL_KM_ALERT",
                        "severity": "WARNING",
                        "title": f"Soglia km rent al {rk['usage_pct']}% su {veh_item['name']}",
                        "detail": f"Restano {rk['remaining_km']} km su {rk['allowed_km']} km consentiti{rollover_note}.",
                        "entity_id": veh_item["id"],
                    }
                )

    global_summary = None
    if current_user.role == UserRole.ADMIN:
        group = accounting_engine.get_group_balance_summary(db, budget_id=budget_id)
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
            "work_consumed": str(my_balance["work_consumed"]),
            "work_charged_to_user": str(my_balance["work_charged_to_user"]),
            "work_costs_charged_to_users": my_balance["work_costs_charged_to_users"],
            "personal_km": my_personal_km,
            "work_km": my_work_km,
            "recent_trips": recent_trips,
            "recent_entries": recent_entries,
        },
        "alerts": alerts,
        "global_summary": global_summary,
        "currency": {
            "zar_per_eur": str(get_default_zar_per_eur(db)),
            "supported": ["EUR", "ZAR"],
        },
        "charts": {
            "km_split": {
                "work": work_km_total,
                "personal": personal_km_total,
            }
        },
    }
