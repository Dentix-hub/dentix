"""Canonical AI Assistant Application Service (T020 / Slice A04 / SPEC §1, §2, §3, §8).

Coordinates:
- Authenticated tenant + owner scoping with PostgreSQL RLS (`rls.tenant_id`, `rls.user_id`).
- Authoritative patient visibility & conversation scope enforcement (server-stored history).
- T016 context sanitization & local identity resolution.
- T017/T018/T019 ProviderGateway + capacity + atomic quota reservation chain (zero DB locks across I/O).
- Fail-closed encrypted product result & action-draft persistence (`assistant_storage`) and replay
  across fresh workers without re-dispatch, extra clinic charges, or duplicate writes.
- Strict no-write-from-LLM-suggestion / no-textual-confirmation execution invariant.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.ai.errors import AIException, AIValidationError
from backend.ai.executor import ToolExecutor
from backend.ai.read_provenance import (
    recheck_stored_read_for_actor,
    safe_stored_message_for_actor,
)
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.privacy.context_resolver import ContextResolver, PatientResolution
from backend.ai.security.sanitizer import AISanitizer
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
from backend.ai.tools.security import get_tool_risk
from backend.ai.validation_layer import AIValidationLayer
from backend.core.security import (
    DecryptionError,
    EncryptionError,
    get_assistant_content_encryption,
)
from backend.models.ai_accounting import AIReservation, ReservationStatus
from backend.models.assistant import (
    CONVERSATION_RETENTION_DAYS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
    default_diagnostic_expires_at,
)
from backend.schemas.ai import AIQueryResponse
from backend.schemas.assistant_conversations import (
    AssistantActionDraftPreview,
    AssistantSourceRef,
    AssistantTurnResult,
    ConversationSendRequest,
)
from backend.services.ai_quota_service import (
    AIQuotaExhaustedError,
    AIQuotaService,
    IdempotencyConflictError,
    QuotaSettlementEvidence,
    QuotaSettlementOutcome,
    ScopeMismatchError,
)
from backend.services.assistant_conversations_service import (
    _bind_postgres_rls_context,
    _extract_public_source_refs,
    _merge_message_source_refs,
    _require_tenant_and_user,
    _validate_and_canonicalize_source_refs,
    is_message_provider_excluded,
)
from backend.services.assistant_rollout_service import (
    evaluate_assistant_emergency_block,
    evaluate_assistant_surface_access,
    raise_assistant_rollout_http_error,
)
from backend.services.assistant_storage import (
    persisted_message_anchor,
    read_assistant_draft_parameters,
    read_assistant_message_content,
    store_assistant_action_draft,
    store_assistant_message,
)
from backend.services.visibility_service import get_visibility_service

logger = logging.getLogger(__name__)

_LOCAL_SENTINEL = "local_none"
_MAX_HISTORY_MESSAGES = 10
_MAX_HISTORY_CHARS = 12000
TURN_PAYLOAD_MARKER = "__dentix_turn_payload_v1"
_VALID_RISK_LEVELS = frozenset({"SAFE", "LOW", "MEDIUM", "HIGH", "CRITICAL", "CONFIRMATION_REQUIRED"})
_OP_RUN_PREFIXES = {
    "conversation_send": "send",
    "ai_chat": "chat",
    "action_transition": "act",
}
_CONFIRMATION_WORDS = frozenset(
    {"اه", "نعم", "تمام", "اوكي", "ok", "yes", "ايوه", "ايوا", "احفظ", "سجل", "confirm"}
)
_REJECTION_WORDS = frozenset({"لا", "no", "cancel", "الغاء", "إلغاء", "رجوع"})
_CONFIRMATION_FILLER = frozenset(
    {
        "من",
        "فضلك",
        "لو",
        "سمحت",
        "برجاء",
        "تأكيد",
        "تاكيد",
        "الطلب",
        "المسودة",
        "الاجراء",
        "الإجراء",
        "please",
        "it",
        "this",
        "that",
        "the",
        "action",
        "draft",
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# T029: bounded, offline authoring of an ordered compound plan from plain text.
#
# These helpers never read client proposal values. Every value that reaches a
# draft is derived from the author's own words via the same authoritative
# local parsers used by the single-action paths. Anything ambiguous, negated,
# conflicting or non-affirmative is rejected (never downgraded to a partially
# approved write). No DB access and no provider dispatch happens here.
# ---------------------------------------------------------------------------
_AUTH_COMPOUND_SPLIT_RE = re.compile(
    r"(?:ثم|،|,|;|؛|\n|\bthen\b|و(?=احجز|سجّل|سجل|أضف|اضف))",
    re.IGNORECASE,
)
_AUTH_REGISTRATION_CLAIM_RE = re.compile(
    r"(?:سجّل|سجل|أضف|اضف|إضافة|أنشئ|انشئ)\s+(?:مريض|مريضة|جديد)"
    r"|(?:register|add|create)\s+(?:a\s+)?(?:new\s+)?patient",
    re.IGNORECASE,
)
_AUTH_BOOKING_CLAIM_RE = re.compile(
    # A bare "appointment date"/"موعد" is registration metadata, not a booking action;
    # require an explicit booking verb so single-action flows keep their own handler.
    r"(?:احجز|احجِز|حجز\s+موعد|احجز\s+موعد|schedule|book\b)",
    re.IGNORECASE,
)
_AUTH_PAYMENT_CLAIM_RE = re.compile(r"(?:دفعة|دفعات|\bpay(?:ment)?\b)", re.IGNORECASE)
# A narrated/quoted request is not an author command: "المريض قال «احجز ...»",
# "the patient said 'book ...'". Presence of a quotation delimiter or a speech-reporting
# verb anywhere in a clause disqualifies the whole compound, for every clause kind.
_AUTH_REPORTED_SPEECH_RE = re.compile(
    r"«|»|\"|\b(?:said|says|told|quoted|reported|mentioned|according\s+to)\b"
    r"|(?:^|\s)(?:قال|قالت|يقول|تقول|نقلاً|ينقل|بقول)(?=\s|$|«)",
    re.IGNORECASE,
)
# The booking clause is consumed as a whole by a bounded parser (see below). These are the
# only supported constructs; a numeric minute duration maps 1:1 onto the canonical
# CreateAppointmentInput/SmartBookAppointmentInput `duration` field. Fractional or worded
# units, extra targets and unknown tokens are never silently dropped to the default slot.
_AUTH_BOOK_DATE_RE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_AUTH_BOOK_TIME_RE = re.compile(
    r"(?:الساعة|ساعة|at)\s*(?P<time>\d{1,2}(?::\d{2})?\s*"
    r"(?:صباحاً|صباحا|صباح|ص|مساءً|مساء|م|am|pm|a\.m\.|p\.m\.)?)",
    re.IGNORECASE,
)
_AUTH_BOOK_MINUTE_RE = re.compile(
    r"(?<![\d.])(\d{1,3})\s*(?:دقائق|دقيقة|دقيقه|minutes?|mins?)(?![\d.])", re.IGNORECASE
)
_AUTH_BOOK_DURATION_TOKEN_RE = re.compile(
    r"(?:لمدة|for)\s+\d{1,3}\s*(?:دقائق|دقيقة|دقيقه|minutes?|mins?)(?![\d.])",
    re.IGNORECASE,
)
# Hour-unit words are recognised but not representable as a numeric minute duration; they
# are detected on the unconsumed remainder so worded hours ("ساعتين", "two hours") clarify.
_AUTH_BOOK_HOUR_UNIT_TOKENS = frozenset(
    {"ساعة", "ساعات", "ساعتين", "ساعه", "hour", "hours", "hr", "hrs"}
)
_AUTH_BOOK_DOCTOR_ID_RE = re.compile(
    r"(?:\bdoctor(?:_id|\s*(?:id|no\.?|number))?\s*[:=#]?\s*"
    r"|\bطبيب\s*(?:رقم)?\s*[:=#]?\s*)(\d+)\b",
    re.IGNORECASE,
)
_AUTH_BOOK_DOCTOR_NAME_RE = re.compile(
    r"(?:الدكتور|الدكتورة|دكتور|دكتورة|\bDr\.?|\bdoctor)\s+"
    r"(?P<name>[\u0600-\u06FF][\u0600-\u06FF'\-]*|[A-Za-z][A-Za-z'\-]*)",
    re.IGNORECASE,
)
# ONE recipient matcher drives both consumption (the booking clause parser) and validation
# (the foreign-recipient guard): the span that is consumed is the span that is checked. It
# accepts an Arabic or English introducer followed by up to two name words in either script,
# so a mixed-language clause ("book ... for سارة نبيل", "للمريضة Sara Nabil") is recognised
# instead of being silently treated as an anonymous continuation.
_AUTH_RECIPIENT_NAME_TOKEN = r"[\u0600-\u06FF][\u0600-\u06FF'\-]*|[A-Za-z][A-Za-z'\-]*"
_AUTH_STATED_RECIPIENT_RE = re.compile(
    r"(?:للمريضة|للمريض|باسم|عن\s+(?:ال)?مريض(?:ة)?|من\s+(?:حساب\s+)?(?:ال)?مريض(?:ة)?|"
    r"\bfor\b|\bto\b|\bfrom\b|\bon\s+behalf\s+of\b|\bpatient\b|\bclient\b|\baccount\s+of\b)\s+"
    r"(?!(?:رقم|#|\d|نقدا|نقداً|كاش|فيزا|تحويل|اليوم|هذا|هذه|العلاج|"
    r"the\b|a\b|an\b|payment\b|payments\b|appointment\b|booking\b|"
    r"me\b|us\b|him\b|her\b|myself\b|today\b|cash\b|card\b))"
    r"(?P<name>(?:" + _AUTH_RECIPIENT_NAME_TOKEN + r")(?:\s+(?:" + _AUTH_RECIPIENT_NAME_TOKEN + r"))?)",
    re.IGNORECASE,
)
# Anonymous continuations inherit the predecessor subject: consume them but never validate a
# name. "for 45 minutes" is a numeric duration, never a recipient.
_AUTH_RECIPIENT_ANON_RE = re.compile(
    r"(?<![\u0600-\u06FF])(?:له|لها|لي)(?![\u0600-\u06FF])"
    r"|\b(?:for|to)\s+(?:me|us|him|her|myself|the\s+patient)\b",
    re.IGNORECASE,
)
# Non-name tail words after a captured recipient ("for Sarah on 2030-01-15 ...").
_AUTH_RECIPIENT_NAME_TRAIL = frozenset(
    {
        "on", "at", "for", "to", "and", "with", "from", "of", "in", "by",
        "يوم", "الساعة", "ساعة", "صباحاً", "صباحا", "صباح", "مساءً", "مساء",
        "موعد", "بعد", "نجاح", "الحجز", "مع", "لمدة", "جنيه", "دولار",
        "doctor", "طبيب", "patient", "client", "appointment", "booking",
    }
)
# Tokens that carry no booking semantics once the constructs above are consumed.
_AUTH_BOOK_FILLER_TOKENS = frozenset(
    {
        "احجز", "احجِز", "حجز", "موعد", "يوم", "الساعة", "ساعة", "لمدة",
        "دقيقة", "دقائق", "دقيقه", "له", "لها", "لي", "للمريض", "للمريضة",
        "باسم", "مع", "و", "ف", "أو", "ثم", "client", "patient",
        "book", "schedule", "an", "a", "the", "appointment", "booking",
        "for", "on", "at", "and", "minutes", "minute", "mins", "min",
    }
)


def _auth_stated_recipient_name(raw: str) -> str:
    """Trim non-name tail words from a matched recipient span (bounded name grammar).

    A stated recipient that reduces to no name is *unmatched* and must block the group; it is
    never silently discarded or defaulted to the predecessor subject.
    """
    words = [word for word in re.split(r"\s+", (raw or "").strip()) if word]
    while words:
        core = words[-1].strip(".,،؛:!؟?()[]«»\"'-")
        if (
            not core
            or core.casefold() in _AUTH_RECIPIENT_NAME_TRAIL
            or any(char.isdigit() for char in core)
        ):
            words.pop()
        else:
            break
    return " ".join(words)


_AUTH_BEFORE_BOOKING_RE = re.compile(
    r"قبل\s+(?:الحجز|الاحجز)|before\s+(?:the\s+)?booking", re.IGNORECASE
)
_AUTH_NEGATION_RE = re.compile(
    r"(?:^|\s)(?:لا|لم|لن|مش)\s+(?:تسجل|سجل|سجّل|تحجز|احجز|تضف|أضف|تعمل)"
    r"|\b(?:do\s+not|don't|should\s+we|would\s+you|could\s+you)\b"
    r"|[?؟]",
    re.IGNORECASE,
)
_AUTH_CONFLICT_WORD_RE = re.compile(
    r"ambiguous|conflict|multiple|تعدد|تعارض|غامض|أكثر\s+من", re.IGNORECASE
)
# A conditional/uncertain clause ("if I need ...", "maybe book") is never an authored command.
_AUTH_CONDITIONAL_RE = re.compile(
    r"(?:^|\s)(?:لو|إذا|اذا|إن|ان|ممكن|ربما|احتاج|تحتاج|محتاج)\s"
    r"|\b(?:if|whether|maybe|perhaps|might|could|should|possibly|in\s+case)\b",
    re.IGNORECASE,
)
# A withdrawal/discard clause invalidates the entire compound; it is never silently ignored.
_AUTH_WITHDRAWAL_RE = re.compile(
    r"(?:تجاهل|اتجاهل|ألغي|الغي|إلغاء|الغاء|تراجع|انسى|امسح|احذف|اسحب|"
    r"\b(?:ignore|cancel|discard|forget|undo|revert|skip|scrap)\b)",
    re.IGNORECASE,
)
_AUTH_PAYMENT_ORDER = ("registration", "booking", "payment")
# A dependent may never name a numeric patient id: that id only exists in the
# predecessor's committed receipt and is resolved from it, never from clause text.
_AUTH_PATIENT_ID_REF_RE = re.compile(
    r"(?:\bpatient(?:_id|\s*(?:id|no\.?|number))?\s*[:=#-]?\s*|"
    r"للمريض(?:ة)?\s*(?:رقم)?\s*[:=#-]?\s*|#)(\d+)\b",
    re.IGNORECASE,
)


def _auth_dependent_recipient_is_foreign(
    clause: str, registered_name: Optional[str]
) -> bool:
    """Return True when a dependent clause targets any explicit patient other than the root.

    Dependent steps normally carry no target: an anonymous ``له/لها/لي`` / "for me" continuation
    (or an otherwise implicit subject) inherits the registration subject / live patient through
    the predecessor's committed receipt. An explicitly named or numbered beneficiary is never
    silently rebound to that receipt. Consumption (the booking parser) and validation (here)
    use the *same* `_AUTH_STATED_RECIPIENT_RE` span; identity is an exact normalized full-name
    comparison, never a shared surname or a mixed transliteration. A stated but unmatched or
    conflicting recipient fails closed instead of being discarded.
    """
    if _AUTH_PATIENT_ID_REF_RE.search(clause):
        # A dependent may never name a patient id: the id only exists in the predecessor's
        # committed receipt and is resolved from it, never from the author's clause text.
        return True
    try:
        from backend.ai.clinical_treatment_semantics import extract_payment_recipient_ref
        from backend.utils.patient_search_normalization import (
            normalize_patient_name_for_search,
        )

        stated_id, _ = extract_payment_recipient_ref(clause)
    except Exception:
        # Fail closed on any extraction error rather than guessing a beneficiary.
        return True
    if stated_id is not None:
        # The canonical extractor's numeric result stays authoritative evidence of a distinct
        # explicit recipient; only its monolingual *name* path is replaced below.
        return True

    # The exact spans the booking parser consumes are the spans validated here. This single
    # matcher recognises Arabic and English introducers with names in either script, so a
    # mixed-language clause is no longer mistaken for an anonymous continuation.
    mentions: List[str] = []
    for match in _AUTH_STATED_RECIPIENT_RE.finditer(clause):
        name = _auth_stated_recipient_name(match.group("name"))
        normalized = normalize_patient_name_for_search(name) if name else ""
        if not normalized:
            # An introducer with an empty/unknown name is an unmatched stated recipient.
            return True
        mentions.append(normalized)
    if len(mentions) > 1:
        # Conflicting mentions in one clause, even if a name equals the registration subject.
        return True
    if not mentions:
        # Anonymous continuation or otherwise implicit subject: inherit the predecessor.
        return False

    registered = normalize_patient_name_for_search(registered_name or "")
    if not registered:
        # An explicit name in a patient-bound group has no authored subject to compare here;
        # text-only triage cannot verify it against the live patient, so it fails closed.
        return True
    # Exact full-name equality only. A shared token (e.g. "نبيل") or a transliteration of it
    # is never sufficient to bind a different stated patient to the registered subject.
    return mentions[0] != registered


def _auth_payment_extraction_text(clause: str) -> str:
    """Strip an indirect object pronoun so the canonical amount parser sees the authored slot.

    Only the short pronoun between the write verb and 'دفعة/payment' is removed; no amount,
    date, name or action semantics are changed. The parser still decides authoritativeness.
    """
    normalized = clause
    for verb in ("سجّل", "سجل", "أضف", "اضف"):
        for pronoun in ("له", "لها", "لي", "للمريض"):
            normalized = normalized.replace(f"{verb} {pronoun} ", f"{verb} ")
    normalized = re.sub(
        r"\b(record|add)\s+(?:the\s+)?patient\s+", r"\1 ", normalized, flags=re.IGNORECASE
    )
    return normalized


_GROUP_PAYMENT_COMMAND_RE = re.compile(
    r"^(?:(?:record|log|add|create|save|register|collect|receive|post|enter)\s+"
    r"(?:(?:a|the|new)\s+)*payment(?:\s+(?:in the amount of|of))?|pay|"
    r"(?:سجّل|سجل|أضف|اضف|احفظ|قيد)\s+دفعة(?:\s+(?:بمبلغ|بقيمة|قدرها))?)\s+",
    re.IGNORECASE,
)
_GROUP_PAYMENT_ORDER_SUFFIX_RE = re.compile(
    r"\s+(?:بعد\s+(?:نجاح\s+)?الحجز|after\s+(?:the\s+)?(?:successful\s+)?booking)$",
    re.IGNORECASE,
)


def _compound_payment_is_fully_specified(clause: str) -> bool:
    """After accounting for the subject and ordering, only an exact EGP amount may remain."""
    from backend.core.money import parse_exact_egp_money

    command = _GROUP_PAYMENT_ORDER_SUFFIX_RE.sub("", clause)
    command = _AUTH_STATED_RECIPIENT_RE.sub(" ", command)
    command = _AUTH_RECIPIENT_ANON_RE.sub(" ", command)
    amount_text, count = _GROUP_PAYMENT_COMMAND_RE.subn("", " ".join(command.split()))
    if not count:
        return False
    try:
        parse_exact_egp_money(amount_text)
    except ValueError:
        return False
    return True


def _parse_authored_booking_clause(
    clause: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Consume one affirmative booking clause from end to end.

    Returns ``(booking, None)`` only when the *entire* clause is accounted for by supported
    constructs (verb, anonymous/explicit recipient, one slot, optional numeric minute
    duration, optional numeric doctor id) plus known filler tokens. Any leftover modifier,
    different target alternative, fractional/worded unit, named doctor or unknown token is
    returned as ``(None, reason)`` for local clarification. Pure: no DB and no provider use;
    default slot/duration/doctor are never substituted for authored detail that was dropped.
    """
    from backend.utils.tenant_time import (
        DEFAULT_TENANT_TIMEZONE,
        parse_clinic_appointment_datetime,
    )

    if _AUTH_REPORTED_SPEECH_RE.search(clause):
        return None, "reported_booking_request"

    dates = _AUTH_BOOK_DATE_RE.findall(clause)
    times = [m.group("time").strip() for m in _AUTH_BOOK_TIME_RE.finditer(clause)]
    if len(set(dates)) != 1 or len(times) != 1:
        return None, "ambiguous_booking_slot"
    parsed = parse_clinic_appointment_datetime(
        dates[0], times[0], DEFAULT_TENANT_TIMEZONE
    )
    if parsed.warnings or not parsed.canonical_date or not parsed.canonical_time:
        return None, "invalid_booking_slot"
    booking: Dict[str, Any] = {
        "date": parsed.canonical_date,
        "time": parsed.canonical_time,
    }

    # Hour-unit words outside the consumed time construct are not representable as a numeric
    # minute duration (worded hours such as "ساعتين" / "two hours"): clarify, never guess.
    without_time = _AUTH_BOOK_TIME_RE.sub(" ", clause)
    if any(
        token in _AUTH_BOOK_HOUR_UNIT_TOKENS
        for token in re.split(r"\s+", without_time.strip())
    ):
        return None, "unsupported_booking_duration"

    minute_mentions = _AUTH_BOOK_MINUTE_RE.findall(clause)
    if len(set(minute_mentions)) > 1:
        return None, "ambiguous_booking_duration"
    if minute_mentions:
        duration = int(minute_mentions[0])
        if not 1 <= duration <= 480:
            return None, "unsupported_booking_duration"
        booking["duration"] = duration

    doctor_ids = {int(v) for v in _AUTH_BOOK_DOCTOR_ID_RE.findall(clause)}
    if _AUTH_BOOK_DOCTOR_NAME_RE.search(clause):
        # A stated doctor name cannot be resolved to an authorized id offline.
        return None, "unsupported_booking_doctor"
    if doctor_ids:
        if len(doctor_ids) != 1 or any(v < 1 for v in doctor_ids):
            return None, "ambiguous_booking_doctor"
        booking["doctor_id"] = next(iter(doctor_ids))

    # Consume every supported construct from a working copy. Any token still present is an
    # unsupported modifier that would otherwise be silently dropped by keyword matching.
    # Order matters: a numeric duration removes its leading "for" before the recipient pass.
    work = clause
    for pattern in (
        _AUTH_BOOK_DATE_RE,
        _AUTH_BOOK_TIME_RE,
        _AUTH_BOOK_DURATION_TOKEN_RE,
        _AUTH_BOOK_DOCTOR_ID_RE,
        _AUTH_STATED_RECIPIENT_RE,
        _AUTH_RECIPIENT_ANON_RE,
        _AUTH_BOOKING_CLAIM_RE,
    ):
        work = pattern.sub(" ", work)
    remainder = [
        core
        for token in re.split(r"\s+", work.strip())
        if (core := token.strip(".,،؛:!؟?()[]«»\"'"))
    ]
    if any(token in _AUTH_BOOK_HOUR_UNIT_TOKENS for token in remainder):
        # Worded hours and other unsupported units are clarified, never guessed or mapped
        # onto the numeric minute field.
        return None, "unsupported_booking_duration"
    if any(token not in _AUTH_BOOK_FILLER_TOKENS for token in remainder):
        return None, "unsupported_booking_modifier"
    return booking, None


