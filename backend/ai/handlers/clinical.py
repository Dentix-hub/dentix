from typing import Dict, Optional, Set
from sqlalchemy import or_, select
from ... import models
from .base import BaseHandler

# Security
from ..tools.security import risk_level, RiskLevel

# Services
from ...services.clinical_service import ClinicalService
from ...services.scribe_service import ScribeService
from ...services.patient_service import PatientService
from backend.services.visibility_service import get_visibility_service
from backend.utils.patient_search_normalization import (
    escaped_like_pattern,
    normalize_patient_name_for_search,
)


class ClinicalHandler(BaseHandler):
    """
    Handles treatments, lab orders, and medical notes.
    Refactored to use ClinicalService and ScribeService.
    """

    def __init__(self, db, user: models.User):
        super().__init__(db, user)
        self.clinical = ClinicalService(db, self.tenant_id, self.user.id)
        self.scribe = ScribeService()
        self.patient_service = PatientService(db, self.tenant_id)

    @risk_level(RiskLevel.SAFE)
    async def get_recent_treatments(self, params: Dict) -> Dict:
        """Get recent treatments."""
        patient_ids: Optional[Set[int]] = None
        if self.user.role == "doctor":
            visibility_service = get_visibility_service(self.db, self.user, self.tenant_id)
            patient_ids = await visibility_service.get_visible_patient_ids()

        treatments = await self.clinical.get_recent_treatments(patient_ids=patient_ids)
        return {
            "message": f"آخر العلاجات: {len(treatments)} علاج",
            "treatments": treatments,
        }

    @risk_level(RiskLevel.SAFE)
    async def get_lab_orders(self, params: Dict) -> Dict:
        """Get lab orders."""
        status = params.get("status", "all")
        patient_ids: Optional[Set[int]] = None
        if self.user.role == "doctor":
            visibility_service = get_visibility_service(self.db, self.user, self.tenant_id)
            patient_ids = await visibility_service.get_visible_patient_ids()

        orders = await self.clinical.get_lab_orders(status, patient_ids=patient_ids)
        return {"message": f"طلبات المعمل: {len(orders)} طلب", "orders": orders}

    @risk_level(RiskLevel.WRITE)
    async def record_medical_note(self, params: Dict) -> Dict:
        """Record note from voice or text (T009 truthful outcomes)."""
        patient_name = params.get("patient_name", "")
        patient_id = params.get("patient_id")
        spoken_note = params.get("content") or params.get("spoken_note", "")
        note_type = params.get("note_type", "general")

        if not spoken_note:
            return {
                "success": False,
                "error": "missing_note",
                "error_code": "missing_note",
                "message": "الملاحظة فارغة",
                "status": "failed",
                "saved": False,
            }

        patient = None
        if patient_id is not None and self.db is not None and hasattr(self.db, "execute"):
            try:
                pid = int(patient_id)
                stmt = select(models.Patient).where(
                    models.Patient.id == pid,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted.is_(False),
                )
                res = await self.db.execute(stmt)
                patient = res.scalar_one_or_none()
            except (ValueError, TypeError):
                pass
        elif patient_name:
            patient = await self._find_single_patient(patient_name)

        if isinstance(patient, dict):  # Returned specific error or list
            merged = dict(patient)
            merged["success"] = False
            merged["saved"] = False
            merged["status"] = "unsaved_draft"
            return merged

        if patient:
            await self.clinical.record_medical_note(patient, spoken_note, note_type)
            return {
                "success": True,
                "message": f"✅ تم تسجيل الملاحظة لـ {patient.name}",
                "action": "note_recorded",
                "status": "saved",
                "saved": True,
                "patient_name": patient.name,
            }

        if patient_name:
            return {
                "success": False,
                "error": "not_found",
                "error_code": "patient_not_found",
                "message": f"لم يتم العثور على مريض باسم '{patient_name}'. لم يتم حفظ الملاحظة.",
                "action": "unsaved_draft",
                "status": "unsaved_draft",
                "saved": False,
                "requires_patient": True,
            }

        return {
            "success": False,
            "error": "patient_required",
            "error_code": "patient_required",
            "message": f"📝 مسودة ملاحظة غير محفوظة (غير مرتبطة بمريض):\n{spoken_note}\n\n⚠️ لم يتم حفظ الملاحظة لعدم تحديد مريض. يرجى تحديد اسم المريض لحفظها في ملفه الطبي.",
            "action": "draft_created",
            "status": "unsaved_draft",
            "saved": False,
            "requires_patient": True,
        }

    @risk_level(RiskLevel.CRITICAL)
    async def update_tooth_status(self, params: Dict) -> Dict:
        """Update tooth status."""
        patient_name = params.get("patient_name", "")
        tooth_number = params.get("tooth_number")

        if not tooth_number:
            return {"error": "missing_tooth", "message": "رقم السن مطلوب"}

        patient = await self._find_single_patient(patient_name)
        if isinstance(patient, dict):
            return patient  # Error/List
        if not patient:
            return {"error": "not_found", "message": "المريض غير موجود"}

        try:
            result = await self.clinical.update_tooth_status(
                patient,
                tooth_number,
                params.get("condition", "Healthy"),
                params.get("notes", ""),
            )
            return {
                "message": f"✅ تم تحديث السن {result['fdi']} لـ {result['patient']}",
                "action": "tooth_updated",
                **result,
            }
        except ValueError as e:
            return {"error": "invalid_tooth", "message": str(e)}

    @risk_level(RiskLevel.CRITICAL)
    async def add_treatment_voice(self, params: Dict) -> Dict:
        """Add treatment from voice."""
        patient_name = params.get("patient_name", "")
        procedure = params.get("procedure", "")
        cost = float(params.get("cost", 0) or 0)

        # Handle paid amount
        paid_amount = params.get("paid_amount")
        if paid_amount:
            try:
                paid_amount = float(paid_amount)
            except (ValueError, TypeError):
                paid_amount = 0

        if not procedure:
            return {"error": "missing_procedure", "message": "الإجراء مطلوب"}

        patient = await self._find_single_patient(patient_name)
        if isinstance(patient, dict):
            return patient

        if not patient:
            # Check if it was a price check
            if cost <= 0:
                # Redirect logic (simplified)
                return {
                    "message": f"سعر {procedure}: (تحتاج لتوجيه لسجل المالية)",
                    "action": "redirect_finance",
                }

            return {
                "message": f"⚠️ لم يتم تحديد المريض للإجراء: {procedure}",
                "requires_patient": True,
            }

        # Create Treatment
        treatment = await self.clinical.add_treatment(
            patient,
            procedure,
            cost,
            params.get("tooth_number"),
            params.get("diagnosis"),
            params.get("notes"),
        )

        response_msg = f"✅ تم إضافة العلاج: {procedure}"
        if treatment.cost > 0:
            response_msg += f" ({treatment.cost})"
        else:
            response_msg += " (سيتم تحديد التكلفة لاحقاً)"

        if params.get("diagnosis"):
            response_msg += f"\n🔍 التشخيص: {params.get('diagnosis')}"

        # Add Payment if provided
        if paid_amount and paid_amount > 0:
            try:
                # Use BillingService for standard payment processing
                from ...services.billing_service import BillingService
                from ...schemas.billing import PaymentCreate

                billing_service = BillingService(self.db, self.tenant_id)
                payment_data = PaymentCreate(
                    patient_id=patient.id,
                    amount=paid_amount,
                    notes=f"دفعة تلقائية مع علاج: {procedure} [AI]",
                )
                await billing_service.create_payment(payment_data, doctor_id=self.user.id)
                response_msg += f"\n💰 تم تسجيل دفعة: {paid_amount}"
            except Exception as e:
                response_msg += f"\n⚠️ فشل تسجيل الدفعة: {str(e)}"

        tooth_input = params.get("tooth_number")
        if tooth_input:
            fdi = self.clinical._parse_tooth_number(tooth_input)
            tooth_display = f"FDI {fdi}" if fdi else tooth_input
            response_msg += f"\n🦷 السن: {tooth_display}"

        return {
            "message": response_msg,
            "action": "treatment_added",
            "treatment_id": treatment.id,
            "files_updated": ["treatments", "payments"]
            if paid_amount
            else ["treatments"],
        }

    @risk_level(RiskLevel.SAFE)
    async def parse_medical_dictation(self, params: Dict) -> Dict:
        """Parse dictation using Scribe."""
        text = params.get("dictation") or params.get("text", "")
        if not text:
            return {"error": "missing_text", "message": "النص فارغ"}

        parent_res_id = params.get("_parent_reservation_id")
        try:
            procedures = self.scribe.analyze_dictation(
                text,
                tenant_id=self.tenant_id,
                user_id=getattr(self.user, "id", None),
                parent_reservation_id=parent_res_id,
            )

            # Contextual Patient Match
            patient_info = None
            if params.get("patient_name"):
                p = await self._find_single_patient(params["patient_name"])
                if hasattr(p, "id"):
                    patient_info = {"id": p.id, "name": p.name}

            return {
                "message": f"تم تحليل {len(procedures)} إجراءات.",
                "data": procedures,
                "patient": patient_info,
                "action": "scribe_analyzed",
            }
        except Exception as e:
            return {"error": "scribe_error", "message": str(e)}

    # Helper for searching
    async def _find_single_patient(self, name: str):
        if not name:
            return None

        visibility_service = get_visibility_service(self.db, self.user, self.tenant_id)
        vis_query = await visibility_service.get_visible_patient_query()
        normalized_name = normalize_patient_name_for_search(name.strip())
        pattern = escaped_like_pattern(normalized_name)
        stmt = (
            vis_query.where(
                or_(
                    models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                    (models.Patient.name_search_normalized.is_(None) & models.Patient.name.ilike(f"%{name.strip()}%")),
                )
            ).limit(20)
        )
        res = await self.db.execute(stmt)
        patients = res.scalars().all()
        if not patients:
            return None

        if len(patients) == 1:
            return patients[0]

        # If multiple, check for EXACT match first
        exact_matches = [p for p in patients if p.name == name]
        if len(exact_matches) == 1:
            return exact_matches[0]

        return {
            "error": "multiple_patients",
            "message": f"وجدنا {len(patients)} مريض باسم '{name}'",
            "patients": [{"id": p.id, "name": p.name} for p in patients],
        }
