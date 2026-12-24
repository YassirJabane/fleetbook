from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import begin_immediate
from app.models.enums import (
    CostStatus,
    CycleStatus,
    NotificationSeverity,
    RefuelStatus,
    RefuelType,
    SegmentStatus,
    TripType,
)
from app.models.refuel import Refuel, RefuelCycle
from app.models.trip import TripPassenger, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleEvent
from app.services import accounting_engine, budget_engine, convoy_engine
from app.services.audit_engine import log_audit
from app.services.notification_engine import create_notification
from app.utils.money import (
    ZERO,
    D,
    format_zar_audit_tag,
    quantize_eur,
    quantize_exchange_rate,
    quantize_liters,
    quantize_price_liter,
    quantize_unit_cost,
    split_amount_equally,
)
from app.utils.time import now_rome, to_rome


def _latest_consolidated_cost_per_km(cycles: list[RefuelCycle]) -> Decimal | None:
    consolidated = [c for c in cycles if c.status == CycleStatus.CONSOLIDATED and c.cost_per_km is not None]
    if not consolidated:
        return None
    consolidated.sort(key=lambda c: (c.end_odometer or 0, c.id))
    return D(consolidated[-1].cost_per_km)


def recalculate_vehicle_cycles(
    db: Session,
    vehicle_id: int,
    actor_id: int | None = None,
) -> list[RefuelCycle]:
    """
    Motore Full-to-Full indipendente dal frontend:
    - Ricostruisce tutti i cicli tra pieni completi consecutivi per il veicolo.
    - Include tutti i rifornimenti parziali effettuati nell'intervallo del ciclo.
    - Rileva anomalie (inversioni km/data, pieni duplicati a 0 km, cicli con importo <= 0)
      senza produrre costi apparentemente esatti.
    - Aggiorna tutti i TripSegment completati del veicolo (CONSOLIDATED / PROVISIONAL / ANOMALY)
      e sincronizza il ledger contabile tramite storni/nuove scritture.
    """
    # Scollega prima eventuali riferimenti per poter rigenerare la proiezione dei cicli
    for r in db.scalars(select(Refuel).where(Refuel.vehicle_id == vehicle_id)):
        r.cycle_id = None
    for s in db.scalars(select(TripSegment).where(TripSegment.vehicle_id == vehicle_id)):
        s.refuel_cycle_id = None
    db.flush()

    db.execute(delete(RefuelCycle).where(RefuelCycle.vehicle_id == vehicle_id))
    db.flush()

    active_refuels = list(
        db.scalars(
            select(Refuel)
            .where(Refuel.vehicle_id == vehicle_id, Refuel.status == RefuelStatus.ACTIVE)
            .order_by(Refuel.odometer.asc(), Refuel.refuel_date.asc(), Refuel.id.asc())
        )
    )

    # Controllo coerenza cronologica / chilometrica (normalizzando a Europe/Rome per SQLite)
    chrono_refuels = sorted(
        active_refuels,
        key=lambda r: (to_rome(r.refuel_date), r.odometer, r.id),
    )
    anomaly_refuel_ids: set[int] = set()
    for idx in range(1, len(chrono_refuels)):
        prev_r = chrono_refuels[idx - 1]
        curr_r = chrono_refuels[idx]
        curr_dt = to_rome(curr_r.refuel_date)
        prev_dt = to_rome(prev_r.refuel_date)
        if (
            curr_dt is not None
            and prev_dt is not None
            and curr_r.odometer < prev_r.odometer
            and (curr_dt - prev_dt) > timedelta(minutes=1)
        ):
            anomaly_refuel_ids.add(prev_r.id)
            anomaly_refuel_ids.add(curr_r.id)

    created_cycles: list[RefuelCycle] = []

    vehicle = db.get(Vehicle, vehicle_id)
    completed_segments = list(
        db.scalars(
            select(TripSegment)
            .where(TripSegment.vehicle_id == vehicle_id, TripSegment.status == SegmentStatus.COMPLETED)
            .order_by(TripSegment.start_odometer.asc(), TripSegment.id.asc())
        )
    )

    if active_refuels:
        full_indices = [i for i, r in enumerate(active_refuels) if r.refuel_type == RefuelType.FULL]

        if not full_indices:
            # Solo rifornimenti parziali senza ancora un pieno iniziale
            total_amt = quantize_eur(sum((D(r.amount_eur) for r in active_refuels), ZERO))
            total_lit = quantize_liters(sum((D(r.liters) for r in active_refuels), Decimal("0")))
            has_anom = any(r.id in anomaly_refuel_ids for r in active_refuels)
            c = RefuelCycle(
                vehicle_id=vehicle_id,
                start_refuel_id=None,
                end_refuel_id=None,
                start_odometer=active_refuels[0].odometer,
                end_odometer=None,
                total_km=None,
                total_amount_eur=total_amt,
                total_liters=total_lit,
                cost_per_km=None,
                status=CycleStatus.ANOMALY if has_anom else CycleStatus.OPEN,
                anomaly_reason="Inversione chilometrica rispetto alle date registrate" if has_anom else None,
            )
            db.add(c)
            db.flush()
            for r in active_refuels:
                r.cycle_id = c.id
            created_cycles.append(c)
        else:
            first_full_idx = full_indices[0]
            f_first = active_refuels[first_full_idx]
            pre_refuels = active_refuels[:first_full_idx]

            # Ancoraggio ciclo iniziale fino al primo pieno completo (rent start o primo viaggio reale)
            initial_start_odo: int | None = None
            if (
                vehicle is not None
                and vehicle.rental_start_odometer is not None
                and vehicle.rental_start_odometer < f_first.odometer
            ):
                initial_start_odo = vehicle.rental_start_odometer
            else:
                real_pre_starts = [
                    s.start_odometer
                    for s in completed_segments
                    if not s.is_unattributed_gap
                    and s.end_odometer is not None
                    and s.start_odometer < f_first.odometer
                ]
                if real_pre_starts:
                    initial_start_odo = min(real_pre_starts)
            if initial_start_odo is not None and pre_refuels and pre_refuels[0].odometer < f_first.odometer:
                initial_start_odo = min(initial_start_odo, pre_refuels[0].odometer)

            if initial_start_odo is not None and initial_start_odo < f_first.odometer:
                init_cycle_refuels = [*pre_refuels, f_first]
                init_amt = quantize_eur(sum((D(r.amount_eur) for r in init_cycle_refuels), ZERO))
                init_lit = quantize_liters(sum((D(r.liters) for r in init_cycle_refuels), Decimal("0")))
                init_km = f_first.odometer - initial_start_odo

                init_anom_reasons: list[str] = []
                if init_km <= 0:
                    init_anom_reasons.append(
                        f"Distanza nulla o negativa nel ciclo iniziale ({initial_start_odo} -> {f_first.odometer} km)"
                    )
                if any(r.id in anomaly_refuel_ids for r in init_cycle_refuels):
                    init_anom_reasons.append("Inversione chilometrica/temporale nei rifornimenti del ciclo")
                if init_amt <= ZERO:
                    init_anom_reasons.append("Importo totale del ciclo non positivo")

                if init_anom_reasons:
                    c_init = RefuelCycle(
                        vehicle_id=vehicle_id,
                        start_refuel_id=None,
                        end_refuel_id=f_first.id,
                        start_odometer=initial_start_odo,
                        end_odometer=f_first.odometer,
                        total_km=init_km,
                        total_amount_eur=init_amt,
                        total_liters=init_lit,
                        cost_per_km=None,
                        status=CycleStatus.ANOMALY,
                        anomaly_reason="; ".join(init_anom_reasons),
                    )
                else:
                    c_init = RefuelCycle(
                        vehicle_id=vehicle_id,
                        start_refuel_id=None,
                        end_refuel_id=f_first.id,
                        start_odometer=initial_start_odo,
                        end_odometer=f_first.odometer,
                        total_km=init_km,
                        total_amount_eur=init_amt,
                        total_liters=init_lit,
                        cost_per_km=quantize_unit_cost(init_amt / Decimal(init_km)),
                        status=CycleStatus.CONSOLIDATED,
                        closed_at=f_first.refuel_date,
                    )
                db.add(c_init)
                db.flush()
                for r in init_cycle_refuels:
                    r.cycle_id = c_init.id
                created_cycles.append(c_init)
            elif first_full_idx > 0:
                # Eventuali rifornimenti parziali precedenti al primo pieno completo senza partenza nota
                pre_amt = quantize_eur(sum((D(r.amount_eur) for r in pre_refuels), ZERO))
                pre_lit = quantize_liters(sum((D(r.liters) for r in pre_refuels), Decimal("0")))
                c_pre = RefuelCycle(
                    vehicle_id=vehicle_id,
                    start_refuel_id=None,
                    end_refuel_id=f_first.id,
                    start_odometer=pre_refuels[0].odometer,
                    end_odometer=f_first.odometer,
                    total_km=None,
                    total_amount_eur=pre_amt,
                    total_liters=pre_lit,
                    cost_per_km=None,
                    status=CycleStatus.OPEN,
                    anomaly_reason=None,
                )
                db.add(c_pre)
                db.flush()
                for r in pre_refuels:
                    r.cycle_id = c_pre.id
                created_cycles.append(c_pre)

            # Cicli tra pieni completi consecutivi F_{i-1} -> F_i
            for pos in range(1, len(full_indices)):
                i_start = full_indices[pos - 1]
                i_end = full_indices[pos]
                f_start = active_refuels[i_start]
                f_end = active_refuels[i_end]

                between_partials = active_refuels[i_start + 1 : i_end]
                cycle_refuels = [*between_partials, f_end]

                total_amt = quantize_eur(sum((D(r.amount_eur) for r in cycle_refuels), ZERO))
                total_lit = quantize_liters(sum((D(r.liters) for r in cycle_refuels), Decimal("0")))
                km_diff = f_end.odometer - f_start.odometer

                anom_reasons: list[str] = []
                if km_diff <= 0:
                    anom_reasons.append(
                        f"Distanza nulla o negativa tra pieni ({f_start.odometer} -> {f_end.odometer} km)"
                    )
                if f_start.id in anomaly_refuel_ids or any(r.id in anomaly_refuel_ids for r in cycle_refuels):
                    anom_reasons.append("Inversione chilometrica/temporale nei rifornimenti del ciclo")
                if total_amt <= ZERO:
                    anom_reasons.append("Importo totale del ciclo non positivo")

                if anom_reasons:
                    c = RefuelCycle(
                        vehicle_id=vehicle_id,
                        start_refuel_id=f_start.id,
                        end_refuel_id=f_end.id,
                        start_odometer=f_start.odometer,
                        end_odometer=f_end.odometer,
                        total_km=km_diff,
                        total_amount_eur=total_amt,
                        total_liters=total_lit,
                        cost_per_km=None,
                        status=CycleStatus.ANOMALY,
                        anomaly_reason="; ".join(anom_reasons),
                    )
                else:
                    cost_per_km = quantize_unit_cost(total_amt / Decimal(km_diff))
                    c = RefuelCycle(
                        vehicle_id=vehicle_id,
                        start_refuel_id=f_start.id,
                        end_refuel_id=f_end.id,
                        start_odometer=f_start.odometer,
                        end_odometer=f_end.odometer,
                        total_km=km_diff,
                        total_amount_eur=total_amt,
                        total_liters=total_lit,
                        cost_per_km=cost_per_km,
                        status=CycleStatus.CONSOLIDATED,
                        closed_at=f_end.refuel_date,
                    )
                db.add(c)
                db.flush()
                for r in cycle_refuels:
                    r.cycle_id = c.id
                created_cycles.append(c)

            # Ciclo aperto dopo l'ultimo pieno completo
            last_full_idx = full_indices[-1]
            last_full = active_refuels[last_full_idx]
            trailing_partials = active_refuels[last_full_idx + 1 :]
            trailing_amt = quantize_eur(sum((D(r.amount_eur) for r in trailing_partials), ZERO))
            trailing_lit = quantize_liters(sum((D(r.liters) for r in trailing_partials), Decimal("0")))
            has_trailing_anom = last_full.id in anomaly_refuel_ids or any(
                r.id in anomaly_refuel_ids for r in trailing_partials
            )
            c_open = RefuelCycle(
                vehicle_id=vehicle_id,
                start_refuel_id=last_full.id,
                end_refuel_id=None,
                start_odometer=last_full.odometer,
                end_odometer=None,
                total_km=None,
                total_amount_eur=trailing_amt,
                total_liters=trailing_lit,
                cost_per_km=None,
                status=CycleStatus.ANOMALY if has_trailing_anom else CycleStatus.OPEN,
                anomaly_reason=(
                    "Inversione chilometrica/temporale nei rifornimenti successivi all'ultimo pieno"
                    if has_trailing_anom
                    else None
                ),
            )
            db.add(c_open)
            db.flush()
            if last_full.cycle_id is None:
                last_full.cycle_id = c_open.id
            for r in trailing_partials:
                r.cycle_id = c_open.id
            created_cycles.append(c_open)

    # Notifica amministratori se presenti cicli in anomalia
    anomalies = [c for c in created_cycles if c.status == CycleStatus.ANOMALY]
    if anomalies:
        create_notification(
            db,
            target_role="admin",
            severity=NotificationSeverity.WARNING,
            title="Anomalia ciclo carburante rilevata",
            message=f"Veicolo #{vehicle_id}: {anomalies[0].anomaly_reason}",
            entity_type="vehicle",
            entity_id=vehicle_id,
            notify_telegram=True,
        )

    # Aggiorna tutti i segmenti completati del veicolo
    est_rate = _latest_consolidated_cost_per_km(created_cycles)
    segments = completed_segments

    for seg in segments:
        if seg.is_unattributed_gap:
            seg.cost_status = CostStatus.PROVISIONAL
            seg.total_cost = None
            seg.unit_cost_per_km = None
            accounting_engine.sync_segment_accounting(db, seg, actor_id=actor_id)
            continue

        s_start = seg.start_odometer
        s_end = seg.end_odometer if seg.end_odometer is not None else seg.start_odometer
        dist = seg.distance_km if seg.distance_km is not None else max(0, s_end - s_start)

        if dist == 0:
            matching_cons = next(
                (
                    c
                    for c in created_cycles
                    if c.status == CycleStatus.CONSOLIDATED
                    and c.end_odometer is not None
                    and c.start_odometer <= s_start <= c.end_odometer
                ),
                None,
            )
            if matching_cons:
                seg.cost_status = CostStatus.CONSOLIDATED
                seg.refuel_cycle_id = matching_cons.id
                seg.unit_cost_per_km = matching_cons.cost_per_km
                seg.total_cost = ZERO
                seg.estimated_unit_cost = None
                seg.estimated_cost = None
            else:
                seg.cost_status = CostStatus.PROVISIONAL
                seg.unit_cost_per_km = None
                seg.total_cost = None
                seg.estimated_unit_cost = est_rate
                seg.estimated_cost = ZERO if est_rate is not None else None
            accounting_engine.sync_segment_accounting(db, seg, actor_id=actor_id)
            continue

        # Calcolo overlap con cicli definiti (start_odometer .. end_odometer o aperto)
        overlapping_cycles: list[tuple[RefuelCycle, int]] = []
        for c in created_cycles:
            c_start = c.start_odometer
            c_end = c.end_odometer if c.end_odometer is not None else 10**9
            ov_start = max(s_start, c_start)
            ov_end = min(s_end, c_end)
            if ov_end > ov_start:
                overlapping_cycles.append((c, ov_end - ov_start))

        # Verifica se tocca un ciclo in anomalia
        anomaly_cycle = next((c for c, _ in overlapping_cycles if c.status == CycleStatus.ANOMALY), None)
        if anomaly_cycle is not None:
            seg.cost_status = CostStatus.ANOMALY
            seg.refuel_cycle_id = anomaly_cycle.id
            seg.unit_cost_per_km = None
            seg.total_cost = None
            seg.estimated_unit_cost = None
            seg.estimated_cost = None
            accounting_engine.sync_segment_accounting(
                db, seg, actor_id=actor_id, reason="Ciclo carburante in anomalia"
            )
            continue

        consolidated_overlaps = [
            (c, km)
            for c, km in overlapping_cycles
            if c.status == CycleStatus.CONSOLIDATED and c.cost_per_km is not None
        ]
        covered_km = sum(km for _, km in consolidated_overlaps)

        if covered_km == dist and consolidated_overlaps:
            raw_cost = sum((Decimal(km) * D(c.cost_per_km) for c, km in consolidated_overlaps), ZERO)
            total_cost = quantize_eur(raw_cost)
            unit_cost = quantize_unit_cost(raw_cost / Decimal(dist))
            primary_cycle = max(consolidated_overlaps, key=lambda item: item[1])[0]

            seg.cost_status = CostStatus.CONSOLIDATED
            seg.refuel_cycle_id = primary_cycle.id
            seg.unit_cost_per_km = unit_cost
            seg.total_cost = total_cost
            seg.estimated_unit_cost = None
            seg.estimated_cost = None
        else:
            open_cycle = next((c for c, _ in overlapping_cycles if c.status == CycleStatus.OPEN), None)
            seg.cost_status = CostStatus.PROVISIONAL
            seg.refuel_cycle_id = open_cycle.id if open_cycle else None
            seg.unit_cost_per_km = None
            seg.total_cost = None
            if est_rate is not None:
                seg.estimated_unit_cost = est_rate
                seg.estimated_cost = quantize_eur(Decimal(dist) * est_rate)
            else:
                seg.estimated_unit_cost = None
                seg.estimated_cost = None

        accounting_engine.sync_segment_accounting(db, seg, actor_id=actor_id)

    db.flush()
    return created_cycles


