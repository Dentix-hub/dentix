"""Phase 1 R-004 Discount & Refund Clinical File Identity PG15 Suite.

Runs on disposable PostgreSQL 15 + restricted NOBYPASSRLS application role +
real FastAPI + real cookie/CSRF auth (zero dependency_overrides, zero mocks).
Every test seeds fresh clinics with DB-generated IDs so execution is safe in
default, reverse, or single-test order.
"""

from __future__ import annotations

import asyncio
import os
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

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r004-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R004!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _v2_headers(idem_key: str | None = None, *, csrf_token: str | None = None) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key or f"r004-idem-{uuid.uuid4().hex[:16]}",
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
            cur.execute("SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user")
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


def _restricted_read(app_url: str, tenant_id: int, sql: str, params: tuple = ()) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _seed_clinic(
    system_url: str,
    *,
    tag: str,
    with_reception: bool = False,
    with_commission_policy: bool = False,
) -> dict[str, Any]:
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
                (f"R004 Clinic {suffix}",),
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
                ) VALUES (%s, %s, %s, %s, 'R004 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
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
                ) VALUES (%s, %s, %s, %s, 'R004 Doctor', 'doctor', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 30, 0, 0)
                RETURNING id
                """,
                (tenant_id, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            rec_user = None
            rec_id = None
            if with_reception:
                rec_user = f"rec_{suffix}"
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'R004 Reception', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
                    RETURNING id
                    """,
                    (tenant_id, rec_user, f"{rec_user}@test.invalid", pw_hash),
                )
                rec_id = int(cur.fetchone()[0])

            if with_commission_policy:
                cur.execute(
                    """
                    INSERT INTO doctor_compensation_policies (
                        tenant_id, doctor_id, model, rate, monthly_base,
                        effective_from, policy_ref, created_by_user_id, created_at
                    ) VALUES (%s, %s, 'earned_allocations', 0.3000, 0.00, %s, %s, %s, NOW())
                    """,
                    (
                        tenant_id,
                        doctor_id,
                        date.today() - timedelta(days=30),
                        f"pol_r004_{suffix[:16]}",
                        admin_id,
                    ),
                )
        conn.commit()

    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doctor_id,
        "doctor_username": doc_user,
        "reception_id": rec_id,
        "reception_username": rec_user,
    }


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    clinic_file_number: int | None,
    is_deleted: bool = False,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO patients (
            tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at
        ) VALUES (%s, %s, '01099990001', %s, %s, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, clinic_file_number, is_deleted),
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
        INSERT INTO treatments (
            tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted
        ) VALUES (%s, %s, %s, 'Crown', %s, 0, %s, 'Completed', FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, cost, now),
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
) -> int:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = _system_exec(
        system_url,
        """
        INSERT INTO payments (
            tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided
        ) VALUES (%s, %s, %s, %s, %s, 'cash', %s, FALSE)
        RETURNING id
        """,
        (tenant_id, patient_id, doctor_id, amount, now, receipt_number),
        fetch=True,
    )
    return int(rows[0][0])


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


def _financial_snapshot(app_url: str, tenant_id: int) -> dict[str, Any]:
    adj_count = _restricted_read(
        app_url, tenant_id,
        "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s",
        (tenant_id,),
    )[0][0]
    alloc = _restricted_read(
        app_url, tenant_id,
        "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payment_allocations WHERE tenant_id = %s",
        (tenant_id,),
    )[0]
    postings = _restricted_read(
        app_url, tenant_id,
        "SELECT COUNT(*), COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s",
        (tenant_id,),
    )[0]
    audit_count = _restricted_read(
        app_url, tenant_id,
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient_account_adjustment'",
        (tenant_id,),
    )[0][0]
    return {
        "adj_count": adj_count,
        "alloc_count": alloc[0],
        "alloc_sum": Decimal(str(alloc[1])),
        "posting_count": postings[0],
        "posting_sum": Decimal(str(postings[1])),
        "audit_count": audit_count,
    }


