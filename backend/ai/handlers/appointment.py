from datetime import date, datetime, time, timedelta
from typing import Dict
from sqlalchemy import and_, func, or_, select
from ... import models
from .base import BaseHandler
from backend.crud.appointment import NON_CONFLICTING_STATUSES
from backend.services.patient_service import PatientService
from backend.services.visibility_service import get_visibility_service
from ..read_provenance import build_provenance
from backend.utils.tenant_time import (
    DEFAULT_TENANT_TIMEZONE,
    appointments_overlap,
    parse_clinic_appointment_datetime,
    resolve_canonical_timezone_name,
    tenant_local_date,
)


class AppointmentHandler(BaseHandler):
    """Handles read-only appointment queries and scheduling slot suggestions."""

    def __init__(self, db, user):
        super().__init__(db, user)
        # Initialize PatientService for lookups
        self.patient_service = PatientService(db, self.tenant_id)

    async def _get_clinic_timezone(self) -> str:
        if not self.tenant_id:
            return DEFAULT_TENANT_TIMEZONE
        res = await self.db.execute(
            select(models.Tenant.timezone).where(models.Tenant.id == self.tenant_id)
        )
        tz_name = res.scalar_one_or_none()
        return resolve_canonical_timezone_name(tz_name)

    async def _resolve_target_date(self, raw_date: str | None, tz_name: str) -> date:
        text = str(raw_date or "today").strip() or "today"
        if text in {"next_week", "next week"}:
            return tenant_local_date(tz_name) + timedelta(days=7)
        parsed = parse_clinic_appointment_datetime(text, None, tz_name)
        if parsed.local_date is not None:
            return parsed.local_date
        return tenant_local_date(tz_name)

    async def get_appointments(self, params: Dict) -> Dict:
        """Get appointments for a clinic-local date."""
        tz_name = await self._get_clinic_timezone()
        target_date = await self._resolve_target_date(params.get("date", "today"), tz_name)

        # Get appointments intersected with canonical patient visibility
        vis_service = get_visibility_service(self.db, self.user, self.tenant_id)
        visible_patient_query = await vis_service.get_visible_patient_query()
        vis_sub = visible_patient_query.subquery()

        day_start = datetime.combine(target_date, time.min)
        day_end = datetime.combine(target_date + timedelta(days=1), time.min)

        stmt = (
            select(models.Appointment, vis_sub.c.name.label("visible_patient_name"))
            .join(vis_sub, models.Appointment.patient_id == vis_sub.c.id)
            .where(
                or_(
                    models.Appointment.tenant_id == self.tenant_id,
                    models.Appointment.tenant_id.is_(None),
                ),
                or_(
                    models.Appointment.is_deleted == False,  # noqa: E712
                    models.Appointment.is_deleted.is_(None),
                ),
                models.Appointment.date_time >= day_start,
                models.Appointment.date_time < day_end,
            )
        )
        if getattr(self.user, "role", None) == "doctor":
            stmt = stmt.where(models.Appointment.doctor_id == self.user.id)

        res = await self.db.execute(stmt)
        rows = res.all()

        if not rows:
            return {
                "message": f"لا توجد مواعيد في {target_date}",
                "date": str(target_date),
                "clinic_timezone": tz_name,
                "appointments": [],
                "provenance": build_provenance(
                    "get_appointments",
                    period={"scope": "clinic_local_day", "date": str(target_date), "timezone": tz_name},
                ),
            }

        appointments = [
            {
                "id": a.id,
                "patient_name": p_name or "غير معروف",
                "time": a.date_time.strftime("%H:%M"),
                "duration_minutes": getattr(a, "duration_minutes", None) or 30,
                "status": a.status,
                "notes": a.notes,
            }
            for a, p_name in sorted(rows, key=lambda x: x[0].date_time)
        ]

        return {
            "message": f"مواعيد يوم {target_date}: {len(appointments)} موعد",
            "date": str(target_date),
            "clinic_timezone": tz_name,
            "appointments": appointments,
            "provenance": build_provenance(
                "get_appointments",
                period={"scope": "clinic_local_day", "date": str(target_date), "timezone": tz_name},
                source_refs=[{"kind": "appointment", "id": a["id"]} for a in appointments if isinstance(a.get("id"), int)],
            ),
        }

    async def find_available_slots(self, params: Dict) -> Dict:
        """Suggest available appointment slots (read-only suggestion, never books)."""
        tz_name = await self._get_clinic_timezone()
        target_date = await self._resolve_target_date(params.get("date", "today"), tz_name)
        period = params.get("period", "any")

        raw_duration = params.get("duration", 30)
        slot_duration = raw_duration if isinstance(raw_duration, int) and not isinstance(raw_duration, bool) and 1 <= raw_duration <= 480 else 30

        day_start = datetime.combine(target_date, time.min)
        day_end = datetime.combine(target_date + timedelta(days=1), time.min)

        stmt = (
            select(models.Appointment)
            .outerjoin(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                or_(
                    models.Appointment.tenant_id == self.tenant_id,
                    and_(
                        models.Appointment.tenant_id.is_(None),
                        models.Patient.tenant_id == self.tenant_id,
                    ),
                ),
                or_(
                    models.Patient.id.is_(None),
                    models.Patient.is_deleted == False,  # noqa: E712
                ),
                models.Appointment.is_deleted == False,  # noqa: E712
                func.coalesce(func.lower(models.Appointment.status), "").notin_(
                    NON_CONFLICTING_STATUSES
                ),
                models.Appointment.date_time >= day_start - timedelta(days=1),
                models.Appointment.date_time < day_end,
            )
        )
        if getattr(self.user, "role", None) == "doctor":
            stmt = stmt.where(models.Appointment.doctor_id == self.user.id)
        elif params.get("doctor_id") is not None:
            stmt = stmt.where(models.Appointment.doctor_id == params.get("doctor_id"))

        res = await self.db.execute(stmt)
        existing = res.scalars().all()

        # Generate all possible slots (9 AM to 9 PM, every 30 min) using interval overlap
        all_slots = []
        start_hour, end_hour = 9, 21

        if period == "morning":
            start_hour, end_hour = 9, 12
        elif period == "afternoon":
            start_hour, end_hour = 12, 17
        elif period == "evening":
            start_hour, end_hour = 17, 21

        for hour in range(start_hour, end_hour):
            for minute in [0, 30]:
                slot_dt = datetime.combine(target_date, time(hour, minute))
                overlaps = any(
                    appointments_overlap(
                        slot_dt,
                        slot_duration,
                        appt.date_time,
                        getattr(appt, "duration_minutes", None),
                    )
                    for appt in existing
                    if getattr(appt, "date_time", None) is not None
                )
                if not overlaps:
                    all_slots.append(f"{hour:02d}:{minute:02d}")

        if not all_slots:
            return {
                "message": f"لا توجد مواعيد متاحة يوم {target_date}",
                "date": str(target_date),
                "clinic_timezone": tz_name,
                "available_slots": [],
                "suggestions_only": True,
                "suggestions": ["شوف مواعيد بكره", "شوف مواعيد الأسبوع القادم"],
                "provenance": build_provenance(
                    "find_available_slots",
                    period={"scope": "clinic_local_day", "date": str(target_date), "timezone": tz_name},
                ),
            }

        return {
            "message": f"المواعيد المتاحة يوم {target_date}: {len(all_slots)} موعد (اقتراحات متاحة فقط — لا يتم الحجز تلقائياً)",
            "date": str(target_date),
            "clinic_timezone": tz_name,
            "period": period,
            "available_slots": all_slots[:10],
            "total_available": len(all_slots),
            "suggestions_only": True,
            "suggestions": [f"احجز الساعة {all_slots[0]}"],
            "provenance": build_provenance(
                "find_available_slots",
                period={"scope": "clinic_local_day", "date": str(target_date), "timezone": tz_name, "period": period},
            ),
        }

    async def smart_book_appointment(self, params: Dict) -> Dict:
        """Refuse legacy direct booking; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "حجز الموعد يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }

    async def create_appointment(self, params: Dict) -> Dict:
        """Refuse legacy direct booking; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "حجز الموعد يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }
