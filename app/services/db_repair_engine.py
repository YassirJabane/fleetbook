from collections import Counter
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import begin_immediate
from app.models.accounting import AccountingEntry
from app.models.budget import Budget
from app.models.enums import (
    AnomalyStatus,
    CostStatus,
    CycleStatus,
    LedgerEntryType,
    RefuelStatus,
    SegmentStatus,
    TripStatus,
    VehicleStatus,
)
from app.models.refuel import Refuel, RefuelCycle
from app.models.trip import Convoy, OdometerAnomaly, Trip, TripSegment
from app.models.vehicle import Vehicle, VehicleEvent
from app.services import convoy_engine, fuel_engine, trip_engine
from app.services.audit_engine import log_audit
from app.utils.time import now_rome, to_rome


def _effective_vehicle_budget_map(db: Session, vehicles: dict[int, Vehicle]) -> dict[int, int]:
    """Restituisce {vehicle_id: budget_id} considerando sia Vehicle.budget_id sia Budget.vehicle_id."""
    vmap: dict[int, int] = {}
    for b in db.scalars(select(Budget).where(Budget.is_active.is_(True), Budget.vehicle_id.is_not(None))):
        if b.vehicle_id is not None:
            vmap[b.vehicle_id] = b.id
    for vid, v in vehicles.items():
        if v.budget_id is not None:
            vmap[vid] = v.budget_id
    return vmap


def _vehicle_max_recorded_odometer(db: Session, vehicle_id: int) -> int | None:
    candidates: list[int] = []
    for t in db.scalars(
        select(Trip).where(Trip.vehicle_id == vehicle_id, Trip.status != TripStatus.CANCELLED)
    ):
        candidates.append(t.end_odometer if t.end_odometer is not None else t.start_odometer)
    for r in db.scalars(
        select(Refuel).where(Refuel.vehicle_id == vehicle_id, Refuel.status == RefuelStatus.ACTIVE)
    ):
        candidates.append(r.odometer)
    return max(candidates) if candidates else None


