"""Real isolated PostgreSQL 15 acceptance tests for Phase 0 (PR-00 / T-001, T-002)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import psycopg2
import pytest

from backend.core.disposable_target_guard import (
    assert_no_pii_in_payload,
    install_disposable_sentinel,
    install_shared_target_sentinel,
    verify_disposable_postgres_target,
)
from backend.core.target_guard import UnsafeTargetError
from scripts.ops.audit_release_readiness_aggregates import run_aggregate_audits
from scripts.ops.synthetic_pg_harness import (
    APP_PASS,
    OWNER_PASS,
    SYSTEM_PASS,
    DisposablePostgresCluster,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
AUDIT_SCRIPT = PROJECT_ROOT / "scripts" / "ops" / "audit_release_readiness_aggregates.py"


@pytest.fixture(scope="module")
def migrated_pg15_cluster():
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        cluster.verify_system_role()
        yield cluster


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


def test_t001_disposable_target_sentinel_and_pii_free_logs(migrated_pg15_cluster):
    cluster = migrated_pg15_cluster
    pii_tokens = [
        "PII_SENTINEL_PATIENT_ALPHA",
        "01099887766",
        "alpha.pii@example.invalid",
        "Severe Penicillin Allergy",
        OWNER_PASS,
        APP_PASS,
        SYSTEM_PASS,
    ]

    info = verify_disposable_postgres_target(cluster.owner_url, expected_sha=cluster.pinned_sha)
    assert 150000 <= info["pg_version_num"] < 160000
    assert info["cluster_name"].startswith("dentix_synth_")
    assert info["pinned_sha"] == cluster.pinned_sha

    with psycopg2.connect(cluster.owner_url) as conn:
        _seed_tenant(conn, 91001, "Synthetic PR00 Tenant T001")
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO patients (
                    id, tenant_id, name, phone, email, medical_history,
                    clinic_file_number, is_deleted, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE, NOW())
                ON CONFLICT (id) DO NOTHING
                """,
                (
                    1001,
                    91001,
                    "PII_SENTINEL_PATIENT_ALPHA",
                    "01099887766",
                    "alpha.pii@example.invalid",
                    "Severe Penicillin Allergy",
                    1001,
                ),
            )
        conn.commit()

    # Run aggregate audit via CLI subprocess and verify exit 0 + zero PII/credential leaks.
    proc = subprocess.run(
        [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--database-url",
            cluster.owner_url,
            "--expected-sha",
            cluster.pinned_sha,
            "--pg-bin-dir",
            str(cluster.pg_bin_dir),
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert_no_pii_in_payload(proc.stdout + "\n" + proc.stderr, forbidden_tokens=pii_tokens)
    payload = json.loads(proc.stdout)
    assert payload["read_only"] is True
    assert payload["aggregate_only"] is True
    assert payload["target"]["disposable_sentinel_verified"] is True
    assert payload["recovery_capacity"]["matches_expected_head"] is True
    assert payload["recovery_capacity"]["toolchain_major_match"] is True

    # Negative Control 1: Shared-target sentinel must be rejected even on synth name/cluster.
    shared_url = cluster.create_auxiliary_db("dentix_synth_shared01")
    with psycopg2.connect(shared_url) as s_conn:
        install_shared_target_sentinel(s_conn, label="shared_target")
    with pytest.raises(UnsafeTargetError, match="Shared-target sentinel"):
        verify_disposable_postgres_target(shared_url)
    bad_proc = subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT), "--database-url", shared_url],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_proc.returncode == 2
    assert "unsafe_target" in bad_proc.stderr

    # Negative Control 2: Unmarked database without disposable sentinel must be rejected.
    unmarked_url = cluster.create_auxiliary_db("dentix_synth_unmarked1")
    with pytest.raises(UnsafeTargetError, match="Missing required disposable sentinel"):
        verify_disposable_postgres_target(unmarked_url)


def test_t002_id_file_collision_without_payments_flagged_only(migrated_pg15_cluster):
    cluster = migrated_pg15_cluster
    tenant_id = 91002

    with psycopg2.connect(cluster.owner_url) as conn:
        _seed_tenant(conn, tenant_id, "Synthetic PR00 Tenant T002")
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                VALUES
                    (200, %s, 'Synth Patient A', 198, FALSE, NOW()),
                    (202, %s, 'Synth Patient B', 200, FALSE, NOW())
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id, tenant_id),
            )
            cur.execute("DELETE FROM payments WHERE patient_id IN (200, 202)")
        conn.commit()

    report = run_aggregate_audits(
        cluster.owner_url,
        require_disposable_sentinel=True,
        expected_sha=cluster.pinned_sha,
        pg_bin_dir=str(cluster.pg_bin_dir),
    )
    overlaps = report["overlaps"]
    assert overlaps["possible_id_file_collision_pairs"] == 1
    assert overlaps["collision_pairs_without_payments"] == 1
    assert overlaps["collision_pairs_with_payments"] == 0
    assert overlaps["disposition"] == "flag_only"
    assert overlaps["auto_correction_applied"] is False

    # Committed-state check from an independent connection: zero auto-correction.
    with psycopg2.connect(cluster.owner_url) as check_conn:
        with check_conn.cursor() as cur:
            cur.execute(
                "SELECT id, clinic_file_number FROM patients WHERE id IN (200, 202) ORDER BY id"
            )
            assert cur.fetchall() == [(200, 198), (202, 200)]

    # Negative control: resolving collision clears counter to zero.
    with psycopg2.connect(cluster.owner_url) as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE patients SET clinic_file_number = 202 WHERE id = 202")
        conn.commit()

    cleared = run_aggregate_audits(
        cluster.owner_url,
        require_disposable_sentinel=True,
        expected_sha=cluster.pinned_sha,
        pg_bin_dir=str(cluster.pg_bin_dir),
    )
    assert cleared["overlaps"]["possible_id_file_collision_pairs"] == 0
    assert cleared["overlaps"]["collision_pairs_without_payments"] == 0


