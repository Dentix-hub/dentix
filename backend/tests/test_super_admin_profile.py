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


def test_super_admin_profile_update_policy(client, super_admin_user, super_admin_headers, db_session):
    _set_known_password(db_session, super_admin_user)

    # 1. Reject empty update
    res_empty = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={},
    )
    assert res_empty.status_code == 400
    assert "لم يتم تقديم أي بيانات" in res_empty.json()["detail"]

    # 2. Reject weak password (< 8 chars)
    res_weak_pwd = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={"password": "short", "current_password": "KnownCurrent123!"},
    )
    assert res_weak_pwd.status_code == 400
    assert "8 أحرف" in res_weak_pwd.json()["detail"]

    # 3. Successful update of username, email and strong password
    res_success = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={
            "username": "super_admin_updated",
            "email": "updated_super@dentix.test",
            "password": "StrongPassword9988!@#",
            "current_password": "KnownCurrent123!",
        },
    )
    assert res_success.status_code == 200, res_success.text
    data = res_success.json()["data"]
    assert data["username"] == "super_admin_updated"
    assert data["email"] == "updated_super@dentix.test"


def test_super_admin_profile_password_requires_current_password(
    client, super_admin_user, super_admin_headers, db_session
):
    """A super-admin password change without the current password must be rejected (400)."""
    from backend import models
    from backend.auth import verify_password

    _set_known_password(db_session, super_admin_user)

    res = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={"password": "AnotherStrong9988!@#"},
    )
    assert res.status_code == 400

    db_session.expire_all()
    stored = db_session.get(models.User, super_admin_user.id)
    assert verify_password("KnownCurrent123!", stored.hashed_password) is True


def test_super_admin_profile_password_rejects_wrong_current_password(
    client, super_admin_user, super_admin_headers, db_session
):
    """A super-admin password change with the wrong current password must be rejected (401)."""
    from backend import models
    from backend.auth import verify_password

    _set_known_password(db_session, super_admin_user)

    res = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={"password": "AnotherStrong9988!@#", "current_password": "WrongPass123!"},
    )
    assert res.status_code == 401

    db_session.expire_all()
    stored = db_session.get(models.User, super_admin_user.id)
    assert verify_password("KnownCurrent123!", stored.hashed_password) is True
