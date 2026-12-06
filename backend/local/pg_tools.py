"""Zero-dependency PostgreSQL CLI tool locator honoring PG_BIN_DIR first."""

from __future__ import annotations

import os
from pathlib import Path
import shutil


def resolve_pg_bin(tool: str) -> str:
    """Resolve PostgreSQL CLI tools, preferring PG_BIN_DIR over system PATH."""
    pg_bin_dir = os.getenv("PG_BIN_DIR", "").strip()
    if pg_bin_dir:
        base = Path(pg_bin_dir).expanduser()
        for candidate_name in (f"{tool}.exe", tool):
            candidate = base / candidate_name
            if candidate.is_file():
                return str(candidate)
    resolved = shutil.which(tool)
    if resolved:
        return resolved
    raise RuntimeError(
        f"أداة PostgreSQL '{tool}' غير موجودة. يرجى ضبط PG_BIN_DIR أو إضافتها إلى PATH."
    )
