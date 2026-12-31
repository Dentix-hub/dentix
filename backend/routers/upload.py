"""File Upload Router — Secure file upload and retrieval endpoints."""

import logging
import os
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import crud, models, schemas
from .auth import get_async_db
from backend.core.permissions import Permission, require_permission
from backend.services.file_service import get_file_path, save_file_locally, validate_file
from backend.services.visibility_service import get_visibility_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/upload", tags=["Uploads"])


def _build_content_disposition(filename: str | None, media_type: str) -> str:
    """Build a safe ASCII + RFC 5987 Content-Disposition header for original downloads."""
    raw = os.path.basename((filename or "").replace("\\", "/"))
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127 and ch not in {'"', ";"})
    cleaned = cleaned.strip() or "attachment"
    ascii_fallback = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in cleaned).strip(" .")
    if not ascii_fallback or not any(ch.isalnum() for ch in ascii_fallback):
        ext = os.path.splitext(cleaned)[1]
        safe_ext = "".join(ch for ch in ext if ch.isascii() and (ch.isalnum() or ch == "."))
        ascii_fallback = f"attachment{safe_ext}"
    disposition = "inline" if (media_type.startswith("image/") or media_type == "application/pdf") else "attachment"
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quote(cleaned, safe="")}'


def _require_durable_uploads() -> bool:
    """Return True when non-durable local disk fallback must be refused (PR-04 / T-013)."""
    return (
        os.getenv("REQUIRE_DURABLE_UPLOADS", "").strip().lower() in {"1", "true", "yes"}
        or os.getenv("ENVIRONMENT", "").strip().lower() == "production"
    )


def _store_attachment_content(
    *,
    file: UploadFile,
    safe_filename: str,
    tenant_id: int,
) -> str:
    """Persist one validated upload, refusing silent non-durable fallback when required."""
    if _require_durable_uploads():
        raise HTTPException(
            status_code=503,
            detail={
                "code": "google_drive_storage_required",
                "message": "يرجى ربط Google Drive للعيادة قبل رفع الملفات؛ التخزين المحلي غير متاح في بيئة الإنتاج.",
            },
        )

    logger.warning("Using tenant-scoped local storage (non-production, durable uploads not required)")
    return save_file_locally(
        file=file,
        safe_filename=safe_filename,
        tenant_id=tenant_id,
    )


async def _authorize_attachment_file_access(
    db: AsyncSession,
    current_user: schemas.User,
    file_path: str,
):
    """Resolve a persisted attachment and enforce patient-level visibility.

    Tenant membership alone is not sufficient for doctor-scoped clinics: two
    patients in the same tenant can have different visibility. Requiring a DB
    attachment record also prevents the authenticated file endpoint from being
    used as a generic tenant-directory file server.
    """
    stmt = (
        select(models.Attachment)
        .join(models.Patient, models.Attachment.patient_id == models.Patient.id)
        .where(
            models.Attachment.file_path == file_path,
            models.Patient.is_deleted == False,  # noqa: E712
        )
    )
    if current_user.role != "super_admin":
        stmt = stmt.where(models.Patient.tenant_id == current_user.tenant_id)

    attachment = (await db.execute(stmt)).scalars().first()
    if not attachment:
        raise HTTPException(status_code=404, detail="Attachment not found")

    if current_user.role != "super_admin":
        visibility = get_visibility_service(db, current_user, current_user.tenant_id)
        if not await visibility.can_view_patient(attachment.patient_id):
            raise HTTPException(status_code=404, detail="Attachment not found")

    return attachment


@router.post("", response_model=schemas.Attachment)
async def upload_file(
    patient_id: int,
    file: UploadFile = File(...),
    note: str = Query(None),
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    accept_language: str | None = Header(None, alias="Accept-Language"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_UPDATE)),
):
    visibility = get_visibility_service(db, current_user, current_user.tenant_id)
    if not await visibility.can_view_patient(patient_id):
        raise HTTPException(status_code=404, detail="Patient not found")
    patient = await crud.get_patient(db, patient_id, current_user.tenant_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    safe_filename, validated_content_type = validate_file(file, language=accept_language)
    tenant = (await db.execute(select(models.Tenant).where(models.Tenant.id == current_user.tenant_id))).scalar_one()
    if tenant.google_connection_status in {"connected", "needs_reconnect"}:
        from backend.services.clinic_drive_provider import DriveFailure
        from backend.services.drive_image_operations import stage_document_upload, stage_image_upload
        from backend.services.drive_image_processing import ImageValidationError
        import uuid
        is_image = validated_content_type.startswith("image/")
        if tenant.google_connection_status != "connected":
            raise HTTPException(
                status_code=400,
                detail="يرجى إعادة ربط Google Drive قبل رفع الصورة" if is_image else "يرجى إعادة ربط Google Drive قبل رفع الملف",
            )
        try:
            file.file.seek(0)
            content = file.file.read()
            stage_fn = stage_image_upload if is_image else stage_document_upload
            return await stage_fn(
                db,
                tenant=tenant,
                user=current_user,
                patient_id=patient_id,
                filename=file.filename,
                mime=validated_content_type,
                note=note,
                content=content,
                request_key=idempotency_key or str(uuid.uuid4()),
            )
        except DriveFailure as exc:
            await db.rollback()
            status_code = 400 if exc.category == "reconnect" else 422
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        except (ValueError, ImageValidationError) as exc:
            await db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    file_path_db = _store_attachment_content(
        file=file,
        safe_filename=safe_filename,
        tenant_id=current_user.tenant_id,
    )

    attachment_create = schemas.AttachmentCreate(
        patient_id=patient_id,
        filename=file.filename,
        file_path=file_path_db,
        file_type=validated_content_type,
        note=note,
    )
    return await crud.create_attachment(db, attachment_create, current_user.tenant_id)


@router.get("/file/{file_path:path}")
async def serve_file(
    file_path: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_VIEW)),
):
    if file_path.startswith("http"):
        raise HTTPException(status_code=400, detail="External URLs should be accessed directly")

    await _authorize_attachment_file_access(db, current_user, file_path)
    resolved_path = get_file_path(file_path)
    return FileResponse(path=str(resolved_path), filename=resolved_path.name)


@router.get('/drive/{storage_uuid}/content')
async def serve_drive_image(
    storage_uuid: str,
    request: Request,
    variant: str = Query('original', pattern='^(original|thumbnail)$'),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PATIENT_VIEW)),
):
    """Authorize before cache access, conditionals, ranges and remote reads."""
    import os
    import re
    from fastapi.responses import Response
    from backend.core.permissions import resolve_user_permissions
    from backend.services.clinic_drive_provider import ClinicDriveProvider, DriveFailure
    from backend.services.clinic_google_connection import drive_io, mark_needs_reconnect
    from backend.services.drive_image_cache import image_cache
    from backend.services.file_service import MAX_FILE_SIZE_BYTES

    async def authorize():
        attachment = (await db.execute(select(models.Attachment).join(
            models.Patient, models.Attachment.patient_id == models.Patient.id,
        ).where(
            models.Attachment.storage_uuid == storage_uuid,
            models.Attachment.tenant_id == current_user.tenant_id,
            models.Attachment.storage_provider == 'google_drive',
            models.Attachment.storage_status == 'ready',
            models.Patient.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted.is_(False),
        ).execution_options(populate_existing=True))).scalars().first()
        if not attachment:
            raise HTTPException(status_code=404, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
        user = (await db.execute(select(models.User).where(
            models.User.id == current_user.id, models.User.tenant_id == current_user.tenant_id,
        ).execution_options(populate_existing=True))).scalar_one_or_none()
        if not user or not user.is_active or user.is_deleted or Permission.PATIENT_VIEW not in resolve_user_permissions(user) or not await get_visibility_service(db, user, user.tenant_id).can_view_patient(attachment.patient_id):
            raise HTTPException(status_code=404, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
        tenant = (await db.execute(select(models.Tenant).where(
            models.Tenant.id == current_user.tenant_id,
        ).execution_options(populate_existing=True))).scalar_one()
        if tenant.google_connection_status != 'connected' or not tenant.google_refresh_token or not tenant.google_image_folder_id or tenant.google_account_sub != attachment.google_account_sub:
            raise HTTPException(status_code=503, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
        return attachment, tenant

    attachment, tenant = await authorize()
    generation = tenant.google_connection_generation
    file_id = attachment.drive_original_id if variant == 'original' else attachment.drive_thumbnail_id
    digest = attachment.original_sha256 if variant == 'original' else attachment.thumbnail_sha256
    if not file_id or not digest:
        raise HTTPException(status_code=404, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
    etag = f'"{digest}"'
    headers = {'Cache-Control': 'private, no-store', 'ETag': etag, 'Accept-Ranges': 'bytes', 'X-Content-Type-Options': 'nosniff'}
    if variant == 'original':
        headers['Content-Disposition'] = _build_content_disposition(attachment.filename, attachment.file_type)
    if request.headers.get('if-none-match') == etag:
        return Response(status_code=304, headers=headers)
    refresh, folder, tenant_id = tenant.google_refresh_token, tenant.google_image_folder_id, tenant.id
    installation = os.getenv('DENTIX_INSTALLATION_ID', '').strip()
    if not installation:
        raise HTTPException(status_code=503, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
    key = (tenant_id, storage_uuid, digest, variant, generation)
    await db.commit()
    async def load():
        provider = await drive_io(ClinicDriveProvider, refresh)
        return await drive_io(provider.download_image, file_id=file_id, folder_id=folder, tenant_id=tenant_id,
                              installation_id=installation, storage_uuid=storage_uuid, variant=variant,
                              digest=digest, max_bytes=MAX_FILE_SIZE_BYTES if variant == 'original' else 8 * 1024 * 1024)
    try:
        content = await image_cache.get_or_load(key, load)
    except DriveFailure as exc:
        if exc.category == 'reconnect':
            await mark_needs_reconnect(db, tenant_id=tenant_id, generation=generation)
        raise HTTPException(status_code=503, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف') from None
    except Exception:
        raise HTTPException(status_code=503, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف') from None
    attachment, tenant = await authorize()
    if tenant.google_connection_generation != generation or (attachment.original_sha256 if variant == 'original' else attachment.thumbnail_sha256) != digest:
        raise HTTPException(status_code=503, detail='الصورة غير متاحة حاليًا، تأكد من ربط جوجل درايف')
    status = 200
    range_header = request.headers.get('range')
    if range_header:
        match = re.fullmatch(r'bytes=(\d*)-(\d*)', range_header.strip())
        if not match or not any(match.groups()):
            return Response(status_code=416, headers={**headers, 'Content-Range': f'bytes */{len(content)}'})
        first, last = match.groups()
        if first:
            start, end = int(first), min(int(last), len(content) - 1) if last else len(content) - 1
        else:
            suffix = int(last)
            start, end = max(0, len(content) - suffix), len(content) - 1
        if start > end or start >= len(content):
            return Response(status_code=416, headers={**headers, 'Content-Range': f'bytes */{len(content)}'})
        headers['Content-Range'] = f'bytes {start}-{end}/{len(content)}'
        content = content[start:end + 1]
        status = 206
    image_cache.record_outbound(len(content))
    return Response(content=content, status_code=status, media_type=attachment.file_type if variant == 'original' else 'image/jpeg', headers=headers)


@router.get('/drive/{storage_uuid}/status')
async def drive_image_status(storage_uuid: str, db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.PATIENT_VIEW))):
    attachment = (await db.execute(select(models.Attachment).where(
        models.Attachment.tenant_id == current_user.tenant_id,
        models.Attachment.storage_uuid == storage_uuid,
        models.Attachment.storage_provider == 'google_drive',
    ))).scalar_one_or_none()
    if not attachment or not await get_visibility_service(db, current_user, current_user.tenant_id).can_view_patient(attachment.patient_id):
        raise HTTPException(status_code=404, detail='الصورة غير متاحة')
    operation = (await db.execute(select(models.TenantDataOperation).where(
        models.TenantDataOperation.tenant_id == current_user.tenant_id,
        models.TenantDataOperation.id == storage_uuid,
        models.TenantDataOperation.kind == 'drive_image_upload',
    ))).scalar_one_or_none()
    messages = {'quota': 'مساحة Google Drive غير كافية', 'reconnect': 'يرجى إعادة ربط Google Drive',
                'rate_limit': 'طلبات Google Drive كثيرة، يرجى المحاولة لاحقًا',
                'transient': 'Google Drive غير متاح مؤقتًا',
                'permission': 'تعذر الوصول إلى ملف Google Drive',
                'cancelled': 'تم إلغاء عملية الرفع'}
    from backend.core.response import success_response
    return success_response(data={'status': attachment.storage_status,
                                  'message': messages.get(operation.error_code) if operation else None})
