"""Idempotency ledger for processed outbox domain events (Phase 3)."""

from __future__ import annotations

from datetime import datetime, timezone

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    column,
    func,
    text,
)

from .base import Base


class ProcessedEvent(Base):
    """Records (event_id, handler_name) completions and external side-effect keys."""

    __tablename__ = "processed_events"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    # Nullable for system events, matching domain_events.tenant_id.
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    event_id = Column(
        BigInteger().with_variant(Integer, "sqlite"),
        ForeignKey("domain_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    handler_name = Column(String(128), nullable=False)
    idempotency_key = Column(String(192), nullable=True)
    processed_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint("event_id", "handler_name", name="uq_processed_events_event_handler"),
        Index(
            "uq_processed_events_idempotency_key",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )
