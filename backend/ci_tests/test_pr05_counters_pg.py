"""Real isolated PG 15 tests for PR-05 tenant number counters and fencing (T-014..T-016)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
import hashlib
import importlib.util
import inspect
import json
import subprocess

import psycopg2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import schemas
from backend.crud import billing as crud_billing
from backend.services import number_counter_service
from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    LegacyAllocatorFencedError,
    advance_counter_floor,
    assert_legacy_writer_fenced,
    reserve_next_number,
)
from backend.services.patient_service import PatientService
from backend.services.tenant_archive import decode_archive, encode_archive
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_identity import resolve_staff_mapping
from backend.services.tenant_archive_import import replace_clinic_business_data
from backend.services.tenant_archive_registry import validate_archive_compatibility
from backend.services.tenant_backup_config import supported_archive_revisions
from backend.services.tenant_restore_coordinator import run_confirmed_restore
from backend.services.tenant_restore_preview import (
    confirm_restore_preview,
    create_restore_preview,
)
from scripts.ops.synthetic_pg_harness import (
    PROJECT_ROOT,
    DisposablePostgresCluster,
    _scrubbed_env,
    _venv_python,
)

MIGRATION_PATH = PROJECT_ROOT / "backend" / "alembic" / "versions" / "20261226a001_tenant_number_counters.py"
ROLLBACK_TARGET_REV = "20261222b002"
ARCHIVE_KEY = b"5" * 32
ARCHIVE_KEYS = {"current": ARCHIVE_KEY}
ARCHIVE_INSTALL = "synth-pr05-numbering"
MAX_ARCHIVE_BYTES = 10 * 1024 * 1024


class _OwnerAsyncSession(AsyncSession):
    """Owner-role session matching test_pr19_full_restore_and_recovery_pg.py."""

    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_tenant_and_admin(
    conn, tenant_id: int, user_id: int, username: str, name: str
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (
                %s, %s, 'active', 'business', TRUE,
                NOW(), 0, 'off', 'Africa/Cairo',
                0, FALSE, 'disconnected', 0, 0
            )
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, name),
        )
        cur.execute(
            """
            INSERT INTO users (
                id, tenant_id, username, email, hashed_password, full_name, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            )
            VALUES (
                %s, %s, %s, %s, 'hash-pr05', %s, 'admin',
                0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0
            )
            ON CONFLICT (id) DO NOTHING
            """,
            (user_id, tenant_id, username, f"{username}@example.invalid", f"Admin {name}"),
        )
        for tbl in (
            "patients",
            "payments",
            "tenant_data_operations",
            "domain_events",
            "tenant_number_counters",
        ):
            cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", (tbl,))
            seq = cur.fetchone()[0]
            if seq:
                cur.execute("SELECT setval(%s, 95500, true)", (seq,))
    conn.commit()


def _read_counters(url: str, tenant_id: int) -> list[tuple[str, int]]:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT kind, last_issued
                FROM tenant_number_counters
                WHERE tenant_id = %s
                ORDER BY kind
                """,
                (tenant_id,),
            )
            return [(str(row[0]), int(row[1])) for row in cur.fetchall()]


def _read_live_maxes(url: str, tenant_id: int) -> tuple[int, int]:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(MAX(clinic_file_number), 0) FROM patients WHERE tenant_id = %s",
                (tenant_id,),
            )
            max_file = int(cur.fetchone()[0] or 0)
            cur.execute(
                "SELECT COALESCE(MAX(receipt_number), 0) FROM payments WHERE tenant_id = %s",
                (tenant_id,),
            )
            max_rcpt = int(cur.fetchone()[0] or 0)
            return max_file, max_rcpt


def _read_alembic_version(url: str) -> str:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version_num FROM alembic_version")
            return str(cur.fetchone()[0])


def _run_alembic(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        [_venv_python(), "-m", "alembic", "-c", "backend/alembic.ini", *args],
        cwd=PROJECT_ROOT,
        env=_scrubbed_env(database_url=url),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, (
        f"alembic {' '.join(args)} failed (rc={res.returncode}):\n"
        f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    )
    return res


def test_pr05_t014_counters_survive_real_archive_restore_and_alembic_downgrade() -> None:
    """T-014 / F-02: real archive restore (350) + Alembic CLI downgrade/re-upgrade preserve 500 -> >=501."""
    tenant_id = 95001
    admin_id = 95010

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        head_rev = _read_alembic_version(cluster.owner_url)

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "pr05_t014_admin", "PR05 T014 Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (95101, %s, 'Archived 350', '01095010350', 350, FALSE, 1, NOW())
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (95151, %s, 95101, %s, 100.00, %s, 'cash', 350, FALSE)
                    """,
                    (tenant_id, admin_id, datetime(2026, 6, 1, 10, 0)),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 350, NOW()), (%s, 'payment_receipt', 350, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
            conn.commit()

        async def _export_350_archive() -> bytes:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    exported = await export_clinic_archive_data(db, tenant_id, validate_restore=True)
                    assert exported["counter_floors"] == {
                        KIND_PATIENT_FILE: 350,
                        KIND_PAYMENT_RECEIPT: 350,
                    }
                    return encode_archive(
                        exported,
                        tenant_id=tenant_id,
                        installation_id=ARCHIVE_INSTALL,
                        schema_revision=head_rev,
                        key_id="current",
                        key=ARCHIVE_KEY,
                        version=2,
                    )
            finally:
                await engine.dispose()

        archive_350 = asyncio.run(_export_350_archive())

        # Legacy fixture: highest 500 issued for both counters, then removed.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (95102, %s, 'Issued 500 Removed', '01095010500', 500, FALSE, 1, NOW())
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (95152, %s, 95102, %s, 50.00, %s, 'cash', 500, FALSE)
                    """,
                    (tenant_id, admin_id, datetime(2026, 6, 2, 10, 0)),
                )
                cur.execute(
                    """
                    UPDATE tenant_number_counters
                    SET last_issued = 500, updated_at = NOW()
                    WHERE tenant_id = %s AND kind IN ('patient_file', 'payment_receipt')
                    """,
                    (tenant_id,),
                )
                cur.execute("DELETE FROM payments WHERE id = 95152")
                cur.execute("DELETE FROM patients WHERE id = 95102")
            conn.commit()

        assert _read_live_maxes(cluster.owner_url, tenant_id) == (350, 350)
        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 500),
            ("payment_receipt", 500),
        ]

        # Real app archive restore flow (preview -> confirm -> run_confirmed_restore).
        async def _restore_350_archive() -> None:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    op, conf, _hdr, _counts, _meta = await create_restore_preview(
                        db,
                        tenant_id=tenant_id,
                        actor_id=admin_id,
                        archive=archive_350,
                        installation_id=ARCHIVE_INSTALL,
                        keys=ARCHIVE_KEYS,
                        supported_revisions=supported_archive_revisions(head_rev),
                        max_bytes=MAX_ARCHIVE_BYTES,
                    )
                    await confirm_restore_preview(
                        db,
                        tenant_id=tenant_id,
                        actor_id=admin_id,
                        operation_id=op.id,
                        confirmation=conf,
                        archive_digest=hashlib.sha256(archive_350).hexdigest(),
                    )
                    await run_confirmed_restore(
                        db,
                        tenant_id=tenant_id,
                        operation_id=op.id,
                        installation_id=ARCHIVE_INSTALL,
                        keys=ARCHIVE_KEYS,
                        supported_revisions=supported_archive_revisions(head_rev),
                        max_bytes=MAX_ARCHIVE_BYTES,
                    )
            finally:
                await engine.dispose()

        asyncio.run(_restore_350_archive())

        live_after_restore = _read_live_maxes(cluster.owner_url, tenant_id)
        counters_after_restore = _read_counters(cluster.owner_url, tenant_id)
        assert live_after_restore == (350, 350)
        assert counters_after_restore == [("patient_file", 500), ("payment_receipt", 500)]

        # Real Alembic CLI downgrade across 20261226a001 to 20261222b002.
        _run_alembic(cluster.owner_url, "downgrade", ROLLBACK_TARGET_REV)
        rev_after_down = _read_alembic_version(cluster.owner_url)
        counters_after_down = _read_counters(cluster.owner_url, tenant_id)
        assert rev_after_down == ROLLBACK_TARGET_REV
        assert counters_after_down == [("patient_file", 500), ("payment_receipt", 500)]

        # Real Alembic CLI re-upgrade back to head.
        _run_alembic(cluster.owner_url, "upgrade", "head")
        rev_after_up = _read_alembic_version(cluster.owner_url)
        counters_after_up = _read_counters(cluster.owner_url, tenant_id)
        assert rev_after_up == head_rev
        assert counters_after_up == [("patient_file", 500), ("payment_receipt", 500)]

        # Issue next patient file number and payment receipt number via real app paths.
        async def _issue_next() -> tuple[int, int]:
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    new_patient = await PatientService(db, tenant_id).create_patient(
                        schemas.PatientCreate(name="T014 Next Patient", phone="01095010501"),
                        db=db,
                        tenant_id=tenant_id,
                        creator_role="admin",
                        commit=True,
                    )
                    new_payment = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=new_patient.id,
                            expected_clinic_file_number=new_patient.clinic_file_number,
                            amount=Decimal("150.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_id,
                        doctor_id=admin_id,
                        commit=True,
                    )
                    return int(new_patient.clinic_file_number), int(new_payment.receipt_number)
            finally:
                await engine.dispose()

        next_file, next_receipt = asyncio.run(_issue_next())
        final_counters = _read_counters(cluster.owner_url, tenant_id)

        evidence = {
            "head_rev": head_rev,
            "rev_after_downgrade": rev_after_down,
            "rev_after_reupgrade": rev_after_up,
            "live_max_after_restore": list(live_after_restore),
            "counters_after_restore": counters_after_restore,
            "counters_after_downgrade": counters_after_down,
            "counters_after_reupgrade": counters_after_up,
            "next_patient_file_number": next_file,
            "next_payment_receipt_number": next_receipt,
            "final_counters": final_counters,
        }
        print("\nT014_EVIDENCE=" + json.dumps(evidence, sort_keys=True))

        assert next_file >= 501 and next_file == 501
        assert next_receipt >= 501 and next_receipt == 501
        assert final_counters == [("patient_file", 501), ("payment_receipt", 501)]


def test_pr05_t015_fresh_restore_explicit_floor_700_and_unassigned_backfill_gate() -> None:
    """T-015 / F-02: fresh restore with explicit 700, metadata 650, legacy NULL -> reserve 700 first."""
    tenant_id = 95002
    admin_id = 95020

    # Cluster A: source clinic holding metadata counter floor 650 and a legacy NULL patient.
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as source:
        source.run_migrations()
        head_rev = _read_alembic_version(source.owner_url)
        with psycopg2.connect(source.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "pr05_t015_admin", "PR05 T015 Source")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (95201, %s, 'Legacy Unassigned', '01095020001', NULL, FALSE, 1, NOW())
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 650, NOW()), (%s, 'payment_receipt', 650, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
            conn.commit()

        async def _export_source() -> bytes:
            engine = create_async_engine(_async_url(source.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    exported = await export_clinic_archive_data(db, tenant_id, validate_restore=True)
                    assert exported["counter_floors"] == {
                        KIND_PATIENT_FILE: 650,
                        KIND_PAYMENT_RECEIPT: 650,
                    }
                    assert len(exported["data"]["patients"]) == 1
                    assert exported["data"]["patients"][0]["clinic_file_number"] is None
                    return encode_archive(
                        exported,
                        tenant_id=tenant_id,
                        installation_id=ARCHIVE_INSTALL,
                        schema_revision=head_rev,
                        key_id="current",
                        key=ARCHIVE_KEY,
                        version=2,
                    )
            finally:
                await engine.dispose()

        archive_bytes = asyncio.run(_export_source())

    # Cluster B: brand-new empty target clinic (fresh restore).
    coordinator_params = set(inspect.signature(run_confirmed_restore).parameters)
    coordinator_accepts_explicit_floors = (
        "explicit_file_floor" in coordinator_params
        and "explicit_receipt_floor" in coordinator_params
    )
    backfill_candidates = [
        name
        for mod in (number_counter_service, PatientService)
        for name in dir(mod)
        if "backfill" in name.lower()
    ]

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as fresh:
        fresh.run_migrations()
        with psycopg2.connect(fresh.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "pr05_t015_admin", "PR05 T015 Fresh")

        assert _read_counters(fresh.owner_url, tenant_id) == []
        assert _read_live_maxes(fresh.owner_url, tenant_id) == (0, 0)

        async def _restore_and_check() -> dict[str, object]:
            engine = create_async_engine(_async_url(fresh.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                header, payload = decode_archive(
                    archive_bytes,
                    tenant_id=tenant_id,
                    installation_id=ARCHIVE_INSTALL,
                    keys=ARCHIVE_KEYS,
                    max_bytes=MAX_ARCHIVE_BYTES,
                )
                assert header["schema_revision"] in supported_archive_revisions(head_rev)

                async with maker() as db:
                    staff_map = await resolve_staff_mapping(
                        db, tenant_id, payload["data"]["staff_references"]
                    )
                    data, _ = await validate_archive_compatibility(
                        db, payload, tenant_id=tenant_id, external_ids={}
                    )
                    _counts, mapping = await replace_clinic_business_data(
                        db,
                        tenant_id=tenant_id,
                        data=data,
                        staff_mapping=staff_map,
                        external_ids={},
                        clinic_settings=payload.get("clinic_settings"),
                        archived_counter_floors=payload.get("counter_floors"),
                        explicit_file_floor=700,
                        explicit_receipt_floor=700,
                    )
                    await db.commit()
                    legacy_id = mapping["patients"][95201]

                counters_after_restore = _read_counters(fresh.owner_url, tenant_id)
                with psycopg2.connect(fresh.owner_url) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT clinic_file_number FROM patients WHERE id = %s AND tenant_id = %s",
                            (legacy_id, tenant_id),
                        )
                        legacy_file_after_restore = cur.fetchone()[0]
                assert legacy_file_after_restore is None

                # Unapproved backfill check: ordinary update must keep NULL unassigned.
                async with maker() as db:
                    await PatientService(db, tenant_id).update_patient(
                        legacy_id,
                        schemas.PatientUpdate(notes="Unapproved edit", version=1),
                        db=db,
                        tenant_id=tenant_id,
                        updater_role="admin",
                    )

                with psycopg2.connect(fresh.owner_url) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT clinic_file_number FROM patients WHERE id = %s AND tenant_id = %s",
                            (legacy_id, tenant_id),
                        )
                        legacy_file_after_update = cur.fetchone()[0]
                assert legacy_file_after_update is None

                # Reserve first numbers after fresh restore via real app creation paths.
                async with maker() as db:
                    first_patient = await PatientService(db, tenant_id).create_patient(
                        schemas.PatientCreate(
                            name="T015 First Post Restore", phone="01095020700"
                        ),
                        db=db,
                        tenant_id=tenant_id,
                        creator_role="admin",
                        commit=True,
                    )
                    first_payment = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=first_patient.id,
                            expected_clinic_file_number=first_patient.clinic_file_number,
                            amount=Decimal("200.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_id,
                        doctor_id=admin_id,
                        commit=True,
                    )
                    first_file = int(first_patient.clinic_file_number)
                    first_receipt = int(first_payment.receipt_number)

                counters_after_reserve = _read_counters(fresh.owner_url, tenant_id)
                with psycopg2.connect(fresh.owner_url) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT clinic_file_number FROM patients WHERE id = %s AND tenant_id = %s",
                            (legacy_id, tenant_id),
                        )
                        legacy_file_final = cur.fetchone()[0]

                return {
                    "counters_after_restore": counters_after_restore,
                    "first_patient_file": first_file,
                    "first_payment_receipt": first_receipt,
                    "counters_after_reserve": counters_after_reserve,
                    "legacy_file_after_restore": legacy_file_after_restore,
                    "legacy_file_after_unapproved_update": legacy_file_after_update,
                    "legacy_file_final": legacy_file_final,
                    "coordinator_accepts_explicit_floors": coordinator_accepts_explicit_floors,
                    "approved_backfill_api_present": bool(backfill_candidates),
                    "backfill_candidates": backfill_candidates,
                }
            finally:
                await engine.dispose()

        evidence = asyncio.run(_restore_and_check())
        print("\nT015_EVIDENCE=" + json.dumps(evidence, sort_keys=True))

        assert evidence["legacy_file_final"] is None
        assert evidence["first_patient_file"] == 700, (
            f"T-015 expected first reserved clinic_file_number == 700, got "
            f"{evidence['first_patient_file']} (evidence={evidence})"
        )
        assert evidence["first_payment_receipt"] == 700, (
            f"T-015 expected first reserved receipt_number == 700, got "
            f"{evidence['first_payment_receipt']} (evidence={evidence})"
        )


def test_pr05_t016_concurrent_issue_and_competing_legacy_writer_during_cutover() -> None:
    """T-016 / F-02: 10 concurrent modern writers + 2 concurrent legacy MAX+1 writers during cutover."""
    tenant_id = 95003
    admin_id = 95030
    base_patient_id = 95301

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "pr05_t016_admin", "PR05 T016 Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, %s, 'Baseline Cutover Patient', '01095030000', 1, FALSE, 1, NOW())
                    """,
                    (base_patient_id, tenant_id),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (95351, %s, %s, %s, 50.00, %s, 'cash', 1, FALSE)
                    """,
                    (tenant_id, base_patient_id, admin_id, datetime(2026, 6, 1, 10, 0)),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 50, NOW()), (%s, 'payment_receipt', 50, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
            conn.commit()

        # In-process legacy helper guard remains fenced.
        with pytest.raises(LegacyAllocatorFencedError):
            assert_legacy_writer_fenced("legacy_max_plus_1")

        def _legacy_file_writer() -> dict[str, object]:
            conn = psycopg2.connect(cluster.app_url)
            try:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_id),))
                    cur.execute(
                        "SELECT COALESCE(MAX(clinic_file_number), 0) + 1 FROM patients WHERE tenant_id = %s",
                        (tenant_id,),
                    )
                    candidate = int(cur.fetchone()[0])
                    cur.execute(
                        """
                        INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                        VALUES (%s, 'Legacy Concurrent Patient', '01095039991', %s, FALSE, 1, NOW())
                        RETURNING id, clinic_file_number
                        """,
                        (tenant_id, candidate),
                    )
                    row = cur.fetchone()
                conn.commit()
                return {
                    "writer": "legacy_patient_max_plus_1",
                    "status": "committed",
                    "id": int(row[0]),
                    "number": int(row[1]),
                }
            except Exception as exc:
                conn.rollback()
                return {
                    "writer": "legacy_patient_max_plus_1",
                    "status": "rejected",
                    "error_type": type(exc).__name__,
                    "pgcode": getattr(exc, "pgcode", None),
                    "detail": str(exc).strip(),
                }
            finally:
                conn.close()

        def _legacy_receipt_writer() -> dict[str, object]:
            conn = psycopg2.connect(cluster.app_url)
            try:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_id),))
                    cur.execute(
                        "SELECT COALESCE(MAX(receipt_number), 0) + 1 FROM payments WHERE tenant_id = %s",
                        (tenant_id,),
                    )
                    candidate = int(cur.fetchone()[0])
                    cur.execute(
                        """
                        INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                        VALUES (%s, %s, %s, 10.00, NOW(), 'cash', %s, FALSE)
                        RETURNING id, receipt_number
                        """,
                        (tenant_id, base_patient_id, admin_id, candidate),
                    )
                    row = cur.fetchone()
                conn.commit()
                return {
                    "writer": "legacy_receipt_max_plus_1",
                    "status": "committed",
                    "id": int(row[0]),
                    "number": int(row[1]),
                }
            except Exception as exc:
                conn.rollback()
                return {
                    "writer": "legacy_receipt_max_plus_1",
                    "status": "rejected",
                    "error_type": type(exc).__name__,
                    "pgcode": getattr(exc, "pgcode", None),
                    "detail": str(exc).strip(),
                }
            finally:
                conn.close()

        async def _run_cutover_race() -> dict[str, object]:
            engine = create_async_engine(
                _async_url(cluster.owner_url),
                pool_size=12,
                max_overflow=4,
                connect_args={"ssl": False},
            )
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            barrier = asyncio.Barrier(12)
            modern_files: list[int] = []
            modern_receipts: list[int] = []
            modern_errors: list[dict[str, str]] = []

            async def _modern_worker(idx: int) -> None:
                await barrier.wait()
                try:
                    async with maker() as cdb:
                        pat = await PatientService(cdb, tenant_id).create_patient(
                            schemas.PatientCreate(
                                name=f"Cutover Modern {idx}",
                                phone=f"01095030{idx:03d}",
                            ),
                            db=cdb,
                            tenant_id=tenant_id,
                            creator_role="admin",
                            commit=True,
                        )
                        pay = await crud_billing.create_payment(
                            cdb,
                            schemas.PaymentCreate(
                                patient_id=base_patient_id,
                                expected_clinic_file_number=1,
                                amount=Decimal("25.00"),
                                payment_method="cash",
                                date=datetime(2026, 6, 15, 12, 0),
                            ),
                            tenant_id=tenant_id,
                            doctor_id=admin_id,
                            commit=True,
                        )
                        modern_files.append(int(pat.clinic_file_number))
                        modern_receipts.append(int(pay.receipt_number))
                except Exception as exc:
                    modern_errors.append(
                        {"worker": f"modern_{idx}", "error_type": type(exc).__name__, "detail": str(exc)}
                    )

            async def _run_legacy(fn) -> dict[str, object]:
                await barrier.wait()
                return await asyncio.to_thread(fn)

            try:
                results = await asyncio.gather(
                    *[_modern_worker(i) for i in range(10)],
                    _run_legacy(_legacy_file_writer),
                    _run_legacy(_legacy_receipt_writer),
                )
                legacy_outcomes = [r for r in results if isinstance(r, dict)]
            finally:
                await engine.dispose()

            return {
                "modern_file_numbers": sorted(modern_files),
                "modern_receipt_numbers": sorted(modern_receipts),
                "modern_errors": modern_errors,
                "legacy_outcomes": legacy_outcomes,
            }

        race = asyncio.run(_run_cutover_race())

        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, name, clinic_file_number FROM patients WHERE tenant_id = %s ORDER BY clinic_file_number, id",
                    (tenant_id,),
                )
                persisted_patients = [
                    {"id": int(r[0]), "name": str(r[1]), "clinic_file_number": r[2]}
                    for r in cur.fetchall()
                ]
                cur.execute(
                    "SELECT id, receipt_number, amount::text FROM payments WHERE tenant_id = %s ORDER BY receipt_number, id",
                    (tenant_id,),
                )
                persisted_payments = [
                    {"id": int(r[0]), "receipt_number": r[1], "amount": str(r[2])}
                    for r in cur.fetchall()
                ]

        final_counters = _read_counters(cluster.owner_url, tenant_id)
        evidence = {
            **race,
            "final_counters": final_counters,
            "persisted_patient_files": persisted_patients,
            "persisted_payment_receipts": persisted_payments,
        }
        print("\nT016_EVIDENCE=" + json.dumps(evidence, sort_keys=True))

        assert race["modern_errors"] == [], f"Modern writer errors: {race['modern_errors']}"
        assert race["modern_file_numbers"] == list(range(51, 61))
        assert race["modern_receipt_numbers"] == list(range(51, 61))
        assert all(o["status"] == "rejected" for o in race["legacy_outcomes"]), (
            f"T-016 expected independent legacy MAX+1 writers to be fenced during cutover, "
            f"but outcomes were: {race['legacy_outcomes']}"
        )


