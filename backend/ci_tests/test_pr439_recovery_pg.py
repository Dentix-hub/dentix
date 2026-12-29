"""Real disposable PostgreSQL 15 recovery tests for PR439 (T-011, T-012, T-061, T-063).

Covers original acceptance criteria without fake caches or monkeypatching
``replace_clinic_business_data``:
- T-011 / F-04 / Restore C: omitted legacy section vs explicit empty list []
  through real HTTP backup preview/confirm and coordinator restore.
- T-012 / F-04 / Restore D: malformed archive FK rejection, mid-restore PG
  IntegrityError rollback after delete+insert batch, real PG
  ForeignKeyViolation (23503) rollback, durable failed operation status, and
  Clinic B isolation.
- T-061 / F-04 / Restore F: real HTTP payment flow + restore epoch fencing,
  blocking stale retries (epoch 0, epoch 1, omitted header) and fenced pending
  intents, listing stale intents, and exact missing-operation reconciliation
  with no phantom success.
- T-063 / F-04 / Restore H: two real separate uvicorn worker processes
  (REDIS_URL unset) + separate restore subprocess invoking real
  ``on_tenant_restore_confirmed`` + real ``DomainEvent`` outbox persistence
  (``held_for_review``) for both ``/api/v1/stats/dashboard`` and
  ``/api/v1/stats/finance``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import socket
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-recovery-secret-key-at-least-32")

SYNTH_BACKUP_KEY_ID = "pr439-rec-key"
SYNTH_BACKUP_KEY = b"r" * 32
SYNTH_BACKUP_KEY_B64 = base64.urlsafe_b64encode(SYNTH_BACKUP_KEY).decode("ascii")
SYNTH_INSTALLATION_ID = "pr439-rec-install"
SYNTH_PASSWORD = "Dentix-PR439!Recovery#2026"
MISSING_SECTION_ERROR_AR = "النسخة القديمة لا تشمل بيانات حالية في العيادة؛ لا يمكن استعادتها بأمان"

os.environ["TENANT_BACKUP_KEY_ID"] = SYNTH_BACKUP_KEY_ID
os.environ["TENANT_BACKUP_ENCRYPTION_KEY"] = SYNTH_BACKUP_KEY_B64
os.environ["DENTIX_INSTALLATION_ID"] = SYNTH_INSTALLATION_ID

_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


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
def pg15_env() -> dict[str, str]:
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
    app_url: str, tenant_id: int, sql: str, params: tuple = ()
) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _get_head_revision(system_url: str) -> str:
    return str(_system_exec(system_url, "SELECT version_num FROM alembic_version", fetch=True)[0][0])


def _v2_headers(
    idem_key: str | None = None,
    *,
    csrf_token: str | None = None,
    restore_epoch: int | None = None,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key or f"pr439-rec-{uuid.uuid4().hex[:14]}",
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
    if restore_epoch is not None:
        headers["X-Tenant-Restore-Epoch"] = str(restore_epoch)
    return headers


def _seed_clinic(
    system_url: str,
    *,
    tag: str,
    patient_file_numbers: tuple[int, ...] = (12,),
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
                VALUES (%s, 'active', 'business', TRUE, FALSE, 'UTC',
                        %s, %s, 0.00, 'off', 1, 0, %s, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"PR439Rec Clinic {suffix}", now_naive, end_naive, now_naive),
            )
            tenant_id = int(cur.fetchone()[0])

            admin_username = f"adm_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, 'PR439 Recovery Admin', %s,
                        'admin', TRUE, FALSE, FALSE,
                        0, 'all_assigned', TRUE,
                        0, 0, 0)
                RETURNING id
                """,
                (tenant_id, admin_username, f"{admin_username}@test.invalid", pw_hash),
            )
            admin_id = int(cur.fetchone()[0])

            doctor_username = f"doc_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, 'PR439 Recovery Doctor', %s,
                        'doctor', TRUE, FALSE, FALSE,
                        0, 'all_assigned', FALSE,
                        25, 0, 0)
                RETURNING id
                """,
                (tenant_id, doctor_username, f"{doctor_username}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            patient_ids: list[int] = []
            treatment_ids: list[int] = []
            for idx, file_num in enumerate(patient_file_numbers, start=1):
                cur.execute(
                    """
                    INSERT INTO patients (
                        tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                        is_deleted, version, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, FALSE, 1, %s)
                    RETURNING id
                    """,
                    (
                        tenant_id,
                        f"Patient {tag} #{idx}",
                        f"0100000{file_num:04d}",
                        file_num,
                        doctor_id,
                        now_naive,
                    ),
                )
                pid = int(cur.fetchone()[0])
                patient_ids.append(pid)

                cur.execute(
                    """
                    INSERT INTO treatments (
                        tenant_id, patient_id, doctor_id, procedure, cost, discount,
                        date, status, is_deleted
                    )
                    VALUES (%s, %s, %s, 'Crown', 1500.00, 0.00, %s, 'Completed', FALSE)
                    RETURNING id
                    """,
                    (tenant_id, pid, doctor_id, now_naive),
                )
                treatment_ids.append(int(cur.fetchone()[0]))
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": admin_username,
        "doctor_id": doctor_id,
        "doctor_username": doctor_username,
        "patient_ids": patient_ids,
        "patient_id": patient_ids[0],
        "treatment_ids": treatment_ids,
        "treatment_id": treatment_ids[0],
    }


async def _login_asgi(username: str) -> tuple[httpx.AsyncClient, str]:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD},
    )
    assert res.status_code == 200, f"Login failed for {username}: {res.status_code} {res.text}"
    csrf = client.cookies.get("csrf_token") or ""
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
    return client, csrf


async def _dispose_engines() -> None:
    from backend.database import async_engine, system_async_engine

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapper():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapper())


async def _run_restore_via_coordinator(tenant_id: int, operation_id: str, head_rev: str):
    from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services.tenant_archive import configured_keys
    from backend.services.tenant_backup_config import archive_max_bytes, supported_archive_revisions
    from backend.services.tenant_restore_coordinator import run_confirmed_restore

    token = set_current_tenant_id(tenant_id)
    try:
        _, keys, installation_id = configured_keys()
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tenant_id)) as db:
            return await run_confirmed_restore(
                db,
                tenant_id=tenant_id,
                operation_id=operation_id,
                installation_id=installation_id,
                keys=keys,
                supported_revisions=supported_archive_revisions(head_rev),
                max_bytes=archive_max_bytes(),
            )
    finally:
        clear_tenant_context(tenant_token=token)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _worker_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("REDIS_URL", None)
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["ENVIRONMENT"] = "test"
    env["RATE_LIMIT_MODE"] = "off"
    env["ENABLE_IN_PROCESS_WORKERS"] = "false"
    env["DB_SSL_MODE"] = "disable"
    env["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
    env["TENANT_BACKUP_KEY_ID"] = SYNTH_BACKUP_KEY_ID
    env["TENANT_BACKUP_ENCRYPTION_KEY"] = SYNTH_BACKUP_KEY_B64
    env["DENTIX_INSTALLATION_ID"] = SYNTH_INSTALLATION_ID
    return env


def _start_uvicorn_worker(port: int) -> subprocess.Popen:
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "backend.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--lifespan",
        "off",
        "--log-level",
        "warning",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        env=_worker_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 20.0
    health_url = f"http://127.0.0.1:{port}/api/v1/health"
    last_err = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=5)
            raise RuntimeError(
                f"uvicorn worker on port {port} exited early (rc={proc.returncode}):\n"
                f"stdout={out}\nstderr={err}"
            )
        try:
            r = httpx.get(health_url, timeout=1.0)
            if r.status_code == 200:
                return proc
        except Exception as exc:
            last_err = exc
        time.sleep(0.15)
    _stop_process(proc)
    raise RuntimeError(f"uvicorn worker on port {port} failed health check within 20s: {last_err}")


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _run_restore_event_subprocess(tenant_id: int, operation_id: str) -> subprocess.CompletedProcess:
    script = """
import asyncio
import sys
from sqlalchemy import select
from backend import models
from backend.database import system_session_scope, async_engine, system_async_engine
from backend.services.event_service import event_service
from backend.workers.handlers import on_tenant_restore_confirmed

async def main(tenant_id: int, operation_id: str):
    try:
        async with system_session_scope() as db:
            ev = (
                await db.execute(
                    select(models.DomainEvent).where(
                        models.DomainEvent.tenant_id == tenant_id,
                        models.DomainEvent.event_type == "tenant.restore.confirmed",
                        models.DomainEvent.aggregate_id == operation_id,
                    )
                )
            ).scalar_one()
        await on_tenant_restore_confirmed(ev)
        async with system_session_scope() as db:
            await event_service.mark_completed(db, ev.id)
        print(f"RESTORE_EVENT_COMPLETED event_id={ev.id} op_id={operation_id}")
    finally:
        await async_engine.dispose()
        if system_async_engine is not None:
            await system_async_engine.dispose()

asyncio.run(main(int(sys.argv[1]), sys.argv[2]))
"""
    res = subprocess.run(
        [sys.executable, "-c", script, str(tenant_id), operation_id],
        cwd=str(PROJECT_ROOT),
        env=_worker_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, (
        f"Restore subprocess failed (rc={res.returncode}):\nstdout={res.stdout}\nstderr={res.stderr}"
    )
    return res


def _run_outbox_poll_subprocess(tenant_id: int, event_id: int) -> dict[str, Any]:
    script = """
import asyncio
import json
import sys
from backend.database import system_session_scope, async_engine, system_async_engine
from backend.services.event_service import event_service
from backend.workers.event_processor import process_event_in_isolated_session
import backend.workers.handlers  # noqa: F401

async def main(tenant_id: int, event_id: int):
    try:
        async with system_session_scope() as db:
            claimed = await event_service.get_pending_events(db, limit=100)
            claimed_ids = [ev.id for ev in claimed]
            target_claimed = event_id in claimed_ids
        print("RESULT_JSON=" + json.dumps({
            "claimed_ids": claimed_ids,
            "target_claimed": target_claimed,
        }))
    finally:
        await async_engine.dispose()
        if system_async_engine is not None:
            await system_async_engine.dispose()

asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))
"""
    res = subprocess.run(
        [sys.executable, "-c", script, str(tenant_id), str(event_id)],
        cwd=str(PROJECT_ROOT),
        env=_worker_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, (
        f"Outbox poll subprocess failed (rc={res.returncode}):\nstdout={res.stdout}\nstderr={res.stderr}"
    )
    import json

    for line in res.stdout.splitlines():
        if line.startswith("RESULT_JSON="):
            return json.loads(line[len("RESULT_JSON=") :])
    raise AssertionError(f"No RESULT_JSON in subprocess stdout: {res.stdout}")


def _delete_payment_cascade(system_url: str, *, tenant_id: int, payment_id: int) -> None:
    _system_exec(
        system_url,
        "DELETE FROM installment_payment_allocations WHERE tenant_id = %s AND payment_id = %s",
        (tenant_id, payment_id),
    )
    _system_exec(
        system_url,
        """
        DELETE FROM doctor_commission_postings
        WHERE tenant_id = %s
          AND payment_allocation_id IN (
              SELECT id FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s
          )
        """,
        (tenant_id, tenant_id, payment_id),
    )
    _system_exec(
        system_url,
        "DELETE FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s",
        (tenant_id, payment_id),
    )
    _system_exec(
        system_url,
        "DELETE FROM payments WHERE tenant_id = %s AND id = %s",
        (tenant_id, payment_id),
    )


# ---------------------------------------------------------------------------
# T-011 / F-04 / Restore C
# ---------------------------------------------------------------------------
def test_t011_missing_legacy_section_vs_explicit_empty_preview_and_restore(pg15_env):
    from backend.services.tenant_archive import ArchiveError, decode_archive, encode_archive

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    head_rev = _get_head_revision(sys_url)
    legacy_supported_rev = "e7f8a9b0c1d2"

    clinic_a = _seed_clinic(sys_url, tag="t011a", patient_file_numbers=(101,))
    clinic_b = _seed_clinic(sys_url, tag="t011b", patient_file_numbers=(201,))
    tid_a, admin_a, pat_a = clinic_a["tenant_id"], clinic_a["admin_id"], clinic_a["patient_id"]
    tid_b, pat_b = clinic_b["tenant_id"], clinic_b["patient_id"]

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    _system_exec(
        sys_url,
        """
        INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
        VALUES (%s, %s, %s, 600.00, %s, 'cash', 1, FALSE)
        """,
        (tid_a, pat_a, admin_a, now_naive),
    )

    async def _run():
        client, csrf = await _login_asgi(clinic_a["admin_username"])
        try:
            # Export Clinic A archive (0 patient_account_adjustments).
            exp = await client.get("/api/v1/settings/backup/archive")
            assert exp.status_code == 200, exp.text
            _, decoded = decode_archive(
                exp.content,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                keys={SYNTH_BACKUP_KEY_ID: SYNTH_BACKUP_KEY},
            )
            assert decoded["data"]["patient_account_adjustments"] == []

            # Part A: Omitted section with supported older revision when live section is empty.
            omitted_payload = {
                "data": {
                    k: v
                    for k, v in decoded["data"].items()
                    if k != "patient_account_adjustments"
                }
            }
            omitted_archive = encode_archive(
                omitted_payload,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                schema_revision=legacy_supported_rev,
                key_id=SYNTH_BACKUP_KEY_ID,
                key=SYNTH_BACKUP_KEY,
            )
            prev_omitted = await client.post(
                "/api/v1/settings/backup/preview",
                content=omitted_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev_omitted.status_code == 200, prev_omitted.text
            p_data = prev_omitted.json()["data"]
            assert "patient_account_adjustments" in p_data["missing_sections"]
            assert p_data["section_statuses"]["patient_account_adjustments"] == "unknown_missing"
            assert p_data["section_statuses"]["patients"] == "present"
            assert p_data["section_statuses"]["payments"] == "present"

            # Legacy v1.0 JSON containing live populated sections while omitting patient_account_adjustments
            # also discloses unknown_missing without falsely failing on unrelated live rows.
            legacy_json = {
                "version": "1.0",
                "tenant_id": tid_a,
                "exported_at": "2026-01-01T00:00:00Z",
                "data": {
                    "users": [
                        {
                            "id": admin_a,
                            "tenant_id": tid_a,
                            "username": clinic_a["admin_username"],
                            "role": "admin",
                        },
                        {
                            "id": clinic_a["doctor_id"],
                            "tenant_id": tid_a,
                            "username": clinic_a["doctor_username"],
                            "role": "doctor",
                        },
                    ],
                    "patients": decoded["data"]["patients"],
                    "treatments": decoded["data"]["treatments"],
                    "payments": decoded["data"]["payments"],
                },
            }
            prev_legacy = await client.post(
                "/api/v1/settings/backup/preview",
                json=legacy_json,
                headers={"X-CSRF-Token": csrf},
            )
            assert prev_legacy.status_code == 200, prev_legacy.text
            l_data = prev_legacy.json()["data"]
            assert l_data["legacy_unverified"] is True
            assert "patient_account_adjustments" in l_data["missing_sections"]
            assert l_data["section_statuses"]["patient_account_adjustments"] == "unknown_missing"

            # Confirm the omitted-section .dentix preview, then insert a live row BEFORE restore.
            conf_omitted = await client.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": p_data["operation_id"],
                    "confirmation": p_data["confirmation"],
                    "archive_digest": p_data["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert conf_omitted.status_code == 200, conf_omitted.text
            assert conf_omitted.json()["data"]["status"] == "confirmed"

            _system_exec(
                sys_url,
                """
                INSERT INTO patient_account_adjustments (
                    tenant_id, patient_id, adjustment_type, amount, doctor_id,
                    date, notes, created_by_user_id, is_voided, created_at
                )
                VALUES (%s, %s, 'general_discount', 100.00, %s, %s, 'late-live-adj', %s, FALSE, %s)
                """,
                (tid_a, pat_a, admin_a, now_naive, admin_a, now_naive),
            )

            with pytest.raises(ArchiveError) as exc_restore:
                await _run_restore_via_coordinator(tid_a, p_data["operation_id"], head_rev)
            assert MISSING_SECTION_ERROR_AR in str(exc_restore.value)

            op_row = _system_exec(
                sys_url,
                "SELECT status, error_code, encrypted_payload FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid_a, p_data["operation_id"]),
                fetch=True,
            )[0]
            assert op_row == ("failed", "restore_failed", None)

            adj_rows_after_block = _restricted_read(
                app_url,
                tid_a,
                "SELECT adjustment_type, amount FROM patient_account_adjustments WHERE tenant_id = %s",
                (tid_a,),
            )
            assert adj_rows_after_block == [("general_discount", Decimal("100.00"))]

            # Part B: With live adjustment present, preview rejects omitted section safely.
            ops_before = _system_exec(
                sys_url,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s AND status = 'previewed'",
                (tid_a,),
                fetch=True,
            )[0][0]
            prev_blocked = await client.post(
                "/api/v1/settings/backup/preview",
                content=omitted_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev_blocked.status_code == 400, prev_blocked.text
            assert MISSING_SECTION_ERROR_AR in prev_blocked.json()["detail"]

            ops_after = _system_exec(
                sys_url,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s AND status = 'previewed'",
                (tid_a,),
                fetch=True,
            )[0][0]
            assert ops_after == ops_before
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s",
                (tid_a,),
            )[0][0] == 1

            # Part C: Explicit empty list [] when live section has data -> preview marks present and restore succeeds.
            exp2 = await client.get("/api/v1/settings/backup/archive")
            assert exp2.status_code == 200, exp2.text
            _, decoded2 = decode_archive(
                exp2.content,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                keys={SYNTH_BACKUP_KEY_ID: SYNTH_BACKUP_KEY},
            )
            assert len(decoded2["data"]["patient_account_adjustments"]) == 1
            explicit_empty_payload = {
                **decoded2,
                "data": {**decoded2["data"], "patient_account_adjustments": []},
            }
            explicit_empty_archive = encode_archive(
                explicit_empty_payload,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                schema_revision=head_rev,
                key_id=SYNTH_BACKUP_KEY_ID,
                key=SYNTH_BACKUP_KEY,
            )
            prev_empty = await client.post(
                "/api/v1/settings/backup/preview",
                content=explicit_empty_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev_empty.status_code == 200, prev_empty.text
            e_data = prev_empty.json()["data"]
            assert e_data["missing_sections"] == []
            assert e_data["counts"]["patient_account_adjustments"] == 0
            assert e_data["section_statuses"]["patient_account_adjustments"] == "present"

            conf_empty = await client.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": e_data["operation_id"],
                    "confirmation": e_data["confirmation"],
                    "archive_digest": e_data["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert conf_empty.status_code == 200, conf_empty.text
            assert conf_empty.json()["data"]["status"] == "confirmed"

            await _run_restore_via_coordinator(tid_a, e_data["operation_id"], head_rev)

            op_done = _system_exec(
                sys_url,
                "SELECT status, encrypted_payload FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid_a, e_data["operation_id"]),
                fetch=True,
            )[0]
            assert op_done == ("completed", None)
        finally:
            await client.aclose()

    _run_async(_run())

    # Independent PG verification.
    assert _restricted_read(
        app_url, tid_a, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid_a,)
    )[0][0] == 0
    assert _restricted_read(
        app_url, tid_a, "SELECT COUNT(*) FROM patients WHERE tenant_id = %s", (tid_a,)
    )[0][0] == 1
    assert _restricted_read(
        app_url, tid_a, "SELECT amount FROM payments WHERE tenant_id = %s", (tid_a,)
    ) == [(Decimal("600.00"),)]
    assert _system_exec(
        sys_url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_a,), fetch=True
    )[0][0] == 1
    assert _restricted_read(
        app_url, tid_b, "SELECT id FROM patients WHERE tenant_id = %s", (tid_b,)
    ) == [(pat_b,)]


# ---------------------------------------------------------------------------
# T-012 / F-04 / Restore D
# ---------------------------------------------------------------------------
def test_t012_invalid_fk_and_mid_restore_db_rollback_persists_failure(pg15_env):
    from backend import models
    from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services.tenant_archive import ArchiveError, configured_keys, decode_archive, encode_archive
    from backend.services.tenant_backup_config import archive_max_bytes, supported_archive_revisions
    from backend.services.tenant_restore_coordinator import _execute_confirmed_restore
    from backend.services.tenant_restore_preview import create_restore_preview

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    head_rev = _get_head_revision(sys_url)

    clinic_a = _seed_clinic(sys_url, tag="t012a", patient_file_numbers=(301, 302))
    clinic_b = _seed_clinic(sys_url, tag="t012b", patient_file_numbers=(401,))
    tid_a, admin_a = clinic_a["tenant_id"], clinic_a["admin_id"]
    pat_a1, pat_a2 = clinic_a["patient_ids"]
    tid_b, admin_b, pat_b = clinic_b["tenant_id"], clinic_b["admin_id"], clinic_b["patient_id"]

    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    now_aware = datetime.now(timezone.utc)
    transfer_gid = str(uuid.uuid4())
    global_proc_name = f"GlobalRecProc_{uuid.uuid4().hex[:8]}"

    with psycopg2.connect(sys_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO procedures (name, code, category, price, tenant_id)
                VALUES (%s, %s, 'general', 500.00, NULL)
                RETURNING id
                """,
                (global_proc_name, f"GRP_{uuid.uuid4().hex[:6]}"),
            )
            global_proc_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                VALUES (%s, %s, %s, 400.00, %s, 'cash', 1, FALSE)
                RETURNING id
                """,
                (tid_a, pat_a1, admin_a, now_naive),
            )
            pay_a_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO installment_plans (
                    tenant_id, patient_id, title, total_amount, down_payment, status,
                    created_by_user_id, created_at, updated_at
                )
                VALUES (%s, %s, 'Ortho T012', 1200.00, 0.00, 'active', %s, %s, %s)
                RETURNING id
                """,
                (tid_a, pat_a1, admin_a, now_aware, now_aware),
            )
            plan_a_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO installment_items (
                    tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment, created_at, updated_at
                )
                VALUES
                    (%s, %s, 1, %s, 600.00, FALSE, %s, %s),
                    (%s, %s, 2, %s, 600.00, FALSE, %s, %s)
                RETURNING id
                """,
                (
                    tid_a, plan_a_id, date(2026, 6, 1), now_aware, now_aware,
                    tid_a, plan_a_id, date(2026, 7, 1), now_aware, now_aware,
                ),
            )
            item_ids = [int(r[0]) for r in cur.fetchall()]

            cur.execute(
                """
                INSERT INTO installment_payment_allocations (
                    tenant_id, payment_id, installment_item_id, amount, created_by_user_id, created_at, is_voided
                )
                VALUES (%s, %s, %s, 400.00, %s, %s, FALSE)
                """,
                (tid_a, pay_a_id, item_ids[0], admin_a, now_aware),
            )

            cur.execute(
                """
                INSERT INTO patient_account_adjustments (
                    tenant_id, patient_id, adjustment_type, amount, doctor_id,
                    counterparty_patient_id, transfer_group_id, date, notes,
                    created_by_user_id, is_voided, created_at
                )
                VALUES
                    (%s, %s, 'general_discount', 100.00, %s, NULL, NULL, %s, 'disc', %s, FALSE, %s),
                    (%s, %s, 'transfer_out', 200.00, %s, %s, %s, %s, 'xfer', %s, FALSE, %s),
                    (%s, %s, 'transfer_in', 200.00, %s, %s, %s, %s, 'xfer', %s, FALSE, %s)
                """,
                (
                    tid_a, pat_a1, admin_a, now_naive, admin_a, now_naive,
                    tid_a, pat_a1, admin_a, pat_a2, transfer_gid, now_naive, admin_a, now_naive,
                    tid_a, pat_a2, admin_a, pat_a1, transfer_gid, now_naive, admin_a, now_naive,
                ),
            )

            cur.execute(
                """
                INSERT INTO medical_alert_confirmations (tenant_id, patient_id, user_id, alert_key, procedure_ref, confirmed_at)
                VALUES (%s, %s, %s, 'drug_allergy', 'ext-t012', %s)
                """,
                (tid_a, pat_a1, admin_a, now_aware),
            )

            cur.execute(
                """
                INSERT INTO price_lists (
                    tenant_id, name, type, is_default, is_active,
                    coverage_percent, copay_percent, copay_fixed, created_at, updated_at
                )
                VALUES (%s, 'Cash T012', 'cash', TRUE, TRUE, 100.0, 0.0, 0.0, %s, %s)
                RETURNING id
                """,
                (tid_a, now_naive, now_naive),
            )
            plist_a_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO price_list_items (price_list_id, procedure_id, price, discount_percent, requires_approval, created_at, updated_at)
                VALUES (%s, %s, 500.00, 0.0, FALSE, %s, %s)
                RETURNING id
                """,
                (plist_a_id, global_proc_id, now_naive, now_naive),
            )
            plist_item_a_id = int(cur.fetchone()[0])

            # Clinic B control data.
            cur.execute(
                """
                INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                VALUES (%s, %s, %s, 555.00, %s, 'cash', 1, FALSE)
                RETURNING id
                """,
                (tid_b, pat_b, admin_b, now_naive),
            )
            pay_b_id = int(cur.fetchone()[0])
        conn.commit()

    def _snapshot_a():
        return {
            "patients": _restricted_read(app_url, tid_a, "SELECT id, name FROM patients WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "payments": _restricted_read(app_url, tid_a, "SELECT id, amount FROM payments WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "plans": _restricted_read(app_url, tid_a, "SELECT id, total_amount FROM installment_plans WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "items": _restricted_read(app_url, tid_a, "SELECT id, sequence_no, amount FROM installment_items WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "allocs": _restricted_read(app_url, tid_a, "SELECT id, payment_id, installment_item_id, amount FROM installment_payment_allocations WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "adjs": _restricted_read(app_url, tid_a, "SELECT id, adjustment_type, amount FROM patient_account_adjustments WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "alerts": _restricted_read(app_url, tid_a, "SELECT id, alert_key FROM medical_alert_confirmations WHERE tenant_id = %s ORDER BY id", (tid_a,)),
            "epoch": _system_exec(sys_url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid_a,), fetch=True)[0][0],
        }

    def _snapshot_b():
        return {
            "patients": _restricted_read(app_url, tid_b, "SELECT id, name FROM patients WHERE tenant_id = %s ORDER BY id", (tid_b,)),
            "payments": _restricted_read(app_url, tid_b, "SELECT id, amount FROM payments WHERE tenant_id = %s ORDER BY id", (tid_b,)),
        }

    snap_a_initial = _snapshot_a()
    snap_b_initial = _snapshot_b()

    async def _run():
        client, csrf = await _login_asgi(clinic_a["admin_username"])
        try:
            exp = await client.get("/api/v1/settings/backup/archive")
            assert exp.status_code == 200, exp.text
            valid_archive = exp.content
            _, decoded = decode_archive(
                valid_archive,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                keys={SYNTH_BACKUP_KEY_ID: SYNTH_BACKUP_KEY},
            )
            assert len(decoded["data"]["price_list_items"]) == 1
            assert decoded["data"]["price_list_items"][0]["procedure_id"] == global_proc_id

            # Part A: Malformed archive payload with invalid FK rejected at preview.
            bad_fk_payload = {
                **decoded,
                "data": {
                    **decoded["data"],
                    "installment_payment_allocations": [
                        {**decoded["data"]["installment_payment_allocations"][0], "payment_id": 999999999}
                    ],
                },
            }
            bad_fk_archive = encode_archive(
                bad_fk_payload,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                schema_revision=head_rev,
                key_id=SYNTH_BACKUP_KEY_ID,
                key=SYNTH_BACKUP_KEY,
            )
            r_bad_fk = await client.post(
                "/api/v1/settings/backup/preview",
                content=bad_fk_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert r_bad_fk.status_code == 400, r_bad_fk.text
            detail_a = r_bad_fk.json()["detail"]
            assert "foreign key" not in detail_a.lower()
            assert "SELECT" not in detail_a

            token = set_current_tenant_id(tid_a)
            try:
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
                    with pytest.raises(ArchiveError) as exc_fk:
                        await create_restore_preview(
                            db,
                            tenant_id=tid_a,
                            actor_id=admin_a,
                            archive=bad_fk_archive,
                            installation_id=SYNTH_INSTALLATION_ID,
                            keys={SYNTH_BACKUP_KEY_ID: SYNTH_BACKUP_KEY},
                            supported_revisions=supported_archive_revisions(head_rev),
                            max_bytes=archive_max_bytes(),
                        )
                    assert exc_fk.value.category == "invalid_reference"
                    assert exc_fk.value.section == "installment_payment_allocations"
                    assert exc_fk.value.field == "payment_id"
                    assert exc_fk.value.referenced_section == "payments"
            finally:
                clear_tenant_context(tenant_token=token)

            assert _snapshot_a() == snap_a_initial
            assert _snapshot_b() == snap_b_initial

            # Part B: Malformed payload passing preview/confirm, failing mid-restore via PG IntegrityError (23514).
            bad_check_payload = {
                **decoded,
                "data": {
                    **decoded["data"],
                    "installment_payment_allocations": [
                        {**decoded["data"]["installment_payment_allocations"][0], "amount": "-10.00"}
                    ],
                },
            }
            bad_check_archive = encode_archive(
                bad_check_payload,
                tenant_id=tid_a,
                installation_id=SYNTH_INSTALLATION_ID,
                schema_revision=head_rev,
                key_id=SYNTH_BACKUP_KEY_ID,
                key=SYNTH_BACKUP_KEY,
            )
            prev_b = await client.post(
                "/api/v1/settings/backup/preview",
                content=bad_check_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev_b.status_code == 200, prev_b.text
            b_data = prev_b.json()["data"]
            conf_b = await client.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": b_data["operation_id"],
                    "confirmation": b_data["confirmation"],
                    "archive_digest": b_data["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert conf_b.status_code == 200, conf_b.text

            with pytest.raises(IntegrityError) as exc_chk:
                await _run_restore_via_coordinator(tid_a, b_data["operation_id"], head_rev)
            orig_chk = exc_chk.value.orig
            pgcode_chk = getattr(orig_chk, "pgcode", None) or getattr(orig_chk, "sqlstate", None)
            assert pgcode_chk == "23514" or "ck_ipa_amount_positive" in str(exc_chk.value)

            op_b_row = _system_exec(
                sys_url,
                "SELECT status, error_code, encrypted_payload, completed_at FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid_a, b_data["operation_id"]),
                fetch=True,
            )[0]
            assert op_b_row[0] == "failed"
            assert op_b_row[1] == "restore_failed"
            assert op_b_row[2] is None
            assert op_b_row[3] is not None

            status_b = await client.get(f"/api/v1/settings/backup/operations/{b_data['operation_id']}")
            assert status_b.status_code == 200, status_b.text
            assert status_b.json()["data"]["status"] == "failed"

            assert _snapshot_a() == snap_a_initial
            assert _snapshot_b() == snap_b_initial

            # Part C: Real PostgreSQL ForeignKeyViolation (23503) after first batch, plus durable failure on deleted global FK.
            prev_c1 = await client.post(
                "/api/v1/settings/backup/preview",
                content=valid_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            prev_c2 = await client.post(
                "/api/v1/settings/backup/preview",
                content=valid_archive,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev_c1.status_code == 200 and prev_c2.status_code == 200
            c1_data, c2_data = prev_c1.json()["data"], prev_c2.json()["data"]
            for d in (c1_data, c2_data):
                cr = await client.post(
                    "/api/v1/settings/backup/confirm",
                    json={
                        "operation_id": d["operation_id"],
                        "confirmation": d["confirmation"],
                        "archive_digest": d["archive_digest"],
                        "password": SYNTH_PASSWORD,
                    },
                    headers={"X-CSRF-Token": csrf},
                )
                assert cr.status_code == 200, cr.text

            # Remove Clinic A's live price_list_items row so we can delete the global procedure referenced by the archive.
            _system_exec(sys_url, "DELETE FROM price_list_items WHERE id = %s", (plist_item_a_id,))
            _system_exec(sys_url, "DELETE FROM procedures WHERE id = %s AND tenant_id IS NULL", (global_proc_id,))
            snap_a_pre_c = _snapshot_a()

            # Sub-check C1: Stale external_ids passes preflight, hits real PG ForeignKeyViolation (23503)
            # during price_list_items insert AFTER patients/payments/price_lists were deleted and re-inserted.
            token = set_current_tenant_id(tid_a)
            try:
                _, keys, installation_id = configured_keys()
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid_a)) as db:
                    async with db.bypass_rls() as restore_db:
                        with pytest.raises(IntegrityError) as exc_pg_fk:
                            await _execute_confirmed_restore(
                                restore_db,
                                tenant_id=tid_a,
                                operation_id=c1_data["operation_id"],
                                installation_id=installation_id,
                                keys=keys,
                                supported_revisions=supported_archive_revisions(head_rev),
                                max_bytes=archive_max_bytes(),
                                external_ids={"material_categories": set(), "procedures": {global_proc_id}},
                            )
                        await restore_db.rollback()
                orig_fk = exc_pg_fk.value.orig
                pgcode_fk = getattr(orig_fk, "pgcode", None) or getattr(orig_fk, "sqlstate", None)
                assert pgcode_fk == "23503", f"Expected PG ForeignKeyViolation 23503, got {pgcode_fk}: {exc_pg_fk.value}"
            finally:
                clear_tenant_context(tenant_token=token)

            assert _snapshot_a() == snap_a_pre_c
            assert _snapshot_b() == snap_b_initial

            # Sub-check C2: Unmodified run_confirmed_restore rejects missing global FK and persists durable failure.
            with pytest.raises(ArchiveError) as exc_c2:
                await _run_restore_via_coordinator(tid_a, c2_data["operation_id"], head_rev)
            assert exc_c2.value.category == "invalid_reference"
            assert exc_c2.value.section == "price_list_items"
            assert exc_c2.value.field == "procedure_id"

            op_c2_row = _system_exec(
                sys_url,
                "SELECT status, error_code, encrypted_payload FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid_a, c2_data["operation_id"]),
                fetch=True,
            )[0]
            assert op_c2_row == ("failed", "restore_failed", None)
            assert _snapshot_a() == snap_a_pre_c
            assert _snapshot_b() == snap_b_initial
            assert _snapshot_b()["payments"] == [(pay_b_id, Decimal("555.00"))]
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# T-061 / F-04 / Restore F
# ---------------------------------------------------------------------------
def test_t061_restore_blocks_stale_payment_retry_and_reconciles_missing_op(pg15_env):
    from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services.financial_intent_service import FinancialIntentService

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    head_rev = _get_head_revision(sys_url)

    clinic = _seed_clinic(sys_url, tag="t061", patient_file_numbers=(12,))
    tid, admin_id, pat_id = clinic["tenant_id"], clinic["admin_id"], clinic["patient_id"]

    async def _run():
        client, csrf = await _login_asgi(clinic["admin_username"])
        try:
            sess0 = await client.get("/api/v1/auth/session")
            assert sess0.status_code == 200, sess0.text
            assert sess0.json()["data"]["restore_epoch"] == 0

            # Pre-backup Payment 1 ($600.00).
            k_pre = f"t061-pre-{uuid.uuid4().hex[:10]}"
            r_pre = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(k_pre, csrf_token=csrf, restore_epoch=0),
                json={"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 600},
            )
            assert r_pre.status_code == 200, r_pre.text

            # Download encrypted archive containing Payment 1 ($600.00).
            exp = await client.get("/api/v1/settings/backup/archive")
            assert exp.status_code == 200, exp.text
            archive_bytes = exp.content

            # Post-backup Payment 2 ($400.00) with completed intent at epoch 0.
            k_post_completed = f"t061-postc-{uuid.uuid4().hex[:10]}"
            post_payload = {"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 400}
            r_post = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(k_post_completed, csrf_token=csrf, restore_epoch=0),
                json=post_payload,
            )
            assert r_post.status_code == 200, r_post.text
            post_pay_id = r_post.json()["data"]["id"]

            # Post-backup unresolved pending intent at epoch 0 (will be fenced by restore).
            k_post_pending = f"t061-postp-{uuid.uuid4().hex[:10]}"
            from backend import schemas

            pending_model = schemas.PaymentCreate(
                patient_id=pat_id,
                expected_clinic_file_number=12,
                amount=Decimal("150.00"),
            )
            token = set_current_tenant_id(tid)
            try:
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                    res = await FinancialIntentService.reserve_or_replay(
                        db,
                        tenant_id=tid,
                        actor_id=admin_id,
                        operation="payment.create",
                        target_id=str(pat_id),
                        idempotency_key=k_post_pending,
                        payload=pending_model.model_dump(mode="python"),
                        expected_restore_epoch=0,
                    )
                    assert res.replayed is False
                    await db.commit()
            finally:
                clear_tenant_context(tenant_token=token)

            # Preview -> Confirm -> Execute real restore of pre-backup archive.
            prev = await client.post(
                "/api/v1/settings/backup/preview",
                content=archive_bytes,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
            )
            assert prev.status_code == 200, prev.text
            pv = prev.json()["data"]
            conf = await client.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": pv["operation_id"],
                    "confirmation": pv["confirmation"],
                    "archive_digest": pv["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf},
            )
            assert conf.status_code == 200, conf.text
            await _run_restore_via_coordinator(tid, pv["operation_id"], head_rev)

            # Verify epoch bumped to 1 and post-backup payment is gone.
            sess1 = await client.get("/api/v1/auth/session")
            assert sess1.status_code == 200, sess1.text
            assert sess1.json()["data"]["restore_epoch"] == 1

            pay_rows = _restricted_read(
                app_url, tid, "SELECT id, amount FROM payments WHERE tenant_id = %s", (tid,)
            )
            assert len(pay_rows) == 1
            assert pay_rows[0][1] == Decimal("600.00")
            assert pay_rows[0][0] != post_pay_id

            pending_status = _system_exec(
                sys_url,
                "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, k_post_pending),
                fetch=True,
            )[0][0]
            assert pending_status == "fenced"

            # Block stale retries: epoch 0, refreshed epoch 1, omitted header, and fenced pending key.
            for label, hdrs, body in (
                ("completed epoch=0", _v2_headers(k_post_completed, csrf_token=csrf, restore_epoch=0), post_payload),
                ("completed epoch=1", _v2_headers(k_post_completed, csrf_token=csrf, restore_epoch=1), post_payload),
                ("completed omitted", _v2_headers(k_post_completed, csrf_token=csrf, restore_epoch=None), post_payload),
                ("fenced epoch=1", _v2_headers(k_post_pending, csrf_token=csrf, restore_epoch=1), {"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 150}),
            ):
                resp = await client.post("/api/v1/payments", headers=hdrs, json=body)
                assert resp.status_code == 409, f"[{label}] expected 409, got {resp.status_code}: {resp.text}"
                assert resp.json()["detail"]["code"] == "restore_epoch_mismatch", f"[{label}] {resp.json()}"

            # No phantom success or duplicate payment.
            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payments WHERE tenant_id = %s", (tid,)
            ) == [(1, Decimal("600.00"))]

            # Surface stale/fenced intents for reconciliation.
            token = set_current_tenant_id(tid)
            try:
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
                    stale_list = await FinancialIntentService.list_fenced_or_stale_intents(db, tid)
            finally:
                clear_tenant_context(tenant_token=token)
            by_key = {row["idempotency_key"]: row for row in stale_list}
            assert k_post_completed in by_key
            assert by_key[k_post_completed]["status"] == "completed"
            assert by_key[k_post_completed]["restore_epoch"] == 0
            assert by_key[k_post_completed]["current_epoch"] == 1
            assert by_key[k_post_completed]["result_ref"]["payment_id"] == post_pay_id
            assert k_post_pending in by_key
            assert by_key[k_post_pending]["status"] == "fenced"
            assert by_key[k_post_pending]["restore_epoch"] == 0
            assert by_key[k_post_pending]["current_epoch"] == 1

            # Confirm missing operation reconciliation at current epoch 1 (no phantom match to equal-amount payment).
            restored_pat_id = _restricted_read(
                app_url,
                tid,
                "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 12",
                (tid,),
            )[0][0]
            k_e1_missing = f"t061-e1m-{uuid.uuid4().hex[:10]}"
            k_e1_other = f"t061-e1o-{uuid.uuid4().hex[:10]}"
            p3_payload = {"patient_id": restored_pat_id, "expected_clinic_file_number": 12, "amount": 250}
            r_p3 = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(k_e1_missing, csrf_token=csrf, restore_epoch=1),
                json=p3_payload,
            )
            assert r_p3.status_code == 200, r_p3.text
            pay3_id = r_p3.json()["data"]["id"]

            r_p4 = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(k_e1_other, csrf_token=csrf, restore_epoch=1),
                json=p3_payload,
            )
            assert r_p4.status_code == 200, r_p4.text
            pay4_id = r_p4.json()["data"]["id"]

            _delete_payment_cascade(sys_url, tenant_id=tid, payment_id=pay3_id)

            r_miss = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(k_e1_missing, csrf_token=csrf, restore_epoch=1),
                json=p3_payload,
            )
            assert r_miss.status_code == 409, r_miss.text
            miss_body = r_miss.json()
            miss_detail = miss_body["detail"]
            assert miss_detail["code"] == "financial_intent_reconciliation_required"
            assert miss_detail["reconciliation_required"] is True
            assert miss_detail["reason"] == "original_record_unavailable"
            assert miss_detail["operation"] == "payment.create"
            assert miss_body.get("data") is None
            assert str(pay4_id) not in str(miss_detail.get("message", ""))

            # Fresh epoch 1 payment still works cleanly: 600 + 250 + 125 = 975.00.
            r_fresh = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(f"t061-e1f-{uuid.uuid4().hex[:10]}", csrf_token=csrf, restore_epoch=1),
                json={"patient_id": restored_pat_id, "expected_clinic_file_number": 12, "amount": 125},
            )
            assert r_fresh.status_code == 200, r_fresh.text
            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*), SUM(amount) FROM payments WHERE tenant_id = %s", (tid,)
            ) == [(3, Decimal("975.00"))]
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# T-063 / F-04 / Restore H (Two Real Separate Worker Processes + Real Outbox)
# ---------------------------------------------------------------------------
def _emit_pending_payment_event(tenant_id: int, payment_id: int) -> int:
    async def _emit():
        from backend.database import system_session_scope
        from backend.services.event_service import EventService

        async with system_session_scope() as db:
            ev = EventService.emit_event(
                db,
                event_type="payment.created",
                aggregate_type="payment",
                aggregate_id=str(payment_id),
                payload={"payment_id": payment_id},
                tenant_id=tenant_id,
            )
            await db.commit()
            return int(ev.id)

    return _run_async(_emit())


