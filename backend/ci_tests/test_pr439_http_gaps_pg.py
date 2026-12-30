"""Focused PR439 HTTP-level acceptance gap coverage on disposable PostgreSQL 15.

Closes the evidence gaps left by CRUD/service-level tests:
- T-007/F-02: DELETE payment receipt and linked patient through real HTTP routes.
- T-008/F-18: Live HTTP readiness schema blocking and AI outage isolation.
- T-018/F-01: HTTP transfer destination omitted (426) vs explicit "unassigned" (200).
- T-019/F-03: HTTP finance-lookup with a finance-only role and cross-clinic identical files.

Uses the real FastAPI app, real token auth, real PostgreSQL RLS, and the
restricted NOBYPASSRLS application role. No dependency overrides or mocks.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg2
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["ENFORCE_V2_FINANCIAL_CONTRACT"] = "1"
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-pr439-http-gaps-secret-key-at-least-32")

from backend.ci_tests.test_phase0_red_regressions_pg import (  # noqa: E402
    _get_password_hash,
    _login_client,
    _restricted_read,
    _run_async,
    _seed_clinic,
    _seed_patient,
    _seed_treatment,
    _system_exec,
    _v2_headers,
    _verify_pg15_and_roles,
)


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _finance_only_permissions() -> str:
    return json.dumps(
        {
            "version": 2,
            "modules": {
                "finance": "read",
                "patients": "none",
                "appointments": "none",
                "clinical": "none",
                "reports": "none",
                "inventory": "none",
                "labs": "none",
                "ai": "none",
            },
        }
    )


def _seed_extra_user(
    system_url: str,
    *,
    tenant_id: int,
    role: str,
    tag: str,
    permissions: str | None = None,
    can_view_other_doctors_history: bool = False,
) -> dict:
    uname = f"{role[:3]}_{tag}_{uuid.uuid4().hex[:8]}"
    pw_hash = _get_password_hash()
    rows = _system_exec(
        system_url,
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role, permissions,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 0, FALSE, 'all_assigned', %s, TRUE, FALSE, 0, 0, 0)
        RETURNING id
        """,
        (
            tenant_id,
            uname,
            f"{uname}@test.invalid",
            pw_hash,
            f"PR439 {role}",
            role,
            permissions,
            can_view_other_doctors_history,
        ),
        fetch=True,
    )
    return {"id": int(rows[0][0]), "username": uname}


