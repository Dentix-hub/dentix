"""Isolated PG15 verification for T-016 database-level legacy number writer fence.

Verifies migration ``20261229a001`` using real disposable PostgreSQL 15 clusters
and actual provisioned restricted roles (``dentix_synth_app`` NOSUPERUSER
NOBYPASSRLS and ``dentix_synth_system`` NOSUPERUSER BYPASSRLS).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import os
import subprocess
import time

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import schemas
from backend.crud import billing as crud_billing
from backend.database import CustomAsyncRlsSession, RlsContext
from backend.scripts import preflight_migrations as preflight
from backend.services.number_counter_service import (
    KIND_PATIENT_FILE,
    KIND_PAYMENT_RECEIPT,
    LEGACY_WRITER_FENCE_ERROR_CODE,
    LEGACY_WRITER_FENCE_SQLSTATE,
    advance_counter_floor,
    reserve_next_number,
)
from backend.services.patient_service import PatientService
from backend.services.tenant_archive import encode_archive
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_import import GATE_NAMESPACE
from backend.services.tenant_backup_config import supported_archive_revisions
from backend.services.tenant_restore_coordinator import run_confirmed_restore
from backend.services.tenant_restore_preview import (
    confirm_restore_preview,
    create_restore_preview,
)
from scripts.ops.synthetic_pg_harness import (
    APP_USER,
    PROJECT_ROOT,
    SYSTEM_USER,
    DisposablePostgresCluster,
    _scrubbed_env,
    _venv_python,
)

PREV_REV = "20261228a001"
HEAD_REV = "20261230a001"
ARCHIVE_KEY = b"6" * 32
ARCHIVE_KEYS = {"current": ARCHIVE_KEY}
ARCHIVE_INSTALL = "synth-t016-fence"
MAX_ARCHIVE_BYTES = 10 * 1024 * 1024

_LOCK_NS_FILE = 1346784835  # 0x50464E43 ("PFNC")
_LOCK_NS_RECEIPT = 1347571267  # 0x50524E43 ("PRNC")
FENCE_FUNCTIONS = (
    "dentix_assert_managed_number_write",
    "dentix_fence_patient_file_number_writer",
    "dentix_fence_payment_receipt_number_writer",
)
FENCE_TRIGGERS = (
    ("patients", "trg_patients_fence_legacy_file_number"),
    ("payments", "trg_payments_fence_legacy_receipt_number"),
)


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
                %s, %s, %s, %s, 'hash-t016', %s, 'admin',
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
                cur.execute("SELECT setval(%s, GREATEST(nextval(%s), 96500), true)", (seq, seq))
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


def _read_alembic_version(url: str) -> str:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version_num FROM alembic_version")
            return str(cur.fetchone()[0])


def _read_fence_objects(url: str) -> tuple[set[str], set[tuple[str, str]]]:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.proname
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public'
                  AND p.proname = ANY(%s)
                """,
                (list(FENCE_FUNCTIONS),),
            )
            procs = {str(r[0]) for r in cur.fetchall()}
            cur.execute(
                """
                SELECT c.relname, t.tgname
                FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND NOT t.tgisinternal
                  AND t.tgname IN (
                      'trg_patients_fence_legacy_file_number',
                      'trg_payments_fence_legacy_receipt_number'
                  )
                """
            )
            triggers = {(str(r[0]), str(r[1])) for r in cur.fetchall()}
            return procs, triggers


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


def _run_drift_check(url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_venv_python(), "-m", "backend.scripts.check_migration_drift"],
        cwd=PROJECT_ROOT,
        env=_scrubbed_env(database_url=url),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_fenced_error(outcome: dict[str, object]) -> None:
    assert outcome["status"] == "rejected", f"Expected rejected outcome, got {outcome}"
    assert outcome["pgcode"] == LEGACY_WRITER_FENCE_SQLSTATE, (
        f"Expected SQLSTATE {LEGACY_WRITER_FENCE_SQLSTATE}, got {outcome}"
    )
    assert LEGACY_WRITER_FENCE_ERROR_CODE in str(outcome["detail"]), (
        f"Expected attributable error code {LEGACY_WRITER_FENCE_ERROR_CODE}, got {outcome}"
    )


def _attempt_direct_insert(
    url: str,
    *,
    tenant_id: int,
    table: str,
    number: int,
    base_patient_id: int,
    admin_id: int,
    set_rls: bool = True,
    pre_sql: tuple[tuple[str, tuple], ...] = (),
    label: str = "",
) -> dict[str, object]:
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cur:
            if set_rls:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_id),))
            for stmt, params in pre_sql:
                cur.execute(stmt, params)
            if table == "patients":
                cur.execute(
                    """
                    INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, %s, '01096000999', %s, FALSE, 1, NOW())
                    RETURNING id, clinic_file_number
                    """,
                    (tenant_id, f"Direct {label or number}", number),
                )
            elif table == "payments":
                cur.execute(
                    """
                    INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (%s, %s, %s, 10.00, NOW(), 'cash', %s, FALSE)
                    RETURNING id, receipt_number
                    """,
                    (tenant_id, base_patient_id, admin_id, number),
                )
            else:
                raise ValueError(f"Unsupported table: {table}")
            row = cur.fetchone()
        conn.commit()
        return {
            "label": label or f"{table}:{number}",
            "status": "committed",
            "id": int(row[0]),
            "number": int(row[1]),
        }
    except Exception as exc:
        conn.rollback()
        return {
            "label": label or f"{table}:{number}",
            "status": "rejected",
            "error_type": type(exc).__name__,
            "pgcode": getattr(exc, "pgcode", None),
            "detail": str(exc).strip(),
        }
    finally:
        conn.close()


def _attempt_direct_update(
    url: str,
    *,
    tenant_id: int,
    table: str,
    row_id: int,
    new_number: int,
    label: str,
    set_rls: bool = True,
) -> dict[str, object]:
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cur:
            if set_rls:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_id),))
            if table == "patients":
                cur.execute(
                    "UPDATE patients SET clinic_file_number = %s WHERE id = %s AND tenant_id = %s",
                    (new_number, row_id, tenant_id),
                )
            elif table == "payments":
                cur.execute(
                    "UPDATE payments SET receipt_number = %s WHERE id = %s AND tenant_id = %s",
                    (new_number, row_id, tenant_id),
                )
            else:
                raise ValueError(f"Unsupported table: {table}")
            assert cur.rowcount == 1
        conn.commit()
        return {"label": label, "status": "committed"}
    except Exception as exc:
        conn.rollback()
        return {
            "label": label,
            "status": "rejected",
            "error_type": type(exc).__name__,
            "pgcode": getattr(exc, "pgcode", None),
            "detail": str(exc).strip(),
        }
    finally:
        conn.close()