def test_t063_cross_process_dashboard_refresh_and_real_outbox_hold(pg15_env):
    sys_url = pg15_env["system_url"]
    clinic = _seed_clinic(sys_url, tag="t063d", patient_file_numbers=(12,))
    tid, pat_id = clinic["tenant_id"], clinic["patient_id"]

    port_a = _find_free_port()
    port_b = _find_free_port()
    worker_a = _start_uvicorn_worker(port_a)
    worker_b = _start_uvicorn_worker(port_b)
    try:
        with (
            httpx.Client(base_url=f"http://127.0.0.1:{port_a}", timeout=15.0) as client_a,
            httpx.Client(base_url=f"http://127.0.0.1:{port_b}", timeout=15.0) as client_b,
        ):
            la = client_a.post("/api/v1/auth/token", data={"username": clinic["admin_username"], "password": SYNTH_PASSWORD})
            lb = client_b.post("/api/v1/auth/token", data={"username": clinic["admin_username"], "password": SYNTH_PASSWORD})
            assert la.status_code == 200, la.text
            assert lb.status_code == 200, lb.text
            csrf_a = client_a.cookies.get("csrf_token") or ""

            # Worker A: Payment 1 ($600.00) -> download archive -> Payment 2 ($400.00).
            r1 = client_a.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 600},
            )
            assert r1.status_code == 200, r1.text

            exp = client_a.get("/api/v1/settings/backup/archive")
            assert exp.status_code == 200, exp.text
            archive_bytes = exp.content

            r2 = client_a.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 400},
            )
            assert r2.status_code == 200, r2.text
            pay2_id = r2.json()["data"]["id"]

            # Persist real pending outbox event in PG15 before restore.
            ev_id = _emit_pending_payment_event(tid, pay2_id)
            assert _system_exec(
                sys_url, "SELECT status FROM domain_events WHERE id = %s", (ev_id,), fetch=True
            )[0][0] == "pending"

            # Worker B (separate process) reads dashboard total = 1000.00 before restore.
            dash_before = client_b.get("/api/v1/stats/dashboard")
            assert dash_before.status_code == 200, dash_before.text
            assert Decimal(str(dash_before.json()["data"]["total_received"])) == Decimal("1000.00")

            # Worker A previews and confirms restore.
            pv_res = client_a.post(
                "/api/v1/settings/backup/preview",
                content=archive_bytes,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf_a},
            )
            assert pv_res.status_code == 200, pv_res.text
            pv = pv_res.json()["data"]
            cf_res = client_a.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": pv["operation_id"],
                    "confirmation": pv["confirmation"],
                    "archive_digest": pv["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf_a},
            )
            assert cf_res.status_code == 200, cf_res.text

            # Separate restore worker subprocess runs real on_tenant_restore_confirmed handler.
            _run_restore_event_subprocess(tid, pv["operation_id"])

            op_status = client_a.get(f"/api/v1/settings/backup/operations/{pv['operation_id']}")
            assert op_status.status_code == 200, op_status.text
            assert op_status.json()["data"]["status"] == "completed"

            # Verify pre-restore queued outbox event is held_for_review and NOT claimed by outbox poller.
            ev_row = _system_exec(
                sys_url,
                "SELECT status, error_message, processed_at FROM domain_events WHERE id = %s",
                (ev_id,),
                fetch=True,
            )[0]
            assert ev_row == ("held_for_review", "held_due_to_tenant_restore", None)

            poll_result = _run_outbox_poll_subprocess(tid, ev_id)
            assert poll_result["target_claimed"] is False

            ev_row_after = _system_exec(
                sys_url,
                "SELECT status, processed_at FROM domain_events WHERE id = %s",
                (ev_id,),
                fetch=True,
            )[0]
            assert ev_row_after == ("held_for_review", None)
            assert _system_exec(
                sys_url,
                "SELECT COUNT(*) FROM processed_events WHERE event_id = %s",
                (ev_id,),
                fetch=True,
            )[0][0] == 0

            # Worker B (separate untouched process) must see fresh dashboard total = 600.00 and epoch = 1.
            dash_after = client_b.get("/api/v1/stats/dashboard")
            assert dash_after.status_code == 200, dash_after.text
            assert Decimal(str(dash_after.json()["data"]["total_received"])) == Decimal("600.00")

            sess_b = client_b.get("/api/v1/auth/session")
            assert sess_b.status_code == 200, sess_b.text
            assert sess_b.json()["data"]["restore_epoch"] == 1
    finally:
        _stop_process(worker_a)
        _stop_process(worker_b)


