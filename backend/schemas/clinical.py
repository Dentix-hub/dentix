"""Clinical/treatment-related schemas."""

import json
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Optional, Literal
from datetime import datetime
from decimal import Decimal
from .patient import PatientSummary
from .laboratory import LabOrder, LabOrderCreate
from .procedure_chart_style import ProcedureChartStyleEmbedded
from backend.core.money import NonNegativeMoney

ALLOWED_APPOINTMENT_STATUSES = {
    "scheduled": "Scheduled",
    "waiting": "Waiting",
    "in-chair": "In-Chair",
    "in chair": "In-Chair",
    "in_chair": "In-Chair",
    "in progress": "In Progress",
    "in_progress": "In Progress",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "no show": "No Show",
    "no_show": "No Show",
    "postponed": "Postponed",
    "confirmed": "Confirmed",
    "arrived": "Arrived",
}


def validate_appointment_status_value(value: str) -> str:
    key = value.strip().lower()
    if key not in ALLOWED_APPOINTMENT_STATUSES:
        raise ValueError(f"Invalid appointment status: '{value}'")
    return ALLOWED_APPOINTMENT_STATUSES[key]


class AppointmentBase(BaseModel):
    patient_id: int
    date_time: datetime
    duration_minutes: int = 30
    status: str = "Scheduled"
    notes: Optional[str] = None
    doctor_id: Optional[int] = None
    price_list_id: Optional[int] = None


class AppointmentUpdate(BaseModel):
    patient_id: Optional[int] = None
    date_time: Optional[datetime] = None
    duration_minutes: Optional[int] = Field(None, gt=0, le=1440)
    status: Optional[str] = None
    notes: Optional[str] = None
    doctor_id: Optional[int] = None
    price_list_id: Optional[int] = None
    # Explicit opt-in for rescheduling/backfilling historical appointments.
    allow_past: bool = False

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return validate_appointment_status_value(v)


class AppointmentCreate(AppointmentBase):
    duration_minutes: int = Field(30, gt=0, le=1440)
    status: str = "Scheduled"
    # Explicit opt-in for recording historical appointments.
    allow_past: bool = False

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        return validate_appointment_status_value(v)

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "patient_id": 1,
                    "date_time": "2026-04-15T10:00:00",
                    "status": "Scheduled",
                    "notes": "Regular checkup",
                    "doctor_id": 2,
                }
            ]
        }
    )


class Appointment(AppointmentBase):
    id: int
    date_time: Optional[datetime] = None  # Safe retrieval
    patient: Optional[PatientSummary] = None
    patient_name: Optional[str] = None
    doctor_name: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class ToothStatusBase(BaseModel):
    patient_id: int
    tooth_number: int
    condition: str
    notes: Optional[str] = None
    surface: Optional[str] = None
    surfaces: Optional[list[str]] = None
    tooth_key: Optional[str] = None

    @model_validator(mode="after")
    def validate_tooth_status(self):
        valid_surfaces = {"M", "D", "O", "I", "B", "L", "P"}
        if self.surfaces:
            normalized = []
            for s in self.surfaces:
                s_clean = s.strip().upper()
                if s_clean not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{s}'. Allowed: {sorted(valid_surfaces)}")
                if s_clean not in normalized:
                    normalized.append(s_clean)
            self.surfaces = normalized
            if not self.surface:
                self.surface = "".join(sorted(normalized))
        elif self.surface:
            letters = [c.upper() for c in self.surface.replace(",", "").replace(" ", "").strip()]
            for c in letters:
                if c not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{c}'. Allowed: {sorted(valid_surfaces)}")
            self.surfaces = sorted(list(set(letters)))
            self.surface = "".join(self.surfaces)

        if not self.tooth_key and self.tooth_number is not None:
            self.tooth_key = str(self.tooth_number)
        return self


class ToothStatusCreate(ToothStatusBase):
    pass


class ToothStatus(ToothStatusBase):
    id: int

    model_config = ConfigDict(from_attributes=True)


