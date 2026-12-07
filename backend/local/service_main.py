"""Direct Python service entrypoint for DENTIX Local Edition (avoids cmd.exe shutdown prompts)."""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable

import uvicorn

from backend.core.env_loader import load_dentix_env


def _resolve_local_port(default: int = 8080) -> int:
    raw = os.getenv("LOCAL_PORT", str(default)).strip()
    try:
        port = int(raw)
    except ValueError:
        return default
    if 1 <= port <= 65535:
        return port
    return default


def run_service(
    *,
    startup_runner: Callable[[], int] | None = None,
    uvicorn_runner: Callable[..., None] | None = None,
) -> int:
    """Run pre-start migrations/seeding in an isolated child process, then start uvicorn."""
    load_dentix_env()

    if startup_runner is not None:
        startup_rc = startup_runner()
    else:
        proc = subprocess.run([sys.executable, "-m", "backend.local.startup"], check=False)
        startup_rc = int(proc.returncode)

    if startup_rc != 0:
        print(
            "[DENTIX] Pre-start verification / migration failed! Aborting server start.",
            file=sys.stderr,
        )
        return startup_rc

    port = _resolve_local_port()
    serve = uvicorn_runner or uvicorn.run
    try:
        serve(
            "backend.main:app",
            host="0.0.0.0",
            port=port,
            workers=1,
        )
    except KeyboardInterrupt:
        return 0
    return 0


def main() -> int:
    return run_service()


if __name__ == "__main__":
    sys.exit(main())
