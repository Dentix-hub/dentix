"""T037 (A07) — real, always-current admission enforcement of the restore gate.

The restore tool publishes a durable, target-bound CLOSED marker (an external
sidecar keyed by the content-free target fingerprint) BEFORE any restored
assistant state can become visible.  This module is the runtime half of that
boundary:

* :func:`compute_assistant_admission_state` reads the *current* marker with an
  isolated system connection and combines it with the signed, content-free gate
  record.  A CLOSED marker, an unauthentic record, or any artifact / target /
  installation / restore-attempt binding mismatch keeps the gate denied.  Only
  the complete absence of a marker for this target means "no platform restore
  happened" (the ordinary local state).  Missing or unreadable evidence on a
  recognized restore is NEVER reported as ``not_restored``.

* :func:`require_assistant_restore_gate` is the FastAPI request dependency on the
  assistant state routers.  It rechecks the durable state on *every request*, so
  a worker that started before a restore (or that cached an older ``app.state``
  value) cannot serve restored content after the target becomes CLOSED.  It is an
  additional fail-closed check and does not replace permission, tenant or
  visibility controls.

No live conversation persistence is enabled here; no patient/conversation
content is read, logged or returned by any function in this module.
"""

from __future__ import annotations

import hmac
from typing import Any, Callable, Optional

from fastapi import HTTPException, Request

from backend.services.assistant_restore_barrier import (
    backup_key_from_environment,
    load_verified_gate_records,
    read_restore_marker,
    target_fingerprint,
)

CLOSED_STATES = frozenset({"denied", "pending"})
OPEN_STATES = frozenset({"not_restored", "restore_barrier_verified"})
_GATE_CLOSED_DETAIL = "ASSISTANT_RESTORE_GATE_CLOSED"


def _default_connection_factory():
    """Yield a short-lived system-scope connection, or ``None`` if unavailable."""
    from backend import database

    engine = getattr(database, "system_engine", None) or getattr(database, "engine", None)
    if engine is None:
        return None
    return engine.connect()


def hmac_target_matches(bound: str, actual: str) -> bool:
    """Constant-time comparison of two content-free target fingerprints."""
    return bool(bound) and hmac.compare_digest(str(bound), str(actual))


def compute_assistant_admission_state(
    *,
    gate_dir: Optional[str] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> str:
    """Combine the current durable marker with its signed gate record.

    Fail-closed rules, in order:

    * a connection factory that raises -> ``denied``; no factory / no connection
      -> ``not_restored`` (no database to identify a restore against);
    * no marker for this exact target -> ``not_restored``;
    * a CLOSED marker -> ``denied`` (including after restart or file loss);
    * a VERIFIED marker with a missing, unreadable or unauthentic gate record ->
      ``denied`` (never ``not_restored``);
    * a gate record whose signed artifact / target / installation / attempt
      bindings do not exactly match the marker -> ``denied``;
    * only a fully matching VERIFIED marker + VERIFIED record opens the gate.
    """
    factory = connection_factory or _default_connection_factory
    try:
        connection = factory()
    except Exception:
        return "denied"
    if connection is None:
        # No relational connection is configured for this process; no durable
        # marker can be identified, so this is the ordinary no-restore state.
        return "not_restored"
    try:
        marker = read_restore_marker(connection)
        fingerprint = target_fingerprint(connection)
    except Exception:
        # A marker we cannot read on a known database fails closed.
        return "denied"
    finally:
        try:
            connection.close()
        except Exception:
            pass

    if marker is None:
        return "not_restored"
    if str(marker.get("status")) != "VERIFIED":
        return "denied"
    key = backup_key_from_environment()
    if key is None:
        return "denied"
    if not hmac_target_matches(str(marker.get("target_fingerprint", "")), fingerprint):
        return "denied"

    artifact = str(marker.get("snapshot_sha256", "")).lower()
    installation = str(marker.get("installation_id", ""))
    attempt = str(marker.get("restore_attempt_id", ""))
    if not (artifact and installation and attempt):
        return "denied"

    # The newest record in a shared directory may belong to another target.
    # Only a record for this exact attempt can decide admission.
    records = load_verified_gate_records(gate_dir=gate_dir, key=key)
    for record in reversed(records):
        if (
            hmac_target_matches(str(record.get("target_fingerprint", "")), fingerprint)
            and hmac.compare_digest(str(record.get("artifact_sha256", "")).lower(), artifact)
            and hmac.compare_digest(str(record.get("installation_id", "")), installation)
            and hmac.compare_digest(str(record.get("restore_attempt_id", "")), attempt)
        ):
            if record.get("allow_activation") is True and record.get("status") == "VERIFIED":
                return "restore_barrier_verified"
            if record.get("status") == "PENDING":
                return "pending"
            break
    return "denied"


async def require_assistant_restore_gate(request: Request) -> None:
    """FastAPI dependency enforcing the *current* gate on assistant routes.

    The cached ``app.state`` value is kept only as observability / defence in
    depth; an older startup value can never open the gate (a stale cached OPEN
    always triggers a fresh check, and a cached CLOSED is an immediate refusal).
    The fresh durable evaluation runs in the bounded worker threadpool so the
    event loop is never blocked by the short-lived marker/DB reads.
    """
    from starlette.concurrency import run_in_threadpool

    cached = str(getattr(request.app.state, "assistant_restore_gate", "not_restored"))
    if cached not in OPEN_STATES:
        raise HTTPException(status_code=409, detail=_GATE_CLOSED_DETAIL)
    current = await run_in_threadpool(compute_assistant_admission_state)
    if current not in OPEN_STATES:
        raise HTTPException(status_code=409, detail=_GATE_CLOSED_DETAIL)
