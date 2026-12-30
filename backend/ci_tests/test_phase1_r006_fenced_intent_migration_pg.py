"""Phase 1 §M.4 (R-006) Alembic migration 20261228a001 & restore-fencing PG15 suite.

Runs strictly against disposable synthetic PostgreSQL 15 clusters with explicit
Alembic ``sqlalchemy.url`` bindings (never default environment URLs).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from psycopg2 import sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.ci_tests.test_phase1_r006_server_restore_race_pg import (
    SYNTH_PASSWORD,
    _async_pg_url,
    _dispose_engines,
    _enable_backup_env,
    _login_client,
    _restricted_read,
    _run_async,
    _run_restore_task,
    _seed_clinic,
    _seed_patient,
    _seed_treatment,
    _system_exec,
    _v2_headers,
    pg15_env,  # noqa: F401  # pytest fixture
)
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = PROJECT_ROOT / "backend" / "alembic.ini"
PREV_REV = "20261226a007"
R006_REV = "20261228a001"
HEAD_REV = "20261230a001"
CONSTRAINT_NAME = "ck_financial_intents_status_valid"


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(str(ALEMBIC_INI_PATH))
    cfg.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))
    return cfg


def _run_drift_check(db_url: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    env["ENVIRONMENT"] = "test"
    env["DB_SSL_MODE"] = "disable"
    return subprocess.run(
        [sys.executable, "-m", "backend.scripts.check_migration_drift"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _snapshot_financial_intents_metadata(db_url: str) -> dict[str, object]:
    with psycopg2.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT conname, contype, convalidated, pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'public.financial_intents'::regclass
                  AND conname <> %s
                ORDER BY conname
                """,
                (CONSTRAINT_NAME,),
            )
            other_constraints = cur.fetchall()
            cur.execute(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public' AND tablename = 'financial_intents'
                ORDER BY indexname
                """
            )
            indexes = cur.fetchall()
            cur.execute(
                """
                SELECT relrowsecurity, relforcerowsecurity
                FROM pg_class
                WHERE oid = 'public.financial_intents'::regclass
                """
            )
            rls_flags = cur.fetchone()
            cur.execute(
                """
                SELECT policyname, permissive, roles::text, cmd, qual, with_check
                FROM pg_policies
                WHERE schemaname = 'public' AND tablename = 'financial_intents'
                ORDER BY policyname
                """
            )
            policies = cur.fetchall()
    return {
        "other_constraints": other_constraints,
        "indexes": indexes,
        "rls_flags": rls_flags,
        "policies": policies,
    }


def _fetch_status_constraint(db_url: str) -> tuple[bool, str]:
    with psycopg2.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT convalidated, pg_get_constraintdef(oid)
                FROM pg_constraint
                WHERE conrelid = 'public.financial_intents'::regclass
                  AND conname = %s
                """,
                (CONSTRAINT_NAME,),
            )
            row = cur.fetchone()
    assert row is not None, f"Missing constraint {CONSTRAINT_NAME}"
    return bool(row[0]), str(row[1])


def _fetch_alembic_version(db_url: str) -> str:
    with psycopg2.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version_num FROM alembic_version")
            rows = cur.fetchall()
    assert len(rows) == 1, f"Expected single alembic_version row, got {rows}"
    return str(rows[0][0])


def _seed_tenant_and_user(db_url: str, *, suffix: str) -> tuple[int, int]:
    clinic = _seed_clinic(db_url, tag=suffix, restore_epoch=0)
    return clinic["tenant_id"], clinic["admin_id"]


