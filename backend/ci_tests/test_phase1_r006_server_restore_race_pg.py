"""Phase 1 §M.4 (R-006) Server Restore Race PG15 Regression Suite.

Runs on disposable PostgreSQL 15 + restricted NOBYPASSRLS application role +
real FastAPI + real cookie/CSRF auth (zero dependency_overrides, zero mocked
business responses, zero production fault hooks).

Covers:
1. Restore-first race with removed/regenerated patient ID -> 409 restore_epoch_mismatch
   (never 404), deterministic pg_locks advisory ShareLock wait, 0 stale writes/intents,
   fresh epoch=1 write succeeds.
2. Restore-first race with surviving entities (real restore: expenses + salaries;
   exact surviving patient_id lock race: payments) -> 409 restore_epoch_mismatch
   (never 200), 0 stale writes/intents, fresh epoch=1 succeeds.
3. Writer-first race: writer holds GATE_NAMESPACE ShareLock -> real restore blocks
   on ExclusiveLock -> writer commits cleanly (no deadlock) -> restore commits epoch=1
   (no deadlock) -> replaying pre-restore key (with epoch=0 or omitted header) returns
   409 restore_epoch_mismatch; fresh epoch=1 succeeds.
4. Concurrent other tenant B remains completely unblocked while Tenant A restore is paused.
5. Failed restore rollback unblocks waiting epoch=0 writer which succeeds at authoritative 0.
6. Unknown/invalid tenant or expected_restore_epoch fails closed (503 restore_epoch_unknown,
   never guesses 0); authoritative 0 valid + exact replay; RBAC 403 preserved before gate;
   non-v2 caller sending X-Tenant-Restore-Epoch: 0 without Idempotency-Key returns 409.
7. AI callers: AIDraftWorkflowService.confirm_draft & POST /api/v1/ai/actions/{id}/confirm
   (both restore-first and writer-first, zero deadlock, 409 restore_epoch_mismatch).
"""

from __future__ import annotations

import asyncio
import base64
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
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r006-srv-race-secret-32+")

SYNTH_PASSWORD = "Dentix-R006Srv!Synth#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _async_pg_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _v2_headers(
    idem_key: str | None = None,
    *,
    csrf_token: str | None = None,
    restore_epoch: int | None = None,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key or f"r006srv-idem-{uuid.uuid4().hex[:14]}",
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
            cur.execute(
                "SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            sys_role, sys_bypass = cur.fetchone()
    if not sys_bypass:
        raise RuntimeError(f"SYSTEM_DATABASE_URL role {sys_role} must have BYPASSRLS.")

    return {"app_url": sync_app, "system_url": sync_sys, "app_role": app_role}


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _system_exec(
    system_url: str, sql: str, params: tuple = (), *, fetch: bool = False
) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _restricted_read(
    app_url: str,
    tenant_id: int,
    sql: str,
    params: tuple = (),
    *,
    user_id: int | None = None,
) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            if user_id is not None:
                cur.execute("SELECT set_config('rls.user_id', %s, true)", (str(user_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _seed_clinic(
    system_url: str, *, tag: str, restore_epoch: int = 0
) -> dict[str, Any]:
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
                (f"R006Srv Clinic {suffix}", now_naive, end_naive, now_naive, restore_epoch),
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
                (
                    tenant_id,
                    f"adm_{suffix}",
                    f"adm_{suffix}@example.invalid",
                    f"Admin {tag}",
                    pw_hash,
                ),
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
                VALUES (%s, %s, %s, %s, %s, 'doctor', TRUE, FALSE, FALSE, 0, 'all', FALSE, 30, 5000, 0)
                RETURNING id
                """,
                (
                    tenant_id,
                    f"doc_{suffix}",
                    f"doc_{suffix}@example.invalid",
                    f"Doc {tag}",
                    pw_hash,
                ),
            )
            doctor_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'nurse', TRUE, FALSE, FALSE, 0, 'all', FALSE, 0, 0, 0)
                RETURNING id
                """,
                (
                    tenant_id,
                    f"nrs_{suffix}",
                    f"nrs_{suffix}@example.invalid",
                    f"Nurse {tag}",
                    pw_hash,
                ),
            )
            nurse_id = int(cur.fetchone()[0])
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": f"adm_{suffix}",
        "doctor_id": doctor_id,
        "doctor_username": f"doc_{suffix}",
        "nurse_id": nurse_id,
        "nurse_username": f"nrs_{suffix}",
    }


def _seed_patient(
    system_url: str, *, tenant_id: int, name: str, clinic_file_number: int
) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, %s, '01099000610', %s, FALSE, 1, NOW())
            RETURNING id
            """,
            (tenant_id, name, clinic_file_number),
            fetch=True,
        )[0][0]
    )


def _seed_treatment(
    system_url: str, *, tenant_id: int, patient_id: int, doctor_id: int, cost: Decimal
) -> int:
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


def _seed_payment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    amount: Decimal,
    receipt_number: int,
) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
            VALUES (%s, %s, %s, %s, NOW(), 'cash', %s, FALSE)
            RETURNING id
            """,
            (tenant_id, patient_id, doctor_id, amount, receipt_number),
            fetch=True,
        )[0][0]
    )


def _enable_backup_env(monkeypatch) -> tuple[dict[str, bytes], str]:
    from backend.services.tenant_archive import configured_keys

    synth_b64_key = base64.urlsafe_b64encode(
        b"dentix-r006srv-restore-key-32by!"
    ).decode("ascii")
    monkeypatch.setenv("TENANT_BACKUP_KEY_ID", "r006srv-k1")
    monkeypatch.setenv("TENANT_BACKUP_ENCRYPTION_KEY", synth_b64_key)
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "r006srv-synth-install")
    monkeypatch.setenv("TENANT_BACKUP_PREVIOUS_KEYS_JSON", "{}")
    _, keys, installation = configured_keys()
    return keys, installation


async def _export_preview_confirm(
    client: httpx.AsyncClient, csrf: str
) -> tuple[bytes, str]:
    arch_res = await client.get("/api/v1/settings/backup/archive")
    assert arch_res.status_code == 200, arch_res.text
    archive_bytes = arch_res.content
    op_id = await _preview_and_confirm(client, csrf, archive_bytes)
    return archive_bytes, op_id


async def _preview_and_confirm(
    client: httpx.AsyncClient, csrf: str, archive_bytes: bytes
) -> str:
    prev_res = await client.post(
        "/api/v1/settings/backup/preview",
        headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
        content=archive_bytes,
    )
    assert prev_res.status_code == 200, prev_res.text
    prev_data = prev_res.json()["data"]
    conf_res = await client.post(
        "/api/v1/settings/backup/confirm",
        headers={"X-CSRF-Token": csrf},
        json={
            "operation_id": prev_data["operation_id"],
            "confirmation": prev_data["confirmation"],
            "archive_digest": prev_data["archive_digest"],
            "password": SYNTH_PASSWORD,
        },
    )
    assert conf_res.status_code == 200, conf_res.text
    return str(prev_data["operation_id"])


