from collections import Counter
from collections.abc import Iterable
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import begin_immediate
from app.models.enums import (
    AnomalyStatus,
    CostStatus,
    NotificationSeverity,
    SegmentStatus,
    TripStatus,
    TripType,
    VehicleStatus,
)
from app.models.trip import Convoy, OdometerAnomaly, Trip, TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent
from app.schemas.common import ConvoyLinkIn, ConvoyStartIn
from app.services import budget_engine
from app.services.audit_engine import log_audit
from app.services.notification_engine import create_notification
from app.utils.money import ZERO, D, quantize_eur
from app.utils.time import now_rome


def get_convoy_segments(
    db: Session,
    convoy_id: int,
    *,
    only_personal: bool = False,
    trip_type: TripType | None = None,
) -> list[TripSegment]:
    """Restituisce tutti i segmenti validi (non annullati) appartenenti al convoglio."""
    filters = [
        TripSegment.convoy_id == convoy_id,
        TripSegment.status != SegmentStatus.CANCELLED,
        Trip.status != TripStatus.CANCELLED,
        TripSegment.is_unattributed_gap.is_(False),
        TripSegment.trip_type != TripType.UNATTRIBUTED,
    ]
    if only_personal:
        filters.append(TripSegment.trip_type == TripType.PERSONAL)
    elif trip_type is not None:
        filters.append(TripSegment.trip_type == trip_type)
    return list(
        db.scalars(
            select(TripSegment)
            .join(Trip, TripSegment.trip_id == Trip.id)
            .where(*filters)
            .order_by(TripSegment.id.asc())
        )
    )


def get_segment_own_participants(db: Session, segment: TripSegment) -> list[int]:
    """Partecipanti unici (guidatore + passeggeri) a bordo del singolo segmento."""
    pax_ids = list(
        db.scalars(select(TripPassenger.user_id).where(TripPassenger.segment_id == segment.id))
    )
    ids: set[int] = {int(pid) for pid in pax_ids}
    if segment.driver_id is not None:
        ids.add(int(segment.driver_id))
    return sorted(ids)


def get_segment_effective_participants(db: Session, segment: TripSegment) -> list[int]:
    """
    Partecipanti effettivi per la ripartizione costi/km del segmento:
    se fa parte di un convoglio (PERSONAL o WORK), unisce tutti gli occupanti
    delle auto del convoglio con la stessa tipologia di viaggio.
    """
    own = get_segment_own_participants(db, segment)
    if (
        segment.convoy_id is None
        or segment.trip_type not in (TripType.PERSONAL, TripType.WORK)
        or segment.status == SegmentStatus.CANCELLED
        or segment.is_unattributed_gap
    ):
        return own

    segs = get_convoy_segments(db, segment.convoy_id, trip_type=segment.trip_type)
    if not segs:
        return own

    all_ids: set[int] = set(own)
    for s in segs:
        all_ids.update(get_segment_own_participants(db, s))
    return sorted(all_ids)


def recalculate_convoy_vehicles(
    db: Session,
    convoy_ids: Iterable[int],
    actor_id: int | None = None,
    exclude_vehicle_id: int | None = None,
) -> None:
    """Ricalcola cicli e contabilità per tutti i veicoli coinvolti nei convogli indicati."""
    from app.services import fuel_engine

    cids = sorted({int(cid) for cid in convoy_ids if cid is not None})
    if not cids:
        return

    vids = sorted(
        {
            int(s.vehicle_id)
            for s in db.scalars(select(TripSegment).where(TripSegment.convoy_id.in_(cids)))
            if exclude_vehicle_id is None or int(s.vehicle_id) != int(exclude_vehicle_id)
        }
    )
    for vid in vids:
        fuel_engine.recalculate_vehicle_cycles(db, vid, actor_id=actor_id)


