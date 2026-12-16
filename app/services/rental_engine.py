from collections import deque
from collections.abc import Iterable
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import begin_immediate
from app.models.budget import Budget
from app.models.enums import CostStatus, CycleStatus, SegmentStatus, TripStatus, VehicleStatus
from app.models.refuel import RefuelCycle
from app.models.trip import Trip, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent
from app.schemas.common import VehicleReplaceIn
from app.services import budget_engine
from app.services.audit_engine import log_audit
from app.utils.time import now_rome, to_rome


def get_vehicle_predecessor_chain_ids(db: Session, vehicle_id: int) -> list[int]:
    """Restituisce gli ID della catena dal capostipite fino a `vehicle_id`."""
    v = db.get(Vehicle, vehicle_id)
    if not v:
        return [vehicle_id]
    chain: list[int] = [v.id]
    visited: set[int] = {v.id}
    curr = v
    while curr.replaces_vehicle_id is not None and curr.replaces_vehicle_id not in visited:
        prev = db.get(Vehicle, curr.replaces_vehicle_id)
        if not prev:
            break
        visited.add(prev.id)
        chain.append(prev.id)
        curr = prev
    chain.reverse()
    return chain


def get_vehicle_full_chain_ids(db: Session, vehicle_id: int) -> list[int]:
    """Restituisce l'intera catena connessa ordinata dal veicolo più vecchio al più recente."""
    ancestors = get_vehicle_predecessor_chain_ids(db, vehicle_id)
    root_id = ancestors[0]
    ordered: list[int] = []
    visited: set[int] = set()
    queue: deque[int] = deque([root_id])
    while queue:
        cid = queue.popleft()
        if cid in visited:
            continue
        visited.add(cid)
        ordered.append(cid)
        children = list(
            db.scalars(
                select(Vehicle.id)
                .where(Vehicle.replaces_vehicle_id == cid)
                .order_by(Vehicle.rental_start_date.asc().nullslast(), Vehicle.id.asc())
            )
        )
        for child_id in children:
            if child_id not in visited:
                queue.append(child_id)
    return ordered or [vehicle_id]


def expand_vehicle_ids_with_predecessors(db: Session, vehicle_ids: Iterable[int]) -> set[int]:
    """Espande un insieme di ID veicolo includendo tutti i predecessori `replaces_vehicle_id`."""
    expanded: set[int] = set()
    for vid in vehicle_ids:
        if vid is None:
            continue
        expanded.update(get_vehicle_predecessor_chain_ids(db, int(vid)))
    return expanded


def validate_replacement_link(
    db: Session,
    vehicle_id: int | None,
    replaces_vehicle_id: int | None,
) -> Vehicle | None:
    """Valida il collegamento a un veicolo precedente prevenendo auto-riferimenti e cicli."""
    if replaces_vehicle_id is None:
        return None
    if vehicle_id is not None and replaces_vehicle_id == vehicle_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un veicolo non può sostituire sé stesso",
        )
    target = db.get(Vehicle, replaces_vehicle_id)
    if not target:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Veicolo precedente selezionato non trovato",
        )

    if vehicle_id is not None:
        visited: set[int] = {vehicle_id}
        curr: Vehicle | None = target
        while curr is not None:
            if curr.id in visited:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Collegamento circolare tra veicoli non consentito",
                )
            visited.add(curr.id)
            curr = db.get(Vehicle, curr.replaces_vehicle_id) if curr.replaces_vehicle_id else None
    return target


def _resolve_start_odometer(db: Session, v: Vehicle) -> tuple[int, bool]:
    if v.rental_start_odometer is not None:
        return v.rental_start_odometer, False
    if not v.rental_start_date:
        return v.current_odometer, True
    first_trip = None
    for trip in db.scalars(
        select(Trip)
        .where(Trip.vehicle_id == v.id, Trip.status != TripStatus.CANCELLED)
        .order_by(Trip.started_at.asc(), Trip.id.asc())
    ):
        trip_local = to_rome(trip.started_at)
        if trip_local and trip_local.date() >= v.rental_start_date:
            first_trip = trip
            break
    return (first_trip.start_odometer if first_trip else v.current_odometer), True


