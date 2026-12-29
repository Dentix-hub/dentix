"""Durable financial idempotency intent model (PR-08 / M-03)."""

from __future__ import annotations

from datetime import datetime, timezone

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    column,
    text,
)

from .base import Base


class FinancialIntent(Base):
    """Stores durable idempotency intents for all financial write operations."""

    __tablename__ = "financial_intents"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "actor_id",
            "operation",
            "target_id",
            "idempotency_key",
            name="uq_financial_intents_scope_key",
        ),
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed', 'fenced')",
            name="ck_financial_intents_status_valid",
        ),
        Index(
            "ix_financial_intents_tenant_epoch_status",
            "tenant_id",
            "restore_epoch",
            "status",
        ),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    operation = Column(String(64), nullable=False)
    target_id = Column(String(64), nullable=False)
    idempotency_key = Column(String(128), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    status = Column(
        String(24),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    result_ref = Column(JSON, nullable=True)
    restore_epoch = Column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("CURRENT_TIMESTAMP"),
    )
    completed_at = Column(DateTime, nullable=True)
