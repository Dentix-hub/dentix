"""Real isolated PG 15 tests for PR-10 v2 contract enforcement (426) and reconnect replay (T-030, T-031)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from backend import models, schemas
from backend.routers import payments as payments_router
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _make_request(headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/payments",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
        "query_string": b"",
    }
    req = Request(scope)
    req.state.tenant_id = 100001
    return req


def _seed(conn, tenant_id: int = 100001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR10 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 3)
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
            VALUES (100101, %s, 'pr10_admin', 'Dr Admin', 'admin100@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO patients (id, tenant_id, name, clinic_file_number, version, is_deleted, created_at)
            VALUES (100201, %s, 'Patient V2', 301, 1, FALSE, NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
    conn.commit()


def test_pr10_t030_t031_v2_contract_426_and_reconnect_replay(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed(conn)

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=6, max_overflow=4)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            admin = SimpleNamespace(
                id=100101,
                tenant_id=100001,
                role="admin",
                username="pr10_admin",
                full_name="Dr Admin",
                patient_visibility_mode="all_assigned",
                can_view_other_doctors_history=True,
            )

            valid_payload = schemas.PaymentCreate(
                patient_id=100201,
                expected_clinic_file_number=301,
                amount=Decimal("250.00"),
                payment_method="cash",
            )
            unverified_payload = schemas.PaymentCreate(
                patient_id=100201,
                amount=Decimal("250.00"),
                payment_method="cash",
            )

            try:
                # 1. Legacy Flutter client with no version header -> 426
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc:
                        await payments_router.create_payment(
                            request=_make_request({}),
                            payment=unverified_payload,
                            db=s,
                            current_user=admin,
                        )
                    assert exc.value.status_code == 426
                    assert exc.value.detail["code"] == "client_upgrade_required"

                # 2. Legacy client sending v1 -> 426
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc:
                        await payments_router.create_payment(
                            request=_make_request({
                                "X-Client-Contract-Version": "1",
                                "Idempotency-Key": "legacy-v1-key-0001",
                            }),
                            payment=valid_payload,
                            db=s,
                            current_user=admin,
                        )
                    assert exc.value.status_code == 426

                # 3. Stale tab sending v2 header ALONE (no Idempotency-Key) -> 426
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc:
                        await payments_router.create_payment(
                            request=_make_request({"X-Client-Contract-Version": "2"}),
                            payment=valid_payload,
                            db=s,
                            current_user=admin,
                        )
                    assert exc.value.status_code == 426
                    assert exc.value.detail["reason"] == "missing_or_invalid_idempotency_key"

                # 4. v2 + Idempotency-Key WITHOUT expected_clinic_file_number -> 426
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc:
                        await payments_router.create_payment(
                            request=_make_request({
                                "X-Client-Contract-Version": "2",
                                "Idempotency-Key": "v2-no-identity-0001",
                            }),
                            payment=unverified_payload,
                            db=s,
                            current_user=admin,
                        )
                    assert exc.value.status_code == 426
                    assert exc.value.detail["reason"] == "missing_expected_patient_identity"

                # Verify ZERO mutations after all 426 rejections
                async with session_factory() as s:
                    count_after_426 = (
                        await s.execute(select(func.count(models.Payment.id)).where(models.Payment.tenant_id == 100001))
                    ).scalar_one()
                    assert count_after_426 == 0

                # 5. Stale restore epoch (2 != current 3) -> 409, zero mutations
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc:
                        await payments_router.create_payment(
                            request=_make_request({
                                "X-Client-Contract-Version": "2",
                                "Idempotency-Key": "v2-stale-epoch-0001",
                                "X-Tenant-Restore-Epoch": "2",
                            }),
                            payment=valid_payload,
                            db=s,
                            current_user=admin,
                        )
                    assert exc.value.status_code == 409
                    assert exc.value.detail["code"] == "restore_epoch_mismatch"

                # 6. T-030: Full v2 commit + simulated lost response + reconnect replay -> 1 receipt
                headers_ok = {
                    "X-Client-Contract-Version": "2",
                    "Idempotency-Key": "v2-reconnect-key-0001",
                    "X-Tenant-Restore-Epoch": "3",
                }
                async with session_factory() as s:
                    first = await payments_router.create_payment(
                        request=_make_request(headers_ok),
                        payment=valid_payload,
                        db=s,
                        current_user=admin,
                    )
                async with session_factory() as s:
                    replay = await payments_router.create_payment(
                        request=_make_request(headers_ok),
                        payment=valid_payload,
                        db=s,
                        current_user=admin,
                    )

                assert first["data"].id == replay["data"].id
                assert first["data"].receipt_number == replay["data"].receipt_number

                async with session_factory() as s:
                    total_rows = (
                        await s.execute(select(func.count(models.Payment.id)).where(models.Payment.tenant_id == 100001))
                    ).scalar_one()
                    assert total_rows == 1
            finally:
                await engine.dispose()

        asyncio.run(_run())
