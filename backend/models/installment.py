"""Tenant-scoped installment schedule and payment allocation models (Phase 4A).

V1 is a schedule + allocation layer only: no new money path and no change to
patient balance computation. ``Payment`` deletion (hard delete via
``DELETE /payments/{id}``) cascades allocations automatically (Decision R4).
Item status (pending/partial/paid/overdue/cancelled) is derived, never stored.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    column,
    func,
)
from sqlalchemy.orm import relationship

from .base import Base


def _tenant_rls_policy():
    return [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]


class InstallmentPlan(Base):
    """Patient installment schedule optionally linked to a clinical treatment plan."""

    __tablename__ = "installment_plans"
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False, index=True)
    treatment_plan_id = Column(
        Integer,
        ForeignKey("clinical_treatment_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title = Column(String(200), nullable=False, default="", server_default="")
    total_amount = Column(Numeric(14, 2), nullable=False)
    down_payment = Column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    status = Column(String(24), nullable=False, default="active", server_default="active")
    notes = Column(Text, nullable=True)
    created_by_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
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
        CheckConstraint("total_amount > 0", name="ck_ip_total_amount_positive"),
        CheckConstraint("down_payment >= 0", name="ck_ip_down_payment_nonnegative"),
        CheckConstraint("down_payment <= total_amount", name="ck_ip_down_lte_total"),
        CheckConstraint(
            "status IN ('active', 'completed', 'cancelled')",
            name="ck_ip_status",
        ),
        Index("ix_ip_tenant_patient", "tenant_id", "patient_id"),
        Index("ix_ip_tenant_status", "tenant_id", "status"),
    )

    items = relationship(
        "InstallmentItem",
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="InstallmentItem.sequence_no",
    )


class InstallmentItem(Base):
    """Single scheduled installment row inside an InstallmentPlan."""

    __tablename__ = "installment_items"
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    plan_id = Column(
        Integer,
        ForeignKey("installment_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence_no = Column(Integer, nullable=False)
    due_date = Column(Date, nullable=False)
    amount = Column(Numeric(14, 2), nullable=False)
    is_down_payment = Column(Boolean, nullable=False, default=False, server_default="false")
    notes = Column(String(255), nullable=True)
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
        CheckConstraint("sequence_no >= 1", name="ck_ii_sequence_positive"),
        CheckConstraint("amount > 0", name="ck_ii_amount_positive"),
        UniqueConstraint("plan_id", "sequence_no", name="uq_ii_plan_seq"),
        Index("ix_ii_tenant_due_date", "tenant_id", "due_date"),
    )

    plan = relationship("InstallmentPlan", back_populates="items")
    allocations = relationship(
        "InstallmentPaymentAllocation",
        back_populates="installment_item",
        cascade="all, delete-orphan",
    )


class InstallmentPaymentAllocation(Base):
    """Links an ordinary Payment to an InstallmentItem (ON DELETE CASCADE)."""

    __tablename__ = "installment_payment_allocations"
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    payment_id = Column(
        Integer,
        ForeignKey("payments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    installment_item_id = Column(
        Integer,
        ForeignKey("installment_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    amount = Column(Numeric(14, 2), nullable=False)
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
    is_voided = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        index=True,
    )
    voided_at = Column(DateTime(timezone=True), nullable=True)
    void_reason = Column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_ipa_amount_positive"),
        Index("ix_ipa_tenant_payment", "tenant_id", "payment_id"),
        Index("ix_ipa_tenant_item", "tenant_id", "installment_item_id"),
    )

    installment_item = relationship("InstallmentItem", back_populates="allocations")
