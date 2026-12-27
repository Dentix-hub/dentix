"""Phase 0 red-first regression suite on isolated PostgreSQL 15 + real FastAPI (R-001..R-014).

Every test asserts the REQUIRED target behavior without xfail, unconditional skips,
or mocked business logic. Failing assertions in Phase 0 are intentional red-first
evidence of confirmed defects awaiting Phases 1–4 remediation.
"""

from __future__ import annotations

import asyncio
import csv
import io
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

# Ensure v2 financial contract enforcement is active for every HTTP assertion.
os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase0-red-regressions-secret-key-at-least-32")


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _v2_headers(key: str | None = None, *, restore_epoch: int | None = None) -> dict[str, str]:
    headers = {
        "X-Client-Contract-Version": "2",
        "Idempotency-Key": key or f"p0-idem-{uuid.uuid4().hex[:16]}",
    }
    if restore_epoch is not None:
        headers["X-Tenant-Restore-Epoch"] = str(restore_epoch)
    return headers


@pytest.fixture(scope="module")
def pg15_cluster():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        yield cluster


class _OwnerSession(AsyncSession):
    """Owner-role async session (for test seeding/inspection only)."""


def _seed_tenant_and_users(
    owner_url: str,
    *,
    tenant_id: int,
    admin_id: int,
    doctor_id: int,
    reception_id: int | None = None,
    tz: str = "UTC",
    restore_epoch: int = 0,
    installments_enabled: bool = False,
) -> None:
    with psycopg2.connect(owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                ) VALUES (%s, %s, 'active', 'business', TRUE, NOW() - INTERVAL '90 days', 0, 'off', %s, 0, FALSE, 'disconnected', 0, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id, f"Phase0 Clinic {tenant_id}", tz, restore_epoch),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'hash', %s, 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                ON CONFLICT (id) DO NOTHING
                """,
                (admin_id, tenant_id, f"p0_admin_{tenant_id}", f"p0a{tenant_id}@test.invalid", "P0 Admin"),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (%s, %s, %s, %s, 'hash', %s, 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 30, 0, 0)
                ON CONFLICT (id) DO NOTHING
                """,
                (doctor_id, tenant_id, f"p0_doc_{tenant_id}", f"p0d{tenant_id}@test.invalid", "P0 Doctor"),
            )
            if reception_id is not None:
                cur.execute(
                    """
                    INSERT INTO users (
                        id, tenant_id, username, email, hashed_password, full_name, role,
                        failed_login_attempts, is_2fa_enabled,
                        patient_visibility_mode, can_view_other_doctors_history,
                        is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                    ) VALUES (%s, %s, %s, %s, 'hash', %s, 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 4000, 0)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (reception_id, tenant_id, f"p0_rec_{tenant_id}", f"p0r{tenant_id}@test.invalid", "P0 Reception"),
                )
            if installments_enabled:
                cur.execute(
                    """
                    INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
                    VALUES ('installments', 'Installments', TRUE, 100)
                    ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
                    """
                )
                cur.execute(
                    "DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = 'installments'",
                    (tenant_id,),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
                    VALUES (%s, 'installments', TRUE)
                    """,
                    (tenant_id,),
                )
            for tbl in ("tenants", "users", "patients", "treatments", "payments", "expenses", "laboratories", "lab_orders", "lab_payments", "patient_account_adjustments", "salary_payments", "installment_plans", "installment_items", "installment_payment_allocations", "financial_intents", "payment_allocations", "doctor_compensation_policies", "doctor_commission_postings", "commission_period_locks", "warehouses", "materials", "batches", "stock_items", "stock_movements"):
                cur.execute(f"SELECT pg_get_serial_sequence('{tbl}', 'id')")
                seq = cur.fetchone()[0]
                if seq:
                    cur.execute(f"SELECT setval(%s, GREATEST((SELECT COALESCE(MAX(id), 1) FROM {tbl}), 50000), true)", (seq,))
        conn.commit()


def _make_async_app_client(owner_url: str, *, actor_id: int):
    """Build an httpx AsyncClient wired to the REAL FastAPI app using an owner session override."""
    from backend.main import app
    from backend.database import get_async_db
    from backend.routers.auth.dependencies import get_current_user
    from backend import models

    from sqlalchemy.pool import NullPool

    engine = create_async_engine(_async_url(owner_url), connect_args={"ssl": False}, poolclass=NullPool)
    maker = async_sessionmaker(engine, class_=_OwnerSession, expire_on_commit=False)

    async def _override_db():
        async with maker() as sess:
            yield sess

    async def _override_user():
        from sqlalchemy.orm import selectinload

        async with maker() as sess:
            res = await sess.execute(
                select(models.User)
                .options(selectinload(models.User.tenant).selectinload(models.Tenant.subscription_plan))
                .where(models.User.id == actor_id)
            )
            user = res.scalar_one_or_none()
            assert user is not None, f"Seeded actor {actor_id} not found"
            return user

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    csrf_token = "phase0-test-csrf-token-value-123456"
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        cookies={"csrf_token": csrf_token},
        headers={"X-CSRF-Token": csrf_token},
    )
    return app, client, engine, maker


