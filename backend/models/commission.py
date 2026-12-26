"""Models for payment allocations, doctor compensation policies, period locks, and commission postings (PR-17 / M-10, M-11)."""

from __future__ import annotations

from datetime import timezone
from decimal import Decimal

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    Boolean,
    CheckConstraint,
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
    text,
)

from .base import Base, Column, datetime


def _tenant_rls_policy():
    return [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]


class PaymentAllocation(Base):
    __tablename__ = "payment_allocations"
    __table_args__ = (
        Index("ix_payment_allocations_tenant_payment", "tenant_id", "payment_id"),
        Index("ix_payment_allocations_tenant_treatment", "tenant_id", "treatment_id"),
        Index("ix_payment_allocations_tenant_date", "tenant_id", "allocation_date"),
        CheckConstraint("amount > 0", name="ck_payment_allocations_amount_positive"),
    )
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    payment_id = Column(Integer, ForeignKey("payments.id"), nullable=False, index=True)
    treatment_id = Column(Integer, ForeignKey("treatments.id"), nullable=False, index=True)
    amount = Column(Numeric(14, 2), nullable=False)
    allocation_date = Column(Date, nullable=False)
    allocation_mode = Column(
        String(32),
        nullable=False,
        default="oldest_unpaid_first",
        server_default=text("'oldest_unpaid_first'"),
    )
    is_reversed = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    reversed_at = Column(DateTime, nullable=True)
    reversal_of_id = Column(Integer, ForeignKey("payment_allocations.id"), nullable=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )


class DoctorCompensationPolicy(Base):
    __tablename__ = "doctor_compensation_policies"
    __table_args__ = (
        Index("ix_doc_comp_policies_tenant_doctor_from", "tenant_id", "doctor_id", "effective_from"),
        CheckConstraint("rate >= 0 AND rate <= 1", name="ck_doc_comp_policies_rate_bounds"),
        CheckConstraint("monthly_base >= 0", name="ck_doc_comp_policies_monthly_base_nonneg"),
    )
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    model = Column(String(48), nullable=False)
    rate = Column(
        Numeric(7, 4),
        nullable=False,
        default=Decimal("0.0000"),
        server_default=text("0.0000"),
    )
    monthly_base = Column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date, nullable=True)
    policy_ref = Column(String(64), nullable=False)
    doctor_departed_on = Column(Date, nullable=True)
    post_departure_policy_ref = Column(String(64), nullable=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )


class CommissionPeriodLock(Base):
    __tablename__ = "commission_period_locks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "period_month", name="uq_commission_period_locks_tenant_month"),
    )
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    period_month = Column(String(7), nullable=False)
    is_closed = Column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    closed_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    closed_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    notes = Column(Text, nullable=True)


class DoctorCommissionPosting(Base):
    __tablename__ = "doctor_commission_postings"
    __table_args__ = (
        Index("ix_doc_comm_postings_tenant_doctor_period", "tenant_id", "doctor_id", "posting_period"),
        Index("ix_doc_comm_postings_tenant_treatment", "tenant_id", "treatment_id"),
        Index("ix_doc_comm_postings_tenant_status", "tenant_id", "status"),
    )
    __rls_policies__ = _tenant_rls_policy()

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    treatment_id = Column(Integer, ForeignKey("treatments.id"), nullable=True, index=True)
    payment_allocation_id = Column(
        Integer, ForeignKey("payment_allocations.id"), nullable=True, index=True
    )
    policy_id = Column(
        Integer, ForeignKey("doctor_compensation_policies.id"), nullable=True
    )
    policy_ref = Column(String(64), nullable=False)
    model = Column(String(48), nullable=False)
    basis_date = Column(Date, nullable=False)
    posting_period = Column(String(7), nullable=False)
    basis_type = Column(String(32), nullable=False)
    rate_snapshot = Column(Numeric(7, 4), nullable=False)
    base_amount_after = Column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    delta_amount = Column(Numeric(14, 2), nullable=False)
    status = Column(
        String(24),
        nullable=False,
        default="posted",
        server_default=text("'posted'"),
    )
    hold_reason = Column(String(128), nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
