"""Laboratory and lab order schemas."""

from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional
from datetime import datetime
from decimal import Decimal

from backend.utils.tenant_time import utc_now_naive
from backend.core.money import NonNegativeMoney, PositiveMoney

ALLOWED_LAB_ORDER_STATUSES = {
    "pending",
    "in_progress",
    "sent",
    "sent_to_lab",
    "try_in",
    "ready",
    "received",
    "completed",
    "delivered",
    "cancelled",
}

# Canonical statuses exposed to the UI (lowercase snake_case).
CANONICAL_LAB_ORDER_STATUSES = (
    "pending",
    "in_progress",
    "try_in",
    "completed",
    "delivered",
    "cancelled",
)


def normalize_lab_order_status(value: str) -> str:
    """Normalize a lab order status to canonical lowercase snake_case.

    Accepts TitleCase, spaces, and dashes gracefully:
    ``"In Progress"`` -> ``"in_progress"``, ``"Delivered"`` -> ``"delivered"``.
    """
    normalized = "_".join((value or "").strip().lower().replace("-", "_").split())
    if normalized not in ALLOWED_LAB_ORDER_STATUSES:
        raise ValueError(f"Invalid lab order status: '{value}'")
    return normalized


class LaboratoryBase(BaseModel):
    name: str
    phone: Optional[str] = None
    address: Optional[str] = None
    contact_person: Optional[str] = None
    email: Optional[str] = None
    specialties: Optional[str] = None
    notes: Optional[str] = None


class LaboratoryCreate(LaboratoryBase):
    name: str = Field(..., min_length=1)

    @field_validator("name")
    @classmethod
    def validate_non_blank_name(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Laboratory name cannot be empty")
        return trimmed


class LaboratoryUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    contact_person: Optional[str] = None
    email: Optional[str] = None
    specialties: Optional[str] = None
    notes: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_non_blank_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Laboratory name cannot be empty")
        return trimmed


class Laboratory(LaboratoryBase):
    id: int
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LabOrderBase(BaseModel):
    patient_id: Optional[int] = None
    laboratory_id: Optional[int] = None
    work_item_id: Optional[int] = None
    treatment_id: Optional[int] = None
    work_type: str
    tooth_number: Optional[str] = None
    tooth_prescription: Optional[str] = None
    shade: Optional[str] = None
    material: Optional[str] = None
    cost: NonNegativeMoney = Decimal("0.00")
    price_to_patient: NonNegativeMoney = Decimal("0.00")
    status: str = "pending"
    notes: Optional[str] = None
    delivery_date: Optional[datetime] = None


class LabOrderCreate(LabOrderBase):
    paid_now: NonNegativeMoney = Decimal("0.00")

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: str) -> str:
        return normalize_lab_order_status(v)


class LabHandoffCreate(BaseModel):
    """Payload for 1-tap chairside lab handoff linked directly to a clinical work item (G12-M06)."""
    laboratory_id: int
    work_type: Optional[str] = None
    tooth_number: Optional[str] = None
    tooth_prescription: Optional[str] = None
    shade: Optional[str] = None
    material: Optional[str] = None
    cost: NonNegativeMoney = Decimal("0.00")
    price_to_patient: NonNegativeMoney = Decimal("0.00")
    delivery_date: Optional[datetime] = None
    notes: Optional[str] = None
    idempotency_key: Optional[str] = None


ALLOWED_CANCELLATION_SETTLEMENT_POLICIES = {
    "supplier_credit",
    "supplier_refund",
    "forfeited_cost",
}


class LabOrderUpdate(BaseModel):
    laboratory_id: Optional[int] = None
    work_item_id: Optional[int] = None
    treatment_id: Optional[int] = None
    work_type: Optional[str] = None
    tooth_number: Optional[str] = None
    tooth_prescription: Optional[str] = None
    shade: Optional[str] = None
    material: Optional[str] = None
    cost: Optional[NonNegativeMoney] = None
    price_to_patient: Optional[NonNegativeMoney] = None
    status: Optional[str] = None
    status_reason: Optional[str] = None
    is_revision: bool = False
    cancellation_settlement_policy: Optional[str] = None
    supplier_credit_amount: Optional[NonNegativeMoney] = None
    notes: Optional[str] = None
    delivery_date: Optional[datetime] = None
    received_date: Optional[datetime] = None

    @field_validator("status")
    @classmethod
    def validate_status(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return normalize_lab_order_status(v)

    @field_validator("cancellation_settlement_policy")
    @classmethod
    def validate_settlement_policy(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if cleaned not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
            raise ValueError(
                f"Invalid cancellation_settlement_policy: '{v}'. "
                f"Allowed: {sorted(ALLOWED_CANCELLATION_SETTLEMENT_POLICIES)}"
            )
        return cleaned


class LabOrderCancelRequest(BaseModel):
    settlement_decision: Optional[str] = None
    supplier_credit_amount: Optional[NonNegativeMoney] = None
    reason: Optional[str] = None

    @field_validator("settlement_decision")
    @classmethod
    def validate_decision(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if cleaned not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
            raise ValueError(
                f"Invalid settlement_decision: '{v}'. "
                f"Allowed: {sorted(ALLOWED_CANCELLATION_SETTLEMENT_POLICIES)}"
            )
        return cleaned


class LabOrder(LabOrderBase):
    id: int
    order_date: datetime
    received_date: Optional[datetime] = None
    patient_name: Optional[str] = None
    laboratory_name: Optional[str] = None
    is_existing: Optional[bool] = None
    paid_amount: NonNegativeMoney = Decimal("0.00")
    remaining_amount: NonNegativeMoney = Decimal("0.00")
    supplier_credit_amount: NonNegativeMoney = Decimal("0.00")
    cancellation_settlement_policy: Optional[str] = None
    payment_status: str = "unpaid"
    revision_count: int = 0
    allowed_next_states: Optional[list[str]] = None

    model_config = ConfigDict(from_attributes=True)


class LabPaymentBase(BaseModel):
    laboratory_id: Optional[int] = None
    lab_order_id: Optional[int] = None
    amount: PositiveMoney
    date: datetime = Field(default_factory=utc_now_naive)
    notes: Optional[str] = None
    method: str = "Cash"


class LabPaymentCreate(LabPaymentBase):
    pass


class LabPaymentAllocate(BaseModel):
    lab_order_id: int


class LabPayment(LabPaymentBase):
    id: int

    model_config = ConfigDict(from_attributes=True)
