"""PR2 tests: treatment edit preservation, unified reference reversal, and no standard_price fallback."""

from datetime import date
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import select

from backend import models, schemas
from backend.auth import create_access_token, get_password_hash
from backend.models.inventory import (
    Batch,
    Material,
    StockItem,
    StockMovement,
    TreatmentMaterialUsage,
    Warehouse,
)
from backend.services.care_session_material_service import CareSessionMaterialService
from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
from backend.services.feature_service import FeatureFlagService
from backend.services.treatment_service import TreatmentService


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _headers(user: models.User) -> dict[str, str]:
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_treatment_edit_without_materials_preserves_stock_and_usage(async_db_session):
    db = async_db_session
    uid = _uid()
    tenant = models.Tenant(name=f"PR2 Clinic {uid}", is_active=True)
    db.add(tenant)
    await db.flush()

    doc = models.User(
        username=f"doc_{uid}",
        email=f"doc_{uid}@pr2.test",
        hashed_password="x",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="Pat PR2", age=28, phone=f"010{uid}")
    wh = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    mat = Material(
        tenant_id=tenant.id,
        name="Carpule",
        type="NON_DIVISIBLE",
        base_unit="pcs",
        packaging_ratio=1.0,
        standard_price=Decimal("500.00"),
    )
    db.add_all([doc, patient, wh, mat])
    await db.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"B-{uid}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("25.00"),
    )
    db.add(batch)
    await db.flush()

    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=10.0)
    db.add(si)
    await db.commit()

    svc = TreatmentService(db, tenant.id, doc)
    created = await svc.create_treatment(
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=16,
            procedure="Filling",
            cost=Decimal("500.00"),
            discount=Decimal("0.00"),
            consumedMaterials=[schemas.clinical.ConsumedMaterialItem(material_id=mat.id, quantity=2)],
        )
    )
    await db.refresh(si)
    assert si.quantity == pytest.approx(8.0)

    # 1. Edit notes & discount WITHOUT sending consumedMaterials -> no REVERSAL, usage preserved
    updated = await svc.update_treatment(
        created.id,
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=16,
            procedure="Filling",
            cost=Decimal("500.00"),
            discount=Decimal("50.00"),
            notes="Updated note only",
        ),
    )
    await db.refresh(si)
    assert si.quantity == pytest.approx(8.0)
    assert len(updated.consumedMaterials) == 1
    reversals = (
        await db.execute(
            select(StockMovement).where(
                StockMovement.tenant_id == tenant.id,
                StockMovement.reason == "REVERSAL",
            )
        )
    ).scalars().all()
    assert reversals == []

    usages = (
        await db.execute(
            select(TreatmentMaterialUsage).where(
                TreatmentMaterialUsage.treatment_id == created.id,
                TreatmentMaterialUsage.tenant_id == tenant.id,
            )
        )
    ).scalars().all()
    assert len(usages) == 1
    assert Decimal(str(usages[0].cost_calculated)) == Decimal("50.00")

    # 2. Edit consumedMaterials from 2 -> 1 unit: cost must be 25.00 (NOT 75.00 accumulated!)
    await svc.update_treatment(
        created.id,
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=16,
            procedure="Filling",
            cost=Decimal("500.00"),
            discount=Decimal("50.00"),
            notes="Reduced qty",
            consumedMaterials=[schemas.clinical.ConsumedMaterialItem(material_id=mat.id, quantity=1)],
        ),
    )
    await db.refresh(si)
    assert si.quantity == pytest.approx(9.0)
    usages_after = (
        await db.execute(
            select(TreatmentMaterialUsage).where(
                TreatmentMaterialUsage.treatment_id == created.id,
                TreatmentMaterialUsage.tenant_id == tenant.id,
            )
        )
    ).scalars().all()
    assert len(usages_after) == 1
    assert usages_after[0].quantity_used == pytest.approx(1.0)
    assert Decimal(str(usages_after[0].cost_calculated)) == Decimal("25.00")


