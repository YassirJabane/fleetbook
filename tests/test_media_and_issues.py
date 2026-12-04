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

    # 2. Download/visualizzazione autenticata: inline di default, attachment con ?download=1
    r_dl = client.get(body["url"], headers=headers_for("vol_a@example.com"))
    assert r_dl.status_code == 200
    assert r_dl.headers.get("content-disposition", "").startswith("inline")
    r_att = client.get(body["url"] + "?download=1", headers=headers_for("vol_a@example.com"))
    assert r_att.status_code == 200
    assert r_att.headers.get("content-disposition", "").startswith("attachment")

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


def test_media_gallery_context_and_admin_review(client: TestClient, seeded_data):
    v1 = seeded_data["v1"]
    png = _make_png_bytes(800, 600)

    def _upload(email: str, fname: str, etype: str) -> int:
        resp = client.post(
            "/api/media/upload",
            files={"file": (fname, png, "image/png")},
            data={"entity_type": etype},
            headers=headers_for(email),
        )
        assert resp.status_code == 201
        return resp.json()["id"]

    p_start = _upload("vol_a@example.com", "start.png", "trip_start")
    p_stop = _upload("vol_a@example.com", "stop.png", "trip_stop")
    p_refuel = _upload("vol_b@example.com", "receipt.png", "refuel")
    p_issue = _upload("vol_a@example.com", "issue.png", "issue")

    t_id = client.post(
        "/api/trips/start",
        json={
            "vehicle_id": v1.id,
            "start_odometer": 50000,
            "trip_type": "WORK",
            "destination": "Comune",
            "start_photo_id": p_start,
        },
        headers=headers_for("vol_a@example.com"),
    ).json()["trip"]["id"]
    assert (
        client.post(
            f"/api/trips/{t_id}/stop",
            json={
                "current_odometer": 50020,
                "next_destination": "Sede",
                "next_trip_type": "WORK",
                "photo_id": p_stop,
            },
            headers=headers_for("vol_a@example.com"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/trips/{t_id}/end",
            json={"end_odometer": 50045},
            headers=headers_for("vol_a@example.com"),
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/refuels",
            json={
                "vehicle_id": v1.id,
                "odometer": 50045,
                "amount_eur": "42.50",
                "liters": "23.500",
                "refuel_type": "FULL",
                "receipt_photo_id": p_refuel,
            },
            headers=headers_for("vol_b@example.com"),
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/issues",
            json={
                "vehicle_id": v1.id,
                "category": "DAMAGE",
                "priority": "HIGH",
                "description": "Graffio paraurti anteriore",
                "photo_id": p_issue,
            },
            headers=headers_for("vol_a@example.com"),
        ).status_code
        == 201
    )

    gal = client.get("/api/media", headers=headers_for("vol_a@example.com")).json()
    assert gal["counts"]["total"] == 4
    assert gal["counts"]["pending"] == 4
    by_id = {m["id"]: m for m in gal["items"]}
    assert "50000 km" in by_id[p_start]["context_detail"]
    assert "50020 km" in by_id[p_stop]["context_detail"]
    assert "42.50" in by_id[p_refuel]["context_detail"]
    assert "Graffio paraurti" in by_id[p_issue]["context_detail"]

    # Volontario non può revisionare foto -> 403
    assert (
        client.patch(
            f"/api/media/{p_start}/review",
            json={"review_status": "VERIFIED"},
            headers=headers_for("vol_a@example.com"),
        ).status_code
        == 403
    )

    # Admin verifica p_start e segnala p_refuel
    r_ver = client.patch(
        f"/api/media/{p_start}/review",
        json={"review_status": "VERIFIED", "review_notes": "Km leggibili"},
        headers=headers_for("admin@example.com"),
    )
    assert r_ver.status_code == 200
    assert r_ver.json()["review_status"] == "VERIFIED"
    assert r_ver.json()["review_notes"] == "Km leggibili"

    r_flg = client.patch(
        f"/api/media/{p_refuel}/review",
        json={"review_status": "FLAGGED", "review_notes": "Importo scontrino tagliato"},
        headers=headers_for("admin@example.com"),
    )
    assert r_flg.status_code == 200

    gal_ver = client.get("/api/media?review_status=VERIFIED", headers=headers_for("admin@example.com")).json()
    assert [m["id"] for m in gal_ver["items"]] == [p_start]
    assert gal_ver["counts"]["verified"] == 1
    assert gal_ver["counts"]["flagged"] == 1
    assert gal_ver["counts"]["pending"] == 2

    audits = client.get("/api/admin/audit-logs", headers=headers_for("admin@example.com")).json()
    assert any(a["action"] == "MEDIA_REVIEWED" and a["entity_id"] == p_start for a in audits)


def test_delete_media_and_issue_unlinks_and_cleans_disk(
    client, db_session, seeded_data
):
    from datetime import datetime, timedelta, timezone
    from app.config import get_settings
    from tests.conftest import headers_for

    v1 = seeded_data["v1"]
    png_bytes = _make_png_bytes()

    # 1. Carica foto come vol_a e collegala sia a un viaggio sia a una segnalazione
    r_up = client.post(
        "/api/media/upload",
        data={"kind": "TRIP_START", "vehicle_id": str(v1.id)},
        files={"file": ("km.png", png_bytes, "image/png")},
        headers=headers_for("vol_a@example.com"),
    )
    assert r_up.status_code == 201
    media_id = r_up.json()["id"]
    from app.models.media import MediaFile

    media_row = db_session.get(MediaFile, media_id)
    assert media_row is not None
    uploads_dir = get_settings().uploads_dir
    disk_file = uploads_dir / media_row.relative_path
    assert disk_file.exists()

    base_dt = datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)
    r_trip = client.post(
        "/api/trips/retroactive",
        json={
            "vehicle_id": v1.id,
            "started_at": base_dt.isoformat(),
            "ended_at": (base_dt + timedelta(hours=1)).isoformat(),
            "start_photo_id": media_id,
            "segments": [
                {
                    "trip_type": "WORK",
                    "origin": "Sede",
                    "destination": "Centro",
                    "start_odometer": 50000,
                    "end_odometer": 50020,
                    "passenger_ids": [],
                }
            ],
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_trip.status_code in (200, 201)
    trip_id = r_trip.json()["trip"]["id"]

    r_issue = client.post(
        "/api/issues",
        json={
            "vehicle_id": v1.id,
            "category": "DAMAGE",
            "priority": "HIGH",
            "description": "Graffio paraurti posteriore",
            "photo_id": media_id,
        },
        headers=headers_for("vol_a@example.com"),
    )
    assert r_issue.status_code == 201
    issue_id = r_issue.json()["id"]

    # 2. Altro volontario non può eliminare né foto né segnalazione
    assert client.delete(f"/api/media/{media_id}", headers=headers_for("vol_b@example.com")).status_code == 403
    assert client.delete(f"/api/issues/{issue_id}", headers=headers_for("vol_b@example.com")).status_code == 403

    # 3. Eliminazione foto scollega FK su Trip/Issue e rimuove il file fisico dal disco
    r_del_media = client.delete(f"/api/media/{media_id}", headers=headers_for("vol_a@example.com"))
    assert r_del_media.status_code == 200
    assert r_del_media.json() == {"id": media_id, "deleted": True}
    assert not disk_file.exists()
    assert client.get(f"/api/media/{media_id}", headers=headers_for("admin@example.com")).status_code == 404

    trip_after = next(t for t in client.get("/api/trips", headers=headers_for("admin@example.com")).json() if t["id"] == trip_id)
    assert trip_after["start_photo_id"] is None
    issue_after = next(i for i in client.get("/api/issues", headers=headers_for("admin@example.com")).json() if i["id"] == issue_id)
    assert issue_after["photo_id"] is None

    # 4. Eliminazione segnalazione
    r_del_issue = client.delete(f"/api/issues/{issue_id}", headers=headers_for("admin@example.com"))
    assert r_del_issue.status_code == 200
    assert r_del_issue.json() == {"id": issue_id, "deleted": True}
    issues_list = client.get("/api/issues", headers=headers_for("admin@example.com")).json()
    assert all(i["id"] != issue_id for i in issues_list)

    audits = client.get("/api/admin/audit-logs", headers=headers_for("admin@example.com")).json()
    assert any(a["action"] == "MEDIA_DELETED" and a["entity_id"] == media_id for a in audits)
    assert any(a["action"] == "ISSUE_DELETED" and a["entity_id"] == issue_id for a in audits)

