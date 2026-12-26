"""Transactional replacement of validated clinic business data.

Only the restore coordinator may call this function, after authenticating the
archive, validating every field/reference, and authorizing a confirmed operation.
It never commits; failures must roll back the entire caller transaction.
"""
from datetime import date, datetime
from decimal import Decimal
from graphlib import TopologicalSorter

from sqlalchemy import Date, DateTime, Numeric, delete, select, text

from backend import models
from backend.services.tenant_archive import ArchiveError
from backend.services.tenant_archive_embedded_refs import (
    learning_procedure_ids, remap_draft_payload, remap_event_payload, remap_learning_data, remap_next_visit_note, remap_price_snapshot, remap_stock_reference, remap_treatment_note,
)
from backend.services.tenant_archive_registry import (
    ARCHIVE_COLUMNS, CLINICAL_REFERENCE_COLUMNS, CLINICAL_REFERENCE_LIST_COLUMNS,
)
from backend.services.tenant_archive_history import deleted_treatment_contexts, historical_treatment_ids, inventory_treatment_history

GATE_NAMESPACE = 1146377304


def _model_classes():
    return {mapper.local_table.name: mapper.class_ for mapper in models.Base.registry.mappers}


def _order():
    names = set(ARCHIVE_COLUMNS)
    dependencies = {}
    for name in sorted(names):
        table = models.Base.metadata.tables[name]
        dependencies[name] = sorted({fk.column.table.name for column in table.columns for fk in column.foreign_keys
                                     if fk.column.table.name in names and fk.column.table.name != name})
    return list(TopologicalSorter(dependencies).static_order())


def _convert(column, value):
    from datetime import timezone as _tz
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if not getattr(column.type, 'timezone', False) and dt.tzinfo is not None:
            return dt.astimezone(_tz.utc).replace(tzinfo=None)
        if getattr(column.type, 'timezone', False) and dt.tzinfo is None:
            return dt.replace(tzinfo=_tz.utc)
        return dt
    if isinstance(column.type, Date):
        return date.fromisoformat(value)
    if isinstance(column.type, Numeric) and isinstance(value, str):
        return Decimal(value)
    return value


async def _reserve_historical_ids(db, table, old_ids, live_mapping):
    """Allocate absent audit IDs without recreating rows or reusing live IDs."""
    if not old_ids:
        return {}
    reserved = (await db.execute(text(
        "SELECT nextval(pg_get_serial_sequence(:table, 'id')) "
        "FROM generate_series(1, :count)"
    ), {'table': table, 'count': len(old_ids)})).scalars().all()
    if (
        any(not isinstance(value, int) or value <= 0 for value in reserved)
        or len(set(reserved)) != len(old_ids)
        or set(reserved).intersection(live_mapping.values())
    ):
        raise ArchiveError('تعذر تخصيص مراجع آمنة للسجل التاريخي')
    return dict(zip(sorted(old_ids), reserved, strict=True))


