"""Upgrade known older clinic archive formats before strict validation."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation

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
PRE_PAYMENT_VOID_REVISIONS = PRE_PHASE2_TARGET_ROLE_REVISIONS | {'20261222b002', '20261226a001'}
PRE_PATIENT_VERSION_REVISIONS = PRE_PAYMENT_VOID_REVISIONS | {'20261226a002'}
PRE_INVENTORY_REVISIONS = PRE_PATIENT_VERSION_REVISIONS | {'20261226a003', '20261226a004'}
PRE_LAB_CREDIT_REVISIONS = PRE_INVENTORY_REVISIONS | {'20261226a005'}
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


def _adapt_inventory(data):
    """Mirror migration 20261226a005 without changing quantities or estimating costs."""
    for section, fields in (
        ('stock_items', ('quantity',)),
        ('stock_movements', ('change_amount',)),
        ('material_sessions', ('remaining_est', 'total_amount_consumed')),
    ):
        for row in data.get(section, []):
            for field in fields:
                if isinstance(row.get(field), float):
                    row[field] = str(row[field])
    for row in data.get('stock_items', []):
        if 'quantity' in row and row['quantity'] is None:
            row['quantity'] = '0'
    for row in data.get('material_sessions', []):
        row.setdefault('opened_quantity', None)
        row.setdefault('waste_quantity', '0')

    ratios = {row['id']: row.get('packaging_ratio') for row in data.get('materials', [])}
    batches = {row['id']: row['material_id'] for row in data.get('batches', [])}
    items = {row['id']: row['batch_id'] for row in data.get('stock_items', [])}
    for row in data.get('stock_movements', []):
        row.setdefault('unit_cost_snapshot', None)
        row.setdefault('notes', None)
        material = batches.get(items.get(row['stock_item_id']))
        ratio = ratios.get(material)
        unknown = (
            row['reason'] == 'PURCHASE'
            and Decimal(str(row['change_amount'])) == 1
            and ratio is not None and Decimal(str(ratio)) > 1
        )
        row.setdefault('is_legacy_unknown_ratio', unknown)


def _adapt_december_columns(data, revision):
    if revision in PRE_PAYMENT_VOID_REVISIONS:
        for section in ('payments', 'installment_payment_allocations'):
            for row in data.get(section, []):
                row.setdefault('is_voided', False)
                row.setdefault('voided_at', None)
                row.setdefault('void_reason', None)
                if section == 'payments':
                    row.setdefault('voided_by_user_id', None)
    if revision in PRE_PATIENT_VERSION_REVISIONS:
        for row in data.get('patients', []):
            row.setdefault('version', 1)
    if revision in PRE_INVENTORY_REVISIONS:
        _adapt_inventory(data)
    for row in data.get('lab_orders', []):
        row.setdefault('supplier_credit_amount', '0.00')
        row.setdefault('cancellation_settlement_policy', None)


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
        revision not in PRE_LAB_CREDIT_REVISIONS
        and not needs_pr04_disclosure
    ):
        return payload
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict):
        raise ArchiveError('محتوى النسخة الاحتياطية غير صالح')
    adapted = deepcopy(payload)
    data = adapted.get('data', {})
    if revision in PRE_LAB_CREDIT_REVISIONS:
        try:
            _adapt_december_columns(data, revision)
        except (AttributeError, KeyError, TypeError, InvalidOperation) as exc:
            raise ArchiveError('بيانات النسخة الاحتياطية غير صالحة') from exc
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
    if adapt_attachments:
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
        sections = DISCLOSED_ADDED_SECTIONS
        if adapt_categories:
            sections = sections | {'material_categories'}
        for section in sorted(sections):
            if section not in data:
                data[section] = []
                disclosed.add(section)
        if disclosed and not adapted.get('legacy_unverified'):
            adapted['missing_sections'] = sorted(disclosed)
        elif adapted.get('legacy_unverified'):
            adapted['missing_sections'] = sorted(disclosed)
    return adapted
