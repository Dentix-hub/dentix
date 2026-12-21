"""Upcoming 24-hour late lab-work alerts (Phase 1A PR-D).

Purely informational, per-patient alerts for active appointments in the next
24 elapsed hours whose patient still has lab orders in ``pending`` or
``in_progress`` (including legacy aliases and NULL status).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models
from backend.clinical.lab_fsm import safe_normalize_status
from backend.crud.appointment import NON_CONFLICTING_STATUSES
from backend.services.feature_service import FeatureFlagService
from backend.services.lab_fsm_flags import FEATURE_FLAG_LAB_LATE_BADGE
from backend.services.patient_access_service import visible_patient_ids_query
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import resolve_timezone, tenant_local_now

LATE_LAB_STATUSES = frozenset({"pending", "in_progress"})


def upcoming_window_local_naive(
    timezone_name: str | None,
    *,
    now_utc: datetime | None = None,
    hours: int = 24,
) -> tuple[datetime, datetime]:
    """Return ``[start, end]`` clinic-local naive bounds for the next ``hours`` hours.

    ``Appointment.date_time`` is stored as clinic-local wall-clock time without
    tzinfo, so computing bounds from UTC + ``hours`` converted into the tenant
    IANA timezone preserves midnight and DST boundaries.
    """
    tz = resolve_timezone(timezone_name)
    now_local_aware = tenant_local_now(timezone_name, now_utc=now_utc)
    window_start = now_local_aware.replace(tzinfo=None)
    window_end = (
        (now_local_aware.astimezone(timezone.utc) + timedelta(hours=hours))
        .astimezone(tz)
        .replace(tzinfo=None)
    )
    return window_start, window_end


async def get_upcoming_late_lab_alerts(
    db: AsyncSession,
    current_user: models.User,
    *,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return per-patient late lab-work alerts for upcoming 24-hour appointments."""
    if current_user.tenant_id is None:
        return []

    enabled = await FeatureFlagService.is_feature_enabled(
        db,
        FEATURE_FLAG_LAB_LATE_BADGE,
        current_user.tenant_id,
    )
    if not enabled:
        return []

    tz_name = await get_tenant_timezone(db, current_user.tenant_id)
    window_start, window_end = upcoming_window_local_naive(tz_name, now_utc=now_utc)
    visible_ids_subq = await visible_patient_ids_query(db, current_user)

    appt_stmt = (
        select(models.Appointment, models.Patient)
        .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Patient.id.in_(visible_ids_subq),
            or_(
                models.Appointment.tenant_id == current_user.tenant_id,
                models.Appointment.tenant_id.is_(None),
            ),
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.date_time >= window_start,
            models.Appointment.date_time <= window_end,
            func.coalesce(func.lower(models.Appointment.status), "").notin_(
                NON_CONFLICTING_STATUSES
            ),
        )
        .order_by(models.Appointment.date_time.asc(), models.Appointment.id.asc())
    )
    rows = (await db.execute(appt_stmt)).all()
    if not rows:
        return []

    patient_ids = sorted({patient.id for _, patient in rows})
    orders_stmt = (
        select(models.LabOrder)
        .options(selectinload(models.LabOrder.laboratory))
        .where(
            models.LabOrder.tenant_id == current_user.tenant_id,
            models.LabOrder.patient_id.in_(patient_ids),
        )
        .order_by(
            models.LabOrder.delivery_date.asc().nullslast(),
            models.LabOrder.id.asc(),
        )
    )
    orders = (await db.execute(orders_stmt)).scalars().all()

    late_orders_by_patient: dict[int, list[tuple[models.LabOrder, str]]] = defaultdict(list)
    for order in orders:
        normalized_status = safe_normalize_status(order.status)
        if normalized_status is not None and normalized_status in LATE_LAB_STATUSES:
            late_orders_by_patient[order.patient_id].append((order, normalized_status))

    if not late_orders_by_patient:
        return []

    alerts: list[dict[str, Any]] = []
    for appt, patient in rows:
        patient_orders = late_orders_by_patient.get(patient.id)
        if not patient_orders:
            continue
        for order, normalized_status in patient_orders:
            lab = order.laboratory
            alerts.append(
                {
                    "appointment_id": appt.id,
                    "appointment_date_time": (
                        appt.date_time.isoformat() if appt.date_time else None
                    ),
                    "appointment_status": appt.status,
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "order_id": order.id,
                    "work_type": order.work_type,
                    "status": normalized_status,
                    "delivery_date": (
                        order.delivery_date.isoformat() if order.delivery_date else None
                    ),
                    "laboratory_id": order.laboratory_id,
                    "laboratory_name": lab.name if lab else None,
                    "laboratory_phone": lab.phone if lab else None,
                }
            )
    return alerts
