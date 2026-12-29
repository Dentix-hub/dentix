#!/usr/bin/env python3
"""Real-application E2E harness runner (Phase 0.1 / Amendment 6).

Boots:
1. A fresh disposable PostgreSQL 15 cluster (strictly verified major == 15)
   with production Alembic migrations and restricted ``NOBYPASSRLS`` /
   ``BYPASSRLS`` roles (no persistent DB touched).
2. The real Dentix frontend production build (``frontend/dist``) via ``vite preview``.
3. The real FastAPI application (``uvicorn backend.main:app``) with v2 financial
   contract enforcement enabled (``ENFORCE_V2_FINANCIAL_CONTRACT=1``).
4. Playwright Chromium against the real built UI and live API.

Enforces:
- Every requested spec path exists before booting services.
- Verified PostgreSQL 15 server version (never prints hardcoded version labels).
- Per-spec collected > 0 (rejects empty specs even alongside passing specs).
- Unexpected skips fail closed unless ``--allow-skips`` is passed.
- Sanitized per-spec JSON summary written even on failure.

Zero synthetic HTML pages, zero substitute backend, zero mocked responses.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:\s/'\"]+:)([^@\s/'\"]+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:csrf_token|access_token|refresh_token|secret_key|encryption_key|password)\s*[=:]\s*['\"]?)([^'\"\s;,&}]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\bgAAAAA[A-Za-z0-9_-]{20,}={0,2}\b"), "[REDACTED_CIPHERTEXT]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"\b01[0125]\d{8}\b"), "[REDACTED_PHONE]"),
)


def _sanitize(text: str | None, *, max_len: int = 800) -> str:
    if not text:
        return ""
    cleaned = str(text)
    for pat, repl in _REDACTION_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    cleaned = cleaned.strip()
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "...[truncated]"
    return cleaned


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
            raise RuntimeError(f"Service exited early (code={proc.returncode}) while waiting for {url}.\n{_sanitize(tail, max_len=2000)}")
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if 200 <= resp.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
        time.sleep(0.5)
    tail = log_path.read_text(encoding="utf-8", errors="ignore")[-4000:] if (log_path and log_path.is_file()) else ""
    raise RuntimeError(f"Timed out waiting for {url} after {timeout_s}s (last={last_err}).\n{_sanitize(tail, max_len=2000)}")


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


def _resolve_spec_path(raw: str) -> tuple[str, Path]:
    """Return ``(playwright_arg, absolute_path)`` for a spec argument."""
    p = Path(raw)
    if p.is_absolute():
        abs_path = p
        if abs_path.is_relative_to(FRONTEND_DIR):
            return str(abs_path.relative_to(FRONTEND_DIR)), abs_path
        return str(abs_path), abs_path
    if raw.startswith("frontend/"):
        rel = raw[len("frontend/"):]
        return rel, (PROJECT_ROOT / raw)
    return raw, (FRONTEND_DIR / raw)


def _norm_spec_key(file_str: str) -> str:
    norm = file_str.replace("\\", "/").strip()
    marker = "/frontend/"
    if marker in norm:
        norm = norm.split(marker, 1)[1]
    if norm.startswith("frontend/"):
        norm = norm[len("frontend/"):]
    norm = norm.lstrip("./")
    if norm.startswith("e2e/"):
        norm = norm[len("e2e/"):]
    return norm


def _walk_pw_suites(
    suites: list[dict[str, Any]],
    per_spec: dict[str, dict[str, Any]],
    current_file: str = "",
) -> None:
    for suite in suites:
        suite_file = suite.get("file") or current_file
        for spec in suite.get("specs", []) or []:
            spec_file = _norm_spec_key(spec.get("file") or suite_file or "unknown")
            bucket = per_spec.setdefault(
                spec_file,
                {
                    "file": spec_file,
                    "collected": 0,
                    "executed": 0,
                    "passed": 0,
                    "failed": 0,
                    "skipped": 0,
                    "runtime_seconds": 0.0,
                    "failures": [],
                },
            )
            title = str(spec.get("title") or "")
            for test_entry in spec.get("tests", []) or []:
                bucket["collected"] += 1
                results = test_entry.get("results", []) or []
                status = str(test_entry.get("status") or "")
                last_res = results[-1] if results else {}
                res_status = str(last_res.get("status") or status)
                duration_ms = sum(float(r.get("duration") or 0.0) for r in results)
                bucket["runtime_seconds"] += duration_ms / 1000.0
                if res_status == "skipped" or status == "skipped":
                    bucket["skipped"] += 1
                elif res_status in ("passed", "expected") or status == "expected":
                    bucket["executed"] += 1
                    bucket["passed"] += 1
                else:
                    bucket["executed"] += 1
                    bucket["failed"] += 1
                    err_obj = last_res.get("error") or {}
                    err_msg = err_obj.get("message") or ""
                    bucket["failures"].append({
                        "title": title,
                        "status": res_status or status or "failed",
                        "reason": _sanitize(err_msg, max_len=600),
                    })
        child_suites = suite.get("suites", []) or []
        if child_suites:
            _walk_pw_suites(child_suites, per_spec, current_file=suite_file)


def _summarize_playwright_results(
    results_path: Path,
    requested_keys: list[str],
    *,
    allow_skips: bool,
    pw_returncode: int,
    elapsed_s: float,
) -> dict[str, Any]:
    per_spec: dict[str, dict[str, Any]] = {
        key: {
            "file": key,
            "collected": 0,
            "executed": 0,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "runtime_seconds": 0.0,
            "failures": [],
        }
        for key in requested_keys
    }
    parse_error: str | None = None
    if results_path.is_file() and results_path.stat().st_size > 0:
        try:
            raw_json = json.loads(results_path.read_text(encoding="utf-8"))
            _walk_pw_suites(raw_json.get("suites", []) or [], per_spec)
        except Exception as exc:
            parse_error = _sanitize(f"Failed to parse Playwright JSON results: {exc}", max_len=600)
    else:
        parse_error = "Playwright JSON results file is missing or empty."

    per_file_list = []
    zero_collected_targets: list[str] = []
    totals = {"collected": 0, "executed": 0, "passed": 0, "failed": 0, "skipped": 0}
    for key in sorted(per_spec):
        item = per_spec[key]
        item["runtime_seconds"] = round(float(item["runtime_seconds"]), 3)
        per_file_list.append(item)
        for field in totals:
            totals[field] += int(item[field])
        if int(item["collected"]) == 0:
            zero_collected_targets.append(key)

    gate_failures: list[str] = []
    if parse_error:
        gate_failures.append(f"results_parse_error:{parse_error}")
    for key in zero_collected_targets:
        gate_failures.append(f"zero_tests_collected_per_target:{key}")
    if totals["collected"] == 0:
        gate_failures.append("zero_tests_collected")
    if not allow_skips and totals["skipped"] > 0:
        gate_failures.append(f"unexpected_skips_detected:{totals['skipped']}")
    if totals["failed"] > 0:
        gate_failures.append(f"tests_failed:{totals['failed']}")
    if pw_returncode != 0:
        gate_failures.append(f"playwright_exit_nonzero:{pw_returncode}")

    return {
        "runner": "real_app_e2e",
        "playwright_returncode": pw_returncode,
        "runtime_seconds": round(elapsed_s, 3),
        **totals,
        "zero_collected_targets": zero_collected_targets,
        "per_file": per_file_list,
        "gate_failures": gate_failures,
        "parse_error": parse_error,
    }


def _emit_summary(summary: dict[str, Any], json_output: str | None) -> None:
    rendered = _sanitize(json.dumps(summary, indent=2, sort_keys=True), max_len=0)
    if json_output:
        out = Path(json_output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered + "\n", encoding="utf-8")
    print("[real-app-e2e] Per-spec summary:", flush=True)
    for item in summary.get("per_file", []):
        print(
            f"  - {item['file']}: collected={item['collected']} executed={item['executed']} "
            f"passed={item['passed']} failed={item['failed']} skipped={item['skipped']} "
            f"runtime={item['runtime_seconds']}s",
            flush=True,
        )
    if summary.get("gate_failures"):
        print(f"[real-app-e2e] Gate failures: {summary['gate_failures']}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Playwright specs against real built Dentix + FastAPI + PG15.")
    parser.add_argument("--skip-build", action="store_true", help="Reuse existing frontend/dist if already built for target API port")
    parser.add_argument("--log-dir", default="/tmp/dentix-real-app-e2e", help="Directory for backend/frontend logs")
    parser.add_argument("--json-output", default=None, help="Write sanitized per-spec JSON summary even on failure")
    parser.add_argument("--allow-skips", action="store_true", help="Allow skipped Playwright tests")
    parser.add_argument("specs", nargs="+", help="Playwright spec path(s) relative to repo root or frontend/")
    args = parser.parse_args()

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    backend_log = log_dir / "backend.log"
    frontend_log = log_dir / "frontend.log"
    results_path = FRONTEND_DIR / "test-results" / "real-app-results.json"

    pw_specs: list[str] = []
    requested_keys: list[str] = []
    missing_specs: list[str] = []
    for raw in args.specs:
        pw_arg, abs_path = _resolve_spec_path(raw)
        if not abs_path.is_file():
            missing_specs.append(raw)
        else:
            pw_specs.append(pw_arg)
            requested_keys.append(_norm_spec_key(pw_arg))

    if missing_specs:
        summary = {
            "runner": "real_app_e2e",
            "playwright_returncode": 2,
            "runtime_seconds": 0.0,
            "collected": 0,
            "executed": 0,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "missing_targets": missing_specs,
            "zero_collected_targets": [],
            "per_file": [],
            "gate_failures": [f"missing_target:{m}" for m in missing_specs],
        }
        _emit_summary(summary, args.json_output)
        return 2

    backend_port = _pick_free_port()
    frontend_port = _pick_free_port({backend_port})
    backend_origin = f"http://127.0.0.1:{backend_port}"
    frontend_origin = f"http://127.0.0.1:{frontend_port}"
    api_url = f"{backend_origin}/api/v1"

    fernet_key = base64.urlsafe_b64encode(b"dentix-real-app-e2e-key-32bytes!").decode("ascii")
    backend_proc: subprocess.Popen | None = None
    frontend_proc: subprocess.Popen | None = None

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        print(
            f"[real-app-e2e] PostgreSQL {cluster.server_version} (num={cluster.server_version_num}) "
            f"ready on port {cluster.port} ({cluster.db_name})",
            flush=True,
        )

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
                print(_sanitize(build_res.stdout[-4000:], max_len=2000), flush=True)
                print(_sanitize(build_res.stderr[-4000:], max_len=2000), file=sys.stderr, flush=True)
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
            "TENANT_BACKUP_KEY_ID": "synthetic",
            "TENANT_BACKUP_ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
            "DENTIX_INSTALLATION_ID": "disposable-e2e",
            "ENVIRONMENT": "test",
            "RATE_LIMIT_MODE": "off",
            "ENABLE_IN_PROCESS_WORKERS": "false",
            "ENFORCE_V2_FINANCIAL_CONTRACT": "1",
            "FRONTEND_URL": frontend_origin,
            "CORS_ORIGINS": f"{frontend_origin},http://localhost:{frontend_port}",
        }

        try:
            # Remove any stale results file from prior runs so we never parse stale counts.
            if results_path.is_file():
                results_path.unlink()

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
                "REAL_APP_APP_DB_URL": cluster.app_url,
                "REAL_APP_PYTHON_BIN": _python_bin(),
                "REAL_APP_REPO_ROOT": str(PROJECT_ROOT),
                # Shared process-only synthetic key so restricted typed DB checks decrypt with uvicorn's key.
                "ENCRYPTION_KEY": fernet_key,
            }
            pw_cmd = [
                "npx", "playwright", "test",
                "--config=playwright.real-app.config.ts",
                *pw_specs,
            ]
            print(f"[real-app-e2e] Running: {' '.join(pw_cmd)}", flush=True)
            t0 = time.monotonic()
            pw_res = subprocess.run(pw_cmd, cwd=FRONTEND_DIR, env=pw_env)
            elapsed = time.monotonic() - t0

            summary = _summarize_playwright_results(
                results_path,
                requested_keys,
                allow_skips=args.allow_skips,
                pw_returncode=int(pw_res.returncode),
                elapsed_s=elapsed,
            )
            summary["pg_server"] = {
                "server_version": cluster.server_version,
                "server_version_num": cluster.server_version_num,
                "pg_major": cluster.pg_major,
            }
            _emit_summary(summary, args.json_output)
            return 1 if summary["gate_failures"] else 0
        finally:
            _terminate_proc(frontend_proc)
            _terminate_proc(backend_proc)


if __name__ == "__main__":
    raise SystemExit(main())
