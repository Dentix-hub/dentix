"""Authenticated clinic archive, restore preview and durable operation APIs."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.auth import verify_password
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.services.tenant_archive import ArchiveError, configured_keys, encode_archive
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_import import GATE_NAMESPACE
from backend.services.tenant_archive_legacy import adapt_legacy_json
from backend.services.tenant_backup_config import archive_max_bytes, supported_archive_revisions
from backend.services.tenant_restore_coordinator import known_global_references
from backend.services.tenant_restore_preview import confirm_restore_preview, create_restore_preview
from backend.utils.audit_logger import log_admin_action

router = APIRouter(prefix='/settings/backup', tags=['Clinic backup'])
logger = logging.getLogger(__name__)

_MAX_COUNTER_VALUE = 2_147_483_647
_MAX_COUNTER_DIGITS = len(str(_MAX_COUNTER_VALUE))
_MAX_QUERY_PARAM_LENGTH = 64
_FILE_START_ALIASES = (
    'explicit_file_floor',
    'patient_file_start',
    'patient_file_number_start',
    'clinic_file_number_start',
    'file_number_start',
    'file_start',
)
_RECEIPT_START_ALIASES = (
    'explicit_receipt_floor',
    'receipt_number_start',
    'payment_receipt_number_start',
    'payment_receipt_start',
    'receipt_start',
)


def parse_restore_start_query(request: Request | None):
    if request is None:
        return (None, None)

    def _resolve(aliases, label):
        selected = None
        for alias in aliases:
            values = request.query_params.getlist(alias)
            if len(values) > 1:
                raise HTTPException(status_code=422, detail=f'{label} يجب أن يكون قيمة واحدة')
            if not values:
                continue
            raw = values[0]
            if not raw or len(raw) > _MAX_QUERY_PARAM_LENGTH or not raw.isascii() or not raw.isdigit():
                raise HTTPException(status_code=422, detail=f'{label} يجب أن يكون عددًا صحيحًا موجبًا')
            normalized = raw.lstrip('0')
            if not normalized or len(normalized) > _MAX_COUNTER_DIGITS:
                raise HTTPException(status_code=422, detail=f'{label} يجب أن يكون عددًا صحيحًا موجبًا')
            value = int(normalized)
            if value < 1 or value > _MAX_COUNTER_VALUE:
                raise HTTPException(status_code=422, detail=f'{label} يجب أن يكون عددًا صحيحًا موجبًا')
            if selected is not None and selected != value:
                raise HTTPException(status_code=422, detail=f'{label} يحتوي على قيم متعارضة')
            selected = value
        return selected

    return (
        _resolve(_FILE_START_ALIASES, 'بداية ترقيم ملفات المرضى'),
        _resolve(_RECEIPT_START_ALIASES, 'بداية ترقيم الإيصالات'),
    )


_parse_restore_start_query = parse_restore_start_query


def _clinic_admin(user):
    if user.role != 'admin' or not user.tenant_id or not user.is_active or user.is_deleted:
        raise HTTPException(status_code=403, detail='هذه العملية متاحة لمدير العيادة فقط')
    return user.tenant_id


def _archive_config():
    try:
        current_id, keys, installation = configured_keys()
        return current_id, keys, installation, archive_max_bytes()
    except ArchiveError as exc:
        raise HTTPException(status_code=503, detail='إعدادات النسخ الاحتياطي غير مكتملة') from exc


async def _revision(db):
    return (await db.execute(text('SELECT version_num FROM alembic_version'))).scalar_one()


class ConfirmRestore(BaseModel):
    operation_id: str = Field(min_length=1, max_length=36)
    confirmation: str = Field(min_length=1, max_length=100)
    archive_digest: str = Field(min_length=64, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    otp_code: str | None = Field(default=None, max_length=16, deprecated=True)  # Accepted for older clients; restore uses password confirmation.


@router.get('/image-operations')
async def image_operation_diagnostics(db: AsyncSession = Depends(get_async_db), user: models.User = Depends(require_permission(Permission.CLINIC_BACKUP_MANAGE))):
    from backend.services.image_backup_diagnostics import image_backup_diagnostics
    tenant_id = _clinic_admin(user)
    result = await image_backup_diagnostics(db, tenant_id)
    return Response(content=json.dumps(success_response(data=result)), media_type='application/json',
                    headers={'Cache-Control': 'private, no-store'})


@router.get('/archive')
async def download_clinic_archive(db: AsyncSession = Depends(get_async_db), user: models.User = Depends(require_permission(Permission.CLINIC_BACKUP_MANAGE))):
    tenant_id = _clinic_admin(user)
    key_id, keys, installation, limit = _archive_config()
    try:
        if db.bind.dialect.name == 'postgresql':
            await db.execute(text('SELECT pg_advisory_xact_lock(:namespace, :tenant)'),
                             {'namespace': GATE_NAMESPACE, 'tenant': tenant_id})
        payload = await export_clinic_archive_data(db, tenant_id)
        revision = await _revision(db)
        await db.commit()  # Release the database gate before encryption or download.
        archive = encode_archive(payload, tenant_id=tenant_id, installation_id=installation,
                                 schema_revision=revision, key_id=key_id, key=keys[key_id], max_bytes=limit)
    except ArchiveError as exc:
        await db.rollback()
        logger.warning(
            'Clinic archive export rejected for tenant %s: category=%s section=%s field=%s referenced_section=%s counts=%s',
            tenant_id, getattr(exc, 'category', None), getattr(exc, 'section', None),
            getattr(exc, 'field', None), getattr(exc, 'referenced_section', None), getattr(exc, 'counts', None),
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(content=archive, media_type='application/octet-stream', headers={
        'Content-Disposition': 'attachment; filename="dentix-clinic-backup.dentix"', 'Cache-Control': 'private, no-store',
    })


@router.post('/preview')
@limiter.limit('5/minute')
async def preview_clinic_restore(request: Request, db: AsyncSession = Depends(get_async_db), user: models.User = Depends(require_permission(Permission.CLINIC_BACKUP_MANAGE))):
    tenant_id = _clinic_admin(user)
    explicit_file_floor, explicit_receipt_floor = _parse_restore_start_query(request)
    key_id, keys, installation, limit = _archive_config()
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail='حجم النسخة الاحتياطية أكبر من الحد المسموح')
        raw.extend(chunk)
    raw = bytes(raw)
    revision = await _revision(db)
    try:
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json':
            try:
                source = json.loads(raw.decode('utf-8'))
            except (ValueError, UnicodeError) as exc:
                raise ArchiveError('ملف النسخة الاحتياطية القديم غير صالح') from exc
            payload = adapt_legacy_json(source, tenant_id=tenant_id)
            raw = encode_archive(payload, tenant_id=tenant_id, installation_id=installation,
                                 schema_revision=revision, key_id=key_id, key=keys[key_id], max_bytes=limit)
        external_ids = await known_global_references(db)
        operation, confirmation, header, counts, mapping = await create_restore_preview(
            db, tenant_id=tenant_id, actor_id=user.id, archive=raw, installation_id=installation,
            keys=keys, supported_revisions=supported_archive_revisions(revision), external_ids=external_ids, max_bytes=limit,
            explicit_file_floor=explicit_file_floor, explicit_receipt_floor=explicit_receipt_floor,
        )
        # Metadata from the original payload is authenticated inside the file.
        from backend.services.tenant_archive import decode_archive
        _, decoded = decode_archive(raw, tenant_id=tenant_id, installation_id=installation, keys=keys, max_bytes=limit)
        from backend.services.tenant_archive_adapters import adapt_archive_version
        from backend.services.tenant_archive_availability import attachment_availability
        decoded = adapt_archive_version(decoded, header.get('schema_revision'))
        missing_sections = list(decoded.get('missing_sections', []))
        section_statuses = {
            name: ('unknown_missing' if name in missing_sections else 'present')
            for name in counts
        }
        availability = await attachment_availability(db, tenant_id=tenant_id, rows=decoded['data']['attachments'])
        return success_response(data={
            'operation_id': operation.id, 'confirmation': confirmation, 'archive_digest': operation.archive_digest,
            'backup_date': header['created_at'], 'schema_revision': header['schema_revision'], 'counts': counts,
            'legacy_unverified': bool(decoded.get('legacy_unverified')), 'missing_sections': missing_sections,
            'section_statuses': section_statuses,
            'explicit_file_floor': explicit_file_floor, 'explicit_receipt_floor': explicit_receipt_floor,
            'staff_mapping': [{'name': row.get('full_name') or row.get('username'), 'existing_user_id': mapping[row['id']]} for row in decoded['data']['staff_references']],
            'attachment_availability': availability, 'expires_at': operation.expires_at.isoformat(),
        })
    except ArchiveError as exc:
        await db.rollback()
        logger.warning(
            'Clinic restore preview rejected for tenant %s: category=%s section=%s field=%s referenced_section=%s counts=%s',
            tenant_id, getattr(exc, 'category', None), getattr(exc, 'section', None),
            getattr(exc, 'field', None), getattr(exc, 'referenced_section', None), getattr(exc, 'counts', None),
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        await db.rollback()
        logger.error('Clinic restore preview failed for tenant %s', tenant_id)
        raise HTTPException(status_code=400, detail='تعذرت معاينة النسخة الاحتياطية. لم يتم تغيير بياناتك.') from None


@router.post('/confirm')
@limiter.limit('5/minute')
async def confirm_clinic_restore(request: Request, payload: ConfirmRestore, db: AsyncSession = Depends(get_async_db), user: models.User = Depends(require_permission(Permission.CLINIC_BACKUP_MANAGE))):
    tenant_id = _clinic_admin(user)
    if not user.hashed_password or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=403, detail='كلمة المرور الحالية غير صحيحة')
    try:
        log_admin_action(db, user, action='restore_confirmed', entity_type='tenant_backup', tenant_id=tenant_id)
        operation = await confirm_restore_preview(db, tenant_id=tenant_id, actor_id=user.id,
                                                  operation_id=payload.operation_id, confirmation=payload.confirmation,
                                                  archive_digest=payload.archive_digest)
        return success_response(data={'operation_id': operation.id, 'status': operation.status})
    except ArchiveError as exc:
        await db.rollback()
        logger.warning(
            'Clinic restore confirm rejected for tenant %s: category=%s section=%s field=%s referenced_section=%s counts=%s',
            tenant_id, getattr(exc, 'category', None), getattr(exc, 'section', None),
            getattr(exc, 'field', None), getattr(exc, 'referenced_section', None), getattr(exc, 'counts', None),
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get('/operations/{operation_id}')
async def clinic_restore_status(operation_id: str, db: AsyncSession = Depends(get_async_db), user: models.User = Depends(require_permission(Permission.CLINIC_BACKUP_MANAGE))):
    tenant_id = _clinic_admin(user)
    operation = (await db.execute(select(models.TenantDataOperation).where(
        models.TenantDataOperation.tenant_id == tenant_id, models.TenantDataOperation.id == operation_id,
        models.TenantDataOperation.actor_id == user.id,
    ))).scalar_one_or_none()
    if operation is None:
        raise HTTPException(status_code=404, detail='عملية الاستعادة غير موجودة')
    errors = {'archive_data': 'تعذر تجهيز النسخة بسبب مرجع أو قيمة غير صالحة في بيانات العيادة؛ راجع تفاصيل تحميل النسخة المشفرة',
              'configuration': 'تعذر تجهيز النسخة؛ تحقق من إعدادات النسخ أو تفاصيل تحميل النسخة المشفرة',
              'quota': 'مساحة Google Drive غير كافية', 'reconnect': 'يرجى إعادة ربط Google Drive',
              'rate_limit': 'طلبات Google Drive كثيرة، يرجى المحاولة لاحقًا',
              'transient': 'Google Drive غير متاح مؤقتًا', 'permission': 'تعذر الوصول إلى Google Drive',
              'connection_changed': 'تغير اتصال Google أثناء العملية'}
    return success_response(data={'operation_id': operation.id, 'status': operation.status,
                                  'message': errors.get(operation.error_code),
                                  'completed_at': operation.completed_at.isoformat() if operation.completed_at else None})
