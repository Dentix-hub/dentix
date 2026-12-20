"""Append-only confirmation audit table for Phase 1B Medical Alerts (Decision R1).

Stores IDs and structured keys ONLY — zero free text, zero PHI.
Enforces FORCE RLS with SELECT and INSERT policies only.
"""

from __future__ import annotations

from datetime import datetime, timezone

from rls.schemas import Command, ConditionArg, Permissive
from sqlalchemy import (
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

MEDICAL_ALERT_KEYS: tuple[str, ...] = (
    "blood_thinners_surgical",
    "pregnancy_radiograph",
    "pregnancy_restricted_drug",
    "drug_allergy",
)


class MedicalAlertConfirmation(Base):
    """Records a clinician's explicit acknowledgement of a medical alert."""

    __tablename__ = "medical_alert_confirmations"

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    patient_id = Column(Integer, ForeignKey("patients.id"), nullable=False, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    alert_key = Column(String(64), nullable=False)
    procedure_ref = Column(String(128), nullable=False)
    confirmed_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "alert_key IN ('blood_thinners_surgical', 'pregnancy_radiograph', 'pregnancy_restricted_drug', 'drug_allergy')",
            name="ck_mac_alert_key",
        ),
        Index(
            "ix_mac_tenant_patient_confirmed",
            "tenant_id",
            "patient_id",
            "confirmed_at",
        ),
    )
