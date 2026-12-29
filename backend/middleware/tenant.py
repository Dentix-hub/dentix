"""
Tenant Middleware — Sets tenant context early in request lifecycle.

This middleware extracts the tenant_id from the JWT in the Authorization
header OR the httpOnly access_token cookie (the web app's default session
carrier) and sets it in the unified tenant context. Both carry the same
signed JWT, so the trust basis is identical: tenant binding happens only
after signature verification, before any database query runs.

HIGH-RLS-01: cookie-only sessions previously left the context empty, so a
NOBYPASSRLS application role could not resolve the very user row being
authenticated. Binding here restores FORCE RLS as the active isolation layer.

Flow:
1. Reset tenant context at request start
2. Extract tenant_id from signed JWT (header preferred, cookie fallback)
3. Set tenant context
4. Process request
5. Clean up tenant context in finally block
"""

from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Receive, Scope, Send
from backend.core.tenancy import (
    set_current_tenant_id,
    reset_current_tenant_id,
    clear_tenant_context,
    set_super_admin_bypass,
)
from backend import auth
import logging

logger = logging.getLogger("smart_clinic.tenant_middleware")

_ACCESS_TOKEN_COOKIE = "access_token"


def _request_scope_from_signed_token(token: str) -> tuple[int | None, bool]:
    """Return the tenant/system scope encoded in a signature-verified JWT."""
    try:
        payload = auth.jwt.decode(
            token,
            auth.SECRET_KEY,
            algorithms=[auth.ALGORITHM],
        )
        tenant_id = payload.get("tenant_id")
        resolved_tenant_id = int(tenant_id) if tenant_id else None
        is_super_admin = (
            resolved_tenant_id is None and payload.get("role") == "super_admin"
        )
        return resolved_tenant_id, is_super_admin
    except (auth.JWTError, TypeError, ValueError):
        # Expired or invalid token — do NOT set tenant or privileged context.
        # Auth dependency will reject with 401 later.
        return None, False


def _tenant_id_from_signed_token(token: str) -> int | None:
    """Backward-compatible helper for callers interested only in tenant ID."""
    tenant_id, _ = _request_scope_from_signed_token(token)
    return tenant_id


class TenantMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Always start with clean tenant context
        reset_current_tenant_id()
        set_super_admin_bypass(False)

        try:
            # Public plan-share routes authenticate strictly by the path token;
            # ignore session credentials so get_async_db always uses a NOBYPASSRLS RLS session.
            if not scope.get("path", "").startswith("/api/v1/public/plan-share/"):
                # Prefer the Authorization header, then fall back to the signed
                # httpOnly cookie used by the web client.
                headers = Headers(scope=scope)
                auth_header = headers.get("authorization")
                tenant_id = None
                super_admin_bypass = False
                if auth_header and auth_header.startswith("Bearer "):
                    tenant_id, super_admin_bypass = _request_scope_from_signed_token(
                        auth_header.split(" ")[1]
                    )
                if tenant_id is None and not super_admin_bypass:
                    cookie_header = headers.get("cookie")
                    if cookie_header:
                        cookie_token = cookie_parser(cookie_header).get(
                            _ACCESS_TOKEN_COOKIE
                        )
                        if cookie_token:
                            tenant_id, super_admin_bypass = (
                                _request_scope_from_signed_token(cookie_token)
                            )

                if tenant_id is not None:
                    set_current_tenant_id(tenant_id)
                if super_admin_bypass:
                    # get_async_db executes before get_current_user. Select the
                    # isolated BYPASSRLS pool now; the auth dependency still
                    # revalidates the signed identity and its stored database role.
                    set_super_admin_bypass(True)

            await self.app(scope, receive, send)
        finally:
            # CRITICAL: Always clear tenant context after request
            # to prevent context bleeding across async tasks
            clear_tenant_context()