def _seed_payment_row(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    amount: Decimal,
    receipt_number: int,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO payments (
            tenant_id, patient_id, amount, date, payment_method, receipt_number
        ) VALUES (%s, %s, %s, %s, 'cash', %s)
        RETURNING id
        """,
        (tenant_id, patient_id, amount, datetime.now(timezone.utc).replace(tzinfo=None), receipt_number),
        fetch=True,
    )
    return int(rows[0][0])


def _seed_installment_chain(
    system_url: str,
    *,
    tenant_id: int,
    patient_id: int,
    payment_id: int,
    amount: Decimal,
) -> dict[str, int]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO installment_plans (
                    tenant_id, patient_id, title, total_amount, down_payment, status
                ) VALUES (%s, %s, 'Linked Plan', %s, %s, 'active')
                RETURNING id
                """,
                (tenant_id, patient_id, amount * 2, Decimal("0.00")),
            )
            plan_id = int(cur.fetchone()[0])
            cur.execute(
                """
                INSERT INTO installment_items (
                    tenant_id, plan_id, sequence_no, due_date, amount, is_down_payment
                ) VALUES (%s, %s, 1, %s, %s, FALSE)
                RETURNING id
                """,
                (tenant_id, plan_id, date(2026, 12, 31), amount * 2),
            )
            item_id = int(cur.fetchone()[0])
            cur.execute(
                """
                INSERT INTO installment_payment_allocations (
                    tenant_id, payment_id, installment_item_id, amount
                ) VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (tenant_id, payment_id, item_id, amount),
            )
            allocation_id = int(cur.fetchone()[0])
        conn.commit()
    return {"plan_id": plan_id, "item_id": item_id, "allocation_id": allocation_id}


def _t007_snapshot(app_url: str, tenant_id: int, patient_id: int, payment_id: int, allocation_id: int):
    patient = _restricted_read(
        app_url,
        tenant_id,
        "SELECT id, tenant_id, name, is_deleted, clinic_file_number FROM patients WHERE id = %s",
        (patient_id,),
    )
    payment = _restricted_read(
        app_url,
        tenant_id,
        """
        SELECT id, tenant_id, patient_id, amount, receipt_number, payment_method, is_voided
        FROM payments WHERE id = %s
        """,
        (payment_id,),
    )
    allocation = _restricted_read(
        app_url,
        tenant_id,
        """
        SELECT id, tenant_id, payment_id, installment_item_id, amount, is_voided
        FROM installment_payment_allocations WHERE id = %s
        """,
        (allocation_id,),
    )
    plan_count = _restricted_read(
        app_url,
        tenant_id,
        "SELECT COUNT(*) FROM installment_plans WHERE patient_id = %s",
        (patient_id,),
    )[0][0]
    item_count = _restricted_read(
        app_url,
        tenant_id,
        "SELECT COUNT(*) FROM installment_items WHERE tenant_id = %s",
        (tenant_id,),
    )[0][0]
    return {
        "patient": patient,
        "payment": payment,
        "allocation": allocation,
        "plan_count": plan_count,
        "item_count": item_count,
    }


def test_t007_http_delete_receipt_and_linked_patient_rejected_rows_unchanged(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="httpgaps_t007")
    tid = clinic["tenant_id"]
    patient_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="T007 Linked Patient",
        phone="01070000001",
        clinic_file_number=7001,
    )
    payment_id = _seed_payment_row(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=patient_id,
        amount=Decimal("500.00"),
        receipt_number=1,
    )
    chain = _seed_installment_chain(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=patient_id,
        payment_id=payment_id,
        amount=Decimal("500.00"),
    )
    before = _t007_snapshot(
        pg15_env["app_url"], tid, patient_id, payment_id, chain["allocation_id"]
    )
    assert before["patient"][0][3] is False
    assert before["payment"][0][3] == Decimal("500.00")
    assert before["allocation"][0][4] == Decimal("500.00")
    assert before["allocation"][0][5] is False

    async def _run():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            receipt_res = await client.delete(f"/api/v1/payments/{payment_id}")
            assert receipt_res.status_code == 409, receipt_res.text
            receipt_detail = receipt_res.json()["detail"]
            assert receipt_detail["code"] == "payment_delete_disabled_use_void"
            assert "void" in receipt_detail["message"].lower()

            patient_res = await client.delete(f"/api/v1/patients/{patient_id}/permanent")
            assert patient_res.status_code == 409, patient_res.text
            patient_detail = patient_res.json()["detail"]
            assert patient_detail["code"] == "patient_has_linked_financial_history"

            after_http = _t007_snapshot(
                pg15_env["app_url"], tid, patient_id, payment_id, chain["allocation_id"]
            )
            assert after_http == before, (
                f"HTTP rejection mutated committed rows: before={before} after={after_http}"
            )
        finally:
            await client.aclose()

    _run_async(_run())

    after = _t007_snapshot(
        pg15_env["app_url"], tid, patient_id, payment_id, chain["allocation_id"]
    )
    assert after == before
    assert after["patient"][0][0] == patient_id
    assert after["payment"][0][0] == payment_id
    assert after["allocation"][0] == (
        chain["allocation_id"],
        tid,
        payment_id,
        chain["item_id"],
        Decimal("500.00"),
        False,
    )


def test_t008_http_readiness_schema_block_and_ai_outage_isolation(pg15_env, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("COMPATIBLE_SCHEMA_REVISIONS", raising=False)
    clinic = _seed_clinic(pg15_env["system_url"], tag="httpgaps_t008")
    tid = clinic["tenant_id"]
    patient_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="T008 Readiness Patient",
        phone="01080000001",
        clinic_file_number=8001,
    )
    original_revisions = [
        row[0]
        for row in _system_exec(
            pg15_env["system_url"], "SELECT version_num FROM alembic_version", fetch=True
        )
    ]
    assert original_revisions, "alembic_version must contain the migrated head"
    expected_head = str(original_revisions[0])

    async def _run():
        from backend.main import app

        unauth_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        admin_client, _ = await _login_client(clinic["admin_username"])
        try:
            # 1) AI unavailable: /ready stays 200 ready, /ai is isolated 503, business routes continue.
            ready = await unauth_client.get("/api/v1/health/ready")
            assert ready.status_code == 200, ready.text
            ready_body = ready.json()
            assert ready_body["status"] == "ready"
            assert ready_body["checks"]["database"]["status"] == "up"
            assert ready_body["checks"]["schema_revision"]["status"] == "up"
            assert ready_body["checks"]["schema_revision"]["details"]["current_revision"] == expected_head
            assert ready_body["optional_dependencies"]["ai"]["status"] == "degraded"
            assert ready_body["optional_dependencies"]["ai"]["isolated"] is True
            assert expected_head in ready_body["build"]["compatible_schema_revisions"]

            ai = await unauth_client.get("/api/v1/health/ai")
            assert ai.status_code == 503, ai.text
            ai_detail = ai.json()["detail"]
            assert ai_detail["status"] == "unavailable"
            assert ai_detail["isolated_to"] == "ai"
            assert ai_detail["ai"]["status"] == "degraded"

            live_business = await admin_client.get(f"/api/v1/patients/{patient_id}")
            assert live_business.status_code == 200, live_business.text
            assert live_business.json()["data"]["id"] == patient_id

            # 2) Missing revision row: readiness must fail closed 503.
            _system_exec(pg15_env["system_url"], "DELETE FROM alembic_version")
            missing = await unauth_client.get("/api/v1/health/ready")
            assert missing.status_code == 503, missing.text
            missing_detail = missing.json()["detail"]
            assert missing_detail["status"] == "not_ready"
            assert missing_detail["checks"]["schema_revision"]["status"] == "down"
            assert missing_detail["checks"]["schema_revision"]["details"]["current_revision"] is None

            # 3) Incompatible revision: readiness fails closed 503 with observed revision.
            _system_exec(
                pg15_env["system_url"],
                "INSERT INTO alembic_version (version_num) VALUES ('unknown_rev_999')",
            )
            mismatch = await unauth_client.get("/api/v1/health/ready")
            assert mismatch.status_code == 503, mismatch.text
            mismatch_detail = mismatch.json()["detail"]
            assert mismatch_detail["status"] == "not_ready"
            assert mismatch_detail["checks"]["schema_revision"]["status"] == "down"
            assert (
                mismatch_detail["checks"]["schema_revision"]["details"]["current_revision"]
                == "unknown_rev_999"
            )
            assert mismatch_detail["optional_dependencies"]["ai"]["isolated"] is True

            # 4) Previous head 20261228a001 must also fail closed 503 with observed revision.
            _system_exec(pg15_env["system_url"], "DELETE FROM alembic_version")
            _system_exec(
                pg15_env["system_url"],
                "INSERT INTO alembic_version (version_num) VALUES ('20261228a001')",
            )
            prev_head = await unauth_client.get("/api/v1/health/ready")
            assert prev_head.status_code == 503, prev_head.text
            prev_head_detail = prev_head.json()["detail"]
            assert prev_head_detail["status"] == "not_ready"
            assert prev_head_detail["checks"]["schema_revision"]["status"] == "down"
            assert (
                prev_head_detail["checks"]["schema_revision"]["details"]["current_revision"]
                == "20261228a001"
            )
            assert prev_head_detail["optional_dependencies"]["ai"]["isolated"] is True

            # AI probe remains isolated even while the core readiness gate is blocked.
            ai_during_mismatch = await unauth_client.get("/api/v1/health/ai")
            assert ai_during_mismatch.status_code == 503, ai_during_mismatch.text
            assert ai_during_mismatch.json()["detail"]["isolated_to"] == "ai"
        finally:
            await admin_client.aclose()
            await unauth_client.aclose()
            # Restore the shared migrated schema head for every other test.
            _system_exec(pg15_env["system_url"], "DELETE FROM alembic_version")
            for revision in original_revisions:
                _system_exec(
                    pg15_env["system_url"],
                    "INSERT INTO alembic_version (version_num) VALUES (%s)",
                    (str(revision),),
                )

    _run_async(_run())

    restored = _system_exec(
        pg15_env["system_url"], "SELECT version_num FROM alembic_version", fetch=True
    )
    assert [str(row[0]) for row in restored] == [str(r) for r in original_revisions]


def _transfer_rows(app_url: str, tenant_id: int):
    return _restricted_read(
        app_url,
        tenant_id,
        """
        SELECT patient_id, adjustment_type, amount, counterparty_patient_id,
               transfer_group_id IS NOT NULL, is_voided
        FROM patient_account_adjustments
        WHERE tenant_id = %s
        ORDER BY id
        """,
        (tenant_id,),
    )


def test_t018_http_transfer_destination_omitted_426_vs_unassigned_200(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="httpgaps_t018")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    source_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="T018 Source",
        phone="01090000001",
        clinic_file_number=None,
    )
    source_file = source_id + 1000000
    _system_exec(
        pg15_env["system_url"],
        "UPDATE patients SET clinic_file_number = %s WHERE tenant_id = %s AND id = %s",
        (source_file, tid, source_id),
    )
    destination_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="T018 Destination Unassigned",
        phone="01090000002",
        clinic_file_number=None,
    )
    _seed_treatment(
        pg15_env["system_url"],
        tenant_id=tid,
        patient_id=source_id,
        doctor_id=doc_id,
        cost=Decimal("500.00"),
    )

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            pay = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "patient_id": source_id,
                    "expected_clinic_file_number": source_file,
                    "doctor_id": doc_id,
                    "amount": 100,
                },
            )
            assert pay.status_code in (200, 201), pay.text
            payment_id = int(pay.json()["data"]["id"])
            assert payment_id > 0

            before_rows = _transfer_rows(pg15_env["app_url"], tid)
            assert before_rows == []

            # Omitted destination identity -> HTTP 426 before any mutation.
            omitted_dest = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": source_id,
                    "source_expected_clinic_file_number": source_file,
                    "destination_patient_id": destination_id,
                    "amount": 25,
                },
            )
            assert omitted_dest.status_code == 426, omitted_dest.text
            omitted_detail = omitted_dest.json()["detail"]
            assert omitted_detail["code"] == "client_upgrade_required"
            assert omitted_detail["reason"] == "missing_expected_patient_identity"
            assert omitted_detail["operation"] == "adjustment.transfer"

            # Omitted source identity -> HTTP 426 as well (both sides required).
            omitted_source = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": source_id,
                    "destination_patient_id": destination_id,
                    "destination_expected_clinic_file_number": "unassigned",
                    "amount": 25,
                },
            )
            assert omitted_source.status_code == 426, omitted_source.text
            assert (
                omitted_source.json()["detail"]["reason"]
                == "missing_expected_patient_identity"
            )

            # Destination PK must NOT silently satisfy the unassigned target.
            pk_fallback = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": source_id,
                    "source_expected_clinic_file_number": source_file,
                    "destination_patient_id": destination_id,
                    "destination_expected_clinic_file_number": destination_id,
                    "amount": 25,
                },
            )
            assert pk_fallback.status_code == 409, pk_fallback.text
            assert pk_fallback.json()["detail"]["code"] == "patient_identity_mismatch"
            assert _transfer_rows(pg15_env["app_url"], tid) == before_rows

            # Explicit "unassigned" destination -> HTTP 200, both legs persisted exactly once.
            ok = await client.post(
                "/api/v1/patient-adjustments/transfer",
                headers=_v2_headers(csrf_token=csrf),
                json={
                    "source_patient_id": source_id,
                    "source_expected_clinic_file_number": source_file,
                    "destination_patient_id": destination_id,
                    "destination_expected_clinic_file_number": "unassigned",
                    "amount": 25,
                },
            )
            assert ok.status_code == 200, ok.text
            body = ok.json()["data"]
            assert len(body) == 2
            assert {row["adjustment_type"] for row in body} == {"transfer_out", "transfer_in"}
            assert len({row["transfer_group_id"] for row in body}) == 1
            for row in body:
                assert Decimal(str(row["amount"])) == Decimal("25.00")
            assert {int(row["patient_id"]) for row in body} == {source_id, destination_id}

            rows = _transfer_rows(pg15_env["app_url"], tid)
            assert len(rows) == 2
            by_type = {row[1]: row for row in rows}
            assert by_type["transfer_out"][0] == source_id
            assert by_type["transfer_out"][2] == Decimal("25.00")
            assert by_type["transfer_out"][3] == destination_id
            assert by_type["transfer_out"][4] is True
            assert by_type["transfer_out"][5] is False
            assert by_type["transfer_in"][0] == destination_id
            assert by_type["transfer_in"][2] == Decimal("25.00")
            assert by_type["transfer_in"][3] == source_id
            assert by_type["transfer_in"][4] is True
            assert by_type["transfer_in"][5] is False
        finally:
            await client.aclose()

    _run_async(_run())


def test_t019_http_finance_lookup_finance_only_role_cross_clinic_files(pg15_env):
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="httpgaps_t019a")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="httpgaps_t019b")
    tid_a, tid_b = clinic_a["tenant_id"], clinic_b["tenant_id"]
    finance_user = _seed_extra_user(
        pg15_env["system_url"],
        tenant_id=tid_a,
        role="accountant",
        tag="t019fin",
        permissions=_finance_only_permissions(),
    )
    secret_history_a = "SENSITIVE T019 HISTORY A"
    secret_notes_a = "SENSITIVE T019 NOTES A"
    patient_a = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_a,
        name="T019 Clinic A Patient",
        phone="01011112222",
        clinic_file_number=200,
        medical_history=secret_history_a,
    )
    _system_exec(
        pg15_env["system_url"],
        "UPDATE patients SET notes = %s, email = %s, address = %s WHERE tenant_id = %s AND id = %s",
        (secret_notes_a, "a-secret@example.invalid", "A Secret Address", tid_a, patient_a),
    )
    patient_b = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid_b,
        name="T019 Clinic B Patient",
        phone="01099998888",
        clinic_file_number=200,
        medical_history="SENSITIVE T019 HISTORY B",
    )

    async def _run():
        from backend.main import app
        from backend.services.patient_identity_service import mask_phone_minimum

        unauth = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        )
        finance_client, _ = await _login_client(finance_user["username"])
        try:
            unauth_res = await unauth.get("/api/v1/patients/finance-lookup", params={"q": "200"})
            assert unauth_res.status_code == 401, unauth_res.text

            # Confirm the role is finance-only: patient directory is forbidden.
            denied_directory = await finance_client.get("/api/v1/patients/directory", params={"q": "200"})
            assert denied_directory.status_code == 403, denied_directory.text

            for query in ("200", "٢٠٠"):
                res = await finance_client.get(
                    "/api/v1/patients/finance-lookup", params={"q": query, "limit": 10}
                )
                assert res.status_code == 200, res.text
                body = res.json()
                assert body["success"] is True
                rows = body["data"]
                assert len(rows) == 1, f"query={query!r} rows={rows!r}"
                row = rows[0]
                assert int(row["id"]) == patient_a
                assert row["id"] != patient_b
                assert row["clinic_file_number"] == 200
                assert row["file_number"] == 200
                assert row["name"] == "T019 Clinic A Patient"
                assert row["phone_masked"] == mask_phone_minimum("01011112222")
                assert set(row.keys()) == {
                    "id",
                    "clinic_file_number",
                    "file_number",
                    "name",
                    "phone_masked",
                }
                for forbidden in (
                    "medical_history",
                    "medical_alert",
                    "notes",
                    "email",
                    "address",
                    "phone",
                ):
                    assert forbidden not in row
                raw = res.text
                assert secret_history_a not in raw
                assert secret_notes_a not in raw
                assert "a-secret@example.invalid" not in raw
                assert "A Secret Address" not in raw
                assert "01011112222" not in raw
                assert "T019 Clinic B Patient" not in raw
                assert "01099998888" not in raw
                assert patient_b != 0
        finally:
            await finance_client.aclose()
            await unauth.aclose()

    _run_async(_run())


async def _create_acceptance_patient(client):
    res = await client.post(
        "/api/v1/patients",
        json={"name": "Acceptance Synthetic", "phone": "01111111101"},
    )
    assert res.status_code in (200, 201), res.text
    return res.json()["data"]


def test_equal_length_phone_search(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="qa_phone")

    async def verify():
        client, _ = await _login_client(clinic["admin_username"])
        try:
            patient = await _create_acceptance_patient(client)
            for path in ("directory", "search", "finance-lookup"):
                for number in ("01111111101", "٠١١١١١١١١٠١", "۰۱۱۱۱۱۱۱۱۰۱"):
                    response = await client.get(
                        "/api/v1/patients/" + path, params={"q": number}
                    )
                    assert response.status_code == 200, response.text
                    assert [row["id"] for row in response.json()["data"]] == [
                        patient["id"]
                    ], (path, number)
        finally:
            await client.aclose()

    _run_async(verify())


def test_close_without_body_and_reject_backdated_receipt(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="qa_close", tz="Africa/Cairo")

    async def verify():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            patient = await _create_acceptance_patient(client)
            for _ in range(2):
                closed = await client.post(
                    "/api/v1/accounting/period-locks/2026-01/close"
                )
                assert closed.status_code == 200, closed.text
                assert closed.json()["data"]["is_closed"] is True
            body = dict(
                patient_id=patient["id"],
                expected_clinic_file_number=patient["clinic_file_number"],
                amount="125",
            )
            for month, status in (("01", 409), ("02", 200)):
                r = await client.post(
                    "/api/v1/payments",
                    headers=_v2_headers(csrf_token=csrf),
                    json=dict(body, date=f"2026-{month}-15T12:00:00Z"),
                )
                assert r.status_code == status, r.text
                if status == 409:
                    assert r.json()["detail"]["code"] == "payment_period_closed"
            assert _restricted_read(
                pg15_env["app_url"],
                clinic["tenant_id"],
                "SELECT date,amount FROM payments WHERE tenant_id=%s AND patient_id=%s",
                (clinic["tenant_id"], patient["id"]),
            ) == [(datetime(2026, 2, 15, 12), Decimal("125"))]
        finally:
            await client.aclose()

    _run_async(verify())


@pytest.mark.parametrize("with_policy", [False, True])
def test_invoice_default_dates_replay_and_installments(pg15_env, with_policy):
    clinic = _seed_clinic(
        pg15_env["system_url"],
        tag="qa_invoice",
        tz="Africa/Cairo",
        installments_enabled=True,
    )

    async def verify():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            patient = await _create_acceptance_patient(client)
            if with_policy:
                r = await client.post(
                    "/api/v1/accounting/doctor-policies",
                    json=dict(
                        doctor_id=clinic["doctor_id"],
                        model="earned_allocations",
                        rate="0.30",
                        effective_from="2020-01-01",
                        policy_ref="qa",
                    ),
                )
                assert r.status_code == 200, r.text
            r = await client.post(
                "/api/v1/treatments",
                json=dict(
                    patient_id=patient["id"],
                    doctor_id=clinic["doctor_id"],
                    procedure="Check",
                    cost=1000,
                ),
            )
            assert r.status_code in (200, 201), r.text
            identity = dict(
                patient_id=patient["id"],
                expected_clinic_file_number=patient["clinic_file_number"],
            )
            headers = _v2_headers(csrf_token=csrf)
            receipts = set()
            for _ in range(2):
                r = await client.post(
                    "/api/v1/payments",
                    headers=headers,
                    json=dict(identity, amount="50"),
                )
                assert r.status_code == 200, r.text
                receipts.add(r.json()["data"]["id"])
            assert len(receipts) == 1
            r = await client.post(
                "/api/v1/payments",
                headers=_v2_headers(csrf_token=csrf),
                json=dict(identity, amount="50"),
            )
            assert r.status_code == 200, r.text
            # 1000 - 50 - 50 = 900 outstanding. Twelve installments of 75.
            r = await client.post(
                "/api/v1/installments/plans",
                headers=_v2_headers(csrf_token=csrf),
                json=dict(
                    patient_id=patient["id"],
                    title="Synthetic",
                    total_amount="900",
                    down_payment="0",
                    num_installments=12,
                    first_due_date=(date.today() + timedelta(days=30)).isoformat(),
                ),
            )
            assert r.status_code == 200, r.text
            plan = r.json()["data"]
            regular = [item for item in plan["items"] if not item["is_down_payment"]]
            assert len(regular) == 12
            headers = _v2_headers(csrf_token=csrf)
            for _ in range(2):
                r = await client.post(
                    f"/api/v1/installments/plans/{plan['id']}/collect",
                    headers=headers,
                    json=dict(
                        amount="75",
                        allocations=[
                            dict(installment_item_id=regular[0]["id"], amount="75")
                        ],
                    ),
                )
                assert r.status_code == 200, r.text
            response = await client.get(
                f"/api/v1/installments/patients/{patient['id']}"
            )
            saved = response.json()["data"]["plans"][0]
            assert Decimal(str(saved["paid_amount"])) == Decimal("75")
            assert Decimal(str(saved["remaining_amount"])) == Decimal("825")
            tid = clinic["tenant_id"]
            assert _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT amount FROM payments WHERE tenant_id=%s AND patient_id=%s ORDER BY id",
                (tid, patient["id"]),
            ) == [(Decimal("50"),), (Decimal("50"),), (Decimal("75"),)]
            before = datetime.now(timezone.utc).replace(tzinfo=None)
            r = await client.post(
                "/api/v1/patient-adjustments/refund",
                headers=_v2_headers(csrf_token=csrf),
                json=dict(identity, amount="25"),
            )
            assert r.status_code == 200, r.text
            instant = datetime.fromisoformat(r.json()["data"]["date"])
            assert before <= instant <= datetime.now(timezone.utc).replace(tzinfo=None)
        finally:
            await client.aclose()

    _run_async(verify())
