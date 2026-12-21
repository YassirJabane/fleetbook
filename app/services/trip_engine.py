from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import begin_immediate
from app.models.accounting import AccountingEntry
from app.models.enums import (
    AnomalyStatus,
    CostStatus,
    IssueCategory,
    IssuePriority,
    IssueStatus,
    NotificationSeverity,
    RefuelStatus,
    SegmentStatus,
    TripStatus,
    TripType,
    VehicleStatus,
)
from app.models.refuel import Refuel
from app.models.trip import Convoy, OdometerAnomaly, Trip, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent, VehicleIssue
from app.services import accounting_engine, budget_engine, convoy_engine, fuel_engine
from app.services.audit_engine import log_audit
from app.services.notification_engine import create_notification
from app.utils.time import format_it_dt, now_rome, to_rome


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted((a, b) for a, b in intervals if b > a)
    if not ordered:
        return []
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(target_start: int, target_end: int, covered: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if target_end <= target_start:
        return []
    rem: list[tuple[int, int]] = []
    cur = target_start
    for cov_s, cov_e in covered:
        if cov_e <= cur:
            continue
        if cov_s >= target_end:
            break
        if cov_s > cur:
            rem.append((cur, min(cov_s, target_end)))
        cur = max(cur, cov_e)
        if cur >= target_end:
            break
    if cur < target_end:
        rem.append((cur, target_end))
    return rem


def renumber_vehicle_trips(db: Session, vehicle_id: int) -> int:
    """
    Assegna in modo deterministico il progressivo `trip_number` (1..N) lungo l'intera catena
    di sostituzione (`replaces_vehicle_id`), ordinando i viaggi reali non annullati per
    generazione veicolo nella catena e quindi per chilometraggio (e cronologia a parità).
    """
    from app.services import rental_engine

    chain_ids = rental_engine.get_vehicle_full_chain_ids(db, vehicle_id)
    rank = {vid: idx for idx, vid in enumerate(chain_ids)}
    trips = list(db.scalars(select(Trip).where(Trip.vehicle_id.in_(chain_ids))))
    real_trips: list[Trip] = []
    for t in trips:
        if t.status == TripStatus.CANCELLED or t.is_placeholder:
            t.trip_number = None
        else:
            real_trips.append(t)

    real_trips.sort(
        key=lambda t: (
            rank.get(t.vehicle_id, 0),
            t.start_odometer,
            t.end_odometer if t.end_odometer is not None else t.start_odometer,
            to_rome(t.started_at) or now_rome(),
            t.id,
        )
    )
    for idx, t in enumerate(real_trips, start=1):
        t.trip_number = idx
    db.flush()
    return len(real_trips)


def renumber_all_vehicles_trips(db: Session) -> int:
    """Rinumera i viaggi in ordine chilometrico per tutte le catene di veicoli che hanno viaggi."""
    from app.services import rental_engine

    vids = sorted({int(vid) for vid in db.scalars(select(Trip.vehicle_id).distinct())})
    seen: set[int] = set()
    chains_count = 0
    for vid in vids:
        if vid in seen:
            continue
        chain_ids = rental_engine.get_vehicle_full_chain_ids(db, vid)
        renumber_vehicle_trips(db, vid)
        seen.update(chain_ids)
        chains_count += 1
    return chains_count


def reconcile_vehicle_anomalies(
    db: Session,
    vehicle_id: int,
    actor_id: int | None = None,
) -> dict[str, int]:
    """
    Verifica le anomalie chilometriche aperte e gli eventuali placeholder sul veicolo:
    - Se un'anomalia OPEN è già coperta al 100% da viaggi reali, la chiude come RECONSTRUCTED e annulla il placeholder.
    - Se è coperta parzialmente in modo contiguo, riduce il gap residuo all'intervallo scoperto.
    - Annulla eventuali placeholder duplicati ancora attivi su anomalie già chiuse/archiviate.
    """
    real_rows = db.execute(
        select(TripSegment)
        .join(Trip, TripSegment.trip_id == Trip.id)
        .where(
            TripSegment.vehicle_id == vehicle_id,
            TripSegment.status != SegmentStatus.CANCELLED,
            Trip.status != TripStatus.CANCELLED,
            TripSegment.is_unattributed_gap.is_(False),
            TripSegment.end_odometer.is_not(None),
        )
    ).scalars().all()
    covered = _merge_intervals(
        [(s.start_odometer, s.end_odometer) for s in real_rows if s.end_odometer is not None and s.end_odometer > s.start_odometer]
    )

    resolved_open = 0
    shrunk_open = 0
    cleaned_placeholders = 0
    now = now_rome()

    anomalies = list(db.scalars(select(OdometerAnomaly).where(OdometerAnomaly.vehicle_id == vehicle_id)))
    for anom in anomalies:
        ph_seg = db.get(TripSegment, anom.placeholder_segment_id) if anom.placeholder_segment_id else None
        ph_trip = db.get(Trip, anom.placeholder_trip_id) if anom.placeholder_trip_id else None

        if anom.status == AnomalyStatus.OPEN:
            uncovered = _subtract_intervals(anom.expected_odometer, anom.actual_odometer, covered)
            if not uncovered:
                anom.status = AnomalyStatus.RECONSTRUCTED
                anom.resolved_by_id = actor_id
                anom.resolved_at = now
                anom.resolution_notes = "Coperto automaticamente da viaggi registrati"
                if ph_seg and ph_seg.status != SegmentStatus.CANCELLED:
                    ph_seg.status = SegmentStatus.CANCELLED
                    ph_seg.cost_status = CostStatus.CANCELLED
                    cleaned_placeholders += 1
                if ph_trip and ph_trip.status != TripStatus.CANCELLED:
                    ph_trip.status = TripStatus.CANCELLED
                    ph_trip.cancelled_at = now
                    ph_trip.cancelled_by_id = actor_id
                    ph_trip.cancel_reason = "Gap coperto automaticamente da viaggi registrati"
                    ph_trip.trip_number = None
                resolved_open += 1
            elif len(uncovered) == 1:
                rem_s, rem_e = uncovered[0]
                if rem_s != anom.expected_odometer or rem_e != anom.actual_odometer:
                    anom.expected_odometer = rem_s
                    anom.actual_odometer = rem_e
                    anom.gap_km = rem_e - rem_s
                    if ph_seg:
                        ph_seg.start_odometer = rem_s
                        ph_seg.end_odometer = rem_e
                        ph_seg.distance_km = rem_e - rem_s
                    if ph_trip:
                        ph_trip.start_odometer = rem_s
                        ph_trip.end_odometer = rem_e
                    shrunk_open += 1
        else:
            if anom.status == AnomalyStatus.DISMISSED:
                changed = False
                if ph_seg and ph_seg.is_unattributed_gap and ph_seg.status != SegmentStatus.CANCELLED:
                    ph_seg.status = SegmentStatus.CANCELLED
                    ph_seg.cost_status = CostStatus.CANCELLED
                    changed = True
                if ph_trip and ph_trip.is_placeholder and ph_trip.status != TripStatus.CANCELLED:
                    ph_trip.status = TripStatus.CANCELLED
                    ph_trip.cancelled_at = now
                    ph_trip.cancelled_by_id = actor_id
                    ph_trip.cancel_reason = "Anomalia archiviata: placeholder annullato in riconciliazione"
                    ph_trip.trip_number = None
                    changed = True
                if changed:
                    cleaned_placeholders += 1
            elif ph_seg and ph_seg.is_unattributed_gap and ph_seg.status != SegmentStatus.CANCELLED:
                uncovered = _subtract_intervals(ph_seg.start_odometer, ph_seg.end_odometer or ph_seg.start_odometer, covered)
                if len(uncovered) == 0 or (
                    ph_seg.end_odometer is not None
                    and sum(b - a for a, b in uncovered) < (ph_seg.end_odometer - ph_seg.start_odometer)
                ):
                    ph_seg.status = SegmentStatus.CANCELLED
                    ph_seg.cost_status = CostStatus.CANCELLED
                    if ph_trip and ph_trip.is_placeholder and ph_trip.status != TripStatus.CANCELLED:
                        ph_trip.status = TripStatus.CANCELLED
                        ph_trip.cancelled_at = now
                        ph_trip.cancelled_by_id = actor_id
                        ph_trip.cancel_reason = "Placeholder ridondante rimosso in riconciliazione"
                        ph_trip.trip_number = None
                    cleaned_placeholders += 1

    db.flush()
    return {
        "resolved_open": resolved_open,
        "shrunk_open": shrunk_open,
        "cleaned_placeholders": cleaned_placeholders,
    }


def _validate_active_driver(db: Session, driver_id: int) -> User:
    user = db.get(User, driver_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Guidatore selezionato non valido o disattivato",
        )
    return user


def _sync_trip_primary_driver(trip: Trip) -> None:
    """Allinea trip.driver_id al guidatore del primo segmento attivo/non annullato."""
    ordered = sorted(
        (s for s in trip.segments if s.status != SegmentStatus.CANCELLED),
        key=lambda s: (s.segment_index, s.id or 0),
    )
    for s in ordered:
        if s.driver_id is not None:
            trip.driver_id = s.driver_id
            return


def _is_trip_driver_or_admin(trip: Trip, actor: User) -> bool:
    if actor.role.value == "admin":
        return True
    if trip.driver_id == actor.id:
        return True
    return any(
        s.status != SegmentStatus.CANCELLED and s.driver_id == actor.id
        for s in trip.segments
    )


def _attach_passengers(db: Session, segment_id: int, passenger_ids: list[int], driver_id: int | None) -> None:
    unique_ids = sorted({int(uid) for uid in passenger_ids if int(uid) != driver_id})
    for uid in unique_ids:
        user = db.get(User, uid)
        if not user or not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Passeggero #{uid} non valido o disattivato",
            )
        db.add(TripPassenger(segment_id=segment_id, user_id=uid))
    db.flush()