def _attempt_direct_null_update(
    url: str,
    *,
    tenant_id: int,
    table: str,
    row_id: int,
    set_rls: bool = True,
    label: str = "",
) -> dict[str, object]:
    conn = psycopg2.connect(url)
    try:
        with conn.cursor() as cur:
            if set_rls:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_id),))
            if table == "patients":
                cur.execute(
                    "UPDATE patients SET clinic_file_number = NULL WHERE id = %s AND tenant_id = %s",
                    (row_id, tenant_id),
                )
            elif table == "payments":
                cur.execute(
                    "UPDATE payments SET receipt_number = NULL WHERE id = %s AND tenant_id = %s",
                    (row_id, tenant_id),
                )
            else:
                raise ValueError(f"Unsupported table: {table}")
            assert cur.rowcount == 1
        conn.commit()
        return {"label": label or f"null_{table}_{row_id}", "status": "committed"}
    except Exception as exc:
        conn.rollback()
        return {
            "label": label or f"null_{table}_{row_id}",
            "status": "rejected",
            "error_type": type(exc).__name__,
            "pgcode": getattr(exc, "pgcode", None),
            "detail": str(exc).strip(),
        }
    finally:
        conn.close()


def _wait_for_advisory_waiter(
    owner_url: str,
    *,
    tenant_id: int,
    expected_classids: tuple[int, ...],
    timeout: float = 10.0,
) -> tuple[int, str]:
    """Poll pg_locks until an advisory lock wait on (tenant_id, expected_classids) appears."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT l.classid::bigint, l.mode
                    FROM pg_catalog.pg_locks l
                    JOIN pg_catalog.pg_database d ON d.oid = l.database
                    WHERE d.datname = current_database()
                      AND l.locktype = 'advisory'
                      AND l.classid = ANY(%s)
                      AND l.objid = %s::oid
                      AND l.objsubid = 2
                      AND l.granted = false
                    LIMIT 1
                    """,
                    ([c & 0xFFFFFFFF for c in expected_classids], tenant_id),
                )
                row = cur.fetchone()
                if row is not None:
                    return int(row[0]), str(row[1])
        time.sleep(0.02)
    raise AssertionError(
        f"Timed out after {timeout}s waiting for advisory lock waiter "
        f"(tenant_id={tenant_id}, classids={expected_classids})"
    )


def _read_granted_advisory_locks(
    owner_url: str, *, tenant_id: int, classids: tuple[int, ...]
) -> list[tuple[int, str]]:
    with psycopg2.connect(owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT l.classid::bigint, l.mode
                FROM pg_catalog.pg_locks l
                JOIN pg_catalog.pg_database d ON d.oid = l.database
                WHERE d.datname = current_database()
                  AND l.locktype = 'advisory'
                  AND l.classid = ANY(%s)
                  AND l.objid = %s::oid
                  AND l.objsubid = 2
                  AND l.granted = true
                ORDER BY l.classid, l.mode
                """,
                ([c & 0xFFFFFFFF for c in classids], tenant_id),
            )
            return [(int(r[0]), str(r[1])) for r in cur.fetchall()]


def _read_fence_definitions(url: str) -> dict[str, dict[str, str]]:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.proname, pg_get_functiondef(p.oid)
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public'
                  AND p.proname = ANY(%s)
                ORDER BY p.proname
                """,
                (list(FENCE_FUNCTIONS),),
            )
            funcs = {str(r[0]): str(r[1]).strip() for r in cur.fetchall()}
            cur.execute(
                """
                SELECT c.relname || '.' || t.tgname, pg_get_triggerdef(t.oid)
                FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND NOT t.tgisinternal
                  AND t.tgname IN (
                      'trg_patients_fence_legacy_file_number',
                      'trg_payments_fence_legacy_receipt_number'
                  )
                ORDER BY c.relname, t.tgname
                """
            )
            triggers = {str(r[0]): str(r[1]).strip() for r in cur.fetchall()}
            return {"functions": funcs, "triggers": triggers}


