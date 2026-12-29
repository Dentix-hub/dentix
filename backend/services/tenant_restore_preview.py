"""Validate a clinic archive and bind a one-use restore confirmation."""
import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend import models
from backend.services.tenant_archive import ArchiveError, decode_archive
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_registry import (
    archive_counts_match,
    validate_archive_compatibility,
)

_RESTORE_START_KEY_PREFIX = 'restore-start:v1:'
_MAX_COUNTER_VALUE = 2_147_483_647


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _confirmation_digest(confirmation, request_key):
    material = confirmation.encode('utf-8')
    if request_key is not None:
        material += b'\0' + request_key.encode('utf-8')
    return _digest(material)


def _validate_restore_start(value, *, field):
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > _MAX_COUNTER_VALUE
    ):
        raise ArchiveError(f'{field} يجب أن يكون عددًا صحيحًا موجبًا')
    return value


def _encode_restore_number_starts(operation_id, file_start, receipt_start):
    if file_start is None and receipt_start is None:
        return None
    return (
        f'{_RESTORE_START_KEY_PREFIX}{operation_id}:'
        f'{file_start or 0}:{receipt_start or 0}'
    )


def restore_number_starts_from_request_key(request_key, *, operation_id=None):
    """Decode previewed START numbers persisted in the operation request key."""
    if request_key is None:
        return 0, 0
    if not isinstance(request_key, str) or not request_key.startswith(_RESTORE_START_KEY_PREFIX):
        raise ArchiveError('بيانات بداية الترقيم المرتبطة بالمعاينة غير صالحة')
    parts = request_key[len(_RESTORE_START_KEY_PREFIX):].split(':')
    if len(parts) != 3:
        raise ArchiveError('بيانات بداية الترقيم المرتبطة بالمعاينة غير صالحة')
    stored_operation_id, file_raw, receipt_raw = parts
    if operation_id is not None and stored_operation_id != str(operation_id):
        raise ArchiveError('بيانات بداية الترقيم لا تطابق عملية المعاينة')
    values = []
    for raw in (file_raw, receipt_raw):
        if not raw or not raw.isascii() or not raw.isdigit():
            raise ArchiveError('بيانات بداية الترقيم المرتبطة بالمعاينة غير صالحة')
        value = int(raw)
        if value > _MAX_COUNTER_VALUE:
            raise ArchiveError('بيانات بداية الترقيم المرتبطة بالمعاينة غير صالحة')
        values.append(value)
    return values[0], values[1]


def _now():
    return datetime.now(timezone.utc)


async def create_restore_preview(
    db,
    *,
    tenant_id,
    actor_id,
    archive,
    installation_id,
    keys,
    supported_revisions,
    external_ids=None,
    max_bytes,
    explicit_file_floor=None,
    explicit_receipt_floor=None,
):
    explicit_file_start = _validate_restore_start(
        explicit_file_floor, field='بداية ترقيم ملفات المرضى'
    )
    explicit_receipt_start = _validate_restore_start(
        explicit_receipt_floor, field='بداية ترقيم الإيصالات'
    )
    header, payload = decode_archive(archive, tenant_id=tenant_id, installation_id=installation_id, keys=keys, max_bytes=max_bytes)
    if header.get('schema_revision') not in supported_revisions:
        raise ArchiveError('إصدار قاعدة بيانات النسخة الاحتياطية غير مدعوم')
    payload = adapt_archive_version(payload, header.get('schema_revision'))
    from backend.services.tenant_archive_legacy import missing_legacy_sections
    missing = missing_legacy_sections(payload)
    data, staff_mapping = await validate_archive_compatibility(
        db, payload, tenant_id=tenant_id, external_ids=external_ids,
    )
    counts = {name: len(rows) for name, rows in data.items()}
    if not archive_counts_match(header.get('counts'), data, missing_sections=missing):
        raise ArchiveError('أعداد سجلات النسخة الاحتياطية غير متطابقة')
    # The envelope itself is authenticated ciphertext, never plaintext JSON.
    confirmation = secrets.token_urlsafe(32)
    operation_id = str(uuid.uuid4())
    request_key = _encode_restore_number_starts(
        operation_id, explicit_file_start, explicit_receipt_start
    )
    now = _now()
    operation = models.TenantDataOperation(
        id=operation_id, tenant_id=tenant_id, actor_id=actor_id,
        kind='restore', status='previewed', archive_digest=_digest(archive),
        confirmation_digest=_confirmation_digest(confirmation, request_key),
        request_key=request_key,
        encrypted_payload=base64.b64encode(archive).decode('ascii'),
        created_at=now, expires_at=now + timedelta(minutes=10),
    )
    db.add(operation)
    await db.commit()
    return operation, confirmation, header, counts, staff_mapping


async def confirm_restore_preview(db, *, tenant_id, actor_id, operation_id, confirmation, archive_digest):
    operation = (await db.execute(select(models.TenantDataOperation).where(
        models.TenantDataOperation.id == operation_id,
        models.TenantDataOperation.tenant_id == tenant_id,
        models.TenantDataOperation.actor_id == actor_id,
    ).with_for_update())).scalar_one_or_none()
    if operation is None or operation.kind != 'restore' or operation.status != 'previewed':
        raise ArchiveError('تأكيد الاستعادة غير صالح أو سبق استخدامه')
    expires = operation.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= _now():
        raise ArchiveError('انتهت صلاحية تأكيد الاستعادة')
    if not isinstance(confirmation, str) or not hmac.compare_digest(
        operation.confirmation_digest,
        _confirmation_digest(confirmation, operation.request_key),
    ):
        raise ArchiveError('تأكيد الاستعادة غير صالح أو سبق استخدامه')
    restore_number_starts_from_request_key(
        operation.request_key, operation_id=operation.id
    )
    if not isinstance(archive_digest, str) or not hmac.compare_digest(operation.archive_digest, archive_digest):
        raise ArchiveError('ملف الاستعادة لا يطابق الملف الذي تمت معاينته')
    operation.status = 'confirmed'
    # Keep confirmed ciphertext long enough for outbox lease recovery.
    operation.expires_at = _now() + timedelta(hours=2)
    from backend.services.event_service import event_service
    event_service.emit_event(db, event_type='tenant.restore.confirmed', aggregate_type='tenant_data_operation',
                             aggregate_id=operation.id, payload={}, tenant_id=tenant_id)
    await db.commit()
    return operation


async def expire_restore_previews(db, *, tenant_id):
    """Remove expired encrypted input without exposing its contents."""
    from sqlalchemy import update
    stmt = (update(models.TenantDataOperation).where(
        models.TenantDataOperation.tenant_id == tenant_id,
        models.TenantDataOperation.kind == 'restore',
        models.TenantDataOperation.status.in_(['previewed', 'confirmed']),
        models.TenantDataOperation.expires_at <= _now(),
    ).values(status='expired', encrypted_payload=None, completed_at=_now()))
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount
