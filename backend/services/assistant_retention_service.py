"""T036 (A07) — conversation expiry, early-deletion purge and diagnostic redaction.

Scope / invariants (SPEC §5 §7, D09/D10/D23/D24, T006 evidence, T014/T015/T020/T022):
- The 30-day conversation lifetime is measured from the most recent message
  (`last_message_at`); an empty conversation anchors at `created_at`.  The stored
  `expires_at` must equal ``anchor + 30 days`` and expiry is a strict ``> now``
  display/admission test (exact UTC boundary is inclusive-expired).
- A soft-deleted conversation blocks display and *any* new draft execution
  immediately (the public entry points already check deleted_at/expires_at and
  the tombstone).  The purge deadline is 24h after `deleted_at`. Soft-deleted
  rows are eligible on the next batch. Workers drain bounded batches and emit
  backlog metrics for monitoring that deadline.
- Durable tombstones (`assistant_deletion_records`) are NEVER deleted here.
  Execution receipts (`assistant_executions`), request-run reconciliation
  evidence (`assistant_request_runs`), clinical notes, payments and quota rows
  are NEVER touched by the content purge.
- An already-claimed execution must settle through delete/expiry/purge.  When a
  conversation still has an executing/uncertain claim, only a *hidden identity
  shell* is kept (conversation identity + draft identity + content-free digest);
  messages and erasable encrypted parameters are purged by the deadline.  A
  later batch clears the obsolete shell once the claim reaches a terminal state.
- Diagnostic redaction at 90 days clears only `provider_request_ref`.  The
  durable allowlist (error type, stage, duration, model, consumption, receipt
  refs) is preserved verbatim.  Rows whose reconcilable state is still open are
  counted as deferred *before* LIMIT so they cannot starve later due rows.
- The worker runs on the existing authorised system (BYPASSRLS) session via the
  caller-supplied `db`; every DML carries explicit tenant/owner predicates.
  No `rls.bypass_rls` GUC, no broad bypass, no app-role grant, no new scheduler.
- The automated producer is disabled by default (`ASSISTANT_RETENTION_SCHEDULER_ENABLED`);
  a single batch is always independently invocable.  This module does NOT enable
  live conversation persistence or tombstone purging.
- All public boundaries (CLI, outbox handler, scheduler flow) surface only a
  fixed sanitized failure code.  No exception body or traceback can reach a
  job record, outbox `error_message`, CLI output or scheduler log.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy import and_, delete, exists, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import (
    get_assistant_retention_batch_size,
    is_assistant_retention_scheduler_enabled,
)
from backend.core.logging_sanitizer import sanitize_text
from backend.models.assistant import (
    CONVERSATION_RETENTION_DAYS,
    DIAGNOSTIC_RETENTION_DAYS,
    AssistantActionDraft,
    AssistantConversation,
    AssistantDeletionRecord,
    AssistantExecution,
    AssistantMessage,
    AssistantRequestRun,
)
from backend.services.assistant_storage import record_conversation_deletion
from backend.services.event_service import event_service
from backend.services.job_service import JobService

logger = logging.getLogger(__name__)

# Retention windows are fixed by approved product decisions; they are not
# runtime-tunable so a configuration change cannot silently weaken privacy.
ACTIVE_PURGE_HOURS = 24
CONVERSATION_RETENTION = timedelta(days=CONVERSATION_RETENTION_DAYS)
DIAGNOSTIC_RETENTION = timedelta(days=DIAGNOSTIC_RETENTION_DAYS)
ACTIVE_PURGE_WINDOW = timedelta(hours=ACTIVE_PURGE_HOURS)

RETENTION_JOB_NAME = "assistant_retention_purge"
RETENTION_EVENT_TYPE = "system.assistant_retention.requested"
# Dedicated, stable advisory key (distinct from the backup scheduler key).
RETENTION_ADVISORY_LOCK_KEY = 0x44454E5449585254  # "DENTIXRT"
RETENTION_SCHEDULE_INTERVAL = timedelta(minutes=1)
# A bounded continuation chain drains a large backlog promptly without an
# unbounded event storm.  Each follow-up event is content-free.
MAX_CONTINUATION_EVENTS = 16
SAFE_FAILURE_CODE = "assistant_retention_batch_failed"
SAFE_OVERLAP_CODE = "assistant_retention_batch_overlap"
# Open claim states that keep an identity shell alive until settlement.
OPEN_CLAIM_STATES = ("executing", "uncertain")
# Erase the encrypted payload while retaining the draft identity and digest
# for an already-claimed writer. Internal finalization uses the claim held in
# memory and the locked receipt, so it never decodes this marker.
ERASED_DRAFT_PARAMS_MARKER = "t036-retention-erased-draft-parameters"

# D23: diagnostic fields that are durable by contract and must survive redaction.
# Anything not in this allowlist that could carry provider-side patient text is
# redacted (currently only provider_request_ref).
DIAGNOSTIC_DURABLE_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "tenant_id",
        "owner_user_id",
        "client_request_id",
        "conversation_id",
        "ai_reservation_id",
        "provider_window_id",
        "provider_profile_id",
        "limit_group",
        "model_name",
        "dispatch_state",
        "attempt_count",
        "retry_count",
        "estimated_input_tokens",
        "estimated_output_tokens",
        "actual_input_tokens",
        "actual_output_tokens",
        "actual_total_tokens",
        "latency_ms",
        "safe_error_code",
        "execution_receipt_refs",
        "diagnostic_expires_at",
        "dispatched_at",
        "completed_at",
        "created_at",
        "updated_at",
    }
)
# The only diagnostic field that is cleared; it is an opaque provider request
# reference that can be used to retrieve provider-side request text.
DIAGNOSTIC_REDACTED_FIELDS: frozenset[str] = frozenset({"provider_request_ref"})


class RetentionWorkerError(RuntimeError):
    """Fixed, content-free failure surfaced at public worker/outbox boundaries."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def conversation_expiry_anchor(conv: AssistantConversation) -> datetime:
    """Return the timestamp the 30-day lifetime is measured from.

    Empty conversations (no message appended yet) anchor at ``created_at``.
    """
    anchor = _as_utc(conv.last_message_at) or _as_utc(conv.created_at)
    if anchor is None:  # pragma: no cover - defensive: created_at is non-null
        raise ValueError("Conversation has no expiry anchor")
    return anchor


def compute_conversation_expires_at(anchor: datetime) -> datetime:
    """Pure deadline derivation, used by tests to assert exact UTC boundaries."""
    return _as_utc(anchor) + CONVERSATION_RETENTION  # type: ignore[operator]


def is_conversation_expired(conv: AssistantConversation, now: datetime) -> bool:
    """Strict boundary: at expires_at the conversation is already expired."""
    expires_at = _as_utc(conv.expires_at)
    return expires_at is None or expires_at <= _as_utc(now)  # type: ignore[operator]


def is_purge_due(deleted_at: Optional[datetime], now: datetime) -> bool:
    """A soft-deleted conversation is purge-eligible immediately (24h is a max)."""
    deleted = _as_utc(deleted_at)
    return deleted is not None and deleted <= _as_utc(now)  # type: ignore[operator]


def is_diagnostic_redaction_due(diagnostic_expires_at: Optional[datetime], now: datetime) -> bool:
    expires = _as_utc(diagnostic_expires_at)
    return expires is not None and expires <= _as_utc(now)  # type: ignore[operator]


def redact_diagnostic_fields(run: AssistantRequestRun) -> bool:
    """Clear only non-allowlisted diagnostic fields; never touch receipt metadata.

    Returns True when at least one field was redacted.  `execution_receipt_refs`,
    `safe_error_code`, dispatch state, counters and model/consumption fields are
    deliberately left untouched so uncertain-execution reconciliation survives.
    """
    changed = False
    for name in DIAGNOSTIC_REDACTED_FIELDS:
        if getattr(run, name, None) is not None:
            setattr(run, name, None)
            changed = True
    return changed


@dataclass
class RetentionBatchResult:
    """Content-free outcome of one bounded retention batch.

    All fields are counters/durations; no patient text, content, secret or
    provider payload is ever embedded.  Defaults are zero so the metric remains
    safe even before a batch has run.
    """

    status: str = "success"
    conversations_purged: int = 0
    expired_conversations_purged: int = 0
    legacy_tombstones_reconciled: int = 0
    messages_deleted: int = 0
    drafts_deleted: int = 0
    tombstones_written: int = 0
    diagnostics_redacted: int = 0
    deferred_uncertain_runs: int = 0
    identity_shells_retained: int = 0
    shells_cleared: int = 0
    contended_conversations: int = 0
    missing_conversations: int = 0
    backlog_remaining: int = 0
    oldest_pending_age_seconds: int = 0
    batch_size: int = 0
    continuations_emitted: int = field(default=0)

    def as_safe_dict(self) -> dict[str, Any]:
        """Metric-only projection: no patient text, content, or secrets."""
        return asdict(self)


async def _try_retention_lock(db: AsyncSession) -> bool:
    """Serialise retention batches across workers on PostgreSQL.

    Transaction-scoped advisory lock; released on commit/rollback.  Never a GUC
    bypass — this only coordinates workers that already use the system scope.
    """
    if db.get_bind().dialect.name != "postgresql":  # pragma: no cover - PG task
        return True
    return bool(
        (
            await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:key)"),
                {"key": RETENTION_ADVISORY_LOCK_KEY},
            )
        ).scalar_one()
    )


def _open_claim_predicate(alias: Any) -> Any:
    """SQL predicate for an open executing/uncertain claim on the same owner scope."""
    return alias.state.in_(OPEN_CLAIM_STATES)