def _round_pct(part: Decimal, total: Decimal) -> float:
    if total <= Decimal("0"):
        return 0.0
    return float(((part / total) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _allocate_amount_proportionally(
    total: Decimal,
    items: list[tuple[int, Decimal]],
) -> dict[int, Decimal]:
    """
    Ripartisce `total` in modo proporzionale rispetto ai pesi positivi di `items`
    usando il metodo dei resti maggiori (ROUND_DOWN + assegnazione centesimi residui).
    La somma delle quote restituite coincide esattamente con quantize_eur(total).
    """
    target = quantize_eur(total)
    if target <= ZERO or not items:
        return {item_id: ZERO for item_id, _ in items}

    positive_items = [(item_id, D(weight)) for item_id, weight in items if D(weight) > ZERO]
    weight_sum = sum((w for _, w in positive_items), ZERO)
    if weight_sum <= ZERO:
        return {item_id: ZERO for item_id, _ in items}

    result: dict[int, Decimal] = {item_id: ZERO for item_id, _ in items}
    remainders: list[tuple[Decimal, Decimal, int]] = []
    allocated_sum = ZERO

    for item_id, weight in positive_items:
        raw_share = (target * weight) / weight_sum
        floored = raw_share.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        rem = raw_share - floored
        result[item_id] = floored
        allocated_sum += floored
        remainders.append((rem, weight, item_id))

    cents_left = int(((target - allocated_sum) * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP))
    remainders.sort(key=lambda t: (-t[0], -t[1], t[2]))
    for idx in range(max(0, cents_left)):
        item_id = remainders[idx % len(remainders)][2]
        result[item_id] = quantize_eur(result[item_id] + Decimal("0.01"))

    return result


def compute_cycle_breakdown(
    db: Session,
    cycle: RefuelCycle,
    users_map: dict[int, str] | None = None,
) -> dict:
    """
    Calcola la spartizione percentuale ed economica di un ciclo carburante
    (sia consolidato che aperto in anteprima) tra utilizzo personale, lavorativo ed eventuale residuo non registrato.
    """
    if users_map is None:
        users_map = {u.id: u.full_name for u in db.scalars(select(User))}

    c_start = cycle.start_odometer
    c_end = cycle.end_odometer if cycle.end_odometer is not None else 10**9

    segments = list(
        db.scalars(
            select(TripSegment)
            .where(
                TripSegment.vehicle_id == cycle.vehicle_id,
                TripSegment.status == SegmentStatus.COMPLETED,
                TripSegment.is_unattributed_gap.is_(False),
            )
            .order_by(TripSegment.start_odometer.asc(), TripSegment.id.asc())
        )
    )

    cycle_refuels = list(
        db.scalars(
            select(Refuel)
            .where(Refuel.cycle_id == cycle.id, Refuel.status == RefuelStatus.ACTIVE)
            .order_by(Refuel.odometer.asc(), Refuel.id.asc())
        )
    )

    payers: list[dict] = []
    for r in cycle_refuels:
        orig_curr = r.original_currency or "EUR"
        orig_amt = quantize_eur(r.original_amount if r.original_amount is not None else r.amount_eur)
        payers.append(
            {
                "refuel_id": r.id,
                "payer_id": r.payer_id,
                "payer_name": users_map.get(r.payer_id, f"#{r.payer_id}"),
                "amount_eur": str(quantize_eur(r.amount_eur)),
                "original_currency": orig_curr,
                "original_amount": str(orig_amt),
                "exchange_rate_zar_per_eur": (
                    str(r.exchange_rate_zar_per_eur) if r.exchange_rate_zar_per_eur is not None else None
                ),
                "liters": str(r.liters),
                "refuel_type": r.refuel_type.value,
                "odometer": r.odometer,
                "work_entity_credit_eur": None,
            }
        )

    is_consolidated = cycle.status == CycleStatus.CONSOLIDATED and cycle.cost_per_km is not None
    is_open = cycle.status == CycleStatus.OPEN

    work_km = 0
    work_segments = 0
    work_amount_eur = ZERO
    has_work_cost = False
    work_by_driver: dict[int, int] = {}
    work_user_buckets: dict[int, dict] = {}

    personal_km = 0
    user_buckets: dict[int, dict] = {}

    for seg in segments:
        s_start = seg.start_odometer
        s_end = seg.end_odometer if seg.end_odometer is not None else seg.start_odometer
        ov_start = max(s_start, c_start)
        ov_end = min(s_end, c_end)
        if ov_end <= ov_start:
            continue
        ov_km = ov_end - ov_start

        seg_cycle_cost: Decimal | None = None
        if is_consolidated and cycle.cost_per_km is not None:
            if (
                seg.distance_km == ov_km
                and seg.cost_status == CostStatus.CONSOLIDATED
                and seg.total_cost is not None
            ):
                seg_cycle_cost = quantize_eur(seg.total_cost)
            else:
                seg_cycle_cost = quantize_eur(Decimal(ov_km) * D(cycle.cost_per_km))
        elif is_open:
            if seg.distance_km == ov_km and seg.estimated_cost is not None:
                seg_cycle_cost = quantize_eur(seg.estimated_cost)
            elif seg.estimated_unit_cost is not None:
                seg_cycle_cost = quantize_eur(Decimal(ov_km) * D(seg.estimated_unit_cost))

        if seg.trip_type == TripType.WORK:
            work_km += ov_km
            work_segments += 1
            if seg.driver_id is not None:
                work_by_driver[seg.driver_id] = work_by_driver.get(seg.driver_id, 0) + ov_km
                own_participants = set(convoy_engine.get_segment_own_participants(db, seg))
                participants = convoy_engine.get_segment_effective_participants(db, seg)
                n_occ = len(participants)
                km_share = Decimal(ov_km) / Decimal(n_occ)
                cost_shares = (
                    split_amount_equally(seg_cycle_cost, participants)
                    if seg_cycle_cost is not None and seg_cycle_cost > ZERO
                    else {}
                )
                for uid in participants:
                    wb = work_user_buckets.setdefault(
                        uid,
                        {
                            "user_id": uid,
                            "full_name": users_map.get(uid, f"#{uid}"),
                            "weighted_km": Decimal("0"),
                            "raw_km": 0,
                            "amount_eur": ZERO,
                            "has_cost": False,
                            "segments_count": 0,
                        },
                    )
                    wb["weighted_km"] += km_share
                    if uid in own_participants:
                        wb["raw_km"] += ov_km
                    wb["segments_count"] += 1
                    if uid in cost_shares:
                        wb["amount_eur"] = quantize_eur(wb["amount_eur"] + cost_shares[uid])
                        wb["has_cost"] = True
            if seg_cycle_cost is not None:
                work_amount_eur = quantize_eur(work_amount_eur + seg_cycle_cost)
                has_work_cost = True
        elif seg.trip_type == TripType.PERSONAL and seg.driver_id is not None:
            own_participants = set(convoy_engine.get_segment_own_participants(db, seg))
            participants = convoy_engine.get_segment_effective_participants(db, seg)
            n_occ = len(participants)
            personal_km += ov_km
            km_share = Decimal(ov_km) / Decimal(n_occ)
            cost_shares = (
                split_amount_equally(seg_cycle_cost, participants)
                if seg_cycle_cost is not None and seg_cycle_cost > ZERO
                else {}
            )
            for uid in participants:
                bucket = user_buckets.setdefault(
                    uid,
                    {
                        "user_id": uid,
                        "full_name": users_map.get(uid, f"#{uid}"),
                        "weighted_km": Decimal("0"),
                        "raw_km": 0,
                        "amount_eur": ZERO,
                        "has_cost": False,
                        "segments_count": 0,
                    },
                )
                bucket["weighted_km"] += km_share
                if uid in own_participants:
                    bucket["raw_km"] += ov_km
                bucket["segments_count"] += 1
                if uid in cost_shares:
                    bucket["amount_eur"] = quantize_eur(bucket["amount_eur"] + cost_shares[uid])
                    bucket["has_cost"] = True

    attributed_km = work_km + personal_km
    if is_consolidated and cycle.total_km is not None and cycle.total_km > 0:
        unattributed_km = max(0, cycle.total_km - attributed_km)
        has_overlap_warning = attributed_km > cycle.total_km
        denom_km = Decimal(max(cycle.total_km, attributed_km))
        sum_personal_eur = quantize_eur(sum((b["amount_eur"] for b in user_buckets.values()), ZERO))
        attributed_eur = quantize_eur(work_amount_eur + sum_personal_eur)
        unattributed_eur: Decimal | None = (
            quantize_eur(max(ZERO, D(cycle.total_amount_eur) - attributed_eur))
            if unattributed_km > 0
            else ZERO
        )
    else:
        unattributed_km = 0
        has_overlap_warning = False
        denom_km = Decimal(attributed_km) if attributed_km > 0 else Decimal("0")
        unattributed_eur = None

    user_shares: list[dict] = []
    for bucket in user_buckets.values():
        w_km = bucket["weighted_km"].quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        pct = _round_pct(bucket["weighted_km"], denom_km)
        amt_str = str(bucket["amount_eur"]) if (is_consolidated or bucket["has_cost"]) else None
        user_shares.append(
            {
                "user_id": bucket["user_id"],
                "full_name": bucket["full_name"],
                "weighted_km": float(w_km),
                "raw_km": bucket["raw_km"],
                "usage_pct": pct,
                "amount_eur": amt_str,
                "segments_count": bucket["segments_count"],
            }
        )
    user_shares.sort(key=lambda item: (-D(item["amount_eur"] or "0"), -item["usage_pct"], item["full_name"]))

    work_user_shares: list[dict] = []
    for wb in work_user_buckets.values():
        w_km = wb["weighted_km"].quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        pct = _round_pct(wb["weighted_km"], denom_km)
        amt_str = str(wb["amount_eur"]) if (is_consolidated or wb["has_cost"]) else None
        work_user_shares.append(
            {
                "user_id": wb["user_id"],
                "full_name": wb["full_name"],
                "weighted_km": float(w_km),
                "raw_km": wb["raw_km"],
                "usage_pct": pct,
                "amount_eur": amt_str,
                "segments_count": wb["segments_count"],
            }
        )
    work_user_shares.sort(key=lambda item: (-D(item["amount_eur"] or "0"), -item["usage_pct"], item["full_name"]))

    work_drivers = [
        {
            "user_id": uid,
            "full_name": users_map.get(uid, f"#{uid}"),
            "km": km,
            "usage_pct": _round_pct(Decimal(km), denom_km),
        }
        for uid, km in sorted(work_by_driver.items(), key=lambda x: (-x[1], users_map.get(x[0], "")))
    ]

    work_pct = _round_pct(Decimal(work_km), denom_km)
    unattributed_pct = _round_pct(Decimal(unattributed_km), denom_km) if unattributed_km > 0 else 0.0

    work_payer_credits: list[dict] = []
    if cycle_refuels:
        if (is_consolidated or has_work_cost) and work_amount_eur > ZERO:
            alloc = _allocate_amount_proportionally(
                work_amount_eur,
                [(r.id, D(r.amount_eur)) for r in cycle_refuels],
            )
            for p_obj, r in zip(payers, cycle_refuels):
                owed = quantize_eur(alloc.get(r.id, ZERO))
                p_obj["work_entity_credit_eur"] = str(owed)
                if owed > ZERO:
                    work_payer_credits.append(
                        {
                            "refuel_id": r.id,
                            "refuel_date": r.refuel_date,
                            "payer_id": r.payer_id,
                            "payer_name": users_map.get(r.payer_id, f"#{r.payer_id}"),
                            "refuel_amount_eur": str(quantize_eur(r.amount_eur)),
                            "odometer": r.odometer,
                            "refuel_type": r.refuel_type.value,
                            "entity_owed_eur": str(owed),
                            "work_pct": work_pct,
                            "work_km": work_km,
                            "cycle_total_km": cycle.total_km,
                        }
                    )
        elif is_consolidated:
            for p_obj in payers:
                p_obj["work_entity_credit_eur"] = "0.00"

    slices: list[dict] = []
    for us in user_shares:
        slices.append(
            {
                "kind": "PERSONAL",
                "label": us["full_name"],
                "user_id": us["user_id"],
                "km": us["weighted_km"],
                "raw_km": us["raw_km"],
                "pct": us["usage_pct"],
                "amount_eur": us["amount_eur"],
                "detail": (
                    f"{us['weighted_km']} km quota (convoglio)"
                    if us["raw_km"] == 0
                    else (
                        f"{us['weighted_km']} km quota ({us['raw_km']} km percorsi)"
                        if Decimal(str(us["weighted_km"])) != Decimal(str(us["raw_km"]))
                        else f"{us['raw_km']} km (Svago)"
                    )
                ),
            }
        )
    if work_km > 0:
        slices.append(
            {
                "kind": "WORK",
                "label": "Lavoro / Ente",
                "user_id": None,
                "km": float(work_km),
                "raw_km": work_km,
                "pct": work_pct,
                "amount_eur": str(work_amount_eur) if (is_consolidated or has_work_cost) else None,
                "detail": f"{work_km} km ({work_segments} tratte)",
            }
        )
    if unattributed_km > 0:
        slices.append(
            {
                "kind": "UNATTRIBUTED",
                "label": "Km non registrati",
                "user_id": None,
                "km": float(unattributed_km),
                "raw_km": unattributed_km,
                "pct": unattributed_pct,
                "amount_eur": str(unattributed_eur) if unattributed_eur is not None else None,
                "detail": f"{unattributed_km} km non coperti da viaggi",
            }
        )

    return {
        "attributed_km": attributed_km,
        "work_km": work_km,
        "work_pct": work_pct,
        "work_amount_eur": str(work_amount_eur) if (is_consolidated or has_work_cost) else None,
        "work_drivers": work_drivers,
        "work_user_shares": work_user_shares,
        "work_payer_credits": work_payer_credits,
        "personal_km": personal_km,
        "unattributed_km": unattributed_km,
        "unattributed_pct": unattributed_pct,
        "unattributed_amount_eur": str(unattributed_eur) if unattributed_eur is not None else None,
        "has_overlap_warning": has_overlap_warning,
        "user_shares": user_shares,
        "payers": payers,
        "slices": slices,
    }


def compute_refuels_entity_credits(
    db: Session,
    refuels: list[Refuel],
    users_map: dict[int, str] | None = None,
) -> dict[int, Decimal]:
    """
    Calcola in batch la quota Lavoro/Ente (credito verso ente) attribuita a ciascun rifornimento
    appartenente a un ciclo consolidato.
    """
    cycle_ids = sorted({int(r.cycle_id) for r in refuels if r.cycle_id is not None})
    if not cycle_ids:
        return {}
    if users_map is None:
        users_map = {u.id: u.full_name for u in db.scalars(select(User))}

    cycles = list(
        db.scalars(
            select(RefuelCycle).where(
                RefuelCycle.id.in_(cycle_ids),
                RefuelCycle.status == CycleStatus.CONSOLIDATED,
            )
        )
    )
    credits: dict[int, Decimal] = {}
    for c in cycles:
        bd = compute_cycle_breakdown(db, c, users_map=users_map)
        for p in bd.get("payers", []):
            raw_val = p.get("work_entity_credit_eur")
            if raw_val is not None:
                credits[int(p["refuel_id"])] = quantize_eur(D(raw_val))
    return credits


def recalculate_all_vehicles_with_refuels(db: Session) -> int:
    """Ricalcola i cicli carburante per tutti i veicoli che hanno rifornimenti attivi."""
    vids = sorted(
        set(db.scalars(select(Refuel.vehicle_id).where(Refuel.status == RefuelStatus.ACTIVE)))
    )
    if not vids:
        return 0
    begin_immediate(db)
    for vid in vids:
        recalculate_vehicle_cycles(db, vid, actor_id=None)
    db.commit()
    return len(vids)


def create_refuel(
    db: Session,
    *,
    vehicle_id: int,
    payer_id: int,
    recorded_by: User,
    odometer: int,
    amount_eur: Decimal,
    liters: Decimal,
    refuel_type: RefuelType,
    original_currency: str = "EUR",
    original_amount: Decimal | None = None,
    exchange_rate_zar_per_eur: Decimal | None = None,
    refuel_date: datetime | None = None,
    receipt_photo_id: int | None = None,
    budget_id: int | None = None,
    notes: str | None = None,
) -> Refuel:
    begin_immediate(db)
    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Veicolo non trovato")

    eff_budget_id = budget_id if budget_id is not None else vehicle.budget_id
    budget_engine.validate_active_budget(db, eff_budget_id)

    payer = db.get(User, payer_id)
    if not payer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Utente pagatore non trovato")

    amt = quantize_eur(amount_eur)
    lit = quantize_liters(liters)
    if amt <= ZERO or lit <= Decimal("0.000"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Importo e litri devono essere positivi")
    if odometer < 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Chilometraggio non valido")

    dt = to_rome(refuel_date) if refuel_date else now_rome()
    assert dt is not None
    window_start = dt - timedelta(minutes=30)
    window_end = dt + timedelta(minutes=30)

    # Prevenzione rifornimenti duplicati accidentali
    candidates = list(
        db.scalars(
            select(Refuel).where(
                Refuel.vehicle_id == vehicle_id,
                Refuel.status == RefuelStatus.ACTIVE,
                Refuel.odometer == odometer,
                Refuel.amount_eur == amt,
            )
        )
    )
    duplicate = next(
        (
            c
            for c in candidates
            if (cdt := to_rome(c.refuel_date)) is not None and window_start <= cdt <= window_end
        ),
        None,
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Possibile rifornimento duplicato rilevato (stesso veicolo, km e importo)",
        )

    price_per_liter = quantize_price_liter(amt / lit)
    orig_curr = (original_currency or "EUR").upper()
    orig_amt = quantize_eur(original_amount if original_amount is not None else amt)
    used_rate = (
        quantize_exchange_rate(exchange_rate_zar_per_eur)
        if orig_curr == "ZAR" and exchange_rate_zar_per_eur is not None
        else None
    )

    refuel = Refuel(
        vehicle_id=vehicle_id,
        payer_id=payer_id,
        recorded_by_id=recorded_by.id,
        refuel_date=dt,
        odometer=odometer,
        amount_eur=amt,
        original_currency=orig_curr,
        original_amount=orig_amt,
        exchange_rate_zar_per_eur=used_rate,
        liters=lit,
        price_per_liter=price_per_liter,
        refuel_type=refuel_type,
        status=RefuelStatus.ACTIVE,
        receipt_photo_id=receipt_photo_id,
        budget_id=eff_budget_id,
        notes=notes,
    )
    db.add(refuel)
    db.flush()

    if odometer > vehicle.current_odometer:
        vehicle.current_odometer = odometer

    zar_tag = format_zar_audit_tag(orig_curr, orig_amt, used_rate)
    db.add(
        VehicleEvent(
            vehicle_id=vehicle_id,
            event_type="REFUEL_RECORDED",
            description=f"Rifornimento {refuel_type.value}: {amt} €{zar_tag} ({lit} L) a {odometer} km",
            odometer=odometer,
            user_id=recorded_by.id,
        )
    )

    accounting_engine.record_fuel_advance(db, refuel, actor_id=recorded_by.id)
    recalculate_vehicle_cycles(db, vehicle_id, actor_id=recorded_by.id)

    log_audit(
        db,
        user_id=recorded_by.id,
        action="REFUEL_CREATED",
        entity_type="refuel",
        entity_id=refuel.id,
        after={
            "vehicle_id": vehicle_id,
            "payer_id": payer_id,
            "odometer": odometer,
            "amount_eur": str(amt),
            "original_currency": orig_curr,
            "original_amount": str(orig_amt),
            "exchange_rate_zar_per_eur": str(used_rate) if used_rate is not None else None,
            "liters": str(lit),
            "refuel_type": refuel_type.value,
        },
    )
    db.commit()
    db.refresh(refuel)
    return refuel


def rectify_refuel(
    db: Session,
    *,
    refuel_id: int,
    admin_user: User,
    reason: str,
    void_only: bool = False,
    new_payer_id: int | None = None,
    new_odometer: int | None = None,
    new_amount_eur: Decimal | None = None,
    new_original_currency: str | None = None,
    new_original_amount: Decimal | None = None,
    new_exchange_rate_zar_per_eur: Decimal | None = None,
    new_liters: Decimal | None = None,
    new_refuel_type: RefuelType | None = None,
    new_refuel_date: datetime | None = None,
    new_notes: str | None = None,
) -> tuple[Refuel, Refuel | None]:
    """
    Rettifica amministrativa tracciata di un rifornimento:
    - Non modifica mai silenziosamente il record esistente.
    - Marca il record originale come VOIDED o RECTIFIED e storna il suo anticipo.
    - Se richiesto, crea un nuovo record collegato via rectifies_refuel_id e ricalcola i cicli.
    """
    if not reason or len(reason.strip()) < 3:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Motivazione obbligatoria per rettifica")

    begin_immediate(db)
    original = db.get(Refuel, refuel_id)
    if not original:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rifornimento non trovato")
    if original.status != RefuelStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Rifornimento già rettificato o annullato")

    before_snapshot = {
        "odometer": original.odometer,
        "amount_eur": str(original.amount_eur),
        "liters": str(original.liters),
        "payer_id": original.payer_id,
        "refuel_type": original.refuel_type.value,
        "status": original.status.value,
    }

    original.status = RefuelStatus.VOIDED if void_only else RefuelStatus.RECTIFIED
    original.rectify_reason = reason.strip()

    accounting_engine.reverse_entries_for_refuel(
        db, original.id, actor_id=admin_user.id, reason=f"Rettifica rifornimento #{original.id}: {reason}"
    )

    replacement: Refuel | None = None
    if not void_only:
        amt = quantize_eur(new_amount_eur if new_amount_eur is not None else original.amount_eur)
        lit = quantize_liters(new_liters if new_liters is not None else original.liters)
        odo = new_odometer if new_odometer is not None else original.odometer
        payer_id = new_payer_id if new_payer_id is not None else original.payer_id
        rtype = new_refuel_type if new_refuel_type is not None else original.refuel_type
        rdate = new_refuel_date if new_refuel_date is not None else original.refuel_date
        if amt <= ZERO or lit <= Decimal("0.000") or odo < 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Valori rettifica non validi")

        if new_original_currency is not None:
            rep_curr = new_original_currency.upper()
            rep_orig_amt = quantize_eur(new_original_amount if new_original_amount is not None else amt)
            rep_rate = (
                quantize_exchange_rate(new_exchange_rate_zar_per_eur)
                if rep_curr == "ZAR" and new_exchange_rate_zar_per_eur is not None
                else None
            )
        elif new_amount_eur is None:
            rep_curr = original.original_currency or "EUR"
            rep_orig_amt = quantize_eur(
                original.original_amount if original.original_amount is not None else original.amount_eur
            )
            rep_rate = original.exchange_rate_zar_per_eur
        else:
            rep_curr = "EUR"
            rep_orig_amt = amt
            rep_rate = None

        replacement = Refuel(
            vehicle_id=original.vehicle_id,
            payer_id=payer_id,
            recorded_by_id=admin_user.id,
            refuel_date=rdate,
            odometer=odo,
            amount_eur=amt,
            original_currency=rep_curr,
            original_amount=rep_orig_amt,
            exchange_rate_zar_per_eur=rep_rate,
            liters=lit,
            price_per_liter=quantize_price_liter(amt / lit),
            refuel_type=rtype,
            status=RefuelStatus.ACTIVE,
            rectifies_refuel_id=original.id,
            rectify_reason=reason.strip(),
            receipt_photo_id=original.receipt_photo_id,
            budget_id=original.budget_id,
            notes=new_notes if new_notes is not None else original.notes,
        )
        db.add(replacement)
        db.flush()
        accounting_engine.record_fuel_advance(db, replacement, actor_id=admin_user.id)

    recalculate_vehicle_cycles(db, original.vehicle_id, actor_id=admin_user.id)

    log_audit(
        db,
        user_id=admin_user.id,
        action="REFUEL_RECTIFIED",
        entity_type="refuel",
        entity_id=original.id,
        before=before_snapshot,
        after={
            "status": original.status.value,
            "replacement_id": replacement.id if replacement else None,
        },
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(original)
    if replacement:
        db.refresh(replacement)
    return original, replacement
