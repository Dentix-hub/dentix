import asyncio
import inspect
import logging
from typing import Callable, Dict, Awaitable
from backend.database import system_session_scope
from backend.services.event_service import event_service
from backend.models.domain_event import DomainEvent
import traceback

logger = logging.getLogger("smart_clinic.workers")

# Registry of event handlers
# Map of event_type -> async handler function
_handlers: Dict[str, Callable[[DomainEvent], Awaitable[None]]] = {}

def register_handler(event_type: str):
    """Decorator to register a handler for a specific event type."""
    def decorator(func: Callable[[DomainEvent], Awaitable[None]]):
        _handlers[event_type] = func
        return func
    return decorator

async def process_event(event: DomainEvent, db=None):
    """Process a single event using its registered handler.

    Handlers that declare a ``db`` parameter receive the caller's session so
    idempotency ledger writes commit atomically with handler side effects.
    Legacy single-argument handlers continue to receive ``event`` only.
    """
    handler = _handlers.get(event.event_type)
    if not handler:
        logger.error("No handler registered for event type: %s (event_id=%s)", event.event_type, event.id)
        raise ValueError(f"No handler registered for event type: {event.event_type}")

    try:
        if "db" in inspect.signature(handler).parameters:
            await handler(event, db=db)
        else:
            await handler(event)
    except Exception as e:
        logger.error(f"Error processing event {event.id} ({event.event_type}): {e}\n{traceback.format_exc()}")
        raise e

from prefect import task, flow
from prefect.cache_policies import NO_CACHE
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def process_event_in_isolated_session(
    event_id: int,
    *,
    session_factory,
) -> bool:
    """Process one claimed event on a fresh session; record failure on a separate clean session."""
    async with session_factory() as work_session:
        event = (
            await work_session.execute(
                select(DomainEvent).where(DomainEvent.id == event_id)
            )
        ).scalars().first()
        if event is None:
            return False
        try:
            await process_event(event, db=work_session)
            await event_service.mark_completed(work_session, event.id)
            logger.info("Successfully processed event %s (%s)", event.id, event.event_type)
            return True
        except Exception as exc:
            await work_session.rollback()
            err_msg = str(exc)

    # Record failure on a brand-new session so a poisoned/rolled-back session
    # never loses retry attempts or error metadata.
    async with session_factory() as retry_session:
        await event_service.mark_failed(retry_session, event_id, err_msg)
    return False


@task(retries=3, retry_delay_seconds=60, log_prints=True, cache_policy=NO_CACHE)
async def process_pending_events(session: AsyncSession, *, session_factory=None):
    """Prefect task to process pending outbox events."""
    # Import handlers to trigger @register_handler decorators
    import backend.workers.handlers  # noqa: F401
    events = await event_service.get_pending_events(session, limit=20)
    for event in events:
        if session_factory is not None:
            await process_event_in_isolated_session(event.id, session_factory=session_factory)
            continue
        try:
            await process_event(event, db=session)
            await event_service.mark_completed(session, event.id)
            logger.info(f"Successfully processed event {event.id} ({event.event_type})")
        except Exception as e:
            await session.rollback()
            await event_service.mark_failed(session, event.id, str(e))

@flow(name="outbox-event-processor", log_prints=True)
async def event_processor_flow():
    """Prefect flow to run the outbox event processing cycle."""
    try:
        from backend.services.backup_scheduler_service import schedule_due_backup

        async with system_session_scope() as scheduler_session:
            try:
                await schedule_due_backup(scheduler_session)
            except Exception:
                await scheduler_session.rollback()
                raise
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Scheduled backup check failed: {e}")

    # T036: disabled-by-default retention producer.  It only emits a content-free
    # outbox event; the actual bounded purge runs via the registered handler.
    try:
        from backend.services.assistant_retention_service import schedule_due_assistant_retention

        async with system_session_scope() as scheduler_session:
            try:
                await schedule_due_assistant_retention(scheduler_session)
            except Exception:
                await scheduler_session.rollback()
                raise
    except asyncio.CancelledError:
        raise
    except Exception:
        # T036: the scheduler boundary logs a fixed message only.  The producer
        # emits content-free events, and no exception body/traceback may reach
        # scheduler logging, job records or the outbox error_message.
        logger.error("Scheduled assistant retention check failed (closed outcome)")

    # Phase 3: enqueue daily per-order 24-hour late lab-work Web Push events
    # for clinics with ``lab_late_badge`` enabled (zero PHI).
    try:
        from backend.services.lab_late_push_service import schedule_due_lab_late_pushes

        async with system_session_scope() as scheduler_session:
            try:
                await schedule_due_lab_late_pushes(scheduler_session)
            except Exception:
                await scheduler_session.rollback()
                raise
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Scheduled lab late-work push check failed: {e}")

    async with system_session_scope() as outbox_session:
        await process_pending_events(outbox_session)

async def poll_outbox(poll_interval: int = 5):
    """
    Loop runner that periodically triggers the Prefect flow.
    Runs as an asyncio task within the FastAPI lifespan.
    """
    logger.info("Event Processor daemon started. Registered handlers: %s", list(_handlers.keys()))
    while True:
        try:
            await event_processor_flow()
        except asyncio.CancelledError:
            logger.info("Outbox polling task received cancellation signal. Stopping.")
            break
        except Exception as e:
            logger.error(f"Outbox polling flow failed: {e}")
        try:
            await asyncio.sleep(poll_interval)
        except asyncio.CancelledError:
            logger.info("Outbox sleep cancelled. Exiting cleanly.")
            break
