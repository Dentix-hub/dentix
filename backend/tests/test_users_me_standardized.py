"""
Verification tests for the consolidated /api/v1/users/me endpoint and StandardResponse wrapper.
"""
import pytest
from backend import models


def _set_known_password(db_session, user, password="KnownCurrent123!"):
    """Give the fixture user a known password.

    The shared fixtures create users with a password this file does not
    assert on, so password tests set their own known value first.
    """
    from backend.auth import get_password_hash

    user.hashed_password = get_password_hash(password)
    db_session.add(user)
    db_session.commit()
    db_session.expire_all()
    return password

def test_get_user_me_standardized(client, auth_headers, test_user):
    """
    Verify that GET /api/v1/users/me returns a StandardResponse[User].
    """
    response = client.get("/api/v1/users/me", headers=auth_headers)
    assert response.status_code == 200

    data = response.json()
    # Check for StandardResponse structure
    assert "success" in data
    assert data["success"] is True
    assert "data" in data

    user_data = data["data"]
    assert user_data["id"] == test_user.id
    assert user_data["username"] == test_user.username
    assert user_data["email"] == test_user.email

def test_update_user_me_standardized(client, auth_headers, test_user):
    """
    Verify that PUT /api/v1/users/me returns a StandardResponse[User].
    """
    new_email = "updated_me@test.com"
    response = client.put(
        "/api/v1/users/me",
        json={"email": new_email},
        headers=auth_headers
    )
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["email"] == new_email

def test_users_me_unauthenticated(client):
    """
    Verify that /api/v1/users/me requires authentication (401).
    """
    response = client.get("/api/v1/users/me")
    assert response.status_code == 401


def test_update_user_me_password_requires_current_password(client, auth_headers, test_user, db_session):
    """A password change without the current password must be rejected (400)."""
    from backend.auth import verify_password

    _set_known_password(db_session, test_user)

    response = client.put(
        "/api/v1/users/me",
        json={"password": "NewPass123!"},
        headers=auth_headers,
    )
    assert response.status_code == 400

    db_session.expire_all()
    stored = db_session.get(models.User, test_user.id)
    assert verify_password("KnownCurrent123!", stored.hashed_password) is True
    assert verify_password("NewPass123!", stored.hashed_password) is False


def test_update_user_me_password_rejects_wrong_current_password(client, auth_headers, test_user, db_session):
    """A password change with the wrong current password must be rejected (401)."""
    from backend.auth import verify_password

    _set_known_password(db_session, test_user)

    response = client.put(
        "/api/v1/users/me",
        json={"password": "NewPass123!", "current_password": "WrongPass123!"},
        headers=auth_headers,
    )
    assert response.status_code == 401

    db_session.expire_all()
    stored = db_session.get(models.User, test_user.id)
    assert verify_password("KnownCurrent123!", stored.hashed_password) is True
    assert verify_password("NewPass123!", stored.hashed_password) is False


def test_update_user_me_password_succeeds_with_current_password_and_revokes_sessions(
    client, auth_headers, test_user, db_session
):
    """A password change with the correct current password succeeds and revokes sessions."""
    from datetime import datetime, timedelta, timezone

    from backend.auth import verify_password

    _set_known_password(db_session, test_user)

    session = models.UserSession(
        user_id=test_user.id,
        token_hash="test-token-hash-p0-batch",
        ip_address="127.0.0.1",
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1),
        is_active=True,
    )
    db_session.add(session)
    db_session.commit()

    response = client.put(
        "/api/v1/users/me",
        json={"password": "NewPass123!", "current_password": "KnownCurrent123!"},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    stored = db_session.get(models.User, test_user.id)
    assert verify_password("NewPass123!", stored.hashed_password) is True
    assert verify_password("KnownCurrent123!", stored.hashed_password) is False

    db_session.refresh(session)
    assert session.is_active is False


def test_admin_password_reset_for_other_user_needs_no_current_password(
    client, admin_headers, admin_user, test_user, db_session
):
    """Scope guard: an admin resetting ANOTHER user's password must NOT need
    the target's current password (they cannot know it)."""
    from backend.auth import verify_password

    response = client.put(
        f"/api/v1/users/{test_user.id}",
        json={"password": "AdminSet123!"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    stored = db_session.get(models.User, test_user.id)
    assert verify_password("AdminSet123!", stored.hashed_password) is True
