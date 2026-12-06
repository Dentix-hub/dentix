"""
Verification tests for the consolidated /api/v1/users/me endpoint and StandardResponse wrapper.
"""
from datetime import datetime, timedelta, timezone

import pytest

from backend import auth, models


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


def test_update_user_me_password_requires_current_password(client, auth_headers, db_session, test_user):
    response = client.put(
        "/api/v1/users/me",
        json={"password": "NewStrong#Pass99!"},
        headers=auth_headers,
    )
    assert response.status_code == 400, response.text

    db_session.expire_all()
    refreshed = db_session.get(models.User, test_user.id)
    assert auth.verify_password("testpass123", refreshed.hashed_password)


def test_update_user_me_password_rejects_wrong_current_password(client, auth_headers, db_session, test_user):
    response = client.put(
        "/api/v1/users/me",
        json={
            "current_password": "WrongPassword1!",
            "password": "NewStrong#Pass99!",
        },
        headers=auth_headers,
    )
    assert response.status_code == 403, response.text

    db_session.expire_all()
    refreshed = db_session.get(models.User, test_user.id)
    assert auth.verify_password("testpass123", refreshed.hashed_password)


def test_update_user_me_password_succeeds_and_revokes_sessions(client, auth_headers, db_session, test_user):
    session = models.UserSession(
        user_id=test_user.id,
        token_hash="active-session-hash-users-me-test",
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=7),
        is_active=True,
    )
    db_session.add(session)
    db_session.commit()
    db_session.refresh(session)

    response = client.put(
        "/api/v1/users/me",
        json={
            "current_password": "testpass123",
            "password": "NewStrong#Pass99!",
        },
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    refreshed_user = db_session.get(models.User, test_user.id)
    refreshed_session = db_session.get(models.UserSession, session.id)
    assert auth.verify_password("NewStrong#Pass99!", refreshed_user.hashed_password)
    assert not auth.verify_password("testpass123", refreshed_user.hashed_password)
    assert refreshed_session.is_active is False


def test_admin_update_other_user_password_does_not_require_current_password(
    client, admin_headers, db_session, test_user
):
    response = client.put(
        f"/api/v1/users/{test_user.id}",
        json={"password": "AdminReset#Pass99!"},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text

    db_session.expire_all()
    refreshed = db_session.get(models.User, test_user.id)
    assert auth.verify_password("AdminReset#Pass99!", refreshed.hashed_password)


def test_update_user_me_clears_email_and_preserves_when_omitted(
    client, auth_headers, db_session, test_user
):
    original_email = test_user.email
    assert original_email

    # Omitting email preserves existing email
    keep_resp = client.put("/api/v1/users/me", json={}, headers=auth_headers)
    assert keep_resp.status_code == 200, keep_resp.text
    db_session.expire_all()
    assert db_session.get(models.User, test_user.id).email == original_email

    # Clearing via null sets email to None
    clear_null_resp = client.put("/api/v1/users/me", json={"email": None}, headers=auth_headers)
    assert clear_null_resp.status_code == 200, clear_null_resp.text
    db_session.expire_all()
    assert db_session.get(models.User, test_user.id).email is None

    # Restore email, then clear via empty string
    restore_resp = client.put(
        "/api/v1/users/me",
        json={"email": f"restored_{test_user.id}@clinic.test"},
        headers=auth_headers,
    )
    assert restore_resp.status_code == 200, restore_resp.text

    clear_empty_resp = client.put("/api/v1/users/me", json={"email": ""}, headers=auth_headers)
    assert clear_empty_resp.status_code == 200, clear_empty_resp.text
    db_session.expire_all()
    assert db_session.get(models.User, test_user.id).email is None
