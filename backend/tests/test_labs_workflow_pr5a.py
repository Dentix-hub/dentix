"""PR-5A: lab workflow status normalization, received_date, and revenue metrics."""

from decimal import Decimal

import pytest

from backend import models, schemas


def _create_payload(status: str) -> schemas.LabOrderCreate:
    return schemas.LabOrderCreate(
        patient_id=1,
        laboratory_id=1,
        work_type="Crown",
        status=status,
    )


def test_status_normalization_accepts_titlecase_and_spaces():
    """Canonical statuses are lowercase snake_case regardless of client casing."""
    assert _create_payload("In Progress").status == "in_progress"
    assert _create_payload("Delivered").status == "delivered"
    assert _create_payload("Try In").status == "try_in"
    assert _create_payload("try-in").status == "try_in"
    assert _create_payload("PENDING").status == "pending"
    assert schemas.LabOrderUpdate(status="Completed").status == "completed"


def test_status_normalization_rejects_unknown_status():
    with pytest.raises(ValueError):
        _create_payload("Not A Status")


@pytest.mark.asyncio
async def test_update_to_delivered_and_completed_sets_received_date(
    async_db_session, test_user, test_patient
):
    from backend.routers.laboratories import update_lab_order

    lab = models.Laboratory(name="PR5A Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.flush()

    order = models.LabOrder(
        patient_id=test_patient.id,
        laboratory_id=lab.id,
        work_type="Crown",
        cost=Decimal("701.00"),
        price_to_patient=Decimal("0.00"),
        status="pending",
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    async_db_session.add(order)
    await async_db_session.flush()

    await update_lab_order(
        order_id=order.id,
        order_update=schemas.LabOrderUpdate(status="Delivered"),
        db=async_db_session,
        current_user=test_user,
    )
    await async_db_session.refresh(order)
    assert order.status == "delivered"
    assert order.received_date is not None

    # A second transition must not overwrite the already recorded date.
    first_received = order.received_date
    await update_lab_order(
        order_id=order.id,
        order_update=schemas.LabOrderUpdate(status="Completed"),
        db=async_db_session,
        current_user=test_user,
    )
    await async_db_session.refresh(order)
    assert order.status == "completed"
    assert order.received_date == first_received


@pytest.mark.asyncio
async def test_stats_exclude_cancelled_and_fall_back_to_treatment_cost(
    async_db_session, test_user, test_patient
):
    """cost=701, treatment.cost=2000, price_to_patient=0 -> revenue 2000, profit +1299."""
    from backend.routers.laboratories import get_lab_orders_stats

    lab = models.Laboratory(name="PR5A Stats Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.flush()

    treatment = models.Treatment(
        patient_id=test_patient.id,
        tooth_number=16,
        procedure="Crown Zirconia",
        diagnosis="Caries",
        cost=Decimal("2000.00"),
        discount=Decimal("0.00"),
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    async_db_session.add(treatment)
    await async_db_session.flush()

    linked_order = models.LabOrder(
        patient_id=test_patient.id,
        laboratory_id=lab.id,
        treatment_id=treatment.id,
        work_type="Crown",
        cost=Decimal("701.00"),
        price_to_patient=Decimal("0.00"),
        status="completed",
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    in_progress_order = models.LabOrder(
        patient_id=test_patient.id,
        laboratory_id=lab.id,
        work_type="Bridge",
        cost=Decimal("100.00"),
        price_to_patient=Decimal("150.00"),
        status="in_progress",
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    cancelled_order = models.LabOrder(
        patient_id=test_patient.id,
        laboratory_id=lab.id,
        work_type="Veneer",
        cost=Decimal("500.00"),
        price_to_patient=Decimal("1500.00"),
        status="cancelled",
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    async_db_session.add_all([linked_order, in_progress_order, cancelled_order])
    await async_db_session.flush()

    res = await get_lab_orders_stats(db=async_db_session, current_user=test_user)
    stats = res["data"]

    # linked order: fallback to treatment.cost (2000); in-progress: 150; cancelled: excluded.
    assert stats["total_revenue"] == 2150.0
    # cancelled cost (500) is excluded: 701 + 100.
    assert stats["total_cost"] == 801.0
    assert stats["profit"] == 1349.0
    assert stats["in_progress_orders"] == 1


@pytest.mark.asyncio
async def test_service_stats_summary_uses_same_revenue_rules(
    async_db_session, test_user, test_patient
):
    from backend.services.lab_service import LabService

    lab = models.Laboratory(name="PR5A Service Lab", tenant_id=test_user.tenant_id)
    async_db_session.add(lab)
    await async_db_session.flush()

    treatment = models.Treatment(
        patient_id=test_patient.id,
        tooth_number=21,
        procedure="Bridge",
        diagnosis="Caries",
        cost=Decimal("2000.00"),
        discount=Decimal("0.00"),
        tenant_id=test_user.tenant_id,
        doctor_id=test_user.id,
    )
    async_db_session.add(treatment)
    await async_db_session.flush()

    async_db_session.add(
        models.LabOrder(
            patient_id=test_patient.id,
            laboratory_id=lab.id,
            treatment_id=treatment.id,
            work_type="Bridge",
            cost=Decimal("701.00"),
            price_to_patient=Decimal("0.00"),
            status="completed",
            tenant_id=test_user.tenant_id,
            doctor_id=test_user.id,
        )
    )
    await async_db_session.flush()

    summary = await LabService(async_db_session, test_user.tenant_id).get_stats_summary()

    assert summary["total_revenue"] == 2000.0
    assert summary["total_cost"] == 701.0
    assert summary["profit"] == 1299.0
    assert summary["in_progress_orders"] == 0