TargetRole = Literal["abutment", "pontic", "retainer"]


class TreatmentBase(BaseModel):
    patient_id: int
    tooth_number: Optional[int] = None
    tooth_numbers: Optional[str] = None
    target_roles: Optional[dict[str, TargetRole]] = None
    tooth_key: Optional[str] = None
    target_kind: Optional[str] = "tooth"
    surface: Optional[str] = None
    surfaces: Optional[list[str]] = None
    diagnosis: Optional[str] = None
    procedure: Optional[str] = None
    lab_choice: Optional[Literal["external_lab", "in_clinic"]] = None
    doctor_id: Optional[int] = None
    cost: NonNegativeMoney
    discount: Optional[NonNegativeMoney] = Decimal("0.00")
    canal_count: Optional[int] = None
    canal_lengths: Optional[str] = None
    sessions: Optional[str] = None
    complications: Optional[str] = None
    notes: Optional[str] = None
    status: str = "Done"  # Pending, In Progress, Done

    @model_validator(mode="after")
    def validate_treatment_rules(self):
        if self.discount is None:
            self.discount = Decimal("0.00")
        if self.discount > self.cost:
            raise ValueError("discount cannot exceed treatment cost")

        valid_surfaces = {"M", "D", "O", "I", "B", "L", "P"}
        if self.surfaces:
            normalized = []
            for s in self.surfaces:
                s_clean = s.strip().upper()
                if s_clean not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{s}'. Allowed: {sorted(valid_surfaces)}")
                if s_clean not in normalized:
                    normalized.append(s_clean)
            self.surfaces = normalized
            if not self.surface:
                self.surface = "".join(sorted(normalized))
            self.target_kind = "surface"
        elif self.surface:
            letters = [c.upper() for c in self.surface.replace(",", "").replace(" ", "").strip()]
            for c in letters:
                if c not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{c}'. Allowed: {sorted(valid_surfaces)}")
            self.surfaces = sorted(list(set(letters)))
            self.surface = "".join(self.surfaces)
            self.target_kind = "surface"

        if self.tooth_numbers is not None:
            seen_teeth: set[str] = set()
            normalized_teeth: list[str] = []
            for raw in str(self.tooth_numbers).split(","):
                tok = raw.strip()
                if tok and tok not in seen_teeth:
                    seen_teeth.add(tok)
                    normalized_teeth.append(tok)
            self.tooth_numbers = ", ".join(normalized_teeth) if normalized_teeth else None
            if normalized_teeth and self.tooth_number is None and normalized_teeth[0].isdigit():
                self.tooth_number = int(normalized_teeth[0])
                if not self.tooth_key:
                    self.tooth_key = normalized_teeth[0]

        if self.tooth_number is not None and not self.tooth_key:
            self.tooth_key = str(self.tooth_number)
        elif self.tooth_key and self.tooth_number is None:
            try:
                self.tooth_number = int(self.tooth_key)
            except ValueError:
                pass
        if self.target_roles is not None:
            cleaned_roles: dict[str, TargetRole] = {}
            for k, v in self.target_roles.items():
                k_clean = str(k).strip()
                if k_clean and v is not None:
                    cleaned_roles[k_clean] = v
            self.target_roles = cleaned_roles or None
        return self


class ConsumedMaterialItem(BaseModel):
    material_id: int
    quantity: float = Field(gt=0)
    session_id: Optional[int] = None
    weight_score: Optional[float] = 1.0
    is_manual_override: Optional[bool] = False
    material_type: Optional[str] = None
    category_id: Optional[int] = None


class TreatmentCreate(TreatmentBase):
    idempotency_key: Optional[str] = Field(None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    lab_order: Optional[LabOrderCreate] = None
    consumedMaterials: Optional[list[ConsumedMaterialItem]] = None
    skip_stock_check: Optional[bool] = False
    price_list_id: Optional[int] = None
    clinical_work_item_id: Optional[int] = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "patient_id": 1,
                    "procedure": "Composite Filling",
                    "cost": 500.0,
                    "diagnosis": "Dental Caries",
                    "tooth_number": 14,
                    "surface": "MOD",
                    "doctor_id": 2,
                    "notes": "Mesio-occluso-distal composite",
                    "consumedMaterials": [
                        {"material_id": 1, "quantity": 1.0}
                    ],
                }
            ]
        }
    )


