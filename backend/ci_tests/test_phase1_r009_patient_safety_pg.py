"""Phase 1 R-009 clinical safety regression suite on PostgreSQL 15 + real FastAPI + restricted roles.

Covers:
- Mandatory real user-read version on PUT /api/v1/patients/{id} (missing/null -> 428, invalid -> 422)
- Stale version conflict -> 409 with current_version, zero mutation, zero clinical data leak
- Synchronized concurrent independent HTTP sessions with the same version (exactly one 200, one 409)
- Receptionist phone-only update (200, encrypted phone + phone_search_hash + single increment + non-PHI audit),
  stale phone 409, clinical/mixed payloads 403 (even stale or omitted version), nurse/accountant 403
- Cross-tenant isolation (404) & restricted doctor visibility (403)
- Intentional clear with fresh version (medical_history="", phone="")
- Legacy backend/crud/patient.py:update_patient hardened delegation
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("RATE_LIMIT_MODE", "off")
os.environ.setdefault("ENABLE_IN_PROCESS_WORKERS", "false")
os.environ.setdefault("DB_SSL_MODE", "disable")
os.environ.setdefault("SECRET_KEY", "dentix-phase1-r009-safety-secret-key-at-least-32")

SYNTH_PASSWORD = "Dentix-R009!Synth_User#2026"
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
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _decrypt_value(raw_val: Any) -> str:
    from backend.core.security import EncryptedString

    if raw_val is None:
        return ""
    return EncryptedString().process_result_value(raw_val, None) or ""


def _restricted_read(app_url: str, tenant_id: int, sql: str, params: tuple = ()) -> list[tuple]:
    with psycopg2.connect(app_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('rls.bypass_rls', 'false', true)")
            cur.execute("SELECT set_config('rls.tenant_id', %s, true)", (str(tenant_id),))
            cur.execute(sql, params)
            rows = cur.fetchall()
        conn.rollback()
    return rows


def _system_exec(system_url: str, sql: str, params: tuple = (), *, fetch: bool = False) -> list[tuple]:
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall() if fetch else []
        conn.commit()
    return rows


@pytest.fixture(scope="module")
def pg15_env():
    app_url = os.getenv("DATABASE_URL", "").strip()
    sys_url = os.getenv("SYSTEM_DATABASE_URL", "").strip()
    if not app_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("DATABASE_URL must be PostgreSQL 15.")
    if not sys_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        raise RuntimeError("SYSTEM_DATABASE_URL must be PostgreSQL 15.")
    sync_app = _sync_pg_url(app_url)
    sync_sys = _sync_pg_url(sys_url)
    with psycopg2.connect(sync_app) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            ver_num = int(cur.fetchone()[0])
            cur.execute("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
            app_role, app_bypass, app_super = cur.fetchone()
    assert 150000 <= ver_num < 160000, f"Expected PG15, got server_version_num={ver_num}"
    assert not app_bypass and not app_super, f"Expected restricted NOBYPASSRLS role, got {app_role}"
    return {"app_url": sync_app, "system_url": sync_sys}


def _seed_user(cur, *, tenant_id: int, username: str, role: str, visibility: str = "all_assigned") -> int:
    cur.execute(
        """
        INSERT INTO users (
            tenant_id, username, email, hashed_password, full_name, role,
            failed_login_attempts, is_2fa_enabled,
            patient_visibility_mode, can_view_other_doctors_history,
            is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
        ) VALUES (%s, %s, %s, %s, %s, %s, 0, FALSE, %s, %s, TRUE, FALSE, 0, 0, 0)
        RETURNING id
        """,
        (
            tenant_id,
            username,
            f"{username}@test.invalid",
            _get_password_hash(),
            f"R009 {role}",
            role,
            visibility,
            role in {"doctor", "admin"},
        ),
    )
    return int(cur.fetchone()[0])


def _seed_clinic(system_url: str, *, tag: str) -> dict[str, Any]:
    suffix = f"{tag}_{uuid.uuid4().hex[:8]}"
    with psycopg2.connect(system_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tenants (
                    name, subscription_status, plan, is_active,
                    created_at, total_revenue, backup_frequency, timezone,
                    payment_failed_count, is_deleted, google_connection_status,
                    google_connection_generation, restore_epoch
                ) VALUES (%s, 'active', 'business', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
                RETURNING id
                """,
                (f"R009 Clinic {suffix}",),
            )
            tid = int(cur.fetchone()[0])
            doc_u = f"doc_{suffix}"
            doc2_u = f"doc2_{suffix}"
            rec_u = f"rec_{suffix}"
            nurse_u = f"nur_{suffix}"
            acc_u = f"acc_{suffix}"
            doc_id = _seed_user(cur, tenant_id=tid, username=doc_u, role="doctor", visibility="all_clinic")
            doc2_id = _seed_user(cur, tenant_id=tid, username=doc2_u, role="doctor", visibility="all_assigned")
            rec_id = _seed_user(cur, tenant_id=tid, username=rec_u, role="receptionist", visibility="all_clinic")
            nurse_id = _seed_user(cur, tenant_id=tid, username=nurse_u, role="nurse", visibility="all_clinic")
            acc_id = _seed_user(cur, tenant_id=tid, username=acc_u, role="accountant", visibility="all_clinic")
        conn.commit()
    return {
        "tenant_id": tid,
        "doctor_id": doc_id,
        "doctor_username": doc_u,
        "doctor2_id": doc2_id,
        "doctor2_username": doc2_u,
        "reception_id": rec_id,
        "reception_username": rec_u,
        "nurse_id": nurse_id,
        "nurse_username": nurse_u,
        "accountant_id": acc_id,
        "accountant_username": acc_u,
    }


