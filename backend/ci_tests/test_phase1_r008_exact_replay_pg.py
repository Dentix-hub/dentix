"""Phase 1 §M.4 (R-008) Exact Financial Replay PG15 Regression Suite.

Covers all 12 HTTP v2 financial routes + AI gateway workflow + AI confirmed
payment action + subscription payment replay, plus handler inventory
completeness, malformed refs, wrong targets, partial transfers, historical
post-void/post-reversal/post-cancel replays, tenant isolation, current RBAC,
patient visibility, actor scoping, and zero duplicate writes.

Runs against disposable PostgreSQL 15 + restricted NOBYPASSRLS application
role + real FastAPI/auth/CSRF (zero dependency_overrides, zero mocked business
responses).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r008-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R008!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None

EXPECTED_RESERVE_OR_REPLAY_SITES = {
    "backend/routers/accounting.py:salary.create",
    "backend/routers/accounting.py:salary.reverse",
    "backend/routers/expenses.py:expense.create",
    "backend/routers/installments.py:installment.allocate",
    "backend/routers/installments.py:installment.collect",
    "backend/routers/installments.py:installment.plan.create",
    "backend/routers/laboratories.py:lab_payment.create",
    "backend/routers/patient_adjustments.py:adjustment.discount",
    "backend/routers/patient_adjustments.py:adjustment.refund",
    "backend/routers/patient_adjustments.py:adjustment.transfer",
    "backend/routers/payments.py:payment.allocate",
    "backend/routers/payments.py:payment.create",
    "backend/routers/payments.py:payment.void",
    "backend/services/ai_gateway_workflow.py:ai_payment_draft.confirm",
}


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
    restore_epoch: int = 0,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key or f"r008-idem-{uuid.uuid4().hex[:16]}",
        "X-Tenant-Restore-Epoch": str(restore_epoch),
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

    return {"app_url": sync_app, "system_url": sync_sys}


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


def _set_intent_result_ref(
    system_url: str,
    *,
    tenant_id: int,
    idempotency_key: str,
    result_ref: Any,
) -> None:
    raw = None if result_ref is None else json.dumps(result_ref)
    _system_exec(
        system_url,
        """
        UPDATE financial_intents
        SET result_ref = %s::json
        WHERE tenant_id = %s AND idempotency_key = %s
        """,
        (raw, tenant_id, idempotency_key),
    )


def _assert_reconciliation_409(
    resp: httpx.Response,
    *,
    label: str,
    forbidden_ids: list[Any] | None = None,
) -> None:
    assert resp.status_code == 409, (
        f"[{label}] expected HTTP 409 reconciliation error, got {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    detail = body.get("detail")
    assert isinstance(detail, dict), f"[{label}] expected structured dict detail, got {body}"
    assert detail.get("code") == "financial_intent_reconciliation_required", (
        f"[{label}] unexpected code: {detail}"
    )
    assert detail.get("reconciliation_required") is True, (
        f"[{label}] missing reconciliation_required=True: {detail}"
    )
    serialized = json.dumps(body)
    for fid in forbidden_ids or []:
        if fid is not None:
            # Ensure no unrelated/other-tenant ID is leaked in data or detail message
            assert body.get("data") is None, f"[{label}] must not return data on 409: {body}"
            assert str(fid) not in str(detail.get("message", "")), (
                f"[{label}] leaked forbidden id {fid} in {serialized}"
            )


def _seed_clinic(
    system_url: str,
    *,
    tag: str,
    installments_enabled: bool = False,
    with_second_admin: bool = False,
    with_doctor_delegated_payments: bool = False,
) -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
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
                ) VALUES (%s, 'active', 'business', TRUE, NOW() - INTERVAL '90 days', 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"R008 Clinic {suffix}",),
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
                ) VALUES (%s, %s, %s, %s, 'R008 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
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
                ) VALUES (%s, %s, %s, %s, 'R008 Doctor', 'doctor', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 30, 5000, 0)
                RETURNING id
                """,
                (tenant_id, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            if with_doctor_delegated_payments:
                cur.execute(
                    """
                    UPDATE users
                    SET permissions = '{"version": 2, "modules": {"finance": "write", "patients": "write"}}'
                    WHERE tenant_id = %s AND id = %s
                    """,
                    (tenant_id, doctor_id),
                )

            staff_user = f"rec_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R008 Staff', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 5000, 0)
                RETURNING id
                """,
                (tenant_id, staff_user, f"{staff_user}@test.invalid", pw_hash),
            )
            staff_id = int(cur.fetchone()[0])

            second_admin_id = None
            second_admin_username = None
            if with_second_admin:
                second_admin_username = f"adm2_{suffix}"
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'R008 Admin2', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                    RETURNING id
                    """,
                    (tenant_id, second_admin_username, f"{second_admin_username}@test.invalid", pw_hash),
                )
                second_admin_id = int(cur.fetchone()[0])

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
        "staff_id": staff_id,
        "second_admin_id": second_admin_id,
        "second_admin_username": second_admin_username,
    }


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    clinic_file_number: int,
    assigned_doctor_id: int | None = None,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
        VALUES (%s, %s, '01000000008', %s, %s, FALSE, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, clinic_file_number, assigned_doctor_id),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_treatment(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    cost: Decimal = Decimal("2000.00"),
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
        VALUES (%s, %s, %s, 'Crown', %s, 0, NOW(), 'Completed', FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, cost),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_payment_raw(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    doctor_id: int,
    amount: Decimal,
    receipt_number: int,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
        VALUES (%s, %s, %s, %s, NOW(), %s, FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, amount, receipt_number),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_lab(system_url: str, *, tenant_id: int, name: str) -> int:
    rows = _system_exec(
        system_url,
        "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, %s, TRUE, NOW()) RETURNING id",
        (tenant_id, name),
        fetch=True,
    )
    return int(rows[0][0])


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


async def _login_client(username: str) -> tuple[httpx.AsyncClient, str]:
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


# ---------------------------------------------------------------------------
# 1. Handler inventory completeness (all 14 reserve_or_replay call sites)
# ---------------------------------------------------------------------------
def test_r008_financial_intent_handler_inventory_complete():
    found: set[str] = set()
    op_re = re.compile(r'operation\s*=\s*"([^"]+)"')
    for base in (PROJECT_ROOT / "backend" / "routers", PROJECT_ROOT / "backend" / "services"):
        for py in sorted(base.rglob("*.py")):
            if "test" in py.name:
                continue
            text = py.read_text(encoding="utf-8")
            idx = 0
            while True:
                pos = text.find("FinancialIntentService.reserve_or_replay(", idx)
                if pos == -1:
                    break
                snippet = text[pos : pos + 500]
                m = op_re.search(snippet)
                assert m, f"Could not parse operation= in {py} at offset {pos}"
                rel = py.relative_to(PROJECT_ROOT).as_posix()
                found.add(f"{rel}:{m.group(1)}")
                idx = pos + 1

    assert found == EXPECTED_RESERVE_OR_REPLAY_SITES, (
        f"Unaccounted or missing FinancialIntentService.reserve_or_replay sites:\n"
        f"  extra={sorted(found - EXPECTED_RESERVE_OR_REPLAY_SITES)}\n"
        f"  missing={sorted(EXPECTED_RESERVE_OR_REPLAY_SITES - found)}"
    )


# ---------------------------------------------------------------------------
# 2. payment.create & payment.void
# ---------------------------------------------------------------------------
def test_r008_payment_create_and_void_exact_replay(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="pay1")
    c2 = _seed_clinic(sys_url, tag="pay2")
    tid1, doc1 = c1["tenant_id"], c1["doctor_id"]
    tid2, doc2 = c2["tenant_id"], c2["doctor_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid1, name="Pay P1", clinic_file_number=801, assigned_doctor_id=doc1)
    p1_other = _seed_patient(sys_url, tenant_id=tid1, name="Pay P1b", clinic_file_number=802, assigned_doctor_id=doc1)
    p2 = _seed_patient(sys_url, tenant_id=tid2, name="Pay P2", clinic_file_number=801, assigned_doctor_id=doc2)
    _seed_treatment(sys_url, tenant_id=tid1, patient_id=p1, doctor_id=doc1, cost=Decimal("1000.00"))
    _seed_treatment(sys_url, tenant_id=tid1, patient_id=p1_other, doctor_id=doc1, cost=Decimal("1000.00"))
    other_tenant_pay = _seed_payment_raw(sys_url, tenant_id=tid2, patient_id=p2, doctor_id=doc2, amount=Decimal("999.00"), receipt_number=1)

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k1 = f"r008-pc1-{uuid.uuid4().hex[:8]}"
            payload1 = {"patient_id": p1, "expected_clinic_file_number": 801, "amount": 100}
            r1 = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert r1.status_code == 200, r1.text
            pay1 = r1.json()["data"]
            pay1_id = pay1["id"]

            # Valid unrelated payment on same patient + another patient payment
            r2 = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 801, "amount": 250},
            )
            assert r2.status_code == 200, r2.text
            pay2_id = r2.json()["data"]["id"]

            r_other_pat = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1_other, "expected_clinic_file_number": 802, "amount": 300},
            )
            assert r_other_pat.status_code == 200, r_other_pat.text
            other_pat_pay_id = r_other_pat.json()["data"]["id"]

            before_allocs = _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid1,))[0][0]
            before_comm = _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM doctor_commission_postings WHERE tenant_id = %s", (tid1,))[0][0]

            # Valid replay returns exact pay1 with zero extra writes
            rep_ok = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_ok.status_code == 200, rep_ok.text
            assert rep_ok.json()["data"]["id"] == pay1_id
            assert rep_ok.json()["data"]["receipt_number"] == pay1["receipt_number"]
            assert Decimal(str(rep_ok.json()["data"]["amount"])) == Decimal("100.00")
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid1,))[0][0] == 3
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id = %s", (tid1,))[0][0] == before_allocs
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM doctor_commission_postings WHERE tenant_id = %s", (tid1,))[0][0] == before_comm

            # Void pay1 -> create replay STILL returns exact voided pay1; void replay returns exact voided pay1
            k_void = f"r008-pv1-{uuid.uuid4().hex[:8]}"
            v1 = await client.post(f"/api/v1/payments/{pay1_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "mistake"})
            assert v1.status_code == 200, v1.text
            assert v1.json()["data"]["is_voided"] is True

            rep_after_void = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_after_void.status_code == 200, rep_after_void.text
            assert rep_after_void.json()["data"]["id"] == pay1_id
            assert rep_after_void.json()["data"]["is_voided"] is True
            assert rep_after_void.json()["data"]["receipt_number"] == pay1["receipt_number"]

            rep_void_ok = await client.post(f"/api/v1/payments/{pay1_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "mistake"})
            assert rep_void_ok.status_code == 200, rep_void_ok.text
            assert rep_void_ok.json()["data"]["id"] == pay1_id
            assert rep_void_ok.json()["data"]["is_voided"] is True

            # Positive legacy minimal ref replay (after void) still succeeds
            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k1, result_ref={"payment_id": pay1_id})
            rep_legacy = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_legacy.status_code == 200 and rep_legacy.json()["data"]["id"] == pay1_id

            # Same amount (100), DIFFERENT receipt number -> swapped payment_id with original receipt_number MUST 409
            r_same_amt = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 801, "amount": 100},
            )
            assert r_same_amt.status_code == 200, r_same_amt.text
            same_amt_pay_id = r_same_amt.json()["data"]["id"]
            assert r_same_amt.json()["data"]["receipt_number"] != pay1["receipt_number"]
            _set_intent_result_ref(
                sys_url,
                tenant_id=tid1,
                idempotency_key=k1,
                result_ref={
                    "payment_id": same_amt_pay_id,
                    "patient_id": p1,
                    "amount": "100.00",
                    "receipt_number": pay1["receipt_number"],
                },
            )
            r_diff_rcpt = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            _assert_reconciliation_409(r_diff_rcpt, label="payment.create same amount diff receipt", forbidden_ids=[same_amt_pay_id])

            # Malformed, nonfinite, out-of-range, conflicting, and swapped-ID refs on payment.create
            for bad_ref in [
                {"payment_id": pay2_id, "patient_id": p1, "amount": "100.00", "receipt_number": pay1["receipt_number"]},
                {"payment_id": pay2_id, "patient_id": p1},
                {"payment_id": pay1_id, "receipt_number": 99999999999999999999},
                {"payment_id": pay1_id, "receipt_number": True},
                {"payment_id": pay1_id, "receipt_number": "1"},
                {"payment_id": 99999999999999999999},
                {"payment_id": pay1_id, "amount": "NaN"},
                {"payment_id": pay1_id, "amount": "Infinity"},
                {"payment_id": pay1_id, "amount": "-100.00"},
                {"payment_id": pay1_id, "amount": "1e999999"},
                {"payment_id": pay1_id, "amount": "9999999999999.99"},
                {"payment_id": pay1_id, "amount": "100.001"},
                {"payment_id": pay1_id, "amount": True},
                {"payment_id": pay1_id, "amount": "100 EGP"},
                {"payment_id": pay1_id, "amount": "250.00"},
                None,
                {},
                ["bad"],
                {"payment_id": "1"},
                {"payment_id": True},
                {"payment_id": 0},
                {"payment_id": other_pat_pay_id},
                {"payment_id": other_tenant_pay},
                {"payment_id": pay1_id, "patient_id": p1_other},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k1, result_ref=bad_ref)
                r_bad = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
                _assert_reconciliation_409(r_bad, label=f"payment.create ref={bad_ref}", forbidden_ids=[pay2_id, other_pat_pay_id, other_tenant_pay, same_amt_pay_id])

            # Malformed refs, wrong id, bad is_voided type/value, and un-voided row on payment.void
            for bad_ref in [
                None,
                {},
                {"payment_id": True},
                {"payment_id": pay2_id},
                {"payment_id": other_tenant_pay},
                {"payment_id": pay1_id, "is_voided": False},
                {"payment_id": pay1_id, "is_voided": "true"},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_void, result_ref=bad_ref)
                r_bad_v = await client.post(f"/api/v1/payments/{pay1_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "mistake"})
                _assert_reconciliation_409(r_bad_v, label=f"payment.void ref={bad_ref}", forbidden_ids=[pay2_id, other_tenant_pay])

            # Restore original valid refs, flip is_voided=False on pay1 -> payment.void replay must reject 409
            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_void, result_ref={"payment_id": pay1_id, "is_voided": True})
            _system_exec(sys_url, "UPDATE payments SET is_voided = FALSE WHERE tenant_id = %s AND id = %s", (tid1, pay1_id))
            r_unvoided = await client.post(f"/api/v1/payments/{pay1_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "mistake"})
            _assert_reconciliation_409(r_unvoided, label="payment.void unvoided row")

            # Missing original pay1 while pay2 remains valid
            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k1, result_ref={"payment_id": pay1_id, "patient_id": p1})
            _delete_payment_cascade(sys_url, tenant_id=tid1, payment_id=pay1_id)
            r_miss_c = await client.post("/api/v1/payments", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            _assert_reconciliation_409(r_miss_c, label="payment.create missing", forbidden_ids=[pay2_id])
            r_miss_v = await client.post(f"/api/v1/payments/{pay1_id}/void", headers=_v2_headers(k_void, csrf_token=csrf), json={"reason": "mistake"})
            _assert_reconciliation_409(r_miss_v, label="payment.void missing", forbidden_ids=[pay2_id])

            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid1,))[0][0] == 3
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 3. adjustment.discount, adjustment.refund, adjustment.transfer
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("adj_kind,adj_type,other_kind", [
    ("discount", "general_discount", "refund"),
    ("refund", "refund", "discount"),
])
def test_r008_adjustment_exact_replay(pg15_env, adj_kind, adj_type, other_kind):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag=f"adj_{adj_kind[:3]}")
    tid, doc = c1["tenant_id"], c1["doctor_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="Adj P1", clinic_file_number=811, assigned_doctor_id=doc)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="Adj P2", clinic_file_number=812, assigned_doctor_id=doc)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, cost=Decimal("3000.00"))
    _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, amount=Decimal("2000.00"), receipt_number=1)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p2, doctor_id=doc, cost=Decimal("3000.00"))
    _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p2, doctor_id=doc, amount=Decimal("2000.00"), receipt_number=2)

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k1 = f"r008-{adj_kind}-{uuid.uuid4().hex[:8]}"
            payload1 = {"patient_id": p1, "expected_clinic_file_number": 811, "amount": 100}
            r1 = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert r1.status_code == 200, r1.text
            adj1_id = r1.json()["data"]["id"]

            r2 = await client.post(
                f"/api/v1/patient-adjustments/{adj_kind}",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 811, "amount": 250},
            )
            assert r2.status_code == 200, r2.text
            adj2_id = r2.json()["data"]["id"]

            r_other_type = await client.post(
                f"/api/v1/patient-adjustments/{other_kind}",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 811, "amount": 120},
            )
            assert r_other_type.status_code == 200, r_other_type.text
            other_type_id = r_other_type.json()["data"]["id"]

            r_other_pat = await client.post(
                f"/api/v1/patient-adjustments/{adj_kind}",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p2, "expected_clinic_file_number": 812, "amount": 130},
            )
            assert r_other_pat.status_code == 200, r_other_pat.text
            other_pat_id = r_other_pat.json()["data"]["id"]

            # Valid replay returns exact adj1
            rep_ok = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_ok.status_code == 200, rep_ok.text
            assert rep_ok.json()["data"]["id"] == adj1_id
            assert rep_ok.json()["data"]["adjustment_type"] == adj_type
            assert float(rep_ok.json()["data"]["amount"]) == 100.0
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0] == 4

            # Void adj1 -> replay STILL returns exact voided adj1
            v1 = await client.delete(f"/api/v1/patient-adjustments/{adj1_id}", headers={"X-CSRF-Token": csrf})
            assert v1.status_code == 200, v1.text
            rep_void = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_void.status_code == 200, rep_void.text
            assert rep_void.json()["data"]["id"] == adj1_id
            assert rep_void.json()["data"]["is_voided"] is True

            # Positive legacy minimal ref replay (after void) still succeeds
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"adjustment_id": adj1_id})
            rep_legacy = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_legacy.status_code == 200 and rep_legacy.json()["data"]["id"] == adj1_id

            # Swapped-ID (full & legacy), malformed, nonfinite, conflicting, wrong-type, wrong-patient refs -> 409
            for bad_ref in [
                {"adjustment_id": adj2_id, "patient_id": p1, "amount": "100.00"},
                {"adjustment_id": adj2_id, "patient_id": p1},
                {"adjustment_id": adj1_id, "amount": "250.00"},
                {"adjustment_id": adj1_id, "amount": "NaN"},
                {"adjustment_id": adj1_id, "amount": "Infinity"},
                {"adjustment_id": adj1_id, "amount": "-100.00"},
                {"adjustment_id": adj1_id, "amount": "100.001"},
                {"adjustment_id": 99999999999999999999},
                None,
                {},
                {"adjustment_id": "bad"},
                {"adjustment_id": True},
                {"adjustment_id": other_type_id},
                {"adjustment_id": other_pat_id},
                {"adjustment_id": adj1_id, "patient_id": p2},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref=bad_ref)
                r_bad = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
                _assert_reconciliation_409(r_bad, label=f"{adj_kind} ref={bad_ref}", forbidden_ids=[adj2_id, other_type_id, other_pat_id])

            # Delete original adj1 while adj2 stays valid -> 409
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"adjustment_id": adj1_id, "patient_id": p1})
            _system_exec(sys_url, "DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND id = %s", (tid, adj1_id))
            r_miss = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            _assert_reconciliation_409(r_miss, label=f"{adj_kind} missing", forbidden_ids=[adj2_id])
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0] == 3
        finally:
            await client.aclose()

    _run_async(_run())


