"""PG15 integration regressions for R-014 accrual reporting.

Guarantees:
- ZERO app.dependency_overrides: all HTTP calls traverse real FastAPI routing,
  RLS context binding, CSRF checks, and real POST /api/v1/auth/token login.
- Fail-closed PostgreSQL 15 + restricted NOBYPASSRLS app role verification.
- Covers real InventoryService.add_stock + consume_stock production linkage,
  exact Decimal R-014 baseline (7940.00), unknown historical costs (never guessed),
  unlinked/legacy gaps, period boundaries, strict cross-tenant RLS isolation,
  and RBAC (401/403).
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-r014-pg-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R014!Synth_User#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


@pytest.fixture(scope="module")
def pg15_env():
    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL 15 URL.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be a PostgreSQL 15 URL.")
    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)
    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
            role, bypass, is_super = cur.fetchone()
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"Requires PostgreSQL 15; got {ver_num}.")
    if bypass or is_super:
        raise RuntimeError(f"App role {role} must be NOBYPASSRLS non-superuser.")
    return {"app_url": sync_app, "system_url": sync_sys}


def _system_exec(system_url: str, sql: str, params: tuple = (), *, fetch: bool = False) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _restricted_read(app_url: str, tenant_id: int, sql: str, params: tuple = ()) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _seed_clinic(system_url: str, *, tag: str, with_reception: bool = False) -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                ) VALUES (%s, 'active', 'business', TRUE, '2026-01-01 00:00:00', 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"R014 Clinic {suffix}",),
            )
            tid = int(cur.fetchone()[0])

            admin_user = f"adm_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R014 Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tid, admin_user, f"{admin_user}@test.invalid", pw_hash),
            )
            admin_id = int(cur.fetchone()[0])

            doc_user = f"doc_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R014 Doctor', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tid, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doc_id = int(cur.fetchone()[0])

            rec_user = None
            if with_reception:
                rec_user = f"rec_{suffix}"
                cur.execute(
                    """
                    INSERT INTO users (
                        tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'R014 Reception', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
                    """,
                    (tid, rec_user, f"{rec_user}@test.invalid", pw_hash),
                )
        conn.commit()
    return {
        "tenant_id": tid,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doc_id,
        "reception_username": rec_user,
    }


async def _login_client(username: str) -> httpx.AsyncClient:
    from backend.main import app

    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    res = await client.post("/api/v1/auth/token", data={"username": username, "password": SYNTH_PASSWORD})
    assert res.status_code == 200, res.text
    csrf = client.cookies.get("csrf_token") or ""
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
    return client


async def _dispose_engines() -> None:
    from backend.database import async_engine, system_async_engine

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapper():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapper())


def test_r014_pg_production_inventory_service_linkage_and_no_double_count(pg15_env):
    """Real InventoryService.add_stock + consume_stock links expenses by batch and prevents double counting."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014_live")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Live P1', '01000014001', 1, FALSE, 1, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )
    _system_exec(
        pg15_env["system_url"],
        "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'Bridge', 10000.00, 0.00, NOW(), FALSE)",
        (tid, pat_id, doc_id),
    )
    lab_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab Live', TRUE, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    order_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', NOW()) RETURNING id", (tid, pat_id, lab_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date) VALUES (%s, %s, %s, 800.00, NOW())", (tid, lab_id, order_id))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'Clinic Rent', 500.00, 'Rent', %s)", (tid, today_iso))

    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Gloves Box', 'NON_DIVISIBLE', 'pair', 5, 0, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])

    async def _run():
        from backend import schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.inventory_service import InventoryService

        inv_svc = InventoryService()
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            # 1 box * 100 pairs * 5.00/pair = 500.00 purchase expense automatically written by add_stock
            await inv_svc.add_stock(
                material_id=mat_id,
                warehouse_id=wh_id,
                batch_data=schemas.BatchBase(
                    batch_number="LIVE-B1",
                    expiry_date=date(2028, 12, 31),
                    cost_per_unit=Decimal("5.00"),
                ),
                quantity=1,
                tenant_id=tid,
                user_id=admin_id,
                db=db,
            )
            # Consume 12 pairs @ 5.00 snapshot = 60.00 COGS
            await inv_svc.consume_stock(
                material_id=mat_id,
                quantity=12,
                tenant_id=tid,
                user_id=admin_id,
                warehouse_id=wh_id,
                db=db,
            )

        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            acc = data["accrual_view"]
            cash = data["cash_view"]

            # 10000 - 2000 lab - 60 COGS - 500 rent = 7440.00 (500 stock purchase excluded)
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("500.00")
            assert acc["purchase_linkage"]["batch_linked_count"] == 1
            assert Decimal(str(acc["operating_expenses"])) == Decimal("500.00")
            assert Decimal(str(acc["material_cogs"])) == Decimal("60.00")
            assert Decimal(str(acc["incurred_lab_costs"])) == Decimal("2000.00")
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("7440.00")
            assert acc["result_status"] == "verified"
            assert acc["is_verified"] is True

            # Cash view preserves both Rent (500) + Stock Purchase (500) = 1000 and lab cash 800
            assert Decimal(str(cash["expenses"])) == Decimal("1000.00")
            assert Decimal(str(cash["lab_payments"])) == Decimal("800.00")
            assert Decimal(str(cash["net_cash_movement"])) == Decimal("-1800.00")
        finally:
            await client.aclose()

    _run_async(_run())

    # Restricted NOBYPASSRLS verification: both expense rows and USAGE movement persist intact
    exp_count = _restricted_read(pg15_env["app_url"], tid, "SELECT COUNT(*) FROM expenses WHERE tenant_id = %s", (tid,))
    assert exp_count == [(2,)]


