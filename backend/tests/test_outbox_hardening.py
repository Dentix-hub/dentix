"""Tests for Phase 3 Outbox Hardening: idempotency, Web Push, failure alerts, lab 24h push, and PG RLS."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.scripts import preflight_migrations as preflight
from backend.services.event_service import event_service
from backend.services.internal_notification_service import InternalNotificationService
from backend.services.lab_fsm_flags import FEATURE_FLAG_LAB_LATE_BADGE
from backend.services.lab_late_push_service import (
    LAB_LATE_PUSH_EVENT_TYPE,
    schedule_due_lab_late_pushes,
)
from backend.services.web_push_service import WebPushService
import backend.workers.handlers  # noqa: F401
from backend.workers.event_processor import process_event, process_pending_events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("appointment.created", {"appointment_id": 10, "patient_name": "SENSITIVE_NAME"}),
        ("appointment.cancelled", {"appointment_id": 11, "reason": "SENSITIVE_REASON"}),
        ("payment.created", {"payment_id": 12, "amount": "500.00", "patient_name": "SENSITIVE_NAME"}),
        ("treatment.created", {"treatment_id": 13, "procedure": "SENSITIVE_PROC"}),
    ],
)
async def test_four_handlers_idempotent_single_push_and_zero_phi(
    async_db_session: AsyncSession,
    monkeypatch,
    event_type: str,
    payload: dict,
):
    tenant = models.Tenant(name="Push Clinic", subscription_status="active", plan="professional", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"adm_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    receptionist = models.User(
        username=f"rec_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="receptionist",
        tenant_id=tenant.id,
        is_active=True,
    )
    async_db_session.add_all([admin, receptionist])
    await async_db_session.flush()

    sent_calls: list[tuple[int, str, str, dict | None]] = []

    async def fake_send_to_user(db, user_id, title, body, data=None, commit=True):
        sent_calls.append((user_id, title, body, data))
        return {"sent": 1, "revoked": 0, "skipped": 0}

    monkeypatch.setattr(WebPushService, "send_to_user", staticmethod(fake_send_to_user))

    event = event_service.emit_event(
        db=async_db_session,
        event_type=event_type,
        aggregate_type="test",
        aggregate_id="42",
        payload=payload,
        tenant_id=tenant.id,
    )
    await async_db_session.commit()
    await async_db_session.refresh(event)

    # First execution sends once per active clinic recipient.
    await process_event(event, db=async_db_session)
    assert len(sent_calls) == 2
    assert {c[0] for c in sent_calls} == {admin.id, receptionist.id}
    for _, title, body, data in sent_calls:
        assert "SENSITIVE" not in title
        assert "SENSITIVE" not in body
        assert data and data.get("idempotency_key") == f"outbox:{event.id}:{event_type}"

    # Second execution of the SAME event must NOT send duplicate pushes.
    await process_event(event, db=async_db_session)
    assert len(sent_calls) == 2

    rows = (
        await async_db_session.execute(
            select(models.ProcessedEvent).where(
                models.ProcessedEvent.event_id == event.id,
                models.ProcessedEvent.handler_name == event_type,
            )
        )
    ).scalars().all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_mark_failed_alerts_super_admins_once_on_fifth_attempt(
    async_db_session: AsyncSession,
    monkeypatch,
):
    tenant = models.Tenant(name="Retry Clinic", subscription_status="active", plan="professional", is_active=True)
    async_db_session.add(tenant)
    await async_db_session.flush()

    super_admin_alerts: list[tuple[str, str]] = []
    clinic_pushes: list[int] = []

    async def fake_notify_super_admins(db, title, body):
        super_admin_alerts.append((title, body))

    async def fake_send_to_user(db, user_id, title, body, data=None, commit=True):
        clinic_pushes.append(user_id)
        return {"sent": 1, "revoked": 0, "skipped": 0}

    monkeypatch.setattr(InternalNotificationService, "notify_super_admins", staticmethod(fake_notify_super_admins))
    monkeypatch.setattr(WebPushService, "send_to_user", staticmethod(fake_send_to_user))

    event = event_service.emit_event(
        db=async_db_session,
        event_type="unknown.broken.event",
        aggregate_type="Patient",
        aggregate_id="99",
        payload={"secret_phi": "DO_NOT_LEAK"},
        tenant_id=tenant.id,
    )
    event.max_attempts = 5
    await async_db_session.commit()
    await async_db_session.refresh(event)

    for attempt in range(1, 5):
        await event_service.mark_failed(async_db_session, event.id, f"err-{attempt}")
        await async_db_session.refresh(event)
        assert event.status == "pending"
        assert event.attempts == attempt
        assert super_admin_alerts == []

    # Fifth failure transitions to 'failed' and alerts super-admins immediately (once).
    await event_service.mark_failed(async_db_session, event.id, "err-5")
    await async_db_session.refresh(event)
    assert event.status == "failed"
    assert event.attempts == 5
    assert len(super_admin_alerts) == 1
    assert "unknown.broken.event" in super_admin_alerts[0][0]
    assert "DO_NOT_LEAK" not in super_admin_alerts[0][1]
    assert clinic_pushes == []

    # Re-calling mark_failed on an already-failed event must NOT alert again.
    await event_service.mark_failed(async_db_session, event.id, "err-6")
    assert len(super_admin_alerts) == 1


@pytest.mark.asyncio
async def test_lab_late_push_flag_gating_and_daily_dedup(
    async_db_session: AsyncSession,
    monkeypatch,
):
    tenant = models.Tenant(
        name="Lab Push Clinic",
        subscription_status="active",
        plan="professional",
        timezone="Africa/Cairo",
        is_active=True,
    )
    async_db_session.add(tenant)
    await async_db_session.flush()

    admin = models.User(
        username=f"lab_adm_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="admin",
        tenant_id=tenant.id,
        is_active=True,
    )
    doctor = models.User(
        username=f"lab_doc_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="doctor",
        tenant_id=tenant.id,
        is_active=True,
    )
    patient = models.Patient(tenant_id=tenant.id, name="SENSITIVE_PATIENT", phone="01012345678")
    lab = models.Laboratory(tenant_id=tenant.id, name="SENSITIVE_LAB")
    async_db_session.add_all([admin, doctor, patient, lab])
    await async_db_session.flush()

    now_utc = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    # 2026-12-20 12:00 Africa/Cairo -> appointment at 18:00 local (within 24h)
    appt = models.Appointment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        date_time=datetime(2026, 12, 20, 18, 0),
        status="Scheduled",
    )
    late_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        work_type="Crown",
        status="in_progress",
    )
    ready_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        work_type="Bridge",
        status="completed",
    )
    try_in_order = models.LabOrder(
        tenant_id=tenant.id,
        patient_id=patient.id,
        laboratory_id=lab.id,
        work_type="Veneer",
        status="try_in",
    )
    async_db_session.add_all([appt, late_order, ready_order, try_in_order])
    async_db_session.add(
        models.FeatureFlag(
            key=FEATURE_FLAG_LAB_LATE_BADGE,
            description="lab late badge",
            is_global_enabled=False,
            rollout_percentage=0,
        )
    )
    await async_db_session.commit()

    sent_calls: list[tuple[int, str, str, dict | None]] = []

    async def fake_send_to_user(db, user_id, title, body, data=None, commit=True):
        sent_calls.append((user_id, title, body, data))
        return {"sent": 1, "revoked": 0, "skipped": 0}

    monkeypatch.setattr(WebPushService, "send_to_user", staticmethod(fake_send_to_user))

    # Flag OFF -> 0 events, 0 pushes.
    assert await schedule_due_lab_late_pushes(async_db_session, now_utc=now_utc) == 0
    assert sent_calls == []

    # Enable flag for this tenant.
    async_db_session.add(
        models.TenantFeature(
            tenant_id=tenant.id,
            feature_key=FEATURE_FLAG_LAB_LATE_BADGE,
            is_enabled=True,
        )
    )
    await async_db_session.commit()

    # Only the in_progress order triggers an event (completed & try_in excluded).
    assert await schedule_due_lab_late_pushes(async_db_session, now_utc=now_utc) == 1
    await process_pending_events.fn(async_db_session)
    assert len(sent_calls) == 2
    assert {c[0] for c in sent_calls} == {admin.id, doctor.id}
    for _, title, body, _ in sent_calls:
        assert "SENSITIVE" not in title
        assert "SENSITIVE" not in body

    # Re-running same clinic day produces 0 duplicate events and 0 duplicate pushes.
    assert await schedule_due_lab_late_pushes(async_db_session, now_utc=now_utc + timedelta(hours=1)) == 0
    assert len(sent_calls) == 2

    # Next clinic local day with an appointment still within 24h sends a fresh push.
    next_day_utc = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)
    appt_day2 = models.Appointment(
        tenant_id=tenant.id,
        patient_id=patient.id,
        doctor_id=doctor.id,
        date_time=datetime(2026, 12, 21, 10, 0),
        status="Scheduled",
    )
    async_db_session.add(appt_day2)
    await async_db_session.commit()

    assert await schedule_due_lab_late_pushes(async_db_session, now_utc=next_day_utc) == 1
    queued = (
        await async_db_session.execute(
            select(models.DomainEvent).where(models.DomainEvent.event_type == LAB_LATE_PUSH_EVENT_TYPE)
        )
    ).scalars().all()
    assert len(queued) == 2


def test_postgres_processed_events_rls_and_unique_constraints(monkeypatch):
    admin_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url or not admin_url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL PostgreSQL not configured")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_pe_{suffix}"
    app_role = f"pe_app_{suffix}"
    base_url, _ = admin_url.rsplit("/", 1)
    target_url = f"{base_url}/{db_name}"

    root_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        conn.execute(text(f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'testpass\' NOSUPERUSER NOBYPASSRLS NOINHERIT'))

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", target_url)

    monkeypatch.setenv("DATABASE_URL", target_url)
    try:
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True

        command.downgrade(cfg, "e6f7a8b9c0d1")
        command.upgrade(cfg, "a9b0c1d2e3f4")
        assert preflight.run_migration_health_check() is True

        su_engine = create_engine(target_url, isolation_level="AUTOCOMMIT")
        with su_engine.connect() as conn:
            rls_row = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE relname = 'processed_events'"
                )
            ).one()
            assert rls_row == (True, True)

            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted) "
                    "VALUES (1, 'Clinic A', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false), "
                    "       (2, 'Clinic B', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO domain_events (id, tenant_id, event_type, aggregate_type, aggregate_id, payload, status, attempts, max_attempts) "
                    "VALUES (100, 1, 'appointment.created', 'appointment', '1', '{}'::json, 'pending', 0, 5), "
                    "       (200, 1, 'appointment.created', 'appointment', '2', '{}'::json, 'pending', 0, 5)"
                )
            )
            conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON processed_events TO "{app_role}"'))
            conn.execute(text(f'GRANT USAGE, SELECT ON SEQUENCE processed_events_id_seq TO "{app_role}"'))
        su_engine.dispose()

        app_url = make_url(target_url).set(username=app_role, password="testpass").render_as_string(hide_password=False)
        app_engine = create_engine(app_url)
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == app_role
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            conn.execute(
                text(
                    "INSERT INTO processed_events (tenant_id, event_id, handler_name, idempotency_key) "
                    "VALUES (1, 100, 'appointment.created', 'k:100')"
                )
            )

        # Duplicate (event_id, handler_name) rejected.
        with pytest.raises(Exception):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                conn.execute(
                    text(
                        "INSERT INTO processed_events (tenant_id, event_id, handler_name, idempotency_key) "
                        "VALUES (1, 100, 'appointment.created', 'k:other')"
                    )
                )

        # Duplicate non-null idempotency_key rejected across events.
        with pytest.raises(Exception):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
                conn.execute(
                    text(
                        "INSERT INTO processed_events (tenant_id, event_id, handler_name, idempotency_key) "
                        "VALUES (1, 200, 'appointment.created', 'k:100')"
                    )
                )

        # Tenant 2 sees 0 rows and cannot insert tenant 1 rows.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
            assert conn.execute(text("SELECT count(*) FROM processed_events")).scalar_one() == 0
        with pytest.raises(Exception):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
                conn.execute(
                    text(
                        "INSERT INTO processed_events (tenant_id, event_id, handler_name) "
                        "VALUES (1, 200, 'appointment.created')"
                    )
                )
        app_engine.dispose()
    finally:
        with root_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{app_role}"'))
        root_engine.dispose()
