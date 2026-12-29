"""Execute a confirmed clinic restore with durable success/failure status."""
import base64
import binascii
import hashlib
import hmac
from datetime import datetime, timezone

from sqlalchemy import select, text

from backend import models
from backend.services.tenant_archive import ArchiveError, decode_archive
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_legacy import missing_legacy_sections
from backend.services.tenant_archive_import import GATE_NAMESPACE, replace_clinic_business_data
from backend.services.tenant_archive_registry import (
    archive_counts_match,
    validate_archive_compatibility,
)
from backend.services.tenant_restore_preview import restore_number_starts_from_request_key


async def known_global_references(db):
    """Resolve shared references from this installation, never from an archive."""
    category_query = select(models.MaterialCategory.id).where(
        models.MaterialCategory.tenant_id.is_(None)
    )
    procedure_query = select(models.Procedure.id).where(
        models.Procedure.tenant_id.is_(None)
    )
    if db.bind.dialect.name == 'postgresql':
        # Tenant RLS hides NULL-owner catalogue rows from a tenant-bound session
        # unless the SELECT policy exposes them. Use the existing isolated
        # catalog connection only for this explicit global-ID allowlist; never
        # include clinic-owned rows or use the archive to authorize IDs.
        async with db.bypass_rls() as catalog_db:
            categories = (await catalog_db.execute(category_query)).scalars().all()
            procedures = (await catalog_db.execute(procedure_query)).scalars().all()
    else:
        categories = (await db.execute(category_query)).scalars().all()
        procedures = (await db.execute(procedure_query)).scalars().all()
    return {'material_categories': set(categories), 'procedures': set(procedures)}


