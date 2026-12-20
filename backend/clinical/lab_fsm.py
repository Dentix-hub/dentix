"""LabOrder finite state machine (Phase 1A PR-B).

Pure validation/normalization helpers plus one shared async write path used by
the laboratories router, LabService, and import_service.
"""

from __future__ import annotations

import logging
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.services.feature_service import FeatureFlagService
from backend.services.lab_fsm_flags import (
    FEATURE_FLAG_LAB_FSM_AUDIT,
    FEATURE_FLAG_LAB_FSM_ENFORCE,
)
from backend.utils.tenant_time import utc_now_naive

logger = logging.getLogger(__name__)

LabFsmMode = Literal["off", "warn_only", "enforce"]

CANONICAL_LAB_STATES = (
    "pending",
    "in_progress",
    "try_in",
    "completed",
    "delivered",
    "cancelled",
)

LEGACY_STATUS_ALIASES = {
    "sent": "in_progress",
    "sent_to_lab": "in_progress",
    "ready": "completed",
    "received": "completed",
}

LAB_FSM_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "pending": ("in_progress", "completed", "cancelled"),
    "in_progress": ("try_in", "completed", "cancelled"),
    "try_in": ("in_progress", "completed", "cancelled"),
    "completed": ("delivered", "in_progress", "cancelled"),
    "delivered": (),
    "cancelled": (),
}

_STATE_LABELS_AR = {
    "pending": "قيد الانتظار",
    "in_progress": "قيد التنفيذ",
    "try_in": "بروفة",
    "completed": "مكتمل",
    "delivered": "تم التسليم",
    "cancelled": "ملغي",
}


class LabFsmViolationError(ValueError):
    """Raised in enforce mode when a LabOrder transition violates FSM rules."""

    def __init__(
        self,
        from_state: str,
        to_state: str,
        violations: list[str],
    ) -> None:
        self.from_state = from_state
        self.to_state = to_state
        self.violations = list(violations)

        if any(v.startswith("reason_required:") for v in self.violations):
            self.message_ar = "يجب كتابة سبب واضح لإرجاع الشغل للمعمل أو طلب التعديل."
            self.message_en = (
                f"A reason is required for transition '{from_state}' -> '{to_state}'."
            )
        elif any(v.startswith("terminal_state:") for v in self.violations):
            from_ar = _STATE_LABELS_AR.get(from_state, from_state)
            self.message_ar = f"لا يمكن تغيير حالة طلب معمل نهائية ({from_ar})."
            self.message_en = (
                f"Cannot transition from terminal lab order state '{from_state}' to '{to_state}'."
            )
        else:
            from_ar = _STATE_LABELS_AR.get(from_state, from_state)
            to_ar = _STATE_LABELS_AR.get(to_state, to_state)
            self.message_ar = f"انتقال حالة طلب المعمل غير مسموح من '{from_ar}' إلى '{to_ar}'."
            self.message_en = (
                f"Illegal lab order status transition from '{from_state}' to '{to_state}'."
            )

        self.detail = f"{self.message_ar} ({self.message_en})"
        super().__init__(self.detail)


def normalize_status(value: str | None) -> str:
    """Normalize legacy aliases, casing, spaces, and dashes to the 6 canonical states."""
    if value is None:
        return "pending"
    normalized = "_".join(str(value).strip().lower().replace("-", "_").split())
    if not normalized:
        return "pending"
    canonical = LEGACY_STATUS_ALIASES.get(normalized, normalized)
    if canonical not in CANONICAL_LAB_STATES:
        raise ValueError(f"Invalid lab order status: '{value}'")
    return canonical


def allowed_next_states(from_state: str | None) -> list[str]:
    """Return allowed canonical target states from ``from_state``."""
    return list(LAB_FSM_TRANSITIONS[normalize_status(from_state)])


def safe_normalize_status(value: str | None) -> str | None:
    """Normalize a stored status, returning ``None`` with a warning if unrecognized."""
    try:
        return normalize_status(value)
    except ValueError:
        logger.warning(
            "Encountered unrecognized LabOrder status %r; treating as non-canonical",
            value,
        )
        return None


def safe_allowed_next_states(from_state: str | None) -> list[str] | None:
    """Return allowed next states for a stored status, or ``None`` if unrecognized."""
    canonical = safe_normalize_status(from_state)
    if canonical is None:
        return None
    return list(LAB_FSM_TRANSITIONS[canonical])


def validate_transition(
    from_state: str | None,
    to_state: str | None,
    reason: str | None = None,
    is_revision: bool = False,
) -> list[str]:
    """Validate a transition and return violation codes (empty list means legal)."""
    src = normalize_status(from_state)
    dst = normalize_status(to_state)
    if src == dst:
        return []

    violations: list[str] = []
    if dst not in LAB_FSM_TRANSITIONS[src]:
        if src in {"delivered", "cancelled"}:
            violations.append(f"terminal_state:{src}->{dst}")
        else:
            violations.append(f"illegal_transition:{src}->{dst}")
        return violations

    trimmed_reason = (reason or "").strip()
    if src == "completed" and dst == "in_progress" and not trimmed_reason:
        violations.append("reason_required:completed->in_progress")
    elif (
        src == "try_in"
        and dst == "in_progress"
        and is_revision
        and not trimmed_reason
    ):
        violations.append("reason_required:try_in->in_progress")

    return violations


