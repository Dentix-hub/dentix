"""Local PostgreSQL cluster initialization, durability settings, and dual-role provisioning."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

from sqlalchemy import text

from backend.local.pg_tools import resolve_pg_bin


LOCAL_PG_CONF_BLOCK = """
# --- DENTIX Local Edition Durability & Network Config ---
listen_addresses = '127.0.0.1'
port = {port}
fsync = on
synchronous_commit = on
full_page_writes = on
checkpoint_timeout = 5min
max_wal_size = 512MB
log_destination = 'stderr'
logging_collector = on
"""


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _quote_literal(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def configure_postgresql_conf(pgdata: Path, *, port: int = 54329) -> Path:
    """Append DENTIX crash-safety durability settings and loopback binding to postgresql.conf."""
    conf_path = pgdata / "postgresql.conf"
    if not conf_path.is_file():
        raise FileNotFoundError(f"postgresql.conf not found at {conf_path}")
    existing = conf_path.read_text(encoding="utf-8")
    marker = "# --- DENTIX Local Edition Durability & Network Config ---"
    if marker in existing:
        return conf_path
    updated = existing.rstrip() + "\n" + LOCAL_PG_CONF_BLOCK.format(port=int(port)).lstrip("\n")
    conf_path.write_text(updated, encoding="utf-8")

    hba_path = pgdata / "pg_hba.conf"
    if hba_path.is_file():
        hba = hba_path.read_text(encoding="utf-8")
        if "127.0.0.1/32" not in hba:
            hba += "\nhost    all    all    127.0.0.1/32    scram-sha-256\n"
            hba_path.write_text(hba, encoding="utf-8")
    return conf_path


def build_role_and_db_statements(
    *,
    db_name: str = "dentix_local",
    app_role: str = "dentix_app",
    app_password: str,
    system_role: str = "dentix_system",
    system_password: str,
) -> tuple[list[str], list[str]]:
    """Return cluster-level and database-level SQL statements creating non-superuser dual roles."""
    q_db = _quote_ident(db_name)
    q_app = _quote_ident(app_role)
    q_sys = _quote_ident(system_role)

    cluster_sql = [
        (
            f"CREATE ROLE {q_app} WITH LOGIN PASSWORD {_quote_literal(app_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;"
        ),
        (
            f"CREATE ROLE {q_sys} WITH LOGIN PASSWORD {_quote_literal(system_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION BYPASSRLS;"
        ),
        f"CREATE DATABASE {q_db} OWNER {q_sys} ENCODING 'UTF8';",
    ]
    db_sql = [
        "REVOKE ALL ON SCHEMA public FROM PUBLIC;",
        f"ALTER SCHEMA public OWNER TO {q_sys};",
        f"GRANT USAGE, CREATE ON SCHEMA public TO {q_sys};",
        f"GRANT CONNECT ON DATABASE {q_db} TO {q_app};",
        f"GRANT USAGE ON SCHEMA public TO {q_app};",
        (
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_sys} IN SCHEMA public "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {q_app};"
        ),
        (
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {q_sys} IN SCHEMA public "
            f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {q_app};"
        ),
    ]
    return cluster_sql, db_sql


def apply_role_and_db_sql(
    admin_conn,
    db_conn_factory,
    *,
    db_name: str = "dentix_local",
    app_role: str = "dentix_app",
    app_password: str,
    system_role: str = "dentix_system",
    system_password: str,
) -> None:
    """Execute role, database, and schema grants on an existing PostgreSQL cluster."""
    cluster_sql, db_sql = build_role_and_db_statements(
        db_name=db_name,
        app_role=app_role,
        app_password=app_password,
        system_role=system_role,
        system_password=system_password,
    )
    for stmt in cluster_sql:
        admin_conn.execute(text(stmt))

    with db_conn_factory(db_name) as db_conn:
        for stmt in db_sql:
            db_conn.execute(text(stmt))


def init_pgdata_cluster(
    pgdata: Path,
    *,
    port: int = 54329,
    superuser: str = "postgres",
    pwfile: Path | None = None,
) -> Path:
    """Initialize PostgreSQL cluster with data checksums enabled."""
    pgdata = Path(pgdata).expanduser().resolve()
    if (pgdata / "PG_VERSION").is_file():
        return configure_postgresql_conf(pgdata, port=port)

    pgdata.parent.mkdir(parents=True, exist_ok=True)
    initdb = resolve_pg_bin("initdb")
    cmd = [
        initdb,
        "--data-checksums",
        "--encoding=UTF8",
        f"--username={superuser}",
        "-D",
        str(pgdata),
    ]
    if pwfile is not None:
        cmd.extend([f"--pwfile={pwfile}", "--auth-host=scram-sha-256"])
    else:
        cmd.extend(["--auth-local=trust", "--auth-host=scram-sha-256"])

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"initdb failed: {proc.stderr.strip()}")
    return configure_postgresql_conf(pgdata, port=port)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize Local Edition PostgreSQL cluster")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("initdb", help="Run initdb --data-checksums and configure postgresql.conf")
    p_init.add_argument("--pgdata", required=True)
    p_init.add_argument("--port", type=int, default=54329)
    p_init.add_argument("--pwfile", help="Path to file containing bootstrap superuser password")

    p_roles = sub.add_parser("provision-roles", help="Create dentix_app / dentix_system and dentix_local")
    p_roles.add_argument("--port", type=int, default=54329)
    p_roles.add_argument("--db-name", default="dentix_local")
    p_roles.add_argument("--app-password", required=True)
    p_roles.add_argument("--system-password", required=True)
    p_roles.add_argument("--superuser", default="postgres")
    p_roles.add_argument("--superuser-password", help="Bootstrap superuser password (or PGPASSWORD env)")
    p_roles.add_argument("--wait-seconds", type=int, default=30)

    args = parser.parse_args(argv)
    if args.cmd == "initdb":
        conf = init_pgdata_cluster(
            Path(args.pgdata),
            port=args.port,
            pwfile=Path(args.pwfile) if args.pwfile else None,
        )
        print(f"Initialized pgdata with data checksums: {conf}")
        return 0

    if args.cmd == "provision-roles":
        pg_isready = resolve_pg_bin("pg_isready")
        deadline = time.monotonic() + max(args.wait_seconds, 1)
        while True:
            probe = subprocess.run(
                [pg_isready, "-h", "127.0.0.1", "-p", str(args.port)],
                capture_output=True,
                text=True,
            )
            if probe.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"PostgreSQL on 127.0.0.1:{args.port} not ready after {args.wait_seconds}s: {probe.stderr.strip()}"
                )
            time.sleep(1.0)

        psql = resolve_pg_bin("psql")
        cluster_sql, db_sql = build_role_and_db_statements(
            db_name=args.db_name,
            app_password=args.app_password,
            system_password=args.system_password,
        )
        env = os.environ.copy()
        env["PGHOST"] = "127.0.0.1"
        env["PGPORT"] = str(args.port)
        env["PGUSER"] = args.superuser
        if args.superuser_password:
            env["PGPASSWORD"] = args.superuser_password
        for stmt in cluster_sql:
            subprocess.run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", stmt], env=env, check=True)
        for stmt in db_sql:
            subprocess.run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", args.db_name, "-c", stmt], env=env, check=True)
        print(f"Provisioned local database {args.db_name} with isolated dual roles.")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
