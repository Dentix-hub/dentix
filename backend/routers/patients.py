"""Patients Router — HTTP boundary for patient workflows."""

import logging
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import crud, models, schemas
from ..services.clinical_workspace_service import ClinicalWorkspaceService
from ..services.invoice_service import InvoiceService
from ..services.patient_service import patient_service
from ..services.patient_search_service import PatientSearchService
from ..services.visibility_service import get_visibility_service
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.tenant_context import require_tenant_id
from backend.core.response import CursorPaginatedResponse, StandardResponse, cursor_paginated_response, success_response
from backend.database import get_async_db
from backend.utils.audit_logger import log_admin_action
from backend.services.cache_service import invalidate_dashboard_cache

logger = logging.getLogger("smart_clinic")
router = APIRouter(prefix="/patients", tags=["Patients"])


async def _ensure_patient_visible(db: AsyncSession, current_user: schemas.User, patient_id: int) -> None:
    existing_patient_id = await db.scalar(
        select(models.Patient.id).where(
            models.Patient.id == patient_id,
            models.Patient.tenant_id == current_user.tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
        )
    )
    if existing_patient_id is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    visibility = get_visibility_service(db, current_user, current_user.tenant_id)
    if not await visibility.can_view_patient(patient_id):
        raise HTTPException(status_code=403, detail="Access denied for this patient")


def _parse_recent_ids(raw_ids: str) -> list[int]:
    if not raw_ids.strip():
        return []
    parsed: list[int] = []
    for raw in raw_ids.split(","):
        token = raw.strip()
        if not token:
            continue
        if not token.isdigit():
            raise HTTPException(status_code=400, detail="Invalid patient IDs")
        patient_id = int(token)
        if patient_id > 0 and patient_id not in parsed:
            parsed.append(patient_id)
        if len(parsed) == 10:
            break
    return parsed


@router.get("/finance-lookup", response_model=StandardResponse[List[dict]], summary="Masked finance patient lookup")
async def finance_patient_lookup(
    q: str = Query("", max_length=120),
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_READ)),
):
    tenant_id = require_tenant_id(current_user)
    service = PatientSearchService(db, tenant_id, current_user)
    items = await service.finance_lookup(q=q, limit=limit)
    return success_response(data=items, message="Finance patient lookup retrieved")


@router.post("", response_model=StandardResponse[schemas.Patient], summary="Create a new patient")
@limiter.limit("10/minute")
async def create_patient(
    request: Request,
    patient: schemas.PatientCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_CREATE)),
):
    try:
        patient_data = patient.model_copy()
        if current_user.role == "doctor" and not patient_data.assigned_doctor_id:
            patient_data.assigned_doctor_id = current_user.id
        created_patient = await patient_service.create_patient(
            db=db, patient_data=patient_data, tenant_id=current_user.tenant_id,
            creator_role=current_user.role,
        )
        return success_response(data=created_patient, message="Patient created successfully")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    "/directory/recent",
    response_model=StandardResponse[List[schemas.PatientDirectoryItem]],
    summary="Recently viewed patient summaries",
)
async def recent_patient_directory(
    ids: str = Query("", max_length=128),
    q: str = "",
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    service = PatientSearchService(db, current_user.tenant_id, current_user)
    results = await service.get_recent(_parse_recent_ids(ids), q=q)
    return success_response(data=results, message="Recent patients retrieved successfully")


@router.get(
    "/directory",
    response_model=CursorPaginatedResponse[schemas.PatientDirectoryItem],
    summary="Patient directory",
)
async def patient_directory(
    q: str = "",
    cursor: Optional[str] = None,
    limit: int = Query(30, ge=1, le=100),
    scope: Literal["all", "today", "mine", "archived"] = "all",
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    service = PatientSearchService(db, current_user.tenant_id, current_user)
    return await service.get_directory(q=q, cursor=cursor, limit=limit, scope=scope)


@router.get("/search", response_model=StandardResponse[List[schemas.Patient]], summary="Search patients")
async def search_patients(
    q: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_SEARCH)),
):
    service = PatientSearchService(db, current_user.tenant_id, current_user)
    results = await service.legacy_search(q=q, limit=50)
    return success_response(data=results, message="Patients retrieved successfully")


