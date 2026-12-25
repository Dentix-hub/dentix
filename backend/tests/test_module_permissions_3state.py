"""PR-1B: 3-state RBAC module permissions, anti-escalation, and visibility tests."""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend import models
from backend.auth import create_access_token
from backend.core.permissions import (
    MODULE_KEYS,
    MODULE_PERMISSIONS,
    NON_ESCALATABLE_PERMISSIONS,
    ROLE_BOUND_FINANCE_EXTRAS,
    ROLE_PERMISSIONS,
    Permission,
    Role,
    default_module_access_for_role,
    require_permission,
    resolve_user_module_access,
    resolve_user_permissions,
)


def _v2(modules: dict[str, str], *, as_json: bool = True):
    payload = {"version": 2, "modules": modules}
    return json.dumps(payload) if as_json else payload


def _user(role: str = "doctor", permissions=None, user_id: int = 1, tenant_id: int = 1):
    return SimpleNamespace(
        id=user_id,
        role=role,
        permissions=permissions,
        tenant_id=tenant_id,
        username=f"{role}_{user_id}",
    )


def _headers_for(user: models.User) -> dict[str, str]:
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return {"Authorization": f"Bearer {token}"}


def _perm_checker(permission: Permission):
    return require_permission(permission)


def _assert_checker_allows(checker, user):
    assert checker(current_user=user) is user


def _assert_checker_denies(checker, user):
    with pytest.raises(HTTPException) as exc_info:
        checker(current_user=user)
    assert exc_info.value.status_code == 403


@pytest.mark.parametrize("module", MODULE_KEYS)
def test_all_modules_x_three_states(module):
    read_perms = MODULE_PERMISSIONS[module]["read"]
    write_perms = MODULE_PERMISSIONS[module]["write"]
    read_perm = sorted(read_perms, key=lambda p: p.value)[0]
    write_only = sorted(write_perms - read_perms, key=lambda p: p.value)
    write_perm = write_only[0] if write_only else sorted(write_perms, key=lambda p: p.value)[0]
    read_checker = _perm_checker(read_perm)
    write_checker = _perm_checker(write_perm)

    none_user = _user(role="assistant", permissions=_v2({module: "none"}))
    # Explicit v2 map defaults unlisted modules to none, so even role defaults vanish.
    assert resolve_user_module_access(none_user)[module] == "none"
    _assert_checker_denies(read_checker, none_user)
    _assert_checker_denies(write_checker, none_user)

    read_user = _user(role="assistant", permissions=_v2({module: "read"}))
    assert resolve_user_module_access(read_user)[module] == "read"
    assert resolve_user_permissions(read_user) == read_perms
    _assert_checker_allows(read_checker, read_user)
    if write_only:
        _assert_checker_denies(write_checker, read_user)
    else:
        # AI read and write both map to AI_CHAT by contract.
        _assert_checker_allows(write_checker, read_user)

    write_user = _user(role="assistant", permissions=_v2({module: "write"}))
    assert resolve_user_module_access(write_user)[module] == "write"
    assert resolve_user_permissions(write_user) == write_perms
    _assert_checker_allows(read_checker, write_user)
    _assert_checker_allows(write_checker, write_user)


@pytest.mark.parametrize(
    "role",
    ["doctor", "receptionist", "nurse", "assistant", "accountant", "manager"],
)
@pytest.mark.parametrize(
    "legacy_permissions",
    [
        None,
        "",
        [],
        ["patient:read", "inventory:manage"],
        "patient:read",
        json.dumps(["patient:read", "inventory:manage"]),
        {"legacy": ["ignored"]},
    ],
)
def test_backward_compatible_fallback_to_role_permissions(role, legacy_permissions):
    user = _user(role=role, permissions=legacy_permissions)
    assert resolve_user_permissions(user) == ROLE_PERMISSIONS[Role(role)]
    assert resolve_user_module_access(user) == default_module_access_for_role(role)


@pytest.mark.parametrize("role", ["admin", "super_admin"])
def test_admin_roles_bypass_v2_restrictions(role):
    all_none = _user(role=role, permissions=_v2({module: "none" for module in MODULE_KEYS}))
    assert resolve_user_permissions(all_none) == ROLE_PERMISSIONS[Role(role)]
    assert resolve_user_module_access(all_none) == {module: "write" for module in MODULE_KEYS}


