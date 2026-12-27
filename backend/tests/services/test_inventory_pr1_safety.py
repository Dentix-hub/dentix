"""PR1 inventory safety, session RBAC, expiry, disposal, and history-lock tests."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import func, select

from backend import models, schemas
from backend.auth import create_access_token, get_password_hash
from backend.models.inventory import (
    Batch,
    Material,
    MaterialSession,
    StockItem,
    StockMovement,
    Warehouse,
)
from backend.services.inventory_learning_service import InventoryLearningService
from backend.services.inventory_service import InventoryService, MaterialLockedError


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _auth_headers(user: models.User) -> dict[str, str]:
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return {"Authorization": f"Bearer {token}"}


def _sync_seed_tenant(db_session, *, tz: str = "Africa/Cairo"):
    uid = _uid()
    tenant = models.Tenant(name=f"PR1 Clinic {uid}", is_active=True, timezone=tz)
    db_session.add(tenant)
    db_session.flush()

    users = {}
    for role in ("admin", "doctor", "nurse"):
        u = models.User(
            username=f"{role}_{uid}",
            email=f"{role}_{uid}@pr1.test",
            hashed_password=get_password_hash("testpass123"),
            role=role,
            tenant_id=tenant.id,
            is_active=True,
        )
        db_session.add(u)
        db_session.flush()
        users[role] = u

    wh_main = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    wh_clinic = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    db_session.add_all([wh_main, wh_clinic])
    db_session.commit()
    return tenant, users, wh_main, wh_clinic


async def _async_seed(async_db_session, *, tz: str = "Africa/Cairo"):
    uid = _uid()
    tenant = models.Tenant(name=f"PR1 Async Clinic {uid}", is_active=True, timezone=tz)
    async_db_session.add(tenant)
    await async_db_session.flush()

    user = models.User(
        username=f"admin_{uid}",
        email=f"admin_{uid}@pr1.test",
        hashed_password="x",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    wh_main = Warehouse(tenant_id=tenant.id, name="Main", type="MAIN")
    wh_clinic = Warehouse(tenant_id=tenant.id, name="Clinic", type="CLINIC")
    async_db_session.add_all([user, wh_main, wh_clinic])
    await async_db_session.commit()
    return tenant, user, wh_main, wh_clinic


@pytest.mark.asyncio
async def test_divisible_close_does_not_wipe_unopened_quantity(async_db_session):
    db = async_db_session
    tenant, user, wh_main, _ = await _async_seed(db)
    svc = InventoryService()

    mat = Material(
        tenant_id=tenant.id,
        name="Composite Syringe",
        type="DIVISIBLE",
        base_unit="g",
        packaging_ratio=4.0,
    )
    db.add(mat)
    await db.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"B-{_uid()}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("25.00"),
    )
    db.add(batch)
    await db.flush()

    # Single StockItem representing 40g in bulk; open 1 syringe (4g) -> 36g left.
    stock_item = StockItem(
        tenant_id=tenant.id,
        warehouse_id=wh_main.id,
        batch_id=batch.id,
        quantity=40.0,
    )
    db.add(stock_item)
    await db.commit()

    session = await svc.open_session(stock_item.id, user.id, db=db)
    await db.refresh(stock_item)
    assert stock_item.quantity == pytest.approx(36.0)

    await InventoryLearningService(db).close_session(session.id, 4.0, user.id)
    await db.refresh(stock_item)
    assert stock_item.quantity == pytest.approx(36.0)


@pytest.mark.asyncio
async def test_transfer_divisible_creates_separate_items_and_blocks_partial_or_active(async_db_session):
    db = async_db_session
    tenant, user, wh_main, wh_clinic = await _async_seed(db)
    svc = InventoryService()

    mat = Material(
        tenant_id=tenant.id,
        name="Resin Pack",
        type="DIVISIBLE",
        base_unit="g",
        packaging_ratio=4.0,
    )
    db.add(mat)
    await db.flush()

    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"B-{_uid()}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("10.00"),
    )
    db.add(batch)
    await db.flush()

    src = StockItem(
        tenant_id=tenant.id,
        warehouse_id=wh_main.id,
        batch_id=batch.id,
        quantity=40.0,
    )
    db.add(src)
    await db.commit()

    # Partial package transfer must be rejected
    with pytest.raises(ValueError, match="full packages"):
        await svc.transfer_stock(src.id, wh_clinic.id, 2.5, tenant.id, user.id, db=db)

    # Transfer 10 full syringes (40g) -> 10 separate StockItems in clinic warehouse
    await svc.transfer_stock(src.id, wh_clinic.id, 40.0, tenant.id, user.id, db=db)
    clinic_items = (
        await db.execute(
            select(StockItem).where(
                StockItem.warehouse_id == wh_clinic.id,
                StockItem.batch_id == batch.id,
            )
        )
    ).scalars().all()
    assert len(clinic_items) == 10
    assert all(item.quantity == pytest.approx(4.0) for item in clinic_items)

    # Open 1 syringe and try transferring it -> rejected
    sess = await svc.open_session(clinic_items[0].id, user.id, db=db)
    with pytest.raises(ValueError, match="active session"):
        await svc.transfer_stock(clinic_items[0].id, wh_main.id, 4.0, tenant.id, user.id, db=db)

    # Close that syringe -> 9 unopened syringes remain intact
    await InventoryLearningService(db).close_session(sess.id, 4.0, user.id)
    remaining = (
        await db.execute(
            select(StockItem).where(
                StockItem.warehouse_id == wh_clinic.id,
                StockItem.batch_id == batch.id,
                StockItem.quantity > 0,
            )
        )
    ).scalars().all()
    assert len(remaining) == 9
    assert sum(item.quantity for item in remaining) == pytest.approx(36.0)


@pytest.mark.asyncio
async def test_delete_warehouse_blocked_for_active_closed_session_or_movement(async_db_session):
    db = async_db_session
    tenant, user, wh_active, wh_closed = await _async_seed(db)
    wh_move = Warehouse(tenant_id=tenant.id, name="MoveWH", type="CLINIC")
    db.add(wh_move)
    await db.flush()

    mat = Material(
        tenant_id=tenant.id, name="Tool", type="NON_DIVISIBLE", base_unit="pcs", packaging_ratio=1.0
    )
    db.add(mat)
    await db.flush()
    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"B-{_uid()}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("5.00"),
    )
    db.add(batch)
    await db.flush()

    si_active = StockItem(tenant_id=tenant.id, warehouse_id=wh_active.id, batch_id=batch.id, quantity=0)
    si_closed = StockItem(tenant_id=tenant.id, warehouse_id=wh_closed.id, batch_id=batch.id, quantity=0)
    si_move = StockItem(tenant_id=tenant.id, warehouse_id=wh_move.id, batch_id=batch.id, quantity=0)
    db.add_all([si_active, si_closed, si_move])
    await db.flush()

    db.add(MaterialSession(tenant_id=tenant.id, stock_item_id=si_active.id, status="ACTIVE"))
    db.add(MaterialSession(tenant_id=tenant.id, stock_item_id=si_closed.id, status="CLOSED"))
    db.add(
        StockMovement(
            tenant_id=tenant.id,
            stock_item_id=si_move.id,
            change_amount=-1,
            reason="USAGE",
            performed_by=user.id,
        )
    )
    await db.commit()

    svc = InventoryService()
    with pytest.raises(ValueError, match="session"):
        await svc.delete_warehouse(wh_active.id, tenant.id, db=db)
    with pytest.raises(ValueError, match="session"):
        await svc.delete_warehouse(wh_closed.id, tenant.id, db=db)
    with pytest.raises(ValueError, match="movement"):
        await svc.delete_warehouse(wh_move.id, tenant.id, db=db)


@pytest.mark.asyncio
async def test_add_stock_rejects_conflicting_price_or_expiry_without_expense(async_db_session):
    db = async_db_session
    tenant, user, wh_main, _ = await _async_seed(db)
    svc = InventoryService()

    mat = Material(
        tenant_id=tenant.id, name="Anesthetic", type="NON_DIVISIBLE", base_unit="amp", packaging_ratio=1.0
    )
    db.add(mat)
    await db.commit()

    batch_num = f"BATCH-{_uid()}"
    await svc.add_stock(
        material_id=mat.id,
        warehouse_id=wh_main.id,
        batch_data=schemas.inventory.BatchBase(
            batch_number=batch_num,
            expiry_date=date(2030, 6, 1),
            cost_per_unit=Decimal("10.00"),
        ),
        quantity=1,
        tenant_id=tenant.id,
        user_id=user.id,
        db=db,
    )

    exp_before = await db.scalar(
        select(func.count(models.Expense.id)).where(models.Expense.tenant_id == tenant.id)
    )

    with pytest.raises(ValueError, match="cost_per_unit"):
        await svc.add_stock(
            material_id=mat.id,
            warehouse_id=wh_main.id,
            batch_data=schemas.inventory.BatchBase(
                batch_number=batch_num,
                expiry_date=date(2030, 6, 1),
                cost_per_unit=Decimal("12.00"),
            ),
            quantity=1,
            tenant_id=tenant.id,
            user_id=user.id,
            db=db,
        )

    with pytest.raises(ValueError, match="expiry_date"):
        await svc.add_stock(
            material_id=mat.id,
            warehouse_id=wh_main.id,
            batch_data=schemas.inventory.BatchBase(
                batch_number=batch_num,
                expiry_date=date(2031, 6, 1),
                cost_per_unit=Decimal("10.00"),
            ),
            quantity=1,
            tenant_id=tenant.id,
            user_id=user.id,
            db=db,
        )

    exp_after = await db.scalar(
        select(func.count(models.Expense.id)).where(models.Expense.tenant_id == tenant.id)
    )
    assert exp_after == exp_before


@pytest.mark.asyncio
async def test_expiry_filtering_patient_isolation_and_non_divisible_in_tx_close(async_db_session):
    db = async_db_session
    tenant, user, wh_main, _ = await _async_seed(db)
    svc = InventoryService()

    mat = Material(
        tenant_id=tenant.id, name="Cap", type="NON_DIVISIBLE", base_unit="pcs", packaging_ratio=1.0
    )
    patient_a = models.Patient(tenant_id=tenant.id, name="Pat A", age=30, phone=f"010{_uid()}")
    patient_b = models.Patient(tenant_id=tenant.id, name="Pat B", age=31, phone=f"011{_uid()}")
    db.add_all([mat, patient_a, patient_b])
    await db.flush()

    expired_batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"EXP-{_uid()}",
        expiry_date=date(2020, 1, 1),
        cost_per_unit=Decimal("5.00"),
    )
    valid_batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"VAL-{_uid()}",
        expiry_date=date(2030, 1, 1),
        cost_per_unit=Decimal("6.00"),
    )
    db.add_all([expired_batch, valid_batch])
    await db.flush()

    si_expired = StockItem(tenant_id=tenant.id, warehouse_id=wh_main.id, batch_id=expired_batch.id, quantity=5)
    si_valid = StockItem(tenant_id=tenant.id, warehouse_id=wh_main.id, batch_id=valid_batch.id, quantity=1)
    db.add_all([si_expired, si_valid])
    await db.commit()

    # Expired stock must be excluded from validate_stock and open_session
    ok, avail, _ = await svc.validate_stock(mat.id, 2, tenant.id, db=db)
    assert not ok
    assert avail == pytest.approx(1.0)
    with pytest.raises(ValueError, match="expired"):
        await svc.open_session(si_expired.id, user.id, db=db)

    # Open valid item specifically for patient A
    sess = await svc.open_session(si_valid.id, user.id, patient_id=patient_a.id, db=db)
    sess_id = sess.id

    # Patient B and anonymous consumption cannot touch patient A's session
    with pytest.raises(ValueError, match="Insufficient stock"):
        await svc.consume_stock(mat.id, 1, tenant.id, user.id, patient_id=patient_b.id, db=db, commit=False)
    with pytest.raises(ValueError, match="Insufficient stock"):
        await svc.consume_stock(mat.id, 1, tenant.id, user.id, patient_id=None, db=db, commit=False)

    # Patient A consumes the last unit with commit=False -> session closes in-tx, no learning log
    moves = await svc.consume_stock(
        mat.id, 1, tenant.id, user.id, patient_id=patient_a.id, db=db, commit=False
    )
    assert len(moves) == 1
    assert sess.status == "CLOSED"
    assert sess.closed_at is not None
    # Verify rollback still works (meaning consume_stock did NOT commit early)
    await db.rollback()
    reloaded_sess = (
        await db.execute(select(MaterialSession).where(MaterialSession.id == sess_id))
    ).scalars().first()
    assert reloaded_sess.status == "ACTIVE"


@pytest.mark.asyncio
async def test_expiry_alerts_uses_tenant_local_date(async_db_session, monkeypatch):
    from backend.services import inventory_service as inv_svc_mod

    db = async_db_session
    tenant, _, wh_main, _ = await _async_seed(db, tz="Africa/Cairo")
    mat = Material(
        tenant_id=tenant.id, name="Bond", type="DIVISIBLE", base_unit="ml", packaging_ratio=5.0
    )
    db.add(mat)
    await db.flush()
    batch = Batch(
        tenant_id=tenant.id,
        material_id=mat.id,
        batch_number=f"TZ-{_uid()}",
        expiry_date=date(2026, 12, 26),
        cost_per_unit=Decimal("10.00"),
    )
    db.add(batch)
    await db.flush()
    db.add(StockItem(tenant_id=tenant.id, warehouse_id=wh_main.id, batch_id=batch.id, quantity=5.0))
    await db.commit()

    # Simulate 2026-12-25 23:00 UTC == 2026-12-26 01:00 Africa/Cairo -> 0 days left (not 1!)
    monkeypatch.setattr(
        inv_svc_mod,
        "tenant_local_date",
        lambda tz, **_kw: date(2026, 12, 26) if tz == "Africa/Cairo" else date(2026, 12, 25),
    )
    alerts = await InventoryService().get_expiry_alerts(tenant.id, days=30, db=db)
    assert alerts[0]["days_left"] == 0


def test_pr1_api_material_lock_disposal_weights_and_rbac(client, db_session):
    tenant, users, wh_main, wh_clinic = _sync_seed_tenant(db_session)
    admin_h = _auth_headers(users["admin"])
    doctor_h = _auth_headers(users["doctor"])
    nurse_h = _auth_headers(users["nurse"])

    # Create a REUSABLE material and receive 2 units
    mat_res = client.post(
        "/api/v1/inventory/materials",
        json={
            "name": "Endo File",
            "type": "REUSABLE",
            "base_unit": "pcs",
            "packaging_ratio": 1.0,
            "max_uses": 5,
        },
        headers=admin_h,
    )
    assert mat_res.status_code == 200, mat_res.text
    mat_id = mat_res.json()["data"]["id"]

    recv_res = client.post(
        "/api/v1/inventory/receive",
        json={
            "material_id": mat_id,
            "warehouse_id": wh_main.id,
            "quantity": 1,
            "batch": {"batch_number": f"RF-{_uid()}", "expiry_date": "2030-01-01", "cost_per_unit": "50.00"},
        },
        headers=admin_h,
    )
    assert recv_res.status_code == 200, recv_res.text
    stock_item_id = recv_res.json()["data"]["id"]

    # Locked material attributes return 409 (not 404); standard_price still updates
    lock_res = client.put(
        f"/api/v1/inventory/materials/{mat_id}",
        json={"packaging_ratio": 2.0},
        headers=admin_h,
    )
    assert lock_res.status_code == 409, lock_res.text
    ok_upd = client.put(
        f"/api/v1/inventory/materials/{mat_id}",
        json={"standard_price": 75.0},
        headers=admin_h,
    )
    assert ok_upd.status_code == 200, ok_upd.text
    assert ok_upd.json()["data"]["has_history"] is True

    # Weight <= 0 rejected with 422
    bad_w = client.post(
        "/api/v1/inventory/weights",
        json={"procedure_name": "Filling", "material_id": mat_id, "weight": 0},
        headers=admin_h,
    )
    assert bad_w.status_code == 422

    # RBAC: doctor & nurse denied on receive, transfer, delete warehouse
    for h in (doctor_h, nurse_h):
        assert client.post(
            "/api/v1/inventory/receive",
            json={
                "material_id": mat_id,
                "warehouse_id": wh_main.id,
                "quantity": 1,
                "batch": {"batch_number": f"NO-{_uid()}", "expiry_date": "2030-01-01", "cost_per_unit": "10.00"},
            },
            headers=h,
        ).status_code == 403
        assert client.post(
            "/api/v1/inventory/transfer",
            json={"stock_item_id": stock_item_id, "target_warehouse_id": wh_clinic.id, "quantity": 1},
            headers=h,
        ).status_code == 403
        assert client.delete(f"/api/v1/inventory/warehouses/{wh_clinic.id}", headers=h).status_code == 403

    # RBAC: doctor opens & closes session with disposal_reason (200) -> deducts 1 & logs DISPOSAL
    open_doc = client.post(
        "/api/v1/inventory/sessions",
        json={"stock_item_id": stock_item_id},
        headers=doctor_h,
    )
    assert open_doc.status_code == 200, open_doc.text
    sess_id = open_doc.json()["data"]["id"]

    close_nurse = client.post(
        f"/api/v1/inventory/sessions/{sess_id}/close",
        json={"disposal_reason": "Bent tip"},
        headers=nurse_h,
    )
    assert close_nurse.status_code == 200, close_nurse.text
    data = close_nurse.json()["data"]
    assert data["is_disposed"] is True
    assert data["disposal_reason"] == "Bent tip"
    from decimal import Decimal
    assert Decimal(str(data["remaining"])) == 0

    disposal_moves = (
        db_session.query(StockMovement)
        .filter(StockMovement.stock_item_id == stock_item_id, StockMovement.reason == "DISPOSAL")
        .all()
    )
    assert len(disposal_moves) == 1
    assert disposal_moves[0].change_amount == pytest.approx(-1.0)
