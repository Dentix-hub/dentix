"""Phase 1A PR-C tests: calendar-day lab performance metrics (amended O4) and endpoints."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import models
from backend.clinical.lab_performance import compute_lab_performance_metrics
from backend.database import get_async_db
from backend.routers import laboratories_decimal
from backend.routers.laboratories import get_laboratories_performance_summary
from backend.routers.laboratories_decimal import get_lab_stats
from backend.routers.auth.dependencies import get_current_user


def _order(
    *,
    status: str = "completed",
    delivery_date: datetime | None = None,
    received_date: datetime | None = None,
    revision_count: int = 0,
):
    return SimpleNamespace(
        status=status,
        delivery_date=delivery_date,
        received_date=received_date,
        revision_count=revision_count,
    )


def test_received_same_day_afternoon_counts_zero_days_late():
    metrics = compute_lab_performance_metrics(
        [
            _order(
                delivery_date=datetime(2026, 1, 10, 0, 0),
                received_date=datetime(2026, 1, 10, 14, 0),
            )
        ],
        "Africa/Cairo",
    )
    assert metrics["average_delay_days"] == 0.0
    assert metrics["delay_sample_size"] == 1


def test_received_2230_utc_in_utc_plus_2_counts_next_local_day():
    # 2026-01-10 is winter in Africa/Cairo (UTC+2): 22:30 UTC == 2026-01-11 00:30 local.
    metrics = compute_lab_performance_metrics(
        [
            _order(
                delivery_date=datetime(2026, 1, 10, 0, 0),
                received_date=datetime(2026, 1, 10, 22, 30),
            )
        ],
        "Africa/Cairo",
    )
    assert metrics["average_delay_days"] == 1.0
    assert metrics["delay_sample_size"] == 1


def test_egypt_dst_changes_calendar_day_boundary_for_2130_utc():
    # Winter (UTC+2): 2026-01-10 21:30 UTC == 2026-01-10 23:30 local -> 0 days late.
    winter = compute_lab_performance_metrics(
        [
            _order(
                delivery_date=datetime(2026, 1, 10, 0, 0),
                received_date=datetime(2026, 1, 10, 21, 30),
            )
        ],
        "Africa/Cairo",
    )
    # Summer DST (UTC+3): 2026-07-10 21:30 UTC == 2026-07-11 00:30 local -> 1 day late.
    summer = compute_lab_performance_metrics(
        [
            _order(
                delivery_date=datetime(2026, 7, 10, 0, 0),
                received_date=datetime(2026, 7, 10, 21, 30),
            )
        ],
        "Africa/Cairo",
    )
    assert winter["average_delay_days"] == 0.0
    assert summer["average_delay_days"] == 1.0


def test_early_delivery_clamped_cancelled_excluded_and_revision_rate_math():
    orders = [
        # Early delivery -> clamped to 0 days late
        _order(
            status="completed",
            delivery_date=datetime(2026, 1, 10, 0, 0),
            received_date=datetime(2026, 1, 8, 12, 0),
            revision_count=0,
        ),
        # 2 days late, revised once
        _order(
            status="delivered",
            delivery_date=datetime(2026, 1, 10, 0, 0),
            received_date=datetime(2026, 1, 12, 9, 0),
            revision_count=1,
        ),
        # Missing dates -> excluded from delay average, included in revision denominator
        _order(
            status="in_progress",
            delivery_date=None,
            received_date=None,
            revision_count=0,
        ),
        # Missing received_date -> excluded from delay average, included in revision denominator
        _order(
            status="pending",
            delivery_date=datetime(2026, 1, 5, 0, 0),
            received_date=None,
            revision_count=0,
        ),
        # Cancelled -> excluded from both delay and revision rate
        _order(
            status="cancelled",
            delivery_date=datetime(2026, 1, 1, 0, 0),
            received_date=datetime(2026, 1, 20, 0, 0),
            revision_count=5,
        ),
    ]
    metrics = compute_lab_performance_metrics(orders, "Africa/Cairo")
    assert metrics == {
        "average_delay_days": 1.0,  # (0 + 2) / 2
        "delay_sample_size": 2,
        "revision_rate": 0.25,  # 1 / 4 non-cancelled
        "revised_orders_count": 1,
        "non_cancelled_orders_count": 4,
    }


def test_empty_orders_return_none_delay_and_zero_revision_rate():
    metrics = compute_lab_performance_metrics([], "Africa/Cairo")
    assert metrics == {
        "average_delay_days": None,
        "delay_sample_size": 0,
        "revision_rate": 0.0,
        "revised_orders_count": 0,
        "non_cancelled_orders_count": 0,
    }


@pytest.mark.asyncio
async def test_stats_and_summary_endpoints_include_performance_and_isolate_tenants(
    async_db_session, test_user, test_patient
):
    other_tenant = models.Tenant(name="Other Clinic", timezone="Africa/Cairo")
    async_db_session.add(other_tenant)
    await async_db_session.flush()

    lab = models.Laboratory(name="Perf Lab", tenant_id=test_user.tenant_id)
    other_lab = models.Laboratory(name="Other Lab", tenant_id=other_tenant.id)
    async_db_session.add_all([lab, other_lab])
    await async_db_session.flush()

    other_patient = models.Patient(
        name="Other Patient", phone="01099999999", tenant_id=other_tenant.id
    )
    async_db_session.add(other_patient)
    await async_db_session.flush()

    async_db_session.add_all(
        [
            models.LabOrder(
                patient_id=test_patient.id,
                laboratory_id=lab.id,
                work_type="Crown",
                cost=Decimal("500.00"),
                price_to_patient=Decimal("900.00"),
                status="completed",
                delivery_date=datetime(2026, 1, 10, 0, 0),
                received_date=datetime(2026, 1, 10, 22, 30),  # next Cairo day -> 1 day late
                revision_count=1,
                tenant_id=test_user.tenant_id,
                doctor_id=test_user.id,
            ),
            models.LabOrder(
                patient_id=test_patient.id,
                laboratory_id=lab.id,
                work_type="Bridge",
                cost=Decimal("300.00"),
                price_to_patient=Decimal("700.00"),
                status="pending",
                revision_count=0,
                tenant_id=test_user.tenant_id,
                doctor_id=test_user.id,
            ),
            models.LabOrder(
                patient_id=other_patient.id,
                laboratory_id=other_lab.id,
                work_type="Crown",
                cost=Decimal("500.00"),
                price_to_patient=Decimal("900.00"),
                status="completed",
                delivery_date=datetime(2026, 1, 1, 0, 0),
                received_date=datetime(2026, 1, 30, 0, 0),
                revision_count=3,
                tenant_id=other_tenant.id,
            ),
        ]
    )
    await async_db_session.flush()

    stats = await get_lab_stats(lab_id=lab.id, db=async_db_session, current_user=test_user)
    assert stats["average_delay_days"] == 1.0
    assert stats["delay_sample_size"] == 1
    assert stats["revision_rate"] == 0.5
    assert stats["revised_orders_count"] == 1
    assert stats["non_cancelled_orders_count"] == 2

    summary_resp = await get_laboratories_performance_summary(
        db=async_db_session, current_user=test_user
    )
    summary = summary_resp["data"]
    assert str(lab.id) in summary
    assert str(other_lab.id) not in summary
    assert summary[str(lab.id)]["average_delay_days"] == 1.0
    assert summary[str(lab.id)]["revision_rate"] == 0.5


def test_performance_summary_route_not_shadowed_by_lab_id():
    app = FastAPI()
    app.include_router(laboratories_decimal.router, prefix="/api/v1")

    async def _fake_user():
        return SimpleNamespace(id=1, tenant_id=1, role="admin", permissions=["*"])

    class _FakeResult:
        def scalars(self):
            return self

        def all(self):
            return []

        def scalar_one_or_none(self):
            return None

    class _FakeDB:
        async def execute(self, *args, **kwargs):
            return _FakeResult()

    async def _fake_db():
        yield _FakeDB()

    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_async_db] = _fake_db

    client = TestClient(app)
    resp = client.get("/api/v1/laboratories/performance/summary")
    assert resp.status_code == 200
    assert resp.json()["data"] == {}