@pytest.mark.parametrize(
    "role",
    ["doctor", "receptionist", "nurse", "assistant", "accountant", "manager"],
)
def test_non_admin_v2_never_gains_non_escalatable_permissions(role):
    user = _user(role=role, permissions=_v2({module: "write" for module in MODULE_KEYS}))
    resolved = resolve_user_permissions(user)
    assert resolved.isdisjoint(NON_ESCALATABLE_PERMISSIONS)
    assert Permission.SYSTEM_CONFIG not in resolved


def test_role_bound_finance_extras_require_write_and_base_role():
    manager_write = _user("manager", _v2({"finance": "write"}))
    manager_write_perms = resolve_user_permissions(manager_write)
    assert ROLE_BOUND_FINANCE_EXTRAS <= manager_write_perms

    manager_read = _user("manager", _v2({"finance": "read"}))
    manager_read_perms = resolve_user_permissions(manager_read)
    assert manager_read_perms.isdisjoint(ROLE_BOUND_FINANCE_EXTRAS)

    accountant_write = _user("accountant", _v2({"finance": "write"}))
    accountant_write_perms = resolve_user_permissions(accountant_write)
    assert Permission.PAYMENT_VOID in accountant_write_perms
    assert Permission.PATIENT_ACCOUNT_ADJUST not in accountant_write_perms

    doctor_write = _user("doctor", _v2({"finance": "write"}))
    doctor_write_perms = resolve_user_permissions(doctor_write)
    assert doctor_write_perms.isdisjoint(ROLE_BOUND_FINANCE_EXTRAS)


@pytest.mark.parametrize("role", ["doctor", "nurse", "manager"])
def test_role_bound_inventory_session_extras_for_clinical_roles(role):
    read_user = _user(role, _v2({"inventory": "read"}))
    assert resolve_user_module_access(read_user)["inventory"] == "read"
    read_perms = resolve_user_permissions(read_user)
    assert Permission.INVENTORY_SESSION_USE in read_perms
    assert Permission.INVENTORY_MANAGE not in read_perms

    none_user = _user(role, _v2({"inventory": "none"}))
    assert Permission.INVENTORY_SESSION_USE not in resolve_user_permissions(none_user)

    assistant_read = _user("assistant", _v2({"inventory": "read"}))
    assert Permission.INVENTORY_SESSION_USE not in resolve_user_permissions(assistant_read)


