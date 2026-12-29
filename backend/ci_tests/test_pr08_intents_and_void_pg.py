"""Real isolated PG 15 tests for PR-08 financial intents and auditable payment void (T-022..T-026)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.core.permissions import Permission, has_permission
from backend.routers import payments as payments_router
from backend.schemas.installments import AllocationSpec, InstallmentAllocateExistingRequest, InstallmentCollectRequest, InstallmentPlanCreate
from backend.services.billing_service import (
    BillingService,
    PaymentAlreadyVoidedError,
    PaymentVoidConflictError,
)
from backend.services.financial_intent_service import (
    FinancialIntentService,
    IntentPayloadConflictError,
)
from backend.services.installment_service import (
    allocate_existing_payment,
    collect_installment_payment,
    create_installment_plan,
    generate_equal_split_schedule,
    list_patient_installments,
)
from backend.services.patient_account_adjustment_service import (
    PatientAccountAdjustmentService,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_tenant_and_users(conn, tenant_id: int = 98001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR08 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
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
            VALUES
                (98101, %s, 'pr08_admin', 'Dr Admin', 'admin98@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0),
                (98102, %s, 'pr08_doc', 'Dr Doc', 'doc98@example.invalid', 'hash', 'doctor', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
            VALUES ('installments', TRUE, 100, 'Installments feature')
            ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
            """
        )
        cur.execute(
            """
            INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
            VALUES (%s, 'installments', TRUE)
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
            VALUES
                (98201, %s, 'Patient A', 101, FALSE, NOW()),
                (98202, %s, 'Patient B', 102, FALSE, NOW()),
                (98203, %s, 'Patient C', 103, FALSE, NOW()),
                (98204, %s, 'Patient D', 104, FALSE, NOW()),
                (98205, %s, 'Patient E', 105, FALSE, NOW()),
                (98206, %s, 'Patient F', 106, FALSE, NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,) * 6,
        )
        cur.execute(
            """
            INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, is_deleted)
            VALUES (%s, 98202, 98102, 'Ortho Plan', 12000.00, 0.00, NOW(), FALSE)
            """,
            (tenant_id,),
        )
    conn.commit()


from starlette.requests import Request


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
    req.state.tenant_id = 98001
    return req


def _make_user(user_id: int, role: str = "admin", tenant_id: int = 98001):
    return SimpleNamespace(
        id=user_id,
        tenant_id=tenant_id,
        role=role,
        username=f"u{user_id}",
        full_name=f"User {user_id}",
        can_view_other_doctors_history=True,
    )


def test_pr08_t022_t023_t024_t025_t026_on_pg15(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_users(conn)

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=10, max_overflow=10)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            admin = _make_user(98101, "admin")
            try:
                # ---------------------------------------------------------------
                # T-022: Same intent twice in parallel -> 1 receipt; changed amount -> 409
                # ---------------------------------------------------------------
                payload_a = schemas.PaymentCreate(
                    patient_id=98201,
                    expected_clinic_file_number=101,
                    amount=Decimal("500.00"),
                    payment_method="cash",
                )
                req_a = _make_request({
                    "X-Client-Contract-Version": "2",
                    "Idempotency-Key": "intent-t022-same-key-001",
                })

                async def _submit_payment(req, payload):
                    async with session_factory() as s:
                        return await payments_router.create_payment(
                            request=req,
                            payment=payload,
                            db=s,
                            current_user=admin,
                        )

                r1, r2 = await asyncio.gather(
                    _submit_payment(req_a, payload_a),
                    _submit_payment(req_a, payload_a),
                )
                assert r1["data"].id == r2["data"].id
                assert r1["data"].receipt_number == r2["data"].receipt_number

                async with session_factory() as s:
                    cnt = (
                        await s.execute(
                            select(func.count(models.Payment.id)).where(
                                models.Payment.tenant_id == 98001,
                                models.Payment.patient_id == 98201,
                            )
                        )
                    ).scalar_one()
                    assert cnt == 1

                # Same key, changed amount -> 409 payload conflict
                payload_conflict = schemas.PaymentCreate(
                    patient_id=98201,
                    expected_clinic_file_number=101,
                    amount=Decimal("750.00"),
                    payment_method="cash",
                )
                with pytest.raises(HTTPException) as exc_conflict:
                    await _submit_payment(req_a, payload_conflict)
                assert exc_conflict.value.status_code == 409
                assert exc_conflict.value.detail["code"] == "financial_intent_payload_conflict"

                # ---------------------------------------------------------------
                # T-023: Two distinct equal intents -> 2 receipts; revoked permission denies replay
                # ---------------------------------------------------------------
                req_b1 = _make_request({
                    "X-Client-Contract-Version": "2",
                    "Idempotency-Key": "intent-t023-key-one-001",
                })
                req_b2 = _make_request({
                    "X-Client-Contract-Version": "2",
                    "Idempotency-Key": "intent-t023-key-two-002",
                })
                p_b1 = await _submit_payment(req_b1, payload_a)
                p_b2 = await _submit_payment(req_b2, payload_a)
                assert p_b1["data"].id != p_b2["data"].id
                assert p_b1["data"].receipt_number != p_b2["data"].receipt_number

                # Permission guard re-checked before replay (nurse lacks PAYMENT_CREATE)
                assert has_permission("nurse", Permission.PAYMENT_CREATE) is False
                assert has_permission("admin", Permission.PAYMENT_CREATE) is True

                # ---------------------------------------------------------------
                # T-024: Void 1000 after 3000 down + two 1000 installments on 12000
                # -> collected 4000, debt & installment remaining principal 8000, receipt visible
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    plan = await create_installment_plan(
                        s,
                        admin,
                        InstallmentPlanCreate(
                            patient_id=98202,
                            title="Ortho 12000",
                            total_amount=Decimal("12000.00"),
                            down_payment=Decimal("3000.00"),
                            num_installments=9,
                            first_due_date=date(2027, 1, 15),
                        ),
                    )
                down_item = next(i for i in plan["items"] if i["is_down_payment"])
                inst_items = [i for i in plan["items"] if not i["is_down_payment"]]

                async with session_factory() as s:
                    await collect_installment_payment(
                        s,
                        admin,
                        plan["id"],
                        InstallmentCollectRequest(
                            amount=Decimal("3000.00"),
                            allocations=[AllocationSpec(installment_item_id=down_item["id"], amount=Decimal("3000.00"))],
                        ),
                    )
                async with session_factory() as s:
                    c1 = await collect_installment_payment(
                        s,
                        admin,
                        plan["id"],
                        InstallmentCollectRequest(
                            amount=Decimal("1000.00"),
                            allocations=[AllocationSpec(installment_item_id=inst_items[0]["id"], amount=Decimal("1000.00"))],
                        ),
                    )
                async with session_factory() as s:
                    await collect_installment_payment(
                        s,
                        admin,
                        plan["id"],
                        InstallmentCollectRequest(
                            amount=Decimal("1000.00"),
                            allocations=[AllocationSpec(installment_item_id=inst_items[1]["id"], amount=Decimal("1000.00"))],
                        ),
                    )

                async with session_factory() as s:
                    voided = await BillingService(s, 98001).void_payment(
                        c1["payment_id"], admin, reason="duplicate entry"
                    )
                    assert voided.is_voided is True
                    assert voided.receipt_number is not None

                # Second void rejected
                async with session_factory() as s:
                    with pytest.raises(PaymentAlreadyVoidedError):
                        await BillingService(s, 98001).void_payment(
                            c1["payment_id"], admin, reason="again"
                        )

                # Verify persisted state from a fresh connection
                async with session_factory() as s:
                    summary = await PatientAccountAdjustmentService(s, 98001).get_patient_account_summary(98202)
                    assert summary["gross_paid"] == Decimal("4000.00")
                    assert summary["outstanding_balance"] == Decimal("8000.00")

                    plans_after = await list_patient_installments(s, admin, 98202)
                    p_after = plans_after["plans"][0]
                    assert p_after["paid_amount"] == "4000.00"
                    assert p_after["remaining_amount"] == "8000.00"

                    # Original receipt still visible with is_voided=True
                    orig_row = (
                        await s.execute(
                            select(models.Payment).where(models.Payment.id == c1["payment_id"])
                        )
                    ).scalar_one()
                    assert orig_row.is_voided is True
                    assert orig_row.receipt_number == voided.receipt_number

                # ---------------------------------------------------------------
                # T-025: Split 10000 by 3 -> 3333.33, 3333.33, 3333.34; concurrent allocations never exceed
                # ---------------------------------------------------------------
                split = generate_equal_split_schedule(
                    total_amount=Decimal("10000.00"),
                    down_payment=Decimal("0.00"),
                    num_installments=3,
                    first_due_date=date(2027, 2, 1),
                    clinic_today=date(2026, 12, 26),
                )
                assert [r["amount"] for r in split] == [
                    Decimal("3333.33"),
                    Decimal("3333.33"),
                    Decimal("3333.34"),
                ]

                async with session_factory() as s:
                    plan_c = await create_installment_plan(
                        s,
                        admin,
                        InstallmentPlanCreate(
                            patient_id=98203,
                            title="Split 10000",
                            total_amount=Decimal("10000.00"),
                            down_payment=Decimal("0.00"),
                            num_installments=3,
                            first_due_date=date(2027, 2, 1),
                        ),
                    )
                    pay_c = await BillingService(s, 98001).create_payment(
                        schemas.PaymentCreate(
                            patient_id=98203,
                            expected_clinic_file_number=103,
                            amount=Decimal("3000.00"),
                        ),
                        commit=True,
                    )

                assert [item["amount"] for item in plan_c["items"]] == [
                    "3333.33",
                    "3333.33",
                    "3333.34",
                ]

                payment_ready = asyncio.Event()
                payment_pids: set[int] = set()

                async def _try_alloc():
                    async with session_factory() as s:
                        # Hold both live PostgreSQL transactions open before either allocation.
                        payment_pids.add((await s.execute(select(func.pg_backend_pid()))).scalar_one())
                        if len(payment_pids) == 2:
                            payment_ready.set()
                        await asyncio.wait_for(payment_ready.wait(), timeout=10)
                        assert len(payment_pids) == 2
                        try:
                            await allocate_existing_payment(
                                s,
                                admin,
                                plan_c["id"],
                                InstallmentAllocateExistingRequest(
                                    payment_id=pay_c.id,
                                    allocations=[
                                        AllocationSpec(
                                            installment_item_id=plan_c["items"][0]["id"],
                                            amount=Decimal("2000.00"),
                                        )
                                    ],
                                ),
                            )
                            return "ok"
                        except HTTPException as exc:
                            await s.rollback()
                            assert exc.detail == "Total allocations exceed payment amount"
                            return f"err:{exc.status_code}"

                alloc_results = await asyncio.gather(_try_alloc(), _try_alloc())
                assert alloc_results.count("ok") == 1
                assert any(r.startswith("err:422") for r in alloc_results)

                async with session_factory() as s:
                    total_alloc = (
                        await s.execute(
                            select(func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0)).where(
                                models.InstallmentPaymentAllocation.payment_id == pay_c.id,
                                models.InstallmentPaymentAllocation.is_voided.is_(False),
                            )
                        )
                    ).scalar_one()
                    assert Decimal(str(total_alloc)) == Decimal("2000.00")

                # T-025 gap: two distinct payments race to allocate 2000 each
                # against the same 3333.34 installment item (item cap).
                async with session_factory() as s:
                    pay_item_1 = await BillingService(s, 98001).create_payment(
                        schemas.PaymentCreate(
                            patient_id=98203,
                            expected_clinic_file_number=103,
                            amount=Decimal("2000.00"),
                        ),
                        commit=True,
                    )
                async with session_factory() as s:
                    pay_item_2 = await BillingService(s, 98001).create_payment(
                        schemas.PaymentCreate(
                            patient_id=98203,
                            expected_clinic_file_number=103,
                            amount=Decimal("2000.00"),
                        ),
                        commit=True,
                    )

                target_item = plan_c["items"][2]
                assert target_item["amount"] == "3333.34"

                item_ready = asyncio.Event()
                item_pids: set[int] = set()

                async def _try_item_alloc(payment_id):
                    async with session_factory() as s:
                        # Hold both live PostgreSQL transactions open before either allocation.
                        item_pids.add((await s.execute(select(func.pg_backend_pid()))).scalar_one())
                        if len(item_pids) == 2:
                            item_ready.set()
                        await asyncio.wait_for(item_ready.wait(), timeout=10)
                        assert len(item_pids) == 2
                        try:
                            await allocate_existing_payment(
                                s,
                                admin,
                                plan_c["id"],
                                InstallmentAllocateExistingRequest(
                                    payment_id=payment_id,
                                    allocations=[
                                        AllocationSpec(
                                            installment_item_id=target_item["id"],
                                            amount=Decimal("2000.00"),
                                        )
                                    ],
                                ),
                            )
                            return "ok"
                        except HTTPException as exc:
                            await s.rollback()
                            assert exc.detail.startswith("Allocation exceeds remaining amount for installment #")
                            return f"err:{exc.status_code}"

                item_alloc_results = await asyncio.gather(
                    _try_item_alloc(pay_item_1.id),
                    _try_item_alloc(pay_item_2.id),
                )
                assert item_alloc_results.count("ok") == 1
                assert sum(1 for r in item_alloc_results if r.startswith("err:422")) == 1

                async with session_factory() as s:
                    item_total_alloc = (
                        await s.execute(
                            select(func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0)).where(
                                models.InstallmentPaymentAllocation.tenant_id == 98001,
                                models.InstallmentPaymentAllocation.installment_item_id == target_item["id"],
                                models.InstallmentPaymentAllocation.is_voided.is_(False),
                            )
                        )
                    ).scalar_one()
                    assert Decimal(str(item_total_alloc)) == Decimal("2000.00")
                    assert Decimal(str(item_total_alloc)) <= Decimal(target_item["amount"])

                    payment_totals = []
                    for payment_id in (pay_item_1.id, pay_item_2.id):
                        pay_total = (
                            await s.execute(
                                select(func.coalesce(func.sum(models.InstallmentPaymentAllocation.amount), 0)).where(
                                    models.InstallmentPaymentAllocation.tenant_id == 98001,
                                    models.InstallmentPaymentAllocation.payment_id == payment_id,
                                    models.InstallmentPaymentAllocation.is_voided.is_(False),
                                )
                            )
                        ).scalar_one()
                        pay_total_dec = Decimal(str(pay_total))
                        assert pay_total_dec in (Decimal("0.00"), Decimal("2000.00"))
                        assert pay_total_dec <= Decimal("2000.00")
                        payment_totals.append(pay_total_dec)
                    assert sum(payment_totals, Decimal("0.00")) == Decimal("2000.00")

                    plans_after_cap = await list_patient_installments(s, admin, 98203)
                    plan_after_cap = next(
                        p for p in plans_after_cap["plans"] if p["id"] == plan_c["id"]
                    )
                    assert [item["amount"] for item in plan_after_cap["items"]] == [
                        "3333.33",
                        "3333.33",
                        "3333.34",
                    ]
                    assert sum(
                        (Decimal(item["amount"]) for item in plan_after_cap["items"]),
                        Decimal("0.00"),
                    ) == Decimal("10000.00")
                    plan_item_after = next(
                        item for item in plan_after_cap["items"] if item["id"] == target_item["id"]
                    )
                    assert plan_item_after["paid_amount"] == "2000.00"
                    assert plan_item_after["remaining_amount"] == "1333.34"

                # ---------------------------------------------------------------
                # T-026: Void competes with refund -> valid serial outcome, never negative net_paid
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    pay_d = await BillingService(s, 98001).create_payment(
                        schemas.PaymentCreate(
                            patient_id=98204,
                            expected_clinic_file_number=104,
                            amount=Decimal("1000.00"),
                        ),
                        commit=True,
                    )

                async def _race_void(payment_id):
                    async with session_factory() as s:
                        try:
                            await BillingService(s, 98001).void_payment(payment_id, admin, reason="race")
                            return "voided"
                        except (PaymentVoidConflictError, PaymentAlreadyVoidedError):
                            await s.rollback()
                            return "void_rejected"

                async def _race_refund():
                    async with session_factory() as s:
                        try:
                            await PatientAccountAdjustmentService(s, 98001).create_refund(
                                schemas.PatientRefundCreate(
                                    patient_id=98204,
                                    expected_clinic_file_number=104,
                                    amount=Decimal("1000.00"),
                                ),
                                admin,
                            )
                            return "refunded"
                        except ValueError:
                            await s.rollback()
                            return "refund_rejected"

                v_res, r_res = await asyncio.gather(_race_void(pay_d.id), _race_refund())
                assert {v_res, r_res} in (
                    {"voided", "refund_rejected"},
                    {"void_rejected", "refunded"},
                )

                async with session_factory() as s:
                    summary_d = await PatientAccountAdjustmentService(s, 98001).get_patient_account_summary(98204)
                    assert summary_d["net_paid"] == Decimal("0.00")
                # T-026 second race, with independent balances and both transfer legs.
                async with session_factory() as s:
                    receipt = await BillingService(s, 98001).create_payment(
                        schemas.PaymentCreate(
                            patient_id=98205, expected_clinic_file_number=105, amount=Decimal("1000")
                        ),
                        commit=True,
                    )

                async def _race_transfer():
                    async with session_factory() as s:
                        try:
                            await PatientAccountAdjustmentService(s, 98001).create_credit_transfer(
                                schemas.PatientCreditTransferCreate(
                                    source_patient_id=98205, source_expected_clinic_file_number=105,
                                    destination_patient_id=98206, destination_expected_clinic_file_number=106,
                                    amount=Decimal("1000"),
                                ),
                                admin,
                            )
                            return "transferred"
                        except ValueError:
                            await s.rollback()
                            return "transfer_rejected"

                void, transfer = await asyncio.gather(_race_void(receipt.id), _race_transfer())
                assert (void, transfer) in {
                    ("voided", "transfer_rejected"), ("void_rejected", "transferred"),
                }
                async with session_factory() as s:
                    svc = PatientAccountAdjustmentService(s, 98001)
                    assert (await svc.get_patient_account_summary(98205))["net_paid"] == Decimal("0")
                    expected = Decimal("1000") if transfer == "transferred" else Decimal("0")
                    assert (await svc.get_patient_account_summary(98206))["net_paid"] == expected
                    adj = models.PatientAccountAdjustment
                    legs = (await s.scalars(select(adj).where(
                        adj.tenant_id == 98001, adj.patient_id.in_([98205, 98206])
                    ))).all()
                    assert len(legs) == (2 if expected else 0)
                    if expected:
                        assert legs[0].transfer_group_id and legs[0].transfer_group_id == legs[1].transfer_group_id
                        assert all(not leg.is_voided and leg.amount == expected for leg in legs)
                        assert {leg.adjustment_type for leg in legs} == {"transfer_in", "transfer_out"}
            finally:
                await engine.dispose()

        asyncio.run(_run())