def start_trip(
    db: Session,
    *,
    vehicle_id: int,
    driver: User,
    actor: User | None = None,
    start_odometer: int,
    trip_type: TripType,
    destination: str,
    origin: str = "Sede",
    passenger_ids: list[int] | None = None,
    start_photo_id: int | None = None,
    budget_id: int | None = None,
    notes: str | None = None,
    convoy_id: int | None = None,
    create_convoy: bool = False,
    convoy_name: str | None = None,
) -> tuple[Trip, OdometerAnomaly | None]:
    eff_actor = actor or driver
    if trip_type == TripType.UNATTRIBUTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tipologia viaggio non consentita per l'avvio ordinario",
        )
    # Il blocco precedente rifiuta già UNATTRIBUTED; i convogli supportano sia WORK sia PERSONAL.
    if not destination or not destination.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Destinazione obbligatoria")

    begin_immediate(db)

    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle or not vehicle.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")
    budget_engine.validate_active_budget(db, budget_id)
    if convoy_id is not None and not db.get(Convoy, convoy_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Convoglio selezionato non trovato")

    if vehicle.status != VehicleStatus.AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Veicolo non disponibile (stato attuale: {vehicle.status.value})",
        )

    existing_active = db.scalar(
        select(Trip).where(Trip.vehicle_id == vehicle_id, Trip.status == TripStatus.ACTIVE)
    )
    if existing_active is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esiste già un viaggio attivo su questo veicolo",
        )

    if start_odometer < vehicle.current_odometer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Il chilometraggio iniziale ({start_odometer} km) non può essere inferiore all'ultimo registrato ({vehicle.current_odometer} km)",
        )

    now = now_rome()
    anomaly: OdometerAnomaly | None = None

    # Discrepanza chilometrica: crea segmento placeholder non attribuito e notifica admin
    if start_odometer > vehicle.current_odometer:
        gap_km = start_odometer - vehicle.current_odometer
        placeholder_trip = Trip(
            vehicle_id=vehicle_id,
            driver_id=None,
            status=TripStatus.COMPLETED,
            is_placeholder=True,
            started_at=now,
            ended_at=now,
            start_odometer=vehicle.current_odometer,
            end_odometer=start_odometer,
            notes="Viaggio placeholder generato automaticamente per discrepanza chilometrica",
        )
        db.add(placeholder_trip)
        db.flush()

        placeholder_seg = TripSegment(
            trip_id=placeholder_trip.id,
            vehicle_id=vehicle_id,
            segment_index=1,
            driver_id=None,
            trip_type=TripType.UNATTRIBUTED,
            origin="Chilometraggio registrato precedente",
            destination="Chilometri mancanti da ricostruire",
            start_odometer=vehicle.current_odometer,
            end_odometer=start_odometer,
            distance_km=gap_km,
            started_at=now,
            ended_at=now,
            status=SegmentStatus.COMPLETED,
            is_unattributed_gap=True,
            cost_status=CostStatus.PROVISIONAL,
        )
        db.add(placeholder_seg)
        db.flush()

        anomaly = OdometerAnomaly(
            vehicle_id=vehicle_id,
            reported_by_id=eff_actor.id,
            expected_odometer=vehicle.current_odometer,
            actual_odometer=start_odometer,
            gap_km=gap_km,
            placeholder_trip_id=placeholder_trip.id,
            placeholder_segment_id=placeholder_seg.id,
            status=AnomalyStatus.OPEN,
        )
        db.add(anomaly)
        db.flush()

        db.add(
            VehicleEvent(
                vehicle_id=vehicle_id,
                event_type="ODOMETER_ANOMALY",
                description=(
                    f"Discrepanza di {gap_km} km rilevata all'avvio viaggio "
                    f"({vehicle.current_odometer} -> {start_odometer} km)"
                ),
                odometer=start_odometer,
                user_id=eff_actor.id,
            )
        )
        create_notification(
            db,
            target_role="admin",
            severity=NotificationSeverity.WARNING,
            title=f"Discrepanza chilometrica su {vehicle.name}",
            message=f"Mancano {gap_km} km ({vehicle.current_odometer} -> {start_odometer} km). Richiesta ricostruzione amministrativa.",
            entity_type="odometer_anomaly",
            entity_id=anomaly.id,
            notify_telegram=True,
        )
        vehicle.current_odometer = start_odometer

    trip = Trip(
        vehicle_id=vehicle_id,
        driver_id=driver.id,
        status=TripStatus.ACTIVE,
        is_placeholder=False,
        started_at=now,
        start_odometer=start_odometer,
        start_photo_id=start_photo_id,
        notes=notes,
    )
    db.add(trip)

    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Veicolo già prenotato da un altro utente in questo istante",
        ) from exc

    eff_convoy_id = convoy_id
    if create_convoy and eff_convoy_id is None:
        c_name = (convoy_name or destination).strip()
        new_convoy = Convoy(
            name=c_name,
            destination=destination.strip(),
            notes=notes,
            created_by_id=eff_actor.id,
        )
        db.add(new_convoy)
        db.flush()
        eff_convoy_id = new_convoy.id

    seg_budget_id = budget_id if budget_id is not None else vehicle.budget_id
    seg = TripSegment(
        trip_id=trip.id,
        vehicle_id=vehicle_id,
        segment_index=1,
        driver_id=driver.id,
        trip_type=trip_type,
        origin=origin.strip() or "Sede",
        destination=destination.strip(),
        start_odometer=start_odometer,
        started_at=now,
        start_photo_id=start_photo_id,
        status=SegmentStatus.ACTIVE,
        is_unattributed_gap=False,
        convoy_id=eff_convoy_id,
        budget_id=seg_budget_id,
        cost_status=CostStatus.PROVISIONAL,
        notes=notes,
    )
    db.add(seg)
    db.flush()

    _attach_passengers(db, seg.id, passenger_ids or [], driver.id)
    if eff_convoy_id is not None:
        convoy_engine.recalculate_convoy_vehicles(
            db, [eff_convoy_id], actor_id=eff_actor.id, exclude_vehicle_id=vehicle_id
        )

    renumber_vehicle_trips(db, vehicle_id)
    vehicle.status = VehicleStatus.IN_USE
    db.add(
        VehicleEvent(
            vehicle_id=vehicle_id,
            event_type="TRIP_STARTED",
            description=f"Viaggio #{trip.id} avviato (guidatore {driver.full_name}) verso {destination.strip()}",
            odometer=start_odometer,
            user_id=eff_actor.id,
        )
    )
    log_audit(
        db,
        user_id=eff_actor.id,
        action="TRIP_STARTED",
        entity_type="trip",
        entity_id=trip.id,
        after={
            "vehicle_id": vehicle_id,
            "driver_id": driver.id,
            "start_odometer": start_odometer,
            "trip_type": trip_type.value,
            "destination": destination.strip(),
            "anomaly_id": anomaly.id if anomaly else None,
        },
    )

    db.commit()
    db.refresh(trip)
    if anomaly:
        db.refresh(anomaly)
    return trip, anomaly


