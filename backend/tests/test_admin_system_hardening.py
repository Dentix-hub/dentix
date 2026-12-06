"""Targeted hardening tests for PUT /api/v1/admin/settings/{key} and GET /api/v1/admin/backup."""

import json

from backend import models
from backend.services.secret_service import GOOGLE_SUPER_ADMIN_TOKEN_KEY


def test_update_system_setting_writes_audit_log_on_create_and_update(
    client, db_session, super_admin_user, super_admin_headers
):
    create_resp = client.put(
        "/api/v1/admin/settings/maintenance_mode",
        headers=super_admin_headers,
        json={
            "key": "maintenance_mode",
            "value": "true",
            "updated_at": "2026-12-06T00:00:00Z",
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    assert create_resp.json()["value"] == "true"

    update_resp = client.put(
        "/api/v1/admin/settings/maintenance_mode",
        headers=super_admin_headers,
        json={
            "key": "maintenance_mode",
            "value": "false",
            "updated_at": "2026-12-06T00:01:00Z",
        },
    )
    assert update_resp.status_code == 200, update_resp.text
    assert update_resp.json()["value"] == "false"

    db_session.expire_all()
    logs = (
        db_session.query(models.AuditLog)
        .filter(models.AuditLog.entity_type == "system_setting")
        .order_by(models.AuditLog.id.asc())
        .all()
    )
    assert len(logs) == 2

    assert logs[0].action == "create"
    assert logs[0].performed_by_id == super_admin_user.id
    assert "maintenance_mode" in (logs[0].details or "")
    assert json.loads(logs[0].new_value) == {"key": "maintenance_mode", "value": "true"}

    assert logs[1].action == "update"
    assert logs[1].performed_by_id == super_admin_user.id
    assert "maintenance_mode" in (logs[1].details or "")
    assert json.loads(logs[1].old_value) == {"key": "maintenance_mode", "value": "true"}
    assert json.loads(logs[1].new_value) == {"key": "maintenance_mode", "value": "false"}


def test_update_system_setting_redacts_sensitive_looking_key_values_in_audit_log(
    client, db_session, super_admin_headers
):
    secret_val = "super-secret-value-999"
    resp = client.put(
        "/api/v1/admin/settings/custom_webhook_secret",
        headers=super_admin_headers,
        json={
            "key": "custom_webhook_secret",
            "value": secret_val,
            "updated_at": "2026-12-06T00:00:00Z",
        },
    )
    assert resp.status_code == 200, resp.text

    db_session.expire_all()
    logs = (
        db_session.query(models.AuditLog)
        .filter(models.AuditLog.entity_type == "system_setting")
        .all()
    )
    assert len(logs) == 1
    entry = logs[0]
    assert "custom_webhook_secret" in (entry.details or "")
    assert secret_val not in (entry.details or "")
    assert secret_val not in (entry.old_value or "")
    assert secret_val not in (entry.new_value or "")
    assert json.loads(entry.new_value) == {"key": "custom_webhook_secret", "value": "[REDACTED]"}


def test_update_system_setting_still_rejects_sensitive_key(
    client, db_session, super_admin_headers
):
    resp = client.put(
        f"/api/v1/admin/settings/{GOOGLE_SUPER_ADMIN_TOKEN_KEY}",
        headers=super_admin_headers,
        json={
            "key": GOOGLE_SUPER_ADMIN_TOKEN_KEY,
            "value": "bad-override",
            "updated_at": "2026-12-06T00:00:00Z",
        },
    )
    assert resp.status_code == 400, resp.text
    assert "Sensitive settings" in resp.json()["detail"]

    db_session.expire_all()
    logs = (
        db_session.query(models.AuditLog)
        .filter(models.AuditLog.entity_type == "system_setting")
        .all()
    )
    assert logs == []