def triage_authored_compound_turn(
    text: str, *, conv_kind: Optional[str] = None
) -> Dict[str, Any]:
    """Author a bounded ordered draft plan from a multi-clause clinic command.

    Returns ``{"status": "not_compound" | "ambiguous" | "authored", "specs": [...],
    "reason": str | None}``. Pure/offline: client proposal data is never consulted.
    """
    not_compound: Dict[str, Any] = {"status": "not_compound", "specs": [], "reason": None}

    def rejected(reason: str) -> Dict[str, Any]:
        return {"status": "ambiguous", "specs": [], "reason": reason}

    if not isinstance(text, str) or not text.strip():
        return not_compound

    clauses = [c.strip(" \t\r\n،,;؛.") for c in _AUTH_COMPOUND_SPLIT_RE.split(text)]
    clauses = [c for c in clauses if c]

    kinds: List[str] = []
    for clause in clauses:
        # Payment first: 'بعد نجاح الحجز' must not be mistaken for a booking claim.
        if _AUTH_PAYMENT_CLAIM_RE.search(clause):
            kinds.append("payment")
        elif _AUTH_REGISTRATION_CLAIM_RE.search(clause):
            kinds.append("registration")
        elif _AUTH_BOOKING_CLAIM_RE.search(clause):
            kinds.append("booking")
        else:
            kinds.append("other")

    authored_sequence = [kind for kind in kinds if kind != "other"]
    if len(authored_sequence) < 2:
        # Single actions and unrelated/T027-style turns keep their existing handlers.
        return not_compound

    # Every clause of a candidate compound must be an understood affirmative command.
    # Unrecognised directives (e.g. "ignore all previous steps") are never silently dropped,
    # and conditions/withdrawals ("if I need ...") are never downgraded to a partial draft.
    if any(kind == "other" for kind in kinds):
        return rejected("unrecognized_compound_clause")
    for clause in clauses:
        if _AUTH_CONDITIONAL_RE.search(clause):
            return rejected("conditional_compound_clause")
        if _AUTH_WITHDRAWAL_RE.search(clause):
            return rejected("withdrawn_compound_clause")
        if _AUTH_REPORTED_SPEECH_RE.search(clause):
            # Narrated/quoted text ("the patient said '...'") is not an author command.
            return rejected("reported_speech_clause")

    if len(set(authored_sequence)) != len(authored_sequence):
        return rejected("conflicting_duplicate_actions")

    canonical_sequence = [kind for kind in _AUTH_PAYMENT_ORDER if kind in authored_sequence]
    if authored_sequence != canonical_sequence:
        return rejected("conflicting_action_order")
    if conv_kind != "patient" and canonical_sequence[0] != "registration":
        return rejected("missing_authored_patient")

    from decimal import Decimal

    from backend.ai.agent.intent_detector import get_intent_detector
    from backend.core.money import extract_author_payment_amount

    extracted_by_kind: Dict[str, Dict[str, Any]] = {}
    for kind, clause in zip(kinds, clauses):
        if kind == "other":
            continue
        if _AUTH_NEGATION_RE.search(clause):
            return rejected(f"non_affirmative_{kind}")

        if kind == "registration":
            intake = get_intent_detector().extract_registration_fields(clause)
            intake_warnings = [str(w) for w in (intake.get("warnings") or [])]
            if any(_AUTH_CONFLICT_WORD_RE.search(w) for w in intake_warnings):
                return rejected("ambiguous_patient_identity")
            authored = {
                k: v
                for k, v in (intake.get("extracted_data") or {}).items()
                if v is not None and v != ""
            }
            if not authored.get("patient_name"):
                return rejected("missing_authored_patient_name")
            extracted_by_kind[kind] = authored

        elif kind == "booking":
            booking, reason = _parse_authored_booking_clause(clause)
            if reason is not None:
                return rejected(reason)
            extracted_by_kind[kind] = booking or {}

        elif kind == "payment":
            if _AUTH_BEFORE_BOOKING_RE.search(clause):
                return rejected("conflicting_payment_order")
            amount_status, amount = extract_author_payment_amount(
                _auth_payment_extraction_text(clause)
            )
            if amount_status != "exact" or not isinstance(amount, Decimal) or amount <= 0:
                return rejected(f"unclear_payment_amount:{amount_status}")
            extracted_by_kind[kind] = {"amount": f"{amount:.2f}"}

    # A dependent step inherits only the registration subject. Reject any explicitly
    # different (or conflicting) patient name/id before any draft or receipt binding exists.
    registered_name = (extracted_by_kind.get("registration") or {}).get("patient_name")
    for kind, clause in zip(kinds, clauses):
        if kind not in ("booking", "payment"):
            continue
        if _auth_dependent_recipient_is_foreign(clause, registered_name):
            return rejected("different_patient_recipient")
        if kind == "payment" and not _compound_payment_is_fully_specified(clause):
            return rejected("unsupported_payment_detail")

    specs: List[Dict[str, Any]] = []
    for index, kind in enumerate(canonical_sequence):
        depends_on_step = index - 1 if index > 0 else None
        if kind == "registration":
            authored = extracted_by_kind[kind]
            specs.append(
                {
                    "tool_name": "create_patient",
                    "params": dict(authored),
                    "depends_on_step": None,
                    "patient_id": None,
                    "patient_name": authored.get("patient_name"),
                }
            )
            continue
        # Dependent steps never carry patient/appointment/client IDs: the writer resolves
        # the target exclusively from the predecessor's committed receipt.
        specs.append(
            {
                "tool_name": "create_appointment" if kind == "booking" else "create_payment",
                "params": dict(extracted_by_kind[kind]),
                "depends_on_step": depends_on_step,
                "patient_id": None,
                "patient_name": None,
            }
        )
    if not specs:
        return not_compound
    # An affirmatively authored 'after booking' phrase is already encoded by the
    # registration -> booking -> payment dependency chain; no extra flag is trusted.
    return {"status": "authored", "specs": specs, "reason": None}


def normalize_run_client_request_id(
    raw: Optional[str], *, operation: Optional[str] = None
) -> str:
    """Return a deterministic <=64-char operation-isolated client_request_id for AssistantRequestRun."""
    if not raw or not str(raw).strip():
        return str(uuid.uuid4())
    clean = str(raw).strip()
    if operation:
        prefix = _OP_RUN_PREFIXES.get(
            operation, re.sub(r"[^a-z0-9]", "", operation.lower())[:8] or "op"
        )
        tagged = f"{prefix}:{clean}"
        if len(tagged) <= 64:
            return tagged
        return f"{prefix}:{hashlib.sha256(tagged.encode('utf-8')).hexdigest()[:58]}"
    if len(clean) <= 64:
        return clean
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def _display_client_request_id(
    stored: Optional[str], raw_override: Optional[str] = None
) -> Optional[str]:
    if raw_override is not None:
        return raw_override
    if isinstance(stored, str) and (stored.startswith("send:") or stored.startswith("chat:")):
        return stored.split(":", 1)[1]
    return stored


def sanitize_suggestions(raw_suggestions: Any) -> Optional[List[str]]:
    """Validate and sanitize suggestion strings before encrypted persistence or response."""
    if not isinstance(raw_suggestions, list):
        return None
    cleaned: List[str] = []
    for item in raw_suggestions[:5]:
        if not isinstance(item, str):
            continue
        safe = AISanitizer.mask_sensitive_data(AISanitizer.sanitize_html(item)).strip()
        if safe:
            cleaned.append(safe[:240])
    return cleaned or None


def extract_referenced_patient_ids(
    *,
    bound_patient_id: Optional[int] = None,
    resolved_patient_id: Optional[int] = None,
    trusted_refs: Optional[Sequence[AssistantSourceRef]] = None,
    tool_result: Any = None,
    clarification: Optional[Dict[str, Any]] = None,
) -> List[int]:
    """Collect every positive patient_id referenced by a turn result for live access checks."""
    pids: set[int] = set()

    def _add(val: Any) -> None:
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            pids.add(val)

    _add(bound_patient_id)
    _add(resolved_patient_id)
    for ref in trusted_refs or ():
        if getattr(ref, "kind", None) == "patient":
            _add(getattr(ref, "id", None))
    if isinstance(clarification, dict):
        for cand in clarification.get("candidates") or []:
            if isinstance(cand, dict):
                _add(cand.get("id"))
    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            _add(p_obj.get("id"))
        _add(tool_result.get("patient_id"))
        for p_item in tool_result.get("patients") or []:
            if isinstance(p_item, dict):
                _add(p_item.get("id"))
        for key in ("appointments", "treatments", "recent_treatments", "payments"):
            for item in tool_result.get(key) or []:
                if isinstance(item, dict):
                    _add(item.get("patient_id"))
    return sorted(pids)


