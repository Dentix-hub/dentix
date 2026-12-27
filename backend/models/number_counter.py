"""Tenant-scoped monotonic high-water counters for file and receipt numbers (PR-05 / M-01)."""

from __future__ import annotations

from datetime import datetime, timezone

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    column,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TenantNumberCounter(Base):
    """Stores the highest issued number per ``(tenant_id, kind)``.

    Retained across Alembic downgrades and advanced to
    ``max(existing_floor, live_max, archived_floor, explicit_floor)`` so
    deleted or restored numbers are never reused.
    """

    __tablename__ = "tenant_number_counters"
    __table_args__ = (
        UniqueConstraint("tenant_id", "kind", name="uq_tenant_number_counters_tenant_kind"),
        CheckConstraint(
            "kind IN ('patient_file', 'payment_receipt')",
            name="ck_tenant_number_counters_kind",
        ),
        CheckConstraint(
            "last_issued >= 0",
            name="ck_tenant_number_counters_nonnegative",
        ),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    last_issued: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
