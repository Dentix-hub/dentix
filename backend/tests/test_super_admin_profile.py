from datetime import datetime, timedelta, timezone

from backend import auth, models


def test_super_admin_profile_update_policy(client, super_admin_user, super_admin_headers):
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
        json={"current_password": "superpass123", "password": "short"},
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
            "current_password": "superpass123",
            "password": "StrongPassword9988!@#",
        },
    )
    assert res_success.status_code == 200, res_success.text
    data = res_success.json()["data"]
    assert data["username"] == "super_admin_updated"
    assert data["email"] == "updated_super@dentix.test"


def test_super_admin_password_change_requires_current_password(
    client, db_session, super_admin_user, super_admin_headers
):
    original_hash = super_admin_user.hashed_password
    res = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={"password": "NewStrongPass9988!@#"},
    )
    assert res.status_code == 400, res.text
    assert "Current password is required" in res.json()["detail"]

    db_session.expire_all()
    refreshed = db_session.get(models.User, super_admin_user.id)
    assert refreshed.hashed_password == original_hash


def test_super_admin_password_change_rejects_wrong_current_password(
    client, db_session, super_admin_user, super_admin_headers
):
    original_hash = super_admin_user.hashed_password
    res = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={
            "current_password": "WrongPassword123!",
            "password": "NewStrongPass9988!@#",
        },
    )
    assert res.status_code == 403, res.text
    assert "Current password is incorrect" in res.json()["detail"]

    db_session.expire_all()
    refreshed = db_session.get(models.User, super_admin_user.id)
    assert refreshed.hashed_password == original_hash


def test_super_admin_password_change_revokes_all_sessions(
    client, db_session, super_admin_user, super_admin_headers
):
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    session_1 = models.UserSession(
        user_id=super_admin_user.id,
        token_hash="super_admin_sess_hash_1",
        is_active=True,
        expires_at=now_naive + timedelta(hours=2),
    )
    session_2 = models.UserSession(
        user_id=super_admin_user.id,
        token_hash="super_admin_sess_hash_2",
        is_active=True,
        expires_at=now_naive + timedelta(hours=4),
    )
    db_session.add_all([session_1, session_2])
    db_session.commit()

    res = client.put(
        "/api/v1/admin/system/profile",
        headers=super_admin_headers,
        json={
            "current_password": "superpass123",
            "password": "NewStrongPass9988!@#",
        },
    )
    assert res.status_code == 200, res.text

    db_session.expire_all()
    refreshed_user = db_session.get(models.User, super_admin_user.id)
    assert auth.verify_password("NewStrongPass9988!@#", refreshed_user.hashed_password)
    assert refreshed_user.active_session_id == f"revoked_all_{super_admin_user.id}"

    sessions = (
        db_session.query(models.UserSession)
        .filter(models.UserSession.user_id == super_admin_user.id)
        .all()
    )
    assert len(sessions) == 2
    assert all(sess.is_active is False for sess in sessions)
