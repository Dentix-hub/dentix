"""Models for Phase 4B shareable treatment-plan links and append-only access audit.

Security invariants:
- Plaintext share tokens are NEVER persisted (SHA-256 ``token_hash`` only).
- ``approved_ip_hash`` and ``share_access_audit.ip_hmac`` hold server-keyed
  HMAC-SHA256 digests (secret lives outside the DB), never raw IPs or plain hashes.
- ``share_access_audit`` is append-only under FORCE RLS (SELECT + INSERT only).
"""

from __future__ import annotations

from datetime import datetime, timezone

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    column,
    func,
)

from .base import Base


class TreatmentPlanShareLink(Base):
    """High-entropy share link scoped to one patient treatment plan."""

    __tablename__ = "treatment_plan_share_links"
    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False, index=True)
    plan_id = Column(
        Integer,
        ForeignKey("clinical_treatment_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    require_phone_last4 = Column(Boolean, nullable=False, default=False, server_default="false")
    failed_gate_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    locked_until = Column(DateTime(timezone=True), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approved_ip_hash = Column(String(64), nullable=True)
    approved_snapshot_hash = Column(String(64), nullable=True)
    created_by_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint("failed_gate_attempts >= 0", name="ck_tpsl_failed_gate_nonnegative"),
        Index("ix_tpsl_tenant_plan", "tenant_id", "plan_id"),
    )


class ShareAccessAudit(Base):
    """Append-only audit trail for every share-link open, gate event, approval, or revoke."""

    __tablename__ = "share_access_audit"
    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    share_link_id = Column(
        Integer,
        ForeignKey("treatment_plan_share_links.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type = Column(String(32), nullable=False)
    ip_hmac = Column(String(64), nullable=False)
    snapshot_hash = Column(String(64), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('open', 'gate_failed', 'gate_locked', 'approved', 'revoked')",
            name="ck_saa_event_type",
        ),
        Index("ix_saa_tenant_link_created", "tenant_id", "share_link_id", "created_at"),
    )