def _seed_patient(
    system_url: str,
    *,
    tenant_id: int,
    name: str,
    phone: str = "01000000010",
    clinic_file_number: int = 101,
    assigned_doctor_id: int | None = None,
) -> int:
    rows = _system_exec(
        system_url,
        """
        INSERT INTO patients (
            tenant_id, name, phone, clinic_file_number, assigned_doctor_id,
            medical_history, is_deleted, version, created_at
        ) VALUES (%s, %s, %s, %s, %s, '', FALSE, 1, NOW())
        RETURNING id
        """,
        (tenant_id, name, phone, clinic_file_number, assigned_doctor_id),
        fetch=True,
    )
    return int(rows[0][0])


async def _login_client(username: str) -> httpx.AsyncClient:
    from backend.main import app

    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    res = await client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": SYNTH_PASSWORD},
    )
    assert res.status_code == 200, f"Login failed for {username}: {res.status_code} {res.text}"
    csrf = client.cookies.get("csrf_token") or ""
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
    return client


async def _dispose_engines() -> None:
    from backend.database import async_engine, system_async_engine

    await async_engine.dispose()
    if system_async_engine is not None:
        await system_async_engine.dispose()


def _run_async(coro):
    async def _wrapper():
        try:
            return await coro
        finally:
            await _dispose_engines()

    return asyncio.run(_wrapper())


