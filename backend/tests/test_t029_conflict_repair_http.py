"""T029 restricted-role PG14 HTTP regression for effect-free slot-conflict repair.

Synthetic fixtures only. Exercises the ordinary /send, action PATCH and confirm routes
with the fake writer registry supplied by the T023 harness (zero provider traffic).
"""

# ruff: noqa: F811  (pytest fixtures are imported then injected as same-named test params)
import asyncio

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.models import Appointment, AssistantActionDraft, Patient
from backend.models.ai_accounting import AIReservation
from backend.tests.test_ai_t023_patient_registration import (
    pg_t023_env,  # noqa: F401
    _t023_env,  # noqa: F401
    _http_client_for_user,
    _load_user,
)


@pytest.mark.asyncio
async def test_t029_effect_free_conflict_is_repaired_without_reusing_failed_receipt(
    pg_t023_env, _t023_env
):
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert convo.status_code == 201
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": (
                        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
                        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
                        "ثم سجل له دفعة 200 جنيه بعد نجاح الحجز."
                    ),
                    "client_request_id": "t029-repair-root",
                },
            )
            assert turn.status_code == 200, turn.text
            groups = turn.json()["data"].get("action_groups", [])
            assert len(groups) == 1
            assert len(groups[0]["steps"]) == 3
            root, book, pay = turn.json()["data"]["action_drafts"]

            async def confirm(draft, key):
                return await client.post(
                    f"/api/v1/ai/actions/{draft['action_id']}/confirm",
                    json={
                        "version": draft["version"],
                        "challenge": draft["confirmation_challenge"],
                        "idempotency_key": key,
                    },
                )

            async def reload(draft):
                res = await client.get(f"/api/v1/ai/actions/{draft['action_id']}")
                assert res.status_code == 200, res.text
                return res.json()["data"]

            registered = await confirm(root, "t029-repair-once")
            assert registered.status_code == 200, registered.text
            patient_id = int(registered.json()["data"]["target_entity_id"])

            book = await reload(book)
            assert book["patient_id"] == patient_id
            if not book["confirmation_eligible"]:
                doctor_patch = await client.patch(
                    f"/api/v1/ai/actions/{book['action_id']}",
                    json={"version": book["version"], "parameters": {"doctor_id": 101, "duration": 30}},
                )
                assert doctor_patch.status_code == 200, doctor_patch.text
                book = doctor_patch.json()["data"]
            assert book["confirmation_eligible"], (book["warnings"], book["missing_fields"])

            fixture_engine = create_engine(pg_t023_env["admin_url"])
            try:
                with Session(fixture_engine) as seed:
                    seed.add(
                        Appointment(
                            tenant_id=1,
                            patient_id=1001,
                            doctor_id=book["doctor_id"] or 101,
                            date_time=__import__("datetime").datetime(2030, 1, 15, 10),
                            duration_minutes=30,
                            status="Scheduled",
                        )
                    )
                    seed.commit()
            finally:
                fixture_engine.dispose()

            failed = await confirm(book, "t029-repair-conflict")
            assert failed.status_code == 409, failed.text
            assert failed.json()["data"]["outcome_code"] == "slot_conflict"
            pay_after = await reload(pay)
            assert not pay_after["confirmation_eligible"]

            failed_version = book["version"]
            repair = await client.patch(
                f"/api/v1/ai/actions/{book['action_id']}",
                json={"version": failed_version, "parameters": {"time": "15:30"}},
            )
            assert repair.status_code == 200, repair.text
            corrected = repair.json()["data"]
            assert corrected["confirmation_eligible"], corrected["warnings"]
            assert corrected["version"] > failed_version
            assert corrected["confirmation_challenge"] != book["confirmation_challenge"]

            # The dependent payment must remain blocked until the repaired booking actually
            # succeeds; issuing a new reviewable booking version is not itself success.
            assert not (await reload(pay))["confirmation_eligible"]

            # The old failed version stays immutable and keeps its failed receipt.
            from sqlalchemy import select

            from backend.models import AssistantActionDraft, AssistantExecution

            audit_engine = create_engine(pg_t023_env["admin_url"])
            try:
                with Session(audit_engine) as audit:
                    old_rows = (
                        audit.execute(
                            select(AssistantActionDraft).where(
                                AssistantActionDraft.tenant_id == 1,
                                AssistantActionDraft.action_id == book["action_id"],
                                AssistantActionDraft.version == failed_version,
                            )
                        )
                    ).scalars().all()
                    assert len(old_rows) == 1
                    assert old_rows[0].state == "failed"
                    old_exec = (
                        audit.execute(
                            select(AssistantExecution).where(
                                AssistantExecution.tenant_id == 1,
                                AssistantExecution.action_id == book["action_id"],
                                AssistantExecution.draft_version == failed_version,
                            )
                        )
                    ).scalar_one_or_none()
                    assert old_exec is not None
                    assert old_exec.state == "failed"
                    assert old_exec.outcome_code == "slot_conflict"
            finally:
                audit_engine.dispose()

            corrected_confirm = await confirm(corrected, "t029-repair-correct")
            assert corrected_confirm.status_code == 200, corrected_confirm.text

            replay = await confirm(root, "t029-repair-once")
            assert replay.status_code == 200
            assert replay.json()["data"]["replayed"]
            assert int(replay.json()["data"]["target_entity_id"]) == patient_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t029_partial_failure_repair_full_get_and_replay(pg_t023_env, _t023_env):
    """GET and same-key send replay stay truthful across a failed step and its repair."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-partial-replay")
            root, book, pay = data["action_drafts"]
            req_id = data["request_id"]
            cid = data["conversation_id"]

            assert (await _confirm(client, root, "t029-partial-root")).status_code == 200
            book = (await client.get(f"/api/v1/ai/actions/{book['action_id']}")).json()["data"]
            if not book["confirmation_eligible"]:
                patched = await client.patch(
                    f"/api/v1/ai/actions/{book['action_id']}",
                    json={"version": book["version"], "parameters": {"doctor_id": 101, "duration": 30}},
                )
                assert patched.status_code == 200, patched.text
                book = patched.json()["data"]

            fixture = create_engine(pg_t023_env["admin_url"])
            try:
                with Session(fixture) as seed:
                    seed.add(
                        Appointment(
                            tenant_id=1,
                            patient_id=1001,
                            doctor_id=book["doctor_id"] or 101,
                            date_time=__import__("datetime").datetime(2030, 1, 15, 10),
                            duration_minutes=30,
                            status="Scheduled",
                        )
                    )
                    seed.commit()
            finally:
                fixture.dispose()

            failed = await _confirm(client, book, "t029-partial-conflict")
            assert failed.status_code == 409, failed.text
            assert failed.json()["data"]["outcome_code"] == "slot_conflict"

            # Full GET shows a truthful partial group: root saved, booking failed, payment
            # blocked on a failed prerequisite with no payment effect.
            partial = (await client.get(f"/api/v1/ai/requests/{req_id}")).json()["data"]
            group = partial["action_groups"][0]
            assert group["status"] == "partial", group
            assert [s["dependency_status"] for s in group["steps"]] == [
                "not_applicable", "satisfied", "blocked_failed"
            ]
            assert group["steps"][0]["saved"] is True
            assert group["steps"][1]["outcome_code"] == "slot_conflict"
            assert group["steps"][2]["saved"] is False

            repaired = await client.patch(
                f"/api/v1/ai/actions/{book['action_id']}",
                json={"version": book["version"], "parameters": {"time": "15:30"}},
            )
            assert repaired.status_code == 200, repaired.text
            corrected = repaired.json()["data"]
            assert (await _confirm(client, corrected, "t029-partial-fixed")).status_code == 200

            # Refresh makes the successor ready, never auto-confirmed.
            refreshed_group = (await client.get(f"/api/v1/ai/requests/{req_id}")).json()["data"]["action_groups"][0]
            assert refreshed_group["status"] == "ready", refreshed_group
            assert refreshed_group["steps"][2]["state"] == "ready"
            assert not refreshed_group["steps"][2]["saved"]

            # Same-key send replay reconstructs the same truthful plan without quota.
            replay = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": _GROUP_TEXT, "client_request_id": "t029-partial-replay"},
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["data"]["replayed"] is True
            assert [s["step_index"] for s in replay.json()["data"]["action_groups"][0]["steps"]] == [0, 1, 2]
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations


@pytest.mark.asyncio
async def test_t029_client_compound_plan_is_not_a_write_path(pg_t023_env, _t023_env):
    """A client proposal with unrelated text must never materialise grouped drafts."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert convo.status_code == 201
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": "ما حالة المريض رامي؟",
                    "compound_plan": {
                        "steps": [
                            {"tool_name": "create_patient", "parameters": {"patient_name": "مختلس"}},
                            {
                                "tool_name": "create_payment",
                                "parameters": {"patient_name": "مختلس", "amount": "1.00"},
                                "depends_on_step": 0,
                            },
                        ]
                    },
                    "client_request_id": "t029-no-client-plan",
                },
            )
            assert turn.status_code == 200, turn.text
            assert turn.json()["data"].get("action_drafts") == []
            assert turn.json()["data"].get("action_groups") == []
    finally:
        await engine.dispose()


_GROUP_TEXT = (
    "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
    "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
    "ثم سجل له دفعة 200 جنيه بعد نجاح الحجز."
)


async def _reservation_count(pg_t023_env) -> int:
    engine = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(engine) as db:
            return len(db.execute(select(AIReservation)).scalars().all())
    finally:
        engine.dispose()


async def _create_group(client, key="t029-group-default"):
    convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
    assert convo.status_code == 201, convo.text
    cid = convo.json()["data"]["id"]
    turn = await client.post(
        f"/api/v1/ai/conversations/{cid}/send",
        json={"text": _GROUP_TEXT, "client_request_id": key},
    )
    assert turn.status_code == 200, turn.text
    return cid, turn.json()["data"]


async def _confirm(client, draft, key):
    return await client.post(
        f"/api/v1/ai/actions/{draft['action_id']}/confirm",
        json={
            "version": draft["version"],
            # A non-eligible step has no minted challenge; a syntactically valid but wrong
            # value still reaches identity/scope and dependency validation (never a write).
            "challenge": draft["confirmation_challenge"] or "invalid-challenge-for-scope-test",
            "idempotency_key": key,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز للمريضة سارة موعد يوم 2030-01-15 الساعة 10 صباحاً",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم سجل دفعة 200 جنيه للمريض كريم بعد نجاح الحجز",
    ],
)
async def test_t029_wrong_patient_text_has_no_writes(pg_t023_env, _t023_env, text):
    """A different named recipient is rejected at the public API with zero side effects."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": text, "client_request_id": "t029-wrong-patient"},
            )
            assert turn.status_code == 422, turn.text
            # The ambiguous turn is rejected before any draft/group preview is produced.
            assert turn.json().get("data", {}).get("action_drafts", []) == []
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(audit) as db:
            assert not db.execute(select(AssistantActionDraft)).scalars().all()
            assert not db.execute(
                select(Patient).where(Patient.name.in_(["رامي نبيل", "سارة", "كريم"]))
            ).scalars().all()
    finally:
        audit.dispose()


@pytest.mark.asyncio
async def test_t029_fresh_group_preview_is_truthful_and_replay_is_free(pg_t023_env, _t023_env):
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-preview-ready")
            groups = data["action_groups"]
            assert len(groups) == 1
            assert groups[0]["status"] == "ready", groups[0]
            steps = groups[0]["steps"]
            assert [s["step_index"] for s in steps] == [0, 1, 2]
            assert [s["dependency_status"] for s in steps] == [
                "not_applicable", "waiting", "waiting"
            ]
            assert steps[0]["confirmation_eligible"] is True
            assert all(not s["confirmation_eligible"] for s in steps[1:])
            assert data["action_drafts"][0]["confirmation_challenge"]

            # Full GET replay reconstructs the same truthful group, not "blocked".
            req_id = data["request_id"]
            fetched = await client.get(f"/api/v1/ai/requests/{req_id}")
            assert fetched.status_code == 200, fetched.text
            refreshed = fetched.json()["data"]
            assert refreshed["action_groups"][0]["status"] == "ready"
            assert [s["dependency_status"] for s in refreshed["action_groups"][0]["steps"]] == [
                "not_applicable", "waiting", "waiting"
            ]

            # Same-key send replay returns the same drafts with no second plan and no quota.
            replay = await client.post(
                f"/api/v1/ai/conversations/{data['conversation_id']}/send",
                json={"text": _GROUP_TEXT, "client_request_id": "t029-preview-ready"},
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["data"]["replayed"] is True
            assert replay.json()["data"]["action_groups"][0]["status"] == "ready"
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations


@pytest.mark.asyncio
async def test_t029_group_scope_and_confirm_guards(pg_t023_env, _t023_env):
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        owner = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, owner) as client:
            _, data = await _create_group(client, "t029-scope")
            root, book, pay = data["action_drafts"]

            # Out-of-order dependent confirm is refused while the root is unconfirmed.
            # A non-eligible step has no challenge, so the public route may reject at
            # schema level (422) or at dependency validation (409); never 200.
            assert (await _confirm(client, book, "t029-out-of-order")).status_code in (409, 422)

            # Stale version is rejected without a write.
            stale = await client.post(
                f"/api/v1/ai/actions/{root['action_id']}/confirm",
                json={
                    "version": root["version"] + 1,
                    "challenge": root["confirmation_challenge"],
                    "idempotency_key": "t029-stale",
                },
            )
            assert stale.status_code == 409, stale.text

            # Concurrent double confirm with distinct keys commits exactly once. Replay the
            # key that actually won the race (never a hard-coded one) and verify its target;
            # re-sending the losing, different key must stay a conflict.
            keys = ("t029-concurrent-a", "t029-concurrent-b")
            results = await asyncio.gather(
                _confirm(client, root, keys[0]),
                _confirm(client, root, keys[1]),
            )
            statuses = [r.status_code for r in results]
            assert statuses.count(200) == 1
            assert statuses.count(409) == 1
            winner = statuses.index(200)
            loser = 1 - winner
            winner_target = int(results[winner].json()["data"]["target_entity_id"])
            replay = await _confirm(client, root, keys[winner])
            assert replay.status_code == 200, replay.text
            assert replay.json()["data"]["replayed"]
            assert int(replay.json()["data"]["target_entity_id"]) == winner_target
            assert (await _confirm(client, root, keys[loser])).status_code == 409

            # Wrong tenant and wrong owner cannot see or confirm the in-scope row.
        foreign_tenant = await _load_user(factory, 201, 2)
        async with _http_client_for_user(factory, foreign_tenant) as foreign_client:
            assert (await foreign_client.get(f"/api/v1/ai/actions/{book['action_id']}")).status_code == 404
            assert (await _confirm(foreign_client, book, "t029-foreign")).status_code == 404
        other_owner = await _load_user(factory, 102, 1)
        async with _http_client_for_user(factory, other_owner) as other_client:
            assert (await other_client.get(f"/api/v1/ai/actions/{book['action_id']}")).status_code == 404
        # The dependent still points at the original successor after the root committed.
        async with _http_client_for_user(factory, owner) as client:
            refreshed = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert refreshed.status_code == 200, refreshed.text
            assert refreshed.json()["data"]["dependency_status"] == "satisfied"
            assert refreshed.json()["data"]["resolved_patient_id"] is not None
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations


@pytest.mark.asyncio
async def test_t029_cancelled_and_inconsistent_links_fail_closed(pg_t023_env, _t023_env):
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-links")
            _, book, pay = data["action_drafts"]
            cancel = await client.post(f"/api/v1/ai/actions/{data['action_drafts'][0]['action_id']}/cancel")
            assert cancel.status_code == 200, cancel.text
            blocked = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert blocked.status_code == 200, blocked.text
            assert blocked.json()["data"]["dependency_status"] == "blocked_cancelled"
            assert (await _confirm(client, book, "t029-cancelled-confirm")).status_code in (409, 422)

    finally:
        await engine.dispose()

    # Unknown and inconsistent dependency links fail closed before approval. The links are
    # tampered only via the admin (RLS-bypass) fixture; every assertion is through the API.
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(audit) as db:
            latest_book = db.execute(
                select(AssistantActionDraft)
                .where(AssistantActionDraft.action_id == book["action_id"])
                .order_by(AssistantActionDraft.version.desc())
            ).scalars().first()
            original_action_link = latest_book.depends_on_action_id
            original_draft_link = latest_book.depends_on_draft_id
            # Unknown predecessor action id is not backed by a scoped predecessor draft.
            latest_book.depends_on_action_id = "missing-predecessor-action"
            db.commit()
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            blocked = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert blocked.status_code == 200, blocked.text
            assert blocked.json()["data"]["dependency_status"] == "blocked_unknown"
            assert (await _confirm(client, book, "t029-unknown-confirm")).status_code in (409, 422)

        with Session(audit) as db:
            latest_book = db.execute(
                select(AssistantActionDraft)
                .where(AssistantActionDraft.action_id == book["action_id"])
                .order_by(AssistantActionDraft.version.desc())
            ).scalars().first()
            latest_book.depends_on_action_id = original_action_link
            # Same tenant/owner draft but of a different action/index -> inconsistent link.
            latest_book.depends_on_draft_id = pay["draft_id"]
            db.commit()
        async with _http_client_for_user(factory, actor) as client:
            blocked = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert blocked.status_code == 200, blocked.text
            assert blocked.json()["data"]["dependency_status"] == "blocked_conflict"
            assert (await _confirm(client, book, "t029-conflict-confirm")).status_code in (409, 422)
        with Session(audit) as db:
            latest_book = db.execute(
                select(AssistantActionDraft)
                .where(AssistantActionDraft.action_id == book["action_id"])
                .order_by(AssistantActionDraft.version.desc())
            ).scalars().first()
            latest_book.depends_on_draft_id = original_draft_link
            db.commit()
    finally:
        await engine.dispose()
        audit.dispose()


_T029_45MIN_TEXT = (
    "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
    "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة 45 دقيقة، "
    "ثم سجل له دفعة 200 جنيه بعد نجاح الحجز."
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,text",
    [
        # Patient-bound group with an explicitly named (unverifiable here) beneficiary.
        (
            "patient",
            "احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
            "ثم سجل دفعة 200 جنيه للمريض كريم بعد نجاح الحجز",
        ),
        # Unsupported / ambiguous authored booking qualifiers must not author a partial plan.
        ("general", _T029_45MIN_TEXT.replace("45 دقيقة", "500 دقيقة")),
        ("general", _T029_45MIN_TEXT.replace("45 دقيقة", "30 دقيقة و45 دقيقة")),
    ],
)
async def test_t029_conflicting_recipient_or_booking_semantics_have_no_writes(
    pg_t023_env, _t023_env, kind, text
):
    """Conflicting recipients / unsupported booking semantics yield no drafts at /send."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            payload = {"kind": "patient", "patient_id": 1001} if kind == "patient" else {"kind": "general"}
            convo = await client.post("/api/v1/ai/conversations", json=payload)
            assert convo.status_code == 201, convo.text
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": text, "client_request_id": f"t029-reject-{kind}-{abs(hash(text))}"},
            )
            assert turn.status_code == 422, turn.text
            assert turn.json().get("data", {}).get("action_drafts", []) == []
            assert turn.json().get("data", {}).get("action_groups", []) == []
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(audit) as db:
            assert not db.execute(select(AssistantActionDraft)).scalars().all()
            assert not db.execute(select(Patient).where(Patient.name == "كريم")).scalars().all()
    finally:
        audit.dispose()