def add_intermediate_stop(
    db: Session,
    *,
    trip_id: int,
    actor: User,
    current_odometer: int,
    next_destination: str,
    next_trip_type: TripType,
    next_driver_id: int | None = None,
    next_passenger_ids: list[int] | None = None,
    photo_id: int | None = None,
    budget_id: int | None = None,
    notes: str | None = None,
    convoy_id: int | None = None,
) -> tuple[Trip, TripSegment, TripSegment]:
    """
    TAPPA / CAMBIO GUIDATORE O PASSEGGERI:
    Chiude il segmento corrente e apre immediatamente il successivo nella stessa transazione,
    consentendo la variazione di guidatore, passeggeri, destinazione e tipologia.
    """
    if next_trip_type == TripType.UNATTRIBUTED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tipologia non valida")
    # Il blocco precedente rifiuta già UNATTRIBUTED; i convogli supportano sia WORK sia PERSONAL.
    if not next_destination or not next_destination.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Destinazione successiva obbligatoria")

    begin_immediate(db)
    budget_engine.validate_active_budget(db, budget_id)
    if convoy_id is not None and not db.get(Convoy, convoy_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Convoglio selezionato non trovato")
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status != TripStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Il viaggio non è attivo")

    active_seg = db.scalar(
        select(TripSegment).where(TripSegment.trip_id == trip.id, TripSegment.status == SegmentStatus.ACTIVE)
    )
    if not active_seg:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Nessun segmento attivo da chiudere")
    if current_odometer < active_seg.start_odometer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"I km attuali ({current_odometer}) non possono essere inferiori all'inizio del segmento ({active_seg.start_odometer})",
        )

    now = now_rome()
    active_seg.end_odometer = current_odometer
    active_seg.distance_km = current_odometer - active_seg.start_odometer
    active_seg.ended_at = now
    active_seg.end_photo_id = photo_id
    active_seg.status = SegmentStatus.COMPLETED

    vehicle = db.get(Vehicle, trip.vehicle_id)
    if next_driver_id is not None:
        eff_next_driver_id = _validate_active_driver(db, next_driver_id).id
    else:
        eff_next_driver_id = active_seg.driver_id if active_seg.driver_id is not None else trip.driver_id
    next_seg_budget_id = budget_id if budget_id is not None else (vehicle.budget_id if vehicle else None)
    next_seg = TripSegment(
        trip_id=trip.id,
        vehicle_id=trip.vehicle_id,
        segment_index=active_seg.segment_index + 1,
        driver_id=eff_next_driver_id,
        trip_type=next_trip_type,
        origin=active_seg.destination,
        destination=next_destination.strip(),
        start_odometer=current_odometer,
        started_at=now,
        start_photo_id=photo_id,
        status=SegmentStatus.ACTIVE,
        is_unattributed_gap=False,
        convoy_id=convoy_id,
        budget_id=next_seg_budget_id,
        cost_status=CostStatus.PROVISIONAL,
        notes=notes,
    )
    db.add(next_seg)
    db.flush()

    _attach_passengers(db, next_seg.id, next_passenger_ids or [], eff_next_driver_id)

    if vehicle and current_odometer > vehicle.current_odometer:
        vehicle.current_odometer = current_odometer

    fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=actor.id)
    affected_cids = {cid for cid in (active_seg.convoy_id, next_seg.convoy_id) if cid is not None}
    if affected_cids:
        convoy_engine.recalculate_convoy_vehicles(
            db, affected_cids, actor_id=actor.id, exclude_vehicle_id=trip.vehicle_id
        )

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_STOP_ADDED",
        entity_type="trip",
        entity_id=trip.id,
        after={
            "closed_segment_id": active_seg.id,
            "new_segment_id": next_seg.id,
            "odometer": current_odometer,
            "next_destination": next_destination.strip(),
            "next_trip_type": next_trip_type.value,
            "next_driver_id": eff_next_driver_id,
        },
    )
    db.commit()
    db.refresh(trip)
    db.refresh(active_seg)
    db.refresh(next_seg)
    return trip, active_seg, next_seg


def end_trip(
    db: Session,
    *,
    trip_id: int,
    actor: User,
    end_odometer: int,
    end_photo_id: int | None = None,
    notes: str | None = None,
    issue_category: IssueCategory | None = None,
    issue_description: str | None = None,
    issue_priority: IssuePriority = IssuePriority.MEDIUM,
) -> Trip:
    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status != TripStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Il viaggio è già terminato o annullato")

    active_seg = db.scalar(
        select(TripSegment).where(TripSegment.trip_id == trip.id, TripSegment.status == SegmentStatus.ACTIVE)
    )
    if not active_seg:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Nessun segmento attivo trovato")
    if end_odometer < active_seg.start_odometer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"I km finali ({end_odometer}) non possono essere inferiori ai km iniziali del segmento ({active_seg.start_odometer})",
        )

    now = now_rome()
    active_seg.end_odometer = end_odometer
    active_seg.distance_km = end_odometer - active_seg.start_odometer
    active_seg.ended_at = now
    active_seg.end_photo_id = end_photo_id
    active_seg.status = SegmentStatus.COMPLETED

    trip.end_odometer = end_odometer
    trip.ended_at = now
    trip.end_photo_id = end_photo_id
    trip.status = TripStatus.COMPLETED
    if notes:
        trip.notes = f"{trip.notes}\n{notes}".strip() if trip.notes else notes

    vehicle = db.get(Vehicle, trip.vehicle_id)
    assert vehicle is not None
    vehicle.current_odometer = max(vehicle.current_odometer, end_odometer)
    vehicle.status = VehicleStatus.AVAILABLE

    db.add(
        VehicleEvent(
            vehicle_id=vehicle.id,
            event_type="TRIP_ENDED",
            description=f"Viaggio #{trip.id} concluso a {end_odometer} km",
            odometer=end_odometer,
            user_id=actor.id,
        )
    )

    if issue_category is not None and issue_description and issue_description.strip():
        issue = VehicleIssue(
            vehicle_id=vehicle.id,
            reported_by_id=actor.id,
            category=issue_category,
            priority=issue_priority,
            status=IssueStatus.OPEN,
            description=issue_description.strip(),
            photo_id=end_photo_id,
        )
        db.add(issue)
        db.flush()
        create_notification(
            db,
            target_role="admin",
            severity=NotificationSeverity.WARNING,
            title=f"Segnalazione su {vehicle.name} a fine viaggio",
            message=issue_description.strip(),
            entity_type="vehicle_issue",
            entity_id=issue.id,
            notify_telegram=True,
        )

    reconcile_vehicle_anomalies(db, vehicle.id, actor_id=actor.id)
    renumber_vehicle_trips(db, vehicle.id)
    fuel_engine.recalculate_vehicle_cycles(db, vehicle.id, actor_id=actor.id)
    convoy_ids = {s.convoy_id for s in trip.segments if s.convoy_id is not None}
    if convoy_ids:
        convoy_engine.recalculate_convoy_vehicles(
            db, convoy_ids, actor_id=actor.id, exclude_vehicle_id=vehicle.id
        )

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_ENDED",
        entity_type="trip",
        entity_id=trip.id,
        after={"end_odometer": end_odometer, "total_km": end_odometer - trip.start_odometer},
    )
    db.commit()
    db.refresh(trip)
    return trip


def cancel_trip(
    db: Session,
    *,
    trip_id: int,
    actor: User,
    reason: str,
) -> Trip:
    if not reason or len(reason.strip()) < 3:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Motivazione annullamento obbligatoria")

    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status == TripStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Viaggio già annullato")
    if not _is_trip_driver_or_admin(trip, actor):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato ad annullare questo viaggio")

    was_active = trip.status == TripStatus.ACTIVE
    prev_status = trip.status.value

    trip.status = TripStatus.CANCELLED
    trip.cancelled_at = now_rome()
    trip.cancelled_by_id = actor.id
    trip.cancel_reason = reason.strip()

    affected_cids = {s.convoy_id for s in trip.segments if s.convoy_id is not None}
    other_convoy_vids: set[int] = set()
    if affected_cids:
        for cs in db.scalars(select(TripSegment).where(TripSegment.convoy_id.in_(list(affected_cids)))):
            if cs.vehicle_id != trip.vehicle_id:
                other_convoy_vids.add(cs.vehicle_id)

    for seg in trip.segments:
        seg.status = SegmentStatus.CANCELLED
        seg.cost_status = CostStatus.CANCELLED
        seg.convoy_id = None
    db.flush()
    for cid in affected_cids:
        convoy_engine.cleanup_empty_convoy(db, cid)

    accounting_engine.reverse_trip_entries(
        db, trip.id, actor_id=actor.id, reason=f"Annullamento viaggio #{trip.id}: {reason.strip()}"
    )

    vehicle = db.get(Vehicle, trip.vehicle_id)
    if vehicle and was_active:
        vehicle.status = VehicleStatus.AVAILABLE
        db.add(
            VehicleEvent(
                vehicle_id=vehicle.id,
                event_type="TRIP_CANCELLED",
                description=f"Viaggio #{trip.id} annullato ({reason.strip()})",
                odometer=vehicle.current_odometer,
                user_id=actor.id,
            )
        )

    renumber_vehicle_trips(db, trip.vehicle_id)
    fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=actor.id)
    for ovid in sorted(other_convoy_vids):
        fuel_engine.recalculate_vehicle_cycles(db, ovid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_CANCELLED",
        entity_type="trip",
        entity_id=trip.id,
        before={"status": prev_status},
        after={"status": TripStatus.CANCELLED.value},
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(trip)
    return trip


def force_close_trip(
    db: Session,
    *,
    trip_id: int,
    admin_user: User,
    end_odometer: int,
    reason: str,
) -> Trip:
    """Chiusura amministrativa obbligatoriamente motivata per viaggi dimenticati aperti."""
    if not reason or len(reason.strip()) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Motivazione obbligatoria per chiusura amministrativa",
        )

    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status != TripStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Il viaggio non è attivo")

    active_seg = db.scalar(
        select(TripSegment).where(TripSegment.trip_id == trip.id, TripSegment.status == SegmentStatus.ACTIVE)
    )
    if active_seg and end_odometer < active_seg.start_odometer:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chilometraggio finale inferiore a quello iniziale del segmento attivo",
        )

    now = now_rome()
    if active_seg:
        active_seg.end_odometer = end_odometer
        active_seg.distance_km = end_odometer - active_seg.start_odometer
        active_seg.ended_at = now
        active_seg.status = SegmentStatus.COMPLETED

    trip.end_odometer = end_odometer
    trip.ended_at = now
    trip.status = TripStatus.FORCE_CLOSED
    trip.force_closed_by_id = admin_user.id
    trip.force_close_reason = reason.strip()

    vehicle = db.get(Vehicle, trip.vehicle_id)
    if vehicle:
        vehicle.current_odometer = max(vehicle.current_odometer, end_odometer)
        vehicle.status = VehicleStatus.AVAILABLE
        db.add(
            VehicleEvent(
                vehicle_id=vehicle.id,
                event_type="TRIP_FORCE_CLOSED",
                description=f"Viaggio #{trip.id} chiuso d'ufficio da {admin_user.full_name}: {reason.strip()}",
                odometer=end_odometer,
                user_id=admin_user.id,
            )
        )

    reconcile_vehicle_anomalies(db, trip.vehicle_id, actor_id=admin_user.id)
    renumber_vehicle_trips(db, trip.vehicle_id)
    fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=admin_user.id)
    convoy_ids = {s.convoy_id for s in trip.segments if s.convoy_id is not None}
    if convoy_ids:
        convoy_engine.recalculate_convoy_vehicles(
            db, convoy_ids, actor_id=admin_user.id, exclude_vehicle_id=trip.vehicle_id
        )

    log_audit(
        db,
        user_id=admin_user.id,
        action="TRIP_FORCE_CLOSED",
        entity_type="trip",
        entity_id=trip.id,
        after={"status": TripStatus.FORCE_CLOSED.value, "end_odometer": end_odometer},
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(trip)
    return trip


def reconstruct_odometer_anomaly(
    db: Session,
    *,
    anomaly_id: int,
    admin_user: User,
    driver_id: int | None,
    trip_type: TripType,
    destination: str,
    passenger_ids: list[int] | None,
    resolution_notes: str,
    dismiss: bool = False,
) -> OdometerAnomaly:
    """Consente all'amministratore di ricostruire o archiviare un'anomalia chilometrica."""
    if not resolution_notes or len(resolution_notes.strip()) < 3:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Note di ricostruzione obbligatorie")

    begin_immediate(db)
    anomaly = db.get(OdometerAnomaly, anomaly_id)
    if not anomaly:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Anomalia non trovata")
    if anomaly.status != AnomalyStatus.OPEN:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Anomalia già gestita")

    seg = db.get(TripSegment, anomaly.placeholder_segment_id) if anomaly.placeholder_segment_id else None
    trip = db.get(Trip, anomaly.placeholder_trip_id) if anomaly.placeholder_trip_id else None

    if dismiss:
        now = now_rome()
        anomaly.status = AnomalyStatus.DISMISSED
        anomaly.resolved_by_id = admin_user.id
        anomaly.resolved_at = now
        anomaly.resolution_notes = resolution_notes.strip()
        if trip and trip.is_placeholder and trip.status != TripStatus.CANCELLED:
            trip.status = TripStatus.CANCELLED
            trip.cancelled_at = now
            trip.cancelled_by_id = admin_user.id
            trip.cancel_reason = f"Anomalia archiviata: {resolution_notes.strip()}"
            trip.trip_number = None
        if seg and seg.is_unattributed_gap and seg.status != SegmentStatus.CANCELLED:
            seg.status = SegmentStatus.CANCELLED
            seg.cost_status = CostStatus.CANCELLED
            seg.notes = f"Anomalia archiviata: {resolution_notes.strip()}"
        db.flush()
        vehicle = db.get(Vehicle, anomaly.vehicle_id)
        if vehicle:
            _recompute_vehicle_odometer(db, vehicle)
        fuel_engine.recalculate_vehicle_cycles(db, anomaly.vehicle_id, actor_id=admin_user.id)
    else:
        if driver_id is None or trip_type == TripType.UNATTRIBUTED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Per ricostruire il segmento è necessario indicare guidatore e tipologia (WORK/PERSONAL)",
            )
        driver = db.get(User, driver_id)
        if not driver:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Guidatore non trovato")

        if trip:
            trip.driver_id = driver_id
            trip.is_placeholder = False
            trip.notes = f"Ricostruito da amministratore: {resolution_notes.strip()}"
        if seg:
            seg.driver_id = driver_id
            seg.trip_type = trip_type
            seg.destination = destination.strip() or "Ricostruzione amministrativa"
            seg.is_unattributed_gap = False
            seg.notes = resolution_notes.strip()
            _attach_passengers(db, seg.id, passenger_ids or [], driver_id)

        anomaly.status = AnomalyStatus.RECONSTRUCTED
        anomaly.resolved_by_id = admin_user.id
        anomaly.resolved_at = now_rome()
        anomaly.resolution_notes = resolution_notes.strip()

        fuel_engine.recalculate_vehicle_cycles(db, anomaly.vehicle_id, actor_id=admin_user.id)

    renumber_vehicle_trips(db, anomaly.vehicle_id)
    log_audit(
        db,
        user_id=admin_user.id,
        action="ANOMALY_RESOLVED",
        entity_type="odometer_anomaly",
        entity_id=anomaly.id,
        after={
            "status": anomaly.status.value,
            "driver_id": driver_id,
            "trip_type": trip_type.value if not dismiss else None,
        },
        reason=resolution_notes.strip(),
    )
    db.commit()
    db.refresh(anomaly)
    return anomaly


