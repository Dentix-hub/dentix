"""PR-21 PG 15 integration tests: isolated outbox retries, zero idle commits, stale lease reclamation, cache metrics, streaming CSV, pool drain, and k6 route/check verification (T-069, T-070)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
from sqlalchemy import create_engine, event as sa_event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.database import drain_db_pools
from backend.services.cache_service import (
    get_cache_metrics,
    get_or_compute_tenant_cached,
    invalidate_dashboard_cache,
    reset_cache_metrics,
)
from backend.services.event_service import EventService
from backend.services.finance_report_service import stream_csv_document
from backend.services.outbox_idempotency import claim_processed_event
from backend.workers.event_processor import (
    _handlers,
    process_event_in_isolated_session,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


class _MiniCache:
    def __init__(self) -> None:
        self._data: dict[str, object] = {}

    def get(self, key: str):
        return self._data.get(key)

    def set(self, key: str, value: object, expire: int = 60) -> None:
        self._data[key] = value


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(url: str, tenant_id: int = 21001) -> None:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                )
                VALUES (%s, 'PR21 Clinic', 'active', 'professional', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES (
                    21010, %s, 'pr21_admin', 'admin21@example.invalid', 'hash', 'Admin 21', 'admin',
                    0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0
                )
                """,
                (tenant_id,),
            )
            cur.execute("SELECT setval(pg_get_serial_sequence('domain_events', 'id'), 21500, true)")
            cur.execute("SELECT setval(pg_get_serial_sequence('processed_events', 'id'), 21500, true)")
        conn.commit()


def test_pr21_outbox_idempotency_idle_commits_perf_and_k6_pg15() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    k6_utils = (repo_root / "tests/k6/utils.js").read_text(encoding="utf-8")
    k6_config = (repo_root / "tests/k6/config.js").read_text(encoding="utf-8")
    k6_load = (repo_root / "tests/k6/scenarios/load_test.js").read_text(encoding="utf-8")

    # ---- T-070: k6 route, v2 financial headers, business checks & 5xx threshold verification ----
    assert "/api/v1/auth/token" in k6_utils
    assert "'/api/v1/token'" not in k6_utils
    assert "unexpected_5xx" in k6_utils and "unexpected_5xx: ['count==0']" in k6_config
    assert "X-Client-Contract-Version" in k6_utils and "Idempotency-Key" in k6_utils
    assert "/api/v1/stats/dashboard" in k6_load
    assert "/api/v1/dashboard/stats" not in k6_load
    assert "persisted payment count >= 1" in k6_load
    assert "checkNo5xx" in k6_load

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        tenant_id = 21001
        _seed(cluster.owner_url, tenant_id=tenant_id)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)

            commit_count = 0

            def _on_commit(_conn):
                nonlocal commit_count
                commit_count += 1

            sa_event.listen(engine.sync_engine, "commit", _on_commit)

            try:
                EventService.reset_poll_metrics()

                # ---- T-069a: 5 idle polls emit ZERO commits ----
                async with maker() as db:
                    commit_before = commit_count
                    for _ in range(5):
                        evs = await EventService.get_pending_events(db, limit=10)
                        assert evs == []
                    idle_commits = commit_count - commit_before
                    assert idle_commits == 0, f"Expected 0 idle commits, got {idle_commits}"
                metrics = EventService.get_poll_metrics()
                assert metrics["idle_polls"] == 5

                # ---- T-069b: crash after effect before ack -> stale lease reclaimed -> idempotent retry on new session ----
                side_effects: list[str] = []
                ev_type = "pr21.synthetic.effect"
                fail_type = "pr21.synthetic.fail"

                async def _idempotent_handler(event: models.DomainEvent, db: AsyncSession):
                    won = await claim_processed_event(
                        db,
                        event_id=event.id,
                        handler_name="pr21_effect_handler",
                        tenant_id=event.tenant_id,
                        idempotency_key=f"fx:{event.id}",
                    )
                    if won:
                        side_effects.append(f"effect:{event.id}")

                async def _failing_handler(event: models.DomainEvent, db: AsyncSession):
                    raise RuntimeError("boom-retry-isolation")

                _handlers[ev_type] = _idempotent_handler
                _handlers[fail_type] = _failing_handler
                try:
                    # Emit event and simulate worker crash right after effect committed, leaving status='processing' with stale lease.
                    async with maker() as db:
                        ev = EventService.emit_event(
                            db, ev_type, "test", "agg-1", {"ok": True}, tenant_id=tenant_id
                        )
                        await db.commit()
                        ev_id = ev.id

                    async with maker() as db:
                        ev = await db.get(models.DomainEvent, ev_id)
                        await _idempotent_handler(ev, db=db)
                        ev.status = "processing"
                        ev.available_at = datetime.now(timezone.utc) - timedelta(seconds=1200)
                        await db.commit()

                    assert len(side_effects) == 1

                    # Reclaim stale lease.
                    async with maker() as db:
                        reclaimed = await EventService.recover_stale_processing(db, lease_seconds=900)
                        assert reclaimed == 1
                        ev_after_reclaim = await db.get(models.DomainEvent, ev_id)
                        assert ev_after_reclaim.status == "pending"

                    # Retry on a brand-new isolated session -> idempotent skip, NO duplicate side effect!
                    ok = await process_event_in_isolated_session(ev_id, session_factory=maker)
                    assert ok is True
                    assert len(side_effects) == 1

                    async with maker() as db:
                        ev_done = await db.get(models.DomainEvent, ev_id)
                        assert ev_done.status == "completed"
                        processed_cnt = (
                            await db.execute(
                                select(func.count(models.ProcessedEvent.id)).where(
                                    models.ProcessedEvent.event_id == ev_id
                                )
                            )
                        ).scalar_one()
                        assert processed_cnt == 1

                    # ---- T-069c: failing handler rolls back cleanly & records mark_failed on isolated retry session ----
                    async with maker() as db:
                        fev = EventService.emit_event(
                            db, fail_type, "test", "agg-fail", {"x": 1}, tenant_id=tenant_id
                        )
                        await db.commit()
                        fev_id = fev.id

                    failed_ok = await process_event_in_isolated_session(fev_id, session_factory=maker)
                    assert failed_ok is False
                    async with maker() as db:
                        fev_after = await db.get(models.DomainEvent, fev_id)
                        assert fev_after.attempts == 1
                        assert fev_after.status == "pending"
                        assert "boom-retry-isolation" in (fev_after.error_message or "")
                finally:
                    _handlers.pop(ev_type, None)
                    _handlers.pop(fail_type, None)

                # ---- Cache metrics & streaming CSV export & pool draining ----
                reset_cache_metrics()
                mc = _MiniCache()
                async with maker() as db:
                    v1 = await get_or_compute_tenant_cached(
                        db, cache_instance=mc, prefix="pr21_metric",
                        tenant_id=tenant_id, compute_fn=lambda: {"total": 42},
                    )
                    v2 = await get_or_compute_tenant_cached(
                        db, cache_instance=mc, prefix="pr21_metric",
                        tenant_id=tenant_id, compute_fn=lambda: {"total": 99},
                    )
                    assert v1 == v2 == {"total": 42}
                invalidate_dashboard_cache(tenant_id)
                cm = get_cache_metrics()
                assert cm["misses"] == 1 and cm["hits"] == 1 and cm["invalidations"] == 1

                # Streaming CSV yields UTF-8 BOM + metadata + header + 4 data chunks for 1,000 rows (chunk_size=250).
                chunks = list(
                    stream_csv_document(
                        columns=[("id", "ID"), ("note", "Note")],
                        rows=({"id": i, "note": "=CMD()"} for i in range(1000)),
                        metadata={"report": "pr21"},
                        chunk_size=250,
                    )
                )
                assert len(chunks) == 5  # 1 header/meta chunk + 4 x 250 row chunks
                full_csv = b"".join(chunks).decode("utf-8-sig")
                assert "'=CMD()" in full_csv
                assert full_csv.count("\n") >= 1003

                # Clean pool drain check (global helper returns success dict; isolated engine disposed).
                drain_res = await drain_db_pools()
                assert drain_res["async_disposed"] is True
                assert drain_res["sync_disposed"] is True
                # Dispose test sync engine too.
                test_sync = create_engine(cluster.owner_url)
                test_sync.dispose()
            finally:
                await engine.dispose()

        asyncio.run(_run())
