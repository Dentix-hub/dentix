"""Pydantic schemas for Phase 2 Treatment Mining V1 outreach tracking."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

MiningRuleKey = Literal[
    "rct_no_crown",
    "stale_plan_item",
    "started_no_next_visit",
    "legacy_pending_treatment",
]
OutreachStatus = Literal["pending", "contacted", "booked", "converted", "dismissed"]


class OutreachCreateRequest(BaseModel):
    patient_id: int = Field(..., gt=0)
    rule_key: MiningRuleKey
    target_key: str = Field(..., min_length=1, max_length=64)
    work_item_id: Optional[int] = Field(default=None, gt=0)
    legacy_treatment_id: Optional[int] = Field(default=None, gt=0)
    estimated_value: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    status: OutreachStatus = "contacted"
    notes: Optional[str] = Field(default=None, max_length=1000)


class OutreachUpdateRequest(BaseModel):
    status: Optional[OutreachStatus] = None
    notes: Optional[str] = Field(default=None, max_length=1000)
