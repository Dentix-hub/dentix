"""24-hour late lab-work Web Push scheduler (Phase 3, deferred from Phase 1A O3).

Gated by ``lab_late_badge`` and deduplicated per ``(tenant_id, order_id, local_date)``.
Emits content-free ``lab.late_work.push`` outbox events (zero PHI).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import logging

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.clinical.lab_alerts import (
    LATE_LAB_STATUSES,
    upcoming_window_local_naive,
)
from backend.clinical.lab_fsm import safe_normalize_status
from backend.crud.appointment import NON_CONFLICTING_STATUSES
from backend.services.event_service import event_service
from backend.services.feature_service import FeatureFlagService
from backend.services.lab_fsm_flags import FEATURE_FLAG_LAB_LATE_BADGE

logger = logging.getLogger("smart_clinic.events")

LAB_LATE_PUSH_EVENT_TYPE = "lab.late_work.push"


async def schedule_due_lab_late_pushes(
    db: AsyncSession,
    *,
    now_utc: datetime | None = None,
) -> int:
    """Enqueue deduplicated ``lab.late_work.push`` outbox events for active clinics."""
    tenants = (
        await db.execute(
            select(models.Tenant).where(
                models.Tenant.is_active == True,  # noqa: E712
                models.Tenant.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().all()

    emitted = 0
    for tenant in tenants:
        enabled = await FeatureFlagService.is_feature_enabled(
            db, FEATURE_FLAG_LAB_LATE_BADGE, tenant.id
        )
        if not enabled:
            continue

        window_start, window_end = upcoming_window_local_naive(
            getattr(tenant, "timezone", None),
            now_utc=now_utc,
        )
        local_date = window_start.date().isoformat()

        appt_stmt = (
            select(
                models.Appointment.id,
                models.Appointment.patient_id,
                models.Appointment.doctor_id,
            )
            .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                models.Patient.tenant_id == tenant.id,
                models.Patient.is_deleted == False,  # noqa: E712
                or_(
                    models.Appointment.tenant_id == tenant.id,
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
        appt_rows = (await db.execute(appt_stmt)).all()
        if not appt_rows:
            continue

        doctors_by_patient: dict[int, set[int]] = defaultdict(set)
        first_appt_by_patient: dict[int, int] = {}
        for appt_id, patient_id, doctor_id in appt_rows:
            if patient_id is None:
                continue
            first_appt_by_patient.setdefault(int(patient_id), int(appt_id))
            if doctor_id is not None:
                doctors_by_patient[int(patient_id)].add(int(doctor_id))

        patient_ids = sorted(first_appt_by_patient)
        if not patient_ids:
            continue

        orders = (
            await db.execute(
                select(models.LabOrder)
                .where(
                    models.LabOrder.tenant_id == tenant.id,
                    models.LabOrder.patient_id.in_(patient_ids),
                )
                .order_by(models.LabOrder.id.asc())
            )
        ).scalars().all()

        seen_orders: set[int] = set()
        for order in orders:
            if order.id in seen_orders:
                continue
            normalized_status = safe_normalize_status(order.status)
            if normalized_status is None or normalized_status not in LATE_LAB_STATUSES:
                continue
            seen_orders.add(order.id)

            dedup_key = f"lab_late_push:{tenant.id}:{order.id}:{local_date}"

            already_processed = (
                await db.execute(
                    select(models.ProcessedEvent.id).where(
                        models.ProcessedEvent.idempotency_key == dedup_key
                    )
                )
            ).first()
            if already_processed is not None:
                continue

            already_queued = (
                await db.execute(
                    select(models.DomainEvent.id).where(
                        models.DomainEvent.event_type == LAB_LATE_PUSH_EVENT_TYPE,
                        models.DomainEvent.aggregate_id == dedup_key,
                        models.DomainEvent.status.in_(("pending", "processing", "completed")),
                    )
                )
            ).first()
            if already_queued is not None:
                continue

            event_service.emit_event(
                db,
                event_type=LAB_LATE_PUSH_EVENT_TYPE,
                aggregate_type="lab_order_alert",
                aggregate_id=dedup_key,
                payload={
                    "order_id": order.id,
                    "appointment_id": first_appt_by_patient.get(order.patient_id),
                    "local_date": local_date,
                    "dedup_key": dedup_key,
                    "doctor_user_ids": sorted(doctors_by_patient.get(order.patient_id, ())),
                },
                tenant_id=tenant.id,
            )
            emitted += 1

    if emitted:
        await db.commit()
        logger.info("Scheduled %s lab.late_work.push outbox event(s)", emitted)
    return emitted
