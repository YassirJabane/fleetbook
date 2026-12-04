from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user
from app.models.media import MediaFile
from app.models.user import User
from app.services.image_engine import resolve_media_path, save_uploaded_media

router = APIRouter(prefix="/api/media", tags=["media"])


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_media(
    file: UploadFile = File(...),
    entity_type: str | None = Form(default=None),
    entity_id: int | None = Form(default=None),
    allow_pdf: bool = Form(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    media = await save_uploaded_media(
        db,
        upload=file,
        uploaded_by_id=current_user.id,
        entity_type=entity_type,
        entity_id=entity_id,
        allow_pdf=allow_pdf,
    )
    db.commit()
    db.refresh(media)
    return {
        "id": media.id,
        "uuid_filename": media.uuid_filename,
        "mime_type": media.mime_type,
        "size_bytes": media.size_bytes,
        "width": media.width,
        "height": media.height,
        "url": f"/api/media/{media.id}",
    }


@router.get("/{media_id}")
def get_media(
    media_id: int,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> FileResponse:
    media = db.get(MediaFile, media_id)
    if not media:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Immagine o documento non trovato")
    path = resolve_media_path(media)
    return FileResponse(
        path=path,
        media_type=media.mime_type,
        filename=media.uuid_filename,
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )
