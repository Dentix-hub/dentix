"""PR-4C finance/payroll schema, numbering, reversal and archive adaptation."""

from datetime import datetime
from decimal import Decimal

import pytest

from backend import models
from backend.auth import create_access_token
from backend.services.finance_summary_service import FinanceSummaryService
from backend.services.invoice_service import build_invoice_number
from backend.services.tenant_archive_adapters import adapt_archive_version


def _tenant(db_session, name):
    tenant = models.Tenant(name=name, is_active=True)
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)
    return tenant


def _user(db_session, tenant_id, username, role, **kwargs):
    user = models.User(
        username=username,
        email=f"{username}@example.com",
        hashed_password="hashed",
        role=role,
        tenant_id=tenant_id,
        is_active=True,
        **kwargs,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return user, {"Authorization": f"Bearer {token}"}


def _patient(db_session, tenant_id, name, **kwargs):
    patient = models.Patient(
        name=name,
        age=30,
        phone=kwargs.pop("phone", None),
        medical_history="",
        notes="PR-4C fixture",
        tenant_id=tenant_id,
        **kwargs,
    )
    db_session.add(patient)
    db_session.commit()
    db_session.refresh(patient)
    return patient


def test_payment_methods_and_per_tenant_receipt_numbers(client, db_session):
    tenant_a = _tenant(db_session, "PR4C Payments A")
    tenant_b = _tenant(db_session, "PR4C Payments B")
    _, admin_a = _user(db_session, tenant_a.id, "pr4c_pay_admin_a", "admin")
    _, admin_b = _user(db_session, tenant_b.id, "pr4c_pay_admin_b", "admin")
    patient_a = _patient(db_session, tenant_a.id, "Payment Patient A")
    patient_b = _patient(db_session, tenant_b.id, "Payment Patient B")

    first = client.post(
        "/api/v1/payments",
        json={
            "patient_id": patient_a.id,
            "expected_clinic_file_number": patient_a.clinic_file_number or "unassigned",
            "amount": 100,
        },
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-pay-a-0001",
        },
    )
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]
    assert first_data["payment_method"] == "cash"
    assert first_data["receipt_number"] == 1

    second = client.post(
        "/api/v1/payments",
        json={
            "patient_id": patient_a.id,
            "expected_clinic_file_number": patient_a.clinic_file_number or "unassigned",
            "amount": 200,
            "payment_method": "instapay",
        },
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-pay-a-0002",
        },
    )
    assert second.status_code == 200, second.text
    second_data = second.json()["data"]
    assert second_data["payment_method"] == "instapay"
    assert second_data["receipt_number"] == 2

    # A different clinic restarts its own receipt sequence and may use card.
    other_tenant = client.post(
        "/api/v1/payments",
        json={
            "patient_id": patient_b.id,
            "expected_clinic_file_number": patient_b.clinic_file_number or "unassigned",
            "amount": 300,
            "payment_method": "card",
        },
        headers={
            **admin_b,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-pay-b-0001",
        },
    )
    assert other_tenant.status_code == 200, other_tenant.text
    other_data = other_tenant.json()["data"]
    assert other_data["payment_method"] == "card"
    assert other_data["receipt_number"] == 1

    invalid = client.post(
        "/api/v1/payments",
        json={
            "patient_id": patient_a.id,
            "expected_clinic_file_number": patient_a.clinic_file_number or "unassigned",
            "amount": 50,
            "payment_method": "bitcoin",
        },
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-pay-a-invalid",
        },
    )
    assert invalid.status_code == 422, invalid.text