def test_t063_cross_process_finance_stats_cache_refresh_after_restore(pg15_env):
    """Real cross-process /api/v1/stats/finance freshness check after restore.

    Without Redis, process-local cached totals used to survive a restore on
    another worker. The second process must see the restored balance immediately.
    """
    sys_url = pg15_env["system_url"]
    clinic = _seed_clinic(sys_url, tag="t063f", patient_file_numbers=(12,))
    tid, pat_id = clinic["tenant_id"], clinic["patient_id"]

    port_a = _find_free_port()
    port_b = _find_free_port()
    worker_a = _start_uvicorn_worker(port_a)
    worker_b = _start_uvicorn_worker(port_b)
    try:
        with (
            httpx.Client(base_url=f"http://127.0.0.1:{port_a}", timeout=15.0) as client_a,
            httpx.Client(base_url=f"http://127.0.0.1:{port_b}", timeout=15.0) as client_b,
        ):
            la = client_a.post("/api/v1/auth/token", data={"username": clinic["admin_username"], "password": SYNTH_PASSWORD})
            lb = client_b.post("/api/v1/auth/token", data={"username": clinic["admin_username"], "password": SYNTH_PASSWORD})
            assert la.status_code == 200, la.text
            assert lb.status_code == 200, lb.text
            csrf_a = client_a.cookies.get("csrf_token") or ""

            # Worker A: Payment 1 ($600.00) -> download archive -> Payment 2 ($400.00).
            r1 = client_a.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 600},
            )
            assert r1.status_code == 200, r1.text

            exp = client_a.get("/api/v1/settings/backup/archive")
            assert exp.status_code == 200, exp.text
            archive_bytes = exp.content

            r2 = client_a.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"patient_id": pat_id, "expected_clinic_file_number": 12, "amount": 400},
            )
            assert r2.status_code == 200, r2.text

            # Worker B reads the pre-restore finance total through the real HTTP endpoint.
            fin_before = client_b.get("/api/v1/stats/finance")
            assert fin_before.status_code == 200, fin_before.text
            assert Decimal(str(fin_before.json()["data"]["total_received"])) == Decimal("1000.00")

            # Worker A previews and confirms restore; separate subprocess executes real restore.
            pv_res = client_a.post(
                "/api/v1/settings/backup/preview",
                content=archive_bytes,
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf_a},
            )
            assert pv_res.status_code == 200, pv_res.text
            pv = pv_res.json()["data"]
            cf_res = client_a.post(
                "/api/v1/settings/backup/confirm",
                json={
                    "operation_id": pv["operation_id"],
                    "confirmation": pv["confirmation"],
                    "archive_digest": pv["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
                headers={"X-CSRF-Token": csrf_a},
            )
            assert cf_res.status_code == 200, cf_res.text

            _run_restore_event_subprocess(tid, pv["operation_id"])

            op_status = client_a.get(f"/api/v1/settings/backup/operations/{pv['operation_id']}")
            assert op_status.status_code == 200, op_status.text
            assert op_status.json()["data"]["status"] == "completed"

            # Worker B (separate untouched process) MUST see fresh finance total = 600.00 after restore.
            fin_after = client_b.get("/api/v1/stats/finance")
            assert fin_after.status_code == 200, fin_after.text
            assert Decimal(str(fin_after.json()["data"]["total_received"])) == Decimal("600.00")
    finally:
        _stop_process(worker_a)
        _stop_process(worker_b)
