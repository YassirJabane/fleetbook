from datetime import timedelta
from decimal import Decimal

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.models.accounting import AccountingEntry
from app.models.enums import (
    AnomalyStatus,
    CostStatus,
    LedgerEntryType,
    RefuelStatus,
    RefuelType,
    SegmentStatus,
    TripStatus,
    TripType,
    VehicleStatus,
)
from app.models.refuel import Refuel
from app.models.trip import OdometerAnomaly, Trip, TripSegment
from app.models.vehicle import Vehicle
from app.utils.time import now_rome
from tests.conftest import headers_for


def test_odometer_trip_numbering_retroactive_edit_cancel_delete(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    now = now_rome()

    # 1. Viaggio A: 50.000 -> 50.050 (numero #1)
    r1 = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": (now - timedelta(hours=3)).isoformat(),
            "ended_at": (now - timedelta(hours=2)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Comune",
                    "start_odometer": 50000,
                    "end_odometer": 50050,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r1.status_code == 201
    t1_id = r1.json()["trip"]["id"]
    assert r1.json()["trip"]["trip_number"] == 1

    # 2. Viaggio B: 50.100 -> 50.140 (lascia gap 50.050->50.100, ma Viaggio B è #2)
    r2 = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": (now - timedelta(hours=1)).isoformat(),
            "ended_at": now.isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Comune",
                    "destination": "Ospedale",
                    "start_odometer": 50100,
                    "end_odometer": 50140,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r2.status_code == 201
    t2_id = r2.json()["trip"]["id"]
    assert r2.json()["trip"]["trip_number"] == 2

    # L'anomalia gap 50.050->50.100 è OPEN
    anoms_mid = client.get("/api/vehicles/anomalies?only_open=true", headers=headers_for("admin@example.com")).json()
    assert any(a["vehicle_id"] == v1.id and a["expected_odometer"] == 50050 and a["actual_odometer"] == 50100 for a in anoms_mid)

    # 3. Viaggio C inserito a posteriori in mezzo (50.050 -> 50.100):
    #    - Viaggio C diventa #2, Viaggio B scala a #3!
    #    - L'anomalia 50.050->50.100 viene automaticamente riconciliata!
    r3 = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": (now - timedelta(minutes=30)).isoformat(),
            "ended_at": (now - timedelta(minutes=10)).isoformat(),
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Palestra",
                    "destination": "Casa",
                    "start_odometer": 50050,
                    "end_odometer": 50100,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r3.status_code == 201
    t3_id = r3.json()["trip"]["id"]
    assert r3.json()["trip"]["trip_number"] == 2

    trips = client.get(f"/api/trips?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    non_ph = [t for t in trips if not t["is_placeholder"] and t["status"] != "CANCELLED"]
    assert [(t["id"], t["trip_number"], t["start_odometer"]) for t in non_ph] == [
        (t2_id, 3, 50100),
        (t3_id, 2, 50050),
        (t1_id, 1, 50000),
    ]

    # Anomalia OPEN ora chiusa automaticamente!
    anoms_after = client.get("/api/vehicles/anomalies?only_open=true", headers=headers_for("admin@example.com")).json()
    assert not any(a["vehicle_id"] == v1.id and a["status"] == "OPEN" for a in anoms_after)

    # 4. Errore sovrapposizione mostra il numero del viaggio + tratta
    r_ov = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "X",
                    "destination": "Y",
                    "start_odometer": 50050,
                    "end_odometer": 50100,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_ov.status_code == 409
    assert "Viaggio #2" in r_ov.json()["detail"]
    assert "Palestra → Casa" in r_ov.json()["detail"]

    # 5. Annullamento Viaggio C (#2): ora è riutilizzabile lo stesso intervallo km e Viaggio B torna #2!
    assert client.post(
        f"/api/trips/{t3_id}/cancel",
        json={"reason": "Errore inserimento"},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 200

    t2_detail = client.get(f"/api/trips/{t2_id}", headers=headers_for("admin@example.com")).json()
    assert t2_detail["trip_number"] == 2

    r3_re = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Palestra",
                    "destination": "Casa",
                    "start_odometer": 50050,
                    "end_odometer": 50100,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r3_re.status_code == 201
    assert r3_re.json()["trip"]["trip_number"] == 2


def test_db_diagnostics_and_repair_button_fixes_stale_anomalies_and_desyncs(
    client: TestClient, db_session: Session, seeded_data
):
    v1 = seeded_data["v1"]
    admin = seeded_data["admin"]
    vol_a = seeded_data["vol_a"]
    now = now_rome()

    # Crea un gruppo con v1 assegnato
    b_res = client.post(
        "/api/budgets",
        json={"name": "Gruppo Test", "category": "GENERAL", "allocated_amount_eur": "100.00", "vehicle_id": v1.id},
        headers=headers_for("admin@example.com"),
    )
    assert b_res.status_code == 201
    bid = b_res.json()["id"]

    # Simula un database sporco:
    # 1) Viaggio reale 50.000 -> 50.100 con distance_km sbagliato e trip_number sballato (99)
    t_real = Trip(
        vehicle_id=v1.id,
        trip_number=99,
        driver_id=vol_a.id,
        status=TripStatus.COMPLETED,
        is_placeholder=False,
        started_at=now - timedelta(hours=2),
        ended_at=now - timedelta(hours=1),
        start_odometer=50000,
        end_odometer=50100,
    )
    db_session.add(t_real)
    db_session.flush()
    s_real = TripSegment(
        trip_id=t_real.id,
        vehicle_id=v1.id,
        segment_index=1,
        driver_id=vol_a.id,
        trip_type=TripType.WORK,
        origin="A",
        destination="B",
        start_odometer=50000,
        end_odometer=50100,
        distance_km=12,  # errato!
        started_at=now - timedelta(hours=2),
        ended_at=now - timedelta(hours=1),
        status=SegmentStatus.COMPLETED,
        is_unattributed_gap=False,
        cost_status=CostStatus.PROVISIONAL,
    )
    db_session.add(s_real)

    # 2) Viaggio annullato ma con segmento ancora ACTIVE/COMPLETED (bug storico!)
    t_canc = Trip(
        vehicle_id=v1.id,
        trip_number=5,
        driver_id=vol_a.id,
        status=TripStatus.CANCELLED,
        is_placeholder=False,
        started_at=now - timedelta(hours=4),
        ended_at=now - timedelta(hours=3),
        start_odometer=50020,
        end_odometer=50040,
    )
    db_session.add(t_canc)
    db_session.flush()
    s_desync = TripSegment(
        trip_id=t_canc.id,
        vehicle_id=v1.id,
        segment_index=1,
        driver_id=vol_a.id,
        trip_type=TripType.PERSONAL,
        origin="Fantasma",
        destination="Fantasma",
        start_odometer=50020,
        end_odometer=50040,
        distance_km=20,
        started_at=now - timedelta(hours=4),
        ended_at=now - timedelta(hours=3),
        status=SegmentStatus.COMPLETED,
        is_unattributed_gap=False,
        cost_status=CostStatus.PROVISIONAL,
    )
    db_session.add(s_desync)

    # 3) Anomalia OPEN (50.000 -> 50.100) già coperta da t_real + placeholder attivo
    t_ph = Trip(
        vehicle_id=v1.id,
        driver_id=None,
        status=TripStatus.COMPLETED,
        is_placeholder=True,
        started_at=now,
        ended_at=now,
        start_odometer=50000,
        end_odometer=50100,
    )
    db_session.add(t_ph)
    db_session.flush()
    s_ph = TripSegment(
        trip_id=t_ph.id,
        vehicle_id=v1.id,
        segment_index=1,
        driver_id=None,
        trip_type=TripType.UNATTRIBUTED,
        origin="Gap",
        destination="Gap",
        start_odometer=50000,
        end_odometer=50100,
        distance_km=100,
        started_at=now,
        ended_at=now,
        status=SegmentStatus.COMPLETED,
        is_unattributed_gap=True,
        cost_status=CostStatus.PROVISIONAL,
    )
    db_session.add(s_ph)
    db_session.flush()
    anom = OdometerAnomaly(
        vehicle_id=v1.id,
        reported_by_id=admin.id,
        expected_odometer=50000,
        actual_odometer=50100,
        gap_km=100,
        placeholder_trip_id=t_ph.id,
        placeholder_segment_id=s_ph.id,
        status=AnomalyStatus.OPEN,
    )
    db_session.add(anom)

    # 4) Veicolo bloccato IN_USE senza viaggio attivo e odometro indietro
    v1_db = db_session.get(Vehicle, v1.id)
    assert v1_db is not None
    v1_db.status = VehicleStatus.IN_USE
    v1_db.current_odometer = 49900

    # 5) Rifornimento con budget_id=None su veicolo del gruppo
    r_ref = Refuel(
        vehicle_id=v1.id,
        payer_id=admin.id,
        recorded_by_id=admin.id,
        refuel_date=now,
        odometer=50100,
        amount_eur=Decimal("30.00"),
        liters=Decimal("18.000"),
        price_per_liter=Decimal("1.6667"),
        refuel_type=RefuelType.FULL,
        status=RefuelStatus.ACTIVE,
        budget_id=None,
    )
    db_session.add(r_ref)
    db_session.flush()
    db_session.add(
        AccountingEntry(
            user_id=admin.id,
            reference_user_id=admin.id,
            entry_type=LedgerEntryType.FUEL_ADVANCE,
            amount_eur=Decimal("30.00"),
            refuel_id=r_ref.id,
            budget_id=None,
            description="Anticipo senza budget",
        )
    )
    db_session.commit()

    # Solo admin può vedere/usare diagnostica e riparazione
    assert client.get("/api/admin/db-diagnostics", headers=headers_for("vol_a@example.com")).status_code == 403
    assert client.post("/api/admin/db-repair", headers=headers_for("vol_a@example.com")).status_code == 403

    diag_before = client.get("/api/admin/db-diagnostics", headers=headers_for("admin@example.com")).json()
    assert diag_before["issues"]["orphan_segments"] >= 1
    assert diag_before["issues"]["segment_distance_mismatches"] >= 1
    assert diag_before["issues"]["covered_open_anomalies"] >= 1
    assert diag_before["issues"]["stuck_in_use_vehicles"] >= 1
    assert diag_before["issues"]["odometer_behind_vehicles"] >= 1
    assert diag_before["issues"]["missing_refuel_budgets"] >= 1
    assert diag_before["issues"]["out_of_order_trip_numbers"] >= 1
    assert diag_before["issues"]["total_fixable"] >= 7

    rep = client.post("/api/admin/db-repair", headers=headers_for("admin@example.com"))
    assert rep.status_code == 200
    rep_data = rep.json()
    assert rep_data["diagnostics_after"]["issues"]["total_fixable"] == 0
    assert rep_data["fixed"]["anomalies_resolved"] >= 1
    assert rep_data["fixed"]["orphan_segments_fixed"] >= 1
    assert rep_data["fixed"]["refuels_budget_backfilled"] >= 1

    # Verifica che ora 50.020 -> 50.040 NON sia più bloccato dal segmento fantasma di t_canc (purché non sovrapposto a t_real, es. dopo riparazione t_real ha 50000-50100, e t_canc era 50020-50040; controlliamo che s_desync sia CANCELLED!)
    db_session.expire_all()
    assert db_session.get(TripSegment, s_desync.id).status == SegmentStatus.CANCELLED
    assert db_session.get(Trip, t_real.id).trip_number == 1
    assert db_session.get(Trip, t_canc.id).trip_number is None
    assert db_session.get(TripSegment, s_real.id).distance_km == 100
    assert db_session.get(Vehicle, v1.id).status == VehicleStatus.AVAILABLE
    assert db_session.get(Vehicle, v1.id).current_odometer == 50100
    assert db_session.get(Refuel, r_ref.id).budget_id == bid
    assert db_session.get(OdometerAnomaly, anom.id).status == AnomalyStatus.RECONSTRUCTED


def test_alembic_migration_0010_upgrade_and_downgrade(tmp_path):
    db_file = tmp_path / "mig10_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    insp = inspect(eng)
    assert "trip_number" in {c["name"] for c in insp.get_columns("trips")}
    eng.dispose()

    command.downgrade(cfg, "0009_convoy_and_vehicle_rollover")
    eng2 = create_engine(db_url)
    insp2 = inspect(eng2)
    assert "trip_number" not in {c["name"] for c in insp2.get_columns("trips")}
    eng2.dispose()

    command.upgrade(cfg, "head")


def test_dismiss_anomaly_cancels_placeholder_and_restores_odometer(
    client: TestClient,
    db_session: Session,
    seeded_data,
):
    v1 = seeded_data["v1"]
    # Viaggio reale 50000 -> 50040
    assert client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "segments": [
                {"trip_type": "WORK", "origin": "Sede", "destination": "A", "start_odometer": 50000, "end_odometer": 50040}
            ],
        },
        headers=headers_for("vol_a@example.com"),
    ).status_code == 201

    # Inserimento con errore scala (67000 -> 67020) genera anomalia e placeholder 50040 -> 67000
    r_err = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "segments": [
                {"trip_type": "WORK", "origin": "A", "destination": "B", "start_odometer": 67000, "end_odometer": 67020}
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_err.status_code == 201
    err_trip_id = r_err.json()["trip"]["id"]
    anom_id = r_err.json()["anomaly"]["id"]

    # Elimina il viaggio errato e archivia l'anomalia
    assert client.delete(f"/api/trips/{err_trip_id}", headers=headers_for("admin@example.com")).status_code == 200
    r_dis = client.post(
        f"/api/trips/anomalies/{anom_id}/reconstruct",
        json={"dismiss": True, "resolution_notes": "Errore di battitura chilometraggio"},
        headers=headers_for("admin@example.com"),
    )
    assert r_dis.status_code == 200

    db_session.expire_all()
    anom = db_session.get(OdometerAnomaly, anom_id)
    assert anom.status == AnomalyStatus.DISMISSED
    ph_trip = db_session.get(Trip, anom.placeholder_trip_id)
    ph_seg = db_session.get(TripSegment, anom.placeholder_segment_id)
    assert ph_trip.status == TripStatus.CANCELLED
    assert ph_seg.status == SegmentStatus.CANCELLED
    assert db_session.get(Vehicle, v1.id).current_odometer == 50040


def test_db_repair_cleans_legacy_dismissed_placeholder(
    client: TestClient,
    db_session: Session,
    seeded_data,
):
    v1 = seeded_data["v1"]
    admin = seeded_data["admin"]
    now = now_rome()

    # Viaggio reale 50000 -> 50050
    t_real = Trip(
        vehicle_id=v1.id,
        driver_id=admin.id,
        status=TripStatus.COMPLETED,
        is_placeholder=False,
        started_at=now,
        ended_at=now,
        start_odometer=50000,
        end_odometer=50050,
    )
    db_session.add(t_real)
    db_session.flush()
    db_session.add(
        TripSegment(
            trip_id=t_real.id,
            vehicle_id=v1.id,
            segment_index=1,
            driver_id=admin.id,
            trip_type=TripType.WORK,
            origin="Sede",
            destination="A",
            start_odometer=50000,
            end_odometer=50050,
            distance_km=50,
            started_at=now,
            ended_at=now,
            status=SegmentStatus.COMPLETED,
            cost_status=CostStatus.PROVISIONAL,
        )
    )

    # Caso legacy: anomalia DISMISSED con placeholder rimasto COMPLETED a 67438 km
    ph_trip = Trip(
        vehicle_id=v1.id,
        driver_id=None,
        status=TripStatus.COMPLETED,
        is_placeholder=True,
        started_at=now,
        ended_at=now,
        start_odometer=67118,
        end_odometer=67438,
    )
    db_session.add(ph_trip)
    db_session.flush()
    ph_seg = TripSegment(
        trip_id=ph_trip.id,
        vehicle_id=v1.id,
        segment_index=1,
        driver_id=None,
        trip_type=TripType.UNATTRIBUTED,
        origin="Chilometraggio registrato precedente",
        destination="Chilometri mancanti da ricostruire",
        start_odometer=67118,
        end_odometer=67438,
        distance_km=320,
        started_at=now,
        ended_at=now,
        status=SegmentStatus.COMPLETED,
        is_unattributed_gap=True,
        cost_status=CostStatus.PROVISIONAL,
    )
    db_session.add(ph_seg)
    db_session.flush()
    anom = OdometerAnomaly(
        vehicle_id=v1.id,
        reported_by_id=admin.id,
        expected_odometer=67118,
        actual_odometer=67438,
        gap_km=320,
        placeholder_trip_id=ph_trip.id,
        placeholder_segment_id=ph_seg.id,
        status=AnomalyStatus.DISMISSED,
        resolved_by_id=admin.id,
        resolved_at=now,
        resolution_notes="Archiviata legacy",
    )
    db_session.add(anom)
    v1.current_odometer = 50050
    db_session.commit()

    diag_before = client.get("/api/admin/db-diagnostics", headers=headers_for("admin@example.com")).json()
    assert diag_before["issues"]["duplicate_placeholders"] >= 1

    rep = client.post("/api/admin/db-repair", headers=headers_for("admin@example.com"))
    assert rep.status_code == 200
    assert rep.json()["diagnostics_after"]["issues"]["total_fixable"] == 0
    assert rep.json()["fixed"]["placeholders_cleaned"] >= 1

    db_session.expire_all()
    assert db_session.get(Trip, ph_trip.id).status == TripStatus.CANCELLED
    assert db_session.get(TripSegment, ph_seg.id).status == SegmentStatus.CANCELLED
    assert db_session.get(Vehicle, v1.id).current_odometer == 50050