async def _wait_for_advisory_waiter(
    system_url: str,
    *,
    namespace: int,
    tenant_id: int,
    owner_mode: str,
    waiter_mode: str,
    waiter_role: str | None = None,
    timeout: float = 10.0,
    abort_if_done: list[asyncio.Task] | None = None,
) -> tuple:
    """Wait until pg_locks + pg_blocking_pids() prove an exact advisory-lock wait."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        for t in abort_if_done or []:
            if t.done():
                raise AssertionError(
                    f"Task {t.get_name()} completed before waiting on advisory "
                    f"{waiter_mode} lock: {t.result()!r}"
                )
        rows = _system_exec(
            system_url,
            """
            SELECT owner.pid,
                   waiter.pid,
                   waiter.locktype,
                   waiter.mode,
                   pg_blocking_pids(waiter.pid),
                   wa.usename,
                   LEFT(wa.query, 120)
            FROM pg_locks AS owner
            JOIN pg_locks AS waiter
              ON waiter.locktype = 'advisory'
             AND waiter.classid = owner.classid
             AND waiter.objid = owner.objid
             AND waiter.objsubid = 2
             AND waiter.mode = %s
             AND waiter.granted = FALSE
             AND waiter.pid <> owner.pid
             AND owner.pid = ANY(pg_blocking_pids(waiter.pid))
            JOIN pg_stat_activity AS wa
              ON wa.pid = waiter.pid
             AND wa.datname = current_database()
            WHERE owner.locktype = 'advisory'
              AND owner.classid = (%s::int)::oid
              AND owner.objid = (%s::int)::oid
              AND owner.objsubid = 2
              AND owner.mode = %s
              AND owner.granted = TRUE
            """,
            (waiter_mode, namespace, tenant_id, owner_mode),
            fetch=True,
        )
        if rows:
            row = rows[0]
            if waiter_role is not None:
                assert row[5] == waiter_role, f"Unexpected waiting role: {row!r}"
            return row
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"Did not observe advisory {waiter_mode} waiter blocked by {owner_mode} owner "
        f"on ({namespace}, {tenant_id}) within {timeout}s"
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
    from backend.crud import billing as billing_crud
    from backend.database import async_engine, system_async_engine

    bg_tasks = list(getattr(billing_crud, "_BACKGROUND_TASKS", ()))
    if bg_tasks:
        for task in bg_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*bg_tasks, return_exceptions=True)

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


async def _run_restore_task(
    *,
    tenant_id: int,
    op_id: str,
    installation: str,
    keys: dict[str, bytes],
    supported_revs,
):
    from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services.tenant_restore_coordinator import run_confirmed_restore

    tok = set_current_tenant_id(tenant_id)
    try:
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tenant_id)) as sess:
            return await run_confirmed_restore(
                sess,
                tenant_id=tenant_id,
                operation_id=op_id,
                installation_id=installation,
                keys=keys,
                supported_revisions=supported_revs,
                max_bytes=10 * 1024 * 1024,
            )
    finally:
        clear_tenant_context(tenant_token=tok)


def test_r006_restore_first_race_removed_patient_returns_409_zero_writes(
    pg15_env, monkeypatch
):
    """Restore removes P2 completely; raced epoch=0 payment for P2 returns 409 (never 404)."""
    from backend.services import number_counter_service
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic = _seed_clinic(pg15_env["system_url"], tag="rempat", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1_id = _seed_patient(
        pg15_env["system_url"], tenant_id=tid, name="Surviving Archive Pat", clinic_file_number=610
    )
    _seed_treatment(
        pg15_env["system_url"], tenant_id=tid, patient_id=p1_id, doctor_id=doc_id, cost=Decimal("1000.00")
    )
    _seed_payment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=p1_id,
        doctor_id=doc_id,
        amount=Decimal("200.00"),
        receipt_number=1,
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            _, op_id = await _export_preview_confirm(client, csrf)
            # Seed P2 AFTER archive export so restore completely removes P2.
            p2_id = _seed_patient(
                pg15_env["system_url"], tenant_id=tid, name="Removed PostArchive Pat", clinic_file_number=611
            )
            _seed_treatment(
                pg15_env["system_url"], tenant_id=tid, patient_id=p2_id, doctor_id=doc_id, cost=Decimal("500.00")
            )

            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _paused(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused)

            restore_task: asyncio.Task | None = None
            pay_task: asyncio.Task | None = None
            try:
                restore_task = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)

                raced_key = f"r006srv-rem-{uuid.uuid4().hex[:10]}"
                pay_task = asyncio.create_task(
                    client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(raced_key, csrf_token=csrf, restore_epoch=0),
                        json={
                            "patient_id": p2_id,
                            "expected_clinic_file_number": 611,
                            "amount": 55,
                        },
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    waiter_role=pg15_env["app_role"],
                    abort_if_done=[pay_task],
                )
                release.set()
                await asyncio.wait_for(restore_task, timeout=15.0)
                raced_res = await asyncio.wait_for(pay_task, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (pay_task, restore_task) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert raced_res.status_code == 409, raced_res.text
            assert raced_res.json()["detail"]["code"] == "restore_epoch_mismatch"

            # P2 is gone, 0 raced intents, only original archived payment exists.
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM patients WHERE tenant_id = %s AND clinic_file_number = 611",
                    (tid,),
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                    (tid, raced_key),
                )[0][0]
                == 0
            )

            # Fresh epoch=1 write on restored P1 succeeds.
            new_p1_id = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 610",
                (tid,),
            )[0][0]
            fresh_key = f"r006srv-rem-ok-{uuid.uuid4().hex[:10]}"
            ok_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(fresh_key, csrf_token=csrf, restore_epoch=1),
                json={
                    "patient_id": new_p1_id,
                    "expected_clinic_file_number": 610,
                    "amount": 75,
                },
            )
            assert ok_res.status_code in (200, 201), ok_res.text

            pays = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT amount, receipt_number FROM payments WHERE tenant_id = %s ORDER BY receipt_number",
                (tid,),
            )
            assert [(Decimal(str(a)), r) for a, r in pays] == [
                (Decimal("200.00"), 1),
                (Decimal("75.00"), 2),
            ]
            intents = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s",
                (tid,),
            )
            assert intents == [(fresh_key, "completed", 1)]
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_restore_first_race_surviving_patient_and_entities_returns_409_zero_writes(
    pg15_env, monkeypatch
):
    """Both surviving entities under real restore (expenses, salaries) and surviving patient_id return 409."""
    from backend.services import number_counter_service
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic = _seed_clinic(pg15_env["system_url"], tag="surv", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"], tenant_id=tid, name="Surviving Pat", clinic_file_number=620
    )
    _seed_treatment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00")
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Part A: Real restore racing surviving tenant-targeted expense & user-targeted salary.
            _, op_id = await _export_preview_confirm(client, csrf)
            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _paused(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused)

            exp_key = f"r006srv-exp-{uuid.uuid4().hex[:10]}"
            sal_key = f"r006srv-sal-{uuid.uuid4().hex[:10]}"
            restore_task: asyncio.Task | None = None
            exp_task: asyncio.Task | None = None
            sal_task: asyncio.Task | None = None
            try:
                restore_task = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)

                exp_task = asyncio.create_task(
                    client.post(
                        "/api/v1/expenses",
                        headers=_v2_headers(exp_key, csrf_token=csrf, restore_epoch=0),
                        json={
                            "item_name": "Raced Gloves",
                            "cost": 120,
                            "category": "Supplies",
                            "date": "2026-12-27",
                        },
                    )
                )
                sal_task = asyncio.create_task(
                    client.post(
                        f"/api/v1/accounting/salaries?user_id={doc_id}&month=2026-12&amount=5000",
                        headers=_v2_headers(sal_key, csrf_token=csrf, restore_epoch=0),
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    waiter_role=pg15_env["app_role"],
                    abort_if_done=[exp_task, sal_task],
                )
                release.set()
                await asyncio.wait_for(restore_task, timeout=15.0)
                exp_res, sal_res = await asyncio.gather(
                    asyncio.wait_for(exp_task, timeout=15.0),
                    asyncio.wait_for(sal_task, timeout=15.0),
                )
            finally:
                release.set()
                pending = [
                    t for t in (exp_task, sal_task, restore_task) if t and not t.done()
                ]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert exp_res.status_code == 409 and exp_res.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert sal_res.status_code == 409 and sal_res.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM expenses WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )

            # Part B: Surviving patient_id lock race (epoch 1 -> 2, patient row untouched).
            surv_pat_id = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 620",
                (tid,),
            )[0][0]
            lock_conn = psycopg2.connect(pg15_env["system_url"])
            pay_task: asyncio.Task | None = None
            try:
                with lock_conn.cursor() as cur:
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(%s, %s)", (GATE_NAMESPACE, tid)
                    )
                surv_key = f"r006srv-survpat-{uuid.uuid4().hex[:10]}"
                pay_task = asyncio.create_task(
                    client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(surv_key, csrf_token=csrf, restore_epoch=1),
                        json={
                            "patient_id": surv_pat_id,
                            "expected_clinic_file_number": 620,
                            "amount": 90,
                        },
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    waiter_role=pg15_env["app_role"],
                    abort_if_done=[pay_task],
                )
                with lock_conn.cursor() as cur:
                    cur.execute(
                        "UPDATE tenants SET restore_epoch = 2 WHERE id = %s", (tid,)
                    )
                lock_conn.commit()
                raced_pay_res = await asyncio.wait_for(pay_task, timeout=15.0)
            finally:
                try:
                    lock_conn.rollback()
                except Exception:
                    pass
                lock_conn.close()
                if pay_task and not pay_task.done():
                    pay_task.cancel()
                    await asyncio.gather(pay_task, return_exceptions=True)

            assert raced_pay_res.status_code == 409, raced_pay_res.text
            assert raced_pay_res.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )

            # Fresh epoch=2 payment on surviving patient succeeds.
            fresh_key = f"r006srv-survok-{uuid.uuid4().hex[:10]}"
            fresh_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(fresh_key, csrf_token=csrf, restore_epoch=2),
                json={
                    "patient_id": surv_pat_id,
                    "expected_clinic_file_number": 620,
                    "amount": 90,
                },
            )
            assert fresh_res.status_code in (200, 201), fresh_res.text
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s",
                    (tid,),
                )
                == [(fresh_key, "completed", 2)]
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_writer_first_race_blocks_restore_commits_cleanly_no_deadlock(
    pg15_env, monkeypatch
):
    """Writer holds GATE_NAMESPACE SH -> restore blocks on EX -> both commit cleanly with zero deadlock."""
    from backend.services.billing_service import BillingService
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic = _seed_clinic(pg15_env["system_url"], tag="wfirst", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"], tenant_id=tid, name="Writer First Pat", clinic_file_number=630
    )
    _seed_treatment(
        pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00")
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            _, op_id = await _export_preview_confirm(client, csrf)

            writer_holding = asyncio.Event()
            release_writer = asyncio.Event()
            orig_create = BillingService.create_payment
            first = True

            async def _paused_create(self, *args, **kwargs):
                nonlocal first
                if first and self.tenant_id == tid:
                    first = False
                    writer_holding.set()
                    await release_writer.wait()
                return await orig_create(self, *args, **kwargs)

            monkeypatch.setattr(BillingService, "create_payment", _paused_create)

            writer_key = f"r006srv-wf-{uuid.uuid4().hex[:10]}"
            pay_task: asyncio.Task | None = None
            restore_task: asyncio.Task | None = None
            try:
                pay_task = asyncio.create_task(
                    client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(writer_key, csrf_token=csrf, restore_epoch=0),
                        json={
                            "patient_id": pat_id,
                            "expected_clinic_file_number": 630,
                            "amount": 150,
                        },
                    )
                )
                await asyncio.wait_for(writer_holding.wait(), timeout=15.0)

                restore_task = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ShareLock",
                    waiter_mode="ExclusiveLock",
                    abort_if_done=[restore_task],
                )
                release_writer.set()
                pay_res = await asyncio.wait_for(pay_task, timeout=15.0)
                await asyncio.wait_for(restore_task, timeout=15.0)
            finally:
                release_writer.set()
                pending = [t for t in (pay_task, restore_task) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert pay_res.status_code in (200, 201), pay_res.text
            assert (
                _system_exec(
                    pg15_env["system_url"],
                    "SELECT restore_epoch FROM tenants WHERE id = %s",
                    (tid,),
                    fetch=True,
                )[0][0]
                == 1
            )
            # Note: restore replaced business rows with the earlier archive (0 payments),
            # while the writer's completed intent remains at restore_epoch=0.
            # Replaying it (with epoch=0 OR omitting header) MUST return 409 restore_epoch_mismatch.
            replay_explicit = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(writer_key, csrf_token=csrf, restore_epoch=0),
                json={
                    "patient_id": pat_id,
                    "expected_clinic_file_number": 630,
                    "amount": 150,
                },
            )
            assert replay_explicit.status_code == 409
            assert replay_explicit.json()["detail"]["code"] == "restore_epoch_mismatch"

            replay_omitted = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(writer_key, csrf_token=csrf),
                json={
                    "patient_id": pat_id,
                    "expected_clinic_file_number": 630,
                    "amount": 150,
                },
            )
            assert replay_omitted.status_code == 409
            assert replay_omitted.json()["detail"]["code"] == "restore_epoch_mismatch"

            new_pat_id = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 630",
                (tid,),
            )[0][0]
            fresh_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=1),
                json={
                    "patient_id": new_pat_id,
                    "expected_clinic_file_number": 630,
                    "amount": 80,
                },
            )
            assert fresh_res.status_code in (200, 201), fresh_res.text
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_concurrent_other_tenant_unblocked_during_restore(pg15_env, monkeypatch):
    """While Clinic A restore holds EX lock and blocks A writer, Clinic B writes succeed immediately."""
    from backend.services import number_counter_service
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic_a = _seed_clinic(pg15_env["system_url"], tag="iso_a", restore_epoch=0)
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="iso_b", restore_epoch=0)
    tid_a, doc_a = clinic_a["tenant_id"], clinic_a["doctor_id"]
    tid_b, doc_b = clinic_b["tenant_id"], clinic_b["doctor_id"]
    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid_a, name="Pat A", clinic_file_number=640)
    pat_b = _seed_patient(pg15_env["system_url"], tenant_id=tid_b, name="Pat B", clinic_file_number=640)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid_a, patient_id=pat_a, doctor_id=doc_a, cost=Decimal("500.00"))
    _seed_treatment(pg15_env["system_url"], tenant_id=tid_b, patient_id=pat_b, doctor_id=doc_b, cost=Decimal("500.00"))

    async def _run():
        client_a, csrf_a = await _login_client(clinic_a["admin_username"])
        client_b, csrf_b = await _login_client(clinic_b["admin_username"])
        try:
            _, op_a = await _export_preview_confirm(client_a, csrf_a)
            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _paused(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused)

            restore_a: asyncio.Task | None = None
            pay_a: asyncio.Task | None = None
            try:
                restore_a = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid_a,
                        op_id=op_a,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)
                pay_a = asyncio.create_task(
                    client_a.post(
                        "/api/v1/payments",
                        headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                        json={"patient_id": pat_a, "expected_clinic_file_number": 640, "amount": 50},
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid_a,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    waiter_role=pg15_env["app_role"],
                    abort_if_done=[pay_a],
                )

                # While A restore is STILL paused, Tenant B write finishes immediately.
                key_b = f"r006srv-tb-{uuid.uuid4().hex[:10]}"
                res_b = await asyncio.wait_for(
                    client_b.post(
                        "/api/v1/payments",
                        headers=_v2_headers(key_b, csrf_token=csrf_b, restore_epoch=0),
                        json={"patient_id": pat_b, "expected_clinic_file_number": 640, "amount": 60},
                    ),
                    timeout=5.0,
                )
                assert res_b.status_code in (200, 201), res_b.text
                assert not pay_a.done(), "Tenant A writer should still be blocked!"

                release.set()
                await asyncio.wait_for(restore_a, timeout=15.0)
                res_a = await asyncio.wait_for(pay_a, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (pay_a, restore_a) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert res_a.status_code == 409 and res_a.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert (
                _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_a,), fetch=True)[0][0]
                == 1
            )
            assert (
                _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_b,), fetch=True)[0][0]
                == 0
            )
            assert (
                _restricted_read(pg15_env["app_url"], tid_b, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_b,))[0][0]
                == 1
            )
            assert (
                _restricted_read(pg15_env["app_url"], tid_a, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_a,))[0][0]
                == 0
            )
        finally:
            await client_a.aclose()
            await client_b.aclose()

    _run_async(_run())


def test_r006_failed_restore_rollback_unblocks_waiting_writer_at_epoch_0(
    pg15_env, monkeypatch
):
    """If restore crashes and rolls back, blocked epoch=0 writer wakes up and succeeds."""
    from backend.services import number_counter_service
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic = _seed_clinic(pg15_env["system_url"], tag="failrb", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Rollback Pat", clinic_file_number=650)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            _, op_id = await _export_preview_confirm(client, csrf)
            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _crash_after_wait(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                    raise RuntimeError("simulated_mid_restore_crash")
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _crash_after_wait)

            key_ok = f"r006srv-rb-{uuid.uuid4().hex[:10]}"
            restore_task: asyncio.Task | None = None
            pay_task: asyncio.Task | None = None
            try:
                restore_task = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)
                pay_task = asyncio.create_task(
                    client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(key_ok, csrf_token=csrf, restore_epoch=0),
                        json={"patient_id": pat_id, "expected_clinic_file_number": 650, "amount": 110},
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    waiter_role=pg15_env["app_role"],
                    abort_if_done=[pay_task],
                )
                release.set()
                with pytest.raises(RuntimeError, match="simulated_mid_restore_crash"):
                    await asyncio.wait_for(restore_task, timeout=15.0)
                pay_res = await asyncio.wait_for(pay_task, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (pay_task, restore_task) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert pay_res.status_code in (200, 201), pay_res.text
            assert (
                _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s", (tid, op_id)
                )[0][0]
                == "failed"
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s", (tid,)
                )
                == [(key_ok, "completed", 0)]
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_unknown_epoch_fails_closed_authoritative_zero_valid_rbac_and_non_v2(
    pg15_env, monkeypatch
):
    """Unknown/invalid epochs fail closed (503, never 0); authoritative 0 works; RBAC & non-v2 enforced."""
    from backend.services.financial_intent_service import (
        FinancialIntentService,
        RestoreEpochUnknownError,
    )

    clinic = _seed_clinic(pg15_env["system_url"], tag="unk", restore_epoch=0)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Zero Valid Pat", clinic_file_number=660)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        engine = create_async_engine(_async_pg_url(pg15_env["system_url"]), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            async with factory() as db:
                for bad_tid in (999999999, 0, -1, True):
                    with pytest.raises(RestoreEpochUnknownError) as exc_info:
                        await FinancialIntentService.get_tenant_restore_epoch(db, bad_tid)
                    assert exc_info.value.status_code == 503
                    assert exc_info.value.code == "restore_epoch_unknown"

                    with pytest.raises(RestoreEpochUnknownError) as exc_res:
                        await FinancialIntentService.reserve_or_replay(
                            db,
                            tenant_id=bad_tid,
                            actor_id=adm_id,
                            operation="payment.create",
                            target_id="1",
                            idempotency_key=f"bad-tid-{uuid.uuid4().hex[:8]}",
                            payload={"amount": "10"},
                            expected_restore_epoch=0,
                        )
                    assert exc_res.value.status_code == 503

                for bad_epoch in (-1, True):
                    with pytest.raises(RestoreEpochUnknownError) as exc_ep:
                        await FinancialIntentService.reserve_or_replay(
                            db,
                            tenant_id=tid,
                            actor_id=adm_id,
                            operation="payment.create",
                            target_id=str(pat_id),
                            idempotency_key=f"bad-ep-{uuid.uuid4().hex[:8]}",
                            payload={"amount": "10"},
                            expected_restore_epoch=bad_epoch,
                        )
                    assert exc_ep.value.status_code == 503

                assert await FinancialIntentService.get_tenant_restore_epoch(db, tid) == 0
                assert (
                    _restricted_read(
                        pg15_env["app_url"], tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,)
                    )[0][0]
                    == 0
                )
        finally:
            await engine.dispose()

        # Authoritative 0 succeeds over HTTP + exact replay; unauthorized role (nurse) gets 403 first.
        adm_client, adm_csrf = await _login_client(clinic["admin_username"])
        nrs_client, nrs_csrf = await _login_client(clinic["nurse_username"])
        try:
            k_zero = f"r006srv-zero-{uuid.uuid4().hex[:10]}"
            body = {"patient_id": pat_id, "expected_clinic_file_number": 660, "amount": 50}
            r1 = await adm_client.post("/api/v1/payments", headers=_v2_headers(k_zero, csrf_token=adm_csrf, restore_epoch=0), json=body)
            r2 = await adm_client.post("/api/v1/payments", headers=_v2_headers(k_zero, csrf_token=adm_csrf, restore_epoch=0), json=body)
            assert r1.status_code in (200, 201) and r2.status_code in (200, 201)
            assert r1.json()["data"]["id"] == r2.json()["data"]["id"]

            r_rbac = await nrs_client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=nrs_csrf, restore_epoch=99),
                json=body,
            )
            assert r_rbac.status_code == 403, r_rbac.text

            # Non-v2 caller sending stale X-Tenant-Restore-Epoch without Idempotency-Key -> 409 zero writes.
            _system_exec(pg15_env["system_url"], "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid,))
            monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "0")
            r_nonv2 = await adm_client.post(
                "/api/v1/payments",
                headers={"X-CSRF-Token": adm_csrf, "X-Tenant-Restore-Epoch": "0"},
                json=body,
            )
            assert r_nonv2.status_code == 409, r_nonv2.text
            assert r_nonv2.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert (
                _restricted_read(
                    pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 1
            )
        finally:
            await adm_client.aclose()
            await nrs_client.aclose()

    _run_async(_run())


def test_r006_ai_callers_restore_race_and_lock_order(pg15_env, monkeypatch):
    """AI gateway confirm_draft and POST /api/v1/ai/actions/{id}/confirm obey Level-0 GATE_NAMESPACE ordering."""
    from backend import models
    from backend.core.security import AssistantContentEncryption
    from backend.services import assistant_actions_service, number_counter_service
    from backend.services.ai_gateway_workflow import AIDraftWorkflowService, PaymentDraftRecord
    from backend.services.assistant_actions_service import mint_action_challenge
    from backend.services.assistant_storage import store_assistant_action_draft
    from backend.services.financial_intent_service import RestoreEpochMismatchError
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    clinic = _seed_clinic(pg15_env["system_url"], tag="airace", restore_epoch=0)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="AI Race Pat", clinic_file_number=670)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(pg15_env["system_url"]), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            # 1) Seed a general (non-patient) draft so T037 patient barrier allows clinic restore.
            conv_id = str(uuid.uuid4())
            action_id = str(uuid.uuid4())
            draft_id = str(uuid.uuid4())
            now_utc = datetime.now(timezone.utc)
            now_naive = now_utc.replace(tzinfo=None)
            async with factory() as db:
                conv = models.AssistantConversation(
                    id=conv_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    kind="general",
                    patient_id=None,
                    version=1,
                    created_at=now_naive,
                    last_message_at=now_naive,
                    expires_at=now_naive + timedelta(days=30),
                )
                db.add(conv)
                await db.flush()
                draft = store_assistant_action_draft(
                    db,
                    draft_id=draft_id,
                    action_id=action_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    conversation_id=conv_id,
                    tool_name="learn_clinic_info",
                    parameters={"info_text": "Clinic opens at 9 AM daily.", "category": "general"},
                    patient_id=None,
                    state="ready",
                    version=1,
                    expires_at=now_naive + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                challenge = mint_action_challenge(draft, now=now_utc, cipher=cipher)
                await db.commit()

            # 2) Restore-first race against BOTH AIDraftWorkflowService.confirm_draft AND HTTP AI action confirm.
            archive_bytes, op1_id = await _export_preview_confirm(client, csrf)
            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _paused(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused)

            async def _ai_gw_confirm():
                async with factory() as db:
                    actor = await db.get(models.User, adm_id)
                    wf = AIDraftWorkflowService(db, tid, gateway=object())
                    rec = PaymentDraftRecord(
                        draft_id=f"gw-{uuid.uuid4().hex[:8]}",
                        tenant_id=tid,
                        actor_id=adm_id,
                        patient_id=pat_id,
                        expected_clinic_file_number=670,
                        amount=Decimal("100.00"),
                        notes="AI gateway race",
                        reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                        restore_epoch=0,
                    )
                    wf._drafts[rec.draft_id] = rec
                    try:
                        await wf.confirm_draft(
                            rec.draft_id,
                            actor=actor,
                            idempotency_key=f"r006srv-aigw-{uuid.uuid4().hex[:8]}",
                        )
                        return "unexpected_ok"
                    except RestoreEpochMismatchError as exc:
                        return f"mismatch:{exc.code}"

            restore_t: asyncio.Task | None = None
            gw_t: asyncio.Task | None = None
            http_ai_t: asyncio.Task | None = None
            try:
                restore_t = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op1_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)
                gw_t = asyncio.create_task(_ai_gw_confirm())
                http_ai_t = asyncio.create_task(
                    client.post(
                        f"/api/v1/ai/actions/{action_id}/confirm",
                        headers={
                            "X-CSRF-Token": csrf,
                            "X-Tenant-Restore-Epoch": "0",
                        },
                        json={
                            "version": 1,
                            "challenge": challenge,
                            "idempotency_key": f"r006srv-aihttp-{uuid.uuid4().hex[:8]}",
                        },
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    abort_if_done=[gw_t, http_ai_t],
                )
                release.set()
                await asyncio.wait_for(restore_t, timeout=15.0)
                gw_outcome = await asyncio.wait_for(gw_t, timeout=15.0)
                http_ai_res = await asyncio.wait_for(http_ai_t, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (gw_t, http_ai_t, restore_t) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert gw_outcome == "mismatch:restore_epoch_mismatch"
            assert http_ai_res.status_code == 409, http_ai_res.text
            assert http_ai_res.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert (
                _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,))[0][0]
                == 0
            )
            assert (
                _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,))[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s",
                    (tid,),
                    user_id=adm_id,
                )[0][0]
                == 0
            )

            # 3a) External two-phase writer-first race for POST /api/v1/ai/actions/{id}/confirm
            #     (exercises the pre-lock rollback() -> re-acquire GATE_NAMESPACE SH path; zero deadlock).
            monkeypatch.setattr(number_counter_service, "advance_counter_floor", orig_advance)
            action2_id = str(uuid.uuid4())
            draft2_id = str(uuid.uuid4())
            async with factory() as db:
                draft2 = store_assistant_action_draft(
                    db,
                    draft_id=draft2_id,
                    action_id=action2_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    conversation_id=conv_id,
                    tool_name="learn_clinic_info",
                    parameters={"info_text": "Clinic closes at 9 PM daily.", "category": "general"},
                    patient_id=None,
                    state="ready",
                    version=1,
                    expires_at=now_naive + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                challenge2 = mint_action_challenge(draft2, now=now_utc, cipher=cipher)
                await db.commit()

            op2_id = await _preview_and_confirm(client, csrf, archive_bytes)
            ai_holding = asyncio.Event()
            release_ai = asyncio.Event()
            orig_lock_conv = assistant_actions_service.AssistantActionsService._lock_conversation_and_drafts
            once = True

            async def _paused_lock_conv(self, *args, **kwargs):
                nonlocal once
                if once and self.tenant_id == tid:
                    once = False
                    ai_holding.set()
                    await release_ai.wait()
                return await orig_lock_conv(self, *args, **kwargs)

            monkeypatch.setattr(
                assistant_actions_service.AssistantActionsService,
                "_lock_conversation_and_drafts",
                _paused_lock_conv,
            )

            ai_t2: asyncio.Task | None = None
            restore_t2: asyncio.Task | None = None
            try:
                ai_t2 = asyncio.create_task(
                    client.post(
                        f"/api/v1/ai/actions/{action2_id}/confirm",
                        headers={"X-CSRF-Token": csrf, "X-Tenant-Restore-Epoch": "1"},
                        json={
                            "version": 1,
                            "challenge": challenge2,
                            "idempotency_key": f"r006srv-aiwf-{uuid.uuid4().hex[:8]}",
                        },
                    )
                )
                await asyncio.wait_for(ai_holding.wait(), timeout=15.0)
                restore_t2 = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op2_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ShareLock",
                    waiter_mode="ExclusiveLock",
                    abort_if_done=[restore_t2],
                )
                release_ai.set()
                ai_res2 = await asyncio.wait_for(ai_t2, timeout=15.0)
                await asyncio.wait_for(restore_t2, timeout=15.0)
            finally:
                release_ai.set()
                pending = [t for t in (ai_t2, restore_t2) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            # Either AI re-acquired SH before restore EX (200/503 if Chroma absent) or restore stepped
            # in during the rollback gap and AI failed closed with 409 restore_epoch_mismatch.
            if ai_res2.status_code == 409:
                assert ai_res2.json()["detail"]["code"] == "restore_epoch_mismatch", ai_res2.text
            else:
                assert ai_res2.status_code in (200, 503), ai_res2.text
            assert (
                _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
                == 2
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s",
                    (tid,),
                    user_id=adm_id,
                )[0][0]
                == 0
            )

            # 3b) Single-transaction writer-first race (no intermediate rollback gap):
            #     AssistantActionsService.confirm_action_draft with empty ActionWriterRegistry
            #     holds GATE_NAMESPACE SH end-to-end -> restore blocks on EX -> both succeed cleanly.
            from backend.schemas.assistant_actions import ActionDraftConfirmRequest
            from backend.services.assistant_action_executor import ActionWriterRegistry
            from backend.services.assistant_actions_service import AssistantActionsService

            action3_id = str(uuid.uuid4())
            draft3_id = str(uuid.uuid4())
            async with factory() as db:
                draft3 = store_assistant_action_draft(
                    db,
                    draft_id=draft3_id,
                    action_id=action3_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    conversation_id=conv_id,
                    tool_name="learn_clinic_info",
                    parameters={"info_text": "Parking available behind clinic.", "category": "general"},
                    patient_id=None,
                    state="ready",
                    version=1,
                    expires_at=now_naive + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                challenge3 = mint_action_challenge(draft3, now=now_utc, cipher=cipher)
                await db.commit()

            op3_id = await _preview_and_confirm(client, csrf, archive_bytes)
            ai3_holding = asyncio.Event()
            release_ai3 = asyncio.Event()
            once3 = True

            async def _paused_lock_conv3(self, *args, **kwargs):
                nonlocal once3
                if once3 and self.tenant_id == tid:
                    once3 = False
                    ai3_holding.set()
                    await release_ai3.wait()
                return await orig_lock_conv(self, *args, **kwargs)

            monkeypatch.setattr(
                assistant_actions_service.AssistantActionsService,
                "_lock_conversation_and_drafts",
                _paused_lock_conv3,
            )

            async def _single_tx_confirm():
                async with factory() as db:
                    actor = await db.get(models.User, adm_id)
                    svc = AssistantActionsService(
                        db, actor, tenant_id=tid, writer_registry=ActionWriterRegistry()
                    )
                    return await svc.confirm_action_draft(
                        action3_id,
                        ActionDraftConfirmRequest(
                            version=1,
                            challenge=challenge3,
                            idempotency_key=f"r006srv-ai3-{uuid.uuid4().hex[:8]}",
                        ),
                        expected_restore_epoch=2,
                    )

            ai_t3: asyncio.Task | None = None
            restore_t3: asyncio.Task | None = None
            try:
                ai_t3 = asyncio.create_task(_single_tx_confirm())
                await asyncio.wait_for(ai3_holding.wait(), timeout=15.0)
                restore_t3 = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid,
                        op_id=op3_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await _wait_for_advisory_waiter(
                    pg15_env["system_url"],
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid,
                    owner_mode="ShareLock",
                    waiter_mode="ExclusiveLock",
                    abort_if_done=[restore_t3],
                )
                release_ai3.set()
                ai_res3 = await asyncio.wait_for(ai_t3, timeout=15.0)
                await asyncio.wait_for(restore_t3, timeout=15.0)
            finally:
                release_ai3.set()
                pending = [t for t in (ai_t3, restore_t3) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert ai_res3.execution_status == "execution_deferred"
            assert (
                _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
                == 3
            )
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_r006_diagnostic_ai_draft_epoch_binding_and_proposal_snapshot(
    pg15_env, monkeypatch
):
    """Diagnostic AIDraftWorkflowService (NOT live HTTP assistant path):

    - Bound draft epoch=0 MUST fail 409 even if caller supplies expected_restore_epoch=1
      or omits expected_restore_epoch.
    - Current draft epoch=1 MUST fail 409 if caller supplies stale expected_restore_epoch=0.
    - Current draft epoch=1 succeeds with matching 1 or omitted None.
    - Legacy draft epoch=None remains compatible while still rejecting stale caller epoch
      and failing closed on unknown/invalid epoch or tenant.
    - propose_payment_draft holds ZERO GATE_NAMESPACE lock across gateway call, then
      acquires SH lock and reads authoritative epoch + patient in one snapshot, then
      releases SH immediately (no idle lock held).
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend import models
    from backend.services.ai_gateway_workflow import (
        AIDraftWorkflowService,
        FakeAIGateway,
        PaymentDraftRecord,
    )
    from backend.services.financial_intent_service import (
        RestoreEpochMismatchError,
        RestoreEpochUnknownError,
    )
    from backend.services.subscription_service import SubscriptionService
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        url, "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    # Part A: Bound draft matrix (0->1 with explicit 1 / None, 1 with stale 0, valid, legacy, invalid).
    clinic_a = _seed_clinic(url, tag="aidbind", restore_epoch=0)
    tid_a, adm_a, doc_a = clinic_a["tenant_id"], clinic_a["admin_id"], clinic_a["doctor_id"]
    pat_a = _seed_patient(url, tenant_id=tid_a, name="Draft Bound Pat", clinic_file_number=675)
    _seed_treatment(url, tenant_id=tid_a, patient_id=pat_a, doctor_id=doc_a, cost=Decimal("2000.00"))

    async def _run_part_a():
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            # Advance tenant 0 -> 1.
            _system_exec(url, "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid_a,))

            # 1) draft=0, tenant=1, caller=1 -> MUST reject (never override draft epoch!)
            # 2) draft=0, tenant=1, caller=None -> MUST reject
            # 3) draft=1, tenant=1, caller=0 -> MUST reject
            # 4) draft=None, tenant=1, caller=0 -> MUST reject
            reject_cases = [
                ("stale_draft_explicit_1", 0, 1),
                ("stale_draft_omitted", 0, None),
                ("current_draft_stale_0", 1, 0),
                ("legacy_draft_stale_0", None, 0),
            ]
            for label, draft_epoch, caller_epoch in reject_cases:
                async with factory() as db:
                    actor = await db.get(models.User, adm_a)
                    wf = AIDraftWorkflowService(db, tid_a, gateway=object())
                    rec = PaymentDraftRecord(
                        draft_id=f"{label}-{uuid.uuid4().hex[:8]}",
                        tenant_id=tid_a,
                        actor_id=adm_a,
                        patient_id=pat_a,
                        expected_clinic_file_number=675,
                        amount=Decimal("100.00"),
                        notes=label,
                        reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                        restore_epoch=draft_epoch,
                    )
                    wf._drafts[rec.draft_id] = rec
                    with pytest.raises(RestoreEpochMismatchError):
                        await wf.confirm_draft(
                            rec.draft_id,
                            actor=actor,
                            idempotency_key=f"k-{label}-{uuid.uuid4().hex[:8]}",
                            expected_restore_epoch=caller_epoch,
                        )

            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_a,))[0][0] == 0
            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid_a,))[0][0] == 0

            # Invalid draft_epoch / caller_epoch / missing tenant -> RestoreEpochUnknownError (never 0)
            for bad_draft_ep, bad_caller_ep in [(-1, None), (True, None), (1, -1), (1, True)]:
                async with factory() as db:
                    actor = await db.get(models.User, adm_a)
                    wf = AIDraftWorkflowService(db, tid_a, gateway=object())
                    rec = PaymentDraftRecord(
                        draft_id=f"bad-{uuid.uuid4().hex[:8]}",
                        tenant_id=tid_a,
                        actor_id=adm_a,
                        patient_id=pat_a,
                        expected_clinic_file_number=675,
                        amount=Decimal("100.00"),
                        notes="invalid",
                        reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                        restore_epoch=bad_draft_ep,
                    )
                    wf._drafts[rec.draft_id] = rec
                    with pytest.raises(RestoreEpochUnknownError):
                        await wf.confirm_draft(
                            rec.draft_id,
                            actor=actor,
                            idempotency_key=f"k-bad-{uuid.uuid4().hex[:8]}",
                            expected_restore_epoch=bad_caller_ep,
                        )

            async with factory() as db:
                actor = await db.get(models.User, adm_a)
                wf_missing = AIDraftWorkflowService(db, 999999998, gateway=object())
                rec_m = PaymentDraftRecord(
                    draft_id=f"miss-{uuid.uuid4().hex[:8]}",
                    tenant_id=999999998,
                    actor_id=adm_a,
                    patient_id=pat_a,
                    expected_clinic_file_number=675,
                    amount=Decimal("100.00"),
                    notes="missing tenant",
                    reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                    restore_epoch=None,
                )
                wf_missing._drafts[rec_m.draft_id] = rec_m
                with pytest.raises(RestoreEpochUnknownError):
                    await wf_missing.confirm_draft(
                        rec_m.draft_id,
                        actor=actor,
                        idempotency_key=f"k-miss-{uuid.uuid4().hex[:8]}",
                    )

            # Positive controls: (draft=1, caller=1), (draft=1, caller=None), (legacy draft=None, caller=None)
            ok_cases = [
                ("cur_explicit_1", 1, 1),
                ("cur_omitted", 1, None),
                ("legacy_omitted", None, None),
            ]
            for label, draft_epoch, caller_epoch in ok_cases:
                async with factory() as db:
                    actor = await db.get(models.User, adm_a)
                    wf = AIDraftWorkflowService(db, tid_a, gateway=object())
                    rec = PaymentDraftRecord(
                        draft_id=f"{label}-{uuid.uuid4().hex[:8]}",
                        tenant_id=tid_a,
                        actor_id=adm_a,
                        patient_id=pat_a,
                        expected_clinic_file_number=675,
                        amount=Decimal("100.00"),
                        notes=label,
                        reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                        restore_epoch=draft_epoch,
                    )
                    wf._drafts[rec.draft_id] = rec
                    out = await wf.confirm_draft(
                        rec.draft_id,
                        actor=actor,
                        idempotency_key=f"k-{label}-{uuid.uuid4().hex[:8]}",
                        expected_restore_epoch=caller_epoch,
                    )
                    assert out["replayed"] is False and out["amount"] == "100.00"

            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_a,))[0][0] == 3
            intent_epochs = _restricted_read(
                app_url, tid_a, "SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s", (tid_a,)
            )
            assert intent_epochs == [("completed", 1), ("completed", 1), ("completed", 1)]
        finally:
            await engine.dispose()

    _run_async(_run_part_a())

    # Part B: Real propose_payment_draft timing against paused real run_confirmed_restore.
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    clinic_b = _seed_clinic(url, tag="aidprop", restore_epoch=0)
    tid_b, adm_b, doc_b = clinic_b["tenant_id"], clinic_b["admin_id"], clinic_b["doctor_id"]
    old_pat_b = _seed_patient(url, tenant_id=tid_b, name="Proposal Snap Pat", clinic_file_number=680)
    _seed_treatment(url, tenant_id=tid_b, patient_id=old_pat_b, doctor_id=doc_b, cost=Decimal("1000.00"))

    class _LockInspectingGateway(FakeAIGateway):
        def __init__(self) -> None:
            super().__init__()
            self.saw_share_lock_during_gateway: bool | None = None
            self.called_event = asyncio.Event()

        def parse_payment_intent(self, *, raw_file_number, amount, notes=None):
            rows = _system_exec(
                url,
                """
                SELECT COUNT(*) FROM pg_locks
                WHERE locktype = 'advisory'
                  AND classid = (%s::int)::oid
                  AND objid = (%s::int)::oid
                  AND objsubid = 2
                  AND mode = 'ShareLock'
                  AND granted = TRUE
                """,
                (GATE_NAMESPACE, tid_b),
                fetch=True,
            )
            self.saw_share_lock_during_gateway = int(rows[0][0]) > 0
            self.called_event.set()
            return super().parse_payment_intent(
                raw_file_number=raw_file_number, amount=amount, notes=notes
            )

    async def _run_part_b():
        client, csrf = await _login_client(clinic_b["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        sync_engine = create_engine(url, pool_pre_ping=True)
        sync_maker = sessionmaker(bind=sync_engine, autoflush=False, autocommit=False)
        try:
            async with factory() as db:
                await SubscriptionService.seed_launch_catalog(db)
                plans = {p.name: p for p in await SubscriptionService.get_all_plans(db)}
                tenant = await db.get(models.Tenant, tid_b)
                tenant.plan_id = plans["business"].id
                tenant.policy_revision = plans["business"].policy_revision
                await db.commit()

            _, op_id = await _export_preview_confirm(client, csrf)

            holding = asyncio.Event()
            release = asyncio.Event()
            from backend.services import assistant_restore_barrier

            orig_detach = assistant_restore_barrier.detach_assistant_context_for_clinic_restore
            first = True

            async def _paused_detach(*args, **kwargs):
                nonlocal first
                res = await orig_detach(*args, **kwargs)
                if first:
                    first = False
                    # GATE_NAMESPACE EX is already held by tenant_restore_coordinator,
                    # while tenants FOR UPDATE has not yet been taken — allowing the
                    # synchronous quota session in the test to complete cleanly before
                    # propose_payment_draft blocks on GATE_NAMESPACE SH.
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(
                assistant_restore_barrier,
                "detach_assistant_context_for_clinic_restore",
                _paused_detach,
            )

            gw = _LockInspectingGateway()
            restore_task: asyncio.Task | None = None
            propose_task: asyncio.Task | None = None
            try:
                restore_task = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid_b,
                        op_id=op_id,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)

                async def _do_propose():
                    async with factory() as db:
                        actor = await db.get(models.User, adm_b)
                        wf = AIDraftWorkflowService(db, tid_b, gateway=gw)
                        with sync_maker() as qsess:
                            draft = await wf.propose_payment_draft(
                                actor=actor,
                                raw_file_number="٦٨٠",
                                amount="125.00",
                                idempotency_key=f"prop-{uuid.uuid4().hex[:8]}",
                                quota_session=qsess,
                                now_utc=datetime.now(timezone.utc),
                            )
                            return wf, draft

                propose_task = asyncio.create_task(_do_propose())
                await asyncio.wait_for(gw.called_event.wait(), timeout=10.0)
                assert gw.saw_share_lock_during_gateway is False, (
                    "Gateway call must NOT run while holding GATE_NAMESPACE ShareLock!"
                )
                # After gateway returns, propose_payment_draft blocks on GATE_NAMESPACE SH before resolving patient.
                await _wait_for_advisory_waiter(
                    url,
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid_b,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    abort_if_done=[propose_task],
                )
                release.set()
                await asyncio.wait_for(restore_task, timeout=15.0)
                wf_b, draft_b = await asyncio.wait_for(propose_task, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (propose_task, restore_task) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            new_pat_b = _restricted_read(
                app_url, tid_b, "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 680", (tid_b,)
            )[0][0]
            assert new_pat_b != old_pat_b
            assert draft_b.restore_epoch == 1
            assert draft_b.patient_id == new_pat_b

            # Verify no idle GATE_NAMESPACE ShareLock remains held after propose_payment_draft returned.
            leftover = _system_exec(
                url,
                """
                SELECT COUNT(*) FROM pg_locks
                WHERE locktype = 'advisory'
                  AND classid = (%s::int)::oid
                  AND objid = (%s::int)::oid
                  AND objsubid = 2
                  AND mode = 'ShareLock'
                  AND granted = TRUE
                """,
                (GATE_NAMESPACE, tid_b),
                fetch=True,
            )[0][0]
            assert int(leftover) == 0, f"Expected 0 idle ShareLocks after propose, found {leftover}"

            # Confirm draft at epoch=1 succeeds on new_pat_b.
            async with factory() as db:
                actor = await db.get(models.User, adm_b)
                wf_b.db = db
                res_ok = await wf_b.confirm_draft(
                    draft_b.draft_id,
                    actor=actor,
                    idempotency_key=f"prop-ok-{uuid.uuid4().hex[:8]}",
                    expected_restore_epoch=1,
                )
                assert res_ok["patient_id"] == new_pat_b

            # Propose a second epoch=1 draft, then advance tenant 1->2; explicit epoch=2 MUST fail 409!
            async with factory() as db:
                actor = await db.get(models.User, adm_b)
                wf2 = AIDraftWorkflowService(db, tid_b, gateway=FakeAIGateway())
                with sync_maker() as qsess:
                    draft2 = await wf2.propose_payment_draft(
                        actor=actor,
                        raw_file_number="680",
                        amount="80.00",
                        idempotency_key=f"prop2-{uuid.uuid4().hex[:8]}",
                        quota_session=qsess,
                        now_utc=datetime.now(timezone.utc),
                    )
                assert draft2.restore_epoch == 1
                _system_exec(url, "UPDATE tenants SET restore_epoch = 2 WHERE id = %s", (tid_b,))
                with pytest.raises(RestoreEpochMismatchError):
                    await wf2.confirm_draft(
                        draft2.draft_id,
                        actor=actor,
                        idempotency_key=f"prop2-stale-{uuid.uuid4().hex[:8]}",
                        expected_restore_epoch=2,
                    )

            assert _restricted_read(app_url, tid_b, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_b,))[0][0] == 1
            assert _restricted_read(app_url, tid_b, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid_b,))[0][0] == 1
        finally:
            await client.aclose()
            sync_engine.dispose()
            await engine.dispose()

    _run_async(_run_part_b())


