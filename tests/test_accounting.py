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
