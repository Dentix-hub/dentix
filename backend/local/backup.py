"""Offline encrypted backup bundles (.dbak), retention, off-disk sync, and staged restore."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from typing import Literal
from urllib.parse import quote, unquote

from alembic.config import Config
from alembic.script import ScriptDirectory
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.core.config import APP_VERSION
from backend.local.licensing.policy import get_installation_id, get_local_data_dir
from backend.local.state import get_local_setting_sync, set_local_setting_sync
from backend.services.file_service import get_upload_root

logger = logging.getLogger("dentix.local.backup")

LOCAL_BUNDLE_MAGIC = b"DENTIX-LOCAL-BUNDLE-V1\x00"
OFFDISK_OVERDUE_DAYS = 7
DEFAULT_KEEP_DAILY = 14
DEFAULT_KEEP_WEEKLY = 4


class BackupRestoreError(RuntimeError):
    """Raised on corrupt, tampered, or invalid backup/restore bundles."""


class NewerSchemaRestoreError(BackupRestoreError):
    """Raised when attempting to restore a bundle created by a newer schema version."""


@dataclass(frozen=True)
class VerifiedBundleInfo:
    format_version: str
    app_version: str
    alembic_revision: str
    created_at: str
    schema_compatibility: Literal["exact", "older"]
    encryption_key: str
    installation_id: str
    manifest: dict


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


def get_backup_output_dir() -> Path:
    configured = os.getenv("BACKUP_OUTPUT_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return get_local_data_dir() / "backups" / "local"


def get_rollback_dir() -> Path:
    return get_local_data_dir() / "rollback"


def decode_backup_key(override_key_b64: str | None = None) -> bytes:
    encoded = (override_key_b64 or os.getenv("DENTIX_BACKUP_ENCRYPTION_KEY", "")).strip()
    if not encoded:
        raise BackupRestoreError(
            "مفتاح تشفير النسخ الاحتياطي DENTIX_BACKUP_ENCRYPTION_KEY غير مضبوط."
        )
    try:
        key = base64.urlsafe_b64decode(encoded)
    except Exception as exc:
        raise BackupRestoreError("مفتاح التشفير غير صالح (Base64 URL-safe مطلوب).") from exc
    if len(key) != 32:
        raise BackupRestoreError("مفتاح التشفير يجب أن يكون 32 بايت بالضبط.")
    return key


def calculate_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def calculate_sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _normalize_pg_url(db_url: str) -> str:
    clean = db_url.strip().strip("'").strip('"')
    if clean.startswith("postgres://"):
        clean = clean.replace("postgres://", "postgresql://", 1)
    clean = clean.replace("postgresql+asyncpg://", "postgresql://", 1)
    return clean


def _pg_env_and_db(db_url: str) -> tuple[dict[str, str], str]:
    normalized = _normalize_pg_url(db_url)
    url = make_url(normalized)
    if url.get_backend_name() != "postgresql":
        raise BackupRestoreError(
            f"النسخ الاحتياطي المحلي يدعم PostgreSQL فقط (المُعطى: {url.get_backend_name()})."
        )
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": url.host or "127.0.0.1",
            "PGPORT": str(url.port or 5432),
            "PGDATABASE": url.database or "",
            "PGUSER": url.username or "",
            "PGPASSWORD": url.password or "",
        }
    )
    return env, (url.database or "")


def _resolve_database_url(database_url: str | None = None) -> str:
    chosen = (
        (database_url or "").strip()
        or os.getenv("BACKUP_SOURCE_DATABASE_URL", "").strip()
        or os.getenv("SYSTEM_DATABASE_URL", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
    )
    if not chosen:
        raise BackupRestoreError("لم يتم ضبط رابط قاعدة البيانات SYSTEM_DATABASE_URL أو DATABASE_URL.")
    return chosen


def _get_alembic_script_directory() -> ScriptDirectory:
    ini_path = Path(__file__).resolve().parents[1] / "alembic.ini"
    if not ini_path.is_file():
        ini_path = Path(__file__).resolve().parents[2] / "alembic.ini"
    cfg = Config(str(ini_path))
    return ScriptDirectory.from_config(cfg)


def check_bundle_schema_compatibility(bundle_rev: str) -> Literal["exact", "older"]:
    """Allow exact or ancestor schema revisions; refuse revisions newer than installed app."""
    clean_rev = (bundle_rev or "").strip()
    if not clean_rev:
        raise BackupRestoreError("ملف النسخة الاحتياطية لا يحتوي على رقم إصدار قاعدة البيانات (Alembic).")
    script_dir = _get_alembic_script_directory()
    heads = set(script_dir.get_heads())
    if clean_rev in heads:
        return "exact"
    known_ancestors = {rev.revision for rev in script_dir.iterate_revisions("heads", "base")}
    if clean_rev in known_ancestors:
        return "older"
    raise NewerSchemaRestoreError(
        f"هذه النسخة الاحتياطية من إصدار أحدث من DENTIX ({clean_rev}). "
        "يرجى تثبيت الإصدار الأحدث من DENTIX أولاً قبل الاستعادة."
    )


def _read_pg_alembic_revision(db_url: str) -> str:
    normalized = _normalize_pg_url(db_url)
    engine = create_engine(normalized)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            if not rev:
                raise BackupRestoreError("جدول alembic_version فارغ في قاعدة البيانات.")
            return str(rev).strip()
    finally:
        engine.dispose()


def _verify_pg_dump_with_pg_restore_list(dump_path: Path, pg_env: dict[str, str] | None = None) -> None:
    pg_restore = resolve_pg_bin("pg_restore")
    if not dump_path.is_file() or dump_path.stat().st_size == 0:
        raise BackupRestoreError("ملف قاعدة البيانات داخل النسخة الاحتياطية مفقود أو فارغ.")
    proc = subprocess.run(
        [pg_restore, "--list", str(dump_path)],
        env=pg_env or os.environ.copy(),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise BackupRestoreError(
            f"فشل التحقق من سلامة قاعدة البيانات عبر pg_restore --list: {proc.stderr.strip()}"
        )


def _archive_uploads_directory(upload_root: Path, dest_targz: Path) -> None:
    with tarfile.open(dest_targz, "w:gz") as tf:
        if upload_root.is_dir():
            for path in sorted(upload_root.rglob("*")):
                if path.name.startswith("uploads.pre_restore."):
                    continue
                rel = path.relative_to(upload_root)
                tf.add(path, arcname=rel.as_posix(), recursive=False)


def _extract_uploads_tar_safely(targz_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_dir.resolve()
    with tarfile.open(targz_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise BackupRestoreError("أرشيف المرفقات يحتوي على روابط غير آمنة.")
            target = (root_resolved / member.name).resolve()
            try:
                target.relative_to(root_resolved)
            except ValueError as exc:
                raise BackupRestoreError("محاولة تخطي مسار المرفقات أثناء الاستعادة.") from exc
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise BackupRestoreError(f"تعذر قراءة الملف {member.name} من أرشيف المرفقات.")
                with extracted, target.open("wb") as out_fh:
                    shutil.copyfileobj(extracted, out_fh)


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp")
    shutil.copyfile(src, tmp)
    tmp.replace(dst)


def create_local_backup(
    output_dir: Path | None = None,
    database_url: str | None = None,
    *,
    retention: bool = True,
    copy_offdisk: bool = True,
    now: datetime | None = None,
    upload_root: Path | None = None,
) -> Path:
    """Create a verified, AES-256-GCM encrypted `.dbak` bundle + metadata sidecar."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    target_dir = Path(output_dir).expanduser().resolve() if output_dir else get_backup_output_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    db_url = _resolve_database_url(database_url)
    pg_env, _db_name = _pg_env_and_db(db_url)
    key = decode_backup_key()
    uploads_dir = Path(upload_root).resolve() if upload_root else get_upload_root()
    timestamp = current.strftime("%Y%m%d_%H%M%SZ")
    bundle_name = f"dentix_local_{timestamp}.dbak"
    sidecar_name = f"dentix_local_{timestamp}.manifest.json"
    bundle_path = target_dir / bundle_name
    sidecar_path = target_dir / sidecar_name

    # Avoid filename collision if called twice in the same second
    if bundle_path.exists():
        suffix = current.strftime("%f")
        bundle_name = f"dentix_local_{timestamp}_{suffix}.dbak"
        sidecar_name = f"dentix_local_{timestamp}_{suffix}.manifest.json"
        bundle_path = target_dir / bundle_name
        sidecar_path = target_dir / sidecar_name

    pg_dump_bin = resolve_pg_bin("pg_dump")

    with tempfile.TemporaryDirectory(prefix="dentix_local_bak_") as tmp_str:
        work_dir = Path(tmp_str)
        dump_path = work_dir / "database.dump"
        uploads_tar = work_dir / "uploads.tar.gz"
        secrets_path = work_dir / "secrets.json"
        manifest_inner_path = work_dir / "manifest.json"
        bundle_tar_path = work_dir / "bundle.tar"

        proc = subprocess.run(
            [
                pg_dump_bin,
                "--format=custom",
                "--no-owner",
                "--no-privileges",
                f"--file={dump_path}",
            ],
            env=pg_env,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise BackupRestoreError(f"فشل pg_dump: {proc.stderr.strip()}")
        _verify_pg_dump_with_pg_restore_list(dump_path, pg_env=pg_env)

        alembic_rev = _read_pg_alembic_revision(db_url)
        _archive_uploads_directory(uploads_dir, uploads_tar)

        secrets_payload = {
            "encryption_key": os.getenv("ENCRYPTION_KEY", "").strip(),
            "installation_id": get_installation_id(),
        }
        secrets_path.write_text(json.dumps(secrets_payload, ensure_ascii=False), encoding="utf-8")

        files_meta = {}
        for part in (dump_path, uploads_tar, secrets_path):
            raw_bytes = part.read_bytes()
            files_meta[part.name] = {
                "size_bytes": len(raw_bytes),
                "sha256": calculate_sha256_bytes(raw_bytes),
            }

        inner_manifest = {
            "format_version": "local-v1",
            "app_version": APP_VERSION,
            "alembic_revision": alembic_rev,
            "created_at": current.isoformat(),
            "database_engine": "postgresql",
            "files": files_meta,
        }
        manifest_inner_path.write_text(
            json.dumps(inner_manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with tarfile.open(bundle_tar_path, "w") as tf:
            for member_path in (dump_path, uploads_tar, secrets_path, manifest_inner_path):
                tf.add(member_path, arcname=member_path.name)

        nonce = os.urandom(12)
        encrypted = AESGCM(key).encrypt(nonce, bundle_tar_path.read_bytes(), LOCAL_BUNDLE_MAGIC)

    tmp_bundle = bundle_path.with_name(f".{bundle_path.name}.tmp")
    tmp_bundle.write_bytes(LOCAL_BUNDLE_MAGIC + nonce + encrypted)
    tmp_bundle.replace(bundle_path)

    sidecar_data = {
        "format_version": "local-v1",
        "app_version": APP_VERSION,
        "alembic_revision": alembic_rev,
        "created_at": current.isoformat(),
        "bundle_file": bundle_path.name,
        "size_bytes": bundle_path.stat().st_size,
        "sha256": calculate_sha256_file(bundle_path),
        "encrypted": True,
        "cipher": "AES-256-GCM",
        "key_id": os.getenv("DENTIX_BACKUP_KEY_ID", "local-v1")[:120],
    }
    tmp_sidecar = sidecar_path.with_name(f".{sidecar_path.name}.tmp")
    tmp_sidecar.write_text(json.dumps(sidecar_data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_sidecar.replace(sidecar_path)

    if copy_offdisk:
        _copy_to_secondary_dir(bundle_path, sidecar_path, current)

    if retention:
        prune_local_backups(target_dir, now=current)

    return bundle_path


def _copy_to_secondary_dir(bundle_path: Path, sidecar_path: Path, current: datetime) -> bool:
    secondary_raw = (get_local_setting_sync("local.backup_secondary_dir") or "").strip()
    if not secondary_raw:
        return False
    secondary_dir = Path(secondary_raw).expanduser()
    try:
        secondary_dir.mkdir(parents=True, exist_ok=True)
        _atomic_copy_file(bundle_path, secondary_dir / bundle_path.name)
        _atomic_copy_file(sidecar_path, secondary_dir / sidecar_path.name)
        set_local_setting_sync(
            "local.last_offdisk_backup_at",
            current.isoformat(),
            "Timestamp of the most recent copy to secondary off-disk backup location",
        )
        return True
    except Exception as exc:
        logger.warning(
            "[LOCAL_BACKUP] Failed to copy backup to secondary dir %s: %s",
            secondary_dir,
            exc,
        )
        return False


def _backup_timestamp(bundle_path: Path) -> datetime:
    sidecar = bundle_path.with_name(bundle_path.name.removesuffix(".dbak") + ".manifest.json")
    if sidecar.is_file():
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            raw_dt = data.get("created_at")
            if raw_dt:
                dt = datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except Exception:
            pass
    stem = bundle_path.name.removeprefix("dentix_local_").removesuffix(".dbak")
    for fmt in ("%Y%m%d_%H%M%SZ", "%Y%m%d_%H%M%SZ_%f"):
        try:
            return datetime.strptime(stem, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return datetime.fromtimestamp(bundle_path.stat().st_mtime, tz=timezone.utc)


def prune_local_backups(
    output_dir: Path,
    *,
    keep_daily: int = DEFAULT_KEEP_DAILY,
    keep_weekly: int = DEFAULT_KEEP_WEEKLY,
    now: datetime | None = None,
) -> list[Path]:
    """Retain the latest backup per day (last 14 days) + per week (last 4 weeks); delete older ones."""
    del now
    if not output_dir.is_dir():
        return []

    bundles = sorted(
        output_dir.glob("*.dbak"),
        key=lambda p: (_backup_timestamp(p), p.name),
        reverse=True,
    )
    if not bundles:
        return []

    keep: set[Path] = set()
    kept_days: set[tuple[int, int, int]] = set()
    kept_weeks: set[tuple[int, int]] = set()

    for path in bundles:
        ts = _backup_timestamp(path)
        day_key = (ts.year, ts.month, ts.day)
        iso_year, iso_week, _ = ts.isocalendar()
        week_key = (iso_year, iso_week)
        if day_key not in kept_days and len(kept_days) < keep_daily:
            kept_days.add(day_key)
            keep.add(path)
        if week_key not in kept_weeks and len(kept_weeks) < keep_weekly:
            kept_weeks.add(week_key)
            keep.add(path)

    deleted: list[Path] = []
    for path in bundles:
        if path in keep:
            continue
        sidecar = path.with_name(path.name.removesuffix(".dbak") + ".manifest.json")
        path.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)
        deleted.append(path)
    return deleted


def list_local_backups(output_dir: Path | None = None) -> list[dict]:
    target_dir = Path(output_dir).expanduser().resolve() if output_dir else get_backup_output_dir()
    if not target_dir.is_dir():
        return []

    entries: list[dict] = []
    for bundle_path in sorted(
        target_dir.glob("*.dbak"),
        key=lambda p: (_backup_timestamp(p), p.name),
        reverse=True,
    ):
        sidecar_path = bundle_path.with_name(
            bundle_path.name.removesuffix(".dbak") + ".manifest.json"
        )
        meta: dict = {}
        if sidecar_path.is_file():
            try:
                meta = json.loads(sidecar_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        entries.append(
            {
                "filename": bundle_path.name,
                "size_bytes": bundle_path.stat().st_size,
                "created_at": meta.get("created_at") or _backup_timestamp(bundle_path).isoformat(),
                "app_version": meta.get("app_version"),
                "alembic_revision": meta.get("alembic_revision"),
                "sha256": meta.get("sha256"),
            }
        )
    return entries


def get_offdisk_backup_status(now: datetime | None = None) -> dict:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    secondary_dir = (get_local_setting_sync("local.backup_secondary_dir") or "").strip() or None
    last_raw = (get_local_setting_sync("local.last_offdisk_backup_at") or "").strip() or None
    setup_raw = (get_local_setting_sync("local.setup_completed_at") or "").strip() or None

    days_since: float | None = None
    overdue = False
    threshold = timedelta(days=OFFDISK_OVERDUE_DAYS)

    if last_raw:
        try:
            last_dt = datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed = max(current - last_dt, timedelta(0))
            days_since = round(elapsed.total_seconds() / 86400.0, 2)
            overdue = elapsed > threshold
        except Exception:
            overdue = True
    elif setup_raw:
        try:
            setup_dt = datetime.fromisoformat(setup_raw.replace("Z", "+00:00"))
            if setup_dt.tzinfo is None:
                setup_dt = setup_dt.replace(tzinfo=timezone.utc)
            elapsed = max(current - setup_dt, timedelta(0))
            days_since = round(elapsed.total_seconds() / 86400.0, 2)
            overdue = elapsed > threshold
        except Exception:
            overdue = False

    return {
        "secondary_dir": secondary_dir,
        "last_offdisk_backup_at": last_raw,
        "days_since_offdisk": days_since,
        "overdue": overdue,
    }


def verify_bundle(
    bundle_path: Path,
    *,
    recovery_key_b64: str | None = None,
    extract_dir: Path | None = None,
) -> VerifiedBundleInfo:
    """Decrypt, validate checksums, run pg_restore --list, and enforce schema compatibility."""
    if not bundle_path.is_file():
        raise BackupRestoreError("ملف النسخة الاحتياطية غير موجود.")
    payload = bundle_path.read_bytes()
    if not payload.startswith(LOCAL_BUNDLE_MAGIC) or len(payload) <= len(LOCAL_BUNDLE_MAGIC) + 12:
        raise BackupRestoreError("تنسيق ملف النسخة الاحتياطية غير صالح (.dbak).")

    key = decode_backup_key(recovery_key_b64)
    offset = len(LOCAL_BUNDLE_MAGIC)
    nonce = payload[offset : offset + 12]
    ciphertext = payload[offset + 12 :]
    try:
        tar_bytes = AESGCM(key).decrypt(nonce, ciphertext, LOCAL_BUNDLE_MAGIC)
    except Exception as exc:
        raise BackupRestoreError(
            "تعذر فك تشفير النسخة الاحتياطية: مفتاح التشفير غير صحيح أو الملف تالف."
        ) from exc

    required = {"manifest.json", "database.dump", "uploads.tar.gz", "secrets.json"}
    members_data: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile() or "/" in member.name or "\\" in member.name:
                    continue
                if member.name in required:
                    fh = tf.extractfile(member)
                    if fh is not None:
                        members_data[member.name] = fh.read()
    except tarfile.TarError as exc:
        raise BackupRestoreError("الأرشيف الداخلي للنسخة الاحتياطية تالف.") from exc

    missing = sorted(required - set(members_data.keys()))
    if missing:
        raise BackupRestoreError(f"ملفات مفقودة داخل النسخة الاحتياطية: {', '.join(missing)}")

    try:
        manifest = json.loads(members_data["manifest.json"].decode("utf-8"))
        secrets_obj = json.loads(members_data["secrets.json"].decode("utf-8"))
    except Exception as exc:
        raise BackupRestoreError("بيانات التعريف الداخلية في النسخة الاحتياطية تالفة.") from exc

    if manifest.get("format_version") != "local-v1":
        raise BackupRestoreError("إصدار حزمة النسخة الاحتياطية غير مدعوم.")

    files_meta = manifest.get("files") or {}
    for name in ("database.dump", "uploads.tar.gz", "secrets.json"):
        expected = (files_meta.get(name) or {}).get("sha256")
        if not expected or calculate_sha256_bytes(members_data[name]) != expected:
            raise BackupRestoreError(f"فشل التحقق من بصمة SHA-256 للملف '{name}'.")

    compat = check_bundle_schema_compatibility(manifest.get("alembic_revision", ""))

    # Verify pg_restore --list on extracted dump
    if extract_dir is not None:
        extract_dir.mkdir(parents=True, exist_ok=True)
        for name, content in members_data.items():
            (extract_dir / name).write_bytes(content)
        dump_to_check = extract_dir / "database.dump"
        _verify_pg_dump_with_pg_restore_list(dump_to_check)
    else:
        with tempfile.TemporaryDirectory(prefix="dentix_verify_") as tmp_str:
            dump_tmp = Path(tmp_str) / "database.dump"
            dump_tmp.write_bytes(members_data["database.dump"])
            _verify_pg_dump_with_pg_restore_list(dump_tmp)

    return VerifiedBundleInfo(
        format_version=str(manifest["format_version"]),
        app_version=str(manifest.get("app_version", "")),
        alembic_revision=str(manifest["alembic_revision"]),
        created_at=str(manifest.get("created_at", "")),
        schema_compatibility=compat,
        encryption_key=str(secrets_obj.get("encryption_key", "")),
        installation_id=str(secrets_obj.get("installation_id", "")),
        manifest=manifest,
    )


def stage_restore(
    bundle_path: Path,
    *,
    recovery_key_b64: str | None = None,
    rollback_dir: Path | None = None,
) -> dict:
    """Verify `.dbak` bundle and stage it atomically for startup execution."""
    verified = verify_bundle(bundle_path, recovery_key_b64=recovery_key_b64)
    rb_dir = Path(rollback_dir).resolve() if rollback_dir else get_rollback_dir()
    rb_dir.mkdir(parents=True, exist_ok=True)

    staged_bundle = rb_dir / "staged_restore.dbak"
    pending_marker = rb_dir / "pending_restore.json"
    _atomic_copy_file(bundle_path, staged_bundle)
    try:
        os.chmod(staged_bundle, 0o600)
    except OSError:
        pass

    marker_payload = {
        "staged_at": datetime.now(timezone.utc).isoformat(),
        "bundle_path": str(staged_bundle),
        "bundle_sha256": calculate_sha256_file(staged_bundle),
        "manifest": verified.manifest,
        "schema_compatibility": verified.schema_compatibility,
        "recovery_key_b64": (recovery_key_b64 or "").strip() or None,
    }
    tmp_marker = pending_marker.with_name(".pending_restore.json.tmp")
    tmp_marker.write_text(json.dumps(marker_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_marker.replace(pending_marker)
    try:
        os.chmod(pending_marker, 0o600)
    except OSError:
        pass
    return marker_payload


def _update_env_file_encryption_key(env_file: Path | None, new_key: str) -> None:
    if not new_key:
        return
    os.environ["ENCRYPTION_KEY"] = new_key
    if env_file is None or not env_file.is_file():
        return
    lines = env_file.read_text(encoding="utf-8").splitlines(keepends=True)
    updated: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith("#") and stripped.startswith("ENCRYPTION_KEY="):
            ending = "\n" if line.endswith("\n") else ""
            updated.append(f"ENCRYPTION_KEY={new_key}{ending}")
            replaced = True
        else:
            updated.append(line)
    if not replaced:
        if updated and not updated[-1].endswith("\n"):
            updated[-1] = updated[-1] + "\n"
        updated.append(f"ENCRYPTION_KEY={new_key}\n")
    tmp_env = env_file.with_name(f".{env_file.name}.tmp")
    tmp_env.write_text("".join(updated), encoding="utf-8")
    tmp_env.replace(env_file)


def _wipe_public_schema_objects(conn) -> None:
    """Drop all tables, views, sequences, routines, and enums in `public` without requiring schema ownership."""
    conn.execute(
        text(
            """
            DO $$
            DECLARE
                r RECORD;
            BEGIN
                FOR r IN (SELECT matviewname FROM pg_matviews WHERE schemaname = 'public') LOOP
                    EXECUTE 'DROP MATERIALIZED VIEW IF EXISTS public.' || quote_ident(r.matviewname) || ' CASCADE';
                END LOOP;
                FOR r IN (SELECT viewname FROM pg_views WHERE schemaname = 'public') LOOP
                    EXECUTE 'DROP VIEW IF EXISTS public.' || quote_ident(r.viewname) || ' CASCADE';
                END LOOP;
                FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname = 'public') LOOP
                    EXECUTE 'DROP TABLE IF EXISTS public.' || quote_ident(r.tablename) || ' CASCADE';
                END LOOP;
                FOR r IN (SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = 'public') LOOP
                    EXECUTE 'DROP SEQUENCE IF EXISTS public.' || quote_ident(r.sequence_name) || ' CASCADE';
                END LOOP;
                FOR r IN (
                    SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS args, p.prokind
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'public'
                      AND NOT EXISTS (
                          SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e'
                      )
                ) LOOP
                    IF r.prokind = 'p' THEN
                        EXECUTE 'DROP PROCEDURE IF EXISTS public.' || quote_ident(r.proname) || '(' || r.args || ') CASCADE';
                    ELSE
                        EXECUTE 'DROP FUNCTION IF EXISTS public.' || quote_ident(r.proname) || '(' || r.args || ') CASCADE';
                    END IF;
                END LOOP;
                FOR r IN (
                    SELECT t.typname
                    FROM pg_type t
                    JOIN pg_namespace n ON n.oid = t.typnamespace
                    WHERE n.nspname = 'public' AND t.typtype IN ('e', 'c', 'd')
                ) LOOP
                    EXECUTE 'DROP TYPE IF EXISTS public.' || quote_ident(r.typname) || ' CASCADE';
                END LOOP;
            END
            $$;
            """
        )
    )


def _replace_database_with_dump(dump_path: Path, db_url: str) -> None:
    pg_env, db_name = _pg_env_and_db(db_url)
    normalized = _normalize_pg_url(db_url)
    pg_restore_bin = resolve_pg_bin("pg_restore")

    # Terminate active pooled connections and clean public objects safely
    engine = create_engine(normalized, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                )
            )
            _wipe_public_schema_objects(conn)
    finally:
        engine.dispose()

    proc = subprocess.run(
        [
            pg_restore_bin,
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--no-privileges",
            f"--dbname={db_name}",
            str(dump_path),
        ],
        env=pg_env,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return

    # Fallback filter if dump came from PG 17 with transaction_timeout preamble on PG 14-16
    if 'unrecognized configuration parameter "transaction_timeout"' in (proc.stderr or ""):
        psql_bin = resolve_pg_bin("psql")
        with tempfile.NamedTemporaryFile(suffix=".sql", delete=False) as raw_f, tempfile.NamedTemporaryFile(
            suffix=".filtered.sql", delete=False
        ) as filt_f:
            raw_sql = Path(raw_f.name)
            filt_sql = Path(filt_f.name)
        try:
            subprocess.run(
                [pg_restore_bin, "--no-owner", "--no-privileges", f"--file={raw_sql}", str(dump_path)],
                env=pg_env,
                check=True,
                capture_output=True,
            )
            with raw_sql.open("rb") as src, filt_sql.open("wb") as dst:
                in_preamble = True
                for line in src:
                    if in_preamble:
                        s = line.strip()
                        if s == b"SET transaction_timeout = 0;":
                            continue
                        if s and not s.startswith((b"--", b"\\restrict ", b"SET ", b"SELECT pg_catalog.set_config(")):
                            in_preamble = False
                    dst.write(line)
            proc2 = subprocess.run(
                [
                    psql_bin,
                    "--no-psqlrc",
                    "--single-transaction",
                    "--set=ON_ERROR_STOP=1",
                    f"--dbname={db_name}",
                    f"--file={filt_sql}",
                ],
                env=pg_env,
                capture_output=True,
                text=True,
            )
            if proc2.returncode == 0:
                return
            raise BackupRestoreError(f"فشلت استعادة قاعدة البيانات: {proc2.stderr.strip()}")
        finally:
            raw_sql.unlink(missing_ok=True)
            filt_sql.unlink(missing_ok=True)

    raise BackupRestoreError(f"فشل pg_restore أثناء الاستعادة: {proc.stderr.strip()}")


def _swap_uploads_atomically(uploads_targz: Path, upload_root: Path) -> None:
    upload_root.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    new_dir = upload_root.with_name(f"{upload_root.name}.new_{ts}")
    old_dir = upload_root.with_name(f"{upload_root.name}.pre_restore_{ts}")
    if new_dir.exists():
        shutil.rmtree(new_dir)
    _extract_uploads_tar_safely(uploads_targz, new_dir)

    had_existing = upload_root.exists()
    if had_existing:
        upload_root.replace(old_dir)
    try:
        new_dir.replace(upload_root)
    except Exception:
        if had_existing and old_dir.exists() and not upload_root.exists():
            old_dir.replace(upload_root)
        raise
    if old_dir.exists():
        shutil.rmtree(old_dir, ignore_errors=True)


def apply_pending_restore_if_present(
    *,
    database_url: str | None = None,
    upload_root: Path | None = None,
    env_file_path: Path | None = None,
    rollback_dir: Path | None = None,
    restore_db_fn=None,
) -> bool:
    """Execute any staged restore before migrations/uvicorn pools start."""
    rb_dir = Path(rollback_dir).resolve() if rollback_dir else get_rollback_dir()
    pending_marker = rb_dir / "pending_restore.json"
    if not pending_marker.is_file():
        return False

    marker = json.loads(pending_marker.read_text(encoding="utf-8"))
    staged_bundle = Path(marker["bundle_path"])
    if not staged_bundle.is_file():
        raise BackupRestoreError("ملف الاستعادة المجدولة غير موجود في مجلد rollback.")
    if calculate_sha256_file(staged_bundle) != marker.get("bundle_sha256"):
        raise BackupRestoreError("تغيرت بصمة ملف الاستعادة المجدولة! تم إيقاف الاستعادة لحماية البيانات.")

    target_db_url = _resolve_database_url(database_url)
    target_uploads = Path(upload_root).resolve() if upload_root else get_upload_root()
    env_target = env_file_path
    if env_target is None:
        raw_env = os.getenv("DENTIX_ENV_FILE", "").strip()
        if raw_env:
            env_target = Path(raw_env).expanduser().resolve()

    pg_env, _db_name = _pg_env_and_db(target_db_url)
    pg_dump_bin = resolve_pg_bin("pg_dump")

    with tempfile.TemporaryDirectory(prefix="dentix_apply_restore_") as tmp_str:
        extract_dir = Path(tmp_str)
        verified = verify_bundle(
            staged_bundle,
            recovery_key_b64=marker.get("recovery_key_b64"),
            extract_dir=extract_dir,
        )

        # 1. Verified pre-restore safety dump before ANY destructive write
        safety_dump = rb_dir / f"pre_restore_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')}.dump"
        tmp_safety = safety_dump.with_name(f".{safety_dump.name}.tmp")
        proc_safety = subprocess.run(
            [pg_dump_bin, "--format=custom", "--no-owner", "--no-privileges", f"--file={tmp_safety}"],
            env=pg_env,
            capture_output=True,
            text=True,
        )
        if proc_safety.returncode != 0:
            tmp_safety.unlink(missing_ok=True)
            raise BackupRestoreError(
                f"فشل إنشاء نسخة الأمان قبل الاستعادة؛ لم يتم تعديل البيانات: {proc_safety.stderr.strip()}"
            )
        tmp_safety.replace(safety_dump)
        _verify_pg_dump_with_pg_restore_list(safety_dump, pg_env=pg_env)

        # 2. Replace PostgreSQL database
        db_restorer = restore_db_fn or _replace_database_with_dump
        db_restorer(extract_dir / "database.dump", target_db_url)

        # 3. Atomically swap uploads/
        _swap_uploads_atomically(extract_dir / "uploads.tar.gz", target_uploads)

        # 4. Update ENCRYPTION_KEY in config/.env + process env
        _update_env_file_encryption_key(env_target, verified.encryption_key)

    # 5. Clear pending staging markers only after full success (safety_dump remains intact!)
    pending_marker.unlink(missing_ok=True)
    staged_bundle.unlink(missing_ok=True)
    logger.info(
        "[LOCAL_RESTORE] Pending restore applied successfully (safety dump retained at %s).",
        safety_dump,
    )
    return True