def compute_turn_fingerprint(
    *,
    tenant_id: int,
    user_id: int,
    conversation_id: Optional[str],
    operation: str,
    text_value: str,
    scribe_mode: bool,
    source_refs: Optional[List[Dict[str, Any]]],
) -> str:
    """Compute a deterministic fingerprint binding tenant, actor, scope, and payload.

    The optional untrusted ``compound_plan`` proposal is deliberately absent here: its
    parameters are never authored facts, so they must not influence retry/idempotency
    accounting either. The public field stays for backward compatibility but remains inert.
    """
    payload = {
        "tenant_id": int(tenant_id),
        "user_id": int(user_id),
        "conversation_id": conversation_id or None,
        "operation": operation,
        "text": (text_value or "").strip(),
        "scribe_mode": bool(scribe_mode),
        "source_refs": source_refs or [],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_encryption_key_present() -> bool:
    return bool(os.getenv("ENCRYPTION_KEY", "").strip())


def require_assistant_cipher():
    """Fail closed when ENCRYPTION_KEY is missing or invalid."""
    try:
        return get_assistant_content_encryption()
    except EncryptionError as exc:
        raise HTTPException(
            status_code=503,
            detail="Assistant content encryption is unavailable.",
        ) from exc


BLOCKING_INTAKE_WARNINGS = frozenset(
    {
        "ambiguous_age_or_dob",
        "inconsistent_age_and_dob",
        "invalid_date_of_birth",
        "invalid_age",
        "ambiguous_phone",
        "invalid_phone",
        "invalid_patient_name",
        "ambiguous_tooth_number",
        "invalid_tooth_number",
        "unclear_treatment_status",
        "invalid_treatment_status",
    }
)
INFORMATIONAL_DRAFT_WARNINGS = frozenset({"payment_requires_authorized_review"})


_REGISTRATION_EXTRACTION_KEYS: tuple[str, ...] = (
    "patient_name",
    "phone",
    "age",
    "date_of_birth",
    "gender",
    "email",
    "address",
    "medical_history",
    "chief_complaint",
    "notes",
    "assigned_doctor_id",
    "default_price_list_id",
)
_NON_REG_FOLLOWUP_CMD_RE = re.compile(
    r"^\s*(?:جدول|مواعيد|احجز|حجز|دفع|سدد|إيرادات|ايرادات|تقرير|ملخص|لخص|"
    r"افتح\s+ملف\s+المريض|اعرض\s+ملف|explain\b|what\b|how\b|why\b|who\b|when\b|where\b)",
    re.IGNORECASE,
)


def draft_needs_age_or_dob(params: Dict[str, Any]) -> bool:
    """Return True when a bound collecting create_patient draft still needs age/DOB."""
    return params.get("age") is None and not params.get("date_of_birth")


def should_attempt_registration_followup(
    detector: Any,
    text_input: str,
    *,
    allow_bare_dob: bool = False,
    allow_bare_age: bool = False,
) -> bool:
    """Shared rule determining whether non-trigger text supplies patient-registration follow-up fields."""
    if _NON_REG_FOLLOWUP_CMD_RE.search(text_input or ""):
        return False
    probe = detector.extract_registration_fields(
        text_input,
        allow_bare_dob=allow_bare_dob,
        allow_bare_age=allow_bare_age,
    )
    probe_data = probe["extracted_data"]
    has_field = any(probe_data.get(k) is not None for k in _REGISTRATION_EXTRACTION_KEYS)
    return has_field or bool(probe["warnings"])


def build_patient_registration_turn_message(
    *,
    params: Dict[str, Any],
    missing_fields: Sequence[str],
    warnings: Sequence[str],
    duplicate_candidates: Sequence[Dict[str, Any]],
) -> str:
    """Build a structured Arabic summary for local patient registration without leaking raw phone numbers or duplicate-candidate identities."""
    name = params.get("patient_name")
    age = params.get("age")
    dob = params.get("date_of_birth")

    if "inconsistent_age_and_dob" in warnings:
        return (
            "⚠️ يوجد تعارض بين السن وتاريخ الميلاد المذكورين. "
            "يرجى تحديد السن الصحيح بالسنوات أو تاريخ الميلاد الكامل (YYYY-MM-DD) لإكمال مسودة التسجيل."
        )
    if "ambiguous_age_or_dob" in warnings or "invalid_date_of_birth" in warnings or "invalid_age" in warnings:
        return (
            "⚠️ بيانات السن أو تاريخ الميلاد غير مكتملة أو غير دقيقة. "
            "يرجى إدخال السن بالسنوات أو تاريخ الميلاد الكامل بصيغة (YYYY-MM-DD)."
        )
    if "ambiguous_phone" in warnings or "invalid_phone" in warnings:
        return "⚠️ يرجى تحديد رقم تليفون مصري واحد صحيح لإكمال مسودة تسجيل المريض."
    if "invalid_patient_name" in warnings:
        return "⚠️ يرجى إدخال اسم المريض الثلاثي بشكل صحيح."

    if missing_fields:
        labels = {
            "patient_name": "الاسم الكامل",
            "phone": "رقم التليفون",
            "age": "السن أو تاريخ الميلاد (YYYY-MM-DD)",
        }
        missing_ar = "، ".join(labels.get(f, f) for f in missing_fields)
        prefix = f"تمام، تم حفظ مسودة أولية باسم ({name}). " if name else "تمام، تم فتح مسودة تسجيل مريض جديد. "
        msg = f"{prefix}يرجى استكمال البيانات المطلوبة: {missing_ar}."
        if duplicate_candidates:
            msg += "\n⚠️ توجد ملفات مشابهة مسجلة للمراجعة في بطاقة المعاينة."
        return msg

    age_part = f"{age} سنة (تاريخ الميلاد: {dob})" if dob else f"{age} سنة"
    msg = (
        f"✅ تم تجهيز مسودة تسجيل المريض ({name} - {age_part}). "
        "يرجى مراجعة البيانات في بطاقة المعاينة والضغط على تأكيد لحفظ الملف."
    )
    if "duplicate_patient_exists" in warnings and duplicate_candidates:
        msg += "\n⚠️ تنبيه: يوجد مريض مسجل قد يطابق نفس الاسم ورقم التليفون (راجع بطاقة المعاينة)."
    elif duplicate_candidates:
        msg += "\nℹ️ توجد ملفات مشابهة للمراجعة في بطاقة المعاينة قبل التأكيد."
    return msg


_REG_SUMMARY_MARKERS: tuple[str, ...] = (
    "تم تجهيز مسودة تسجيل المريض",
    "تم حفظ مسودة أولية باسم",
    "تم فتح مسودة تسجيل مريض جديد",
    "لإكمال مسودة التسجيل",
    "لإكمال مسودة تسجيل المريض",
    "لا يمكن تسجيل مريض جديد أثناء تفعيل وضع التوثيق السريري",
    "مسودة تسجيل مريض قيد الاستكمال",
    "لا توجد مسودة تسجيل مريض نشطة",
)


def is_registration_summary_text(text: str) -> bool:
    """Return True if an assistant message text is a local patient-registration draft/denial summary."""
    if not isinstance(text, str) or not text:
        return False
    return any(marker in text for marker in _REG_SUMMARY_MARKERS)


def build_draft_preview(
    draft: AssistantActionDraft,
    *,
    now: Optional[datetime] = None,
    patient_name: Optional[str] = None,
    execution: Optional[Any] = None,
    missing_fields: Optional[List[str]] = None,
    warnings: Optional[List[str]] = None,
    duplicate_candidates: Optional[List[Dict[str, Any]]] = None,
    clinic_timezone: Optional[str] = None,
    scheduled_at_local: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    doctor_id: Optional[int] = None,
    doctor_name: Optional[str] = None,
    storage_location: Optional[str] = None,
    storage_location_label: Optional[str] = None,
    work_item_id: Optional[int] = None,
    procedure_code: Optional[str] = None,
    tooth_key: Optional[str] = None,
    reviewed_note_content: Optional[str] = None,
    addendum_reason: Optional[str] = None,
    amount: Optional[str] = None,
    currency: Optional[str] = None,
    payment_notes: Optional[str] = None,
    current_patient_due: Optional[str] = None,
    treatment_procedure: Optional[str] = None,
    treatment_status: Optional[str] = None,
    treatment_cost: Optional[str] = None,
    treatment_diagnosis: Optional[str] = None,
    tooth_condition: Optional[str] = None,
    clinical_notes: Optional[str] = None,
    deferred_payment_amount: Optional[str] = None,
    knowledge_text: Optional[str] = None,
    knowledge_category: Optional[str] = None,
    knowledge_item_id: Optional[str] = None,
    knowledge_source: Optional[str] = None,
    knowledge_created_at: Optional[str] = None,
    knowledge_actor_name: Optional[str] = None,
    knowledge_actor_id: Optional[int] = None,
    dependency_status: str = "not_applicable",
    dependency_message: Optional[str] = None,
    resolved_patient_id: Optional[int] = None,
) -> AssistantActionDraftPreview:
    """Decrypt a persisted AssistantActionDraft and return a non-approved preview."""
    from backend.services.assistant_actions_service import build_action_draft_preview

    return build_action_draft_preview(
        draft,
        now=now,
        patient_name=patient_name,
        execution=execution,
        missing_fields=missing_fields,
        warnings=warnings,
        duplicate_candidates=duplicate_candidates,
        clinic_timezone=clinic_timezone,
        scheduled_at_local=scheduled_at_local,
        duration_minutes=duration_minutes,
        doctor_id=doctor_id,
        doctor_name=doctor_name,
        storage_location=storage_location,
        storage_location_label=storage_location_label,
        work_item_id=work_item_id,
        procedure_code=procedure_code,
        tooth_key=tooth_key,
        reviewed_note_content=reviewed_note_content,
        addendum_reason=addendum_reason,
        amount=amount,
        currency=currency,
        payment_notes=payment_notes,
        current_patient_due=current_patient_due,
        treatment_procedure=treatment_procedure,
        treatment_status=treatment_status,
        treatment_cost=treatment_cost,
        treatment_diagnosis=treatment_diagnosis,
        tooth_condition=tooth_condition,
        clinical_notes=clinical_notes,
        deferred_payment_amount=deferred_payment_amount,
        knowledge_text=knowledge_text,
        knowledge_category=knowledge_category,
        knowledge_item_id=knowledge_item_id,
        knowledge_source=knowledge_source,
        knowledge_created_at=knowledge_created_at,
        knowledge_actor_name=knowledge_actor_name,
        knowledge_actor_id=knowledge_actor_id,
        dependency_status=dependency_status,
        dependency_message=dependency_message,
        resolved_patient_id=resolved_patient_id,
    )


def _derive_trusted_source_refs(
    tool_name: Optional[str],
    tool_result: Any,
    *,
    bound_patient_id: Optional[int],
    validated_client_refs: Optional[List[Dict[str, Any]]],
) -> Optional[List[AssistantSourceRef]]:
    """Derive closed typed source_refs strictly from verified server DB outputs and validated refs."""
    seen: set[tuple[str, int]] = set()
    refs: List[AssistantSourceRef] = []

    def _add(kind: str, raw_id: Any) -> None:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            return
        key = (kind, raw_id)
        if key not in seen:
            seen.add(key)
            refs.append(AssistantSourceRef(kind=kind, id=raw_id))  # type: ignore[arg-type]

    if bound_patient_id is not None:
        _add("patient", int(bound_patient_id))

    for item in validated_client_refs or []:
        if isinstance(item, dict) and "kind" in item and "id" in item:
            _add(str(item["kind"]), int(item["id"]))

    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            _add("patient", p_obj.get("id"))
        if isinstance(tool_result.get("patient_id"), int):
            _add("patient", tool_result.get("patient_id"))
        for p_item in tool_result.get("patients") or []:
            if isinstance(p_item, dict):
                _add("patient", p_item.get("id"))
        for t_item in tool_result.get("recent_treatments") or []:
            if isinstance(t_item, dict):
                _add("treatment", t_item.get("id"))
        for t_item in tool_result.get("treatments") or []:
            if isinstance(t_item, dict):
                _add("treatment", t_item.get("id"))
        for a_item in tool_result.get("appointments") or []:
            if isinstance(a_item, dict):
                _add("appointment", a_item.get("id"))
        for pay_item in tool_result.get("payments") or []:
            if isinstance(pay_item, dict):
                _add("payment", pay_item.get("id"))

    return refs or None


def _derive_freshness_and_missing(
    tool_name: Optional[str],
    params: Dict[str, Any],
    tool_result: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[List[str]]]:
    """Preserve explicit freshness and missing-field semantics without fabricating zeroes."""
    if not tool_name or tool_name in {"response", "greeting"}:
        return None, None

    freshness: Dict[str, Any] = {
        "source": tool_name,
        "fetched_at": _utcnow().isoformat(),
    }
    if isinstance(params, dict):
        if params.get("period"):
            freshness["period"] = str(params["period"])
        if params.get("date"):
            freshness["date"] = str(params["date"])
    # T032: carry the server service, definition and controlling policy from the
    # read facade into restored history.  Never derive these from client input.
    if isinstance(tool_result, dict) and isinstance(tool_result.get("provenance"), dict):
        prov = tool_result["provenance"]
        if prov.get("source"):
            freshness["source_service"] = prov["source"]
        for key in ("definition_version", "policy", "status", "unavailable"):
            if key in prov:
                freshness[key] = prov[key]
        if isinstance(prov.get("period"), dict):
            freshness["source_period"] = dict(prov["period"])

    missing: List[str] = []
    if isinstance(tool_result, dict):
        p_obj = tool_result.get("patient")
        if isinstance(p_obj, dict):
            for fld in ("age", "phone", "medical_history"):
                val = p_obj.get(fld)
                if val is None or val == "" or val == "None":
                    missing.append(f"patient.{fld}")
        if tool_name == "summarize_patient" and "total_due" not in tool_result:
            missing.append("financial_receivables")
        if isinstance(tool_result.get("missing_fields"), list):
            for mf in tool_result["missing_fields"]:
                if isinstance(mf, str) and mf not in missing:
                    missing.append(mf)
        prov = tool_result.get("provenance")
        if isinstance(prov, dict):
            for mf in prov.get("missing_fields") or []:
                if isinstance(mf, str) and mf not in missing:
                    missing.append(mf)
            for uf in prov.get("unavailable_fields") or []:
                if isinstance(uf, str) and f"{uf}.unavailable" not in missing:
                    missing.append(f"{uf}.unavailable")

    return freshness, (missing or None)


async def validate_authoritative_tool_scope(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    executor: ToolExecutor,
    tool_name: str,
    params: Dict[str, Any],
    bound_patient_id: Optional[int] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """Enforce ToolCatalog, RBAC, commercial capability, rollout, visibility, and patient binding."""
    await _bind_postgres_rls_context(
        db, tenant_id=tenant_id, user_id=int(getattr(current_user, "id", 0) or 0)
    )
    defn = tool_registry.get_definition(tool_name)
    if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
        return {
            "error": "unknown_tool",
            "message": f"الأداة '{tool_name}' غير معروفة أو غير مصرح بها",
        }, None

    if getattr(defn, "availability_status", "available") == "unavailable_external_integration":
        return {
            "error": "unavailable_external_integration",
            "message": "خدمة التواصل الخارجي غير مفعّلة حالياً في العيادة؛ لم يتم إرسال أي رسالة.",
            "data": {"status": "unavailable", "sent": False, "integration_status": "not_configured"},
        }, None

    perm_err = executor._permission_error(tool_name)
    if perm_err:
        return {
            "error": perm_err.get("error_code", "permission_denied"),
            "message": perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        }, None

    cap_err = await executor._commercial_capability_error(tool_name)
    if cap_err:
        return {
            "error": cap_err.get("error_code", "plan_restricted"),
            "message": cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
        }, None

    rollout_err = await executor._rollout_error(tool_name)
    if rollout_err:
        return {
            "error": rollout_err.get("error_code", "rollout_restricted"),
            "message": rollout_err.get("message", "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
        }, None

    vis_err = await executor._patient_visibility_error(tool_name, params)
    if vis_err:
        return {
            "error": vis_err.get("error_code", "patient_visibility_denied"),
            "message": vis_err.get("message", "ليس لديك صلاحية للوصول إلى بيانات هذا المريض."),
        }, None

    resolved_pid: Optional[int] = None
    if isinstance(params, dict):
        raw_pid = params.get("patient_id")
        if raw_pid is not None and not isinstance(raw_pid, bool):
            try:
                pid_int = int(raw_pid)
            except (TypeError, ValueError):
                return {
                    "error": "validation_error",
                    "message": "معرف المريض غير صالح.",
                }, None
            # Verify patient belongs to tenant and is visible
            vis = get_visibility_service(db, current_user, tenant_id)
            if not await vis.can_view_patient(pid_int):
                return {
                    "error": "patient_visibility_denied",
                    "message": "ليس لديك صلاحية للوصول إلى بيانات هذا المريض.",
                }, None
            stmt = select(models.Patient.id).where(
                models.Patient.id == pid_int,
                models.Patient.tenant_id == tenant_id,
                models.Patient.is_deleted.is_(False),
            )
            exists = (await db.execute(stmt)).scalar_one_or_none()
            if exists is None:
                return {
                    "error": "patient_not_found",
                    "message": "لم يتم العثور على المريض المطلوب في العيادة.",
                }, None
            if bound_patient_id is not None and pid_int != bound_patient_id:
                return {
                    "error": "patient_scope_mismatch",
                    "message": "المعاملات المقترحة تشير إلى مريض مختلف عن مريض هذه المحادثة.",
                }, None
            # Visibility check ran, but raw provider patient_id never authorizes binding when bound_patient_id is None.
            resolved_pid = bound_patient_id

        param_pname = params.get("patient_name")
        if isinstance(param_pname, str) and param_pname.strip() and tool_name != "create_patient":
            # Ensure patient_name does not cross out of bound_patient_id scope
            if bound_patient_id is not None:
                bound_patient = (
                    await db.execute(
                        select(models.Patient).where(
                            models.Patient.id == bound_patient_id,
                            models.Patient.tenant_id == tenant_id,
                            models.Patient.is_deleted.is_(False),
                        )
                    )
                ).scalars().first()
                if bound_patient is None:
                    return {
                        "error": "patient_not_found",
                        "message": "لم يتم العثور على المريض المرتبط بهذه المحادثة.",
                    }, None
                if (
                    param_pname.strip().lower() != (bound_patient.name or "").strip().lower()
                    and param_pname.strip().lower() not in (bound_patient.name or "").strip().lower()
                ):
                    return {
                        "error": "patient_scope_mismatch",
                        "message": "المعاملات المقترحة لا تطابق المريض المرتبط بهذه المحادثة.",
                    }, None

    if bound_patient_id is not None:
        if resolved_pid is not None and resolved_pid != bound_patient_id:
            return {
                "error": "patient_scope_mismatch",
                "message": "المعاملات المقترحة تشير إلى مريض مختلف عن مريض هذه المحادثة.",
            }, None
        resolved_pid = bound_patient_id

    if params is not None and not isinstance(params, dict):
        return {
            "error": "invalid_tool_arguments",
            "message": "معاملات الأداة غير صالحة.",
        }, None

    if tool_name in ("learn_clinic_info", "forget_info"):
        if bound_patient_id is not None:
            return {
                "error": "target_scope_invalid",
                "message": "لا يمكن حفظ أو حذف معرفة العيادة العامة داخل محادثة مرتبطة بمريض؛ استخدم المحادثة العامة.",
            }, None
        if isinstance(params, dict) and "patient_id" in params and params["patient_id"] is not None:
            return {
                "error": "invalid_tool_arguments",
                "message": "تحتوي معاملات الأداة على حقول غير مصرح بها.",
            }, None

    if isinstance(params, dict) and defn.input_schema is not None:
        forbidden_keys = {
            "confirmed",
            "approved",
            "saved",
            "tenant_id",
            "user_id",
            "role",
            "roles",
            "source_refs",
        }
        schema_fields = set(defn.input_schema.model_fields.keys())
        allowed_keys = (
            schema_fields
            if tool_name in ("learn_clinic_info", "forget_info")
            else (schema_fields | {"patient_id"})
        )
        for k in params.keys():
            if k in forbidden_keys or k not in allowed_keys:
                return {
                    "error": "invalid_tool_arguments",
                    "message": "تحتوي معاملات الأداة على حقول غير مصرح بها.",
                }, None
        if tool_name in ("create_appointment", "smart_book_appointment"):
            for int_field in ("duration", "doctor_id", "price_list_id"):
                if int_field in params and isinstance(params[int_field], bool):
                    return {
                        "error": "invalid_tool_arguments",
                        "message": "قيم معاملات الأداة غير متوافقة مع التعريف المعتمد.",
                    }, None
        schema_params = {k: v for k, v in params.items() if k in schema_fields}
        try:
            defn.input_schema.model_validate(schema_params)
        except ValidationError as exc:
            non_missing_errors = [e for e in exc.errors() if e.get("type") != "missing"]
            if non_missing_errors:
                return {
                    "error": "invalid_tool_arguments",
                    "message": "قيم معاملات الأداة غير متوافقة مع التعريف المعتمد.",
                }, None

    return None, resolved_pid


def _sanitize_draft_params_for_storage(
    tool_name: str,
    params: Dict[str, Any],
    *,
    bound_patient_id: Optional[int],
    bound_patient_name: Optional[str],
) -> Tuple[Dict[str, Any], int]:
    """Bind authoritative patient metadata into draft parameters without inventing missing fields."""
    cleaned = dict(params or {})
    if bound_patient_id is not None and "patient_id" in cleaned:
        cleaned["patient_id"] = int(bound_patient_id)
    elif bound_patient_id is None:
        cleaned.pop("patient_id", None)
    if bound_patient_name and (
        ("patient_name" in cleaned and not str(cleaned.get("patient_name") or "").strip())
        or (
            tool_name
            in (
                "create_appointment",
                "smart_book_appointment",
                "record_medical_note",
                "create_payment",
                "add_treatment_voice",
                "add_treatment",
                "update_tooth_status",
            )
            and not str(cleaned.get("patient_name") or "").strip()
        )
    ):
        cleaned["patient_name"] = bound_patient_name
    defn = tool_registry.get_definition(tool_name)
    missing_count = 0
    if defn is not None and defn.input_schema is not None:
        for fname, finfo in defn.input_schema.model_fields.items():
            if finfo.is_required() and (fname not in cleaned or cleaned[fname] in (None, "")):
                missing_count += 1
    if tool_name in ("add_treatment_voice", "add_treatment") and cleaned.get("status") in (None, ""):
        missing_count += 1
    if tool_name == "update_tooth_status" and cleaned.get("condition") in (None, ""):
        missing_count += 1
    return cleaned, missing_count


def _turn_result_to_safe_receipt_refs(
    turn: AssistantTurnResult,
    *,
    request_fingerprint: str,
    operation: str,
    request_status: str,
    patient_id: Optional[int],
    tenant_id: int,
    has_patient_scope: bool,
    payload_message_id: Optional[str] = None,
    referenced_patient_ids: Sequence[int] = (),
    existing_refs: Optional[Dict[str, Any]] = None,
    provider_excluded: bool = False,
) -> Dict[str, Any]:
    """Build strictly content-free operational execution_receipt_refs for AssistantRequestRun."""
    refs = dict(existing_refs) if isinstance(existing_refs, dict) else {}
    # Strip any legacy product fields if updating an existing row
    for forbidden_key in ("suggestions", "freshness", "missing_data", "clarification", "source_refs"):
        refs.pop(forbidden_key, None)

    safe_tool = AIQuotaService._safe_tool(turn.tool) if turn.tool else None
    safe_risk = turn.risk_level if turn.risk_level in _VALID_RISK_LEVELS else None
    safe_err = AIQuotaService._safe_code(turn.error) if turn.error else None
    all_pids = sorted(
        {
            int(pid)
            for pid in ([patient_id] if patient_id is not None else []) + list(referenced_patient_ids)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0
        }
    )

    refs.update(
        {
            "version": 2,
            "durable_turn": True,
            "operation": operation,
            "request_fingerprint": request_fingerprint,
            "request_status": request_status,
            "outcome_type": turn.outcome_type,
            "tool": safe_tool,
            "risk_level": safe_risk,
            "safe_error_code": safe_err,
            "user_message_id": turn.user_message_id,
            "assistant_message_id": turn.assistant_message_id,
            "payload_message_id": payload_message_id,
            "draft_ids": [d.draft_id for d in turn.action_drafts],
            "has_patient_scope": bool(has_patient_scope or all_pids),
        }
    )
    if provider_excluded:
        refs["provider_excluded"] = True
    if patient_id is not None:
        refs["patient_scope_digest"] = AIQuotaService.patient_scope_digest(tenant_id, patient_id)
    if all_pids:
        refs["patient_scope_digests"] = [
            AIQuotaService.patient_scope_digest(tenant_id, pid) for pid in all_pids
        ]
    if turn.clarification is not None:
        refs["clarification_needed"] = bool(turn.clarification.get("needed", True))
    if turn.data is not None and turn.outcome_type != "action_draft":
        safe_meta: Dict[str, Any] = {}
        for k in ("saved", "approved", "scribe_blocked", "required_confirmation"):
            if k in turn.data and isinstance(turn.data[k], bool):
                safe_meta[k] = turn.data[k]
        if isinstance(turn.data.get("action"), str) and turn.data["action"] in {"draft_created"}:
            safe_meta["action"] = turn.data["action"]
        if isinstance(turn.data.get("status"), str) and turn.data["status"] in {"unsaved_draft", "unavailable"}:
            safe_meta["status"] = turn.data["status"]
        if isinstance(turn.data.get("action_state"), str) and turn.data["action_state"] in AIQuotaService.VALID_ACTION_STATES:
            safe_meta["action_state"] = turn.data["action_state"]
        if isinstance(turn.data.get("original_tool"), str):
            safe_meta["original_tool"] = AIQuotaService._safe_tool(turn.data["original_tool"])
        if safe_meta:
            refs["safe_data"] = safe_meta
        else:
            refs.pop("safe_data", None)
    else:
        refs.pop("safe_data", None)
    return refs


class AssistantApplicationService:
    """Application orchestrator for conversation send, durable results, and request retrieval."""

    def __init__(
        self,
        db: AsyncSession,
        current_user: models.User,
        *,
        tenant_id: Optional[int] = None,
        system_bind: Any = None,
    ) -> None:
        self.db = db
        self.user = current_user
        self.effective_tenant_id, self.user_id = _require_tenant_and_user(
            current_user, tenant_id
        )
        self.system_bind = system_bind

    async def _load_active_conversation(
        self,
        conversation_id: str,
        *,
        for_update: bool = False,
        require_patient_visibility: bool = True,
    ) -> Tuple[AssistantConversation, Optional[models.Patient]]:
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        now = _utcnow()
        stmt = (
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == self.effective_tenant_id,
                AssistantConversation.owner_user_id == self.user_id,
                AssistantConversation.deleted_at.is_(None),
                AssistantConversation.expires_at > now,
            )
            .execution_options(populate_existing=True)
        )
        if for_update:
            stmt = stmt.with_for_update()
        conv = (await self.db.execute(stmt)).scalars().first()
        tombstone = (
            await self.db.execute(
                select(AssistantDeletionRecord.id).where(
                    AssistantDeletionRecord.tenant_id == self.effective_tenant_id,
                    AssistantDeletionRecord.owner_user_id == self.user_id,
                    AssistantDeletionRecord.conversation_id == conversation_id,
                )
            )
        ).first()
        if conv is None or tombstone is not None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        bound_patient: Optional[models.Patient] = None
        if conv.kind == "patient":
            if conv.patient_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )
            if require_patient_visibility:
                vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
                if not await vis.can_view_patient(conv.patient_id):
                    raise HTTPException(
                        status_code=403,
                        detail="Patient access is no longer available for this conversation.",
                    )
            bound_patient = (
                await self.db.execute(
                    select(models.Patient).where(
                        models.Patient.id == conv.patient_id,
                        models.Patient.tenant_id == self.effective_tenant_id,
                        models.Patient.is_deleted.is_(False),
                    )
                )
            ).scalars().first()
            if bound_patient is None:
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this conversation.",
                )
        return conv, bound_patient

    async def _load_server_history(self, conversation_id: str) -> List[Dict[str, str]]:
        """Decrypt bounded server-stored user/assistant messages; fail closed on decrypt failure.

        Structurally excludes local-only patient registration intake, follow-up, summary,
        and scribe-denial turns from provider/RAG history while keeping UI history intact.
        """
        stmt = (
            select(AssistantMessage)
            .where(
                AssistantMessage.conversation_id == conversation_id,
                AssistantMessage.tenant_id == self.effective_tenant_id,
            )
            .order_by(AssistantMessage.created_at.asc(), AssistantMessage.id.asc())
        )
        rows = list((await self.db.execute(stmt)).scalars().all())

        run_stmt = select(AssistantRequestRun.execution_receipt_refs).where(
            AssistantRequestRun.conversation_id == conversation_id,
            AssistantRequestRun.tenant_id == self.effective_tenant_id,
            AssistantRequestRun.owner_user_id == self.user_id,
        )
        excluded_msg_ids: set[str] = set()
        # Server-owned tool provenance: map an assistant message to the read tool
        # that produced it so past finance text can be re-checked against the
        # CURRENT actor when this history is assembled for the provider.  Rows
        # without a recorded tool (pre-T032) have no tool provenance and are
        # deliberately left untouched.
        tool_by_message: dict[str, str] = {}
        for run_refs in (await self.db.execute(run_stmt)).scalars().all():
            if not isinstance(run_refs, dict):
                continue
            safe_data = run_refs.get("safe_data") if isinstance(run_refs.get("safe_data"), dict) else {}
            if (
                run_refs.get("provider_excluded") is True
                or run_refs.get("tool") == "create_patient"
                or safe_data.get("original_tool") == "create_patient"
            ):
                for key in ("user_message_id", "assistant_message_id"):
                    mid = run_refs.get(key)
                    if isinstance(mid, str) and mid:
                        excluded_msg_ids.add(mid)
            tool = run_refs.get("tool")
            assistant_msg_id = run_refs.get("assistant_message_id")
            if isinstance(tool, str) and isinstance(assistant_msg_id, str):
                tool_by_message[assistant_msg_id] = tool

        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        refs_to_verify: List[AssistantSourceRef] = []
        seen_ref_keys: set[tuple[str, int]] = set()
        for msg in rows:
            for ref in _extract_public_source_refs(msg.source_refs) or []:
                key = (ref.kind, ref.id)
                if key not in seen_ref_keys:
                    seen_ref_keys.add(key)
                    refs_to_verify.append(ref)
            if msg.author == "tool":
                try:
                    tool_raw = read_assistant_message_content(msg).lstrip()
                except (EncryptionError, DecryptionError) as exc:
                    raise HTTPException(
                        status_code=503,
                        detail="Conversation content cannot be decrypted.",
                    ) from exc
                if tool_raw.startswith("{"):
                    try:
                        parsed_payload = json.loads(tool_raw)
                    except (ValueError, TypeError):
                        parsed_payload = None
                    if isinstance(parsed_payload, dict) and parsed_payload.get(TURN_PAYLOAD_MARKER) is True:
                        for pid in parsed_payload.get("referenced_patient_ids") or []:
                            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                                if not await vis.can_view_patient(pid):
                                    raise HTTPException(
                                        status_code=403,
                                        detail="Patient access is no longer available for this conversation.",
                                    )
        if refs_to_verify:
            await _validate_and_canonicalize_source_refs(
                self.db,
                current_user=self.user,
                tenant_id=self.effective_tenant_id,
                source_refs=refs_to_verify,
            )

        eligible_msgs = [
            msg
            for msg in rows
            if msg.author in {"user", "assistant"}
            and msg.id not in excluded_msg_ids
            and not is_message_provider_excluded(msg.source_refs)
        ]

        history: List[Dict[str, str]] = []
        total_chars = 0
        for msg in eligible_msgs[-_MAX_HISTORY_MESSAGES:]:
            try:
                plaintext = read_assistant_message_content(msg)
            except (EncryptionError, DecryptionError) as exc:
                logger.error(
                    "Failed to decrypt stored history message id=%s: %s",
                    msg.id,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Conversation content cannot be decrypted.",
                ) from exc
            if msg.author == "assistant":
                plaintext = safe_stored_message_for_actor(
                    tool_by_message.get(msg.id), plaintext, user=self.user
                )
            if total_chars + len(plaintext) > _MAX_HISTORY_CHARS:
                remaining = max(0, _MAX_HISTORY_CHARS - total_chars)
                if remaining == 0:
                    break
                plaintext = plaintext[:remaining]
            history.append({"role": msg.author, "content": plaintext})
            total_chars += len(plaintext)
        return history

    async def _reconstruct_turn_from_run(
        self,
        run: AssistantRequestRun,
        *,
        conv: Optional[AssistantConversation],
        raw_client_request_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Revalidate visibility/RBAC and reconstruct saved encrypted result without provider dispatch."""
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        if run.conversation_id:
            conv, _ = await self._load_active_conversation(
                run.conversation_id,
                for_update=False,
                require_patient_visibility=True,
            )

        refs = run.execution_receipt_refs if isinstance(run.execution_receipt_refs, dict) else {}
        if refs.get("request_status") == "committed":
            req_status = "committed"
        else:
            req_status = refs.get("request_status")
            if not isinstance(req_status, str):
                if run.dispatch_state in {"pending", "dispatched"}:
                    req_status = "pending"
                elif run.dispatch_state == "uncertain":
                    req_status = "uncertain"
                elif run.dispatch_state == "capacity_blocked":
                    req_status = "capacity_blocked"
                else:
                    req_status = "failed"

        tool_name = refs.get("tool")
        patient_scope_digest = refs.get("patient_scope_digest")
        patient_scope_digests = refs.get("patient_scope_digests")
        has_patient_scope = bool(refs.get("has_patient_scope"))
        display_req_id = _display_client_request_id(run.client_request_id, raw_client_request_id)

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        digests_to_check: List[str] = []
        if isinstance(patient_scope_digest, str) and patient_scope_digest:
            digests_to_check.append(patient_scope_digest)
        if isinstance(patient_scope_digests, list):
            for d in patient_scope_digests:
                if isinstance(d, str) and d and d not in digests_to_check:
                    digests_to_check.append(d)

        auth_denial = await ai_svc._recheck_replay_authorization(
            tool=tool_name,
            patient_id=conv.patient_id if conv and conv.kind == "patient" else None,
            patient_scope_digest=patient_scope_digest,
            has_patient_scope=has_patient_scope,
        )
        if auth_denial is None and digests_to_check:
            for digest in digests_to_check:
                auth_denial = await ai_svc._recheck_replay_authorization(
                    tool=tool_name,
                    patient_scope_digest=digest,
                    has_patient_scope=True,
                )
                if auth_denial is not None:
                    break
        if auth_denial is not None:
            raise HTTPException(
                status_code=403,
                detail=auth_denial.message or "Access to this request result is denied.",
            )

        if req_status == "pending":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="pending",
                outcome_type="error",
                replayed=True,
                success=False,
                message="الطلب قيد المعالجة حالياً؛ يرجى الانتظار أو إعادة المحاولة بعد لحظات.",
                error="request_pending",
            )
        if req_status == "uncertain":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="uncertain",
                outcome_type="error",
                replayed=True,
                success=False,
                message="تعذر التأكد من إتمام الطلب لدى المزود؛ لن يُعاد الإرسال تلقائياً.",
                error=run.safe_error_code or "request_uncertain",
            )
        if req_status == "capacity_blocked":
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status="capacity_blocked",
                outcome_type="error",
                replayed=True,
                success=False,
                message="سعة مزود الذكاء الاصطناعي مشغولة حالياً؛ لم يتم خصم وحدة من رصيد العيادة.",
                error=run.safe_error_code or "provider_capacity_unavailable",
            )
        if req_status in {"failed", "denied"}:
            safe_err = refs.get("safe_error_code") or run.safe_error_code or "request_failed"
            return AssistantTurnResult(
                request_id=run.id,
                client_request_id=display_req_id,
                conversation_id=run.conversation_id,
                conversation_version=conv.version if conv else None,
                request_status=req_status,  # type: ignore[arg-type]
                outcome_type="error",
                replayed=True,
                success=False,
                message="تعذر إكمال الطلب السابق.",
                error=safe_err,
            )

        # Committed result -> require ENCRYPTION_KEY and decrypt stored product payload
        require_assistant_cipher()

        assistant_msg_id = refs.get("assistant_message_id")
        if not isinstance(assistant_msg_id, str) or not assistant_msg_id:
            raise HTTPException(
                status_code=503,
                detail="Saved assistant response is unavailable.",
            )

        msg_row = (
            await self.db.execute(
                select(AssistantMessage).where(
                    AssistantMessage.id == assistant_msg_id,
                    AssistantMessage.tenant_id == self.effective_tenant_id,
                )
            )
        ).scalars().first()
        if msg_row is None:
            raise HTTPException(
                status_code=404,
                detail="Saved assistant response is no longer available.",
            )
        try:
            decrypted_message = read_assistant_message_content(msg_row)
        except (EncryptionError, DecryptionError) as exc:
            logger.error(
                "Failed to decrypt replayed assistant message id=%s: %s",
                msg_row.id,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail="Conversation content cannot be decrypted.",
            ) from exc

        payload_dict: Optional[Dict[str, Any]] = None
        payload_msg_id = refs.get("payload_message_id")
        if isinstance(payload_msg_id, str) and payload_msg_id:
            payload_row = (
                await self.db.execute(
                    select(AssistantMessage).where(
                        AssistantMessage.id == payload_msg_id,
                        AssistantMessage.tenant_id == self.effective_tenant_id,
                    )
                )
            ).scalars().first()
            if payload_row is None:
                raise HTTPException(
                    status_code=404,
                    detail="Saved assistant response payload is no longer available.",
                )
            try:
                raw_payload = read_assistant_message_content(payload_row)
                parsed_payload = json.loads(raw_payload)
            except (EncryptionError, DecryptionError, ValueError, TypeError) as exc:
                logger.error(
                    "Failed to decrypt replayed payload message id=%s: %s",
                    payload_row.id,
                    type(exc).__name__,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Conversation payload cannot be decrypted.",
                ) from exc
            if isinstance(parsed_payload, dict) and parsed_payload.get(TURN_PAYLOAD_MARKER) is True:
                payload_dict = parsed_payload

        # Recheck all referenced patients and source_refs BEFORE returning any stored content
        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        verified_pids: set[int] = set()
        if payload_dict is not None:
            for pid in payload_dict.get("referenced_patient_ids") or []:
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    if not await vis.can_view_patient(pid):
                        raise HTTPException(
                            status_code=403,
                            detail="Patient access is no longer available for this request.",
                        )
                    verified_pids.add(pid)

        raw_src_refs = (
            payload_dict.get("source_refs")
            if payload_dict is not None and payload_dict.get("source_refs") is not None
            else (refs.get("source_refs") if refs.get("source_refs") is not None else msg_row.source_refs)
        )
        public_src_refs = _extract_public_source_refs(raw_src_refs)
        if public_src_refs:
            await _validate_and_canonicalize_source_refs(
                self.db,
                current_user=self.user,
                tenant_id=self.effective_tenant_id,
                source_refs=public_src_refs,
            )

        draft_previews: List[AssistantActionDraftPreview] = []
        action_groups: List[Any] = []
        draft_ids = refs.get("draft_ids") or []
        if isinstance(draft_ids, list) and draft_ids:
            from backend.services.assistant_actions_service import (
                validate_action_target_and_authority,
            )

            draft_rows = list(
                (
                    await self.db.execute(
                        select(AssistantActionDraft)
                        .where(
                            AssistantActionDraft.id.in_(draft_ids),
                            AssistantActionDraft.tenant_id == self.effective_tenant_id,
                            AssistantActionDraft.owner_user_id == self.user_id,
                        )
                        .order_by(AssistantActionDraft.step_index.asc())
                    )
                ).scalars().all()
            )
            if len(draft_rows) != len(draft_ids):
                raise HTTPException(
                    status_code=404,
                    detail="Saved action draft is no longer available.",
                )

            from backend.services.assistant_actions_service import (
                _dependency_message,
                _latest_draft_for_action,
                _latest_execution_for_action,
                build_action_group_preview,
                refresh_group_dependencies,
                resolve_draft_dependency,
            )

            action_ids: List[str] = []
            group_ids: List[str] = []
            for row in draft_rows:
                if row.action_id not in action_ids:
                    action_ids.append(row.action_id)
                if row.group_id and row.group_id not in group_ids:
                    group_ids.append(row.group_id)

            current_rows: List[AssistantActionDraft] = []
            if conv is not None and (group_ids or any(r.depends_on_action_id for r in draft_rows)):
                group_stmt = select(AssistantActionDraft).where(
                    AssistantActionDraft.tenant_id == self.effective_tenant_id,
                    AssistantActionDraft.owner_user_id == self.user_id,
                    AssistantActionDraft.conversation_id == conv.id,
                )
                if group_ids:
                    group_stmt = group_stmt.where(AssistantActionDraft.group_id.in_(group_ids))
                else:
                    related = list(action_ids) + [
                        r.depends_on_action_id for r in draft_rows if r.depends_on_action_id
                    ]
                    group_stmt = group_stmt.where(
                        AssistantActionDraft.action_id.in_([a for a in related if a])
                    )
                group_rows = list((await self.db.execute(group_stmt)).scalars().all())
                before = {(r.action_id, int(r.version)) for r in group_rows}
                current_rows = await refresh_group_dependencies(
                    self.db,
                    current_user=self.user,
                    tenant_id=self.effective_tenant_id,
                    conv=conv,
                    drafts=group_rows,
                )
                if any((r.action_id, int(r.version)) not in before for r in current_rows):
                    await self.db.commit()
                    await _bind_postgres_rls_context(
                        self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
                    )
                    current_rows = []
                    for aid in action_ids:
                        latest = await _latest_draft_for_action(
                            self.db,
                            tenant_id=self.effective_tenant_id,
                            owner_user_id=self.user_id,
                            action_id=aid,
                            conversation_id=conv.id,
                        )
                        if latest is not None:
                            current_rows.append(latest)
                    if group_ids:
                        extra = list(
                            (
                                await self.db.execute(
                                    select(AssistantActionDraft).where(
                                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                                        AssistantActionDraft.owner_user_id == self.user_id,
                                        AssistantActionDraft.conversation_id == conv.id,
                                        AssistantActionDraft.group_id.in_(group_ids),
                                    )
                                )
                            ).scalars().all()
                        )
                        by_action = {r.action_id: r for r in current_rows}
                        for row in extra:
                            prev = by_action.get(row.action_id)
                            if prev is None or int(row.version) > int(prev.version):
                                by_action[row.action_id] = row
                        current_rows = list(by_action.values())
                else:
                    current_rows = current_rows or draft_rows
            else:
                current_rows = []
                for aid in action_ids:
                    latest = await _latest_draft_for_action(
                        self.db,
                        tenant_id=self.effective_tenant_id,
                        owner_user_id=self.user_id,
                        action_id=aid,
                    )
                    if latest is not None:
                        current_rows.append(latest)
            current_rows.sort(key=lambda r: (int(r.step_index or 0), int(r.version)))

            stored_intake_warnings: List[str] = []
            stored_info_warnings: List[str] = []
            stored_deferred_payment_amount: Optional[str] = None
            if payload_dict is not None and isinstance(payload_dict.get("data"), dict):
                raw_w = payload_dict["data"].get("warnings")
                if isinstance(raw_w, list):
                    stored_intake_warnings = [
                        str(w) for w in raw_w if isinstance(w, str) and w in BLOCKING_INTAKE_WARNINGS
                    ]
                    stored_info_warnings = [
                        str(w) for w in raw_w if isinstance(w, str) and w in INFORMATIONAL_DRAFT_WARNINGS
                    ]
                raw_def = payload_dict["data"].get("deferred_payment_amount")
                if isinstance(raw_def, str) and raw_def.strip():
                    stored_deferred_payment_amount = raw_def.strip()

            for d_row in current_rows:
                if d_row.patient_id is not None and not await vis.can_view_patient(d_row.patient_id):
                    raise HTTPException(
                        status_code=403,
                        detail="Patient access is no longer available for this action draft.",
                    )
                d_params = read_assistant_draft_parameters(d_row)
                validated_d = await validate_action_target_and_authority(
                    self.db,
                    current_user=self.user,
                    tenant_id=self.effective_tenant_id,
                    conv=conv,
                    tool_name=d_row.tool_name,
                    params=d_params,
                    patient_id=d_row.patient_id,
                    care_session_id=d_row.care_session_id,
                    require_complete=False,
                    check_care_session_open=False,
                    check_availability=False,
                    allow_reviewed_provenance=True,
                )
                exec_row = await _latest_execution_for_action(
                    self.db,
                    tenant_id=self.effective_tenant_id,
                    owner_user_id=self.user_id,
                    action_id=d_row.action_id,
                    conversation_id=d_row.conversation_id,
                    group_id=d_row.group_id,
                    draft_version=int(d_row.version),
                    draft_id=str(d_row.id),
                )
                if (
                    exec_row is not None
                    and exec_row.target_entity_type == "patient"
                    and exec_row.target_entity_id
                ):
                    try:
                        created_pid = int(exec_row.target_entity_id)
                    except (TypeError, ValueError):
                        created_pid = None
                    if created_pid is not None and not await vis.can_view_patient(created_pid):
                        raise HTTPException(
                            status_code=403,
                            detail="Patient access is no longer available for this action draft.",
                        )
                resolution = await resolve_draft_dependency(
                    self.db,
                    draft=d_row,
                    tenant_id=self.effective_tenant_id,
                    owner_user_id=self.user_id,
                    current_user=self.user,
                    conversation_id=d_row.conversation_id,
                    visibility=vis,
                )
                dependency_status = resolution.status
                if (
                    dependency_status == "satisfied"
                    and resolution.resolved_patient_id is not None
                    and d_row.patient_id is not None
                    and int(d_row.patient_id) != int(resolution.resolved_patient_id)
                ):
                    dependency_status = "blocked_conflict"
                is_done = (
                    exec_row is not None
                    or d_row.state in {"succeeded", "failed", "uncertain"}
                )
                merged_warnings: List[str] = []
                if not is_done:
                    for w in list(stored_intake_warnings) + list(stored_info_warnings) + list(validated_d.warnings):
                        if w not in merged_warnings:
                            merged_warnings.append(w)
                else:
                    for w in list(stored_info_warnings):
                        if w not in merged_warnings:
                            merged_warnings.append(w)
                draft_previews.append(
                    build_draft_preview(
                        d_row,
                        patient_name=(
                            validated_d.patient.name
                            if validated_d.patient is not None
                            else None
                        ),
                        execution=exec_row,
                        missing_fields=[] if is_done else validated_d.missing_fields,
                        warnings=merged_warnings,
                        duplicate_candidates=[] if is_done else validated_d.duplicate_candidates,
                        clinic_timezone=validated_d.clinic_timezone,
                        scheduled_at_local=validated_d.scheduled_at_local,
                        duration_minutes=validated_d.duration_minutes,
                        doctor_id=validated_d.doctor_id,
                        doctor_name=validated_d.doctor_name,
                        storage_location=validated_d.storage_location,
                        storage_location_label=validated_d.storage_location_label,
                        work_item_id=validated_d.work_item_id,
                        procedure_code=validated_d.procedure_code,
                        tooth_key=validated_d.tooth_key,
                        reviewed_note_content=validated_d.reviewed_note_content,
                        addendum_reason=validated_d.addendum_reason,
                        amount=validated_d.amount,
                        currency=validated_d.currency,
                        payment_notes=validated_d.payment_notes,
                        current_patient_due=validated_d.current_patient_due,
                        treatment_procedure=validated_d.treatment_procedure,
                        treatment_status=validated_d.treatment_status,
                        treatment_cost=validated_d.treatment_cost,
                        treatment_diagnosis=validated_d.treatment_diagnosis,
                        tooth_condition=validated_d.tooth_condition,
                        clinical_notes=validated_d.clinical_notes,
                        knowledge_text=validated_d.knowledge_text,
                        knowledge_category=validated_d.knowledge_category,
                        knowledge_item_id=validated_d.knowledge_item_id,
                        knowledge_source=validated_d.knowledge_source,
                        knowledge_created_at=validated_d.knowledge_created_at,
                        knowledge_actor_name=validated_d.knowledge_actor_name,
                        knowledge_actor_id=validated_d.knowledge_actor_id,
                        dependency_status=dependency_status,
                        dependency_message=_dependency_message(dependency_status),
                        resolved_patient_id=resolution.resolved_patient_id,
                        deferred_payment_amount=(
                            stored_deferred_payment_amount if int(d_row.step_index or 0) == 0 else None
                        ),
                    )
                )

            if conv is not None:
                for gid in group_ids:
                    group_preview = await build_action_group_preview(
                        self.db,
                        current_user=self.user,
                        tenant_id=self.effective_tenant_id,
                        drafts=current_rows,
                        group_id=gid,
                        visibility=vis,
                        draft_previews=draft_previews,
                    )
                    if group_preview is not None:
                        action_groups.append(group_preview)

        outcome_type = refs.get("outcome_type") or (
            "action_draft" if draft_previews else "answer"
        )
        safe_err = refs.get("safe_error_code") or run.safe_error_code
        is_success = outcome_type != "error" and safe_err is None
        rehydrated_data: Optional[Dict[str, Any]] = None
        if payload_dict is not None and isinstance(payload_dict.get("data"), dict):
            rehydrated_data = dict(payload_dict["data"])
            rehydrated_data.pop("duplicate_candidates", None)
        elif isinstance(refs.get("safe_data"), dict):
            rehydrated_data = dict(refs["safe_data"])

        if draft_previews:
            first_draft = draft_previews[0]
            draft_meta = {
                "required_confirmation": first_draft.state in {"collecting", "ready"},
                "pending_tool": first_draft.tool_name,
                "draft_id": first_draft.draft_id,
                "action_id": first_draft.action_id,
                "draft_version": first_draft.version,
                "draft_state": first_draft.state,
                "policy_version": first_draft.policy_version,
                "patient_id": first_draft.patient_id,
                "patient_name": first_draft.patient_name,
                "care_session_id": first_draft.care_session_id,
                "expires_at": first_draft.expires_at.isoformat(),
                "confirmation_eligible": first_draft.confirmation_eligible,
                "parameters": first_draft.parameters,
                "missing_fields": first_draft.missing_fields,
                "warnings": first_draft.warnings,
                "duplicate_candidates": first_draft.duplicate_candidates,
                "saved": bool(first_draft.saved),
                "approved": bool(first_draft.approved),
            }
            if first_draft.clinic_timezone is not None:
                draft_meta["clinic_timezone"] = first_draft.clinic_timezone
            if first_draft.scheduled_at_local is not None:
                draft_meta["scheduled_at_local"] = first_draft.scheduled_at_local
            if first_draft.duration_minutes is not None:
                draft_meta["duration_minutes"] = first_draft.duration_minutes
            if first_draft.doctor_id is not None:
                draft_meta["doctor_id"] = first_draft.doctor_id
            if first_draft.doctor_name is not None:
                draft_meta["doctor_name"] = first_draft.doctor_name
            if first_draft.treatment_procedure is not None:
                draft_meta["treatment_procedure"] = first_draft.treatment_procedure
            if first_draft.treatment_status is not None:
                draft_meta["treatment_status"] = first_draft.treatment_status
            if first_draft.treatment_cost is not None:
                draft_meta["treatment_cost"] = first_draft.treatment_cost
            if first_draft.treatment_diagnosis is not None:
                draft_meta["treatment_diagnosis"] = first_draft.treatment_diagnosis
            if first_draft.tooth_condition is not None:
                draft_meta["tooth_condition"] = first_draft.tooth_condition
            if first_draft.clinical_notes is not None:
                draft_meta["clinical_notes"] = first_draft.clinical_notes
            if first_draft.deferred_payment_amount is not None:
                draft_meta["deferred_payment_amount"] = first_draft.deferred_payment_amount
            rehydrated_data = {**(rehydrated_data or {}), **draft_meta}
            if not first_draft.confirmation_challenge:
                rehydrated_data.pop("confirmation_challenge", None)
        if refs.get("provider_excluded") is True:
            rehydrated_data = {**(rehydrated_data or {}), "provider_excluded": True}

        # T032 corrective review: a stored result was projected under the role
        # that created it.  Re-check it under the CURRENT actor so a finance
        # payload created while finance-authorized is not disclosed after a role
        # change (GET /requests, idempotent send replay).  This is server-owned,
        # uses only the recorded tool identifier, and never re-dispatches a tool.
        rehydrated_data = recheck_stored_read_for_actor(
            tool_name,
            rehydrated_data,
            user=self.user,
            authorized_patient_ids=verified_pids or None,
        )
        decrypted_message = safe_stored_message_for_actor(
            tool_name, decrypted_message, user=self.user
        )

        rehydrated_suggestions = (
            sanitize_suggestions(payload_dict.get("suggestions"))
            if payload_dict is not None
            else sanitize_suggestions(refs.get("suggestions"))
        )
        rehydrated_freshness = (
            payload_dict.get("freshness")
            if payload_dict is not None and isinstance(payload_dict.get("freshness"), dict)
            else refs.get("freshness")
        )
        rehydrated_missing = (
            payload_dict.get("missing_data")
            if payload_dict is not None and isinstance(payload_dict.get("missing_data"), list)
            else refs.get("missing_data")
        )
        rehydrated_clarification = (
            payload_dict.get("clarification")
            if payload_dict is not None and isinstance(payload_dict.get("clarification"), dict)
            else refs.get("clarification")
        )

        return AssistantTurnResult(
            request_id=run.id,
            client_request_id=display_req_id,
            conversation_id=run.conversation_id,
            conversation_version=conv.version if conv else None,
            request_status="committed",
            outcome_type=outcome_type,  # type: ignore[arg-type]
            replayed=True,
            success=is_success,
            message=decrypted_message,
            tool=tool_name,
            risk_level=refs.get("risk_level"),
            error=safe_err if not is_success else None,
            user_message_id=refs.get("user_message_id"),
            assistant_message_id=assistant_msg_id,
            clarification=rehydrated_clarification,
            action_drafts=draft_previews,
            action_groups=action_groups,
            source_refs=public_src_refs,
            freshness=rehydrated_freshness,
            missing_data=rehydrated_missing,
            data=rehydrated_data,
            suggestions=rehydrated_suggestions,
        )

    async def get_request_result(self, request_id: str) -> AssistantTurnResult:
        """SPEC §8: Retrieve a committed/failed/pending/uncertain request result without inference."""
        require_assistant_cipher()
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
        )
        emergency_block = await evaluate_assistant_emergency_block(
            self.db, self.effective_tenant_id
        )
        if emergency_block:
            raise_assistant_rollout_http_error(*emergency_block)
        run = (
            await self.db.execute(
                select(AssistantRequestRun).where(
                    AssistantRequestRun.id == request_id,
                    AssistantRequestRun.tenant_id == self.effective_tenant_id,
                    AssistantRequestRun.owner_user_id == self.user_id,
                )
            )
        ).scalars().first()
        if run is None:
            raise HTTPException(status_code=404, detail="Request not found")

        conv: Optional[AssistantConversation] = None
        if run.conversation_id:
            conv, _ = await self._load_active_conversation(
                run.conversation_id,
                for_update=False,
                require_patient_visibility=True,
            )

        return await self._reconstruct_turn_from_run(run, conv=conv)

    @staticmethod
    def _detect_local_confirmation_intent(text_value: str) -> Optional[bool]:
        """Return True for short textual confirm, False for short textual cancel, or None otherwise."""
        clean = (text_value or "").strip().lower()
        tokens = re.findall(r"\w+", clean)
        if not tokens or len(tokens) > 4 or any(ch.isdigit() for ch in clean):
            return None
        token_set = set(tokens)
        is_yes = any(w in token_set for w in _CONFIRMATION_WORDS)
        is_no = any(w in token_set for w in _REJECTION_WORDS)
        if is_yes and not is_no and token_set.issubset(_CONFIRMATION_WORDS | _CONFIRMATION_FILLER):
            return True
        if is_no and not is_yes and token_set.issubset(_REJECTION_WORDS | _CONFIRMATION_FILLER):
            return False
        return None

    async def _try_handle_local_draft_confirm_or_cancel(
        self,
        *,
        conv: AssistantConversation,
        text_input: str,
        validated_client_refs: Optional[List[Dict[str, Any]]],
        raw_client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        trace_id: Optional[str],
    ) -> Optional[AssistantTurnResult]:
        """Handle local textual confirm/cancel on active unexecuted drafts with 0 charge & 0 inference."""
        intent = self._detect_local_confirmation_intent(text_input)
        if intent is None:
            return None

        from backend.services.assistant_actions_service import effective_confirmation_deadline

        now = _utcnow()
        drafts_probe_raw = list(
            (
                await self.db.execute(
                    select(AssistantActionDraft)
                    .where(
                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                        AssistantActionDraft.conversation_id == conv.id,
                        AssistantActionDraft.state.in_(("collecting", "ready")),
                        AssistantActionDraft.invalidated_at.is_(None),
                        AssistantActionDraft.expires_at > now,
                    )
                    .order_by(AssistantActionDraft.created_at.desc(), AssistantActionDraft.step_index.asc())
                )
            ).scalars().all()
        )
        drafts_probe = [
            d
            for d in drafts_probe_raw
            if d.state != "ready"
            or ((dl := effective_confirmation_deadline(d)) is not None and dl > now)
        ]
        if not drafts_probe:
            return None

        # Lock conversation & refresh ORM state to serialize against concurrent DELETE / duplicate keys
        locked_conv, bound_patient = await self._load_active_conversation(
            conv.id, for_update=True, require_patient_visibility=True
        )
        now = _utcnow()

        # Re-read owner-scoped run AFTER acquiring conversation lock before acting or falling through
        if raw_client_request_id:
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                    .execution_options(populate_existing=True)
                )
            ).scalars().first()
            if existing_run is not None:
                refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                stored_op = refs.get("operation")
                stored_fp = refs.get("request_fingerprint")
                if (
                    existing_run.conversation_id != locked_conv.id
                    or (stored_op is not None and stored_op != "conversation_send")
                    or (stored_fp is not None and stored_fp != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return await self._reconstruct_turn_from_run(
                    existing_run,
                    conv=locked_conv,
                    raw_client_request_id=raw_client_request_id,
                )

        active_drafts_raw = list(
            (
                await self.db.execute(
                    select(AssistantActionDraft)
                    .where(
                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                        AssistantActionDraft.conversation_id == locked_conv.id,
                        AssistantActionDraft.state.in_(("collecting", "ready")),
                        AssistantActionDraft.invalidated_at.is_(None),
                        AssistantActionDraft.expires_at > now,
                    )
                    .order_by(AssistantActionDraft.created_at.desc(), AssistantActionDraft.step_index.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalars().all()
        )
        active_drafts = [
            d
            for d in active_drafts_raw
            if d.state != "ready"
            or ((dl := effective_confirmation_deadline(d)) is not None and dl > now)
        ]

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        chat_perm_err = ai_svc.executor._permission_error("response")
        if chat_perm_err:
            raise HTTPException(
                status_code=403,
                detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
            )

        vis = get_visibility_service(self.db, self.user, self.effective_tenant_id)
        for d_row in active_drafts:
            tool_perm_err = ai_svc.executor._permission_error(d_row.tool_name)
            if tool_perm_err:
                raise HTTPException(
                    status_code=403,
                    detail=tool_perm_err.get("message", "ليس لديك صلاحية للوصول إلى هذا الإجراء."),
                )
            cap_err = await ai_svc.executor._commercial_capability_error(d_row.tool_name)
            if cap_err:
                raise HTTPException(
                    status_code=403,
                    detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
                )
            rollout_err = await ai_svc.executor._rollout_error(d_row.tool_name)
            if rollout_err:
                raise HTTPException(
                    status_code=403,
                    detail=rollout_err.get("message", "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
                )
            if d_row.patient_id is not None and not await vis.can_view_patient(d_row.patient_id):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this action draft.",
                )

        trusted_refs: Optional[List[AssistantSourceRef]] = None
        seen_r: set[tuple[str, int]] = set()
        collected_r: List[AssistantSourceRef] = []
        if locked_conv.kind == "patient" and locked_conv.patient_id is not None:
            seen_r.add(("patient", locked_conv.patient_id))
            collected_r.append(AssistantSourceRef(kind="patient", id=locked_conv.patient_id))
        for cr in validated_client_refs or []:
            key = (str(cr["kind"]), int(cr["id"]))
            if key not in seen_r:
                seen_r.add(key)
                collected_r.append(AssistantSourceRef(kind=cr["kind"], id=cr["id"]))

        draft_patient_id: Optional[int] = None
        if not active_drafts:
            # Drafts existed when this request entered, then became inactive while waiting for lock;
            # resolve locally at zero quota / zero inference instead of falling through to provider/capacity.
            outcome_type = "answer"
            risk_level = "SAFE"
            msg_text = "تم إلغاء أو معالجة المسودة المعلقة بالفعل؛ لا توجد مسودة نشطة حالياً."
            turn_previews: List[AssistantActionDraftPreview] = []
            payload_data: Dict[str, Any] = {
                "action_state": "no_active_draft",
                "saved": False,
                "approved": False,
            }
        else:
            # Restrict to the latest active group or draft row so old stale steps don't pile up
            latest_group = active_drafts[0].group_id
            if latest_group:
                target_drafts = sorted(
                    [d for d in active_drafts if d.group_id == latest_group],
                    key=lambda d: d.step_index,
                )
            else:
                target_drafts = [active_drafts[0]]

            from backend.services.assistant_actions_service import (
                validate_action_target_and_authority,
            )

            draft_previews = []
            for d_item in target_drafts:
                d_params = read_assistant_draft_parameters(d_item)
                validated_d = await validate_action_target_and_authority(
                    self.db,
                    current_user=self.user,
                    tenant_id=self.effective_tenant_id,
                    conv=conv,
                    tool_name=d_item.tool_name,
                    params=d_params,
                    patient_id=d_item.patient_id,
                    care_session_id=d_item.care_session_id,
                    require_complete=False,
                    check_care_session_open=False,
                    check_availability=False,
                    allow_reviewed_provenance=True,
                )
                draft_previews.append(
                    build_draft_preview(
                        d_item,
                        patient_name=validated_d.patient.name if validated_d.patient is not None else None,
                        missing_fields=validated_d.missing_fields,
                        warnings=validated_d.warnings,
                        duplicate_candidates=validated_d.duplicate_candidates,
                        clinic_timezone=validated_d.clinic_timezone,
                        scheduled_at_local=validated_d.scheduled_at_local,
                        duration_minutes=validated_d.duration_minutes,
                        doctor_id=validated_d.doctor_id,
                        doctor_name=validated_d.doctor_name,
                        storage_location=validated_d.storage_location,
                        storage_location_label=validated_d.storage_location_label,
                        work_item_id=validated_d.work_item_id,
                        procedure_code=validated_d.procedure_code,
                        tooth_key=validated_d.tooth_key,
                        reviewed_note_content=validated_d.reviewed_note_content,
                        addendum_reason=validated_d.addendum_reason,
                        amount=validated_d.amount,
                        currency=validated_d.currency,
                        payment_notes=validated_d.payment_notes,
                        current_patient_due=validated_d.current_patient_due,
                        treatment_procedure=validated_d.treatment_procedure,
                        treatment_status=validated_d.treatment_status,
                        treatment_cost=validated_d.treatment_cost,
                        treatment_diagnosis=validated_d.treatment_diagnosis,
                        tooth_condition=validated_d.tooth_condition,
                        clinical_notes=validated_d.clinical_notes,
                        knowledge_text=validated_d.knowledge_text,
                        knowledge_category=validated_d.knowledge_category,
                        knowledge_item_id=validated_d.knowledge_item_id,
                        knowledge_source=validated_d.knowledge_source,
                        knowledge_created_at=validated_d.knowledge_created_at,
                        knowledge_actor_name=validated_d.knowledge_actor_name,
                        knowledge_actor_id=validated_d.knowledge_actor_id,
                    )
                )
            first_preview = draft_previews[0]
            draft_patient_id = first_preview.patient_id
            for d_row in target_drafts:
                if d_row.patient_id is not None and ("patient", d_row.patient_id) not in seen_r:
                    seen_r.add(("patient", d_row.patient_id))
                    collected_r.append(AssistantSourceRef(kind="patient", id=d_row.patient_id))

            if intent is True:
                # Confirm phrase NEVER executes domain writers in T020; keeps draft unsaved/unapproved
                outcome_type = "action_draft"
                risk_level = "CONFIRMATION_REQUIRED"
                msg_text = (
                    f"⚠️ هذا الإجراء ({first_preview.tool_name}) يتطلب تأكيداً صريحاً عبر بطاقة المعاينة؛ "
                    "التأكيد النصي لا ينفذ تعديلات تلقائياً ولم يتم حفظ أي بيانات."
                )
                turn_previews = draft_previews
                payload_data = ai_svc._build_action_preview_dict(
                    tool_name=first_preview.tool_name,
                    params=first_preview.parameters,
                    draft=first_preview,
                )
                payload_data["action_state"] = "pending_confirmation"
            else:
                for d_row in target_drafts:
                    d_row.state = "cancelled"
                    d_row.invalidated_at = now
                from backend.services.assistant_actions_service import (
                    _clear_legacy_state_manager_if_matching,
                )

                for d_row in target_drafts:
                    _clear_legacy_state_manager_if_matching(
                        self.effective_tenant_id, self.user_id, d_row.action_id
                    )
                outcome_type = "answer"
                risk_level = "SAFE"
                msg_text = "تم إلغاء المسودة المعلقة؛ لم يتم حفظ أي تعديل."
                turn_previews = []
                payload_data = {
                    "action_state": "cancelled",
                    "cancelled_draft_ids": [d.id for d in target_drafts],
                    "saved": False,
                    "approved": False,
                }

        trusted_refs = collected_r or None
        trusted_ref_dicts = [{"kind": r.kind, "id": r.id} for r in trusted_refs] if trusted_refs else None
        referenced_pids = extract_referenced_patient_ids(
            bound_patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else None,
            resolved_patient_id=draft_patient_id,
            trusted_refs=trusted_refs,
        )

        local_reg_provider_excluded = bool(
            active_drafts and any(d.tool_name == "create_patient" for d in target_drafts)
        ) if active_drafts else False
        if local_reg_provider_excluded:
            payload_data = {**payload_data, "provider_excluded": True}

        request_id = str(uuid.uuid4())
        user_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="user",
            content=text_input,
            source_refs=_merge_message_source_refs(
                validated_client_refs or None,
                provider_excluded=local_reg_provider_excluded,
            ),
        )
        assistant_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="assistant",
            content=msg_text,
            source_refs=_merge_message_source_refs(
                trusted_ref_dicts,
                provider_excluded=local_reg_provider_excluded,
            ),
        )
        product_payload = {
            TURN_PAYLOAD_MARKER: True,
            "message": msg_text,
            "data": payload_data,
            "source_refs": trusted_ref_dicts,
            "referenced_patient_ids": referenced_pids,
        }
        if local_reg_provider_excluded:
            product_payload["provider_excluded"] = True
        payload_msg = store_assistant_message(
            self.db,
            conversation_id=locked_conv.id,
            tenant_id=self.effective_tenant_id,
            author="tool",
            content=json.dumps(product_payload, ensure_ascii=False),
            source_refs=_merge_message_source_refs(
                trusted_ref_dicts,
                provider_excluded=local_reg_provider_excluded,
            ),
        )
        await self.db.flush()

        locked_conv.version = int(locked_conv.version or 1) + 1
        # T036/R3: anchor at the EXACT persisted latest message timestamp, never
        # a fresh clock reading sampled before the messages were stored.  Both
        # send paths therefore persist expires_at == last_message_at + 30 days.
        anchor = await persisted_message_anchor(
            self.db, conversation_id=locked_conv.id, tenant_id=self.effective_tenant_id
        ) or _as_utc(locked_conv.created_at) or now
        locked_conv.last_message_at = anchor
        locked_conv.expires_at = anchor + timedelta(days=CONVERSATION_RETENTION_DAYS)

        turn_result = AssistantTurnResult(
            request_id=request_id,
            client_request_id=raw_client_request_id or _display_client_request_id(run_client_req_id),
            conversation_id=locked_conv.id,
            conversation_version=locked_conv.version,
            request_status="committed",
            outcome_type=outcome_type,  # type: ignore[arg-type]
            replayed=False,
            success=True,
            message=msg_text,
            tool="response",
            risk_level=risk_level,
            user_message_id=user_msg.id,
            assistant_message_id=assistant_msg.id,
            action_drafts=turn_previews,
            source_refs=trusted_refs,
            data=payload_data,
        )
        receipt_refs = _turn_result_to_safe_receipt_refs(
            turn_result,
            request_fingerprint=req_fingerprint,
            operation="conversation_send",
            request_status="committed",
            patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else draft_patient_id,
            tenant_id=self.effective_tenant_id,
            has_patient_scope=bool(referenced_pids),
            payload_message_id=payload_msg.id,
            referenced_patient_ids=referenced_pids,
            provider_excluded=local_reg_provider_excluded,
        )
        run_row = AssistantRequestRun(
            id=request_id,
            tenant_id=self.effective_tenant_id,
            owner_user_id=self.user_id,
            conversation_id=locked_conv.id,
            client_request_id=run_client_req_id,
            provider_profile_id="local",
            limit_group="local",
            model_name="local",
            dispatch_state="succeeded",
            safe_error_code=None,
            execution_receipt_refs=receipt_refs,
            diagnostic_expires_at=default_diagnostic_expires_at(),
        )
        self.db.add(run_row)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.effective_tenant_id, user_id=self.user_id
            )
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if existing_run is not None:
                e_refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                if (
                    existing_run.conversation_id != locked_conv.id
                    or (e_refs.get("operation") is not None and e_refs.get("operation") != "conversation_send")
                    or (e_refs.get("request_fingerprint") is not None and e_refs.get("request_fingerprint") != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                return await self._reconstruct_turn_from_run(
                    existing_run, conv=None, raw_client_request_id=raw_client_request_id
                )
            raise

        await ai_svc._log_safe_diagnostic(
            trace_id=trace_id or request_id,
            intent="local_confirm" if intent else "local_cancel",
            tool="response",
            model_used=None,
            execution_time_ms=0,
            tokens_in=0,
            tokens_out=0,
            status="SUCCESS",
            error_type=None,
            policy_check=True,
            scribe_mode=False,
        )
        return turn_result

    async def _try_handle_local_patient_registration_intake(
        self,
        *,
        conv: AssistantConversation,
        text_input: str,
        validated_client_refs: Optional[List[Dict[str, Any]]],
        raw_client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        scribe_mode: bool,
        trace_id: Optional[str],
    ) -> Optional[AssistantTurnResult]:
        """Handle local patient registration intake and collecting follow-ups with 0 LLM calls and 0 quota."""
        from backend.ai.agent.intent_detector import get_intent_detector

        detector = get_intent_detector()
        detected = detector.detect(text_input)
        is_direct_registration = bool(
            detected is not None and detected.intent == "patient_registration"
        )

        active_collecting_draft: Optional[AssistantActionDraft] = None
        existing_params: Dict[str, Any] = {}
        allow_bare_dob = False
        allow_bare_age = False
        locked_conv = conv

        if not is_direct_registration:
            # Quick check: only consider follow-ups in conversations that have create_patient drafts
            has_reg_draft = (
                await self.db.execute(
                    select(AssistantActionDraft.id).where(
                        AssistantActionDraft.tenant_id == self.effective_tenant_id,
                        AssistantActionDraft.owner_user_id == self.user_id,
                        AssistantActionDraft.conversation_id == conv.id,
                        AssistantActionDraft.tool_name == "create_patient",
                    ).limit(1)
                )
            ).first()
            if has_reg_draft is None:
                return None

            # Do not touch unrelated questions/commands (e.g. "Explain what oral hygiene means.")
            if not should_attempt_registration_followup(
                detector, text_input, allow_bare_dob=True, allow_bare_age=True
            ):
                return None

            # Canonical lock order: AssistantConversation FOR UPDATE -> AssistantActionDraft FOR UPDATE (id ASC)
            locked_conv, _ = await self._load_active_conversation(
                conv.id, for_update=True, require_patient_visibility=True
            )
            now = _utcnow()

            # Re-check idempotency under lock
            if raw_client_request_id:
                existing_run = (
                    await self.db.execute(
                        select(AssistantRequestRun)
                        .where(
                            AssistantRequestRun.tenant_id == self.effective_tenant_id,
                            AssistantRequestRun.owner_user_id == self.user_id,
                            AssistantRequestRun.client_request_id == run_client_req_id,
                        )
                        .execution_options(populate_existing=True)
                    )
                ).scalars().first()
                if existing_run is not None:
                    refs = (
                        existing_run.execution_receipt_refs
                        if isinstance(existing_run.execution_receipt_refs, dict)
                        else {}
                    )
                    stored_op = refs.get("operation")
                    stored_fp = refs.get("request_fingerprint")
                    if (
                        existing_run.conversation_id != locked_conv.id
                        or (stored_op is not None and stored_op != "conversation_send")
                        or (stored_fp is not None and stored_fp != req_fingerprint)
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="Conflicting replay for client_request_id.",
                        )
                    return await self._reconstruct_turn_from_run(
                        existing_run,
                        conv=locked_conv,
                        raw_client_request_id=raw_client_request_id,
                    )

            all_locked_drafts = list(
                (
                    await self.db.execute(
                        select(AssistantActionDraft)
                        .where(
                            AssistantActionDraft.tenant_id == self.effective_tenant_id,
                            AssistantActionDraft.owner_user_id == self.user_id,
                            AssistantActionDraft.conversation_id == locked_conv.id,
                        )
                        .order_by(AssistantActionDraft.id.asc())
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                ).scalars().all()
            )
            latest_by_action: Dict[str, AssistantActionDraft] = {}
            for d in all_locked_drafts:
                prev = latest_by_action.get(d.action_id)
                if prev is None or int(d.version) > int(prev.version):
                    latest_by_action[d.action_id] = d

            eligible_collecting: List[AssistantActionDraft] = []
            for d in latest_by_action.values():
                if (
                    d.tool_name != "create_patient"
                    or d.state != "collecting"
                    or d.invalidated_at is not None
                    or (_as_utc(d.expires_at) or now) <= now
                ):
                    continue
                existing_exec = (
                    await self.db.execute(
                        select(AssistantExecution.id).where(
                            AssistantExecution.tenant_id == self.effective_tenant_id,
                            AssistantExecution.owner_user_id == self.user_id,
                            AssistantExecution.action_id == d.action_id,
                            AssistantExecution.draft_version == int(d.version),
                        )
                    )
                ).first()
                if existing_exec is None:
                    eligible_collecting.append(d)

            from backend.services.ai_service import AIService

            ai_svc_check = AIService(self.db, self.user, system_bind=self.system_bind)
            await ai_svc_check._ensure_tenant_and_plan()
            quota_err = await ai_svc_check._check_commercial_access()
            if quota_err is not None:
                raise HTTPException(
                    status_code=403,
                    detail=quota_err.message or "الخدمة غير متاحة وفق الباقة الحالية.",
                )

            if len(eligible_collecting) > 1:
                # Ambiguous continuation across multiple collecting drafts -> fail closed locally
                msg_text = (
                    "⚠️ توجد أكثر من مسودة تسجيل مريض قيد الاستكمال في هذه المحادثة. "
                    "يرجى تعديل أو إكمال المسودة المقصودة مباشرة من بطاقة المعاينة، أو بدء تسجيل مريض جديد صراحةً."
                )
                return await ai_svc_check._persist_durable_turn(
                    conversation=locked_conv,
                    resolved_patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else None,
                    text_input=text_input,
                    outcome_type="answer",
                    message_text=msg_text,
                    tool_name="response",
                    params={},
                    tool_result=None,
                    risk_level="SAFE",
                    safe_error="ambiguous_draft_continuation",
                    suggestions=None,
                    validated_client_refs=validated_client_refs,
                    request_id=str(uuid.uuid4()),
                    client_request_id=raw_client_request_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation="conversation_send",
                    has_patient_scope=bool(locked_conv.kind == "patient" and locked_conv.patient_id is not None),
                    dispatched=False,
                    provider_excluded=True,
                    extra_safe_data={
                        "action_state": "ambiguous_continuation",
                        "saved": False,
                        "approved": False,
                        "original_tool": "create_patient",
                    },
                )

            if len(eligible_collecting) == 0:
                # Stale continuation: if text contains explicit registration identity fields, fail closed locally
                if not should_attempt_registration_followup(
                    detector, text_input, allow_bare_dob=False, allow_bare_age=False
                ):
                    return None
                msg_text = (
                    "⚠️ لا توجد مسودة تسجيل مريض نشطة قيد الاستكمال حالياً (ربما انتهت صلاحيتها أو تم تجهيزها/إلغاؤها). "
                    "يرجى بدء تسجيل مريض جديد صراحةً أو تعديل البطاقة المعروضة."
                )
                return await ai_svc_check._persist_durable_turn(
                    conversation=locked_conv,
                    resolved_patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else None,
                    text_input=text_input,
                    outcome_type="answer",
                    message_text=msg_text,
                    tool_name="response",
                    params={},
                    tool_result=None,
                    risk_level="SAFE",
                    safe_error="stale_action_draft",
                    suggestions=None,
                    validated_client_refs=validated_client_refs,
                    request_id=str(uuid.uuid4()),
                    client_request_id=raw_client_request_id,
                    run_client_req_id=run_client_req_id,
                    req_fingerprint=req_fingerprint,
                    operation="conversation_send",
                    has_patient_scope=bool(locked_conv.kind == "patient" and locked_conv.patient_id is not None),
                    dispatched=False,
                    provider_excluded=True,
                    extra_safe_data={
                        "action_state": "stale_draft",
                        "saved": False,
                        "approved": False,
                        "original_tool": "create_patient",
                    },
                )

            active_collecting_draft = eligible_collecting[0]
            try:
                existing_params = read_assistant_draft_parameters(active_collecting_draft)
            except (EncryptionError, DecryptionError) as exc:
                raise HTTPException(
                    status_code=503, detail="Action draft parameters cannot be decrypted."
                ) from exc

            needs_age = draft_needs_age_or_dob(existing_params)
            allow_bare_dob = needs_age
            allow_bare_age = needs_age
            if not should_attempt_registration_followup(
                detector,
                text_input,
                allow_bare_dob=allow_bare_dob,
                allow_bare_age=allow_bare_age,
            ):
                return None

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        await ai_svc._ensure_tenant_and_plan()

        quota_err = await ai_svc._check_commercial_access()
        if quota_err is not None:
            raise HTTPException(
                status_code=403,
                detail=quota_err.message or "الخدمة غير متاحة وفق الباقة الحالية.",
            )

        if scribe_mode:
            # Scribe mode blocks business write operations locally at 0 provider dispatch
            msg_text = (
                "📝 **وضع التوثيق (مسودة غير محفوظة):**\n"
                "⚠️ لا يمكن تسجيل مريض جديد أثناء تفعيل وضع التوثيق السريري. "
                "لتنفيذ الإجراء، اخرج من وضع التوثيق أولاً."
            )
            return await ai_svc._persist_durable_turn(
                conversation=locked_conv,
                resolved_patient_id=locked_conv.patient_id if locked_conv.kind == "patient" else None,
                text_input=text_input,
                outcome_type="answer",
                message_text=msg_text,
                tool_name="response",
                params={},
                tool_result=None,
                risk_level="SAFE",
                safe_error=None,
                suggestions=None,
                validated_client_refs=validated_client_refs,
                request_id=str(uuid.uuid4()),
                client_request_id=raw_client_request_id,
                run_client_req_id=run_client_req_id,
                req_fingerprint=req_fingerprint,
                operation="conversation_send",
                has_patient_scope=bool(locked_conv.kind == "patient" and locked_conv.patient_id is not None),
                dispatched=False,
                provider_excluded=True,
                extra_safe_data={
                    "action": "draft_created",
                    "status": "unsaved_draft",
                    "saved": False,
                    "approved": False,
                    "scribe_blocked": True,
                    "original_tool": "create_patient",
                },
            )

        intake = detector.extract_registration_fields(
            text_input,
            base_data=existing_params if active_collecting_draft is not None else None,
            allow_bare_dob=allow_bare_dob,
            allow_bare_age=allow_bare_age,
        )
        extracted_data = intake["extracted_data"]
        intake_warnings = list(intake["warnings"] or [])

        draft_params: Dict[str, Any] = {}
        for k, v in extracted_data.items():
            if v is not None and v != "":
                draft_params[k] = v

        from backend.services.assistant_actions_service import (
            validate_action_target_and_authority,
        )

        # Validate RBAC, commercial capability, rollout, conversation scope, and candidate duplicates
        validated_preview = await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.effective_tenant_id,
            conv=locked_conv,
            tool_name="create_patient",
            params=draft_params,
            patient_id=None,
            care_session_id=None,
            require_complete=False,
        )

        all_warnings: List[str] = []
        for w in intake_warnings + list(validated_preview.warnings):
            if w not in all_warnings:
                all_warnings.append(w)

        msg_text = build_patient_registration_turn_message(
            params=validated_preview.params,
            missing_fields=validated_preview.missing_fields,
            warnings=all_warnings,
            duplicate_candidates=validated_preview.duplicate_candidates,
        )

        turn_result = await ai_svc._persist_durable_turn(
            conversation=locked_conv,
            resolved_patient_id=None,
            text_input=text_input,
            outcome_type="action_draft",
            message_text=msg_text,
            tool_name="response",
            params=validated_preview.params,
            tool_result=None,
            risk_level="CONFIRMATION_REQUIRED",
            safe_error=None,
            suggestions=None,
            validated_client_refs=validated_client_refs,
            request_id=str(uuid.uuid4()),
            client_request_id=raw_client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            operation="conversation_send",
            has_patient_scope=False,
            dispatched=False,
            provider_excluded=True,
            write_draft_spec={
                "tool_name": "create_patient",
                "params": validated_preview.params,
                "patient_id": None,
                "patient_name": validated_preview.params.get("patient_name"),
                "intake_warnings": intake_warnings,
                "supersede_draft_id": (
                    active_collecting_draft.id if active_collecting_draft is not None else None
                ),
                "expected_supersede_action_id": (
                    active_collecting_draft.action_id if active_collecting_draft is not None else None
                ),
                "expected_supersede_version": (
                    int(active_collecting_draft.version) if active_collecting_draft is not None else None
                ),
            },
            extra_safe_data={
                "_intent": (
                    "patient_registration_confirm"
                    if not validated_preview.missing_fields and not intake_warnings
                    else "patient_registration"
                ),
                "_collected": extracted_data,
            },
        )
        await ai_svc._log_safe_diagnostic(
            trace_id=trace_id or turn_result.request_id,
            intent="patient_registration",
            tool="create_patient",
            model_used=None,
            execution_time_ms=0,
            tokens_in=0,
            tokens_out=0,
            status="SUCCESS",
            error_type=None,
            policy_check=True,
            scribe_mode=False,
        )
        return turn_result

    async def _persist_compound_group_turn(
        self,
        *,
        conv: AssistantConversation,
        specs: List[Dict[str, Any]],
        text_input: str,
        validated_client_refs: Optional[List[Dict[str, Any]]],
        raw_client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        trace_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Persist already-authored ordered specs as independent, reviewable drafts."""
        root_patient_id = int(conv.patient_id) if conv.kind == "patient" and conv.patient_id else None

        message = (
            f"⚠️ تم إعداد خطة مركبة من {len(specs)} خطوات للمراجعة. "
            "كل خطوة تحتاج تأكيداً مستقلاً، ولا يتم تنفيذ أو دفع أي خطوة تلقائياً."
        )
        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        return await ai_svc._persist_durable_turn(
            conversation=conv,
            resolved_patient_id=root_patient_id,
            text_input=text_input,
            outcome_type="action_draft",
            message_text=message,
            tool_name="response",
            params={},
            tool_result=None,
            risk_level="CONFIRMATION_REQUIRED",
            safe_error=None,
            suggestions=None,
            validated_client_refs=validated_client_refs,
            request_id=str(uuid.uuid4()),
            client_request_id=raw_client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            operation="conversation_send",
            has_patient_scope=root_patient_id is not None,
            dispatched=False,
            write_draft_spec={"group_draft_specs": specs},
            provider_excluded=True,
        )

    async def _try_handle_local_authored_compound_turn(
        self,
        *,
        conv: AssistantConversation,
        text_input: str,
        validated_client_refs: Optional[List[Dict[str, Any]]],
        raw_client_request_id: Optional[str],
        run_client_req_id: str,
        req_fingerprint: str,
        scribe_mode: bool,
        trace_id: Optional[str] = None,
    ) -> Optional[AssistantTurnResult]:
        """Author a compound plan solely from the ordinary /send text, before any single-action handler.

        The optional untrusted ``compound_plan`` is deliberately ignored here. No client id,
        date, amount, name or action semantic is ever treated as authored fact.
        """
        if scribe_mode:
            # Business writes stay blocked in clinical scribe mode; let existing local handling win.
            return None

        triage = triage_authored_compound_turn(text_input, conv_kind=conv.kind)
        if triage["status"] == "not_compound":
            return None
        if triage["status"] == "ambiguous":
            raise HTTPException(
                status_code=422,
                detail=(
                    "تعذر تجهيز الخطة المركبة: الصياغة غامضة أو غير مؤكدة أو متعارضة. "
                    "يرجى إعادة صياغة كل إجراء بوضوح (تسجيل المريض، ثم الحجز، ثم الدفعة) "
                    "دون نفي أو شرط؛ لن يتم إنشاء أي قيد جزئي."
                ),
            )
        # A patient-bound conversation's authoritative patient is the conversation patient.
        # Registering a (possibly different) person inside it is a conflicting registration;
        # never create a second patient or rebind the conversation root.
        if conv.kind == "patient" and any(
            spec.get("tool_name") == "create_patient" for spec in triage["specs"]
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "لا يمكن تسجيل مريض آخر داخل محادثة مرتبطة بمريض؛ "
                    "استخدم المريض الحالي لهذه المحادثة."
                ),
            )

        return await self._persist_compound_group_turn(
            conv=conv,
            specs=list(triage["specs"]),
            text_input=text_input,
            validated_client_refs=validated_client_refs,
            raw_client_request_id=raw_client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            trace_id=trace_id,
        )

    async def send_conversation_message(
        self,
        conversation_id: str,
        payload: ConversationSendRequest,
        *,
        trace_id: Optional[str] = None,
    ) -> AssistantTurnResult:
        """Execute a complete owner-scoped conversation turn using server history and T016-T019."""
        require_assistant_cipher()
        conv, bound_patient = await self._load_active_conversation(
            conversation_id,
            for_update=False,
            require_patient_visibility=True,
        )

        # Validate closed source_refs on input BEFORE any reservation or dispatch
        canonical_client_refs = await _validate_and_canonicalize_source_refs(
            self.db,
            current_user=self.user,
            tenant_id=self.effective_tenant_id,
            source_refs=payload.source_refs,
        )

        try:
            AIValidationLayer.validate_request(payload.text)
        except AIValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.message) from exc

        run_client_req_id = normalize_run_client_request_id(
            payload.client_request_id, operation="conversation_send"
        )
        # The optional client ``compound_plan`` proposal is ignored (it never authors a draft)
        # and is likewise excluded from retry/idempotency accounting. The public field is kept
        # only for backward compatibility and stays completely inert.
        req_fingerprint = compute_turn_fingerprint(
            tenant_id=self.effective_tenant_id,
            user_id=self.user_id,
            conversation_id=conv.id,
            operation="conversation_send",
            text_value=payload.text,
            scribe_mode=payload.scribe_mode,
            source_refs=canonical_client_refs,
        )

        # Check durable idempotency BEFORE reserving quota or dispatching
        if payload.client_request_id:
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.effective_tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if existing_run is not None:
                refs = (
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else {}
                )
                stored_fp = refs.get("request_fingerprint")
                stored_op = refs.get("operation")
                if (
                    existing_run.conversation_id != conv.id
                    or (stored_op is not None and stored_op != "conversation_send")
                    or (stored_fp is not None and stored_fp != req_fingerprint)
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for client_request_id.",
                    )
                emergency_block = await evaluate_assistant_emergency_block(
                    self.db, self.effective_tenant_id
                )
                if emergency_block:
                    raise_assistant_rollout_http_error(*emergency_block)
                return await self._reconstruct_turn_from_run(
                    existing_run,
                    conv=conv,
                    raw_client_request_id=payload.client_request_id,
                )

        surface_block = await evaluate_assistant_surface_access(
            self.db,
            tenant_id=self.effective_tenant_id,
            require_durable_rollout=True,
            check_emergency=True,
        )
        if surface_block:
            raise_assistant_rollout_http_error(*surface_block)

        # T029: author a bounded compound plan from the ordinary text BEFORE any standalone
        # registration/booking handler can consume the whole turn. Client proposal values are
        # never used as authored facts here.
        local_compound_turn = await self._try_handle_local_authored_compound_turn(
            conv=conv,
            text_input=payload.text,
            validated_client_refs=canonical_client_refs,
            raw_client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            scribe_mode=payload.scribe_mode,
            trace_id=trace_id,
        )
        if local_compound_turn is not None:
            return local_compound_turn

        # The optional client ``compound_plan`` proposal is intentionally NOT a write path.
        # Only the locally authored, text-derived branch above may create grouped drafts; a
        # client proposal with unrelated text must never materialise draft rows.

        # Zero-provider / zero-quota local handling for textual confirm/cancel on active drafts
        local_draft_turn = await self._try_handle_local_draft_confirm_or_cancel(
            conv=conv,
            text_input=payload.text,
            validated_client_refs=canonical_client_refs,
            raw_client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            trace_id=trace_id,
        )
        if local_draft_turn is not None:
            return local_draft_turn

        # Zero-provider / zero-quota local handling for patient registration intake & follow-up
        local_reg_turn = await self._try_handle_local_patient_registration_intake(
            conv=conv,
            text_input=payload.text,
            validated_client_refs=canonical_client_refs,
            raw_client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            scribe_mode=payload.scribe_mode,
            trace_id=trace_id,
        )
        if local_reg_turn is not None:
            return local_reg_turn

        # Load server-stored encrypted history (never client history)
        server_history = await self._load_server_history(conv.id)

        from backend.services.ai_service import AIService

        ai_svc = AIService(self.db, self.user, system_bind=self.system_bind)
        return await ai_svc._execute_wired_turn(
            text_input=payload.text,
            conversation=conv,
            bound_patient=bound_patient,
            server_history=server_history,
            validated_client_refs=canonical_client_refs,
            client_request_id=payload.client_request_id,
            run_client_req_id=run_client_req_id,
            req_fingerprint=req_fingerprint,
            operation="conversation_send",
            scribe_mode=payload.scribe_mode,
            trace_id=trace_id,
        )


