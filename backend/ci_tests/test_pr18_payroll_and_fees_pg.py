"""PR-18 PG 15 integration tests: manager payroll parity, variable appointment fees, separated bonus cap, clinic-local date boundary, and lock-order deadlock safety (T-058, T-059)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal

import psycopg2
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.services.accounting_service import AccountingService
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(url: str, tenant_id: int = 98001) -> None:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                )
                VALUES (%s, 'PR-18 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee, hire_date
                ) VALUES
                    (98010, %s, 'pr18_admin', 'admin98@example.invalid', 'hash', 'Admin', 'admin',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0, '2026-01-01'),
                    (98011, %s, 'pr18_manager', 'mgr98@example.invalid', 'hash', 'Manager', 'manager',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 3000.00, 100.00, '2026-01-01'),
                    (98012, %s, 'pr18_future_cairo', 'fut98@example.invalid', 'hash', 'FutureCairo', 'assistant',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 3100.00, 0, '2026-03-02'),
                    (98013, %s, 'pr18_fee', 'fee98@example.invalid', 'hash', 'Fee', 'manager',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 4000, 1000, '2026-01-01'),
                    (98014, %s, 'pr18_bonus', 'bonus98@example.invalid', 'hash', 'Bonus', 'manager',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 4000, 0, '2026-01-01'),
                    (98015, %s, 'pr18_mid', 'mid98@example.invalid', 'hash', 'Mid', 'assistant',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 3100, 0, '2026-03-16')
                """,
                (tenant_id,) * 6,
            )
            cur.execute(
                """
                INSERT INTO patients (
                    id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                    is_deleted, version, created_at
                ) VALUES (98101, %s, 'PR18 Patient', '+20100098101', 1, 98010, FALSE, 1, NOW())
                """,
                (tenant_id,),
            )
            # Two non-cancelled appointments in March 2026 -> 2 * 100 = 200 variable fee.
            cur.execute(
                """
                INSERT INTO appointments (tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, is_deleted, version_id)
                VALUES
                    (%s, 98101, 98010, '2026-03-05 10:00:00', 30, 'Completed', FALSE, 1),
                    (%s, 98101, 98010, '2026-03-06 11:00:00', 30, 'Scheduled', FALSE, 1),
                    (%s, 98101, 98010, '2026-03-07 12:00:00', 30, 'Cancelled', FALSE, 1)
                """,
                (tenant_id, tenant_id, tenant_id),
            )
            cur.execute("SELECT setval(pg_get_serial_sequence('salary_payments', 'id'), 98500, true)")
        conn.commit()