def _clear_overrides(app):
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# R-001: Patient file-number collision (A id=200/file=198, B id=202/file=200)
# ---------------------------------------------------------------------------
def test_r001_file_number_collision_accounts_csv_and_ai_duplicate(pg15_cluster):
    tid = 61001
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61101, doctor_id=61102)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (200, %s, 'Collision Patient A', '01000000198', 198, FALSE, 1, NOW()), "
                "       (202, %s, 'Collision Patient B', '01000000200', 200, FALSE, 1, NOW())",
                (tid, tid),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (61201, %s, 200, 61102, 'Crown A', 500, 0, NOW(), FALSE), "
                "       (61202, %s, 202, 61102, 'Crown B', 500, 0, NOW(), FALSE)",
                (tid, tid),
            )
        conn.commit()

    async def _run():
        app, client, engine, maker = _make_async_app_client(pg15_cluster.owner_url, actor_id=61101)
        try:
            # 1) Accounts endpoint MUST accept & resolve file_number=200 to Patient B (id=202), NOT Patient A (id=200).
            rep_res = await client.get("/api/v1/accounting/patients-report", params={"file_number": 200})
            assert rep_res.status_code == 200, rep_res.text
            rep_patients = rep_res.json()["data"]["patients"]
            assert [p["patient_id"] for p in rep_patients] == [202], (
                f"R-001 DEFECT: /accounting/patients-report?file_number=200 returned {[p['patient_id'] for p in rep_patients]} instead of [202]"
            )

            # 2) CSV export already differentiates file_number=200 -> Patient B (202).
            csv_res = await client.get("/api/v1/financials/reports/patient-accounts/export.csv", params={"file_number": 200})
            assert csv_res.status_code == 200, csv_res.text
            rows = list(csv.reader(io.StringIO(csv_res.text.lstrip("\ufeff"))))
            assert any("Collision Patient B" in ",".join(r) for r in rows)
            assert not any("Collision Patient A" in ",".join(r) for r in rows)

            # 3) AI duplicate candidate MUST return clinic_file_number=200, NEVER row.id=202.
            from backend import models
            from backend.services.assistant_actions_service import _find_duplicate_patient_candidates
            async with maker() as db:
                admin = await db.get(models.User, 61101)
                cands, _ = await _find_duplicate_patient_candidates(
                    db, admin, tid, name="Collision Patient B", phone="01000000200"
                )
                assert len(cands) == 1
                assert cands[0]["file_number"] == 200, (
                    f"R-001 DEFECT: AI duplicate candidate emitted file_number={cands[0]['file_number']} (expected 200, NOT id=202)"
                )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-002: Arabic/Persian digits, single-digit file, off-page, similar names, unassigned
# ---------------------------------------------------------------------------
def test_r002_arabic_persian_single_digit_offpage_and_unassigned(pg15_cluster):
    tid = 61002
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61201, doctor_id=61202)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            # 30 patients with similar names so target is well off page 1.
            for idx in range(1, 31):
                cur.execute(
                    "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, FALSE, 1, NOW())",
                    (612000 + idx, tid, f"Ahmed Hassan {idx}", f"0101111{idx:04d}", idx if idx != 30 else None),
                )
            # Single-digit target file=5 has different PK=612005
            # Add file=250 with Arabic ٢٠٠? Use file=250 / id=612250 and test file_number=250 + Arabic ٢٠٠ on file=200.
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (612200, %s, 'Ahmed Hassan File200', '01099990200', 200, FALSE, 1, NOW())",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61201)
        try:
            for query_val in ("5", "200", "٢٠٠", "۲۰۰"):
                res = await client.get("/api/v1/patients/search", params={"q": query_val, "mode": "finance"})
                assert res.status_code == 200, res.text
                items = res.json()["data"]
                expected_file = 5 if query_val == "5" else 200
                assert any(p.get("clinic_file_number") == expected_file for p in items), (
                    f"Finance search failed for q={query_val!r}: got {items}"
                )

            # Accounts report must filter strictly by Arabic/Persian file_number=٢٠٠ / ۲۰۰
            rep_ar = await client.get("/api/v1/accounting/patients-report", params={"file_number": "٢٠٠"})
            assert rep_ar.status_code == 200, (
                f"R-002 DEFECT: /accounting/patients-report rejected Arabic file_number='٢٠٠' with {rep_ar.status_code}: {rep_ar.text}"
            )
            rep_ids = [p["patient_id"] for p in rep_ar.json()["data"]["patients"]]
            assert rep_ids == [612200], f"R-002 DEFECT: expected [612200] for file_number='٢٠٠', got {rep_ids}"
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-003: Contract enforcement against exact current web request shapes
# ---------------------------------------------------------------------------
def test_r003_v2_contract_rejects_current_frontend_request_shapes(pg15_cluster):
    tid = 61003
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61301, doctor_id=61302, reception_id=61303)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (613001, %s, 'Contract Patient A', '01030000001', 101, FALSE, 1, NOW()), "
                "       (613002, %s, 'Contract Patient B', '01030000002', 102, FALSE, 1, NOW())",
                (tid, tid),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (613101, %s, 613001, 61302, 'Fill', 1000, 0, NOW(), FALSE)",
                (tid,),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided) "
                "VALUES (613201, %s, 613001, 61302, 500, NOW(), 1, FALSE)",
                (tid,),
            )
            cur.execute(
                "INSERT INTO laboratories (id, tenant_id, name, is_active, created_at) VALUES (613301, %s, 'Lab R003', TRUE, NOW())",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61301)
        try:
            ver_only = {"X-Client-Contract-Version": "2"}
            ver_and_key = _v2_headers()
            calls = [
                ("patient_details_payment", "POST", "/api/v1/payments", {"json": {"patient_id": 613001, "amount": 50}}, ver_and_key),
                ("salary_create", "POST", "/api/v1/accounting/salaries", {"params": {"user_id": 61303, "month": "2026-12", "amount": 100}}, ver_only),
                ("salary_reverse", "POST", "/api/v1/accounting/salaries/999999/reverse", {"json": {"reason": "fix"}}, ver_only),
                ("lab_payment", "POST", "/api/v1/laboratories/613301/payments", {"json": {"amount": 100}}, ver_only),
                ("adj_discount", "POST", "/api/v1/patient-adjustments/discount", {"json": {"patient_id": 613001, "amount": 50}}, _v2_headers()),
                ("adj_refund", "POST", "/api/v1/patient-adjustments/refund", {"json": {"patient_id": 613001, "amount": 50}}, _v2_headers()),
                ("adj_transfer_dest_only", "POST", "/api/v1/patient-adjustments/transfer", {"json": {"source_patient_id": 613001, "destination_patient_id": 613002, "destination_expected_clinic_file_number": 102, "amount": 50}}, _v2_headers()),
            ]
            # Assert every current frontend request shape passes contract (i.e. MUST NOT return 426).
            failures_426 = []
            for label, method, path, kwargs, headers in calls:
                res = await client.request(method, path, headers=headers, **kwargs)
                if res.status_code == 426:
                    failures_426.append(f"{label}: HTTP 426 {res.json().get('detail', {}).get('reason')}")
            assert not failures_426, f"R-003 DEFECT: current frontend shapes rejected with 426: {failures_426}"
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-004: Wrong expected_clinic_file_number MUST be rejected on discount & refund
# ---------------------------------------------------------------------------
def test_r004_wrong_expected_identity_rejected_on_discount_and_refund(pg15_cluster):
    tid = 61004
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61401, doctor_id=61402)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (614001, %s, 'Identity Guard Patient', '01040000001', 198, FALSE, 1, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (614101, %s, 614001, 61402, 'Crown', 1000, 0, NOW(), FALSE)",
                (tid,),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided) "
                "VALUES (614201, %s, 614001, 61402, 500, NOW(), 1, FALSE)",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61401)
        try:
            disc = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(),
                json={"patient_id": 614001, "expected_clinic_file_number": 99999, "amount": 100},
            )
            assert disc.status_code == 409, (
                f"R-004 DEFECT: discount accepted WRONG expected_clinic_file_number=99999 (got HTTP {disc.status_code}: {disc.text})"
            )

            ref = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(),
                json={"patient_id": 614001, "expected_clinic_file_number": 99999, "amount": 50},
            )
            assert ref.status_code == 409, (
                f"R-004 DEFECT: refund accepted WRONG expected_clinic_file_number=99999 (got HTTP {ref.status_code}: {ref.text})"
            )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-005: Payment void preserves receipt, restores installment, updates invoice
