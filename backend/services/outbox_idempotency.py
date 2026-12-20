"""Transactional idempotency helper for outbox event handlers (Phase 3)."""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models


async def claim_processed_event(
    db: AsyncSession,
    *,
    event_id: int,
    handler_name: str,
    tenant_id: int | None,
    idempotency_key: str | None = None,
) -> bool:
    """Atomically claim ``(event_id, handler_name)`` (and optional ``idempotency_key``).

    Returns ``True`` when this caller won the claim inside the current
    transaction; returns ``False`` if the event/key was already recorded.
    """
    try:
        async with db.begin_nested():
            row = models.ProcessedEvent(
                tenant_id=tenant_id,
                event_id=event_id,
                handler_name=handler_name,
                idempotency_key=idempotency_key,
            )
            db.add(row)
            await db.flush()
        return True
    except IntegrityError:
        return False
