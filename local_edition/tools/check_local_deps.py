"""Verify that DENTIX Local Edition boots cleanly using ONLY requirements-local.txt.

Creates or inspects an isolated venv containing ONLY local_edition/requirements-local.txt,
asserts none of the cloud-only packages are importable, and imports backend.main +
backend.local.startup under DENTIX_EDITION=local.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS_FILE = PROJECT_ROOT / "local_edition" / "requirements-local.txt"

EXCLUDED_IMPORT_NAMES = (
    "prefect",
    "chromadb",
    "sentence_transformers",
    "firebase_admin",
    "ddtrace",
    "cloudinary",
    "redis",
    "gunicorn",
)


def _find_uv() -> str | None:
    for cand in (
        shutil.which("uv"),
        str(Path.home() / ".local" / "bin" / "uv"),
    ):
        if cand and Path(cand).exists():
            return cand
    return None


def _python_in_venv(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def build_and_verify_local_venv(
    venv_dir: Path | None = None,
    requirements_file: Path = REQUIREMENTS_FILE,
) -> None:
    if not requirements_file.is_file():
        raise FileNotFoundError(f"Missing requirements file: {requirements_file}")

    uv_bin = _find_uv()
    if not uv_bin:
        raise RuntimeError("uv binary is required to build/verify the local venv")

    owned_tmp = None
    if venv_dir is None:
        owned_tmp = tempfile.TemporaryDirectory(prefix="dentix-local-deps-")
        venv_dir = Path(owned_tmp.name) / ".venv"

    try:
        py_version = f"{sys.version_info.major}.{sys.version_info.minor}"
        subprocess.run(
            [uv_bin, "venv", str(venv_dir), "--python", py_version],
            check=True,
            cwd=str(PROJECT_ROOT),
        )
        py_bin = _python_in_venv(venv_dir)
        subprocess.run(
            [uv_bin, "pip", "install", "--python", str(py_bin), "-r", str(requirements_file)],
            check=True,
            cwd=str(PROJECT_ROOT),
        )

        verify_script = f"""
import importlib.util
import os
import sys

os.environ["DENTIX_EDITION"] = "local"
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "local-deps-check-secret-key-at-least-32-chars"

excluded = {list(EXCLUDED_IMPORT_NAMES)!r}
present = [name for name in excluded if importlib.util.find_spec(name) is not None]
if present:
    raise RuntimeError(f"Excluded packages unexpectedly installed in local venv: {{present}}")

import backend.main  # noqa: F401
import backend.local.startup  # noqa: F401
import backend.local.reset_owner_password  # noqa: F401
print("OK: local deps verified cleanly without excluded cloud packages.")
"""
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT_ROOT)
        subprocess.run(
            [str(py_bin), "-c", verify_script],
            check=True,
            cwd=str(PROJECT_ROOT),
            env=env,
        )
    finally:
        if owned_tmp is not None:
            owned_tmp.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify local edition dependencies.")
    parser.add_argument("--venv", type=Path, default=None, help="Optional existing/target venv path.")
    args = parser.parse_args()
    build_and_verify_local_venv(venv_dir=args.venv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
