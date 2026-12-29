"""Phase 1 §M.4 (R-007) Atomic Financial Intent Commits PG15 Regression Suite.

Covers all 9 previously split-commit v2 financial workflows:
  - adjustment.discount
  - adjustment.refund
  - adjustment.transfer
  - salary.create
  - salary.reverse
  - lab_payment.create
  - installment.plan.create
  - installment.collect
  - installment.allocate

Verifies against disposable PostgreSQL 15 + restricted NOBYPASSRLS role + real
FastAPI/auth/CSRF (zero dependency_overrides, zero production fault hooks):
  1. Single-commit success ownership, audit, secondary effects, post-commit cache
     invalidation ordering, and exact replay (0 commits, 0 invalidations).
  2. Fault AFTER complete_intent and BEFORE db.commit() rolls back all primary,
     audit, secondary, and intent rows with 0 cache effects; same-key retry
     commits exactly once; third call replays with 0 duplicates.
  3. Fault BEFORE complete_intent rolls back all primary, audit, secondary, and
     intent rows with 0 cache effects; same-key retry commits once + replays.
  4. Early exits / business exceptions after reservation leave 0 business, audit,
     secondary, intent, or cache effects.
  5. Direct service callers (commit=True, defer_post_commit_effects=False) and
     non-v2 HTTP callers preserve existing behavior.
  6. Real PG15 concurrency: same-key winner-commits/loser-replays, same-key
     winner-rolls-back/loser-commits, and distinct-key cap races.
  7. RBAC and cross-tenant rejection leave 0 commits, intents, or mutations.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from fastapi import HTTPException

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r007-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R007!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None

ALL_WORKFLOWS = [
    "adjustment.discount",
    "adjustment.refund",
    "adjustment.transfer",
    "salary.create",
    "salary.reverse",
    "lab_payment.create",
    "installment.plan.create",
    "installment.collect",
    "installment.allocate",
]

EXPECTED_AUDIT_DELTA = {
    "adjustment.discount": 1,
    "adjustment.refund": 1,
    "adjustment.transfer": 1,
    "salary.create": 1,
    "salary.reverse": 1,
    "lab_payment.create": 0,  # out of R-007 scope (no audit log currently in lab_payment.create)
    "installment.plan.create": 1,
    "installment.collect": 1,
    "installment.allocate": 0,  # out of R-007 scope (no audit log currently in installment.allocate)
}

EXPECTED_CACHE_INVALIDATIONS = {
    "adjustment.discount": 1,
    "adjustment.refund": 1,
    "adjustment.transfer": 1,
    "salary.create": 1,
    "salary.reverse": 1,
    "lab_payment.create": 1,
    "installment.plan.create": 0,
    "installment.collect": 1,
    "installment.allocate": 0,
}

CACHE_PATCH_TARGETS = [
    "backend.services.cache_service",
    "backend.routers.patient_adjustments",
    "backend.services.patient_account_adjustment_service",
    "backend.routers.accounting",
    "backend.services.accounting_service",
    "backend.routers.laboratories",
    "backend.services.lab_service",
    "backend.routers.installments",
    "backend.crud.billing",
]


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


def _run_async(coro):
    async def _runner():
        from backend.database import async_engine, system_async_engine

        try:
            return await coro
        finally:
            await async_engine.dispose()
            if system_async_engine is not None:
                await system_async_engine.dispose()

    return asyncio.run(_runner())


def _v2_headers(
    idem_key: str,
    *,
    csrf_token: str | None = None,
    restore_epoch: int = 0,
) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": idem_key,
        "X-Tenant-Restore-Epoch": str(restore_epoch),
    }
    if csrf_token:
        headers["X-CSRF-Token"] = csrf_token
    return headers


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


def _seed_clinic(
    system_url: str,
    *,
    tag: str,
    installments_enabled: bool = True,
    staff_salary: Decimal = Decimal("1000.00"),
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
                (f"R007 Clinic {suffix}",),
            )
            tid = int(cur.fetchone()[0])

            admin_user = f"adm_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R007 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tid, admin_user, f"{admin_user}@test.invalid", pw_hash),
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
                ) VALUES (%s, %s, %s, %s, 'R007 Doctor', 'doctor', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 30, 0, 0)
                RETURNING id
                """,
                (tid, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doctor_id = int(cur.fetchone()[0])

            rec_user = f"rec_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R007 Staff', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, %s, 0)
                RETURNING id
                """,
                (tid, rec_user, f"{rec_user}@test.invalid", pw_hash, staff_salary),
            )
            staff_id = int(cur.fetchone()[0])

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
                    (tid,),
                )
                cur.execute(
                    "INSERT INTO tenant_features (tenant_id, feature_key, is_enabled) VALUES (%s, 'installments', TRUE)",
                    (tid,),
                )
        conn.commit()

    return {
        "tenant_id": tid,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doctor_id,
        "doctor_username": doc_user,
        "staff_id": staff_id,
        "staff_username": rec_user,
    }


def _seed_workflow_fixture(pg15_env: dict[str, str], workflow: str) -> dict[str, Any]:
    """Seed one isolated clinic with rich commission/payment/lab/installment fixtures."""
    sys_url = pg15_env["system_url"]
    clinic = _seed_clinic(sys_url, tag=workflow.replace(".", "_")[:10])
    tid = clinic["tenant_id"]
    admin_id = clinic["admin_id"]
    doc_id = clinic["doctor_id"]
    staff_id = clinic["staff_id"]

    p1 = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
            VALUES (%s, 'R007 P1', '01070000101', 101, %s, FALSE, 1, NOW())
            RETURNING id
            """,
            (tid, doc_id),
            fetch=True,
        )[0][0]
    )
    p2 = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, assigned_doctor_id, is_deleted, version, created_at)
            VALUES (%s, 'R007 P2', '01070000102', 102, %s, FALSE, 1, NOW())
            RETURNING id
            """,
            (tid, doc_id),
            fetch=True,
        )[0][0]
    )
    tx_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
            VALUES (%s, %s, %s, 'Crown', 1000.00, 0, NOW(), 'Completed', FALSE)
            RETURNING id
            """,
            (tid, p1, doc_id),
            fetch=True,
        )[0][0]
    )
    pay_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided)
            VALUES (%s, %s, %s, 1000.00, NOW(), 1, FALSE)
            RETURNING id
            """,
            (tid, p1, doc_id),
            fetch=True,
        )[0][0]
    )
    _system_exec(
        sys_url,
        """
        INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
        VALUES (%s, 'payment_receipt', 1, NOW())
        ON CONFLICT (tenant_id, kind) DO UPDATE SET last_issued = 1
        """,
        (tid,),
    )

    async def _seed_commission():
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.commission_service import CommissionService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            svc = CommissionService(db, tid)
            await svc.create_policy(
                doctor_id=doc_id,
                model="earned_allocations",
                rate=Decimal("0.30"),
                effective_from=date(2026, 1, 1),
                policy_ref=f"r007-{tid}",
            )
            await svc.allocate_payment(pay_id, commit=True)

    _run_async(_seed_commission())

    salary_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO salary_payments (tenant_id, user_id, month, amount, allowances, bonuses, deductions, overtime, net_amount, payment_date, is_partial, days_worked, is_reversed)
            VALUES (%s, %s, '2026-11', 500.00, 0, 0, 0, 0, 500.00, NOW(), FALSE, 30, FALSE)
            RETURNING id
            """,
            (tid, staff_id),
            fetch=True,
        )[0][0]
    )
    lab_id = int(
        _system_exec(
            sys_url,
            "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'R007 Lab', TRUE, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )
    lab_order_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO lab_orders (tenant_id, laboratory_id, patient_id, work_type, cost, price_to_patient, supplier_credit_amount, status, revision_count, order_date)
            VALUES (%s, %s, %s, 'Crown', 500.00, 500.00, 0, 'completed', 0, NOW())
            RETURNING id
            """,
            (tid, lab_id, p1),
            fetch=True,
        )[0][0]
    )
    plan_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO installment_plans (tenant_id, patient_id, title, total_amount, down_payment, status, created_by_user_id, created_at, updated_at)
            VALUES (%s, %s, 'R007 Plan', 1000.00, 0, 'active', %s, NOW(), NOW())
            RETURNING id
            """,
            (tid, p1, admin_id),
            fetch=True,
        )[0][0]
    )
    item_id = int(
        _system_exec(
            sys_url,
            """
            INSERT INTO installment_items (tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment, created_at, updated_at)
            VALUES (%s, %s, 1, CURRENT_DATE + INTERVAL '10 days', 1000.00, FALSE, NOW(), NOW())
            RETURNING id
            """,
            (tid, plan_id),
            fetch=True,
        )[0][0]
    )

    return {
        **clinic,
        "p1": p1,
        "p2": p2,
        "tx_id": tx_id,
        "pay_id": pay_id,
        "salary_id": salary_id,
        "lab_id": lab_id,
        "lab_order_id": lab_order_id,
        "plan_id": plan_id,
        "item_id": item_id,
    }


def _snapshot(app_url: str, fx: dict[str, Any]) -> dict[str, Any]:
    tid = fx["tenant_id"]
    return {
        "adjustments": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM patient_account_adjustments WHERE tenant_id = %s",
            (tid,),
        )[0],
        "salaries": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_reversed THEN 1 ELSE 0 END), 0) FROM salary_payments WHERE tenant_id = %s",
            (tid,),
        )[0],
        "lab_payments": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM lab_payments WHERE tenant_id = %s",
            (tid,),
        )[0],
        "installment_plans": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*) FROM installment_plans WHERE tenant_id = %s",
            (tid,),
        )[0][0],
        "installment_plan_status": _restricted_read(
            app_url,
            tid,
            "SELECT status FROM installment_plans WHERE tenant_id = %s AND id = %s",
            (tid, fx["plan_id"]),
        )[0][0],
        "installment_items": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*) FROM installment_items WHERE tenant_id = %s",
            (tid,),
        )[0][0],
        "installment_allocations": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM installment_payment_allocations WHERE tenant_id = %s",
            (tid,),
        )[0],
        "payments": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payments WHERE tenant_id = %s",
            (tid,),
        )[0],
        "payment_allocations": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM payment_allocations WHERE tenant_id = %s",
            (tid,),
        )[0],
        "commission_postings": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*), COALESCE(SUM(delta_amount), 0) FROM doctor_commission_postings WHERE tenant_id = %s",
            (tid,),
        )[0],
        "receipt_counter": _restricted_read(
            app_url,
            tid,
            "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = %s AND kind = 'payment_receipt'",
            (tid,),
        )[0][0],
        "audit_logs": _restricted_read(
            app_url,
            tid,
            "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s",
            (tid,),
        )[0][0],
        "intents": _restricted_read(
            app_url,
            tid,
            "SELECT status, COUNT(*) FROM financial_intents WHERE tenant_id = %s GROUP BY status ORDER BY status",
            (tid,),
        ),
    }