def cleanup_empty_convoy(db: Session, convoy_id: int) -> None:
    """
    Elimina un convoglio se non ha più segmenti validi o se resta un solo segmento già concluso
    (se resta un solo segmento ACTIVE, mantiene il convoglio aperto per consentire ad altre auto di agganciarsi).
    """
    convoy = db.get(Convoy, convoy_id)
    if not convoy:
        return
    segs = get_convoy_segments(db, convoy_id)
    if len(segs) == 0:
        for leftover in db.scalars(select(TripSegment).where(TripSegment.convoy_id == convoy_id)):
            leftover.convoy_id = None
        db.delete(convoy)
        db.flush()
    elif len(segs) == 1 and segs[0].status != SegmentStatus.ACTIVE:
        segs[0].convoy_id = None
        db.delete(convoy)
        db.flush()


def get_convoy_summary_map(
    db: Session,
    convoy_ids: Iterable[int],
    users_map: dict[int, str] | None = None,
) -> dict[int, dict]:
    """Costruisce in batch il riepilogo completo per ciascun convoy_id richiesto."""
    cids = sorted({int(cid) for cid in convoy_ids if cid is not None})
    if not cids:
        return {}

    if users_map is None:
        users_map = {u.id: u.full_name for u in db.scalars(select(User))}

    convoys = {c.id: c for c in db.scalars(select(Convoy).where(Convoy.id.in_(cids)))}
    if not convoys:
        return {}

    rows = db.execute(
        select(TripSegment, Trip, Vehicle)
        .join(Trip, TripSegment.trip_id == Trip.id)
        .join(Vehicle, TripSegment.vehicle_id == Vehicle.id)
        .where(
            TripSegment.convoy_id.in_(list(convoys.keys())),
            TripSegment.status != SegmentStatus.CANCELLED,
            Trip.status != TripStatus.CANCELLED,
            TripSegment.is_unattributed_gap.is_(False),
            TripSegment.trip_type != TripType.UNATTRIBUTED,
        )
        .order_by(TripSegment.started_at.asc(), TripSegment.id.asc())
    ).all()

    seg_ids = [seg.id for seg, _, _ in rows]
    pax_by_seg: dict[int, list[int]] = {sid: [] for sid in seg_ids}
    if seg_ids:
        for tp in db.scalars(select(TripPassenger).where(TripPassenger.segment_id.in_(seg_ids))):
            pax_by_seg.setdefault(tp.segment_id, []).append(tp.user_id)

    grouped: dict[int, list[tuple[TripSegment, Trip, Vehicle]]] = {cid: [] for cid in convoys}
    for seg, trip, veh in rows:
        if seg.convoy_id is not None:
            grouped.setdefault(seg.convoy_id, []).append((seg, trip, veh))

    result: dict[int, dict] = {}
    for cid, c in convoys.items():
        items = grouped.get(cid, [])
        occ_counter: Counter[int] = Counter()
        all_pids: set[int] = set()
        vehicle_ids: set[int] = set()
        is_active = False
        total_km = 0
        cons_sum = ZERO
        est_sum = ZERO
        all_consolidated = bool(items)
        has_any_estimate = False
        seg_list: list[dict] = []

        for seg, trip, veh in items:
            own_ids = sorted(
                ({seg.driver_id} if seg.driver_id is not None else set()) | set(pax_by_seg.get(seg.id, []))
            )
            for uid in own_ids:
                occ_counter[uid] += 1
                all_pids.add(uid)
            vehicle_ids.add(veh.id)
            if seg.status == SegmentStatus.ACTIVE:
                is_active = True
            total_km += int(seg.distance_km or 0)

            if seg.status == SegmentStatus.COMPLETED and seg.cost_status == CostStatus.CONSOLIDATED and seg.total_cost is not None:
                c_amt = quantize_eur(seg.total_cost)
                cons_sum = quantize_eur(cons_sum + c_amt)
                est_sum = quantize_eur(est_sum + c_amt)
                has_any_estimate = True
            else:
                all_consolidated = False
                if seg.estimated_cost is not None:
                    est_sum = quantize_eur(est_sum + quantize_eur(seg.estimated_cost))
                    has_any_estimate = True

            seg_list.append(
                {
                    "segment_id": seg.id,
                    "trip_id": trip.id,
                    "segment_index": seg.segment_index,
                    "vehicle_id": veh.id,
                    "vehicle_name": veh.name,
                    "vehicle_plate": veh.plate,
                    "driver_id": seg.driver_id,
                    "driver_name": users_map.get(seg.driver_id, "Non attribuito") if seg.driver_id else "Non attribuito",
                    "participant_ids": own_ids,
                    "participant_names": [users_map.get(uid, f"#{uid}") for uid in own_ids],
                    "origin": seg.origin,
                    "destination": seg.destination,
                    "trip_type": seg.trip_type.value,
                    "distance_km": seg.distance_km,
                    "status": seg.status.value,
                    "cost_status": seg.cost_status.value,
                    "total_cost": str(seg.total_cost) if seg.total_cost is not None else None,
                    "estimated_cost": str(seg.estimated_cost) if seg.estimated_cost is not None else None,
                }
            )

        sorted_pids = sorted(all_pids)
        duplicate_uids = sorted(uid for uid, cnt in occ_counter.items() if cnt > 1)
        seg_types = {seg.trip_type for seg, _, _ in items}
        has_personal = TripType.PERSONAL in seg_types
        if not seg_types:
            convoy_trip_type = None
        elif len(seg_types) == 1:
            convoy_trip_type = next(iter(seg_types)).value
        else:
            convoy_trip_type = "MIXED"
        total_cost_str = str(cons_sum) if all_consolidated else None
        est_cost_str = str(est_sum) if has_any_estimate else None
        ref_cost = cons_sum if all_consolidated else (est_sum if has_any_estimate else None)
        per_person_str = (
            str(quantize_eur(ref_cost / Decimal(len(sorted_pids))))
            if has_personal and ref_cost is not None and sorted_pids
            else None
        )

        result[cid] = {
            "id": c.id,
            "name": c.name,
            "destination": c.destination,
            "notes": c.notes,
            "created_at": c.created_at,
            "is_active": is_active,
            "trip_type": convoy_trip_type,
            "has_personal": has_personal,
            "segments_count": len(items),
            "vehicles_count": len(vehicle_ids),
            "participants_count": len(sorted_pids),
            "participant_ids": sorted_pids,
            "participant_names": [users_map.get(uid, f"#{uid}") for uid in sorted_pids],
            "duplicate_user_ids": duplicate_uids,
            "total_km": total_km,
            "total_cost_eur": total_cost_str,
            "estimated_total_cost_eur": est_cost_str,
            "per_person_cost_eur": per_person_str,
            "segments": seg_list,
        }
    return result


