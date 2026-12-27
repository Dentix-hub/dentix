"""PR-19 PG 15 integration tests: full restore, former staff attribution, epoch fencing, multi-worker cache, outbox hold, and cold restore attachment verification (M-12, T-060..T-064)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import uuid

import psycopg2
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.models.commission import (
    CommissionPeriodLock,
    DoctorCommissionPosting,
    DoctorCompensationPolicy,
    PaymentAllocation,
)
from backend.services.cache_service import get_or_compute_tenant_cached
from backend.services.cold_restore_verifier import verify_restored_attachments
from backend.services.financial_intent_service import (
    FinancialIntentService,
    RestoreEpochMismatchError,
)
from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    advance_counter_floor,
    reserve_next_number,
)
from backend.services.tenant_archive import ArchiveError, decode_archive, encode_archive
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_identity import (
    DISABLED_HISTORICAL_PASSWORD,
    HISTORICAL_STAFF_ROLE,
    resolve_staff_mapping,
)
from backend.services.tenant_backup_config import supported_archive_revisions
from backend.services.tenant_restore_coordinator import run_confirmed_restore
from backend.services.tenant_restore_preview import (
    confirm_restore_preview,
    create_restore_preview,
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

HEAD_REV = "20261226a007"
KEY = b"r" * 32
KEYS = {"current": KEY}
INSTALLATION = "synth-pr19-install"


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


class _WorkerLocalCache:
    """Minimal independent per-worker in-memory cache (no shared state)."""

    def __init__(self) -> None:
        self._store: dict[str, object] = {}

    def get(self, key: str):
        return self._store.get(key)

    def set(self, key: str, value: object, expire: int = 60) -> None:
        self._store[key] = value


class _MemoryObjectStore:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self._blobs = dict(blobs)

    def get_bytes(self, attachment: models.Attachment) -> bytes | None:
        return self._blobs.get(attachment.storage_uuid)


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(url: str, tenant_id: int = 99001) -> None:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    id, name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch,
                    doctor_name, doctor_title, clinic_address, clinic_phone,
                    print_header_image, print_footer_image
                ) VALUES (
                    %s, 'Original Riyadh Clinic', 'active', 'professional', TRUE,
                    NOW(), 0, 'off', 'Asia/Riyadh',
                    0, FALSE, 'disconnected', 0, 0,
                    'Dr. Tariq', 'Consultant', 'Olaya St 10', '+966500000001',
                    'header-v1.png', 'footer-v1.png'
                )
                """,
                (tenant_id,),
            )
            # Active admin + former deleted/inactive doctor (must NOT regain login on restore).
            cur.execute(
                """
                INSERT INTO users (
                    id, tenant_id, username, email, hashed_password, full_name, role,
                    failed_login_attempts, is_2fa_enabled,
                    patient_visibility_mode, can_view_other_doctors_history,
                    is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                ) VALUES
                    (99010, %s, 'pr19_admin', 'admin99@example.invalid', 'hash-admin', 'Admin 99', 'admin',
                     0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                    (99011, %s, 'dr_former', 'former99@example.invalid', 'hash-former-locked', 'Dr Former', 'doctor',
                     0, FALSE, 'all_assigned', TRUE, FALSE, TRUE, 30, 0, 0)
                """,
                (tenant_id, tenant_id),
            )
            cur.execute(
                """
                INSERT INTO patients (
                    id, tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
                    is_deleted, version, created_at
                ) VALUES (99101, %s, 'Patient 99', '+966500000099', 12, 99011, FALSE, 1, NOW())
                """,
                (tenant_id,),
            )
            for tbl in (
                "treatments", "payments", "payment_allocations",
                "doctor_compensation_policies", "commission_period_locks",
                "doctor_commission_postings", "attachments", "domain_events",
                "financial_intents", "tenant_data_operations",
            ):
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), 99500, true)")
        conn.commit()


