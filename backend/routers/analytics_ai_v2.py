import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from ..core.response import success_response, error_response
from sqlalchemy import and_, case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_async_db
from .. import models
from ..core.permissions import Permission, Role, require_permission, require_all_permissions
from backend.services.cost_engine import CostEngine
from backend.services.ai_learning_service import get_ai_learning_service
from backend.models.inventory import Batch, Material, StockItem
from backend.services.commercial_ai_guard import (
    evaluate_commercial_ai_access,
    async_evaluate_commercial_ai_access,
)
from backend.services.ai_quota_service import (
    AIQuotaService,
    AIQuotaExhaustedError,
    IdempotencyConflictError,
    ScopeMismatchError,
)
from backend.models.ai_accounting import ReservationStatus

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/ai", tags=["AI Analytics"])


def ensure_super_admin(user: models.User):
    if user.role != Role.SUPER_ADMIN.value:
        raise HTTPException(status_code=403, detail="Not authorized")


@router.get("/stats")
async def get_ai_stats(
    period: str = "24h",
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Get generic health stats for AI services.
    Phase 1: Visibility First.
    """
    ensure_super_admin(current_user)

    # Calculate time range
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if period == "24h":
        start_time = now - timedelta(hours=24)
    elif period == "7d":
        start_time = now - timedelta(days=7)
    elif period == "30d":
        start_time = now - timedelta(days=30)
    else:
        start_time = now - timedelta(hours=24)  # Default

    # Base Queries using SQLAlchemy 2.0 select and async execution
    total_requests = (await db.execute(
        select(func.count(models.AILog.id)).filter(models.AILog.timestamp >= start_time)
    )).scalar() or 0

    # Success Rate (None when 0 requests — never fabricate 100%)
    success_count = (await db.execute(
        select(func.count(models.AILog.id)).filter(
            models.AILog.timestamp >= start_time,
            models.AILog.status == "SUCCESS"
        )
    )).scalar() or 0
    success_rate = round(success_count / total_requests * 100, 1) if total_requests > 0 else None

    # Avg Latency (None when unavailable — never fabricate 0)
    avg_latency = (await db.execute(
        select(func.avg(models.AILog.execution_time_ms)).filter(models.AILog.timestamp >= start_time)
    )).scalar()
    avg_latency_ms = int(avg_latency) if avg_latency is not None else None

    # Token Usage (distinguish 0 from unavailable None)
    token_row = (await db.execute(
        select(
            func.count(models.AILog.tokens_in).label("known_in_count"),
            func.count(models.AILog.tokens_out).label("known_out_count"),
            func.sum(models.AILog.tokens_in).label("sum_in"),
            func.sum(models.AILog.tokens_out).label("sum_out"),
        ).filter(models.AILog.timestamp >= start_time)
    )).first()
    if token_row and ((token_row.known_in_count or 0) > 0 or (token_row.known_out_count or 0) > 0):
        total_tokens = int(token_row.sum_in or 0) + int(token_row.sum_out or 0)
    else:
        total_tokens = None

    return success_response(data={
        "period": period,
        "total_requests": total_requests,
        "success_rate": success_rate,
        "avg_latency_ms": avg_latency_ms,
        "total_tokens": total_tokens,
    })


@router.get("/intents")
async def get_intent_analytics(
    db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.AI_CHAT))
):
    """
    Group performance by Intent/Tool.
    Phase 1: Identify bottlenecks.
    """
    ensure_super_admin(current_user)

    # Group by tool/intent using safe aggregation and async execute
    stmt = (
        select(
            models.AILog.tool,
            func.count(models.AILog.id).label("count"),
            func.avg(models.AILog.execution_time_ms).label("avg_latency"),
            func.sum(case((models.AILog.status != "SUCCESS", 1), else_=0)).label("failure_count"),
        )
        .group_by(models.AILog.tool)
        .order_by(desc("count"))
        .limit(10)
    )
    result = await db.execute(stmt)
    stats = result.all()

    result_data = []
    for tool, count, latency, failures in stats:
        tool_name = tool if tool else "chat_unknown"
        fail_count = failures if failures else 0
        fail_rate = (fail_count / count * 100) if count > 0 else None

        result_data.append(
            {
                "intent": tool_name,
                "usage": count,
                "avg_latency": int(latency) if latency is not None else None,
                "failure_rate": round(fail_rate, 1) if fail_rate is not None else None,
            }
        )

    return success_response(data=result_data)


@router.get("/failures")
async def get_failure_analytics(
    db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.AI_CHAT))
):
    """
    Phase 2: Failure Analysis Engine.
    Aggregates errors by type and tool.
    """
    ensure_super_admin(current_user)

    # 1. Breakdown by Error Type
    stmt_error = (
        select(models.AILog.error_type, func.count(models.AILog.id).label("count"))
        .filter(models.AILog.status != "SUCCESS", models.AILog.error_type.isnot(None))
        .group_by(models.AILog.error_type)
    )
    res_error = await db.execute(stmt_error)
    error_stats = res_error.all()

    # 2. Breakdown by Tool (where status=FAILURE)
    stmt_tool = (
        select(models.AILog.tool, func.count(models.AILog.id).label("count"))
        .filter(models.AILog.status != "SUCCESS")
        .group_by(models.AILog.tool)
        .order_by(desc("count"))
        .limit(5)
    )
    res_tool = await db.execute(stmt_tool)
    tool_failures = res_tool.all()

    return success_response(data={
        "by_type": [{"type": e[0] or "unknown", "count": e[1]} for e in error_stats],
        "by_tool": [{"tool": t[0] or "chat", "count": t[1]} for t in tool_failures],
    })


@router.get("/heatmap")
async def get_confidence_heatmap(
    db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.AI_CHAT))
):
    """
    Phase 2: Confidence Heatmap.
    Returns matrix of Intent vs Confidence Range.
    Ranges: Low (0-0.4), Medium (0.4-0.7), High (0.7-1.0)
    """
    ensure_super_admin(current_user)

    stmt = (
        select(models.AILog.tool, models.AILog.confidence)
        .filter(models.AILog.tool.isnot(None))
        .limit(1000)
    )
    result = await db.execute(stmt)
    results = result.all()

    heatmap = {}  # { intent: { low: 0, medium: 0, high: 0, unknown: 0 } }

    for row in results:
        intent = row.tool
        if intent not in heatmap:
            heatmap[intent] = {"low": 0, "medium": 0, "high": 0, "unknown": 0}

        if row.confidence is None:
            heatmap[intent]["unknown"] += 1
            continue

        conf = float(row.confidence)
        if conf < 0.4:
            heatmap[intent]["low"] += 1
        elif conf < 0.7:
            heatmap[intent]["medium"] += 1
        else:
            heatmap[intent]["high"] += 1

    # Format for Frontend: [{intent, low, medium, high, unknown}]
    formatted = []
    for k, v in heatmap.items():
        if v["low"] + v["medium"] + v["high"] + v["unknown"] > 0:
            formatted.append(
                {
                    "intent": k,
                    "low": v["low"],
                    "medium": v["medium"],
                    "high": v["high"],
                    "unknown": v["unknown"],
                }
            )

    return success_response(data=formatted)


@router.get("/costs")
async def get_cost_analytics(
    period: str = "30d",
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Phase 3: Cost & ROI Intelligence.
    Tracks Token Usage, Estimated Cost, and "Saved Time" ROI.
    """
    ensure_super_admin(current_user)

    # Calculate time range
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if period == "24h":
        start_time = now - timedelta(hours=24)
    elif period == "7d":
        start_time = now - timedelta(days=7)
    elif period == "30d":
        start_time = now - timedelta(days=30)
    else:
        start_time = now - timedelta(days=30)

    # 1. Total Usage & Cost
    INPUT_COST_PER_1M = 0.50
    OUTPUT_COST_PER_1M = 1.50

    stmt_usage = (
        select(
            func.sum(models.AILog.tokens_in).label("total_in"),
            func.sum(models.AILog.tokens_out).label("total_out"),
            func.count(models.AILog.tokens_in).label("known_in_count"),
            func.count(models.AILog.tokens_out).label("known_out_count"),
            func.sum(models.AILog.cost).label("recorded_cost"),
            func.count(models.AILog.cost).label("known_cost_count"),
            func.count(models.AILog.id).label("total_reqs"),
        )
        .filter(models.AILog.timestamp >= start_time)
    )
    result_usage = await db.execute(stmt_usage)
    usage_stats = result_usage.first()

    has_tokens = bool(
        usage_stats
        and ((usage_stats.known_in_count or 0) > 0 or (usage_stats.known_out_count or 0) > 0)
    )
    total_in = int(usage_stats.total_in or 0) if has_tokens else None
    total_out = int(usage_stats.total_out or 0) if has_tokens else None
    total_tokens = (total_in + total_out) if (total_in is not None and total_out is not None) else None

    if usage_stats and (usage_stats.known_cost_count or 0) > 0 and usage_stats.recorded_cost is not None:
        estimated_cost: Optional[float] = round(float(usage_stats.recorded_cost), 4)
    elif has_tokens:
        estimated_cost = round(
            (((total_in or 0) / 1_000_000) * INPUT_COST_PER_1M)
            + (((total_out or 0) / 1_000_000) * OUTPUT_COST_PER_1M),
            4,
        )
    else:
        estimated_cost = None

    # 2. ROI Calculation (Time Saved)
    roi_map = {
        "appointment_booking": 3,
        "smart_book_appointment": 3,
        "create_appointment": 3,
        "create_patient": 5,
        "patient_registration": 5,
        "get_patients_with_balance": 2,
        "finance_query": 2,
    }

    # Get tool usage counts
    stmt_counts = (
        select(models.AILog.tool, func.count(models.AILog.id))
        .filter(models.AILog.timestamp >= start_time, models.AILog.status == "SUCCESS")
        .group_by(models.AILog.tool)
    )
    result_counts = await db.execute(stmt_counts)
    tool_counts = result_counts.all()

    minutes_saved = 0
    for tool, count in tool_counts:
        minutes_saved += roi_map.get(tool, 1) * count  # Default 1 min

    hours_saved = round(minutes_saved / 60, 1)
    money_saved_usd = round(hours_saved * 15, 2)  # Assuming $15/hr labor cost

    return success_response(data={
        "period": period,
        "total_tokens": total_tokens,
        "estimated_cost_usd": estimated_cost,
        "roi": {
            "hours_saved": hours_saved,
            "money_saved_usd": money_saved_usd,
            "net_benefit_usd": (
                round(money_saved_usd - estimated_cost, 2)
                if estimated_cost is not None
                else None
            ),
        },
    })


@router.get("/suggestions")
async def get_ai_suggestions(
    db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.AI_CHAT))
):
    """
    Phase 4: AI Improvement Suggestions Engine.
    Analyzes historical data to suggest optimizations.
    """
    ensure_super_admin(current_user)

    ai_learning_service = get_ai_learning_service(db)
    suggestions = await ai_learning_service.generate_suggestions(days=30)

    return success_response(data=suggestions)


