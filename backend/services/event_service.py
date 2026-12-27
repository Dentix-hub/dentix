import json
import logging
from typing import Any, Dict
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from datetime import datetime, timezone, timedelta
from backend.models.domain_event import DomainEvent

logger = logging.getLogger(__name__)

# A claimed ("processing") event older than this lease is presumed lost to a
# worker crash and is reclaimed for redelivery. Must comfortably exceed the
# slowest legitimate handler runtime.
PROCESSING_LEASE_SECONDS = 900

_POLL_METRICS: Dict[str, int] = {
    "polls_total": 0,
    "idle_polls": 0,
    "idle_commits": 0,
    "claimed_events": 0,
    "reclaimed_leases": 0,
}


def get_outbox_poll_metrics() -> Dict[str, int]:
    """Return a snapshot of outbox polling/commit telemetry."""
    return dict(_POLL_METRICS)


def reset_outbox_poll_metrics() -> None:
    for key in _POLL_METRICS:
        _POLL_METRICS[key] = 0


class EventService:
    @staticmethod
    def emit_event(
        db: AsyncSession,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: Dict[str, Any],
        tenant_id: int = None
    ) -> DomainEvent:
        """
        Emits a domain event using the Transactional Outbox pattern.
        The event is saved in the same database transaction as the business operation.
        """
        event = DomainEvent(
            tenant_id=tenant_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=str(aggregate_id),
            payload=payload,
            status="pending",
            available_at=datetime.now(timezone.utc)
        )
        db.add(event)
        # We DO NOT commit here. The caller (service) must commit the transaction.
        return event

    @staticmethod
    def get_poll_metrics() -> Dict[str, int]:
        return get_outbox_poll_metrics()

    @staticmethod
    def reset_poll_metrics() -> None:
        reset_outbox_poll_metrics()

    @staticmethod
    async def recover_stale_processing(
        db: AsyncSession,
        lease_seconds: int = None,
        *,
        commit: bool = True,
    ) -> int:
        """Requeue events stuck in 'processing' (HIGH-10 crash recovery).

        A worker claims an event by committing status='processing' before the
        handler runs. If it crashes there, the event would otherwise be lost
        forever. Claimed events stamp ``available_at`` as their lease start;
        anything past the lease is reset to 'pending' for redelivery.
        """
        lease = PROCESSING_LEASE_SECONDS if lease_seconds is None else lease_seconds
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=lease)
        stmt = (
            DomainEvent.__table__.update()
            .where(
                DomainEvent.status == "processing",
                DomainEvent.available_at < cutoff,
            )
            .values(status="pending")
        )
        result = await db.execute(stmt)
        reclaimed = getattr(result, "rowcount", 0) or 0
        if commit and reclaimed > 0:
            await db.commit()
        if reclaimed:
            _POLL_METRICS["reclaimed_leases"] += reclaimed
            logger.warning("Recovered %s stale processing outbox event(s)", reclaimed)
        return reclaimed

    @staticmethod
    async def get_pending_events(db: AsyncSession, limit: int = 50) -> list[DomainEvent]:
        """Fetch pending events ready to process, emitting zero commits when idle."""
        now = datetime.now(timezone.utc)
        _POLL_METRICS["polls_total"] += 1
        mutated_rows = 0

        # Reset links expire after 15 minutes. Scrub encrypted material from
        # queued/failed events even if the worker was stopped past expiry.
        bind = getattr(db, "bind", None)
        if bind is None:
            sync_sess = getattr(db, "sync_session", None)
            bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
        is_pg = getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
        if is_pg:
            from sqlalchemy.dialects.postgresql import JSONB
            payload_not_empty = cast(DomainEvent.payload, JSONB) != cast("{}", JSONB)
        else:
            payload_not_empty = cast(DomainEvent.payload, Text) != "{}"

        res_pw = await db.execute(
            DomainEvent.__table__.update().where(
                DomainEvent.event_type == "auth.password_reset.requested",
                DomainEvent.created_at < now - timedelta(minutes=15),
                DomainEvent.status != "processing",
                payload_not_empty,
            ).values(payload={})
        )
        mutated_rows += getattr(res_pw, "rowcount", 0) or 0

        # Purge expired encrypted restore inputs even after a worker restart.
        from backend.models.tenant_data_operation import TenantDataOperation
        res_ops = await db.execute(TenantDataOperation.__table__.update().where(
            TenantDataOperation.kind.in_(['restore', 'drive_backup']),
            TenantDataOperation.status.in_(['previewed', 'confirmed', 'queued', 'running']),
            TenantDataOperation.expires_at <= now,
        ).values(status='expired', encrypted_payload=None, completed_at=now))
        mutated_rows += getattr(res_ops, "rowcount", 0) or 0

        # Discard expired unclaimed PKCE material; consumed reservations hold
        # only folder metadata and support an interrupted provisioning retry.
        from backend.models.google_oauth_attempt import GoogleOAuthAttempt
        res_oauth = await db.execute(GoogleOAuthAttempt.__table__.delete().where(
            GoogleOAuthAttempt.consumed_at.is_(None),
            GoogleOAuthAttempt.expires_at <= now,
        ))
        mutated_rows += getattr(res_oauth, "rowcount", 0) or 0

        # Reclaim events abandoned by crashed workers before claiming new ones.
        mutated_rows += await EventService.recover_stale_processing(db, commit=False)

        stmt = (
            select(DomainEvent)
            .filter(
                DomainEvent.status == "pending",
                DomainEvent.available_at <= now
            )
            .order_by(DomainEvent.created_at.asc())
            .with_for_update(skip_locked=True) # Prevent concurrent workers from picking the same events
            .limit(limit)
        )
        result = await db.execute(stmt)
        events = result.scalars().all()

        # Mark them as processing and stamp the lease start. Recovery treats
        # available_at on a 'processing' row as its claim timestamp.
        for event in events:
            event.status = "processing"
            event.available_at = now

        if events or mutated_rows > 0:
            await db.commit()
            _POLL_METRICS["claimed_events"] += len(events)
        else:
            _POLL_METRICS["idle_polls"] += 1
        return events

    @staticmethod
    async def mark_completed(db: AsyncSession, event_id: int):
        """Mark an event as successfully processed."""
        stmt = select(DomainEvent).filter(DomainEvent.id == event_id)
        result = await db.execute(stmt)
        event = result.scalars().first()
        if event:
            event.status = "completed"
            event.processed_at = datetime.now(timezone.utc)
            await db.commit()

    @staticmethod
    async def mark_failed(db: AsyncSession, event_id: int, error_message: str):
        """Mark an event as failed. Handle retries if max_attempts not reached."""
        stmt = select(DomainEvent).filter(DomainEvent.id == event_id)
        result = await db.execute(stmt)
        event = result.scalars().first()
        if event:
            was_already_failed = event.status == "failed"
            event.attempts += 1
            event.error_message = str(error_message)[:2000] # Limit size
            transitioned_to_failed = False

            if event.attempts >= event.max_attempts:
                event.status = "failed"
                transitioned_to_failed = not was_already_failed
                if event.event_type == "auth.password_reset.requested":
                    event.payload = {}
            else:
                event.status = "pending"
                # Simple exponential backoff for next attempt
                backoff_seconds = 2 ** event.attempts * 60 # 2m, 4m, 8m, etc.
                event.available_at = datetime.now(timezone.utc) + timedelta(seconds=backoff_seconds)

            event_meta = {
                "id": event.id,
                "tenant_id": event.tenant_id,
                "event_type": event.event_type,
                "aggregate_type": event.aggregate_type,
                "aggregate_id": event.aggregate_id,
                "attempts": event.attempts,
                "max_attempts": event.max_attempts,
            }
            await db.commit()

            if transitioned_to_failed:
                # Alert super-admins only (never clinic users, zero PHI).
                try:
                    from backend.services.internal_notification_service import (
                        InternalNotificationService,
                    )

                    await InternalNotificationService.notify_super_admins(
                        db,
                        title=f"Outbox event failed: {event_meta['event_type']}",
                        body=(
                            f"event_id={event_meta['id']} "
                            f"tenant_id={event_meta['tenant_id']} "
                            f"aggregate={event_meta['aggregate_type']}:{event_meta['aggregate_id']} "
                            f"attempts={event_meta['attempts']}/{event_meta['max_attempts']}"
                        ),
                    )
                except Exception as alert_exc:  # noqa: BLE001 - alerting must not crash outbox loop
                    logger.error(
                        "Failed to alert super-admins for failed outbox event %s: %s",
                        event_meta["id"],
                        alert_exc,
                    )

event_service = EventService()