def start_convoy_trips(
    db: Session,
    *,
    actor: User,
    payload: ConvoyStartIn,
) -> tuple[Convoy, list[Trip], list[OdometerAnomaly]]:
    """Avvia simultaneamente 2 o più auto in modalità convoglio (Lavoro o Svago)."""
    if payload.trip_type == TripType.UNATTRIBUTED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tipologia viaggio non consentita per l'avvio del convoglio",
        )
    if len(payload.cars) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un convoglio richiede almeno 2 veicoli",
        )
    dest = payload.destination.strip()
    if not dest:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Destinazione obbligatoria")

    car_vids = [c.vehicle_id for c in payload.cars]
    if len(set(car_vids)) != len(car_vids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Non puoi selezionare lo stesso veicolo più volte nello stesso convoglio",
        )

    begin_immediate(db)

    # Verifica utenti duplicati tra auto diverse
    seen_users: dict[int, str] = {}
    validated_cars: list[dict] = []
    for c in payload.cars:
        veh = db.get(Vehicle, c.vehicle_id)
        if not veh or not veh.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Veicolo #{c.vehicle_id} non trovato")
        if veh.status != VehicleStatus.AVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Veicolo {veh.name} non disponibile (stato attuale: {veh.status.value})",
            )
        existing_active = db.scalar(
            select(Trip).where(Trip.vehicle_id == veh.id, Trip.status == TripStatus.ACTIVE)
        )
        if existing_active is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Esiste già un viaggio attivo su {veh.name}",
            )
        if c.start_odometer < veh.current_odometer:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{veh.name}: chilometraggio iniziale ({c.start_odometer} km) inferiore all'ultimo registrato ({veh.current_odometer} km)",
            )

        budget_engine.validate_active_budget(db, c.budget_id)
        drv = db.get(User, c.driver_id)
        if not drv or not drv.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Guidatore #{c.driver_id} non valido o disattivato",
            )

        pax_ids = sorted({int(uid) for uid in c.passenger_ids if int(uid) != drv.id})
        car_users: list[User] = [drv]
        for uid in pax_ids:
            u = db.get(User, uid)
            if not u or not u.is_active:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Passeggero #{uid} non valido o disattivato",
                )
            car_users.append(u)

        for u in car_users:
            if u.id in seen_users:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{u.full_name} non può essere presente su due auto diverse nello stesso convoglio ({seen_users[u.id]} e {veh.name})",
                )
            seen_users[u.id] = veh.name

        validated_cars.append(
            {
                "vehicle": veh,
                "driver": drv,
                "passenger_ids": pax_ids,
                "start_odometer": c.start_odometer,
                "start_photo_id": c.start_photo_id,
                "budget_id": c.budget_id if c.budget_id is not None else veh.budget_id,
            }
        )

    convoy_name = (payload.name or dest).strip()
    convoy = Convoy(
        name=convoy_name,
        destination=dest,
        notes=payload.notes.strip() if payload.notes and payload.notes.strip() else None,
        created_by_id=actor.id,
    )
    db.add(convoy)
    db.flush()

    now = now_rome()
    origin = payload.origin.strip() or "Sede"
    trips: list[Trip] = []
    anomalies: list[OdometerAnomaly] = []

    for item in validated_cars:
        veh: Vehicle = item["vehicle"]
        drv: User = item["driver"]
        start_odo: int = item["start_odometer"]

        if start_odo > veh.current_odometer:
            gap_km = start_odo - veh.current_odometer
            ph_trip = Trip(
                vehicle_id=veh.id,
                driver_id=None,
                status=TripStatus.COMPLETED,
                is_placeholder=True,
                started_at=now,
                ended_at=now,
                start_odometer=veh.current_odometer,
                end_odometer=start_odo,
                notes="Viaggio placeholder generato automaticamente per discrepanza chilometrica",
            )
            db.add(ph_trip)
            db.flush()

            ph_seg = TripSegment(
                trip_id=ph_trip.id,
                vehicle_id=veh.id,
                segment_index=1,
                driver_id=None,
                trip_type=TripType.UNATTRIBUTED,
                origin="Chilometraggio registrato precedente",
                destination="Chilometri mancanti da ricostruire",
                start_odometer=veh.current_odometer,
                end_odometer=start_odo,
                distance_km=gap_km,
                started_at=now,
                ended_at=now,
                status=SegmentStatus.COMPLETED,
                is_unattributed_gap=True,
                cost_status=CostStatus.PROVISIONAL,
            )
            db.add(ph_seg)
            db.flush()

            anom = OdometerAnomaly(
                vehicle_id=veh.id,
                reported_by_id=actor.id,
                expected_odometer=veh.current_odometer,
                actual_odometer=start_odo,
                gap_km=gap_km,
                placeholder_trip_id=ph_trip.id,
                placeholder_segment_id=ph_seg.id,
                status=AnomalyStatus.OPEN,
            )
            db.add(anom)
            db.flush()
            anomalies.append(anom)
            create_notification(
                db,
                target_role="admin",
                severity=NotificationSeverity.WARNING,
                title=f"Discrepanza chilometrica su {veh.name}",
                message=f"Mancano {gap_km} km ({veh.current_odometer} -> {start_odo} km). Richiesta ricostruzione amministrativa.",
                entity_type="odometer_anomaly",
                entity_id=anom.id,
                notify_telegram=True,
            )
            veh.current_odometer = start_odo

        trip = Trip(
            vehicle_id=veh.id,
            driver_id=drv.id,
            status=TripStatus.ACTIVE,
            is_placeholder=False,
            started_at=now,
            start_odometer=start_odo,
            start_photo_id=item["start_photo_id"],
            notes=payload.notes,
        )
        db.add(trip)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Veicolo {veh.name} già prenotato da un altro utente in questo istante",
            ) from exc

        seg = TripSegment(
            trip_id=trip.id,
            vehicle_id=veh.id,
            segment_index=1,
            driver_id=drv.id,
            trip_type=payload.trip_type,
            origin=origin,
            destination=dest,
            start_odometer=start_odo,
            started_at=now,
            start_photo_id=item["start_photo_id"],
            status=SegmentStatus.ACTIVE,
            is_unattributed_gap=False,
            convoy_id=convoy.id,
            budget_id=item["budget_id"],
            cost_status=CostStatus.PROVISIONAL,
            notes=payload.notes,
        )
        db.add(seg)
        db.flush()

        for uid in item["passenger_ids"]:
            db.add(TripPassenger(segment_id=seg.id, user_id=uid))
        db.flush()

        veh.status = VehicleStatus.IN_USE
        db.add(
            VehicleEvent(
                vehicle_id=veh.id,
                event_type="TRIP_STARTED",
                description=f"Viaggio #{trip.id} avviato in convoglio '{convoy.name}' (guidatore {drv.full_name}) verso {dest}",
                odometer=start_odo,
                user_id=actor.id,
            )
        )
        trips.append(trip)

    from app.services import trip_engine
    for vid in sorted({t.vehicle_id for t in trips}):
        trip_engine.renumber_vehicle_trips(db, vid)

    log_audit(
        db,
        user_id=actor.id,
        action="CONVOY_STARTED",
        entity_type="convoy",
        entity_id=convoy.id,
        after={
            "name": convoy.name,
            "destination": dest,
            "trip_type": payload.trip_type.value,
            "trip_ids": [t.id for t in trips],
            "vehicle_ids": [t.vehicle_id for t in trips],
            "participants_count": len(seen_users),
        },
    )
    db.commit()
    db.refresh(convoy)
    for t in trips:
        db.refresh(t)
    return convoy, trips, anomalies


