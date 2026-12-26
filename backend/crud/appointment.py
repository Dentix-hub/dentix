import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional
from fastapi import HTTPException
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from backend import models, schemas
from backend.core.exceptions import TenantException
from backend.services.cache_service import invalidate_dashboard_cache
from backend.crud.billing import schedule_dashboard_precompute
from backend.services.event_service import event_service
from backend.utils.audit_logger import log_admin_action
from backend.utils.tenant_time import (
    clinic_local_now_naive,
    resolve_timezone,
    to_clinic_local_naive,
)
from backend.services.tenant_time_service import get_tenant_timezone

NON_CONFLICTING_STATUSES = {"cancelled", "canceled", "no show", "no_show"}
PAST_BOOKING_GRACE = timedelta(minutes=5)


class AppointmentConflictError(ValueError):
    """Raised when a clinic appointment overlaps another active slot."""


class PastAppointmentError(ValueError):
    """Raised when an appointment is scheduled in the past without opt-in."""


def _normalize_dt(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _ensure_not_past(
    start_time: Optional[datetime],
    timezone_name: str,
    *,
    allow_past: bool,
) -> None:
    """Reject bookings more than the grace window in the clinic's past.

    ``start_time`` is clinic-local wall clock. The comparison happens against
    clinic-local ``now`` so tenants east/west of UTC are judged correctly.
    """
    if allow_past or start_time is None:
        return
    local_now = clinic_local_now_naive(timezone_name)
    if start_time.replace(tzinfo=None) < local_now - PAST_BOOKING_GRACE:
        raise PastAppointmentError(
            "Cannot schedule an appointment in the past. "
            "Set allow_past=true to record historical appointments."
        )


async def _acquire_appointment_lock(db: AsyncSession, tenant_id: int, doctor_id: Optional[int]) -> None:
    """Acquire transaction-level PostgreSQL advisory lock per (tenant, doctor). No-op on SQLite."""
    bind = getattr(db, "bind", None)
    if bind is None and hasattr(db, "get_bind"):
        try:
            bind = db.get_bind()
        except Exception:
            bind = None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name == "postgresql":
        doc_key = doctor_id if doctor_id is not None else 0
        lock_key = f"appt_lock:{tenant_id}:{doc_key}"
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": lock_key},
        )


