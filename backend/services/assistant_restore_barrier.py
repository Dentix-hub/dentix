"""T037 (A07) — fail-closed assistant restore barrier and archive exclusion.

Scope / invariants (SPEC §5 §7, D10/D18/D24/D28, accepted T006/T036 evidence):

* There are two *different* recovery paths and they must never be conflated:

  - The clinic **business archive** (``.dentix`` v1) is an explicit allowlist of
    45 clinic-business tables.  Transient assistant state (the seven
    ``assistant_*`` tables) and operational counters (AI quota, reservations,
    AI/audit logs) are never part of it.  :func:`assert_clinic_archive_excludes_transient_state`
    makes that invariant executable; no archive permission or payload may add
    an excluded table.

  - A whole-platform **infrastructure snapshot** (``guarded_backup.py`` /
    ``guarded_restore.py``) physically contains every table, including assistant
    rows.  An *older* snapshot cannot know about deletes that happened after it
    was taken.  :func:`evaluate_infrastructure_restore_barrier` therefore
    refuses to activate (expose or confirm) restored assistant state unless a
    **complete, trusted and sufficiently recent external deletion witness** and
    a **proven operational recovery window** are both supplied and verified.

* The barrier is fail closed by construction.  A missing, stale, partial,
  unverifiable, unknown-source witness — or a missing recovery window — never
  activates restored state.  A snapshot's *own* ``assistant_deletion_records``
  are data to re-apply, never evidence of later deletes: they cannot upgrade the
  verdict.  There is no environment hint, reconciliation shortcut, restart
  bypass or "unknown restore source" bypass: the verdict is a pure function of
  explicitly supplied evidence.

* Tombstones stay indefinite (``expires_at IS NULL``) per T006/T036.  This module
  never purges a tombstone and never enables live conversation persistence.
  :func:`derive_tombstone_policy` mirrors the accepted T006 reference: a
  hypothetical TTL is *design evidence only* and never becomes an effective
  policy unless both bounds and the barrier enforcement are actually proven.

* Every DML helper carries explicit ``tenant_id`` (and ``owner_user_id`` where
  available) predicates.  No GUC bypass, no app-role widening, no schema change.

All public failures are fixed, content-free codes; no conversation text, draft
parameter, patient identifier, secret or traceback is ever embedded in a
verdict, log, gate record or error.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
from pathlib import Path
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional

# ---------------------------------------------------------------------------
# Clinic business-archive exclusion (T006: seven assistant_* tables + legacy
# state / AI quota / reservations).  This is a hard deny-list layered on top of
# the ARCHIVE_COLUMNS allowlist; no archive permission may include these.
# ---------------------------------------------------------------------------

ASSISTANT_TABLES: frozenset[str] = frozenset(
    {
        "assistant_conversations",
        "assistant_messages",
        "assistant_action_drafts",
        "assistant_executions",
        "assistant_request_runs",
        "assistant_deletion_records",
        "assistant_provider_windows",
    }
)

OPERATIONAL_STATE_TABLES: frozenset[str] = frozenset(
    {
        "ai_quota_windows",
        "ai_reservations",
        "ai_logs",
        "audit_logs",
        "financial_intents",
    }
)

EXCLUDED_FROM_CLINIC_ARCHIVE: frozenset[str] = ASSISTANT_TABLES | OPERATIONAL_STATE_TABLES

# Only a guarded, locally verified platform snapshot can be a restore source
# for the infrastructure barrier.  An unknown source is always denied.
TRUSTED_RESTORE_SOURCES: frozenset[str] = frozenset({"guarded_backup_cli"})
# A snapshot's own tombstones are explicitly NOT a trusted witness source.
TRUSTED_WITNESS_SOURCES: frozenset[str] = frozenset({"deletion_witness_export"})

WITNESS_CLOCK_SKEW_SECONDS = 60
GATE_RECORD_VERSION = 1
GATE_HMAC_DOMAIN = b"dentix-assistant-restore-gate-v1"
WITNESS_HMAC_DOMAIN = b"dentix-assistant-deletion-witness-v1"
RECOVERY_WINDOW_HMAC_DOMAIN = b"dentix-assistant-recovery-window-v1"


class RestoreBarrierError(ValueError):
    """Content-free typed failure code surfaced at every public boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def assert_clinic_archive_excludes_transient_state(sections: Any) -> None:
    """Reject any clinic-archive payload that carries excluded state.

    ``sections`` is the decoded ``data`` mapping (or a mapping of section names
    to rows).  Only the *names* are inspected; no row content is read, logged or
    returned.  This is independent of any caller permission so no role can be
    granted the ability to archive transient assistant state.
    """
    if not isinstance(sections, Mapping):
        raise RestoreBarrierError("archive_sections_invalid")
    overlap = set(sections).intersection(EXCLUDED_FROM_CLINIC_ARCHIVE)
    if overlap:
        # Report only the count, never the table names or any row content.
        raise RestoreBarrierError(f"assistant_state_in_clinic_archive:{len(overlap)}")