async def replace_clinic_business_data(
    db,
    *,
    tenant_id,
    data,
    staff_mapping,
    external_ids=None,
    missing_sections=(),
    explicit_file_floor=0,
    explicit_receipt_floor=0,
):
    if db.bind.dialect.name != 'postgresql':
        raise ArchiveError('الاستعادة الآمنة تتطلب قاعدة بيانات PostgreSQL')
    # Every ordinary business write acquires a shared gate in a database
    # trigger; the exclusive transaction lock waits for all previous writers.
    await db.execute(text('SELECT pg_advisory_xact_lock(:namespace, :tenant)'),
                     {'namespace': GATE_NAMESPACE, 'tenant': tenant_id})
    from backend.services.drive_image_safety import ensure_no_active_image_operations
    await ensure_no_active_image_operations(db, tenant_id)
    from backend.services.tenant_archive_legacy import ensure_missing_sections_empty
    await ensure_missing_sections_empty(db, tenant_id=tenant_id, missing_sections=missing_sections)
    classes = _model_classes()
    historical_contexts = deleted_treatment_contexts(data)
    historical_inventory_ids = inventory_treatment_history(data)
    learning_ids = {value for row in data['material_learning_logs']
                    for value in learning_procedure_ids(row.get('calculation_data'))}
    live_procedure_ids = {row['id'] for row in data['procedures']} | set((external_ids or {}).get('procedures', ()))
    historical_procedure_ids = learning_ids - live_procedure_ids
    order = _order()
    for name in reversed(order):
        cls = classes[name]
        if name == 'price_list_items':
            lists = select(models.PriceList.id).where(models.PriceList.tenant_id == tenant_id)
            stmt = delete(cls).where(cls.price_list_id.in_(lists))
        else:
            stmt = delete(cls).where(cls.tenant_id == tenant_id)
        await db.execute(stmt)
    mapping = {'tenants': {tenant_id: tenant_id}, 'users': dict(staff_mapping)}
    for name, values in (external_ids or {}).items():
        if name not in {'material_categories', 'procedures'}:
            raise ArchiveError('مرجع خارجي غير مدعوم في النسخة الاحتياطية')
        mapping[name] = {value: value for value in values}
    deferred = []
    for name in order:
        cls = classes[name]
        table = models.Base.metadata.tables[name]
        table_map = mapping.setdefault(name, {})
        for source in data[name]:
            values = {}
            later = {}
            for key, value in source.items():
                if key == 'id':
                    continue
                col = table.c[key]
                if name == 'material_learning_logs' and key == 'calculation_data':
                    later[key] = value
                    values[key] = None
                    continue
                if name == 'clinical_events' and key == 'payload':
                    later[key] = value
                    later['historical_ids'] = historical_contexts.get((source.get('patient_id'), source.get('work_item_id')), set())
                    values[key] = {}
                    continue
                if name == 'stock_movements' and key == 'reference_id':
                    later[key] = value
                    values[key] = None
                    continue
                if name == 'treatments' and key in {'notes', 'price_snapshot'}:
                    later[key] = value
                    values[key] = None
                    continue
                if name == 'next_visit_requests' and key == 'notes':
                    later[key] = value
                    values[key] = None
                    continue
                if name == 'care_session_drafts' and key == 'draft_payload':
                    later[key] = value
                    values[key] = {}
                    continue
                if (key in CLINICAL_REFERENCE_COLUMNS.get(name, {})
                        or key in CLINICAL_REFERENCE_LIST_COLUMNS.get(name, {})):
                    later[key] = value
                    values[key] = None
                    continue
                for foreign in col.foreign_keys:
                    if value is not None:
                        try:
                            value = mapping[foreign.column.table.name][value]
                        except KeyError as exc:
                            raise ArchiveError(
                                f'تحتوي النسخة الاحتياطية على مرجع غير صالح ({name}.{key})',
                                section=name, field=key, referenced_section=foreign.column.table.name,
                                category='invalid_reference', counts=1,
                            ) from exc
                values[key] = _convert(col, value)
            row = cls(**values)
            db.add(row)
            await db.flush()
            table_map[source['id']] = row.id
            if later:
                deferred.append((name, row, later))
    # Reserve sequence values without inserting business rows. Historical references
    # must stay absent after IDs are regenerated, even if an old ID is now used
    # by another clinic or would collide with newly restored live data.
    historical = await _reserve_historical_ids(
        db, 'treatments', historical_treatment_ids(historical_contexts) | historical_inventory_ids,
        mapping.get('treatments', {}),
    )
    if historical:
        mapping['historical_treatments'] = historical
    historical_procedures = await _reserve_historical_ids(
        db, 'procedures', historical_procedure_ids, mapping.get('procedures', {}),
    )
    if historical_procedures:
        mapping['historical_procedures'] = historical_procedures
    for name, row, later in deferred:
        if name == 'material_learning_logs':
            row.calculation_data = remap_learning_data(
                later['calculation_data'], mapping, historical_mapping=historical,
                historical_procedure_mapping=historical_procedures,
            )
        elif name == 'clinical_events':
            row.payload = remap_event_payload(later['payload'], mapping,
                                            historical_mapping={value: historical[value] for value in later['historical_ids']})
        elif name == 'stock_movements':
            row.reference_id = remap_stock_reference(later['reference_id'], mapping, historical_mapping=historical)
        elif name == 'treatments':
            row.notes = remap_treatment_note(later['notes'], mapping)
            row.price_snapshot = remap_price_snapshot(later['price_snapshot'], mapping)
        elif name == 'next_visit_requests':
            row.notes = remap_next_visit_note(later['notes'], mapping)
        elif name == 'care_session_drafts':
            row.draft_payload = remap_draft_payload(later['draft_payload'], mapping)
        for key, referenced in CLINICAL_REFERENCE_COLUMNS.get(name, {}).items():
            if later.get(key) is not None:
                try:
                    setattr(row, key, mapping[referenced][later[key]])
                except KeyError as exc:
                    raise ArchiveError(
                        f'تحتوي النسخة الاحتياطية على مرجع غير صالح ({name}.{key})',
                        section=name, field=key, referenced_section=referenced,
                        category='invalid_reference', counts=1,
                    ) from exc
        for key, referenced in CLINICAL_REFERENCE_LIST_COLUMNS.get(name, {}).items():
            if later.get(key) is not None:
                try:
                    setattr(row, key, [mapping[referenced][value] for value in later[key]])
                except KeyError as exc:
                    raise ArchiveError(
                        f'تحتوي النسخة الاحتياطية على مرجع غير صالح ({name}.{key})',
                        section=name, field=key, referenced_section=referenced,
                        category='invalid_reference', counts=1,
                    ) from exc
    # Only the financial staff attributes are business backup data. Never
    # restore login credentials, permission/role fields, sessions, or 2FA.
    financial_fields = ('commission_percent', 'fixed_salary', 'per_appointment_fee', 'hire_date')
    for reference in data['staff_references']:
        user = (await db.execute(select(models.User).where(
            models.User.tenant_id == tenant_id, models.User.id == staff_mapping[reference['id']],
        ).with_for_update())).scalar_one()
        for key in financial_fields:
            setattr(user, key, _convert(models.User.__table__.c[key], reference[key]))
    # PR-05 (T-014/T-015): advance monotonic counters to max(existing, live, archived, explicit).
    # NULL clinic_file_number values remain unassigned and are never backfilled here.
    from backend.services.number_counter_service import (
        KIND_PATIENT_FILE,
        KIND_PAYMENT_RECEIPT,
        advance_counter_floor,
    )
    archived_file_max = max(
        (int(row['clinic_file_number']) for row in data.get('patients', []) if row.get('clinic_file_number') is not None),
        default=0,
    )
    archived_receipt_max = max(
        (int(row['receipt_number']) for row in data.get('payments', []) if row.get('receipt_number') is not None),
        default=0,
    )
    await advance_counter_floor(
        db,
        tenant_id,
        KIND_PATIENT_FILE,
        archived_floor=archived_file_max,
        explicit_floor=int(explicit_file_floor or 0),
    )
    await advance_counter_floor(
        db,
        tenant_id,
        KIND_PAYMENT_RECEIPT,
        archived_floor=archived_receipt_max,
        explicit_floor=int(explicit_receipt_floor or 0),
    )
    await db.flush()
    return {name: len(data[name]) for name in order}, mapping
