"""Phase 1A PR-A tests: lab_orders.revision_count, state_transitions_audit, and lab FSM flags."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone

import psycopg2
from psycopg2 import errors as pg_errors
from psycopg2 import sql
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text

from backend import models
from backend.scripts import preflight_migrations as preflight
from backend.services.lab_fsm_flags import (
    FEATURE_FLAG_LAB_FSM_AUDIT,
    FEATURE_FLAG_LAB_FSM_ENFORCE,
    FEATURE_FLAG_LAB_LATE_BADGE,
    LAB_FSM_FLAGS,
    ensure_lab_fsm_flags_registered,
)
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_legacy import adapt_legacy_json
from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS
from backend.tests.test_preflight_postgres_contract import (
    _create_database,
    _drop_database,
    _postgres_base_url,
    _url_for_database,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ALEMBIC_INI = os.path.join(REPO_ROOT, "backend", "alembic.ini")
DRIFT_SCRIPT = os.path.join(REPO_ROOT, "backend", "scripts", "check_migration_drift.py")


def _assert_zero_migration_drift(db_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["PYTHONPATH"] = REPO_ROOT
    result = subprocess.run(
        [sys.executable, DRIFT_SCRIPT],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"Drift check failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )


def test_models_export_and_schema_shape():
    assert hasattr(models, "StateTransitionAudit")
    audit_cls = models.StateTransitionAudit
    assert audit_cls.__tablename__ == "state_transitions_audit"

    lab_order_mapper = sa.inspect(models.LabOrder)
    assert "revision_count" in lab_order_mapper.columns
    rev_col = lab_order_mapper.columns["revision_count"]
    assert rev_col.nullable is False
    assert rev_col.default is not None and rev_col.default.arg == 0
    assert rev_col.server_default is not None and str(rev_col.server_default.arg) == "0"

    audit_table = audit_cls.__table__
    expected_columns = {
        "id",
        "tenant_id",
        "entity_type",
        "entity_id",
        "from_state",
        "to_state",
        "triggered_by_user_id",
        "source",
        "reason",
        "metadata",
        "created_at",
    }
    assert set(audit_table.columns.keys()) == expected_columns
    assert audit_cls.transition_metadata.property.columns[0].name == "metadata"
    assert audit_table.c.tenant_id.nullable is False
    assert audit_table.c.from_state.nullable is True
    assert audit_table.c.to_state.nullable is False
    assert audit_table.c.triggered_by_user_id.nullable is True
    assert audit_table.c.metadata.nullable is False
    assert audit_table.c.created_at.nullable is False

    index_map = {idx.name: [col.name for col in idx.columns] for idx in audit_table.indexes}
    assert index_map["ix_state_transitions_audit_tenant_entity_created"] == [
        "tenant_id",
        "entity_type",
        "entity_id",
        "created_at",
    ]


@pytest.mark.asyncio
async def test_ensure_lab_fsm_flags_registered_idempotent(async_db_session):
    await ensure_lab_fsm_flags_registered(async_db_session)
    await ensure_lab_fsm_flags_registered(async_db_session)
    await async_db_session.commit()

    rows = (
        await async_db_session.execute(
            select(models.FeatureFlag).where(models.FeatureFlag.key.in_(LAB_FSM_FLAGS))
        )
    ).scalars().all()
    by_key = {row.key: row for row in rows}
    assert set(by_key) == {
        FEATURE_FLAG_LAB_FSM_AUDIT,
        FEATURE_FLAG_LAB_FSM_ENFORCE,
        FEATURE_FLAG_LAB_LATE_BADGE,
    }
    for flag in by_key.values():
        assert flag.is_global_enabled is False
        assert flag.rollout_percentage == 0
        assert flag.description


def test_archive_contract_excludes_audit_and_defaults_revision_count():
    assert "state_transitions_audit" not in ARCHIVE_COLUMNS
    assert "revision_count" in ARCHIVE_COLUMNS["lab_orders"]

    payload = {
        "data": {
            "lab_orders": [
                {"id": 1, "tenant_id": 1, "status": "pending"},
                {"id": 2, "tenant_id": 1, "status": "in_progress", "revision_count": 3},
            ]
        }
    }
    adapted = adapt_archive_version(payload, "b2c3d4e5f6a7")
    assert adapted["data"]["lab_orders"][0]["revision_count"] == 0
    assert adapted["data"]["lab_orders"][1]["revision_count"] == 3
    # Input payload is not mutated.
    assert "revision_count" not in payload["data"]["lab_orders"][0]

    legacy = adapt_legacy_json(
        {
            "version": "1.0",
            "tenant_id": 7,
            "exported_at": "2026-01-01",
            "data": {
                "users": [
                    {
                        "id": 1,
                        "tenant_id": 7,
                        "username": "synthetic",
                        "role": "admin",
                    }
                ],
                "lab_orders": [
                    {"id": 10, "tenant_id": 7, "status": "pending"},
                    {"id": 11, "tenant_id": 7, "status": "in_progress", "revision_count": 2},
                ],
            },
        },
        tenant_id=7,
    )
    assert legacy["data"]["lab_orders"][0]["revision_count"] == 0
    assert legacy["data"]["lab_orders"][1]["revision_count"] == 2


def test_postgres_migration_rls_append_only_and_bypassrls_purge_restore(monkeypatch):
    base_url = _postgres_base_url()
    database, admin_url = _create_database(base_url)
    suffix = uuid.uuid4().hex[:8]
    app_role = f"lab_fsm_app_{suffix}"
    sys_role = f"lab_fsm_sys_{suffix}"
    app_pw = f"app_{suffix}"
    sys_pw = f"sys_{suffix}"

    def role_url(role: str, pw: str) -> str:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(admin_url)
        host = parts.hostname or "127.0.0.1"
        port = f":{parts.port}" if parts.port else ""
        return urlunsplit((parts.scheme, f"{role}:{pw}@{host}{port}", parts.path, parts.query, parts.fragment))

    try:
        monkeypatch.setenv("DATABASE_URL", admin_url)
        assert preflight.run_alembic_upgrade() is True
        assert preflight.run_migration_health_check() is True
        _assert_zero_migration_drift(admin_url)

        cfg = Config(ALEMBIC_INI)
        cfg.set_main_option("sqlalchemy.url", admin_url)

        # Verify reversible downgrade and re-upgrade.
        command.downgrade(cfg, "b2c3d4e5f6a7")
        engine = create_engine(admin_url)
        try:
            with engine.connect() as conn:
                insp = inspect(conn)
                assert "state_transitions_audit" not in set(insp.get_table_names())
                lab_cols = {c["name"] for c in insp.get_columns("lab_orders")}
                assert "revision_count" not in lab_cols
                remaining_flags = conn.execute(
                    text("SELECT key FROM feature_flags WHERE key = ANY(:keys)"),
                    {"keys": list(LAB_FSM_FLAGS)},
                ).scalars().all()
                assert remaining_flags == []
        finally:
            engine.dispose()

        command.upgrade(cfg, "a9b0c1d2e3f4")
        assert preflight.run_migration_health_check() is True
        _assert_zero_migration_drift(admin_url)

        # Verify FORCE RLS, policy commands (SELECT + INSERT only), seeded flags, and roles.
        with psycopg2.connect(admin_url) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT c.relrowsecurity, c.relforcerowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = current_schema()
                      AND c.relname = 'state_transitions_audit'
                    """
                )
                assert cur.fetchone() == (True, True)

                cur.execute(
                    """
                    SELECT policyname, cmd
                    FROM pg_policies
                    WHERE schemaname = current_schema()
                      AND tablename = 'state_transitions_audit'
                    ORDER BY cmd
                    """
                )
                policies = cur.fetchall()
                assert [cmd for _, cmd in policies] == ["INSERT", "SELECT"]

                cur.execute(
                    """
                    SELECT key, is_global_enabled, rollout_percentage
                    FROM feature_flags
                    WHERE key = ANY(%s)
                    ORDER BY key
                    """,
                    (list(LAB_FSM_FLAGS),),
                )
                assert cur.fetchall() == [
                    (FEATURE_FLAG_LAB_FSM_AUDIT, False, 0),
                    (FEATURE_FLAG_LAB_FSM_ENFORCE, False, 0),
                    (FEATURE_FLAG_LAB_LATE_BADGE, False, 0),
                ]

                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOBYPASSRLS NOINHERIT").format(
                        sql.Identifier(app_role)
                    ),
                    (app_pw,),
                )
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER BYPASSRLS NOINHERIT").format(
                        sql.Identifier(sys_role)
                    ),
                    (sys_pw,),
                )
                for role in (app_role, sys_role):
                    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
                    cur.execute(
                        sql.SQL(
                            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE state_transitions_audit TO {}"
                        ).format(sql.Identifier(role))
                    )
                    cur.execute(
                        sql.SQL("GRANT USAGE, SELECT ON SEQUENCE state_transitions_audit_id_seq TO {}").format(
                            sql.Identifier(role)
                        )
                    )

                cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (app_role,))
                assert cur.fetchone() == (False, False)
                cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (sys_role,))
                assert cur.fetchone() == (False, True)

                # Seed two tenants, users, patient, lab, and a lab_order.
                cur.execute(
                    """
                    INSERT INTO tenants
                        (id, name, subscription_status, payment_failed_count, plan, is_active, created_at, total_revenue, backup_frequency, is_deleted)
                    VALUES
                        (1, 'Clinic One', 'active', 0, 'trial', true, NOW(), 0.00, 'off', false),
                        (2, 'Clinic Two', 'active', 0, 'trial', true, NOW(), 0.00, 'off', false)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO users
                        (id, username, hashed_password, failed_login_attempts, is_2fa_enabled, role, tenant_id, patient_visibility_mode, can_view_other_doctors_history, is_active, is_deleted)
                    VALUES
                        (11, 'u1', 'x', 0, false, 'admin', 1, 'all_assigned', false, true, false),
                        (22, 'u2', 'x', 0, false, 'admin', 2, 'all_assigned', false, true, false)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patients (id, name, phone, tenant_id, created_at, is_deleted)
                    VALUES (101, 'P1', '01000000001', 1, NOW(), false)
                    """
                )
                cur.execute(
                    "INSERT INTO laboratories (id, name, tenant_id) VALUES (201, 'Lab 1', 1)"
                )
                cur.execute(
                    """
                    INSERT INTO lab_orders (id, patient_id, laboratory_id, work_type, status, tenant_id)
                    VALUES (301, 101, 201, 'Crown', 'pending', 1)
                    """
                )
                cur.execute("SELECT revision_count FROM lab_orders WHERE id = 301")
                assert cur.fetchone() == (0,)

        # NOBYPASSRLS app role: unset tenant fails closed.
        with psycopg2.connect(role_url(app_role, app_pw)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM state_transitions_audit")
                assert cur.fetchone()[0] == 0
                with pytest.raises(pg_errors.InsufficientPrivilege):
                    cur.execute(
                        """
                        INSERT INTO state_transitions_audit
                            (tenant_id, entity_type, entity_id, from_state, to_state, source, metadata)
                        VALUES (1, 'LAB_ORDER', 301, NULL, 'pending', 'router', '{}'::json)
                        """
                    )
                conn.rollback()

        # Seed tenant 2 row under BYPASSRLS system role.
        with psycopg2.connect(role_url(sys_role, sys_pw)) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO state_transitions_audit
                        (tenant_id, entity_type, entity_id, from_state, to_state, triggered_by_user_id, source, metadata)
                    VALUES (2, 'LAB_ORDER', 999, NULL, 'pending', 22, 'service', '{}'::json)
                    """
                )
            conn.commit()

        # NOBYPASSRLS app role scoped to tenant 1: own insert/select OK, cross-tenant blocked, UPDATE/DELETE denied.
        with psycopg2.connect(role_url(app_role, app_pw)) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL rls.tenant_id = '1'")
                cur.execute(
                    """
                    INSERT INTO state_transitions_audit
                        (tenant_id, entity_type, entity_id, from_state, to_state, triggered_by_user_id, source, reason, metadata)
                    VALUES (1, 'LAB_ORDER', 301, 'pending', 'in_progress', 11, 'router', 'sent to lab', '{"fsm_violation": false}'::json)
                    RETURNING id, created_at
                    """
                )
                t1_id, t1_created_at = cur.fetchone()
                cur.execute("SELECT tenant_id, entity_id, to_state FROM state_transitions_audit")
                assert cur.fetchall() == [(1, 301, "in_progress")]

                cur.execute("SAVEPOINT sp_cross_insert")
                with pytest.raises(pg_errors.InsufficientPrivilege):
                    cur.execute(
                        """
                        INSERT INTO state_transitions_audit
                            (tenant_id, entity_type, entity_id, from_state, to_state, source, metadata)
                        VALUES (2, 'LAB_ORDER', 999, 'pending', 'completed', 'router', '{}'::json)
                        """
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_cross_insert")

                cur.execute("UPDATE state_transitions_audit SET reason = 'tampered' WHERE id = %s", (t1_id,))
                assert cur.rowcount == 0
                cur.execute("DELETE FROM state_transitions_audit WHERE id = %s", (t1_id,))
                assert cur.rowcount == 0
                cur.execute("SELECT reason FROM state_transitions_audit WHERE id = %s", (t1_id,))
                assert cur.fetchone() == ("sent to lab",)
            conn.commit()

        # Purge/restore check (R2/A4): BYPASSRLS system role can delete and restore audit rows.
        with psycopg2.connect(role_url(sys_role, sys_pw)) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM state_transitions_audit WHERE tenant_id = 1 RETURNING id, entity_type, entity_id, from_state, to_state, triggered_by_user_id, source, reason, metadata, created_at"
                )
                deleted_rows = cur.fetchall()
                assert len(deleted_rows) == 1
                row = deleted_rows[0]
                cur.execute(
                    """
                    INSERT INTO state_transitions_audit
                        (id, tenant_id, entity_type, entity_id, from_state, to_state, triggered_by_user_id, source, reason, metadata, created_at)
                    VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s::json, %s)
                    """,
                    (
                        row[0],
                        row[1],
                        row[2],
                        row[3],
                        row[4],
                        row[5],
                        row[6],
                        row[7],
                        json.dumps(row[8]),
                        row[9] or datetime.now(timezone.utc),
                    ),
                )
                cur.execute("SELECT count(*) FROM state_transitions_audit WHERE tenant_id = 1")
                assert cur.fetchone()[0] == 1
                cur.execute("SELECT count(*) FROM state_transitions_audit WHERE tenant_id = 2")
                assert cur.fetchone()[0] == 1
            conn.commit()

        # Deleting a referenced lab_orders row succeeds without FK error (clinic restore compatibility).
        with psycopg2.connect(admin_url) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM lab_orders WHERE id = 301")
                assert cur.rowcount == 1
                cur.execute("SELECT count(*) FROM state_transitions_audit WHERE entity_id = 301")
                assert cur.fetchone()[0] == 1
            conn.commit()
    finally:
        _drop_database(base_url, database)
        with psycopg2.connect(_url_for_database(base_url, "postgres")) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                for role in (app_role, sys_role):
                    cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
