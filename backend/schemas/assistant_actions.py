"""Typed schemas for server-bound AI assistant action drafts & transitions (T021 / Slice A05)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ActionDraftPatchRequest(BaseModel):
    """Edit an active action draft, producing a new version and invalidating old authority."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(..., ge=1)
    parameters: Optional[Dict[str, Any]] = None
    patient_id: Optional[int] = Field(default=None, gt=0)
    care_session_id: Optional[int] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_non_empty_patch(self) -> "ActionDraftPatchRequest":
        fields_set = self.model_fields_set
        if not (fields_set & {"parameters", "patient_id", "care_session_id"}):
            raise ValueError(
                "At least one of parameters, patient_id, or care_session_id must be provided."
            )
        return self


class ActionDraftConfirmRequest(BaseModel):
    """Explicit server-bound confirmation request requiring reviewed version, challenge, and idempotency key."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(..., ge=1)
    challenge: str = Field(..., min_length=16, max_length=4096)
    idempotency_key: str = Field(
        ...,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )


class ActionDraftCancelRequest(BaseModel):
    """Explicit cancellation request for an unexecuted action draft."""

    model_config = ConfigDict(extra="forbid")

    version: Optional[int] = Field(default=None, ge=1)
    idempotency_key: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )


class ActionConfirmResult(BaseModel):
    """Controlled T021 local confirmation outcome (zero domain writes until T022 executor)."""

    action_id: str
    draft_id: str
    conversation_id: str
    tool_name: str
    tool_version: str
    policy_version: str
    version: int
    state: str
    patient_id: Optional[int] = None
    care_session_id: Optional[int] = None
    payload_digest: str
    confirmed: bool = True
    saved: bool = False
    approved: bool = False
    executed: bool = False
    execution_status: str = "execution_deferred"
    outcome: str = "confirmation_validated_not_executed"
    replayed: bool = False
    idempotency_key: str
    request_id: str
    message: str


class ActionCancelResult(BaseModel):
    """Truthful cancellation outcome distinguishing executing/finished/expired from cancelled."""

    action_id: str
    draft_id: str
    conversation_id: str
    tool_name: str
    version: int
    state: str
    cancelled: bool
    already_cancelled: bool = False
    already_executing: bool = False
    already_finished: bool = False
    invalidated_at: Optional[datetime] = None
    replayed: bool = False
    request_id: Optional[str] = None
    message: str
