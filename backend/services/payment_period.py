"""Serialize new patient receipts against clinic-local accounting closure."""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import CommissionPeriodLock
from backend.services.tenant_time_service import get_tenant_timezone
from backend.utils.tenant_time import tenant_local_date


async def lock_payment_period(
    db: AsyncSession, tenant_id: int, month: str, *, closing: bool
) -> None:
    # A row lock cannot cover a month whose first close has not yet been inserted.
    if db.get_bind().dialect.name == "postgresql":
        statement = (
            "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"
            if closing
            else "SELECT pg_advisory_xact_lock_shared(hashtextextended(:key, 0))"
        )
        await db.execute(
            text(statement), {"key": f"payment-period:{tenant_id}:{month}"}
        )


async def require_open_payment_period(
    db: AsyncSession, tenant_id: int, instant: datetime
) -> None:
    zone = await get_tenant_timezone(db, tenant_id)
    month = tenant_local_date(zone, now_utc=instant).strftime("%Y-%m")
    await lock_payment_period(db, tenant_id, month, closing=False)
    closed = await db.scalar(
        select(CommissionPeriodLock.is_closed).where(
            CommissionPeriodLock.tenant_id == tenant_id,
            CommissionPeriodLock.period_month == month,
        )
    )
    if closed:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "payment_period_closed",
                "period_month": month,
                "message": "Payment date falls in a closed period. Choose a date in an open period.",
            },
        )
