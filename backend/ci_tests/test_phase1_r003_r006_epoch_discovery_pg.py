"""Phase 1 R-003 / R-006 Authoritative restore_epoch Discovery & v2 Caller PG15 Suite.

Runs on disposable PostgreSQL 15 + restricted NOBYPASSRLS application role +
real FastAPI + real cookie/CSRF auth (zero dependency_overrides, zero mocks).
Covers:
- Authoritative restore_epoch exposure (0 -> 1 -> 3) with Cache-Control: no-store
  on /api/auth/session, /api/v1/auth/session, /api/v1/settings/tenant, /api/v1/users/me
- Non-admin roles (receptionist/doctor): 403 preserved on /settings/tenant while
  session and /users/me still expose authoritative restore_epoch
- Cross-tenant isolation (Tenant A epoch=2 vs Tenant B epoch=0)
- Super admin (tenant_id=None) returns restore_epoch=None (never guesses 0)
- PUT /api/v1/settings/tenant cannot spoof/overwrite restore_epoch
- Unassigned patient (clinic_file_number IS NULL): valid "unassigned" succeeds on
  payment, discount, refund, transfer; omitted returns 426; PK returns 409
- Same-epoch network retry exact Idempotency-Key replays without duplication;
  stale epoch=0 returns 409 after restore; fresh epoch=1 succeeds with 1 intent
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r003-r006-secret-key-32+")

SYNTH_PASSWORD = "Dentix-R003!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _v2_headers(
    idem_key: str | None = None,
    *,
    csrf_token: str | None = None,
    restore_epoch: int | None = None,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key or f"r0036-idem-{uuid.uuid4().hex[:14]}",
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
    if restore_epoch is not None:
        headers["X-Tenant-Restore-Epoch"] = str(restore_epoch)
    return headers


def _verify_pg15_and_roles() -> dict[str, str]:
    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL 15 URL.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be a PostgreSQL 15 URL.")

    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)
    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute(
                "SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user"
            )
            app_role, app_bypass, app_super = cur.fetchone()
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"Expected PG15, got server_version_num={ver_num}")
    if app_bypass or app_super:
        raise RuntimeError(f"DATABASE_URL must be restricted NOBYPASSRLS, got {app_role}")

    with psycopg2.connect(sync_sys) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            sys_role, sys_bypass = cur.fetchone()
    if not sys_bypass:
        raise RuntimeError(f"SYSTEM_DATABASE_URL role {sys_role} must have BYPASSRLS.")

    return {"app_url": sync_app, "system_url": sync_sys}


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _system_exec(system_url: str, sql: str, params: tuple = (), *, fetch: bool = False) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _restricted_read(app_url: str, tenant_id: int, sql: str, params: tuple = ()) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _seed_clinic(system_url: str, *, tag: str, restore_epoch: int = 0) -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    end_naive = now_naive + timedelta(days=365)

    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active, is_deleted, timezone,
                    subscription_start_date, subscription_end_date, total_revenue,
                    backup_frequency, policy_revision, payment_failed_count, created_at,
                    google_connection_status, google_connection_generation, restore_epoch
                )
                VALUES (%s, 'active', 'business', TRUE, FALSE, 'Africa/Cairo',
                        %s, %s, 0.00, 'off', 1, 0, %s, 'disconnected', 0, %s)
                RETURNING id
                """,
                (f"R0036 Clinic {suffix}", now_naive, end_naive, now_naive, restore_epoch),
            )
            tenant_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'admin', TRUE, FALSE, FALSE, 0, 'all', TRUE, 0, 0, 0)
                RETURNING id
                """,
                (tenant_id, f"admin_{suffix}", f"admin_{suffix}@example.invalid", f"Admin {tag}", pw_hash),
            )
            admin_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'receptionist', TRUE, FALSE, FALSE, 0, 'all', FALSE, 0, 3000, 0)
                RETURNING id
                """,
                (tenant_id, f"rec_{suffix}", f"rec_{suffix}@example.invalid", f"Rec {tag}", pw_hash),
            )
            reception_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'doctor', TRUE, FALSE, FALSE, 0, 'all', FALSE, 30, 0, 0)
                RETURNING id
                """,
                (tenant_id, f"doc_{suffix}", f"doc_{suffix}@example.invalid", f"Doc {tag}", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": f"admin_{suffix}",
        "reception_id": reception_id,
        "reception_username": f"rec_{suffix}",
        "doctor_id": doctor_id,
        "doctor_username": f"doc_{suffix}",
    }


def _seed_super_admin(system_url: str) -> str:
    username = f"super_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, full_name, hashed_password,
            role, is_active, is_deleted, is_2fa_enabled,
            failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
            commission_percent, fixed_salary, per_appointment_fee
        )
        VALUES (NULL, %s, %s, 'Super Admin Synth', %s, 'super_admin', TRUE, FALSE, FALSE, 0, 'all', TRUE, 0, 0, 0)
        """,
        (username, f"{username}@example.invalid", pw_hash),
    )
    return username


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    clinic_file_number: int | None,
) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, %s, '01099000100', %s, FALSE, 1, NOW())
            RETURNING id
            """,
            (tenant_id, name, clinic_file_number),
            fetch=True,
        )[0][0]
    )


def _seed_treatment(system_url: str, *, tenant_id: int, patient_id: int, doctor_id: int, cost: Decimal) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
            VALUES (%s, %s, %s, 'Crown', %s, 0.00, NOW(), 'Completed', FALSE)
            RETURNING id
            """,
            (tenant_id, patient_id, doctor_id, cost),
            fetch=True,
        )[0][0]
    )


