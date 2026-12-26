"""Real isolated PG 15 tests for PR-09 patient versioning, clinical protection, and onboarding/telemetry isolation (T-027..T-029)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.crud import appointment as appointment_crud
from backend.routers import patients as patients_router
from backend.services.onboarding_service import (
    OnboardingService,
    get_telemetry_failure_stats,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_tenant_and_users(conn, tenant_id: int = 99001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR09 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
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
                (99101, %s, 'pr09_doc', 'Dr Doc', 'doc99@example.invalid', 'hash', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                (99102, %s, 'pr09_rec', 'Rec User', 'rec99@example.invalid', 'hash', 'receptionist', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
            VALUES ('onboarding_checklist', TRUE, 100, 'Onboarding checklist')
            ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
            """
        )
        cur.execute(
            """
            INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
            VALUES (%s, 'onboarding_checklist', TRUE)
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO patients (id, tenant_id, name, phone, medical_history, clinic_file_number, version, assigned_doctor_id, is_deleted, created_at)
            VALUES (99201, %s, 'Patient Allergy', '01000000001', 'Penicillin allergy', 501, 1, 99101, FALSE, NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO appointments (id, tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, is_deleted, version_id)
            VALUES (99301, %s, 99201, 99101, '2027-03-01 10:00:00', 30, 'Scheduled', FALSE, 1)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
    conn.commit()


def _make_user(user_id: int, role: str, tenant_id: int = 99001):
    return SimpleNamespace(
        id=user_id,
        tenant_id=tenant_id,
        role=role,
        username=f"u{user_id}",
        full_name=f"User {user_id}",
        patient_visibility_mode="all_assigned",
        can_view_other_doctors_history=True,
    )


def test_pr09_t027_t028_t029_on_pg15(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_users(conn)

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=10, max_overflow=10)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            doctor = _make_user(99101, "doctor")
            receptionist = _make_user(99102, "receptionist")

            try:
                # ---------------------------------------------------------------
                # T-027: Allergy edit -> version 2; stale contact -> 409 preserving allergy;
                # receptionist trying medical_history -> 403; reception contact with v2 -> v3 preserving allergy.
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    res = await patients_router.update_patient(
                        patient_id=99201,
                        patient=schemas.PatientUpdate(
                            medical_history="Severe Penicillin allergy",
                            version=1,
                        ),
                        db=s,
                        current_user=doctor,
                    )
                    assert res["data"].version == 2
                    assert res["data"].medical_history == "Severe Penicillin allergy"

                # Stale contact update using version=1 must fail 409 without mutating allergy
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_stale:
                        await patients_router.update_patient(
                            patient_id=99201,
                            patient=schemas.PatientUpdate(
                                phone="01099999999",
                                version=1,
                            ),
                            db=s,
                            current_user=receptionist,
                        )
                    assert exc_stale.value.status_code == 409
                    assert exc_stale.value.detail["code"] == "patient_version_conflict"
                    assert exc_stale.value.detail["current_version"] == 2

                # Receptionist attempting medical_history edit -> 403
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_rec_med:
                        await patients_router.update_patient(
                            patient_id=99201,
                            patient=schemas.PatientUpdate(
                                medical_history="None",
                                version=2,
                            ),
                            db=s,
                            current_user=receptionist,
                        )
                    assert exc_rec_med.value.status_code == 403

                # Receptionist contact-only edit with fresh version=2 succeeds and preserves allergy
                async with session_factory() as s:
                    ok_rec = await patients_router.update_patient(
                        patient_id=99201,
                        patient=schemas.PatientUpdate(
                            phone="01099999999",
                            version=2,
                        ),
                        db=s,
                        current_user=receptionist,
                    )
                    assert ok_rec["data"].version == 3
                    assert ok_rec["data"].phone == "01099999999"
                    assert ok_rec["data"].medical_history == "Severe Penicillin allergy"

                # ---------------------------------------------------------------
                # T-028: GET writes ZERO rows; concurrent events + tip -> 1 row with all keys
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    status = await OnboardingService.get_status(s, doctor)
                    assert status["enabled"] is True

                async with session_factory() as s:
                    cnt_after_get = (
                        await s.execute(
                            select(func.count(models.UserOnboardingState.id)).where(
                                models.UserOnboardingState.tenant_id == 99001,
                                models.UserOnboardingState.user_id == 99101,
                            )
                        )
                    ).scalar_one()
                    assert cnt_after_get == 0

                async def _ev1():
                    async with session_factory() as s:
                        await OnboardingService.record_event(s, 99001, 99101, "patient_file_opened")

                async def _ev2():
                    async with session_factory() as s:
                        await OnboardingService.record_event(s, 99001, 99101, "daily_report_viewed")

                async def _tip():
                    async with session_factory() as s:
                        await OnboardingService.record_tip_seen(s, 99001, 99101, "tip_calendar_v2")

                await asyncio.gather(_ev1(), _ev2(), _tip())

                async with session_factory() as s:
                    rows = (
                        await s.execute(
                            select(models.UserOnboardingState).where(
                                models.UserOnboardingState.tenant_id == 99001,
                                models.UserOnboardingState.user_id == 99101,
                            )
                        )
                    ).scalars().all()
                    assert len(rows) == 1
                    row = rows[0]
                    assert "patient_file_opened" in row.events
                    assert "daily_report_viewed" in row.events
                    assert "tip_calendar_v2" in row.seen_tips

                # ---------------------------------------------------------------
                # T-029: Telemetry fails after reschedule -> appointment commits, failure observable
                # ---------------------------------------------------------------
                before_stats = get_telemetry_failure_stats()

                async def _failing_isolated(tenant_id, user_id, event_key, *, session_factory=None):
                    def _boom():
                        raise RuntimeError("simulated telemetry DB outage")

                    return await orig_record_isolated(
                        tenant_id,
                        user_id,
                        event_key,
                        session_factory=_boom,
                    )

                orig_record_isolated = OnboardingService.record_event_isolated
                monkeypatch.setattr(OnboardingService, "record_event_isolated", staticmethod(_failing_isolated))

                new_dt = datetime(2027, 3, 2, 14, 0, 0)
                async with session_factory() as s:
                    updated_appt = await appointment_crud.update_appointment(
                        db=s,
                        appointment_id=99301,
                        appointment=schemas.AppointmentUpdate(date_time=new_dt),
                        tenant_id=99001,
                        current_user=doctor,
                    )
                    assert updated_appt.date_time == new_dt

                # Verify persisted appointment from a second connection
                async with session_factory() as s:
                    persisted = (
                        await s.execute(
                            select(models.Appointment).where(models.Appointment.id == 99301)
                        )
                    ).scalar_one()
                    assert persisted.date_time == new_dt

                after_stats = get_telemetry_failure_stats()
                assert after_stats["failure_count"] == before_stats["failure_count"] + 1
                assert after_stats["last_failure"] == "appointment_rescheduled:RuntimeError"
            finally:
                await engine.dispose()

        asyncio.run(_run())
