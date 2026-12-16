from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.permissions import get_current_user, require_admin
from app.models.media import MediaFile
from app.models.refuel import Refuel
from app.models.trip import Trip, TripSegment
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleDocument, VehicleIssue
from app.schemas.common import MediaReviewIn
from app.services import budget_engine, rental_engine
from app.services.audit_engine import log_audit
from app.services.image_engine import delete_media_file_from_disk, resolve_media_path, save_uploaded_media
from app.utils.time import now_rome

router = APIRouter(prefix="/api/media", tags=["media"])

CATEGORY_LABELS = {
    "trip_start": "Cruscotto Inizio",
    "trip_stop": "Cruscotto Tappa",
    "trip_end": "Cruscotto Fine",
    "refuel": "Scontrino Rifornimento",
    "refuel_receipt": "Scontrino Rifornimento",
    "issue": "Segnalazione Guasto",
    "vehicle_document": "Documento Veicolo",
}


def _build_media_context_map(db: Session, media_ids: list[int]) -> dict[int, dict]:
    if not media_ids:
        return {}

    vehicles = {v.id: v for v in db.scalars(select(Vehicle))}
    ctx: dict[int, dict] = {}
    id_set = set(media_ids)

    # 1. Segmenti di viaggio (tappe intermedie, inizio e fine segmento)
    segs = list(
        db.scalars(
            select(TripSegment).where(
                TripSegment.start_photo_id.in_(id_set) | TripSegment.end_photo_id.in_(id_set)
            )
        )
    )
    for seg in segs:
        v = vehicles.get(seg.vehicle_id)
        if seg.start_photo_id in id_set and seg.start_photo_id not in ctx:
            ctx[seg.start_photo_id] = {
                "entity_type": "trip_start" if seg.segment_index == 1 else "trip_stop",
                "vehicle_id": seg.vehicle_id,
                "vehicle_name": v.name if v else f"#{seg.vehicle_id}",
                "vehicle_plate": v.plate if v else "-",
                "context_title": f"Viaggio #{seg.trip_id} • Seg. #{seg.segment_index}",
                "context_detail": f"Km dichiarati inizio: {seg.start_odometer} km ({seg.origin} -> {seg.destination})",
            }
        if seg.end_photo_id in id_set and seg.end_photo_id not in ctx:
            km_label = f"{seg.end_odometer} km" if seg.end_odometer is not None else "n.d."
            ctx[seg.end_photo_id] = {
                "entity_type": "trip_stop",
                "vehicle_id": seg.vehicle_id,
                "vehicle_name": v.name if v else f"#{seg.vehicle_id}",
                "vehicle_plate": v.plate if v else "-",
                "context_title": f"Viaggio #{seg.trip_id} • Fine Seg. #{seg.segment_index}",
                "context_detail": f"Km dichiarati tappa/fine: {km_label} ({seg.origin} -> {seg.destination})",
            }

    # 2. Viaggi (ha priorità su start_photo_id / end_photo_id principali)
    trips = list(
        db.scalars(
            select(Trip).where(Trip.start_photo_id.in_(id_set) | Trip.end_photo_id.in_(id_set))
        )
    )
    for t in trips:
        v = vehicles.get(t.vehicle_id)
        if t.start_photo_id in id_set:
            ctx[t.start_photo_id] = {
                "entity_type": "trip_start",
                "vehicle_id": t.vehicle_id,
                "vehicle_name": v.name if v else f"#{t.vehicle_id}",
                "vehicle_plate": v.plate if v else "-",
                "context_title": f"Viaggio #{t.id} • Inizio",
                "context_detail": f"Km dichiarati inizio: {t.start_odometer} km",
            }
        if t.end_photo_id in id_set:
            km_label = f"{t.end_odometer} km" if t.end_odometer is not None else "in corso"
            ctx[t.end_photo_id] = {
                "entity_type": "trip_end",
                "vehicle_id": t.vehicle_id,
                "vehicle_name": v.name if v else f"#{t.vehicle_id}",
                "vehicle_plate": v.plate if v else "-",
                "context_title": f"Viaggio #{t.id} • Fine",
                "context_detail": f"Km dichiarati fine: {km_label}",
            }

    # 3. Rifornimenti (scontrini)
    for r in db.scalars(select(Refuel).where(Refuel.receipt_photo_id.in_(id_set))):
        if r.receipt_photo_id is None:
            continue
        v = vehicles.get(r.vehicle_id)
        kind_label = "Pieno" if r.refuel_type.value == "FULL" else "Parziale"
        ctx[r.receipt_photo_id] = {
            "entity_type": "refuel",
            "vehicle_id": r.vehicle_id,
            "vehicle_name": v.name if v else f"#{r.vehicle_id}",
            "vehicle_plate": v.plate if v else "-",
            "context_title": f"Rifornimento #{r.id} ({kind_label})",
            "context_detail": f"€ {r.amount_eur} • {r.liters} L • {r.odometer} km",
        }

    # 4. Segnalazioni guasti
    for iss in db.scalars(select(VehicleIssue).where(VehicleIssue.photo_id.in_(id_set))):
        if iss.photo_id is None:
            continue
        v = vehicles.get(iss.vehicle_id)
        ctx[iss.photo_id] = {
            "entity_type": "issue",
            "vehicle_id": iss.vehicle_id,
            "vehicle_name": v.name if v else f"#{iss.vehicle_id}",
            "vehicle_plate": v.plate if v else "-",
            "context_title": f"Segnalazione #{iss.id} ({iss.category.value})",
            "context_detail": iss.description[:140],
        }

    # 5. Documenti veicolo
    for doc in db.scalars(select(VehicleDocument).where(VehicleDocument.media_file_id.in_(id_set))):
        if doc.media_file_id is None:
            continue
        v = vehicles.get(doc.vehicle_id)
        exp = f" • Scad. {doc.expiry_date}" if doc.expiry_date else ""
        ctx[doc.media_file_id] = {
            "entity_type": "vehicle_document",
            "vehicle_id": doc.vehicle_id,
            "vehicle_name": v.name if v else f"#{doc.vehicle_id}",
            "vehicle_plate": v.plate if v else "-",
            "context_title": f"Documento: {doc.title}",
            "context_detail": f"{doc.doc_type}{exp}",
        }

    return ctx


