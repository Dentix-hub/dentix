"""Server-bound AI assistant action draft preview, edit (PATCH), confirm, and cancel service (T021 / Slice A05).

Responsibilities:
- Issue and verify opaque server-minted confirmation challenges bound to exact tenant, owner,
  action_id, draft_id, version, payload_digest, tool_version, policy_version, patient_id,
  care_session_id, and fixed 10-minute expiry (`CONFIRMATION_TTL_MINUTES`).
- Enforce consistent lock ordering (`AssistantConversation FOR UPDATE` -> `AssistantActionDraft FOR UPDATE`)
  matching T015 deletion and T020 local cancellation.
- Revalidate ToolCatalog, RBAC, commercial capabilities, rollout flags, patient visibility,
  and clinical save location (`CareSession`) on every read/edit/confirm transition.
- Provide controlled local confirmation outcomes with zero domain writes, zero inference,
  zero quota consumption, and composable validation for T022 `ActionExecutor`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models
from backend.ai.clinical_note_semantics import normalize_fdi_tooth_key
from backend.ai.clinical_treatment_semantics import (
    ALLOWED_TREATMENT_STATUSES,
    normalize_clinical_tooth_key,
    normalize_tooth_status_condition,
)
from backend.ai.executor import CLINICAL_NATIVE_WRITE_TOOLS, ToolExecutor
from backend.ai.knowledge_semantics import (
    FORGET_KNOWLEDGE_TOOL,
    KNOWLEDGE_PROVENANCE_PARAM_KEYS,
    KNOWLEDGE_TOOLS,
    LEARN_KNOWLEDGE_TOOL,
    detect_untrusted_or_pii_knowledge_content,
    normalize_knowledge_category,
    validate_knowledge_item_ownership,
)
from backend.ai.policy.execution_policy import policy_engine
from backend.ai.privacy.scrubber import normalize_digits
from backend.ai.tools.definitions import APPROVED_CATALOG_TOOL_NAMES
from backend.ai.tools.registry import tool_registry
from backend.auth import SECRET_KEY
from backend.core.client_contract import (
    MAX_IDEMPOTENCY_KEY_LEN,
    MIN_IDEMPOTENCY_KEY_LEN,
    REQUIRED_FINANCIAL_CONTRACT_VERSION,
    is_v2_financial_contract_enforced,
)
from backend.core.money import (
    format_canonical_money,
    format_canonical_nonnegative_money,
    parse_exact_egp_money,
    parse_nonnegative_egp_money,
    quantize_money,
)
from backend.core.permissions import Permission, has_permission
from backend.core.security import (
    AssistantContentEncryption,
    DecryptionError,
    EncryptionError,
    get_assistant_content_encryption,
)
from backend.models.assistant import (
    CONFIRMATION_TTL_MINUTES,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantRequestRun,
    default_conversation_expires_at,
    default_diagnostic_expires_at,
)
from backend.schemas.assistant_actions import (
    ActionCancelResult,
    ActionConfirmResult,
    ActionDraftCancelRequest,
    ActionDraftConfirmRequest,
    ActionDraftPatchRequest,
)
from backend.schemas.assistant_conversations import AssistantActionDraftPreview
from backend.services.ai_quota_service import AIQuotaService
from backend.services.finance_summary_service import FINANCE_CURRENCY, FinanceSummaryService
from backend.services.knowledge_service import (
    KnowledgePersistenceUnavailableError,
    KnowledgeService,
)
from backend.services.assistant_conversations_service import (
    _bind_postgres_rls_context,
    _require_tenant_and_user,
)
from backend.services.assistant_storage import (
    compute_payload_digest,
    read_assistant_draft_parameters,
    store_assistant_action_draft,
)
from backend.services.patient_service import DOCTOR_ELIGIBLE_ROLES, _calculate_age
from backend.services.visibility_service import get_visibility_service
from backend.utils.patient_search_normalization import (
    normalize_patient_name_for_search,
    patient_phone_search_hash,
)
from backend.crud.appointment import NON_CONFLICTING_STATUSES
from backend.utils.tenant_time import (
    appointments_overlap,
    parse_clinic_appointment_datetime,
    resolve_canonical_timezone_name,
)

logger = logging.getLogger(__name__)

ACTION_POLICY_VERSION = "a05-t021-v1"
_CHALLENGE_DOMAIN = b"dentix:ai_action_challenge:v1:"
_MUTABLE_DRAFT_STATES = frozenset({"collecting", "ready"})
_ACTIVE_CARE_SESSION_STATUSES = frozenset({"in_progress", "active", "paused"})
_FINISHED_DRAFT_STATES = frozenset({"succeeded", "failed", "uncertain"})
_FORBIDDEN_PARAM_KEYS = frozenset(
    {"confirmed", "approved", "saved", "tenant_id", "user_id", "role", "roles", "source_refs"}
)
APPOINTMENT_BOOKING_TOOLS: tuple[str, ...] = ("create_appointment", "smart_book_appointment")
BLOCKING_TIME_WARNING_CODES: frozenset[str] = frozenset(
    {
        "invalid_date",
        "invalid_time",
        "ambiguous_time",
        "ambiguous_dst_time",
        "nonexistent_local_time",
        "conflicting_date_and_time",
        "invalid_duration",
    }
)
BLOCKING_APPOINTMENT_WARNINGS: frozenset[str] = BLOCKING_TIME_WARNING_CODES | frozenset(
    {"slot_conflict", "obsolete_clinic_timezone"}
)
MEDICAL_NOTE_TOOL_NAME = "record_medical_note"
NOTE_STORAGE_LOCATIONS: frozenset[str] = frozenset(
    {"care_session", "session_procedure", "session_addendum", "patient_file"}
)
NOTE_STORAGE_LABELS: Dict[str, str] = {
    "care_session": "ملاحظات جلسة العلاج",
    "session_procedure": "ملاحظة إجراء في الجلسة",
    "session_addendum": "ملحق توثيقي لجلسة مكتملة",
    "patient_file": "ملف المريض العام",
}
BLOCKING_NOTE_WARNINGS: frozenset[str] = frozenset(
    {
        "storage_location_required",
        "care_session_required",
        "work_item_required",
        "addendum_reason_required",
        "invalid_tooth_number",
    }
)
PAYMENT_TOOL_NAME = "create_payment"


def _raise_ai_v2_426(reason: str) -> None:
    raise HTTPException(
        status_code=426,
        detail={
            "code": "client_upgrade_required",
            "message": (
                "Client must upgrade to financial write contract v2 with verified "
                "idempotency key and authoritative restore epoch."
            ),
            "reason": reason,
            "required_contract_version": REQUIRED_FINANCIAL_CONTRACT_VERSION,
            "operation": "ai_action.create_payment",
        },
    )


def enforce_v2_ai_financial_confirm_contract(
    *,
    tool_name: str,
    client_contract_version: Optional[str],
    header_idempotency_key: Optional[str],
    body_idempotency_key: str,
    expected_restore_epoch: Optional[int],
    enforce_http_v2_contract: bool = False,
) -> None:
    """Enforce v2 contract + restore epoch on financial AI confirmations before replay/mutation."""
    if tool_name != PAYMENT_TOOL_NAME:
        return
    if not is_v2_financial_contract_enforced():
        return
    # Distinguish genuinely internal non-HTTP callers via explicit server context
    # (`enforce_http_v2_contract=False`), never by absence of client headers on HTTP.
    if not enforce_http_v2_contract and client_contract_version is None:
        return

    raw_version = str(client_contract_version or "").strip()
    if not raw_version:
        _raise_ai_v2_426("missing_client_contract_version")
    try:
        parsed_version = int(raw_version)
    except ValueError:
        _raise_ai_v2_426("invalid_client_contract_version")
        return
    if parsed_version < REQUIRED_FINANCIAL_CONTRACT_VERSION:
        _raise_ai_v2_426("obsolete_client_contract_version")

    clean_hdr = str(header_idempotency_key or "").strip()
    if (
        not clean_hdr
        or len(clean_hdr) < MIN_IDEMPOTENCY_KEY_LEN
        or len(clean_hdr) > MAX_IDEMPOTENCY_KEY_LEN
        or any(ch.isspace() for ch in clean_hdr)
    ):
        _raise_ai_v2_426("missing_or_invalid_idempotency_key")
    if clean_hdr != body_idempotency_key:
        raise HTTPException(
            status_code=409,
            detail="Conflicting idempotency key between header and body.",
        )

    if expected_restore_epoch is None:
        _raise_ai_v2_426("missing_restore_epoch")


def _validate_recorded_ai_payment_epoch(
    refs: Optional[Dict[str, Any]],
    *,
    current_epoch: int,
    require_recorded_epoch: bool = False,
) -> Optional[tuple[int, Dict[str, Any]]]:
    """Return ``(status_code, detail)`` if recorded financial receipt epoch is missing, invalid, or stale."""
    if not isinstance(refs, dict) or "restore_epoch" not in refs or refs.get("restore_epoch") is None:
        if require_recorded_epoch:
            return (
                503,
                {
                    "code": "restore_epoch_unknown",
                    "message": "Stored action confirmation has no verified restore epoch; reconcile before retrying.",
                },
            )
        return None
    recorded_epoch = refs.get("restore_epoch")
    if not (
        isinstance(recorded_epoch, int)
        and not isinstance(recorded_epoch, bool)
        and recorded_epoch >= 0
    ):
        return (
            503,
            {
                "code": "restore_epoch_unknown",
                "message": "Stored action confirmation has an unknown or invalid restore epoch; reconcile before retrying.",
            },
        )
    if int(recorded_epoch) != int(current_epoch):
        return (
            409,
            {
                "code": "restore_epoch_mismatch",
                "message": (
                    f"Action execution belongs to stale restore epoch {recorded_epoch} "
                    f"(current epoch {current_epoch}); reconcile before retrying."
                ),
            },
        )
    return None
BLOCKING_PAYMENT_WARNINGS: frozenset[str] = frozenset(
    {
        "patient_required",
        "amount_required",
    }
)
TREATMENT_TOOLS: tuple[str, ...] = ("add_treatment_voice", "add_treatment")
TOOTH_STATUS_TOOL_NAME = "update_tooth_status"
BLOCKING_CLINICAL_T027_WARNINGS: frozenset[str] = frozenset(
    {
        "patient_required",
        "procedure_required",
        "tooth_number_required",
        "condition_required",
        "treatment_status_required",
        "invalid_tooth_number",
        "invalid_tooth_condition",
        "invalid_treatment_status",
        "payment_must_be_separate",
    }
)
BLOCKING_KNOWLEDGE_WARNINGS: frozenset[str] = frozenset(
    {
        "knowledge_content_required",
        "knowledge_item_required",
        "knowledge_target_missing",
        "stale_knowledge_snapshot",
    }
)
ALL_BLOCKING_ACTION_WARNINGS: frozenset[str] = (
    BLOCKING_APPOINTMENT_WARNINGS
    | BLOCKING_NOTE_WARNINGS
    | BLOCKING_PAYMENT_WARNINGS
    | BLOCKING_CLINICAL_T027_WARNINGS
    | BLOCKING_KNOWLEDGE_WARNINGS
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _require_cipher() -> AssistantContentEncryption:
    try:
        return get_assistant_content_encryption()
    except EncryptionError as exc:
        raise HTTPException(
            status_code=503,
            detail="Assistant content encryption is unavailable.",
        ) from exc


def compute_tool_policy_version(tool_name: str) -> str:
    """Compute a deterministic non-secret policy & tool contract version digest."""
    defn = tool_registry.get_definition(tool_name)
    if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES:
        return f"{ACTION_POLICY_VERSION}:unknown"
    schema_fields = sorted(defn.input_schema.model_fields.keys()) if defn.input_schema else []
    spec = {
        "policy_version": ACTION_POLICY_VERSION,
        "name": defn.name,
        "canonical_name": defn.canonical_name,
        "is_write": bool(defn.is_write),
        "requires_confirmation": bool(defn.requires_confirmation),
        "required_permission": defn.required_permission.value if defn.required_permission else None,
        "capability": defn.capability,
        "allowed_roles": sorted(str(r).lower() for r in (defn.allowed_roles or [])),
        "schema_fields": schema_fields,
    }
    raw = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"{ACTION_POLICY_VERSION}:{digest}"


def _challenge_mac(claims: Dict[str, Any]) -> str:
    canonical = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    key = SECRET_KEY.encode("utf-8") if isinstance(SECRET_KEY, str) else SECRET_KEY
    return hmac.new(key, _CHALLENGE_DOMAIN + canonical, hashlib.sha256).hexdigest()


def _expires_epoch_us(expires_at: datetime) -> int:
    utc_dt = _as_utc(expires_at)
    assert utc_dt is not None
    return int(utc_dt.timestamp() * 1_000_000)


def effective_confirmation_deadline(draft: AssistantActionDraft) -> Optional[datetime]:
    """Return effective confirmation deadline, capping ready/executed versions at created_at + 10m.

    Historic T020 ready drafts stored a 30-day content retention timestamp; confirmation
    validity must still terminate 10 minutes after that ready version was issued.
    """
    expires_utc = _as_utc(draft.expires_at)
    if draft.state not in ("ready", "executing", "succeeded", "failed", "uncertain"):
        return expires_utc
    created_utc = _as_utc(draft.created_at)
    if expires_utc is None or created_utc is None:
        return None
    ready_cap = created_utc + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
    return expires_utc if expires_utc <= ready_cap else ready_cap


def _is_tool_confirmable(tool_name: str) -> bool:
    defn = tool_registry.get_definition(tool_name)
    return (
        defn is not None
        and tool_name in APPROVED_CATALOG_TOOL_NAMES
        and bool(defn.is_write)
        and getattr(defn, "availability_status", "available")
        != "unavailable_external_integration"
    )


def mint_action_challenge(
    draft: AssistantActionDraft,
    *,
    now: Optional[datetime] = None,
    cipher: Optional[AssistantContentEncryption] = None,
) -> str:
    """Mint an opaque server-authenticated challenge bound to the exact reviewed draft version."""
    check_now = _as_utc(now) or _utcnow()
    expires_utc = effective_confirmation_deadline(draft)
    if (
        draft.state != "ready"
        or draft.invalidated_at is not None
        or int(draft.missing_fields_count or 0) != 0
        or not _is_tool_confirmable(draft.tool_name)
        or expires_utc is None
        or expires_utc <= check_now
    ):
        raise ValueError("Confirmation challenge can only be minted for an active ready draft.")

    active_cipher = cipher or _require_cipher()
    claims: Dict[str, Any] = {
        "v": 1,
        "op": "action_confirm",
        "tid": int(draft.tenant_id),
        "uid": int(draft.owner_user_id),
        "did": str(draft.id),
        "aid": str(draft.action_id),
        "ver": int(draft.version),
        "dig": str(draft.payload_digest),
        "tool": str(draft.tool_name),
        "tver": str(draft.tool_version or "1"),
        "pver": compute_tool_policy_version(draft.tool_name),
        "pid": int(draft.patient_id) if draft.patient_id is not None else None,
        "csid": int(draft.care_session_id) if draft.care_session_id is not None else None,
        "exp": _expires_epoch_us(expires_utc),
    }
    envelope = dict(claims)
    envelope["mac"] = _challenge_mac(claims)
    serialized = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    token, _ = active_cipher.encrypt(serialized)
    return token


def verify_action_challenge(
    *,
    challenge: str,
    draft: AssistantActionDraft,
    tenant_id: int,
    owner_user_id: int,
    expected_version: int,
    now: Optional[datetime] = None,
    cipher: Optional[AssistantContentEncryption] = None,
    check_expiry: bool = True,
) -> Dict[str, Any]:
    """Verify an opaque confirmation challenge against server secrets and the locked draft row."""
    if not isinstance(challenge, str) or not challenge.strip():
        raise HTTPException(status_code=403, detail="Confirmation challenge is required.")

    active_cipher = cipher or _require_cipher()
    try:
        plaintext = active_cipher.decrypt(challenge.strip())
    except DecryptionError as exc:
        raise HTTPException(
            status_code=403, detail="Invalid or tampered confirmation challenge."
        ) from exc
    except EncryptionError as exc:
        raise HTTPException(
            status_code=503, detail="Assistant content encryption is unavailable."
        ) from exc

    try:
        envelope = json.loads(plaintext)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=403, detail="Invalid or tampered confirmation challenge."
        ) from exc

    if not isinstance(envelope, dict):
        raise HTTPException(status_code=403, detail="Invalid or tampered confirmation challenge.")

    provided_mac = envelope.get("mac")
    if not isinstance(provided_mac, str) or not provided_mac:
        raise HTTPException(status_code=403, detail="Invalid or tampered confirmation challenge.")

    claims = {k: v for k, v in envelope.items() if k != "mac"}
    expected_mac = _challenge_mac(claims)
    if not hmac.compare_digest(provided_mac, expected_mac):
        raise HTTPException(status_code=403, detail="Invalid or tampered confirmation challenge.")

    expires_utc = effective_confirmation_deadline(draft)
    expected_exp_us = _expires_epoch_us(expires_utc) if expires_utc is not None else None
    expected_pver = compute_tool_policy_version(draft.tool_name)

    if (
        claims.get("v") != 1
        or claims.get("op") != "action_confirm"
        or claims.get("tid") != int(tenant_id)
        or claims.get("tid") != int(draft.tenant_id)
        or claims.get("uid") != int(owner_user_id)
        or claims.get("uid") != int(draft.owner_user_id)
        or claims.get("did") != str(draft.id)
        or claims.get("aid") != str(draft.action_id)
        or claims.get("ver") != int(expected_version)
        or claims.get("ver") != int(draft.version)
        or claims.get("dig") != str(draft.payload_digest)
        or claims.get("tool") != str(draft.tool_name)
        or claims.get("tver") != str(draft.tool_version or "1")
        or claims.get("pver") != expected_pver
        or claims.get("pid") != (int(draft.patient_id) if draft.patient_id is not None else None)
        or claims.get("csid")
        != (int(draft.care_session_id) if draft.care_session_id is not None else None)
        or expected_exp_us is None
        or claims.get("exp") != expected_exp_us
    ):
        raise HTTPException(
            status_code=403,
            detail="Confirmation challenge does not match the current draft version or actor.",
        )

    if check_expiry:
        check_now = _as_utc(now) or _utcnow()
        if check_now >= expires_utc or int(check_now.timestamp() * 1_000_000) >= int(claims["exp"]):
            raise HTTPException(
                status_code=409,
                detail="Action draft confirmation challenge has expired.",
            )

    return claims


def _compute_missing_fields_for_tool(tool_name: str, params: Dict[str, Any]) -> List[str]:
    defn = tool_registry.get_definition(tool_name)
    if defn is None or defn.input_schema is None:
        return []
    missing: List[str] = []
    for fname, finfo in defn.input_schema.model_fields.items():
        if finfo.is_required() and (fname not in params or params[fname] in (None, "")):
            missing.append(fname)
    if (
        tool_name == TOOTH_STATUS_TOOL_NAME
        and "condition" not in missing
        and params.get("condition") in (None, "")
    ):
        missing.append("condition")
    if (
        tool_name in TREATMENT_TOOLS
        and "status" not in missing
        and params.get("status") in (None, "")
    ):
        missing.append("status")
    return missing


async def find_authorized_patient_duplicate_candidates(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    patient_name: Optional[str],
    phone: Optional[str],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Return authorization-filtered duplicate/candidate patient hints within the caller's tenant."""
    raw_name = str(patient_name or "").strip()
    raw_phone = str(phone or "").strip()
    norm_name = normalize_patient_name_for_search(raw_name) if raw_name else ""
    phone_hash = patient_phone_search_hash(raw_phone) if raw_phone else None

    if not norm_name and not phone_hash:
        return [], []

    clauses = []
    if norm_name:
        clauses.append(models.Patient.name_search_normalized == norm_name)
        clauses.append(models.Patient.name_search_normalized.is_(None))
    if phone_hash:
        clauses.append(models.Patient.phone_search_hash == phone_hash)
        clauses.append(models.Patient.phone_search_hash.is_(None))

    stmt = (
        select(models.Patient)
        .where(
            models.Patient.tenant_id == int(tenant_id),
            models.Patient.is_deleted.is_(False),
            or_(*clauses),
        )
        .order_by(models.Patient.id.asc())
        .limit(25)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    if not rows:
        return [], []

    vis = get_visibility_service(db, current_user, int(tenant_id))
    candidates: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for row in rows:
        row_norm = row.name_search_normalized or normalize_patient_name_for_search(row.name or "")
        row_ph = row.phone_search_hash or patient_phone_search_hash(row.phone or "")
        name_matches = bool(norm_name and row_norm == norm_name)
        phone_matches = bool(phone_hash and row_ph == phone_hash)
        if not name_matches and not phone_matches:
            continue

        if not await vis.can_view_patient(row.id):
            continue

        if name_matches and phone_matches:
            match_type = "exact_name_and_phone"
            if "duplicate_patient_exists" not in warnings:
                warnings.append("duplicate_patient_exists")
        elif name_matches:
            match_type = "similar_name"
            if "duplicate_candidate_review" not in warnings:
                warnings.append("duplicate_candidate_review")
        else:
            match_type = "shared_phone"
            if "duplicate_candidate_review" not in warnings:
                warnings.append("duplicate_candidate_review")

        clinic_file_num = (
            int(row.clinic_file_number) if row.clinic_file_number is not None else None
        )
        candidates.append(
            {
                "id": int(row.id),
                "clinic_file_number": clinic_file_num,
                "file_number": clinic_file_num,
                "name": str(row.name or ""),
                "match_type": match_type,
            }
        )

    return candidates, warnings


def _resolve_doctor_display_name(doctor_row: Optional[models.User]) -> Optional[str]:
    if doctor_row is None:
        return None
    for attr in ("full_name", "username", "email"):
        val = getattr(doctor_row, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def build_action_draft_preview(
    draft: AssistantActionDraft,
    *,
    now: Optional[datetime] = None,
    patient_name: Optional[str] = None,
    cipher: Optional[AssistantContentEncryption] = None,
    execution: Optional[AssistantExecution] = None,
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
    """Decrypt a persisted draft and project a truthful preview without sliding expiry."""
    active_cipher = cipher or _require_cipher()
    try:
        params = read_assistant_draft_parameters(draft, cipher=active_cipher)
    except (EncryptionError, DecryptionError) as exc:
        logger.error(
            "Failed to decrypt action draft id=%s: %s",
            draft.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Action draft parameters cannot be decrypted.",
        ) from exc

    check_now = _as_utc(now) or _utcnow()
    deadline_utc = effective_confirmation_deadline(draft)
    expires_utc = deadline_utc if draft.state == "ready" else _as_utc(draft.expires_at)
    effective_state = execution.state if execution is not None else draft.state
    if effective_state == "ready" and (deadline_utc is None or deadline_utc <= check_now):
        effective_state = "expired"

    has_blocking_warning = any(
        w in ALL_BLOCKING_ACTION_WARNINGS for w in (warnings or [])
    )
    dependency_blocked = dependency_status not in ("not_applicable", "satisfied")
    confirmation_eligible = (
        effective_state == "ready"
        and _is_tool_confirmable(draft.tool_name)
        and draft.invalidated_at is None
        and int(draft.missing_fields_count or 0) == 0
        and deadline_utc is not None
        and deadline_utc > check_now
        and not has_blocking_warning
        and not dependency_blocked
    )
    challenge: Optional[str] = None
    if confirmation_eligible:
        challenge = mint_action_challenge(draft, now=check_now, cipher=active_cipher)

    display_patient_name = patient_name
    if not display_patient_name and isinstance(params.get("patient_name"), str):
        raw_pn = params["patient_name"].strip()
        if raw_pn:
            display_patient_name = raw_pn

    is_succeeded = effective_state == "succeeded"
    is_approved = is_succeeded or (
        draft.confirmed_at is not None and effective_state in ("executing", "failed")
    )
    exec_status = (
        effective_state
        if effective_state in ("succeeded", "executing", "failed", "uncertain")
        else "not_executed"
    )
    resolved_missing = (
        list(missing_fields)
        if missing_fields is not None
        else _compute_missing_fields_for_tool(draft.tool_name, params)
    )

    resolved_duration = duration_minutes
    if (
        resolved_duration is None
        and draft.tool_name in APPOINTMENT_BOOKING_TOOLS
        and isinstance(params.get("duration"), int)
        and not isinstance(params.get("duration"), bool)
    ):
        resolved_duration = int(params["duration"])

    resolved_storage_location = storage_location
    resolved_storage_label = storage_location_label
    resolved_work_item_id = work_item_id
    resolved_tooth_key = tooth_key
    resolved_note_content = reviewed_note_content
    resolved_addendum_reason = addendum_reason
    if draft.tool_name == MEDICAL_NOTE_TOOL_NAME:
        if resolved_storage_location is None and isinstance(params.get("storage_location"), str):
            raw_loc = params["storage_location"].strip()
            if raw_loc:
                resolved_storage_location = raw_loc
        if resolved_storage_label is None and resolved_storage_location:
            resolved_storage_label = NOTE_STORAGE_LABELS.get(resolved_storage_location)
        if resolved_work_item_id is None and isinstance(params.get("work_item_id"), int) and not isinstance(params.get("work_item_id"), bool):
            resolved_work_item_id = int(params["work_item_id"])
        if resolved_tooth_key is None and isinstance(params.get("tooth_number"), str):
            resolved_tooth_key = normalize_fdi_tooth_key(params["tooth_number"])
        if resolved_note_content is None and isinstance(params.get("content"), str):
            resolved_note_content = params["content"]
        if resolved_addendum_reason is None and isinstance(params.get("reason"), str):
            raw_r = params["reason"].strip()
            if raw_r:
                resolved_addendum_reason = raw_r

    resolved_amount = amount
    resolved_currency = currency
    resolved_payment_notes = payment_notes
    resolved_current_due = (
        None
        if effective_state in ("executing", "failed", "uncertain")
        else current_patient_due
    )
    if draft.tool_name == PAYMENT_TOOL_NAME:
        if resolved_amount is None and params.get("amount") not in (None, ""):
            try:
                resolved_amount = format_canonical_money(params["amount"])
            except ValueError:
                resolved_amount = None
        if resolved_currency is None:
            resolved_currency = FINANCE_CURRENCY
        if resolved_payment_notes is None and isinstance(params.get("notes"), str):
            raw_pn = params["notes"].strip()
            if raw_pn:
                resolved_payment_notes = raw_pn

    resolved_treatment_procedure = treatment_procedure
    resolved_treatment_status = treatment_status
    resolved_treatment_cost = treatment_cost
    resolved_treatment_diagnosis = treatment_diagnosis
    resolved_tooth_condition = tooth_condition
    resolved_clinical_notes = clinical_notes
    resolved_deferred_payment_amount = deferred_payment_amount
    if draft.tool_name in TREATMENT_TOOLS:
        if resolved_treatment_procedure is None and isinstance(params.get("procedure"), str):
            raw_proc = params["procedure"].strip()
            if raw_proc:
                resolved_treatment_procedure = raw_proc
        if resolved_treatment_status is None:
            raw_st = params.get("status")
            resolved_treatment_status = (
                raw_st.strip()
                if isinstance(raw_st, str) and raw_st.strip() in ALLOWED_TREATMENT_STATUSES
                else None
            )
        if resolved_treatment_cost is None and params.get("cost") not in (None, ""):
            try:
                resolved_treatment_cost = format_canonical_nonnegative_money(params["cost"])
            except ValueError:
                resolved_treatment_cost = None
        if resolved_currency is None and resolved_treatment_cost is not None:
            resolved_currency = FINANCE_CURRENCY
        if resolved_treatment_diagnosis is None and isinstance(params.get("diagnosis"), str):
            raw_diag = params["diagnosis"].strip()
            if raw_diag:
                resolved_treatment_diagnosis = raw_diag
        if resolved_clinical_notes is None and isinstance(params.get("notes"), str):
            raw_tn = params["notes"].strip()
            if raw_tn:
                resolved_clinical_notes = raw_tn
        if resolved_tooth_key is None and params.get("tooth_number") not in (None, ""):
            resolved_tooth_key = normalize_clinical_tooth_key(params.get("tooth_number"))
    elif draft.tool_name == TOOTH_STATUS_TOOL_NAME:
        if resolved_tooth_condition is None and params.get("condition") not in (None, ""):
            resolved_tooth_condition = normalize_tooth_status_condition(params.get("condition"))
        if resolved_clinical_notes is None and isinstance(params.get("notes"), str):
            raw_sn = params["notes"].strip()
            if raw_sn:
                resolved_clinical_notes = raw_sn
        if resolved_tooth_key is None and params.get("tooth_number") not in (None, ""):
            resolved_tooth_key = normalize_clinical_tooth_key(params.get("tooth_number"))

    resolved_knowledge_text = knowledge_text
    resolved_knowledge_category = knowledge_category
    resolved_knowledge_item_id = knowledge_item_id
    resolved_knowledge_source = knowledge_source
    resolved_knowledge_created_at = knowledge_created_at
    resolved_knowledge_actor_name = knowledge_actor_name
    resolved_knowledge_actor_id = knowledge_actor_id
    if draft.tool_name == LEARN_KNOWLEDGE_TOOL:
        if resolved_knowledge_text is None and isinstance(params.get("info_text"), str):
            raw_kt = params["info_text"].strip()
            if raw_kt:
                resolved_knowledge_text = raw_kt
        if resolved_knowledge_category is None:
            resolved_knowledge_category = (
                normalize_knowledge_category(params.get("category")) or "general"
            )
        if resolved_knowledge_source is None:
            resolved_knowledge_source = "confirmed_assistant"
        if resolved_knowledge_actor_id is None:
            resolved_knowledge_actor_id = int(draft.owner_user_id)
    elif draft.tool_name == FORGET_KNOWLEDGE_TOOL:
        if resolved_knowledge_item_id is None and isinstance(params.get("item_id"), str):
            raw_kid = params["item_id"].strip()
            if raw_kid:
                resolved_knowledge_item_id = raw_kid
        if resolved_knowledge_text is None and isinstance(params.get("snapshot_text"), str):
            raw_st = params["snapshot_text"].strip()
            if raw_st:
                resolved_knowledge_text = raw_st
        if resolved_knowledge_category is None and isinstance(params.get("snapshot_category"), str):
            raw_sc = params["snapshot_category"].strip()
            if raw_sc:
                resolved_knowledge_category = raw_sc
        if resolved_knowledge_source is None and isinstance(params.get("snapshot_source"), str):
            raw_ss = params["snapshot_source"].strip()
            if raw_ss:
                resolved_knowledge_source = raw_ss
        if resolved_knowledge_created_at is None and isinstance(params.get("snapshot_created_at"), str):
            raw_sct = params["snapshot_created_at"].strip()
            if raw_sct:
                resolved_knowledge_created_at = raw_sct
        if resolved_knowledge_actor_name is None and isinstance(params.get("snapshot_actor_name"), str):
            raw_san = params["snapshot_actor_name"].strip()
            if raw_san:
                resolved_knowledge_actor_name = raw_san
        if resolved_knowledge_actor_id is None and params.get("snapshot_actor_id") not in (None, ""):
            try:
                resolved_knowledge_actor_id = int(params["snapshot_actor_id"])
            except (TypeError, ValueError):
                pass

    return AssistantActionDraftPreview(
        draft_id=draft.id,
        action_id=draft.action_id,
        conversation_id=draft.conversation_id,
        group_id=draft.group_id,
        step_index=int(draft.step_index or 0),
        depends_on_draft_id=draft.depends_on_draft_id,
        depends_on_action_id=draft.depends_on_action_id,
        dependency_status=dependency_status,  # type: ignore[arg-type]
        dependency_message=dependency_message,
        resolved_patient_id=resolved_patient_id,
        tool_name=draft.tool_name,
        tool_version=draft.tool_version or "1",
        policy_version=compute_tool_policy_version(draft.tool_name),
        state=effective_state,
        version=draft.version,
        patient_id=draft.patient_id,
        patient_name=display_patient_name,
        care_session_id=draft.care_session_id,
        clinic_timezone=clinic_timezone,
        scheduled_at_local=scheduled_at_local,
        duration_minutes=resolved_duration,
        doctor_id=doctor_id,
        doctor_name=doctor_name,
        storage_location=resolved_storage_location,
        storage_location_label=resolved_storage_label,
        work_item_id=resolved_work_item_id,
        procedure_code=procedure_code,
        tooth_key=resolved_tooth_key,
        reviewed_note_content=resolved_note_content,
        addendum_reason=resolved_addendum_reason,
        amount=resolved_amount,
        currency=resolved_currency,
        payment_notes=resolved_payment_notes,
        current_patient_due=resolved_current_due,
        treatment_procedure=resolved_treatment_procedure,
        treatment_status=resolved_treatment_status,
        treatment_cost=resolved_treatment_cost,
        treatment_diagnosis=resolved_treatment_diagnosis,
        tooth_condition=resolved_tooth_condition,
        clinical_notes=resolved_clinical_notes,
        deferred_payment_amount=resolved_deferred_payment_amount,
        knowledge_text=resolved_knowledge_text,
        knowledge_category=resolved_knowledge_category,
        knowledge_item_id=resolved_knowledge_item_id,
        knowledge_source=resolved_knowledge_source,
        knowledge_created_at=resolved_knowledge_created_at,
        knowledge_actor_name=resolved_knowledge_actor_name,
        knowledge_actor_id=resolved_knowledge_actor_id,
        parameters=params,
        payload_digest=draft.payload_digest,
        missing_fields_count=int(draft.missing_fields_count or 0),
        missing_fields=resolved_missing,
        warnings=list(warnings or []),
        duplicate_candidates=list(duplicate_candidates or []),
        issued_at=_as_utc(draft.created_at),
        expires_at=expires_utc or draft.expires_at,
        invalidated_at=_as_utc(draft.invalidated_at),
        confirmed_at=_as_utc(draft.confirmed_at),
        confirmation_eligible=confirmation_eligible,
        confirmation_challenge=challenge,
        saved=is_succeeded,
        approved=is_approved,
        executed=is_succeeded,
        execution_status=exec_status,
    )


@dataclass(frozen=True)
class DependencyResolution:
    """Closed dependency verdict for one dependent draft edge (T029)."""

    status: str
    predecessor_action_id: Optional[str] = None
    predecessor_draft_id: Optional[str] = None
    predecessor_version: Optional[int] = None
    resolved_patient_id: Optional[int] = None
    message: Optional[str] = None


_DEPENDENCY_MESSAGES: Dict[str, str] = {
    "not_applicable": "",
    "waiting": "الخطوة السابقة لم تكتمل بعد؛ لا يمكن تأكيد الخطوة التابعة الآن.",
    "satisfied": "تم استيفاء الخطوة السابقة بنجاح.",
    "blocked_failed": "فشلت الخطوة السابقة؛ تبقى الخطوة التابعة موقوفة حتى تصحيحها.",
    "blocked_cancelled": "أُلغيت الخطوة السابقة؛ تبقى الخطوة التابعة موقوفة.",
    "blocked_expired": "انتهت صلاحية الخطوة السابقة؛ أعد إعدادها قبل تأكيد التابع.",
    "blocked_uncertain": "نتيجة الخطوة السابقة غير مؤكدة؛ لن يُعاد تنفيذها أو تشغيل التابع تلقائياً.",
    "blocked_unknown": "تعذر العثور على الخطوة السابقة المصرح بها؛ تبقى الخطوة التابعة موقوفة.",
    "blocked_missing_binding": "لم توفر الخطوة السابقة مرجع مريض موثوقاً لتأكيد الخطوة التابعة.",
    "blocked_invisible": "لم يعد المريض المرتبط بالخطوة السابقة متاحاً لك.",
    "blocked_conflict": "تعارضت بيانات الخطوة التابعة مع نتيجة الخطوة السابقة الموثوقة.",
}


def _dependency_message(status: str) -> str:
    return _DEPENDENCY_MESSAGES.get(status, _DEPENDENCY_MESSAGES["blocked_unknown"])


def _requires_authoritative_patient(tool_name: str) -> bool:
    defn = tool_registry.get_definition(tool_name)
    return (
        tool_name != "create_patient"
        and defn is not None
        and defn.input_schema is not None
        and "patient_name" in defn.input_schema.model_fields
        and defn.input_schema.model_fields["patient_name"].is_required()
    )


async def _latest_draft_for_action(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner_user_id: int,
    action_id: str,
    conversation_id: Optional[str] = None,
) -> Optional[AssistantActionDraft]:
    stmt = select(AssistantActionDraft).where(
        AssistantActionDraft.tenant_id == int(tenant_id),
        AssistantActionDraft.owner_user_id == int(owner_user_id),
        AssistantActionDraft.action_id == str(action_id),
    )
    if conversation_id is not None:
        stmt = stmt.where(AssistantActionDraft.conversation_id == conversation_id)
    stmt = stmt.order_by(AssistantActionDraft.version.desc()).limit(1)
    return (await db.execute(stmt)).scalars().first()


async def _latest_execution_for_action(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner_user_id: int,
    action_id: str,
    conversation_id: Optional[str] = None,
    group_id: Optional[str] = None,
    draft_version: Optional[int] = None,
    draft_id: Optional[str] = None,
) -> Optional[AssistantExecution]:
    """Return the newest receipt for an action, optionally scoped to one exact draft version.

    Every call that uses a receipt as *evidence* (dependency resolution, group previews and
    replay reconstruction) must pass the exact conversation/group/version/draft it is
    evaluating. Otherwise a terminal receipt belonging to an earlier failed version of the
    same action could be mistaken for evidence about the current version.
    """
    stmt = select(AssistantExecution).where(
        AssistantExecution.tenant_id == int(tenant_id),
        AssistantExecution.owner_user_id == int(owner_user_id),
        AssistantExecution.action_id == str(action_id),
    )
    if conversation_id is not None:
        stmt = stmt.where(AssistantExecution.conversation_id == str(conversation_id))
    if group_id is not None:
        stmt = stmt.where(AssistantExecution.group_id == str(group_id))
    if draft_version is not None:
        stmt = stmt.where(AssistantExecution.draft_version == int(draft_version))
    if draft_id is not None:
        stmt = stmt.where(AssistantExecution.draft_id == str(draft_id))
    stmt = stmt.order_by(
        AssistantExecution.draft_version.desc(), AssistantExecution.created_at.desc()
    ).limit(1)
    return (await db.execute(stmt)).scalars().first()


def _receipt_patient_id(execution: AssistantExecution) -> Optional[int]:
    """Resolve a patient binding only from a committed, bounded execution receipt."""
    if execution.patient_id is not None:
        try:
            return int(execution.patient_id)
        except (TypeError, ValueError):
            return None
    if execution.target_entity_type == "patient" and execution.target_entity_id:
        try:
            return int(execution.target_entity_id)
        except (TypeError, ValueError):
            return None
    return None


# Booking fields an author may explicitly change to repair an effect-free slot conflict.
# Indirect fields such as notes/reason never authorize a retry of a conflicting slot.
_REPAIRABLE_BOOKING_FIELDS: frozenset[str] = frozenset(
    {"date", "time", "duration", "doctor_id", "price_list_id"}
)


async def _find_effect_free_slot_conflict_receipt(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner_user_id: int,
    draft: AssistantActionDraft,
    conversation_id: Optional[str] = None,
) -> Optional[AssistantExecution]:
    """Return the exact-version, terminal, effect-free slot_conflict receipt of a dependent booking.

    This is the single, narrow gate for repairing a failed grouped appointment. It never
    infers repairability from another version, another group/conversation, an unknown outcome
    or a receipt that already committed a target entity. The failed draft/receipt is left
    immutable; a repaired version is always newly reviewed and confirmed on its own.
    """
    if draft.group_id is None or draft.depends_on_action_id is None:
        return None
    if draft.tool_name not in APPOINTMENT_BOOKING_TOOLS or draft.state != "failed":
        return None
    execution = await _latest_execution_for_action(
        db,
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        action_id=str(draft.action_id),
        conversation_id=conversation_id or draft.conversation_id,
        group_id=draft.group_id,
        draft_version=int(draft.version),
        draft_id=str(draft.id),
    )
    if execution is None or execution.state != "failed":
        return None
    if str(execution.outcome_code or "") != "slot_conflict":
        return None
    # A genuine slot conflict has no effect; never repair a receipt that committed a target.
    if execution.target_entity_type is not None or execution.target_entity_id is not None:
        return None
    return execution


async def resolve_draft_dependency(
    db: AsyncSession,
    *,
    draft: AssistantActionDraft,
    tenant_id: int,
    owner_user_id: int,
    current_user: Optional[models.User] = None,
    conversation_id: Optional[str] = None,
    visibility: Optional[Any] = None,
) -> DependencyResolution:
    """Resolve one dependency edge strictly from scoped predecessor rows and receipts."""
    predecessor_action_id = draft.depends_on_action_id
    if not predecessor_action_id:
        if draft.depends_on_draft_id:
            # A one-sided link (draft id without an action id) is a corrupt edge, not a
            # standalone/independent draft. It must never be classified as not_applicable.
            return DependencyResolution(
                status="blocked_conflict",
                predecessor_draft_id=str(draft.depends_on_draft_id),
                message=_dependency_message("blocked_conflict"),
            )
        return DependencyResolution(status="not_applicable")

    predecessor = await _latest_draft_for_action(
        db,
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        action_id=str(predecessor_action_id),
        conversation_id=conversation_id or draft.conversation_id,
    )
    if predecessor is None:
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )
    if str(predecessor_action_id) == str(draft.action_id):
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )

    # The prerequisite must be a stable, valid *earlier* step of the same group and conversation.
    active_conversation_id = conversation_id or draft.conversation_id
    if str(predecessor.conversation_id) != str(active_conversation_id):
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )
    if draft.group_id is not None and str(predecessor.group_id) != str(draft.group_id):
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )
    if int(predecessor.step_index or 0) >= int(draft.step_index or 0):
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )

    # Validate the *original* dependency link as well as the latest predecessor version.
    # A dependent must point at a real, earlier draft of the same predecessor action,
    # tenant, owner, conversation, group and index. Both the scoped original (linked) draft
    # and the latest predecessor row must agree on that step index, and both must precede the
    # dependent. Links that are missing or inconsistent fail closed before any receipt can be
    # used for approval (including after a legitimate correction, where the linked draft is an
    # earlier version of the same action).
    linked_draft_id = draft.depends_on_draft_id
    if not linked_draft_id:
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            message=_dependency_message("blocked_unknown"),
        )
    linked = (
        await db.execute(
            select(AssistantActionDraft).where(
                AssistantActionDraft.id == str(linked_draft_id),
                AssistantActionDraft.tenant_id == int(tenant_id),
                AssistantActionDraft.owner_user_id == int(owner_user_id),
                AssistantActionDraft.conversation_id == active_conversation_id,
            )
        )
    ).scalars().first()
    if linked is None:
        return DependencyResolution(
            status="blocked_unknown",
            predecessor_action_id=str(predecessor_action_id),
            predecessor_draft_id=str(linked_draft_id),
            message=_dependency_message("blocked_unknown"),
        )
    if (
        str(linked.action_id) != str(predecessor_action_id)
        or str(linked.conversation_id) != str(active_conversation_id)
        or (
            draft.group_id is not None
            and str(linked.group_id) != str(draft.group_id)
        )
        # The original link and the latest predecessor must agree on the step index, and
        # both must come before the dependent. A disagreement is a corrupt edge (failed
        # closed as a conflict), never a reason to fall back to a standalone classification.
        or int(linked.step_index or 0) != int(predecessor.step_index or 0)
        or int(linked.step_index or 0) >= int(draft.step_index or 0)
        or int(predecessor.step_index or 0) >= int(draft.step_index or 0)
        or int(linked.version) > int(predecessor.version)
    ):
        return DependencyResolution(
            status="blocked_conflict",
            predecessor_action_id=str(predecessor_action_id),
            predecessor_draft_id=str(linked_draft_id),
            message=_dependency_message("blocked_conflict"),
        )

    # Bind only to the receipt of this exact predecessor draft version. A receipt from a
    # different version (including a repaired/superseded one) is never dependency evidence.
    execution = await _latest_execution_for_action(
        db,
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        action_id=str(predecessor_action_id),
        conversation_id=active_conversation_id,
        group_id=predecessor.group_id,
        draft_version=int(predecessor.version),
        draft_id=str(predecessor.id),
    )
    requires_patient = _requires_authoritative_patient(draft.tool_name)

    if execution is not None:
        if execution.state == "succeeded":
            resolved_pid = _receipt_patient_id(execution)
            if requires_patient and resolved_pid is None:
                return DependencyResolution(
                    status="blocked_missing_binding",
                    predecessor_action_id=str(predecessor_action_id),
                    predecessor_draft_id=predecessor.id,
                    predecessor_version=int(predecessor.version),
                    message=_dependency_message("blocked_missing_binding"),
                )
            if resolved_pid is not None:
                active_visibility = visibility
                if active_visibility is None and current_user is not None:
                    active_visibility = get_visibility_service(
                        db, current_user, int(tenant_id)
                    )
                if active_visibility is not None and not await active_visibility.can_view_patient(
                    resolved_pid
                ):
                    # Fail closed without disclosing the invisible patient id. The id must
                    # never be projected into any dependent draft, preview or receipt field.
                    return DependencyResolution(
                        status="blocked_invisible",
                        predecessor_action_id=str(predecessor_action_id),
                        predecessor_draft_id=predecessor.id,
                        predecessor_version=int(predecessor.version),
                        message=_dependency_message("blocked_invisible"),
                    )
            return DependencyResolution(
                status="satisfied",
                predecessor_action_id=str(predecessor_action_id),
                predecessor_draft_id=predecessor.id,
                predecessor_version=int(predecessor.version),
                resolved_patient_id=resolved_pid,
                message=_dependency_message("satisfied"),
            )
        if execution.state == "failed":
            return DependencyResolution(
                status="blocked_failed",
                predecessor_action_id=str(predecessor_action_id),
                predecessor_draft_id=predecessor.id,
                predecessor_version=int(predecessor.version),
                message=_dependency_message("blocked_failed"),
            )
        if execution.state == "uncertain":
            return DependencyResolution(
                status="blocked_uncertain",
                predecessor_action_id=str(predecessor_action_id),
                predecessor_draft_id=predecessor.id,
                predecessor_version=int(predecessor.version),
                message=_dependency_message("blocked_uncertain"),
            )
        return DependencyResolution(
            status="waiting",
            predecessor_action_id=str(predecessor_action_id),
            predecessor_draft_id=predecessor.id,
            predecessor_version=int(predecessor.version),
            message=_dependency_message("waiting"),
        )

    if predecessor.state == "cancelled":
        status = "blocked_cancelled"
    elif predecessor.state == "expired":
        status = "blocked_expired"
    elif predecessor.state == "succeeded":
        # A succeeded draft without a readable receipt is not a trustworthy prerequisite.
        status = "blocked_missing_binding" if requires_patient else "blocked_unknown"
    else:
        status = "waiting"
    return DependencyResolution(
        status=status,
        predecessor_action_id=str(predecessor_action_id),
        predecessor_draft_id=predecessor.id,
        predecessor_version=int(predecessor.version),
        message=_dependency_message(status),
    )


