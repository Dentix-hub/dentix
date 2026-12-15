"""PR-5B inventory UX regressions.

Covers stock-summary field preservation, whole-package receiving, deduplicated
low-stock bell alerts, and the default main warehouse created at registration.
"""

from datetime import date

import pytest
from sqlalchemy import func, select

from backend import models, schemas
from backend.models.inventory import Batch, Material, MaterialCategory, StockItem, Warehouse
from backend.routers.auth import register as register_router
from backend.services.inventory_service import InventoryService


def _material(tenant_id, *, name, material_type="NON_DIVISIBLE", threshold=5, price=0, category_id=None):
    return Material(
        tenant_id=tenant_id,
        name=name,
        type=material_type,
        base_unit="box",
        alert_threshold=threshold,
        standard_price=price,
        category_id=category_id,
    )


def _user(tenant_id, username):
    return models.User(
        username=username,
        email=f"{username}@pr5b.test",
        hashed_password="not-a-real-hash",
        role="admin",
        tenant_id=tenant_id,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_stock_summary_exposes_editable_material_fields(async_db_session):
    tenant = models.Tenant(name="PR5B Summary Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    category = MaterialCategory(
        tenant_id=tenant.id,
        name_en="PR5B Category",
        name_ar="تصنيف PR5B",
        default_type="DIVISIBLE",
        default_unit="g",
    )
    async_db_session.add(category)
    await async_db_session.flush()

    material = _material(
        tenant.id,
        name="PR5B Composite",
        threshold=3,
        price=12.5,
        category_id=category.id,
    )
    warehouse = Warehouse(tenant_id=tenant.id, name="PR5B Warehouse", type="MAIN")
    async_db_session.add_all([material, warehouse])
    await async_db_session.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=material.id,
        batch_number="PR5B-BATCH",
        expiry_date=date(2030, 1, 1),
    )
    async_db_session.add(batch)
    await async_db_session.flush()
    async_db_session.add(
        StockItem(
            tenant_id=tenant.id,
            warehouse_id=warehouse.id,
            batch_id=batch.id,
            quantity=4,
        )
    )
    await async_db_session.commit()

    summary = await InventoryService().get_material_stock_summary(tenant.id, db=async_db_session)
    row = next(item for item in summary if item.material_id == material.id)

    assert row.category_id == category.id
    assert row.alert_threshold == 3
    assert float(row.standard_price) == 12.5


@pytest.mark.asyncio
async def test_receive_stock_rejects_fractional_package_count(async_db_session):
    tenant = models.Tenant(name="PR5B Receive Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    material = _material(tenant.id, name="PR5B Receive Material")
    warehouse = Warehouse(tenant_id=tenant.id, name="PR5B Receive Warehouse", type="MAIN")
    user = _user(tenant.id, "pr5b_receive_admin")
    async_db_session.add_all([material, warehouse, user])
    await async_db_session.commit()

    with pytest.raises(ValueError, match="whole number"):
        await InventoryService().add_stock(
            material_id=material.id,
            warehouse_id=warehouse.id,
            batch_data=schemas.BatchBase(
                batch_number="PR5B-FRACTION",
                expiry_date=date(2030, 1, 1),
                cost_per_unit=10,
            ),
            quantity=0.5,
            tenant_id=tenant.id,
            user_id=user.id,
            db=async_db_session,
        )

    count = await async_db_session.scalar(
        select(func.count(StockItem.id)).where(StockItem.tenant_id == tenant.id)
    )
    assert count == 0


@pytest.mark.asyncio
async def test_consume_stock_creates_deduplicated_low_stock_notification(async_db_session):
    tenant = models.Tenant(name="PR5B Alert Clinic", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    material = _material(tenant.id, name="PR5B Alert Material", threshold=5)
    warehouse = Warehouse(tenant_id=tenant.id, name="PR5B Alert Warehouse", type="MAIN")
    user = _user(tenant.id, "pr5b_alert_admin")
    async_db_session.add_all([material, warehouse, user])
    await async_db_session.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=material.id,
        batch_number="PR5B-ALERT",
        expiry_date=date(2030, 1, 1),
    )
    async_db_session.add(batch)
    await async_db_session.flush()
    async_db_session.add(
        StockItem(
            tenant_id=tenant.id,
            warehouse_id=warehouse.id,
            batch_id=batch.id,
            quantity=6,
        )
    )
    await async_db_session.commit()

    service = InventoryService()
    await service.consume_stock(
        material_id=material.id,
        quantity=1,
        tenant_id=tenant.id,
        user_id=user.id,
        db=async_db_session,
    )
    # Remaining stock is now exactly at the threshold; a second consumption must
    # not create another unread alert for the same material.
    await service.consume_stock(
        material_id=material.id,
        quantity=1,
        tenant_id=tenant.id,
        user_id=user.id,
        db=async_db_session,
    )

    alerts = (
        await async_db_session.execute(
            select(models.Notification).where(
                models.Notification.tenant_id == tenant.id,
                models.Notification.type == "low_stock",
    )
        )
    ).scalars().all()
    assert len(alerts) == 1
    assert f"[material:{material.id}]" in alerts[0].content


@pytest.fixture
async def professional_trial_plan(async_db_session):
    plan = models.SubscriptionPlan(
        name="professional",
        display_name_ar="الباقة الاحترافية",
        price=400.0,
        duration_days=30,
        max_users=5,
        is_active=True,
    )
    async_db_session.add(plan)
    await async_db_session.commit()
    await async_db_session.refresh(plan)
    return plan


@pytest.mark.asyncio
async def test_clinic_registration_creates_main_warehouse(async_db_session, professional_trial_plan):
    register_fn = getattr(
        register_router.register_clinic,
        "__wrapped__",
        register_router.register_clinic,
    )
    await register_fn(
        request=None,
        clinic_name="PR5B Registered Clinic",
        admin_username="pr5b_owner",
        admin_email="pr5b_owner@test.com",
        admin_password="StrongPassword123!",
        contact_phone="01055556666",
        db=async_db_session,
    )

    tenant_id = await async_db_session.scalar(
        select(models.Tenant.id).where(models.Tenant.name == "PR5B Registered Clinic")
    )
    assert tenant_id is not None

    warehouse = (
        await async_db_session.execute(
            select(Warehouse).where(
                Warehouse.tenant_id == tenant_id,
                Warehouse.name == "المخزن الرئيسي",
            )
        )
    ).scalars().first()
    assert warehouse is not None
    assert warehouse.type == "MAIN"
