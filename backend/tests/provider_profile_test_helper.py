"""Isolated synthetic provider profile helper for transport-double tests.

This helper MUST NEVER be wired globally in conftest.py so default runtime/test
configurations remain fail-closed when no verified profile is configured.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from backend.ai.provider_gateway import ProviderTestTransportDouble


def make_async_test_double(create_fn: Callable[..., Any]) -> ProviderTestTransportDouble:
    """Wrap an async test completion callable in the explicit non-production seam."""
    return ProviderTestTransportDouble(create_fn=create_fn, is_async=True)


def make_sync_test_double(
    create_fn: Callable[..., Any],
    *,
    abort_fn: Optional[Callable[[], None]] = None,
) -> ProviderTestTransportDouble:
    """Wrap a sync test completion callable in the explicit non-production seam."""
    return ProviderTestTransportDouble(
        create_fn=create_fn,
        is_async=False,
        abort_fn=abort_fn if abort_fn is not None else (lambda: None),
    )


_UNSET = object()

SYNTHETIC_DEFAULT_LIMITS = {
    "requests_per_minute": 30,
    "requests_per_day": 1000,
    "tokens_per_minute": 8000,
    "tokens_per_day": 200000,
    "max_concurrency": 4,
    "max_output_tokens": 1024,
}


def configure_synthetic_provider_env(
    monkeypatch,
    tmp_path: Path,
    *,
    api_key: str = "gsk_synthetic_test_key_0001",
    allowlist: Iterable[str] = ("openai/gpt-oss-20b", "openai/gpt-oss-120b"),
    allowed_scopes: Iterable[str] = ("chat", "direct_analysis", "scribe"),
    status: str = "VERIFIED_FOR_SYNTHETIC_TEST_ONLY",
    scope: str = "synthetic_test_runtime",
    tier: str = "free",
    inference_apis_zdr: bool = True,
    allowed_endpoint: str = "https://api.groq.com/openai/v1/chat/completions",
    account_ref: str = "org_synthetic_test",
    verified_at_utc: Optional[datetime] = None,
    valid_until_utc: Optional[datetime] = None,
    tamper_expected_sha256: Optional[str] = None,
    env_override_key: Optional[str] = None,
    limits: Any = _UNSET,
) -> dict:
    """Write a temporary synthetic provider profile and configure env vars via monkeypatch."""
    now = datetime.now(timezone.utc)
    verified_dt = verified_at_utc or (now - timedelta(minutes=5))
    valid_until_dt = valid_until_utc or (now + timedelta(hours=1))
    key_sha256 = hashlib.sha256(api_key.encode("utf-8")).hexdigest().lower()

    payload = {
        "schema": "dentix-provider-profile/v1",
        "provider": "groq",
        "tier": tier,
        "account_ref": account_ref,
        "status": status,
        "scope": scope,
        "allowed_scopes": list(allowed_scopes),
        "allowlist": list(allowlist),
        "allowed_endpoint": allowed_endpoint,
        "inference_apis_zdr": inference_apis_zdr,
        "key_sha256": key_sha256,
        "key_sha256_prefix12": key_sha256[:12],
        "verified_at_utc": verified_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "valid_until_utc": valid_until_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    resolved_limits = dict(SYNTHETIC_DEFAULT_LIMITS) if limits is _UNSET else limits
    if resolved_limits is not None:
        payload["limits"] = resolved_limits

    profile_file = tmp_path / "synthetic-provider-profile.json"
    raw = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    profile_file.write_bytes(raw)
    actual_sha256 = hashlib.sha256(raw).hexdigest().lower()

    monkeypatch.setenv("GROQ_API_KEY", env_override_key if env_override_key is not None else api_key)
    monkeypatch.delenv("AI_PROVIDER_PROFILE_B64", raising=False)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_PATH", str(profile_file))
    monkeypatch.setenv(
        "AI_PROVIDER_PROFILE_SHA256",
        tamper_expected_sha256 if tamper_expected_sha256 is not None else actual_sha256,
    )
    return {
        "path": profile_file,
        "sha256": actual_sha256,
        "key_sha256": key_sha256,
        "payload": payload,
    }
