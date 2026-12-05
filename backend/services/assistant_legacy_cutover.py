"""T038 (A08) — compatible legacy-to-current cutover boundary.

Local cutover *preparation* only (D16, D17, D28).  This module expresses one
narrow boundary on the legacy ``/api/v1/ai/query`` compatibility path:

* a *legacy* pending command staged by the process-local ``state_manager`` is
  **ended** when the transitional cutover version is active, so it can never
  authorise a domain write or stand in for the current server-bound draft
  confirmation;
* a **current** scoped durable draft pointer (one carrying ``action_id`` /
  ``draft_id``) is never ended by this boundary — it keeps flowing through the
  supported preview / cancel / registration-collection logic.  The caller
  validates the exact scoped durable binding against the durable store before
  deciding which kind of pointer it is;
* the reply keeps the supported ``AIQueryResponse`` envelope and explicitly
  reports expiry, ``saved=False`` and ``approved=False`` — it never claims that
  an action was saved or that quota was charged;
* nothing here reconstructs history from ``AILog``, persists legacy memory or
  commands into assistant state, backfills content, resets quota, or writes to
  durable tables.  The legacy in-memory pointer is the only thing cleared, and
  only for the exact tenant/user that is being served.

With the default ``legacy`` version every function is a no-op, so existing
callers (including ``sendAIQuery(skipUnwrap)``) keep the current contract.  No
live transition or activation is performed by importing or calling this module.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from backend.core.config import get_assistant_legacy_cutover_version
from backend.schemas.ai import AIQueryResponse

LEGACY_CUTOVER_VERSION_LEGACY = "legacy"
LEGACY_CUTOVER_VERSION_DURABLE = "durable-v1"

#: Content-free status shared by the compatibility envelope.  It is a status,
#: not a capability: it never carries a tool name as authority.
LEGACY_PENDING_EXPIRED_STATUS = "legacy_pending_expired"
LEGACY_PENDING_EXPIRED_MESSAGE = (
    "⚠️ انتهى الأمر المعلّق من النظام القديم ولم يُنفّذ، ولم تُخصم أي وحدة من رصيد العيادة. "
    "يرجى تجهيز الإجراء من جديد ومراجعته ثم تأكيده من بطاقة المعاينة المعتمدة."
)
LEGACY_PENDING_REPLAY_EXPIRED_MESSAGE = (
    "⚠️ انتهى الأمر المعلّق من النظام القديم ولم يُنفّذ، "
    "ولم تُخصم أي وحدة إضافية لهذه الإعادة من رصيد العيادة. "
    "يرجى تجهيز الإجراء من جديد ومراجعته ثم تأكيده من بطاقة المعاينة المعتمدة."
)

#: A short text acknowledgement that is not bound to a current, scoped durable
#: run is answered locally.  It is zero-charge and never prepares a draft.
UNBOUND_ACK_STATUS = "confirmation_not_applied"
UNBOUND_ACK_MESSAGE = (
    "التأكيد النصي لا ينفّذ إجراءً ولا يحفظ بيانات، ولم تُخصم أي وحدة لهذا الطلب. "
    "يرجى مراجعة بطاقة المعاينة المعتمدة وتأكيد الإجراء من هناك."
)

#: Keys that mark a pending pointer as a *current* server-bound durable draft,
#: written by the app for durable create_patient and other write tools.
CURRENT_DURABLE_POINTER_KEYS = ("action_id", "draft_id")


def is_legacy_cutover_active() -> bool:
    """True only when the local transitional cutover version is ``durable-v1``."""
    return get_assistant_legacy_cutover_version() == LEGACY_CUTOVER_VERSION_DURABLE


def is_current_durable_pending(pending: Optional[Dict[str, Any]]) -> bool:
    """True only for a pointer that claims a current server-bound durable draft.

    Such a pointer is owned by the durable flow (preview / cancel / collection)
    and must not be consumed by the legacy cutover boundary.  The caller still
    validates the binding against the durable store; this is the cheap,
    in-memory first pass used by both the replay and text-ack call sites.
    """
    if not isinstance(pending, dict):
        return False
    return any(
        isinstance(pending.get(key), (str, int)) and bool(pending.get(key))
        for key in CURRENT_DURABLE_POINTER_KEYS
    )


def _canonical_tool(value: Any) -> Optional[str]:
    """Map an informational tool name to a canonical catalog tool, or omit it.

    An arbitrary string from an in-memory pointer/receipt is never echoed as
    authority (D16/D28): only names that resolve through the approved tool
    catalog survive, otherwise the metadata is left out entirely.
    """
    from backend.services.ai_quota_service import AIQuotaService

    return AIQuotaService._safe_tool(value)


def _default_state_manager():
    from backend.ai.agent.state_manager import state_manager

    return state_manager


def pop_legacy_pending(
    *,
    tenant_id: Any,
    user_id: Any,
    session_manager: Optional[Any] = None,
    expected_pointer: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Remove the legacy in-memory pending pointer for exactly one tenant/user.

    Returns a copy of the cleared metadata (content-free, diagnostic-safe), or
    ``None``.  Both identifiers are required, so a missing/anonymous scope can
    never clear another user's pending.  No durable state is written.

    When ``expected_pointer`` is supplied (the exact object a caller inspected
    before its awaited DB checks), the end is a compare-and-clear: a pointer
    replaced in the meantime is never erased.  Direct pure-boundary callers that
    omit it keep the existing scoped pop.
    """
    if tenant_id is None or user_id is None:
        return None
    manager = session_manager or _default_state_manager()
    if expected_pointer is not None:
        if not hasattr(manager, "clear_pending_confirmation_if_unchanged"):
            return None  # a substitute manager cannot prove identity: be conservative
        if manager.clear_pending_confirmation_if_unchanged(
            tenant_id, user_id, expected_pointer
        ):
            return dict(expected_pointer)
        return None
    if hasattr(manager, "pop_pending_confirmation"):
        pending = manager.pop_pending_confirmation(tenant_id, user_id)
    else:  # defensive fallback for a substitute manager in focused tests
        session = manager.get_session(tenant_id, user_id)
        pending = session.pending_confirmation
        if pending is not None:
            manager.update_session(tenant_id, user_id, {"pending_confirmation": None})
    return dict(pending) if isinstance(pending, dict) else None


