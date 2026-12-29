"""Phase 1 R-001 / R-002 Identity Remediation PG15 Suite.

Runs on disposable PostgreSQL 15 + restricted NOBYPASSRLS application role +
real FastAPI + real cookie/CSRF auth (zero dependency_overrides, zero mocks).
Every test seeds fresh clinics with DB-generated IDs so execution is safe in
default, reverse, or single-test order.
"""

from __future__ import annotations

import asyncio
import csv
import io
import os
import sys
import uuid
from datetime import datetime, timezone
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
os.environ.setdefault("SECRET_KEY", "dentix-phase1-identity-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-Id1!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _v2_headers(csrf_token: str | None = None) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": f"id1-idem-{uuid.uuid4().hex[:16]}",
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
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
            cur.execute("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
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


def _seed_clinic(system_url: str, *, tag: str, with_doctor_only: bool = False) -> dict[str, Any]:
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
                ) VALUES (%s, 'active', 'business', TRUE, NOW() - INTERVAL '30 days', 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"ID1 Clinic {suffix}",),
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
                ) VALUES (%s, %s, %s, %s, 'ID1 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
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
                ) VALUES (%s, %s, %s, %s, 'ID1 Doctor', 'doctor', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tenant_id, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            rec_user = None
            if with_doctor_only:
                rec_user = f"rec_{suffix}"
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'ID1 Reception', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
                    RETURNING id
                    """,
                    (tenant_id, rec_user, f"{rec_user}@test.invalid", pw_hash),
                )
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doctor_id,
        "doctor_username": doc_user,
        "reception_username": rec_user,
    }


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    phone: str,
    clinic_file_number: int | None,
) -> int:
    from backend.utils.patient_search_normalization import (
        normalize_patient_name_for_search,
        patient_phone_search_hash,
    )

    norm_name = normalize_patient_name_for_search(name)
    phone_hash = patient_phone_search_hash(phone)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO patients (
            tenant_id, name, name_search_normalized, phone, phone_search_hash,
            clinic_file_number, is_deleted, version, created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, FALSE, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, norm_name, phone, phone_hash, clinic_file_number),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_treatment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    cost: Decimal,
) -> int:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
        VALUES (%s, %s, %s, 'Crown', %s, 0, %s, FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, cost, now),
        fetch=True,
    )
    return int(rows[0][0])


def _parse_csv(csv_text: str) -> list[dict[str, str]]:
    raw_rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
    header_idx = 0
    for idx, row in enumerate(raw_rows):
        if not row or all(not cell.strip() for cell in row):
            if idx + 1 < len(raw_rows):
                header_idx = idx + 1
                break
    headers = [c.strip() for c in raw_rows[header_idx]]
    parsed: list[dict[str, str]] = []
    for row in raw_rows[header_idx + 1 :]:
        if not row or all(not c.strip() for c in row):
            continue
        parsed.append({headers[i]: (row[i].strip() if i < len(row) else "") for i in range(len(headers))})
    return parsed


async def _login_client(username: str) -> tuple[httpx.AsyncClient, str]:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    res = await client.post("/api/v1/auth/token", data={"username": username, "password": SYNTH_PASSWORD})
    assert res.status_code == 200, res.text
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


def test_identity_tenant_isolation_and_rbac_on_report_and_csv(pg15_env):
    c1 = _seed_clinic(pg15_env["system_url"], tag="id1iso1", with_doctor_only=True)
    c2 = _seed_clinic(pg15_env["system_url"], tag="id1iso2")
    p1 = _seed_patient(pg15_env["system_url"], tenant_id=c1["tenant_id"], name="Clinic One File 200", phone="01010000200", clinic_file_number=200)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=c2["tenant_id"], name="Clinic Two File 200", phone="01020000200", clinic_file_number=200)
    _seed_treatment(pg15_env["system_url"], tenant_id=c1["tenant_id"], patient_id=p1, doctor_id=c1["doctor_id"], cost=Decimal("500.00"))
    _seed_treatment(pg15_env["system_url"], tenant_id=c2["tenant_id"], patient_id=p2, doctor_id=c2["doctor_id"], cost=Decimal("900.00"))

    async def _run():
        adm1, _ = await _login_client(c1["admin_username"])
        doc1, _ = await _login_client(c1["doctor_username"])
        rec1, _ = await _login_client(c1["reception_username"])
        try:
            for q in ("200", "٢٠٠", "۲۰۰", "#200"):
                rep = await adm1.get("/api/v1/accounting/patients-report", params={"file_number": q})
                assert rep.status_code == 200, rep.text
                body = rep.json()["data"]
                assert [r["patient_id"] for r in body["patients"]] == [p1]
                assert body["patients"][0]["clinic_file_number"] == 200
                assert body["total"] == 1
                assert Decimal(str(body["summary"]["total_outstanding"])) == Decimal("500.00")

                csv_res = await adm1.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"file_number": q, "locale": "en"})
                assert csv_res.status_code == 200, csv_res.text
                rows = _parse_csv(csv_res.text)
                assert len(rows) == 1
                assert rows[0]["Patient"] == "Clinic One File 200"
                assert rows[0]["File number"] == "200"
                assert Decimal(rows[0]["Current outstanding"]) == Decimal("500.00")

            # Cross-tenant patient_id returns zero rows
            cross = await adm1.get("/api/v1/accounting/patients-report", params={"patient_id": p2})
            assert cross.status_code == 200
            assert cross.json()["data"]["patients"] == []
            assert cross.json()["data"]["total"] == 0

            # Conflicting patient_id + file_number returns zero rows (never drops file_number)
            conflict = await adm1.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"patient_id": p2, "file_number": "200", "locale": "en"})
            assert conflict.status_code == 200
            assert _parse_csv(conflict.text) == []

            # RBAC: doctor lacks RECEIVABLE_READ / REPORT_EXPORT; receptionist lacks REPORT_EXPORT
            doc_rep = await doc1.get("/api/v1/accounting/patients-report", params={"file_number": "200"})
            assert doc_rep.status_code == 403
            rec_csv = await rec1.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"file_number": "200"})
            assert rec_csv.status_code == 403
        finally:
            await adm1.aclose()
            await doc1.aclose()
            await rec1.aclose()

    _run_async(_run())


def test_identity_offpage_pagination_single_digit_and_totals_before_paging(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="id1page")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    # Seed 25 active patients where target single-digit file=5 sorts off page 1 (limit=20).
    p_single = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Zeta Single Digit 5", phone="01055550005", clinic_file_number=5)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p_single, doctor_id=doc_id, cost=Decimal("350.00"))
    for i in range(1, 25):
        pid = _seed_patient(pg15_env["system_url"], tenant_id=tid, name=f"Alpha Patient {i:02d}", phone=f"01055551{i:03d}", clinic_file_number=100 + i)
        _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, cost=Decimal("100.00"))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            # Verify p_single is off page 1 (limit=20) while total and summary include all 25 patients (24*100 + 350 = 2750).
            p1 = await client.get("/api/v1/accounting/patients-report", params={"skip": 0, "limit": 20})
            assert p1.status_code == 200
            d1 = p1.json()["data"]
            assert d1["total"] == 25
            assert len(d1["patients"]) == 20
            assert p_single not in [r["patient_id"] for r in d1["patients"]]
            assert Decimal(str(d1["summary"]["total_outstanding"])) == Decimal("2750.00")

            # Filtering by single-digit file=5 (ASCII, Arabic, Persian, #5) finds off-page row & scopes total/summary BEFORE paging.
            for q in ("5", "٥", "۵", "#5"):
                f_res = await client.get("/api/v1/accounting/patients-report", params={"file_number": q, "skip": 0, "limit": 20, "outstanding_only": True})
                assert f_res.status_code == 200, f_res.text
                fd = f_res.json()["data"]
                assert fd["total"] == 1
                assert [r["patient_id"] for r in fd["patients"]] == [p_single]
                assert Decimal(str(fd["summary"]["total_outstanding"])) == Decimal("350.00")

            # Legitimate internal patient_id filter remains preserved.
            by_pid = await client.get("/api/v1/accounting/patients-report", params={"patient_id": p_single})
            assert by_pid.status_code == 200
            assert [r["patient_id"] for r in by_pid.json()["data"]["patients"]] == [p_single]
        finally:
            await client.aclose()

    _run_async(_run())


@pytest.mark.parametrize("bad_value", ["abc", "0", "-5", "", "   ", "9999999999999", "#abc"])
def test_identity_invalid_explicit_file_number_never_broadens(pg15_env, bad_value):
    clinic = _seed_clinic(pg15_env["system_url"], tag="id1bad")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pid = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Existing Balance", phone="01077770001", clinic_file_number=10)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, cost=Decimal("400.00"))

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            rep = await client.get("/api/v1/accounting/patients-report", params={"file_number": bad_value})
            assert rep.status_code == 400, f"file_number={bad_value!r} expected 400, got {rep.status_code}: {rep.text}"

            csv_res = await client.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"file_number": bad_value})
            assert csv_res.status_code == 400, f"CSV file_number={bad_value!r} expected 400, got {csv_res.status_code}: {csv_res.text}"

            pay_res = await client.get("/api/v1/payments", params={"file_number": bad_value})
            assert pay_res.status_code == 400, f"payments file_number={bad_value!r} expected 400, got {pay_res.status_code}: {pay_res.text}"

            # Valid non-existent file returns empty 200 (never PK fallback).
            miss = await client.get("/api/v1/accounting/patients-report", params={"file_number": "99999"})
            assert miss.status_code == 200
            assert miss.json()["data"]["patients"] == []
            assert miss.json()["data"]["total"] == 0
            assert Decimal(str(miss.json()["data"]["summary"]["total_outstanding"])) == Decimal("0")
        finally:
            await client.aclose()

    _run_async(_run())


def test_identity_unassigned_patient_no_pk_fallback_searchable_and_payable(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="id1unass")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    unass_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Mona Khaled Unassigned",
        phone="01088887777",
        clinic_file_number=None,
    )
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=unass_id, doctor_id=doc_id, cost=Decimal("500.00"))

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Searching file_number=<unassigned_id> must NOT match internal PK!
            by_pk_as_file = await client.get("/api/v1/accounting/patients-report", params={"file_number": str(unass_id)})
            assert by_pk_as_file.status_code == 200
            assert by_pk_as_file.json()["data"]["patients"] == []

            # Searchable by name and normalized phone (local, +20, Arabic-Indic).
            for q in ("Mona Khaled Unassigned", "01088887777", "+201088887777", "٠١٠٨٨٨٨٧٧٧٧"):
                res = await client.get("/api/v1/accounting/patients-report", params={"search": q})
                assert res.status_code == 200, (q, res.text)
                rows = res.json()["data"]["patients"]
                assert [r["patient_id"] for r in rows] == [unass_id], (q, rows)
                assert rows[0]["clinic_file_number"] is None

            # Payment rejecting internal PK as expected_clinic_file_number (409, zero rows).
            bad_pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": unass_id, "expected_clinic_file_number": unass_id, "amount": 50},
            )
            assert bad_pay.status_code == 409, bad_pay.text

            # Payment with explicit "unassigned" succeeds; clinic_file_number remains NULL.
            ok_pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": unass_id, "expected_clinic_file_number": "unassigned", "amount": 50},
            )
            assert ok_pay.status_code in (200, 201), ok_pay.text

            # CSV export never substitutes internal id in File number column.
            csv_res = await client.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"search": "Mona Khaled Unassigned", "locale": "en"})
            assert csv_res.status_code == 200
            csv_rows = _parse_csv(csv_res.text)
            assert len(csv_rows) == 1
            assert csv_rows[0]["File number"] == ""
            assert Decimal(csv_rows[0]["Current outstanding"]) == Decimal("450.00")
        finally:
            await client.aclose()

    _run_async(_run())
    db_file = _restricted_read(
        pg15_env["app_url"], tid, "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s", (tid, unass_id)
    )
    assert db_file == [(None,)]
    db_pays = _restricted_read(
        pg15_env["app_url"], tid, "SELECT patient_id, amount FROM payments WHERE tenant_id = %s", (tid,)
    )
    assert db_pays == [(unass_id, Decimal("50.00"))]


def test_identity_ai_duplicate_candidates_assigned_unassigned_and_isolated(pg15_env):
    c1 = _seed_clinic(pg15_env["system_url"], tag="id1ai1")
    c2 = _seed_clinic(pg15_env["system_url"], tag="id1ai2")
    p_assigned = _seed_patient(pg15_env["system_url"], tenant_id=c1["tenant_id"], name="Dup Assigned", phone="01033330001", clinic_file_number=77)
    p_unassigned = _seed_patient(pg15_env["system_url"], tenant_id=c1["tenant_id"], name="Dup Unassigned", phone="01033330002", clinic_file_number=None)
    _seed_patient(pg15_env["system_url"], tenant_id=c2["tenant_id"], name="Dup Assigned", phone="01033330001", clinic_file_number=99)

    async def _run():
        from backend import models
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.assistant_actions_service import find_authorized_patient_duplicate_candidates

        async with AsyncSessionLocal(context=RlsContext(tenant_id=c1["tenant_id"])) as db:
            admin = await db.get(models.User, c1["admin_id"])

            cands_a, _ = await find_authorized_patient_duplicate_candidates(
                db, current_user=admin, tenant_id=c1["tenant_id"], patient_name="Dup Assigned", phone="01033330001"
            )
            assert len(cands_a) == 1
            assert cands_a[0]["id"] == p_assigned
            assert cands_a[0]["clinic_file_number"] == 77
            assert cands_a[0]["file_number"] == 77

            cands_u, _ = await find_authorized_patient_duplicate_candidates(
                db, current_user=admin, tenant_id=c1["tenant_id"], patient_name="Dup Unassigned", phone="01033330002"
            )
            assert len(cands_u) == 1
            assert cands_u[0]["id"] == p_unassigned
            assert cands_u[0]["clinic_file_number"] is None
            assert cands_u[0]["file_number"] is None

    _run_async(_run())