@router.get("", response_model=StandardResponse[List[schemas.PatientSummary]], summary="List patients")
async def read_patients(
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    cursor: str = None,
    scope: Literal["active", "archived"] = "active",
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    if scope == "archived":
        service = PatientSearchService(db, current_user.tenant_id, current_user)
        query = await service.archived_query()
    else:
        visibility = get_visibility_service(db, current_user, current_user.tenant_id)
        query = await visibility.get_visible_patient_query()
    if cursor is None and skip > 0:
        result = await db.execute(query.order_by(models.Patient.id.desc()).offset(skip).limit(limit))
        return success_response(data=result.scalars().all(), message="Patients retrieved successfully")

    from backend.core.pagination import (
        CursorParams,
        MalformedCursorError,
        apply_cursor_pagination,
        build_cursor_response,
    )

    try:
        cursor_params = CursorParams(cursor=cursor, limit=limit)
        paginated_query = apply_cursor_pagination(
            query,
            models.Patient,
            cursor_params,
            sort_column_name="id",
            sort_columns=("id",),
            descending=True,
        )
        result = await db.execute(paginated_query)
        items, next_cursor, has_more = build_cursor_response(
            result.scalars().all(),
            cursor_params.limit,
            sort_column_name="id",
            sort_columns=("id",),
        )
        return cursor_paginated_response(
            data=items,
            limit=cursor_params.limit,
            next_cursor=next_cursor,
            has_more=has_more,
            message="Patients retrieved successfully",
        )
    except MalformedCursorError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc


@router.get("/{patient_id}", response_model=StandardResponse[schemas.Patient], summary="Get patient details")
async def read_patient(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    db_patient = await patient_service.get_patient(db, patient_id)
    if not db_patient or db_patient.tenant_id != current_user.tenant_id:
        raise HTTPException(status_code=404, detail="Patient not found")
    return success_response(data=db_patient, message="Patient retrieved successfully")


@router.put("/{patient_id}", response_model=StandardResponse[schemas.Patient], summary="Update patient")
async def update_patient(
    patient_id: int,
    patient: schemas.PatientUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_UPDATE)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    try:
        from backend.services.patient_service import (
            PatientVersionConflictError,
            PatientVersionInvalidError,
            PatientVersionRequiredError,
        )

        updated_patient = await patient_service.update_patient(
            db=db,
            patient_id=patient_id,
            updates=patient,
            tenant_id=current_user.tenant_id,
            updater_role=current_user.role,
            actor_user=current_user,
        )
        return success_response(data=updated_patient, message="Patient updated successfully")
    except PatientVersionRequiredError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=428,
            detail={
                "code": exc.code,
                "message": str(exc),
            },
        ) from exc
    except PatientVersionInvalidError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=422,
            detail={
                "code": exc.code,
                "message": str(exc),
            },
        ) from exc
    except PatientVersionConflictError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": exc.code,
                "message": str(exc),
                "current_version": exc.current_version,
            },
        ) from exc
    except PermissionError as exc:
        await db.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except HTTPException:
        await db.rollback()
        raise
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{patient_id}", response_model=StandardResponse[schemas.Patient], summary="Soft-delete patient")
async def delete_patient(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_DELETE)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    patient = await crud.get_patient(db, patient_id, current_user.tenant_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    patient_name = patient.name
    result = await crud.delete_patient(db, patient_id, tenant_id=current_user.tenant_id)
    log_admin_action(
        db=db, admin_user=current_user, action="archive", entity_type="patient",
        entity_id=patient_id, details=f"Archived patient {patient_name}",
    )
    await db.commit()
    invalidate_dashboard_cache(current_user.tenant_id)
    return success_response(data=result, message="Patient archived successfully")


@router.post("/{patient_id}/restore", response_model=StandardResponse[schemas.Patient], summary="Restore archived patient")
async def restore_patient(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_DELETE)),
):
    tenant_id = require_tenant_id(current_user)
    result = await db.execute(
        select(models.Patient).where(
            models.Patient.id == patient_id,
            models.Patient.tenant_id == tenant_id,
        )
    )
    patient = result.scalars().first()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    if not patient.is_deleted:
        return success_response(data=patient, message="Patient is already active")
    patient.is_deleted = False
    patient.deleted_at = None
    log_admin_action(
        db=db, admin_user=current_user, action="restore", entity_type="patient",
        entity_id=patient_id, details=f"Restored patient {patient.name}",
    )
    await db.commit()
    invalidate_dashboard_cache(tenant_id)
    await db.refresh(patient)
    return success_response(data=patient, message="Patient restored successfully")


