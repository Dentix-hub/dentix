"""PostgreSQL RLS, migration, and fail-closed content encryption tests for T014 (Slice A03)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError, InternalError, ProgrammingError
from sqlalchemy.orm import Session

from backend import models
from backend.core.security import (
    AssistantContentEncryption,
    DecryptionError,
    EncryptionError,
    InvalidKeyError,
    KeyNotConfiguredError,
)
from backend.models.assistant import (
    DELETION_RECORD_REASONS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantMessage,
)
from backend.scripts import preflight_migrations
from backend.services.assistant_storage import (
    assert_encrypted_payload,
    read_assistant_draft_parameters,
    read_assistant_message_content,
    record_conversation_deletion,
    store_assistant_action_draft,
    store_assistant_message,
)
from backend.tests.test_preflight_postgres_contract import (
    _create_database,
    _drop_database,
    _postgres_base_url,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = REPO_ROOT / "backend" / "alembic.ini"
DRIFT_SCRIPT_PATH = REPO_ROOT / "backend" / "scripts" / "check_migration_drift.py"


@pytest.fixture
def pg_server():
    """Require a reachable PostgreSQL instance when DENTIX_REQUIRE_PG_TESTS=1."""
    try:
        base_url = _postgres_base_url()
    except pytest.skip.Exception:
        if os.getenv("DENTIX_REQUIRE_PG_TESTS") == "1":
            raise AssertionError("DENTIX_REQUIRE_PG_TESTS=1 requires a reachable PostgreSQL server")
        raise

    created_dbs: list[str] = []
    yield {"url": base_url, "created_dbs": created_dbs}
    for db_name in created_dbs:
        try:
            _drop_database(base_url, db_name)
        except Exception:
            pass


def _create_temp_db(pg_server: dict, prefix: str) -> str:
    db_name, db_url = _create_database(pg_server["url"])
    pg_server["created_dbs"].append(db_name)
    return db_url


def _assert_zero_migration_drift(db_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    proc = subprocess.run(
        [sys.executable, str(DRIFT_SCRIPT_PATH)],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"check_migration_drift.py failed (exit {proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def _seed_clinics_and_users(conn, *, include_second_clinic: bool = True) -> None:
    session = Session(bind=conn)
    session.add(models.Tenant(id=1, name="Clinic One"))
    if include_second_clinic:
        session.add(models.Tenant(id=2, name="Clinic Two"))
    session.flush()

    conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
    session.add_all(
        [
            models.User(
                id=101,
                tenant_id=1,
                username="doc1_c1",
                email="doc1@c1.test",
                hashed_password="x",
                full_name="Doc One",
                role="doctor",
                is_active=True,
            ),
            models.User(
                id=102,
                tenant_id=1,
                username="doc2_c1",
                email="doc2@c1.test",
                hashed_password="x",
                full_name="Doc Two",
                role="doctor",
                is_active=True,
            ),
        ]
    )
    session.flush()
    if include_second_clinic:
        conn.execute(text("SET LOCAL rls.tenant_id = '2'"))
        session.add(
            models.User(
                id=201,
                tenant_id=2,
                username="doc1_c2",
                email="doc1@c2.test",
                hashed_password="x",
                full_name="Doc C2",
                role="doctor",
                is_active=True,
            )
        )
        session.flush()
    session.close()


def _provision_restricted_role(conn) -> None:
    conn.execute(
        text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dentix_t014_restricted') THEN "
            "CREATE ROLE dentix_t014_restricted NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE; "
            "END IF; END $$;"
        )
    )
    conn.execute(text("GRANT USAGE ON SCHEMA public TO dentix_t014_restricted"))
    conn.execute(
        text(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON "
            "assistant_deletion_records, assistant_conversations, "
            "assistant_messages, assistant_action_drafts TO dentix_t014_restricted"
        )
    )
    conn.execute(text("GRANT SELECT ON tenants, users TO dentix_t014_restricted"))


def _bind_restricted_context(conn, *, tenant_id: int, user_id: int) -> None:
    conn.execute(text("SET LOCAL ROLE dentix_t014_restricted"))
    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tenant_id)})
    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(user_id)})


def test_deletion_record_schema_has_no_text_audio_or_pii() -> None:
    """Verify assistant_deletion_records is minimal, INDEFINITE by default, and free of content/audio."""
    table = models.Base.metadata.tables["assistant_deletion_records"]
    assert "assistant_deletion_records" in models.Base.metadata.tables
    assert "assistant_deletion_records" in preflight_migrations.RLS_TABLES
    assert table.c.expires_at.nullable is True
    assert table.c.expires_at.default is None
    assert DELETION_RECORD_REASONS == (
        "user_deleted",
        "retention_expired",
        "admin_purge",
        "backup_reapply",
    )

    cols = set(table.columns.keys())
    assert cols.isdisjoint(
        {
            "raw_prompt",
            "prompt",
            "content",
            "encrypted_content",
            "parameters",
            "encrypted_parameters",
            "audio",
            "audio_path",
            "transcript",
            "patient_name",
            "messages",
            "api_key",
        }
    )


def test_postgres_deletion_records_migration_and_drift_parity(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove empty bootstrap, 6e7f8a9b0c1d <-> 7f8a9b0c1d2e upgrade/downgrade, and zero drift."""
    empty_db_url = _create_temp_db(pg_server, "dentix_t014_empty")
    monkeypatch.setenv("DATABASE_URL", empty_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True
    assert preflight_migrations.run_migration_health_check() is True

    engine_empty = create_engine(empty_db_url)
    try:
        assert "assistant_deletion_records" in set(inspect(engine_empty).get_table_names())
        _assert_zero_migration_drift(empty_db_url)
        with engine_empty.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "7f8a9b0c1d2e"
            )
    finally:
        engine_empty.dispose()

    existing_db_url = _create_temp_db(pg_server, "dentix_t014_existing")
    monkeypatch.setenv("DATABASE_URL", existing_db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.set_main_option("sqlalchemy.url", existing_db_url)
    command.downgrade(cfg, "6e7f8a9b0c1d")

    engine_existing = create_engine(existing_db_url)
    try:
        assert "assistant_deletion_records" not in set(inspect(engine_existing).get_table_names())
        command.upgrade(cfg, "7f8a9b0c1d2e")
        assert "assistant_deletion_records" in set(inspect(engine_existing).get_table_names())
        _assert_zero_migration_drift(existing_db_url)
        assert preflight_migrations.run_migration_health_check() is True
    finally:
        engine_existing.dispose()


def test_postgres_deletion_records_rls_isolation_constraints_and_non_cascade(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove tenant+owner RLS, fail-closed GUCs, constraints, and survival after conversation delete."""
    db_url = _create_temp_db(pg_server, "dentix_t014_rls")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_clinics_and_users(conn, include_second_clinic=True)
            _provision_restricted_role(conn)

        conv_t1_u1 = str(uuid.uuid4())
        conv_t1_u2 = str(uuid.uuid4())
        conv_t2_u1 = str(uuid.uuid4())

        with engine.begin() as conn:
            for tid, uid, cid in (
                (1, 101, conv_t1_u1),
                (1, 102, conv_t1_u2),
                (2, 201, conv_t2_u1),
            ):
                _bind_restricted_context(conn, tenant_id=tid, user_id=uid)
                s = Session(bind=conn)
                s.add(
                    AssistantConversation(
                        id=cid,
                        tenant_id=tid,
                        owner_user_id=uid,
                        kind="general",
                    )
                )
                s.flush()
                record_conversation_deletion(
                    s,
                    tenant_id=tid,
                    owner_user_id=uid,
                    conversation_id=cid,
                    safe_reason="user_deleted",
                )
                s.flush()
                # Purging the conversation must NOT delete the deletion record
                s.execute(
                    text("DELETE FROM assistant_conversations WHERE id = :cid"),
                    {"cid": cid},
                )
                s.close()

        # Fail-closed GUCs & rls.bypass_rls='true'
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE dentix_t014_restricted"))
            conn.execute(text("SELECT set_config('rls.tenant_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.user_id', '', true)"))
            conn.execute(text("SELECT set_config('rls.bypass_rls', 'true', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_deletion_records")).scalar_one() == 0

            conn.execute(text("SELECT set_config('rls.tenant_id', '1', true)"))
            assert conn.execute(text("SELECT COUNT(*) FROM assistant_deletion_records")).scalar_one() == 0

        # Tenant 1 User 101 sees ONLY own deletion record (with expires_at=NULL INDEFINITE) even after conversation is gone
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=101)
            rows = conn.execute(
                text("SELECT conversation_id, expires_at FROM assistant_deletion_records")
            ).all()
            assert rows == [(conv_t1_u1, None)]
            # Direct SQL INSERT with explicit expires_at=NULL succeeds under restricted RLS role
            conn.execute(
                text(
                    "INSERT INTO assistant_deletion_records "
                    "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                    "VALUES (:id, 1, 101, 'conv-sql-null-exp', 'user_deleted', NULL)"
                ),
                {"id": str(uuid.uuid4())},
            )
            assert (
                conn.execute(
                    text(
                        "SELECT expires_at FROM assistant_deletion_records "
                        "WHERE conversation_id = 'conv-sql-null-exp'"
                    )
                ).scalar_one()
                is None
            )
            assert (
                conn.execute(
                    text(
                        "UPDATE assistant_deletion_records SET safe_reason = 'admin_purge' "
                        "WHERE conversation_id IN (:c2, :c3)"
                    ),
                    {"c2": conv_t1_u2, "c3": conv_t2_u1},
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    text("DELETE FROM assistant_deletion_records WHERE conversation_id IN (:c2, :c3)"),
                    {"c2": conv_t1_u2, "c3": conv_t2_u1},
                ).rowcount
                == 0
            )

        # Forged INSERT as User 101 under User 102 context blocked
        with engine.begin() as conn:
            _bind_restricted_context(conn, tenant_id=1, user_id=102)
            with pytest.raises((ProgrammingError, InternalError, IntegrityError)):
                conn.execute(
                    text(
                        "INSERT INTO assistant_deletion_records "
                        "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                        "VALUES (:id, 1, 101, 'forged-conv', 'user_deleted', now() + interval '365 days')"
                    ),
                    {"id": str(uuid.uuid4())},
                )

        # DB constraints & cross-tenant owner trigger checks
        bad_cases = [
            # Duplicate (tenant_id, owner_user_id, conversation_id)
            (
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                f"VALUES ('dr-dup', 1, 101, '{conv_t1_u1}', 'user_deleted', now() + interval '365 days')",
                1,
                101,
            ),
            # Empty conversation_id
            (
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                "VALUES ('dr-empty', 1, 101, '', 'user_deleted', now() + interval '365 days')",
                1,
                101,
            ),
            # Invalid safe_reason
            (
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                "VALUES ('dr-reason', 1, 101, 'conv-x', 'raw_patient_note', now() + interval '365 days')",
                1,
                101,
            ),
            # expires_at <= deleted_at
            (
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, deleted_at, expires_at) "
                "VALUES ('dr-exp', 1, 101, 'conv-x2', 'user_deleted', now(), now() - interval '1 day')",
                1,
                101,
            ),
            # Cross-tenant owner_user_id
            (
                "INSERT INTO assistant_deletion_records "
                "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                "VALUES ('dr-owner', 1, 201, 'conv-x3', 'user_deleted', now() + interval '365 days')",
                1,
                201,
            ),
        ]
        for stmt, tid, uid in bad_cases:
            with pytest.raises((IntegrityError, InternalError, psycopg2.Error)):
                with engine.begin() as conn:
                    conn.execute(text("SELECT set_config('rls.tenant_id', :t, true)"), {"t": str(tid)})
                    conn.execute(text("SELECT set_config('rls.user_id', :u, true)"), {"u": str(uid)})
                    conn.execute(text(stmt))
    finally:
        engine.dispose()


def test_postgres_deletion_records_upgrades_stale_not_null_expiry_preserving_rows(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove pre-existing NOT NULL expires_at schema is repaired to nullable INDEFINITE without data loss."""
    db_url = _create_temp_db(pg_server, "dentix_t014_upgrade_null")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            _seed_clinics_and_users(conn, include_second_clinic=False)
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            preserved_exp = datetime.now(timezone.utc) + timedelta(days=400)
            conn.execute(
                text(
                    "INSERT INTO assistant_deletion_records "
                    "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                    "VALUES ('dr-existing', 1, 101, 'conv-existing', 'user_deleted', :exp)"
                ),
                {"exp": preserved_exp},
            )
            # Simulate legacy T014 pre-review schema: NOT NULL + strict > deleted_at check
            conn.execute(
                text(
                    'ALTER TABLE "assistant_deletion_records" '
                    'ALTER COLUMN "expires_at" SET NOT NULL'
                )
            )
            conn.execute(
                text(
                    'ALTER TABLE "assistant_deletion_records" '
                    'DROP CONSTRAINT IF EXISTS "ck_assistant_deletion_records_expiry_after_deleted"'
                )
            )
            conn.execute(
                text(
                    'ALTER TABLE "assistant_deletion_records" '
                    'ADD CONSTRAINT "ck_assistant_deletion_records_expiry_after_deleted" '
                    "CHECK (expires_at > deleted_at)"
                )
            )

        assert preflight_migrations.run_migration_health_check() is False
        assert preflight_migrations.run_alembic_upgrade() is True
        assert preflight_migrations.run_migration_health_check() is True

        with engine.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            # Existing row preserved untouched
            existing = conn.execute(
                text(
                    "SELECT expires_at FROM assistant_deletion_records WHERE id = 'dr-existing'"
                )
            ).scalar_one()
            assert existing is not None
            # New INDEFINITE (NULL) row succeeds
            conn.execute(
                text(
                    "INSERT INTO assistant_deletion_records "
                    "(id, tenant_id, owner_user_id, conversation_id, safe_reason, expires_at) "
                    "VALUES ('dr-after-repair', 1, 101, 'conv-after-repair', 'user_deleted', NULL)"
                )
            )
    finally:
        engine.dispose()


def test_stable_content_encryption_roundtrip_restart_rotation_and_fail_closed(
    pg_server: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Prove stable key roundtrip across restart, key rotation, fail-closed errors, and no key logging."""
    caplog.set_level(logging.DEBUG)
    key_1 = Fernet.generate_key().decode("ascii")
    key_2 = Fernet.generate_key().decode("ascii")
    key_wrong = Fernet.generate_key().decode("ascii")

    # 1. Missing ENCRYPTION_KEY must fail closed even in development (no ephemeral key!)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
    with pytest.raises(KeyNotConfiguredError):
        AssistantContentEncryption()

    monkeypatch.setenv("ENCRYPTION_KEY", "not-a-valid-fernet-key")
    with pytest.raises(InvalidKeyError):
        AssistantContentEncryption()

    # Reject direct plaintext storage payloads
    with pytest.raises(EncryptionError):
        assert_encrypted_payload("plain text message")

    # 2. Configure stable synthetic key K1 and persist encrypted message + draft in PostgreSQL
    db_url = _create_temp_db(pg_server, "dentix_t014_crypto")
    monkeypatch.setenv("DATABASE_URL", db_url)
    assert preflight_migrations.run_alembic_upgrade() is True

    monkeypatch.setenv("ENCRYPTION_KEY", key_1)
    conv_id = str(uuid.uuid4())
    msg_id = str(uuid.uuid4())
    draft_id = str(uuid.uuid4())
    secret_text = "Patient reported mild sensitivity in upper molar #14"
    secret_params = {"patient_alias": "p_1", "note": "Follow-up in 7 days"}

    engine_1 = create_engine(db_url)
    try:
        with engine_1.begin() as conn:
            _seed_clinics_and_users(conn, include_second_clinic=False)
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            s1 = Session(bind=conn)
            s1.add(
                AssistantConversation(
                    id=conv_id,
                    tenant_id=1,
                    owner_user_id=101,
                    kind="general",
                )
            )
            s1.flush()
            msg = store_assistant_message(
                s1,
                conversation_id=conv_id,
                tenant_id=1,
                author="user",
                content=secret_text,
                message_id=msg_id,
            )
            draft = store_assistant_action_draft(
                s1,
                tenant_id=1,
                owner_user_id=101,
                conversation_id=conv_id,
                tool_name="record_medical_note",
                parameters=secret_params,
                draft_id=draft_id,
            )
            s1.flush()
            assert msg.encrypted_content != secret_text
            assert secret_text not in msg.encrypted_content
            assert msg.encryption_key_id is not None
            assert "Follow-up" not in draft.encrypted_parameters
            assert draft.encryption_key_id == msg.encryption_key_id
            s1.close()
    finally:
        engine_1.dispose()

    # 3. Simulate worker/process restart with a new engine and same stable key K1
    engine_2 = create_engine(db_url)
    try:
        with engine_2.begin() as conn:
            conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
            conn.execute(text("SET LOCAL rls.user_id = '101'"))
            s2 = Session(bind=conn)
            loaded_msg = s2.get(AssistantMessage, msg_id)
            loaded_draft = s2.get(AssistantActionDraft, draft_id)
            assert loaded_msg is not None and loaded_draft is not None
            assert read_assistant_message_content(loaded_msg) == secret_text
            assert read_assistant_draft_parameters(loaded_draft) == secret_params

            # 4. Key failure must NEVER return plaintext
            monkeypatch.setenv("ENCRYPTION_KEY", key_wrong)
            with pytest.raises(DecryptionError):
                read_assistant_message_content(loaded_msg)
            with pytest.raises(DecryptionError):
                read_assistant_draft_parameters(loaded_draft)

            monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
            with pytest.raises(KeyNotConfiguredError):
                read_assistant_message_content(loaded_msg)

            # 5. Key rotation: K2 active + K1 in ENCRYPTION_PREVIOUS_KEYS
            monkeypatch.setenv("ENCRYPTION_KEY", key_2)
            monkeypatch.setenv("ENCRYPTION_PREVIOUS_KEYS", key_1)
            assert read_assistant_message_content(loaded_msg) == secret_text
            assert read_assistant_draft_parameters(loaded_draft) == secret_params

            rotator = AssistantContentEncryption()
            new_ct, new_kid = rotator.rotate(
                loaded_msg.encrypted_content, key_id=loaded_msg.encryption_key_id
            )
            assert new_kid == rotator.active_key_id
            assert new_kid != loaded_msg.encryption_key_id
            monkeypatch.delenv("ENCRYPTION_PREVIOUS_KEYS", raising=False)
            assert AssistantContentEncryption(key=key_2).decrypt(new_ct) == secret_text

            # Plaintext stored directly in column must fail closed on read
            loaded_msg.encrypted_content = "unencrypted-plaintext-leak"
            with pytest.raises(DecryptionError):
                read_assistant_message_content(loaded_msg)
            s2.close()
    finally:
        engine_2.dispose()

    # 6. Independent subprocess restart verification (same key, rotated key, wrong key, missing key)
    sub_script = """
import json, os, sys
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from backend.core.security import DecryptionError, KeyNotConfiguredError
from backend.models.assistant import AssistantActionDraft, AssistantMessage
from backend.services.assistant_storage import read_assistant_draft_parameters, read_assistant_message_content

mode = sys.argv[1]
db_url, msg_id, draft_id = sys.argv[2], sys.argv[3], sys.argv[4]
engine = create_engine(db_url)
try:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL rls.tenant_id = '1'"))
        conn.execute(text("SET LOCAL rls.user_id = '101'"))
        s = Session(bind=conn)
        msg = s.get(AssistantMessage, msg_id)
        draft = s.get(AssistantActionDraft, draft_id)
        if mode in ("same", "rotated"):
            assert read_assistant_message_content(msg) == os.environ["EXPECT_TEXT"]
            assert read_assistant_draft_parameters(draft) == json.loads(os.environ["EXPECT_PARAMS"])
        elif mode == "wrong":
            for fn, obj in ((read_assistant_message_content, msg), (read_assistant_draft_parameters, draft)):
                try:
                    fn(obj)
                    raise AssertionError("Expected DecryptionError")
                except DecryptionError:
                    pass
        elif mode == "missing":
            for fn, obj in ((read_assistant_message_content, msg), (read_assistant_draft_parameters, draft)):
                try:
                    fn(obj)
                    raise AssertionError("Expected KeyNotConfiguredError")
                except KeyNotConfiguredError:
                    pass
        s.close()
finally:
    engine.dispose()
"""
    import json

    for mode, ek, pk in (
        ("same", key_1, ""),
        ("rotated", key_2, key_1),
        ("wrong", key_wrong, ""),
        ("missing", "", ""),
    ):
        sub_env = os.environ.copy()
        sub_env["PYTHONPATH"] = str(REPO_ROOT)
        sub_env["DATABASE_URL"] = "sqlite:///:memory:"
        sub_env["EXPECT_TEXT"] = secret_text
        sub_env["EXPECT_PARAMS"] = json.dumps(secret_params)
        if ek:
            sub_env["ENCRYPTION_KEY"] = ek
        else:
            sub_env.pop("ENCRYPTION_KEY", None)
        if pk:
            sub_env["ENCRYPTION_PREVIOUS_KEYS"] = pk
        else:
            sub_env.pop("ENCRYPTION_PREVIOUS_KEYS", None)
        proc = subprocess.run(
            [sys.executable, "-c", sub_script, mode, db_url, msg_id, draft_id],
            cwd=str(REPO_ROOT),
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Subprocess {mode} failed: {proc.stderr}"
        combined_out = proc.stdout + "\n" + proc.stderr
        assert key_1 not in combined_out
        assert key_2 not in combined_out
        assert key_wrong not in combined_out
        assert secret_text not in combined_out

    # 7. Neither keys nor plaintext secrets may appear in logs
    all_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert key_1 not in all_logs
    assert key_2 not in all_logs
    assert key_wrong not in all_logs
    assert secret_text not in all_logs
