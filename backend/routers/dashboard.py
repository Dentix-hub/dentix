"""
Dashboard Router
Handles dashboard statistics using the tenant's configured business day.
"""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas, crud
from .auth import get_async_db
from backend.services.cache_service import (
    get_or_compute_tenant_cached,
    invalidate_dashboard_cache,
)
from backend.services.tenant_time_service import get_tenant_time_context
from backend.core.limiter import limiter
from backend.core.permissions import (
    Permission,
    Role,
    has_permission,
    require_permission,
    resolve_user_permissions,
)
from backend.core.response import success_response, StandardResponse

router = APIRouter(prefix="/stats", tags=["Dashboard"])

_DASHBOARD_POSITION_FIELDS = (
    "outstanding",
    "gross_receivables",
    "patient_credit_liabilities",
    "net_position",
)

_DASHBOARD_FINANCE_FIELDS = (
    "total_revenue",
    "total_received",
    "outstanding",
    "gross_receivables",
    "patient_credit_liabilities",
    "net_position",
    "monthly_revenue",
    "total_expenses",
    "net_profit",
    "today_revenue",
    "today_received",
    "today_outstanding",
    "today_expenses",
)


def _visibility_scope(current_user: models.User) -> tuple[int | None, int | None, bool]:
    """Return patient-finance scope, appointment scope, and doctor flag.

    Financial visibility follows the established DENTIX rule based on
    Patient.assigned_doctor_id, with the existing cross-doctor-history override.
    Appointment counts remain scoped to the doctor's own appointments.
    """
    is_doctor = current_user.role == "doctor"
    can_view_all_finance = bool(
        getattr(current_user, "can_view_other_doctors_history", False)
    )
    doctor_patient_scope_id = (
        current_user.id if is_doctor and not can_view_all_finance else None
    )
    appointment_doctor_id = current_user.id if is_doctor else None
    return doctor_patient_scope_id, appointment_doctor_id, is_doctor


@router.get("/dashboard", response_model=StandardResponse[schemas.DashboardStats])
@limiter.limit("30/minute")
async def get_dashboard_stats(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.APPOINTMENT_READ)),
):
    """Get dashboard statistics for the current tenant business day."""
    context = await get_tenant_time_context(db, current_user.tenant_id)
    patient_scope_id, appointment_doctor_id, is_doctor = _visibility_scope(current_user)
    # In-process entries cannot be invalidated by financial writes in another worker.
    # Cache dashboard balances only when all workers share the same cache.
    from backend.core.cache import cache

    read_stats = _get_cached_dashboard_stats if cache.use_redis else _read_dashboard_stats
    response = await read_stats(
        current_user.tenant_id,
        patient_scope_id,
        appointment_doctor_id,
        is_doctor,
        context.timezone_name,
        context.business_date.isoformat(),
        db,
    )
    # Use effective permissions (role defaults + per-user module access) so a user
    # explicitly granted Finance is not shown masked zeros.
    effective_permissions = resolve_user_permissions(current_user)
    can_view_finance = (
        current_user.role == Role.DOCTOR.value
        or has_permission(current_user.role, Permission.FINANCE_OVERVIEW_READ)
        or has_permission(current_user.role, Permission.FINANCIAL_READ)
        or Permission.FINANCE_OVERVIEW_READ in effective_permissions
        or Permission.FINANCIAL_READ in effective_permissions
    )
    if (
        not can_view_finance
        and isinstance(response, dict)
        and isinstance(response.get("data"), dict)
    ):
        masked_data = dict(response["data"])
        for field in _DASHBOARD_FINANCE_FIELDS:
            masked_data[field] = (
                Decimal("0.00") if field in _DASHBOARD_POSITION_FIELDS else 0.0
            )
        masked_data["revenue_chart"] = []
        return {**response, "data": masked_data}
    return response


async def _read_dashboard_stats(
    tenant_id: int,
    doctor_patient_scope_id: int | None,
    appointment_doctor_id: int | None,
    is_doctor: bool,
    timezone_name: str,
    business_date: str,
    db: AsyncSession,
):
    """Cache by tenant, visibility scope, timezone, and local business date."""
    data = await crud.get_dashboard_stats(
        db,
        tenant_id,
        timezone_name=timezone_name,
        business_date=date.fromisoformat(business_date),
        doctor_patient_scope_id=doctor_patient_scope_id,
        appointment_doctor_id=appointment_doctor_id,
        is_doctor=is_doctor,
    )
    return success_response(data=data)


async def _get_cached_dashboard_stats(
    tenant_id: int,
    doctor_patient_scope_id: int | None,
    appointment_doctor_id: int | None,
    is_doctor: bool,
    timezone_name: str,
    business_date: str,
    db: AsyncSession,
):
    from backend.core.cache import cache

    return await get_or_compute_tenant_cached(
        db,
        cache_instance=cache,
        prefix="dashboard_stats",
        tenant_id=tenant_id,
        expire=120,
        key_parts=(
            doctor_patient_scope_id,
            appointment_doctor_id,
            is_doctor,
            timezone_name,
            business_date,
        ),
        compute_fn=lambda: _read_dashboard_stats(
            tenant_id,
            doctor_patient_scope_id,
            appointment_doctor_id,
            is_doctor,
            timezone_name,
            business_date,
            db,
        ),
    )


@router.put("/timezone", response_model=StandardResponse[schemas.Tenant])
async def update_tenant_timezone(
    config: schemas.TenantUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Update the current clinic's IANA timezone through an authorized flow."""
    if config.timezone is None:
        raise HTTPException(status_code=400, detail="timezone is required")

    tenant = (
        await db.execute(
            select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
        )
    ).scalar_one_or_none()
    if tenant is None:
        raise HTTPException(status_code=404, detail="Tenant not found")

    tenant.timezone = config.timezone
    await db.commit()
    await db.refresh(tenant)
    invalidate_dashboard_cache(tenant.id)
    return success_response(data=tenant, message="Tenant timezone updated")


@router.get("/finance", response_model=StandardResponse[schemas.FinancialStats])
@limiter.limit("30/minute")
async def get_finance_stats(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.FINANCE_OVERVIEW_READ)),
):
    """Get financial statistics for the current tenant business day."""
    context = await get_tenant_time_context(db, current_user.tenant_id)
    patient_scope_id, _, is_doctor = _visibility_scope(current_user)
    # In-process entries cannot be invalidated by financial writes or restores in another worker.
    # Cache finance totals only when all workers share the same cache.
    from backend.core.cache import cache

    read_stats = _get_cached_finance_stats if cache.use_redis else _read_finance_stats
    return await read_stats(
        current_user.tenant_id,
        patient_scope_id,
        is_doctor,
        context.timezone_name,
        context.business_date.isoformat(),
        db,
    )


async def _read_finance_stats(
    tenant_id: int,
    doctor_patient_scope_id: int | None,
    is_doctor: bool,
    timezone_name: str,
    business_date: str,
    db: AsyncSession,
):
    """Read finance data scoped by tenant business day and doctor visibility."""
    data = await crud.get_financial_stats(
        db,
        tenant_id,
        timezone_name=timezone_name,
        business_date=date.fromisoformat(business_date),
        doctor_patient_scope_id=doctor_patient_scope_id,
        is_doctor=is_doctor,
    )
    return success_response(data=data)


async def _get_cached_finance_stats(
    tenant_id: int,
    doctor_patient_scope_id: int | None,
    is_doctor: bool,
    timezone_name: str,
    business_date: str,
    db: AsyncSession,
):
    """Cache finance data by tenant, restore epoch, cache version, visibility, and local day."""
    from backend.core.cache import cache

    return await get_or_compute_tenant_cached(
        db,
        cache_instance=cache,
        prefix="finance_stats",
        tenant_id=tenant_id,
        expire=60,
        key_parts=(
            doctor_patient_scope_id,
            is_doctor,
            timezone_name,
            business_date,
        ),
        compute_fn=lambda: _read_finance_stats(
            tenant_id,
            doctor_patient_scope_id,
            is_doctor,
            timezone_name,
            business_date,
            db,
        ),
    )
