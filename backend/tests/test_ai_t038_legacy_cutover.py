"""T038 (A08) — compatible local cutover preparation (D16, D17, D28).

Synthetic local evidence only.  The default ``legacy`` version preserves the
supported ``AIQueryResponse`` contract; the opt-in ``durable-v1`` version ends a
pending command staged by the process-local ``state_manager`` with a clear
expiry status.  No live transition, provider call, history rewrite, backfill,
quota reset or schema change is performed here.
PostgreSQL cases reuse the isolated PG14 fixture from T020.

Pure boundary checks come first, then service-level text-acknowledgement
checks, then PostgreSQL history/accounting invariance and isolation.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent
from backend.ai.agent.state_manager import state_manager
from backend.core.config import get_assistant_legacy_cutover_version
from backend.services.ai_quota_service import AIQuotaService
from backend.services.ai_service import AIService
from backend.services.assistant_legacy_cutover import (
    LEGACY_PENDING_EXPIRED_STATUS,
    UNBOUND_ACK_STATUS,
    build_legacy_pending_expired_response,
    build_unbound_ack_response,
    expire_legacy_pending_for_turn,
    is_current_durable_pending,
    is_legacy_cutover_active,
    pop_legacy_pending,
)
from backend.tests.provider_profile_test_helper import make_async_test_double
from backend.tests.test_ai_t020_wired_conversation_and_diagnostics import (
    _http_client_for_user,
    _load_user,
    pg_t020_env,  # noqa: F401 - shared PG14 fixture (requested by PG tests only)
)

CUTOVER_ENV = "ASSISTANT_LEGACY_CUTOVER_VERSION"


def _user(*, tenant_id: int = 701, user_id: int = 801, role: str = "doctor"):
    return SimpleNamespace(
        id=user_id,
        tenant_id=tenant_id,
        role=role,
        username="t038-doctor",
        tenant=None,
    )


def _seed_pending(tenant_id: int, user_id: int, **extra):
    pending = {"tool": "create_appointment", "params": {"patient_id": 1001}}
    pending.update(extra)
    state_manager.update_session(tenant_id, user_id, {"pending_confirmation": pending})
    return pending


@pytest.fixture(autouse=True)
def _clean_legacy_sessions():
    state_manager._sessions.clear()
    yield
    state_manager._sessions.clear()


@pytest.fixture
def pg_t038_state(pg_t020_env, monkeypatch, tmp_path):  # noqa: F811
    """PG14-only setup; deliberately requested only by the database tests so the
    pure boundary tests still run without PostgreSQL."""
    from cryptography.fernet import Fernet

    from backend.tests.provider_profile_test_helper import configure_synthetic_provider_env

    configure_synthetic_provider_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    state_manager._sessions.clear()
    sync_engine = create_engine(pg_t020_env["admin_url"], future=True)
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE assistant_executions, assistant_action_drafts, "
                "assistant_messages, assistant_deletion_records, assistant_request_runs, "
                "assistant_conversations, ai_reservations, ai_quota_windows, "
                "assistant_provider_windows, ai_logs, appointments "
                "RESTART IDENTITY CASCADE"
            )
        )
    sync_engine.dispose()
    yield
    state_manager._sessions.clear()


# ---------------------------------------------------------------------------
# Pure boundary / contract tests (no DB, no provider)
# ---------------------------------------------------------------------------


def test_t038_default_version_preserves_supported_compatibility(monkeypatch):
    monkeypatch.delenv(CUTOVER_ENV, raising=False)
    assert get_assistant_legacy_cutover_version() == "legacy"
    assert is_legacy_cutover_active() is False

    _seed_pending(701, 801)
    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=801) is None
    # The supported preview path still owns this pending; nothing was changed.
    assert state_manager.get_session(701, 801).pending_confirmation is not None


def test_t038_unknown_version_fails_closed_to_legacy(monkeypatch):
    monkeypatch.setenv(CUTOVER_ENV, "unrecognized")
    assert get_assistant_legacy_cutover_version() == "legacy"
    assert is_legacy_cutover_active() is False


def test_t038_cutover_expires_legacy_pending_with_truthful_envelope(monkeypatch):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    _seed_pending(701, 801, action_id="legacy-action", parent_reservation_id="r1")

    reply = expire_legacy_pending_for_turn(tenant_id=701, user_id=801)

    assert reply is not None
    assert reply.success is True  # the turn was handled, not the action executed
    assert reply.tool == "response"
    assert reply.risk_level == "CONFIRMATION_REQUIRED"
    data = reply.data or {}
    assert data["status"] == LEGACY_PENDING_EXPIRED_STATUS
    assert data["action_state"] == LEGACY_PENDING_EXPIRED_STATUS
    assert data["legacy_pending_expired"] is True
    assert data["expired"] is True
    assert data["executed"] is False
    assert data["saved"] is False
    assert data["approved"] is False
    assert data["required_confirmation"] is True
    # Informational only — a tool name is never authority to execute.
    assert data["pending_tool"] == "create_appointment"
    assert "لم يُنفّذ" in reply.message and "لم تُخصم" in reply.message
    assert state_manager.get_session(701, 801).pending_confirmation is None


def test_t038_cutover_scope_is_tenant_and_user_only(monkeypatch):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    _seed_pending(701, 801, tool="create_payment")
    _seed_pending(701, 802, tool="record_medical_note")
    _seed_pending(702, 901, tool="create_appointment")

    reply = expire_legacy_pending_for_turn(tenant_id=701, user_id=801)

    assert reply is not None
    assert state_manager.get_session(701, 801).pending_confirmation is None
    assert state_manager.get_session(701, 802).pending_confirmation["tool"] == "record_medical_note"
    assert state_manager.get_session(702, 901).pending_confirmation["tool"] == "create_appointment"


def test_t038_missing_scope_never_clears_another_user(monkeypatch):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    _seed_pending(701, 801)

    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=None) is None
    assert expire_legacy_pending_for_turn(tenant_id=None, user_id=801) is None
    assert state_manager.get_session(701, 801).pending_confirmation is not None
    assert pop_legacy_pending(tenant_id=701, user_id=None) is None


def test_t038_compare_and_clear_never_erases_a_replacement():
    """The exact inspected pointer is cleared; an overlapping replacement survives."""
    _seed_pending(701, 801, parent_reservation_id="old-1")
    observed = state_manager.get_session(701, 801).pending_confirmation
    assert state_manager.clear_pending_confirmation_if_unchanged(701, 801, observed) is True
    assert state_manager.get_session(701, 801).pending_confirmation is None

    _seed_pending(701, 801, parent_reservation_id="old-2")
    observed = state_manager.get_session(701, 801).pending_confirmation
    replacement = _seed_pending(701, 801, tool="record_medical_note")
    assert observed is not replacement
    assert state_manager.clear_pending_confirmation_if_unchanged(701, 801, observed) is False
    assert state_manager.get_session(701, 801).pending_confirmation["tool"] == "record_medical_note"


def test_t038_cutover_is_idempotent_and_after_simulated_restart(monkeypatch):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    _seed_pending(701, 801)
    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=801) is not None
    # A second cutover pass cannot invent a second write or a second reply.
    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=801) is None

    # Process restart drops the in-memory state; a restored old cache is still
    # treated as an expired legacy pending, never as fresh authority.
    state_manager._sessions.clear()
    _seed_pending(701, 801, tool="record_medical_note")
    fresh_service = AIService(Mock(), _user())
    assert fresh_service is not None
    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=801) is not None
    assert state_manager.get_session(701, 801).pending_confirmation is None


def test_t038_cutover_does_not_interfere_without_legacy_pending(monkeypatch):
    """A fresh, server-bound request has no legacy pending and is untouched."""
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    assert is_legacy_cutover_active() is True
    assert expire_legacy_pending_for_turn(tenant_id=701, user_id=801) is None
    assert state_manager.get_session(701, 801).pending_confirmation is None


def test_t038_expiry_builder_is_replay_safe_and_content_free():
    reply = build_legacy_pending_expired_response(
        {"tool": "create_payment", "params": {"amount": "10.00"}},
        replayed=True,
        request_status="consumed",
    )
    data = reply.data or {}
    assert data["replayed"] is True
    assert data["request_status"] == "consumed"
    assert data["saved"] is False and data["approved"] is False
    assert "10.00" not in json.dumps(data, ensure_ascii=False)


def test_t038_current_durable_pointer_classification():
    """Only a pointer carrying a durable draft binding is treated as current."""
    assert is_current_durable_pending({"tool": "create_patient", "action_id": "a-1"}) is True
    assert is_current_durable_pending({"tool": "create_patient", "draft_id": "d-1"}) is True
    # A legacy in-memory pointer has neither key, even with a staged tool.
    assert is_current_durable_pending({"tool": "create_appointment", "params": {}}) is False
    assert is_current_durable_pending(None) is False
    assert is_current_durable_pending("action_id") is False


def test_t038_expiry_projects_only_canonical_tools():
    """An arbitrary in-memory tool string is never echoed as authority."""
    unsafe = build_legacy_pending_expired_response(
        {"tool": "DROP TABLE patients; --", "params": {"secret": 1}}
    )
    unsafe_data = unsafe.data or {}
    assert "pending_tool" not in unsafe_data
    assert "DROP TABLE" not in json.dumps(unsafe_data, ensure_ascii=False)
    canonical = build_legacy_pending_expired_response({"tool": "create_appointment"})
    assert (canonical.data or {})["pending_tool"] == "create_appointment"


def test_t038_unbound_ack_response_is_zero_charge_and_content_free():
    reply = build_unbound_ack_response(replayed=True)
    data = reply.data or {}
    assert reply.success is True and reply.tool == "response"
    assert reply.risk_level == "CONFIRMATION_REQUIRED"
    assert data["status"] == UNBOUND_ACK_STATUS
    assert data["saved"] is False and data["approved"] is False
    assert data["executed"] is False and data["replayed"] is True
    assert "pending_tool" not in data
    assert "create_patient" not in json.dumps(data, ensure_ascii=False)


@pytest.mark.asyncio
async def test_t038_unbound_ack_without_memory_is_zero_charge(monkeypatch):
    """A bare ack repeat with no pointer/receipt never falls through to a write."""
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    monkeypatch.setattr(
        "backend.services.ai_service.get_agent",
        lambda: SimpleNamespace(mock_mode=True),
    )
    service = AIService(Mock(), _user())
    reply = await service.process_query("نعم", idempotency_key="t038-unbound-repeat")
    data = reply.data or {}
    assert data["status"] == UNBOUND_ACK_STATUS
    assert data["saved"] is False and data["approved"] is False
    # A fresh key with no stored receipt is not a replay (R2 boundary item 5).
    assert data["replayed"] is False


# ---------------------------------------------------------------------------
# Service-level legacy text acknowledgement (no provider, no DB writes)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", ["نعم", "تمام", "yes", "لا", "cancel"])
async def test_t038_text_ack_never_executes_or_charges_under_cutover(
    monkeypatch, ack
):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    monkeypatch.setattr(
        "backend.services.ai_service.get_agent",
        lambda: SimpleNamespace(mock_mode=True),
    )
    _seed_pending(701, 801, action_id="legacy-action")

    service = AIService(Mock(), _user())
    reply = await service.process_query(ack, idempotency_key="t038-ack-key")

    assert reply.tool == "response"
    assert (reply.data or {}).get("status") == LEGACY_PENDING_EXPIRED_STATUS
    assert (reply.data or {}).get("saved") is False
    assert (reply.data or {}).get("approved") is False
    assert state_manager.get_session(701, 801).pending_confirmation is None


@pytest.mark.asyncio
async def test_t038_default_version_keeps_legacy_preview_contract(monkeypatch):
    monkeypatch.delenv(CUTOVER_ENV, raising=False)
    monkeypatch.setattr(
        "backend.services.ai_service.get_agent",
        lambda: SimpleNamespace(mock_mode=True),
    )
    _seed_pending(701, 801)

    # An admin role avoids the doctor-only live visibility recheck; the point of
    # this case is the unchanged preview envelope, not patient visibility.
    service = AIService(Mock(), _user(role="admin"))
    reply = await service.process_query("نعم")

    assert reply.success is True
    assert reply.tool == "response"
    assert reply.risk_level == "CONFIRMATION_REQUIRED"
    assert (reply.data or {}).get("saved") is False
    assert (reply.data or {}).get("approved") is False
    assert (reply.data or {}).get("status") == "unsaved_draft"
    assert "legacy_pending_expired" not in (reply.data or {})


# ---------------------------------------------------------------------------
# PostgreSQL 14 invariance / isolation / compatibility
# ---------------------------------------------------------------------------


def _snapshot(sync_engine, statement) -> list[tuple]:
    with Session(sync_engine) as session:
        session.execute(text("SET LOCAL rls.tenant_id = '1'"))
        return [tuple(row) for row in session.execute(text(statement)).fetchall()]


@pytest.mark.asyncio
async def test_t038_pg_new_conversation_has_no_derived_history(
    pg_t020_env, pg_t038_state  # noqa: F811 - PG14 fixtures
):
    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        sync_engine = create_engine(pg_t020_env["admin_url"], future=True)
        # Seed a real historical AILog row *with free-text content* before the
        # check.  A fresh private conversation must not derive history from it,
        # and the exact historical values must survive untouched (D28: no
        # backfill of old content into private chats or executable commands).
        with sync_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ai_logs (trace_id, tenant_id, user_id, username, intent, "
                    "tool, status, policy_check, scribe_mode, input_text, output_text) "
                    "VALUES ('t038-historical-ailog', 1, 101, 't038-doctor', 'chat', "
                    "'response', 'SUCCESS', true, false, "
                    "'historical patient free text', 'historical assistant free text')"
                )
            )
        historical_select = (
            "SELECT trace_id, tenant_id, user_id, tool, status, input_text, output_text "
            "FROM ai_logs WHERE trace_id = 't038-historical-ailog' ORDER BY id"
        )
        seeded_logs = _snapshot(sync_engine, historical_select)
        assert seeded_logs == [(
            "t038-historical-ailog", 1, 101, "response", "SUCCESS",
            "historical patient free text", "historical assistant free text",
        )]
        before_logs = seeded_logs

        async with _http_client_for_user(factory, doc1) as client:
            # Old compatibility routes remain available and shaped as before.
            tools = await client.get("/api/v1/ai/tools")
            assert tools.status_code == 200, tools.text
            tool_names = {t["name"] for t in tools.json()["data"]}
            assert {"get_patient_file", "create_payment", "smart_book_appointment"} <= tool_names

            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201, created.text
            conv_id = created.json()["data"]["id"]

            detail = await client.get(f"/api/v1/ai/conversations/{conv_id}")
            assert detail.status_code == 200, detail.text
            assert detail.json()["data"]["messages"] == []

        after_logs = _snapshot(sync_engine, historical_select)
        # Exact historical values are preserved: the seeded row is neither
        # converted into chat history nor rewritten by the cutover preparation.
        assert after_logs == before_logs == seeded_logs  # AILog is diagnostic-only
        with Session(sync_engine) as session:
            session.execute(text("SET LOCAL rls.tenant_id = '1'"))
            assert session.scalar(
                select(models.AssistantMessage).where(
                    models.AssistantMessage.conversation_id == conv_id
                )
            ) is None  # no expression of legacy AILog rows into private history
            assert session.scalar(select(models.AssistantActionDraft)) is None
            assert session.scalar(select(models.AssistantExecution)) is None
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t038_pg_legacy_ack_leaves_history_and_accounting_unchanged(
    pg_t020_env, pg_t038_state, monkeypatch  # noqa: F811 - PG14 fixtures
):
    monkeypatch.setenv(CUTOVER_ENV, "durable-v1")
    monkeypatch.setattr(
        "backend.services.ai_service.get_agent",
        lambda: SimpleNamespace(mock_mode=True),
    )
    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        doc_c2 = await _load_user(factory, 201, 2)
        sync_engine = create_engine(pg_t020_env["admin_url"], future=True)
        with sync_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ai_logs (trace_id, tenant_id, user_id, username, intent, "
                    "tool, status, policy_check, scribe_mode) "
                    "VALUES ('t038-historical-log', 1, 101, 't038-doctor', 'chat', "
                    "'response', 'SUCCESS', true, false)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO ai_quota_windows (tenant_id, local_date, start_utc, end_utc, "
                    "timezone, reserved_count, consumed_count, uncertain_count, created_at, updated_at) "
                    "VALUES (1, DATE '2026-11-19', TIMESTAMP '2026-11-19 00:00:00', "
                    "TIMESTAMP '2026-11-20 00:00:00', 'Africa/Cairo', 1, 3, 0, "
                    "TIMESTAMP '2026-11-19 08:00:00', TIMESTAMP '2026-11-19 08:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO payments (patient_id, doctor_id, amount, date, notes, tenant_id) "
                    "VALUES (1001, 101, 123.45, TIMESTAMP '2026-11-18 10:00:00', "
                    "'t038-historical-payment', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO appointments (patient_id, doctor_id, date_time, duration_minutes, "
                    "status, notes, tenant_id, version_id) "
                    "VALUES (1001, 101, TIMESTAMP '2026-11-18 11:00:00', 30, 'Scheduled', "
                    "'t038-historical-booking', 1, 1)"
                )
            )

        snapshots = {
            "ai_logs": _snapshot(
                sync_engine,
                "SELECT id, trace_id, tenant_id, user_id, tool, status, input_text, output_text "
                "FROM ai_logs WHERE trace_id = 't038-historical-log' ORDER BY id",
            ),
            "quota": _snapshot(
                sync_engine,
                "SELECT id, tenant_id, local_date, reserved_count, consumed_count, uncertain_count "
                "FROM ai_quota_windows ORDER BY id",
            ),
            "payments": _snapshot(
                sync_engine, "SELECT id, patient_id, amount, notes, tenant_id FROM payments ORDER BY id"
            ),
            "appointments": _snapshot(
                sync_engine,
                "SELECT id, patient_id, doctor_id, date_time, notes, version_id "
                "FROM appointments ORDER BY id",
            ),
            "drafts": _snapshot(
                sync_engine, "SELECT id, action_id, state FROM assistant_action_drafts ORDER BY id"
            ),
            "executions": _snapshot(
                sync_engine, "SELECT id, action_id, state FROM assistant_executions ORDER BY id"
            ),
            "messages": _snapshot(
                sync_engine, "SELECT id, conversation_id FROM assistant_messages ORDER BY id"
            ),
        }

        # Old text acknowledgement with a restored legacy pending pointer.
        state_manager.update_session(
            doc1.tenant_id,
            doc1.id,
            {"pending_confirmation": {"tool": "create_payment", "params": {"patient_id": 1001}}},
        )
        state_manager.update_session(
            doc_c2.tenant_id,
            doc_c2.id,
            {"pending_confirmation": {"tool": "create_payment", "params": {"patient_id": 2001}}},
        )
        async with factory() as db_session:
            service = AIService(db_session, doc1)
            reply = await service.process_query("نعم", idempotency_key="t038-pg-ack")

        assert reply.tool == "response"
        data = reply.data or {}
        assert data["status"] == LEGACY_PENDING_EXPIRED_STATUS
        assert data["saved"] is False and data["approved"] is False
        assert state_manager.get_session(doc1.tenant_id, doc1.id).pending_confirmation is None
        # Cross-tenant/person legacy pending is untouched by this actor's cutover.
        assert (
            state_manager.get_session(doc_c2.tenant_id, doc_c2.id).pending_confirmation["tool"]
            == "create_payment"
        )

        # A client replay with an old cache restoring the same legacy pending
        # cannot start a second write or charge a second unit: it is expired
        # again with the same truthful, safe outcome.
        state_manager.update_session(
            doc1.tenant_id,
            doc1.id,
            {"pending_confirmation": {"tool": "create_payment", "params": {"patient_id": 1001}}},
        )
        async with factory() as replay_db:
            replay = await AIService(replay_db, doc1).process_query(
                "نعم", idempotency_key="t038-pg-ack"
            )
        assert replay.tool == "response"
        assert (replay.data or {}).get("status") == LEGACY_PENDING_EXPIRED_STATUS
        assert (replay.data or {}).get("saved") is False
        assert (replay.data or {}).get("approved") is False
        assert state_manager.get_session(doc1.tenant_id, doc1.id).pending_confirmation is None

        for label, before in snapshots.items():
            after = _snapshot(
                sync_engine,
                {
                    "ai_logs": "SELECT id, trace_id, tenant_id, user_id, tool, status, input_text, output_text FROM ai_logs WHERE trace_id = 't038-historical-log' ORDER BY id",
                    "quota": "SELECT id, tenant_id, local_date, reserved_count, consumed_count, uncertain_count FROM ai_quota_windows ORDER BY id",
                    "payments": "SELECT id, patient_id, amount, notes, tenant_id FROM payments ORDER BY id",
                    "appointments": "SELECT id, patient_id, doctor_id, date_time, notes, version_id FROM appointments ORDER BY id",
                    "drafts": "SELECT id, action_id, state FROM assistant_action_drafts ORDER BY id",
                    "executions": "SELECT id, action_id, state FROM assistant_executions ORDER BY id",
                    "messages": "SELECT id, conversation_id FROM assistant_messages ORDER BY id",
                }[label],
            )
            assert after == before, f"{label} changed during legacy cutover"

        # The only AILog write this request may make is a content-free diagnostic;
        # no legacy command, patient text or draft payload is backfilled.
        with Session(sync_engine) as session:
            session.execute(text("SET LOCAL rls.tenant_id = '1'"))
            content_rows = session.execute(
                text(
                    "SELECT count(*) FROM ai_logs WHERE input_text IS NOT NULL "
                    "OR output_text IS NOT NULL OR tool_params IS NOT NULL "
                    "OR tool_result IS NOT NULL"
                )
            ).scalar_one()
            assert content_rows == 0

        async with _http_client_for_user(factory, doc_c2) as client:
            listing = await client.get("/api/v1/ai/conversations")
            assert listing.status_code == 200, listing.text
            assert listing.json()["data"] == []  # tenant 2 cannot see tenant 1 state
        sync_engine.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t038_pg_unverifiable_durable_pointer_is_not_current(
    pg_t020_env, pg_t038_state  # noqa: F811 - PG14 fixtures
):
    """Absent/legacy pointers never pass exact scoped durable-binding validation."""
    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doc1 = await _load_user(factory, 101, 1)
        async with factory() as db:
            service = AIService(db, doc1)
            # No draft exists for this claimed action_id -> absent path.
            assert await service._has_current_durable_binding(
                {"tool": "create_patient", "action_id": "t038-absent-action"}
            ) is False
            # A legacy pointer never carries a durable binding.
            assert await service._has_current_durable_binding(
                {"tool": "create_appointment", "params": {"patient_id": 1001}}
            ) is False
    finally:
        await engine.dispose()


@pytest.fixture
async def cutover(pg_t020_env, pg_t038_state, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ASSISTANT_LEGACY_CUTOVER_VERSION", "durable-v1")
    provider = AsyncMock(side_effect=AssertionError("Unexpected external inference"))
    agent = AIAgent()
    agent.client = make_async_test_double(provider)
    monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)
    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monitor = create_engine(pg_t020_env["admin_url"], future=True)
    doc = await _load_user(factory, 101, 1)
    try:
        async with _http_client_for_user(factory, doc) as client:
            yield client, factory, monitor, provider
    finally:
        monitor.dispose()
        await engine.dispose()


def db_snapshot(engine):
    with engine.connect() as conn:
        return (
            list(conn.execute(text(
                "SELECT reservation_id, status, reconciliation_notes FROM ai_reservations ORDER BY reservation_id"
            ))),
            list(conn.execute(text(
                "SELECT tenant_id, reserved_count, consumed_count, uncertain_count FROM ai_quota_windows ORDER BY id"
            ))),
            conn.scalar(text("SELECT count(*) FROM assistant_executions")),
            conn.scalar(text("SELECT count(*) FROM appointments")),
            conn.scalar(text("SELECT count(*) FROM payments")),
        )


async def old_receipt(factory, prompt, key, *, action_state="pending_confirmation"):
    async with factory() as db:
        reservation = await AIQuotaService.async_reserve_quota(
            db, 1, 101, "ai_chat", {"text": prompt, "context": None}, idempotency_key=key
        )
        await AIQuotaService.async_finalize_reservation(
            db,
            reservation.reservation_id,
            "CONSUMED",
            tenant_id=1,
            reconciliation_notes=AIQuotaService.build_chat_receipt(
                "confirmation_required", tool="create_appointment", action_state=action_state,
                tenant_id=1, patient_id=1001,
            ),
        )
    return reservation.reservation_id


@pytest.mark.asyncio
async def test_current_collecting_draft_survives_compatibility_ack(cutover):
    client, _, monitor, provider = cutover
    started = await client.post("/api/v1/ai/query", json={
        "text": "Register new patient Hani Amin, age 29",
        "idempotency_key": "codex-t038-fresh",
    })
    assert started.status_code == 200, started.text
    draft = started.json()["data"]["action_drafts"][0]
    assert draft["state"] == "collecting"
    before = db_snapshot(monitor)
    acknowledgement = await client.post("/api/v1/ai/query", json={
        "text": "نعم", "confirmed": True,
    })
    assert acknowledgement.status_code == 200, acknowledgement.text
    assert acknowledgement.json()["data"]["saved"] is False
    assert db_snapshot(monitor) == before
    followup = await client.post("/api/v1/ai/query", json={
        "text": "01577337703", "idempotency_key": "codex-t038-fresh-followup",
    })
    assert followup.status_code == 200, followup.text
    ready = followup.json()["data"]["action_drafts"][0]
    assert (ready["action_id"], ready["state"], ready["version"]) == (
        draft["action_id"], "ready", 2,
    )
    confirmed = await client.post(f"/api/v1/ai/actions/{ready['action_id']}/confirm", json={
        "version": ready["version"], "challenge": ready["confirmation_challenge"],
        "idempotency_key": "codex-t038-fresh-confirm",
    })
    assert confirmed.status_code == 200, confirmed.text
    assert db_snapshot(monitor)[2] == before[2] + 1
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_receipt_replay_after_restart_expires_without_resettling(cutover):
    client, factory, monitor, provider = cutover
    prompt, key = "احجز موعد للمريض المسجّل", "codex-t038-old-preview"
    await old_receipt(factory, prompt, key)
    before = db_snapshot(monitor)
    state_manager._sessions.clear()
    for _ in range(2):
        result = await client.post("/api/v1/ai/query", json={"text": prompt, "idempotency_key": key})
        assert result.status_code == 200, result.text
        assert result.json()["data"]["status"] == "legacy_pending_expired"
        assert result.json()["data"]["request_status"] == "CONSUMED"
        assert result.json()["data"]["replayed"] is True
        assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_replay_of_old_receipt_preserves_unrelated_current_pointer(cutover):
    client, factory, _, provider = cutover
    prompt, key = "احجز موعد للمريض المسجّل", "codex-t038-replay-unrelated"
    await old_receipt(factory, prompt, key)
    current = await client.post("/api/v1/ai/query", json={
        "text": "Register new patient Hani Amin, age 29",
        "idempotency_key": "codex-t038-unrelated-draft",
    })
    assert current.status_code == 200, current.text
    snapshot = state_manager.get_session(1, 101).pending_confirmation.copy()
    result = await client.post("/api/v1/ai/query", json={"text": prompt, "idempotency_key": key})
    assert result.status_code == 200, result.text
    assert state_manager.get_session(1, 101).pending_confirmation == snapshot
    assert result.json()["data"]["status"] == "legacy_pending_expired"
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_bare_repeated_confirmation_after_restart_does_not_infer(cutover):
    client, _, monitor, provider = cutover
    before = db_snapshot(monitor)
    state_manager.update_session(1, 101, {"pending_confirmation": {
        "tool": "create_appointment", "params": {"patient_id": 1001},
    }})
    body = {"text": "نعم", "confirmed": True, "idempotency_key": "codex-t038-repeat"}
    first = await client.post("/api/v1/ai/query", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["status"] == "legacy_pending_expired"
    state_manager._sessions.clear()
    second = await client.post("/api/v1/ai/query", json=body)
    assert second.status_code == 200, second.text
    provider.assert_not_awaited()
    assert second.json()["data"]["saved"] is False
    assert second.json()["data"]["approved"] is False
    assert db_snapshot(monitor) == before


async def prepare_current_registration(client, key):
    result = await client.post("/api/v1/ai/query", json={
        "text": "Register new patient Hani Amin, age 29",
        "idempotency_key": key,
    })
    assert result.status_code == 200, result.text
    draft = result.json()["data"]["action_drafts"][0]
    assert draft["state"] == "collecting"
    return draft


@pytest.mark.asyncio
async def test_executing_historical_receipt_retains_pending_outcome(cutover):  # noqa: F811
    client, factory, monitor, provider = cutover
    prompt, key = "احجز موعد للمريض المسجّل", "codex-t038-executing-historical"
    await old_receipt(factory, prompt, key, action_state="executing")
    before = db_snapshot(monitor)
    result = await client.post("/api/v1/ai/query", json={"text": prompt, "idempotency_key": key})
    assert result.status_code == 200, result.text
    response = result.json()
    assert response["success"] is False, response
    assert response["error"] == "request_pending"
    assert response["data"]["action_state"] == "executing"
    assert response["data"]["replayed"] is True
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_current_legacy_route_text_cancel_retains_supported_behavior(cutover):  # noqa: F811
    client, _, monitor, provider = cutover
    draft = await prepare_current_registration(client, "codex-t038-cancel-current-draft")
    before = db_snapshot(monitor)
    result = await client.post("/api/v1/ai/query", json={"text": "لا"})
    assert result.status_code == 200, result.text
    assert result.json()["data"]["action_state"] == "cancelled", result.text
    detail = await client.get(f"/api/v1/ai/actions/{draft['action_id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["state"] == "cancelled", detail.text
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_mismatched_draft_id_does_not_validate_current_action_id(cutover):  # noqa: F811
    client, _, monitor, provider = cutover
    draft = await prepare_current_registration(client, "codex-t038-exact-durable-binding")
    pointer = dict(state_manager.get_session(1, 101).pending_confirmation)
    assert pointer["action_id"] == draft["action_id"]
    pointer["draft_id"] = "00000000-0000-0000-0000-000000000001"
    state_manager.update_session(1, 101, {"pending_confirmation": pointer})
    before = db_snapshot(monitor)
    result = await client.post("/api/v1/ai/query", json={"text": "نعم"})
    assert result.status_code == 200, result.text
    assert result.json()["data"]["status"] == "legacy_pending_expired", result.text
    assert state_manager.get_session(1, 101).pending_confirmation is None
    detail = await client.get(f"/api/v1/ai/actions/{draft['action_id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["data"]["state"] == "collecting"
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_replay_does_not_clear_new_pointer_after_scoped_lookup(cutover, monkeypatch):  # noqa: F811
    client, factory, monitor, provider = cutover
    draft = await prepare_current_registration(client, "codex-t038-concurrent-current-draft")
    current = dict(state_manager.get_session(1, 101).pending_confirmation)
    prompt, key = "احجز موعد للمريض المسجّل", "codex-t038-correlated-legacy"
    old_id = await old_receipt(factory, prompt, key)
    state_manager.update_session(1, 101, {"pending_confirmation": {
        "tool": "create_appointment", "action_id": "synthetic-stale-action-without-draft",
        "parent_reservation_id": old_id,
    }})
    previous = AIService._has_current_durable_binding

    async def complete_overlapping_turn(self, pending):
        answer = await previous(self, pending)
        if pending and pending.get("parent_reservation_id") == old_id:
            state_manager.update_session(1, 101, {"pending_confirmation": current})
        return answer

    monkeypatch.setattr(AIService, "_has_current_durable_binding", complete_overlapping_turn)
    before = db_snapshot(monitor)
    result = await client.post("/api/v1/ai/query", json={"text": prompt, "idempotency_key": key})
    assert result.status_code == 200, result.text
    assert result.json()["data"]["status"] == "legacy_pending_expired", result.text
    assert state_manager.get_session(1, 101).pending_confirmation == current
    assert current["action_id"] == draft["action_id"]
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_unused_idempotency_key_does_not_claim_replay(cutover):  # noqa: F811
    client, _, monitor, provider = cutover
    before = db_snapshot(monitor)
    result = await client.post("/api/v1/ai/query", json={
        "text": "نعم", "idempotency_key": "codex-t038-not-a-stored-replay",
    })
    assert result.status_code == 200, result.text
    assert result.json()["data"]["replayed"] is False, result.text
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_cutover_cancel_key_replays_original_after_restart(cutover):  # noqa: F811
    client, _, monitor, provider = cutover
    first_draft = await prepare_current_registration(client, "codex-t038-draft-before-keyed-cancel")
    key = "codex-t038-keyed-cancel"
    body = {"text": "لا", "idempotency_key": key}
    reply = await client.post("/api/v1/ai/query", json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["data"]["action_state"] == "cancelled", reply.text
    state_manager._sessions.clear()
    second_draft = await prepare_current_registration(client, "codex-t038-draft-after-keyed-cancel")
    assert first_draft["action_id"] != second_draft["action_id"]
    before = db_snapshot(monitor)
    changed = await client.post("/api/v1/ai/query", json={"text": "نعم", "idempotency_key": key})
    replay = await client.post("/api/v1/ai/query", json=body)
    assert replay.status_code == 200, replay.text
    second = await client.get(f"/api/v1/ai/actions/{second_draft['action_id']}")
    assert second.status_code == 200, second.text
    assert second.json()["data"]["state"] == "collecting", second.text
    assert changed.status_code == 200, changed.text
    assert changed.json()["error"] == "idempotency_conflict", changed.text
    replay_data = replay.json()["data"]
    assert replay_data["action_state"] == "cancelled"
    assert replay_data["replayed"] is True
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()


@pytest.mark.asyncio
async def test_indeterminate_lookup_does_not_claim_legacy_expiry(cutover, monkeypatch):  # noqa: F811
    client, factory, monitor, provider = cutover
    prompt, key = "احجز موعد للمريض المسجّل", "codex-t038-old-receipt-db-unavailable"
    reservation_id = await old_receipt(factory, prompt, key)
    pending = {"tool": "create_appointment", "action_id": "indeterminate", "parent_reservation_id": reservation_id}
    state_manager.update_session(1, 101, {"pending_confirmation": pending})

    async def unavailable(self, pointer):
        assert pointer == pending
        return None

    monkeypatch.setattr(AIService, "_has_current_durable_binding", unavailable)
    before = db_snapshot(monitor)
    reply = await client.post("/api/v1/ai/query", json={"text": prompt, "idempotency_key": key})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["success"] is False, reply.text
    assert body["error"] == "confirmation_state_unavailable", reply.text
    assert not body["data"].get("legacy_pending_expired")
    assert state_manager.get_session(1, 101).pending_confirmation == pending
    assert db_snapshot(monitor) == before
    provider.assert_not_awaited()
