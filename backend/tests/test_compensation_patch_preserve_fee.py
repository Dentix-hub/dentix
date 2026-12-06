"""Regression tests ensuring omitting per_appointment_fee preserves existing values."""

from decimal import Decimal

from backend import models
from backend.auth import get_password_hash


def _create_doctor(db_session, tenant_id: int, username: str) -> models.User:
    doctor = models.User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=get_password_hash("testpass123"),
        role="doctor",
        tenant_id=tenant_id,
        is_active=True,
        commission_percent=Decimal("30.0000"),
        fixed_salary=Decimal("2000.00"),
        per_appointment_fee=Decimal("75.00"),
    )
    db_session.add(doctor)
    db_session.commit()
    db_session.refresh(doctor)
    return doctor


def test_patch_staff_compensation_omitting_fee_preserves_existing(
    client, db_session, test_tenant, admin_headers
):
    doctor = _create_doctor(db_session, test_tenant.id, "comp_patch_doc")

    response = client.patch(
        f"/api/v1/accounting/staff-compensation/{doctor.id}",
        json={"commission_percent": 45, "fixed_salary": 2500},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["data"]["commission_percent"] == 45.0
    assert payload["data"]["fixed_salary"] == 2500.0
    assert payload["data"]["per_appointment_fee"] == 75.0

    db_session.expire_all()
    refreshed = db_session.get(models.User, doctor.id)
    assert refreshed.commission_percent == Decimal("45.0000")
    assert refreshed.fixed_salary == Decimal("2500.00")
    assert refreshed.per_appointment_fee == Decimal("75.00")


def test_put_staff_compensation_compat_omitting_fee_preserves_existing(
    client, db_session, test_tenant, admin_headers
):
    doctor = _create_doctor(db_session, test_tenant.id, "comp_put_doc")

    response = client.put(
        f"/api/v1/accounting/staff-compensation/{doctor.id}",
        params={"commission_percent": 40, "fixed_salary": 2200},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["data"]["commission_percent"] == 40.0
    assert payload["data"]["fixed_salary"] == 2200.0
    assert payload["data"]["per_appointment_fee"] == 75.0

    db_session.expire_all()
    refreshed = db_session.get(models.User, doctor.id)
    assert refreshed.commission_percent == Decimal("40.0000")
    assert refreshed.fixed_salary == Decimal("2200.00")
    assert refreshed.per_appointment_fee == Decimal("75.00")
