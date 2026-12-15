"""Known archive-version adapters for additive attachment storage metadata."""
from copy import deepcopy

from backend.services.tenant_archive import ArchiveError

PRE_DRIVE_IMAGE_REVISIONS = {'d42a71e9bc83', 'e82c19f5a406', 'f17a93c60e24', 'ab52d9c807a1'}
PRE_MATERIAL_CATEGORY_REVISIONS = PRE_DRIVE_IMAGE_REVISIONS | {
    'bc78a10d932e', 'e2b3c4d5e6f7', '8a9b0c1d2e3f',
}
NEW_ATTACHMENT_DEFAULTS = {
    'storage_provider': 'legacy', 'storage_uuid': None, 'drive_original_id': None,
    'drive_thumbnail_id': None, 'original_size': None, 'original_sha256': None,
    'thumbnail_sha256': None, 'google_account_sub': None, 'connection_generation': None,
    'storage_status': 'ready',
}


def adapt_archive_version(payload, revision):
    adapt_attachments = revision in PRE_DRIVE_IMAGE_REVISIONS
    adapt_categories = revision in PRE_MATERIAL_CATEGORY_REVISIONS
    if not adapt_attachments and not adapt_categories:
        return payload
    adapted = deepcopy(payload)
    data = adapted.get('data', {})
    if adapt_categories and isinstance(data, dict) and 'material_categories' not in data:
        data['material_categories'] = []
    if adapt_attachments:
        for row in data.get('attachments', []):
            if not isinstance(row, dict) or set(row) & NEW_ATTACHMENT_DEFAULTS.keys():
                raise ArchiveError('تنسيق المرفقات القديم غير صالح')
            row.update(NEW_ATTACHMENT_DEFAULTS)
    return adapted
