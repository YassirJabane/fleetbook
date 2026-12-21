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

    # Sovrapposizione intervallo km bloccata anche se creata per altro utente -> 409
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

    # Volontario può inserire viaggio a posteriori impostando un altro guidatore (50.160 -> 50.190)
    r_vol_other_drv = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_b.id,
            "started_at": (t0 + timedelta(hours=6)).isoformat(),
            "ended_at": (t0 + timedelta(hours=7)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Ente",
                    "destination": "Sede",
                    "start_odometer": 50160,
                    "end_odometer": 50190,
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_vol_other_drv.status_code == 201
    assert r_vol_other_drv.json()["trip"]["driver_id"] == vol_b.id


def test_edit_and_delete_trip_recalculates_accounting_and_odometer(
    client, db_session, seeded_data
):
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from tests.conftest import headers_for

    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    base_dt = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)

    # 1. Primo pieno FULL su v1 a 50000 km
    r1 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50000,
            "amount_eur": "40.00",
            "liters": "20.000",
            "refuel_type": "FULL",
            "refuel_date": base_dt.isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r1.status_code == 201

    # 2. Viaggio retroattivo di vol_a (50000 -> 50100, PERSONAL)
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
                    "destination": "Roma",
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

    # Controllo permessi: vol_b non può né modificare né eliminare il viaggio di vol_a
    assert (
        client.patch(
            f"/api/trips/{trip_id}",
            json={"notes": "Tentativo non autorizzato"},
            headers=headers_for("vol_b@example.com"),
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/trips/{trip_id}",
            headers=headers_for("vol_b@example.com"),
        ).status_code
        == 403
    )

    # 3. vol_a aggiorna tratta (50000 -> 50140) e aggiunge passeggero vol_b
    r_upd = client.patch(
        f"/api/trips/{trip_id}",
        json={
            "notes": "Modificato da vol_a",
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Roma Est",
                    "start_odometer": 50000,
                    "end_odometer": 50140,
                    "passenger_ids": [vol_b.id],
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["trip"]["end_odometer"] == 50140
    assert r_upd.json()["trip"]["total_km"] == 140
    assert r_upd.json()["trip"]["notes"] == "Modificato da vol_a"

    v1_info = next(v for v in client.get("/api/vehicles", headers=headers_for("admin@example.com")).json() if v["id"] == v1.id)
    assert v1_info["current_odometer"] == 50140

    # 4. Secondo pieno FULL a 50200 km -> consolida il ciclo e addebita la quota personale a vol_a e vol_b
    r2 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50200,
            "amount_eur": "40.00",
            "liters": "20.000",
            "refuel_type": "FULL",
            "refuel_date": (base_dt + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r2.status_code == 201

    sum_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    sum_b = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_a["personal_consumed"])) > Decimal("0.00")
    assert Decimal(str(sum_b["personal_consumed"])) > Decimal("0.00")

    # 5. Admin converte la tratta in WORK -> azzera addebiti personali e sposta su lavoro
    r_work = client.patch(
        f"/api/trips/{trip_id}",
        json={
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Roma Est",
                    "start_odometer": 50000,
                    "end_odometer": 50140,
                    "passenger_ids": [],
                }
            ]
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_work.status_code == 200
    sum_a_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    sum_b_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_a_after["personal_consumed"])) == Decimal("0.00")
    assert Decimal(str(sum_b_after["personal_consumed"])) == Decimal("0.00")
    assert Decimal(str(sum_a_after["work_consumed"])) > Decimal("0.00")

    # 6. Eliminazione viaggio consolidato (verifica nessuna violazione FK e storno ledger)
    r_del = client.delete(f"/api/trips/{trip_id}", headers=headers_for("admin@example.com"))
    assert r_del.status_code == 200
    assert r_del.json() == {"id": trip_id, "deleted": True}

    trips_list = client.get("/api/trips", headers=headers_for("admin@example.com")).json()
    assert all(t["id"] != trip_id for t in trips_list)
    sum_a_del = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(sum_a_del["work_consumed"])) == Decimal("0.00")

    # 7. Verifica ricalcolo contachilometri su v2 dopo creazione ed eliminazione viaggio
    r_v2_trip = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v2.id,
            "started_at": (base_dt + timedelta(hours=5)).isoformat(),
            "ended_at": (base_dt + timedelta(hours=6)).isoformat(),
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Base",
                    "destination": "Porto",
                    "start_odometer": 12000,
                    "end_odometer": 12055,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_v2_trip.status_code in (200, 201)
    v2_trip_id = r_v2_trip.json()["trip"]["id"]
    v2_after_add = next(v for v in client.get("/api/vehicles", headers=headers_for("admin@example.com")).json() if v["id"] == v2.id)
    assert v2_after_add["current_odometer"] == 12055

    assert client.delete(f"/api/trips/{v2_trip_id}", headers=headers_for("vol_a@example.com")).status_code == 200
    v2_after_del = next(v for v in client.get("/api/vehicles", headers=headers_for("admin@example.com")).json() if v["id"] == v2.id)
    assert v2_after_del["current_odometer"] == 12000

    audits = client.get("/api/admin/audit-logs", headers=headers_for("admin@example.com")).json()
    assert any(a["action"] == "TRIP_UPDATED" and a["entity_id"] == trip_id for a in audits)
    assert any(a["action"] == "TRIP_DELETED" and a["entity_id"] == trip_id for a in audits)


