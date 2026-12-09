from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from app.utils.time import now_rome
from tests.conftest import headers_for


def test_multiple_budgets_tracking_alerts_and_removal(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]

    # 1. Creazione di due budget distinti: Carburante Lavoro (auto-track) + Fondo Manutenzione
    r_b1 = client.post(
        "/api/budgets",
        json={
            "name": "Carburante Progetto SCU",
            "category": "WORK_FUEL",
            "allocated_amount_eur": "20.00",
            "alert_threshold_pct": 70,
            "auto_track_work_costs": True,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_b1.status_code == 201
    b1_id = r_b1.json()["id"]

    r_b2 = client.post(
        "/api/budgets",
        json={
            "name": "Fondo Manutenzione Flotta",
            "category": "MAINTENANCE",
            "allocated_amount_eur": "150.00",
            "vehicle_id": v2.id,
            "alert_threshold_pct": 80,
            "auto_track_work_costs": False,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_b2.status_code == 201
    b2_id = r_b2.json()["id"]

    # Budget vuoto senza movimenti -> eliminabile fisicamente
    r_b3 = client.post(
        "/api/budgets",
        json={"name": "Budget Temporaneo", "category": "GENERAL", "allocated_amount_eur": "50.00"},
        headers=headers_for("admin@example.com"),
    )
    assert r_b3.status_code == 201
    b3_id = r_b3.json()["id"]
    r_del_b3 = client.delete(f"/api/budgets/{b3_id}", headers=headers_for("admin@example.com"))
    assert r_del_b3.status_code == 200
    assert r_del_b3.json()["mode"] == "deleted"

    # Rifornimento pieno iniziale + viaggio WORK 100 km + pieno finale (30 € / 200 km = 0.15 €/km => 15.00 €)
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_id = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "WORK", "destination": "Ente"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    # Verifica b1: 15.00 € su 20.00 € = 75% (>= 70% soglia -> WARNING)
    budgets = client.get("/api/budgets", headers=headers_for("admin@example.com")).json()
    by_id = {b["id"]: b for b in budgets}
    assert Decimal(by_id[b1_id]["spent_eur"]) == Decimal("15.00")
    assert Decimal(by_id[b1_id]["remaining_eur"]) == Decimal("5.00")
    assert by_id[b1_id]["status_flag"] == "WARNING"

    # Alert presente in dashboard
    dash = client.get("/api/dashboard", headers=headers_for("admin@example.com")).json()
    assert any(a["kind"] == "BUDGET_ALERT" and a["entity_id"] == b1_id for a in dash["alerts"])

    # Ricarica +50 € e spesa manuale 40 € su b2 -> disponibile 200 €, speso 40 €, residuo 160 €
    client.post(
        f"/api/budgets/{b2_id}/transactions",
        json={"tx_type": "TOP_UP", "amount_eur": "50.00", "description": "Integrazione fondi"},
        headers=headers_for("admin@example.com"),
    )
    r_tx = client.post(
        f"/api/budgets/{b2_id}/transactions",
        json={"tx_type": "EXPENSE", "amount_eur": "40.00", "description": "Cambio tergicristalli"},
        headers=headers_for("admin@example.com"),
    )
    assert r_tx.status_code == 201
    b2_data = r_tx.json()
    assert Decimal(b2_data["effective_budget_eur"]) == Decimal("200.00")
    assert Decimal(b2_data["spent_eur"]) == Decimal("40.00")
    assert Decimal(b2_data["remaining_eur"]) == Decimal("160.00")

    # Rimozione budget con movimenti -> archiviato (non eliminato)
    r_arch_b2 = client.delete(f"/api/budgets/{b2_id}", headers=headers_for("admin@example.com"))
    assert r_arch_b2.status_code == 200
    assert r_arch_b2.json()["mode"] == "archived"

    # Volontario non può creare budget -> 403
    assert client.post(
        "/api/budgets",
        json={"name": "Non autorizzato", "category": "GENERAL", "allocated_amount_eur": "10.00"},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 403


def test_add_delete_archive_and_restore_vehicles(client: TestClient, seeded_data):
    # 1. Admin aggiunge un terzo veicolo
    r_new = client.post(
        "/api/vehicles",
        json={"name": "Fiorino SCU", "make": "Fiat", "model": "Fiorino", "plate": "CC333CC", "current_odometer": 1000},
        headers=headers_for("admin@example.com"),
    )
    assert r_new.status_code == 201
    v3_id = r_new.json()["id"]

    # 2. Volontario non può rimuovere veicoli -> 403
    assert client.delete(f"/api/vehicles/{v3_id}", headers=headers_for("vol_a@example.com")).status_code == 403

    # 3. Veicolo senza storico -> eliminazione fisica ("deleted")
    r_del = client.delete(f"/api/vehicles/{v3_id}", headers=headers_for("admin@example.com"))
    assert r_del.status_code == 200
    assert r_del.json()["mode"] == "deleted"
    assert client.get(f"/api/vehicles/{v3_id}", headers=headers_for("admin@example.com")).status_code == 404

    # 4. Veicolo con viaggio attivo -> 409 Conflict
    v2 = seeded_data["v2"]
    t_id = client.post(
        "/api/trips/start",
        json={"vehicle_id": v2.id, "start_odometer": 12000, "trip_type": "WORK", "destination": "Sede"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    assert client.delete(f"/api/vehicles/{v2.id}", headers=headers_for("admin@example.com")).status_code == 409

    # 5. Concluso il viaggio -> rimozione archivia il veicolo preservando lo storico
    client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 12020}, headers=headers_for("vol_a@example.com"))
    r_arch = client.delete(f"/api/vehicles/{v2.id}", headers=headers_for("admin@example.com"))
    assert r_arch.status_code == 200
    assert r_arch.json()["mode"] == "archived"

    active_ids = [v["id"] for v in client.get("/api/vehicles", headers=headers_for("admin@example.com")).json()]
    assert v2.id not in active_ids

    # 6. Ripristino del veicolo archiviato
    r_rest = client.post(f"/api/vehicles/{v2.id}/restore", headers=headers_for("admin@example.com"))
    assert r_rest.status_code == 200
    assert r_rest.json()["is_active"] is True
    assert r_rest.json()["status"] == "AVAILABLE"


def test_two_group_budgets_with_shared_users_and_joint_outing(client: TestClient, seeded_data):
    """
    Due gruppi con utenti condivisi:
    - Gruppo A: [vol_a, vol_c] (vol_c è condiviso!)
    - Gruppo B: [vol_b, vol_c] (vol_c è condiviso!)
    Uscita congiunta (PERSONAL, 100 km a 0.15 €/km = 15.00 €) con A, B e C (5.00 € ciascuno):
    - A -> 5.00 € a Gruppo A
    - B -> 5.00 € a Gruppo B
    - C (condiviso tra A e B) -> 2.50 € a Gruppo A + 2.50 € a Gruppo B (zero doppi conteggi)
    Totale Gruppo A = 7.50 €, Totale Gruppo B = 7.50 €, somma = 15.00 €.
    Se poi vol_a fa un viaggio esplicitamente assegnato al solo Gruppo A (budget_id=A),
    anche con B a bordo l'intero costo va solo a Gruppo A.
    """
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    b_a = client.post(
        "/api/budgets",
        json={
            "name": "Fondo Gruppo A",
            "group_name": "Gruppo A",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "100.00",
            "auto_track_members_personal": True,
            "member_ids": [vol_a.id, vol_c.id],
        },
        headers=headers_for("admin@example.com"),
    )
    assert b_a.status_code == 201
    b_a_id = b_a.json()["id"]

    b_b = client.post(
        "/api/budgets",
        json={
            "name": "Fondo Gruppo B",
            "group_name": "Gruppo B",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "100.00",
            "auto_track_members_personal": True,
            "member_ids": [vol_b.id, vol_c.id],
        },
        headers=headers_for("admin@example.com"),
    )
    assert b_b.status_code == 201
    b_b_id = b_b.json()["id"]

    # Pieno iniziale a 50.000 km
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    # Uscita congiunta 100 km (50.000 -> 50.100) con A, B, C senza budget_id esplicito
    t1 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Uscita congiunta",
            "passenger_ids": [vol_b.id, vol_c.id],
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))

    # Uscita dedicata al solo Gruppo A (50.100 -> 50.200, 100 km = 15.00 € esplicito su b_a_id)
    t2 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50100,
            "trip_type": "PERSONAL",
            "destination": "Attività Gruppo A",
            "passenger_ids": [vol_b.id],
            "budget_id": b_a_id,
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t2}/end", json={"end_odometer": 50200}, headers=headers_for("vol_a@example.com"))

    # Pieno finale a 50.200 km per 30.00 € => 0.15 €/km
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    by_id = {b["id"]: b for b in client.get("/api/budgets", headers=headers_for("admin@example.com")).json()}
    # Gruppo A: 7.50 (uscita congiunta) + 15.00 (viaggio t2 dedicato) = 22.50 €
    assert Decimal(by_id[b_a_id]["spent_eur"]) == Decimal("22.50")
    assert Decimal(by_id[b_a_id]["remaining_eur"]) == Decimal("77.50")
    # Gruppo B: solo 7.50 € dall'uscita congiunta
    assert Decimal(by_id[b_b_id]["spent_eur"]) == Decimal("7.50")
    assert Decimal(by_id[b_b_id]["remaining_eur"]) == Decimal("92.50")

    # Filtro per gruppo
    only_a = client.get("/api/budgets?group_name=Gruppo%20A", headers=headers_for("vol_c@example.com")).json()
    assert len(only_a) == 1 and only_a[0]["id"] == b_a_id


def test_budget_filter_on_trips_and_refuels(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    b1 = client.post(
        "/api/budgets",
        json={"name": "Budget Alpha", "category": "WORK_FUEL", "allocated_amount_eur": "100.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]
    b2 = client.post(
        "/api/budgets",
        json={"name": "Budget Beta", "category": "WORK_FUEL", "allocated_amount_eur": "100.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    t1 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "WORK", "destination": "Alpha", "budget_id": b1},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50010}, headers=headers_for("vol_a@example.com"))

    t2 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50010, "trip_type": "WORK", "destination": "Beta", "budget_id": b2},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t2}/end", json={"end_odometer": 50020}, headers=headers_for("vol_a@example.com"))

    r1 = client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50020, "amount_eur": "30.00", "liters": "17.000", "refuel_type": "FULL", "budget_id": b1},
        headers=headers_for("vol_a@example.com"),
    ).json()["refuel"]["id"]
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50050, "amount_eur": "25.00", "liters": "14.000", "refuel_type": "FULL", "budget_id": b2},
        headers=headers_for("vol_b@example.com"),
    )

    trips_b1 = client.get(f"/api/trips?budget_id={b1}", headers=headers_for("vol_a@example.com")).json()
    assert [t["id"] for t in trips_b1] == [t1]

    refuels_b1 = client.get(f"/api/refuels?budget_id={b1}", headers=headers_for("vol_a@example.com")).json()
    assert [r["id"] for r in refuels_b1] == [r1]


def test_group_profile_without_cap_rename_and_cross_group_passenger(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Crea Gruppo 1 (auto v1, membro vol_a) e Gruppo 2 (auto v2, membro vol_b) senza tetto EUR (0.00)
    r_g1 = client.post(
        "/api/budgets",
        json={
            "name": "Gruppo 1",
            "group_name": "Gruppo 1",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "0.00",
            "vehicle_id": v1.id,
            "auto_track_members_personal": True,
            "member_ids": [vol_a.id],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_g1.status_code == 201
    g1_id = r_g1.json()["id"]
    assert r_g1.json()["status_flag"] == "OK"
    assert r_g1.json()["vehicle_plate"] == v1.plate

    r_g2 = client.post(
        "/api/budgets",
        json={
            "name": "Gruppo 2",
            "group_name": "Gruppo 2",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "0.00",
            "vehicle_id": v2.id,
            "auto_track_members_personal": True,
            "member_ids": [vol_b.id],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_g2.status_code == 201
    g2_id = r_g2.json()["id"]

    # Rinomina Gruppo 1 -> Gruppo Nord (aggiorna anche group_name coerentemente)
    r_ren = client.patch(
        f"/api/budgets/{g1_id}",
        json={"name": "Gruppo Nord"},
        headers=headers_for("admin@example.com"),
    )
    assert r_ren.status_code == 200
    assert r_ren.json()["name"] == "Gruppo Nord"
    assert r_ren.json()["group_name"] == "Gruppo Nord"

    # Viaggio sull'auto del Gruppo Nord con vol_b (dell'altro gruppo) come passeggero
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_id = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Uscita con altro gruppo",
            "passenger_ids": [vol_b.id],
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    by_id = {b["id"]: b for b in client.get("/api/budgets", headers=headers_for("admin@example.com")).json()}
    # 15.00 EUR divisi a metà -> 7.50 EUR ciascuno, nessun falso EXCEEDED
    assert Decimal(by_id[g1_id]["spent_eur"]) == Decimal("7.50")
    assert Decimal(by_id[g2_id]["spent_eur"]) == Decimal("7.50")
    assert by_id[g1_id]["status_flag"] == "OK"
    assert by_id[g2_id]["status_flag"] == "OK"

    # Filtro viaggi per ciascun profilo mostra il viaggio ad entrambi i gruppi coinvolti
    assert any(t["id"] == t_id for t in client.get(f"/api/trips?budget_id={g1_id}", headers=headers_for("vol_a@example.com")).json())
    assert any(t["id"] == t_id for t in client.get(f"/api/trips?budget_id={g2_id}", headers=headers_for("vol_b@example.com")).json())


def test_vehicle_rental_contract_remaining_warning_excess_and_auto_fallback(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    today = now_rome().date()

    # 1. Contratto con soglia OK (5 giorni inclusivi * 100 km/g = 500 km max, percorsi 200 km -> 300 km rimasti)
    r_ok = client.patch(
        f"/api/vehicles/{v1.id}",
        json={
            "rental_start_date": (today - timedelta(days=4)).isoformat(),
            "rental_daily_km_limit": 100,
            "rental_start_odometer": 49800,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_ok.status_code == 200
    rk_ok = r_ok.json()["rental_km"]
    assert rk_ok["elapsed_days"] == 5
    assert rk_ok["allowed_km"] == 500
    assert rk_ok["driven_km"] == 200
    assert rk_ok["remaining_km"] == 300
    assert rk_ok["excess_km"] == 0
    assert rk_ok["status"] == "OK"
    assert rk_ok["start_odometer_auto"] is False

    # 2. Soglia WARNING (>= 85%: percorsi 450 km su 500 km max -> 50 km rimasti)
    r_warn = client.patch(
        f"/api/vehicles/{v1.id}",
        json={"current_odometer": 50250},
        headers=headers_for("admin@example.com"),
    )
    assert r_warn.status_code == 200
    rk_warn = r_warn.json()["rental_km"]
    assert rk_warn["driven_km"] == 450
    assert rk_warn["remaining_km"] == 50
    assert rk_warn["excess_km"] == 0
    assert rk_warn["status"] == "WARNING"

    # 3. Soglia EXCEEDED (percorsi 620 km su 500 km max -> Eccedenza +120 km)
    r_exc = client.patch(
        f"/api/vehicles/{v1.id}",
        json={"current_odometer": 50420},
        headers=headers_for("admin@example.com"),
    )
    assert r_exc.status_code == 200
    rk_exc = r_exc.json()["rental_km"]
    assert rk_exc["driven_km"] == 620
    assert rk_exc["remaining_km"] == 0
    assert rk_exc["excess_km"] == 120
    assert rk_exc["status"] == "EXCEEDED"

    # 4. Contratto non ancora iniziato (data futura) -> NOT_STARTED
    r_future = client.patch(
        f"/api/vehicles/{v1.id}",
        json={"rental_start_date": (today + timedelta(days=3)).isoformat()},
        headers=headers_for("admin@example.com"),
    )
    assert r_future.status_code == 200
    assert r_future.json()["rental_km"]["status"] == "NOT_STARTED"

    # 5. Pulizia campi contratto -> rental_km torna None
    r_clear = client.patch(
        f"/api/vehicles/{v1.id}",
        json={"rental_start_date": "", "rental_daily_km_limit": "", "rental_start_odometer": ""},
        headers=headers_for("admin@example.com"),
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["rental_km"] is None

    # 6. Auto-fallback rental_start_odometer dal primo viaggio dalla data di inizio rent
    r_start = client.post(
        "/api/trips/start",
        json={"vehicle_id": v2.id, "start_odometer": 12000, "trip_type": "WORK", "destination": "Test Rent"},
        headers=headers_for("vol_b@example.com"),
    )
    assert r_start.status_code == 201
    t_id = r_start.json()["trip"]["id"]
    r_end = client.post(
        f"/api/trips/{t_id}/end",
        json={"end_odometer": 12150},
        headers=headers_for("vol_b@example.com"),
    )
    assert r_end.status_code == 200

    r_auto = client.patch(
        f"/api/vehicles/{v2.id}",
        json={"rental_start_date": (today - timedelta(days=1)).isoformat(), "rental_daily_km_limit": 100},
        headers=headers_for("admin@example.com"),
    )
    assert r_auto.status_code == 200
    rk_auto = r_auto.json()["rental_km"]
    assert rk_auto["start_odometer_auto"] is True
    assert rk_auto["start_odometer"] == 12000
    assert rk_auto["driven_km"] == 150
    assert rk_auto["allowed_km"] == 200
    assert rk_auto["remaining_km"] == 50
    assert rk_auto["status"] == "OK"

    # Dashboard espone lo stesso oggetto rental_km sul veicolo
    dash = client.get("/api/dashboard", headers=headers_for("admin@example.com")).json()
    v2_dash = next(x for x in dash["vehicles"] if x["id"] == v2.id)
    assert v2_dash["rental_km"]["remaining_km"] == 50
