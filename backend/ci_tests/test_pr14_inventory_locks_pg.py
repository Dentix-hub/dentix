"""Real isolated PG 15 tests for PR-14 inventory constraints and locking (T-042..T-044)."""

from __future__ import annotations

import asyncio
from datetime import date

import psycopg2
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.services.inventory_service import InventoryService
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(conn, tenant_id: int = 140001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR14 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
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
            VALUES (140101, %s, 'pr14_admin', 'Dr Admin', 'admin140@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO warehouses (id, tenant_id, name, type)
            VALUES
                (140201, %s, 'Main Warehouse', 'MAIN'),
                (140202, %s, 'Clinic Room 1', 'CLINIC')
            """,
            (tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO materials (id, tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted)
            VALUES
                (140301, %s, 'Composite Carpule', 'NON_DIVISIBLE', 'unit', 1, 10.00, 1, 1.0, FALSE),
                (140302, %s, 'Opened NonDiv Tool', 'NON_DIVISIBLE', 'unit', 1, 15.00, 1, 1.0, FALSE),
                (140303, %s, 'Bond Transfer Test', 'NON_DIVISIBLE', 'unit', 1, 20.00, 1, 1.0, FALSE)
            """,
            (tenant_id, tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO batches (id, tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at)
            VALUES
                (140401, %s, 140301, 'B-1401', %s, 10.00, NOW()),
                (140402, %s, 140302, 'B-1402', %s, 15.00, NOW()),
                (140403, %s, 140303, 'B-1403', %s, 20.00, NOW())
            """,
            (tenant_id, date(2028, 6, 1), tenant_id, date(2028, 6, 1), tenant_id, date(2028, 6, 1)),
        )
        cur.execute(
            """
            INSERT INTO stock_items (id, tenant_id, warehouse_id, batch_id, quantity)
            VALUES
                (140501, %s, 140202, 140401, 10),
                (140502, %s, 140202, 140402, 2),
                (140503, %s, 140201, 140403, 5)
            """,
            (tenant_id, tenant_id, tenant_id),
        )
        # Active session on NON_DIVISIBLE material B (qty only 2).
        cur.execute(
            """
            INSERT INTO material_sessions (id, tenant_id, stock_item_id, opened_at, status, is_disposed, remaining_est, current_uses)
            VALUES (140601, %s, 140502, NOW(), 'ACTIVE', FALSE, 1.0, 0)
            """,
            (tenant_id,),
        )
    conn.commit()


def test_pr14_t042_t043_t044_on_pg15(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed(conn)

        # Negative control: DB check constraint rejects negative stock_items.quantity
        with psycopg2.connect(cluster.owner_url) as conn:
            with pytest.raises(psycopg2.errors.CheckViolation):
                with conn.cursor() as cur:
                    cur.execute("UPDATE stock_items SET quantity = -1 WHERE id = 140501")
            conn.rollback()

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=10, max_overflow=10)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            try:
                # ---------------------------------------------------------------
                # T-042: Two concurrent claims of 8 from 10 -> 1 success, 2 left, 1 debit
                # ---------------------------------------------------------------
                async def _claim_8():
                    async with session_factory() as s:
                        try:
                            await InventoryService(s, 140001).consume_stock(
                                material_id=140301,
                                quantity=8,
                                tenant_id=140001,
                                user_id=140101,
                                reference_id="CLAIM8",
                                db=s,
                                commit=True,
                            )
                            return "ok"
                        except ValueError:
                            await s.rollback()
                            return "insufficient"

                c1, c2 = await asyncio.gather(_claim_8(), _claim_8())
                assert sorted([c1, c2]) == ["insufficient", "ok"]

                async with session_factory() as s:
                    si1 = (await s.execute(select(models.StockItem).where(models.StockItem.id == 140501))).scalar_one()
                    assert float(si1.quantity) == 2.0
                    debits = (
                        await s.execute(
                            select(func.count(models.StockMovement.id)).where(
                                models.StockMovement.stock_item_id == 140501,
                                models.StockMovement.reason == "USAGE",
                            )
                        )
                    ).scalar_one()
                    assert debits == 1

                # ---------------------------------------------------------------
                # T-043: NON_DIVISIBLE active session insufficient on second material
                # -> ENTIRE batch rolls back including first material
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    with pytest.raises(ValueError, match="Insufficient stock"):
                        await InventoryService(s, 140001).consume_materials_batch(
                            [(140301, 1), (140302, 5)],
                            tenant_id=140001,
                            user_id=140101,
                            reference_id="ATOMIC_FAIL",
                            db=s,
                            commit=True,
                        )

                async with session_factory() as s:
                    si1 = (await s.execute(select(models.StockItem).where(models.StockItem.id == 140501))).scalar_one()
                    si2 = (await s.execute(select(models.StockItem).where(models.StockItem.id == 140502))).scalar_one()
                    assert float(si1.quantity) == 2.0
                    assert float(si2.quantity) == 2.0
                    atomic_moves = (
                        await s.execute(
                            select(func.count(models.StockMovement.id)).where(
                                models.StockMovement.reference_id == "ATOMIC_FAIL"
                            )
                        )
                    ).scalar_one()
                    assert atomic_moves == 0

                # ---------------------------------------------------------------
                # T-044: Concurrent transfer to new destination + session open
                # -> totals conserved, at most 1 active session
                # ---------------------------------------------------------------
                async def _transfer(qty):
                    async with session_factory() as s:
                        try:
                            await InventoryService(s, 140001).transfer_stock(
                                stock_item_id=140503,
                                target_warehouse_id=140202,
                                quantity=qty,
                                tenant_id=140001,
                                user_id=140101,
                                db=s,
                            )
                            return "transferred"
                        except ValueError:
                            await s.rollback()
                            return "transfer_rejected"

                async def _open():
                    async with session_factory() as s:
                        try:
                            await InventoryService(s, 140001).open_session(
                                stock_item_id=140503,
                                user_id=140101,
                                db=s,
                                commit=True,
                            )
                            return "opened"
                        except (ValueError, IntegrityError):
                            await s.rollback()
                            return "open_rejected"

                await asyncio.gather(_transfer(2), _transfer(2), _open())

                async with session_factory() as s:
                    total_qty = (
                        await s.execute(
                            select(func.coalesce(func.sum(models.StockItem.quantity), 0)).where(
                                models.StockItem.batch_id == 140403,
                                models.StockItem.tenant_id == 140001,
                            )
                        )
                    ).scalar_one()
                    assert float(total_qty) == 5.0

                    active_cnt = (
                        await s.execute(
                            select(func.count(models.MaterialSession.id)).where(
                                models.MaterialSession.stock_item_id == 140503,
                                models.MaterialSession.status == "ACTIVE",
                            )
                        )
                    ).scalar_one()
                    assert active_cnt <= 1

                    dest_rows = (
                        await s.execute(
                            select(func.count(models.StockItem.id)).where(
                                models.StockItem.warehouse_id == 140202,
                                models.StockItem.batch_id == 140403,
                            )
                        )
                    ).scalar_one()
                    assert dest_rows <= 1
            finally:
                await engine.dispose()

        asyncio.run(_run())