async def resolve_lab_fsm_mode(
    db: AsyncSession,
    tenant_id: int | None,
) -> LabFsmMode:
    """Resolve the per-tenant Lab FSM rollout mode from boolean feature flags."""
    if tenant_id is None or not isinstance(db, AsyncSession):
        return "off"
    if await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_LAB_FSM_ENFORCE, tenant_id
    ):
        return "enforce"
    if await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_LAB_FSM_AUDIT, tenant_id
    ):
        return "warn_only"
    return "off"


async def apply_status_change(
    db: AsyncSession,
    order: models.LabOrder,
    to_state: str,
    *,
    user: models.User | int | None = None,
    reason: str | None = None,
    is_revision: bool = False,
    source: str = "service",
    mode: LabFsmMode = "off",
) -> models.StateTransitionAudit | None:
    """Apply a LabOrder status change inside the caller's transaction (never commits)."""
    if mode == "off":
        if to_state in {"completed", "delivered"} and order.status != to_state:
            if order.received_date is None:
                order.received_date = utc_now_naive()
        order.status = to_state
        return None

    raw_from = safe_normalize_status(order.status)
    canonical_to = normalize_status(to_state)
    if raw_from is None:
        raw_label = (str(order.status or "").strip() or "unknown")[:50]
        from_state = raw_label
        violations = [f"unknown_source_state:{raw_label}->{canonical_to}"]
    else:
        from_state = raw_from
        if canonical_to == from_state:
            return None

        violations = validate_transition(
            from_state,
            canonical_to,
            reason=reason,
            is_revision=is_revision,
        )
    if violations and mode == "enforce":
        raise LabFsmViolationError(from_state, canonical_to, violations)

    is_return_from_completed = (
        from_state == "completed" and canonical_to == "in_progress"
    )
    is_try_in_revision = (
        from_state == "try_in"
        and canonical_to == "in_progress"
        and bool(is_revision)
    )
    effective_is_revision = is_return_from_completed or is_try_in_revision

    audit_meta: dict[str, object] = {
        "fsm_violation": bool(violations),
        "is_revision": effective_is_revision,
    }
    if violations:
        audit_meta["violations"] = violations

    if is_return_from_completed:
        audit_meta["previous_received_date"] = (
            order.received_date.isoformat()
            if order.received_date is not None
            else None
        )
        order.received_date = None
        order.revision_count = int(order.revision_count or 0) + 1
    elif is_try_in_revision:
        order.revision_count = int(order.revision_count or 0) + 1

    # Amendment A2: keep today's received_date behavior in warn_only mode,
    # even for transitions flagged as illegal (e.g. direct jump to delivered).
    if mode == "warn_only":
        if canonical_to in {"completed", "delivered"} and order.received_date is None:
            order.received_date = utc_now_naive()
    elif canonical_to == "completed" and order.received_date is None:
        order.received_date = utc_now_naive()

    order.status = canonical_to
    actor_id = getattr(user, "id", user)
    trimmed_reason = (reason or "").strip() or None

    audit_row = models.StateTransitionAudit(
        tenant_id=order.tenant_id,
        entity_type="LAB_ORDER",
        entity_id=order.id,
        from_state=from_state,
        to_state=canonical_to,
        triggered_by_user_id=actor_id,
        source=source,
        reason=trimmed_reason,
        transition_metadata=audit_meta,
    )
    db.add(audit_row)
    return audit_row


async def record_initial_status(
    db: AsyncSession,
    order: models.LabOrder,
    *,
    user: models.User | int | None = None,
    source: str = "service",
    mode: LabFsmMode = "off",
) -> models.StateTransitionAudit | None:
    """Audit initial LabOrder creation (NULL -> canonical status) when mode != off.

    Caller must have already flushed ``order`` so ``order.id`` is populated.
    """
    if mode == "off":
        return None

    canonical = safe_normalize_status(order.status)
    if canonical is None:
        if mode == "enforce":
            canonical = normalize_status(order.status)
        audit_to = (str(order.status or "").strip() or "unknown")[:50]
        audit_meta: dict[str, object] = {
            "fsm_violation": True,
            "is_revision": False,
            "violations": [f"unknown_initial_state:{audit_to}"],
        }
    else:
        order.status = canonical
        audit_to = canonical
        audit_meta = {
            "fsm_violation": False,
            "is_revision": False,
        }
    actor_id = getattr(user, "id", user)
    audit_row = models.StateTransitionAudit(
        tenant_id=order.tenant_id,
        entity_type="LAB_ORDER",
        entity_id=order.id,
        from_state=None,
        to_state=audit_to,
        triggered_by_user_id=actor_id,
        source=source,
        reason=None,
        transition_metadata=audit_meta,
    )
    db.add(audit_row)
    return audit_row