async def materialize_dependent_draft(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    conv: AssistantConversation,
    draft: AssistantActionDraft,
    resolution: DependencyResolution,
    cipher: Optional[AssistantContentEncryption] = None,
) -> AssistantActionDraft:
    """Issue a fresh dependent version with the receipt-bound patient, never executing it."""
    if resolution.status != "satisfied" or resolution.resolved_patient_id is None:
        return draft
    if draft.state not in _MUTABLE_DRAFT_STATES or draft.invalidated_at is not None:
        return draft
    if draft.patient_id is not None:
        return draft
    if draft.group_id is None and draft.depends_on_action_id is None:
        return draft

    active_cipher = cipher or _require_cipher()
    try:
        params = read_assistant_draft_parameters(draft, cipher=active_cipher)
    except (EncryptionError, DecryptionError):
        return draft
    params = dict(params)
    params.pop("patient_id", None)
    try:
        validated = await validate_action_target_and_authority(
            db,
            current_user=current_user,
            tenant_id=int(tenant_id),
            conv=conv,
            tool_name=draft.tool_name,
            params=params,
            patient_id=int(resolution.resolved_patient_id),
            care_session_id=None,
            require_complete=False,
            auto_fill_patient_name=True,
            check_care_session_open=False,
            check_availability=True,
            allow_reviewed_provenance=True,
        )
    except HTTPException:
        # Fail closed: the existing collecting draft stays blocked until the user corrects it.
        return draft

    now = _utcnow()
    requires_patient = _requires_authoritative_patient(draft.tool_name)
    has_blocking_warning = any(
        w in ALL_BLOCKING_ACTION_WARNINGS for w in validated.warnings
    )
    can_be_ready = (
        validated.missing_fields_count == 0
        and (not requires_patient or validated.patient_id is not None)
        and not has_blocking_warning
    )
    new_state = "ready" if can_be_ready else "collecting"
    new_expires_at = (
        now + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
        if new_state == "ready"
        else default_conversation_expires_at()
    )

    draft.state = "superseded"
    draft.invalidated_at = now
    await db.flush()

    new_draft = store_assistant_action_draft(
        db,  # type: ignore[arg-type]
        tenant_id=int(tenant_id),
        owner_user_id=int(draft.owner_user_id),
        conversation_id=conv.id,
        action_id=draft.action_id,
        group_id=draft.group_id,
        step_index=int(draft.step_index or 0),
        depends_on_draft_id=draft.depends_on_draft_id,
        depends_on_action_id=draft.depends_on_action_id,
        tool_name=draft.tool_name,
        tool_version=draft.tool_version or "1",
        patient_id=validated.patient_id,
        care_session_id=None,
        parameters=validated.params,
        state=new_state,
        version=int(draft.version) + 1,
        missing_fields_count=validated.missing_fields_count,
        expires_at=new_expires_at,
        created_at=now,
        cipher=active_cipher,
    )
    conv.version = int(conv.version or 1) + 1
    await db.flush()
    return new_draft