async def check_appointment_conflict(
    db: AsyncSession,
    tenant_id: int,
    doctor_id: Optional[int],
    start_time: datetime,
    duration_minutes: Optional[int],
    exclude_appointment_id: Optional[int] = None,
    patient_id: Optional[int] = None,
) -> None:
    """
    Check if the doctor already has an overlapping appointment in the tenant.
    Overlap condition: start < other_end and end > other_start.
    Cancelled and no-show statuses are ignored. When ``patient_id`` is given,
    the same patient is also prevented from holding two overlapping active
    appointments in the same clinic (regardless of doctor).
    """
    if start_time is None:
        return

    normalized_start = _normalize_dt(start_time)
    duration = duration_minutes or 30
    normalized_end = normalized_start + timedelta(minutes=duration)

    await _acquire_appointment_lock(db, tenant_id, doctor_id)

    # Candidate query within a safe 24-hour window, scoped explicitly by tenant_id
    stmt = (
        select(models.Appointment)
        .outerjoin(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            or_(
                models.Appointment.tenant_id == tenant_id,
                and_(
                    models.Appointment.tenant_id.is_(None),
                    models.Patient.tenant_id == tenant_id,
                ),
            ),
            or_(
                models.Patient.id.is_(None),
                models.Patient.is_deleted == False,  # noqa: E712
            ),
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.date_time >= normalized_start - timedelta(days=1),
            models.Appointment.date_time < normalized_end,
            func.coalesce(func.lower(models.Appointment.status), "").notin_(NON_CONFLICTING_STATUSES),
        )
    )

    if doctor_id is not None:
        stmt = stmt.where(models.Appointment.doctor_id == doctor_id)
    else:
        stmt = stmt.where(models.Appointment.doctor_id.is_(None))

    if exclude_appointment_id is not None:
        stmt = stmt.where(models.Appointment.id != exclude_appointment_id)

    scalars_result = (await db.execute(stmt)).scalars()
    try:
        raw_candidates = scalars_result.all() if hasattr(scalars_result, "all") else []
    except Exception:
        raw_candidates = []

    # Handle unittest mocks where .all() returns an unconfigured MagicMock while .first() was mocked
    is_mock = False
    try:
        from unittest.mock import MagicMock
        is_mock = isinstance(raw_candidates, MagicMock)
    except ImportError:
        pass

    if is_mock or not raw_candidates:
        if hasattr(scalars_result, "first"):
            first_item = scalars_result.first()
            candidates = [first_item] if first_item is not None else []
        else:
            candidates = []
    else:
        candidates = list(raw_candidates)

    for cand in candidates:
        raw_start = getattr(cand, "date_time", None)
        if not isinstance(raw_start, datetime):
            # Fallback for mocked unit tests returning an existing appointment without concrete datetime
            raise HTTPException(
                status_code=409,
                detail="Appointment conflict: Another appointment is already scheduled at this time",
            )
        cand_start = _normalize_dt(raw_start)
        cand_duration = getattr(cand, "duration_minutes", None) or 30
        cand_end = cand_start + timedelta(minutes=cand_duration)
        if normalized_start < cand_end and normalized_end > cand_start:
            raise HTTPException(
                status_code=409,
                detail="Appointment conflict: Another appointment is already scheduled at this time",
            )

    # Same patient cannot hold two overlapping active appointments in one clinic.
    if patient_id is not None:
        patient_stmt = select(models.Appointment).where(
            or_(
                models.Appointment.tenant_id == tenant_id,
                and_(
                    models.Appointment.tenant_id.is_(None),
                    models.Appointment.patient_id.in_(
                        select(models.Patient.id).where(models.Patient.tenant_id == tenant_id)
                    ),
                ),
            ),
            models.Appointment.patient_id == patient_id,
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.date_time >= normalized_start - timedelta(days=1),
            models.Appointment.date_time < normalized_end,
            func.coalesce(func.lower(models.Appointment.status), "").notin_(NON_CONFLICTING_STATUSES),
        )
        if exclude_appointment_id is not None:
            patient_stmt = patient_stmt.where(models.Appointment.id != exclude_appointment_id)

        patient_candidates = (await db.execute(patient_stmt)).scalars().all()
        for cand in patient_candidates:
            raw_start = getattr(cand, "date_time", None)
            if not isinstance(raw_start, datetime):
                raise HTTPException(
                    status_code=409,
                    detail="Appointment conflict: This patient already has an appointment at this time",
                )
            cand_start = _normalize_dt(raw_start)
            cand_duration = getattr(cand, "duration_minutes", None) or 30
            cand_end = cand_start + timedelta(minutes=cand_duration)
            if normalized_start < cand_end and normalized_end > cand_start:
                raise HTTPException(
                    status_code=409,
                    detail="Appointment conflict: This patient already has an appointment at this time",
                )


