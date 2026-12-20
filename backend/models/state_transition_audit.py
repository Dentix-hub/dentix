"""Append-only state transition audit table (Phase 1A PR-A)."""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    column,
    text,
)
from sqlalchemy.sql import func

from rls.schemas import Command, ConditionArg, Permissive

from .base import Base


class StateTransitionAudit(Base):
    """Append-only audit record for entity state transitions.

    RLS permits only SELECT and INSERT for the application role; UPDATE and
    DELETE have no policy and therefore fail closed under FORCE ROW LEVEL SECURITY.
    """

    __tablename__ = "state_transitions_audit"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    entity_type = Column(String(50), nullable=False)
    entity_id = Column(Integer, nullable=False)
    from_state = Column(String(32), nullable=True)
    to_state = Column(String(32), nullable=False)
    triggered_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    source = Column(String(32), nullable=False)
    reason = Column(Text, nullable=True)
    # Declarative Base reserves `.metadata`, so map the Python attribute to DB column "metadata".
    transition_metadata = Column(
        "metadata",
        JSON,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        Index(
            "ix_state_transitions_audit_tenant_entity_created",
            "tenant_id",
            "entity_type",
            "entity_id",
            "created_at",
        ),
    )
