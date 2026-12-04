from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from tests.conftest import headers_for


def test_concurrent_vehicle_booking_atomic(test_env, seeded_data):
    v1 = seeded_data["v1"]

    def attempt_start(email: str) -> int:
        c = TestClient(test_env["app"])
        r = c.post(
            "/api/trips/start",
            json={
                "vehicle_id": v1.id,
                "start_odometer": 50000,
                "trip_type": "WORK",
                "destination": f"Dest {email}",
            },
            headers=headers_for(email),
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt_start, "vol_a@example.com")
        f2 = pool.submit(attempt_start, "vol_b@example.com")
        statuses = sorted([f1.result(), f2.result()])

    # Solo uno dei due volontari può ottenere il veicolo; l'altro riceve 409 Conflict
    assert statuses == [201, 409]


def test_idempotency_key_offline_retry(client: TestClient, seeded_data):
    v2 = seeded_data["v2"]
    idem_key = "offline-retry-key-001"
    payload = {
        "vehicle_id": v2.id,
        "start_odometer": 12000,
        "trip_type": "WORK",
        "destination": "Comune",
    }

    r1 = client.post(
        "/api/trips/start",
        json=payload,
        headers={**headers_for("vol_a@example.com"), "X-Idempotency-Key": idem_key},
    )
    assert r1.status_code == 201
    trip_id_1 = r1.json()["trip"]["id"]

    # Retry con la stessa chiave -> restituisce esattamente la risposta precedente senza duplicare né fallire
    r2 = client.post(
        "/api/trips/start",
        json=payload,
        headers={**headers_for("vol_a@example.com"), "X-Idempotency-Key": idem_key},
    )
    assert r2.status_code == 201
    assert r2.headers.get("X-Idempotency-Replayed") == "true"
    assert r2.json()["trip"]["id"] == trip_id_1

    # Stessa chiave con payload diverso -> 409 Conflict
    r3 = client.post(
        "/api/trips/start",
        json={**payload, "destination": "Altro"},
        headers={**headers_for("vol_a@example.com"), "X-Idempotency-Key": idem_key},
    )
    assert r3.status_code == 409
