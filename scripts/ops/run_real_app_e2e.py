#!/usr/bin/env python3
"""Real-application E2E harness runner (Phase 0 / Amendment 6).

Boots:
1. A fresh disposable PostgreSQL 15 cluster with production Alembic migrations
   and restricted ``NOBYPASSRLS`` / ``BYPASSRLS`` roles (no persistent DB touched).
2. The real Dentix frontend production build (``frontend/dist``) via ``vite preview``.
3. The real FastAPI application (``uvicorn backend.main:app``) with v2 financial
   contract enforcement enabled (``ENFORCE_V2_FINANCIAL_CONTRACT=1``).
4. Playwright Chromium against the real built UI and live API.

Zero synthetic HTML pages, zero substitute backend, zero mocked responses.
"""

from __future__ import annotations

import argparse
import base64
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _pick_free_port(exclude: set[int] | None = None) -> int:
    blocked = exclude or set()
    for _ in range(30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port not in blocked and port != 5432:
            return port
    raise RuntimeError("Could not allocate a free loopback port.")


def _wait_for_http(url: str, *, timeout_s: float = 90.0, proc: subprocess.Popen | None = None, log_path: Path | None = None) -> None:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="ignore")[-4000:] if (log_path and log_path.is_file()) else ""
            raise RuntimeError(f"Service exited early (code={proc.returncode}) while waiting for {url}.\n{tail}")
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if 200 <= resp.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
        time.sleep(0.5)
    tail = log_path.read_text(encoding="utf-8", errors="ignore")[-4000:] if (log_path and log_path.is_file()) else ""
    raise RuntimeError(f"Timed out waiting for {url} after {timeout_s}s (last={last_err}).\n{tail}")


def _terminate_proc(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait(timeout=5)


def _python_bin() -> str:
    candidate = PROJECT_ROOT / ".venv" / "bin" / "python"
    return str(candidate) if candidate.is_file() else sys.executable


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Playwright specs against real built Dentix + FastAPI + PG15.")
    parser.add_argument("--skip-build", action="store_true", help="Reuse existing frontend/dist if already built for target API port")
    parser.add_argument("--log-dir", default="/tmp/dentix-real-app-e2e", help="Directory for backend/frontend logs")
    parser.add_argument("specs", nargs="+", help="Playwright spec path(s) relative to repo root or frontend/")
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    backend_log = log_dir / "backend.log"
    frontend_log = log_dir / "frontend.log"

    # Normalize spec paths relative to frontend/ for Playwright.
    pw_specs: list[str] = []
    for raw in args.specs:
        p = Path(raw)
        if p.is_absolute():
            pw_specs.append(str(p))
        elif raw.startswith("frontend/"):
            pw_specs.append(raw[len("frontend/"):])
        else:
            pw_specs.append(raw)

    backend_port = _pick_free_port()
    frontend_port = _pick_free_port({backend_port})
    backend_origin = f"http://127.0.0.1:{backend_port}"
    frontend_origin = f"http://127.0.0.1:{frontend_port}"
    api_url = f"{backend_origin}/api/v1"

    fernet_key = base64.urlsafe_b64encode(b"dentix-real-app-e2e-key-32bytes!").decode("ascii")
    backend_proc: subprocess.Popen | None = None
    frontend_proc: subprocess.Popen | None = None

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        print(f"[real-app-e2e] PG15 ready on port {cluster.port} ({cluster.db_name})", flush=True)

        if not args.skip_build:
            print(f"[real-app-e2e] Building real frontend with VITE_API_URL={api_url} ...", flush=True)
            build_env = {
                **os.environ,
                "VITE_API_URL": api_url,
                "VITE_API_BASE_URL": backend_origin,
            }
            build_res = subprocess.run(
                ["npm", "run", "build"],
                cwd=FRONTEND_DIR,
                env=build_env,
                text=True,
                capture_output=True,
            )
            if build_res.returncode != 0:
                print(build_res.stdout[-4000:], flush=True)
                print(build_res.stderr[-4000:], file=sys.stderr, flush=True)
                return build_res.returncode

        backend_env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONPATH": str(PROJECT_ROOT),
            "DATABASE_URL": cluster.app_url,
            "SYSTEM_DATABASE_URL": cluster.system_url,
            "DB_SSL_MODE": "disable",
            "SECRET_KEY": "dentix-real-app-e2e-secret-key-not-for-prod-at-least-32",
            "ENCRYPTION_KEY": fernet_key,
            "ENVIRONMENT": "test",
            "RATE_LIMIT_MODE": "off",
            "ENABLE_IN_PROCESS_WORKERS": "false",
            "ENFORCE_V2_FINANCIAL_CONTRACT": "1",
            "FRONTEND_URL": frontend_origin,
            "CORS_ORIGINS": f"{frontend_origin},http://localhost:{frontend_port}",
        }

        try:
            with backend_log.open("w", encoding="utf-8") as blog:
                backend_proc = subprocess.Popen(
                    [
                        _python_bin(), "-m", "uvicorn",
                        "backend.main:app",
                        "--host", "127.0.0.1",
                        "--port", str(backend_port),
                    ],
                    cwd=PROJECT_ROOT,
                    env=backend_env,
                    stdout=blog,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            _wait_for_http(f"{api_url}/health", timeout_s=90.0, proc=backend_proc, log_path=backend_log)
            print(f"[real-app-e2e] Backend ready at {backend_origin}", flush=True)

            with frontend_log.open("w", encoding="utf-8") as flog:
                frontend_proc = subprocess.Popen(
                    [
                        "npx", "vite", "preview",
                        "--host", "127.0.0.1",
                        "--port", str(frontend_port),
                        "--strictPort",
                    ],
                    cwd=FRONTEND_DIR,
                    env={**os.environ},
                    stdout=flog,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            _wait_for_http(f"{frontend_origin}/login", timeout_s=60.0, proc=frontend_proc, log_path=frontend_log)
            print(f"[real-app-e2e] Built frontend ready at {frontend_origin}", flush=True)

            pw_env = {
                **os.environ,
                "PLAYWRIGHT_BASE_URL": frontend_origin,
                "REAL_APP_API_URL": api_url,
                "REAL_APP_OWNER_DB_URL": cluster.owner_url,
                "REAL_APP_PYTHON_BIN": _python_bin(),
                "REAL_APP_REPO_ROOT": str(PROJECT_ROOT),
            }
            pw_cmd = [
                "npx", "playwright", "test",
                "--config=playwright.real-app.config.ts",
                *pw_specs,
            ]
            print(f"[real-app-e2e] Running: {' '.join(pw_cmd)}", flush=True)
            pw_res = subprocess.run(pw_cmd, cwd=FRONTEND_DIR, env=pw_env)
            return int(pw_res.returncode)
        finally:
            _terminate_proc(frontend_proc)
            _terminate_proc(backend_proc)


if __name__ == "__main__":
    raise SystemExit(main())
