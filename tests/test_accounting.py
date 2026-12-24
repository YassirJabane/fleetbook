from decimal import Decimal

from fastapi.testclient import TestClient

from app.utils.money import split_amount_equally
from tests.conftest import headers_for


def test_deterministic_cent_rounding():
    shares = split_amount_equally(Decimal("10.00"), [30, 10, 20])
    assert shares == {10: Decimal("3.34"), 20: Decimal("3.33"), 30: Decimal("3.33")}
    assert sum(shares.values()) == Decimal("10.00")


def test_personal_vs_work_accounting_and_settlements(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    # Pieno iniziale a 50.000 km (pagato da vol_b: 50 €)
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "50.00", "liters": "30.000", "refuel_type": "FULL"},
        headers=headers_for("vol_b@example.com"),
    )

    # Viaggio personale 100 km con 3 occupanti (A, B, C)
    t1 = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50000,
            "trip_type": "PERSONAL",
            "destination": "Uscita gruppo",
            "passenger_ids": [vol_b.id, vol_c.id],
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))

    # Viaggio lavorativo 100 km (solo A)
    t2 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50100, "trip_type": "WORK", "destination": "Ente"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t2}/end", json={"end_odometer": 50200}, headers=headers_for("vol_a@example.com"))

    # Pieno finale a 50.200 km per 30.00 € (pagato da vol_b) => 30 / 200 = 0.15 €/km
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("vol_b@example.com"),
    )

    group = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in group["users"]}

    # Personale: 15 € / 3 = 5.00 € ciascuno
    assert Decimal(str(by_id[vol_a.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(by_id[vol_b.id]["personal_consumed"])) == Decimal("5.00")
    assert Decimal(str(by_id[vol_c.id]["personal_consumed"])) == Decimal("5.00")

    # Lavorativo (modalità predefinita: a carico temporaneo dei volontari presenti sul viaggio lavoro):
    # 15.00 € su work_consumed, addebitato a vol_a insieme ai 5.00 € di svago -> net_balance = -20.00 €
    assert group["work_costs_charged_to_users"] is True
    assert Decimal(str(group["total_work_consumed"])) == Decimal("15.00")
    assert Decimal(str(by_id[vol_a.id]["work_consumed"])) == Decimal("15.00")
    assert Decimal(str(by_id[vol_a.id]["work_charged_to_user"])) == Decimal("15.00")
    assert Decimal(str(by_id[vol_a.id]["net_balance"])) == Decimal("-20.00")

    # Pareggiamento consigliato per vol_a verso vol_b: totale 20.00 € (5.00 € svago + 15.00 € lavoro/ente)
    sug_a = next(s for s in group["suggested_settlements"] if s["from_user_id"] == vol_a.id)
    assert sug_a["to_user_id"] == vol_b.id
    assert Decimal(sug_a["amount_eur"]) == Decimal("20.00")
    assert Decimal(sug_a["personal_amount_eur"]) == Decimal("5.00")
    assert Decimal(sug_a["work_amount_eur"]) == Decimal("15.00")
    assert sug_a["includes_work_costs"] is True

    # Contatore ente per pieno: i 15.00 € di lavoro del ciclo spettano a vol_b (pagatore del pieno finale)
    ent = group["entity_summary"]
    assert Decimal(ent["total_work_consumed_eur"]) == Decimal("15.00")
    assert Decimal(ent["pending_entity_reimbursement_eur"]) == Decimal("15.00")
    assert len(ent["by_payer"]) == 1
    assert ent["by_payer"][0]["user_id"] == vol_b.id
    assert Decimal(ent["by_payer"][0]["entity_owed_eur"]) == Decimal("15.00")

    # Volontario A pareggia i suoi 20.00 € verso Volontario B (5 € svago + 15 € lavoro/ente)
    r_set = client.post(
        "/api/accounting/settlements",
        json={"from_user_id": vol_a.id, "to_user_id": vol_b.id, "amount_eur": "20.00", "payment_method": "Contanti"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_set.status_code == 201

    bal_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(bal_a["net_balance"])) == Decimal("0.00")

    # Rimborso ente a Volontario B (es. 15 € per consumo lavorativo)
    r_reimb = client.post(
        "/api/accounting/reimbursements",
        json={"user_id": vol_b.id, "amount_eur": "15.00", "description": "Rimborso missione ente"},
        headers=headers_for("admin@example.com"),
    )
    assert r_reimb.status_code == 201
    bal_b = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    # 80 (anticipi) - 5 (personale) - 20 (ricevuto da A) - 15 (rimborso) = 40.00
    assert Decimal(str(bal_b["net_balance"])) == Decimal("40.00")


def test_group_summary_usage_pct_suggested_settlements_and_zar_inputs(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Pieno iniziale a 50.000 km + viaggio personale 100 km con vol_a e vol_b + pieno finale in ZAR (R 600 @ 20 = 30 EUR)
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("vol_b@example.com"),
    )
    t1 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Mare", "passenger_ids": [vol_b.id]},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))

    client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "odometer": 50100,
            "amount": "600.00",
            "currency": "ZAR",
            "exchange_rate_zar_per_eur": "20.00",
            "liters": "15.000",
            "refuel_type": "FULL",
        },
        headers=headers_for("vol_b@example.com"),
    )

    gs = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in gs["users"]}
    assert by_id[vol_a.id]["personal_usage_pct"] == 50.0
    assert by_id[vol_b.id]["personal_usage_pct"] == 50.0
    assert len(gs["suggested_settlements"]) == 1
    sug = gs["suggested_settlements"][0]
    assert sug["from_user_id"] == vol_a.id
    assert sug["to_user_id"] == vol_b.id
    assert Decimal(sug["amount_eur"]) == Decimal("15.00")

    # Registra pareggiamento in ZAR (R 300 @ 20 = 15.00 EUR)
    r_set = client.post(
        "/api/accounting/settlements",
        json={
            "from_user_id": vol_a.id,
            "to_user_id": vol_b.id,
            "amount": "300.00",
            "currency": "ZAR",
            "exchange_rate_zar_per_eur": "20.00",
            "payment_method": "Contanti ZAR",
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_set.status_code == 201
    assert Decimal(r_set.json()["amount_eur"]) == Decimal("15.00")

    bal_a = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(bal_a["net_balance"])) == Decimal("0.00")

    # Transazione budget in ZAR
    b_id = client.post(
        "/api/budgets",
        json={"name": "Budget ZAR", "category": "GENERAL", "allocated_amount": "1000.00", "currency": "ZAR", "exchange_rate_zar_per_eur": "20.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]
    r_tx = client.post(
        f"/api/budgets/{b_id}/transactions",
        json={"tx_type": "EXPENSE", "amount": "200.00", "currency": "ZAR", "exchange_rate_zar_per_eur": "20.00", "description": "Lavaggio"},
        headers=headers_for("admin@example.com"),
    )
    assert r_tx.status_code == 201
    assert Decimal(r_tx.json()["effective_budget_eur"]) == Decimal("50.00")
    assert Decimal(r_tx.json()["spent_eur"]) == Decimal("10.00")
    assert Decimal(r_tx.json()["remaining_eur"]) == Decimal("40.00")


def test_cancel_settlement_reverses_entries_and_restores_balances(client: TestClient, seeded_data):
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    r_set = client.post(
        "/api/accounting/settlements",
        json={"from_user_id": vol_a.id, "to_user_id": vol_b.id, "amount_eur": "25.00", "payment_method": "Contanti"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_set.status_code == 201
    sett_id = r_set.json()["id"]

    bal_a_mid = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    bal_b_mid = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(bal_a_mid["net_balance"])) == Decimal("25.00")
    assert Decimal(str(bal_b_mid["net_balance"])) == Decimal("-25.00")

    # Volontario non coinvolto -> 403
    assert client.post(
        f"/api/accounting/settlements/{sett_id}/cancel",
        json={"reason": "Non autorizzato"},
        headers=headers_for("vol_c@example.com"),
    ).status_code == 403

    # vol_a annulla il pareggiamento -> saldi ripristinati a 0.00
    r_can = client.post(
        f"/api/accounting/settlements/{sett_id}/cancel",
        json={"reason": "Importo inserito per errore"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_can.status_code == 200
    assert r_can.json()["is_cancelled"] is True

    # Secondo tentativo -> 409
    assert client.post(
        f"/api/accounting/settlements/{sett_id}/cancel",
        json={"reason": "Doppio annullamento"},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 409

    bal_a_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    bal_b_after = client.get("/api/accounting/my-summary", headers=headers_for("vol_b@example.com")).json()
    assert Decimal(str(bal_a_after["net_balance"])) == Decimal("0.00")
    assert Decimal(str(bal_b_after["net_balance"])) == Decimal("0.00")

    setts = client.get("/api/accounting/settlements", headers=headers_for("admin@example.com")).json()
    row = next(s for s in setts if s["id"] == sett_id)
    assert row["is_cancelled"] is True
    assert row["cancel_reason"] == "Importo inserito per errore"


def test_user_example_split_8_svago_2_ente_and_entity_counter(client: TestClient, seeded_data):
    """
    Scenario esatto richiesto:
    - Pieno iniziale a 50.000 km + pieno finale a 50.100 km da 10.00 € pagato da admin ("me")
    - Viaggio Svago di Luca (vol_a) da 80 km -> 8.00 €
    - Viaggio Lavoro di Luca (vol_a) da 20 km -> 2.00 €
    -> Totale da dare ad admin: 10.00 € con split 8.00 € svago e 2.00 € lavoro/ente.
    """
    v1 = seeded_data["v1"]
    admin = seeded_data["admin"]
    luca = seeded_data["vol_a"]

    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_svago = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Cena"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_svago}/end", json={"end_odometer": 50080}, headers=headers_for("vol_a@example.com"))

    t_lavoro = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50080, "trip_type": "WORK", "destination": "Ente"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_lavoro}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))

    r_full = client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "10.00", "liters": "6.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    assert r_full.status_code == 201
    refuel_id = r_full.json()["refuel"]["id"]

    gs = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in gs["users"]}
    assert Decimal(str(by_id[luca.id]["personal_consumed"])) == Decimal("8.00")
    assert Decimal(str(by_id[luca.id]["work_charged_to_user"])) == Decimal("2.00")
    assert Decimal(str(by_id[luca.id]["net_balance"])) == Decimal("-10.00")

    assert len(gs["suggested_settlements"]) == 1
    sug = gs["suggested_settlements"][0]
    assert sug["from_user_id"] == luca.id
    assert sug["to_user_id"] == admin.id
    assert Decimal(sug["amount_eur"]) == Decimal("10.00")
    assert Decimal(sug["personal_amount_eur"]) == Decimal("8.00")
    assert Decimal(sug["work_amount_eur"]) == Decimal("2.00")
    assert sug["includes_work_costs"] is True

    ent = gs["entity_summary"]
    assert Decimal(ent["total_work_consumed_eur"]) == Decimal("2.00")
    assert Decimal(ent["pending_entity_reimbursement_eur"]) == Decimal("2.00")
    ref_row = next(r for r in ent["by_refuel"] if r["refuel_id"] == refuel_id)
    assert ref_row["payer_id"] == admin.id
    assert Decimal(ref_row["entity_owed_eur"]) == Decimal("2.00")
    burden_luca = next(b for b in ent["by_volunteer_burden"] if b["user_id"] == luca.id)
    assert Decimal(burden_luca["work_charged_eur"]) == Decimal("2.00")

    # Anche la lista rifornimenti espone il credito ente del singolo pieno
    refuels = client.get(f"/api/refuels?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    api_ref = next(r for r in refuels if r["id"] == refuel_id)
    assert Decimal(api_ref["entity_work_credit_eur"]) == Decimal("2.00")


def test_multi_refuel_cycle_proportional_entity_credits(client: TestClient, seeded_data):
    """Parziale pagato da vol_a + pieno finale pagato da vol_b nello stesso ciclo: quota ente ripartita al centesimo."""
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Pieno iniziale
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    # Viaggio lavoro 60 km + svago 40 km => 60% lavoro
    t1 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "WORK", "destination": "Sede"},
        headers=headers_for("vol_c@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50060}, headers=headers_for("vol_c@example.com"))

    t2 = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50060, "trip_type": "PERSONAL", "destination": "Casa"},
        headers=headers_for("vol_c@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t2}/end", json={"end_odometer": 50100}, headers=headers_for("vol_c@example.com"))

    # Parziale 10.00 € pagato da vol_a + pieno 20.00 € pagato da vol_b => ciclo 30.00 € (lavoro 18.00 €)
    r_part = client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50050, "amount_eur": "10.00", "liters": "6.000", "refuel_type": "PARTIAL"},
        headers=headers_for("vol_a@example.com"),
    ).json()["refuel"]["id"]
    r_full = client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("vol_b@example.com"),
    ).json()["refuel"]["id"]

    cycles = client.get(f"/api/refuels/cycles?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    cons = next(c for c in cycles if c["status"] == "CONSOLIDATED")
    wpc = {item["refuel_id"]: Decimal(item["entity_owed_eur"]) for item in cons["breakdown"]["work_payer_credits"]}
    assert wpc[r_part] == Decimal("6.00")
    assert wpc[r_full] == Decimal("12.00")
    assert sum(wpc.values()) == Decimal("18.00")

    gs = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    payers = {p["user_id"]: Decimal(p["entity_owed_eur"]) for p in gs["entity_summary"]["by_payer"]}
    assert payers[vol_a.id] == Decimal("6.00")
    assert payers[vol_b.id] == Decimal("12.00")


def test_work_convoy_splits_work_costs_equally_and_keeps_personal_zero(client: TestClient, seeded_data):
    """Convoglio WORK multi-auto con 3 occupanti: costo lavoro diviso equamente tra i 3, personal_consumed = 0."""
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]

    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    r_start = client.post(
        "/api/convoys/start",
        json={
            "name": "Missione Convoglio",
            "trip_type": "WORK",
            "origin": "Sede",
            "destination": "Ente",
            "cars": [
                {"vehicle_id": v1.id, "driver_id": vol_a.id, "start_odometer": 50000, "passenger_ids": [vol_b.id]},
                {"vehicle_id": v2.id, "driver_id": vol_c.id, "start_odometer": 12000, "passenger_ids": []},
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_start.status_code == 201
    t1 = next(t["id"] for t in r_start.json()["trips"] if t["vehicle_id"] == v1.id)
    t2 = next(t["id"] for t in r_start.json()["trips"] if t["vehicle_id"] == v2.id)

    client.post(f"/api/trips/{t1}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(f"/api/trips/{t2}/end", json={"end_odometer": 12100}, headers=headers_for("vol_c@example.com"))

    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "15.00", "liters": "10.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    client.post(
        "/api/refuels",
        json={"vehicle_id": v2.id, "odometer": 12100, "amount_eur": "15.00", "liters": "10.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    gs = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    by_id = {u["user_id"]: u for u in gs["users"]}
    for uid in (vol_a.id, vol_b.id, vol_c.id):
        assert Decimal(str(by_id[uid]["personal_consumed"])) == Decimal("0.00")
        assert Decimal(str(by_id[uid]["work_charged_to_user"])) == Decimal("10.00")
        assert Decimal(str(by_id[uid]["net_balance"])) == Decimal("-10.00")


def test_toggle_work_costs_charged_to_users_setting(client: TestClient, seeded_data):
    """Passare work_costs_charged_to_users da true -> false -> true storna e riapplica senza duplicati."""
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]

    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_w = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "WORK", "destination": "Ente"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_w}/end", json={"end_odometer": 50050}, headers=headers_for("vol_a@example.com"))
    t_p = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50050, "trip_type": "PERSONAL", "destination": "Casa"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_p}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "20.00", "liters": "12.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    # Default true: -10 svago - 10 lavoro = -20
    s_on = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert Decimal(str(s_on["net_balance"])) == Decimal("-20.00")

    # Imposta false: storna i 10 € lavoro -> saldo solo svago (-10)
    r_off = client.put(
        "/api/admin/settings",
        json={"settings": {"work_costs_charged_to_users": False}},
        headers=headers_for("admin@example.com"),
    )
    assert r_off.status_code == 200
    assert r_off.json()["recalculated_vehicles"] >= 1
    s_off = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert s_off["work_costs_charged_to_users"] is False
    assert Decimal(str(s_off["work_charged_to_user"])) == Decimal("0.00")
    assert Decimal(str(s_off["net_balance"])) == Decimal("-10.00")

    gs_off = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    assert Decimal(str(gs_off["total_work_consumed"])) == Decimal("10.00")

    # Riattiva true: riapplica esattamente i 10 € lavoro senza duplicati -> -20
    r_on2 = client.put(
        "/api/admin/settings",
        json={"settings": {"work_costs_charged_to_users": True}},
        headers=headers_for("admin@example.com"),
    )
    assert r_on2.status_code == 200
    s_on2 = client.get("/api/accounting/my-summary", headers=headers_for("vol_a@example.com")).json()
    assert s_on2["work_costs_charged_to_users"] is True
    assert Decimal(str(s_on2["work_charged_to_user"])) == Decimal("10.00")
    assert Decimal(str(s_on2["net_balance"])) == Decimal("-20.00")
