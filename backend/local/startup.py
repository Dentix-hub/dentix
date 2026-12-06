"""Pre-uvicorn startup runner for DENTIX Local Edition.

Runs on every service start regardless of ENVIRONMENT:
1. Load DENTIX_ENV_FILE (if set) before database/model imports.
2. Wait up to LOCAL_PG_WAIT_SECONDS (default 60s) for PostgreSQL recovery.
3. Fail loudly if pg_stat_database.checksum_failures > 0.
4. Apply pending staged restore (if any — wired in L4).
5. Run preflight_migrations.main() using SYSTEM_DATABASE_URL as MIGRATION_DATABASE_URL.
6. Run idempotent catalog seeds under a PostgreSQL advisory lock, verifying
   expected counts and confirming zero super_admin users were created.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from typing import Callable

from sqlalchemy import create_engine, func, select, text

from backend.core.env_loader import load_dentix_env

logger = logging.getLogger("dentix.local.startup")

LOCAL_SEED_ADVISORY_LOCK_KEY = 0x44454E54495801


def _sync_url(url: str) -> str:
    clean = url.strip().strip("'").strip('"')
    if clean.startswith("postgres://"):
        clean = clean.replace("postgres://", "postgresql://", 1)
    if clean.startswith("postgresql+asyncpg://"):
        clean = clean.replace("postgresql+asyncpg://", "postgresql://", 1)
    if clean.startswith("sqlite+aiosqlite://"):
        clean = clean.replace("sqlite+aiosqlite://", "sqlite://", 1)
    return clean


def _build_sync_connect_args(url: str) -> dict:
    if not url.startswith("postgresql://"):
        return {}
    ssl_mode = os.getenv("DB_SSL_MODE", "").strip()
    if ssl_mode and "sslmode=" not in url:
        return {"sslmode": ssl_mode}
    return {}


def wait_for_postgres(
    db_url: str,
    *,
    timeout_seconds: int | None = None,
    poll_interval: float = 1.0,
) -> None:
    """Wait until PostgreSQL accepts connections and answers SELECT 1."""
    wait_budget = (
        timeout_seconds
        if timeout_seconds is not None
        else int(os.getenv("LOCAL_PG_WAIT_SECONDS", "60"))
    )
    sync_url = _sync_url(db_url)
    if not sync_url.startswith("postgresql://"):
        return

    connect_args = _build_sync_connect_args(sync_url)
    deadline = time.monotonic() + max(wait_budget, 1)
    attempt = 0
    last_exc: Exception | None = None
    while True:
        attempt += 1
        engine = create_engine(sync_url, connect_args=connect_args, pool_pre_ping=True)
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logger.info("[LOCAL_STARTUP] PostgreSQL ready (attempt %d)", attempt)
            return
        except Exception as exc:
            last_exc = exc
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"PostgreSQL did not become ready within {wait_budget}s: {exc}"
                ) from last_exc
            logger.warning(
                "[LOCAL_STARTUP] Waiting for PostgreSQL (attempt %d): %s", attempt, exc
            )
            time.sleep(poll_interval)
        finally:
            engine.dispose()


def check_postgres_checksum_failures(db_url: str) -> int:
    """Abort loudly if PostgreSQL reports any checksum_failures on the database."""
    sync_url = _sync_url(db_url)
    if not sync_url.startswith("postgresql://"):
        return 0
    connect_args = _build_sync_connect_args(sync_url)
    engine = create_engine(sync_url, connect_args=connect_args)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT COALESCE(checksum_failures, 0) "
                    "FROM pg_stat_database WHERE datname = current_database()"
                )
            ).scalar()
            failures = int(row or 0)
            if failures > 0:
                raise RuntimeError(
                    f"PostgreSQL reported {failures} data checksum failure(s) in current database! "
                    "Aborting startup to protect clinic data integrity."
                )
            return failures
    finally:
        engine.dispose()


def _run_pending_restore_hook() -> None:
    """Apply any staged offline `.dbak` restore before migrations or pools start."""
    from backend.local.backup import apply_pending_restore_if_present

    apply_pending_restore_if_present()


def run_preflight_with_system_url() -> None:
    """Invoke backend.scripts.preflight_migrations.main() using SYSTEM_DATABASE_URL."""
    system_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if system_url:
        os.environ["MIGRATION_DATABASE_URL"] = system_url

    from backend.scripts import preflight_migrations

    try:
        preflight_migrations.main()
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise RuntimeError(
                f"preflight_migrations aborted with exit code {exc.code}"
            ) from exc


async def run_idempotent_catalog_seeds(
    *,
    seed_procedures_fn: Callable | None = None,
    seed_material_categories_fn: Callable | None = None,
    seed_procedure_material_defaults_fn: Callable | None = None,
    seed_subscription_plans_fn: Callable | None = None,
) -> dict[str, int]:
    """Run all catalog seeds under a PG advisory lock and fail loudly if empty."""
    from backend import database, models
    from backend.data.default_procedures import DEFAULT_PROCEDURE_CATALOG
    from backend.scripts.seed_material_categories import (
        MATERIAL_CATEGORIES,
        seed_material_categories,
    )
    from backend.scripts.seed_procedure_material_defaults import (
        seed_procedure_material_defaults,
    )
    from backend.scripts.seed_procedures import seed_procedures
    from backend.core.seeding import seed_subscription_plans
    from backend.services.subscription_service import SubscriptionService

    proc_seeder = seed_procedures_fn or seed_procedures
    cat_seeder = seed_material_categories_fn or seed_material_categories
    pm_seeder = seed_procedure_material_defaults_fn or seed_procedure_material_defaults
    plan_seeder = seed_subscription_plans_fn or seed_subscription_plans

    async with database.system_session_scope() as lock_db:
        is_pg = lock_db.get_bind().dialect.name == "postgresql"
        if is_pg:
            await lock_db.execute(
                text("SELECT pg_advisory_lock(:key)"),
                {"key": LOCAL_SEED_ADVISORY_LOCK_KEY},
            )
        try:
            await proc_seeder()
            await cat_seeder()
            await pm_seeder()
            await plan_seeder()
        finally:
            if is_pg:
                await lock_db.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": LOCAL_SEED_ADVISORY_LOCK_KEY},
                )

    async with database.system_session_scope() as verify_db:
        proc_count = int(
            (
                await verify_db.execute(
                    select(func.count(models.Procedure.id)).where(
                        models.Procedure.tenant_id.is_(None)
                    )
                )
            ).scalar()
            or 0
        )
        cat_count = int(
            (
                await verify_db.execute(select(func.count(models.MaterialCategory.id)))
            ).scalar()
            or 0
        )
        pm_count = int(
            (
                await verify_db.execute(
                    select(func.count(models.ProcedureMaterialWeight.id)).where(
                        models.ProcedureMaterialWeight.tenant_id.is_(None)
                    )
                )
            ).scalar()
            or 0
        )
        plan_count = int(
            (
                await verify_db.execute(select(func.count(models.SubscriptionPlan.id)))
            ).scalar()
            or 0
        )
        super_admin_count = int(
            (
                await verify_db.execute(
                    select(func.count(models.User.id)).where(
                        models.User.role == "super_admin"
                    )
                )
            ).scalar()
            or 0
        )

    expected_procs = len(DEFAULT_PROCEDURE_CATALOG)
    expected_cats = len(MATERIAL_CATEGORIES)
    expected_plans = len(SubscriptionService.get_launch_catalog_template())

    if proc_count < expected_procs:
        raise RuntimeError(
            f"Global procedure seed verification failed: found {proc_count}, expected >= {expected_procs}"
        )
    if cat_count < expected_cats:
        raise RuntimeError(
            f"Material category seed verification failed: found {cat_count}, expected >= {expected_cats}"
        )
    if pm_count <= 0:
        raise RuntimeError(
            "Procedure-material defaults seed verification failed: found 0 rows"
        )
    if plan_count < expected_plans:
        raise RuntimeError(
            f"Launch subscription plans seed verification failed: found {plan_count}, expected >= {expected_plans}"
        )
    if super_admin_count > 0:
        raise RuntimeError(
            f"Security invariant violated in local edition: found {super_admin_count} super_admin user(s)"
        )

    counts = {
        "global_procedures": proc_count,
        "material_categories": cat_count,
        "procedure_material_defaults": pm_count,
        "subscription_plans": plan_count,
        "super_admins": super_admin_count,
    }
    logger.info("[LOCAL_STARTUP] Seed verification passed: %s", counts)
    return counts


def run_startup() -> dict[str, int]:
    """Execute full Local Edition startup sequence before starting uvicorn."""
    load_dentix_env()
    db_url = os.getenv("SYSTEM_DATABASE_URL", "").strip() or os.getenv("DATABASE_URL", "").strip()
    if not db_url:
        raise RuntimeError("SYSTEM_DATABASE_URL or DATABASE_URL must be configured")

    wait_for_postgres(db_url)
    check_postgres_checksum_failures(db_url)
    _run_pending_restore_hook()
    run_preflight_with_system_url()
    return asyncio.run(run_idempotent_catalog_seeds())


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        run_startup()
        return 0
    except Exception as exc:
        logger.critical("[LOCAL_STARTUP] Fatal startup error: %s", exc, exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