@pytest.mark.asyncio
async def test_zero_batch_cost_returns_null_in_treatment_and_care_session(async_db_session):
    db = async_db_session
    uid = _uid()
    tenant = models.Tenant(name=f"PR2 NullCost {uid}", is_active=True)
    db.add(tenant)
    await db.flush()

    doc = models.User(
        username=f"doc_nc_{uid}",
        email=f"doc_nc_{uid}@pr2.test",
        hashed_password="x",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(
        tenant_id=tenant.id,
        name="Pat NC",
        age=29,
        phone=f"011{uid}",
        assigned_doctor_id=None,
    )
    wh = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    mat = Material(
        tenant_id=tenant.id,
        name="Unpriced Kit",
        type="NON_DIVISIBLE",
        base_unit="unit",
        packaging_ratio=1.0,
        standard_price=Decimal("500.00"),
    )
    db.add_all([doc, patient, wh, mat])
    await db.flush()
    patient.assigned_doctor_id = doc.id

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"Z-{uid}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("0.00"),
    )
    db.add(batch)
    await db.flush()
    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=5.0)
    db.add(si)

    # Enable native writes flag for CareSession path
    flag = (
        await db.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key == FEATURE_FLAG_CLINICAL_NATIVE_WRITES)
        )
    ).scalar_one_or_none()
    if not flag:
        flag = models.FeatureFlag(
            key=FEATURE_FLAG_CLINICAL_NATIVE_WRITES,
            description="Clinical native writes",
            is_global_enabled=True,
            rollout_percentage=0,
        )
        db.add(flag)
    await db.commit()
    await FeatureFlagService.set_tenant_override(db, tenant.id, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, True)

    # Treatment path
    tsvc = TreatmentService(db, tenant.id, doc)
    t = await tsvc.create_treatment(
        schemas.TreatmentCreate(
            patient_id=patient.id,
            tooth_number=11,
            procedure="Check",
            cost=Decimal("100.00"),
            consumedMaterials=[schemas.clinical.ConsumedMaterialItem(material_id=mat.id, quantity=1)],
        )
    )
    t_usage = (
        await db.execute(
            select(TreatmentMaterialUsage).where(TreatmentMaterialUsage.treatment_id == t.id)
        )
    ).scalars().first()
    assert t_usage.cost_calculated is None

    # CareSession path
    cs = models.CareSession(
        tenant_id=tenant.id,
        patient_id=patient.id,
        status="in_progress",
        provider_user_id=doc.id,
    )
    db.add(cs)
    await db.commit()

    csvc = CareSessionMaterialService(db, tenant.id, doc)
    cs_usages = await csvc.record_material_usage(
        patient.id,
        cs.id,
        schemas.CareSessionMaterialUsageCreate(
            items=[schemas.CareSessionMaterialItem(material_id=mat.id, quantity=1)]
        ),
    )
    assert cs_usages[0].cost_calculated is None


def test_post_treatment_materials_reverses_treatment_prefix_and_computes_cost(client, db_session):
    uid = _uid()
    tenant = models.Tenant(name=f"PR2 API {uid}", is_active=True)
    db_session.add(tenant)
    db_session.flush()

    doc = models.User(
        username=f"doc_api_{uid}",
        email=f"doc_api_{uid}@pr2.test",
        hashed_password=get_password_hash("testpass123"),
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    db_session.add(doc)
    db_session.flush()
    patient = models.Patient(
        tenant_id=tenant.id,
        name="Pat API",
        age=30,
        phone=f"012{uid}",
        assigned_doctor_id=doc.id,
        is_deleted=False,
    )
    wh = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    mat = Material(
        tenant_id=tenant.id,
        name="Needle",
        type="NON_DIVISIBLE",
        base_unit="pcs",
        packaging_ratio=1.0,
        standard_price=Decimal("300.00"),
    )
    db_session.add_all([patient, wh, mat])
    db_session.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"N-{uid}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("15.00"),
    )
    db_session.add(batch)
    db_session.flush()
    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=5.0)
    db_session.add(si)
    db_session.commit()

    headers = _headers(doc)
    create_res = client.post(
        "/api/v1/treatments",
        json={
            "patient_id": patient.id,
            "tooth_number": 21,
            "procedure": "Anesthesia",
            "cost": 200,
            "consumedMaterials": [{"material_id": mat.id, "quantity": 2}],
        },
        headers=headers,
    )
    assert create_res.status_code == 200, create_res.text
    tid = create_res.json()["data"]["id"]

    db_session.refresh(si)
    assert si.quantity == pytest.approx(3.0)

    # Save via POST /treatments/{id}/materials -> reverses TREATMENT:{id}, no double deduction
    save_res = client.post(
        f"/api/v1/treatments/{tid}/materials",
        json=[{"material_id": mat.id, "quantity_used": 1, "is_manual_override": True}],
        headers=headers,
    )
    assert save_res.status_code == 200, save_res.text
    rows = save_res.json()["data"]
    assert len(rows) == 1
    assert rows[0]["quantity_used"] == pytest.approx(1.0)
    # Doctor (without REPORT_READ) sees redacted cost_calculated = None
    assert rows[0]["cost_calculated"] is None

    # Verify persisted DB cost equals 15.00
    persisted_usage = (
        db_session.query(TreatmentMaterialUsage)
        .filter(TreatmentMaterialUsage.treatment_id == tid)
        .one()
    )
    assert Decimal(str(persisted_usage.cost_calculated)) == Decimal("15.00")

    db_session.refresh(si)
    assert si.quantity == pytest.approx(4.0)