async def refresh_group_dependencies(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    conv: AssistantConversation,
    drafts: List[AssistantActionDraft],
    cipher: Optional[AssistantContentEncryption] = None,
) -> List[AssistantActionDraft]:
    """Re-read scoped group edges and issue fresh dependent versions when prerequisites commit.

    This never confirms, executes, pays, or rolls back any step. It only materializes a new
    reviewable version of an already-existing dependent draft.
    """
    action_ids: List[str] = []
    for d in drafts:
        if d.action_id not in action_ids:
            action_ids.append(d.action_id)
    if not action_ids:
        return []
    if len(action_ids) > 5:
        raise HTTPException(status_code=409, detail="Compound action group is out of bounds.")

    # Serialize materialization per conversation so concurrent previews/replays cannot
    # mint two versions of the same dependent draft.
    await db.execute(
        select(AssistantConversation.id)
        .where(
            AssistantConversation.id == conv.id,
            AssistantConversation.tenant_id == int(tenant_id),
            AssistantConversation.owner_user_id == int(current_user.id),
        )
        .with_for_update()
    )

    latest_rows: List[AssistantActionDraft] = []
    for aid in action_ids:
        latest = (
            await db.execute(
                select(AssistantActionDraft)
                .where(
                    AssistantActionDraft.tenant_id == int(tenant_id),
                    AssistantActionDraft.owner_user_id == int(current_user.id),
                    AssistantActionDraft.action_id == str(aid),
                    AssistantActionDraft.conversation_id == conv.id,
                )
                .order_by(AssistantActionDraft.version.desc())
                .limit(1)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars().first()
        if latest is not None:
            latest_rows.append(latest)
    latest_rows.sort(key=lambda r: (int(r.step_index or 0), int(r.version)))

    vis = get_visibility_service(db, current_user, int(tenant_id))
    active_cipher = cipher or _require_cipher()
    refreshed: List[AssistantActionDraft] = []
    for row in latest_rows:
        if row.depends_on_action_id and row.state in _MUTABLE_DRAFT_STATES:
            resolution = await resolve_draft_dependency(
                db,
                draft=row,
                tenant_id=tenant_id,
                owner_user_id=int(current_user.id),
                current_user=current_user,
                conversation_id=conv.id,
                visibility=vis,
            )
            if resolution.status == "satisfied":
                row = await materialize_dependent_draft(
                    db,
                    current_user=current_user,
                    tenant_id=tenant_id,
                    conv=conv,
                    draft=row,
                    resolution=resolution,
                    cipher=active_cipher,
                )
        refreshed.append(row)
    refreshed.sort(key=lambda r: (int(r.step_index or 0), int(r.version)))
    return refreshed


async def build_action_group_preview(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    drafts: List[AssistantActionDraft],
    group_id: str,
    visibility: Optional[Any] = None,
    draft_previews: Optional[List[Any]] = None,
) -> Optional[Any]:
    """Project a persisted group and per-step state from current drafts and committed receipts.

    Per-step eligibility and state come from the canonical latest-draft preview (or from the
    same ``build_action_draft_preview`` policy when no previews are supplied) so the group
    projection can never disagree with expiry, missing fields or the live confirmation
    challenge. A waiting successor is a normal pending step, not a blocked prerequisite.
    """
    from backend.schemas.assistant_conversations import (
        AssistantActionGroupPreview,
        AssistantActionGroupStep,
    )

    group_rows = [d for d in drafts if d.group_id == group_id]
    if not group_rows:
        return None
    group_rows.sort(key=lambda r: (int(r.step_index or 0), int(r.version)))
    vis = visibility or get_visibility_service(db, current_user, int(tenant_id))
    canonical_by_draft = {
        str(getattr(p, "draft_id", "")): p for p in (draft_previews or [])
    }
    canonical_by_version = {
        (str(getattr(p, "action_id", "")), int(getattr(p, "version", 0))): p
        for p in (draft_previews or [])
    }

    steps: List[AssistantActionGroupStep] = []
    any_succeeded = False
    any_failed = False
    any_blocked = False
    any_ready = False
    any_waiting = False
    all_succeeded = True
    for row in group_rows:
        execution = await _latest_execution_for_action(
            db,
            tenant_id=tenant_id,
            owner_user_id=int(current_user.id),
            action_id=row.action_id,
            conversation_id=row.conversation_id,
            group_id=row.group_id,
            draft_version=int(row.version),
            draft_id=str(row.id),
        )
        resolution = await resolve_draft_dependency(
            db,
            draft=row,
            tenant_id=tenant_id,
            owner_user_id=int(current_user.id),
            current_user=current_user,
            conversation_id=row.conversation_id,
            visibility=vis,
        )
        canonical = canonical_by_draft.get(str(row.id)) or canonical_by_version.get(
            (str(row.action_id), int(row.version))
        )
        if canonical is not None:
            effective_state = str(canonical.state)
            dependency_status = str(canonical.dependency_status)
            dependency_message = canonical.dependency_message
            confirmation_eligible = bool(canonical.confirmation_eligible)
        else:
            canonical_preview = build_action_draft_preview(
                row,
                execution=execution,
                dependency_status=resolution.status,
                dependency_message=resolution.message,
                resolved_patient_id=resolution.resolved_patient_id,
            )
            effective_state = canonical_preview.state
            dependency_status = resolution.status
            dependency_message = resolution.message
            confirmation_eligible = bool(canonical_preview.confirmation_eligible)
        succeeded = effective_state == "succeeded"
        failed = effective_state in ("failed", "uncertain")
        # Only genuine blocked prerequisite states block the group; "waiting" is a normal
        # pending successor and must never turn a ready root into a blocked group.
        blocked = str(dependency_status).startswith("blocked_")
        if succeeded:
            any_succeeded = True
        else:
            all_succeeded = False
        if failed:
            any_failed = True
        if blocked:
            any_blocked = True
        if effective_state == "ready" and confirmation_eligible:
            any_ready = True
        if dependency_status in ("waiting", "not_applicable") and not succeeded and not failed:
            any_waiting = True

        # Guard every receipt-derived identifier under current patient visibility. A patient
        # that became invisible cannot be disclosed through a dependent step projection.
        visible_target_id = execution.target_entity_id if execution is not None else None
        visible_pid = resolution.resolved_patient_id if dependency_status == "satisfied" else None
        if execution is not None:
            candidate_pids: List[int] = []
            for raw in (
                execution.patient_id,
                execution.target_entity_id
                if execution.target_entity_type == "patient"
                else None,
            ):
                try:
                    val = int(raw) if raw is not None else None
                except (TypeError, ValueError):
                    val = None
                if val is not None and val > 0:
                    candidate_pids.append(val)
            for pid in candidate_pids:
                if not await vis.can_view_patient(pid):
                    visible_target_id = None
                    visible_pid = None
                    break
        steps.append(
            AssistantActionGroupStep(
                action_id=row.action_id,
                draft_id=row.id,
                step_index=int(row.step_index or 0),
                tool_name=row.tool_name,
                version=int(row.version),
                state=effective_state,
                dependency_status=dependency_status,  # type: ignore[arg-type]
                dependency_message=dependency_message,
                confirmation_eligible=confirmation_eligible,
                execution_status=execution.state if execution is not None else "not_executed",
                target_entity_type=execution.target_entity_type if execution is not None else None,
                target_entity_id=visible_target_id,
                outcome_code=execution.outcome_code if execution is not None else None,
                safe_error_code=execution.safe_error_code if execution is not None else None,
                resolved_patient_id=visible_pid,
                saved=succeeded,
                executed=succeeded,
            )
        )

    if all_succeeded and steps:
        status = "complete"
    elif any_succeeded and (any_failed or any_blocked):
        status = "partial"
    elif any_failed:
        status = "failed"
    elif any_blocked:
        status = "blocked"
    elif any_ready:
        status = "ready"
    elif any_waiting:
        status = "collecting"
    else:
        status = "collecting"

    return AssistantActionGroupPreview(group_id=group_id, status=status, steps=steps)


def _normalize_action_run_id(idempotency_key: str) -> str:
    clean = str(idempotency_key).strip()
    tagged = f"act:{clean}"
    if len(tagged) <= 64:
        return tagged
    return f"act:{hashlib.sha256(tagged.encode('utf-8')).hexdigest()[:58]}"


def _patient_names_compatible(supplied_name: str, authoritative_name: str) -> bool:
    norm_sup = normalize_patient_name_for_search(supplied_name)
    norm_auth = normalize_patient_name_for_search(authoritative_name)
    if not norm_sup or not norm_auth:
        return False
    return norm_sup == norm_auth or norm_sup in norm_auth


@dataclass
class ValidatedActionContext:
    """Result of authoritative RBAC, visibility, schema, patient, and care-session revalidation."""

    tool_name: str
    params: Dict[str, Any]
    missing_fields_count: int
    patient: Optional[models.Patient]
    care_session: Optional[models.CareSession]
    patient_id: Optional[int]
    care_session_id: Optional[int]
    missing_fields: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    duplicate_candidates: List[Dict[str, Any]] = field(default_factory=list)
    clinic_timezone: Optional[str] = None
    scheduled_at_local: Optional[str] = None
    duration_minutes: Optional[int] = None
    doctor_id: Optional[int] = None
    doctor_name: Optional[str] = None
    storage_location: Optional[str] = None
    storage_location_label: Optional[str] = None
    work_item_id: Optional[int] = None
    procedure_code: Optional[str] = None
    tooth_key: Optional[str] = None
    reviewed_note_content: Optional[str] = None
    addendum_reason: Optional[str] = None
    amount: Optional[str] = None
    currency: Optional[str] = None
    payment_notes: Optional[str] = None
    current_patient_due: Optional[str] = None
    treatment_procedure: Optional[str] = None
    treatment_status: Optional[str] = None
    treatment_cost: Optional[str] = None
    treatment_diagnosis: Optional[str] = None
    tooth_condition: Optional[str] = None
    clinical_notes: Optional[str] = None
    knowledge_text: Optional[str] = None
    knowledge_category: Optional[str] = None
    knowledge_item_id: Optional[str] = None
    knowledge_source: Optional[str] = None
    knowledge_created_at: Optional[str] = None
    knowledge_actor_name: Optional[str] = None
    knowledge_actor_id: Optional[int] = None


_TREATMENT_STATUS_ALIASES: Dict[str, str] = {
    "done": "Done",
    "completed": "Done",
    "complete": "Done",
    "finished": "Done",
    "pending": "Pending",
    "planned": "Pending",
    "plan": "Pending",
    "in progress": "In Progress",
    "in_progress": "In Progress",
    "in-progress": "In Progress",
    "ongoing": "In Progress",
}


def _normalize_treatment_status_param(raw_status: Any) -> Optional[str]:
    if raw_status is None:
        return None
    if not isinstance(raw_status, str):
        raise HTTPException(
            status_code=422,
            detail="Treatment status must be Pending, In Progress, or Done.",
        )
    trimmed = raw_status.strip()
    if not trimmed:
        return None
    mapped = _TREATMENT_STATUS_ALIASES.get(trimmed.lower())
    if mapped is None or mapped not in ALLOWED_TREATMENT_STATUSES:
        raise HTTPException(
            status_code=422,
            detail="Treatment status must be Pending, In Progress, or Done.",
        )
    return mapped


async def _validate_add_treatment_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    schema_fields: set[str],
    cleaned_params: Dict[str, Any],
    resolved_patient: Optional[models.Patient],
    require_complete: bool,
    allow_reviewed_provenance: bool,
    warnings: List[str],
) -> tuple[
    Optional[str],
    str,
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    List[str],
]:
    """Validate and bind canonical treatment draft parameters (no direct payment write)."""
    actor_role = str(getattr(current_user, "role", "") or "").strip().lower()
    if not has_permission(actor_role, Permission.TREATMENT_PLAN_WRITE):
        raise HTTPException(
            status_code=403,
            detail="Role does not have permission to write treatment plans.",
        )

    allowed_keys = schema_fields | {"patient_id"}
    unknown_keys = sorted(set(cleaned_params.keys()) - allowed_keys)
    if unknown_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported treatment parameter(s): {', '.join(unknown_keys)}.",
        )

    if cleaned_params.get("paid_amount") not in (None, ""):
        raise HTTPException(
            status_code=422,
            detail="paid_amount is not allowed on clinical treatment actions; use a separate payment action.",
        )
    if not allow_reviewed_provenance:
        cleaned_params.pop("paid_amount", None)

    extra_missing: List[str] = []

    raw_proc = cleaned_params.get("procedure")
    resolved_procedure: Optional[str] = None
    if raw_proc not in (None, ""):
        if not isinstance(raw_proc, str):
            raise HTTPException(status_code=422, detail="Treatment procedure must be a string.")
        trimmed_proc = raw_proc.strip()
        if len(trimmed_proc) > 500:
            raise HTTPException(
                status_code=422, detail="Treatment procedure cannot exceed 500 characters."
            )
        if trimmed_proc:
            resolved_procedure = trimmed_proc
            if not allow_reviewed_provenance:
                cleaned_params["procedure"] = trimmed_proc
        elif not allow_reviewed_provenance:
            cleaned_params.pop("procedure", None)
    if resolved_procedure is None:
        if "procedure_required" not in warnings:
            warnings.append("procedure_required")
        extra_missing.append("procedure")
        if require_complete:
            raise HTTPException(
                status_code=422, detail="Treatment procedure is required before confirmation."
            )

    raw_diag = cleaned_params.get("diagnosis")
    resolved_diagnosis: Optional[str] = None
    if raw_diag not in (None, ""):
        if not isinstance(raw_diag, str):
            raise HTTPException(status_code=422, detail="Treatment diagnosis must be a string.")
        trimmed_diag = raw_diag.strip()
        if len(trimmed_diag) > 500:
            raise HTTPException(
                status_code=422, detail="Treatment diagnosis cannot exceed 500 characters."
            )
        if trimmed_diag:
            resolved_diagnosis = trimmed_diag
            if not allow_reviewed_provenance:
                cleaned_params["diagnosis"] = trimmed_diag
        elif not allow_reviewed_provenance:
            cleaned_params.pop("diagnosis", None)
    elif "diagnosis" in cleaned_params and not allow_reviewed_provenance:
        cleaned_params.pop("diagnosis", None)

    raw_notes = cleaned_params.get("notes")
    resolved_notes: Optional[str] = None
    if raw_notes not in (None, ""):
        if not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Treatment notes must be a string.")
        trimmed_notes = raw_notes.strip()
        if len(trimmed_notes) > 1000:
            raise HTTPException(
                status_code=422, detail="Treatment notes cannot exceed 1000 characters."
            )
        if trimmed_notes:
            resolved_notes = trimmed_notes
            if not allow_reviewed_provenance:
                cleaned_params["notes"] = trimmed_notes
        elif not allow_reviewed_provenance:
            cleaned_params.pop("notes", None)
    elif "notes" in cleaned_params and not allow_reviewed_provenance:
        cleaned_params.pop("notes", None)

    raw_tooth = cleaned_params.get("tooth_number")
    resolved_tooth_key: Optional[str] = None
    if raw_tooth not in (None, ""):
        if isinstance(raw_tooth, bool):
            raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")
        resolved_tooth_key = normalize_clinical_tooth_key(raw_tooth)
        if resolved_tooth_key is None:
            if require_complete:
                raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")
            if "invalid_tooth_number" not in warnings:
                warnings.append("invalid_tooth_number")
        elif not allow_reviewed_provenance:
            cleaned_params["tooth_number"] = resolved_tooth_key
    elif "tooth_number" in cleaned_params and not allow_reviewed_provenance:
        cleaned_params.pop("tooth_number", None)

    resolved_status = _normalize_treatment_status_param(cleaned_params.get("status"))
    if resolved_status is None:
        if "status" in cleaned_params and not allow_reviewed_provenance:
            cleaned_params.pop("status", None)
        if "treatment_status_required" not in warnings:
            warnings.append("treatment_status_required")
        if "status" not in extra_missing:
            extra_missing.append("status")
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="Explicit treatment status (Pending, In Progress, or Done) is required before confirmation.",
            )
    elif not allow_reviewed_provenance:
        cleaned_params["status"] = resolved_status

    resolved_cost: Optional[str] = None
    raw_cost = cleaned_params.get("cost")
    if raw_cost not in (None, ""):
        try:
            dec_cost = parse_nonnegative_egp_money(raw_cost)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        resolved_cost = format_canonical_nonnegative_money(dec_cost)
        if not allow_reviewed_provenance:
            cleaned_params["cost"] = resolved_cost
    elif "cost" in cleaned_params and not allow_reviewed_provenance:
        cleaned_params.pop("cost", None)

    if resolved_patient is None:
        if "patient_required" not in warnings:
            warnings.append("patient_required")
        if require_complete:
            raise HTTPException(
                status_code=409,
                detail="Authoritative patient_id is required before confirming this treatment.",
            )

    resolved_currency = FINANCE_CURRENCY if resolved_cost is not None else None
    return (
        resolved_procedure,
        resolved_status,
        resolved_cost,
        resolved_currency,
        resolved_diagnosis,
        resolved_notes,
        resolved_tooth_key,
        extra_missing,
    )


