"""PR439 R-006 PG15 Regression Suite for AI `create_payment` Confirmations.

Runs on disposable PostgreSQL 15 + restricted NOBYPASSRLS application role +
real FastAPI + real cookie/CSRF auth (zero dependency_overrides, zero mocks).

Covers:
1. Fresh post-restore `create_payment` confirmation at epoch=1 succeeds with
   matched v2 contract headers, matched Idempotency-Key (header + body), and
   records `restore_epoch=1` in `assistant_request_runs.execution_receipt_refs`.
2. Lost-response same-epoch replay with identical Idempotency-Key + epoch=1
   returns 200 with `replayed=True` and leaves exactly 1 payment and 1 execution.
3. Stale after restore:
   - Stale fresh draft (epoch=0 sent when tenant is at epoch=1) returns
     409 `restore_epoch_mismatch` with zero writes and zero executions.
   - Cross-restore replay of a succeeded epoch=0 payment returns
     409 `restore_epoch_mismatch` both with old epoch=0 AND with relabeled
     epoch=1 header (blocked by recorded `receipt_refs["restore_epoch"]`).
4. Missing epoch & v2 contract enforcement under `ENFORCE_V2_FINANCIAL_CONTRACT=1`:
   - `X-Client-Contract-Version: 2` + matched `Idempotency-Key` WITHOUT
     `X-Tenant-Restore-Epoch` returns 426 (`reason="missing_restore_epoch"`) on
     both fresh draft AND already-succeeded replay (before replay).
   - `X-Client-Contract-Version: 2` + epoch WITHOUT `Idempotency-Key` header
     (body key only) returns 426 (`reason="missing_or_invalid_idempotency_key"`).
   - Mismatched `Idempotency-Key` header vs body returns 409.
   - Conflicting `X-Idempotency-Key` vs `Idempotency-Key` headers returns 409.
   - `X-Client-Contract-Version: 1` returns 426 (`reason="obsolete_client_contract_version"`).
   - Invalid `X-Tenant-Restore-Epoch` (`abc`, `-1`) returns 400 (`invalid_restore_epoch_header`).
   - Closed `app.state.assistant_restore_gate = "denied"` returns 409
     `ASSISTANT_RESTORE_GATE_CLOSED` with zero writes.
5. Non-financial control (`create_patient`):
   - Confirm with `X-Client-Contract-Version: 2` and NO `X-Tenant-Restore-Epoch`
     and NO `Idempotency-Key` header (body key only) succeeds 200.
   - Confirm with stale `X-Tenant-Restore-Epoch: 0` when tenant is at 1 still
     returns 409 `restore_epoch_mismatch` (restore gate preserved).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-r006-ai-pay-secret-32chars+")

SYNTH_PASSWORD = "Dentix-R006AiPay!Synth#2026"
_CACHED_PASSWORD_HASH: str | None = None


def _get_password_hash() -> str:
    global _CACHED_PASSWORD_HASH
    if _CACHED_PASSWORD_HASH is None:
        from backend.auth import get_password_hash

        _CACHED_PASSWORD_HASH = get_password_hash(SYNTH_PASSWORD)
    return _CACHED_PASSWORD_HASH


def _sync_pg_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _async_pg_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _verify_pg15_and_roles() -> dict[str, str]:
    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL 15 URL.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be a PostgreSQL 15 URL.")

    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)
    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute(
                "SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user"
            )
            app_role, app_bypass, app_super = cur.fetchone()
    if not (150000 <= ver_num < 160000):
        raise RuntimeError(f"Expected PG15, got server_version_num={ver_num}")
    if app_bypass or app_super:
        raise RuntimeError(f"DATABASE_URL must be restricted NOBYPASSRLS, got {app_role}")

    with psycopg2.connect(sync_sys) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_user, rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )
            sys_role, sys_bypass = cur.fetchone()
    if not sys_bypass:
        raise RuntimeError(f"SYSTEM_DATABASE_URL role {sys_role} must have BYPASSRLS.")

    return {"app_url": sync_app, "system_url": sync_sys, "app_role": app_role}


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _system_exec(
    system_url: str, sql: str, params: tuple = (), *, fetch: bool = False
) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


def _restricted_read(
    app_url: str,
    tenant_id: int,
    sql: str,
    params: tuple = (),
    *,
    user_id: int | None = None,
) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            if user_id is not None:
                cur.execute("SELECT set_config('rls.user_id', %s, true)", (str(user_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _enable_assistant_flags(system_url: str, tenant_id: int) -> None:
    for flag_key in ("assistant_durable_rollout", "assistant_writers_enabled"):
        _system_exec(
            system_url,
            """
            INSERT INTO feature_flags (key, is_global_enabled, rollout_percentage, description)
            VALUES (%s, TRUE, 100, 'Synthetic PR439 R006 AI flag')
            ON CONFLICT (key) DO UPDATE SET is_global_enabled = TRUE, rollout_percentage = 100
            """,
            (flag_key,),
        )
        _system_exec(
            system_url,
            "DELETE FROM tenant_features WHERE tenant_id = %s AND feature_key = %s",
            (tenant_id, flag_key),
        )
        _system_exec(
            system_url,
            """
            INSERT INTO tenant_features (tenant_id, feature_key, is_enabled)
            VALUES (%s, %s, TRUE)
            """,
            (tenant_id, flag_key),
        )


def _seed_clinic(system_url: str, *, tag: str, restore_epoch: int = 0) -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    end_naive = now_naive + timedelta(days=365)

    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active, is_deleted, timezone,
                    subscription_start_date, subscription_end_date, total_revenue,
                    backup_frequency, policy_revision, payment_failed_count, created_at,
                    google_connection_status, google_connection_generation, restore_epoch
                )
                VALUES (%s, 'active', 'business', TRUE, FALSE, 'Africa/Cairo',
                        %s, %s, 0.00, 'off', 1, 0, %s, 'disconnected', 0, %s)
                RETURNING id
                """,
                (f"PR439R006 Clinic {suffix}", now_naive, end_naive, now_naive, restore_epoch),
            )
            tenant_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'admin', TRUE, FALSE, FALSE, 0, 'all', TRUE, 0, 0, 0)
                RETURNING id
                """,
                (
                    tenant_id,
                    f"adm_{suffix}",
                    f"adm_{suffix}@example.invalid",
                    f"Admin {tag}",
                    pw_hash,
                ),
            )
            admin_id = int(cur.fetchone()[0])

            cur.execute(
                """
                INSERT INTO users (
                    tenant_id, username, email, full_name, hashed_password,
                    role, is_active, is_deleted, is_2fa_enabled,
                    failed_login_attempts, patient_visibility_mode, can_view_other_doctors_history,
                    commission_percent, fixed_salary, per_appointment_fee
                )
                VALUES (%s, %s, %s, %s, %s, 'doctor', TRUE, FALSE, FALSE, 0, 'all', FALSE, 30, 5000, 0)
                RETURNING id
                """,
                (
                    tenant_id,
                    f"doc_{suffix}",
                    f"doc_{suffix}@example.invalid",
                    f"Doc {tag}",
                    pw_hash,
                ),
            )
            doctor_id = int(cur.fetchone()[0])
        conn.commit()

    _enable_assistant_flags(system_url, tenant_id)
    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "admin_username": f"adm_{suffix}",
        "doctor_id": doctor_id,
    }


def _seed_patient(
    system_url: str, *, tenant_id: int, name: str, clinic_file_number: int
) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, %s, '01099000640', %s, FALSE, 1, NOW())
            RETURNING id
            """,
            (tenant_id, name, clinic_file_number),
            fetch=True,
        )[0][0]
    )