async def _open_claim_exists(
    db: AsyncSession, *, tenant_id: int, owner_user_id: int, conversation_id: str
) -> bool:
    """True while a prior execution/draft still needs its identity to settle."""
    exec_exists = await db.execute(
        select(AssistantExecution.id).where(
            AssistantExecution.tenant_id == tenant_id,
            AssistantExecution.owner_user_id == owner_user_id,
            AssistantExecution.conversation_id == conversation_id,
            _open_claim_predicate(AssistantExecution),
        ).limit(1)
    )
    if exec_exists.first() is not None:
        return True
    draft_exists = await db.execute(
        select(AssistantActionDraft.id).where(
            AssistantActionDraft.tenant_id == tenant_id,
            AssistantActionDraft.owner_user_id == owner_user_id,
            AssistantActionDraft.conversation_id == conversation_id,
            _open_claim_predicate(AssistantActionDraft),
        ).limit(1)
    )
    return draft_exists.first() is not None


async def _lock_scoped_conversation_and_drafts(
    db: AsyncSession, *, tenant_id: int, owner_user_id: int, conversation_id: str
) -> Optional[AssistantConversation]:
    """Lock the *actual* scoped conversation row, then its drafts (id ASC).

    Returns the locked conversation row, or ``None`` when the row is missing or
    contended (``FOR UPDATE SKIP LOCKED``).  Callers MUST skip every state
    evaluation and content mutation when ``None`` — a missing or contended row
    can never justify an unscoped mutation.  The row order matches the
    delete/confirm protocols: conversation -> drafts (id ASC) -> claim/receipt.
    """
    if db.get_bind().dialect.name != "postgresql":  # pragma: no cover - PG task
        return (
            await db.execute(
                select(AssistantConversation)
                .where(
                    AssistantConversation.id == conversation_id,
                    AssistantConversation.tenant_id == tenant_id,
                    AssistantConversation.owner_user_id == owner_user_id,
                )
            )
        ).scalars().first()
    conv = (
        await db.execute(
            select(AssistantConversation)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == tenant_id,
                AssistantConversation.owner_user_id == owner_user_id,
            )
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()
    if conv is None:
        return None
    await db.execute(
        select(AssistantActionDraft.id)
        .where(
            AssistantActionDraft.conversation_id == conversation_id,
            AssistantActionDraft.tenant_id == tenant_id,
            AssistantActionDraft.owner_user_id == owner_user_id,
        )
        .order_by(AssistantActionDraft.id.asc())
        .with_for_update(skip_locked=True)
    )
    return conv


async def _scoped_conversation_exists(
    db: AsyncSession, *, tenant_id: int, owner_user_id: int, conversation_id: str
) -> bool:
    """Distinguish a missing row from a contended one (no lock, no mutation)."""
    return (
        await db.execute(
            select(AssistantConversation.id)
            .where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == tenant_id,
                AssistantConversation.owner_user_id == owner_user_id,
            )
            .limit(1)
        )
    ).first() is not None


async def _ensure_deletion_record(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner_user_id: int,
    conversation_id: str,
    deleted_at: datetime,
    safe_reason: str,
) -> bool:
    """Insert a tombstone only when no coherent one already exists.

    Prevents a duplicate marker on a retry of an interrupted batch and reuses
    an already-existing coherent tombstone (legacy soft-deleted rows included).
    """
    existing = (
        await db.execute(
            select(AssistantDeletionRecord.id).where(
                AssistantDeletionRecord.tenant_id == tenant_id,
                AssistantDeletionRecord.owner_user_id == owner_user_id,
                AssistantDeletionRecord.conversation_id == conversation_id,
            )
        )
    ).first()
    if existing is not None:
        return False
    record_conversation_deletion(
        db,  # type: ignore[arg-type]
        tenant_id=tenant_id,
        owner_user_id=owner_user_id,
        conversation_id=conversation_id,
        safe_reason=safe_reason,
        deleted_at=deleted_at,
    )
    # Production system sessions have autoflush disabled. Make the new
    # marker visible to the completion UPDATE in this same transaction.
    await db.flush()
    return True


async def _complete_deletion_record(
    db: AsyncSession, *, tenant_id: int, owner_user_id: int, conversation_id: str, current: datetime
) -> None:
    """Mark a due tombstone's content as purged (never delete the tombstone)."""
    await db.execute(
        update(AssistantDeletionRecord)
        .where(
            AssistantDeletionRecord.tenant_id == tenant_id,
            AssistantDeletionRecord.owner_user_id == owner_user_id,
            AssistantDeletionRecord.conversation_id == conversation_id,
            AssistantDeletionRecord.purge_completed_at.is_(None),
        )
        .values(purge_completed_at=current)
    )