def test_r009_missing_null_invalid_and_stale_versions_reject_cleanly(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="ver")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Version Guard Patient",
        assigned_doctor_id=doc_id,
        clinic_file_number=101,
    )
    secret_allergy = "Severe Penicillin allergy 2026"

    async def _run():
        client = await _login_client(clinic["doctor_username"])
        try:
            ok = await client.put(
                f"/api/v1/patients/{pat_id}",
                json={"medical_history": secret_allergy, "version": 1},
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["data"]["version"] == 2

            # Omitted version -> 428 patient_version_required (no clinical leak, no current_version)
            r_omit = await client.put(f"/api/v1/patients/{pat_id}", json={"medical_history": ""})
            assert r_omit.status_code == 428, r_omit.text
            detail_omit = r_omit.json()["detail"]
            assert detail_omit["code"] == "patient_version_required"
            assert "current_version" not in detail_omit
            assert secret_allergy not in r_omit.text

            # Null version -> 428 patient_version_required
            r_null = await client.put(
                f"/api/v1/patients/{pat_id}",
                json={"medical_history": "", "version": None},
            )
            assert r_null.status_code == 428, r_null.text
            assert r_null.json()["detail"]["code"] == "patient_version_required"
            assert secret_allergy not in r_null.text

            # Invalid versions -> 422
            for bad_ver in (0, -1, 1.5, True, False, "2", "abc", ""):
                r_bad = await client.put(
                    f"/api/v1/patients/{pat_id}",
                    json={"medical_history": "", "version": bad_ver},
                )
                assert r_bad.status_code == 422, f"bad_ver={bad_ver!r} -> {r_bad.status_code} {r_bad.text}"
                assert secret_allergy not in r_bad.text

            # Stale version -> 409 patient_version_conflict with current_version, no clinical leak
            r_stale = await client.put(
                f"/api/v1/patients/{pat_id}",
                json={"medical_history": "", "version": 1},
            )
            assert r_stale.status_code == 409, r_stale.text
            detail_stale = r_stale.json()["detail"]
            assert detail_stale["code"] == "patient_version_conflict"
            assert detail_stale["current_version"] == 2
            assert secret_allergy not in json.dumps(detail_stale)
        finally:
            await client.aclose()

    _run_async(_run())

    ver, raw_hist = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT version, medical_history FROM patients WHERE id = %s",
        (pat_id,),
    )[0]
    assert ver == 2
    assert _decrypt_value(raw_hist) == secret_allergy


def test_r009_concurrent_independent_sessions_same_version_exactly_one_wins(pg15_env):
    clinic = _seed_clinic(pg15_env["system_url"], tag="conc")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Concurrent Patient",
        phone="01011110000",
        assigned_doctor_id=doc_id,
        clinic_file_number=102,
    )

    async def _run():
        c1 = await _login_client(clinic["doctor_username"])
        c2 = await _login_client(clinic["reception_username"])
        barrier = asyncio.Barrier(2)

        async def _send(client: httpx.AsyncClient, payload: dict[str, Any]):
            await barrier.wait()
            return await client.put(f"/api/v1/patients/{pat_id}", json=payload)

        try:
            r_doc, r_rec = await asyncio.gather(
                _send(c1, {"medical_history": "Latex allergy", "version": 1}),
                _send(c2, {"phone": "01099991234", "version": 1}),
            )
            statuses = sorted([r_doc.status_code, r_rec.status_code])
            assert statuses == [200, 409], f"Expected [200, 409], got {(r_doc.status_code, r_doc.text)} / {(r_rec.status_code, r_rec.text)}"
            loser = r_rec if r_rec.status_code == 409 else r_doc
            assert loser.json()["detail"]["code"] == "patient_version_conflict"
            assert loser.json()["detail"]["current_version"] == 2
            assert "Latex allergy" not in loser.text
            return r_doc.status_code, r_rec.status_code
        finally:
            await c1.aclose()
            await c2.aclose()

    doc_status, rec_status = _run_async(_run())

    ver, raw_phone, raw_hist = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT version, phone, medical_history FROM patients WHERE id = %s",
        (pat_id,),
    )[0]
    assert ver == 2
    if doc_status == 200:
        assert _decrypt_value(raw_hist) == "Latex allergy"
        assert _decrypt_value(raw_phone) == "01011110000"
    else:
        assert rec_status == 200
        assert _decrypt_value(raw_phone) == "01099991234"
        assert _decrypt_value(raw_hist) == ""


