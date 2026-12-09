import os
import struct

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi.testclient import TestClient
import jwt
from sqlalchemy.orm import Session

from app.models.enums import NotificationSeverity
from app.models.system import AppSetting, PushSubscription
from app.services.notification_engine import create_notification
from app.services.push_engine import (
    b64u_decode,
    b64u_encode,
    build_vapid_headers,
    encrypt_webpush_payload,
    ensure_vapid_keys,
)
from tests.conftest import headers_for


def _decrypt_rfc8291_aes128gcm(ciphertext_body: bytes, ua_private: ec.EllipticCurvePrivateKey, auth_secret: bytes) -> bytes:
    """Decifra un payload RFC 8291 (aes128gcm) per verificare la compatibilità con Chrome/Safari Push."""
    salt = ciphertext_body[:16]
    rs, idlen = struct.unpack(">IB", ciphertext_body[16:21])
    assert rs == 4096
    assert idlen == 65
    as_pub_bytes = ciphertext_body[21 : 21 + idlen]
    encrypted = ciphertext_body[21 + idlen :]

    ua_pub_bytes = ua_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    as_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
    shared_secret = ua_private.exchange(ec.ECDH(), as_public)

    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes,
    ).derive(shared_secret)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    padded = AESGCM(cek).decrypt(nonce, encrypted, None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


def test_rfc8291_encryption_and_vapid_jwt_roundtrip(db_session: Session):
    pub_b64, priv_pem, subject = ensure_vapid_keys(db_session)
    assert len(b64u_decode(pub_b64)) == 65
    assert "BEGIN PRIVATE KEY" in priv_pem

    # Le chiavi restano persistenti in app_settings tra chiamate successive
    pub_b64_2, priv_pem_2, _ = ensure_vapid_keys(db_session)
    assert pub_b64 == pub_b64_2
    assert priv_pem == priv_pem_2
    assert db_session.get(AppSetting, "vapid_public_key") is not None

    # Simuliamo un client PWA (chiavi UA p256dh + auth 16B)
    ua_private = ec.generate_private_key(ec.SECP256R1())
    p256dh_b64 = b64u_encode(
        ua_private.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    auth_secret = os.urandom(16)
    auth_b64 = b64u_encode(auth_secret)

    plain = b'{"title":"FleetBook","body":"Test push ciao"}'
    encrypted = encrypt_webpush_payload(plain, p256dh_b64, auth_b64)
    decrypted = _decrypt_rfc8291_aes128gcm(encrypted, ua_private, auth_secret)
    assert decrypted == plain

    endpoint = "https://fcm.googleapis.com/fcm/send/example-token-123456"
    hdrs = build_vapid_headers(endpoint, pub_b64, priv_pem, subject)
    assert hdrs["Content-Encoding"] == "aes128gcm"
    assert hdrs["Authorization"].startswith("vapid t=")
    token = hdrs["Authorization"].split("t=", 1)[1].split(",", 1)[0]
    pub_obj = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64u_decode(pub_b64))
    claims = jwt.decode(token, pub_obj, algorithms=["ES256"], audience="https://fcm.googleapis.com")
    assert claims["sub"] == subject


def test_push_subscription_lifecycle_user_notifications_and_settlement_alert(
    client: TestClient, db_session: Session, seeded_data
):
    vol_a = seeded_data["vol_a"]
    vol_b = seeded_data["vol_b"]

    # Config endpoint espone chiave pubblica VAPID
    cfg = client.get("/api/notifications/push/config", headers=headers_for("vol_a@example.com"))
    assert cfg.status_code == 200
    assert cfg.json()["supported"] is True
    assert len(b64u_decode(cfg.json()["vapid_public_key"])) == 65
    assert cfg.json()["subscribed_count"] == 0

    # Chiave UA valida per test push encryption dry-run
    ua_private = ec.generate_private_key(ec.SECP256R1())
    p256dh = b64u_encode(
        ua_private.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    auth = b64u_encode(os.urandom(16))
    endpoint = "https://updates.push.services.mozilla.com/wpush/v2/sample-sub-abc123"

    r_sub = client.post(
        "/api/notifications/push/subscribe",
        json={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_sub.status_code == 201
    assert r_sub.json()["subscribed"] is True

    # Upsert idempotente dello stesso endpoint
    r_sub2 = client.post(
        "/api/notifications/push/subscribe",
        json={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_sub2.status_code == 201
    assert r_sub2.json()["id"] == r_sub.json()["id"]

    # Test push (in ENV=test esegue dry-run cifrando davvero il payload)
    r_test = client.post("/api/notifications/push/test", headers=headers_for("vol_a@example.com"))
    assert r_test.status_code == 200
    assert r_test.json()["sent"] == 1
    assert r_test.json()["failed"] == 0

    # Creazione pareggiamento genera notifica visibile alla controparte (vol_b)
    r_sett = client.post(
        "/api/accounting/settlements",
        json={
            "from_user_id": vol_a.id,
            "to_user_id": vol_b.id,
            "amount_eur": "15.00",
            "payment_method": "Bonifico",
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_sett.status_code == 201

    # Notifica per admin creata direttamente non visibile a vol_a, mentre broadcast/utente sì
    create_notification(
        db_session,
        target_role="admin",
        title="Solo Admin",
        message="Avviso admin",
        severity=NotificationSeverity.WARNING,
    )
    db_session.commit()

    n_b = client.get("/api/notifications", headers=headers_for("vol_b@example.com"))
    assert n_b.status_code == 200
    data_b = n_b.json()
    assert data_b["unread_count"] == 1
    assert len(data_b["items"]) == 1
    assert data_b["items"][0]["title"] == "Nuovo pareggiamento registrato"
    notif_id = data_b["items"][0]["id"]

    n_a = client.get("/api/notifications", headers=headers_for("vol_a@example.com")).json()
    assert all(item["title"] != "Solo Admin" for item in n_a["items"])

    # Segna letta
    r_read = client.post(f"/api/notifications/{notif_id}/read", headers=headers_for("vol_b@example.com"))
    assert r_read.status_code == 200
    assert client.get("/api/notifications", headers=headers_for("vol_b@example.com")).json()["unread_count"] == 0

    # Unsubscribe rimuove la sottoscrizione
    r_unsub = client.post(
        "/api/notifications/push/unsubscribe",
        json={"endpoint": endpoint},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_unsub.status_code == 200
    assert r_unsub.json()["removed"] == 1
    assert db_session.query(PushSubscription).count() == 0
