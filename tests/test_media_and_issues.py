import io

from fastapi.testclient import TestClient
from PIL import Image

from app.config import get_settings
from app.middleware.authentication import verifier
from app.models.media import MediaFile
from app.services.image_engine import resolve_media_path
from tests.conftest import headers_for


def _make_png_bytes(width: int = 1600, height: int = 1200) -> bytes:
    img = Image.new("RGB", (width, height), color=(37, 99, 235))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_media_upload_validation_and_security(test_env, seeded_data, monkeypatch):
    client = TestClient(test_env["app"])

    # 1. Upload immagine valida -> compressa in WebP <= 1200 px
    png_data = _make_png_bytes(1600, 900)
    r_ok = client.post(
        "/api/media/upload",
        files={"file": ("cruscotto.png", png_data, "image/png")},
        data={"entity_type": "trip_start"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_ok.status_code == 201
    body = r_ok.json()
    assert body["width"] <= 1200
    assert body["height"] <= 1200
    assert body["mime_type"] in ("image/webp", "image/jpeg")

    # 2. Download autenticato funziona
    r_dl = client.get(body["url"], headers=headers_for("vol_a@example.com"))
    assert r_dl.status_code == 200

    # 3. File falso con estensione .jpg ma contenuto testo/script -> 400
    r_fake = client.post(
        "/api/media/upload",
        files={"file": ("evil.jpg", b"#!/bin/sh\necho hacked", "image/jpeg")},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_fake.status_code == 400

    # 4. File oltre MAX_UPLOAD_SIZE -> 413
    oversized = b"\x00" * (2 * 1024 * 1024 + 100)
    r_big = client.post(
        "/api/media/upload",
        files={"file": ("big.png", oversized, "image/png")},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_big.status_code == 413

    # 5. Path traversal su resolve_media_path bloccato
    fake_media = MediaFile(
        uuid_filename="x",
        relative_path="../../etc/passwd",
        original_filename="passwd",
        mime_type="image/webp",
        size_bytes=10,
        sha256="0" * 64,
    )
    try:
        resolve_media_path(fake_media)
        assert False, "Path traversal non bloccato"
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 400

    # 6. Accesso non autenticato ai media in produzione bloccato
    monkeypatch.setenv("ENV", "production")
    get_settings.cache_clear()
    verifier.clear_cache()
    assert client.get(body["url"]).status_code == 401


def test_separate_media_dir_storage(test_env, seeded_data, tmp_path, monkeypatch):
    media_dir = tmp_path / "media_separate"
    monkeypatch.setenv("MEDIA_DIR", str(media_dir))
    get_settings.cache_clear()

    client = TestClient(test_env["app"])
    png_data = _make_png_bytes(800, 600)
    r_up = client.post(
        "/api/media/upload",
        files={"file": ("ricevuta.png", png_data, "image/png")},
        data={"entity_type": "refuel"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_up.status_code == 201
    body = r_up.json()

    saved_files = list(media_dir.rglob("*"))
    assert any(p.is_file() and p.name == body["uuid_filename"] for p in saved_files)
    assert not any(p.is_file() for p in (test_env["data_dir"] / "uploads").rglob("*"))

    r_dl = client.get(body["url"], headers=headers_for("vol_a@example.com"))
    assert r_dl.status_code == 200
    assert r_dl.content == next(p for p in saved_files if p.name == body["uuid_filename"]).read_bytes()


def test_vehicle_issues_workflow(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    r_create = client.post(
        "/api/issues",
        json={"vehicle_id": v1.id, "category": "TIRES", "priority": "HIGH", "description": "Pneumatico posteriore sgonfio"},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_create.status_code == 201
    issue_id = r_create.json()["id"]

    # Volontario non può aggiornare stato admin della segnalazione
    assert client.patch(
        f"/api/issues/{issue_id}",
        json={"status": "RESOLVED"},
        headers=headers_for("vol_a@example.com"),
    ).status_code == 403

    # Admin risolve la segnalazione
    r_upd = client.patch(
        f"/api/issues/{issue_id}",
        json={"status": "RESOLVED", "admin_notes": "Gomma riparata"},
        headers=headers_for("admin@example.com"),
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["status"] == "RESOLVED"