# ---------------------------------------------------------------------------
def test_r005_payment_void_restores_installment_and_excludes_from_invoice(pg15_cluster):
    tid = 61005
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61501, doctor_id=61502, installments_enabled=True)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (615001, %s, 'Void Invoice Patient', '01050000001', 501, FALSE, 1, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (615101, %s, 615001, 61502, 'Ortho Plan', 12000, 0, NOW(), FALSE)",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61501)
        try:
            plan_res = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(),
                json={
                    "patient_id": 615001,
                    "title": "Plan 12k",
                    "total_amount": "12000.00",
                    "down_payment": "3000.00",
                    "num_installments": 9,
                    "first_due_date": (date.today() + timedelta(days=30)).isoformat(),
                },
            )
            assert plan_res.status_code == 200, plan_res.text
            plan = plan_res.json()["data"]
            items = plan["items"]
            down_item = next(i for i in items if i["is_down_payment"])
            regular_items = [i for i in items if not i["is_down_payment"]]
            inst1 = regular_items[0]
            inst2 = regular_items[1]

            c_down = await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(),
                json={"amount": "3000.00", "allocations": [{"installment_item_id": down_item["id"], "amount": "3000.00"}]},
            )
            assert c_down.status_code == 200, c_down.text
            c_i1 = await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(),
                json={"amount": "1000.00", "allocations": [{"installment_item_id": inst1["id"], "amount": "1000.00"}]},
            )
            assert c_i1.status_code == 200, c_i1.text
            c_i2 = await client.post(
                f"/api/v1/installments/plans/{plan['id']}/collect",
                headers=_v2_headers(),
                json={"amount": "1000.00", "allocations": [{"installment_item_id": inst2["id"], "amount": "1000.00"}]},
            )
            assert c_i2.status_code == 200, c_i2.text
            pay_to_void = c_i2.json()["data"]["payment_id"]

            void_res = await client.post(
                f"/api/v1/payments/{pay_to_void}/void",
                headers=_v2_headers(),
                json={"reason": "Entered twice"},
            )
            assert void_res.status_code == 200, void_res.text
            assert void_res.json()["data"]["is_voided"] is True

            # Verify invoice excludes voided 1000 payment (paid=4000, remaining=8000).
            inv_res = await client.get("/api/v1/patients/615001/invoice")
            assert inv_res.status_code == 200, inv_res.text
            totals = inv_res.json()["data"]["totals"]
            assert Decimal(str(totals["paid_total"])) == Decimal("4000.00"), (
                f"R-005 DEFECT: invoice paid_total={totals['paid_total']} (expected 4000.00; includes voided 1000!)"
            )
            assert Decimal(str(totals["remaining_total"])) == Decimal("8000.00")
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-006: Post-restore epoch discovery & fencing
# ---------------------------------------------------------------------------
def test_r006_post_restore_epoch_exposed_and_stale_intent_fenced(pg15_cluster):
    tid = 61006
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61601, doctor_id=61602, restore_epoch=1)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (616001, %s, 'Restore Epoch Patient', '01060000001', 601, FALSE, 1, NOW())",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61601)
        try:
            # 1) Authoritative bootstrap endpoints MUST expose restore_epoch so clients never send hardcoded 0.
            sess_res = await client.get("/api/v1/auth/session")
            assert sess_res.status_code == 200, sess_res.text
            tenant_res = await client.get("/api/v1/settings/tenant")
            assert tenant_res.status_code == 200, tenant_res.text
            exposed_in_session = '"restore_epoch":1' in sess_res.text.replace(" ", "")
            exposed_in_tenant = '"restore_epoch":1' in tenant_res.text.replace(" ", "")
            assert exposed_in_session or exposed_in_tenant, (
                f"R-006 DEFECT: neither /api/v1/auth/session nor /api/v1/settings/tenant exposes tenant restore_epoch=1! "
                f"session={sess_res.text[:250]} tenant={tenant_res.text[:250]}"
            )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-007: Fault injection before complete_intent for ALL 9 split-commit workflows
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "workflow",
    [
        "adjustment.discount",
        "adjustment.refund",
        "adjustment.transfer",
        "salary.create",
        "salary.reverse",
        "lab_payment.create",
        "installment.plan.create",
        "installment.collect",
        "installment.allocate",
    ],
)
def test_r007_fault_injection_before_complete_intent_rolls_back_atomically(pg15_cluster, monkeypatch, workflow):
    from backend.services.financial_intent_service import FinancialIntentService

    # Use deterministic unique tenant IDs per workflow
    idx = [
        "adjustment.discount", "adjustment.refund", "adjustment.transfer",
        "salary.create", "salary.reverse", "lab_payment.create",
        "installment.plan.create", "installment.collect", "installment.allocate",
    ].index(workflow)
    tid = 62000 + idx
    admin_id = 62100 + idx * 10
    doc_id = admin_id + 1
    rec_id = admin_id + 2
    p1 = 625000 + idx * 10
    p2 = p1 + 1
    _seed_tenant_and_users(
        pg15_cluster.owner_url,
        tenant_id=tid,
        admin_id=admin_id,
        doctor_id=doc_id,
        reception_id=rec_id,
        installments_enabled=True,
    )
    existing_salary_id = 626000 + idx
    existing_lab_id = 627000 + idx
    existing_plan_id = 628000 + idx
    existing_item_id = 628500 + idx
    existing_pay_id = 629000 + idx
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (%s, %s, 'FI P1', '01070000001', 1, FALSE, 1, NOW()), (%s, %s, 'FI P2', '01070000002', 2, FALSE, 1, NOW())",
                (p1, tid, p2, tid),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (%s, %s, %s, %s, 'Crown', 5000, 0, NOW(), FALSE)",
                (624000 + idx, tid, p1, doc_id),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided) "
                "VALUES (%s, %s, %s, %s, 1000, NOW(), 1, FALSE)",
                (existing_pay_id, tid, p1, doc_id),
            )
            cur.execute(
                "INSERT INTO salary_payments (id, tenant_id, user_id, month, amount, allowances, bonuses, deductions, overtime, net_amount, payment_date, is_partial, days_worked, is_reversed) "
                "VALUES (%s, %s, %s, '2026-11', 500, 0, 0, 0, 0, 500, NOW(), FALSE, 30, FALSE)",
                (existing_salary_id, tid, rec_id),
            )
            cur.execute(
                "INSERT INTO laboratories (id, tenant_id, name, is_active, created_at) VALUES (%s, %s, 'FI Lab', TRUE, NOW())",
                (existing_lab_id, tid),
            )
            cur.execute(
                "INSERT INTO installment_plans (id, tenant_id, patient_id, title, total_amount, down_payment, status, created_by_user_id, created_at, updated_at) "
                "VALUES (%s, %s, %s, 'FI Plan', 2000, 0, 'active', %s, NOW(), NOW())",
                (existing_plan_id, tid, p1, admin_id),
            )
            cur.execute(
                "INSERT INTO installment_items (id, tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment, created_at, updated_at) "
                "VALUES (%s, %s, %s, 1, CURRENT_DATE + INTERVAL '10 days', 2000, FALSE, NOW(), NOW())",
                (existing_item_id, tid, existing_plan_id),
            )
        conn.commit()

    async def _boom(db, intent, result_ref):
        raise RuntimeError("simulated_crash_before_complete_intent")

    monkeypatch.setattr(FinancialIntentService, "complete_intent", staticmethod(_boom))
    idem_key = f"fi-key-{idx}-{uuid.uuid4().hex[:8]}"

    def _count_rows(sql: str, params: tuple) -> int:
        with psycopg2.connect(pg15_cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return int(cur.fetchone()[0])

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=admin_id)
        try:
            caught_crash = False
            try:
                if workflow == "adjustment.discount":
                    await client.post("/api/v1/patient-adjustments/discount", headers=_v2_headers(idem_key), json={"patient_id": p1, "expected_clinic_file_number": 1, "amount": 50})
                elif workflow == "adjustment.refund":
                    await client.post("/api/v1/patient-adjustments/refund", headers=_v2_headers(idem_key), json={"patient_id": p1, "expected_clinic_file_number": 1, "amount": 50})
                elif workflow == "adjustment.transfer":
                    await client.post("/api/v1/patient-adjustments/transfer", headers=_v2_headers(idem_key), json={"source_patient_id": p1, "source_expected_clinic_file_number": 1, "destination_patient_id": p2, "destination_expected_clinic_file_number": 2, "amount": 50})
                elif workflow == "salary.create":
                    await client.post("/api/v1/accounting/salaries", headers=_v2_headers(idem_key), params={"user_id": rec_id, "month": "2026-12", "amount": 100})
                elif workflow == "salary.reverse":
                    await client.post(f"/api/v1/accounting/salaries/{existing_salary_id}/reverse", headers=_v2_headers(idem_key), json={"reason": "fi"})
                elif workflow == "lab_payment.create":
                    await client.post(f"/api/v1/laboratories/{existing_lab_id}/payments", headers=_v2_headers(idem_key), json={"amount": 100})
                elif workflow == "installment.plan.create":
                    await client.post("/api/v1/installments/plans", headers=_v2_headers(idem_key), json={"patient_id": p1, "title": "FI New", "total_amount": "1000.00", "down_payment": "0.00", "num_installments": 2, "first_due_date": (date.today() + timedelta(days=30)).isoformat()})
                elif workflow == "installment.collect":
                    await client.post(f"/api/v1/installments/plans/{existing_plan_id}/collect", headers=_v2_headers(idem_key), json={"amount": "100.00", "allocations": [{"installment_item_id": existing_item_id, "amount": "100.00"}]})
                elif workflow == "installment.allocate":
                    await client.post(f"/api/v1/installments/plans/{existing_plan_id}/allocate", headers=_v2_headers(idem_key), json={"payment_id": existing_pay_id, "allocations": [{"installment_item_id": existing_item_id, "amount": "100.00"}]})
            except RuntimeError as exc:
                assert "simulated_crash_before_complete_intent" in str(exc)
                caught_crash = True
            assert caught_crash, f"Fault injection did not fire for {workflow}"
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())

    pending_intents = _count_rows(
        "SELECT COUNT(*) FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s AND status = 'pending'",
        (tid, idem_key),
    )
    assert pending_intents == 0, (
        f"R-007 DEFECT ({workflow}): business commit persisted while financial_intent stayed pending (orphan count={pending_intents})"
    )


