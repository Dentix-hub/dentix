"""
Lab Service

Central service for laboratory and lab order operations:
- Laboratory CRUD
- Lab order lifecycle (create → send → receive → complete)
- Lab order ↔ treatment synchronization for billing
- Lab payments and balance tracking
"""

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional, Dict, Any, Sequence
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from backend import models, schemas
from backend.clinical.lab_fsm import (
    LabFsmViolationError,
    apply_status_change,
    record_initial_status,
    resolve_lab_fsm_mode,
    safe_allowed_next_states,
)
from backend.core.money import as_decimal, quantize_money
from backend.services.cache_service import invalidate_dashboard_cache
from backend.utils.audit_logger import log_admin_action

logger = logging.getLogger(__name__)

TREATMENT_LINK_PREFIX = "Link:LabOrder:"


ALLOWED_CANCELLATION_SETTLEMENT_POLICIES = frozenset(
    {"supplier_credit", "supplier_refund", "forfeited_cost"}
)


class LabServiceError(ValueError):
    """Domain error carrying an HTTP status code while remaining a ValueError."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class LabCancellationSettlementRequiredError(LabServiceError):
    """Raised when cancelling a paid lab order without an explicit settlement decision."""

    def __init__(self, detail: str = "Paid lab order cancellation requires an explicit settlement decision (supplier_credit, supplier_refund, or forfeited_cost)."):
        super().__init__(409, detail)


async def get_order_payment_map(
    db: AsyncSession, tenant_id: int, order_ids: Sequence[int]
) -> dict[int, Decimal]:
    """Single grouped query summing payments per lab_order_id. Prevents N+1."""
    if not order_ids:
        return {}
    stmt = (
        select(
            models.LabPayment.lab_order_id,
            func.coalesce(func.sum(models.LabPayment.amount), 0),
        )
        .where(
            models.LabPayment.tenant_id == tenant_id,
            models.LabPayment.lab_order_id.in_(order_ids),
        )
        .group_by(models.LabPayment.lab_order_id)
    )
    rows = (await db.execute(stmt)).all()
    return {
        order_id: quantize_money(as_decimal(total_paid))
        for order_id, total_paid in rows
        if order_id is not None
    }


def compute_order_payment_fields(
    cost: Any,
    paid_amount: Any,
    status: Optional[str],
) -> tuple[Decimal, Decimal, str]:
    """Derive paid_amount, remaining_amount, payment_status according to accounting rules."""
    cost_d = quantize_money(as_decimal(cost))
    paid_d = quantize_money(as_decimal(paid_amount))
    is_cancelled = (status or "").lower() == "cancelled"

    if is_cancelled:
        payment_status = "cancelled"
        remaining_d = Decimal("0.00")
    elif cost_d <= Decimal("0.00"):
        payment_status = "no_cost"
        remaining_d = Decimal("0.00")
    elif paid_d >= cost_d:
        payment_status = "paid"
        remaining_d = Decimal("0.00")
    elif paid_d > Decimal("0.00"):
        payment_status = "partial"
        remaining_d = quantize_money(cost_d - paid_d)
    else:
        payment_status = "unpaid"
        remaining_d = quantize_money(cost_d)

    return paid_d, remaining_d, payment_status


def format_lab_order_dict(
    order: models.LabOrder,
    paid_amount: Decimal | None = None,
    patient_name: str | None = None,
    laboratory_name: str | None = None,
    is_existing: bool | None = None,
    fsm_mode: str = "off",
) -> dict:
    """Serialize a LabOrder ORM instance to a dict matching schemas.LabOrder with derived fields."""
    order_dict = schemas.LabOrder.model_validate(order).model_dump()
    paid_d, remaining_d, payment_status = compute_order_payment_fields(
        order.cost, paid_amount, order.status
    )
    order_dict["paid_amount"] = float(paid_d)
    order_dict["remaining_amount"] = float(remaining_d)
    order_dict["supplier_credit_amount"] = float(
        quantize_money(as_decimal(getattr(order, "supplier_credit_amount", 0) or 0))
    )
    order_dict["cancellation_settlement_policy"] = getattr(
        order, "cancellation_settlement_policy", None
    )
    order_dict["payment_status"] = payment_status
    order_dict["revision_count"] = int(getattr(order, "revision_count", 0) or 0)
    order_dict["allowed_next_states"] = (
        None if fsm_mode == "off" else safe_allowed_next_states(order.status)
    )
    if patient_name is not None:
        order_dict["patient_name"] = patient_name
    elif order.patient:
        order_dict["patient_name"] = order.patient.name
    if laboratory_name is not None:
        order_dict["laboratory_name"] = laboratory_name
    elif order.laboratory:
        order_dict["laboratory_name"] = order.laboratory.name
    if is_existing is not None:
        order_dict["is_existing"] = is_existing
    return order_dict


async def get_unpaid_orders_count(
    db: AsyncSession, tenant_id: int, laboratory_id: int | None = None
) -> int:
    """Count non-cancelled orders with cost > 0 where total payments < cost."""
    pay_sub = (
        select(
            models.LabPayment.lab_order_id.label("order_id"),
            func.sum(models.LabPayment.amount).label("paid_total"),
        )
        .where(
            models.LabPayment.tenant_id == tenant_id,
            models.LabPayment.lab_order_id.isnot(None),
        )
        .group_by(models.LabPayment.lab_order_id)
        .subquery()
    )

    stmt = (
        select(func.count(models.LabOrder.id))
        .outerjoin(pay_sub, models.LabOrder.id == pay_sub.c.order_id)
        .where(
            models.LabOrder.tenant_id == tenant_id,
            models.LabOrder.status != "cancelled",
            models.LabOrder.cost > 0,
            func.coalesce(pay_sub.c.paid_total, 0) < models.LabOrder.cost,
        )
    )
    if laboratory_id is not None:
        stmt = stmt.where(models.LabOrder.laboratory_id == laboratory_id)

    res = await db.execute(stmt)
    return res.scalar() or 0


async def get_unallocated_payments_stats(
    db: AsyncSession, tenant_id: int, laboratory_id: int | None = None
) -> tuple[Decimal, int]:
    """Return (unallocated_payments_total, unallocated_payments_count) where lab_order_id IS NULL."""
    stmt = select(
        func.coalesce(func.sum(models.LabPayment.amount), 0),
        func.count(models.LabPayment.id),
    ).where(
        models.LabPayment.tenant_id == tenant_id,
        models.LabPayment.lab_order_id.is_(None),
    )
    if laboratory_id is not None:
        stmt = stmt.where(models.LabPayment.laboratory_id == laboratory_id)
    row = (await db.execute(stmt)).one()
    return quantize_money(as_decimal(row[0])), int(row[1] or 0)


def _get_lab_procedure_name(work_type: str, material: str = None) -> str:
    """Generate procedure name for lab work treatment."""
    if material:
        return f"عمل معمل: {work_type} - {material}"
    return f"عمل معمل: {work_type}"


class LabService:
    """Central lab logic - SINGLE SOURCE OF TRUTH."""

    def __init__(self, db: AsyncSession, tenant_id: int):
        self.db = db
        self.tenant_id = tenant_id

    async def ensure_commercial_writes_enabled(self) -> None:
        """Enforce commercial entitlement for laboratory mutations."""
        from fastapi import HTTPException
        from sqlalchemy.orm import selectinload
        from backend.core.config import get_subscription_enforcement_mode
        from backend.core.commercial_registry import CapabilityKey
        from backend.services.entitlement_service import EntitlementService

        mode = get_subscription_enforcement_mode()
        if mode in {"off", "observe"}:
            return
        if not self.tenant_id or not hasattr(self.db, "execute"):
            return
        stmt = (
            select(models.Tenant)
            .options(selectinload(models.Tenant.subscription_plan))
            .where(models.Tenant.id == self.tenant_id)
        )
        res = await self.db.execute(stmt)
        tenant = res.scalar_one_or_none()
        if tenant:
            emergency_restrictions, commercial_overrides = (
                await EntitlementService.async_resolve_restrictions_and_overrides(
                    self.db, self.tenant_id
                )
            )
            eval_res = EntitlementService.evaluate_tenant_entitlements(
                tenant,
                override_mode=mode,
                emergency_restrictions=emergency_restrictions,
                commercial_overrides=commercial_overrides,
            )
            lab_dec = eval_res.commercial_decisions.get(CapabilityKey.LABORATORIES.value, {})
            if not lab_dec.get("allowed", True):
                detail_msg = (
                    lab_dec.get("explanation_ar")
                    or lab_dec.get("explanation_en")
                    or eval_res.reason
                    or "خاصية إدارة المعامل غير مفعلة في باقة اشتراك العيادة."
                )
                raise HTTPException(status_code=403, detail=detail_msg)

    # --- Laboratory CRUD ---

    async def get_laboratories(self) -> List[models.Laboratory]:
        stmt = (
            select(models.Laboratory)
            .where(models.Laboratory.tenant_id == self.tenant_id)
            .order_by(models.Laboratory.name)
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_laboratory(self, lab_id: int) -> Optional[models.Laboratory]:
        stmt = select(models.Laboratory).where(
            models.Laboratory.id == lab_id,
            models.Laboratory.tenant_id == self.tenant_id,
        )
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def create_laboratory(self, data: schemas.LaboratoryCreate) -> models.Laboratory:
        await self.ensure_commercial_writes_enabled()
        lab = models.Laboratory(**data.model_dump(), tenant_id=self.tenant_id)
        self.db.add(lab)
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(lab)
        return lab

    async def update_laboratory(
        self, lab_id: int, data: schemas.LaboratoryUpdate
    ) -> models.Laboratory:
        await self.ensure_commercial_writes_enabled()
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        update_data = data.model_dump(exclude_unset=True)
        for key, value in update_data.items():
            setattr(lab, key, value)

        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(lab)
        return lab

    async def delete_laboratory(self, lab_id: int) -> bool:
        await self.ensure_commercial_writes_enabled()
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")
        await self.db.delete(lab)
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        return True

    # --- Lab Orders ---

    async def get_lab_orders(
        self, laboratory_id: int = None, status: str = None
    ) -> List[models.LabOrder]:
        stmt = select(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id
        )
        if laboratory_id:
            stmt = stmt.where(models.LabOrder.laboratory_id == laboratory_id)
        if status:
            stmt = stmt.where(models.LabOrder.status == status)
        stmt = stmt.order_by(models.LabOrder.order_date.desc())
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def get_lab_order(self, order_id: int, *, for_update: bool = False) -> Optional[models.LabOrder]:
        stmt = select(models.LabOrder).where(
            models.LabOrder.id == order_id,
            models.LabOrder.tenant_id == self.tenant_id,
        )
        if for_update:
            bind = self.db.bind or self.db.get_bind()
            if bind and bind.dialect.name == "postgresql":
                # Re-read any cached order after waiting for a payment/cost writer.
                stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def create_lab_order(
        self,
        data: schemas.LabOrderCreate,
        doctor_id: int | None,
        *,
        commit: bool = True,
        return_meta: bool = False,
        source: str = "service",
    ) -> models.LabOrder | tuple[models.LabOrder, bool]:
        """Create a lab order and its billable treatment atomically."""
        await self.ensure_commercial_writes_enabled()
        stmt_patient = select(models.Patient).where(
            models.Patient.id == data.patient_id,
            models.Patient.tenant_id == self.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
        patient = (await self.db.execute(stmt_patient)).scalars().first()
        if not patient:
            raise LabServiceError(404, "Patient not found")

        stmt_lab = select(models.Laboratory).where(
            models.Laboratory.id == data.laboratory_id,
            models.Laboratory.tenant_id == self.tenant_id,
        )
        lab = (await self.db.execute(stmt_lab)).scalars().first()
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        # Native work-item references require the same tenant, patient and gate
        # even when callers bypass the HTTP router.
        if data.work_item_id is not None:
            from backend.services.feature_service import FeatureFlagService
            if not await FeatureFlagService.is_feature_enabled(self.db, "clinical_vnext_native_writes", self.tenant_id):
                raise LabServiceError(404, "Clinical native writes are disabled")
            work_item = (await self.db.execute(select(models.ClinicalWorkItem).where(
                models.ClinicalWorkItem.id == data.work_item_id,
                models.ClinicalWorkItem.tenant_id == self.tenant_id,
                models.ClinicalWorkItem.patient_id == data.patient_id,
            ))).scalars().first()
            if not work_item:
                raise LabServiceError(404, "Clinical work item not found")
            if work_item.lab_choice == "in_clinic":
                raise LabServiceError(422, "لا يمكن إضافة طلب معمل لعلاج داخل العيادة")
            from backend.clinical.lab_links import validate_work_item_lab_link
            try:
                await validate_work_item_lab_link(self.db, tenant_id=self.tenant_id, work_item=work_item, order=data)
            except ValueError as exc:
                raise LabServiceError(422, str(exc)) from exc

        # G12-M16: Handoff idempotency - return existing active lab order if one exists
        if data.work_item_id is not None:
            stmt_existing = (
                select(models.LabOrder)
                .where(
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.LabOrder.work_item_id == data.work_item_id,
                    models.LabOrder.status != "cancelled",
                )
                .order_by(models.LabOrder.id.desc())
            )
            existing_order = (await self.db.execute(stmt_existing)).scalars().first()
            if existing_order:
                return (existing_order, True) if return_meta else existing_order

        if data.treatment_id is not None:
            stmt_treatment = select(models.Treatment).where(
                models.Treatment.id == data.treatment_id,
                models.Treatment.tenant_id == self.tenant_id,
                models.Treatment.patient_id == data.patient_id,
                models.Treatment.is_deleted == False,  # noqa: E712
            )
            treatment = (await self.db.execute(stmt_treatment)).scalars().first()
            if not treatment:
                raise LabServiceError(404, "Treatment not found")
            if treatment.lab_choice == "in_clinic":
                raise LabServiceError(422, "لا يمكن إضافة طلب معمل لعلاج داخل العيادة")
            from backend.clinical.lab_links import validate_treatment_lab_link
            try:
                validate_treatment_lab_link(treatment, data)
            except ValueError as exc:
                raise LabServiceError(422, str(exc)) from exc

            # D3 / Step 2: Idempotency - return existing active non-cancelled lab order if present
            stmt_existing = (
                select(models.LabOrder)
                .where(
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.LabOrder.treatment_id == data.treatment_id,
                    models.LabOrder.status != "cancelled",
                )
                .order_by(models.LabOrder.id.desc())
            )
            existing_order = (await self.db.execute(stmt_existing)).scalars().first()
            if existing_order:
                return (existing_order, True) if return_meta else existing_order

        paid_now_d = quantize_money(as_decimal(getattr(data, "paid_now", 0)))
        cost_d = quantize_money(as_decimal(data.cost))
        if paid_now_d > 0 and paid_now_d > cost_d:
            raise LabServiceError(400, "المبلغ المدفوع لا يمكن أن يتجاوز تكلفة الطلب")

        fsm_mode = await resolve_lab_fsm_mode(self.db, self.tenant_id)
        db_order = models.LabOrder(
            **data.model_dump(exclude={"paid_now"}),
            tenant_id=self.tenant_id,
            doctor_id=doctor_id,
        )
        self.db.add(db_order)
        # Generate the order ID without persisting a half-complete financial pair.
        await self.db.flush()
        await record_initial_status(
            self.db,
            db_order,
            user=doctor_id,
            source=source,
            mode=fsm_mode,
        )

        if paid_now_d > 0:
            payment = models.LabPayment(
                laboratory_id=data.laboratory_id,
                lab_order_id=db_order.id,
                amount=paid_now_d,
                method="Cash",
                notes=f"دفعة طلب معمل #{db_order.id}",
                tenant_id=self.tenant_id,
            )
            self.db.add(payment)
            await self.db.flush()

        # G12-M08 & G12-M09 / R06 / D3: Decouple lab price from synthetic treatment creation.
        # When linked to a clinical work item or existing treatment, create 0 synthetic treatments!
        if data.work_item_id is None and data.treatment_id is None and db_order.price_to_patient and db_order.price_to_patient > 0:
            await self._create_linked_treatment(db_order, lab)

        if commit:
            await self.db.commit()
            invalidate_dashboard_cache(self.tenant_id)
            await self.db.refresh(db_order)
        else:
            await self.db.flush()
        return (db_order, False) if return_meta else db_order

    async def create_clinical_lab_handoff(
        self,
        patient_id: int,
        work_item_id: int,
        payload: schemas.LabHandoffCreate,
        *,
        current_user: models.User,
        doctor_id: int | None = None,
        source: str = "service",
    ) -> tuple[models.LabOrder, bool, models.Patient, models.Laboratory]:
        """Dispatch a 1-tap lab handoff order linked directly to a ClinicalWorkItem."""
        from backend.clinical.catalog import _PROCEDURE_DEFINITIONS
        from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
        from backend.services.feature_service import FeatureFlagService

        await self.ensure_commercial_writes_enabled()
        native_writes = await FeatureFlagService.is_feature_enabled(
            self.db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, self.tenant_id
        )
        if not native_writes:
            raise LabServiceError(404, "Clinical native writes are disabled")

        patient = (
            await self.db.execute(
                select(models.Patient).where(
                    models.Patient.id == patient_id,
                    models.Patient.tenant_id == self.tenant_id,
                    models.Patient.is_deleted == False,  # noqa: E712
                )
            )
        ).scalars().first()
        if not patient:
            raise LabServiceError(404, "Patient not found")

        work_item = (
            await self.db.execute(
                select(models.ClinicalWorkItem)
                .options(selectinload(models.ClinicalWorkItem.targets))
                .where(
                    models.ClinicalWorkItem.id == work_item_id,
                    models.ClinicalWorkItem.tenant_id == self.tenant_id,
                    models.ClinicalWorkItem.patient_id == patient_id,
                )
            )
        ).scalars().first()
        if not work_item:
            raise LabServiceError(404, "Clinical work item not found")
        if work_item.lab_choice == "in_clinic":
            raise LabServiceError(422, "لا يمكن إضافة طلب معمل لعلاج داخل العيادة")

        lab = (
            await self.db.execute(
                select(models.Laboratory).where(
                    models.Laboratory.id == payload.laboratory_id,
                    models.Laboratory.tenant_id == self.tenant_id,
                )
            )
        ).scalars().first()
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        fsm_mode = await resolve_lab_fsm_mode(self.db, self.tenant_id)
        existing_order = (
            await self.db.execute(
                select(models.LabOrder)
                .options(
                    selectinload(models.LabOrder.patient),
                    selectinload(models.LabOrder.laboratory),
                )
                .where(
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.LabOrder.work_item_id == work_item_id,
                    models.LabOrder.status != "cancelled",
                )
                .order_by(models.LabOrder.id.desc())
            )
        ).scalars().first()
        if existing_order:
            return existing_order, True, patient, lab

        tooth_number = payload.tooth_number
        if not tooth_number and work_item.targets:
            teeth = sorted({str(t.tooth_key) for t in work_item.targets if t.tooth_key})
            tooth_number = ", ".join(teeth) if teeth else None

        work_type = payload.work_type
        if not work_type:
            proc = _PROCEDURE_DEFINITIONS.get(work_item.code)
            work_type = proc.display_name if proc else work_item.code

        db_order = models.LabOrder(
            tenant_id=self.tenant_id,
            patient_id=patient_id,
            laboratory_id=payload.laboratory_id,
            work_item_id=work_item_id,
            work_type=work_type,
            tooth_number=tooth_number,
            shade=payload.shade,
            material=payload.material,
            cost=payload.cost,
            price_to_patient=payload.price_to_patient,
            status="pending",
            notes=payload.notes,
            delivery_date=payload.delivery_date,
            doctor_id=doctor_id,
        )
        self.db.add(db_order)
        await self.db.flush()
        await record_initial_status(
            self.db,
            db_order,
            user=current_user,
            source=source,
            mode=fsm_mode,
        )

        if db_order.shade or db_order.material:
            from backend.clinical.shade_material_sync import sync_lab_order_to_active_care_session_observations
            await sync_lab_order_to_active_care_session_observations(
                self.db, self.tenant_id, db_order, actor_user_id=getattr(current_user, "id", None)
            )

        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(db_order)
        return db_order, False, patient, lab

    async def update_lab_order(
        self,
        order_id: int,
        data: schemas.LabOrderUpdate,
        *,
        actor_user_id: int | None = None,
        current_user=None,
        resolved_doctor_id: int | None = None,
        source: str = "service",
        linked_treatment_stmt_fn=None,
    ) -> models.LabOrder:
        """Update lab order and sync/clean linked treatment."""
        await self.ensure_commercial_writes_enabled()
        order = await self.get_lab_order(order_id, for_update=True)
        if not order:
            raise LabServiceError(404, "Lab order not found")

        fsm_mode = await resolve_lab_fsm_mode(self.db, self.tenant_id)
        update_data = data.model_dump(exclude_unset=True)
        status_reason = update_data.pop("status_reason", None)
        is_revision = bool(update_data.pop("is_revision", False))
        cancellation_settlement_policy = update_data.pop(
            "cancellation_settlement_policy", None
        )
        supplier_credit_amount = update_data.pop("supplier_credit_amount", None)
        # FSM exclusively manages received_date and revision_count.
        update_data.pop("received_date", None)
        update_data.pop("revision_count", None)
        target_status = update_data.pop("status", None)

        if update_data.get("laboratory_id"):
            target_lab = (
                await self.db.execute(
                    select(models.Laboratory).where(
                        models.Laboratory.id == update_data["laboratory_id"],
                        models.Laboratory.tenant_id == self.tenant_id,
                    )
                )
            ).scalars().first()
            if not target_lab:
                raise LabServiceError(404, "Laboratory not found")

        if update_data.get("work_item_id") is not None:
            if order.treatment_id is not None:
                raise LabServiceError(400, "Cannot link work item to a treatment lab order")
            from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
            from backend.services.feature_service import FeatureFlagService
            if not await FeatureFlagService.is_feature_enabled(
                self.db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, self.tenant_id
            ):
                raise LabServiceError(404, "Clinical native writes are disabled")
            work_item = (
                await self.db.execute(
                    select(models.ClinicalWorkItem).where(
                        models.ClinicalWorkItem.id == update_data["work_item_id"],
                        models.ClinicalWorkItem.tenant_id == self.tenant_id,
                        models.ClinicalWorkItem.patient_id == order.patient_id,
                    )
                )
            ).scalars().first()
            if not work_item:
                raise LabServiceError(404, "Clinical work item not found")
            if work_item.lab_choice == "in_clinic":
                raise LabServiceError(422, "لا يمكن إضافة طلب معمل لعلاج داخل العيادة")

        if "treatment_id" in update_data and update_data["treatment_id"] is not None:
            if order.work_item_id is not None or update_data.get("work_item_id") is not None:
                raise LabServiceError(400, "Cannot link treatment to a work item lab order")

            stmt_treat = select(models.Treatment).where(
                models.Treatment.id == update_data["treatment_id"],
                models.Treatment.tenant_id == self.tenant_id,
                models.Treatment.patient_id == order.patient_id,
                models.Treatment.is_deleted == False,  # noqa: E712
            )
            treatment = (await self.db.execute(stmt_treat)).scalars().first()
            if not treatment:
                raise LabServiceError(404, "Treatment not found")
            if treatment.lab_choice == "in_clinic":
                raise LabServiceError(422, "لا يمكن إضافة طلب معمل لعلاج داخل العيادة")

            if update_data["treatment_id"] != order.treatment_id:
                stmt_conflict = select(models.LabOrder).where(
                    models.LabOrder.tenant_id == self.tenant_id,
                    models.LabOrder.treatment_id == update_data["treatment_id"],
                    models.LabOrder.status != "cancelled",
                    models.LabOrder.id != order.id,
                )
                conflict = (await self.db.execute(stmt_conflict)).scalars().first()
                if conflict:
                    raise LabServiceError(409, "An active lab order already exists for this treatment")

        if "cost" in update_data and update_data["cost"] is not None:
            total_paid = await self.db.scalar(
                select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                    models.LabPayment.tenant_id == self.tenant_id,
                    models.LabPayment.lab_order_id == order.id,
                )
            )
            total_paid_d = quantize_money(as_decimal(total_paid))
            new_cost_d = quantize_money(as_decimal(update_data["cost"]))
            if new_cost_d < total_paid_d:
                raise LabServiceError(
                    400,
                    f"لا يمكن تقليل تكلفة الطلب ({new_cost_d}) إلى أقل من المبلغ المدفوع بالفعل ({total_paid_d})",
                )

        if target_status is not None:
            if (target_status or "").lower() == "cancelled" and (order.status or "").lower() != "cancelled":
                total_paid = await self.db.scalar(
                    select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                        models.LabPayment.tenant_id == self.tenant_id,
                        models.LabPayment.lab_order_id == order.id,
                    )
                )
                total_paid_d = quantize_money(as_decimal(total_paid))
                policy = cancellation_settlement_policy or order.cancellation_settlement_policy
                if total_paid_d > Decimal("0.00"):
                    if not policy or policy not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
                        raise LabCancellationSettlementRequiredError()
                    if policy == "supplier_credit":
                        credit_d = (
                            quantize_money(as_decimal(supplier_credit_amount))
                            if supplier_credit_amount is not None
                            else total_paid_d
                        )
                        if credit_d < Decimal("0.00") or credit_d > total_paid_d:
                            raise LabServiceError(
                                422,
                                "Supplier credit amount must be between 0 and total paid amount.",
                            )
                        order.supplier_credit_amount = credit_d
                    else:
                        order.supplier_credit_amount = Decimal("0.00")
                    order.cancellation_settlement_policy = policy
                elif policy:
                    if policy not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
                        raise LabServiceError(422, f"Invalid settlement policy: {policy}")
                    order.cancellation_settlement_policy = policy
                    order.supplier_credit_amount = Decimal("0.00")

            try:
                await apply_status_change(
                    self.db,
                    order,
                    target_status,
                    user=current_user or actor_user_id,
                    reason=status_reason,
                    is_revision=is_revision,
                    source=source,
                    mode=fsm_mode,
                )
            except LabFsmViolationError as exc:
                raise LabServiceError(422, exc.detail) from exc

        for key, value in update_data.items():
            setattr(order, key, value)

        if resolved_doctor_id is not None:
            order.doctor_id = resolved_doctor_id

        # G12-M13: Sync shade/material updates to active care session observations
        if order.work_item_id and ("shade" in update_data or "material" in update_data):
            from backend.clinical.shade_material_sync import sync_lab_order_to_active_care_session_observations
            await sync_lab_order_to_active_care_session_observations(
                self.db,
                self.tenant_id,
                order,
                actor_user_id=getattr(current_user, "id", actor_user_id),
            )

        await self.db.flush()
        await self._sync_linked_treatment(
            order,
            current_user=current_user,
            commit=False,
            linked_treatment_stmt_fn=linked_treatment_stmt_fn,
        )
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(order)
        return order

    async def cancel_lab_order(
        self,
        order_id: int,
        *,
        settlement_decision: Optional[str] = None,
        supplier_credit_amount: Optional[Decimal] = None,
        reason: Optional[str] = None,
        actor_user_id: int | None = None,
        current_user=None,
        source: str = "service",
        commit: bool = True,
    ) -> models.LabOrder:
        """Cancel a lab order, requiring an explicit settlement decision if paid."""
        await self.ensure_commercial_writes_enabled()
        order = await self.get_lab_order(order_id, for_update=True)
        if not order:
            raise LabServiceError(404, "Lab order not found")

        total_paid = await self.db.scalar(
            select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                models.LabPayment.tenant_id == self.tenant_id,
                models.LabPayment.lab_order_id == order.id,
            )
        )
        total_paid_d = quantize_money(as_decimal(total_paid))
        policy = (settlement_decision or "").strip().lower() or None

        if total_paid_d > Decimal("0.00"):
            if not policy or policy not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
                raise LabCancellationSettlementRequiredError()
            if policy == "supplier_credit":
                credit_d = (
                    quantize_money(as_decimal(supplier_credit_amount))
                    if supplier_credit_amount is not None
                    else total_paid_d
                )
                if credit_d < Decimal("0.00") or credit_d > total_paid_d:
                    raise LabServiceError(
                        422,
                        "Supplier credit amount must be between 0 and total paid amount.",
                    )
                order.supplier_credit_amount = credit_d
            else:
                order.supplier_credit_amount = Decimal("0.00")
            order.cancellation_settlement_policy = policy
        elif policy is not None:
            if policy not in ALLOWED_CANCELLATION_SETTLEMENT_POLICIES:
                raise LabServiceError(422, f"Invalid settlement policy: {policy}")
            order.cancellation_settlement_policy = policy
            order.supplier_credit_amount = Decimal("0.00")

        if (order.status or "").lower() != "cancelled":
            fsm_mode = await resolve_lab_fsm_mode(self.db, self.tenant_id)
            try:
                await apply_status_change(
                    self.db,
                    order,
                    "cancelled",
                    user=current_user or actor_user_id,
                    reason=reason,
                    is_revision=False,
                    source=source,
                    mode=fsm_mode,
                )
            except LabFsmViolationError as exc:
                raise LabServiceError(422, exc.detail) from exc

        await self.db.flush()
        await self._sync_linked_treatment(order, current_user=current_user, commit=False)
        if commit:
            await self.db.commit()
            invalidate_dashboard_cache(self.tenant_id)
            await self.db.refresh(order)
        return order

    async def get_lab_payable_and_credit(
        self,
        laboratory_id: Optional[int] = None,
        *,
        patient_id: Optional[int] = None,
    ) -> Dict[str, Decimal]:
        """Compute gross payable, active/unallocated paid, supplier credit, and net payable."""
        order_filters = [
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status != "cancelled",
        ]
        cancelled_filters = [
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "cancelled",
        ]
        if laboratory_id is not None:
            order_filters.append(models.LabOrder.laboratory_id == laboratory_id)
            cancelled_filters.append(models.LabOrder.laboratory_id == laboratory_id)
        if patient_id is not None:
            order_filters.append(models.LabOrder.patient_id == patient_id)
            cancelled_filters.append(models.LabOrder.patient_id == patient_id)

        gross_payable = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(func.coalesce(func.sum(models.LabOrder.cost), 0)).where(
                            *order_filters
                        )
                    )
                ).scalar()
                or 0
            )
        )
        supplier_credit = quantize_money(
            as_decimal(
                (
                    await self.db.execute(
                        select(
                            func.coalesce(func.sum(models.LabOrder.supplier_credit_amount), 0)
                        ).where(*cancelled_filters)
                    )
                ).scalar()
                or 0
            )
        )

        # Payments allocated to non-cancelled orders.
        active_pay_stmt = (
            select(func.coalesce(func.sum(models.LabPayment.amount), 0))
            .join(models.LabOrder, models.LabPayment.lab_order_id == models.LabOrder.id)
            .where(
                models.LabPayment.tenant_id == self.tenant_id,
                *order_filters,
            )
        )
        active_paid = quantize_money(
            as_decimal((await self.db.execute(active_pay_stmt)).scalar() or 0)
        )

        # Unallocated payments apply only when not filtering by patient.
        unallocated_paid = Decimal("0.00")
        if patient_id is None:
            unalloc_filters = [
                models.LabPayment.tenant_id == self.tenant_id,
                models.LabPayment.lab_order_id.is_(None),
            ]
            if laboratory_id is not None:
                unalloc_filters.append(models.LabPayment.laboratory_id == laboratory_id)
            unallocated_paid = quantize_money(
                as_decimal(
                    (
                        await self.db.execute(
                            select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                                *unalloc_filters
                            )
                        )
                    ).scalar()
                    or 0
                )
            )

        # Cancelled-order payments tracked for visibility (not double-counted).
        cancelled_pay_stmt = (
            select(func.coalesce(func.sum(models.LabPayment.amount), 0))
            .join(models.LabOrder, models.LabPayment.lab_order_id == models.LabOrder.id)
            .where(
                models.LabPayment.tenant_id == self.tenant_id,
                *cancelled_filters,
            )
        )
        cancelled_paid = quantize_money(
            as_decimal((await self.db.execute(cancelled_pay_stmt)).scalar() or 0)
        )

        net_payable = quantize_money(
            gross_payable - active_paid - unallocated_paid - supplier_credit
        )
        return {
            "gross_payable": gross_payable,
            "active_paid": active_paid,
            "unallocated_paid": unallocated_paid,
            "cancelled_paid": cancelled_paid,
            "supplier_credit": supplier_credit,
            "total_paid": quantize_money(active_paid + unallocated_paid + cancelled_paid),
            "net_payable": net_payable,
        }

    async def delete_lab_order(self, order_id: int, *, current_user=None) -> bool:
        """Delete one lab order and only its exact linked treatment."""
        await self.ensure_commercial_writes_enabled()
        order = await self.get_lab_order(order_id)
        if not order:
            raise LabServiceError(404, "Lab order not found")

        has_payments = await self.db.scalar(
            select(func.count(models.LabPayment.id)).where(
                models.LabPayment.tenant_id == self.tenant_id,
                models.LabPayment.lab_order_id == order_id,
            )
        )
        if has_payments and has_payments > 0:
            raise LabServiceError(409, "الطلب عليه دفعات، الغِ الطلب بدل حذفه")

        link_note = f"{TREATMENT_LINK_PREFIX}{order_id}"
        stmt_treatment = select(models.Treatment).where(
            models.Treatment.tenant_id == self.tenant_id,
            models.Treatment.notes == link_note,
        )
        linked_treatment = (await self.db.execute(stmt_treatment)).scalars().first()
        if linked_treatment:
            from backend.services.treatment_service import TreatmentService
            await TreatmentService(self.db, self.tenant_id, current_user).delete_treatment(
                linked_treatment.id, commit=False,
            )

        await self.db.delete(order)
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        return True

    async def get_patient_lab_orders(self, patient_id: int) -> List[models.LabOrder]:
        stmt = (
            select(models.LabOrder)
            .join(models.Patient, models.LabOrder.patient_id == models.Patient.id)
            .where(
                models.LabOrder.patient_id == patient_id,
                models.LabOrder.tenant_id == self.tenant_id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
            .order_by(models.LabOrder.order_date.desc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    # --- Linked Treatment Sync ---

    async def _create_linked_treatment(
        self,
        order: models.LabOrder,
        lab: models.Laboratory,
    ) -> None:
        """Stage the exact tenant-owned treatment linked to a lab order."""
        tooth_num = None
        if order.tooth_number:
            try:
                tooth_num = int(order.tooth_number.split(",")[0].strip())
            except (ValueError, AttributeError):
                pass

        linked_treatment = models.Treatment(
            patient_id=order.patient_id,
            tooth_number=tooth_num,
            diagnosis=f"تركيبة معملية - {lab.name}",
            procedure=_get_lab_procedure_name(order.work_type, order.material),
            doctor_id=order.doctor_id,
            cost=order.price_to_patient,
            discount=0.0,
            date=order.order_date,
            notes=f"{TREATMENT_LINK_PREFIX}{order.id}",
            tenant_id=self.tenant_id,
        )
        self.db.add(linked_treatment)

    async def _sync_linked_treatment(
        self,
        order: models.LabOrder,
        *,
        current_user=None,
        commit: bool = True,
        linked_treatment_stmt_fn=None,
    ) -> None:
        """Update, create, or remove the exact tenant-owned synthetic treatment linked to a lab order."""
        link_note = f"{TREATMENT_LINK_PREFIX}{order.id}"
        if linked_treatment_stmt_fn is not None:
            stmt_treatment = linked_treatment_stmt_fn(self.tenant_id, order.id).where(
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        else:
            stmt_treatment = select(models.Treatment).where(
                models.Treatment.tenant_id == self.tenant_id,
                models.Treatment.notes == link_note,
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        linked_treatment = (await self.db.execute(stmt_treatment)).scalars().first()

        is_cancelled = (order.status or "").lower() == "cancelled"
        is_linked_to_clinical = order.treatment_id is not None or order.work_item_id is not None
        if is_cancelled or is_linked_to_clinical:
            if linked_treatment:
                if current_user is not None:
                    from backend.services.treatment_service import TreatmentService
                    await TreatmentService(self.db, self.tenant_id, current_user).delete_treatment(
                        linked_treatment.id, commit=False,
                    )
                else:
                    await self.db.delete(linked_treatment)
                    await self.db.flush()
            if commit:
                await self.db.commit()
                invalidate_dashboard_cache(self.tenant_id)
            return

        if linked_treatment:
            linked_treatment.cost = order.price_to_patient or 0
            linked_treatment.procedure = _get_lab_procedure_name(
                order.work_type, order.material
            )
            linked_treatment.doctor_id = order.doctor_id
            if order.laboratory_id:
                lab_name = (
                    await self.db.execute(
                        select(models.Laboratory.name).where(
                            models.Laboratory.id == order.laboratory_id,
                            models.Laboratory.tenant_id == self.tenant_id,
                        )
                    )
                ).scalar_one_or_none()
                if lab_name:
                    linked_treatment.diagnosis = f"تركيبة معملية - {lab_name}"
        elif order.price_to_patient and order.price_to_patient > 0:
            tooth_num = None
            if order.tooth_number:
                try:
                    tooth_num = int(order.tooth_number.split(",")[0].strip())
                except (ValueError, AttributeError):
                    pass

            lab_name = "معمل"
            if order.laboratory_id:
                stmt_lab = select(models.Laboratory).where(
                    models.Laboratory.id == order.laboratory_id,
                    models.Laboratory.tenant_id == self.tenant_id,
                )
                lab = (await self.db.execute(stmt_lab)).scalars().first()
                if lab:
                    lab_name = lab.name

            self.db.add(
                models.Treatment(
                    patient_id=order.patient_id,
                    tooth_number=tooth_num,
                    diagnosis=f"تركيبة معملية - {lab_name}",
                    procedure=_get_lab_procedure_name(order.work_type, order.material),
                    doctor_id=order.doctor_id,
                    cost=order.price_to_patient,
                    discount=0.0,
                    date=order.order_date,
                    notes=link_note,
                    tenant_id=self.tenant_id,
                )
            )

        if commit:
            await self.db.commit()
            invalidate_dashboard_cache(self.tenant_id)

    # --- Statistics ---

    async def get_stats_summary(self) -> Dict[str, Any]:
        stmt_total = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id,
            or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
        )
        total_orders = (await self.db.execute(stmt_total)).scalar() or 0

        stmt_pending = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "pending",
        )
        pending_orders = (await self.db.execute(stmt_pending)).scalar() or 0

        stmt_ip = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "in_progress",
        )
        in_progress = (await self.db.execute(stmt_ip)).scalar() or 0

        stmt_comp = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "completed",
        )
        completed = (await self.db.execute(stmt_comp)).scalar() or 0

        stmt_cost = select(func.coalesce(func.sum(models.LabOrder.cost), 0)).where(
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status != "cancelled",
        )
        total_cost = (await self.db.execute(stmt_cost)).scalar() or 0

        patient_revenue = func.coalesce(
            func.nullif(models.LabOrder.price_to_patient, 0),
            models.Treatment.cost,
            0,
        )
        stmt_rev = (
            select(func.coalesce(func.sum(patient_revenue), 0))
            .select_from(models.LabOrder)
            .outerjoin(
                models.Treatment,
                and_(
                    models.LabOrder.treatment_id == models.Treatment.id,
                    models.Treatment.tenant_id == self.tenant_id,
                    models.Treatment.is_deleted == False,  # noqa: E712
                ),
            )
            .where(
                models.LabOrder.tenant_id == self.tenant_id,
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
            )
        )
        total_revenue = (await self.db.execute(stmt_rev)).scalar() or 0

        stmt_labs = select(func.count()).select_from(models.Laboratory).where(
            models.Laboratory.tenant_id == self.tenant_id,
            models.Laboratory.is_active == True,  # noqa: E712
        )
        total_labs = (await self.db.execute(stmt_labs)).scalar() or 0

        unpaid_orders_count = await get_unpaid_orders_count(self.db, self.tenant_id)

        return {
            "total_orders": total_orders,
            "pending_orders": pending_orders,
            "in_progress_orders": in_progress,
            "completed_orders": completed,
            "total_cost": float(total_cost),
            "total_revenue": float(total_revenue),
            "profit": float(total_revenue - total_cost),
            "total_labs": total_labs,
            "unpaid_orders_count": unpaid_orders_count,
        }

    async def get_lab_stats(self, lab_id: int) -> Dict[str, Any]:
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        stmt_total = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.laboratory_id == lab_id,
            models.LabOrder.tenant_id == self.tenant_id,
            or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
        )
        total_orders = (await self.db.execute(stmt_total)).scalar() or 0

        stmt_pending = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.laboratory_id == lab_id,
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "pending",
        )
        pending = (await self.db.execute(stmt_pending)).scalar() or 0

        stmt_in_progress = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.laboratory_id == lab_id,
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "in_progress",
        )
        in_progress = (await self.db.execute(stmt_in_progress)).scalar() or 0

        stmt_completed = select(func.count()).select_from(models.LabOrder).where(
            models.LabOrder.laboratory_id == lab_id,
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status == "completed",
        )
        completed = (await self.db.execute(stmt_completed)).scalar() or 0

        stmt_cost = select(func.coalesce(func.sum(models.LabOrder.cost), 0)).where(
            models.LabOrder.laboratory_id == lab_id,
            models.LabOrder.tenant_id == self.tenant_id,
            models.LabOrder.status != "cancelled",
        )
        total_cost = (await self.db.execute(stmt_cost)).scalar() or 0.0

        patient_revenue = func.coalesce(
            func.nullif(models.LabOrder.price_to_patient, 0),
            models.Treatment.cost,
            0,
        )
        stmt_rev = (
            select(func.coalesce(func.sum(patient_revenue), 0))
            .select_from(models.LabOrder)
            .outerjoin(
                models.Treatment,
                and_(
                    models.LabOrder.treatment_id == models.Treatment.id,
                    models.Treatment.tenant_id == self.tenant_id,
                    models.Treatment.is_deleted == False,  # noqa: E712
                ),
            )
            .where(
                models.LabOrder.laboratory_id == lab_id,
                models.LabOrder.tenant_id == self.tenant_id,
                or_(models.LabOrder.status.is_(None), models.LabOrder.status != "cancelled"),
            )
        )
        total_revenue = (await self.db.execute(stmt_rev)).scalar() or 0.0

        stmt_paid = select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
            models.LabPayment.laboratory_id == lab_id,
            models.LabPayment.tenant_id == self.tenant_id,
        )
        total_paid = (await self.db.execute(stmt_paid)).scalar() or 0.0

        unpaid_orders_count = await get_unpaid_orders_count(self.db, self.tenant_id, lab_id)
        unallocated_total, unallocated_count = await get_unallocated_payments_stats(
            self.db, self.tenant_id, lab_id
        )

        return {
            "lab_id": lab_id,
            "lab_name": lab.name,
            "total_orders": total_orders,
            "pending_orders": pending,
            "in_progress_orders": in_progress,
            "completed_orders": completed,
            "total_cost": float(total_cost),
            "total_revenue": float(total_revenue),
            "total_paid": float(total_paid),
            "balance": float(total_cost - total_paid),
            "unpaid_orders_count": unpaid_orders_count,
            "unallocated_payments_total": float(unallocated_total),
            "unallocated_payments_count": unallocated_count,
        }

    # --- Payments ---

    async def create_lab_payment(
        self,
        lab_id: int,
        data: schemas.LabPaymentCreate,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> models.LabPayment:
        await self.ensure_commercial_writes_enabled()
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        if data.lab_order_id is not None:
            order = await self.get_lab_order(data.lab_order_id, for_update=True)
            if not order:
                raise LabServiceError(404, "طلب المعمل غير موجود")
            if order.laboratory_id != lab_id:
                raise LabServiceError(400, "الطلب لا يتبع هذا المعمل")
            if (order.status or "").lower() == "cancelled":
                raise LabServiceError(400, "لا يمكن تسجيل دفعة لطلب معمل ملغي")

            existing_paid = await self.db.scalar(
                select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                    models.LabPayment.tenant_id == self.tenant_id,
                    models.LabPayment.lab_order_id == order.id,
                )
            )
            existing_paid_d = quantize_money(as_decimal(existing_paid))
            order_cost_d = quantize_money(as_decimal(order.cost))
            remaining_d = max(Decimal("0.00"), order_cost_d - existing_paid_d)

            payment_amount_d = quantize_money(as_decimal(data.amount))
            if payment_amount_d > remaining_d:
                raise LabServiceError(
                    400,
                    f"المبلغ المدفوع ({payment_amount_d}) يتجاوز المبلغ المتبقي للطلب ({remaining_d})",
                )

        payment_data = data.model_dump()
        raw_date = payment_data.get("date")
        if isinstance(raw_date, datetime) and raw_date.tzinfo is not None:
            payment_data["date"] = raw_date.astimezone(timezone.utc).replace(tzinfo=None)
        payment = models.LabPayment(
            **payment_data,
            tenant_id=self.tenant_id,
        )
        payment.laboratory_id = lab_id
        self.db.add(payment)
        if commit:
            await self.db.commit()
            (not defer_post_commit_effects) and invalidate_dashboard_cache(self.tenant_id)
            await self.db.refresh(payment)
        else:
            await self.db.flush()
            await self.db.refresh(payment)
        return payment

    async def get_lab_payments(self, lab_id: int) -> List[models.LabPayment]:
        stmt = (
            select(models.LabPayment)
            .where(
                models.LabPayment.laboratory_id == lab_id,
                models.LabPayment.tenant_id == self.tenant_id,
            )
            .order_by(models.LabPayment.date.desc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def allocate_payment(
        self, lab_id: int, payment_id: int, lab_order_id: int, *, current_user=None
    ) -> models.LabPayment:
        await self.ensure_commercial_writes_enabled()
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        stmt_payment = select(models.LabPayment).where(
            models.LabPayment.id == payment_id,
            models.LabPayment.laboratory_id == lab_id,
            models.LabPayment.tenant_id == self.tenant_id,
        )
        bind = self.db.bind or self.db.get_bind()
        if bind and bind.dialect.name == "postgresql":
            stmt_payment = stmt_payment.with_for_update()

        payment = (await self.db.execute(stmt_payment)).scalars().first()
        if not payment:
            raise LabServiceError(404, "الدفعة غير موجودة")
        if payment.lab_order_id is not None:
            raise LabServiceError(409, "الدفعة مرتبطة بطلب بالفعل")

        order = await self.get_lab_order(lab_order_id, for_update=True)
        if not order:
            raise LabServiceError(404, "طلب المعمل غير موجود")
        if order.laboratory_id != lab_id:
            raise LabServiceError(400, "الطلب لا يتبع هذا المعمل")
        if (order.status or "").lower() == "cancelled":
            raise LabServiceError(400, "لا يمكن ربط دفعة بطلب معمل ملغي")

        existing_paid = await self.db.scalar(
            select(func.coalesce(func.sum(models.LabPayment.amount), 0)).where(
                models.LabPayment.tenant_id == self.tenant_id,
                models.LabPayment.lab_order_id == order.id,
            )
        )
        existing_paid_d = quantize_money(as_decimal(existing_paid))
        order_cost_d = quantize_money(as_decimal(order.cost))
        remaining_d = max(Decimal("0.00"), order_cost_d - existing_paid_d)

        payment_amount_d = quantize_money(as_decimal(payment.amount))
        if payment_amount_d > remaining_d:
            raise LabServiceError(
                400,
                f"مبلغ الدفعة ({payment_amount_d}) يتجاوز المبلغ المتبقي للطلب ({remaining_d})",
            )

        payment.lab_order_id = lab_order_id
        if current_user is not None:
            log_admin_action(
                db=self.db,
                admin_user=current_user,
                action="allocate",
                entity_type="lab_payment",
                entity_id=payment.id,
                details=f"Allocated lab payment #{payment.id} to lab order #{order.id}",
                old_value={"lab_order_id": None},
                new_value={"lab_order_id": order.id},
                tenant_id=self.tenant_id,
            )
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(payment)
        return payment

    async def deallocate_payment(
        self, lab_id: int, payment_id: int, *, current_user=None
    ) -> models.LabPayment:
        await self.ensure_commercial_writes_enabled()
        lab = await self.get_laboratory(lab_id)
        if not lab:
            raise LabServiceError(404, "Laboratory not found")

        stmt_payment = select(models.LabPayment).where(
            models.LabPayment.id == payment_id,
            models.LabPayment.laboratory_id == lab_id,
            models.LabPayment.tenant_id == self.tenant_id,
        )
        bind = self.db.bind or self.db.get_bind()
        if bind and bind.dialect.name == "postgresql":
            stmt_payment = stmt_payment.with_for_update()

        payment = (await self.db.execute(stmt_payment)).scalars().first()
        if not payment:
            raise LabServiceError(404, "الدفعة غير موجودة")
        if payment.lab_order_id is None:
            raise LabServiceError(404, "الدفعة غير مرتبطة بأي طلب")

        old_order_id = payment.lab_order_id
        payment.lab_order_id = None
        if current_user is not None:
            log_admin_action(
                db=self.db,
                admin_user=current_user,
                action="deallocate",
                entity_type="lab_payment",
                entity_id=payment.id,
                details=f"Removed allocation to lab order #{old_order_id} from lab payment #{payment.id}",
                old_value={"lab_order_id": old_order_id},
                new_value={"lab_order_id": None},
                tenant_id=self.tenant_id,
            )
        await self.db.commit()
        invalidate_dashboard_cache(self.tenant_id)
        await self.db.refresh(payment)
        return payment

    async def complete_financial_intent(
        self,
        intent,
        result_ref: dict,
        *,
        commit: bool = True,
        defer_post_commit_effects: bool = False,
    ) -> None:
        from backend.services.financial_intent_service import FinancialIntentService

        await FinancialIntentService.complete_intent(self.db, intent, result_ref)
        if commit:
            await self.db.commit()
            (not defer_post_commit_effects) and invalidate_dashboard_cache(self.tenant_id)


async def get_lab_service(db: AsyncSession, tenant_id: int) -> LabService:
    return LabService(db, tenant_id)
