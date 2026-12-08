"""PR-3 regression tests: dashboard finance masking, 2FA hardening, and IP block enforcement."""

from datetime import datetime, timedelta, timezone

import pyotp
import pytest

from backend import models
from backend.auth import create_access_token, get_password_hash
from backend.core.permissions import Role
from backend.services.cache_service import invalidate_dashboard_cache
from backend.utils.tenant_time import resolve_timezone


def _make_user(
    db_session,
    tenant_id: int | None,
    role: str,
    username: str,
    password: str = "ValidPass1!",
) -> tuple[models.User, dict[str, str]]:
    user = models.User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=get_password_hash(password),
        role=role,
        tenant_id=tenant_id,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    token = create_access_token(
        data={"sub": user.username, "role": user.role, "tenant_id": user.tenant_id}
    )
    return user, {"Authorization": f"Bearer {token}"}


def test_dashboard_masks_finance_for_non_finance_roles_without_poisoning_cache(
    client, db_session, test_tenant, admin_headers
):
    invalidate_dashboard_cache(test_tenant.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    local_now = datetime.now(resolve_timezone(test_tenant.timezone)).replace(tzinfo=None)

    doc_a, doc_a_headers = _make_user(db_session, test_tenant.id, Role.DOCTOR.value, "pr3_doc_a")
    doc_b, _ = _make_user(db_session, test_tenant.id, Role.DOCTOR.value, "pr3_doc_b")
    _, accountant_headers = _make_user(db_session, test_tenant.id, Role.ACCOUNTANT.value, "pr3_acct")
    _, manager_headers = _make_user(db_session, test_tenant.id, Role.MANAGER.value, "pr3_mgr")
    _, receptionist_headers = _make_user(db_session, test_tenant.id, Role.RECEPTIONIST.value, "pr3_recep")
    _, nurse_headers = _make_user(db_session, test_tenant.id, Role.NURSE.value, "pr3_nurse")
    _, assistant_headers = _make_user(db_session, test_tenant.id, Role.ASSISTANT.value, "pr3_asst")

    patient_a = models.Patient(
        name="Patient A",
        phone="01000000101",
        age=28,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
        assigned_doctor_id=doc_a.id,
        created_at=now,
    )
    patient_b = models.Patient(
        name="Patient B",
        phone="01000000102",
        age=35,
        medical_history="",
        notes="",
        tenant_id=test_tenant.id,
        assigned_doctor_id=doc_b.id,
        created_at=now,
    )
    db_session.add_all([patient_a, patient_b])
    db_session.flush()

    db_session.add_all(
        [
            models.Treatment(
                patient_id=patient_a.id,
                doctor_id=doc_a.id,
                tenant_id=test_tenant.id,
                diagnosis="caries",
                procedure="filling",
                cost=500.0,
                discount=0.0,
                date=now,
            ),
            models.Payment(
                patient_id=patient_a.id,
                doctor_id=doc_a.id,
                tenant_id=test_tenant.id,
                amount=300.0,
                date=now,
            ),
            models.Treatment(
                patient_id=patient_b.id,
                doctor_id=doc_b.id,
                tenant_id=test_tenant.id,
                diagnosis="endo",
                procedure="rct",
                cost=900.0,
                discount=0.0,
                date=now,
            ),
            models.Payment(
                patient_id=patient_b.id,
                doctor_id=doc_b.id,
                tenant_id=test_tenant.id,
                amount=400.0,
                date=now,
            ),
            models.Expense(
                item_name="Supplies",
                cost=150.0,
                category="materials",
                tenant_id=test_tenant.id,
                date=local_now.date(),
            ),
            models.Appointment(
                patient_id=patient_a.id,
                doctor_id=doc_a.id,
                tenant_id=test_tenant.id,
                date_time=local_now,
                status="Scheduled",
            ),
        ]
    )
    db_session.commit()

    # Warm clinic-wide cache as admin
    admin_res = client.get("/api/v1/stats/dashboard", headers=admin_headers)
    assert admin_res.status_code == 200, admin_res.text
    admin_data = admin_res.json()["data"]
    assert admin_data["total_revenue"] == pytest.approx(1400.0)
    assert admin_data["total_received"] == pytest.approx(700.0)
    assert admin_data["total_expenses"] == pytest.approx(150.0)
    assert admin_data["total_patients"] == 2
    assert admin_data["total_appointments_today"] == 1

    # Accountant & Manager keep clinic finance metrics
    for headers in (accountant_headers, manager_headers):
        res = client.get("/api/v1/stats/dashboard", headers=headers)
        assert res.status_code == 200
        d = res.json()["data"]
        assert d["total_revenue"] == pytest.approx(1400.0)
        assert d["total_expenses"] == pytest.approx(150.0)

    # Doctor sees only own assigned-patient finance figures
    doc_res = client.get("/api/v1/stats/dashboard", headers=doc_a_headers)
    assert doc_res.status_code == 200
    doc_data = doc_res.json()["data"]
    assert doc_data["total_revenue"] == pytest.approx(500.0)
    assert doc_data["total_received"] == pytest.approx(300.0)

    # Non-finance roles see counts, but all finance fields & revenue chart are zeroed
    finance_fields = (
        "total_revenue",
        "total_received",
        "outstanding",
        "monthly_revenue",
        "total_expenses",
        "net_profit",
        "today_revenue",
        "today_received",
        "today_outstanding",
        "today_expenses",
    )
    for headers in (receptionist_headers, nurse_headers, assistant_headers):
        res = client.get("/api/v1/stats/dashboard", headers=headers)
        assert res.status_code == 200
        masked = res.json()["data"]
        assert masked["total_patients"] == 2
        assert masked["total_appointments_today"] == 1
        assert masked["revenue_chart"] == []
        for field in finance_fields:
            assert masked[field] == 0.0

    # Cached clinic-wide entry must remain intact for admin after non-finance requests
    admin_after = client.get("/api/v1/stats/dashboard", headers=admin_headers)
    assert admin_after.status_code == 200
    assert admin_after.json()["data"]["total_revenue"] == pytest.approx(1400.0)
    invalidate_dashboard_cache(test_tenant.id)


def test_2fa_verify_requires_server_secret_and_disable_requires_credential(
    client, db_session, test_tenant
):
    user, headers = _make_user(
        db_session, test_tenant.id, Role.ADMIN.value, "pr3_2fa_user", password="UserPass123!"
    )

    # Cannot verify before /2fa/setup stores a server pending secret
    attacker_secret = pyotp.random_base32()
    no_setup = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": pyotp.TOTP(attacker_secret).now(), "secret": attacker_secret},
        headers=headers,
    )
    assert no_setup.status_code == 400

    # Initiate /2fa/setup -> stores server secret
    setup_res = client.post("/api/v1/auth/2fa/setup", headers=headers)
    assert setup_res.status_code == 200
    server_secret = setup_res.json()["secret"]

    # Reject client-supplied different secret even with matching TOTP code for fake secret
    forged = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": pyotp.TOTP(attacker_secret).now(), "secret": attacker_secret},
        headers=headers,
    )
    assert forged.status_code == 400
    db_session.expire_all()
    assert db_session.get(models.User, user.id).is_2fa_enabled is False

    # Verify with server secret succeeds
    ok_verify = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": pyotp.TOTP(server_secret).now(), "secret": server_secret},
        headers=headers,
    )
    assert ok_verify.status_code == 200
    db_session.expire_all()
    refreshed = db_session.get(models.User, user.id)
    assert refreshed.is_2fa_enabled is True
    assert refreshed.otp_secret == server_secret

    # Disable requires body credential
    assert client.delete("/api/v1/auth/2fa/disable", headers=headers).status_code == 400
    assert (
        client.request("DELETE", "/api/v1/auth/2fa/disable", json={}, headers=headers).status_code
        == 400
    )

    # Wrong password or wrong OTP rejected (403)
    assert (
        client.request(
            "DELETE",
            "/api/v1/auth/2fa/disable",
            json={"password": "WrongPassword!"},
            headers=headers,
        ).status_code
        == 403
    )
    assert (
        client.request(
            "DELETE",
            "/api/v1/auth/2fa/disable",
            json={"code": "000000"},
            headers=headers,
        ).status_code
        == 403
    )

    # Valid password disables 2FA
    disable_pw = client.request(
        "DELETE",
        "/api/v1/auth/2fa/disable",
        json={"password": "UserPass123!"},
        headers=headers,
    )
    assert disable_pw.status_code == 200
    db_session.expire_all()
    assert db_session.get(models.User, user.id).is_2fa_enabled is False

    # Re-enable and verify disable with valid current TOTP code
    setup2 = client.post("/api/v1/auth/2fa/setup", headers=headers)
    secret2 = setup2.json()["secret"]
    assert (
        client.post(
            "/api/v1/auth/2fa/verify",
            json={"code": pyotp.TOTP(secret2).now(), "secret": secret2},
            headers=headers,
        ).status_code
        == 200
    )
    disable_otp = client.request(
        "DELETE",
        "/api/v1/auth/2fa/disable",
        json={"code": pyotp.TOTP(secret2).now()},
        headers=headers,
    )
    assert disable_otp.status_code == 200
    db_session.expire_all()
    assert db_session.get(models.User, user.id).is_2fa_enabled is False


