"""Real isolated PG 15 tests for PR-12 booking conflicts, final history guards, and Cairo DST rules (T-034..T-037)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request

from backend import models, schemas
from backend.crud import appointment as appointment_crud
from backend.crud.appointment import AppointmentConflictError
from backend.routers import appointments as appointments_router
from backend.services.care_session_service import CareSessionService
from backend.utils.tenant_time import InvalidClinicLocalTimeError
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _make_req(path: str = "/api/v1/appointments") -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "server": ("testserver", 80),
        "query_string": b"",
    }
    return Request(scope)


def _seed(conn, tenant_id: int = 120001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR12 Cairo Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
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
                (120101, %s, 'pr12_doc1', 'Dr One', 'doc1_12@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                (120102, %s, 'pr12_doc2', 'Dr Two', 'doc2_12@example.invalid', 'hash', 'doctor', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO patients (id, tenant_id, name, clinic_file_number, version, is_deleted, created_at)
            VALUES
                (120201, %s, 'Patient 1', 1, 1, FALSE, NOW()),
                (120202, %s, 'Patient 2', 2, 1, FALSE, NOW()),
                (120203, %s, 'Patient 3', 3, 1, FALSE, NOW()),
                (120204, %s, 'Patient 4', 4, 1, FALSE, NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, tenant_id, tenant_id, tenant_id),
        )
        cur.execute(
            """
            INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
            VALUES ('clinical_vnext_native_writes', TRUE, 100, 'Native writes')
            ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
            """
        )
        cur.execute(
            """
            INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
            VALUES (%s, 'clinical_vnext_native_writes', TRUE)
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO next_visit_requests (
                id, tenant_id, patient_id, reason, suggested_duration_minutes, status, created_at, updated_at
            )
            VALUES (120501, %s, 120204, 'Follow-up crown fit', 30, 'requested', NOW(), NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
    conn.commit()


def test_pr12_t034_t035_t036_t037_on_pg15(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off")

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed(conn)

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), pool_size=10, max_overflow=10)
            session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
            admin = SimpleNamespace(
                id=120101,
                tenant_id=120001,
                role="admin",
                username="pr12_doc1",
                full_name="Dr One",
                patient_visibility_mode="all_assigned",
                can_view_other_doctors_history=True,
                is_active=True,
            )

            try:
                # ---------------------------------------------------------------
                # T-034: Two doctors overlap for SAME patient (including unassigned)
                # -> exactly 1 booking, 1 conflict, 1 appointment.created outbox event
                # ---------------------------------------------------------------
                slot = datetime(2027, 7, 10, 11, 0, 0)

                async def _book(doc_id, pat_id, dt):
                    async with session_factory() as s:
                        try:
                            appt = await appointment_crud.create_appointment(
                                s,
                                schemas.AppointmentCreate(
                                    patient_id=pat_id,
                                    doctor_id=doc_id,
                                    date_time=dt,
                                    duration_minutes=30,
                                ),
                                tenant_id=120001,
                            )
                            return f"ok:{appt.id}"
                        except (AppointmentConflictError, HTTPException):
                            await s.rollback()
                            return "conflict"

                r1, r2 = await asyncio.gather(
                    _book(120101, 120201, slot),
                    _book(120102, 120201, slot),
                )
                assert sum(1 for r in (r1, r2) if r.startswith("ok:")) == 1
                assert (r1, r2).count("conflict") == 1

                async with session_factory() as s:
                    ev_count = (
                        await s.execute(
                            select(func.count(models.DomainEvent.id)).where(
                                models.DomainEvent.tenant_id == 120001,
                                models.DomainEvent.event_type == "appointment.created",
                            )
                        )
                    ).scalar_one()
                    assert ev_count == 1

                # Race involving unassigned doctor (doctor_id=None) for SAME patient
                slot_unassigned = datetime(2027, 7, 10, 14, 0, 0)
                u1, u2 = await asyncio.gather(
                    _book(None, 120201, slot_unassigned),
                    _book(120102, 120201, slot_unassigned),
                )
                assert sum(1 for r in (u1, u2) if r.startswith("ok:")) == 1
                assert (u1, u2).count("conflict") == 1

                # ---------------------------------------------------------------
                # T-035: Reassign patient only into occupied slot -> 409;
                # reactivating Completed/Cancelled via EITHER route -> 409
                # ---------------------------------------------------------------
                slot_occupied = datetime(2027, 7, 11, 10, 0, 0)
                async with session_factory() as s:
                    await appointment_crud.create_appointment(
                        s,
                        schemas.AppointmentCreate(
                            patient_id=120202,
                            doctor_id=120101,
                            date_time=slot_occupied,
                            duration_minutes=30,
                        ),
                        tenant_id=120001,
                    )
                    appt_p3 = await appointment_crud.create_appointment(
                        s,
                        schemas.AppointmentCreate(
                            patient_id=120203,
                            doctor_id=120102,
                            date_time=slot_occupied,
                            duration_minutes=30,
                        ),
                        tenant_id=120001,
                    )

                # Reassign ONLY patient_id to 120202 (already booked at 10:00 with Dr One) -> 409
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_reassign:
                        await appointment_crud.update_appointment(
                            s,
                            appt_p3.id,
                            schemas.AppointmentUpdate(patient_id=120202),
                            tenant_id=120001,
                            current_user=admin,
                        )
                    assert exc_reassign.value.status_code == 409

                # Mark appt_p3 Completed, then verify BOTH routes reject reactivation with 409
                async with session_factory() as s:
                    await appointment_crud.update_appointment_status(
                        s, appt_p3.id, "Completed", 120001
                    )
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_put:
                        await appointment_crud.update_appointment(
                            s,
                            appt_p3.id,
                            schemas.AppointmentUpdate(status="Scheduled"),
                            tenant_id=120001,
                            current_user=admin,
                        )
                    assert exc_put.value.status_code == 409
                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_status:
                        await appointment_crud.update_appointment_status(
                            s, appt_p3.id, "Scheduled", 120001
                        )
                    assert exc_status.value.status_code == 409
                async with session_factory() as s:
                    saved = await s.scalar(select(models.Appointment).where(
                        models.Appointment.tenant_id == 120001, models.Appointment.id == appt_p3.id
                    ))
                    assert saved.status == "Completed"
                    assert saved.patient_id == 120203 and saved.doctor_id == 120102
                    assert saved.date_time == slot_occupied

                # ---------------------------------------------------------------
                # T-036: Two concurrent schedules on same NextVisitRequest -> 1 booking, 1 409
                # ---------------------------------------------------------------
                async def _schedule_nvr(dt):
                    async with session_factory() as s:
                        svc = CareSessionService(s, 120001, admin)
                        try:
                            _req, appt = await svc.schedule_next_visit_request(
                                120501,
                                schemas.NextVisitRequestSchedule(
                                    date_time=dt,
                                    doctor_id=120101,
                                    duration_minutes=30,
                                ),
                            )
                            return f"ok:{appt.id}"
                        except HTTPException as exc:
                            await s.rollback()
                            return f"err:{exc.status_code}"

                n1, n2 = await asyncio.gather(
                    _schedule_nvr(datetime(2027, 7, 15, 9, 0, 0)),
                    _schedule_nvr(datetime(2027, 7, 15, 11, 0, 0)),
                )
                assert sum(1 for r in (n1, n2) if r.startswith("ok:")) == 1
                assert "err:409" in (n1, n2)

                # ---------------------------------------------------------------
                # T-037: Cairo DST gap (2025-04-25 00:30) rejected (422);
                # Cairo DST fold (2025-10-30 23:30) accepted deterministically with disclosure
                # ---------------------------------------------------------------
                async with session_factory() as s:
                    with pytest.raises(InvalidClinicLocalTimeError):
                        await appointment_crud.create_appointment(
                            s,
                            schemas.AppointmentCreate(
                                patient_id=120201,
                                doctor_id=120101,
                                date_time=datetime(2025, 4, 25, 0, 30, 0),
                                duration_minutes=30,
                                allow_past=True,
                            ),
                            tenant_id=120001,
                        )

                async with session_factory() as s:
                    with pytest.raises(HTTPException) as exc_gap:
                        await appointments_router.create_appointment(
                            request=_make_req(),
                            appointment=schemas.AppointmentCreate(
                                patient_id=120201,
                                doctor_id=120101,
                                date_time=datetime(2025, 4, 25, 0, 30, 0),
                                duration_minutes=30,
                                allow_past=True,
                            ),
                            db=s,
                            current_user=admin,
                        )
                    assert exc_gap.value.status_code == 422
                    assert exc_gap.value.detail["code"] == "dst_gap_nonexistent_time"

                async with session_factory() as s:
                    fold_res = await appointments_router.create_appointment(
                        request=_make_req(),
                        appointment=schemas.AppointmentCreate(
                            patient_id=120201,
                            doctor_id=120101,
                            date_time=datetime(2025, 10, 30, 23, 30, 0),
                            duration_minutes=30,
                            allow_past=True,
                        ),
                        db=s,
                        current_user=admin,
                    )
                    assert "DST fold" in fold_res["message"]
                    assert fold_res["data"].date_time == datetime(2025, 10, 30, 23, 30, 0)
            finally:
                await engine.dispose()

        asyncio.run(_run())
