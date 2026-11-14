"""Typed schemas for owner-scoped AI assistant conversations (T015 / Slice A03)."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ConversationKind = Literal["general", "patient"]
MessageAuthor = Literal["user", "assistant"]
SourceRefKind = Literal[
    "patient",
    "appointment",
    "care_session",
    "treatment",
    "treatment_plan",
    "payment",
]


class AssistantSourceRef(BaseModel):
    """Closed typed reference to an in-scope clinic entity (no free text or nested payloads)."""

    model_config = ConfigDict(extra="forbid")

    kind: SourceRefKind
    id: int = Field(..., gt=0)


class ConversationCreateRequest(BaseModel):
    """Create a new owner-scoped general or patient conversation."""

    kind: ConversationKind = "general"
    patient_id: Optional[int] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_kind_patient_alignment(self) -> "ConversationCreateRequest":
        if self.kind == "general" and self.patient_id is not None:
            raise ValueError("patient_id must be omitted for general conversations.")
        if self.kind == "patient" and self.patient_id is None:
            raise ValueError("patient_id is required for patient conversations.")
        return self


class ConversationAppendMessageRequest(BaseModel):
    """Append a user or assistant message to an owned conversation."""

    model_config = ConfigDict(extra="forbid")

    author: MessageAuthor = "user"
    content: str = Field(..., min_length=1, max_length=16000)
    source_refs: Optional[List[AssistantSourceRef]] = Field(default=None, max_length=20)
    client_request_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )

    @model_validator(mode="after")
    def _validate_non_blank_content(self) -> "ConversationAppendMessageRequest":
        if not self.content.strip():
            raise ValueError("Message content must not be blank.")
        return self


class AssistantMessageRead(BaseModel):
    """Safe decrypted message representation without ciphertext or key metadata."""

    id: str
    conversation_id: str
    author: str
    content: str
    source_refs: Optional[List[AssistantSourceRef]] = None
    created_at: datetime


class AssistantConversationSummary(BaseModel):
    """Safe owner-scoped conversation metadata."""

    id: str
    kind: ConversationKind
    patient_id: Optional[int] = None
    last_message_at: Optional[datetime] = None
    expires_at: datetime
    version: int
    created_at: datetime
    updated_at: datetime


class AssistantConversationDetail(AssistantConversationSummary):
    """Owner-scoped conversation with decrypted ordered messages."""

    messages: List[AssistantMessageRead] = Field(default_factory=list)


class AssistantMessageAppendResult(BaseModel):
    """Safe response after appending or replaying a conversation message."""

    conversation_id: str
    conversation_version: int
    replayed: bool = False
    message: AssistantMessageRead


class AssistantConversationDeleteResult(BaseModel):
    """Safe response after hiding a conversation and recording its tombstone."""

    conversation_id: str
    deleted: bool = True
    already_deleted: bool = False
    invalidated_drafts_count: int = 0
    has_executing_drafts: bool = False
    executing_drafts_count: int = 0
    tombstone_recorded: bool = True