async def _execute_confirmed_restore(
    tx_db,
    *,
    tenant_id,
    operation_id,
    installation_id,
    keys,
    supported_revisions,
    max_bytes,
    external_ids,
):
    operation = (await tx_db.execute(select(models.TenantDataOperation).where(
        models.TenantDataOperation.tenant_id == tenant_id,
        models.TenantDataOperation.id == operation_id,
    ).with_for_update())).scalar_one_or_none()
    if operation is None or operation.kind != 'restore' or operation.status != 'confirmed' or not operation.encrypted_payload:
        raise ArchiveError('عملية الاستعادة غير صالحة أو سبق تنفيذها')
    expires = operation.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= datetime.now(timezone.utc):
        raise ArchiveError('انتهت صلاحية عملية الاستعادة')
    explicit_file_floor, explicit_receipt_floor = restore_number_starts_from_request_key(
        operation.request_key, operation_id=operation.id
    )
    if len(operation.encrypted_payload) > ((max_bytes + 2) // 3) * 4:
        raise ArchiveError('حجم النسخة الاحتياطية أكبر من الحد المسموح')
    try:
        archive = base64.b64decode(operation.encrypted_payload, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ArchiveError('ملف النسخة الاحتياطية غير صالح') from exc
    if not hmac.compare_digest(hashlib.sha256(archive).hexdigest(), operation.archive_digest):
        raise ArchiveError('ملف الاستعادة لا يطابق الملف الذي تمت معاينته')
    header, payload = decode_archive(archive, tenant_id=tenant_id, installation_id=installation_id, keys=keys, max_bytes=max_bytes)
    if header.get('schema_revision') not in supported_revisions:
        raise ArchiveError('إصدار قاعدة بيانات النسخة الاحتياطية غير مدعوم')
    payload = adapt_archive_version(payload, header.get('schema_revision'))
    missing = missing_legacy_sections(payload)
    data, staff = await validate_archive_compatibility(
        tx_db, payload, tenant_id=tenant_id, external_ids=external_ids,
    )
    if not archive_counts_match(header.get('counts'), data, missing_sections=missing):
        raise ArchiveError('أعداد سجلات النسخة الاحتياطية غير متطابقة')
    # Level-0 exclusive restore gate BEFORE assistant context detach so restore
    # and AI/financial callers strictly agree on GATE_NAMESPACE -> entity order.
    if tx_db.bind.dialect.name == 'postgresql':
        await tx_db.execute(
            text('SELECT pg_advisory_xact_lock(:namespace, :tenant)'),
            {'namespace': GATE_NAMESPACE, 'tenant': tenant_id},
        )
    # T037: clinic-archive barrier. Assistant state is excluded from the
    # payload, but live nullable references to archived patients/care
    # sessions must be detached before business rows are replaced. This is
    # tenant-scoped and never deletes assistant content or counters.
    from backend.services.assistant_restore_barrier import (
        detach_assistant_context_for_clinic_restore,
    )
    await detach_assistant_context_for_clinic_restore(tx_db, tenant_id=tenant_id)
    counts, mapping = await replace_clinic_business_data(
        tx_db,
        tenant_id=tenant_id,
        data=data,
        staff_mapping=staff,
        external_ids=external_ids,
        missing_sections=missing,
        clinic_settings=payload.get('clinic_settings'),
        archived_counter_floors=payload.get('counter_floors'),
        explicit_file_floor=explicit_file_floor,
        explicit_receipt_floor=explicit_receipt_floor,
    )
    operation.status = 'completed'
    operation.encrypted_payload = None
    operation.completed_at = datetime.now(timezone.utc)
    await tx_db.commit()
    return counts, mapping


async def run_confirmed_restore(db, *, tenant_id, operation_id, installation_id, keys, supported_revisions, max_bytes):
    """Restore atomically; record failure only after the business rollback."""
    try:
        external_ids = await known_global_references(db)
        # Keep the entire replace + assistant detach + operation completion inside
        # ONE physical atomic transaction. On PostgreSQL we use bypass_rls() so
        # append-only FORCE RLS tables (e.g. medical_alert_confirmations) can be
        # deleted/re-inserted without relaxing runtime RLS, and we commit THAT
        # session so restored rows can never be silently dropped.
        if db.bind.dialect.name == 'postgresql' and hasattr(db, 'bypass_rls'):
            async with db.bypass_rls() as restore_db:
                try:
                    counts, mapping = await _execute_confirmed_restore(
                        restore_db,
                        tenant_id=tenant_id,
                        operation_id=operation_id,
                        installation_id=installation_id,
                        keys=keys,
                        supported_revisions=supported_revisions,
                        max_bytes=max_bytes,
                        external_ids=external_ids,
                    )
                except Exception:
                    await restore_db.rollback()
                    raise
            # Refresh caller's identity map so subsequent queries on `db` see
            # the committed restore outcome and replaced rows immediately.
            db.expire_all()
        else:
            counts, mapping = await _execute_confirmed_restore(
                db,
                tenant_id=tenant_id,
                operation_id=operation_id,
                installation_id=installation_id,
                keys=keys,
                supported_revisions=supported_revisions,
                max_bytes=max_bytes,
                external_ids=external_ids,
            )
        from backend.services.drive_image_cache import image_cache
        from backend.cache import invalidate_cache
        from backend.services.cache_service import invalidate_dashboard_cache
        image_cache.invalidate(tenant_id=tenant_id)
        invalidate_dashboard_cache(tenant_id)
        invalidate_cache(f"tenant:{tenant_id}")
        return counts, mapping
    except Exception:
        await db.rollback()
        # A concurrent or invalid request must not overwrite an existing outcome.
        operation = (await db.execute(select(models.TenantDataOperation).where(
            models.TenantDataOperation.tenant_id == tenant_id,
            models.TenantDataOperation.id == operation_id,
        ).with_for_update())).scalar_one_or_none()
        if operation is not None and operation.status == 'confirmed':
            operation.status = 'failed'
            operation.error_code = 'restore_failed'
            operation.completed_at = datetime.now(timezone.utc)
            operation.encrypted_payload = None
            await db.commit()
        else:
            await db.rollback()
        raise