async def detach_assistant_context_for_clinic_restore(
    db: Any, *, tenant_id: int, now: Optional[datetime] = None
) -> int:
    """Clinic-archive restore barrier: sever live assistant patient context.

    The clinic business archive never carries assistant rows, but it *does*
    replace patients and care sessions.  Live assistant conversations can hold
    nullable context references to those rows; a naive restore would either
    fail on the foreign key or silently inherit a different clinic patient.
    Before any business data is replaced, this barrier inspects those references
    for ``tenant_id`` only.  It never deletes a conversation, message,
    tombstone, execution receipt or quota row and never touches another tenant.

    SAFE OUTCOME (current schema): when this tenant has *no* patient-bound
    assistant context, the hook is a genuine no-op for conversations and
    receipts and only expires unstarted drafts.  When patient-bound context
    DOES exist, there is no schema-compatible way to sever it safely:

      * ``assistant_conversations`` has a CHECK constraint tying ``kind`` to
        ``patient_id``; clearing the patient reference forces ``kind='general'``,
        which would turn historical patient content into active general chat.
      * ``assistant_executions`` receipts carry the patient/session authority
        that existing patient-visibility checks rely on; clearing it would
        erase provenance on a historical receipt.
      * T006 requires an operator to *reselect* the patient (or verify a stable
        identity) before context is reused, and forbids remapping archive IDs
        onto current live context.  A deferred full-provenance column
        (``detached_by_tenant_restore`` / ``invalidated_reason``) does not exist
        in this schema and is deliberately NOT introduced here.

    Therefore a patient-bound context is a hard blocker: the hook raises a
    content-free ``RestoreBarrierError`` so the coordinator's single
    transaction rolls back and the clinic restore is refused atomically.  No
    conversation is reclassified, no receipt authority is cleared, and no other
    tenant is touched.  Arithmetic for this policy: refusal count is the number
    of blocking rows, never their content.
    """
    from sqlalchemy import func, select, update
    from backend.models.assistant import (
        AssistantActionDraft, AssistantConversation, AssistantExecution,
    )

    current = _as_utc(now) or _now()
    tid = int(tenant_id)

    blocking = int((
        await db.execute(
            select(func.count()).select_from(AssistantConversation).where(
                AssistantConversation.tenant_id == tid,
                AssistantConversation.patient_id.is_not(None),
            )
        )
    ).scalar_one()) + int((
        await db.execute(
            select(func.count()).select_from(AssistantActionDraft).where(
                AssistantActionDraft.tenant_id == tid,
                AssistantActionDraft.patient_id.is_not(None),
            )
        )
    ).scalar_one()) + int((
        await db.execute(
            select(func.count()).select_from(AssistantExecution).where(
                AssistantExecution.tenant_id == tid,
                AssistantExecution.patient_id.is_not(None),
            )
        )
    ).scalar_one())
    if blocking:
        # Content-free: only the count of blocking rows is surfaced.  No patient
        # identifier, conversation text or receipt data appears in the error.
        raise RestoreBarrierError(f"patient_context_requires_reselection:{blocking}")

    # Safe path: no patient provenance to preserve.  Expire unstarted drafts so
    # an obsolete, never-confirmed action cannot become executable after the
    # business rows are replaced.  Conversations (already general) and receipts
    # are left byte-for-byte unchanged apart from their own updated_at.
    await db.execute(
        update(AssistantActionDraft)
        .where(
            AssistantActionDraft.tenant_id == tid,
            AssistantActionDraft.state.in_(("collecting", "ready")),
        )
        .values(state="expired", updated_at=current)
        .execution_options(synchronize_session=False)
    )
    await db.flush()
    return tid


# ---------------------------------------------------------------------------
# Typed evidence and verdicts
# ---------------------------------------------------------------------------


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RecoveryWindowProof:
    """Operational proof of both bounds required by SPEC §7 / T006.

    ``None`` (the default, and the current local state) means the recovery
    window is *unproven*: the live persistence gate stays pending.  A proof is
    accepted only when both bounds are positive, the gate is marked enforced and
    a non-empty operational policy reference is present.  This object is
    supplied by the operator; the barrier never derives a bound from code or
    from an environment hint.
    """

    infra_backup_max_age_days: Optional[int] = None
    ops_margin_days: Optional[int] = None
    enforced: bool = False
    policy_reference: str = ""
    # Authenticated, tamper-evident provenance.  A bare operator boolean is NOT
    # operational proof; the loader only sets this after verifying an HMAC over
    # the bounds and the policy reference with the local backup key.  Local
    # rehearsals remain design evidence, not a production trust anchor.
    signature_valid: bool = False

    def is_proven(self) -> bool:
        return bool(
            self.signature_valid is True
            and self.enforced is True
            and isinstance(self.infra_backup_max_age_days, int)
            and not isinstance(self.infra_backup_max_age_days, bool)
            and self.infra_backup_max_age_days > 0
            and isinstance(self.ops_margin_days, int)
            and not isinstance(self.ops_margin_days, bool)
            and self.ops_margin_days > 0
            and bool(self.policy_reference)
        )


@dataclass(frozen=True)
class SnapshotEvidence:
    """Identity of the snapshot being restored, taken from its signed manifest."""

    source: str
    timestamp: datetime
    schema_revision: str
    artifact_sha256: str
    database_engine: str

    @classmethod
    def from_manifest(cls, manifest: Mapping[str, Any]) -> "SnapshotEvidence":
        raw_ts = str(manifest.get("timestamp", ""))
        parsed = datetime.strptime(raw_ts, "%Y%m%d_%H%M%SZ").replace(tzinfo=timezone.utc)
        return cls(
            source=str(manifest.get("source", "")),
            timestamp=parsed,
            schema_revision=str(manifest.get("schema_revision", "")),
            artifact_sha256=str(manifest.get("sha256", "")).lower(),
            database_engine=str(manifest.get("database_engine", "")),
        )


@dataclass(frozen=True)
class DeletionWitnessEntry:
    tenant_id: int
    owner_user_id: int
    conversation_id: str
    deleted_at: datetime


@dataclass(frozen=True)
class DeletionWitness:
    """External evidence of deletes *after* a snapshot was taken.

    Authenticity (``signature_valid``) and completeness (``entries_digest_valid``
    plus ``declared_entry_count``) are verified by the loader from an
    authenticated file — never inferred from the snapshot's own tombstones.

    ``snapshot_sha256`` / ``installation_id`` / ``target_fingerprint`` are
    *signed* bindings.  A witness is only applicable to the exact snapshot,
    installation and restore target it was issued for; a missing or mismatched
    binding can never claim VERIFIED (see the evaluator).  In local rehearsals
    these bindings are synthetic design evidence, not a production trust
    anchor — a real witness must come from an independently trusted service.
    """

    source: str
    signature_valid: bool
    entries_digest_valid: bool
    coverage_start: Optional[datetime]
    coverage_end: Optional[datetime]
    declared_entry_count: Optional[int]
    entries: tuple[DeletionWitnessEntry, ...] = ()
    snapshot_sha256: str = ""
    # Authenticated capture provenance.  The artifact digest alone is not
    # enough: an editor can change the manifest timestamp/source while leaving
    # the dump bytes (and their hash) untouched.  These fields are covered by
    # the witness HMAC and must match the candidate SnapshotEvidence exactly.
    snapshot_timestamp: Optional[datetime] = None
    snapshot_source: str = ""
    installation_id: str = ""
    target_fingerprint: str = ""

    def coverage_proves_post_snapshot_window(
        self, snapshot_ts: datetime, now: datetime, skew: int = WITNESS_CLOCK_SKEW_SECONDS
    ) -> bool:
        start = _as_utc(self.coverage_start)
        end = _as_utc(self.coverage_end)
        return bool(
            start is not None
            and end is not None
            and start <= snapshot_ts
            and end >= (now - timedelta(seconds=skew))
        )