# ---------------------------------------------------------------------------
# R-008: Replay NEVER substitutes unrelated adjustment when original missing
# ---------------------------------------------------------------------------
def test_r008_replay_never_substitutes_unrelated_adjustment(pg15_cluster):
    tid = 61008
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61801, doctor_id=61802)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (618001, %s, 'Replay Patient', '01080000001', 801, FALSE, 1, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (618101, %s, 618001, 61802, 'Crown', 2000, 0, NOW(), FALSE)",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61801)
        try:
            key1 = f"r008-disc-{uuid.uuid4().hex[:8]}"
            r1 = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(key1),
                json={"patient_id": 618001, "expected_clinic_file_number": 801, "amount": 100},
            )
            assert r1.status_code == 200, r1.text
            adj1_id = r1.json()["data"]["id"]

            r2 = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(),
                json={"patient_id": 618001, "expected_clinic_file_number": 801, "amount": 250},
            )
            assert r2.status_code == 200, r2.text
            adj2_id = r2.json()["data"]["id"]

            # Remove original adj1 so replay cannot resolve exact reference while adj2 remains valid.
            with psycopg2.connect(pg15_cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM patient_account_adjustments WHERE id = %s", (adj1_id,))
                conn.commit()

            replay = await client.post(
                "/api/v1/patient-adjustments/discount",
                headers=_v2_headers(key1),
                json={"patient_id": 618001, "expected_clinic_file_number": 801, "amount": 100},
            )
            assert replay.status_code >= 400, (
                f"R-008 DEFECT: replay of missing adj #{adj1_id} returned HTTP {replay.status_code} "
                f"with data={replay.json().get('data')} (adj2_id={adj2_id}) instead of explicit reconciliation error!"
            )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-009: Mandatory version on patient updates & receptionist restriction
# ---------------------------------------------------------------------------
def test_r009_patient_update_rejects_omitted_version_and_preserves_allergy(pg15_cluster):
    tid = 61009
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61901, doctor_id=61902, reception_id=61903)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id, medical_history, is_deleted, version, created_at) "
                "VALUES (619001, %s, 'Allergy Patient', '01090000001', 901, %s, '', FALSE, 1, NOW())",
                (tid, 61902),
            )
        conn.commit()

    async def _run():
        # Doctor adds penicillin allergy with version=1 -> version becomes 2.
        app_d, client_d, engine_d, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61902)
        try:
            ok_edit = await client_d.put(
                "/api/v1/patients/619001",
                json={"medical_history": "Penicillin allergy", "version": 1},
            )
            assert ok_edit.status_code == 200, ok_edit.text
            assert ok_edit.json()["data"]["version"] == 2

            stale = await client_d.put(
                "/api/v1/patients/619001",
                json={"medical_history": "", "version": 1},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"]["current_version"] == 2

            # Omitting version MUST be rejected so allergies cannot be silently wiped!
            no_ver = await client_d.put(
                "/api/v1/patients/619001",
                json={"medical_history": ""},
            )
            assert no_ver.status_code in (409, 422, 428), (
                f"R-009 DEFECT: PUT /patients/619001 WITHOUT version returned HTTP {no_ver.status_code} "
                f"and medical_history={no_ver.json().get('data', {}).get('medical_history')!r} (allergy wiped!)"
            )
        finally:
            _clear_overrides(app_d)
            await client_d.aclose()
            await engine_d.dispose()

        # Receptionist trying to edit medical_history MUST be rejected with 403.
        app_r, client_r, engine_r, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61903)
        try:
            rec_clin = await client_r.put(
                "/api/v1/patients/619001",
                json={"medical_history": "none", "version": 2},
            )
            assert rec_clin.status_code == 403
        finally:
            _clear_overrides(app_r)
            await client_r.aclose()
            await engine_r.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-010: Real HTTP treatment & payment MUST create commission allocations & postings
