"""
DENTIX Entitlement Diagnostics Service.

Provides comprehensive, truthful read-only commercial entitlement diagnostics
for Super Admin inspection and tenant self-inspection.

Invariants (PR-03):
1. No patient identities, names, or prompt texts are returned (PII-free).
2. Missing usage measurement sources return None/unavailable (never coerced to 0).
3. Old AI logs are explicitly labelled as historical diagnostics only, never verified remaining quota.
4. Enforcement mode (off / observe / enforce) is accurately labelled for every capability.
5. Top-level plan_id is always provided.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models
from backend.core.commercial_registry import (
    CAPABILITY_REGISTRY,
    LAUNCH_PLAN_SPECS,
    canonicalize_plan_name,
)
from backend.core.config import get_subscription_enforcement_mode, is_ai_disabled, is_local_edition
from backend.services.assistant_rollout_service import get_assistant_rollout_snapshot
from backend.services.commercial_decision import (
    CommercialDecisionEngine,
    CommercialReasonCode,
)
from backend.services.entitlement_service import EntitlementService
from backend.services.subscription_state_machine import (
    SubscriptionState,
    normalize_state,
)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def build_tenant_entitlement_diagnostics(
    db: AsyncSession,
    tenant_id: int,
) -> Dict[str, Any]:
    """
    Build complete commercial access diagnostics for a given tenant.
    """
    # 1. Fetch Tenant and Plan
    stmt = (
        select(models.Tenant)
        .options(selectinload(models.Tenant.subscription_plan), selectinload(models.Tenant.future_plan), selectinload(models.Tenant.scheduled_downgrade_plan))
        .where(models.Tenant.id == tenant_id)
    )
    res = await db.execute(stmt)
    tenant = res.scalar_one_or_none()
    if not tenant:
        raise ValueError(f"Tenant with ID {tenant_id} not found")

    plan = tenant.subscription_plan
    if not plan and tenant.plan_id:
        res_plan = await db.execute(
            select(models.SubscriptionPlan).where(models.SubscriptionPlan.id == tenant.plan_id)
        )
        plan = res_plan.scalar_one_or_none()

    current_time = datetime.now(timezone.utc)
    mode = get_subscription_enforcement_mode()
    is_shadow = (mode != "enforce")

    # 2. Plan Identity & Specs
    raw_plan_name = getattr(plan, "name", tenant.plan)
    canon_plan_name = canonicalize_plan_name(raw_plan_name)
    tier_spec = LAUNCH_PLAN_SPECS.get(canon_plan_name) if canon_plan_name else None

    plan_display_ar = (
        getattr(plan, "display_name_ar", None)
        or (tier_spec.display_name_ar if tier_spec else "باقة غير معروفة")
    )
    plan_display_en = tier_spec.display_name_en if tier_spec else "Custom / Unknown Plan"
    plan_id = getattr(plan, "id", tenant.plan_id)

    # 3. Subscription Status & Timestamps
    raw_status = getattr(tenant, "subscription_status", "trial")
    sub_end = _as_utc(tenant.subscription_end_date)
    grace_end = _as_utc(tenant.grace_period_until)

    from backend.services.subscription_period import resolve_subscription_period

    period = resolve_subscription_period(tenant, current_time)
    effective_status = period.status
    if period.future_started and tenant.future_plan:
        plan = tenant.future_plan
        plan_id, raw_plan_name = plan.id, plan.name
        plan_display_ar = plan.display_name_ar
        plan_display_en = plan.name

    # 4. Truthful Capacity Measurements
    from backend.services.account_admission_service import AccountAdmissionService

    # Active login accounts count (Users that are active and not deleted)
    active_users_count = await AccountAdmissionService.get_active_account_count(db, tenant_id)
    seat_limit = AccountAdmissionService.resolve_effective_max_users(tenant)

    remaining_seats = max(0, seat_limit - active_users_count) if seat_limit is not None else None

    # AI Limits and Historical Diagnostic Count
    ai_daily_limit = getattr(plan, "ai_daily_limit", 0) or 0
    is_ai_enabled = bool(plan and plan.is_ai_enabled)

    # Historical AI requests logged today (diagnostic measurement only)
    today_start = current_time.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    stmt_ai = select(func.count(models.AILog.id)).where(
        models.AILog.tenant_id == tenant_id,
        models.AILog.created_at >= today_start,
    )
    historical_ai_log_count = (await db.execute(stmt_ai)).scalar() or 0

    from backend.services.ai_quota_service import AIQuotaService
    ai_usage = await AIQuotaService.read_window_usage(db, tenant, current_time)

    # 5. Capabilities Matrix
    capabilities_matrix: Dict[str, Dict[str, Any]] = {}
    configuration_warnings: List[str] = []

    if not plan:
        configuration_warnings.append(
            "Tenant has no recognized subscription plan assigned. All commercial capabilities default to disabled."
        )

    if raw_status == "trial" and tenant.grace_period_until and not tenant.future_plan_id:
        configuration_warnings.append("Legacy trial has a grace timestamp without an explicit paid-start marker; review its receipts before reconciliation.")

    # Active emergency restrictions & commercial overrides for this tenant
    emergency_restrictions, active_overrides = (
        await EntitlementService.async_resolve_restrictions_and_overrides(
            db, tenant_id, now=current_time
        )
    )
    if is_ai_disabled():
        emergency_restrictions.add("ai_insights")
    ai_rollout_snapshot = await get_assistant_rollout_snapshot(db, tenant_id)

    if is_local_edition():
        from backend.local.licensing.policy import LocalLicensePolicy

        lic_status = LocalLicensePolicy.evaluate_status()
        local_state_map = {
            "active": "ACTIVE",
            "trial": "TRIAL",
            "hw_mismatch_grace": "GRACE",
            "clock_warning": "GRACE",
        }
        effective_local_status = local_state_map.get(lic_status.state, "EXPIRED")
        local_tier = lic_status.tier
        local_plan_ar = (
            "النسخة المحلية — مركز"
            if local_tier == "center"
            else ("النسخة المحلية — عيادة" if local_tier == "clinic" else "النسخة المحلية")
        )
        local_plan_en = (
            "Local Edition — Center"
            if local_tier == "center"
            else ("Local Edition — Clinic" if local_tier == "clinic" else "Local Edition")
        )
        local_caps: Dict[str, Dict[str, Any]] = {}
        for cap_key, defn in CAPABILITY_REGISTRY.items():
            if cap_key == "ai_insights":
                local_caps[cap_key] = {
                    "key": cap_key,
                    "display_name_ar": defn.display_name_ar,
                    "display_name_en": defn.display_name_en,
                    "is_sellable": defn.is_sellable,
                    "commercial_grant": False,
                    "effective_allowed": False,
                    "proposed_allowed": False,
                    "runtime_allowed": False,
                    "is_shadow": False,
                    "is_discrepancy": False,
                    "reason_code": CommercialReasonCode.EMERGENCY_RESTRICTION_ACTIVE.value,
                    "explanation_ar": "الذكاء الاصطناعي غير مفعل في النسخة المحلية.",
                    "explanation_en": "AI Assistant is disabled in Local Edition.",
                    "enforcement_status": "enforced",
                    "source": "emergency_restriction",
                }
            else:
                dec = LocalLicensePolicy.evaluate_capability(
                    tenant=tenant,
                    capability=cap_key,
                    operation="write_business",
                    status=lic_status,
                )
                local_caps[cap_key] = {
                    "key": cap_key,
                    "display_name_ar": defn.display_name_ar,
                    "display_name_en": defn.display_name_en,
                    "is_sellable": defn.is_sellable,
                    "commercial_grant": dec.commercial_grant,
                    "effective_allowed": dec.allowed,
                    "proposed_allowed": dec.proposed_allowed,
                    "runtime_allowed": dec.allowed,
                    "is_shadow": False,
                    "is_discrepancy": False,
                    "reason_code": dec.reason_code.value,
                    "explanation_ar": dec.explanation_ar,
                    "explanation_en": dec.explanation_en,
                    "enforcement_status": "enforced",
                    "source": "local_license" if dec.allowed else "not_granted",
                }

        return {
            "tenant_id": tenant.id,
            "tenant_name": tenant.name,
            "domain": tenant.domain,
            "is_active": tenant.is_active,
            "is_hard_disabled": not tenant.is_active,
            "timezone": getattr(tenant, "timezone", "Africa/Cairo") or "Africa/Cairo",
            "plan_id": tenant.plan_id,
            "plan_name": local_tier or "local",
            "plan_display_name_ar": local_plan_ar,
            "plan_display_name_en": local_plan_en,
            "future_plan_id": None,
            "future_plan_start_date": None,
            "raw_subscription_status": lic_status.state,
            "effective_subscription_status": effective_local_status,
            "subscription_end_date": lic_status.expires_at,
            "grace_period_until": None,
            "is_past_end": lic_status.state == "trial_expired_readonly",
            "is_in_grace": lic_status.state == "hw_mismatch_grace",
            "policy_revision": getattr(tenant, "policy_revision", 1) or 1,
            "enforcement_mode": "enforce",
            "is_shadow": False,
            "can_read_clinical": True,
            "can_write_clinical": bool(lic_status.can_write),
            "can_write_billable": bool(lic_status.can_write),
            "can_create_appointments": bool(lic_status.can_write),
            "capacities": {
                "seats": {
                    "limit": seat_limit,
                    "used": active_users_count,
                    "remaining": remaining_seats,
                    "unit": "active_login_accounts",
                    "is_exhausted": bool(seat_limit is not None and active_users_count >= seat_limit),
                },
                "ai": {
                    "historical_diagnostic_count": historical_ai_log_count,
                    "historical_diagnostic_label": "Old AILog request count for today; historical diagnostics only",
                    **ai_usage,
                    **ai_rollout_snapshot,
                    "is_enabled": False,
                    "daily_limit": 0,
                    "quota_ledger_source": ai_usage["quota_source"],
                    "quota_ledger_note": "Authoritative clinic-local reservation ledger",
                    "window_reset": ai_usage.get("end_utc") or "clinic_local_midnight",
                },
            },
            "capabilities": local_caps,
            "configuration_warnings": [],
        }

    for cap_key, defn in CAPABILITY_REGISTRY.items():
        decision = CommercialDecisionEngine.evaluate_capability(
            tenant=tenant,
            capability=cap_key,
            operation="write_business",
            now=current_time,
            override_mode=mode,
            commercial_overrides=active_overrides,
            emergency_restrictions=emergency_restrictions,
        )

        enforcement_status = "not_enforced"
        if mode == "enforce":
            enforcement_status = "enforced"
        elif mode == "observe":
            enforcement_status = "observe_only"

        source = "plan_default"
        if decision.emergency_denied:
            source = "emergency_restriction"
        elif cap_key in active_overrides:
            source = "commercial_override"
        elif not decision.commercial_grant:
            source = "not_granted"

        capabilities_matrix[cap_key] = {
            "key": cap_key,
            "display_name_ar": defn.display_name_ar,
            "display_name_en": defn.display_name_en,
            "is_sellable": defn.is_sellable,
            "commercial_grant": decision.commercial_grant,
            "effective_allowed": decision.proposed_allowed,
            "proposed_allowed": decision.proposed_allowed,
            "runtime_allowed": decision.allowed,
            "is_shadow": decision.is_shadow,
            "is_discrepancy": decision.is_discrepancy,
            "reason_code": decision.reason_code.value,
            "explanation_ar": decision.explanation_ar,
            "explanation_en": decision.explanation_en,
            "enforcement_status": enforcement_status,
            "source": source,
        }

    return {
        "tenant_id": tenant.id,
        "tenant_name": tenant.name,
        "domain": tenant.domain,
        "is_active": tenant.is_active,
        "is_hard_disabled": not tenant.is_active,
        "timezone": getattr(tenant, "timezone", "Africa/Cairo") or "Africa/Cairo",

        # Plan & Subscription Lifecycle
        "plan_id": plan_id,
        "plan_name": raw_plan_name or "trial",
        "plan_display_name_ar": plan_display_ar,
        "plan_display_name_en": plan_display_en,
        "future_plan_id": tenant.future_plan_id,
        "future_plan_start_date": tenant.future_plan_start_date.isoformat() + "Z" if tenant.future_plan_start_date else None,
        "raw_subscription_status": raw_status,
        "effective_subscription_status": effective_status,
        "subscription_end_date": sub_end.isoformat() if sub_end else None,
        "grace_period_until": grace_end.isoformat() if grace_end else None,
        "is_past_end": period.is_past_end,
        "is_in_grace": period.is_in_grace,
        "policy_revision": getattr(tenant, "policy_revision", 1) or 1,

        # Enforcement & Modes
        "enforcement_mode": mode,
        "is_shadow": is_shadow,
        "can_read_clinical": True,  # Permanent invariant
        "can_write_clinical": (
            True if mode in {"off", "observe"}
            else effective_status in {SubscriptionState.ACTIVE.value, SubscriptionState.TRIAL.value, SubscriptionState.GRACE.value}
        ),
        "can_write_billable": (
            True if mode in {"off", "observe"}
            else effective_status in {SubscriptionState.ACTIVE.value, SubscriptionState.TRIAL.value, SubscriptionState.GRACE.value}
        ),
        "can_create_appointments": (
            True if mode in {"off", "observe"}
            else effective_status in {SubscriptionState.ACTIVE.value, SubscriptionState.TRIAL.value, SubscriptionState.GRACE.value}
        ),

        # Capacities & Measurements (PR-03 Trustworthy Standards)
        "capacities": {
            "seats": {
                "limit": seat_limit,
                "used": active_users_count,
                "remaining": remaining_seats,
                "unit": "active_login_accounts",
                "is_exhausted": bool(seat_limit is not None and active_users_count >= seat_limit),
            },
            "ai": {
                "is_enabled": is_ai_enabled,
                "daily_limit": ai_daily_limit,
                "historical_diagnostic_count": historical_ai_log_count,
                "historical_diagnostic_label": "Old AILog request count for today; historical diagnostics only",
                **ai_usage,
                **ai_rollout_snapshot,
                "quota_ledger_source": ai_usage["quota_source"],
                "quota_ledger_note": "Authoritative clinic-local reservation ledger",
                "window_reset": ai_usage["end_utc"],
            },
        },

        # Capabilities Matrix & Warnings
        "capabilities": capabilities_matrix,
        "configuration_warnings": configuration_warnings,
    }