def test_clinic_file_numbers_are_sequential_per_tenant(client, db_session):
    tenant_a = _tenant(db_session, "PR4C Files A")
    tenant_b = _tenant(db_session, "PR4C Files B")
    _, admin_a = _user(db_session, tenant_a.id, "pr4c_file_admin_a", "admin")
    _, admin_b = _user(db_session, tenant_b.id, "pr4c_file_admin_b", "admin")

    def create(headers, name):
        response = client.post(
            "/api/v1/patients", json={"name": name}, headers=headers
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]

    a1 = create(admin_a, "File Number A1")
    a2 = create(admin_a, "File Number A2")
    b1 = create(admin_b, "File Number B1")

    assert [a1["clinic_file_number"], a2["clinic_file_number"], b1["clinic_file_number"]] == [1, 2, 1]
    # The primary key stays globally unique while the clinic number repeats.
    assert len({a1["id"], a2["id"], b1["id"]}) == 3

    db_session.expire_all()
    patient = db_session.get(models.Patient, a1["id"])
    assert patient.file_number == patient.clinic_file_number == 1
    assert build_invoice_number(tenant_a.id, patient.id, patient.clinic_file_number) == "INV-1"
    # Without a clinic number the historical patient-id fallback is retained.
    assert build_invoice_number(tenant_a.id, patient.id) == f"INV-{patient.id}"


def test_salary_adjustments_persist_and_reject_invalid_values(client, db_session):
    tenant = _tenant(db_session, "PR4C Payroll Adjustments")
    admin, admin_headers = _user(
        db_session, tenant.id, "pr4c_salary_admin", "admin"
    )
    employee, _ = _user(
        db_session,
        tenant.id,
        "pr4c_salary_employee",
        "assistant",
        fixed_salary=Decimal("5000.00"),
    )

    response = client.post(
        "/api/v1/accounting/salaries",
        params={
            "user_id": employee.id,
            "month": "2026-12",
            "amount": 1000,
            "allowances": 100,
            "bonuses": 50,
            "deductions": 30,
            "overtime": 20,
        },
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-create-1",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] is True

    db_session.expire_all()
    payment = (
        db_session.query(models.SalaryPayment)
        .filter(models.SalaryPayment.user_id == employee.id)
        .one()
    )
    assert float(payment.allowances) == 100.0
    assert float(payment.bonuses) == 50.0
    assert float(payment.deductions) == 30.0
    assert float(payment.overtime) == 20.0
    # Hand-worked: 1000 + 100 + 50 + 20 - 30 = 1140.
    assert float(payment.net_amount) == 1140.0

    negative_adjustment = client.post(
        "/api/v1/accounting/salaries",
        params={
            "user_id": employee.id,
            "month": "2026-11",
            "amount": 1000,
            "allowances": -1,
        },
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-neg-adj",
        },
    )
    assert negative_adjustment.status_code == 422, negative_adjustment.text

    negative_net = client.post(
        "/api/v1/accounting/salaries",
        params={
            "user_id": employee.id,
            "month": "2026-11",
            "amount": 10,
            "deductions": 100,
        },
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-neg-net",
        },
    )
    assert negative_net.status_code == 422, negative_net.text

    db_session.expire_all()
    assert (
        db_session.query(models.SalaryPayment)
        .filter(models.SalaryPayment.user_id == employee.id)
        .count()
        == 1
    )


