"""
Treatments Router
Handles dental treatments and tooth status.

Thin router layer - all business logic delegated to TreatmentService.
"""

import logging
from decimal import Decimal
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete

from .. import schemas
from backend import crud
from backend.core.money import as_decimal, quantize_money
from backend.database import get_async_db
from backend.models import inventory as inv_models
from backend.core.permissions import Permission, require_permission, resolve_user_permissions
from backend.services.treatment_service import get_treatment_service
from backend.services.inventory_service import inventory_service
from backend.services.patient_access_service import (
    ensure_patient_visible,
    ensure_treatment_visible,
)
from backend.core.response import StandardResponse, success_response
from backend.services.cache_service import invalidate_dashboard_cache

logger = logging.getLogger("smart_clinic")

router = APIRouter(prefix="/treatments", tags=["Treatments"])


@router.post(
    "",
    response_model=StandardResponse[schemas.Treatment],
    summary="Create treatment",
    description="Create a new dental treatment record. Auto-calculates price from price list and deducts stock for consumed materials. Requires TREATMENT_PLAN_WRITE permission. Field 'cost' represents total before discount; 'tooth_number' is mandatory for dental procedures.",
)
async def create_treatment(
    request: Request,
    treatment: schemas.TreatmentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_patient_visible(db, current_user, treatment.patient_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.create_treatment(treatment)
    return success_response(data=result, message="Treatment created successfully")


@router.put("/{treatment_id}", response_model=StandardResponse[schemas.Treatment], summary="Update treatment")
async def update_treatment(
    treatment_id: int,
    treatment: schemas.TreatmentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_treatment_visible(db, current_user, treatment_id)
    await ensure_patient_visible(db, current_user, treatment.patient_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.update_treatment(treatment_id, treatment)
    return success_response(data=result, message="Treatment updated successfully")


@router.get("/{treatment_id}/contribution", response_model=StandardResponse[dict], summary="Compute treatment contribution")
async def get_treatment_contribution(
    treatment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await ensure_treatment_visible(db, current_user, treatment_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    data = await treatment_svc.compute_treatment_contribution(treatment_id)
    return success_response(
        data={k: (float(v) if isinstance(v, Decimal) else v) for k, v in data.items()},
        message="Treatment contribution computed",
    )


@router.delete("/{treatment_id}", response_model=StandardResponse[schemas.Treatment], summary="Delete treatment")
async def delete_treatment(
    treatment_id: int,
    linked_lab_decision: Optional[str] = Query(default=None),
    lab_settlement_decision: Optional[str] = Query(default=None),
    supplier_credit_amount: Optional[Decimal] = Query(default=None),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    from backend.services.lab_service import LabServiceError
    from backend.services.treatment_service import LinkedLabDecisionRequiredError

    await ensure_treatment_visible(db, current_user, treatment_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    try:
        result = await treatment_svc.delete_treatment(
            treatment_id,
            linked_lab_decision=linked_lab_decision,
            lab_settlement_decision=lab_settlement_decision,
            supplier_credit_amount=supplier_credit_amount,
        )
    except LinkedLabDecisionRequiredError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except LabServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return success_response(data=result, message="Treatment deleted successfully")


@router.post("/tooth_status", response_model=StandardResponse[schemas.ToothStatus], summary="Update tooth status")
async def update_tooth_status(
    status: schemas.ToothStatusCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    await ensure_patient_visible(db, current_user, status.patient_id)
    from datetime import datetime, timezone
    from backend import models
    from backend.clinical.legacy_mapping import map_legacy_tooth_status_condition
    from backend.models.clinical_core import FDI_TOOTH_KEYS
    from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
    from backend.services.feature_service import FeatureFlagService

    result = await crud.update_tooth_status(db, status, current_user.tenant_id, commit=False)

    # Keep native/legacy projection aligned for canonical tooth lifecycle updates (e.g. Missing -> MISSING)
    # without reinterpreting Missing as Extracted or creating treatment/finance records.
    tooth_key = str(status.tooth_number)
    classification, _ = map_legacy_tooth_status_condition(status.condition)
    if (
        classification is not None
        and classification.kind == "lifecycle"
        and tooth_key in FDI_TOOTH_KEYS
        and await FeatureFlagService.is_feature_enabled(
            db, FEATURE_FLAG_CLINICAL_NATIVE_WRITES, current_user.tenant_id
        )
    ):
        now = datetime.now(timezone.utc)
        lifecycle_event = models.ClinicalEvent(
            tenant_id=current_user.tenant_id,
            patient_id=status.patient_id,
            event_type="tooth_lifecycle_changed",
            occurred_at=now,
            actor_user_id=getattr(current_user, "id", None),
            payload={
                "kind": "lifecycle",
                "canonical_code": classification.canonical_code,
                "lifecycle": classification.canonical_code,
                "condition": status.condition,
                "source": "tooth_status_api",
            },
            notes=status.notes,
        )
        db.add(lifecycle_event)
        await db.flush()
        db.add(
            models.ClinicalEventTarget(
                tenant_id=current_user.tenant_id,
                event_id=lifecycle_event.id,
                target_kind="tooth",
                tooth_key=tooth_key,
            )
        )

    await db.commit()
    invalidate_dashboard_cache(current_user.tenant_id)
    await db.refresh(result)
    return success_response(data=result, message="Tooth status updated")


@router.post(
    "/multi-tooth",
    response_model=StandardResponse[schemas.MultiToothTreatmentResponse],
    summary="Record multi-tooth treatment with optional single combined lab order",
    description="Record one procedure across multiple teeth atomically with optional single combined prosthetic lab order.",
)
async def create_multi_tooth_treatment(
    multi_data: schemas.MultiToothTreatmentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_patient_visible(db, current_user, multi_data.patient_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.create_multi_tooth_treatment(multi_data)
    return success_response(data=result, message="Multi-tooth treatments recorded successfully")


@router.get("/{treatment_id}/materials", response_model=StandardResponse[List[schemas.inventory.TreatmentMaterialUsageOut]], summary="Get treatment materials")
async def get_treatment_materials(
    treatment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_treatment_visible(db, current_user, treatment_id)
    stmt = select(inv_models.TreatmentMaterialUsage).where(
        inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
        inv_models.TreatmentMaterialUsage.tenant_id == current_user.tenant_id,
    )
    result = await db.execute(stmt)
    rows = result.scalars().all()
    can_view_costs = Permission.REPORT_READ in resolve_user_permissions(current_user)
    if not can_view_costs:
        rows = [
            schemas.inventory.TreatmentMaterialUsageOut.model_validate(r).model_copy(
                update={"cost_calculated": None}
            )
            for r in rows
        ]
    return success_response(data=rows)


@router.post("/{treatment_id}/materials", response_model=StandardResponse[List[schemas.inventory.TreatmentMaterialUsageOut]], summary="Save treatment materials")
async def save_treatment_materials(
    treatment_id: int,
    materials: List[schemas.inventory.TreatmentMaterialUsageCreate],
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    tenant_id = current_user.tenant_id
    treatment = await ensure_treatment_visible(db, current_user, treatment_id)
    results = []

    reference_id = f"TREATMENT:{treatment_id}"
    for ref in (f"TREATMENT:{treatment_id}", f"TREATMENT_MATERIALS:{treatment_id}"):
        await inventory_service.reverse_stock_by_reference(
            reference_id=ref, user_id=current_user.id, db=db
        )
    await db.execute(delete(inv_models.TreatmentMaterialUsage).where(
        inv_models.TreatmentMaterialUsage.treatment_id == treatment_id,
        inv_models.TreatmentMaterialUsage.tenant_id == tenant_id,
    ))

    for item in materials:
        material = (await db.execute(select(inv_models.Material).where(
            inv_models.Material.id == item.material_id,
            inv_models.Material.tenant_id == tenant_id,
            inv_models.Material.is_deleted == False,  # noqa: E712
        ))).scalars().first()
        if not material:
            continue
        quantity_used = None
        cost_calculated = None
        if str(material.type or "").strip().upper() not in ("DIVISIBLE", "REUSABLE") and item.quantity_used:
            quantity_used = item.quantity_used
            try:
                created_moves = await inventory_service.consume_stock(
                    material_id=item.material_id,
                    quantity=item.quantity_used,
                    tenant_id=tenant_id,
                    user_id=current_user.id,
                    patient_id=treatment.patient_id,
                    reference_id=reference_id,
                    db=db,
                    commit=False,
                )
            except ValueError as exc:
                logger.error("Stock consumption failed for treatment material")
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if created_moves:
                si_ids = {m.stock_item_id for m in created_moves}
                cost_rows = await db.execute(
                    select(inv_models.StockItem.id, inv_models.Batch.cost_per_unit)
                    .join(inv_models.Batch, inv_models.Batch.id == inv_models.StockItem.batch_id)
                    .where(
                        inv_models.StockItem.id.in_(si_ids),
                        inv_models.StockItem.tenant_id == tenant_id,
                        inv_models.Batch.tenant_id == tenant_id,
                    )
                )
                unit_cost_map = {sid: cost for sid, cost in cost_rows.all()}
                total_cost = Decimal("0")
                all_known = True
                for move in created_moves:
                    raw_cost = unit_cost_map.get(move.stock_item_id)
                    if raw_cost is None or as_decimal(raw_cost) <= 0:
                        all_known = False
                        break
                    total_cost += as_decimal(abs(move.change_amount)) * as_decimal(raw_cost)
                cost_calculated = quantize_money(total_cost) if all_known else None
        usage = inv_models.TreatmentMaterialUsage(
            treatment_id=treatment_id,
            material_id=item.material_id,
            session_id=item.session_id,
            weight_score=item.weight_score,
            quantity_used=quantity_used,
            cost_calculated=cost_calculated,
            is_manual_override=item.is_manual_override,
            tenant_id=tenant_id,
        )
        db.add(usage)
        results.append(usage)

    await db.commit()
    invalidate_dashboard_cache(current_user.tenant_id)
    for usage in results:
        await db.refresh(usage)
    can_view_costs = Permission.REPORT_READ in resolve_user_permissions(current_user)
    payload = results
    if not can_view_costs:
        payload = [
            schemas.inventory.TreatmentMaterialUsageOut.model_validate(u).model_copy(
                update={"cost_calculated": None}
            )
            for u in results
        ]
    return success_response(data=payload, message="Materials saved successfully")