def test_r008_transfer_exact_replay_and_partial_leg_detection(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="xfer")
    tid, doc = c1["tenant_id"], c1["doctor_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="Xfer Src", clinic_file_number=821, assigned_doctor_id=doc)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="Xfer Dst", clinic_file_number=822, assigned_doctor_id=doc)
    p3 = _seed_patient(sys_url, tenant_id=tid, name="Xfer Other", clinic_file_number=823, assigned_doctor_id=doc)
    _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, amount=Decimal("1000.00"), receipt_number=1)

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k1 = f"r008-xfer1-{uuid.uuid4().hex[:8]}"
            payload1 = {
                "source_patient_id": p1,
                "source_expected_clinic_file_number": 821,
                "destination_patient_id": p2,
                "destination_expected_clinic_file_number": 822,
                "amount": 100,
            }
            r1 = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert r1.status_code == 200, r1.text
            g1_legs = r1.json()["data"]
            assert len(g1_legs) == 2
            g1 = g1_legs[0]["transfer_group_id"]
            g1_ids = [leg["id"] for leg in g1_legs]
            g1_in_id = next(leg["id"] for leg in g1_legs if leg["adjustment_type"] == "transfer_in")

            # Second valid transfer g2 + transfer to different destination g3
            r2 = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={**payload1, "amount": 50},
            )
            assert r2.status_code == 200, r2.text
            g2 = r2.json()["data"][0]["transfer_group_id"]

            r3 = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={**payload1, "destination_patient_id": p3, "destination_expected_clinic_file_number": 823, "amount": 40},
            )
            assert r3.status_code == 200, r3.text
            g3 = r3.json()["data"][0]["transfer_group_id"]

            # Valid replay returns exact 2 legs of g1
            rep_ok = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_ok.status_code == 200, rep_ok.text
            assert [leg["id"] for leg in rep_ok.json()["data"]] == sorted(g1_ids)
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0] == 6

            # Void g1 -> replay STILL returns both voided legs
            v1 = await client.delete(f"/api/v1/patient-adjustments/{g1_ids[0]}", headers={"X-CSRF-Token": csrf})
            assert v1.status_code == 200, v1.text
            rep_void = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_void.status_code == 200, rep_void.text
            assert len(rep_void.json()["data"]) == 2
            assert all(leg["is_voided"] is True for leg in rep_void.json()["data"])

            # Positive legacy minimal ref replay (after void) still succeeds
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"transfer_group_id": g1})
            rep_legacy = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            assert rep_legacy.status_code == 200 and [leg["id"] for leg in rep_legacy.json()["data"]] == sorted(g1_ids)

            # Swapped-group (full & legacy, same participants 50 vs 100), malformed refs & wrong participants -> 409
            for bad_ref in [
                {"transfer_group_id": g2, "amount": "100.00"},
                {"transfer_group_id": g2},
                {"transfer_group_id": g1, "amount": "50.00"},
                None,
                {},
                {"transfer_group_id": ""},
                {"transfer_group_id": 123},
                {"transfer_group_id": g3},
                {"transfer_group_id": g1, "adjustment_ids": [g1_ids[0]]},
                {"transfer_group_id": g1, "adjustment_ids": [g1_ids[0], g1_ids[0]]},
                {"transfer_group_id": g1, "adjustment_ids": [True, g1_ids[1]]},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref=bad_ref)
                r_bad = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
                _assert_reconciliation_409(r_bad, label=f"transfer ref={bad_ref}", forbidden_ids=[g2, g3])

            # Partial leg deletion: delete ONLY transfer_in leg -> 409 (never 200 [1 leg])
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"transfer_group_id": g1, "adjustment_ids": g1_ids})
            _system_exec(sys_url, "DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND id = %s", (tid, g1_in_id))
            r_partial = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            _assert_reconciliation_409(r_partial, label="transfer partial leg missing", forbidden_ids=[g2])

            # Full deletion while g2 remains -> 409 (never 200 [])
            _system_exec(sys_url, "DELETE FROM patient_account_adjustments WHERE tenant_id = %s AND transfer_group_id = %s", (tid, g1))
            r_miss = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k1, csrf_token=csrf), json=payload1)
            _assert_reconciliation_409(r_miss, label="transfer missing", forbidden_ids=[g2])
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,))[0][0] == 4
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 4. expense.create & lab_payment.create
# ---------------------------------------------------------------------------
def test_r008_expense_and_lab_payment_exact_replay(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="explab1")
    c2 = _seed_clinic(sys_url, tag="explab2")
    tid1, tid2 = c1["tenant_id"], c2["tenant_id"]
    lab1 = _seed_lab(sys_url, tenant_id=tid1, name="Lab 1")
    lab2 = _seed_lab(sys_url, tenant_id=tid1, name="Lab 2")
    other_exp = int(
        _system_exec(
            sys_url,
            "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'T2 Exp', 99, 'Supplies', NOW()) RETURNING id",
            (tid2,),
            fetch=True,
        )[0][0]
    )

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k_exp = f"r008-exp-{uuid.uuid4().hex[:8]}"
            exp_payload = {"item_name": "Paper", "cost": 75, "category": "Supplies", "date": date.today().isoformat()}
            e1 = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
            assert e1.status_code == 200, e1.text
            exp1_id = e1.json()["data"]["id"]
            e2 = await client.post("/api/v1/expenses", headers=_v2_headers(csrf_token=csrf), json={**exp_payload, "cost": 120})
            assert e2.status_code == 200, e2.text
            exp2_id = e2.json()["data"]["id"]

            rep_e_ok = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
            assert rep_e_ok.status_code == 200, rep_e_ok.text
            assert rep_e_ok.json()["data"]["id"] == exp1_id
            assert rep_e_ok.json()["data"]["source"] == "manual_expense"
            assert rep_e_ok.json()["data"]["provenance"]["source_id"] == exp1_id

            # Positive legacy minimal ref replay
            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_exp, result_ref={"expense_id": exp1_id})
            rep_e_leg = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
            assert rep_e_leg.status_code == 200 and rep_e_leg.json()["data"]["id"] == exp1_id

            for bad_ref in [
                {"expense_id": exp2_id, "cost": "75"},
                {"expense_id": exp2_id},
                {"expense_id": exp1_id, "cost": "120"},
                {"expense_id": 99999999999999999999},
                None,
                {},
                {"expense_id": "1"},
                {"expense_id": True},
                {"expense_id": other_exp},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_exp, result_ref=bad_ref)
                r_bad = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
                _assert_reconciliation_409(r_bad, label=f"expense ref={bad_ref}", forbidden_ids=[exp2_id, other_exp])

            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_exp, result_ref={"expense_id": exp1_id})
            _system_exec(sys_url, "DELETE FROM expenses WHERE tenant_id = %s AND id = %s", (tid1, exp1_id))
            r_exp_miss = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_payload)
            _assert_reconciliation_409(r_exp_miss, label="expense missing", forbidden_ids=[exp2_id])
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM expenses WHERE tenant_id = %s", (tid1,))[0][0] == 1

            # lab_payment.create
            k_lab = f"r008-lab-{uuid.uuid4().hex[:8]}"
            lab_payload = {"amount": 120, "date": "2026-12-27T10:00:00"}
            l1 = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
            assert l1.status_code == 200, l1.text
            lp1_id = l1.json()["data"]["id"]
            l2 = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(csrf_token=csrf), json={"amount": 200, "date": "2026-12-27T11:00:00"})
            assert l2.status_code == 200, l2.text
            lp2_id = l2.json()["data"]["id"]
            l3 = await client.post(f"/api/v1/laboratories/{lab2}/payments", headers=_v2_headers(csrf_token=csrf), json={"amount": 150, "date": "2026-12-27T12:00:00"})
            assert l3.status_code == 200, l3.text
            lp3_id = l3.json()["data"]["id"]

            rep_l_ok = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
            assert rep_l_ok.status_code == 200, rep_l_ok.text
            assert rep_l_ok.json()["data"]["id"] == lp1_id
            assert rep_l_ok.json()["data"]["laboratory_id"] == lab1

            # Positive control: allocating lp1 to a lab order mutates lab_order_id, replay MUST still return 200
            pat_lab = _seed_patient(sys_url, tenant_id=tid1, name="Lab Pat", clinic_file_number=831)
            order_id = int(
                _system_exec(
                    sys_url,
                    """
                    INSERT INTO lab_orders (tenant_id, laboratory_id, patient_id, work_type, cost, price_to_patient, supplier_credit_amount, status, revision_count, order_date)
                    VALUES (%s, %s, %s, 'Crown', 500, 500, 0, 'completed', 0, NOW()) RETURNING id
                    """,
                    (tid1, lab1, pat_lab),
                    fetch=True,
                )[0][0]
            )
            alloc_lp = await client.post(
                f"/api/v1/laboratories/{lab1}/payments/{lp1_id}/allocate",
                headers={"X-CSRF-Token": csrf},
                json={"lab_order_id": order_id},
            )
            assert alloc_lp.status_code == 200, alloc_lp.text
            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_lab, result_ref={"lab_payment_id": lp1_id})
            rep_l_alloc = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
            assert rep_l_alloc.status_code == 200 and rep_l_alloc.json()["data"]["id"] == lp1_id

            for bad_ref in [
                {"lab_payment_id": lp2_id, "laboratory_id": lab1, "amount": "120.00"},
                {"lab_payment_id": lp2_id, "laboratory_id": lab1},
                {"lab_payment_id": lp1_id, "amount": "200.00"},
                {"lab_payment_id": 99999999999999999999},
                None,
                {},
                {"lab_payment_id": "1"},
                {"lab_payment_id": False},
                {"lab_payment_id": lp3_id},
                {"lab_payment_id": lp1_id, "laboratory_id": lab2},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_lab, result_ref=bad_ref)
                r_bad = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
                _assert_reconciliation_409(r_bad, label=f"lab_payment ref={bad_ref}", forbidden_ids=[lp2_id, lp3_id])

            _set_intent_result_ref(sys_url, tenant_id=tid1, idempotency_key=k_lab, result_ref={"lab_payment_id": lp1_id, "laboratory_id": lab1})
            _system_exec(sys_url, "DELETE FROM lab_payments WHERE tenant_id = %s AND id = %s", (tid1, lp1_id))
            r_lab_miss = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab, csrf_token=csrf), json=lab_payload)
            _assert_reconciliation_409(r_lab_miss, label="lab_payment missing", forbidden_ids=[lp2_id, lp3_id])
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s", (tid1,))[0][0] == 2
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 5. salary.create & salary.reverse
# ---------------------------------------------------------------------------
def test_r008_salary_create_and_reverse_exact_replay(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="sal")
    tid, staff = c1["tenant_id"], c1["staff_id"]

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k1 = f"r008-sal1-{uuid.uuid4().hex[:8]}"
            params1 = {"user_id": staff, "month": "2026-12", "amount": 1000, "is_partial": True}
            s1 = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
            assert s1.status_code == 200, s1.text
            sal1_id = s1.json()["data"]["payment_id"]

            s2 = await client.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(csrf_token=csrf),
                params={"user_id": staff, "month": "2026-12", "amount": 500, "is_partial": True},
            )
            assert s2.status_code == 200, s2.text
            sal2_id = s2.json()["data"]["payment_id"]

            # Valid replay returns exact canonical {"payment_id": sal1_id}
            rep_s_ok = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
            assert rep_s_ok.status_code == 200, rep_s_ok.text
            assert rep_s_ok.json()["data"] == {"payment_id": sal1_id}

            # Reverse sal1 -> both salary.create replay AND salary.reverse replay work
            k_rev = f"r008-salrev-{uuid.uuid4().hex[:8]}"
            rev1 = await client.post(f"/api/v1/accounting/salaries/{sal1_id}/reverse", headers=_v2_headers(k_rev, csrf_token=csrf), json={"reason": "fix"})
            assert rev1.status_code == 200, rev1.text
            rev_data = rev1.json()["data"]
            assert rev_data["success"] is True
            assert rev_data["payment"]["id"] == sal1_id
            assert rev_data["payment"]["is_reversed"] is True

            rep_s_after_rev = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
            assert rep_s_after_rev.status_code == 200, rep_s_after_rev.text
            assert rep_s_after_rev.json()["data"] == {"payment_id": sal1_id}

            rep_rev_ok = await client.post(f"/api/v1/accounting/salaries/{sal1_id}/reverse", headers=_v2_headers(k_rev, csrf_token=csrf), json={"reason": "fix"})
            assert rep_rev_ok.status_code == 200, rep_rev_ok.text
            assert rep_rev_ok.json()["data"]["success"] is True
            assert rep_rev_ok.json()["data"]["payment"]["id"] == sal1_id
            assert rep_rev_ok.json()["data"]["payment"]["is_reversed"] is True
            assert rep_rev_ok.json()["data"]["payment"]["reversal_reason"] == "fix"

            # Positive legacy minimal ref replay (after reversal)
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"payment_id": sal1_id})
            rep_s_leg = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
            assert rep_s_leg.status_code == 200 and rep_s_leg.json()["data"] == {"payment_id": sal1_id}

            for bad_ref in [
                {"payment_id": sal2_id, "user_id": staff, "month": "2026-12"},
                {"payment_id": sal2_id},
                {"payment_id": sal1_id, "amount": "500.00"},
                {"payment_id": 99999999999999999999},
                None,
                {},
                {"payment_id": "1"},
                {"payment_id": True},
                {"payment_id": sal1_id, "month": "2026-11"},
                {"payment_id": sal1_id, "user_id": c1["admin_id"]},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref=bad_ref)
                r_bad = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
                _assert_reconciliation_409(r_bad, label=f"salary.create ref={bad_ref}", forbidden_ids=[sal2_id])

            for bad_ref in [
                None,
                {},
                {"payment_id": sal2_id},
                {"payment_id": True},
                {"payment_id": sal1_id, "is_reversed": False},
                {"payment_id": sal1_id, "is_reversed": 1},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_rev, result_ref=bad_ref)
                r_bad = await client.post(f"/api/v1/accounting/salaries/{sal1_id}/reverse", headers=_v2_headers(k_rev, csrf_token=csrf), json={"reason": "fix"})
                _assert_reconciliation_409(r_bad, label=f"salary.reverse ref={bad_ref}", forbidden_ids=[sal2_id])

            # Un-reversed row on salary.reverse replay -> 409
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_rev, result_ref={"payment_id": sal1_id, "is_reversed": True})
            _system_exec(sys_url, "UPDATE salary_payments SET is_reversed = FALSE WHERE tenant_id = %s AND id = %s", (tid, sal1_id))
            r_unrev = await client.post(f"/api/v1/accounting/salaries/{sal1_id}/reverse", headers=_v2_headers(k_rev, csrf_token=csrf), json={"reason": "fix"})
            _assert_reconciliation_409(r_unrev, label="salary.reverse unreversed row")

            # Missing sal1 while sal2 stays valid -> 409
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k1, result_ref={"payment_id": sal1_id, "user_id": staff, "month": "2026-12"})
            _system_exec(sys_url, "DELETE FROM salary_payments WHERE tenant_id = %s AND id = %s", (tid, sal1_id))
            r_s_miss = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k1, csrf_token=csrf), params=params1)
            _assert_reconciliation_409(r_s_miss, label="salary.create missing", forbidden_ids=[sal2_id])
            r_rev_miss = await client.post(f"/api/v1/accounting/salaries/{sal1_id}/reverse", headers=_v2_headers(k_rev, csrf_token=csrf), json={"reason": "fix"})
            _assert_reconciliation_409(r_rev_miss, label="salary.reverse missing", forbidden_ids=[sal2_id])
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,))[0][0] == 1
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 6. installment.plan.create, installment.collect, installment.allocate
# ---------------------------------------------------------------------------
def test_r008_installments_exact_replay(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="inst", installments_enabled=True)
    tid, doc = c1["tenant_id"], c1["doctor_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="Inst P1", clinic_file_number=841, assigned_doctor_id=doc)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="Inst P2", clinic_file_number=842, assigned_doctor_id=doc)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, cost=Decimal("5000.00"))
    existing_pay = _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, amount=Decimal("600.00"), receipt_number=1)

    async def _run():
        client, csrf = await _login_client(c1["admin_username"])
        try:
            k_plan1 = f"r008-pl1-{uuid.uuid4().hex[:8]}"
            plan_payload1 = {
                "patient_id": p1,
                "title": "Plan One",
                "total_amount": 1200,
                "down_payment": 0,
                "num_installments": 2,
                "first_due_date": "2027-01-15",
            }
            pl1 = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            assert pl1.status_code == 200, pl1.text
            plan1 = pl1.json()["data"]
            plan1_id = plan1["id"]
            item1_id = plan1["items"][0]["id"]
            item2_id = plan1["items"][1]["id"]

            pl2 = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={**plan_payload1, "patient_id": p2, "title": "Plan Two"},
            )
            assert pl2.status_code == 200, pl2.text
            plan2_id = pl2.json()["data"]["id"]

            # Valid replay returns full canonical plan
            rep_pl_ok = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            assert rep_pl_ok.status_code == 200, rep_pl_ok.text
            assert rep_pl_ok.json()["data"]["id"] == plan1_id
            assert len(rep_pl_ok.json()["data"]["items"]) == 2
            assert rep_pl_ok.json()["data"]["total_amount"] == "1200.00"

            # Positive control: editing installment items schedule does NOT break plan.create replay
            patch_items = await client.patch(
                f"/api/v1/installments/plans/{plan1_id}/items",
                headers={"X-CSRF-Token": csrf},
                json={
                    "items": [
                        {"id": item1_id, "amount": 500},
                        {"id": item2_id, "amount": 700},
                    ]
                },
            )
            assert patch_items.status_code == 200, patch_items.text
            rep_pl_edited = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            assert rep_pl_edited.status_code == 200 and rep_pl_edited.json()["data"]["id"] == plan1_id
            restore_items = await client.patch(
                f"/api/v1/installments/plans/{plan1_id}/items",
                headers={"X-CSRF-Token": csrf},
                json={
                    "items": [
                        {"id": item1_id, "amount": 600},
                        {"id": item2_id, "amount": 600},
                    ]
                },
            )
            assert restore_items.status_code == 200, restore_items.text

            # Collect on plan1 item1
            k_col = f"r008-col-{uuid.uuid4().hex[:8]}"
            col_payload = {
                "amount": 600,
                "payment_method": "cash",
                "allocations": [{"installment_item_id": item1_id, "amount": 600}],
            }
            col1 = await client.post(f"/api/v1/installments/plans/{plan1_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            assert col1.status_code == 200, col1.text
            col_pay_id = col1.json()["data"]["payment_id"]
            assert col1.json()["data"]["plan"]["id"] == plan1_id

            rep_col_ok = await client.post(f"/api/v1/installments/plans/{plan1_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            assert rep_col_ok.status_code == 200, rep_col_ok.text
            assert rep_col_ok.json()["data"]["payment_id"] == col_pay_id
            assert rep_col_ok.json()["data"]["plan"]["id"] == plan1_id

            # Allocate existing payment on plan1 item2
            k_alloc = f"r008-alc-{uuid.uuid4().hex[:8]}"
            alloc_payload = {
                "payment_id": existing_pay,
                "allocations": [{"installment_item_id": item2_id, "amount": 600}],
            }
            alc1 = await client.post(f"/api/v1/installments/plans/{plan1_id}/allocate", headers=_v2_headers(k_alloc, csrf_token=csrf), json=alloc_payload)
            assert alc1.status_code == 200, alc1.text
            assert alc1.json()["data"]["id"] == plan1_id

            rep_alc_ok = await client.post(f"/api/v1/installments/plans/{plan1_id}/allocate", headers=_v2_headers(k_alloc, csrf_token=csrf), json=alloc_payload)
            assert rep_alc_ok.status_code == 200, rep_alc_ok.text
            assert rep_alc_ok.json()["data"]["id"] == plan1_id
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM installment_payment_allocations WHERE tenant_id = %s", (tid,))[0][0] == 2

            # Void collected payment + cancel plan1 -> ALL 3 replays still succeed historically
            v_col = await client.post(f"/api/v1/payments/{col_pay_id}/void", headers=_v2_headers(csrf_token=csrf), json={"reason": "err"})
            assert v_col.status_code == 200, v_col.text
            can1 = await client.post(f"/api/v1/installments/plans/{plan1_id}/cancel", headers={"X-CSRF-Token": csrf})
            assert can1.status_code == 200, can1.text

            rep_pl_can = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            assert rep_pl_can.status_code == 200 and rep_pl_can.json()["data"]["status"] == "cancelled"
            rep_col_v = await client.post(f"/api/v1/installments/plans/{plan1_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            assert rep_col_v.status_code == 200 and rep_col_v.json()["data"]["payment_id"] == col_pay_id
            rep_alc_c = await client.post(f"/api/v1/installments/plans/{plan1_id}/allocate", headers=_v2_headers(k_alloc, csrf_token=csrf), json=alloc_payload)
            assert rep_alc_c.status_code == 200 and rep_alc_c.json()["data"]["id"] == plan1_id

            # Positive legacy minimal ref replay (after cancel)
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_plan1, result_ref={"plan_id": plan1_id})
            rep_pl_leg = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            assert rep_pl_leg.status_code == 200 and rep_pl_leg.json()["data"]["id"] == plan1_id

            # Same-patient unrelated plan with different total_amount for swapped-ID checks
            pl_same_pat = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={**plan_payload1, "title": "Plan One", "total_amount": 900},
            )
            assert pl_same_pat.status_code == 200, pl_same_pat.text
            plan_same_pat_id = pl_same_pat.json()["data"]["id"]

            # Malformed / wrong-target / swapped-ID refs on all 3 installment routes -> 409
            for bad_ref in [
                {"plan_id": plan_same_pat_id, "patient_id": p1, "total_amount": "1200.00"},
                {"plan_id": plan_same_pat_id, "patient_id": p1},
                {"plan_id": plan1_id, "total_amount": "900.00"},
                {"plan_id": 99999999999999999999},
                None,
                {},
                {"plan_id": "1"},
                {"plan_id": True},
                {"plan_id": plan2_id},
                {"plan_id": plan1_id, "patient_id": p2},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_plan1, result_ref=bad_ref)
                r_bad = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
                _assert_reconciliation_409(r_bad, label=f"plan.create ref={bad_ref}", forbidden_ids=[plan2_id, plan_same_pat_id])

            # This clinic already issues managed receipts. Create a distinct
            # payment through the authenticated route so it reserves its number.
            seeded = await client.post(
                "/api/v1/payments", headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 841, "amount": 450},
            )
            assert seeded.status_code == 200, seeded.text
            other_col_pay = seeded.json()["data"]["id"]
            for bad_ref in [
                None,
                {},
                {"plan_id": plan1_id},
                {"plan_id": plan2_id, "payment_id": col_pay_id},
                {"plan_id": plan1_id, "payment_id": existing_pay},
                {"plan_id": plan1_id, "payment_id": other_col_pay},
                {"plan_id": plan1_id, "payment_id": col_pay_id, "amount": "450.00"},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_col, result_ref=bad_ref)
                r_bad = await client.post(f"/api/v1/installments/plans/{plan1_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
                _assert_reconciliation_409(r_bad, label=f"installment.collect ref={bad_ref}", forbidden_ids=[plan2_id])

            for bad_ref in [None, {}, {"plan_id": plan1_id}, {"plan_id": plan2_id, "payment_id": existing_pay}, {"plan_id": plan1_id, "payment_id": col_pay_id}]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_alloc, result_ref=bad_ref)
                r_bad = await client.post(f"/api/v1/installments/plans/{plan1_id}/allocate", headers=_v2_headers(k_alloc, csrf_token=csrf), json=alloc_payload)
                _assert_reconciliation_409(r_bad, label=f"installment.allocate ref={bad_ref}", forbidden_ids=[plan2_id])

            # Delete allocation rows -> collect and allocate replays fail 409
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_col, result_ref={"payment_id": col_pay_id, "plan_id": plan1_id})
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_alloc, result_ref={"plan_id": plan1_id, "payment_id": existing_pay})
            _system_exec(sys_url, "DELETE FROM installment_payment_allocations WHERE tenant_id = %s AND payment_id IN (%s, %s)", (tid, col_pay_id, existing_pay))
            r_col_noalloc = await client.post(f"/api/v1/installments/plans/{plan1_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            _assert_reconciliation_409(r_col_noalloc, label="collect missing alloc")
            r_alc_noalloc = await client.post(f"/api/v1/installments/plans/{plan1_id}/allocate", headers=_v2_headers(k_alloc, csrf_token=csrf), json=alloc_payload)
            _assert_reconciliation_409(r_alc_noalloc, label="allocate missing alloc")

            # Delete plan1 while plan2 stays valid -> plan.create fails 409
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_plan1, result_ref={"plan_id": plan1_id, "patient_id": p1})
            _system_exec(sys_url, "DELETE FROM installment_items WHERE tenant_id = %s AND plan_id = %s", (tid, plan1_id))
            _system_exec(sys_url, "DELETE FROM installment_plans WHERE tenant_id = %s AND id = %s", (tid, plan1_id))
            r_pl_miss = await client.post("/api/v1/installments/plans", headers=_v2_headers(k_plan1, csrf_token=csrf), json=plan_payload1)
            _assert_reconciliation_409(r_pl_miss, label="plan.create missing", forbidden_ids=[plan2_id])
        finally:
            await client.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 7. Isolation, current authorization, actor scoping, visibility, payload conflict