def test_r014_pg_unknown_costs_and_gaps_never_guessed(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014_unk")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Unk P1', '01000014002', 1, FALSE, 1, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'Filling', 3000.00, 0.00, NOW(), FALSE)", (tid, pat_id, doc_id))
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'LegacyResin', 'DIVISIBLE', 'g', 10, 500, 1, 10, FALSE) RETURNING id", (tid,), fetch=True)[0][0])
    batch_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'BL1', '2028-01-01', 50.00, NOW()) RETURNING id", (tid, mat_id), fetch=True)[0][0])
    si_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 45.0000) RETURNING id", (tid, wh_id, batch_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, -5.0000, NULL, TRUE, 'USAGE', NOW())", (tid, si_id))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'شراء: NonExistent', 200.00, 'مخزن', %s)", (tid, today_iso))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'Legacy Lab', 150.00, 'Laboratory', %s)", (tid, today_iso))

    async def _run():
        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            acc = res.json()["data"]["accrual_view"]
            assert Decimal(str(acc["material_cogs"])) == Decimal("0.00")
            assert acc["unknown_cost_count"] == 1
            assert acc["material_cost_completeness"] == "incomplete"
            assert acc["result_status"] == "incomplete"
            assert acc["is_verified"] is False
            assert acc["is_estimated_or_incomplete"] is True
            # 3000 - (200 unlinked + 150 legacy lab) = 2650.00
            assert Decimal(str(acc["operating_expenses"])) == Decimal("350.00")
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("2650.00")
            gap_codes = {g["code"] for g in acc["reconciliation_gaps"]}
            assert gap_codes >= {
                "unknown_historical_material_costs",
                "unlinked_inventory_purchase_expense",
                "legacy_laboratory_category_expense",
            }
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014_pg_period_rls_tenant_isolation_and_rbac(pg15_env):
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="r014_ta", with_reception=True)
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="r014_tb")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]

    # Seed Tenant B activity inside 2026-07 with same material name "Shared"
    pat_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Pat B', '01000014010', 1, FALSE, 1, NOW()) RETURNING id", (tid_b,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'T_B', 9000.00, 0.00, '2026-07-10 10:00:00', FALSE)", (tid_b, pat_b, clinic_b["doctor_id"]))
    wh_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main B', 'MAIN') RETURNING id", (tid_b,), fetch=True)[0][0])
    mat_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Shared', 'DIVISIBLE', 'g', 1, 0, 1, 1, FALSE) RETURNING id", (tid_b,), fetch=True)[0][0])
    batch_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'B_OTHER', '2028-01-01', 100.00, NOW()) RETURNING id", (tid_b, mat_b), fetch=True)[0][0])
    si_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 5.0000) RETURNING id", (tid_b, wh_b, batch_b), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, -3.0000, 100.00, FALSE, 'USAGE', '2026-07-10 10:00:00')", (tid_b, si_b))

    # Seed Tenant A activity ONLY outside 2026-07 (June 30 & Aug 1) + unlinked expense using Tenant B material name
    pat_a = int(_system_exec(pg15_env["system_url"], "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Pat A', '01000014011', 1, FALSE, 1, NOW()) RETURNING id", (tid_a,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'T_Jun', 1000.00, 0.00, '2026-06-30 23:59:59', FALSE)", (tid_a, pat_a, clinic_a["doctor_id"]))
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'T_Aug', 2000.00, 0.00, '2026-08-01 00:00:00', FALSE)", (tid_a, pat_a, clinic_a["doctor_id"]))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'شراء: Shared', 400.00, 'مخزن', '2026-07-15')", (tid_a,))

    async def _run():
        from backend.main import app

        # Unauthenticated -> 401
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anon:
            r_unauth = await anon.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})
            assert r_unauth.status_code == 401

        # Receptionist without REPORT_READ -> 403
        rec_client = await _login_client(clinic_a["reception_username"])
        try:
            r_forbid = await rec_client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})
            assert r_forbid.status_code == 403
        finally:
            await rec_client.aclose()

        # Tenant A admin sees ZERO Tenant B production/COGS and ZERO June/Aug Tenant A production
        adm_client = await _login_client(clinic_a["admin_username"])
        try:
            r_ok = await adm_client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})
            assert r_ok.status_code == 200, r_ok.text
            acc = r_ok.json()["data"]["accrual_view"]
            assert Decimal(str(acc["net_production"])) == Decimal("0.00")
            assert Decimal(str(acc["material_cogs"])) == Decimal("0.00")
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
            assert Decimal(str(acc["operating_expenses"])) == Decimal("400.00")
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("-400.00")
            assert acc["result_status"] == "incomplete"
            assert acc["purchase_linkage"]["unlinked_stock_expense_count"] == 1
        finally:
            await adm_client.aclose()

    _run_async(_run())

    # Restricted NOBYPASSRLS read under Tenant A cannot see Tenant B's movements
    leaked = _restricted_read(pg15_env["app_url"], tid_a, "SELECT COUNT(*) FROM stock_movements WHERE stock_item_id = %s", (si_b,))
    assert leaked == [(0,)]


