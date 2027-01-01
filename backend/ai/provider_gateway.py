"""Centralized, fail-closed ProviderGateway for external LLM transport (T017).

Separates transport mechanics and pre-dispatch verification from domain state,
database writes, quota accounting, and UI error formatting.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import socket
import threading
import time
import weakref
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

import certifi
import httpcore
import httpcore._backends.sync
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
    get_ai_provider_profile_b64,
    get_ai_provider_profile_path,
    get_ai_provider_profile_sha256,
)
from backend.services.ai_egress_policy import AIEgressDenied, prepare_ai_messages
from backend.services.provider_capacity_service import (
    PROVIDER_CAPACITY_ERROR_CODE,
    LimitGroupSpec,
    ProviderCapacityLease,
    ProviderCapacityService,
    ProviderCapacityUnavailableError,
    resolve_limit_specs_from_profile_data,
)

DEFAULT_GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
GROQ_CHAT_COMPLETIONS_SUFFIX = "/openai/v1/chat/completions"
MAX_TIMEOUT_SECONDS = 30.0
MIN_TIMEOUT_SECONDS = 0.1
DEFAULT_TIMEOUT_SECONDS = 25.0
MAX_MESSAGES_DEFAULT = 64
MAX_TOTAL_CHARS_DEFAULT = 120_000
MAX_PROVIDER_PROFILE_BYTES = 1_000_000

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
SUPPORTED_FINISH_REASON = "stop"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_KEY_REDACTION_PATTERN = re.compile(r"gsk_[A-Za-z0-9_-]+")
_BEARER_REDACTION_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9._-]+", re.IGNORECASE)
_HEX64_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Keep the public capacity error stable. Only bounded categories can reach
# the administrator probe, never the underlying exception or window counts.
_CAPACITY_DIAGNOSTICS = {
    "capacity_store_unavailable": "capacity_store",
    "unbounded_session_checkout": "capacity_store",
    "capacity_handoff_failed": "capacity_store",
    "capacity_lock_timeout": "capacity_busy",
    "concurrency_exhausted": "capacity_busy",
    "request_exceeds_window_limit": "capacity_size",
    "tpm_exhausted": "capacity_minute",
    "rpm_exhausted": "capacity_minute",
    "tpd_exhausted": "capacity_day",
    "rpd_exhausted": "capacity_day",
    "provider_reset_cooldown_minute": "capacity_cooldown",
    "provider_reset_cooldown_day": "capacity_cooldown",
}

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
    user_id: Optional[int] = None
    ai_reservation_id: Optional[str] = None
    client_request_id: Optional[str] = None
    conversation_id: Optional[str] = None
    enforce_provider_capacity: bool = True
    capacity_wait_seconds: Optional[float] = None
    app_bind: Any = None
    system_bind: Any = None


@dataclass(frozen=True)
class PreSendNonExecutionEvidence:
    """Typed proof that a provider attempt failed before wire transmission began."""

    proven_not_executed: bool
    phase: str
    reason: str
    wire_write_started: bool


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
    finish_reason: Optional[str] = None
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    retryable: bool = False
    headers: Dict[str, str] = field(default_factory=dict)
    capacity_reconciled: bool = True
    capacity_reconcile_pending: bool = False
    capacity_lease: Optional[Any] = None
    proven_not_executed: bool = False
    non_execution_evidence: Optional[PreSendNonExecutionEvidence] = None
    attempt_count: int = 0
    retry_count: int = 0
    retry_refused_reason: Optional[str] = None
    capacity_diagnostic: Optional[str] = None


class ProviderGatewayError(ValueError):
    """Base error raised by invoking helpers when outcome is not SUCCEEDED."""

    def __init__(self, message: str, *, result: ProviderResult):
        super().__init__(message)
        self.result = result


class ProviderGatewayDeniedError(ProviderGatewayError):
    """Raised when pre-dispatch verification fails closed (zero network calls)."""


class ProviderDispatchError(ProviderGatewayError):
    """Raised on CONFIRMED_FAILURE or MAYBE_DISPATCHED after dispatch started."""


class _PreSendWireViolation(RuntimeError):
    """Raised before wire transmission if final HTTP request violates profile/key binding."""

    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code


class ProviderPreSendNotExecutedError(RuntimeError):
    """Explicit typed error proving an attempt failed before wire transmission began."""

    def __init__(self, error_code: str, message: str, *, phase: str = "tcp_connect"):
        super().__init__(message)
        self.error_code = error_code
        self.phase = phase


class ProviderTestTransportDouble:
    """Explicit non-production in-memory test double for ProviderGateway dispatch tests.

    Always rejected when ENVIRONMENT == "production". Sync doubles must provide a
    callable abort_fn so the deadline cancellation contract remains verifiable.
    """

    def __init__(
        self,
        *,
        create_fn: Callable[..., Any],
        is_async: bool,
        abort_fn: Optional[Callable[[], None]] = None,
    ):
        self.create_fn = create_fn
        self.is_async = bool(is_async)
        self.abort_fn = abort_fn
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=create_fn)
        )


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


def _derive_sdk_base_url(endpoint: str) -> Optional[str]:
    """Validate chat completions endpoint URL and derive the SDK base_url."""
    if not isinstance(endpoint, str):
        return None
    clean = endpoint.strip()
    if not clean:
        return None
    parts = urlsplit(clean)
    if parts.query or parts.fragment or parts.username or parts.password:
        return None
    if not parts.hostname:
        return None
    if parts.scheme == "http":
        if parts.hostname.lower() not in _LOOPBACK_HOSTS:
            return None
    elif parts.scheme != "https":
        return None
    if not parts.path.endswith(GROQ_CHAT_COMPLETIONS_SUFFIX):
        return None
    prefix_path = parts.path[: -len(GROQ_CHAT_COMPLETIONS_SUFFIX)].rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{prefix_path}"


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


class _DeadlineSyncByteStream(httpx.SyncByteStream):
    """Wraps a sync HTTPX response byte stream and aborts immediately past deadline."""

    def __init__(
        self,
        inner: httpx.SyncByteStream,
        *,
        deadline_monotonic: float,
        timed_out_event: threading.Event,
        request: httpx.Request,
    ):
        self._inner = inner
        self._deadline_monotonic = deadline_monotonic
        self._timed_out_event = timed_out_event
        self._request = request

    def __iter__(self) -> Iterator[bytes]:
        iterator = iter(self._inner)
        while True:
            if self._timed_out_event.is_set() or time.monotonic() >= self._deadline_monotonic:
                self._timed_out_event.set()
                self.close()
                raise httpx.ReadTimeout(
                    "Total synchronous request deadline exceeded during response read.",
                    request=self._request,
                )
            try:
                chunk = next(iterator)
            except StopIteration:
                break
            if self._timed_out_event.is_set() or time.monotonic() >= self._deadline_monotonic:
                self._timed_out_event.set()
                self.close()
                raise httpx.ReadTimeout(
                    "Total synchronous request deadline exceeded after chunk read.",
                    request=self._request,
                )
            yield chunk

    def close(self) -> None:
        self._inner.close()


@dataclass
class _ActiveCallGuard:
    """Per-dispatch isolated wire guard, deadline state, and socket/DNS abort registry."""

    verifier: Callable[[httpx.Request], None]
    deadline_monotonic: float
    timed_out_event: threading.Event
    lock: threading.Lock = field(default_factory=threading.Lock)
    wake_conditions: set[threading.Condition] = field(default_factory=set)
    active_sockets: weakref.WeakSet[socket.socket] = field(default_factory=weakref.WeakSet)
    wire_write_started: bool = False
    pre_send_non_execution_phase: Optional[str] = None

    def register_condition(self, cond: threading.Condition) -> None:
        with self.lock:
            self.wake_conditions.add(cond)

    def unregister_condition(self, cond: threading.Condition) -> None:
        with self.lock:
            self.wake_conditions.discard(cond)

    def register_socket(self, sock: socket.socket) -> None:
        with self.lock:
            self.active_sockets.add(sock)

    def unregister_socket(self, sock: socket.socket) -> None:
        with self.lock:
            self.active_sockets.discard(sock)

    def clear(self) -> None:
        with self.lock:
            self.wake_conditions.clear()
            self.active_sockets.clear()

    def abort(self) -> None:
        self.timed_out_event.set()
        with self.lock:
            conditions = list(self.wake_conditions)
            sockets = list(self.active_sockets)
        for cond in conditions:
            with cond:
                cond.notify_all()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


_CURRENT_CALL_GUARD: ContextVar[Optional[_ActiveCallGuard]] = ContextVar(
    "_CURRENT_CALL_GUARD",
    default=None,
)


@dataclass
class _ClientGuardLease:
    """Ref-counted shared http_client guard installation state."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    ref_count: int = 0
    is_async: bool = False
    orig_transport: Any = None
    orig_mounts: Dict[Any, Any] = field(default_factory=dict)
    wrapped_backends: List[Tuple[Any, Any]] = field(default_factory=list)
    wrapped_streams: List[Tuple[Any, Any, Any]] = field(default_factory=list)


_CLIENT_GUARD_LEASES: "weakref.WeakKeyDictionary[Any, _ClientGuardLease]" = (
    weakref.WeakKeyDictionary()
)
_CLIENT_GUARD_LEASES_LOCK = threading.Lock()


def _get_client_lease(http_client: Any, *, is_async: bool) -> _ClientGuardLease:
    with _CLIENT_GUARD_LEASES_LOCK:
        lease = _CLIENT_GUARD_LEASES.get(http_client)
        if lease is None:
            lease = _ClientGuardLease(is_async=is_async)
            _CLIENT_GUARD_LEASES[http_client] = lease
        return lease


def _extract_stream_socket(stream: Any) -> Optional[socket.socket]:
    """Return the underlying socket for a sync httpcore stream when available."""
    if stream is None:
        return None
    sock = getattr(stream, "_sock", None)
    if isinstance(sock, socket.socket):
        return sock
    get_extra = getattr(stream, "get_extra_info", None)
    if callable(get_extra):
        try:
            sock = get_extra("socket")
        except Exception:
            sock = None
        if isinstance(sock, socket.socket):
            return sock
    return None