def _assert_409_mismatch(res: httpx.Response, label: str) -> None:
    assert res.status_code == 409, f"[{label}] expected 409, got {res.status_code}: {res.text}"
    detail = res.json().get("detail") or {}
    assert detail.get("code") == "patient_identity_mismatch", f"[{label}] unexpected detail: {detail}"
    assert isinstance(detail.get("message"), str) and detail["message"].strip(), (
        f"[{label}] expected non-empty message in detail: {detail}"
    )


def _assert_no_intents(app_url: str, tenant_id: int, keys: list[str]) -> None:
    rows = _restricted_read(
        app_url,
        tenant_id,
        "SELECT idempotency_key, status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)",
        (tenant_id, keys),
    )
    assert rows == [], f"Expected zero orphan financial_intents for {keys}, got {rows}"


def test_r004_collision_wrong_identity_returns_409_zero_mutation_and_cleans_intent(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r004coll", with_commission_policy=True)
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    pat_a = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision A", clinic_file_number=198)
    pat_b = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Collision B", clinic_file_number=pat_a)
    assert pat_b != pat_a
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_a, doctor_id=doc_id, cost=Decimal("1000.00"))

    rejected_keys: list[str] = []
    retry_keys: dict[str, str] = {}
    before_summary: dict[str, Any] = {}
    before_snap: dict[str, Any] = {}

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # Create a real payment via HTTP so payment_allocations + doctor_commission_postings exist.
            pay_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": pat_a,
                    "expected_clinic_file_number": 198,
                    "doctor_id": doc_id,
                    "amount": 500,
                },
            )
            assert pay_res.status_code in (200, 201), pay_res.text

            before_snap.update(_financial_snapshot(pg15_env["app_url"], tid))
            assert before_snap["alloc_count"] == 1
            assert before_snap["posting_count"] >= 1

            sum_res = await client.get(f"/api/v1/patient-adjustments/patient/{pat_a}")
            assert sum_res.status_code == 200, sum_res.text
            before_summary.update(sum_res.json()["data"]["summary"])

            for endpoint, amount in (("discount", 100), ("refund", 50)):
                k_collide = f"r004-coll-{endpoint}-{uuid.uuid4().hex[:8]}"
                k_wrong = f"r004-wrong-{endpoint}-{uuid.uuid4().hex[:8]}"
                rejected_keys.extend([k_collide, k_wrong])
                retry_keys[endpoint] = k_collide

                res_collide = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k_collide, csrf_token=csrf),
                    json={"patient_id": pat_a, "expected_clinic_file_number": pat_a, "amount": amount},
                )
                _assert_409_mismatch(res_collide, f"{endpoint}:collide_pk")

                res_wrong = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k_wrong, csrf_token=csrf),
                    json={"patient_id": pat_a, "expected_clinic_file_number": 99999, "amount": amount},
                )
                _assert_409_mismatch(res_wrong, f"{endpoint}:wrong_99999")

            after_snap = _financial_snapshot(pg15_env["app_url"], tid)
            assert after_snap == before_snap, f"Mismatch mutated DB: before={before_snap} after={after_snap}"
            _assert_no_intents(pg15_env["app_url"], tid, rejected_keys)

            after_sum = (await client.get(f"/api/v1/patient-adjustments/patient/{pat_a}")).json()["data"]["summary"]
            assert after_sum == before_summary

            # Retry with the EXACT SAME Idempotency-Key and corrected file number 198 -> succeeds!
            for endpoint, amount in (("discount", 100), ("refund", 50)):
                ok = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(retry_keys[endpoint], csrf_token=csrf),
                    json={"patient_id": pat_a, "expected_clinic_file_number": 198, "amount": amount},
                )
                assert ok.status_code == 200, f"Retry {endpoint} failed: {ok.status_code} {ok.text}"
        finally:
            await client.aclose()

    _run_async(_run())

    for key in retry_keys.values():
        rows = _restricted_read(
            pg15_env["app_url"],
            tid,
            "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
            (tid, key),
        )
        assert rows == [("completed",)], f"Expected completed intent on retry for {key}, got {rows}"


def test_r004_assigned_unassigned_mismatch_both_directions_and_no_pk_fallback(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r004dir")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    pat_assigned = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Assigned 301", clinic_file_number=301)
    pat_unassigned = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Unassigned Null", clinic_file_number=None)
    for idx, pid in enumerate((pat_assigned, pat_unassigned), start=1):
        _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, cost=Decimal("1000.00"))
        _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=idx)

    before_snap = _financial_snapshot(pg15_env["app_url"], tid)
    rejected_keys: list[str] = []

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            for endpoint, amount in (("discount", 100), ("refund", 50)):
                # Assigned -> expecting unassigned
                for bad_val in ("unassigned", "UNASSIGNED"):
                    k = f"r004-au-{endpoint}-{uuid.uuid4().hex[:8]}"
                    rejected_keys.append(k)
                    res = await client.post(
                        f"/api/v1/patient-adjustments/{endpoint}",
                        headers=_v2_headers(k, csrf_token=csrf),
                        json={"patient_id": pat_assigned, "expected_clinic_file_number": bad_val, "amount": amount},
                    )
                    _assert_409_mismatch(res, f"{endpoint}:assigned_as_{bad_val}")

                # Unassigned -> internal PK, arbitrary int, malformed strings, superscript digit
                for bad_val in (pat_unassigned, 301, "abc", "0", "-5", "²"):
                    k = f"r004-ua-{endpoint}-{uuid.uuid4().hex[:8]}"
                    rejected_keys.append(k)
                    res = await client.post(
                        f"/api/v1/patient-adjustments/{endpoint}",
                        headers=_v2_headers(k, csrf_token=csrf),
                        json={"patient_id": pat_unassigned, "expected_clinic_file_number": bad_val, "amount": amount},
                    )
                    _assert_409_mismatch(res, f"{endpoint}:unassigned_as_{bad_val!r}")
        finally:
            await client.aclose()

    _run_async(_run())

    assert _financial_snapshot(pg15_env["app_url"], tid) == before_snap
    _assert_no_intents(pg15_env["app_url"], tid, rejected_keys)
    unassigned_file = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s",
        (tid, pat_unassigned),
    )
    assert unassigned_file == [(None,)]


