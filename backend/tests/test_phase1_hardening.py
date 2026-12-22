"""Regression tests for PR-3 Phase 1 structural hardening (Fixes 4, 6, and 7)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend import models, schemas
from backend.auth import create_access_token
from backend.crud import billing as crud_billing
from backend.database import get_async_db
from backend.main import app
from backend.services.clinical_command_service import ClinicalCommandService
from backend.services.clinical_rollout_service import (
    ClinicalRolloutService,
    FEATURE_FLAG_CLINICAL_FINANCE_READ,
)
from backend.services.clinical_service import ClinicalService
from backend.services.lab_service import LabService, LabServiceError
from backend.services.treatment_service import TreatmentService


@pytest.fixture
async def hardening_seed(async_db_session):
    tenant = models.Tenant(name="Hardening Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    doctor = models.User(
        username="hardening_doc",
        email="hardening_doc@test.com",
        full_name="Dr. Hardening",
        hashed_password="hash",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id,
        name="Hardening Patient",
        age=32,
        phone="0500001111",
    )
    deleted_patient = models.Patient(
        tenant_id=tenant.id,
        name="Deleted Patient",
        age=44,
        phone="0500002222",
        is_deleted=True,
    )
    lab = models.Laboratory(
        tenant_id=tenant.id,
        name="Hardening Dental Lab",
        phone="0509998888",
    )
    async_db_session.add_all([doctor, patient, deleted_patient, lab])
    await async_db_session.flush()

    token = create_access_token(
        {
            "sub": doctor.username,
            "user_id": doctor.id,
            "role": doctor.role,
            "tenant_id": tenant.id,
        }
    )
    headers = {"Authorization": f"Bearer {token}"}
    return {
        "tenant": tenant,
        "doctor": doctor,
        "patient": patient,
        "deleted_patient": deleted_patient,
        "lab": lab,
        "headers": headers,
    }


@pytest.mark.asyncio
async def test_fix4_cancel_standalone_order_deletes_synthetic_treatment(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    lab = hardening_seed["lab"]
    doctor = hardening_seed["doctor"]

    svc = LabService(async_db_session, tenant.id)
    order = await svc.create_lab_order(
        schemas.LabOrderCreate(
            patient_id=patient.id,
            laboratory_id=lab.id,
            work_type="Crown",
            tooth_number="16",
            cost=250.0,
            price_to_patient=900.0,
        ),
        doctor_id=doctor.id,
    )
    await async_db_session.commit()

    link_note = f"Link:LabOrder:{order.id}"
    synth_before = (
        await async_db_session.execute(
            select(models.Treatment).where(
                models.Treatment.patient_id == patient.id,
                models.Treatment.notes == link_note,
            )
        )
    ).scalars().first()
    assert synth_before is not None

    await svc.update_lab_order(
        order.id,
        schemas.LabOrderUpdate(status="cancelled"),
        current_user=doctor,
    )
    await async_db_session.commit()

    synth_after = (
        await async_db_session.execute(
            select(models.Treatment).where(
                models.Treatment.patient_id == patient.id,
                models.Treatment.notes == link_note,
            )
        )
    ).scalars().first()
    assert synth_after is None


@pytest.mark.asyncio
async def test_fix4_linking_standalone_order_to_treatment_deletes_synthetic(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    lab = hardening_seed["lab"]
    doctor = hardening_seed["doctor"]

    real_tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=16,
        procedure="Crown",
        cost=1100.0,
        status="In Progress",
    )
    async_db_session.add(real_tx)
    await async_db_session.flush()

    svc = LabService(async_db_session, tenant.id)
    order = await svc.create_lab_order(
        schemas.LabOrderCreate(
            patient_id=patient.id,
            laboratory_id=lab.id,
            work_type="Crown",
            tooth_number="16",
            cost=250.0,
            price_to_patient=1100.0,
        ),
        doctor_id=doctor.id,
    )
    await async_db_session.commit()

    link_note = f"Link:LabOrder:{order.id}"
    assert (
        await async_db_session.execute(
            select(models.Treatment).where(models.Treatment.notes == link_note)
        )
    ).scalars().first() is not None

    await svc.update_lab_order(
        order.id,
        schemas.LabOrderUpdate(treatment_id=real_tx.id),
        current_user=doctor,
    )
    await async_db_session.commit()

    assert (
        await async_db_session.execute(
            select(models.Treatment).where(models.Treatment.notes == link_note)
        )
    ).scalars().first() is None
    assert (
        await async_db_session.execute(
            select(models.Treatment).where(models.Treatment.id == real_tx.id)
        )
    ).scalars().first() is not None


@pytest.mark.asyncio
async def test_fix4_rejects_in_clinic_on_handoff_and_put(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    lab = hardening_seed["lab"]
    doctor = hardening_seed["doctor"]

    in_clinic_tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=21,
        procedure="Crown",
        cost=800.0,
        status="In Progress",
        lab_choice="in_clinic",
    )
    in_clinic_wi = models.ClinicalWorkItem(
        tenant_id=tenant.id,
        patient_id=patient.id,
        kind="procedure",
        code="PROS_CROWN",
        status="active",
        lab_choice="in_clinic",
    )
    flag = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == "clinical_vnext_native_writes")
        )
    ).scalars().first()
    if not flag:
        flag = models.FeatureFlag(
            key="clinical_vnext_native_writes",
            description="Native writes",
            is_global_enabled=False,
            rollout_percentage=0,
        )
        async_db_session.add(flag)
        await async_db_session.flush()
    async_db_session.add_all(
        [
            in_clinic_tx,
            in_clinic_wi,
            models.TenantFeature(
                tenant_id=tenant.id,
                feature_key="clinical_vnext_native_writes",
                is_enabled=True,
            ),
        ]
    )
    await async_db_session.flush()

    svc = LabService(async_db_session, tenant.id)
    with pytest.raises(LabServiceError) as exc_handoff:
        await svc.create_clinical_lab_handoff(
            patient.id,
            in_clinic_wi.id,
            schemas.LabHandoffCreate(
                laboratory_id=lab.id,
                work_type="Crown",
                tooth_number="21",
                cost=100.0,
            ),
            current_user=doctor,
        )
    assert exc_handoff.value.status_code == 422

    order = await svc.create_lab_order(
        schemas.LabOrderCreate(
            patient_id=patient.id,
            laboratory_id=lab.id,
            work_type="Crown",
            tooth_number="21",
            cost=150.0,
        ),
        doctor_id=doctor.id,
    )
    await async_db_session.commit()

    with pytest.raises(LabServiceError) as exc_put_tx:
        await svc.update_lab_order(
            order.id,
            schemas.LabOrderUpdate(treatment_id=in_clinic_tx.id),
            current_user=doctor,
        )
    assert exc_put_tx.value.status_code == 422

    with pytest.raises(LabServiceError) as exc_put_wi:
        await svc.update_lab_order(
            order.id,
            schemas.LabOrderUpdate(work_item_id=in_clinic_wi.id),
            current_user=doctor,
        )
    assert exc_put_wi.value.status_code == 422


@pytest.mark.asyncio
async def test_fix4_stats_exclude_cancelled_orders_and_deleted_treatments(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    lab = hardening_seed["lab"]
    doctor = hardening_seed["doctor"]
    headers = hardening_seed["headers"]

    deleted_tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=14,
        procedure="Crown",
        cost=5000.0,
        status="Done",
        is_deleted=True,
    )
    async_db_session.add(deleted_tx)
    await async_db_session.flush()

    active_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        doctor_id=doctor.id,
        work_type="Crown",
        tooth_number="16",
        cost=200.0,
        price_to_patient=900.0,
        status="pending",
    )
    cancelled_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        doctor_id=doctor.id,
        work_type="Bridge",
        tooth_number="11,12,13",
        cost=800.0,
        price_to_patient=3000.0,
        status="cancelled",
    )
    order_with_deleted_tx = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        doctor_id=doctor.id,
        treatment_id=deleted_tx.id,
        work_type="Crown",
        tooth_number="14",
        cost=100.0,
        price_to_patient=0.0,
        status="pending",
    )
    async_db_session.add_all([active_order, cancelled_order, order_with_deleted_tx])
    await async_db_session.commit()

    async def _override_get_db():
        yield async_db_session

    app.dependency_overrides[get_async_db] = _override_get_db
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            summary_res = await client.get("/api/v1/lab-orders/stats/summary", headers=headers)
            assert summary_res.status_code == 200
            summary = summary_res.json()["data"]
            assert summary["total_orders"] == 2
            assert summary["total_cost"] == pytest.approx(300.0)
            assert summary["total_revenue"] == pytest.approx(900.0)

            lab_res = await client.get(f"/api/v1/laboratories/{lab.id}/stats", headers=headers)
            assert lab_res.status_code == 200
            lab_stats = lab_res.json()
            assert lab_stats["total_orders"] == 2
            assert lab_stats["total_cost"] == pytest.approx(300.0)
            assert lab_stats["total_revenue"] == pytest.approx(900.0)
    finally:
        app.dependency_overrides.pop(get_async_db, None)


@pytest.mark.asyncio
async def test_fix4_enforce_mode_blocks_lab_writes_with_403(
    async_db_session, hardening_seed, monkeypatch
):
    from backend.core.commercial_registry import CapabilityKey
    from backend.services.entitlement_service import EntitlementService

    tenant = hardening_seed["tenant"]
    headers = hardening_seed["headers"]
    await async_db_session.commit()

    orig_eval = EntitlementService.evaluate_tenant_entitlements

    def _labs_blocked_eval(*args, **kwargs):
        res = orig_eval(*args, **kwargs)
        res.can_write_clinical = True
        res.can_write_billable = True
        res.commercial_decisions = {
            **dict(res.commercial_decisions or {}),
            CapabilityKey.LABORATORIES.value: {
                "allowed": False,
                "explanation_en": "Laboratories disabled by plan",
            },
        }
        return res

    monkeypatch.setattr(
        "backend.core.config.get_subscription_enforcement_mode",
        lambda: "enforce",
    )
    monkeypatch.setattr(
        EntitlementService,
        "evaluate_tenant_entitlements",
        staticmethod(_labs_blocked_eval),
    )

    async def _override_get_db():
        yield async_db_session

    app.dependency_overrides[get_async_db] = _override_get_db
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.post(
                "/api/v1/laboratories",
                json={"name": "Blocked Lab", "phone": "0500000000"},
                headers=headers,
            )
    finally:
        app.dependency_overrides.pop(get_async_db, None)
    assert res.status_code == 403
    assert "Laboratories disabled" in str(res.json())
    assert tenant.id is not None


@pytest.mark.asyncio
async def test_fix6_clinical_service_delivery_date_and_soft_deletes(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    deleted_patient = hardening_seed["deleted_patient"]
    lab = hardening_seed["lab"]
    doctor = hardening_seed["doctor"]

    delivery_dt = datetime.now(timezone.utc) + timedelta(days=5)
    async_db_session.add_all(
        [
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doctor.id,
                tooth_number=11,
                procedure="Visible Tx",
                cost=100.0,
                status="Done",
                is_deleted=False,
            ),
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doctor.id,
                tooth_number=12,
                procedure="Deleted Tx",
                cost=200.0,
                status="Done",
                is_deleted=True,
            ),
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=deleted_patient.id,
                doctor_id=doctor.id,
                tooth_number=13,
                procedure="Ghost Patient Tx",
                cost=300.0,
                status="Done",
                is_deleted=False,
            ),
            models.LabOrder(
                tenant_id=tenant.id,
                patient_id=patient.id,
                laboratory_id=lab.id,
                doctor_id=doctor.id,
                work_type="Crown",
                status="pending",
                cost=150.0,
                delivery_date=delivery_dt,
            ),
        ]
    )
    await async_db_session.commit()

    svc = ClinicalService(async_db_session, tenant.id, doctor.id)
    recent = await svc.get_recent_treatments()
    assert [t["procedure"] for t in recent] == ["Visible Tx"]

    orders = await svc.get_lab_orders()
    assert len(orders) == 1
    assert orders[0]["delivery_date"] == str(delivery_dt.replace(tzinfo=None)) or str(delivery_dt.date()) in orders[0]["delivery_date"]
    assert orders[0]["due_date"] == orders[0]["delivery_date"]


@pytest.mark.asyncio
async def test_fix6_is_shadow_active_with_only_native_writes(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    doctor = hardening_seed["doctor"]
    flag = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == "clinical_vnext_native_writes")
        )
    ).scalars().first()
    if not flag:
        flag = models.FeatureFlag(
            key="clinical_vnext_native_writes",
            description="Native writes",
            is_global_enabled=False,
            rollout_percentage=0,
        )
        async_db_session.add(flag)
        await async_db_session.flush()
    async_db_session.add(
        models.TenantFeature(
            tenant_id=tenant.id,
            feature_key="clinical_vnext_native_writes",
            is_enabled=True,
        )
    )
    await async_db_session.commit()

    svc = TreatmentService(async_db_session, tenant.id, doctor)
    assert await svc._is_shadow_active() is True


@pytest.mark.asyncio
async def test_fix6_crud_billing_excludes_deleted_treatments(async_db_session, hardening_seed):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    doctor = hardening_seed["doctor"]
    now = datetime.now(timezone.utc)

    async_db_session.add_all(
        [
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doctor.id,
                tooth_number=16,
                procedure="Active Filling",
                cost=400.0,
                discount=50.0,
                status="Done",
                date=now,
                is_deleted=False,
            ),
            models.Treatment(
                tenant_id=tenant.id,
                patient_id=patient.id,
                doctor_id=doctor.id,
                tooth_number=17,
                procedure="Deleted Crown",
                cost=1200.0,
                discount=0.0,
                status="Done",
                date=now,
                is_deleted=True,
            ),
        ]
    )
    await async_db_session.commit()

    txs = await crud_billing.get_treatments(async_db_session, patient.id, tenant.id)
    assert [t.procedure for t in txs] == ["Active Filling"]

    revenue = await crud_billing.get_doctor_revenue(
        async_db_session,
        doctor.id,
        now - timedelta(days=1),
        now + timedelta(days=1),
    )
    assert float(revenue["revenue"]) == pytest.approx(350.0)
    assert revenue["treatment_count"] == 1

    stats = await crud_billing.get_financial_stats(async_db_session, tenant.id)
    assert float(stats["total_revenue"]) == pytest.approx(350.0)


@pytest.mark.asyncio
async def test_fix6_tooth_detail_includes_combined_bridge_and_excludes_deleted(
    async_db_session, hardening_seed
):
    tenant = hardening_seed["tenant"]
    patient = hardening_seed["patient"]
    doctor = hardening_seed["doctor"]

    bridge = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=14,
        tooth_numbers="14,15,16",
        procedure="Bridge",
        cost=2400.0,
        status="Done",
    )
    deleted_tx = models.Treatment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        tooth_number=15,
        procedure="Deleted Filling",
        cost=200.0,
        status="Done",
        is_deleted=True,
    )
    flag = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == "clinical_vnext_primary")
        )
    ).scalars().first()
    if not flag:
        flag = models.FeatureFlag(
            key="clinical_vnext_primary",
            description="Clinical primary",
            is_global_enabled=False,
            rollout_percentage=0,
        )
        async_db_session.add(flag)
        await async_db_session.flush()
    async_db_session.add_all(
        [
            bridge,
            deleted_tx,
            models.TenantFeature(
                tenant_id=tenant.id,
                feature_key="clinical_vnext_primary",
                is_enabled=True,
            ),
        ]
    )
    await async_db_session.commit()

    cmd = ClinicalCommandService(async_db_session, tenant.id, current_user=doctor)
    detail = await cmd.get_tooth_detail(patient.id, "15")
    legacy_procedures = [t.procedure for t in detail.legacy_treatments]
    assert legacy_procedures == ["Bridge"]


@pytest.mark.asyncio
async def test_fix7_finance_read_flag_stays_off_across_rollout_transitions(
    async_db_session, hardening_seed
):
    tenant = hardening_seed["tenant"]
    admin = hardening_seed["doctor"]
    rollout = ClinicalRolloutService(async_db_session)

    for mode in (
        "LEGACY_ONLY",
        "SHADOW",
        "VNEXT_PRIMARY_READ_ONLY",
        "VNEXT_PRIMARY_READ_WRITE",
        "LEGACY_ONLY",
    ):
        resp = await rollout.set_tenant_rollout_mode(
            tenant_id=tenant.id,
            target_mode=mode,
            admin_user=admin,
        )
        assert resp.flags[FEATURE_FLAG_CLINICAL_FINANCE_READ] is False
