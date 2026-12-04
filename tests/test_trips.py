from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.enums import CostStatus, RefuelType, TripStatus, TripType, VehicleStatus
from app.models.trip import Trip
from app.utils.time import now_rome
from tests.conftest import headers_for


def test_trip_segmentation_and_passenger_isolation(client: TestClient, seeded_data):
    """
    Test segmentazione richiesto:
    - Segmento 1: 100 km (Guidatore A + Passeggero B)
    - Segmento 2: 50 km (Guidatore A + Passeggero B + Passeggero C)
    - Segmento 3: 30 km (Solo Guidatore A)
    Verifica con costo consolidato 0.15 €/km:
    - Seg 1: 15.00 € / 2 => A 7.50, B 7.50
    - Seg 2: 7.50 € / 3 => A 2.50, B 2.50, C 2.50
    - Seg 3: 4.50 € / 1 => A 4.50
    Totale addebiti personali: A = 14.50, B = 10.00, C = 2.50.
    """
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    # Pieno iniziale a 50.000 km
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "50.00", "liters": "30.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Inizio viaggio: Seg 1 (50.000 -> 50.100, A + B)
    r_start = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Tappa 1",
            "passenger_ids": [vol_b.id],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201
    trip_id = r_start.json()["trip"]["id"]

    # TAPPA 1 -> Seg 2 (50.100 -> 50.150, A + B + C)
    r_stop1 = client.post(
        f"/api/trips/{trip_id}/stop",
        json={
            "current_odometer": 50100,
            "next_destination": "Tappa 2",
            "next_trip_type": "PERSONAL",
            "next_passenger_ids": [vol_b.id, vol_c.id],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_stop1.status_code == 200

    # TAPPA 2 -> Seg 3 (50.150 -> 50.180, solo A)
    r_stop2 = client.post(
        f"/api/trips/{trip_id}/stop",
        json={
            "current_odometer": 50150,
            "next_destination": "Rientro",
            "next_trip_type": "PERSONAL",
            "next_passenger_ids": [],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_stop2.status_code == 200

    # Fine viaggio a 50.180 km (totale 180 km)
    r_end = client.post(
        f"/api/trips/{trip_id}/end",
        json={"end_odometer": 50180},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_end.status_code == 200
    segs = r_end.json()["trip"]["segments"]
    assert [s["distance_km"] for s in segs] == [100, 50, 30]
    assert segs[0]["passenger_ids"] == [vol_b.id]
    assert sorted(segs[1]["passenger_ids"]) == sorted([vol_b.id, vol_c.id])
    assert segs[2]["passenger_ids"] == []

    # Pieno finale a 50.200 km per 30.00 € => 30 / 200 = 0.15 €/km
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    group = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in group["users"]}
    assert Decimal(str(by_id[vol_a.id]["personal_consumed"])) == Decimal("14.50")
    assert Decimal(str(by_id[vol_b.id]["personal_consumed"])) == Decimal("10.00")
    assert Decimal(str(by_id[vol_c.id]["personal_consumed"])) == Decimal("2.50")


def test_odometer_discrepancy_and_admin_reconstruction(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Non consentito iniziare sotto il chilometraggio registrato (50000)
    r_low = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 49900, "trip_type": "WORK", "destination": "Sede"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_low.status_code == 400

    # Avvio a 50050 km -> anomalia di 50 km non attribuita a vol_a
    r_gap = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50050, "trip_type": "WORK", "destination": "Comune"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_gap.status_code == 201
    anom = r_gap.json()["anomaly"]
    assert anom is not None
    assert anom["gap_km"] == 50

    # Chiudo viaggio di vol_a a 50070 km
    trip_id = r_gap.json()["trip"]["id"]
    assert client.post(f"/api/trips/{trip_id}/end", json={"end_odometer": 50070}, headers=headers_for("vol_a@example.com")).status_code == 200

    # Verifica che vol_a non abbia ricevuto addebiti per il gap
    bal_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(bal_a["personal_consumed"])) == Decimal("0.00")

    # Admin ricostruisce l'anomalia attribuendola a vol_b (PERSONAL)
    r_rec = client.post(
        f"/api/trips/anomalies/{anom['id']}/reconstruct",
        json={
            "driver_id": vol_b.id,
            "trip_type": "PERSONAL",
            "destination": "Spostamento non registrato",
            "passenger_ids": [],
            "resolution_notes": "Confermato da Volontario B",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rec.status_code == 200
    assert r_rec.json()["status"] == "RECONSTRUCTED"


def test_forgotten_trip_force_close_and_trip_cancellation(client: TestClient, db_session: Session, seeded_data):
    v1 = seeded_data["v1"]
    # Pieni per consolidare poi il viaggio da annullare
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    r_start = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Centro"},
        headers=headers_for("vol_a@example.com"),
    )
    trip_id = r_start.json()["trip"]["id"]

    # Simulo viaggio dimenticato aperto da 20 ore
    trip_obj = db_session.get(Trip, trip_id)
    trip_obj.started_at = now_rome() - timedelta(hours=20)
    db_session.commit()

    dash = client.get("/api/dashboard", headers=headers_for("admin@example.com")).json()
    assert any(a["kind"] == "FORGOTTEN_TRIP" for a in dash["alerts"])

    # Admin chiude d'ufficio
    r_fc = client.post(
        f"/api/trips/{trip_id}/force-close",
        json={"end_odometer": 50100, "reason": "Volontario ha dimenticato chiusura"},
        headers=headers_for("admin@example.com"),
    )
    assert r_fc.status_code == 200
    assert r_fc.json()["trip"]["status"] == "FORCE_CLOSED"

    # Pieno finale a 50200 -> 30 € / 200 km = 0.15 €/km => addebito 15.00 € a vol_a
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    bal_before = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(bal_before["personal_consumed"])) == Decimal("15.00")

    # Annullamento viaggio -> storno contabile e saldo personale torna a 0
    r_cancel = client.post(
        f"/api/trips/{trip_id}/cancel",
        json={"reason": "Errore di inserimento"},
        headers=headers_for("admin@example.com"),
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["trip"]["status"] == "CANCELLED"

    bal_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(bal_after["net_balance"])) == Decimal("0.00")


def test_retroactive_trip_multistop_overlap_and_permissions(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    t0 = now_rome() - timedelta(days=3)
    # Ciclo Full-to-Full già chiuso: 50.000 -> 50.200 (30 € => 0.15 €/km)
    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "40.00",
            "liters": "25.000",
            "refuel_type": "FULL",
            "refuel_date": t0.isoformat(),
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50200,
            "amount_eur": "30.00",
            "liters": "18.000",
            "refuel_type": "FULL",
            "refuel_date": (t0 + timedelta(days=2)).isoformat(),
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Volontario non può inserire viaggio a posteriori impostando un altro guidatore -> 403
    r_forbidden = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_b.id,
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Comune",
                    "start_odometer": 50000,
                    "end_odometer": 50040,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_forbidden.status_code == 403

    # Admin inserisce viaggio a posteriori multi-segmento per vol_a (50.000 -> 50.100 -> 50.160)
    r_ok = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_a.id,
            "started_at": (t0 + timedelta(hours=2)).isoformat(),
            "ended_at": (t0 + timedelta(hours=5)).isoformat(),
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Centro",
                    "start_odometer": 50000,
                    "end_odometer": 50100,
                    "passenger_ids": [vol_b.id, vol_c.id],
                },
                {
                    "trip_type": "WORK",
                    "origin": "Centro",
                    "destination": "Ente",
                    "start_odometer": 50100,
                    "end_odometer": 50160,
                    "passenger_ids": [],
                },
            ],
            "notes": "Recupero foglio cartaceo",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_ok.status_code == 201
    trip = r_ok.json()["trip"]
    assert trip["status"] == "COMPLETED"
    assert trip["total_km"] == 160
    assert trip["segments"][0]["cost_status"] == "CONSOLIDATED"
    assert Decimal(trip["segments"][0]["total_cost"]) == Decimal("15.00")
    assert Decimal(trip["segments"][1]["total_cost"]) == Decimal("9.00")

    # Verifica ripartizione contabile: 15 € / 3 = 5.00 € a testa; 9 € in work_consumed
    group = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in group["users"]}
    assert Decimal(str(by_id[vol_a.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(by_id[vol_b.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(by_id[vol_c.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(group["total_work_consumed"])) == Decimal("9.00")

    # Sovrapposizione intervallo km (50.050 -> 50.080) bloccata con 409
    r_overlap = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "A",
                    "destination": "B",
                    "start_odometer": 50050,
                    "end_odometer": 50080,
                }
            ],
        },
        headers=headers_for("vol_b@example.com"),
    )
    assert r_overlap.status_code == 409