def _seed_tenant(conn, tenant_id: int, name: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted
            )
            VALUES (%s, %s, 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, name),
        )
    conn.commit()


def test_pr05_t014_t015_t016_counters_survive_restore_downgrade_and_concurrency():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant(conn, 95001, "PR05 T014 Clinic")
            _seed_tenant(conn, 95002, "PR05 T015 Clinic")
            _seed_tenant(conn, 95003, "PR05 T016 Clinic")
            with conn.cursor() as cur:
                # T-014: highest 500 removed in legacy fixture, counter holds floor 500.
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (95001, 'patient_file', 500, NOW()), (95001, 'payment_receipt', 500, NOW())
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES (95101, 95001, 'Archived 350', 350, FALSE, NOW())
                    """
                )
                # T-015: legacy NULL unassigned patient must stay NULL.
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES (95201, 95002, 'Legacy Unassigned', NULL, FALSE, NOW())
                    """
                )
            conn.commit()

        # Verify Alembic downgrade() retains tenant_number_counters table & rows (M-01).
        spec = importlib.util.spec_from_file_location("m_20261226a001", MIGRATION_PATH)
        assert spec and spec.loader
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)
        assert mig.downgrade() is None

        async def _verify_all():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    # T-014: archived floor 350 must NOT regress counter floor 500 -> next >= 501.
                    f_floor = await advance_counter_floor(db, 95001, KIND_PATIENT_FILE, archived_floor=350)
                    r_floor = await advance_counter_floor(db, 95001, KIND_PAYMENT_RECEIPT, archived_floor=350)
                    assert f_floor == 500
                    assert r_floor == 500
                    next_file = await reserve_next_number(db, 95001, KIND_PATIENT_FILE)
                    next_rcpt = await reserve_next_number(db, 95001, KIND_PAYMENT_RECEIPT)
                    assert next_file >= 501
                    assert next_rcpt >= 501
                    await db.commit()

                    # T-015: explicit_floor=700 > archived_floor=650 -> floor 700, next 701.
                    t15_floor = await advance_counter_floor(
                        db, 95002, KIND_PATIENT_FILE, archived_floor=650, explicit_floor=700
                    )
                    assert t15_floor == 700
                    assert await reserve_next_number(db, 95002, KIND_PATIENT_FILE) == 701
                    await db.commit()

                # T-016: 10 concurrent reservations -> strictly unique increasing 1..10.
                async def _reserve_one():
                    async with maker() as cdb:
                        num = await reserve_next_number(cdb, 95003, KIND_PAYMENT_RECEIPT)
                        await cdb.commit()
                        return num

                results = await asyncio.gather(*[_reserve_one() for _ in range(10)])
                assert sorted(results) == list(range(1, 11))
            finally:
                await engine.dispose()

        asyncio.run(_verify_all())

        # T-016: legacy writer fenced deterministically.
        with pytest.raises(LegacyAllocatorFencedError):
            assert_legacy_writer_fenced("legacy_max_plus_1")

        # Independent second connection check: legacy NULL remains NULL, counters persisted.
        with psycopg2.connect(cluster.owner_url) as check_conn:
            with check_conn.cursor() as cur:
                cur.execute("SELECT clinic_file_number FROM patients WHERE id = 95201")
                assert cur.fetchone()[0] is None
                cur.execute(
                    "SELECT kind, last_issued FROM tenant_number_counters WHERE tenant_id = 95001 ORDER BY kind"
                )
                assert cur.fetchall() == [("patient_file", 501), ("payment_receipt", 501)]
                cur.execute(
                    "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = 95003 AND kind = 'payment_receipt'"
                )
                assert cur.fetchone()[0] == 10
