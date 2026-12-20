"""Pydantic schemas for Phase 1B Medical Alerts evaluation and confirmation audit."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from backend.clinical.medical_alert_rules import sanitize_procedure_ref

MedicalAlertKey = Literal[
    "blood_thinners_surgical",
    "pregnancy_radiograph",
    "pregnancy_restricted_drug",
    "drug_allergy",
]

MedicalAlertContext = Literal["procedure", "prescription", "radiograph"]


class MedicalAlertEvaluateRequest(BaseModel):
    patient_id: int = Field(..., gt=0)
    context: MedicalAlertContext = "procedure"
    procedure_id: int | None = Field(None, gt=0)
    procedure_code: str | None = Field(None, max_length=64)
    procedure_name: str | None = Field(None, max_length=200)
    procedure_category: str | None = Field(None, max_length=64)
    attachment_purpose: str | None = Field(None, max_length=64)
    drug_names: list[str] = Field(default_factory=list, max_length=50)


class MedicalAlertConfirmRequest(BaseModel):
    patient_id: int = Field(..., gt=0)
    alert_key: MedicalAlertKey
    procedure_ref: str = Field(..., min_length=1, max_length=128)

    @field_validator("procedure_ref")
    @classmethod
    def _validate_structured_ref(cls, value: str) -> str:
        return sanitize_procedure_ref(value)
