"""PR-20 PG 15 integration tests: commercial plan revisions, trial/paid grace, renewal replay, over-limit downgrade, fake AI Arabic draft workflow, and quota math (T-065..T-067)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from backend import models, schemas
from backend.core.commercial_registry import LAUNCH_PLAN_SPECS
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.services.ai_gateway_workflow import (
    AIDraftWorkflowService,
    FakeAIGateway,
    PreReservationDeniedError,
)
from backend.services.ai_quota_service import AIQuotaService
from backend.services.entitlement_service import EntitlementService
from backend.services.subscription_assignment_service import assign_plan
from backend.services.subscription_service import SubscriptionService
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(url: str) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch, policy_revision,
                    subscription_end_date, grace_period_until
                ) VALUES
                    (20001, 'PR20 Trial Expired', 'trial', 'professional', TRUE, %s, 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0, 1, %s, %s),
                    (20002, 'PR20 Paid Clinic', 'active', 'essential', TRUE, %s, 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0, 1, %s, %s),
                    (20003, 'PR20 AI Clinic', 'active', 'business', TRUE, %s, 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0, 1, %s, NULL)
                """,
                (
                    now - timedelta(days=20), now - timedelta(days=1), now + timedelta(days=5),
                    now - timedelta(days=40), now + timedelta(days=10), now + timedelta(days=15),
                    now - timedelta(days=10), now + timedelta(days=30),
                ),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES
                    (20101, 20002, 'pr20_owner', 'owner20@example.invalid', 'hash', 'Owner 20', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                    (20102, 20002, 'pr20_doc2', 'doc2_20@example.invalid', 'hash', 'Doc 2', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                    (20103, 20002, 'pr20_doc3', 'doc3_20@example.invalid', 'hash', 'Doc 3', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                    (20201, 20003, 'pr20_ai_user', 'ai20@example.invalid', 'hash', 'AI User', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                """
            )
            cur.execute(
                """
                INSERT INTO patients (
                    id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                    is_deleted, version, created_at
                ) VALUES
                    (20301, 20003, 'Patient A 100', '+201000000100', 100, 20201, FALSE, 1, NOW()),
                    (20302, 20003, 'Patient B 200', '+201000000200', 200, 20201, FALSE, 1, NOW())
                """
            )
            for tbl in (
                "subscription_plans", "subscription_payments", "subscription_renewal_requests",
                "payments", "financial_intents", "audit_logs", "ai_quota_windows",
            ):
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), 20500, true)")
        conn.commit()


def test_pr20_subscriptions_ai_workflow_and_quota_math_pg15(monkeypatch) -> None:
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        _seed(cluster.owner_url)
        sync_engine = create_engine(cluster.owner_url, pool_pre_ping=True)
        SyncMaker = sessionmaker(bind=sync_engine, autoflush=False, autocommit=False)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            now_utc = datetime.now(timezone.utc)
            try:
                async with maker() as db:
                    # ---- T-065a: Verify owner-approved launch tiers (200/400/1000, 2/5/15 seats, 2/10/30 AI, unlimited patients) ----
                    assert LAUNCH_PLAN_SPECS["essential"].price_egp == Decimal("200.00")
                    assert LAUNCH_PLAN_SPECS["essential"].max_active_users == 2
                    assert LAUNCH_PLAN_SPECS["essential"].ai_daily_limit == 2
                    assert LAUNCH_PLAN_SPECS["professional"].price_egp == Decimal("400.00")
                    assert LAUNCH_PLAN_SPECS["professional"].max_active_users == 5
                    assert LAUNCH_PLAN_SPECS["professional"].ai_daily_limit == 10
                    assert LAUNCH_PLAN_SPECS["business"].price_egp == Decimal("1000.00")
                    assert LAUNCH_PLAN_SPECS["business"].max_active_users == 15
                    assert LAUNCH_PLAN_SPECS["business"].ai_daily_limit == 30
                    assert len(LAUNCH_PLAN_SPECS["essential"].enabled_capabilities) == 7
                    assert (
                        LAUNCH_PLAN_SPECS["essential"].enabled_capabilities
                        == LAUNCH_PLAN_SPECS["professional"].enabled_capabilities
                        == LAUNCH_PLAN_SPECS["business"].enabled_capabilities
                    )

                    await SubscriptionService.seed_launch_catalog(db)
                    plans = {p.name: p for p in await SubscriptionService.get_all_plans(db)}
                    assert plans["essential"].max_patients is None
                    assert plans["professional"].max_patients is None
                    assert plans["business"].max_patients is None

                    # ---- T-065b: Trial expiry MUST NOT receive unpaid grace; historical reads retained ----
                    trial_tenant = await db.get(models.Tenant, 20001)
                    trial_tenant.plan_id = plans["professional"].id
                    await db.commit()
                    await db.refresh(trial_tenant, attribute_names=["subscription_plan"])
                    trial_eval = EntitlementService.evaluate_tenant_entitlements(
                        trial_tenant, now=now_utc, override_mode="enforce"
                    )
                    assert trial_eval.status == "expired_read_only"
                    assert trial_eval.can_read_clinical is True
                    assert trial_eval.can_write_clinical is False

                    # Paid tenant expired with future grace_period_until MUST enter `grace`
                    paid_tenant = await db.get(models.Tenant, 20002)
                    paid_tenant.plan_id = plans["essential"].id
                    paid_tenant.subscription_end_date = (now_utc - timedelta(days=1)).replace(tzinfo=None)
                    paid_tenant.grace_period_until = (now_utc + timedelta(days=5)).replace(tzinfo=None)
                    await db.commit()
                    await db.refresh(paid_tenant, attribute_names=["subscription_plan"])
                    paid_grace_eval = EntitlementService.evaluate_tenant_entitlements(
                        paid_tenant, now=now_utc, override_mode="enforce"
                    )
                    assert paid_grace_eval.status == "grace"
                    assert paid_grace_eval.can_read_clinical is True

                    # ---- T-065c: Upgrade pins plan revision; policy edit does NOT silently alter tenant pinned revision ----
                    owner = await db.get(models.User, 20101)
                    await assign_plan(db, 20002, plans["professional"].id, owner)
                    await db.refresh(paid_tenant)
                    initial_rev = paid_tenant.policy_revision
                    assert initial_rev == plans["professional"].policy_revision

                    updated_pro = await SubscriptionService.update_plan(
                        db,
                        plans["professional"].id,
                        schemas.SubscriptionPlanUpdate(
                            ai_daily_limit=12, expected_revision=initial_rev, reason="Test policy bump"
                        ),
                        admin_user=owner,
                    )
                    assert updated_pro.policy_revision == initial_rev + 1
                    # Stale expected_revision MUST return 409.
                    with pytest.raises(HTTPException) as exc_rev:
                        await SubscriptionService.update_plan(
                            db,
                            plans["professional"].id,
                            schemas.SubscriptionPlanUpdate(
                                ai_daily_limit=14, expected_revision=initial_rev, reason="Stale"
                            ),
                            admin_user=owner,
                        )
                    assert exc_rev.value.status_code == 409

                    details = await SubscriptionService.get_subscription_details(db, 20002)
                    assert details["pinned_policy_revision"] == initial_rev
                    assert details["current_plan_revision"] == initial_rev + 1

                    # ---- T-065d: Renewal replay executes once & adopts new plan revision ----
                    pay_payload = schemas.SubscriptionPaymentCreate(
                        tenant_id=20002,
                        plan_id=plans["professional"].id,
                        amount=Decimal("400.00"),
                        payment_method="card",
                        idempotency_key="renew-key-pr20-001",
                    )
                    p1 = await SubscriptionService.record_payment(db, pay_payload, owner.username)
                    p2 = await SubscriptionService.record_payment(db, pay_payload, owner.username)
                    assert p1.id == p2.id
                    pay_count = (
                        await db.execute(
                            select(func.count(models.SubscriptionPayment.id)).where(
                                models.SubscriptionPayment.tenant_id == 20002
                            )
                        )
                    ).scalar_one()
                    assert pay_count == 1
                    await db.refresh(paid_tenant)
                    assert paid_tenant.policy_revision == initial_rev + 1

                    # ---- T-065e: Over-limit downgrade rejected while 3 active users exist; allowed after deactivation ----
                    paid_tenant.subscription_end_date = (now_utc - timedelta(days=1)).replace(tzinfo=None)
                    await db.commit()
                    with pytest.raises(HTTPException) as exc_cap:
                        await assign_plan(db, 20002, plans["essential"].id, owner)
                    assert exc_cap.value.status_code == 400

                    doc3 = await db.get(models.User, 20103)
                    doc3.is_active = False
                    await db.commit()
                    downgraded = await assign_plan(db, 20002, plans["essential"].id, owner)
                    assert downgraded.plan_id == plans["essential"].id

                    # ---- T-066: Fake AI Gateway Arabic file ٢٠٠, patch, cancel keeps usage, duplicate confirm once ----
                    ai_tenant = await db.get(models.Tenant, 20003)
                    ai_tenant.plan_id = plans["business"].id
                    await db.commit()
                    ai_user = await db.get(models.User, 20201)
                    wf = AIDraftWorkflowService(db, 20003, gateway=FakeAIGateway())

                    with SyncMaker() as qsess:
                        draft1 = await wf.propose_payment_draft(
                            actor=ai_user,
                            raw_file_number="٢٠٠",
                            amount="500.00",
                            idempotency_key="ai-draft-200-key-1",
                            quota_session=qsess,
                            now_utc=now_utc,
                        )
                        assert draft1.patient_id == 20302
                        assert draft1.expected_clinic_file_number == 200
                        usage_after_d1 = AIQuotaService.get_window_usage(qsess, 20003, now_utc=now_utc)
                        assert usage_after_d1["consumed_count"] == 1

                        # Patch draft amount 500 -> 350 without extra quota
                        wf.patch_draft(draft1.draft_id, amount="350.00", notes="Patched via UI")
                        assert wf.get_draft(draft1.draft_id).amount == Decimal("350.00")
                        assert AIQuotaService.get_window_usage(qsess, 20003, now_utc=now_utc)["consumed_count"] == 1

                        # Cancel a second draft -> zero payments, consumed usage stays 2
                        draft2 = await wf.propose_payment_draft(
                            actor=ai_user,
                            raw_file_number="100",
                            amount="100.00",
                            idempotency_key="ai-draft-100-key-2",
                            quota_session=qsess,
                            now_utc=now_utc,
                        )
                        wf.cancel_draft(draft2.draft_id)
                        assert AIQuotaService.get_window_usage(qsess, 20003, now_utc=now_utc)["consumed_count"] == 2

                        # Duplicate confirm draft1 -> executes ONCE for Patient B (350.00)
                        c1 = await wf.confirm_draft(
                            draft1.draft_id, actor=ai_user, idempotency_key="confirm-draft-1-key"
                        )
                        c2 = await wf.confirm_draft(
                            draft1.draft_id, actor=ai_user, idempotency_key="confirm-draft-1-key"
                        )
                        assert c1["replayed"] is False
                        assert c2["replayed"] is True
                        assert c1["payment_id"] == c2["payment_id"]
                        all_pay = (
                            await db.execute(
                                select(models.Payment).where(models.Payment.tenant_id == 20003)
                            )
                        ).scalars().all()
                        assert len(all_pay) == 1
                        assert all_pay[0].patient_id == 20302
                        assert Decimal(str(all_pay[0].amount)) == Decimal("350.00")

                    # ---- T-067: 100 limit, 50 consumed, 5 uncertain -> remaining 45 -> release 3 & consume 2 -> 48; pre-reservation denial creates zero reservations/releases ----
                    biz_plan = await db.get(models.SubscriptionPlan, plans["business"].id)
                    biz_plan.ai_daily_limit = 100
                    await db.commit()

                    # Use tenant 20002 with business plan + fresh quota window for clean 100/50/5 math
                    paid_tenant.plan_id = biz_plan.id
                    paid_tenant.subscription_status = "active"
                    paid_tenant.subscription_end_date = (now_utc + timedelta(days=30)).replace(tzinfo=None)
                    await db.commit()

                    with SyncMaker() as qsess:
                        for i in range(50):
                            r = AIQuotaService.reserve_quota(
                                session=qsess, tenant_id=20002, user_id=20101,
                                operation="chat", payload={"i": i},
                                idempotency_key=f"t067-cons-{i}", now_utc=now_utc,
                            )
                            AIQuotaService.finalize_reservation(
                                session=qsess, reservation_id=r.reservation_id,
                                status=ReservationStatus.CONSUMED, now_utc=now_utc, tenant_id=20002,
                            )
                        uncertain_ids = []
                        for j in range(5):
                            r = AIQuotaService.reserve_quota(
                                session=qsess, tenant_id=20002, user_id=20101,
                                operation="chat", payload={"u": j},
                                idempotency_key=f"t067-unc-{j}", now_utc=now_utc,
                            )
                            AIQuotaService.finalize_reservation(
                                session=qsess, reservation_id=r.reservation_id,
                                status=ReservationStatus.UNCERTAIN, now_utc=now_utc, tenant_id=20002,
                            )
                            uncertain_ids.append(r.reservation_id)

                        u1 = AIQuotaService.get_window_usage(qsess, 20002, now_utc=now_utc)
                        assert u1["daily_limit"] == 100
                        assert u1["consumed_count"] == 50
                        assert u1["uncertain_count"] == 5
                        assert u1["remaining_quota"] == 45

                        for uid in uncertain_ids[:3]:
                            AIQuotaService.reconcile_uncertain_reservation(
                                session=qsess, reservation_id=uid, resolution=ReservationStatus.RELEASED.value,
                                notes="Confirmed not dispatched", actor_id=20101, tenant_id=20002,
                            )
                        for uid in uncertain_ids[3:]:
                            AIQuotaService.reconcile_uncertain_reservation(
                                session=qsess, reservation_id=uid, resolution=ReservationStatus.CONSUMED.value,
                                notes="Confirmed delivered", actor_id=20101, tenant_id=20002,
                            )

                        u2 = AIQuotaService.get_window_usage(qsess, 20002, now_utc=now_utc)
                        assert u2["consumed_count"] == 52
                        assert u2["uncertain_count"] == 0
                        assert u2["remaining_quota"] == 48

                        # Pre-reservation denial on expired trial tenant 20001 creates ZERO reservations & ZERO releases!
                        before_count = qsess.execute(
                            select(func.count(AIReservation.id)).where(AIReservation.tenant_id == 20001)
                        ).scalar_one()
                        trial_wf = AIDraftWorkflowService(db, 20001, gateway=FakeAIGateway())
                        with pytest.raises(PreReservationDeniedError) as exc_deny:
                            await trial_wf.propose_payment_draft(
                                actor=owner, raw_file_number="100", amount="50.00",
                                idempotency_key="t067-pre-deny-1", quota_session=qsess,
                                now_utc=now_utc, override_mode="enforce",
                            )
                        assert exc_deny.value.denial["reservation_created"] is False
                        assert exc_deny.value.denial["release_created"] is False
                        after_count = qsess.execute(
                            select(func.count(AIReservation.id)).where(AIReservation.tenant_id == 20001)
                        ).scalar_one()
                        assert before_count == after_count == 0
                        assert AIQuotaService.get_window_usage(qsess, 20002, now_utc=now_utc)["remaining_quota"] == 48
            finally:
                await engine.dispose()
                sync_engine.dispose()

        asyncio.run(_run())
