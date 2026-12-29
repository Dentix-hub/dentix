"""API routes for Phase 4A Installments (gated by installments flag)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.core.client_contract import (
    enforce_v2_financial_write_contract,
    parse_restore_epoch_header,
)
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.database import get_async_db
from backend.services.cache_service import invalidate_dashboard_cache
from backend.services.financial_intent_service import FinancialIntentError, FinancialIntentService
from backend.schemas.installments import (
    InstallmentAllocateExistingRequest,
    InstallmentCollectRequest,
    InstallmentItemsUpdateRequest,
    InstallmentPlanCreate,
)
from backend.services.installment_service import (
    _ensure_enabled,
    allocate_existing_payment,
    cancel_installment_plan,
    collect_installment_payment,
    create_installment_plan,
    list_due_installments,
    list_patient_installments,
    replay_allocated_installment_payment,
    replay_collected_installment_payment,
    replay_created_installment_plan,
    update_installment_items,
)

router = APIRouter(prefix="/installments", tags=["installments"])


@router.get("/due")
async def get_due_installments(
    days_ahead: int = Query(7, ge=0, le=90),
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_READ)),
):
    data = await list_due_installments(db, current_user, days_ahead=days_ahead)
    return success_response(data)


@router.get("/patients/{patient_id}")
async def get_patient_installments(
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_READ)),
):
    data = await list_patient_installments(db, current_user, patient_id)
    return success_response(data)


@router.post("/plans")
async def create_plan(
    request: Request,
    payload: InstallmentPlanCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="installment.plan.create",
    )
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="installment.plan.create",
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
                replayed_plan = await replay_created_installment_plan(
                    db,
                    current_user,
                    payload=payload,
                    result_ref=resolution.result_ref,
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            except HTTPException:
                await db.rollback()
                raise
            return success_response(replayed_plan)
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

    try:
        plan = await create_installment_plan(
            db,
            current_user,
            payload,
            commit=False,
            defer_post_commit_effects=True,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"plan_id": plan["id"], "patient_id": plan["patient_id"], "total_amount": plan["total_amount"]},
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return success_response(plan)


@router.patch("/plans/{plan_id}/items")
async def edit_plan_items(
    plan_id: int,
    payload: InstallmentItemsUpdateRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    plan = await update_installment_items(db, current_user, plan_id, payload)
    return success_response(plan)


@router.post("/plans/{plan_id}/collect")
async def collect_plan_installment(
    request: Request,
    plan_id: int,
    payload: InstallmentCollectRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="installment.collect",
    )
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="installment.collect",
                target_id=str(plan_id),
                idempotency_key=idempotency_key,
                payload=payload.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                replayed_result = await replay_collected_installment_payment(
                    db,
                    current_user,
                    plan_id=plan_id,
                    payload=payload,
                    result_ref=resolution.result_ref,
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            except HTTPException:
                await db.rollback()
                raise
            return success_response(replayed_result)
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

    try:
        result = await collect_installment_payment(
            db,
            current_user,
            plan_id,
            payload,
            commit=False,
            defer_post_commit_effects=True,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"payment_id": result["payment_id"], "plan_id": plan_id},
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    invalidate_dashboard_cache(tenant_id)
    return success_response(result)


@router.post("/plans/{plan_id}/allocate")
async def allocate_plan_payment(
    request: Request,
    plan_id: int,
    payload: InstallmentAllocateExistingRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="installment.allocate",
    )
    tenant_id = await _ensure_enabled(db, current_user.tenant_id)
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="installment.allocate",
                target_id=str(plan_id),
                idempotency_key=idempotency_key,
                payload=payload.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
        if resolution.replayed:
            try:
                replayed_plan = await replay_allocated_installment_payment(
                    db,
                    current_user,
                    plan_id=plan_id,
                    payload=payload,
                    result_ref=resolution.result_ref,
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(status_code=exc.status_code, detail=exc.to_detail()) from exc
            except HTTPException:
                await db.rollback()
                raise
            return success_response(replayed_plan)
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

    try:
        plan = await allocate_existing_payment(
            db,
            current_user,
            plan_id,
            payload,
            commit=False,
            defer_post_commit_effects=True,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {"plan_id": plan["id"], "payment_id": payload.payment_id},
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return success_response(plan)


@router.post("/plans/{plan_id}/cancel")
async def cancel_plan(
    plan_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    plan = await cancel_installment_plan(db, current_user, plan_id)
    return success_response(plan)