def test_r009_receptionist_rbac_mixed_payload_hash_and_non_phi_audit(pg15_env):
    from backend.utils.patient_search_normalization import patient_phone_search_hash

    clinic = _seed_clinic(pg15_env["system_url"], tag="rbac")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="RBAC Patient",
        phone="01011112222",
        assigned_doctor_id=doc_id,
        clinic_file_number=103,
    )
    allergy = "Aspirin anaphylaxis"
    new_phone = "01055556666"

    async def _run():
        doc_c = await _login_client(clinic["doctor_username"])
        rec_c = await _login_client(clinic["reception_username"])
        nur_c = await _login_client(clinic["nurse_username"])
        acc_c = await _login_client(clinic["accountant_username"])
        try:
            assert (
                await doc_c.put(
                    f"/api/v1/patients/{pat_id}",
                    json={"medical_history": allergy, "version": 1},
                )
            ).status_code == 200

            # Receptionist mixed payload (phone + medical_history) -> 403 for fresh, stale, AND omitted version
            for ver_kw in ({"version": 2}, {"version": 1}, {}):
                mixed = await rec_c.put(
                    f"/api/v1/patients/{pat_id}",
                    json={"phone": "01000009999", "medical_history": "", **ver_kw},
                )
                assert mixed.status_code == 403, f"mixed {ver_kw} -> {mixed.status_code} {mixed.text}"
                assert allergy not in mixed.text
                assert "current_version" not in mixed.text

            # Receptionist stale phone-only -> 409
            stale = await rec_c.put(
                f"/api/v1/patients/{pat_id}",
                json={"phone": new_phone, "version": 1},
            )
            assert stale.status_code == 409
            assert stale.json()["detail"]["current_version"] == 2
            assert allergy not in stale.text

            # Nurse & Accountant cannot update patients at all -> 403
            for c in (nur_c, acc_c):
                denied = await c.put(
                    f"/api/v1/patients/{pat_id}",
                    json={"phone": "01000008888", "version": 2},
                )
                assert denied.status_code == 403

            # Receptionist valid phone-only update -> 200
            ok = await rec_c.put(
                f"/api/v1/patients/{pat_id}",
                json={"phone": new_phone, "version": 2},
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["data"]["version"] == 3
        finally:
            await doc_c.aclose()
            await rec_c.aclose()
            await nur_c.aclose()
            await acc_c.aclose()

    _run_async(_run())

    ver, raw_phone, phone_hash, raw_hist = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT version, phone, phone_search_hash, medical_history FROM patients WHERE id = %s",
        (pat_id,),
    )[0]
    assert ver == 3
    assert _decrypt_value(raw_phone) == new_phone
    assert phone_hash == patient_phone_search_hash(new_phone)
    assert _decrypt_value(raw_hist) == allergy

    audit_rows = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT action, entity_type, details, old_value, new_value FROM audit_logs WHERE entity_type = 'patient' AND entity_id = %s ORDER BY id ASC",
        (pat_id,),
    )
    assert len(audit_rows) == 2
    for _action, _etype, details, old_v, new_v in audit_rows:
        combined = f"{details or ''} {old_v or ''} {new_v or ''}"
        assert allergy not in combined
        assert new_phone not in combined


