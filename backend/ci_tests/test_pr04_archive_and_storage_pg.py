"""Real isolated PG 15 tests for PR-04 archive completeness and durable uploads (T-009..T-013)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend import models
from backend.routers import upload as upload_router
from backend.services.tenant_archive import ArchiveError, decode_archive, encode_archive
from backend.services.tenant_archive_adapters import adapt_archive_version
from backend.services.tenant_archive_availability import attachment_availability
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_backup_config import supported_archive_revisions
from backend.services.tenant_restore_coordinator import run_confirmed_restore
from backend.services.tenant_restore_preview import confirm_restore_preview, create_restore_preview
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster

HEAD_REV = "20261230a001"
PREV_HEAD_REV = "20261229a001"
KEY = b"k" * 32
KEYS = {"current": KEY}
INSTALLATION = "synth-pr04-install"


class _OwnerAsyncSession(AsyncSession):
    @asynccontextmanager
    async def bypass_rls(self):
        yield self


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed_base_tenant(conn, tenant_id: int, name: str, user_id: int, username: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status, google_connection_generation
            )
            VALUES (%s, %s, 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id, name),
        )
        cur.execute(
            """
            INSERT INTO users (
                id, tenant_id, username, full_name, email, hashed_password, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            )
            VALUES (%s, %s, %s, %s, %s, 'hash', 'admin', 0, FALSE, 'all_assigned', FALSE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (user_id, tenant_id, username, f"Dr {username}", f"{username}@example.invalid"),
        )
    conn.commit()