async def _validate_update_tooth_status_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    schema_fields: set[str],
    cleaned_params: Dict[str, Any],
    resolved_patient: Optional[models.Patient],
    require_complete: bool,
    allow_reviewed_provenance: bool,
    warnings: List[str],
) -> tuple[Optional[str], Optional[str], Optional[str], List[str]]:
    """Validate and bind canonical tooth status chart parameters without inventing defaults."""
    allowed_keys = schema_fields | {"patient_id"}
    unknown_keys = sorted(set(cleaned_params.keys()) - allowed_keys)
    if unknown_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported tooth status parameter(s): {', '.join(unknown_keys)}.",
        )

    extra_missing: List[str] = []

    raw_tooth = cleaned_params.get("tooth_number")
    resolved_tooth_key: Optional[str] = None
    if raw_tooth in (None, ""):
        if not allow_reviewed_provenance:
            cleaned_params.pop("tooth_number", None)
        if "tooth_number_required" not in warnings:
            warnings.append("tooth_number_required")
        extra_missing.append("tooth_number")
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="Canonical tooth_number is required before updating tooth status.",
            )
    else:
        if isinstance(raw_tooth, bool):
            raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")
        resolved_tooth_key = normalize_clinical_tooth_key(raw_tooth)
        if resolved_tooth_key is None:
            if require_complete:
                raise HTTPException(status_code=422, detail="Invalid tooth_number parameter.")
            if "invalid_tooth_number" not in warnings:
                warnings.append("invalid_tooth_number")
        elif not allow_reviewed_provenance:
            cleaned_params["tooth_number"] = resolved_tooth_key

    raw_cond = cleaned_params.get("condition")
    resolved_condition: Optional[str] = None
    if raw_cond in (None, ""):
        if not allow_reviewed_provenance:
            cleaned_params.pop("condition", None)
        if "condition_required" not in warnings:
            warnings.append("condition_required")
        extra_missing.append("condition")
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="Explicit tooth condition is required before updating tooth status.",
            )
    else:
        resolved_condition = normalize_tooth_status_condition(raw_cond)
        if resolved_condition is None:
            if require_complete:
                raise HTTPException(
                    status_code=422, detail="Unsupported clinical tooth condition."
                )
            if "invalid_tooth_condition" not in warnings:
                warnings.append("invalid_tooth_condition")
        elif not allow_reviewed_provenance:
            cleaned_params["condition"] = resolved_condition

    raw_notes = cleaned_params.get("notes")
    resolved_notes: Optional[str] = None
    if raw_notes not in (None, ""):
        if not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Tooth status notes must be a string.")
        trimmed_notes = raw_notes.strip()
        if len(trimmed_notes) > 1000:
            raise HTTPException(
                status_code=422, detail="Tooth status notes cannot exceed 1000 characters."
            )
        if trimmed_notes:
            resolved_notes = trimmed_notes
            if not allow_reviewed_provenance:
                cleaned_params["notes"] = trimmed_notes
        elif not allow_reviewed_provenance:
            cleaned_params.pop("notes", None)
    elif "notes" in cleaned_params and not allow_reviewed_provenance:
        cleaned_params.pop("notes", None)

    if resolved_patient is None:
        if "patient_required" not in warnings:
            warnings.append("patient_required")
        if require_complete:
            raise HTTPException(
                status_code=409,
                detail="Authoritative patient_id is required before confirming this tooth status update.",
            )

    return resolved_tooth_key, resolved_condition, resolved_notes, extra_missing


async def _validate_create_payment_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    schema_fields: set[str],
    cleaned_params: Dict[str, Any],
    resolved_patient: Optional[models.Patient],
    require_complete: bool,
    warnings: List[str],
) -> tuple[Optional[str], str, Optional[str], Optional[str]]:
    """Validate and bind canonical Decimal EGP payment parameters and canonical due read."""
    allowed_keys = schema_fields | {"patient_id"}
    unknown_keys = sorted(set(cleaned_params.keys()) - allowed_keys)
    if unknown_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported payment parameter(s): {', '.join(unknown_keys)}.",
        )

    resolved_payment_notes: Optional[str] = None
    if "notes" in cleaned_params:
        raw_notes = cleaned_params.get("notes")
        if raw_notes is None:
            cleaned_params.pop("notes", None)
        elif not isinstance(raw_notes, str):
            raise HTTPException(status_code=422, detail="Payment notes must be a string.")
        else:
            trimmed_notes = raw_notes.strip()
            if not trimmed_notes:
                cleaned_params.pop("notes", None)
            elif len(trimmed_notes) > 1000:
                raise HTTPException(
                    status_code=422,
                    detail="Payment notes cannot exceed 1000 characters.",
                )
            else:
                cleaned_params["notes"] = trimmed_notes
                resolved_payment_notes = trimmed_notes

    resolved_amount: Optional[str] = None
    raw_amount = cleaned_params.get("amount")
    if raw_amount in (None, ""):
        cleaned_params.pop("amount", None)
        if "amount_required" not in warnings:
            warnings.append("amount_required")
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="Payment amount is required before confirmation.",
            )
    else:
        try:
            dec_amount = parse_exact_egp_money(raw_amount)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        resolved_amount = format_canonical_money(dec_amount)
        cleaned_params["amount"] = resolved_amount

    resolved_current_due: Optional[str] = None
    if resolved_patient is None:
        if "patient_required" not in warnings:
            warnings.append("patient_required")
        if require_complete:
            raise HTTPException(
                status_code=409,
                detail="Authoritative patient_id is required before confirming this payment.",
            )
    else:
        actor_role = str(getattr(current_user, "role", "") or "").strip().lower()
        if has_permission(actor_role, Permission.RECEIVABLE_READ):
            due_decimal = await FinanceSummaryService(
                db, tenant_id
            ).get_current_patient_debt(patient_id=resolved_patient.id)
            resolved_current_due = f"{quantize_money(due_decimal):.2f}"

    return (
        resolved_amount,
        FINANCE_CURRENCY,
        resolved_payment_notes,
        resolved_current_due,
    )


async def _validate_appointment_booking_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    schema_fields: set[str],
    cleaned_params: Dict[str, Any],
    resolved_patient: Optional[models.Patient],
    require_complete: bool,
    allow_reviewed_provenance: bool,
    verify_live_booking_provenance: bool,
    allow_price_list_selection: bool,
    warnings: List[str],
) -> tuple[Optional[str], Optional[str], Optional[int], Optional[int], Optional[str]]:
    """Validate and bind booking parameters, doctor/timezone provenance, and slot conflict preview."""
    allowed_keys = schema_fields | {"patient_id"}
    if allow_reviewed_provenance:
        allowed_keys = allowed_keys | {"clinic_timezone"}
    unknown_keys = sorted(set(cleaned_params.keys()) - allowed_keys)
    if unknown_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported appointment parameter(s): {', '.join(unknown_keys)}.",
        )

    raw_duration = cleaned_params.get("duration")
    if raw_duration is None:
        resolved_duration = 30
    else:
        if isinstance(raw_duration, (bool, float)):
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be an integer between 1 and 480 minutes.",
            )
        try:
            resolved_duration = int(str(raw_duration).strip()) if isinstance(raw_duration, str) else int(raw_duration)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be an integer between 1 and 480 minutes.",
            ) from exc
        if resolved_duration < 1 or resolved_duration > 480:
            raise HTTPException(
                status_code=422,
                detail="Appointment duration must be between 1 and 480 minutes.",
            )
    cleaned_params["duration"] = resolved_duration

    actor_role = str(getattr(current_user, "role", "") or "").strip().lower()
    resolved_doctor_id: Optional[int] = None
    resolved_doctor_name: Optional[str] = None
    if cleaned_params.get("doctor_id") is not None:
        raw_doc_id = cleaned_params["doctor_id"]
        if isinstance(raw_doc_id, bool):
            raise HTTPException(status_code=422, detail="Invalid doctor_id.")
        try:
            doc_id = int(raw_doc_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid doctor_id.") from exc
        if doc_id <= 0:
            raise HTTPException(status_code=422, detail="Invalid doctor_id.")
        if actor_role == "doctor" and doc_id != int(current_user.id):
            raise HTTPException(
                status_code=403,
                detail="Doctors can only schedule appointments for themselves.",
            )
        doc_row = (
            await db.execute(
                select(models.User).where(
                    models.User.id == doc_id,
                    models.User.tenant_id == int(tenant_id),
                    models.User.is_active == True,  # noqa: E712
                    models.User.is_deleted == False,  # noqa: E712
                )
            )
        ).scalars().first()
        if (
            doc_row is None
            or str(doc_row.role or "").strip().lower() not in DOCTOR_ELIGIBLE_ROLES
        ):
            raise HTTPException(
                status_code=422,
                detail="Invalid or unauthorized doctor_id for tenant.",
            )
        cleaned_params["doctor_id"] = doc_id
        resolved_doctor_id = doc_id
        resolved_doctor_name = _resolve_doctor_display_name(doc_row)
    elif actor_role == "doctor" and not allow_reviewed_provenance:
        doc_id = int(current_user.id)
        cleaned_params["doctor_id"] = doc_id
        resolved_doctor_id = doc_id
        resolved_doctor_name = _resolve_doctor_display_name(current_user)

    if resolved_doctor_id is None and require_complete:
        raise HTTPException(
            status_code=422,
            detail="Authoritative doctor_id is required before confirming this appointment.",
        )

    if cleaned_params.get("price_list_id") is not None:
        if not allow_reviewed_provenance and not allow_price_list_selection:
            raise HTTPException(
                status_code=422,
                detail="Model output cannot select price_list_id for appointment booking.",
            )
        raw_pl_id = cleaned_params["price_list_id"]
        if isinstance(raw_pl_id, bool):
            raise HTTPException(status_code=422, detail="Invalid price_list_id.")
        try:
            pl_id = int(raw_pl_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Invalid price_list_id.") from exc
        if pl_id <= 0:
            raise HTTPException(status_code=422, detail="Invalid price_list_id.")
        pl_row = (
            await db.execute(
                select(models.PriceList).where(
                    models.PriceList.id == pl_id,
                    models.PriceList.tenant_id == int(tenant_id),
                    models.PriceList.is_active == True,  # noqa: E712
                )
            )
        ).scalars().first()
        if pl_row is None:
            raise HTTPException(
                status_code=422,
                detail="Invalid or inactive price_list_id for tenant.",
            )
        cleaned_params["price_list_id"] = pl_id

    tenant_tz_raw = (
        await db.execute(
            select(models.Tenant.timezone).where(models.Tenant.id == int(tenant_id))
        )
    ).scalar_one_or_none()
    live_clinic_timezone = resolve_canonical_timezone_name(tenant_tz_raw)

    if allow_reviewed_provenance:
        reviewed_tz_raw = cleaned_params.get("clinic_timezone")
        if not isinstance(reviewed_tz_raw, str) or not reviewed_tz_raw.strip():
            if require_complete and verify_live_booking_provenance:
                raise HTTPException(
                    status_code=409,
                    detail="Appointment draft lacks bound clinic timezone provenance; please create a new draft.",
                )
            if "obsolete_clinic_timezone" not in warnings:
                warnings.append("obsolete_clinic_timezone")
            clinic_timezone = live_clinic_timezone
        else:
            clinic_timezone = resolve_canonical_timezone_name(reviewed_tz_raw)
            if clinic_timezone != live_clinic_timezone:
                if require_complete and verify_live_booking_provenance:
                    raise HTTPException(
                        status_code=409,
                        detail="Clinic timezone changed since this appointment draft was reviewed; please create a new draft.",
                    )
                if "obsolete_clinic_timezone" not in warnings:
                    warnings.append("obsolete_clinic_timezone")
    else:
        clinic_timezone = live_clinic_timezone
        cleaned_params["clinic_timezone"] = clinic_timezone

    raw_date_val = cleaned_params.get("date")
    raw_time_val = cleaned_params.get("time")
    if raw_date_val is not None and not isinstance(raw_date_val, str):
        raise HTTPException(status_code=422, detail="Appointment date must be a string.")
    if raw_time_val is not None and not isinstance(raw_time_val, str):
        raise HTTPException(status_code=422, detail="Appointment time must be a string.")

    parsed_dt = parse_clinic_appointment_datetime(
        raw_date_val,
        raw_time_val,
        clinic_timezone,
    )
    for w in parsed_dt.warnings:
        if w not in warnings:
            warnings.append(w)

    if any(w in BLOCKING_TIME_WARNING_CODES for w in parsed_dt.warnings):
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail=f"Appointment date/time requires clarification ({', '.join(parsed_dt.warnings)}).",
            )
        if parsed_dt.canonical_date and "invalid_date" not in parsed_dt.warnings and "conflicting_date_and_time" not in parsed_dt.warnings:
            cleaned_params["date"] = parsed_dt.canonical_date
        return (
            clinic_timezone,
            parsed_dt.scheduled_at_local,
            resolved_duration,
            resolved_doctor_id,
            resolved_doctor_name,
        )

    if parsed_dt.canonical_date is not None:
        if (
            allow_reviewed_provenance
            and require_complete
            and verify_live_booking_provenance
            and raw_date_val != parsed_dt.canonical_date
        ):
            raise HTTPException(
                status_code=409,
                detail="Appointment draft lacks canonicalized date provenance; please create a new draft.",
            )
        cleaned_params["date"] = parsed_dt.canonical_date
    if parsed_dt.canonical_time is not None:
        if (
            allow_reviewed_provenance
            and require_complete
            and verify_live_booking_provenance
            and raw_time_val != parsed_dt.canonical_time
        ):
            raise HTTPException(
                status_code=409,
                detail="Appointment draft lacks canonicalized time provenance; please create a new draft.",
            )
        cleaned_params["time"] = parsed_dt.canonical_time

    if (
        not require_complete
        and parsed_dt.local_naive_dt is not None
        and resolved_patient is not None
        and resolved_doctor_id is not None
    ):
        window_start = parsed_dt.local_naive_dt - timedelta(days=1)
        window_end = parsed_dt.local_naive_dt + timedelta(minutes=resolved_duration)
        conflict_stmt = (
            select(models.Appointment)
            .outerjoin(models.Patient, models.Appointment.patient_id == models.Patient.id)
            .where(
                or_(
                    models.Appointment.tenant_id == int(tenant_id),
                    and_(
                        models.Appointment.tenant_id.is_(None),
                        models.Patient.tenant_id == int(tenant_id),
                    ),
                ),
                or_(
                    models.Patient.id.is_(None),
                    models.Patient.is_deleted == False,  # noqa: E712
                ),
                models.Appointment.is_deleted == False,  # noqa: E712
                models.Appointment.doctor_id == resolved_doctor_id,
                models.Appointment.date_time >= window_start,
                models.Appointment.date_time < window_end,
                func.coalesce(func.lower(models.Appointment.status), "").notin_(
                    NON_CONFLICTING_STATUSES
                ),
            )
        )
        candidates = (await db.execute(conflict_stmt)).scalars().all()
        if any(
            getattr(cand, "date_time", None) is not None
            and appointments_overlap(
                parsed_dt.local_naive_dt,
                resolved_duration,
                cand.date_time,
                getattr(cand, "duration_minutes", None),
            )
            for cand in candidates
        ):
            if "slot_conflict" not in warnings:
                warnings.append("slot_conflict")

    return (
        clinic_timezone,
        parsed_dt.scheduled_at_local,
        resolved_duration,
        resolved_doctor_id,
        resolved_doctor_name,
    )


async def _validate_medical_note_target(
    db: AsyncSession,
    *,
    tenant_id: int,
    schema_fields: set[str],
    cleaned_params: Dict[str, Any],
    resolved_patient: Optional[models.Patient],
    resolved_session: Optional[models.CareSession],
    require_complete: bool,
    check_care_session_open: bool,
    allow_reviewed_provenance: bool,
    warnings: List[str],
) -> tuple[
    Optional[str],
    Optional[str],
    Optional[int],
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    List[str],
]:
    """Validate and bind storage_location, optional procedure/tooth scope, and addendum contract."""
    allowed_keys = schema_fields | {"patient_id"}
    unknown_keys = sorted(set(cleaned_params.keys()) - allowed_keys)
    if unknown_keys:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported clinical note parameter(s): {', '.join(unknown_keys)}.",
        )

    raw_note_type = cleaned_params.get("note_type")
    if raw_note_type in (None, ""):
        if not allow_reviewed_provenance:
            cleaned_params["note_type"] = "general"
    elif not isinstance(raw_note_type, str) or raw_note_type.strip().lower() not in {
        "diagnosis",
        "procedure",
        "prescription",
        "followup",
        "general",
    }:
        raise HTTPException(status_code=422, detail="Invalid clinical note note_type.")
    elif not allow_reviewed_provenance:
        cleaned_params["note_type"] = raw_note_type.strip().lower()

    raw_content = cleaned_params.get("content")
    reviewed_content: Optional[str] = None
    if raw_content is not None:
        if not isinstance(raw_content, str):
            raise HTTPException(status_code=422, detail="Clinical note content must be a string.")
        stripped_content = raw_content.strip()
        if not stripped_content:
            if require_complete:
                raise HTTPException(status_code=422, detail="Clinical note content must not be empty.")
        else:
            reviewed_content = stripped_content
            if not allow_reviewed_provenance:
                cleaned_params["content"] = stripped_content

    raw_wi = cleaned_params.get("work_item_id")
    resolved_work_item_id: Optional[int] = None
    if raw_wi is not None and raw_wi != "":
        if isinstance(raw_wi, (bool, float)):
            raise HTTPException(status_code=422, detail="work_item_id must be a positive integer.")
        try:
            resolved_work_item_id = int(raw_wi)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="work_item_id must be a positive integer.") from exc
        if resolved_work_item_id <= 0:
            raise HTTPException(status_code=422, detail="work_item_id must be positive.")
        if not allow_reviewed_provenance:
            cleaned_params["work_item_id"] = resolved_work_item_id

    raw_tooth = cleaned_params.get("tooth_number")
    resolved_tooth_key: Optional[str] = None
    if raw_tooth not in (None, ""):
        if not isinstance(raw_tooth, str):
            raise HTTPException(status_code=422, detail="tooth_number must be an FDI string.")
        resolved_tooth_key = normalize_fdi_tooth_key(raw_tooth)
        if resolved_tooth_key is None:
            if require_complete:
                raise HTTPException(status_code=422, detail="Invalid FDI tooth_number.")
            warnings.append("invalid_tooth_number")
        elif not allow_reviewed_provenance:
            cleaned_params["tooth_number"] = resolved_tooth_key

    raw_reason = cleaned_params.get("reason")
    resolved_reason: Optional[str] = None
    if raw_reason is not None:
        if not isinstance(raw_reason, str):
            raise HTTPException(status_code=422, detail="reason must be a string.")
        cleaned_r = raw_reason.strip()
        if cleaned_r:
            resolved_reason = cleaned_r
            if not allow_reviewed_provenance:
                cleaned_params["reason"] = cleaned_r
        elif not allow_reviewed_provenance:
            cleaned_params.pop("reason", None)

    raw_loc = cleaned_params.get("storage_location")
    resolved_loc: Optional[str] = None
    if raw_loc not in (None, ""):
        if not isinstance(raw_loc, str):
            raise HTTPException(status_code=422, detail="storage_location must be a string.")
        cand_loc = raw_loc.strip()
        if cand_loc not in NOTE_STORAGE_LOCATIONS:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported clinical note storage_location '{cand_loc}'.",
            )
        resolved_loc = cand_loc
        if not allow_reviewed_provenance:
            cleaned_params["storage_location"] = cand_loc
    elif resolved_session is not None:
        if resolved_session.amends_session_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Target care session is already an addendum and cannot receive notes directly.",
            )
        if resolved_session.status in _ACTIVE_CARE_SESSION_STATUSES:
            resolved_loc = "session_procedure" if resolved_work_item_id is not None else "care_session"
            if not allow_reviewed_provenance:
                cleaned_params["storage_location"] = resolved_loc
        elif check_care_session_open:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Target care session is '{resolved_session.status}' and cannot receive direct session notes; "
                    "use explicit storage_location='session_addendum' with a reason for a completed visit."
                ),
            )
    else:
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="Explicit storage_location ('patient_file') or target care_session_id is required.",
            )
        warnings.append("storage_location_required")

    if resolved_loc != "session_addendum" and resolved_reason is not None:
        raise HTTPException(
            status_code=422,
            detail="reason is only valid when storage_location='session_addendum'.",
        )
    if resolved_loc in ("care_session", "patient_file", "session_addendum") and resolved_work_item_id is not None:
        raise HTTPException(
            status_code=422,
            detail="work_item_id is only valid when storage_location='session_procedure'.",
        )

    extra_missing: List[str] = []
    resolved_procedure_code: Optional[str] = None

    if resolved_loc in ("care_session", "session_procedure", "session_addendum"):
        if resolved_session is None:
            if require_complete or resolved_patient is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Target care_session_id is required for storage_location='{resolved_loc}'.",
                )
            warnings.append("care_session_required")
        else:
            if resolved_session.amends_session_id is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Target care session is an addendum and cannot be modified directly.",
                )
            if resolved_loc in ("care_session", "session_procedure") and check_care_session_open:
                if resolved_session.status not in _ACTIVE_CARE_SESSION_STATUSES:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Target care session is '{resolved_session.status}' and cannot be modified directly.",
                    )
            if resolved_loc == "session_addendum" and check_care_session_open:
                if resolved_session.status != "completed":
                    raise HTTPException(
                        status_code=409,
                        detail=f"Target care session is '{resolved_session.status}'; addenda only apply to completed visits.",
                    )

    if resolved_loc == "session_addendum" and not resolved_reason:
        if require_complete:
            raise HTTPException(
                status_code=422,
                detail="reason is required when storage_location='session_addendum'.",
            )
        warnings.append("addendum_reason_required")
        extra_missing.append("reason")

    if resolved_loc == "session_procedure":
        if resolved_work_item_id is None:
            if require_complete:
                raise HTTPException(
                    status_code=422,
                    detail="work_item_id is required when storage_location='session_procedure'.",
                )
            warnings.append("work_item_required")
            extra_missing.append("work_item_id")
        elif resolved_patient is not None and resolved_session is not None:
            wi = (
                await db.execute(
                    select(models.ClinicalWorkItem)
                    .options(selectinload(models.ClinicalWorkItem.targets))
                    .where(
                        models.ClinicalWorkItem.id == resolved_work_item_id,
                        models.ClinicalWorkItem.tenant_id == tenant_id,
                        models.ClinicalWorkItem.patient_id == int(resolved_patient.id),
                    )
                )
            ).scalar_one_or_none()
            if wi is None:
                raise HTTPException(
                    status_code=404,
                    detail="Target clinical procedure was not found for this patient.",
                )
            if wi.kind != "procedure" or (wi.status or "").lower() in {
                "cancelled",
                "superseded",
                "entered_in_error",
                "entered-in-error",
            }:
                raise HTTPException(
                    status_code=409,
                    detail=f"Work item {resolved_work_item_id} is not an eligible procedure.",
                )
            csp = (
                await db.execute(
                    select(models.CareSessionProcedure).where(
                        models.CareSessionProcedure.tenant_id == tenant_id,
                        models.CareSessionProcedure.care_session_id == int(resolved_session.id),
                        models.CareSessionProcedure.work_item_id == resolved_work_item_id,
                    )
                )
            ).scalar_one_or_none()
            if csp is None:
                raise HTTPException(
                    status_code=409,
                    detail="Selected procedure does not belong to the target care session.",
                )
            resolved_procedure_code = str(wi.code)
            wi_teeth = {
                str(t.tooth_key)
                for t in (wi.targets or [])
                if getattr(t, "tooth_key", None)
            }
            if resolved_tooth_key and wi_teeth and resolved_tooth_key not in wi_teeth:
                raise HTTPException(
                    status_code=409,
                    detail=f"Tooth '{resolved_tooth_key}' does not match the selected procedure targets.",
                )

    if resolved_loc == "patient_file" and resolved_session is not None:
        raise HTTPException(
            status_code=409,
            detail="Cannot bind a care_session_id when storage_location='patient_file'.",
        )

    return (
        resolved_loc,
        NOTE_STORAGE_LABELS.get(resolved_loc) if resolved_loc else None,
        resolved_work_item_id,
        resolved_procedure_code,
        resolved_tooth_key,
        reviewed_content,
        resolved_reason,
        extra_missing,
    )


