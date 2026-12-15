"""Final Accounting router with Finance V2 truth and granular RBAC guards."""

from typing import Annotated, Optional

from fastapi import Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend import schemas
from backend.core.money import NonNegativeMoney, Percentage
from backend.core.permissions import Permission, require_permission
from backend.core.response import StandardResponse, error_response, success_response
from backend.schemas.finance import CompensationSettingsPatch
from backend.services.finance_report_service import FinanceReportService, build_csv_document
from backend.services.finance_summary_service import (
    CompensationSettingsService,
    FinanceSummaryService,
)

from . import accounting_pre_cancelled_filter as _previous
from .auth import get_async_db

router = _previous.router


def _remove_route(path: str, method: str) -> None:
    """Remove an inherited legacy route before registering its hardened facade."""
    router.routes[:] = [
        route
        for route in router.routes
        if not (
            getattr(route, "path", None) == path
            and method in getattr(route, "methods", set())
        )
    ]


for _path, _method in (
    ("/accounting/comprehensive-stats", "GET"),
    ("/accounting/patients-report", "GET"),
    ("/accounting/patient-report-details/{patient_id}", "GET"),
    ("/accounting/doctor-revenue", "GET"),
    ("/accounting/doctor-details/{doctor_id}", "GET"),
    ("/accounting/staff-revenue", "GET"),
    ("/accounting/staff-compensation/{user_id}", "PUT"),
    ("/accounting/salaries", "GET"),
    ("/accounting/salaries", "POST"),
    ("/accounting/salaries/{payment_id}", "DELETE"),
    ("/accounting/activity", "GET"),
):
    _remove_route(_path, _method)


@router.get("/patients-report", response_model=StandardResponse[dict])
async def get_patients_report(
    search: Optional[str] = Query(None, description="Search by patient name or phone"),
    patient_id: Optional[int] = Query(None, description="Filter by specific patient ID"),
    outstanding_only: bool = Query(False, description="Filter only patients with a positive balance in the selected period"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    """Patient receivables with an all-time aggregate independent of activity range/page."""
    response = await _previous._legacy.get_patients_report(
        search=search,
        patient_id=patient_id,
        outstanding_only=outstanding_only,
        start_date=start_date,
        end_date=end_date,
        skip=skip,
        limit=limit,
        db=db,
        current_user=current_user,
    )

    data = response.get("data") if isinstance(response, dict) else None
    if isinstance(data, dict):
        truth = FinanceSummaryService(db, current_user.tenant_id)
        current_debt = await truth.get_current_patient_debt(
            patient_id=patient_id,
            search=search,
        )
        summary = data.setdefault("summary", {})
        summary["total_outstanding"] = float(current_debt)
        summary["total_outstanding_scope"] = "all_time_as_of_now"
    return response


@router.get("/patient-report-details/{patient_id}", response_model=StandardResponse[dict])
async def get_patient_report_details(
    patient_id: int,
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.RECEIVABLE_READ)),
):
    """Expose only the patient-level financial drill-down to collection roles."""
    return await _previous._legacy.get_patient_report_details(
        patient_id=patient_id,
        start_date=start_date,
        end_date=end_date,
        db=db,
        current_user=current_user,
    )


@router.get("/doctor-revenue", response_model=StandardResponse[dict])
async def get_doctor_revenue(
    start_date: str = Query(..., description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(..., description="End date (YYYY-MM-DD)"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.COMPENSATION_READ)),
):
    return await _previous._legacy.get_doctor_revenue(
        start_date=start_date,
        end_date=end_date,
        db=db,
        current_user=current_user,
    )


@router.get("/doctor-details/{doctor_id}", response_model=StandardResponse[dict])
async def get_doctor_details(
    doctor_id: int,
    start_date: str = Query(..., description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(..., description="End date (YYYY-MM-DD)"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.COMPENSATION_READ)),
):
    return await _previous._legacy.get_doctor_details(
        doctor_id=doctor_id,
        start_date=start_date,
        end_date=end_date,
        db=db,
        current_user=current_user,
    )


@router.get("/staff-revenue", response_model=StandardResponse[dict])
async def get_staff_revenue(
    start_date: str = Query(..., description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(..., description="End date (YYYY-MM-DD)"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.COMPENSATION_READ)),
):
    return await _previous._legacy.get_staff_revenue(
        start_date=start_date,
        end_date=end_date,
        db=db,
        current_user=current_user,
    )


async def _apply_compensation_patch(
    *,
    user_id: int,
    updates: dict,
    db: AsyncSession,
    current_user: schemas.User,
):
    service = CompensationSettingsService(db, current_user.tenant_id)
    try:
        result = await service.patch_settings(user_id, current_user, updates)
    except ValueError as exc:
        return error_response(message=str(exc), status_code=400)
    if result is None:
        return error_response(message="User not found", status_code=404)
    return success_response(data=result, message="Compensation updated atomically")


@router.patch("/staff-compensation/{user_id}", response_model=StandardResponse[dict])
async def patch_staff_compensation(
    user_id: int,
    payload: CompensationSettingsPatch,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Canonical partial update; omitted compensation fields are preserved."""
    return await _apply_compensation_patch(
        user_id=user_id,
        updates=payload.model_dump(exclude_unset=True),
        db=db,
        current_user=current_user,
    )


@router.put("/staff-compensation/{user_id}", response_model=StandardResponse[dict])
async def update_staff_compensation_compat(
    user_id: int,
    commission_percent: Optional[Percentage] = Query(None),
    fixed_salary: Optional[NonNegativeMoney] = Query(None),
    per_appointment_fee: Optional[NonNegativeMoney] = Query(None),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Compatibility PUT using the same preserve-omitted-fields transaction."""
    updates = {
        key: value
        for key, value in {
            "commission_percent": commission_percent,
            "fixed_salary": fixed_salary,
            "per_appointment_fee": per_appointment_fee,
        }.items()
        if value is not None
    }
    return await _apply_compensation_patch(
        user_id=user_id,
        updates=updates,
        db=db,
        current_user=current_user,
    )


@router.get("/salaries", response_model=StandardResponse[dict])
async def get_salaries_status(
    month: str = Query(..., description="Month in format YYYY-MM"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYROLL_READ)),
):
    return await _previous._legacy.get_salaries_status(
        month=month,
        db=db,
        current_user=current_user,
    )


@router.post("/salaries", response_model=StandardResponse[dict])
async def record_salary_payment(
    user_id: int,
    month: str = Query(..., description="Month in format YYYY-MM"),
    amount: float = 0.0,
    is_partial: bool = False,
    days_worked: Optional[int] = None,
    notes: Optional[str] = None,
    allowances: float = 0.0,
    bonuses: float = 0.0,
    deductions: float = 0.0,
    overtime: float = 0.0,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYROLL_MANAGE)),
):
    return await _previous._legacy.record_salary_payment(
        user_id=user_id,
        month=month,
        amount=amount,
        is_partial=is_partial,
        days_worked=days_worked,
        notes=notes,
        allowances=allowances,
        bonuses=bonuses,
        deductions=deductions,
        overtime=overtime,
        db=db,
        current_user=current_user,
    )


class SalaryReversalRequest(BaseModel):
    reason: Optional[str] = None


@router.post("/salaries/{payment_id}/reverse", response_model=StandardResponse[dict])
async def reverse_salary_payment(
    payment_id: int,
    body: Optional[SalaryReversalRequest] = Body(default=None),
    reason: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYROLL_MANAGE)),
):
    """Reverse a salary payment without deleting its history."""
    resolved_reason = body.reason if body and body.reason is not None else reason
    service = _previous._legacy.AccountingService(db, current_user.tenant_id)
    result = await service.reverse_salary_payment(
        payment_id=payment_id,
        reason=resolved_reason,
        current_user=current_user,
    )
    if result.get("error"):
        raise HTTPException(
            status_code=result.get("status_code", 400),
            detail=result["error"],
        )
    return success_response(result)


@router.delete("/salaries/{payment_id}", response_model=StandardResponse[dict])
async def delete_salary_payment(
    payment_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.PAYROLL_MANAGE)),
):
    return await _previous._legacy.delete_salary_payment(
        payment_id=payment_id,
        db=db,
        current_user=current_user,
    )


@router.get("/activity", response_model=StandardResponse[dict])
async def get_financial_activity(
    start_date: Optional[str] = Query(None, description="Start date YYYY-MM-DD"),
    end_date: Optional[str] = Query(None, description="End date YYYY-MM-DD"),
    types: Optional[str] = Query(None, description="Comma-separated event types (payment,expense,lab,salary)"),
    search: Optional[str] = Query(None, description="Search query"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.REPORT_READ)),
):
    return await _previous._legacy.get_financial_activity(
        start_date=start_date,
        end_date=end_date,
        types=types,
        search=search,
        skip=skip,
        limit=limit,
        db=db,
        current_user=current_user,
    )


@router.get("/comprehensive-stats", response_model=StandardResponse[dict])
async def get_comprehensive_stats(
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD); defaults to tenant-local current month"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD); defaults to tenant-local current month"),
    patient_id: Optional[int] = Query(None, description="Patient ID to filter by"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.REPORT_READ)),
):
    """Return contract-defined Finance summary from one authoritative service."""
    service = FinanceSummaryService(db, current_user.tenant_id)
    try:
        data = await service.get_summary(
            start_date=start_date,
            end_date=end_date,
            patient_id=patient_id,
        )
    except ValueError as exc:
        return error_response(message=str(exc), status_code=400)
    return success_response(
        data=data,
        message="Comprehensive stats retrieved successfully",
    )


