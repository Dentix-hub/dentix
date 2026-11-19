"""Typed schemas for owner-scoped AI assistant conversations (T015 / Slice A03)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ConversationKind = Literal["general", "patient"]
MessageAuthor = Literal["user", "assistant"]
TurnOutcomeType = Literal["answer", "clarification", "action_draft", "error"]
RequestLifecycleStatus = Literal[
    "committed",
    "pending",
    "uncertain",
    "failed",
    "capacity_blocked",
    "denied",
]
SourceRefKind = Literal[
    "patient",
    "appointment",
    "care_session",
    "treatment",
    "treatment_plan",
    "payment",
]
DependencyStatus = Literal[
    "not_applicable",
    "waiting",
    "satisfied",
    "blocked_failed",
    "blocked_cancelled",
    "blocked_expired",
    "blocked_uncertain",
    "blocked_unknown",
    "blocked_missing_binding",
    "blocked_invisible",
    "blocked_conflict",
]
ActionGroupStatus = Literal[
    "collecting",
    "ready",
    "partial",
    "complete",
    "blocked",
    "failed",
]


class CompoundPlanStep(BaseModel):
    """One bounded, untrusted step proposal in a reviewed compound plan (T029).

    Steps never carry confirmation, saved, or approval flags. A dependent step may only
    reference an earlier step index; the server resolves any patient binding exclusively
    from that predecessor's committed receipt.
    """

    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(..., min_length=1, max_length=128)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    depends_on_step: Optional[int] = Field(default=None, ge=0, le=4)


class CompoundPlanProposal(BaseModel):
    """Bounded ordered plan proposal that is always materialized as independent drafts."""

    model_config = ConfigDict(extra="forbid")

    steps: List[CompoundPlanStep] = Field(..., min_length=2, max_length=5)

    @model_validator(mode="after")
    def _validate_ordered_dependencies(self) -> "CompoundPlanProposal":
        seen_root = 0
        for index, step in enumerate(self.steps):
            if step.depends_on_step is None:
                seen_root += 1
                continue
            if step.depends_on_step >= index:
                raise ValueError("A compound plan step may only depend on an earlier step.")
        if seen_root != 1:
            raise ValueError("A compound plan must contain exactly one root step.")
        return self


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


class ConversationSendRequest(BaseModel):
    """Bounded user turn input for the wired conversation send flow (T020).

    Rejects untrusted client history, roles, tool_calls, last_patient_name, and confirmed flags.
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=4000)
    source_refs: Optional[List[AssistantSourceRef]] = Field(default=None, max_length=20)
    client_request_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.:-]+$",
    )
    scribe_mode: bool = False
    voice_mode: bool = False
    compound_plan: Optional[CompoundPlanProposal] = None

    @model_validator(mode="after")
    def _validate_non_blank_text(self) -> "ConversationSendRequest":
        if not self.text.strip():
            raise ValueError("Message text must not be blank.")
        return self


class AssistantActionDraftPreview(BaseModel):
    """Truthful encrypted-backed action draft preview (never pre-approved or saved)."""

    draft_id: str
    action_id: str
    conversation_id: Optional[str] = None
    group_id: Optional[str] = None
    step_index: int = 0
    depends_on_draft_id: Optional[str] = None
    depends_on_action_id: Optional[str] = None
    dependency_status: DependencyStatus = "not_applicable"
    dependency_message: Optional[str] = None
    resolved_patient_id: Optional[int] = None
    tool_name: str
    tool_version: str = "1"
    policy_version: Optional[str] = None
    state: str
    version: int
    patient_id: Optional[int] = None
    patient_name: Optional[str] = None
    care_session_id: Optional[int] = None
    clinic_timezone: Optional[str] = None
    scheduled_at_local: Optional[str] = None
    duration_minutes: Optional[int] = None
    doctor_id: Optional[int] = None
    doctor_name: Optional[str] = None
    storage_location: Optional[str] = None
    storage_location_label: Optional[str] = None
    work_item_id: Optional[int] = None
    procedure_code: Optional[str] = None
    tooth_key: Optional[str] = None
    reviewed_note_content: Optional[str] = None
    addendum_reason: Optional[str] = None
    amount: Optional[str] = None
    currency: Optional[str] = None
    payment_notes: Optional[str] = None
    current_patient_due: Optional[str] = None
    treatment_procedure: Optional[str] = None
    treatment_status: Optional[str] = None
    treatment_cost: Optional[str] = None
    treatment_diagnosis: Optional[str] = None
    tooth_condition: Optional[str] = None
    clinical_notes: Optional[str] = None
    deferred_payment_amount: Optional[str] = None
    knowledge_text: Optional[str] = None
    knowledge_category: Optional[str] = None
    knowledge_item_id: Optional[str] = None
    knowledge_source: Optional[str] = None
    knowledge_created_at: Optional[str] = None
    knowledge_actor_name: Optional[str] = None
    knowledge_actor_id: Optional[int] = None
    parameters: Dict[str, Any] = Field(default_factory=dict)
    payload_digest: str
    missing_fields_count: int = 0
    missing_fields: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    duplicate_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    issued_at: Optional[datetime] = None
    expires_at: datetime
    invalidated_at: Optional[datetime] = None
    confirmed_at: Optional[datetime] = None
    confirmation_eligible: bool = False
    confirmation_challenge: Optional[str] = None
    saved: bool = False
    approved: bool = False
    executed: bool = False
    execution_status: Optional[str] = None


class AssistantActionGroupStep(BaseModel):
    """Truthful per-step projection of one bounded compound action group."""

    action_id: str
    draft_id: str
    step_index: int
    tool_name: str
    version: int
    state: str
    dependency_status: DependencyStatus = "not_applicable"
    dependency_message: Optional[str] = None
    confirmation_eligible: bool = False
    execution_status: Optional[str] = None
    target_entity_type: Optional[str] = None
    target_entity_id: Optional[str] = None
    outcome_code: Optional[str] = None
    safe_error_code: Optional[str] = None
    resolved_patient_id: Optional[int] = None
    saved: bool = False
    executed: bool = False


class AssistantActionGroupPreview(BaseModel):
    """Persisted group and per-step status reconstructed from drafts and committed receipts."""

    group_id: str
    status: ActionGroupStatus
    steps: List[AssistantActionGroupStep] = Field(default_factory=list)


class AssistantTurnResult(BaseModel):
    """Typed, durable outcome for conversation send and SPEC §8 request retrieval."""

    request_id: str
    client_request_id: Optional[str] = None
    conversation_id: Optional[str] = None
    conversation_version: Optional[int] = None
    request_status: RequestLifecycleStatus
    outcome_type: TurnOutcomeType
    replayed: bool = False
    success: bool
    message: str
    tool: Optional[str] = None
    risk_level: Optional[str] = None
    error: Optional[str] = None
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None
    clarification: Optional[Dict[str, Any]] = None
    action_drafts: List[AssistantActionDraftPreview] = Field(default_factory=list)
    action_groups: List[AssistantActionGroupPreview] = Field(default_factory=list)
    source_refs: Optional[List[AssistantSourceRef]] = None
    freshness: Optional[Dict[str, Any]] = None
    missing_data: Optional[List[str]] = None
    data: Optional[Dict[str, Any]] = None
    suggestions: Optional[List[str]] = None
