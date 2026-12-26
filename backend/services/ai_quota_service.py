"""AI Quota and Reservation Accounting Service.

PR-07: Proves that 2/10/30 are hard shared-tenant admission limits before routing real requests through them.
- Clinic-local quota window with stable UTC boundaries across timezone edits
- Atomic PostgreSQL row-level locks and conditional reservation
- Isolation from caller clinical/financial sessions
- Idempotency with fingerprint conflict detection and actor scope safety
- Conservative UNCERTAIN state on provider timeout/crash with auditable reconciliation
- Independence from diagnostic AILogs
- Preservation across clinic business archive restores and plan upgrades/downgrades
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import enum
import hashlib
import json
from typing import Any, Dict, Generator, Optional
from uuid import uuid4

from sqlalchemy import select, event, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker, Session
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import async_engine, engine
from backend import models
from backend.core.tenancy import get_current_tenant_id

_SyncSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
from backend.models.ai_accounting import (
    AIQuotaWindow,
    AIReservation,
    ALLOWED_TRANSITIONS,
    ReservationStatus,
)
from backend.utils.tenant_time import (
    DEFAULT_TENANT_TIMEZONE,
    resolve_timezone,
    tenant_day_utc_bounds_naive,
    tenant_local_date,
)


class AIQuotaError(Exception):
    """Base error for AI Quota operations."""
    pass


class AIQuotaExhaustedError(AIQuotaError):
    """Raised when tenant daily AI quota is exhausted."""
    def __init__(self, tenant_id: int, limit: int, admitted: int, window_id: int | None = None):
        super().__init__(
            f"Tenant {tenant_id} daily AI quota exhausted: {admitted}/{limit} requests admitted."
        )
        self.tenant_id = tenant_id
        self.limit = limit
        self.admitted = admitted
        self.window_id = window_id


class IdempotencyConflictError(AIQuotaError):
    """Raised when an idempotency key is reused with a different request payload."""
    pass


class ScopeMismatchError(AIQuotaError):
    """Raised when an idempotency key or reservation is replayed across actors or tenants."""
    pass


class ReservationNotFoundError(AIQuotaError):
    """Raised when the specified reservation does not exist."""
    pass


class InvalidReservationTransitionError(AIQuotaError):
    """Raised when attempting an unauthorized status transition."""
    pass


class QuotaStoreUnavailableError(AIQuotaError):
    """Raised when the quota storage layer fails (fails closed)."""
    pass


class QuotaSettlementOutcome(str, enum.Enum):
    """Canonical settlement outcomes for SPEC §6 accounting transitions."""

    PRE_DISPATCH_DENIED = "pre_dispatch_denied"
    ANALYSIS_SUCCEEDED = "analysis_succeeded"
    CONFIRMED_FAILURE_NO_RESULT = "confirmed_failure_no_result"
    DISPATCH_UNCERTAIN = "dispatch_uncertain"


@dataclass(frozen=True)
class QuotaSettlementEvidence:
    """Explicit typed evidence driving AIQuotaService reservation transitions."""

    outcome: QuotaSettlementOutcome
    source: str
    provider_outcome: Optional[str] = None
    error_code: Optional[str] = None
    status_code: Optional[int] = None
    dispatched: Optional[bool] = None
    proven_not_executed: bool = False


def _as_utc_naive(dt: datetime | None) -> datetime:
    """Normalize a datetime to UTC naive datetime."""
    if dt is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def compute_request_fingerprint(payload: Any) -> str:
    """Compute a deterministic SHA-256 fingerprint for a request payload."""
    if payload is None:
        raw = b""
    elif isinstance(payload, bytes):
        raw = payload
    elif isinstance(payload, str):
        raw = payload.strip().encode("utf-8")
    else:
        try:
            raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        except Exception:
            raw = str(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _accounting_tenant(bind=None, tenant_id=None):
    """Keep isolated accounting inside the authenticated tenant boundary."""
    context = getattr(bind, "_context", None)
    bound_tenant = getattr(context, "tenant_id", None)
    if bound_tenant is None:
        bound_tenant = get_current_tenant_id()
    if tenant_id is not None and bound_tenant is not None and tenant_id != bound_tenant:
        raise ScopeMismatchError("Accounting tenant differs from authenticated tenant")
    return tenant_id if tenant_id is not None else bound_tenant


def _bind_accounting_rls(session: Session, tenant_id: int | None):
    """Bind SET LOCAL on every transaction, including run_sync commits/restarts.

    This uses the existing rls.tenant_id policy contract, never a bypass role.
    The listener belongs only to this isolated Session; pooled connections retain
    no tenant setting after commit/rollback.
    """
    if session.get_bind().dialect.name != "postgresql":
        return

    def set_tenant(db_session, transaction, connection):
        connection.execute(
            text("SELECT set_config('rls.tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id) if tenant_id is not None else ""},
        )

    event.listen(session, "after_begin", set_tenant)


@contextmanager
def isolated_accounting_session(tenant_id=None) -> Generator[Session, None, None]:
    """Provide a dedicated, isolated database session for accounting transactions.

    This ensures accounting mutations never hold database locks over provider network
    dispatches and never commit caller clinical/financial changes on a shared session.
    """
    session = _SyncSessionLocal()
    try:
        _bind_accounting_rls(session, _accounting_tenant(tenant_id=tenant_id))
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class AIQuotaService:
    """Canonical service for clinic-local AI daily quota reservation and accounting."""

    CHAT_OUTCOME_KEY = "chat_outcome_v1"
    CHAT_OUTCOMES = frozenset({"pending", "success", "failure", "confirmation_required"})
    CHAT_RESULT_KIND = "chat_result_v1"
    TERMINAL_ACTION_STATES = frozenset(
        {"executed_succeeded", "executed_failed", "cancelled", "permission_denied", "visibility_denied"}
    )
    VALID_ACTION_STATES = TERMINAL_ACTION_STATES | frozenset({"executing", "pending_confirmation"})
    CONVERSATIONAL_TOOL_NAMES = frozenset({"response", "greeting"})
    SAFE_INTERNAL_TOOL_FALLBACKS = frozenset({"unknown", "unrecognized_tool"})
    VALID_RISK_LEVELS = frozenset(
        {"SAFE", "LOW", "MEDIUM", "HIGH", "WRITE", "CRITICAL", "CONFIRMATION_REQUIRED", "BLOCKED", "RISK_UNKNOWN"}
    )
    SAFE_ERROR_CODES = frozenset(
        {
            "request_failed",
            "request_pending",
            "request_released",
            "execution_error",
            "execution_failed",
            "internal_server_error",
            "accounting_commit_failed",
            "analysis_failed",
            "analysis_settlement_failed",
            "quota_store_unavailable",
            "limit_exceeded",
            "quota_exceeded",
            "idempotency_conflict",
            "permission_denied",
            "patient_visibility_denied",
            "patient_not_found",
            "patient_resolution_ambiguous",
            "patient_resolution_unresolved_explicit",
            "patient_resolution_denied",
            "patient_resolution_not_found",
            "patient_required",
            "tenant_required",
            "commercial_denied",
            "policy_unavailable",
            "subscription_expired",
            "subscription_cancelled",
            "tenant_suspended",
            "emergency_restriction_active",
            "plan_restricted",
            "ai_egress_denied",
            "provider_denied",
            "provider_capacity_unavailable",
            "profile_revalidation_failed",
            "missing_provider_profile",
            "invalid_provider_profile",
            "expired_provider_profile",
            "empty_choices",
            "missing_finish_reason",
            "response_truncated",
            "response_content_filtered",
            "unsupported_finish_reason",
            "empty_content",
            "invalid_provider_output",
            "invalid_json_output",
            "non_object_json_output",
            "invalid_scribe_output",
            "validation_error",
            "unknown_tool",
            "unrecognized_tool",
            "provider_timeout",
            "provider_connection_error",
            "pre_send_connect_error",
            "provider_server_error",
            "provider_auth_error",
            "provider_http_error",
            "provider_response_validation_error",
            "provider_api_error",
            "provider_transport_unknown",
            "provider_dispatch_error",
            "provider_dns_stall",
            "provider_wire_guard_blocked",
            "provider_deadline_exceeded",
            "rate_limited",
            "dispatch_interrupted",
            "wire_guard_violation",
            "ai_exception",
            "confirmation_state_unavailable",
            "missing_info",
            "missing_id",
            "delete_failed",
            "missing_name",
            "invalid_amount",
            "multiple_patients",
            "payment_creation_failed",
            "missing_note",
            "not_found",
            "missing_tooth",
            "invalid_tooth",
            "missing_procedure",
            "missing_text",
            "scribe_error",
            "unavailable_external_integration",
            "unavailable_persistence",
            "tool_validation_failed",
            "invalid_tool_arguments",
            "target_scope_invalid",
            "target_not_found",
            "knowledge_ownership_denied",
            "knowledge_item_selection_required",
            "ambiguous_knowledge_item",
            "model_guess_rejected",
            "ungrounded_knowledge_content",
            "private_patient_data_rejected",
            "untrusted_alias_rejected",
            "untrusted_knowledge_content",
            "invalid_knowledge_source",
            "stale_knowledge_snapshot",
            "save_failed",
            "reservation_scope_mismatch",
            "result_unavailable",
        }
    )

    @classmethod
    def _safe_code(cls, value: Any, default: Optional[str] = None) -> Optional[str]:
        if isinstance(value, str):
            trimmed = value.strip()
            if trimmed in cls.SAFE_ERROR_CODES:
                return trimmed
        return default

    @classmethod
    def _safe_risk_level(cls, value: Any, default: Optional[str] = None) -> Optional[str]:
        if isinstance(value, str):
            trimmed = value.strip()
            if trimmed in cls.VALID_RISK_LEVELS:
                return trimmed
        return default

    @classmethod
    def _safe_tool(cls, value: Any, default: Optional[str] = None) -> Optional[str]:
        """Resolve only verified ToolCatalog names (plus built-in response/greeting/fallback tokens)."""
        if not isinstance(value, str):
            return default
        trimmed = value.strip()
        if not trimmed:
            return default
        if trimmed in cls.CONVERSATIONAL_TOOL_NAMES or trimmed in cls.SAFE_INTERNAL_TOOL_FALLBACKS:
            return trimmed
        from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
        from backend.ai.tools.registry import tool_registry

        canonical = tool_registry.resolve_canonical_name(trimmed)
        if canonical in APPROVED_CATALOG_TOOL_NAMES and tool_registry.get_definition(canonical) is not None:
            return canonical
        return default

    @classmethod
    def _project_safe_chat_data(cls, safe_data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Project only closed boolean/enum/catalog-tool metadata into the accounting receipt."""
        if not isinstance(safe_data, dict):
            return None
        projected: Dict[str, Any] = {}
        if "required_confirmation" in safe_data:
            projected["required_confirmation"] = bool(safe_data["required_confirmation"])
        if "pending_tool" in safe_data and safe_data.get("pending_tool") is not None:
            projected["pending_tool"] = cls._safe_tool(safe_data.get("pending_tool"), default="unrecognized_tool")
        if safe_data.get("scribe_blocked") is True:
            projected["scribe_blocked"] = True
            projected["saved"] = False
            if safe_data.get("action") == "draft_created":
                projected["action"] = "draft_created"
            if safe_data.get("status") == "unsaved_draft":
                projected["status"] = "unsaved_draft"
            if "original_tool" in safe_data and safe_data.get("original_tool") is not None:
                projected["original_tool"] = cls._safe_tool(
                    safe_data.get("original_tool"), default="unrecognized_tool"
                )
        act_state = safe_data.get("action_state")
        if isinstance(act_state, str) and act_state in cls.VALID_ACTION_STATES:
            projected["action_state"] = act_state
        return projected or None

    @classmethod
    def resolve_status_from_evidence(cls, evidence: QuotaSettlementEvidence) -> ReservationStatus:
        """Single source of transition truth mapping typed evidence to ReservationStatus."""
        if evidence.outcome == QuotaSettlementOutcome.PRE_DISPATCH_DENIED:
            if evidence.dispatched is True and not evidence.proven_not_executed:
                return ReservationStatus.UNCERTAIN
            return ReservationStatus.RELEASED
        if evidence.outcome == QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT:
            if evidence.provider_outcome == "MAYBE_DISPATCHED":
                return ReservationStatus.UNCERTAIN
            if evidence.dispatched is True and evidence.provider_outcome not in {
                "CONFIRMED_FAILURE",
                "SUCCEEDED",
            }:
                return ReservationStatus.UNCERTAIN
            return ReservationStatus.RELEASED
        if evidence.outcome == QuotaSettlementOutcome.ANALYSIS_SUCCEEDED:
            return ReservationStatus.CONSUMED
        if evidence.outcome == QuotaSettlementOutcome.DISPATCH_UNCERTAIN:
            return ReservationStatus.UNCERTAIN
        return ReservationStatus.UNCERTAIN

    @classmethod
    def evidence_from_provider_outcome(
        cls,
        provider_outcome: Any,
        *,
        error_code: Optional[str] = None,
        status_code: Optional[int] = None,
        dispatched: Optional[bool] = None,
        proven_not_executed: bool = False,
        output_valid: bool = True,
        source: str = "provider_gateway",
    ) -> QuotaSettlementEvidence:
        """Construct typed settlement evidence from a ProviderGateway outcome."""
        po_val = (
            provider_outcome.value
            if hasattr(provider_outcome, "value")
            else str(provider_outcome)
        )
        if po_val == "NOT_DISPATCHED":
            return QuotaSettlementEvidence(
                outcome=QuotaSettlementOutcome.PRE_DISPATCH_DENIED,
                source=source,
                provider_outcome=po_val,
                error_code=error_code,
                status_code=status_code,
                dispatched=False if dispatched is None else dispatched,
                proven_not_executed=bool(proven_not_executed),
            )
        if po_val == "CONFIRMED_FAILURE":
            return QuotaSettlementEvidence(
                outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                source=source,
                provider_outcome=po_val,
                error_code=error_code,
                status_code=status_code,
                dispatched=True if dispatched is None else dispatched,
                proven_not_executed=False,
            )
        if po_val == "SUCCEEDED":
            if not output_valid:
                return QuotaSettlementEvidence(
                    outcome=QuotaSettlementOutcome.CONFIRMED_FAILURE_NO_RESULT,
                    source=source,
                    provider_outcome=po_val,
                    error_code=error_code or "invalid_provider_output",
                    status_code=status_code,
                    dispatched=True if dispatched is None else dispatched,
                    proven_not_executed=False,
                )
            return QuotaSettlementEvidence(
                outcome=QuotaSettlementOutcome.ANALYSIS_SUCCEEDED,
                source=source,
                provider_outcome=po_val,
                error_code=error_code,
                status_code=status_code,
                dispatched=True if dispatched is None else dispatched,
                proven_not_executed=False,
            )
        return QuotaSettlementEvidence(
            outcome=QuotaSettlementOutcome.DISPATCH_UNCERTAIN,
            source=source,
            provider_outcome=po_val,
            error_code=error_code,
            status_code=status_code,
            dispatched=True if dispatched is None else dispatched,
            proven_not_executed=False,
        )

    @classmethod
    def parse_chat_receipt(cls, reservation) -> Optional[Dict[str, Any]]:
        try:
            notes = json.loads(reservation.reconciliation_notes or "null")
        except (ValueError, TypeError):
            return None
        return notes if isinstance(notes, dict) else None

    @classmethod
    def patient_scope_digest(cls, tenant_id: Optional[int], patient_id: Optional[int]) -> Optional[str]:
        """Compute an opaque digit-free patient scope digest for non-PII replay visibility checks."""
        if tenant_id is None or patient_id is None:
            return None
        raw = f"patient-scope:{int(tenant_id)}:{int(patient_id)}".encode("utf-8")
        digest_hex = hashlib.sha256(raw).hexdigest()
        # Encode nibbles into [a-p] so no raw digits appear in accounting reconciliation_notes.
        return "".join(chr(ord("a") + int(ch, 16)) for ch in digest_hex)

    @classmethod
    def build_chat_receipt(
        cls,
        state: str,
        *,
        tool: Optional[str] = None,
        message: Optional[str] = None,
        error_code: Optional[str] = None,
        risk_level: Optional[str] = None,
        action_state: Optional[str] = None,
        patient_id: Optional[int] = None,
        tenant_id: Optional[int] = None,
        has_patient_scope: Optional[bool] = None,
        safe_data: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Build a metadata-only chat receipt without free-text clinical notes or suggestions."""
        if state not in cls.CHAT_OUTCOMES:
            raise ValueError("Invalid chat outcome")
        del message  # Free-text messages/drafts are never persisted in AIReservation.
        payload: Dict[str, Any] = {
            cls.CHAT_OUTCOME_KEY: state,
            "kind": cls.CHAT_RESULT_KIND,
        }
        if tool is not None:
            payload["tool"] = cls._safe_tool(tool, default="unrecognized_tool")
        safe_err = cls._safe_code(error_code)
        if safe_err is not None:
            payload["error_code"] = safe_err
        elif error_code is not None:
            payload["error_code"] = "request_failed"
        safe_risk = cls._safe_risk_level(risk_level)
        if safe_risk is not None:
            payload["risk_level"] = safe_risk
        if isinstance(action_state, str) and action_state in cls.VALID_ACTION_STATES:
            payload["action_state"] = action_state
        scope_digest = cls.patient_scope_digest(tenant_id, patient_id)
        if scope_digest is not None:
            payload["patient_scope_digest"] = scope_digest
            payload["has_patient_scope"] = True
        elif has_patient_scope:
            payload["has_patient_scope"] = True
        projected_data = cls._project_safe_chat_data(safe_data)
        if projected_data is not None:
            payload["safe_data"] = projected_data
        return json.dumps(payload, ensure_ascii=False)

    @classmethod
    def chat_outcome(cls, reservation):
        notes = cls.parse_chat_receipt(reservation)
        value = notes.get(cls.CHAT_OUTCOME_KEY) if isinstance(notes, dict) else None
        return value if isinstance(value, str) and value in cls.CHAT_OUTCOMES else None

    @classmethod
    def chat_receipt(cls, state):
        if state not in cls.CHAT_OUTCOMES:
            raise ValueError("Invalid chat outcome")
        return json.dumps({cls.CHAT_OUTCOME_KEY: state}, ensure_ascii=False)

    @classmethod
    def _merge_reconciliation_notes(cls, existing, incoming):
        def object_value(raw):
            try:
                value = json.loads(raw or "null")
            except (ValueError, TypeError):
                return None
            return value if isinstance(value, dict) else None

        before, after = object_value(existing), object_value(incoming)
        if after and isinstance(after.get(cls.CHAT_OUTCOME_KEY), str) and after[cls.CHAT_OUTCOME_KEY] in cls.CHAT_OUTCOMES:
            merged = dict(before or {})
            if existing and before is None:
                merged["previous_notes"] = existing
            for k, v in after.items():
                if k == cls.CHAT_OUTCOME_KEY:
                    merged[cls.CHAT_OUTCOME_KEY] = v
                elif k == "kind" and before and before.get("kind") == "analysis_result_v1":
                    continue
                else:
                    merged[k] = v
            return json.dumps(merged, ensure_ascii=False)
        if after and after.get("kind") in {"scribe_result_v1", "analysis_result_v1"}:
            if before and cls.CHAT_OUTCOME_KEY in before:
                after[cls.CHAT_OUTCOME_KEY] = before[cls.CHAT_OUTCOME_KEY]
            return json.dumps(after, ensure_ascii=False)
        if before and cls.CHAT_OUTCOME_KEY in before:
            entries = before.get("audit_notes", [])
            before["audit_notes"] = (entries if isinstance(entries, list) else [entries]) + [incoming]
            return json.dumps(before, ensure_ascii=False)
        return f"{existing or ''}{' | ' if existing else ''}{incoming}"

    @staticmethod
    def get_effective_ai_daily_limit(session: Session, tenant_id: int, now_utc: datetime | None = None) -> int:
        """Resolve the current effective daily AI request limit for the tenant.

        Essential: 2, Professional: 10, Business: 30.
        Defaults to 0 if inactive, missing, or AI disabled.
        """
        tenant = session.get(models.Tenant, tenant_id)
        if not tenant or not tenant.is_active:
            return 0

        plan_id = tenant.plan_id
        if tenant.future_plan_id and tenant.future_plan_start_date and _as_utc_naive(tenant.future_plan_start_date) <= _as_utc_naive(now_utc):
            plan_id = tenant.future_plan_id
        plan = session.get(models.SubscriptionPlan, plan_id) if plan_id else None

        if plan is None or not plan.is_ai_enabled:
            return 0
        return max(0, int(plan.ai_daily_limit or 0))

    @staticmethod
    def cached_analysis(reservation):
        if reservation.status != ReservationStatus.CONSUMED.value:
            return None
        try:
            payload = json.loads(reservation.reconciliation_notes or "null")
        except (ValueError, TypeError):
            return None
        if isinstance(payload, dict) and payload.get("kind") == "analysis_result_v1" and isinstance(payload.get("message"), str):
            return payload["message"]
        return None

    @classmethod
    def get_or_create_active_window(
        cls,
        session: Session,
        tenant_id: int,
        now_utc: datetime | None = None,
        for_update: bool = False,
    ) -> AIQuotaWindow:
        """Retrieve the active quota window covering now_utc, or create a stable one.

        Boundaries remain stable through mid-day timezone edits; a changed timezone
        applies at the next window transition so no second budget is created mid-day.
        """
        now_naive = _as_utc_naive(now_utc)

        # 1. Look for existing window covering now_naive: [start_utc, end_utc)
        query = session.query(AIQuotaWindow).filter(
            AIQuotaWindow.tenant_id == tenant_id,
            AIQuotaWindow.start_utc <= now_naive,
            now_naive < AIQuotaWindow.end_utc,
        )
        if for_update:
            query = query.with_for_update().populate_existing()
        window = query.first()
        if window:
            return window

        # 2. Check tenant timezone snapshot
        tenant = session.get(models.Tenant, tenant_id)
        tz_name = (tenant.timezone if tenant and tenant.timezone else DEFAULT_TENANT_TIMEZONE).strip()
        resolve_timezone(tz_name)

        # 3. Compute tenant local date and start/end UTC bounds for the day
        local_date = tenant_local_date(tz_name, now_utc=now_naive)
        start_utc, end_utc = tenant_day_utc_bounds_naive(tz_name, local_date=local_date, now_utc=now_naive)

        # 4. Check the latest existing window to prevent mid-day overlaps on timezone shifts
        latest_query = (
            session.query(AIQuotaWindow)
            .filter(AIQuotaWindow.tenant_id == tenant_id)
            .order_by(AIQuotaWindow.end_utc.desc())
        )
        if for_update:
            latest_query = latest_query.with_for_update().populate_existing()
        latest_window = latest_query.first()
        if latest_window:
            # If current time is still before the latest window ended, use it
            if now_naive < latest_window.end_utc:
                return latest_window
            # If the new window start is before latest_window.end_utc, clamp to latest end
            if start_utc < latest_window.end_utc:
                start_utc = latest_window.end_utc

        try:
            with session.begin_nested():
                new_window = AIQuotaWindow(
                    tenant_id=tenant_id,
                    local_date=local_date,
                    start_utc=start_utc,
                    end_utc=end_utc,
                    timezone=tz_name,
                    reserved_count=0,
                    consumed_count=0,
                    uncertain_count=0,
                    created_at=now_naive,
                    updated_at=now_naive,
                )
                session.add(new_window)
                session.flush()
            return new_window
        except IntegrityError:
            # If raced concurrently, query the created window
            query = session.query(AIQuotaWindow).filter(
                AIQuotaWindow.tenant_id == tenant_id,
                AIQuotaWindow.local_date == local_date,
            )
            if for_update:
                query = query.with_for_update().populate_existing()
            existing = query.first()
            if existing:
                return existing
            raise

    @classmethod
    def reserve_quota(
        cls,
        session: Session,
        tenant_id: int,
        user_id: Optional[int],
        operation: str,
        payload: Any,
        idempotency_key: Optional[str] = None,
        parent_reservation_id: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> AIReservation:
        """Atomically reserve quota for a logical AI request.

        - Idempotent deduplication if same idempotency key and same fingerprint.
        - Conflict error if same idempotency key with different payload.
        - Scope mismatch error if replayed by another actor.
        - Parent linkage: confirmations and secondary provider retries consume zero extra units.
        - Enforces tenant daily limit (2 / 10 / 30) atomically using PostgreSQL row lock.
        """
        now_naive = _as_utc_naive(now_utc)
        fingerprint = compute_request_fingerprint(payload)
        if parent_reservation_id and not idempotency_key:
            idempotency_key = "child_" + compute_request_fingerprint([parent_reservation_id, user_id, operation, fingerprint])

        try:
            tenant = session.query(models.Tenant).filter(
                models.Tenant.id == tenant_id
            ).with_for_update().populate_existing().one_or_none()
            if tenant is None:
                raise QuotaStoreUnavailableError("Tenant is unavailable")

            # Validate parent scope in SQL (tenant + actor) BEFORE any idempotency replay.
            parent = None
            if parent_reservation_id:
                parent_filters = [
                    AIReservation.reservation_id == parent_reservation_id,
                    AIReservation.tenant_id == tenant_id,
                ]
                if user_id is not None:
                    parent_filters.append(AIReservation.user_id == user_id)
                else:
                    parent_filters.append(AIReservation.user_id.is_(None))
                parent = session.query(AIReservation).filter(*parent_filters).first()
                if parent is None:
                    raise ReservationNotFoundError(
                        f"Parent reservation '{parent_reservation_id}' not found."
                    )

            if idempotency_key:
                existing = session.query(AIReservation).filter(
                    AIReservation.tenant_id == tenant_id,
                    AIReservation.idempotency_key == idempotency_key,
                ).populate_existing().first()
                if existing:
                    if existing.user_id != user_id:
                        raise ScopeMismatchError("Reservation belongs to another actor")
                    if (
                        existing.operation != operation
                        or existing.request_fingerprint != fingerprint
                        or existing.parent_reservation_id != parent_reservation_id
                    ):
                        raise IdempotencyConflictError(
                            "Idempotency key payload, operation, or parent reservation changed."
                        )
                    existing.is_replay = True
                    session.commit()
                    return existing

            # 1. Parent reservation linkage (confirmation or tool work)
            if parent_reservation_id:
                assert parent is not None
                if parent.status not in (
                    ReservationStatus.RESERVED.value,
                    ReservationStatus.CONSUMED.value,
                ):
                    raise InvalidReservationTransitionError(
                        f"Cannot link child action to parent reservation in status '{parent.status}'."
                    )
                child_reservation = AIReservation(
                    reservation_id=str(uuid4()),
                    tenant_id=tenant_id,
                    window_id=parent.window_id,
                    user_id=user_id,
                    operation=operation,
                    request_fingerprint=fingerprint,
                    idempotency_key=idempotency_key,
                    parent_reservation_id=parent_reservation_id,
                    status=ReservationStatus.RESERVED.value,
                    units=0,
                    created_at=now_naive,
                    updated_at=now_naive,
                    finalized_at=now_naive,
                    reconciliation_notes="Linked secondary action; zero units consumed.",
                )
                session.add(child_reservation)
                session.commit()
                child_reservation.is_replay = False
                return child_reservation

            # 3. Active Window & Atomic Reservation Lock
            locked_window = cls.get_or_create_active_window(
                session, tenant_id=tenant_id, now_utc=now_naive, for_update=True
            )

            # 4. Check Capacity
            limit = cls.get_effective_ai_daily_limit(session, tenant_id, now_utc=now_naive)
            total_admitted = locked_window.reserved_count + locked_window.consumed_count + locked_window.uncertain_count

            if total_admitted >= limit:
                raise AIQuotaExhaustedError(
                    tenant_id=tenant_id,
                    limit=limit,
                    admitted=total_admitted,
                    window_id=locked_window.id,
                )

            # 5. Insert Reservation Row
            reservation = AIReservation(
                reservation_id=str(uuid4()),
                tenant_id=tenant_id,
                window_id=locked_window.id,
                user_id=user_id,
                operation=operation,
                request_fingerprint=fingerprint,
                idempotency_key=idempotency_key,
                parent_reservation_id=parent_reservation_id,
                status=ReservationStatus.RESERVED.value,
                units=1,
                created_at=now_naive,
                updated_at=now_naive,
                reconciliation_notes=cls.chat_receipt("pending") if operation == "ai_chat" else None,
            )
            session.add(reservation)
            locked_window.reserved_count += 1
            locked_window.updated_at = now_naive

            session.commit()
            reservation.is_replay = False
            return reservation

        except (
            AIQuotaExhaustedError,
            IdempotencyConflictError,
            ScopeMismatchError,
            ReservationNotFoundError,
            InvalidReservationTransitionError,
        ):
            session.rollback()
            raise
        except OperationalError as exc:
            session.rollback()
            raise QuotaStoreUnavailableError(f"Database operational error during quota reservation: {exc}") from exc
        except Exception:
            session.rollback()
            raise

    @classmethod
    def finalize_reservation(
        cls,
        session: Session,
        reservation_id: str,
        status: ReservationStatus | str,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        allow_uncertain_reconcile: bool = False,
    ) -> AIReservation:
        """Finalize or update a reservation state idempotently."""
        now_naive = _as_utc_naive(now_utc)
        if hasattr(status, "value"):
            target_status = status.value
        else:
            target_status = str(status).upper()

        try:
            filters = [AIReservation.reservation_id == reservation_id]
            if tenant_id is not None:
                filters.append(AIReservation.tenant_id == tenant_id)
            if user_id is not None:
                filters.append(AIReservation.user_id == user_id)
            reservation = (
                session.query(AIReservation)
                .filter(*filters)
                .with_for_update()
                .first()
            )
            if not reservation:
                raise ReservationNotFoundError(f"Reservation '{reservation_id}' not found.")

            # Idempotent replay if status matches
            if reservation.status == target_status:
                # Nested analysis may finish the shared reservation before its
                # parent chat knows the action result. Seal that result once,
                # without changing quota or discarding the analysis receipt.
                try:
                    receipt = json.loads(reconciliation_notes or "null")
                except (ValueError, TypeError):
                    receipt = None
                if (
                    reservation.operation == "ai_chat"
                    and isinstance(receipt, dict)
                    and isinstance(receipt.get(cls.CHAT_OUTCOME_KEY), str)
                    and receipt.get(cls.CHAT_OUTCOME_KEY) in cls.CHAT_OUTCOMES
                    and cls.chat_outcome(reservation) in {None, "pending"}
                ):
                    reservation.reconciliation_notes = cls._merge_reconciliation_notes(
                        reservation.reconciliation_notes, reconciliation_notes
                    )
                    if error_reason and receipt.get(cls.CHAT_OUTCOME_KEY) == "failure":
                        safe_err = cls._safe_code(error_reason)
                        if safe_err is not None:
                            reservation.error_reason = safe_err
                    reservation.updated_at = now_naive
                    session.commit()
                return reservation

            if (
                reservation.status == ReservationStatus.UNCERTAIN.value
                and target_status != ReservationStatus.UNCERTAIN.value
                and not allow_uncertain_reconcile
            ):
                raise InvalidReservationTransitionError(
                    "UNCERTAIN reservation can only be resolved via audited reconciliation."
                )

            # Validate state transition
            allowed = ALLOWED_TRANSITIONS.get(reservation.status, set())
            if target_status not in allowed:
                raise InvalidReservationTransitionError(
                    f"Cannot transition reservation from '{reservation.status}' to '{target_status}'."
                )

            # Lock quota window to adjust counters (explicitly scoped by tenant_id)
            window = (
                session.query(AIQuotaWindow)
                .filter(
                    AIQuotaWindow.id == reservation.window_id,
                    AIQuotaWindow.tenant_id == reservation.tenant_id,
                )
                .with_for_update()
                .populate_existing()
                .one()
            )

            units = reservation.units
            old_status = reservation.status

            if old_status == ReservationStatus.RESERVED.value:
                window.reserved_count = max(0, window.reserved_count - units)
                if target_status == ReservationStatus.CONSUMED.value:
                    window.consumed_count += units
                elif target_status == ReservationStatus.UNCERTAIN.value:
                    window.uncertain_count += units
                elif target_status == ReservationStatus.RELEASED.value:
                    # Released: units returned to available capacity!
                    pass

            elif old_status == ReservationStatus.UNCERTAIN.value:
                # Reconciling an uncertain reservation
                window.uncertain_count = max(0, window.uncertain_count - units)
                if target_status == ReservationStatus.CONSUMED.value:
                    window.consumed_count += units
                elif target_status == ReservationStatus.RELEASED.value:
                    # Released: capacity returned!
                    pass

            reservation.status = target_status
            reservation.updated_at = now_naive
            reservation.finalized_at = now_naive
            if error_reason:
                reservation.error_reason = error_reason[:255]
            if reconciliation_notes:
                reservation.reconciliation_notes = cls._merge_reconciliation_notes(
                    reservation.reconciliation_notes, reconciliation_notes
                )

            window.updated_at = now_naive
            session.commit()
            return reservation

        except (
            ReservationNotFoundError,
            InvalidReservationTransitionError,
            ScopeMismatchError,
        ):
            session.rollback()
            raise
        except OperationalError as exc:
            session.rollback()
            raise QuotaStoreUnavailableError(f"Database operational error during finalization: {exc}") from exc
        except Exception:
            session.rollback()
            raise

    @classmethod
    def settle_reservation(
        cls,
        session: Session,
        reservation_id: str,
        *,
        evidence: QuotaSettlementEvidence,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> AIReservation:
        """Canonical runtime settlement driven exclusively by typed QuotaSettlementEvidence."""
        target_status = cls.resolve_status_from_evidence(evidence)
        return cls.finalize_reservation(
            session=session,
            reservation_id=reservation_id,
            status=target_status,
            error_reason=error_reason or evidence.error_code,
            reconciliation_notes=reconciliation_notes,
            now_utc=now_utc,
            tenant_id=tenant_id,
            user_id=user_id,
            allow_uncertain_reconcile=False,
        )

    @classmethod
    def record_chat_action_state(
        cls,
        session: Session,
        reservation_id: str,
        *,
        tenant_id: int,
        user_id: Optional[int],
        action_state: str,
        tool: Optional[str] = None,
        message: Optional[str] = None,
        error_code: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Optional[AIReservation]:
        """Update action state on an already-CONSUMED chat reservation without altering quota."""
        if action_state not in cls.TERMINAL_ACTION_STATES:
            raise ValueError(f"Invalid terminal action state: {action_state}")
        del message  # Free-text action messages are never persisted in AIReservation.
        now_naive = _as_utc_naive(now_utc)
        try:
            filters = [
                AIReservation.reservation_id == reservation_id,
                AIReservation.tenant_id == tenant_id,
            ]
            if user_id is not None:
                filters.append(AIReservation.user_id == user_id)
            else:
                filters.append(AIReservation.user_id.is_(None))
            reservation = (
                session.query(AIReservation)
                .filter(*filters)
                .with_for_update()
                .first()
            )
            if reservation is None:
                return None
            if reservation.status != ReservationStatus.CONSUMED.value:
                return reservation
            notes = cls.parse_chat_receipt(reservation) or {}
            if notes.get("action_state") in cls.TERMINAL_ACTION_STATES:
                return reservation
            notes["action_state"] = action_state
            notes.pop("action_message", None)
            notes.pop("message", None)
            safe_tool = cls._safe_tool(tool)
            if safe_tool is not None:
                notes["action_tool"] = safe_tool
            safe_err = cls._safe_code(error_code)
            if safe_err is not None:
                notes["action_error_code"] = safe_err
            elif error_code is not None:
                notes["action_error_code"] = "execution_failed"
            reservation.reconciliation_notes = json.dumps(notes, ensure_ascii=False)
            reservation.updated_at = now_naive
            session.commit()
            return reservation
        except ScopeMismatchError:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise

    @classmethod
    def lookup_reservation_by_idempotency_key(
        cls,
        session: Session,
        *,
        tenant_id: int,
        user_id: Optional[int],
        idempotency_key: str,
        allowed_operations: Optional[frozenset[str]] = None,
        payload: Any = None,
        parent_reservation_id: Optional[str] = None,
    ) -> Optional[AIReservation]:
        """Read-only idempotency lookup enforcing SQL actor/tenant scope and payload fingerprint."""
        filters = [
            AIReservation.tenant_id == tenant_id,
            AIReservation.idempotency_key == idempotency_key,
        ]
        if user_id is not None:
            filters.append(AIReservation.user_id == user_id)
        else:
            filters.append(AIReservation.user_id.is_(None))
        existing = (
            session.query(AIReservation)
            .filter(*filters)
            .populate_existing()
            .first()
        )
        if existing is None:
            return None
        if allowed_operations is not None and existing.operation not in allowed_operations:
            return None
        if payload is not None and existing.request_fingerprint != compute_request_fingerprint(payload):
            raise IdempotencyConflictError("Idempotency key payload or operation changed")
        if parent_reservation_id is not None and existing.parent_reservation_id != parent_reservation_id:
            raise IdempotencyConflictError("Idempotency key parent reservation changed")
        existing.is_replay = True
        return existing

    @classmethod
    def reconcile_uncertain_reservation(
        cls,
        session: Session,
        reservation_id: str,
        resolution: str,
        notes: str,
        actor_id: Optional[int] = None,
        tenant_id: Optional[int] = None,
    ) -> AIReservation:
        """Super Admin or reconciliation worker resolves an UNCERTAIN reservation."""
        if resolution not in (ReservationStatus.CONSUMED.value, ReservationStatus.RELEASED.value):
            raise ValueError(f"Invalid reconciliation resolution '{resolution}'. Must be CONSUMED or RELEASED.")
        if not isinstance(notes, str) or not notes.strip():
            raise ValueError("Audited reconciliation notes are required.")
        if actor_id is None:
            raise ValueError("Authorized reconciliation actor_id is required.")
        audit_note = f"Reconciled to {resolution} by actor {actor_id}: {notes.strip()}"
        return cls.finalize_reservation(
            session=session,
            reservation_id=reservation_id,
            status=resolution,
            reconciliation_notes=audit_note,
            tenant_id=tenant_id,
            allow_uncertain_reconcile=True,
        )

    @classmethod
    async def read_window_usage(cls, db: AsyncSession, tenant, now_utc=None) -> Dict[str, Any]:
        """Read a snapshot without creating a window or committing caller state."""
        from backend.services.subscription_period import resolve_subscription_period

        now = _as_utc_naive(now_utc)
        window = (await db.execute(select(AIQuotaWindow).where(
            AIQuotaWindow.tenant_id == tenant.id,
            AIQuotaWindow.start_utc <= now, AIQuotaWindow.end_utc > now,
        ).order_by(AIQuotaWindow.end_utc.desc()))).scalars().first()
        period = resolve_subscription_period(tenant, now)
        plan = tenant.__dict__.get("future_plan") if period.future_started else tenant.__dict__.get("subscription_plan")
        limit = getattr(plan, "ai_daily_limit", 0) or 0
        limit = max(0, limit) if plan and plan.is_ai_enabled and tenant.plan_id else 0
        tz = window.timezone if window else (tenant.timezone or DEFAULT_TENANT_TIMEZONE)
        start, end = (window.start_utc, window.end_utc) if window else tenant_day_utc_bounds_naive(tz, now_utc=now)
        if not window:
            latest = (await db.execute(select(AIQuotaWindow).where(
                AIQuotaWindow.tenant_id == tenant.id,
            ).order_by(AIQuotaWindow.end_utc.desc()))).scalars().first()
            if latest and latest.end_utc > start:
                start = latest.end_utc
        reserved = window.reserved_count if window else 0
        consumed = window.consumed_count if window else 0
        uncertain = window.uncertain_count if window else 0
        admitted = reserved + consumed + uncertain
        return {"quota_source": "ai_quota_windows", "reserved_count": reserved,
                "consumed_count": consumed, "uncertain_count": uncertain,
                "admitted_count": admitted, "daily_limit": limit,
                "remaining_quota": max(0, limit - admitted),
                "start_utc": start.isoformat() + "Z", "end_utc": end.isoformat() + "Z",
                "timezone": tz, "is_exhausted": admitted >= limit}

    @classmethod
    def get_window_usage(
        cls,
        session: Session,
        tenant_id: int,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return truthful billing-grade quota window usage for Super Admin and tenant detail."""
        now_naive = _as_utc_naive(now_utc)
        window = cls.get_or_create_active_window(session, tenant_id=tenant_id, now_utc=now_naive)
        limit = cls.get_effective_ai_daily_limit(session, tenant_id, now_utc=now_naive)

        admitted = window.admitted_count
        remaining = max(0, limit - admitted)

        return {
            "window_id": window.id,
            "tenant_id": window.tenant_id,
            "local_date": window.local_date.isoformat(),
            "start_utc": window.start_utc.isoformat(),
            "end_utc": window.end_utc.isoformat(),
            "timezone": window.timezone,
            "reserved_count": window.reserved_count,
            "consumed_count": window.consumed_count,
            "uncertain_count": window.uncertain_count,
            "admitted_count": admitted,
            "daily_limit": limit,
            "remaining_quota": remaining,
            "is_exhausted": bool(admitted >= limit),
            "quota_source": "ai_quota_windows",
        }

    @classmethod
    async def async_reserve_quota(
        cls,
        bind: Any,
        tenant_id: int,
        user_id: Optional[int],
        operation: str,
        payload: Any,
        idempotency_key: Optional[str] = None,
        parent_reservation_id: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> AIReservation:
        """Reserve quota asynchronously in an isolated session."""
        target_bind = bind.bind if hasattr(bind, "bind") else (bind or async_engine)
        async with AsyncSession(bind=target_bind, expire_on_commit=False) as session:
            _bind_accounting_rls(session.sync_session, _accounting_tenant(bind, tenant_id))
            return await session.run_sync(
                lambda s: cls.reserve_quota(
                    session=s,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    operation=operation,
                    payload=payload,
                    idempotency_key=idempotency_key,
                    parent_reservation_id=parent_reservation_id,
                    now_utc=now_utc,
                )
            )

    @classmethod
    async def async_finalize_reservation(
        cls,
        bind: Any,
        reservation_id: str,
        status: Any,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> AIReservation:
        """Finalize reservation asynchronously in an isolated session."""
        target_bind = bind.bind if hasattr(bind, "bind") else (bind or async_engine)
        async with AsyncSession(bind=target_bind, expire_on_commit=False) as session:
            _bind_accounting_rls(session.sync_session, _accounting_tenant(bind, tenant_id))
            return await session.run_sync(
                lambda s: cls.finalize_reservation(
                    session=s,
                    reservation_id=reservation_id,
                    status=status,
                    error_reason=error_reason,
                    reconciliation_notes=reconciliation_notes,
                    now_utc=now_utc,
                    tenant_id=tenant_id,
                    user_id=user_id,
                )
            )

    @classmethod
    async def async_settle_reservation(
        cls,
        bind: Any,
        reservation_id: str,
        *,
        evidence: QuotaSettlementEvidence,
        error_reason: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> AIReservation:
        """Settle reservation asynchronously using typed QuotaSettlementEvidence."""
        target_bind = bind.bind if hasattr(bind, "bind") else (bind or async_engine)
        async with AsyncSession(bind=target_bind, expire_on_commit=False) as session:
            _bind_accounting_rls(session.sync_session, _accounting_tenant(bind, tenant_id))
            return await session.run_sync(
                lambda s: cls.settle_reservation(
                    session=s,
                    reservation_id=reservation_id,
                    evidence=evidence,
                    error_reason=error_reason,
                    reconciliation_notes=reconciliation_notes,
                    now_utc=now_utc,
                    tenant_id=tenant_id,
                    user_id=user_id,
                )
            )

    @classmethod
    async def async_record_chat_action_state(
        cls,
        bind: Any,
        reservation_id: str,
        *,
        tenant_id: int,
        user_id: Optional[int],
        action_state: str,
        tool: Optional[str] = None,
        message: Optional[str] = None,
        error_code: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Optional[AIReservation]:
        """Asynchronously record terminal action state on a CONSUMED chat reservation."""
        target_bind = bind.bind if hasattr(bind, "bind") else (bind or async_engine)
        async with AsyncSession(bind=target_bind, expire_on_commit=False) as session:
            _bind_accounting_rls(session.sync_session, _accounting_tenant(bind, tenant_id))
            return await session.run_sync(
                lambda s: cls.record_chat_action_state(
                    session=s,
                    reservation_id=reservation_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    action_state=action_state,
                    tool=tool,
                    message=message,
                    error_code=error_code,
                    now_utc=now_utc,
                )
            )

    @staticmethod
    def record_pre_reservation_denial(
        *,
        tenant_id: int,
        reason: str,
        daily_limit: int | None = None,
        remaining_quota: int | None = None,
    ) -> Dict[str, Any]:
        """Return a structured pre-reservation denial without creating or releasing any reservation."""
        return {
            "allowed": False,
            "denied_before_reservation": True,
            "reservation_created": False,
            "release_created": False,
            "tenant_id": tenant_id,
            "reason": reason,
            "daily_limit": daily_limit,
            "remaining_quota": remaining_quota,
        }

    @classmethod
    async def async_lookup_reservation_by_idempotency_key(
        cls,
        bind: Any,
        *,
        tenant_id: int,
        user_id: Optional[int],
        idempotency_key: str,
        allowed_operations: Optional[frozenset[str]] = None,
        payload: Any = None,
        parent_reservation_id: Optional[str] = None,
    ) -> Optional[AIReservation]:
        """Asynchronously look up an existing reservation by idempotency key."""
        target_bind = bind.bind if hasattr(bind, "bind") else (bind or async_engine)
        async with AsyncSession(bind=target_bind, expire_on_commit=False) as session:
            _bind_accounting_rls(session.sync_session, _accounting_tenant(bind, tenant_id))
            return await session.run_sync(
                lambda s: cls.lookup_reservation_by_idempotency_key(
                    session=s,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    idempotency_key=idempotency_key,
                    allowed_operations=allowed_operations,
                    payload=payload,
                    parent_reservation_id=parent_reservation_id,
                )
            )
