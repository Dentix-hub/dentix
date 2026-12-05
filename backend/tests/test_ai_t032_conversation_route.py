"""T032 — restricted-role, real conversation-route regression (synthetic only).

Exercises the real `conversation /send` execute -> response -> encrypted-history
-> restored-result contract with a doctor actor and a synthetic provider double.
The doctor has PATIENT_READ but not RECEIVABLE_READ, so the raw per-row treatment
cost returned by `get_patient_file` must never appear in the live response, the
stored assistant message, the idempotent replay or GET /requests/{id}.

The heavy PostgreSQL 14 fixture and helpers are reused verbatim from the T020
suite, so this test is gated by the same local PG14 harness and uses no real
provider, network, clinic data or secret.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend import models
from backend.ai.agent.core import AIAgent
from backend.services.assistant_application_service import AssistantApplicationService
from backend.services.assistant_conversations_service import _bind_postgres_rls_context
from backend.tests.provider_profile_test_helper import make_async_test_double
from backend.tests.test_ai_t020_wired_conversation_and_diagnostics import (
    _clean_t020_state,
    _completion,
    _http_client_for_user,
    _load_user,
    pg_t020_env,
)

RAW_COST = "777.77"


@pytest.mark.asyncio
async def test_t032_doctor_conversation_hides_raw_cost_in_response_and_history(
    _clean_t020_state, pg_t020_env, monkeypatch  # noqa: F811
):
    # Seed one synthetic treatment with a distinctive price on the visible
    # patient (1001, assigned to doctor 101 in the shared PG14 fixture).
    sync_engine = create_engine(pg_t020_env["admin_url"], future=True)
    try:
        with Session(sync_engine) as session:
            session.execute(text("SET LOCAL rls.tenant_id = '1'"))
            session.add(
                models.Treatment(
                    id=990001,
                    patient_id=1001,
                    tenant_id=1,
                    procedure="Synthetic T032 Crown",
                    cost=Decimal(RAW_COST),
                    discount=Decimal("0"),
                    date=datetime.utcnow(),
                    is_deleted=False,
                )
            )
            session.commit()
    finally:
        sync_engine.dispose()

    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        doctor = await _load_user(factory, 101, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                return_value=_completion(
                    json.dumps(
                        {
                            "tool": "get_patient_file",
                            "parameters": {"patient_name": "Ahmed Visible Patient"},
                            "message": "ملف المريض",
                        },
                        ensure_ascii=False,
                    )
                )
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, doctor) as client:
            conv_res = await client.post(
                "/api/v1/ai/conversations",
                json={"kind": "patient", "patient_id": 1001},
            )
            assert conv_res.status_code == 201, conv_res.text
            conv_id = conv_res.json()["data"]["id"]

            turn = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/send",
                json={"text": "اعرض ملف Ahmed Visible Patient", "client_request_id": "t032-file-1"},
            )
            assert turn.status_code == 200, turn.text
            body = turn.json()
            data = body["data"]
            assert data["outcome_type"] == "answer"
            assert data["tool"] == "get_patient_file"
            assert RAW_COST not in json.dumps(body, ensure_ascii=False)

            projected = data["data"]
            treatments = projected.get("recent_treatments") or []
            assert treatments, "synthetic treatment was not returned"
            assert all("cost" not in row for row in treatments)
            costs = (projected.get("display") or {}).get("treatment_costs") or []
            assert costs and all(
                c.get("state") in {"permission_redacted", "redacted"} or c.get("value") is None
                for c in costs
            )

            request_id = data["request_id"]

            # Idempotent replay of the same turn must rehydrate the already
            # projected payload — never the raw handler result from history.
            replay = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/send",
                json={"text": "اعرض ملف Ahmed Visible Patient", "client_request_id": "t032-file-1"},
            )
            assert replay.status_code == 200, replay.text
            assert RAW_COST not in json.dumps(replay.json(), ensure_ascii=False)

            restored = await client.get(f"/api/v1/ai/requests/{request_id}")
            assert restored.status_code == 200, restored.text
            restored_body = restored.json()
            assert RAW_COST not in json.dumps(restored_body, ensure_ascii=False)
            restored_data = (restored_body.get("data") or {}).get("data") or {}
            if restored_data.get("recent_treatments"):
                assert all("cost" not in row for row in restored_data["recent_treatments"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t032_financial_history_is_rechecked_after_role_change(
    _clean_t020_state, pg_t020_env, monkeypatch  # noqa: F811
):
    """An owner's prior finance response remains subject to current permission."""
    raw_cost = "13579.24"
    sync_engine = create_engine(pg_t020_env["admin_url"], future=True)
    try:
        with Session(sync_engine) as session:
            session.execute(text("SET LOCAL rls.tenant_id = '1'"))
            session.add(
                models.Expense(
                    id=990032,
                    tenant_id=1,
                    item_name="Synthetic expense",
                    category="Synthetic",
                    cost=Decimal(raw_cost),
                    date=datetime.utcnow().date(),
                )
            )
            session.commit()
    finally:
        sync_engine.dispose()

    engine = create_async_engine(pg_t020_env["restricted_async_url"], future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        owner = await _load_user(factory, 102, 1)
        agent = AIAgent()
        agent.client = make_async_test_double(
            AsyncMock(
                return_value=_completion(
                    json.dumps({"tool": "get_expenses", "parameters": {"period": "month"}})
                )
            )
        )
        monkeypatch.setattr("backend.services.ai_service.get_agent", lambda: agent)

        async with _http_client_for_user(factory, owner) as client:
            created = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert created.status_code == 201, created.text
            conv_id = created.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/send",
                json={"text": "اعرض المصروفات هذا الشهر", "client_request_id": "t032-expenses-1"},
            )
            assert turn.status_code == 200, turn.text
            assert turn.json()["data"]["tool"] == "get_expenses", turn.text
            assert raw_cost in turn.text, "Authorized expense source was not exercised"
            request_id = turn.json()["data"]["request_id"]

            # Authorized history/request reads must keep working BEFORE the role
            # change: re-projection is applied only when the current actor is
            # denied the read's finance fields.
            before_conv = await client.get(f"/api/v1/ai/conversations/{conv_id}")
            before_request = await client.get(f"/api/v1/ai/requests/{request_id}")
            assert before_conv.status_code in {200, 403}, before_conv.text
            assert before_request.status_code in {200, 403}, before_request.text
            assert raw_cost in before_conv.text, "Authorized conversation history regressed"
            assert raw_cost in before_request.text, "Authorized request restore regressed"

        owner.role = "doctor"
        async with _http_client_for_user(factory, owner) as client:
            restored = await client.get(f"/api/v1/ai/conversations/{conv_id}")
            request = await client.get(f"/api/v1/ai/requests/{request_id}")
            replay = await client.post(
                f"/api/v1/ai/conversations/{conv_id}/send",
                json={"text": "اعرض المصروفات هذا الشهر", "client_request_id": "t032-expenses-1"},
            )
            assert restored.status_code in {200, 403}, restored.text
            assert request.status_code in {200, 403}, request.text
            # A doctor cannot re-dispatch get_expenses; 200 (replayed projection)
            # and 403 (tool RBAC on the send path) are both safe outcomes.
            assert replay.status_code in {200, 403}, replay.text
            assert raw_cost not in restored.text
            assert raw_cost not in request.text
            assert raw_cost not in replay.text

            # Provider-facing history assembly (synthetic; no provider dispatch)
            # re-checks the same recorded tool provenance.
            async with factory() as db:
                await _bind_postgres_rls_context(db, tenant_id=1, user_id=int(owner.id))
                app = AssistantApplicationService(db, owner, tenant_id=1)
                history = await app._load_server_history(conv_id)
            assert history
            assert all(raw_cost not in message["content"] for message in history)
    finally:
        await engine.dispose()