def _insert_intent_sql(
    db_url: str,
    *,
    tenant_id: int,
    actor_id: int,
    key: str,
    status: str,
    restore_epoch: int = 0,
    result_ref: dict | None = None,
) -> int:
    with psycopg2.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO financial_intents (
                    tenant_id, actor_id, operation, target_id, idempotency_key,
                    payload_hash, status, result_ref, restore_epoch, created_at
                )
                VALUES (%s, %s, 'payment.create', '1', %s, 'h1', %s, %s::json, %s, NOW())
                RETURNING id
                """,
                (
                    tenant_id,
                    actor_id,
                    key,
                    status,
                    json.dumps(result_ref) if result_ref is not None else None,
                    restore_epoch,
                ),
            )
            intent_id = int(cur.fetchone()[0])
        conn.commit()
    return intent_id


def _with_role_url(db_url: str, role: str, password: str) -> str:
    parts = urlsplit(db_url)
    return urlunsplit(
        (
            parts.scheme,
            f"{role}:{password}@{parts.hostname}:{parts.port or 5432}",
            parts.path,
            parts.query,
            parts.fragment,
        )
    )


def test_r006_migration_upgrade_from_20261226a007_preserves_schema_data_rls_and_drift_free(
    monkeypatch,
):
    from backend.routers import health

    monkeypatch.delenv("COMPATIBLE_SCHEMA_REVISIONS", raising=False)
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        owner_url = cluster.owner_url

        # 1) Fresh bootstrap sits at 20261230a001 with validated CHECK and zero drift.
        assert _fetch_alembic_version(owner_url) == HEAD_REV
        validated, condef = _fetch_status_constraint(owner_url)
        assert validated is True
        assert "'fenced'" in condef
        drift_fresh = _run_drift_check(owner_url)
        assert drift_fresh.returncode == 0, drift_fresh.stderr + drift_fresh.stdout

        # Health readiness accepts current head 20261230a001 and rejects old 20261228a001 / 20261226a007.
        async def _check_health() -> None:
            engine = create_async_engine(_async_pg_url(owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    res_ok = await health.check_schema_revision(db)
                    assert res_ok.status == "up"
                    assert res_ok.details["current_revision"] == HEAD_REV
            finally:
                await engine.dispose()

        asyncio.run(_check_health())

        # 2) Clean downgrade to historic R-006 rev 20261228a001 (must fail closed on readiness),
        #    then to previous head 20261226a007 on empty synthetic table.
        cfg = _alembic_cfg(owner_url)
        command.downgrade(cfg, R006_REV)
        assert _fetch_alembic_version(owner_url) == R006_REV

        async def _check_health_r006_rev() -> None:
            engine = create_async_engine(_async_pg_url(owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    res_r006 = await health.check_schema_revision(db)
                    assert res_r006.status == "down"
                    assert res_r006.details["current_revision"] == R006_REV
            finally:
                await engine.dispose()

        asyncio.run(_check_health_r006_rev())

        command.downgrade(cfg, PREV_REV)
        assert _fetch_alembic_version(owner_url) == PREV_REV
        validated_prev, condef_prev = _fetch_status_constraint(owner_url)
        assert validated_prev is True
        assert "'fenced'" not in condef_prev

        async def _check_health_old_rev() -> None:
            engine = create_async_engine(_async_pg_url(owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    res_old = await health.check_schema_revision(db)
                    assert res_old.status == "down"
                    assert res_old.details["current_revision"] == PREV_REV
            finally:
                await engine.dispose()

        asyncio.run(_check_health_old_rev())

        # Seed preexisting synthetic records across two tenants at 20261226a007.
        tid_a, adm_a = _seed_tenant_and_user(owner_url, suffix="miga")
        tid_b, adm_b = _seed_tenant_and_user(owner_url, suffix="migb")
        _insert_intent_sql(owner_url, tenant_id=tid_a, actor_id=adm_a, key="k-pend", status="pending", restore_epoch=0)
        _insert_intent_sql(
            owner_url,
            tenant_id=tid_a,
            actor_id=adm_a,
            key="k-comp",
            status="completed",
            restore_epoch=0,
            result_ref={"payment_id": 101, "amount": "50.00"},
        )
        _insert_intent_sql(owner_url, tenant_id=tid_b, actor_id=adm_b, key="k-fail", status="failed", restore_epoch=1)

        # At 20261226a007, 'fenced' MUST be rejected.
        with pytest.raises(psycopg2.errors.CheckViolation):
            _insert_intent_sql(owner_url, tenant_id=tid_a, actor_id=adm_a, key="k-fence-old", status="fenced")

        before_meta = _snapshot_financial_intents_metadata(owner_url)
        assert before_meta["rls_flags"] == (True, True)

        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, tenant_id, idempotency_key, status, restore_epoch, result_ref::text "
                    "FROM financial_intents ORDER BY id"
                )
                before_rows = cur.fetchall()

        # 3) Historic R-006 upgrade 20261226a007 -> 20261228a001.
        command.upgrade(cfg, R006_REV)
        assert _fetch_alembic_version(owner_url) == R006_REV
        validated_up, condef_up = _fetch_status_constraint(owner_url)
        assert validated_up is True
        assert all(s in condef_up for s in ("'pending'", "'completed'", "'failed'", "'fenced'"))

        # Schema metadata (FKs, unique constraints, indexes, RLS flags, policies) unchanged.
        after_meta = _snapshot_financial_intents_metadata(owner_url)
        assert after_meta == before_meta

        # Preexisting rows preserved identically.
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, tenant_id, idempotency_key, status, restore_epoch, result_ref::text "
                    "FROM financial_intents ORDER BY id"
                )
                assert cur.fetchall() == before_rows

        # Invalid status values rejected.
        for bad_status in ("bogus", "FENCED", "", "pending ", "cancelled"):
            with pytest.raises(psycopg2.errors.CheckViolation):
                _insert_intent_sql(
                    owner_url,
                    tenant_id=tid_a,
                    actor_id=adm_a,
                    key=f"k-bad-{uuid.uuid4().hex[:6]}",
                    status=bad_status,
                )
        with pytest.raises(psycopg2.errors.NotNullViolation):
            with psycopg2.connect(owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO financial_intents (
                            tenant_id, actor_id, operation, target_id, idempotency_key,
                            payload_hash, status, restore_epoch, created_at
                        )
                        VALUES (%s, %s, 'payment.create', '1', 'k-null', 'h1', NULL, 0, NOW())
                        """,
                        (tid_a, adm_a),
                    )
                conn.commit()

        # All 4 valid statuses accepted at 20261228a001.
        tmp_ids = []
        for idx, valid_status in enumerate(("pending", "completed", "failed", "fenced")):
            tmp_ids.append(
                _insert_intent_sql(
                    owner_url,
                    tenant_id=tid_a,
                    actor_id=adm_a,
                    key=f"k-valid-{idx}",
                    status=valid_status,
                )
            )

        # Zero drift after upgrade from previous head.
        drift_up = _run_drift_check(owner_url)
        assert drift_up.returncode == 0, drift_up.stderr + drift_up.stdout

        # 4) Clean downgrade (after removing synthetic test rows only) and re-upgrade.
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM financial_intents WHERE id = ANY(%s)", (tmp_ids,))
            conn.commit()

        command.downgrade(cfg, PREV_REV)
        assert _fetch_alembic_version(owner_url) == PREV_REV
        with pytest.raises(psycopg2.errors.CheckViolation):
            _insert_intent_sql(owner_url, tenant_id=tid_a, actor_id=adm_a, key="k-fence-dg", status="fenced")
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, tenant_id, idempotency_key, status, restore_epoch, result_ref::text "
                    "FROM financial_intents ORDER BY id"
                )
                assert cur.fetchall() == before_rows

        command.upgrade(cfg, R006_REV)
        assert _fetch_alembic_version(owner_url) == R006_REV
        validated_reup, condef_reup = _fetch_status_constraint(owner_url)
        assert validated_reup is True
        assert "'fenced'" in condef_reup
        assert _snapshot_financial_intents_metadata(owner_url) == before_meta
        drift_reup = _run_drift_check(owner_url)
        assert drift_reup.returncode == 0, drift_reup.stderr + drift_reup.stdout

        # 5) Separate current-head upgrade check: 20261228a001 -> 20261229a001.
        command.upgrade(cfg, HEAD_REV)
        assert _fetch_alembic_version(owner_url) == HEAD_REV
        validated_head, condef_head = _fetch_status_constraint(owner_url)
        assert validated_head is True
        assert "'fenced'" in condef_head
        assert _snapshot_financial_intents_metadata(owner_url) == before_meta
        drift_head = _run_drift_check(owner_url)
        assert drift_head.returncode == 0, drift_head.stderr + drift_head.stdout
        asyncio.run(_check_health())