def test_r006_live_assistant_patient_payment_barrier_and_headerless_contract(
    pg15_env, monkeypatch
):
    """Live assistant HTTP path (POST /api/v1/ai/actions/{id}/confirm WITHOUT X-Tenant-Restore-Epoch,
    matching frontend/src/api/ai.js) — distinct from diagnostic AIDraftWorkflowService.

    Part A: Patient-bound create_payment draft is protected by the REAL archive restore
    barrier (RestoreBarrierError: patient_context_requires_reselection) both before and
    after confirming payment under the current headerless contract.
    Part B: General draft headerless confirm racing paused real restore blocks on
    GATE_NAMESPACE ShareLock and returns 409 after restore expires it (0 executions).
    """
    from backend import models
    from backend.core.security import AssistantContentEncryption
    from backend.services import number_counter_service
    from backend.services.assistant_actions_service import mint_action_challenge
    from backend.services.assistant_restore_barrier import RestoreBarrierError
    from backend.services.assistant_storage import store_assistant_action_draft
    from backend.services.tenant_archive_import import GATE_NAMESPACE
    from backend.services.tenant_backup_config import supported_archive_revisions

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    keys, installation = _enable_backup_env(monkeypatch)
    current_rev = _system_exec(
        url, "SELECT version_num FROM alembic_version LIMIT 1", fetch=True
    )[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    def _enable_assistant_flags(tenant_id: int) -> None:
        for flag_key in ("assistant_durable_rollout", "assistant_writers_enabled"):
            _system_exec(
                url,
                """
                INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
                VALUES (%s, TRUE, 100, 'Synthetic R006 AI flag')
                ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
                """,
                (flag_key,),
            )
            _system_exec(
                url,
                """
                DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = %s
                """,
                (tenant_id, flag_key),
            )
            _system_exec(
                url,
                """
                INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
                VALUES (%s, %s, TRUE)
                """,
                (tenant_id, flag_key),
            )

    # Part A: Patient-bound create_payment draft vs real archive restore barrier.
    clinic_a = _seed_clinic(url, tag="livepay", restore_epoch=0)
    tid_a, adm_a, doc_a = clinic_a["tenant_id"], clinic_a["admin_id"], clinic_a["doctor_id"]
    _enable_assistant_flags(tid_a)
    pat_a = _seed_patient(url, tenant_id=tid_a, name="Live AI Patient", clinic_file_number=690)
    _seed_treatment(url, tenant_id=tid_a, patient_id=pat_a, doctor_id=doc_a, cost=Decimal("1000.00"))

    # Part B: General draft headerless confirm racing real restore.
    clinic_b = _seed_clinic(url, tag="livegen", restore_epoch=0)
    tid_b, adm_b = clinic_b["tenant_id"], clinic_b["admin_id"]
    _enable_assistant_flags(tid_b)

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client_a, csrf_a = await _login_client(clinic_a["admin_username"])
        client_b, csrf_b = await _login_client(clinic_b["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            now_utc = datetime.now(timezone.utc)
            now_naive = now_utc.replace(tzinfo=None)

            # Part A setup: archive + patient-bound create_payment draft.
            archive_a, op_a1 = await _export_preview_confirm(client_a, csrf_a)
            conv_a = str(uuid.uuid4())
            action_a = str(uuid.uuid4())
            draft_a = str(uuid.uuid4())
            async with factory() as db:
                db.add(
                    models.AssistantConversation(
                        id=conv_a,
                        tenant_id=tid_a,
                        owner_user_id=adm_a,
                        kind="patient",
                        patient_id=pat_a,
                        version=1,
                        created_at=now_naive,
                        last_message_at=now_naive,
                        expires_at=now_naive + timedelta(days=30),
                    )
                )
                await db.flush()
                d_row = store_assistant_action_draft(
                    db,
                    draft_id=draft_a,
                    action_id=action_a,
                    tenant_id=tid_a,
                    owner_user_id=adm_a,
                    conversation_id=conv_a,
                    tool_name="create_payment",
                    parameters={
                        "patient_id": pat_a,
                        "patient_name": "Live AI Patient",
                        "amount": "150.00",
                    },
                    patient_id=pat_a,
                    state="ready",
                    version=1,
                    expires_at=now_naive + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                challenge_a = mint_action_challenge(d_row, now=now_utc, cipher=cipher)
                await db.commit()

            # Real restore MUST be refused atomically by the patient-context barrier.
            with pytest.raises(RestoreBarrierError, match=r"^patient_context_requires_reselection:"):
                await _run_restore_task(
                    tenant_id=tid_a,
                    op_id=op_a1,
                    installation=installation,
                    keys=keys,
                    supported_revs=supported_revs,
                )
            assert _system_exec(url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_a,), fetch=True)[0][0] == 0
            assert _restricted_read(app_url, tid_a, "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s", (tid_a, op_a1))[0][0] == "failed"
            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM patients WHERE tenant_id = %s AND id = %s", (tid_a, pat_a))[0][0] == 1
            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_a,))[0][0] == 0

            # Live HTTP v2 confirm for financial create_payment (matched key + epoch=0).
            pay_key_a = f"live-pay-{uuid.uuid4().hex[:10]}"
            confirm_res = await client_a.post(
                f"/api/v1/ai/actions/{action_a}/confirm",
                headers=_v2_headers(pay_key_a, csrf_token=csrf_a, restore_epoch=0),
                json={
                    "version": 1,
                    "challenge": challenge_a,
                    "idempotency_key": pay_key_a,
                },
            )
            assert confirm_res.status_code == 200, confirm_res.text
            data_a = confirm_res.json()["data"]
            assert data_a["execution_status"] == "succeeded"
            assert data_a["target_entity_type"] == "payment"
            assert _restricted_read(app_url, tid_a, "SELECT patient_id, amount FROM payments WHERE tenant_id = %s", (tid_a,)) == [(pat_a, Decimal("150.00"))]
            assert _restricted_read(app_url, tid_a, "SELECT state, patient_id FROM assistant_executions WHERE tenant_id = %s", (tid_a,), user_id=adm_a) == [("succeeded", pat_a)]

            # Subsequent restore MUST still fail closed via patient-context barrier.
            op_a2 = await _preview_and_confirm(client_a, csrf_a, archive_a)
            with pytest.raises(RestoreBarrierError, match=r"^patient_context_requires_reselection:"):
                await _run_restore_task(
                    tenant_id=tid_a,
                    op_id=op_a2,
                    installation=installation,
                    keys=keys,
                    supported_revs=supported_revs,
                )
            assert _system_exec(url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_a,), fetch=True)[0][0] == 0
            assert _restricted_read(app_url, tid_a, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid_a,))[0][0] == 1

            # Part B: General draft headerless confirm racing paused real restore.
            _, op_b = await _export_preview_confirm(client_b, csrf_b)
            conv_b = str(uuid.uuid4())
            action_b = str(uuid.uuid4())
            draft_b = str(uuid.uuid4())
            async with factory() as db:
                db.add(
                    models.AssistantConversation(
                        id=conv_b,
                        tenant_id=tid_b,
                        owner_user_id=adm_b,
                        kind="general",
                        patient_id=None,
                        version=1,
                        created_at=now_naive,
                        last_message_at=now_naive,
                        expires_at=now_naive + timedelta(days=30),
                    )
                )
                await db.flush()
                d_row_b = store_assistant_action_draft(
                    db,
                    draft_id=draft_b,
                    action_id=action_b,
                    tenant_id=tid_b,
                    owner_user_id=adm_b,
                    conversation_id=conv_b,
                    tool_name="learn_clinic_info",
                    parameters={"info_text": "Clinic opens at 10 AM.", "category": "general"},
                    patient_id=None,
                    state="ready",
                    version=1,
                    expires_at=now_naive + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                challenge_b = mint_action_challenge(d_row_b, now=now_utc, cipher=cipher)
                await db.commit()

            holding = asyncio.Event()
            release = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first = True

            async def _paused_b(*args, **kwargs):
                nonlocal first
                res = await orig_advance(*args, **kwargs)
                if first:
                    first = False
                    holding.set()
                    await release.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused_b)

            restore_b: asyncio.Task | None = None
            confirm_b: asyncio.Task | None = None
            try:
                restore_b = asyncio.create_task(
                    _run_restore_task(
                        tenant_id=tid_b,
                        op_id=op_b,
                        installation=installation,
                        keys=keys,
                        supported_revs=supported_revs,
                    )
                )
                await asyncio.wait_for(holding.wait(), timeout=15.0)
                confirm_b = asyncio.create_task(
                    client_b.post(
                        f"/api/v1/ai/actions/{action_b}/confirm",
                        headers={"X-CSRF-Token": csrf_b},
                        json={
                            "version": 1,
                            "challenge": challenge_b,
                            "idempotency_key": f"live-gen-{uuid.uuid4().hex[:10]}",
                        },
                    )
                )
                await _wait_for_advisory_waiter(
                    url,
                    namespace=GATE_NAMESPACE,
                    tenant_id=tid_b,
                    owner_mode="ExclusiveLock",
                    waiter_mode="ShareLock",
                    abort_if_done=[confirm_b],
                )
                release.set()
                await asyncio.wait_for(restore_b, timeout=15.0)
                res_b = await asyncio.wait_for(confirm_b, timeout=15.0)
            finally:
                release.set()
                pending = [t for t in (confirm_b, restore_b) if t and not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            assert res_b.status_code == 409, res_b.text
            assert _system_exec(url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_b,), fetch=True)[0][0] == 1
            assert _restricted_read(app_url, tid_b, "SELECT state FROM assistant_action_drafts WHERE tenant_id = %s AND id = %s", (tid_b, draft_b), user_id=adm_b)[0][0] == "expired"
            assert _restricted_read(app_url, tid_b, "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s", (tid_b,), user_id=adm_b)[0][0] == 0
        finally:
            await client_a.aclose()
            await client_b.aclose()
            await engine.dispose()

    _run_async(_run())


