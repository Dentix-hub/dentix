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
from backend.services.cache_service import invalidate_dashboard_cache
from backend.services.financial_intent_service import (
    FinancialIntentError,
    FinancialIntentService,
    raise_reconciliation_missing,
    require_exact_money_match,
    require_non_empty_str_ref,
    require_optional_datetime_match,
    require_optional_money_match,
    require_optional_positive_int_match,
    require_optional_positive_int_pair,
    require_positive_int_ref,
)
from backend.services.patient_account_adjustment_service import (
    PatientAccountAdjustmentService,
)
from backend.services.patient_identity_service import PatientIdentityMismatchError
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
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                adj_id = require_positive_int_ref(
                    resolution.result_ref,
                    "adjustment_id",
                    operation="adjustment.discount",
                )
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "patient_id",
                    payload.patient_id,
                    operation="adjustment.discount",
                )
                from sqlalchemy import select
                from backend import models

                row = (
                    await db.execute(
                        select(models.PatientAccountAdjustment).where(
                            models.PatientAccountAdjustment.id == adj_id,
                            models.PatientAccountAdjustment.tenant_id == tenant_id,
                            models.PatientAccountAdjustment.patient_id == payload.patient_id,
                            models.PatientAccountAdjustment.adjustment_type == "general_discount",
                        )
                    )
                ).scalars().first()
                if row is None:
                    raise_reconciliation_missing("adjustment.discount")
                require_exact_money_match(
                    payload.amount,
                    row.amount,
                    operation="adjustment.discount",
                )
                require_optional_datetime_match(
                    payload.date,
                    row.date,
                    operation="adjustment.discount",
                )
                if row.created_by_user_id != current_user.id:
                    raise_reconciliation_missing("adjustment.discount")
                if row.doctor_id != payload.doctor_id:
                    raise_reconciliation_missing("adjustment.discount")
                if row.notes != payload.notes:
                    raise_reconciliation_missing("adjustment.discount")
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    row.amount,
                    operation="adjustment.discount",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            service = PatientAccountAdjustmentService(db, tenant_id)
            serialized = await service._serialize_rows([row])
            return success_response(data=serialized[0], message="Patient general discount recorded successfully")
        intent = resolution.intent
    elif expected_restore_epoch is not None:
        try:
            await FinancialIntentService.verify_restore_gate_and_epoch(
                db,
                tenant_id=tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_general_discount(
            payload,
            current_user,
            commit=False,
            defer_post_commit_effects=True,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"adjustment_id": item["id"], "patient_id": item["patient_id"], "amount": str(item["amount"])},
            )
        await db.commit()
    except PatientIdentityMismatchError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        await db.rollback()
        raise
    invalidate_dashboard_cache(tenant_id)
    return success_response(
        data=item,
        message="Patient general discount recorded successfully",
    )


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
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                adj_id = require_positive_int_ref(
                    resolution.result_ref,
                    "adjustment_id",
                    operation="adjustment.refund",
                )
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "patient_id",
                    payload.patient_id,
                    operation="adjustment.refund",
                )
                from sqlalchemy import select
                from backend import models

                row = (
                    await db.execute(
                        select(models.PatientAccountAdjustment).where(
                            models.PatientAccountAdjustment.id == adj_id,
                            models.PatientAccountAdjustment.tenant_id == tenant_id,
                            models.PatientAccountAdjustment.patient_id == payload.patient_id,
                            models.PatientAccountAdjustment.adjustment_type == "refund",
                        )
                    )
                ).scalars().first()
                if row is None:
                    raise_reconciliation_missing("adjustment.refund")
                require_exact_money_match(
                    payload.amount,
                    row.amount,
                    operation="adjustment.refund",
                )
                require_optional_datetime_match(
                    payload.date,
                    row.date,
                    operation="adjustment.refund",
                )
                if row.created_by_user_id != current_user.id:
                    raise_reconciliation_missing("adjustment.refund")
                if payload.doctor_id is not None and row.doctor_id != payload.doctor_id:
                    raise_reconciliation_missing("adjustment.refund")
                if row.notes != payload.notes:
                    raise_reconciliation_missing("adjustment.refund")
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    row.amount,
                    operation="adjustment.refund",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            service = PatientAccountAdjustmentService(db, tenant_id)
            serialized = await service._serialize_rows([row])
            return success_response(data=serialized[0], message="Patient refund recorded successfully")
        intent = resolution.intent
    elif expected_restore_epoch is not None:
        try:
            await FinancialIntentService.verify_restore_gate_and_epoch(
                db,
                tenant_id=tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        item = await service.create_refund(
            payload,
            current_user,
            commit=False,
            defer_post_commit_effects=True,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"adjustment_id": item["id"], "patient_id": item["patient_id"], "amount": str(item["amount"])},
            )
        await db.commit()
    except PatientIdentityMismatchError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        await db.rollback()
        raise
    invalidate_dashboard_cache(tenant_id)
    return success_response(
        data=item,
        message="Patient refund recorded successfully",
    )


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
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                group_id = require_non_empty_str_ref(
                    resolution.result_ref,
                    "transfer_group_id",
                    operation="adjustment.transfer",
                )
                expected_ids = require_optional_positive_int_pair(
                    resolution.result_ref,
                    "adjustment_ids",
                    operation="adjustment.transfer",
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
                out_legs = [
                    r for r in rows
                    if r.adjustment_type == "transfer_out"
                    and r.patient_id == payload.source_patient_id
                    and r.counterparty_patient_id == payload.destination_patient_id
                ]
                in_legs = [
                    r for r in rows
                    if r.adjustment_type == "transfer_in"
                    and r.patient_id == payload.destination_patient_id
                    and r.counterparty_patient_id == payload.source_patient_id
                ]
                if (
                    len(rows) != 2
                    or len(out_legs) != 1
                    or len(in_legs) != 1
                    or (expected_ids is not None and {r.id for r in rows} != expected_ids)
                ):
                    raise_reconciliation_missing("adjustment.transfer")
                out_leg, in_leg = out_legs[0], in_legs[0]
                require_exact_money_match(
                    payload.amount,
                    out_leg.amount,
                    operation="adjustment.transfer",
                )
                require_exact_money_match(
                    payload.amount,
                    in_leg.amount,
                    operation="adjustment.transfer",
                )
                require_optional_datetime_match(
                    payload.date,
                    out_leg.date,
                    operation="adjustment.transfer",
                )
                require_optional_datetime_match(
                    payload.date,
                    in_leg.date,
                    operation="adjustment.transfer",
                )
                if out_leg.date != in_leg.date:
                    raise_reconciliation_missing("adjustment.transfer")
                if (
                    out_leg.created_by_user_id != current_user.id
                    or in_leg.created_by_user_id != current_user.id
                ):
                    raise_reconciliation_missing("adjustment.transfer")
                if payload.source_doctor_id is not None and out_leg.doctor_id != payload.source_doctor_id:
                    raise_reconciliation_missing("adjustment.transfer")
                if payload.destination_doctor_id is not None and in_leg.doctor_id != payload.destination_doctor_id:
                    raise_reconciliation_missing("adjustment.transfer")
                if out_leg.notes != payload.notes or in_leg.notes != payload.notes:
                    raise_reconciliation_missing("adjustment.transfer")
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    out_leg.amount,
                    operation="adjustment.transfer",
                )
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    in_leg.amount,
                    operation="adjustment.transfer",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            service = PatientAccountAdjustmentService(db, tenant_id)
            serialized = await service._serialize_rows(rows)
            return success_response(
                data=serialized,
                message="Patient credit transfer completed successfully",
            )
        intent = resolution.intent
    elif expected_restore_epoch is not None:
        try:
            await FinancialIntentService.verify_restore_gate_and_epoch(
                db,
                tenant_id=tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

    service = PatientAccountAdjustmentService(db, tenant_id)
    try:
        items = await service.create_credit_transfer(
            payload,
            current_user,
            commit=False,
            defer_post_commit_effects=True,
        )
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
    except PatientIdentityMismatchError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": exc.message}) from exc
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        await db.rollback()
        raise
    invalidate_dashboard_cache(tenant_id)
    return success_response(
        data=items,
        message="Patient credit transfer completed successfully",
    )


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
