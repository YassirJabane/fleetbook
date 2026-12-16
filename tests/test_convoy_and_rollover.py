from datetime import timedelta
from decimal import Decimal

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.models.enums import UserRole, VehicleStatus
from app.models.user import User
from app.models.vehicle import Vehicle
from app.services import export_engine
from app.utils.time import now_rome
from tests.conftest import headers_for


def _setup_full_cycle(client: TestClient, vehicle_id: int, start_odo: int, end_odo: int, amount_eur: str) -> None:
    r1 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": vehicle_id,
            "odometer": start_odo,
            "amount_eur": "40.00",
            "liters": "25.000",
            "refuel_type": "FULL",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": vehicle_id,
            "odometer": end_odo,
            "amount_eur": amount_eur,
            "liters": "15.000",
            "refuel_type": "FULL",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r2.status_code == 201


def test_convoy_5_plus_2_equal_split_async_consolidation_and_breakdown(
    client: TestClient, db_session: Session, seeded_data
):
    """
    Scenario 5 persone su Auto A + 2 persone su Auto B verso la stessa location:
    - Auto A percorre 100 km (costo consolidato 15.00 €)
    - Auto B percorre 100 km (costo consolidato 15.00 €)
    - Totale convoglio = 30.00 € / 7 partecipanti = ~4.28-4.29 € a testa
      (e MAI 3.00 € su Auto A vs 7.50 € su Auto B).
    """
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    admin = seeded_data["admin"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    u5 = User(full_name="Volontario D", email="vol_d@example.com", role=UserRole.VOLUNTEER, is_active=True)
    u6 = User(full_name="Volontario E", email="vol_e@example.com", role=UserRole.VOLUNTEER, is_active=True)
    u7 = User(full_name="Volontario F", email="vol_f@example.com", role=UserRole.VOLUNTEER, is_active=True)
    db_session.add_all([u5, u6, u7])
    db_session.commit()

    # Pieni iniziali per entrambe le auto
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Controllo anti-duplicato: stessa persona su due auto viene rifiutata
    r_dup = client.post(
        "/api/convoys/start",
        json={
            "name": "Gita Duplicata",
            "destination": "Cape Point",
            "cars": [
                {"vehicle_id": v1.id, "driver_id": vol_a.id, "start_odometer": 50000, "passenger_ids": [vol_b.id]},
                {"vehicle_id": v2.id, "driver_id": vol_c.id, "start_odometer": 12000, "passenger_ids": [vol_b.id]},
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_dup.status_code == 400

    # Avvio convoglio 5 (Auto 1) + 2 (Auto 2) = 7 persone
    r_conv = client.post(
        "/api/convoys/start",
        json={
            "name": "Gita Cape Point",
            "origin": "Sede",
            "destination": "Cape Point",
            "cars": [
                {
                    "vehicle_id": v1.id,
                    "driver_id": vol_a.id,
                    "start_odometer": 50000,
                    "passenger_ids": [vol_b.id, vol_c.id, u5.id, u6.id],
                },
                {
                    "vehicle_id": v2.id,
                    "driver_id": admin.id,
                    "start_odometer": 12000,
                    "passenger_ids": [u7.id],
                },
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_conv.status_code == 201
    data = r_conv.json()
    assert data["convoy"]["participants_count"] == 7
    assert data["convoy"]["vehicles_count"] == 2
    t1_id = data["trips"][0]["id"]
    t2_id = data["trips"][1]["id"]

    # Termina entrambi i viaggi dopo 100 km ciascuno
    assert client.post(
        f"/api/trips/{t1_id}/end",
        json={"end_odometer": 50100},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 200
    assert client.post(
        f"/api/trips/{t2_id}/end",
        json={"end_odometer": 12100},
        headers=headers_for("admin@example.com"),
    ).status_code == 200

    # Consolidamento ASINCRONO: fa il pieno prima solo Auto 1 (15.00 € su 100 km)
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "15.00", "liters": "10.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    acc_mid = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_uid_mid = {u["user_id"]: u for u in acc_mid["users"]}
    all_7 = [admin.id, vol_a.id, vol_b.id, vol_c.id, u5.id, u6.id, u7.id]
    assert sum(Decimal(str(by_uid_mid[uid]["personal_consumed"])) for uid in all_7) == Decimal("15.00")
    # Anche chi era su Auto 2 (admin, u7) riceve 1/7 del costo di Auto 1 (~2.14 €)
    assert Decimal(str(by_uid_mid[u7.id]["personal_consumed"])) in (Decimal("2.14"), Decimal("2.15"))

    # Ora consolida anche Auto 2 (15.00 € su 100 km)
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12100, "amount_eur": "15.00", "liters": "10.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    acc_final = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_uid_final = {u["user_id"]: u for u in acc_final["users"]}
    assert sum(Decimal(str(by_uid_final[uid]["personal_consumed"])) for uid in all_7) == Decimal("30.00")
    for uid in all_7:
        # 30.00 / 7 = 4.2857... -> tra 4.28 e 4.30 € a testa (equilibrato!)
        assert Decimal("4.28") <= Decimal(str(by_uid_final[uid]["personal_consumed"])) <= Decimal("4.30")
        # Km pesati uguali per tutti: 100/7 + 100/7 = 28.6 km
        assert abs(by_uid_final[uid]["personal_km"] - 28.6) <= 0.1

    # Verifica breakdown ciclo di Auto 1 (mostra tutti i 7 partecipanti con 0 km non attribuiti)
    cycles = client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    cons_cycle = next(c for c in cycles if c["status"] == "CONSOLIDATED")
    assert cons_cycle["breakdown"]["unattributed_km"] == 0
    assert len(cons_cycle["breakdown"]["user_shares"]) == 7

    # Verifica Export CSV e PDF includono la colonna Convoglio
    csv_bytes, _, _ = export_engine.export_report(db_session, kind="trips", fmt="csv")
    csv_text = csv_bytes.decode("utf-8")
    assert "Convoglio" in csv_text
    assert "Gita Cape Point" in csv_text

    pdf_bytes, _, _ = export_engine.export_report(db_session, kind="trips", fmt="pdf")
    assert pdf_bytes.startswith(b"%PDF")


def test_convoy_join_on_start_stop_and_retroactive_link_unlink(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    _setup_full_cycle(client, v1.id, 50000, 50100, "20.00")
    _setup_full_cycle(client, v2.id, 12000, 12100, "20.00")

    # 1. Auto 1 parte creando un convoglio; Auto 2 si aggancia al volo
    r_s1 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50100,
            "trip_type": "PERSONAL",
            "destination": "Spiaggia",
            "passenger_ids": [vol_b.id],
            "create_convoy": True,
            "convoy_name": "Spiaggia Convoglio",
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_s1.status_code == 201
    t1 = r_s1.json()["trip"]
    cid = t1["segments"][0]["convoy_id"]
    assert cid is not None

    r_s2 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v2.id,
            "start_odometer": 12100,
            "trip_type": "PERSONAL",
            "destination": "Spiaggia",
            "convoy_id": cid,
        },
        headers=headers_for("vol_c@example.com"),
    )
    assert r_s2.status_code == 201
    t2 = r_s2.json()["trip"]
    assert t2["segments"][0]["convoy_id"] == cid
    assert t2["segments"][0]["convoy_participants_count"] == 3

    # Tappa su Auto 1 senza convoy_id -> il segmento 2 esce dal convoglio
    r_stop = client.post(
        f"/api/trips/{t1['id']}/stop",
        json={
            "current_odometer": 50150,
            "next_destination": "Ritorno solo",
            "next_trip_type": "PERSONAL",
            "next_passenger_ids": [],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_stop.status_code == 200
    assert r_stop.json()["trip"]["segments"][1]["convoy_id"] is None

    # Chiude entrambi i viaggi
    assert client.post(
        f"/api/trips/{t1['id']}/end",
        json={"end_odometer": 50200},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 200
    assert client.post(
        f"/api/trips/{t2['id']}/end",
        json={"end_odometer": 12200},
        headers=headers_for("vol_c@example.com"),
    ).status_code == 200

    # Pieni di chiusura per consolidare i due viaggi
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12200, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Scollega il segmento di Auto 2 dal convoglio -> la contabilità ritorna individuale
    seg2_id = t2["segments"][0]["id"]
    r_un = client.delete(f"/api/convoys/{cid}/segments/{seg2_id}", headers=headers_for("vol_c@example.com"))
    assert r_un.status_code == 200

    acc_after_unlink = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_uid = {u["user_id"]: u for u in acc_after_unlink["users"]}
    # Seg 1 v1 (50km, 10€) diviso A+B (5.00 € ciascuno) + Seg 2 v1 (50km, 10€) solo A -> A=15.00, B=5.00; v2 (100km, 20€) solo C -> C=20.00
    assert Decimal(str(by_uid[vol_a.id]["personal_consumed"])) == Decimal("15.00")
    assert Decimal(str(by_uid[vol_b.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(by_uid[vol_c.id]["personal_consumed"])) == Decimal("20.00")

    # Ri-collega a posteriori Seg 1 di Auto 1 e Seg 1 di Auto 2 in un nuovo convoglio
    seg1_id = t1["segments"][0]["id"]
    r_link = client.post(
        "/api/convoys/link",
        json={"segment_ids": [seg1_id, seg2_id], "name": "Ricollegato"},
        headers=headers_for("admin@example.com"),
    )
    assert r_link.status_code == 200
    assert r_link.json()["convoy"]["participants_count"] == 3

    acc_after_link = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_uid2 = {u["user_id"]: u for u in acc_after_link["users"]}
    # Pool convoglio: Seg 1 v1 (10.00 / 3 = 3.34+3.33+3.33) + Seg 1 v2 (20.00 / 3 = 6.67+6.67+6.66) + Seg 2 v1 (10.00 solo A)
    assert Decimal(str(by_uid2[vol_a.id]["personal_consumed"])) == Decimal("20.01")
    assert Decimal(str(by_uid2[vol_b.id]["personal_consumed"])) == Decimal("10.00")
    assert Decimal(str(by_uid2[vol_c.id]["personal_consumed"])) == Decimal("9.99")
    assert (
        Decimal(str(by_uid2[vol_a.id]["personal_consumed"]))
        + Decimal(str(by_uid2[vol_b.id]["personal_consumed"]))
        + Decimal(str(by_uid2[vol_c.id]["personal_consumed"]))
    ) == Decimal("40.00")


def test_mid_rent_vehicle_replacement_bidirectional_rollover_and_alerts(
    client: TestClient, db_session: Session, seeded_data
):
    today = now_rome().date()
    start_10d = today - timedelta(days=9)  # 10 giorni inclusi (start .. today)

    # Auto 1: contratto 100 km/giorno -> 1000 km consentiti, percorsi 600 km -> +400 km residui
    r_v1 = client.post(
        "/api/vehicles",
        json={
            "name": "Rent Auto 1",
            "make": "VW",
            "model": "Polo",
            "plate": "RR111RR",
            "current_odometer": 1600,
            "rental_start_date": start_10d.isoformat(),
            "rental_daily_km_limit": 100,
            "rental_start_odometer": 1000,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_v1.status_code == 201
    car1_id = r_v1.json()["id"]
    assert r_v1.json()["rental_km"]["remaining_km"] == 400

    # Aggiunge un pieno parziale per generare avviso ciclo carburante aperto
    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": car1_id,
            "odometer": 1500,
            "amount_eur": "25.00",
            "liters": "15.000",
            "refuel_type": "PARTIAL",
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    detail_before = client.get(f"/api/vehicles/{car1_id}", headers=headers_for("admin@example.com")).json()
    assert detail_before["has_open_fuel_cycle"] is True

    # Sostituzione mid-rent oggi (mode='create', stessa data di swap -> niente doppio conteggio del giorno!)
    r_rep = client.post(
        f"/api/vehicles/{car1_id}/replace",
        json={
            "swap_date": today.isoformat(),
            "old_final_odometer": 1600,
            "archive_old_vehicle": False,
            "mode": "create",
            "new_name": "Rent Auto 2",
            "new_make": "Renault",
            "new_model": "Clio",
            "new_plate": "RR222RR",
            "new_start_odometer": 200,
            "new_daily_km_limit": 100,
            "notes": "Cambio per tagliando",
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rep.status_code == 200
    rep_data = r_rep.json()
    assert rep_data["rollover_km"] == 400
    assert rep_data["old_vehicle"]["is_active"] is True
    assert rep_data["old_vehicle"]["rental_end_date"] == today.isoformat()
    car2 = rep_data["new_vehicle"]
    car2_id = car2["id"]
    assert car2["replaces_vehicle_id"] == car1_id
    assert car2["rental_km"]["rollover_km"] == 400
    assert car2["rental_km"]["own_allowed_km"] == 0
    assert car2["rental_km"]["allowed_km"] == 400
    assert car2["rental_km"]["remaining_km"] == 400
    assert len(car2["rental_km"]["chain"]) == 2

    # Rollover DINAMICO: se viene registrato un viaggio dimenticato da 100 km su Auto 1, Auto 2 scende a +300 km
    assert client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": car1_id,
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Officina",
                    "start_odometer": 1600,
                    "end_odometer": 1700,
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    car2_updated = client.get(f"/api/vehicles/{car2_id}", headers=headers_for("admin@example.com")).json()
    assert car2_updated["rental_km"]["rollover_km"] == 300
    assert car2_updated["rental_km"]["allowed_km"] == 300

    # Archivia Auto 1 dopo la verifica
    assert client.delete(f"/api/vehicles/{car1_id}", headers=headers_for("admin@example.com")).status_code == 200
    assert client.get(f"/api/vehicles/{car1_id}", headers=headers_for("admin@example.com")).json()["is_active"] is False

    # Rollover BIDIREZIONALE (eccedenza negativa -> passa il debito all'auto 3)
    # Su Auto 2 percorriamo 550 km (a fronte di 300 km consentiti -> -250 km di sforamento)
    r_trip2 = client.post(
        "/api/trips/start",
        json={"vehicle_id": car2_id, "start_odometer": 200, "trip_type": "WORK", "destination": "Trasferta"},
        headers=headers_for("admin@example.com"),
    )
    assert r_trip2.status_code == 201
    t2_id = r_trip2.json()["trip"]["id"]
    assert client.post(
        f"/api/trips/{t2_id}/end",
        json={"end_odometer": 750},
        headers=headers_for("admin@example.com"),
    ).status_code == 200

    # Verifica alert Dashboard per sforamento km rent
    dash = client.get("/api/dashboard", headers=headers_for("admin@example.com")).json()
    assert any(
        a["kind"] == "RENTAL_KM_ALERT" and a["entity_id"] == car2_id and a["severity"] == "CRITICAL"
        for a in dash["alerts"]
    )

    # Catena 3 auto: Auto 2 -> Auto 3 (eredita -250 km)
    r_rep2 = client.post(
        f"/api/vehicles/{car2_id}/replace",
        json={
            "swap_date": today.isoformat(),
            "old_final_odometer": 750,
            "archive_old_vehicle": True,
            "mode": "create",
            "new_name": "Rent Auto 3",
            "new_make": "Peugeot",
            "new_model": "208",
            "new_plate": "RR333RR",
            "new_start_odometer": 50,
            "new_daily_km_limit": 100,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rep2.status_code == 200
    car3 = r_rep2.json()["new_vehicle"]
    assert r_rep2.json()["rollover_km"] == -250
    assert car3["rental_km"]["rollover_km"] == -250
    assert car3["rental_km"]["status"] == "EXCEEDED"
    assert car3["rental_km"]["excess_km"] == 250
    assert len(car3["rental_km"]["chain"]) == 3

    # Override manuale + prevenzione collegamento circolare
    r_ov = client.patch(
        f"/api/vehicles/{car3['id']}",
        json={"rental_rollover_km_override": 150},
        headers=headers_for("admin@example.com"),
    )
    assert r_ov.status_code == 200
    assert r_ov.json()["rental_km"]["rollover_km"] == 150
    assert r_ov.json()["rental_km"]["rollover_source"] == "manual"
    assert r_ov.json()["rental_km"]["remaining_km"] == 150

    r_circ = client.patch(
        f"/api/vehicles/{car1_id}",
        json={"replaces_vehicle_id": car3["id"]},
        headers=headers_for("admin@example.com"),
    )
    assert r_circ.status_code == 400

    # Test sostituzione con mode="link" verso un veicolo già presente in flotta
    r_v4 = client.post(
        "/api/vehicles",
        json={
            "name": "Rent Auto 4 Preesistente",
            "make": "Fiat",
            "model": "Tipo",
            "plate": "RR444RR",
            "current_odometer": 5000,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_v4.status_code == 201
    car4_id = r_v4.json()["id"]

    r_link_rep = client.post(
        f"/api/vehicles/{car3['id']}/replace",
        json={
            "swap_date": today.isoformat(),
            "old_final_odometer": 50,
            "archive_old_vehicle": True,
            "mode": "link",
            "target_vehicle_id": car4_id,
            "new_daily_km_limit": 100,
            "new_start_odometer": 5000,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_link_rep.status_code == 200
    assert r_link_rep.json()["rollover_km"] == 150
    car4 = r_link_rep.json()["new_vehicle"]
    assert car4["replaces_vehicle_id"] == car3["id"]
    assert car4["rental_km"]["rollover_km"] == 150


def test_alembic_migration_0009_upgrade_and_downgrade(tmp_path):
    db_file = tmp_path / "mig_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    insp = inspect(eng)
    assert "convoys" in insp.get_table_names()
    seg_cols = {c["name"] for c in insp.get_columns("trip_segments")}
    veh_cols = {c["name"] for c in insp.get_columns("vehicles")}
    assert "convoy_id" in seg_cols
    assert {"rental_end_date", "replaces_vehicle_id", "rental_rollover_km_override"} <= veh_cols
    eng.dispose()

    command.downgrade(cfg, "0008_refuel_currency_fields")
    eng2 = create_engine(db_url)
    insp2 = inspect(eng2)
    assert "convoys" not in insp2.get_table_names()
    assert "convoy_id" not in {c["name"] for c in insp2.get_columns("trip_segments")}
    veh_cols2 = {c["name"] for c in insp2.get_columns("vehicles")}
    assert "rental_end_date" not in veh_cols2
    assert "replaces_vehicle_id" not in veh_cols2
    assert "rental_rollover_km_override" not in veh_cols2
    eng2.dispose()

    command.upgrade(cfg, "head")


def test_work_convoy_start_join_link_and_export(
    client: TestClient, db_session: Session, seeded_data
):
    """I convogli devono supportare sia Lavoro (WORK) sia Svago (PERSONAL), mantenendo 0 addebiti personali per WORK."""
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    _setup_full_cycle(client, v1.id, 50000, 50100, "20.00")
    _setup_full_cycle(client, v2.id, 12000, 12100, "20.00")

    # 1. Avvio convoglio multi-auto con modalità Lavoro (WORK)
    r_start = client.post(
        "/api/convoys/start",
        json={
            "name": "Servizio PS4L Convoglio",
            "trip_type": "WORK",
            "origin": "Sede",
            "destination": "PS4L",
            "cars": [
                {"vehicle_id": v1.id, "driver_id": vol_a.id, "start_odometer": 50100, "passenger_ids": [vol_b.id]},
                {"vehicle_id": v2.id, "driver_id": vol_c.id, "start_odometer": 12100, "passenger_ids": []},
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201, r_start.text
    start_data = r_start.json()
    cid1 = start_data["convoy"]["id"]
    assert start_data["convoy"]["trip_type"] == "WORK"
    assert start_data["convoy"]["has_personal"] is False
    assert start_data["convoy"]["per_person_cost_eur"] is None

    trips1 = start_data["trips"]
    t_v1 = next(t for t in trips1 if t["vehicle_id"] == v1.id)
    t_v2 = next(t for t in trips1 if t["vehicle_id"] == v2.id)
    assert t_v1["segments"][0]["trip_type"] == "WORK"
    assert t_v2["segments"][0]["trip_type"] == "WORK"

    # Tappa mantenendo il convoglio in modalità WORK
    r_stop = client.post(
        f"/api/trips/{t_v1['id']}/stop",
        json={
            "current_odometer": 50140,
            "next_destination": "PS4L Magazzino",
            "next_trip_type": "WORK",
            "next_passenger_ids": [vol_b.id],
            "convoy_id": cid1,
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_stop.status_code == 200, r_stop.text
    assert r_stop.json()["trip"]["segments"][1]["convoy_id"] == cid1

    # Chiusura dei due viaggi e consolidamento con pieni
    assert client.post(
        f"/api/trips/{t_v1['id']}/end",
        json={"end_odometer": 50200},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 200
    assert client.post(
        f"/api/trips/{t_v2['id']}/end",
        json={"end_odometer": 12200},
        headers=headers_for("vol_c@example.com"),
    ).status_code == 200

    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12200, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Nessun addebito personale generato dai segmenti WORK in convoglio
    acc = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    for u in acc["users"]:
        assert Decimal(str(u["personal_consumed"])) == Decimal("0.00")

    r_convoys = client.get("/api/convoys", headers=headers_for("admin@example.com"))
    assert r_convoys.status_code == 200
    c_item = next(c for c in r_convoys.json() if c["id"] == cid1)
    assert c_item["trip_type"] == "WORK"
    assert c_item["has_personal"] is False
    assert c_item["per_person_cost_eur"] is None
    assert Decimal(str(c_item["total_cost_eur"])) == Decimal("40.00")
    assert c_item["vehicles_count"] == 2
    assert c_item["participants_count"] == 3

    # Export CSV deve includere il nome convoglio lavoro
    csv_bytes, _, _ = export_engine.export_report(db_session, kind="trips", fmt="csv")
    csv_out = csv_bytes.decode("utf-8")
    assert "Servizio PS4L Convoglio" in csv_out
    pdf_bytes, _, _ = export_engine.export_report(db_session, kind="trips", fmt="pdf")
    assert pdf_bytes.startswith(b"%PDF")

    # 2. Avvio singolo WORK con create_convoy=True + aggancio seconda auto WORK
    r_j1 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50200,
            "trip_type": "WORK",
            "destination": "Ospedale",
            "create_convoy": True,
            "convoy_name": "Missione Ospedale",
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_j1.status_code == 201, r_j1.text
    cid2 = r_j1.json()["trip"]["segments"][0]["convoy_id"]
    assert cid2 is not None

    r_j2 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v2.id,
            "start_odometer": 12200,
            "trip_type": "WORK",
            "destination": "Ospedale",
            "convoy_id": cid2,
        },
        headers=headers_for("vol_b@example.com"),
    )
    assert r_j2.status_code == 201, r_j2.text
    assert r_j2.json()["trip"]["segments"][0]["convoy_id"] == cid2

    t_j1_id = r_j1.json()["trip"]["id"]
    t_j2_id = r_j2.json()["trip"]["id"]
    assert client.post(
        f"/api/trips/{t_j1_id}/end",
        json={"end_odometer": 50230},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 200
    assert client.post(
        f"/api/trips/{t_j2_id}/end",
        json={"end_odometer": 12230},
        headers=headers_for("vol_b@example.com"),
    ).status_code == 200

    # 3. Viaggi retroattivi WORK collegati a posteriori tramite /api/convoys/link
    now = now_rome()
    r_ret1 = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_a.id,
            "started_at": (now - timedelta(hours=3)).isoformat(),
            "ended_at": (now - timedelta(hours=2)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Deposito",
                    "start_odometer": 50230,
                    "end_odometer": 50250,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_ret1.status_code == 201, r_ret1.text

    r_ret2 = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v2.id,
            "driver_id": vol_c.id,
            "started_at": (now - timedelta(hours=3)).isoformat(),
            "ended_at": (now - timedelta(hours=2)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Deposito",
                    "start_odometer": 12230,
                    "end_odometer": 12250,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_ret2.status_code == 201, r_ret2.text

    seg_ret1_id = r_ret1.json()["trip"]["segments"][0]["id"]
    seg_ret2_id = r_ret2.json()["trip"]["segments"][0]["id"]
    r_link = client.post(
        "/api/convoys/link",
        json={"segment_ids": [seg_ret1_id, seg_ret2_id], "name": "Deposito Lavoro"},
        headers=headers_for("admin@example.com"),
    )
    assert r_link.status_code == 200, r_link.text
    assert r_link.json()["convoy"]["trip_type"] == "WORK"
    assert r_link.json()["convoy"]["vehicles_count"] == 2


def test_vehicle_replacement_carryover_history_and_archived_retro_entries(
    client: TestClient, seeded_data
):
    """
    Verifica:
    1) Carry-over storico di viaggi, rifornimenti, cicli, budget e report lungo la catena `replaces_vehicle_id`.
    2) Numerazione continua `#1..#N` sulla catena (`#1..#3` vecchia -> `#4` nuova, aggiornata a `#5` se si aggiunge un viaggio mancante sulla vecchia).
    3) Possibilità di inserire viaggi a posteriori e rifornimenti sull'auto archiviata mantenendo bloccato `/api/trips/start`,
       e ricalcolo automatico di odometro uscente e rollover sull'auto sostitutiva.
    """
    today = now_rome().date()
    start_date = (today - timedelta(days=5)).isoformat()
    vol_a = seeded_data["vol_a"]
    now = now_rome()

    # Crea gruppo/budget e veicolo iniziale A assegnato al gruppo
    r_car_a = client.post(
        "/api/vehicles",
        json={
            "name": "Auto Storica A",
            "make": "Suzuki",
            "model": "Swift",
            "plate": "OLD001AA",
            "current_odometer": 1000,
            "rental_start_date": start_date,
            "rental_daily_km_limit": 100,
            "rental_start_odometer": 1000,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_car_a.status_code == 201, r_car_a.text
    car_a_id = r_car_a.json()["id"]

    r_bg = client.post(
        "/api/budgets",
        json={
            "name": "Gruppo CarryOver",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "0.00",
            "vehicle_id": car_a_id,
            "vehicle_ids": [car_a_id],
            "member_ids": [vol_a.id],
            "auto_track_work_costs": True,
            "auto_track_members_personal": True,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_bg.status_code == 201, r_bg.text
    budget_id = r_bg.json()["id"]

    # Pieno iniziale su Auto A a 1000 km
    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": car_a_id,
            "odometer": 1000,
            "amount_eur": "30.00",
            "liters": "18.000",
            "refuel_type": "FULL",
            "budget_id": budget_id,
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # 3 viaggi su Auto A (1000->1050, 1050->1100, 1100->1150)
    for idx, (s_odo, e_odo) in enumerate([(1000, 1050), (1050, 1100), (1100, 1150)], start=1):
        r_t = client.post(
            "/api/trips/retroactive",
            json={
                "vehicle_id": car_a_id,
                "driver_id": vol_a.id,
                "started_at": (now - timedelta(days=4 - idx, hours=2)).isoformat(),
                "ended_at": (now - timedelta(days=4 - idx, hours=1)).isoformat(),
                "segments": [
                    {
                        "trip_type": "WORK",
                        "origin": "Sede",
                        "destination": f"Tappa A{idx}",
                        "start_odometer": s_odo,
                        "end_odometer": e_odo,
                        "passenger_ids": [],
                        "budget_id": budget_id,
                    }
                ],
            },
            headers=headers_for("admin@example.com"),
        )
        assert r_t.status_code == 201, r_t.text

    # Pieno di chiusura ciclo su Auto A a 1150 km
    assert client.post(
        "/api/refuels",
        json={
            "vehicle_id": car_a_id,
            "odometer": 1150,
            "amount_eur": "15.00",
            "liters": "9.000",
            "refuel_type": "FULL",
            "budget_id": budget_id,
        },
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Sostituisci Auto A con Auto B (start_odometer=20, archiviamo Auto A)
    r_rep = client.post(
        f"/api/vehicles/{car_a_id}/replace",
        json={
            "swap_date": today.isoformat(),
            "old_final_odometer": 1150,
            "archive_old_vehicle": True,
            "mode": "create",
            "new_name": "Auto Nuova B",
            "new_make": "VW",
            "new_model": "Polo",
            "new_plate": "NEW002BB",
            "new_start_odometer": 20,
            "new_daily_km_limit": 100,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_rep.status_code == 200, r_rep.text
    car_b = r_rep.json()["new_vehicle"]
    car_b_id = car_b["id"]
    assert r_rep.json()["rollover_km"] == 450

    # Registra 1 viaggio su Auto B (20 -> 60 km)
    r_tb = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": car_b_id,
            "driver_id": vol_a.id,
            "started_at": (now - timedelta(minutes=45)).isoformat(),
            "ended_at": (now - timedelta(minutes=15)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Cliente B1",
                    "start_odometer": 20,
                    "end_odometer": 60,
                    "passenger_ids": [],
                    "budget_id": budget_id,
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_tb.status_code == 201, r_tb.text
    assert r_tb.json()["trip"]["trip_number"] == 4

    # 1) GET /api/trips?vehicle_id=B ha tutti e 4 i viaggi (B in cima #4, poi A #3,#2,#1)
    r_chain_trips = client.get(f"/api/trips?vehicle_id={car_b_id}", headers=headers_for("admin@example.com"))
    assert r_chain_trips.status_code == 200
    trips_chain = r_chain_trips.json()
    assert [t["vehicle_id"] for t in trips_chain] == [car_b_id, car_a_id, car_a_id, car_a_id]
    assert [t["trip_number"] for t in trips_chain] == [4, 3, 2, 1]
    assert trips_chain[0]["vehicle_is_active"] is True
    assert trips_chain[0]["replaces_vehicle_id"] == car_a_id
    assert trips_chain[1]["vehicle_is_active"] is False

    # Con include_chain=false mostra solo Auto B
    r_only_b = client.get(
        f"/api/trips?vehicle_id={car_b_id}&include_chain=false",
        headers=headers_for("admin@example.com"),
    )
    assert r_only_b.status_code == 200
    assert [t["vehicle_id"] for t in r_only_b.json()] == [car_b_id]

    # Budget query include tutta la catena
    r_bg_trips = client.get(f"/api/trips?budget_id={budget_id}", headers=headers_for("admin@example.com"))
    assert r_bg_trips.status_code == 200
    assert len(r_bg_trips.json()) == 4

    # Carry-over anche su Rifornimenti, Cicli e Report (preview + CSV)
    r_chain_ref = client.get(f"/api/refuels?vehicle_id={car_b_id}", headers=headers_for("admin@example.com"))
    assert r_chain_ref.status_code == 200 and len(r_chain_ref.json()) == 2
    assert client.get(
        f"/api/refuels?vehicle_id={car_b_id}&include_chain=false",
        headers=headers_for("admin@example.com"),
    ).json() == []

    r_chain_cyc = client.get(f"/api/refuels/cycles?vehicle_id={car_b_id}", headers=headers_for("admin@example.com"))
    assert r_chain_cyc.status_code == 200 and len(r_chain_cyc.json()) >= 1

    r_rep_prev = client.get(f"/api/reports/trips?vehicle_id={car_b_id}", headers=headers_for("admin@example.com"))
    assert r_rep_prev.status_code == 200
    assert r_rep_prev.json()["count"] == 4
    assert [r["destinazione"] for r in r_rep_prev.json()["rows"]] == [
        "Cliente B1",
        "Tappa A3",
        "Tappa A2",
        "Tappa A1",
    ]
    r_rep_csv = client.get(f"/api/reports/trips/csv?vehicle_id={car_b_id}", headers=headers_for("admin@example.com"))
    assert r_rep_csv.status_code == 200
    assert "Auto Storica A" in r_rep_csv.text and "Auto Nuova B" in r_rep_csv.text

    # 2) Avvio live su Auto A archiviata resta bloccato (404)
    r_live_arch = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": car_a_id,
            "start_odometer": 1150,
            "trip_type": "WORK",
            "destination": "Bloccato",
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_live_arch.status_code == 404

    # 3) Viaggio a posteriori e rifornimento su Auto A archiviata riescono e aggiornano numerazione + rollover di B
    r_arch_retro = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": car_a_id,
            "driver_id": vol_a.id,
            "started_at": (now - timedelta(hours=4)).isoformat(),
            "ended_at": (now - timedelta(hours=3)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Recupero A4",
                    "start_odometer": 1150,
                    "end_odometer": 1200,
                    "passenger_ids": [],
                    "budget_id": budget_id,
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_arch_retro.status_code == 201, r_arch_retro.text

    r_arch_ref = client.post(
        "/api/refuels",
        json={
            "vehicle_id": car_a_id,
            "odometer": 1200,
            "amount_eur": "10.00",
            "liters": "6.000",
            "refuel_type": "FULL",
            "budget_id": budget_id,
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_arch_ref.status_code == 201, r_arch_ref.text

    # Verifica Auto A resta archiviata, numerazione catena aggiornata (#5 su B, #4..#1 su A) e rollover sceso a +400 km
    v_a_after = client.get(f"/api/vehicles/{car_a_id}", headers=headers_for("admin@example.com")).json()
    assert v_a_after["is_active"] is False
    assert v_a_after["current_odometer"] == 1200

    # Aggiorna il gruppo selezionando solo il veicolo attivo B: Auto A archiviata NON deve perdere budget_id
    r_upd_bg = client.patch(
        f"/api/budgets/{budget_id}",
        json={"vehicle_ids": [car_b_id]},
        headers=headers_for("admin@example.com"),
    )
    assert r_upd_bg.status_code == 200, r_upd_bg.text
    v_a_after_bg = client.get(f"/api/vehicles/{car_a_id}", headers=headers_for("admin@example.com")).json()
    assert v_a_after_bg["budget_id"] == budget_id

    v_b_after = client.get(f"/api/vehicles/{car_b_id}", headers=headers_for("admin@example.com")).json()
    assert v_b_after["rental_km"]["rollover_km"] == 400

    trips_after = client.get(f"/api/trips?vehicle_id={car_b_id}", headers=headers_for("admin@example.com")).json()
    assert [t["trip_number"] for t in trips_after] == [5, 4, 3, 2, 1]

    # Diagnostica DB non segnala trip_number fuori ordine sulla catena
    diag = client.get("/api/admin/db-diagnostics", headers=headers_for("admin@example.com")).json()
    assert diag["issues"]["out_of_order_trip_numbers"] == 0

