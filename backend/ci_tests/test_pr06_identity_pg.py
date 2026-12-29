"""Real isolated PG 15 tests for PR-06 canonical patient identity & masked lookup (T-017..T-019)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import psycopg2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import schemas
from backend.services.billing_service import BillingService
from backend.services.patient_account_adjustment_service import PatientAccountAdjustmentService
from backend.services.patient_identity_service import (
    UNASSIGNED_FILE_NUMBER,
    PatientIdentityMismatchError,
    mask_phone_minimum,
    resolve_patient_by_file_number,
    verify_patient_identity,
)
from backend.services.patient_search_service import PatientSearchService
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_tenant_and_admin(conn, tenant_id: int, user_id: int, username: str) -> None:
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
            (tenant_id, f"PR06 Clinic {tenant_id}"),
        )
        cur.execute(
            """
            INSERT INTO users (
                id, tenant_id, username, full_name, email, hashed_password, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            )
            VALUES (%s, %s, %s, %s, %s, 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (user_id, tenant_id, username, f"Dr {username}", f"{username}@example.invalid"),
        )
    conn.commit()


def test_pr06_t017_t018_t019_identity_transfer_and_masked_finance_lookup():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, 96001, 96101, "pr06_admin_1")
            _seed_tenant_and_admin(conn, 96002, 96102, "pr06_admin_2")
            with conn.cursor() as cur:
                # T-017 collision fixture: A id=200 file=198, B id=202 file=200.
                # T-018 unassigned fixture: C id=205 file=NULL.
                # T-019 cross-tenant identical file fixture: D in tenant 96002 file=200.
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, medical_history, clinic_file_number, is_deleted, created_at)
                    VALUES
                        (200, 96001, 'Patient A', '01011112222', 'Sensitive Allergy A', 198, FALSE, NOW()),
                        (202, 96001, 'Patient B', '01033334444', 'Sensitive Allergy B', 200, FALSE, NOW()),
                        (205, 96001, 'Patient C Unassigned', '01055556666', 'Secret C', NULL, FALSE, NOW()),
                        (96200, 96002, 'Other Clinic Patient', '01099998888', 'Cross Tenant Secret', 200, FALSE, NOW())
                    """
                )
                # Both A and B owe 500.00.
                cur.execute(
                    """
                    INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
                    VALUES
                        (96001, 200, 96101, 'Filling', 500.00, 0.00, %s, 'Completed', FALSE),
                        (96001, 202, 96101, 'Filling', 500.00, 0.00, %s, 'Completed', FALSE)
                    """,
                    (now_naive, now_naive),
                )
            conn.commit()

        async def _verify():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    # T-017: resolving file 200 (ASCII / Arabic / Persian) returns B (id=202), NEVER A (id=200).
                    for raw_q in (200, "200", "٢٠٠", "۲۰۰"):
                        resolved = await resolve_patient_by_file_number(db, 96001, raw_q)
                        assert resolved is not None and resolved.id == 202

                    # Wrong expectation on A (id=200 claiming file=200) must be rejected.
                    billing = BillingService(db, 96001)
                    billing.ensure_commercial_writes_enabled = _noop_async
                    with pytest.raises(PatientIdentityMismatchError):
                        await billing.create_payment(
                            schemas.PaymentCreate(
                                patient_id=200,
                                expected_clinic_file_number=200,
                                amount=Decimal("50.00"),
                            ),
                            doctor_id=96101,
                        )

                    # Correct payment of 50.00 on B (id=202, file=200) succeeds.
                    pay_b = await billing.create_payment(
                        schemas.PaymentCreate(
                            patient_id=202,
                            expected_clinic_file_number="٢٠٠",
                            amount=Decimal("50.00"),
                        ),
                        doctor_id=96101,
                    )
                    assert pay_b.patient_id == 202
                    with psycopg2.connect(cluster.owner_url) as verify, verify.cursor() as cur:
                        cur.execute(
                            """
                            SELECT t.patient_id, t.cost - t.discount - COALESCE((
                                SELECT SUM(p.amount) FROM payments p
                                WHERE p.tenant_id = t.tenant_id AND p.patient_id = t.patient_id
                            ), 0)
                            FROM treatments t WHERE t.tenant_id = 96001 ORDER BY t.patient_id
                            """
                        )
                        assert cur.fetchall() == [(200, Decimal("500")), (202, Decimal("450"))]

                    # Seed T-018 through the real service only after checking T-017.
                    await billing.create_payment(
                        schemas.PaymentCreate(
                            patient_id=200, expected_clinic_file_number=198, amount=Decimal("100.00")
                        ),
                        doctor_id=96101,
                    )

                    # T-018: verify unassigned explicitly succeeds only when NULL; wrong file rejected.
                    p_c = await verify_patient_identity(
                        db, 96001, 205, expected_clinic_file_number=UNASSIGNED_FILE_NUMBER
                    )
                    assert p_c.id == 205
                    with pytest.raises(PatientIdentityMismatchError):
                        await verify_patient_identity(
                            db, 96001, 205, expected_clinic_file_number=205
                        )
                    adj_svc = PatientAccountAdjustmentService(db, 96001)
                    adj_svc._ensure_commercial_writes = _noop_async
                    admin_user = SimpleNamespace(id=96101, tenant_id=96001, role="admin", can_view_other_doctors_history=True)
                    with pytest.raises(PatientIdentityMismatchError):
                        await adj_svc.create_credit_transfer(
                            schemas.PatientCreditTransferCreate(
                                source_patient_id=200,
                                source_expected_clinic_file_number=198,
                                destination_patient_id=205,
                                destination_expected_clinic_file_number=205,
                                amount=Decimal("25.00"),
                            ),
                            admin_user,
                        )
                    legs = await adj_svc.create_credit_transfer(
                        schemas.PatientCreditTransferCreate(
                            source_patient_id=200,
                            source_expected_clinic_file_number=198,
                            destination_patient_id=205,
                            destination_expected_clinic_file_number=UNASSIGNED_FILE_NUMBER,
                            amount=Decimal("25.00"),
                        ),
                        admin_user,
                    )
                    assert len(legs) == 2

                    # T-019: finance-only lookup returns visible tenant only, masked phone, ZERO clinical fields.
                    finance_user = SimpleNamespace(
                        id=96199,
                        tenant_id=96001,
                        role="receptionist",
                        patient_visibility_mode="all_assigned",
                        can_view_other_doctors_history=False,
                    )
                    search_svc = PatientSearchService(db, 96001, finance_user)
                    found = await search_svc.finance_lookup(q="٢٠٠", limit=10)
                    assert len(found) == 1
                    row = found[0]
                    assert row["id"] == 202
                    assert row["clinic_file_number"] == 200
                    assert row["phone_masked"] == mask_phone_minimum("01033334444")
                    for forbidden in ("medical_history", "medical_alert", "notes", "email", "address", "phone"):
                        assert forbidden not in row
            finally:
                await engine.dispose()

        asyncio.run(_verify())

        # Independent second connection: A owes 500 - 100 + 25 = 425 (only original 100 payment),
        # B owes 500 - 50 = 450.
        with psycopg2.connect(cluster.owner_url) as check_conn:
            with check_conn.cursor() as cur:
                cur.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE patient_id = 200")
                assert cur.fetchone()[0] == Decimal("100.00")
                cur.execute("SELECT COALESCE(SUM(amount), 0) FROM payments WHERE patient_id = 202")
                assert cur.fetchone()[0] == Decimal("50.00")
                cur.execute("SELECT COUNT(*) FROM patient_account_adjustments WHERE tenant_id = 96001")
                assert cur.fetchone()[0] == 2


async def _noop_async(*args, **kwargs):
    return None
