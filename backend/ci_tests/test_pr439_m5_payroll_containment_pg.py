"""PR-439 M.5 / Amendment 5 PG15 regression suite: payroll physical-deletion containment.

Uses real FastAPI, real auth (``POST /api/v1/auth/token``), CSRF,
``ENFORCE_V2_FINANCIAL_CONTRACT=1``, disposable PostgreSQL 15, restricted
``NOBYPASSRLS`` reads, and exact ``Decimal`` assertions.
"""

from __future__ import annotations

import asyncio
import calendar
import os
import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-m5-payroll-secret-key-at-least-32")

from backend.ci_tests.test_phase0_red_regressions_pg import (
    SYNTH_PASSWORD,
    _get_password_hash,
    _login_client,
    _restricted_read,
    _run_async,
    _seed_clinic,
    _system_exec,
    _v2_headers,
    _verify_pg15_and_roles,
)


@pytest.fixture(scope="module")
def pg15_env():
    """Fail-closed PostgreSQL 15 + restricted-role environment handle."""
    return _verify_pg15_and_roles()


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_user(
    system_url: str,
    *,
    tenant_id: int,
    role: str,
    tag: str,
    fixed_salary: Decimal = Decimal("0.00"),
    hire_date: str | None = None,
) -> dict[str, Any]:
    uname = f"{role[:3]}_{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    rows = _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary,
            per_appointment_fee, hire_date
        ) VALUES (%s, %s, %s, %s, %s, %s, 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, %s, 0, %s)
        RETURNING id
        """,
        (tenant_id, uname, f"{uname}@test.invalid", pw_hash, f"M5 {role}", role, fixed_salary, hire_date),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": uname, "password": SYNTH_PASSWORD}


def _current_utc_month_bounds() -> tuple[str, str, str]:
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    last_day = calendar.monthrange(now.year, now.month)[1]
    return month, f"{month}-01", f"{month}-{last_day:02d}"


def test_payroll_m5_delete_refusal_rbac_tenant_isolation_and_service_guard_pg15(pg15_env):
    """DELETE route stays registered with RBAC + structured 409 refusal; service cannot physically delete."""
    from backend import models
    from backend.services.accounting_service import AccountingService

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic_a = _seed_clinic(sys_url, tag="m5_del_a", with_reception=True)
    clinic_b = _seed_clinic(sys_url, tag="m5_del_b")
    tid_a = clinic_a["tenant_id"]

    acct_a = _seed_user(sys_url, tenant_id=tid_a, role="accountant", tag="m5a")
    staff_a = _seed_user(
        sys_url,
        tenant_id=tid_a,
        role="receptionist",
        tag="m5staff",
        fixed_salary=Decimal("5000.00"),
        hire_date="2025-01-01",
    )
    month, _, _ = _current_utc_month_bounds()

    async def _run():
        from backend.core.financial_containment import SalaryPaymentDeletionBlockedError
        from backend.main import app

        unauth = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        admin_a, csrf_a = await _login_client(clinic_a["admin_username"])
        admin_b, csrf_b = await _login_client(clinic_b["admin_username"])
        rec_a, csrf_rec = await _login_client(clinic_a["reception_username"])
        doc_a, csrf_doc = await _login_client(clinic_a["doctor_username"])
        acct_cli, csrf_acct = await _login_client(acct_a["username"])
        try:
            # Create a real salary payment in Tenant A via v2 POST.
            created = await admin_a.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(csrf_token=csrf_a),
                params={
                    "user_id": staff_a["id"],
                    "month": month,
                    "amount": 2000,
                    "is_partial": True,
                },
            )
            assert created.status_code == 200, created.text
            sal_id = int(created.json()["data"]["payment_id"])

            intents_before = _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s",
                (tid_a,),
            )[0][0]

            # 1) Unauthenticated DELETE rejected (403 CSRF without token, 401 with invalid Bearer).
            r_unauth_csrf = await unauth.delete(f"/api/v1/accounting/salaries/{sal_id}")
            assert r_unauth_csrf.status_code == 403, r_unauth_csrf.text
            r_unauth = await unauth.delete(
                f"/api/v1/accounting/salaries/{sal_id}",
                headers={"Authorization": "Bearer invalid-unauthenticated-token"},
            )
            assert r_unauth.status_code == 401, r_unauth.text

            # 2) Unauthorized roles in Tenant A (receptionist, doctor, accountant) -> 403.
            for label, cli, csrf_tok in (
                ("receptionist", rec_a, csrf_rec),
                ("doctor", doc_a, csrf_doc),
                ("accountant", acct_cli, csrf_acct),
            ):
                r_rbac = await cli.delete(
                    f"/api/v1/accounting/salaries/{sal_id}",
                    headers={"X-CSRF-Token": csrf_tok},
                )
                assert r_rbac.status_code == 403, f"{label} got {r_rbac.status_code}: {r_rbac.text}"

            # 3) Authorized Tenant A admin DELETE -> structured 409 directing to POST reverse.
            r_admin = await admin_a.delete(
                f"/api/v1/accounting/salaries/{sal_id}",
                headers={"X-CSRF-Token": csrf_a},
            )
            assert r_admin.status_code == 409, r_admin.text
            detail_a = r_admin.json()["detail"]
            assert detail_a["code"] == "salary_payment_delete_disabled_use_reverse"
            assert detail_a["action"] == "POST /api/v1/accounting/salaries/{payment_id}/reverse"
            assert "reverse" in detail_a["message"].lower()

            # 4) Cross-tenant Tenant B admin DELETE -> 409 (no existence leak, zero mutation on Tenant A).
            r_cross = await admin_b.delete(
                f"/api/v1/accounting/salaries/{sal_id}",
                headers={"X-CSRF-Token": csrf_b},
            )
            assert r_cross.status_code == 409, r_cross.text
            detail_b = r_cross.json()["detail"]
            assert detail_b["code"] == "salary_payment_delete_disabled_use_reverse"
            assert detail_b["action"] == "POST /api/v1/accounting/salaries/{payment_id}/reverse"

            # 5) Direct service bypass must raise SalaryPaymentDeletionBlockedError without deleting.
            engine = create_async_engine(_async_url(app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    await db.execute(text("SELECT set_config('rls.bypass_rls', 'false', true)"))
                    await db.execute(
                        text("SELECT set_config('rls.tenant_id', :tid, true)"),
                        {"tid": str(tid_a)},
                    )
                    admin_obj = await db.get(models.User, clinic_a["admin_id"])
                    svc = AccountingService(db, tid_a)
                    with pytest.raises(SalaryPaymentDeletionBlockedError) as exc_svc:
                        await svc.remove_salary_payment(sal_id, admin_obj)
                    assert exc_svc.value.code == "salary_payment_delete_disabled_use_reverse"
            finally:
                await engine.dispose()

            # 6) Verify row intact, zero delete audit logs, zero extra intents.
            rows = _restricted_read(
                app_url,
                tid_a,
                "SELECT id, amount, is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid_a, sal_id),
            )
            assert len(rows) == 1
            assert int(rows[0][0]) == sal_id
            assert Decimal(str(rows[0][1])) == Decimal("2000.00")
            assert rows[0][2] is False

            del_audits = _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'delete'",
                (tid_a,),
            )[0][0]
            assert del_audits == 0

            intents_after = _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s",
                (tid_a,),
            )[0][0]
            assert intents_after == intents_before
        finally:
            await unauth.aclose()
            await admin_a.aclose()
            await admin_b.aclose()
            await rec_a.aclose()
            await doc_a.aclose()
            await acct_cli.aclose()

    _run_async(_run())


def test_payroll_m5_sibling_installment_preservation_exact_undo_and_activity_pg15(pg15_env):
    """Hand-worked arithmetic:
    - Fixed salary: 5,000.00
    - Installment 1: base 2,000.00 + allowances 150.00 = net 2,150.00 (partial)
    - Installment 2: base 3,000.00 + bonuses 250.00 - deductions 50.00 = net 3,200.00 (full completion)
    - Total before reversal: paid_net = 5,350.00, paid_base = 5,000.00, remaining = 0.00, status = paid
    - After reversing Installment 1 only: paid_net = 3,200.00, paid_base = 3,000.00, remaining = 2,000.00, status = partial
      (sibling Installment 2 preserved; Activity outflow = 3,000.00 base amount)
    - After reversing Installment 2: paid_net = 0.00, paid_base = 0.00, remaining = 5,000.00, status = unpaid
      (both historical rows preserved with is_reversed = TRUE)
    - Exact undo re-payment of 5,000.00 succeeds -> status = paid, 3 total rows (2 reversed + 1 active)
    """
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic = _seed_clinic(sys_url, tag="m5_sib")
    tid = clinic["tenant_id"]
    staff = _seed_user(
        sys_url,
        tenant_id=tid,
        role="receptionist",
        tag="m5sib",
        fixed_salary=Decimal("5000.00"),
        hire_date="2025-01-01",
    )
    month, start_date, end_date = _current_utc_month_bounds()

    async def _run():
        admin, csrf = await _login_client(clinic["admin_username"])
        try:
            # Installment 1: 2000 + 150 allowances = 2150.00 net
            r1 = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(csrf_token=csrf),
                params={
                    "user_id": staff["id"],
                    "month": month,
                    "amount": 2000,
                    "allowances": 150,
                    "is_partial": True,
                },
            )
            assert r1.status_code == 200, r1.text
            sal1_id = int(r1.json()["data"]["payment_id"])

            # Installment 2: 3000 + 250 bonuses - 50 deductions = 3200.00 net
            r2 = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(csrf_token=csrf),
                params={
                    "user_id": staff["id"],
                    "month": month,
                    "amount": 3000,
                    "bonuses": 250,
                    "deductions": 50,
                    "is_partial": False,
                },
            )
            assert r2.status_code == 200, r2.text
            sal2_id = int(r2.json()["data"]["payment_id"])

            async def _get_emp():
                res = await admin.get("/api/v1/accounting/salaries", params={"month": month})
                assert res.status_code == 200, res.text
                return next(e for e in res.json()["data"]["employees"] if e["id"] == staff["id"])

            async def _get_salaries_paid_summary():
                res = await admin.get(
                    "/api/v1/accounting/comprehensive-stats",
                    params={"start_date": start_date, "end_date": end_date},
                )
                assert res.status_code == 200, res.text
                return Decimal(str(res.json()["data"]["deductions"]["salaries_paid"]))

            async def _get_salary_activity():
                res = await admin.get(
                    "/api/v1/accounting/activity",
                    params={"start_date": start_date, "end_date": end_date, "types": "salary"},
                )
                assert res.status_code == 200, res.text
                return res.json()["data"]

            # Baseline checks before any reversal.
            emp0 = await _get_emp()
            assert Decimal(str(emp0["paid_amount"])) == Decimal("5350.00")
            assert Decimal(str(emp0["paid_base_amount"])) == Decimal("5000.00")
            assert Decimal(str(emp0["remaining_amount"])) == Decimal("0.00")
            assert emp0["status"] == "paid"
            assert emp0["is_paid"] is True
            assert len(emp0["payments"]) == 2
            assert await _get_salaries_paid_summary() == Decimal("5350.00")
            act0 = await _get_salary_activity()
            assert act0["total_count"] == 2
            assert Decimal(str(act0["total_outflow"])) == Decimal("5000.00")

            # DELETE refused on Installment 1; sums and rows unchanged.
            r_del = await admin.delete(f"/api/v1/accounting/salaries/{sal1_id}")
            assert r_del.status_code == 409, r_del.text
            assert (await _get_emp())["status"] == "paid"
            assert await _get_salaries_paid_summary() == Decimal("5350.00")

            # Reverse ONLY Installment 1.
            rev1 = await admin.post(
                f"/api/v1/accounting/salaries/{sal1_id}/reverse",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "Installment 1 correction"},
            )
            assert rev1.status_code == 200, rev1.text
            rev1_data = rev1.json()["data"]["payment"]
            assert rev1_data["id"] == sal1_id
            assert rev1_data["is_reversed"] is True
            assert rev1_data["reversal_reason"] == "Installment 1 correction"

            db_rows_after_1 = _restricted_read(
                app_url,
                tid,
                """
                SELECT id, amount, net_amount, is_reversed, reversed_at, reversal_reason
                FROM salary_payments
                WHERE tenant_id = %s
                ORDER BY id
                """,
                (tid,),
            )
            assert len(db_rows_after_1) == 2
            row1, row2 = db_rows_after_1[0], db_rows_after_1[1]
            assert int(row1[0]) == sal1_id
            assert row1[3] is True
            assert row1[4] is not None
            assert row1[5] == "Installment 1 correction"
            assert int(row2[0]) == sal2_id
            assert Decimal(str(row2[1])) == Decimal("3000.00")
            assert Decimal(str(row2[2])) == Decimal("3200.00")
            assert row2[3] is False

            aud_rev1 = _restricted_read(
                app_url,
                tid,
                """
                SELECT COUNT(*) FROM audit_logs
                WHERE tenant_id = %s AND entity_type = 'salary_payment'
                  AND action = 'reverse' AND entity_id = %s
                """,
                (tid, sal1_id),
            )[0][0]
            assert aud_rev1 == 1
            aud_del = _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'delete'",
                (tid,),
            )[0][0]
            assert aud_del == 0
            bad_intents = _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'",
                (tid,),
            )[0][0]
            assert bad_intents == 0

            emp1 = await _get_emp()
            assert Decimal(str(emp1["paid_amount"])) == Decimal("3200.00")
            assert Decimal(str(emp1["paid_base_amount"])) == Decimal("3000.00")
            assert Decimal(str(emp1["remaining_amount"])) == Decimal("2000.00")
            assert emp1["status"] == "partial"
            assert emp1["is_paid"] is False
            assert emp1["payment"] is not None
            assert emp1["payment"]["id"] == sal2_id
            assert len(emp1["payments"]) == 2
            assert await _get_salaries_paid_summary() == Decimal("3200.00")
            act1 = await _get_salary_activity()
            assert act1["total_count"] == 1
            assert Decimal(str(act1["total_outflow"])) == Decimal("3000.00")
            assert act1["events"][0]["source_id"] == sal2_id

            # Reverse sibling Installment 2 -> full undo.
            rev2 = await admin.post(
                f"/api/v1/accounting/salaries/{sal2_id}/reverse",
                headers=_v2_headers(csrf_token=csrf),
                json={"reason": "Full month undo"},
            )
            assert rev2.status_code == 200, rev2.text

            db_rows_after_2 = _restricted_read(
                app_url,
                tid,
                "SELECT id, is_reversed FROM salary_payments WHERE tenant_id = %s ORDER BY id",
                (tid,),
            )
            assert db_rows_after_2 == [(sal1_id, True), (sal2_id, True)]

            emp2 = await _get_emp()
            assert Decimal(str(emp2["paid_amount"])) == Decimal("0.00")
            assert Decimal(str(emp2["paid_base_amount"])) == Decimal("0.00")
            assert Decimal(str(emp2["remaining_amount"])) == Decimal("5000.00")
            assert emp2["status"] == "unpaid"
            assert emp2["is_paid"] is False
            assert emp2["payment"] is None
            assert len(emp2["payments"]) == 2
            assert await _get_salaries_paid_summary() == Decimal("0.00")
            act2 = await _get_salary_activity()
            assert act2["total_count"] == 0
            assert Decimal(str(act2["total_outflow"])) == Decimal("0.00")

            # Re-pay full 5,000.00 after exact undo.
            r3 = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(csrf_token=csrf),
                params={
                    "user_id": staff["id"],
                    "month": month,
                    "amount": 5000,
                    "is_partial": False,
                },
            )
            assert r3.status_code == 200, r3.text
            sal3_id = int(r3.json()["data"]["payment_id"])

            emp3 = await _get_emp()
            assert Decimal(str(emp3["paid_amount"])) == Decimal("5000.00")
            assert Decimal(str(emp3["remaining_amount"])) == Decimal("0.00")
            assert emp3["status"] == "paid"
            assert emp3["is_paid"] is True
            assert emp3["payment"]["id"] == sal3_id
            assert len(emp3["payments"]) == 3
            assert await _get_salaries_paid_summary() == Decimal("5000.00")
        finally:
            await admin.aclose()

    _run_async(_run())


def test_payroll_m5_reverse_v2_contract_rbac_replay_epoch_concurrency_and_locks_pg15(pg15_env):
    """Covers v2 contract (426), RBAC (403), cross-tenant (404), replay/conflict, restore epoch, concurrency, and closed period lock preservation."""
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic_a = _seed_clinic(sys_url, tag="m5_rev_a", with_reception=True)
    clinic_b = _seed_clinic(sys_url, tag="m5_rev_b")
    tid_a = clinic_a["tenant_id"]

    acct_a = _seed_user(sys_url, tenant_id=tid_a, role="accountant", tag="m5ra")
    staff_a = _seed_user(
        sys_url,
        tenant_id=tid_a,
        role="receptionist",
        tag="m5rs",
        fixed_salary=Decimal("9000.00"),
        hire_date="2025-01-01",
    )
    month, _, _ = _current_utc_month_bounds()

    # Seed an existing closed commission_period_locks row for the month.
    _system_exec(
        sys_url,
        """
        INSERT INTO commission_period_locks (tenant_id, period_month, is_closed, closed_at, closed_by_user_id, notes)
        VALUES (%s, %s, TRUE, NOW(), %s, 'M5 preservation check')
        """,
        (tid_a, month, clinic_a["admin_id"]),
    )

    async def _run():
        admin_a, csrf_a = await _login_client(clinic_a["admin_username"])
        admin_b, csrf_b = await _login_client(clinic_b["admin_username"])
        rec_a, csrf_rec = await _login_client(clinic_a["reception_username"])
        doc_a, csrf_doc = await _login_client(clinic_a["doctor_username"])
        acct_cli, csrf_acct = await _login_client(acct_a["username"])
        try:
            async def _create_sal(amount: int) -> int:
                res = await admin_a.post(
                    "/api/v1/accounting/salaries",
                    headers=_v2_headers(csrf_token=csrf_a),
                    params={
                        "user_id": staff_a["id"],
                        "month": month,
                        "amount": amount,
                        "is_partial": True,
                    },
                )
                assert res.status_code == 200, res.text
                return int(res.json()["data"]["payment_id"])

            sal_replay = await _create_sal(1000)
            sal_race = await _create_sal(1500)
            sal_epoch = await _create_sal(2000)

            # 1) Missing v2 contract -> 426, zero mutation.
            no_v2 = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers={"X-CSRF-Token": csrf_a},
                json={"reason": "no v2"},
            )
            assert no_v2.status_code == 426, no_v2.text

            # 2) RBAC on POST reverse -> 403 for receptionist, doctor, accountant.
            for label, cli, csrf_tok in (
                ("receptionist", rec_a, csrf_rec),
                ("doctor", doc_a, csrf_doc),
                ("accountant", acct_cli, csrf_acct),
            ):
                r_rbac = await cli.post(
                    f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                    headers=_v2_headers(csrf_token=csrf_tok),
                    json={"reason": f"{label} attempt"},
                )
                assert r_rbac.status_code == 403, f"{label} got {r_rbac.status_code}: {r_rbac.text}"

            # 3) Cross-tenant reverse -> 404, Tenant A row unreversed.
            r_cross = await admin_b.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers=_v2_headers(csrf_token=csrf_b),
                json={"reason": "cross tenant"},
            )
            assert r_cross.status_code == 404, r_cross.text
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid_a, sal_replay),
            ) == [(False,)]

            # 4) Replay (same key + same reason) & payload conflict (same key + diff reason) & double-reverse (new key).
            idem_key = f"m5-sal-rev-{uuid.uuid4().hex[:10]}"
            rev1 = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "exact replay"},
            )
            assert rev1.status_code == 200, rev1.text

            rev_rep = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "exact replay"},
            )
            assert rev_rep.status_code == 200, rev_rep.text
            assert rev_rep.json()["data"]["payment"]["id"] == sal_replay
            assert rev_rep.json()["data"]["payment"]["is_reversed"] is True
            assert rev_rep.json()["data"]["payment"]["reversal_reason"] == "exact replay"

            rev_conflict = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers=_v2_headers(idem_key, csrf_token=csrf_a),
                json={"reason": "other reason"},
            )
            assert rev_conflict.status_code == 409, rev_conflict.text
            assert rev_conflict.json()["detail"]["code"] == "financial_intent_payload_conflict"

            rev_already = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_replay}/reverse",
                headers=_v2_headers(csrf_token=csrf_a),
                json={"reason": "second attempt"},
            )
            assert rev_already.status_code == 409, rev_already.text

            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND entity_id = %s AND action = 'reverse'",
                (tid_a, sal_replay),
            )[0][0] == 1
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid_a, idem_key),
            ) == [("completed",)]

            # 5) Concurrent double-reverse with distinct keys -> strictly [200, 409].
            barrier = asyncio.Barrier(2)

            async def _race_rev(idx: int):
                cli, csrf_tok = await _login_client(clinic_a["admin_username"])
                try:
                    await barrier.wait()
                    return await cli.post(
                        f"/api/v1/accounting/salaries/{sal_race}/reverse",
                        headers=_v2_headers(csrf_token=csrf_tok),
                        json={"reason": f"race-{idx}"},
                    )
                finally:
                    await cli.aclose()

            rr1, rr2 = await asyncio.gather(_race_rev(1), _race_rev(2))
            assert sorted([rr1.status_code, rr2.status_code]) == [200, 409], (
                f"Expected [200, 409], got [{rr1.status_code}, {rr2.status_code}]"
            )
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND entity_id = %s AND action = 'reverse'",
                (tid_a, sal_race),
            )[0][0] == 1
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND status <> 'completed'",
                (tid_a,),
            )[0][0] == 0

            # 6) DELETE refusal and reversal leave closed commission_period_locks row untouched.
            r_del_lock = await admin_a.delete(
                f"/api/v1/accounting/salaries/{sal_epoch}",
                headers={"X-CSRF-Token": csrf_a},
            )
            assert r_del_lock.status_code == 409
            lock_rows = _restricted_read(
                app_url,
                tid_a,
                "SELECT period_month, is_closed, notes FROM commission_period_locks WHERE tenant_id = %s AND period_month = %s",
                (tid_a, month),
            )
            assert lock_rows == [(month, True, "M5 preservation check")]

            # 7) Restore epoch fence: tenant bumped to epoch=1 -> stale epoch=0 reverse rejected 409.
            _system_exec(sys_url, "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid_a,))
            r_stale = await admin_a.post(
                f"/api/v1/accounting/salaries/{sal_epoch}/reverse",
                headers=_v2_headers(csrf_token=csrf_a, restore_epoch=0),
                json={"reason": "stale epoch"},
            )
            assert r_stale.status_code == 409, r_stale.text
            assert r_stale.json()["detail"]["code"] == "restore_epoch_mismatch"
            assert _restricted_read(
                app_url,
                tid_a,
                "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid_a, sal_epoch),
            ) == [(False,)]
        finally:
            await admin_a.aclose()
            await admin_b.aclose()
            await rec_a.aclose()
            await doc_a.aclose()
            await acct_cli.aclose()

    _run_async(_run())


def test_payroll_m5_create_and_reverse_exact_audit_ids_and_replay_no_duplicate_pg15(pg15_env):
    """Real v2 HTTP salary create and reverse persist exact entity_id, tenant, actor, and target with zero replay duplicates."""
    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic = _seed_clinic(sys_url, tag="m5_aud_id")
    tid = clinic["tenant_id"]
    admin_id = clinic["admin_id"]
    admin_username = clinic["admin_username"]
    staff = _seed_user(
        sys_url,
        tenant_id=tid,
        role="receptionist",
        tag="m5aud",
        fixed_salary=Decimal("5000.00"),
        hire_date="2025-01-01",
    )
    month, _, _ = _current_utc_month_bounds()

    async def _run():
        admin, csrf = await _login_client(admin_username)
        try:
            k_create = f"m5-aud-create-{uuid.uuid4().hex[:10]}"
            params = {
                "user_id": staff["id"],
                "month": month,
                "amount": 2000,
                "is_partial": True,
            }
            r_create = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(k_create, csrf_token=csrf),
                params=params,
            )
            assert r_create.status_code == 200, r_create.text
            sal_id = int(r_create.json()["data"]["payment_id"])
            assert sal_id > 0

            create_audits = _restricted_read(
                app_url,
                tid,
                """
                SELECT entity_id, tenant_id, performed_by_id, performed_by_username, target_user_id
                FROM audit_logs
                WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'
                """,
                (tid,),
            )
            assert create_audits == [(sal_id, tid, admin_id, admin_username, staff["id"])]

            # Idempotent replay must return identical payment_id with zero duplicate create audit rows.
            r_create_rep = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(k_create, csrf_token=csrf),
                params=params,
            )
            assert r_create_rep.status_code == 200, r_create_rep.text
            assert int(r_create_rep.json()["data"]["payment_id"]) == sal_id
            assert len(
                _restricted_read(
                    app_url,
                    tid,
                    "SELECT id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'",
                    (tid,),
                )
            ) == 1

            k_rev = f"m5-aud-rev-{uuid.uuid4().hex[:10]}"
            r_rev = await admin.post(
                f"/api/v1/accounting/salaries/{sal_id}/reverse",
                headers=_v2_headers(k_rev, csrf_token=csrf),
                json={"reason": "Exact audit check"},
            )
            assert r_rev.status_code == 200, r_rev.text

            rev_audits = _restricted_read(
                app_url,
                tid,
                """
                SELECT entity_id, tenant_id, performed_by_id, performed_by_username, target_user_id
                FROM audit_logs
                WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'
                """,
                (tid,),
            )
            assert rev_audits == [(sal_id, tid, admin_id, admin_username, staff["id"])]

            # Idempotent replay must return identical payload with zero duplicate reverse audit rows.
            r_rev_rep = await admin.post(
                f"/api/v1/accounting/salaries/{sal_id}/reverse",
                headers=_v2_headers(k_rev, csrf_token=csrf),
                json={"reason": "Exact audit check"},
            )
            assert r_rev_rep.status_code == 200, r_rev_rep.text
            assert r_rev_rep.json()["data"]["payment"]["id"] == sal_id
            assert r_rev_rep.json()["data"]["payment"]["is_reversed"] is True
            assert len(
                _restricted_read(
                    app_url,
                    tid,
                    "SELECT id FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
                    (tid,),
                )
            ) == 1
        finally:
            await admin.aclose()

    _run_async(_run())


def test_payroll_m5_injected_audit_add_fault_rolls_back_create_and_reverse_then_same_key_retry_replays_pg15(
    pg15_env, monkeypatch
):
    """Injecting RuntimeError in AsyncSession.add for salary_payment AuditLog rolls back row + intent; same-key retry succeeds and replays."""
    from backend import models

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic = _seed_clinic(sys_url, tag="m5_aud_flt")
    tid = clinic["tenant_id"]
    admin_id = clinic["admin_id"]
    admin_username = clinic["admin_username"]
    staff = _seed_user(
        sys_url,
        tenant_id=tid,
        role="receptionist",
        tag="m5flt",
        fixed_salary=Decimal("5000.00"),
        hire_date="2025-01-01",
    )
    month, _, _ = _current_utc_month_bounds()

    orig_add = AsyncSession.add
    active_fault: dict[str, str | None] = {"action": None}

    def _faulty_add(self, instance, _warn=True):
        if (
            active_fault["action"] is not None
            and isinstance(instance, models.AuditLog)
            and instance.entity_type == "salary_payment"
            and instance.action == active_fault["action"]
        ):
            raise RuntimeError("INTERNAL_SECRET_AUDIT_FAULT_991")
        return orig_add(self, instance, _warn=_warn)

    monkeypatch.setattr(AsyncSession, "add", _faulty_add)

    async def _run():
        admin, csrf = await _login_client(admin_username)
        try:
            # Part A: Fault during salary create -> rollback business + intent, no leaked internals.
            k_create = f"m5-flt-create-{uuid.uuid4().hex[:10]}"
            params = {
                "user_id": staff["id"],
                "month": month,
                "amount": 2500,
                "is_partial": True,
            }
            active_fault["action"] = "create"
            r_fail_create = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(k_create, csrf_token=csrf),
                params=params,
            )
            assert r_fail_create.status_code == 500, r_fail_create.text
            fail_c_body = r_fail_create.json()
            assert fail_c_body.get("success") is False
            assert fail_c_body.get("detail", {}).get("code") == "audit_log_recording_failed"
            assert "INTERNAL_SECRET_AUDIT_FAULT_991" not in r_fail_create.text
            assert "RuntimeError" not in r_fail_create.text
            assert "Traceback" not in r_fail_create.text

            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,)
            )[0][0] == 0
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'",
                (tid,),
            )[0][0] == 0
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, k_create),
            )[0][0] == 0

            # Clear fault and retry with SAME idempotency key -> succeeds with exact audit ID.
            active_fault["action"] = None
            r_ok_create = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(k_create, csrf_token=csrf),
                params=params,
            )
            assert r_ok_create.status_code == 200, r_ok_create.text
            sal_id = int(r_ok_create.json()["data"]["payment_id"])
            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,)
            )[0][0] == 1
            assert _restricted_read(
                app_url,
                tid,
                """
                SELECT entity_id, tenant_id, performed_by_id, performed_by_username, target_user_id
                FROM audit_logs
                WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'
                """,
                (tid,),
            ) == [(sal_id, tid, admin_id, admin_username, staff["id"])]
            assert _restricted_read(
                app_url,
                tid,
                "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, k_create),
            ) == [("completed",)]

            # Replay same key -> identical response, zero duplicate payment/audit rows.
            r_rep_create = await admin.post(
                "/api/v1/accounting/salaries",
                headers=_v2_headers(k_create, csrf_token=csrf),
                params=params,
            )
            assert r_rep_create.status_code == 200, r_rep_create.text
            assert int(r_rep_create.json()["data"]["payment_id"]) == sal_id
            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,)
            )[0][0] == 1
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'create'",
                (tid,),
            )[0][0] == 1

            # Part B: Fault during salary reverse -> rollback reversal + intent, no leaked internals.
            k_rev = f"m5-flt-rev-{uuid.uuid4().hex[:10]}"
            active_fault["action"] = "reverse"
            r_fail_rev = await admin.post(
                f"/api/v1/accounting/salaries/{sal_id}/reverse",
                headers=_v2_headers(k_rev, csrf_token=csrf),
                json={"reason": "fault reverse"},
            )
            assert r_fail_rev.status_code == 500, r_fail_rev.text
            fail_r_body = r_fail_rev.json()
            assert fail_r_body.get("success") is False
            assert fail_r_body.get("detail", {}).get("code") == "audit_log_recording_failed"
            assert "INTERNAL_SECRET_AUDIT_FAULT_991" not in r_fail_rev.text
            assert "RuntimeError" not in r_fail_rev.text
            assert "Traceback" not in r_fail_rev.text

            assert _restricted_read(
                app_url,
                tid,
                "SELECT is_reversed, reversed_at, reversal_reason FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid, sal_id),
            ) == [(False, None, None)]
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
                (tid,),
            )[0][0] == 0
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, k_rev),
            )[0][0] == 0

            # Clear fault and retry with SAME idempotency key -> succeeds with exact audit ID.
            active_fault["action"] = None
            r_ok_rev = await admin.post(
                f"/api/v1/accounting/salaries/{sal_id}/reverse",
                headers=_v2_headers(k_rev, csrf_token=csrf),
                json={"reason": "fault reverse"},
            )
            assert r_ok_rev.status_code == 200, r_ok_rev.text
            assert r_ok_rev.json()["data"]["payment"]["is_reversed"] is True
            assert _restricted_read(
                app_url,
                tid,
                "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid, sal_id),
            ) == [(True,)]
            assert _restricted_read(
                app_url,
                tid,
                """
                SELECT entity_id, tenant_id, performed_by_id, performed_by_username, target_user_id
                FROM audit_logs
                WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'
                """,
                (tid,),
            ) == [(sal_id, tid, admin_id, admin_username, staff["id"])]
            assert _restricted_read(
                app_url,
                tid,
                "SELECT status FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, k_rev),
            ) == [("completed",)]

            # Replay same key -> identical response, zero duplicate reverse audit rows.
            r_rep_rev = await admin.post(
                f"/api/v1/accounting/salaries/{sal_id}/reverse",
                headers=_v2_headers(k_rev, csrf_token=csrf),
                json={"reason": "fault reverse"},
            )
            assert r_rep_rev.status_code == 200, r_rep_rev.text
            assert r_rep_rev.json()["data"]["payment"]["id"] == sal_id
            assert r_rep_rev.json()["data"]["payment"]["is_reversed"] is True
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
                (tid,),
            )[0][0] == 1
        finally:
            await admin.aclose()

    _run_async(_run())


def test_payroll_m5_expired_actor_fails_closed_on_create_and_reverse_pg15(pg15_env):
    """Direct async service callers passing an expired ORM actor fail closed with zero mutation or orphan audit rows."""
    from backend import models
    from backend.services.accounting_service import AccountingService
    from backend.utils.audit_logger import MandatoryAuditLogError

    sys_url, app_url = pg15_env["system_url"], pg15_env["app_url"]
    clinic = _seed_clinic(sys_url, tag="m5_exp_act")
    tid = clinic["tenant_id"]
    admin_id = clinic["admin_id"]
    staff = _seed_user(
        sys_url,
        tenant_id=tid,
        role="receptionist",
        tag="m5exp",
        fixed_salary=Decimal("5000.00"),
        hire_date="2025-01-01",
    )
    month, _, _ = _current_utc_month_bounds()

    async def _run():
        engine = create_async_engine(_async_url(app_url), connect_args={"ssl": False})
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            async with maker() as db:
                await db.execute(text("SELECT set_config('rls.bypass_rls', 'false', true)"))
                await db.execute(text("SELECT set_config('rls.tenant_id', :tid, true)"), {"tid": str(tid)})
                admin = await db.get(models.User, admin_id)
                db.expire_all()
                with pytest.raises(MandatoryAuditLogError):
                    await AccountingService(db, tid).process_salary_payment(
                        staff["id"], admin, month, 1000.0, True, 31, "expired create"
                    )

            assert _restricted_read(
                app_url, tid, "SELECT COUNT(*) FROM salary_payments WHERE tenant_id = %s", (tid,)
            )[0][0] == 0
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment'",
                (tid,),
            )[0][0] == 0

            # Seed an active payment and test expired actor on reverse.
            sal_id = int(
                _system_exec(
                    sys_url,
                    """
                    INSERT INTO salary_payments (
                        tenant_id, user_id, month, amount, allowances, bonuses,
                        deductions, overtime, net_amount, payment_date,
                        is_partial, days_worked, is_reversed
                    ) VALUES (%s, %s, %s, 1000.00, 0, 0, 0, 0, 1000.00, NOW(), TRUE, 31, FALSE)
                    RETURNING id
                    """,
                    (tid, staff["id"], month),
                    fetch=True,
                )[0][0]
            )

            async with maker() as db:
                await db.execute(text("SELECT set_config('rls.bypass_rls', 'false', true)"))
                await db.execute(text("SELECT set_config('rls.tenant_id', :tid, true)"), {"tid": str(tid)})
                admin = await db.get(models.User, admin_id)
                db.expire_all()
                with pytest.raises(MandatoryAuditLogError):
                    await AccountingService(db, tid).reverse_salary_payment(
                        sal_id, "expired reverse", admin
                    )

            assert _restricted_read(
                app_url,
                tid,
                "SELECT is_reversed FROM salary_payments WHERE tenant_id = %s AND id = %s",
                (tid, sal_id),
            ) == [(False,)]
            assert _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM audit_logs WHERE tenant_id = %s AND entity_type = 'salary_payment' AND action = 'reverse'",
                (tid,),
            )[0][0] == 0
        finally:
            await engine.dispose()

    _run_async(_run())