# ---------------------------------------------------------------------------
# R-014b: Authoritative PURCHASE movement matching, no reuse, Cairo local day
# ---------------------------------------------------------------------------
def _seed_clinic_with_tz(system_url: str, *, tag: str, tz: str = "UTC") -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                ) VALUES (%s, 'active', 'business', TRUE, '2026-01-01 00:00:00', 0, 'off', %s, 0, FALSE, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"R014b Clinic {suffix}", tz),
            )
            tid = int(cur.fetchone()[0])
            admin_user = f"adm_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R014b Admin', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tid, admin_user, f"{admin_user}@test.invalid", pw_hash),
            )
            admin_id = int(cur.fetchone()[0])
            doc_user = f"doc_{suffix}"
            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'R014b Doctor', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                RETURNING id
                """,
                (tid, doc_user, f"{doc_user}@test.invalid", pw_hash),
            )
            doc_id = int(cur.fetchone()[0])
        conn.commit()
    return {
        "tenant_id": tid,
        "admin_id": admin_id,
        "admin_username": admin_user,
        "doctor_id": doc_id,
    }


def test_r014b_pg_duplicate_mismatched_777_expense_not_verified(pg15_env):
    """Reviewer repro: duplicate automatic add_stock expense with cost=777.00 MUST NOT verify."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014b_777")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = int(
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Dup777 P1', '01000014101', 1, FALSE, 1, NOW()) RETURNING id",
            (tid,),
            fetch=True,
        )[0][0]
    )
    _system_exec(
        pg15_env["system_url"],
        "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'Bridge', 10000.00, 0.00, NOW(), FALSE)",
        (tid, pat_id, doc_id),
    )
    lab_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab 777', TRUE, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    order_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', NOW()) RETURNING id", (tid, pat_id, lab_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date) VALUES (%s, %s, %s, 800.00, NOW())", (tid, lab_id, order_id))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'Clinic Rent', 500.00, 'Rent', %s)", (tid, today_iso))

    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Gloves Box', 'NON_DIVISIBLE', 'pair', 5, 0, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])

    async def _run():
        from backend import schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.inventory_service import InventoryService

        inv_svc = InventoryService()
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            await inv_svc.add_stock(
                material_id=mat_id,
                warehouse_id=wh_id,
                batch_data=schemas.BatchBase(
                    batch_number="DUP-777",
                    expiry_date=date(2028, 12, 31),
                    cost_per_unit=Decimal("5.00"),
                ),
                quantity=1,
                tenant_id=tid,
                user_id=admin_id,
                db=db,
            )
            await inv_svc.consume_stock(
                material_id=mat_id,
                quantity=12,
                tenant_id=tid,
                user_id=admin_id,
                warehouse_id=wh_id,
                db=db,
            )

        # Duplicate the automatic add_stock expense with exact same metadata, except cost=777.00
        auto_row = _system_exec(
            pg15_env["system_url"],
            "SELECT item_name, category, date, notes FROM expenses WHERE tenant_id = %s AND category = 'مخزن' LIMIT 1",
            (tid,),
            fetch=True,
        )[0]
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, %s, 777.00, %s, %s, %s)",
            (tid, auto_row[0], auto_row[1], auto_row[2], auto_row[3]),
        )

        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            acc = data["accrual_view"]
            cash = data["cash_view"]

            assert Decimal(str(cash["expenses"])) == Decimal("1777.00")
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("500.00")
            assert Decimal(str(acc["operating_expenses"])) == Decimal("1277.00")
            # 10000 - 2000 lab - 60 COGS - 1277 opex = 6663.00
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("6663.00")
            assert acc["result_status"] == "incomplete"
            assert acc["is_verified"] is False
            assert acc["purchase_linkage"]["verified_purchase_count"] == 1
            assert acc["purchase_linkage"]["unlinked_stock_expense_count"] == 1
            assert Decimal(str(acc["purchase_linkage"]["unlinked_stock_expense_total"])) == Decimal("777.00")
            gap = next(g for g in acc["reconciliation_gaps"] if g["code"] == "unlinked_inventory_purchase_expense")
            assert Decimal(str(gap["amount"])) == Decimal("777.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014b_pg_exact_cost_duplicate_no_evidence_reuse(pg15_env):
    """Two identical 500.00 stock expenses competing for one 500.00 PURCHASE movement MUST NOT reuse evidence."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014b_dup500")
    tid, admin_id = clinic["tenant_id"], clinic["admin_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Bond Kit', 'NON_DIVISIBLE', 'kit', 1, 0, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])

    async def _run():
        from backend import schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.inventory_service import InventoryService

        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            await InventoryService().add_stock(
                material_id=mat_id,
                warehouse_id=wh_id,
                batch_data=schemas.BatchBase(
                    batch_number="DUP-500",
                    expiry_date=date(2028, 12, 31),
                    cost_per_unit=Decimal("5.00"),
                ),
                quantity=1,
                tenant_id=tid,
                user_id=admin_id,
                db=db,
            )

        auto_row = _system_exec(
            pg15_env["system_url"],
            "SELECT item_name, cost, category, date, notes FROM expenses WHERE tenant_id = %s AND category = 'مخزن' LIMIT 1",
            (tid,),
            fetch=True,
        )[0]
        _system_exec(
            pg15_env["system_url"],
            "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, %s, %s, %s, %s, %s)",
            (tid, auto_row[0], auto_row[1], auto_row[2], auto_row[3], auto_row[4]),
        )

        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            acc = data["accrual_view"]
            cash = data["cash_view"]

            assert Decimal(str(cash["expenses"])) == Decimal("1000.00")
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
            assert Decimal(str(acc["operating_expenses"])) == Decimal("1000.00")
            assert acc["result_status"] == "incomplete"
            assert acc["is_verified"] is False
            assert acc["purchase_linkage"]["ambiguous_or_reused_stock_expense_count"] == 2
            assert Decimal(str(acc["purchase_linkage"]["ambiguous_or_reused_stock_expense_total"])) == Decimal("1000.00")
            gap = next(g for g in acc["reconciliation_gaps"] if g["code"] == "ambiguous_or_duplicate_stock_purchase_expense")
            assert Decimal(str(gap["amount"])) == Decimal("1000.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014b_pg_isolated_7940_without_purchase_movement_is_provisional_incomplete(pg15_env):
    """Isolated R-014 7940 fixture lacking PURCHASE movement stays provisional 7940.00 with incomplete warning."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014b_prov")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Prov P1', '01000014102', 1, FALSE, 1, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'Bridge', 10000.00, 0.00, NOW(), FALSE)", (tid, pat_id, doc_id))
    lab_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab Prov', TRUE, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Composite', 'DIVISIBLE', 'g', 10, 500, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])
    batch_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'B1', '2028-01-01', 5.00, NOW()) RETURNING id", (tid, mat_id), fetch=True)[0][0])
    si_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 988.0000) RETURNING id", (tid, wh_id, batch_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, -12.0000, 5.00, FALSE, 'USAGE', NOW())", (tid, si_id))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date) VALUES (%s, 'شراء: Composite', 5000.00, 'مخزن', %s)", (tid, today_iso))
    order_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', NOW()) RETURNING id", (tid, pat_id, lab_id), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO lab_payments (tenant_id, laboratory_id, lab_order_id, amount, date) VALUES (%s, %s, %s, 800.00, NOW())", (tid, lab_id, order_id))

    async def _run():
        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            acc = res.json()["data"]["accrual_view"]
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("7940.00")
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("5000.00")
            assert acc["purchase_linkage"]["verified_purchase_count"] == 0
            assert acc["purchase_linkage"]["provisional_unverified_purchase_count"] == 1
            assert acc["result_status"] == "incomplete"
            assert acc["is_verified"] is False
            gap = next(g for g in acc["reconciliation_gaps"] if g["code"] == "provisional_purchase_missing_movement_evidence")
            assert Decimal(str(gap["amount"])) == Decimal("5000.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014b_pg_multi_package_and_multi_expense_verified(pg15_env):
    """Two real add_stock calls same day/batch (qty=2 and qty=3 -> 5 PURCHASE movements, 2 expenses) verify cleanly."""
    clinic = _seed_clinic(pg15_env["system_url"], tag="r014b_multi")
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    pat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) VALUES (%s, 'Multi P1', '01000014103', 1, FALSE, 1, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) VALUES (%s, %s, %s, 'Bridge', 10000.00, 0.00, NOW(), FALSE)", (tid, pat_id, doc_id))
    lab_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO laboratories (tenant_id, name, is_active, created_at) VALUES (%s, 'Lab Multi', TRUE, NOW()) RETURNING id", (tid,), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO lab_orders (tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (%s, %s, %s, 'Crown', 2000.00, 3000.00, 'pending', NOW())", (tid, pat_id, lab_id))
    wh_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid,), fetch=True)[0][0])
    mat_id = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'Gloves Multi', 'NON_DIVISIBLE', 'pair', 5, 0, 1, 100, FALSE) RETURNING id", (tid,), fetch=True)[0][0])

    async def _run():
        from backend import schemas
        from backend.database import AsyncSessionLocal, RlsContext
        from backend.services.inventory_service import InventoryService

        inv_svc = InventoryService()
        async with AsyncSessionLocal(context=RlsContext(tenant_id=tid)) as db:
            batch_data = schemas.BatchBase(
                batch_number="MULTI-B1",
                expiry_date=date(2028, 12, 31),
                cost_per_unit=Decimal("5.00"),
            )
            await inv_svc.add_stock(material_id=mat_id, warehouse_id=wh_id, batch_data=batch_data, quantity=2, tenant_id=tid, user_id=admin_id, db=db)
            await inv_svc.add_stock(material_id=mat_id, warehouse_id=wh_id, batch_data=batch_data, quantity=3, tenant_id=tid, user_id=admin_id, db=db)
            await inv_svc.consume_stock(material_id=mat_id, quantity=12, tenant_id=tid, user_id=admin_id, warehouse_id=wh_id, db=db)

        client = await _login_client(clinic["admin_username"])
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            acc = data["accrual_view"]
            cash = data["cash_view"]

            assert Decimal(str(cash["expenses"])) == Decimal("2500.00")
            assert Decimal(str(acc["excluded_inventory_purchase_expenses"])) == Decimal("2500.00")
            assert acc["purchase_linkage"]["verified_purchase_count"] == 2
            assert acc["result_status"] == "verified"
            assert acc["is_verified"] is True
            assert Decimal(str(acc["net_accrual_result"])) == Decimal("7940.00")
        finally:
            await client.aclose()

    _run_async(_run())


def test_r014b_pg_unknown_ratio_purchase_malformed_note_and_cairo_local_date(pg15_env):
    """Covers unknown-ratio PURCHASE, malformed purchase note, and Africa/Cairo tenant-local date matching."""
    # Subcase A: unknown-ratio PURCHASE movement MUST NOT verify or exclude expense
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="r014b_unkp")
    tid_a = clinic_a["tenant_id"]
    wh_a = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid_a,), fetch=True)[0][0])
    mat_a = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'OldMat', 'DIVISIBLE', 'g', 1, 0, 1, 100, FALSE) RETURNING id", (tid_a,), fetch=True)[0][0])
    batch_a = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'OLD-B1', '2028-01-01', 5.00, '2026-07-10 10:00:00') RETURNING id", (tid_a, mat_a), fetch=True)[0][0])
    si_a = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 100.0000) RETURNING id", (tid_a, wh_a, batch_a), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, 100.0000, 5.00, TRUE, 'PURCHASE', '2026-07-10 10:00:00')", (tid_a, si_a))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, 'شراء: OldMat', 500.00, 'مخزن', '2026-07-10', 'استلام 1 عبوة - باتش: OLD-B1')", (tid_a,))

    # Subcase B: malformed note ("باتش: GOOD-B1" without "استلام N عبوة") MUST NOT exclude or verify
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="r014b_malf")
    tid_b = clinic_b["tenant_id"]
    wh_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid_b,), fetch=True)[0][0])
    mat_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'MalfMat', 'DIVISIBLE', 'g', 1, 0, 1, 100, FALSE) RETURNING id", (tid_b,), fetch=True)[0][0])
    batch_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'GOOD-B1', '2028-01-01', 5.00, '2026-07-10 10:00:00') RETURNING id", (tid_b, mat_b), fetch=True)[0][0])
    si_b = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 100.0000) RETURNING id", (tid_b, wh_b, batch_b), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, 100.0000, 5.00, FALSE, 'PURCHASE', '2026-07-10 10:00:00')", (tid_b, si_b))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, 'شراء: MalfMat', 500.00, 'مخزن', '2026-07-10', 'باتش: GOOD-B1')", (tid_b,))

    # Subcase C: Africa/Cairo local date matching across UTC midnight
    # July in Cairo is UTC+3 (DST). 2026-07-10 22:30 UTC == 2026-07-11 01:30 Cairo (matches 2026-07-11)
    # 2026-07-10 20:00 UTC == 2026-07-10 23:00 Cairo (does NOT match 2026-07-11)
    clinic_c_ok = _seed_clinic_with_tz(pg15_env["system_url"], tag="r014b_cok", tz="Africa/Cairo")
    tid_cok = clinic_c_ok["tenant_id"]
    wh_cok = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid_cok,), fetch=True)[0][0])
    mat_cok = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'CairoMat', 'DIVISIBLE', 'g', 1, 0, 1, 100, FALSE) RETURNING id", (tid_cok,), fetch=True)[0][0])
    batch_cok = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'CB1', '2028-01-01', 5.00, '2026-07-10 22:30:00') RETURNING id", (tid_cok, mat_cok), fetch=True)[0][0])
    si_cok = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 100.0000) RETURNING id", (tid_cok, wh_cok, batch_cok), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, 100.0000, 5.00, FALSE, 'PURCHASE', '2026-07-10 22:30:00')", (tid_cok, si_cok))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, 'شراء: CairoMat', 500.00, 'مخزن', '2026-07-11', 'استلام 1 عبوة - باتش: CB1')", (tid_cok,))

    clinic_c_miss = _seed_clinic_with_tz(pg15_env["system_url"], tag="r014b_cmis", tz="Africa/Cairo")
    tid_cmis = clinic_c_miss["tenant_id"]
    wh_cmis = int(_system_exec(pg15_env["system_url"], "INSERT INTO warehouses (tenant_id, name, type) VALUES (%s, 'Main', 'MAIN') RETURNING id", (tid_cmis,), fetch=True)[0][0])
    mat_cmis = int(_system_exec(pg15_env["system_url"], "INSERT INTO materials (tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (%s, 'CairoMat', 'DIVISIBLE', 'g', 1, 0, 1, 100, FALSE) RETURNING id", (tid_cmis,), fetch=True)[0][0])
    batch_cmis = int(_system_exec(pg15_env["system_url"], "INSERT INTO batches (tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (%s, %s, 'CB2', '2028-01-01', 5.00, '2026-07-10 20:00:00') RETURNING id", (tid_cmis, mat_cmis), fetch=True)[0][0])
    si_cmis = int(_system_exec(pg15_env["system_url"], "INSERT INTO stock_items (tenant_id, warehouse_id, batch_id, quantity) VALUES (%s, %s, %s, 100.0000) RETURNING id", (tid_cmis, wh_cmis, batch_cmis), fetch=True)[0][0])
    _system_exec(pg15_env["system_url"], "INSERT INTO stock_movements (tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (%s, %s, 100.0000, 5.00, FALSE, 'PURCHASE', '2026-07-10 20:00:00')", (tid_cmis, si_cmis))
    _system_exec(pg15_env["system_url"], "INSERT INTO expenses (tenant_id, item_name, cost, category, date, notes) VALUES (%s, 'شراء: CairoMat', 500.00, 'مخزن', '2026-07-11', 'استلام 1 عبوة - باتش: CB2')", (tid_cmis,))

    async def _run():
        # Subcase A
        ca = await _login_client(clinic_a["admin_username"])
        try:
            acc_a = (await ca.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})).json()["data"]["accrual_view"]
            assert Decimal(str(acc_a["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
            assert Decimal(str(acc_a["operating_expenses"])) == Decimal("500.00")
            assert acc_a["result_status"] == "incomplete"
            assert {g["code"] for g in acc_a["reconciliation_gaps"]} >= {
                "unlinked_inventory_purchase_expense",
                "legacy_unknown_purchase_movements",
            }
        finally:
            await ca.aclose()

        # Subcase B
        cb = await _login_client(clinic_b["admin_username"])
        try:
            acc_b = (await cb.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})).json()["data"]["accrual_view"]
            assert Decimal(str(acc_b["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
            assert Decimal(str(acc_b["operating_expenses"])) == Decimal("500.00")
            assert acc_b["result_status"] == "incomplete"
        finally:
            await cb.aclose()

        # Subcase C match
        cok = await _login_client(clinic_c_ok["admin_username"])
        try:
            acc_cok = (await cok.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})).json()["data"]["accrual_view"]
            assert Decimal(str(acc_cok["excluded_inventory_purchase_expenses"])) == Decimal("500.00")
            assert Decimal(str(acc_cok["operating_expenses"])) == Decimal("0.00")
            assert acc_cok["result_status"] == "verified"
            assert acc_cok["is_verified"] is True
        finally:
            await cok.aclose()

        # Subcase C mismatch
        cmis = await _login_client(clinic_c_miss["admin_username"])
        try:
            acc_cmis = (await cmis.get("/api/v1/accounting/comprehensive-stats", params={"start_date": "2026-07-01", "end_date": "2026-07-31"})).json()["data"]["accrual_view"]
            assert Decimal(str(acc_cmis["excluded_inventory_purchase_expenses"])) == Decimal("0.00")
            assert Decimal(str(acc_cmis["operating_expenses"])) == Decimal("500.00")
            assert acc_cmis["result_status"] == "incomplete"
            assert acc_cmis["is_verified"] is False
        finally:
            await cmis.aclose()

    _run_async(_run())