class _CallBoundSyncStream(httpcore.NetworkStream):
    """Wrap a sync httpcore stream so cached or fresh sockets bind to the active call guard."""

    def __init__(self, inner: httpcore.NetworkStream) -> None:
        self._inner = inner

    @property
    def _sock(self) -> Any:
        return getattr(self._inner, "_sock", None)

    def _bind_to_guard(
        self,
        *,
        for_write: bool,
        timeout: Optional[float],
    ) -> Tuple[Optional[_ActiveCallGuard], Optional[float]]:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is None:
            return None, timeout
        sock = _extract_stream_socket(self._inner)
        if sock is not None:
            guard.register_socket(sock)
        remaining = guard.deadline_monotonic - time.monotonic()
        if guard.timed_out_event.is_set() or remaining <= 0:
            guard.timed_out_event.set()
            guard.abort()
            exc_cls = httpcore.WriteTimeout if for_write else httpcore.ReadTimeout
            raise exc_cls("Sync provider stream deadline exceeded.")
        bounded_timeout = min(remaining, timeout) if timeout is not None else remaining
        return guard, bounded_timeout

    def read(self, max_bytes: int, timeout: Optional[float] = None) -> bytes:
        guard, bounded_timeout = self._bind_to_guard(for_write=False, timeout=timeout)
        try:
            return self._inner.read(max_bytes, timeout=bounded_timeout)
        except Exception as exc:
            if guard is not None and (
                guard.timed_out_event.is_set()
                or time.monotonic() >= guard.deadline_monotonic
            ):
                guard.timed_out_event.set()
                raise httpcore.ReadTimeout(
                    "Sync provider read aborted at deadline."
                ) from exc
            raise

    def write(self, buffer: bytes, timeout: Optional[float] = None) -> None:
        guard, bounded_timeout = self._bind_to_guard(for_write=True, timeout=timeout)
        if guard is not None:
            guard.wire_write_started = True
        try:
            self._inner.write(buffer, timeout=bounded_timeout)
        except Exception as exc:
            if guard is not None and (
                guard.timed_out_event.is_set()
                or time.monotonic() >= guard.deadline_monotonic
            ):
                guard.timed_out_event.set()
                raise httpcore.WriteTimeout(
                    "Sync provider write aborted at deadline."
                ) from exc
            raise

    def close(self) -> None:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is not None:
            sock = _extract_stream_socket(self._inner)
            if sock is not None:
                guard.unregister_socket(sock)
        self._inner.close()

    def start_tls(
        self,
        ssl_context: Any,
        server_hostname: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> httpcore.NetworkStream:
        guard, bounded_timeout = self._bind_to_guard(for_write=False, timeout=timeout)
        try:
            tls_stream = self._inner.start_tls(
                ssl_context,
                server_hostname=server_hostname,
                timeout=bounded_timeout,
            )
        except Exception as exc:
            if guard is not None:
                if (
                    guard.timed_out_event.is_set()
                    or time.monotonic() >= guard.deadline_monotonic
                ):
                    guard.timed_out_event.set()
                    raise httpcore.ConnectTimeout(
                        "Sync provider TLS handshake aborted at deadline."
                    ) from exc
                if not guard.wire_write_started and isinstance(
                    exc, (httpcore.ConnectError, OSError)
                ):
                    guard.pre_send_non_execution_phase = "tls_handshake"
            raise
        if isinstance(tls_stream, _CallBoundSyncStream):
            return tls_stream
        wrapped = _CallBoundSyncStream(tls_stream)
        if guard is not None:
            tls_sock = _extract_stream_socket(tls_stream)
            if tls_sock is not None:
                guard.register_socket(tls_sock)
        return wrapped

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _CancellableSyncNetworkBackend(httpcore.NetworkBackend):
    """Wrap a sync httpcore backend so pre-socket DNS and TCP connect obey deadline & abort."""

    def __init__(self, inner: httpcore.NetworkBackend) -> None:
        self._inner = inner

    @staticmethod
    def _resolve_with_deadline(
        host: str,
        port: int,
        *,
        guard: _ActiveCallGuard,
        timeout: Optional[float],
    ) -> List[Any]:
        remaining = guard.deadline_monotonic - time.monotonic()
        effective_timeout = min(remaining, timeout) if timeout is not None else remaining
        if guard.timed_out_event.is_set() or effective_timeout <= 0:
            guard.timed_out_event.set()
            raise httpcore.ConnectTimeout("Sync provider DNS resolution deadline exceeded.")

        cond = threading.Condition()
        done_event = threading.Event()
        result_holder: Dict[str, Any] = {}

        def _resolve() -> None:
            try:
                result_holder["addrs"] = socket.getaddrinfo(
                    host, port, 0, socket.SOCK_STREAM
                )
            except BaseException as exc:
                result_holder["exc"] = exc
            finally:
                done_event.set()
                with cond:
                    cond.notify_all()

        guard.register_condition(cond)
        resolver = threading.Thread(
            target=_resolve,
            name="dentix-dns-resolver",
            daemon=True,
        )
        resolver.start()
        try:
            wait_deadline = time.monotonic() + effective_timeout
            with cond:
                while not done_event.is_set():
                    if guard.timed_out_event.is_set():
                        raise httpcore.ConnectTimeout(
                            "Sync provider DNS resolution aborted by deadline."
                        )
                    left = min(
                        wait_deadline - time.monotonic(),
                        guard.deadline_monotonic - time.monotonic(),
                    )
                    if left <= 0:
                        guard.timed_out_event.set()
                        raise httpcore.ConnectTimeout(
                            "Sync provider DNS resolution deadline exceeded."
                        )
                    cond.wait(timeout=left)
        finally:
            guard.unregister_condition(cond)
            if done_event.is_set():
                resolver.join(timeout=0.05)

        if guard.timed_out_event.is_set() or time.monotonic() >= guard.deadline_monotonic:
            guard.timed_out_event.set()
            raise httpcore.ConnectTimeout(
                "Sync provider DNS resolution deadline exceeded before connect."
            )
        if "exc" in result_holder:
            exc = result_holder["exc"]
            if isinstance(exc, OSError):
                if not guard.timed_out_event.is_set() and not guard.wire_write_started:
                    guard.pre_send_non_execution_phase = "dns"
                raise httpcore.ConnectError(str(exc)) from exc
            raise exc
        addrs = list(result_holder.get("addrs") or ())
        if not addrs:
            if not guard.timed_out_event.is_set() and not guard.wire_write_started:
                guard.pre_send_non_execution_phase = "dns"
            raise httpcore.ConnectError(f"getaddrinfo({host!r}, {port!r}) returned an empty list")
        return addrs

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is None:
            return self._inner.connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        addrs = self._resolve_with_deadline(host, port, guard=guard, timeout=timeout)
        last_err: Optional[OSError] = None
        for af, socktype, proto, _canonname, sa in addrs:
            if guard.timed_out_event.is_set() or time.monotonic() >= guard.deadline_monotonic:
                guard.timed_out_event.set()
                raise httpcore.ConnectTimeout(
                    "Sync provider TCP connect aborted after deadline."
                )
            sock: Optional[socket.socket] = None
            try:
                sock = socket.socket(af, socktype, proto)
                guard.register_socket(sock)
                if guard.timed_out_event.is_set():
                    raise httpcore.ConnectTimeout(
                        "Sync provider TCP connect aborted before connect."
                    )
                remaining = guard.deadline_monotonic - time.monotonic()
                step_timeout = min(remaining, timeout) if timeout is not None else remaining
                if step_timeout <= 0:
                    guard.timed_out_event.set()
                    raise httpcore.ConnectTimeout(
                        "Sync provider TCP connect deadline exceeded."
                    )
                sock.settimeout(step_timeout)
                if local_address is not None:
                    sock.bind((local_address, 0))
                sock.connect(sa)
                if guard.timed_out_event.is_set() or time.monotonic() >= guard.deadline_monotonic:
                    guard.timed_out_event.set()
                    raise httpcore.ConnectTimeout(
                        "Sync provider TCP connect finished after deadline."
                    )
                for option in socket_options or ():
                    sock.setsockopt(*option)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return _CallBoundSyncStream(httpcore._backends.sync.SyncStream(sock))
            except httpcore.ConnectError:
                if not guard.timed_out_event.is_set() and not guard.wire_write_started:
                    guard.pre_send_non_execution_phase = "tcp_connect"
                if sock is not None:
                    guard.unregister_socket(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
                raise
            except httpcore.ConnectTimeout:
                if sock is not None:
                    guard.unregister_socket(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
                raise
            except socket.timeout as exc:
                last_err = exc
                if sock is not None:
                    guard.unregister_socket(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
                if guard.timed_out_event.is_set() or time.monotonic() >= guard.deadline_monotonic:
                    raise httpcore.ConnectTimeout(str(exc)) from exc
            except OSError as exc:
                last_err = exc
                if sock is not None:
                    guard.unregister_socket(sock)
                    try:
                        sock.close()
                    except OSError:
                        pass
                if guard.timed_out_event.is_set():
                    raise httpcore.ConnectTimeout(
                        "Sync provider TCP connect aborted after deadline."
                    ) from exc

        if isinstance(last_err, socket.timeout):
            raise httpcore.ConnectTimeout(str(last_err)) from last_err
        if last_err is not None:
            if not guard.timed_out_event.is_set() and not guard.wire_write_started:
                guard.pre_send_non_execution_phase = "tcp_connect"
            raise httpcore.ConnectError(str(last_err)) from last_err
        raise httpcore.ConnectError(f"Failed to connect to {host}:{port}")

    def connect_unix_socket(
        self,
        path: str,
        timeout: Optional[float] = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        return self._inner.connect_unix_socket(
            path,
            timeout=timeout,
            socket_options=socket_options,
        )

    def sleep(self, seconds: float) -> None:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is None:
            self._inner.sleep(seconds)
            return
        remaining = guard.deadline_monotonic - time.monotonic()
        if guard.timed_out_event.is_set() or remaining <= 0:
            raise httpcore.ConnectTimeout("Sync provider sleep interrupted by deadline.")
        self._inner.sleep(min(seconds, remaining))


class _DeadlineSyncTransport(httpx.BaseTransport):
    """HTTPX sync transport delegating wire verification & deadline checks to per-call ContextVar."""

    def __init__(self, inner: httpx.BaseTransport):
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is None:
            raise _PreSendWireViolation(
                "wire_guard_missing_context",
                "Sync wire guard invoked without an active per-call guard context.",
            )
        guard.verifier(request)

        remaining = guard.deadline_monotonic - time.monotonic()
        if guard.timed_out_event.is_set() or remaining <= 0:
            guard.timed_out_event.set()
            raise httpx.ReadTimeout(
                "Total synchronous request deadline exceeded before dispatch.",
                request=request,
            )

        request.extensions["timeout"] = httpx.Timeout(
            remaining,
            connect=min(remaining, 10.0),
            read=remaining,
            write=remaining,
            pool=remaining,
        ).as_dict()
        response = self._inner.handle_request(request)

        if guard.timed_out_event.is_set() or time.monotonic() >= guard.deadline_monotonic:
            guard.timed_out_event.set()
            response.close()
            raise httpx.ReadTimeout(
                "Total synchronous request deadline exceeded receiving headers.",
                request=request,
            )

        response.stream = _DeadlineSyncByteStream(
            response.stream,
            deadline_monotonic=guard.deadline_monotonic,
            timed_out_event=guard.timed_out_event,
            request=request,
        )
        return response

    def close(self) -> None:
        self._inner.close()


class _GuardedAsyncTransport(httpx.AsyncBaseTransport):
    """HTTPX async transport delegating wire verification to per-call ContextVar."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        guard = _CURRENT_CALL_GUARD.get()
        if guard is None:
            raise _PreSendWireViolation(
                "wire_guard_missing_context",
                "Async wire guard invoked without an active per-call guard context.",
            )
        guard.verifier(request)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _collect_http_transports(http_client: Any) -> List[Any]:
    """Return primary transport and mounted transports configured on an httpx client."""
    transports: List[Any] = []
    primary = getattr(http_client, "_transport", None)
    if primary is not None:
        transports.append(primary)
    mounts = getattr(http_client, "_mounts", None)
    if isinstance(mounts, Mapping):
        for mount_transport in mounts.values():
            if mount_transport is not None:
                transports.append(mount_transport)
    return transports


def _unwrap_sync_transport(transport: Any) -> Any:
    current = transport
    while isinstance(current, _DeadlineSyncTransport):
        current = current._inner
    return current


def _unwrap_async_transport(transport: Any) -> Any:
    current = transport
    while isinstance(current, _GuardedAsyncTransport):
        current = current._inner
    return current


def _shutdown_http_client_sockets(http_client: Any) -> None:
    """Actively shutdown live sockets in httpcore pools to unblock stalled sync I/O."""
    for transport in _collect_http_transports(http_client):
        inner = _unwrap_sync_transport(transport)
        pool = getattr(inner, "_pool", None)
        if pool is None:
            continue
        connections = list(getattr(pool, "_connections", None) or ())
        for conn in connections:
            inner_conn = getattr(conn, "_connection", None)
            net_stream = getattr(inner_conn, "_network_stream", None)
            sock = getattr(net_stream, "_sock", None)
            if isinstance(sock, socket.socket):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass


@dataclass(frozen=True)
class _VerifiedProfile:
    schema: str
    status: str
    provider: str
    tier: str
    account_ref: str
    inference_apis_zdr: bool
    allowed_endpoint: str
    base_url: str
    allowlist: Tuple[str, ...]
    key_sha256: str
    scope: str
    allowed_scopes: Tuple[str, ...]
    verified_at_utc: datetime
    valid_until_utc: datetime
    profile_sha256: str
    default_limit_spec: LimitGroupSpec
    model_limit_groups: Mapping[str, LimitGroupSpec] = field(default_factory=dict)

    def resolve_limit_spec(self, model: str) -> LimitGroupSpec:
        return self.model_limit_groups.get(model, self.default_limit_spec)


@dataclass(frozen=True)
class _ValidatedDispatchPlan:
    sanitized_messages: List[Dict[str, Any]]
    profile: _VerifiedProfile
    api_key: str
    timeout_seconds: float


class ProviderGateway:
    """Fail-closed transport gateway for Groq chat/completion inference."""

    def __init__(
        self,
        *,
        clock: Any = None,
        default_endpoint: str = DEFAULT_GROQ_ENDPOINT,
        default_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ):
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.default_endpoint = default_endpoint
        self.default_timeout_seconds = default_timeout_seconds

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
        if request.capacity_wait_seconds is not None and (
            not isinstance(request.capacity_wait_seconds, (int, float))
            or isinstance(request.capacity_wait_seconds, bool)
            or request.capacity_wait_seconds < 0.0
            or request.capacity_wait_seconds > MAX_TIMEOUT_SECONDS
        ):
            return (
                "capacity_wait_out_of_bounds",
                f"capacity_wait_seconds must be between 0.0s and {MAX_TIMEOUT_SECONDS}s.",
            )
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
        req_path = (request.profile_path or "").strip()
        env_path = (get_ai_provider_profile_path() or "").strip()
        env_b64 = (get_ai_provider_profile_b64() or "").strip()
        expected_hash = (
            request.expected_profile_sha256 or get_ai_provider_profile_sha256() or ""
        ).strip().lower()

        if req_path:
            path_str = req_path
            use_b64 = False
        elif env_path and env_b64:
            return None, (
                "provider_profile_ambiguous_config",
                "Both AI_PROVIDER_PROFILE_PATH and AI_PROVIDER_PROFILE_B64 are configured; set only one.",
                None,
                None,
            )
        elif env_b64:
            path_str = ""
            use_b64 = True
        elif env_path:
            path_str = env_path
            use_b64 = False
        else:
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

        if use_b64:
            compact_b64 = "".join(env_b64.split())
            if len(compact_b64) > (MAX_PROVIDER_PROFILE_BYTES * 4 // 3) + 16:
                return None, (
                    "provider_profile_too_large",
                    "Configured provider profile exceeds maximum allowed size.",
                    None,
                    None,
                )
            try:
                raw_bytes = base64.b64decode(compact_b64.encode("ascii"), validate=True)
            except (ValueError, binascii.Error, UnicodeEncodeError):
                return None, (
                    "provider_profile_invalid_b64",
                    "Configured AI_PROVIDER_PROFILE_B64 is not valid base64.",
                    None,
                    None,
                )
            if len(raw_bytes) > MAX_PROVIDER_PROFILE_BYTES:
                return None, (
                    "provider_profile_too_large",
                    "Configured provider profile exceeds maximum allowed size.",
                    None,
                    None,
                )
        else:
            profile_file = Path(path_str)
            if not profile_file.is_file():
                return None, (
                    "provider_profile_not_found",
                    "Configured provider profile file does not exist.",
                    None,
                    None,
                )
            raw_bytes = profile_file.read_bytes()
            if len(raw_bytes) > MAX_PROVIDER_PROFILE_BYTES:
                return None, (
                    "provider_profile_too_large",
                    "Configured provider profile exceeds maximum allowed size.",
                    None,
                    None,
                )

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

        derived_base_url = _derive_sdk_base_url(allowed_endpoint.strip())
        if not derived_base_url:
            return None, (
                "profile_invalid_endpoint",
                "Verified profile allowed_endpoint is not a valid Groq chat completions URL.",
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

        try:
            default_limit_spec, model_limit_groups = resolve_limit_specs_from_profile_data(
                data,
                allowlist=allowlist,
            )
        except ValueError as exc:
            return None, (
                "profile_invalid_limits",
                f"Provider profile limits invalid: {exc}",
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
                base_url=derived_base_url,
                allowlist=allowlist,
                key_sha256=profile_key_sha.lower(),
                scope=scope,
                allowed_scopes=effective_scopes,
                verified_at_utc=verified_at,
                valid_until_utc=valid_until,
                profile_sha256=actual_sha256,
                default_limit_spec=default_limit_spec,
                model_limit_groups=model_limit_groups,
            ),
            None,
        )

    @staticmethod
    def _validate_transport_environment_and_client(
        *,
        profile: _VerifiedProfile,
        api_key: str,
        transport_client: Any = None,
        is_async: bool = False,
    ) -> Optional[Tuple[str, str]]:
        """Reject SDK env overrides and enforce verifiable, cancellable client contracts."""
        env_base_url = os.environ.get("GROQ_BASE_URL")
        if env_base_url is not None and env_base_url.strip():
            return (
                "env_base_url_override_forbidden",
                "GROQ_BASE_URL environment override is forbidden; transport URL is bound to the verified profile.",
            )

        env_custom_headers = os.environ.get("GROQ_CUSTOM_HEADERS")
        if env_custom_headers is not None and env_custom_headers.strip():
            return (
                "env_custom_headers_override_forbidden",
                "GROQ_CUSTOM_HEADERS environment override is forbidden; transport headers are bound to the verified key.",
            )

        if transport_client is None:
            return None

        env_name = (os.environ.get("ENVIRONMENT") or "development").strip().lower()
        if isinstance(transport_client, ProviderTestTransportDouble):
            if env_name == "production":
                return (
                    "transport_client_test_double_forbidden_in_production",
                    "Test transport double is forbidden in production.",
                )
            if transport_client.is_async != is_async:
                return (
                    "transport_client_mode_mismatch",
                    "Test transport double async/sync mode does not match gateway call.",
                )
            if not callable(transport_client.create_fn):
                return (
                    "transport_client_invalid",
                    "Test transport double create_fn must be callable.",
                )
            if not is_async and not callable(transport_client.abort_fn):
                return (
                    "transport_client_no_cancellation_contract",
                    "Synchronous transport double must declare an explicit abort_fn for deadline enforcement.",
                )
            return None

        if not isinstance(transport_client, (Groq, AsyncGroq)):
            return (
                "transport_client_unverifiable",
                "Injected transport_client does not implement verified Groq SDK or explicit test double contract.",
            )

        if is_async and not isinstance(transport_client, AsyncGroq):
            return (
                "transport_client_mode_mismatch",
                "Injected transport client must be AsyncGroq for async execution.",
            )
        if not is_async and not isinstance(transport_client, Groq):
            return (
                "transport_client_mode_mismatch",
                "Injected transport client must be Groq for synchronous execution.",
            )

        if getattr(transport_client, "max_retries", None) != 0:
            return (
                "transport_client_retries_forbidden",
                "Injected SDK client must configure max_retries=0.",
            )

        http_client = getattr(transport_client, "_client", None)
        expected_http_cls = httpx.AsyncClient if is_async else httpx.Client
        if not isinstance(http_client, expected_http_cls):
            return (
                "transport_client_invalid_http_client",
                "Injected SDK client must expose a verifiable httpx client.",
            )

        primary_transport = getattr(http_client, "_transport", None)
        mounts = getattr(http_client, "_mounts", {})
        if mounts is not None and not isinstance(mounts, Mapping):
            return (
                "transport_client_unverifiable_transport",
                "Injected HTTP client exposes non-mapping mounts.",
            )

        transports_to_check: List[Any] = [primary_transport]
        if isinstance(mounts, Mapping):
            transports_to_check.extend(v for v in mounts.values() if v is not None)

        if is_async:
            if not all(
                isinstance(_unwrap_async_transport(t), httpx.AsyncBaseTransport)
                for t in transports_to_check
            ):
                return (
                    "transport_client_unverifiable_transport",
                    "Injected AsyncGroq HTTP client transport is not wrappable for wire verification.",
                )
        else:
            if not all(
                isinstance(
                    _unwrap_sync_transport(t),
                    (httpx.HTTPTransport, httpx.MockTransport),
                )
                for t in transports_to_check
            ):
                return (
                    "transport_client_unverifiable_transport",
                    "Injected Groq HTTP client must use cancellable HTTPTransport or MockTransport.",
                )

        client_key = getattr(transport_client, "api_key", None)
        if not isinstance(client_key, str) or not client_key.strip():
            return (
                "transport_client_key_mismatch",
                "Injected transport client API key is missing.",
            )
        if _sha256_text(client_key.strip()) != _sha256_text(api_key):
            return (
                "transport_client_key_mismatch",
                "Injected transport client API key does not match verified key.",
            )

        raw_base = getattr(transport_client, "base_url", None)
        base_str = str(raw_base or "").strip().rstrip("/")
        if base_str != profile.base_url:
            return (
                "transport_client_endpoint_mismatch",
                "Injected transport client base_url does not match verified profile endpoint.",
            )

        expected_auth = f"Bearer {api_key}"
        for header_attr in ("_custom_headers", "default_headers"):
            hdr_map = getattr(transport_client, header_attr, None)
            if isinstance(hdr_map, Mapping):
                for hdr_name, hdr_val in hdr_map.items():
                    lname = str(hdr_name).strip().lower()
                    if lname in {"authorization", "proxy-authorization"}:
                        if header_attr == "_custom_headers" or str(hdr_val) != expected_auth:
                            return (
                                "transport_client_auth_mismatch",
                                "Injected transport client overrides Authorization header.",
                            )
                    elif lname in {"host", "x-forwarded-host"}:
                        return (
                            "transport_client_host_override_forbidden",
                            "Injected transport client overrides Host routing header.",
                        )

        auth_headers = getattr(transport_client, "auth_headers", None)
        if isinstance(auth_headers, Mapping):
            auth_vals = [
                str(v)
                for k, v in auth_headers.items()
                if str(k).strip().lower() == "authorization"
            ]
            if len(auth_vals) != 1 or auth_vals[0] != expected_auth:
                return (
                    "transport_client_auth_mismatch",
                    "Injected transport client auth_headers do not match verified key.",
                )

        inner_headers = getattr(http_client, "headers", None)
        if isinstance(inner_headers, Mapping):
            for hdr_name, hdr_val in inner_headers.items():
                lname = str(hdr_name).strip().lower()
                if lname in {"authorization", "proxy-authorization"} and str(hdr_val) != expected_auth:
                    return (
                        "transport_client_auth_mismatch",
                        "Injected transport client inner HTTP client overrides Authorization header.",
                    )
                if lname in {"host", "x-forwarded-host"}:
                    return (
                        "transport_client_host_override_forbidden",
                        "Injected transport client inner HTTP client overrides Host routing header.",
                    )

        return None

    def _prepare_dispatch(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
        is_async: bool = False,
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

        # 3. Single API key resolution
        api_key, key_err = self._resolve_api_key(request)
        if key_err is not None:
            code, msg = key_err
            return None, self._build_denied_result(request, error_code=code, error_message=msg), None
        assert api_key is not None

        # 4. Profile hash, scope, allowlist, ZDR, expiry, keysha, endpoint verification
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

        # 5. Transport env override & injected client binding verification
        transport_err = self._validate_transport_environment_and_client(
            profile=profile,
            api_key=api_key,
            transport_client=transport_client,
            is_async=is_async,
        )
        if transport_err is not None:
            code, msg = transport_err
            return (
                None,
                self._build_denied_result(
                    request,
                    error_code=code,
                    error_message=msg,
                    profile_sha256=profile.profile_sha256,
                    account_ref=profile.account_ref,
                ),
                None,
            )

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
                finish_reason=None,
                error_code="empty_choices",
                error_type="InvalidProviderResponse",
                error_message="Provider response contained no choices.",
                retryable=False,
                headers=headers,
            )

        first = choices[0]
        raw_finish = getattr(first, "finish_reason", None)
        if raw_finish is None and isinstance(first, dict):
            raw_finish = first.get("finish_reason")
        finish_reason = (
            raw_finish.strip() if isinstance(raw_finish, str) and raw_finish.strip() else None
        )

        if finish_reason is None:
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                finish_reason=None,
                error_code="missing_finish_reason",
                error_type="InvalidProviderResponse",
                error_message="Provider response missing required finish_reason.",
                retryable=False,
                headers=headers,
            )
        if finish_reason == "length":
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                finish_reason=finish_reason,
                error_code="response_truncated",
                error_type="InvalidProviderResponse",
                error_message="Provider response was truncated (finish_reason=length).",
                retryable=False,
                headers=headers,
            )
        if finish_reason == "content_filter":
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                finish_reason=finish_reason,
                error_code="response_content_filtered",
                error_type="InvalidProviderResponse",
                error_message="Provider response was filtered (finish_reason=content_filter).",
                retryable=False,
                headers=headers,
            )
        if finish_reason != SUPPORTED_FINISH_REASON:
            return ProviderResult(
                outcome=ProviderOutcome.CONFIRMED_FAILURE,
                dispatched=True,
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                usage=usage,
                finish_reason=finish_reason,
                error_code="unsupported_finish_reason",
                error_type="InvalidProviderResponse",
                error_message=f"Unsupported provider finish_reason: {finish_reason}.",
                retryable=False,
                headers=headers,
            )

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
                finish_reason=finish_reason,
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
                    finish_reason=finish_reason,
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
                    finish_reason=finish_reason,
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
            finish_reason=finish_reason,
            status_code=200,
            headers=headers,
        )

    @staticmethod
    def _unwrap_pre_send_wire_violation(exc: BaseException) -> Optional[_PreSendWireViolation]:
        """Return _PreSendWireViolation if it caused an SDK wrapper exception (e.g. APIConnectionError)."""
        seen: set[int] = set()
        current: Optional[BaseException] = exc
        while current is not None and id(current) not in seen:
            if isinstance(current, _PreSendWireViolation):
                return current
            seen.add(id(current))
            current = current.__cause__ or current.__context__
        return None

    @staticmethod
    def _extract_pre_send_non_execution_evidence(
        exc: BaseException,
        *,
        call_guard: Optional[_ActiveCallGuard] = None,
    ) -> Optional[PreSendNonExecutionEvidence]:
        """Return typed proof of pre-send non-execution ONLY when strictly proven.

        Never treats timeouts, 429/HTTP status errors, response validation errors,
        arbitrary exception text, or post-write errors as evidence.
        """
        seen: set[int] = set()
        chain: List[BaseException] = []
        current: Optional[BaseException] = exc
        while current is not None and id(current) not in seen:
            chain.append(current)
            seen.add(id(current))
            current = current.__cause__ or current.__context__

        for item in chain:
            if isinstance(
                item,
                (
                    APITimeoutError,
                    asyncio.TimeoutError,
                    TimeoutError,
                    httpx.TimeoutException,
                    httpcore.ConnectTimeout,
                    APIStatusError,
                    APIResponseValidationError,
                    httpx.DecodingError,
                    AIEgressDenied,
                    _PreSendWireViolation,
                ),
            ):
                return None

        if call_guard is not None:
            if (
                call_guard.wire_write_started
                or call_guard.timed_out_event.is_set()
                or time.monotonic() >= call_guard.deadline_monotonic
            ):
                return None

        for item in chain:
            if isinstance(item, ProviderPreSendNotExecutedError):
                return PreSendNonExecutionEvidence(
                    proven_not_executed=True,
                    phase=item.phase,
                    reason=item.error_code,
                    wire_write_started=False,
                )

        for item in chain:
            if isinstance(item, (httpx.ConnectError, httpcore.ConnectError)):
                phase = (
                    call_guard.pre_send_non_execution_phase
                    if call_guard is not None and call_guard.pre_send_non_execution_phase
                    else "tcp_connect"
                )
                return PreSendNonExecutionEvidence(
                    proven_not_executed=True,
                    phase=phase,
                    reason="pre_send_connect_error",
                    wire_write_started=False,
                )

        return None

    @staticmethod
    def _classify_exception(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        exc: Exception,
        *,
        call_guard: Optional[_ActiveCallGuard] = None,
        attempt_count: int = 1,
        retry_count: int = 0,
    ) -> ProviderResult:
        """Classify transport/provider errors by exact exception class & structured fields.

        NEVER infer success, rate limiting, or policy state from arbitrary message text.
        """
        wire_violation = ProviderGateway._unwrap_pre_send_wire_violation(exc)
        if wire_violation is not None:
            denied = ProviderGateway._build_denied_result(
                request,
                error_code=wire_violation.error_code,
                error_message=str(wire_violation),
                error_type="PreSendWireViolation",
                profile_sha256=plan.profile.profile_sha256,
                account_ref=plan.profile.account_ref,
            )
            return replace(
                denied,
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason="wire_violation",
            )

        exc_type = type(exc).__name__
        safe_msg = _sanitize_diagnostic_text(str(exc), secret=plan.api_key)
        headers = _extract_safe_headers(exc)

        non_exec_evidence = ProviderGateway._extract_pre_send_non_execution_evidence(
            exc, call_guard=call_guard
        )
        if non_exec_evidence is not None:
            return ProviderResult(
                outcome=ProviderOutcome.NOT_DISPATCHED,
                dispatched=False,
                provider="groq",
                model=request.model,
                scope=request.scope,
                account_ref=plan.profile.account_ref,
                profile_sha256=plan.profile.profile_sha256,
                error_code=non_exec_evidence.reason,
                error_type=exc_type,
                error_message=safe_msg,
                retryable=True,
                headers=headers,
                proven_not_executed=True,
                non_execution_evidence=non_exec_evidence,
                attempt_count=attempt_count,
                retry_count=retry_count,
            )

        already_wrote = bool(call_guard is not None and call_guard.wire_write_started)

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
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason="already_executed" if already_wrote else "timeout_ambiguous",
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
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason="already_executed" if already_wrote else "ambiguous_dispatch",
            )

        if isinstance(exc, APIStatusError):
            status_code = getattr(exc, "status_code", None)
            if status_code == 429:
                err_code = "rate_limited"
                retryable = True
                refused_reason = "rate_limited"
            elif isinstance(status_code, int) and 500 <= status_code < 600:
                err_code = "provider_server_error"
                retryable = True
                refused_reason = "confirmed_failure"
            elif status_code in (401, 403):
                err_code = "provider_auth_error"
                retryable = False
                refused_reason = "auth_denied"
            else:
                err_code = "provider_http_error"
                retryable = False
                refused_reason = "confirmed_failure"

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
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason=refused_reason,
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
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason="confirmed_failure",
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
            attempt_count=attempt_count,
            retry_count=retry_count,
            retry_refused_reason="already_executed" if already_wrote else "ambiguous_dispatch",
        )

    @staticmethod
    def _build_completion_kwargs(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
    ) -> Dict[str, Any]:
        limit_spec = plan.profile.resolve_limit_spec(request.model)
        max_out = (
            min(request.max_tokens, limit_spec.max_output_tokens)
            if request.max_tokens is not None
            else limit_spec.max_output_tokens
        )
        kwargs: Dict[str, Any] = {
            "model": request.model,
            "messages": plan.sanitized_messages,
            "temperature": request.temperature,
        }
        if request.scope == "chat" and request.model in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}:
            # Reasoning and the JSON reply share the same verified completion budget.
            kwargs["max_completion_tokens"] = max_out
            kwargs["reasoning_effort"] = "low"
        else:
            kwargs["max_tokens"] = max_out
        if request.response_format is not None:
            kwargs["response_format"] = request.response_format
        return kwargs

    @staticmethod
    def _verify_wire_request(plan: _ValidatedDispatchPlan, httpx_req: httpx.Request) -> None:
        """Final pre-send check asserting outbound HTTP URL & headers match verified cert."""
        if str(httpx_req.url) != plan.profile.allowed_endpoint:
            raise _PreSendWireViolation(
                "wire_endpoint_mismatch",
                "Outbound request URL does not match verified profile allowed_endpoint.",
            )
        auth_values = httpx_req.headers.get_list("authorization")
        expected_auth = f"Bearer {plan.api_key}"
        if len(auth_values) != 1 or auth_values[0] != expected_auth:
            raise _PreSendWireViolation(
                "wire_auth_header_mismatch",
                "Outbound Authorization header does not match verified key.",
            )
        if httpx_req.headers.get_list("proxy-authorization"):
            raise _PreSendWireViolation(
                "wire_auth_header_mismatch",
                "Outbound Proxy-Authorization header is forbidden.",
            )
        if httpx_req.headers.get_list("x-forwarded-host"):
            raise _PreSendWireViolation(
                "wire_host_override_forbidden",
                "Outbound X-Forwarded-Host header is forbidden.",
            )
        expected_host = urlsplit(plan.profile.allowed_endpoint).netloc.lower()
        host_values = httpx_req.headers.get_list("host")
        if host_values and any(h.strip().lower() != expected_host for h in host_values):
            raise _PreSendWireViolation(
                "wire_host_override_forbidden",
                "Outbound Host header does not match verified profile host.",
            )

    @classmethod
    def _acquire_async_wire_lease(
        cls,
        http_client: httpx.AsyncClient,
    ) -> Tuple[Callable[[], None], _ClientGuardLease]:
        """Acquire ref-counted async wire guard wrapper on http_client._transport and _mounts."""
        lease = _get_client_lease(http_client, is_async=True)
        with lease.lock:
            if lease.ref_count == 0:
                lease.orig_transport = http_client._transport
                mounts_obj = getattr(http_client, "_mounts", None)
                lease.orig_mounts = (
                    dict(mounts_obj) if isinstance(mounts_obj, dict) else {}
                )
                lease.wrapped_backends = []
                http_client._transport = _GuardedAsyncTransport(
                    _unwrap_async_transport(lease.orig_transport)
                )
                for pattern, mount_t in lease.orig_mounts.items():
                    if mount_t is not None:
                        http_client._mounts[pattern] = _GuardedAsyncTransport(
                            _unwrap_async_transport(mount_t)
                        )
            lease.ref_count += 1

        released = False

        def _release() -> None:
            nonlocal released
            with lease.lock:
                if released:
                    return
                released = True
                lease.ref_count = max(0, lease.ref_count - 1)
                if lease.ref_count == 0:
                    http_client._transport = lease.orig_transport
                    if isinstance(getattr(http_client, "_mounts", None), dict):
                        http_client._mounts.clear()
                        http_client._mounts.update(lease.orig_mounts)
                    lease.orig_transport = None
                    lease.orig_mounts = {}
                    lease.wrapped_backends = []

        return _release, lease

    @classmethod
    def _acquire_sync_deadline_lease(
        cls,
        http_client: httpx.Client,
    ) -> Tuple[Callable[[], None], _ClientGuardLease]:
        """Acquire ref-counted sync wire, deadline, and DNS/TCP cancel wrappers on http_client."""
        lease = _get_client_lease(http_client, is_async=False)

        def _wrap_pool_resources(inner_transport: Any) -> None:
            pool = getattr(inner_transport, "_pool", None)
            if pool is None:
                return
            orig_backend = getattr(pool, "_network_backend", None)
            if orig_backend is not None and not isinstance(
                orig_backend, _CancellableSyncNetworkBackend
            ):
                lease.wrapped_backends.append((pool, orig_backend))
                pool._network_backend = _CancellableSyncNetworkBackend(orig_backend)
            for conn in list(getattr(pool, "_connections", None) or ()):
                orig_conn_backend = getattr(conn, "_network_backend", None)
                if orig_conn_backend is not None and not isinstance(
                    orig_conn_backend, _CancellableSyncNetworkBackend
                ):
                    lease.wrapped_backends.append((conn, orig_conn_backend))
                    conn._network_backend = _CancellableSyncNetworkBackend(
                        orig_conn_backend
                    )
                inner_conn = getattr(conn, "_connection", None)
                orig_stream = getattr(inner_conn, "_network_stream", None)
                if (
                    inner_conn is not None
                    and orig_stream is not None
                    and not isinstance(orig_stream, _CallBoundSyncStream)
                ):
                    wrapped_stream = _CallBoundSyncStream(orig_stream)
                    lease.wrapped_streams.append((inner_conn, orig_stream, wrapped_stream))
                    inner_conn._network_stream = wrapped_stream

        def _wrap_sync_transport(orig_transport: Any) -> _DeadlineSyncTransport:
            inner_t = _unwrap_sync_transport(orig_transport)
            _wrap_pool_resources(inner_t)
            return _DeadlineSyncTransport(inner_t)

        with lease.lock:
            if lease.ref_count == 0:
                lease.orig_transport = http_client._transport
                mounts_obj = getattr(http_client, "_mounts", None)
                lease.orig_mounts = (
                    dict(mounts_obj) if isinstance(mounts_obj, dict) else {}
                )
                lease.wrapped_backends = []
                lease.wrapped_streams = []
                http_client._transport = _wrap_sync_transport(lease.orig_transport)
                for pattern, mount_t in lease.orig_mounts.items():
                    if mount_t is not None:
                        http_client._mounts[pattern] = _wrap_sync_transport(mount_t)
            else:
                for transport in _collect_http_transports(http_client):
                    _wrap_pool_resources(_unwrap_sync_transport(transport))
            lease.ref_count += 1

        released = False

        def _release() -> None:
            nonlocal released
            with lease.lock:
                if released:
                    return
                released = True
                lease.ref_count = max(0, lease.ref_count - 1)
                if lease.ref_count == 0:
                    http_client._transport = lease.orig_transport
                    if isinstance(getattr(http_client, "_mounts", None), dict):
                        http_client._mounts.clear()
                        http_client._mounts.update(lease.orig_mounts)
                    for target, orig_stream, wrapped_stream in reversed(lease.wrapped_streams):
                        if getattr(target, "_network_stream", None) is wrapped_stream:
                            target._network_stream = orig_stream
                    for target, orig_backend in reversed(lease.wrapped_backends):
                        setattr(target, "_network_backend", orig_backend)
                    lease.orig_transport = None
                    lease.orig_mounts = {}
                    lease.wrapped_backends = []
                    lease.wrapped_streams = []

        return _release, lease

    @classmethod
    def _build_async_sdk_client(
        cls, plan: _ValidatedDispatchPlan
    ) -> Tuple[AsyncGroq, httpx.AsyncClient]:
        bounded_timeout = min(float(plan.timeout_seconds), MAX_TIMEOUT_SECONDS)
        http_client = httpx.AsyncClient(
            verify=certifi.where(),
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            timeout=httpx.Timeout(bounded_timeout, connect=min(10.0, bounded_timeout)),
        )
        sdk_client = AsyncGroq(
            api_key=plan.api_key,
            base_url=plan.profile.base_url,
            http_client=http_client,
            max_retries=0,
            timeout=bounded_timeout,
        )
        return sdk_client, http_client

    @classmethod
    def _build_sync_sdk_client(
        cls,
        plan: _ValidatedDispatchPlan,
    ) -> Tuple[Groq, httpx.Client]:
        bounded_timeout = min(float(plan.timeout_seconds), MAX_TIMEOUT_SECONDS)
        http_client = httpx.Client(
            verify=certifi.where(),
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            timeout=httpx.Timeout(bounded_timeout, connect=min(10.0, bounded_timeout)),
        )
        sdk_client = Groq(
            api_key=plan.api_key,
            base_url=plan.profile.base_url,
            http_client=http_client,
            max_retries=0,
            timeout=bounded_timeout,
        )
        return sdk_client, http_client

    def _dispatch_sync_bounded(
        self,
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        *,
        transport_client: Any = None,
        total_deadline_monotonic: Optional[float] = None,
        attempt_count: int = 1,
        retry_count: int = 0,
    ) -> ProviderResult:
        """Execute sync completion under an enforced total wall-clock deadline and I/O abort."""
        kwargs = self._build_completion_kwargs(request, plan)
        own_deadline = time.monotonic() + plan.timeout_seconds
        deadline_monotonic = (
            min(own_deadline, total_deadline_monotonic)
            if total_deadline_monotonic is not None
            else own_deadline
        )
        timed_out_event = threading.Event()

        def _verify_wire(req: httpx.Request) -> None:
            self._verify_wire_request(plan, req)

        call_guard = _ActiveCallGuard(
            verifier=_verify_wire,
            deadline_monotonic=deadline_monotonic,
            timed_out_event=timed_out_event,
        )

        owned_http: Optional[httpx.Client] = None
        injected_http: Optional[httpx.Client] = None
        restore_guards: Optional[Callable[[], None]] = None
        lease: Optional[_ClientGuardLease] = None
        client = transport_client

        if client is None:
            client, owned_http = self._build_sync_sdk_client(plan)
        elif isinstance(client, Groq):
            injected_http = client._client

        target_http = owned_http if owned_http is not None else injected_http
        if target_http is not None:
            restore_guards, lease = self._acquire_sync_deadline_lease(target_http)

        outcome_holder: Dict[str, Any] = {}
        done_event = threading.Event()

        def _worker() -> None:
            token = _CURRENT_CALL_GUARD.set(call_guard)
            try:
                outcome_holder["response"] = client.chat.completions.create(**kwargs)
            except BaseException as exc:
                outcome_holder["exc"] = exc
            finally:
                _CURRENT_CALL_GUARD.reset(token)
                done_event.set()

        def _abort_transport() -> None:
            call_guard.abort()
            sole_owner = owned_http is not None
            if not sole_owner and lease is not None:
                with lease.lock:
                    sole_owner = lease.ref_count <= 1
            if target_http is not None and sole_owner:
                _shutdown_http_client_sockets(target_http)
                try:
                    target_http.close()
                except Exception:
                    pass
            if isinstance(client, Groq) and sole_owner:
                try:
                    client.close()
                except Exception:
                    pass
            elif isinstance(client, ProviderTestTransportDouble) and callable(client.abort_fn):
                try:
                    client.abort_fn()
                except Exception:
                    pass

        worker = threading.Thread(
            target=_worker,
            name="dentix-sync-provider-worker",
            daemon=True,
        )
        timer = threading.Timer(
            max(0.001, deadline_monotonic - time.monotonic()),
            _abort_transport,
        )
        timer.name = "dentix-sync-deadline-timer"
        timer.daemon = True

        worker.start()
        timer.start()
        try:
            remaining = max(0.0, deadline_monotonic - time.monotonic())
            finished = done_event.wait(timeout=remaining)
            if not finished or timed_out_event.is_set() or time.monotonic() > deadline_monotonic:
                _abort_transport()
                worker.join(timeout=0.5)
                if worker.is_alive():
                    _abort_transport()
                    worker.join(timeout=0.5)
                return self._classify_exception(
                    request,
                    plan,
                    TimeoutError(
                        f"Total synchronous request deadline ({plan.timeout_seconds}s) exceeded."
                    ),
                    call_guard=call_guard,
                    attempt_count=attempt_count,
                    retry_count=retry_count,
                )

            worker.join(timeout=0.2)
            if "exc" in outcome_holder:
                exc = outcome_holder["exc"]
                if isinstance(exc, Exception):
                    return self._classify_exception(
                        request,
                        plan,
                        exc,
                        call_guard=call_guard,
                        attempt_count=attempt_count,
                        retry_count=retry_count,
                    )
                raise exc

            built = self._validate_and_build_success(
                request, plan, outcome_holder["response"]
            )
            return replace(
                built,
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason=(
                    "confirmed_failure"
                    if built.outcome == ProviderOutcome.CONFIRMED_FAILURE
                    else None
                ),
            )
        finally:
            timer.cancel()
            if timer.is_alive() and timer.ident != threading.get_ident():
                timer.join(timeout=0.5)
            if restore_guards is not None:
                restore_guards()
            call_guard.clear()
            if owned_http is not None:
                try:
                    owned_http.close()
                except Exception:
                    pass

    async def _dispatch_async_bounded(
        self,
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        *,
        transport_client: Any = None,
        total_deadline_monotonic: Optional[float] = None,
        attempt_count: int = 1,
        retry_count: int = 0,
    ) -> ProviderResult:
        """Execute async completion with wire guards applied after auth/hooks."""
        kwargs = self._build_completion_kwargs(request, plan)
        owned_http: Optional[httpx.AsyncClient] = None
        injected_http: Optional[httpx.AsyncClient] = None
        restore_guards: Optional[Callable[[], None]] = None
        client = transport_client

        if client is None:
            client, owned_http = self._build_async_sdk_client(plan)
        elif isinstance(client, AsyncGroq):
            injected_http = client._client

        target_http = owned_http if owned_http is not None else injected_http
        if target_http is not None:
            restore_guards, _lease = self._acquire_async_wire_lease(target_http)

        own_deadline = time.monotonic() + plan.timeout_seconds
        deadline_monotonic = (
            min(own_deadline, total_deadline_monotonic)
            if total_deadline_monotonic is not None
            else own_deadline
        )
        async_timed_out_event = threading.Event()

        def _verify_wire(req: httpx.Request) -> None:
            self._verify_wire_request(plan, req)

        call_guard = _ActiveCallGuard(
            verifier=_verify_wire,
            deadline_monotonic=deadline_monotonic,
            timed_out_event=async_timed_out_event,
        )
        token = _CURRENT_CALL_GUARD.set(call_guard)
        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(**kwargs),
                timeout=max(0.001, deadline_monotonic - time.monotonic()),
            )
            if time.monotonic() > deadline_monotonic:
                return self._classify_exception(
                    request,
                    plan,
                    TimeoutError("Total async request deadline exceeded."),
                    call_guard=call_guard,
                    attempt_count=attempt_count,
                    retry_count=retry_count,
                )
            built = self._validate_and_build_success(request, plan, response)
            return replace(
                built,
                attempt_count=attempt_count,
                retry_count=retry_count,
                retry_refused_reason=(
                    "confirmed_failure"
                    if built.outcome == ProviderOutcome.CONFIRMED_FAILURE
                    else None
                ),
            )
        except Exception as exc:
            return self._classify_exception(
                request,
                plan,
                exc,
                call_guard=call_guard,
                attempt_count=attempt_count,
                retry_count=retry_count,
            )
        finally:
            async_timed_out_event.set()
            _CURRENT_CALL_GUARD.reset(token)
            if restore_guards is not None:
                restore_guards()
            if owned_http is not None:
                await owned_http.aclose()

    @staticmethod
    def _build_capacity_denied_result(
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        exc: ProviderCapacityUnavailableError,
    ) -> ProviderResult:
        reconcile_pending = bool(getattr(exc, "reconcile_pending", False))
        return ProviderResult(
            outcome=ProviderOutcome.NOT_DISPATCHED,
            dispatched=False,
            provider="groq",
            model=request.model or "",
            scope=request.scope or "",
            account_ref=plan.profile.account_ref,
            profile_sha256=plan.profile.profile_sha256,
            status_code=429,
            error_code=PROVIDER_CAPACITY_ERROR_CODE,
            error_type="ProviderCapacityUnavailable",
            capacity_diagnostic=_CAPACITY_DIAGNOSTICS.get(exc.reason),
            error_message=exc.safe_message,
            retryable=True,
            headers={"retry-after": str(exc.retry_after_seconds)},
            capacity_reconciled=not reconcile_pending,
            capacity_reconcile_pending=reconcile_pending,
        )

    @staticmethod
    def _compute_capacity_wait_budget(request: ProviderRequest) -> float:
        max_headroom = max(0.0, min(float(request.timeout_seconds), MAX_TIMEOUT_SECONDS) - MIN_TIMEOUT_SECONDS)
        if request.capacity_wait_seconds is not None:
            return max(0.0, min(float(request.capacity_wait_seconds), max_headroom))
        return min(1.5, max_headroom * 0.25)

    @staticmethod
    def _should_retry_capacity_wait(
        exc: ProviderCapacityUnavailableError,
        *,
        remaining_wait: float,
    ) -> Optional[float]:
        if remaining_wait < 0.02:
            return None
        if exc.reason in {
            "concurrency_exhausted",
            "clinic_concurrency_fair_share",
            "user_concurrency_fair_share",
        }:
            return min(0.1, remaining_wait)
        exact_wait = max(0.0, float(getattr(exc, "exact_wait_seconds", exc.retry_after_seconds)))
        if exc.reason in {
            "rpm_exhausted",
            "tpm_exhausted",
            "provider_reset_cooldown_minute",
        } and exact_wait <= remaining_wait:
            return min(0.25, max(0.02, exact_wait + 0.01), remaining_wait)
        return None

    @staticmethod
    def _is_eligible_for_bounded_retry(
        attempt_number: int,
        result: ProviderResult,
    ) -> bool:
        """Return True ONLY on Attempt 1 when typed evidence proves non-execution."""
        return bool(
            attempt_number == 1
            and result.outcome == ProviderOutcome.NOT_DISPATCHED
            and result.dispatched is False
            and result.proven_not_executed is True
            and result.non_execution_evidence is not None
            and result.non_execution_evidence.proven_not_executed is True
            and result.non_execution_evidence.wire_write_started is False
        )

    async def _execute_async_with_capacity(
        self,
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        if not request.enforce_provider_capacity:
            single = await self._dispatch_async_bounded(
                request,
                plan,
                transport_client=transport_client,
                attempt_count=1,
                retry_count=0,
            )
            if single.proven_not_executed:
                return replace(single, retry_refused_reason="capacity_not_enforced")
            return single

        active_plan = plan
        limit_spec = active_plan.profile.resolve_limit_spec(request.model)
        admit_start = time.monotonic()
        total_deadline = admit_start + min(float(request.timeout_seconds), MAX_TIMEOUT_SECONDS)
        wait_deadline = admit_start + self._compute_capacity_wait_budget(request)

        prev_result: Optional[ProviderResult] = None
        for attempt_number in (1, 2):
            retry_number = attempt_number - 1
            if attempt_number == 2:
                if total_deadline - time.monotonic() <= 0.02:
                    assert prev_result is not None
                    return replace(prev_result, retry_refused_reason="deadline_exhausted")
                retry_plan, retry_denial, _retry_egress = self._prepare_dispatch(
                    request, transport_client=transport_client, is_async=True
                )
                if retry_denial is not None or retry_plan is None:
                    denied = retry_denial or ProviderResult(
                        outcome=ProviderOutcome.NOT_DISPATCHED,
                        dispatched=False,
                        provider="groq",
                        model=request.model or "",
                        scope=request.scope or "",
                        error_code="profile_revalidation_failed",
                        error_type="ProfileValidationError",
                        error_message="Provider authority revalidation failed prior to retry.",
                        retryable=False,
                    )
                    return replace(
                        denied,
                        attempt_count=1,
                        retry_count=0,
                        retry_refused_reason="pre_dispatch_revalidation_denied",
                    )
                active_plan = retry_plan
                limit_spec = active_plan.profile.resolve_limit_spec(request.model)

            lease: Optional[ProviderCapacityLease] = None
            wait_attempt = 0
            while lease is None:
                now_mono = time.monotonic()
                remaining_total = total_deadline - now_mono
                if remaining_total <= 0.005:
                    if attempt_number == 2 and prev_result is not None:
                        return replace(prev_result, retry_refused_reason="deadline_exhausted")
                    return ProviderResult(
                        outcome=ProviderOutcome.NOT_DISPATCHED,
                        dispatched=False,
                        provider="groq",
                        model=request.model or "",
                        scope=request.scope or "",
                        account_ref=active_plan.profile.account_ref,
                        profile_sha256=active_plan.profile.profile_sha256,
                        error_code="provider_timeout",
                        error_type="DeadlineExceededBeforeDispatch",
                        error_message="Request deadline exhausted while waiting for provider capacity.",
                        retryable=False,
                        headers={"retry-after": "1"},
                    )

                if wait_attempt > 0:
                    re_plan, re_denial, _re_egress = self._prepare_dispatch(
                        request, transport_client=transport_client, is_async=True
                    )
                    if re_denial is not None or re_plan is None:
                        denied = re_denial or ProviderResult(
                            outcome=ProviderOutcome.NOT_DISPATCHED,
                            dispatched=False,
                            provider="groq",
                            model=request.model or "",
                            scope=request.scope or "",
                            error_code="profile_revalidation_failed",
                            error_type="ProfileValidationError",
                            error_message="Provider authority revalidation failed during capacity wait.",
                            retryable=False,
                        )
                        return replace(
                            denied,
                            attempt_count=1 if attempt_number == 2 else 0,
                            retry_count=0,
                            retry_refused_reason=(
                                "pre_dispatch_revalidation_denied"
                                if attempt_number == 2
                                else None
                            ),
                        )
                    active_plan = re_plan
                    limit_spec = active_plan.profile.resolve_limit_spec(request.model)

                now_utc = self._now_utc()
                try:
                    lease = await ProviderCapacityService.async_reserve_capacity(
                        account_ref=active_plan.profile.account_ref,
                        limit_spec=limit_spec,
                        model_name=request.model,
                        messages=active_plan.sanitized_messages,
                        max_tokens=request.max_tokens,
                        now_utc=now_utc,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        client_request_id=request.client_request_id,
                        ai_reservation_id=request.ai_reservation_id,
                        conversation_id=request.conversation_id,
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                        attempt_number=attempt_number,
                        retry_number=retry_number,
                    )
                except ProviderCapacityUnavailableError as exc:
                    now_after = time.monotonic()
                    remaining_wait = min(
                        wait_deadline - now_after,
                        total_deadline - now_after - 0.02,
                    )
                    sleep_for = self._should_retry_capacity_wait(
                        exc, remaining_wait=remaining_wait
                    )
                    if sleep_for is None or sleep_for <= 0:
                        cap_res = self._build_capacity_denied_result(request, active_plan, exc)
                        if attempt_number == 2:
                            return replace(
                                cap_res,
                                attempt_count=1,
                                retry_count=0,
                                retry_refused_reason="capacity_unavailable",
                            )
                        return cap_res
                    wait_attempt += 1
                    await asyncio.sleep(sleep_for)

            # Unconditionally revalidate verified profile/key/expiry right after capacity acquisition
            # AND unconditionally subtract admission/lock/wait duration from total_deadline.
            reverified_plan, post_denial, _post_egress = self._prepare_dispatch(
                request, transport_client=transport_client, is_async=True
            )
            if post_denial is not None or reverified_plan is None:
                denial_code = post_denial.error_code if post_denial else "profile_revalidation_failed"
                denied_out = post_denial or ProviderResult(
                    outcome=ProviderOutcome.NOT_DISPATCHED,
                    dispatched=False,
                    provider="groq",
                    model=request.model or "",
                    scope=request.scope or "",
                    error_code="profile_revalidation_failed",
                    error_type="ProfileValidationError",
                    error_message="Provider authority revalidation failed prior to dispatch.",
                    retryable=False,
                )
                denied_out = replace(
                    denied_out,
                    attempt_count=1 if attempt_number == 2 else 0,
                    retry_count=0,
                    retry_refused_reason=(
                        "pre_dispatch_revalidation_denied" if attempt_number == 2 else None
                    ),
                )
                try:
                    await ProviderCapacityService.async_reconcile_capacity(
                        lease,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        status_code=None,
                        usage=None,
                        headers={},
                        safe_error_code=denial_code,
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    return denied_out
                except (ProviderCapacityUnavailableError, TimeoutError, asyncio.TimeoutError):
                    return replace(
                        denied_out,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                    )

            now_after_admit = time.monotonic()
            remaining_timeout = total_deadline - now_after_admit
            if remaining_timeout <= 0.005:
                timeout_out = ProviderResult(
                    outcome=ProviderOutcome.NOT_DISPATCHED,
                    dispatched=False,
                    provider="groq",
                    model=request.model or "",
                    scope=request.scope or "",
                    account_ref=reverified_plan.profile.account_ref,
                    profile_sha256=reverified_plan.profile.profile_sha256,
                    error_code="provider_timeout",
                    error_type="DeadlineExceededBeforeDispatch",
                    error_message="Request deadline exhausted before provider dispatch.",
                    retryable=False,
                    headers={"retry-after": "1"},
                    attempt_count=1 if attempt_number == 2 else 0,
                    retry_count=0,
                    retry_refused_reason="deadline_exhausted" if attempt_number == 2 else None,
                )
                try:
                    await ProviderCapacityService.async_reconcile_capacity(
                        lease,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        status_code=None,
                        usage=None,
                        headers={},
                        safe_error_code="provider_timeout",
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    return timeout_out
                except (ProviderCapacityUnavailableError, TimeoutError, asyncio.TimeoutError):
                    return replace(
                        timeout_out,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                    )

            admission_elapsed = now_after_admit - admit_start
            sdk_timeout = (
                min(float(reverified_plan.timeout_seconds), remaining_timeout)
                if (
                    attempt_number > 1
                    or wait_attempt > 0
                    or admission_elapsed >= 0.5
                    or remaining_timeout < float(reverified_plan.timeout_seconds) * 0.5
                )
                else float(reverified_plan.timeout_seconds)
            )
            effective_plan = _ValidatedDispatchPlan(
                sanitized_messages=reverified_plan.sanitized_messages,
                profile=reverified_plan.profile,
                api_key=reverified_plan.api_key,
                timeout_seconds=sdk_timeout,
            )
            t_start = time.monotonic()
            result: Optional[ProviderResult] = None
            reconciled = False
            try:
                result = await self._dispatch_async_bounded(
                    request,
                    effective_plan,
                    transport_client=transport_client,
                    total_deadline_monotonic=total_deadline,
                    attempt_count=attempt_number,
                    retry_count=retry_number,
                )
                elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
                try:
                    await ProviderCapacityService.async_reconcile_capacity(
                        lease,
                        dispatched=result.dispatched,
                        succeeded=(result.outcome == ProviderOutcome.SUCCEEDED),
                        uncertain=(result.outcome == ProviderOutcome.MAYBE_DISPATCHED),
                        status_code=result.status_code,
                        usage=result.usage,
                        headers=result.headers,
                        latency_ms=elapsed_ms,
                        safe_error_code=result.error_code,
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    reconciled = True
                except (ProviderCapacityUnavailableError, TimeoutError, asyncio.TimeoutError):
                    reconciled = True
                    return replace(
                        result,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                        retry_refused_reason=(
                            "lease_reconcile_pending"
                            if self._is_eligible_for_bounded_retry(attempt_number, result)
                            else result.retry_refused_reason
                        ),
                    )
            except BaseException:
                if not reconciled:
                    elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
                    try:
                        await asyncio.shield(
                            ProviderCapacityService.async_reconcile_capacity(
                                lease,
                                dispatched=(result.dispatched if result is not None else True),
                                succeeded=False,
                                uncertain=True,
                                status_code=(result.status_code if result is not None else None),
                                usage=(result.usage if result is not None else None),
                                headers=(result.headers if result is not None else {}),
                                latency_ms=elapsed_ms,
                                safe_error_code="dispatch_interrupted",
                                now_utc=self._now_utc(),
                                system_bind=request.system_bind,
                                app_bind=request.app_bind,
                                deadline_monotonic=total_deadline,
                            )
                        )
                    except (ProviderCapacityUnavailableError, TimeoutError, asyncio.TimeoutError):
                        pass
                raise

            if self._is_eligible_for_bounded_retry(attempt_number, result):
                prev_result = result
                continue
            if attempt_number == 2 and result.proven_not_executed:
                return replace(result, retry_refused_reason="retry_budget_exhausted")
            return result

        assert prev_result is not None
        return prev_result

    def _execute_sync_with_capacity(
        self,
        request: ProviderRequest,
        plan: _ValidatedDispatchPlan,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        if not request.enforce_provider_capacity:
            single = self._dispatch_sync_bounded(
                request,
                plan,
                transport_client=transport_client,
                attempt_count=1,
                retry_count=0,
            )
            if single.proven_not_executed:
                return replace(single, retry_refused_reason="capacity_not_enforced")
            return single

        active_plan = plan
        limit_spec = active_plan.profile.resolve_limit_spec(request.model)
        admit_start = time.monotonic()
        total_deadline = admit_start + min(float(request.timeout_seconds), MAX_TIMEOUT_SECONDS)
        wait_deadline = admit_start + self._compute_capacity_wait_budget(request)

        prev_result: Optional[ProviderResult] = None
        for attempt_number in (1, 2):
            retry_number = attempt_number - 1
            if attempt_number == 2:
                if total_deadline - time.monotonic() <= 0.02:
                    assert prev_result is not None
                    return replace(prev_result, retry_refused_reason="deadline_exhausted")
                retry_plan, retry_denial, _retry_egress = self._prepare_dispatch(
                    request, transport_client=transport_client, is_async=False
                )
                if retry_denial is not None or retry_plan is None:
                    denied = retry_denial or ProviderResult(
                        outcome=ProviderOutcome.NOT_DISPATCHED,
                        dispatched=False,
                        provider="groq",
                        model=request.model or "",
                        scope=request.scope or "",
                        error_code="profile_revalidation_failed",
                        error_type="ProfileValidationError",
                        error_message="Provider authority revalidation failed prior to retry.",
                        retryable=False,
                    )
                    return replace(
                        denied,
                        attempt_count=1,
                        retry_count=0,
                        retry_refused_reason="pre_dispatch_revalidation_denied",
                    )
                active_plan = retry_plan
                limit_spec = active_plan.profile.resolve_limit_spec(request.model)

            lease: Optional[ProviderCapacityLease] = None
            wait_attempt = 0
            while lease is None:
                now_mono = time.monotonic()
                remaining_total = total_deadline - now_mono
                if remaining_total <= 0.005:
                    if attempt_number == 2 and prev_result is not None:
                        return replace(prev_result, retry_refused_reason="deadline_exhausted")
                    return ProviderResult(
                        outcome=ProviderOutcome.NOT_DISPATCHED,
                        dispatched=False,
                        provider="groq",
                        model=request.model or "",
                        scope=request.scope or "",
                        account_ref=active_plan.profile.account_ref,
                        profile_sha256=active_plan.profile.profile_sha256,
                        error_code="provider_timeout",
                        error_type="DeadlineExceededBeforeDispatch",
                        error_message="Request deadline exhausted while waiting for provider capacity.",
                        retryable=False,
                        headers={"retry-after": "1"},
                    )

                if wait_attempt > 0:
                    re_plan, re_denial, _re_egress = self._prepare_dispatch(
                        request, transport_client=transport_client, is_async=False
                    )
                    if re_denial is not None or re_plan is None:
                        denied = re_denial or ProviderResult(
                            outcome=ProviderOutcome.NOT_DISPATCHED,
                            dispatched=False,
                            provider="groq",
                            model=request.model or "",
                            scope=request.scope or "",
                            error_code="profile_revalidation_failed",
                            error_type="ProfileValidationError",
                            error_message="Provider authority revalidation failed during capacity wait.",
                            retryable=False,
                        )
                        return replace(
                            denied,
                            attempt_count=1 if attempt_number == 2 else 0,
                            retry_count=0,
                            retry_refused_reason=(
                                "pre_dispatch_revalidation_denied"
                                if attempt_number == 2
                                else None
                            ),
                        )
                    active_plan = re_plan
                    limit_spec = active_plan.profile.resolve_limit_spec(request.model)

                now_utc = self._now_utc()
                try:
                    lease = ProviderCapacityService.reserve_capacity(
                        account_ref=active_plan.profile.account_ref,
                        limit_spec=limit_spec,
                        model_name=request.model,
                        messages=active_plan.sanitized_messages,
                        max_tokens=request.max_tokens,
                        now_utc=now_utc,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        client_request_id=request.client_request_id,
                        ai_reservation_id=request.ai_reservation_id,
                        conversation_id=request.conversation_id,
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                        attempt_number=attempt_number,
                        retry_number=retry_number,
                    )
                except ProviderCapacityUnavailableError as exc:
                    now_after = time.monotonic()
                    remaining_wait = min(
                        wait_deadline - now_after,
                        total_deadline - now_after - 0.02,
                    )
                    sleep_for = self._should_retry_capacity_wait(
                        exc, remaining_wait=remaining_wait
                    )
                    if sleep_for is None or sleep_for <= 0:
                        cap_res = self._build_capacity_denied_result(request, active_plan, exc)
                        if attempt_number == 2:
                            return replace(
                                cap_res,
                                attempt_count=1,
                                retry_count=0,
                                retry_refused_reason="capacity_unavailable",
                            )
                        return cap_res
                    wait_attempt += 1
                    time.sleep(sleep_for)

            reverified_plan, post_denial, _post_egress = self._prepare_dispatch(
                request, transport_client=transport_client, is_async=False
            )
            if post_denial is not None or reverified_plan is None:
                denial_code = post_denial.error_code if post_denial else "profile_revalidation_failed"
                denied_out = post_denial or ProviderResult(
                    outcome=ProviderOutcome.NOT_DISPATCHED,
                    dispatched=False,
                    provider="groq",
                    model=request.model or "",
                    scope=request.scope or "",
                    error_code="profile_revalidation_failed",
                    error_type="ProfileValidationError",
                    error_message="Provider authority revalidation failed prior to dispatch.",
                    retryable=False,
                )
                denied_out = replace(
                    denied_out,
                    attempt_count=1 if attempt_number == 2 else 0,
                    retry_count=0,
                    retry_refused_reason=(
                        "pre_dispatch_revalidation_denied" if attempt_number == 2 else None
                    ),
                )
                try:
                    ProviderCapacityService.reconcile_capacity(
                        lease,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        status_code=None,
                        usage=None,
                        headers={},
                        safe_error_code=denial_code,
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    return denied_out
                except (ProviderCapacityUnavailableError, TimeoutError):
                    return replace(
                        denied_out,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                    )

            now_after_admit = time.monotonic()
            remaining_timeout = total_deadline - now_after_admit
            if remaining_timeout <= 0.005:
                timeout_out = ProviderResult(
                    outcome=ProviderOutcome.NOT_DISPATCHED,
                    dispatched=False,
                    provider="groq",
                    model=request.model or "",
                    scope=request.scope or "",
                    account_ref=reverified_plan.profile.account_ref,
                    profile_sha256=reverified_plan.profile.profile_sha256,
                    error_code="provider_timeout",
                    error_type="DeadlineExceededBeforeDispatch",
                    error_message="Request deadline exhausted before provider dispatch.",
                    retryable=False,
                    headers={"retry-after": "1"},
                    attempt_count=1 if attempt_number == 2 else 0,
                    retry_count=0,
                    retry_refused_reason="deadline_exhausted" if attempt_number == 2 else None,
                )
                try:
                    ProviderCapacityService.reconcile_capacity(
                        lease,
                        dispatched=False,
                        succeeded=False,
                        uncertain=False,
                        status_code=None,
                        usage=None,
                        headers={},
                        safe_error_code="provider_timeout",
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    return timeout_out
                except (ProviderCapacityUnavailableError, TimeoutError):
                    return replace(
                        timeout_out,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                    )

            admission_elapsed = now_after_admit - admit_start
            sdk_timeout = (
                min(float(reverified_plan.timeout_seconds), remaining_timeout)
                if (
                    attempt_number > 1
                    or wait_attempt > 0
                    or admission_elapsed >= 0.5
                    or remaining_timeout < float(reverified_plan.timeout_seconds) * 0.5
                )
                else float(reverified_plan.timeout_seconds)
            )
            effective_plan = _ValidatedDispatchPlan(
                sanitized_messages=reverified_plan.sanitized_messages,
                profile=reverified_plan.profile,
                api_key=reverified_plan.api_key,
                timeout_seconds=sdk_timeout,
            )
            t_start = time.monotonic()
            result: Optional[ProviderResult] = None
            reconciled = False
            try:
                result = self._dispatch_sync_bounded(
                    request,
                    effective_plan,
                    transport_client=transport_client,
                    total_deadline_monotonic=total_deadline,
                    attempt_count=attempt_number,
                    retry_count=retry_number,
                )
                elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
                try:
                    ProviderCapacityService.reconcile_capacity(
                        lease,
                        dispatched=result.dispatched,
                        succeeded=(result.outcome == ProviderOutcome.SUCCEEDED),
                        uncertain=(result.outcome == ProviderOutcome.MAYBE_DISPATCHED),
                        status_code=result.status_code,
                        usage=result.usage,
                        headers=result.headers,
                        latency_ms=elapsed_ms,
                        safe_error_code=result.error_code,
                        now_utc=self._now_utc(),
                        system_bind=request.system_bind,
                        app_bind=request.app_bind,
                        deadline_monotonic=total_deadline,
                    )
                    reconciled = True
                except (ProviderCapacityUnavailableError, TimeoutError):
                    reconciled = True
                    return replace(
                        result,
                        capacity_reconciled=False,
                        capacity_reconcile_pending=True,
                        capacity_lease=lease,
                        retry_refused_reason=(
                            "lease_reconcile_pending"
                            if self._is_eligible_for_bounded_retry(attempt_number, result)
                            else result.retry_refused_reason
                        ),
                    )
            except BaseException:
                if not reconciled:
                    elapsed_ms = max(0, int((time.monotonic() - t_start) * 1000))
                    try:
                        ProviderCapacityService.reconcile_capacity(
                            lease,
                            dispatched=(result.dispatched if result is not None else True),
                            succeeded=False,
                            uncertain=True,
                            status_code=(result.status_code if result is not None else None),
                            usage=(result.usage if result is not None else None),
                            headers=(result.headers if result is not None else {}),
                            latency_ms=elapsed_ms,
                            safe_error_code="dispatch_interrupted",
                            now_utc=self._now_utc(),
                            system_bind=request.system_bind,
                            app_bind=request.app_bind,
                            deadline_monotonic=total_deadline,
                        )
                    except (ProviderCapacityUnavailableError, TimeoutError):
                        pass
                raise

            if self._is_eligible_for_bounded_retry(attempt_number, result):
                prev_result = result
                continue
            if attempt_number == 2 and result.proven_not_executed:
                return replace(result, retry_refused_reason="retry_budget_exhausted")
            return result

        assert prev_result is not None
        return prev_result

    def recover_pending_capacity_sync(
        self,
        *,
        account_ref: Optional[str] = None,
        limit_group: Optional[str] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        system_bind: Any = None,
        app_bind: Any = None,
        timeout_seconds: Optional[float] = None,
    ) -> int:
        """Recover due deferred provider-capacity settlements from durable database state."""
        return ProviderCapacityService.recover_pending_capacities(
            account_ref=account_ref,
            limit_group=limit_group,
            tenant_id=tenant_id,
            user_id=user_id,
            now_utc=self._now_utc(),
            system_bind=system_bind,
            app_bind=app_bind,
            timeout_budget_seconds=timeout_seconds,
        )

    async def recover_pending_capacity_async(
        self,
        *,
        account_ref: Optional[str] = None,
        limit_group: Optional[str] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        system_bind: Any = None,
        app_bind: Any = None,
        timeout_seconds: Optional[float] = None,
    ) -> int:
        """Asynchronously recover due deferred provider-capacity settlements from durable state."""
        return await ProviderCapacityService.async_recover_pending_capacities(
            account_ref=account_ref,
            limit_group=limit_group,
            tenant_id=tenant_id,
            user_id=user_id,
            now_utc=self._now_utc(),
            system_bind=system_bind,
            app_bind=app_bind,
            timeout_budget_seconds=timeout_seconds,
        )

    async def execute_async(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Verify policy & profile fail-closed, dispatch async if valid, return ProviderResult."""
        plan, denied_result, _egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client, is_async=True
        )
        if denied_result is not None:
            return denied_result
        assert plan is not None
        return await self._execute_async_with_capacity(
            request, plan, transport_client=transport_client
        )

    def execute_sync(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Verify policy & profile fail-closed, dispatch sync if valid, return ProviderResult."""
        plan, denied_result, _egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client, is_async=False
        )
        if denied_result is not None:
            return denied_result
        assert plan is not None
        return self._execute_sync_with_capacity(
            request, plan, transport_client=transport_client
        )

    async def invoke_async(
        self,
        request: ProviderRequest,
        *,
        transport_client: Any = None,
    ) -> ProviderResult:
        """Execute async request, raising AIEgressDenied or ProviderGatewayError on failure."""
        plan, denied_result, egress_exc = self._prepare_dispatch(
            request, transport_client=transport_client, is_async=True
        )
        if egress_exc is not None:
            raise egress_exc
        if denied_result is not None:
            raise ProviderGatewayDeniedError(
                denied_result.error_message or denied_result.error_code or "Provider request denied.",
                result=denied_result,
            )
        assert plan is not None

        result = await self._execute_async_with_capacity(
            request, plan, transport_client=transport_client
        )

        if result.outcome == ProviderOutcome.NOT_DISPATCHED:
            raise ProviderGatewayDeniedError(
                result.error_message or result.error_code or "Provider request denied.",
                result=result,
            )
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
            request, transport_client=transport_client, is_async=False
        )
        if egress_exc is not None:
            raise egress_exc
        if denied_result is not None:
            raise ProviderGatewayDeniedError(
                denied_result.error_message or denied_result.error_code or "Provider request denied.",
                result=denied_result,
            )
        assert plan is not None

        result = self._execute_sync_with_capacity(
            request, plan, transport_client=transport_client
        )

        if result.outcome == ProviderOutcome.NOT_DISPATCHED:
            raise ProviderGatewayDeniedError(
                result.error_message or result.error_code or "Provider request denied.",
                result=result,
            )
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