def _serialize_media_item(media: MediaFile, users_map: dict[int, str], ctx_info: dict | None) -> dict:
    info = ctx_info or {}
    eff_type = info.get("entity_type") or media.entity_type or "other"
    return {
        "id": media.id,
        "url": f"/api/media/{media.id}",
        "uuid_filename": media.uuid_filename,
        "original_filename": media.original_filename,
        "mime_type": media.mime_type,
        "is_image": media.mime_type.startswith("image/"),
        "size_bytes": media.size_bytes,
        "width": media.width,
        "height": media.height,
        "created_at": media.created_at,
        "entity_type": eff_type,
        "category_label": CATEGORY_LABELS.get(eff_type, "Allegato"),
        "uploaded_by_id": media.uploaded_by_id,
        "uploaded_by_name": users_map.get(media.uploaded_by_id, "-") if media.uploaded_by_id else "-",
        "vehicle_id": info.get("vehicle_id"),
        "vehicle_name": info.get("vehicle_name"),
        "vehicle_plate": info.get("vehicle_plate"),
        "context_title": info.get("context_title") or media.original_filename,
        "context_detail": info.get("context_detail") or f"{round(media.size_bytes / 1024, 1)} KB",
        "review_status": media.review_status or "PENDING",
        "review_notes": media.review_notes,
        "reviewed_by_id": media.reviewed_by_id,
        "reviewed_by_name": users_map.get(media.reviewed_by_id) if media.reviewed_by_id else None,
        "reviewed_at": media.reviewed_at,
    }