def test_pr18_payroll_manager_fees_bonus_timezone_and_lock_order_pg15() -> None:
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        tenant_id = 98001
        _seed(cluster.owner_url, tenant_id=tenant_id)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    admin = await db.get(models.User, 98010)
                    svc = AccountingService(db, tenant_id)

                    # ---- T-058: manager eligibility parity + variable appointment fees + separated bonus cap ----
                    status = await svc.get_salary_status_for_month(
                        "2026-03", now_utc=datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc)
                    )
                    mgr = next(r for r in status["employees"] if r["id"] == 98011)
                    assert mgr["role"] == "manager"
                    assert mgr["appointments_in_month"] == 2
                    assert mgr["appointment_earnings"] == 200.0
                    assert mgr["payable_amount"] == 3200.0

                    # Pay base+fees (3200) PLUS bonus (500) -> net_amount 3700.
                    res_full = await svc.process_salary_payment(
                        user_id=98011, current_user=admin, month="2026-03",
                        amount=3200.0, is_partial=False, days_worked=31,
                        notes="Full base+fees+bonus", bonuses=500.0,
                        now_utc=datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc),
                    )
                    assert res_full.get("success") is True

                    # Post-discharge bonus-only payout with amount == 0 MUST succeed!
                    res_bonus = await svc.process_salary_payment(
                        user_id=98011, current_user=admin, month="2026-03",
                        amount=0.0, is_partial=False, days_worked=31,
                        notes="Post-discharge bonus", bonuses=250.0,
                        now_utc=datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc),
                    )
                    assert res_bonus.get("success") is True

                    # Trying to pay extra base (amount > 0) MUST still be blocked by base+fees cap.
                    res_over = await svc.process_salary_payment(
                        user_id=98011, current_user=admin, month="2026-03",
                        amount=100.0, is_partial=False, days_worked=31,
                        notes="Should fail cap",
                        now_utc=datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc),
                    )
                    assert "error" in res_over

                    # T-058 exact fee and bonus examples require separate employees.
                    now = datetime(2026, 3, 31, 12, 0, tzinfo=timezone.utc)
                    for uid, base, extra in [(98013, 6000, 0), (98014, 4000, 500)]:
                        result = await svc.process_salary_payment(
                            user_id=uid, current_user=admin, month="2026-03", amount=base,
                            bonuses=extra, is_partial=False, days_worked=31, notes="Exact", now_utc=now,
                        )
                        assert result.get("success") is True, result
                        repeat = await svc.process_salary_payment(
                            user_id=uid, current_user=admin, month="2026-03", amount=1,
                            is_partial=True, days_worked=31, notes="Repeat", now_utc=now,
                        )
                        assert "error" in repeat
                        report = await svc.get_salary_status_for_month("2026-03", now_utc=now)
                        employee = next(e for e in report["employees"] if e["id"] == uid)
                        assert employee["appointment_earnings"] == base - 4000
                        assert employee["paid_base_amount"] == base
                        assert employee["paid_amount"] == base + extra
                        assert employee["remaining_amount"] == 0

                    # ---- T-059a: Clinic-local timezone boundary (Cairo UTC+2: 2026-03-01 22:30 UTC == 2026-03-02 00:30 Cairo) ----
                    # Employee 98012 has hire_date 2026-03-02 -> payable at 22:30 UTC (already March 2 in Cairo!),
                    # blocked at 21:30 UTC (still March 1 in Cairo!).
                    res_before_cairo_mid = await svc.process_salary_payment(
                        user_id=98012, current_user=admin, month="2026-03",
                        amount=100.0, is_partial=True, days_worked=1, notes="Too early",
                        now_utc=datetime(2026, 3, 1, 21, 30, tzinfo=timezone.utc),
                    )
                    assert "error" in res_before_cairo_mid

                    res_after_cairo_mid = await svc.process_salary_payment(
                        user_id=98012, current_user=admin, month="2026-03",
                        amount=100.0, is_partial=True, days_worked=1, notes="Started in Cairo",
                        now_utc=datetime(2026, 3, 1, 22, 30, tzinfo=timezone.utc),
                    )
                    assert res_after_cairo_mid.get("success") is True
                    pid_to_reverse = res_after_cairo_mid["payment_id"]

                # ---- T-059b: Concurrent reverse + pay share consistent User->SalaryPayment lock order (no deadlock) ----
                async def _reverse_task() -> dict:
                    async with maker() as s1:
                        a1 = await s1.get(models.User, 98010)
                        return await AccountingService(s1, tenant_id).reverse_salary_payment(
                            pid_to_reverse, "Concurrent correction", a1
                        )

                async def _pay_task() -> dict:
                    async with maker() as s2:
                        a2 = await s2.get(models.User, 98010)
                        return await AccountingService(s2, tenant_id).process_salary_payment(
                            user_id=98012, current_user=a2, month="2026-03",
                            amount=100.0, is_partial=True, days_worked=1,
                            notes="Concurrent pay",
                            now_utc=datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc),
                        )

                rev_res, pay_res = await asyncio.gather(_reverse_task(), _pay_task())
                assert rev_res.get("success") is True
                assert pay_res.get("success") is True

                # Verify first payment is reversed and second is active (exact Decimal 100.00).
                async with maker() as s_chk:
                    p_old = await s_chk.get(models.SalaryPayment, pid_to_reverse)
                    p_new = await s_chk.get(models.SalaryPayment, pay_res["payment_id"])
                    assert p_old.is_reversed is True
                    assert p_new.is_reversed is False
                    assert Decimal(str(p_new.amount)) == Decimal("100.00")
                # T-059 repeat the race for a mid-month hire with a bonus.
                async def mid_payment(amount, bonus):
                    async with maker() as session:
                        return await AccountingService(session, tenant_id).process_salary_payment(
                            user_id=98015, current_user=await session.get(models.User, 98010),
                            month="2026-03", amount=amount, bonuses=bonus, is_partial=True,
                            days_worked=16, notes="Mid-month", now_utc=now,
                        )

                first = await mid_payment(300, 50)
                async with maker() as session:
                    reversal, second = await asyncio.gather(
                        AccountingService(session, tenant_id).reverse_salary_payment(
                            first["payment_id"], "Correction", await session.get(models.User, 98010)
                        ),
                        mid_payment(400, 25),
                    )
                    assert reversal["success"] and second["success"]
                async with maker() as session:
                    report = await AccountingService(session, tenant_id).get_salary_status_for_month(
                        "2026-03", now_utc=now
                    )
                    mid = next(e for e in report["employees"] if e["id"] == 98015)
                    assert mid["days_worked"] == 16 and mid["payable_amount"] == 1600
                    assert mid["paid_base_amount"] == 400 and mid["paid_amount"] == 425
                    assert mid["remaining_amount"] == 1200
            finally:
                await engine.dispose()

        asyncio.run(_run())