async def _purge_conversation_content(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner_user_id: int,
    conversation_id: str,
    current: datetime,
    keep_identity_shell: bool,
) -> tuple[int, int]:
    """Delete messages and drafts; optionally keep an erasable identity shell.

    The caller MUST already hold the conversation -> drafts lock (via
    ``_lock_scoped_conversation_and_drafts`` or the shell-cleanup selection), so
    this function never re-acquires a lock and never mutates an unscoped row.
    Returns ``(messages_deleted, drafts_deleted)``.  Tombstones, receipts,
    request runs, clinical notes, payments and quota rows are never touched.
    """
    msg_count = (
        await db.execute(
            delete(AssistantMessage).where(
                AssistantMessage.tenant_id == tenant_id,
                AssistantMessage.conversation_id == conversation_id,
            )
        )
    ).rowcount

    if keep_identity_shell:
        # Erase the erasable encrypted parameters of the claims that still need
        # identity to settle; retain the content-free payload_digest as proof.
        draft_count = (
            await db.execute(
                update(AssistantActionDraft)
                .where(
                    AssistantActionDraft.tenant_id == tenant_id,
                    AssistantActionDraft.owner_user_id == owner_user_id,
                    AssistantActionDraft.conversation_id == conversation_id,
                    _open_claim_predicate(AssistantActionDraft),
                )
                .values(
                    encrypted_parameters=ERASED_DRAFT_PARAMS_MARKER,
                    encryption_key_id=None,
                    updated_at=current,
                )
            )
        ).rowcount
        # Any terminal drafts do not need identity: remove them from the shell.
        await db.execute(
            delete(AssistantActionDraft).where(
                AssistantActionDraft.tenant_id == tenant_id,
                AssistantActionDraft.owner_user_id == owner_user_id,
                AssistantActionDraft.conversation_id == conversation_id,
                ~_open_claim_predicate(AssistantActionDraft),
            )
        )
    else:
        draft_count = (
            await db.execute(
                delete(AssistantActionDraft).where(
                    AssistantActionDraft.tenant_id == tenant_id,
                    AssistantActionDraft.owner_user_id == owner_user_id,
                    AssistantActionDraft.conversation_id == conversation_id,
                )
            )
        ).rowcount

    if not keep_identity_shell:
        await db.execute(
            delete(AssistantConversation).where(
                AssistantConversation.id == conversation_id,
                AssistantConversation.tenant_id == tenant_id,
                AssistantConversation.owner_user_id == owner_user_id,
            )
        )
    return int(msg_count or 0), int(draft_count or 0)


def _eligible_diagnostic_predicate() -> Any:
    """SQL predicate: a diagnostic row whose reference may be redacted now.

    R3: deferral is bound to *that exact run's* real reconciliation requirement
    only — a completed request is redacted even when a different request under
    the same conversation is still pending/uncertain.  The predicate is used
    identically for selection, accounting and bounded work and is applied in
    the SELECT's WHERE clause (before LIMIT), so a deferred row can never occupy
    a slot in a bounded batch and starve later due rows.
    """
    return ~AssistantRequestRun.dispatch_state.in_(("dispatched", "uncertain"))


async def _count_deferred_diagnostics(db: AsyncSession, *, current: datetime) -> int:
    """Content-free SQL aggregate of due diagnostic rows deferred at this cutoff."""
    return int(
        (
            await db.execute(
                select(func.count()).select_from(AssistantRequestRun).where(
                    AssistantRequestRun.diagnostic_expires_at <= current,  # type: ignore[operator]
                    AssistantRequestRun.provider_request_ref.is_not(None),
                    ~_eligible_diagnostic_predicate(),
                )
            )
        ).scalar_one()
    )


async def count_due_retention_backlog(db: AsyncSession, *, now: Optional[datetime] = None) -> int:
    """Content-free SQL aggregate of conversations with purge work due at ``now``.

    A single `COUNT(*) ... UNION` query avoids materialising every candidate id
    into Python on each batch while still de-duplicating the three sources.
    """
    current = _as_utc(now) or _utcnow()
    rows = (
        await db.execute(
            text(
                """
                SELECT count(*) FROM (
                    SELECT conversation_id AS cid FROM assistant_deletion_records
                     WHERE purge_completed_at IS NULL AND deleted_at <= :current
                    UNION
                    SELECT id AS cid FROM assistant_conversations
                     WHERE deleted_at IS NULL AND expires_at <= :current
                    UNION
                    SELECT c.id AS cid FROM assistant_conversations c
                     WHERE c.deleted_at IS NOT NULL AND c.deleted_at <= :current
                       AND NOT EXISTS (
                           SELECT 1 FROM assistant_deletion_records d
                            WHERE d.tenant_id = c.tenant_id
                              AND d.owner_user_id = c.owner_user_id
                              AND d.conversation_id = c.id
                       )
                ) AS pending
                """
            ),
            {"current": current},
        )
    ).scalar_one()
    return int(rows)


