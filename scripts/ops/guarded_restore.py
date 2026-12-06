#!/usr/bin/env python3
"""Verify, decrypt, and restore a guarded backup into an empty local target."""

import argparse
import base64
import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.env_loader import load_dentix_env  # noqa: E402

load_dentix_env()

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.core.target_guard import validate_database_target
from backend.services.assistant_restore_barrier import (
    RestoreBarrierVerdict,
    SnapshotEvidence,
    apply_verdict_to_connection,
    backup_key_from_environment,
    build_gate_record,
    evaluate_infrastructure_restore_barrier,
    install_closed_restore_marker,
    mark_restore_marker_verified,
    read_restore_marker,
    replay_deletion_witness_to_connection,
    target_fingerprint,
    load_deletion_witness,
    load_recovery_window_proof,
)
from scripts.ops.guarded_backup import MAGIC

# Content-free status of the last real restore, for CLI/tests/observability.
LAST_BARRIER_VERDICT = None

# Interprocess serialization of the whole preflight -> stage -> reconcile ->
# publish boundary.  A threading.Lock only serialises callers in one Python
# process; the real boundary must also hold across separate restore processes
# and workers.  PostgreSQL advisory locks (the same mechanism already used by
# the restore transaction gate in backend/ci_tests) are authoritative for a
# PostgreSQL target; an OS flock on the target's lock file is used for SQLite.
# The lock is session-scoped in the database / kernel, not in Python memory, so
# a crash releases it and a restart cannot observe a stale "open" state.
_RESTORE_LOCK_NAMESPACE = 0x54430337  # "TC07" - fixed, distinct from app gate locks


@contextlib.contextmanager
def target_restore_lock(db_url: str, engine_name: str):
    """Serialise the guarded restore boundary across processes and workers."""
    if engine_name == "postgresql":
        engine = create_engine(_normal_engine_url(db_url), isolation_level="AUTOCOMMIT")
        params = {"ns": _RESTORE_LOCK_NAMESPACE, "operation": 0}
        try:
            with engine.connect() as connection:
                # Advisory locks are scoped to the connected database. Use a
                # fixed key so URL aliases and distinct login roles collide.
                acquired = connection.execute(
                    text("SELECT pg_try_advisory_lock(:ns, :operation)"), params
                ).scalar_one()
                if not acquired:
                    raise RuntimeError("Another restore is in progress for this target")
                try:
                    yield
                finally:
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:ns, :operation)"), params
                    )
        finally:
            engine.dispose()
        return
    if engine_name == "sqlite":
        import fcntl

        path = Path(make_url(_normal_engine_url(db_url)).database or "").resolve()
        lock_file = path.parent / (path.name + ".t037-restore.lock")
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with lock_file.open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return
    raise RuntimeError(f"Unsupported restore target engine: {engine_name}")


def _default_installation_id() -> str:
    return os.getenv("DENTIX_INSTALLATION_ID", "local-rehearsal-installation")


def calculate_sha256(filepath: Path) -> str:
    digest = hashlib.sha256()
    with filepath.open("rb") as stream:
        for block in iter(lambda: stream.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _key() -> bytes:
    encoded = os.getenv("DENTIX_BACKUP_ENCRYPTION_KEY", "")
    try:
        key = base64.urlsafe_b64decode(encoded)
    except Exception as exc:
        raise RuntimeError("A valid DENTIX_BACKUP_ENCRYPTION_KEY is required") from exc
    if len(key) != 32:
        raise RuntimeError("Backup encryption key must decode to exactly 32 bytes")
    return key


def _manifest_path(backup_file: Path, requested: Path | None) -> Path:
    return requested or backup_file.parent / (backup_file.name.removesuffix(".dump.enc") + ".manifest.json")


def _decrypt(backup_file: Path) -> bytes:
    payload = backup_file.read_bytes()
    if not payload.startswith(MAGIC) or len(payload) <= len(MAGIC) + 12:
        raise RuntimeError("Backup is not a DENTIX encrypted artifact")
    offset = len(MAGIC)
    return AESGCM(_key()).decrypt(payload[offset:offset + 12], payload[offset + 12:], MAGIC)


def _pg_env(db_url: str) -> tuple[dict[str, str], str]:
    url = make_url(db_url.replace("postgresql+asyncpg://", "postgresql://"))
    env = os.environ.copy()
    env.update({"PGHOST": url.host or "localhost", "PGPORT": str(url.port or 5432),
                "PGDATABASE": url.database or "", "PGUSER": url.username or "",
                "PGPASSWORD": url.password or ""})
    return env, url.database or ""


def _preflight_target(db_url: str, engine: str) -> None:
    """Reject a non-empty or wrong-engine target BEFORE any mutation.

    This is the first step inside the serialized preflight/restore boundary.  No
    marker, gate file or database object is written until all target checks pass,
    so a refused job leaves a previously active local target and its admission
    state completely intact.
    """
    from sqlalchemy import create_engine, text

    normalized = _normal_engine_url(db_url)
    url = make_url(normalized)
    if engine == "sqlite":
        if url.get_backend_name() != "sqlite":
            raise RuntimeError("Backup engine and restore target do not match")
        target = Path(url.database or "")
        if target.exists() and target.stat().st_size:
            raise RuntimeError("Restore target must be a new or empty SQLite database")
        return
    if engine != "postgresql" or url.get_backend_name() != "postgresql":
        raise RuntimeError("Backup engine and restore target do not match")
    engine_obj = create_engine(normalized)
    try:
        with engine_obj.connect() as connection:
            count = connection.execute(text(
                "SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='public'"
            )).scalar_one()
            if int(count or 0) != 0:
                raise RuntimeError("PostgreSQL restore target must have an empty public schema")
    finally:
        engine_obj.dispose()


def _validate_decrypted_format(
    raw: bytes,
    engine: str,
    expected_revision: str | None,
) -> None:
    """Prove the authenticated payload is a parseable database artifact."""
    if engine == "sqlite":
        try:
            script = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError("SQLite backup payload is not UTF-8 SQL") from exc
        with sqlite3.connect(":memory:") as connection:
            try:
                connection.executescript(script)
            except sqlite3.DatabaseError as exc:
                raise RuntimeError("SQLite backup payload is not restorable SQL") from exc
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError("SQLite backup failed integrity_check")
            if expected_revision and expected_revision != "unversioned":
                try:
                    restored = connection.execute(
                        "SELECT version_num FROM alembic_version"
                    ).fetchone()
                except sqlite3.DatabaseError as exc:
                    raise RuntimeError("SQLite backup is missing alembic_version") from exc
                if not restored or str(restored[0]) != expected_revision:
                    raise RuntimeError("SQLite backup schema revision mismatch")
        return

    if engine != "postgresql":
        raise RuntimeError(f"Unsupported backup database engine: {engine}")
    with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as temp:
        raw_path = Path(temp.name)
        temp.write(raw)
    raw_path.chmod(0o600)
    list_env = os.environ.copy()
    list_env.setdefault("PGHOST", "localhost")
    try:
        subprocess.run(
            ["pg_restore", "--list", str(raw_path)],
            env=list_env,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("PostgreSQL backup is not a valid pg_dump archive") from exc
    finally:
        raw_path.unlink(missing_ok=True)


def _normal_engine_url(db_url: str) -> str:
    return (
        db_url.replace("postgresql+asyncpg://", "postgresql://")
        .replace("sqlite+aiosqlite://", "sqlite://")
    )


# ---------------------------------------------------------------------------
# Atomic publication boundary.
#
# An infrastructure snapshot physically contains live assistant rows.  A plain
# pg_restore commits them BEFORE any barrier can hide them, which leaves a real
# exposure window on crash/failure/restart that no optional sidecar can close.
# Instead the snapshot is restored into an isolated, disposable stage, the
# barrier is evaluated and applied there, and only the reconciled (or fully
# stripped) stage is published into the guarded target in ONE transaction.  The
# destination therefore never holds unreconciled assistant rows, at any point,
# and a crash before publication leaves the target byte-for-byte unchanged.
# ---------------------------------------------------------------------------


def _create_staging(target_url: str, engine_name: str):
    """Create an isolated disposable stage; return (stage_url, cleanup)."""
    if engine_name == "sqlite":
        url = make_url(_normal_engine_url(target_url))
        path = Path(url.database or "")
        if not path.name:
            raise RuntimeError("SQLite restore target must be a file path")
        stage_path = path.with_name(f"{path.name}.t037-stage-{uuid.uuid4().hex[:10]}")
        stage_path.parent.mkdir(parents=True, exist_ok=True)
        stage_url = f"sqlite:///{stage_path}"

        def cleanup() -> None:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(str(stage_path) + suffix).unlink(missing_ok=True)

        return stage_url, cleanup

    if engine_name == "postgresql":
        url = make_url(_normal_engine_url(target_url))
        name = f"dentix_t037_stage_{uuid.uuid4().hex[:10]}"
        admin_url = url.set(database="postgres")
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as connection:
                connection.execute(text(f'CREATE DATABASE "{name}"'))
        finally:
            admin.dispose()
        stage_url = url.set(database=name).render_as_string(hide_password=False)

        def cleanup() -> None:
            admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
            try:
                with admin_engine.connect() as connection:
                    connection.execute(text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname=:name AND pid <> pg_backend_pid()"
                    ), {"name": name})
                    connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            finally:
                admin_engine.dispose()

        return stage_url, cleanup

    raise RuntimeError(f"Unsupported restore engine: {engine_name}")


_UNRECOGNIZED_TX_TIMEOUT = b'unrecognized configuration parameter "transaction_timeout"'


def _filter_pg17_transaction_timeout_preamble(src_path: Path, dst_path: Path) -> None:
    """Copy a pg_restore SQL stream while omitting PG 17's transaction_timeout preamble GUC."""
    in_preamble = True
    with src_path.open("rb") as src, dst_path.open("wb") as dst:
        for line in src:
            if in_preamble:
                stripped = line.strip()
                if stripped == b"SET transaction_timeout = 0;":
                    continue
                if stripped and not stripped.startswith(
                    (b"--", b"\\restrict ", b"SET ", b"SELECT pg_catalog.set_config(")
                ):
                    in_preamble = False
            dst.write(line)


def _pg_restore_single_transaction(dump_path: Path, target_url: str) -> None:
    """Atomically restore a custom-format PostgreSQL dump, handling PG17 transaction_timeout on PG14-16."""
    env, database = _pg_env(target_url)
    try:
        subprocess.run(
            [
                "pg_restore",
                "--exit-on-error",
                "--single-transaction",
                "--no-owner",
                "--no-privileges",
                f"--dbname={database}",
                str(dump_path),
            ],
            env=env,
            check=True,
            capture_output=True,
        )
        return
    except subprocess.CalledProcessError as exc:
        if _UNRECOGNIZED_TX_TIMEOUT not in (exc.stderr or b""):
            raise

    with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as raw_sql_tmp:
        sql_path = Path(raw_sql_tmp.name)
    sql_path.chmod(0o600)
    with tempfile.NamedTemporaryFile(suffix=".filtered.sql", delete=False) as filtered_tmp:
        filtered_path = Path(filtered_tmp.name)
    filtered_path.chmod(0o600)
    try:
        subprocess.run(
            ["pg_restore", "--no-owner", "--no-privileges", f"--file={sql_path}", str(dump_path)],
            env=env,
            check=True,
            capture_output=True,
        )
        _filter_pg17_transaction_timeout_preamble(sql_path, filtered_path)
        subprocess.run(
            [
                "psql",
                "--no-psqlrc",
                "--single-transaction",
                "--set=ON_ERROR_STOP=1",
                f"--dbname={database}",
                f"--file={filtered_path}",
            ],
            env=env,
            check=True,
            capture_output=True,
        )
    finally:
        sql_path.unlink(missing_ok=True)
        filtered_path.unlink(missing_ok=True)


def _restore_into_staging(raw: bytes, engine_name: str, stage_url: str) -> None:
    """Restore the verified artifact into the disposable stage only."""
    if engine_name == "sqlite":
        path = Path(make_url(_normal_engine_url(stage_url)).database or "")
        with sqlite3.connect(path) as connection:
            connection.executescript(raw.decode("utf-8"))
        return
    if engine_name != "postgresql":
        raise RuntimeError(f"Unsupported restore engine: {engine_name}")
    with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as temp:
        raw_path = Path(temp.name)
        temp.write(raw)
    raw_path.chmod(0o600)
    try:
        _pg_restore_single_transaction(raw_path, stage_url)
    finally:
        raw_path.unlink(missing_ok=True)


def _reconcile_staging(
    *,
    stage_url: str,
    manifest: dict,
    deletion_witness,
    recovery_window,
    target_fingerprint_value: str,
    installation_id: str,
    restore_attempt_id: str,
) -> RestoreBarrierVerdict | None:
    """Evaluate/apply the barrier in ONE transaction inside the isolated stage.

    The CLOSED marker is recorded for the real target identity here, but it is
    only a gate-state transport: the data-safety property comes from publishing
    only this reconciled stage.  Any failure rolls the stage transaction back and
    prevents publication entirely.
    """
    from sqlalchemy import inspect

    engine = create_engine(_normal_engine_url(stage_url))
    try:
        with engine.begin() as connection:
            inspector = inspect(connection)
            if not inspector.has_table("assistant_conversations"):
                print("[ASSISTANT-GATE] NOT_APPLICABLE (snapshot has no assistant state)")
                return None
            else:
                conversations = [
                    dict(row)
                    for row in connection.execute(text(
                        "SELECT id, tenant_id, owner_user_id, deleted_at, expires_at "
                        "FROM assistant_conversations"
                    )).mappings().all()
                ]
                tombstones = []
                if inspector.has_table("assistant_deletion_records"):
                    tombstones = [
                        dict(row)
                        for row in connection.execute(text(
                            "SELECT tenant_id, owner_user_id, conversation_id "
                            "FROM assistant_deletion_records"
                        )).mappings().all()
                    ]
                verdict = evaluate_infrastructure_restore_barrier(
                    snapshot=SnapshotEvidence.from_manifest(manifest),
                    witness=deletion_witness,
                    recovery_window=recovery_window,
                    conversations=conversations,
                    tombstones=tombstones,
                    expected_installation_id=installation_id,
                    expected_target_fingerprint=target_fingerprint_value,
                )
                apply_verdict_to_connection(connection, verdict, conversations=conversations)
                if verdict.status == "VERIFIED":
                    replay_deletion_witness_to_connection(connection, deletion_witness)

            # Always publish with a CLOSED transport marker.  A verified verdict
            # only flips it after the signed gate record exists (see
            # _apply_restore_barrier), so a crash can never publish an OPEN
            # marker without its authenticated evidence.
            install_closed_restore_marker(
                connection, target=target_fingerprint_value,
                snapshot_sha256=str(manifest.get("sha256", "")).lower(),
                installation_id=installation_id, restore_attempt_id=restore_attempt_id,
            )
        return verdict
    finally:
        engine.dispose()


def _publish_reconciled(stage_url: str, target_url: str, engine_name: str) -> None:
    """Publish the already-reconciled stage into the guarded target atomically."""
    if engine_name == "sqlite":
        stage_path = Path(make_url(_normal_engine_url(stage_url)).database or "")
        target_path = Path(make_url(_normal_engine_url(target_url)).database or "")
        with sqlite3.connect(stage_path) as source:
            script = "\n".join(source.iterdump())
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(target_path) as destination:
            # iterdump already emits BEGIN TRANSACTION / COMMIT; a failure
            # leaves the fresh target with no committed assistant rows.
            destination.executescript(script)
        return
    if engine_name != "postgresql":
        raise RuntimeError(f"Unsupported restore engine: {engine_name}")
    with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as temp:
        dump_path = Path(temp.name)
    dump_path.chmod(0o600)
    try:
        subprocess.run(
            ["pg_dump", "--format=custom", "--no-owner", "--no-privileges",
             f"--file={dump_path}"],
            env=_pg_env(stage_url)[0], check=True, capture_output=True,
        )
        # --single-transaction makes publication all-or-nothing on the target:
        # an interruption rolls back to the pre-restore (empty) state.
        _pg_restore_single_transaction(dump_path, target_url)
    finally:
        dump_path.unlink(missing_ok=True)


def install_pre_restore_guard(
    db_url: str, manifest: dict, *, installation_id: str = "",
    restore_attempt_id: str = "",
) -> None:
    """Install the durable CLOSED, target-bound marker BEFORE any restore write.

    One representation is used for every supported engine: the external,
    target-keyed sidecar in ``assistant_restore_barrier``.  It survives both a
    pg_restore and a SQLite file rewrite, is never captured by a whole-database
    backup, and is exactly what runtime admission reads back.  No database
    object (schema, table, row) is created or mutated here.
    """
    from sqlalchemy import create_engine

    engine = create_engine(_normal_engine_url(db_url))
    try:
        with engine.connect() as connection:
            target = target_fingerprint(connection)
            install_closed_restore_marker(
                connection, target=target,
                snapshot_sha256=str(manifest.get("sha256", "")).lower(),
                installation_id=installation_id, restore_attempt_id=restore_attempt_id,
            )
    finally:
        engine.dispose()


# Backwards-compatible alias used by the independent R2 boundary module.
_install_pre_restore_guard = install_pre_restore_guard


def _write_gate_record(
    backup_file: Path, manifest: dict, target: str, verdict: RestoreBarrierVerdict, *,
    installation_id: str = "", restore_attempt_id: str = "",
) -> None:
    """Write the signed, content-free gate record bound to the exact attempt."""
    key = backup_key_from_environment()
    if key is None:
        return
    record = build_gate_record(
        snapshot=SnapshotEvidence.from_manifest(manifest),
        verdict=verdict,
        raw_key=key,
        target_fingerprint=target,
        installation_id=installation_id,
        restore_attempt_id=restore_attempt_id,
    )
    record_id = hashlib.sha256(f"{target}:{restore_attempt_id}".encode()).hexdigest()
    record_path = backup_file.parent / (
        f"{backup_file.name.removesuffix('.dump.enc')}.{record_id}.assistant-gate.json"
    )
    record_temp = record_path.with_suffix(record_path.suffix + ".tmp")
    record_temp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    record_temp.replace(record_path)


def _apply_restore_barrier(
    *,
    db_url: str,
    manifest: dict,
    backup_file: Path,
    verdict: RestoreBarrierVerdict,
    installation_id: str = "",
    restore_attempt_id: str = "",
) -> None:
    """Finalise the gate on the *published* target (never on a dry run).

    By the time this runs the destination already contains only reconciled (or
    fully stripped) assistant state, published atomically from the disposable
    stage.  The CLOSED transport marker was recorded inside that stage so it
    travelled with the data.  This step verifies the marker belongs to this
    exact target attempt, writes the signed, content-free gate record, and only
    then flips the marker to VERIFIED when the verdict was VERIFIED.  A crash or
    fault here therefore cannot publish an OPEN marker without its evidence.
    """
    engine = create_engine(_normal_engine_url(db_url))
    target = ""
    try:
        with engine.connect() as connection:
            target = target_fingerprint(connection)
            marker = read_restore_marker(connection)
            if marker is None or str(marker.get("status")) != "CLOSED":
                raise RuntimeError("restore visibility marker is not CLOSED for this target")
            if not marker.get("target_fingerprint") or marker["target_fingerprint"] != target:
                raise RuntimeError("restore visibility marker is not bound to this target")
            if str(marker.get("snapshot_sha256", "")).lower() != str(
                manifest.get("sha256", "")
            ).lower():
                raise RuntimeError("restore visibility marker is not bound to this artifact")
            if installation_id and str(marker.get("installation_id", "")) != installation_id:
                raise RuntimeError("restore visibility marker installation mismatch")
            if restore_attempt_id and str(marker.get("restore_attempt_id", "")) != restore_attempt_id:
                raise RuntimeError("restore visibility marker attempt mismatch")
        # Signed record first; a crash before the flip leaves the marker CLOSED.
        _write_gate_record(
            backup_file, manifest, target, verdict,
            installation_id=installation_id, restore_attempt_id=restore_attempt_id,
        )
        if verdict.status == "VERIFIED":
            with engine.begin() as connection:
                mark_restore_marker_verified(
                    connection, target=target,
                    snapshot_sha256=str(manifest.get("sha256", "")).lower(),
                    installation_id=installation_id, restore_attempt_id=restore_attempt_id,
                )
        print(f"[ASSISTANT-GATE] {verdict.status} {verdict.reason_code}")
    finally:
        engine.dispose()


def verify_and_restore(backup_file: Path, manifest_file: Path | None = None,
                       dry_run: bool = True, database_url: str | None = None,
                       *, deletion_witness=None, recovery_window=None) -> bool:
    global LAST_BARRIER_VERDICT
    try:
        manifest_path = _manifest_path(backup_file, manifest_file)
        if not backup_file.is_file() or not manifest_path.is_file():
            raise RuntimeError("Backup or integrity manifest is missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        actual_sha256 = calculate_sha256(backup_file).lower()
        if manifest.get("sha256", "").lower() != actual_sha256:
            raise RuntimeError("Backup checksum mismatch")
        if manifest.get("format_version") not in {"2.0", "2.1"} or not manifest.get("encrypted"):
            raise RuntimeError("Unsupported or unencrypted backup artifact")
        if manifest.get("format_version") == "2.1":
            artifacts = manifest.get("artifacts")
            if not isinstance(artifacts, list) or len(artifacts) != 1:
                raise RuntimeError("Backup manifest must describe exactly one database artifact")
            artifact = artifacts[0]
            if (
                artifact.get("kind") != "database"
                or artifact.get("name") != backup_file.name
                or int(artifact.get("size_bytes", -1)) != backup_file.stat().st_size
                or str(artifact.get("sha256", "")).lower() != actual_sha256
            ):
                raise RuntimeError("Backup artifact metadata mismatch")
        raw = _decrypt(backup_file)
        if not raw:
            raise RuntimeError("Decrypted backup is empty")
        _validate_decrypted_format(
            raw,
            str(manifest.get("database_engine", "")),
            manifest.get("schema_revision"),
        )
        if dry_run:
            print("[PASS] Checksum, authenticated decryption, format, and schema succeeded")
            return True
        db_url = _normal_engine_url(database_url or os.getenv("DATABASE_URL", ""))
        validate_database_target(db_url, is_destructive=True)
        engine_name = str(manifest.get("database_engine", ""))
        # Refuse an incompatible/non-empty target *before any mutation or lock*.
        _preflight_target(db_url, engine_name)
        installation_id = _default_installation_id()
        restore_attempt_id = secrets.token_hex(16)

        # The whole preflight -> stage -> reconcile -> publish boundary is
        # serialised by a session/kernel lock held on the real target, so two
        # separate restore processes cannot both cross the empty-target gate.
        with target_restore_lock(db_url, engine_name):
            # Re-check inside the lock: another process may have published while
            # this one waited.  A losing attempt leaves the prior target intact.
            _preflight_target(db_url, engine_name)
            engine = create_engine(db_url)
            try:
                with engine.connect() as connection:
                    actual_target = target_fingerprint(connection)
            finally:
                engine.dispose()

            stage_url, cleanup = _create_staging(db_url, engine_name)
            try:
                _restore_into_staging(raw, engine_name, stage_url)
                verdict = _reconcile_staging(
                    stage_url=stage_url, manifest=manifest,
                    deletion_witness=deletion_witness, recovery_window=recovery_window,
                    target_fingerprint_value=actual_target,
                    installation_id=installation_id, restore_attempt_id=restore_attempt_id,
                )
                # Publication is a single all-or-nothing transaction: the target
                # never holds unreconciled assistant rows, even on interruption.
                _publish_reconciled(stage_url, db_url, engine_name)
            finally:
                cleanup()

            # Finalise the signed gate record / VERIFIED flip only after the
            # reconciled data is safely published to the destination.
            if verdict is not None:
                _apply_restore_barrier(
                    db_url=db_url,
                    manifest=manifest,
                    backup_file=backup_file,
                    verdict=verdict,
                    installation_id=installation_id,
                    restore_attempt_id=restore_attempt_id,
                )
            # Observability only. The operation's local verdict controls its
            # marker and signed record even if other targets restore concurrently.
            LAST_BARRIER_VERDICT = verdict
        print("[OK] Restore completed into guarded empty target")
        return True
    except Exception as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Guarded encrypted database restore")
    parser.add_argument("backup_file", type=Path)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--confirm-destructive-restore", action="store_true")
    parser.add_argument(
        "--deletion-witness", type=Path, default=None,
        help="Authenticated external deletion-witness JSON (required to activate old assistant state)",
    )
    parser.add_argument(
        "--recovery-window-proof", type=Path, default=None,
        help="Operator-supplied JSON proving infra-backup horizon and ops margin bounds",
    )
    args = parser.parse_args()
    witness = None
    window = None
    key = backup_key_from_environment()
    if args.deletion_witness is not None and key is not None:
        try:
            witness = load_deletion_witness(
                json.loads(args.deletion_witness.read_text(encoding="utf-8")), key
            )
        except (OSError, ValueError):
            witness = None  # fail closed
    if args.recovery_window_proof is not None:
        try:
            window = load_recovery_window_proof(
                json.loads(args.recovery_window_proof.read_text(encoding="utf-8")), key
            )
        except (OSError, ValueError):
            window = None  # fail closed
    success = verify_and_restore(
        args.backup_file, args.manifest,
        dry_run=not args.confirm_destructive_restore,
        database_url=None,
        deletion_witness=witness,
        recovery_window=window,
    )
    raise SystemExit(0 if success else 1)


if __name__ == "__main__":
    main()
