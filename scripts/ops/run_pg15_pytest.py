#!/usr/bin/env python3
"""Self-contained disposable PostgreSQL 15 pytest runner for Phase 0.1 verification.

Provisions a fresh ``DisposablePostgresCluster(preferred_major=15, require_major=15)``,
runs production Alembic migrations + drift checks, provisions restricted
``NOBYPASSRLS`` / ``BYPASSRLS`` roles, sets a scrubbed synthetic environment,
and invokes ``pytest`` (optionally in reverse item collection order via ``--reverse``).

Never reads persistent DB settings or ``.env`` credentials. Always tears down
the disposable cluster and any temporary reverse-order plugin directory.
"""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

_REVERSE_PLUGIN_SOURCE = """\
def pytest_collection_modifyitems(session, config, items):
    items[:] = list(reversed(items))
"""


def _build_env(cluster: DisposablePostgresCluster, extra_pythonpath: list[str]) -> dict[str, str]:
    py_paths = [str(PROJECT_ROOT), *extra_pythonpath]
    fernet_key = base64.urlsafe_b64encode(b"dentix-p01-runner-key-32bytes!!!").decode("ascii")
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": os.pathsep.join(py_paths),
        "DATABASE_URL": cluster.app_url,
        "TEST_DATABASE_URL": cluster.app_url,
        "SYSTEM_DATABASE_URL": cluster.system_url,
        "DB_SSL_MODE": "disable",
        "ENVIRONMENT": "test",
        "RATE_LIMIT_MODE": "off",
        "ENABLE_IN_PROCESS_WORKERS": "false",
        "SECRET_KEY": "dentix-p01-runner-synthetic-secret-key-at-least-32-chars",
        "ENCRYPTION_KEY": fernet_key,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run pytest against a fresh disposable PostgreSQL 15 cluster."
    )
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="Reverse collected pytest item order via a temporary plugin.",
    )
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="Arguments forwarded to pytest (prefix with '--' if ambiguous).",
    )
    args = parser.parse_args(argv)
    pytest_args = list(args.pytest_args)
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]
    if not pytest_args:
        parser.error("Provide at least one pytest target or option.")

    py_bin = PROJECT_ROOT / ".venv" / "bin" / "python"
    python_exec = str(py_bin) if py_bin.is_file() else sys.executable

    with tempfile.TemporaryDirectory(prefix="dentix-p01-pg15-plugin-") as tmpdir:
        extra_py: list[str] = []
        cmd = [python_exec, "-m", "pytest", "-o", "addopts=", "--no-cov", "-q"]
        if args.reverse:
            plugin_path = Path(tmpdir) / "_p01_reverse_order.py"
            plugin_path.write_text(_REVERSE_PLUGIN_SOURCE, encoding="utf-8")
            extra_py.append(tmpdir)
            cmd.extend(["-p", "_p01_reverse_order"])
        cmd.extend(pytest_args)

        cluster = DisposablePostgresCluster(preferred_major=15, require_major=15)
        cluster.start()
        try:
            cluster.run_migrations()
            cluster.provision_restricted_roles()
            env = _build_env(cluster, extra_py)
            print(
                f"[run_pg15_pytest] PG={cluster.server_version} "
                f"major={cluster.pg_major} reverse={args.reverse} "
                f"db={cluster.db_name}",
                flush=True,
            )
            res = subprocess.run(cmd, cwd=PROJECT_ROOT, env=env, check=False)
            return int(res.returncode)
        finally:
            cluster.teardown()


if __name__ == "__main__":
    raise SystemExit(main())
