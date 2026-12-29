"""Focused R-006 CORS regression tests for split-origin restore epoch discovery.

Verifies the real FastAPI ``CORSMiddleware`` configuration:
- Preflight ``OPTIONS`` is allowed on ``/api/auth/session``, ``/api/v1/auth/session``,
  and ``/api/v1/settings/tenant`` for actual headers sent by ``restoreEpoch.js``.
- Disallowed origins and unknown/unlisted headers remain rejected (HTTP 400).
- Explicit allowlists are preserved (no wildcard ``*``).
"""

from __future__ import annotations

import pytest
from starlette.middleware.cors import CORSMiddleware

ALLOWED_ORIGIN = "http://localhost:5173"
DISALLOWED_ORIGIN = "https://evil.example.invalid"

DISCOVERY_PATHS = (
    "/api/auth/session",
    "/api/v1/auth/session",
    "/api/v1/settings/tenant",
)

ALLOWED_HEADER_SETS = (
    "Cache-Control",
    "Cache-Control, X-Client-Contract-Version",
    "Cache-Control, Authorization",
    "X-Client-Contract-Version",
)


@pytest.mark.parametrize("path", DISCOVERY_PATHS)
@pytest.mark.parametrize("req_headers", ALLOWED_HEADER_SETS)
def test_r006_cors_preflight_allows_restore_epoch_discovery_headers(client, path, req_headers):
    """Real preflight for restore epoch discovery endpoints succeeds with Cache-Control."""
    response = client.options(
        path,
        headers={
            "Origin": ALLOWED_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": req_headers,
        },
    )
    assert response.status_code == 200, (
        f"OPTIONS {path} [{req_headers}] failed: {response.status_code} {response.text!r}"
    )
    assert response.headers.get("access-control-allow-origin") == ALLOWED_ORIGIN
    assert response.headers.get("access-control-allow-credentials") == "true"

    allowed_raw = response.headers.get("access-control-allow-headers", "")
    assert "*" not in {h.strip() for h in allowed_raw.split(",") if h.strip()}
    allowed_lower = {h.strip().lower() for h in allowed_raw.split(",") if h.strip()}
    for header_name in req_headers.split(","):
        assert header_name.strip().lower() in allowed_lower


@pytest.mark.parametrize("path", ("/api/auth/session", "/api/v1/settings/tenant"))
def test_r006_cors_preflight_rejects_disallowed_origin(client, path):
    """Disallowed origins must remain rejected even when requesting Cache-Control."""
    response = client.options(
        path,
        headers={
            "Origin": DISALLOWED_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Cache-Control",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("path", ("/api/auth/session", "/api/v1/settings/tenant"))
@pytest.mark.parametrize(
    "bad_headers",
    (
        "X-Evil-Header",
        "Cache-Control, X-Unknown-Header",
    ),
)
def test_r006_cors_preflight_rejects_unknown_headers(client, path, bad_headers):
    """Unknown/unlisted request headers must remain rejected with HTTP 400."""
    response = client.options(
        path,
        headers={
            "Origin": ALLOWED_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": bad_headers,
        },
    )
    assert response.status_code == 400
    assert "Disallowed CORS headers" in response.text


def test_r006_cors_middleware_uses_explicit_allowlist_no_wildcards():
    """Guard CORSMiddleware config directly: Cache-Control explicitly listed, zero wildcards."""
    from backend.main import app

    cors_entries = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    assert len(cors_entries) == 1
    opts = cors_entries[0].kwargs

    allow_headers = list(opts.get("allow_headers") or [])
    allow_origins = list(opts.get("allow_origins") or [])
    allow_methods = list(opts.get("allow_methods") or [])

    assert "Cache-Control" in allow_headers
    assert "*" not in allow_headers
    assert "*" not in allow_origins
    assert "*" not in allow_methods
    assert opts.get("allow_credentials") is True
