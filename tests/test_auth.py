import json
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from app.config import get_settings
from app.middleware.authentication import verifier
from tests.conftest import headers_for


def _generate_rsa_jwk(kid: str = "test-key-1"):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    return private_key, {"keys": [public_jwk]}


def _make_cf_jwt(private_key, *, email: str, iss: str, aud: str, exp_offset: int = 300, kid: str = "test-key-1") -> str:
    now = int(time.time())
    payload = {
        "email": email,
        "iss": iss,
        "aud": aud,
        "iat": now,
        "nbf": now - 5,
        "exp": now + exp_offset,
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid})


def test_cloudflare_jwt_validation_in_production(test_env, seeded_data, monkeypatch):
    monkeypatch.setenv("ENV", "production")
    get_settings.cache_clear()

    private_key, jwks_payload = _generate_rsa_jwk()
    verifier.clear_cache()
    verifier._jwks_fetcher = lambda _url: jwks_payload

    client = TestClient(test_env["app"])
    iss = "https://scu-test.cloudflareaccess.com"
    aud = "test-aud-tag-123"

    # 1. Nessun header in produzione -> 401 (MOCK_USER_EMAIL deve essere ignorato)
    r_no_auth = client.get("/api/me")
    assert r_no_auth.status_code == 401

    # 2. Header email da solo senza JWT -> 401
    r_only_email = client.get("/api/me", headers={"Cf-Access-Authenticated-User-Email": "admin@example.com"})
    assert r_only_email.status_code == 401

    # 3. X-Mock-User-Email e cookie DEV_MOCK_EMAIL in produzione -> 401; switch-user -> 404
    r_mock_prod = client.get("/api/me", headers={"X-Mock-User-Email": "admin@example.com"})
    assert r_mock_prod.status_code == 401
    r_cookie_prod = client.get("/api/me", cookies={"DEV_MOCK_EMAIL": "admin@example.com"})
    assert r_cookie_prod.status_code == 401
    r_switch_prod = client.post("/api/dev/switch-user", json={"email": "admin@example.com"})
    assert r_switch_prod.status_code == 404

    # 4. JWT valido con header coerente -> 200
    valid_token = _make_cf_jwt(private_key, email="vol_a@example.com", iss=iss, aud=aud)
    r_ok = client.get(
        "/api/me",
        headers={
            "Cf-Access-Jwt-Assertion": valid_token,
            "Cf-Access-Authenticated-User-Email": "vol_a@example.com",
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["email"] == "vol_a@example.com"

    # 5. Header email contraffatto diverso dal JWT -> 401
    r_mismatch = client.get(
        "/api/me",
        headers={
            "Cf-Access-Jwt-Assertion": valid_token,
            "Cf-Access-Authenticated-User-Email": "admin@example.com",
        },
    )
    assert r_mismatch.status_code == 401

    # 6. JWT firmato con altra chiave -> 401
    other_key, _ = _generate_rsa_jwk("other-kid")
    bad_sig = _make_cf_jwt(other_key, email="admin@example.com", iss=iss, aud=aud, kid="test-key-1")
    assert client.get("/api/me", headers={"Cf-Access-Jwt-Assertion": bad_sig}).status_code == 401

    # 7. Audience errata -> 401
    bad_aud = _make_cf_jwt(private_key, email="admin@example.com", iss=iss, aud="wrong-aud")
    assert client.get("/api/me", headers={"Cf-Access-Jwt-Assertion": bad_aud}).status_code == 401

    # 8. Issuer errato -> 401
    bad_iss = _make_cf_jwt(private_key, email="admin@example.com", iss="https://evil.example.com", aud=aud)
    assert client.get("/api/me", headers={"Cf-Access-Jwt-Assertion": bad_iss}).status_code == 401

    # 9. JWT scaduto -> 401
    expired = _make_cf_jwt(private_key, email="admin@example.com", iss=iss, aud=aud, exp_offset=-60)
    assert client.get("/api/me", headers={"Cf-Access-Jwt-Assertion": expired}).status_code == 401


def test_deactivated_user_and_role_permissions(client: TestClient, seeded_data):
    # Volontario non può accedere a endpoint amministrativi
    r_vol_admin = client.get("/api/users", headers=headers_for("vol_a@example.com"))
    assert r_vol_admin.status_code == 403

    r_vol_create_veh = client.post(
        "/api/vehicles",
        json={"name": "X", "make": "Fiat", "model": "Tipo", "plate": "CC333CC", "current_odometer": 100},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_vol_create_veh.status_code == 403

    # Admin disattiva Volontario B
    vol_b = seeded_data["vol_b"]
    r_deact = client.post(f"/api/users/{vol_b.id}/deactivate", headers=headers_for("admin@example.com"))
    assert r_deact.status_code == 200
    assert r_deact.json()["is_active"] is False

    # Volontario B disattivato non può operare
    r_blocked = client.get("/api/me", headers=headers_for("vol_b@example.com"))
    assert r_blocked.status_code == 403


def test_onboarding_bootstrap_only_once(client: TestClient):
    # DB vuoto -> needs_onboarding True
    st = client.get("/api/onboarding/status", headers=headers_for("first@example.com"))
    assert st.status_code == 200
    assert st.json()["needs_onboarding"] is True

    # Primo bootstrap riesce
    r1 = client.post(
        "/api/onboarding/bootstrap",
        json={"full_name": "Primo Admin", "email": "first@example.com", "create_initial_vehicles": True},
        headers=headers_for("first@example.com"),
    )
    assert r1.status_code == 201
    assert len(r1.json()["created_vehicle_ids"]) == 2

    # Secondo bootstrap bloccato con 409
    r2 = client.post(
        "/api/onboarding/bootstrap",
        json={"full_name": "Attaccante", "email": "hacker@example.com"},
        headers=headers_for("hacker@example.com"),
    )
    assert r2.status_code == 409


def test_onboarding_bootstrap_with_custom_vehicle_odometers(client: TestClient):
    # Targhe duplicate nell'onboarding -> 400
    r_dup = client.post(
        "/api/onboarding/bootstrap",
        json={
            "full_name": "Admin",
            "email": "admin2@example.com",
            "vehicles": [
                {"name": "Auto 1", "make": "Fiat", "model": "Panda", "plate": "AA001AA", "current_odometer": 16890},
                {"name": "Auto 2", "make": "Dacia", "model": "Sandero", "plate": "aa001aa", "current_odometer": 42300},
            ],
        },
        headers=headers_for("admin2@example.com"),
    )
    assert r_dup.status_code == 400

    # Onboarding con km reali di partenza (nessun gap al primo viaggio)
    r_ok = client.post(
        "/api/onboarding/bootstrap",
        json={
            "full_name": "Admin Reale",
            "email": "admin2@example.com",
            "vehicles": [
                {"name": "Panda Sede", "make": "Fiat", "model": "Panda", "plate": "AB123CD", "current_odometer": 16890},
                {"name": "Sandero Sede", "make": "Dacia", "model": "Sandero", "plate": "EF456GH", "current_odometer": 42300},
            ],
        },
        headers=headers_for("admin2@example.com"),
    )
    assert r_ok.status_code == 201
    v_ids = r_ok.json()["created_vehicle_ids"]
    assert len(v_ids) == 2

    vehs = client.get("/api/vehicles", headers=headers_for("admin2@example.com")).json()
    assert [v["current_odometer"] for v in vehs] == [16890, 42300]

    # Primo viaggio esattamente a 16890 km -> nessuna anomalia generata
    r_trip = client.post(
        "/api/trips/start",
        json={"vehicle_id": v_ids[0], "start_odometer": 16890, "trip_type": "WORK", "destination": "Comune"},
        headers=headers_for("admin2@example.com"),
    )
    assert r_trip.status_code == 201
    assert r_trip.json()["anomaly"] is None