def link_segments_to_convoy(
    db: Session,
    *,
    actor: User,
    payload: ConvoyLinkIn,
) -> Convoy:
    """Collega 2 o più segmenti PERSONAL (o aggancia nuovi segmenti a un convoglio esistente)."""
    seg_ids = sorted({int(sid) for sid in payload.segment_ids})
    if payload.convoy_id is None and len(seg_ids) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Seleziona almeno 2 tratte per creare un nuovo convoglio",
        )

    begin_immediate(db)

    segs: list[TripSegment] = []
    for sid in seg_ids:
        seg = db.get(TripSegment, sid)
        if not seg:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Segmento #{sid} non trovato")
        trip = db.get(Trip, seg.trip_id)
        if seg.status == SegmentStatus.CANCELLED or (trip and trip.status == TripStatus.CANCELLED):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Il segmento #{sid} è annullato")
        if seg.is_unattributed_gap:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Impossibile includere un gap chilometrico non attribuito in un convoglio",
            )
        if seg.trip_type == TripType.UNATTRIBUTED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"I segmenti non attribuiti non possono essere uniti in convoglio (segmento #{sid})",
            )
        segs.append(seg)

    old_convoy_ids = {s.convoy_id for s in segs if s.convoy_id is not None}
    affected_vids: set[int] = {s.vehicle_id for s in segs}
    if old_convoy_ids:
        for os in db.scalars(select(TripSegment).where(TripSegment.convoy_id.in_(list(old_convoy_ids)))):
            affected_vids.add(os.vehicle_id)

    if payload.convoy_id is not None:
        convoy = db.get(Convoy, payload.convoy_id)
        if not convoy:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Convoglio selezionato non trovato")
        for es in db.scalars(select(TripSegment).where(TripSegment.convoy_id == convoy.id)):
            affected_vids.add(es.vehicle_id)
        if payload.name and payload.name.strip():
            convoy.name = payload.name.strip()
        if payload.notes is not None:
            convoy.notes = payload.notes.strip() or None
    else:
        default_name = (payload.name or segs[0].destination or "Convoglio").strip()
        convoy = Convoy(
            name=default_name,
            destination=segs[0].destination,
            notes=payload.notes.strip() if payload.notes and payload.notes.strip() else None,
            created_by_id=actor.id,
        )
        db.add(convoy)
        db.flush()

    for seg in segs:
        seg.convoy_id = convoy.id
    db.flush()

    for old_cid in old_convoy_ids:
        if old_cid != convoy.id:
            cleanup_empty_convoy(db, old_cid)

    from app.services import fuel_engine

    for vid in sorted(affected_vids):
        fuel_engine.recalculate_vehicle_cycles(db, vid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="CONVOY_LINKED",
        entity_type="convoy",
        entity_id=convoy.id,
        after={
            "convoy_id": convoy.id,
            "name": convoy.name,
            "segment_ids": seg_ids,
            "affected_vehicle_ids": sorted(affected_vids),
        },
    )
    db.commit()
    db.refresh(convoy)
    return convoy


