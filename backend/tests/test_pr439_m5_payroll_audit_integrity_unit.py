"""PR-439 M.5 follow-up unit tests for mandatory payroll create/reverse audit integrity."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import MissingGreenlet
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.services.accounting_service import AccountingService
from backend.utils import audit_logger


class _FailingAddDb:
    def add(self, obj):
        raise RuntimeError("SECRET_INTERNAL_ERR")


class _RecordingDb:
    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)


class _ExpiredUsernameActor:
    id = 7
    tenant_id = 1

    @property
    def username(self):
        raise MissingGreenlet("greenlet_spawn has not been called")


def test_mandatory_audit_raises_on_db_add_failure_without_leaking_internals():
    from backend.utils.audit_logger import MandatoryAuditLogError

    admin = SimpleNamespace(id=1, username="adm", tenant_id=1)
    with pytest.raises(MandatoryAuditLogError) as exc:
        audit_logger.log_admin_action(
            _FailingAddDb(),
            admin,
            "reverse",
            "salary_payment",
            entity_id=10,
            target_user_id=20,
            tenant_id=1,
            mandatory=True,
        )

    assert exc.value.code == "audit_log_recording_failed"
    assert "SECRET_INTERNAL_ERR" not in str(exc.value)
    assert "RuntimeError" not in str(exc.value)


def test_non_mandatory_audit_preserves_legacy_swallow_behavior():
    admin = SimpleNamespace(id=1, username="adm", tenant_id=1)
    # Default mandatory=False must not raise for unrelated callers.
    result = audit_logger.log_admin_action(
        _FailingAddDb(),
        admin,
        "update",
        "setting",
        entity_id=1,
    )
    assert result is None


@pytest.mark.parametrize(
    "label,admin_user,entity_id,tenant_id",
    [
        ("none_entity_id", SimpleNamespace(id=1, username="adm", tenant_id=1), None, 1),
        ("zero_entity_id", SimpleNamespace(id=1, username="adm", tenant_id=1), 0, 1),
        ("bool_entity_id", SimpleNamespace(id=1, username="adm", tenant_id=1), True, 1),
        ("none_admin", None, 10, 1),
        ("missing_actor_id", SimpleNamespace(id=None, username="adm", tenant_id=1), 10, 1),
        ("bool_actor_id", SimpleNamespace(id=True, username="adm", tenant_id=1), 10, 1),
        ("missing_actor_username", SimpleNamespace(id=1, username="", tenant_id=1), 10, 1),
        ("missing_tenant_id", SimpleNamespace(id=1, username="adm", tenant_id=None), 10, None),
        ("expired_actor_username", _ExpiredUsernameActor(), 10, 1),
    ],
)
def test_mandatory_audit_fails_closed_on_missing_entity_id_tenant_or_actor_or_expired_actor(
    label, admin_user, entity_id, tenant_id
):
    from backend.utils.audit_logger import MandatoryAuditLogError

    db = _RecordingDb()
    with pytest.raises(MandatoryAuditLogError) as exc:
        audit_logger.log_admin_action(
            db,
            admin_user,
            "create",
            "salary_payment",
            entity_id=entity_id,
            target_user_id=20,
            tenant_id=tenant_id,
            mandatory=True,
        )
    assert exc.value.code == "audit_log_recording_failed", label
    assert db.added == [], label


@pytest.mark.asyncio
async def test_process_salary_payment_flushes_and_rolls_back_on_mandatory_audit_failure(
    async_db_session, monkeypatch
):
    from backend.utils.audit_logger import MandatoryAuditLogError

    tenant_id = 5101
    admin = models.User(
        id=51011,
        username="audit_create_admin",
        email="audit-create-admin@example.invalid",
        hashed_password="h",
        role="admin",
        tenant_id=tenant_id,
    )
    employee = models.User(
        id=51012,
        username="audit_create_staff",
        email="audit-create-staff@example.invalid",
        hashed_password="h",
        role="assistant",
        tenant_id=tenant_id,
        fixed_salary=Decimal("5000.00"),
    )
    async_db_session.add_all([admin, employee])
    await async_db_session.commit()
    admin_id, admin_username = admin.id, admin.username
    employee_id = employee.id

    orig_add = AsyncSession.add
    fault = {"enabled": True}

    def _faulty_add(self, instance, _warn=True):
        if (
            fault["enabled"]
            and isinstance(instance, models.AuditLog)
            and instance.entity_type == "salary_payment"
            and instance.action == "create"
        ):
            raise RuntimeError("INTERNAL_CREATE_AUDIT_ERR")
        return orig_add(self, instance, _warn=_warn)

    monkeypatch.setattr(AsyncSession, "add", _faulty_add)

    svc = AccountingService(async_db_session, tenant_id)
    with pytest.raises(MandatoryAuditLogError) as exc:
        await svc.process_salary_payment(
            employee_id, admin, "2026-12", 1500.0, True, 31, "fault test"
        )
    assert exc.value.code == "audit_log_recording_failed"
    assert "INTERNAL_CREATE_AUDIT_ERR" not in str(exc.value)

    async_db_session.expire_all()
    payments_after_fault = (
        (
            await async_db_session.execute(
                select(models.SalaryPayment).where(
                    models.SalaryPayment.tenant_id == tenant_id
                )
            )
        )
        .scalars()
        .all()
    )
    audits_after_fault = (
        (
            await async_db_session.execute(
                select(models.AuditLog).where(
                    models.AuditLog.tenant_id == tenant_id,
                    models.AuditLog.entity_type == "salary_payment",
                )
            )
        )
        .scalars()
        .all()
    )
    assert payments_after_fault == []
    assert audits_after_fault == []

    # Clear fault and reload actor -> succeeds with exact persisted payment entity_id.
    fault["enabled"] = False
    admin = await async_db_session.get(models.User, admin_id)
    res = await svc.process_salary_payment(
        employee_id, admin, "2026-12", 1500.0, True, 31, "retry ok"
    )
    assert res.get("success") is True
    payment_id = res["payment_id"]

    async_db_session.expire_all()
    audits = (
        (
            await async_db_session.execute(
                select(models.AuditLog).where(
                    models.AuditLog.tenant_id == tenant_id,
                    models.AuditLog.entity_type == "salary_payment",
                    models.AuditLog.action == "create",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1
    assert audits[0].entity_id == payment_id
    assert audits[0].tenant_id == tenant_id
    assert audits[0].target_user_id == employee_id
    assert audits[0].performed_by_id == admin_id
    assert audits[0].performed_by_username == admin_username


@pytest.mark.asyncio
async def test_reverse_salary_payment_rolls_back_on_mandatory_audit_failure(
    async_db_session, monkeypatch
):
    from backend.utils.audit_logger import MandatoryAuditLogError

    tenant_id = 5102
    admin = models.User(
        id=51021,
        username="audit_rev_admin",
        email="audit-rev-admin@example.invalid",
        hashed_password="h",
        role="admin",
        tenant_id=tenant_id,
    )
    employee = models.User(
        id=51022,
        username="audit_rev_staff",
        email="audit-rev-staff@example.invalid",
        hashed_password="h",
        role="assistant",
        tenant_id=tenant_id,
        fixed_salary=Decimal("5000.00"),
    )
    payment = models.SalaryPayment(
        id=51023,
        user_id=employee.id,
        month="2026-12",
        amount=Decimal("2000.00"),
        net_amount=Decimal("2000.00"),
        payment_date=datetime(2026, 12, 5, 10, 0),
        is_partial=True,
        is_reversed=False,
        tenant_id=tenant_id,
    )
    async_db_session.add_all([admin, employee, payment])
    await async_db_session.commit()
    payment_id = payment.id

    orig_add = AsyncSession.add

    def _faulty_add(self, instance, _warn=True):
        if (
            isinstance(instance, models.AuditLog)
            and instance.entity_type == "salary_payment"
            and instance.action == "reverse"
        ):
            raise RuntimeError("INTERNAL_REV_AUDIT_ERR")
        return orig_add(self, instance, _warn=_warn)

    monkeypatch.setattr(AsyncSession, "add", _faulty_add)

    svc = AccountingService(async_db_session, tenant_id)
    with pytest.raises(MandatoryAuditLogError) as exc:
        await svc.reverse_salary_payment(payment_id, "fault", admin)
    assert exc.value.code == "audit_log_recording_failed"
    assert "INTERNAL_REV_AUDIT_ERR" not in str(exc.value)

    async_db_session.expire_all()
    stored = await async_db_session.get(models.SalaryPayment, payment_id)
    assert stored.is_reversed is False
    assert stored.reversed_at is None
    assert stored.reversal_reason is None
    rev_audits = (
        (
            await async_db_session.execute(
                select(models.AuditLog).where(
                    models.AuditLog.tenant_id == tenant_id,
                    models.AuditLog.entity_type == "salary_payment",
                    models.AuditLog.action == "reverse",
                )
            )
        )
        .scalars()
        .all()
    )
    assert rev_audits == []


@pytest.mark.asyncio
async def test_expired_actor_fails_closed_in_service_create_and_reverse(
    async_db_session,
):
    from backend.utils.audit_logger import MandatoryAuditLogError

    tenant_id = 5103
    admin = models.User(
        id=51031,
        username="expired_admin",
        email="expired-admin@example.invalid",
        hashed_password="h",
        role="admin",
        tenant_id=tenant_id,
    )
    employee = models.User(
        id=51032,
        username="expired_staff",
        email="expired-staff@example.invalid",
        hashed_password="h",
        role="assistant",
        tenant_id=tenant_id,
        fixed_salary=Decimal("5000.00"),
    )
    payment = models.SalaryPayment(
        id=51033,
        user_id=employee.id,
        month="2026-12",
        amount=Decimal("1000.00"),
        net_amount=Decimal("1000.00"),
        payment_date=datetime(2026, 12, 5, 10, 0),
        is_partial=True,
        is_reversed=False,
        tenant_id=tenant_id,
    )
    async_db_session.add_all([admin, employee, payment])
    await async_db_session.commit()
    employee_id, payment_id = employee.id, payment.id

    svc = AccountingService(async_db_session, tenant_id)

    # Expire admin ORM object -> create must fail closed with zero committed rows.
    async_db_session.expire_all()
    with pytest.raises(MandatoryAuditLogError):
        await svc.process_salary_payment(
            employee_id, admin, "2026-12", 500.0, True, 31, "expired create"
        )

    async_db_session.expire_all()
    rows_after_create = (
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
    assert rows_after_create == [payment_id]

    # Expire admin ORM object -> reverse must fail closed with zero mutation.
    async_db_session.expire_all()
    with pytest.raises(MandatoryAuditLogError):
        await svc.reverse_salary_payment(payment_id, "expired reverse", admin)

    async_db_session.expire_all()
    stored = await async_db_session.get(models.SalaryPayment, payment_id)
    assert stored.is_reversed is False
    audits = (
        (
            await async_db_session.execute(
                select(models.AuditLog).where(
                    models.AuditLog.tenant_id == tenant_id,
                    models.AuditLog.entity_type == "salary_payment",
                )
            )
        )
        .scalars()
        .all()
    )
    assert audits == []