def test_anyone_can_pick_and_change_trip_driver(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    # Pieno iniziale a 50.000 km
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # 1. vol_a avvia un viaggio scegliendo esplicitamente vol_b come guidatore
    r_start = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_b.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Centro",
            "passenger_ids": [],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201
    trip = r_start.json()["trip"]
    trip_id = trip["id"]
    assert trip["driver_id"] == vol_b.id
    assert trip["segments"][0]["driver_id"] == vol_b.id

    # 2. vol_c (altro volontario) cambia il guidatore del viaggio attivo in vol_c
    r_drv_active = client.patch(
        f"/api/trips/{trip_id}/driver",
        json={"driver_id": vol_c.id},
        headers=headers_for("vol_c@example.com"),
    )
    assert r_drv_active.status_code == 200
    assert r_drv_active.json()["trip"]["driver_id"] == vol_c.id
    assert r_drv_active.json()["trip"]["segments"][0]["driver_id"] == vol_c.id

    # 3. vol_a chiude il viaggio (anche se il guidatore è vol_c)
    r_end = client.post(
        f"/api/trips/{trip_id}/end",
        json={"end_odometer": 50100},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_end.status_code == 200
    assert r_end.json()["trip"]["status"] == "COMPLETED"

    # Consolida ciclo Full-to-Full: 50.000 -> 50.200 (40.00 EUR / 200 km = 0.20 EUR/km -> 20.00 EUR per 100 km)
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    sum_c_before = client.get("/api/accounting/my-summary", headers=headers_for("vol_c@example.com")).json()
    assert Decimal(str(sum_c_before["personal_consumed"])) == Decimal("20.00")

    # 4. vol_b sposta il guidatore del viaggio concluso su se stesso via PATCH /api/trips/{id} -> ricalcola ledger!
    r_drv_done = client.patch(
        f"/api/trips/{trip_id}",
        json={"driver_id": vol_b.id},
        headers=headers_for("vol_b@example.com"),
    )
    assert r_drv_done.status_code == 200
    assert r_drv_done.json()["trip"]["driver_id"] == vol_b.id

    sum_c_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_c@example.com")).json()
    sum_b_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_c_after["personal_consumed"])) == Decimal("0.00")
    assert Decimal(str(sum_b_after["personal_consumed"])) == Decimal("20.00")


