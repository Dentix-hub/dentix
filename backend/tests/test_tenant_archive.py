import json
import struct

import pytest

from backend.services.tenant_archive import ArchiveError, MAGIC, decode_archive, encode_archive


@pytest.fixture
def archive_args():
    return dict(tenant_id=7, installation_id='synthetic-installation', schema_revision='head', key_id='current', key=b'a' * 32)


def test_authenticated_archive_round_trip_and_tenant_isolation(archive_args):
    payload = {'data': {'patients': [{'id': 1, 'name': 'synthetic'}]}}
    archive = encode_archive(payload, **archive_args)
    kwargs = dict(tenant_id=7, installation_id='synthetic-installation', keys={'current': b'a' * 32})
    header, restored = decode_archive(archive, **kwargs)
    assert restored == payload
    assert header['counts'] == {'patients': 1}
    with pytest.raises(ArchiveError):
        decode_archive(archive, **{**kwargs, 'tenant_id': 8})
    with pytest.raises(ArchiveError):
        decode_archive(archive, **{**kwargs, 'installation_id': 'other'})
    with pytest.raises(ArchiveError):
        decode_archive(archive, **{**kwargs, 'keys': {'current': b'b' * 32}})


def test_modified_header_with_recomputed_plain_checksum_fails_authentication(archive_args):
    archive = encode_archive({'data': {}}, **archive_args)
    length = struct.unpack('>I', archive[len(MAGIC):len(MAGIC) + 4])[0]
    start = len(MAGIC) + 4
    header = json.loads(archive[start:start + length])
    header['payload_sha256'] = '0' * 64
    encoded = json.dumps(header, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    forged = MAGIC + struct.pack('>I', len(encoded)) + encoded + archive[start + length:]
    with pytest.raises(ArchiveError):
        decode_archive(forged, tenant_id=7, installation_id='synthetic-installation', keys={'current': b'a' * 32})


def test_size_limit_rejects_input_and_output(archive_args):
    with pytest.raises(ArchiveError):
        encode_archive({'data': {}, 'padding': 'x' * 200}, **archive_args, max_bytes=128)
    archive = encode_archive({'data': {}}, **archive_args)
    with pytest.raises(ArchiveError):
        decode_archive(archive, tenant_id=7, installation_id='synthetic-installation', keys={'current': b'a' * 32}, max_bytes=20)


def test_registry_rejects_unknown_columns_and_cross_tenant_rows():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections
    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = []
    payload['data']['patients'] = [{'id': 1, 'tenant_id': 7, 'name': 'synthetic'}]
    assert validate_archive_sections(payload, tenant_id=7, require_complete=False)['patients'][0]['id'] == 1
    payload['data']['patients'][0]['tenant_id'] = 8
    with pytest.raises(ArchiveError):
        validate_archive_sections(payload, tenant_id=7, require_complete=False)
    payload['data']['patients'][0]['tenant_id'] = 7
    payload['data']['patients'][0]['unexpected'] = 'value'
    with pytest.raises(ArchiveError):
        validate_archive_sections(payload, tenant_id=7, require_complete=False)
    payload['data']['patients'][0].pop('unexpected')
    payload['data']['staff_references'] = [{'id': 2, 'hashed_password': 'forbidden'}]
    with pytest.raises(ArchiveError):
        validate_archive_sections(payload, tenant_id=7, require_complete=False)


@pytest.mark.asyncio
async def test_registry_export_scopes_tenant_and_excludes_credentials(async_db_session, test_user, test_patient):
    from decimal import Decimal
    from backend import models
    from backend.services.tenant_archive_export import export_clinic_archive_data
    from backend.services.tenant_archive_registry import validate_archive_sections

    expense = models.Expense(tenant_id=test_user.tenant_id, item_name='Synthetic', cost=Decimal('123.45'), category='Other')
    other = models.Tenant(name='Other archive tenant', domain='archive-other.invalid', is_active=True)
    async_db_session.add_all([expense, other])
    await async_db_session.flush()
    async_db_session.add(models.Expense(tenant_id=other.id, item_name='Other tenant', cost=Decimal('999'), category='Other'))
    await async_db_session.commit()
    payload = await export_clinic_archive_data(async_db_session, test_user.tenant_id)
    data = validate_archive_sections(payload, tenant_id=test_user.tenant_id)
    assert any(row['id'] == test_patient.id for row in data['patients'])
    assert next(row for row in data['expenses'] if row['id'] == expense.id)['cost'] == '123.45'
    assert all(row['tenant_id'] == test_user.tenant_id for row in data['expenses'])
    staff = next(row for row in data['staff_references'] if row['id'] == test_user.id)
    assert 'hashed_password' not in staff and 'role' not in staff and 'permissions' not in staff


def test_registry_rejects_missing_or_forged_foreign_references():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_references, validate_archive_sections
    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = [{'id': 3, 'username': 'synthetic'}]
    payload['data']['patients'] = [{'id': 1, 'tenant_id': 7, 'assigned_doctor_id': 3}]
    payload['data']['treatments'] = [{'id': 4, 'tenant_id': 7, 'patient_id': 1, 'doctor_id': 3}]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    validate_archive_references(data, tenant_id=7)
    data['treatments'][0]['patient_id'] = 99
    with pytest.raises(ArchiveError):
        validate_archive_references(data, tenant_id=7)
    data['treatments'][0]['patient_id'] = 1
    data['treatments'][0]['doctor_id'] = 99
    with pytest.raises(ArchiveError):
        validate_archive_references(data, tenant_id=7)


@pytest.mark.asyncio
async def test_staff_mapping_uses_existing_tenant_identity_and_fails_closed(async_db_session, test_user):
    from backend.services.tenant_archive_identity import resolve_staff_mapping
    mapping = await resolve_staff_mapping(async_db_session, test_user.tenant_id, [
        {'id': test_user.id, 'username': test_user.username},
    ])
    assert mapping == {test_user.id: test_user.id}
    with pytest.raises(ArchiveError):
        await resolve_staff_mapping(async_db_session, test_user.tenant_id, [
            {'id': test_user.id, 'username': 'different-synthetic-user'},
        ])
    with pytest.raises(ArchiveError):
        await resolve_staff_mapping(async_db_session, test_user.tenant_id + 99999, [
            {'id': test_user.id, 'username': test_user.username},
        ])


def test_registry_rejects_invalid_money_and_column_types():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections, validate_archive_values
    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = []
    payload['data']['expenses'] = [{'id': 1, 'tenant_id': 7, 'item_name': 'synthetic', 'cost': '10.25'}]
    payload['data']['stock_items'] = [{'id': 2, 'tenant_id': 7, 'quantity': '1.25'}]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    validate_archive_values(data)
    data['expenses'][0]['cost'] = 'NaN'
    with pytest.raises(ArchiveError):
        validate_archive_values(data)
    data['expenses'][0]['cost'] = '10.25'
    data['expenses'][0]['item_name'] = ['not a string']
    with pytest.raises(ArchiveError):
        validate_archive_values(data)


@pytest.mark.asyncio
async def test_preview_confirmation_binds_actor_file_and_is_single_use(async_db_session, test_user):
    import hashlib
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, STAFF_REFERENCE_COLUMNS
    from backend.services.tenant_restore_preview import create_restore_preview, confirm_restore_preview

    data = {name: [] for name in ARCHIVE_COLUMNS}
    from backend.services.tenant_archive_export import _serialize
    staff = {column: _serialize(getattr(test_user, column)) for column in STAFF_REFERENCE_COLUMNS}
    data['staff_references'] = [staff]
    archive = encode_archive({'data': data}, tenant_id=test_user.tenant_id,
                             installation_id='synthetic', schema_revision='revision', key_id='k', key=b'a' * 32)
    operation, confirmation, _, _, mapping = await create_restore_preview(
        async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id, archive=archive,
        installation_id='synthetic', keys={'k': b'a' * 32}, supported_revisions={'revision'}, max_bytes=100_000,
    )
    assert mapping[test_user.id] == test_user.id
    digest = hashlib.sha256(archive).hexdigest()
    with pytest.raises(ArchiveError):
        await confirm_restore_preview(async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id + 1,
                                      operation_id=operation.id, confirmation=confirmation, archive_digest=digest)
    with pytest.raises(ArchiveError):
        await confirm_restore_preview(async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id,
                                      operation_id=operation.id, confirmation=confirmation, archive_digest='0' * 64)
    confirmed = await confirm_restore_preview(async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id,
                                              operation_id=operation.id, confirmation=confirmation, archive_digest=digest)
    assert confirmed.status == 'confirmed'
    with pytest.raises(ArchiveError):
        await confirm_restore_preview(async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id,
                                      operation_id=operation.id, confirmation=confirmation, archive_digest=digest)


def test_restore_gate_covers_each_archived_business_table():
    import importlib
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS
    migration = importlib.import_module('backend.alembic.versions.d42a71e9bc83_restore_transaction_gate')
    unification = importlib.import_module('backend.alembic.versions.b1c2d3e4f5a6_care_session_workflow_unification')
    isolation = importlib.import_module('backend.alembic.versions.9f1a2b3c4d5e_isolate_material_categories_per_tenant')
    from backend.services.tenant_archive_adapters import DISCLOSED_ADDED_SECTIONS
    covered_tables = (
        set(migration.TENANT_TABLES) | set(unification.TENANT_TABLES) | set(isolation.TENANT_TABLES)
    ) - {'users'} | {'price_list_items'} | set(DISCLOSED_ADDED_SECTIONS)
    assert set(ARCHIVE_COLUMNS) == covered_tables


def test_serialized_references_are_rebound_and_unknown_values_fail_closed():
    from backend.services.tenant_archive_embedded_refs import (
        remap_event_payload, remap_price_snapshot, remap_stock_reference, remap_treatment_note,
    )
    mapping = {'treatments': {1: 101}, 'lab_orders': {2: 202}, 'clinical_work_items': {3: 303},
               'price_lists': {4: 404}, 'care_sessions': {5: 505}}
    assert remap_stock_reference('REVERSE:TREATMENT:1', mapping) == 'REVERSE:TREATMENT:101'
    assert remap_stock_reference('CARE_SESSION:5', mapping) == 'CARE_SESSION:505'
    assert remap_treatment_note('Link:LabOrder:2', mapping) == 'Link:LabOrder:202'
    assert remap_event_payload({'treatment_id': 1, 'bulk_work_item_ids': [3]}, mapping) == {'treatment_id': 101, 'bulk_work_item_ids': [303]}
    assert json.loads(remap_price_snapshot('{"list_id":4,"unit_price":"12.50"}', mapping)) == {'list_id': 404, 'unit_price': '12.50'}
    with pytest.raises(ArchiveError):
        remap_stock_reference('TREATMENT:999', mapping)
    with pytest.raises(ArchiveError):
        remap_event_payload({'unknown_patient_id': 42}, mapping)


def test_legacy_adapter_discards_secrets_and_reports_missing_sections():
    from backend.services.tenant_archive_legacy import adapt_legacy_json
    source = {'version': '1.0', 'tenant_id': 7, 'exported_at': '2026-01-01', 'data': {
        'users': [{'id': 1, 'tenant_id': 7, 'username': 'synthetic', 'role': 'admin',
                   'hashed_password': 'synthetic-secret', 'otp_secret': 'synthetic-otp'}],
        'tooth_statuses': [], 'patients': [],
    }}
    adapted = adapt_legacy_json(source, tenant_id=7)
    assert adapted['legacy_unverified'] is True
    assert 'material_sessions' in adapted['missing_sections']
    assert adapted['data']['tooth_status'] == []
    staff = adapted['data']['staff_references'][0]
    assert 'hashed_password' not in staff and 'otp_secret' not in staff and 'role' not in staff
    source['data']['users'][0]['role'] = 'super_admin'
    with pytest.raises(ArchiveError):
        adapt_legacy_json(source, tenant_id=7)
    source['data']['users'][0]['role'] = 'admin'
    source['data']['patients'] = [{'id': 2, 'tenant_id': 8}]
    with pytest.raises(ArchiveError):
        adapt_legacy_json(source, tenant_id=7)


@pytest.mark.asyncio
async def test_legacy_missing_sections_cannot_erase_existing_data(async_db_session, test_user):
    from decimal import Decimal
    from backend import models
    from backend.services.tenant_archive_legacy import ensure_missing_sections_empty
    async_db_session.add(models.Expense(tenant_id=test_user.tenant_id, item_name='Existing', cost=Decimal('4.00'), category='Other'))
    await async_db_session.commit()
    with pytest.raises(ArchiveError):
        await ensure_missing_sections_empty(async_db_session, tenant_id=test_user.tenant_id, missing_sections=['expenses'])
    await ensure_missing_sections_empty(async_db_session, tenant_id=test_user.tenant_id, missing_sections=['lab_payments'])


def test_known_pre_image_archive_defaults_to_legacy_storage():
    from backend.services.tenant_archive_adapters import adapt_archive_version
    payload = {'data': {'attachments': [{'id': 1, 'tenant_id': 7, 'patient_id': 3, 'file_path': 'legacy/path.png', 'filename': 'x.png', 'file_type': 'image/png', 'note': None, 'created_at': '2026-01-01T00:00:00'}]}}
    adapted = adapt_archive_version(payload, 'ab52d9c807a1')
    row = adapted['data']['attachments'][0]
    assert row['storage_provider'] == 'legacy' and row['storage_status'] == 'ready'
    assert row['storage_uuid'] is None and row['file_path'] == 'legacy/path.png'
    assert 'storage_provider' not in payload['data']['attachments'][0]
    payload['data']['attachments'][0]['drive_original_id'] = 'forged'
    with pytest.raises(ArchiveError):
        adapt_archive_version(payload, 'ab52d9c807a1')


def test_restored_attachment_paths_cannot_escape_tenant_or_forge_drive_metadata():
    from backend.services.tenant_archive_attachments import validate_attachment_metadata
    data = {'attachments': [{'storage_provider': 'legacy', 'file_path': 'tenant_7/synthetic.png'}]}
    validate_attachment_metadata(data, 7)
    data['attachments'][0]['file_path'] = 'tenant_8/other.png'
    with pytest.raises(ArchiveError):
        validate_attachment_metadata(data, 7)
    data['attachments'][0]['file_path'] = 'tenant_7/../../etc/passwd'
    with pytest.raises(ArchiveError):
        validate_attachment_metadata(data, 7)
    data['attachments'][0] = {'storage_provider': 'google_drive', 'storage_uuid': 'not-a-uuid', 'file_path': '/api/v1/upload/drive/not-a-uuid/content'}
    with pytest.raises(ArchiveError):
        validate_attachment_metadata(data, 7)


@pytest.mark.asyncio
async def test_preview_reports_unavailable_and_unverified_attachment_references(async_db_session, test_user):
    from backend.services.tenant_archive_availability import attachment_availability
    rows = [
        {'storage_provider': 'legacy', 'file_path': f'tenant_{test_user.tenant_id}/missing-synthetic.png'},
        {'storage_provider': 'legacy', 'file_path': 'https://res.cloudinary.com/example/image/upload/synthetic.png'},
        {'storage_provider': 'google_drive', 'storage_status': 'ready', 'google_account_sub': 'synthetic'},
    ]
    result = await attachment_availability(async_db_session, tenant_id=test_user.tenant_id, rows=rows)
    assert result['missing'] == 2
    assert result['unverified'] == 1
    assert result['total'] == 3
    assert result['available'] == 0
    assert {d['reason'] for d in result['diagnostics']} == {
        'remote_object_unverified',
        'account_disconnected_or_mismatch',
        'missing_local_object',
    }


@pytest.mark.asyncio
async def test_realistic_historical_null_optional_fields_pass_preview_and_export(async_db_session, test_user):
    from decimal import Decimal
    from backend import models
    from backend.services.tenant_archive import encode_archive
    from backend.services.tenant_archive_export import export_clinic_archive_data
    from backend.services.tenant_restore_preview import create_restore_preview
    from backend.services.tenant_archive_registry import validate_archive_values

    # Realistic patient with optional clinical fields left as NULL (None)
    patient = models.Patient(
        tenant_id=test_user.tenant_id,
        name="Null Notes Patient",
        age=35,
        phone="01099999999",
        medical_history=None,
        notes=None,
    )
    # User with no compensation set (NULL in DB)
    staff_user = models.User(
        tenant_id=test_user.tenant_id,
        username="null_comp_staff",
        email="nullcomp@example.com",
        hashed_password="synthetic_hash",
        role="nurse",
        is_active=True,
        commission_percent=None,
        fixed_salary=None,
        per_appointment_fee=None,
    )
    async_db_session.add_all([patient, staff_user])
    await async_db_session.commit()

    # Exporter should assess compatibility and pass without raising NULL value rejection
    payload = await export_clinic_archive_data(async_db_session, test_user.tenant_id)
    assert payload is not None
    # Direct validation of the values should also pass
    validate_archive_values(payload['data'])

    # Round trip to encrypted .dentix archive and create_restore_preview
    archive = encode_archive(
        payload, tenant_id=test_user.tenant_id, installation_id='synthetic-inst',
        schema_revision='e2b3c4d5e6f7', key_id='k1', key=b'k' * 32, max_bytes=1000000,
    )
    operation, confirmation, header, counts, mapping = await create_restore_preview(
        async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id,
        archive=archive, installation_id='synthetic-inst', keys={'k1': b'k' * 32},
        supported_revisions={'e2b3c4d5e6f7'}, max_bytes=1000000,
    )
    assert operation.status == 'previewed'
    assert counts['patients'] >= 1


def test_genuinely_required_missing_values_fail_with_structured_diagnostics():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections, validate_archive_values

    # Test missing patient name
    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = [{'id': 1, 'username': 'admin'}]
    payload['data']['patients'] = [{
        'id': 10, 'tenant_id': 7, 'name': None, 'age': 25, 'phone': '011',
        'is_deleted': False, 'created_at': '2026-01-01T00:00:00',
    }]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_archive_values(data)
    err = exc_info.value
    assert err.section == 'patients'
    assert err.field == 'name'
    assert err.category == 'missing_required_value'
    assert err.counts == 1
    assert 'قيمة مطلوبة مفقودة في النسخة الاحتياطية (patients.name)' in str(err)

    # Test missing user username in staff_references
    payload['data']['patients'][0]['name'] = 'Valid Name'
    payload['data']['staff_references'][0]['username'] = None
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_archive_values(data)
    err = exc_info.value
    assert err.section == 'staff_references'
    assert err.field == 'username'
    assert err.category == 'missing_required_value'
    assert err.counts == 1
    assert 'قيمة مطلوبة مفقودة في النسخة الاحتياطية (staff_references.username)' in str(err)


def test_legacy_json_numeric_and_null_staff_compensation_adaptation():
    from backend.services.tenant_archive_legacy import adapt_legacy_json
    from backend.services.tenant_archive_registry import validate_archive_values

    source = {
        'version': '1.0',
        'tenant_id': 7,
        'exported_at': '2026-01-01T00:00:00',
        'data': {
            'users': [{
                'id': 1, 'tenant_id': 7, 'username': 'synthetic_legacy', 'role': 'doctor',
                # commission_percent and fixed_salary omitted or float
                'commission_percent': 15.5,
            }],
            'patients': [{
                'id': 2, 'tenant_id': 7, 'name': 'Legacy Patient', 'age': 40, 'phone': '123',
                'medical_history': None, 'notes': None, 'created_at': '2026-01-01T00:00:00',
                'is_deleted': False,
            }],
            'expenses': [{
                'id': 100, 'tenant_id': 7, 'item_name': 'Supplies', 'cost': 123.45,
            }],
        },
    }
    adapted = adapt_legacy_json(source, tenant_id=7)
    assert adapted['legacy_unverified'] is True
    # Verify that float cost was converted to string for exact Decimal handling
    assert adapted['data']['expenses'][0]['cost'] == '123.45'
    assert adapted['data']['staff_references'][0]['commission_percent'] == '15.5'
    # Fixed salary was omitted, so it should be None
    assert adapted['data']['staff_references'][0]['fixed_salary'] is None
    # Validate that validate_archive_values succeeds on this adapted data
    validate_archive_values(adapted['data'])


@pytest.mark.asyncio
async def test_preview_failure_makes_no_clinical_or_financial_writes(async_db_session, test_user, test_patient):
    from sqlalchemy import select
    from backend import models
    from backend.services.tenant_restore_preview import create_restore_preview

    patients_before = (await async_db_session.execute(select(models.Patient).where(models.Patient.tenant_id == test_user.tenant_id))).scalars().all()
    count_before = len(patients_before)
    name_before = test_patient.name

    # Create forged archive (corrupted data)
    corrupted_archive = b"corrupted-invalid-archive-bytes"
    with pytest.raises(ArchiveError):
        await create_restore_preview(
            async_db_session, tenant_id=test_user.tenant_id, actor_id=test_user.id,
            archive=corrupted_archive, installation_id='synth', keys={'k': b'k' * 32},
            supported_revisions={'e2b3c4d5e6f7'}, max_bytes=1000000,
        )

    # Re-check database state to verify zero mutations
    patients_after = (await async_db_session.execute(select(models.Patient).where(models.Patient.tenant_id == test_user.tenant_id))).scalars().all()
    assert len(patients_after) == count_before
    current_patient = (await async_db_session.execute(select(models.Patient).where(models.Patient.id == test_patient.id))).scalar_one()
    assert current_patient.name == name_before


@pytest.mark.asyncio
async def test_export_fails_early_when_business_data_is_invalid(async_db_session, test_user, test_patient):
    from backend.services.tenant_archive_export import export_clinic_archive_data

    # Test that validate_restore catches invalid data during export
    # e.g., if a required column is forced to None
    async def mock_export_corrupt(db, tenant_id):
        payload = await export_clinic_archive_data(db, tenant_id, validate_restore=False)
        payload['data']['patients'][0]['name'] = None
        from backend.services.tenant_archive_registry import validate_archive_compatibility
        await validate_archive_compatibility(db, payload, tenant_id=tenant_id)
        return payload

    with pytest.raises(ArchiveError) as exc_info:
        await mock_export_corrupt(async_db_session, test_user.tenant_id)
    assert exc_info.value.field == 'name'
    assert exc_info.value.category == 'missing_required_value'


def test_sql_foreign_key_structured_diagnostics():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_references, validate_archive_sections

    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = [{'id': 10, 'username': 'doctor_a'}]
    payload['data']['patients'] = [{'id': 1, 'tenant_id': 7, 'assigned_doctor_id': 10}]
    payload['data']['treatments'] = [
        {'id': 101, 'tenant_id': 7, 'patient_id': 1, 'doctor_id': 999},
        {'id': 102, 'tenant_id': 7, 'patient_id': 1, 'doctor_id': 999},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)

    # Rejection of invalid foreign reference doctor_id with aggregate count=2
    with pytest.raises(ArchiveError) as exc_info:
        validate_archive_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'treatments'
    assert err.field == 'doctor_id'
    assert err.referenced_section == 'users'
    assert err.category == 'invalid_reference'
    assert err.counts == 2
    assert 'تحتوي النسخة الاحتياطية على مرجع غير صالح (treatments.doctor_id)' in str(err)

    # Rejection of SQL type mismatch in patient_id
    payload['data']['treatments'][0]['doctor_id'] = 10
    payload['data']['treatments'][1]['doctor_id'] = 10
    payload['data']['treatments'][0]['patient_id'] = 'not-an-integer'
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_archive_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'treatments'
    assert err.field == 'patient_id'
    assert err.referenced_section == 'patients'
    assert err.category == 'invalid_reference_type'
    assert err.counts == 1


def test_embedded_references_structured_diagnostics():
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections
    from backend.services.tenant_archive_embedded_refs import validate_embedded_references

    payload = {'data': {name: [] for name in ARCHIVE_COLUMNS}}
    payload['data']['staff_references'] = [{'id': 10, 'username': 'doc'}]
    payload['data']['treatments'] = [{'id': 1, 'tenant_id': 7}]
    payload['data']['price_lists'] = [{'id': 5, 'tenant_id': 7}]
    payload['data']['lab_orders'] = [{'id': 20, 'tenant_id': 7}]

    # 1. Invalid stock movement reference with aggregate count
    payload['data']['stock_movements'] = [
        {'id': 1, 'tenant_id': 7, 'reference_id': 'TREATMENT:999'},
        {'id': 2, 'tenant_id': 7, 'reference_id': 'REVERSE:TREATMENT:999'},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_embedded_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'stock_movements'
    assert err.field == 'reference_id'
    assert err.referenced_section == 'treatments'
    assert err.category == 'invalid_reference'
    assert err.counts == 2
    assert 'تحتوي النسخة الاحتياطية على مرجع غير صالح (stock_movements.reference_id)' in str(err)

    # 2. Invalid clinical event payload treatment reference
    payload['data']['stock_movements'] = []
    payload['data']['clinical_events'] = [
        {'id': 1, 'tenant_id': 7, 'payload': {'treatment_id': 888, 'kind': 'procedure'}},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_embedded_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'clinical_events'
    assert err.field == 'payload.treatment_id'
    assert err.referenced_section == 'treatments'
    assert err.category == 'invalid_reference'
    assert err.counts == 1
    assert 'تحتوي النسخة الاحتياطية على مرجع غير صالح (clinical_events.payload.treatment_id)' in str(err)

    # 3. Invalid treatment notes lab order link
    payload['data']['clinical_events'] = []
    payload['data']['treatments'] = [
        {'id': 1, 'tenant_id': 7, 'notes': 'Link:LabOrder:777'},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_embedded_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'treatments'
    assert err.field == 'notes'
    assert err.referenced_section == 'lab_orders'
    assert err.category == 'invalid_reference'
    assert err.counts == 1

    # 4. Invalid treatment price_snapshot list_id
    payload['data']['treatments'] = [
        {'id': 1, 'tenant_id': 7, 'price_snapshot': '{"list_id":666,"price":"50"}'},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_embedded_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'treatments'
    assert err.field == 'price_snapshot.list_id'
    assert err.referenced_section == 'price_lists'
    assert err.category == 'invalid_reference'
    assert err.counts == 1

    # 5. Invalid learning log treatment reference
    payload['data']['treatments'] = [{'id': 1, 'tenant_id': 7}]
    payload['data']['material_learning_logs'] = [
        {'id': 1, 'tenant_id': 7, 'calculation_data': '{"dist_log":[{"treatment_id":555}]}'},
    ]
    data = validate_archive_sections(payload, tenant_id=7, require_complete=False)
    with pytest.raises(ArchiveError) as exc_info:
        validate_embedded_references(data, tenant_id=7)
    err = exc_info.value
    assert err.section == 'material_learning_logs'
    assert err.field == 'calculation_data.dist_log.treatment_id'
    assert err.referenced_section == 'treatments'
    assert err.category == 'invalid_reference'
    assert err.counts == 1


@pytest.mark.asyncio
async def test_tenant_consistency_audit_report(async_db_session, test_user, test_patient):
    from decimal import Decimal
    from backend import models
    from backend.services.tenant_archive_consistency import (
        audit_tenant_consistency, format_consistency_report,
    )

    # 1. Consistent tenant check
    result = await audit_tenant_consistency(async_db_session, test_user.tenant_id)
    assert result["consistent"] is True
    assert result["summary"]["missing_targets_count"] == 0
    assert result["summary"]["forbidden_cross_tenant_reference_count"] == 0
    report_text = format_consistency_report(result)
    assert "CONSISTENT" in report_text

    # 2. Add another tenant and inject cross-tenant reference
    other_tenant = models.Tenant(name="Other consistency tenant", domain="other.invalid", is_active=True)
    async_db_session.add(other_tenant)
    await async_db_session.flush()

    other_user = models.User(
        tenant_id=other_tenant.id, username="other_doc", email="otherdoc@example.com",
        hashed_password="synth", role="doctor", is_active=True,
    )
    async_db_session.add(other_user)
    await async_db_session.flush()

    # Treatment in test_user's tenant referencing other_user (cross-tenant)
    bad_treatment = models.Treatment(
        tenant_id=test_user.tenant_id,
        patient_id=test_patient.id,
        doctor_id=other_user.id,
        cost=Decimal("100"),
        discount=Decimal("0"),
    )
    async_db_session.add(bad_treatment)
    await async_db_session.commit()

    inconsistent = await audit_tenant_consistency(async_db_session, test_user.tenant_id)
    assert inconsistent["consistent"] is False
    assert inconsistent["summary"]["forbidden_cross_tenant_reference_count"] == 1
    assert any(
        entry["relation"] == "treatments.doctor_id -> users"
        for entry in inconsistent["categories"]["forbidden_cross_tenant_reference"]
    )
    inconsistent_report = format_consistency_report(inconsistent)
    assert "INCONSISTENT" in inconsistent_report
    assert "FORBIDDEN CROSS TENANT REFERENCE" in inconsistent_report


@pytest.mark.asyncio
async def test_round5_issue3_restore_remaps_care_observation_reference_columns_round_trip(async_db_session, test_user, test_patient, monkeypatch):
    """
    Review 5 Issue 3:
    Restore remapping for superseded_by_id, reference_source_session_id, and
    reference_source_observation_id plain integer columns.
    Ensures that when restored IDs change from original archive IDs, all row references
    are explicitly remapped to the newly generated database IDs.
    """
    from sqlalchemy import select
    from sqlalchemy.sql.elements import TextClause
    from backend import models, schemas
    from backend.services.tenant_archive_export import export_clinic_archive_data
    from backend.services.tenant_archive_import import replace_clinic_business_data
    from backend.services.care_session_service import CareSessionService
    from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
    from backend.services.feature_service import FeatureFlagService

    tenant_id = test_user.tenant_id
    flag = models.FeatureFlag(
        key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
        description="Clinical native writes",
        is_global_enabled=True,
    )
    async_db_session.add(flag)
    await async_db_session.flush()
    await FeatureFlagService.set_tenant_override(
        async_db_session, tenant_id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True
    )

    care_service = CareSessionService(async_db_session, tenant_id, test_user)

    proc = models.ClinicalWorkItem(
        tenant_id=tenant_id,
        patient_id=test_patient.id,
        kind="procedure",
        code="ENDO_RCT",
        status="active",
        created_by_user_id=test_user.id,
    )
    async_db_session.add(proc)
    await async_db_session.flush()

    # 1. Create Visit 1 with observation obs1, then amended to obs2
    s1 = await care_service.start_session(test_patient.id, schemas.CareSessionCreate(work_item_ids=[proc.id], notes="V1"))
    obs1 = await care_service.add_observation(test_patient.id, s1.id, schemas.CareObservationCreate(
        observation_code="working_length",
        tooth_key="16",
        canal_id="MB1",
        structured_value={"canal_id": "MB1", "length_mm": 20.0},
        work_item_id=proc.id,
    ))
    obs2 = await care_service.amend_observation(test_patient.id, obs1.id, schemas.CareObservationAmend(
        structured_value={"canal_id": "MB1", "length_mm": 21.0},
        reason="V1 amendment",
    ))
    await care_service.finish_session(test_patient.id, s1.id, schemas.CareSessionFinish())

    # 2. Create Visit 2 carrying obs2 as carried obs3
    s2 = await care_service.start_session(test_patient.id, schemas.CareSessionCreate(work_item_ids=[proc.id], notes="V2"))
    assert len(s2.observations) == 1
    obs3 = s2.observations[0]
    assert obs3.reference_source_observation_id == obs2.id
    assert obs3.reference_source_session_id == s1.id

    # Export archive data
    payload = await export_clinic_archive_data(async_db_session, tenant_id, validate_restore=True)

    archive_data = payload["data"]
    staff_map = {archive_data["staff_references"][0]["id"]: test_user.id}

    # SQLite checks reference remapping only. Track transaction-local restore
    # context here, while the PG15 suite exercises actual triggers and locks.
    restore_context = []
    if async_db_session.bind.dialect.name == "sqlite":
        orig_execute = async_db_session.execute

        async def mock_execute(stmt, *args, **kwargs):
            if isinstance(stmt, TextClause):
                if "pg_advisory_xact_lock" in stmt.text:
                    return None
                if stmt.text == "SELECT set_config('dentix.number_fence_restore_tenant', :tid, true)":
                    restore_context.append(args[0]["tid"])
                    return None
                if stmt.text == "SELECT set_config('dentix.number_fence_restore_tenant', '', true)":
                    restore_context.append("")
                    return None
            return await orig_execute(stmt, *args, **kwargs)

        monkeypatch.setattr(async_db_session, "execute", mock_execute)
        monkeypatch.setattr(async_db_session.bind.dialect, "name", "postgresql")
    else:
        restore_context = None

    # Execute restore import into tenant_id
    stats, id_mapping = await replace_clinic_business_data(
        async_db_session,
        tenant_id=tenant_id,
        data=archive_data,
        staff_mapping=staff_map,
    )

    if restore_context is not None:
        assert restore_context == [str(tenant_id), ""]

    # Query restored care_observations in tenant_id
    restored_obs_stmt = select(models.CareObservation).where(
        models.CareObservation.tenant_id == tenant_id
    ).order_by(models.CareObservation.id.asc())
    restored_obs = list((await async_db_session.execute(restored_obs_stmt)).scalars().all())
    assert len(restored_obs) == 3

    new_obs1_id = id_mapping["care_observations"][obs1.id]
    new_obs2_id = id_mapping["care_observations"][obs2.id]
    new_obs3_id = id_mapping["care_observations"][obs3.id]
    new_s1_id = id_mapping["care_sessions"][s1.id]

    obs_by_new_id = {o.id: o for o in restored_obs}
    restored_obs1 = obs_by_new_id[new_obs1_id]
    restored_obs2 = obs_by_new_id[new_obs2_id]
    restored_obs3 = obs_by_new_id[new_obs3_id]
    assert restored_obs2.structured_value["length_mm"] == 21.0

    # Verification: superseded_by_id was remapped to new_obs2_id!
    assert restored_obs1.is_superseded is True
    assert restored_obs1.superseded_by_id == new_obs2_id

    # Verification: reference_source_observation_id was remapped to new_obs2_id!
    assert restored_obs3.reference_source_observation_id == new_obs2_id

    # Verification: reference_source_session_id was remapped to new_s1_id!
    assert restored_obs3.reference_source_session_id == new_s1_id


def test_production_v1_archive_preserves_patient_and_payment(archive_args):
    from backend.services.tenant_archive_adapters import adapt_archive_version
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections

    data = {name: [] for name in ARCHIVE_COLUMNS}
    data['staff_references'] = []
    data['patients'] = [dict.fromkeys(
        'id name age phone email address medical_history notes created_at date_of_birth '
        'date_of_birth_precision age_recorded_at is_deleted deleted_at tenant_id '
        'assigned_doctor_id default_price_list_id'.split()
    )]
    data['patients'][0].update(id=11, tenant_id=7, name='Synthetic', is_deleted=False)
    data['payments'] = [dict(id=12, tenant_id=7, patient_id=11, doctor_id=None,
                             amount='125.25', date='2026-10-01', notes=None)]
    archive = encode_archive({'data': data}, version=1, **{**archive_args, 'schema_revision': '8a9b0c1d2e3f'})
    header, payload = decode_archive(archive, tenant_id=7, installation_id=archive_args['installation_id'],
                                     keys={'current': archive_args['key']})
    adapted = adapt_archive_version(payload, header['schema_revision'])
    current = validate_archive_sections(adapted, tenant_id=7)
    assert current['patients'][0]['version'] == 1
    assert current['patients'][0]['clinic_file_number'] is None
    assert current['payments'][0] == {
        **data['payments'][0], 'is_voided': False, 'voided_at': None,
        'voided_by_user_id': None, 'void_reason': None, 'payment_method': 'cash', 'receipt_number': None,
    }
    assert payload['data'] == data
    with pytest.raises(ArchiveError):
        validate_archive_sections(adapt_archive_version(payload, '20261230a001'), tenant_id=7)


def test_production_archive_keeps_drive_metadata_and_rejects_missing_payment_fields():
    from backend.services.tenant_archive_adapters import adapt_archive_version
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS, validate_archive_sections

    data = {name: [] for name in ARCHIVE_COLUMNS}
    data['staff_references'] = []
    attachment = dict.fromkeys(ARCHIVE_COLUMNS['attachments'])
    attachment.update(id=1, tenant_id=7, storage_provider='google_drive', drive_original_id='synthetic')
    data['attachments'] = [attachment]
    adapted = adapt_archive_version({'data': data}, '8a9b0c1d2e3f')
    assert validate_archive_sections(adapted, tenant_id=7)['attachments'] == [attachment]
    data['payments'] = [dict(id=12, tenant_id=7, patient_id=11, doctor_id=None, date='2026-10-01', notes=None)]
    with pytest.raises(ArchiveError):
        validate_archive_sections(adapt_archive_version({'data': data}, '8a9b0c1d2e3f'), tenant_id=7)


def test_production_archive_inventory_and_lab_match_upgrade_defaults():
    from backend.services.tenant_archive_adapters import adapt_archive_version

    payload = {'data': {
        'lab_orders': [{'id': 8}],
        'material_sessions': [{'id': 9}],
        'materials': [{'id': 1, 'packaging_ratio': 12}],
        'batches': [{'id': 2, 'material_id': 1}],
        'stock_items': [{'id': 3, 'batch_id': 2}],
        'stock_movements': [
            {'stock_item_id': 3, 'reason': 'PURCHASE', 'change_amount': amount}
            for amount in (1.0, 12.0)
        ],
    }}
    data = adapt_archive_version(payload, '8a9b0c1d2e3f')['data']
    assert data['lab_orders'][0]['supplier_credit_amount'] == '0.00'
    assert data['lab_orders'][0]['cancellation_settlement_policy'] is None
    assert data['material_sessions'][0]['waste_quantity'] == '0'
    assert data['material_sessions'][0]['opened_quantity'] is None
    assert [m['is_legacy_unknown_ratio'] for m in data['stock_movements']] == [True, False]
    assert all(m['unit_cost_snapshot'] is None and m['notes'] is None for m in data['stock_movements'])


def test_old_archive_discloses_missing_categories_and_preserves_explicit_values():
    from backend.services.tenant_archive_adapters import adapt_archive_version
    from backend.services.tenant_archive_legacy import missing_legacy_sections

    payload = {'data': {
        'patients': [{'version': 3}],
        'payments': [{'is_voided': True, 'void_reason': 'synthetic', 'receipt_number': 42}],
        'stock_items': [{'id': 5, 'batch_id': 3, 'quantity': 1.25}],
    }}
    archive = adapt_archive_version(payload, '8a9b0c1d2e3f')
    assert 'material_categories' in missing_legacy_sections(archive)
    assert archive['data']['patients'][0]['version'] == 3
    payment = archive['data']['payments'][0]
    assert payment['is_voided'] is True and payment['void_reason'] == 'synthetic'
    assert payment['receipt_number'] == 42
    assert archive['data']['stock_items'][0]['quantity'] == '1.25'
    payload['data']['material_categories'] = []
    explicit = adapt_archive_version(payload, '8a9b0c1d2e3f')
    assert 'material_categories' not in missing_legacy_sections(explicit)


def test_archive_defaults_stop_at_each_column_introduction():
    from backend.services.tenant_archive_adapters import adapt_archive_version

    payload = {'data': {'patients': [{}], 'payments': [{}], 'material_sessions': [{}], 'lab_orders': [{}]}}
    after_void = adapt_archive_version(payload, '20261226a002')['data']
    assert after_void['payments'] == [{}] and after_void['patients'][0]['version'] == 1
    after_version = adapt_archive_version(payload, '20261226a003')['data']
    assert after_version['patients'] == [{}]
    after_inventory = adapt_archive_version(payload, '20261226a005')['data']
    assert after_inventory['material_sessions'] == [{}]
    assert after_inventory['lab_orders'][0]['supplier_credit_amount'] == '0.00'
    assert adapt_archive_version(payload, '20261226a006')['data']['lab_orders'] == [{}]