def test_r006_diagnostic_ai_draft_proposal_preserves_caller_transaction(
    pg15_env, monkeypatch
):
    """Diagnostic AIDraftWorkflowService.propose_payment_draft must never commit
    or roll back a borrowed caller transaction (self.db):
    - Core SQL DML before successful proposal remains uncommitted and visible
      only inside the caller tx; rollback discards it; reloaded actor confirms.
    - Flushed ORM change (db.new/dirty/deleted all empty) before successful
      proposal remains uncommitted and visible only inside the caller tx.
    - Missing-patient 404 DraftWorkflowError neither commits nor rolls back
      caller-owned uncommitted writes (caller commit later persists them).
    - Snapshot exception (RestoreEpochUnknownError) does not roll back
      caller-owned uncommitted writes.
    - Zero idle GATE_NAMESPACE ShareLocks remain after every proposal outcome.
    - Restricted AsyncRlsSession context is respected (cross-tenant cannot read).
    """
    from sqlalchemy import create_engine, select, text
    from sqlalchemy.orm import sessionmaker

    from backend import models
    from backend.database import CustomAsyncRlsSession, RlsContext
    from backend.services.ai_gateway_workflow import (
        AIDraftWorkflowService,
        DraftWorkflowError,
        FakeAIGateway,
    )
    from backend.services.financial_intent_service import (
        FinancialIntentService,
        RestoreEpochUnknownError,
    )
    from backend.services.subscription_service import SubscriptionService
    from backend.services.tenant_archive_import import GATE_NAMESPACE

    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]

    clinic = _seed_clinic(url, tag="aidtxown", restore_epoch=0)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Caller Tx Patient", clinic_file_number=695)
    _system_exec(url, "UPDATE patients SET notes = 'initial-notes' WHERE id = %s", (pat_id,))
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    def _share_lock_pids(tenant_id: int) -> list[int]:
        rows = _system_exec(
            url,
            """
            SELECT pid FROM pg_locks
            WHERE locktype = 'advisory'
              AND classid = (%s::int)::oid
              AND objid = (%s::int)::oid
              AND objsubid = 2
              AND mode = 'ShareLock'
              AND granted = TRUE
            ORDER BY pid
            """,
            (GATE_NAMESPACE, tenant_id),
            fetch=True,
        )
        return [int(r[0]) for r in rows]

    async def _run():
        owner_engine = create_async_engine(_async_pg_url(url), pool_size=2, max_overflow=1)
        owner_factory = async_sessionmaker(owner_engine, expire_on_commit=False, class_=AsyncSession)
        app_engine = create_async_engine(_async_pg_url(app_url), pool_size=4, max_overflow=2)
        sync_engine = create_engine(url, pool_pre_ping=True)
        sync_maker = sessionmaker(bind=sync_engine, autoflush=False, autocommit=False)
        try:
            async with owner_factory() as setup_db:
                await SubscriptionService.seed_launch_catalog(setup_db)
                plans = {p.name: p for p in await SubscriptionService.get_all_plans(setup_db)}
                tenant = await setup_db.get(models.Tenant, tid)
                tenant.plan_id = plans["business"].id
                tenant.policy_revision = plans["business"].policy_revision
                await setup_db.commit()

            # 0) Standalone read-only proposal leaves 0 idle GATE_NAMESPACE ShareLocks.
            async with CustomAsyncRlsSession(
                bind=app_engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
                autoflush=False,
            ) as db:
                actor = await db.get(models.User, adm_id)
                assert _share_lock_pids(tid) == []
                wf0 = AIDraftWorkflowService(db, tid, gateway=FakeAIGateway())
                with sync_maker() as qsess:
                    d0 = await wf0.propose_payment_draft(
                        actor=actor,
                        raw_file_number="695",
                        amount="30.00",
                        idempotency_key=f"txidle-{uuid.uuid4().hex[:8]}",
                        quota_session=qsess,
                        now_utc=datetime.now(timezone.utc),
                    )
                assert d0.restore_epoch == 0
                assert d0.patient_id == pat_id
                assert _share_lock_pids(tid) == []

            # 1) Core SQL UPDATE + successful proposal -> caller keeps ownership (and its own clinic_write_gate lock);
            #    snap_db releases its lock immediately; rollback discards DML; reloaded actor confirms.
            async with CustomAsyncRlsSession(
                bind=app_engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
                autoflush=False,
            ) as db:
                actor = await db.get(models.User, adm_id)
                caller_pid = int((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                await db.execute(
                    text("UPDATE patients SET notes = 'caller-core-uncommitted' WHERE tenant_id = :tid AND id = :pid"),
                    {"tid": tid, "pid": pat_id},
                )
                assert not db.new and not db.dirty and not db.deleted
                # clinic_write_gate trigger acquired ShareLock on caller's own connection.
                locks_before = _share_lock_pids(tid)
                assert locks_before == [caller_pid]

                wf = AIDraftWorkflowService(db, tid, gateway=FakeAIGateway())
                with sync_maker() as qsess:
                    draft = await wf.propose_payment_draft(
                        actor=actor,
                        raw_file_number="695",
                        amount="120.00",
                        idempotency_key=f"txcore-{uuid.uuid4().hex[:8]}",
                        quota_session=qsess,
                        now_utc=datetime.now(timezone.utc),
                    )
                assert draft.restore_epoch == 0
                assert draft.patient_id == pat_id
                assert (
                    await db.execute(
                        text("SELECT notes FROM patients WHERE tenant_id = :tid AND id = :pid"),
                        {"tid": tid, "pid": pat_id},
                    )
                ).scalar_one() == "caller-core-uncommitted"
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("initial-notes",)]
                # Only caller's own gate lock remains: snap_db released its lock, caller's lock was NOT released.
                assert _share_lock_pids(tid) == [caller_pid]

                await db.rollback()
                assert _share_lock_pids(tid) == []
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("initial-notes",)]

                # Reload expired actor after caller rollback before confirming.
                actor = await db.get(models.User, adm_id)
                res = await wf.confirm_draft(
                    draft.draft_id,
                    actor=actor,
                    idempotency_key=f"txcore-ok-{uuid.uuid4().hex[:8]}",
                    expected_restore_epoch=0,
                )
                assert res["patient_id"] == pat_id
                assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)) == [(1,)]
                assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,)) == [(1,)]

            # 2) Flushed ORM edit (empty new/dirty/deleted) + successful proposal -> caller keeps ownership.
            async with CustomAsyncRlsSession(
                bind=app_engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
                autoflush=False,
            ) as db:
                actor = await db.get(models.User, adm_id)
                caller_pid = int((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                pat = await db.get(models.Patient, pat_id)
                pat.notes = "caller-orm-flushed"
                await db.flush()
                assert not db.new and not db.dirty and not db.deleted
                assert _share_lock_pids(tid) == [caller_pid]

                wf = AIDraftWorkflowService(db, tid, gateway=FakeAIGateway())
                with sync_maker() as qsess:
                    draft = await wf.propose_payment_draft(
                        actor=actor,
                        raw_file_number="695",
                        amount="45.00",
                        idempotency_key=f"txorm-{uuid.uuid4().hex[:8]}",
                        quota_session=qsess,
                        now_utc=datetime.now(timezone.utc),
                    )
                assert draft.restore_epoch == 0
                assert draft.patient_id == pat_id
                assert (
                    await db.execute(
                        select(models.Patient.notes).where(
                            models.Patient.tenant_id == tid,
                            models.Patient.id == pat_id,
                        )
                    )
                ).scalar_one() == "caller-orm-flushed"
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("initial-notes",)]
                assert _share_lock_pids(tid) == [caller_pid]

                await db.rollback()
                assert _share_lock_pids(tid) == []
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("initial-notes",)]

            # 3) Missing-patient 404 DraftWorkflowError neither commits nor rolls back caller work.
            async with CustomAsyncRlsSession(
                bind=app_engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
                autoflush=False,
            ) as db:
                actor = await db.get(models.User, adm_id)
                caller_pid = int((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                await db.execute(
                    text("UPDATE patients SET notes = 'caller-keep-across-404' WHERE tenant_id = :tid AND id = :pid"),
                    {"tid": tid, "pid": pat_id},
                )
                assert _share_lock_pids(tid) == [caller_pid]
                wf = AIDraftWorkflowService(db, tid, gateway=FakeAIGateway())
                with sync_maker() as qsess:
                    with pytest.raises(DraftWorkflowError) as exc_404:
                        await wf.propose_payment_draft(
                            actor=actor,
                            raw_file_number="999999",
                            amount="60.00",
                            idempotency_key=f"tx404-{uuid.uuid4().hex[:8]}",
                            quota_session=qsess,
                            now_utc=datetime.now(timezone.utc),
                        )
                assert exc_404.value.status_code == 404
                assert (
                    await db.execute(
                        text("SELECT notes FROM patients WHERE tenant_id = :tid AND id = :pid"),
                        {"tid": tid, "pid": pat_id},
                    )
                ).scalar_one() == "caller-keep-across-404"
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("initial-notes",)]
                assert _share_lock_pids(tid) == [caller_pid]

                # Caller owns commit -> persisted only now.
                await db.commit()
                assert _share_lock_pids(tid) == []
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("caller-keep-across-404",)]

            # 4) Snapshot exception path does NOT roll back caller-owned uncommitted writes.
            async with CustomAsyncRlsSession(
                bind=app_engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
                autoflush=False,
            ) as db:
                actor = await db.get(models.User, adm_id)
                caller_pid = int((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                await db.execute(
                    text("UPDATE patients SET notes = 'caller-keep-across-error' WHERE tenant_id = :tid AND id = :pid"),
                    {"tid": tid, "pid": pat_id},
                )
                assert _share_lock_pids(tid) == [caller_pid]
                wf = AIDraftWorkflowService(db, tid, gateway=FakeAIGateway())

                async def _boom(*args, **kwargs):
                    raise RestoreEpochUnknownError("simulated unknown epoch")

                with monkeypatch.context() as mp:
                    mp.setattr(FinancialIntentService, "verify_restore_gate_and_epoch", _boom)
                    with sync_maker() as qsess:
                        with pytest.raises(RestoreEpochUnknownError, match="simulated unknown epoch"):
                            await wf.propose_payment_draft(
                                actor=actor,
                                raw_file_number="695",
                                amount="70.00",
                                idempotency_key=f"txerr-{uuid.uuid4().hex[:8]}",
                                quota_session=qsess,
                                now_utc=datetime.now(timezone.utc),
                            )

                assert (
                    await db.execute(
                        text("SELECT notes FROM patients WHERE tenant_id = :tid AND id = :pid"),
                        {"tid": tid, "pid": pat_id},
                    )
                ).scalar_one() == "caller-keep-across-error"
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("caller-keep-across-404",)]
                assert _share_lock_pids(tid) == [caller_pid]

                await db.rollback()
                assert _share_lock_pids(tid) == []
                assert _restricted_read(app_url, tid, "SELECT notes FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_id)) == [("caller-keep-across-404",)]

            # Zero extra payments/intents from aborted/404 proposals.
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)) == [(1,)]
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,)) == [(1,)]
        finally:
            sync_engine.dispose()
            await app_engine.dispose()
            await owner_engine.dispose()

    _run_async(_run())