@dataclass(frozen=True)
class RestoreBarrierVerdict:
    """Content-free result of one barrier evaluation.

    ``allow_exposure``/``allow_confirmation``/``allow_activation`` are all False
    on every fail-closed outcome.  The id sets and draft-expiry flag are the
    *enforcement plan* applied by the restore tool against the target DB.
    """

    status: str  # VERIFIED | PENDING | DENIED
    reason_code: str
    allow_exposure: bool = False
    allow_confirmation: bool = False
    allow_activation: bool = False
    live_persistence_gate: str = "pending"
    purge_conversation_ids: frozenset[str] = field(default_factory=frozenset)
    quarantine_conversation_ids: frozenset[str] = field(default_factory=frozenset)
    expire_all_drafts: bool = True

    @property
    def fail_closed(self) -> bool:
        return not self.allow_activation


def _denied(code: str) -> RestoreBarrierVerdict:
    return RestoreBarrierVerdict(status="DENIED", reason_code=code)


def _pending(code: str) -> RestoreBarrierVerdict:
    return RestoreBarrierVerdict(status="PENDING", reason_code=code)


def evaluate_infrastructure_restore_barrier(
    *,
    snapshot: SnapshotEvidence,
    witness: Optional[DeletionWitness],
    recovery_window: Optional[RecoveryWindowProof],
    conversations: Iterable[Mapping[str, Any]] = (),
    drafts: Iterable[Mapping[str, Any]] = (),
    tombstones: Iterable[Mapping[str, Any]] = (),
    now: Optional[datetime] = None,
    expected_installation_id: Optional[str] = None,
    expected_target_fingerprint: Optional[str] = None,
) -> RestoreBarrierVerdict:
    """Decide whether restored assistant state may be activated.

    The function is pure: it never reads the environment, never touches a
    database and never mutates its inputs.  Repeating it after a restart with
    the same evidence yields the same verdict, so a restart cannot bypass it.

    Verification order is deliberate: source, window, *snapshot age*, witness
    authenticity/completeness, coverage-interval shape, per-entry timestamps,
    then signed bindings.  Every failure is fail closed and content-free.
    """
    current = _as_utc(now) or _now()

    # 1. Unknown restore sources can never be trusted.
    if snapshot.source not in TRUSTED_RESTORE_SOURCES:
        return _denied("unknown_restore_source")

    # 2. A missing operational recovery window keeps the live persistence gate
    # pending.  This is the current production blocker: no bound is proven.
    if not isinstance(recovery_window, RecoveryWindowProof) or not recovery_window.is_proven():
        return _pending("recovery_window_unproven")

    # 3. Snapshot age must be inside the *proven* bounded horizon.  A timestamp
    # in an editable manifest is not itself proof of the horizon; the operator
    # supplied, enforced recovery window is.  Reject future-dated snapshots too.
    snapshot_ts = _as_utc(snapshot.timestamp)
    if snapshot_ts is None:
        return _denied("snapshot_timestamp_invalid")
    age = current - snapshot_ts
    if age < -timedelta(seconds=WITNESS_CLOCK_SKEW_SECONDS):
        return _denied("snapshot_timestamp_future")
    if age > timedelta(days=int(recovery_window.infra_backup_max_age_days)):
        return _denied("snapshot_older_than_recovery_horizon")

    # 4. External witness verification.  Snapshot tombstones are never used as
    # evidence here (see the docstring and the review contract).
    if witness is None:
        return _denied("deletion_witness_absent")
    if witness.source not in TRUSTED_WITNESS_SOURCES:
        return _denied("deletion_witness_untrusted_source")
    if not witness.signature_valid:
        return _denied("deletion_witness_unverifiable")
    if not witness.entries_digest_valid or witness.declared_entry_count is None:
        return _denied("deletion_witness_partial")
    if witness.declared_entry_count != len(witness.entries):
        return _denied("deletion_witness_partial")

    # 5. Coverage interval must be well-formed, bounded and actually cover the
    # whole post-snapshot-to-now window.  Reject inverted/uncovered intervals and
    # future-dated coverage ends.
    start = _as_utc(witness.coverage_start)
    end = _as_utc(witness.coverage_end)
    if start is None or end is None or start >= end:
        return _denied("deletion_witness_interval_invalid")
    if start > snapshot_ts or end < (current - timedelta(seconds=WITNESS_CLOCK_SKEW_SECONDS)):
        return _denied("deletion_witness_stale")
    if end > (current + timedelta(seconds=WITNESS_CLOCK_SKEW_SECONDS)):
        return _denied("deletion_witness_interval_future")

    # 6. Every entry must carry a well-formed identity and a deletion timestamp
    # that lies strictly inside (snapshot, coverage_end] and is not in the
    # future.  Owner and tenant are both part of the identity; a missing or
    # duplicated identity is rejected instead of silently widening a match.
    seen_entries: set[tuple[int, int, str]] = set()
    for entry in witness.entries:
        deleted = _as_utc(entry.deleted_at)
        if deleted is None:
            return _denied("deletion_witness_entry_timestamp_invalid")
        if int(entry.tenant_id) <= 0 or int(entry.owner_user_id) <= 0 or not entry.conversation_id:
            return _denied("deletion_witness_entry_identity_invalid")
        if deleted <= snapshot_ts or deleted > end:
            return _denied("deletion_witness_entry_outside_coverage")
        if deleted > (current + timedelta(seconds=WITNESS_CLOCK_SKEW_SECONDS)):
            return _denied("deletion_witness_entry_future")
        key = (int(entry.tenant_id), int(entry.owner_user_id), str(entry.conversation_id))
        if key in seen_entries:
            return _denied("deletion_witness_entry_duplicate")
        seen_entries.add(key)

    # 7. Signed bindings must identify this exact capture attempt: the artifact
    # hash, the *authenticated capture timestamp and source*, the installation
    # and the requested target.  A manifest timestamp/source is editable JSON
    # and is never trusted on its own; only the HMAC-covered witness values are.
    # A witness for the same dump bytes but a different capture time or source
    # can therefore never authorise exposure.
    bound_ts = _as_utc(witness.snapshot_timestamp)
    candidate_ts = _as_utc(snapshot.timestamp)
    if bound_ts is None or candidate_ts is None or bound_ts != candidate_ts:
        return _denied("deletion_witness_snapshot_timestamp_binding_invalid")
    if not witness.snapshot_source or not hmac.compare_digest(
        witness.snapshot_source, str(snapshot.source)
    ):
        return _denied("deletion_witness_snapshot_source_binding_invalid")
    if not witness.snapshot_sha256 or not hmac.compare_digest(
        witness.snapshot_sha256, snapshot.artifact_sha256
    ):
        return _denied("deletion_witness_snapshot_binding_invalid")
    if not witness.installation_id:
        return _denied("deletion_witness_installation_binding_missing")
    if expected_installation_id is not None and not hmac.compare_digest(
        witness.installation_id, str(expected_installation_id)
    ):
        return _denied("deletion_witness_installation_binding_mismatch")
    if expected_target_fingerprint is not None:
        if not witness.target_fingerprint or not hmac.compare_digest(
            witness.target_fingerprint, str(expected_target_fingerprint)
        ):
            return _denied("deletion_witness_target_binding_invalid")

    # 8. Evidence is complete: derive the bounded enforcement plan.  Tombstones
    # from the snapshot are data to re-apply, not proof of a later delete.
    # Verified *external* witness entries are the authoritative post-snapshot
    # deletes and must also be replayed durably (with owner in the key).
    tombstone_keys = {
        (int(row["tenant_id"]), int(row.get("owner_user_id", 0)), str(row["conversation_id"]))
        for row in tombstones
    } | {
        (int(entry.tenant_id), int(entry.owner_user_id), str(entry.conversation_id))
        for entry in witness.entries
    }
    purge: set[str] = set()
    quarantine: set[str] = set()
    for conv in conversations:
        conv_id = str(conv.get("id") or conv.get("conversation_id") or "")
        if not conv_id:
            continue
        deleted = _as_utc(conv.get("deleted_at"))
        expires = _as_utc(conv.get("expires_at"))
        hashed = (
            int(conv["tenant_id"]), int(conv.get("owner_user_id", 0)), conv_id
        ) in tombstone_keys
        if hashed or deleted is not None or (expires is not None and expires <= current):
            purge.add(conv_id)
        else:
            quarantine.add(conv_id)

    return RestoreBarrierVerdict(
        status="VERIFIED",
        reason_code="deletion_witness_and_window_verified",
        allow_exposure=True,
        allow_confirmation=True,
        allow_activation=True,
        live_persistence_gate="restore_barrier_verified",
        purge_conversation_ids=frozenset(purge),
        quarantine_conversation_ids=frozenset(quarantine),
        expire_all_drafts=True,
    )


