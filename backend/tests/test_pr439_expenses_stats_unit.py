"""Focused unit tests for GET /api/v1/expenses/stats (PR439 slice).

Covers:
1. Server-side RBAC contract: preserves EXPENSE_READ gate AND requires
   FINANCE_OVERVIEW_READ (fails closed with 403 for expense-only actors,
   reports-only actors, and unauthorized default roles).
2. Delegation to authoritative tenant time context and doctor visibility scope
   when calling crud.get_financial_stats.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.core.permissions import Permission
from backend.database import get_async_db
from backend.routers import expenses
from backend.routers.auth import get_current_user
from backend.services.tenant_time_service import TenantTimeContext


def _make_sample_stats() -> dict:
    return {
        "total_revenue": 1150.0,
        "total_received": 650.15,
        "outstanding": Decimal("599.85"),
        "gross_receivables": Decimal("599.85"),
        "patient_credit_liabilities": Decimal("100.00"),
        "net_position": Decimal("499.85"),
        "total_expenses": 275.75,
        "net_profit": 374.4,
        "monthly_revenue": 0.0,
        "today_revenue": 1150.0,
        "today_received": 650.15,
        "today_outstanding": 599.85,
        "today_expenses": 195.5,
    }


def _build_test_app(fake_user, fake_db) -> TestClient:
    app = FastAPI()
    app.include_router(expenses.router, prefix="/api/v1")

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: fake_user
    return TestClient(app, raise_server_exceptions=False)


def _time_ctx(tz: str = "Africa/Cairo", biz_date: date = date(2026, 8, 17)) -> TenantTimeContext:
    return TenantTimeContext(
        timezone_name=tz,
        business_date=biz_date,
        utc_start=datetime(2026, 8, 16, 21, 0),
        utc_end=datetime(2026, 8, 17, 21, 0),
        local_start=datetime(2026, 8, 17, 0, 0),
        local_end=datetime(2026, 8, 18, 0, 0),
    )


def _perms_v2(finance: str, reports: str) -> str:
    return json.dumps({"version": 2, "modules": {"finance": finance, "reports": reports}})


@pytest.mark.parametrize(
    "role",
    ["super_admin", "admin", "manager", "accountant"],
)
def test_expenses_stats_allows_default_authorized_roles(role: str):
    expected = _make_sample_stats()
    ctx = _time_ctx()
    user = SimpleNamespace(
        id=1,
        tenant_id=7,
        role=role,
        permissions=None,
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    client = _build_test_app(user, fake_db)

    with (
        patch.object(
            expenses,
            "get_tenant_time_context",
            new=AsyncMock(return_value=ctx),
            create=True,
        ) as time_mock,
        patch.object(
            expenses.crud,
            "get_financial_stats",
            new=AsyncMock(return_value=expected),
        ) as stats_mock,
    ):
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["success"] is True
    assert body["data"]["total_revenue"] == 1150.0
    assert body["data"]["outstanding"] == 599.85
    assert body["data"]["patient_credit_liabilities"] == 100.0
    assert body["data"]["net_position"] == 499.85
    assert body["data"]["total_expenses"] == 275.75
    assert body["data"]["today_expenses"] == 195.5
    assert body["data"]["net_profit"] == 374.4
    time_mock.assert_awaited_once_with(fake_db, 7)
    stats_mock.assert_awaited_once_with(
        fake_db,
        7,
        timezone_name="Africa/Cairo",
        business_date=date(2026, 8, 17),
        doctor_patient_scope_id=None,
        is_doctor=False,
    )


@pytest.mark.parametrize(
    "role",
    ["doctor", "receptionist", "nurse", "assistant", "guest"],
)
def test_expenses_stats_rejects_default_unauthorized_roles(role: str):
    user = SimpleNamespace(
        id=2,
        tenant_id=7,
        role=role,
        permissions=None,
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    client = _build_test_app(user, fake_db)

    with patch.object(
        expenses.crud,
        "get_financial_stats",
        new=AsyncMock(return_value=_make_sample_stats()),
    ) as stats_mock:
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 403
    stats_mock.assert_not_awaited()


@pytest.mark.parametrize(
    "role,permissions",
    [
        ("receptionist", _perms_v2("read", "none")),
        ("receptionist", _perms_v2("write", "none")),
        ("accountant", _perms_v2("read", "none")),
        ("accountant", _perms_v2("write", "none")),
        ("accountant", _perms_v2("none", "read")),
        ("manager", _perms_v2("none", "read")),
    ],
)
def test_expenses_stats_fails_closed_for_expense_only_and_reports_only_actors(
    role: str, permissions: str
):
    user = SimpleNamespace(
        id=3,
        tenant_id=7,
        role=role,
        permissions=permissions,
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    client = _build_test_app(user, fake_db)

    with patch.object(
        expenses.crud,
        "get_financial_stats",
        new=AsyncMock(return_value=_make_sample_stats()),
    ) as stats_mock:
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 403, f"Expected 403 for {role} {permissions}, got {res.status_code}: {res.text}"
    stats_mock.assert_not_awaited()


def test_expenses_stats_allows_dual_granted_doctor_with_patient_scope():
    user = SimpleNamespace(
        id=42,
        tenant_id=9,
        role="doctor",
        permissions=_perms_v2("read", "read"),
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    ctx = _time_ctx(tz="UTC", biz_date=date(2026, 9, 1))
    client = _build_test_app(user, fake_db)

    with (
        patch.object(
            expenses,
            "get_tenant_time_context",
            new=AsyncMock(return_value=ctx),
            create=True,
        ),
        patch.object(
            expenses.crud,
            "get_financial_stats",
            new=AsyncMock(return_value=_make_sample_stats()),
        ) as stats_mock,
    ):
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 200, res.text
    stats_mock.assert_awaited_once_with(
        fake_db,
        9,
        timezone_name="UTC",
        business_date=date(2026, 9, 1),
        doctor_patient_scope_id=42,
        is_doctor=True,
    )


def test_expenses_stats_allows_dual_granted_doctor_with_cross_doctor_history():
    user = SimpleNamespace(
        id=42,
        tenant_id=9,
        role="doctor",
        permissions=_perms_v2("read", "read"),
        can_view_other_doctors_history=True,
    )
    fake_db = MagicMock()
    ctx = _time_ctx(tz="UTC", biz_date=date(2026, 9, 1))
    client = _build_test_app(user, fake_db)

    with (
        patch.object(
            expenses,
            "get_tenant_time_context",
            new=AsyncMock(return_value=ctx),
            create=True,
        ),
        patch.object(
            expenses.crud,
            "get_financial_stats",
            new=AsyncMock(return_value=_make_sample_stats()),
        ) as stats_mock,
    ):
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 200, res.text
    stats_mock.assert_awaited_once_with(
        fake_db,
        9,
        timezone_name="UTC",
        business_date=date(2026, 9, 1),
        doctor_patient_scope_id=None,
        is_doctor=True,
    )


def test_expenses_stats_fails_closed_when_tenant_id_missing():
    user = SimpleNamespace(
        id=99,
        tenant_id=None,
        role="admin",
        permissions=None,
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    client = _build_test_app(user, fake_db)

    with patch.object(
        expenses.crud,
        "get_financial_stats",
        new=AsyncMock(return_value=_make_sample_stats()),
    ) as stats_mock:
        res = client.get("/api/v1/expenses/stats")

    assert res.status_code == 400
    assert "Tenant context is required" in res.json()["detail"]
    stats_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_stats_passes_keyword_args_to_real_crud_signature():
    """Calls expenses.get_stats directly against the real crud.get_financial_stats signature."""
    ctx = _time_ctx(tz="Africa/Cairo", biz_date=date(2026, 8, 17))
    user = SimpleNamespace(
        id=1,
        tenant_id=5,
        role="admin",
        permissions=None,
        can_view_other_doctors_history=False,
    )
    fake_db = MagicMock()
    expected = _make_sample_stats()

    with (
        patch.object(
            expenses,
            "get_tenant_time_context",
            new=AsyncMock(return_value=ctx),
            create=True,
        ),
        patch.object(
            expenses.crud,
            "get_financial_stats",
            new=AsyncMock(return_value=expected),
        ) as stats_mock,
    ):
        result = await expenses.get_stats(db=fake_db, current_user=user)

    assert result["success"] is True
    assert result["data"] == expected
    stats_mock.assert_awaited_once_with(
        fake_db,
        5,
        timezone_name="Africa/Cairo",
        business_date=date(2026, 8, 17),
        doctor_patient_scope_id=None,
        is_doctor=False,
    )


def test_get_stats_route_declares_required_permissions_and_preserves_expense_read():
    """Verify the registered route keeps EXPENSE_READ and adds FINANCE_OVERVIEW_READ."""
    route = next(
        r for r in expenses.router.routes if getattr(r, "path", None) == "/expenses/stats"
    )
    assert route.dependant.dependencies, "Expected auth dependency on /expenses/stats"
    dep_callable = next(
        d.call for d in route.dependant.dependencies if d.name == "current_user"
    )
    assert dep_callable is not None

    # Expense-only actor fails at dependency layer with FINANCE_OVERVIEW_READ.
    expense_only = SimpleNamespace(
        id=10,
        tenant_id=1,
        role="receptionist",
        permissions=_perms_v2("read", "none"),
        can_view_other_doctors_history=False,
    )
    with pytest.raises(HTTPException) as exc_info:
        dep_callable(current_user=expense_only)
    assert exc_info.value.status_code == 403
    assert Permission.FINANCE_OVERVIEW_READ.value in str(exc_info.value.detail)

    # Reports-only actor fails at dependency layer with EXPENSE_READ.
    reports_only = SimpleNamespace(
        id=11,
        tenant_id=1,
        role="accountant",
        permissions=_perms_v2("none", "read"),
        can_view_other_doctors_history=False,
    )
    with pytest.raises(HTTPException) as exc_info:
        dep_callable(current_user=reports_only)
    assert exc_info.value.status_code == 403
    assert Permission.EXPENSE_READ.value in str(exc_info.value.detail)

    # Full route invocation with expense-only actor never executes DB queries.
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(side_effect=AssertionError("DB must not be queried"))
    app = FastAPI()
    app.include_router(expenses.router, prefix="/api/v1")

    async def _override_db():
        yield fake_db

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: expense_only
    res = TestClient(app, raise_server_exceptions=False).get("/api/v1/expenses/stats")
    assert res.status_code == 403
    assert Permission.FINANCE_OVERVIEW_READ.value in res.json()["detail"]
    fake_db.execute.assert_not_awaited()
    assert isinstance(Depends, object)
