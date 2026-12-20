"""Feature flag constant and registration helper for Phase 1B Medical Alerts."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

FEATURE_FLAG_MEDICAL_ALERT_CONFIRM = "medical_alert_confirm"

MEDICAL_ALERT_CONFIRM_FLAG_DESCRIPTION = (
    "Enables Phase 1B medical alert safety rules, confirmation modal, and audit trail (requires dentist review before enabling)"
)


async def ensure_medical_alert_flag_registered(db: AsyncSession) -> None:
    """Ensure the medical_alert_confirm feature flag exists globally, disabled by default."""
    stmt = select(models.FeatureFlag).where(
        models.FeatureFlag.key == FEATURE_FLAG_MEDICAL_ALERT_CONFIRM
    )
    flag = (await db.execute(stmt)).scalar_one_or_none()
    if not flag:
        db.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_MEDICAL_ALERT_CONFIRM,
                description=MEDICAL_ALERT_CONFIRM_FLAG_DESCRIPTION,
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
        await db.flush()
