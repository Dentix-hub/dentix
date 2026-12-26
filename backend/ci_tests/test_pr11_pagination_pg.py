"""Real isolated PG 15 + FastAPI HTTP wire JSON tests for PR-11 pagination (T-032, T-033)."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import psycopg2
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.core.permissions import Permission
from backend.database import get_async_db
from backend.routers import appointments as appointments_router
from backend.routers import patients as patients_router
from backend.routers.auth import get_current_user
from scripts.ops.synthetic_pg_harness import DisposablePostgresCluster


def _async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)


def _seed(conn, tenant_id: int = 110001):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tenants (
                id, name, subscription_status, plan, is_active,
                created_at, total_revenue, backup_frequency, timezone,
                payment_failed_count, is_deleted, google_connection_status,
                google_connection_generation, restore_epoch
            )
            VALUES (%s, 'PR11 Clinic', 'active', 'trial', TRUE, NOW(), 0, 'off', 'Africa/Cairo', 0, FALSE, 'disconnected', 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO users (
                id, tenant_id, username, full_name, email, hashed_password, role,
                failed_login_attempts, is_2fa_enabled,
                patient_visibility_mode, can_view_other_doctors_history,
                is_active, is_deleted, commission_percent, fixed_salary, per_appointment_fee
            )
            VALUES (110101, %s, 'pr11_admin', 'Dr Admin', 'admin110@example.invalid', 'hash', 'admin', 0, FALSE, 'all_assigned', TRUE, TRUE, FALSE, 0, 0, 0)
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            INSERT INTO patients (id, tenant_id, name, clinic_file_number, version, is_deleted, created_at)
            VALUES (110201, %s, 'Patient P', 1, 1, FALSE, NOW())
            ON CONFLICT (id) DO NOTHING
            """,
            (tenant_id,),
        )
    conn.commit()


def _build_test_app(session_factory, user):
    app = FastAPI()
    app.include_router(appointments_router.router, prefix="/api/v1")
    app.include_router(patients_router.router, prefix="/api/v1")

    async def _override_db():
        async with session_factory() as s:
            yield s

    async def _override_user():
        return user

    app.dependency_overrides[get_async_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    # Ensure require_permission resolves the overridden user regardless of import path
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        if not dependant:
            continue
        for dep in dependant.dependencies:
            fn = dep.call
            if fn and getattr(fn, "__name__", "") == "_checker":
                app.dependency_overrides[fn] = _override_user
    return app


def test_pr11_t032_and_t033_composite_cursor_offset_filters_and_summary():
    with DisposablePostgresCluster(preferred_major=15) as cluster:
        cluster.run_migrations()
        with psycopg2.connect(cluster.owner_url) as conn:
            _seed(conn)
            with conn.cursor() as cur:
                # T-032: 5 appointments with IDENTICAL timestamp (IDs 1..5)
                same_ts = datetime(2027, 6, 1, 10, 0, 0)
                for aid in range(1, 6):
                    cur.execute(
                        """
                        INSERT INTO appointments (id, tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, is_deleted, version_id)
                        VALUES (%s, 110001, 110201, 110101, %s, 30, 'Scheduled', FALSE, 1)
                        """,
                        (aid, same_ts),
                    )
            conn.commit()

        engine = create_async_engine(_async_url(cluster.owner_url), pool_size=4, max_overflow=4)
        session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        admin = SimpleNamespace(
            id=110101,
            tenant_id=110001,
            role="admin",
            username="pr11_admin",
            full_name="Dr Admin",
            patient_visibility_mode="all_assigned",
            can_view_other_doctors_history=True,
            permissions=[p.value for p in Permission],
        )
        app = _build_test_app(session_factory, admin)

        with TestClient(app) as client:
            # --- T-032: 5 equal timestamps, limit 2 -> IDs 5,4 | 3,2 | 1 ---
            p1 = client.get("/api/v1/appointments?limit=2")
            assert p1.status_code == 200
            j1 = p1.json()
            assert [r["id"] for r in j1["data"]] == [5, 4]
            assert j1["pagination"]["has_more"] is True
            assert isinstance(j1["pagination"]["next_cursor"], str)

            p2 = client.get(f"/api/v1/appointments?limit=2&cursor={j1['pagination']['next_cursor']}")
            assert p2.status_code == 200
            j2 = p2.json()
            assert [r["id"] for r in j2["data"]] == [3, 2]
            assert j2["pagination"]["has_more"] is True
            assert isinstance(j2["pagination"]["next_cursor"], str)

            p3 = client.get(f"/api/v1/appointments?limit=2&cursor={j2['pagination']['next_cursor']}")
            assert p3.status_code == 200
            j3 = p3.json()
            assert [r["id"] for r in j3["data"]] == [1]
            assert j3["pagination"]["has_more"] is False
            assert j3["pagination"]["next_cursor"] is None

            # Malformed cursor -> HTTP 400 (never silently resets to page 1)
            bad = client.get("/api/v1/appointments?cursor=not-a-valid-cursor!!!")
            assert bad.status_code == 400
            assert bad.json()["detail"]["code"] == "invalid_cursor"

            # Summary endpoint counts alias statuses for exact clinic date
            with psycopg2.connect(cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE appointments SET status = 'Arrived' WHERE id = 1")
                    cur.execute("UPDATE appointments SET status = 'In Progress' WHERE id = 2")
                    cur.execute("UPDATE appointments SET status = 'Completed' WHERE id = 3")
                    cur.execute("UPDATE appointments SET status = 'No Show' WHERE id = 4")
                conn.commit()
            summ = client.get("/api/v1/appointments/summary?business_date=2027-06-01")
            assert summ.status_code == 200
            s_data = summ.json()["data"]
            assert s_data["total"] == 5
            assert s_data["waiting"] == 1
            assert s_data["in_chair"] == 1
            assert s_data["completed"] == 1
            assert s_data["cancelled"] == 1
            assert s_data["scheduled"] == 1

            # Detail lookup (T-040 backend)
            det = client.get("/api/v1/appointments/5")
            assert det.status_code == 200
            assert det.json()["data"]["id"] == 5
            assert client.get("/api/v1/appointments/999999").status_code == 404

            # --- T-033: Add 115 more rows (total 120), verify skip=20&limit=20, limit=100 cursor, half-open range ---
            with psycopg2.connect(cluster.owner_url) as conn:
                with conn.cursor() as cur:
                    base = datetime(2027, 6, 2, 8, 0, 0)
                    for idx in range(115):
                        cur.execute(
                            """
                            INSERT INTO appointments (id, tenant_id, patient_id, doctor_id, date_time, duration_minutes, status, is_deleted, version_id)
                            VALUES (%s, 110001, 110201, 110101, %s, 30, 'Scheduled', FALSE, 1)
                            """,
                            (100 + idx, base + timedelta(minutes=30 * idx)),
                        )
                conn.commit()

            all_120_desc = list(range(214, 99, -1)) + [5, 4, 3, 2, 1]
            off_res = client.get("/api/v1/appointments?skip=20&limit=20")
            assert off_res.status_code == 200
            assert [r["id"] for r in off_res.json()["data"]] == all_120_desc[20:40]

            cur100 = client.get("/api/v1/appointments?limit=100")
            assert cur100.status_code == 200
            jc1 = cur100.json()
            assert len(jc1["data"]) == 100
            assert jc1["pagination"]["has_more"] is True

            cur_rest = client.get(f"/api/v1/appointments?limit=100&cursor={jc1['pagination']['next_cursor']}")
            assert cur_rest.status_code == 200
            jc2 = cur_rest.json()
            assert len(jc2["data"]) == 20
            assert jc2["pagination"]["has_more"] is False
            assert jc2["pagination"]["next_cursor"] is None
            assert [r["id"] for r in jc1["data"] + jc2["data"]] == all_120_desc

            # Half-open [start, end) excludes exact end timestamp
            half = client.get(
                "/api/v1/appointments?start_date=2027-06-01T10:00:00&end_date=2027-06-02T08:00:00&limit=100"
            )
            assert half.status_code == 200
            assert sorted(r["id"] for r in half.json()["data"]) == [1, 2, 3, 4, 5]

            # Malformed patient cursor -> 400 (use params so # is URL-encoded)
            bad_pat = client.get("/api/v1/patients", params={"cursor": "###invalid###"})
            assert bad_pat.status_code == 400
            assert bad_pat.json()["detail"]["code"] == "invalid_cursor"
