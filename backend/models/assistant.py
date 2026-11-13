"""Durable AI Assistant Conversation and Message Models (T011 / Slice A03).

SPEC §5 / D06 / D15 / D18:
- Tenant-scoped and owner-scoped persistent conversation containers
  (`assistant_conversations`) separating general vs. patient conversations.
- Encrypted-ready conversation messages (`assistant_messages`) inheriting tenant
  and owner isolation through their parent conversation, without storing
  system prompts, raw audio, or secrets, and without write API/live rollout
  enabled in this slice.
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
CONVERSATION_RETENTION_DAYS = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def default_conversation_expires_at() -> datetime:
    return _utcnow() + timedelta(days=CONVERSATION_RETENTION_DAYS)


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