@pytest.mark.asyncio
async def test_t029_patient_bound_root_and_positive_group_use_live_patient(pg_t023_env, _t023_env):
    """A patient-bound booking/payment group authors and binds to the conversation patient."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post(
                "/api/v1/ai/conversations", json={"kind": "patient", "patient_id": 1001}
            )
            assert convo.status_code == 201, convo.text
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={
                    "text": (
                        "احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
                        "ثم سجل له دفعة 200 جنيه بعد نجاح الحجز."
                    ),
                    "client_request_id": "t029-patient-bound-positive",
                },
            )
            assert turn.status_code == 200, turn.text
            groups = turn.json()["data"]["action_groups"]
            assert len(groups) == 1
            assert [s["tool_name"] for s in groups[0]["steps"]] == [
                "create_appointment",
                "create_payment",
            ]
            assert groups[0]["steps"][0]["dependency_status"] == "not_applicable"
            assert groups[0]["steps"][1]["dependency_status"] == "waiting"
            # No second patient was registered in the patient-bound conversation.
            assert len(turn.json()["data"]["action_drafts"]) == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t029_authored_duration_is_shown_and_persisted(pg_t023_env, _t023_env):
    """An authored 45-minute slot stays 45 in the preview and in the committed appointment."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert convo.status_code == 201, convo.text
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": _T029_45MIN_TEXT, "client_request_id": "t029-duration-root"},
            )
            assert turn.status_code == 200, turn.text
            groups = turn.json()["data"]["action_groups"]
            assert len(groups) == 1 and len(groups[0]["steps"]) == 3
            root, book, pay = turn.json()["data"]["action_drafts"]
            assert book["duration_minutes"] == 45, book

            registered = await client.post(
                f"/api/v1/ai/actions/{root['action_id']}/confirm",
                json={
                    "version": root["version"],
                    "challenge": root["confirmation_challenge"],
                    "idempotency_key": "t029-duration-register",
                },
            )
            assert registered.status_code == 200, registered.text
            patient_id = int(registered.json()["data"]["target_entity_id"])

            async def reload(draft):
                res = await client.get(f"/api/v1/ai/actions/{draft['action_id']}")
                assert res.status_code == 200, res.text
                return res.json()["data"]

            book = await reload(book)
            assert book["duration_minutes"] == 45, book
            if not book["confirmation_eligible"]:
                patched = await client.patch(
                    f"/api/v1/ai/actions/{book['action_id']}",
                    json={"version": book["version"], "parameters": {"doctor_id": 101}},
                )
                assert patched.status_code == 200, patched.text
                book = patched.json()["data"]
            assert book["duration_minutes"] == 45, book
            assert book["confirmation_eligible"], (book["warnings"], book["missing_fields"])

            confirmed = await client.post(
                f"/api/v1/ai/actions/{book['action_id']}/confirm",
                json={
                    "version": book["version"],
                    "challenge": book["confirmation_challenge"],
                    "idempotency_key": "t029-duration-book",
                },
            )
            assert confirmed.status_code == 200, confirmed.text
            # The dependent payment becomes independently reviewable after the booking
            # succeeds, but it is never auto-confirmed or auto-paid.
            pay_after = await reload(pay)
            assert pay_after["confirmation_eligible"]
            assert not pay_after["saved"] and not pay_after["executed"]

            audit = create_engine(pg_t023_env["admin_url"])
            try:
                with Session(audit) as db:
                    appt = (
                        db.execute(
                            select(Appointment).where(
                                Appointment.tenant_id == 1,
                                Appointment.patient_id == patient_id,
                            )
                        )
                    ).scalars().first()
                    assert appt is not None
                    assert appt.duration_minutes == 45
            finally:
                audit.dispose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_t029_one_sided_dependency_link_is_corrupt_not_standalone(pg_t023_env, _t023_env):
    """A draft-id link with no action-id is a corrupt edge and must fail closed."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-one-sided-root")
            _, book, _ = data["action_drafts"]
        with Session(audit) as db:
            latest_book = (
                db.execute(
                    select(AssistantActionDraft)
                    .where(AssistantActionDraft.action_id == book["action_id"])
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            assert latest_book.depends_on_draft_id is not None
            latest_book.depends_on_action_id = None  # one-sided link
            db.commit()
        async with _http_client_for_user(factory, actor) as client:
            blocked = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert blocked.status_code == 200, blocked.text
            assert blocked.json()["data"]["dependency_status"] == "blocked_conflict"
            assert (
                await _confirm(client, book, "t029-one-sided-confirm")
            ).status_code in (409, 422)
    finally:
        await engine.dispose()
        audit.dispose()


_T029_UNSUPPORTED_BOOKING_CASES = [
    # Worded hours would be silently dropped by keyword matching.
    (
        "worded_hours",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة ساعتين",
    ),
    # A reported/quoted request is not the author's own command.
    (
        "reported_speech",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم المريض قال «احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً»",
    ),
    # The fractional suffix must not match the integer duration regex.
    (
        "fractional_minutes",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة 1.5 دقيقة",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,text", _T029_UNSUPPORTED_BOOKING_CASES)
async def test_t029_unsupported_or_reported_booking_text_has_no_writes(
    pg_t023_env, _t023_env, kind, text
):
    """Unsupported booking units and quoted requests clarify at /send with zero side effects."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert convo.status_code == 201, convo.text
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": text, "client_request_id": f"t029-clarify-{kind}"},
            )
            assert turn.status_code == 422, turn.text
            assert turn.json().get("data", {}).get("action_drafts", []) == []
            assert turn.json().get("data", {}).get("action_groups", []) == []
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(audit) as db:
            assert not db.execute(select(AssistantActionDraft)).scalars().all()
            assert not db.execute(select(Patient).where(Patient.name == "رامي نبيل")).scalars().all()
    finally:
        audit.dispose()


