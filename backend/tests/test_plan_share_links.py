"""Tests for Phase 4B shareable treatment-plan links: minimization, HMAC IP, snapshot invalidation, gate lockout, and PG RLS."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
import psycopg2
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend import models
from backend.scripts import preflight_migrations as preflight
from backend.services.plan_share_flags import FEATURE_FLAG_PLAN_SHARE_LINKS
from backend.services.plan_share_service import hash_share_token, hmac_client_ip


def _enable_plan_share(db_session, tenant_id: int) -> None:
    if not db_session.query(models.FeatureFlag).filter_by(key=FEATURE_FLAG_PLAN_SHARE_LINKS).first():
        db_session.add(
            models.FeatureFlag(
                key=FEATURE_FLAG_PLAN_SHARE_LINKS,
                description="test share flag",
                is_global_enabled=False,
                rollout_percentage=0,
            )
        )
    if (
        not db_session.query(models.TenantFeature)
        .filter_by(tenant_id=tenant_id, feature_key=FEATURE_FLAG_PLAN_SHARE_LINKS)
        .first()
    ):
        db_session.add(
            models.TenantFeature(
                tenant_id=tenant_id,
                feature_key=FEATURE_FLAG_PLAN_SHARE_LINKS,
                is_enabled=True,
            )
        )
    db_session.commit()


def _seed_plan(db_session, tenant_id: int):
    patient = models.Patient(
        tenant_id=tenant_id,
        name="Ahmed SECRETLASTNAME",
        phone="01099887766",
        medical_history="SECRET_DIABETES_HISTORY",
        notes="SECRET_PATIENT_NOTE",
    )
    proc = models.Procedure(
        tenant_id=tenant_id,
        name="Root Canal Treatment",
        code="ENDO_RCT",
        category="endodontic",
        price=Decimal("1200.00"),
    )
    db_session.add_all([patient, proc])
    db_session.flush()

    wi = models.ClinicalWorkItem(
        tenant_id=tenant_id,
        patient_id=patient.id,
        kind="procedure",
        code="ENDO_RCT",
        status="planned",
        notes="SECRET_INTERNAL_WORK_NOTE",
    )
    plan = models.ClinicalTreatmentPlan(
        tenant_id=tenant_id,
        patient_id=patient.id,
        title="Restorative Plan A",
        status="proposed",
        notes="SECRET_PLAN_INTERNAL_NOTE",
    )
    db_session.add_all([wi, plan])
    db_session.flush()

    target = models.ClinicalWorkItemTarget(
        tenant_id=tenant_id,
        work_item_id=wi.id,
        target_kind="tooth",
        tooth_key="16",
    )
    phase = models.ClinicalTreatmentPlanPhase(
        tenant_id=tenant_id,
        plan_id=plan.id,
        phase_order=1,
        name="Phase 1",
        status="draft",
    )
    db_session.add_all([target, phase])
    db_session.flush()

    item = models.ClinicalTreatmentPlanItem(
        tenant_id=tenant_id,
        phase_id=phase.id,
        work_item_id=wi.id,
        item_order=1,
        status="planned",
        notes="SECRET_ITEM_NOTE",
    )
    inst_plan = models.InstallmentPlan(
        tenant_id=tenant_id,
        patient_id=patient.id,
        treatment_plan_id=plan.id,
        title="Split 2",
        total_amount=Decimal("1200.00"),
        down_payment=Decimal("0.00"),
        status="active",
    )
    db_session.add_all([item, inst_plan])
    db_session.flush()
    db_session.add(
        models.InstallmentItem(
            tenant_id=tenant_id,
            plan_id=inst_plan.id,
            sequence_no=1,
            due_date=date(2027, 1, 15),
            amount=Decimal("600.00"),
            is_down_payment=False,
        )
    )
    db_session.add(
        models.InstallmentItem(
            tenant_id=tenant_id,
            plan_id=inst_plan.id,
            sequence_no=2,
            due_date=date(2027, 2, 15),
            amount=Decimal("600.00"),
            is_down_payment=False,
        )
    )
    db_session.commit()
    return patient, plan, phase, proc


def test_plan_share_security_minimization_hmac_snapshot_and_gate(
    client, db_session, test_tenant, admin_headers, monkeypatch
):
    monkeypatch.setenv("PLAN_SHARE_IP_HMAC_SECRET", "test-hmac-secret-outside-db")
    patient, plan, phase, proc = _seed_plan(db_session, test_tenant.id)

    # Flag OFF: create returns 404, list returns enabled=false.
    r_off = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": False},
        headers=admin_headers,
    )
    assert r_off.status_code == 404
    assert client.get(f"/api/v1/plan-share/plans/{plan.id}", headers=admin_headers).json()["data"] == {
        "enabled": False,
        "links": [],
    }

    _enable_plan_share(db_session, test_tenant.id)

    # Unknown token returns 404 with mandatory anti-cache / noindex headers.
    r_missing = client.get("/api/v1/public/plan-share/nonexistent-token")
    assert r_missing.status_code == 404
    assert "no-store" in r_missing.headers.get("cache-control", "")
    assert "noindex" in r_missing.headers.get("x-robots-tag", "")
    assert "nofollow" in r_missing.headers.get("x-robots-tag", "")

    # Create share link (plaintext returned ONCE; only SHA-256 hash stored in DB).
    r_create = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": False},
        headers=admin_headers,
    )
    assert r_create.status_code == 200
    created = r_create.json()["data"]
    raw_token = created["share_token"]
    db_link = db_session.query(models.TreatmentPlanShareLink).filter_by(id=created["id"]).first()
    assert db_link is not None
    assert db_link.token_hash == hash_share_token(raw_token)
    assert db_link.token_hash != raw_token

    # Public open returns minimized payload with ZERO PHI and mandatory headers.
    r_open = client.get(f"/api/v1/public/plan-share/{raw_token}")
    assert r_open.status_code == 200
    assert "no-store" in r_open.headers.get("cache-control", "")
    assert "noindex" in r_open.headers.get("x-robots-tag", "")
    assert r_open.headers.get("referrer-policy") == "no-referrer"

    raw_text = json.dumps(r_open.json())
    assert "Ahmed" in raw_text
    assert "Root Canal Treatment" in raw_text
    assert "16" in raw_text
    for forbidden in (
        "SECRETLASTNAME",
        "01099887766",
        "SECRET_DIABETES_HISTORY",
        "SECRET_PATIENT_NOTE",
        "SECRET_INTERNAL_WORK_NOTE",
        "SECRET_PLAN_INTERNAL_NOTE",
        "SECRET_ITEM_NOTE",
        "xray",
        "attachment",
    ):
        assert forbidden not in raw_text, f"Forbidden field leaked: {forbidden}"

    data = r_open.json()["data"]
    assert data["patient_first_name"] == "Ahmed"
    assert data["plan"]["installment_schedule"] is not None
    assert len(data["plan"]["installment_schedule"]["items"]) == 2
    assert data["is_approved_current"] is False

    # Approve records server-keyed HMAC IP (NOT plain SHA-256) + snapshot hash.
    r_app = client.post(f"/api/v1/public/plan-share/{raw_token}/approve", json={})
    assert r_app.status_code == 200
    assert "no-store" in r_app.headers.get("cache-control", "")
    assert "noindex" in r_app.headers.get("x-robots-tag", "")
    assert r_app.headers.get("referrer-policy") == "no-referrer"
    assert r_app.json()["data"]["is_approved_current"] is True

    db_session.refresh(db_link)
    assert db_link.approved_snapshot_hash == data["snapshot_hash"]
    plain_sha_localhost = hashlib.sha256(b"127.0.0.1").hexdigest()
    assert db_link.approved_ip_hash != plain_sha_localhost
    assert db_link.approved_ip_hash == hmac_client_ip("127.0.0.1")

    audit_events = [
        a.event_type
        for a in db_session.query(models.ShareAccessAudit).filter_by(share_link_id=db_link.id).order_by(models.ShareAccessAudit.id.asc()).all()
    ]
    assert audit_events == ["open", "approved"]

    # Editing plan invalidates approval snapshot hash!
    proc.price = Decimal("1500.00")
    db_session.commit()

    r_after_edit = client.get(f"/api/v1/public/plan-share/{raw_token}")
    assert r_after_edit.status_code == 200
    edited_data = r_after_edit.json()["data"]
    assert edited_data["is_approved_current"] is False
    assert edited_data["plan_changed_since_approval"] is True

    # Revoking link immediately blocks access (404 + headers).
    r_rev = client.post(f"/api/v1/plan-share/{db_link.id}/revoke", headers=admin_headers)
    assert r_rev.status_code == 200
    assert client.get(f"/api/v1/public/plan-share/{raw_token}").status_code == 404

    # Cross-tenant isolation: another clinic cannot list or revoke this link.
    other_tenant = models.Tenant(name="Other Share Clinic", subscription_status="active", plan="professional", is_active=True)
    db_session.add(other_tenant)
    db_session.flush()
    other_admin = models.User(
        username=f"oth_{uuid.uuid4().hex[:6]}",
        hashed_password="x",
        role="admin",
        tenant_id=other_tenant.id,
        is_active=True,
    )
    db_session.add(other_admin)
    db_session.commit()
    from backend.auth import create_access_token
    other_headers = {"Authorization": f"Bearer {create_access_token({'sub': other_admin.username, 'tenant_id': other_tenant.id, 'role': 'admin'})}"}
    _enable_plan_share(db_session, other_tenant.id)
    assert client.post(f"/api/v1/plan-share/plans/{plan.id}", json={"expires_in_days": 7}, headers=other_headers).status_code == 404
    assert client.post(f"/api/v1/plan-share/{db_link.id}/revoke", headers=other_headers).status_code == 404

    # Optional last-4-digits gate + lockout after 5 wrong attempts (HTTP 429).
    r_gated = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": True},
        headers=admin_headers,
    )
    gated_token = r_gated.json()["data"]["share_token"]
    r_gate_prompt = client.get(f"/api/v1/public/plan-share/{gated_token}")
    assert r_gate_prompt.status_code == 200
    assert r_gate_prompt.json()["data"]["gate_required"] is True
    assert "plan" not in r_gate_prompt.json()["data"]

    for _ in range(4):
        bad = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "0000"})
        assert bad.status_code == 403
    locked = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "0000"})
    assert locked.status_code == 429
    # Even the right code is blocked while locked out!
    still_locked = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "7766"})
    assert still_locked.status_code == 429

    # After lockout expires, failed_gate_attempts resets to grant a fresh 5-attempt window.
    gated_link = db_session.query(models.TreatmentPlanShareLink).filter_by(
        token_hash=hash_share_token(gated_token)
    ).one()
    gated_link.locked_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    first_retry = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "0000"})
    assert first_retry.status_code == 403
    db_session.refresh(gated_link)
    assert gated_link.failed_gate_attempts == 1
    assert gated_link.locked_until is None

    for _ in range(3):
        bad_retry = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "0000"})
        assert bad_retry.status_code == 403
    relocked = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "0000"})
    assert relocked.status_code == 429

    # After lockout expires again, valid code unlocks and clears counter/lockout.
    gated_link.locked_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    unlocked_after_expiry = client.get(f"/api/v1/public/plan-share/{gated_token}", headers={"X-Share-Phone-Last4": "7766"})
    assert unlocked_after_expiry.status_code == 200
    assert unlocked_after_expiry.json()["data"]["gate_required"] is False
    db_session.refresh(gated_link)
    assert gated_link.failed_gate_attempts == 0
    assert gated_link.locked_until is None

    # Fresh gated link succeeds with valid last-4 digits.
    r_gated2 = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": True},
        headers=admin_headers,
    )
    gt2 = r_gated2.json()["data"]["share_token"]
    r_unlocked = client.get(f"/api/v1/public/plan-share/{gt2}", headers={"X-Share-Phone-Last4": "7766"})
    assert r_unlocked.status_code == 200
    assert r_unlocked.json()["data"]["gate_required"] is False
    assert r_unlocked.json()["data"]["patient_first_name"] == "Ahmed"

    # Gated approval requires valid phone last-4 digits.
    assert client.post(f"/api/v1/public/plan-share/{gt2}/approve", json={}).status_code == 403
    r_gated_app = client.post(
        f"/api/v1/public/plan-share/{gt2}/approve",
        json={"phone_last4": "7766"},
    )
    assert r_gated_app.status_code == 200
    assert r_gated_app.json()["data"]["is_approved_current"] is True


def test_list_plan_share_links_aggregates_counts_and_approval_without_n_plus_one(
    client, db_session, test_tenant, admin_headers, monkeypatch
):
    monkeypatch.setenv("PLAN_SHARE_IP_HMAC_SECRET", "test-hmac-secret-outside-db")
    _, plan, _, proc = _seed_plan(db_session, test_tenant.id)
    _enable_plan_share(db_session, test_tenant.id)

    link_a = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": False},
        headers=admin_headers,
    ).json()["data"]
    link_b = client.post(
        f"/api/v1/plan-share/plans/{plan.id}",
        json={"expires_in_days": 7, "require_phone_last4": False},
        headers=admin_headers,
    ).json()["data"]

    # Link A: open + approve (2 audit events). Link B: open twice + revoke (3 audit events).
    assert client.get(f"/api/v1/public/plan-share/{link_a['share_token']}").status_code == 200
    assert client.post(f"/api/v1/public/plan-share/{link_a['share_token']}/approve", json={}).status_code == 200

    assert client.get(f"/api/v1/public/plan-share/{link_b['share_token']}").status_code == 200
    assert client.get(f"/api/v1/public/plan-share/{link_b['share_token']}").status_code == 200
    assert client.post(f"/api/v1/plan-share/{link_b['id']}/revoke", headers=admin_headers).status_code == 200

    listed = client.get(f"/api/v1/plan-share/plans/{plan.id}", headers=admin_headers)
    assert listed.status_code == 200
    by_id = {row["id"]: row for row in listed.json()["data"]["links"]}
    assert by_id[link_a["id"]]["audit_count"] == 2
    assert by_id[link_a["id"]]["is_approved_current"] is True
    assert by_id[link_a["id"]]["plan_changed_since_approval"] is False
    assert by_id[link_b["id"]]["audit_count"] == 3
    assert by_id[link_b["id"]]["is_approved_current"] is False
    assert by_id[link_b["id"]]["plan_changed_since_approval"] is False
    assert by_id[link_b["id"]]["revoked_at"] is not None

    # Mutate plan price: approved link A now reports plan_changed_since_approval=True.
    proc.price = Decimal("1800.00")
    db_session.commit()
    listed_after = client.get(f"/api/v1/plan-share/plans/{plan.id}", headers=admin_headers)
    by_id_after = {row["id"]: row for row in listed_after.json()["data"]["links"]}
    assert by_id_after[link_a["id"]]["is_approved_current"] is False
    assert by_id_after[link_a["id"]]["plan_changed_since_approval"] is True
    assert by_id_after[link_b["id"]]["is_approved_current"] is False
    assert by_id_after[link_b["id"]]["plan_changed_since_approval"] is False


def test_postgres_plan_share_rls_append_only_and_system_lookup(monkeypatch):
    admin_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url or not admin_url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL PostgreSQL not configured")

    suffix = uuid.uuid4().hex[:8]
    db_name = f"dentix_psl_{suffix}"
    app_role = f"psl_app_{suffix}"
    sys_role = f"psl_sys_{suffix}"
    base_url, _ = admin_url.rsplit("/", 1)
    target_url = f"{base_url}/{db_name}"

    root_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with root_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        conn.execute(text(f'CREATE ROLE "{app_role}" LOGIN PASSWORD \'testpass\' NOSUPERUSER NOBYPASSRLS NOINHERIT'))
        conn.execute(text(f'CREATE ROLE "{sys_role}" LOGIN PASSWORD \'syspass\' NOSUPERUSER BYPASSRLS NOINHERIT'))

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", target_url)

    monkeypatch.setenv("DATABASE_URL", target_url)
    try:
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True

        command.downgrade(cfg, "e7f8a9b0c1d2")
        command.upgrade(cfg, "20261222b002")
        assert preflight.run_migration_health_check() is True

        with psycopg2.connect(target_url) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                for tbl in ("treatment_plan_share_links", "share_access_audit"):
                    cur.execute(
                        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s",
                        (tbl,),
                    )
                    assert cur.fetchone() == (True, True)
                    cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(sql.Identifier(tbl), sql.Identifier(app_role)))
                    cur.execute(sql.SQL("GRANT USAGE, SELECT ON SEQUENCE {} TO {}").format(sql.Identifier(f"{tbl}_id_seq"), sql.Identifier(app_role)))
                    cur.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(tbl), sql.Identifier(sys_role)))

                cur.execute(
                    "SELECT cmd FROM pg_policies WHERE schemaname = current_schema() AND tablename = 'share_access_audit' ORDER BY cmd"
                )
                assert [r[0] for r in cur.fetchall()] == ["INSERT", "SELECT"]

                cur.execute(
                    "INSERT INTO tenants (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted) "
                    "VALUES (1, 'Clinic A', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false), "
                    "       (2, 'Clinic B', 'active', 0, 'professional', true, NOW(), 0.00, 'off', false)"
                )
                cur.execute(
                    "INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted) "
                    "VALUES (1, 'P1', '01000000001', 1, NOW(), false)"
                )
                cur.execute(
                    "INSERT INTO clinical_treatment_plans (id, tenant_id, patient_id, title, status, version_id) "
                    "VALUES (1, 1, 1, 'Plan A', 'proposed', 1)"
                )

        app_url = make_url(target_url).set(username=app_role, password="testpass").render_as_string(hide_password=False)
        sys_url = make_url(target_url).set(username=sys_role, password="syspass").render_as_string(hide_password=False)
        exp = datetime.now(timezone.utc) + timedelta(days=7)

        app_engine = create_engine(app_url)
        with app_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == app_role
            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            link_id = conn.execute(
                text(
                    "INSERT INTO treatment_plan_share_links (tenant_id, patient_id, plan_id, token_hash, expires_at) "
                    "VALUES (1, 1, 1, :h, :e) RETURNING id"
                ),
                {"h": "a" * 64, "e": exp},
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO share_access_audit (tenant_id, share_link_id, event_type, ip_hmac) "
                    "VALUES (1, :lid, 'open', :ip)"
                ),
                {"lid": link_id, "ip": "b" * 64},
            )
            # Append-only: UPDATE/DELETE affect 0 rows.
            assert conn.execute(text("UPDATE share_access_audit SET event_type = 'revoked' WHERE tenant_id = 1")).rowcount == 0
            assert conn.execute(text("DELETE FROM share_access_audit WHERE tenant_id = 1")).rowcount == 0

        # Narrow BYPASSRLS lookup resolves tenant_id by token_hash.
        sys_engine = create_engine(sys_url)
        with sys_engine.begin() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == sys_role
            resolved_tenant = conn.execute(
                text("SELECT tenant_id FROM treatment_plan_share_links WHERE token_hash = :h"),
                {"h": "a" * 64},
            ).scalar_one()
            assert resolved_tenant == 1
        sys_engine.dispose()

        # Tenant 2 sees 0 rows under NOBYPASSRLS.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config('rls.tenant_id', '2', true)"))
            assert conn.execute(text("SELECT count(*) FROM treatment_plan_share_links")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM share_access_audit")).scalar_one() == 0
        app_engine.dispose()
    finally:
        with root_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{app_role}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{sys_role}"'))
        root_engine.dispose()
