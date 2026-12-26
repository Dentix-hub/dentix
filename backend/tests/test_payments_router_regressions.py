from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.routers import payments


class _EmptyResult:
    def scalars(self):
        return self

    def all(self):
        return []


class FakeDb:
    def __init__(self):
        self.rolled_back = False
        self.deleted = False

    async def execute(self, *args, **kwargs):
        return _EmptyResult()

    async def rollback(self):
        self.rolled_back = True


@pytest.mark.asyncio
async def test_delete_payment_blocked_returns_409_without_audit_or_mutation(monkeypatch):
    db = FakeDb()
    user = SimpleNamespace(id=7, tenant_id=4, role="admin")
    audit_calls = []

    monkeypatch.setattr(payments, "log_admin_action", lambda **kwargs: audit_calls.append(kwargs))

    with pytest.raises(HTTPException) as exc:
        await payments.delete_payment(99, db=db, current_user=user)

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "payment_delete_disabled_use_void"
    assert audit_calls == []
    assert db.deleted is False