async def _call_workflow(
    client: httpx.AsyncClient,
    workflow: str,
    fx: dict[str, Any],
    *,
    headers: dict[str, str],
) -> httpx.Response:
    if workflow == "adjustment.discount":
        return await client.post(
            "/api/v1/patient-adjustments/discount",
            headers=headers,
            json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 200},
        )
    if workflow == "adjustment.refund":
        return await client.post(
            "/api/v1/patient-adjustments/refund",
            headers=headers,
            json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 200},
        )
    if workflow == "adjustment.transfer":
        return await client.post(
            "/api/v1/patient-adjustments/transfer",
            headers=headers,
            json={
                "source_patient_id": fx["p1"],
                "source_expected_clinic_file_number": 101,
                "destination_patient_id": fx["p2"],
                "destination_expected_clinic_file_number": 102,
                "amount": 200,
            },
        )
    if workflow == "salary.create":
        return await client.post(
            "/api/v1/accounting/salaries",
            headers=headers,
            params={"user_id": fx["staff_id"], "month": "2026-12", "amount": 200},
        )
    if workflow == "salary.reverse":
        return await client.post(
            f"/api/v1/accounting/salaries/{fx['salary_id']}/reverse",
            headers=headers,
            json={"reason": "r007 reversal"},
        )
    if workflow == "lab_payment.create":
        return await client.post(
            f"/api/v1/laboratories/{fx['lab_id']}/payments",
            headers=headers,
            json={"amount": 200, "lab_order_id": fx["lab_order_id"]},
        )
    if workflow == "installment.plan.create":
        return await client.post(
            "/api/v1/installments/plans",
            headers=headers,
            json={
                "patient_id": fx["p1"],
                "title": "R007 New Plan",
                "total_amount": "1000.00",
                "down_payment": "0.00",
                "num_installments": 2,
                "first_due_date": (date.today() + timedelta(days=30)).isoformat(),
            },
        )
    if workflow == "installment.collect":
        return await client.post(
            f"/api/v1/installments/plans/{fx['plan_id']}/collect",
            headers=headers,
            json={
                "amount": "1000.00",
                "allocations": [{"installment_item_id": fx["item_id"], "amount": "1000.00"}],
            },
        )
    if workflow == "installment.allocate":
        return await client.post(
            f"/api/v1/installments/plans/{fx['plan_id']}/allocate",
            headers=headers,
            json={
                "payment_id": fx["pay_id"],
                "allocations": [{"installment_item_id": fx["item_id"], "amount": "1000.00"}],
            },
        )
    raise ValueError(f"Unknown workflow: {workflow}")


def _install_observers(monkeypatch, *, fail_after_complete: bool = False, fail_before_complete: bool = False):
    """Instrument session.commit, cache invalidation, and complete_intent (test-only)."""
    import importlib

    from backend.database import CustomAsyncRlsSession
    from backend.services.financial_intent_service import FinancialIntentService

    events: list[tuple[str, Any]] = []
    state = {
        "completed_pending_commit": False,
        "fault_fired": 0,
        "before_fault_fired": 0,
        "fail_after_complete": fail_after_complete,
        "fail_before_complete": fail_before_complete,
    }
    orig_commit = CustomAsyncRlsSession.commit
    orig_complete = FinancialIntentService.complete_intent

    async def _wrapped_complete(db, intent, result_ref):
        if state["fail_before_complete"]:
            state["before_fault_fired"] += 1
            raise RuntimeError("simulated_crash_before_complete_intent")
        res = await orig_complete(db, intent, result_ref)
        events.append(("complete_intent", intent.operation if intent else None))
        state["completed_pending_commit"] = True
        return res

    async def _wrapped_commit(self):
        events.append(("commit_enter", None))
        if state["fail_after_complete"] and state["completed_pending_commit"]:
            state["completed_pending_commit"] = False
            state["fault_fired"] += 1
            raise RuntimeError("simulated_crash_after_complete_before_commit")
        res = await orig_commit(self)
        events.append(("commit", None))
        state["completed_pending_commit"] = False
        return res

    def _wrapped_invalidate(tenant_id):
        events.append(("invalidate", tenant_id))

    monkeypatch.setattr(FinancialIntentService, "complete_intent", staticmethod(_wrapped_complete))
    monkeypatch.setattr(CustomAsyncRlsSession, "commit", _wrapped_commit)
    for mod_name in CACHE_PATCH_TARGETS:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "invalidate_dashboard_cache"):
            monkeypatch.setattr(mod, "invalidate_dashboard_cache", _wrapped_invalidate)

    return events, state


def _assert_committed_effects(workflow: str, before: dict[str, Any], after: dict[str, Any]) -> None:
    assert after["audit_logs"] == before["audit_logs"] + EXPECTED_AUDIT_DELTA[workflow], (
        f"[{workflow}] audit delta mismatch: {before['audit_logs']} -> {after['audit_logs']}"
    )
    assert after["intents"] == [("completed", 1)], f"[{workflow}] intents={after['intents']}"

    if workflow == "adjustment.discount":
        assert after["adjustments"] == (1, Decimal("200.00"))
        assert after["commission_postings"][1] < before["commission_postings"][1]
    elif workflow == "adjustment.refund":
        assert after["adjustments"] == (1, Decimal("200.00"))
        assert after["commission_postings"][1] < before["commission_postings"][1]
    elif workflow == "adjustment.transfer":
        assert after["adjustments"] == (2, Decimal("400.00"))
        assert after["commission_postings"][1] < before["commission_postings"][1]
    elif workflow == "salary.create":
        assert after["salaries"] == (2, 0)
    elif workflow == "salary.reverse":
        assert after["salaries"] == (1, 1)
    elif workflow == "lab_payment.create":
        assert after["lab_payments"] == (1, Decimal("200.00"))
    elif workflow == "installment.plan.create":
        assert after["installment_plans"] == before["installment_plans"] + 1
        assert after["installment_items"] == before["installment_items"] + 2
    elif workflow == "installment.collect":
        assert after["payments"] == (2, Decimal("2000.00"))
        assert after["installment_allocations"] == (1, Decimal("1000.00"))
        assert after["installment_plan_status"] == "completed"
        assert after["receipt_counter"] == before["receipt_counter"] + 1
        assert after["payment_allocations"][0] == before["payment_allocations"][0]
        # Payment 2 (1000) against already-allocated 1000 treatment becomes patient credit (no double-allocation)
        assert after["commission_postings"] == before["commission_postings"]
    elif workflow == "installment.allocate":
        assert after["installment_allocations"] == (1, Decimal("1000.00"))
        assert after["installment_plan_status"] == "completed"


# ---------------------------------------------------------------------------
# 1. Success: 1 durable commit, audit + secondary + post-commit cache, exact replay
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ALL_WORKFLOWS)
def test_r007_success_single_commit_and_exact_replay(pg15_env, monkeypatch, workflow):
    fx = _seed_workflow_fixture(pg15_env, workflow)
    app_url = pg15_env["app_url"]
    events, _ = _install_observers(monkeypatch)
    idem_key = f"r007-ok-{workflow[:8]}-{uuid.uuid4().hex[:10]}"

    async def _run():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            events.clear()
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            r1 = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r1.status_code == 200, f"[{workflow}] {r1.status_code} {r1.text}"
            first_events = list(events)

            events.clear()
            r2 = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r2.status_code == 200, f"[{workflow}] replay {r2.status_code} {r2.text}"
            replay_events = list(events)
            return before_local, r1.json(), r2.json(), first_events, replay_events
        finally:
            await client.aclose()

    before, body1, body2, first_events, replay_events = _run_async(_run())

    commits = [i for i, (k, _) in enumerate(first_events) if k == "commit"]
    invs = [i for i, (k, _) in enumerate(first_events) if k == "invalidate"]
    assert len(commits) == 1, f"[{workflow}] expected 1 commit, got events={first_events}"
    assert len(invs) == EXPECTED_CACHE_INVALIDATIONS[workflow], (
        f"[{workflow}] expected {EXPECTED_CACHE_INVALIDATIONS[workflow]} invalidations, got {first_events}"
    )
    if invs:
        assert all(i > commits[0] for i in invs), (
            f"[{workflow}] cache invalidated before commit: {first_events}"
        )

    after1 = _snapshot(app_url, fx)
    _assert_committed_effects(workflow, before, after1)

    # Replay: 0 commits, 0 invalidations, identical durable state
    assert [k for k, _ in replay_events if k in ("commit", "invalidate")] == [], (
        f"[{workflow}] replay mutated/invalidated: {replay_events}"
    )
    assert body2.get("data") == body1.get("data"), f"[{workflow}] replay body drift"


# ---------------------------------------------------------------------------
# 2. Fault AFTER complete_intent BEFORE commit -> 0 rows/audit/cache -> retry -> replay
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ALL_WORKFLOWS)
def test_r007_fault_after_complete_before_commit_then_same_key_retry(pg15_env, monkeypatch, workflow):
    fx = _seed_workflow_fixture(pg15_env, workflow)
    app_url = pg15_env["app_url"]
    events, state = _install_observers(monkeypatch, fail_after_complete=True)
    idem_key = f"r007-afc-{workflow[:8]}-{uuid.uuid4().hex[:10]}"

    async def _fault():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            events.clear()
            with pytest.raises(RuntimeError, match="simulated_crash_after_complete_before_commit"):
                await _call_workflow(client, workflow, fx, headers=hdr)
            return before_local, list(events)
        finally:
            await client.aclose()

    before, fault_events = _run_async(_fault())
    assert state["fault_fired"] == 1
    after_fault = _snapshot(app_url, fx)
    assert after_fault == before, f"[{workflow}] partial state survived fault: {after_fault} != {before}"
    assert not [e for e in fault_events if e[0] in ("commit", "invalidate")], (
        f"[{workflow}] commit or invalidate leaked on fault: {fault_events}"
    )

    # Now retry cleanly with exact same key, then replay a 3rd time.
    state["fail_after_complete"] = False
    state["completed_pending_commit"] = False

    async def _retry_and_replay():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_retry = _snapshot(app_url, fx)
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            events.clear()
            r_retry = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r_retry.status_code == 200, f"[{workflow}] retry failed: {r_retry.status_code} {r_retry.text}"
            ev_retry = list(events)

            events.clear()
            r_replay = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r_replay.status_code == 200, f"[{workflow}] replay failed: {r_replay.status_code} {r_replay.text}"
            ev_replay = list(events)
            return before_retry, r_retry.json(), r_replay.json(), ev_retry, ev_replay
        finally:
            await client.aclose()

    before_retry, b_retry, b_replay, ev_retry, ev_replay = _run_async(_retry_and_replay())
    assert len([k for k, _ in ev_retry if k == "commit"]) == 1
    assert len([k for k, _ in ev_retry if k == "invalidate"]) == EXPECTED_CACHE_INVALIDATIONS[workflow]
    assert [k for k, _ in ev_replay if k in ("commit", "invalidate")] == []
    assert b_replay.get("data") == b_retry.get("data")
    _assert_committed_effects(workflow, before_retry, _snapshot(app_url, fx))


# ---------------------------------------------------------------------------
# 3. Fault BEFORE complete_intent -> 0 rows/audit/secondary/cache -> retry -> replay
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ALL_WORKFLOWS)
def test_r007_fault_before_complete_full_rollback_and_retry(pg15_env, monkeypatch, workflow):
    fx = _seed_workflow_fixture(pg15_env, workflow)
    app_url = pg15_env["app_url"]
    events, state = _install_observers(monkeypatch, fail_before_complete=True)
    idem_key = f"r007-bfc-{workflow[:8]}-{uuid.uuid4().hex[:10]}"

    async def _fault():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            events.clear()
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            with pytest.raises(RuntimeError, match="simulated_crash_before_complete_intent"):
                await _call_workflow(client, workflow, fx, headers=hdr)
            return before_local, list(events)
        finally:
            await client.aclose()

    before, fault_events = _run_async(_fault())
    assert state["before_fault_fired"] == 1
    assert _snapshot(app_url, fx) == before
    assert not [e for e in fault_events if e[0] in ("commit", "invalidate")]

    state["fail_before_complete"] = False
    state["completed_pending_commit"] = False

    async def _retry():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_retry = _snapshot(app_url, fx)
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            events.clear()
            r1 = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r1.status_code == 200, r1.text
            ev1 = list(events)
            events.clear()
            r2 = await _call_workflow(client, workflow, fx, headers=hdr)
            assert r2.status_code == 200, r2.text
            ev2 = list(events)
            return before_retry, r1.json(), r2.json(), ev1, ev2
        finally:
            await client.aclose()

    before_retry, b1, b2, ev1, ev2 = _run_async(_retry())
    assert len([k for k, _ in ev1 if k == "commit"]) == 1
    assert [k for k, _ in ev2 if k in ("commit", "invalidate")] == []
    assert b1.get("data") == b2.get("data")
    _assert_committed_effects(workflow, before_retry, _snapshot(app_url, fx))


# ---------------------------------------------------------------------------
# 4. Early exits / business exceptions after reservation -> zero orphan intent
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ALL_WORKFLOWS)
def test_r007_early_exit_after_reservation_leaves_zero_orphan_intent(pg15_env, monkeypatch, workflow):
    fx = _seed_workflow_fixture(pg15_env, workflow)
    app_url = pg15_env["app_url"]
    if workflow == "salary.reverse":
        _system_exec(
            pg15_env["system_url"],
            "UPDATE salary_payments SET is_reversed = TRUE, reversed_at = NOW() WHERE tenant_id = %s AND id = %s",
            (fx["tenant_id"], fx["salary_id"]),
        )
    events, _ = _install_observers(monkeypatch)
    idem_key = f"r007-err-{workflow[:8]}-{uuid.uuid4().hex[:10]}"

    async def _run():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            events.clear()
            hdr = _v2_headers(idem_key, csrf_token=csrf)
            if workflow == "adjustment.discount":
                r = await client.post("/api/v1/patient-adjustments/discount", headers=hdr, json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 5000})
                assert r.status_code == 400, r.text
            elif workflow == "adjustment.refund":
                r = await client.post("/api/v1/patient-adjustments/refund", headers=hdr, json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 5000})
                assert r.status_code == 400, r.text
            elif workflow == "adjustment.transfer":
                r = await client.post("/api/v1/patient-adjustments/transfer", headers=hdr, json={"source_patient_id": fx["p1"], "source_expected_clinic_file_number": 101, "destination_patient_id": fx["p2"], "destination_expected_clinic_file_number": 102, "amount": 5000})
                assert r.status_code == 400, r.text
            elif workflow == "salary.create":
                r = await client.post("/api/v1/accounting/salaries", headers=hdr, params={"user_id": fx["staff_id"], "month": "2026-12", "amount": 5000})
                assert r.status_code == 400, r.text
            elif workflow == "salary.reverse":
                r = await client.post(f"/api/v1/accounting/salaries/{fx['salary_id']}/reverse", headers=hdr, json={"reason": "dup"})
                assert r.status_code == 409, r.text
            elif workflow == "lab_payment.create":
                r = await client.post(f"/api/v1/laboratories/{fx['lab_id']}/payments", headers=hdr, json={"amount": 900, "lab_order_id": fx["lab_order_id"]})
                assert r.status_code == 400, r.text
            elif workflow == "installment.plan.create":
                r = await client.post("/api/v1/installments/plans", headers=hdr, json={"patient_id": fx["p1"], "treatment_plan_id": 99999999, "title": "Bad", "total_amount": "500.00", "down_payment": "0.00", "num_installments": 2, "first_due_date": (date.today() + timedelta(days=30)).isoformat()})
                assert r.status_code == 404, r.text
            elif workflow == "installment.collect":
                r = await client.post(f"/api/v1/installments/plans/{fx['plan_id']}/collect", headers=hdr, json={"amount": "1500.00", "allocations": [{"installment_item_id": fx["item_id"], "amount": "1500.00"}]})
                assert r.status_code == 422, r.text
            elif workflow == "installment.allocate":
                r = await client.post(f"/api/v1/installments/plans/{fx['plan_id']}/allocate", headers=hdr, json={"payment_id": fx["pay_id"], "allocations": [{"installment_item_id": fx["item_id"], "amount": "1500.00"}]})
                assert r.status_code == 422, r.text
            return before_local, list(events)
        finally:
            await client.aclose()

    before, ev = _run_async(_run())
    assert not [e for e in ev if e[0] in ("commit", "invalidate")], f"[{workflow}] unexpected side effect: {ev}"
    assert _snapshot(app_url, fx) == before, f"[{workflow}] orphan state left behind"


# ---------------------------------------------------------------------------
# 5. Direct service callers (defaults) & non-v2 HTTP callers preserved
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("workflow", ALL_WORKFLOWS)
def test_r007_direct_service_caller_defaults_unchanged(pg15_env, monkeypatch, workflow):
    from backend import models, schemas
    from backend.database import AsyncSessionLocal, RlsContext
    from backend.schemas.installments import (
        AllocationSpec,
        InstallmentAllocateExistingRequest,
        InstallmentCollectRequest,
        InstallmentPlanCreate,
    )
    from backend.services.accounting_service import AccountingService
    from backend.services.installment_service import (
        allocate_existing_payment,
        collect_installment_payment,
        create_installment_plan,
    )
    from backend.services.lab_service import LabService
    from backend.services.patient_account_adjustment_service import (
        PatientAccountAdjustmentService,
    )

    fx = _seed_workflow_fixture(pg15_env, workflow)
    tid = fx["tenant_id"]
    before = _snapshot(pg15_env["app_url"], fx)
    events, _ = _install_observers(monkeypatch)

    async def _run():
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            admin = await db.get(models.User, fx["admin_id"])
            events.clear()
            if workflow == "adjustment.discount":
                await PatientAccountAdjustmentService(db, tid).create_general_discount(
                    schemas.PatientDiscountCreate(patient_id=fx["p1"], amount=Decimal("200.00")), admin
                )
            elif workflow == "adjustment.refund":
                await PatientAccountAdjustmentService(db, tid).create_refund(
                    schemas.PatientRefundCreate(patient_id=fx["p1"], amount=Decimal("200.00")), admin
                )
            elif workflow == "adjustment.transfer":
                await PatientAccountAdjustmentService(db, tid).create_credit_transfer(
                    schemas.PatientCreditTransferCreate(
                        source_patient_id=fx["p1"],
                        destination_patient_id=fx["p2"],
                        amount=Decimal("200.00"),
                    ),
                    admin,
                )
            elif workflow == "salary.create":
                res = await AccountingService(db, tid).process_salary_payment(
                    fx["staff_id"], admin, "2026-12", 200.0, True, 10, "direct"
                )
                assert res.get("success") is True
            elif workflow == "salary.reverse":
                res = await AccountingService(db, tid).reverse_salary_payment(
                    payment_id=fx["salary_id"], reason="direct", current_user=admin
                )
                assert res.get("success") is True
            elif workflow == "lab_payment.create":
                lp = await LabService(db, tid).create_lab_payment(
                    fx["lab_id"],
                    schemas.LabPaymentCreate(amount=Decimal("200.00"), lab_order_id=fx["lab_order_id"]),
                )
                assert lp.id is not None
            elif workflow == "installment.plan.create":
                pl = await create_installment_plan(
                    db,
                    admin,
                    InstallmentPlanCreate(
                        patient_id=fx["p1"],
                        title="Direct Plan",
                        total_amount=Decimal("1000.00"),
                        down_payment=Decimal("0.00"),
                        num_installments=2,
                        first_due_date=date.today() + timedelta(days=30),
                    ),
                )
                assert pl["id"] is not None
            elif workflow == "installment.collect":
                res = await collect_installment_payment(
                    db,
                    admin,
                    fx["plan_id"],
                    InstallmentCollectRequest(
                        amount=Decimal("1000.00"),
                        allocations=[AllocationSpec(installment_item_id=fx["item_id"], amount=Decimal("1000.00"))],
                    ),
                )
                assert res["payment_id"] is not None
            elif workflow == "installment.allocate":
                pl = await allocate_existing_payment(
                    db,
                    admin,
                    fx["plan_id"],
                    InstallmentAllocateExistingRequest(
                        payment_id=fx["pay_id"],
                        allocations=[AllocationSpec(installment_item_id=fx["item_id"], amount=Decimal("1000.00"))],
                    ),
                )
                assert pl["status"] == "completed"
            return list(events)

    ev = _run_async(_run())
    assert len([k for k, _ in ev if k == "commit"]) == 1, f"[{workflow}] direct events={ev}"
    assert len([k for k, _ in ev if k == "invalidate"]) == EXPECTED_CACHE_INVALIDATIONS[workflow]
    after = _snapshot(pg15_env["app_url"], fx)
    assert after["intents"] == []
    assert after["audit_logs"] == before["audit_logs"] + EXPECTED_AUDIT_DELTA[workflow]


def test_r007_non_v2_http_path_preserves_single_commit(pg15_env, monkeypatch):
    fx = _seed_workflow_fixture(pg15_env, "adjustment.discount")
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "0")
    events, _ = _install_observers(monkeypatch)

    async def _run():
        client, csrf = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            events.clear()
            r = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers={"X-CSRF-Token": csrf} if csrf else {},
                json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 100},
            )
            assert r.status_code == 200, r.text
            return before_local, list(events)
        finally:
            await client.aclose()

    before, ev = _run_async(_run())
    commits = [i for i, (k, _) in enumerate(ev) if k == "commit"]
    invs = [i for i, (k, _) in enumerate(ev) if k == "invalidate"]
    assert len(commits) == 1
    assert len(invs) == 1 and invs[0] > commits[0]
    after = _snapshot(app_url, fx)
    assert after["adjustments"] == (1, Decimal("100.00"))
    assert after["audit_logs"] == before["audit_logs"] + 1
    assert after["intents"] == []


# ---------------------------------------------------------------------------
# 6. Real PG15 concurrency: same-key & distinct-key cap races
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "workflow",
    ["adjustment.discount", "salary.create", "lab_payment.create", "installment.collect"],
)
def test_r007_concurrent_same_key_winner_commits_loser_replays(pg15_env, monkeypatch, workflow):
    from backend.services.financial_intent_service import FinancialIntentService

    fx = _seed_workflow_fixture(pg15_env, workflow)
    app_url = pg15_env["app_url"]
    idem_key = f"r007-cw-{workflow[:6]}-{uuid.uuid4().hex[:10]}"
    orig_complete = FinancialIntentService.complete_intent

    async def _run():
        entered_first = asyncio.Event()
        release_first = asyncio.Event()
        calls = 0

        async def _slow_first(db, intent, result_ref):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered_first.set()
                await release_first.wait()
            return await orig_complete(db, intent, result_ref)

        monkeypatch.setattr(FinancialIntentService, "complete_intent", staticmethod(_slow_first))

        c1, csrf1 = await _login_client(fx["admin_username"])
        c2, csrf2 = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            t1 = asyncio.create_task(
                _call_workflow(c1, workflow, fx, headers=_v2_headers(idem_key, csrf_token=csrf1))
            )
            await asyncio.wait_for(entered_first.wait(), timeout=10.0)
            t2 = asyncio.create_task(
                _call_workflow(c2, workflow, fx, headers=_v2_headers(idem_key, csrf_token=csrf2))
            )
            # Let t2 reach PostgreSQL row lock on financial_intents
            await asyncio.sleep(0.25)
            release_first.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1.status_code == 200, r1.text
            assert r2.status_code == 200, r2.text
            assert r1.json().get("data") == r2.json().get("data")
            return before_local
        finally:
            await c1.aclose()
            await c2.aclose()

    before = _run_async(_run())
    _assert_committed_effects(workflow, before, _snapshot(app_url, fx))


def test_r007_concurrent_same_key_winner_rolls_back_loser_commits_once(pg15_env, monkeypatch):
    from backend.services.financial_intent_service import FinancialIntentService

    fx = _seed_workflow_fixture(pg15_env, "adjustment.discount")
    app_url = pg15_env["app_url"]
    idem_key = f"r007-cr-{uuid.uuid4().hex[:10]}"
    orig_complete = FinancialIntentService.complete_intent

    async def _run():
        entered_first = asyncio.Event()
        release_first = asyncio.Event()
        calls = 0

        async def _fail_first(db, intent, result_ref):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered_first.set()
                await release_first.wait()
                raise RuntimeError("simulated_winner_rollback")
            return await orig_complete(db, intent, result_ref)

        monkeypatch.setattr(FinancialIntentService, "complete_intent", staticmethod(_fail_first))

        c1, csrf1 = await _login_client(fx["admin_username"])
        c2, csrf2 = await _login_client(fx["admin_username"])
        try:
            before_local = _snapshot(app_url, fx)
            t1 = asyncio.create_task(
                _call_workflow(c1, "adjustment.discount", fx, headers=_v2_headers(idem_key, csrf_token=csrf1))
            )
            await asyncio.wait_for(entered_first.wait(), timeout=10.0)
            t2 = asyncio.create_task(
                _call_workflow(c2, "adjustment.discount", fx, headers=_v2_headers(idem_key, csrf_token=csrf2))
            )
            await asyncio.sleep(0.25)
            release_first.set()

            with pytest.raises(RuntimeError, match="simulated_winner_rollback"):
                await t1
            r2 = await t2
            assert r2.status_code == 200, r2.text

            # 3rd call must replay exact committed result with zero duplicates
            r3 = await _call_workflow(c2, "adjustment.discount", fx, headers=_v2_headers(idem_key, csrf_token=csrf2))
            assert r3.status_code == 200, r3.text
            assert r3.json().get("data") == r2.json().get("data")
            return before_local
        finally:
            await c1.aclose()
            await c2.aclose()

    before = _run_async(_run())
    _assert_committed_effects("adjustment.discount", before, _snapshot(app_url, fx))


