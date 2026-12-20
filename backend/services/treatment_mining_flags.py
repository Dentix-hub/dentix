"""Feature flag constant and registration helper for Phase 2 Treatment Mining V1."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

FEATURE_FLAG_TREATMENT_MINING = "treatment_mining"

TREATMENT_MINING_FLAG_DESCRIPTION = (
    "Enables parked-revenue engine (Treatment Mining V1) recovery candidates, outreach tracking, and dashboard summary"
)


async def ensure_treatment_mining_flag_registered(db: AsyncSession) -> None:
    """Ensure the treatment_mining feature flag exists globally, disabled by default."""
    stmt = select(models.FeatureFlag).where(
        models.FeatureFlag.key == FEATURE_FLAG_TREATMENT_MINING
    )
    flag = (await db.execute(stmt)).scalar_one_or_none()
    if not flag:
        db.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_TREATMENT_MINING,
                description=TREATMENT_MINING_FLAG_DESCRIPTION,
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
        await db.flush()