def unlink_segment_from_convoy(
    db: Session,
    *,
    convoy_id: int,
    segment_id: int,
    actor: User,
) -> dict:
    """Scollega un segmento da un convoglio e ricalcola cicli e contabilità di tutte le auto coinvolte."""
    begin_immediate(db)
    convoy = db.get(Convoy, convoy_id)
    if not convoy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Convoglio non trovato")
    seg = db.get(TripSegment, segment_id)
    if not seg or seg.convoy_id != convoy_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Segmento non presente in questo convoglio")

    affected_vids = sorted(
        {int(s.vehicle_id) for s in db.scalars(select(TripSegment).where(TripSegment.convoy_id == convoy_id))}
    )
    seg.convoy_id = None
    db.flush()
    cleanup_empty_convoy(db, convoy_id)

    from app.services import fuel_engine

    for vid in affected_vids:
        fuel_engine.recalculate_vehicle_cycles(db, vid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="CONVOY_SEGMENT_UNLINKED",
        entity_type="convoy",
        entity_id=convoy_id,
        after={"segment_id": segment_id, "affected_vehicle_ids": affected_vids},
    )
    db.commit()
    return {"convoy_id": convoy_id, "segment_id": segment_id, "unlinked": True}


def dissolve_convoy(
    db: Session,
    *,
    convoy_id: int,
    actor: User,
) -> dict:
    """Scioglie un convoglio scollegando tutti i segmenti e ricalcolando le auto coinvolte."""
    begin_immediate(db)
    convoy = db.get(Convoy, convoy_id)
    if not convoy:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Convoglio non trovato")

    segs = list(db.scalars(select(TripSegment).where(TripSegment.convoy_id == convoy_id)))
    affected_vids = sorted({int(s.vehicle_id) for s in segs})
    for s in segs:
        s.convoy_id = None
    db.delete(convoy)
    db.flush()

    from app.services import fuel_engine

    for vid in affected_vids:
        fuel_engine.recalculate_vehicle_cycles(db, vid, actor_id=actor.id)

    log_audit(
        db,
        user_id=actor.id,
        action="CONVOY_DISSOLVED",
        entity_type="convoy",
        entity_id=convoy_id,
        before={"segment_ids": [s.id for s in segs], "affected_vehicle_ids": affected_vids},
    )
    db.commit()
    return {"convoy_id": convoy_id, "dissolved": True}