async def _validate_learn_clinic_info_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    cleaned_params: Dict[str, Any],
    require_complete: bool,
    warnings: List[str],
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[int], List[str]]:
    """Validate authored general clinic knowledge content, category, and absence of PII/injections."""
    extra_missing: List[str] = []
    raw_info = cleaned_params.get("info_text")
    clean_info: Optional[str] = None
    if raw_info in (None, ""):
        extra_missing.append("info_text")
        if "knowledge_content_required" not in warnings:
            warnings.append("knowledge_content_required")
    elif not isinstance(raw_info, str):
        raise HTTPException(status_code=422, detail="info_text must be a string.")
    else:
        trimmed = raw_info.strip()
        if not trimmed:
            extra_missing.append("info_text")
            if "knowledge_content_required" not in warnings:
                warnings.append("knowledge_content_required")
        elif len(trimmed) > 2000:
            raise HTTPException(
                status_code=422, detail="Clinic knowledge entry cannot exceed 2000 characters."
            )
        else:
            clean_info = trimmed
            cleaned_params["info_text"] = clean_info

    raw_cat = cleaned_params.get("category")
    norm_cat = normalize_knowledge_category(raw_cat)
    if norm_cat is None:
        raise HTTPException(
            status_code=422,
            detail="Knowledge category must be one of: general, pricing, hours, policy.",
        )
    cleaned_params["category"] = norm_cat

    if clean_info is not None:
        patient_names = list(
            (
                await db.execute(
                    select(models.Patient.name).where(
                        models.Patient.tenant_id == int(tenant_id),
                        models.Patient.is_deleted.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        content_err = detect_untrusted_or_pii_knowledge_content(
            clean_info, patient_names=patient_names
        )
        if content_err is not None:
            raise HTTPException(status_code=422, detail=content_err[1])

    if require_complete and extra_missing:
        raise HTTPException(
            status_code=422,
            detail="Clinic knowledge content (info_text) is required before confirmation.",
        )

    actor_id = int(current_user.id) if getattr(current_user, "id", None) is not None else None
    actor_name = _resolve_doctor_display_name(current_user)
    return clean_info, norm_cat, "confirmed_assistant", actor_name, actor_id, extra_missing


async def _validate_forget_info_target(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    cleaned_params: Dict[str, Any],
    require_complete: bool,
    check_availability: bool,
    allow_reviewed_provenance: bool,
    warnings: List[str],
) -> Tuple[
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[str],
    Optional[int],
    List[str],
]:
    """Validate forget_info item_id, ownership, source, and live snapshot consistency."""
    extra_missing: List[str] = []
    raw_item_id = cleaned_params.get("item_id")
    clean_item_id: Optional[str] = None
    if raw_item_id in (None, ""):
        extra_missing.append("item_id")
        if "knowledge_item_required" not in warnings:
            warnings.append("knowledge_item_required")
    elif not isinstance(raw_item_id, str):
        raise HTTPException(status_code=422, detail="item_id must be a string.")
    else:
        trimmed = raw_item_id.strip()
        if not trimmed:
            extra_missing.append("item_id")
            if "knowledge_item_required" not in warnings:
                warnings.append("knowledge_item_required")
        elif len(trimmed) > 128:
            raise HTTPException(status_code=422, detail="Invalid knowledge item_id.")
        else:
            clean_item_id = trimmed
            cleaned_params["item_id"] = clean_item_id

    if require_complete and extra_missing:
        raise HTTPException(
            status_code=422,
            detail="Exact knowledge item_id is required before confirmation.",
        )

    # Finished/replay paths with check_availability=False rely on stored reviewed snapshot
    if not check_availability and allow_reviewed_provenance:
        s_text = cleaned_params.get("snapshot_text")
        s_cat = cleaned_params.get("snapshot_category")
        s_src = cleaned_params.get("snapshot_source")
        s_ct = cleaned_params.get("snapshot_created_at")
        s_aname = cleaned_params.get("snapshot_actor_name")
        s_aid_raw = cleaned_params.get("snapshot_actor_id")
        s_aid: Optional[int] = None
        if s_aid_raw is not None and not isinstance(s_aid_raw, bool):
            try:
                s_aid = int(s_aid_raw)
            except (TypeError, ValueError):
                s_aid = None
        return (
            s_text if isinstance(s_text, str) else None,
            s_cat if isinstance(s_cat, str) else None,
            clean_item_id,
            s_src if isinstance(s_src, str) else None,
            s_ct if isinstance(s_ct, str) else None,
            s_aname if isinstance(s_aname, str) else None,
            s_aid,
            extra_missing,
        )

    if clean_item_id is None:
        return None, None, None, None, None, None, None, extra_missing

    ksvc = KnowledgeService(tenant_id)
    try:
        ksvc.require_real_store()
        live_item = ksvc.get_item(clean_item_id)
    except KnowledgePersistenceUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail="Persistent clinic knowledge store is unavailable.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="Failed to verify clinic knowledge entry against persistent storage.",
        ) from exc

    if live_item is None:
        if require_complete:
            raise HTTPException(
                status_code=409,
                detail="Knowledge item no longer exists in this clinic.",
            )
        if allow_reviewed_provenance:
            if "knowledge_target_missing" not in warnings:
                warnings.append("knowledge_target_missing")
            s_text = cleaned_params.get("snapshot_text")
            s_cat = cleaned_params.get("snapshot_category")
            s_src = cleaned_params.get("snapshot_source")
            s_ct = cleaned_params.get("snapshot_created_at")
            s_aname = cleaned_params.get("snapshot_actor_name")
            s_aid = cleaned_params.get("snapshot_actor_id")
            return (
                s_text if isinstance(s_text, str) else None,
                s_cat if isinstance(s_cat, str) else None,
                clean_item_id,
                s_src if isinstance(s_src, str) else None,
                s_ct if isinstance(s_ct, str) else None,
                s_aname if isinstance(s_aname, str) else None,
                int(s_aid) if isinstance(s_aid, int) and not isinstance(s_aid, bool) else None,
                extra_missing,
            )
        raise HTTPException(
            status_code=404,
            detail="Knowledge item not found in this clinic.",
        )

    own_err = validate_knowledge_item_ownership(live_item, current_user=current_user)
    if own_err is not None:
        raise HTTPException(status_code=403, detail=own_err[1])

    live_meta = live_item.get("metadata") if isinstance(live_item.get("metadata"), dict) else {}
    live_text = str(live_item.get("text") or "").strip()
    live_source = str(live_meta.get("source") or "").strip() or None
    live_created_at = str(live_meta.get("created_at") or "").strip() or None
    live_cat = str(live_meta.get("category") or "general").strip() or "general"
    live_actor_id: Optional[int] = None
    raw_actor = live_meta.get("actor_user_id")
    if raw_actor is not None and not isinstance(raw_actor, bool):
        try:
            live_actor_id = int(raw_actor)
        except (TypeError, ValueError):
            live_actor_id = None
    live_actor_name: Optional[str] = None
    if isinstance(live_meta.get("actor_username"), str) and live_meta["actor_username"].strip():
        live_actor_name = live_meta["actor_username"].strip()
    elif live_actor_id is not None:
        actor_row = (
            await db.execute(
                select(models.User).where(
                    models.User.id == live_actor_id,
                    models.User.tenant_id == int(tenant_id),
                )
            )
        ).scalars().first()
        live_actor_name = _resolve_doctor_display_name(actor_row)

    live_digest = KnowledgeService.compute_item_snapshot_digest(tenant_id, live_item)
    expected_digest = cleaned_params.get("snapshot_digest")
    if allow_reviewed_provenance and isinstance(expected_digest, str) and expected_digest:
        if expected_digest != live_digest:
            if require_complete:
                raise HTTPException(
                    status_code=409,
                    detail="Knowledge item changed since preview; please create a new draft.",
                )
            if "stale_knowledge_snapshot" not in warnings:
                warnings.append("stale_knowledge_snapshot")
    else:
        cleaned_params["snapshot_digest"] = live_digest
        cleaned_params["snapshot_text"] = live_text
        cleaned_params["snapshot_category"] = live_cat
        if live_source is not None:
            cleaned_params["snapshot_source"] = live_source
        if live_created_at is not None:
            cleaned_params["snapshot_created_at"] = live_created_at
        if live_actor_id is not None:
            cleaned_params["snapshot_actor_id"] = live_actor_id
        if live_actor_name is not None:
            cleaned_params["snapshot_actor_name"] = live_actor_name

    return (
        live_text,
        live_cat,
        clean_item_id,
        live_source,
        live_created_at,
        live_actor_name,
        live_actor_id,
        extra_missing,
    )


async def validate_action_target_and_authority(
    db: AsyncSession,
    *,
    current_user: models.User,
    tenant_id: int,
    conv: Optional[AssistantConversation],
    tool_name: str,
    params: Dict[str, Any],
    patient_id: Optional[int],
    care_session_id: Optional[int],
    require_complete: bool = False,
    auto_fill_patient_name: bool = False,
    check_care_session_open: bool = True,
    check_availability: bool = True,
    allow_reviewed_provenance: bool = False,
    verify_live_booking_provenance: bool = False,
    allow_price_list_selection: bool = False,
    check_write_rollout: bool = True,
    check_emergency: bool = True,
) -> ValidatedActionContext:
    """Revalidate ToolCatalog, RBAC, commercial capability, rollout, patient, and care-session scope.

    Composable across draft issuance, GET, PATCH, confirm, and T022/T023 ActionExecutor.
    """
    from backend.services.assistant_rollout_service import (
        evaluate_assistant_emergency_block,
        raise_assistant_rollout_http_error,
    )

    defn = tool_registry.get_definition(tool_name)
    if defn is None or tool_name not in APPROVED_CATALOG_TOOL_NAMES or not defn.is_write:
        raise HTTPException(
            status_code=403,
            detail=f"Tool '{tool_name}' is not an authorized write action.",
        )

    if (
        check_availability
        and getattr(defn, "availability_status", "available")
        == "unavailable_external_integration"
    ):
        raise HTTPException(
            status_code=409,
            detail="External integration is unavailable; action cannot be confirmed.",
        )

    executor = ToolExecutor(db, current_user)
    chat_perm_err = executor._permission_error("response")
    if chat_perm_err:
        raise HTTPException(
            status_code=403,
            detail=chat_perm_err.get("message", "ليس لديك صلاحية استخدام المساعد الذكي."),
        )

    perm_err = executor._permission_error(tool_name)
    if perm_err:
        raise HTTPException(
            status_code=403,
            detail=perm_err.get("message", "ليس لديك صلاحية لتنفيذ هذا الإجراء."),
        )

    cap_err = await executor._commercial_capability_error(tool_name)
    if cap_err:
        raise HTTPException(
            status_code=403,
            detail=cap_err.get("message", "الخدمة غير متاحة وفق الباقة الحالية."),
            headers=(
                {"X-Dentix-Error-Code": str(cap_err.get("error_code"))}
                if cap_err.get("error_code")
                else None
            ),
        )

    if check_emergency:
        emergency_err = await evaluate_assistant_emergency_block(db, tenant_id)
        if emergency_err is not None:
            raise_assistant_rollout_http_error(*emergency_err)

    if check_write_rollout:
        rollout_err = await executor._rollout_error(tool_name)
        if rollout_err:
            raise_assistant_rollout_http_error(
                str(rollout_err.get("error_code") or "rollout_restricted"),
                str(rollout_err.get("message") or "الميزة غير متاحة في مرحلة الإطلاق الحالية."),
            )

    if not isinstance(params, dict):
        raise HTTPException(status_code=422, detail="Draft parameters must be a JSON object.")

    cleaned_params = dict(params)
    if tool_name == "create_patient" and "name" in cleaned_params:
        raw_alias = cleaned_params.pop("name")
        if "patient_name" not in cleaned_params or cleaned_params["patient_name"] in (None, ""):
            cleaned_params["patient_name"] = raw_alias
        elif str(cleaned_params["patient_name"]).strip() != str(raw_alias or "").strip():
            raise HTTPException(
                status_code=422,
                detail="Conflicting name and patient_name parameters.",
            )

    schema_fields = set(defn.input_schema.model_fields.keys()) if defn.input_schema else set()
    allowed_keys = schema_fields if tool_name in KNOWLEDGE_TOOLS else (schema_fields | {"patient_id"})
    if allow_reviewed_provenance and tool_name in APPOINTMENT_BOOKING_TOOLS:
        allowed_keys = allowed_keys | {"clinic_timezone"}
    if allow_reviewed_provenance and tool_name == FORGET_KNOWLEDGE_TOOL:
        allowed_keys = allowed_keys | KNOWLEDGE_PROVENANCE_PARAM_KEYS
    for key in cleaned_params.keys():
        if key in _FORBIDDEN_PARAM_KEYS or key not in allowed_keys:
            raise HTTPException(
                status_code=422,
                detail=f"Unauthorized or unknown action parameter: {key}",
            )

    if tool_name in KNOWLEDGE_TOOLS and conv is not None and conv.kind == "patient":
        raise HTTPException(
            status_code=409,
            detail="General clinic knowledge actions cannot be executed inside a patient conversation.",
        )

    # Validate patient & conversation scope strictly (never retarget silently by name)
    resolved_patient_id = patient_id
    if conv is not None and conv.kind == "patient":
        if conv.patient_id is None:
            raise HTTPException(
                status_code=403,
                detail="Patient access is no longer available for this conversation.",
            )
        if resolved_patient_id is not None and int(resolved_patient_id) != int(conv.patient_id):
            raise HTTPException(
                status_code=409,
                detail="Action patient_id does not match the patient-bound conversation.",
            )
        resolved_patient_id = int(conv.patient_id)

    duplicate_candidates: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if tool_name in KNOWLEDGE_TOOLS:
        if (
            resolved_patient_id is not None
            or care_session_id is not None
            or cleaned_params.get("patient_id") is not None
        ):
            raise HTTPException(
                status_code=422,
                detail="Clinic knowledge actions cannot target a patient_id or care_session_id.",
            )
        resolved_patient = None
        resolved_session = None
    elif tool_name == "create_patient":
        actor_role = str(getattr(current_user, "role", "") or "").strip().lower()
        if not policy_engine.check_permission("patient_registration", actor_role):
            raise HTTPException(
                status_code=403,
                detail="Role is not allowed to register patients.",
            )
        if (
            resolved_patient_id is not None
            or care_session_id is not None
            or cleaned_params.get("patient_id") is not None
        ):
            raise HTTPException(
                status_code=422,
                detail="create_patient cannot target an existing patient_id or care_session_id.",
            )
        cleaned_params.pop("patient_id", None)

        # Normalize blank optional strings to None
        for opt_str_key in (
            "date_of_birth",
            "gender",
            "email",
            "address",
            "chief_complaint",
            "medical_history",
            "notes",
        ):
            if opt_str_key in cleaned_params and isinstance(cleaned_params[opt_str_key], str):
                stripped_opt = cleaned_params[opt_str_key].strip()
                cleaned_params[opt_str_key] = stripped_opt if stripped_opt else None

        if "patient_name" in cleaned_params and cleaned_params["patient_name"] is not None:
            if not isinstance(cleaned_params["patient_name"], str):
                raise HTTPException(status_code=422, detail="Invalid patient_name parameter.")
            clean_pn = cleaned_params["patient_name"].strip()
            if not clean_pn or "<" in clean_pn or ">" in clean_pn:
                raise HTTPException(status_code=422, detail="Invalid patient_name parameter.")
            cleaned_params["patient_name"] = clean_pn

        if "phone" in cleaned_params and cleaned_params["phone"] is not None:
            if not isinstance(cleaned_params["phone"], str):
                raise HTTPException(status_code=422, detail="Invalid phone parameter.")
            clean_ph = normalize_digits(cleaned_params["phone"].strip())
            if not clean_ph:
                raise HTTPException(status_code=422, detail="Invalid phone parameter.")
            ph_hash = patient_phone_search_hash(clean_ph)
            if not ph_hash or len(ph_hash) != 64:
                raise HTTPException(status_code=422, detail="Invalid phone parameter.")
            # Require a valid Egyptian phone or 10-15 digits
            digits_only = "".join(ch for ch in clean_ph if ch.isdigit())
            if len(digits_only) < 10 or len(digits_only) > 15:
                raise HTTPException(status_code=422, detail="Invalid phone parameter.")
            cleaned_params["phone"] = clean_ph

        raw_dob = cleaned_params.get("date_of_birth")
        raw_age = cleaned_params.get("age")
        parsed_dob: Optional[date] = None
        if raw_dob is not None:
            if not isinstance(raw_dob, str):
                raise HTTPException(status_code=422, detail="Invalid date_of_birth parameter.")
            dob_str = normalize_digits(raw_dob.strip())
            try:
                parsed_dob = date.fromisoformat(dob_str)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid date_of_birth parameter (expected YYYY-MM-DD)."
                ) from exc
            if parsed_dob > date.today() or parsed_dob.year < 1900:
                raise HTTPException(
                    status_code=422, detail="date_of_birth cannot be in the future or before 1900."
                )
            cleaned_params["date_of_birth"] = parsed_dob.isoformat()

        parsed_age: Optional[int] = None
        if raw_age is not None and raw_age != "":
            if isinstance(raw_age, bool):
                raise HTTPException(status_code=422, detail="Invalid age parameter.")
            try:
                parsed_age = int(normalize_digits(str(raw_age).strip()))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Invalid age parameter.") from exc
            if parsed_age < 0 or parsed_age > 120:
                raise HTTPException(
                    status_code=422, detail="age must be between 0 and 120."
                )
            if parsed_age == 0 and parsed_dob is None:
                raise HTTPException(
                    status_code=422, detail="age must be between 1 and 120."
                )
            cleaned_params["age"] = parsed_age

        if parsed_dob is not None:
            computed_dob_age = _calculate_age(parsed_dob)
            if computed_dob_age < 0 or computed_dob_age > 126:
                raise HTTPException(
                    status_code=422, detail="Invalid date_of_birth age range."
                )
            if parsed_age is not None and parsed_age != computed_dob_age:
                raise HTTPException(
                    status_code=422,
                    detail="Parameter age conflicts with date_of_birth.",
                )
            cleaned_params["age"] = computed_dob_age

        if cleaned_params.get("assigned_doctor_id") is not None:
            raw_doc_id = cleaned_params["assigned_doctor_id"]
            if isinstance(raw_doc_id, bool):
                raise HTTPException(status_code=422, detail="Invalid assigned_doctor_id.")
            try:
                doc_id = int(raw_doc_id)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Invalid assigned_doctor_id.") from exc
            if doc_id <= 0:
                raise HTTPException(status_code=422, detail="Invalid assigned_doctor_id.")
            if actor_role == "doctor" and doc_id != int(current_user.id):
                raise HTTPException(
                    status_code=403,
                    detail="Doctors can only assign newly registered patients to themselves.",
                )
            doc_row = (
                await db.execute(
                    select(models.User).where(
                        models.User.id == doc_id,
                        models.User.tenant_id == int(tenant_id),
                        models.User.is_active == True,  # noqa: E712
                        models.User.is_deleted == False,  # noqa: E712
                    )
                )
            ).scalars().first()
            if (
                doc_row is None
                or str(doc_row.role or "").strip().lower() not in DOCTOR_ELIGIBLE_ROLES
            ):
                raise HTTPException(
                    status_code=422,
                    detail="Invalid or unauthorized assigned_doctor_id for tenant.",
                )
            cleaned_params["assigned_doctor_id"] = doc_id

        if cleaned_params.get("default_price_list_id") is not None:
            raw_pl_id = cleaned_params["default_price_list_id"]
            if isinstance(raw_pl_id, bool):
                raise HTTPException(status_code=422, detail="Invalid default_price_list_id.")
            try:
                pl_id = int(raw_pl_id)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Invalid default_price_list_id.") from exc
            if pl_id <= 0:
                raise HTTPException(status_code=422, detail="Invalid default_price_list_id.")
            pl_row = (
                await db.execute(
                    select(models.PriceList).where(
                        models.PriceList.id == pl_id,
                        models.PriceList.tenant_id == int(tenant_id),
                        models.PriceList.is_active == True,  # noqa: E712
                    )
                )
            ).scalars().first()
            if pl_row is None:
                raise HTTPException(
                    status_code=422,
                    detail="Invalid or inactive default_price_list_id for tenant.",
                )
            cleaned_params["default_price_list_id"] = pl_id

        duplicate_candidates, dup_warnings = await find_authorized_patient_duplicate_candidates(
            db,
            current_user=current_user,
            tenant_id=tenant_id,
            patient_name=cleaned_params.get("patient_name"),
            phone=cleaned_params.get("phone"),
        )
        for w in dup_warnings:
            if w not in warnings:
                warnings.append(w)

        resolved_patient: Optional[models.Patient] = None
        resolved_session: Optional[models.CareSession] = None
    else:
        vis = get_visibility_service(db, current_user, tenant_id)
        requires_patient = (
            defn.input_schema is not None
            and "patient_name" in defn.input_schema.model_fields
            and defn.input_schema.model_fields["patient_name"].is_required()
        )
        if require_complete and requires_patient and resolved_patient_id is None:
            raise HTTPException(
                status_code=409,
                detail="Authoritative patient_id is required before confirming this action.",
            )

        # Validate param-level patient_id BEFORE any normalization so contradictions fail closed
        if "patient_id" in cleaned_params and cleaned_params["patient_id"] is not None:
            raw_p_in_params = cleaned_params["patient_id"]
            if isinstance(raw_p_in_params, bool):
                raise HTTPException(status_code=422, detail="Invalid patient_id parameter.")
            try:
                p_in_params = int(raw_p_in_params)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Invalid patient_id parameter.") from exc
            if resolved_patient_id is None or p_in_params != int(resolved_patient_id):
                raise HTTPException(
                    status_code=409,
                    detail="Parameter patient_id mismatches bound patient.",
                )
            cleaned_params["patient_id"] = p_in_params

        resolved_patient = None
        if resolved_patient_id is not None:
            resolved_patient = (
                await db.execute(
                    select(models.Patient).where(
                        models.Patient.id == int(resolved_patient_id),
                        models.Patient.tenant_id == tenant_id,
                        models.Patient.is_deleted.is_(False),
                    )
                )
            ).scalars().first()
            if resolved_patient is None:
                raise HTTPException(
                    status_code=404,
                    detail="Target patient no longer exists in this clinic.",
                )
            if not await vis.can_view_patient(resolved_patient.id):
                raise HTTPException(
                    status_code=403,
                    detail="Patient access is no longer available for this action.",
                )

            raw_pname = cleaned_params.get("patient_name")
            if isinstance(raw_pname, str) and raw_pname.strip():
                if not _patient_names_compatible(raw_pname, resolved_patient.name or ""):
                    raise HTTPException(
                        status_code=409,
                        detail="Parameter patient_name mismatches the bound authoritative patient.",
                    )
            elif auto_fill_patient_name and "patient_name" in schema_fields:
                cleaned_params["patient_name"] = resolved_patient.name

        # Check CareSession save location if bound
        resolved_session = None
        if care_session_id is not None:
            if tool_name not in CLINICAL_NATIVE_WRITE_TOOLS:
                raise HTTPException(
                    status_code=422,
                    detail="care_session_id is only valid for clinical write actions.",
                )
            resolved_session = (
                await db.execute(
                    select(models.CareSession).where(
                        models.CareSession.id == int(care_session_id),
                        models.CareSession.tenant_id == tenant_id,
                    )
                )
            ).scalars().first()
            if resolved_session is None:
                raise HTTPException(
                    status_code=404,
                    detail="Target clinical care session was not found.",
                )
            if resolved_patient_id is None or int(resolved_session.patient_id) != int(
                resolved_patient_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Target care_session_id does not belong to the bound patient.",
                )
            if tool_name != MEDICAL_NOTE_TOOL_NAME and check_care_session_open and resolved_session.status not in _ACTIVE_CARE_SESSION_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail=f"Target care session is '{resolved_session.status}' and cannot be modified directly.",
                )

    clinic_timezone: Optional[str] = None
    scheduled_at_local: Optional[str] = None
    duration_minutes: Optional[int] = None
    resolved_doctor_id: Optional[int] = None
    resolved_doctor_name: Optional[str] = None
    resolved_storage_location: Optional[str] = None
    resolved_storage_label: Optional[str] = None
    resolved_work_item_id: Optional[int] = None
    resolved_procedure_code: Optional[str] = None
    resolved_tooth_key: Optional[str] = None
    resolved_note_content: Optional[str] = None
    resolved_addendum_reason: Optional[str] = None
    resolved_amount: Optional[str] = None
    resolved_currency: Optional[str] = None
    resolved_payment_notes: Optional[str] = None
    resolved_current_due: Optional[str] = None
    resolved_treatment_procedure: Optional[str] = None
    resolved_treatment_status: Optional[str] = None
    resolved_treatment_cost: Optional[str] = None
    resolved_treatment_diagnosis: Optional[str] = None
    resolved_tooth_condition: Optional[str] = None
    resolved_clinical_notes: Optional[str] = None
    resolved_knowledge_text: Optional[str] = None
    resolved_knowledge_category: Optional[str] = None
    resolved_knowledge_item_id: Optional[str] = None
    resolved_knowledge_source: Optional[str] = None
    resolved_knowledge_created_at: Optional[str] = None
    resolved_knowledge_actor_name: Optional[str] = None
    resolved_knowledge_actor_id: Optional[int] = None
    extra_missing_fields: List[str] = []
    if tool_name in APPOINTMENT_BOOKING_TOOLS:
        (
            clinic_timezone,
            scheduled_at_local,
            duration_minutes,
            resolved_doctor_id,
            resolved_doctor_name,
        ) = await _validate_appointment_booking_target(
            db,
            current_user=current_user,
            tenant_id=tenant_id,
            schema_fields=schema_fields,
            cleaned_params=cleaned_params,
            resolved_patient=resolved_patient,
            require_complete=require_complete,
            allow_reviewed_provenance=allow_reviewed_provenance,
            verify_live_booking_provenance=verify_live_booking_provenance,
            allow_price_list_selection=allow_price_list_selection,
            warnings=warnings,
        )
    elif tool_name == MEDICAL_NOTE_TOOL_NAME:
        (
            resolved_storage_location,
            resolved_storage_label,
            resolved_work_item_id,
            resolved_procedure_code,
            resolved_tooth_key,
            resolved_note_content,
            resolved_addendum_reason,
            extra_missing_fields,
        ) = await _validate_medical_note_target(
            db,
            tenant_id=tenant_id,
            schema_fields=schema_fields,
            cleaned_params=cleaned_params,
            resolved_patient=resolved_patient,
            resolved_session=resolved_session,
            require_complete=require_complete,
            check_care_session_open=check_care_session_open,
            allow_reviewed_provenance=allow_reviewed_provenance,
            warnings=warnings,
        )
    elif tool_name == PAYMENT_TOOL_NAME:
        (
            resolved_amount,
            resolved_currency,
            resolved_payment_notes,
            resolved_current_due,
        ) = await _validate_create_payment_target(
            db,
            current_user=current_user,
            tenant_id=tenant_id,
            schema_fields=schema_fields,
            cleaned_params=cleaned_params,
            resolved_patient=resolved_patient,
            require_complete=require_complete,
            warnings=warnings,
        )
    elif tool_name in TREATMENT_TOOLS:
        (
            resolved_treatment_procedure,
            resolved_treatment_status,
            resolved_treatment_cost,
            resolved_currency,
            resolved_treatment_diagnosis,
            resolved_clinical_notes,
            resolved_tooth_key,
            extra_missing_fields,
        ) = await _validate_add_treatment_target(
            db,
            current_user=current_user,
            schema_fields=schema_fields,
            cleaned_params=cleaned_params,
            resolved_patient=resolved_patient,
            require_complete=require_complete,
            allow_reviewed_provenance=allow_reviewed_provenance,
            warnings=warnings,
        )
    elif tool_name == TOOTH_STATUS_TOOL_NAME:
        (
            resolved_tooth_key,
            resolved_tooth_condition,
            resolved_clinical_notes,
            extra_missing_fields,
        ) = await _validate_update_tooth_status_target(
            db,
            current_user=current_user,
            schema_fields=schema_fields,
            cleaned_params=cleaned_params,
            resolved_patient=resolved_patient,
            require_complete=require_complete,
            allow_reviewed_provenance=allow_reviewed_provenance,
            warnings=warnings,
        )
    elif tool_name == LEARN_KNOWLEDGE_TOOL:
        (
            resolved_knowledge_text,
            resolved_knowledge_category,
            resolved_knowledge_source,
            resolved_knowledge_actor_name,
            resolved_knowledge_actor_id,
            extra_missing_fields,
        ) = await _validate_learn_clinic_info_target(
            db,
            current_user=current_user,
            tenant_id=tenant_id,
            cleaned_params=cleaned_params,
            require_complete=require_complete,
            warnings=warnings,
        )
    elif tool_name == FORGET_KNOWLEDGE_TOOL:
        (
            resolved_knowledge_text,
            resolved_knowledge_category,
            resolved_knowledge_item_id,
            resolved_knowledge_source,
            resolved_knowledge_created_at,
            resolved_knowledge_actor_name,
            resolved_knowledge_actor_id,
            extra_missing_fields,
        ) = await _validate_forget_info_target(
            db,
            current_user=current_user,
            tenant_id=tenant_id,
            cleaned_params=cleaned_params,
            require_complete=require_complete,
            check_availability=check_availability,
            allow_reviewed_provenance=allow_reviewed_provenance,
            warnings=warnings,
        )

    # Validate against canonical Pydantic input_schema
    missing_fields: List[str] = []
    if defn.input_schema is not None:
        schema_params = {
            k: v
            for k, v in cleaned_params.items()
            if k in schema_fields and v is not None
        }
        try:
            defn.input_schema.model_validate(schema_params)
        except ValidationError as exc:
            if require_complete:
                raise HTTPException(
                    status_code=422,
                    detail="Action draft parameters failed canonical tool schema validation.",
                ) from exc
            non_missing = [e for e in exc.errors() if e.get("type") != "missing"]
            if non_missing:
                raise HTTPException(
                    status_code=422,
                    detail="Action draft parameters failed canonical tool schema validation.",
                ) from exc
        for fname, finfo in defn.input_schema.model_fields.items():
            if finfo.is_required() and (
                fname not in cleaned_params or cleaned_params[fname] in (None, "")
            ):
                missing_fields.append(fname)
        if (
            tool_name in APPOINTMENT_BOOKING_TOOLS
            and resolved_doctor_id is None
            and "doctor_id" not in missing_fields
        ):
            missing_fields.append("doctor_id")
        for extra_mf in extra_missing_fields:
            if extra_mf not in missing_fields:
                missing_fields.append(extra_mf)
        if require_complete and missing_fields:
            raise HTTPException(
                status_code=422,
                detail="Action draft has missing required parameters.",
            )

    missing_count = len(missing_fields)
    return ValidatedActionContext(
        tool_name=tool_name,
        params=cleaned_params,
        missing_fields_count=missing_count,
        patient=resolved_patient,
        care_session=resolved_session,
        patient_id=resolved_patient.id if resolved_patient is not None else None,
        care_session_id=resolved_session.id if resolved_session is not None else None,
        missing_fields=missing_fields,
        warnings=warnings,
        duplicate_candidates=duplicate_candidates,
        clinic_timezone=clinic_timezone,
        scheduled_at_local=scheduled_at_local,
        duration_minutes=duration_minutes,
        doctor_id=resolved_doctor_id,
        doctor_name=resolved_doctor_name,
        storage_location=resolved_storage_location,
        storage_location_label=resolved_storage_label,
        work_item_id=resolved_work_item_id,
        procedure_code=resolved_procedure_code,
        tooth_key=resolved_tooth_key,
        reviewed_note_content=resolved_note_content,
        addendum_reason=resolved_addendum_reason,
        amount=resolved_amount,
        currency=resolved_currency,
        payment_notes=resolved_payment_notes,
        current_patient_due=resolved_current_due,
        treatment_procedure=resolved_treatment_procedure,
        treatment_status=resolved_treatment_status,
        treatment_cost=resolved_treatment_cost,
        treatment_diagnosis=resolved_treatment_diagnosis,
        tooth_condition=resolved_tooth_condition,
        clinical_notes=resolved_clinical_notes,
        knowledge_text=resolved_knowledge_text,
        knowledge_category=resolved_knowledge_category,
        knowledge_item_id=resolved_knowledge_item_id,
        knowledge_source=resolved_knowledge_source,
        knowledge_created_at=resolved_knowledge_created_at,
        knowledge_actor_name=resolved_knowledge_actor_name,
        knowledge_actor_id=resolved_knowledge_actor_id,
    )


def _clear_legacy_state_manager_if_matching(
    tenant_id: int, user_id: int, action_id: str
) -> None:
    try:
        from backend.ai.agent.state_manager import state_manager

        sess = state_manager.get_session(tenant_id, user_id)
        pending = sess.pending_confirmation
        if isinstance(pending, dict) and pending.get("action_id") in (None, action_id):
            state_manager.update_session(tenant_id, user_id, {"pending_confirmation": None})
    except Exception:
        pass


class AssistantActionsService:
    """Owner- and tenant-scoped service for action draft GET, PATCH, confirm, and cancel."""

    def __init__(
        self,
        db: AsyncSession,
        current_user: models.User,
        *,
        tenant_id: Optional[int] = None,
        writer_registry: Optional[Any] = None,
        fresh_session_factory: Optional[Any] = None,
    ) -> None:
        self.db = db
        self.user = current_user
        self.tenant_id, self.user_id = _require_tenant_and_user(current_user, tenant_id)
        self.writer_registry = writer_registry
        self.fresh_session_factory = fresh_session_factory

    async def _discover_action_identity(
        self, action_or_draft_id: str
    ) -> Tuple[str, str, bool]:
        """Resolve (conversation_id, canonical_action_id, matched_specific_draft_row) under RLS."""
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        stmt = (
            select(
                AssistantActionDraft.conversation_id,
                AssistantActionDraft.action_id,
                AssistantActionDraft.id,
            )
            .where(
                AssistantActionDraft.tenant_id == self.tenant_id,
                AssistantActionDraft.owner_user_id == self.user_id,
                or_(
                    AssistantActionDraft.action_id == action_or_draft_id,
                    AssistantActionDraft.id == action_or_draft_id,
                ),
            )
            .order_by(AssistantActionDraft.version.desc())
        )
        rows = (await self.db.execute(stmt)).all()
        if not rows:
            raise HTTPException(status_code=404, detail="Action draft not found")
        conv_id, action_id, _ = rows[0]
        matched_specific_draft = any(
            row_id == action_or_draft_id and row_aid != action_or_draft_id
            for _, row_aid, row_id in rows
        )
        return str(conv_id), str(action_id), matched_specific_draft

    async def _lock_conversation_and_drafts(
        self,
        *,
        conversation_id: str,
        action_id: str,
        for_update: bool,
    ) -> Tuple[AssistantConversation, List[AssistantActionDraft]]:
        """Acquire Conversation -> ActionDrafts (ordered by id ASC) matching T015/T020 lock order."""
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        now = _utcnow()
        conv_stmt = (
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == self.tenant_id,
                AssistantConversation.owner_user_id == self.user_id,
            )
            .execution_options(populate_existing=True)
        )
        if for_update:
            conv_stmt = conv_stmt.with_for_update()
        conv = (await self.db.execute(conv_stmt)).scalars().first()
        tombstone = (
            await self.db.execute(
                select(AssistantDeletionRecord.id).where(
                    AssistantDeletionRecord.tenant_id == self.tenant_id,
                    AssistantDeletionRecord.owner_user_id == self.user_id,
                    AssistantDeletionRecord.conversation_id == conversation_id,
                )
            )
        ).first()
        if (
            conv is None
            or tombstone is not None
            or conv.deleted_at is not None
            or (_as_utc(conv.expires_at) or now) <= now
        ):
            raise HTTPException(status_code=404, detail="Action draft not found")

        drafts_stmt = (
            select(AssistantActionDraft)
            .where(
                AssistantActionDraft.conversation_id == conv.id,
                AssistantActionDraft.tenant_id == self.tenant_id,
                AssistantActionDraft.owner_user_id == self.user_id,
            )
            .order_by(AssistantActionDraft.id.asc())
            .execution_options(populate_existing=True)
        )
        if for_update:
            drafts_stmt = drafts_stmt.with_for_update()
        all_conv_drafts = list((await self.db.execute(drafts_stmt)).scalars().all())
        action_drafts = sorted(
            [d for d in all_conv_drafts if d.action_id == action_id],
            key=lambda d: int(d.version),
            reverse=True,
        )
        if not action_drafts:
            raise HTTPException(status_code=404, detail="Action draft not found")
        return conv, action_drafts

    async def _lock_conversation_and_drafts_for_settlement(
        self,
        *,
        conversation_id: str,
        action_id: str,
        draft_version: int,
    ) -> Tuple[AssistantConversation, List[AssistantActionDraft]]:
        """Internal phase-2 lock for an ALREADY-CLAIMED two-phase execution.

        A prior claim must settle even when the conversation was soft-deleted,
        expired, tombstoned or content-purged in the meantime.  Unlike
        `_lock_conversation_and_drafts` (new execution / public access), this
        helper deliberately does not reject deleted_at/expires_at/tombstone and
        does not decrypt draft parameters.  It preserves the exact
        tenant + owner + conversation + action + version binding and the
        conversation -> drafts (id ASC) lock order.  It is a narrow internal
        finalization path only: no new authorization and no public read or
        replay of purged content.
        """
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        conv_stmt = (
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == self.tenant_id,
                AssistantConversation.owner_user_id == self.user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        conv = (await self.db.execute(conv_stmt)).scalars().first()
        if conv is None:
            raise HTTPException(status_code=404, detail="Action draft not found")
        drafts_stmt = (
            select(AssistantActionDraft)
            .where(
                AssistantActionDraft.conversation_id == conv.id,
                AssistantActionDraft.tenant_id == self.tenant_id,
                AssistantActionDraft.owner_user_id == self.user_id,
            )
            .order_by(AssistantActionDraft.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        all_conv_drafts = list((await self.db.execute(drafts_stmt)).scalars().all())
        action_drafts = sorted(
            [
                d
                for d in all_conv_drafts
                if d.action_id == action_id and int(d.version) == int(draft_version)
            ],
            key=lambda d: int(d.version),
            reverse=True,
        )
        if not action_drafts:
            raise HTTPException(status_code=404, detail="Action draft not found")
        return conv, action_drafts

    async def _materialize_group_for_preview(
        self,
        *,
        conv: AssistantConversation,
        target: AssistantActionDraft,
    ) -> AssistantActionDraft:
        """Issue receipt-bound dependent versions before previewing, without confirming anything."""
        if not target.group_id and not target.depends_on_action_id:
            return target
        stmt = select(AssistantActionDraft).where(
            AssistantActionDraft.tenant_id == self.tenant_id,
            AssistantActionDraft.owner_user_id == self.user_id,
            AssistantActionDraft.conversation_id == conv.id,
        )
        if target.group_id:
            stmt = stmt.where(AssistantActionDraft.group_id == target.group_id)
        else:
            related = [target.action_id]
            if target.depends_on_action_id:
                related.append(target.depends_on_action_id)
            stmt = stmt.where(AssistantActionDraft.action_id.in_(related))
        rows = list((await self.db.execute(stmt)).scalars().all())
        if not rows:
            return target
        before = {(r.action_id, int(r.version)) for r in rows}
        refreshed = await refresh_group_dependencies(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            drafts=rows,
            cipher=_require_cipher(),
        )
        changed = any(
            (r.action_id, int(r.version)) not in before for r in refreshed
        )
        if not changed:
            return target
        await self.db.commit()
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        latest = await _latest_draft_for_action(
            self.db,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            action_id=target.action_id,
            conversation_id=conv.id,
        )
        return latest or target

    async def get_action_draft(self, action_or_draft_id: str) -> AssistantActionDraftPreview:
        """Return an authorized preview of the action draft without sliding expiry or renewing challenges."""
        cipher = _require_cipher()
        conv_id, action_id, matched_specific_draft = await self._discover_action_identity(
            action_or_draft_id
        )
        conv, action_drafts = await self._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=False
        )
        target = (
            next((d for d in action_drafts if d.id == action_or_draft_id), action_drafts[0])
            if matched_specific_draft
            else action_drafts[0]
        )
        target = await self._materialize_group_for_preview(conv=conv, target=target)

        # Read decrypted params + verify digest, then revalidate live authority/visibility/save location
        try:
            params = read_assistant_draft_parameters(target, cipher=cipher)
        except (EncryptionError, DecryptionError) as exc:
            raise HTTPException(
                status_code=503, detail="Action draft parameters cannot be decrypted."
            ) from exc

        exec_row = (
            await self.db.execute(
                select(AssistantExecution).where(
                    AssistantExecution.tenant_id == self.tenant_id,
                    AssistantExecution.owner_user_id == self.user_id,
                    AssistantExecution.action_id == target.action_id,
                    AssistantExecution.draft_version == int(target.version),
                )
            )
        ).scalars().first()
        check_now = _utcnow()
        deadline_utc = effective_confirmation_deadline(target)
        is_unexpired_mutable = (
            target.state in _MUTABLE_DRAFT_STATES
            and target.invalidated_at is None
            and not (target.state == "ready" and (deadline_utc is None or deadline_utc <= check_now))
        )

        validated = await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            tool_name=target.tool_name,
            params=params,
            patient_id=target.patient_id,
            care_session_id=target.care_session_id,
            require_complete=False,
            check_care_session_open=is_unexpired_mutable,
            check_availability=is_unexpired_mutable if target.tool_name == FORGET_KNOWLEDGE_TOOL else False,
            allow_reviewed_provenance=True,
            check_write_rollout=(exec_row is None),
            check_emergency=True,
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
            if created_pid is not None:
                vis = get_visibility_service(self.db, self.user, self.tenant_id)
                if not await vis.can_view_patient(created_pid):
                    raise HTTPException(
                        status_code=403,
                        detail="Patient access is no longer available for this action.",
                    )
        is_done = exec_row is not None or target.state in _FINISHED_DRAFT_STATES
        resolution = await resolve_draft_dependency(
            self.db,
            draft=target,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            current_user=self.user,
            conversation_id=conv.id,
        )
        dependency_status = resolution.status
        if (
            dependency_status == "satisfied"
            and resolution.resolved_patient_id is not None
            and target.patient_id is not None
            and int(target.patient_id) != int(resolution.resolved_patient_id)
        ):
            dependency_status = "blocked_conflict"
        return build_action_draft_preview(
            target,
            now=check_now,
            patient_name=validated.patient.name if validated.patient is not None else None,
            cipher=cipher,
            execution=exec_row,
            dependency_status=dependency_status,
            dependency_message=_dependency_message(dependency_status),
            resolved_patient_id=resolution.resolved_patient_id,
            missing_fields=[] if is_done else validated.missing_fields,
            warnings=[] if is_done else validated.warnings,
            duplicate_candidates=[] if is_done else validated.duplicate_candidates,
            clinic_timezone=validated.clinic_timezone,
            scheduled_at_local=validated.scheduled_at_local,
            duration_minutes=validated.duration_minutes,
            doctor_id=validated.doctor_id,
            doctor_name=validated.doctor_name,
            storage_location=validated.storage_location,
            storage_location_label=validated.storage_location_label,
            work_item_id=validated.work_item_id,
            procedure_code=validated.procedure_code,
            tooth_key=validated.tooth_key,
            reviewed_note_content=validated.reviewed_note_content,
            addendum_reason=validated.addendum_reason,
            amount=validated.amount,
            currency=validated.currency,
            payment_notes=validated.payment_notes,
            current_patient_due=validated.current_patient_due,
            treatment_procedure=validated.treatment_procedure,
            treatment_status=validated.treatment_status,
            treatment_cost=validated.treatment_cost,
            treatment_diagnosis=validated.treatment_diagnosis,
            tooth_condition=validated.tooth_condition,
            clinical_notes=validated.clinical_notes,
            knowledge_text=validated.knowledge_text,
            knowledge_category=validated.knowledge_category,
            knowledge_item_id=validated.knowledge_item_id,
            knowledge_source=validated.knowledge_source,
            knowledge_created_at=validated.knowledge_created_at,
            knowledge_actor_name=validated.knowledge_actor_name,
            knowledge_actor_id=validated.knowledge_actor_id,
        )

    async def patch_action_draft(
        self,
        action_or_draft_id: str,
        payload: ActionDraftPatchRequest,
    ) -> AssistantActionDraftPreview:
        """Edit an active draft version inside a transaction, creating version+1 and superseding old authority."""
        cipher = _require_cipher()
        conv_id, action_id, matched_specific_draft = await self._discover_action_identity(
            action_or_draft_id
        )
        conv, action_drafts = await self._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        now = _utcnow()
        latest = action_drafts[0]

        if matched_specific_draft and latest.id != action_or_draft_id:
            raise HTTPException(
                status_code=409,
                detail="Stale action draft reference; review the latest version before editing.",
            )

        try:
            current_params = read_assistant_draft_parameters(latest, cipher=cipher)
        except (EncryptionError, DecryptionError) as exc:
            raise HTTPException(
                status_code=503, detail="Action draft parameters cannot be decrypted."
            ) from exc

        # Narrow exception to the ONLY retryable terminal case: a dependent, grouped
        # appointment whose exact current version ended in an effect-free slot conflict.
        # The failed draft and its receipt stay immutable; a new version gets fresh,
        # independently reviewed authority and can never reuse the old receipt/challenge.
        repairable_receipt = await _find_effect_free_slot_conflict_receipt(
            self.db,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            draft=latest,
            conversation_id=conv.id,
        )
        is_conflict_repair = repairable_receipt is not None

        if is_conflict_repair:
            if int(payload.version) != int(latest.version):
                raise HTTPException(
                    status_code=409,
                    detail="Stale draft version; please review the latest version.",
                )
            changed_booking_fields = {
                key for key in (payload.parameters or {}) if key in _REPAIRABLE_BOOKING_FIELDS
            }
            if not changed_booking_fields:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "A conflicting appointment step needs an explicit change to its booking "
                        "fields (date, time, duration, doctor_id or price_list_id) before a new "
                        "reviewed version can be issued."
                    ),
                )
            if all(
                key in current_params and current_params[key] == (payload.parameters or {})[key]
                for key in changed_booking_fields
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Booking fields were not changed; the conflicting slot is unchanged.",
                )
        else:
            # All other terminal actions, executions and unknown outcomes stay non-retryable.
            if latest.state in ("executing", "succeeded", "failed", "uncertain"):
                raise HTTPException(
                    status_code=409,
                    detail=f"Action draft is '{latest.state}' and cannot be edited.",
                )
            existing_exec = (
                await self.db.execute(
                    select(AssistantExecution.state).where(
                        AssistantExecution.tenant_id == self.tenant_id,
                        AssistantExecution.owner_user_id == self.user_id,
                        AssistantExecution.action_id == latest.action_id,
                        AssistantExecution.draft_version == int(latest.version),
                    )
                )
            ).scalar_one_or_none()
            if existing_exec is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Action draft is '{existing_exec}' and cannot be edited.",
                )
            if latest.state in ("cancelled", "expired", "superseded") or latest.invalidated_at is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Action draft is '{latest.state}' and cannot be edited.",
                )
            deadline_utc = effective_confirmation_deadline(latest)
            if latest.state == "ready" and (deadline_utc is None or deadline_utc <= now):
                raise HTTPException(
                    status_code=409,
                    detail="Action draft confirmation has expired; prepare a new draft.",
                )
            if int(payload.version) != int(latest.version):
                raise HTTPException(
                    status_code=409,
                    detail="Stale draft version; please review the latest version.",
                )

        # Verify current authority to review the existing draft and its current patient/target
        # BEFORE carrying forward protected parameters or allowing any retargeting.
        await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            tool_name=latest.tool_name,
            params=current_params,
            patient_id=latest.patient_id,
            care_session_id=latest.care_session_id,
            require_complete=False,
            check_care_session_open=False,
            allow_reviewed_provenance=True,
        )

        if latest.tool_name in APPOINTMENT_BOOKING_TOOLS and isinstance(
            payload.parameters, dict
        ) and "clinic_timezone" in payload.parameters:
            raise HTTPException(
                status_code=422,
                detail="clinic_timezone is server-managed and cannot be modified directly.",
            )
        if latest.tool_name in KNOWLEDGE_TOOLS and isinstance(payload.parameters, dict):
            forbidden_k = sorted(
                set(payload.parameters.keys()) & KNOWLEDGE_PROVENANCE_PARAM_KEYS
            )
            if forbidden_k:
                raise HTTPException(
                    status_code=422,
                    detail="Knowledge snapshot provenance fields are server-managed and cannot be modified directly.",
                )

        merged_params = dict(current_params)
        if latest.tool_name in APPOINTMENT_BOOKING_TOOLS:
            merged_params.pop("clinic_timezone", None)
        if latest.tool_name == FORGET_KNOWLEDGE_TOOL:
            for k_prov in KNOWLEDGE_PROVENANCE_PARAM_KEYS:
                merged_params.pop(k_prov, None)
        if payload.parameters is not None:
            if not isinstance(payload.parameters, dict):
                raise HTTPException(status_code=422, detail="parameters must be a JSON object.")
            merged_params.update(payload.parameters)

        fields_set = payload.model_fields_set
        target_patient_id = (
            payload.patient_id if "patient_id" in fields_set else latest.patient_id
        )
        patient_changed = (
            "patient_id" in fields_set and target_patient_id != latest.patient_id
        )
        if (
            latest.depends_on_action_id or latest.depends_on_draft_id
        ) and patient_changed:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Dependent action patient target is bound to its prerequisite receipt "
                    "and cannot be retargeted."
                ),
            )

        if "care_session_id" in fields_set:
            target_care_session_id = payload.care_session_id
        elif patient_changed:
            # Changing patient invalidates any previous patient's care_session_id unless explicitly rebound
            if latest.care_session_id is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Changing patient requires updating or clearing care_session_id explicitly.",
                )
            target_care_session_id = None
        else:
            target_care_session_id = latest.care_session_id

        explicit_params = payload.parameters or {}
        patient_name_explicitly_sent = "patient_name" in explicit_params
        patient_id_in_params_explicitly_sent = "patient_id" in explicit_params
        if (
            latest.tool_name == PAYMENT_TOOL_NAME
            and target_patient_id is None
            and patient_name_explicitly_sent
            and explicit_params.get("patient_name") not in (None, "")
        ):
            raise HTTPException(
                status_code=422,
                detail="Payment patient target must be bound via an authoritative patient_id selection.",
            )
        if (
            "care_session_id" in fields_set
            and payload.care_session_id is None
            and "storage_location" not in explicit_params
            and merged_params.get("storage_location")
            in ("care_session", "session_procedure", "session_addendum")
        ):
            merged_params.pop("storage_location", None)
        if patient_changed:
            # Allow explicit authoritative patient_id retarget to replace inherited patient_name/patient_id,
            # while preserving explicitly supplied parameter values so contradictions fail closed.
            if not patient_name_explicitly_sent:
                merged_params.pop("patient_name", None)
            if not patient_id_in_params_explicitly_sent:
                merged_params.pop("patient_id", None)

        validated = await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            tool_name=latest.tool_name,
            params=merged_params,
            patient_id=target_patient_id,
            care_session_id=target_care_session_id,
            require_complete=False,
            auto_fill_patient_name=patient_changed,
            allow_price_list_selection=True,
        )

        # Ensure patient-requiring tools with unresolved patient_id remain 'collecting'
        defn = tool_registry.get_definition(latest.tool_name)
        requires_patient = (
            latest.tool_name != "create_patient"
            and defn is not None
            and defn.input_schema is not None
            and "patient_name" in defn.input_schema.model_fields
            and defn.input_schema.model_fields["patient_name"].is_required()
        )
        has_blocking_warning = any(
            w in ALL_BLOCKING_ACTION_WARNINGS for w in validated.warnings
        )
        can_be_ready = (
            validated.missing_fields_count == 0
            and (not requires_patient or validated.patient_id is not None)
            and not has_blocking_warning
        )
        new_state = "ready" if can_be_ready else "collecting"
        new_expires_at = (
            now + timedelta(minutes=CONFIRMATION_TTL_MINUTES)
            if new_state == "ready"
            else default_conversation_expires_at()
        )
        new_version = int(latest.version) + 1

        # A normal edit supersedes its old version. A conflict repair must leave the failed
        # draft and its receipt untouched so failed history stays truthful and the old
        # receipt/challenge can never authorize the newly issued version.
        if not is_conflict_repair:
            latest.state = "superseded"
            latest.invalidated_at = now
            await self.db.flush()

        new_draft = store_assistant_action_draft(
            self.db,  # type: ignore[arg-type]
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conv.id,
            action_id=latest.action_id,
            group_id=latest.group_id,
            step_index=latest.step_index,
            depends_on_draft_id=latest.depends_on_draft_id,
            depends_on_action_id=latest.depends_on_action_id,
            tool_name=latest.tool_name,
            tool_version=latest.tool_version or "1",
            patient_id=validated.patient_id,
            care_session_id=validated.care_session_id,
            parameters=validated.params,
            state=new_state,
            version=new_version,
            missing_fields_count=validated.missing_fields_count,
            expires_at=new_expires_at,
            created_at=now,
            cipher=cipher,
        )
        conv.version = int(conv.version or 1) + 1
        await self.db.commit()
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        await self.db.refresh(new_draft)
        _clear_legacy_state_manager_if_matching(self.tenant_id, self.user_id, latest.action_id)

        resolution = await resolve_draft_dependency(
            self.db,
            draft=new_draft,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            current_user=self.user,
            conversation_id=conv.id,
        )
        dependency_status = resolution.status
        if (
            dependency_status == "satisfied"
            and resolution.resolved_patient_id is not None
            and new_draft.patient_id is not None
            and int(new_draft.patient_id) != int(resolution.resolved_patient_id)
        ):
            dependency_status = "blocked_conflict"

        return build_action_draft_preview(
            new_draft,
            now=now,
            patient_name=validated.patient.name if validated.patient is not None else None,
            cipher=cipher,
            missing_fields=validated.missing_fields,
            warnings=validated.warnings,
            duplicate_candidates=validated.duplicate_candidates,
            clinic_timezone=validated.clinic_timezone,
            scheduled_at_local=validated.scheduled_at_local,
            duration_minutes=validated.duration_minutes,
            doctor_id=validated.doctor_id,
            doctor_name=validated.doctor_name,
            storage_location=validated.storage_location,
            storage_location_label=validated.storage_location_label,
            work_item_id=validated.work_item_id,
            procedure_code=validated.procedure_code,
            tooth_key=validated.tooth_key,
            reviewed_note_content=validated.reviewed_note_content,
            addendum_reason=validated.addendum_reason,
            amount=validated.amount,
            currency=validated.currency,
            payment_notes=validated.payment_notes,
            current_patient_due=validated.current_patient_due,
            treatment_procedure=validated.treatment_procedure,
            treatment_status=validated.treatment_status,
            treatment_cost=validated.treatment_cost,
            treatment_diagnosis=validated.treatment_diagnosis,
            tooth_condition=validated.tooth_condition,
            clinical_notes=validated.clinical_notes,
            knowledge_text=validated.knowledge_text,
            knowledge_category=validated.knowledge_category,
            knowledge_item_id=validated.knowledge_item_id,
            knowledge_source=validated.knowledge_source,
            knowledge_created_at=validated.knowledge_created_at,
            knowledge_actor_name=validated.knowledge_actor_name,
            knowledge_actor_id=validated.knowledge_actor_id,
            dependency_status=dependency_status,
            dependency_message=_dependency_message(dependency_status),
            resolved_patient_id=resolution.resolved_patient_id,
        )

    async def _validate_locked_draft_for_confirmation(
        self,
        *,
        action_or_draft_id: str,
        payload: ActionDraftConfirmRequest,
        conv: AssistantConversation,
        action_drafts: List[AssistantActionDraft],
        matched_specific_draft: bool,
        now: Optional[datetime] = None,
        cipher: Optional[AssistantContentEncryption] = None,
    ) -> Tuple[
        AssistantConversation,
        AssistantActionDraft,
        ValidatedActionContext,
        AssistantContentEncryption,
        bool,
    ]:
        active_cipher = cipher or _require_cipher()
        check_now = _as_utc(now) or _utcnow()
        latest = action_drafts[0]

        if matched_specific_draft and latest.id != action_or_draft_id:
            raise HTTPException(
                status_code=409,
                detail="Stale action draft reference; review the latest version.",
            )
        if int(payload.version) != int(latest.version):
            raise HTTPException(
                status_code=409,
                detail="Stale action draft version; review the latest version.",
            )

        if latest.state == "collecting":
            raise HTTPException(
                status_code=409,
                detail="Action draft is incomplete and not ready for confirmation.",
            )
        if latest.state in ("cancelled", "superseded", "expired"):
            raise HTTPException(
                status_code=409,
                detail=f"Action draft is '{latest.state}' and cannot be confirmed.",
            )
        if latest.state in ("executing", "succeeded", "failed", "uncertain"):
            raise HTTPException(
                status_code=409,
                detail=f"Action draft is already in state '{latest.state}'.",
            )
        if latest.state != "ready" or latest.invalidated_at is not None:
            raise HTTPException(
                status_code=409,
                detail="Action draft is not in an active confirmable state.",
            )

        expires_utc = effective_confirmation_deadline(latest)
        if expires_utc is None or expires_utc <= check_now:
            raise HTTPException(
                status_code=409,
                detail="Action draft confirmation has expired.",
            )

        try:
            params = read_assistant_draft_parameters(latest, cipher=active_cipher)
        except (EncryptionError, DecryptionError) as exc:
            raise HTTPException(
                status_code=503, detail="Action draft parameters cannot be decrypted."
            ) from exc

        if compute_payload_digest(params) != latest.payload_digest:
            raise HTTPException(
                status_code=409, detail="Action draft payload digest verification failed."
            )

        verify_action_challenge(
            challenge=payload.challenge,
            draft=latest,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            expected_version=payload.version,
            now=check_now,
            cipher=active_cipher,
        )

        # Any dependency edge (even an incomplete/one-sided link) must resolve before an
        # otherwise-eligible version can be confirmed. Checking only depends_on_action_id
        # let a corrupt draft-id-only edge bypass the gate when it held a minted challenge.
        if latest.depends_on_action_id or latest.depends_on_draft_id:
            resolution = await resolve_draft_dependency(
                self.db,
                draft=latest,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                current_user=self.user,
                conversation_id=conv.id,
            )
            if resolution.status != "satisfied":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        resolution.message
                        or "Dependent action is blocked until its prerequisite succeeds."
                    ),
                )
            if resolution.resolved_patient_id is not None:
                if latest.patient_id is None:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Dependent action requires a refreshed preview to bind the "
                            "prerequisite receipt patient."
                        ),
                    )
                if int(latest.patient_id) != int(resolution.resolved_patient_id):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Dependent action target does not match the prerequisite receipt."
                        ),
                    )

        validated = await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            tool_name=latest.tool_name,
            params=params,
            patient_id=latest.patient_id,
            care_session_id=latest.care_session_id,
            require_complete=True,
            allow_reviewed_provenance=True,
            verify_live_booking_provenance=True,
        )
        return conv, latest, validated, active_cipher, matched_specific_draft

    async def validate_and_lock_for_confirmation(
        self,
        action_or_draft_id: str,
        payload: ActionDraftConfirmRequest,
        *,
        now: Optional[datetime] = None,
    ) -> Tuple[
        AssistantConversation,
        AssistantActionDraft,
        ValidatedActionContext,
        AssistantContentEncryption,
        bool,
    ]:
        """Composable transactional confirmation gate for T021 & T022 ActionExecutor.

        Acquires `Conversation FOR UPDATE` -> `ActionDraft FOR UPDATE`, verifies version,
        draft readiness/expiry, encrypted parameter digest, HMAC/AEAD challenge, and live
        RBAC/commercial/rollout/visibility/care-session authority.
        """
        cipher = _require_cipher()
        conv_id, action_id, matched_specific_draft = await self._discover_action_identity(
            action_or_draft_id
        )
        conv, action_drafts = await self._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        return await self._validate_locked_draft_for_confirmation(
            action_or_draft_id=action_or_draft_id,
            payload=payload,
            conv=conv,
            action_drafts=action_drafts,
            matched_specific_draft=matched_specific_draft,
            now=now,
            cipher=cipher,
        )

    @staticmethod
    def _confirm_fingerprint(
        *,
        tenant_id: int,
        user_id: int,
        action_id: str,
        version: int,
        challenge: str,
    ) -> str:
        raw = json.dumps(
            {
                "op": "action_confirm",
                "tenant_id": int(tenant_id),
                "user_id": int(user_id),
                "action_id": str(action_id),
                "version": int(version),
                "challenge_sha256": hashlib.sha256(challenge.encode("utf-8")).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _cancel_fingerprint(
        *,
        tenant_id: int,
        user_id: int,
        action_id: str,
        version: Optional[int],
    ) -> str:
        raw = json.dumps(
            {
                "op": "action_cancel",
                "tenant_id": int(tenant_id),
                "user_id": int(user_id),
                "action_id": str(action_id),
                "version": int(version) if version is not None else None,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def confirm_action_draft(
        self,
        action_or_draft_id: str,
        payload: ActionDraftConfirmRequest,
        *,
        header_idempotency_key: Optional[str] = None,
        trace_id: Optional[str] = None,
        expected_restore_epoch: Optional[int] = None,
        client_contract_version: Optional[str] = None,
        enforce_http_v2_contract: bool = False,
    ) -> ActionConfirmResult:
        """Validate server-bound confirmation and return a controlled T021 local outcome (no writes)."""
        _ = trace_id
        if (
            header_idempotency_key
            and header_idempotency_key.strip() != payload.idempotency_key
        ):
            raise HTTPException(
                status_code=409, detail="Conflicting idempotency key between header and body."
            )

        from backend.services.financial_intent_service import (
            FinancialIntentError,
            FinancialIntentService,
        )

        try:
            current_epoch = await FinancialIntentService.verify_restore_gate_and_epoch(
                self.db,
                tenant_id=self.tenant_id,
                expected_restore_epoch=expected_restore_epoch,
            )
        except FinancialIntentError as exc:
            await self.db.rollback()
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.to_detail(),
            ) from exc

        cipher = _require_cipher()
        conv_id, action_id, _ = await self._discover_action_identity(action_or_draft_id)
        conv, action_drafts = await self._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        latest = action_drafts[0]
        target_draft_for_contract = next(
            (d for d in action_drafts if int(d.version) == int(payload.version)),
            latest,
        )
        try:
            enforce_v2_ai_financial_confirm_contract(
                tool_name=target_draft_for_contract.tool_name,
                client_contract_version=client_contract_version,
                header_idempotency_key=header_idempotency_key,
                body_idempotency_key=payload.idempotency_key,
                expected_restore_epoch=expected_restore_epoch,
                enforce_http_v2_contract=enforce_http_v2_contract,
            )
        except HTTPException:
            await self.db.rollback()
            raise

        from backend.services.assistant_action_executor import (
            PRODUCTION_ACTION_WRITER_REGISTRY,
            ActionExecutor,
            compute_idempotency_key_digest,
        )

        active_registry = self.writer_registry or PRODUCTION_ACTION_WRITER_REGISTRY
        key_digest = compute_idempotency_key_digest(payload.idempotency_key)
        existing_exec = (
            await self.db.execute(
                select(AssistantExecution.id).where(
                    AssistantExecution.tenant_id == self.tenant_id,
                    AssistantExecution.owner_user_id == self.user_id,
                    or_(
                        AssistantExecution.idempotency_key_digest == key_digest,
                        (
                            (AssistantExecution.action_id == action_id)
                            & (AssistantExecution.draft_version == int(payload.version))
                        ),
                    ),
                )
            )
        ).first()
        if existing_exec is not None or active_registry.has_writer(latest.tool_name):
            executor = ActionExecutor(
                self.db,
                self.user,
                tenant_id=self.tenant_id,
                writer_registry=active_registry,
                fresh_session_factory=self.fresh_session_factory,
            )
            return await executor.execute_confirmed_action(
                action_or_draft_id,
                payload,
                header_idempotency_key=header_idempotency_key,
                trace_id=trace_id,
                expected_restore_epoch=expected_restore_epoch,
                client_contract_version=client_contract_version,
                enforce_http_v2_contract=enforce_http_v2_contract,
            )

        run_client_req_id = _normalize_action_run_id(payload.idempotency_key)
        confirm_fp = self._confirm_fingerprint(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            action_id=action_id,
            version=payload.version,
            challenge=payload.challenge,
        )

        # Idempotent replay check under lock (never leaks challenge or plaintext params)
        existing_run = (
            await self.db.execute(
                select(AssistantRequestRun)
                .where(
                    AssistantRequestRun.tenant_id == self.tenant_id,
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
            if (
                refs.get("operation") != "action_confirm"
                or refs.get("action_id") != action_id
                or refs.get("draft_version") != int(payload.version)
                or refs.get("request_fingerprint") != confirm_fp
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Conflicting replay for idempotency_key.",
                )
            # Revalidate live access before returning replayed confirmation result
            target_row = next(
                (d for d in action_drafts if int(d.version) == int(payload.version)),
                latest,
            )
            if target_row.tool_name == PAYMENT_TOOL_NAME:
                require_recorded_epoch = bool(
                    is_v2_financial_contract_enforced()
                    and (enforce_http_v2_contract or expected_restore_epoch is not None)
                )
                epoch_err = _validate_recorded_ai_payment_epoch(
                    existing_run.execution_receipt_refs
                    if isinstance(existing_run.execution_receipt_refs, dict)
                    else None,
                    current_epoch=current_epoch,
                    require_recorded_epoch=require_recorded_epoch,
                )
                if epoch_err is not None:
                    await self.db.rollback()
                    raise HTTPException(status_code=epoch_err[0], detail=epoch_err[1])
            try:
                replay_params = read_assistant_draft_parameters(target_row, cipher=cipher)
            except (EncryptionError, DecryptionError) as exc:
                raise HTTPException(
                    status_code=503, detail="Action draft parameters cannot be decrypted."
                ) from exc
            await validate_action_target_and_authority(
                self.db,
                current_user=self.user,
                tenant_id=self.tenant_id,
                conv=conv,
                tool_name=target_row.tool_name,
                params=replay_params,
                patient_id=target_row.patient_id,
                care_session_id=target_row.care_session_id,
                require_complete=True,
                allow_reviewed_provenance=True,
            )
            return ActionConfirmResult(
                action_id=action_id,
                draft_id=str(refs.get("draft_id") or target_row.id),
                conversation_id=conv.id,
                tool_name=target_row.tool_name,
                tool_version=target_row.tool_version or "1",
                policy_version=str(
                    refs.get("policy_version")
                    or compute_tool_policy_version(target_row.tool_name)
                ),
                version=int(payload.version),
                state=target_row.state,
                patient_id=target_row.patient_id,
                care_session_id=target_row.care_session_id,
                payload_digest=target_row.payload_digest,
                confirmed=True,
                saved=False,
                approved=False,
                executed=False,
                execution_status="execution_deferred",
                outcome="confirmation_validated_not_executed",
                replayed=True,
                idempotency_key=payload.idempotency_key,
                request_id=existing_run.id,
                message=(
                    f"تم التحقق من تأكيد المسودة ({target_row.tool_name})؛ "
                    "منفذ التنفيذ الآمن غير مفعّل بعد ولم يتم حفظ أي تعديل."
                ),
            )

        # Full server-bound validation (version, state, expiry, digest, challenge, RBAC, visibility, save location)
        _, validated_draft, _, _, _ = await self.validate_and_lock_for_confirmation(
            action_or_draft_id, payload
        )

        request_id = str(uuid.uuid4())
        policy_ver = compute_tool_policy_version(validated_draft.tool_name)
        receipt_refs: Dict[str, Any] = {
            "version": 1,
            "operation": "action_confirm",
            "action_id": validated_draft.action_id,
            "draft_id": validated_draft.id,
            "draft_version": int(validated_draft.version),
            "tool": AIQuotaService._safe_tool(validated_draft.tool_name),
            "tool_version": validated_draft.tool_version or "1",
            "policy_version": policy_ver,
            "payload_digest": validated_draft.payload_digest,
            "request_fingerprint": confirm_fp,
            "execution_status": "execution_deferred",
            "outcome": "confirmation_validated_not_executed",
            "saved": False,
            "executed": False,
        }
        if validated_draft.tool_name == PAYMENT_TOOL_NAME:
            receipt_refs["restore_epoch"] = int(current_epoch)
        if validated_draft.patient_id is not None:
            receipt_refs["patient_scope_digest"] = AIQuotaService.patient_scope_digest(
                self.tenant_id, int(validated_draft.patient_id)
            )

        run_row = AssistantRequestRun(
            id=request_id,
            tenant_id=self.tenant_id,
            owner_user_id=self.user_id,
            conversation_id=conv.id,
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
        except IntegrityError as exc:
            await self.db.rollback()
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            race_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if race_run is not None:
                r_refs = (
                    race_run.execution_receipt_refs
                    if isinstance(race_run.execution_receipt_refs, dict)
                    else {}
                )
                if (
                    r_refs.get("operation") != "action_confirm"
                    or r_refs.get("action_id") != action_id
                    or r_refs.get("draft_version") != int(payload.version)
                    or r_refs.get("request_fingerprint") != confirm_fp
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for idempotency_key.",
                    ) from exc
                return ActionConfirmResult(
                    action_id=action_id,
                    draft_id=str(r_refs.get("draft_id") or validated_draft.id),
                    conversation_id=conv.id,
                    tool_name=validated_draft.tool_name,
                    tool_version=validated_draft.tool_version or "1",
                    policy_version=policy_ver,
                    version=int(payload.version),
                    state=validated_draft.state,
                    patient_id=validated_draft.patient_id,
                    care_session_id=validated_draft.care_session_id,
                    payload_digest=validated_draft.payload_digest,
                    confirmed=True,
                    saved=False,
                    approved=False,
                    executed=False,
                    execution_status="execution_deferred",
                    outcome="confirmation_validated_not_executed",
                    replayed=True,
                    idempotency_key=payload.idempotency_key,
                    request_id=race_run.id,
                    message=(
                        f"تم التحقق من تأكيد المسودة ({validated_draft.tool_name})؛ "
                        "منفذ التنفيذ الآمن غير مفعّل بعد ولم يتم حفظ أي تعديل."
                    ),
                )
            raise

        return ActionConfirmResult(
            action_id=validated_draft.action_id,
            draft_id=validated_draft.id,
            conversation_id=conv.id,
            tool_name=validated_draft.tool_name,
            tool_version=validated_draft.tool_version or "1",
            policy_version=policy_ver,
            version=int(validated_draft.version),
            state=validated_draft.state,
            patient_id=validated_draft.patient_id,
            care_session_id=validated_draft.care_session_id,
            payload_digest=validated_draft.payload_digest,
            confirmed=True,
            saved=False,
            approved=False,
            executed=False,
            execution_status="execution_deferred",
            outcome="confirmation_validated_not_executed",
            replayed=False,
            idempotency_key=payload.idempotency_key,
            request_id=request_id,
            message=(
                f"تم التحقق من تأكيد المسودة ({validated_draft.tool_name})؛ "
                "منفذ التنفيذ الآمن غير مفعّل بعد ولم يتم حفظ أي تعديل."
            ),
        )

    async def replay_legacy_query_cancel(
        self, *, idempotency_key: str, text: str
    ) -> Optional[Tuple[int, ActionCancelResult]]:
        """Resolve the old client's stored cancellation before considering current memory."""
        await _bind_postgres_rls_context(
            self.db, tenant_id=self.tenant_id, user_id=self.user_id
        )
        refs = (
            await self.db.execute(
                select(AssistantRequestRun.execution_receipt_refs).where(
                    AssistantRequestRun.tenant_id == self.tenant_id,
                    AssistantRequestRun.owner_user_id == self.user_id,
                    AssistantRequestRun.client_request_id
                    == _normalize_action_run_id(f"legacy-query-cancel:{idempotency_key}"),
                )
            )
        ).scalar_one_or_none()
        if refs is None:
            return None
        if not isinstance(refs, dict) or refs.get("operation") != "action_cancel" or not refs.get("draft_id"):
            raise HTTPException(status_code=409, detail="Conflicting replay for idempotency_key.")
        return await self.cancel_action_draft(
            str(refs["draft_id"]),
            header_idempotency_key=idempotency_key,
            legacy_query_text=text,
            replay_only=True,
        )

    async def cancel_action_draft(
        self,
        action_or_draft_id: str,
        payload: Optional[ActionDraftCancelRequest] = None,
        *,
        header_idempotency_key: Optional[str] = None,
        legacy_query_text: Optional[str] = None,
        replay_only: bool = False,
    ) -> Tuple[int, ActionCancelResult]:
        """Cancel an unexecuted draft version without mutating version identity.

        Returns `(http_status_code, ActionCancelResult)` so already executing / finished /
        expired / superseded drafts return HTTP 409 with their actual stored state preserved.
        """
        cipher = _require_cipher()
        idem_key = (
            payload.idempotency_key
            if payload and payload.idempotency_key
            else header_idempotency_key
        )
        if (
            payload
            and payload.idempotency_key
            and header_idempotency_key
            and payload.idempotency_key != header_idempotency_key.strip()
        ):
            raise HTTPException(
                status_code=409, detail="Conflicting idempotency key between header and body."
            )

        conv_id, action_id, matched_specific_draft = await self._discover_action_identity(
            action_or_draft_id
        )
        conv, action_drafts = await self._lock_conversation_and_drafts(
            conversation_id=conv_id, action_id=action_id, for_update=True
        )
        now = _utcnow()
        latest = action_drafts[0]
        requested_version = payload.version if payload else None

        # Revalidate live tool/RBAC/commercial/rollout and patient/target access BEFORE
        # mutating state, returning early 409 state, or returning an idempotency replay.
        target_for_auth = latest
        if matched_specific_draft and latest.id != action_or_draft_id:
            target_for_auth = next(
                (d for d in action_drafts if d.id == action_or_draft_id), latest
            )
        try:
            cancel_params = read_assistant_draft_parameters(target_for_auth, cipher=cipher)
        except (EncryptionError, DecryptionError) as exc:
            raise HTTPException(
                status_code=503, detail="Action draft parameters cannot be decrypted."
            ) from exc
        await validate_action_target_and_authority(
            self.db,
            current_user=self.user,
            tenant_id=self.tenant_id,
            conv=conv,
            tool_name=target_for_auth.tool_name,
            params=cancel_params,
            patient_id=target_for_auth.patient_id,
            care_session_id=target_for_auth.care_session_id,
            require_complete=False,
            check_care_session_open=False,
            check_availability=False,
            allow_reviewed_provenance=True,
            check_write_rollout=False,
            check_emergency=False,
        )

        cancel_fp = self._cancel_fingerprint(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            action_id=action_id,
            version=requested_version,
        )
        if legacy_query_text is not None:
            cancel_fp = hashlib.sha256(
                f"{cancel_fp}:{legacy_query_text}".encode("utf-8")
            ).hexdigest()
            if idem_key:
                idem_key = f"legacy-query-cancel:{idem_key}"
        run_client_req_id = _normalize_action_run_id(idem_key) if idem_key else None

        if run_client_req_id:
            existing_run = (
                await self.db.execute(
                    select(AssistantRequestRun)
                    .where(
                        AssistantRequestRun.tenant_id == self.tenant_id,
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
                if (
                    refs.get("operation") != "action_cancel"
                    or refs.get("action_id") != action_id
                    or refs.get("request_fingerprint") != cancel_fp
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for idempotency_key.",
                    )
                stored_status = int(refs.get("http_status") or 200)
                stored_state = str(refs.get("stored_state") or latest.state)
                return stored_status, ActionCancelResult(
                    action_id=action_id,
                    draft_id=str(refs.get("draft_id") or latest.id),
                    conversation_id=conv.id,
                    tool_name=latest.tool_name,
                    version=int(refs.get("draft_version") or latest.version),
                    state=stored_state,
                    cancelled=bool(refs.get("cancelled", stored_state == "cancelled")),
                    already_cancelled=bool(refs.get("already_cancelled", False)),
                    already_executing=bool(refs.get("already_executing", False)),
                    already_finished=bool(refs.get("already_finished", False)),
                    invalidated_at=_as_utc(latest.invalidated_at),
                    replayed=True,
                    request_id=existing_run.id,
                    message=str(refs.get("message") or "تم استرجاع نتيجة الإلغاء."),
                )

        if replay_only:
            raise HTTPException(status_code=409, detail="Conflicting replay for idempotency_key.")

        if matched_specific_draft and latest.id != action_or_draft_id:
            specific_row = next(
                (d for d in action_drafts if d.id == action_or_draft_id), latest
            )
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=specific_row.id,
                conversation_id=conv.id,
                tool_name=specific_row.tool_name,
                version=specific_row.version,
                state=specific_row.state,
                cancelled=False,
                invalidated_at=_as_utc(specific_row.invalidated_at),
                message="هذه النسخة مستبدلة بنسخة أحدث؛ يرجى مراجعة النسخة الحالية.",
            )

        if requested_version is not None and int(requested_version) != int(latest.version):
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=latest.id,
                conversation_id=conv.id,
                tool_name=latest.tool_name,
                version=latest.version,
                state=latest.state,
                cancelled=False,
                invalidated_at=_as_utc(latest.invalidated_at),
                message="رقم النسخة غير مطابق للنسخة الحالية من المسودة.",
            )

        # Check actual stored execution row as well as draft state
        exec_row = (
            await self.db.execute(
                select(AssistantExecution).where(
                    AssistantExecution.tenant_id == self.tenant_id,
                    AssistantExecution.owner_user_id == self.user_id,
                    AssistantExecution.action_id == action_id,
                    AssistantExecution.draft_version == latest.version,
                )
            )
        ).scalars().first()

        actual_state = exec_row.state if exec_row is not None else latest.state
        if actual_state == "executing":
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=latest.id,
                conversation_id=conv.id,
                tool_name=latest.tool_name,
                version=latest.version,
                state="executing",
                cancelled=False,
                already_executing=True,
                invalidated_at=_as_utc(latest.invalidated_at),
                message="الإجراء قيد التنفيذ بالفعل ولا يمكن إلغاؤه.",
            )
        if actual_state in _FINISHED_DRAFT_STATES:
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=latest.id,
                conversation_id=conv.id,
                tool_name=latest.tool_name,
                version=latest.version,
                state=actual_state,
                cancelled=False,
                already_finished=True,
                invalidated_at=_as_utc(latest.invalidated_at),
                message=f"الإجراء انتهى بالفعل بالحالة '{actual_state}' ولا يمكن إلغاؤه.",
            )

        deadline_utc = effective_confirmation_deadline(latest)
        if actual_state == "expired" or (
            actual_state == "ready" and (deadline_utc is None or deadline_utc <= now)
        ):
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=latest.id,
                conversation_id=conv.id,
                tool_name=latest.tool_name,
                version=latest.version,
                state="expired",
                cancelled=False,
                invalidated_at=_as_utc(latest.invalidated_at),
                message="انتهت صلاحية المسودة بالفعل.",
            )

        if actual_state == "superseded":
            return 409, ActionCancelResult(
                action_id=action_id,
                draft_id=latest.id,
                conversation_id=conv.id,
                tool_name=latest.tool_name,
                version=latest.version,
                state="superseded",
                cancelled=False,
                invalidated_at=_as_utc(latest.invalidated_at),
                message="تم استبدال هذه النسخة بنسخة أحدث.",
            )

        already_cancelled = actual_state == "cancelled"
        if not already_cancelled:
            if actual_state not in _MUTABLE_DRAFT_STATES:
                return 409, ActionCancelResult(
                    action_id=action_id,
                    draft_id=latest.id,
                    conversation_id=conv.id,
                    tool_name=latest.tool_name,
                    version=latest.version,
                    state=actual_state,
                    cancelled=False,
                    invalidated_at=_as_utc(latest.invalidated_at),
                    message=f"تعذر إلغاء المسودة في الحالة '{actual_state}'.",
                )
            latest.state = "cancelled"
            latest.invalidated_at = now
            # Never increment latest.version in place on cancellation

        request_id: Optional[str] = None
        msg_text = (
            "تم إلغاء المسودة مسبقاً."
            if already_cancelled
            else "تم إلغاء المسودة المعلقة؛ لم يتم حفظ أي تعديل."
        )
        if run_client_req_id is not None:
            request_id = str(uuid.uuid4())
            run_row = AssistantRequestRun(
                id=request_id,
                tenant_id=self.tenant_id,
                owner_user_id=self.user_id,
                conversation_id=conv.id,
                client_request_id=run_client_req_id,
                provider_profile_id="local",
                limit_group="local",
                model_name="local",
                dispatch_state="succeeded",
                safe_error_code=None,
                execution_receipt_refs={
                    "version": 1,
                    "operation": "action_cancel",
                    "action_id": action_id,
                    "draft_id": latest.id,
                    "draft_version": int(latest.version),
                    "request_fingerprint": cancel_fp,
                    "http_status": 200,
                    "stored_state": "cancelled",
                    "cancelled": True,
                    "already_cancelled": already_cancelled,
                    "already_executing": False,
                    "already_finished": False,
                    "message": msg_text,
                },
                diagnostic_expires_at=default_diagnostic_expires_at(),
            )
            self.db.add(run_row)

        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            if run_client_req_id is None:
                raise
            await _bind_postgres_rls_context(
                self.db, tenant_id=self.tenant_id, user_id=self.user_id
            )
            race_run = (
                await self.db.execute(
                    select(AssistantRequestRun).where(
                        AssistantRequestRun.tenant_id == self.tenant_id,
                        AssistantRequestRun.owner_user_id == self.user_id,
                        AssistantRequestRun.client_request_id == run_client_req_id,
                    )
                )
            ).scalars().first()
            if race_run is not None:
                r_refs = (
                    race_run.execution_receipt_refs
                    if isinstance(race_run.execution_receipt_refs, dict)
                    else {}
                )
                if (
                    r_refs.get("operation") != "action_cancel"
                    or r_refs.get("action_id") != action_id
                    or r_refs.get("request_fingerprint") != cancel_fp
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Conflicting replay for idempotency_key.",
                    ) from exc
                return 200, ActionCancelResult(
                    action_id=action_id,
                    draft_id=str(r_refs.get("draft_id") or latest.id),
                    conversation_id=conv.id,
                    tool_name=latest.tool_name,
                    version=int(r_refs.get("draft_version") or latest.version),
                    state="cancelled",
                    cancelled=True,
                    already_cancelled=bool(r_refs.get("already_cancelled", False)),
                    already_executing=False,
                    already_finished=False,
                    invalidated_at=_as_utc(latest.invalidated_at),
                    replayed=True,
                    request_id=race_run.id,
                    message=str(r_refs.get("message") or msg_text),
                )
            raise

        if legacy_query_text is None:
            _clear_legacy_state_manager_if_matching(self.tenant_id, self.user_id, action_id)
        return 200, ActionCancelResult(
            action_id=action_id,
            draft_id=latest.id,
            conversation_id=conv.id,
            tool_name=latest.tool_name,
            version=latest.version,
            state="cancelled",
            cancelled=True,
            already_cancelled=already_cancelled,
            already_executing=False,
            already_finished=False,
            invalidated_at=_as_utc(latest.invalidated_at),
            replayed=False,
            request_id=request_id,
            message=msg_text,
        )
