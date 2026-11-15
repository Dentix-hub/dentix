"""Centralized, fail-closed ProviderGateway for external LLM transport (T017).

Separates transport mechanics and pre-dispatch verification from domain state,
database writes, quota accounting, and UI error formatting.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import certifi
import httpx
from groq import (
    APIConnectionError,
    APIError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncGroq,
    Groq,
    GroqError,
)

from backend.core.config import (
    get_ai_provider_profile_path,
    get_ai_provider_profile_sha256,
)
from backend.services.ai_egress_policy import AIEgressDenied, prepare_ai_messages

DEFAULT_GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
MAX_TIMEOUT_SECONDS = 30.0
MIN_TIMEOUT_SECONDS = 0.1
DEFAULT_TIMEOUT_SECONDS = 25.0
MAX_MESSAGES_DEFAULT = 64
MAX_TOTAL_CHARS_DEFAULT = 120_000

T004_ONLY_STATUS = "VERIFIED_FOR_SYNTHETIC_T004_ONLY"
T004_ONLY_SCOPE = "synthetic_t004_eval"
SYNTHETIC_TEST_STATUS = "VERIFIED_FOR_SYNTHETIC_TEST_ONLY"
APPROVED_GENERAL_STATUS = "VERIFIED_ACTIVE"

ALLOWED_PROFILE_SCHEMAS = frozenset(
    {
        "dentix-t002-manual-profile/v1",
        "dentix-provider-profile/v1",
    }
)
RUNTIME_SCOPES = frozenset({"chat", "direct_analysis", "scribe", "clinical"})

_KEY_REDACTION_PATTERN = re.compile(r"gsk_[A-Za-z0-9_-]+")
_BEARER_REDACTION_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._-]+", re.IGNORECASE)
_HEX64_PATTERN = re.compile(r"^[0-9a-f]{64}$")

_SAFE_RESPONSE_HEADERS = (
    "x-request-id",
    "x-ratelimit-limit-requests",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-reset-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-tokens",
    "x-ratelimit-reset-tokens",
    "retry-after",
)


class ProviderOutcome(str, Enum):
    """Typed dispatch and transport outcomes."""

    NOT_DISPATCHED = "NOT_DISPATCHED"
    SUCCEEDED = "SUCCEEDED"
    CONFIRMED_FAILURE = "CONFIRMED_FAILURE"
    MAYBE_DISPATCHED = "MAYBE_DISPATCHED"


@dataclass(frozen=True)
class ProviderUsage:
    """Normalized token usage metrics returned by the provider."""

    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None


@dataclass
class ProviderRequest:
    """Bounded, explicit request handed to ProviderGateway."""

    messages: List[Dict[str, Any]]
    model: str
    scope: str
    tenant_id: Optional[int] = None
    known_pii: Optional[List[str]] = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = 0
    temperature: float = 0.0
    response_format: Optional[Dict[str, Any]] = field(
        default_factory=lambda: {"type": "json_object"}
    )
    expect_json: bool = True
    allow_paid_fallback: bool = False
    fallback_models: Optional[List[str]] = None
    endpoint: str = DEFAULT_GROQ_ENDPOINT
    max_messages: int = MAX_MESSAGES_DEFAULT
    max_total_chars: int = MAX_TOTAL_CHARS_DEFAULT
    max_tokens: Optional[int] = None
    api_key: Optional[str] = None
    profile_path: Optional[str] = None
    expected_profile_sha256: Optional[str] = None


@dataclass
class ProviderResult:
    """Typed, secret-free outcome returned by ProviderGateway."""

    outcome: ProviderOutcome
    dispatched: bool
    provider: str = "groq"
    model: str = ""
    scope: str = ""
    account_ref: Optional[str] = None
    profile_sha256: Optional[str] = None
    content: Optional[str] = None
    parsed_json: Optional[Dict[str, Any]] = None
    raw_response: Any = None
    usage: Optional[ProviderUsage] = None
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    retryable: bool = False
    headers: Dict[str, str] = field(default_factory=dict)


class ProviderGatewayError(ValueError):
    """Base error raised by invoking helpers when outcome is not SUCCEEDED."""

    def __init__(self, message: str, *, result: ProviderResult):
        super().__init__(message)
        self.result = result


class ProviderGatewayDeniedError(ProviderGatewayError):
    """Raised when pre-dispatch verification fails closed (zero network calls)."""


class ProviderDispatchError(ProviderGatewayError):
    """Raised on CONFIRMED_FAILURE or MAYBE_DISPATCHED after dispatch started."""


def _sanitize_diagnostic_text(text: Optional[str], *, secret: Optional[str] = None) -> str:
    """Strip API keys and auth tokens before storing or surfacing error text."""
    value = str(text or "")
    if secret and secret in value:
        value = value.replace(secret, "[REDACTED]")
    value = _KEY_REDACTION_PATTERN.sub("[REDACTED_GROQ_KEY]", value)
    value = _BEARER_REDACTION_PATTERN.sub(r"\1[REDACTED]", value)
    return value[:500]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest().lower()


def _parse_utc_iso8601(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing_or_invalid_{field_name}")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        raise ValueError(f"naive_timestamp_{field_name}")
    return parsed.astimezone(timezone.utc)


def _coerce_optional_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _extract_usage(response: Any) -> Optional[ProviderUsage]:
    usage_obj = getattr(response, "usage", None)
    if usage_obj is None and isinstance(response, dict):
        usage_obj = response.get("usage")
    if usage_obj is None:
        return None
    if isinstance(usage_obj, dict):
        prompt = _coerce_optional_int(usage_obj.get("prompt_tokens"))
        completion = _coerce_optional_int(usage_obj.get("completion_tokens"))
        total = _coerce_optional_int(usage_obj.get("total_tokens"))
    else:
        prompt = _coerce_optional_int(getattr(usage_obj, "prompt_tokens", None))
        completion = _coerce_optional_int(getattr(usage_obj, "completion_tokens", None))
        total = _coerce_optional_int(getattr(usage_obj, "total_tokens", None))
    if prompt is None and completion is None and total is None:
        return None
    return ProviderUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
    )


def _extract_safe_headers(response_or_exc: Any) -> Dict[str, str]:
    raw_resp = getattr(response_or_exc, "response", None) or response_or_exc
    headers_obj = getattr(raw_resp, "headers", None)
    if not headers_obj or not hasattr(headers_obj, "items"):
        return {}
    safe: Dict[str, str] = {}
    for k, v in headers_obj.items():
        lk = str(k).lower()
        if lk in _SAFE_RESPONSE_HEADERS:
            safe[lk] = _sanitize_diagnostic_text(str(v))
    return safe


@dataclass(frozen=True)
class _VerifiedProfile:
    schema: str
    status: str
    provider: str
    tier: str
    account_ref: str
    inference_apis_zdr: bool
    allowed_endpoint: str
    allowlist: Tuple[str, ...]
    key_sha256: str
    scope: str
    allowed_scopes: Tuple[str, ...]
    verified_at_utc: datetime
    valid_until_utc: datetime
    profile_sha256: str


@dataclass(frozen=True)
class _ValidatedDispatchPlan:
    sanitized_messages: List[Dict[str, Any]]
    profile: _VerifiedProfile
    api_key: str
    timeout_seconds: float


class ProviderGateway:
    """Fail-closed transport gateway for Groq chat/completion inference."""

    def __init__(self, *, clock: Any = None):
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now_utc(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime):
            raise TypeError("clock must return datetime")
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    @staticmethod
    def _build_denied_result(
        request: ProviderRequest,
        *,
        error_code: str,
        error_message: str,
        error_type: str = "PolicyDenied",
        profile_sha256: Optional[str] = None,
        account_ref: Optional[str] = None,
    ) -> ProviderResult:
        return ProviderResult(
            outcome=ProviderOutcome.NOT_DISPATCHED,
            dispatched=False,
            provider="groq",
            model=request.model or "",
            scope=request.scope or "",
            account_ref=account_ref,
            profile_sha256=profile_sha256,
            error_code=error_code,
            error_type=error_type,
            error_message=_sanitize_diagnostic_text(error_message),
            retryable=False,
        )

    @staticmethod
    def _validate_request_bounds(
        request: ProviderRequest,
    ) -> Optional[Tuple[str, str]]:
        if not isinstance(request.scope, str) or not request.scope.strip():
            return ("invalid_scope", "Provider request scope is required.")
        if not isinstance(request.model, str) or not request.model.strip():
            return ("invalid_model", "Provider model identifier is required.")
        if request.allow_paid_fallback or (request.fallback_models and len(request.fallback_models) > 0):
            return (
                "paid_fallback_forbidden",
                "Paid fallback or alternate fallback models are prohibited.",
            )
        if request.max_retries != 0:
            return (
                "retries_forbidden",
                "Provider SDK automatic retries must be disabled (max_retries=0).",
            )
        if (
            not isinstance(request.timeout_seconds, (int, float))
            or isinstance(request.timeout_seconds, bool)
            or request.timeout_seconds < MIN_TIMEOUT_SECONDS
            or request.timeout_seconds > MAX_TIMEOUT_SECONDS
        ):
            return (
                "timeout_out_of_bounds",
                f"Timeout must be between {MIN_TIMEOUT_SECONDS}s and {MAX_TIMEOUT_SECONDS}s.",
            )
        if request.max_tokens is not None and (
            not isinstance(request.max_tokens, int)
            or isinstance(request.max_tokens, bool)
            or request.max_tokens <= 0
        ):
            return ("invalid_max_tokens", "max_tokens must be a positive integer.")
        if not isinstance(request.messages, list) or len(request.messages) == 0:
            return ("invalid_messages", "Provider request requires non-empty messages.")
        if len(request.messages) > request.max_messages:
            return (
                "message_count_exceeded",
                f"Message count {len(request.messages)} exceeds cap {request.max_messages}.",
            )
        total_chars = 0
        for msg in request.messages:
            if not isinstance(msg, dict):
                return ("invalid_message_item", "Each message must be a dict.")
            content = msg.get("content")
            if isinstance(content, str):
                total_chars += len(content)
            elif isinstance(content, list):
                total_chars += len(json.dumps(content, ensure_ascii=False))
        if total_chars > request.max_total_chars:
            return (
                "payload_size_exceeded",
                f"Total payload size {total_chars} chars exceeds cap {request.max_total_chars}.",
            )
        return None

    def _resolve_api_key(self, request: ProviderRequest) -> Tuple[Optional[str], Optional[Tuple[str, str]]]:
        raw_key = request.api_key if request.api_key is not None else os.environ.get("GROQ_API_KEY")
        if raw_key is None:
            return None, ("missing_api_key", "Groq API Key not configured.")
        if not isinstance(raw_key, str):
            return None, ("invalid_api_key", "Groq API Key must be a single string.")
        stripped = raw_key.strip()
        if not stripped:
            return None, ("missing_api_key", "Groq API Key not configured.")
        if any(sep in stripped for sep in (",", ";", "\n", "\r")) or " " in stripped:
            return None, (
                "multi_key_forbidden",
                "Only a single Groq API Key is allowed; key lists or cycling are forbidden.",
            )
        return stripped, None

    def _load_and_verify_profile(
        self,
        request: ProviderRequest,
        *,
        api_key: str,
    ) -> Tuple[Optional[_VerifiedProfile], Optional[Tuple[str, str, Optional[str], Optional[str]]]]:
        path_str = (request.profile_path or get_ai_provider_profile_path() or "").strip()
        expected_hash = (
            request.expected_profile_sha256 or get_ai_provider_profile_sha256() or ""
        ).strip().lower()

        if not path_str:
            return None, (
                "missing_provider_profile",
                "Groq API Key not configured or verified provider profile path is missing.",
                None,
                None,
            )
        if not expected_hash or not _HEX64_PATTERN.match(expected_hash):
            return None, (
                "missing_or_invalid_profile_sha256",
                "Expected SHA-256 digest for provider profile is missing or malformed.",
                None,
                None,
            )

        profile_file = Path(path_str)
        if not profile_file.is_file():
            return None, (
                "provider_profile_not_found",
                "Configured provider profile file does not exist.",
                None,
                None,
            )

        raw_bytes = profile_file.read_bytes()
        actual_sha256 = _sha256_bytes(raw_bytes)
        if actual_sha256 != expected_hash:
            return None, (
                "profile_sha256_mismatch",
                "Provider profile digest verification failed closed.",
                actual_sha256,
                None,
            )

        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            return None, (
                "provider_profile_invalid_json",
                "Provider profile file is not valid JSON.",
                actual_sha256,
                None,
            )
        if not isinstance(data, dict):
            return None, (
                "provider_profile_invalid_structure",
                "Provider profile JSON root must be an object.",
                actual_sha256,
                None,
            )

        account_ref = data.get("account_ref")
        if not isinstance(account_ref, str) or not account_ref.strip():
            return None, (
                "profile_missing_account_ref",
                "Provider profile is missing account_ref.",
                actual_sha256,
                None,
            )

        schema = data.get("schema")
        if schema not in ALLOWED_PROFILE_SCHEMAS:
            return None, (
                "profile_invalid_schema",
                "Provider profile schema is not recognized.",
                actual_sha256,
                account_ref,
            )

        if data.get("provider") != "groq":
            return None, (
                "profile_invalid_provider",
                "Provider profile must be bound to provider 'groq'.",
                actual_sha256,
                account_ref,
            )

        if data.get("tier") != "free":
            return None, (
                "profile_non_free_tier_forbidden",
                "Paid or non-free provider tiers are forbidden.",
                actual_sha256,
                account_ref,
            )

        if data.get("inference_apis_zdr") is not True:
            return None, (
                "profile_zdr_not_verified",
                "Provider profile privacy/ZDR flag is not verified true.",
                actual_sha256,
                account_ref,
            )

        allowed_endpoint = data.get("allowed_endpoint")
        if not isinstance(allowed_endpoint, str) or allowed_endpoint.strip() != request.endpoint.strip():
            return None, (
                "profile_endpoint_mismatch",
                "Request endpoint does not match verified profile allowed_endpoint.",
                actual_sha256,
                account_ref,
            )

        allowlist_raw = data.get("allowlist")
        if not isinstance(allowlist_raw, list) or not all(
            isinstance(m, str) and m.strip() for m in allowlist_raw
        ):
            return None, (
                "profile_invalid_allowlist",
                "Provider profile model allowlist is missing or invalid.",
                actual_sha256,
                account_ref,
            )
        allowlist = tuple(m.strip() for m in allowlist_raw)
        if request.model not in allowlist:
            return None, (
                "model_not_allowlisted",
                f"Model '{request.model}' is not in verified profile allowlist.",
                actual_sha256,
                account_ref,
            )

        # Scope and profile status enforcement: never silently expand T004-only or test certs.
        status = data.get("status")
        scope = data.get("scope") if isinstance(data.get("scope"), str) else ""
        allowed_scopes_raw = data.get("allowed_scopes")
        env_name = (os.environ.get("ENVIRONMENT") or "development").strip().lower()

        if status == T004_ONLY_STATUS:
            if request.scope != T004_ONLY_SCOPE or scope != T004_ONLY_SCOPE:
                return None, (
                    "profile_scope_denied",
                    "T002/T004 evaluation profile cannot be used for clinical or runtime scopes.",
                    actual_sha256,
                    account_ref,
                )
            effective_scopes: Tuple[str, ...] = (T004_ONLY_SCOPE,)
        elif status == SYNTHETIC_TEST_STATUS:
            if env_name == "production":
                return None, (
                    "synthetic_profile_in_production",
                    "Synthetic test profile cannot be used in production.",
                    actual_sha256,
                    account_ref,
                )
            if not isinstance(allowed_scopes_raw, list) or not allowed_scopes_raw:
                return None, (
                    "profile_missing_allowed_scopes",
                    "Synthetic test profile requires explicit allowed_scopes.",
                    actual_sha256,
                    account_ref,
                )
            effective_scopes = tuple(str(s) for s in allowed_scopes_raw if isinstance(s, str))
            if "*" in effective_scopes or request.scope not in effective_scopes:
                return None, (
                    "profile_scope_denied",
                    f"Scope '{request.scope}' is not permitted by provider profile.",
                    actual_sha256,
                    account_ref,
                )
        elif status == APPROVED_GENERAL_STATUS:
            if isinstance(allowed_scopes_raw, list) and allowed_scopes_raw:
                effective_scopes = tuple(str(s) for s in allowed_scopes_raw if isinstance(s, str))
                if "*" in effective_scopes or request.scope not in effective_scopes:
                    return None, (
                        "profile_scope_denied",
                        f"Scope '{request.scope}' is not in profile allowed_scopes.",
                        actual_sha256,
                        account_ref,
                    )
            else:
                if request.scope != scope:
                    return None, (
                        "profile_scope_denied",
                        f"Scope '{request.scope}' does not match profile scope.",
                        actual_sha256,
                        account_ref,
                    )
                effective_scopes = (scope,)
        else:
            return None, (
                "profile_status_unapproved",
                "Provider profile status is not approved for dispatch.",
                actual_sha256,
                account_ref,
            )

        # Expiry / temporal sanity check
        try:
            verified_at = _parse_utc_iso8601(data.get("verified_at_utc"), field_name="verified_at_utc")
            valid_until = _parse_utc_iso8601(data.get("valid_until_utc"), field_name="valid_until_utc")
        except ValueError as exc:
            return None, (
                "profile_invalid_timestamp",
                f"Provider profile timestamp invalid: {exc}",
                actual_sha256,
                account_ref,
            )

        if valid_until <= verified_at:
            return None, (
                "profile_invalid_validity_window",
                "Provider profile valid_until_utc must be after verified_at_utc.",
                actual_sha256,
                account_ref,
            )

        now_utc = self._now_utc()
        if now_utc < verified_at:
            return None, (
                "profile_not_yet_valid",
                "Provider profile verified_at_utc is in the future.",
                actual_sha256,
                account_ref,
            )
        if now_utc >= valid_until:
            return None, (
                "profile_expired",
                "Provider profile certificate has expired and requires re-verification.",
                actual_sha256,
                account_ref,
            )

        # Key fingerprint binding (anti key-rotation / wrong-org safeguard)
        profile_key_sha = data.get("key_sha256")
        if not isinstance(profile_key_sha, str) or not _HEX64_PATTERN.match(profile_key_sha.lower()):
            return None, (
                "profile_invalid_key_sha256",
                "Provider profile key_sha256 is missing or malformed.",
                actual_sha256,
                account_ref,
            )
        actual_key_sha = _sha256_text(api_key)
        if actual_key_sha != profile_key_sha.lower():
            return None, (
                "key_fingerprint_mismatch",
                "Configured GROQ_API_KEY does not match verified profile key_sha256.",
                actual_sha256,
                account_ref,
            )

        prefix12 = data.get("key_sha256_prefix12")
        if isinstance(prefix12, str) and prefix12 and prefix12.lower() != actual_key_sha[:12]:
            return None, (
                "key_prefix_mismatch",
                "Configured GROQ_API_KEY prefix does not match verified profile.",
                actual_sha256,
                account_ref,
            )

        return (
            _VerifiedProfile(
                schema=schema,
                status=status,
                provider="groq",
                tier="free",
                account_ref=account_ref,
                inference_apis_zdr=True,
                allowed_endpoint=allowed_endpoint.strip(),
                allowlist=allowlist,
                key_sha256=profile_key_sha.lower(),
                scope=scope,
                allowed_scopes=effective_scopes,
                verified_at_utc=verified_at,
                valid_until_utc=valid_until,
                profile_sha256=actual_sha256,
            ),
            None,
        )

    def _prepare_dispatch(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> Tuple[Optional[_ValidatedDispatchPlan], Optional[ProviderResult], Optional[AIEgressDenied]]:
        # 1. Request structural & safety bounds
        bound_err = self._validate_request_bounds(request)
        if bound_err is not None:
            code, msg = bound_err
            return None, self._build_denied_result(request, error_code=code, error_message=msg), None

        # 2. Egress privacy gate BEFORE transport
        try:
            sanitized_messages = prepare_ai_messages(
                request.messages,
                tenant_id=request.tenant_id,
                known_pii=request.known_pii,
            )
        except AIEgressDenied as exc:
            denied = self._build_denied_result(
                request,
                error_code="ai_egress_denied",
                error_message=str(exc),
                error_type="AIEgressDenied",
            )
            return None, denied, exc

        # 3. Single API key resolution (and consistency check with any injected test client)
        api_key, key_err = self._resolve_api_key(request)
        if key_err is not None:
            code, msg = key_err
            return None, self._build_denied_result(request, error_code=code, error_message=msg), None
        assert api_key is not None

        if transport_client is not None:
            client_key = getattr(transport_client, "api_key", None)
            if isinstance(client_key, str) and client_key.strip():
                if _sha256_text(client_key.strip()) != _sha256_text(api_key):
                    return (
                        None,
                        self._build_denied_result(
                            request,
                            error_code="transport_client_key_mismatch",
                            error_message="Injected transport client API key does not match active key.",
                        ),
                        None,
                    )

        # 4. Profile hash, scope, allowlist, ZDR, expiry, keysha verification
        profile, profile_err = self._load_and_verify_profile(request, api_key=api_key)
        if profile_err is not None:
            code, msg, p_sha, acc_ref = profile_err
            return (
                None,
                self._build_denied_result(
                    request,
                    error_code=code,
                    error_message=msg,
                    profile_sha256=p_sha,
                    account_ref=acc_ref,
                ),
                None,
            )
        assert profile is not None

        return (
            _ValidatedDispatchPlan(
                sanitized_messages=sanitized_messages,
                profile=profile,
                api_key=api_key,
                timeout_seconds=float(request.timeout_seconds),
            ),
            None,
            None,
        )

    @staticmethod
    def _validate_and_build_success(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        response: Any,
    ) -> ProviderResult:
        usage = _extract_usage(response)
        headers = _extract_safe_headers(response)

        choices = getattr(response, "choices", None)
        if choices is None and isinstance(response, dict):
            choices = response.get("choices")
        if not isinstance(choices, (list, tuple)) or len(choices) == 0:
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                error_code="empty_choices",
                error_type="InvalidProviderResponse",
                error_message="Provider response contained no choices.",
                retryable=False,
                headers=headers,
            )

        first = choices[0]
        message = getattr(first, "message", None)
        if message is None and isinstance(first, dict):
            message = first.get("message")
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")

        if not isinstance(content, str) or not content.strip():
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                error_code="empty_content",
                error_type="InvalidProviderResponse",
                error_message="Provider response contained empty message content.",
                retryable=False,
                headers=headers,
            )

        parsed_json: Optional[Dict[str, Any]] = None
        if request.expect_json:
            try:
                parsed = json.loads(content)
            except (TypeError, json.JSONDecodeError):
                return ProviderResult(
                    outcome=ProviderOutcome.CONFIRMED_FAILURE,
                    dispatched=True,
                    model=request.model,
                    scope=request.scope,
                    account_ref=plan.profile.account_ref,
                    profile_sha256=plan.profile.profile_sha256,
                    usage=usage,
                    error_code="invalid_json_output",
                    error_type="InvalidProviderResponse",
                    error_message="Provider response content was not valid JSON.",
                    retryable=False,
                    headers=headers,
                )
            if not isinstance(parsed, dict):
                return ProviderResult(
                    outcome=ProviderOutcome.CONFIRMED_FAILURE,
                    dispatched=True,
                    model=request.model,
                    scope=request.scope,
                    account_ref=plan.profile.account_ref,
                    profile_sha256=plan.profile.profile_sha256,
                    usage=usage,
                    error_code="non_object_json_output",
                    error_type="InvalidProviderResponse",
                    error_message="Provider JSON output must be a JSON object.",
                    retryable=False,
                    headers=headers,
                )
            parsed_json = parsed

        return ProviderResult(
            outcome=ProviderOutcome.SUCCEEDED,
            dispatched=True,
            model=request.model,
            scope=request.scope,
            account_ref=plan.profile.account_ref,
            profile_sha256=plan.profile.profile_sha256,
            content=content,
            parsed_json=parsed_json,
            raw_response=response,
            usage=usage,
            status_code=200,
            headers=headers,
        )

    @staticmethod
    def _classify_exception(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        exc: Exception,
    ) -> ProviderResult:
        """Classify transport/provider errors by exact exception class & structured fields.

        NEVER infer success, rate limiting, or policy state from arbitrary message text.
        """
        exc_type = type(exc).__name__
        safe_msg = _sanitize_diagnostic_text(str(exc), secret=plan.api_key)
        headers = _extract_safe_headers(exc)

        if isinstance(
            exc,
            (
                APITimeoutError,
                asyncio.TimeoutError,
                TimeoutError,
                httpx.TimeoutException,
            ),
        ):
            return ProviderResult(
                outcome=ProviderOutcome.MAYBE_DISPATCHED,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                error_code="provider_timeout",
                error_type=exc_type,
                error_message=safe_msg,
                retryable=True,
                headers=headers,
            )

        if isinstance(exc, (APIConnectionError, httpx.ConnectError, httpx.TransportError)):
            return ProviderResult(
                outcome=ProviderOutcome.MAYBE_DISPATCHED,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                error_code="provider_connection_error",
                error_type=exc_type,
                error_message=safe_msg,
                retryable=True,
                headers=headers,
            )

        if isinstance(exc, APIStatusError):
            status_code = getattr(exc, "status_code", None)
            if status_code == 429:
                err_code = "rate_limited"
                retryable = True
            elif isinstance(status_code, int) and 500 <= status_code < 600:
                err_code = "provider_server_error"
                retryable = True
            elif status_code in (401, 403):
                err_code = "provider_auth_error"
                retryable = False
            else:
                err_code = "provider_http_error"
                retryable = False

            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                status_code=status_code if isinstance(status_code, int) else None,
                error_code=err_code,
                error_type=exc_type,
                error_message=safe_msg,
                retryable=retryable,
                headers=headers,
            )

        if isinstance(exc, (APIResponseValidationError, httpx.DecodingError)):
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                error_code="provider_response_validation_error",
                error_type=exc_type,
                error_message=safe_msg,
                retryable=False,
                headers=headers,
            )

        # Unclassified GroqError/APIError/Exception stays ambiguous (never promoted to SUCCEEDED)
        code = "provider_api_error" if isinstance(exc, (APIError, GroqError)) else "provider_transport_unknown"
        return ProviderResult(
            outcome=ProviderOutcome.MAYBE_DISPATCHED,
            dispatched=True,
            model=request.model,
            scope=request.scope,
            account_ref=plan.profile.account_ref,
            profile_sha256=plan.profile.profile_sha256,
            error_code=code,
            error_type=exc_type,
            error_message=safe_msg,
            retryable=False,
            headers=headers,
        )

    @staticmethod
    def _build_completion_kwargs(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
    ) -> Dict[str, Any]:
        kwargs: Dict[str, Any] = {
            "model": request.model,
            "messages": plan.sanitized_messages,
            "temperature": request.temperature,
        }
        if request.response_format is not None:
            kwargs["response_format"] = request.response_format
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        return kwargs

    @staticmethod
    def _build_async_sdk_client(api_key: str, *, timeout_seconds: float) -> Tuple[AsyncGroq, httpx.AsyncClient]:
        bounded_timeout = min(float(timeout_seconds), MAX_TIMEOUT_SECONDS)
        http_client = httpx.AsyncClient(
            verify=certifi.where(),
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            timeout=httpx.Timeout(bounded_timeout, connect=min(10.0, bounded_timeout)),
        )
        sdk_client = AsyncGroq(
            api_key=api_key,
            http_client=http_client,
            max_retries=0,
            timeout=bounded_timeout,
        )
        return sdk_client, http_client

    @staticmethod
    def _build_sync_sdk_client(api_key: str, *, timeout_seconds: float) -> Tuple[Groq, httpx.Client]:
        bounded_timeout = min(float(timeout_seconds), MAX_TIMEOUT_SECONDS)
        http_client = httpx.Client(
            verify=certifi.where(),
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            timeout=httpx.Timeout(bounded_timeout, connect=min(10.0, bounded_timeout)),
        )
        sdk_client = Groq(
            api_key=api_key,
            http_client=http_client,
            max_retries=0,
            timeout=bounded_timeout,
        )
        return sdk_client, http_client

    async def execute_async(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Verify policy & profile fail-closed, dispatch async if valid, return ProviderResult."""
        plan, denied_result, _egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client
        )
        if denied_result is not None:
            return denied_result
        assert plan is not None

        kwargs = self._build_completion_kwargs(request, plan)
        owned_http: Optional[httpx.AsyncClient] = None
        client = transport_client
        if client is None:
            client, owned_http = self._build_async_sdk_client(
                plan.api_key, timeout_seconds=plan.timeout_seconds
            )

        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(**kwargs),
                timeout=plan.timeout_seconds,
            )
            return self._validate_and_build_success(request, plan, response)
        except Exception as exc:
            return self._classify_exception(request, plan, exc)
        finally:
            if owned_http is not None:
                await owned_http.aclose()

    def execute_sync(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Verify policy & profile fail-closed, dispatch sync if valid, return ProviderResult."""
        plan, denied_result, _egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client
        )
        if denied_result is not None:
            return denied_result
        assert plan is not None

        kwargs = self._build_completion_kwargs(request, plan)
        owned_http: Optional[httpx.Client] = None
        client = transport_client
        if client is None:
            client, owned_http = self._build_sync_sdk_client(
                plan.api_key, timeout_seconds=plan.timeout_seconds
            )

        try:
            response = client.chat.completions.create(**kwargs)
            return self._validate_and_build_success(request, plan, response)
        except Exception as exc:
            return self._classify_exception(request, plan, exc)
        finally:
            if owned_http is not None:
                owned_http.close()

    async def invoke_async(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Execute async request, raising AIEgressDenied or ProviderGatewayError on failure."""
        plan, denied_result, egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client
        )
        if egress_exc is not None:
            raise egress_exc
        if denied_result is not None:
            raise ProviderGatewayDeniedError(
                denied_result.error_message or denied_result.error_code or "Provider request denied.",
                result=denied_result,
            )
        assert plan is not None

        kwargs = self._build_completion_kwargs(request, plan)
        owned_http: Optional[httpx.AsyncClient] = None
        client = transport_client
        if client is None:
            client, owned_http = self._build_async_sdk_client(
                plan.api_key, timeout_seconds=plan.timeout_seconds
            )

        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(**kwargs),
                timeout=plan.timeout_seconds,
            )
            result = self._validate_and_build_success(request, plan, response)
        except Exception as exc:
            result = self._classify_exception(request, plan, exc)
        finally:
            if owned_http is not None:
                await owned_http.aclose()

        if result.outcome != ProviderOutcome.SUCCEEDED:
            raise ProviderDispatchError(
                result.error_message or result.error_code or "Provider dispatch failed.",
                result=result,
            )
        return result

    def invoke_sync(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Execute sync request, raising AIEgressDenied or ProviderGatewayError on failure."""
        plan, denied_result, egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client
        )
        if egress_exc is not None:
            raise egress_exc
        if denied_result is not None:
            raise ProviderGatewayDeniedError(
                denied_result.error_message or denied_result.error_code or "Provider request denied.",
                result=denied_result,
            )
        assert plan is not None

        kwargs = self._build_completion_kwargs(request, plan)
        owned_http: Optional[httpx.Client] = None
        client = transport_client
        if client is None:
            client, owned_http = self._build_sync_sdk_client(
                plan.api_key, timeout_seconds=plan.timeout_seconds
            )

        try:
            response = client.chat.completions.create(**kwargs)
            result = self._validate_and_build_success(request, plan, response)
        except Exception as exc:
            result = self._classify_exception(request, plan, exc)
        finally:
            if owned_http is not None:
                owned_http.close()

        if result.outcome != ProviderOutcome.SUCCEEDED:
            raise ProviderDispatchError(
                result.error_message or result.error_code or "Provider dispatch failed.",
                result=result,
            )
        return result


_DEFAULT_GATEWAY = ProviderGateway()


def get_provider_gateway() -> ProviderGateway:
    """Return the shared default ProviderGateway instance."""
    return _DEFAULT_GATEWAY
