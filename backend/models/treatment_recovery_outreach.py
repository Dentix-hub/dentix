"""Tenant-scoped outreach tracking for parked-revenue recovery (Phase 2)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    column,
    func,
)
from rls.schemas import Command, ConditionArg, Permissive

from .base import Base


class TreatmentRecoveryOutreach(Base):
    """Tracks clinic outreach and attributed recovery for a targeted work item."""

    __tablename__ = "treatment_recovery_outreach"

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
    work_item_id = Column(
        Integer,
        ForeignKey("clinical_work_items.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    legacy_treatment_id = Column(
        Integer,
        ForeignKey("treatments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rule_key = Column(String(64), nullable=False)
    target_key = Column(String(64), nullable=False, default="", server_default="")
    estimated_value = Column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    status = Column(String(24), nullable=False, default="pending", server_default="pending")
    contacted_at = Column(DateTime(timezone=True), nullable=True)
    contacted_by_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    booked_at = Column(DateTime(timezone=True), nullable=True)
    converted_at = Column(DateTime(timezone=True), nullable=True)
    converted_amount = Column(Numeric(14, 2), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "rule_key IN ('rct_no_crown', 'stale_plan_item', 'started_no_next_visit', 'legacy_pending_treatment')",
            name="ck_tro_rule_key",
        ),
        CheckConstraint(
            "status IN ('pending', 'contacted', 'booked', 'converted', 'dismissed')",
            name="ck_tro_status",
        ),
        CheckConstraint(
            "estimated_value >= 0",
            name="ck_tro_estimated_value_nonnegative",
        ),
        CheckConstraint(
            "converted_amount IS NULL OR converted_amount >= 0",
            name="ck_tro_converted_amount_nonnegative",
        ),
        Index("ix_tro_tenant_status", "tenant_id", "status"),
        Index("ix_tro_tenant_patient", "tenant_id", "patient_id"),
        Index("ix_tro_tenant_work_item", "tenant_id", "work_item_id"),
        Index("ix_tro_tenant_rule_target", "tenant_id", "rule_key", "target_key"),
    )
