"""Support bundle generator: scrubbed diagnostics + last 7 days of sanitized logs."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import zipfile

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.core.env_loader import load_dentix_env

load_dentix_env()

from backend.core.config import APP_VERSION, get_edition  # noqa: E402
from backend.core.logging_sanitizer import sanitize_text  # noqa: E402
from backend.local.backup import (  # noqa: E402
    get_backup_output_dir,
    get_offdisk_backup_status,
    list_local_backups,
)
from backend.local.licensing.policy import LocalLicensePolicy, get_local_data_dir  # noqa: E402

LOG_RETENTION_DAYS = 7
MAX_LOG_FILE_BYTES = 512 * 1024
MAX_TOTAL_LOG_BYTES = 4 * 1024 * 1024

_ENV_SECRET_NAMES = (
    "SECRET_KEY",
    "ENCRYPTION_KEY",
    "DENTIX_BACKUP_ENCRYPTION_KEY",
    "TENANT_BACKUP_ENCRYPTION_KEY",
    "PATIENT_SEARCH_HMAC_KEY",
    "DATABASE_URL",
    "SYSTEM_DATABASE_URL",
    "MIGRATION_DATABASE_URL",
    "OWNER_DATABASE_URL",
    "BACKUP_SOURCE_DATABASE_URL",
    "POSTGRES_PASSWORD",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "CLOUDINARY_API_SECRET",
)

_ENV_LINE_SECRET_RE = re.compile(
    r"(?i)\b(SECRET_KEY|ENCRYPTION_KEY|DENTIX_BACKUP_ENCRYPTION_KEY|TENANT_BACKUP_ENCRYPTION_KEY|"
    r"PATIENT_SEARCH_HMAC_KEY|DATABASE_URL|SYSTEM_DATABASE_URL|MIGRATION_DATABASE_URL|"
    r"OWNER_DATABASE_URL|BACKUP_SOURCE_DATABASE_URL|POSTGRES_PASSWORD|GROQ_API_KEY|OPENAI_API_KEY|"
    r"CSRF_SECRET|SMTP_PASSWORD)\s*([:=])\s*([^\s\"'`,;]+)"
)


def _collect_sensitive_literals(extra_secrets: list[str] | None = None) -> list[str]:
    literals: set[str] = set()
    for name in _ENV_SECRET_NAMES:
        val = (os.getenv(name) or "").strip()
        if len(val) >= 4:
            literals.add(val)
        if "URL" in name and "://" in val:
            try:
                parsed = make_url(val.replace("postgresql+asyncpg://", "postgresql://"))
                if parsed.password and len(parsed.password) >= 3:
                    literals.add(parsed.password)
            except Exception:
                pass
    for item in extra_secrets or []:
        clean = (item or "").strip()
        if len(clean) >= 4:
            literals.add(clean)
    return sorted(literals, key=len, reverse=True)


def scrub_support_text(text_in: str, *, extra_secrets: list[str] | None = None) -> str:
    """Scrub PHI, patient identifiers, credentials, URLs, and env secret literals."""
    if not text_in:
        return ""
    scrubbed = text_in
    for literal in _collect_sensitive_literals(extra_secrets):
        if literal in scrubbed:
            scrubbed = scrubbed.replace(literal, "[REDACTED_SECRET]")
    scrubbed = _ENV_LINE_SECRET_RE.sub(r"\1\2[REDACTED_SECRET]", scrubbed)
    return sanitize_text(scrubbed, max_length=MAX_LOG_FILE_BYTES) or ""


def _collect_pg_diagnostics() -> dict:
    db_url = (
        os.getenv("SYSTEM_DATABASE_URL", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
    )
    if not db_url:
        return {"connected": False, "engine": "unconfigured"}

    clean = (
        db_url.replace("postgres://", "postgresql://", 1)
        .replace("postgresql+asyncpg://", "postgresql://", 1)
        .replace("sqlite+aiosqlite://", "sqlite://", 1)
    )
    if not clean.startswith("postgresql://"):
        return {"connected": True, "engine": "sqlite"}

    engine = create_engine(clean)
    try:
        with engine.connect() as conn:
            pg_version = str(conn.execute(text("SELECT version()")).scalar() or "")
            checksums = int(
                conn.execute(
                    text(
                        "SELECT COALESCE(checksum_failures, 0) "
                        "FROM pg_stat_database WHERE datname = current_database()"
                    )
                ).scalar()
                or 0
            )
            try:
                alembic_rev = str(
                    conn.execute(text("SELECT version_num FROM alembic_version")).scalar() or ""
                )
            except Exception:
                alembic_rev = "unknown"
            return {
                "connected": True,
                "engine": "postgresql",
                "server_version": pg_version.split(",")[0],
                "checksum_failures": checksums,
                "alembic_revision": alembic_rev,
            }
    except Exception as exc:
        return {
            "connected": False,
            "engine": "postgresql",
            "error": scrub_support_text(str(exc))[:300],
        }
    finally:
        engine.dispose()


def _collect_lan_diagnostics() -> dict:
    try:
        import psutil

        addrs = []
        for iface, entries in psutil.net_if_addrs().items():
            for entry in entries:
                if getattr(entry.family, "name", "") == "AF_INET":
                    ip = entry.address
                    if not ip.startswith("127.") and not ip.startswith("169.254."):
                        addrs.append({"interface": iface, "ip": ip})
        return {"addresses": addrs, "port": int(os.getenv("LOCAL_PORT", "8080"))}
    except Exception:
        return {"addresses": [], "port": int(os.getenv("LOCAL_PORT", "8080"))}


def create_support_bundle_bytes(
    *,
    logs_dir: Path | None = None,
    now: datetime | None = None,
    extra_secrets: list[str] | None = None,
) -> bytes:
    """Create a ZIP containing sanitized diagnostics.json and last 7 days of scrubbed logs."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current - timedelta(days=LOG_RETENTION_DAYS)
    data_dir = get_local_data_dir()
    log_root = Path(logs_dir).expanduser().resolve() if logs_dir else (data_dir / "logs")

    backups = list_local_backups()
    offdisk = get_offdisk_backup_status(now=current)
    try:
        lic = LocalLicensePolicy.evaluate_status(now=current)
        license_summary = {
            "state": lic.state,
            "tier": lic.tier,
            "seats": lic.seats,
            "license_type": lic.license_type,
            "updates_until": lic.updates_until,
            "expires_at": lic.expires_at,
            "hw_matches": lic.hw_matches,
            "clock_rollback_detected": lic.clock_rollback_detected,
        }
    except Exception:
        license_summary = {"state": "unavailable"}

    try:
        usage_target = data_dir if data_dir.exists() else Path.cwd()
        usage = shutil.disk_usage(usage_target)
        disk_info = {"total_bytes": usage.total, "free_bytes": usage.free}
    except OSError:
        disk_info = {}

    pg_diag = _collect_pg_diagnostics()
    diagnostics = {
        "generated_at": current.isoformat(),
        "app_version": APP_VERSION,
        "edition": get_edition(),
        "platform": platform.platform(),
        "alembic_revision": pg_diag.get("alembic_revision"),
        "postgres": pg_diag,
        "disk": disk_info,
        "lan": _collect_lan_diagnostics(),
        "backups": {
            "count": len(backups),
            "latest_created_at": backups[0]["created_at"] if backups else None,
            "secondary_dir_configured": bool(offdisk.get("secondary_dir")),
            "offdisk_overdue": offdisk.get("overdue"),
            "backup_output_dir": str(get_backup_output_dir()),
        },
        "license": license_summary,
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "diagnostics.json",
            json.dumps(diagnostics, ensure_ascii=False, indent=2),
        )

        total_bytes = 0
        if log_root.is_dir():
            for log_file in sorted(log_root.rglob("*")):
                if not log_file.is_file():
                    continue
                if total_bytes >= MAX_TOTAL_LOG_BYTES:
                    break
                try:
                    mtime = datetime.fromtimestamp(log_file.stat().st_mtime, tz=timezone.utc)
                    if mtime < cutoff:
                        continue
                    raw_text = log_file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue

                if len(raw_text) > MAX_LOG_FILE_BYTES:
                    raw_text = raw_text[-MAX_LOG_FILE_BYTES:]
                scrubbed_lines = [
                    scrub_support_text(line, extra_secrets=extra_secrets)
                    for line in raw_text.splitlines()
                ]
                payload = "\n".join(scrubbed_lines) + "\n"
                rel_name = log_file.relative_to(log_root).as_posix()
                zf.writestr(f"logs/{rel_name}", payload)
                total_bytes += len(payload.encode("utf-8"))

    return buf.getvalue()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export a scrubbed DENTIX Local Edition support bundle ZIP"
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Destination .zip path (defaults to current working directory)",
    )
    args = parser.parse_args(argv)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    out_path = (
        Path(args.output).expanduser().resolve()
        if args.output
        else Path.cwd() / f"dentix-support-{ts}.zip"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data = create_support_bundle_bytes()
    out_path.write_bytes(data)
    print(f"Support bundle written to: {out_path} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
