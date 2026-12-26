#!/usr/bin/env python3
"""Generate a Groq ZDR provider profile for the DENTIX AI gateway.

The profile binds the configured Groq account/key fingerprint to the verified
ZDR endpoint and model allowlist expected by ``backend.ai.provider_gateway``.
The API key is read from ``GROQ_API_KEY`` and is never printed or written to
the profile; only its SHA-256 fingerprint is stored.

Usage:
    GROQ_API_KEY=... python backend/scripts/generate_groq_provider_profile.py \
        --account-ref org_xxx \
        --output /secure/path/groq-provider-profile.json

After generating, configure the backend environment with:
    EXTERNAL_AI_PHI_MODE=deidentified
    AI_PROVIDER_PROFILE_PATH=<output path>
    AI_PROVIDER_PROFILE_SHA256=<printed digest>
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple
from urllib.parse import urlsplit

DEFAULT_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b")
DEFAULT_VALID_DAYS = 30
RUNTIME_SCOPES = ("chat", "direct_analysis", "scribe", "clinical")

# Conservative placeholders. Replace them with the real limits shown for the
# Groq account; the gateway uses them for capacity accounting.
DEFAULT_LIMITS: Dict[str, int] = {
    "requests_per_minute": 30,
    "requests_per_day": 1000,
    "tokens_per_minute": 8000,
    "tokens_per_day": 200000,
    "max_concurrency": 4,
    "max_output_tokens": 1024,
}


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_endpoint(endpoint: str) -> str:
    clean = (endpoint or "").strip()
    parts = urlsplit(clean)
    if (
        not clean
        or parts.scheme != "https"
        or not parts.hostname
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
        or not parts.path.endswith("/openai/v1/chat/completions")
    ):
        raise ValueError("endpoint must be a Groq HTTPS chat completions URL")
    return clean


def _validate_positive_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def build_profile(
    *,
    api_key: str,
    account_ref: str,
    allowlist: Iterable[str],
    endpoint: str = DEFAULT_ENDPOINT,
    limits: Optional[Mapping[str, int]] = None,
    valid_days: int = DEFAULT_VALID_DAYS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a schema-valid Groq ZDR profile without exposing the API key."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        raise ValueError("GROQ_API_KEY is required")
    if any(sep in clean_key for sep in (",", ";", "\n", "\r")) or " " in clean_key:
        raise ValueError("GROQ_API_KEY must be a single key (no lists or cycling)")

    clean_account_ref = (account_ref or "").strip()
    if not clean_account_ref:
        raise ValueError("account_ref is required")

    models: Tuple[str, ...] = tuple(
        dict.fromkeys(model.strip() for model in allowlist if isinstance(model, str) and model.strip())
    )
    if not models:
        raise ValueError("At least one allowlisted model is required")

    resolved_valid_days = _validate_positive_int(valid_days, field_name="valid_days")
    resolved_limits = {
        name: _validate_positive_int(
            (limits or DEFAULT_LIMITS).get(name, DEFAULT_LIMITS[name]),
            field_name=name,
        )
        for name in DEFAULT_LIMITS
    }

    key_sha256 = hashlib.sha256(clean_key.encode("utf-8")).hexdigest().lower()
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {
        "schema": "dentix-provider-profile/v1",
        "provider": "groq",
        "tier": "free",
        "account_ref": clean_account_ref,
        "status": "VERIFIED_ACTIVE",
        "scope": "chat",
        "allowed_scopes": list(RUNTIME_SCOPES),
        "allowlist": list(models),
        "allowed_endpoint": _validate_endpoint(endpoint),
        "inference_apis_zdr": True,
        "key_sha256": key_sha256,
        "key_sha256_prefix12": key_sha256[:12],
        "verified_at_utc": _utc_iso(current - timedelta(minutes=5)),
        "valid_until_utc": _utc_iso(current + timedelta(days=resolved_valid_days)),
        "limits": resolved_limits,
    }


def write_profile(profile: Mapping[str, Any], output_path: Path, *, force: bool = False) -> Tuple[Path, str]:
    """Write the profile atomically with owner-only permissions; return path and digest."""
    output = output_path.expanduser().resolve()
    if output.exists() and not force:
        raise FileExistsError(f"Refusing to overwrite existing profile: {output} (use --force)")
    raw = (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output.with_name(f".{output.name}.tmp")
    temp_path.write_bytes(raw)
    os.chmod(temp_path, 0o600)
    temp_path.replace(output)
    return output, hashlib.sha256(raw).hexdigest().lower()


def _parse_args(argv: Optional[Iterable[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a Groq ZDR provider profile without printing the API key.",
    )
    parser.add_argument("--output", default="groq-provider-profile.json", help="Profile JSON output path")
    parser.add_argument("--account-ref", default="groq-zdr-account", help="Non-secret Groq account reference")
    parser.add_argument(
        "--model",
        action="append",
        dest="models",
        help="Allowlisted model (repeatable). Defaults to GROQ_FAST_MODEL/GROQ_COMPLEX_MODEL or built-ins.",
    )
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="Verified Groq chat completions endpoint")
    parser.add_argument("--valid-days", type=int, default=DEFAULT_VALID_DAYS, help="Profile validity window")
    parser.add_argument("--rpm", type=int, default=DEFAULT_LIMITS["requests_per_minute"])
    parser.add_argument("--rpd", type=int, default=DEFAULT_LIMITS["requests_per_day"])
    parser.add_argument("--tpm", type=int, default=DEFAULT_LIMITS["tokens_per_minute"])
    parser.add_argument("--tpd", type=int, default=DEFAULT_LIMITS["tokens_per_day"])
    parser.add_argument("--max-concurrency", type=int, default=DEFAULT_LIMITS["max_concurrency"])
    parser.add_argument("--max-output-tokens", type=int, default=DEFAULT_LIMITS["max_output_tokens"])
    parser.add_argument("--force", action="store_true", help="Overwrite an existing profile file")
    parser.add_argument(
        "--print-b64",
        action="store_true",
        help="Also print single-line AI_PROVIDER_PROFILE_B64 for container/Hugging Face Secrets",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = _parse_args(argv)
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        print("GROQ_API_KEY is not set.", file=sys.stderr)
        return 2

    models = args.models or [
        value
        for value in (
            os.getenv("GROQ_FAST_MODEL", "").strip(),
            os.getenv("GROQ_COMPLEX_MODEL", "").strip(),
        )
        if value
    ] or list(DEFAULT_MODELS)

    limits = {
        "requests_per_minute": args.rpm,
        "requests_per_day": args.rpd,
        "tokens_per_minute": args.tpm,
        "tokens_per_day": args.tpd,
        "max_concurrency": args.max_concurrency,
        "max_output_tokens": args.max_output_tokens,
    }

    try:
        profile = build_profile(
            api_key=api_key,
            account_ref=args.account_ref,
            allowlist=models,
            endpoint=args.endpoint,
            limits=limits,
            valid_days=args.valid_days,
        )
        output, sha256 = write_profile(profile, Path(args.output), force=args.force)
    except (ValueError, FileExistsError, OSError) as exc:
        # Only safe validation text is surfaced; the key is never part of it.
        print(str(exc), file=sys.stderr)
        return 2

    print(f"Provider profile written to: {output}")
    print(f"AI_PROVIDER_PROFILE_SHA256={sha256}")
    if args.print_b64:
        b64_value = base64.b64encode(output.read_bytes()).decode("ascii")
        print(f"AI_PROVIDER_PROFILE_B64={b64_value}")
    print("Set EXTERNAL_AI_PHI_MODE=deidentified before enabling external AI.")
    print("Then set AI_PROVIDER_PROFILE_PATH (or AI_PROVIDER_PROFILE_B64) and AI_PROVIDER_PROFILE_SHA256 in the backend environment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
