"""Payments Router — billing, payments, and financial reporting."""

from datetime import datetime
import logging
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas, crud
from backend.database import get_async_db
from backend.schemas.billing import CreditAllocationRequest
from backend.core.client_contract import (
    enforce_v2_financial_write_contract,
    parse_restore_epoch_header,
)
from backend.core.permissions import Permission, require_all_permissions, require_permission
from backend.core.tenant_context import require_tenant_id
from backend.core.limiter import limiter
from backend.core.response import success_response, StandardResponse
from ..utils.audit_logger import log_admin_action
from ..services.billing_service import (
    BillingService,
    PaymentAlreadyVoidedError,
    PaymentVoidConflictError,
)
from ..services.commission_service import CommissionServiceError
from ..services.financial_intent_service import (
    FinancialIntentError,
    FinancialIntentService,
    raise_reconciliation_missing,
    require_exact_money_match,
    require_optional_bool_match,
    require_optional_datetime_match,
    require_optional_money_match,
    require_optional_positive_int_match,
    require_positive_int_ref,
)
from ..services.financial_visibility_service import get_financial_visibility_service
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import tenant_day_utc_bounds_naive

logger = logging.getLogger("smart_clinic")
router = APIRouter(prefix="/payments", tags=["Payments"])


def _today_visibility_scope(current_user) -> tuple[int | None, bool]:
    is_doctor = current_user.role == "doctor"
    can_view_all = bool(getattr(current_user, "can_view_other_doctors_history", False))
    patient_scope_id = current_user.id if is_doctor and not can_view_all else None
    return patient_scope_id, is_doctor


def _parse_date(value: str, field_name: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {field_name}; expected YYYY-MM-DD",
        ) from exc