def test_r009_tenant_isolation_visibility_and_intentional_clear(pg15_env):
    clinic_a = _seed_clinic(pg15_env["system_url"], tag="iso_a")
    clinic_b = _seed_clinic(pg15_env["system_url"], tag="iso_b")
    pat_a = _seed_patient(
        pg15_env["system_url"],
        tenant_id=clinic_a["tenant_id"],
        name="Tenant A Patient",
        phone="01012345678",
        assigned_doctor_id=clinic_a["doctor_id"],
        clinic_file_number=104,
    )

    async def _run():
        doc_a = await _login_client(clinic_a["doctor_username"])
        doc_a2 = await _login_client(clinic_a["doctor2_username"])
        doc_b = await _login_client(clinic_b["doctor_username"])
        try:
            assert (
                await doc_a.put(
                    f"/api/v1/patients/{pat_a}",
                    json={"medical_history": "Sulfa allergy", "version": 1},
                )
            ).status_code == 200

            # Cross-tenant update (with valid or omitted version) -> 404
            for payload in ({"phone": "01000000000", "version": 2}, {"phone": "01000000000"}):
                cross = await doc_b.put(f"/api/v1/patients/{pat_a}", json=payload)
                assert cross.status_code == 404, cross.text

            # Restricted doctor in same tenant assigned to different patients -> 403
            hidden = await doc_a2.put(
                f"/api/v1/patients/{pat_a}",
                json={"phone": "01000000001", "version": 2},
            )
            assert hidden.status_code == 403, hidden.text

            # Intentional clear with fresh version -> 200
            clr = await doc_a.put(
                f"/api/v1/patients/{pat_a}",
                json={"medical_history": "", "phone": "", "version": 2},
            )
            assert clr.status_code == 200, clr.text
            assert clr.json()["data"]["version"] == 3
        finally:
            await doc_a.aclose()
            await doc_a2.aclose()
            await doc_b.aclose()

    _run_async(_run())

    ver, raw_phone, raw_hist = _restricted_read(
        pg15_env["app_url"],
        clinic_a["tenant_id"],
        "SELECT version, phone, medical_history FROM patients WHERE id = %s",
        (pat_a,),
    )[0]
    assert ver == 3
    assert _decrypt_value(raw_phone) == ""
    assert _decrypt_value(raw_hist) == ""


def test_r009_legacy_crud_update_patient_enforces_version_and_dirty_only(pg15_env):
    from backend import schemas
    from backend.crud import patient as crud_patient
    from backend.services.patient_service import (
        PatientVersionConflictError,
        PatientVersionRequiredError,
    )
    from backend.utils.patient_search_normalization import patient_phone_search_hash

    clinic = _seed_clinic(pg15_env["system_url"], tag="crud")
    tid, doc_id = clinic["tenant_id"], clinic["doctor_id"]
    pat_id = _seed_patient(
        pg15_env["system_url"],
        tenant_id=tid,
        name="Legacy CRUD Patient",
        phone="01022223333",
        assigned_doctor_id=doc_id,
        clinic_file_number=105,
    )

    async def _run():
        engine = create_async_engine(_async_pg_url(pg15_env["app_url"]), future=True)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            async def _bind(s: AsyncSession):
                await s.execute(text("SELECT set_config('rls.bypass_rls', 'false', true)"))
                await s.execute(text("SELECT set_config('rls.tenant_id', :tid, true)"), {"tid": str(tid)})

            async with factory() as s:
                await _bind(s)
                updated = await crud_patient.update_patient(
                    s,
                    pat_id,
                    schemas.PatientUpdate(medical_history="Ibuprofen allergy", version=1),
                    tid,
                )
                assert updated.version == 2

            async with factory() as s:
                await _bind(s)
                with pytest.raises(PatientVersionRequiredError):
                    await crud_patient.update_patient(
                        s,
                        pat_id,
                        schemas.PatientCreate(name="Legacy Overwrite", phone="01000000000"),
                        tid,
                    )

            async with factory() as s:
                await _bind(s)
                with pytest.raises(PatientVersionConflictError):
                    await crud_patient.update_patient(
                        s,
                        pat_id,
                        schemas.PatientUpdate(phone="01099990000", version=1),
                        tid,
                    )

            async with factory() as s:
                await _bind(s)
                updated_phone = await crud_patient.update_patient(
                    s,
                    pat_id,
                    schemas.PatientUpdate(phone="01088887777", version=2),
                    tid,
                )
                assert updated_phone.version == 3
        finally:
            await engine.dispose()

    _run_async(_run())

    ver, raw_phone, phone_hash, raw_hist = _restricted_read(
        pg15_env["app_url"],
        tid,
        "SELECT version, phone, phone_search_hash, medical_history FROM patients WHERE id = %s",
        (pat_id,),
    )[0]
    assert ver == 3
    assert _decrypt_value(raw_phone) == "01088887777"
    assert phone_hash == patient_phone_search_hash("01088887777")
    assert _decrypt_value(raw_hist) == "Ibuprofen allergy"