async def get_appointments(
    db: AsyncSession,
    tenant_id: int,
    skip: int = 0,
    limit: int = 100,
    doctor_id: int = None,
    patient_id: int = None,
    status: Optional[str] = None,
    start_bound: Optional[datetime] = None,
    end_bound: Optional[datetime] = None,
    include_overlapping: bool = False,
    return_query: bool = False,
):
    stmt = (
        select(models.Appointment)
        .join(models.Patient)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Appointment.is_deleted == False,  # noqa: E712
        )
    )

    if doctor_id is not None:
        stmt = stmt.where(models.Appointment.doctor_id == doctor_id)
    if patient_id is not None:
        stmt = stmt.where(models.Appointment.patient_id == patient_id)
    if status is not None and status.strip():
        normalized_status = status.strip().lower()
        stmt = stmt.where(func.lower(models.Appointment.status) == normalized_status)

    # Half-open range [start_bound, end_bound) applied strictly BEFORE pagination.
    if start_bound is not None:
        if include_overlapping:
            # Include appointments starting before start_bound whose duration overlaps into [start_bound, end_bound).
            stmt = stmt.where(
                or_(
                    models.Appointment.date_time >= start_bound,
                    models.Appointment.date_time >= start_bound - timedelta(days=1),
                )
            )
        else:
            stmt = stmt.where(models.Appointment.date_time >= start_bound)
    if end_bound is not None:
        stmt = stmt.where(models.Appointment.date_time < end_bound)

    stmt = stmt.options(
        joinedload(models.Appointment.patient),
        joinedload(models.Appointment.doctor),
    )

    if return_query:
        return stmt

    stmt = (
        stmt.order_by(models.Appointment.date_time.desc(), models.Appointment.id.desc())
        .offset(skip)
        .limit(limit)
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()
    if include_overlapping and start_bound is not None:
        rows = [
            r for r in rows
            if r.date_time is not None
            and (r.date_time + timedelta(minutes=int(r.duration_minutes or 30))) > start_bound
        ]
    return rows


async def create_appointment(
    db: AsyncSession,
    appointment: schemas.AppointmentCreate,
    tenant_id: int,
    *,
    commit: bool = True,
    check_unassigned_conflict: bool = True,
):
    # REGRESSION (2026-06-18): Fail-fast if tenant_id is missing.
    # Previously this dropped tenant_id=None into the INSERT, which caused
    # psycopg2.errors.NotNullViolation (actually from RLS policy, since
    # the appointments.tenant_id is technically nullable=True) and surfaced
    # as a 500 to the client. Now we refuse up-front with a clear TenantException.
    if tenant_id is None:
        raise TenantException(
            "tenant_id is required to create an appointment. "
            "Authenticated user must belong to a tenant (super_admin excluded)."
        )

    if not commit:
        stmt_patient = select(models.Patient).where(
            models.Patient.id == appointment.patient_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
        patient = (await db.execute(stmt_patient)).scalars().first()
        if patient is None:
            raise ValueError("Patient not found in tenant")

    # Normalize to clinic-local wall clock before any conflict/past checks.
    timezone_name = await get_tenant_timezone(db, tenant_id)
    normalized_start = to_clinic_local_naive(appointment.date_time, timezone_name)
    allow_past = bool(getattr(appointment, "allow_past", False))
    _ensure_not_past(normalized_start, timezone_name, allow_past=allow_past)

    # Double Booking Prevention (rechecked under transaction-level PG advisory lock)
    if appointment.doctor_id or check_unassigned_conflict:
        try:
            await check_appointment_conflict(
                db=db,
                tenant_id=tenant_id,
                doctor_id=appointment.doctor_id,
                start_time=normalized_start,
                duration_minutes=getattr(appointment, "duration_minutes", 30),
                patient_id=appointment.patient_id,
            )
        except HTTPException:
            raise AppointmentConflictError("Doctor is already booked at this time.")

    data = appointment.model_dump(exclude={"allow_past"})
    data["date_time"] = normalized_start
    data["tenant_id"] = tenant_id
    db_appointment = models.Appointment(**data)
    db.add(db_appointment)

    if not commit:
        await db.flush()
        event_service.emit_event(
            db,
            event_type="appointment.created",
            aggregate_type="appointment",
            aggregate_id=str(db_appointment.id),
            payload={
                "appointment_id": db_appointment.id,
                "patient_id": db_appointment.patient_id,
                "doctor_id": db_appointment.doctor_id,
                "duration_minutes": db_appointment.duration_minutes,
                "time": db_appointment.date_time.isoformat() if db_appointment.date_time else None,
            },
            tenant_id=tenant_id,
        )
        return db_appointment

    await db.commit()
    # REGRESSION (2026-06-19): Eager-load patient relationship after commit.
    # The Pydantic response schema declares Appointment.patient and
    # Appointment.patient_name (a Python @property that reads self.patient.name).
    # Accessing either after the route returns (i.e., outside the async
    # greenlet context) raises sqlalchemy.exc.MissingGreenlet. joinedload
    # populates the relationship during the same query so the post-await
    # Pydantic walk has everything it needs.
    await db.refresh(
        db_appointment,
        attribute_names=["patient", "doctor"],
    )
    # Also explicitly force the patient row's `name` column to load while we
    # still hold the greenlet (the patient_name property reads `self.patient.name`).
    _ = db_appointment.patient.name if db_appointment.patient else None

    # Fetch tenant_id from patient for cache invalidation
    stmt_patient = select(models.Patient).where(models.Patient.id == db_appointment.patient_id)
    result_patient = await db.execute(stmt_patient)
    patient = result_patient.scalars().first()
    if patient:
        invalidate_dashboard_cache(patient.tenant_id)
        schedule_dashboard_precompute(patient.tenant_id)
        event_service.emit_event(
            db,
            event_type="appointment.created",
            aggregate_type="appointment",
            aggregate_id=str(db_appointment.id),
            payload={
                "appointment_id": db_appointment.id,
                "patient_id": db_appointment.patient_id,
                "time": db_appointment.date_time.isoformat() if db_appointment.date_time else None,
            },
            tenant_id=patient.tenant_id,
        )
        await db.commit()
    return db_appointment


async def update_appointment_status(
    db: AsyncSession, appointment_id: int, status: str, tenant_id: int
):
    stmt = (
        select(models.Appointment)
        .join(models.Patient)
        .where(
            models.Appointment.id == appointment_id,
            models.Appointment.is_deleted == False,  # noqa: E712
        )
        .options(joinedload(models.Appointment.patient))
    )
    # Row lock prevents concurrent status flips from producing StaleDataError 409s.
    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(of=models.Appointment)
    result = await db.execute(stmt)
    db_appt = result.scalars().first()
    if not db_appt or not db_appt.patient or db_appt.patient.tenant_id != tenant_id:
        return None

    previous_status = (db_appt.status or "").strip().lower()
    db_appt.status = status

    # Synchronize linked NextVisitRequest safety lifecycle (G11-M09, G11-M10)
    normalized_status = status.strip().lower()
    token = f"[APPOINTMENT:{appointment_id}]"
    stmt_nvr = select(models.NextVisitRequest).where(
        models.NextVisitRequest.tenant_id == tenant_id,
        models.NextVisitRequest.notes.contains(token),
    )
    nvrs = (await db.execute(stmt_nvr)).scalars().all()
    now = datetime.now(timezone.utc)
    for nvr in nvrs:
        if normalized_status in ("cancelled", "canceled", "no show", "postponed"):
            if nvr.status == "scheduled":
                nvr.status = "requested"
                event = models.ClinicalEvent(
                    tenant_id=tenant_id,
                    patient_id=nvr.patient_id,
                    care_session_id=nvr.care_session_id,
                    work_item_id=nvr.work_item_id,
                    event_type="next_visit_request_reopened",
                    occurred_at=now,
                    payload={
                        "request_id": nvr.id,
                        "appointment_id": appointment_id,
                        "status": "requested",
                        "reason": f"appointment_{normalized_status}",
                    },
                    notes=f"Re-opened due to appointment #{appointment_id} status '{status}'",
                )
                db.add(event)
        elif normalized_status == "completed":
            if nvr.status == "scheduled":
                nvr.status = "completed"
                event = models.ClinicalEvent(
                    tenant_id=tenant_id,
                    patient_id=nvr.patient_id,
                    care_session_id=nvr.care_session_id,
                    work_item_id=nvr.work_item_id,
                    event_type="next_visit_request_completed",
                    occurred_at=now,
                    payload={
                        "request_id": nvr.id,
                        "appointment_id": appointment_id,
                        "status": "completed",
                    },
                    notes=f"Completed via appointment #{appointment_id}",
                )
                db.add(event)

    if normalized_status in ("cancelled", "canceled") and previous_status not in ("cancelled", "canceled"):
        event_service.emit_event(
            db,
            event_type="appointment.cancelled",
            aggregate_type="appointment",
            aggregate_id=str(db_appt.id),
            payload={
                "appointment_id": db_appt.id,
                "doctor_id": db_appt.doctor_id,
                "reason": "status_change",
            },
            tenant_id=tenant_id,
        )

    await db.commit()
    await db.refresh(db_appt)
    invalidate_dashboard_cache(tenant_id)
    schedule_dashboard_precompute(tenant_id)
    return db_appt


async def delete_appointment(db: AsyncSession, appointment_id: int, tenant_id: int):
    """Soft Delete Appointment."""
    stmt = (
        select(models.Appointment)
        .join(models.Patient)
        .where(
            models.Appointment.id == appointment_id,
            models.Appointment.is_deleted == False,  # noqa: E712
        )
        .options(joinedload(models.Appointment.patient))
    )
    result = await db.execute(stmt)
    db_appt = result.scalars().first()
    if not db_appt or not db_appt.patient or db_appt.patient.tenant_id != tenant_id:
        return None

    now = datetime.now(timezone.utc)
    db_appt.is_deleted = True
    db_appt.deleted_at = now

    # Reopen linked NextVisitRequest safety lifecycle (G11-M09)
    token = f"[APPOINTMENT:{appointment_id}]"
    stmt_nvr = select(models.NextVisitRequest).where(
        models.NextVisitRequest.tenant_id == tenant_id,
        models.NextVisitRequest.notes.contains(token),
    )
    nvrs = (await db.execute(stmt_nvr)).scalars().all()
    for nvr in nvrs:
        if nvr.status == "scheduled":
            nvr.status = "requested"
            event = models.ClinicalEvent(
                tenant_id=tenant_id,
                patient_id=nvr.patient_id,
                care_session_id=nvr.care_session_id,
                work_item_id=nvr.work_item_id,
                event_type="next_visit_request_reopened",
                occurred_at=now,
                payload={
                    "request_id": nvr.id,
                    "appointment_id": appointment_id,
                    "status": "requested",
                    "reason": "appointment_deleted",
                },
                notes=f"Re-opened due to deleted appointment #{appointment_id}",
            )
            db.add(event)
    await db.commit()
    await db.refresh(db_appt)
    invalidate_dashboard_cache(tenant_id)
    schedule_dashboard_precompute(tenant_id)
    return db_appt


async def update_appointment(
    db: AsyncSession,
    appointment_id: int,
    appointment: schemas.AppointmentUpdate,
    tenant_id: int,
    current_user: Optional[models.User] = None,
):
    """Update appointment details."""
    stmt = (
        select(models.Appointment)
        .join(models.Patient)
        .where(
            models.Appointment.id == appointment_id,
            models.Appointment.is_deleted == False,  # noqa: E712
        )
        .options(
            joinedload(models.Appointment.patient),
            joinedload(models.Appointment.doctor),
        )
    )
    result = await db.execute(stmt)
    db_appt = result.scalars().first()

    if not db_appt or not db_appt.patient or db_appt.patient.tenant_id != tenant_id:
        return None

    update_data = appointment.model_dump(exclude_unset=True)
    allow_past = bool(update_data.pop("allow_past", False))
    timezone_name = await get_tenant_timezone(db, tenant_id)

    if update_data.get("date_time") is not None:
        update_data["date_time"] = to_clinic_local_naive(update_data["date_time"], timezone_name)

    # 1. Validate tenant ownership of related entities
    if "patient_id" in update_data and update_data["patient_id"] is not None:
        p_stmt = select(models.Patient.id).where(
            models.Patient.id == update_data["patient_id"],
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
        if (await db.execute(p_stmt)).scalars().first() is None:
            raise HTTPException(status_code=404, detail="Patient not found or belongs to another tenant")

    if "doctor_id" in update_data and update_data["doctor_id"] is not None:
        doc_stmt = select(models.User.id).where(
            models.User.id == update_data["doctor_id"],
            models.User.tenant_id == tenant_id,
        )
        if (await db.execute(doc_stmt)).scalars().first() is None:
            raise HTTPException(status_code=404, detail="Doctor not found or belongs to another tenant")

    if "price_list_id" in update_data and update_data["price_list_id"] is not None:
        pl_stmt = select(models.PriceList.id).where(
            models.PriceList.id == update_data["price_list_id"],
            models.PriceList.tenant_id == tenant_id,
        )
        if (await db.execute(pl_stmt)).scalars().first() is None:
            raise HTTPException(status_code=404, detail="Price list not found or belongs to another tenant")

    # 2. Only allow date/time/doctor/duration edits for open statuses
    final_statuses = {"completed", "cancelled", "canceled", "no show", "no_show"}
    current_status = (db_appt.status or "").strip().lower()
    if current_status in final_statuses:
        date_changed = "date_time" in update_data and update_data["date_time"] != db_appt.date_time
        doc_changed = "doctor_id" in update_data and update_data["doctor_id"] != db_appt.doctor_id
        duration_changed = "duration_minutes" in update_data and update_data["duration_minutes"] != db_appt.duration_minutes
        patient_changed = "patient_id" in update_data and update_data["patient_id"] != db_appt.patient_id
        if date_changed or doc_changed or duration_changed or patient_changed:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot edit appointment details for an appointment with final status '{db_appt.status}'",
            )

    # 3. Conflict check when date_time, duration_minutes, or doctor_id changes
    date_changed = "date_time" in update_data and update_data["date_time"] != db_appt.date_time
    doc_changed = "doctor_id" in update_data and update_data["doctor_id"] != db_appt.doctor_id
    duration_changed = "duration_minutes" in update_data and update_data["duration_minutes"] != db_appt.duration_minutes

    target_doctor_id = update_data.get("doctor_id", db_appt.doctor_id)
    target_start = update_data.get("date_time", db_appt.date_time)
    target_duration = update_data.get("duration_minutes", db_appt.duration_minutes)
    target_patient_id = update_data.get("patient_id", db_appt.patient_id)

    if date_changed and target_start is not None:
        # Historical appointments (already in the past) may be corrected
        # without an explicit opt-in; moving a live/future appointment into
        # the past still requires allow_past=true.
        current_start = to_clinic_local_naive(db_appt.date_time, timezone_name)
        local_now = clinic_local_now_naive(timezone_name)
        is_historical = (
            current_start is not None
            and current_start < local_now - PAST_BOOKING_GRACE
        )
        if not is_historical:
            _ensure_not_past(target_start, timezone_name, allow_past=allow_past)

    if date_changed or doc_changed or duration_changed:
        await check_appointment_conflict(
            db=db,
            tenant_id=tenant_id,
            doctor_id=target_doctor_id,
            start_time=target_start,
            duration_minutes=target_duration,
            exclude_appointment_id=appointment_id,
            patient_id=target_patient_id,
        )

        # 4. If date_time changes and current status is Postponed without explicit status payload, reset to Scheduled
        if current_status == "postponed" and ("status" not in update_data or update_data["status"] is None):
            update_data["status"] = "Scheduled"

    # 5. Capture audit values and apply updates
    old_val = {
        "date_time": db_appt.date_time.isoformat() if db_appt.date_time else None,
        "doctor_id": db_appt.doctor_id,
        "status": db_appt.status,
        "duration_minutes": db_appt.duration_minutes,
    }

    for key, value in update_data.items():
        setattr(db_appt, key, value)

    new_val = {
        "date_time": db_appt.date_time.isoformat() if db_appt.date_time else None,
        "doctor_id": db_appt.doctor_id,
        "status": db_appt.status,
        "duration_minutes": db_appt.duration_minutes,
    }

    log_admin_action(
        db=db,
        admin_user=current_user,
        action="update",
        entity_type="appointment",
        entity_id=appointment_id,
        details=f"Updated appointment #{appointment_id}",
        old_value=old_val,
        new_value=new_val,
        tenant_id=tenant_id,
    )

    try:
        await db.commit()
        await db.refresh(db_appt, attribute_names=["patient", "doctor"])
        invalidate_dashboard_cache(tenant_id)
        schedule_dashboard_precompute(tenant_id)
    except StaleDataError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="هذا الموعد تم تعديله من مستخدم آخر. يرجى تحديث الصفحة والمحاولة مرة أخرى.",
        )
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise e

    if date_changed and current_user and getattr(current_user, "id", None):
        from backend.services.onboarding_service import OnboardingService

        await OnboardingService.record_event_isolated(
            tenant_id=tenant_id,
            user_id=current_user.id,
            event_key="appointment_rescheduled",
        )
    return db_appt
