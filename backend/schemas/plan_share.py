"""Pydantic schemas for Phase 4B shareable treatment-plan links."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class PlanShareLinkCreateRequest(BaseModel):
    expires_in_days: int = Field(7, ge=1, le=14)
    require_phone_last4: bool = False


class PlanShareApproveRequest(BaseModel):
    phone_last4: Optional[str] = Field(None, max_length=10)