@pytest.mark.asyncio
async def test_t029_eligible_booking_with_inconsistent_link_is_not_confirmable(
    pg_t023_env, _t023_env
):
    """An eligible current booking with a minted challenge still fails closed if its link is corrupt.

    The confirm guard must validate when *either* dependency link exists, not only when
    depends_on_action_id is set: a one-sided (draft-id-only) edge on an otherwise eligible
    version must not be confirmable using its previously minted canonical challenge.
    """
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-eligible-inconsistent")
            root, book, _ = data["action_drafts"]
            registered = await _confirm(client, root, "t029-eligible-root")
            assert registered.status_code == 200, registered.text

            async def reload(draft):
                res = await client.get(f"/api/v1/ai/actions/{draft['action_id']}")
                assert res.status_code == 200, res.text
                return res.json()["data"]

            current = await reload(book)
            if not current["confirmation_eligible"]:
                patched = await client.patch(
                    f"/api/v1/ai/actions/{current['action_id']}",
                    json={"version": current["version"], "parameters": {"doctor_id": 101}},
                )
                assert patched.status_code == 200, patched.text
                current = patched.json()["data"]
            assert current["confirmation_eligible"], (current["warnings"], current["missing_fields"])
            assert current["confirmation_challenge"]
            version = current["version"]
            challenge = current["confirmation_challenge"]

        # Corrupt only the dependency edge via the admin (RLS-bypass) fixture: the version,
        # patient binding and previously minted canonical challenge are left untouched.
        with Session(audit) as db:
            latest_book = (
                db.execute(
                    select(AssistantActionDraft)
                    .where(AssistantActionDraft.action_id == book["action_id"])
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            assert latest_book.depends_on_draft_id is not None
            original_action_id = latest_book.depends_on_action_id
            original_draft_id = latest_book.depends_on_draft_id
            latest_book.depends_on_action_id = None  # one-sided / incomplete edge
            db.commit()

        async with _http_client_for_user(factory, actor) as client:
            blocked = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert blocked.status_code == 200, blocked.text
            assert blocked.json()["data"]["dependency_status"] == "blocked_conflict"
            confirm = await client.post(
                f"/api/v1/ai/actions/{book['action_id']}/confirm",
                json={
                    "version": version,
                    "challenge": challenge,
                    "idempotency_key": "t029-eligible-inconsistent-confirm",
                },
            )
            assert confirm.status_code == 409, confirm.text

        with Session(audit) as db:
            latest_book = (
                db.execute(
                    select(AssistantActionDraft)
                    .where(AssistantActionDraft.action_id == book["action_id"])
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            latest_book.depends_on_action_id = original_action_id
            latest_book.depends_on_draft_id = original_draft_id
            db.commit()
    finally:
        await engine.dispose()
        audit.dispose()


@pytest.mark.asyncio
async def test_t029_patch_cannot_retarget_incomplete_dependency_edge(pg_t023_env, _t023_env):
    """PATCH retarget is refused when only a draft-id dependency link remains."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            _, data = await _create_group(client, "t029-patch-incomplete-edge")
            root, book, _ = data["action_drafts"]
            assert (await _confirm(client, root, "t029-patch-root")).status_code == 200
            res = await client.get(f"/api/v1/ai/actions/{book['action_id']}")
            assert res.status_code == 200, res.text
            current = res.json()["data"]
            if not current["confirmation_eligible"]:
                patched = await client.patch(
                    f"/api/v1/ai/actions/{book['action_id']}",
                    json={"version": current["version"], "parameters": {"doctor_id": 101}},
                )
                assert patched.status_code == 200, patched.text
                current = patched.json()["data"]

        with Session(audit) as db:
            latest_book = (
                db.execute(
                    select(AssistantActionDraft)
                    .where(AssistantActionDraft.action_id == book["action_id"])
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            original_action_id = latest_book.depends_on_action_id
            latest_book.depends_on_action_id = None  # incomplete edge: draft-id link only
            db.commit()

        async with _http_client_for_user(factory, actor) as client:
            patch = await client.patch(
                f"/api/v1/ai/actions/{book['action_id']}",
                json={"version": current["version"], "patient_id": 9999},
            )
            assert patch.status_code == 409, patch.text
            assert "retargeted" in patch.text

        with Session(audit) as db:
            latest_book = (
                db.execute(
                    select(AssistantActionDraft)
                    .where(AssistantActionDraft.action_id == book["action_id"])
                    .order_by(AssistantActionDraft.version.desc())
                )
            ).scalars().first()
            latest_book.depends_on_action_id = original_action_id
            db.commit()
    finally:
        await engine.dispose()
        audit.dispose()


_T029_BILINGUAL_RECIPIENT_TEXTS = [
    # English booking verb + a different Arabic full name.
    (
        "booking_en_verb_ar_name",
        "سجل مريض جديد اسمه كريم منصور تليفونه 01012345678 وعمره 31 سنة، "
        "ثم book an appointment for ليلى منصور on 2030-01-15 at 10 am",
    ),
    # Arabic booking verb + a different Latin full name.
    (
        "booking_ar_verb_en_name",
        "سجل مريض جديد اسمه كريم منصور تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز موعد للمريضة Laila Mansour يوم 2030-01-15 الساعة 10 صباحاً",
    ),
    # The same recipient guard on an explicitly targeted dependent payment.
    (
        "payment_en_verb_ar_name",
        "سجل مريض جديد اسمه كريم منصور تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم record a payment of 200 for ليلى منصور after booking",
    ),
    (
        "payment_ar_verb_en_name",
        "سجل مريض جديد اسمه كريم منصور تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم سجل دفعة 200 جنيه للمريضة Laila Mansour بعد نجاح الحجز",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,text", _T029_BILINGUAL_RECIPIENT_TEXTS)
async def test_t029_bilingual_wrong_recipient_has_no_writes_on_normal_send(
    pg_t023_env, _t023_env, kind, text
):
    """A mixed-script different recipient is refused by ordinary /send with zero side effects."""
    engine = create_async_engine(pg_t023_env["restricted_async_url"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before_reservations = await _reservation_count(pg_t023_env)
    try:
        actor = await _load_user(factory, 103, 1)
        async with _http_client_for_user(factory, actor) as client:
            convo = await client.post("/api/v1/ai/conversations", json={"kind": "general"})
            assert convo.status_code == 201, convo.text
            cid = convo.json()["data"]["id"]
            turn = await client.post(
                f"/api/v1/ai/conversations/{cid}/send",
                json={"text": text, "client_request_id": f"t029-bilingual-{kind}"},
            )
            assert turn.status_code == 422, turn.text
            assert turn.json().get("data", {}).get("action_drafts", []) == []
            assert turn.json().get("data", {}).get("action_groups", []) == []
    finally:
        await engine.dispose()

    assert await _reservation_count(pg_t023_env) == before_reservations
    audit = create_engine(pg_t023_env["admin_url"])
    try:
        with Session(audit) as db:
            assert not db.execute(select(AssistantActionDraft)).scalars().all()
            assert not db.execute(
                select(Patient).where(
                    Patient.name.in_(["كريم منصور", "ليلى منصور", "Laila Mansour"])
                )
            ).scalars().all()
    finally:
        audit.dispose()