def test_r004_valid_controls_genuine_400_validation_426_and_legacy_contract(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r004ctrl", with_reception=True)
    tid, doc_id, rec_id = clinic["tenant_id"], clinic["doctor_id"], clinic["reception_id"]

    pat_assigned = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Ctrl Assigned", clinic_file_number=301)
    pat_unassigned = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Ctrl Unassigned", clinic_file_number=None)
    for idx, pid in enumerate((pat_assigned, pat_unassigned), start=1):
        _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, cost=Decimal("1000.00"))
        _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pid, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=idx)

    valid_keys: list[str] = []
    rejected_keys: list[str] = []

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # 1. Valid assigned controls (Arabic-Indic & Persian digits)
            for endpoint, raw_file, amount in (("discount", "٣٠١", 100), ("refund", "۳۰۱", 50)):
                k = f"r004-ok-a-{endpoint}-{uuid.uuid4().hex[:8]}"
                valid_keys.append(k)
                res = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k, csrf_token=csrf),
                    json={"patient_id": pat_assigned, "expected_clinic_file_number": raw_file, "amount": amount},
                )
                assert res.status_code == 200, f"{endpoint} assigned {raw_file}: {res.text}"

            # 2. Valid unassigned controls
            for endpoint, amount in (("discount", 100), ("refund", 50)):
                k = f"r004-ok-u-{endpoint}-{uuid.uuid4().hex[:8]}"
                valid_keys.append(k)
                res = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k, csrf_token=csrf),
                    json={"patient_id": pat_unassigned, "expected_clinic_file_number": "unassigned", "amount": amount},
                )
                assert res.status_code == 200, f"{endpoint} unassigned: {res.text}"

            # Verify exact updated summaries (1000 - 100 = 900 invoiced, 500 - 50 = 450 paid, 450 remaining)
            for pid in (pat_assigned, pat_unassigned):
                s = (await client.get(f"/api/v1/patient-adjustments/patient/{pid}")).json()["data"]["summary"]
                assert Decimal(str(s["net_invoiced"])) == Decimal("900.00")
                assert Decimal(str(s["net_paid"])) == Decimal("450.00")
                assert Decimal(str(s["outstanding_balance"])) == Decimal("450.00")

            # 3. Genuine validation failures with MATCHING identity MUST stay HTTP 400 (NOT 409)
            bad_validation_cases = [
                ("discount", {"patient_id": pat_assigned, "expected_clinic_file_number": 301, "amount": 950}),
                ("refund", {"patient_id": pat_assigned, "expected_clinic_file_number": 301, "amount": 460}),
                ("discount", {"patient_id": pat_assigned, "expected_clinic_file_number": 301, "amount": 10, "doctor_id": rec_id}),
                ("refund", {"patient_id": pat_assigned, "expected_clinic_file_number": 301, "amount": 10, "doctor_id": rec_id}),
            ]
            for endpoint, body in bad_validation_cases:
                k = f"r004-400-{endpoint}-{uuid.uuid4().hex[:8]}"
                rejected_keys.append(k)
                res = await client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k, csrf_token=csrf),
                    json=body,
                )
                assert res.status_code == 400, f"Expected 400 for {endpoint} {body}, got {res.status_code}: {res.text}"

            # 4. Missing/blank identity under v2 enforcement MUST stay HTTP 426
            for endpoint in ("discount", "refund"):
                for extra in ({}, {"expected_clinic_file_number": None}, {"expected_clinic_file_number": "   "}):
                    k = f"r004-426-{endpoint}-{uuid.uuid4().hex[:8]}"
                    rejected_keys.append(k)
                    res = await client.post(
                        f"/api/v1/patient-adjustments/{endpoint}",
                        headers=_v2_headers(k, csrf_token=csrf),
                        json={"patient_id": pat_assigned, "amount": 10, **extra},
                    )
                    assert res.status_code == 426, f"Expected 426 for {endpoint} {extra}, got {res.status_code}: {res.text}"
                    detail = res.json().get("detail") or {}
                    assert detail.get("code") == "client_upgrade_required"
                    assert detail.get("reason") == "missing_expected_patient_identity"
        finally:
            await client.aclose()

        # 5. Direct service legacy call (expected_clinic_file_number=None) succeeds; wrong explicit raises
        from backend import models, schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.patient_account_adjustment_service import PatientAccountAdjustmentService
        from backend.services.patient_identity_service import PatientIdentityMismatchError

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            admin = await db.get(models.User, clinic["admin_id"])
            svc = PatientAccountAdjustmentService(db, tid)
            leg_d = await svc.create_general_discount(
                schemas.PatientDiscountCreate(patient_id=pat_assigned, amount=Decimal("20.00")),
                admin,
            )
            assert leg_d["adjustment_type"] == "general_discount"
            leg_r = await svc.create_refund(
                schemas.PatientRefundCreate(patient_id=pat_assigned, amount=Decimal("10.00")),
                admin,
            )
            assert leg_r["adjustment_type"] == "refund"

            with pytest.raises(PatientIdentityMismatchError):
                await svc.create_general_discount(
                    schemas.PatientDiscountCreate(
                        patient_id=pat_assigned, expected_clinic_file_number=999, amount=Decimal("5.00")
                    ),
                    admin,
                )
            with pytest.raises(PatientIdentityMismatchError):
                await svc.create_refund(
                    schemas.PatientRefundCreate(
                        patient_id=pat_assigned, expected_clinic_file_number=999, amount=Decimal("5.00")
                    ),
                    admin,
                )

    _run_async(_run())

    # 4 valid HTTP + 2 legacy direct service = 6 adjustments; 4 valid HTTP completed intents + 4 audit logs
    adj_count = _restricted_read(
        pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,)
    )[0][0]
    assert adj_count == 6
    audit_count = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient_account_adjustment'",
        (tid,),
    )[0][0]
    assert audit_count == 6
    intent_rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT idempotency_key, status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)",
        (tid, valid_keys),
    )
    assert len(intent_rows) == 4 and all(st == "completed" for _, st in intent_rows)
    _assert_no_intents(pg15_env["app_url"], tid, rejected_keys)
    unassigned_file = _restricted_read(
        pg15_env["app_url"], tid, "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND id = %s", (tid, pat_unassigned)
    )
    assert unassigned_file == [(None,)]


