"""Server-PC CLI to reset the clinic owner password and unlock the account."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from typing import Callable

from fastapi import HTTPException
from sqlalchemy import func, select

from backend.core.env_loader import load_dentix_env

load_dentix_env()


def is_local_admin() -> bool:
    """Verify administrator privileges on the host OS."""
    if os.name == "nt":
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


async def reset_owner_password_async(
    new_password: str,
    *,
    username: str | None = None,
) -> str:
    """Reset the clinic owner (role='admin') password, unlock account, revoke sessions."""
    from backend import auth, database, models
    from backend.routers.auth.dependencies import validate_password
    from backend.services.auth_service import AuthService

    async with database.system_session_scope() as db:
        query = (
            select(models.User)
            .where(
                models.User.role == "admin",
                models.User.is_deleted == False,  # noqa: E712
            )
            .order_by(models.User.id.asc())
        )
        if username:
            query = query.where(func.lower(models.User.username) == username.strip().lower())

        owner = (await db.execute(query)).scalars().first()
        if owner is None:
            raise RuntimeError(
                "Clinic owner account (role='admin') was not found."
            )

        validate_password(new_password, username=owner.username)
        owner.hashed_password = auth.get_password_hash(new_password)
        owner.account_locked_until = None
        owner.failed_login_attempts = 0
        owner.is_active = True

        await AuthService.revoke_all_user_sessions(db, owner.id, commit=False)
        await db.commit()
        return owner.username


def main(
    argv: list[str] | None = None,
    *,
    admin_checker: Callable[[], bool] | None = None,
    password_prompt: Callable[[str], str] | None = None,
) -> int:
    load_dentix_env()

    parser = argparse.ArgumentParser(
        description="Reset DENTIX Local Edition clinic owner password (server PC only)."
    )
    parser.add_argument("--username", help="Specific clinic owner username (optional).")
    parser.add_argument("--password", help="New password (avoid on shared terminals; prompts if omitted).")
    parser.add_argument(
        "--allow-non-admin",
        action="store_true",
        help="Skip OS admin check (for local development/testing only).",
    )
    args = parser.parse_args(argv)

    check_admin = admin_checker or is_local_admin
    if not args.allow_non_admin and not check_admin():
        print(
            "ERROR: Administrator privileges are required to reset the owner password.",
            file=sys.stderr,
        )
        return 1

    prompt_fn = password_prompt or getpass.getpass
    if args.password is not None:
        pwd = args.password
    else:
        pwd1 = prompt_fn("New owner password: ")
        pwd2 = prompt_fn("Confirm new owner password: ")
        if pwd1 != pwd2:
            print("ERROR: Passwords do not match.", file=sys.stderr)
            return 1
        pwd = pwd1

    try:
        updated_user = asyncio.run(
            reset_owner_password_async(pwd, username=args.username)
        )
    except HTTPException as exc:
        print(f"ERROR: Password rejected: {exc.detail}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"OK: Password reset and account unlocked for '{updated_user}'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