def run_db_diagnostics(db: Session) -> dict:
    """
    Esegue una scansione completa (in sola lettura) del database per individuare:
    - Anomalie strutturali correggibili automaticamente (`issues`).
    - Avvisi di integrità che richiedono revisione umana (`warnings`).
    """
    vehicles = {v.id: v for v in db.scalars(select(Vehicle).order_by(Vehicle.id.asc()))}
    trips = {t.id: t for t in db.scalars(select(Trip))}
    all_segments = list(db.scalars(select(TripSegment)))
    all_refuels = list(db.scalars(select(Refuel).where(Refuel.status == RefuelStatus.ACTIVE)))

    orphan_segments = 0
    segment_distance_mismatches = 0
    segs_by_trip: dict[int, list[TripSegment]] = {}
    real_segs_by_vehicle: dict[int, list[TripSegment]] = {}

    for seg in all_segments:
        parent = trips.get(seg.trip_id)
        if parent is None:
            orphan_segments += 1
            continue
        if parent.status == TripStatus.CANCELLED and seg.status != SegmentStatus.CANCELLED:
            orphan_segments += 1
            continue
        if seg.status != SegmentStatus.CANCELLED and parent.status != TripStatus.CANCELLED:
            segs_by_trip.setdefault(parent.id, []).append(seg)
            if not seg.is_unattributed_gap and seg.end_odometer is not None:
                real_segs_by_vehicle.setdefault(seg.vehicle_id, []).append(seg)
        if (
            seg.status == SegmentStatus.COMPLETED
            and seg.end_odometer is not None
            and seg.distance_km != (seg.end_odometer - seg.start_odometer)
        ):
            segment_distance_mismatches += 1

    trip_bounds_mismatches = 0
    out_of_order_trip_numbers = 0
    trips_by_vehicle: dict[int, list[Trip]] = {}

    for t in trips.values():
        trips_by_vehicle.setdefault(t.vehicle_id, []).append(t)
        if t.status in (TripStatus.COMPLETED, TripStatus.FORCE_CLOSED):
            t_segs = segs_by_trip.get(t.id, [])
            if t_segs:
                min_s = min(s.start_odometer for s in t_segs)
                ends = [s.end_odometer for s in t_segs if s.end_odometer is not None]
                max_e = max(ends) if ends else None
                if t.start_odometer != min_s or (max_e is not None and t.end_odometer != max_e):
                    trip_bounds_mismatches += 1

    from app.services import rental_engine

    checked_chains: set[int] = set()
    for vid in sorted(trips_by_vehicle):
        if vid in checked_chains:
            continue
        chain_ids = rental_engine.get_vehicle_full_chain_ids(db, vid)
        checked_chains.update(chain_ids)
        rank = {cid: idx for idx, cid in enumerate(chain_ids)}
        real_v_trips: list[Trip] = []
        for cid in chain_ids:
            for t in trips_by_vehicle.get(cid, []):
                if t.status == TripStatus.CANCELLED or t.is_placeholder:
                    if t.trip_number is not None:
                        out_of_order_trip_numbers += 1
                else:
                    real_v_trips.append(t)
        real_v_trips.sort(
            key=lambda t: (
                rank.get(t.vehicle_id, 0),
                t.start_odometer,
                t.end_odometer if t.end_odometer is not None else t.start_odometer,
                to_rome(t.started_at) or now_rome(),
                t.id,
            )
        )
        for idx, t in enumerate(real_v_trips, start=1):
            if t.trip_number != idx:
                out_of_order_trip_numbers += 1

    covered_open_anomalies = 0
    duplicate_placeholders = 0
    for vid, v in vehicles.items():
        real_segs = real_segs_by_vehicle.get(vid, [])
        covered = trip_engine._merge_intervals(
            [(s.start_odometer, s.end_odometer) for s in real_segs if s.end_odometer is not None and s.end_odometer > s.start_odometer]
        )
        for anom in db.scalars(select(OdometerAnomaly).where(OdometerAnomaly.vehicle_id == vid)):
            ph_seg = db.get(TripSegment, anom.placeholder_segment_id) if anom.placeholder_segment_id else None
            if anom.status == AnomalyStatus.OPEN:
                uncovered = trip_engine._subtract_intervals(anom.expected_odometer, anom.actual_odometer, covered)
                if not uncovered or (
                    len(uncovered) == 1
                    and (uncovered[0][0] != anom.expected_odometer or uncovered[0][1] != anom.actual_odometer)
                ):
                    covered_open_anomalies += 1
            elif ph_seg and ph_seg.is_unattributed_gap and ph_seg.status != SegmentStatus.CANCELLED:
                if anom.status == AnomalyStatus.DISMISSED:
                    duplicate_placeholders += 1
                else:
                    uncovered = trip_engine._subtract_intervals(
                        ph_seg.start_odometer, ph_seg.end_odometer or ph_seg.start_odometer, covered
                    )
                    if len(uncovered) == 0 or (
                        ph_seg.end_odometer is not None
                        and sum(b - a for a, b in uncovered) < (ph_seg.end_odometer - ph_seg.start_odometer)
                    ):
                        duplicate_placeholders += 1
            elif anom.status == AnomalyStatus.DISMISSED and anom.placeholder_trip_id:
                ph_trip = trips.get(anom.placeholder_trip_id)
                if ph_trip and ph_trip.is_placeholder and ph_trip.status != TripStatus.CANCELLED:
                    duplicate_placeholders += 1

    stuck_in_use_vehicles = 0
    odometer_behind_vehicles = 0
    for vid, v in vehicles.items():
        has_active = any(t.status == TripStatus.ACTIVE for t in trips_by_vehicle.get(vid, []))
        if v.status == VehicleStatus.IN_USE and not has_active:
            stuck_in_use_vehicles += 1
        max_odo = _vehicle_max_recorded_odometer(db, vid)
        if max_odo is not None and v.current_odometer < max_odo:
            odometer_behind_vehicles += 1

    veh_budget_map = _effective_vehicle_budget_map(db, vehicles)
    missing_refuel_budgets = sum(
        1
        for r in all_refuels
        if r.budget_id is None and r.vehicle_id in veh_budget_map
    )

    stale_convoys = 0
    for c in db.scalars(select(Convoy)):
        c_segs = convoy_engine.get_convoy_segments(db, c.id)
        if len(c_segs) == 0 or (len(c_segs) == 1 and c_segs[0].status != SegmentStatus.ACTIVE):
            stale_convoys += 1

    issues = {
        "orphan_segments": orphan_segments,
        "segment_distance_mismatches": segment_distance_mismatches,
        "trip_bounds_mismatches": trip_bounds_mismatches,
        "covered_open_anomalies": covered_open_anomalies,
        "duplicate_placeholders": duplicate_placeholders,
        "stuck_in_use_vehicles": stuck_in_use_vehicles,
        "odometer_behind_vehicles": odometer_behind_vehicles,
        "missing_refuel_budgets": missing_refuel_budgets,
        "out_of_order_trip_numbers": out_of_order_trip_numbers,
        "stale_convoys": stale_convoys,
    }
    issues["total_fixable"] = sum(issues.values())

    # Avvisi consultivi (non distruttivi: richiedono verifica umana)
    warnings: list[dict] = []

    # 1. Sovrapposizioni chilometriche reali tra segmenti dello stesso veicolo
    for vid, segs in real_segs_by_vehicle.items():
        v = vehicles.get(vid)
        vname = f"{v.name} ({v.plate})" if v else f"#{vid}"
        ordered_segs = sorted(segs, key=lambda s: (s.start_odometer, s.end_odometer or s.start_odometer, s.id))
        for i in range(1, len(ordered_segs)):
            prev_s = ordered_segs[i - 1]
            curr_s = ordered_segs[i]
            assert prev_s.end_odometer is not None and curr_s.end_odometer is not None
            if curr_s.start_odometer < prev_s.end_odometer and prev_s.start_odometer < curr_s.end_odometer:
                warnings.append(
                    {
                        "kind": "OVERLAPPING_SEGMENTS",
                        "severity": "CRITICAL",
                        "vehicle_id": vid,
                        "vehicle_name": vname,
                        "message": (
                            f"Sovrapposizione km su {vname}: seg. #{prev_s.id} ({prev_s.start_odometer}-{prev_s.end_odometer} km) "
                            f"e seg. #{curr_s.id} ({curr_s.start_odometer}-{curr_s.end_odometer} km)."
                        ),
                    }
                )

    # 2. Salti chilometrici enormi / scale contachilometri miste (> 2000 km)
    for vid, v in vehicles.items():
        points: list[int] = []
        for s in real_segs_by_vehicle.get(vid, []):
            points.append(s.start_odometer)
            if s.end_odometer is not None:
                points.append(s.end_odometer)
        for r in all_refuels:
            if r.vehicle_id == vid:
                points.append(r.odometer)
        uniq_pts = sorted(set(points))
        for i in range(1, len(uniq_pts)):
            gap = uniq_pts[i] - uniq_pts[i - 1]
            if gap > 2000:
                warnings.append(
                    {
                        "kind": "LARGE_ODOMETER_JUMP",
                        "severity": "WARNING",
                        "vehicle_id": vid,
                        "vehicle_name": f"{v.name} ({v.plate})",
                        "message": (
                            f"Salto chilometrico anomalo di +{gap:,} km su {v.name} ({v.plate}) "
                            f"tra {uniq_pts[i - 1]:,} e {uniq_pts[i]:,} km (possibile errore scala/cruscotto)."
                        ).replace(",", "."),
                    }
                )

    # 3. Nomi veicolo attivi duplicati
    active_names = Counter(v.name.strip().lower() for v in vehicles.values() if v.is_active)
    for norm_name, cnt in active_names.items():
        if cnt > 1:
            dups = [v for v in vehicles.values() if v.is_active and v.name.strip().lower() == norm_name]
            warnings.append(
                {
                    "kind": "DUPLICATE_VEHICLE_NAME",
                    "severity": "INFO",
                    "vehicle_id": dups[0].id,
                    "vehicle_name": dups[0].name,
                    "message": (
                        f"Nome veicolo duplicato '{dups[0].name}' su {cnt} auto attive "
                        f"({', '.join(d.plate for d in dups)})."
                    ),
                }
            )

    # 4. Cicli carburante consolidati con consumo irrealistico (> 40 km/L o < 3 km/L)
    for cyc in db.scalars(select(RefuelCycle).where(RefuelCycle.status == CycleStatus.CONSOLIDATED)):
        if cyc.total_km and cyc.total_liters and Decimal(str(cyc.total_liters)) > Decimal("0"):
            kml = float(Decimal(cyc.total_km) / Decimal(str(cyc.total_liters)))
            if kml > 40.0 or kml < 3.0:
                v = vehicles.get(cyc.vehicle_id)
                vname = f"{v.name} ({v.plate})" if v else f"#{cyc.vehicle_id}"
                warnings.append(
                    {
                        "kind": "ABNORMAL_FUEL_CYCLE",
                        "severity": "WARNING",
                        "vehicle_id": cyc.vehicle_id,
                        "vehicle_name": vname,
                        "message": (
                            f"Ciclo carburante #{cyc.id} su {vname} ({cyc.start_odometer}->{cyc.end_odometer} km) "
                            f"ha un consumo anomalo di {kml:.1f} km/L."
                        ),
                    }
                )

    return {
        "issues": issues,
        "warnings": warnings,
        "checked_at": now_rome(),
    }


