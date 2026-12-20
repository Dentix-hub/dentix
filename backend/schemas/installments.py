"""Pydantic schemas for Phase 4A Installments."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class InstallmentPlanCreate(BaseModel):
    patient_id: int = Field(..., gt=0)
    treatment_plan_id: Optional[int] = Field(None, gt=0)
    title: str = Field("", max_length=200)
    total_amount: Decimal = Field(..., gt=0)
    down_payment: Decimal = Field(Decimal("0.00"), ge=0)
    num_installments: int = Field(..., ge=1, le=60)
    first_due_date: date
    notes: Optional[str] = Field(None, max_length=2000)


class InstallmentItemEdit(BaseModel):
    id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0)
    due_date: Optional[date] = None
    notes: Optional[str] = Field(None, max_length=255)


class InstallmentItemsUpdateRequest(BaseModel):
    items: list[InstallmentItemEdit] = Field(..., min_length=1)


class AllocationSpec(BaseModel):
    installment_item_id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0)


class InstallmentCollectRequest(BaseModel):
    amount: Decimal = Field(..., gt=0)
    payment_method: str = Field("cash", max_length=40)
    payment_date: Optional[datetime] = None
    notes: Optional[str] = Field(None, max_length=1000)
    doctor_id: Optional[int] = Field(None, gt=0)
    allocations: list[AllocationSpec] = Field(..., min_length=1)


class InstallmentAllocateExistingRequest(BaseModel):
    payment_id: int = Field(..., gt=0)
    allocations: list[AllocationSpec] = Field(..., min_length=1)
