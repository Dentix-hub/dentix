from decimal import Decimal

from .base import (
    Base,
    Integer,
    String,
    Boolean,
    DateTime,
    Numeric,
    Text,
    ForeignKey,
    relationship,
    datetime,
    timezone,
    Mapped,
    mapped_column,
    UniqueConstraint,
)
from sqlalchemy import CheckConstraint
from sqlalchemy import column
from backend.core.security import EncryptedString
from rls.schemas import Command, ConditionArg, Permissive


class SubscriptionPlan(Base):
    __tablename__ = "subscription_plans"
    __table_args__ = (
        CheckConstraint("price >= 0", name="ck_subscription_plans_price_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String, unique=True, index=True)
    display_name_ar: Mapped[str] = mapped_column(String)
    price: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0.00"))
    duration_days: Mapped[int] = mapped_column(Integer, default=30)
    max_users: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_patients: Mapped[int | None] = mapped_column(Integer, nullable=True)
    features: Mapped[str | None] = mapped_column(Text, nullable=True)

    # AI Limits
    is_ai_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_daily_limit: Mapped[int] = mapped_column(Integer, default=0)  # 0 = disabled
    ai_features: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list of allowed tools/features

    is_default: Mapped[bool] = mapped_column(Boolean, default=False)  # New Default Feature
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    billing_cycle_unit: Mapped[str] = mapped_column(String(20), nullable=False, default="month", server_default="month")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

    tenants = relationship("Tenant", back_populates="subscription_plan", foreign_keys="[Tenant.plan_id]")
    payments = relationship("SubscriptionPayment", back_populates="plan")


class SubscriptionPayment(Base):
    __tablename__ = "subscription_payments"
    __table_args__ = (
        UniqueConstraint(
            "provider", "provider_payment_id", name="uq_subscription_payment_provider_id"
        ),
        CheckConstraint("amount > 0", name="ck_subscription_payments_amount_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"))
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("subscription_plans.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    payment_method: Mapped[str] = mapped_column(String)
    payment_date: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    paid_by: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    provider_status: Mapped[str | None] = mapped_column(String, nullable=True)

    tenant = relationship("Tenant", back_populates="payments")
    plan = relationship("SubscriptionPlan", back_populates="payments")


class SubscriptionCheckout(Base):
    """Server-owned checkout state used to validate provider webhooks."""

    __tablename__ = "subscription_checkouts"
    __table_args__ = (
        CheckConstraint(
            "expected_amount >= 0",
            name="ck_subscription_checkouts_amount_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    provider_reference: Mapped[str] = mapped_column(
        String(120), nullable=False, unique=True, index=True
    )
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("subscription_plans.id"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    expected_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EGP")
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="pending", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    provider_payment_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )


class SubscriptionRenewalRequest(Base):
    """Durable idempotency record for one privileged manual renewal request."""

    __tablename__ = "subscription_renewal_requests"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_subscription_renewal_tenant_key",
        ),
    )
    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda tenant_id: column("tenant_id") == tenant_id,
        )
    ]

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("total_revenue >= 0", name="ck_tenants_revenue_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String, index=True)  # Non-unique
    logo: Mapped[str | None] = mapped_column(String, nullable=True)
    subscription_status: Mapped[str] = mapped_column(String, default="active")

    # Enterprise Subscription Fields
    grace_period_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    auto_suspend_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    payment_failed_count: Mapped[int] = mapped_column(Integer, default=0)
    manual_override_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    subscription_start_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    subscription_end_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    billing_day_anchor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    future_plan_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True
    )
    future_plan_start_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    scheduled_downgrade_plan_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True
    )
    plan: Mapped[str] = mapped_column(String, default="trial")  # Legacy
    plan_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("subscription_plans.id"), nullable=True)
    domain: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Africa/Cairo",
        server_default="Africa/Cairo",
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    restore_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    total_revenue: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal("0.00")
    )

    # Backup Settings
    backup_frequency: Mapped[str] = mapped_column(String, default="off")
    google_refresh_token: Mapped[str | None] = mapped_column(
        EncryptedString(2048), nullable=True
    )
    google_account_sub: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_account_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    google_connection_status: Mapped[str] = mapped_column(String(32), nullable=False, default="disconnected", server_default="disconnected")
    google_connection_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    google_root_folder_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_backup_folder_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_image_folder_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_backup_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Prescription Header Info
    doctor_name: Mapped[str | None] = mapped_column(String, nullable=True)
    doctor_title: Mapped[str | None] = mapped_column(String, nullable=True)
    clinic_address: Mapped[str | None] = mapped_column(String, nullable=True)
    clinic_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String, nullable=True)  # Administrative contact from registration
    print_header_image: Mapped[str | None] = mapped_column(String, nullable=True)
    print_footer_image: Mapped[str | None] = mapped_column(String, nullable=True)

    # Soft Delete
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    users = relationship("User", back_populates="tenant")
    subscription_plan = relationship("SubscriptionPlan", foreign_keys=[plan_id], back_populates="tenants")
    future_plan = relationship("SubscriptionPlan", foreign_keys=[future_plan_id])
    scheduled_downgrade_plan = relationship(
        "SubscriptionPlan", foreign_keys=[scheduled_downgrade_plan_id]
    )
    payments = relationship(
        "SubscriptionPayment", back_populates="tenant", cascade="all, delete-orphan"
    )
    commercial_overrides = relationship(
        "CommercialTenantOverride", back_populates="tenant", cascade="all, delete-orphan"
    )


class CommercialTenantOverride(Base):
    """Commercial capability override for a tenant (inherit/allow/deny)."""

    __tablename__ = "commercial_tenant_overrides"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "capability_key",
            name="uq_commercial_tenant_override_tenant_key",
        ),
        CheckConstraint(
            "override_value IN ('allow', 'deny', 'inherit')",
            name="ck_commercial_tenant_override_value",
        ),
    )
    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda tenant_id: column("tenant_id") == tenant_id,
        )
    ]

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    override_value: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    tenant = relationship("Tenant", back_populates="commercial_overrides")
    created_by = relationship("User")