def _compute_single_node_status(
    db: Session,
    node: Vehicle,
    *,
    today: date,
    prev_node: Vehicle | None,
    prev_info: dict | None,
) -> dict:
    assert node.rental_start_date is not None and node.rental_daily_km_limit is not None
    start_odometer, start_odometer_auto = _resolve_start_odometer(db, node)
    eff_end = min(today, node.rental_end_date) if node.rental_end_date else today
    is_closed = bool(node.rental_end_date and today >= node.rental_end_date)
    is_same_day_swap = (
        prev_node is not None
        and prev_node.rental_end_date is not None
        and node.rental_start_date == prev_node.rental_end_date
    )

    if today < node.rental_start_date:
        own_elapsed_days = 0
        driven_km = 0
    elif eff_end < node.rental_start_date:
        own_elapsed_days = 0
        driven_km = max(0, node.current_odometer - start_odometer)
    else:
        if is_same_day_swap:
            own_elapsed_days = max(0, (eff_end - node.rental_start_date).days)
        else:
            own_elapsed_days = (eff_end - node.rental_start_date).days + 1
        driven_km = max(0, node.current_odometer - start_odometer)

    own_allowed_km = own_elapsed_days * node.rental_daily_km_limit

    if node.rental_rollover_km_override is not None:
        rollover_km = int(node.rental_rollover_km_override)
        rollover_source: str | None = "manual"
    elif prev_info is not None:
        rollover_km = int(prev_info["net_delta_km"])
        rollover_source = "chain"
    else:
        rollover_km = 0
        rollover_source = None

    allowed_km = own_allowed_km + rollover_km
    net_delta_km = allowed_km - driven_km
    remaining_km = net_delta_km if net_delta_km >= 0 else 0
    excess_km = abs(net_delta_km) if net_delta_km < 0 else 0

    if allowed_km > 0:
        usage_pct = round((driven_km / allowed_km) * 100, 1)
    elif excess_km > 0:
        usage_pct = 100.0
    else:
        usage_pct = 0.0

    if today < node.rental_start_date and rollover_km == 0 and driven_km == 0:
        rental_status = "NOT_STARTED"
    elif excess_km > 0:
        rental_status = "EXCEEDED"
    elif usage_pct >= 85.0:
        rental_status = "WARNING"
    else:
        rental_status = "OK"

    return {
        "vehicle_id": node.id,
        "vehicle_name": node.name,
        "vehicle_plate": node.plate,
        "is_active": node.is_active,
        "rental_start_date": node.rental_start_date,
        "rental_end_date": node.rental_end_date,
        "is_closed": is_closed,
        "daily_km_limit": node.rental_daily_km_limit,
        "start_odometer": start_odometer,
        "start_odometer_auto": start_odometer_auto,
        "elapsed_days": own_elapsed_days,
        "own_allowed_km": own_allowed_km,
        "rollover_km": rollover_km,
        "rollover_source": rollover_source,
        "rollover_km_override": node.rental_rollover_km_override,
        "allowed_km": allowed_km,
        "driven_km": driven_km,
        "net_delta_km": net_delta_km,
        "remaining_km": remaining_km,
        "excess_km": excess_km,
        "usage_pct": usage_pct,
        "status": rental_status,
    }


def compute_rental_km_status(
    db: Session,
    v: Vehicle,
    *,
    as_of: date | None = None,
) -> dict | None:
    """
    Calcola la soglia km contrattuale accumulata, includendo il rollover bidirezionale
    dinamico lungo l'eventuale catena di sostituzioni mid-rent (`replaces_vehicle_id`).
    """
    if not v.rental_start_date or not v.rental_daily_km_limit or v.rental_daily_km_limit <= 0:
        return None

    today = as_of or now_rome().date()

    # Ricostruisce la catena ordinata dal veicolo più vecchio fino al veicolo corrente
    chain_nodes: list[Vehicle] = [v]
    visited: set[int] = {v.id}
    curr = v
    while curr.replaces_vehicle_id is not None and curr.replaces_vehicle_id not in visited:
        prev = db.get(Vehicle, curr.replaces_vehicle_id)
        if not prev or not prev.rental_start_date or not prev.rental_daily_km_limit or prev.rental_daily_km_limit <= 0:
            break
        visited.add(prev.id)
        chain_nodes.append(prev)
        curr = prev
    chain_nodes.reverse()

    chain_infos: list[dict] = []
    prev_node: Vehicle | None = None
    prev_info: dict | None = None
    for node in chain_nodes:
        info = _compute_single_node_status(
            db,
            node,
            today=today,
            prev_node=prev_node,
            prev_info=prev_info,
        )
        chain_infos.append(info)
        prev_node = node
        prev_info = info

    current_info = chain_infos[-1]
    direct_prev = db.get(Vehicle, v.replaces_vehicle_id) if v.replaces_vehicle_id else None
    replaced_by = db.scalar(
        select(Vehicle).where(Vehicle.replaces_vehicle_id == v.id).order_by(Vehicle.id.asc()).limit(1)
    )

    chain_total_driven_km = sum(item["driven_km"] for item in chain_infos)
    chain_total_allowed_km = current_info["allowed_km"] + sum(item["driven_km"] for item in chain_infos[:-1])
    chain_total_days = sum(item["elapsed_days"] for item in chain_infos)

    return {
        **current_info,
        "replaces_vehicle_id": v.replaces_vehicle_id,
        "replaces_vehicle_name": direct_prev.name if direct_prev else None,
        "replaces_vehicle_plate": direct_prev.plate if direct_prev else None,
        "replaced_by_vehicle_id": replaced_by.id if replaced_by else None,
        "replaced_by_vehicle_name": replaced_by.name if replaced_by else None,
        "replaced_by_vehicle_plate": replaced_by.plate if replaced_by else None,
        "chain": chain_infos,
        "chain_total_driven_km": chain_total_driven_km,
        "chain_total_allowed_km": chain_total_allowed_km,
        "chain_total_days": chain_total_days,
    }


def has_open_fuel_cycle_info(db: Session, v: Vehicle) -> tuple[bool, int | None]:
    """Verifica se il veicolo ha un ciclo carburante aperto con km percorsi o tratte provvisorie."""
    open_cycle = db.scalar(
        select(RefuelCycle)
        .where(RefuelCycle.vehicle_id == v.id, RefuelCycle.status == CycleStatus.OPEN)
        .order_by(RefuelCycle.id.desc())
        .limit(1)
    )
    if open_cycle is not None:
        delta = max(0, v.current_odometer - open_cycle.start_odometer)
        if delta > 0 or D_gt_zero(open_cycle.total_amount_eur):
            return True, delta

    prov_seg = db.scalar(
        select(TripSegment.id)
        .where(
            TripSegment.vehicle_id == v.id,
            TripSegment.status == SegmentStatus.COMPLETED,
            TripSegment.is_unattributed_gap.is_(False),
            TripSegment.cost_status == CostStatus.PROVISIONAL,
        )
        .limit(1)
    )
    if prov_seg is not None:
        return True, None
    return False, None


def D_gt_zero(val) -> bool:
    try:
        return float(val or 0) > 0.0
    except (TypeError, ValueError):
        return False


def replace_vehicle(
    db: Session,
    *,
    old_vehicle_id: int,
    payload: VehicleReplaceIn,
    admin: User,
) -> tuple[Vehicle, Vehicle, int]:
    """
    Sostituzione veicolo mid-rent:
    - Congela la data di fine rent (e i km finali opzionali) sul veicolo uscente.
    - Calcola dinamicamente il saldo km (credito o sforamento) in rollover.
    - Crea una nuova auto sostitutiva oppure collega un veicolo esistente.
    """
    begin_immediate(db)

    old_v = db.get(Vehicle, old_vehicle_id)
    if not old_v:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo uscente non trovato")

    active_trip = db.scalar(
        select(Trip).where(Trip.vehicle_id == old_v.id, Trip.status == TripStatus.ACTIVE)
    )
    if active_trip is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossibile sostituire un veicolo con un viaggio attivo in corso",
        )

    swap_date = payload.swap_date or now_rome().date()
    if payload.old_final_odometer is not None:
        if payload.old_final_odometer < old_v.current_odometer:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"I km finali ({payload.old_final_odometer}) non possono essere inferiori al chilometraggio attuale ({old_v.current_odometer})",
            )
        old_v.current_odometer = payload.old_final_odometer

    old_v.rental_end_date = swap_date
    if payload.archive_old_vehicle:
        old_v.is_active = False
        old_v.status = VehicleStatus.UNAVAILABLE

    db.flush()

    old_status = compute_rental_km_status(db, old_v, as_of=swap_date)
    computed_rollover = int(old_status["net_delta_km"]) if old_status else 0

    if payload.mode == "create":
        if not payload.new_name or not payload.new_make or not payload.new_model or not payload.new_plate:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Nome, marca, modello e targa del nuovo veicolo sono obbligatori",
            )
        plate = payload.new_plate.strip().upper()
        if db.scalar(select(Vehicle).where(Vehicle.plate == plate)):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Targa del nuovo veicolo già registrata")

        eff_budget_id = payload.new_budget_id if payload.new_budget_id is not None else old_v.budget_id
        if eff_budget_id is not None:
            budget_engine.validate_active_budget(db, eff_budget_id)

        eff_start_odo = payload.new_start_odometer if payload.new_start_odometer is not None else 0
        eff_daily_limit = (
            payload.new_daily_km_limit if payload.new_daily_km_limit is not None else old_v.rental_daily_km_limit
        )

        new_v = Vehicle(
            name=payload.new_name.strip(),
            make=payload.new_make.strip(),
            model=payload.new_model.strip(),
            plate=plate,
            current_odometer=eff_start_odo,
            status=VehicleStatus.AVAILABLE,
            insurance_expiry=payload.new_insurance_expiry,
            inspection_expiry=payload.new_inspection_expiry,
            rental_start_date=swap_date,
            rental_daily_km_limit=eff_daily_limit,
            rental_start_odometer=eff_start_odo,
            replaces_vehicle_id=old_v.id,
            rental_rollover_km_override=payload.rollover_km_override,
            budget_id=eff_budget_id,
            notes=payload.new_notes or payload.notes,
        )
        db.add(new_v)
        db.flush()

        # Aggiorna l'eventuale riferimento primario del budget al nuovo veicolo
        if eff_budget_id is not None:
            for b in db.scalars(select(Budget).where(Budget.vehicle_id == old_v.id, Budget.id == eff_budget_id)):
                b.vehicle_id = new_v.id
    else:
        if payload.target_vehicle_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Seleziona il veicolo sostitutivo da collegare",
            )
        new_v = db.get(Vehicle, payload.target_vehicle_id)
        if not new_v or not new_v.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Veicolo sostitutivo non trovato o archiviato",
            )
        validate_replacement_link(db, new_v.id, old_v.id)
        new_v.replaces_vehicle_id = old_v.id
        new_v.rental_start_date = swap_date
        if payload.new_daily_km_limit is not None:
            new_v.rental_daily_km_limit = payload.new_daily_km_limit
        elif new_v.rental_daily_km_limit is None and old_v.rental_daily_km_limit is not None:
            new_v.rental_daily_km_limit = old_v.rental_daily_km_limit
        if payload.new_start_odometer is not None:
            new_v.rental_start_odometer = payload.new_start_odometer
        if payload.rollover_km_override is not None:
            new_v.rental_rollover_km_override = payload.rollover_km_override
        else:
            new_v.rental_rollover_km_override = None
        db.flush()

    eff_rollover = payload.rollover_km_override if payload.rollover_km_override is not None else computed_rollover
    rollover_label = f"+{eff_rollover} km" if eff_rollover >= 0 else f"{eff_rollover} km"
    note_suffix = f" ({payload.notes.strip()})" if payload.notes and payload.notes.strip() else ""

    db.add(
        VehicleEvent(
            vehicle_id=old_v.id,
            event_type="VEHICLE_REPLACED",
            description=(
                f"Sostituito mid-rent da {new_v.name} ({new_v.plate}) il {swap_date.strftime('%d/%m/%Y')} "
                f"• Rollover trasferito: {rollover_label}{note_suffix}"
            ),
            odometer=old_v.current_odometer,
            user_id=admin.id,
        )
    )
    db.add(
        VehicleEvent(
            vehicle_id=new_v.id,
            event_type="VEHICLE_REPLACEMENT_STARTED",
            description=(
                f"Subentrato a {old_v.name} ({old_v.plate}) dal {swap_date.strftime('%d/%m/%Y')} "
                f"• Rollover iniziale: {rollover_label}{note_suffix}"
            ),
            odometer=new_v.current_odometer,
            user_id=admin.id,
        )
    )

    log_audit(
        db,
        user_id=admin.id,
        action="VEHICLE_REPLACED",
        entity_type="vehicle",
        entity_id=old_v.id,
        after={
            "old_vehicle_id": old_v.id,
            "new_vehicle_id": new_v.id,
            "mode": payload.mode,
            "swap_date": swap_date.isoformat(),
            "old_final_odometer": old_v.current_odometer,
            "archive_old_vehicle": payload.archive_old_vehicle,
            "rollover_km": eff_rollover,
        },
        reason=payload.notes,
    )
    from app.services import trip_engine
    trip_engine.renumber_vehicle_trips(db, new_v.id)
    db.commit()
    db.refresh(old_v)
    db.refresh(new_v)
    return old_v, new_v, eff_rollover