def test_indivisible_material_normalization_costing_and_update_quantity(client, db_session):
    """Regression: INDIVISIBLE normalizes on create and existing INDIVISIBLE DB rows cost & update cleanly."""
    uid = _uid()
    tenant = models.Tenant(name=f"PR2 INDIV {uid}", is_active=True)
    db_session.add(tenant)
    db_session.flush()

    admin = models.User(
        username=f"admin_indiv_{uid}",
        email=f"admin_indiv_{uid}@pr2.test",
        hashed_password=get_password_hash("testpass123"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    db_session.add(admin)
    db_session.flush()

    patient = models.Patient(
        tenant_id=tenant.id,
        name="Pat Indiv",
        age=28,
        phone=f"015{uid}",
        assigned_doctor_id=admin.id,
        is_deleted=False,
    )
    wh = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    # Simulate an existing DB row created earlier with type="INDIVISIBLE"
    legacy_indiv = Material(
        tenant_id=tenant.id,
        name="QA Glove",
        type="INDIVISIBLE",
        base_unit="pcs",
        packaging_ratio=1.0,
        standard_price=Decimal("50.00"),
    )
    db_session.add_all([patient, wh, legacy_indiv])
    db_session.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=legacy_indiv.id,
        batch_number=f"GLV-{uid}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("50.00"),
    )
    db_session.add(batch)
    db_session.flush()
    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=4.0)
    db_session.add(si)
    db_session.commit()

    headers = _headers(admin)

    # 1. Creating a new material via API with type="INDIVISIBLE" normalizes to "NON_DIVISIBLE"
    create_mat = client.post(
        "/api/v1/inventory/materials",
        json={
            "name": "Normalized Mask",
            "type": "INDIVISIBLE",
            "base_unit": "pcs",
            "packaging_ratio": 1.0,
            "standard_price": 10.0,
        },
        headers=headers,
    )
    assert create_mat.status_code == 200, create_mat.text
    assert create_mat.json()["data"]["type"] == "NON_DIVISIBLE"

    # 2. Create treatment using 2 units of legacy INDIVISIBLE material -> stock 4 -> 2, cost = 100
    create_tx = client.post(
        "/api/v1/treatments",
        json={
            "patient_id": patient.id,
            "tooth_number": 16,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": legacy_indiv.id, "quantity": 2}],
        },
        headers=headers,
    )
    assert create_tx.status_code == 200, create_tx.text
    tid = create_tx.json()["data"]["id"]

    db_session.refresh(si)
    assert si.quantity == pytest.approx(2.0)

    mats_after_create = client.get(f"/api/v1/treatments/{tid}/materials", headers=headers)
    assert mats_after_create.status_code == 200
    rows_create = mats_after_create.json()["data"]
    assert len(rows_create) == 1
    assert rows_create[0]["quantity_used"] == pytest.approx(2.0)
    assert rows_create[0]["cost_calculated"] == pytest.approx(100.0)

    # 3. Update treatment quantity from 2 -> 1 -> restores 1 unit (stock 2 -> 3), cost = 50
    update_tx = client.put(
        f"/api/v1/treatments/{tid}",
        json={
            "patient_id": patient.id,
            "tooth_number": 16,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": legacy_indiv.id, "quantity": 1}],
        },
        headers=headers,
    )
    assert update_tx.status_code == 200, update_tx.text

    db_session.refresh(si)
    assert si.quantity == pytest.approx(3.0)

    mats_after_update = client.get(f"/api/v1/treatments/{tid}/materials", headers=headers)
    assert mats_after_update.status_code == 200
    rows_update = mats_after_update.json()["data"]
    assert len(rows_update) == 1
    assert rows_update[0]["quantity_used"] == pytest.approx(1.0)
    assert rows_update[0]["cost_calculated"] == pytest.approx(50.0)

    # 4. Pre-existing corrupted row (quantity_used=None, weight_score=1.0 on INDIVISIBLE)
    # must still trigger repair when PUT sends quantity=1.
    usage_row = (
        db_session.query(TreatmentMaterialUsage)
        .filter(TreatmentMaterialUsage.treatment_id == tid)
        .one()
    )
    usage_row.quantity_used = None
    usage_row.cost_calculated = None
    usage_row.weight_score = 1.0
    db_session.commit()

    repair_tx = client.put(
        f"/api/v1/treatments/{tid}",
        json={
            "patient_id": patient.id,
            "tooth_number": 16,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": legacy_indiv.id, "quantity": 1}],
        },
        headers=headers,
    )
    assert repair_tx.status_code == 200, repair_tx.text
    db_session.refresh(si)
    assert si.quantity == pytest.approx(3.0)

    mats_repaired = client.get(f"/api/v1/treatments/{tid}/materials", headers=headers).json()["data"]
    assert mats_repaired[0]["quantity_used"] == pytest.approx(1.0)
    assert mats_repaired[0]["cost_calculated"] == pytest.approx(50.0)