def test_blocked_ip_is_enforced_on_login_and_expired_block_unblocks(
    client, db_session, test_tenant
):
    _make_user(
        db_session, test_tenant.id, Role.DOCTOR.value, "pr3_ip_user", password="ValidPass1!"
    )

    # Active block for TestClient's resolved local IP ("127.0.0.1")
    active_block = models.BlockedIP(
        ip_address="127.0.0.1",
        reason="Brute force",
        blocked_by="superadmin",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
    )
    db_session.add(active_block)
    db_session.commit()

    blocked_resp = client.post(
        "/api/v1/auth/token",
        data={"username": "pr3_ip_user", "password": "ValidPass1!"},
    )
    assert blocked_resp.status_code == 403
    assert "IP address" in blocked_resp.json()["detail"]

    # Expire the block -> SecurityService.check_ip_blocked clears it and login succeeds
    db_session.expire_all()
    row = db_session.query(models.BlockedIP).filter(models.BlockedIP.ip_address == "127.0.0.1").first()
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    unblocked_resp = client.post(
        "/api/v1/auth/token",
        data={"username": "pr3_ip_user", "password": "ValidPass1!"},
    )
    assert unblocked_resp.status_code == 200, unblocked_resp.text


def test_2fa_setup_rejects_already_enabled_user_and_preserves_secret(
    client, db_session, test_tenant
):
    user, headers = _make_user(
        db_session, test_tenant.id, Role.DOCTOR.value, "pr3_2fa_overwrite", password="UserPass123!"
    )

    setup_resp = client.post("/api/v1/auth/2fa/setup", headers=headers)
    assert setup_resp.status_code == 200
    original_secret = setup_resp.json()["secret"]

    verify_resp = client.post(
        "/api/v1/auth/2fa/verify",
        json={"code": pyotp.TOTP(original_secret).now(), "secret": original_secret},
        headers=headers,
    )
    assert verify_resp.status_code == 200

    # Calling /2fa/setup again while 2FA is enabled must fail without rotating otp_secret.
    overwrite_resp = client.post("/api/v1/auth/2fa/setup", headers=headers)
    assert overwrite_resp.status_code == 400
    assert "secret" not in overwrite_resp.json()

    db_session.expire_all()
    refreshed = db_session.get(models.User, user.id)
    assert refreshed.is_2fa_enabled is True
    assert refreshed.otp_secret == original_secret

    attacker_secret = pyotp.random_base32()
    assert (
        client.request(
            "DELETE",
            "/api/v1/auth/2fa/disable",
            json={"code": pyotp.TOTP(attacker_secret).now()},
            headers=headers,
        ).status_code
        == 403
    )
