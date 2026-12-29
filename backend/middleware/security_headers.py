from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline' https:; "
    "img-src 'self' data: https:; "
    "font-src 'self' data: https:; "
    "connect-src 'self' https:;"
)
_PERMISSIONS_POLICY = (
    "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
)
_PWA_BOOTSTRAP_PATHS = frozenset({
    "/sw.js",
    "/registerSW.js",
    "/manifest.webmanifest",
})


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        path = scope.get("path", "")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)

                # 1. HSTS (Strict-Transport-Security)
                headers["Strict-Transport-Security"] = (
                    "max-age=31536000; includeSubDomains; preload"
                )
                # 2. X-Content-Type-Options
                headers["X-Content-Type-Options"] = "nosniff"
                # 3. X-Frame-Options
                headers["X-Frame-Options"] = "SAMEORIGIN"
                # 4. X-XSS-Protection
                headers["X-XSS-Protection"] = "1; mode=block"
                # 5. Content-Security-Policy (CSP)
                headers["Content-Security-Policy"] = _CSP_POLICY
                # 6. Permissions-Policy
                headers["Permissions-Policy"] = _PERMISSIONS_POLICY
                # 7. Referrer-Policy (preserve stricter route-level policies such as no-referrer)
                headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")

                # 8. Frontend/PWA bootstrap cache policy
                if method == "GET":
                    content_type = headers.get("content-type", "").lower()
                    is_frontend_html = (
                        "text/html" in content_type
                        and not path.startswith(("/api/", "/docs", "/redoc"))
                    )
                    if is_frontend_html or path in _PWA_BOOTSTRAP_PATHS:
                        headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                        headers["Pragma"] = "no-cache"
                        headers["Expires"] = "0"

                # 9. Public treatment-plan share pages & APIs must never be cached, indexed,
                # or leak the high-entropy share token via Referer headers (including on 422/429).
                if path.startswith(("/share/plan/", "/api/v1/public/plan-share/")):
                    headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
                    headers["Pragma"] = "no-cache"
                    headers["X-Robots-Tag"] = "noindex, nofollow"
                    headers["Referrer-Policy"] = "no-referrer"

            await send(message)

        await self.app(scope, receive, send_wrapper)
