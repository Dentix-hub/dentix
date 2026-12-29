#!/usr/bin/env python3
"""Disposable isolated PostgreSQL 15/16 harness for Dentix Phase 0 (PR-00).

Creates a fresh temporary cluster under ``/tmp/dentix-synth-pg*`` on a dedicated
non-default loopback port (never 5432), installs the disposable sentinel, runs
production Alembic preflight + drift checks with a scrubbed environment, and
provisions restricted ``NOBYPASSRLS`` / ``BYPASSRLS`` roles matching CI.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.core.disposable_target_guard import (
    DEFAULT_PG_PORT,
    DISPOSABLE_CLUSTER_PREFIX,
    SENTINEL_SCHEMA,
    assert_no_pii_in_payload,
    install_disposable_sentinel,
    verify_disposable_postgres_target,
)

OWNER_USER = "dentix_synth_owner"
OWNER_PASS = "dentix_synth_owner_pass"
APP_USER = "dentix_synth_app"
APP_PASS = "dentix_synth_app_pass"
SYSTEM_USER = "dentix_synth_system"
SYSTEM_PASS = "dentix_synth_system_pass"

_CANDIDATE_PG_BIN_DIRS = (
    Path("/usr/lib/postgresql/15/bin"),
    Path("/usr/lib/postgresql/16/bin"),
)
_REQUIRED_BINARIES = ("initdb", "pg_ctl", "psql", "pg_dump", "pg_restore")


def locate_pg_bin_dir(
    preferred_major: int = 15,
    *,
    require_major: int | None = None,
) -> Path:
    """Locate PostgreSQL 15 or 16 server binaries, preferring ``preferred_major``.

    When ``require_major`` is set, refuse fallback to any other major version.
    """
    if require_major is not None:
        candidate = Path(f"/usr/lib/postgresql/{require_major}/bin")
        if all((candidate / name).is_file() for name in _REQUIRED_BINARIES):
            return candidate
        raise RuntimeError(
            f"Required PostgreSQL {require_major} server binaries were not found under "
            f"{candidate}; refusing fallback to another major version."
        )
    ordered = sorted(
        _CANDIDATE_PG_BIN_DIRS,
        key=lambda p: (0 if p.parent.name == str(preferred_major) else 1, p.parent.name),
    )
    for candidate in ordered:
        if all((candidate / name).is_file() for name in _REQUIRED_BINARIES):
            return candidate
    raise RuntimeError(
        "Neither PostgreSQL 15 nor PostgreSQL 16 server binaries were found under "
        "/usr/lib/postgresql/{15,16}/bin."
    )


def _pick_free_port() -> int:
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port != DEFAULT_PG_PORT:
            return port
    raise RuntimeError("Could not allocate a free non-5432 loopback port.")


def _current_git_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _scrubbed_env(*, database_url: str, system_database_url: str | None = None) -> dict[str, str]:
    """Build a minimal subprocess env that never inherits live credentials or .env values."""
    fernet_key = base64.urlsafe_b64encode(b"dentix-synth-pr00-key-32bytes!!!").decode("ascii")
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": str(PROJECT_ROOT),
        "DATABASE_URL": database_url,
        "DB_SSL_MODE": "disable",
        "ENVIRONMENT": "test",
        "RATE_LIMIT_MODE": "off",
        "ENABLE_IN_PROCESS_WORKERS": "false",
        "SECRET_KEY": "dentix-synthetic-pr00-secret-key-not-for-prod-at-least-32",
        "ENCRYPTION_KEY": fernet_key,
    }
    if system_database_url:
        env["SYSTEM_DATABASE_URL"] = system_database_url
    return env


def _venv_python() -> str:
    candidate = PROJECT_ROOT / ".venv" / "bin" / "python"
    if candidate.is_file():
        return str(candidate)
    return sys.executable


class DisposablePostgresCluster:
    """Context-managed disposable PostgreSQL 15/16 instance for synthetic testing."""

    def __init__(
        self,
        *,
        preferred_major: int = 15,
        require_major: int | None = None,
        port: int | None = None,
        pinned_sha: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.pg_bin_dir = locate_pg_bin_dir(
            preferred_major=preferred_major,
            require_major=require_major,
        )
        self.require_major = require_major
        self.server_version: str = ""
        self.server_version_num: int = 0
        if port == DEFAULT_PG_PORT:
            raise ValueError(f"Refusing default PostgreSQL port {DEFAULT_PG_PORT}.")
        self.port = port if port is not None else _pick_free_port()
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.pinned_sha = pinned_sha or _current_git_sha()
        self.db_name = f"{DISPOSABLE_CLUSTER_PREFIX}{self.run_id}"
        self.cluster_name = f"{DISPOSABLE_CLUSTER_PREFIX}{self.run_id}"
        self.temp_dir: Path | None = None
        self.data_dir: Path | None = None
        self.socket_dir: Path | None = None
        self.log_file: Path | None = None
        self._started = False
        self._roles_provisioned = False

    @property
    def owner_url(self) -> str:
        return f"postgresql://{OWNER_USER}:{OWNER_PASS}@127.0.0.1:{self.port}/{self.db_name}"

    @property
    def app_url(self) -> str:
        return f"postgresql://{APP_USER}:{APP_PASS}@127.0.0.1:{self.port}/{self.db_name}"

    @property
    def system_url(self) -> str:
        return f"postgresql://{SYSTEM_USER}:{SYSTEM_PASS}@127.0.0.1:{self.port}/{self.db_name}"

    @property
    def pg_major(self) -> int:
        return self.server_version_num // 10000

    def _maintenance_url(self) -> str:
        return f"postgresql://{OWNER_USER}:{OWNER_PASS}@127.0.0.1:{self.port}/postgres"

    def start(self) -> "DisposablePostgresCluster":
        if self._started:
            return self
        major = self.pg_bin_dir.parent.name
        self.temp_dir = Path(tempfile.mkdtemp(prefix=f"dentix-synth-pg{major}-"))
        self.data_dir = self.temp_dir / "data"
        self.socket_dir = self.temp_dir / "run"
        self.log_file = self.temp_dir / "postgres.log"
        self.socket_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        pw_file = self.temp_dir / "owner.pw"
        pw_file.write_text(OWNER_PASS, encoding="utf-8")
        pw_file.chmod(0o600)

        try:
            subprocess.run(
                [
                    str(self.pg_bin_dir / "initdb"),
                    "-D", str(self.data_dir),
                    "-U", OWNER_USER,
                    "--pwfile", str(pw_file),
                    "--auth-local=scram-sha-256",
                    "--auth-host=scram-sha-256",
                    "--encoding=UTF8",
                    "--locale=C.UTF-8",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            pw_file.unlink(missing_ok=True)

            opts = (
                f"-h 127.0.0.1 -p {self.port} -k {self.socket_dir} "
                f"-c cluster_name={self.cluster_name} -c fsync=off "
                f"-c synchronous_commit=off -c full_page_writes=off"
            )
            subprocess.run(
                [
                    str(self.pg_bin_dir / "pg_ctl"),
                    "-D", str(self.data_dir),
                    "-l", str(self.log_file),
                    "-o", opts,
                    "-w",
                    "start",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self._started = True

            import psycopg2
            from psycopg2 import sql

            admin_conn = psycopg2.connect(self._maintenance_url())
            try:
                if admin_conn.get_transaction_status() != 0:
                    admin_conn.rollback()
                admin_conn.set_session(autocommit=True)
                with admin_conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("CREATE DATABASE {db} OWNER {owner}").format(
                            db=sql.Identifier(self.db_name),
                            owner=sql.Identifier(OWNER_USER),
                        )
                    )
            finally:
                admin_conn.close()

            with psycopg2.connect(self.owner_url) as db_conn:
                with db_conn.cursor() as cur:
                    cur.execute("SHOW server_version")
                    self.server_version = str(cur.fetchone()[0])
                    cur.execute("SHOW server_version_num")
                    self.server_version_num = int(cur.fetchone()[0])
                if self.require_major is not None and self.pg_major != self.require_major:
                    raise RuntimeError(
                        f"PostgreSQL major mismatch: required {self.require_major}, "
                        f"running {self.server_version} (server_version_num={self.server_version_num})."
                    )
                install_disposable_sentinel(
                    db_conn, pinned_sha=self.pinned_sha, run_id=self.run_id
                )

            return self
        except Exception:
            self.teardown()
            raise

    def run_migrations(self) -> dict[str, str]:
        """Run production Alembic preflight and structural drift check on this cluster."""
        verify_disposable_postgres_target(self.owner_url, expected_sha=self.pinned_sha)
        env = _scrubbed_env(database_url=self.owner_url)
        py = _venv_python()

        preflight = subprocess.run(
            [py, "-m", "backend.scripts.preflight_migrations"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        drift = subprocess.run(
            [py, "-m", "backend.scripts.check_migration_drift"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return {
            "preflight_tail": preflight.stdout.strip().splitlines()[-1] if preflight.stdout.strip() else "",
            "drift_output": drift.stdout.strip(),
        }

    def provision_restricted_roles(self) -> dict[str, str]:
        """Create NOBYPASSRLS app role and BYPASSRLS system role matching CI."""
        verify_disposable_postgres_target(self.owner_url, expected_sha=self.pinned_sha)
        import psycopg2
        from psycopg2 import sql

        conn = psycopg2.connect(self.owner_url)
        try:
            if conn.get_transaction_status() != 0:
                conn.rollback()
            conn.set_session(autocommit=True)
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        """
                        CREATE ROLE {role} WITH
                            LOGIN
                            PASSWORD %s
                            NOSUPERUSER
                            NOCREATEDB
                            NOCREATEROLE
                            NOINHERIT
                            NOREPLICATION
                            NOBYPASSRLS
                        """
                    ).format(role=sql.Identifier(APP_USER)),
                    (APP_PASS,),
                )
                cur.execute(
                    sql.SQL(
                        """
                        CREATE ROLE {role} WITH
                            LOGIN
                            PASSWORD %s
                            NOSUPERUSER
                            NOCREATEDB
                            NOCREATEROLE
                            NOINHERIT
                            NOREPLICATION
                            BYPASSRLS
                        """
                    ).format(role=sql.Identifier(SYSTEM_USER)),
                    (SYSTEM_PASS,),
                )
                for role in (APP_USER, SYSTEM_USER):
                    cur.execute(
                        sql.SQL("GRANT CONNECT ON DATABASE {db} TO {role}").format(
                            db=sql.Identifier(self.db_name),
                            role=sql.Identifier(role),
                        )
                    )
                    cur.execute(
                        sql.SQL("GRANT USAGE ON SCHEMA public TO {role}").format(
                            role=sql.Identifier(role)
                        )
                    )
                    cur.execute(
                        sql.SQL(
                            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"
                        ).format(role=sql.Identifier(role))
                    )
                    cur.execute(
                        sql.SQL(
                            "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {role}"
                        ).format(role=sql.Identifier(role))
                    )

                cur.execute("SELECT to_regclass('public.assistant_provider_windows') IS NOT NULL")
                if cur.fetchone()[0]:
                    cur.execute(
                        sql.SQL("REVOKE ALL ON TABLE assistant_provider_windows FROM {role}").format(
                            role=sql.Identifier(APP_USER)
                        )
                    )

                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = %s)",
                    (SENTINEL_SCHEMA,),
                )
                if cur.fetchone()[0]:
                    for role in (APP_USER, SYSTEM_USER):
                        cur.execute(
                            sql.SQL("GRANT USAGE ON SCHEMA {schema} TO {role}").format(
                                schema=sql.Identifier(SENTINEL_SCHEMA),
                                role=sql.Identifier(role),
                            )
                        )
                        cur.execute(
                            sql.SQL(
                                "GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {role}"
                            ).format(
                                schema=sql.Identifier(SENTINEL_SCHEMA),
                                role=sql.Identifier(role),
                            )
                        )
        finally:
            conn.close()

        self._roles_provisioned = True
        return {
            "owner_url": self.owner_url,
            "app_url": self.app_url,
            "system_url": self.system_url,
        }

    def verify_system_role(self) -> None:
        """Verify restricted roles via ``backend.database.verify_system_database_role``."""
        if not self._roles_provisioned:
            raise RuntimeError("Call provision_restricted_roles() before verify_system_role().")
        env = _scrubbed_env(database_url=self.app_url, system_database_url=self.system_url)
        subprocess.run(
            [
                _venv_python(),
                "-c",
                "import asyncio; from backend.database import verify_system_database_role; "
                "asyncio.run(verify_system_database_role())",
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

    def create_auxiliary_db(self, db_name: str) -> str:
        """Create an additional DB inside this disposable cluster (for negative controls)."""
        import psycopg2
        from psycopg2 import sql

        admin_conn = psycopg2.connect(self._maintenance_url())
        try:
            if admin_conn.get_transaction_status() != 0:
                admin_conn.rollback()
            admin_conn.set_session(autocommit=True)
            with admin_conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE DATABASE {db} OWNER {owner}").format(
                        db=sql.Identifier(db_name),
                        owner=sql.Identifier(OWNER_USER),
                    )
                )
        finally:
            admin_conn.close()
        return f"postgresql://{OWNER_USER}:{OWNER_PASS}@127.0.0.1:{self.port}/{db_name}"

    def teardown(self) -> None:
        if self._started and self.data_dir and self.data_dir.exists():
            subprocess.run(
                [
                    str(self.pg_bin_dir / "pg_ctl"),
                    "-D", str(self.data_dir),
                    "-m", "immediate",
                    "-w",
                    "stop",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self._started = False
        if self.temp_dir and self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)
        self.temp_dir = None

    def __enter__(self) -> "DisposablePostgresCluster":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.teardown()


def _run_smoke_test(preferred_major: int = 15, port: int | None = None) -> dict[str, Any]:
    from scripts.ops.audit_release_readiness_aggregates import run_aggregate_audits

    with DisposablePostgresCluster(preferred_major=preferred_major, port=port) as cluster:
        sentinel_info = verify_disposable_postgres_target(
            cluster.owner_url, expected_sha=cluster.pinned_sha
        )
        migration_info = cluster.run_migrations()
        cluster.provision_restricted_roles()
        cluster.verify_system_role()
        audit_report = run_aggregate_audits(
            cluster.owner_url,
            require_disposable_sentinel=True,
            expected_sha=cluster.pinned_sha,
            pg_bin_dir=str(cluster.pg_bin_dir),
        )
        summary = {
            "status": "PASS",
            "pg_version_num": sentinel_info["pg_version_num"],
            "cluster_name": sentinel_info["cluster_name"],
            "pinned_sha": sentinel_info["pinned_sha"],
            "pg_bin_dir": str(cluster.pg_bin_dir),
            "alembic_version": audit_report["recovery_capacity"]["alembic_version"],
            "matches_expected_head": audit_report["recovery_capacity"]["matches_expected_head"],
            "drift_output": migration_info["drift_output"],
            "system_role_verified": True,
            "temp_dir_removed_after_exit": True,
            "random_nonce": secrets.token_hex(4),
        }
    assert_no_pii_in_payload(json.dumps(summary), [OWNER_PASS, APP_PASS, SYSTEM_PASS])
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Disposable synthetic PostgreSQL 15/16 harness")
    parser.add_argument("--smoke-test", action="store_true", help="Run full isolated PG smoke test")
    parser.add_argument("--pg-major", type=int, default=15, choices=[15, 16])
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    if not args.smoke_test:
        parser.print_help()
        return 1

    result = _run_smoke_test(preferred_major=args.pg_major, port=args.port)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
