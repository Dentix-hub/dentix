from datetime import timezone
from decimal import Decimal
import re
from typing import Optional
from .base import (
    Base,
    Column,
    Integer,
    String,
    DateTime,
    Numeric,
    Text,
    ForeignKey,
    relationship,
    Index,
    datetime,
)
from sqlalchemy import Boolean, CheckConstraint, JSON, UniqueConstraint, column, func, text
from rls.schemas import Permissive, ConditionArg, Command


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index("idx_appointment_doctor_date", "doctor_id", "date_time"),
        Index("idx_appointment_tenant_date", "patient_id", "date_time"), # Indirect via patient join usually, but useful if denormalized or for patient history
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
    doctor_id = Column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )  # Multi-Doctor Support
    price_list_id = Column(
        Integer, ForeignKey("price_lists.id"), nullable=True, index=True
    )  # Multi Price List
    date_time = Column(DateTime, index=True)
    duration_minutes = Column(Integer, default=30) # Default 30 mins
    status = Column(String, default="Scheduled")
    notes = Column(Text, nullable=True)

    # Soft Delete
    is_deleted = Column(Boolean, default=False)
    deleted_at = Column(DateTime, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    # Optimistic Locking: prevents double-booking race conditions
    version_id = Column(Integer, default=1, nullable=False)

    __mapper_args__ = {
        "version_id_col": version_id,
    }

    patient = relationship("Patient", back_populates="appointments")
    doctor = relationship("User")

    @property
    def patient_name(self):
        return self.patient.name if self.patient else "Unknown"

    @property
    def doctor_name(self):
        if self.doctor:
            return self.doctor.full_name or self.doctor.username
        return None


class ToothStatus(Base):
    __tablename__ = "tooth_status"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"), index=True)
    tooth_number = Column(Integer)
    condition = Column(String)
    notes = Column(Text, nullable=True)

    patient = relationship("Patient", back_populates="tooth_statuses")

    @property
    def surfaces(self) -> list[str]:
        """Extracted surface list from surface attribute or notes."""
        if hasattr(self, "_surfaces") and self._surfaces is not None:
            return self._surfaces
        if self.notes:
            match = re.search(r"\[Surfaces?:\s*([A-Za-z,\s]+)\]", self.notes)
            if match:
                raw = match.group(1).upper().replace(",", " ").split()
                valid = [s for s in raw if s in {"M", "D", "O", "I", "B", "L", "P"}]
                if valid:
                    return valid
        return []

    @surfaces.setter
    def surfaces(self, value: Optional[list[str]]):
        self._surfaces = value

    @property
    def surface(self) -> Optional[str]:
        """Canonical concatenated surface string (e.g. 'MOD')."""
        if hasattr(self, "_surface") and self._surface is not None:
            return self._surface
        surfs = self.surfaces
        return "".join(surfs) if surfs else None

    @surface.setter
    def surface(self, value: Optional[str]):
        self._surface = value
        if value and not getattr(self, "_surfaces", None):
            self._surfaces = [c for c in value.upper() if c in {"M", "D", "O", "I", "B", "L", "P"}]

    @property
    def tooth_key(self) -> Optional[str]:
        if self.tooth_number is not None:
            return str(self.tooth_number)
        return None

    @tooth_key.setter
    def tooth_key(self, value: Optional[str]):
        if value:
            try:
                self.tooth_number = int(value)
            except ValueError:
                pass

    @property
    def target_kind(self) -> str:
        if hasattr(self, "_target_kind") and self._target_kind:
            return self._target_kind
        return "surface" if self.surfaces else "tooth"

    @target_kind.setter
    def target_kind(self, value: Optional[str]):
        self._target_kind = value


class Treatment(Base):
    __tablename__ = "treatments"
    __table_args__ = (
        Index("idx_treatment_doctor_date", "doctor_id", "date"),
        Index("idx_treatment_patient_date", "patient_id", "date"),
        Index("ix_treatments_tenant_work_item", "tenant_id", "work_item_id"),
        Index("uq_treatment_tenant_request_key", "tenant_id", "request_key", unique=True),
        CheckConstraint("cost >= 0", name="ck_treatments_cost_nonnegative"),
        CheckConstraint("discount >= 0", name="ck_treatments_discount_nonnegative"),
        CheckConstraint("discount <= cost", name="ck_treatments_discount_not_above_cost"),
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
    work_item_id = Column(
        Integer,
        ForeignKey(
            "clinical_work_items.id",
            ondelete="SET NULL",
            name="fk_treatments_work_item_id",
        ),
        nullable=True,
    )
    tooth_number = Column(Integer, nullable=True)
    tooth_numbers = Column(String(128), nullable=True)
    target_roles = Column(JSON, nullable=True)
    diagnosis = Column(String)
    procedure = Column(String)
    lab_choice = Column(String(24), nullable=True)
    request_key = Column(String(128), nullable=True)
    request_fingerprint = Column(String(64), nullable=True)
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    cost = Column(Numeric(14, 2), default=0.0)  # Total before discount
    discount = Column(Numeric(14, 2), default=0.0)
    date = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )
    canal_count = Column(Integer, nullable=True)
    canal_lengths = Column(String, nullable=True)
    sessions = Column(Text, nullable=True)
    complications = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)
    status = Column(String, default="Done")  # Pending, In Progress, Done
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime, nullable=True)

    # Multi Price List Support
    price_list_id = Column(
        Integer, ForeignKey("price_lists.id"), nullable=True, index=True
    )
    unit_price = Column(Numeric(14, 2), nullable=True)  # Price at treatment time
    price_snapshot = Column(
        Text, nullable=True
    )  # JSON: {"list_name", "price", "discount"}

    patient = relationship("Patient", back_populates="treatments")
    treatment_sessions = relationship("TreatmentSession", back_populates="treatment", cascade="all, delete-orphan")
    lab_orders = relationship("LabOrder", back_populates="treatment", foreign_keys="[LabOrder.treatment_id]")

    @property
    def surfaces(self) -> list[str]:
        """Extracted surface list from surface attribute or notes."""
        if hasattr(self, "_surfaces") and self._surfaces is not None:
            return self._surfaces
        if self.notes:
            match = re.search(r"\[Surfaces?:\s*([A-Za-z,\s]+)\]", self.notes)
            if match:
                raw = match.group(1).upper().replace(",", " ").split()
                valid = [s for s in raw if s in {"M", "D", "O", "I", "B", "L", "P"}]
                if valid:
                    return valid
        return []

    @surfaces.setter
    def surfaces(self, value: Optional[list[str]]):
        self._surfaces = value

    @property
    def surface(self) -> Optional[str]:
        """Canonical concatenated surface string (e.g. 'MOD')."""
        if hasattr(self, "_surface") and self._surface is not None:
            return self._surface
        surfs = self.surfaces
        return "".join(surfs) if surfs else None

    @surface.setter
    def surface(self, value: Optional[str]):
        self._surface = value
        if value and not getattr(self, "_surfaces", None):
            self._surfaces = [c for c in value.upper() if c in {"M", "D", "O", "I", "B", "L", "P"}]

    @property
    def tooth_keys(self) -> list[str]:
        """Return deduplicated FDI tooth keys covering single or multi-tooth treatments."""
        if self.tooth_numbers:
            seen: set[str] = set()
            tokens: list[str] = []
            for raw in str(self.tooth_numbers).split(","):
                tok = raw.strip()
                if tok and tok not in seen:
                    seen.add(tok)
                    tokens.append(tok)
            if tokens:
                return tokens
        if self.tooth_number is not None:
            return [str(self.tooth_number)]
        return []

    @property
    def tooth_key(self) -> Optional[str]:
        if self.tooth_number is not None:
            return str(self.tooth_number)
        return None

    @tooth_key.setter
    def tooth_key(self, value: Optional[str]):
        if value:
            try:
                self.tooth_number = int(value)
            except ValueError:
                pass

    @property
    def target_kind(self) -> str:
        if hasattr(self, "_target_kind") and self._target_kind:
            return self._target_kind
        return "surface" if self.surfaces else "tooth"

    @target_kind.setter
    def target_kind(self, value: Optional[str]):
        self._target_kind = value


