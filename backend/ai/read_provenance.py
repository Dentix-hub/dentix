"""Typed provenance and actor/patient-scoped projection for AI read facades (T032).

SECURITY CRITICAL (D12/D16, A06):

* Every value projected here comes from an authoritative backend service.  This
  module never recalculates a ledger, a commission or a price: it only converts
  an already-authoritative value into an exact, JSON-safe envelope.
* Money is rendered as an exact decimal string.  No float arithmetic and no
  ``toFixed``-style rounding is performed, so ``0``, ``0.10`` and a missing
  value remain visibly distinct cases.
* Fields are projected through the actor's server-side permission and through
  patient visibility.  A clinic-wide financial field never reaches a client
  payload, restored history or model-facing text when the actor is not
  authorized for it.  Restrictive defaults are used when the source or the
  patient identity is missing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from backend.core.money import quantize_money
from backend.core.permissions import Permission, has_permission

# Value states.  Kept as closed strings so the UI can render each case distinctly.
STATE_OK = "ok"
STATE_ZERO = "zero"
STATE_MISSING = "missing"
STATE_UNAVAILABLE = "unavailable"
STATE_REDACTED = "permission_redacted"
STATE_UNKNOWN = "unknown"
STATE_AMBIGUOUS = "ambiguous"

# Canonical source identifier and definition version per read tool.  These are
# descriptions of the server service that produced the value, never a claim
# that a fixed sample is a real clinic report.
_READ_SOURCES: Dict[str, Tuple[str, Optional[str]]] = {
    "get_patient_file": ("patient_visibility_service:patient_file", "patient-file-read-v1"),
    "search_patients": ("patient_visibility_service:search", "patient-search-read-v1"),
    # PatientService computes a bilateral (treatments - payments) aggregate in
    # Python; it does not call FinanceSummaryService.get_current_patient_debt.
    "get_patients_with_balance": (
        "patient_service:bilateral_balance_aggregate",
        "patient-balance-read-v1",
    ),
    "get_financial_record": ("finance_summary_v2:current_patient_debt", "finance-summary-v2"),
    # No AppointmentService exists in these handlers: visibility service plus
    # tenant-scoped repository queries are the real source.
    "get_appointments": ("appointment_repository:tenant_visible_rows", "appointment-read-v1"),
    "find_available_slots": ("appointment_repository:availability", "appointment-slots-v1"),
    "get_procedure_price": ("pricing_service:default_price_list", "pricing-catalog-read-v1"),
    "get_procedures_list": ("pricing_service:default_price_list", "pricing-catalog-read-v1"),
    "get_dashboard_stats": ("analytics_service:dashboard", "analytics-read-v1"),
    # These three wrappers read legacy rows directly; they are NOT Finance V2
    # services.  Disclose the source that actually produced the value instead of
    # attributing it to FinanceSummaryService (T032 corrective review).
    "get_today_payments": ("payment_repository:server_local_day_rows", "payment-rows-read-v1"),
    "get_expenses": ("expense_repository:manual_expense_rows", "expense-rows-read-v1"),
    "get_clinic_info": ("analytics_service:clinic_summary", "clinic-info-read-v1"),
    "get_users_list": ("user_repository:tenant_rows", "tenant-users-read-v1"),
    "get_ai_stats": ("analytics_service:ai_usage", "ai-usage-read-v1"),
    "get_doctor_ranking": ("analytics_service:doctor_ranking", "analytics-report-read-v1"),
    "compare_periods": ("analytics_service:period_comparison", "analytics-report-read-v1"),
    "get_top_procedures": ("analytics_service:procedure_ranking", "analytics-report-read-v1"),
    "get_revenue_trend": ("analytics_service:collections_trend", "analytics-report-read-v1"),
    "get_lab_orders": ("clinical_service:lab_orders+patient_visibility", "clinical-read-v1"),
    "get_recent_treatments": ("clinical_service:treatments+patient_visibility", "clinical-read-v1"),
    "get_subscription_info": ("subscription_service:entitlements", "subscription-read-v1"),
    "list_my_knowledge": ("knowledge_service:tenant_memory", "knowledge-read-v1"),
    "summarize_patient": ("patient_visibility_service:clinical_summary", "patient-summary-read-v1"),
}

# Policy actually required by the server to see the projected value.  This is
# documentation/provenance only: RBAC remains enforced by ToolExecutor.
_READ_POLICIES: Dict[str, str] = {
    "get_patient_file": "PATIENT_READ",
    "search_patients": "PATIENT_SEARCH",
    "get_patients_with_balance": "RECEIVABLE_READ",
    "get_financial_record": "RECEIVABLE_READ",
    "get_appointments": "APPOINTMENT_READ",
    "find_available_slots": "APPOINTMENT_READ",
    "get_procedure_price": "REPORT_READ",
    "get_procedures_list": "REPORT_READ",
    "get_dashboard_stats": "REPORT_READ",
    "get_today_payments": "PAYMENT_READ",
    "get_expenses": "EXPENSE_READ",
    "get_clinic_info": "SYSTEM_CONFIG",
    "get_users_list": "SYSTEM_CONFIG",
    "get_ai_stats": "SYSTEM_CONFIG",
    "get_doctor_ranking": "REPORT_READ",
    "compare_periods": "REPORT_READ",
    "get_top_procedures": "REPORT_READ",
    "get_revenue_trend": "REPORT_READ",
    "get_lab_orders": "CLINICAL_READ",
    "get_recent_treatments": "CLINICAL_READ",
    "get_subscription_info": "SYSTEM_CONFIG",
    "list_my_knowledge": "SYSTEM_CONFIG",
    "summarize_patient": "PATIENT_READ",
}

# Fields whose values are financial.  They are removed from nested projections
# for actors without the matching server-side permission, including per-patient
# treatment cost (a doctor has PATIENT_READ but not RECEIVABLE_READ).
_FINANCE_FIELDS = frozenset(
    {
        "total_cost",
        "total_invoiced",
        "total_paid",
        "remaining",
        "balance",
        "total_due",
        "total_outstanding",
        "period_revenue",
        "revenue",
        "price",
        "final_price",
        "price_list_price",
        "amount",
        "cost",
        "commission",
        "doctor_dues",
        "staff_dues",
        "net_operational_result",
        "collected",
        "invoiced",
        "by_category",
        "payments",
        "expenses",
        "ranking",
        "trend",
        "top_procedures",
        "income",
        "deductions",
        "obligations",
        "total",
    }
)

# Bounded field projection.  An actor who is not authorized for a read's finance
# fields receives ONLY the keys below (plus the server-owned metadata rebuilt in
# project_read_result).  This is an allow-list, not a name blacklist: a new or
# renamed finance field fails closed instead of leaking through `data`, `total`,
# `period1`, a free-text `message` or nested provenance.  Identity collections
# survive, with their nested finance fields stripped separately.
_META_KEYS = frozenset(
    {
        "provenance",
        "display",
        "missing_data",
        "missing_fields",
        "redacted_fields",
        "unavailable_fields",
        "unavailable",
        "clarification_needed",
        "candidates",
        "success",
        "multiple",
        "multiple_patients",
        "ambiguous",
    }
)
_IDENTITY_KEYS = frozenset(
    {
        "id",
        "patient_id",
        "name",
        "patient_name",
        "phone",
        "age",
        "clinic_timezone",
        "date",
        "time",
        "duration_minutes",
        "count",
        "patients",
        "patient",
        "recent_treatments",
        "treatments",
        "orders",
        "appointments",
        "summary_data",  # clinical summary; nested finance stripped separately
    }
)
_CLINICAL_KEYS = frozenset(
    {
        "work_type",
        "procedure",
        "diagnosis",
        "medical_history",
        "history",
        "notes",
        "suggestions_only",
        "period",
        "status",
        "message",
        "suggestions",
    }
)

# Reads whose whole payload is finance-wide: a clinical actor without the tool's
# finance permission must receive none of the raw content (only metadata + a
# redacted notice).  Patient-bound reads keep their clinical content and only
# strip the financial sub-fields.
_FINANCE_WIDE_TOOLS = frozenset(
    {
        "get_financial_record",
        "get_patients_with_balance",
        "get_today_payments",
        "get_expenses",
        "get_dashboard_stats",
        "get_doctor_ranking",
        "compare_periods",
        "get_top_procedures",
        "get_revenue_trend",
        "get_procedure_price",
        "get_procedures_list",
    }
)

# Statuses that are authoritative when supplied by the server handler and must
# never be overwritten with an assumed ``ok`` by the projection layer.
_AUTHORITATIVE_STATUSES = frozenset(
    {STATE_REDACTED, STATE_AMBIGUOUS, STATE_MISSING, STATE_UNAVAILABLE}
)

# Patient-bound reads whose nested rows carry per-patient cost.  A clinical actor
# keeps the clinical content but never the finance sub-fields.  This is the single
# definition of "finance-sensitive read" reused by projection and by the stored
# result recheck — no parallel policy table.
_FINANCE_BOUND_READS = frozenset(
    {
        "summarize_patient",
        "get_patient_file",
        "get_recent_treatments",
        "get_lab_orders",
    }
)


def is_finance_sensitive_read(tool_name: Optional[str]) -> bool:
    """True when a read facade can expose role-sensitive financial values."""
    return tool_name in _FINANCE_WIDE_TOOLS or tool_name in _FINANCE_BOUND_READS


REDACTED_MESSAGE_AR = "تم حذف البيانات المالية غير المصرح بها لهذا الدور."
REDACTED_MESSAGE_EN = "Financial data not authorized for this role has been redacted."
UNAVAILABLE_MESSAGE_AR = "المصدر غير متاح حالياً؛ لا توجد قيمة مؤكدة."
MISSING_PATIENT_MESSAGE_AR = "لم يتم تحديد مريض واحد؛ لا يوجد ملخص مؤكد."


def utc_now_iso() -> str:
    """Retrieved-at marker in UTC, always ISO-8601 with an explicit Z."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_provenance(
    tool_name: str,
    *,
    source: Optional[str] = None,
    definition_version: Optional[str] = None,
    period: Optional[Dict[str, Any]] = None,
    policy: Optional[str] = None,
    status: str = STATE_OK,
    source_refs: Optional[List[Dict[str, Any]]] = None,
    missing_fields: Optional[List[str]] = None,
    redacted_fields: Optional[List[str]] = None,
    unavailable_fields: Optional[List[str]] = None,
    retrieved_at: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a typed provenance block.  No free text or nested entity payloads."""
    default_source, default_version = _READ_SOURCES.get(tool_name, ("unknown_read_source", None))
    provenance: Dict[str, Any] = {
        "tool": tool_name,
        "source": source or default_source,
        "definition_version": definition_version or default_version,
        "policy": policy or _READ_POLICIES.get(tool_name, "UNKNOWN"),
        "retrieved_at": retrieved_at or utc_now_iso(),
        "status": status,
        "source_refs": list(source_refs or []),
    }
    if period is not None:
        provenance["period"] = dict(period)
    if missing_fields:
        provenance["missing_fields"] = list(missing_fields)
    if redacted_fields:
        provenance["redacted_fields"] = list(redacted_fields)
    if unavailable_fields:
        provenance["unavailable_fields"] = list(unavailable_fields)
    if detail:
        provenance["detail"] = dict(detail)
    provenance["unavailable"] = status == STATE_UNAVAILABLE
    return provenance


def money_envelope(
    value: Any,
    *,
    authorized: bool = True,
    currency: Optional[str] = "EGP",
    source: Optional[str] = None,
) -> Dict[str, Any]:
    """Project an authoritative money value into an exact-string envelope.

    ``None``/blank means missing; a decimal string keeps its exact cents; a
    genuine zero is reported as ``zero`` (never as missing); unauthorized or
    unparseable values are reported without echoing the raw value back.
    """
    envelope: Dict[str, Any] = {
        "state": STATE_MISSING,
        "value": None,
        "currency": currency if authorized else None,
    }
    if source:
        envelope["source"] = source
    if not authorized:
        envelope["state"] = STATE_REDACTED
        return envelope
    if value is None or (isinstance(value, str) and not value.strip()):
        return envelope
    if isinstance(value, bool):
        envelope["state"] = STATE_UNKNOWN
        return envelope
    if isinstance(value, (dict, list, tuple, set)):
        envelope["state"] = STATE_UNKNOWN
        return envelope
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, ArithmeticError):
        envelope["state"] = STATE_UNKNOWN
        return envelope
    if not parsed.is_finite():
        envelope["state"] = STATE_UNAVAILABLE
        return envelope
    try:
        exact = quantize_money(parsed)
    except (InvalidOperation, ValueError, ArithmeticError):
        envelope["state"] = STATE_UNKNOWN
        return envelope
    envelope["state"] = STATE_ZERO if exact == 0 else STATE_OK
    envelope["value"] = f"{exact:.2f}"
    return envelope


def text_envelope(
    value: Any,
    *,
    authorized: bool = True,
) -> Dict[str, Any]:
    """Project a non-money scalar, keeping unknown/missing/redacted distinct."""
    if not authorized:
        return {"state": STATE_REDACTED, "value": None}
    if value is None or value == "" or value == "None":
        return {"state": STATE_MISSING, "value": None}
    if isinstance(value, bool):
        return {"state": STATE_UNKNOWN, "value": None}
    if isinstance(value, (dict, list, tuple, set)):
        return {"state": STATE_UNKNOWN, "value": None}
    return {"state": STATE_OK, "value": value}


def _role_of(user: Any) -> str:
    role = getattr(user, "role", None)
    if hasattr(role, "value"):
        role = role.value
    return str(role).strip().lower() if role else "guest"


def finance_authorized(tool_name: str, user: Any) -> bool:
    """Server-side permission for the finance fields of a read facade."""
    policy = _READ_POLICIES.get(tool_name)
    required = {
        "RECEIVABLE_READ": Permission.RECEIVABLE_READ,
        "PAYMENT_READ": Permission.PAYMENT_READ,
        "EXPENSE_READ": Permission.EXPENSE_READ,
        "REPORT_READ": Permission.REPORT_READ,
    }.get(policy or "")
    if required is None:
        # Patient-bound reads expose per-patient cost; a clinical actor without
        # RECEIVABLE_READ must not receive it even though PATIENT_READ is present.
        return has_permission(_role_of(user), Permission.RECEIVABLE_READ)
    return has_permission(_role_of(user), required)


def _patient_ids_in(result: Any) -> List[int]:
    ids: List[int] = []
    if not isinstance(result, dict):
        return ids
    patient = result.get("patient")
    if isinstance(patient, dict) and isinstance(patient.get("id"), int):
        ids.append(patient["id"])
    if isinstance(result.get("patient_id"), int):
        ids.append(result["patient_id"])
    for item in result.get("patients") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            ids.append(item["id"])
    return ids


def _strip_unauthorized_finance(value: Any) -> Any:
    """Recursively drop finance fields from a projected nested payload."""
    if isinstance(value, dict):
        return {k: _strip_unauthorized_finance(v) for k, v in value.items() if k not in _FINANCE_FIELDS}
    if isinstance(value, list):
        return [_strip_unauthorized_finance(v) for v in value]
    return value


def project_read_result(
    tool_name: str,
    result: Any,
    *,
    user: Any = None,
    patient_authorized: bool = True,
    authorized_patient_ids: Optional[set[int]] = None,
) -> Dict[str, Any]:
    """Project a raw read-tool result into a safe, source-backed client payload.

    The original result dict is never mutated.  Projection is server-owned and
    happens once, before the model-facing text, the client response, the
    encrypted history and any restored result are built.  For an actor who is
    not authorized for a read's finance fields the raw payload is replaced by a
    *bounded allow-list* (metadata + identity + clinical content), so finance
    values cannot leak through `total`, `period1`/`period2`, `data`, a free-text
    `message`, `status` or nested provenance.  Authoritative provenance/status,
    source refs, display envelopes, policy, source identifiers and retrieval
    times from the handler are preserved, never overwritten with assumptions.
    """
    if not isinstance(result, dict):
        return {
            "message": MISSING_PATIENT_MESSAGE_AR,
            "success": False,
            "provenance": build_provenance(tool_name, status=STATE_UNAVAILABLE),
            "display": {},
            "missing_data": ["result"],
            "unavailable_fields": ["result"],
            "redacted_fields": [],
        }

    if tool_name not in _READ_SOURCES:
        return {key: value for key, value in result.items() if not str(key).startswith("_")}

    is_finance = is_finance_sensitive_read(tool_name)
    may_see_finance = finance_authorized(tool_name, user) if is_finance else True

    # Patient visibility is an explicit set of ids already verified by the real
    # caller's visibility service, never a boolean inferred from mere presence
    # of an id.  When no set is supplied (pure helper tests / trusted reads),
    # fall back to the caller's boolean authorization of the patient rows.
    result_patient_ids = _patient_ids_in(result)
    if authorized_patient_ids is not None:
        visible_ids = {pid for pid in result_patient_ids if pid in authorized_patient_ids}
    else:
        visible_ids = set(result_patient_ids) if patient_authorized else set()
    if set(result_patient_ids) - visible_ids:
        return {
            "success": False,
            "message": MISSING_PATIENT_MESSAGE_AR,
            "provenance": build_provenance(tool_name, status=STATE_REDACTED),
            "display": {},
            "redacted_fields": ["patient"],
        }
    may_see_patient = bool(visible_ids)

    # Authoritative provenance from the handler is kept verbatim; derived source
    # refs are merged (never used to drop the accurate refs the handler set).
    raw_prov = result.get("provenance")
    authoritative = isinstance(raw_prov, dict) and bool(raw_prov)
    provenance: Dict[str, Any] = dict(raw_prov) if authoritative else {}
    incoming_status = provenance.get("status") if authoritative else None

    derived_refs: List[Dict[str, Any]] = [{"kind": "patient", "id": pid} for pid in sorted(visible_ids)]
    for key, kind in (("recent_treatments", "treatment"), ("treatments", "treatment")):
        for item in result.get(key) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), int):
                derived_refs.append({"kind": kind, "id": item["id"]})
    seen: set[tuple[str, int]] = set()
    unique_refs: List[Dict[str, Any]] = []
    for ref in list(provenance.get("source_refs") or []) + derived_refs:
        if not isinstance(ref, dict) or ref.get("kind") is None or not isinstance(ref.get("id"), int):
            continue
        key = (ref["kind"], ref["id"])
        if key not in seen:
            seen.add(key)
            unique_refs.append(ref)

    multiple = bool(result.get("multiple") or result.get("multiple_patients") or result.get("ambiguous"))
    unavailable_signal = bool(
        result.get("unavailable")
        or (authoritative and provenance.get("unavailable"))
        or result.get("integration_status") == "not_configured"
    )

    if not may_see_finance and tool_name in _FINANCE_WIDE_TOOLS:
        display_fields = (
            "total", "total_cost", "total_invoiced", "total_paid", "remaining",
            "balance", "total_due", "total_outstanding", "period_revenue",
            "revenue", "price", "amount",
        )
        raw_display = result.get("display")
        raw_display = raw_display if isinstance(raw_display, dict) else {}
        display = {
            field: money_envelope(None, authorized=False)
            for field in display_fields if field in result or field in raw_display
        }
        safe = {
            "success": result.get("success", True),
            "message": REDACTED_MESSAGE_AR,
            "message_en": REDACTED_MESSAGE_EN,
            "display": display,
            "provenance": build_provenance(tool_name, status=STATE_REDACTED),
            "redacted_fields": sorted({*display, "message"}),
        }
        if "patients" in result:
            safe["patients"] = []
        if tool_name == "get_dashboard_stats":
            for field in ("total_patients", "new_patients", "period_appointments"):
                if type(result.get(field)) is int:
                    safe[field] = result[field]
        return safe

    # ---- bounded projection for actors denied the finance fields ------------
    dropped_fields: List[str] = []
    if not may_see_finance:
        allowed = _META_KEYS | _IDENTITY_KEYS
        if tool_name not in _FINANCE_WIDE_TOOLS:
            # Patient-bound clinical reads keep their legitimate non-financial
            # content (including clinical negation), never only the display.
            allowed = allowed | _CLINICAL_KEYS
        dropped_fields = [key for key in result if key not in allowed and not key.startswith("_")]
        projected: Dict[str, Any] = {
            k: v for k, v in result.items() if k in allowed and not k.startswith("_")
        }
        for key in (
            "patient",
            "patients",
            "recent_treatments",
            "treatments",
            "orders",
            "summary_data",
        ):
            if key in projected:
                projected[key] = _strip_unauthorized_finance(projected[key])
        if tool_name in _FINANCE_WIDE_TOOLS and dropped_fields:
            projected["message"] = REDACTED_MESSAGE_AR
            projected["message_en"] = REDACTED_MESSAGE_EN
    else:
        # Authorized reads copy the raw result verbatim (internal underscore
        # keys are still filtered, as in the accepted base).
        projected = {k: v for k, v in result.items() if not k.startswith("_")}

    # ---- status: authoritative explicit states win over assumptions --------
    if unavailable_signal:
        status = STATE_UNAVAILABLE
    elif multiple:
        status = STATE_AMBIGUOUS
    elif incoming_status in _AUTHORITATIVE_STATUSES:
        status = incoming_status
    elif not may_see_finance and dropped_fields:
        status = STATE_REDACTED
    elif incoming_status == STATE_OK:
        status = STATE_OK
    else:
        status = STATE_OK

    redacted_fields: List[str] = list(result.get("redacted_fields") or [])
    if authoritative:
        redacted_fields += list(provenance.get("redacted_fields") or [])
    redacted_fields += dropped_fields
    if tool_name in _FINANCE_WIDE_TOOLS and dropped_fields and "message" not in redacted_fields:
        redacted_fields.append("message")
    missing_fields: List[str] = list(result.get("missing_fields") or result.get("missing_data") or [])
    if authoritative:
        missing_fields += list(provenance.get("missing_fields") or [])
    unavailable_fields: List[str] = list(result.get("unavailable_fields") or [])
    if authoritative:
        unavailable_fields += list(provenance.get("unavailable_fields") or [])

    # ---- display: enrich the handler's envelopes, never overwrite them ------
    display: Dict[str, Any] = dict(result.get("display") or {})
    for field in ("total_cost", "total_invoiced", "total_paid", "remaining", "balance",
                  "total_due", "total_outstanding", "period_revenue", "revenue",
                  "price", "total", "amount"):
        if field in result and field not in display:
            if may_see_finance and field in {"total_due", "balance", "remaining"}:
                missing_fields.append(field)
            display[field] = money_envelope(result.get(field), authorized=may_see_finance)
        elif field in result and not may_see_finance:
            existing = display.get(field)
            # A handler-supplied envelope that still carries a raw value (or a
            # raw non-envelope value) must be redacted for a denied actor rather
            # than trusted as-is.
            if not isinstance(existing, dict) or existing.get("value") is not None:
                display[field] = money_envelope(None, authorized=False)
                if field not in redacted_fields:
                    redacted_fields.append(field)
    for field in ("patient_name", "name", "procedure"):
        if field in result and field not in display:
            display[field] = text_envelope(result.get(field), authorized=may_see_patient)
    if multiple:
        display["summary"] = {
            "state": STATE_AMBIGUOUS,
            "value": None,
            "message": MISSING_PATIENT_MESSAGE_AR,
        }
    elif not visible_ids and tool_name in {"get_patient_file", "get_financial_record", "summarize_patient"}:
        display.setdefault("summary", {
            "state": STATE_MISSING,
            "value": None,
            "message": MISSING_PATIENT_MESSAGE_AR,
        })

    # ---- provenance: preserve authoritative metadata ------------------------
    if not authoritative:
        provenance = build_provenance(tool_name)
    else:
        provenance.setdefault("tool", tool_name)
        provenance.setdefault("retrieved_at", utc_now_iso())
        provenance.setdefault("policy", _READ_POLICIES.get(tool_name, "UNKNOWN"))
    provenance["status"] = status
    provenance["source_refs"] = unique_refs
    if missing_fields:
        provenance["missing_fields"] = sorted(set(missing_fields))
    if redacted_fields:
        provenance["redacted_fields"] = sorted(set(redacted_fields))
    if unavailable_fields:
        provenance["unavailable_fields"] = sorted(set(unavailable_fields))
    provenance["unavailable"] = status == STATE_UNAVAILABLE

    projected["provenance"] = provenance
    projected["display"] = display
    projected["missing_data"] = sorted(set(missing_fields))
    projected["redacted_fields"] = sorted(set(redacted_fields))
    projected["unavailable_fields"] = sorted(set(unavailable_fields))
    projected["unavailable"] = status == STATE_UNAVAILABLE
    if multiple:
        projected["ambiguous"] = True
    return projected


def _redact_money_envelopes(value: Any) -> Any:
    """Recursively replace still-valued money envelopes with a redacted envelope.

    Money envelopes are the only display entries that carry a ``currency`` key;
    text envelopes (name, history, status) are preserved so a clinical actor keeps
    the non-financial content of a patient-bound read.  This closes the gap where
    a result projected while the actor was finance-authorized kept raw values in
    nested ``display`` lists (e.g. ``treatment_costs``).
    """
    if isinstance(value, dict):
        if (
            value.get("state") in {STATE_OK, STATE_ZERO}
            and value.get("value") is not None
            and "currency" in value
        ):
            return money_envelope(None, authorized=False)
        return {k: _redact_money_envelopes(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_money_envelopes(v) for v in value]
    return value


def recheck_stored_read_for_actor(
    tool_name: Optional[str],
    stored: Any,
    *,
    user: Any = None,
    authorized_patient_ids: Optional[set[int]] = None,
) -> Any:
    """Re-apply the CURRENT actor's permissions to an already stored read result.

    Called only on read paths (GET conversation/request, idempotent replay and
    provider-facing history assembly); it never re-dispatches a tool or touches
    a live provider.  The tool identifier comes from server-owned
    ``AssistantRequestRun.execution_receipt_refs`` — never from the client, the
    stored message text or a formatter flag.

    Backward compatibility / provenance rules:
    * Results without a recognized read-tool identifier (pre-T032 rows, chat
      responses, action drafts) lack tool provenance and are returned unchanged.
    * An actor still authorized for the read keeps the exact stored projection;
      this avoids re-wrapping or reordering an already authoritative payload.
    * Re-projection is deliberately monotonic toward LESS disclosure: a result
      that was redacted at write time cannot be un-redacted by a later role with
      more permission (the raw value was never stored).
    * Patient visibility was already verified by the caller for the returned id
      set; a caller that has none passes ``None`` and the server uses the
      verified ids present in the stored result.
    """
    if not isinstance(stored, dict) or not is_finance_sensitive_read(tool_name):
        return stored
    if finance_authorized(tool_name, user):
        return stored
    projected = project_read_result(
        tool_name,
        stored,
        user=user,
        patient_authorized=True,
        authorized_patient_ids=authorized_patient_ids,
    )
    if isinstance(projected, dict):
        projected["display"] = _redact_money_envelopes(projected.get("display") or {})
    return projected


def safe_stored_message_for_actor(
    tool_name: Optional[str], message: str, *, user: Any = None
) -> str:
    """Return a role-safe rendering of a stored assistant message.

    Finance-wide reads build their assistant text from the authoritative value,
    so a past message from a now-unauthorized actor must not echo it back.  Only
    finance-wide tools with a recorded tool identifier are affected; all other
    messages (including clinical negation and non-financial reads) are unchanged.
    """
    if not isinstance(message, str) or tool_name not in _FINANCE_WIDE_TOOLS:
        return message
    if finance_authorized(tool_name, user):
        return message
    return REDACTED_MESSAGE_AR


__all__ = [
    "STATE_OK",
    "STATE_ZERO",
    "STATE_MISSING",
    "STATE_UNAVAILABLE",
    "STATE_REDACTED",
    "STATE_UNKNOWN",
    "STATE_AMBIGUOUS",
    "build_provenance",
    "money_envelope",
    "text_envelope",
    "finance_authorized",
    "is_finance_sensitive_read",
    "project_read_result",
    "recheck_stored_read_for_actor",
    "safe_stored_message_for_actor",
    "utc_now_iso",
]
