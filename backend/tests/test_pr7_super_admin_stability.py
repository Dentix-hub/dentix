"""PR-7 regression tests for super-admin stability, caching, OAuth redirect, backup stream, and CSV sanitization."""

import csv
import io
import json
from datetime import datetime, timedelta, timezone

import anyio

from backend import models
from backend.core.cache import cache
from backend.database import get_async_db
from backend.main import app
from backend.routers import settings as settings_router
from backend.services.health_monitoring_service import HealthMonitoringService


def test_health_score_handles_naive_and_aware_backup_timestamps(client):
    async def _run():
        now_utc = datetime.now(timezone.utc)
        async for session in app.dependency_overrides[get_async_db]():
            # 1. Recent naive UTC backup -> no AttributeError / TypeError and no stale backup alert
            session.add(
                models.BackgroundJob(
                    job_name="system_backup",
                    status="success",
                    completed_at=now_utc.replace(tzinfo=None) - timedelta(hours=2),
                )
            )
            await session.commit()

            healthy = await HealthMonitoringService.calculate_health_score(session)
            assert healthy["score"] == 100
            assert not any(a.get("type") == "backup" for a in healthy["alerts"])
            parsed_ts = datetime.fromisoformat(healthy["timestamp"])
            assert parsed_ts.tzinfo is not None

            # 2. Newer stale backup -> score drops by 20 with critical backup alert
            session.add(
                models.BackgroundJob(
                    job_name="system_backup",
                    status="success",
                    completed_at=now_utc.replace(tzinfo=None) - timedelta(days=3),
                )
            )
            await session.commit()
            # Order by completed_at desc will still return the 2h-old row; remove it first to isolate stale state
            from sqlalchemy import delete

            await session.execute(
                delete(models.BackgroundJob).where(
                    models.BackgroundJob.completed_at > now_utc.replace(tzinfo=None) - timedelta(days=1)
                )
            )
            await session.commit()

            stale = await HealthMonitoringService.calculate_health_score(session)
            assert stale["score"] == 80
            assert any(a.get("type") == "backup" and a.get("severity") == "critical" for a in stale["alerts"])
            break

    anyio.run(_run)


def test_admin_stats_cache_miss_and_hit_serialize_recent_payments_and_feed(client, super_admin_headers):
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

    async def _seed():
        async for session in app.dependency_overrides[get_async_db]():
            plan = models.SubscriptionPlan(
                name="PR7 Plan",
                display_name_ar="خطة PR7",
                price=500.0,
                duration_days=30,
                max_users=10,
                max_patients=1000,
                is_active=True,
            )
            session.add(plan)
            await session.flush()

            tenant = models.Tenant(
                name="PR7 Stats Clinic",
                plan_id=plan.id,
                is_active=True,
                is_deleted=False,
            )
            session.add(tenant)
            await session.flush()

            payment = models.SubscriptionPayment(
                tenant_id=tenant.id,
                plan_id=plan.id,
                amount=500.0,
                payment_method="cash",
                payment_date=now_naive,
            )
            err = models.SystemError(
                level="CRITICAL",
                source="pr7_test",
                message="Sample error for feed",
                created_at=now_naive,
            )
            session.add_all([payment, err])
            await session.commit()
            break

    anyio.run(_seed)
    cache.local_cache.clear()

    # 1st call: cache miss -> serializes cleanly and stores JSON in cache
    resp_miss = client.get("/api/v1/admin/stats", headers=super_admin_headers)
    assert resp_miss.status_code == 200, resp_miss.text
    payload_miss = resp_miss.json()
    assert payload_miss["success"] is True
    assert len(payload_miss["data"]["recent_payments"]) >= 1
    assert isinstance(payload_miss["data"]["recent_payments"][0], dict)
    assert len(payload_miss["data"]["activity_feed"]) >= 1

    cached_raw = cache.get("admin_dashboard_stats")
    assert cached_raw is not None
    assert isinstance(cached_raw["data"]["recent_payments"][0], dict)
    assert isinstance(cached_raw["data"]["activity_feed"][0]["timestamp"], str)

    # 2nd call: cache hit -> passes FastAPI response_model validation identically
    resp_hit = client.get("/api/v1/admin/stats", headers=super_admin_headers)
    assert resp_hit.status_code == 200, resp_hit.text
    assert resp_hit.json() == payload_miss


