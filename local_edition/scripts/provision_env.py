"""One-time Local Edition config/.env generator (never overwrites existing .env)."""

from __future__ import annotations

import argparse
import base64
import os
from pathlib import Path
import secrets
import string
import sys
import uuid

from cryptography.fernet import Fernet


_PASSWORD_ALPHABET = string.ascii_letters + string.digits


def _generate_db_password(length: int = 32) -> str:
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def _generate_32b_urlsafe_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def build_local_env_content(
    *,
    data_dir: Path,
    app_dir: Path,
    pg_bin_dir: Path,
    pg_port: int = 54329,
    local_port: int = 8080,
    db_name: str = "dentix_local",
    app_role: str = "dentix_app",
    system_role: str = "dentix_system",
    app_password: str | None = None,
    system_password: str | None = None,
    installation_id: str | None = None,
) -> tuple[str, dict[str, str]]:
    """Build exact `.env` text and metadata dict using verified codebase env vars."""
    app_pw = app_password or _generate_db_password()
    sys_pw = system_password or _generate_db_password()
    if app_pw == sys_pw:
        sys_pw = _generate_db_password()

    inst_id = installation_id or str(uuid.uuid4())
    secret_key = secrets.token_hex(32)
    encryption_key = Fernet.generate_key().decode("ascii")
    backup_key = _generate_32b_urlsafe_key()
    backup_key_id = f"local-v1-{uuid.uuid4().hex[:8]}"
    tenant_backup_key = _generate_32b_urlsafe_key()
    tenant_backup_key_id = f"tenant-local-{uuid.uuid4().hex[:8]}"

    uploads_dir = data_dir / "uploads"
    backups_dir = data_dir / "backups" / "local"
    frontend_dist_dir = app_dir / "frontend_dist"

    database_url = f"postgresql://{app_role}:{app_pw}@127.0.0.1:{pg_port}/{db_name}"
    system_database_url = f"postgresql://{system_role}:{sys_pw}@127.0.0.1:{pg_port}/{db_name}"

    lines = [
        "# DENTIX Local Edition Environment Configuration",
        "# Generated once at fresh installation. NEVER delete or overwrite on upgrades.",
        "# PATIENT_SEARCH_HMAC_KEY automatically derives from ENCRYPTION_KEY (backend/utils/patient_search_normalization.py).",
        "",
        "ENVIRONMENT=production",
        "DENTIX_EDITION=local",
        "COOKIE_SECURE=false",
        "HSTS_ENABLED=false",
        "DB_SSL_MODE=disable",
        "GEOIP_ENABLED=false",
        "ENABLE_IN_PROCESS_WORKERS=true",
        "SUBSCRIPTION_WORKER_ENABLED=false",
        "SUBSCRIPTION_ENFORCEMENT_MODE=off",
        "BACKUP_SCHEDULER_ENABLED=true",
        f"LOCAL_PORT={local_port}",
        "",
        f"DENTIX_DATA_DIR={data_dir}",
        f"UPLOAD_DIR={uploads_dir}",
        f"BACKUP_OUTPUT_DIR={backups_dir}",
        f"PG_BIN_DIR={pg_bin_dir}",
        f"FRONTEND_DIST_DIR={frontend_dist_dir}",
        "",
        f"DENTIX_INSTALLATION_ID={inst_id}",
        f"SECRET_KEY={secret_key}",
        f"ENCRYPTION_KEY={encryption_key}",
        f"DENTIX_BACKUP_ENCRYPTION_KEY={backup_key}",
        f"DENTIX_BACKUP_KEY_ID={backup_key_id}",
        f"TENANT_BACKUP_ENCRYPTION_KEY={tenant_backup_key}",
        f"TENANT_BACKUP_KEY_ID={tenant_backup_key_id}",
        "",
        f"DATABASE_URL={database_url}",
        f"SYSTEM_DATABASE_URL={system_database_url}",
        "",
    ]
    meta = {
        "app_password": app_pw,
        "system_password": sys_pw,
        "installation_id": inst_id,
        "database_url": database_url,
        "system_database_url": system_database_url,
    }
    return "\n".join(lines), meta


def provision_local_env(
    env_path: Path,
    *,
    data_dir: Path,
    app_dir: Path,
    pg_bin_dir: Path,
    pg_port: int = 54329,
    local_port: int = 8080,
    db_name: str = "dentix_local",
    app_role: str = "dentix_app",
    system_role: str = "dentix_system",
    app_password: str | None = None,
    system_password: str | None = None,
) -> dict:
    """Create config/.env on fresh install ONLY; refuse to overwrite if it already exists."""
    target = Path(env_path).expanduser().resolve()
    if target.exists():
        return {
            "created": False,
            "preserved": True,
            "path": str(target),
        }

    target.parent.mkdir(parents=True, exist_ok=True)
    content, meta = build_local_env_content(
        data_dir=Path(data_dir),
        app_dir=Path(app_dir),
        pg_bin_dir=Path(pg_bin_dir),
        pg_port=pg_port,
        local_port=local_port,
        db_name=db_name,
        app_role=app_role,
        system_role=system_role,
        app_password=app_password,
        system_password=system_password,
    )
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(target)
    return {
        "created": True,
        "preserved": False,
        "path": str(target),
        **meta,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision Local Edition config/.env once")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--app-dir", required=True)
    parser.add_argument("--pg-bin-dir", required=True)
    parser.add_argument("--pg-port", type=int, default=54329)
    parser.add_argument("--local-port", type=int, default=8080)
    parser.add_argument("--app-password", default=None)
    parser.add_argument("--system-password", default=None)
    args = parser.parse_args(argv)

    result = provision_local_env(
        Path(args.env_file),
        data_dir=Path(args.data_dir),
        app_dir=Path(args.app_dir),
        pg_bin_dir=Path(args.pg_bin_dir),
        pg_port=args.pg_port,
        local_port=args.local_port,
        app_password=args.app_password,
        system_password=args.system_password,
    )
    if result["preserved"]:
        print(f"Existing config preserved untouched: {result['path']}")
    else:
        print(f"Created new config file: {result['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