async def run_assistant_retention_batch(
    db: AsyncSession,
    *,
    now: Optional[datetime] = None,
    batch_size: Optional[int] = None,
    failure_hook: Optional[Callable[[str, RetentionBatchResult], None]] = None,
) -> RetentionBatchResult:
    """Run one bounded, rerunnable retention batch in a single transaction.

    The caller supplies the session (production: the isolated BYPASSRLS system
    job scope).  Every DELETE/UPDATE carries explicit tenant/owner predicates;
    candidates are ordered by their chronological deadline and locked with
    ``FOR UPDATE SKIP LOCKED`` so two workers cannot process the same row.  All
    work commits atomically; on any error the transaction is rolled back so a
    retry is idempotent. Soft-deleted rows are eligible on the next batch,
    and the scheduler uses bounded continuations to drain pending work.
    """
    current = _as_utc(now) or _utcnow()
    size = batch_size if batch_size is not None else get_assistant_retention_batch_size()
    if not 1 <= int(size) <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    result = RetentionBatchResult(batch_size=int(size))

    result.backlog_remaining = await count_due_retention_backlog(db, now=current)
    oldest = (
        await db.execute(
            select(AssistantDeletionRecord.deleted_at)
            .where(AssistantDeletionRecord.purge_completed_at.is_(None))
            .order_by(AssistantDeletionRecord.deleted_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if oldest is not None:
        result.oldest_pending_age_seconds = max(
            0, int((current - (_as_utc(oldest) or current)).total_seconds())  # type: ignore[operator]
        )

    if not await _try_retention_lock(db):
        result.status = "overlap"
        return result

    try:
        processed_keys: set[tuple[int, str]] = set()
        # Each target: (tenant_id, owner_user_id, conversation_id, deadline,
        #               is_expiry, reason, tombstone_reason)
        targets: list[tuple[int, int, str, datetime, bool, str, str]] = []

        # Skip contended parents before applying LIMIT. Selecting and locking
        # tombstones first lets the oldest contended row consume a batch slot.
        matching_parent = and_(
            AssistantConversation.id == AssistantDeletionRecord.conversation_id,
            AssistantConversation.tenant_id == AssistantDeletionRecord.tenant_id,
            AssistantConversation.owner_user_id == AssistantDeletionRecord.owner_user_id,
        )
        pending = (
            await db.execute(
                select(AssistantDeletionRecord)
                .join(AssistantConversation, matching_parent)
                .where(
                    AssistantDeletionRecord.purge_completed_at.is_(None),
                    AssistantDeletionRecord.deleted_at <= current,
                )
                .order_by(
                    AssistantDeletionRecord.deleted_at.asc(),
                    AssistantDeletionRecord.tenant_id.asc(),
                    AssistantDeletionRecord.conversation_id.asc(),
                )
                .limit(int(size))
                .with_for_update(of=AssistantConversation, skip_locked=True)
            )
        ).scalars().all()
        for record in pending:
            tid = int(record.tenant_id)
            uid = int(record.owner_user_id)
            cid = str(record.conversation_id)
            if (tid, cid) in processed_keys:
                continue
            processed_keys.add((tid, cid))
            targets.append(
                (tid, uid, cid, _as_utc(record.deleted_at) or current, False, "tombstone", "")
            )

        # 2) Legacy soft-deleted rows with no tombstone: reconcile them rather
        # than leaving them resident forever.  Scoped before LIMIT by tenant/owner.
        if len(targets) < int(size):
            remaining = int(size) - len(targets)
            legacy = (
                await db.execute(
                    select(AssistantConversation)
                    .where(
                        AssistantConversation.deleted_at.is_not(None),
                        AssistantConversation.deleted_at <= current,  # type: ignore[operator]
                        ~exists(
                            select(AssistantDeletionRecord.id).where(
                                AssistantDeletionRecord.tenant_id
                                == AssistantConversation.tenant_id,
                                AssistantDeletionRecord.owner_user_id
                                == AssistantConversation.owner_user_id,
                                AssistantDeletionRecord.conversation_id
                                == AssistantConversation.id,
                            )
                        ),
                    )
                    .order_by(
                        AssistantConversation.deleted_at.asc(),
                        AssistantConversation.tenant_id.asc(),
                        AssistantConversation.id.asc(),
                    )
                    .limit(remaining)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            for conv in legacy:
                key = (int(conv.tenant_id), str(conv.id))
                if key in processed_keys:
                    continue
                processed_keys.add(key)
                deadline = _as_utc(conv.deleted_at) or current
                targets.append(
                    (int(conv.tenant_id), int(conv.owner_user_id), str(conv.id),
                     deadline, False, "legacy", "user_deleted")
                )

        # 3) Conversations expired by the 30-day lifetime that have no tombstone.
        # The lifecycle transition (deleted_at) and tombstone are written only
        # AFTER the scoped row is locked in the processing loop, so an interrupted
        # or contended batch can never leave a duplicate marker or a live shell.
        if len(targets) < int(size):
            remaining = int(size) - len(targets)
            expired = (
                await db.execute(
                    select(AssistantConversation)
                    .where(
                        AssistantConversation.deleted_at.is_(None),
                        AssistantConversation.expires_at <= current,  # type: ignore[operator]
                    )
                    .order_by(
                        AssistantConversation.expires_at.asc(),
                        AssistantConversation.tenant_id.asc(),
                        AssistantConversation.id.asc(),
                    )
                    .limit(remaining)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            for conv in expired:
                key = (int(conv.tenant_id), str(conv.id))
                if key in processed_keys:
                    continue
                processed_keys.add(key)
                deadline = _as_utc(conv.expires_at) or current
                targets.append(
                    (int(conv.tenant_id), int(conv.owner_user_id), str(conv.id),
                     deadline, True, "expiry", "retention_expired")
                )

        if failure_hook is not None:
            failure_hook("after_selection", result)

        # 4) Lock the ACTUAL scoped conversation row BEFORE evaluating open claim
        # state or mutating any content.  Deadline order is preserved.  A contended
        # row is left pending while other eligible rows in the batch still run.
        targets.sort(key=lambda t: (t[3], t[0], t[2]))
        for tid, uid, cid, deadline, is_expiry, reason, tomb_reason in targets:
            if failure_hook is not None:
                failure_hook("before_purge", result)
            conv = await _lock_scoped_conversation_and_drafts(
                db, tenant_id=tid, owner_user_id=uid, conversation_id=cid
            )
            if conv is None:
                if await _scoped_conversation_exists(
                    db, tenant_id=tid, owner_user_id=uid, conversation_id=cid
                ):
                    # Row exists but is held by a live confirmation/DELETE.  Leave
                    # all content and the tombstone pending for a later batch.
                    result.contended_conversations += 1
                else:
                    # Row is genuinely gone: there is no content to purge, so
                    # close its due tombstone without any unscoped mutation.
                    result.missing_conversations += 1
                    await _complete_deletion_record(
                        db, tenant_id=tid, owner_user_id=uid, conversation_id=cid, current=current
                    )
                continue

            # Lock is held: now evaluate the claim and atomically transition the
            # lifecycle.  Expiry (like manual delete) becomes logically deleted
            # immediately, even when an identity shell is retained for settlement.
            keep_shell = await _open_claim_exists(
                db, tenant_id=tid, owner_user_id=uid, conversation_id=cid
            )
            if tomb_reason:
                if await _ensure_deletion_record(
                    db, tenant_id=tid, owner_user_id=uid, conversation_id=cid,
                    deleted_at=deadline, safe_reason=tomb_reason,
                ):
                    result.tombstones_written += 1
                    if reason == "legacy":
                        result.legacy_tombstones_reconciled += 1
            if conv.deleted_at is None:
                await db.execute(
                    update(AssistantConversation)
                    .where(
                        AssistantConversation.id == cid,
                        AssistantConversation.tenant_id == tid,
                        AssistantConversation.owner_user_id == uid,
                        AssistantConversation.deleted_at.is_(None),
                    )
                    .values(deleted_at=deadline, updated_at=current)
                    .execution_options(synchronize_session=False)
                )
            msg_count, draft_count = await _purge_conversation_content(
                db,
                tenant_id=tid,
                owner_user_id=uid,
                conversation_id=cid,
                current=current,
                keep_identity_shell=keep_shell,
            )
            result.messages_deleted += msg_count
            result.drafts_deleted += draft_count
            if keep_shell:
                result.identity_shells_retained += 1
            else:
                result.conversations_purged += 1
                if is_expiry:
                    result.expired_conversations_purged += 1
            # Mark the tombstone complete: its content is purged.  The tombstone
            # itself (and all receipts/evidence) is indefinite and never deleted.
            await _complete_deletion_record(
                db, tenant_id=tid, owner_user_id=uid, conversation_id=cid, current=current
            )

        # 5) Clear obsolete shells once every prior claim has settled.  Bounded
        # by remaining capacity; no new public read/replay path is introduced.
        if len(processed_keys) < int(size):
            remaining = int(size) - len(processed_keys)
            shells = (
                await db.execute(
                    select(AssistantConversation)
                    .where(
                        AssistantConversation.deleted_at.is_not(None),
                        exists(
                            select(AssistantDeletionRecord.id).where(
                                AssistantDeletionRecord.tenant_id
                                == AssistantConversation.tenant_id,
                                AssistantDeletionRecord.owner_user_id
                                == AssistantConversation.owner_user_id,
                                AssistantDeletionRecord.conversation_id
                                == AssistantConversation.id,
                                AssistantDeletionRecord.purge_completed_at.is_not(None),
                            )
                        ),
                        ~exists(
                            select(AssistantExecution.id).where(
                                AssistantExecution.tenant_id == AssistantConversation.tenant_id,
                                AssistantExecution.owner_user_id
                                == AssistantConversation.owner_user_id,
                                AssistantExecution.conversation_id == AssistantConversation.id,
                                _open_claim_predicate(AssistantExecution),
                            )
                        ),
                        ~exists(
                            select(AssistantActionDraft.id).where(
                                AssistantActionDraft.tenant_id == AssistantConversation.tenant_id,
                                AssistantActionDraft.owner_user_id
                                == AssistantConversation.owner_user_id,
                                AssistantActionDraft.conversation_id == AssistantConversation.id,
                                _open_claim_predicate(AssistantActionDraft),
                            )
                        ),
                    )
                    .order_by(
                        AssistantConversation.tenant_id.asc(),
                        AssistantConversation.id.asc(),
                    )
                    .limit(remaining)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            for conv in shells:
                key = (int(conv.tenant_id), str(conv.id))
                if key in processed_keys:
                    continue
                processed_keys.add(key)
                await _purge_conversation_content(
                    db,
                    tenant_id=key[0],
                    owner_user_id=int(conv.owner_user_id),
                    conversation_id=key[1],
                    current=current,
                    keep_identity_shell=False,
                )
                result.shells_cleared += 1

        # Complete markers for a missing parent only after servicing existing
        # conversations. Verify the full owner/tenant identity on the lookup.
        remaining = int(size) - len(processed_keys)
        if remaining > 0:
            orphan_markers = (
                await db.execute(
                    select(AssistantDeletionRecord)
                    .where(
                        AssistantDeletionRecord.purge_completed_at.is_(None),
                        AssistantDeletionRecord.deleted_at <= current,
                        ~exists(select(AssistantConversation.id).where(matching_parent)),
                    )
                    .order_by(AssistantDeletionRecord.deleted_at, AssistantDeletionRecord.id)
                    .limit(remaining)
                    .with_for_update(skip_locked=True)
                )
            ).scalars().all()
            for record in orphan_markers:
                await _complete_deletion_record(
                    db,
                    tenant_id=int(record.tenant_id),
                    owner_user_id=int(record.owner_user_id),
                    conversation_id=str(record.conversation_id),
                    current=current,
                )
                result.missing_conversations += 1

        # 6) Diagnostic redaction after 90 days.  The SAME per-run eligibility
        # predicate filters selection, accounting and bounded work BEFORE LIMIT,
        # so a completed request is redacted even when a sibling request is still
        # pending/uncertain, and a deferred row can never starve later due rows.
        result.deferred_uncertain_runs = await _count_deferred_diagnostics(db, current=current)
        diagnostic_rows = (
            await db.execute(
                select(AssistantRequestRun)
                .where(
                    AssistantRequestRun.diagnostic_expires_at <= current,  # type: ignore[operator]
                    AssistantRequestRun.provider_request_ref.is_not(None),
                    _eligible_diagnostic_predicate(),
                )
                .order_by(
                    AssistantRequestRun.tenant_id.asc(),
                    AssistantRequestRun.id.asc(),
                )
                .limit(int(size))
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
        for run in diagnostic_rows:
            if redact_diagnostic_fields(run):
                result.diagnostics_redacted += 1

        result.backlog_remaining = await count_due_retention_backlog(db, now=current)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise


@dataclass
class RetentionScheduleResult:
    status: str
    event_id: Optional[int] = None
    missed_run: bool = False


async def schedule_due_assistant_retention(
    db: AsyncSession,
    *,
    now: Optional[datetime] = None,
) -> RetentionScheduleResult:
    """Disabled-by-default producer: emit at most one durable retention event.

    Mirrors the existing backup-scheduler contract: off by default, advisory
    lock, outbox dedup, content-free payload.  It never processes content itself.
    """
    if not is_assistant_retention_scheduler_enabled():
        return RetentionScheduleResult("disabled")
    if not await _try_retention_lock(db):
        return RetentionScheduleResult("overlap")

    current = _as_utc(now) or _utcnow()
    # Dedup on an in-flight retention event of this type.
    from backend.models.domain_event import DomainEvent

    active_event = (
        await db.execute(
            select(DomainEvent)
            .where(
                DomainEvent.event_type == RETENTION_EVENT_TYPE,
                DomainEvent.status.in_(("pending", "processing")),
            )
            .order_by(DomainEvent.created_at.desc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).scalars().first()
    if active_event is not None:
        return RetentionScheduleResult("duplicate", event_id=active_event.id)

    from backend.models.system import BackgroundJob

    last_job = (
        await db.execute(
            select(BackgroundJob)
            .where(
                BackgroundJob.job_name == RETENTION_JOB_NAME,
                # An overlap is not completed work: only a real batch advances the
                # schedule so a contended tick cannot suppress the next one.
                BackgroundJob.status == "success",
            )
            .order_by(BackgroundJob.completed_at.desc())
            .limit(1)
        )
    ).scalars().first()
    interval = RETENTION_SCHEDULE_INTERVAL
    missed_run = False
    if last_job is not None and last_job.completed_at is not None:
        completed = _as_utc(last_job.completed_at) or current
        elapsed = current - completed  # type: ignore[operator]
        if elapsed < interval:
            return RetentionScheduleResult("not_due")
        missed_run = elapsed > interval + timedelta(hours=6)

    bucket = int(current.timestamp()) // int(interval.total_seconds())
    event = event_service.emit_event(
        db=db,
        event_type=RETENTION_EVENT_TYPE,
        aggregate_type="SystemAssistantRetention",
        aggregate_id=str(bucket),
        tenant_id=None,
        payload={
            "scheduled_for": current.isoformat(),
            "missed_run": missed_run,
        },
    )
    await db.commit()
    await db.refresh(event)
    return RetentionScheduleResult("scheduled", event_id=event.id, missed_run=missed_run)


async def execute_assistant_retention_event(
    db: AsyncSession,
    event: Any,
    *,
    system_session: Optional[AsyncSession] = None,
    now: Optional[datetime] = None,
    batch_size: Optional[int] = None,
    failure_hook: Optional[Callable[[str, RetentionBatchResult], None]] = None,
) -> RetentionBatchResult:
    """Run one retention event with content-free job success/failure evidence."""
    job = await JobService.start_job(db, RETENTION_JOB_NAME, triggered_by="outbox")
    # Capture the id before the batch runs: a failed batch rolls back the shared
    # session and expires ORM state, so re-reading job.id needs an IO greenlet.
    job_id = job.id
    try:
        result = await run_assistant_retention_batch(
            system_session or db, now=now, batch_size=batch_size, failure_hook=failure_hook
        )
    except Exception as exc:
        # Failure visibility is a closed outcome: a fixed safe code plus the
        # sanitized exception class name only.  No patient text, content, secret,
        # exception body or traceback can reach a job record, outbox error_message,
        # CLI output or scheduler log.
        safe_error = f"{SAFE_FAILURE_CODE}:{sanitize_text(type(exc).__name__, max_length=64)}"
        logger.error("assistant retention batch failed (%s)", safe_error)
        try:
            await JobService.complete_job(db, job_id, status="failed", error=safe_error)
        except Exception:
            await db.rollback()
        # Re-raise a fixed boundary error; `from None` drops the original context
        # so the outbox/event processor never serialises the raw exception.
        raise RetentionWorkerError(SAFE_FAILURE_CODE) from None

    if result.status == "overlap":
        # An overlap is a closed, safe outcome that is explicitly NOT completed
        # work; it must not advance the scheduler's last-success checkpoint.
        await JobService.complete_job(db, job_id, status="skipped", error=SAFE_OVERLAP_CODE)
        return result

    await JobService.complete_job(db, job_id, status="success")

    # Drain a remaining bounded backlog promptly with content-free follow-up
    # events instead of waiting for the next periodic scheduler tick.
    payload = dict(getattr(event, "payload", None) or {})
    continuation = int(payload.get("continuation", 0) or 0)
    if result.backlog_remaining > 0 and continuation < MAX_CONTINUATION_EVENTS:
        try:
            event_service.emit_event(
                db=db,
                event_type=RETENTION_EVENT_TYPE,
                aggregate_type="SystemAssistantRetention",
                aggregate_id=f"continuation-{continuation + 1}",
                tenant_id=None,
                payload={
                    "scheduled_for": (_as_utc(now) or _utcnow()).isoformat(),
                    "missed_run": False,
                    "continuation": continuation + 1,
                },
            )
            await db.commit()
            result.continuations_emitted = 1
        except Exception:
            await db.rollback()
            # A failed follow-up is non-fatal: the next scheduler tick retries.
    return result


async def run_retention_worker_once(
    *,
    db: Optional[AsyncSession] = None,
    now: Optional[datetime] = None,
    batch_size: Optional[int] = None,
) -> RetentionBatchResult:
    """Independently invocable single-batch worker entry point.

    Production callers omit ``db``: the existing system-role verification runs
    first and the isolated BYPASSRLS system session is then used.  Tests may
    pass their own system-scoped session.  This never turns on live persistence,
    tombstone purging, or a long-running scheduler.
    """
    if db is not None:
        return await run_assistant_retention_batch(db, now=now, batch_size=batch_size)
    from backend.database import system_session_scope, verify_system_database_role

    # Fail closed unless application/system roles are correctly isolated.
    await verify_system_database_role()
    async with system_session_scope() as system_db:
        return await run_assistant_retention_batch(
            system_db, now=now, batch_size=batch_size
        )
