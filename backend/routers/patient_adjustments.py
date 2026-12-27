"""Patient Account Adjustments router: general discounts, refunds, and credit transfers."""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas
from backend.core.client_contract import (
    enforce_v2_financial_write_contract,
    parse_restore_epoch_header,
)
from backend.core.limiter import limiter
from backend.core.permissions import Permission, require_permission
from backend.core.response import StandardResponse, success_response
from backend.core.tenant_context import require_tenant_id
from backend.database import get_async_db
from backend.services.financial_intent_service import FinancialIntentError, FinancialIntentService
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
async def create_patient_general_discount(
    request: Request,
    payload: schemas.PatientDiscountCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="adjustment.discount",
        expected_identity_values=(payload.expected_clinic_file_number,),
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="adjustment.discount",
                target_id=str(payload.patient_id),
                idempotency_key=idempotency_key,
                payload=payload.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        if resolution.replayed:
            service = PatientAccountAdjustmentService(db, tenant_id)
            rows = await service.list_patient_adjustments(payload.patient_id, include_voided=True)
            adj_id = (resolution.result_ref or {}).get("adjustment_id")
            match = next((r for r in rows if r["id"] == adj_id), rows[0] if rows else None)
            return success_response(data=match, message="Patient general discount recorded successfully")
        intent = resolution.intent

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_general_discount(payload, current_user)
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"adjustment_id": item["id"], "patient_id": item["patient_id"], "amount": str(item["amount"])},
            )
            await db.commit()
        return success_response(
            data=item,
            message="Patient general discount recorded successfully",
        )
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/refund",
    response_model=StandardResponse[schemas.PatientAccountAdjustmentOut],
    summary="Record a cash refund to a patient (Admin/Manager only)",
)
@limiter.limit("15/minute")
async def create_patient_refund(
    request: Request,
    payload: schemas.PatientRefundCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="adjustment.refund",
        expected_identity_values=(payload.expected_clinic_file_number,),
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="adjustment.refund",
                target_id=str(payload.patient_id),
                idempotency_key=idempotency_key,
                payload=payload.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        if resolution.replayed:
            service = PatientAccountAdjustmentService(db, tenant_id)
            rows = await service.list_patient_adjustments(payload.patient_id, include_voided=True)
            adj_id = (resolution.result_ref or {}).get("adjustment_id")
            match = next((r for r in rows if r["id"] == adj_id), rows[0] if rows else None)
            return success_response(data=match, message="Patient refund recorded successfully")
        intent = resolution.intent

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_refund(payload, current_user)
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"adjustment_id": item["id"], "patient_id": item["patient_id"], "amount": str(item["amount"])},
            )
            await db.commit()
        return success_response(
            data=item,
            message="Patient refund recorded successfully",
        )
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/transfer",
    response_model=StandardResponse[List[schemas.PatientAccountAdjustmentOut]],
    summary="Atomically transfer paid credit between two patients (Admin/Manager only)",
)
@limiter.limit("15/minute")
async def create_patient_credit_transfer(
    request: Request,
    payload: schemas.PatientCreditTransferCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(
        require_permission(Permission.PATIENT_ACCOUNT_ADJUST)
    ),
):
    tenant_id = require_tenant_id(current_user)
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="adjustment.transfer",
        expected_identity_values=(
            payload.source_expected_clinic_file_number,
            payload.destination_expected_clinic_file_number,
        ),
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="adjustment.transfer",
                target_id=f"{payload.source_patient_id}:{payload.destination_patient_id}",
                idempotency_key=idempotency_key,
                payload=payload.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        if resolution.replayed:
            group_id = (resolution.result_ref or {}).get("transfer_group_id")
            if not group_id:
                return success_response(
                    data=[],
                    message="Patient credit transfer completed successfully",
                )
            from sqlalchemy import select
            from backend import models

            rows = list(
                (
                    await db.execute(
                        select(models.PatientAccountAdjustment)
                        .where(
                            models.PatientAccountAdjustment.tenant_id == tenant_id,
                            models.PatientAccountAdjustment.transfer_group_id == group_id,
                        )
                        .order_by(models.PatientAccountAdjustment.id.asc())
                    )
                ).scalars().all()
            )
            service = PatientAccountAdjustmentService(db, tenant_id)
            serialized = await service._serialize_rows(rows)
            return success_response(
                data=serialized,
                message="Patient credit transfer completed successfully",
            )
        intent = resolution.intent

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        from backend.services.patient_identity_service import PatientIdentityMismatchError

        items = await service.create_credit_transfer(payload, current_user)
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {
                    "transfer_group_id": items[0]["transfer_group_id"] if items else None,
                    "adjustment_ids": [i["id"] for i in items],
                    "amount": str(payload.amount),
                },
            )
            await db.commit()
        return success_response(
            data=items,
            message="Patient credit transfer completed successfully",
        )
    except PatientIdentityMismatchError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from exc
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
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
