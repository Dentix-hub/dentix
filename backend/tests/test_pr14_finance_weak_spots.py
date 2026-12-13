"""PR-14 regression tests: cancelled lab orders excluded from commission and receptionist activity gated."""

from datetime import date, datetime, timezone
from decimal import Decimal
import uuid

import pytest

from backend import auth, crud, models
from backend.services.accounting_service import AccountingService


@pytest.mark.asyncio
async def test_cancelled_lab_orders_excluded_while_null_status_preserved(async_db_session):
    tenant_id = 91401
    tenant = models.Tenant(id=tenant_id, name="PR14 Lab Cost Clinic", timezone="Africa/Cairo")
    doctor = models.User(
        id=91410,
        username=f"pr14_doc_{uuid.uuid4().hex[:6]}",
        email=f"pr14_doc_{uuid.uuid4().hex[:6]}@test.com",
        hashed_password=auth.get_password_hash("DocPass123!"),
        role="doctor",
        tenant_id=tenant_id,
        is_active=True,
        commission_percent=50.0,
        fixed_salary=0.0,
    )
    patient = models.Patient(
        id=91420,
        name="PR14 Patient",
        age=32,
        phone="01091420000",
        medical_history="None",
        notes="PR14 test",
        tenant_id=tenant_id,
        is_deleted=False,
    )
    lab = models.Laboratory(id=91430, name="PR14 Lab", tenant_id=tenant_id, is_active=True)

    order_dt = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    async_db_session.add_all(
        [
            tenant,
            doctor,
            patient,
            lab,
            models.Payment(
                id=91440,
                patient_id=patient.id,
                doctor_id=doctor.id,
                amount=Decimal("2000.00"),
                date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91451,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Active Crown",
                cost=Decimal("400.00"),
                price_to_patient=Decimal("1000.00"),
                status="pending",
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91452,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Legacy Null Status Order",
                cost=Decimal("100.00"),
                price_to_patient=Decimal("200.00"),
                status=None,
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91453,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Cancelled Bridge",
                cost=Decimal("900.00"),
                price_to_patient=Decimal("1500.00"),
                status="cancelled",
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
        ]
    )
    await async_db_session.commit()

    service = AccountingService(async_db_session, tenant_id)
    start, end = service.parse_date_range("2026-09-01", "2026-09-30")

    by_doc = await service.get_lab_costs_by_doctor(start, end, [doctor.id])
    assert by_doc.get(doctor.id) == 500.0

    assert await service.get_total_lab_costs(start, end) == 500.0

    detail = await service.get_doctor_details_data(doctor.id, start, end)
    assert detail["lab_cost"] == 500.0
    assert detail["total_lab_cost"] == 500.0
    assert len(detail["lab_orders"]) == 2
    assert {o["id"] for o in detail["lab_orders"]} == {91451, 91452}


def test_receptionist_gets_403_on_accounting_activity(client, db_session, test_tenant, admin_headers):
    receptionist = models.User(
        username=f"recep_{uuid.uuid4().hex[:6]}",
        email=f"recep_{uuid.uuid4().hex[:6]}@test.com",
        hashed_password=auth.get_password_hash("RecepPass123!"),
        role="receptionist",
        tenant_id=test_tenant.id,
        is_active=True,
    )
    db_session.add(receptionist)
    db_session.commit()
    db_session.refresh(receptionist)

    token = auth.create_access_token(
        data={
            "sub": receptionist.username,
            "role": receptionist.role,
            "tenant_id": receptionist.tenant_id,
        }
    )
    recep_headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/api/v1/accounting/activity", headers=recep_headers).status_code == 403
    assert client.get("/api/v1/accounting/activity", headers=admin_headers).status_code == 200


@pytest.mark.asyncio
async def test_doctor_dashboard_financial_stats_excludes_cancelled_lab_orders(async_db_session):
    tenant_id = 91402
    tenant = models.Tenant(id=tenant_id, name="PR14 Dash Lab Clinic", timezone="Africa/Cairo")
    doctor = models.User(
        id=91411,
        username=f"pr14_dash_doc_{uuid.uuid4().hex[:6]}",
        email=f"pr14_dash_doc_{uuid.uuid4().hex[:6]}@test.com",
        hashed_password=auth.get_password_hash("DocPass123!"),
        role="doctor",
        tenant_id=tenant_id,
        is_active=True,
    )
    patient = models.Patient(
        id=91421,
        name="PR14 Dash Patient",
        age=28,
        phone="01091420001",
        medical_history="None",
        notes="PR14 dashboard test",
        tenant_id=tenant_id,
        assigned_doctor_id=doctor.id,
        is_deleted=False,
    )
    lab = models.Laboratory(id=91431, name="PR14 Dash Lab", tenant_id=tenant_id, is_active=True)

    order_dt = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    async_db_session.add_all(
        [
            tenant,
            doctor,
            patient,
            lab,
            models.Payment(
                id=91441,
                patient_id=patient.id,
                doctor_id=doctor.id,
                amount=Decimal("2000.00"),
                date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91461,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Active Crown",
                cost=Decimal("400.00"),
                price_to_patient=Decimal("1000.00"),
                status="pending",
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91462,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Null Status Crown",
                cost=Decimal("100.00"),
                price_to_patient=Decimal("200.00"),
                status=None,
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
            models.LabOrder(
                id=91463,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Cancelled Crown",
                cost=Decimal("900.00"),
                price_to_patient=Decimal("1500.00"),
                status="cancelled",
                order_date=order_dt,
                tenant_id=tenant_id,
            ),
        ]
    )
    await async_db_session.commit()

    stats = await crud.get_financial_stats(
        async_db_session,
        tenant_id,
        timezone_name="Africa/Cairo",
        business_date=date(2026, 9, 10),
        doctor_patient_scope_id=doctor.id,
        is_doctor=True,
    )
    assert stats["total_expenses"] == 500.0
    assert stats["today_expenses"] == 500.0
    assert stats["net_profit"] == 1500.0
