"""RBAC regression tests for support feedback & super-admin inbox endpoints."""

import pytest

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.core.permissions import Role
from backend.routers import support as support_router

NON_SUPER_ADMIN_ROLES = [role.value for role in Role if role != Role.SUPER_ADMIN]


def _make_user_with_role(db_session, tenant_id: int, role: str, suffix: str) -> tuple[models.User, dict[str, str]]:
    user = models.User(
        username=f"support_{role}_{suffix}",
        email=f"support_{role}_{suffix}@example.com",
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
    return user, {"Authorization": f"Bearer {token}"}


def _seed_message(db_session, user_id: int, tenant_id: int) -> models.SupportMessage:
    msg = models.SupportMessage(
        user_id=user_id,
        tenant_id=tenant_id,
        subject="Printer offline",
        message="Cannot print prescription",
        priority="normal",
        status="unread",
    )
    db_session.add(msg)
    db_session.commit()
    db_session.refresh(msg)
    return msg


def test_feedback_submission_requires_auth_and_allows_clinic_roles(
    client, db_session, test_tenant, monkeypatch
):
    sent_emails = []
    monkeypatch.setattr(
        support_router,
        "send_connection_email_flow",
        lambda **kwargs: sent_emails.append(kwargs),
    )

    client.cookies.set("csrf_token", "test-csrf-token")
    try:
        unauth = client.post(
            "/api/v1/support/feedback",
            json={"subject": "Anon", "message": "Blocked", "priority": "normal"},
            headers={"X-CSRF-Token": "test-csrf-token"},
        )
        assert unauth.status_code == 401
    finally:
        client.cookies.delete("csrf_token")

    for idx, role in enumerate(("doctor", "admin", "manager", "receptionist")):
        _, headers = _make_user_with_role(db_session, test_tenant.id, role, f"fb_{idx}")
        resp = client.post(
            "/api/v1/support/feedback",
            json={
                "subject": f"Issue from {role}",
                "message": "Need assistance",
                "priority": "normal",
            },
            headers=headers,
        )
        assert resp.status_code == 200, f"{role}: {resp.text}"
        body = resp.json()
        assert body["subject"] == f"Issue from {role}"
        assert body["status"] == "unread"

    assert len(sent_emails) == 4


def test_support_inbox_endpoints_require_authentication(client, db_session, test_tenant, test_user):
    msg = _seed_message(db_session, test_user.id, test_tenant.id)
    msg_id = msg.id

    assert client.get("/api/v1/support/messages").status_code == 401
    client.cookies.set("csrf_token", "test-csrf-token")
    try:
        csrf_headers = {"X-CSRF-Token": "test-csrf-token"}
        assert (
            client.put(
                f"/api/v1/support/messages/{msg_id}/status",
                params={"status": "read"},
                headers=csrf_headers,
            ).status_code
            == 401
        )
        assert (
            client.delete(f"/api/v1/support/messages/{msg_id}", headers=csrf_headers).status_code
            == 401
        )
    finally:
        client.cookies.delete("csrf_token")


@pytest.mark.parametrize("role", NON_SUPER_ADMIN_ROLES)
def test_support_inbox_endpoints_reject_all_non_super_admin_roles(
    client, db_session, test_tenant, test_user, role
):
    msg = _seed_message(db_session, test_user.id, test_tenant.id)
    msg_id = msg.id
    _, headers = _make_user_with_role(db_session, test_tenant.id, role, "deny")

    list_resp = client.get("/api/v1/support/messages", headers=headers)
    assert list_resp.status_code == 403, f"{role} list: {list_resp.text}"

    status_resp = client.put(
        f"/api/v1/support/messages/{msg_id}/status",
        params={"status": "read"},
        headers=headers,
    )
    assert status_resp.status_code == 403, f"{role} status: {status_resp.text}"

    delete_resp = client.delete(f"/api/v1/support/messages/{msg_id}", headers=headers)
    assert delete_resp.status_code == 403, f"{role} delete: {delete_resp.text}"

    db_session.expire_all()
    preserved = db_session.get(models.SupportMessage, msg_id)
    assert preserved is not None
    assert preserved.status == "unread"


def test_support_inbox_endpoints_allow_super_admin(
    client, db_session, test_tenant, test_user, super_admin_headers
):
    msg = _seed_message(db_session, test_user.id, test_tenant.id)
    msg_id = msg.id

    list_resp = client.get("/api/v1/support/messages", headers=super_admin_headers)
    assert list_resp.status_code == 200, list_resp.text
    ids = [item["id"] for item in list_resp.json()]
    assert msg_id in ids

    status_resp = client.put(
        f"/api/v1/support/messages/{msg_id}/status",
        params={"status": "read"},
        headers=super_admin_headers,
    )
    assert status_resp.status_code == 200, status_resp.text

    db_session.expire_all()
    updated = db_session.get(models.SupportMessage, msg_id)
    assert updated is not None
    assert updated.status == "read"

    delete_resp = client.delete(f"/api/v1/support/messages/{msg_id}", headers=super_admin_headers)
    assert delete_resp.status_code == 200, delete_resp.text

    db_session.expire_all()
    assert db_session.get(models.SupportMessage, msg_id) is None
