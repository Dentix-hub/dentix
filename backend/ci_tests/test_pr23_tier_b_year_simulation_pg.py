"""PR-23 PG 15 integration test: Tier A + Tier B 365-day 3-clinic simulation + 25 real Chromium browser checkpoints (T-072)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
import tempfile

import psycopg2
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.testing.simulation.tier_b_year_sim import (
    CLINIC_SPECS,
    run_tier_b_year_simulation,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_clinics(url: str) -> None:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            for tenant_id, name, tz_name, _ in CLINIC_SPECS:
                cur.execute(
                    """
                    INSERT INTO tenants (
                        id, name, subscription_status, plan, is_active,
                        created_at, total_revenue, backup_frequency, timezone,
                        payment_failed_count, is_deleted, google_connection_status,
                        google_connection_generation, restore_epoch
                    )
                    VALUES (%s, %s, 'active', 'professional', TRUE, NOW(), 0, 'off', %s, 0, FALSE, 'disconnected', 0, 0)
                    """,
                    (tenant_id, name, tz_name),
                )
                doctor_id = tenant_id * 10 + 1
                cur.execute(
                    """
                    INSERT INTO users (
                        id, tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (
                        %s, %s, %s, %s, 'hash', %s, 'doctor',
                        0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 25, 0, 0
                    )
                    """,
                    (doctor_id, tenant_id, f"doc_{tenant_id}", f"doc-{tenant_id}@example.invalid", f"Dr {name}"),
                )
                for idx in (1, 2, 3):
                    pid = tenant_id * 100 + idx
                    cur.execute(
                        """
                        INSERT INTO patients (
                            id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                            is_deleted, version, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, FALSE, 1, NOW())
                        """,
                        (pid, tenant_id, f"{name} P{idx}", f"+2010{pid}", idx, doctor_id),
                    )
                cur.execute(
                    """
                    INSERT INTO laboratories (id, tenant_id, name, is_active, created_at)
                    VALUES (%s, %s, %s, TRUE, NOW())
                    """,
                    (tenant_id * 10 + 5, tenant_id, f"{name} Lab"),
                )
        conn.commit()


def test_pr23_tier_b_365_days_3_clinics_and_25_browser_checkpoints_pg15() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        _seed_clinics(cluster.owner_url)

        async def _run() -> dict:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    return await run_tier_b_year_simulation(db, year=2026)
            finally:
                await engine.dispose()

        report = asyncio.run(_run())
        assert report["first_divergence"] is None
        assert report["execution_counts"]["clinics"] == 3
        assert report["execution_counts"]["clinic_days"] == 1095
        assert report["execution_counts"]["monthly_snapshots"] == 36
        assert report["execution_counts"]["period_locks"] == 36
        assert report["execution_counts"]["csv_reconciliations"] == 3
        assert report["execution_counts"]["browser_checkpoints"] == 25

        # Playwright clears its output directory on startup. Never remove another lane's traces.
        with tempfile.TemporaryDirectory() as work:
            cp_path = Path(work) / "checkpoints.json"
            cp_path.write_text(json.dumps(report["browser_checkpoints"]), encoding="utf-8")
            proc = subprocess.run(
                ["npx", "playwright", "test", "--config=playwright.pr23.config.ts",
                 "--output", str(Path(work) / "artifacts")],
                cwd=str(repo_root / "frontend"),
                env={
                    **dict(__import__("os").environ),
                    "PR23_CHECKPOINTS_FILE": str(cp_path),
                },
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert proc.returncode == 0, f"Playwright PR-23 failed:\n{proc.stdout}\n{proc.stderr}"