def build_legacy_pending_expired_response(
    pending: Optional[Dict[str, Any]] = None,
    *,
    replayed: bool = False,
    request_status: Optional[str] = None,
) -> AIQueryResponse:
    """Build a truthful, compatible expiry envelope for an old client.

    The shape matches the existing preview-only reply (``tool='response'``,
    ``risk_level=CONFIRMATION_REQUIRED``, ``success=True`` for a handled turn),
    and adds an explicit, machine-readable expiry status.  ``pending_tool`` is
    informational metadata only — it is never a confirmation or write claim,
    and is included only when it maps to an approved catalog tool.  On a replay
    the quota wording is scoped to *this* turn: original eligible historical
    usage may already have been consumed and is never restated or reset.
    """
    data: Dict[str, Any] = {
        "status": LEGACY_PENDING_EXPIRED_STATUS,
        "action_state": LEGACY_PENDING_EXPIRED_STATUS,
        "request_status": request_status or LEGACY_PENDING_EXPIRED_STATUS,
        "legacy_pending_expired": True,
        "expired": True,
        "executed": False,
        "required_confirmation": True,
        "saved": False,
        "approved": False,
        "replayed": bool(replayed),
    }
    if isinstance(pending, dict):
        tool = _canonical_tool(pending.get("tool"))
        if tool:
            data["pending_tool"] = tool
    message = (
        LEGACY_PENDING_REPLAY_EXPIRED_MESSAGE
        if replayed
        else LEGACY_PENDING_EXPIRED_MESSAGE
    )
    return AIQueryResponse(
        success=True,
        tool="response",
        message=message,
        risk_level="CONFIRMATION_REQUIRED",
        data=data,
    )


def build_unbound_ack_response(*, replayed: bool = False) -> AIQueryResponse:
    """Zero-charge compatible reply for a short text acknowledgement with no
    current, correlated authority.

    Used when a bare ``نعم``/``لا`` repeats after a restart or when the user has
    a live current durable draft that a text token cannot confirm.  It never
    falls through to provider/quota/intent/draft preparation, never clears a
    current durable pointer, echoes no tool name and writes nothing durable.
    """
    data: Dict[str, Any] = {
        "status": UNBOUND_ACK_STATUS,
        "saved": False,
        "approved": False,
        "executed": False,
        "required_confirmation": True,
        "replayed": bool(replayed),
    }
    return AIQueryResponse(
        success=True,
        tool="response",
        message=UNBOUND_ACK_MESSAGE,
        risk_level="CONFIRMATION_REQUIRED",
        data=data,
    )


def expire_legacy_pending_for_turn(
    *,
    tenant_id: Any,
    user_id: Any,
    session_manager: Optional[Any] = None,
    replayed: bool = False,
    request_status: Optional[str] = None,
    expected_pointer: Optional[Dict[str, Any]] = None,
) -> Optional[AIQueryResponse]:
    """Return an expiry envelope if the cutover is active and a pending exists.

    Otherwise return ``None`` so the caller keeps its supported behaviour.  The
    *caller* is responsible for proving the pending is a legacy pointer (not a
    current scoped durable binding) and, on replay, that it is correlated with
    the old receipt by exact parent/reference.  This function performs no write
    outside the in-memory legacy pointer.  Passing ``expected_pointer`` makes the
    end a compare-and-clear of the exact inspected object.
    """
    if not is_legacy_cutover_active():
        return None
    legacy_pending = pop_legacy_pending(
        tenant_id=tenant_id,
        user_id=user_id,
        session_manager=session_manager,
        expected_pointer=expected_pointer,
    )
    if legacy_pending is None:
        return None
    return build_legacy_pending_expired_response(
        legacy_pending, replayed=replayed, request_status=request_status
    )
