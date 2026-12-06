"""Server-PC CLI for verifying, staging, and optionally applying a local `.dbak` restore."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from backend.core.env_loader import load_dentix_env

load_dentix_env()

from backend.local.backup import (  # noqa: E402
    apply_pending_restore_if_present,
    stage_restore,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify and stage (or immediately apply) a DENTIX Local Edition backup (.dbak)"
    )
    parser.add_argument("bundle", help="Path to the .dbak backup file")
    parser.add_argument(
        "--recovery-key",
        default=None,
        help="Optional Backup Encryption Key from Recovery Sheet (needed when restoring on a new PC)",
    )
    parser.add_argument(
        "--apply-now",
        action="store_true",
        help="Apply restore immediately instead of waiting for next service restart (service MUST be stopped first)",
    )
    args = parser.parse_args(argv)

    bundle_path = Path(args.bundle).expanduser().resolve()
    marker = stage_restore(bundle_path, recovery_key_b64=args.recovery_key)
    print(
        f"Staged restore successfully: schema={marker['manifest']['alembic_revision']} "
        f"({marker['schema_compatibility']})"
    )

    if args.apply_now:
        apply_pending_restore_if_present()
        from backend.local.startup import run_preflight_with_system_url

        run_preflight_with_system_url()
        print("Applied restore and ran migrations successfully.")
    else:
        print("Restart DentixApp service to complete restore before app startup.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