def test_r006_migration_downgrade_blocked_database_wide_even_under_force_rls_and_tenant_isolation():
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        owner_url = cluster.owner_url
        app_url = cluster.app_url

        tid_a, adm_a = _seed_tenant_and_user(owner_url, suffix="blka")
        tid_b, adm_b = _seed_tenant_and_user(owner_url, suffix="blkb")
        _insert_intent_sql(owner_url, tenant_id=tid_a, actor_id=adm_a, key="a-pend", status="pending", restore_epoch=0)
        fenced_b_id = _insert_intent_sql(
            owner_url, tenant_id=tid_b, actor_id=adm_b, key="b-fenced", status="fenced", restore_epoch=0
        )

        # Restricted NOBYPASSRLS app role tenant isolation incl. 'fenced' rows.
        with psycopg2.connect(app_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM financial_intents")
                assert cur.fetchone()[0] == 0
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
                cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_a),))
                cur.execute("SELECT idempotency_key, status FROM financial_intents ORDER BY id")
                assert cur.fetchall() == [("a-pend", "pending")]
                cur.execute("UPDATE financial_intents SET status = 'failed' WHERE id = %s", (fenced_b_id,))
                assert cur.rowcount == 0
                cur.execute("DELETE FROM financial_intents WHERE id = %s", (fenced_b_id,))
                assert cur.rowcount == 0
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
                cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_b),))
                cur.execute("SELECT id, status FROM financial_intents ORDER BY id")
                assert cur.fetchall() == [(fenced_b_id, "fenced")]
            conn.rollback()

        # 1) Downgrade as BYPASSRLS owner fails atomically.
        owner_cfg = _alembic_cfg(owner_url)
        with pytest.raises(Exception, match="fenced"):
            command.downgrade(owner_cfg, PREV_REV)

        assert _fetch_alembic_version(owner_url) == HEAD_REV
        validated, condef = _fetch_status_constraint(owner_url)
        assert validated is True
        assert "'fenced'" in condef
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status, restore_epoch FROM financial_intents WHERE id = %s", (fenced_b_id,))
                assert cur.fetchone() == ("fenced", 0)

        # 2) Cleanly step owner down from 20261229a001 -> 20261228a001 so the NOBYPASSRLS
        #    owner of financial_intents tests 20261228a001.downgrade() directly without
        #    needing ownership of patients/payments touched by 20261229a001.downgrade().
        command.downgrade(owner_cfg, R006_REV)
        assert _fetch_alembic_version(owner_url) == R006_REV

        #    Downgrade as a dedicated non-superuser NOBYPASSRLS table owner under FORCE RLS:
        #    Even though SELECT sees 0 rows (both with rls.tenant_id unset AND set to Tenant A),
        #    PostgreSQL validates ADD CONSTRAINT CHECK across the full physical heap and rolls
        #    back atomically, keeping constraint, revision, and Tenant B's fenced row intact.
        mig_role = f"dentix_synth_nobyp_{uuid.uuid4().hex[:8]}"
        mig_pass = "SynthNoBypass_2026!"
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE").format(
                        sql.Identifier(mig_role)
                    ),
                    (mig_pass,),
                )
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(mig_role)))
                cur.execute(sql.SQL("ALTER TABLE public.financial_intents OWNER TO {}").format(sql.Identifier(mig_role)))
                cur.execute(sql.SQL("ALTER TABLE public.alembic_version OWNER TO {}").format(sql.Identifier(mig_role)))
            conn.commit()

        mig_url = _with_role_url(owner_url, mig_role, mig_pass)
        # Confirm SELECT under FORCE RLS genuinely sees 0 fenced rows for this role.
        with psycopg2.connect(mig_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM financial_intents WHERE status = 'fenced'")
                assert cur.fetchone()[0] == 0
                cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tid_a),))
                cur.execute("SELECT COUNT(*) FROM financial_intents WHERE status = 'fenced'")
                assert cur.fetchone()[0] == 0
            conn.rollback()

        with pytest.raises(Exception) as exc_nobyp:
            command.downgrade(_alembic_cfg(mig_url), PREV_REV)
        assert "ck_financial_intents_status_valid" in str(exc_nobyp.value) or "check" in str(exc_nobyp.value).lower()

        assert _fetch_alembic_version(owner_url) == R006_REV
        validated_after, condef_after = _fetch_status_constraint(owner_url)
        assert validated_after is True
        assert "'fenced'" in condef_after
        with psycopg2.connect(owner_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT status, restore_epoch FROM financial_intents WHERE id = %s", (fenced_b_id,))
                assert cur.fetchone() == ("fenced", 0)
                cur.execute("SELECT COUNT(*) FROM financial_intents")
                assert cur.fetchone()[0] == 2


def test_r006_real_restore_fences_pending_preserves_old_epoch_refuses_stale_replay_accepts_20261226a007_archive_and_fresh_payment(
    pg15_env, monkeypatch  # noqa: F811
):
    from backend import schemas
    from backend.services.financial_intent_service import (
        FinancialIntentService,
        canonical_payload_hash,
    )
    from backend.services.tenant_archive import decode_archive, encode_archive
    from backend.services.tenant_backup_config import supported_archive_revisions

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    keys, installation = _enable_backup_env(monkeypatch)
    supported_revs = supported_archive_revisions(HEAD_REV)
    assert PREV_REV in supported_revs
    assert R006_REV in supported_revs
    assert HEAD_REV in supported_revs

    clinic = _seed_clinic(url, tag="r006f2", restore_epoch=0)
    tid, admin_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Fence Archive Pat", clinic_file_number=720)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    stale_key = f"r006-f2-stale-{uuid.uuid4().hex[:8]}"
    comp_key = f"r006-f2-comp-{uuid.uuid4().hex[:8]}"
    stale_body = {
        "patient_id": pat_id,
        "expected_clinic_file_number": 720,
        "amount": "150.00",
        "payment_method": "cash",
        "notes": "stale replay",
    }
    stale_payload_hash = canonical_payload_hash(
        schemas.PaymentCreate(**stale_body).model_dump(mode="python")
    )
    _system_exec(
        url,
        """
        INSERT INTO financial_intents (
            tenant_id, actor_id, operation, target_id, idempotency_key,
            payload_hash, status, restore_epoch, created_at
        )
        VALUES
            (%s, %s, 'payment.create', %s, %s, %s, 'pending', 0, NOW()),
            (%s, %s, 'payment.create', %s, %s, 'comp_hash', 'completed', 0, NOW())
        """,
        (tid, admin_id, str(pat_id), stale_key, stale_payload_hash, tid, admin_id, str(pat_id), comp_key),
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(app_url), pool_size=2, max_overflow=1)
        try:
            # Export current archive and re-encode explicitly with previous schema_revision 20261226a007
            # to prove previous valid archives remain readable & restorable on 20261228a001.
            arch_res = await client.get("/api/v1/settings/backup/archive")
            assert arch_res.status_code == 200, arch_res.text
            _, decoded_payload = decode_archive(
                arch_res.content,
                tenant_id=tid,
                installation_id=installation,
                keys=keys,
            )
            key_id = next(iter(keys.keys()))
            prev_rev_archive = encode_archive(
                decoded_payload,
                tenant_id=tid,
                installation_id=installation,
                schema_revision=PREV_REV,
                key_id=key_id,
                key=keys[key_id],
            )

            prev_res = await client.post(
                "/api/v1/settings/backup/preview",
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
                content=prev_rev_archive,
            )
            assert prev_res.status_code == 200, prev_res.text
            prev_data = prev_res.json()["data"]
            conf_res = await client.post(
                "/api/v1/settings/backup/confirm",
                headers={"X-CSRF-Token": csrf},
                json={
                    "operation_id": prev_data["operation_id"],
                    "confirmation": prev_data["confirmation"],
                    "archive_digest": prev_data["archive_digest"],
                    "password": SYNTH_PASSWORD,
                },
            )
            assert conf_res.status_code == 200, conf_res.text

            await _run_restore_task(
                tenant_id=tid,
                op_id=prev_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )

            # Tenant epoch bumped 0 -> 1.
            assert _system_exec(url, "SELECT restore_epoch FROM tenants WHERE id = %s", (tid,), fetch=True)[0][0] == 1

            # Pending intent fenced with old restore_epoch=0 preserved; completed stayed completed at 0.
            rows = _restricted_read(
                app_url,
                tid,
                "SELECT idempotency_key, status, restore_epoch FROM financial_intents WHERE tenant_id = %s ORDER BY idempotency_key",
                (tid,),
            )
            assert rows == [
                (comp_key, "completed", 0),
                (stale_key, "fenced", 0),
            ]

            # Service surface returns fenced & stale intents under restricted RLS.
            from backend.database import CustomAsyncRlsSession, RlsContext

            async with CustomAsyncRlsSession(
                bind=engine,
                context=RlsContext(tenant_id=tid),
                expire_on_commit=False,
            ) as rls_db:
                stale_list = await FinancialIntentService.list_fenced_or_stale_intents(rls_db, tid)
            by_key = {item["idempotency_key"]: item for item in stale_list}
            assert by_key[stale_key]["status"] == "fenced"
            assert by_key[stale_key]["restore_epoch"] == 0
            assert by_key[stale_key]["current_epoch"] == 1

            # Re-resolve surviving/restored patient id.
            new_pat_id = _restricted_read(
                app_url,
                tid,
                "SELECT id FROM patients WHERE tenant_id = %s AND clinic_file_number = 720",
                (tid,),
            )[0][0]

            # Stale replay of fenced key MUST fail 409 restore_epoch_mismatch with epoch 0, epoch 1, and omitted header.
            for replay_epoch in (0, 1, None):
                replay_res = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(stale_key, csrf_token=csrf, restore_epoch=replay_epoch),
                    json=stale_body,
                )
                assert replay_res.status_code == 409, replay_res.text
                assert replay_res.json().get("detail", {}).get("code") == "restore_epoch_mismatch" or (
                    "restore_epoch_mismatch" in replay_res.text
                )
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)) == [(0,)]

            # Fresh payment with new key & authoritative epoch=1 succeeds cleanly.
            fresh_key = f"r006-f2-fresh-{uuid.uuid4().hex[:8]}"
            fresh_res = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(fresh_key, csrf_token=csrf, restore_epoch=1),
                json={
                    "patient_id": new_pat_id,
                    "expected_clinic_file_number": 720,
                    "amount": "175.00",
                    "payment_method": "cash",
                    "notes": "fresh post-restore",
                },
            )
            assert fresh_res.status_code == 200, fresh_res.text
            assert _restricted_read(app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)) == [(1,)]
            fresh_intent = _restricted_read(
                app_url,
                tid,
                "SELECT status, restore_epoch FROM financial_intents WHERE tenant_id = %s AND idempotency_key = %s",
                (tid, fresh_key),
            )
            assert fresh_intent == [("completed", 1)]
        finally:
            await client.aclose()
            await engine.dispose()
            await _dispose_engines()

    _run_async(_run())


