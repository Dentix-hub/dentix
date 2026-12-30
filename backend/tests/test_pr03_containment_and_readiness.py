"""PR-03 unit tests for deletion containment and readiness probes (T-007, T-008)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.core.financial_containment import (
    LinkedPatientDeletionBlockedError,
    PaymentDeletionBlockedError,
)
from backend.crud import billing as billing_crud
from backend.crud import patient as patient_crud
from backend.routers import health, patients, payments


class _FakeResult:
    def __init__(self, value=None):
        self._value = value

    def fetchone(self):
        return self._value

    def first(self):
        return self._value

    def scalars(self):
        return self

    def scalar_one_or_none(self):
        return self._value


class _FakeDb:
    def __init__(self, execute_handler):
        self._handler = execute_handler
        self.rolled_back = False
        self.deleted = []

    async def execute(self, stmt, *args, **kwargs):
        return self._handler(stmt)

    async def rollback(self):
        self.rolled_back = True

    async def delete(self, obj):
        self.deleted.append(obj)


@pytest.mark.asyncio
async def test_t007_crud_delete_payment_always_blocked():
    db = _FakeDb(lambda stmt: _FakeResult(None))
    with pytest.raises(PaymentDeletionBlockedError) as exc:
        await billing_crud.delete_payment(db, payment_id=10, tenant_id=1)
    assert exc.value.code == "payment_delete_disabled_use_void"
    assert db.deleted == []


@pytest.mark.asyncio
async def test_t007_router_delete_payment_returns_409():
    db = _FakeDb(lambda stmt: _FakeResult(None))
    user = SimpleNamespace(id=1, tenant_id=1, role="admin")
    with pytest.raises(HTTPException) as exc:
        await payments.delete_payment(10, db=db, current_user=user)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "payment_delete_disabled_use_void"


@pytest.mark.asyncio
async def test_t007_linked_patient_permanent_delete_blocked(monkeypatch):
    fake_patient = SimpleNamespace(id=55, tenant_id=1, name="Linked")
    db = _FakeDb(lambda stmt: _FakeResult(fake_patient))

    async def fake_has_history(db_arg, patient_id, tenant_id):
        assert patient_id == 55 and tenant_id == 1
        return True

    monkeypatch.setattr(
        "backend.core.financial_containment.patient_has_financial_history",
        fake_has_history,
    )
    with pytest.raises(LinkedPatientDeletionBlockedError):
        await patient_crud.delete_patient_permanently(db, patient_id=55, tenant_id=1)
    assert db.deleted == []


@pytest.mark.asyncio
async def test_t007_router_permanent_delete_linked_patient_returns_409(monkeypatch):
    fake_patient = SimpleNamespace(
        id=55, tenant_id=1, name="Linked", age=30, phone=None, email=None,
        address=None, medical_history=None, notes=None, is_deleted=False,
        deleted_at=None, clinic_file_number=55, assigned_doctor_id=None,
        default_price_list_id=None, date_of_birth=None,
        date_of_birth_precision=None, age_recorded_at=None,
    )
    db = _FakeDb(lambda stmt: _FakeResult(fake_patient))
    user = SimpleNamespace(id=1, tenant_id=1, role="admin")

    monkeypatch.setattr(patients.schemas.Patient, "model_validate", lambda obj: obj)

    async def fake_crud_delete(db_arg, patient_id, tenant_id):
        raise LinkedPatientDeletionBlockedError()

    monkeypatch.setattr(patients.crud, "delete_patient_permanently", fake_crud_delete)
    with pytest.raises(HTTPException) as exc:
        await patients.delete_patient_permanently(55, db=db, current_user=user)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "patient_has_linked_financial_history"
    assert db.rolled_back is True


@pytest.mark.asyncio
async def test_t008_readiness_blocks_on_missing_or_incompatible_revision(monkeypatch):
    monkeypatch.delenv("COMPATIBLE_SCHEMA_REVISIONS", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "synth-key")

    def handler_mismatch(stmt):
        sql = str(stmt)
        if "alembic_version" in sql:
            return _FakeResult(("deadbeef9999",))
        return _FakeResult((1,))

    with pytest.raises(HTTPException) as exc_mismatch:
        await health.readiness_probe(db=_FakeDb(handler_mismatch))
    assert exc_mismatch.value.status_code == 503
    assert exc_mismatch.value.detail["checks"]["schema_revision"]["status"] == "down"

    def handler_prev_head(stmt):
        sql = str(stmt)
        if "alembic_version" in sql:
            return _FakeResult(("20261228a001",))
        return _FakeResult((1,))

    with pytest.raises(HTTPException) as exc_prev_head:
        await health.readiness_probe(db=_FakeDb(handler_prev_head))
    assert exc_prev_head.value.status_code == 503
    assert exc_prev_head.value.detail["checks"]["schema_revision"]["status"] == "down"
    assert (
        exc_prev_head.value.detail["checks"]["schema_revision"]["details"]["current_revision"]
        == "20261228a001"
    )

    def handler_missing(stmt):
        sql = str(stmt)
        if "alembic_version" in sql:
            return _FakeResult(None)
        return _FakeResult((1,))

    with pytest.raises(HTTPException) as exc_missing:
        await health.readiness_probe(db=_FakeDb(handler_missing))
    assert exc_missing.value.status_code == 503


@pytest.mark.asyncio
async def test_t008_ai_outage_is_isolated_from_core_readiness(monkeypatch):
    monkeypatch.delenv("COMPATIBLE_SCHEMA_REVISIONS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    def handler_ok(stmt):
        sql = str(stmt)
        if "alembic_version" in sql:
            return _FakeResult(("20261230a001",))
        return _FakeResult((1,))

    res = await health.readiness_probe(db=_FakeDb(handler_ok))
    assert res["status"] == "ready"
    assert "git_sha" in res["build"]
    assert res["checks"]["schema_revision"]["status"] == "up"
    assert res["optional_dependencies"]["ai"]["isolated"] is True
    assert res["optional_dependencies"]["ai"]["status"] == "degraded"

    with pytest.raises(HTTPException) as exc_ai:
        await health.ai_readiness_probe()
    assert exc_ai.value.status_code == 503
    assert exc_ai.value.detail["isolated_to"] == "ai"
