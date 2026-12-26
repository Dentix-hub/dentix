"""Patient Account Adjustments router: general discounts, refunds, and credit transfers."""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas
from backend.core.idempotency import idempotent
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.response import StandardResponse, success_response
from backend.core.tenant_context import require_tenant_id
from backend.database import get_async_db
from backend.services.patient_account_adjustment_service import (
    PatientAccountAdjustmentService,
)
from backend.services.visibility_service import get_visibility_service

router = APIRouter(
    prefix="/patient-adjustments",
    tags=["Patient Account Adjustments"],
)


@router.get(
    "/patient/{patient_id}",
    response_model=StandardResponse[schemas.PatientAccountAdjustmentsResponse],
    summary="Get patient account summary and adjustment ledger",
)
async def get_patient_account_adjustments(
    patient_id: int,
    include_voided: bool = Query(default=False),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    tenant_id = require_tenant_id(current_user)
    visibility = get_visibility_service(db, current_user, tenant_id)
    if not await visibility.can_view_patient(patient_id):
        raise HTTPException(status_code=404, detail="Patient not found")

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        ledger = await service.get_patient_ledger(
            patient_id,
            include_voided=include_voided,
        )
        return success_response(data=ledger)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/discount",
    response_model=StandardResponse[schemas.PatientAccountAdjustmentOut],
    summary="Record a general discount on a patient account (Admin/Manager only)",
)
@limiter.limit("15/minute")
@idempotent(expire=120)
async def create_patient_general_discount(
    request: Request,
    payload: schemas.PatientDiscountCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_general_discount(payload, current_user)
        return success_response(
            data=item,
            message="Patient general discount recorded successfully",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/refund",
    response_model=StandardResponse[schemas.PatientAccountAdjustmentOut],
    summary="Record a cash refund to a patient (Admin/Manager only)",
)
@limiter.limit("15/minute")
@idempotent(expire=120)
async def create_patient_refund(
    request: Request,
    payload: schemas.PatientRefundCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_refund(payload, current_user)
        return success_response(
            data=item,
            message="Patient refund recorded successfully",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/transfer",
    response_model=StandardResponse[List[schemas.PatientAccountAdjustmentOut]],
    summary="Atomically transfer paid credit between two patients (Admin/Manager only)",
)
@limiter.limit("15/minute")
@idempotent(expire=120)
async def create_patient_credit_transfer(
    request: Request,
    payload: schemas.PatientCreditTransferCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        from backend.services.patient_identity_service import PatientIdentityMismatchError

        items = await service.create_credit_transfer(payload, current_user)
        return success_response(
            data=items,
            message="Patient credit transfer completed successfully",
        )
    except PatientIdentityMismatchError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete(
    "/{adjustment_id}",
    response_model=StandardResponse[List[schemas.PatientAccountAdjustmentOut]],
    summary="Void a patient account adjustment or paired transfer (Admin/Manager only)",
)
@limiter.limit("15/minute")
async def void_patient_account_adjustment(
    request: Request,
    adjustment_id: int,
    reason: Optional[str] = Query(default=None, max_length=500),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        items = await service.void_adjustment(
            adjustment_id,
            current_user,
            reason=reason,
        )
        return success_response(
            data=items,
            message="Patient account adjustment voided successfully",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
