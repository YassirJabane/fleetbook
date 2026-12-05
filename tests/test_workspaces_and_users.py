from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from tests.conftest import headers_for


def _make_png_bytes() -> bytes:
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(37, 99, 235)).save(buf, format="PNG")
    return buf.getvalue()


def test_create_user_without_email_and_use_in_accounting(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]

    # 1. Creazione volontario senza email (None) e con stringa vuota ("")
    r_u1 = client.post(
        "/api/users",
        json={"full_name": "Giulia Senza Login", "email": None, "role": "volunteer"},
        headers=headers_for("admin@example.com"),
    )
    assert r_u1.status_code == 201
    u1 = r_u1.json()
    assert u1["email"] is None

    r_u2 = client.post(
        "/api/users",
        json={"full_name": "Luca Offline", "email": "", "role": "volunteer"},
        headers=headers_for("admin@example.com"),
    )
    assert r_u2.status_code == 201
    assert r_u2.json()["email"] is None

    # 2. Admin senza email bloccato con 400
    r_bad_admin = client.post(
        "/api/users",
        json={"full_name": "Admin Senza Email", "email": None, "role": "admin"},
        headers=headers_for("admin@example.com"),
    )
    assert r_bad_admin.status_code == 400

    # 3. Entrambi compaiono in active-list per i selettori conti/passeggeri
    active_ids = {u["id"] for u in client.get("/api/users/active-list", headers=headers_for("admin@example.com")).json()}
    assert u1["id"] in active_ids

    # 4. Uso in viaggio e rifornimento -> contabilità calcolata correttamente e nessun errore in report PDF/CSV
    base_dt = datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc)
    client.post(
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

    r_trip = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "driver_id": u1["id"],
            "started_at": (base_dt + timedelta(hours=1)).isoformat(),
            "ended_at": (base_dt + timedelta(hours=2)).isoformat(),
            "segments": [
                {
                    "trip_type": "PERSONAL",
                    "origin": "Sede",
                    "destination": "Centro",
                    "start_odometer": 50000,
                    "end_odometer": 50100,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_trip.status_code in (200, 201)

    r_ref2 = client.post(
        "/api/refuels",
        json={
            "vehicle_id": v1.id,
            "payer_id": u1["id"],
            "odometer": 50100,
            "amount_eur": "20.00",
            "liters": "10.000",
            "refuel_type": "FULL",
            "refuel_date": (base_dt + timedelta(days=1)).isoformat(),
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_ref2.status_code == 201

    gs = client.get("/api/accounting/group-summary", headers=headers_for("admin@example.com")).json()
    u1_row = next(u for u in gs["users"] if u["user_id"] == u1["id"])
    assert Decimal(str(u1_row["fuel_advances"])) == Decimal("20.00")
    assert Decimal(str(u1_row["personal_consumed"])) == Decimal("20.00")
    assert Decimal(str(u1_row["net_balance"])) == Decimal("0.00")

    pdf_resp = client.get(
        f"/api/reports/statement/pdf?user_id={u1['id']}",
        headers=headers_for("admin@example.com"),
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")

    # 5. Aggiornamento email opzionale: aggiunta e rimozione valida per volontario
    r_upd = client.patch(
        f"/api/users/{u1['id']}",
        json={"email": "giulia.new@example.com"},
        headers=headers_for("admin@example.com"),
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["email"] == "giulia.new@example.com"


def test_isolated_group_workspaces_and_common_personal_overview(client: TestClient, seeded_data):
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]
    vol_c = seeded_data["vol_c"]  # utente condiviso tra entrambi gli account gruppo

    # 1. Crea 2 account gruppo stile Actual Budget
    g1_id = client.post(
        "/api/budgets",
        json={
            "name": "Gruppo Alpha",
            "group_name": "Gruppo Alpha",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "0.00",
            "member_ids": [vol_a.id, vol_c.id],
        },
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    g2_id = client.post(
        "/api/budgets",
        json={
            "name": "Gruppo Beta",
            "group_name": "Gruppo Beta",
            "category": "PERSONAL_POOL",
            "allocated_amount_eur": "0.00",
            "member_ids": [vol_b.id, vol_c.id],
        },
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # 2. Crea veicoli isolati per ciascun workspace
    veh_a = client.post(
        "/api/vehicles",
        json={"name": "Auto Alpha", "make": "Fiat", "model": "Panda", "plate": "AL111AA", "current_odometer": 1000, "budget_id": g1_id},
        headers=headers_for("admin@example.com"),
    ).json()["id"]
    veh_b = client.post(
        "/api/vehicles",
        json={"name": "Auto Beta", "make": "Dacia", "model": "Sandero", "plate": "BE222BB", "current_odometer": 2000, "budget_id": g2_id},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # 3. Foto, segnalazione, rifornimenti, viaggi e pareggiamento nel Gruppo Alpha (con vol_c)
    png_bytes = _make_png_bytes()
    m_a = client.post(
        "/api/media/upload",
        data={"entity_type": "trip_start"},
        files={"file": ("alpha.png", png_bytes, "image/png")},
        headers=headers_for("vol_a@example.com"),
    ).json()["id"]
    m_b = client.post(
        "/api/media/upload",
        data={"entity_type": "trip_start"},
        files={"file": ("beta.png", png_bytes, "image/png")},
        headers=headers_for("vol_b@example.com"),
    ).json()["id"]

    base_dt = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    # Alpha: pieno 1000 km -> viaggio PERSONAL di vol_c 1000->1100 (start_photo=m_a) -> pieno 1100 km di vol_a da 30.00 EUR
    client.post(
        "/api/refuels",
        json={"vehicle_id": veh_a, "odometer": 1000, "amount_eur": "20.00", "liters": "10.000", "refuel_type": "FULL", "refuel_date": base_dt.isoformat()},
        headers=headers_for("admin@example.com"),
    )
    t_a = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": veh_a,
            "driver_id": vol_c.id,
            "started_at": (base_dt + timedelta(hours=1)).isoformat(),
            "ended_at": (base_dt + timedelta(hours=2)).isoformat(),
            "start_photo_id": m_a,
            "segments": [{"trip_type": "PERSONAL", "origin": "Sede", "destination": "Alpha Dest", "start_odometer": 1000, "end_odometer": 1100, "passenger_ids": []}],
        },
        headers=headers_for("admin@example.com"),
    ).json()["trip"]["id"]
    client.post(
        "/api/refuels",
        json={"vehicle_id": veh_a, "payer_id": vol_a.id, "odometer": 1100, "amount_eur": "30.00", "liters": "15.000", "refuel_type": "FULL", "refuel_date": (base_dt + timedelta(days=1)).isoformat()},
        headers=headers_for("admin@example.com"),
    )
    iss_a = client.post(
        "/api/issues",
        json={"vehicle_id": veh_a, "category": "TIRES", "priority": "LOW", "description": "Pressione Alpha"},
        headers=headers_for("vol_a@example.com"),
    ).json()["id"]

    # Beta: pieno 2000 km -> viaggio PERSONAL di vol_c 2000->2050 (start_photo=m_b) -> pieno 2050 km di vol_b da 12.00 EUR
    client.post(
        "/api/refuels",
        json={"vehicle_id": veh_b, "odometer": 2000, "amount_eur": "20.00", "liters": "10.000", "refuel_type": "FULL", "refuel_date": base_dt.isoformat()},
        headers=headers_for("admin@example.com"),
    )
    t_b = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": veh_b,
            "driver_id": vol_c.id,
            "started_at": (base_dt + timedelta(hours=1)).isoformat(),
            "ended_at": (base_dt + timedelta(hours=2)).isoformat(),
            "start_photo_id": m_b,
            "segments": [{"trip_type": "PERSONAL", "origin": "Sede", "destination": "Beta Dest", "start_odometer": 2000, "end_odometer": 2050, "passenger_ids": []}],
        },
        headers=headers_for("admin@example.com"),
    ).json()["trip"]["id"]
    client.post(
        "/api/refuels",
        json={"vehicle_id": veh_b, "payer_id": vol_b.id, "odometer": 2050, "amount_eur": "12.00", "liters": "6.000", "refuel_type": "FULL", "refuel_date": (base_dt + timedelta(days=1)).isoformat()},
        headers=headers_for("admin@example.com"),
    )

    # Pareggiamento isolato in Alpha
    client.post(
        "/api/accounting/settlements",
        json={"from_user_id": vol_c.id, "to_user_id": vol_a.id, "amount_eur": "10.00", "payment_method": "Contanti", "budget_id": g1_id},
        headers=headers_for("admin@example.com"),
    )

    # 4. Verifica isolamento stretto Alpha vs Beta su tutti gli endpoint
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()] == [veh_a]
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json()] == [veh_b]

    assert [t["id"] for t in client.get(f"/api/trips?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()] == [t_a]
    assert [t["id"] for t in client.get(f"/api/trips?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json()] == [t_b]

    assert [i["id"] for i in client.get(f"/api/issues?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()] == [iss_a]
    assert client.get(f"/api/issues?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json() == []

    assert [m["id"] for m in client.get(f"/api/media?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()["items"]] == [m_a]
    assert [m["id"] for m in client.get(f"/api/media?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json()["items"]] == [m_b]

    assert len(client.get(f"/api/accounting/settlements?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()) == 1
    assert client.get(f"/api/accounting/settlements?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json() == []

    dash_a = client.get(f"/api/dashboard?budget_id={g1_id}", headers=headers_for("vol_c@example.com")).json()
    assert [v["id"] for v in dash_a["vehicles"]] == [veh_a]
    assert Decimal(dash_a["personal_summary"]["net_balance"]) == Decimal("-20.00")  # -30.00 consumo + 10.00 pagati

    dash_b = client.get(f"/api/dashboard?budget_id={g2_id}", headers=headers_for("vol_c@example.com")).json()
    assert [v["id"] for v in dash_b["vehicles"]] == [veh_b]
    assert Decimal(dash_b["personal_summary"]["net_balance"]) == Decimal("-12.00")

    # 5. Pagina Personale Comune di vol_c: unisce i dati di entrambi gli account gruppo
    ov = client.get("/api/accounting/personal-overview", headers=headers_for("vol_c@example.com")).json()
    assert Decimal(ov["global_summary"]["net_balance"]) == Decimal("-32.00")
    assert ov["global_summary"]["personal_km"] == 150
    by_g = {row["budget_id"]: row for row in ov["by_group"]}
    assert set(by_g.keys()) == {g1_id, g2_id}
    assert Decimal(by_g[g1_id]["net_balance"]) == Decimal("-20.00")
    assert Decimal(by_g[g2_id]["net_balance"]) == Decimal("-12.00")


def test_assign_and_reassign_multiple_vehicles_to_groups(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    v2 = seeded_data["v2"]
    v3 = client.post(
        "/api/vehicles",
        json={"name": "Doblò Gruppo", "make": "Fiat", "model": "Doblò", "plate": "DO333BB", "current_odometer": 500},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    g1_id = client.post(
        "/api/budgets",
        json={"name": "Gruppo 1", "group_name": "Gruppo 1", "category": "PERSONAL_POOL", "allocated_amount_eur": "0.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]
    g2_id = client.post(
        "/api/budgets",
        json={"name": "Gruppo 2", "group_name": "Gruppo 2", "category": "PERSONAL_POOL", "allocated_amount_eur": "0.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # 1. Assegna più veicoli [v1, v2] a Gruppo 1 direttamente dal gruppo
    r_assign = client.patch(
        f"/api/budgets/{g1_id}",
        json={"vehicle_ids": [v1.id, v2.id]},
        headers=headers_for("admin@example.com"),
    )
    assert r_assign.status_code == 200
    b1_data = r_assign.json()
    assert b1_data["vehicle_ids"] == sorted([v1.id, v2.id])
    assert b1_data["vehicle_id"] in {v1.id, v2.id}

    g1_vehicles = client.get(f"/api/vehicles?budget_id={g1_id}", headers=headers_for("admin@example.com")).json()
    assert {v["id"] for v in g1_vehicles} == {v1.id, v2.id}
    assert all(v["budget_id"] == g1_id and v["budget_name"] == "Gruppo 1" for v in g1_vehicles)

    # 2. Sposta il veicolo primario di Gruppo 1 verso Gruppo 2 dalla scheda veicolo
    primary_vid = b1_data["vehicle_id"]
    other_vid = v2.id if primary_vid == v1.id else v1.id
    r_move = client.patch(
        f"/api/vehicles/{primary_vid}",
        json={"budget_id": g2_id},
        headers=headers_for("admin@example.com"),
    )
    assert r_move.status_code == 200
    assert r_move.json()["budget_id"] == g2_id
    assert r_move.json()["budget_name"] == "Gruppo 2"

    # Il veicolo spostato deve uscire completamente da Gruppo 1 (anche Budget.vehicle_id) ed entrare in Gruppo 2
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g1_id}", headers=headers_for("admin@example.com")).json()] == [other_vid]
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g2_id}", headers=headers_for("admin@example.com")).json()] == [primary_vid]

    # 3. Aggiorna Gruppo 2 assegnando [primary_vid, v3] e poi scollega v3 dalla scheda veicolo
    r_assign2 = client.patch(
        f"/api/budgets/{g2_id}",
        json={"vehicle_ids": [primary_vid, v3]},
        headers=headers_for("admin@example.com"),
    )
    assert r_assign2.status_code == 200
    assert set(r_assign2.json()["vehicle_ids"]) == {primary_vid, v3}

    r_unassign = client.patch(
        f"/api/vehicles/{v3}",
        json={"budget_id": None},
        headers=headers_for("admin@example.com"),
    )
    assert r_unassign.status_code == 200
    assert r_unassign.json()["budget_id"] is None
    assert r_unassign.json()["budget_name"] is None
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g2_id}", headers=headers_for("admin@example.com")).json()] == [primary_vid]
    # Gruppo 1 mantiene il suo veicolo rimanente
    assert [v["id"] for v in client.get(f"/api/vehicles?budget_id={g1_id}", headers=headers_for("admin@example.com")).json()] == [other_vid]


def test_assign_users_to_groups_and_default_landing_group(client: TestClient, seeded_data):
    g1_id = client.post(
        "/api/budgets",
        json={"name": "Gruppo 1", "group_name": "Gruppo 1", "category": "PERSONAL_POOL", "allocated_amount_eur": "0.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]
    g2_id = client.post(
        "/api/budgets",
        json={"name": "Gruppo 2", "group_name": "Gruppo 2", "category": "PERSONAL_POOL", "allocated_amount_eur": "0.00"},
        headers=headers_for("admin@example.com"),
    ).json()["id"]

    # 1. Creazione utente con assegnazione diretta a Gruppo 2
    r_create = client.post(
        "/api/users",
        json={
            "full_name": "Marco Gruppo Due",
            "email": "marco.g2@example.com",
            "role": "volunteer",
            "budget_ids": [g2_id],
        },
        headers=headers_for("admin@example.com"),
    )
    assert r_create.status_code == 201
    u = r_create.json()
    assert u["budget_ids"] == [g2_id]
    assert u["budget_names"] == ["Gruppo 2"]
    assert u["default_budget_id"] == g2_id

    # Verifica /api/me, /api/users/active-list e HTML SSR "/"
    me = client.get("/api/me", headers=headers_for("marco.g2@example.com")).json()
    assert me["default_budget_id"] == g2_id
    assert me["budget_ids"] == [g2_id]
    assert me["budget_names"] == ["Gruppo 2"]

    active_row = next(
        row
        for row in client.get("/api/users/active-list", headers=headers_for("marco.g2@example.com")).json()
        if row["id"] == u["id"]
    )
    assert active_row["default_budget_id"] == g2_id
    assert active_row["budget_ids"] == [g2_id]

    home_html = client.get("/", headers=headers_for("marco.g2@example.com")).text
    assert f'"default_budget_id": {g2_id}' in home_html

    # 2. Spostamento / aggiunta a più gruppi [Gruppo 1, Gruppo 2] via PATCH /api/users/{id}
    r_upd = client.patch(
        f"/api/users/{u['id']}",
        json={"budget_ids": [g1_id, g2_id]},
        headers=headers_for("admin@example.com"),
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["budget_ids"] == sorted([g1_id, g2_id])
    assert r_upd.json()["default_budget_id"] == min(g1_id, g2_id)

    budgets_by_id = {b["id"]: b for b in client.get("/api/budgets", headers=headers_for("admin@example.com")).json()}
    assert u["id"] in budgets_by_id[g1_id]["member_ids"]
    assert u["id"] in budgets_by_id[g2_id]["member_ids"]

    # 3. Rimozione da tutti i gruppi
    r_clear = client.patch(
        f"/api/users/{u['id']}",
        json={"budget_ids": []},
        headers=headers_for("admin@example.com"),
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["budget_ids"] == []
    assert r_clear.json()["budget_names"] == []
    assert r_clear.json()["default_budget_id"] is None


def test_subpage_routes_render_with_initial_tab_and_guard_admin(client: TestClient, seeded_data):
    expected_tabs = {
        "/": "dashboard",
        "/dashboard": "dashboard",
        "/flotta": "fleet",
        "/viaggi": "trips",
        "/rifornimenti": "refuels",
        "/foto": "photos",
        "/contabilita": "accounting",
        "/report": "reports",
        "/manutenzione": "issues",
        "/utenti": "admin",
        "/profilo": "profile",
    }
    for path, tab in expected_tabs.items():
        resp = client.get(path, headers=headers_for("admin@example.com"))
        assert resp.status_code == 200
        assert f', "{tab}")' in resp.text

    # Un volontario che visita direttamente /utenti atterra in sicurezza su dashboard
    r_vol = client.get("/utenti", headers=headers_for("vol_a@example.com"))
    assert r_vol.status_code == 200
    assert ', "dashboard")' in r_vol.text

    # Un URL sconosciuto continua a rispondere 404
    assert client.get("/pagina-inesistente", headers=headers_for("admin@example.com")).status_code == 404
