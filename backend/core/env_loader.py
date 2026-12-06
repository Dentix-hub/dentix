"""Environment file discovery supporting DENTIX_ENV_FILE for Local Edition."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_dentix_env(fallback_paths: Iterable[Path | str] | None = None) -> str | None:
    """Load environment variables honoring DENTIX_ENV_FILE first.

    When DENTIX_ENV_FILE is unset or blank, falls back to the exact existing
    SaaS discovery order without altering default behavior.
    """
    explicit = os.getenv("DENTIX_ENV_FILE", "").strip()
    if explicit:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            load_dotenv(str(explicit_path), override=False)
            return str(explicit_path)
        return None

    candidates = (
        list(fallback_paths)
        if fallback_paths is not None
        else [PROJECT_ROOT / "backend" / ".env", PROJECT_ROOT / ".env"]
    )
    for candidate in candidates:
        cand_path = Path(candidate)
        if cand_path.is_file():
            load_dotenv(str(cand_path), override=False)
            return str(cand_path)
    return None
