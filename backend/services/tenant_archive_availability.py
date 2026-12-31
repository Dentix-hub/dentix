"""Report whether backed-up attachment references are currently reachable."""
import os
from pathlib import Path

from sqlalchemy import select

from backend import models
from backend.services.clinic_drive_provider import ClinicDriveProvider, DriveFailure
from backend.services.clinic_google_connection import drive_io
from backend.services.file_service import _get_upload_root
from backend.services.tenant_archive_attachments import drive_attachment_requires_thumbnail


async def attachment_availability(db, *, tenant_id, rows):
    tenant = (await db.execute(select(models.Tenant).where(models.Tenant.id == tenant_id))).scalar_one()
    refresh, folder, sub = tenant.google_refresh_token, tenant.google_image_folder_id, tenant.google_account_sub
    connected = tenant.google_connection_status == 'connected' and bool(refresh and folder)
    await db.commit()
    missing = 0
    unverified = 0
    available = 0
    diag_counts = {}
    drive_rows = []
    root = _get_upload_root().resolve()

    def _record_diag(provider: str, reason: str) -> None:
        key = (provider, reason)
        diag_counts[key] = diag_counts.get(key, 0) + 1

    for row in rows:
        if row.get('storage_provider') == 'google_drive':
            if row.get('storage_status') != 'ready':
                missing += 1
                _record_diag('google_drive', 'storage_not_ready')
            elif not connected or row.get('google_account_sub') != sub:
                missing += 1
                _record_diag('google_drive', 'account_disconnected_or_mismatch')
            else:
                drive_rows.append(row)
        elif row.get('file_path', '').startswith('https://'):
            unverified += 1
            _record_diag('cloud_url', 'remote_object_unverified')
        else:
            path = (root / row['file_path']).resolve()
            if not path.is_relative_to(root / f'tenant_{tenant_id}'):
                missing += 1
                _record_diag('legacy_local', 'invalid_tenant_path')
            elif not path.is_file():
                missing += 1
                _record_diag('legacy_local', 'missing_local_object')
            else:
                available += 1

    def _build_result():
        return {
            'total': len(rows),
            'available': available,
            'missing': missing,
            'unverified': unverified,
            'diagnostics': [
                {'storage_provider': provider, 'reason': reason, 'count': count}
                for (provider, reason), count in sorted(diag_counts.items())
            ],
        }

    if not drive_rows:
        return _build_result()
    installation = os.getenv('DENTIX_INSTALLATION_ID', '').strip()
    try:
        provider = await drive_io(ClinicDriveProvider, refresh)
        metadata = {}
        page = None
        while True:
            items, page = await drive_io(provider.list_images, folder_id=folder, tenant_id=tenant_id, installation_id=installation, page_token=page)
            metadata.update({item['id']: item for item in items})
            if not page:
                break
        for row in drive_rows:
            original = metadata.get(row.get('drive_original_id'))
            thumbnail = metadata.get(row.get('drive_thumbnail_id'))
            def matches(item, variant, digest):
                props = item.get('appProperties', {}) if item else {}
                return bool(item and props.get('dentix_storage') == row.get('storage_uuid')
                            and props.get('dentix_variant') == variant
                            and props.get('dentix_sha256') == digest and item.get('sha256Checksum') == digest)
            needs_thumbnail = drive_attachment_requires_thumbnail(row)
            if not matches(original, 'original', row.get('original_sha256')) or (
                needs_thumbnail and not matches(thumbnail, 'thumbnail', row.get('thumbnail_sha256'))
            ):
                missing += 1
                _record_diag('google_drive', 'missing_or_checksum_mismatch')
            else:
                available += 1
    except (DriveFailure, OSError, ValueError):
        unverified += len(drive_rows)
        for _ in drive_rows:
            _record_diag('google_drive', 'provider_unavailable')
    return _build_result()
