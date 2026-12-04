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
