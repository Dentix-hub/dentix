"""Run T-070 on an isolated local API. --smoke-only checks HTTP contracts without k6."""

import argparse
import base64
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

import httpx
import psycopg2

from scripts.ops.run_real_app_e2e import (
    DisposablePostgresCluster,
    PROJECT_ROOT,
    _pick_free_port,
    _python_bin,
    _terminate_proc,
    _wait_for_http,
)


def smoke(root, password):
    with httpx.Client(base_url=root, timeout=30, follow_redirects=True, trust_env=False) as client:
        auth = client.post("/api/v1/auth/token", data={"username": "admin_stress_1", "password": password})
        auth.raise_for_status()
        client.headers.update(
            {"Authorization": "Bearer " + auth.json()["access_token"], "X-CSRF-Token": client.cookies["csrf_token"]}
        )
        for path in ("stats/dashboard", "patients", "appointments", "lab-orders"):
            client.get("/api/v1/" + path).raise_for_status()
        session = client.get("/api/auth/session").raise_for_status().json()
        epoch = session.get("data", session)["restore_epoch"]
        assert epoch == 3
        patient = (
            client.post(
                "/api/v1/patients",
                json={
                    "name": "K6 Synthetic Smoke",
                    "phone": "01000000123",
                },
            )
            .raise_for_status()
            .json()["data"]
        )
        payment = (
            client.post(
                "/api/v1/payments",
                headers={
                    "X-Client-Contract-Version": "2",
                    "X-Tenant-Restore-Epoch": str(epoch),
                    "Idempotency-Key": secrets.token_hex(16),
                },
                json={
                    "amount": 100,
                    "patient_id": patient["id"],
                    "payment_method": "cash",
                    "expected_clinic_file_number": patient["clinic_file_number"] or "unassigned",
                },
            )
            .raise_for_status()
            .json()["data"]
        )
        rows = client.get("/api/v1/payments", params={"patient_id": patient["id"]}).raise_for_status().json()["data"]
        assert len(rows) == 1 and rows[0]["id"] == payment["id"] and rows[0]["patient_id"] == patient["id"]
        print("HTTP smoke only, epoch 3, one matching receipt. No k6 performance measurement.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-only", action="store_true")
    args = parser.parse_args()
    if not args.smoke_only and not shutil.which("k6"):
        parser.error("k6 executable required for load testing")
    port = _pick_free_port()
    root = f"http://127.0.0.1:{port}"
    password = secrets.token_urlsafe(24) + "Aa1!"
    with (
        DisposablePostgresCluster(preferred_major=15, require_major=15) as cluster,
        tempfile.TemporaryDirectory() as tmp,
    ):
        cluster.run_migrations()
        cluster.provision_restricted_roles()
        env = dict(
            PATH=os.environ["PATH"],
            HOME=tmp,
            PYTHONPATH=str(PROJECT_ROOT),
            DATABASE_URL=cluster.app_url,
            SYSTEM_DATABASE_URL=cluster.system_url,
            DB_SSL_MODE="disable",
            ENVIRONMENT="test",
            RATE_LIMIT_MODE="off",
            SECRET_KEY=secrets.token_urlsafe(48),
            ENABLE_IN_PROCESS_WORKERS="false",
            ENCRYPTION_KEY=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            ENFORCE_V2_FINANCIAL_CONTRACT="1",
            FRONTEND_URL=root,
            CORS_ORIGINS=root,
        )
        log = Path(tmp) / "api.log"
        with log.open("w") as stream:
            proc = subprocess.Popen(
                [_python_bin(), "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=PROJECT_ROOT,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        try:
            _wait_for_http(root + "/api/v1/health", proc=proc, log_path=log)
            with httpx.Client(base_url=root, timeout=45, trust_env=False) as client:
                for i in range(1, 2 if args.smoke_only else 9):
                    user = f"admin_stress_{i}"
                    client.cookies.clear()
                    client.post(
                        "/api/v1/auth/register_clinic",
                        data={
                            "clinic_name": f"Synthetic K6 {i}",
                            "admin_username": user,
                            "admin_password": password,
                            "admin_email": f"{user}@example.invalid",
                            "contact_phone": f"0100000020{i}",
                        },
                    ).raise_for_status()
                    with psycopg2.connect(cluster.owner_url) as conn, conn.cursor() as cur:
                        cur.execute(
                            """UPDATE tenants SET plan='business', subscription_status='active',
                            restore_epoch=3 WHERE id=(SELECT tenant_id FROM users WHERE username=%s)""",
                            (user,),
                        )
                        assert cur.rowcount == 1
            if args.smoke_only:
                smoke(root, password)
            else:
                subprocess.run(
                    ["k6", "run", "--no-usage-report", "tests/k6/scenarios/load_test.js"],
                    cwd=PROJECT_ROOT,
                    check=True,
                    env=dict(PATH=os.environ["PATH"], HOME=tmp, BASE_URL=root, STRESS_PASSWORD=password),
                )
        finally:
            _terminate_proc(proc)


if __name__ == "__main__":
    main()
