"""Durable AI Assistant Conversation, Message, Action Draft, and Execution Models (T011-T012 / Slice A03).

SPEC §3 / §5 / D06 / D09 / D13 / D15 / D18:
- Tenant-scoped and owner-scoped persistent conversation containers
  (`assistant_conversations`) separating general vs. patient conversations.
- Encrypted-ready conversation messages (`assistant_messages`) inheriting tenant
  and owner isolation through their parent conversation, without storing
  system prompts, raw audio, or secrets, and without write API/live rollout
  enabled in this slice.
- Erasable encrypted action drafts (`assistant_action_drafts`) with explicit
  versioning, payload digest, dependency links, and 10-minute confirmation expiry.
- Bounded durable execution receipts (`assistant_executions`) strictly separated
  from erasable draft/chat content and protected by DB-level unique identity
  and idempotency constraints.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    column,
    func,
)
from sqlalchemy.orm import relationship

from .base import Base


CONVERSATION_KINDS: tuple[str, ...] = ("general", "patient")
MESSAGE_AUTHORS: tuple[str, ...] = ("user", "assistant", "tool")
DRAFT_STATES: tuple[str, ...] = (
    "collecting",
    "ready",
    "executing",
    "succeeded",
    "failed",
    "uncertain",
    "cancelled",
    "expired",
    "superseded",
)
EXECUTION_STATES: tuple[str, ...] = ("executing", "succeeded", "failed", "uncertain")
REQUEST_RUN_DISPATCH_STATES: tuple[str, ...] = (
    "pending",
    "capacity_blocked",
    "dispatched",
    "succeeded",
    "failed",
    "uncertain",
    "cancelled",
)
PROVIDER_WINDOW_KINDS: tuple[str, ...] = ("minute", "day")
DELETION_RECORD_REASONS: tuple[str, ...] = (
    "user_deleted",
    "retention_expired",
    "admin_purge",
    "backup_reapply",
)
CONVERSATION_RETENTION_DAYS = 30
DIAGNOSTIC_RETENTION_DAYS = 90
DELETION_RECORD_RETENTION_DAYS = 365
CONFIRMATION_TTL_MINUTES = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def default_conversation_expires_at() -> datetime:
    return _utcnow() + timedelta(days=CONVERSATION_RETENTION_DAYS)


def default_draft_expires_at() -> datetime:
    return _utcnow() + timedelta(minutes=CONFIRMATION_TTL_MINUTES)


def default_diagnostic_expires_at() -> datetime:
    return _utcnow() + timedelta(days=DIAGNOSTIC_RETENTION_DAYS)


def default_deletion_record_expires_at() -> datetime:
    return _utcnow() + timedelta(days=DELETION_RECORD_RETENTION_DAYS)


def _tenant_rls_policy():
    return [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]


class AssistantConversation(Base):
    """Tenant- and owner-isolated persistent AI assistant conversation."""

    __tablename__ = "assistant_conversations"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_assistant_conversations_id_tenant"),
        UniqueConstraint(
            "id",
            "tenant_id",
            "owner_user_id",
            name="uq_assistant_conversations_id_tenant_owner",
        ),
        CheckConstraint(
            "kind IN ('general', 'patient')",
            name="ck_assistant_conversations_kind",
        ),
        CheckConstraint(
            "((kind = 'general' AND patient_id IS NULL) OR (kind = 'patient' AND patient_id IS NOT NULL))",
            name="ck_assistant_conversations_kind_patient",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_assistant_conversations_expiry_after_created",
        ),
        CheckConstraint(
            "deleted_at IS NULL OR deleted_at >= created_at",
            name="ck_assistant_conversations_deleted_after_created",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_assistant_conversations_version_pos",
        ),
        Index(
            "ix_assistant_conversations_tenant_owner_active",
            "tenant_id",
            "owner_user_id",
            "deleted_at",
            "last_message_at",
        ),
        Index(
            "ix_assistant_conversations_tenant_owner_patient",
            "tenant_id",
            "owner_user_id",
            "patient_id",
        ),
        Index(
            "ix_assistant_conversations_expiry_cleanup",
            "expires_at",
            "deleted_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    kind = Column(String(32), nullable=False)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True)

    last_message_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=default_conversation_expires_at,
    )
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    version = Column(Integer, nullable=False, default=1, server_default="1")

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant")
    owner = relationship("User", foreign_keys=[owner_user_id])
    patient = relationship("Patient", foreign_keys=[patient_id])
    messages = relationship(
        "AssistantMessage",
        back_populates="conversation",
        primaryjoin="and_(AssistantConversation.id == AssistantMessage.conversation_id, "
        "AssistantConversation.tenant_id == AssistantMessage.tenant_id)",
        foreign_keys="[AssistantMessage.conversation_id, AssistantMessage.tenant_id]",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="tenant",
    )
    action_drafts = relationship(
        "AssistantActionDraft",
        back_populates="conversation",
        primaryjoin="and_(AssistantConversation.id == AssistantActionDraft.conversation_id, "
        "AssistantConversation.tenant_id == AssistantActionDraft.tenant_id, "
        "AssistantConversation.owner_user_id == AssistantActionDraft.owner_user_id)",
        foreign_keys="[AssistantActionDraft.conversation_id, "
        "AssistantActionDraft.tenant_id, "
        "AssistantActionDraft.owner_user_id]",
        cascade="all, delete-orphan",
        passive_deletes=True,
        overlaps="tenant,owner",
    )


class AssistantMessage(Base):
    """Encrypted-ready conversation message bound to its parent conversation and tenant."""

    __tablename__ = "assistant_messages"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "tenant_id"],
            ["assistant_conversations.id", "assistant_conversations.tenant_id"],
            name="fk_assistant_messages_conversation_tenant",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "author IN ('user', 'assistant', 'tool')",
            name="ck_assistant_messages_author",
        ),
        CheckConstraint(
            "encrypted_content <> ''",
            name="ck_assistant_messages_content_nonempty",
        ),
        Index(
            "ix_assistant_messages_tenant_conversation_created",
            "tenant_id",
            "conversation_id",
            "created_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id = Column(String(36), nullable=False)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    author = Column(String(32), nullable=False)

    # Prepared for stable envelope encryption in T014; never stores plaintext chat in T011 live APIs.
    encrypted_content = Column(Text, nullable=False)
    encryption_key_id = Column(String(64), nullable=True)
    source_refs = Column(JSON, nullable=True)

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant", overlaps="messages")
    conversation = relationship(
        "AssistantConversation",
        back_populates="messages",
        primaryjoin="and_(AssistantMessage.conversation_id == AssistantConversation.id, "
        "AssistantMessage.tenant_id == AssistantConversation.tenant_id)",
        foreign_keys=[conversation_id, tenant_id],
        overlaps="tenant",
    )


class AssistantActionDraft(Base):
    """Erasable encrypted AI action draft bound to tenant, owner, and conversation."""

    __tablename__ = "assistant_action_drafts"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        UniqueConstraint(
            "id",
            "tenant_id",
            "owner_user_id",
            name="uq_assistant_action_drafts_id_tenant_owner",
        ),
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "action_id",
            "version",
            name="uq_assistant_action_drafts_identity_version",
        ),
        ForeignKeyConstraint(
            ["conversation_id", "tenant_id", "owner_user_id"],
            [
                "assistant_conversations.id",
                "assistant_conversations.tenant_id",
                "assistant_conversations.owner_user_id",
            ],
            name="fk_assistant_action_drafts_conversation_tenant_owner",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "state IN ('collecting', 'ready', 'executing', 'succeeded', "
            "'failed', 'uncertain', 'cancelled', 'expired', 'superseded')",
            name="ck_assistant_action_drafts_state",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_assistant_action_drafts_version_pos",
        ),
        CheckConstraint(
            "step_index >= 0",
            name="ck_assistant_action_drafts_step_index_nonneg",
        ),
        CheckConstraint(
            "missing_fields_count >= 0",
            name="ck_assistant_action_drafts_missing_fields_nonneg",
        ),
        CheckConstraint(
            "action_id <> ''",
            name="ck_assistant_action_drafts_action_id_nonempty",
        ),
        CheckConstraint(
            "tool_name <> ''",
            name="ck_assistant_action_drafts_tool_name_nonempty",
        ),
        CheckConstraint(
            "encrypted_parameters <> ''",
            name="ck_assistant_action_drafts_params_nonempty",
        ),
        CheckConstraint(
            "payload_digest <> ''",
            name="ck_assistant_action_drafts_digest_nonempty",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_assistant_action_drafts_expiry_after_created",
        ),
        CheckConstraint(
            "depends_on_draft_id IS NULL OR depends_on_draft_id <> id",
            name="ck_assistant_action_drafts_no_self_dep",
        ),
        CheckConstraint(
            "confirmed_at IS NULL OR confirmed_at >= created_at",
            name="ck_assistant_action_drafts_confirmed_after_created",
        ),
        CheckConstraint(
            "invalidated_at IS NULL OR invalidated_at >= created_at",
            name="ck_assistant_action_drafts_invalidated_after_created",
        ),
        Index(
            "ix_assistant_action_drafts_tenant_owner_conv",
            "tenant_id",
            "owner_user_id",
            "conversation_id",
            "state",
        ),
        Index(
            "ix_assistant_action_drafts_tenant_owner_group",
            "tenant_id",
            "owner_user_id",
            "group_id",
            "step_index",
        ),
        Index(
            "ix_assistant_action_drafts_expiry_state",
            "expires_at",
            "state",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    conversation_id = Column(String(36), nullable=False)

    action_id = Column(String(64), nullable=False, default=lambda: str(uuid.uuid4()))
    group_id = Column(String(36), nullable=True)
    step_index = Column(Integer, nullable=False, default=0, server_default="0")
    depends_on_draft_id = Column(String(36), nullable=True)
    depends_on_action_id = Column(String(64), nullable=True)

    tool_name = Column(String(128), nullable=False)
    tool_version = Column(String(32), nullable=False, default="1", server_default="1")
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True)
    care_session_id = Column(Integer, ForeignKey("care_sessions.id"), nullable=True)

    state = Column(
        String(32),
        nullable=False,
        default="collecting",
        server_default="collecting",
    )
    version = Column(Integer, nullable=False, default=1, server_default="1")

    # Erasable encrypted draft parameters and deterministic digest; never holds plaintext chat logs.
    encrypted_parameters = Column(Text, nullable=False)
    encryption_key_id = Column(String(64), nullable=True)
    payload_digest = Column(String(64), nullable=False)
    missing_fields_count = Column(Integer, nullable=False, default=0, server_default="0")

    expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=default_draft_expires_at,
    )
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    invalidated_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant", overlaps="action_drafts")
    owner = relationship("User", foreign_keys=[owner_user_id], overlaps="action_drafts")
    patient = relationship("Patient", foreign_keys=[patient_id])
    care_session = relationship("CareSession", foreign_keys=[care_session_id])
    conversation = relationship(
        "AssistantConversation",
        back_populates="action_drafts",
        primaryjoin="and_(AssistantActionDraft.conversation_id == AssistantConversation.id, "
        "AssistantActionDraft.tenant_id == AssistantConversation.tenant_id, "
        "AssistantActionDraft.owner_user_id == AssistantConversation.owner_user_id)",
        foreign_keys=[conversation_id, tenant_id, owner_user_id],
        overlaps="tenant,owner",
    )


class AssistantExecution(Base):
    """Limited durable AI execution receipt separated from erasable draft/chat content."""

    __tablename__ = "assistant_executions"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "action_id",
            "draft_version",
            name="uq_assistant_executions_identity",
        ),
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "idempotency_key_digest",
            name="uq_assistant_executions_idempotency",
        ),
        CheckConstraint(
            "state IN ('executing', 'succeeded', 'failed', 'uncertain')",
            name="ck_assistant_executions_state",
        ),
        CheckConstraint(
            "draft_version >= 1",
            name="ck_assistant_executions_draft_version_pos",
        ),
        CheckConstraint(
            "action_id <> ''",
            name="ck_assistant_executions_action_id_nonempty",
        ),
        CheckConstraint(
            "tool_name <> ''",
            name="ck_assistant_executions_tool_name_nonempty",
        ),
        CheckConstraint(
            "idempotency_key_digest <> ''",
            name="ck_assistant_executions_idempotency_nonempty",
        ),
        CheckConstraint(
            "payload_digest <> ''",
            name="ck_assistant_executions_digest_nonempty",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at",
            name="ck_assistant_executions_completed_after_started",
        ),
        Index(
            "ix_assistant_executions_tenant_owner_state_created",
            "tenant_id",
            "owner_user_id",
            "state",
            "created_at",
        ),
        Index(
            "ix_assistant_executions_tenant_owner_patient",
            "tenant_id",
            "owner_user_id",
            "patient_id",
            "created_at",
        ),
        Index(
            "ix_assistant_executions_tenant_group",
            "tenant_id",
            "owner_user_id",
            "group_id",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Opaque historical provenance links: never cascade-deleted when conversation or draft is erased.
    conversation_id = Column(String(36), nullable=True)
    draft_id = Column(String(36), nullable=True)
    action_id = Column(String(64), nullable=False)
    draft_version = Column(Integer, nullable=False)
    group_id = Column(String(36), nullable=True)
    depends_on_action_id = Column(String(64), nullable=True)

    tool_name = Column(String(128), nullable=False)
    tool_version = Column(String(32), nullable=False, default="1", server_default="1")
    idempotency_key_digest = Column(String(64), nullable=False)
    payload_digest = Column(String(64), nullable=False)

    state = Column(
        String(32),
        nullable=False,
        default="executing",
        server_default="executing",
    )
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True)
    care_session_id = Column(Integer, ForeignKey("care_sessions.id"), nullable=True)

    # Bounded receipt fields: entity pointer and safe error/outcome code only (no chat text or draft params).
    target_entity_type = Column(String(64), nullable=True)
    target_entity_id = Column(String(64), nullable=True)
    outcome_code = Column(String(64), nullable=True)
    safe_error_code = Column(String(64), nullable=True)

    started_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant")
    owner = relationship("User", foreign_keys=[owner_user_id])
    patient = relationship("Patient", foreign_keys=[patient_id])
    care_session = relationship("CareSession", foreign_keys=[care_session_id])


class AssistantProviderWindow(Base):
    """System-level aggregate provider capacity window (no tenant/user/PII/text)."""

    __tablename__ = "assistant_provider_windows"
    __table_args__ = (
        UniqueConstraint(
            "provider_profile_id",
            "limit_group",
            "window_kind",
            "window_start_utc",
            name="uq_assistant_provider_windows_identity",
        ),
        CheckConstraint(
            "window_kind IN ('minute', 'day')",
            name="ck_assistant_provider_windows_kind",
        ),
        CheckConstraint(
            "window_start_utc < window_end_utc",
            name="ck_assistant_provider_windows_bounds",
        ),
        CheckConstraint(
            "provider_profile_id <> '' AND limit_group <> ''",
            name="ck_assistant_provider_windows_profile_nonempty",
        ),
        CheckConstraint(
            "estimated_requests >= 0 AND actual_requests >= 0",
            name="ck_assistant_provider_windows_requests_nonneg",
        ),
        CheckConstraint(
            "estimated_input_tokens >= 0 AND estimated_output_tokens >= 0",
            name="ck_assistant_provider_windows_est_tokens_nonneg",
        ),
        CheckConstraint(
            "actual_input_tokens >= 0 AND actual_output_tokens >= 0",
            name="ck_assistant_provider_windows_act_tokens_nonneg",
        ),
        CheckConstraint(
            "reserved_concurrency >= 0",
            name="ck_assistant_provider_windows_concurrency_nonneg",
        ),
        CheckConstraint(
            "version >= 1",
            name="ck_assistant_provider_windows_version_pos",
        ),
        Index(
            "ix_assistant_provider_windows_lookup",
            "provider_profile_id",
            "limit_group",
            "window_kind",
            "window_end_utc",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    provider_profile_id = Column(String(64), nullable=False)
    limit_group = Column(String(64), nullable=False)
    window_kind = Column(String(16), nullable=False)

    window_start_utc = Column(DateTime(timezone=True), nullable=False)
    window_end_utc = Column(DateTime(timezone=True), nullable=False)
    reset_at_utc = Column(DateTime(timezone=True), nullable=True)

    estimated_requests = Column(Integer, nullable=False, default=0, server_default="0")
    actual_requests = Column(Integer, nullable=False, default=0, server_default="0")
    estimated_input_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    estimated_output_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    actual_input_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    actual_output_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    reserved_concurrency = Column(Integer, nullable=False, default=0, server_default="0")
    version = Column(Integer, nullable=False, default=1, server_default="1")

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )


class AssistantRequestRun(Base):
    """Tenant- and owner-isolated dispatch/usage telemetry linked to AIReservation."""

    __tablename__ = "assistant_request_runs"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "client_request_id",
            name="uq_assistant_request_runs_tenant_owner_client_req",
        ),
        CheckConstraint(
            "dispatch_state IN ('pending', 'capacity_blocked', 'dispatched', "
            "'succeeded', 'failed', 'uncertain', 'cancelled')",
            name="ck_assistant_request_runs_dispatch_state",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_assistant_request_runs_attempt_nonneg",
        ),
        CheckConstraint(
            "retry_count >= 0",
            name="ck_assistant_request_runs_retry_nonneg",
        ),
        CheckConstraint(
            "estimated_input_tokens >= 0 AND estimated_output_tokens >= 0",
            name="ck_assistant_request_runs_est_tokens_nonneg",
        ),
        CheckConstraint(
            "(actual_input_tokens IS NULL OR actual_input_tokens >= 0) "
            "AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0) "
            "AND (actual_total_tokens IS NULL OR actual_total_tokens >= 0)",
            name="ck_assistant_request_runs_act_tokens_nonneg",
        ),
        CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_assistant_request_runs_latency_nonneg",
        ),
        CheckConstraint(
            "client_request_id <> ''",
            name="ck_assistant_request_runs_client_req_nonempty",
        ),
        CheckConstraint(
            "provider_profile_id <> '' AND limit_group <> '' AND model_name <> ''",
            name="ck_assistant_request_runs_provider_nonempty",
        ),
        CheckConstraint(
            "diagnostic_expires_at > created_at",
            name="ck_assistant_request_runs_diag_expiry_after_created",
        ),
        CheckConstraint(
            "completed_at IS NULL OR dispatched_at IS NULL OR completed_at >= dispatched_at",
            name="ck_assistant_request_runs_completed_after_dispatched",
        ),
        Index(
            "ix_assistant_request_runs_tenant_owner_created",
            "tenant_id",
            "owner_user_id",
            "created_at",
        ),
        Index(
            "ix_assistant_request_runs_tenant_reservation",
            "tenant_id",
            "ai_reservation_id",
        ),
        Index(
            "ix_assistant_request_runs_diag_expiry",
            "diagnostic_expires_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    client_request_id = Column(String(64), nullable=False)
    conversation_id = Column(String(36), nullable=True)
    # Logical link to existing AIReservation.reservation_id (never replaces AIQuotaService).
    ai_reservation_id = Column(String(36), nullable=True)
    provider_window_id = Column(
        String(36),
        ForeignKey("assistant_provider_windows.id", ondelete="SET NULL"),
        nullable=True,
    )

    provider_profile_id = Column(String(64), nullable=False)
    limit_group = Column(String(64), nullable=False)
    model_name = Column(String(64), nullable=False)

    dispatch_state = Column(
        String(32),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    attempt_count = Column(Integer, nullable=False, default=0, server_default="0")
    retry_count = Column(Integer, nullable=False, default=0, server_default="0")

    estimated_input_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    estimated_output_tokens = Column(Integer, nullable=False, default=0, server_default="0")
    actual_input_tokens = Column(Integer, nullable=True)
    actual_output_tokens = Column(Integer, nullable=True)
    actual_total_tokens = Column(Integer, nullable=True)
    latency_ms = Column(Integer, nullable=True)

    provider_request_ref = Column(String(128), nullable=True)
    safe_error_code = Column(String(64), nullable=True)
    execution_receipt_refs = Column(JSON, nullable=True)

    diagnostic_expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=default_diagnostic_expires_at,
    )
    dispatched_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant")
    owner = relationship("User", foreign_keys=[owner_user_id])
    provider_window = relationship("AssistantProviderWindow", foreign_keys=[provider_window_id])


class AssistantDeletionRecord(Base):
    """Minimal tenant- and owner-isolated deletion tombstone (D10/D24/T014).

    Never stores conversation text, audio, draft parameters, or patient PII.
    Does NOT cascade-delete when the parent conversation row is purged, and
    survives beyond the oldest restorable infrastructure backup window so cold
    restores cannot resurrect deleted conversations.
    """

    __tablename__ = "assistant_deletion_records"
    __rls_policies__ = _tenant_rls_policy()
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "conversation_id",
            name="uq_assistant_deletion_records_tenant_owner_conv",
        ),
        CheckConstraint(
            "conversation_id <> ''",
            name="ck_assistant_deletion_records_conv_nonempty",
        ),
        CheckConstraint(
            "safe_reason IN ('user_deleted', 'retention_expired', 'admin_purge', 'backup_reapply')",
            name="ck_assistant_deletion_records_reason",
        ),
        CheckConstraint(
            "expires_at > deleted_at",
            name="ck_assistant_deletion_records_expiry_after_deleted",
        ),
        CheckConstraint(
            "purge_completed_at IS NULL OR purge_completed_at >= deleted_at",
            name="ck_assistant_deletion_records_purge_after_deleted",
        ),
        Index(
            "ix_assistant_deletion_records_tenant_owner_conv",
            "tenant_id",
            "owner_user_id",
            "conversation_id",
        ),
        Index(
            "ix_assistant_deletion_records_expiry",
            "expires_at",
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    owner_user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    conversation_id = Column(String(36), nullable=False)

    safe_reason = Column(
        String(64),
        nullable=False,
        default="user_deleted",
        server_default="user_deleted",
    )
    deleted_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    purge_completed_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=default_deletion_record_expires_at,
    )

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
        onupdate=_utcnow,
    )

    tenant = relationship("Tenant")
    owner = relationship("User", foreign_keys=[owner_user_id])