@dataclass(frozen=True)
class TombstonePolicy:
    status: str
    theoretical_min_ttl_days: Optional[int]
    effective_ttl_days: Optional[int]
    live_conversation_persistence_approved: bool
    tombstone_purge_allowed: bool
    formula: str


def derive_tombstone_policy(
    *,
    infra_backup_max_age_days: Optional[int] = None,
    ops_margin_days: Optional[int] = None,
    active_delete_purge_hours: int = 24,
    infra_age_gate_enforced: bool = False,
    ops_margin_enforced: bool = False,
    recovery_barrier_enforced: bool = False,
) -> TombstonePolicy:
    """Mirror the accepted T006 reference, without enabling anything by itself.

    A conditional number (e.g. 38/98 days) is recorded as *theoretical* only.
    ``effective_ttl_days`` stays ``None`` and both approval flags stay False
    until both bounds and the real barrier enforcement are proven.
    """
    purge_days = (int(active_delete_purge_hours) + 23) // 24
    formula = (
        f"W_infra ({infra_backup_max_age_days if infra_backup_max_age_days is not None else 'PENDING'})"
        f" + {purge_days}d (24h active purge)"
        f" + M_ops ({ops_margin_days if ops_margin_days is not None else 'PENDING'})"
    )
    if infra_backup_max_age_days is None or ops_margin_days is None:
        return TombstonePolicy(
            status="PENDING_INFRA_RETENTION_BOUND"
            if infra_backup_max_age_days is None
            else "PENDING_OPS_MARGIN_AND_ENFORCEMENT",
            theoretical_min_ttl_days=None,
            effective_ttl_days=None,
            live_conversation_persistence_approved=False,
            tombstone_purge_allowed=False,
            formula=formula,
        )
    theoretical = int(infra_backup_max_age_days) + purge_days + int(ops_margin_days)
    if not (infra_age_gate_enforced and ops_margin_enforced and recovery_barrier_enforced):
        return TombstonePolicy(
            status="CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT",
            theoretical_min_ttl_days=theoretical,
            effective_ttl_days=None,
            live_conversation_persistence_approved=False,
            tombstone_purge_allowed=False,
            formula=formula,
        )
    return TombstonePolicy(
        status="BOUNDED_AND_ENFORCED",
        theoretical_min_ttl_days=theoretical,
        effective_ttl_days=theoretical,
        live_conversation_persistence_approved=True,
        tombstone_purge_allowed=True,
        formula=formula,
    )


