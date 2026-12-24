from decimal import Decimal

from fastapi.testclient import TestClient

from tests.conftest import headers_for


def test_csv_and_pdf_exports(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "45.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_id = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "WORK", "destination": "Comune"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 50040}, headers=headers_for("vol_a@example.com"))

    for kind in ("trips", "fuel", "accounting", "admin", "statement"):
        r_csv = client.get(f"/api/reports/{kind}/csv", headers=headers_for("admin@example.com"))
        assert r_csv.status_code == 200
        assert "text/csv" in r_csv.headers["content-type"]
        assert len(r_csv.content) > 20

        r_pdf = client.get(f"/api/reports/{kind}/pdf", headers=headers_for("admin@example.com"))
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"] == "application/pdf"
        assert r_pdf.content.startswith(b"%PDF-")

    # Volontario bloccato sul report amministrativo
    assert client.get("/api/reports/admin/pdf", headers=headers_for("vol_a@example.com")).status_code == 403


def test_statement_pdf_and_csv_for_user_and_budget(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    b_id = client.post(
        "/api/budgets",
        json={
            "name": "Fondo Gruppo 1",
            "group_name": "Gruppo 1",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "100.00",
            "auto_track_members_personal": True,
            "member_ids": [vol_a.id],
        },
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # Rifornimento pagato da vol_a (50 €) + viaggio 100 km (15 €) -> saldo vol_a = +35.00 €
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "50.00", "liters": "30.000", "refuel_type": "FULL"},
        headers=headers_for("vol_a@example.com"),
    )
    t_id = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Sede"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_id}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50200, "amount_eur": "30.00", "liters": "18.000", "refuel_type": "FULL"},
        headers=headers_for("vol_b@example.com"),
    )

    # Preview estratto conto utente vol_a
    r_prev_user = client.get(f"/api/reports/statement?user_id={vol_a.id}", headers=headers_for("vol_a@example.com"))
    assert r_prev_user.status_code == 200
    st_u = r_prev_user.json()["statement"]
    assert Decimal(st_u["closing_balance"]) == Decimal("35.00")

    # Download PDF estratto conto utente
    r_pdf_user = client.get(f"/api/reports/statement/pdf?user_id={vol_a.id}", headers=headers_for("vol_a@example.com"))
    assert r_pdf_user.status_code == 200
    assert r_pdf_user.content.startswith(b"%PDF-")

    # Volontario B non può scaricare l'estratto conto personale di vol_a -> 403
    assert client.get(
        f"/api/reports/statement/pdf?user_id={vol_a.id}",
        headers=headers_for("vol_b@example.com"),
    ).status_code == 403

    # Preview + PDF estratto conto budget Gruppo 1 (100.00 - 15.00 = 85.00 €)
    r_prev_b = client.get(f"/api/reports/statement?budget_id={b_id}", headers=headers_for("admin@example.com"))
    assert r_prev_b.status_code == 200
    st_b = r_prev_b.json()["statement"]
    assert Decimal(st_b["opening_balance"]) == Decimal("100.00")
    assert Decimal(st_b["closing_balance"]) == Decimal("85.00")

    r_pdf_b = client.get(f"/api/reports/statement/pdf?budget_id={b_id}", headers=headers_for("admin@example.com"))
    assert r_pdf_b.status_code == 200
    assert r_pdf_b.content.startswith(b"%PDF-")


def test_fuel_report_includes_km_delta_and_original_currency(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "20.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    ).status_code == 201
    assert client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50320, "amount": "600.00", "currency": "ZAR", "exchange_rate_zar_per_eur": "20.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 201

    prev = client.get(f"/api/reports/fuel?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    assert prev["count"] == 2
    by_odo = {r["chilometraggio"]: r for r in prev["rows"]}
    assert by_odo[50320]["km_dal_precedente"] == "320"
    assert by_odo[50320]["valuta_originale"] == "ZAR"
    assert by_odo[50320]["importo_originale"] == "600.00"

    r_csv = client.get(f"/api/reports/fuel/csv?vehicle_id={v1.id}", headers=headers_for("admin@example.com"))
    assert r_csv.status_code == 200
    csv_text = r_csv.content.decode("utf-8-sig")
    assert "Δ Km" in csv_text
    assert ";320;" in csv_text
    assert ";ZAR;600.00;" in csv_text
    assert "Quota Ente €" in csv_text


def test_exports_reflect_work_costs_split_and_entity_notes(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    vol_a = seeded_data["vol_a"]

    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50000, "amount_eur": "40.00", "liters": "25.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )
    t_s = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50000, "trip_type": "PERSONAL", "destination": "Svago"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_s}/end", json={"end_odometer": 50080}, headers=headers_for("vol_a@example.com"))
    t_w = client.post(
        "/api/trips/start",
        json={"vehicle_id": v1.id, "start_odometer": 50080, "trip_type": "WORK", "destination": "Ente"},
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    client.post(f"/api/trips/{t_w}/end", json={"end_odometer": 50100}, headers=headers_for("vol_a@example.com"))
    client.post(
        "/api/refuels",
        json={"vehicle_id": v1.id, "odometer": 50100, "amount_eur": "10.00", "liters": "6.000", "refuel_type": "FULL"},
        headers=headers_for("admin@example.com"),
    )

    # Estratto conto personale vol_a: closing_balance = -10.00 (8 svago + 2 lavoro/ente) + nota ente
    st_u = client.get(f"/api/reports/statement?user_id={vol_a.id}", headers=headers_for("vol_a@example.com")).json()["statement"]
    assert Decimal(st_u["closing_balance"]) == Decimal("-10.00")
    assert any("Lavoro/Ente" in n and "2.00" in n for n in st_u["extra_notes"])

    # Estratto conto generale flotta: include sia anticipi (+50) sia consumi svago (-8) e lavoro (-2) => +40.00
    st_g = client.get("/api/reports/statement", headers=headers_for("admin@example.com")).json()["statement"]
    assert Decimal(st_g["closing_balance"]) == Decimal("40.00")
    assert any("Credito pendente verso l'ente" in n and "2.00" in n for n in st_g["extra_notes"])

    # Report fuel riporta quota_ente = 2.00 sul pieno finale
    fuel_prev = client.get(f"/api/reports/fuel?vehicle_id={v1.id}", headers=headers_for("admin@example.com")).json()
    by_odo = {r["chilometraggio"]: r for r in fuel_prev["rows"]}
    assert by_odo[50100]["quota_ente"] == "2.00"

    # Tutti i PDF con extra_sections (accounting, admin, statement, fuel) si generano senza errori
    for path in (
        "/api/reports/accounting/pdf",
        "/api/reports/admin/pdf",
        f"/api/reports/statement/pdf?user_id={vol_a.id}",
        "/api/reports/statement/pdf",
        "/api/reports/fuel/pdf",
    ):
        r = client.get(path, headers=headers_for("admin@example.com"))
        assert r.status_code == 200
        assert r.headers["content-type"] == "application/pdf"
        assert r.content.startswith(b"%PDF-")
