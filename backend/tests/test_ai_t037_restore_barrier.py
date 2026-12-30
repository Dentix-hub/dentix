"""T037 (A07) — clinic-archive exclusion and fail-closed assistant restore barrier.

Synthetic local PostgreSQL rehearsal only.  No remote jobs, providers, tools,
credentials, hosts, live data, schema/migration change, tombstone purge, live
persistence enablement or production/host backup is exercised.  All patient and
conversation data below is synthetic.  A "verified" rehearsal uses an
artificially signed witness and an operator-supplied proof; it is *design
evidence only* and is not a production trust anchor.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import make_url

from backend.services.assistant_restore_barrier import (
    ASSISTANT_TABLES,
    EXCLUDED_FROM_CLINIC_ARCHIVE,
    OPERATIONAL_STATE_TABLES,
    DeletionWitness,
    RecoveryWindowProof,
    RestoreBarrierError,
    RestoreBarrierVerdict,
    SnapshotEvidence,
    WITNESS_HMAC_DOMAIN,
    _canonical,
    assert_clinic_archive_excludes_transient_state,
    backup_key_from_environment,
    domain_key,
    install_closed_restore_marker,
    mark_restore_marker_verified,
    read_restore_marker,
    target_fingerprint,
    build_deletion_witness_document,
    build_gate_record,
    build_recovery_window_proof_document,
    derive_tombstone_policy,
    evaluate_infrastructure_restore_barrier,
    initialize_assistant_restore_gate,
    load_deletion_witness,
    load_recovery_window_proof,
    verify_gate_record,
)

KEY = b"k" * 32
C1 = "c1-t037-live"
C2 = "c2-t037-deleted"
C0 = "c0-t037-deleted"


def _utc(*, days=0, seconds=0, minutes=0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days, seconds=seconds, minutes=minutes)


def _snapshot(ts=None, source="guarded_backup_cli") -> SnapshotEvidence:
    return SnapshotEvidence(
        source=source,
        timestamp=ts or _utc(days=-3),
        schema_revision="head",
        artifact_sha256="a" * 64,
        database_engine="postgresql",
    )


def _win() -> RecoveryWindowProof:
    return RecoveryWindowProof(
        infra_backup_max_age_days=30,
        ops_margin_days=7,
        enforced=True,
        policy_reference="ops-doc:synthetic-rehearsal",
        signature_valid=True,
    )


def _witness(snapshot_ts, *, pre_snapshot=False, bad_signature=False, partial=False,
             untrusted=False, stale=False) -> DeletionWitness:
    deleted_at = (
        snapshot_ts - timedelta(hours=2) if pre_snapshot else snapshot_ts + timedelta(hours=2)
    )
    entries = [{
        "tenant_id": 1,
        "owner_user_id": 1,
        "conversation_id": C2,
        "deleted_at": deleted_at.isoformat(),
    }]
    doc = build_deletion_witness_document(
        entries=entries,
        coverage_start=snapshot_ts - timedelta(days=1),
        coverage_end=_utc(seconds=-10) if not stale else snapshot_ts + timedelta(minutes=5),
        raw_key=KEY,
        source="untrusted" if untrusted else "deletion_witness_export",
        declared_count=len(entries) + 1 if partial else None,
        snapshot_timestamp=snapshot_ts,
        snapshot_source="guarded_backup_cli",
    )
    if bad_signature:
        doc["signature"] = "0" * 64
    loaded = load_deletion_witness(doc, KEY)
    assert loaded is not None
    return loaded


# ---------------------------------------------------------------------------
# Clinic business-archive exclusion (pure)
# ---------------------------------------------------------------------------


def test_clinic_archive_exclusion_guard_covers_seven_tables_and_operational_state():
    assert len(ASSISTANT_TABLES) == 7
    assert "ai_quota_windows" in OPERATIONAL_STATE_TABLES
    assert "ai_reservations" in OPERATIONAL_STATE_TABLES
    assert len(EXCLUDED_FROM_CLINIC_ARCHIVE) >= 11
    from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS

    assert not (set(ARCHIVE_COLUMNS) & EXCLUDED_FROM_CLINIC_ARCHIVE)


def test_archive_guard_rejects_excluded_sections_without_reading_content():
    clean = {"patients": [{"id": 1, "tenant_id": 7}]}
    assert_clinic_archive_excludes_transient_state(clean)
    with pytest.raises(RestoreBarrierError) as exc:
        assert_clinic_archive_excludes_transient_state(
            {**clean, "assistant_messages": [{"secret": "must-not-be-read"}]}
        )
    assert exc.value.code == "assistant_state_in_clinic_archive:1"


def test_clinic_archive_revisions_and_routes_stay_compatible():
    from backend.services.tenant_backup_config import supported_archive_revisions

    assert set(supported_archive_revisions("head")) == {
        "head", "20261229a001", "20261228a001", "20261226a007", "20261226a006", "20261226a005", "20261226a004", "20261226a003",
        "20261226a002", "20261226a001", "20261222b002", "d42a71e9bc83",
        "e82c19f5a406", "f17a93c60e24", "ab52d9c807a1", "bc78a10d932e",
        "e2b3c4d5e6f7", "8a9b0c1d2e3f", "9f1a2b3c4d5e", "b2c3d4e5f6a7",
        "c4d5e6f7a8b9", "d5e6f7a8b9c0", "e6f7a8b9c0d1", "d8e9f0a1b2c3",
        "e7f8a9b0c1d2",
    }
    from backend.main import app

    paths = {route.path for route in app.routes}
    assert "/api/v1/settings/backup/archive" in paths
    assert "/api/v1/settings/backup/preview" in paths
    assert "/api/v1/settings/backup/confirm" in paths


# ---------------------------------------------------------------------------
# Fail-closed barrier policy (pure)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "witness,window,source,expected_status,expected_code",
    [
        (None, _win(), "guarded_backup_cli", "DENIED", "deletion_witness_absent"),
        (None, None, "guarded_backup_cli", "PENDING", "recovery_window_unproven"),
        (None, _win(), "unknown-source", "DENIED", "unknown_restore_source"),
    ],
)
def test_barrier_absent_witness_window_or_source(witness, window, source, expected_status, expected_code):
    verdict = evaluate_infrastructure_restore_barrier(
        snapshot=_snapshot(source=source), witness=witness, recovery_window=window,
        conversations=[{"id": C1, "tenant_id": 1, "owner_user_id": 1}],
    )
    assert (verdict.status, verdict.reason_code) == (expected_status, expected_code)
    assert verdict.fail_closed
    assert not verdict.allow_exposure and not verdict.allow_confirmation
    assert verdict.expire_all_drafts is True


@pytest.mark.parametrize(
    "kwargs,expected_code",
    [
        ({"untrusted": True}, "deletion_witness_untrusted_source"),
        ({"bad_signature": True}, "deletion_witness_unverifiable"),
        ({"partial": True}, "deletion_witness_partial"),
        ({"stale": True}, "deletion_witness_stale"),
        ({"pre_snapshot": True}, "deletion_witness_entry_outside_coverage"),
    ],
)
def test_barrier_rejects_untrusted_partial_stale_and_non_post_snapshot_witnesses(kwargs, expected_code):
    snap = _snapshot()
    verdict = evaluate_infrastructure_restore_barrier(
        snapshot=snap,
        witness=_witness(snap.timestamp, **kwargs),
        recovery_window=_win(),
        conversations=[{"id": C1, "tenant_id": 1, "owner_user_id": 1}],
    )
    assert verdict.status == "DENIED"
    assert verdict.reason_code == expected_code
    assert verdict.fail_closed


def test_snapshot_own_tombstones_are_never_witness_evidence():
    snap = _snapshot()
    verdict = evaluate_infrastructure_restore_barrier(
        snapshot=snap,
        witness=None,  # only the snapshot's own tombstones exist
        recovery_window=_win(),
        conversations=[{"id": C2, "tenant_id": 1, "owner_user_id": 1}],
        tombstones=[{"tenant_id": 1, "owner_user_id": 1, "conversation_id": C2}],
    )
    assert verdict.status == "DENIED" and verdict.reason_code == "deletion_witness_absent"
    assert verdict.fail_closed


def test_barrier_verified_with_synthetic_evidence_applies_bounded_plan():
    snap = _snapshot()
    now = _utc()
    verdict = evaluate_infrastructure_restore_barrier(
        snapshot=snap,
        witness=_witness(snap.timestamp),
        recovery_window=_win(),
        conversations=[
            {"id": C1, "tenant_id": 1, "owner_user_id": 1,
             "expires_at": now + timedelta(days=10), "deleted_at": None},
            {"id": C2, "tenant_id": 1, "owner_user_id": 1,
             "expires_at": now + timedelta(days=10), "deleted_at": snap.timestamp + timedelta(hours=2)},
        ],
        tombstones=[{"tenant_id": 1, "owner_user_id": 1, "conversation_id": C2}],
        now=now,
    )
    assert verdict.status == "VERIFIED"
    assert verdict.allow_exposure and verdict.allow_confirmation and verdict.allow_activation
    assert verdict.purge_conversation_ids == frozenset({C2})
    assert verdict.quarantine_conversation_ids == frozenset({C1})
    assert verdict.expire_all_drafts is True


def test_tombstone_policy_keeps_ttl_indefinite_without_proven_bounds():
    pending = derive_tombstone_policy()
    assert pending.status.startswith("PENDING")
    assert pending.effective_ttl_days is None
    assert pending.live_conversation_persistence_approved is False
    assert pending.tombstone_purge_allowed is False

    conditional = derive_tombstone_policy(
        infra_backup_max_age_days=30, ops_margin_days=7
    )
    assert conditional.status == "CONDITIONAL_EXAMPLE_UNPROVEN_ENFORCEMENT"
    assert conditional.theoretical_min_ttl_days == 38  # design evidence only
    assert conditional.effective_ttl_days is None
    assert conditional.live_conversation_persistence_approved is False
    assert conditional.tombstone_purge_allowed is False

    bounded = derive_tombstone_policy(
        infra_backup_max_age_days=30, ops_margin_days=7,
        infra_age_gate_enforced=True, ops_margin_enforced=True,
        recovery_barrier_enforced=True,
    )
    assert bounded.status == "BOUNDED_AND_ENFORCED"
    assert bounded.effective_ttl_days == 38


def test_gate_record_authenticity_and_no_environment_bypass(monkeypatch, tmp_path):
    key = backup_key_from_environment()
    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    key = backup_key_from_environment()
    assert key == KEY

    snap = _snapshot()
    verdict = evaluate_infrastructure_restore_barrier(
        snapshot=snap, witness=None, recovery_window=_win(),
        conversations=[{"id": C1, "tenant_id": 1, "owner_user_id": 1}],
    )
    record = build_gate_record(snapshot=snap, verdict=verdict, raw_key=key)
    assert verify_gate_record(record, key)["status"] == "DENIED"
    tampered = dict(record, status="VERIFIED", allow_activation=True)
    assert verify_gate_record(tampered, key) is None

    gate_dir = tmp_path / "backups"
    gate_dir.mkdir()
    (gate_dir / "backup.assistant-gate.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("DENTIX_RESTORE_GATE_DIR", str(gate_dir))
    # Arbitrary environment hints cannot flip a verified outcome.
    monkeypatch.setenv("DENTIX_ASSISTANT_RESTORE_ALLOW", "1")
    monkeypatch.setenv("DENTIX_RECOVERY_RECONCILED", "true")
    assert initialize_assistant_restore_gate() == "denied"
    # A restart (re-evaluation) is stable.
    assert initialize_assistant_restore_gate() == "denied"

    # A synthetics-only VERIFIED record yields the verified startup state, but
    # never enables live persistence by itself.
    ok_verdict = evaluate_infrastructure_restore_barrier(
        snapshot=snap, witness=_witness(snap.timestamp), recovery_window=_win(),
        conversations=[{"id": C1, "tenant_id": 1, "owner_user_id": 1}],
    )
    ok_record = build_gate_record(snapshot=snap, verdict=ok_verdict, raw_key=key)
    (gate_dir / "backup.assistant-gate.json").write_text(json.dumps(ok_record), encoding="utf-8")
    assert initialize_assistant_restore_gate() == "restore_barrier_verified"


# ---------------------------------------------------------------------------
# Synthetic local PostgreSQL 14 rehearsal of the real CLI entry points
# ---------------------------------------------------------------------------


def _db_url(url: str, database: str) -> str:
    parsed = make_url(url)
    return parsed.set(database=database).render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def t037_pg():
    url = os.getenv("TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgres://")):
        pytest.skip("T037 rehearsal requires synthetic PostgreSQL via TEST_DATABASE_URL")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    created = []

    def drop_db(conn, name: str) -> None:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname=:name AND pid <> pg_backend_pid()"
            ),
            {"name": name},
        )
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))

    def create_db() -> str:
        name = f"dentix_t037_test_{uuid.uuid4().hex[:10]}"
        with admin.begin() as conn:
            drop_db(conn, name)
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        created.append(name)
        return _db_url(url, name)

    def new_source() -> str:
        """Create a fresh, fully seeded synthetic source database per rehearsal."""
        source_url = create_db()
        engine = create_engine(source_url)
        from backend import models
        models.Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('head')"))
        from sqlalchemy.orm import Session as SyncSession
        from backend import models as _m
        with SyncSession(engine) as session:
            tenant = _m.Tenant(name="Clinic T037")
            session.add(tenant)
            session.flush()
            owner = _m.User(username="t037_owner", hashed_password="x", tenant_id=tenant.id)
            session.add(owner)
            session.flush()
            patient = _m.Patient(name="Synthetic Patient", tenant_id=tenant.id)
            session.add(patient)
            session.flush()
            assert tenant.id == 1 and owner.id == 1 and patient.id == 1
            session.commit()
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO payments (id,patient_id,doctor_id,amount,notes,tenant_id) "
                "VALUES (1,1,1,123.45,'synthetic payment',1)"
            ))
            conn.execute(text(
                "INSERT INTO ai_quota_windows (id,tenant_id,local_date,start_utc,end_utc,timezone,"
                "reserved_count,consumed_count,uncertain_count,created_at,updated_at) "
                "VALUES (1,1,'2026-11-19','2026-11-19 00:00:00+00','2026-11-20 00:00:00+00',"
                "'UTC',1,7,0,:now,:now)"
            ), {"now": _utc()})
            for cid in (C1, C2):
                conn.execute(text(
                    "INSERT INTO assistant_conversations "
                    "(id,tenant_id,owner_user_id,kind,patient_id,expires_at,created_at,updated_at) "
                    "VALUES (:id,1,1,'patient',1,:exp,:now,:now)"
                ), {"id": cid, "exp": _utc(days=10), "now": _utc()})
                conn.execute(text(
                    "INSERT INTO assistant_messages "
                    "(id,conversation_id,tenant_id,author,encrypted_content,created_at,updated_at) "
                    "VALUES (:id,:cid,1,'user','synthetic-encrypted',:now,:now)"
                ), {"id": f"m-{cid}", "cid": cid, "now": _utc()})
                conn.execute(text(
                    "INSERT INTO assistant_action_drafts "
                    "(id,tenant_id,owner_user_id,conversation_id,action_id,step_index,tool_name,"
                    "tool_version,state,version,encrypted_parameters,payload_digest,"
                    "missing_fields_count,expires_at,created_at,updated_at) "
                    "VALUES (:id,1,1,:cid,:action,0,'clinical_note.write','1','ready',1,"
                    "'synthetic-encrypted',:digest,0,:exp,:now,:now)"
                ), {
                    "id": f"d-{cid}", "cid": cid, "action": f"a-{cid}",
                    "digest": "d" * 64, "exp": _utc(minutes=5), "now": _utc(),
                })
            conn.execute(text(
                "INSERT INTO assistant_deletion_records "
                "(id,tenant_id,owner_user_id,conversation_id,deleted_at) "
                "VALUES (:id,1,1,:cid,:at)"
            ), {"id": "tomb-C0", "cid": C0, "at": _utc(days=-5)})
            conn.execute(text(
                "INSERT INTO assistant_executions "
                "(id,tenant_id,owner_user_id,conversation_id,action_id,draft_version,tool_name,"
                "tool_version,idempotency_key_digest,payload_digest,state,started_at,created_at,updated_at) "
                "VALUES ('exec-1',1,1,:cid,'action-1',1,'clinical_note.write','1',"
                ":idem,:digest,'succeeded',:now,:now,:now)"
            ), {"cid": C1, "idem": "i" * 64, "digest": "p" * 64, "now": _utc()})
        engine.dispose()
        return source_url

    def post_snapshot_delete(source_url: str) -> None:
        """Simulate a user delete that the cold snapshot cannot know about."""
        engine2 = create_engine(source_url)
        with engine2.begin() as conn:
            conn.execute(text(
                "INSERT INTO assistant_deletion_records "
                "(id,tenant_id,owner_user_id,conversation_id,deleted_at) "
                "VALUES ('tomb-C2',1,1,:cid,:at) ON CONFLICT (id) DO NOTHING"
            ), {"cid": C2, "at": _utc()})
            conn.execute(text(
                "DELETE FROM assistant_messages WHERE conversation_id=:cid"
            ), {"cid": C2})
            conn.execute(text(
                "UPDATE assistant_conversations SET deleted_at=:at WHERE id=:cid"
            ), {"at": _utc(), "cid": C2})
        engine2.dispose()

    try:
        yield SimpleNamespace(new_source=new_source, admin=admin, created=created,
                              new_target=create_db, post_snapshot_delete=post_snapshot_delete)
    finally:
        with admin.begin() as conn:
            for name in created:
                drop_db(conn, name)
        admin.dispose()


def _rehearse(t037_pg, tmp_path, *, witness=None, window=None, post_delete=True):
    from scripts.ops.guarded_backup import create_backup
    import scripts.ops.guarded_restore as guarded_restore
    verify_and_restore = guarded_restore.verify_and_restore

    source_url = t037_pg.new_source()
    # Take the snapshot BEFORE the later delete so it is genuinely older.
    backup = create_backup(tmp_path / "backups", database_url=source_url)
    if post_delete:
        t037_pg.post_snapshot_delete(source_url)
    manifest_file = backup.parent / f"{backup.name.removesuffix('.dump.enc')}.manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    target_url = t037_pg.new_target()
    ok = verify_and_restore(
        backup, manifest_file, dry_run=False, database_url=target_url,
        deletion_witness=witness, recovery_window=window,
    )
    assert ok is True
    return backup, manifest, target_url, guarded_restore.LAST_BARRIER_VERDICT


def _query(target_url: str, sql: str, params=None):
    engine = create_engine(target_url)
    try:
        with engine.connect() as conn:
            return [dict(row) for row in conn.execute(text(sql), params or {}).mappings().all()]
    finally:
        engine.dispose()


def test_old_snapshot_restore_fails_closed_and_preserves_receipts(t037_pg, monkeypatch, tmp_path):
    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    monkeypatch.delenv("DENTIX_ASSISTANT_RESTORE_ALLOW", raising=False)

    backup, manifest, target, verdict = _rehearse(t037_pg, tmp_path)
    assert manifest["format_version"] == "2.1"
    assert verdict is not None and verdict.status in {"PENDING", "DENIED"}
    assert verdict.fail_closed and not verdict.allow_activation

    # Deleted chat and invalid drafts are never reachable: all restored
    # conversations are hidden and their temporary content is erased.
    assert all(row["deleted_at"] is not None for row in
               _query(target, "SELECT deleted_at FROM assistant_conversations"))
    assert _query(target, "SELECT id FROM assistant_messages") == []
    assert all(row["state"] == "expired" for row in
               _query(target, "SELECT state FROM assistant_action_drafts"))

    # Tombstones stay indefinite; receipts and accounting are untouched.
    # The cold snapshot cannot contain the tombstone written after it; that is
    # exactly why the barrier must quarantine rather than claim a later delete.
    tombstones = _query(target, "SELECT conversation_id, expires_at FROM assistant_deletion_records")
    assert {row["conversation_id"] for row in tombstones} == {C0}
    assert all(row["expires_at"] is None for row in tombstones)
    assert str(_query(target, "SELECT amount FROM payments")[0]["amount"]) == "123.45"
    assert _query(target, "SELECT consumed_count FROM ai_quota_windows") == [{"consumed_count": 7}]
    assert _query(target, "SELECT state FROM assistant_executions") == [{"state": "succeeded"}]

    # The signed gate record keeps the startup gate closed; env hints and a
    # restart cannot flip it.
    monkeypatch.setenv("DENTIX_RESTORE_GATE_DIR", str(backup.parent))
    assert initialize_assistant_restore_gate() in {"pending", "denied"}
    assert initialize_assistant_restore_gate() in {"pending", "denied"}


@pytest.mark.asyncio
async def test_clinic_archive_round_trip_excludes_assistant_state_and_keeps_quota(t037_pg):
    """Real export/import service path against synthetic PostgreSQL."""
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy import select
    from backend.database import RlsContext
    from rls.rls_session import AsyncRlsSession
    from backend.models.assistant import (
        AssistantConversation, AssistantMessage, AssistantActionDraft,
        AssistantDeletionRecord,
    )
    from backend.models.ai_accounting import AIQuotaWindow
    from backend.services.tenant_archive_export import export_clinic_archive_data
    from backend.services.assistant_restore_barrier import (
        detach_assistant_context_for_clinic_restore,
    )

    source = t037_pg.new_source()
    engine = create_async_engine(source.replace("postgresql://", "postgresql+asyncpg://"))
    Session = async_sessionmaker(engine, class_=AsyncRlsSession, expire_on_commit=False)
    try:
        async with Session(context=RlsContext(tenant_id=1)) as db:
            # Give the historical execution receipt explicit patient authority
            # so the refusal below must preserve it verbatim.
            await db.execute(text(
                "UPDATE assistant_executions SET patient_id=1 "
                "WHERE tenant_id=1 AND id='exec-1'"
            ))
            await db.commit()
            before_conv = (await db.execute(select(AssistantConversation))).scalars().all()
            before_msg = (await db.execute(select(AssistantMessage))).scalars().all()
            before_draft = (await db.execute(select(AssistantActionDraft))).scalars().all()
            before_tomb = (await db.execute(select(AssistantDeletionRecord))).scalars().all()
            before_quota = (await db.execute(select(AIQuotaWindow))).scalars().all()

            payload = await export_clinic_archive_data(db, tenant_id=1, validate_restore=False)
            data = payload["data"]
            assert "payments" in data and "patients" in data
            assert not (set(data) & EXCLUDED_FROM_CLINIC_ARCHIVE)

            # This tenant still has patient-bound assistant context. T006
            # requires reselection (or a verified stable identity) and forbids
            # archive-ID remapping of live context; this schema has no
            # full-provenance column.  The barrier must therefore refuse
            # atomically instead of reclassifying history as general chat or
            # clearing receipt authority.  This is the same tenant-scoped hook
            # that run_confirmed_restore invokes before replacing business rows.
            with pytest.raises(RestoreBarrierError) as exc:
                await detach_assistant_context_for_clinic_restore(db, tenant_id=1)
            assert exc.value.code.startswith("patient_context_requires_reselection:")
            await db.rollback()
            db.expire_all()

            after_conv = (await db.execute(select(AssistantConversation))).scalars().all()
            after_msg = (await db.execute(select(AssistantMessage))).scalars().all()
            after_draft = (await db.execute(select(AssistantActionDraft))).scalars().all()
            after_tomb = (await db.execute(select(AssistantDeletionRecord))).scalars().all()
            after_quota = (await db.execute(select(AIQuotaWindow))).scalars().all()
            assert {c.id for c in after_conv} == {c.id for c in before_conv}
            # Patient history stays patient-bound and never becomes general chat.
            assert all(c.kind == "patient" and c.patient_id == 1 for c in after_conv)
            assert all(d.state == "ready" for d in after_draft)
            assert {m.id for m in after_msg} == {m.id for m in before_msg}
            assert {d.id for d in after_draft} == {d.id for d in before_draft}
            assert {t.conversation_id for t in after_tomb} == {t.conversation_id for t in before_tomb}
            assert {q.consumed_count for q in after_quota} == {q.consumed_count for q in before_quota}
            # Historical receipt authority is preserved verbatim.
            receipt_patient = (await db.execute(text(
                "SELECT patient_id FROM assistant_executions WHERE tenant_id=1 AND id='exec-1'"
            ))).scalar_one()
            assert receipt_patient == 1
    finally:
        await engine.dispose()


def test_verified_rehearsal_applies_tombstones_without_touching_receipts(t037_pg, monkeypatch, tmp_path):
    """Design evidence only: synthetic witness/proof exercise the positive path.

    The witness is signed locally for the rehearsal, so VERIFIED here proves the
    verification/replay mechanics, NOT a production trust anchor.  The deletion
    is genuinely post-snapshot: its timestamp is derived from the signed backup
    manifest time and lies inside the declared coverage interval.
    """
    from scripts.ops.guarded_backup import create_backup
    import scripts.ops.guarded_restore as guarded_restore

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    source = t037_pg.new_source()
    backup = create_backup(tmp_path / "backups", database_url=source)
    t037_pg.post_snapshot_delete(source)
    manifest_file = backup.parent / f"{backup.name.removesuffix('.dump.enc')}.manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    snap_ts = datetime.strptime(manifest["timestamp"], "%Y%m%d_%H%M%SZ").replace(tzinfo=timezone.utc)
    # Bind the witness to the REAL restore target so the CLI's target-binding
    # check is exercised rather than bypassed.
    target = t037_pg.new_target()
    target_engine = create_engine(target)
    try:
        with target_engine.connect() as connection:
            actual_target = target_fingerprint(connection)
    finally:
        target_engine.dispose()
    witness_doc = build_deletion_witness_document(
        entries=[{
            "tenant_id": 1, "owner_user_id": 1, "conversation_id": C2,
            "deleted_at": (snap_ts + timedelta(seconds=1)).isoformat(),
        }],
        coverage_start=snap_ts - timedelta(days=1),
        coverage_end=snap_ts + timedelta(seconds=30),
        raw_key=KEY,
        snapshot_sha256=manifest["sha256"],
        snapshot_timestamp=snap_ts,
        snapshot_source=manifest["source"],
        installation_id="local-rehearsal-installation",
        target_fingerprint=actual_target,
    )
    witness = load_deletion_witness(witness_doc, KEY)
    window = load_recovery_window_proof(build_recovery_window_proof_document(
        infra_backup_max_age_days=30, ops_margin_days=7,
        policy_reference="ops-doc:synthetic-rehearsal", raw_key=KEY,
    ), KEY)
    assert guarded_restore.verify_and_restore(
        backup, manifest_file, dry_run=False, database_url=target,
        deletion_witness=witness, recovery_window=window,
    ) is True
    verdict = guarded_restore.LAST_BARRIER_VERDICT
    assert verdict is not None and verdict.status == "VERIFIED"
    assert verdict.allow_activation

    restored = {
        row["id"]: row["deleted_at"]
        for row in _query(target, "SELECT id, deleted_at FROM assistant_conversations")
    }
    assert C1 in restored and restored[C1] is None  # valid chat retained
    assert C2 in restored and restored[C2] is not None  # evidence-backed delete re-applied (hidden)
    assert {row["id"] for row in _query(target, "SELECT id FROM assistant_messages")} == {f"m-{C1}"}
    assert all(row["state"] == "expired" for row in
               _query(target, "SELECT state FROM assistant_action_drafts"))  # no old executable draft
    # The external witness proves the later C2 delete and its marker is replayed
    # durably with indefinite retention; the cold snapshot only carried C0.
    tombstones = _query(
        target,
        "SELECT conversation_id, owner_user_id, safe_reason, expires_at "
        "FROM assistant_deletion_records",
    )
    assert {row["conversation_id"] for row in tombstones} == {C0, C2}
    replayed = [row for row in tombstones if row["conversation_id"] == C2]
    assert len(replayed) == 1 and replayed[0]["owner_user_id"] == 1
    assert replayed[0]["safe_reason"] == "backup_reapply"
    assert all(row["expires_at"] is None for row in tombstones)
    assert str(_query(target, "SELECT amount FROM payments")[0]["amount"]) == "123.45"
    assert _query(target, "SELECT consumed_count FROM ai_quota_windows") == [{"consumed_count": 7}]
    assert _query(target, "SELECT state FROM assistant_executions") == [{"state": "succeeded"}]


# ---------------------------------------------------------------------------
# R1 corrections: bounded witness validation, signed bindings, durable replay,
# enforced request gate and durable target-bound marker.
# ---------------------------------------------------------------------------


def _signed_witness(snap_ts, now, *, deleted_after_snapshot=timedelta(seconds=1), **doc_overrides):
    """Build a fully valid synthetic witness, then override signed fields."""
    entries_override = doc_overrides.pop("entries", None)
    doc = build_deletion_witness_document(
        entries=entries_override if entries_override is not None else [{
            "tenant_id": 1, "owner_user_id": 1, "conversation_id": C2,
            "deleted_at": (snap_ts + deleted_after_snapshot).isoformat(),
        }],
        coverage_start=snap_ts - timedelta(days=1),
        coverage_end=now + timedelta(seconds=30),
        raw_key=KEY,
        snapshot_sha256="a" * 64,
        snapshot_timestamp=snap_ts,
        snapshot_source="guarded_backup_cli",
    )
    doc.update(doc_overrides)
    if entries_override is not None:
        ordered = sorted(
            doc["entries"], key=lambda item: (item["tenant_id"], item["conversation_id"])
        )
        doc["entries"] = ordered
        identity_material = "|".join(
            f"{e['tenant_id']}:{e['owner_user_id']}:{e['conversation_id']}:{e['deleted_at']}"
            for e in ordered
        )
        doc["entries_digest"] = hashlib.sha256(identity_material.encode("utf-8")).hexdigest()
        doc["entry_count"] = len(ordered)
    payload = {key: value for key, value in doc.items() if key != "signature"}
    doc["signature"] = hmac.new(
        domain_key(KEY, WITNESS_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    loaded = load_deletion_witness(doc, KEY)
    assert loaded is not None
    return loaded


def _verdict_for(witness, *, snap=None, window=None, now=None, **kwargs):
    snap = snap or _snapshot()
    return evaluate_infrastructure_restore_barrier(
        snapshot=snap, witness=witness, recovery_window=window or _win(),
        conversations=[{"id": C1, "tenant_id": 1, "owner_user_id": 1}], now=now or _utc(),
        **kwargs,
    )


@pytest.mark.parametrize(
    "mutate,expected_code",
    [
        ({"coverage_start": "2030-01-01T00:00:00+00:00"}, "deletion_witness_interval_invalid"),
        ({"coverage_end": "2030-01-01T00:00:00+00:00"}, "deletion_witness_interval_future"),
        ({"snapshot_sha256": "b" * 64}, "deletion_witness_snapshot_binding_invalid"),
        ({"installation_id": ""}, "deletion_witness_installation_binding_missing"),
        ({"target_fingerprint": "wrong-target"}, "deletion_witness_target_binding_invalid"),
    ],
)
def test_witness_rejects_invalid_interval_timestamp_and_bindings(mutate, expected_code):
    now = _utc()
    snap = _snapshot(now - timedelta(days=2))
    witness = _signed_witness(snap.timestamp, now, **mutate)
    verdict = _verdict_for(
        witness, snap=snap, now=now, expected_target_fingerprint="right-target"
    )
    assert verdict.status == "DENIED" and verdict.reason_code == expected_code
    assert verdict.fail_closed


def test_witness_rejects_inverted_interval_and_missing_declared_count():
    now = _utc()
    snap = _snapshot(now - timedelta(days=2))
    inverted = _signed_witness(
        snap.timestamp, now,
        coverage_start=(snap.timestamp + timedelta(days=1)).isoformat(),
        coverage_end=snap.timestamp.isoformat(),
    )
    verdict = _verdict_for(inverted, snap=snap, now=now)
    assert verdict.reason_code == "deletion_witness_interval_invalid"

    doc = build_deletion_witness_document(
        entries=[{
            "tenant_id": 1, "owner_user_id": 1, "conversation_id": C2,
            "deleted_at": (snap.timestamp + timedelta(seconds=1)).isoformat(),
        }],
        coverage_start=snap.timestamp - timedelta(days=1),
        coverage_end=snap.timestamp + timedelta(seconds=30),
        raw_key=KEY, snapshot_sha256=snap.artifact_sha256,
    )
    doc.pop("entry_count")
    payload = {k: v for k, v in doc.items() if k != "signature"}
    doc["signature"] = hmac.new(
        domain_key(KEY, WITNESS_HMAC_DOMAIN), _canonical(payload), hashlib.sha256
    ).hexdigest()
    witness = load_deletion_witness(doc, KEY)
    assert witness is not None and witness.declared_entry_count is None
    verdict = _verdict_for(witness, snap=snap, now=now)
    assert verdict.reason_code == "deletion_witness_partial"
    assert verdict.fail_closed


def test_witness_rejects_inconsistent_owner_tenant_and_future_entry():
    now = _utc()
    snap = _snapshot(now - timedelta(days=2))
    bad_owner = _signed_witness(
        snap.timestamp, now,
        entries=[{
            "tenant_id": 1, "owner_user_id": 0, "conversation_id": C2,
            "deleted_at": (snap.timestamp + timedelta(seconds=1)).isoformat(),
        }],
    )
    assert _verdict_for(bad_owner, snap=snap, now=now).reason_code == (
        "deletion_witness_entry_identity_invalid"
    )
    future = _signed_witness(
        snap.timestamp, now, deleted_after_snapshot=timedelta(days=3)
    )
    assert _verdict_for(future, snap=snap, now=now).reason_code == (
        "deletion_witness_entry_outside_coverage"
    )


def test_operator_booleans_without_authenticated_policy_evidence_cannot_verify():
    """A signed-but-self-declared list or editable operator JSON is not proof."""
    now = _utc()
    snap = _snapshot(now - timedelta(days=2))
    witness = _signed_witness(snap.timestamp, now)
    unsigned_window = load_recovery_window_proof({
        "infra_backup_max_age_days": 30, "ops_margin_days": 7,
        "enforced": True, "policy_reference": "ops-doc:unsigned",
    }, KEY)
    assert unsigned_window is not None and unsigned_window.signature_valid is False
    assert _verdict_for(witness, snap=snap, now=now, window=unsigned_window).fail_closed
    # A tampered signed bound is equally insufficient.
    tampered = build_recovery_window_proof_document(
        infra_backup_max_age_days=30, ops_margin_days=7,
        policy_reference="ops-doc:synthetic", raw_key=KEY,
    )
    tampered["infra_backup_max_age_days"] = 36500
    bad_window = load_recovery_window_proof(tampered, KEY)
    assert bad_window is not None and bad_window.signature_valid is False
    assert _verdict_for(witness, snap=snap, now=now, window=bad_window).fail_closed


def test_verified_requires_authentic_snapshot_and_policy_evidence_only():
    """Positive synthetic verdict is design evidence; live gate stays pending."""
    now = _utc()
    snap = _snapshot(now - timedelta(days=2))
    witness = _signed_witness(snap.timestamp, now)
    verdict = _verdict_for(witness, snap=snap, now=now)
    assert verdict.status == "VERIFIED"
    from backend.services.assistant_restore_barrier import derive_tombstone_policy

    local_policy = derive_tombstone_policy()
    assert local_policy.live_conversation_persistence_approved is False
    assert local_policy.effective_ttl_days is None
    assert local_policy.tombstone_purge_allowed is False


@pytest.mark.asyncio
async def test_enforced_request_gate_blocks_assistant_routes_when_closed():
    from fastapi import HTTPException
    from backend.services.assistant_restore_admission import (
        require_assistant_restore_gate,
    )

    for closed in ("denied", "pending", "unexpected-state"):
        request = SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(assistant_restore_gate=closed)
        ))
        with pytest.raises(HTTPException) as exc:
            await require_assistant_restore_gate(request)
        assert exc.value.status_code == 409
        assert exc.value.detail == "ASSISTANT_RESTORE_GATE_CLOSED"
    for open_state in ("not_restored", "restore_barrier_verified"):
        request = SimpleNamespace(app=SimpleNamespace(
            state=SimpleNamespace(assistant_restore_gate=open_state)
        ))
        assert await require_assistant_restore_gate(request) is None

    from backend.routers import ai, assistant_actions, assistant_conversations

    for module in (ai, assistant_actions, assistant_conversations):
        assert any(
            getattr(dep, "dependency", None) is require_assistant_restore_gate
            for dep in module.router.dependencies
        )

    # HTTP-level proof: a real request through a route carrying the dependency
    # is refused while the gate is closed, and served when it is open.
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    probe_app = FastAPI()

    @probe_app.get("/probe", dependencies=[Depends(require_assistant_restore_gate)])
    def probe():
        return {"ok": True}

    probe_app.state.assistant_restore_gate = "denied"
    with TestClient(probe_app) as client:
        response = client.get("/probe")
    assert response.status_code == 409
    assert response.json()["detail"] == "ASSISTANT_RESTORE_GATE_CLOSED"
    probe_app.state.assistant_restore_gate = "restore_barrier_verified"
    with TestClient(probe_app) as client:
        assert client.get("/probe").status_code == 200


def test_durable_closed_marker_survives_restart_and_missing_gate_file(monkeypatch, tmp_path):
    """A CLOSED target marker blocks admission even with no signed gate file."""
    from backend.services.assistant_restore_admission import (
        compute_assistant_admission_state,
    )

    monkeypatch.delenv("DENTIX_BACKUP_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    empty_dir = tmp_path / "no-gate-file"
    empty_dir.mkdir()
    # A file-backed SQLite target gives a stable, unique target fingerprint;
    # no database object is created for the marker.
    engine = create_engine(f"sqlite:///{tmp_path / 'target.db'}")
    try:
        with engine.begin() as connection:
            target = target_fingerprint(connection)
            install_closed_restore_marker(
                connection, target=target, snapshot_sha256="a" * 64
            )
        def factory():
            return engine.connect()

        assert compute_assistant_admission_state(
            gate_dir=str(empty_dir), connection_factory=factory
        ) == "denied"
        with engine.connect() as connection:
            marker = read_restore_marker(connection)
        assert marker is not None and marker["status"] == "CLOSED"
        assert marker["target_fingerprint"] == target

        with engine.begin() as connection:
            mark_restore_marker_verified(
                connection, target=target, snapshot_sha256="a" * 64
            )
        # VERIFIED marker with no matching gate record stays closed.
        assert compute_assistant_admission_state(
            gate_dir=str(empty_dir), connection_factory=factory
        ) == "denied"

        # A different target has no marker -> ordinary no-restore state.
        other = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
        try:
            assert compute_assistant_admission_state(
                gate_dir=str(empty_dir), connection_factory=other.connect
            ) == "not_restored"
        finally:
            other.dispose()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_clinic_archive_supported_rehearsal_and_unsafe_dependency_failure(t037_pg):
    """Supported clinic restore with clean state; unsafe patient context fails
    closed atomically and a sibling tenant is never affected."""
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy import select
    from backend.database import RlsContext
    from rls.rls_session import AsyncRlsSession
    from backend import models as _m
    from backend.models.ai_accounting import AIQuotaWindow
    from backend.services.tenant_archive_export import export_clinic_archive_data
    from backend.services.tenant_archive_import import replace_clinic_business_data
    from backend.services.tenant_archive_identity import resolve_staff_mapping
    from backend.services.assistant_restore_barrier import (
        detach_assistant_context_for_clinic_restore,
    )

    source = t037_pg.new_source()
    sync_engine = create_engine(source)
    try:
        from sqlalchemy.orm import Session as SyncSession
        with SyncSession(sync_engine) as session:
            tenant2 = _m.Tenant(name="Clinic T037 sibling")
            session.add(tenant2)
            session.flush()
            owner2 = _m.User(
                username="t037_sibling_owner", hashed_password="x", tenant_id=tenant2.id
            )
            session.add(owner2)
            session.flush()
            patient2 = _m.Patient(name="Sibling patient", tenant_id=tenant2.id)
            session.add(patient2)
            session.flush()
            session.add(_m.assistant.AssistantConversation(
                id="c-t037-sibling", tenant_id=tenant2.id, owner_user_id=owner2.id,
                kind="patient", patient_id=patient2.id, expires_at=_utc(days=10),
            ))
            # Make tenant 1 genuinely clean: no patient-bound assistant context.
            session.execute(text(
                "UPDATE assistant_conversations SET patient_id=NULL, kind='general' "
                "WHERE tenant_id=1"
            ))
            session.execute(text(
                "UPDATE assistant_action_drafts SET patient_id=NULL, care_session_id=NULL "
                "WHERE tenant_id=1"
            ))
            session.execute(text(
                "UPDATE assistant_executions SET patient_id=NULL, care_session_id=NULL "
                "WHERE tenant_id=1"
            ))
            session.commit()
            sibling_tenant_id = tenant2.id
    finally:
        sync_engine.dispose()

    engine = create_async_engine(source.replace("postgresql://", "postgresql+asyncpg://"))
    Session = async_sessionmaker(engine, class_=AsyncRlsSession, expire_on_commit=False)
    try:
        async with Session(context=RlsContext(tenant_id=1)) as db:
            payload = await export_clinic_archive_data(db, tenant_id=1, validate_restore=False)
            data = payload["data"]
            assert "payments" in data and "patients" in data
            assert not (set(data) & EXCLUDED_FROM_CLINIC_ARCHIVE)
            before_convs = {
                c.id for c in (await db.execute(select(_m.assistant.AssistantConversation))).scalars()
            }
            before_quota = {
                q.consumed_count for q in
                (await db.execute(select(AIQuotaWindow))).scalars()
            }
            assert await detach_assistant_context_for_clinic_restore(db, tenant_id=1) == 1
            staff_mapping = await resolve_staff_mapping(db, 1, data["staff_references"])
            await replace_clinic_business_data(
                db, tenant_id=1, data=data, staff_mapping=staff_mapping,
                missing_sections=(),
            )
            await db.commit()
            db.expire_all()
            after_convs = {
                c.id for c in (await db.execute(select(_m.assistant.AssistantConversation))).scalars()
            }
            after_quota = {
                q.consumed_count for q in
                (await db.execute(select(AIQuotaWindow))).scalars()
            }
            assert after_convs == before_convs
            assert after_quota == before_quota
            assert str((await db.execute(text(
                "SELECT amount FROM payments WHERE tenant_id=1"
            ))).scalar_one()) == "123.45"

        async with Session(context=RlsContext(tenant_id=1)) as db:
            patient_id = (await db.execute(text(
                "SELECT id FROM patients WHERE tenant_id=1 LIMIT 1"
            ))).scalar_one()
            await db.execute(text(
                "UPDATE assistant_conversations SET kind='patient', patient_id=:pid "
                "WHERE tenant_id=1 AND id=:cid"
            ), {"pid": patient_id, "cid": C1})
            await db.commit()
        async with Session(context=RlsContext(tenant_id=1)) as db:
            with pytest.raises(RestoreBarrierError) as exc:
                await detach_assistant_context_for_clinic_restore(db, tenant_id=1)
            assert exc.value.code.startswith("patient_context_requires_reselection:")
            await db.rollback()
            assert (await db.execute(text(
                "SELECT patient_id FROM assistant_conversations "
                "WHERE tenant_id=1 AND id=:cid"
            ), {"cid": C1})).scalar_one() == patient_id

        async with Session(context=RlsContext(tenant_id=sibling_tenant_id)) as db:
            kind = (await db.execute(text(
                "SELECT kind FROM assistant_conversations "
                "WHERE tenant_id=:tid AND id='c-t037-sibling'"
            ), {"tid": sibling_tenant_id})).scalar_one()
            assert kind == "patient"
    finally:
        await engine.dispose()


def test_replayed_witness_marker_persists_across_new_connection(t037_pg, monkeypatch, tmp_path):
    """The replayed C2 marker is durable and visible to a later snapshot/restart."""
    from scripts.ops.guarded_backup import create_backup
    import scripts.ops.guarded_restore as guarded_restore

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    source = t037_pg.new_source()
    backup = create_backup(tmp_path / "backups", database_url=source)
    t037_pg.post_snapshot_delete(source)
    manifest_file = backup.parent / f"{backup.name.removesuffix('.dump.enc')}.manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    snap_ts = datetime.strptime(manifest["timestamp"], "%Y%m%d_%H%M%SZ").replace(tzinfo=timezone.utc)
    target = t037_pg.new_target()
    target_engine = create_engine(target)
    try:
        with target_engine.connect() as connection:
            actual_target = target_fingerprint(connection)
    finally:
        target_engine.dispose()
    witness = load_deletion_witness(build_deletion_witness_document(
        entries=[{
            "tenant_id": 1, "owner_user_id": 1, "conversation_id": C2,
            "deleted_at": (snap_ts + timedelta(seconds=1)).isoformat(),
        }],
        coverage_start=snap_ts - timedelta(days=1),
        coverage_end=snap_ts + timedelta(seconds=30),
        raw_key=KEY, snapshot_sha256=manifest["sha256"],
        snapshot_timestamp=snap_ts, snapshot_source=manifest["source"],
        installation_id="local-rehearsal-installation", target_fingerprint=actual_target,
    ), KEY)
    window = load_recovery_window_proof(build_recovery_window_proof_document(
        infra_backup_max_age_days=30, ops_margin_days=7,
        policy_reference="ops-doc:synthetic-rehearsal", raw_key=KEY,
    ), KEY)
    assert guarded_restore.verify_and_restore(
        backup, manifest_file, dry_run=False, database_url=target,
        deletion_witness=witness, recovery_window=window,
    ) is True
    with create_engine(target).begin() as connection:
        marker = read_restore_marker(connection)
    assert marker is not None and marker["status"] == "VERIFIED"
    markers = _query(
        target,
        "SELECT tenant_id, owner_user_id, conversation_id, safe_reason, expires_at "
        "FROM assistant_deletion_records WHERE conversation_id=:cid",
        {"cid": C2},
    )
    assert len(markers) == 1
    assert (markers[0]["tenant_id"], markers[0]["owner_user_id"]) == (1, 1)
    assert markers[0]["safe_reason"] == "backup_reapply"
    assert markers[0]["expires_at"] is None


# ---------------------------------------------------------------------------
# R3: exact binding, stray-evidence isolation and preflight-before-mutation.
# ---------------------------------------------------------------------------


def _admission_state(gate_dir: str, engine):
    from backend.services.assistant_restore_admission import compute_assistant_admission_state
    return compute_assistant_admission_state(
        gate_dir=gate_dir, connection_factory=engine.connect
    )


def test_stray_evidence_for_other_target_does_not_deny_a_clean_db(monkeypatch, tmp_path):
    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    gate_dir = tmp_path / "gate"
    gate_dir.mkdir()
    verified = RestoreBarrierVerdict(
        status="VERIFIED", reason_code="synthetic", allow_activation=True
    )
    stray = build_gate_record(
        snapshot=_snapshot(), verdict=verified, raw_key=KEY,
        target_fingerprint="a-different-target", installation_id="other-installation",
    )
    (gate_dir / "stray.assistant-gate.json").write_text(json.dumps(stray))

    engine = create_engine(f"sqlite:///{tmp_path / 'clean-target.db'}")
    try:
        with engine.begin() as connection:
            target = target_fingerprint(connection)
        # No marker + stray record for another target -> clean no-restore state.
        assert _admission_state(str(gate_dir), engine) == "not_restored"

        # A CLOSED marker for this target stays closed even with a matching-looking
        # gate file, and stays closed after that wrong/unmatched file is removed.
        with engine.begin() as connection:
            install_closed_restore_marker(
                connection, target=target, snapshot_sha256="a" * 64
            )
        wrong = build_gate_record(
            snapshot=_snapshot(), verdict=verified, raw_key=KEY,
            target_fingerprint=target, installation_id="other-installation",
        )
        wrong_file = gate_dir / "wrong.assistant-gate.json"
        wrong_file.write_text(json.dumps(wrong))
        assert _admission_state(str(gate_dir), engine) == "denied"
        wrong_file.unlink()
        assert _admission_state(str(gate_dir), engine) == "denied"
    finally:
        engine.dispose()


def test_earlier_signed_file_for_same_target_cannot_unlock_later_attempt(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    gate_dir = tmp_path / "gate"
    gate_dir.mkdir()
    engine = create_engine(f"sqlite:///{tmp_path / 'attempt-target.db'}")
    try:
        with engine.begin() as connection:
            target = target_fingerprint(connection)
            install_closed_restore_marker(
                connection, target=target, snapshot_sha256="a" * 64,
                installation_id="inst", restore_attempt_id="attempt-2",
            )
            mark_restore_marker_verified(
                connection, target=target, snapshot_sha256="a" * 64,
                installation_id="inst", restore_attempt_id="attempt-2",
            )
        verdict = RestoreBarrierVerdict(
            status="VERIFIED", reason_code="synthetic", allow_activation=True
        )
        earlier = build_gate_record(
            snapshot=_snapshot(), verdict=verdict, raw_key=KEY,
            target_fingerprint=target, installation_id="inst",
            restore_attempt_id="attempt-1", now=_utc(days=-1),
        )
        (gate_dir / "earlier.assistant-gate.json").write_text(json.dumps(earlier))
        assert _admission_state(str(gate_dir), engine) == "denied"

        current = build_gate_record(
            snapshot=_snapshot(), verdict=verdict, raw_key=KEY,
            target_fingerprint=target, installation_id="inst",
            restore_attempt_id="attempt-2", now=_utc(),
        )
        (gate_dir / "current.assistant-gate.json").write_text(json.dumps(current))
        assert _admission_state(str(gate_dir), engine) == "restore_barrier_verified"
    finally:
        engine.dispose()


def test_wrong_engine_target_refused_before_any_guard_mutation(
    t037_pg, monkeypatch, tmp_path,
):
    from scripts.ops.guarded_backup import create_backup
    import scripts.ops.guarded_restore as guarded_restore

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    backup = create_backup(tmp_path / "backups", database_url=t037_pg.new_source())
    manifest = Path(str(backup).removesuffix(".dump.enc") + ".manifest.json")
    assert json.loads(manifest.read_text())["database_engine"] == "postgresql"

    sqlite_target = f"sqlite:///{tmp_path / 'wrong-engine-test.db'}"
    assert guarded_restore.verify_and_restore(
        backup, manifest, dry_run=False, database_url=sqlite_target
    ) is False
    engine = create_engine(sqlite_target)
    try:
        with engine.connect() as connection:
            assert read_restore_marker(connection) is None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# R4 (R3 correction): actual publication boundary, genuine PG failure,
# interprocess serialization, sidecar independence and async-safe admission.
# ---------------------------------------------------------------------------


def test_genuine_pg_transaction_error_never_publishes_restored_state(
    t037_pg, monkeypatch, tmp_path,
):
    """A real PostgreSQL error inside the reconcile transaction is fail-closed.

    The atomic boundary means a failure before publication leaves the guarded
    target untouched (not a committed-but-hidden restore), and no staging
    database is leaked.
    """
    from scripts.ops import guarded_restore
    from scripts.ops.guarded_backup import create_backup

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    backup = create_backup(tmp_path / "backups", database_url=t037_pg.new_source())
    manifest_file = Path(str(backup).removesuffix(".dump.enc") + ".manifest.json")
    target = t037_pg.new_target()

    def genuine_pg_error(connection, verdict, **kwargs):
        # Executed on the real staging connection: PostgreSQL raises a genuine
        # division_by_zero error (SQLSTATE 22012), not a Python sentinel.
        connection.execute(text("SELECT 1/0"))

    monkeypatch.setattr(guarded_restore, "apply_verdict_to_connection", genuine_pg_error)
    assert guarded_restore.verify_and_restore(
        backup, manifest_file, dry_run=False, database_url=target,
    ) is False

    engine = create_engine(target)
    try:
        if sa_inspect(engine).has_table("assistant_conversations"):
            assert _query(target, "SELECT id FROM assistant_conversations WHERE deleted_at IS NULL") == []
        else:
            # No table means the target was never published at all.
            assert engine.connect() is not None
    finally:
        engine.dispose()
    with t037_pg.admin.connect() as admin:
        leaked = [
            row[0] for row in admin.execute(text(
                "SELECT datname FROM pg_database WHERE datname LIKE 'dentix_t037_stage_%'"
            ))
        ]
    assert leaked == []


def test_publication_survives_loss_or_corruption_of_every_optional_sidecar(
    t037_pg, monkeypatch, tmp_path,
):
    """No optional file can make the destination serve unreconciled rows.

    The marker and signed gate record now *transport gate state* only; the
    publication boundary is the atomic, reconciled staging copy.  Losing or
    corrupting either sidecar can never reintroduce active restored content,
    and a fresh admission call observes the real destination state.
    """
    from backend.services.assistant_restore_admission import compute_assistant_admission_state

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    marker_dir = tmp_path / "markers"
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(marker_dir))
    backup, manifest, target, verdict = _rehearse(t037_pg, tmp_path)  # PENDING, no witness
    assert verdict is not None and verdict.status in {"PENDING", "DENIED"}

    engine = create_engine(target)
    gate_dir = backup.parent
    try:
        # CLI success corresponds exactly to what the destination can serve.
        assert _query(target, "SELECT id FROM assistant_conversations WHERE deleted_at IS NULL") == []
        before = compute_assistant_admission_state(
            gate_dir=str(gate_dir), connection_factory=engine.connect,
        )
        assert before in {"denied", "pending"}

        markers = list(marker_dir.glob("*.assistant-restore-marker.json"))
        gates = list(gate_dir.glob("*.assistant-gate.json"))
        assert markers and gates

        for sidecar in markers:            # corrupt every marker sidecar
            sidecar.write_text("{", encoding="utf-8")
        for sidecar in gates:              # delete every signed gate record
            sidecar.unlink()
        after = compute_assistant_admission_state(
            gate_dir=str(gate_dir), connection_factory=engine.connect,
        )
        # A fresh admission path still cannot observe active restored content.
        assert _query(target, "SELECT id FROM assistant_conversations WHERE deleted_at IS NULL") == []
        assert not (after == "restore_barrier_verified")
    finally:
        engine.dispose()


def test_concurrent_guarded_restores_serialize_on_the_target(
    t037_pg, monkeypatch, tmp_path,
):
    """Two simultaneous restores cannot both cross the empty-target boundary.

    Serialization uses a PostgreSQL session advisory lock on the real target,
    so separate threads (and thus separate processes/workers) contend exactly
    as they would through independent database sessions.
    """
    from scripts.ops import guarded_restore
    from scripts.ops.guarded_backup import create_backup

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    backup = create_backup(tmp_path / "backups", database_url=t037_pg.new_source())
    manifest_file = Path(str(backup).removesuffix(".dump.enc") + ".manifest.json")
    target = t037_pg.new_target()
    gate = threading.Barrier(2)

    def attempt():
        gate.wait(timeout=30)
        return guarded_restore.verify_and_restore(
            backup, manifest_file, dry_run=False, database_url=target,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(results) == [False, True]  # first publishes, loser is refused
    assert _query(target, "SELECT id FROM assistant_conversations WHERE deleted_at IS NULL") == []


def test_live_request_outcome_matches_published_destination_state(
    t037_pg, monkeypatch, tmp_path,
):
    """A real request on an already-running worker refuses after a real restore.

    The app-level cached value is deliberately left at a stale OPEN value: the
    dependency must recheck the destination and return 409 while the published
    state is CLOSED, matching the physically stripped rows.
    """
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from backend.services import assistant_restore_admission as admission
    from scripts.ops import guarded_restore
    from scripts.ops.guarded_backup import create_backup

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    backup = create_backup(tmp_path / "backups", database_url=t037_pg.new_source())
    manifest_file = Path(str(backup).removesuffix(".dump.enc") + ".manifest.json")
    target = t037_pg.new_target()
    assert guarded_restore.verify_and_restore(
        backup, manifest_file, dry_run=False, database_url=target,
    ) is True

    engine = create_engine(target)
    probe = FastAPI()

    @probe.get("/probe", dependencies=[Depends(admission.require_assistant_restore_gate)])
    def probe_route():
        return {"ok": True}

    # Stale OPEN cache left over from before the restore; must not be trusted.
    probe.state.assistant_restore_gate = "not_restored"
    monkeypatch.setenv("DENTIX_RESTORE_GATE_DIR", str(backup.parent))
    monkeypatch.setattr(admission, "_default_connection_factory", engine.connect)
    try:
        assert _query(target, "SELECT id FROM assistant_conversations WHERE deleted_at IS NULL") == []
        with TestClient(probe) as client:
            assert client.get("/probe").status_code == 409
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_request_gate_runs_off_event_loop_and_never_trusts_cached_open(monkeypatch):
    """A cached OPEN value is never sufficient, and the recheck is off-loop."""
    from fastapi import HTTPException
    from backend.services import assistant_restore_admission as admission

    main_thread = threading.current_thread()
    observed = []

    def fake_check():
        observed.append(threading.current_thread())
        return "denied"

    monkeypatch.setattr(admission, "compute_assistant_admission_state", fake_check)
    request = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(assistant_restore_gate="restore_barrier_verified")
    ))
    with pytest.raises(HTTPException) as exc:
        await admission.require_assistant_restore_gate(request)
    assert exc.value.status_code == 409
    assert observed and observed[0] is not main_thread


def test_restore_lock_serializes_connection_urls_for_same_postgresql_target(t037_pg):
    from scripts.ops.guarded_restore import target_restore_lock

    url = t037_pg.new_target()
    alias = make_url(url).update_query_dict({"application_name": "synthetic-restore-review"})
    with target_restore_lock(url, "postgresql"):
        with pytest.raises(RuntimeError, match="in progress"):
            with target_restore_lock(alias.render_as_string(hide_password=False), "postgresql"):
                pytest.fail("two restore attempts held the same database target")


def test_postgresql_stage_url_preserves_supplied_connection_configuration(t037_pg):
    from scripts.ops.guarded_restore import _create_staging

    url = make_url(t037_pg.new_target()).update_query_dict({"application_name": "dentix-stage"})
    if not url.password:
        url = url.set(password=f"t037-{uuid.uuid4().hex[:8]}")
    stage_url, cleanup = _create_staging(url.render_as_string(hide_password=False), "postgresql")
    try:
        stage = make_url(stage_url)
        assert stage.password == url.password
        assert stage.password is not None and stage.password != "***"
        assert stage.username == url.username
        assert (stage.host, stage.port) == (url.host, url.port)
        assert stage.query == url.query
        assert stage.database != url.database
    finally:
        cleanup()


def test_finalization_uses_its_own_restore_verdict(t037_pg, monkeypatch, tmp_path):
    from scripts.ops import guarded_restore
    from scripts.ops.guarded_backup import create_backup

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    monkeypatch.setenv("LOCAL_DESTRUCTIVE_TESTS", "1")
    backup = create_backup(tmp_path / "backups", database_url=t037_pg.new_source())
    manifest = Path(str(backup).removesuffix(".dump.enc") + ".manifest.json")
    target = t037_pg.new_target()
    finalize = guarded_restore._apply_restore_barrier

    def neighboring_job_finishes_first(*args, **kwargs):
        guarded_restore.LAST_BARRIER_VERDICT = RestoreBarrierVerdict(
            status="VERIFIED", reason_code="synthetic_other_target", allow_activation=True,
        )
        return finalize(*args, **kwargs)

    monkeypatch.setattr(guarded_restore, "_apply_restore_barrier", neighboring_job_finishes_first)
    assert guarded_restore.verify_and_restore(
        backup, manifest, dry_run=False, database_url=target,
    )
    engine = create_engine(target)
    try:
        with engine.connect() as connection:
            assert read_restore_marker(connection)["status"] == "CLOSED"
    finally:
        engine.dispose()


def test_later_record_for_another_target_does_not_hide_current_verified_record(
    monkeypatch, tmp_path,
):
    from backend.services.assistant_restore_admission import compute_assistant_admission_state

    monkeypatch.setenv("DENTIX_BACKUP_ENCRYPTION_KEY", base64.urlsafe_b64encode(KEY).decode())
    monkeypatch.setenv("DENTIX_RESTORE_MARKER_DIR", str(tmp_path / "markers"))
    now = _utc()
    engine = create_engine(f"sqlite:///{tmp_path / 'target.db'}")
    try:
        with engine.begin() as connection:
            fingerprint = target_fingerprint(connection)
            binding = {
                "target": fingerprint, "snapshot_sha256": "a" * 64,
                "installation_id": "synthetic-site", "restore_attempt_id": "attempt-a",
            }
            install_closed_restore_marker(connection, **binding)
            mark_restore_marker_verified(connection, **binding)
        verdict = RestoreBarrierVerdict(
            status="VERIFIED", reason_code="synthetic", allow_activation=True,
        )
        for name, target, recorded_at in [
            ("current", fingerprint, now), ("unrelated", "other-db", now + timedelta(seconds=1))
        ]:
            record = build_gate_record(
                snapshot=_snapshot(), verdict=verdict, raw_key=KEY,
                target_fingerprint=target, installation_id="synthetic-site",
                restore_attempt_id="attempt-a", now=recorded_at,
            )
            (tmp_path / f"{name}.assistant-gate.json").write_text(json.dumps(record))
        assert compute_assistant_admission_state(
            gate_dir=str(tmp_path), connection_factory=engine.connect,
        ) == "restore_barrier_verified"
    finally:
        engine.dispose()


def test_pg17_preamble_filter_strips_only_header_transaction_timeout(tmp_path):
    from scripts.ops.guarded_restore import _filter_pg17_transaction_timeout_preamble

    raw_sql = (
        b"-- PostgreSQL database dump\n"
        b"\n"
        b"\\restrict synthetic_token_01\n"
        b"SET statement_timeout = 0;\n"
        b"SET transaction_timeout = 0;\n"
        b"SELECT pg_catalog.set_config('search_path', '', false);\n"
        b"SET row_security = off;\n"
        b"CREATE TABLE t1 (id integer, body text);\n"
        b"COPY public.t1 (id, body) FROM stdin;\n"
        b"1\tSET transaction_timeout = 0;\n"
        b"\\.\n"
    )
    src = tmp_path / "in.sql"
    dst = tmp_path / "out.sql"
    src.write_bytes(raw_sql)
    _filter_pg17_transaction_timeout_preamble(src, dst)
    filtered = dst.read_bytes()
    assert b"\n1\tSET transaction_timeout = 0;\n" in filtered
    assert filtered.splitlines() == [
        line for i, line in enumerate(raw_sql.splitlines()) if i != 4
    ]
