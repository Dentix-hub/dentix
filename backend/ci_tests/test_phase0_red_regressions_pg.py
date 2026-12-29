"""Phase 0.1 red-first regression suite on PostgreSQL 15 + REAL FastAPI + REAL auth + restricted roles.

Design guarantees (Phase 0.1):
- ZERO ``app.dependency_overrides``: every HTTP test traverses real FastAPI routing,
  middleware, RLS context binding, CSRF checks, and real cookie/Bearer auth from
  ``POST /api/v1/auth/token``.
- Strictly verifies PostgreSQL 15 (``150000 <= server_version_num < 160000``),
  ``DATABASE_URL`` is a restricted ``NOBYPASSRLS`` application role, and
  ``SYSTEM_DATABASE_URL`` is a ``BYPASSRLS`` system role. Fails closed otherwise.
- Zero hardcoded ID/sequence collisions: all fixture rows use DB-generated IDs
  (``RETURNING id``) and fresh tenants per test, safe in default, reverse, or
  single-test execution order.
- Independent restricted-role reads (``_restricted_read``) inspect committed DB
  state directly after mutations or fault injections.
- Exact ``Decimal`` assertions for all monetary expectations (no float drift).
- ZERO ``xfail``, unconditional skips, mocked business success, or swallowed errors.
  Red assertions are intentional Phase 0.1 evidence of confirmed product defects
  awaiting Phases 1–4 remediation.
"""

from __future__ import annotations

import asyncio
import csv
import io
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Enforce v2 financial contract for every HTTP assertion.
os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase0-red-regressions-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-P01!Synth_User#2026"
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
    key: str | None = None,
    *,
    csrf_token: str | None = None,
    restore_epoch: int | None = None,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": key or f"p01-idem-{uuid.uuid4().hex[:16]}",
    }
    if restore_epoch is not None:
        headers["X-Tenant-Restore-Epoch"] = str(restore_epoch)
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
    return headers


def _verify_disposable_target(sync_app: str, sync_sys: str, app_url_raw: str, sys_url_raw: str) -> None:
    """Fail closed unless connected to an explicitly verified disposable local/CI PG15 target."""
    import re
    from urllib.parse import parse_qs, urlparse

    from backend.core.disposable_target_guard import (
        DISPOSABLE_SOCKET_PREFIX,
        SENTINEL_SCHEMA,
        SHARED_SENTINEL_TABLE,
        verify_disposable_postgres_target,
    )
    from backend.core.target_guard import FORBIDDEN_HOST_PATTERNS, UnsafeTargetError

    for raw in (sync_app, sync_sys):
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        socket_host = (parse_qs(parsed.query).get("host") or [""])[0]
        for pattern in FORBIDDEN_HOST_PATTERNS:
            if host and re.search(pattern, host):
                raise RuntimeError(f"Refusing forbidden database host '{host}'.")
            if socket_host and re.search(pattern, socket_host.lower()):
                raise RuntimeError("Refusing forbidden database socket host.")
        if host and host not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError(f"Refusing non-loopback database host '{host}'.")
        if not host and (not socket_host.startswith(DISPOSABLE_SOCKET_PREFIX) or ".." in socket_host):
            raise RuntimeError(f"Refusing non-disposable socket host '{socket_host}'.")

    with psycopg2.connect(sync_sys) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT current_database(),
                       (SELECT oid FROM pg_database WHERE datname = current_database()),
                       current_setting('cluster_name', true),
                       inet_server_port(),
                       pg_postmaster_start_time()
                """
            )
            sys_identity = tuple(cur.fetchone())
            db_name = str(sys_identity[0] or "")
            cur.execute(
                """
                SELECT
                    (to_regclass(%s) IS NOT NULL)
                    OR (to_regclass(%s) IS NOT NULL)
                """,
                (
                    f"{SENTINEL_SCHEMA}.{SHARED_SENTINEL_TABLE}",
                    f"public.{SHARED_SENTINEL_TABLE}",
                ),
            )
            has_shared = bool(cur.fetchone()[0])
            cur.execute(
                """
                SELECT COALESCE(shobj_description(oid, 'pg_database'), '')
                FROM pg_database
                WHERE datname = current_database()
                """
            )
            db_comment = str(cur.fetchone()[0] or "")
    if has_shared or "shared_target" in db_comment.lower():
        raise RuntimeError("Shared-target sentinel detected; refusing destructive Phase 0.1 fixtures.")

    # Verify DATABASE_URL (app role) and SYSTEM_DATABASE_URL (system role) target the exact same DB instance.
    with psycopg2.connect(sync_app) as app_conn:
        with app_conn.cursor() as cur:
            cur.execute(
                """
                SELECT current_database(),
                       (SELECT oid FROM pg_database WHERE datname = current_database()),
                       current_setting('cluster_name', true),
                       inet_server_port(),
                       pg_postmaster_start_time()
                """
            )
            app_identity = tuple(cur.fetchone())
    if app_identity != sys_identity:
        raise RuntimeError(
            f"DATABASE_URL and SYSTEM_DATABASE_URL do not target the same database instance: "
            f"app={app_identity!r} sys={sys_identity!r}"
        )

    # Prefer strict disposable sentinel verification; allow GitHub CI ephemeral PG service only with CI=true + ENVIRONMENT=test.
    try:
        verify_disposable_postgres_target(sync_sys)
    except UnsafeTargetError as sentinel_exc:
        parsed_sys = urlparse(sync_sys)
        is_ephemeral_ci = (
            os.getenv("CI", "").lower() == "true"
            and os.getenv("ENVIRONMENT", "").lower() == "test"
            and (parsed_sys.hostname or "").lower() in {"127.0.0.1", "localhost"}
            and db_name in {"dentix_test", "dentix_e2e", "dentix_rls_concurrency"}
        )
        if not is_ephemeral_ci:
            raise RuntimeError(
                f"Refusing unverified non-disposable database '{db_name}': {sentinel_exc}"
            ) from sentinel_exc


def _verify_pg15_and_roles() -> dict[str, str]:
    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL 15 URL for Phase 0.1 regression tests.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be a PostgreSQL 15 URL for Phase 0.1 seeding.")

    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)
    _verify_disposable_target(sync_app, sync_sys, app_url, sys_url)

    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version")
            ver_str = str(cur.fetchone()[0])
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
            app_role, app_bypass, app_super = cur.fetchone()
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"Phase 0.1 requires PostgreSQL 15; connected to {ver_str} (num={ver_num}).")
    if app_bypass or app_super:
        raise RuntimeError(
            f"DATABASE_URL must use a restricted NOBYPASSRLS non-superuser role; "
            f"got {app_role} (rolbypassrls={app_bypass}, rolsuper={app_super})."
        )

    with psycopg2.connect(sync_sys) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            sys_role, sys_bypass = cur.fetchone()
    if not sys_bypass:
        raise RuntimeError(f"SYSTEM_DATABASE_URL role {sys_role} must have BYPASSRLS.")

    return {
        "app_url": sync_app,
        "system_url": sync_sys,
        "server_version": ver_str,
        "app_role": str(app_role),
        "system_role": str(sys_role),
    }


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed PostgreSQL 15 + restricted-role environment handle."""
    return _verify_pg15_and_roles()