@router.post(
    "",
    response_model=StandardResponse[schemas.Payment],
    summary="Record a payment",
    description="Record a new payment for a patient. Auto-assigns doctor if not provided. Audit logged.",
)
@limiter.limit("15/minute")
async def create_payment(
    request: Request,
    payment: schemas.PaymentCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_CREATE)),
):
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload
    from backend import models
    from backend.services.patient_identity_service import PatientIdentityMismatchError

    tenant_id = require_tenant_id(current_user)
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="payment.create",
        expected_identity_values=(payment.expected_clinic_file_number,),
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="payment.create",
                target_id=str(payment.patient_id),
                idempotency_key=idempotency_key,
                payload=payment.model_dump(mode="python"),
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc
        if resolution.replayed:
            try:
                orig_id = require_positive_int_ref(
                    resolution.result_ref,
                    "payment_id",
                    operation="payment.create",
                )
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "patient_id",
                    payment.patient_id,
                    operation="payment.create",
                )
                stmt = (
                    select(models.Payment)
                    .where(
                        models.Payment.id == orig_id,
                        models.Payment.tenant_id == tenant_id,
                        models.Payment.patient_id == payment.patient_id,
                    )
                    .options(joinedload(models.Payment.patient))
                )
                orig = (await db.execute(stmt)).scalars().first()
                if orig is None:
                    raise_reconciliation_missing("payment.create")
                require_exact_money_match(
                    payment.amount,
                    orig.amount,
                    operation="payment.create",
                )
                require_optional_datetime_match(
                    payment.date,
                    orig.date,
                    operation="payment.create",
                )
                if (orig.payment_method or "").strip().lower() != (payment.payment_method or "").strip().lower():
                    raise_reconciliation_missing("payment.create")
                if payment.doctor_id is not None and orig.doctor_id != payment.doctor_id:
                    raise_reconciliation_missing("payment.create")
                if orig.notes != payment.notes:
                    raise_reconciliation_missing("payment.create")
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "receipt_number",
                    orig.receipt_number,
                    operation="payment.create",
                )
                require_optional_money_match(
                    resolution.result_ref,
                    "amount",
                    orig.amount,
                    operation="payment.create",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=exc.to_detail(),
                ) from exc
            return success_response(data=orig, message="Payment recorded successfully")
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

    service = BillingService(db, tenant_id)
    doctor_id = payment.doctor_id
    try:
        result = await service.create_payment(payment, doctor_id=doctor_id, commit=False)
        log_admin_action(
            db=db,
            admin_user=current_user,
            action="create",
            entity_type="payment",
            entity_id=result.id if hasattr(result, "id") else None,
            details=f"Payment of {payment.amount} for patient {payment.patient_id}",
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {
                    "payment_id": result.id,
                    "receipt_number": result.receipt_number,
                    "patient_id": result.patient_id,
                    "amount": str(result.amount),
                },
            )
        await db.commit()

        from backend.services.cache_service import invalidate_dashboard_cache

        invalidate_dashboard_cache(tenant_id)
        crud.billing.schedule_dashboard_precompute(tenant_id)

        stmt = (
            select(models.Payment)
            .where(models.Payment.id == result.id)
            .options(joinedload(models.Payment.patient))
        )
        db_res = await db.execute(stmt)
        result = db_res.scalars().first()
        return success_response(data=result, message="Payment recorded successfully")
    except CommissionServiceError as e:
        await db.rollback()
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    except PatientIdentityMismatchError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": e.code, "message": e.message}) from e
    except ValueError as e:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post(
    "/{payment_id}/void",
    response_model=StandardResponse[schemas.Payment],
    summary="Auditably void a payment",
    description="Marks a payment as voided without deleting its row or receipt number and reverses installment allocations once.",
)
@limiter.limit("15/minute")
async def void_payment(
    request: Request,
    payment_id: int,
    payload: Optional[schemas.PaymentVoidRequest] = None,
    reason: Optional[str] = Query(default=None, max_length=500),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_VOID)),
):
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload
    from backend import models

    tenant_id = require_tenant_id(current_user)
    resolved_reason = payload.reason if payload and payload.reason is not None else reason
    idempotency_key = enforce_v2_financial_write_contract(
        request,
        operation="payment.void",
    )
    expected_restore_epoch = parse_restore_epoch_header(request)
    intent = None
    if idempotency_key:
        try:
            resolution = await FinancialIntentService.reserve_or_replay(
                db,
                tenant_id=tenant_id,
                actor_id=current_user.id,
                operation="payment.void",
                target_id=str(payment_id),
                idempotency_key=idempotency_key,
                payload={"payment_id": payment_id, "reason": resolved_reason},
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc
        if resolution.replayed:
            try:
                orig_id = require_positive_int_ref(
                    resolution.result_ref,
                    "payment_id",
                    operation="payment.void",
                )
                if orig_id != payment_id:
                    raise_reconciliation_missing("payment.void")
                stmt = (
                    select(models.Payment)
                    .where(
                        models.Payment.id == orig_id,
                        models.Payment.tenant_id == tenant_id,
                        models.Payment.is_voided.is_(True),
                    )
                    .options(joinedload(models.Payment.patient))
                )
                orig = (await db.execute(stmt)).scalars().first()
                if orig is None:
                    raise_reconciliation_missing("payment.void")
                if orig.void_reason != resolved_reason:
                    raise_reconciliation_missing("payment.void")
                require_optional_positive_int_match(
                    resolution.result_ref,
                    "receipt_number",
                    orig.receipt_number,
                    operation="payment.void",
                )
                require_optional_bool_match(
                    resolution.result_ref,
                    "is_voided",
                    True,
                    operation="payment.void",
                )
            except FinancialIntentError as exc:
                await db.rollback()
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=exc.to_detail(),
                ) from exc
            return success_response(data=orig, message="Payment voided successfully")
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

    service = BillingService(db, tenant_id)
    try:
        payment = await service.void_payment(
            payment_id,
            current_user,
            reason=resolved_reason,
            commit=False,
        )
        if intent is not None:
            await FinancialIntentService.complete_intent(
                db,
                intent,
                {
                    "payment_id": payment.id,
                    "receipt_number": payment.receipt_number,
                    "is_voided": True,
                },
            )
        await db.commit()
        from backend.services.cache_service import invalidate_dashboard_cache

        invalidate_dashboard_cache(tenant_id)
        stmt = (
            select(models.Payment)
            .where(models.Payment.id == payment.id, models.Payment.tenant_id == tenant_id)
            .options(joinedload(models.Payment.patient))
        )
        loaded = (await db.execute(stmt)).scalars().first()
        return success_response(data=loaded, message="Payment voided successfully")
    except LookupError as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PaymentAlreadyVoidedError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from exc
    except PaymentVoidConflictError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from exc