def test_treatment_edit_succeeds_when_remaining_stock_is_zero(client, db_session):
    """Regression: reversing stock must flush before validate_treatment_stock under autoflush=False."""
    uid = _uid()
    tenant = models.Tenant(name=f"PR2 ZERO {uid}", is_active=True)
    db_session.add(tenant)
    db_session.flush()

    admin = models.User(
        username=f"admin_zero_{uid}",
        email=f"admin_zero_{uid}@pr2.test",
        hashed_password=get_password_hash("testpass123"),
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    db_session.add(admin)
    db_session.flush()

    patient = models.Patient(
        tenant_id=tenant.id,
        name="Pat Zero",
        age=31,
        phone=f"011{uid}",
        assigned_doctor_id=admin.id,
        is_deleted=False,
    )
    wh = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    mat = Material(
        tenant_id=tenant.id,
        name="Exact Stock Glove",
        type="NON_DIVISIBLE",
        base_unit="pcs",
        packaging_ratio=1.0,
        standard_price=Decimal("50.00"),
    )
    db_session.add_all([patient, wh, mat])
    db_session.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"Z-{uid}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("50.00"),
    )
    db_session.add(batch)
    db_session.flush()
    si = StockItem(tenant_id=tenant.id, warehouse_id=wh.id, batch_id=batch.id, quantity=2.0)
    db_session.add(si)
    db_session.commit()

    headers = _headers(admin)

    # 1. Consume all 2 units -> remaining stock is 0.0
    create_tx = client.post(
        "/api/v1/treatments",
        json={
            "patient_id": patient.id,
            "tooth_number": 26,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": mat.id, "quantity": 2}],
        },
        headers=headers,
    )
    assert create_tx.status_code == 200, create_tx.text
    tid = create_tx.json()["data"]["id"]

    db_session.refresh(si)
    assert si.quantity == pytest.approx(0.0)

    # 2. Reduce quantity from 2 -> 1 while remaining stock is 0 -> must succeed and restore 1 unit
    reduce_tx = client.put(
        f"/api/v1/treatments/{tid}",
        json={
            "patient_id": patient.id,
            "tooth_number": 26,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": mat.id, "quantity": 1}],
        },
        headers=headers,
    )
    assert reduce_tx.status_code == 200, reduce_tx.text
    db_session.refresh(si)
    assert si.quantity == pytest.approx(1.0)
    rows = client.get(f"/api/v1/treatments/{tid}/materials", headers=headers).json()["data"]
    assert rows[0]["quantity_used"] == pytest.approx(1.0)
    assert rows[0]["cost_calculated"] == pytest.approx(50.0)

    # 3. Increase quantity back from 1 -> 2 while remaining stock is 1 -> must succeed (stock -> 0)
    increase_tx = client.put(
        f"/api/v1/treatments/{tid}",
        json={
            "patient_id": patient.id,
            "tooth_number": 26,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": mat.id, "quantity": 2}],
        },
        headers=headers,
    )
    assert increase_tx.status_code == 200, increase_tx.text
    db_session.refresh(si)
    assert si.quantity == pytest.approx(0.0)

    # 4. Requesting 5 (> total 2) must fail with 400 and roll back reversal cleanly (stock stays 0)
    overflow_tx = client.put(
        f"/api/v1/treatments/{tid}",
        json={
            "patient_id": patient.id,
            "tooth_number": 26,
            "procedure": "Checkup",
            "cost": 300,
            "consumedMaterials": [{"material_id": mat.id, "quantity": 5}],
        },
        headers=headers,
    )
    assert overflow_tx.status_code == 400, overflow_tx.text
    db_session.refresh(si)
    assert si.quantity == pytest.approx(0.0)
