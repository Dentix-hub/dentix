"""
Treatments Router
Handles dental treatments and tooth status.

Thin router layer - all business logic delegated to TreatmentService.
"""

import logging
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete

from .. import schemas
from backend import crud
from backend.database import get_async_db
from backend.models import inventory as inv_models
from backend.core.permissions import Permission, require_permission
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


@router.delete("/{treatment_id}", response_model=StandardResponse[schemas.Treatment], summary="Delete treatment")
async def delete_treatment(
    treatment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_treatment_visible(db, current_user, treatment_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.delete_treatment(treatment_id)
    return success_response(data=result, message="Treatment deleted successfully")


@router.post("/{treatment_id}/sessions", response_model=StandardResponse[schemas.TreatmentSession], summary="Add treatment session")
async def add_treatment_session(
    treatment_id: int,
    session: schemas.TreatmentSessionCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    if session.treatment_id != treatment_id:
        raise HTTPException(status_code=400, detail="Treatment ID mismatch")
    await ensure_treatment_visible(db, current_user, treatment_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.add_session(session)
    return success_response(data=result, message="Session added successfully")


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


@router.post(
    "/multi-procedure",
    response_model=StandardResponse[schemas.ToothClinicalRecordResponse],
    summary="Record multi-procedure treatment on a tooth",
    description="Record multiple procedures on a single tooth in an atomic transaction with surface specifications.",
)
async def create_multi_procedure_treatment(
    multi_data: schemas.ToothMultiProcedureCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.TREATMENT_PLAN_WRITE)),
):
    await ensure_patient_visible(db, current_user, multi_data.patient_id)
    treatment_svc = get_treatment_service(db, current_user.tenant_id, current_user)
    result = await treatment_svc.create_multi_procedure_treatment(multi_data)
    return success_response(data=result, message="Multi-procedure treatments recorded successfully")


@router.post(
    "/finding",
    summary="Record clinical finding on a tooth",
    description="Record a clinical finding (e.g. CARIES, FRACTURE) on a tooth with surface targets.",
)
async def record_tooth_finding(
    payload: schemas.ToothFindingCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    await ensure_patient_visible(db, current_user, payload.patient_id)
    from backend.services.clinical_service import ClinicalService
    clinical_svc = ClinicalService(db, current_user.tenant_id, current_user.id)
    patient = await crud.patient.get_patient(db, payload.patient_id, current_user.tenant_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    work_items = []
    for item in payload.findings:
        wi = await clinical_svc.record_tooth_finding(
            patient=patient,
            tooth_str=str(payload.tooth_number),
            finding_code=item.finding_code,
            surface=item.surface,
            surfaces=item.surfaces,
            notes=item.notes or payload.notes,
            severity=item.severity,
        )
        work_items.append(wi.id)
    return success_response(data={"work_item_ids": work_items}, message="Tooth findings recorded successfully")


@router.post(
    "/symptom",
    summary="Record clinical symptom on a tooth",
    description="Record a clinical symptom (e.g. pain, sensitivity) on a tooth.",
)
async def record_tooth_symptom(
    payload: schemas.ToothSymptomCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_WRITE)),
):
    await ensure_patient_visible(db, current_user, payload.patient_id)
    from backend.services.clinical_service import ClinicalService
    clinical_svc = ClinicalService(db, current_user.tenant_id, current_user.id)
    patient = await crud.patient.get_patient(db, payload.patient_id, current_user.tenant_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")

    wi = await clinical_svc.record_tooth_symptom(
        patient=patient,
        tooth_str=str(payload.tooth_number),
        symptom=payload.symptom,
        severity=payload.severity,
        notes=payload.notes,
    )
    return success_response(data={"work_item_id": wi.id}, message="Tooth symptom recorded successfully")


@router.get(
    "/tooth/{patient_id}/{tooth_str}",
    summary="Get clinical records for a tooth",
    description="Retrieve all treatments, work items, and tooth status for a specific tooth.",
)
async def get_tooth_clinical_records(
    patient_id: int,
    tooth_str: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await ensure_patient_visible(db, current_user, patient_id)
    from backend.services.clinical_service import ClinicalService
    clinical_svc = ClinicalService(db, current_user.tenant_id, current_user.id)
    records = await clinical_svc.get_tooth_clinical_records(patient_id, tooth_str)
    return success_response(data=records, message="Tooth clinical records retrieved successfully")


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
    return success_response(data=result.scalars().all())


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

    reference_id = f"TREATMENT_MATERIALS:{treatment_id}"
    await inventory_service.reverse_stock_by_reference(reference_id=reference_id, user_id=current_user.id, db=db)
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
        if material.type == "NON_DIVISIBLE" and item.quantity_used:
            try:
                await inventory_service.consume_stock(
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
        usage = inv_models.TreatmentMaterialUsage(
            treatment_id=treatment_id,
            material_id=item.material_id,
            session_id=item.session_id,
            weight_score=item.weight_score,
            quantity_used=item.quantity_used,
            is_manual_override=item.is_manual_override,
            tenant_id=tenant_id,
        )
        db.add(usage)
        results.append(usage)

    await db.commit()
    invalidate_dashboard_cache(current_user.tenant_id)
    for usage in results:
        await db.refresh(usage)
    return success_response(data=results, message="Materials saved successfully")