# ---------------------------------------------------------------------------
def test_r008_isolation_and_current_authorization(pg15_env):
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    c1 = _seed_clinic(sys_url, tag="iso1", installments_enabled=True, with_second_admin=True, with_doctor_delegated_payments=True)
    c2 = _seed_clinic(sys_url, tag="iso2", installments_enabled=True)
    tid1, tid2 = c1["tenant_id"], c2["tenant_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid1, name="Iso P1", clinic_file_number=851, assigned_doctor_id=c1["doctor_id"])
    p2 = _seed_patient(sys_url, tenant_id=tid2, name="Iso P2", clinic_file_number=851, assigned_doctor_id=c2["doctor_id"])
    _seed_treatment(sys_url, tenant_id=tid1, patient_id=p1, doctor_id=c1["doctor_id"], cost=Decimal("2000.00"))
    _seed_treatment(sys_url, tenant_id=tid2, patient_id=p2, doctor_id=c2["doctor_id"], cost=Decimal("2000.00"))

    async def _run():
        adm1, csrf1 = await _login_client(c1["admin_username"])
        adm1b, csrf1b = await _login_client(c1["second_admin_username"])
        doc1, csrf_d = await _login_client(c1["doctor_username"])
        adm2, csrf2 = await _login_client(c2["admin_username"])
        try:
            k_shared = f"r008-iso-{uuid.uuid4().hex[:8]}"
            pay_payload = {"patient_id": p1, "expected_clinic_file_number": 851, "amount": 100}
            r1 = await adm1.post("/api/v1/payments", headers=_v2_headers(k_shared, csrf_token=csrf1), json=pay_payload)
            assert r1.status_code == 200, r1.text
            pay1_id = r1.json()["data"]["id"]

            # Different actor same tenant does NOT replay actor 1's intent (creates its own row)
            r_other_actor = await adm1b.post("/api/v1/payments", headers=_v2_headers(k_shared, csrf_token=csrf1b), json=pay_payload)
            assert r_other_actor.status_code == 200, r_other_actor.text
            assert r_other_actor.json()["data"]["id"] != pay1_id

            # Cross-tenant admin using same key creates tenant 2's own row and cannot see tenant 1's
            r_t2 = await adm2.post("/api/v1/payments", headers=_v2_headers(k_shared, csrf_token=csrf2), json={"patient_id": p2, "expected_clinic_file_number": 851, "amount": 100})
            assert r_t2.status_code == 200, r_t2.text
            t2_pay_id = r_t2.json()["data"]["id"]
            assert t2_pay_id != pay1_id
            assert _restricted_read(app_url, tid2, "SELECT tenant_id FROM payments WHERE id = %s", (t2_pay_id,)) == [(tid2,)]

            # Payload conflict on same actor/key -> 409 financial_intent_payload_conflict
            r_conflict = await adm1.post("/api/v1/payments", headers=_v2_headers(k_shared, csrf_token=csrf1), json={**pay_payload, "amount": 150})
            assert r_conflict.status_code == 409, r_conflict.text
            assert r_conflict.json()["detail"]["code"] == "financial_intent_payload_conflict"

            # Delegated doctor creates installment plan, then patient reassigned -> replay returns 404 (visibility)
            k_doc_plan = f"r008-docpl-{uuid.uuid4().hex[:8]}"
            dp_payload = {
                "patient_id": p1,
                "title": "Doc Plan",
                "total_amount": 800,
                "down_payment": 0,
                "num_installments": 2,
                "first_due_date": "2027-02-01",
            }
            r_dp = await doc1.post("/api/v1/installments/plans", headers=_v2_headers(k_doc_plan, csrf_token=csrf_d), json=dp_payload)
            assert r_dp.status_code == 200, r_dp.text

            _system_exec(sys_url, "UPDATE patients SET assigned_doctor_id = %s WHERE tenant_id = %s AND id = %s", (c1["admin_id"], tid1, p1))
            r_dp_hidden = await doc1.post("/api/v1/installments/plans", headers=_v2_headers(k_doc_plan, csrf_token=csrf_d), json=dp_payload)
            assert r_dp_hidden.status_code == 404, r_dp_hidden.text

            # Revoked permission: downgrade adm1 to nurse -> replay rejected 403 before replay lookup
            k_disc = f"r008-disc-rev-{uuid.uuid4().hex[:8]}"
            r_disc = await adm1.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(k_disc, csrf_token=csrf1),
                json={"patient_id": p1, "expected_clinic_file_number": 851, "amount": 50},
            )
            assert r_disc.status_code == 200, r_disc.text
            _system_exec(sys_url, "UPDATE users SET role = 'nurse', permissions = NULL WHERE tenant_id = %s AND id = %s", (tid1, c1["admin_id"]))
            r_revoked = await adm1.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(k_disc, csrf_token=csrf1),
                json={"patient_id": p1, "expected_clinic_file_number": 851, "amount": 50},
            )
            assert r_revoked.status_code == 403, r_revoked.text
            assert _restricted_read(app_url, tid1, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid1,))[0][0] == 1
        finally:
            await adm1.aclose()
            await adm1b.aclose()
            await doc1.aclose()
            await adm2.aclose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 8. AI gateway workflow + AI ActionExecutor + Subscription payment replay