def _seed_payment(system_url: str, *, tenant_id: int, patient_id: int, doctor_id: int, amount: Decimal, receipt: int) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
            VALUES (%s, %s, %s, %s, NOW(), 'cash', %s, FALSE)
            RETURNING id
            """,
            (tenant_id, patient_id, doctor_id, amount, receipt),
            fetch=True,
        )[0][0]
    )


async def _login_client(username: str) -> tuple[httpx.AsyncClient, str]:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        timeout=20.0,
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD, "remember_me": "false"},
    )
    assert res.status_code == 200, f"Login failed for {username}: {res.text}"
    csrf = client.cookies.get("csrf_token", "")
    assert csrf, "Missing csrf_token cookie after login"
    return client, csrf


async def _dispose_engines() -> None:
    from backend.database import async_engine, system_async_engine

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapped():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapped())


def test_authoritative_restore_epoch_discovery_no_store_and_updates(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="epoch_disc", restore_epoch=0)
    tid = clinic["tenant_id"]

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for path in ("/api/auth/session", "/api/v1/auth/session"):
                res = await client.get(path)
                assert res.status_code == 200, res.text
                assert "no-store" in res.headers.get("cache-control", "").lower()
                assert res.json()["data"]["restore_epoch"] == 0

            tenant_res = await client.get("/api/v1/settings/tenant")
            assert tenant_res.status_code == 200, tenant_res.text
            assert "no-store" in tenant_res.headers.get("cache-control", "").lower()
            assert tenant_res.json()["data"]["restore_epoch"] == 0

            me_res = await client.get("/api/v1/users/me")
            assert me_res.status_code == 200, me_res.text
            assert "no-store" in me_res.headers.get("cache-control", "").lower()
            assert me_res.json()["data"]["tenant"]["restore_epoch"] == 0

            # Client cannot spoof restore_epoch via PUT /api/v1/settings/tenant.
            put_res = await client.put(
                "/api/v1/settings/tenant",
                headers={"X-CSRF-Token": csrf},
                json={"name": "Still Epoch 0 Clinic", "restore_epoch": 99},
            )
            assert put_res.status_code == 200, put_res.text
            assert put_res.json()["data"]["restore_epoch"] == 0

            # Advance epoch directly on DB; every endpoint must immediately return 3 (no stale cache).
            _system_exec(pg15_env["system_url"], "UPDATE tenants SET restore_epoch = 3 WHERE id = %s", (tid,))

            for path in ("/api/auth/session", "/api/v1/auth/session"):
                res = await client.get(path)
                assert res.status_code == 200
                assert "no-store" in res.headers.get("cache-control", "").lower()
                assert res.json()["data"]["restore_epoch"] == 3

            tenant_res2 = await client.get("/api/v1/settings/tenant")
            assert tenant_res2.status_code == 200
            assert tenant_res2.json()["data"]["restore_epoch"] == 3

            me_res2 = await client.get("/api/v1/users/me")
            assert me_res2.status_code == 200
            assert me_res2.json()["data"]["tenant"]["restore_epoch"] == 3
        finally:
            await client.aclose()

    _run_async(_run())
    db_epoch = _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
    assert db_epoch == 3


def test_non_admin_and_super_admin_epoch_discovery_and_rbac_preserved(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="epoch_rbac", restore_epoch=2)
    super_username = _seed_super_admin(pg15_env["system_url"])

    async def _run():
        # Non-admin (receptionist & doctor): 403 preserved on /settings/tenant,
        # while /api/auth/session, /api/v1/auth/session, and /users/me return 2.
        for uname in (clinic["reception_username"], clinic["doctor_username"]):
            client, _ = await _login_client(uname)
            try:
                assert (await client.get("/api/v1/settings/tenant")).status_code == 403
                assert (await client.get("/api/auth/session")).json()["data"]["restore_epoch"] == 2
                assert (await client.get("/api/v1/auth/session")).json()["data"]["restore_epoch"] == 2
                assert (await client.get("/api/v1/users/me")).json()["data"]["tenant"]["restore_epoch"] == 2
            finally:
                await client.aclose()

        # Super admin with no clinic tenant MUST receive None (never guess 0).
        sa_client, _ = await _login_client(super_username)
        try:
            assert (await sa_client.get("/api/auth/session")).json()["data"]["restore_epoch"] is None
            assert (await sa_client.get("/api/v1/auth/session")).json()["data"]["restore_epoch"] is None
        finally:
            await sa_client.aclose()

    _run_async(_run())


def test_cross_tenant_restore_epoch_isolation(pg15_env):
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="epoch_ta", restore_epoch=4)
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="epoch_tb", restore_epoch=0)

    async def _run():
        client_a, _ = await _login_client(clinic_a["admin_username"])
        client_b, _ = await _login_client(clinic_b["admin_username"])
        try:
            assert (await client_a.get("/api/auth/session")).json()["data"]["restore_epoch"] == 4
            assert (await client_b.get("/api/auth/session")).json()["data"]["restore_epoch"] == 0
            assert (await client_a.get("/api/v1/settings/tenant")).json()["data"]["restore_epoch"] == 4
            assert (await client_b.get("/api/v1/settings/tenant")).json()["data"]["restore_epoch"] == 0
        finally:
            await client_a.aclose()
            await client_b.aclose()

    _run_async(_run())


def test_unassigned_patients_strict_v2_identity_across_payment_and_adjustments(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="unassigned_v2", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    src_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Unassigned Source", clinic_file_number=None)
    dst_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Unassigned Dest", clinic_file_number=None)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=src_id, doctor_id=doc_id, cost=Decimal("200.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=src_id, doctor_id=doc_id, amount=Decimal("600.00"), receipt=1)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Passing internal PK as expected_clinic_file_number MUST fail 409 zero-mutation.
            r_pk = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": src_id, "expected_clinic_file_number": src_id, "amount": 50},
            )
            assert r_pk.status_code == 409, r_pk.text

            # Omitting expected_clinic_file_number MUST fail 426 zero-mutation.
            r_miss = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": src_id, "amount": 50},
            )
            assert r_miss.status_code == 426, r_miss.text

            # Explicit "unassigned" succeeds on all 4 patient-targeted financial writers.
            assert (await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": src_id, "expected_clinic_file_number": "unassigned", "amount": 50},
            )).status_code in (200, 201)
            assert (await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": src_id, "expected_clinic_file_number": "unassigned", "amount": 50},
            )).status_code in (200, 201)
            assert (await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": src_id, "expected_clinic_file_number": "unassigned", "amount": 50},
            )).status_code in (200, 201)
            assert (await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={
                    "source_patient_id": src_id,
                    "source_expected_clinic_file_number": "unassigned",
                    "destination_patient_id": dst_id,
                    "destination_expected_clinic_file_number": "unassigned",
                    "amount": 50,
                },
            )).status_code in (200, 201)
        finally:
            await client.aclose()

    _run_async(_run())

    pay_rows = _restricted_read(
        pg15_env["app_url"], tid, "SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id", (tid,)
    )
    assert [Decimal(str(r[0])) for r in pay_rows] == [Decimal("600.00"), Decimal("50.00")]
    adj_count = _restricted_read(
        pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,)
    )[0][0]
    assert adj_count == 4
    files = _restricted_read(
        pg15_env["app_url"], tid, "SELECT id, clinic_file_number FROM patients WHERE tenant_id = %s ORDER BY id", (tid,)
    )
    assert files == [(src_id, None), (dst_id, None)]


def test_same_epoch_retry_and_post_restore_epoch_fencing(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="retry_fence", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Retry Patient", clinic_file_number=701)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))
    retry_key = f"r0036-retry-{uuid.uuid4().hex[:12]}"
    fresh_key = f"r0036-fresh-{uuid.uuid4().hex[:12]}"

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            body = {"patient_id": pat_id, "expected_clinic_file_number": 701, "amount": 120}
            r1 = await client.post("/api/v1/payments", headers=_v2_headers(retry_key, csrf_token=csrf, restore_epoch=0), json=body)
            r2 = await client.post("/api/v1/payments", headers=_v2_headers(retry_key, csrf_token=csrf, restore_epoch=0), json=body)
            assert r1.status_code in (200, 201) and r2.status_code in (200, 201)

            # Advance epoch to 1: replaying old epoch=0 key MUST 409 mismatch;
            # discovering epoch=1 and using a fresh key MUST succeed.
            _system_exec(pg15_env["system_url"], "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid,))
            r_stale = await client.post("/api/v1/payments", headers=_v2_headers(retry_key, csrf_token=csrf, restore_epoch=0), json=body)
            assert r_stale.status_code == 409
            assert r_stale.json()["detail"]["code"] == "restore_epoch_mismatch"

            discovered = (await client.get("/api/auth/session")).json()["data"]["restore_epoch"]
            assert discovered == 1
            r_fresh = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(fresh_key, csrf_token=csrf, restore_epoch=discovered),
                json={"patient_id": pat_id, "expected_clinic_file_number": 701, "amount": 200},
            )
            assert r_fresh.status_code in (200, 201), r_fresh.text
        finally:
            await client.aclose()

    _run_async(_run())

    pay_rows = _restricted_read(
        pg15_env["app_url"], tid, "SELECT amount FROM payments WHERE tenant_id = %s ORDER BY id", (tid,)
    )
    assert [Decimal(str(r[0])) for r in pay_rows] == [Decimal("120.00"), Decimal("200.00")]
    intents = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY id",
        (tid,),
    )
    assert intents == [
        (retry_key, "completed", 0),
        (fresh_key, "completed", 1),
    ]
