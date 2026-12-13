"""PR-2 RBAC matrix regression tests for dangerous operations and debug routes."""

import pytest

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.core.permissions import Role

NON_ADMIN_ROLES = [
    Role.MANAGER.value,
    Role.DOCTOR.value,
    Role.RECEPTIONIST.value,
    Role.NURSE.value,
    Role.ACCOUNTANT.value,
    Role.ASSISTANT.value,
]


def _headers_for_role(db_session, tenant_id: int, role: str, suffix: str) -> dict[str, str]:
    user = models.User(
        username=f"pr2_{role}_{suffix}",
        email=f"pr2_{role}_{suffix}@example.com",
        hashed_password=get_password_hash("testpass123"),
        role=role,
        tenant_id=tenant_id,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("role", NON_ADMIN_ROLES)
def test_dangerous_ops_and_debug_routes_reject_manager_and_lower_roles(
    client, db_session, test_tenant, test_patient, role
):
    headers = _headers_for_role(db_session, test_tenant.id, role, "deny")

    checks = [
        client.delete(f"/api/v1/patients/{test_patient.id}/permanent", headers=headers),
        client.delete(
            f"/api/v1/admin/tenants/{test_tenant.id}/purge-deleted-patients",
            headers=headers,
        ),
        client.get("/api/v1/settings/backup/status", headers=headers),
        client.get("/api/v1/settings/backup/export", headers=headers),
        client.get("/api/v1/settings/backup/image-operations", headers=headers),
        client.get("/api/v1/settings/drive/status", headers=headers),
        client.get("/api/v1/appointments/debug-errors", headers=headers),
        client.get("/api/v1/system/logs", headers=headers),
    ]

    for resp in checks:
        assert resp.status_code == 403, f"role={role} url={resp.request.url}: {resp.status_code} {resp.text}"

    db_session.expire_all()
    assert db_session.get(models.Patient, test_patient.id) is not None


def test_clinic_admin_can_run_clinic_danger_ops_but_not_debug_routes(
    client, db_session, test_tenant, test_patient, admin_headers
):
    assert client.get("/api/v1/appointments/debug-errors", headers=admin_headers).status_code == 403
    assert client.get("/api/v1/system/logs", headers=admin_headers).status_code == 403

    status_resp = client.get("/api/v1/settings/backup/status", headers=admin_headers)
    assert status_resp.status_code == 200, status_resp.text

    patient_id = test_patient.id
    hard_delete_resp = client.delete(
        f"/api/v1/patients/{patient_id}/permanent",
        headers=admin_headers,
    )
    assert hard_delete_resp.status_code == 200, hard_delete_resp.text

    db_session.expire_all()
    assert db_session.get(models.Patient, patient_id) is None

    soft_deleted = models.Patient(
        name="Archived Patient",
        phone="01011112222",
        age=25,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
        is_deleted=True,
    )
    db_session.add(soft_deleted)
    db_session.commit()
    db_session.refresh(soft_deleted)

    purge_resp = client.delete(
        f"/api/v1/admin/tenants/{test_tenant.id}/purge-deleted-patients",
        headers=admin_headers,
    )
    assert purge_resp.status_code == 200, purge_resp.text
    assert purge_resp.json()["data"]["purged_count"] == 1


def test_super_admin_can_access_debug_routes_and_purge(
    client, db_session, test_tenant, super_admin_headers
):
    assert (
        client.get("/api/v1/appointments/debug-errors", headers=super_admin_headers).status_code
        == 200
    )
    assert client.get("/api/v1/system/logs", headers=super_admin_headers).status_code == 200

    purge_resp = client.delete(
        f"/api/v1/admin/tenants/{test_tenant.id}/purge-deleted-patients",
        headers=super_admin_headers,
    )
    assert purge_resp.status_code == 200, purge_resp.text