def test_multi_driver_segments_during_active_trip_and_accounting(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Pieno iniziale a 50.000 km
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Avvio viaggio con vol_a (50.000 -> 50.060)
    r_start = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_a.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Tappa cambio guida",
            "passenger_ids": [vol_b.id],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201
    trip_id = r_start.json()["trip"]["id"]

    # Tappa con cambio guidatore a vol_b (50.060 -> 50.100, solo vol_b)
    r_stop = client.post(
        f"/api/trips/{trip_id}/stop",
        json={
            "current_odometer": 50060,
            "next_destination": "Rientro",
            "next_trip_type": "PERSONAL",
            "next_driver_id": vol_b.id,
            "next_passenger_ids": [vol_b.id],  # deve essere rimosso automaticamente dai passeggeri
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_stop.status_code == 200
    t_mid = r_stop.json()["trip"]
    assert t_mid["has_multiple_drivers"] is True
    assert t_mid["driver_ids"] == [vol_a.id, vol_b.id]
    assert t_mid["segments"][0]["driver_id"] == vol_a.id
    assert t_mid["segments"][1]["driver_id"] == vol_b.id
    assert t_mid["segments"][1]["passenger_ids"] == []

    # Verifica che active_trip sul veicolo rifletta il guidatore del segmento attivo (vol_b)
    veh = client.get(f"/api/vehicles/{v1.id}", headers=headers_for("vol_a@example.com")).json()
    assert veh["active_trip"]["driver_id"] == vol_b.id

    # Chiusura a 50.100
    assert client.post(
        f"/api/trips/{trip_id}/end",
        json={"end_odometer": 50100},
        headers=headers_for("vol_b@example.com"),
    ).status_code == 200

    # Filtro per guidatore del secondo segmento (vol_b)
    trips_b = client.get(f"/api/trips?driver_id={vol_b.id}", headers=headers_for("admin@example.com")).json()
    assert any(t["id"] == trip_id for t in trips_b)

    # Pieno finale a 50.200 per 40.00 EUR => 0.20 EUR/km
    # Seg 1: 60 km * 0.20 = 12.00 / 2 (vol_a + vol_b) => A 6.00, B 6.00
    # Seg 2: 40 km * 0.20 = 8.00 / 1 (solo vol_b) => B 8.00
    # Totale: A = 6.00, B = 14.00
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    sum_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    sum_b = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_a["personal_consumed"])) == Decimal("6.00")
    assert Decimal(str(sum_b["personal_consumed"])) == Decimal("14.00")


def test_change_segment_driver_afterwards(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    r_retro = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_a.id,
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Punto A",
                    "start_odometer": 50000,
                    "end_odometer": 50050,
                    "passenger_ids": [],
                },
                {
                    "trip_type": "PERSONAL",
                    "origin": "Punto A",
                    "destination": "Punto B",
                    "start_odometer": 50050,
                    "end_odometer": 50100,
                    "passenger_ids": [vol_b.id],
                },
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_retro.status_code == 201
    trip = r_retro.json()["trip"]
    trip_id = trip["id"]
    seg1_id = trip["segments"][0]["id"]
    seg2_id = trip["segments"][1]["id"]

    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201

    # Cambio solo sul segmento #2 -> vol_b (che era passeggero): rimosso da passeggeri, trip.driver_id resta vol_a
    r_seg2 = client.patch(
        f"/api/trips/{trip_id}/segments/{seg2_id}/driver",
        json={"driver_id": vol_b.id},
        headers=headers_for("vol_c@example.com"),
    )
    assert r_seg2.status_code == 200
    t2 = r_seg2.json()["trip"]
    assert t2["driver_id"] == vol_a.id
    assert t2["has_multiple_drivers"] is True
    assert t2["segments"][0]["driver_id"] == vol_a.id
    assert t2["segments"][1]["driver_id"] == vol_b.id
    assert t2["segments"][1]["passenger_ids"] == []

    # Costo unitario: 40/200 = 0.20 EUR/km -> Seg1 (50 km, vol_a) = 10.00, Seg2 (50 km, vol_b) = 10.00
    sum_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    sum_b = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(sum_a["personal_consumed"])) == Decimal("10.00")
    assert Decimal(str(sum_b["personal_consumed"])) == Decimal("10.00")

    # Cambio sul segmento #1 -> vol_c: trip.driver_id si allinea a vol_c
    r_seg1 = client.patch(
        f"/api/trips/{trip_id}/segments/{seg1_id}/driver",
        json={"driver_id": vol_c.id},
        headers=headers_for("vol_b@example.com"),
    )
    assert r_seg1.status_code == 200
    t3 = r_seg1.json()["trip"]
    assert t3["driver_id"] == vol_c.id
    assert t3["driver_ids"] == [vol_c.id, vol_b.id]

    sum_a2 = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    sum_c2 = client.get("/api/accounting/my-summary", headers=headers_for("vol_c@example.com")).json()
    assert Decimal(str(sum_a2["personal_consumed"])) == Decimal("0.00")
    assert Decimal(str(sum_c2["personal_consumed"])) == Decimal("10.00")


def test_retroactive_and_edit_trip_with_different_segment_drivers(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    r_retro = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": vol_a.id,
            "segments": [
                {
                    "driver_id": vol_a.id,
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Cliente",
                    "start_odometer": 50000,
                    "end_odometer": 50040,
                    "passenger_ids": [],
                },
                {
                    "driver_id": vol_b.id,
                    "trip_type": "PERSONAL",
                    "origin": "Cliente",
                    "destination": "Casa",
                    "start_odometer": 50040,
                    "end_odometer": 50080,
                    "passenger_ids": [vol_b.id, vol_c.id],
                },
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_retro.status_code == 201
    trip = r_retro.json()["trip"]
    assert trip["has_multiple_drivers"] is True
    assert trip["driver_ids"] == [vol_a.id, vol_b.id]
    assert trip["segments"][1]["passenger_ids"] == [vol_c.id]

    # Modifica completa del viaggio scambiando i guidatori sui segmenti
    r_edit = client.patch(
        f"/api/trips/{trip['id']}",
        json={
            "driver_id": vol_c.id,
            "segments": [
                {
                    "driver_id": vol_c.id,
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Cliente",
                    "start_odometer": 50000,
                    "end_odometer": 50040,
                    "passenger_ids": [],
                },
                {
                    "driver_id": vol_a.id,
                    "trip_type": "PERSONAL",
                    "origin": "Cliente",
                    "destination": "Casa",
                    "start_odometer": 50040,
                    "end_odometer": 50080,
                    "passenger_ids": [vol_a.id, vol_b.id],
                },
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_edit.status_code == 200
    edited = r_edit.json()["trip"]
    assert edited["driver_id"] == vol_c.id
    assert edited["driver_ids"] == [vol_c.id, vol_a.id]
    assert edited["has_multiple_drivers"] is True
    assert edited["segments"][0]["driver_id"] == vol_c.id
    assert edited["segments"][1]["driver_id"] == vol_a.id
    assert edited["segments"][1]["passenger_ids"] == [vol_b.id]