# ---------------------------------------------------------------------------
def test_r008_ai_gateway_and_subscription_exact_replay(pg15_env):
    sys_url = pg15_env["system_url"]
    c1 = _seed_clinic(sys_url, tag="aisub")
    tid, doc, adm_id = c1["tenant_id"], c1["doctor_id"], c1["admin_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="AI P1", clinic_file_number=861, assigned_doctor_id=doc)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="AI P2", clinic_file_number=862, assigned_doctor_id=doc)

    # Seed plan id lookup for subscription replay test
    plan_rows = _system_exec(sys_url, "SELECT id FROM subscription_plans WHERE name = 'business' LIMIT 1", fetch=True)
    if not plan_rows:
        plan_rows = _system_exec(
            sys_url,
            """
            INSERT INTO subscription_plans (name, display_name_ar, price, duration_days, billing_cycle_unit, max_users, is_ai_enabled, ai_daily_limit, is_default, is_active, policy_revision, created_at)
            VALUES ('r008_plan', 'خطة', 500, 30, 'month', 10, TRUE, 20, FALSE, TRUE, 1, NOW())
            RETURNING id
            """,
            fetch=True,
        )
    plan_id = int(plan_rows[0][0])

    async def _run():
        from backend import models, schemas
        from backend.services.ai_gateway_workflow import AIDraftWorkflowService, PaymentDraftRecord
        from backend.services.subscription_service import SubscriptionService

        engine = create_async_engine(_async_pg_url(sys_url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            # 1) AIDraftWorkflowService.confirm_draft
            async with factory() as db:
                actor = await db.get(models.User, adm_id)
                wf = AIDraftWorkflowService(db, tid, gateway=object())
                draft = PaymentDraftRecord(
                    draft_id=f"draft-{uuid.uuid4().hex[:8]}",
                    tenant_id=tid,
                    actor_id=adm_id,
                    patient_id=p1,
                    expected_clinic_file_number=861,
                    amount=Decimal("200.00"),
                    notes="AI gateway test",
                    reservation_id=f"res-{uuid.uuid4().hex[:8]}",
                )
                wf._drafts[draft.draft_id] = draft
                k_ai = f"r008-aigw-{uuid.uuid4().hex[:8]}"

                c_ok = await wf.confirm_draft(draft.draft_id, actor=actor, idempotency_key=k_ai)
                assert c_ok["replayed"] is False
                pay_id = c_ok["payment_id"]

                # Valid replay
                c_rep = await wf.confirm_draft(draft.draft_id, actor=actor, idempotency_key=k_ai)
                assert c_rep["replayed"] is True
                assert c_rep["payment_id"] == pay_id

                # Voided payment still replays historically
                _system_exec(sys_url, "UPDATE payments SET is_voided = TRUE WHERE tenant_id = %s AND id = %s", (tid, pay_id))
                c_rep_v = await wf.confirm_draft(draft.draft_id, actor=actor, idempotency_key=k_ai)
                assert c_rep_v["replayed"] is True and c_rep_v["payment_id"] == pay_id

            # Wrong patient / malformed ref / missing payment -> IntentReconciliationError (409)
            from backend.services.financial_intent_service import IntentReconciliationError

            # Unrelated payment on same patient with different amount for swapped-ID checks
            other_ai_pay = _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, amount=Decimal("350.00"), receipt_number=77)
            for bad_ref in [
                None,
                {},
                {"payment_id": "1"},
                {"payment_id": pay_id, "patient_id": p2},
                {"payment_id": other_ai_pay, "patient_id": p1},
                {"payment_id": other_ai_pay, "patient_id": p1, "amount": "200.00"},
                {"payment_id": pay_id, "amount": "350.00"},
                {"payment_id": 99999999999999999999},
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_ai, result_ref=bad_ref)
                async with factory() as db:
                    actor = await db.get(models.User, adm_id)
                    wf = AIDraftWorkflowService(db, tid, gateway=object())
                    wf._drafts[draft.draft_id] = draft
                    with pytest.raises(IntentReconciliationError) as exc_info:
                        await wf.confirm_draft(draft.draft_id, actor=actor, idempotency_key=k_ai)
                    assert exc_info.value.status_code == 409

            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_ai, result_ref={"payment_id": pay_id, "patient_id": p1})
            _delete_payment_cascade(sys_url, tenant_id=tid, payment_id=pay_id)
            async with factory() as db:
                actor = await db.get(models.User, adm_id)
                wf = AIDraftWorkflowService(db, tid, gateway=object())
                wf._drafts[draft.draft_id] = draft
                with pytest.raises(IntentReconciliationError) as exc_info:
                    await wf.confirm_draft(draft.draft_id, actor=actor, idempotency_key=k_ai)
                assert exc_info.value.status_code == 409

            # 2) SubscriptionService._find_payment_replay with malformed JSON & missing row -> 409
            sub_key = f"r008-sub-{uuid.uuid4().hex[:8]}"
            import hashlib

            ledger_key = "receipt:" + hashlib.sha256(sub_key.encode()).hexdigest()
            payload = schemas.SubscriptionPaymentCreate(
                tenant_id=tid,
                plan_id=plan_id,
                amount=Decimal("500.00"),
                payment_method="bank_transfer",
                idempotency_key=sub_key,
            )
            op_hash = hashlib.sha256(
                json.dumps(
                    payload.model_dump(mode="json", exclude={"idempotency_key", "preview_marker", "preview_at"}),
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
            _system_exec(
                sys_url,
                """
                INSERT INTO subscription_renewal_requests (tenant_id, idempotency_key, request_hash, response_json, created_by_id, created_at)
                VALUES (%s, %s, %s, '{bad json', %s, %s)
                """,
                (tid, ledger_key, op_hash, adm_id, now_dt),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sub:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, payload)
                assert exc_sub.value.status_code == 409
                assert exc_sub.value.detail["code"] == "financial_intent_reconciliation_required"

            _system_exec(
                sys_url,
                "UPDATE subscription_renewal_requests SET response_json = %s WHERE tenant_id = %s AND idempotency_key = %s",
                (json.dumps({"payment_id": 999999999}), tid, ledger_key),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sub2:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, payload)
                assert exc_sub2.value.status_code == 409
                assert exc_sub2.value.detail["code"] == "financial_intent_reconciliation_required"

            # Out-of-range int32 payment_id -> 409 (no asyncpg DataError 500)
            _system_exec(
                sys_url,
                "UPDATE subscription_renewal_requests SET response_json = %s WHERE tenant_id = %s AND idempotency_key = %s",
                (json.dumps({"payment_id": 99999999999999999999}), tid, ledger_key),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sub3:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, payload)
                assert exc_sub3.value.status_code == 409
                assert exc_sub3.value.detail["code"] == "financial_intent_reconciliation_required"

            # Swapped subscription payment with conflicting amount -> 409
            other_sub_pay = int(
                _system_exec(
                    sys_url,
                    """
                    INSERT INTO subscription_payments (tenant_id, plan_id, amount, payment_method, payment_date)
                    VALUES (%s, %s, 750.00, 'bank_transfer', NOW()) RETURNING id
                    """,
                    (tid, plan_id),
                    fetch=True,
                )[0][0]
            )
            _system_exec(
                sys_url,
                "UPDATE subscription_renewal_requests SET response_json = %s WHERE tenant_id = %s AND idempotency_key = %s",
                (json.dumps({"payment_id": other_sub_pay}), tid, ledger_key),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sub4:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, payload)
                assert exc_sub4.value.status_code == 409
                assert exc_sub4.value.detail["code"] == "financial_intent_reconciliation_required"
        finally:
            await engine.dispose()

    _run_async(_run())


def test_r008_ai_action_executor_payment_replay_missing_row(pg15_env, monkeypatch):
    """Confirmed AI payment action replays when payment exists (even voided) and returns 409 when deleted."""
    from cryptography.fernet import Fernet

    sys_url = pg15_env["system_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")
    c1 = _seed_clinic(sys_url, tag="aiexec")
    tid, adm_id, doc_id = c1["tenant_id"], c1["admin_id"], c1["doctor_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="AI Exec P1", clinic_file_number=871, assigned_doctor_id=doc_id)

    async def _run():
        from backend import models
        from backend.core.security import AssistantContentEncryption
        from backend.schemas.assistant_actions import ActionDraftConfirmRequest
        from backend.services.assistant_action_executor import ActionExecutor, compute_idempotency_key_digest
        from backend.services.assistant_actions_service import mint_action_challenge
        from backend.services.assistant_storage import store_assistant_action_draft

        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        engine = create_async_engine(_async_pg_url(sys_url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            conv_id = str(uuid.uuid4())
            action_id = str(uuid.uuid4())
            draft_id = str(uuid.uuid4())
            exec_id = str(uuid.uuid4())
            idem_key = f"r008-aiconf-{uuid.uuid4().hex[:8]}"
            params = {"patient_id": p1, "patient_name": "AI Exec P1", "amount": "150.00"}
            now_utc = datetime.now(timezone.utc)
            now = now_utc.replace(tzinfo=None)
            pay_id = _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("150.00"), receipt_number=1)

            async with factory() as db:
                conv = models.AssistantConversation(
                    id=conv_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    kind="patient",
                    patient_id=p1,
                    version=1,
                    created_at=now,
                    last_message_at=now,
                    expires_at=now + timedelta(days=30),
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
                    tool_name="create_payment",
                    parameters=params,
                    patient_id=p1,
                    state="ready",
                    version=1,
                    expires_at=now + timedelta(hours=1),
                    cipher=cipher,
                )
                await db.flush()
                chal = mint_action_challenge(draft, now=now_utc, cipher=cipher)
                draft.state = "succeeded"
                exec_row = models.AssistantExecution(
                    id=exec_id,
                    tenant_id=tid,
                    owner_user_id=adm_id,
                    conversation_id=conv_id,
                    action_id=action_id,
                    draft_id=draft_id,
                    draft_version=1,
                    tool_name="create_payment",
                    tool_version="1",
                    patient_id=p1,
                    payload_digest=draft.payload_digest,
                    idempotency_key_digest=compute_idempotency_key_digest(idem_key),
                    state="succeeded",
                    target_entity_type="payment",
                    target_entity_id=str(pay_id),
                    outcome_code="payment_recorded",
                    started_at=now,
                    completed_at=now,
                )
                db.add(exec_row)
                await db.commit()

            # Valid replay (even after void) succeeds
            _system_exec(sys_url, "UPDATE payments SET is_voided = TRUE WHERE tenant_id = %s AND id = %s", (tid, pay_id))
            async with factory() as db:
                admin_user = await db.get(models.User, adm_id)
                executor = ActionExecutor(db, admin_user, tenant_id=tid)
                res_ok = await executor.execute_confirmed_action(
                    action_or_draft_id=action_id,
                    payload=ActionDraftConfirmRequest(version=1, challenge=chal, idempotency_key=idem_key),
                )
                assert res_ok.replayed is True
                assert res_ok.target_entity_id == str(pay_id)

            # Swapped target_entity_id to another payment of same patient with different amount -> 409
            other_exec_pay = _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("400.00"), receipt_number=2)
            _system_exec(
                sys_url,
                "UPDATE assistant_executions SET target_entity_id = %s WHERE tenant_id = %s AND id = %s",
                (str(other_exec_pay), tid, exec_id),
            )
            async with factory() as db:
                admin_user = await db.get(models.User, adm_id)
                executor = ActionExecutor(db, admin_user, tenant_id=tid)
                with pytest.raises(HTTPException) as exc_swap:
                    await executor.execute_confirmed_action(
                        action_or_draft_id=action_id,
                        payload=ActionDraftConfirmRequest(version=1, challenge=chal, idempotency_key=idem_key),
                    )
                assert exc_swap.value.status_code == 409
                assert exc_swap.value.detail["code"] == "financial_intent_reconciliation_required"

            # Out-of-range int32 target_entity_id -> 409 (no DataError 500)
            _system_exec(
                sys_url,
                "UPDATE assistant_executions SET target_entity_id = '99999999999999999999' WHERE tenant_id = %s AND id = %s",
                (tid, exec_id),
            )
            async with factory() as db:
                admin_user = await db.get(models.User, adm_id)
                executor = ActionExecutor(db, admin_user, tenant_id=tid)
                with pytest.raises(HTTPException) as exc_oor:
                    await executor.execute_confirmed_action(
                        action_or_draft_id=action_id,
                        payload=ActionDraftConfirmRequest(version=1, challenge=chal, idempotency_key=idem_key),
                    )
                assert exc_oor.value.status_code == 409
                assert exc_oor.value.detail["code"] == "financial_intent_reconciliation_required"

            # Delete underlying payment -> 409 reconciliation required
            _system_exec(
                sys_url,
                "UPDATE assistant_executions SET target_entity_id = %s WHERE tenant_id = %s AND id = %s",
                (str(pay_id), tid, exec_id),
            )
            _delete_payment_cascade(sys_url, tenant_id=tid, payment_id=pay_id)
            async with factory() as db:
                admin_user = await db.get(models.User, adm_id)
                executor = ActionExecutor(db, admin_user, tenant_id=tid)
                with pytest.raises(HTTPException) as exc_miss:
                    await executor.execute_confirmed_action(
                        action_or_draft_id=action_id,
                        payload=ActionDraftConfirmRequest(version=1, challenge=chal, idempotency_key=idem_key),
                    )
                assert exc_miss.value.status_code == 409
                assert exc_miss.value.detail["code"] == "financial_intent_reconciliation_required"
        finally:
            await engine.dispose()

    _run_async(_run())


# ---------------------------------------------------------------------------
# 9. Pass 3 regressions: explicit dates/TZ, notes null vs populated,
#    omitted lab_payment date hashing, cent-level Decimal salary replay,
#    AI ActionExecutor notes/method, and SubscriptionService date/notes.
# ---------------------------------------------------------------------------
def test_r008_pass3_dates_notes_lab_omitted_and_salary_decimal(pg15_env, monkeypatch):
    """Permanent Pass 3 PG15 regressions for explicit dates, TZ equivalence,
    omitted generated defaults, notes null vs populated, lab omitted-date hash
    stability, cent-level exact Decimal salary replay, AI ActionExecutor, and
    SubscriptionService.
    """
    import hashlib
    from cryptography.fernet import Fernet

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")
    c1 = _seed_clinic(sys_url, tag="p3", installments_enabled=True)
    tid, doc, staff, adm_id = c1["tenant_id"], c1["doctor_id"], c1["staff_id"], c1["admin_id"]
    p1 = _seed_patient(sys_url, tenant_id=tid, name="P3 Pat1", clinic_file_number=901, assigned_doctor_id=doc)
    p2 = _seed_patient(sys_url, tenant_id=tid, name="P3 Pat2", clinic_file_number=902, assigned_doctor_id=doc)
    _seed_treatment(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, cost=Decimal("5000.00"))
    _seed_payment_raw(sys_url, tenant_id=tid, patient_id=p1, doctor_id=doc, amount=Decimal("4000.00"), receipt_number=1)
    lab1 = _seed_lab(sys_url, tenant_id=tid, name="P3 Lab")

    plan_rows = _system_exec(sys_url, "SELECT id FROM subscription_plans WHERE name = 'business' LIMIT 1", fetch=True)
    if not plan_rows:
        plan_rows = _system_exec(
            sys_url,
            """
            INSERT INTO subscription_plans (name, display_name_ar, price, duration_days, billing_cycle_unit, max_users, is_ai_enabled, ai_daily_limit, is_default, is_active, policy_revision, created_at)
            VALUES ('r008_p3_plan', 'خطة', 500, 30, 'month', 10, TRUE, 20, FALSE, TRUE, 1, NOW())
            RETURNING id
            """,
            fetch=True,
        )
    sub_plan_id = int(plan_rows[0][0])

    async def _run():
        from backend import models, schemas
        from backend.core.security import AssistantContentEncryption
        from backend.schemas.assistant_actions import ActionDraftConfirmRequest
        from backend.services.assistant_action_executor import ActionExecutor, compute_idempotency_key_digest
        from backend.services.assistant_actions_service import mint_action_challenge
        from backend.services.assistant_storage import store_assistant_action_draft
        from backend.services.financial_intent_service import canonical_payload_hash
        from backend.services.subscription_service import SubscriptionService

        client, csrf = await _login_client(c1["admin_username"])
        try:
            # 1) Adjustments (discount & refund): explicit dates (March 1 vs March 2),
            #    TZ-aware (+02:00 equivalent instant), omitted date, notes null vs populated,
            #    and discount doctor_id=None vs populated.
            for adj_kind in ("discount", "refund"):
                k_d = f"r008-p3-{adj_kind}-d-{uuid.uuid4().hex[:8]}"
                d_payload = {
                    "patient_id": p1,
                    "expected_clinic_file_number": 901,
                    "amount": 100,
                    "date": "2026-03-01T10:00:00",
                }
                r1 = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_d, csrf_token=csrf), json=d_payload)
                assert r1.status_code == 200, r1.text
                a1_id = r1.json()["data"]["id"]

                r2 = await client.post(
                    f"/api/v1/patient-adjustments/{adj_kind}",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": p1, "expected_clinic_file_number": 901, "amount": 100, "date": "2026-03-02T10:00:00"},
                )
                assert r2.status_code == 200, r2.text
                a2_id = r2.json()["data"]["id"]

                r_note = await client.post(
                    f"/api/v1/patient-adjustments/{adj_kind}",
                    headers=_v2_headers(csrf_token=csrf),
                    json={"patient_id": p1, "expected_clinic_file_number": 901, "amount": 100, "date": "2026-03-01T10:00:00", "notes": "other"},
                )
                assert r_note.status_code == 200, r_note.text
                a_note_id = r_note.json()["data"]["id"]

                # Swapped to same-amount March 2 -> 409; swapped to notes="other" -> 409
                for bad_id, label in [(a2_id, "diff-date"), (a_note_id, "diff-notes")]:
                    _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_d, result_ref={"adjustment_id": bad_id, "patient_id": p1, "amount": "100.00"})
                    r_bad = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_d, csrf_token=csrf), json=d_payload)
                    _assert_reconciliation_409(r_bad, label=f"{adj_kind} {label}", forbidden_ids=[bad_id])

                # Discount also preserves doctor_id=None vs populated doctor_id
                if adj_kind == "discount":
                    r_doc = await client.post(
                        "/api/v1/patient-adjustments/discount",
                        headers=_v2_headers(csrf_token=csrf),
                        json={"patient_id": p1, "expected_clinic_file_number": 901, "amount": 100, "date": "2026-03-01T10:00:00", "doctor_id": doc},
                    )
                    assert r_doc.status_code == 200, r_doc.text
                    a_doc_id = r_doc.json()["data"]["id"]
                    _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_d, result_ref={"adjustment_id": a_doc_id, "patient_id": p1, "amount": "100.00"})
                    r_bad_doc = await client.post("/api/v1/patient-adjustments/discount", headers=_v2_headers(k_d, csrf_token=csrf), json=d_payload)
                    _assert_reconciliation_409(r_bad_doc, label="discount diff-doctor-null", forbidden_ids=[a_doc_id])

                # Restore valid ref -> exact replay succeeds
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_d, result_ref={"adjustment_id": a1_id, "patient_id": p1, "amount": "100.00"})
                r_ok = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_d, csrf_token=csrf), json=d_payload)
                assert r_ok.status_code == 200 and r_ok.json()["data"]["id"] == a1_id

                # TZ-aware +02:00 equivalent instant (12:00+02:00 == 10:00 UTC) positive replay + diff instant 409
                k_tz = f"r008-p3-{adj_kind}-tz-{uuid.uuid4().hex[:8]}"
                tz_payload = {
                    "patient_id": p1,
                    "expected_clinic_file_number": 901,
                    "amount": 100,
                    "date": "2026-03-01T12:00:00+02:00",
                }
                rtz1 = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_tz, csrf_token=csrf), json=tz_payload)
                assert rtz1.status_code == 200, rtz1.text
                atz_id = rtz1.json()["data"]["id"]
                rtz_rep = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_tz, csrf_token=csrf), json=tz_payload)
                assert rtz_rep.status_code == 200 and rtz_rep.json()["data"]["id"] == atz_id
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_tz, result_ref={"adjustment_id": a2_id, "patient_id": p1, "amount": "100.00"})
                rtz_bad = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_tz, csrf_token=csrf), json=tz_payload)
                _assert_reconciliation_409(rtz_bad, label=f"{adj_kind} tz diff-instant", forbidden_ids=[a2_id])

                # Omitted date positive replay
                k_om = f"r008-p3-{adj_kind}-om-{uuid.uuid4().hex[:8]}"
                om_payload = {"patient_id": p1, "expected_clinic_file_number": 901, "amount": 50}
                rom1 = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_om, csrf_token=csrf), json=om_payload)
                assert rom1.status_code == 200, rom1.text
                rom_rep = await client.post(f"/api/v1/patient-adjustments/{adj_kind}", headers=_v2_headers(k_om, csrf_token=csrf), json=om_payload)
                assert rom_rep.status_code == 200 and rom_rep.json()["data"]["id"] == rom1.json()["data"]["id"]

            # 2) Transfer: explicit date March 1 vs March 2, TZ equivalent, notes null vs "other"
            k_tr = f"r008-p3-tr-{uuid.uuid4().hex[:8]}"
            tr_base = {
                "source_patient_id": p1,
                "source_expected_clinic_file_number": 901,
                "destination_patient_id": p2,
                "destination_expected_clinic_file_number": 902,
                "amount": 100,
                "date": "2026-03-01T12:00:00+02:00",
            }
            tr1 = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k_tr, csrf_token=csrf), json=tr_base)
            assert tr1.status_code == 200, tr1.text
            g_tr1 = tr1.json()["data"][0]["transfer_group_id"]
            tr1_rep = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k_tr, csrf_token=csrf), json=tr_base)
            assert tr1_rep.status_code == 200 and tr1_rep.json()["data"][0]["transfer_group_id"] == g_tr1

            tr2 = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(csrf_token=csrf), json={**tr_base, "date": "2026-03-02T10:00:00"})
            assert tr2.status_code == 200, tr2.text
            g_tr2 = tr2.json()["data"][0]["transfer_group_id"]
            tr_note = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(csrf_token=csrf), json={**tr_base, "notes": "other"})
            assert tr_note.status_code == 200, tr_note.text
            g_tr_note = tr_note.json()["data"][0]["transfer_group_id"]

            for bad_g, label in [(g_tr2, "transfer diff-date"), (g_tr_note, "transfer diff-notes")]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_tr, result_ref={"transfer_group_id": bad_g, "amount": "100.00"})
                r_bad = await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(k_tr, csrf_token=csrf), json=tr_base)
                _assert_reconciliation_409(r_bad, label=label, forbidden_ids=[bad_g])

            # 3) Payment: explicit TZ-aware date positive replay, diff-date 409, notes null vs "other" 409
            k_pay = f"r008-p3-pay-{uuid.uuid4().hex[:8]}"
            pay_base = {"patient_id": p1, "expected_clinic_file_number": 901, "amount": 100, "date": "2026-03-01T12:00:00+02:00"}
            py1 = await client.post("/api/v1/payments", headers=_v2_headers(k_pay, csrf_token=csrf), json=pay_base)
            assert py1.status_code == 200, py1.text
            py1_id = py1.json()["data"]["id"]
            py1_rcpt = py1.json()["data"]["receipt_number"]
            py1_rep = await client.post("/api/v1/payments", headers=_v2_headers(k_pay, csrf_token=csrf), json=pay_base)
            assert py1_rep.status_code == 200 and py1_rep.json()["data"]["id"] == py1_id

            py_d2 = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={**pay_base, "date": "2026-03-02T10:00:00"})
            py_nt = await client.post("/api/v1/payments", headers=_v2_headers(csrf_token=csrf), json={**pay_base, "notes": "other"})
            assert py_d2.status_code == 200 and py_nt.status_code == 200
            for bad_py, label in [(py_d2.json()["data"], "payment diff-date"), (py_nt.json()["data"], "payment diff-notes")]:
                _set_intent_result_ref(
                    sys_url,
                    tenant_id=tid,
                    idempotency_key=k_pay,
                    result_ref={"payment_id": bad_py["id"], "patient_id": p1, "amount": "100.00", "receipt_number": bad_py["receipt_number"]},
                )
                r_bad = await client.post("/api/v1/payments", headers=_v2_headers(k_pay, csrf_token=csrf), json=pay_base)
                _assert_reconciliation_409(r_bad, label=label, forbidden_ids=[bad_py["id"]])
            _set_intent_result_ref(
                sys_url,
                tenant_id=tid,
                idempotency_key=k_pay,
                result_ref={"payment_id": py1_id, "patient_id": p1, "amount": "100.00", "receipt_number": py1_rcpt},
            )

            # 4) Expense: notes null vs "other" -> 409
            k_exp = f"r008-p3-exp-{uuid.uuid4().hex[:8]}"
            exp_base = {"item_name": "Gloves", "cost": 75, "category": "Supplies", "date": "2026-03-01"}
            e1 = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_base)
            e_note = await client.post("/api/v1/expenses", headers=_v2_headers(csrf_token=csrf), json={**exp_base, "notes": "other"})
            assert e1.status_code == 200 and e_note.status_code == 200
            _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_exp, result_ref={"expense_id": e_note.json()["data"]["id"], "cost": "75"})
            r_exp_bad = await client.post("/api/v1/expenses", headers=_v2_headers(k_exp, csrf_token=csrf), json=exp_base)
            _assert_reconciliation_409(r_exp_bad, label="expense diff-notes", forbidden_ids=[e_note.json()["data"]["id"]])

            # 5) Lab payment: omitted-date stable hash, omitted vs explicit conflict,
            #    explicit TZ-aware date replay & diff-date 409, legacy pre-fix timestamp hash
            #    fail-closed, method & notes mismatch 409.
            k_lab_om = f"r008-p3-labom-{uuid.uuid4().hex[:8]}"
            lab_om_payload = {"amount": 120}
            lo1 = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_om, csrf_token=csrf), json=lab_om_payload)
            assert lo1.status_code == 200, lo1.text
            lo1_id = lo1.json()["data"]["id"]
            lo_rep = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_om, csrf_token=csrf), json=lab_om_payload)
            assert lo_rep.status_code == 200, lo_rep.text
            assert lo_rep.json()["data"]["id"] == lo1_id

            # Retrying omitted-date key WITH an explicit date -> 409 payload conflict
            r_om_vs_exp = await client.post(
                f"/api/v1/laboratories/{lab1}/payments",
                headers=_v2_headers(k_lab_om, csrf_token=csrf),
                json={"amount": 120, "date": "2026-03-01T10:00:00"},
            )
            assert r_om_vs_exp.status_code == 409, r_om_vs_exp.text
            assert r_om_vs_exp.json()["detail"]["code"] == "financial_intent_payload_conflict"

            # Explicit TZ-aware date positive replay, retried omitting date -> 409 conflict, diff-date/method/notes -> 409
            k_lab_ex = f"r008-p3-labex-{uuid.uuid4().hex[:8]}"
            lab_ex_payload = {"amount": 120, "date": "2026-03-01T12:00:00+02:00", "method": "Cash"}
            lex1 = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_ex, csrf_token=csrf), json=lab_ex_payload)
            assert lex1.status_code == 200, lex1.text
            lex_rep = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_ex, csrf_token=csrf), json=lab_ex_payload)
            assert lex_rep.status_code == 200 and lex_rep.json()["data"]["id"] == lex1.json()["data"]["id"]

            r_ex_vs_om = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_ex, csrf_token=csrf), json={"amount": 120, "method": "Cash"})
            assert r_ex_vs_om.status_code == 409, r_ex_vs_om.text
            assert r_ex_vs_om.json()["detail"]["code"] == "financial_intent_payload_conflict"

            l_d2 = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(csrf_token=csrf), json={"amount": 120, "date": "2026-03-02T10:00:00", "method": "Cash"})
            l_bank = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(csrf_token=csrf), json={"amount": 120, "date": "2026-03-01T10:00:00", "method": "Bank"})
            l_note = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(csrf_token=csrf), json={"amount": 120, "date": "2026-03-01T10:00:00", "method": "Cash", "notes": "other"})
            assert l_d2.status_code == 200 and l_bank.status_code == 200 and l_note.status_code == 200
            for bad_l, label in [
                (l_d2.json()["data"]["id"], "lab diff-date"),
                (l_bank.json()["data"]["id"], "lab diff-method"),
                (l_note.json()["data"]["id"], "lab diff-notes"),
            ]:
                _set_intent_result_ref(sys_url, tenant_id=tid, idempotency_key=k_lab_ex, result_ref={"lab_payment_id": bad_l, "laboratory_id": lab1, "amount": "120.00"})
                r_bad = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_ex, csrf_token=csrf), json=lab_ex_payload)
                _assert_reconciliation_409(r_bad, label=label, forbidden_ids=[bad_l])

            # Legacy pre-fix intent hashed with a random generated timestamp -> omitted-date retry fails closed 409
            k_lab_leg = f"r008-p3-lableg-{uuid.uuid4().hex[:8]}"
            old_ts = datetime(2026, 2, 1, 9, 15, 22, 123456)
            old_hash = canonical_payload_hash({"laboratory_id": None, "lab_order_id": None, "amount": Decimal("120"), "date": old_ts, "notes": None, "method": "Cash"})
            _system_exec(
                sys_url,
                """
                INSERT INTO financial_intents (tenant_id, actor_id, operation, target_id, idempotency_key, payload_hash, status, result_ref, restore_epoch, created_at, completed_at)
                VALUES (%s, %s, 'lab_payment.create', %s, %s, %s, 'completed', %s::json, 0, NOW(), NOW())
                """,
                (tid, adm_id, str(lab1), k_lab_leg, old_hash, json.dumps({"lab_payment_id": lo1_id, "laboratory_id": lab1, "amount": "120.00"})),
            )
            r_leg_conflict = await client.post(f"/api/v1/laboratories/{lab1}/payments", headers=_v2_headers(k_lab_leg, csrf_token=csrf), json={"amount": 120})
            assert r_leg_conflict.status_code == 409, r_leg_conflict.text
            assert r_leg_conflict.json()["detail"]["code"] == "financial_intent_payload_conflict"
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM lab_payments WHERE tenant_id = %s", (tid,))[0][0] == 5

            # 6) Salary cent-level exact Decimal replay (1000.10 + 0.20 + 0.05 + 0.15 - 0.10 = 1000.40)
            k_sal = f"r008-p3-sal-{uuid.uuid4().hex[:8]}"
            sal_params = {
                "user_id": staff,
                "month": "2026-12",
                "amount": "1000.10",
                "allowances": "0.20",
                "bonuses": "0.05",
                "overtime": "0.15",
                "deductions": "0.10",
                "is_partial": True,
            }
            sc1 = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k_sal, csrf_token=csrf), params=sal_params)
            assert sc1.status_code == 200, sc1.text
            sal_id = sc1.json()["data"]["payment_id"]
            sc_rep = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k_sal, csrf_token=csrf), params=sal_params)
            assert sc_rep.status_code == 200 and sc_rep.json()["data"] == {"payment_id": sal_id}

            # 1 cent off net_amount -> 409
            _system_exec(sys_url, "UPDATE salary_payments SET net_amount = 1000.41 WHERE tenant_id = %s AND id = %s", (tid, sal_id))
            sc_cent_bad = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k_sal, csrf_token=csrf), params=sal_params)
            _assert_reconciliation_409(sc_cent_bad, label="salary 1-cent net mismatch")

            # Restore net_amount, set notes='other' when request omitted notes -> 409
            _system_exec(sys_url, "UPDATE salary_payments SET net_amount = 1000.40, notes = 'other' WHERE tenant_id = %s AND id = %s", (tid, sal_id))
            sc_note_bad = await client.post("/api/v1/accounting/salaries", headers=_v2_headers(k_sal, csrf_token=csrf), params=sal_params)
            _assert_reconciliation_409(sc_note_bad, label="salary diff-notes-null")

            # 7) Installment collect: explicit TZ-aware payment_date positive replay, diff-date & diff-notes 409
            pl = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "title": "P3 Plan", "total_amount": 600, "down_payment": 0, "num_installments": 2, "first_due_date": "2027-03-01"},
            )
            assert pl.status_code == 200, pl.text
            pl_id = pl.json()["data"]["id"]
            item1_id = pl.json()["data"]["items"][0]["id"]
            k_col = f"r008-p3-col-{uuid.uuid4().hex[:8]}"
            col_payload = {
                "amount": 300,
                "payment_method": "cash",
                "payment_date": "2026-03-01T12:00:00+02:00",
                "allocations": [{"installment_item_id": item1_id, "amount": 300}],
            }
            co1 = await client.post(f"/api/v1/installments/plans/{pl_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            assert co1.status_code == 200, co1.text
            co_pay_id = co1.json()["data"]["payment_id"]
            co_rep = await client.post(f"/api/v1/installments/plans/{pl_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            assert co_rep.status_code == 200 and co_rep.json()["data"]["payment_id"] == co_pay_id

            _system_exec(sys_url, "UPDATE payments SET date = '2026-03-02 10:00:00' WHERE tenant_id = %s AND id = %s", (tid, co_pay_id))
            co_date_bad = await client.post(f"/api/v1/installments/plans/{pl_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            _assert_reconciliation_409(co_date_bad, label="installment.collect diff-date")
            _system_exec(sys_url, "UPDATE payments SET date = '2026-03-01 10:00:00', notes = 'other' WHERE tenant_id = %s AND id = %s", (tid, co_pay_id))
            co_note_bad = await client.post(f"/api/v1/installments/plans/{pl_id}/collect", headers=_v2_headers(k_col, csrf_token=csrf), json=col_payload)
            _assert_reconciliation_409(co_note_bad, label="installment.collect diff-notes")

            # This clinic already issues managed receipts. Create a distinct
            # payment through the authenticated route so it reserves its number.
            seeded = await client.post(
                "/api/v1/payments", headers=_v2_headers(csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 901, "amount": 150},
            )
            assert seeded.status_code == 200, seeded.text
            ai_pay_id = seeded.json()["data"]["id"]
        finally:
            await client.aclose()

        # 8) AI ActionExecutor notes=None vs "other" + SubscriptionService payment_date/notes 409
        engine = create_async_engine(_async_pg_url(sys_url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
            conv_id, action_id, draft_id, exec_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
            idem_key = f"r008-p3-ai-{uuid.uuid4().hex[:8]}"
            now_utc = datetime.now(timezone.utc)
            now = now_utc.replace(tzinfo=None)
            _system_exec(sys_url, "UPDATE payments SET notes = 'other' WHERE tenant_id = %s AND id = %s", (tid, ai_pay_id))

            async with factory() as db:
                db.add(
                    models.AssistantConversation(
                        id=conv_id, tenant_id=tid, owner_user_id=adm_id, kind="patient", patient_id=p1,
                        version=1, created_at=now, last_message_at=now, expires_at=now + timedelta(days=30),
                    )
                )
                await db.flush()
                draft = store_assistant_action_draft(
                    db, draft_id=draft_id, action_id=action_id, tenant_id=tid, owner_user_id=adm_id,
                    conversation_id=conv_id, tool_name="create_payment",
                    parameters={"patient_id": p1, "patient_name": "P3 Pat1", "amount": "150.00"},
                    patient_id=p1, state="ready", version=1, expires_at=now + timedelta(hours=1), cipher=cipher,
                )
                await db.flush()
                chal = mint_action_challenge(draft, now=now_utc, cipher=cipher)
                draft.state = "succeeded"
                db.add(
                    models.AssistantExecution(
                        id=exec_id, tenant_id=tid, owner_user_id=adm_id, conversation_id=conv_id,
                        action_id=action_id, draft_id=draft_id, draft_version=1, tool_name="create_payment",
                        tool_version="1", patient_id=p1, payload_digest=draft.payload_digest,
                        idempotency_key_digest=compute_idempotency_key_digest(idem_key),
                        state="succeeded", target_entity_type="payment", target_entity_id=str(ai_pay_id),
                        outcome_code="payment_recorded", started_at=now, completed_at=now,
                    )
                )
                await db.commit()

            async with factory() as db:
                admin_user = await db.get(models.User, adm_id)
                executor = ActionExecutor(db, admin_user, tenant_id=tid)
                with pytest.raises(HTTPException) as exc_ai_note:
                    await executor.execute_confirmed_action(
                        action_or_draft_id=action_id,
                        payload=ActionDraftConfirmRequest(version=1, challenge=chal, idempotency_key=idem_key),
                    )
                assert exc_ai_note.value.status_code == 409
                assert exc_ai_note.value.detail["code"] == "financial_intent_reconciliation_required"

            # SubscriptionService: explicit payment_date & notes mismatch -> 409
            sub_key = f"r008-p3-sub-{uuid.uuid4().hex[:8]}"
            ledger_key = "receipt:" + hashlib.sha256(sub_key.encode()).hexdigest()
            sub_payload = schemas.SubscriptionPaymentCreate(
                tenant_id=tid,
                plan_id=sub_plan_id,
                amount=Decimal("500.00"),
                payment_method="bank_transfer",
                payment_date=datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=2))),
                notes=None,
                idempotency_key=sub_key,
            )
            op_hash = hashlib.sha256(
                json.dumps(
                    sub_payload.model_dump(mode="json", exclude={"idempotency_key", "preview_marker", "preview_at"}),
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            sub_pay_id = int(
                _system_exec(
                    sys_url,
                    """
                    INSERT INTO subscription_payments (tenant_id, plan_id, amount, payment_method, payment_date, notes)
                    VALUES (%s, %s, 500.00, 'bank_transfer', '2026-03-02 10:00:00', NULL) RETURNING id
                    """,
                    (tid, sub_plan_id),
                    fetch=True,
                )[0][0]
            )
            _system_exec(
                sys_url,
                """
                INSERT INTO subscription_renewal_requests (tenant_id, idempotency_key, request_hash, response_json, created_by_id, created_at)
                VALUES (%s, %s, %s, %s, %s, NOW())
                """,
                (tid, ledger_key, op_hash, json.dumps({"payment_id": sub_pay_id}), adm_id),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sd:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, sub_payload)
                assert exc_sd.value.status_code == 409
                assert exc_sd.value.detail["code"] == "financial_intent_reconciliation_required"

            _system_exec(
                sys_url,
                "UPDATE subscription_payments SET payment_date = '2026-03-01 10:00:00', notes = 'other' WHERE tenant_id = %s AND id = %s",
                (tid, sub_pay_id),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                with pytest.raises(HTTPException) as exc_sn:
                    await SubscriptionService._find_payment_replay(db, tenant_obj, sub_payload)
                assert exc_sn.value.status_code == 409
                assert exc_sn.value.detail["code"] == "financial_intent_reconciliation_required"

            _system_exec(
                sys_url,
                "UPDATE subscription_payments SET notes = NULL WHERE tenant_id = %s AND id = %s",
                (tid, sub_pay_id),
            )
            async with factory() as db:
                tenant_obj = await db.get(models.Tenant, tid)
                found_sub, _, _ = await SubscriptionService._find_payment_replay(db, tenant_obj, sub_payload)
                assert found_sub is not None and found_sub.id == sub_pay_id
        finally:
            await engine.dispose()

    _run_async(_run())
