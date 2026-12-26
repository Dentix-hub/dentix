"""Web/PWA v2 financial write client contract enforcement (PR-10 / T-031).

Requires financial write callers to present:
- ``X-Client-Contract-Version`` >= 2
- A valid non-empty ``Idempotency-Key`` (8..128 chars, no whitespace)
- Explicit expected patient identity fields for patient-targeted financial writes

The version header alone is NEVER sufficient. Any missing or obsolete contract
field rejects the request with HTTP 426 Upgrade Required before any mutation.
"""

from __future__ import annotations

import os
from typing import Iterable

from fastapi import HTTPException, Request

CLIENT_CONTRACT_VERSION_HEADER = "X-Client-Contract-Version"
RESTORE_EPOCH_HEADER = "X-Tenant-Restore-Epoch"
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"
REQUIRED_FINANCIAL_CONTRACT_VERSION = 2
MIN_IDEMPOTENCY_KEY_LEN = 8
MAX_IDEMPOTENCY_KEY_LEN = 128


def is_v2_financial_contract_enforced() -> bool:
    """Enforcement is ON by default; only explicit falsy env disables it."""
    raw = os.getenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _raise_426(operation: str, reason: str) -> None:
    raise HTTPException(
        status_code=426,
        detail={
            "code": "client_upgrade_required",
            "message": (
                "Client must upgrade to financial write contract v2 with verified "
                "intent and patient identity."
            ),
            "reason": reason,
            "required_contract_version": REQUIRED_FINANCIAL_CONTRACT_VERSION,
            "operation": operation,
        },
    )


def parse_restore_epoch_header(request: Request | None) -> int | None:
    """Parse optional X-Tenant-Restore-Epoch header as a non-negative integer."""
    if request is None:
        return None
    raw = request.headers.get(RESTORE_EPOCH_HEADER)
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = int(str(raw).strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_restore_epoch_header",
                "message": "X-Tenant-Restore-Epoch must be a non-negative integer.",
            },
        ) from exc
    if parsed < 0:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_restore_epoch_header",
                "message": "X-Tenant-Restore-Epoch must be a non-negative integer.",
            },
        )
    return parsed


def enforce_v2_financial_write_contract(
    request: Request | None,
    *,
    operation: str,
    expected_identity_values: Iterable[object] | None = None,
) -> str | None:
    """Validate v2 contract headers and required identity expectations.

    Returns the validated ``Idempotency-Key`` when enforcement is active (or
    when supplied in non-enforced mode).
    """
    if request is None:
        if is_v2_financial_contract_enforced():
            _raise_426(operation, "missing_request_context")
        return None

    raw_key = request.headers.get(IDEMPOTENCY_KEY_HEADER)
    clean_key = str(raw_key).strip() if raw_key is not None else ""

    if not is_v2_financial_contract_enforced():
        return clean_key or None

    raw_version = request.headers.get(CLIENT_CONTRACT_VERSION_HEADER)
    if raw_version is None or not str(raw_version).strip():
        _raise_426(operation, "missing_client_contract_version")
    try:
        version = int(str(raw_version).strip())
    except ValueError:
        _raise_426(operation, "invalid_client_contract_version")
        return None
    if version < REQUIRED_FINANCIAL_CONTRACT_VERSION:
        _raise_426(operation, "obsolete_client_contract_version")

    if (
        not clean_key
        or len(clean_key) < MIN_IDEMPOTENCY_KEY_LEN
        or len(clean_key) > MAX_IDEMPOTENCY_KEY_LEN
        or any(ch.isspace() for ch in clean_key)
    ):
        _raise_426(operation, "missing_or_invalid_idempotency_key")

    if expected_identity_values is not None:
        for val in expected_identity_values:
            if val is None or (isinstance(val, str) and not val.strip()):
                _raise_426(operation, "missing_expected_patient_identity")

    return clean_key