def test_r004_stale_preloaded_orm_identity_and_concurrent_file_number_change(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r004race")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    pat_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Race Patient", clinic_file_number=401)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=1)

    async def _run_stale_orm():
        from backend import models, schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.patient_account_adjustment_service import PatientAccountAdjustmentService
        from backend.services.patient_identity_service import PatientIdentityMismatchError

        # Part A: preloaded 401 -> DB updated to 499 -> both discount & refund reject and refresh ORM row
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            admin = await db.get(models.User, clinic["admin_id"])
            pat = await db.get(models.Patient, pat_id)
            assert pat is not None and pat.clinic_file_number == 401

            _system_exec(
                pg15_env["system_url"],
                "UPDATE patients SET clinic_file_number = 499 WHERE id = %s AND tenant_id = %s",
                (pat_id, tid),
            )
            svc = PatientAccountAdjustmentService(db, tid)
            with pytest.raises(PatientIdentityMismatchError):
                await svc.create_general_discount(
                    schemas.PatientDiscountCreate(
                        patient_id=pat_id, expected_clinic_file_number=401, amount=Decimal("50.00")
                    ),
                    admin,
                )
            assert pat.clinic_file_number == 499

            with pytest.raises(PatientIdentityMismatchError):
                await svc.create_refund(
                    schemas.PatientRefundCreate(
                        patient_id=pat_id, expected_clinic_file_number=401, amount=Decimal("50.00")
                    ),
                    admin,
                )
            assert pat.clinic_file_number == 499

        # Issued numbers cannot be cleared. Exercise a stale identity map over
        # a genuine legacy NULL row without bypassing the database fence.
        from sqlalchemy.orm.attributes import set_committed_value

        with pytest.raises(psycopg2.errors.RaiseException, match="cannot clear immutable"):
            _system_exec(
                pg15_env["system_url"],
                "UPDATE patients SET clinic_file_number = NULL WHERE id = %s AND tenant_id = %s",
                (pat_id, tid),
            )
        legacy_id = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="Legacy", clinic_file_number=None)
        _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=legacy_id, doctor_id=doc_id,
                      amount=Decimal("500.00"), receipt_number=2)
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            admin = await db.get(models.User, clinic["admin_id"])
            pat = await db.get(models.Patient, legacy_id)
            assert pat is not None and pat.clinic_file_number is None
            set_committed_value(pat, "clinic_file_number", 499)
            assert pat.clinic_file_number == 499
            svc = PatientAccountAdjustmentService(db, tid)
            with pytest.raises(PatientIdentityMismatchError):
                await svc.create_general_discount(
                    schemas.PatientDiscountCreate(
                        patient_id=legacy_id, expected_clinic_file_number=499, amount=Decimal("50.00")
                    ),
                    admin,
                )
            assert pat.clinic_file_number is None

            ok = await svc.create_refund(
                schemas.PatientRefundCreate(
                    patient_id=legacy_id, expected_clinic_file_number="unassigned", amount=Decimal("10.00")
                ),
                admin,
            )
            assert ok["adjustment_type"] == "refund"

    _run_async(_run_stale_orm())

    # Reset patient file number to 401 for the real PG15 concurrent FOR UPDATE HTTP race.
    _system_exec(
        pg15_env["system_url"],
        "UPDATE patients SET clinic_file_number = 401 WHERE id = %s AND tenant_id = %s",
        (pat_id, tid),
    )
    before_adj = _restricted_read(
        pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,)
    )[0][0]
    race_keys: list[str] = []

    async def _run_concurrent_race(endpoint: str, target_file: int):
        client, csrf = await _login_client(clinic["admin_username"])
        key = f"r004-race-{endpoint}-{uuid.uuid4().hex[:8]}"
        race_keys.append(key)
        locker = psycopg2.connect(pg15_env["system_url"])
        locker.autocommit = False
        monitor = psycopg2.connect(pg15_env["system_url"])
        monitor.autocommit = True
        task: asyncio.Task | None = None
        try:
            with locker.cursor() as lcur:
                lcur.execute("SELECT pg_backend_pid()")
                locker_pid = int(lcur.fetchone()[0])
                lcur.execute(
                    "SELECT id FROM patients WHERE id = %s AND tenant_id = %s FOR UPDATE",
                    (pat_id, tid),
                )
                lcur.execute(
                    "UPDATE patients SET clinic_file_number = %s WHERE id = %s AND tenant_id = %s",
                    (target_file, pat_id, tid),
                )

            task = asyncio.create_task(
                client.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(key, csrf_token=csrf),
                    json={"patient_id": pat_id, "expected_clinic_file_number": 401, "amount": 25},
                )
            )

            blocked_proven = False
            deadline = time.monotonic() + 8.0
            with monitor.cursor() as mcur:
                while time.monotonic() < deadline:
                    mcur.execute(
                        """
                        SELECT a.pid
                        FROM pg_stat_activity a
                        WHERE a.datname = current_database()
                          AND a.pid <> %s
                          AND %s = ANY(pg_blocking_pids(a.pid))
                        """,
                        (locker_pid, locker_pid),
                    )
                    if mcur.fetchall():
                        blocked_proven = True
                        break
                    if task.done():
                        break
                    await asyncio.sleep(0.05)
            assert blocked_proven, f"Expected HTTP {endpoint} worker to block on patient FOR UPDATE lock"

            locker.commit()
            res = await task
            _assert_409_mismatch(res, f"concurrent_race:{endpoint}")
        finally:
            if task is not None and not task.done():
                locker.rollback()
                await asyncio.gather(task, return_exceptions=True)
            else:
                try:
                    locker.rollback()
                except Exception:
                    pass
            locker.close()
            monitor.close()
            await client.aclose()

    _run_async(_run_concurrent_race("discount", 777))
    _system_exec(
        pg15_env["system_url"],
        "UPDATE patients SET clinic_file_number = 401 WHERE id = %s AND tenant_id = %s",
        (pat_id, tid),
    )
    _run_async(_run_concurrent_race("refund", 778))

    after_adj = _restricted_read(
        pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,)
    )[0][0]
    assert after_adj == before_adj
    _assert_no_intents(pg15_env["app_url"], tid, race_keys)
    audit_count = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'patient_account_adjustment'",
        (tid,),
    )[0][0]
    assert audit_count == before_adj


def test_r004_tenant_isolation_soft_deleted_and_rbac_authorization(pg15_env):
    c1 = _seed_clinic(pg15_env["system_url"], tag="r004iso1", with_reception=True)
    c2 = _seed_clinic(pg15_env["system_url"], tag="r004iso2")
    t1, t2 = c1["tenant_id"], c2["tenant_id"]

    pat_active = _seed_patient(pg15_env["system_url"], tenant_id=t1, name="Active T1", clinic_file_number=501)
    pat_deleted = _seed_patient(
        pg15_env["system_url"], tenant_id=t1, name="Deleted T1", clinic_file_number=502, is_deleted=True
    )
    _seed_treatment(pg15_env["system_url"], tenant_id=t1, patient_id=pat_active, doctor_id=c1["doctor_id"], cost=Decimal("1000.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=t1, patient_id=pat_active, doctor_id=c1["doctor_id"], amount=Decimal("500.00"), receipt_number=1)

    t1_keys: list[str] = []
    t2_keys: list[str] = []

    async def _run():
        from backend.main import app

        adm1, csrf1 = await _login_client(c1["admin_username"])
        adm2, csrf2 = await _login_client(c2["admin_username"])
        doc1, csrf_doc = await _login_client(c1["doctor_username"])
        rec1, csrf_rec = await _login_client(c1["reception_username"])
        anon = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
        try:
            for endpoint in ("discount", "refund"):
                # 1. Cross-tenant admin (both matching and wrong file number) -> 404
                for exp_file in (501, 99999):
                    k = f"r004-xt-{endpoint}-{uuid.uuid4().hex[:8]}"
                    t2_keys.append(k)
                    r = await adm2.post(
                        f"/api/v1/patient-adjustments/{endpoint}",
                        headers=_v2_headers(k, csrf_token=csrf2),
                        json={"patient_id": pat_active, "expected_clinic_file_number": exp_file, "amount": 50},
                    )
                    assert r.status_code == 404, f"Cross-tenant {endpoint}/{exp_file} got {r.status_code}: {r.text}"

                # 2. Soft-deleted patient -> 404
                k_del = f"r004-del-{endpoint}-{uuid.uuid4().hex[:8]}"
                t1_keys.append(k_del)
                r_del = await adm1.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(k_del, csrf_token=csrf1),
                    json={"patient_id": pat_deleted, "expected_clinic_file_number": 502, "amount": 50},
                )
                assert r_del.status_code == 404, f"Soft-deleted {endpoint} got {r_del.status_code}: {r_del.text}"

                # 3. Unauthorized roles (doctor & receptionist, both matching and wrong identity) -> 403
                for role_client, role_csrf, role_name in (
                    (doc1, csrf_doc, "doctor"),
                    (rec1, csrf_rec, "receptionist"),
                ):
                    for exp_file in (501, 99999):
                        k_rb = f"r004-rb-{role_name[:3]}-{endpoint}-{uuid.uuid4().hex[:8]}"
                        t1_keys.append(k_rb)
                        r_rb = await role_client.post(
                            f"/api/v1/patient-adjustments/{endpoint}",
                            headers=_v2_headers(k_rb, csrf_token=role_csrf),
                            json={"patient_id": pat_active, "expected_clinic_file_number": exp_file, "amount": 50},
                        )
                        assert r_rb.status_code == 403, f"{role_name} {endpoint}/{exp_file} got {r_rb.status_code}"

                # 4. Unauthenticated without CSRF -> 403 (CSRF middleware); with CSRF -> 401 (auth)
                r_anon_no_csrf = await anon.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(),
                    json={"patient_id": pat_active, "expected_clinic_file_number": 501, "amount": 50},
                )
                assert r_anon_no_csrf.status_code == 403, f"Unauth (no CSRF) {endpoint} got {r_anon_no_csrf.status_code}"
                anon_csrf = f"anon-csrf-{uuid.uuid4().hex[:12]}"
                r_anon_with_csrf = await anon.post(
                    f"/api/v1/patient-adjustments/{endpoint}",
                    headers=_v2_headers(csrf_token=anon_csrf),
                    cookies={"csrf_token": anon_csrf},
                    json={"patient_id": pat_active, "expected_clinic_file_number": 501, "amount": 50},
                )
                assert r_anon_with_csrf.status_code == 401, f"Unauth (with CSRF) {endpoint} got {r_anon_with_csrf.status_code}"
        finally:
            await adm1.aclose()
            await adm2.aclose()
            await doc1.aclose()
            await rec1.aclose()
            await anon.aclose()

    _run_async(_run())

    for tid, keys in ((t1, t1_keys), (t2, t2_keys)):
        assert (
            _restricted_read(
                pg15_env["app_url"], tid, "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s", (tid,)
            )[0][0]
            == 0
        )
        _assert_no_intents(pg15_env["app_url"], tid, keys)