@router.delete("/{patient_id}/permanent", response_model=StandardResponse[schemas.Patient], summary="Hard-delete patient")
async def delete_patient_permanently(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_HARD_DELETE)),
):
    result = await db.execute(
        select(models.Patient).where(
            models.Patient.id == patient_id,
            models.Patient.tenant_id == current_user.tenant_id,
        )
    )
    patient = result.scalars().first()
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    patient_name = patient.name
    patient_data = schemas.Patient.model_validate(patient)
    from backend.core.financial_containment import LinkedPatientDeletionBlockedError

    try:
        await crud.delete_patient_permanently(db, patient_id, tenant_id=current_user.tenant_id)
    except LinkedPatientDeletionBlockedError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    log_admin_action(
        db=db, admin_user=current_user, action="hard_delete", entity_type="patient",
        entity_id=patient_id, details=f"PERMANENTLY deleted patient {patient_name} and all data",
    )
    await db.commit()
    invalidate_dashboard_cache(current_user.tenant_id)
    return success_response(data=patient_data, message="Patient hard-deleted successfully")


@router.get(
    "/{patient_id}/clinical-workspace",
    response_model=StandardResponse[schemas.ClinicalWorkspaceSnapshot],
    summary="Get patient clinical workspace snapshot",
)
async def get_patient_clinical_workspace(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    service = ClinicalWorkspaceService(db, current_user.tenant_id, current_user)
    snapshot = await service.get_workspace_snapshot(patient_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return success_response(data=snapshot, message="Clinical workspace snapshot retrieved successfully")


@router.get("/{patient_id}/tooth_status", response_model=StandardResponse[List[schemas.ToothStatus]])
async def get_patient_tooth_status(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    data = await crud.get_tooth_status(db, patient_id, current_user.tenant_id)
    return success_response(data=data, message="Tooth status retrieved")


@router.get("/{patient_id}/treatments", response_model=StandardResponse[List[schemas.Treatment]])
async def get_patient_treatments(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    data = await crud.get_treatments(db, patient_id, current_user.tenant_id)
    return success_response(data=data, message="Treatments retrieved")


@router.get("/{patient_id}/payments", response_model=StandardResponse[List[schemas.Payment]])
async def get_patient_payments(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    data = await crud.get_payments(db, patient_id, current_user.tenant_id)
    return success_response(data=data, message="Payments retrieved")


@router.get(
    "/{patient_id}/invoice",
    response_model=StandardResponse[schemas.PatientInvoice],
    summary="Authoritative printable invoice (server-computed)",
)
async def get_patient_invoice(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    """Printable patient invoice — receivable-scoped per Finance V2 RBAC."""
    await _ensure_patient_visible(db, current_user, patient_id)
    service = InvoiceService(db, current_user.tenant_id)
    invoice = await service.get_patient_invoice(patient_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return success_response(data=invoice, message="Invoice retrieved successfully")


@router.get("/{patient_id}/attachments", response_model=StandardResponse[List[schemas.Attachment]])
async def get_patient_attachments(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PATIENT_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    data = await crud.get_patient_attachments(db, patient_id, current_user.tenant_id)
    return success_response(data=data, message="Attachments retrieved")


@router.get("/{patient_id}/prescriptions", response_model=StandardResponse[List[schemas.Prescription]])
async def get_patient_prescriptions(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.CLINICAL_READ)),
):
    await _ensure_patient_visible(db, current_user, patient_id)
    data = await crud.get_prescriptions(db, patient_id, current_user.tenant_id)
    return success_response(data=data, message="Prescriptions retrieved")