@router.get(
    "",
    response_model=StandardResponse[List[schemas.Payment]],
    summary="List payments",
    description="Get payments visible to the current user based on their role with optional filtering and pagination.",
)
async def read_payments(
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    search: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    patient_id: Optional[int] = None,
    file_number: Annotated[Optional[str], Query(max_length=32)] = None,
    receipt_number: Optional[int] = None,
    payment_id: Optional[int] = None,
    doctor_id: Optional[int] = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_READ)),
):
    """List visible payments with separate patient_id, clinic_file_number, receipt_number, and payment_id filters."""
    from backend import models
    from backend.services.patient_identity_service import PG_INT32_MAX, parse_clinic_file_number_filter
    from backend.utils.patient_search_normalization import normalize_digits

    tenant_id = require_tenant_id(current_user)
    try:
        parsed_file_number = parse_clinic_file_number_filter(file_number)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    visibility = get_financial_visibility_service(db, current_user, tenant_id)
    query = visibility.get_visible_payments_query()

    if patient_id is not None:
        query = query.where(models.Payment.patient_id == patient_id)
    if parsed_file_number is not None:
        query = query.where(models.Patient.clinic_file_number == parsed_file_number)
    if receipt_number is not None:
        query = query.where(models.Payment.receipt_number == receipt_number)
    if payment_id is not None:
        query = query.where(models.Payment.id == payment_id)
    if doctor_id is not None:
        query = query.where(models.Payment.doctor_id == doctor_id)

    if search:
        normalized_search = search.strip()
        text_search = normalize_digits(normalized_search).lstrip("#").strip()
        search_pattern = f"%{normalized_search}%"
        predicates = [
            models.Patient.name.ilike(search_pattern),
            models.Payment.notes.ilike(search_pattern),
        ]
        if text_search and text_search.isascii() and text_search.isdigit():
            identifier = int(text_search)
            if 0 < identifier <= PG_INT32_MAX:
                predicates.extend(
                    [
                        models.Payment.receipt_number == identifier,
                        models.Payment.id == identifier,
                        models.Patient.clinic_file_number == identifier,
                    ]
                )
        query = query.where(or_(*predicates))

    timezone_name = None
    if start_date or end_date:
        timezone_name = await get_tenant_timezone(db, tenant_id)

    parsed_start = _parse_date(start_date, "start_date") if start_date else None
    parsed_end = _parse_date(end_date, "end_date") if end_date else None
    if parsed_start and parsed_end and parsed_end < parsed_start:
        raise HTTPException(status_code=400, detail="end_date must be on or after start_date")

    if parsed_start:
        utc_start, _ = tenant_day_utc_bounds_naive(
            timezone_name, local_date=parsed_start
        )
        query = query.where(models.Payment.date >= utc_start)
    if parsed_end:
        _, utc_end_exclusive = tenant_day_utc_bounds_naive(
            timezone_name, local_date=parsed_end
        )
        query = query.where(models.Payment.date < utc_end_exclusive)

    effective_skip = 0 if payment_id is not None else skip
    query = (
        query.order_by(models.Payment.date.desc(), models.Payment.id.desc())
        .offset(effective_skip)
        .limit(limit)
    )
    result = await db.execute(query)
    return success_response(
        data=result.scalars().all(), message="Payments retrieved successfully"
    )


@router.delete("/{payment_id}", response_model=StandardResponse[dict])
async def delete_payment(
    payment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_VOID)),
):
    from backend.core.financial_containment import PaymentDeletionBlockedError

    require_tenant_id(current_user)
    err = PaymentDeletionBlockedError(
        "Direct payment deletion is disabled; use dated void/reversal instead."
    )
    raise HTTPException(
        status_code=409,
        detail={"code": err.code, "message": err.message},
    )


@router.get("/today/payments", response_model=StandardResponse[List[dict]])
async def get_today_payments_list(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYMENT_READ)),
):
    tenant_id = require_tenant_id(current_user)
    patient_scope_id, is_doctor = _today_visibility_scope(current_user)
    service = BillingService(
        db,
        tenant_id,
        doctor_patient_scope_id=patient_scope_id,
        is_doctor=is_doctor,
    )
    payments = await service.get_today_payments_list()
    return success_response(data=payments, message="Today's payments retrieved")


