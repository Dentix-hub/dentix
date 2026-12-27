"""Real isolated PG 15 tests for PR-05 tenant number counters and fencing (T-014..T-016)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import psycopg2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    LegacyAllocatorFencedError,
    advance_counter_floor,
    assert_legacy_writer_fenced,
    reserve_next_number,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = PROJECT_ROOT / "backend" / "alembic" / "versions" / "20261226a001_tenant_number_counters.py"


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_tenant(conn, tenant_id: int, name: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted
            )
            VALUES (%s, %s, 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, name),
        )
    conn.commit()


def test_pr05_t014_t015_t016_counters_survive_restore_downgrade_and_concurrency():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant(conn, 95001, "PR05 T014 Clinic")
            _seed_tenant(conn, 95002, "PR05 T015 Clinic")
            _seed_tenant(conn, 95003, "PR05 T016 Clinic")
            with conn.cursor() as cur:
                # T-014: highest 500 removed in legacy fixture, counter holds floor 500.
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (95001, 'patient_file', 500, NOW()), (95001, 'payment_receipt', 500, NOW())
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES (95101, 95001, 'Archived 350', 350, FALSE, NOW())
                    """
                )
                # T-015: legacy NULL unassigned patient must stay NULL.
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES (95201, 95002, 'Legacy Unassigned', NULL, FALSE, NOW())
                    """
                )
            conn.commit()

        # Verify Alembic downgrade() retains tenant_number_counters table & rows (M-01).
        spec = importlib.util.spec_from_file_location("m_20261226a001", MIGRATION_PATH)
        assert spec and spec.loader
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)
        assert mig.downgrade() is None

        async def _verify_all():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    # T-014: archived floor 350 must NOT regress counter floor 500 -> next >= 501.
                    f_floor = await advance_counter_floor(db, 95001, KIND_PATIENT_FILE, archived_floor=350)
                    r_floor = await advance_counter_floor(db, 95001, KIND_PAYMENT_RECEIPT, archived_floor=350)
                    assert f_floor == 500
                    assert r_floor == 500
                    next_file = await reserve_next_number(db, 95001, KIND_PATIENT_FILE)
                    next_rcpt = await reserve_next_number(db, 95001, KIND_PAYMENT_RECEIPT)
                    assert next_file >= 501
                    assert next_rcpt >= 501
                    await db.commit()

                    # T-015: explicit_floor=700 > archived_floor=650 -> floor 700, next 701.
                    t15_floor = await advance_counter_floor(
                        db, 95002, KIND_PATIENT_FILE, archived_floor=650, explicit_floor=700
                    )
                    assert t15_floor == 700
                    assert await reserve_next_number(db, 95002, KIND_PATIENT_FILE) == 701
                    await db.commit()

                # T-016: 10 concurrent reservations -> strictly unique increasing 1..10.
                async def _reserve_one():
                    async with maker() as cdb:
                        num = await reserve_next_number(cdb, 95003, KIND_PAYMENT_RECEIPT)
                        await cdb.commit()
                        return num

                results = await asyncio.gather(*[_reserve_one() for _ in range(10)])
                assert sorted(results) == list(range(1, 11))
            finally:
                await engine.dispose()

        asyncio.run(_verify_all())

        # T-016: legacy writer fenced deterministically.
        with pytest.raises(LegacyAllocatorFencedError):
            assert_legacy_writer_fenced("legacy_max_plus_1")

        # Independent second connection check: legacy NULL remains NULL, counters persisted.
        with psycopg2.connect(cluster.owner_url) as check_conn:
            with check_conn.cursor() as cur:
                cur.execute("SELECT clinic_file_number FROM patients WHERE id = 95201")
                assert cur.fetchone()[0] is None
                cur.execute(
                    "SELECT kind, last_issued FROM tenant_number_counters WHERE tenant_id = 95001 ORDER BY kind"
                )
                assert cur.fetchall() == [("patient_file", 501), ("payment_receipt", 501)]
                cur.execute(
                    "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = 95003 AND kind = 'payment_receipt'"
                )
                assert cur.fetchone()[0] == 10