def test_backup_oauth_callback_redirects_super_admin_to_settings_backup_tab(
    client, super_admin_user, monkeypatch
):
    state = settings_router._create_backup_oauth_state(super_admin_user)

    class _StubDriveOk:
        def fetch_token(self, code: str):
            assert code == "auth-code-ok"
            return {"refresh_token": "pr7-refresh-token"}

    monkeypatch.setattr(settings_router, "get_drive_client", lambda: _StubDriveOk())

    resp_ok = client.get(
        "/api/v1/settings/backup/callback",
        params={"code": "auth-code-ok", "state": state},
        follow_redirects=False,
    )
    assert resp_ok.status_code in (302, 307)
    assert resp_ok.headers["location"].endswith("/admin/settings?tab=backup&backup_status=success")

    class _StubDriveNoToken:
        def fetch_token(self, code: str):
            return {}

    monkeypatch.setattr(settings_router, "get_drive_client", lambda: _StubDriveNoToken())

    resp_missing = client.get(
        "/api/v1/settings/backup/callback",
        params={"code": "auth-code-no-token", "state": state},
        follow_redirects=False,
    )
    assert resp_missing.status_code in (302, 307)
    assert resp_missing.headers["location"].endswith(
        "/admin/settings?tab=backup&backup_status=no_refresh_token"
    )


def test_admin_backup_stream_exports_tenant_plan_id(client, super_admin_headers):
    seeded = {}

    async def _seed():
        async for session in app.dependency_overrides[get_async_db]():
            plan = models.SubscriptionPlan(
                name="PR7 Backup Plan",
                display_name_ar="باقة النسخ",
                price=300.0,
                duration_days=30,
                max_users=5,
                max_patients=500,
                is_active=True,
            )
            session.add(plan)
            await session.flush()

            tenant = models.Tenant(
                name="PR7 Backup Stream Clinic",
                domain="pr7backup",
                plan_id=plan.id,
                is_active=True,
            )
            session.add(tenant)
            await session.commit()
            seeded["plan_id"] = plan.id
            seeded["tenant_id"] = tenant.id
            break

    anyio.run(_seed)

    resp = client.get("/api/v1/admin/backup", headers=super_admin_headers)
    assert resp.status_code == 200, resp.text
    exported = json.loads(resp.text)
    matched = [t for t in exported["tenants"] if t["id"] == seeded["tenant_id"]]
    assert len(matched) == 1
    assert matched[0]["plan_id"] == seeded["plan_id"]


def test_csv_exports_sanitize_formula_injection_on_logs_and_audit_logs(client, super_admin_headers):
    async def _seed():
        async for session in app.dependency_overrides[get_async_db]():
            session.add(
                models.SystemError(
                    level="ERROR",
                    source="=CMD|'/C calc'!A0",
                    message="+evil_msg",
                    path="/x",
                    method="GET",
                    stack_trace="-1+1",
                )
            )
            session.add(
                models.AuditLog(
                    action="@EVIL",
                    entity_type="=ENTITY",
                    entity_id=1,
                    performed_by_username="+admin",
                    details="\t=SUM(1,2)",
                )
            )
            await session.commit()
            break

    anyio.run(_seed)

    sys_resp = client.get("/api/v1/admin/system/logs/export", headers=super_admin_headers)
    assert sys_resp.status_code == 200, sys_resp.text
    sys_rows = list(csv.reader(io.StringIO(sys_resp.text)))
    assert len(sys_rows) >= 2
    sys_data_row = next(row for row in sys_rows[1:] if "CMD" in row[2])
    assert sys_data_row[2].startswith("'")
    assert sys_data_row[3] == "'+evil_msg"
    assert sys_data_row[11] == "'-1+1"

    audit_resp = client.get("/api/v1/admin/system/audit-logs/export", headers=super_admin_headers)
    assert audit_resp.status_code == 200, audit_resp.text
    audit_rows = list(csv.reader(io.StringIO(audit_resp.text)))
    assert len(audit_rows) >= 2
    audit_data_row = next(row for row in audit_rows[1:] if "EVIL" in row[1])
    assert audit_data_row[1] == "'@EVIL"
    assert audit_data_row[2] == "'=ENTITY #1"
    assert audit_data_row[3] == "'+admin"
    assert audit_data_row[6] == "'\t=SUM(1,2)"