def test_users_me_returns_effective_permissions_and_module_access(
    client, auth_headers, db_session, test_user
):
    test_user.permissions = _v2({"patients": "read", "labs": "write", "clinical": "none"})
    db_session.add(test_user)
    db_session.commit()

    response = client.get("/api/v1/users/me", headers=auth_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["effective_permissions"] == sorted(
        [
            Permission.PATIENT_READ.value,
            Permission.PATIENT_SEARCH.value,
            Permission.LAB_READ.value,
            Permission.LAB_WRITE.value,
        ]
    )
    assert data["module_access"] == {
        "patients": "read",
        "appointments": "none",
        "clinical": "none",
        "finance": "none",
        "reports": "none",
        "inventory": "none",
        "labs": "write",
        "ai": "none",
    }


@pytest.mark.parametrize("session_path", ["/api/v1/auth/session", "/api/auth/session"])
def test_auth_session_returns_effective_permissions_and_module_access(
    client, auth_headers, db_session, test_user, session_path
):
    test_user.permissions = _v2({"inventory": "read", "ai": "write"})
    db_session.add(test_user)
    db_session.commit()

    response = client.get(session_path, headers=auth_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["effective_permissions"] == sorted(
        [
            Permission.INVENTORY_READ.value,
            Permission.INVENTORY_SESSION_USE.value,
            Permission.AI_CHAT.value,
        ]
    )
    assert data["module_access"]["inventory"] == "read"
    assert data["module_access"]["ai"] == "write"
    assert set(data["module_access"]) == set(MODULE_KEYS)


@pytest.mark.parametrize(
    "invalid_permissions",
    [
        {"version": 2, "modules": {"unknown_module": "read"}},
        {"version": 2, "modules": {"patients": "admin"}},
        {"version": 1, "modules": {"patients": "read"}},
        {"version": 2, "modules": ["patients"]},
        {"version": 2},
        [123],
    ],
)
def test_invalid_permissions_payload_returns_422(
    client, admin_headers, db_session, test_user, invalid_permissions
):
    response = client.put(
        f"/api/v1/users/{test_user.id}",
        json={"permissions": invalid_permissions},
        headers=admin_headers,
    )
    assert response.status_code == 422, response.text


def test_valid_v2_permissions_payload_is_accepted_and_persisted(
    client, admin_headers, db_session, test_user
):
    response = client.put(
        f"/api/v1/users/{test_user.id}",
        json={"permissions": {"version": 2, "modules": {"inventory": "read"}}},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    refreshed = db_session.get(models.User, test_user.id)
    stored = json.loads(refreshed.permissions)
    assert stored == {"version": 2, "modules": {"inventory": "read"}}
    data = response.json()["data"]
    assert data["module_access"]["inventory"] == "read"
    assert data["module_access"]["patients"] == "none"


def test_patients_router_enforces_read_and_write_states(
    client, db_session, test_tenant, test_user, test_patient
):
    doctor = models.User(
        username="module_patients_doc",
        email="module_patients_doc@test.com",
        hashed_password="fake",
        role="doctor",
        tenant_id=test_tenant.id,
        is_active=True,
    )
    db_session.add(doctor)
    db_session.commit()
    db_session.refresh(doctor)

    doctor.permissions = _v2({"patients": "read"})
    db_session.add(doctor)
    db_session.commit()
    headers = _headers_for(doctor)

    assert client.get("/api/v1/patients", headers=headers).status_code == 200
    write_denied = client.delete("/api/v1/patients/999999", headers=headers)
    assert write_denied.status_code == 403

    doctor.permissions = _v2({"patients": "write"})
    db_session.add(doctor)
    db_session.commit()
    # Passes RBAC and reaches the 404 not-found path for the missing patient.
    write_allowed = client.delete("/api/v1/patients/999999", headers=headers)
    assert write_allowed.status_code == 404


def test_laboratories_router_uses_lab_permissions(
    client, db_session, test_tenant
):
    nurse = models.User(
        username="module_lab_nurse",
        email="module_lab_nurse@test.com",
        hashed_password="fake",
        role="nurse",
        tenant_id=test_tenant.id,
        is_active=True,
    )
    db_session.add(nurse)
    db_session.commit()
    db_session.refresh(nurse)

    nurse.permissions = _v2({"labs": "read"})
    db_session.add(nurse)
    db_session.commit()
    headers = _headers_for(nurse)

    assert client.get("/api/v1/laboratories", headers=headers).status_code == 200
    assert (
        client.delete("/api/v1/laboratories/999999", headers=headers).status_code == 403
    )

    nurse.permissions = _v2({"labs": "write"})
    db_session.add(nurse)
    db_session.commit()
    assert client.get("/api/v1/laboratories", headers=headers).status_code == 200
    assert (
        client.delete("/api/v1/laboratories/999999", headers=headers).status_code == 404
    )


def test_same_tenant_hidden_patient_returns_403_and_cross_tenant_returns_404(
    client, db_session, test_tenant, test_user, test_patient
):
    other_doctor = models.User(
        username="visibility_other_doc",
        email="visibility_other_doc@test.com",
        hashed_password="fake",
        role="doctor",
        tenant_id=test_tenant.id,
        is_active=True,
    )
    other_tenant = models.Tenant(name="Visibility Cross Tenant", is_active=True)
    db_session.add_all([other_doctor, other_tenant])
    db_session.commit()
    db_session.refresh(other_doctor)
    db_session.refresh(other_tenant)

    hidden_patient = models.Patient(
        name="Hidden Same Tenant Patient",
        phone="01000000001",
        tenant_id=test_tenant.id,
        assigned_doctor_id=test_user.id,
    )
    cross_patient = models.Patient(
        name="Cross Tenant Patient",
        phone="01000000002",
        tenant_id=other_tenant.id,
        assigned_doctor_id=other_doctor.id,
    )
    db_session.add_all([hidden_patient, cross_patient])
    db_session.commit()
    db_session.refresh(hidden_patient)
    db_session.refresh(cross_patient)

    headers = _headers_for(other_doctor)

    forbidden = client.get(f"/api/v1/patients/{hidden_patient.id}", headers=headers)
    assert forbidden.status_code == 403, forbidden.text
    assert forbidden.json()["detail"] == "Access denied for this patient"

    not_found = client.get(f"/api/v1/patients/{cross_patient.id}", headers=headers)
    assert not_found.status_code == 404, not_found.text
    assert not_found.json()["detail"] == "Patient not found"