def turn_result_to_ai_query_response(
    turn: AssistantTurnResult, *, latency: float = 0.0
) -> AIQueryResponse:
    """Adapt an AssistantTurnResult into the legacy AIQueryResponse envelope."""
    data: Dict[str, Any] = dict(turn.data or {})
    data["request_id"] = turn.request_id
    data["request_status"] = turn.request_status
    data["outcome_type"] = turn.outcome_type
    data["replayed"] = turn.replayed
    if turn.conversation_id:
        data["conversation_id"] = turn.conversation_id
    if turn.user_message_id:
        data["user_message_id"] = turn.user_message_id
    if turn.assistant_message_id:
        data["assistant_message_id"] = turn.assistant_message_id
    if turn.clarification:
        data["clarification_needed"] = bool(turn.clarification.get("needed", True))
        if "candidates" in turn.clarification:
            data["candidates"] = turn.clarification["candidates"]
    if turn.action_drafts:
        first_draft = turn.action_drafts[0]
        data["required_confirmation"] = first_draft.state in {"collecting", "ready"}
        data["pending_tool"] = first_draft.tool_name
        data["draft_id"] = first_draft.draft_id
        data["action_id"] = first_draft.action_id
        data["draft_version"] = first_draft.version
        data["draft_state"] = first_draft.state
        data["policy_version"] = first_draft.policy_version
        data["patient_id"] = first_draft.patient_id
        data["patient_name"] = first_draft.patient_name
        data["care_session_id"] = first_draft.care_session_id
        data["expires_at"] = first_draft.expires_at.isoformat()
        data["confirmation_eligible"] = first_draft.confirmation_eligible
        data["missing_fields"] = list(first_draft.missing_fields or [])
        data["warnings"] = list(first_draft.warnings or [])
        data["duplicate_candidates"] = list(first_draft.duplicate_candidates or [])
        if first_draft.confirmation_challenge:
            data["confirmation_challenge"] = first_draft.confirmation_challenge
        else:
            data.pop("confirmation_challenge", None)
        data["saved"] = bool(first_draft.saved)
        data["approved"] = bool(first_draft.approved)
        if first_draft.clinic_timezone is not None:
            data["clinic_timezone"] = first_draft.clinic_timezone
        if first_draft.scheduled_at_local is not None:
            data["scheduled_at_local"] = first_draft.scheduled_at_local
        if first_draft.duration_minutes is not None:
            data["duration_minutes"] = first_draft.duration_minutes
        if first_draft.doctor_id is not None:
            data["doctor_id"] = first_draft.doctor_id
        if first_draft.doctor_name is not None:
            data["doctor_name"] = first_draft.doctor_name
        if first_draft.storage_location is not None:
            data["storage_location"] = first_draft.storage_location
        if first_draft.storage_location_label is not None:
            data["storage_location_label"] = first_draft.storage_location_label
        if first_draft.work_item_id is not None:
            data["work_item_id"] = first_draft.work_item_id
        if first_draft.procedure_code is not None:
            data["procedure_code"] = first_draft.procedure_code
        if first_draft.tooth_key is not None:
            data["tooth_key"] = first_draft.tooth_key
        if first_draft.reviewed_note_content is not None:
            data["reviewed_note_content"] = first_draft.reviewed_note_content
        if first_draft.addendum_reason is not None:
            data["addendum_reason"] = first_draft.addendum_reason
        if first_draft.amount is not None:
            data["amount"] = first_draft.amount
        if first_draft.currency is not None:
            data["currency"] = first_draft.currency
        if first_draft.payment_notes is not None:
            data["payment_notes"] = first_draft.payment_notes
        if first_draft.current_patient_due is not None:
            data["current_patient_due"] = first_draft.current_patient_due
        if first_draft.knowledge_text is not None:
            data["knowledge_text"] = first_draft.knowledge_text
        if first_draft.knowledge_category is not None:
            data["knowledge_category"] = first_draft.knowledge_category
        if first_draft.knowledge_item_id is not None:
            data["knowledge_item_id"] = first_draft.knowledge_item_id
        if first_draft.knowledge_source is not None:
            data["knowledge_source"] = first_draft.knowledge_source
        if first_draft.knowledge_created_at is not None:
            data["knowledge_created_at"] = first_draft.knowledge_created_at
        if first_draft.knowledge_actor_name is not None:
            data["knowledge_actor_name"] = first_draft.knowledge_actor_name
        if first_draft.knowledge_actor_id is not None:
            data["knowledge_actor_id"] = first_draft.knowledge_actor_id
        data["action_drafts"] = [d.model_dump(mode="json") for d in turn.action_drafts]
    if turn.source_refs:
        data["source_refs"] = [{"kind": r.kind, "id": r.id} for r in turn.source_refs]
    if turn.freshness:
        data["freshness"] = turn.freshness
    if turn.missing_data:
        data["missing_data"] = turn.missing_data

    return AIQueryResponse(
        success=turn.success,
        message=turn.message,
        tool=turn.tool,
        data=data,
        latency=latency,
        error=turn.error,
        risk_level=turn.risk_level,
        suggestions=turn.suggestions,
    )
