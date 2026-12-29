"""PG15 regression tests for T-070 follow-up latency optimizations.

Verifies that:
1. Direct-PostgreSQL ``system_async_engine`` pool defaults are ``5/5`` while
   Supabase pooler (``:6543``) defaults stay conservative at ``2/0``.
2. Login releases its pooled ``async_engine`` connection before running
   ``auth.verify_password`` off the event loop, while preserving lockout,
   lockout-reset, audit, and RLS behavior.
3. Safe non-export/non-backup GET requests skip unused entitlement lookups and
   policy evaluation, while write/export/backup paths still enforce 403,
   inactive tenants still get 403 on GETs, and revoked sessions still get 401.
4. ``EntitlementService.async_resolve_restrictions_and_overrides`` runs both
   policy SELECTs inside a single savepoint and stays fail-closed on errors
   without poisoning the outer transaction.
5. Pure ASGI middleware preserves security headers, ``X-Trace-ID``,
   ``X-Process-Time``, CSRF enforcement on cookie writes, ``/metrics`` access
   protection, and strict cross-tenant isolation under concurrent requests.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import os
import threading
import time
import uuid

import pytest
from sqlalchemy import event, func, select

_DATABASE_URL = os.getenv("DATABASE_URL", "")
pytestmark = [
    pytest.mark.skipif(
        not _DATABASE_URL.startswith(("postgresql://", "postgres://")),
        reason="Requires the restricted PostgreSQL CI role",
    ),
    pytest.mark.asyncio,
]


async def _seed_tenant_and_user(
    *,
    role: str = "admin",
    password: str = "ValidPass1!Strong",
    tenant_is_active: bool = True,
    failed_attempts: int = 0,
    locked_until: datetime | None = None,
) -> tuple[int, int, str]:
    from backend import auth, models
    from backend.database import AsyncSessionLocal, RlsContext

    uid = uuid.uuid4().hex[:10]
    username = f"t070lat_{role}_{uid}"
    email = f"{username}@example.invalid"
    pw_hash = auth.get_password_hash(password)

    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            tenant = models.Tenant(
                name=f"T070Lat Clinic {uid}",
                timezone="Africa/Cairo",
                plan="business",
                subscription_status="active",
                is_active=tenant_is_active,
                is_deleted=False,
            )
            db.add(tenant)
            await db.flush()

            user = models.User(
                username=username,
                email=email,
                hashed_password=pw_hash,
                role=role,
                tenant_id=tenant.id,
                is_active=True,
                is_deleted=False,
                failed_login_attempts=failed_attempts,
                account_locked_until=locked_until,
            )
            db.add(user)
            await db.commit()
            return int(tenant.id), int(user.id), username


async def _fetch_user_state(user_id: int) -> tuple[int, datetime | None]:
    from backend import models
    from backend.database import AsyncSessionLocal, RlsContext

    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            user = (
                await db.execute(select(models.User).where(models.User.id == user_id))
            ).scalar_one()
            return int(user.failed_login_attempts or 0), user.account_locked_until


async def test_system_pool_defaults_direct_vs_pooler(monkeypatch):
    from backend import database

    orig_env = os.environ.copy()
    orig_dict = database.__dict__.copy()
    try:
        monkeypatch.setenv(
            "DATABASE_URL", "postgresql://user:pass@db.example.invalid:5432/postgres"
        )
        monkeypatch.setenv(
            "SYSTEM_DATABASE_URL",
            "postgresql://sys:pass@db.example.invalid:5432/postgres",
        )
        monkeypatch.delenv("SYSTEM_DB_POOL_SIZE", raising=False)
        monkeypatch.delenv("SYSTEM_DB_POOL_MAX_OVERFLOW", raising=False)
        importlib.reload(database)
        assert database.system_async_engine is not None
        assert database.system_async_engine.pool.size() == 5
        assert database.system_async_engine.pool._max_overflow == 5

        monkeypatch.setenv(
            "SYSTEM_DATABASE_URL",
            "postgresql://sys:pass@pooler.example.invalid:6543/postgres",
        )
        importlib.reload(database)
        assert database.system_async_engine is not None
        assert database.system_async_engine.pool.size() == 2
        assert database.system_async_engine.pool._max_overflow == 0

        monkeypatch.setenv("SYSTEM_DB_POOL_SIZE", "4")
        monkeypatch.setenv("SYSTEM_DB_POOL_MAX_OVERFLOW", "3")
        importlib.reload(database)
        assert database.system_async_engine is not None
        assert database.system_async_engine.pool.size() == 4
        assert database.system_async_engine.pool._max_overflow == 3
    finally:
        os.environ.clear()
        os.environ.update(orig_env)
        database.__dict__.clear()
        database.__dict__.update(orig_dict)


async def test_login_releases_db_pool_during_bcrypt_and_preserves_lockout_reset(
    monkeypatch,
):
    import httpx

    from backend import auth, models
    from backend.database import AsyncSessionLocal, RlsContext, async_engine
    from backend.main import app

    password = "ValidPass1!Strong"
    wrong_password = "WrongPassword!999"
    # Seed with an expired lockout so login exercises the detached-user reset path.
    expired_lockout = (datetime.now(timezone.utc) - timedelta(minutes=2)).replace(
        tzinfo=None
    )
    tenant_id, user_id, username = await _seed_tenant_and_user(
        role="admin",
        password=password,
        failed_attempts=3,
        locked_until=expired_lockout,
    )

    entered = threading.Event()
    release = threading.Event()
    checked_out_during_verify: list[int] = []
    orig_verify = auth.verify_password

    def _wrapped_verify(plain: str, hashed: str) -> bool:
        checked_out_during_verify.append(async_engine.pool.checkedout())
        entered.set()
        release.wait(timeout=2.0)
        return orig_verify(plain, hashed)

    monkeypatch.setattr(auth, "verify_password", _wrapped_verify)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Wrong password after detached expunge must still persist failed_login_attempts.
        bad_task = asyncio.create_task(
            client.post(
                "/api/v1/auth/token",
                data={"username": username, "password": wrong_password},
            )
        )
        deadline = time.monotonic() + 2.0
        while not entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert entered.is_set()
        release.set()
        bad_resp = await bad_task

        assert bad_resp.status_code == 401, bad_resp.text
        assert checked_out_during_verify[-1] == 0, (
            f"Expected 0 checked-out app DB connections during bcrypt, got {checked_out_during_verify[-1]}"
        )
        attempts, locked_until = await _fetch_user_state(user_id)
        assert attempts == 1, f"Expected failed_login_attempts=1 after expired lockout reset, got {attempts}"
        assert locked_until is None

        # 2. Valid login releases DB pool and clears failed_login_attempts under FORCE RLS.
        entered.clear()
        release.clear()
        ok_task = asyncio.create_task(
            client.post(
                "/api/v1/auth/token",
                data={"username": username, "password": password},
            )
        )
        deadline = time.monotonic() + 2.0
        while not entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert entered.is_set()
        release.set()
        ok_resp = await ok_task

    assert ok_resp.status_code == 200, ok_resp.text
    assert checked_out_during_verify[-1] == 0
    attempts_after, locked_after = await _fetch_user_state(user_id)
    assert attempts_after == 0
    assert locked_after is None

    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            audits = (
                await db.execute(
                    select(func.count(models.AuditLog.id)).where(
                        models.AuditLog.action == "auth_bootstrap",
                        models.AuditLog.entity_id == user_id,
                        models.AuditLog.tenant_id == tenant_id,
                    )
                )
            ).scalar_one()
    assert audits >= 2


async def test_safe_gets_skip_entitlement_queries_while_writes_and_guards_enforce(
    monkeypatch,
):
    import httpx

    from backend import models
    from backend.database import AsyncSessionLocal, RlsContext, async_engine
    from backend.main import app

    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    password = "ValidPass1!Strong"
    tenant_id, _, username = await _seed_tenant_and_user(role="admin", password=password)
    _, _, inactive_username = await _seed_tenant_and_user(
        role="admin", password=password, tenant_is_active=False
    )

    # Persist a clinical deny override for the active tenant.
    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            db.add(
                models.CommercialTenantOverride(
                    tenant_id=tenant_id,
                    capability_key="clinical",
                    override_value="deny",
                    reason="T070 latency regression check",
                )
            )
            await db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        login_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": username, "password": password},
        )
        assert login_resp.status_code == 200, login_resp.text
        token = login_resp.json()["access_token"]
        csrf = login_resp.cookies["csrf_token"]
        headers = {"Authorization": f"Bearer {token}", "X-CSRF-Token": csrf}

        executed_sql: list[str] = []

        def _capture(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement)

        event.listen(async_engine.sync_engine, "before_cursor_execute", _capture)
        try:
            sess_resp = await client.get("/api/auth/session", headers=headers)
            pats_resp = await client.get("/api/v1/patients", headers=headers)
        finally:
            event.remove(async_engine.sync_engine, "before_cursor_execute", _capture)

        assert sess_resp.status_code == 200, sess_resp.text
        assert pats_resp.status_code == 200, pats_resp.text
        entitlement_hits = [
            sql
            for sql in executed_sql
            if "commercial_tenant_overrides" in sql or "system_settings" in sql
        ]
        assert entitlement_hits == [], (
            f"Safe non-export/non-backup GETs unexpectedly queried entitlements: {entitlement_hits}"
        )

        # Write path must still evaluate entitlements and reject with 403.
        write_sql: list[str] = []

        def _capture_write(conn, cursor, statement, parameters, context, executemany):
            write_sql.append(statement)

        event.listen(async_engine.sync_engine, "before_cursor_execute", _capture_write)
        try:
            denied_resp = await client.post(
                "/api/v1/patients",
                headers=headers,
                json={"name": "Blocked By Override", "phone": "01000000999"},
            )
        finally:
            event.remove(
                async_engine.sync_engine, "before_cursor_execute", _capture_write
            )
        assert denied_resp.status_code == 403, denied_resp.text
        savepoint_creates = [
            sql for sql in write_sql if sql.upper().lstrip().startswith("SAVEPOINT ")
        ]
        savepoint_releases = [
            sql
            for sql in write_sql
            if sql.upper().lstrip().startswith("RELEASE SAVEPOINT ")
        ]
        # One SAVEPOINT for both policy queries (not two separate savepoints).
        assert len(savepoint_creates) == 1, (
            f"Expected 1 coalesced SAVEPOINT for entitlement resolution, got {len(savepoint_creates)}: {savepoint_creates}"
        )
        assert len(savepoint_releases) == 1, (
            f"Expected 1 RELEASE SAVEPOINT for entitlement resolution, got {len(savepoint_releases)}: {savepoint_releases}"
        )

        # Revoked session must still return 401 on safe GET.
        logout_resp = await client.post("/api/v1/auth/logout", headers=headers)
        assert logout_resp.status_code == 200, logout_resp.text
        revoked_resp = await client.get("/api/auth/session", headers=headers)
        assert revoked_resp.status_code == 401, revoked_resp.text

    # Inactive tenant must still be rejected with 403 even on login/GET.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        inactive_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": inactive_username, "password": password},
        )
        assert inactive_resp.status_code == 403, inactive_resp.text


async def test_entitlement_single_savepoint_failure_does_not_poison_transaction():
    from backend import models
    from backend.database import AsyncSessionLocal, RlsContext, async_engine
    from backend.services.entitlement_service import EntitlementService

    tenant_id, _, _ = await _seed_tenant_and_user(role="admin")
    fired = False

    def _inject_failure(conn, cursor, statement, parameters, context, executemany):
        nonlocal fired
        if not fired and "FROM commercial_tenant_overrides" in statement:
            fired = True
            cursor.execute("SELECT CAST('synthetic-policy-failure' AS integer)")

    event.listen(async_engine.sync_engine, "before_cursor_execute", _inject_failure)
    try:
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tenant_id)) as db:
            restrictions, overrides = (
                await EntitlementService.async_resolve_restrictions_and_overrides(
                    db, tenant_id
                )
            )
            assert fired is True
            assert "clinical" in restrictions
            assert overrides == {}
            count = await db.scalar(
                select(func.count(models.User.id)).where(
                    models.User.tenant_id == tenant_id
                )
            )
            assert count == 1
    finally:
        event.remove(
            async_engine.sync_engine, "before_cursor_execute", _inject_failure
        )


async def test_pure_asgi_middleware_contracts_and_concurrent_isolation(monkeypatch):
    import httpx

    from backend.main import app

    password = "ValidPass1!Strong"
    tenant_a, _, user_a = await _seed_tenant_and_user(role="admin", password=password)
    tenant_b, _, user_b = await _seed_tenant_and_user(role="admin", password=password)
    assert tenant_a != tenant_b

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Security, trace, and timing headers on normal HTTP response.
        health_resp = await client.get(
            "/api/v1/health", headers={"X-Trace-ID": "abcdef123456"}
        )
        assert health_resp.status_code == 200
        assert health_resp.headers["X-Trace-ID"] == "abcdef123456"
        assert "X-Process-Time" in health_resp.headers
        assert health_resp.headers["X-Content-Type-Options"] == "nosniff"
        assert health_resp.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert "Strict-Transport-Security" in health_resp.headers
        assert "Referrer-Policy" in health_resp.headers

        # /metrics protection (off -> 404, protected without token -> 503, wrong token -> 403).
        monkeypatch.setenv("METRICS_EXPOSURE_MODE", "off")
        assert (await client.get("/metrics")).status_code == 404
        monkeypatch.setenv("METRICS_EXPOSURE_MODE", "protected")
        monkeypatch.delenv("METRICS_SCRAPER_TOKEN", raising=False)
        assert (await client.get("/metrics")).status_code == 503
        monkeypatch.setenv("METRICS_SCRAPER_TOKEN", "expected-metrics-secret")
        assert (
            await client.get(
                "/metrics", headers={"Authorization": "Bearer wrong-token"}
            )
        ).status_code == 403

        # Cookie-only state-changing request without CSRF token must be rejected (403).
        login_a = await client.post(
            "/api/v1/auth/token", data={"username": user_a, "password": password}
        )
        assert login_a.status_code == 200, login_a.text
        csrf_fail = await client.post(
            "/api/v1/patients",
            json={"name": "No CSRF Patient", "phone": "01000000888"},
        )
        assert csrf_fail.status_code == 403, csrf_fail.text

    # Concurrent cross-tenant isolation via pure ASGI TenantMiddleware.
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as ca,
        httpx.AsyncClient(transport=transport, base_url="http://test") as cb,
    ):
        la, lb = await asyncio.gather(
            ca.post("/api/v1/auth/token", data={"username": user_a, "password": password}),
            cb.post("/api/v1/auth/token", data={"username": user_b, "password": password}),
        )
        assert la.status_code == 200 and lb.status_code == 200
        ha = {"Authorization": f"Bearer {la.json()['access_token']}"}
        hb = {"Authorization": f"Bearer {lb.json()['access_token']}"}
        sa, sb = await asyncio.gather(
            ca.get("/api/auth/session", headers=ha),
            cb.get("/api/auth/session", headers=hb),
        )
        assert sa.status_code == 200 and sb.status_code == 200
        assert int(sa.json()["data"]["tenant_id"]) == tenant_a
        assert int(sb.json()["data"]["tenant_id"]) == tenant_b
