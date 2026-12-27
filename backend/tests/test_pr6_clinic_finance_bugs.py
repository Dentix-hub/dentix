"""PR-6 regression tests for clinic & finance functional bug fixes."""

from decimal import Decimal

import pytest

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.core.permissions import Role
from backend.services.financial_visibility_service import FinancialVisibilityService


def _user_with_role(
    db_session,
    tenant_id: int,
    role: str,
    username: str,
    *,
    fixed_salary: Decimal | None = None,
) -> tuple[models.User, dict[str, str]]:
    user = models.User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=get_password_hash("ValidPass1!"),
        role=role,
        tenant_id=tenant_id,
        is_active=True,
        fixed_salary=fixed_salary,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return user, {"Authorization": f"Bearer {token}"}


def test_profitability_trend_allows_manager_and_accountant_blocks_doctor_receptionist(
    client, db_session, test_tenant, admin_headers
):
    _, manager_headers = _user_with_role(db_session, test_tenant.id, Role.MANAGER.value, "pr6_mgr")
    _, acct_headers = _user_with_role(db_session, test_tenant.id, Role.ACCOUNTANT.value, "pr6_acct")
    _, doc_headers = _user_with_role(db_session, test_tenant.id, Role.DOCTOR.value, "pr6_doc")
    _, recep_headers = _user_with_role(db_session, test_tenant.id, Role.RECEPTIONIST.value, "pr6_recep")

    for headers in (admin_headers, manager_headers, acct_headers):
        resp = client.get("/api/v1/metrics/profitability/trend?period=7d", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["success"] is True

    for headers in (doc_headers, recep_headers):
        resp = client.get("/api/v1/metrics/profitability/trend?period=7d", headers=headers)
        assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_payments_list_visible_to_manager_and_accountant_scoped_for_doctor(
    client, db_session, async_db_session, test_tenant, admin_headers
):
    doc_a, doc_a_headers = _user_with_role(db_session, test_tenant.id, Role.DOCTOR.value, "pr6_pay_doc_a")
    doc_b, _ = _user_with_role(db_session, test_tenant.id, Role.DOCTOR.value, "pr6_pay_doc_b")
    mgr, manager_headers = _user_with_role(db_session, test_tenant.id, Role.MANAGER.value, "pr6_pay_mgr")
    acct, acct_headers = _user_with_role(db_session, test_tenant.id, Role.ACCOUNTANT.value, "pr6_pay_acct")

    pat_a = models.Patient(
        name="Pat A",
        phone="01012340001",
        age=30,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
        assigned_doctor_id=doc_a.id,
    )
    pat_b = models.Patient(
        name="Pat B",
        phone="01012340002",
        age=32,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
        assigned_doctor_id=doc_b.id,
    )
    db_session.add_all([pat_a, pat_b])
    db_session.flush()

    pay_a = models.Payment(patient_id=pat_a.id, doctor_id=doc_a.id, tenant_id=test_tenant.id, amount=200)
    pay_b = models.Payment(patient_id=pat_b.id, doctor_id=doc_b.id, tenant_id=test_tenant.id, amount=350)
    db_session.add_all([pay_a, pay_b])
    db_session.commit()

    for headers in (admin_headers, manager_headers, acct_headers):
        res = client.get("/api/v1/payments", headers=headers)
        assert res.status_code == 200, res.text
        ids = {row["id"] for row in res.json()["data"]}
        assert {pay_a.id, pay_b.id}.issubset(ids)

    # Doctor lacks PAYMENT_READ at the router boundary; service visibility stays doctor-scoped
    doc_res = client.get("/api/v1/payments", headers=doc_a_headers)
    assert doc_res.status_code == 403, doc_res.text

    mgr_vis = FinancialVisibilityService(async_db_session, mgr, test_tenant.id)
    mgr_ids = {p.id for p in (await async_db_session.execute(mgr_vis.get_visible_payments_query())).scalars().all()}
    assert {pay_a.id, pay_b.id}.issubset(mgr_ids)

    acct_vis = FinancialVisibilityService(async_db_session, acct, test_tenant.id)
    acct_ids = {p.id for p in (await async_db_session.execute(acct_vis.get_visible_payments_query())).scalars().all()}
    assert {pay_a.id, pay_b.id}.issubset(acct_ids)

    doc_vis = FinancialVisibilityService(async_db_session, doc_a, test_tenant.id)
    doc_ids = {p.id for p in (await async_db_session.execute(doc_vis.get_visible_payments_query())).scalars().all()}
    assert pay_a.id in doc_ids
    assert pay_b.id not in doc_ids


def test_duplicate_full_salary_payment_is_rejected_without_double_insert(
    client, db_session, test_tenant, admin_headers
):
    employee, _ = _user_with_role(
        db_session,
        test_tenant.id,
        Role.RECEPTIONIST.value,
        "pr6_salaried_staff",
        fixed_salary=Decimal("3000.00"),
    )

    params = {"user_id": employee.id, "month": "2026-12", "amount": 3000.0}
    first = client.post(
        "/api/v1/accounting/salaries",
        params=params,
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr6-salary-dup-001",
        },
    )
    assert first.status_code == 200, first.text
    assert first.json()["success"] is True

    second = client.post(
        "/api/v1/accounting/salaries",
        params=params,
        headers={
            **admin_headers,
            "X-Client-Contract-Version": "2",
            "Idempotency-Key": "pr6-salary-dup-002",
        },
    )
    assert second.status_code == 400, second.text
    assert second.json()["success"] is False

    db_session.expire_all()
    rows = (
        db_session.query(models.SalaryPayment)
        .filter(
            models.SalaryPayment.user_id == employee.id,
            models.SalaryPayment.month == "2026-12",
        )
        .all()
    )
    assert len(rows) == 1