def test_gaps_stock_and_fk_metadata_aggregates(migrated_pg15_cluster):
    """Part A verifies current PR-14 constraints reject invalid stock/sessions on HEAD;
    Part B runs the aggregate audit against an explicitly labeled isolated simulated
    pre-PR14 fixture database (without rewriting ``alembic_version``, because Dentix's
    root Alembic revision ``ceb1e9e1108c`` is a no-op assuming pre-existing tables).
    Never weakens or drops any production constraint on HEAD.
    """
    cluster = migrated_pg15_cluster
    tenant_id = 91003

    # --- Part A: Current HEAD schema & constraint proof ---
    with psycopg2.connect(cluster.owner_url) as conn:
        _seed_tenant(conn, tenant_id, "Synthetic PR00 Tenant Audit")
        with conn.cursor() as cur:
            # Soft-deleted patient holding a higher clinic_file_number than active max.
            cur.execute(
                """
                INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                VALUES
                    (301, %s, 'Active Low', 10, FALSE, NOW()),
                    (302, %s, 'Deleted High', 50, TRUE, NOW())
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id, tenant_id),
            )
            # Rows in tables omitted from ARCHIVE_COLUMNS.
            cur.execute(
                """
                INSERT INTO patient_account_adjustments (
                    tenant_id, patient_id, adjustment_type, amount, date
                )
                VALUES (%s, 301, 'general_discount', %s, %s)
                """,
                (tenant_id, Decimal("50.00"), datetime.now(timezone.utc).replace(tzinfo=None)),
            )
            cur.execute(
                """
                INSERT INTO medical_alert_confirmations (
                    tenant_id, patient_id, alert_key, procedure_ref
                )
                VALUES (%s, 301, 'drug_allergy', 'proc-synth-1')
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO warehouses (id, tenant_id, name, type)
                VALUES (9101, %s, 'Main Synth WH', 'MAIN')
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO materials (id, tenant_id, name, type, base_unit, packaging_ratio)
                VALUES (9102, %s, 'Synth Composite', 'DIVISIBLE', 'g', 1.0)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO batches (id, material_id, tenant_id, batch_number, expiry_date, cost_per_unit)
                VALUES (9103, 9102, %s, 'B-SYNTH-1', DATE '2028-01-01', 10.0)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
        conn.commit()

        # Prove current production constraint rejects negative stock quantity.
        with conn.cursor() as cur:
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    """
                    INSERT INTO stock_items (id, warehouse_id, batch_id, tenant_id, quantity)
                    VALUES (9104, 9101, 9103, %s, -2.5)
                    """,
                    (tenant_id,),
                )
        conn.rollback()

        # Insert valid positive stock + one ACTIVE session, then prove duplicate ACTIVE is rejected.
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO stock_items (id, warehouse_id, batch_id, tenant_id, quantity)
                VALUES (9104, 9101, 9103, %s, 10.0)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO material_sessions (tenant_id, stock_item_id, status, remaining_est)
                VALUES (%s, 9104, 'ACTIVE', 0.5)
                """,
                (tenant_id,),
            )
        conn.commit()

        with conn.cursor() as cur:
            with pytest.raises(psycopg2.errors.UniqueViolation):
                cur.execute(
                    """
                    INSERT INTO material_sessions (tenant_id, stock_item_id, status, remaining_est)
                    VALUES (%s, 9104, 'ACTIVE', 0.4)
                    """,
                    (tenant_id,),
                )
        conn.rollback()

    report_head = run_aggregate_audits(
        cluster.owner_url,
        require_disposable_sentinel=True,
        expected_sha=cluster.pinned_sha,
        pg_bin_dir=str(cluster.pg_bin_dir),
    )

    gaps = report_head["gaps"]
    assert gaps["tenants_with_deleted_max_file_number_count"] >= 1
    assert gaps["archive_omitted_tables"]["patient_account_adjustments"] >= 1
    assert gaps["archive_omitted_tables"]["medical_alert_confirmations"] >= 1
    assert gaps["unique_receipt_constraint_valid"] is True
    assert report_head["overlaps"]["unique_file_constraint_valid"] is True
    assert len(gaps["fk_delete_rules_referencing_patients"]) > 0
    assert len(gaps["fk_delete_rules_referencing_payments"]) > 0
    assert report_head["stock"]["negative_stock_items_count"] == 0
    assert report_head["stock"]["duplicate_active_sessions_groups"]["total"] == 0
    assert report_head["stock"]["auto_zeroing_applied"] is False

    # --- Part B: Explicitly labeled isolated simulated pre-PR14 fixture ---
    # Dentix's earliest Alembic revision (ceb1e9e1108c) is a no-op assuming tables
    # already exist, so migrating an empty DB to 20261226a003 is impossible.
    # Instead, load HEAD schema into a separate auxiliary disposable DB with ONLY
    # the two PR-14 constraints omitted in memory prior to load, and LEAVE
    # alembic_version EMPTY (never stamp/rewrite alembic_version manually).
    # HEAD database remains completely untouched and enforced.
    import re

    sim_url = cluster.create_auxiliary_db("dentix_synth_sim_prepr14")
    dump_res = subprocess.run(
        [
            str(cluster.pg_bin_dir / "pg_dump"),
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            cluster.owner_url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dump_res.returncode == 0, f"pg_dump --schema-only failed:\n{dump_res.stderr}"

    sim_sql = dump_res.stdout
    # Remove ck_stock_items_quantity_nonnegative constraint line cleanly (pg_dump emits one line per constraint).
    sim_sql, n_chk1 = re.subn(
        r",\s*\n\s*CONSTRAINT\s+ck_stock_items_quantity_nonnegative\s+CHECK\s*[^\n]*(?=\n\s*\);)",
        "",
        sim_sql,
        flags=re.IGNORECASE,
    )
    sim_sql, n_chk2 = re.subn(
        r"^[ \t]*CONSTRAINT\s+ck_stock_items_quantity_nonnegative\s+CHECK\s*[^\n]*,\s*\n",
        "",
        sim_sql,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    sim_sql, n_chk3 = re.subn(
        r"ALTER\s+TABLE\s+[^;]*?ADD\s+CONSTRAINT\s+ck_stock_items_quantity_nonnegative\s+CHECK\s*[^;]*;\s*",
        "",
        sim_sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    # Remove uq_material_sessions_one_active_per_stock_item unique index statement & pg_dump comment header.
    sim_sql = re.sub(
        r"^--[^\n]*uq_material_sessions_one_active_per_stock_item[^\n]*\n",
        "",
        sim_sql,
        flags=re.MULTILINE | re.IGNORECASE,
    )
    sim_sql, n_idx = re.subn(
        r"CREATE\s+UNIQUE\s+INDEX\s+uq_material_sessions_one_active_per_stock_item\b[^;]*;\s*",
        "",
        sim_sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert (n_chk1 + n_chk2 + n_chk3) >= 1, "Expected ck_stock_items_quantity_nonnegative in HEAD schema dump"
    assert n_idx >= 1, "Expected uq_material_sessions_one_active_per_stock_item in HEAD schema dump"
    assert "ck_stock_items_quantity_nonnegative" not in sim_sql
    assert "uq_material_sessions_one_active_per_stock_item" not in sim_sql

    load_res = subprocess.run(
        [str(cluster.pg_bin_dir / "psql"), "-v", "ON_ERROR_STOP=1", sim_url],
        input=sim_sql,
        capture_output=True,
        text=True,
        check=False,
    )
    assert load_res.returncode == 0, f"Simulated pre-PR14 schema load failed:\n{load_res.stdout}\n{load_res.stderr}"

    with psycopg2.connect(sim_url) as sconn:
        install_disposable_sentinel(sconn, pinned_sha=cluster.pinned_sha, run_id=cluster.run_id)
        _seed_tenant(sconn, tenant_id, "Synthetic PR00 Simulated Pre-PR14 Fixture")
        with sconn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO warehouses (id, tenant_id, name, type)
                VALUES (9101, %s, 'Main Synth WH', 'MAIN')
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO materials (id, tenant_id, name, type, base_unit, packaging_ratio)
                VALUES (9102, %s, 'Synth Composite', 'DIVISIBLE', 'g', 1.0)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO batches (id, material_id, tenant_id, batch_number, expiry_date, cost_per_unit)
                VALUES (9103, 9102, %s, 'B-SYNTH-1', DATE '2028-01-01', 10.0)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO stock_items (id, warehouse_id, batch_id, tenant_id, quantity)
                VALUES (9104, 9101, 9103, %s, -2.5)
                ON CONFLICT (id) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                INSERT INTO material_sessions (tenant_id, stock_item_id, status, remaining_est)
                VALUES
                    (%s, 9104, 'ACTIVE', 0.5),
                    (%s, 9104, 'ACTIVE', 0.4)
                """,
                (tenant_id, tenant_id),
            )
        sconn.commit()

    report_sim = run_aggregate_audits(
        sim_url,
        require_disposable_sentinel=True,
        expected_sha=cluster.pinned_sha,
        pg_bin_dir=str(cluster.pg_bin_dir),
    )
    # Audit assumption check: simulated fixture leaves alembic_version empty (never forged).
    assert report_sim["recovery_capacity"]["alembic_version"] is None
    assert report_sim["recovery_capacity"]["matches_expected_head"] is False

    stock = report_sim["stock"]
    assert stock["negative_stock_items_count"] >= 1
    assert stock["duplicate_active_sessions_groups"]["total"] >= 1
    assert stock["duplicate_active_sessions_groups"]["divisible"] >= 1
    assert stock["auto_zeroing_applied"] is False

    # Confirm zero auto-zeroing from an independent connection to the simulated DB.
    with psycopg2.connect(sim_url) as check_conn:
        with check_conn.cursor() as cur:
            cur.execute("SELECT quantity FROM stock_items WHERE id = 9104")
            assert cur.fetchone()[0] == -2.5
