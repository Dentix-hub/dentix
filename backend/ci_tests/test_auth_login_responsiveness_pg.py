"""PG15 responsiveness and security regression tests for login password verification (T-070).

Runs against a disposable PostgreSQL 15 cluster with the restricted
``NOBYPASSRLS`` application role (``FORCE RLS`` enforced) via
``scripts/ops/run_pg15_pytest.py``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import time
import threading
import uuid

import pytest
from sqlalchemy import select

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
    role: str = "doctor",
    password: str = "ValidPass1!Strong",
    hashed_password: str | None = None,
    user_is_active: bool = True,
    user_is_deleted: bool = False,
    tenant_is_active: bool = True,
    tenant_is_deleted: bool = False,
) -> tuple[int, int, str, str]:
    from backend import auth, models
    from backend.database import AsyncSessionLocal, RlsContext

    uid = uuid.uuid4().hex[:10]
    username = f"t070_{role}_{uid}"
    email = f"{username}@example.invalid"
    pw_hash = (
        hashed_password
        if hashed_password is not None
        else auth.get_password_hash(password)
    )

    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            tenant = models.Tenant(
                name=f"T070 Clinic {uid}",
                timezone="Africa/Cairo",
                is_active=tenant_is_active,
                is_deleted=tenant_is_deleted,
            )
            db.add(tenant)
            await db.flush()

            user = models.User(
                username=username,
                email=email,
                hashed_password=pw_hash,
                role=role,
                tenant_id=tenant.id,
                is_active=user_is_active,
                is_deleted=user_is_deleted,
            )
            db.add(user)
            await db.commit()
            return int(tenant.id), int(user.id), username, pw_hash


async def _fetch_user_state(user_id: int) -> tuple[int, datetime | None]:
    from backend import models
    from backend.database import AsyncSessionLocal, RlsContext

    async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
        async with session.bypass_rls() as db:
            user = (
                await db.execute(select(models.User).where(models.User.id == user_id))
            ).scalar_one()
            return int(user.failed_login_attempts or 0), user.account_locked_until


def _has_no_auth_cookies(response) -> bool:
    for name in ("access_token", "refresh_token", "dentix_session_hint", "csrf_token"):
        if name in response.cookies:
            return False
    return True


async def test_login_password_verification_offloads_off_event_loop_deterministic(
    monkeypatch,
):
    import httpx

    from backend import auth
    from backend.main import app

    password = "ValidPass1!Strong"
    tenant_id, _, username, pw_hash = await _seed_tenant_and_user(
        role="admin", password=password
    )
    assert pw_hash.startswith("$2b$12$")

    main_thread_id = threading.get_ident()
    verify_thread_id: int | None = None
    entered = threading.Event()
    release = threading.Event()
    release_signaled: bool | None = None
    orig_verify = auth.verify_password

    def _wrapped_verify(plain_password: str, hashed_password: str) -> bool:
        nonlocal verify_thread_id, release_signaled
        verify_thread_id = threading.get_ident()
        entered.set()
        release_signaled = release.wait(timeout=1.5)
        return orig_verify(plain_password, hashed_password)

    monkeypatch.setattr(auth, "verify_password", _wrapped_verify)

    transport = httpx.ASGITransport(app=app)
    health_served_during_verify = False

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as login_client,
        httpx.AsyncClient(transport=transport, base_url="http://test") as probe_client,
    ):
        login_task = asyncio.create_task(
            login_client.post(
                "/api/v1/auth/token",
                data={"username": username, "password": password},
            )
        )

        deadline = time.monotonic() + 2.0
        while not entered.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)

        if entered.is_set() and not login_task.done():
            health_resp = await probe_client.get("/api/v1/health")
            health_served_during_verify = health_resp.status_code == 200
            release.set()

        login_resp = await login_task

    assert login_resp.status_code == 200, login_resp.text
    assert verify_thread_id is not None
    assert verify_thread_id != main_thread_id, (
        "auth.verify_password ran synchronously on the asyncio event-loop thread"
    )
    assert health_served_during_verify is True, (
        "Event loop did not serve /api/v1/health while password verification was active"
    )
    assert release_signaled is True, (
        "Password verification timed out waiting for the event loop to release it"
    )
    for cookie_name in (
        "access_token",
        "refresh_token",
        "csrf_token",
        "dentix_session_hint",
    ):
        assert cookie_name in login_resp.cookies, f"Missing cookie: {cookie_name}"
    assert login_resp.json()["user"]["tenant_id"] == str(tenant_id)


async def test_login_unpatched_bcrypt_does_not_stall_event_loop_under_rls():
    import httpx

    from backend.main import app

    password = "ValidPass1!Strong"
    _, _, username, pw_hash = await _seed_tenant_and_user(
        role="doctor", password=password
    )
    assert pw_hash.startswith("$2b$12$")

    transport = httpx.ASGITransport(app=app)
    health_latencies_ms: list[float] = []
    health_statuses: list[int] = []
    stop_probe = asyncio.Event()

    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as client_a,
        httpx.AsyncClient(transport=transport, base_url="http://test") as client_b,
        httpx.AsyncClient(transport=transport, base_url="http://test") as probe_client,
    ):
        warm = await probe_client.get("/api/v1/health")
        assert warm.status_code == 200

        async def _probe_loop() -> None:
            while not stop_probe.is_set():
                t0 = time.perf_counter()
                resp = await probe_client.get("/api/v1/health")
                health_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                health_statuses.append(resp.status_code)
                await asyncio.sleep(0.01)

        probe_task = asyncio.create_task(_probe_loop())
        try:
            resp_a, resp_b = await asyncio.gather(
                client_a.post(
                    "/api/v1/auth/token",
                    data={"username": username, "password": password},
                ),
                client_b.post(
                    "/api/v1/auth/token",
                    data={"username": username, "password": password},
                ),
            )
        finally:
            stop_probe.set()
            await probe_task

    assert resp_a.status_code == 200, resp_a.text
    assert resp_b.status_code == 200, resp_b.text
    assert resp_a.json()["session_id"] != resp_b.json()["session_id"]
    assert len(health_latencies_ms) >= 3, (
        f"Expected at least 3 health probes during 2 logins, got {len(health_latencies_ms)}"
    )
    assert all(code == 200 for code in health_statuses)
    assert max(health_latencies_ms) < 150.0, (
        f"Event loop stalled during unpatched bcrypt logins: max={max(health_latencies_ms):.2f}ms, "
        f"samples={[round(x, 1) for x in health_latencies_ms]}"
    )


async def test_login_preserves_password_strength_lockout_and_audit_under_rls():
    import httpx

    from backend import models
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.main import app

    password = "ValidPass1!Strong"
    wrong_password = "WrongPassword!999"
    _, user_id, username, pw_hash = await _seed_tenant_and_user(
        role="doctor", password=password
    )
    assert pw_hash.startswith("$2b$12$")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for attempt in range(5):
            bad_resp = await client.post(
                "/api/v1/auth/token",
                data={"username": username, "password": wrong_password},
            )
            assert bad_resp.status_code == 401, (
                f"Attempt {attempt + 1}: expected 401, got {bad_resp.status_code}"
            )
            assert "اسم المستخدم أو كلمة المرور غير صحيحة" in bad_resp.json()["detail"]
            assert _has_no_auth_cookies(bad_resp)

        # Verify bootstrap audit rows were persisted and never leaked plaintext passwords.
        async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
            async with session.bypass_rls() as db:
                audits = (
                    (
                        await db.execute(
                            select(models.AuditLog).where(
                                models.AuditLog.action == "auth_bootstrap",
                                models.AuditLog.entity_id == user_id,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
        assert len(audits) >= 5
        for row in audits:
            blob = f"{row.details or ''} {row.old_value or ''} {row.new_value or ''}"
            assert wrong_password not in blob
            assert password not in blob

        # 6th attempt even with correct password must be rejected while locked.
        locked_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": username, "password": password},
        )
        assert locked_resp.status_code == 403, locked_resp.text
        assert "قفل الحساب" in locked_resp.json()["detail"]
        assert _has_no_auth_cookies(locked_resp)
        assert "access_token" not in locked_resp.json()

        # Expire lockout in DB and confirm login succeeds and resets counters.
        async with AsyncSessionLocal(context=RlsContext(tenant_id=None)) as session:
            async with session.bypass_rls() as db:
                user = (
                    await db.execute(select(models.User).where(models.User.id == user_id))
                ).scalar_one()
                user.account_locked_until = (
                    datetime.now(timezone.utc) - timedelta(minutes=1)
                ).replace(tzinfo=None)
                await db.commit()

        unlocked_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": username, "password": password},
        )
        assert unlocked_resp.status_code == 200, unlocked_resp.text
        assert unlocked_resp.json().get("access_token")
        assert unlocked_resp.json().get("refresh_token")
        assert "access_token" in unlocked_resp.cookies
        assert "refresh_token" in unlocked_resp.cookies

        failed_attempts, locked_until = await _fetch_user_state(user_id)
        assert failed_attempts == 0
        assert locked_until is None


async def test_login_hash_error_fails_closed_without_crashing_or_leaking(monkeypatch):
    import httpx

    from backend import auth
    from backend.main import app

    password = "ValidPass1!Strong"
    # Case A: malformed bcrypt hash in DB
    _, bad_hash_user_id, bad_hash_username, _ = await _seed_tenant_and_user(
        role="doctor", hashed_password="not-a-valid-bcrypt-hash"
    )
    # Case B: runtime exception during password verification
    _, err_user_id, err_username, _ = await _seed_tenant_and_user(
        role="doctor", password=password
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp_a = await client.post(
            "/api/v1/auth/token",
            data={"username": bad_hash_username, "password": password},
        )
        assert resp_a.status_code == 401, resp_a.text
        assert _has_no_auth_cookies(resp_a)
        assert password not in resp_a.text
        attempts_a, _ = await _fetch_user_state(bad_hash_user_id)
        assert attempts_a == 1

        def _boom(_plain: str, _hashed: str) -> bool:
            raise RuntimeError("synthetic-hash-failure-token")

        monkeypatch.setattr(auth, "verify_password", _boom)

        resp_b = await client.post(
            "/api/v1/auth/token",
            data={"username": err_username, "password": password},
        )
        assert resp_b.status_code == 401, resp_b.text
        assert _has_no_auth_cookies(resp_b)
        assert "synthetic-hash-failure-token" not in resp_b.text
        assert password not in resp_b.text
        attempts_b, _ = await _fetch_user_state(err_user_id)
        assert attempts_b == 1


async def test_login_preserves_tenant_isolation_inactive_guards_and_rbac_under_rls():
    import httpx

    from backend.core.permissions import Permission
    from backend.main import app

    password = "ValidPass1!Strong"
    _, _, inactive_user, _ = await _seed_tenant_and_user(
        role="doctor", password=password, user_is_active=False
    )
    _, _, deleted_user, _ = await _seed_tenant_and_user(
        role="doctor", password=password, user_is_deleted=True
    )
    _, _, inactive_tenant_user, _ = await _seed_tenant_and_user(
        role="doctor", password=password, tenant_is_active=False
    )
    _, _, deleted_tenant_user, _ = await _seed_tenant_and_user(
        role="doctor", password=password, tenant_is_deleted=True
    )
    tenant_a, _, doc_username, _ = await _seed_tenant_and_user(
        role="doctor", password=password
    )
    tenant_b, _, admin_username, _ = await _seed_tenant_and_user(
        role="admin", password=password
    )
    assert tenant_a != tenant_b

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Inactive / deleted users and tenants must all be rejected with 403.
        for blocked_username in (
            inactive_user,
            deleted_user,
            inactive_tenant_user,
            deleted_tenant_user,
        ):
            blocked_resp = await client.post(
                "/api/v1/auth/token",
                data={"username": blocked_username, "password": password},
            )
            assert blocked_resp.status_code == 403, (
                f"Expected 403 for {blocked_username}, got {blocked_resp.status_code}: {blocked_resp.text}"
            )
            assert _has_no_auth_cookies(blocked_resp)
            assert "access_token" not in blocked_resp.json()

        # Unknown user returns same 401 message as bad password (no enumeration).
        unknown_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": f"nonexistent_{uuid.uuid4().hex[:8]}", "password": password},
        )
        bad_pw_resp = await client.post(
            "/api/v1/auth/token",
            data={"username": doc_username, "password": "DefinitelyWrongPassword!"},
        )
        assert unknown_resp.status_code == 401
        assert bad_pw_resp.status_code == 401
        assert unknown_resp.json()["detail"] == bad_pw_resp.json()["detail"]

    # Concurrent logins across two tenants with distinct RBAC roles.
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as client_a,
        httpx.AsyncClient(transport=transport, base_url="http://test") as client_b,
    ):
        login_a, login_b = await asyncio.gather(
            client_a.post(
                "/api/v1/auth/token",
                data={"username": doc_username, "password": password},
            ),
            client_b.post(
                "/api/v1/auth/token",
                data={"username": admin_username, "password": password},
            ),
        )
        assert login_a.status_code == 200, login_a.text
        assert login_b.status_code == 200, login_b.text

        session_a = await client_a.get("/api/v1/auth/session")
        session_b = await client_b.get("/api/v1/auth/session")
        assert session_a.status_code == 200, session_a.text
        assert session_b.status_code == 200, session_b.text

        data_a = session_a.json()["data"]
        data_b = session_b.json()["data"]

        assert int(data_a["tenant_id"]) == tenant_a
        assert data_a["role"] == "doctor"
        perms_a = set(data_a["effective_permissions"])
        assert Permission.CLINICAL_READ.value in perms_a
        assert Permission.PATIENT_DELETE.value not in perms_a
        assert Permission.FINANCIAL_WRITE.value not in perms_a

        assert int(data_b["tenant_id"]) == tenant_b
        assert data_b["role"] == "admin"
        perms_b = set(data_b["effective_permissions"])
        assert Permission.PATIENT_DELETE.value in perms_b
        assert Permission.FINANCIAL_WRITE.value in perms_b