def run_db_repair(db: Session, *, actor_id: int) -> dict:
    """
    Ripara in transazione atomica tutte le incoerenze strutturali rilevabili:
    - Rimuove segmenti orfani e allinea segmenti di viaggi annullati.
    - Riallinea distanze segmenti e confini km dei viaggi.
    - Riconcilia anomalie chilometriche già coperte e placeholder ridondanti.
    - Riallinea stato/odometro veicoli, budget rifornimenti e convogli vuoti.
    - Rinumera tutti i viaggi per veicolo in ordine chilometrico e ricalcola cicli/contabilità.
    """
    begin_immediate(db)

    fixed = {
        "orphan_segments_fixed": 0,
        "segment_distances_fixed": 0,
        "trip_bounds_fixed": 0,
        "anomalies_resolved": 0,
        "anomalies_shrunk": 0,
        "placeholders_cleaned": 0,
        "vehicles_status_fixed": 0,
        "vehicles_odometer_fixed": 0,
        "refuels_budget_backfilled": 0,
        "convoys_cleaned": 0,
        "vehicles_renumbered": 0,
        "vehicles_cycles_recalculated": 0,
    }

    # 1. Segmenti orfani o legati a viaggi annullati
    trip_ids = set(db.scalars(select(Trip.id)))
    cancelled_trip_ids = set(db.scalars(select(Trip.id).where(Trip.status == TripStatus.CANCELLED)))
    for seg in list(db.scalars(select(TripSegment))):
        if seg.trip_id not in trip_ids:
            for e in db.scalars(select(AccountingEntry).where(AccountingEntry.segment_id == seg.id)):
                e.segment_id = None
            db.delete(seg)
            fixed["orphan_segments_fixed"] += 1
        elif seg.trip_id in cancelled_trip_ids and seg.status != SegmentStatus.CANCELLED:
            seg.status = SegmentStatus.CANCELLED
            seg.cost_status = CostStatus.CANCELLED
            seg.convoy_id = None
            fixed["orphan_segments_fixed"] += 1
    db.flush()

    # 2. Distanze segmenti e confini km viaggi
    for seg in db.scalars(
        select(TripSegment).where(
            TripSegment.status == SegmentStatus.COMPLETED,
            TripSegment.end_odometer.is_not(None),
        )
    ):
        assert seg.end_odometer is not None
        expected_dist = seg.end_odometer - seg.start_odometer
        if seg.distance_km != expected_dist:
            seg.distance_km = expected_dist
            fixed["segment_distances_fixed"] += 1

    for t in db.scalars(select(Trip).where(Trip.status.in_([TripStatus.COMPLETED, TripStatus.FORCE_CLOSED]))):
        t_segs = list(
            db.scalars(
                select(TripSegment).where(
                    TripSegment.trip_id == t.id,
                    TripSegment.status != SegmentStatus.CANCELLED,
                )
            )
        )
        if not t_segs:
            continue
        min_s = min(s.start_odometer for s in t_segs)
        ends = [s.end_odometer for s in t_segs if s.end_odometer is not None]
        max_e = max(ends) if ends else None
        if t.start_odometer != min_s or (max_e is not None and t.end_odometer != max_e):
            t.start_odometer = min_s
            if max_e is not None:
                t.end_odometer = max_e
            fixed["trip_bounds_fixed"] += 1
    db.flush()

    # 3. Riconciliazione anomalie chilometriche & placeholder per ogni veicolo
    vehicles = list(db.scalars(select(Vehicle).order_by(Vehicle.id.asc())))
    for v in vehicles:
        rec = trip_engine.reconcile_vehicle_anomalies(db, v.id, actor_id=actor_id)
        fixed["anomalies_resolved"] += rec["resolved_open"]
        fixed["anomalies_shrunk"] += rec["shrunk_open"]
        fixed["placeholders_cleaned"] += rec["cleaned_placeholders"]

    # 4. Stato veicoli bloccati IN_USE e odometro dietro max registrato
    for v in vehicles:
        active_trip = db.scalar(
            select(Trip.id).where(Trip.vehicle_id == v.id, Trip.status == TripStatus.ACTIVE).limit(1)
        )
        if v.status == VehicleStatus.IN_USE and active_trip is None:
            v.status = VehicleStatus.AVAILABLE if v.is_active else VehicleStatus.UNAVAILABLE
            db.add(
                VehicleEvent(
                    vehicle_id=v.id,
                    event_type="DB_REPAIR_STATUS",
                    description="Stato veicolo ripristinato automaticamente (nessun viaggio attivo)",
                    odometer=v.current_odometer,
                    user_id=actor_id,
                )
            )
            fixed["vehicles_status_fixed"] += 1

        max_odo = _vehicle_max_recorded_odometer(db, v.id)
        if max_odo is not None and v.current_odometer < max_odo:
            v.current_odometer = max_odo
            fixed["vehicles_odometer_fixed"] += 1

    # 5. Backfill budget_id sui rifornimenti attivi privi di budget su veicoli assegnati a un gruppo
    veh_map = {v.id: v for v in vehicles}
    veh_budget_map = _effective_vehicle_budget_map(db, veh_map)
    for r in db.scalars(select(Refuel).where(Refuel.status == RefuelStatus.ACTIVE, Refuel.budget_id.is_(None))):
        eff_bid = veh_budget_map.get(r.vehicle_id)
        if eff_bid is not None:
            r.budget_id = eff_bid
            for entry in db.scalars(
                select(AccountingEntry).where(
                    AccountingEntry.refuel_id == r.id,
                    AccountingEntry.entry_type == LedgerEntryType.FUEL_ADVANCE,
                    AccountingEntry.is_reversed.is_(False),
                    AccountingEntry.budget_id.is_(None),
                )
            ):
                entry.budget_id = eff_bid
            fixed["refuels_budget_backfilled"] += 1

    # 6. Pulizia convogli vuoti o rimasti con 1 solo segmento completato
    for c in list(db.scalars(select(Convoy))):
        before_exists = db.get(Convoy, c.id) is not None
        convoy_engine.cleanup_empty_convoy(db, c.id)
        if before_exists and db.get(Convoy, c.id) is None:
            fixed["convoys_cleaned"] += 1

    # 7. Rinumerazione progressivi viaggio in ordine chilometrico
    fixed["vehicles_renumbered"] = trip_engine.renumber_all_vehicles_trips(db)

    # 8. Ricalcolo cicli Full-to-Full e contabilità per ogni veicolo
    for v in vehicles:
        fuel_engine.recalculate_vehicle_cycles(db, v.id, actor_id=actor_id)
        fixed["vehicles_cycles_recalculated"] += 1

    log_audit(
        db,
        user_id=actor_id,
        action="DB_REPAIR_EXECUTED",
        entity_type="system",
        after=fixed,
    )
    db.commit()

    return {
        "fixed": fixed,
        "diagnostics_after": run_db_diagnostics(db),
    }