@pytest.mark.parametrize(
    "case",
    ["refund_cap", "salary_cap", "lab_order_cap", "installment_alloc_cap"],
)
def test_r007_concurrent_distinct_keys_cap_race_leaves_zero_orphans(pg15_env, case):
    workflow_map = {
        "refund_cap": "adjustment.refund",
        "salary_cap": "salary.create",
        "lab_order_cap": "lab_payment.create",
        "installment_alloc_cap": "installment.allocate",
    }
    fx = _seed_workflow_fixture(pg15_env, workflow_map[case])
    app_url = pg15_env["app_url"]
    tid = fx["tenant_id"]

    async def _run():
        c1, csrf1 = await _login_client(fx["admin_username"])
        c2, csrf2 = await _login_client(fx["admin_username"])
        try:
            k1 = f"r007-cap1-{uuid.uuid4().hex[:8]}"
            k2 = f"r007-cap2-{uuid.uuid4().hex[:8]}"
            h1 = _v2_headers(k1, csrf_token=csrf1)
            h2 = _v2_headers(k2, csrf_token=csrf2)
            barrier = asyncio.Barrier(2)

            async def _fire(client, headers):
                await barrier.wait()
                if case == "refund_cap":
                    return await client.post("/api/v1/patient-adjustments/refund", headers=headers, json={"patient_id": fx["p1"], "expected_clinic_file_number": 101, "amount": 700})
                if case == "salary_cap":
                    return await client.post("/api/v1/accounting/salaries", headers=headers, params={"user_id": fx["staff_id"], "month": "2026-12", "amount": 700})
                if case == "lab_order_cap":
                    return await client.post(f"/api/v1/laboratories/{fx['lab_id']}/payments", headers=headers, json={"amount": 400, "lab_order_id": fx["lab_order_id"]})
                return await client.post(f"/api/v1/installments/plans/{fx['plan_id']}/allocate", headers=headers, json={"payment_id": fx["pay_id"], "allocations": [{"installment_item_id": fx["item_id"], "amount": 700}]})

            r1, r2 = await asyncio.gather(_fire(c1, h1), _fire(c2, h2))
            return sorted([r1.status_code, r2.status_code])
        finally:
            await c1.aclose()
            await c2.aclose()

    statuses = _run_async(_run())
    if case == "installment_alloc_cap":
        assert statuses == [200, 422], f"[{case}] got {statuses}"
    else:
        assert statuses == [200, 400], f"[{case}] got {statuses}"

    intents = _restricted_read(
        app_url,
        tid,
        "SELECT status, COUNT(*) FROM financial_intents WHERE tenant_id = %s GROUP BY status",
        (tid,),
    )
    assert intents == [("completed", 1)], f"[{case}] expected exactly 1 completed intent, got {intents}"


# ---------------------------------------------------------------------------
# 7. RBAC & cross-tenant rejection leave zero intents/commits/mutations
# ---------------------------------------------------------------------------
def test_r007_rbac_and_cross_tenant_zero_mutation(pg15_env, monkeypatch):
    fx_a = _seed_workflow_fixture(pg15_env, "adjustment.discount")
    fx_b = _seed_workflow_fixture(pg15_env, "adjustment.discount")
    app_url = pg15_env["app_url"]
    events, _ = _install_observers(monkeypatch)

    async def _run():
        c_staff, csrf_staff = await _login_client(fx_a["staff_username"])
        c_admin_a, csrf_a = await _login_client(fx_a["admin_username"])
        try:
            before_a_local = _snapshot(app_url, fx_a)
            before_b_local = _snapshot(app_url, fx_b)
            events.clear()
            r_rbac = await c_staff.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(f"r007-rbac-{uuid.uuid4().hex[:8]}", csrf_token=csrf_staff),
                json={"patient_id": fx_a["p1"], "expected_clinic_file_number": 101, "amount": 50},
            )
            assert r_rbac.status_code == 403, r_rbac.text

            r_xtenant = await c_admin_a.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(f"r007-xt-{uuid.uuid4().hex[:8]}", csrf_token=csrf_a),
                json={"patient_id": fx_b["p1"], "expected_clinic_file_number": 101, "amount": 50},
            )
            assert r_xtenant.status_code == 404, r_xtenant.text
            return before_a_local, before_b_local, list(events)
        finally:
            await c_staff.aclose()
            await c_admin_a.aclose()

    before_a, before_b, ev = _run_async(_run())
    assert not [e for e in ev if e[0] in ("commit", "invalidate")], f"Unexpected side effects: {ev}"
    assert _snapshot(app_url, fx_a) == before_a
    assert _snapshot(app_url, fx_b) == before_b
    assert isinstance(HTTPException(status_code=403), Exception)
