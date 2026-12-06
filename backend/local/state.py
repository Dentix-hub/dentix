"""System-settings key/value store helpers for Local Edition state."""

from __future__ import annotations

from sqlalchemy import select

from backend import database, models


def _validate_local_key(key: str) -> str:
    clean = (key or "").strip()
    if not clean.startswith("local."):
        raise ValueError(f"Local setting keys must start with 'local.': got {key!r}")
    return clean


async def get_local_setting(key: str, default: str | None = None) -> str | None:
    """Read a `local.*` setting from `system_settings` via `system_session_scope`."""
    clean_key = _validate_local_key(key)
    async with database.system_session_scope() as db:
        row = (
            await db.execute(
                select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
            )
        ).scalars().first()
        return row.value if row is not None else default


async def set_local_setting(
    key: str,
    value: str,
    description: str | None = None,
) -> None:
    """Upsert a `local.*` setting (`is_public=False`) via `system_session_scope`."""
    clean_key = _validate_local_key(key)
    async with database.system_session_scope() as db:
        row = (
            await db.execute(
                select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
            )
        ).scalars().first()
        if row is None:
            row = models.SystemSetting(
                key=clean_key,
                value=str(value),
                description=description or "DENTIX Local Edition setting",
                is_public=False,
            )
            db.add(row)
        else:
            row.value = str(value)
            row.is_public = False
            if description is not None:
                row.description = description
        await db.commit()


async def delete_local_setting(key: str) -> None:
    """Delete a `local.*` setting if present."""
    clean_key = _validate_local_key(key)
    async with database.system_session_scope() as db:
        row = (
            await db.execute(
                select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
            )
        ).scalars().first()
        if row is not None:
            await db.delete(row)
            await db.commit()


def get_local_setting_sync(key: str, default: str | None = None) -> str | None:
    """Synchronous read from `system_settings` via `sync_system_session_scope`."""
    clean_key = _validate_local_key(key)
    try:
        with database.sync_system_session_scope() as db:
            row = (
                db.execute(
                    select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
                )
            ).scalars().first()
            return row.value if row is not None else default
    except Exception:
        return default


def set_local_setting_sync(
    key: str,
    value: str,
    description: str | None = None,
) -> None:
    """Synchronous upsert into `system_settings` via `sync_system_session_scope`."""
    clean_key = _validate_local_key(key)
    with database.sync_system_session_scope() as db:
        row = (
            db.execute(
                select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
            )
        ).scalars().first()
        if row is None:
            row = models.SystemSetting(
                key=clean_key,
                value=str(value),
                description=description or "DENTIX Local Edition setting",
                is_public=False,
            )
            db.add(row)
        else:
            row.value = str(value)
            row.is_public = False
            if description is not None:
                row.description = description
        db.commit()


def delete_local_setting_sync(key: str) -> None:
    """Synchronous delete from `system_settings` via `sync_system_session_scope`."""
    clean_key = _validate_local_key(key)
    with database.sync_system_session_scope() as db:
        row = (
            db.execute(
                select(models.SystemSetting).where(models.SystemSetting.key == clean_key)
            )
        ).scalars().first()
        if row is not None:
            db.delete(row)
            db.commit()
