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


def test_first_full_tank_consolidates_initial_cycle_ignoring_unattributed_gap(client: TestClient, seeded_data):
    """
    Se ci sono viaggi reali (anche dopo un placeholder gap da 0 km) e poi viene registrato
    il primo FULL refuel, il ciclo iniziale viene consolidato automaticamente con spartizione %.
    """
    v2 = seeded_data["v2"]  # current_odometer = 12000
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    t0 = now_rome() - timedelta(days=2)

    # Avvio viaggio a 16890 km -> genera placeholder gap 12000->16890 (da ignorare come start ciclo)
    r_start = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v2.id,
            "start_odometer": 16890,
            "trip_type": "PERSONAL",
            "destination": "Uscita 1",
            "passenger_ids": [vol_b.id],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201
    t1_id = r_start.json()["trip"]["id"]
    assert client.post(f"/api/trips/{t1_id}/end", json={"end_odometer": 16990}, headers=headers_for("vol_a@example.com")).status_code == 200

    # Secondo viaggio WORK da 16990 a 17090 (100 km)
    t2_id = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v2.id,
            "start_odometer": 16990,
            "trip_type": "WORK",
            "destination": "Servizio",
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    assert client.post(f"/api/trips/{t2_id}/end", json={"end_odometer": 17090}, headers=headers_for("vol_a@example.com")).status_code == 200

    # Primo pieno FULL a 17090 km per 40.00 EUR -> ciclo 16890->17090 (200 km) = 0.20 EUR/km
    r_full = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v2.id,
            "odometer": 17090,
            "amount": "40.00",
            "currency": "EUR",
            "liters": "20.000",
            "refuel_type": "FULL",
            "refuel_date": (t0 + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("vol_b@example.com"),
    )
    assert r_full.status_code == 201

    cycles = client.get(f"/api/refuels/cycles?vehicle_id={v2.id}", headers=headers_for("admin@example.com")).json()
    consolidated = [c for c in cycles if c["status"] == "CONSOLIDATED"]
    assert len(consolidated) == 1
    c = consolidated[0]
    assert c["is_initial_cycle"] is True
    assert c["start_odometer"] == 16890
    assert c["end_odometer"] == 17090
    assert c["total_km"] == 200
    assert Decimal(c["cost_per_km"]) == Decimal("0.200000")

    bd = c["breakdown"]
    assert bd["attributed_km"] == 200
    assert bd["work_km"] == 100
    assert bd["work_pct"] == 50.0
    assert Decimal(bd["work_amount_eur"]) == Decimal("20.00")
    assert bd["unattributed_km"] == 0

    shares_by_uid = {s["user_id"]: s for s in bd["user_shares"]}
    assert shares_by_uid[vol_a.id]["usage_pct"] == 25.0
    assert shares_by_uid[vol_b.id]["usage_pct"] == 25.0
    assert Decimal(shares_by_uid[vol_a.id]["amount_eur"]) == Decimal("10.00")
    assert Decimal(shares_by_uid[vol_b.id]["amount_eur"]) == Decimal("10.00")


def test_rental_start_odometer_anchors_initial_cycle_and_unattributed_gap(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    today = now_rome().date()

    # Viaggio 50050 -> 50150 (100 km), lasciando 50 km iniziali (50000->50050) non registrati
    t_id = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": (now_rome() - timedelta(hours=3)).isoformat(),
            "ended_at": (now_rome() - timedelta(hours=2)).isoformat(),
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Centro",
                    "start_odometer": 50050,
                    "end_odometer": 50150,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    assert t_id > 0

    # Pieno FULL a 50200 km per 40.00 EUR
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Prima del rental_start_odometer il ciclo è ancorato a 50050 -> 50200 (150 km)
    c_before = [
        c
        for c in client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
        if c["status"] == "CONSOLIDATED"
    ][0]
    assert c_before["start_odometer"] == 50050

    # Imposto rental_start_odometer = 50000 -> PATCH ricalcola automaticamente a 50000 -> 50200 (200 km)
    r_patch = client.patch(
        f"/api/vehicles/{v1.id}",
        json={
            "rental_start_date": (today - timedelta(days=2)).isoformat(),
            "rental_daily_km_limit": 200,
            "rental_start_odometer": 50000,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_patch.status_code == 200

    c_after = [
        c
        for c in client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
        if c["status"] == "CONSOLIDATED"
    ][0]
    assert c_after["start_odometer"] == 50000
    assert c_after["total_km"] == 200
    assert Decimal(c_after["cost_per_km"]) == Decimal("0.200000")
    bd = c_after["breakdown"]
    assert bd["attributed_km"] == 100
    assert bd["unattributed_km"] == 100
    assert bd["unattributed_pct"] == 50.0
    assert Decimal(bd["unattributed_amount_eur"]) == Decimal("20.00")
    assert bd["user_shares"][0]["user_id"] == vol_a.id
    assert bd["user_shares"][0]["usage_pct"] == 50.0
    assert Decimal(bd["user_shares"][0]["amount_eur"]) == Decimal("20.00")


def test_refuel_and_rectify_in_zar_currency_and_recalculate_endpoint(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]

    # Aggiorna tasso predefinito a 21.00 R/EUR
    r_set = client.put(
        "/api/admin/settings",
        json={"settings": {"zar_per_eur": "21.00"}},
        headers=headers_for("admin@example.com"),
    )
    assert r_set.status_code == 200
    dash = client.get("/api/dashboard", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(dash["currency"]["zar_per_eur"]) == Decimal("21")

    # Crea budget per verificare che la rettifica preservi budget_id
    b_id = client.post(
        "/api/budgets",
        json={"name": "Gruppo Cape", "category": "PERSONAL_POOL", "allocated_amount": "2000.00", "currency": "ZAR", "exchange_rate_zar_per_eur": "20.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # Pieno in ZAR usando cambio di default (21.00): R 1050.00 => 50.00 EUR
    r_zar = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50200,
            "amount": "1050.00",
            "currency": "ZAR",
            "liters": "45.000",
            "refuel_type": "FULL",
            "budget_id": b_id,
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_zar.status_code == 201
    ref_data = r_zar.json()["refuel"]
    assert ref_data["original_currency"] == "ZAR"
    assert Decimal(ref_data["original_amount"]) == Decimal("1050.00")
    assert Decimal(ref_data["amount_eur"]) == Decimal("50.00")
    assert Decimal(ref_data["exchange_rate_zar_per_eur"]) == Decimal("21.000000")

    # Rettifica in ZAR con cambio esplicito 20.00: R 1200.00 => 60.00 EUR, budget_id preservato
    r_rect = client.post(
        f"/api/refuels/{ref_data['id']}/rectify",
        json={
            "reason": "Scontrino corretto in Rand",
            "new_amount": "1200.00",
            "new_currency": "ZAR",
            "new_exchange_rate_zar_per_eur": "20.00",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rect.status_code == 200
    rep = r_rect.json()["replacement"]
    assert rep["original_currency"] == "ZAR"
    assert Decimal(rep["original_amount"]) == Decimal("1200.00")
    assert Decimal(rep["amount_eur"]) == Decimal("60.00")
    assert rep["budget_id"] == b_id

    # Endpoint ricalcolo manuale
    r_rec = client.post("/api/refuels/recalculate", headers=headers_for("vol_a@example.com"))
    assert r_rec.status_code == 200
    assert r_rec.json()["recalculated_vehicles"] >= 1


def test_refuel_km_delta_consumption_open_live_km_and_vehicle_stats(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]  # current_odometer = 50000
    t0 = now_rome() - timedelta(days=3)

    # Imposta rental_start_odometer = 49800 così anche il 1° rifornimento ha delta +200 km
    assert client.patch(
        f"/api/vehicles/{v1.id}",
        json={"rental_start_date": t0.date().isoformat(), "rental_daily_km_limit": 200, "rental_start_odometer": 49800},
        headers=headers_for("admin@example.com"),
    ).status_code == 200

    # Pieno 1 a 50000 km (20 L) -> delta +200 km da 49800
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL", "refuel_date": t0.isoformat()},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Rabbocco parziale a 50150 km (10 L) -> delta +150 km da 50000
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50150, "amount_eur": "20.00", "liters": "10.000", "refuel_type": "PARTIAL", "refuel_date": (t0 + timedelta(days=1)).isoformat()},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 201

    # Pieno 2 a 50400 km (15 L) -> delta +250 km da 50150; ciclo 50000->50400 = 400 km, 25 L => 16.0 km/L, 6.25 L/100km
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50400, "amount_eur": "30.00", "liters": "15.000", "refuel_type": "FULL", "refuel_date": (t0 + timedelta(days=2)).isoformat()},
        headers=headers_for("vol_b@example.com"),
    ).status_code == 201

    # Viaggio successivo fino a 50480 km -> live_km_since_start sul ciclo OPEN = 80 km
    t_id = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50400, "trip_type": "WORK", "destination": "Porto"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    assert client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 50480}, headers=headers_for("vol_a@example.com")).status_code == 200

    refuels = client.get(f"/api/refuels?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    by_odo = {r["odometer"]: r for r in refuels}
    assert by_odo[50000]["km_since_prev"] == 200
    assert by_odo[50000]["prev_odometer"] == 49800
    assert by_odo[50150]["km_since_prev"] == 150
    assert by_odo[50400]["km_since_prev"] == 250

    cycles = client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    c_mid = next(c for c in cycles if c["start_odometer"] == 50000 and c["end_odometer"] == 50400)
    assert c_mid["km_per_liter"] == 16.0
    assert c_mid["liters_per_100km"] == 6.25
    c_open = next(c for c in cycles if c["status"] == "OPEN")
    assert c_open["live_km_since_start"] == 80

    vehicles = client.get("/api/vehicles", headers=headers_for("admin@example.com")).json()
    v1_data = next(v for v in vehicles if v["id"] == v1.id)
    fs = v1_data["fuel_stats"]
    assert fs["refuels_count"] == 3
    assert fs["cycles_count"] == 2
    assert fs["km_since_last_refuel"] == 80
    assert fs["avg_km_per_liter"] == 13.33
    assert fs["avg_liters_per_100km"] == 7.5