class ToothProcedureItem(BaseModel):
    """Single procedure specification within a multi-procedure tooth treatment."""
    procedure: str
    lab_choice: Optional[Literal["external_lab", "in_clinic"]] = None
    lab_order: Optional[LabOrderCreate] = None
    idempotency_key: Optional[str] = Field(None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    cost: NonNegativeMoney = Decimal("0.00")
    discount: NonNegativeMoney = Decimal("0.00")
    diagnosis: Optional[str] = None
    surface: Optional[str] = None
    surfaces: Optional[list[str]] = None
    canal_count: Optional[int] = None
    canal_lengths: Optional[str] = None
    sessions: Optional[str] = None
    complications: Optional[str] = None
    notes: Optional[str] = None
    status: str = "Done"
    consumedMaterials: Optional[list[ConsumedMaterialItem]] = None
    skip_stock_check: Optional[bool] = False
    price_list_id: Optional[int] = None

    @model_validator(mode="after")
    def validate_procedure_item(self):
        if self.discount > self.cost:
            raise ValueError("discount cannot exceed procedure cost")
        valid_surfaces = {"M", "D", "O", "I", "B", "L", "P"}
        if self.surfaces:
            normalized = []
            for s in self.surfaces:
                s_clean = s.strip().upper()
                if s_clean not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{s}'. Allowed: {sorted(valid_surfaces)}")
                if s_clean not in normalized:
                    normalized.append(s_clean)
            self.surfaces = normalized
            if not self.surface:
                self.surface = "".join(sorted(normalized))
        elif self.surface:
            letters = [c.upper() for c in self.surface.replace(",", "").replace(" ", "").strip()]
            for c in letters:
                if c not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{c}'. Allowed: {sorted(valid_surfaces)}")
            self.surfaces = sorted(list(set(letters)))
            self.surface = "".join(self.surfaces)
        return self


class MultiToothItem(BaseModel):
    """Single tooth target within a multi-tooth treatment request."""
    tooth_number: int
    surface: Optional[str] = None
    surfaces: Optional[list[str]] = None
    target_kind: Optional[str] = None
    target_role: Optional[TargetRole] = None
    idempotency_key: Optional[str] = Field(None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def validate_item_surfaces(self):
        valid_surfaces = {"M", "D", "O", "I", "B", "L", "P"}
        if self.surfaces:
            normalized = []
            for s in self.surfaces:
                s_clean = s.strip().upper()
                if s_clean not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{s}'. Allowed: {sorted(valid_surfaces)}")
                if s_clean not in normalized:
                    normalized.append(s_clean)
            self.surfaces = normalized
            if not self.surface:
                self.surface = "".join(sorted(normalized))
            self.target_kind = "surface"
        elif self.surface:
            letters = [c.upper() for c in self.surface.replace(",", "").replace(" ", "").strip()]
            for c in letters:
                if c not in valid_surfaces:
                    raise ValueError(f"Invalid surface code '{c}'. Allowed: {sorted(valid_surfaces)}")
            self.surfaces = sorted(list(set(letters)))
            self.surface = "".join(self.surfaces)
            self.target_kind = "surface"
        elif not self.target_kind:
            self.target_kind = "tooth"
        return self


class MultiToothTreatmentCreate(BaseModel):
    """Payload to record a single procedure across multiple teeth with an optional combined lab order."""
    patient_id: int
    teeth: list[MultiToothItem] = Field(..., min_length=1, max_length=32)
    procedure: str = Field(..., min_length=1)
    diagnosis: Optional[str] = ""
    cost: NonNegativeMoney = Decimal("0.00")
    discount: NonNegativeMoney = Decimal("0.00")
    doctor_id: Optional[int] = None
    date: Optional[datetime] = None
    canal_count: Optional[int] = None
    canal_lengths: Optional[str] = None
    sessions: Optional[str] = None
    complications: Optional[str] = None
    notes: Optional[str] = None
    status: str = "Done"
    lab_choice: Optional[Literal["external_lab", "in_clinic"]] = None
    lab_order: Optional[LabOrderCreate] = None
    combine_treatment: bool = True
    target_roles: Optional[dict[str, TargetRole]] = None
    consumedMaterials: Optional[list[ConsumedMaterialItem]] = None
    skip_stock_check: Optional[bool] = False
    price_list_id: Optional[int] = None
    idempotency_key: Optional[str] = Field(None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def validate_multi_tooth(self):
        if not self.procedure.strip():
            raise ValueError("Procedure name cannot be empty")
        if self.discount > self.cost:
            raise ValueError("discount cannot exceed procedure cost")
        tooth_numbers = [item.tooth_number for item in self.teeth]
        if len(set(tooth_numbers)) != len(tooth_numbers):
            raise ValueError("لا يمكن تكرار نفس السن في نفس الطلب")
        return self


class ToothMultiProcedureCreate(BaseModel):
    """Payload to record multiple procedures and optional findings on a single tooth."""
    patient_id: int
    tooth_number: int
    tooth_key: Optional[str] = None
    procedures: list[ToothProcedureItem] = Field(..., min_length=1)
    doctor_id: Optional[int] = None
    notes: Optional[str] = None

    @model_validator(mode="after")
    def validate_tooth(self):
        if not self.tooth_key:
            self.tooth_key = str(self.tooth_number)
        return self


class ToothFindingItem(BaseModel):
    """Single clinical finding specification on a tooth (e.g. CARIES, FRACTURE)."""
    finding_code: str
    surface: Optional[str] = None
    surfaces: Optional[list[str]] = None
    severity: Optional[str] = None
    notes: Optional[str] = None

    @model_validator(mode="after")
    def validate_finding_surfaces(self):
        valid_surfaces = {"M", "D", "O", "I", "B", "L", "P"}
        if self.surfaces:
            normalized = [s.strip().upper() for s in self.surfaces if s.strip().upper() in valid_surfaces]
            self.surfaces = sorted(list(set(normalized)))
            if not self.surface:
                self.surface = "".join(self.surfaces)
        elif self.surface:
            letters = [c.upper() for c in self.surface.replace(",", "").replace(" ", "").strip() if c.upper() in valid_surfaces]
            self.surfaces = sorted(list(set(letters)))
            self.surface = "".join(self.surfaces)
        return self


class ToothFindingCreate(BaseModel):
    """Payload to record one or more clinical findings on a tooth."""
    patient_id: int
    tooth_number: int
    tooth_key: Optional[str] = None
    findings: list[ToothFindingItem] = Field(..., min_length=1)
    doctor_id: Optional[int] = None
    notes: Optional[str] = None

    @model_validator(mode="after")
    def validate_tooth(self):
        if not self.tooth_key:
            self.tooth_key = str(self.tooth_number)
        return self


class ToothSymptomCreate(BaseModel):
    """Payload to record symptoms on a tooth (e.g. PAIN, sensitivity)."""
    patient_id: int
    tooth_number: int
    tooth_key: Optional[str] = None
    symptom: str
    severity: Optional[str] = "moderate"
    notes: Optional[str] = None
    doctor_id: Optional[int] = None

    @model_validator(mode="after")
    def validate_tooth(self):
        if not self.tooth_key:
            self.tooth_key = str(self.tooth_number)
        return self


class TreatmentSessionBase(BaseModel):
    treatment_id: int
    notes: Optional[str] = None
    session_date: Optional[datetime] = None
    next_session_date: Optional[datetime] = None


class TreatmentSessionCreate(TreatmentSessionBase):
    pass


class TreatmentSession(TreatmentSessionBase):
    id: int
    session_date: datetime

    model_config = ConfigDict(from_attributes=True)


class Treatment(TreatmentBase):
    id: int
    date: Optional[datetime] = None
    consumedMaterials: Optional[list[ConsumedMaterialItem]] = None
    treatment_sessions: Optional[list[TreatmentSession]] = None
    work_item_id: Optional[int] = None
    work_item_version_id: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)


class ToothClinicalRecordResponse(BaseModel):
    """Response returned when recording multi-procedure, findings, or symptoms."""
    patient_id: int
    tooth_number: int
    tooth_key: str
    treatments: list[Treatment] = Field(default_factory=list)
    work_item_ids: list[int] = Field(default_factory=list)
    event_ids: list[int] = Field(default_factory=list)
    message: str = "Clinical record saved successfully"


class MultiToothTreatmentResponse(BaseModel):
    """Response returned when recording a procedure across multiple teeth atomically."""
    patient_id: int
    teeth: list[int] = Field(default_factory=list)
    treatments: list[Treatment] = Field(default_factory=list)
    lab_order: Optional[LabOrder] = None
    message: str = "Multi-tooth treatments recorded successfully"


class ProcedureBase(BaseModel):
    name: str
    price: NonNegativeMoney
    code: Optional[str] = None
    category: Optional[str] = None


class ProcedureCreate(ProcedureBase):
    price: NonNegativeMoney


class Procedure(ProcedureBase):
    id: int
    tenant_id: Optional[int] = None
    canonical_code: Optional[str] = None
    requires_lab: bool = False
    chart_style: Optional[ProcedureChartStyleEmbedded] = None

    model_config = ConfigDict(from_attributes=True)


class PrescriptionBase(BaseModel):
    patient_id: int
    medications: str
    notes: Optional[str] = None
    date: Optional[datetime] = None


class PrescriptionCreate(PrescriptionBase):
    @field_validator("medications")
    @classmethod
    def validate_medications_non_empty(cls, v: str) -> str:
        trimmed = (v or "").strip()
        if not trimmed:
            raise ValueError("At least one medication is required")
        try:
            parsed = json.loads(trimmed)
        except json.JSONDecodeError:
            return trimmed

        if isinstance(parsed, list):
            cleaned = []
            for item in parsed:
                if isinstance(item, str):
                    if item.strip():
                        cleaned.append(item.strip())
                elif isinstance(item, dict):
                    name = str(item.get("name") or item.get("drug") or "").strip()
                    dose = str(item.get("dose") or "").strip()
                    if name:
                        cleaned.append({**item, "name": name, "dose": dose})
            if not cleaned:
                raise ValueError("At least one valid medication is required")
            return json.dumps(cleaned, ensure_ascii=False)

        if isinstance(parsed, dict):
            name = str(parsed.get("name") or parsed.get("drug") or "").strip()
            if not name:
                raise ValueError("At least one valid medication is required")
            return trimmed

        raise ValueError("Invalid medications format")


class Prescription(PrescriptionBase):
    id: int
    date: datetime

    model_config = ConfigDict(from_attributes=True)


class PrescriptionPatientInfo(BaseModel):
    id: int
    name: str


class PrescriptionClinicInfo(BaseModel):
    doctor_name: Optional[str] = None
    doctor_title: Optional[str] = None
    clinic_address: Optional[str] = None
    clinic_phone: Optional[str] = None


class PrescriptionPrint(BaseModel):
    """Server-authoritative print DTO; the client renders it verbatim."""
    prescription: Prescription
    patient: PrescriptionPatientInfo
    clinic: PrescriptionClinicInfo


class SavedMedicationBase(BaseModel):
    name: str
    strength: Optional[str] = None
    frequency: Optional[str] = None
    duration: Optional[str] = None
    default_dose: Optional[str] = None
    notes: Optional[str] = None


class SavedMedicationCreate(SavedMedicationBase):
    pass


class SavedMedication(SavedMedicationBase):
    id: int
    tenant_id: int

    model_config = ConfigDict(from_attributes=True)
