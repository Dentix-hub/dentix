from sqlalchemy import Boolean, CheckConstraint, Column, Integer, String, ForeignKey, Date, Float, Numeric, DateTime, Text, Index, column, func, text
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
from decimal import Decimal
from .base import Base
from rls.schemas import Permissive, ConditionArg, Command


class Warehouse(Base):
    __tablename__ = "warehouses"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    type = Column(String, default="MAIN")  # MAIN, CLINIC

    stock_items = relationship("StockItem", back_populates="warehouse")
    tenant = relationship("Tenant")


class MaterialCategory(Base):
    __tablename__ = "material_categories"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True, index=True)
    name_en = Column(String, nullable=False)
    name_ar = Column(String, nullable=False)
    default_type = Column(String, default="DIVISIBLE")  # DIVISIBLE / NON_DIVISIBLE
    default_unit = Column(String, default="g")

    __table_args__ = (
        Index(
            "uq_material_categories_global_name_en",
            func.lower(name_en),
            unique=True,
            postgresql_where=text("tenant_id IS NULL"),
            sqlite_where=text("tenant_id IS NULL"),
        ),
        Index(
            "uq_material_categories_tenant_name_en",
            "tenant_id",
            func.lower(name_en),
            unique=True,
            postgresql_where=text("tenant_id IS NOT NULL"),
            sqlite_where=text("tenant_id IS NOT NULL"),
        ),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select],
            custom_expr=lambda x: (column("tenant_id") == x)
            | column("tenant_id").is_(None),
        ),
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.insert, Command.update, Command.delete],
            custom_expr=lambda x: column("tenant_id") == x,
        ),
    ]

    materials = relationship("Material", back_populates="category")


class Material(Base):
    __tablename__ = "materials"
    __table_args__ = (
        CheckConstraint(
            "standard_price IS NULL OR standard_price >= 0",
            name="ck_materials_standard_price_nonnegative",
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
    name = Column(String, nullable=False, index=True)
    type = Column(String, nullable=False)  # DIVISIBLE, NON_DIVISIBLE
    base_unit = Column(String, nullable=False)  # e.g., "ml", "g", "ampoule"
    alert_threshold = Column(Integer, default=10)
    standard_price = Column(
        Numeric(18, 6), default=0.0, nullable=True
    )  # Reference Cost (Market Price)
    max_uses = Column(Integer, default=1)  # For tools like endo files

    category_id = Column(Integer, ForeignKey("material_categories.id"), nullable=True)
    brand = Column(String, nullable=True)  # e.g. "3M Filtek Z350"

    # Optional: packaging info for UI conversions (e.g. 1 Box = 50 Ampoules)
    packaging_ratio = Column(Float, default=1.0)
    is_deleted = Column(Boolean, default=False, nullable=False, server_default=text("false"))
    deleted_at = Column(DateTime, nullable=True)

    category = relationship("MaterialCategory", back_populates="materials")
    batches = relationship("Batch", back_populates="material")
    tenant = relationship("Tenant")


class Batch(Base):
    __tablename__ = "batches"
    __table_args__ = (
        CheckConstraint("cost_per_unit >= 0", name="ck_batches_unit_cost_nonnegative"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    material_id = Column(
        Integer, ForeignKey("materials.id"), nullable=False, index=True
    )
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    batch_number = Column(String, nullable=False)
    expiry_date = Column(Date, nullable=False, index=True)
    supplier = Column(String, nullable=True)
    cost_per_unit = Column(Numeric(18, 6), default=0.0)
    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    material = relationship("Material", back_populates="batches")
    stock_items = relationship("StockItem", back_populates="batch")
    tenant = relationship("Tenant")


class StockItem(Base):
    __tablename__ = "stock_items"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_stock_items_quantity_nonnegative"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    warehouse_id = Column(
        Integer, ForeignKey("warehouses.id"), nullable=False, index=True
    )
    batch_id = Column(Integer, ForeignKey("batches.id"), nullable=False, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    quantity = Column(Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0")  # In Base Units

    warehouse = relationship("Warehouse", back_populates="stock_items")
    batch = relationship("Batch", back_populates="stock_items")
    sessions = relationship("MaterialSession", back_populates="stock_item")
    movements = relationship("StockMovement", back_populates="stock_item")
    tenant = relationship("Tenant")


class MaterialSession(Base):
    """
    Tracks usage of opened DIVISIBLE materials (e.g. opened Bond bottle)
    or REUSABLE tools (e.g. Endo Files).
    """

    __tablename__ = "material_sessions"
    __table_args__ = (
        Index(
            "uq_material_sessions_one_active_per_stock_item",
            "tenant_id",
            "stock_item_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
            sqlite_where=text("status = 'ACTIVE'"),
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
    stock_item_id = Column(
        Integer, ForeignKey("stock_items.id"), nullable=False, index=True
    )
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=True, index=True)
    opened_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    status = Column(String, default="ACTIVE")  # ACTIVE, CLOSED
    is_disposed = Column(Boolean, default=False)  # For reusable tools
    disposal_reason = Column(String, nullable=True) # e.g. "Bent", "Broken", "Natural end"
    remaining_est = Column(
        Numeric(14, 4), default=Decimal("1"), server_default="1"
    )  # Estimated remaining quantity/fraction
    current_uses = Column(Integer, default=0)  # Counter for tool usage
    doctor_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Smart Learning Fields & PR-15 Divisible Session Accounting
    closed_at = Column(DateTime, nullable=True)
    opened_quantity = Column(Numeric(14, 4), nullable=True)
    waste_quantity = Column(Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0")
    total_amount_consumed = Column(
        Numeric(14, 4), nullable=True
    )  # Actual amount consumed when closed

    stock_item = relationship("StockItem", back_populates="sessions")
    doctor = relationship("User")


class StockMovement(Base):
    __tablename__ = "stock_movements"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    stock_item_id = Column(
        Integer, ForeignKey("stock_items.id"), nullable=False, index=True
    )
    change_amount = Column(Numeric(14, 4), nullable=False)  # Base units (+ve or -ve)
    unit_cost_snapshot = Column(Numeric(18, 6), nullable=True)
    is_legacy_unknown_ratio = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    reason = Column(
        String, nullable=False
    )  # PURCHASE, TRANSFER, USAGE, EXPIRED, ADJUSTMENT, WASTE, COUNT_CORRECTION
    reference_id = Column(String, nullable=True)  # Link to Treatment ID or Order ID
    notes = Column(Text, nullable=True)
    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    performed_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    stock_item = relationship("StockItem", back_populates="movements")
    user = relationship("User")


class ProcedureMaterialWeight(Base):
    """
    Smart Inventory: Relative weights for procedure complexity.
    Example: Class I = 1.0, Class II = 1.5
    """

    __tablename__ = "procedure_material_weights"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    procedure_id = Column(
        Integer, ForeignKey("procedures.id"), nullable=False, index=True
    )
    material_id = Column(
        Integer, ForeignKey("materials.id"), nullable=True, index=True
    )
    category_id = Column(
        Integer, ForeignKey("material_categories.id"), nullable=True
    )
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=True)  # NULL = global default

    weight = Column(Float, default=1.0)
    current_average_usage = Column(Float, default=0.0)  # Learned average (e.g. 0.23g)

    # Optional: Confidence level or sample size
    sample_size = Column(Integer, default=0)

    # Relationships
    material = relationship("Material")
    category = relationship("MaterialCategory")
    procedure = relationship("Procedure")


class MaterialLearningLog(Base):
    """
    Audit trail for how the system calculated usage.
    """

    __tablename__ = "material_learning_logs"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    session_id = Column(Integer, ForeignKey("material_sessions.id"), nullable=False)

    material_id = Column(Integer, ForeignKey("materials.id"), nullable=False)
    total_consumed = Column(Float, nullable=False)  # e.g. 5.0g

    # JSON Details
    calculation_data = Column(Text, nullable=True)
    # {
    #   "treatments_count": 5,
    #   "total_weight": 34.5,
    #   "unit_weight_value": 0.145,
    #   "procedure_breakdown": [...]
    # }

    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )


class TreatmentMaterialUsage(Base):
    """Links each treatment or care session to the materials used."""

    __tablename__ = "treatment_material_usages"
    __table_args__ = (
        CheckConstraint(
            "cost_calculated IS NULL OR cost_calculated >= 0",
            name="ck_treatment_material_usage_cost_nonnegative",
        ),
        CheckConstraint(
            "treatment_id IS NOT NULL OR care_session_id IS NOT NULL",
            name="ck_tmu_treatment_or_care_session_required",
        ),
        Index("ix_tmu_tenant_care_session", "tenant_id", "care_session_id"),
        Index("ix_tmu_tenant_work_item", "tenant_id", "work_item_id"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True)
    treatment_id = Column(Integer, ForeignKey("treatments.id"), nullable=True, index=True)
    care_session_id = Column(
        Integer,
        ForeignKey(
            "care_sessions.id",
            ondelete="SET NULL",
            name="fk_treatment_material_usages_care_session_id",
        ),
        nullable=True,
        index=True,
    )
    work_item_id = Column(
        Integer,
        ForeignKey(
            "clinical_work_items.id",
            ondelete="SET NULL",
            name="fk_treatment_material_usages_work_item_id",
        ),
        nullable=True,
        index=True,
    )
    material_id = Column(Integer, ForeignKey("materials.id"), nullable=False, index=True)
    session_id = Column(Integer, ForeignKey("material_sessions.id"), nullable=True)

    weight_score = Column(Float, default=1.0)       # Relative weight for this procedure
    quantity_used = Column(Float, nullable=True)     # Calculated AFTER session closes (for DIVISIBLE)
    cost_calculated = Column(Numeric(18, 6), nullable=True)  # Back-calculated cost

    is_manual_override = Column(Boolean, default=False)  # Doctor adjusted manually

    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    created_at = Column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    treatment = relationship("Treatment")
    material = relationship("Material")
    session = relationship("MaterialSession")
    care_session = relationship("CareSession", back_populates="material_usages")
    work_item = relationship("ClinicalWorkItem")