def _restricted_read(app_url: str, tenant_id: int, sql: str, params: tuple = ()) -> list[tuple]:
    """Independent committed read using the restricted NOBYPASSRLS app role + RLS tenant scope."""
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _system_exec(system_url: str, sql: str, params: tuple = (), *, fetch: bool = False) -> list[tuple]:
    """Test-fixture seeding/cleanup helper on SYSTEM_DATABASE_URL (BYPASSRLS)."""
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _seed_clinic(
    system_url: str,
    *,
    tag: str,
    tz: str = "UTC",
    restore_epoch: int = 0,
    installments_enabled: bool = False,
    with_reception: bool = False,
) -> dict[str, Any]:
    """Create a fresh isolated clinic with DB-generated IDs (zero collisions in any order)."""
    suffix = f"{tag}_{uuid.uuid4().hex[:10]}"
    pw_hash = _get_password_hash()

    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                ) VALUES (%s, 'active', 'business', TRUE, NOW() - INTERVAL '90 days', 0, 'off', %s, 0, FALSE, 'disconnected', 0, %s)
                RETURNING id
                """,
                (f"P01 Clinic {suffix}", tz, restore_epoch),
            )
            tenant_id = int(cur.fetchone()[0])

            admin_user = f"adm_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'P01 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tenant_id, admin_user, f"{admin_user}@test.invalid", pw_hash),
            )
            admin_id = int(cur.fetchone()[0])

            doc_user = f"doc_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'P01 Doctor', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0)
                RETURNING id
                """,
                (tenant_id, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            reception_id = None
            reception_user = None
            if with_reception:
                reception_user = f"rec_{suffix}"
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'P01 Reception', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 4000, 0)
                    RETURNING id
                    """,
                    (tenant_id, reception_user, f"{reception_user}@test.invalid", pw_hash),
                )
                reception_id = int(cur.fetchone()[0])

            if installments_enabled:
                cur.execute(
                    """
                    INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
                    VALUES ('installments', 'Installments', TRUE, 100)
                    ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
                    """
                )
                cur.execute(
                    "DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = 'installments'",
                    (tenant_id,),
                )
                cur.execute(
                    "INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, 'installments', TRUE)",
                    (tenant_id,),
                )
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doctor_id,
        "doctor_username": doc_user,
        "reception_id": reception_id,
        "reception_username": reception_user,
    }


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    phone: str = "01000000001",
    clinic_file_number: int | None = None,
    assigned_doctor_id: int | None = None,
    medical_history: str = "",
    is_deleted: bool = False,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_treatment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    procedure: str = "Crown",
    cost: Decimal = Decimal("1000.00"),
    discount: Decimal = Decimal("0.00"),
    dt: datetime | None = None,
) -> int:
    when = dt or datetime.now(timezone.utc).replace(tzinfo=None)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
        VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, procedure, cost, discount, when),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_payment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    amount: Decimal,
    receipt_number: int,
    is_voided: bool = False,
    void_reason: str | None = None,
    dt: datetime | None = None,
) -> int:
    when = dt or datetime.now(timezone.utc).replace(tzinfo=None)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided, void_reason)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, amount, when, receipt_number, is_voided, void_reason),
        fetch=True,
    )
    return int(rows[0][0])


async def _login_client(username: str) -> tuple[httpx.AsyncClient, str]:
    """Authenticate through the REAL FastAPI app using POST /api/v1/auth/token."""
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD},
    )
    assert res.status_code == 200, f"Real auth login failed for {username}: {res.status_code} {res.text}"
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


def _decrypt_medical_history(raw_val: Any) -> str:
    from backend.core.security import EncryptedString

    if raw_val is None:
        return ""
    return EncryptedString().process_result_value(raw_val, None) or ""


# ---------------------------------------------------------------------------
# R-001: Patient file-number collision (B.clinic_file_number == A.id)
# ---------------------------------------------------------------------------
def test_r001_accounts_report_file_number_collision(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r001a")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision Patient A", phone="01000000198", clinic_file_number=198)
    pat_b = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision Patient B", phone="01000000200", clinic_file_number=pat_a)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_a, doctor_id=doc_id, procedure="Crown A", cost=Decimal("500.00"))
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_b, doctor_id=doc_id, procedure="Crown B", cost=Decimal("500.00"))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            rep = await client.get("/api/v1/accounting/patients-report", params={"file_number": pat_a})
            assert rep.status_code == 200, rep.text
            ids = [p["patient_id"] for p in rep.json()["data"]["patients"]]
            assert ids == [pat_b], (
                f"R-001 DEFECT: /accounting/patients-report?file_number={pat_a} returned {ids} instead of [{pat_b}]"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def _parse_export_csv_rows(csv_text: str) -> list[dict[str, str]]:
    """Parse build_csv_document() CSV output into header-keyed row dicts (skipping metadata block)."""
    raw_rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
    header_idx: int | None = None
    for idx, row in enumerate(raw_rows):
        if not row or all(not cell.strip() for cell in row):
            if idx + 1 < len(raw_rows):
                header_idx = idx + 1
                break
    if header_idx is None:
        header_idx = 0
    headers = [cell.strip() for cell in raw_rows[header_idx]]
    parsed: list[dict[str, str]] = []
    for row in raw_rows[header_idx + 1 :]:
        if not row or all(not cell.strip() for cell in row):
            continue
        parsed.append({headers[i]: (row[i].strip() if i < len(row) else "") for i in range(len(headers))})
    return parsed


def test_r001_payment_50_and_csv_on_file_number_collision(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r001b")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision Pay A", phone="01000000191", clinic_file_number=191)
    pat_b = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision Pay B", phone="01000000192", clinic_file_number=pat_a)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_a, doctor_id=doc_id, cost=Decimal("500.00"))
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_b, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_b, "expected_clinic_file_number": pat_a, "amount": 50},
            )
            assert pay.status_code in (200, 201), pay.text

            inv_a = await client.get(f"/api/v1/patients/{pat_a}/invoice")
            inv_b = await client.get(f"/api/v1/patients/{pat_b}/invoice")
            assert inv_a.status_code == 200 and inv_b.status_code == 200
            assert Decimal(str(inv_a.json()["data"]["totals"]["remaining_total"])) == Decimal("500.00")
            assert Decimal(str(inv_b.json()["data"]["totals"]["remaining_total"])) == Decimal("450.00")

            csv_res = await client.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"file_number": pat_a})
            assert csv_res.status_code == 200, csv_res.text
            csv_rows = _parse_export_csv_rows(csv_res.text)
            rows_b = [r for r in csv_rows if r.get("Patient") == "Collision Pay B"]
            rows_a = [r for r in csv_rows if r.get("Patient") == "Collision Pay A"]
            assert len(rows_b) == 1, f"Expected exactly 1 row for Collision Pay B in CSV: {csv_rows}"
            assert not rows_a, f"Patient A leaked into file_number={pat_a} CSV: {rows_a}"
            assert Decimal(rows_b[0]["Current outstanding"]) == Decimal("450.00"), (
                f"Expected exact Current outstanding 450.00 for B, got {rows_b[0]!r}"
            )
            assert Decimal(rows_b[0]["Period balance"]) == Decimal("450.00"), (
                f"Expected exact Period balance 450.00 for B, got {rows_b[0]!r}"
            )
            assert Decimal(rows_b[0]["Paid in period"]) == Decimal("50.00"), (
                f"Expected exact Paid in period 50.00 for B, got {rows_b[0]!r}"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r001_ai_duplicate_candidate_emits_clinic_file_number(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r001c")
    tid = clinic["tenant_id"]
    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Dup A", phone="01000000181", clinic_file_number=181)
    pat_b = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Dup Target B", phone="01000000182", clinic_file_number=pat_a)

    async def _run():
        from backend import models
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.assistant_actions_service import find_authorized_patient_duplicate_candidates

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            admin = await db.get(models.User, clinic["admin_id"])
            cands, _ = await find_authorized_patient_duplicate_candidates(
                db,
                current_user=admin,
                tenant_id=tid,
                patient_name="Dup Target B",
                phone="01000000182",
            )
            assert len(cands) == 1
            assert cands[0]["file_number"] == pat_a, (
                f"R-001 DEFECT: AI duplicate candidate emitted file_number={cands[0]['file_number']} (expected clinic_file_number={pat_a}, NOT id={pat_b})"
            )

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-002: Arabic/Persian digits, single-digit file, off-page, similar names, unassigned
# ---------------------------------------------------------------------------
def test_r002_finance_search_digits_single_offpage_similar_unassigned(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r002a")
    tid = clinic["tenant_id"]
    # Seed 110 patients so the earliest IDs (file=5 and file=NULL) strictly fall OUTSIDE
    # the first fetched page of GET /api/v1/patients (ORDER BY id DESC LIMIT 100).
    id_file5 = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Ahmed Hassan File5",
        phone="01011110005",
        clinic_file_number=5,
    )
    id_unassigned = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Ahmed Hassan Unassigned",
        phone="01011110030",
        clinic_file_number=None,
    )
    for idx in range(1, 108):
        file_num = 1000 + idx
        _seed_patient(
            pg15_env["system_url"],
            tenant_id=tid,
            name=f"Ahmed Hassan {idx}",
            phone=f"0101111{idx:04d}",
            clinic_file_number=file_num,
        )
    target_200 = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Ahmed Hassan File200",
        phone="01099990200",
        clinic_file_number=200,
    )

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            # Verify true off-page placement: default first page (limit=100, ORDER BY id DESC) MUST exclude both.
            page1 = await client.get("/api/v1/patients", params={"limit": 100})
            assert page1.status_code == 200, page1.text
            page1_data = page1.json()["data"]
            assert len(page1_data) == 100, f"Expected full 100-row first page, got {len(page1_data)}"
            page1_ids = {int(p["id"]) for p in page1_data}
            assert id_file5 not in page1_ids, f"id_file5={id_file5} must be strictly off-page (outside first 100)"
            assert id_unassigned not in page1_ids, f"id_unassigned={id_unassigned} must be strictly off-page (outside first 100)"

            for query_val, expected_file in (("5", 5), ("200", 200), ("٢٠٠", 200), ("۲۰۰", 200)):
                res = await client.get("/api/v1/patients/search", params={"q": query_val, "mode": "finance"})
                assert res.status_code == 200, res.text
                items = res.json()["data"]
                assert any(p.get("clinic_file_number") == expected_file for p in items), (
                    f"Finance search failed for q={query_val!r}: got {items}"
                )
            # Off-page similar name lookup must reach File5 and File200.
            sim5 = await client.get("/api/v1/patients/search", params={"q": "Ahmed Hassan File5", "mode": "finance"})
            assert sim5.status_code == 200
            assert any(int(p.get("id")) == id_file5 for p in sim5.json()["data"])
            sim = await client.get("/api/v1/patients/search", params={"q": "Ahmed Hassan File200", "mode": "finance"})
            assert sim.status_code == 200
            assert any(int(p.get("id")) == target_200 for p in sim.json()["data"])
            # Off-page unassigned file_number=NULL patient searchable by name.
            unass = await client.get("/api/v1/patients/search", params={"q": "Ahmed Hassan Unassigned", "mode": "finance"})
            assert unass.status_code == 200
            matches = [p for p in unass.json()["data"] if int(p.get("id")) == id_unassigned]
            assert len(matches) == 1 and matches[0].get("clinic_file_number") is None
        finally:
            await client.aclose()

    _run_async(_run())

    # Confirm clinic_file_number remained NULL in PostgreSQL via restricted read.
    db_file_num = _restricted_read(
        pg15_env["app_url"], tid, "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s", (tid, id_unassigned)
    )
    assert db_file_num == [(None,)], f"Unassigned patient file number unexpectedly changed: {db_file_num}"


@pytest.mark.parametrize("digit_query", ["٢٠٠", "۲۰۰"])
def test_r002_accounts_report_arabic_and_persian_digits(pg15_env, digit_query):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r002b")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    target_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Digit Target 200", phone="01099000200", clinic_file_number=200)
    distractor_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Digit Distractor 201", phone="01099000201", clinic_file_number=201)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=target_id, doctor_id=doc_id, cost=Decimal("400.00"))
    # Keep non-zero balance on distractor so dropped filter exposes it immediately.
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=distractor_id, doctor_id=doc_id, cost=Decimal("300.00"))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            rep = await client.get("/api/v1/accounting/patients-report", params={"file_number": digit_query})
            assert rep.status_code == 200, (
                f"R-002 DEFECT: /accounting/patients-report rejected file_number={digit_query!r} with {rep.status_code}: {rep.text}"
            )
            rep_ids = [p["patient_id"] for p in rep.json()["data"]["patients"]]
            assert rep_ids == [target_id], (
                f"R-002 DEFECT: expected [{target_id}] for file_number={digit_query!r}, got {rep_ids}"
            )
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-003: Contract guard (missing contract MUST 426) + 7 individual caller shapes
# ---------------------------------------------------------------------------
def test_r003_missing_v2_contract_still_rejects_with_426(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r003guard")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Guard Patient", clinic_file_number=101)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            cases = [
                ("missing_version", {"X-CSRF-Token": csrf, "Idempotency-Key": "guard-key-0001"}, {"patient_id": pat_id, "expected_clinic_file_number": 101, "amount": 50}),
                ("obsolete_v1", {"X-CSRF-Token": csrf, "X-Client-Contract-Version": "1", "Idempotency-Key": "guard-key-0002"}, {"patient_id": pat_id, "expected_clinic_file_number": 101, "amount": 50}),
                ("missing_idem_key", {"X-CSRF-Token": csrf, "X-Client-Contract-Version": "2"}, {"patient_id": pat_id, "expected_clinic_file_number": 101, "amount": 50}),
                ("missing_expected_id", {"X-CSRF-Token": csrf, "X-Client-Contract-Version": "2", "Idempotency-Key": "guard-key-0004"}, {"patient_id": pat_id, "amount": 50}),
            ]
            for label, headers, body in cases:
                res = await client.post("/api/v1/payments", headers=headers, json=body)
                assert res.status_code == 426, f"Guard {label} expected 426, got {res.status_code}: {res.text}"
        finally:
            await client.aclose()

    _run_async(_run())
    rows = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,))
    assert rows[0][0] == 0, "426-rejected requests must leave zero persisted payments"


_R003_CALLERS = [
    "patient_details_payment",
    "salary_create",
    "salary_reverse",
    "lab_payment",
    "adj_discount",
    "adj_refund",
    "adj_transfer_dest_only",
]


def _seed_r003_clinic_fixture(pg15_env, *, tag: str) -> dict[str, Any]:
    """Seed eligible clinic fixtures for all 7 R-003 caller positive/negative controls.

    ``p1`` has treatment=200 and payment=500 so it holds genuine excess transferable
    credit (300 > 50), net_invoiced >= 50 (for discount), and net_paid >= 50 (for refund).
    """
    clinic = _seed_clinic(pg15_env["system_url"], tag=tag, with_reception=True)
    tid, doc_id, rec_id = clinic["tenant_id"], clinic["doctor_id"], clinic["reception_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Caller P1", clinic_file_number=101)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Caller P2", clinic_file_number=102)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("200.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=1)
    lab_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab R003', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )
    salary_id = int(
        _system_exec(
            pg15_env["system_url"],
            """
            INSERT INTO salary_payments (tenant_id, user_id, month, amount, allowances, bonuses, deductions, overtime, net_amount, payment_date, is_partial, days_worked, is_reversed)
            VALUES (%s, %s, '2026-11', 500, 0, 0, 0, 0, 500, NOW(), FALSE, 30, FALSE)
            RETURNING id
            """,
            (tid, rec_id),
            fetch=True,
        )[0][0]
    )
    return {
        **clinic,
        "p1": p1,
        "p2": p2,
        "lab_id": lab_id,
        "salary_id": salary_id,
    }


def _r003_snapshot(app_url: str, tid: int, salary_id: int) -> dict[str, Any]:
    return {
        "payments": _restricted_read(app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,))[0][0],
        "salaries": _restricted_read(app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,))[0][0],
        "salary_reversed": _restricted_read(app_url, tid, "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s", (tid, salary_id))[0][0],
        "lab_payments": _restricted_read(app_url, tid, "SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s", (tid,))[0][0],
        "adjustments": _restricted_read(app_url, tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0],
        "financial_intents": _restricted_read(app_url, tid, "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s", (tid,))[0][0],
    }


@pytest.mark.parametrize("caller", _R003_CALLERS)
def test_r003_valid_v2_caller_requests_succeed_and_persist(pg15_env, caller):
    """Positive control: valid v2 requests with distinct Idempotency-Key and full identity succeed (200/201) and persist."""
    fx = _seed_r003_clinic_fixture(pg15_env, tag=f"r003v_{caller[:5]}")
    tid, p1, p2, rec_id, lab_id, salary_id = fx["tenant_id"], fx["p1"], fx["p2"], fx["reception_id"], fx["lab_id"], fx["salary_id"]
    idem_key = f"r003-ok-{caller[:8]}-{uuid.uuid4().hex[:10]}"

    async def _run():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            headers = _v2_headers(idem_key, csrf_token=csrf)
            if caller == "patient_details_payment":
                res = await client.post("/api/v1/payments", headers=headers, json={"patient_id": p1, "expected_clinic_file_number": 101, "amount": 50})
            elif caller == "salary_create":
                res = await client.post("/api/v1/accounting/salaries", headers=headers, params={"user_id": rec_id, "month": "2026-12", "amount": 100})
            elif caller == "salary_reverse":
                res = await client.post(f"/api/v1/accounting/salaries/{salary_id}/reverse", headers=headers, json={"reason": "correction"})
            elif caller == "lab_payment":
                res = await client.post(f"/api/v1/laboratories/{lab_id}/payments", headers=headers, json={"amount": 100})
            elif caller == "adj_discount":
                res = await client.post("/api/v1/patient-adjustments/discount", headers=headers, json={"patient_id": p1, "expected_clinic_file_number": 101, "amount": 50})
            elif caller == "adj_refund":
                res = await client.post("/api/v1/patient-adjustments/refund", headers=headers, json={"patient_id": p1, "expected_clinic_file_number": 101, "amount": 50})
            elif caller == "adj_transfer_dest_only":
                res = await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=headers,
                    json={
                        "source_patient_id": p1,
                        "source_expected_clinic_file_number": 101,
                        "destination_patient_id": p2,
                        "destination_expected_clinic_file_number": 102,
                        "amount": 50,
                    },
                )
            else:
                raise AssertionError(caller)
            assert res.status_code in (200, 201), (
                f"R-003 valid v2 positive control FAILED ({caller}): HTTP {res.status_code}: {res.text}"
            )
        finally:
            await client.aclose()

    _run_async(_run())

    # Verify persisted business effect AND completed financial_intent under restricted role.
    if caller == "patient_details_payment":
        cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s AND amount = 50", (tid,))[0][0]
        assert cnt == 1
    elif caller == "salary_create":
        cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s AND month = '2026-12'", (tid,))[0][0]
        assert cnt == 1
    elif caller == "salary_reverse":
        rev = _restricted_read(pg15_env["app_url"], tid, "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s", (tid, salary_id))[0][0]
        assert rev is True
    elif caller == "lab_payment":
        cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s AND amount = 100", (tid,))[0][0]
        assert cnt == 1
    elif caller in ("adj_discount", "adj_refund"):
        cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0]
        assert cnt == 1
    elif caller == "adj_transfer_dest_only":
        cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0]
        assert cnt == 2

    intent_rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
        (tid, idem_key),
    )
    assert intent_rows == [("completed",)], f"Expected completed financial_intent for {caller}, got {intent_rows}"


@pytest.mark.parametrize("caller", _R003_CALLERS)
def test_r003_malformed_ui_caller_shapes_rejected_426_zero_mutation(pg15_env, caller):
    """Negative control: exact original malformed UI payloads MUST reject with HTTP 426, exact reason, and zero mutations."""
    fx = _seed_r003_clinic_fixture(pg15_env, tag=f"r003m_{caller[:5]}")
    tid, p1, p2, rec_id, lab_id, salary_id = fx["tenant_id"], fx["p1"], fx["p2"], fx["reception_id"], fx["lab_id"], fx["salary_id"]
    before = _r003_snapshot(pg15_env["app_url"], tid, salary_id)

    expected_reasons = {
        "patient_details_payment": "missing_expected_patient_identity",
        "salary_create": "missing_or_invalid_idempotency_key",
        "salary_reverse": "missing_or_invalid_idempotency_key",
        "lab_payment": "missing_or_invalid_idempotency_key",
        "adj_discount": "missing_expected_patient_identity",
        "adj_refund": "missing_expected_patient_identity",
        "adj_transfer_dest_only": "missing_expected_patient_identity",
    }

    async def _run():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            ver_only = {"X-Client-Contract-Version": "2", "X-CSRF-Token": csrf}
            ver_and_key = _v2_headers(csrf_token=csrf)
            if caller == "patient_details_payment":
                res = await client.post("/api/v1/payments", headers=ver_and_key, json={"patient_id": p1, "amount": 50})
            elif caller == "salary_create":
                res = await client.post("/api/v1/accounting/salaries", headers=ver_only, params={"user_id": rec_id, "month": "2026-12", "amount": 100})
            elif caller == "salary_reverse":
                res = await client.post(f"/api/v1/accounting/salaries/{salary_id}/reverse", headers=ver_only, json={"reason": "correction"})
            elif caller == "lab_payment":
                res = await client.post(f"/api/v1/laboratories/{lab_id}/payments", headers=ver_only, json={"amount": 100})
            elif caller == "adj_discount":
                res = await client.post("/api/v1/patient-adjustments/discount", headers=ver_and_key, json={"patient_id": p1, "amount": 50})
            elif caller == "adj_refund":
                res = await client.post("/api/v1/patient-adjustments/refund", headers=ver_and_key, json={"patient_id": p1, "amount": 50})
            elif caller == "adj_transfer_dest_only":
                res = await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=ver_and_key,
                    json={
                        "source_patient_id": p1,
                        "destination_patient_id": p2,
                        "destination_expected_clinic_file_number": 102,
                        "amount": 50,
                    },
                )
            else:
                raise AssertionError(caller)
            assert res.status_code == 426, f"Expected 426 for malformed {caller}, got {res.status_code}: {res.text}"
            detail = res.json().get("detail") or {}
            assert detail.get("code") == "client_upgrade_required", f"Unexpected detail code for {caller}: {detail}"
            assert detail.get("reason") == expected_reasons[caller], (
                f"Expected reason={expected_reasons[caller]!r} for {caller}, got {detail!r}"
            )
        finally:
            await client.aclose()

    _run_async(_run())

    after = _r003_snapshot(pg15_env["app_url"], tid, salary_id)
    assert after == before, f"Malformed 426 request mutated DB for {caller}: before={before} after={after}"


# ---------------------------------------------------------------------------
# R-004: Wrong expected_clinic_file_number rejected separately + zero mutation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("endpoint,amount", [("discount", 100), ("refund", 50)])
def test_r004_wrong_expected_identity_rejected_with_zero_mutation(pg15_env, endpoint, amount):
    clinic = _seed_clinic(pg15_env["system_url"], tag=f"r004_{endpoint[:4]}")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Identity Guard", clinic_file_number=198)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=1)

    status_holder = {}

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            res = await client.post(
                f"/api/v1/patient-adjustments/{endpoint}",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 99999, "amount": amount},
            )
            status_holder["code"] = res.status_code
            status_holder["body"] = res.text[:300]
        finally:
            await client.aclose()

    _run_async(_run())

    adj_rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT adjustment_type, amount FROM patient_account_adjustments WHERE tenant_id = %s",
        (tid,),
    )
    problems = []
    if status_holder["code"] != 409:
        problems.append(f"HTTP {status_holder['code']} != 409 ({status_holder['body']})")
    if adj_rows:
        problems.append(f"mutated DB rows={adj_rows} (expected empty)")
    assert not problems, f"R-004 DEFECT ({endpoint}): {'; '.join(problems)}"


# ---------------------------------------------------------------------------
# R-005: Payment void preserves receipt, restores installment, updates invoice/reports
# ---------------------------------------------------------------------------
def test_r005_payment_void_preserves_receipt_restores_installment_and_updates_reports(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r005", installments_enabled=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Void Invoice Patient", clinic_file_number=501)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, procedure="Ortho Plan", cost=Decimal("12000.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            plan_res = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": pat_id,
                    "title": "Plan 12k",
                    "total_amount": "12000.00",
                    "down_payment": "3000.00",
                    "num_installments": 9,
                    "first_due_date": (date.today() + timedelta(days=30)).isoformat(),
                },
            )
            assert plan_res.status_code == 200, plan_res.text
            plan = plan_res.json()["data"]
            down_item = next(i for i in plan["items"] if i["is_down_payment"])
            regular = [i for i in plan["items"] if not i["is_down_payment"]]

            assert (await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(csrf_token=csrf),
                json={"amount": "3000.00", "allocations": [{"installment_item_id": down_item["id"], "amount": "3000.00"}]},
            )).status_code == 200
            assert (await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(csrf_token=csrf),
                json={"amount": "1000.00", "allocations": [{"installment_item_id": regular[0]["id"], "amount": "1000.00"}]},
            )).status_code == 200
            c_i2 = await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(csrf_token=csrf),
                json={"amount": "1000.00", "allocations": [{"installment_item_id": regular[1]["id"], "amount": "1000.00"}]},
            )
            assert c_i2.status_code == 200
            pay_id = c_i2.json()["data"]["payment_id"]

            before_rcpt = _restricted_read(pg15_env["app_url"], tid, "SELECT receipt_number FROM payments WHERE id = %s", (pay_id,))[0][0]
            void_res = await client.post(
                f"/api/v1/payments/{pay_id}/void",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "Entered twice"},
            )
            assert void_res.status_code == 200, void_res.text
            assert void_res.json()["data"]["is_voided"] is True

            # Receipt preserved, row intact, installment restored.
            after_row = _restricted_read(pg15_env["app_url"], tid, "SELECT receipt_number, is_voided FROM payments WHERE id = %s", (pay_id,))
            assert after_row == [(before_rcpt, True)]
            alloc_rows = _restricted_read(pg15_env["app_url"], tid, "SELECT is_voided FROM installment_payment_allocations WHERE payment_id = %s", (pay_id,))
            assert alloc_rows and all(r[0] is True for r in alloc_rows), f"Installment allocation not voided: {alloc_rows}"

            inv = (await client.get(f"/api/v1/patients/{pat_id}/invoice")).json()["data"]["totals"]
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            comp = (await client.get("/api/v1/accounting/comprehensive-stats")).json()["data"]["income"]

            errors = []
            if Decimal(str(inv["paid_total"])) != Decimal("4000.00"):
                errors.append(f"invoice.paid_total={inv['paid_total']} (expected 4000.00)")
            if Decimal(str(inv["remaining_total"])) != Decimal("8000.00"):
                errors.append(f"invoice.remaining_total={inv['remaining_total']} (expected 8000.00)")
            if Decimal(str(dash["total_received"])) != Decimal("4000.00"):
                errors.append(f"dashboard.total_received={dash['total_received']} (expected 4000.00)")
            if Decimal(str(comp["total_collected"])) != Decimal("4000.00"):
                errors.append(f"comprehensive_stats.total_collected={comp['total_collected']} (expected 4000.00)")
            assert not errors, f"R-005 DEFECTS: {errors}"
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-006: Post-restore epoch discovery (fresh vs stale) + real PG restore gate race
# ---------------------------------------------------------------------------
def test_r006_post_restore_epoch_fresh_vs_stale_and_discovery(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r006a", restore_epoch=0)
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Epoch Patient", clinic_file_number=601)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    stale_key = f"r006-stale-{uuid.uuid4().hex[:10]}"
    from backend import schemas
    from backend.services.financial_intent_service import canonical_payload_hash

    payload = {"patient_id": pat_id, "expected_clinic_file_number": 601, "amount": 100.0}
    canonical_model_payload = schemas.PaymentCreate(**payload).model_dump(mode="python")
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO financial_intents (tenant_id, actor_id, operation, target_id, idempotency_key, payload_hash, status, restore_epoch, created_at)
        VALUES (%s, %s, 'payment.create', %s, %s, %s, 'pending', 0, NOW())
        """,
        (tid, admin_id, str(pat_id), stale_key, canonical_payload_hash(canonical_model_payload)),
    )
    # Advance restore epoch to 1 simulating completed restore.
    _system_exec(pg15_env["system_url"], "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid,))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # 1) Stale unresolved intent retry (epoch 0 and omitted header) MUST return 409.
            r_stale_0 = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(stale_key, csrf_token=csrf, restore_epoch=0),
                json=payload,
            )
            assert r_stale_0.status_code == 409 and r_stale_0.json()["detail"]["code"] == "restore_epoch_mismatch"
            r_stale_none = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(stale_key, csrf_token=csrf),
                json=payload,
            )
            assert r_stale_none.status_code == 409 and r_stale_none.json()["detail"]["code"] == "restore_epoch_mismatch"

            # 2) Fresh operation with current epoch=1 succeeds and persists.
            r_fresh = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=1),
                json=payload,
            )
            assert r_fresh.status_code in (200, 201), r_fresh.text

            # Verify persisted fresh receipt, unchanged stale pending intent, and zero duplication
            # under restricted role BEFORE checking bootstrap restore_epoch discovery.
            pay_rows = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT amount, receipt_number, is_voided FROM payments WHERE tenant_id = %s ORDER BY id",
                (tid,),
            )
            assert len(pay_rows) == 1, f"Expected exactly 1 fresh payment (no duplication), got {pay_rows}"
            assert Decimal(str(pay_rows[0][0])) == Decimal("100.00")
            assert pay_rows[0][1] is not None and pay_rows[0][2] is False

            stale_rows = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, stale_key),
            )
            assert stale_rows == [("pending", 0)], f"Stale pending intent unexpectedly mutated: {stale_rows}"

            completed_fresh = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key <> %s",
                (tid, stale_key),
            )
            assert completed_fresh == [("completed", 1)], f"Fresh intent mismatch: {completed_fresh}"

            # 3) Bootstrap endpoints MUST expose restore_epoch=1 so clients stop sending hardcoded 0.
            sess_res = await client.get("/api/v1/auth/session")
            tenant_res = await client.get("/api/v1/settings/tenant")
            assert sess_res.status_code == 200 and tenant_res.status_code == 200
            exposed_session = '"restore_epoch":1' in sess_res.text.replace(" ", "")
            exposed_tenant = '"restore_epoch":1' in tenant_res.text.replace(" ", "")
            assert exposed_session or exposed_tenant, (
                f"R-006 DEFECT: neither /auth/session nor /settings/tenant exposes restore_epoch=1! "
                f"session={sess_res.text[:250]} tenant={tenant_res.text[:250]}"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_restore_gate_race_on_independent_pg_connections(pg15_env):
    """Real PG15 advisory-lock race across independent restricted connections."""
    from backend.services.tenant_archive_import import GATE_NAMESPACE

    clinic_a = _seed_clinic(pg15_env["system_url"], tag="r006ga")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="r006gb")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]

    # Case 1: Exclusive restore lock on A blocks A write but permits B write.
    restore_conn = psycopg2.connect(pg15_env["app_url"])
    writer_a = psycopg2.connect(pg15_env["app_url"])
    writer_b = psycopg2.connect(pg15_env["app_url"])
    try:
        with restore_conn.cursor() as rc:
            rc.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            rc.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_a),))
            rc.execute("SELECT pg_advisory_xact_lock(%s, %s)", (GATE_NAMESPACE, tid_a))

        with writer_a.cursor() as wa:
            wa.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            wa.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_a),))
            wa.execute("SET LOCAL lock_timeout = '300ms'")
            with pytest.raises(psycopg2.errors.LockNotAvailable):
                wa.execute(
                    "INSERT INTO expenses (tenant_id, item_name, category, cost, date) VALUES (%s, 'Blocked A', 'Other', 10, CURRENT_DATE)",
                    (tid_a,),
                )
        writer_a.rollback()

        with writer_b.cursor() as wb:
            wb.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            wb.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_b),))
            wb.execute(
                "INSERT INTO expenses (tenant_id, item_name, category, cost, date) VALUES (%s, 'Allowed B', 'Other', 10, CURRENT_DATE)",
                (tid_b,),
            )
        writer_b.commit()
        restore_conn.rollback()

        # Case 2: In-flight write on A blocks restore try-lock until rollback.
        with writer_a.cursor() as wa:
            wa.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            wa.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_a),))
            wa.execute(
                "INSERT INTO expenses (tenant_id, item_name, category, cost, date) VALUES (%s, 'InFlight A', 'Other', 10, CURRENT_DATE)",
                (tid_a,),
            )
            with restore_conn.cursor() as rc:
                rc.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", (GATE_NAMESPACE, tid_a))
                acquired_during_write = bool(rc.fetchone()[0])
            assert acquired_during_write is False, "Restore gate acquired lock during in-flight tenant write!"
            writer_a.rollback()
            with restore_conn.cursor() as rc:
                rc.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", (GATE_NAMESPACE, tid_a))
                acquired_after_rollback = bool(rc.fetchone()[0])
            assert acquired_after_rollback is True
            restore_conn.rollback()
    finally:
        restore_conn.close()
        writer_a.close()
        writer_b.close()


def test_r006_real_restore_service_fences_pending_intent_on_pg15(pg15_env, monkeypatch):
    """Real restore service with a pre-restore pending financial_intent MUST succeed and fence it.

    Captures genuine PG15 defect: replace_clinic_business_data() sets status='fenced'
    which violates ck_financial_intents_status_valid!
    """
    import base64

    from backend.core.tenancy import clear_tenant_context, set_current_tenant_id
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services.tenant_archive import configured_keys
    from backend.services.tenant_backup_config import supported_archive_revisions
    from backend.services.tenant_restore_coordinator import run_confirmed_restore

    synth_b64_key = base64.urlsafe_b64encode(b"dentix-p01-restore-key-32bytes!!").decode("ascii")
    monkeypatch.setenv("TENANT_BACKUP_KEY_ID", "p01-k1")
    monkeypatch.setenv("TENANT_BACKUP_ENCRYPTION_KEY", synth_b64_key)
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "p01-synth-install")
    monkeypatch.setenv("TENANT_BACKUP_PREVIOUS_KEYS_JSON", "{}")

    clinic = _seed_clinic(pg15_env["system_url"], tag="r006fence", restore_epoch=0)
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Restore Fence Pat", clinic_file_number=611)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("200.00"), receipt_number=1)

    stale_key = f"r006-fence-stale-{uuid.uuid4().hex[:8]}"
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO financial_intents (tenant_id, actor_id, operation, target_id, idempotency_key, payload_hash, status, restore_epoch, created_at)
        VALUES (%s, %s, 'payment.create', %s, %s, 'stale_fence_hash', 'pending', 0, NOW())
        """,
        (tid, admin_id, str(pat_id), stale_key),
    )

    _, keys, installation = configured_keys()
    current_rev = _system_exec(pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True)[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            arch_res = await client.get("/api/v1/settings/backup/archive")
            assert arch_res.status_code == 200, arch_res.text
            prev_res = await client.post(
                "/api/v1/settings/backup/preview",
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
                content=arch_res.content,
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
            op_id = prev_data["operation_id"]

            tok = set_current_tenant_id(tid)
            try:
                async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as restore_sess:
                    await run_confirmed_restore(
                        restore_sess,
                        tenant_id=tid,
                        operation_id=op_id,
                        installation_id=installation,
                        keys=keys,
                        supported_revisions=supported_revs,
                        max_bytes=10 * 1024 * 1024,
                    )
            finally:
                clear_tenant_context(tenant_token=tok)

            stale_status = _restricted_read(
                pg15_env["app_url"], tid, "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s", (tid, stale_key)
            )[0][0]
            assert stale_status == "fenced"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r006_real_restore_service_races_inflight_http_write(pg15_env, monkeypatch):
    """Race actual tenant restore service entry against a real HTTP financial write on independent PG15 connections."""
    import base64

    from backend.database import AsyncSessionLocal, RlsContext
    from backend.services import number_counter_service
    from backend.services.tenant_archive import configured_keys
    from backend.services.tenant_backup_config import supported_archive_revisions
    from backend.services.tenant_restore_coordinator import run_confirmed_restore

    synth_b64_key = base64.urlsafe_b64encode(b"dentix-p01-restore-key-32bytes!!").decode("ascii")
    monkeypatch.setenv("TENANT_BACKUP_KEY_ID", "p01-k1")
    monkeypatch.setenv("TENANT_BACKUP_ENCRYPTION_KEY", synth_b64_key)
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", "p01-synth-install")
    monkeypatch.setenv("TENANT_BACKUP_PREVIOUS_KEYS_JSON", "{}")

    clinic = _seed_clinic(pg15_env["system_url"], tag="r006svc", restore_epoch=0)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Restore Race Pat", clinic_file_number=610)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("200.00"), receipt_number=1)

    _, keys, installation = configured_keys()
    current_rev = _system_exec(pg15_env["system_url"], "SELECT version_num FROM alembic_version LIMIT 1", fetch=True)[0][0]
    supported_revs = supported_archive_revisions(str(current_rev))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # 1) Export, preview, and confirm a REAL archive through HTTP routes.
            arch_res = await client.get("/api/v1/settings/backup/archive")
            assert arch_res.status_code == 200, arch_res.text
            archive_bytes = arch_res.content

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
            op_id = prev_data["operation_id"]

            # 2) Deterministic barrier AFTER replace_clinic_business_data holds GATE_NAMESPACE lock.
            holding_gate = asyncio.Event()
            release_restore = asyncio.Event()
            orig_advance = number_counter_service.advance_counter_floor
            first_hook = True

            async def _paused_advance(*args, **kwargs):
                nonlocal first_hook
                res = await orig_advance(*args, **kwargs)
                if first_hook:
                    first_hook = False
                    holding_gate.set()
                    await release_restore.wait()
                return res

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _paused_advance)

            from backend.core.tenancy import clear_tenant_context, set_current_tenant_id

            async def _do_restore():
                tok = set_current_tenant_id(tid)
                try:
                    async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as restore_sess:
                        return await run_confirmed_restore(
                            restore_sess,
                            tenant_id=tid,
                            operation_id=op_id,
                            installation_id=installation,
                            keys=keys,
                            supported_revisions=supported_revs,
                            max_bytes=10 * 1024 * 1024,
                        )
                finally:
                    clear_tenant_context(tenant_token=tok)

            from backend.services.tenant_archive_import import GATE_NAMESPACE

            restore_task: asyncio.Task | None = None
            wait_gate_task: asyncio.Task | None = None
            pay_task: asyncio.Task | None = None
            raced_res = None
            try:
                restore_task = asyncio.create_task(_do_restore())
                wait_gate_task = asyncio.create_task(holding_gate.wait())
                done, _pending = await asyncio.wait(
                    {restore_task, wait_gate_task},
                    timeout=15.0,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if wait_gate_task not in done:
                    if restore_task in done:
                        res_val = restore_task.result()
                        raise AssertionError(
                            f"Restore finished without triggering gate hook (result={res_val})"
                        )
                    raise TimeoutError("Restore did not reach gate hook within 15s")
                wait_gate_task.cancel()

                # 3) Concurrent REAL HTTP payment write (stale epoch=0) MUST deterministically wait on
                #    the PostgreSQL advisory lock (GATE_NAMESPACE, tid) owned by restore_task.
                raced_key = f"r006-raced-{uuid.uuid4().hex[:8]}"
                pay_task = asyncio.create_task(
                    client.post(
                        "/api/v1/payments",
                        headers=_v2_headers(raced_key, csrf_token=csrf, restore_epoch=0),
                        json={"patient_id": pat_id, "expected_clinic_file_number": 610, "amount": 55},
                    )
                )

                # Poll pg_locks + pg_blocking_pids() on the disposable PG15 server until we observe
                # the writer session genuinely blocked by the restore session that owns the exclusive
                # GATE_NAMESPACE advisory lock (writer may block on the advisory trigger lock OR an
                # earlier FK FOR KEY SHARE wait against restore's FOR UPDATE lock on tenants/users).
                observed_waiter = None
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 10.0
                while loop.time() < deadline:
                    if pay_task.done():
                        early_resp = pay_task.result()
                        raise AssertionError(
                            f"Real HTTP financial write finished before waiting at restore gate "
                            f"(HTTP {early_resp.status_code}: {early_resp.text[:250]})"
                        )
                    rows = _system_exec(
                        pg15_env["system_url"],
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
                          ON waiter.granted = FALSE
                         AND waiter.pid <> owner.pid
                         AND owner.pid = ANY(pg_blocking_pids(waiter.pid))
                        JOIN pg_stat_activity AS wa
                          ON wa.pid = waiter.pid
                         AND wa.datname = current_database()
                        WHERE owner.locktype = 'advisory'
                          AND owner.classid = (%s::int)::oid
                          AND owner.objid = (%s::int)::oid
                          AND owner.objsubid = 2
                          AND owner.mode = 'ExclusiveLock'
                          AND owner.granted = TRUE
                        """,
                        (GATE_NAMESPACE, tid),
                        fetch=True,
                    )
                    if rows:
                        observed_waiter = rows[0]
                        break
                    await asyncio.sleep(0.05)

                assert observed_waiter is not None, (
                    f"Did not observe writer session blocked by GATE_NAMESPACE=({GATE_NAMESPACE}, {tid}) "
                    f"exclusive restore owner via pg_locks/pg_blocking_pids within 10s"
                )
                assert observed_waiter[5] == pg15_env["app_role"], (
                    f"Unexpected blocked DB role: {observed_waiter!r}"
                )
                assert not pay_task.done(), "Writer task completed unexpectedly while holding restore gate!"

                # Release restore and await both tasks.
                release_restore.set()
                await asyncio.wait_for(restore_task, timeout=15.0)
                raced_res = await asyncio.wait_for(pay_task, timeout=15.0)
            finally:
                release_restore.set()
                pending_cleanup = [
                    t for t in (wait_gate_task, pay_task, restore_task) if t is not None and not t.done()
                ]
                for t in pending_cleanup:
                    t.cancel()
                if pending_cleanup:
                    await asyncio.gather(*pending_cleanup, return_exceptions=True)

            # Restore committed epoch=1 & completed operation.
            op_status = _restricted_read(
                pg15_env["app_url"], tid, "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s", (tid, op_id)
            )[0][0]
            epoch_after = _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
            assert op_status == "completed"
            assert int(epoch_after) == 1

            # Check outcome of the raced stale epoch=0 write: MUST return 409 restore_epoch_mismatch
            # after restore advances epoch to 1 (never 200 or leaking regenerated-ID 404).
            raced_code = raced_res.status_code
            raced_body = raced_res.text[:250]

            # Post-restore fresh write: epoch=0 rejected (409); epoch=1 succeeds with receipt_number > 1.
            new_pat_id = _restricted_read(
                pg15_env["app_url"], tid, "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 610", (tid,)
            )[0][0]
            r_stale_after = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=0),
                json={"patient_id": new_pat_id, "expected_clinic_file_number": 610, "amount": 50},
            )
            r_fresh_after = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf, restore_epoch=1),
                json={"patient_id": new_pat_id, "expected_clinic_file_number": 610, "amount": 75},
            )
            pays_after = _restricted_read(
                pg15_env["app_url"], tid, "SELECT amount, receipt_number FROM payments WHERE tenant_id = %s ORDER BY receipt_number", (tid,)
            )
            assert [(Decimal(str(a)), r) for a, r in pays_after] == [
                (Decimal("200.00"), 1),
                (Decimal("75.00"), 2),
            ], f"Unexpected post-restore payments: {pays_after}"
            assert r_fresh_after.status_code in (200, 201), r_fresh_after.text

            problems = []
            if raced_code != 409 or raced_res.json().get("detail", {}).get("code") != "restore_epoch_mismatch":
                problems.append(
                    f"raced epoch=0 HTTP write returned HTTP {raced_code} (expected 409 restore_epoch_mismatch): {raced_body}"
                )
            if r_stale_after.status_code != 409:
                problems.append(
                    f"post-restore epoch=0 fresh write returned HTTP {r_stale_after.status_code} (expected 409)"
                )

            # 4) Rollback boundary: failing restore rolls back atomically (epoch stays 1, payments intact, op=failed).
            prev2 = await client.post(
                "/api/v1/settings/backup/preview",
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
                content=archive_bytes,
            )
            assert prev2.status_code == 200, prev2.text
            p2 = prev2.json()["data"]
            conf2 = await client.post(
                "/api/v1/settings/backup/confirm",
                headers={"X-CSRF-Token": csrf},
                json={
                    "operation_id": p2["operation_id"],
                    "confirmation": p2["confirmation"],
                    "archive_digest": p2["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
            )
            assert conf2.status_code == 200, conf2.text

            async def _crash_advance(*args, **kwargs):
                raise RuntimeError("simulated_mid_restore_failure")

            monkeypatch.setattr(number_counter_service, "advance_counter_floor", _crash_advance)
            with pytest.raises(RuntimeError, match="simulated_mid_restore_failure"):
                tok2 = set_current_tenant_id(tid)
                try:
                    async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as fail_sess:
                        await run_confirmed_restore(
                            fail_sess,
                            tenant_id=tid,
                            operation_id=p2["operation_id"],
                            installation_id=installation,
                            keys=keys,
                            supported_revisions=supported_revs,
                            max_bytes=10 * 1024 * 1024,
                        )
                finally:
                    clear_tenant_context(tenant_token=tok2)

            op2_status = _restricted_read(
                pg15_env["app_url"], tid, "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s", (tid, p2["operation_id"])
            )[0][0]
            epoch_final = _system_exec(pg15_env["system_url"], "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0]
            pays_final = _restricted_read(
                pg15_env["app_url"], tid, "SELECT amount, receipt_number FROM payments WHERE tenant_id = %s ORDER BY receipt_number", (tid,)
            )
            assert op2_status == "failed"
            assert int(epoch_final) == 1
            assert [(Decimal(str(a)), r) for a, r in pays_final] == [
                (Decimal("200.00"), 1),
                (Decimal("75.00"), 2),
            ]
            assert not problems, f"R-006 RACE DEFECTS: {'; '.join(problems)}"
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-007: Fault injection before complete_intent — ALL 9 split-commit workflows
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "workflow",
    [
        "adjustment.discount",
        "adjustment.refund",
        "adjustment.transfer",
        "salary.create",
        "salary.reverse",
        "lab_payment.create",
        "installment.plan.create",
        "installment.collect",
        "installment.allocate",
    ],
)
def test_r007_fault_injection_before_complete_intent_rolls_back_atomically(pg15_env, monkeypatch, workflow):
    from backend.services.financial_intent_service import FinancialIntentService

    clinic = _seed_clinic(
        pg15_env["system_url"],
        tag=f"r007_{workflow.replace('.', '_')[:10]}",
        installments_enabled=True,
        with_reception=True,
    )
    tid, admin_id, doc_id, rec_id = (
        clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"], clinic["reception_id"]
    )
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="FI P1", phone="01070000001", clinic_file_number=1)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="FI P2", phone="01070000002", clinic_file_number=2)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("5000.00"))
    existing_pay_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("1000.00"), receipt_number=1)
    existing_salary_id = int(
        _system_exec(
            pg15_env["system_url"],
            """
            INSERT INTO salary_payments (tenant_id, user_id, month, amount, allowances, bonuses, deductions, overtime, net_amount, payment_date, is_partial, days_worked, is_reversed)
            VALUES (%s, %s, '2026-11', 500, 0, 0, 0, 0, 500, NOW(), FALSE, 30, FALSE)
            RETURNING id
            """,
            (tid, rec_id),
            fetch=True,
        )[0][0]
    )
    existing_lab_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'FI Lab', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )
    existing_plan_id = int(
        _system_exec(
            pg15_env["system_url"],
            """
            INSERT INTO installment_plans (tenant_id, patient_id, title, total_amount, down_payment, status, created_by_user_id, created_at, updated_at)
            VALUES (%s, %s, 'FI Plan', 2000, 0, 'active', %s, NOW(), NOW())
            RETURNING id
            """,
            (tid, p1, admin_id),
            fetch=True,
        )[0][0]
    )
    existing_item_id = int(
        _system_exec(
            pg15_env["system_url"],
            """
            INSERT INTO installment_items (tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment, created_at, updated_at)
            VALUES (%s, %s, 1, CURRENT_DATE + INTERVAL '10 days', 2000, FALSE, NOW(), NOW())
            RETURNING id
            """,
            (tid, existing_plan_id),
            fetch=True,
        )[0][0]
    )

    def _snapshot() -> dict[str, Any]:
        return {
            "adjustments": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0],
            "salaries": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_reversed THEN 1 ELSE 0 END), 0) FROM salary_payments WHERE tenant_id = %s", (tid,))[0],
            "lab_payments": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM lab_payments WHERE tenant_id = %s", (tid,))[0],
            "installment_plans": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM installment_plans WHERE tenant_id = %s", (tid,))[0][0],
            "payments": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payments WHERE tenant_id = %s", (tid,))[0],
            "installment_allocations": _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM installment_payment_allocations WHERE tenant_id = %s", (tid,))[0],
        }

    before_state = _snapshot()
    injection_calls = 0

    async def _boom(db, intent, result_ref):
        nonlocal injection_calls
        injection_calls += 1
        raise RuntimeError("simulated_crash_before_complete_intent")

    monkeypatch.setattr(FinancialIntentService, "complete_intent", staticmethod(_boom))
    idem_key = f"fi-{workflow[:8]}-{uuid.uuid4().hex[:10]}"

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            caught = False
            try:
                hdr = _v2_headers(idem_key, csrf_token=csrf)
                if workflow == "adjustment.discount":
                    await client.post("/api/v1/patient-adjustments/discount", headers=hdr, json={"patient_id": p1, "expected_clinic_file_number": 1, "amount": 50})
                elif workflow == "adjustment.refund":
                    await client.post("/api/v1/patient-adjustments/refund", headers=hdr, json={"patient_id": p1, "expected_clinic_file_number": 1, "amount": 50})
                elif workflow == "adjustment.transfer":
                    await client.post("/api/v1/patient-adjustments/transfer", headers=hdr, json={"source_patient_id": p1, "source_expected_clinic_file_number": 1, "destination_patient_id": p2, "destination_expected_clinic_file_number": 2, "amount": 50})
                elif workflow == "salary.create":
                    await client.post("/api/v1/accounting/salaries", headers=hdr, params={"user_id": rec_id, "month": "2026-12", "amount": 100})
                elif workflow == "salary.reverse":
                    await client.post(f"/api/v1/accounting/salaries/{existing_salary_id}/reverse", headers=hdr, json={"reason": "fi"})
                elif workflow == "lab_payment.create":
                    await client.post(f"/api/v1/laboratories/{existing_lab_id}/payments", headers=hdr, json={"amount": 100})
                elif workflow == "installment.plan.create":
                    await client.post("/api/v1/installments/plans", headers=hdr, json={"patient_id": p1, "title": "FI New", "total_amount": "1000.00", "down_payment": "0.00", "num_installments": 2, "first_due_date": (date.today() + timedelta(days=30)).isoformat()})
                elif workflow == "installment.collect":
                    await client.post(f"/api/v1/installments/plans/{existing_plan_id}/collect", headers=hdr, json={"amount": "100.00", "allocations": [{"installment_item_id": existing_item_id, "amount": "100.00"}]})
                elif workflow == "installment.allocate":
                    await client.post(f"/api/v1/installments/plans/{existing_plan_id}/allocate", headers=hdr, json={"payment_id": existing_pay_id, "allocations": [{"installment_item_id": existing_item_id, "amount": "100.00"}]})
            except RuntimeError as exc:
                assert "simulated_crash_before_complete_intent" in str(exc)
                caught = True
            assert caught, f"Fault injection did not fire for {workflow}"
        finally:
            await client.aclose()

    _run_async(_run())

    assert injection_calls == 1, f"Expected fault injection reached exactly once for {workflow}, got {injection_calls}"
    after_state = _snapshot()
    pending_intents = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s AND status = 'pending'",
        (tid, idem_key),
    )[0][0]
    diffs = {k: (before_state[k], after_state[k]) for k in before_state if before_state[k] != after_state[k]}

    problems = []
    if pending_intents != 0:
        problems.append(f"pending_intents={pending_intents} (expected 0)")
    if diffs:
        problems.append(f"persisted_business_mutations={diffs}")
    assert not problems, f"R-007 DEFECT ({workflow}): {'; '.join(problems)}"


# ---------------------------------------------------------------------------
# R-008: Replay NEVER substitutes unrelated rows or fabricates 200 success
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("adj_kind", ["discount", "refund"])
def test_r008_adjustment_replay_missing_original_returns_reconciliation_error(pg15_env, adj_kind):
    clinic = _seed_clinic(pg15_env["system_url"], tag=f"r008_{adj_kind[:4]}")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Replay Patient", clinic_file_number=801)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("2000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("1000.00"), receipt_number=1)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            key1 = f"r008-{adj_kind}-{uuid.uuid4().hex[:8]}"
            r1 = await client.post(
                f"/api/v1/patient-adjustments/{adj_kind}",
                headers=_v2_headers(key1, csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 801, "amount": 100},
            )
            assert r1.status_code == 200, r1.text
            adj1_id = r1.json()["data"]["id"]

            r2 = await client.post(
                f"/api/v1/patient-adjustments/{adj_kind}",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 801, "amount": 250},
            )
            assert r2.status_code == 200, r2.text
            adj2_id = r2.json()["data"]["id"]

            # Remove original adj1 while adj2 stays valid.
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND id = %s",
                (tid, adj1_id),
            )

            replay = await client.post(
                f"/api/v1/patient-adjustments/{adj_kind}",
                headers=_v2_headers(key1, csrf_token=csrf),
                json={"patient_id": pat_id, "expected_clinic_file_number": 801, "amount": 100},
            )
            after_count = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0]
            assert after_count == 1, f"Replay unexpectedly created/deleted rows: count={after_count}"
            assert replay.status_code == 409, (
                f"R-008 DEFECT ({adj_kind}): replay of missing #{adj1_id} returned HTTP {replay.status_code} "
                f"data={replay.json().get('data')} (other valid adj2={adj2_id}) instead of HTTP 409 reconciliation error!"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r008_transfer_replay_missing_original_returns_409(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r008_xfer")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Xfer Src", clinic_file_number=811)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Xfer Dst", clinic_file_number=812)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=1)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            key = f"r008-xfer-{uuid.uuid4().hex[:8]}"
            payload = {
                "source_patient_id": p1,
                "source_expected_clinic_file_number": 811,
                "destination_patient_id": p2,
                "destination_expected_clinic_file_number": 812,
                "amount": 100,
            }
            r1 = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(key, csrf_token=csrf), json=payload)
            assert r1.status_code == 200, r1.text
            group_id = r1.json()["data"][0]["transfer_group_id"]
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND transfer_group_id = %s",
                (tid, group_id),
            )
            replay = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(key, csrf_token=csrf), json=payload)
            assert replay.status_code == 409, (
                f"R-008 DEFECT (transfer): replay with missing group returned HTTP {replay.status_code} data={replay.json().get('data')} instead of 409"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r008_payment_create_and_void_replay_missing_original_return_409(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r008_pay")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Pay Replay", clinic_file_number=821)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            k_create = f"r008-payc-{uuid.uuid4().hex[:8]}"
            p_payload = {"patient_id": p1, "expected_clinic_file_number": 821, "amount": 100}
            c1 = await client.post("/api/v1/payments", headers=_v2_headers(k_create, csrf_token=csrf), json=p_payload)
            assert c1.status_code in (200, 201), c1.text
            pay_id = c1.json()["data"]["id"]

            k_void = f"r008-payv-{uuid.uuid4().hex[:8]}"
            v1 = await client.post(f"/api/v1/payments/{pay_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "err"})
            assert v1.status_code == 200, v1.text

            _system_exec(
                pg15_env["system_url"],
                """
                DELETE FROM doctor_commission_postings
                WHERE tenant_id = %s
                  AND payment_allocation_id IN (
                      SELECT id FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s
                  )
                """,
                (tid, tid, pay_id),
            )
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM payment_allocations WHERE tenant_id = %s AND payment_id = %s",
                (tid, pay_id),
            )
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM payments WHERE tenant_id = %s AND id = %s",
                (tid, pay_id),
            )
            rep_c = await client.post("/api/v1/payments", headers=_v2_headers(k_create, csrf_token=csrf), json=p_payload)
            rep_v = await client.post(f"/api/v1/payments/{pay_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "err"})
            problems = []
            if rep_c.status_code != 409:
                problems.append(f"payment.create replay HTTP {rep_c.status_code} data={rep_c.json().get('data')}")
            if rep_v.status_code != 409:
                problems.append(f"payment.void replay HTTP {rep_v.status_code} data={rep_v.json().get('data')}")
            assert not problems, f"R-008 DEFECT: {problems}"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r008_expense_and_lab_payment_replay_missing_original_return_409(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r008_explab")
    tid = clinic["tenant_id"]
    lab_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Replay Lab', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            k_exp = f"r008-exp-{uuid.uuid4().hex[:8]}"
            exp_payload = {"item_name": "Paper", "cost": 75, "category": "Supplies", "date": date.today().isoformat()}
            e1 = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
            assert e1.status_code == 200, e1.text
            exp_id = e1.json()["data"]["id"]
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM expenses WHERE tenant_id = %s AND id = %s",
                (tid, exp_id),
            )
            rep_e = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)

            k_lab = f"r008-lab-{uuid.uuid4().hex[:8]}"
            lab_payload = {"amount": 120, "date": "2026-12-27T10:00:00"}
            l1 = await client.post(f"/api/v1/laboratories/{lab_id}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
            assert l1.status_code == 200, l1.text
            lp_id = l1.json()["data"]["id"]
            _system_exec(
                pg15_env["system_url"],
                "DELETE FROM lab_payments WHERE tenant_id = %s AND id = %s",
                (tid, lp_id),
            )
            rep_l = await client.post(f"/api/v1/laboratories/{lab_id}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)

            problems = []
            if rep_e.status_code != 409:
                problems.append(f"expense.create replay HTTP {rep_e.status_code} data={rep_e.json().get('data')}")
            if rep_l.status_code != 409:
                problems.append(f"lab_payment.create replay HTTP {rep_l.status_code} data={rep_l.json().get('data')}")
            assert not problems, f"R-008 DEFECT: {problems}"
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-009: Clinical conflict, omitted version wipe, dirty contact & reception RBAC
# ---------------------------------------------------------------------------
def test_r009_stale_version_conflict_preserves_allergy(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r009a")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Allergy A", assigned_doctor_id=doc_id, clinic_file_number=901)

    async def _run():
        client, _ = await _login_client(clinic["doctor_username"])
        try:
            ok = await client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "Penicillin allergy", "version": 1})
            assert ok.status_code == 200 and ok.json()["data"]["version"] == 2
            stale = await client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "", "version": 1})
            assert stale.status_code == 409
            assert stale.json()["detail"]["current_version"] == 2
        finally:
            await client.aclose()

    _run_async(_run())
    ver, raw_hist = _restricted_read(pg15_env["app_url"], tid, "SELECT version, medical_history FROM patients WHERE id = %s", (pat_id,))[0]
    assert ver == 2
    assert _decrypt_medical_history(raw_hist) == "Penicillin allergy"


def test_r009_omitted_version_rejected_and_preserves_allergy(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r009b")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Allergy B", assigned_doctor_id=doc_id, clinic_file_number=902)
    status_holder = {}

    async def _run():
        client, _ = await _login_client(clinic["doctor_username"])
        try:
            ok = await client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "Penicillin allergy", "version": 1})
            assert ok.status_code == 200 and ok.json()["data"]["version"] == 2
            no_ver = await client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": ""})
            status_holder["code"] = no_ver.status_code
        finally:
            await client.aclose()

    _run_async(_run())
    ver, raw_hist = _restricted_read(pg15_env["app_url"], tid, "SELECT version, medical_history FROM patients WHERE id = %s", (pat_id,))[0]
    hist = _decrypt_medical_history(raw_hist)
    assert status_holder["code"] in (409, 422, 428) and hist == "Penicillin allergy", (
        f"R-009 DEFECT: PUT without version returned HTTP {status_holder['code']}, db_version={ver}, decrypted_medical_history={hist!r}"
    )


def test_r009_dirty_contact_update_conflict_and_allergy_preservation(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r009c", with_reception=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Allergy C", phone="01011112222", assigned_doctor_id=doc_id, clinic_file_number=903)

    async def _run():
        doc_client, _ = await _login_client(clinic["doctor_username"])
        rec_client, _ = await _login_client(clinic["reception_username"])
        try:
            # Doctor saves allergy -> version 2.
            assert (await doc_client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "Latex allergy", "version": 1})).status_code == 200
            # Receptionist with stale version 1 editing phone gets 409.
            stale = await rec_client.put(f"/api/v1/patients/{pat_id}", json={"phone": "01099998888", "version": 1})
            assert stale.status_code == 409
            # Receptionist retries with version 2 -> 200, phone updated, allergy intact.
            ok = await rec_client.put(f"/api/v1/patients/{pat_id}", json={"phone": "01099998888", "version": 2})
            assert ok.status_code == 200, ok.text
        finally:
            await doc_client.aclose()
            await rec_client.aclose()

    _run_async(_run())
    ver, raw_phone, raw_hist = _restricted_read(pg15_env["app_url"], tid, "SELECT version, phone, medical_history FROM patients WHERE id = %s", (pat_id,))[0]
    assert ver == 3
    assert _decrypt_medical_history(raw_phone) == "01099998888"
    assert _decrypt_medical_history(raw_hist) == "Latex allergy"


def test_r009_receptionist_cannot_edit_clinical_fields(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r009d", with_reception=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Allergy D", assigned_doctor_id=doc_id, clinic_file_number=904)

    async def _run():
        doc_client, _ = await _login_client(clinic["doctor_username"])
        rec_client, _ = await _login_client(clinic["reception_username"])
        try:
            assert (await doc_client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "Aspirin allergy", "version": 1})).status_code == 200
            denied = await rec_client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": "none", "version": 2})
            assert denied.status_code == 403
        finally:
            await doc_client.aclose()
            await rec_client.aclose()

    _run_async(_run())
    raw_hist = _restricted_read(pg15_env["app_url"], tid, "SELECT medical_history FROM patients WHERE id = %s", (pat_id,))[0][0]
    assert _decrypt_medical_history(raw_hist) == "Aspirin allergy"


# ---------------------------------------------------------------------------
# R-010: HTTP treatment & payment produce commission allocations & postings
# ---------------------------------------------------------------------------
def test_r010_http_treatment_and_payment_produce_commission_postings(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r010")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Comm HTTP Patient", clinic_file_number=1001)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pol = await client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": doc_id,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "r010-v1",
                },
            )
            assert pol.status_code == 200, pol.text
            from backend.testing.simulation.t072_real_annual_harness import _ScopedTestClock

            # TreatmentCreate uses server time. Record treatment before the June 2 receipt.
            with _ScopedTestClock(datetime(2026, 6, 1, 10, tzinfo=timezone.utc)).activate():
                tx = await client.post(
                    "/api/v1/treatments",
                    json={
                        "patient_id": pat_id,
                        "doctor_id": doc_id,
                        "procedure": "Implant",
                        "cost": 9000,
                        "discount": 0,
                    },
                )
            assert tx.status_code in (200, 201), tx.text
            assert tx.json()["data"]["date"].startswith("2026-06-01")
            pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": pat_id,
                    "expected_clinic_file_number": 1001,
                    "amount": 6000,
                    "date": "2026-06-02T10:00:00",
                },
            )
            assert pay.status_code in (200, 201), pay.text
            return int(tx.json()["data"]["id"]), int(pay.json()["data"]["id"])
        finally:
            await client.aclose()

    tx_id, pay_id = _run_async(_run())
    allocs = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT payment_id, treatment_id, amount FROM payment_allocations WHERE tenant_id = %s",
        (tid,),
    )
    postings = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT doctor_id, treatment_id, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s",
        (tid,),
    )
    assert allocs == [(pay_id, tx_id, Decimal("6000.00"))], (
        f"R-010 DEFECT: expected allocation [({pay_id}, {tx_id}, 6000.00)], got {allocs}"
    )
    assert postings == [(doc_id, tx_id, Decimal("1800.00"))], (
        f"R-010 DEFECT: expected posting [({doc_id}, {tx_id}, 1800.00)], got {postings}"
    )


# ---------------------------------------------------------------------------
# R-011: Explicit cap, duplicate split IDs, automatic 9000+2000 credit, synchronized concurrency
# ---------------------------------------------------------------------------
def _seed_r011_base(system_url: str, tag: str) -> tuple[int, int, int, int]:
    clinic = _seed_clinic(system_url, tag=tag)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(system_url, tenant_id=tid, name=f"R011 {tag}", clinic_file_number=1101)
    tx_id = _seed_treatment(system_url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, procedure="Implant", cost=Decimal("9000.00"))
    return tid, doc_id, pat_id, tx_id


def test_r011_explicit_split_exceeding_net_rejected_zero_persisted(pg15_env):
    tid, doc_id, pat_id, tx_id = _seed_r011_base(pg15_env["system_url"], "exp")
    pay_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("11000.00"), receipt_number=1)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService, CommissionServiceError

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            svc = CommissionService(db, tid)
            await svc.create_policy(doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r011-exp")
            with pytest.raises(CommissionServiceError) as exc:
                await svc.allocate_payment(pay_id, explicit_splits=[(tx_id, Decimal("11000.00"))])
            assert exc.value.status_code == 422

    _run_async(_run())
    cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid,))[0][0]
    assert cnt == 0, f"Rejected explicit split persisted {cnt} allocations"


def test_r011_duplicate_treatment_ids_in_explicit_splits_rejected_zero_persisted(pg15_env):
    tid, doc_id, pat_id, tx_id = _seed_r011_base(pg15_env["system_url"], "dup")
    pay_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("11000.00"), receipt_number=1)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService, CommissionServiceError

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            svc = CommissionService(db, tid)
            await svc.create_policy(doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r011-dup")
            with pytest.raises(CommissionServiceError) as exc:
                await svc.allocate_payment(pay_id, explicit_splits=[(tx_id, Decimal("5000.00")), (tx_id, Decimal("5000.00"))])
            assert exc.value.status_code == 422

    _run_async(_run())
    cnt = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid,))[0][0]
    assert cnt == 0, f"Rejected duplicate split persisted {cnt} allocations"


def test_r011_automatic_overpayment_9000_alloc_2000_credit_2700_commission(pg15_env):
    tid, doc_id, pat_id, tx_id = _seed_r011_base(pg15_env["system_url"], "auto")
    pay_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("11000.00"), receipt_number=1)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService
        from backend.services.finance_summary_service import FinanceSummaryService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            svc = CommissionService(db, tid)
            await svc.create_policy(doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r011-auto")
            await svc.allocate_payment(pay_id)
            pos = await FinanceSummaryService(db, tid).get_patient_position_totals(patient_id=pat_id)
            assert pos["patient_credit_liabilities"] == Decimal("2000.00")

    _run_async(_run())
    alloc_sum = _restricted_read(pg15_env["app_url"], tid, "SELECT COALESCE(SUM(amount), 0) FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE", (tid, tx_id))[0][0]
    comm_sum = _restricted_read(pg15_env["app_url"], tid, "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s", (tid, tx_id))[0][0]
    assert Decimal(str(alloc_sum)) == Decimal("9000.00")
    assert Decimal(str(comm_sum)) == Decimal("2700.00")


def test_r011_synchronized_concurrent_two_6000_payments_cap_at_9000(pg15_env):
    """Two independent restricted PG15 sessions racing on the same 9000 treatment (no swallowed errors)."""
    tid, doc_id, pat_id, tx_id = _seed_r011_base(pg15_env["system_url"], "conc")
    pay1 = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("6000.00"), receipt_number=1)
    pay2 = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("6000.00"), receipt_number=2)

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as setup_db:
            await CommissionService(setup_db, tid).create_policy(
                doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r011-conc"
            )

        barrier = asyncio.Barrier(2)

        async def _worker(pay_id: int) -> dict[str, Any]:
            async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as s:
                svc = CommissionService(s, tid)
                await barrier.wait()
                rows = await svc.allocate_payment(pay_id)
                return {
                    "payment_id": pay_id,
                    "allocated": sum((Decimal(str(r.amount)) for r in rows), Decimal("0.00")),
                }

        results = await asyncio.gather(_worker(pay1), _worker(pay2), return_exceptions=True)
        return results

    results = _run_async(_run())
    unexpected = [r for r in results if isinstance(r, BaseException)]
    alloc_sum = Decimal(str(_restricted_read(pg15_env["app_url"], tid, "SELECT COALESCE(SUM(amount), 0) FROM payment_allocations WHERE tenant_id = %s AND treatment_id = %s AND is_reversed = FALSE", (tid, tx_id))[0][0]))
    comm_sum = Decimal(str(_restricted_read(pg15_env["app_url"], tid, "SELECT COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s AND treatment_id = %s", (tid, tx_id))[0][0]))
    assert not unexpected, f"Concurrent worker raised unexpected error(s): {unexpected}; results={results}; alloc_sum={alloc_sum}; comm_sum={comm_sum}"
    assert alloc_sum == Decimal("9000.00"), (
        f"R-011 CONCURRENCY DEFECT: committed allocations={alloc_sum} (expected exact 9000.00), worker_results={results}"
    )
    assert comm_sum == Decimal("2700.00"), (
        f"R-011 CONCURRENCY DEFECT: committed commissions={comm_sum} (expected exact 2700.00), worker_results={results}"
    )


# ---------------------------------------------------------------------------
# R-012: Gross receivables (1600), credit liability (400), net position (1200) — Decimal
# ---------------------------------------------------------------------------
def _seed_r012_clinic(system_url: str, tag: str) -> dict[str, Any]:
    clinic = _seed_clinic(system_url, tag=tag)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(system_url, tenant_id=tid, name="Pos1", phone="1", clinic_file_number=1)
    p2 = _seed_patient(system_url, tenant_id=tid, name="Pos2", phone="2", clinic_file_number=2)
    p3 = _seed_patient(system_url, tenant_id=tid, name="Pos3", phone="3", clinic_file_number=3)
    _seed_treatment(system_url, tenant_id=tid, patient_id=p1, doctor_id=doc_id, procedure="T1", cost=Decimal("1000.00"))
    _seed_treatment(system_url, tenant_id=tid, patient_id=p3, doctor_id=doc_id, procedure="T3", cost=Decimal("600.00"))
    _seed_payment(system_url, tenant_id=tid, patient_id=p2, doctor_id=doc_id, amount=Decimal("400.00"), receipt_number=1)
    return clinic


@pytest.mark.parametrize(
    "metric,expected",
    [
        ("gross_receivables", Decimal("1600.00")),
        ("patient_credit_liabilities", Decimal("400.00")),
        ("net_position", Decimal("1200.00")),
    ],
)
def test_r012_dashboard_and_comprehensive_stats_position_metrics(pg15_env, metric, expected):
    clinic = _seed_r012_clinic(pg15_env["system_url"], f"r012_{metric[:5]}")

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            comp = (await client.get("/api/v1/accounting/comprehensive-stats")).json()["data"]["income"]
            comp_key = {
                "gross_receivables": "gross_receivables",
                "patient_credit_liabilities": "patient_credit_liabilities",
                "net_position": "net_patient_position",
            }[metric]
            assert Decimal(str(comp[comp_key])) == expected, f"comprehensive_stats.{comp_key}={comp[comp_key]} != {expected}"

            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            if metric == "gross_receivables":
                val = dash.get("outstanding")
                assert Decimal(str(val)) == expected, (
                    f"R-012 DEFECT: dashboard.outstanding={val} (expected gross_receivables={expected})"
                )
            else:
                assert metric in dash, (
                    f"R-012 MISSING FIELD: dashboard does not expose {metric!r} (expected {expected}; keys={sorted(dash.keys())})"
                )
                assert Decimal(str(dash[metric])) == expected
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# R-013: Isolated void, refund, archived transfer & closed historical period (Decimal)
# ---------------------------------------------------------------------------
def test_r013_voided_payment_excluded_across_reports(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_void")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Void P1", phone="1", clinic_file_number=1)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("600.00"), receipt_number=1, is_voided=True, void_reason="err")
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("300.00"), receipt_number=2, is_voided=False)

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            today_iso = datetime.now(timezone.utc).date().isoformat()
            inv = (await client.get(f"/api/v1/patients/{p1}/invoice")).json()["data"]
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            trend = (await client.get("/api/v1/metrics/profitability/trend", params={"period": "7d"})).json()["data"]
            try:
                prof_res = await client.get("/api/v1/metrics/profitability", params={"period": "30d"})
                prof_err = None
            except Exception as exc:
                prof_res = None
                prof_err = f"{type(exc).__name__}: {str(exc)[:180]}"

            failures = []
            if Decimal(str(inv["totals"]["paid_total"])) != Decimal("300.00"):
                failures.append(f"invoice.paid_total={inv['totals']['paid_total']} (expected 300.00)")
            if Decimal(str(dash["total_received"])) != Decimal("300.00"):
                failures.append(f"dashboard.total_received={dash['total_received']} (expected 300.00)")
            today_chart = next(d for d in dash["revenue_chart"] if d["name"] == today_iso)["revenue"]
            if Decimal(str(today_chart)) != Decimal("300.00"):
                failures.append(f"dashboard.revenue_chart[today]={today_chart} (expected 300.00)")
            today_trend = next(d for d in trend["timeline"] if d["date"] == today_iso)["revenue"]
            if Decimal(str(today_trend)) != Decimal("300.00"):
                failures.append(f"metrics.profitability_trend[today]={today_trend} (expected 300.00)")
            if prof_err is not None:
                failures.append(f"metrics.profitability PG15 crash (aware vs naive UTC): {prof_err}")
            elif prof_res.status_code != 200:
                failures.append(f"metrics.profitability HTTP {prof_res.status_code}")
            elif Decimal(str(prof_res.json()["data"]["revenue"])) != Decimal("300.00"):
                failures.append(f"metrics.profitability.revenue={prof_res.json()['data']['revenue']} (expected 300.00)")
            assert not failures, f"R-013 (void) DEFECTS: {failures}"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_refund_deducted_across_reports(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_ref")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Ref P1", phone="1", clinic_file_number=1)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("400.00"), receipt_number=1)
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
        VALUES (%s, %s, 'refund', 100.00, NOW(), %s, FALSE, NOW())
        """,
        (tid, p1, admin_id),
    )

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            today_iso = datetime.now(timezone.utc).date().isoformat()
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            comp = (await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})).json()["data"]["cash_view"]
            trend = (await client.get("/api/v1/metrics/profitability/trend", params={"period": "7d"})).json()["data"]
            today_chart = next(d for d in dash["revenue_chart"] if d["name"] == today_iso)["revenue"]
            today_trend = next(d for d in trend["timeline"] if d["date"] == today_iso)["revenue"]
            failures = []
            if Decimal(str(comp["external_collections_net"])) != Decimal("300.00"):
                failures.append(f"comprehensive.external_collections_net={comp['external_collections_net']} (expected 300.00)")
            if Decimal(str(dash["total_received"])) != Decimal("300.00"):
                failures.append(f"dashboard.total_received={dash['total_received']} (expected 300.00)")
            if Decimal(str(today_chart)) != Decimal("300.00"):
                failures.append(f"dashboard.revenue_chart[today]={today_chart} (expected 300.00)")
            if Decimal(str(today_trend)) != Decimal("300.00"):
                failures.append(f"metrics.profitability_trend[today]={today_trend} (expected 300.00)")
            assert not failures, f"R-013 (refund) DEFECTS: {failures}"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_archived_participant_transfer_excluded_from_clinic_collections(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_arch")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    p_active = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Active", phone="1", clinic_file_number=1)
    p_arch = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="R13 Archived", phone="2", clinic_file_number=2, is_deleted=True)
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p_active, doctor_id=doc_id, amount=Decimal("300.00"), receipt_number=1)
    grp = f"g-r13-{uuid.uuid4().hex[:8]}"
    _system_exec(
        pg15_env["system_url"],
        """
        INSERT INTO patient_account_adjustments (tenant_id, patient_id, counterparty_patient_id, transfer_group_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at)
        VALUES (%s, %s, %s, %s, 'transfer_out', 200.00, NOW(), %s, FALSE, NOW()),
               (%s, %s, %s, %s, 'transfer_in', 200.00, NOW(), %s, FALSE, NOW())
        """,
        (tid, p_arch, p_active, grp, admin_id, tid, p_active, p_arch, grp, admin_id),
    )

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            today_iso = datetime.now(timezone.utc).date().isoformat()
            dash = (await client.get("/api/v1/stats/dashboard")).json()["data"]
            comp = (await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})).json()["data"]["cash_view"]
            failures = []
            if Decimal(str(comp["external_collections_net"])) != Decimal("300.00"):
                failures.append(f"comprehensive.external_collections_net={comp['external_collections_net']} (expected 300.00)")
            if Decimal(str(dash["total_received"])) != Decimal("300.00"):
                failures.append(f"dashboard.total_received={dash['total_received']} (expected 300.00)")
            assert not failures, f"R-013 (archived transfer) DEFECTS: {failures}"
        finally:
            await client.aclose()

    _run_async(_run())


def test_r013_closed_historical_period_immutable_vs_current_open_period(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r013_lock")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Period Lock P1", clinic_file_number=1)
    tx_id = _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("1000.00"), dt=datetime(2026, 5, 10, 10, 0))
    pay_id = _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("1000.00"), receipt_number=1, dt=datetime(2026, 5, 15, 10, 0))

    async def _run():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            svc = CommissionService(db, tid)
            await svc.create_policy(doctor_id=doc_id, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r013-lock")
            allocs = await svc.allocate_payment(pay_id, allocation_date=date(2026, 5, 15))
            assert len(allocs) == 1
            await svc.close_period("2026-05", closed_by_user_id=admin_id)
            # Reversal dated inside closed 2026-05 must post into open 2026-06, leaving 2026-05 intact.
            await svc.post_refund_or_reversal(
                treatment_id=tx_id,
                reversal_amount=Decimal("1000.00"),
                event_date=date(2026, 5, 20),
                original_allocation_id=allocs[0].id,
            )

    _run_async(_run())
    rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT posting_period, delta_amount FROM doctor_commission_postings WHERE tenant_id = %s ORDER BY id ASC",
        (tid,),
    )
    assert rows == [("2026-05", Decimal("300.00")), ("2026-06", Decimal("-300.00"))], (
        f"Closed historical period mutated or reversal misrouted: {rows}"
    )


# ---------------------------------------------------------------------------
# R-014: Accrual reporting exact Decimal 7940 + explicit unknown historical costs
# ---------------------------------------------------------------------------
def test_r014_accrual_reporting_exact_decimal_7940(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014a")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Accrual Patient", clinic_file_number=1)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, procedure="Bridge", cost=Decimal("10000.00"))
    lab_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab A', TRUE, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Composite', 'DIVISIBLE', 'g', 10, 500, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])
    batch_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'B1', '2028-01-01', 5.00, NOW()) RETURNING id", (tid, mat_id), fetch=True)[0][0])
    si_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 988.0000) RETURNING id", (tid, wh_id, batch_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, -12.0000, 5.00, FALSE, 'USAGE', NOW())", (tid, si_id))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'شراء: Composite', 5000.00, 'مخزن', CURRENT_DATE)", (tid,))
    order_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', NOW()) RETURNING id", (tid, pat_id, lab_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date) VALUES (%s, %s, %s, 800.00, NOW())", (tid, lab_id, order_id))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            acc = res.json()["data"]["accrual_view"]
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("7940.00"), (
                f"R-014 DEFECT: accrual_view.net_accrual_result={acc['net_accrual_result']} (expected exact Decimal 7940.00 = 10000 - 2000 lab - 60 COGS)"
            )
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014_unknown_historical_material_costs_explicit(pg15_env):
    """Legacy stock movement with is_legacy_unknown_ratio=TRUE & NULL snapshot must be surfaced explicitly."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014b")
    tid = clinic["tenant_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'LegacyResin', 'DIVISIBLE', 'g', 10, 0, 1, 1, FALSE) RETURNING id", (tid,), fetch=True)[0][0])
    batch_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'BL', '2028-01-01', 0.00, NOW()) RETURNING id", (tid, mat_id), fetch=True)[0][0])
    si_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 50.0000) RETURNING id", (tid, wh_id, batch_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, -5.0000, NULL, TRUE, 'USAGE', NOW())", (tid, si_id))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            acc = res.json()["data"]["accrual_view"]
            has_explicit_flag = any(
                k in acc for k in ("unknown_cost_count", "unknown_historical_costs", "legacy_unknown_cost_movements", "material_cost_completeness")
            )
            assert has_explicit_flag, (
                f"R-014 DEFECT: accrual_view does not explicitly disclose unknown historical material costs (keys={sorted(acc.keys())})"
            )
        finally:
            await client.aclose()

    _run_async(_run())
