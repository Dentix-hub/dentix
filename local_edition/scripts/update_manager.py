"""Atomic Local Edition update manager and manual rollback helper (v1)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Callable

from backend.local.pg_tools import resolve_pg_bin
from backend.local.licensing.verifier import parse_and_verify_dlic


class UpdatePreconditionError(RuntimeError):
    """Raised when license updates_until, disk space, or pre-update backup checks fail."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _dir_size_bytes(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def check_update_eligibility(
    license_path: Path,
    *,
    release_date: datetime | None = None,
    public_key_b64: str | None = None,
) -> None:
    """Verify `.dlic` is valid and `updates_until` covers the release date."""
    if not Path(license_path).is_file():
        raise UpdatePreconditionError("ملف الترخيص غير موجود؛ لا يمكن التحقق من أهلية التحديث.")
    parsed = parse_and_verify_dlic(Path(license_path).read_bytes(), public_key_b64=public_key_b64)
    if parsed.updates_until is None:
        return
    target_dt = release_date or datetime.now(timezone.utc)
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)
    updates_date = parsed.updates_until.date() if isinstance(parsed.updates_until, datetime) else parsed.updates_until
    if target_dt.date() > updates_date:
        raise UpdatePreconditionError(
            f"انتهت فترة التحديثات المجانية المضمنة في الترخيص ({updates_date.isoformat()}). "
            "يرجى تجديد اشتراك التحديثات مع الدعم الفني قبل تثبيت هذا الإصدار."
        )


def check_disk_space_for_update(
    data_dir: Path,
    *,
    disk_usage_fn: Callable[[Path], object] | None = None,
) -> tuple[int, int]:
    """Require free disk >= 3x (pgdata + uploads)."""
    pgdata_bytes = _dir_size_bytes(data_dir / "pgdata")
    uploads_bytes = _dir_size_bytes(data_dir / "uploads")
    required = max((pgdata_bytes + uploads_bytes) * 3, 1)
    usage = (disk_usage_fn or shutil.disk_usage)(data_dir if data_dir.exists() else Path.cwd())
    free_bytes = int(usage.free)
    if free_bytes < required:
        raise UpdatePreconditionError(
            f"المساحة الحرة غير كافية للتحديث الآمن (المتاح {free_bytes} بايت، المطلوب {required} بايت على الأقل)."
        )
    return free_bytes, required


def recover_interrupted_swap(install_root: Path) -> str:
    """Cleanly recover leftover `app.new` / `app.old` directories after a mid-swap power cut."""
    app_dir = install_root / "app"
    app_new = install_root / "app.new"
    app_old = install_root / "app.old"

    if not app_dir.exists() and app_old.exists():
        app_old.replace(app_dir)
        if app_new.exists():
            shutil.rmtree(app_new, ignore_errors=True)
        return "restored_old_app"

    if app_dir.exists():
        if app_new.exists():
            shutil.rmtree(app_new, ignore_errors=True)
        if app_old.exists():
            shutil.rmtree(app_old, ignore_errors=True)
        return "cleaned_leftovers"

    return "noop"


def atomic_swap_app(install_root: Path, staged_new_app: Path) -> None:
    """Stage new app into `app.new` and atomically swap directories (`app` -> `app.old`, `app.new` -> `app`)."""
    install_root = Path(install_root).resolve()
    staged_new_app = Path(staged_new_app).resolve()
    if not staged_new_app.is_dir():
        raise UpdatePreconditionError(f"مجلد التحديث غير موجود: {staged_new_app}")

    app_dir = install_root / "app"
    app_new = install_root / "app.new"
    app_old = install_root / "app.old"

    if staged_new_app == app_new:
        # Inno Setup upgrades unpack directly into {app}\app.new; preserve it while
        # still recovering or cleaning any leftover app.old from an interrupted swap.
        if not app_dir.exists() and app_old.exists():
            app_old.replace(app_dir)
        elif app_dir.exists() and app_old.exists():
            shutil.rmtree(app_old, ignore_errors=True)
    else:
        recover_interrupted_swap(install_root)
        if app_new.exists():
            shutil.rmtree(app_new)
        shutil.copytree(staged_new_app, app_new)

    had_existing = app_dir.exists()
    if had_existing:
        app_dir.replace(app_old)
    try:
        app_new.replace(app_dir)
    except Exception:
        if had_existing and app_old.exists() and not app_dir.exists():
            app_old.replace(app_dir)
        raise
    if app_old.exists():
        shutil.rmtree(app_old, ignore_errors=True)