@router.get("/governance")
async def get_ai_governance(
    db: AsyncSession = Depends(get_async_db), current_user: models.User = Depends(require_permission(Permission.AI_CHAT))
):
    """
    Phase 5: AI Governance & Safety.
    Returns current safety settings.
    """
    ensure_super_admin(current_user)

    defaults = {
        "ai_max_daily_cost": "5.00",
        "ai_sensitive_masking": "true",
        "ai_require_human_review": "false",
        "ai_auto_block_failure": "true",
    }

    settings = {}
    for key, default_val in defaults.items():
        stmt = select(models.SystemSetting).filter(models.SystemSetting.key == key)
        result = await db.execute(stmt)
        setting = result.scalars().first()
        settings[key] = setting.value if setting else default_val

    return success_response(data=settings)


@router.post("/governance")
async def update_ai_governance(
    settings: dict,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Phase 5: Update AI Safety Policies.
    """
    ensure_super_admin(current_user)

    allowed_keys = [
        "ai_max_daily_cost",
        "ai_sensitive_masking",
        "ai_require_human_review",
        "ai_auto_block_failure",
    ]

    updated = {}
    for key, value in settings.items():
        if key in allowed_keys:
            # Check if exists
            stmt = select(models.SystemSetting).filter(models.SystemSetting.key == key)
            result = await db.execute(stmt)
            setting = result.scalars().first()
            if setting:
                setting.value = str(value)
            else:
                new_setting = models.SystemSetting(
                    key=key, value=str(value), description="AI Governance Setting"
                )
                db.add(new_setting)
            updated[key] = str(value)

    await db.commit()
    return success_response(data={"status": "success", "updated": updated})


@router.get("/logs")
async def get_ai_logs(
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    trace_id: Optional[str] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Detailed Log Explorer.
    """
    ensure_super_admin(current_user)

    query_stmt = select(models.AILog)

    if trace_id:
        query_stmt = query_stmt.filter(models.AILog.trace_id.ilike(f"%{trace_id}%"))
    if status:
        query_stmt = query_stmt.filter(models.AILog.status == status)

    # Get count
    count_stmt = select(func.count()).select_from(query_stmt.subquery())
    total = (await db.execute(count_stmt)).scalar() or 0

    stmt = (
        query_stmt.order_by(desc(models.AILog.timestamp))
        .offset((page - 1) * limit)
        .limit(limit)
    )
    result = await db.execute(stmt)
    logs = result.scalars().all()

    return success_response(data={
        "data": [
            {
                "id": log.id,
                "trace_id": log.trace_id,
                "timestamp": log.timestamp,
                "user_id": log.user_id,
                "tenant_id": log.tenant_id,
                "tool": log.tool,
                "model": log.model,
                "status": log.status,
                "latency": log.execution_time_ms,
                "tokens": (
                    (log.tokens_in or 0) + (log.tokens_out or 0)
                    if (log.tokens_in is not None or log.tokens_out is not None)
                    else None
                ),
                "tokens_in": log.tokens_in,
                "tokens_out": log.tokens_out,
                "confidence": log.confidence,
                "error": log.error_type,
                "content_redacted": True,
            }
            for log in logs
        ],
        "total": total,
        "page": page,
        "limit": limit,
    })


@router.get("/logs/{log_id}")
async def get_log_details(
    log_id: int,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(require_permission(Permission.AI_CHAT)),
):
    """
    Deep dive into a specific log entry (bounded safe diagnostic metadata only;
    historic plaintext/content/raw-trace fields are never echoed).
    """
    ensure_super_admin(current_user)

    stmt = select(models.AILog).filter(models.AILog.id == log_id)
    result = await db.execute(stmt)
    log = result.scalars().first()
    if not log:
        raise HTTPException(status_code=404, detail="Log not found")

    return success_response(data={
        "id": log.id,
        "trace_id": log.trace_id,
        "timestamp": log.timestamp,
        "tenant_id": log.tenant_id,
        "user_id": log.user_id,
        "tool": log.tool,
        "model": log.model,
        "status": log.status,
        "error_type": log.error_type,
        "execution_time_ms": log.execution_time_ms,
        "tokens_in": log.tokens_in,
        "tokens_out": log.tokens_out,
        "cost": float(log.cost) if log.cost is not None else None,
        "confidence": log.confidence,
        "policy_check": log.policy_check,
        "scribe_mode": log.scribe_mode,
        "content_redacted": True,
    })


# --- Phase 2: Strategic Intelligence ---
from backend.services.ai_service import AIService
from pydantic import BaseModel


class ClinicStats(BaseModel):
    revenue: float
    breakdown: dict
    total_costs: float
    net_profit: float
    margin_percent: float


async def get_detailed_analytics(db: AsyncSession, tenant_id: int, days: int = 30) -> str:
    """Fetch deep KPIs: Margins, High-Cost procedures, and Efficiency."""
    start_date = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    cost_engine = CostEngine(db, tenant_id)

    # 1. Top Procedures by Volume and Net Profitability
    try:
        # Check if is_deleted exists on Treatment
        has_deleted_col = hasattr(models.Treatment, "is_deleted")

        top_procs_query = select(
            models.Treatment.procedure,
            func.count(models.Treatment.id).label("proc_count"),
            func.sum(
                models.Treatment.cost - func.coalesce(models.Treatment.discount, 0)
            ).label("total_revenue"),
        ).filter(
            models.Treatment.date >= start_date, models.Treatment.tenant_id == tenant_id
        )

        if has_deleted_col:
            top_procs_query = top_procs_query.filter(
                models.Treatment.is_deleted == False  # noqa: E712
            )

        stmt = top_procs_query.group_by(models.Treatment.procedure).order_by(desc("proc_count")).limit(5)
        result = await db.execute(stmt)
        top_procs = result.all()

        proc_details = []
        for p in top_procs:
            if not p.procedure:
                continue

            # Find base procedure ID to calculate margin (tenant or global)
            proc_stmt = (
                select(models.Procedure)
                .filter(
                    models.Procedure.name == p.procedure,
                    or_(
                        models.Procedure.tenant_id == tenant_id,
                        models.Procedure.tenant_id.is_(None),
                    ),
                )
                .order_by(models.Procedure.tenant_id.desc().nullslast())
            )
            proc_res = await db.execute(proc_stmt)
            proc_obj = proc_res.scalars().first()

            theoretical_margin = None
            if proc_obj:
                try:
                    analysis = await cost_engine.calculate_procedure_cost(proc_obj.id)
                    theoretical_margin = analysis.get("margin_percentage")
                except Exception:
                    pass

            proc_details.append(
                {
                    "name": p.procedure,
                    "volume": p.proc_count,
                    "revenue": p.total_revenue,
                    "theoretical_margin": theoretical_margin,
                }
            )
    except Exception as e:
        logger.error("Error fetching top procedures (%s)", type(e).__name__)
        proc_details = []

    # 2. Lab Usage vs Revenue
    lab_by_doctor = []
    try:
        stmt = (
            select(
                models.User.username, func.sum(models.LabOrder.cost).label("lab_total")
            )
            .join(models.LabOrder, models.LabOrder.doctor_id == models.User.id)
            .filter(
                models.LabOrder.order_date >= start_date,
                models.LabOrder.tenant_id == tenant_id,
                or_(
                    models.LabOrder.status.is_(None),
                    models.LabOrder.status != "cancelled",
                ),
            )
            .group_by(models.User.username)
        )
        res = await db.execute(stmt)
        lab_by_doctor = res.all()
    except Exception as e:
        logger.error("Error fetching lab usage (%s)", type(e).__name__)
        lab_by_doctor = []

    # 3. Low Stock Alerts for Critical Materials (aggregated total stock, not per-row)
    try:
        total_qty_expr = func.coalesce(func.sum(StockItem.quantity), 0)
        stmt = (
            select(Material.name)
            .outerjoin(
                Batch,
                and_(
                    Batch.material_id == Material.id,
                    Batch.tenant_id == tenant_id,
                ),
            )
            .outerjoin(
                StockItem,
                and_(
                    StockItem.batch_id == Batch.id,
                    StockItem.tenant_id == tenant_id,
                ),
            )
            .filter(
                Material.tenant_id == tenant_id,
                Material.is_deleted == False,  # noqa: E712
            )
            .group_by(Material.id, Material.name, Material.alert_threshold)
            .having(total_qty_expr <= func.coalesce(Material.alert_threshold, 0))
            .order_by(total_qty_expr.asc())
            .limit(5)
        )
        res = await db.execute(stmt)
        low_stock = res.all()
    except Exception:
        low_stock = []

    # BUILD STRING
    details = "\n\n### DEEP KPI ANALYSIS (STRICT DATA):\n"

    if proc_details:
        details += "**Procedure Performance & Theoretical Margins:**\n"
        for d in proc_details:
            rev_val = d.get("revenue", 0.0) or 0.0
            margin_val = d.get("theoretical_margin")
            margin_str = "N/A" if margin_val is None else f"{margin_val}%"
            details += f"- {d['name']}: {d['volume']} sess, {rev_val:,.0f} EGP Rev, Avg Margin: {margin_str}\n"

    if lab_by_doctor:
        details += "\n**Lab Spend by Doctor:**\n"
        for item in lab_by_doctor:
            try:
                doc_name = getattr(item, "username", "Unknown Doctor")
                val = getattr(item, "lab_total", 0.0) or 0.0
                details += f"- {doc_name}: {val:,.0f} EGP\n"
            except Exception as e_inner:
                logger.warning(f"Skipping doctor row: {e_inner}")

    if low_stock:
        details += "\n**Critical Supply Monitoring:**\n"
        details += f"- Monitoring: {', '.join([m.name for m in low_stock])}\n"

    return details


@router.post("/analyze-clinic")
async def analyze_clinic(
    stats: ClinicStats,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: models.User = Depends(
        require_all_permissions(Permission.AI_CHAT, Permission.REPORT_READ)
    ),
):
    """
    Generate AI insights based on financial stats.
    Enforces AI_CHAT and REPORT_READ, then evaluates commercial AI access and reserves quota
    BEFORE collecting protected data.
    """
    # 1. Commercial AI access evaluation (including emergency restrictions)
    denial = await async_evaluate_commercial_ai_access(current_user.tenant, db=db)
    if denial:
        err_code, err_msg = denial
        raise HTTPException(
            status_code=403,
            detail=err_code,
        )

    # 2. PR-07 Atomic Quota Reservation
    idempotency_key = request.headers.get("X-Idempotency-Key") if request else None
    try:
        reservation = await AIQuotaService.async_reserve_quota(
            bind=db,
            tenant_id=current_user.tenant_id,
            user_id=current_user.id,
            operation="analyze_clinic",
            payload=stats.dict(),
            idempotency_key=idempotency_key,
        )
    except AIQuotaExhaustedError:
        raise HTTPException(
            status_code=403,
            detail="limit_exceeded",
        )
    except (IdempotencyConflictError, ScopeMismatchError) as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )

    if getattr(reservation, "is_replay", False):
        if reservation.status == ReservationStatus.RELEASED.value:
            raise HTTPException(status_code=409, detail=reservation.error_reason or "request_released")
        if reservation.status != ReservationStatus.CONSUMED.value:
            raise HTTPException(status_code=409, detail="request_pending")
        cached_insights = AIQuotaService.cached_analysis(reservation)
        if not cached_insights:
            raise HTTPException(status_code=409, detail="result_unavailable")
        return success_response(data={"insights": cached_insights})

    service = AIService(db, current_user)

    # 3. Enrich with deep KPIs (Protected aggregation occurs ONLY after commercial admission)
    try:
        detailed_context = await get_detailed_analytics(db, current_user.tenant_id)
    except Exception as e:
        logger.error("Failed to get detailed context (%s)", type(e).__name__)
        detailed_context = ""

    # Safeguard stats
    rev = stats.revenue or 0.0
    exp = stats.breakdown.get("expenses", 0) or 0.0
    lab = stats.breakdown.get("lab_costs", 0) or 0.0
    mat = stats.breakdown.get("material_costs", 0) or 0.0
    profit = stats.net_profit or 0.0
    margin = stats.margin_percent or 0.0

    prompt = f"""
    Act as a senior CLINIC STRATEGIST & CFO. Analyze the following data for the last 30 days:

    [TOP LEVEL STATS]
    - Revenue: {rev:,.0f} EGP
    - Expenses (Rent/Staff): {exp:,.0f} EGP
    - Lab Fees: {lab:,.0f} EGP
    - Material Usage (COGS, analytical only — not added to Expenses): {mat:,.0f} EGP
    - Net Profit: {profit:,.0f} EGP (Global Margin: {margin}%)

    {detailed_context}

    Your goal is to increase NET PROFIT by at least 15%.
    Be direct, pragmatic, and harsh if numbers look bad.

    REQUIRED OUTPUT STRUCTURE:
    1. **Strategic Flaw**: One major problem detected in the numbers.
    2. **High-Value Target**: Which procedure/doctor to push based on margins?
    3. **Cost Leak**: Where is money being wasted (Lab vs Material vs OpEx)?
    4. **Immediate Action**: One thing to do tomorrow.

    Format as a clean Markdown. Language: Arabic.
    """

    response = await service.analyze_direct(prompt, reservation_id=reservation.reservation_id)
    if not response.success:
        raise HTTPException(
            status_code=500,
            detail=response.error or response.message,
        )

    await AIQuotaService.async_finalize_reservation(
        bind=db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        reservation_id=reservation.reservation_id,
        status=ReservationStatus.CONSUMED,
        reconciliation_notes=json.dumps({"kind": "analysis_result_v1", "message": response.message}, ensure_ascii=False),
    )

    return success_response(data={"insights": response.message})
