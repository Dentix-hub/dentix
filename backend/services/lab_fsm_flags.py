"""Feature flag constants and registration helper for Phase 1A Lab FSM."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

FEATURE_FLAG_LAB_FSM_AUDIT = "lab_fsm_audit"
FEATURE_FLAG_LAB_FSM_ENFORCE = "lab_fsm_enforce"
FEATURE_FLAG_LAB_LATE_BADGE = "lab_late_badge"

LAB_FSM_FLAGS = (
    FEATURE_FLAG_LAB_FSM_AUDIT,
    FEATURE_FLAG_LAB_FSM_ENFORCE,
    FEATURE_FLAG_LAB_LATE_BADGE,
)

LAB_FSM_FLAG_DESCRIPTIONS = {
    FEATURE_FLAG_LAB_FSM_AUDIT: (
        "Enables lab order state-transition auditing (warn_only mode unless enforce is also enabled)"
    ),
    FEATURE_FLAG_LAB_FSM_ENFORCE: (
        "Enforces valid lab order state transitions (implies auditing; rejects illegal transitions with HTTP 422)"
    ),
    FEATURE_FLAG_LAB_LATE_BADGE: (
        "Shows an informational badge on upcoming 24-hour appointments for patients with lab work still pending or in progress"
    ),
}


async def ensure_lab_fsm_flags_registered(db: AsyncSession) -> None:
    """Ensure Phase 1A lab FSM feature flags exist globally, disabled by default."""
    inserted = False
    for key in LAB_FSM_FLAGS:
        stmt = select(models.FeatureFlag).where(models.FeatureFlag.key == key)
        flag = (await db.execute(stmt)).scalar_one_or_none()
        if not flag:
            db.add(
                models.FeatureFlag(
                    key=key,
                    description=LAB_FSM_FLAG_DESCRIPTIONS[key],
                    is_global_enabled=False,
                    rollout_percentage=0,
                )
            )
            inserted = True
    if inserted:
        await db.flush()
