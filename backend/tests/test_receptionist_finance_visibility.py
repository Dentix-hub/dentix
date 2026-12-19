"""Receptionist payment visibility must follow *effective* permissions.

Regression for QA staging report (2026-12-16): a receptionist granted the Finance
module passed the PAYMENT_READ gate but the data scope was role-only, so the
payments log showed 0 receipts. Default (legacy) receptionists must stay empty.
"""

import json
from types import SimpleNamespace

from backend.services.financial_visibility_service import (
    FinancialVisibilityService,
)


def _user(role="receptionist", permissions=None):
    return SimpleNamespace(
        id=7,
        role=role,
        permissions=permissions,
        tenant_id=1,
        username=f"{role}_7",
        can_view_other_doctors_history=False,
    )


def _v2(**modules):
    return json.dumps({"version": 2, "modules": modules})


def _is_empty_scope(user) -> bool:
    """The 'no access' guard is the only query carrying a `payments.id = <bind>` filter."""
    service = FinancialVisibilityService(db=None, user=user, tenant_id=1)
    return "payments.id = :" in str(service.get_visible_payments_query().compile())


def test_default_receptionist_has_no_payment_scope():
    # Legacy receptionist has no PAYMENT_READ -> keeps the empty-scope guard.
    assert _is_empty_scope(_user())


def test_receptionist_with_finance_module_sees_clinic_payments():
    for level in ("read", "write"):
        assert not _is_empty_scope(_user(permissions=_v2(finance=level)))


def test_receptionist_with_finance_none_stays_empty():
    assert _is_empty_scope(_user(permissions=_v2(finance="none")))


def test_can_view_payment_follows_effective_permissions():
    payment = SimpleNamespace(patient=SimpleNamespace(assigned_doctor_id=99))
    granted = FinancialVisibilityService(None, _user(permissions=_v2(finance="write")), 1)
    default = FinancialVisibilityService(None, _user(), 1)
    assert granted.can_view_payment(payment) is True
    assert default.can_view_payment(payment) is False
