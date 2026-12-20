"""Feature flag constant and registration helper for Phase 4A Installments."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

FEATURE_FLAG_INSTALLMENTS = "installments"

INSTALLMENTS_FLAG_DESCRIPTION = (
    "Enables Phase 4A installment schedules, payment allocations, and due/overdue reminders (no new money path)"
)


async def ensure_installments_flag_registered(db: AsyncSession) -> None:
    """Ensure the installments feature flag exists globally, disabled by default."""
    stmt = select(models.FeatureFlag).where(
        models.FeatureFlag.key == FEATURE_FLAG_INSTALLMENTS
    )
    flag = (await db.execute(stmt)).scalar_one_or_none()
    if not flag:
        db.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_INSTALLMENTS,
                description=INSTALLMENTS_FLAG_DESCRIPTION,
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
        await db.flush()