def _seed_treatment(
    system_url: str, *, tenant_id: int, patient_id: int, doctor_id: int, cost: Decimal
) -> int:
    return int(
        _system_exec(
            system_url,
            """
            INSERT INTO treatments (tenant_id, patient_id, doctor_id, procedure, cost, discount, date, status, is_deleted)
            VALUES (%s, %s, %s, 'Crown', %s, 0.00, NOW(), 'Completed', FALSE)
            RETURNING id
            """,
            (tenant_id, patient_id, doctor_id, cost),
            fetch=True,
        )[0][0]
    )


async def _login_client(username: str) -> tuple[httpx.AsyncClient, str]:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        timeout=20.0,
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD, "remember_me": "false"},
    )
    assert res.status_code == 200, f"Login failed for {username}: {res.text}"
    csrf = client.cookies.get("csrf_token", "")
    assert csrf, "Missing csrf_token cookie after login"
    return client, csrf


async def _dispose_engines() -> None:
    from backend.crud import billing as billing_crud
    from backend.database import async_engine, system_async_engine

    bg_tasks = list(getattr(billing_crud, "_BACKGROUND_TASKS", ()))
    if bg_tasks:
        for task in bg_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*bg_tasks, return_exceptions=True)

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapped():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapped())


async def _seed_draft(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: int,
    owner_user_id: int,
    tool_name: str,
    parameters: dict[str, Any],
    patient_id: int | None,
    cipher: Any,
) -> dict[str, Any]:
    from backend import models
    from backend.services.assistant_actions_service import mint_action_challenge
    from backend.services.assistant_storage import store_assistant_action_draft

    now_utc = datetime.now(timezone.utc)
    now_naive = now_utc.replace(tzinfo=None)
    conv_id = str(uuid.uuid4())
    action_id = str(uuid.uuid4())
    draft_id = str(uuid.uuid4())
    kind = "patient" if patient_id is not None else "general"

    async with factory() as db:
        db.add(
            models.AssistantConversation(
                id=conv_id,
                tenant_id=tenant_id,
                owner_user_id=owner_user_id,
                kind=kind,
                patient_id=patient_id,
                version=1,
                created_at=now_naive,
                last_message_at=now_naive,
                expires_at=now_naive + timedelta(days=30),
            )
        )
        await db.flush()
        d_row = store_assistant_action_draft(
            db,
            draft_id=draft_id,
            action_id=action_id,
            tenant_id=tenant_id,
            owner_user_id=owner_user_id,
            conversation_id=conv_id,
            tool_name=tool_name,
            parameters=parameters,
            patient_id=patient_id,
            state="ready",
            version=1,
            expires_at=now_naive + timedelta(hours=1),
            cipher=cipher,
        )
        await db.flush()
        challenge = mint_action_challenge(d_row, now=now_utc, cipher=cipher)
        await db.commit()

    return {
        "conversation_id": conv_id,
        "action_id": action_id,
        "draft_id": draft_id,
        "challenge": challenge,
    }