def test_pr19_full_restore_epoch_fencing_cache_and_cold_verifier_pg15() -> None:
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        tenant_id = 99001
        _seed(cluster.owner_url, tenant_id=tenant_id)

        async def _run() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                # 1. Seed PR-17 ledgers (including reversal self-FK), period lock, counter floors, and attachments.
                blob_ok = b"valid-dental-xray-bytes-1234"
                blob_missing = b"missing-panoramic-bytes-5678"
                blob_corrupt = b"corrupt-cbct-bytes-9999"
                uuid_ok = str(uuid.uuid4())
                uuid_missing = str(uuid.uuid4())
                uuid_corrupt = str(uuid.uuid4())

                async with maker() as db:
                    t = models.Treatment(
                        tenant_id=tenant_id, patient_id=99101, doctor_id=99011,
                        procedure="Crown", cost=Decimal("1000.00"), discount=Decimal("0.00"),
                        date=datetime(2026, 2, 10, 10, 0), is_deleted=False,
                    )
                    p = models.Payment(
                        tenant_id=tenant_id, patient_id=99101, doctor_id=99011,
                        amount=Decimal("600.00"), date=datetime(2026, 2, 12, 12, 0),
                        payment_method="cash", receipt_number=25,
                    )
                    db.add_all([t, p])
                    await db.flush()

                    pol = DoctorCompensationPolicy(
                        tenant_id=tenant_id, doctor_id=99011, model="earned_allocations",
                        rate=Decimal("0.3000"), monthly_base=Decimal("0.00"),
                        effective_from=date(2026, 1, 1), policy_ref="pr19-pol-v1",
                        created_by_user_id=99010,
                    )
                    lock = CommissionPeriodLock(
                        tenant_id=tenant_id, period_month="2026-02", is_closed=True,
                        closed_by_user_id=99010, notes="Closed Feb",
                    )
                    db.add_all([pol, lock])
                    await db.flush()

                    alloc1 = PaymentAllocation(
                        tenant_id=tenant_id, payment_id=p.id, treatment_id=t.id,
                        amount=Decimal("600.00"), allocation_date=date(2026, 2, 12),
                        allocation_mode="explicit_split", is_reversed=True,
                        created_by_user_id=99010,
                    )
                    db.add(alloc1)
                    await db.flush()

                    alloc_rev = PaymentAllocation(
                        tenant_id=tenant_id, payment_id=p.id, treatment_id=t.id,
                        amount=Decimal("600.00"), allocation_date=date(2026, 3, 1),
                        allocation_mode="reversal", reversal_of_id=alloc1.id,
                        created_by_user_id=99010,
                    )
                    posting = DoctorCommissionPosting(
                        tenant_id=tenant_id, doctor_id=99011, treatment_id=t.id,
                        payment_allocation_id=alloc1.id, policy_id=pol.id,
                        policy_ref="pr19-pol-v1", model="earned_allocations",
                        basis_date=date(2026, 2, 12), posting_period="2026-02",
                        basis_type="allocation", rate_snapshot=Decimal("0.3000"),
                        base_amount_after=Decimal("600.00"), delta_amount=Decimal("180.00"),
                        status="posted",
                    )
                    db.add_all([alloc_rev, posting])

                    # Advance counter floors FAR above row max (500 vs file 12, 800 vs receipt 25).
                    await advance_counter_floor(db, tenant_id, KIND_PATIENT_FILE, explicit_floor=500)
                    await advance_counter_floor(db, tenant_id, KIND_PAYMENT_RECEIPT, explicit_floor=800)

                    # Attachments for cold restore verification (T-064).
                    for suuid, blob in (
                        (uuid_ok, blob_ok),
                        (uuid_missing, blob_missing),
                        (uuid_corrupt, blob_corrupt),
                    ):
                        sha = hashlib.sha256(blob).hexdigest()
                        db.add(
                            models.Attachment(
                                tenant_id=tenant_id,
                                patient_id=99101,
                                file_path=f"/api/v1/upload/drive/{suuid}/content",
                                filename=f"{suuid}.bin",
                                file_type="application/octet-stream",
                                storage_provider="google_drive",
                                storage_uuid=suuid,
                                drive_original_id=f"orig-{suuid}",
                                drive_thumbnail_id=f"thumb-{suuid}",
                                original_size=len(blob),
                                original_sha256=sha,
                                thumbnail_sha256=sha,
                                google_account_sub="acct-99",
                                connection_generation=1,
                                storage_status="ready",
                            )
                        )
                    await db.commit()

                    # Export authenticated archive snapshot (v2 format).
                    exported = await export_clinic_archive_data(db, tenant_id, validate_restore=True)
                    assert exported["clinic_settings"]["timezone"] == "Asia/Riyadh"
                    assert exported["clinic_settings"]["doctor_name"] == "Dr. Tariq"
                    assert exported["counter_floors"][KIND_PATIENT_FILE] == 500
                    assert exported["counter_floors"][KIND_PAYMENT_RECEIPT] == 800
                    archive_bytes = encode_archive(
                        exported, tenant_id=tenant_id, installation_id=INSTALLATION,
                        schema_revision=HEAD_REV, key_id="current", key=KEY, version=2,
                    )

                    # M-12 negative control: unknown format version MUST be rejected.
                    with pytest.raises(ArchiveError) as exc_ver:
                        encode_archive(
                            exported, tenant_id=tenant_id, installation_id=INSTALLATION,
                            schema_revision=HEAD_REV, key_id="current", key=KEY, version=99,
                        )
                    assert exc_ver.value.category == "unsupported_archive_version"
                    # Valid v2 archive decodes cleanly.
                    hdr, _ = decode_archive(
                        archive_bytes, tenant_id=tenant_id, installation_id=INSTALLATION, keys=KEYS
                    )
                    assert hdr["version"] == 2

                # 2. Mutate clinic after snapshot: change branding/timezone, add post-backup payment + intent (epoch 0),
                #    enqueue pending outbox event, and warm Worker B's independent cache!
                worker_b_cache = _WorkerLocalCache()
                stale_key = "pr19_pay_key_epoch0"
                async with maker() as db:
                    tenant = await db.get(models.Tenant, tenant_id)
                    tenant.timezone = "Europe/London"
                    tenant.doctor_name = "Dr. Mutated"

                    post_pay = models.Payment(
                        tenant_id=tenant_id, patient_id=99101, doctor_id=99010,
                        amount=Decimal("400.00"), date=datetime(2026, 3, 10, 12, 0),
                        payment_method="card", receipt_number=26,
                    )
                    db.add(post_pay)
                    await db.flush()

                    res_intent = await FinancialIntentService.reserve_or_replay(
                        db, tenant_id=tenant_id, actor_id=99010,
                        operation="payment.create", target_id=99101,
                        idempotency_key=stale_key, payload={"amount": "400.00"},
                    )
                    await FinancialIntentService.complete_intent(
                        db, res_intent.intent, {"payment_id": post_pay.id}
                    )
                    db.add(
                        models.DomainEvent(
                            tenant_id=tenant_id,
                            event_type="payment.created",
                            aggregate_type="payment",
                            aggregate_id=str(post_pay.id),
                            payload={"payment_id": post_pay.id},
                            status="pending",
                        )
                    )
                    await db.commit()

                    # Worker B caches total collected BEFORE restore (= 1000.00).
                    async def _calc_total():
                        s = await db.execute(
                            select(func.coalesce(func.sum(models.Payment.amount), 0)).where(
                                models.Payment.tenant_id == tenant_id
                            )
                        )
                        return str(s.scalar_one())

                    cached_before = await get_or_compute_tenant_cached(
                        db, cache_instance=worker_b_cache, prefix="dashboard_total",
                        tenant_id=tenant_id, compute_fn=_calc_total,
                    )
                    assert Decimal(cached_before) == Decimal("1000.00")

                # 3. Worker A runs confirmed restore of the earlier archive.
                async with maker() as db:
                    op, conf, _hdr, _counts, _meta = await create_restore_preview(
                        db, tenant_id=tenant_id, actor_id=99010, archive=archive_bytes,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10 * 1024 * 1024,
                    )
                    await confirm_restore_preview(
                        db, tenant_id=tenant_id, actor_id=99010, operation_id=op.id,
                        confirmation=conf, archive_digest=hashlib.sha256(archive_bytes).hexdigest(),
                    )
                    await run_confirmed_restore(
                        db, tenant_id=tenant_id, operation_id=op.id,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10 * 1024 * 1024,
                    )

                # 4. Assert T-060, T-061, T-062, T-063, T-064!
                async with maker() as db:
                    # T-060: Branding/timezone restored; former employee attribution preserved WITHOUT login recreation.
                    tenant = await db.get(models.Tenant, tenant_id)
                    assert tenant.restore_epoch == 1
                    assert tenant.timezone == "Asia/Riyadh"
                    assert tenant.doctor_name == "Dr. Tariq"
                    former = await db.get(models.User, 99011)
                    assert former.is_active is False
                    assert former.is_deleted is True
                    assert former.hashed_password == "hash-former-locked"

                    # Cold-restore missing former employee creates disabled non-login placeholder (opt-in flag).
                    cold_map = await resolve_staff_mapping(
                        db, tenant_id,
                        [{"id": 777, "username": "dr_retired_missing", "full_name": "Dr Retired"}],
                        create_historical_placeholders=True,
                    )
                    placeholder = await db.get(models.User, cold_map[777])
                    assert placeholder.role == HISTORICAL_STAFF_ROLE
                    assert placeholder.is_active is False
                    assert placeholder.is_deleted is True
                    assert placeholder.hashed_password == DISABLED_HISTORICAL_PASSWORD

                    # T-061: Stale retry from pre-restore epoch MUST raise 409 even WITHOUT X-Restore-Epoch header!
                    with pytest.raises(RestoreEpochMismatchError):
                        await FinancialIntentService.reserve_or_replay(
                            db, tenant_id=tenant_id, actor_id=99010,
                            operation="payment.create", target_id=99101,
                            idempotency_key=stale_key, payload={"amount": "400.00"},
                        )
                    stale_rows = await FinancialIntentService.list_fenced_or_stale_intents(db, tenant_id)
                    assert len(stale_rows) == 1
                    assert stale_rows[0]["idempotency_key"] == stale_key

                    # T-062: New ledgers, reversal self-FK, closed period lock totals, and higher counter floors preserved.
                    allocs = (
                        await db.execute(
                            select(PaymentAllocation)
                            .where(PaymentAllocation.tenant_id == tenant_id)
                            .order_by(PaymentAllocation.id.asc())
                        )
                    ).scalars().all()
                    assert len(allocs) == 2
                    assert allocs[1].reversal_of_id == allocs[0].id

                    locks = (
                        await db.execute(
                            select(CommissionPeriodLock).where(CommissionPeriodLock.tenant_id == tenant_id)
                        )
                    ).scalars().all()
                    assert len(locks) == 1 and locks[0].period_month == "2026-02" and locks[0].is_closed is True

                    postings = (
                        await db.execute(
                            select(DoctorCommissionPosting).where(
                                DoctorCommissionPosting.tenant_id == tenant_id
                            )
                        )
                    ).scalars().all()
                    assert len(postings) == 1 and postings[0].delta_amount == Decimal("180.00")

                    next_file = await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)
                    next_receipt = await reserve_next_number(db, tenant_id, KIND_PAYMENT_RECEIPT)
                    assert next_file == 501
                    assert next_receipt == 801

                    # T-063: Worker B reads fresh total (= 600.00) via epoch-keyed cache; queued event held_for_review.
                    async def _calc_total_after():
                        s = await db.execute(
                            select(func.coalesce(func.sum(models.Payment.amount), 0)).where(
                                models.Payment.tenant_id == tenant_id
                            )
                        )
                        return str(s.scalar_one())

                    fresh_val = await get_or_compute_tenant_cached(
                        db, cache_instance=worker_b_cache, prefix="dashboard_total",
                        tenant_id=tenant_id, compute_fn=_calc_total_after,
                    )
                    assert Decimal(fresh_val) == Decimal("600.00")

                    events = (
                        await db.execute(
                            select(models.DomainEvent).where(
                                models.DomainEvent.tenant_id == tenant_id,
                                models.DomainEvent.event_type == "payment.created",
                            )
                        )
                    ).scalars().all()
                    assert len(events) == 1
                    assert events[0].status == "held_for_review"

                    # T-064: Cold restore attachment verification (fail-closed on missing/corrupted, pass after repair).
                    broken_store = _MemoryObjectStore({
                        uuid_ok: blob_ok,
                        uuid_corrupt: b"TAMPERED-BYTES-SAME-LENGTH!"[:len(blob_corrupt)],
                    })
                    report_bad = await verify_restored_attachments(
                        db, tenant_id=tenant_id, object_store=broken_store
                    )
                    assert report_bad["ready_to_reopen"] is False
                    assert report_bad["expected_count"] == 3
                    assert report_bad["verified_count"] == 1
                    assert report_bad["missing_count"] == 1
                    assert report_bad["corrupted_count"] == 1
                    assert len(report_bad["missing_diagnostics"]) == 2

                    repaired_store = _MemoryObjectStore({
                        uuid_ok: blob_ok,
                        uuid_missing: blob_missing,
                        uuid_corrupt: blob_corrupt,
                    })
                    report_ok = await verify_restored_attachments(
                        db, tenant_id=tenant_id, object_store=repaired_store
                    )
                    assert report_ok["ready_to_reopen"] is True
                    assert report_ok["verified_count"] == 3
                    assert report_ok["missing_count"] == 0
                    assert report_ok["corrupted_count"] == 0
                    assert report_ok["verified_bytes"] == len(blob_ok) + len(blob_missing) + len(blob_corrupt)
                    assert report_ok["missing_diagnostics"] == []
            finally:
                await engine.dispose()

        asyncio.run(_run())
