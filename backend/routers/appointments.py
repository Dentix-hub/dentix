"""
Appointments Router
Handles appointment scheduling and management.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError
from pydantic import TypeAdapter
from typing import Annotated, List, Optional
import os
from datetime import date, datetime, time, timedelta, timezone
import logging

from .. import schemas, crud
from backend.database import get_async_db
from backend.core.permissions import Permission, require_permission, require_super_admin
from backend.core.exceptions import TenantException
from backend.core.limiter import limiter
from backend.core.pagination import (
    CursorParams,
    MalformedCursorError,
    apply_cursor_pagination,
    build_cursor_response,
)
from backend.core.response import (
    cursor_paginated_response,
    success_response,
    StandardResponse,
)
from ..utils.audit_logger import log_admin_action
import traceback
from backend.models.system import SystemError, ErrorLevel, ErrorSource
from backend.core.logging_sanitizer import sanitize_text, sanitize_stack_trace
from backend.crud.appointment import AppointmentConflictError, PastAppointmentError
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import (
    InvalidClinicLocalTimeError,
    tenant_local_date,
    validate_and_normalize_clinic_datetime,
)

logger = logging.getLogger("smart_clinic")

router = APIRouter(prefix="/appointments", tags=["Appointments"])


def _parse_range_bound(raw: Optional[str], field_name: str, *, is_end: bool) -> Optional[datetime]:
    """Parse YYYY-MM-DD or ISO datetime into naive clinic-local half-open [start, end) bound."""
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            d = date.fromisoformat(text)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid {field_name}; expected YYYY-MM-DD or ISO datetime",
            ) from exc
        if is_end:
            return datetime.combine(d + timedelta(days=1), time.min)
        return datetime.combine(d, time.min)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}; expected YYYY-MM-DD or ISO datetime",
        ) from exc
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


@router.post(
    "",
    response_model=StandardResponse[schemas.Appointment],
    status_code=201,
    summary="Create appointment",
    description="Create a new appointment. Rejects patients outside the tenant scope. Doctors can only create for their own schedule.",
)
async def create_appointment(
    request: Request,
    appointment: schemas.AppointmentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_CREATE)),
):
    """Create a new appointment with tenant isolation enforcement."""
    tenant_id = current_user.tenant_id

    # REGRESSION (2026-06-18): Guard at the router boundary too. Belt-and-suspenders:
    # even if auth dependency somehow lets through a user with tenant_id=None,
    # we refuse here with a clear 400 rather than letting it explode as 500
    # from the RLS policy or the underlying INSERT.
    if tenant_id is None:
        raise HTTPException(
            status_code=400,
            detail="Cannot create appointment: authenticated user has no tenant assigned.",
        )

    try:
        patient = await crud.get_patient(db, appointment.patient_id, tenant_id)
        if not patient:
            raise HTTPException(status_code=404, detail="Patient not found")

        data = await crud.create_appointment(db=db, appointment=appointment, tenant_id=tenant_id)
        tz_name = await get_tenant_timezone(db, tenant_id)
        _, dst_meta = validate_and_normalize_clinic_datetime(appointment.date_time, tz_name)
        msg = "Appointment created successfully"
        if dst_meta.get("is_dst_fold"):
            msg += " (DST fold resolved deterministically to first occurrence)"
        return success_response(data=data, message=msg)
    except HTTPException:
        raise
    except InvalidClinicLocalTimeError as e:
        await db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"code": e.code, "message": str(e)},
        ) from e
    except AppointmentConflictError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except PastAppointmentError as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        await db.rollback()
        error_log = SystemError(
            level=ErrorLevel.ERROR,
            source=ErrorSource.BACKEND,
            message=sanitize_text(f"Appointment POST Error: {str(e)}", max_length=4000) or "Appointment Error",
            stack_trace=sanitize_stack_trace(traceback.format_exc(), max_length=12000),
            path=sanitize_text(str(request.url.path), max_length=2048),
            method="POST",
            user_id=current_user.id,
            tenant_id=tenant_id,
        )
        db.add(error_log)
        await db.commit()
        logger.error("Appointment Creation Failed: %s", sanitize_text(str(e)))
        raise HTTPException(status_code=500, detail="Failed to create appointment")


@router.get(
    "",
    response_model=StandardResponse[List[schemas.Appointment]],
    summary="List appointments",
    description="Get appointments for the current tenant with half-open [start, end) filters and composite keyset cursor or offset pagination.",
)
async def read_appointments(
    request: Request,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    cursor: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status: Optional[str] = None,
    doctor_id: Optional[int] = None,
    patient_id: Optional[int] = None,
    include_overlapping: bool = False,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_READ)),
):
    """Get appointments for current tenant with deterministic ordering and pagination metadata."""
    start_bound = _parse_range_bound(start_date, "start_date", is_end=False)
    end_bound = _parse_range_bound(end_date, "end_date", is_end=True)
    if start_bound is not None and end_bound is not None and end_bound < start_bound:
        raise HTTPException(status_code=400, detail="end_date must be on or after start_date")

    effective_doctor_id = current_user.id if current_user.role == "doctor" else doctor_id

    try:
        from backend import models

        # Offset mode preserved explicitly when skip > 0 without cursor (T-033).
        if cursor is None and skip > 0:
            results = await crud.get_appointments(
                db,
                current_user.tenant_id,
                skip=skip,
                limit=limit,
                doctor_id=effective_doctor_id,
                patient_id=patient_id,
                status=status,
                start_bound=start_bound,
                end_bound=end_bound,
                include_overlapping=include_overlapping,
            )
            return success_response(data=results, message="Appointments retrieved successfully")

        query = await crud.get_appointments(
            db,
            current_user.tenant_id,
            doctor_id=effective_doctor_id,
            patient_id=patient_id,
            status=status,
            start_bound=start_bound,
            end_bound=end_bound,
            include_overlapping=include_overlapping,
            return_query=True,
        )
        cursor_params = CursorParams(cursor=cursor, limit=limit)
        paginated_query = apply_cursor_pagination(
            query,
            models.Appointment,
            cursor_params,
            sort_column_name="date_time",
            sort_columns=("date_time", "id"),
            descending=True,
        )
        result = await db.execute(paginated_query)
        rows = result.scalars().all()
        if include_overlapping and start_bound is not None:
            rows = [
                r for r in rows
                if r.date_time is not None
                and (r.date_time + timedelta(minutes=int(r.duration_minutes or 30))) > start_bound
            ]

        items, next_cursor, has_more = build_cursor_response(
            rows,
            cursor_params.limit,
            sort_column_name="date_time",
            sort_columns=("date_time", "id"),
        )
        return cursor_paginated_response(
            data=items,
            limit=cursor_params.limit,
            next_cursor=next_cursor,
            has_more=has_more,
            message="Appointments retrieved successfully",
        )
    except MalformedCursorError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except HTTPException:
        raise
    except Exception as e:
        error_log = SystemError(
            level=ErrorLevel.ERROR,
            source=ErrorSource.BACKEND,
            message=sanitize_text(f"Appointment GET Error: {str(e)}", max_length=4000) or "Appointment Error",
            stack_trace=sanitize_stack_trace(traceback.format_exc(), max_length=12000),
            path=sanitize_text(str(request.url.path), max_length=2048),
            method="GET",
            user_id=current_user.id,
            tenant_id=current_user.tenant_id
        )
        db.add(error_log)
        await db.commit()
        logger.error("Appointment Fetch Failed: %s", sanitize_text(str(e)))
        raise HTTPException(status_code=500, detail="Failed to fetch appointments")


@router.get(
    "/summary",
    response_model=StandardResponse[dict],
    summary="Clinic-day appointment summary",
)
async def get_appointments_summary(
    business_date: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_READ)),
):
    """Return authoritative clinic-day counts with alias grouping."""
    from backend import models

    tenant_id = current_user.tenant_id
    tz_name = await get_tenant_timezone(db, tenant_id)
    if business_date:
        try:
            target_date = date.fromisoformat(business_date.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid business_date; expected YYYY-MM-DD") from exc
    else:
        target_date = tenant_local_date(tz_name)

    day_start = datetime.combine(target_date, time.min)
    day_end = datetime.combine(target_date + timedelta(days=1), time.min)
    stmt = (
        select(models.Appointment.status)
        .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.date_time >= day_start,
            models.Appointment.date_time < day_end,
        )
    )
    if current_user.role == "doctor":
        stmt = stmt.where(models.Appointment.doctor_id == current_user.id)

    statuses = [str(s or "").strip().lower() for s in (await db.execute(stmt)).scalars().all()]
    waiting = sum(1 for s in statuses if s in {"waiting", "arrived"})
    in_chair = sum(1 for s in statuses if s in {"in-chair", "in progress"})
    completed = sum(1 for s in statuses if s == "completed")
    cancelled = sum(1 for s in statuses if s in {"cancelled", "canceled", "no show", "no_show"})
    scheduled = len(statuses) - waiting - in_chair - completed - cancelled

    return success_response(
        data={
            "business_date": target_date.isoformat(),
            "timezone": tz_name,
            "total": len(statuses),
            "scheduled": scheduled,
            "waiting": waiting,
            "in_chair": in_chair,
            "completed": completed,
            "cancelled": cancelled,
        },
        message="Appointments summary retrieved successfully",
    )


@router.get(
    "/{appointment_id}",
    response_model=StandardResponse[schemas.Appointment],
    summary="Get appointment by ID",
)
async def read_appointment_detail(
    appointment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_READ)),
):
    """Fetch a single appointment for off-page deep links enforcing tenant & doctor scope."""
    from sqlalchemy.orm import joinedload
    from backend import models

    stmt = (
        select(models.Appointment)
        .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            models.Appointment.id == appointment_id,
            models.Patient.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Appointment.is_deleted == False,  # noqa: E712
        )
        .options(
            joinedload(models.Appointment.patient),
            joinedload(models.Appointment.doctor),
        )
    )
    if current_user.role == "doctor":
        stmt = stmt.where(models.Appointment.doctor_id == current_user.id)
    appt = (await db.execute(stmt)).scalars().first()
    if appt is None:
        raise HTTPException(status_code=404, detail="Appointment not found")
    return success_response(data=appt, message="Appointment retrieved successfully")


@router.get("/debug-errors")
async def get_debug_errors(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_super_admin),
):
    """Retrieve last 10 system errors for debugging."""
    stmt = select(SystemError).order_by(SystemError.created_at.desc()).limit(10)
    result = await db.execute(stmt)
    errors = result.scalars().all()
    return success_response(data={
        "environment": os.getenv("ENVIRONMENT", "development"),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "errors": [
            {
                "id": e.id,
                "message": e.message,
                "stack_trace": e.stack_trace,
                "created_at": e.created_at.isoformat() if e.created_at else None,
                "path": e.path,
                "method": e.method
            }
            for e in errors
        ]
    })


@router.put(
    "/{appointment_id}",
    response_model=StandardResponse[schemas.Appointment],
    summary="Update appointment",
    description="Update appointment details. Requires APPOINTMENT_UPDATE permission.",
)
async def update_appointment(
    request: Request,
    appointment_id: int,
    appointment: schemas.AppointmentUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_UPDATE)),
):
    """Update an appointment."""
    try:
        updated = await crud.update_appointment(
            db, appointment_id, appointment, current_user.tenant_id, current_user=current_user
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Appointment not found")
        return success_response(data=updated, message="Appointment updated successfully")
    except HTTPException:
        raise
    except InvalidClinicLocalTimeError as e:
        await db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"code": e.code, "message": str(e)},
        ) from e
    except AppointmentConflictError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except PastAppointmentError as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(e)) from e
    except StaleDataError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="هذا الموعد تم تعديله من مستخدم آخر. يرجى تحديث الصفحة والمحاولة مرة أخرى.",
        )
    except Exception as e:
        await db.rollback()
        logger.error("Appointment Update Failed: %s", sanitize_text(str(e)))

        try:
            error_log = SystemError(
                level=ErrorLevel.ERROR,
                source=ErrorSource.BACKEND,
                message=sanitize_text(f"Appointment PUT Error: {str(e)}", max_length=4000) or "Appointment Error",
                stack_trace=sanitize_stack_trace(traceback.format_exc(), max_length=12000),
                path=sanitize_text(str(request.url.path), max_length=2048),
                method="PUT",
                user_id=current_user.id,
                tenant_id=current_user.tenant_id
            )
            db.add(error_log)
            await db.commit()
        except Exception as log_e:
            await db.rollback()
            logger.error("Failed to log error to DB: %s", sanitize_text(str(log_e)))

        raise HTTPException(status_code=500, detail="Failed to update appointment")


@router.put(
    "/{appointment_id}/status",
    summary="Update appointment status",
    description="Change appointment status (e.g. Scheduled → Completed/Cancelled). Requires APPOINTMENT_UPDATE permission.",
)
async def update_appointment_status(
    appointment_id: int,
    status: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_UPDATE)),
):
    """Update appointment status."""
    try:
        status = schemas.clinical.validate_appointment_status_value(status)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    log_admin_action(
        db=db,
        admin_user=current_user,
        action="update",
        entity_type="appointment",
        entity_id=appointment_id,
        details=f"Status changed to '{status}'",
    )
    try:
        updated = await crud.update_appointment_status(
            db, appointment_id, status, current_user.tenant_id
        )
        if not updated:
            # The audit row was staged before CRUD so successful mutations keep
            # the existing atomic commit behavior. Roll it back when the target
            # does not exist/is not visible rather than returning a false success.
            await db.rollback()
            raise HTTPException(status_code=404, detail="Appointment not found")
        return success_response(
            data={"appointment_id": appointment_id, "status": status},
            message="Appointment status updated successfully",
        )
    except StaleDataError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="هذا الموعد تم تعديله من مستخدم آخر. يرجى تحديث الصفحة والمحاولة مرة أخرى.",
        )


@router.delete(
    "/{appointment_id}",
    summary="Delete appointment",
    description="Delete an appointment. Logs the action for audit trail. Requires APPOINTMENT_CANCEL permission.",
)
async def delete_appointment(
    appointment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.APPOINTMENT_CANCEL)),
):
    """Delete an appointment."""
    log_admin_action(
        db=db,
        admin_user=current_user,
        action="delete",
        entity_type="appointment",
        entity_id=appointment_id,
        details=f"Deleted appointment #{appointment_id}",
    )
    deleted = await crud.delete_appointment(db, appointment_id, current_user.tenant_id)
    if not deleted:
        # Clear the staged audit entry when no tenant-visible appointment was
        # actually deleted; callers must not receive a false-success response.
        await db.rollback()
        raise HTTPException(status_code=404, detail="Appointment not found")
    return success_response(
        data={"appointment_id": appointment_id},
        message="Appointment deleted successfully",
    )
