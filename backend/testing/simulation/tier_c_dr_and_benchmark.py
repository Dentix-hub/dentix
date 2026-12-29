"""PR-23b DR cold restore rehearsal, migration/rollback rehearsal, and Tier C benchmark (T-073, T-074)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
from io import StringIO
import math
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any
import uuid

import psycopg2
from sqlalchemy import event as sa_event, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.models.commission import (
    CommissionPeriodLock,
    DoctorCommissionPosting,
    DoctorCompensationPolicy,
    PaymentAllocation,
)
from backend.services.cold_restore_verifier import verify_restored_attachments
from backend.services.finance_report_service import stream_csv_document
from backend.services.financial_intent_service import FinancialIntentService
from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    advance_counter_floor,
    reserve_next_number,
)
from backend.services.tenant_archive import decode_archive, encode_archive
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_identity import (
    DISABLED_HISTORICAL_PASSWORD,
    HISTORICAL_STAFF_ROLE,
    resolve_staff_mapping,
)
from backend.services.tenant_archive_import import replace_clinic_business_data
from backend.services.tenant_archive_registry import validate_archive_compatibility
from backend.services.tenant_backup_config import supported_archive_revisions
from scripts.ops.synthetic_pg_harness import (
    PROJECT_ROOT,
    DisposablePostgresCluster,
    _scrubbed_env,
    _venv_python,
)

HEAD_REV = "20261229a001"
ROLLBACK_TARGET_REV = "20261222b002"
DR_KEY = b"d" * 32
DR_KEYS = {"current": DR_KEY}
DR_INSTALL = "synth-pr23b-dr"


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


class _FilesystemObjectStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def get_bytes(self, attachment: models.Attachment) -> bytes | None:
        path = self._root / f"{attachment.storage_uuid}.bin"
        if not path.is_file():
            return None
        return path.read_bytes()


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def run_dr_cold_restore_rehearsal() -> dict[str, Any]:
    """T-073: Cold restore into a brand-new PG 15 cluster from independent archive + object copy."""
    tenant_id = 30001
    with tempfile.TemporaryDirectory(prefix="dentix_dr_objs_") as obj_dir_str:
        obj_dir = Path(obj_dir_str)
        archive_path = obj_dir / "clinic_backup.dxarc"
        expected_blobs: dict[str, bytes] = {}

        # 1. Primary Cluster A: seed data, export archive & copy attachment bytes to independent dir.
        with DisposablePostgresCluster(preferred_major=15) as primary:
            primary.run_migrations()
            with psycopg2.connect(primary.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO tenants (
                            id, name, subscription_status, plan, is_active,
                            created_at, total_revenue, backup_frequency, timezone,
                            payment_failed_count, is_deleted, google_connection_status,
                            google_connection_generation, restore_epoch,
                            doctor_name, clinic_address
                        ) VALUES (
                            %s, 'DR Primary Clinic', 'active', 'business', TRUE,
                            NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0,
                            'Dr. Nadia', 'Maadi St 4'
                        )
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
                        ) VALUES
                            (30010, %s, 'dr_owner', 'owner30@example.invalid', 'hash-owner', 'Owner 30', 'admin',
                             0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0),
                            (30011, %s, 'dr_departed', 'dep30@example.invalid', 'hash-dep-locked', 'Dr Departed', 'doctor',
                             0, FALSE, 'all_assigned', TRUE, FALSE, TRUE, 30, 0, 0)
                        """,
                        (tenant_id, tenant_id),
                    )
                conn.commit()

            async def _export() -> bytes:
                engine = create_async_engine(_async_url(primary.owner_url), connect_args={"ssl": False})
                maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
                try:
                    async with maker() as db:
                        p = models.Patient(
                            tenant_id=tenant_id, name="DR Patient 1", phone="+201000030001",
                            clinic_file_number=42, assigned_doctor_id=30011, is_deleted=False, version=1,
                        )
                        db.add(p)
                        await db.flush()
                        t = models.Treatment(
                            tenant_id=tenant_id, patient_id=p.id, doctor_id=30011,
                            procedure="Implant", cost=Decimal("5000.00"), discount=Decimal("500.00"),
                            date=datetime(2026, 6, 1, 10, 0), is_deleted=False,
                        )
                        pay = models.Payment(
                            tenant_id=tenant_id, patient_id=p.id, doctor_id=30011,
                            amount=Decimal("2000.00"), date=datetime(2026, 6, 2, 12, 0),
                            payment_method="card", receipt_number=77,
                        )
                        pol = DoctorCompensationPolicy(
                            tenant_id=tenant_id, doctor_id=30011, model="earned_allocations",
                            rate=Decimal("0.3000"), monthly_base=Decimal("0.00"),
                            effective_from=date(2026, 1, 1), policy_ref="dr-pol-1",
                            created_by_user_id=30010,
                        )
                        lock = CommissionPeriodLock(
                            tenant_id=tenant_id, period_month="2026-06", is_closed=True,
                            closed_by_user_id=30010,
                        )
                        db.add_all([t, pay, pol, lock])
                        await db.flush()
                        alloc = PaymentAllocation(
                            tenant_id=tenant_id, payment_id=pay.id, treatment_id=t.id,
                            amount=Decimal("2000.00"), allocation_date=date(2026, 6, 2),
                            allocation_mode="explicit_split", created_by_user_id=30010,
                        )
                        db.add(alloc)
                        await db.flush()
                        db.add(
                            DoctorCommissionPosting(
                                tenant_id=tenant_id, doctor_id=30011, treatment_id=t.id,
                                payment_allocation_id=alloc.id, policy_id=pol.id,
                                policy_ref="dr-pol-1", model="earned_allocations",
                                basis_date=date(2026, 6, 2), posting_period="2026-06",
                                basis_type="allocation", rate_snapshot=Decimal("0.3000"),
                                base_amount_after=Decimal("2000.00"), delta_amount=Decimal("600.00"),
                                status="posted",
                            )
                        )
                        await advance_counter_floor(db, tenant_id, KIND_PATIENT_FILE, explicit_floor=500)
                        await advance_counter_floor(db, tenant_id, KIND_PAYMENT_RECEIPT, explicit_floor=800)

                        for idx in range(5):
                            suuid = str(uuid.uuid4())
                            blob = f"independent-attachment-{idx}-bytes".encode("utf-8") * 32
                            expected_blobs[suuid] = blob
                            (obj_dir / f"{suuid}.bin").write_bytes(blob)
                            sha = hashlib.sha256(blob).hexdigest()
                            db.add(
                                models.Attachment(
                                    tenant_id=tenant_id,
                                    patient_id=p.id,
                                    file_path=f"/api/v1/upload/drive/{suuid}/content",
                                    filename=f"xray-{idx}.bin",
                                    file_type="application/octet-stream",
                                    storage_provider="google_drive",
                                    storage_uuid=suuid,
                                    drive_original_id=f"orig-{idx}",
                                    drive_thumbnail_id=f"thumb-{idx}",
                                    original_size=len(blob),
                                    original_sha256=sha,
                                    thumbnail_sha256=sha,
                                    google_account_sub="dr-acct",
                                    connection_generation=1,
                                    storage_status="ready",
                                )
                            )
                        await db.commit()
                        exported = await export_clinic_archive_data(db, tenant_id, validate_restore=True)
                        return encode_archive(
                            exported, tenant_id=tenant_id, installation_id=DR_INSTALL,
                            schema_revision=HEAD_REV, key_id="current", key=DR_KEY, version=2,
                        )
                finally:
                    await engine.dispose()

            archive_bytes = asyncio.run(_export())
            archive_path.write_bytes(archive_bytes)
        # Primary Cluster A is now DESTROYED (simulated outage).

        # 2. Boot brand-new Cluster B and measure end-to-end recovery time.
        t_start = time.perf_counter()
        with DisposablePostgresCluster(preferred_major=15) as standby:
            standby.run_migrations()
            with psycopg2.connect(standby.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO tenants (
                            id, name, subscription_status, plan, is_active,
                            created_at, total_revenue, backup_frequency, timezone,
                            payment_failed_count, is_deleted, google_connection_status,
                            google_connection_generation, restore_epoch
                        ) VALUES (
                            %s, 'DR Fresh Target', 'active', 'business', TRUE,
                            NOW(), 0, 'off', 'UTC', 0, FALSE, 'disconnected', 0, 0
                        )
                        """,
                        (tenant_id,),
                    )
                    # Only live active admin exists; departed doctor is NOT pre-created!
                    cur.execute(
                        """
                        INSERT INTO users (
                            id, tenant_id, username, email, hashed_password, full_name, role,
                            failed_login_attempts, is_2fa_enabled,
                            patient_visibility_mode, can_view_other_doctors_history,
                            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                        ) VALUES (
                            30010, %s, 'dr_owner', 'owner30@example.invalid', 'hash-owner', 'Owner 30', 'admin',
                            0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0
                        )
                        """,
                        (tenant_id,),
                    )
                conn.commit()

            async def _restore_and_verify() -> dict[str, Any]:
                engine = create_async_engine(_async_url(standby.owner_url), connect_args={"ssl": False})
                maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
                try:
                    raw = archive_path.read_bytes()
                    header, payload = decode_archive(
                        raw, tenant_id=tenant_id, installation_id=DR_INSTALL, keys=DR_KEYS
                    )
                    assert header["schema_revision"] in supported_archive_revisions(HEAD_REV)

                    async with maker() as db:
                        # Cold restore maps missing former staff to non-login historical placeholders.
                        staff_map = await resolve_staff_mapping(
                            db, tenant_id, payload["data"]["staff_references"],
                            create_historical_placeholders=True,
                        )
                        await db.commit()

                        # Re-validate with external global IDs, then replace business data atomically.
                        data, _ = await validate_archive_compatibility(
                            db, payload, tenant_id=tenant_id, external_ids={},
                        )
                        counts, _ = await replace_clinic_business_data(
                            db,
                            tenant_id=tenant_id,
                            data=data,
                            staff_mapping=staff_map,
                            external_ids={},
                            clinic_settings=payload.get("clinic_settings"),
                            archived_counter_floors=payload.get("counter_floors"),
                        )
                        await db.commit()

                        # Verify identifiers & counter floors.
                        next_file = await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)
                        next_receipt = await reserve_next_number(db, tenant_id, KIND_PAYMENT_RECEIPT)
                        assert next_file == 501
                        assert next_receipt == 801

                        # Verify tenant settings restored.
                        tenant = await db.get(models.Tenant, tenant_id)
                        assert tenant.timezone == "Africa/Cairo"
                        assert tenant.doctor_name == "Dr. Nadia"
                        assert tenant.restore_epoch == 1

                        # Verify roles: active admin preserved, departed doctor is non-login placeholder.
                        owner_user = await db.get(models.User, 30010)
                        assert owner_user.is_active is True and owner_user.role == "admin"
                        dep_user = await db.get(models.User, staff_map[30011])
                        assert dep_user.role == HISTORICAL_STAFF_ROLE
                        assert dep_user.is_active is False
                        assert dep_user.is_deleted is True
                        assert dep_user.hashed_password == DISABLED_HISTORICAL_PASSWORD

                        # Verify all 5 independent attachment objects before reopening.
                        att_report = await verify_restored_attachments(
                            db, tenant_id=tenant_id, object_store=_FilesystemObjectStore(obj_dir),
                        )
                        assert att_report["ready_to_reopen"] is True
                        assert att_report["verified_count"] == 5
                        assert att_report["missing_count"] == 0
                        assert att_report["corrupted_count"] == 0
                        expected_total_bytes = sum(len(b) for b in expected_blobs.values())
                        assert att_report["verified_bytes"] == expected_total_bytes

                        return {
                            "restored_counts": {
                                "patients": counts["patients"],
                                "payments": counts["payments"],
                                "payment_allocations": counts["payment_allocations"],
                                "doctor_commission_postings": counts["doctor_commission_postings"],
                                "attachments": counts["attachments"],
                            },
                            "next_file_number": next_file,
                            "next_receipt_number": next_receipt,
                            "verified_attachment_bytes": att_report["verified_bytes"],
                            "ready_to_reopen": att_report["ready_to_reopen"],
                            "former_staff_role": dep_user.role,
                            "former_staff_login_disabled": (not dep_user.is_active and dep_user.is_deleted),
                        }
                finally:
                    await engine.dispose()

            dr_result = asyncio.run(_restore_and_verify())
            dr_result["elapsed_recovery_seconds"] = round(time.perf_counter() - t_start, 3)
            return dr_result


def run_migration_and_rollback_rehearsal() -> dict[str, Any]:
    """Rehearse downgrade to 20261222b002 (verifying counter floor retention) and re-upgrade to head."""
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        env = _scrubbed_env(database_url=cluster.owner_url)
        py = _venv_python()

        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO tenants (
                        id, name, subscription_status, plan, is_active,
                        created_at, total_revenue, backup_frequency, timezone,
                        payment_failed_count, is_deleted, google_connection_status,
                        google_connection_generation, restore_epoch
                    ) VALUES (31001, 'Rollback Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                    """
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (31001, 'patient_file', 900, NOW())
                    """
                )
            conn.commit()

        # Downgrade across PR-17 -> PR-05 boundary.
        down = subprocess.run(
            [py, "-m", "alembic", "-c", "backend/alembic.ini", "downgrade", ROLLBACK_TARGET_REV],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, check=True,
        )
        assert down.returncode == 0

        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic_version")
                rev_after_down = cur.fetchone()[0]
                assert rev_after_down == ROLLBACK_TARGET_REV
                # PR-05 contract: tenant_number_counters and high-water floor 900 survive downgrade!
                cur.execute(
                    "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = 31001 AND kind = 'patient_file'"
                )
                retained_floor = cur.fetchone()[0]
                assert retained_floor == 900

        # Re-upgrade cleanly back to head.
        up = subprocess.run(
            [py, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", "head"],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, check=True,
        )
        assert up.returncode == 0

        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic_version")
                rev_after_up = cur.fetchone()[0]
                assert rev_after_up == HEAD_REV
                cur.execute(
                    "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = 31001 AND kind = 'patient_file'"
                )
                floor_after_up = cur.fetchone()[0]
                assert floor_after_up == 900

        return {
            "downgraded_to": rev_after_down,
            "retained_counter_floor": retained_floor,
            "reupgraded_to": rev_after_up,
            "floor_after_reupgrade": floor_after_up,
        }


def run_tier_c_benchmark() -> dict[str, Any]:
    """T-074: 3-year scale (12k patients, 60k appointments + 2 noisy tenants), 1/5/15 staff, exports."""
    primary_tid = 32001
    noisy_tids = (32002, 32003)

    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        t_seed_start = time.perf_counter()

        # Bulk-seed via PostgreSQL COPY for realistic 3-year scale with fast setup.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                for tid, name in (
                    (primary_tid, "Tier C Primary"),
                    (noisy_tids[0], "Noisy Tenant A"),
                    (noisy_tids[1], "Noisy Tenant B"),
                ):
                    cur.execute(
                        """
                        INSERT INTO tenants (
                            id, name, subscription_status, plan, is_active,
                            created_at, total_revenue, backup_frequency, timezone,
                            payment_failed_count, is_deleted, google_connection_status,
                            google_connection_generation, restore_epoch
                        ) VALUES (%s, %s, 'active', 'business', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                        """,
                        (tid, name),
                    )
                    cur.execute(
                        """
                        INSERT INTO users (
                            id, tenant_id, username, email, hashed_password, full_name, role,
                            failed_login_attempts, is_2fa_enabled,
                            patient_visibility_mode, can_view_other_doctors_history,
                            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
                        ) VALUES (%s, %s, %s, %s, 'hash', %s, 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
                        """,
                        (tid * 10 + 1, tid, f"admin_{tid}", f"a-{tid}@example.invalid", f"Admin {tid}"),
                    )

                # Patients: 12,000 primary + 2 x 2,000 noisy = 16,000 total
                pat_buf = StringIO()
                pid_seq = 1
                primary_pids: list[int] = []
                noisy_pids: dict[int, list[int]] = {noisy_tids[0]: [], noisy_tids[1]: []}
                for tid, count in ((primary_tid, 12000), (noisy_tids[0], 2000), (noisy_tids[1], 2000)):
                    doc_id = tid * 10 + 1
                    for cfn in range(1, count + 1):
                        pat_buf.write(
                            f"{pid_seq}\t{tid}\tSynthetic Patient {cfn}\t+2010{pid_seq:08d}\t{cfn}\t{doc_id}\tf\t1\t2024-01-01 09:00:00\n"
                        )
                        if tid == primary_tid:
                            primary_pids.append(pid_seq)
                        else:
                            noisy_pids[tid].append(pid_seq)
                        pid_seq += 1
                pat_buf.seek(0)
                cur.copy_from(
                    pat_buf,
                    "patients",
                    columns=(
                        "id", "tenant_id", "name", "phone",
                        "clinic_file_number", "assigned_doctor_id", "is_deleted", "version", "created_at",
                    ),
                )

                # Appointments: 60,000 primary + 2 x 10,000 noisy = 80,000 total over 3 years (2024..2026)
                base_dt = datetime(2024, 1, 1, 9, 0, 0)
                appt_buf = StringIO()
                aid_seq = 1
                for tid, pids, acount in (
                    (primary_tid, primary_pids, 60000),
                    (noisy_tids[0], noisy_pids[noisy_tids[0]], 10000),
                    (noisy_tids[1], noisy_pids[noisy_tids[1]], 10000),
                ):
                    doc_id = tid * 10 + 1
                    plen = len(pids)
                    for i in range(acount):
                        day_off = i % 1095
                        hour_off = i % 8
                        dt_str = (base_dt + timedelta(days=day_off, hours=hour_off)).strftime("%Y-%m-%d %H:%M:%S")
                        appt_buf.write(
                            f"{aid_seq}\t{tid}\t{pids[i % plen]}\t{doc_id}\t{dt_str}\t30\tCompleted\tf\t1\n"
                        )
                        aid_seq += 1
                appt_buf.seek(0)
                cur.copy_from(
                    appt_buf,
                    "appointments",
                    columns=(
                        "id", "tenant_id", "patient_id", "doctor_id",
                        "date_time", "duration_minutes", "status", "is_deleted", "version_id",
                    ),
                )
                cur.execute(f"SELECT setval(pg_get_serial_sequence('patients', 'id'), {pid_seq + 10}, true)")
                cur.execute(f"SELECT setval(pg_get_serial_sequence('appointments', 'id'), {aid_seq + 10}, true)")
                cur.execute("SELECT setval(pg_get_serial_sequence('payments', 'id'), 500000, true)")
                cur.execute("SELECT setval(pg_get_serial_sequence('financial_intents', 'id'), 500000, true)")
                cur.execute("ANALYZE patients")
                cur.execute("ANALYZE appointments")
            conn.commit()

        seed_seconds = round(time.perf_counter() - t_seed_start, 3)

        async def _bench() -> dict[str, Any]:
            engine = create_async_engine(
                _async_url(cluster.owner_url),
                pool_size=8,
                max_overflow=7,
                connect_args={"ssl": False},
            )
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)

            checkout_starts: dict[int, float] = {}
            pool_waits_ms: list[float] = []

            def _before_connect_checkout(dbapi_conn, conn_record, conn_proxy):
                pass

            orig_connect = engine.pool.connect

            def _timed_connect(*args, **kwargs):
                t0 = time.perf_counter()
                conn = orig_connect(*args, **kwargs)
                pool_waits_ms.append((time.perf_counter() - t0) * 1000.0)
                return conn

            engine.pool.connect = _timed_connect
            sa_event.listen(engine.sync_engine, "checkout", _before_connect_checkout)
            _ = checkout_starts

            tiers: list[dict[str, Any]] = []
            total_expected_primary_payments = 0
            total_expected_primary_sum = Decimal("0.00")

            try:
                for concurrency in (1, 5, 15):
                    latencies_ms: list[float] = []
                    pool_waits_ms.clear()
                    failures = 0
                    ops_per_worker = 4 if concurrency == 1 else 3
                    tier_writes = 0

                    async def _worker(worker_idx: int) -> None:
                        nonlocal failures, tier_writes
                        for step in range(ops_per_worker):
                            is_noisy = (worker_idx % 5 == 4)
                            tid = noisy_tids[worker_idx % 2] if is_noisy else primary_tid
                            doc_id = tid * 10 + 1
                            target_cfn = ((worker_idx * 37 + step * 13) % 1000) + 1
                            t0 = time.perf_counter()
                            try:
                                async with maker() as db:
                                    # 1. File lookup
                                    pat = (
                                        await db.execute(
                                            select(models.Patient).where(
                                                models.Patient.tenant_id == tid,
                                                models.Patient.clinic_file_number == target_cfn,
                                            )
                                        )
                                    ).scalars().first()
                                    assert pat is not None

                                    # 2. Keyset appointment range read
                                    _ = (
                                        await db.execute(
                                            select(models.Appointment.id, models.Appointment.date_time)
                                            .where(
                                                models.Appointment.tenant_id == tid,
                                                models.Appointment.is_deleted.is_(False),
                                                tuple_(models.Appointment.date_time, models.Appointment.id)
                                                >= (datetime(2025, 6, 1, 0, 0), 0),
                                            )
                                            .order_by(models.Appointment.date_time.asc(), models.Appointment.id.asc())
                                            .limit(50)
                                        )
                                    ).all()

                                    # 3. v2 idempotent payment write
                                    idem_key = f"tierc-c{concurrency}-w{worker_idx}-s{step}"
                                    res = await FinancialIntentService.reserve_or_replay(
                                        db, tenant_id=tid, actor_id=doc_id,
                                        operation="payment.create", target_id=pat.id,
                                        idempotency_key=idem_key,
                                        payload={"amount": "125.00"},
                                    )
                                    if not res.replayed:
                                        pay = models.Payment(
                                            tenant_id=tid, patient_id=pat.id, doctor_id=doc_id,
                                            amount=Decimal("125.00"), date=datetime(2026, 6, 15, 10, 0),
                                            payment_method="cash",
                                        )
                                        db.add(pay)
                                        await db.flush()
                                        await FinancialIntentService.complete_intent(
                                            db, res.intent, {"payment_id": pay.id},
                                        )
                                        await db.commit()
                                        if tid == primary_tid:
                                            tier_writes += 1
                                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                            except Exception:
                                failures += 1

                    # Run concurrent workers (plus streaming CSV export on concurrency=15!).
                    export_rows = 0
                    export_ms = 0.0

                    async def _stream_export():
                        nonlocal export_rows, export_ms
                        te0 = time.perf_counter()
                        async with maker() as edb:
                            all_pats = (
                                await edb.execute(
                                    select(models.Patient.clinic_file_number, models.Patient.name)
                                    .where(models.Patient.tenant_id == primary_tid)
                                    .order_by(models.Patient.clinic_file_number.asc())
                                )
                            ).all()
                        chunks = list(
                            stream_csv_document(
                                columns=[("cfn", "File"), ("name", "Name")],
                                rows=({"cfn": r[0], "name": r[1]} for r in all_pats),
                                chunk_size=1000,
                            )
                        )
                        assert len(chunks) == 13  # 1 header + 12 x 1000 rows
                        export_rows = len(all_pats)
                        export_ms = round((time.perf_counter() - te0) * 1000.0, 3)

                    tasks = [_worker(w) for w in range(concurrency)]
                    if concurrency == 15:
                        tasks.append(_stream_export())
                    await asyncio.gather(*tasks)

                    total_expected_primary_payments += tier_writes
                    total_expected_primary_sum += Decimal("125.00") * tier_writes

                    assert failures == 0
                    tiers.append(
                        {
                            "concurrency": concurrency,
                            "ops_completed": len(latencies_ms),
                            "unexpected_failures": failures,
                            "p50_ms": _percentile(latencies_ms, 50),
                            "p95_ms": _percentile(latencies_ms, 95),
                            "p99_ms": _percentile(latencies_ms, 99),
                            "pool_wait_p95_ms": _percentile(pool_waits_ms, 95),
                            "pool_wait_max_ms": round(max(pool_waits_ms), 3) if pool_waits_ms else 0.0,
                            "stream_export_rows": export_rows if concurrency == 15 else 0,
                            "stream_export_ms": export_ms if concurrency == 15 else 0.0,
                        }
                    )

                # Verify zero state drift across all primary clinic payments.
                async with maker() as chk:
                    cnt, total = (
                        await chk.execute(
                            select(
                                func.count(models.Payment.id),
                                func.coalesce(func.sum(models.Payment.amount), 0),
                            ).where(models.Payment.tenant_id == primary_tid)
                        )
                    ).one()
                    assert int(cnt) == total_expected_primary_payments
                    assert Decimal(str(total)) == total_expected_primary_sum

                return {
                    "seed_seconds": seed_seconds,
                    "primary_patients": 12000,
                    "primary_appointments": 60000,
                    "noisy_tenants": 2,
                    "persisted_primary_payments": int(cnt),
                    "persisted_primary_sum": f"{Decimal(str(total)):.2f}",
                    "state_drift": "0.00",
                    "tiers": tiers,
                }
            finally:
                engine.pool.connect = orig_connect
                await engine.dispose()

        return asyncio.run(_bench())
