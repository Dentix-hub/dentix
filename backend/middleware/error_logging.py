import asyncio
import logging
import os
import re
import traceback
from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from backend import auth
from backend.database import get_async_pool_status, system_session_scope
from backend.models.system import SystemError, ErrorLevel, ErrorSource
from backend.core.logging import get_trace_id
from backend.services.alert_dispatch_service import dispatch_operational_alert

logger = logging.getLogger(__name__)

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_PUBLIC_LOG_SUBMISSION_PATHS = frozenset(
    {"/api/v1/system/logs", "/api/v1/admin/system/logs"}
)
_SAFE_TRACE_ID_PATTERN = re.compile(r"^[a-fA-F0-9]{8,64}$")


def _get_error_log_timeout() -> float:
    try:
        return max(float(os.getenv("ERROR_LOG_DB_TIMEOUT_SECONDS", "2.0")), 0.1)
    except ValueError:
        logger.warning("Invalid ERROR_LOG_DB_TIMEOUT_SECONDS; using 2 seconds")
        return 2.0


ERROR_LOG_DB_TIMEOUT_SECONDS = _get_error_log_timeout()


def _coerce_optional_int(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _get_request_identity(request: Request) -> tuple[int | None, int | None]:
    """Resolve audit identifiers from trusted request state or a verified JWT."""
    identity = getattr(request.state, "error_log_identity", None)
    if isinstance(identity, tuple) and len(identity) == 2:
        user_id = _coerce_optional_int(identity[0])
        tenant_id = _coerce_optional_int(identity[1])
        if user_id is not None or tenant_id is not None:
            return user_id, tenant_id

    current_user = getattr(request.state, "current_user", None)
    try:
        user_id = _coerce_optional_int(getattr(current_user, "id", None))
        tenant_id = _coerce_optional_int(getattr(current_user, "tenant_id", None))
    except Exception:
        # Error logging must never turn a detached ORM identity into a new
        # request failure. Fall back to the signed token below.
        user_id = None
        tenant_id = None
    if tenant_id is not None:
        return user_id, tenant_id

    auth_header = request.headers.get("Authorization", "")
    token = auth_header.removeprefix("Bearer ").strip() if auth_header.startswith("Bearer ") else None
    token = token or request.cookies.get("access_token")
    if not token:
        return user_id, None

    try:
        payload = auth.jwt.decode(token, auth.SECRET_KEY, algorithms=[auth.ALGORITHM])
    except auth.JWTError:
        return user_id, None
    return user_id, _coerce_optional_int(payload.get("tenant_id"))


from backend.core.logging_sanitizer import (
    DATABASE_ERROR, safe_error_details, safe_exception_details, sanitize_text,
)


def _exception_details(exc: Exception) -> tuple[str, str]:
    message, trace = safe_exception_details(exc)
    if message == DATABASE_ERROR:
        trace_id = get_trace_id()
        if trace_id and _SAFE_TRACE_ID_PATTERN.fullmatch(trace_id):
            message += f"; trace_id={trace_id}"
    return message, trace


async def _persist_system_error(
    *,
    request: Request,
    error_msg: str,
    stack_trace: str,
    user_id: int | None,
    tenant_id: int | None,
    level: ErrorLevel = ErrorLevel.ERROR,
) -> None:
    sanitized_msg, sanitized_trace = safe_error_details(error_msg, stack_trace)
    sanitized_msg = sanitized_msg or "Unknown error"
    sanitized_trace = sanitized_trace or ""
    if level == ErrorLevel.ERROR and not sanitized_trace.strip():
        sanitized_trace = "no traceback available"
    # Query strings can carry patient search terms or other sensitive input.
    sanitized_path = sanitize_text(request.url.path, max_length=2048)

    async with system_session_scope() as db:
        db.add(
            SystemError(
                level=level,
                source=ErrorSource.BACKEND,
                message=sanitized_msg,
                stack_trace=sanitized_trace,
                path=sanitized_path,
                method=request.method,
                user_id=user_id,
                tenant_id=tenant_id,
                ip_address=request.client.host if request.client else None,
                user_agent=sanitize_text(request.headers.get("user-agent"), max_length=512),
            )
        )
        await db.commit()


async def _persist_with_timeout(**kwargs) -> None:
    try:
        await asyncio.wait_for(
            _persist_system_error(**kwargs),
            timeout=ERROR_LOG_DB_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.critical(
            "Timed out after %.2fs while persisting system error; pool=%s",
            ERROR_LOG_DB_TIMEOUT_SECONDS,
            get_async_pool_status(),
        )
    except Exception as persist_exc:
        logger.critical(
            "Failed to persist system error: %s; pool=%s",
            sanitize_text(persist_exc, max_length=1000),
            get_async_pool_status(),
        )


def _extract_short_reason(request: Request, status_code: int) -> str:
    """Extract a short, safe error reason or code without sensitive data."""
    code = getattr(request.state, "error_code", None)
    detail = getattr(request.state, "error_detail", None)

    short_reason = ""
    if code and isinstance(code, str) and code.strip():
        short_reason = code.strip()
    elif detail:
        if isinstance(detail, str):
            short_reason = detail.strip()
        elif isinstance(detail, dict):
            short_reason = (
                detail.get("code")
                or detail.get("error_code")
                or detail.get("message")
                or detail.get("detail")
                or ""
            )
            if not isinstance(short_reason, str):
                short_reason = str(short_reason)
        elif isinstance(detail, (list, tuple)) and len(detail) > 0:
            first = detail[0]
            if isinstance(first, dict):
                short_reason = first.get("msg") or first.get("message") or "validation_error"
            else:
                short_reason = str(first)

    if not short_reason:
        if status_code == 400:
            short_reason = "bad_request"
        elif status_code == 401:
            short_reason = "unauthorized"
        elif status_code == 403:
            short_reason = "forbidden"
        elif status_code == 404:
            short_reason = "not_found"
        elif status_code == 409:
            short_reason = "conflict"
        elif status_code == 422:
            short_reason = "validation_error"

    sanitized = sanitize_text(short_reason, max_length=120) or ""
    if any(s in sanitized.lower() for s in ["password", "token", "secret", "authorization", "bearer"]):
        sanitized = re.sub(
            r'(?i)(password|token|secret|authorization|bearer)\s*[:=]\s*\S+',
            r'\1=[REDACTED]',
            sanitized,
        )
    return " ".join(sanitized.split())


async def persist_handled_response_error(request: Request, status_code: int) -> None:
    """Persist safe metadata for rejected/failed writes without request content."""
    method = request.method.upper()
    if status_code < 400:
        return
    if status_code < 500 and method not in _STATE_CHANGING_METHODS:
        return
    if method == "POST" and request.url.path in _PUBLIC_LOG_SUBMISSION_PATHS:
        return

    user_id, tenant_id = _get_request_identity(request)
    if status_code < 500 and user_id is None and tenant_id is None:
        # Do not let anonymous validation/CSRF traffic become a database-backed
        # log-flooding primitive. Authenticated user failures remain visible.
        return

    trace_id = get_trace_id()
    short_reason = _extract_short_reason(request, status_code)
    if short_reason:
        message = f"HTTP {status_code} response ({short_reason})"
    else:
        message = f"HTTP {status_code} response"

    if trace_id and _SAFE_TRACE_ID_PATTERN.fullmatch(trace_id):
        message = f"{message}; trace_id={trace_id}"

    stack_trace = getattr(request.state, "stack_trace", None) or ""
    if status_code >= 500 and not stack_trace.strip():
        tb = traceback.format_exc()
        if tb and "NoneType: None" not in tb:
            stack_trace = tb
        else:
            stack_trace = "no traceback available"

    await _persist_with_timeout(
        request=request,
        error_msg=message,
        stack_trace=stack_trace,
        user_id=user_id,
        tenant_id=tenant_id,
        level=ErrorLevel.WARNING if status_code < 500 else ErrorLevel.ERROR,
    )


class ErrorLoggingMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status_code = 200
        persisted = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, persisted
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif (
                message["type"] == "http.response.body"
                and status_code >= 400
                and not persisted
                and not message.get("more_body", False)
            ):
                persisted = True
                await persist_handled_response_error(Request(scope), status_code)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            request = Request(scope)
            error_msg, stack_trace = _exception_details(exc)
            user_id, tenant_id = _get_request_identity(request)

            # stdout remains available even when the database pool is exhausted.
            logger.error(
                "Unhandled request error: %s %s: %s; pool=%s",
                request.method,
                request.url.path,
                error_msg,
                get_async_pool_status(),
                extra={"user_id": user_id, "tenant_id": tenant_id},
            )

            await _persist_with_timeout(
                request=request,
                error_msg=error_msg,
                stack_trace=stack_trace,
                user_id=user_id,
                tenant_id=tenant_id,
            )

            try:
                await dispatch_operational_alert(
                    event="unhandled_request_error",
                    severity="error",
                    trace_id=get_trace_id(),
                )
            except Exception as alert_exc:
                logger.critical(
                    "Operational alert dispatch failed: %s",
                    sanitize_text(alert_exc, max_length=500),
                )

            raise

        if status_code >= 400 and not persisted:
            await persist_handled_response_error(Request(scope), status_code)

    async def dispatch(self, request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            error_msg, stack_trace = _exception_details(exc)
            user_id, tenant_id = _get_request_identity(request)

            # stdout remains available even when the database pool is exhausted.
            logger.error(
                "Unhandled request error: %s %s: %s; pool=%s",
                request.method,
                request.url.path,
                error_msg,
                get_async_pool_status(),
                extra={"user_id": user_id, "tenant_id": tenant_id},
            )

            await _persist_with_timeout(
                request=request,
                error_msg=error_msg,
                stack_trace=stack_trace,
                user_id=user_id,
                tenant_id=tenant_id,
            )

            try:
                await dispatch_operational_alert(
                    event="unhandled_request_error",
                    severity="error",
                    trace_id=get_trace_id(),
                )
            except Exception as alert_exc:
                logger.critical(
                    "Operational alert dispatch failed: %s",
                    sanitize_text(alert_exc, max_length=500),
                )

            raise

        await persist_handled_response_error(request, response.status_code)
        return response
