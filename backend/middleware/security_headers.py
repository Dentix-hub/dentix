from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp
from starlette.requests import Request
from starlette.responses import Response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)

        # 1. HSTS (Strict-Transport-Security)
        # Force HTTPS for 1 year (31536000 seconds) + includeSubDomains
        # Only meaningful if served over HTTPS, but good to set.
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains; preload"
        )

        # 2. X-Content-Type-Options
        # Prevent MIME-sniffing
        response.headers["X-Content-Type-Options"] = "nosniff"

        # 3. X-Frame-Options
        # Prevent Clickjacking (allow from same origin if needed, or DENY)
        response.headers["X-Frame-Options"] = "SAMEORIGIN"

        # 4. X-XSS-Protection
        # Legacy browser protection (mostly superseded by CSP, but good defense-in-depth)
        response.headers["X-XSS-Protection"] = "1; mode=block"

        # 5. Content-Security-Policy (CSP)
        # Start strictly but allow necessary sources.
        # - default-src 'self': Only allow content from own domain.
        # - script-src: Allow self + unsafe-inline (often needed for React/inline JS) --
        #   Ideally we remove unsafe-inline later.
        # - style-src: Allow self + unsafe-inline (CSS-in-JS used by many libs).
        # - img-src: Allow self + data: (base64 images) + https: (external images).
        # - connect-src: Allow self + https: (API calls).
        csp_policy = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
            "style-src 'self' 'unsafe-inline' https:; "
            "img-src 'self' data: https:; "
            "font-src 'self' data: https:; "
            "connect-src 'self' https:;"
        )
        response.headers["Content-Security-Policy"] = csp_policy

        # 6. Permissions-Policy
        # Restrict browser APIs for a medical application
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )

        # 7. Referrer-Policy (preserve stricter route-level policies such as no-referrer)
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")

        # 8. Frontend/PWA bootstrap cache policy
        # Hashed /assets files are safe to cache, but the SPA HTML shell and service
        # worker bootstrap files must revalidate on every navigation/deploy. Otherwise
        # an already-open mobile/PWA session can keep serving an older UI bundle even
        # after staging has been updated successfully.
        if request.method == "GET":
            path = request.url.path
            content_type = response.headers.get("content-type", "").lower()
            is_frontend_html = (
                "text/html" in content_type
                and not path.startswith(("/api/", "/docs", "/redoc"))
            )
            is_pwa_bootstrap = path in {
                "/sw.js",
                "/registerSW.js",
                "/manifest.webmanifest",
            }

            if is_frontend_html or is_pwa_bootstrap:
                response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"

        # 9. Public treatment-plan share pages & APIs must never be cached, indexed,
        # or leak the high-entropy share token via Referer headers (including on 422/429).
        if request.url.path.startswith(("/share/plan/", "/api/v1/public/plan-share/")):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response.headers["Pragma"] = "no-cache"
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
            response.headers["Referrer-Policy"] = "no-referrer"

        return response