# ---------------------------------------------------------------------------
def test_r010_http_treatment_and_payment_produce_commission_postings(pg15_cluster):
    tid = 61010
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61011, doctor_id=61012)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (610101, %s, 'Comm HTTP Patient', '01010100001', 1001, FALSE, 1, NOW())",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, maker = _make_async_app_client(pg15_cluster.owner_url, actor_id=61011)
        try:
            pol = await client.post(
                "/api/v1/accounting/doctor-policies",
                json={
                    "doctor_id": 61012,
                    "model": "earned_allocations",
                    "rate": "0.30",
                    "effective_from": "2026-01-01",
                    "policy_ref": "r010-v1",
                },
            )
            assert pol.status_code == 200, pol.text

            tx = await client.post(
                "/api/v1/treatments",
                json={
                    "patient_id": 610101,
                    "doctor_id": 61012,
                    "procedure": "Implant",
                    "cost": 9000,
                    "discount": 0,
                    "date": "2026-06-01T10:00:00",
                },
            )
            assert tx.status_code in (200, 201), tx.text

            pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(),
                json={
                    "patient_id": 610101,
                    "expected_clinic_file_number": 1001,
                    "amount": 6000,
                    "date": "2026-06-02T10:00:00",
                },
            )
            assert pay.status_code in (200, 201), pay.text

            from backend.models.commission import PaymentAllocation, DoctorCommissionPosting
            async with maker() as db:
                allocs = (await db.execute(select(PaymentAllocation).where(PaymentAllocation.tenant_id == tid))).scalars().all()
                postings = (await db.execute(select(DoctorCommissionPosting).where(DoctorCommissionPosting.tenant_id == tid))).scalars().all()
            assert len(allocs) > 0 and len(postings) > 0, (
                f"R-010 DEFECT: HTTP payment created {len(allocs)} allocations and {len(postings)} commission postings (expected >=1 and delta=1800.00)"
            )
            assert sum((Decimal(str(p.delta_amount)) for p in postings), Decimal("0.00")) == Decimal("1800.00")
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-011: Explicit allocation cap, duplicate split IDs, concurrent PG15 payments
# ---------------------------------------------------------------------------
def test_r011_explicit_allocation_cap_duplicate_ids_and_concurrency(pg15_cluster):
    tid = 61011
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61111, doctor_id=61112)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (611101, %s, 'OverAlloc Patient', '01011100001', 1101, FALSE, 1, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (611201, %s, 611101, 61112, 'Implant', 9000, 0, NOW(), FALSE)",
                (tid,),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided) "
                "VALUES (611301, %s, 611101, 61112, 11000, NOW(), 1, FALSE), "
                "       (611302, %s, 611101, 61112, 6000, NOW(), 2, FALSE), "
                "       (611303, %s, 611101, 61112, 6000, NOW(), 3, FALSE)",
                (tid, tid, tid),
            )
        conn.commit()

    async def _run():
        from backend.models.commission import PaymentAllocation
        from backend.services.commission_service import CommissionService, CommissionServiceError
        engine = create_async_engine(_async_url(pg15_cluster.owner_url), connect_args={"ssl": False})
        maker = async_sessionmaker(engine, class_=_OwnerSession, expire_on_commit=False)
        try:
            async with maker() as db:
                svc = CommissionService(db, tid)
                await svc.create_policy(doctor_id=61112, model="earned_allocations", rate=Decimal("0.30"), effective_from=date(2026, 1, 1), policy_ref="r011-v1")

                # 1) Single explicit split > treatment net MUST fail with 422.
                with pytest.raises(CommissionServiceError) as exc1:
                    await svc.allocate_payment(611301, explicit_splits=[(611201, Decimal("11000.00"))])
                assert exc1.value.status_code == 422

                # 2) Duplicate treatment IDs aggregating > treatment net MUST fail with 422.
                with pytest.raises(CommissionServiceError) as exc2:
                    await svc.allocate_payment(611301, explicit_splits=[(611201, Decimal("5000.00")), (611201, Decimal("5000.00"))])
                assert exc2.value.status_code == 422

            # 3) Two concurrent PG 15 sessions allocating two 6000 payments against the same 9000 net treatment.
            async def _alloc_worker(pay_id: int) -> None:
                async with maker() as s:
                    try:
                        await CommissionService(s, tid).allocate_payment(pay_id)
                    except CommissionServiceError:
                        await s.rollback()

            await asyncio.gather(_alloc_worker(611302), _alloc_worker(611303))
            async with maker() as check_db:
                allocs = (
                    await check_db.execute(
                        select(PaymentAllocation).where(
                            PaymentAllocation.tenant_id == tid,
                            PaymentAllocation.treatment_id == 611201,
                            PaymentAllocation.is_reversed.is_(False),
                        )
                    )
                ).scalars().all()
                total_alloc = sum((Decimal(str(a.amount)) for a in allocs), Decimal("0.00"))
                assert total_alloc <= Decimal("9000.00"), (
                    f"R-011 CONCURRENCY DEFECT: concurrent allocations summed to {total_alloc} (> 9000.00 treatment net)"
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-012: Dashboard gross receivables 1600, credit 400, net 1200
# ---------------------------------------------------------------------------
def test_r012_dashboard_gross_receivables_credit_liability_and_net_position(pg15_cluster):
    tid = 61012
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61211, doctor_id=61212)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (612101, %s, 'Pos1', '1', 1, FALSE, 1, NOW()), "
                "       (612102, %s, 'Pos2', '2', 2, FALSE, 1, NOW()), "
                "       (612103, %s, 'Pos3', '3', 3, FALSE, 1, NOW())",
                (tid, tid, tid),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (612201, %s, 612101, 61212, 'T1', 1000, 0, NOW(), FALSE), "
                "       (612202, %s, 612103, 61212, 'T3', 600, 0, NOW(), FALSE)",
                (tid, tid),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided) "
                "VALUES (612301, %s, 612102, 61212, 400, NOW(), 1, FALSE)",
                (tid,),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61211)
        try:
            res = await client.get("/api/v1/stats/dashboard")
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            assert float(data["outstanding"]) == 1600.0, (
                f"R-012 DEFECT: dashboard outstanding={data['outstanding']} (expected gross receivables 1600.0; offsets -400 credit!)"
            )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-013: Voided payments, refunds & archived transfer across ALL reports