def _default_pg_dump_and_verify(dump_path: Path, db_url: str) -> None:
    from backend.local.backup import _pg_env_and_db, _verify_pg_dump_with_pg_restore_list

    pg_env, _ = _pg_env_and_db(db_url)
    pg_dump_bin = resolve_pg_bin("pg_dump")
    dump_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dump = dump_path.with_name(f".{dump_path.name}.tmp")
    proc = subprocess.run(
        [pg_dump_bin, "--format=custom", "--no-owner", "--no-privileges", f"--file={tmp_dump}"],
        env=pg_env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        tmp_dump.unlink(missing_ok=True)
        raise UpdatePreconditionError(
            f"فشل أخذ نسخة الأمان قبل التحديث؛ تم إيقاف التحديث قبل أي تعديل: {proc.stderr.strip()}"
        )
    tmp_dump.replace(dump_path)
    _verify_pg_dump_with_pg_restore_list(dump_path, pg_env=pg_env)


def perform_update(
    *,
    install_root: Path,
    data_dir: Path,
    staged_new_app: Path,
    system_database_url: str,
    stop_service_fn: Callable[[], None],
    start_service_fn: Callable[[], None],
    run_migrations_fn: Callable[[], None],
    health_check_fn: Callable[[], bool],
    release_date: datetime | None = None,
    public_key_b64: str | None = None,
    disk_usage_fn: Callable[[Path], object] | None = None,
    pg_dump_fn: Callable[[Path, str], None] | None = None,
) -> dict:
    """Execute the complete Local Edition v1 update sequence (no zero-touch auto-rollback)."""
    install_root = Path(install_root).resolve()
    data_dir = Path(data_dir).resolve()
    env_file = data_dir / "config" / ".env"
    license_file = data_dir / "config" / "license.dlic"
    rollback_dir = data_dir / "rollback"

    if not env_file.is_file():
        raise UpdatePreconditionError(f"ملف الإعدادات {env_file} غير موجود.")

    env_sha_before = _sha256_file(env_file)
    check_update_eligibility(license_file, release_date=release_date, public_key_b64=public_key_b64)
    free_bytes, required_bytes = check_disk_space_for_update(data_dir, disk_usage_fn=disk_usage_fn)

    stop_service_fn()

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    pre_dump = rollback_dir / f"pre_update_{ts}.dump"
    prev_app = rollback_dir / "prev_app"

    (pg_dump_fn or _default_pg_dump_and_verify)(pre_dump, system_database_url)

    app_dir = install_root / "app"
    if prev_app.exists():
        shutil.rmtree(prev_app)
    if app_dir.is_dir():
        shutil.copytree(app_dir, prev_app)

    meta_file = rollback_dir / "last_update.json"
    meta_file.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "pre_update_dump": str(pre_dump),
                "prev_app_dir": str(prev_app),
                "env_sha256": env_sha_before,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    atomic_swap_app(install_root, staged_new_app)

    if _sha256_file(env_file) != env_sha_before:
        raise UpdatePreconditionError("CRITICAL: config/.env changed unexpectedly during update!")

    try:
        run_migrations_fn()
        start_service_fn()
        if not health_check_fn():
            raise RuntimeError("فشل فحص الحالة /api/v1/health بعد بدء الخدمة.")
    except Exception as exc:
        raise UpdatePreconditionError(
            f"فشل التحديث بعد أخذ النسخة الاحتياطية: {exc}\n"
            "للتراجع الفوري قبل بدء العمل على الإصدار الجديد، شغّل اختصار rollback_last_update.cmd."
        ) from exc

    if _sha256_file(env_file) != env_sha_before:
        raise UpdatePreconditionError("CRITICAL: config/.env changed unexpectedly after migrations!")

    return {
        "updated": True,
        "free_bytes": free_bytes,
        "required_bytes": required_bytes,
        "pre_update_dump": str(pre_dump),
        "env_sha256": env_sha_before,
    }


def rollback_last_update(
    *,
    install_root: Path,
    data_dir: Path,
    system_database_url: str,
    stop_service_fn: Callable[[], None],
    start_service_fn: Callable[[], None],
    restore_db_fn: Callable[[Path, str], None] | None = None,
    health_check_fn: Callable[[], bool] | None = None,
) -> dict:
    """Manual rollback valid immediately after a failed update."""
    install_root = Path(install_root).resolve()
    data_dir = Path(data_dir).resolve()
    rollback_dir = data_dir / "rollback"
    meta_file = rollback_dir / "last_update.json"
    env_file = data_dir / "config" / ".env"

    if not meta_file.is_file():
        raise UpdatePreconditionError("لا توجد بيانات تراجع مسجلة (rollback/last_update.json غير موجود).")

    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    pre_dump = Path(meta["pre_update_dump"])
    prev_app = Path(meta["prev_app_dir"])
    if not pre_dump.is_file():
        raise UpdatePreconditionError(f"ملف النسخة الاحتياطية السابقة غير موجود: {pre_dump}")
    if not prev_app.is_dir():
        raise UpdatePreconditionError(f"مجلد التطبيق السابق غير موجود: {prev_app}")

    env_sha_before = _sha256_file(env_file) if env_file.is_file() else ""
    stop_service_fn()

    atomic_swap_app(install_root, prev_app)

    if restore_db_fn is not None:
        restore_db_fn(pre_dump, system_database_url)
    else:
        from backend.local.backup import _replace_database_with_dump

        _replace_database_with_dump(pre_dump, system_database_url)

    if env_file.is_file() and _sha256_file(env_file) != env_sha_before:
        raise UpdatePreconditionError("CRITICAL: config/.env changed during rollback!")

    start_service_fn()
    if health_check_fn is not None and not health_check_fn():
        raise UpdatePreconditionError("فشل فحص الصحة بعد التراجع عن التحديث.")

    return {
        "rolled_back": True,
        "restored_dump": str(pre_dump),
    }


def _windows_service_ctrl(service_name: str, action: str) -> None:
    subprocess.run(["sc.exe", action, service_name], check=False)


def main(argv: list[str] | None = None) -> int:
    from backend.core.env_loader import load_dentix_env

    load_dentix_env()

    parser = argparse.ArgumentParser(description="DENTIX Local Edition update & rollback manager")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rb = sub.add_parser("rollback", help="Roll back immediately after a failed update")
    p_rb.add_argument("--install-root", default=r"C:\Program Files\DENTIX")
    p_rb.add_argument("--data-dir", default=os.getenv("DENTIX_DATA_DIR", r"C:\ProgramData\DENTIX"))

    args = parser.parse_args(argv)
    if args.cmd == "rollback":
        sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
        if not sys_url:
            raise SystemExit("SYSTEM_DATABASE_URL is required (set DENTIX_ENV_FILE)")
        rollback_last_update(
            install_root=Path(args.install_root),
            data_dir=Path(args.data_dir),
            system_database_url=sys_url,
            stop_service_fn=lambda: _windows_service_ctrl("DentixApp", "stop"),
            start_service_fn=lambda: _windows_service_ctrl("DentixApp", "start"),
        )
        print("Rollback completed successfully.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