def get_forgotten_trips(db: Session) -> list[Trip]:
    hours = get_settings().forgotten_trip_hours
    cutoff = now_rome() - timedelta(hours=hours)
    active_trips = list(
        db.scalars(select(Trip).where(Trip.status == TripStatus.ACTIVE).order_by(Trip.started_at.asc()))
    )
    forgotten: list[Trip] = []
    for t in active_trips:
        started = t.started_at
        if started.tzinfo is None:
            from app.utils.time import ROME_TZ
            started = started.replace(tzinfo=ROME_TZ)
        if started <= cutoff:
            forgotten.append(t)
    return forgotten


def notify_forgotten_trips(db: Session, actor_id: int | None = None) -> int:
    forgotten = get_forgotten_trips(db)
    for t in forgotten:
        create_notification(
            db,
            target_role="admin",
            severity=NotificationSeverity.CRITICAL,
            title=f"Viaggio #{t.id} aperto da oltre {get_settings().forgotten_trip_hours} ore",
            message=f"Veicolo #{t.vehicle_id}, avviato il {t.started_at.strftime('%d/%m/%Y %H:%M')}. Verificare con il guidatore.",
            entity_type="trip",
            entity_id=t.id,
            notify_telegram=True,
        )
    if forgotten:
        log_audit(
            db,
            user_id=actor_id,
            action="FORGOTTEN_TRIPS_NOTIFIED",
            entity_type="trip",
            after={"count": len(forgotten), "trip_ids": [t.id for t in forgotten]},
        )
        db.commit()
    return len(forgotten)