@router.get("/reports/period-comparison", response_model=StandardResponse[dict])
async def get_period_comparison_report(
    start_date: str = Query(..., description="Current period start YYYY-MM-DD"),
    end_date: str = Query(..., description="Current period end YYYY-MM-DD"),
    compare_start_date: Optional[str] = Query(None, description="Optional comparison start YYYY-MM-DD"),
    compare_end_date: Optional[str] = Query(None, description="Optional comparison end YYYY-MM-DD"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.REPORT_READ)),
):
    service = FinanceReportService(db, current_user.tenant_id)
    try:
        data = await service.get_period_comparison(
            start_date=start_date,
            end_date=end_date,
            compare_start_date=compare_start_date,
            compare_end_date=compare_end_date,
        )
    except ValueError as exc:
        return error_response(message=str(exc), status_code=400)
    return success_response(data=data, message="Period comparison retrieved successfully")


@router.get("/reports/period-comparison/export.csv")
async def export_period_comparison_csv(
    start_date: str = Query(..., description="Current period start YYYY-MM-DD"),
    end_date: str = Query(..., description="Current period end YYYY-MM-DD"),
    compare_start_date: Optional[str] = Query(None),
    compare_end_date: Optional[str] = Query(None),
    locale: str = Query("en", pattern="^(ar|en)$"),
    db: AsyncSession = Depends(get_async_db),
    current_user: schemas.User = Depends(require_permission(Permission.REPORT_EXPORT)),
):
    service = FinanceReportService(db, current_user.tenant_id)
    try:
        data = await service.get_period_comparison(
            start_date=start_date,
            end_date=end_date,
            compare_start_date=compare_start_date,
            compare_end_date=compare_end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    labels = {
        "en": {
            "metric": "Metric",
            "current": "Current period",
            "comparison": "Comparison period",
            "delta": "Change",
            "delta_percent": "Change %",
            "definition": "Definition version",
            "timezone": "Timezone",
            "current_period": "Current period",
            "comparison_period": "Comparison period",
        },
        "ar": {
            "metric": "المؤشر",
            "current": "الفترة الحالية",
            "comparison": "فترة المقارنة",
            "delta": "التغير",
            "delta_percent": "نسبة التغير %",
            "definition": "إصدار التعريف",
            "timezone": "المنطقة الزمنية",
            "current_period": "الفترة الحالية",
            "comparison_period": "فترة المقارنة",
        },
    }[locale]
    metric_labels = {
        "en": {
            "net_invoiced": "Net invoiced",
            "collected": "Collected",
            "manual_expenses": "Manual expenses",
            "lab_costs": "Lab costs",
            "doctor_dues": "Doctor dues",
            "staff_dues": "Staff dues",
            "total_deductions": "Total deductions",
            "net_operational_result": "Net operational result",
        },
        "ar": {
            "net_invoiced": "صافي المحتسب",
            "collected": "المحصل",
            "manual_expenses": "المصروفات اليدوية",
            "lab_costs": "تكاليف المعامل",
            "doctor_dues": "مستحقات الأطباء",
            "staff_dues": "مستحقات الموظفين",
            "total_deductions": "إجمالي الاستقطاعات",
            "net_operational_result": "صافي النتيجة التشغيلية",
        },
    }[locale]

    rows = [
        {
            **metric,
            "metric": metric_labels.get(metric["metric"], metric["metric"]),
        }
        for metric in data.get("metrics", [])
    ]
    current_period = data.get("current_period", {})
    comparison_period = data.get("comparison_period", {})
    csv_text = build_csv_document(
        columns=[
            ("metric", labels["metric"]),
            ("current", labels["current"]),
            ("comparison", labels["comparison"]),
            ("delta", labels["delta"]),
            ("delta_percent", labels["delta_percent"]),
        ],
        rows=rows,
        metadata={
            labels["definition"]: data.get("definition_version", ""),
            labels["timezone"]: current_period.get("timezone", ""),
            labels["current_period"]: f"{current_period.get('start', '')} → {current_period.get('end', '')}",
            labels["comparison_period"]: f"{comparison_period.get('start', '')} → {comparison_period.get('end', '')}",
        },
    )
    return Response(
        content=csv_text.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; filename=finance-period-comparison.csv",
            "X-Content-Type-Options": "nosniff",
        },
    )


for _name in dir(_previous):
    if _name.startswith("_") or _name in globals():
        continue
    globals()[_name] = getattr(_previous, _name)