@pytest.mark.asyncio
async def test_salary_reversal_excludes_payment_and_is_tenant_scoped(
    client, db_session, async_db_session
):
    tenant_a = _tenant(db_session, "PR4C Reversal A")
    tenant_b = _tenant(db_session, "PR4C Reversal B")
    _, admin_a = _user(db_session, tenant_a.id, "pr4c_rev_admin_a", "admin")
    employee_a, _ = _user(
        db_session, tenant_a.id, "pr4c_rev_employee_a", "assistant"
    )
    employee_b, _ = _user(
        db_session, tenant_b.id, "pr4c_rev_employee_b", "assistant"
    )

    payment_a = models.SalaryPayment(
        user_id=employee_a.id,
        month="2026-08",
        amount=Decimal("1000.00"),
        allowances=Decimal("100.00"),
        bonuses=Decimal("50.00"),
        deductions=Decimal("30.00"),
        overtime=Decimal("20.00"),
        net_amount=Decimal("1140.00"),
        payment_date=datetime(2026, 8, 5, 10, 0),
        tenant_id=tenant_a.id,
    )
    payment_b = models.SalaryPayment(
        user_id=employee_b.id,
        month="2026-08",
        amount=Decimal("500.00"),
        net_amount=Decimal("500.00"),
        payment_date=datetime(2026, 8, 6, 10, 0),
        tenant_id=tenant_b.id,
    )
    db_session.add_all([payment_a, payment_b])
    db_session.commit()
    db_session.refresh(payment_a)
    db_session.refresh(payment_b)
    payment_a_id, payment_b_id = payment_a.id, payment_b.id

    summary_service = FinanceSummaryService(async_db_session, tenant_a.id)

    async def salaries_paid():
        summary = await summary_service.get_summary(
            start_date="2026-08-01", end_date="2026-08-31"
        )
        return summary["deductions"]["salaries_paid"]

    async def api_paid_amount():
        response = client.get(
            "/api/v1/accounting/salaries",
            params={"month": "2026-08"},
            headers=admin_a,
        )
        assert response.status_code == 200, response.text
        employees = response.json()["data"]["employees"]
        return next(row for row in employees if row["id"] == employee_a.id)["paid_amount"]

    assert await salaries_paid() == 1140.0
    assert await api_paid_amount() == 1140.0

    reversed_response = client.post(
        f"/api/v1/accounting/salaries/{payment_a_id}/reverse",
        json={"reason": "duplicate payment"},
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-rev-01",
        },
    )
    assert reversed_response.status_code == 200, reversed_response.text
    reversed_payment = reversed_response.json()["data"]["payment"]
    assert reversed_payment["is_reversed"] is True
    assert reversed_payment["reversal_reason"] == "duplicate payment"

    async_db_session.expire_all()
    stored = await async_db_session.get(models.SalaryPayment, payment_a_id)
    assert stored.is_reversed is True
    assert stored.reversed_at is not None
    assert stored.reversal_reason == "duplicate payment"

    assert await salaries_paid() == 0.0
    assert await api_paid_amount() == 0.0

    repeat = client.post(
        f"/api/v1/accounting/salaries/{payment_a_id}/reverse",
        json={"reason": "again"},
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-rev-02",
        },
    )
    assert repeat.status_code == 409, repeat.text

    cross_tenant = client.post(
        f"/api/v1/accounting/salaries/{payment_b_id}/reverse",
        json={"reason": "wrong clinic"},
        headers={
            **admin_a,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr4c-salary-rev-03",
        },
    )
    assert cross_tenant.status_code == 404, cross_tenant.text


def test_archive_adapter_upgrades_pre_finance_numbering_payload():
    payload = {
        "data": {
            "patients": [{"id": 1, "tenant_id": 7}],
            "payments": [{"id": 2, "tenant_id": 7, "amount": "300.00"}],
            "salary_payments": [
                {"id": 3, "tenant_id": 7, "amount": "900.00"},
                {"id": 4, "tenant_id": 7},
            ],
        }
    }

    adapted = adapt_archive_version(payload, "9f1a2b3c4d5e")
    data = adapted["data"]

    assert data["patients"][0]["clinic_file_number"] is None

    assert data["payments"][0]["payment_method"] == "cash"
    assert data["payments"][0]["receipt_number"] is None

    first_salary, second_salary = data["salary_payments"]
    for row in (first_salary, second_salary):
        assert row["allowances"] == "0.00"
        assert row["bonuses"] == "0.00"
        assert row["deductions"] == "0.00"
        assert row["overtime"] == "0.00"
        assert row["is_reversed"] is False
        assert row["reversed_at"] is None
        assert row["reversal_reason"] is None
    assert first_salary["net_amount"] == "900.00"
    assert second_salary["net_amount"] == "0.00"

    # Existing values win, and adapting does not mutate the source payload.
    payload["data"]["patients"][0]["clinic_file_number"] = 42
    payload["data"]["payments"][0]["payment_method"] = "card"
    re_adapted = adapt_archive_version(payload, "9f1a2b3c4d5e")
    assert re_adapted["data"]["patients"][0]["clinic_file_number"] == 42
    assert re_adapted["data"]["payments"][0]["payment_method"] == "card"
    assert "allowances" not in payload["data"]["salary_payments"][0]