def create_retroactive_trip(
    db: Session,
    *,
    vehicle_id: int,
    driver: User,
    actor: User,
    segments_data: list[dict],
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    start_photo_id: int | None = None,
    end_photo_id: int | None = None,
    notes: str | None = None,
) -> tuple[Trip, OdometerAnomaly | None]:
    """
    Registra un viaggio già effettuato a posteriori (anche multi-segmento):
    - Valida continuità e non sovrapposizione chilometrica con viaggi esistenti.
    - Gestisce eventuali discrepanze oltre l'ultimo chilometraggio noto tramite anomalia placeholder.
    - Ricalcola i cicli Full-to-Full e sincronizza il ledger contabile.
    """
    if not segments_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Almeno un segmento richiesto")

    start_dt = to_rome(started_at) if started_at else now_rome()
    assert start_dt is not None
    end_dt = to_rome(ended_at) if ended_at else start_dt
    assert end_dt is not None
    if end_dt < start_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La data/ora di fine viaggio non può precedere quella di inizio",
        )

    for idx, s in enumerate(segments_data):
        if s["trip_type"] == TripType.UNATTRIBUTED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tipologia segmento non consentita")
        if not s["destination"] or not str(s["destination"]).strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Destinazione obbligatoria in ogni segmento")
        if s["end_odometer"] < s["start_odometer"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Segmento {idx + 1}: i km finali non possono essere inferiori ai km iniziali",
            )
        if idx > 0 and s["start_odometer"] != segments_data[idx - 1]["end_odometer"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Segmento {idx + 1}: i km iniziali ({s['start_odometer']}) devono coincidere con i km finali del segmento precedente ({segments_data[idx - 1]['end_odometer']})",
            )
        budget_engine.validate_active_budget(db, s.get("budget_id"))

    first_start = int(segments_data[0]["start_odometer"])
    last_end = int(segments_data[-1]["end_odometer"])

    begin_immediate(db)

    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    if not driver.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Il guidatore selezionato è disattivato")

    # Verifica sovrapposizione stretta con segmenti reali non annullati già registrati sul veicolo
    existing_rows = db.execute(
        select(TripSegment, Trip)
        .join(Trip, TripSegment.trip_id == Trip.id)
        .where(
            TripSegment.vehicle_id == vehicle_id,
            TripSegment.status != SegmentStatus.CANCELLED,
            Trip.status != TripStatus.CANCELLED,
            TripSegment.is_unattributed_gap.is_(False),
            TripSegment.end_odometer.is_not(None),
        )
    ).all()
    for ex, ex_trip in existing_rows:
        assert ex.end_odometer is not None
        if first_start < ex.end_odometer and ex.start_odometer < last_end:
            trip_ref = ex_trip.trip_number or ex_trip.id
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Intervallo chilometrico ({first_start}-{last_end} km) sovrapposto al Viaggio #{trip_ref} "
                    f"({ex.origin} → {ex.destination}, {format_it_dt(ex.started_at)}, "
                    f"{ex.start_odometer}-{ex.end_odometer} km, seg. #{ex.id})"
                ),
            )

    anomaly: OdometerAnomaly | None = None
    if last_end > vehicle.current_odometer:
        active_trip = db.scalar(
            select(Trip).where(Trip.vehicle_id == vehicle_id, Trip.status == TripStatus.ACTIVE)
        )
        if active_trip is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Esiste un viaggio attivo su questo veicolo: concludilo prima di registrare km successivi",
            )
        if first_start > vehicle.current_odometer:
            gap_km = first_start - vehicle.current_odometer
            placeholder_trip = Trip(
                vehicle_id=vehicle_id,
                driver_id=None,
                status=TripStatus.COMPLETED,
                is_placeholder=True,
                started_at=start_dt,
                ended_at=start_dt,
                start_odometer=vehicle.current_odometer,
                end_odometer=first_start,
                notes="Placeholder generato da inserimento viaggio a posteriori con discrepanza km",
            )
            db.add(placeholder_trip)
            db.flush()

            placeholder_seg = TripSegment(
                trip_id=placeholder_trip.id,
                vehicle_id=vehicle_id,
                segment_index=1,
                driver_id=None,
                trip_type=TripType.UNATTRIBUTED,
                origin="Chilometraggio registrato precedente",
                destination="Chilometri mancanti da ricostruire",
                start_odometer=vehicle.current_odometer,
                end_odometer=first_start,
                distance_km=gap_km,
                started_at=start_dt,
                ended_at=start_dt,
                status=SegmentStatus.COMPLETED,
                is_unattributed_gap=True,
                cost_status=CostStatus.PROVISIONAL,
            )
            db.add(placeholder_seg)
            db.flush()

            anomaly = OdometerAnomaly(
                vehicle_id=vehicle_id,
                reported_by_id=actor.id,
                expected_odometer=vehicle.current_odometer,
                actual_odometer=first_start,
                gap_km=gap_km,
                placeholder_trip_id=placeholder_trip.id,
                placeholder_segment_id=placeholder_seg.id,
                status=AnomalyStatus.OPEN,
            )
            db.add(anomaly)
            db.flush()

            create_notification(
                db,
                target_role="admin",
                severity=NotificationSeverity.WARNING,
                title=f"Discrepanza chilometrica su {vehicle.name}",
                message=f"Mancano {gap_km} km ({vehicle.current_odometer} -> {first_start} km) prima di un viaggio a posteriori.",
                entity_type="odometer_anomaly",
                entity_id=anomaly.id,
                notify_telegram=True,
            )

        vehicle.current_odometer = last_end

    trip = Trip(
        vehicle_id=vehicle_id,
        driver_id=driver.id,
        status=TripStatus.COMPLETED,
        is_placeholder=False,
        started_at=start_dt,
        ended_at=end_dt,
        start_odometer=first_start,
        end_odometer=last_end,
        start_photo_id=start_photo_id,
        end_photo_id=end_photo_id,
        notes=notes,
    )
    db.add(trip)
    db.flush()

    for idx, s in enumerate(segments_data, start=1):
        raw_seg_drv = s.get("driver_id")
        if raw_seg_drv is not None and int(raw_seg_drv) != driver.id:
            seg_driver_id = _validate_active_driver(db, int(raw_seg_drv)).id
        else:
            seg_driver_id = driver.id
        seg = TripSegment(
            trip_id=trip.id,
            vehicle_id=vehicle_id,
            segment_index=idx,
            driver_id=seg_driver_id,
            trip_type=s["trip_type"],
            origin=str(s["origin"]).strip() or "Sede",
            destination=str(s["destination"]).strip(),
            start_odometer=int(s["start_odometer"]),
            end_odometer=int(s["end_odometer"]),
            distance_km=int(s["end_odometer"]) - int(s["start_odometer"]),
            started_at=start_dt,
            ended_at=end_dt,
            start_photo_id=start_photo_id if idx == 1 else None,
            end_photo_id=end_photo_id if idx == len(segments_data) else None,
            status=SegmentStatus.COMPLETED,
            is_unattributed_gap=False,
            convoy_id=s.get("convoy_id"),
            budget_id=s.get("budget_id") if s.get("budget_id") is not None else vehicle.budget_id,
            cost_status=CostStatus.PROVISIONAL,
            notes=s.get("notes"),
        )
        db.add(seg)
        db.flush()
        _attach_passengers(db, seg.id, s.get("passenger_ids") or [], seg_driver_id)

    db.flush()
    _sync_trip_primary_driver(trip)

    db.add(
        VehicleEvent(
            vehicle_id=vehicle_id,
            event_type="RETROACTIVE_TRIP_RECORDED",
            description=f"Viaggio a posteriori #{trip.id} ({first_start}->{last_end} km) registrato per {driver.full_name}",
            odometer=last_end,
            user_id=actor.id,
        )
    )

    reconcile_vehicle_anomalies(db, vehicle_id, actor_id=actor.id)
    renumber_vehicle_trips(db, vehicle_id)
    fuel_engine.recalculate_vehicle_cycles(db, vehicle_id, actor_id=actor.id)
    retro_cids = {s.get("convoy_id") for s in segments_data if s.get("convoy_id") is not None}
    if retro_cids:
        convoy_engine.recalculate_convoy_vehicles(
            db, retro_cids, actor_id=actor.id, exclude_vehicle_id=vehicle_id
        )

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_RETROACTIVE_CREATED",
        entity_type="trip",
        entity_id=trip.id,
        after={
            "vehicle_id": vehicle_id,
            "driver_id": driver.id,
            "start_odometer": first_start,
            "end_odometer": last_end,
            "segments_count": len(segments_data),
            "anomaly_id": anomaly.id if anomaly else None,
        },
    )
    db.commit()
    db.refresh(trip)
    if anomaly:
        db.refresh(anomaly)
    return trip, anomaly


def _recompute_vehicle_odometer(db: Session, vehicle: Vehicle, fallback_odometer: int | None = None) -> None:
    """Ricalcola il chilometraggio attuale del veicolo dai viaggi/rifornimenti non annullati."""
    candidates: list[int] = []
    for t in db.scalars(
        select(Trip).where(Trip.vehicle_id == vehicle.id, Trip.status != TripStatus.CANCELLED)
    ):
        candidates.append(t.end_odometer if t.end_odometer is not None else t.start_odometer)
    for r in db.scalars(
        select(Refuel).where(Refuel.vehicle_id == vehicle.id, Refuel.status == RefuelStatus.ACTIVE)
    ):
        candidates.append(r.odometer)
    if candidates:
        vehicle.current_odometer = max(candidates)
    elif fallback_odometer is not None:
        vehicle.current_odometer = max(0, int(fallback_odometer))


def _unlink_trip_accounting_fks(db: Session, trip_id: int, segment_ids: list[int]) -> None:
    """Scollega i riferimenti FK RESTRICT su accounting_entries preservando la storia del ledger."""
    for e in db.scalars(select(AccountingEntry).where(AccountingEntry.trip_id == trip_id)):
        e.trip_id = None
        e.segment_id = None
    if segment_ids:
        for e in db.scalars(select(AccountingEntry).where(AccountingEntry.segment_id.in_(segment_ids))):
            e.segment_id = None
    db.flush()


def change_trip_driver(
    db: Session,
    *,
    trip_id: int,
    actor: User,
    driver_id: int,
) -> Trip:
    """Consente a qualsiasi utente autenticato di aggiornare il guidatore di un viaggio."""
    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status == TripStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Impossibile modificare un viaggio annullato")
    if trip.is_placeholder:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Usa la ricostruzione anomalie per i gap non attribuiti")

    new_driver = _validate_active_driver(db, driver_id)

    old_driver_id = trip.driver_id
    if old_driver_id == new_driver.id:
        return trip

    trip.driver_id = new_driver.id
    for s in trip.segments:
        s.driver_id = new_driver.id
        for p in list(s.passengers):
            if p.user_id == new_driver.id:
                db.delete(p)
    db.flush()

    if trip.status != TripStatus.ACTIVE:
        fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=actor.id)
        convoy_ids = {s.convoy_id for s in trip.segments if s.convoy_id is not None}
        if convoy_ids:
            convoy_engine.recalculate_convoy_vehicles(
                db, convoy_ids, actor_id=actor.id, exclude_vehicle_id=trip.vehicle_id
            )

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_DRIVER_CHANGED",
        entity_type="trip",
        entity_id=trip.id,
        before={"driver_id": old_driver_id},
        after={"driver_id": new_driver.id},
    )
    db.commit()
    db.refresh(trip)
    return trip


