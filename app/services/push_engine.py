import base64
import json
import os
import struct
import threading
import time
from urllib.parse import urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models.enums import UserRole
from app.models.system import AppSetting, PushSubscription
from app.models.user import User
from app.utils.logging import get_logger
from app.utils.time import now_utc

logger = get_logger("push")


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _load_ec_private_key(private_key_str: str) -> ec.EllipticCurvePrivateKey:
    raw = (private_key_str or "").strip()
    if "BEGIN" in raw:
        key = serialization.load_pem_private_key(raw.encode("ascii"), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError("La chiave VAPID privata deve essere EC P-256")
        return key
    scalar_bytes = b64u_decode(raw)
    private_val = int.from_bytes(scalar_bytes, "big")
    return ec.derive_private_key(private_val, ec.SECP256R1())


def ensure_vapid_keys(db: Session, *, commit_if_created: bool = True) -> tuple[str, str, str]:
    """Restituisce (vapid_public_key_b64, vapid_private_pem, subject), generandole e salvandole se assenti."""
    settings = get_settings()
    subject = (settings.vapid_subject or "mailto:admin@fleetbook.local").strip()
    if settings.vapid_public_key and settings.vapid_private_key:
        return settings.vapid_public_key.strip(), settings.vapid_private_key.strip(), subject

    pub_row = db.get(AppSetting, "vapid_public_key")
    priv_row = db.get(AppSetting, "vapid_private_key")
    if pub_row and priv_row and pub_row.value.strip() and priv_row.value.strip():
        return pub_row.value.strip(), priv_row.value.strip(), subject

    priv_key = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = priv_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = b64u_encode(pub_bytes)
    priv_pem = (
        priv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode("ascii")
        .strip()
    )

    db.merge(AppSetting(key="vapid_public_key", value=pub_b64))
    db.merge(AppSetting(key="vapid_private_key", value=priv_pem))
    db.flush()
    if commit_if_created:
        db.commit()
    return pub_b64, priv_pem, subject


def encrypt_webpush_payload(payload_bytes: bytes, p256dh_b64: str, auth_b64: str) -> bytes:
    """Cifra il payload Web Push secondo RFC 8291 (content-encoding aes128gcm)."""
    ua_pub_bytes = b64u_decode(p256dh_b64)
    auth_secret = b64u_decode(auth_b64)
    if len(ua_pub_bytes) != 65 or ua_pub_bytes[0] != 0x04:
        raise ValueError("Chiave p256dh non valida (atteso punto P-256 non compresso da 65 byte)")
    if len(auth_secret) < 12:
        raise ValueError("Chiave auth non valida")

    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    as_private = ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = as_private.exchange(ec.ECDH(), ua_public)
    salt = os.urandom(16)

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

    ciphertext = AESGCM(cek).encrypt(nonce, payload_bytes + b"\x02", None)
    header = salt + struct.pack(">IB", 4096, len(as_pub_bytes)) + as_pub_bytes
    return header + ciphertext


def build_vapid_headers(endpoint: str, public_key_b64: str, private_key_str: str, subject: str) -> dict[str, str]:
    """Costruisce gli header HTTP RFC 8292 (VAPID ES256) per un push service."""
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        raise ValueError("Endpoint push non valido")
    audience = f"{parsed.scheme}://{parsed.netloc}"
    priv_obj = _load_ec_private_key(private_key_str)
    token = jwt.encode(
        {
            "aud": audience,
            "exp": int(time.time()) + 12 * 3600,
            "sub": subject,
        },
        priv_obj,
        algorithm="ES256",
    )
    return {
        "Authorization": f"vapid t={token}, k={public_key_b64}",
        "TTL": "86400",
        "Urgency": "high",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
    }


def send_webpush_batch(
    subs_data: list[dict],
    payload_dict: dict,
    public_key_b64: str,
    private_key_str: str,
    subject: str,
    *,
    dry_run: bool = False,
) -> dict:
    """Invia una notifica cifrata a tutte le sottoscrizioni fornite, raccogliendo gli ID obsoleti (404/410)."""
    payload_bytes = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")
    sent = 0
    failed = 0
    gone_ids: list[int] = []
    sent_ids: list[int] = []

    if not subs_data:
        return {"sent": 0, "failed": 0, "gone_ids": [], "sent_ids": []}

    with httpx.Client(timeout=5.0) as client:
        for sub in subs_data:
            try:
                encrypted = encrypt_webpush_payload(payload_bytes, sub["p256dh"], sub["auth"])
                headers = build_vapid_headers(sub["endpoint"], public_key_b64, private_key_str, subject)
                if dry_run:
                    sent += 1
                    sent_ids.append(sub["id"])
                    continue
                resp = client.post(sub["endpoint"], content=encrypted, headers=headers)
                if 200 <= resp.status_code < 300:
                    sent += 1
                    sent_ids.append(sub["id"])
                elif resp.status_code in {404, 410}:
                    failed += 1
                    gone_ids.append(sub["id"])
                else:
                    failed += 1
                    logger.warning(
                        "Push service ha risposto con errore",
                        extra={"extra_data": {"status": resp.status_code, "sub_id": sub["id"]}},
                    )
            except Exception as exc:
                failed += 1
                logger.warning("Invio Web Push fallito", extra={"extra_data": {"error": str(exc)}})

    return {"sent": sent, "failed": failed, "gone_ids": gone_ids, "sent_ids": sent_ids}


def _collect_target_subscriptions(
    db: Session,
    *,
    user_id: int | None = None,
    target_role: str | None = None,
) -> list[dict]:
    stmt = (
        select(PushSubscription)
        .join(User, User.id == PushSubscription.user_id)
        .where(User.is_active.is_(True))
    )
    if user_id is not None:
        stmt = stmt.where(PushSubscription.user_id == user_id)
    elif target_role == "admin":
        stmt = stmt.where(User.role == UserRole.ADMIN)
    return [
        {
            "id": sub.id,
            "endpoint": sub.endpoint,
            "p256dh": sub.p256dh,
            "auth": sub.auth,
        }
        for sub in db.scalars(stmt)
    ]


def _cleanup_and_touch_subscriptions(sent_ids: list[int], gone_ids: list[int]) -> None:
    if not sent_ids and not gone_ids:
        return
    db = SessionLocal()
    try:
        if gone_ids:
            db.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone_ids)))
        if sent_ids:
            now = now_utc()
            for sub in db.scalars(select(PushSubscription).where(PushSubscription.id.in_(sent_ids))):
                sub.last_used_at = now
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


def dispatch_push_for_notification(
    db: Session,
    *,
    title: str,
    body: str,
    url: str = "/",
    tag: str = "fleetbook",
    user_id: int | None = None,
    target_role: str | None = None,
) -> None:
    """Invia notifiche Web Push in background ai dispositivi sottoscritti corrispondenti."""
    settings = get_settings()
    if settings.is_test:
        return

    subs_data = _collect_target_subscriptions(db, user_id=user_id, target_role=target_role)
    if not subs_data:
        return

    pub_b64, priv_pem, subject = ensure_vapid_keys(db, commit_if_created=False)
    payload = {"title": title, "body": body, "url": url, "tag": tag}

    def _runner() -> None:
        result = send_webpush_batch(subs_data, payload, pub_b64, priv_pem, subject)
        _cleanup_and_touch_subscriptions(result["sent_ids"], result["gone_ids"])

    threading.Thread(target=_runner, daemon=True).start()