def test_upgrade_financial_policies_at_existing_head_preserves_tenant_boundary(monkeypatch):
    """Verify both raw Alembic upgrade (20261230a001) and preflight defense-in-depth repair."""
    from backend.scripts import preflight_migrations as preflight

    tables = [
        "payment_allocations", "commission_period_locks",
        "doctor_compensation_policies", "doctor_commission_postings",
    ]
    with DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster:
        cluster.run_migrations()
        monkeypatch.setenv("DATABASE_URL", cluster.owner_url)
        cfg = _alembic_cfg(cluster.owner_url)
        # 1) Raw Alembic upgrade path without preflight must repair all 4 legacy policies immediately.
        command.downgrade(cfg, "20261226a006")
        command.upgrade(cfg, "head")
        assert _fetch_alembic_version(cluster.owner_url) == HEAD_REV
        assert preflight.run_migration_health_check() is True
        cluster.provision_restricted_roles()
        a = _seed_clinic(cluster.system_url, tag="upgrade_a")["tenant_id"]
        b = _seed_clinic(cluster.system_url, tag="upgrade_b")["tenant_id"]
        with psycopg2.connect(cluster.owner_url) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO commission_period_locks (tenant_id,period_month,is_closed,closed_at) "
                "VALUES (%s,'2026-01',TRUE,NOW())", (a,),
            )
            conn.commit()
        with psycopg2.connect(cluster.app_url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tablename,qual,with_check FROM pg_policies "
                "WHERE schemaname=current_schema() AND tablename=ANY(%s)", (tables,),
            )
            policies = cur.fetchall()
            assert {row[0] for row in policies} == set(tables)
            for table, using, check in policies:
                for expr in (using, check):
                    assert "rls.tenant_id" in expr and "app." not in expr, (table, expr)
            cur.execute("SELECT set_config('rls.tenant_id',%s,true)", (str(a),))
            cur.execute("SELECT period_month FROM commission_period_locks WHERE tenant_id=%s", (a,))
            assert cur.fetchall() == [("2026-01",)]
            cur.execute("SELECT set_config('rls.tenant_id',%s,true)", (str(b),))
            cur.execute("SELECT period_month FROM commission_period_locks WHERE tenant_id=%s", (a,))
            assert cur.fetchall() == []
            insert = (
                "INSERT INTO commission_period_locks (tenant_id,period_month,is_closed,closed_at) "
                "VALUES (%s,'2026-02',TRUE,NOW())"
            )
            cur.execute(insert, (b,))
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(insert, (a,))
            conn.rollback()

        # 2) Preflight defense-in-depth at existing head repairs drifted legacy policies without restamping.
        legacy_expr = (
            "(current_setting('app.bypass_rls', true) = 'on' "
            "OR tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::integer)"
        )
        with psycopg2.connect(cluster.owner_url) as conn, conn.cursor() as cur:
            for table in tables:
                cur.execute(
                    f"ALTER POLICY tenant_isolation_{table} ON {table} "
                    f"USING ({legacy_expr}) WITH CHECK ({legacy_expr})"
                )
            conn.commit()
        assert preflight.run_migration_health_check() is False
        cluster.run_migrations()
        assert _fetch_alembic_version(cluster.owner_url) == HEAD_REV
        assert preflight.run_migration_health_check() is True
        with psycopg2.connect(cluster.app_url) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tablename,qual,with_check FROM pg_policies "
                "WHERE schemaname=current_schema() AND tablename=ANY(%s)", (tables,),
            )
            policies = cur.fetchall()
            assert {row[0] for row in policies} == set(tables)
            for table, using, check in policies:
                for expr in (using, check):
                    assert "rls.tenant_id" in expr and "app." not in expr, (table, expr)
