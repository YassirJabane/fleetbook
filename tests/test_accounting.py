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

    # Lavorativo: 15.00 € registrato su work_consumed, nessun addebito personale extra a vol_a
    assert Decimal(str(group["total_work_consumed"])) == Decimal("15.00")
    assert Decimal(str(by_id[vol_a.id]["work_consumed"])) == Decimal("15.00")
    assert Decimal(str(by_id[vol_a.id]["net_balance"])) == Decimal("-5.00")

    # Volontario A pareggia i suoi 5.00 € verso Volontario B
    r_set = client.post(
        "/api/accounting/settlements",
        json={"from_user_id": vol_a.id, "to_user_id": vol_b.id, "amount_eur": "5.00", "payment_method": "Contanti"},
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
    # 80 (anticipi) - 5 (personale) - 5 (ricevuto da A) - 15 (rimborso) = 55.00
    assert Decimal(str(bal_b["net_balance"])) == Decimal("55.00")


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