def _v2_headers(
    csrf: str,
    *,
    contract_version: str | None = "2",
    idem_key: str | None = None,
    x_idem_key: str | None = None,
    restore_epoch: str | int | None = None,
) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf}
    if contract_version is not None:
        headers["X-Client-Contract-Version"] = contract_version
    if idem_key is not None:
        headers["Idempotency-Key"] = idem_key
    if x_idem_key is not None:
        headers["X-Idempotency-Key"] = x_idem_key
    if restore_epoch is not None:
        headers["X-Tenant-Restore-Epoch"] = str(restore_epoch)
    return headers


def test_pr439_r006_fresh_post_restore_success_and_same_epoch_replay(
    pg15_env, monkeypatch
):
    """Fresh epoch=1 confirm succeeds once, records restore_epoch, and replays idempotently."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="fresh_replay", restore_epoch=1)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Post Restore Pat", clinic_file_number=701)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Post Restore Pat",
                    "amount": "225.00",
                    "notes": "Post-restore AI pay",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            key = f"pr439-r006-fresh-{uuid.uuid4().hex[:10]}"
            headers = _v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=1)
            body = {"version": 1, "challenge": draft["challenge"], "idempotency_key": key}

            res1 = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=headers,
                json=body,
            )
            assert res1.status_code == 200, res1.text
            d1 = res1.json()["data"]
            assert d1["saved"] is True
            assert d1["executed"] is True
            assert d1["execution_status"] == "succeeded"
            assert d1["target_entity_type"] == "payment"
            assert d1["replayed"] is False

            # Replay exact same request (lost-response same-epoch retry).
            res2 = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=headers,
                json=body,
            )
            assert res2.status_code == 200, res2.text
            d2 = res2.json()["data"]
            assert d2["replayed"] is True
            assert d2["saved"] is True
            assert d2["executed"] is True
            assert d2["target_entity_id"] == d1["target_entity_id"]

            pays = _restricted_read(
                app_url,
                tid,
                "SELECT patient_id, amount, notes FROM payments WHERE tenant_id = %s",
                (tid,),
            )
            assert pays == [(pat_id, Decimal("225.00"), "Post-restore AI pay")]

            execs = _restricted_read(
                app_url,
                tid,
                "SELECT state, target_entity_type, target_entity_id FROM assistant_executions WHERE tenant_id = %s",
                (tid,),
                user_id=adm_id,
            )
            assert execs == [("succeeded", "payment", d1["target_entity_id"])]

            runs = _restricted_read(
                app_url,
                tid,
                "SELECT execution_receipt_refs FROM assistant_request_runs WHERE tenant_id = %s",
                (tid,),
                user_id=adm_id,
            )
            assert len(runs) == 1
            refs = runs[0][0]
            if isinstance(refs, str):
                refs = json.loads(refs)
            assert refs.get("restore_epoch") == 1
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_stale_after_restore_zero_writes_and_blocks_replay(
    pg15_env, monkeypatch
):
    """After restore epoch advances, stale fresh confirm AND cross-restore replay (even relabeled) return 409."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="stale_replay", restore_epoch=0)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Stale Check Pat", clinic_file_number=702)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            # Case A: draft created at epoch=0, restore happens before confirm.
            stale_draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Stale Check Pat",
                    "amount": "150.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            # Case B: draft confirmed successfully at epoch=0 before restore.
            ok_draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Stale Check Pat",
                    "amount": "110.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            ok_key = f"pr439-r006-e0ok-{uuid.uuid4().hex[:10]}"
            ok_res = await client.post(
                f"/api/v1/ai/actions/{ok_draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=ok_key, restore_epoch=0),
                json={"version": 1, "challenge": ok_draft["challenge"], "idempotency_key": ok_key},
            )
            assert ok_res.status_code == 200, ok_res.text

            # Advance tenant restore_epoch 0 -> 1.
            _system_exec(url, "UPDATE tenants SET restore_epoch = 1 WHERE id = %s", (tid,))

            # Case A stale fresh draft with epoch=0 -> 409 restore_epoch_mismatch, zero new writes.
            stale_key = f"pr439-r006-stale-{uuid.uuid4().hex[:10]}"
            stale_res = await client.post(
                f"/api/v1/ai/actions/{stale_draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=stale_key, restore_epoch=0),
                json={
                    "version": 1,
                    "challenge": stale_draft["challenge"],
                    "idempotency_key": stale_key,
                },
            )
            assert stale_res.status_code == 409, stale_res.text
            assert stale_res.json()["detail"]["code"] == "restore_epoch_mismatch"

            # Case B cross-restore replay with old epoch=0 -> 409 restore_epoch_mismatch.
            replay_old = await client.post(
                f"/api/v1/ai/actions/{ok_draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=ok_key, restore_epoch=0),
                json={"version": 1, "challenge": ok_draft["challenge"], "idempotency_key": ok_key},
            )
            assert replay_old.status_code == 409, replay_old.text
            assert replay_old.json()["detail"]["code"] == "restore_epoch_mismatch"

            # Case B cross-restore replay with RELABELED epoch=1 -> STILL 409 restore_epoch_mismatch!
            replay_relabeled = await client.post(
                f"/api/v1/ai/actions/{ok_draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=ok_key, restore_epoch=1),
                json={"version": 1, "challenge": ok_draft["challenge"], "idempotency_key": ok_key},
            )
            assert replay_relabeled.status_code == 409, replay_relabeled.text
            assert replay_relabeled.json()["detail"]["code"] == "restore_epoch_mismatch"

            pays = _restricted_read(
                app_url, tid, "SELECT amount FROM payments WHERE tenant_id = %s", (tid,)
            )
            assert pays == [(Decimal("110.00"),)]
            execs = _restricted_read(
                app_url,
                tid,
                "SELECT action_id, state FROM assistant_executions WHERE tenant_id = %s",
                (tid,),
                user_id=adm_id,
            )
            assert execs == [(ok_draft["action_id"], "succeeded")]
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_missing_epoch_and_v2_contract_checks(pg15_env, monkeypatch):
    """Under enforced v2, missing epoch/key/version or conflicting keys fail closed before mutation & replay."""
    from backend.core.security import AssistantContentEncryption
    from backend.main import app

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="contract", restore_epoch=0)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Contract Check Pat", clinic_file_number=703)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Contract Check Pat",
                    "amount": "180.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            key = f"pr439-r006-contract-{uuid.uuid4().hex[:10]}"
            body = {"version": 1, "challenge": draft["challenge"], "idempotency_key": key}

            # 1. Missing X-Tenant-Restore-Epoch -> 426 client_upgrade_required (missing_restore_epoch)
            r_no_epoch = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=None),
                json=body,
            )
            assert r_no_epoch.status_code == 426, r_no_epoch.text
            assert r_no_epoch.json()["detail"]["code"] == "client_upgrade_required"
            assert r_no_epoch.json()["detail"]["reason"] == "missing_restore_epoch"

            # 2. Missing Idempotency-Key header (body key only) -> 426 missing_or_invalid_idempotency_key
            r_no_hdr_key = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=None, restore_epoch=0),
                json=body,
            )
            assert r_no_hdr_key.status_code == 426, r_no_hdr_key.text
            assert r_no_hdr_key.json()["detail"]["reason"] == "missing_or_invalid_idempotency_key"

            # 3. Mismatched header vs body idempotency key -> 409
            r_mismatch = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(
                    csrf, contract_version="2", idem_key=f"{key}-other", restore_epoch=0
                ),
                json=body,
            )
            assert r_mismatch.status_code == 409, r_mismatch.text

            # 4. Conflicting X-Idempotency-Key vs Idempotency-Key headers -> 409
            r_conflict_hdr = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(
                    csrf,
                    contract_version="2",
                    idem_key=key,
                    x_idem_key=f"{key}-alt",
                    restore_epoch=0,
                ),
                json=body,
            )
            assert r_conflict_hdr.status_code == 409, r_conflict_hdr.text

            # 5. Obsolete contract version 1 -> 426 obsolete_client_contract_version
            r_v1 = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="1", idem_key=key, restore_epoch=0),
                json=body,
            )
            assert r_v1.status_code == 426, r_v1.text
            assert r_v1.json()["detail"]["reason"] == "obsolete_client_contract_version"

            # 6. Invalid epoch header -> 400 invalid_restore_epoch_header
            for bad_epoch in ("abc", "-1"):
                r_bad = await client.post(
                    f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                    headers=_v2_headers(
                        csrf, contract_version="2", idem_key=key, restore_epoch=bad_epoch
                    ),
                    json=body,
                )
                assert r_bad.status_code == 400, r_bad.text
                assert r_bad.json()["detail"]["code"] == "invalid_restore_epoch_header"

            # 7. Closed assistant restore gate -> 409 ASSISTANT_RESTORE_GATE_CLOSED
            prev_gate = getattr(app.state, "assistant_restore_gate", "not_restored")
            app.state.assistant_restore_gate = "denied"
            try:
                r_gate = await client.post(
                    f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                    headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=0),
                    json=body,
                )
                assert r_gate.status_code == 409, r_gate.text
                assert r_gate.json()["detail"] == "ASSISTANT_RESTORE_GATE_CLOSED"
            finally:
                app.state.assistant_restore_gate = prev_gate

            # Confirm zero writes after all rejected calls.
            assert (
                _restricted_read(
                    app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 0
            )
            assert (
                _restricted_read(
                    app_url,
                    tid,
                    "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s",
                    (tid,),
                    user_id=adm_id,
                )[0][0]
                == 0
            )

            # Now succeed legitimately, then verify missing epoch is STILL rejected 426 BEFORE replay!
            r_ok = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=0),
                json=body,
            )
            assert r_ok.status_code == 200, r_ok.text

            r_replay_no_epoch = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=None),
                json=body,
            )
            assert r_replay_no_epoch.status_code == 426, r_replay_no_epoch.text
            assert r_replay_no_epoch.json()["detail"]["reason"] == "missing_restore_epoch"

            assert (
                _restricted_read(
                    app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 1
            )
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_nonfinancial_create_patient_control(pg15_env, monkeypatch):
    """Non-financial `create_patient` still works without epoch/header key, yet honors stale epoch rejection."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="nonfin", restore_epoch=1)
    tid, adm_id = clinic["tenant_id"], clinic["admin_id"]

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_patient",
                parameters={
                    "patient_name": "NonFin Control Patient",
                    "phone": "01055550704",
                    "age": 31,
                },
                patient_id=None,
                cipher=cipher,
            )
            key = f"pr439-r006-nf-{uuid.uuid4().hex[:10]}"

            # Stale epoch=0 on non-financial draft MUST still be rejected 409 restore_epoch_mismatch.
            r_stale = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=0),
                json={"version": 1, "challenge": draft["challenge"], "idempotency_key": key},
            )
            assert r_stale.status_code == 409, r_stale.text
            assert r_stale.json()["detail"]["code"] == "restore_epoch_mismatch"

            # Without X-Tenant-Restore-Epoch and without Idempotency-Key header (body key only) -> 200!
            r_ok = await client.post(
                f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version="2", idem_key=None, restore_epoch=None),
                json={"version": 1, "challenge": draft["challenge"], "idempotency_key": key},
            )
            assert r_ok.status_code == 200, r_ok.text
            data = r_ok.json()["data"]
            assert data["saved"] is True
            assert data["executed"] is True
            assert data["target_entity_type"] == "patient"

            pats = _restricted_read(
                app_url,
                tid,
                "SELECT name FROM patients WHERE tenant_id = %s AND id = %s",
                (tid, int(data["target_entity_id"])),
            )
            assert pats == [("NonFin Control Patient",)]
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_codex_headerless_csrf_only_bypass_blocked(pg15_env, monkeypatch):
    """Codex Pass-2 blocker: under enforced v2, CSRF-only / absent-version HTTP confirm MUST fail 426."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="codex_hdr", restore_epoch=1)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Codex Bypass Pat", clinic_file_number=710)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    def _assert_zero_mutations() -> None:
        assert (
            _restricted_read(
                app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
            )[0][0]
            == 0
        )
        assert (
            _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s",
                (tid,),
                user_id=adm_id,
            )[0][0]
            == 0
        )
        assert (
            _restricted_read(
                app_url,
                tid,
                "SELECT COUNT(*) FROM assistant_request_runs WHERE tenant_id = %s",
                (tid,),
                user_id=adm_id,
            )[0][0]
            == 0
        )

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Codex Bypass Pat",
                    "amount": "180.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            key = f"pr439-r006-codex-{uuid.uuid4().hex[:10]}"
            body = {"version": 1, "challenge": draft["challenge"], "idempotency_key": key}
            endpoint = f"/api/v1/ai/actions/{draft['action_id']}/confirm"

            # 1) v2 headers missing epoch -> 426 missing_restore_epoch
            r_no_epoch = await client.post(
                endpoint,
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=None),
                json=body,
            )
            assert r_no_epoch.status_code == 426, r_no_epoch.text
            assert r_no_epoch.json()["detail"]["reason"] == "missing_restore_epoch"
            _assert_zero_mutations()

            # 2) ONLY X-CSRF-Token (no version, no epoch, no key header) -> 426 missing_client_contract_version
            r_csrf_only = await client.post(
                endpoint,
                headers={"X-CSRF-Token": csrf},
                json=body,
            )
            assert r_csrf_only.status_code == 426, r_csrf_only.text
            assert r_csrf_only.json()["detail"]["code"] == "client_upgrade_required"
            assert r_csrf_only.json()["detail"]["reason"] == "missing_client_contract_version"
            _assert_zero_mutations()

            # 3) ONLY X-CSRF-Token + X-Tenant-Restore-Epoch: 1 -> 426 missing_client_contract_version
            r_epoch_only = await client.post(
                endpoint,
                headers=_v2_headers(csrf, contract_version=None, idem_key=None, restore_epoch=1),
                json=body,
            )
            assert r_epoch_only.status_code == 426, r_epoch_only.text
            assert r_epoch_only.json()["detail"]["reason"] == "missing_client_contract_version"
            _assert_zero_mutations()

            # 4) ONLY X-CSRF-Token + Idempotency-Key -> 426 missing_client_contract_version
            r_key_only = await client.post(
                endpoint,
                headers=_v2_headers(csrf, contract_version=None, idem_key=key, restore_epoch=None),
                json=body,
            )
            assert r_key_only.status_code == 426, r_key_only.text
            assert r_key_only.json()["detail"]["reason"] == "missing_client_contract_version"
            _assert_zero_mutations()

            # 5) Blank X-Client-Contract-Version -> 426 missing_client_contract_version
            r_blank_ver = await client.post(
                endpoint,
                headers=_v2_headers(csrf, contract_version="   ", idem_key=key, restore_epoch=1),
                json=body,
            )
            assert r_blank_ver.status_code == 426, r_blank_ver.text
            assert r_blank_ver.json()["detail"]["reason"] == "missing_client_contract_version"
            _assert_zero_mutations()

            # 6) Valid v2 headers + epoch=1 -> 200, 1 payment (180.00)
            r_ok = await client.post(
                endpoint,
                headers=_v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=1),
                json=body,
            )
            assert r_ok.status_code == 200, r_ok.text
            pays = _restricted_read(
                app_url, tid, "SELECT amount FROM payments WHERE tenant_id = %s", (tid,)
            )
            assert pays == [(Decimal("180.00"),)]

            # 7) Replay succeeded draft with ONLY X-CSRF-Token -> 426 BEFORE replay
            r_replay_csrf_only = await client.post(
                endpoint,
                headers={"X-CSRF-Token": csrf},
                json=body,
            )
            assert r_replay_csrf_only.status_code == 426, r_replay_csrf_only.text
            assert (
                r_replay_csrf_only.json()["detail"]["reason"]
                == "missing_client_contract_version"
            )
            assert (
                _restricted_read(
                    app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 1
            )
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_missing_null_and_purged_receipt_epoch_replay_fails_closed(
    pg15_env, monkeypatch
):
    """Under enforced v2, replay of receipts lacking valid integer restore_epoch fails closed 503."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")

    clinic = _seed_clinic(url, tag="bad_receipt", restore_epoch=1)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Receipt Epoch Pat", clinic_file_number=711)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Receipt Epoch Pat",
                    "amount": "195.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            key = f"pr439-r006-rec-{uuid.uuid4().hex[:10]}"
            headers = _v2_headers(csrf, contract_version="2", idem_key=key, restore_epoch=1)
            body = {"version": 1, "challenge": draft["challenge"], "idempotency_key": key}
            endpoint = f"/api/v1/ai/actions/{draft['action_id']}/confirm"

            r_ok = await client.post(endpoint, headers=headers, json=body)
            assert r_ok.status_code == 200, r_ok.text

            run_rows = _system_exec(
                url,
                "SELECT id, execution_receipt_refs FROM assistant_request_runs WHERE tenant_id = %s",
                (tid,),
                fetch=True,
            )
            assert len(run_rows) == 1
            run_id, orig_refs = run_rows[0]
            if isinstance(orig_refs, str):
                orig_refs = json.loads(orig_refs)
            assert orig_refs.get("restore_epoch") == 1

            # Case A: strip "restore_epoch" key -> 503 restore_epoch_unknown, not backfilled
            stripped = {k: v for k, v in orig_refs.items() if k != "restore_epoch"}
            _system_exec(
                url,
                "UPDATE assistant_request_runs SET execution_receipt_refs = %s::jsonb WHERE id = %s",
                (json.dumps(stripped), run_id),
            )
            r_a = await client.post(endpoint, headers=headers, json=body)
            assert r_a.status_code == 503, r_a.text
            assert r_a.json()["detail"]["code"] == "restore_epoch_unknown"
            refs_after_a = _system_exec(
                url,
                "SELECT execution_receipt_refs FROM assistant_request_runs WHERE id = %s",
                (run_id,),
                fetch=True,
            )[0][0]
            if isinstance(refs_after_a, str):
                refs_after_a = json.loads(refs_after_a)
            assert "restore_epoch" not in refs_after_a

            # Case B: "restore_epoch": null -> 503 restore_epoch_unknown, not relabeled
            null_refs = dict(orig_refs)
            null_refs["restore_epoch"] = None
            _system_exec(
                url,
                "UPDATE assistant_request_runs SET execution_receipt_refs = %s::jsonb WHERE id = %s",
                (json.dumps(null_refs), run_id),
            )
            r_b = await client.post(endpoint, headers=headers, json=body)
            assert r_b.status_code == 503, r_b.text
            assert r_b.json()["detail"]["code"] == "restore_epoch_unknown"
            refs_after_b = _system_exec(
                url,
                "SELECT execution_receipt_refs FROM assistant_request_runs WHERE id = %s",
                (run_id,),
                fetch=True,
            )[0][0]
            if isinstance(refs_after_b, str):
                refs_after_b = json.loads(refs_after_b)
            assert refs_after_b["restore_epoch"] is None

            # Case C: "restore_epoch": "1" (wrong type) -> 503 restore_epoch_unknown
            str_refs = dict(orig_refs)
            str_refs["restore_epoch"] = "1"
            _system_exec(
                url,
                "UPDATE assistant_request_runs SET execution_receipt_refs = %s::jsonb WHERE id = %s",
                (json.dumps(str_refs), run_id),
            )
            r_c = await client.post(endpoint, headers=headers, json=body)
            assert r_c.status_code == 503, r_c.text
            assert r_c.json()["detail"]["code"] == "restore_epoch_unknown"

            # Case D: delete assistant_request_runs row while assistant_executions remains -> 503 restore_epoch_unknown
            _system_exec(url, "DELETE FROM assistant_request_runs WHERE id = %s", (run_id,))
            r_d = await client.post(endpoint, headers=headers, json=body)
            assert r_d.status_code == 503, r_d.text
            assert r_d.json()["detail"]["code"] == "restore_epoch_unknown"

            assert (
                _restricted_read(
                    app_url, tid, "SELECT COUNT(*) FROM payments WHERE tenant_id = %s", (tid,)
                )[0][0]
                == 1
            )
            assert (
                _restricted_read(
                    app_url,
                    tid,
                    "SELECT COUNT(*) FROM assistant_executions WHERE tenant_id = %s",
                    (tid,),
                    user_id=adm_id,
                )[0][0]
                == 1
            )
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())


def test_pr439_r006_legacy_flag_off_and_nonfinancial_headerless_controls(
    pg15_env, monkeypatch
):
    """Legacy flag-off preserves headerless payment confirm while honoring explicit stale epoch; flag-on preserves headerless non-financial."""
    from backend.core.security import AssistantContentEncryption

    url = pg15_env["system_url"]
    app_url = pg15_env["app_url"]
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

    clinic = _seed_clinic(url, tag="legacy_ctl", restore_epoch=1)
    tid, adm_id, doc_id = clinic["tenant_id"], clinic["admin_id"], clinic["doctor_id"]
    pat_id = _seed_patient(url, tenant_id=tid, name="Legacy Control Pat", clinic_file_number=712)
    _seed_treatment(url, tenant_id=tid, patient_id=pat_id, doctor_id=doc_id, cost=Decimal("1000.00"))

    async def _run():
        cipher = AssistantContentEncryption(key=os.environ["ENCRYPTION_KEY"])
        client, csrf = await _login_client(clinic["admin_username"])
        engine = create_async_engine(_async_pg_url(url), pool_size=4, max_overflow=2)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            # Part A: ENFORCE_V2_FINANCIAL_CONTRACT=0 -> CSRF-only create_payment returns 200; stale epoch still 409.
            monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "0")
            pay_draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_payment",
                parameters={
                    "patient_id": pat_id,
                    "patient_name": "Legacy Control Pat",
                    "amount": "140.00",
                },
                patient_id=pat_id,
                cipher=cipher,
            )
            pay_key = f"pr439-r006-leg-{uuid.uuid4().hex[:10]}"
            r_stale = await client.post(
                f"/api/v1/ai/actions/{pay_draft['action_id']}/confirm",
                headers=_v2_headers(csrf, contract_version=None, idem_key=None, restore_epoch=0),
                json={"version": 1, "challenge": pay_draft["challenge"], "idempotency_key": pay_key},
            )
            assert r_stale.status_code == 409, r_stale.text
            assert r_stale.json()["detail"]["code"] == "restore_epoch_mismatch"

            r_leg_ok = await client.post(
                f"/api/v1/ai/actions/{pay_draft['action_id']}/confirm",
                headers={"X-CSRF-Token": csrf},
                json={"version": 1, "challenge": pay_draft["challenge"], "idempotency_key": pay_key},
            )
            assert r_leg_ok.status_code == 200, r_leg_ok.text
            assert _restricted_read(
                app_url, tid, "SELECT amount FROM payments WHERE tenant_id = %s", (tid,)
            ) == [(Decimal("140.00"),)]

            # Part B: ENFORCE_V2_FINANCIAL_CONTRACT=1 -> CSRF-only non-financial create_patient returns 200.
            monkeypatch.setenv("ENFORCE_V2_FINANCIAL_CONTRACT", "1")
            nf_draft = await _seed_draft(
                factory,
                tenant_id=tid,
                owner_user_id=adm_id,
                tool_name="create_patient",
                parameters={
                    "patient_name": "Headerless NonFin Pat",
                    "phone": "01055550712",
                    "age": 35,
                },
                patient_id=None,
                cipher=cipher,
            )
            nf_key = f"pr439-r006-nfhdr-{uuid.uuid4().hex[:10]}"
            r_nf_ok = await client.post(
                f"/api/v1/ai/actions/{nf_draft['action_id']}/confirm",
                headers={"X-CSRF-Token": csrf},
                json={"version": 1, "challenge": nf_draft["challenge"], "idempotency_key": nf_key},
            )
            assert r_nf_ok.status_code == 200, r_nf_ok.text
            assert _restricted_read(
                app_url,
                tid,
                "SELECT name FROM patients WHERE tenant_id = %s AND name = 'Headerless NonFin Pat'",
                (tid,),
            ) == [("Headerless NonFin Pat",)]
        finally:
            await client.aclose()
            await engine.dispose()

    _run_async(_run())
