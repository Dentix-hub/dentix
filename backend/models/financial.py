from datetime import timezone
from decimal import Decimal
from .base import (
    Base,
    Column,
    Integer,
    String,
    DateTime,
    Numeric,
    Text,
    Date,
    Boolean,
    ForeignKey,
    relationship,
    Index,
    datetime,
)
from sqlalchemy import CheckConstraint, UniqueConstraint, column, text
from rls.schemas import Permissive, ConditionArg, Command


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        UniqueConstraint(
            "tenant_id",
            "receipt_number",
            name="uq_payments_tenant_receipt_number",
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
    patient_id = Column(Integer, ForeignKey("patients.id"), index=True)
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    amount = Column(Numeric(14, 2))
    date = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )
    notes = Column(Text, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    payment_method = Column(
        String(32), nullable=False, default="cash", server_default="cash"
    )
    receipt_number = Column(Integer, nullable=True)
    is_voided = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
        index=True,
    )
    voided_at = Column(DateTime, nullable=True)
    voided_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    void_reason = Column(Text, nullable=True)

    patient = relationship("Patient", back_populates="payments")

    @property
    def patient_name(self):
        return self.patient.name if self.patient else None

    @property
    def patient_file_number(self):
        """Finance display identifier; never trigger async lazy-loading."""
        from sqlalchemy import inspect as sa_inspect

        state = sa_inspect(self)
        if "patient" not in state.unloaded and self.patient is not None:
            return (
                self.patient.clinic_file_number
                if self.patient.clinic_file_number is not None
                else self.patient_id
            )
        return self.patient_id

    @property
    def patient_clinic_file_number(self):
        """Exact tenant clinic file number (None when unassigned); never falls back to patient_id."""
        from sqlalchemy import inspect as sa_inspect

        state = sa_inspect(self)
        if "patient" not in state.unloaded and self.patient is not None:
            return self.patient.clinic_file_number
        return None


class Expense(Base):
    __tablename__ = "expenses"
    __table_args__ = (
        Index("idx_expense_tenant_date", "tenant_id", "date"),
        CheckConstraint("cost > 0", name="ck_expenses_cost_positive"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    item_name = Column(String)
    cost = Column(Numeric(14, 2))
    category = Column(String)
    date = Column(Date, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    notes = Column(String, nullable=True)


class SalaryPayment(Base):
    __tablename__ = "salary_payments"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_salary_payments_amount_nonnegative"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    month = Column(String, index=True)
    amount = Column(Numeric(14, 2), default=0.0)
    payment_date = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    is_partial = Column(Boolean, default=False)
    days_worked = Column(Integer, nullable=True)
    notes = Column(Text, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    allowances = Column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    bonuses = Column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    deductions = Column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    overtime = Column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    net_amount = Column(
        Numeric(14, 2), nullable=False, default=0, server_default="0"
    )
    is_reversed = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    reversed_at = Column(DateTime, nullable=True)
    reversal_reason = Column(Text, nullable=True)

    user = relationship("User", back_populates="salary_payments")

    def __init__(self, **kwargs):
        if kwargs.get("net_amount") is None:
            amount = Decimal(str(kwargs.get("amount") or 0))
            allowances = Decimal(str(kwargs.get("allowances") or 0))
            bonuses = Decimal(str(kwargs.get("bonuses") or 0))
            overtime = Decimal(str(kwargs.get("overtime") or 0))
            deductions = Decimal(str(kwargs.get("deductions") or 0))
            kwargs["net_amount"] = amount + allowances + bonuses + overtime - deductions
        super().__init__(**kwargs)


class LabPayment(Base):
    __tablename__ = "lab_payments"
    __table_args__ = (
        Index("ix_lab_payments_tenant_order", "tenant_id", "lab_order_id"),
        CheckConstraint("amount > 0", name="ck_lab_payments_amount_positive"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    laboratory_id = Column(Integer, ForeignKey("laboratories.id"), index=True)
    lab_order_id = Column(
        Integer,
        ForeignKey(
            "lab_orders.id",
            ondelete="SET NULL",
            name="fk_lab_payments_lab_order_id",
        ),
        nullable=True,
        index=True,
    )
    amount = Column(Numeric(14, 2))
    date = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )
    notes = Column(Text, nullable=True)
    method = Column(String, default="Cash")  # Cash, Bank Transfer, etc.
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    laboratory = relationship("Laboratory", back_populates="payments")
    lab_order = relationship("LabOrder", back_populates="payments")


class PatientAccountAdjustment(Base):
    """Patient-level general discount, refund, or atomic credit transfer ledger row."""

    __tablename__ = "patient_account_adjustments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_patient_account_adjustments_amount_positive"),
        CheckConstraint(
            "adjustment_type IN ('general_discount', 'refund', 'transfer_out', 'transfer_in')",
            name="ck_patient_account_adjustments_type_valid",
        ),
        CheckConstraint(
            "counterparty_patient_id IS NULL OR counterparty_patient_id <> patient_id",
            name="ck_patient_account_adjustments_no_self_transfer",
        ),
        CheckConstraint(
            "(adjustment_type IN ('transfer_out', 'transfer_in') AND counterparty_patient_id IS NOT NULL "
            "AND transfer_group_id IS NOT NULL AND transfer_group_id <> '') "
            "OR (adjustment_type IN ('general_discount', 'refund') AND counterparty_patient_id IS NULL "
            "AND transfer_group_id IS NULL)",
            name="ck_patient_account_adjustments_transfer_fields",
        ),
        Index("ix_patient_acct_adj_tenant_patient_date", "tenant_id", "patient_id", "date"),
        Index("ix_patient_acct_adj_tenant_type_date", "tenant_id", "adjustment_type", "date"),
        Index("ix_patient_acct_adj_tenant_transfer_group", "tenant_id", "transfer_group_id"),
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
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False, index=True)
    adjustment_type = Column(String(32), nullable=False, index=True)
    amount = Column(Numeric(14, 2), nullable=False)
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    counterparty_patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True, index=True)
    transfer_group_id = Column(String(36), nullable=True, index=True)
    date = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("CURRENT_TIMESTAMP"),
        index=True,
    )
    notes = Column(Text, nullable=True)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    is_voided = Column(Boolean, nullable=False, default=False, server_default=text("false"), index=True)
    voided_at = Column(DateTime, nullable=True)
    voided_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    void_reason = Column(Text, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        server_default=text("CURRENT_TIMESTAMP"),
    )

    patient = relationship("Patient", foreign_keys=[patient_id])
    counterparty_patient = relationship("Patient", foreign_keys=[counterparty_patient_id])
    doctor = relationship("User", foreign_keys=[doctor_id])