class TreatmentSession(Base):
    __tablename__ = "treatment_sessions"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    treatment_id = Column(Integer, ForeignKey("treatments.id"), index=True)
    session_date = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    next_session_date = Column(DateTime, nullable=True)
    notes = Column(Text, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    treatment = relationship("Treatment", back_populates="treatment_sessions")


class Prescription(Base):
    __tablename__ = "prescriptions"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"))
    medications = Column(Text)
    notes = Column(Text, nullable=True)
    date = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    patient = relationship("Patient", back_populates="prescriptions")


class Laboratory(Base):
    __tablename__ = "laboratories"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    phone = Column(String, nullable=True)
    address = Column(String, nullable=True)
    contact_person = Column(String, nullable=True)
    email = Column(String, nullable=True)
    specialties = Column(String, nullable=True)
    notes = Column(Text, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

    lab_orders = relationship("LabOrder", back_populates="laboratory")
    payments = relationship("LabPayment", back_populates="laboratory")


class LabOrder(Base):
    __tablename__ = "lab_orders"
    __table_args__ = (
        Index("idx_laborder_doctor_date", "doctor_id", "order_date"),
        Index("idx_laborder_tenant_date", "tenant_id", "order_date"),
        Index("ix_lab_orders_tenant_work_item", "tenant_id", "work_item_id"),
        Index("ix_lab_orders_tenant_treatment", "tenant_id", "treatment_id"),
        CheckConstraint("cost >= 0", name="ck_lab_orders_cost_nonnegative"),
        CheckConstraint(
            "price_to_patient >= 0", name="ck_lab_orders_patient_price_nonnegative"
        ),
        CheckConstraint(
            "supplier_credit_amount >= 0",
            name="ck_lab_orders_supplier_credit_nonnegative",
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
    laboratory_id = Column(Integer, ForeignKey("laboratories.id"), index=True)
    work_item_id = Column(
        Integer,
        ForeignKey(
            "clinical_work_items.id",
            ondelete="SET NULL",
            name="fk_lab_orders_work_item_id",
        ),
        nullable=True,
        index=True,
    )
    treatment_id = Column(
        Integer,
        ForeignKey(
            "treatments.id",
            ondelete="SET NULL",
            name="fk_lab_orders_treatment_id",
        ),
        nullable=True,
        index=True,
    )
    work_type = Column(String)
    tooth_number = Column(String, nullable=True)
    tooth_prescription = Column(Text, nullable=True)
    shade = Column(String, nullable=True)
    material = Column(String, nullable=True)
    cost = Column(Numeric(14, 2), default=0.0)
    price_to_patient = Column(Numeric(14, 2), default=0.0)
    supplier_credit_amount = Column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default=text("0.00"),
    )
    cancellation_settlement_policy = Column(String(32), nullable=True)
    status = Column(String, default="pending")
    revision_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    notes = Column(Text, nullable=True)
    order_date = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )
    delivery_date = Column(DateTime, nullable=True)
    received_date = Column(DateTime, nullable=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)

    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    patient = relationship("Patient", back_populates="lab_orders")
    laboratory = relationship("Laboratory", back_populates="lab_orders")
    doctor = relationship("User", back_populates="lab_orders")
    work_item = relationship("ClinicalWorkItem", back_populates="lab_orders")
    treatment = relationship("Treatment", back_populates="lab_orders", foreign_keys=[treatment_id])
    payments = relationship("LabPayment", back_populates="lab_order")


class Procedure(Base):
    __tablename__ = "procedures"

    # REGRESSION (2026-06-20): `name` was `unique=True` (globally unique across the
    # whole table), which collided with the multi-tenant model — `tenant_id` is
    # nullable and `or_(tenant_id == X, tenant_id.is_(NULL))` filtering is used in
    # crud/procedure.py and 7+ other places (global-catalog + tenant-override pattern).
    # A naive UniqueConstraint('tenant_id','name') would NOT catch duplicate globals,
    # because in Postgres NULL != NULL for unique constraints. Hence two partial
    # unique indexes (Postgres-only feature; partial uniqueness is an INDEX, not a
    # table CONSTRAINT):
    #   - tenant-scoped rows: name unique within a tenant
    #   - global rows (tenant_id IS NULL): name unique among globals
    __table_args__ = (
        Index(
            "uq_procedures_tenant_name",
            "tenant_id", "name",
            unique=True,
            postgresql_where=text("tenant_id IS NOT NULL"),
            sqlite_where=text("tenant_id IS NOT NULL"),
        ),
        Index(
            "uq_procedures_global_name",
            "name",
            unique=True,
            postgresql_where=text("tenant_id IS NULL"),
            sqlite_where=text("tenant_id IS NULL"),
        ),
        Index(
            "uq_procedures_tenant_code",
            "tenant_id", "code",
            unique=True,
            postgresql_where=text("code IS NOT NULL"),
            sqlite_where=text("code IS NOT NULL"),
        ),
        CheckConstraint("price >= 0", name="ck_procedures_price_nonnegative"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    code = Column(String(64), nullable=True)
    category = Column(String(64), nullable=True)
    price = Column(Numeric(14, 2))
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)


class ProcedureChartStyle(Base):
    __tablename__ = "procedure_chart_styles"

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "procedure_name", name="uq_procedure_chart_styles_tenant_procedure"
        ),
        CheckConstraint(
            "template IN ('REST_COMPOSITE', 'ENDO_RCT', 'PROS_CROWN', 'PROS_BRIDGE', 'IMPLANT_FIXTURE', 'IMPLANT_CROWN', 'SURG_EXTRACTION', 'MARKER', 'NONE')",
            name="ck_procedure_chart_styles_template",
        ),
        CheckConstraint(
            "color_key IS NULL OR color_key IN ('blue', 'teal', 'green', 'lime', 'amber', 'orange', 'purple', 'indigo', 'pink', 'cyan', 'slate', 'brown')",
            name="ck_procedure_chart_styles_color_key",
        ),
        CheckConstraint(
            "template != 'NONE' OR color_key IS NULL",
            name="ck_procedure_chart_styles_none_no_color",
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
    procedure_name = Column(String(255), nullable=False)
    template = Column(String(32), nullable=False)
    color_key = Column(String(16), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )

