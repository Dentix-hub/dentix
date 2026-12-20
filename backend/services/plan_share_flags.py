"""Feature flag constant and registration helper for Phase 4B Plan Share Links."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

FEATURE_FLAG_PLAN_SHARE_LINKS = "plan_share_links"

PLAN_SHARE_FLAG_DESCRIPTION = (
    "Enables Phase 4B shareable read-only treatment-plan links with HMAC IP audit and preliminary approval (requires privacy review before wide rollout)"
)


async def ensure_plan_share_flag_registered(db: AsyncSession) -> None:
    """Ensure the plan_share_links feature flag exists globally, disabled by default."""
    stmt = select(models.FeatureFlag).where(
        models.FeatureFlag.key == FEATURE_FLAG_PLAN_SHARE_LINKS
    )
    flag = (await db.execute(stmt)).scalar_one_or_none()
    if not flag:
        db.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_PLAN_SHARE_LINKS,
                description=PLAN_SHARE_FLAG_DESCRIPTION,
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
        await db.flush()