def change_segment_driver(
    db: Session,
    *,
    trip_id: int,
    segment_id: int,
    actor: User,
    driver_id: int,
) -> Trip:
    """Consente a qualsiasi utente autenticato di aggiornare il guidatore di un singolo segmento."""
    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status == TripStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Impossibile modificare un viaggio annullato")
    if trip.is_placeholder:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Usa la ricostruzione anomalie per i gap non attribuiti")

    seg = db.get(TripSegment, segment_id)
    if not seg or seg.trip_id != trip.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Segmento non trovato")
    if seg.status == SegmentStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Impossibile modificare un segmento annullato")
    if seg.is_unattributed_gap:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Usa la ricostruzione anomalie per i gap non attribuiti")

    new_driver = _validate_active_driver(db, driver_id)
    old_seg_driver_id = seg.driver_id
    if old_seg_driver_id == new_driver.id:
        return trip

    seg.driver_id = new_driver.id
    for p in list(seg.passengers):
        if p.user_id == new_driver.id:
            db.delete(p)
    _sync_trip_primary_driver(trip)
    db.flush()

    if seg.status != SegmentStatus.ACTIVE or trip.status != TripStatus.ACTIVE:
        fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=actor.id)
        if seg.convoy_id is not None:
            convoy_engine.recalculate_convoy_vehicles(
                db, {seg.convoy_id}, actor_id=actor.id, exclude_vehicle_id=trip.vehicle_id
            )

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_SEGMENT_DRIVER_CHANGED",
        entity_type="trip",
        entity_id=trip.id,
        before={"segment_id": seg.id, "segment_index": seg.segment_index, "driver_id": old_seg_driver_id},
        after={"segment_id": seg.id, "segment_index": seg.segment_index, "driver_id": new_driver.id},
    )
    db.commit()
    db.refresh(trip)
    return trip


def update_trip(
    db: Session,
    *,
    trip_id: int,
    actor: User,
    driver_id: int | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    notes: str | None = None,
    start_photo_id: int | None = None,
    end_photo_id: int | None = None,
    clear_start_photo: bool = False,
    clear_end_photo: bool = False,
    segments_data: list[dict] | None = None,
) -> Trip:
    """
    Modifica un viaggio concluso (tratte, destinazione, tipologia, guidatore, passeggeri,
    profilo/budget, chilometri, date, note, foto) ricalcolando odometro, cicli e ledger.
    La sola variazione del guidatore è consentita a tutti gli utenti autenticati anche su viaggi attivi.
    """
    only_driver_change = (
        driver_id is not None
        and started_at is None
        and ended_at is None
        and notes is None
        and start_photo_id is None
        and end_photo_id is None
        and not clear_start_photo
        and not clear_end_photo
        and segments_data is None
    )
    if only_driver_change and driver_id is not None:
        return change_trip_driver(db, trip_id=trip_id, actor=actor, driver_id=driver_id)

    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if trip.status == TripStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Termina prima il viaggio attivo per modificarlo")
    if trip.status == TripStatus.CANCELLED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Impossibile modificare un viaggio annullato")
    if trip.is_placeholder:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Usa la ricostruzione anomalie per i gap non attribuiti")
    if not _is_trip_driver_or_admin(trip, actor):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato a modificare questo viaggio")

    new_driver_id = trip.driver_id
    if driver_id is not None and driver_id != trip.driver_id:
        new_driver = db.get(User, driver_id)
        if not new_driver or not new_driver.is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Guidatore selezionato non valido o disattivato")
        new_driver_id = new_driver.id

    new_start_dt = to_rome(started_at) if started_at is not None else to_rome(trip.started_at)
    new_end_dt = to_rome(ended_at) if ended_at is not None else to_rome(trip.ended_at or trip.started_at)
    assert new_start_dt is not None and new_end_dt is not None
    if new_end_dt < new_start_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La data/ora di fine viaggio non può precedere quella di inizio",
        )

    vehicle = db.get(Vehicle, trip.vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo associato non trovato")

    before = {
        "driver_id": trip.driver_id,
        "start_odometer": trip.start_odometer,
        "end_odometer": trip.end_odometer,
        "segments_count": len(trip.segments),
    }

    eff_start_photo = None if clear_start_photo else (start_photo_id if start_photo_id is not None else trip.start_photo_id)
    eff_end_photo = None if clear_end_photo else (end_photo_id if end_photo_id is not None else trip.end_photo_id)

    old_segs = list(trip.segments)
    old_seg_ids = [s.id for s in old_segs]
    affected_cids = {s.convoy_id for s in old_segs if s.convoy_id is not None}
    other_convoy_vids: set[int] = set()
    if affected_cids:
        for cs in db.scalars(select(TripSegment).where(TripSegment.convoy_id.in_(list(affected_cids)))):
            if cs.vehicle_id != trip.vehicle_id:
                other_convoy_vids.add(cs.vehicle_id)

    if segments_data is not None:
        if not segments_data:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Almeno un segmento richiesto")
        for idx, s in enumerate(segments_data):
            if s["trip_type"] == TripType.UNATTRIBUTED:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tipologia segmento non consentita")
            if not s["destination"] or not str(s["destination"]).strip():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Destinazione obbligatoria in ogni segmento")
            if int(s["end_odometer"]) < int(s["start_odometer"]):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Segmento {idx + 1}: i km finali non possono essere inferiori ai km iniziali",
                )
            if idx > 0 and int(s["start_odometer"]) != int(segments_data[idx - 1]["end_odometer"]):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Segmento {idx + 1}: i km iniziali ({s['start_odometer']}) devono coincidere con i finali del precedente ({segments_data[idx - 1]['end_odometer']})",
                )
            budget_engine.validate_active_budget(db, s.get("budget_id"))
            # Il blocco precedente rifiuta già UNATTRIBUTED; i convogli supportano sia WORK sia PERSONAL.

        first_start = int(segments_data[0]["start_odometer"])
        last_end = int(segments_data[-1]["end_odometer"])

        other_rows = db.execute(
            select(TripSegment, Trip)
            .join(Trip, TripSegment.trip_id == Trip.id)
            .where(
                TripSegment.vehicle_id == trip.vehicle_id,
                TripSegment.trip_id != trip.id,
                TripSegment.status != SegmentStatus.CANCELLED,
                Trip.status != TripStatus.CANCELLED,
                TripSegment.is_unattributed_gap.is_(False),
                TripSegment.end_odometer.is_not(None),
            )
        ).all()
        for ex, ex_trip in other_rows:
            assert ex.end_odometer is not None
            if first_start < ex.end_odometer and ex.start_odometer < last_end:
                trip_ref = ex_trip.trip_number or ex_trip.id
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Intervallo chilometrico ({first_start}-{last_end} km) sovrapposto al Viaggio #{trip_ref} "
                        f"({ex.origin} → {ex.destination}, {format_it_dt(ex.started_at)}, "
                        f"{ex.start_odometer}-{ex.end_odometer} km, seg. #{ex.id})"
                    ),
                )

        # Storna eventuali vecchie scritture sul viaggio e scollega segment_id (ON DELETE RESTRICT)
        accounting_engine.reverse_trip_entries(db, trip.id, actor_id=actor.id, reason=f"Modifica viaggio #{trip.id}")
        for e in db.scalars(select(AccountingEntry).where(AccountingEntry.segment_id.in_(old_seg_ids))):
            e.segment_id = None
        db.flush()

        # Conserva eventuali foto intermedie e convoglio dei vecchi segmenti allo stesso indice
        old_photos_by_idx = {s.segment_index: (s.start_photo_id, s.end_photo_id) for s in old_segs}
        old_convoy_by_idx = {s.segment_index: s.convoy_id for s in old_segs}
        for old_s in old_segs:
            db.delete(old_s)
        db.flush()

        for idx, s in enumerate(segments_data, start=1):
            prev_sp, prev_ep = old_photos_by_idx.get(idx, (None, None))
            seg_start_photo = eff_start_photo if idx == 1 else (None if clear_start_photo else prev_sp)
            seg_end_photo = eff_end_photo if idx == len(segments_data) else prev_ep
            raw_convoy = s.get("convoy_id") if s.get("convoy_id") is not None else old_convoy_by_idx.get(idx)
            eff_seg_convoy = raw_convoy if s["trip_type"] != TripType.UNATTRIBUTED else None
            if eff_seg_convoy is not None:
                affected_cids.add(eff_seg_convoy)
            raw_seg_drv = s.get("driver_id")
            if raw_seg_drv is not None:
                seg_driver_id = _validate_active_driver(db, int(raw_seg_drv)).id
            else:
                seg_driver_id = new_driver_id
            new_seg = TripSegment(
                trip_id=trip.id,
                vehicle_id=trip.vehicle_id,
                segment_index=idx,
                driver_id=seg_driver_id,
                trip_type=s["trip_type"],
                origin=str(s["origin"]).strip() or "Sede",
                destination=str(s["destination"]).strip(),
                start_odometer=int(s["start_odometer"]),
                end_odometer=int(s["end_odometer"]),
                distance_km=int(s["end_odometer"]) - int(s["start_odometer"]),
                started_at=new_start_dt,
                ended_at=new_end_dt,
                start_photo_id=seg_start_photo,
                end_photo_id=seg_end_photo,
                status=SegmentStatus.COMPLETED,
                is_unattributed_gap=False,
                convoy_id=eff_seg_convoy,
                budget_id=s.get("budget_id") if s.get("budget_id") is not None else vehicle.budget_id,
                cost_status=CostStatus.PROVISIONAL,
                notes=s.get("notes"),
            )
            db.add(new_seg)
            db.flush()
            _attach_passengers(db, new_seg.id, s.get("passenger_ids") or [], seg_driver_id)

        trip.start_odometer = first_start
        trip.end_odometer = last_end
        db.flush()
        db.expire(trip, ["segments"])
        _sync_trip_primary_driver(trip)
    elif new_driver_id != trip.driver_id:
        for s in old_segs:
            s.driver_id = new_driver_id
            # Rimuove il nuovo guidatore se era stato indicato come passeggero
            for p in list(s.passengers):
                if p.user_id == new_driver_id:
                    db.delete(p)
        trip.driver_id = new_driver_id
    else:
        trip.driver_id = new_driver_id
    trip.started_at = new_start_dt
    trip.ended_at = new_end_dt
    trip.start_photo_id = eff_start_photo
    trip.end_photo_id = eff_end_photo
    if notes is not None:
        trip.notes = notes.strip() or None

    db.flush()
    for cid in affected_cids:
        convoy_engine.cleanup_empty_convoy(db, cid)
    _recompute_vehicle_odometer(db, vehicle)
    reconcile_vehicle_anomalies(db, trip.vehicle_id, actor_id=actor.id)
    renumber_vehicle_trips(db, trip.vehicle_id)
    fuel_engine.recalculate_vehicle_cycles(db, trip.vehicle_id, actor_id=actor.id)
    for ovid in sorted(other_convoy_vids):
        fuel_engine.recalculate_vehicle_cycles(db, ovid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_UPDATED",
        entity_type="trip",
        entity_id=trip.id,
        before=before,
        after={
            "driver_id": trip.driver_id,
            "start_odometer": trip.start_odometer,
            "end_odometer": trip.end_odometer,
            "segments_count": len(segments_data) if segments_data is not None else len(old_segs),
        },
    )
    db.commit()
    db.refresh(trip)
    return trip