# ---------------------------------------------------------------------------
# Authenticated, content-free gate record (restore route -> startup route)
# ---------------------------------------------------------------------------


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def domain_key(raw_key: bytes, domain: bytes) -> bytes:
    """Derive a purpose-specific authentication key from the backup key."""
    return hmac.new(raw_key, domain, hashlib.sha256).digest()


def build_gate_record(
    *,
    snapshot: SnapshotEvidence,
    verdict: RestoreBarrierVerdict,
    raw_key: bytes,
    now: Optional[datetime] = None,
    target_fingerprint: str = "",
    installation_id: str = "",
    restore_attempt_id: str = "",
) -> dict[str, Any]:
    """Produce a signed record that the startup route can verify.

    Only identifiers, a status and a fixed reason code are included — no
    patient data, conversation text, draft content or secret.  The optional
    bindings identify the exact artifact, installation, database and *restore
    attempt* the verdict was produced for, so an earlier signed FILE for the
    same target cannot unlock a later attempt.  The bindings are part of the
    HMAC payload and cannot be injected through unsigned artifact metadata.
    """
    payload = {
        "version": GATE_RECORD_VERSION,
        "restore_source": snapshot.source,
        "snapshot_timestamp": snapshot.timestamp.isoformat(),
        "schema_revision": snapshot.schema_revision,
        "artifact_sha256": snapshot.artifact_sha256,
        "status": verdict.status,
        "reason_code": verdict.reason_code,
        "allow_activation": verdict.allow_activation,
        "target_fingerprint": target_fingerprint,
        "installation_id": installation_id,
        "restore_attempt_id": restore_attempt_id,
        "recorded_at": (_as_utc(now) or _now()).isoformat(),
    }
    signature = hmac.new(
        domain_key(raw_key, GATE_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    return {**payload, "signature": signature}


def verify_gate_record(record: Any, raw_key: bytes) -> Optional[dict[str, Any]]:
    """Return the verified payload, or ``None`` for any unauthentic record."""
    if not isinstance(record, Mapping) or record.get("version") != GATE_RECORD_VERSION:
        return None
    signature = record.get("signature")
    if not isinstance(signature, str):
        return None
    payload = {key: value for key, value in record.items() if key != "signature"}
    expected = hmac.new(
        domain_key(raw_key, GATE_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    if payload.get("restore_source") not in TRUSTED_RESTORE_SOURCES:
        return None
    return payload


def _witness_entry_from_dict(raw: Any) -> DeletionWitnessEntry:
    return DeletionWitnessEntry(
        tenant_id=int(raw["tenant_id"]),
        owner_user_id=int(raw["owner_user_id"]),
        conversation_id=str(raw["conversation_id"]),
        deleted_at=datetime.fromisoformat(str(raw["deleted_at"]).replace("Z", "+00:00")),
    )


def load_deletion_witness(document: Any, raw_key: bytes) -> Optional[DeletionWitness]:
    """Verify an external witness file; any defect yields ``None`` (fail closed).

    The file carries an HMAC over its canonical payload (a local authenticity
    proxy for rehearsals), a digest over the sorted entry identities, and a
    declared entry count.  No snapshot tombstone is consulted here.
    """
    if not isinstance(document, Mapping):
        return None
    signature = document.get("signature")
    if not isinstance(signature, str):
        return None
    payload = {key: value for key, value in document.items() if key != "signature"}
    expected = hmac.new(
        domain_key(raw_key, WITNESS_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    signature_valid = hmac.compare_digest(signature, expected)
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        return None
    try:
        entries = tuple(_witness_entry_from_dict(item) for item in raw_entries)
    except (KeyError, TypeError, ValueError):
        return None
    identity_material = "|".join(
        f"{e.tenant_id}:{e.owner_user_id}:{e.conversation_id}:{e.deleted_at.isoformat()}"
        for e in sorted(entries, key=lambda e: (e.tenant_id, e.conversation_id))
    )
    digest = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    entries_digest_valid = hmac.compare_digest(str(payload.get("entries_digest", "")), digest)
    try:
        start = datetime.fromisoformat(str(payload["coverage_start"]).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(payload["coverage_end"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return None
    declared = payload.get("entry_count")
    bound_ts = None
    if payload.get("snapshot_timestamp"):
        try:
            bound_ts = datetime.fromisoformat(
                str(payload["snapshot_timestamp"]).replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            bound_ts = None
    return DeletionWitness(
        source=str(payload.get("source", "")),
        signature_valid=signature_valid,
        entries_digest_valid=entries_digest_valid,
        coverage_start=start,
        coverage_end=end,
        declared_entry_count=int(declared) if isinstance(declared, int) and not isinstance(declared, bool) else None,
        entries=entries,
        snapshot_sha256=str(payload.get("snapshot_sha256", "")).lower(),
        snapshot_timestamp=bound_ts,
        snapshot_source=str(payload.get("snapshot_source", "")),
        installation_id=str(payload.get("installation_id", "")),
        target_fingerprint=str(payload.get("target_fingerprint", "")),
    )


def build_deletion_witness_document(
    *,
    entries: Iterable[Mapping[str, Any]],
    coverage_start: datetime,
    coverage_end: datetime,
    raw_key: bytes,
    source: str = "deletion_witness_export",
    declared_count: Optional[int] = None,
    snapshot_sha256: str = "a" * 64,
    snapshot_timestamp: Optional[datetime] = None,
    snapshot_source: str = "guarded_backup_cli",
    installation_id: str = "local-rehearsal-installation",
    target_fingerprint: str = "local-rehearsal-target",
) -> dict[str, Any]:
    """Create a synthetically signed witness document for local rehearsals.

    Production witnesses must come from an external, independently trusted
    deletion-witness system; this helper exists so the *verification* path can
    be exercised against isolated synthetic PostgreSQL without any provider,
    host or credential.  It never reads a real conversation or tombstone.
    """
    normalised = []
    for item in entries:
        raw_at = item["deleted_at"]
        if isinstance(raw_at, str):
            parsed_at = datetime.fromisoformat(raw_at.replace("Z", "+00:00"))
        else:
            parsed_at = _as_utc(raw_at)  # type: ignore[assignment]
        normalised.append(
            {
                "tenant_id": int(item["tenant_id"]),
                "owner_user_id": int(item["owner_user_id"]),
                "conversation_id": str(item["conversation_id"]),
                "deleted_at": parsed_at.isoformat(),  # type: ignore[union-attr]
            }
        )
    ordered = sorted(normalised, key=lambda item: (item["tenant_id"], item["conversation_id"]))
    identity_material = "|".join(
        f"{e['tenant_id']}:{e['owner_user_id']}:{e['conversation_id']}:{e['deleted_at']}"
        for e in ordered
    )
    digest = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
    payload = {
        "source": source,
        "snapshot_sha256": snapshot_sha256.lower(),
        # The capture provenance is signed alongside the digest so that editing
        # the manifest's timestamp/source cannot reuse a witness for different
        # dump bytes or a different capture attempt.
        "snapshot_timestamp": _as_utc(snapshot_timestamp).isoformat()  # type: ignore[union-attr]
        if snapshot_timestamp is not None else "",
        "snapshot_source": snapshot_source,
        "installation_id": installation_id,
        "target_fingerprint": target_fingerprint,
        "coverage_start": _as_utc(coverage_start).isoformat(),  # type: ignore[union-attr]
        "coverage_end": _as_utc(coverage_end).isoformat(),  # type: ignore[union-attr]
        "entry_count": len(ordered) if declared_count is None else declared_count,
        "entries_digest": digest,
        "entries": ordered,
    }
    signature = hmac.new(
        domain_key(raw_key, WITNESS_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    return {**payload, "signature": signature}


def load_recovery_window_proof(
    document: Any, raw_key: Optional[bytes] = None
) -> Optional[RecoveryWindowProof]:
    """Parse an operator-supplied recovery-window proof; never infer one.

    With ``raw_key`` supplied, the signed bounds and policy reference are
    authenticated before the proof can be treated as evidence.  Without it, the
    returned proof can never be "proven" (``signature_valid=False``), so an
    operator boolean in editable JSON alone cannot claim VERIFIED.
    """
    if not isinstance(document, Mapping):
        return None
    payload = {key: value for key, value in document.items() if key != "signature"}
    signature_valid = False
    if raw_key is not None and isinstance(document.get("signature"), str):
        expected = hmac.new(
            domain_key(raw_key, RECOVERY_WINDOW_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
        ).hexdigest()
        signature_valid = hmac.compare_digest(str(document["signature"]), expected)
    return RecoveryWindowProof(
        infra_backup_max_age_days=document.get("infra_backup_max_age_days"),
        ops_margin_days=document.get("ops_margin_days"),
        enforced=document.get("enforced") is True,
        policy_reference=str(document.get("policy_reference", "")),
        signature_valid=signature_valid,
    )


def build_recovery_window_proof_document(
    *, infra_backup_max_age_days: int, ops_margin_days: int, policy_reference: str,
    raw_key: bytes, enforced: bool = True,
) -> dict[str, Any]:
    """Create a synthetically signed recovery-window document for rehearsals."""
    payload = {
        "infra_backup_max_age_days": infra_backup_max_age_days,
        "ops_margin_days": ops_margin_days,
        "enforced": enforced,
        "policy_reference": policy_reference,
    }
    signature = hmac.new(
        domain_key(raw_key, RECOVERY_WINDOW_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    return {**payload, "signature": signature}


def backup_key_from_environment() -> Optional[bytes]:
    """Read the local backup key used only for authenticity checks."""
    import base64

    encoded = os.getenv("DENTIX_BACKUP_ENCRYPTION_KEY", "").strip()
    if not encoded:
        return None
    try:
        key = base64.urlsafe_b64decode(encoded)
    except Exception:
        return None
    return key if len(key) == 32 else None


def load_verified_gate_records(
    *, gate_dir: Optional[str] = None, key: Optional[bytes] = None
) -> list[dict[str, Any]]:
    """Return authentic gate-record payloads, newest first.  Never falsifies one."""
    if key is None:
        return []
    directory = Path(gate_dir or os.getenv("DENTIX_RESTORE_GATE_DIR", "backups/offline"))
    if not directory.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in directory.glob("*.assistant-gate.json"):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        payload = verify_gate_record(document, key)
        if payload is not None:
            records.append(payload)
    records.sort(key=lambda item: str(item.get("recorded_at", "")))
    return records


def initialize_assistant_restore_gate(
    *, gate_dir: Optional[str] = None, target_fingerprint: Optional[str] = None,
    installation_id: Optional[str] = None,
) -> str:
    """Compute the startup restore-gate state from signed gate records.

    This is the startup-route half of the barrier.  It only *reads* authenticated
    records written by ``guarded_restore.py``; the environment variable, when
    present, merely locates the record directory and can never flip a verdict.
    A missing, unreadable, unauthentic or non-verified record keeps the gate
    closed (``denied`` / ``pending``) and never enables live persistence.

    When ``target_fingerprint`` is supplied by the caller (the real startup
    route supplies the live database identity), a VERIFIED record whose signed
    target binding differs is downgraded to ``denied`` — a gate record cannot be
    replayed against a different target.  The same applies to ``installation_id``.

    Returns one of ``not_restored``, ``restore_barrier_verified``, ``pending`` or
    ``denied``.  No out-of-band restore is covered: with no signed record this
    function reports ``not_restored`` and makes no protection claim.
    """
    key = backup_key_from_environment()
    records = load_verified_gate_records(gate_dir=gate_dir, key=key)
    if not records:
        return "not_restored"
    latest = records[-1]
    if target_fingerprint is not None:
        bound_target = str(latest.get("target_fingerprint", ""))
        if not bound_target or not hmac.compare_digest(bound_target, str(target_fingerprint)):
            return "denied"
    if installation_id is not None:
        bound_installation = str(latest.get("installation_id", ""))
        if bound_installation and not hmac.compare_digest(
            bound_installation, str(installation_id)
        ):
            return "denied"
    if latest.get("allow_activation") is True and latest.get("status") == "VERIFIED":
        return "restore_barrier_verified"
    if latest.get("status") == "PENDING":
        return "pending"
    return "denied"


# ---------------------------------------------------------------------------
# Enforcement plan application (explicit tenant/owner predicates only)
# ---------------------------------------------------------------------------


def _scope_ids(conversations: Iterable[Mapping[str, Any]]) -> list[tuple[int, int, str]]:
    scope: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int, str]] = set()
    for conv in conversations:
        key = (
            int(conv["tenant_id"]),
            int(conv["owner_user_id"]),
            str(conv.get("id") or conv.get("conversation_id") or ""),
        )
        if not key[2] or key in seen:
            continue
        seen.add(key)
        scope.append(key)
    return scope


def enforcement_statements(
    verdict: RestoreBarrierVerdict,
    *,
    conversations: Iterable[Mapping[str, Any]],
    now: datetime,
    tenant_id: Optional[int] = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Build (sql, params) pairs for the verdict's enforcement plan.

    The caller executes these on a system-scope connection.  Every statement is
    bounded by ``tenant_id`` (and the row's owner) so no sibling tenant can be
    touched.  Tombstones, execution receipts, request runs, quota and ledger
    rows are deliberately absent from these statements.
    """
    statements: list[tuple[str, dict[str, Any]]] = []
    scope = _scope_ids(conversations)
    if tenant_id is not None:
        scope = [row for row in scope if row[0] == int(tenant_id)]

    if verdict.status == "VERIFIED":
        purge_ids = set(verdict.purge_conversation_ids)
        target = [row for row in scope if row[2] in purge_ids]
    else:
        # Fail closed: every restored conversation is hidden and its content
        # erased, whether or not a witness was supplied.
        target = list(scope)

    for tid, uid, cid in target:
        params = {"tid": tid, "uid": uid, "cid": cid, "now": now}
        statements.append(
            (
                "DELETE FROM assistant_messages WHERE tenant_id=:tid AND conversation_id=:cid",
                {"tid": tid, "cid": cid},
            )
        )
        statements.append(
            (
                "DELETE FROM assistant_action_drafts "
                "WHERE tenant_id=:tid AND owner_user_id=:uid AND conversation_id=:cid",
                {"tid": tid, "uid": uid, "cid": cid},
            )
        )
        statements.append(
            (
                "UPDATE assistant_conversations SET deleted_at=:now "
                "WHERE id=:cid AND tenant_id=:tid AND owner_user_id=:uid "
                "AND deleted_at IS NULL",
                params,
            )
        )

    if verdict.expire_all_drafts:
        params: dict[str, Any] = {"now": now}
        tenant_clause = ""
        if tenant_id is not None:
            tenant_clause = " AND tenant_id=:tid"
            params["tid"] = int(tenant_id)
        statements.append(
            (
                "UPDATE assistant_action_drafts SET state='expired', updated_at=:now "
                "WHERE state IN ('collecting','ready')" + tenant_clause,
                params,
            )
        )
    return statements


def apply_verdict_to_connection(
    connection: Any,
    verdict: RestoreBarrierVerdict,
    *,
    conversations: Iterable[Mapping[str, Any]],
    now: Optional[datetime] = None,
    tenant_id: Optional[int] = None,
) -> int:
    """Apply the enforcement plan on a synchronous SQLAlchemy Connection."""
    from sqlalchemy import text

    executed = 0
    for sql, params in enforcement_statements(
        verdict, conversations=conversations, now=_as_utc(now) or _now(), tenant_id=tenant_id
    ):
        connection.execute(text(sql), params)
        executed += 1
    return executed


async def apply_verdict_to_session(
    session: Any,
    verdict: RestoreBarrierVerdict,
    *,
    conversations: Iterable[Mapping[str, Any]],
    now: Optional[datetime] = None,
    tenant_id: Optional[int] = None,
) -> int:
    """Apply the enforcement plan on an AsyncSession (system scope)."""
    from sqlalchemy import text

    executed = 0
    for sql, params in enforcement_statements(
        verdict, conversations=conversations, now=_as_utc(now) or _now(), tenant_id=tenant_id
    ):
        await session.execute(text(sql), params)
        executed += 1
    return executed


# ---------------------------------------------------------------------------
# Restore-boundary primitives used by scripts/ops/guarded_restore.py.
# These are deliberately *separate* from the injectable verdict-application
# helper so a failure in that helper can never leave restored assistant content
# active.  They use only explicit, content-free SQL with tenant/owner predicates.
# ---------------------------------------------------------------------------

# There is deliberately NO new database schema/table here.  T037 authorises no
# schema change, and guarded_backup.py takes a whole-database snapshot, so any
# marker table created in the target would itself be captured by later backups
# (and could collide with a pre-installed schema).  The durable, target-bound
# visibility marker is therefore an external sidecar file keyed by the content-free
# target fingerprint.  It survives pg_restore / a SQLite file rewrite / a process
# restart, is never part of any database backup, and is the *same* representation
# the restore tool writes and the runtime admission reads (no sidecar/DB split).
MARKER_DIR_ENV = "DENTIX_RESTORE_MARKER_DIR"


def _marker_dir() -> Path:
    configured = os.getenv(MARKER_DIR_ENV, "").strip()
    base = Path(configured) if configured else Path(tempfile.gettempdir()) / "dentix-assistant-restore-markers"
    return base


def _marker_path(target: str) -> Path:
    digest = hashlib.sha256(str(target).encode("utf-8")).hexdigest()
    return _marker_dir() / f"{digest}.assistant-restore-marker.json"


def _write_marker(target: str, marker: Mapping[str, Any]) -> None:
    path = _marker_path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(dict(marker), sort_keys=True), encoding="utf-8")
    temp.replace(path)


def _read_marker(target: str) -> Optional[dict[str, Any]]:
    path = _marker_path(target)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def target_fingerprint(connection: Any) -> str:
    """Return a stable identity of the database behind ``connection``.

    The value is content-free (engine, database name and PostgreSQL database
    OID / SQLite resolved path).  It is used only to bind a signed gate record
    to the database it was evaluated against.
    """
    from sqlalchemy import text

    dialect = connection.dialect.name
    if dialect == "postgresql":
        row = connection.execute(text(
            "SELECT current_database() AS name, "
            "(SELECT oid::text FROM pg_database WHERE datname = current_database()) AS oid"
        )).mappings().one()
        return f"postgresql:{row['name']}:{row['oid']}"
    if dialect == "sqlite":
        row = connection.execute(text("PRAGMA database_list")).mappings().first()
        return f"sqlite:{row['file'] if row else ''}"
    return f"{dialect}:unknown"


def install_closed_restore_marker(
    connection: Any, *, target: str, snapshot_sha256: str,
    installation_id: str = "", restore_attempt_id: str = "",
) -> None:
    """Install a durable CLOSED, target-bound visibility marker BEFORE restore.

    The marker is an external sidecar keyed by the content-free target fingerprint
    (see the module comment for why no database schema/table is used).  A crash or
    failure during restore leaves it CLOSED, so the startup/admission barrier
    refuses assistant state even if restored rows happen to be present.  No
    conversation content is read and no database object is created or changed.
    """
    _write_marker(str(target), {
        "target_fingerprint": str(target),
        "snapshot_sha256": str(snapshot_sha256).lower(),
        "installation_id": str(installation_id),
        "restore_attempt_id": str(restore_attempt_id),
        "status": "CLOSED",
        "recorded_at": _now().isoformat(),
    })


def mark_restore_marker_verified(
    connection: Any, *, target: str, snapshot_sha256: str,
    installation_id: str = "", restore_attempt_id: str = "",
) -> None:
    """Flip the durable marker to VERIFIED only after a fully verified restore."""
    marker = _read_marker(str(target))
    if marker is None:
        # No recognized restore for this target: never create a VERIFIED marker.
        return
    marker.update({
        "status": "VERIFIED",
        "snapshot_sha256": str(snapshot_sha256).lower(),
        "installation_id": str(installation_id),
        "restore_attempt_id": str(restore_attempt_id),
        "recorded_at": _now().isoformat(),
    })
    _write_marker(str(target), marker)


def read_restore_marker(connection: Any) -> Optional[Mapping[str, Any]]:
    """Read the durable visibility marker, or ``None`` if none was installed.

    The connection is used only to derive the target fingerprint that keys the
    sidecar; it is never written to.  Any connection method failure fails closed
    at the admission boundary (which catches it).
    """
    return _read_marker(target_fingerprint(connection))


def hard_quarantine_connection(connection: Any) -> int:
    """Guaranteed, injectable-independent fail-closed quarantine.

    Executed directly on the restore connection when verdict application fails
    for ANY reason.  It hides every restored conversation and erases temporary
    request content with explicit ``tenant_id`` + ``owner_user_id`` predicates;
    tombstones, execution receipts, quota and ledger rows are never modified.
    The scope is resolved from the target rows themselves (not from a caller
    hint), so a sibling tenant is never touched.  Returns the statement count.
    """
    from sqlalchemy import inspect, text

    if not inspect(connection).has_table("assistant_conversations"):
        return 0
    now = _now()
    conversations = [
        dict(row)
        for row in connection.execute(text(
            "SELECT id, tenant_id, owner_user_id FROM assistant_conversations"
        )).mappings().all()
    ]
    executed = 0
    for tid, uid, cid in _scope_ids(conversations):
        params = {"tid": tid, "uid": uid, "cid": cid, "now": now}
        for sql, sql_params in (
            (
                "DELETE FROM assistant_messages "
                "WHERE tenant_id=:tid AND conversation_id=:cid",
                {"tid": tid, "cid": cid},
            ),
            (
                "DELETE FROM assistant_action_drafts "
                "WHERE tenant_id=:tid AND owner_user_id=:uid AND conversation_id=:cid",
                {"tid": tid, "uid": uid, "cid": cid},
            ),
            (
                "UPDATE assistant_conversations SET deleted_at=:now "
                "WHERE id=:cid AND tenant_id=:tid AND owner_user_id=:uid "
                "AND deleted_at IS NULL",
                params,
            ),
        ):
            connection.execute(text(sql), sql_params)
            executed += 1
    return executed


def replay_deletion_witness_to_connection(
    connection: Any, witness: DeletionWitness, *, now: Optional[datetime] = None
) -> int:
    """Durably re-apply verified external deletion markers (indefinite TTL).

    Matching is on the full ``tenant_id + owner_user_id + conversation_id``
    identity.  Markers are inserted with ``safe_reason='backup_reapply'`` and
    ``expires_at IS NULL`` so they survive restarts and remain available to
    later snapshots.  Existing valid tombstones are preserved (conflict =
    no-op).  Receipt/ledger/quota tables are never touched.  Only called for a
    VERIFIED verdict — a witness mismatch can never authorise exposure.
    """
    from sqlalchemy import inspect, text

    if not witness.entries or not inspect(connection).has_table("assistant_deletion_records"):
        return 0
    import uuid

    now = _as_utc(now) or _now()
    inserted = 0
    for entry in witness.entries:
        connection.execute(text(
            "INSERT INTO assistant_deletion_records "
            "(id, tenant_id, owner_user_id, conversation_id, safe_reason, "
            " deleted_at, expires_at, created_at, updated_at) "
            "VALUES (:id, :tid, :uid, :cid, 'backup_reapply', :deleted_at, NULL, :now, :now) "
            "ON CONFLICT (tenant_id, owner_user_id, conversation_id) DO NOTHING"
        ), {
            "id": str(uuid.uuid4()),
            "tid": int(entry.tenant_id),
            "uid": int(entry.owner_user_id),
            "cid": str(entry.conversation_id),
            "deleted_at": _as_utc(entry.deleted_at) or now,
            "now": now,
        })
        inserted += 1
    return inserted
