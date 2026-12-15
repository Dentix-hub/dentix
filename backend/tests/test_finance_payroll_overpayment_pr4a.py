"""PR-4A finance regression coverage: payroll bounds, disbursed salaries and credit.

Every monetary expectation below is hand-worked arithmetic, not a snapshot of
whatever the implementation happened to return.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from backend import models
from backend.services.accounting_service import AccountingService
from backend.services.billing_service import BillingService
from backend.services.finance_summary_service import FinanceSummaryService


def _user(user_id, tenant_id, username, role, **kwargs):
    return models.User(
        id=user_id,
        username=username,
        email=f"{username}@example.com",
        hashed_password="h",
        role=role,
        tenant_id=tenant_id,
        **kwargs,
    )


def _patient(patient_id, tenant_id, name):
    return models.Patient(
        id=patient_id,
        name=name,
        age=30,
        phone=f"0100{patient_id:07d}"[:11],
        medical_history="None",
        notes="PR-4A fixture",
        tenant_id=tenant_id,
        is_deleted=False,
    )


@pytest.mark.asyncio
async def test_overpayment_credit_does_not_inflate_doctor_commission(async_db_session):
    tenant_id = 401
    doctor = _user(
        4011,
        tenant_id,
        "commission_doctor",
        "doctor",
        commission_percent=20.0,
        fixed_salary=0.0,
    )
    patient = _patient(4012, tenant_id, "Overpaying Patient")
    treatment = models.Treatment(
        id=4013,
        patient_id=patient.id,
        doctor_id=doctor.id,
        procedure="Crown",
        diagnosis="Fracture",
        cost=1000.0,
        discount=0.0,
        date=datetime(2026, 8, 18, 10, 0),
        tenant_id=tenant_id,
        is_deleted=False,
    )
    payment = models.Payment(
        id=4014,
        patient_id=patient.id,
        doctor_id=doctor.id,
        amount=1500.0,
        date=datetime(2026, 8, 18, 12, 0),
        tenant_id=tenant_id,
    )
    async_db_session.add_all([doctor, patient, treatment, payment])
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_id)
    start, end = service.parse_date_range("2026-08-01", "2026-08-31")
    rows = await service.get_doctor_revenue_analytics(start, end)
    row = next(item for item in rows if item["doctor_id"] == doctor.id)

    # Hand-worked: one treatment nets 1,000 EGP. The patient paid 1,500 EGP,
    # so 500 EGP is credit, not production. Commission base is capped at
    # 1,000 EGP and 20% of that is 200 EGP (naively 1,500 * 20% = 300 EGP).
    assert row["collected"] == 1500.0
    assert row["production_cap"] == 1000.0
    assert row["overpayment_credit"] == 500.0
    assert row["commission_base"] == 1000.0
    assert row["commission_amount"] == 200.0

    # Hand-worked patient credit: 1,500 paid - 1,000 charges = 500 EGP.
    assert (
        await FinanceSummaryService(
            async_db_session, tenant_id
        ).get_total_credit_balance(patient_id=patient.id)
        == Decimal("500.00")
    )

    billing = BillingService(async_db_session, tenant_id)
    assert await billing.get_credit_balance(patient.id) == Decimal("500.00")
    # Nothing is still owed once the overpayment is applied.
    assert await billing.get_outstanding_balance(patient.id) == 0.0


@pytest.mark.asyncio
async def test_doctor_fixed_salary_never_accrues_before_clinic_creation(
    async_db_session,
):
    tenant_id = 402
    tenant = models.Tenant(
        id=tenant_id,
        name="Clinic Created Mid August",
        created_at=datetime(2026, 8, 10),
    )
    doctor_without_hire_date = _user(
        4021,
        tenant_id,
        "no_hire_date_doctor",
        "doctor",
        fixed_salary=3100.0,
        hire_date=None,
    )
    doctor_hired_before_clinic = _user(
        4022,
        tenant_id,
        "early_hire_doctor",
        "doctor",
        fixed_salary=3100.0,
        hire_date=date(2026, 8, 1),
    )
    doctor_hired_after_period = _user(
        4023,
        tenant_id,
        "september_hire_doctor",
        "doctor",
        fixed_salary=3100.0,
        hire_date=date(2026, 9, 1),
    )
    async_db_session.add_all(
        [
            tenant,
            doctor_without_hire_date,
            doctor_hired_before_clinic,
            doctor_hired_after_period,
        ]
    )
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_id)

    before_clinic_start, before_clinic_end = service.parse_date_range(
        "2026-08-01", "2026-08-09"
    )
    rows = await service.get_doctor_revenue_analytics(
        before_clinic_start, before_clinic_end
    )
    by_id = {row["doctor_id"]: row for row in rows}
    # No hire date -> the clinic creation date (Aug 10) is the floor, so the
    # Aug 1-9 window accrues nothing instead of a phantom fixed salary.
    assert by_id[doctor_without_hire_date.id]["fixed_salary_period"] == 0.0

    mid_start, mid_end = service.parse_date_range("2026-08-10", "2026-08-31")
    rows = await service.get_doctor_revenue_analytics(mid_start, mid_end)
    by_id = {row["doctor_id"]: row for row in rows}
    # Hand-worked: Aug 10-31 is 22 days of a 31-day month.
    # 3,100 * 22 / 31 = 2,200 EGP.
    assert by_id[doctor_without_hire_date.id]["fixed_salary_period"] == 2200.0

    full_start, full_end = service.parse_date_range("2026-08-01", "2026-08-31")
    rows = await service.get_doctor_revenue_analytics(full_start, full_end)
    by_id = {row["doctor_id"]: row for row in rows}
    # An explicit hire date wins over the clinic creation date.
    assert by_id[doctor_hired_before_clinic.id]["fixed_salary_period"] == 3100.0
    # Hire date after the period end -> zero accrual for that period.
    assert by_id[doctor_hired_after_period.id]["fixed_salary_period"] == 0.0


@pytest.mark.asyncio
async def test_manager_role_is_included_in_staff_payroll_roster(async_db_session):
    tenant_id = 403
    manager = _user(
        4031,
        tenant_id,
        "clinic_manager",
        "manager",
        fixed_salary=3100.0,
    )
    async_db_session.add(manager)
    await async_db_session.commit()

    status = await AccountingService(
        async_db_session, tenant_id
    ).get_salary_status_for_month("2026-08")
    manager_rows = [row for row in status["employees"] if row["id"] == manager.id]

    assert len(manager_rows) == 1
    assert manager_rows[0]["role"] == "manager"
    # August 2026 is a closed month: 31/31 days are accrued.
    assert manager_rows[0]["accrued_to_date"] == 3100.0
    assert manager_rows[0]["month_end_entitlement"] == 3100.0


@pytest.mark.asyncio
async def test_future_hire_is_not_due_and_exposes_month_end_projection(
    async_db_session,
):
    tenant_id = 404
    today = date.today()
    hire_date = today + timedelta(days=1)
    month = hire_date.strftime("%Y-%m")
    employee = _user(
        4041,
        tenant_id,
        "future_hire_assistant",
        "assistant",
        fixed_salary=3100.0,
        hire_date=hire_date,
    )
    admin = _user(4042, tenant_id, "future_hire_admin", "admin")
    async_db_session.add_all([employee, admin])
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_id)
    status = await service.get_salary_status_for_month(month)
    row = next(item for item in status["employees"] if item["id"] == employee.id)

    assert row["starts_in_future"] is True
    assert row["hire_date"] == hire_date.isoformat()
    # Nothing has accrued before the first working day...
    assert row["accrued_to_date"] == 0.0
    assert row["payable_amount"] == 0.0
    # ...but the month-end projection is still visible for the UI badge.
    assert row["month_end_entitlement"] > 0.0

    blocked = await service.process_salary_payment(
        user_id=employee.id,
        current_user=admin,
        month=month,
        amount=100.0,
        is_partial=False,
        days_worked=None,
        notes="Must not be payable before hire date",
    )
    assert "error" in blocked


@pytest.mark.asyncio
async def test_disbursed_salary_payment_appears_in_period_report(async_db_session):
    tenant_id = 405
    employee = _user(
        4051,
        tenant_id,
        "paid_assistant",
        "assistant",
        fixed_salary=1400.0,
    )
    payment = models.SalaryPayment(
        id=4052,
        user_id=employee.id,
        month="2026-12",
        amount=1400.0,
        payment_date=datetime(2026, 12, 5, 10, 0),
        tenant_id=tenant_id,
    )
    async_db_session.add_all([employee, payment])
    await async_db_session.commit()

    summary = await FinanceSummaryService(
        async_db_session, tenant_id
    ).get_summary(start_date="2026-12-01", end_date="2026-12-15")

    # Actual cash outflow is reported in the period it was paid.
    assert summary["deductions"]["salaries_paid"] == 1400.0
    assert summary["deductions"]["total_salaries"] == 1400.0
    # Hand-worked theoretical accrual for Dec 1-15: 1,400 * 15 / 31 = 677.42.
    assert summary["deductions"]["accrued_salaries"] == 677.42


@pytest.mark.asyncio
async def test_any_individual_salary_payment_can_be_deleted(async_db_session):
    tenant_id = 406
    admin = _user(4061, tenant_id, "payroll_admin", "admin")
    employee = _user(4062, tenant_id, "partial_paid_assistant", "assistant")
    first_installment = models.SalaryPayment(
        id=4063,
        user_id=employee.id,
        month="2026-12",
        amount=500.0,
        is_partial=True,
        payment_date=datetime(2026, 12, 2, 9, 0),
        tenant_id=tenant_id,
    )
    second_installment = models.SalaryPayment(
        id=4064,
        user_id=employee.id,
        month="2026-12",
        amount=900.0,
        is_partial=True,
        payment_date=datetime(2026, 12, 3, 9, 0),
        tenant_id=tenant_id,
    )
    async_db_session.add_all(
        [admin, employee, first_installment, second_installment]
    )
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_id)
    assert (
        await service.remove_salary_payment(first_installment.id, admin) is True
    )

    remaining_ids = (
        (
            await async_db_session.execute(
                select(models.SalaryPayment.id).where(
                    models.SalaryPayment.tenant_id == tenant_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert first_installment.id not in remaining_ids
    assert second_installment.id in remaining_ids