def _assert_role_flags(url: str, expected_role: str, *, expect_bypassrls: bool) -> None:
    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT current_user, r.rolsuper, r.rolbypassrls
                FROM pg_roles r
                WHERE r.rolname = current_user
                """
            )
            current_user, rolsuper, rolbypassrls = cur.fetchone()
    assert current_user == expected_role
    assert rolsuper is False
    assert bool(rolbypassrls) is expect_bypassrls


def test_t016_restricted_app_concurrent_issuance_and_legacy_rejection_below_at_above_high_water() -> None:
    tenant_id = 96001
    admin_id = 96010
    base_patient_id = 96101
    null_patient_id = 96102
    base_payment_id = 96151
    null_payment_id = 96152

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        _assert_role_flags(cluster.app_url, APP_USER, expect_bypassrls=False)
        _assert_role_flags(cluster.system_url, SYSTEM_USER, expect_bypassrls=True)

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "t016_admin", "T016 Fence Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES
                        (%s, %s, 'Base Patient 1', '01096000001', 1, FALSE, 1, NOW()),
                        (%s, %s, 'Null Legacy Patient', '01096000002', NULL, FALSE, 1, NOW())
                    """,
                    (base_patient_id, tenant_id, null_patient_id, tenant_id),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES
                        (%s, %s, %s, %s, 50.00, %s, 'cash', 1, FALSE),
                        (%s, %s, %s, %s, 20.00, %s, 'cash', NULL, FALSE)
                    """,
                    (
                        base_payment_id, tenant_id, base_patient_id, admin_id, datetime(2026, 6, 1, 10, 0),
                        null_payment_id, tenant_id, base_patient_id, admin_id, datetime(2026, 6, 1, 10, 5),
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 50, NOW()), (%s, 'payment_receipt', 50, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
            conn.commit()

        legacy_probes = [
            ("patients", 2, "patient_below_floor_2"),
            ("patients", 50, "patient_at_floor_50"),
            ("patients", 51, "patient_inflight_51"),
            ("patients", 61, "patient_above_floor_61"),
            ("patients", 999, "patient_above_floor_999"),
            ("payments", 2, "receipt_below_floor_2"),
            ("payments", 50, "receipt_at_floor_50"),
            ("payments", 51, "receipt_inflight_51"),
            ("payments", 61, "receipt_above_floor_61"),
            ("payments", 999, "receipt_above_floor_999"),
        ]

        async def _run_concurrent() -> dict[str, object]:
            engine = create_async_engine(
                _async_url(cluster.app_url),
                pool_size=12,
                max_overflow=4,
                connect_args={"ssl": False},
            )
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            barrier = asyncio.Barrier(10 + len(legacy_probes))
            modern_files: list[int] = []
            modern_receipts: list[int] = []
            modern_errors: list[dict[str, str]] = []

            async def _modern_worker(idx: int) -> None:
                await barrier.wait()
                try:
                    async with maker(context=RlsContext(tenant_id=tenant_id)) as cdb:
                        pat = await PatientService(cdb, tenant_id).create_patient(
                            schemas.PatientCreate(
                                name=f"Restricted Modern {idx}",
                                phone=f"01096010{idx:03d}",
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

            async def _legacy_worker(table: str, number: int, label: str) -> dict[str, object]:
                await barrier.wait()
                return await asyncio.to_thread(
                    _attempt_direct_insert,
                    cluster.app_url,
                    tenant_id=tenant_id,
                    table=table,
                    number=number,
                    base_patient_id=base_patient_id,
                    admin_id=admin_id,
                    label=label,
                )

            try:
                results = await asyncio.gather(
                    *[_modern_worker(i) for i in range(10)],
                    *[_legacy_worker(tbl, num, lbl) for tbl, num, lbl in legacy_probes],
                )
                legacy_outcomes = [r for r in results if isinstance(r, dict)]
            finally:
                await engine.dispose()

            return {
                "modern_errors": modern_errors,
                "modern_file_numbers": sorted(modern_files),
                "modern_receipt_numbers": sorted(modern_receipts),
                "legacy_outcomes": legacy_outcomes,
            }

        race = asyncio.run(_run_concurrent())
        assert race["modern_errors"] == []
        assert race["modern_file_numbers"] == list(range(51, 61))
        assert race["modern_receipt_numbers"] == list(range(51, 61))
        for outcome in race["legacy_outcomes"]:
            _assert_fenced_error(outcome)

        # Unauthorized UPDATEs via restricted app role.
        for outcome in (
            _attempt_direct_update(
                cluster.app_url, tenant_id=tenant_id, table="patients",
                row_id=null_patient_id, new_number=2, label="upd_patient_null_to_2",
            ),
            _attempt_direct_update(
                cluster.app_url, tenant_id=tenant_id, table="patients",
                row_id=base_patient_id, new_number=2, label="upd_patient_1_to_2",
            ),
            _attempt_direct_update(
                cluster.app_url, tenant_id=tenant_id, table="payments",
                row_id=null_payment_id, new_number=2, label="upd_receipt_null_to_2",
            ),
            _attempt_direct_update(
                cluster.app_url, tenant_id=tenant_id, table="payments",
                row_id=base_payment_id, new_number=2, label="upd_receipt_1_to_2",
            ),
        ):
            _assert_fenced_error(outcome)

        # Immutable issued numbers must NOT be cleared to NULL by app or system roles.
        for url, set_rls, role_lbl in (
            (cluster.app_url, True, "app"),
            (cluster.system_url, False, "sys"),
        ):
            _assert_fenced_error(
                _attempt_direct_null_update(
                    url, tenant_id=tenant_id, table="patients",
                    row_id=base_patient_id, set_rls=set_rls,
                    label=f"null_patient_{role_lbl}",
                )
            )
            _assert_fenced_error(
                _attempt_direct_null_update(
                    url, tenant_id=tenant_id, table="payments",
                    row_id=base_payment_id, set_rls=set_rls,
                    label=f"null_receipt_{role_lbl}",
                )
            )
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT clinic_file_number FROM patients WHERE id = %s", (base_patient_id,))
                assert cur.fetchone()[0] == 1
                cur.execute("SELECT receipt_number FROM payments WHERE id = %s", (base_payment_id,))
                assert cur.fetchone()[0] == 1

        # Restricted NOSUPERUSER BYPASSRLS system role is ALSO fenced on unauthorized writes.
        for tbl, num, lbl in (("patients", 2, "sys_patient_2"), ("patients", 70, "sys_patient_70"),
                              ("payments", 2, "sys_receipt_2"), ("payments", 70, "sys_receipt_70")):
            _assert_fenced_error(
                _attempt_direct_insert(
                    cluster.system_url,
                    tenant_id=tenant_id,
                    table=tbl,
                    number=num,
                    base_patient_id=base_patient_id,
                    admin_id=admin_id,
                    set_rls=False,
                    label=lbl,
                )
            )

        # Anti-spoofing: forging GUCs without holding the matching exclusive advisory lock fails.
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url,
                tenant_id=tenant_id,
                table="patients",
                number=60,
                base_patient_id=base_patient_id,
                admin_id=admin_id,
                pre_sql=(
                    ("SELECT set_config('dentix.reserved_patient_files', %s, true)", (f",{tenant_id}:60,",)),
                ),
                label="spoof_reserved_guc_no_lock",
            )
        )
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url,
                tenant_id=tenant_id,
                table="patients",
                number=2,
                base_patient_id=base_patient_id,
                admin_id=admin_id,
                pre_sql=(
                    ("SELECT set_config('dentix.number_fence_restore_tenant', %s, true)", (str(tenant_id),)),
                ),
                label="spoof_restore_guc_no_lock",
            )
        )

        # advance_counter_floor does NOT authorize direct inserts; reserve token is single-use.
        async def _verify_token_semantics() -> None:
            engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                async with maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    await advance_counter_floor(db, tenant_id, KIND_PATIENT_FILE, explicit_floor=65)
                    with pytest.raises(Exception) as exc_floor:
                        await db.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid, 'After Advance Only', '01096010900', 65, FALSE, 1, NOW())
                                """
                            ),
                            {"tid": tenant_id},
                        )
                    assert LEGACY_WRITER_FENCE_ERROR_CODE in str(exc_floor.value)
                    await db.rollback()

                async with maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    reserved = await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)
                    assert reserved == 61
                    await db.execute(
                        text(
                            """
                            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                            VALUES (:tid, 'First Token Use', '01096010901', :num, FALSE, 1, NOW())
                            """
                        ),
                        {"tid": tenant_id, "num": reserved},
                    )
                    with pytest.raises(Exception) as exc_reuse:
                        await db.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid, 'Second Token Reuse', '01096010902', :num, FALSE, 1, NOW())
                                """
                            ),
                            {"tid": tenant_id, "num": reserved},
                        )
                    assert LEGACY_WRITER_FENCE_ERROR_CODE in str(exc_reuse.value)
                    await db.rollback()
            finally:
                await engine.dispose()

        asyncio.run(_verify_token_semantics())

        # Confirm zero legacy rows persisted; counters cleanly at 60.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND clinic_file_number IS NOT NULL ORDER BY clinic_file_number",
                    (tenant_id,),
                )
                assert [int(r[0]) for r in cur.fetchall()] == [1, *range(51, 61)]
                cur.execute(
                    "SELECT receipt_number FROM payments WHERE tenant_id = %s AND receipt_number IS NOT NULL ORDER BY receipt_number",
                    (tenant_id,),
                )
                assert [int(r[0]) for r in cur.fetchall()] == [1, *range(51, 61)]
        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 60),
            ("payment_receipt", 60),
        ]
        print("\nT016_ISOLATED_CONCURRENT_EVIDENCE=" + json.dumps(race, sort_keys=True))


def test_t016_preserves_null_legacy_record_edits_unmanaged_fixtures_and_tenant_isolation() -> None:
    tenant_a = 96002
    admin_a = 96020
    tenant_b = 96003
    admin_b = 96030

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_a, admin_a, "t016_a_admin", "Managed Tenant A")
            _seed_tenant_and_admin(conn, tenant_b, admin_b, "t016_b_admin", "Unmanaged Tenant B")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES
                        (96201, %s, 'Numbered A1', '01096020001', 10, FALSE, 1, NOW()),
                        (96202, %s, 'Null Legacy A2', '01096020002', NULL, FALSE, 1, NOW())
                    """,
                    (tenant_a, tenant_a),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (96251, %s, 96201, %s, 100.00, NOW(), 'cash', 10, FALSE)
                    """,
                    (tenant_a, admin_a),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 50, NOW()), (%s, 'payment_receipt', 50, NOW())
                    """,
                    (tenant_a, tenant_a),
                )
            conn.commit()

        # On managed Tenant A: NULL inserts succeed; edits/voids keeping numbers unchanged succeed.
        with psycopg2.connect(cluster.app_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_a),))
                cur.execute(
                    """
                    INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, 'New Null Legacy', '01096020003', NULL, FALSE, 1, NOW())
                    RETURNING id
                    """,
                    (tenant_a,),
                )
                assert cur.fetchone()[0] > 0
                cur.execute(
                    """
                    INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (%s, 96201, %s, 30.00, NOW(), 'cash', NULL, FALSE)
                    RETURNING id
                    """,
                    (tenant_a, admin_a),
                )
                assert cur.fetchone()[0] > 0
                cur.execute(
                    """
                    UPDATE payments
                    SET is_voided = TRUE, void_reason = 'Edit unchanged receipt', notes = 'voided'
                    WHERE id = 96251 AND tenant_id = %s
                    """,
                    (tenant_a,),
                )
                assert cur.rowcount == 1
            conn.commit()

        async def _edit_patients() -> None:
            engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                async with maker(context=RlsContext(tenant_id=tenant_a)) as db:
                    updated_num = await PatientService(db, tenant_a).update_patient(
                        96201,
                        schemas.PatientUpdate(notes="Updated numbered note", version=1),
                        db=db,
                        tenant_id=tenant_a,
                        updater_role="admin",
                    )
                    assert updated_num.clinic_file_number == 10
                    updated_null = await PatientService(db, tenant_a).update_patient(
                        96202,
                        schemas.PatientUpdate(notes="Updated null note", version=1),
                        db=db,
                        tenant_id=tenant_a,
                        updater_role="admin",
                    )
                    assert updated_null.clinic_file_number is None
            finally:
                await engine.dispose()

        asyncio.run(_edit_patients())

        # Issued numbers on managed Tenant A cannot be cleared to NULL.
        _assert_fenced_error(
            _attempt_direct_null_update(
                cluster.app_url, tenant_id=tenant_a, table="patients",
                row_id=96201, set_rls=True, label="tenant_a_null_pat_10",
            )
        )
        _assert_fenced_error(
            _attempt_direct_null_update(
                cluster.app_url, tenant_id=tenant_a, table="payments",
                row_id=96251, set_rls=True, label="tenant_a_null_pay_10",
            )
        )

        # On uninitialized Tenant B (ZERO counter rows): restricted direct legacy writes MUST fail closed.
        assert _read_counters(cluster.owner_url, tenant_b) == []
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_b, table="patients", number=7,
                base_patient_id=0, admin_id=admin_b, label="uninit_b_pat_7",
            )
        )
        with psycopg2.connect(cluster.app_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_b),))
                cur.execute(
                    """
                    INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, 'Tenant B Legacy Null', '01096030001', NULL, FALSE, 1, NOW())
                    RETURNING id
                    """,
                    (tenant_b,),
                )
                b_null_pat_id = int(cur.fetchone()[0])
            conn.commit()
        _assert_fenced_error(
            _attempt_direct_update(
                cluster.app_url, tenant_id=tenant_b, table="patients",
                row_id=b_null_pat_id, new_number=7, label="uninit_b_upd_null_to_7",
            )
        )
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_b, table="payments", number=7,
                base_patient_id=b_null_pat_id, admin_id=admin_b, label="uninit_b_pay_7",
            )
        )

        # Genuine modern reservations on Tenant B issue 1/1 cleanly and stay fenced afterward.
        async def _reserve_on_tenant_b() -> tuple[int, int, int, int]:
            engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                async with maker(context=RlsContext(tenant_id=tenant_b)) as db:
                    pat_b = await PatientService(db, tenant_b).create_patient(
                        schemas.PatientCreate(name="Genuine Tenant B Patient", phone="01096030002"),
                        db=db,
                        tenant_id=tenant_b,
                        creator_role="admin",
                        commit=True,
                    )
                    pay_b = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=int(pat_b.id),
                            expected_clinic_file_number=int(pat_b.clinic_file_number),
                            amount=Decimal("40.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_b,
                        doctor_id=admin_b,
                        commit=True,
                    )
                    return int(pat_b.id), int(pat_b.clinic_file_number), int(pay_b.id), int(pay_b.receipt_number)
            finally:
                await engine.dispose()

        b_pat_id, b_file_num, b_pay_id, b_rcpt_num = asyncio.run(_reserve_on_tenant_b())
        assert b_file_num == 1
        assert b_rcpt_num == 1
        _assert_fenced_error(
            _attempt_direct_null_update(
                cluster.app_url, tenant_id=tenant_b, table="patients",
                row_id=b_pat_id, set_rls=True, label="tenant_b_null_pat_1",
            )
        )
        _assert_fenced_error(
            _attempt_direct_null_update(
                cluster.app_url, tenant_id=tenant_b, table="payments",
                row_id=b_pay_id, set_rls=True, label="tenant_b_null_pay_1",
            )
        )
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_b, table="patients", number=2,
                base_patient_id=b_pat_id, admin_id=admin_b, label="managed_b_pat_2",
            )
        )
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_b, table="payments", number=2,
                base_patient_id=b_pat_id, admin_id=admin_b, label="managed_b_pay_2",
            )
        )

        # Tenant isolation: Tenant A session cannot see Tenant B rows/counters or reserve for Tenant B.
        with psycopg2.connect(cluster.app_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL rls.tenant_id = %s", (str(tenant_a),))
                cur.execute("SELECT COUNT(*) FROM patients WHERE tenant_id = %s", (tenant_b,))
                assert cur.fetchone()[0] == 0
                cur.execute("SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tenant_b,))
                assert cur.fetchone()[0] == 0
                cur.execute("SELECT COUNT(*) FROM tenant_number_counters WHERE tenant_id = %s", (tenant_b,))
                assert cur.fetchone()[0] == 0

        async def _cross_tenant_token_rejected() -> None:
            engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                async with maker(context=RlsContext(tenant_id=tenant_a)) as db:
                    num_a = await reserve_next_number(db, tenant_a, KIND_PATIENT_FILE)
                    assert num_a == 51
                    with pytest.raises(Exception):
                        await db.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid_b, 'Cross Tenant', '01096030999', :num, FALSE, 1, NOW())
                                """
                            ),
                            {"tid_b": tenant_b, "num": num_a},
                        )
                    await db.rollback()
            finally:
                await engine.dispose()

        asyncio.run(_cross_tenant_token_rejected())


def test_t016_historical_archive_restore_succeeds_and_leaves_no_permanent_exception() -> None:
    tenant_id = 96004
    admin_id = 96040

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        head_rev = _read_alembic_version(cluster.owner_url)
        assert head_rev == HEAD_REV

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "t016_restore_admin", "T016 Restore Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES
                        (96401, %s, 'Archived 350', '01096040350', 350, FALSE, 1, NOW()),
                        (96402, %s, 'Archived Null', '01096040000', NULL, FALSE, 1, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                    VALUES (96451, %s, 96401, %s, 100.00, %s, 'cash', 350, FALSE)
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

        async def _export() -> bytes:
            class _SysSession(AsyncSession):
                @asynccontextmanager
                async def bypass_rls(self):
                    yield self

            sys_engine = create_async_engine(_async_url(cluster.system_url), connect_args={"ssl": False})
            sys_maker = async_sessionmaker(sys_engine, class_=_SysSession, expire_on_commit=False)
            try:
                async with sys_maker() as db:
                    exported = await export_clinic_archive_data(db, tenant_id, validate_restore=True)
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
                await sys_engine.dispose()

        archive_bytes = asyncio.run(_export())

        # Advance counters to 500 before restoring 350 archive.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE tenant_number_counters
                    SET last_issued = 500, updated_at = NOW()
                    WHERE tenant_id = %s
                    """,
                    (tenant_id,),
                )
            conn.commit()

        async def _restore_with_restricted_roles() -> None:
            app_engine = create_async_engine(
                _async_url(cluster.app_url), pool_size=1, max_overflow=0, connect_args={"ssl": False}
            )
            sys_engine = create_async_engine(
                _async_url(cluster.system_url), pool_size=1, max_overflow=0, connect_args={"ssl": False}
            )
            sys_maker = async_sessionmaker(sys_engine, class_=AsyncSession, expire_on_commit=False)

            class _RestrictedAppSession(CustomAsyncRlsSession):
                @asynccontextmanager
                async def bypass_rls(self):
                    async with sys_maker() as sdb:
                        yield sdb

            app_maker = async_sessionmaker(app_engine, class_=_RestrictedAppSession, expire_on_commit=False)
            try:
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    op, conf, _hdr, _counts, _meta = await create_restore_preview(
                        db,
                        tenant_id=tenant_id,
                        actor_id=admin_id,
                        archive=archive_bytes,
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
                        archive_digest=hashlib.sha256(archive_bytes).hexdigest(),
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

                # Immediately reuse the SINGLE pooled system connection: restore exception MUST be gone.
                async with sys_maker() as sdb:
                    for sql_stmt, params in (
                        (
                            "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                            "VALUES (:tid, 'Post Restore Sys Legacy 351', '01096040351', 351, FALSE, 1, NOW())",
                            {"tid": tenant_id},
                        ),
                        (
                            "INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at) "
                            "VALUES (:tid, 'Post Restore Sys Legacy 501', '01096040501', 501, FALSE, 1, NOW())",
                            {"tid": tenant_id},
                        ),
                    ):
                        with pytest.raises(Exception) as exc:
                            await sdb.execute(text(sql_stmt), params)
                        assert LEGACY_WRITER_FENCE_ERROR_CODE in str(exc.value)
                        await sdb.rollback()

                # Immediately reuse the SINGLE pooled app connection: authorized issuance produces 501/501.
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    restored_pat = (
                        await db.execute(
                            text(
                                "SELECT id FROM patients WHERE tenant_id = :tid AND clinic_file_number = 350"
                            ),
                            {"tid": tenant_id},
                        )
                    ).scalar_one()
                    next_pat = await PatientService(db, tenant_id).create_patient(
                        schemas.PatientCreate(name="Post Restore Auth", phone="01096040501"),
                        db=db,
                        tenant_id=tenant_id,
                        creator_role="admin",
                        commit=True,
                    )
                    next_pay = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=int(restored_pat),
                            expected_clinic_file_number=350,
                            amount=Decimal("125.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_id,
                        doctor_id=admin_id,
                        commit=True,
                    )
                    assert int(next_pat.clinic_file_number) == 501
                    assert int(next_pay.receipt_number) == 501
            finally:
                await app_engine.dispose()
                await sys_engine.dispose()

        asyncio.run(_restore_with_restricted_roles())

        # Direct fresh app & system connections are also immediately fenced.
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 350",
                    (tenant_id,),
                )
                restored_pid = int(cur.fetchone()[0])
                cur.execute(
                    "SELECT COUNT(*) FROM patients WHERE tenant_id = %s AND clinic_file_number IS NULL",
                    (tenant_id,),
                )
                assert cur.fetchone()[0] == 1
                cur.execute(
                    "SELECT COUNT(*) FROM payments WHERE tenant_id = %s AND receipt_number = 350",
                    (tenant_id,),
                )
                assert cur.fetchone()[0] == 1

        for url, set_rls, prefix in (
            (cluster.app_url, True, "app"),
            (cluster.system_url, False, "sys"),
        ):
            for tbl, num in (("patients", 351), ("patients", 502), ("payments", 351), ("payments", 502)):
                _assert_fenced_error(
                    _attempt_direct_insert(
                        url,
                        tenant_id=tenant_id,
                        table=tbl,
                        number=num,
                        base_patient_id=restored_pid,
                        admin_id=admin_id,
                        set_rls=set_rls,
                        label=f"post_restore_{prefix}_{tbl}_{num}",
                    )
                )

        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 501),
            ("payment_receipt", 501),
        ]

        # Fresh target tenant with NO counter rows: restore path succeeds explicitly via
        # GATE_NAMESPACE + dentix.number_fence_restore_tenant and leaves no permanent exception.
        fresh_tid = 96008
        fresh_admin = 96080
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, fresh_tid, fresh_admin, "t016_fresh_restore", "T016 Fresh Restore")
        assert _read_counters(cluster.owner_url, fresh_tid) == []

        async def _restore_into_fresh_tenant() -> None:
            sys_engine = create_async_engine(
                _async_url(cluster.system_url), pool_size=1, max_overflow=0, connect_args={"ssl": False}
            )
            sys_maker = async_sessionmaker(sys_engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with sys_maker() as sdb:
                    await sdb.execute(
                        text("SELECT pg_advisory_xact_lock(:ns, :tid)"),
                        {"ns": GATE_NAMESPACE, "tid": fresh_tid},
                    )
                    await sdb.execute(
                        text("SELECT set_config('dentix.number_fence_restore_tenant', :tid, true)"),
                        {"tid": str(fresh_tid)},
                    )
                    f_pat_id = (
                        await sdb.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid, 'Fresh Restored 350', '01096080350', 350, FALSE, 1, NOW())
                                RETURNING id
                                """
                            ),
                            {"tid": fresh_tid},
                        )
                    ).scalar_one()
                    await sdb.execute(
                        text(
                            """
                            INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                            VALUES (:tid, :pid, :uid, 50.00, NOW(), 'cash', 350, FALSE)
                            """
                        ),
                        {"tid": fresh_tid, "pid": int(f_pat_id), "uid": fresh_admin},
                    )
                    await sdb.execute(
                        text("SELECT set_config('dentix.number_fence_restore_tenant', '', true)")
                    )
                    await advance_counter_floor(sdb, fresh_tid, KIND_PATIENT_FILE, archived_floor=350)
                    await advance_counter_floor(sdb, fresh_tid, KIND_PAYMENT_RECEIPT, archived_floor=350)
                    await sdb.commit()

                async with sys_maker() as sdb:
                    with pytest.raises(Exception) as exc:
                        await sdb.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid, 'Post Fresh Sys Legacy 351', '01096080351', 351, FALSE, 1, NOW())
                                """
                            ),
                            {"tid": fresh_tid},
                        )
                    assert LEGACY_WRITER_FENCE_ERROR_CODE in str(exc.value)
                    await sdb.rollback()
            finally:
                await sys_engine.dispose()

        asyncio.run(_restore_into_fresh_tenant())
        assert _read_counters(cluster.owner_url, fresh_tid) == [
            ("patient_file", 350),
            ("payment_receipt", 350),
        ]


def test_t016_real_alembic_downgrade_reupgrade_and_drift_check() -> None:
    tenant_id = 96005
    admin_id = 96050
    base_patient_id = 96501

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        assert _read_alembic_version(cluster.owner_url) == HEAD_REV

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "t016_mig_admin", "T016 Migration Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, %s, 'Mig Baseline', '01096050001', 1, FALSE, 1, NOW())
                    """,
                    (base_patient_id, tenant_id),
                )
                cur.execute(
                    """
                    INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                    VALUES (%s, 'patient_file', 500, NOW()), (%s, 'payment_receipt', 500, NOW())
                    """,
                    (tenant_id, tenant_id),
                )
            conn.commit()

        procs_up, triggers_up = _read_fence_objects(cluster.owner_url)
        assert procs_up == set(FENCE_FUNCTIONS)
        assert triggers_up == set(FENCE_TRIGGERS)
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_id, table="patients", number=2,
                base_patient_id=base_patient_id, admin_id=admin_id, label="pre_down_2",
            )
        )

        # Downgrade to 20261228a001: only fence objects dropped; counters and RLS preserved.
        _run_alembic(cluster.owner_url, "downgrade", PREV_REV)
        assert _read_alembic_version(cluster.owner_url) == PREV_REV
        procs_down, triggers_down = _read_fence_objects(cluster.owner_url)
        assert procs_down == set()
        assert triggers_down == set()
        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 500),
            ("payment_receipt", 500),
        ]
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT relrowsecurity, relforcerowsecurity
                    FROM pg_class
                    WHERE oid = 'public.tenant_number_counters'::regclass
                    """
                )
                assert cur.fetchone() == (True, True)

        # Re-upgrade back to head: fence objects restored, counters preserved, drift clean.
        _run_alembic(cluster.owner_url, "upgrade", "head")
        assert _read_alembic_version(cluster.owner_url) == HEAD_REV
        procs_reup, triggers_reup = _read_fence_objects(cluster.owner_url)
        assert procs_reup == set(FENCE_FUNCTIONS)
        assert triggers_reup == set(FENCE_TRIGGERS)
        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 500),
            ("payment_receipt", 500),
        ]

        drift = _run_drift_check(cluster.owner_url)
        assert drift.returncode == 0, f"Drift check failed:\n{drift.stdout}\n{drift.stderr}"

        # Legacy writers fenced both below (2) and above (550) counter floor.
        for tbl, num in (("patients", 2), ("patients", 550), ("payments", 2), ("payments", 550)):
            _assert_fenced_error(
                _attempt_direct_insert(
                    cluster.app_url, tenant_id=tenant_id, table=tbl, number=num,
                    base_patient_id=base_patient_id, admin_id=admin_id, label=f"reup_{tbl}_{num}",
                )
            )

        # Authorized restricted app issuance yields 501 and 501.
        async def _issue_after_reup() -> tuple[int, int]:
            engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                async with maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    pat = await PatientService(db, tenant_id).create_patient(
                        schemas.PatientCreate(name="After Reup Patient", phone="01096050501"),
                        db=db,
                        tenant_id=tenant_id,
                        creator_role="admin",
                        commit=True,
                    )
                    pay = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=base_patient_id,
                            expected_clinic_file_number=1,
                            amount=Decimal("75.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_id,
                        doctor_id=admin_id,
                        commit=True,
                    )
                    return int(pat.clinic_file_number), int(pay.receipt_number)
            finally:
                await engine.dispose()

        assert asyncio.run(_issue_after_reup()) == (501, 501)
        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 501),
            ("payment_receipt", 501),
        ]


