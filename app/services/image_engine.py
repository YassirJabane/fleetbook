import hashlib
import io
import os
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models.media import MediaFile
from app.utils.time import now_rome

ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_DIMENSION_PX = 1200
TARGET_MAX_BYTES = 300 * 1024


def _safe_resolve_under(base_dir: Path, relative_path: str) -> Path:
    if not relative_path or ".." in Path(relative_path).parts or Path(relative_path).is_absolute():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Percorso file non valido",
        )
    candidate = (base_dir / relative_path).resolve()
    base_resolved = base_dir.resolve()
    if not candidate.is_relative_to(base_resolved):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Accesso al percorso non consentito",
        )
    return candidate


def _compress_image_to_target(img: Image.Image) -> tuple[bytes, str, int, int]:
    """
    Ridimensiona l'immagine a max 1200px sul lato lungo, rimuove metadati EXIF
    sensibili dopo aver applicato l'orientamento, e salva in WebP (target 150-300KB)
    con fallback JPEG se WebP non fosse disponibile.
    """
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")

    img.thumbnail((MAX_DIMENSION_PX, MAX_DIMENSION_PX), Image.Resampling.LANCZOS)
    width, height = img.size

    # Tentativo WebP con qualità decrescente per rientrare nel target ~150-300KB
    for fmt, mime, ext in [("WEBP", "image/webp", ".webp"), ("JPEG", "image/jpeg", ".jpg")]:
        try:
            best_bytes: bytes | None = None
            for quality in (82, 74, 65, 55, 45):
                buf = io.BytesIO()
                img.save(buf, format=fmt, quality=quality, method=6 if fmt == "WEBP" else 0)
                data = buf.getvalue()
                best_bytes = data
                if len(data) <= TARGET_MAX_BYTES:
                    return data, mime, width, height
            if best_bytes is not None:
                return best_bytes, mime, width, height
        except Exception:
            continue

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Impossibile elaborare l'immagine caricata",
    )


async def save_uploaded_media(
    db: Session,
    *,
    upload: UploadFile,
    uploaded_by_id: int,
    entity_type: str | None = None,
    entity_id: int | None = None,
    allow_pdf: bool = False,
    settings: Settings | None = None,
) -> MediaFile:
    cfg = settings or get_settings()
    raw_bytes = await upload.read()
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Il file caricato è vuoto")
    if len(raw_bytes) > cfg.max_upload_size:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File troppo grande: massimo consentito {cfg.max_upload_size // (1024 * 1024)} MB",
        )

    original_name = os.path.basename(upload.filename or "upload")[:250] or "upload"
    dt: datetime = now_rome()
    sub_dir = f"{dt.year:04d}/{dt.month:02d}"

    # Verifica PDF tramite magic bytes reali se consentito (documenti veicolo)
    if allow_pdf and raw_bytes.startswith(b"%PDF-"):
        ext = ".pdf"
        uuid_name = f"{uuid.uuid4().hex}{ext}"
        rel_path = f"{sub_dir}/{uuid_name}"
        dest = _safe_resolve_under(cfg.uploads_dir, rel_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw_bytes)
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        media = MediaFile(
            uuid_filename=uuid_name,
            relative_path=rel_path,
            original_filename=original_name,
            mime_type="application/pdf",
            size_bytes=len(raw_bytes),
            width=None,
            height=None,
            sha256=sha256,
            entity_type=entity_type,
            entity_id=entity_id,
            uploaded_by_id=uploaded_by_id,
            created_at=dt,
        )
        db.add(media)
        db.flush()
        return media

    # Verifica reale contenuto immagine tramite Pillow (ignora estensione e Content-Type client)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Formato immagine non supportato. Usare JPEG, PNG o WebP.",
                )
            processed_bytes, final_mime, width, height = _compress_image_to_target(img)
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File non valido o corrotto: non è un'immagine autentica",
        ) from exc

    ext = ".webp" if final_mime == "image/webp" else ".jpg"
    uuid_name = f"{uuid.uuid4().hex}{ext}"
    rel_path = f"{sub_dir}/{uuid_name}"
    dest = _safe_resolve_under(cfg.uploads_dir, rel_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(processed_bytes)

    sha256 = hashlib.sha256(processed_bytes).hexdigest()
    media = MediaFile(
        uuid_filename=uuid_name,
        relative_path=rel_path,
        original_filename=original_name,
        mime_type=final_mime,
        size_bytes=len(processed_bytes),
        width=width,
        height=height,
        sha256=sha256,
        entity_type=entity_type,
        entity_id=entity_id,
        uploaded_by_id=uploaded_by_id,
        created_at=now_rome(),
    )
    db.add(media)
    db.flush()
    return media


def resolve_media_path(media: MediaFile, settings: Settings | None = None) -> Path:
    cfg = settings or get_settings()
    path = _safe_resolve_under(cfg.uploads_dir, media.relative_path)
    if not path.is_file():
        legacy_dir = (cfg.data_path / "uploads").resolve()
        if legacy_dir != cfg.uploads_dir.resolve():
            legacy_path = _safe_resolve_under(legacy_dir, media.relative_path)
            if legacy_path.is_file():
                return legacy_path
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File multimediale non trovato su disco")
    return path


def delete_media_file_from_disk(media: MediaFile, settings: Settings | None = None) -> None:
    """Rimuove in sicurezza i file fisici da uploads_dir (e eventuale legacy data/uploads)."""
    cfg = settings or get_settings()
    for base in {cfg.uploads_dir.resolve(), (cfg.data_path / "uploads").resolve()}:
        try:
            candidate = _safe_resolve_under(base, media.relative_path)
            if candidate.is_file():
                candidate.unlink()
        except HTTPException:
            continue
        except OSError:
            continue