def delete_trip(
    db: Session,
    *,
    trip_id: int,
    actor: User,
) -> dict:
    """Elimina definitivamente un viaggio stornando contabilità, scollegando FK e ricalcolando odometro/cicli."""
    begin_immediate(db)
    trip = db.get(Trip, trip_id)
    if not trip:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Viaggio non trovato")
    if not _is_trip_driver_or_admin(trip, actor):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato a eliminare questo viaggio")

    vehicle_id = trip.vehicle_id
    was_active = trip.status == TripStatus.ACTIVE
    old_start_odometer = trip.start_odometer
    snapshot = {
        "vehicle_id": vehicle_id,
        "driver_id": trip.driver_id,
        "status": trip.status.value,
        "start_odometer": trip.start_odometer,
        "end_odometer": trip.end_odometer,
    }

    if trip.status != TripStatus.CANCELLED:
        accounting_engine.reverse_trip_entries(
            db, trip.id, actor_id=actor.id, reason=f"Eliminazione viaggio #{trip.id}"
        )

    seg_ids = [s.id for s in trip.segments]
    del_cids = {s.convoy_id for s in trip.segments if s.convoy_id is not None}
    del_other_vids: set[int] = set()
    if del_cids:
        for cs in db.scalars(select(TripSegment).where(TripSegment.convoy_id.in_(list(del_cids)))):
            if cs.vehicle_id != vehicle_id:
                del_other_vids.add(cs.vehicle_id)
    _unlink_trip_accounting_fks(db, trip.id, seg_ids)

    # Gestisci eventuali anomalie odometro collegate al viaggio o ai suoi segmenti
    anoms = list(
        db.scalars(
            select(OdometerAnomaly).where(
                (OdometerAnomaly.placeholder_trip_id == trip.id)
                | (OdometerAnomaly.placeholder_segment_id.in_(seg_ids) if seg_ids else False)
            )
        )
    )
    for a in anoms:
        if trip.is_placeholder:
            db.delete(a)
        else:
            a.placeholder_trip_id = None
            a.placeholder_segment_id = None
    db.flush()

    db.delete(trip)
    db.flush()
    for cid in del_cids:
        convoy_engine.cleanup_empty_convoy(db, cid)

    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle:
        if was_active:
            vehicle.status = VehicleStatus.AVAILABLE
        _recompute_vehicle_odometer(db, vehicle, fallback_odometer=old_start_odometer)
        db.add(
            VehicleEvent(
                vehicle_id=vehicle.id,
                event_type="TRIP_DELETED",
                description=f"Viaggio #{trip_id} eliminato da {actor.full_name}",
                odometer=vehicle.current_odometer,
                user_id=actor.id,
            )
        )

    renumber_vehicle_trips(db, vehicle_id)
    fuel_engine.recalculate_vehicle_cycles(db, vehicle_id, actor_id=actor.id)
    for ovid in sorted(del_other_vids):
        fuel_engine.recalculate_vehicle_cycles(db, ovid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="TRIP_DELETED",
        entity_type="trip",
        entity_id=trip_id,
        before=snapshot,
    )
    db.commit()
    return {"id": trip_id, "deleted": True}
