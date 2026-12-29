"""Real isolated PG 15 tests for PR-15 base units, FEFO costing, waste, adjustments, and session balance semantics (T-045..T-047)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg2
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.services.inventory_service import InventoryService
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(conn, tenant_id: int = 150001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR15 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO users (
                id, tenant_id, username, full_name, email, hashed_password, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            )
            VALUES (150101, %s, 'pr15_admin', 'Dr Admin', 'admin150@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO warehouses (id, tenant_id, name, type)
            VALUES (150201, %s, 'Clinic', 'CLINIC')
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO materials (id, tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
            VALUES
                (150301, %s, 'Gloves Box 100', 'NON_DIVISIBLE', 'piece', 10, 500.00, 1, 100.0, FALSE),
                (150302, %s, 'FEFO Material', 'NON_DIVISIBLE', 'unit', 10, 5.00, 1, 1.0, FALSE),
                (150303, %s, 'Bond Bottle 10g', 'DIVISIBLE', 'g', 1, 100.00, 1, 10.0, FALSE),
                (150304, %s, 'Endo File Pack', 'REUSABLE', 'file', 1, 50.00, 5, 1.0, FALSE)
            """,
            (tenant_id, tenant_id, tenant_id, tenant_id),
        )
    conn.commit()


def test_pr15_t045_t046_t047_on_pg15(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed(conn)

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=6, max_overflow=4)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            now = datetime.utcnow()
            win_start = now - timedelta(hours=1)
            win_end = now + timedelta(hours=1)

            try:
                # ---------------------------------------------------------------
                # T-045: 10 boxes of 100 cost 5000 (5.00/base unit), consume 12
                # -> base movement 1000, closing 988, COGS 60.00, valuation 4940.00
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    svc = InventoryService(s, 150001)
                    await svc.add_stock(
                        material_id=150301,
                        warehouse_id=150201,
                        batch_data=schemas.BatchBase(
                            batch_number="GLV-001",
                            expiry_date=date(2028, 12, 1),
                            cost_per_unit=Decimal("5.000000"),
                        ),
                        quantity=10,
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    total_purchase_move = (
                        await s.execute(
                            select(func.sum(models.StockMovement.change_amount))
                            .join(models.StockItem, models.StockItem.id == models.StockMovement.stock_item_id)
                            .join(models.Batch, models.Batch.id == models.StockItem.batch_id)
                            .where(
                                models.Batch.material_id == 150301,
                                models.StockMovement.reason == "PURCHASE",
                            )
                        )
                    ).scalar_one()
                    assert Decimal(str(total_purchase_move)) == Decimal("1000.0000")

                    await svc.consume_stock(
                        material_id=150301,
                        quantity=12,
                        tenant_id=150001,
                        user_id=150101,
                        reference_id="T045-USE",
                        db=s,
                        commit=True,
                    )
                    val = await svc.get_stock_valuation(150001, material_id=150301, db=s)
                    assert val["total_base_quantity"] == Decimal("988.0000")
                    assert val["total_value"] == Decimal("4940.00")

                    cogs_t045 = await svc.get_cogs_summary(win_start, win_end, 150001, db=s)
                    assert cogs_t045 == Decimal("60.00")

                # ---------------------------------------------------------------
                # T-046: FEFO 100 @ 5 then 100 @ 8, use 120 -> cost 660, value 640
                # Edit/reverse -> exact source batches restored (100 @ 5, 100 @ 8)
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    svc = InventoryService(s, 150001)
                    b1_item = await svc.add_stock(
                        material_id=150302,
                        warehouse_id=150201,
                        batch_data=schemas.BatchBase(
                            batch_number="FEFO-1",
                            expiry_date=date(2027, 6, 1),
                            cost_per_unit=Decimal("5.000000"),
                        ),
                        quantity=100,
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    b2_item = await svc.add_stock(
                        material_id=150302,
                        warehouse_id=150201,
                        batch_data=schemas.BatchBase(
                            batch_number="FEFO-2",
                            expiry_date=date(2028, 6, 1),
                            cost_per_unit=Decimal("8.000000"),
                        ),
                        quantity=100,
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    await svc.consume_stock(
                        material_id=150302,
                        quantity=120,
                        tenant_id=150001,
                        user_id=150101,
                        reference_id="TREATMENT:501",
                        db=s,
                        commit=True,
                    )
                    val_before = await svc.get_stock_valuation(150001, material_id=150302, db=s)
                    assert val_before["total_base_quantity"] == Decimal("80.0000")
                    assert val_before["total_value"] == Decimal("640.00")

                    # Check FEFO cost (660.00 = 100*5 + 20*8)
                    cogs_both = await svc.get_cogs_summary(win_start, win_end, 150001, db=s)
                    assert cogs_both == Decimal("720.00")  # 60 (T-045) + 660 (T-046)

                    # Reverse TREATMENT:501 -> exact source batches restored!
                    await svc.reverse_stock_by_reference("TREATMENT:501", user_id=150101, db=s)
                    await s.commit()

                    b1_qty = (
                        await s.execute(
                            select(func.sum(models.StockItem.quantity)).where(
                                models.StockItem.batch_id == b1_item.batch_id
                            )
                        )
                    ).scalar_one()
                    b2_qty = (
                        await s.execute(
                            select(func.sum(models.StockItem.quantity)).where(
                                models.StockItem.batch_id == b2_item.batch_id
                            )
                        )
                    ).scalar_one()
                    assert Decimal(str(b1_qty)) == Decimal("100.0000")
                    assert Decimal(str(b2_qty)) == Decimal("100.0000")

                    val_after = await svc.get_stock_valuation(150001, material_id=150302, db=s)
                    assert val_after["total_value"] == Decimal("1300.00")

                    # Edit the same treatment to 110 units, then undo the edit.
                    await svc.consume_stock(
                        material_id=150302, quantity=110, tenant_id=150001,
                        user_id=150101, reference_id="TREATMENT:501", db=s, commit=True,
                    )
                    edited = await svc.get_stock_valuation(150001, material_id=150302, db=s)
                    assert edited["total_value"] == Decimal("720.00")
                    await svc.reverse_stock_by_reference("TREATMENT:501", user_id=150101, db=s)
                    await s.commit()
                    for batch in (b1_item.batch_id, b2_item.batch_id):
                        restored = await s.scalar(
                            select(func.sum(models.StockItem.quantity)).where(
                                models.StockItem.tenant_id == 150001, models.StockItem.batch_id == batch
                            )
                        )
                        assert Decimal(str(restored)) == Decimal("100.0000")

                    # Waste & count correction reject negative stock
                    await svc.record_waste(b1_item.id, Decimal("1"), "damaged", 150001, 150101, db=s)
                    await svc.record_count_correction(b1_item.id, Decimal("1"), "recount", 150001, 150101, db=s)
                    with pytest.raises(ValueError, match="negative"):
                        await svc.record_count_correction(b1_item.id, Decimal("-5"), "bad recount", 150001, 150101, db=s)

                # ---------------------------------------------------------------
                # T-047: DIVISIBLE deduct once on open + explain remainder;
                # REUSABLE no identical open debit + dispose once
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    svc = InventoryService(s, 150001)
                    div_item = await svc.add_stock(
                        material_id=150303,
                        warehouse_id=150201,
                        batch_data=schemas.BatchBase(
                            batch_number="BOND-1",
                            expiry_date=date(2028, 1, 1),
                            cost_per_unit=Decimal("10.000000"),
                        ),
                        quantity=1,
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    div_sess = await svc.open_session(div_item.id, 150101, db=s, commit=True)
                    assert div_sess.opened_quantity == Decimal("10.0000")
                    await s.refresh(div_item)
                    assert Decimal(str(div_item.quantity)) == Decimal("0.0000")

                    breakdown = await svc.close_divisible_session(
                        div_sess.id,
                        actual_used=Decimal("6.0000"),
                        waste_quantity=Decimal("1.5000"),
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    assert breakdown["unexplained_remainder"] == Decimal("2.5000")
                    await s.refresh(div_item)
                    assert Decimal(str(div_item.quantity)) == Decimal("0.0000")

                    # REUSABLE: open & consume twice -> NO divisible-style debit; dispose deducts 1 once
                    reuse_item = await svc.add_stock(
                        material_id=150304,
                        warehouse_id=150201,
                        batch_data=schemas.BatchBase(
                            batch_number="ENDO-1",
                            expiry_date=date(2028, 1, 1),
                            cost_per_unit=Decimal("50.000000"),
                        ),
                        quantity=1,
                        tenant_id=150001,
                        user_id=150101,
                        db=s,
                    )
                    reuse_sess = await svc.open_session(reuse_item.id, 150101, db=s, commit=True)
                    await s.refresh(reuse_item)
                    assert Decimal(str(reuse_item.quantity)) == Decimal("1.0000")

                    await svc.consume_stock(150304, 1, 150001, 150101, db=s, commit=True)
                    await svc.consume_stock(150304, 1, 150001, 150101, db=s, commit=True)
                    await s.refresh(reuse_sess)
                    await s.refresh(reuse_item)
                    assert reuse_sess.current_uses == 2
                    assert Decimal(str(reuse_item.quantity)) == Decimal("1.0000")

                    d1 = await svc.dispose_reusable_session(reuse_sess.id, "worn out", 150001, 150101, db=s)
                    d2 = await svc.dispose_reusable_session(reuse_sess.id, "worn out", 150001, 150101, db=s)
                    assert d1["already_disposed"] is False
                    assert d2["already_disposed"] is True
                    await s.refresh(reuse_item)
                    assert Decimal(str(reuse_item.quantity)) == Decimal("0.0000")
            finally:
                await engine.dispose()

        asyncio.run(_run())
