"""Known archive-version adapters for additive attachment storage metadata."""
from copy import deepcopy

from backend.services.tenant_archive import ArchiveError

PRE_DRIVE_IMAGE_REVISIONS = {'d42a71e9bc83', 'e82c19f5a406', 'f17a93c60e24', 'ab52d9c807a1'}
PRE_MATERIAL_CATEGORY_REVISIONS = PRE_DRIVE_IMAGE_REVISIONS | {
    'bc78a10d932e', 'e2b3c4d5e6f7', '8a9b0c1d2e3f',
}
PRE_FINANCE_NUMBERING_REVISIONS = PRE_MATERIAL_CATEGORY_REVISIONS | {'9f1a2b3c4d5e'}
PRE_LAB_FSM_REVISIONS = PRE_FINANCE_NUMBERING_REVISIONS | {'b2c3d4e5f6a7'}
PRE_TREATMENT_MINING_REVISIONS = PRE_LAB_FSM_REVISIONS | {'c4d5e6f7a8b9'}
PRE_PHASE2_TREATMENT_FK_REVISIONS = PRE_TREATMENT_MINING_REVISIONS | {
    'd5e6f7a8b9c0', 'e6f7a8b9c0d1', 'd8e9f0a1b2c3',
    'e7f8a9b0c1d2', 'f8a9b0c1d2e3', 'a9b0c1d2e3f4',
}
PRE_PHASE2_TARGET_ROLE_REVISIONS = PRE_PHASE2_TREATMENT_FK_REVISIONS | {'20261222a001'}
PR04_ADDED_SECTIONS = frozenset({
    'patient_account_adjustments',
    'installment_plans',
    'installment_items',
    'installment_payment_allocations',
    'medical_alert_confirmations',
})
PR17_ADDED_SECTIONS = frozenset({
    'payment_allocations',
    'doctor_compensation_policies',
    'commission_period_locks',
    'doctor_commission_postings',
})
DISCLOSED_ADDED_SECTIONS = PR04_ADDED_SECTIONS | PR17_ADDED_SECTIONS
NEW_ATTACHMENT_DEFAULTS = {
    'storage_provider': 'legacy', 'storage_uuid': None, 'drive_original_id': None,
    'drive_thumbnail_id': None, 'original_size': None, 'original_sha256': None,
    'thumbnail_sha256': None, 'google_account_sub': None, 'connection_generation': None,
    'storage_status': 'ready',
}


def adapt_archive_version(payload, revision):
    adapt_attachments = revision in PRE_DRIVE_IMAGE_REVISIONS
    adapt_categories = revision in PRE_MATERIAL_CATEGORY_REVISIONS
    adapt_finance = revision in PRE_FINANCE_NUMBERING_REVISIONS
    adapt_lab_fsm = revision in PRE_LAB_FSM_REVISIONS
    adapt_treatment_fk = revision in PRE_PHASE2_TREATMENT_FK_REVISIONS
    adapt_target_roles = revision in PRE_PHASE2_TARGET_ROLE_REVISIONS
    needs_pr04_disclosure = (
        isinstance(payload, dict)
        and isinstance(payload.get('data'), dict)
        and any(section not in payload['data'] for section in DISCLOSED_ADDED_SECTIONS)
    )
    if (
        not adapt_attachments
        and not adapt_categories
        and not adapt_finance
        and not adapt_lab_fsm
        and not adapt_treatment_fk
        and not adapt_target_roles
        and not needs_pr04_disclosure
    ):
        return payload
    adapted = deepcopy(payload)
    data = adapted.get('data', {})
    if adapt_categories and isinstance(data, dict) and 'material_categories' not in data:
        data['material_categories'] = []
    if adapt_finance and isinstance(data, dict):
        for row in data.get('patients', []):
            if isinstance(row, dict):
                row.setdefault('clinic_file_number', None)
        for row in data.get('payments', []):
            if isinstance(row, dict):
                row.setdefault('payment_method', 'cash')
                row.setdefault('receipt_number', None)
        for row in data.get('salary_payments', []):
            if isinstance(row, dict):
                row.setdefault('allowances', '0.00')
                row.setdefault('bonuses', '0.00')
                row.setdefault('deductions', '0.00')
                row.setdefault('overtime', '0.00')
                row.setdefault(
                    'net_amount',
                    row.get('amount') if row.get('amount') is not None else '0.00',
                )
                row.setdefault('is_reversed', False)
                row.setdefault('reversed_at', None)
                row.setdefault('reversal_reason', None)
        for row in data.get('attachments', []):
            if not isinstance(row, dict) or set(row) & NEW_ATTACHMENT_DEFAULTS.keys():
                raise ArchiveError('تنسيق المرفقات القديم غير صالح')
            row.update(NEW_ATTACHMENT_DEFAULTS)
    if adapt_lab_fsm and isinstance(data, dict):
        for row in data.get('lab_orders', []):
            if isinstance(row, dict):
                row.setdefault('revision_count', 0)
    if adapt_treatment_fk and isinstance(data, dict):
        for row in data.get('treatments', []):
            if isinstance(row, dict):
                row.setdefault('tooth_numbers', None)
                row.setdefault('work_item_id', None)
    if adapt_target_roles and isinstance(data, dict):
        for row in data.get('clinical_work_item_targets', []):
            if isinstance(row, dict):
                row.setdefault('target_role', None)
        for row in data.get('clinical_event_targets', []):
            if isinstance(row, dict):
                row.setdefault('target_role', None)
        for row in data.get('treatments', []):
            if isinstance(row, dict):
                row.setdefault('target_roles', None)
        for row in data.get('lab_orders', []):
            if isinstance(row, dict):
                row.setdefault('tooth_prescription', None)
    # Disclose omitted PR-04 / PR-17 sections explicitly so preview/restore never confuse
    # an older archive omitting a section with an explicit empty list [].
    if isinstance(data, dict):
        disclosed = set(adapted.get('missing_sections') or ())
        for section in sorted(DISCLOSED_ADDED_SECTIONS):
            if section not in data:
                data[section] = []
                disclosed.add(section)
        if disclosed and not adapted.get('legacy_unverified'):
            adapted['missing_sections'] = sorted(disclosed)
        elif adapted.get('legacy_unverified'):
            adapted['missing_sections'] = sorted(disclosed)
    return adapted