def test_r004_bool_and_float_expected_identity_rejected_422_zero_mutation(pg15_env):
    """JSON booleans (true/false) and floats (1.0/1.5) must never coerce to int clinic_file_number."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r004bool")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]

    p1 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="File One", clinic_file_number=1)
    p2 = _seed_patient(pg15_env["system_url"], tenant_id=tid, name="File Two", clinic_file_number=2)
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, cost=Decimal("1000.00"))
    _seed_treatment(pg15_env["system_url"], tenant_id=tid, patient_id=p2, doctor_id=doc_id, cost=Decimal("500.00"))
    _seed_payment(pg15_env["system_url"], tenant_id=tid, patient_id=p1, doctor_id=doc_id, amount=Decimal("500.00"), receipt_number=1)

    rejected_keys: list[str] = []
    valid_keys: list[str] = []

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            # 1. discount & refund: true, false, 1.0, 1.5 -> HTTP 422
            for endpoint, amount in (("discount", 100), ("refund", 50)):
                for bad_val in (True, False, 1.0, 1.5):
                    k = f"r004-type-{endpoint}-{uuid.uuid4().hex[:8]}"
                    rejected_keys.append(k)
                    res = await client.post(
                        f"/api/v1/patient-adjustments/{endpoint}",
                        headers=_v2_headers(k, csrf_token=csrf),
                        json={"patient_id": p1, "expected_clinic_file_number": bad_val, "amount": amount},
                    )
                    assert res.status_code == 422, (
                        f"{endpoint} expected_clinic_file_number={bad_val!r} expected 422, got {res.status_code}: {res.text}"
                    )

            # 2. payments: true, 1.0 -> HTTP 422
            for bad_val in (True, 1.0):
                k = f"r004-type-pay-{uuid.uuid4().hex[:8]}"
                rejected_keys.append(k)
                res = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(k, csrf_token=csrf),
                    json={"patient_id": p1, "expected_clinic_file_number": bad_val, "amount": 50},
                )
                assert res.status_code == 422, (
                    f"payments expected_clinic_file_number={bad_val!r} expected 422, got {res.status_code}: {res.text}"
                )

            # 3. transfer source & destination: bool/float -> HTTP 422
            for bad_val in (True, 1.0):
                k_src = f"r004-type-trsrc-{uuid.uuid4().hex[:8]}"
                rejected_keys.append(k_src)
                res_src = await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=_v2_headers(k_src, csrf_token=csrf),
                    json={
                        "source_patient_id": p1,
                        "source_expected_clinic_file_number": bad_val,
                        "destination_patient_id": p2,
                        "destination_expected_clinic_file_number": 2,
                        "amount": 50,
                    },
                )
                assert res_src.status_code == 422, (
                    f"transfer source={bad_val!r} expected 422, got {res_src.status_code}: {res_src.text}"
                )

            for bad_val in (True, 2.0):
                k_dst = f"r004-type-trdst-{uuid.uuid4().hex[:8]}"
                rejected_keys.append(k_dst)
                res_dst = await client.post(
                    "/api/v1/patient-adjustments/transfer",
                    headers=_v2_headers(k_dst, csrf_token=csrf),
                    json={
                        "source_patient_id": p1,
                        "source_expected_clinic_file_number": 1,
                        "destination_patient_id": p2,
                        "destination_expected_clinic_file_number": bad_val,
                        "amount": 50,
                    },
                )
                assert res_dst.status_code == 422, (
                    f"transfer destination={bad_val!r} expected 422, got {res_dst.status_code}: {res_dst.text}"
                )

            # Verify zero persisted side effects before positive controls
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s",
                    (tid,),
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM payments WHERE tenant_id = %s",
                    (tid,),
                )[0][0]
                == 1
            )
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type IN ('patient_account_adjustment', 'patient_account_transfer')",
                    (tid,),
                )[0][0]
                == 0
            )
            _assert_no_intents(pg15_env["app_url"], tid, rejected_keys)

            pre_sum = (await client.get(f"/api/v1/patient-adjustments/patient/{p1}")).json()["data"]["summary"]
            assert Decimal(str(pre_sum["net_invoiced"])) == Decimal("1000.00")
            assert Decimal(str(pre_sum["net_paid"])) == Decimal("500.00")

            # 4. Positive controls on clinic_file_number=1 (int 1 & Arabic-Indic "١")
            k_d = f"r004-type-okd-{uuid.uuid4().hex[:8]}"
            k_r = f"r004-type-okr-{uuid.uuid4().hex[:8]}"
            valid_keys.extend([k_d, k_r])

            ok_d = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(k_d, csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": 1, "amount": 100},
            )
            assert ok_d.status_code == 200, ok_d.text

            ok_r = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(k_r, csrf_token=csrf),
                json={"patient_id": p1, "expected_clinic_file_number": "١", "amount": 50},
            )
            assert ok_r.status_code == 200, ok_r.text

            post_sum = (await client.get(f"/api/v1/patient-adjustments/patient/{p1}")).json()["data"]["summary"]
            assert Decimal(str(post_sum["net_invoiced"])) == Decimal("900.00")
            assert Decimal(str(post_sum["net_paid"])) == Decimal("450.00")
            assert Decimal(str(post_sum["outstanding_balance"])) == Decimal("450.00")
        finally:
            await client.aclose()

    _run_async(_run())

    assert (
        _restricted_read(
            pg15_env["app_url"],
            tid,
            "SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = %s",
            (tid,),
        )[0][0]
        == 2
    )
    valid_intents = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT idempotency_key, status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = ANY(%s)",
        (tid, valid_keys),
    )
    assert len(valid_intents) == 2 and all(st == "completed" for _, st in valid_intents)
    _assert_no_intents(pg15_env["app_url"], tid, rejected_keys)