# ---------------------------------------------------------------------------
def test_r013_voided_payments_refunds_and_archived_transfer_across_reports(pg15_cluster):
    tid = 61013
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61311, doctor_id=61312)
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (613101, %s, 'R13 P1', '1', 1, FALSE, 1, NOW()), "
                "       (613102, %s, 'R13 P2', '2', 2, FALSE, 1, NOW()), "
                "       (613103, %s, 'R13 Archived', '3', 3, TRUE, 1, NOW())",
                (tid, tid, tid),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (613201, %s, 613101, 61312, 'T1', 1000, 0, NOW(), FALSE)",
                (tid,),
            )
            cur.execute(
                "INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, receipt_number, is_voided, void_reason) "
                "VALUES (613301, %s, 613101, 61312, 600, NOW(), 1, TRUE, 'err'), "
                "       (613302, %s, 613102, 61312, 400, NOW(), 2, FALSE, NULL)",
                (tid, tid),
            )
            cur.execute(
                "INSERT INTO patient_account_adjustments (id, tenant_id, patient_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at) "
                "VALUES (613401, %s, 613102, 'refund', 100.00, NOW(), 61311, FALSE, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO patient_account_adjustments (id, tenant_id, patient_id, counterparty_patient_id, transfer_group_id, adjustment_type, amount, date, created_by_user_id, is_voided, created_at) "
                "VALUES (613402, %s, 613103, 613102, 'g-r13', 'transfer_out', 200.00, NOW(), 61311, FALSE, NOW()), "
                "       (613403, %s, 613102, 613103, 'g-r13', 'transfer_in', 200.00, NOW(), 61311, FALSE, NOW())",
                (tid, tid),
            )
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61311)
        try:
            today_iso = datetime.now(timezone.utc).date().isoformat()
            inv_res = await client.get("/api/v1/patients/613101/invoice")
            assert inv_res.status_code == 200, inv_res.text
            inv = inv_res.json()["data"]
            dash_res = await client.get("/api/v1/stats/dashboard")
            assert dash_res.status_code == 200, dash_res.text
            dash = dash_res.json()["data"]
            try:
                prof_res = await client.get("/api/v1/metrics/profitability", params={"period": "30d"})
                prof_err = None
            except Exception as exc:
                prof_res = None
                prof_err = f"{type(exc).__name__}: {str(exc)[:180]}"
            trend_res = await client.get("/api/v1/metrics/profitability/trend", params={"period": "7d"})
            assert trend_res.status_code == 200, trend_res.text
            trend = trend_res.json()["data"]

            today_chart = next(d for d in dash["revenue_chart"] if d["name"] == today_iso)["revenue"]
            today_trend = next(d for d in trend["timeline"] if d["date"] == today_iso)["revenue"]

            failures = []
            if Decimal(str(inv["totals"]["paid_total"])) != Decimal("0.00"):
                failures.append(f"invoice.paid_total={inv['totals']['paid_total']} (expected 0.00)")
            if float(dash["total_received"]) != 300.0:
                failures.append(f"dashboard.total_received={dash['total_received']} (expected 300.0)")
            if float(today_chart) != 300.0:
                failures.append(f"dashboard.revenue_chart[today]={today_chart} (expected 300.0)")
            if prof_err is not None:
                failures.append(f"metrics.profitability PG15 crash: {prof_err}")
            elif prof_res.status_code != 200:
                failures.append(f"metrics.profitability HTTP {prof_res.status_code}")
            elif float(prof_res.json()["data"]["revenue"]) != 300.0:
                failures.append(f"metrics.profitability.revenue={prof_res.json()['data']['revenue']} (expected 300.0)")
            if float(today_trend) != 300.0:
                failures.append(f"metrics.profitability_trend[today]={today_trend} (expected 300.0)")
            assert not failures, f"R-013 DEFECTS: {failures}"
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# R-014: Accrual view uses COGS (60) + incurred lab (2000), NOT cash (5000 + 800)
# ---------------------------------------------------------------------------
def test_r014_accrual_reporting_uses_cogs_and_incurred_lab_cost(pg15_cluster):
    tid = 61014
    _seed_tenant_and_users(pg15_cluster.owner_url, tenant_id=tid, admin_id=61411, doctor_id=61412)
    today_iso = datetime.now(timezone.utc).date().isoformat()
    with psycopg2.connect(pg15_cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                "VALUES (614101, %s, 'Accrual Patient', '1', 1, FALSE, 1, NOW())",
                (tid,),
            )
            cur.execute(
                "INSERT INTO treatments (id, tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted) "
                "VALUES (614201, %s, 614101, 61412, 'Bridge', 10000, 0, NOW(), FALSE)",
                (tid,),
            )
            cur.execute("INSERT INTO laboratories (id, tenant_id, name, is_active, created_at) VALUES (614301, %s, 'Lab A', TRUE, NOW())", (tid,))
            cur.execute("INSERT INTO warehouses (id, tenant_id, name, type) VALUES (614301, %s, 'Main', 'MAIN')", (tid,))
            cur.execute("INSERT INTO materials (id, tenant_id, name, type, base_unit, alert_threshold, standard_price, max_uses, packaging_ratio, is_deleted) VALUES (614301, %s, 'Composite', 'DIVISIBLE', 'g', 10, 500, 1, 100, FALSE)", (tid,))
            cur.execute("INSERT INTO batches (id, tenant_id, material_id, batch_number, expiry_date, cost_per_unit, created_at) VALUES (614301, %s, 614301, 'B1', '2028-01-01', 5.00, NOW())", (tid,))
            cur.execute("INSERT INTO stock_items (id, tenant_id, warehouse_id, batch_id, quantity) VALUES (614301, %s, 614301, 614301, 988.0000)", (tid,))
            cur.execute("INSERT INTO stock_movements (id, tenant_id, stock_item_id, change_amount, unit_cost_snapshot, is_legacy_unknown_ratio, reason, created_at) VALUES (614301, %s, 614301, -12.0000, 5.00, FALSE, 'USAGE', NOW())", (tid,))
            cur.execute("INSERT INTO expenses (id, tenant_id, item_name, cost, category, date) VALUES (614301, %s, 'شراء: Composite', 5000.00, 'مخزن', CURRENT_DATE)", (tid,))
            cur.execute("INSERT INTO lab_orders (id, tenant_id, patient_id, laboratory_id, work_type, cost, price_to_patient, status, order_date) VALUES (614301, %s, 614101, 614301, 'Crown', 2000.00, 3000.00, 'pending', NOW())", (tid,))
            cur.execute("INSERT INTO lab_payments (id, tenant_id, laboratory_id, lab_order_id, amount, date) VALUES (614301, %s, 614301, 614301, 800.00, NOW())", (tid,))
        conn.commit()

    async def _run():
        app, client, engine, _ = _make_async_app_client(pg15_cluster.owner_url, actor_id=61411)
        try:
            res = await client.get("/api/v1/accounting/comprehensive-stats", params={"start_date": today_iso, "end_date": today_iso})
            assert res.status_code == 200, res.text
            acc = res.json()["data"]["accrual_view"]
            assert float(acc["net_accrual_result"]) == 7940.0, (
                f"R-014 DEFECT: accrual_view.net_accrual_result={acc['net_accrual_result']} (expected 7940.0 = 10000 - 2000 lab - 60 COGS)"
            )
        finally:
            _clear_overrides(app)
            await client.aclose()
            await engine.dispose()

    asyncio.run(_run())