def test_pr04_t009_t010_t011_t012_archive_roundtrips_and_rollback():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        now_aware = datetime.now(timezone.utc)
        transfer_gid = str(uuid.uuid4())

        with psycopg2.connect(cluster.owner_url) as conn:
            _seed_base_tenant(conn, 94001, "PR04 Clinic A", 94101, "pr04_admin_a")
            _seed_base_tenant(conn, 94002, "PR04 Clinic B", 94102, "pr04_admin_b")
            with conn.cursor() as cur:
                # Clinic A: two patients, adjustments (discount, refund, paired transfer, voided),
                # installment plan + items + payment + allocation, medical alert confirmation.
                cur.execute(
                    """
                    INSERT INTO patients (id, tenant_id, name, clinic_file_number, is_deleted, created_at)
                    VALUES
                        (94201, 94001, 'Pat A1', 1, FALSE, NOW()),
                        (94202, 94001, 'Pat A2', 2, FALSE, NOW()),
                        (94299, 94002, 'Pat B1', 1, FALSE, NOW())
                    """
                )
                cur.execute(
                    """
                    INSERT INTO patient_account_adjustments (
                        tenant_id, patient_id, adjustment_type, amount, doctor_id,
                        counterparty_patient_id, transfer_group_id, date, notes,
                        created_by_user_id, is_voided, voided_at, voided_by_user_id, void_reason, created_at
                    )
                    VALUES
                        (94001, 94201, 'general_discount', 100.00, 94101, NULL, NULL, %s, 'disc', 94101, FALSE, NULL, NULL, NULL, %s),
                        (94001, 94201, 'refund', 200.00, 94101, NULL, NULL, %s, 'ref', 94101, TRUE, %s, 94101, 'reversed-test', %s),
                        (94001, 94201, 'transfer_out', 350.00, 94101, 94202, %s, %s, 'xfer', 94101, FALSE, NULL, NULL, NULL, %s),
                        (94001, 94202, 'transfer_in', 350.00, 94101, 94201, %s, %s, 'xfer', 94101, FALSE, NULL, NULL, NULL, %s)
                    """,
                    (
                        now_naive, now_naive,
                        now_naive, now_naive, now_naive,
                        transfer_gid, now_naive, now_naive,
                        transfer_gid, now_naive, now_naive,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO payments (id, tenant_id, patient_id, doctor_id, amount, date, payment_method, receipt_number)
                    VALUES (94301, 94001, 94201, 94101, 400.00, %s, 'cash', 1)
                    """,
                    (now_naive,),
                )
                cur.execute(
                    """
                    INSERT INTO installment_plans (id, tenant_id, patient_id, title, total_amount, down_payment, status, created_by_user_id, created_at, updated_at)
                    VALUES (94401, 94001, 94201, 'Ortho Plan', 1200.00, 0.00, 'active', 94101, %s, %s)
                    """,
                    (now_aware, now_aware),
                )
                cur.execute(
                    """
                    INSERT INTO installment_items (id, tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment, created_at, updated_at)
                    VALUES
                        (94411, 94001, 94401, 1, %s, 600.00, FALSE, %s, %s),
                        (94412, 94001, 94401, 2, %s, 600.00, FALSE, %s, %s)
                    """,
                    (date(2026, 6, 1), now_aware, now_aware, date(2026, 7, 1), now_aware, now_aware),
                )
                cur.execute(
                    """
                    INSERT INTO installment_payment_allocations (tenant_id, payment_id, installment_item_id, amount, created_by_user_id, created_at)
                    VALUES (94001, 94301, 94411, 400.00, 94101, %s)
                    """,
                    (now_aware,),
                )
                cur.execute(
                    """
                    INSERT INTO medical_alert_confirmations (tenant_id, patient_id, user_id, alert_key, procedure_ref, confirmed_at)
                    VALUES (94001, 94201, 94101, 'drug_allergy', 'ext-1', %s)
                    """,
                    (now_aware,),
                )
            conn.commit()

        async def _run():
            engine = create_async_engine(_async_url(cluster.owner_url), connect_args={"ssl": False})
            maker = async_sessionmaker(engine, class_=_OwnerAsyncSession, expire_on_commit=False)
            try:
                async with maker() as db:
                    # T-009 + T-010: Export -> encrypt -> preview -> confirm -> restore.
                    payload = await export_clinic_archive_data(db, 94001)
                    archive = encode_archive(
                        payload, tenant_id=94001, installation_id=INSTALLATION,
                        schema_revision=HEAD_REV, key_id="current", key=KEY,
                    )
                    op, conf, header, counts, _ = await create_restore_preview(
                        db, tenant_id=94001, actor_id=94101, archive=archive,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10_000_000,
                    )
                    assert counts["patient_account_adjustments"] == 4
                    assert counts["installment_plans"] == 1
                    assert counts["installment_items"] == 2
                    assert counts["installment_payment_allocations"] == 1
                    assert counts["medical_alert_confirmations"] == 1

                    await confirm_restore_preview(
                        db, tenant_id=94001, actor_id=94101, operation_id=op.id,
                        confirmation=conf, archive_digest=hashlib.sha256(archive).hexdigest(),
                    )
                    await run_confirmed_restore(
                        db, tenant_id=94001, operation_id=op.id,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10_000_000,
                    )

                    # Compatibility check: previous head 20261228a001 archive stays importable on 20261229a001.
                    assert PREV_HEAD_REV in supported_archive_revisions(HEAD_REV)
                    assert not adapt_archive_version(payload, PREV_HEAD_REV).get("missing_sections")
                    prev_head_archive = encode_archive(
                        payload, tenant_id=94001, installation_id=INSTALLATION,
                        schema_revision=PREV_HEAD_REV, key_id="current", key=KEY,
                    )
                    op_prev, conf_prev, header_prev, counts_prev, _ = await create_restore_preview(
                        db, tenant_id=94001, actor_id=94101, archive=prev_head_archive,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10_000_000,
                    )
                    assert header_prev["schema_revision"] == PREV_HEAD_REV
                    assert counts_prev["patient_account_adjustments"] == 4
                    assert counts_prev["installment_plans"] == 1
                    assert counts_prev["installment_items"] == 2
                    assert counts_prev["installment_payment_allocations"] == 1
                    assert counts_prev["medical_alert_confirmations"] == 1
                    await confirm_restore_preview(
                        db, tenant_id=94001, actor_id=94101, operation_id=op_prev.id,
                        confirmation=conf_prev, archive_digest=hashlib.sha256(prev_head_archive).hexdigest(),
                    )
                    await run_confirmed_restore(
                        db, tenant_id=94001, operation_id=op_prev.id,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10_000_000,
                    )

                    # T-011: Omitted legacy section vs explicit empty list [].
                    omitted_payload = {"data": {k: v for k, v in payload["data"].items() if k != "patient_account_adjustments"}}
                    adapted_omitted = adapt_archive_version(omitted_payload, "a9b0c1d2e3f4")
                    assert "patient_account_adjustments" in adapted_omitted["missing_sections"]
                    omitted_archive = encode_archive(
                        omitted_payload, tenant_id=94001, installation_id=INSTALLATION,
                        schema_revision="a9b0c1d2e3f4", key_id="current", key=KEY,
                    )
                    with pytest.raises(ArchiveError):
                        await create_restore_preview(
                            db, tenant_id=94001, actor_id=94101, archive=omitted_archive,
                            installation_id=INSTALLATION, keys=KEYS,
                            supported_revisions=supported_archive_revisions(HEAD_REV),
                            max_bytes=10_000_000,
                        )
                    # Explicit empty list has NO missing_sections disclosure.
                    explicit_empty = {"data": {**payload["data"], "patient_account_adjustments": []}}
                    adapted_empty = adapt_archive_version(explicit_empty, HEAD_REV)
                    assert not adapted_empty.get("missing_sections")

                    # T-012: Corrupted FK during restore rolls back atomically & records failed status.
                    bad_payload = {"data": {k: list(v) for k, v in payload["data"].items()}}
                    bad_archive = encode_archive(
                        bad_payload, tenant_id=94001, installation_id=INSTALLATION,
                        schema_revision=HEAD_REV, key_id="current", key=KEY,
                    )
                    op2, conf2, _, _, _ = await create_restore_preview(
                        db, tenant_id=94001, actor_id=94101, archive=bad_archive,
                        installation_id=INSTALLATION, keys=KEYS,
                        supported_revisions=supported_archive_revisions(HEAD_REV),
                        max_bytes=10_000_000,
                    )
                    await confirm_restore_preview(
                        db, tenant_id=94001, actor_id=94101, operation_id=op2.id,
                        confirmation=conf2, archive_digest=hashlib.sha256(bad_archive).hexdigest(),
                    )
                    # Tamper one allocation row's FK after preview via monkeypatch in coordinator.
                    from backend.services import tenant_archive_import as imp_mod
                    orig_replace = imp_mod.replace_clinic_business_data

                    async def _inject_fk_error(db_arg, **kwargs):
                        await orig_replace(db_arg, **kwargs)
                        await db_arg.execute(
                            models.InstallmentPaymentAllocation.__table__.insert().values(
                                tenant_id=94001, payment_id=999999999, installment_item_id=999999999,
                                amount=Decimal("10.00"),
                            )
                        )

                    from backend.services import tenant_restore_coordinator as coord_mod
                    coord_mod.replace_clinic_business_data = _inject_fk_error
                    try:
                        with pytest.raises(Exception):
                            await run_confirmed_restore(
                                db, tenant_id=94001, operation_id=op2.id,
                                installation_id=INSTALLATION, keys=KEYS,
                                supported_revisions=supported_archive_revisions(HEAD_REV),
                                max_bytes=10_000_000,
                            )
                    finally:
                        coord_mod.replace_clinic_business_data = orig_replace

                    failed_op = (
                        await db.execute(select(models.TenantDataOperation).where(models.TenantDataOperation.id == op2.id))
                    ).scalar_one()
                    assert failed_op.status == "failed"

                    # Decode sanity to confirm header still readable.
                    dec_hdr, _ = decode_archive(
                        archive, tenant_id=94001, installation_id=INSTALLATION, keys=KEYS
                    )
                    assert dec_hdr["schema_revision"] == HEAD_REV
            finally:
                await engine.dispose()

        asyncio.run(_run())

        # Independent second connection verification (T-009, T-010, T-012).
        with psycopg2.connect(cluster.owner_url) as check_conn:
            with check_conn.cursor() as cur:
                # Paired transfer preserved with same transfer_group_id and opposite legs.
                cur.execute(
                    """
                    SELECT adjustment_type, amount, is_voided, transfer_group_id, patient_id, counterparty_patient_id
                    FROM patient_account_adjustments
                    WHERE tenant_id = 94001
                    ORDER BY adjustment_type, amount
                    """
                )
                adj_rows = cur.fetchall()
                assert len(adj_rows) == 4
                assert [row[:3] for row in adj_rows] == [
                    ("general_discount", Decimal("100.00"), False),
                    ("refund", Decimal("200.00"), True),
                    ("transfer_in", Decimal("350.00"), False),
                    ("transfer_out", Decimal("350.00"), False),
                ]
                transfers = [r for r in adj_rows if r[0] in ("transfer_out", "transfer_in")]
                assert len(transfers) == 2
                assert transfers[0][3] == transfers[1][3] == transfer_gid
                assert transfers[0][4] == transfers[1][5]
                assert transfers[1][4] == transfers[0][5]
                voided_refunds = [r for r in adj_rows if r[0] == "refund" and r[2] is True]
                assert len(voided_refunds) == 1

                # Installments + principal match (1200.00 - 400.00 = 800.00).
                cur.execute("SELECT total_amount FROM installment_plans WHERE tenant_id = 94001")
                total_amt = cur.fetchone()[0]
                cur.execute("SELECT COALESCE(SUM(amount), 0) FROM installment_payment_allocations WHERE tenant_id = 94001")
                paid_amt = cur.fetchone()[0]
                assert total_amt - paid_amt == Decimal("800.00")

                # Follow remapped keys instead of assuming original IDs survived.
                cur.execute(
                    """
                    SELECT p.name, i.sequence_no, i.amount, a.amount, r.receipt_number,
                           r.amount, c.alert_key, c.procedure_ref
                    FROM installment_plans pl
                    JOIN patients p ON p.tenant_id = pl.tenant_id AND p.id = pl.patient_id
                    JOIN installment_items i ON i.tenant_id = pl.tenant_id AND i.plan_id = pl.id
                    JOIN medical_alert_confirmations c ON c.tenant_id = p.tenant_id AND c.patient_id = p.id
                    LEFT JOIN installment_payment_allocations a
                      ON a.tenant_id = i.tenant_id AND a.installment_item_id = i.id
                    LEFT JOIN payments r
                      ON r.tenant_id = a.tenant_id AND r.id = a.payment_id AND r.patient_id = p.id
                    WHERE pl.tenant_id = 94001 ORDER BY i.sequence_no
                    """
                )
                assert cur.fetchall() == [
                    ("Pat A1", 1, Decimal("600"), Decimal("400"), 1, Decimal("400"), "drug_allergy", "ext-1"),
                    ("Pat A1", 2, Decimal("600"), None, None, None, "drug_allergy", "ext-1"),
                ]

                # Medical alert confirmation preserved and remapped.
                cur.execute(
                    "SELECT COUNT(*) FROM medical_alert_confirmations WHERE tenant_id = 94001 AND alert_key = 'drug_allergy'"
                )
                assert cur.fetchone()[0] == 1

                # Clinic B untouched after Tenant A rollback.
                cur.execute("SELECT id, name FROM patients WHERE tenant_id = 94002")
                assert cur.fetchall() == [(94299, "Pat B1")]


def test_pr04_t013_durable_upload_refusal_and_missing_object_diagnostics(monkeypatch):
    fake_file = SimpleNamespace(file=io.BytesIO(b"fake-bytes"))

    def _unexpected_local_save(**kwargs):
        raise AssertionError("Durable storage enforcement must never silently fall back locally")

    monkeypatch.setattr(upload_router, "save_file_locally", _unexpected_local_save)

    # Case 1: Production without Google Drive -> must raise 503, ignoring legacy Cloudinary env vars.
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("REQUIRE_DURABLE_UPLOADS", raising=False)
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "demo")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "key")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "secret")
    with pytest.raises(HTTPException) as exc:
        upload_router._store_attachment_content(file=fake_file, safe_filename="a.png", tenant_id=1)
    assert exc.value.status_code == 503
    assert exc.value.detail["code"] == "google_drive_storage_required"

    # Case 2: Non-production with REQUIRE_DURABLE_UPLOADS=1 -> must raise 503.
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("CLOUDINARY_CLOUD_NAME", raising=False)
    monkeypatch.delenv("CLOUDINARY_API_KEY", raising=False)
    monkeypatch.delenv("CLOUDINARY_API_SECRET", raising=False)
    monkeypatch.setenv("REQUIRE_DURABLE_UPLOADS", "1")
    with pytest.raises(HTTPException) as exc2:
        upload_router._store_attachment_content(file=fake_file, safe_filename="a.png", tenant_id=1)
    assert exc2.value.status_code == 503
    assert exc2.value.detail["code"] == "google_drive_storage_required"

    # Case 3: Missing restored attachment object diagnosed clearly.
    class _FakeDb:
        async def execute(self, stmt):
            return SimpleNamespace(
                scalar_one=lambda: SimpleNamespace(
                    google_refresh_token=None,
                    google_image_folder_id=None,
                    google_account_sub=None,
                    google_connection_status="disconnected",
                )
            )

        async def commit(self):
            return None

    res = asyncio.run(
        attachment_availability(
            _FakeDb(),
            tenant_id=7,
            rows=[
                {"storage_provider": "legacy", "file_path": "tenant_7/missing_file.png"},
                {"storage_provider": "google_drive", "storage_status": "ready", "google_account_sub": "sub-1"},
            ],
        )
    )
    assert res["total"] == 2
    assert res["missing"] == 2
    assert res["available"] == 0
    reasons = {d["reason"] for d in res["diagnostics"]}
    assert "missing_local_object" in reasons
    assert "account_disconnected_or_mismatch" in reasons
