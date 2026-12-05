from typing import Dict, Optional, Set
from sqlalchemy import or_
from ... import models
from .base import BaseHandler

# Security
from ..tools.security import risk_level, RiskLevel

# Services
from ...services.clinical_service import ClinicalService
from ...services.scribe_service import ScribeService
from ...services.patient_service import PatientService
from backend.services.visibility_service import get_visibility_service
from backend.core.permissions import Permission, has_permission
from ..read_provenance import (
    STATE_AMBIGUOUS,
    STATE_OK,
    build_provenance,
    money_envelope,
    text_envelope,
)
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
        role = getattr(self.user, "role", "guest")
        can_view_finance = has_permission(role, Permission.RECEIVABLE_READ)
        if not can_view_finance:
            # Protected roles must not receive raw per-row clinical costs even
            # before the read projection boundary (provider text / egress).
            treatments = [
                {k: v for k, v in t.items() if k != "cost"} if isinstance(t, dict) else t
                for t in (treatments or [])
            ]
        return {
            "message": f"آخر العلاجات: {len(treatments)} علاج",
            "treatments": treatments,
            "provenance": build_provenance(
                "get_recent_treatments",
                status=STATE_OK,
                source_refs=[{"kind": "treatment", "id": t["id"]} for t in treatments if isinstance(t.get("id"), int)],
            ),
            "display": {
                "items": [
                    {
                        "procedure": text_envelope(t.get("procedure"), authorized=True),
                        "cost": money_envelope(t.get("cost"), authorized=can_view_finance),
                    }
                    for t in treatments
                ]
            },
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
        role = getattr(self.user, "role", "guest")
        can_view_finance = has_permission(role, Permission.RECEIVABLE_READ)
        if not can_view_finance:
            orders = [
                {k: v for k, v in o.items() if k != "cost"} if isinstance(o, dict) else o
                for o in (orders or [])
            ]
        return {
            "message": f"طلبات المعمل: {len(orders)} طلب",
            "orders": orders,
            "provenance": build_provenance(
                "get_lab_orders",
                status=STATE_OK,
                period={"scope": "status", "status": status},
            ),
            "display": {
                "items": [
                    {
                        "work_type": text_envelope(o.get("work_type"), authorized=True),
                        "status": text_envelope(o.get("status"), authorized=True),
                        "cost": money_envelope(o.get("cost"), authorized=can_view_finance),
                    }
                    for o in orders
                ]
            },
        }

    @risk_level(RiskLevel.WRITE)
    async def record_medical_note(self, params: Dict) -> Dict:
        """Record note from voice or text (T009 truthful outcomes)."""
        patient_name = params.get("patient_name", "")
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

        patient = await self._find_single_patient(patient_name) if patient_name else None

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
        """Refuse direct unconfirmed tooth status writes; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "تحديث حالة السن يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }

    @risk_level(RiskLevel.CRITICAL)
    async def add_treatment_voice(self, params: Dict) -> Dict:
        """Refuse direct unconfirmed treatment writes; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "إضافة العلاج تتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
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
                # Dictation analysis is a draft aid, never a real clinic report.
                "provenance": build_provenance(
                    "parse_medical_dictation",
                    source="scribe:dictation_analysis",
                    status=STATE_AMBIGUOUS,
                    detail={"interpretation": "draft_only_not_a_clinical_report"},
                ),
                "display": {
                    "analysis": {
                        "state": STATE_AMBIGUOUS,
                        "value": None,
                        "note": "تحليل أولي من الإملاء؛ ليس تقريراً سريرياً معتمداً.",
                    }
                },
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
