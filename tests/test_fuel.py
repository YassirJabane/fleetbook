from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from app.utils.time import now_rome
from tests.conftest import headers_for


def test_full_to_full_exact_example(client: TestClient, seeded_data):
    """
    Test Full-to-Full richiesto:
    - Pieno iniziale: 50.000 km
    - Rifornimento parziale: 50.200 km, 20 €
    - Pieno finale: 50.400 km, 40 €
    - Costo/km atteso: 0,15 €/km
    """
    v1 = seeded_data["v1"]
    t0 = now_rome() - timedelta(days=3)

    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "45.00",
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
            "amount_eur": "20.00",
            "liters": "11.500",
            "refuel_type": "PARTIAL",
            "refuel_date": (t0 + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("vol_a@example.com"),
    ).status_code == 201

    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50400,
            "amount_eur": "40.00",
            "liters": "22.500",
            "refuel_type": "FULL",
            "refuel_date": (t0 + timedelta(days=2)).isoformat(),
        },
        headers=headers_for("vol_b@example.com"),
    ).status_code == 201

    cycles = client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    consolidated = [c for c in cycles if c["status"] == "CONSOLIDATED"]
    assert len(consolidated) == 1
    assert consolidated[0]["total_km"] == 400
    assert Decimal(consolidated[0]["total_amount_eur"]) == Decimal("60.00")
    assert Decimal(consolidated[0]["cost_per_km"]) == Decimal("0.150000")


def test_duplicate_retroactive_rectify_and_anomaly_cycle(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    base_dt = now_rome() - timedelta(days=5)

    # 1. Pieno iniziale
    r1 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "50.00",
            "liters": "28.000",
            "refuel_type": "FULL",
            "refuel_date": base_dt.isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r1.status_code == 201

    # 2. Tentativo rifornimento duplicato entro 30 min -> 409
    r_dup = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "50.00",
            "liters": "28.000",
            "refuel_type": "FULL",
            "refuel_date": base_dt.isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_dup.status_code == 409

    # 3. Viaggio 50.000 -> 50.100 (provvisorio prima del pieno finale)
    t_start = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Test"},
        headers=headers_for("vol_a@example.com"),
    )
    trip_id = t_start.json()["trip"]["id"]
    t_end = client.post(f"/api/trips/{trip_id}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    assert t_end.json()["trip"]["segments"][0]["cost_status"] == "PROVISIONAL"

    # 4. Pieno finale a 50.400 km (40 €) -> costo provvisorio diventa 0.10 €/km (10 €)
    r_full2 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50400,
            "amount_eur": "40.00",
            "liters": "22.000",
            "refuel_type": "FULL",
            "refuel_date": (base_dt + timedelta(days=3)).isoformat(),
        },
        headers=headers_for("vol_b@example.com"),
    )
    assert r_full2.status_code == 201
    full2_id = r_full2.json()["refuel"]["id"]

    # 5. Inserimento rifornimento retroattivo (data intermedia: +1 giorno, 50.200 km, 20 € parziale)
    r_retro = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50200,
            "amount_eur": "20.00",
            "liters": "11.000",
            "refuel_type": "PARTIAL",
            "refuel_date": (base_dt + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_retro.status_code == 201

    # Ora il ciclo è 60 €/400 km = 0.15 €/km -> segmento 100 km aggiornato a 15.00 €
    trip_detail = client.get(f"/api/trips/{trip_id}", headers=headers_for("admin@example.com")).json()
    assert trip_detail["segments"][0]["cost_status"] == "CONSOLIDATED"
    assert Decimal(trip_detail["segments"][0]["total_cost"]) == Decimal("15.00")

    # 6. Rettifica amministrativa su r_full2 (importo corretto 60 € -> totale ciclo 80 €/400 km = 0.20 €/km)
    r_rect = client.post(
        f"/api/refuels/{full2_id}/rectify",
        json={
            "reason": "Scontrino era 60 EUR non 40 EUR",
            "new_amount_eur": "60.00",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rect.status_code == 200
    trip_after_rect = client.get(f"/api/trips/{trip_id}", headers=headers_for("admin@example.com")).json()
    assert Decimal(trip_after_rect["segments"][0]["total_cost"]) == Decimal("20.00")

    # 7. Inversione chilometrica rispetto alla data -> ciclo in ANOMALY
    r_bad = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50100,
            "amount_eur": "25.00",
            "liters": "14.000",
            "refuel_type": "FULL",
            "refuel_date": (base_dt + timedelta(days=4)).isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_bad.status_code == 201
    cycles_after = client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    assert any(c["status"] == "ANOMALY" for c in cycles_after)


def test_delete_refuel_reverses_accounting_and_recalculates_cycles(
    client, db_session, seeded_data
):
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from tests.conftest import headers_for

    v1 = seeded_data["v1"]
    base_dt = datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc)

    # 1. Pieno iniziale FULL a 50000 km registrato da admin
    r1 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "45.00",
            "liters": "25.000",
            "refuel_type": "FULL",
            "refuel_date": base_dt.isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r1.status_code == 201

    # 2. Viaggio personale di vol_a (50000 -> 50100)
    r_trip = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": (base_dt + timedelta(hours=2)).isoformat(),
            "ended_at": (base_dt + timedelta(hours=3)).isoformat(),
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Lago",
                    "start_odometer": 50000,
                    "end_odometer": 50100,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_trip.status_code in (200, 201)
    trip_id = r_trip.json()["trip"]["id"]

    # 3. Secondo pieno FULL registrato da vol_b a 50200 km -> anticipo + consolidamento ciclo
    r2 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50200,
            "amount_eur": "36.00",
            "liters": "20.000",
            "refuel_type": "FULL",
            "refuel_date": (base_dt + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("vol_b@example.com"),
    )
    assert r2.status_code == 201
    r2_data = r2.json()
    refuel2_id = r2_data["id"] if "id" in r2_data else r2_data["refuel"]["id"]

    sum_b_before = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_b_before["fuel_advances"])) == Decimal("36.00")
    trip_before = next(t for t in client.get("/api/trips", headers=headers_for("admin@example.com")).json() if t["id"] == trip_id)
    assert trip_before["segments"][0]["cost_status"] == "CONSOLIDATED"

    # 4. Permesso: vol_a non può eliminare il rifornimento registrato da vol_b
    assert client.delete(f"/api/refuels/{refuel2_id}", headers=headers_for("vol_a@example.com")).status_code == 403

    # 5. vol_b elimina il proprio rifornimento -> anticipo stornato, ciclo ricalcolato e tratta torna PROVISIONAL
    r_del = client.delete(f"/api/refuels/{refuel2_id}", headers=headers_for("vol_b@example.com"))
    assert r_del.status_code == 200
    assert r_del.json() == {"id": refuel2_id, "deleted": True}

    sum_b_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_b_after["fuel_advances"])) == Decimal("0.00")
    assert Decimal(str(sum_b_after["net_balance"])) == Decimal("0.00")

    trip_after = next(t for t in client.get("/api/trips", headers=headers_for("admin@example.com")).json() if t["id"] == trip_id)
    assert trip_after["segments"][0]["cost_status"] == "PROVISIONAL"

    v1_info = next(v for v in client.get("/api/vehicles", headers=headers_for("admin@example.com")).json() if v["id"] == v1.id)
    assert v1_info["current_odometer"] == 50100

    audits = client.get("/api/admin/audit-logs", headers=headers_for("admin@example.com")).json()
    assert any(a["action"] == "REFUEL_DELETED" and a["entity_id"] == refuel2_id for a in audits)

