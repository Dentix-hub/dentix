"""Real isolated PG 15 tests for PR-03 containment and schema readiness (T-007, T-008)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.core.financial_containment import (
    LinkedPatientDeletionBlockedError,
    PaymentDeletionBlockedError,
)
from backend.crud import billing as billing_crud
from backend.crud import patient as patient_crud
from backend.routers import health
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def test_t007_and_t008_on_real_isolated_pg15(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()

        # Seed tenant, patient, payment, installment plan/item/allocation.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO tenants (
                        id, name, subscription_status, plan, is_active,
                        created_at, total_revenue, backup_frequency, timezone,
                        payment_failed_count, is_deleted
                    )
                    VALUES (93001, 'PR03 Synth Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES (93010, 93001, 'PR03 Linked Patient', 93010, FALSE, NOW())
                    """
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, amount, date, payment_method, receipt_number)
                    VALUES (93020, 93001, 93010, %s, %s, 'cash', 1)
                    """,
                    (Decimal("500.00"), datetime.now(timezone.utc).replace(tzinfo=None)),
                )
                cur.execute(
                    """
                    INSERT INTO installment_plans (id, tenant_id, patient_id, title, total_amount, down_payment, status)
                    VALUES (93030, 93001, 93010, 'Plan A', %s, %s, 'active')
                    """,
                    (Decimal("1000.00"), Decimal("0.00")),
                )
                cur.execute(
                    """
                    INSERT INTO installment_items (id, tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment)
                    VALUES (93031, 93001, 93030, 1, %s, %s, FALSE)
                    """,
                    (date(2026, 12, 31), Decimal("1000.00")),
                )
                cur.execute(
                    """
                    INSERT INTO installment_payment_allocations (id, tenant_id, payment_id, installment_item_id, amount)
                    VALUES (93032, 93001, 93020, 93031, %s)
                    """,
                    (Decimal("500.00"),),
                )
            conn.commit()

        async def _verify():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    with pytest.raises(PaymentDeletionBlockedError):
                        await billing_crud.delete_payment(db, 93020, 93001)
                    with pytest.raises(LinkedPatientDeletionBlockedError):
                        await patient_crud.delete_patient_permanently(db, 93010, 93001)
                    # Schema revision check passes at migrated head.
                    rev_ok = await health.check_schema_revision(db)
                    assert rev_ok.status == "up"
                    ready = await health.readiness_probe(db)
                    assert ready["status"] == "ready"
                    assert ready["optional_dependencies"]["ai"]["status"] == "degraded"
                    with pytest.raises(HTTPException) as unavailable:
                        await health.ai_readiness_probe()
                    assert unavailable.value.status_code == 503
                    assert unavailable.value.detail["isolated_to"] == "ai"
                    assert rev_ok.details["current_revision"] == "20261230a001"
            finally:
                await engine.dispose()

        asyncio.run(_verify())

        # Committed-state check from an independent second connection: zero rows altered.
        with psycopg2.connect(cluster.owner_url) as check_conn:
            with check_conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM patients WHERE id = 93010")
                assert cur.fetchone()[0] == 1
                cur.execute("SELECT COUNT(*) FROM payments WHERE id = 93020")
                assert cur.fetchone()[0] == 1
                cur.execute("SELECT COUNT(*) FROM installment_payment_allocations WHERE id = 93032")
                assert cur.fetchone()[0] == 1

                cur.execute(
                    """
                    SELECT p.patient_id, p.receipt_number, p.amount, p.is_voided,
                           a.installment_item_id, a.amount, a.is_voided
                    FROM payments p JOIN installment_payment_allocations a
                      ON a.tenant_id = p.tenant_id AND a.payment_id = p.id
                    WHERE p.tenant_id = 93001 AND p.id = 93020 AND a.id = 93032
                    """
                )
                assert cur.fetchall() == [(93010, 1, Decimal("500"), False, 93031, Decimal("500"), False)]

        # Negative control for T-008: corrupt alembic_version -> check_schema_revision reports down.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE alembic_version SET version_num = 'unknown_rev_999'")
            conn.commit()

        async def _verify_mismatch():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    rev_bad = await health.check_schema_revision(db)
                    assert rev_bad.status == "down"
                    with pytest.raises(HTTPException) as blocked:
                        await health.readiness_probe(db)
                    assert blocked.value.status_code == 503
                    assert blocked.value.detail["checks"]["schema_revision"]["status"] == "down"
                    assert rev_bad.details["current_revision"] == "unknown_rev_999"
            finally:
                await engine.dispose()

        asyncio.run(_verify_mismatch())

        # Negative control: previous head 20261228a001 must also fail closed.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE alembic_version SET version_num = '20261228a001'")
            conn.commit()

        async def _verify_prev_head():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    rev_prev = await health.check_schema_revision(db)
                    assert rev_prev.status == "down"
                    with pytest.raises(HTTPException) as blocked_prev:
                        await health.readiness_probe(db)
                    assert blocked_prev.value.status_code == 503
                    assert blocked_prev.value.detail["checks"]["schema_revision"]["status"] == "down"
                    assert rev_prev.details["current_revision"] == "20261228a001"
            finally:
                await engine.dispose()

        asyncio.run(_verify_prev_head())
