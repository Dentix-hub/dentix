"""QA-10/QA-11: clinic JSON backup completeness and archived patient restore."""

import os
from datetime import date, datetime, timezone

import pytest

from backend import models
from backend.auth import create_access_token
from backend.services.export_service import export_tenant_data
from backend.services.tenant_archive_legacy import adapt_legacy_json
from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS

FORMERLY_MISSING_SECTIONS = {
    "care_session_drafts",
    "care_session_procedures",
    "material_learning_logs",
    "procedure_chart_styles",
    "treatment_material_usages",
    "treatment_sessions",
}


def _auth_headers(user):
    token = create_access_token(
        {"sub": user.username, "tenant_id": user.tenant_id, "role": user.role}
    )
    return {"Authorization": f"Bearer {token}"}


async def _make_tenant(db, name):
    tenant = models.Tenant(name=name)
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    return tenant


async def _make_user(db, tenant, username, role="admin", is_deleted=False):
    user = models.User(
        tenant_id=tenant.id,
        username=username,
        hashed_password="not-a-real-hash",
        full_name=username,
        role=role,
        is_deleted=is_deleted,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def _make_patient(db, tenant, name, *, is_deleted=False, doctor_id=None):
    patient = models.Patient(
        tenant_id=tenant.id,
        name=name,
        assigned_doctor_id=doctor_id,
        is_deleted=is_deleted,
        deleted_at=datetime.now(timezone.utc) if is_deleted else None,
    )
    db.add(patient)
    await db.commit()
    await db.refresh(patient)
    return patient


def _ids(payload):
    return [row["id"] for row in payload]


@pytest.mark.asyncio
async def test_export_contains_every_archive_section_and_soft_deleted_rows(
    async_db_session, test_tenant, test_user, test_patient
):
    db = async_db_session
    archived_patient = await _make_patient(
        db, test_tenant, "Archived Patient", is_deleted=True, doctor_id=test_user.id
    )
    deleted_user = await _make_user(
        db, test_tenant, f"deleted-{test_user.username}", role="doctor", is_deleted=True
    )
    archived_appointment = models.Appointment(
        tenant_id=test_tenant.id,
        patient_id=archived_patient.id,
        doctor_id=test_user.id,
        date_time=datetime.now(timezone.utc).replace(tzinfo=None),
        is_deleted=True,
        deleted_at=datetime.now(timezone.utc),
    )
    archived_treatment = models.Treatment(
        tenant_id=test_tenant.id,
        patient_id=archived_patient.id,
        doctor_id=test_user.id,
        diagnosis="Archived treatment",
        is_deleted=True,
        deleted_at=datetime.now(timezone.utc),
    )
    category = models.MaterialCategory(
        tenant_id=test_tenant.id, name_en="QA category", name_ar="فئة"
    )
    db.add_all(
        [archived_appointment, archived_treatment, category]
    )
    await db.commit()
    await db.refresh(archived_appointment)
    await db.refresh(archived_treatment)
    await db.refresh(category)

    treatment_session = models.TreatmentSession(
        tenant_id=test_tenant.id,
        treatment_id=archived_treatment.id,
        session_date=date.today(),
        notes="session",
    )
    chart_style = models.ProcedureChartStyle(
        tenant_id=test_tenant.id,
        procedure_name="QA filling",
        template="REST_COMPOSITE",
        color_key="amber",
    )
    db.add_all([treatment_session, chart_style])
    await db.commit()
    await db.refresh(treatment_session)
    await db.refresh(chart_style)

    exported = await export_tenant_data(db, test_tenant.id)
    data = exported["data"]

    assert set(ARCHIVE_COLUMNS).issubset(data.keys())
    assert FORMERLY_MISSING_SECTIONS.issubset(data.keys())
    assert "material_categories" in data

    assert test_patient.id in _ids(data["patients"])
    assert archived_patient.id in _ids(data["patients"])
    assert archived_appointment.id in _ids(data["appointments"])
    assert archived_treatment.id in _ids(data["treatments"])
    assert deleted_user.id in _ids(data["users"])
    assert category.id in _ids(data["material_categories"])
    assert treatment_session.id in _ids(data["treatment_sessions"])
    assert chart_style.id in _ids(data["procedure_chart_styles"])

    # The legacy adapter must accept a fresh, complete JSON export without
    # reporting any missing section (ensure_missing_sections_empty is a no-op).
    adapted = adapt_legacy_json(exported, tenant_id=test_tenant.id)
    assert adapted["missing_sections"] == []
    assert adapted["data"]["tooth_status"] == data["tooth_status"]


def test_archived_patient_scope_and_restore(
    client, test_tenant, test_patient, admin_headers
):
    archive_response = client.delete(
        f"/api/v1/patients/{test_patient.id}", headers=admin_headers
    )
    assert archive_response.status_code == 200, archive_response.text

    default_list = client.get("/api/v1/patients", headers=admin_headers)
    assert default_list.status_code == 200, default_list.text
    assert test_patient.id not in _ids(default_list.json()["data"])

    archived_list = client.get(
        "/api/v1/patients?scope=archived", headers=admin_headers
    )
    assert archived_list.status_code == 200, archived_list.text
    assert test_patient.id in _ids(archived_list.json()["data"])

    restore_response = client.post(
        f"/api/v1/patients/{test_patient.id}/restore", headers=admin_headers
    )
    assert restore_response.status_code == 200, restore_response.text
    assert restore_response.json()["message"] == "Patient restored successfully"

    default_after = client.get("/api/v1/patients", headers=admin_headers)
    assert test_patient.id in _ids(default_after.json()["data"])
    archived_after = client.get(
        "/api/v1/patients?scope=archived", headers=admin_headers
    )
    assert test_patient.id not in _ids(archived_after.json()["data"])


def test_restore_is_idempotent_for_active_patient(
    client, test_patient, admin_headers
):
    response = client.post(
        f"/api/v1/patients/{test_patient.id}/restore", headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["message"] == "Patient is already active"


@pytest.mark.asyncio
async def test_archived_patient_cross_tenant_isolation(
    client, async_db_session, test_tenant, test_patient, admin_headers
):
    archive_response = client.delete(
        f"/api/v1/patients/{test_patient.id}", headers=admin_headers
    )
    assert archive_response.status_code == 200, archive_response.text

    other_tenant = await _make_tenant(async_db_session, "Other QA Clinic")
    other_admin = await _make_user(
        async_db_session, other_tenant, "other-qa-admin", role="admin"
    )
    other_headers = _auth_headers(other_admin)

    archived_list = client.get(
        "/api/v1/patients?scope=archived", headers=other_headers
    )
    assert archived_list.status_code == 200, archived_list.text
    assert test_patient.id not in _ids(archived_list.json()["data"])

    restore_response = client.post(
        f"/api/v1/patients/{test_patient.id}/restore", headers=other_headers
    )
    assert restore_response.status_code == 404, restore_response.text

    async_db_session.expire_all()
    still_archived = await async_db_session.get(models.Patient, test_patient.id)
    assert still_archived.is_deleted is True
    assert still_archived.tenant_id == test_tenant.id


def test_restore_requires_patient_delete_permission(
    client, test_patient, admin_headers, auth_headers
):
    archive_response = client.delete(
        f"/api/v1/patients/{test_patient.id}", headers=admin_headers
    )
    assert archive_response.status_code == 200, archive_response.text

    forbidden = client.post(
        f"/api/v1/patients/{test_patient.id}/restore", headers=auth_headers
    )
    assert forbidden.status_code == 403, forbidden.text


@pytest.mark.asyncio
async def test_json_export_legacy_adapt_validate_round_trip_on_postgres(
    async_db_session, test_tenant, test_user, test_patient
):
    db = async_db_session
    # backend/tests/conftest.py overwrites DATABASE_URL with SQLite while
    # preserving the original PostgreSQL URL in TEST_DATABASE_URL.
    postgres_urls = (
        os.environ.get("TEST_DATABASE_URL", ""),
        os.environ.get("DATABASE_URL", ""),
    )
    if not any(
        url.startswith(("postgresql://", "postgres://")) for url in postgres_urls
    ):
        pytest.skip("PostgreSQL-only archive round-trip test")

    from backend.services.tenant_archive_registry import validate_archive_compatibility

    archived_patient = await _make_patient(
        db, test_tenant, "PG Archived Patient", is_deleted=True, doctor_id=test_user.id
    )
    treatment = models.Treatment(
        tenant_id=test_tenant.id,
        patient_id=archived_patient.id,
        doctor_id=test_user.id,
        diagnosis="PG archived treatment",
        is_deleted=True,
        deleted_at=datetime.now(timezone.utc),
    )
    db.add(treatment)
    await db.commit()
    await db.refresh(treatment)
    db.add_all(
        [
            models.TreatmentSession(
                tenant_id=test_tenant.id,
                treatment_id=treatment.id,
                session_date=date.today(),
            ),
            models.ProcedureChartStyle(
                tenant_id=test_tenant.id,
                procedure_name="PG procedure",
                template="ENDO_RCT",
                color_key="blue",
            ),
        ]
    )
    await db.commit()

    exported = await export_tenant_data(db, test_tenant.id)
    adapted = adapt_legacy_json(exported, tenant_id=test_tenant.id)
    data, _staff_mapping = await validate_archive_compatibility(
        db, adapted, tenant_id=test_tenant.id
    )
    assert archived_patient.id in _ids(data["patients"])
    assert treatment.id in _ids(data["treatments"])
    assert len(data["treatment_sessions"]) >= 1
    assert len(data["procedure_chart_styles"]) >= 1
