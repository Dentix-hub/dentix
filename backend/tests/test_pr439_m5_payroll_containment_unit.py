"""PR-439 M.5 / Amendment 5 unit tests for payroll physical-deletion containment."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.core.permissions import Permission
from backend.routers import accounting
from backend.services.accounting_service import AccountingService


class _FakeResult:
    def __init__(self, values):
        self._values = list(values)

    def scalars(self):
        return self

    def all(self):
        return list(self._values)


class _FakeDb:
    def __init__(self, execute_handler=None):
        self._execute_handler = execute_handler
        self.executed = []
        self.deleted = []
        self.committed = False
        self.rolled_back = False

    async def execute(self, stmt, *args, **kwargs):
        self.executed.append(stmt)
        if self._execute_handler is not None:
            return self._execute_handler(stmt)
        return _FakeResult([])

    async def delete(self, obj):
        self.deleted.append(obj)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


@pytest.mark.asyncio
async def test_remove_salary_payment_always_blocked_with_zero_mutation():
    from backend.core.financial_containment import SalaryPaymentDeletionBlockedError

    db = _FakeDb()
    admin = SimpleNamespace(id=1, tenant_id=1, role="admin")
    service = AccountingService(db, tenant_id=1)

    with pytest.raises(SalaryPaymentDeletionBlockedError) as exc:
        await service.remove_salary_payment(payment_id=42, current_user=admin)

    assert exc.value.code == "salary_payment_delete_disabled_use_reverse"
    assert db.deleted == []
    assert db.committed is False
    assert db.executed == []


@pytest.mark.asyncio
async def test_delete_salary_router_returns_409_structured_refusal_with_no_mutation():
    db = _FakeDb()
    admin = SimpleNamespace(id=1, tenant_id=1, role="admin")

    with pytest.raises(HTTPException) as exc:
        await accounting.delete_salary_payment(
            payment_id=42, db=db, current_user=admin
        )

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "salary_payment_delete_disabled_use_reverse"
    assert (
        exc.value.detail["action"]
        == "POST /api/v1/accounting/salaries/{payment_id}/reverse"
    )
    assert "reverse" in exc.value.detail["message"].lower()
    assert db.deleted == []
    assert db.committed is False

    # Missing tenant_id must fail closed via require_tenant_id (HTTP 400).
    tenantless = SimpleNamespace(id=2, tenant_id=None, role="admin")
    with pytest.raises(HTTPException) as exc_tenant:
        await accounting.delete_salary_payment(
            payment_id=42, db=db, current_user=tenantless
        )
    assert exc_tenant.value.status_code == 400
    assert db.deleted == []
    assert db.committed is False


def test_delete_salary_route_remains_registered_with_payroll_manage_rbac():
    matched = [
        route
        for route in accounting.router.routes
        if getattr(route, "path", None) == "/accounting/salaries/{payment_id}"
        and "DELETE" in (getattr(route, "methods", None) or set())
    ]
    assert len(matched) == 1
    route = matched[0]

    # Walk FastAPI dependency closures to confirm require_permission(PAYROLL_MANAGE).
    found_payroll_manage = False
    for dep in route.dependant.dependencies:
        call = dep.call
        closure = getattr(call, "__closure__", None) or ()
        for cell in closure:
            val = cell.cell_contents
            if val == Permission.PAYROLL_MANAGE or (
                isinstance(val, (tuple, list, set, frozenset))
                and Permission.PAYROLL_MANAGE in val
            ):
                found_payroll_manage = True
                break
        if found_payroll_manage:
            break
    assert found_payroll_manage is True


@pytest.mark.asyncio
async def test_get_salary_status_latest_payment_prefers_active_and_preserves_reversed_history(
    monkeypatch,
):
    async def _fake_tz(db, tenant_id):
        return "UTC"

    monkeypatch.setattr(
        "backend.services.accounting_service.get_tenant_timezone", _fake_tz
    )

    emp = SimpleNamespace(
        id=10,
        username="staff_m5",
        role="receptionist",
        fixed_salary=Decimal("5000.00"),
        per_appointment_fee=Decimal("0.00"),
        hire_date=None,
        is_deleted=False,
    )
    p1_active = SimpleNamespace(
        id=101,
        user_id=10,
        month="2026-12",
        amount=Decimal("2000.00"),
        allowances=Decimal("0.00"),
        bonuses=Decimal("0.00"),
        deductions=Decimal("0.00"),
        overtime=Decimal("0.00"),
        net_amount=Decimal("2000.00"),
        is_reversed=False,
        reversed_at=None,
        reversal_reason=None,
        payment_date=datetime(2026, 12, 2, 10, 0),
        is_partial=True,
        days_worked=31,
        notes="first",
    )
    p2_reversed = SimpleNamespace(
        id=102,
        user_id=10,
        month="2026-12",
        amount=Decimal("3000.00"),
        allowances=Decimal("0.00"),
        bonuses=Decimal("0.00"),
        deductions=Decimal("0.00"),
        overtime=Decimal("0.00"),
        net_amount=Decimal("3000.00"),
        is_reversed=True,
        reversed_at=datetime(2026, 12, 4, 12, 0),
        reversal_reason="dup",
        payment_date=datetime(2026, 12, 3, 10, 0),
        is_partial=False,
        days_worked=31,
        notes="second",
    )

    def _handler(stmt):
        sql = str(stmt)
        if "salary_payments" in sql:
            return _FakeResult([p1_active, p2_reversed])
        return _FakeResult([emp])

    svc = AccountingService(_FakeDb(_handler), tenant_id=1)
    status = await svc.get_salary_status_for_month("2026-12")
    row = status["employees"][0]
    assert row["payment"]["id"] == p1_active.id
    assert len(row["payments"]) == 2
    assert row["paid_amount"] == 2000.0
    assert row["remaining_amount"] == 3000.0
    assert row["status"] == "partial"

    # When all payments are reversed, latest active payment is None while history remains.
    p1_rev = SimpleNamespace(
        **{
            **p1_active.__dict__,
            "is_reversed": True,
            "reversed_at": datetime(2026, 12, 5, 12, 0),
            "reversal_reason": "undo all",
        }
    )

    def _handler_all_rev(stmt):
        sql = str(stmt)
        if "salary_payments" in sql:
            return _FakeResult([p1_rev, p2_reversed])
        return _FakeResult([emp])

    svc_all_rev = AccountingService(_FakeDb(_handler_all_rev), tenant_id=1)
    status_all_rev = await svc_all_rev.get_salary_status_for_month("2026-12")
    row_all_rev = status_all_rev["employees"][0]
    assert row_all_rev["payment"] is None
    assert len(row_all_rev["payments"]) == 2
    assert row_all_rev["paid_amount"] == 0.0
    assert row_all_rev["remaining_amount"] == 5000.0
    assert row_all_rev["status"] == "unpaid"