@router.get("")
def list_media(
    entity_type: str | None = None,
    review_status: str | None = None,
    vehicle_id: int | None = None,
    include_chain: bool = True,
    uploaded_by_id: int | None = None,
    budget_id: int | None = None,
    only_images: bool = False,
    limit: int = 120,
    db: Session = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> dict:
    capped_limit = max(1, min(limit, 300))
    all_rows = list(db.scalars(select(MediaFile).order_by(MediaFile.created_at.desc(), MediaFile.id.desc())))
    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    ctx_map = _build_media_context_map(db, [m.id for m in all_rows])

    scoped_vids: set[int] | None = None
    scoped_media_ids: set[int] | None = None
    if budget_id is not None:
        scoped_vids = budget_engine.get_budget_vehicle_ids(db, budget_id)
        scoped_media_ids = set()
        for t in db.scalars(select(Trip)):
            if any(s.budget_id == budget_id for s in t.segments):
                if t.start_photo_id:
                    scoped_media_ids.add(t.start_photo_id)
                if t.end_photo_id:
                    scoped_media_ids.add(t.end_photo_id)
                for s in t.segments:
                    if s.budget_id == budget_id:
                        if s.start_photo_id:
                            scoped_media_ids.add(s.start_photo_id)
                        if s.end_photo_id:
                            scoped_media_ids.add(s.end_photo_id)
        for r in db.scalars(select(Refuel).where(Refuel.budget_id == budget_id)):
            if r.receipt_photo_id:
                scoped_media_ids.add(r.receipt_photo_id)

    workspace_rows: list[tuple[MediaFile, dict]] = []
    for m in all_rows:
        item = _serialize_media_item(m, users_map, ctx_map.get(m.id))
        if budget_id is not None:
            in_vid = scoped_vids is not None and item["vehicle_id"] in scoped_vids
            in_ref = scoped_media_ids is not None and m.id in scoped_media_ids
            if not (in_vid or in_ref):
                continue
        workspace_rows.append((m, item))

    counts = {
        "total": len(workspace_rows),
        "pending": sum(1 for m, _ in workspace_rows if (m.review_status or "PENDING") == "PENDING"),
        "verified": sum(1 for m, _ in workspace_rows if m.review_status == "VERIFIED"),
        "flagged": sum(1 for m, _ in workspace_rows if m.review_status == "FLAGGED"),
    }

    target_vids_set: set[int] | None = None
    if vehicle_id is not None:
        target_vids_set = set(
            rental_engine.get_vehicle_predecessor_chain_ids(db, vehicle_id)
            if include_chain
            else [vehicle_id]
        )

    items: list[dict] = []
    for _m, item in workspace_rows:
        if only_images and not item["is_image"]:
            continue
        if entity_type and item["entity_type"] != entity_type:
            continue
        if review_status and item["review_status"] != review_status:
            continue
        if target_vids_set is not None and item["vehicle_id"] not in target_vids_set:
            continue
        if uploaded_by_id is not None and item["uploaded_by_id"] != uploaded_by_id:
            continue
        items.append(item)
        if len(items) >= capped_limit:
            break

    return {"items": items, "counts": counts}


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
        "review_status": media.review_status,
    }


@router.patch("/{media_id}/review")
def review_media(
    media_id: int,
    payload: MediaReviewIn,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> dict:
    media = db.get(MediaFile, media_id)
    if not media:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Immagine o documento non trovato")

    before = {"review_status": media.review_status, "review_notes": media.review_notes}
    notes = payload.review_notes.strip() if payload.review_notes and payload.review_notes.strip() else None
    media.review_status = payload.review_status
    media.review_notes = notes
    media.reviewed_by_id = admin.id
    media.reviewed_at = now_rome()

    log_audit(
        db,
        user_id=admin.id,
        action="MEDIA_REVIEWED",
        entity_type="media_file",
        entity_id=media.id,
        before=before,
        after={"review_status": media.review_status, "review_notes": media.review_notes},
    )
    db.commit()
    db.refresh(media)

    users_map = {u.id: u.full_name for u in db.scalars(select(User))}
    ctx_map = _build_media_context_map(db, [media.id])
    return _serialize_media_item(media, users_map, ctx_map.get(media.id))


@router.get("/{media_id}")
def get_media(
    media_id: int,
    download: bool = False,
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
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{media_id}")
def delete_media(
    media_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    media = db.get(MediaFile, media_id)
    if not media:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Immagine o documento non trovato")
    if current_user.role.value != "admin" and media.uploaded_by_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Non autorizzato a eliminare questo file")

    snapshot = {
        "original_filename": media.original_filename,
        "entity_type": media.entity_type,
        "uploaded_by_id": media.uploaded_by_id,
    }

    # Scollega riferimenti FK su tutte le entità collegate
    for t in db.scalars(select(Trip).where((Trip.start_photo_id == media_id) | (Trip.end_photo_id == media_id))):
        if t.start_photo_id == media_id:
            t.start_photo_id = None
        if t.end_photo_id == media_id:
            t.end_photo_id = None
    for s in db.scalars(select(TripSegment).where((TripSegment.start_photo_id == media_id) | (TripSegment.end_photo_id == media_id))):
        if s.start_photo_id == media_id:
            s.start_photo_id = None
        if s.end_photo_id == media_id:
            s.end_photo_id = None
    for r in db.scalars(select(Refuel).where(Refuel.receipt_photo_id == media_id)):
        r.receipt_photo_id = None
    for iss in db.scalars(select(VehicleIssue).where(VehicleIssue.photo_id == media_id)):
        iss.photo_id = None
    for doc in db.scalars(select(VehicleDocument).where(VehicleDocument.media_file_id == media_id)):
        doc.media_file_id = None

    db.delete(media)
    log_audit(
        db,
        user_id=current_user.id,
        action="MEDIA_DELETED",
        entity_type="media_file",
        entity_id=media_id,
        before=snapshot,
    )
    db.commit()
    delete_media_file_from_disk(media)
    return {"id": media_id, "deleted": True}