@router.get("/today/debtors", response_model=StandardResponse[List[dict]])
async def get_today_debtors_list(
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    tenant_id = require_tenant_id(current_user)
    patient_scope_id, is_doctor = _today_visibility_scope(current_user)
    service = BillingService(
        db,
        tenant_id,
        doctor_patient_scope_id=patient_scope_id,
        is_doctor=is_doctor,
    )
    debtors = await service.get_today_debtors_list()
    return success_response(data=debtors, message="Today's debtors retrieved")


@router.post("/{payment_id}/allocations", response_model=StandardResponse[dict])
@limiter.limit("15/minute")
async def allocate_patient_credit(
    request: Request,
    payment_id: int,
    payload: CreditAllocationRequest,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_all_permissions(Permission.PAYMENT_CREATE, Permission.PAYMENT_VOID)),
):
    """Apply credit from one receipt to an existing treatment without recording cash."""
    from sqlalchemy import select
    from backend import models
    from backend.models.commission import PaymentAllocation
    from backend.services.billing_service import lock_patients_in_order
    from backend.services.cache_service import invalidate_dashboard_cache
    from backend.services.commission_service import CommissionService, _utc_now_naive
    from backend.services.patient_identity_service import verify_patient_identity
    from backend.services.payment_period import require_open_payment_period
    from backend.utils.tenant_time import tenant_local_date

    tenant_id = require_tenant_id(current_user)
    operation = "payment.allocate"
    key = enforce_v2_financial_write_contract(request, operation=operation)
    epoch = parse_restore_epoch_header(request)
    if not key or epoch is None:
        raise HTTPException(422, "Idempotency key and restore epoch required.")
    try:
        resolution = await FinancialIntentService.reserve_or_replay(
            db, tenant_id=tenant_id, actor_id=current_user.id, operation="payment.allocate",
            target_id=str(payment_id), idempotency_key=key,
            payload=payload.model_dump(mode="json"), expected_restore_epoch=epoch,
        )
        await lock_patients_in_order(db, tenant_id, [payload.patient_id])
        try:
            await verify_patient_identity(
                db, tenant_id, payload.patient_id, require_explicit=True,
                expected_clinic_file_number=payload.expected_clinic_file_number,
            )
        except ValueError as exc:
            raise HTTPException(409, detail={"code": "patient_identity_mismatch"}) from exc

        if resolution.replayed:
            ref = resolution.result_ref
            allocation_id = require_positive_int_ref(ref, "allocation_id", operation=operation)
            row = await db.scalar(
                select(PaymentAllocation).join(models.Payment, models.Payment.id == PaymentAllocation.payment_id)
                .where(
                    PaymentAllocation.tenant_id == tenant_id, PaymentAllocation.id == allocation_id,
                    PaymentAllocation.payment_id == payment_id, PaymentAllocation.treatment_id == payload.treatment_id,
                    PaymentAllocation.created_by_user_id == current_user.id,
                    models.Payment.tenant_id == tenant_id, models.Payment.patient_id == payload.patient_id,
                )
            )
            if row is None or ref != {"allocation_id": row.id, "allocation_date": row.allocation_date.isoformat()}:
                raise_reconciliation_missing(operation)
            require_exact_money_match(payload.amount, row.amount, operation=operation)
            return success_response(data=ref)

        now = _utc_now_naive()
        await require_open_payment_period(db, tenant_id, now)
        day = tenant_local_date(await get_tenant_timezone(db, tenant_id), now_utc=now)
        (row,) = await CommissionService(db, tenant_id).allocate_payment(
            payment_id, allocation_date=day, expected_patient_id=payload.patient_id,
            explicit_splits=[(payload.treatment_id, payload.amount)], created_by_user_id=current_user.id,
            commit=False,
        )
        ref = {"allocation_id": row.id, "allocation_date": day.isoformat()}
        log_admin_action(
            db=db, admin_user=current_user, tenant_id=tenant_id, target_user_id=current_user.id,
            action="create", entity_type="payment_allocation", entity_id=row.id,
            new_value={"payment_id": payment_id, "treatment_id": payload.treatment_id, "amount": str(row.amount)},
            mandatory=True,
        )
        await FinancialIntentService.complete_intent(db, resolution.intent, ref)
        await db.commit()
        invalidate_dashboard_cache(tenant_id)
        return success_response(data=ref)
    except FinancialIntentError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.to_detail()) from exc
    except CommissionServiceError as exc:
        await db.rollback()
        raise HTTPException(exc.status_code, detail=exc.detail) from exc
    except Exception:
        await db.rollback()
        raise


@router.get("/{payment_id}/allocation-options", response_model=StandardResponse[dict])
async def patient_credit_options(
    payment_id: int,
    patient_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_all_permissions(Permission.PAYMENT_CREATE, Permission.PAYMENT_VOID)),
):
    from backend.services.commission_service import CommissionService

    service = CommissionService(db, require_tenant_id(current_user))
    try:
        return success_response(data=await service.credit_options(payment_id, patient_id))
    except CommissionServiceError as exc:
        raise HTTPException(exc.status_code, detail=exc.detail) from exc