def test_t016_first_issuance_mvcc_race_and_uninitialized_tenant_fenced_for_files_and_receipts() -> None:
    """Finding 2: uninitialized tenants and uncommitted first-issuance rows are fenced for BOTH files and receipts."""
    tenant_id = 96006
    admin_id = 96060
    null_patient_id = 96601

    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_tenant_and_admin(conn, tenant_id, admin_id, "t016_race_admin", "T016 First Issue Clinic")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                    VALUES (%s, %s, 'Null Baseline Patient', '01096060001', NULL, FALSE, 1, NOW())
                    """,
                    (null_patient_id, tenant_id),
                )
            conn.commit()

        assert _read_counters(cluster.owner_url, tenant_id) == []

        # Absent counter rows: restricted app legacy writes fail closed immediately.
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_id, table="patients", number=1,
                base_patient_id=null_patient_id, admin_id=admin_id,
                label="uninit_app_patient_1",
            )
        )
        _assert_fenced_error(
            _attempt_direct_insert(
                cluster.app_url, tenant_id=tenant_id, table="payments", number=1,
                base_patient_id=null_patient_id, admin_id=admin_id,
                label="uninit_app_receipt_1",
            )
        )

        async def _run_first_issuance_races() -> None:
            app_engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            app_maker = async_sessionmaker(app_engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            try:
                # 1) Patient file uncommitted first-issuance MVCC race.
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    reserved_file = await reserve_next_number(db, tenant_id, KIND_PATIENT_FILE)
                    assert reserved_file == 1
                    app_race = await asyncio.to_thread(
                        _attempt_direct_insert,
                        cluster.app_url,
                        tenant_id=tenant_id,
                        table="patients",
                        number=1,
                        base_patient_id=null_patient_id,
                        admin_id=admin_id,
                        set_rls=True,
                        label="mvcc_race_app_patient_1",
                    )
                    sys_race = await asyncio.to_thread(
                        _attempt_direct_insert,
                        cluster.system_url,
                        tenant_id=tenant_id,
                        table="patients",
                        number=1,
                        base_patient_id=null_patient_id,
                        admin_id=admin_id,
                        set_rls=False,
                        label="mvcc_race_sys_patient_1",
                    )
                    _assert_fenced_error(app_race)
                    _assert_fenced_error(sys_race)

                    await db.execute(
                        text(
                            """
                            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                            VALUES (:tid, 'Modern First Patient', '01096060101', :num, FALSE, 1, NOW())
                            """
                        ),
                        {"tid": tenant_id, "num": reserved_file},
                    )
                    await db.commit()

                # 2) Payment receipt uncommitted first-issuance MVCC race (receipt counter still absent).
                assert _read_counters(cluster.owner_url, tenant_id) == [("patient_file", 1)]
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    reserved_rcpt = await reserve_next_number(db, tenant_id, KIND_PAYMENT_RECEIPT)
                    assert reserved_rcpt == 1
                    app_race = await asyncio.to_thread(
                        _attempt_direct_insert,
                        cluster.app_url,
                        tenant_id=tenant_id,
                        table="payments",
                        number=1,
                        base_patient_id=null_patient_id,
                        admin_id=admin_id,
                        set_rls=True,
                        label="mvcc_race_app_receipt_1",
                    )
                    sys_race = await asyncio.to_thread(
                        _attempt_direct_insert,
                        cluster.system_url,
                        tenant_id=tenant_id,
                        table="payments",
                        number=1,
                        base_patient_id=null_patient_id,
                        admin_id=admin_id,
                        set_rls=False,
                        label="mvcc_race_sys_receipt_1",
                    )
                    _assert_fenced_error(app_race)
                    _assert_fenced_error(sys_race)

                    await db.execute(
                        text(
                            """
                            INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                            VALUES (:tid, :pid, :uid, 55.00, NOW(), 'cash', :num, FALSE)
                            """
                        ),
                        {"tid": tenant_id, "pid": null_patient_id, "uid": admin_id, "num": reserved_rcpt},
                    )
                    await db.commit()
            finally:
                await app_engine.dispose()

        asyncio.run(_run_first_issuance_races())

        assert _read_counters(cluster.owner_url, tenant_id) == [
            ("patient_file", 1),
            ("payment_receipt", 1),
        ]
        with psycopg2.connect(cluster.owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND clinic_file_number IS NOT NULL ORDER BY clinic_file_number",
                    (tenant_id,),
                )
                assert [int(r[0]) for r in cur.fetchall()] == [1]
                cur.execute(
                    "SELECT receipt_number FROM payments WHERE tenant_id = %s AND receipt_number IS NOT NULL ORDER BY receipt_number",
                    (tenant_id,),
                )
                assert [int(r[0]) for r in cur.fetchall()] == [1]


def test_t016_concurrent_writer_and_restore_no_deadlock_both_interleavings() -> None:
    """Finding 3: deterministic GATE_NAMESPACE -> PFNC/PRNC ordering prevents deadlock in both interleavings."""
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()

        # Interleaving 1: Writer-first (patient_file and payment_receipt).
        async def _writer_first(tenant_id: int, admin_id: int, kind: str) -> None:
            with psycopg2.connect(cluster.owner_url) as conn:
                _seed_tenant_and_admin(
                    conn, tenant_id, admin_id, f"wf_{kind}_{tenant_id}", f"WF {kind}"
                )
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                        VALUES (%s, %s, 'Baseline Pat', '01096070001', 1, FALSE, 1, NOW())
                        """,
                        (tenant_id * 10 + 1, tenant_id),
                    )
                    cur.execute(
                        """
                        INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                        VALUES (%s, 'patient_file', 10, NOW()), (%s, 'payment_receipt', 10, NOW())
                        """,
                        (tenant_id, tenant_id),
                    )
                conn.commit()
            base_pid = tenant_id * 10 + 1

            app_engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            sys_engine = create_async_engine(_async_url(cluster.system_url), connect_args={"ssl": False})
            app_maker = async_sessionmaker(app_engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            sys_maker = async_sessionmaker(sys_engine, class_=AsyncSession, expire_on_commit=False)
            writer_ready = asyncio.Event()
            lock_ns = _LOCK_NS_FILE if kind == KIND_PATIENT_FILE else _LOCK_NS_RECEIPT
            observed_waiter: list[tuple[int, str]] = []

            async def _writer() -> dict[str, object]:
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    num = await reserve_next_number(db, tenant_id, kind)
                    writer_ready.set()
                    waiter = await asyncio.to_thread(
                        _wait_for_advisory_waiter,
                        cluster.owner_url,
                        tenant_id=tenant_id,
                        expected_classids=(GATE_NAMESPACE, lock_ns),
                        timeout=10.0,
                    )
                    observed_waiter.append(waiter)
                    if kind == KIND_PATIENT_FILE:
                        await db.execute(
                            text(
                                """
                                INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                                VALUES (:tid, 'Writer First Pat', '01096070002', :num, FALSE, 1, NOW())
                                """
                            ),
                            {"tid": tenant_id, "num": num},
                        )
                    else:
                        await db.execute(
                            text(
                                """
                                INSERT INTO payments (tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number, is_voided)
                                VALUES (:tid, :pid, :uid, 20.00, NOW(), 'cash', :num, FALSE)
                                """
                            ),
                            {"tid": tenant_id, "pid": base_pid, "uid": admin_id, "num": num},
                        )
                    await db.commit()
                    return {"status": "committed", "number": int(num)}

            async def _restore() -> dict[str, object]:
                await writer_ready.wait()
                async with sys_maker() as sdb:
                    await sdb.execute(
                        text("SELECT pg_advisory_xact_lock(:ns, :tid)"),
                        {"ns": GATE_NAMESPACE, "tid": tenant_id},
                    )
                    await advance_counter_floor(sdb, tenant_id, KIND_PATIENT_FILE, archived_floor=10)
                    await advance_counter_floor(sdb, tenant_id, KIND_PAYMENT_RECEIPT, archived_floor=10)
                    await sdb.commit()
                    return {"status": "committed"}

            try:
                w_res, r_res = await asyncio.gather(_writer(), _restore())
            finally:
                await app_engine.dispose()
                await sys_engine.dispose()

            assert w_res["status"] == "committed"
            assert r_res["status"] == "committed"
            assert observed_waiter == [(GATE_NAMESPACE, "ExclusiveLock")], (
                f"Expected restore to wait on GATE_NAMESPACE before {kind} lock, got {observed_waiter}"
            )
            assert int(w_res["number"]) == 11
            counters = dict(_read_counters(cluster.owner_url, tenant_id))
            assert counters[kind] == 11

        # Interleaving 2: Restore-first (PatientService.create_patient and crud_billing.create_payment).
        async def _restore_first(tenant_id: int, admin_id: int, kind: str) -> None:
            with psycopg2.connect(cluster.owner_url) as conn:
                _seed_tenant_and_admin(
                    conn, tenant_id, admin_id, f"rf_{kind}_{tenant_id}", f"RF {kind}"
                )
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO patients (id, tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
                        VALUES (%s, %s, 'Baseline Pat', '01096070011', 1, FALSE, 1, NOW())
                        """,
                        (tenant_id * 10 + 1, tenant_id),
                    )
                    cur.execute(
                        """
                        INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
                        VALUES (%s, 'patient_file', 10, NOW()), (%s, 'payment_receipt', 10, NOW())
                        """,
                        (tenant_id, tenant_id),
                    )
                conn.commit()
            base_pid = tenant_id * 10 + 1

            app_engine = create_async_engine(_async_url(cluster.app_url), connect_args={"ssl": False})
            sys_engine = create_async_engine(_async_url(cluster.system_url), connect_args={"ssl": False})
            app_maker = async_sessionmaker(app_engine, class_=CustomAsyncRlsSession, expire_on_commit=False)
            sys_maker = async_sessionmaker(sys_engine, class_=AsyncSession, expire_on_commit=False)
            restore_ready = asyncio.Event()
            lock_ns = _LOCK_NS_FILE if kind == KIND_PATIENT_FILE else _LOCK_NS_RECEIPT
            observed_waiter: list[tuple[int, str]] = []
            observed_counter_locks_while_waiting: list[tuple[int, str]] = []

            async def _restore() -> dict[str, object]:
                async with sys_maker() as sdb:
                    await sdb.execute(
                        text("SELECT pg_advisory_xact_lock(:ns, :tid)"),
                        {"ns": GATE_NAMESPACE, "tid": tenant_id},
                    )
                    restore_ready.set()
                    waiter = await asyncio.to_thread(
                        _wait_for_advisory_waiter,
                        cluster.owner_url,
                        tenant_id=tenant_id,
                        expected_classids=(GATE_NAMESPACE, lock_ns),
                        timeout=10.0,
                    )
                    observed_waiter.append(waiter)
                    observed_counter_locks_while_waiting.extend(
                        await asyncio.to_thread(
                            _read_granted_advisory_locks,
                            cluster.owner_url,
                            tenant_id=tenant_id,
                            classids=(lock_ns,),
                        )
                    )
                    await advance_counter_floor(sdb, tenant_id, KIND_PATIENT_FILE, archived_floor=100)
                    await advance_counter_floor(sdb, tenant_id, KIND_PAYMENT_RECEIPT, archived_floor=100)
                    await sdb.commit()
                    return {"status": "committed"}

            async def _writer() -> dict[str, object]:
                await restore_ready.wait()
                async with app_maker(context=RlsContext(tenant_id=tenant_id)) as db:
                    if kind == KIND_PATIENT_FILE:
                        pat = await PatientService(db, tenant_id).create_patient(
                            schemas.PatientCreate(name="Restore First Pat", phone="01096070012"),
                            db=db,
                            tenant_id=tenant_id,
                            creator_role="admin",
                            commit=True,
                        )
                        return {"status": "committed", "number": int(pat.clinic_file_number)}
                    pay = await crud_billing.create_payment(
                        db,
                        schemas.PaymentCreate(
                            patient_id=base_pid,
                            expected_clinic_file_number=1,
                            amount=Decimal("30.00"),
                            payment_method="cash",
                            date=datetime(2026, 6, 15, 12, 0),
                        ),
                        tenant_id=tenant_id,
                        doctor_id=admin_id,
                        commit=True,
                    )
                    return {"status": "committed", "number": int(pay.receipt_number)}

            try:
                r_res, w_res = await asyncio.gather(_restore(), _writer())
            finally:
                await app_engine.dispose()
                await sys_engine.dispose()

            assert r_res["status"] == "committed"
            assert w_res["status"] == "committed"
            assert observed_waiter == [(GATE_NAMESPACE, "ShareLock")], (
                f"Expected writer to wait on GATE_NAMESPACE ShareLock, got {observed_waiter}"
            )
            assert observed_counter_locks_while_waiting == [], (
                f"Writer must not hold {kind} lock while waiting on GATE_NAMESPACE: "
                f"{observed_counter_locks_while_waiting}"
            )
            assert int(w_res["number"]) == 101
            counters = dict(_read_counters(cluster.owner_url, tenant_id))
            assert counters[kind] == 101

        asyncio.run(_writer_first(96071, 96710, KIND_PATIENT_FILE))
        asyncio.run(_writer_first(96072, 96720, KIND_PAYMENT_RECEIPT))
        asyncio.run(_restore_first(96073, 96730, KIND_PATIENT_FILE))
        asyncio.run(_restore_first(96074, 96740, KIND_PAYMENT_RECEIPT))


def test_t016_preflight_parity_and_missing_guard_fails_closed_without_silent_repair() -> None:
    """Finding 4: preflight and migration stay identical; missing/disabled guards fail closed without silent repair."""
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        assert _read_alembic_version(cluster.owner_url) == HEAD_REV

        preflight_defs = _read_fence_definitions(cluster.owner_url)
        assert set(preflight_defs["functions"].keys()) == set(FENCE_FUNCTIONS)
        assert set(preflight_defs["triggers"].keys()) == {
            "patients.trg_patients_fence_legacy_file_number",
            "payments.trg_payments_fence_legacy_receipt_number",
        }

        _run_alembic(cluster.owner_url, "downgrade", PREV_REV)
        _run_alembic(cluster.owner_url, "upgrade", "head")
        migration_defs = _read_fence_definitions(cluster.owner_url)
        assert migration_defs == preflight_defs

        env_keys = ("DATABASE_URL", "MIGRATION_DATABASE_URL", "OWNER_DATABASE_URL", "SYSTEM_DATABASE_URL")
        old_env = {k: os.environ.get(k) for k in env_keys}
        try:
            os.environ["DATABASE_URL"] = cluster.owner_url
            os.environ.pop("MIGRATION_DATABASE_URL", None)
            os.environ.pop("OWNER_DATABASE_URL", None)
            os.environ.pop("SYSTEM_DATABASE_URL", None)

            # Case 1: Missing trigger on existing head-stamped DB must fail closed (no silent repair).
            with psycopg2.connect(cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("DROP TRIGGER IF EXISTS trg_patients_fence_legacy_file_number ON patients")
                conn.commit()

            assert preflight.run_alembic_upgrade() is False
            _, triggers_after_upgrade = _read_fence_objects(cluster.owner_url)
            assert ("patients", "trg_patients_fence_legacy_file_number") not in triggers_after_upgrade

            assert preflight.run_migration_health_check() is False
            _, triggers_after_health = _read_fence_objects(cluster.owner_url)
            assert ("patients", "trg_patients_fence_legacy_file_number") not in triggers_after_health

            sub = subprocess.run(
                [_venv_python(), "-m", "backend.scripts.preflight_migrations"],
                cwd=PROJECT_ROOT,
                env=_scrubbed_env(database_url=cluster.owner_url),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )
            assert sub.returncode != 0
            _, triggers_after_cli = _read_fence_objects(cluster.owner_url)
            assert ("patients", "trg_patients_fence_legacy_file_number") not in triggers_after_cli

            # Case 2: Disabled trigger on existing head-stamped DB must fail closed (no silent repair).
            _run_alembic(cluster.owner_url, "downgrade", PREV_REV)
            _run_alembic(cluster.owner_url, "upgrade", "head")
            with psycopg2.connect(cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "ALTER TABLE payments DISABLE TRIGGER trg_payments_fence_legacy_receipt_number"
                    )
                conn.commit()

            assert preflight.run_alembic_upgrade() is False
            assert preflight.run_migration_health_check() is False
            with psycopg2.connect(cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT t.tgenabled
                        FROM pg_trigger t
                        JOIN pg_class c ON c.oid = t.tgrelid
                        WHERE c.relname = 'payments'
                          AND t.tgname = 'trg_payments_fence_legacy_receipt_number'
                        """
                    )
                    assert str(cur.fetchone()[0]) == "D"
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
