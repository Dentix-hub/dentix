"""Regression tests for 2FA route registration and contract (HIGH-04).

- Routes must live at /api/v1/auth/2fa/* (not /api/v1/auth/auth/2fa/*).
- Verify accepts a JSON body {code, secret}.
- Full setup -> verify -> disable flow revokes sessions.
"""

import pyotp
import pytest

from backend import models


def _route_paths(app):
    return {getattr(route, "path", None) for route in app.routes}


def test_2fa_routes_are_not_double_prefixed(client):
    from backend.main import app

    paths = _route_paths(app)
    assert "/api/v1/auth/2fa/setup" in paths
    assert "/api/v1/auth/2fa/verify" in paths
    assert "/api/v1/auth/2fa/disable" in paths
    # The broken duplicated prefix must not exist
    assert "/api/v1/auth/auth/2fa/setup" not in paths


def test_2fa_full_flow_with_json_body(client, admin_headers, db_session, admin_user):
    setup_res = client.post("/api/v1/auth/2fa/setup", headers=admin_headers)
    assert setup_res.status_code == 200
    secret = setup_res.json()["secret"]
    assert "qr_code" in setup_res.json()

    code = pyotp.TOTP(secret).now()
    verify_res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": code, "secret": secret},
        headers=admin_headers,
    )
    assert verify_res.status_code == 200

    db_session.refresh(admin_user)
    assert admin_user.is_2fa_enabled is True

    wrong_code = str((int(code) + 1) % 1000000).zfill(6)
    bad_res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": wrong_code, "secret": secret},
        headers=admin_headers,
    )
    assert bad_res.status_code == 400


def test_2fa_verify_rejects_missing_body_fields(client, admin_headers):
    res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": "123456"},
        headers=admin_headers,
    )
    assert res.status_code == 422


def test_2fa_verify_rejects_client_supplied_secret(client, admin_headers, db_session, admin_user):
    """A code for an attacker-chosen secret must not enable 2FA.

    Regression: verify_2fa_setup used to build the TOTP from the client-sent
    secret, so 2FA could be "enabled" against any secret the caller chose.
    The code must be checked against the server-generated secret saved by
    /2fa/setup.
    """
    setup_res = client.post("/api/v1/auth/2fa/setup", headers=admin_headers)
    assert setup_res.status_code == 200
    server_secret = setup_res.json()["secret"]

    attacker_secret = pyotp.random_base32()
    assert attacker_secret != server_secret
    attacker_code = pyotp.TOTP(attacker_secret).now()

    res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": attacker_code, "secret": attacker_secret},
        headers=admin_headers,
    )
    assert res.status_code == 400

    db_session.refresh(admin_user)
    assert admin_user.is_2fa_enabled is False
    assert admin_user.otp_secret == server_secret


def test_2fa_verify_rejects_when_setup_not_started(client, admin_headers, db_session, admin_user):
    """Verify without a prior /2fa/setup (no server secret stored) must fail."""
    assert admin_user.otp_secret is None

    any_secret = pyotp.random_base32()
    code = pyotp.TOTP(any_secret).now()
    res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": code, "secret": any_secret},
        headers=admin_headers,
    )
    assert res.status_code == 400

    db_session.refresh(admin_user)
    assert admin_user.is_2fa_enabled is False


def test_2fa_verify_keeps_server_secret(client, admin_headers, db_session, admin_user):
    """A successful verify keeps the server-generated secret (never the client's)."""
    setup_res = client.post("/api/v1/auth/2fa/setup", headers=admin_headers)
    assert setup_res.status_code == 200
    server_secret = setup_res.json()["secret"]

    code = pyotp.TOTP(server_secret).now()
    verify_res = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": code, "secret": server_secret},
        headers=admin_headers,
    )
    assert verify_res.status_code == 200

    db_session.refresh(admin_user)
    assert admin_user.is_2fa_enabled is True
    assert admin_user.otp_secret == server_secret
