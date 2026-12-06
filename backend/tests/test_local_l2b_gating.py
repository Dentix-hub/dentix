"""L2b tests: cloud feature gating and edition capability exposure."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

import backend.main as main_module
from backend.core.config import (
    get_edition_capabilities,
    get_subscription_enforcement_mode,
)


def test_saas_capabilities_all_true_by_default(monkeypatch):
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    caps = get_edition_capabilities()
    assert caps == {
        "super_admin": True,
        "billing_subscriptions": True,
        "ai_assistant": True,
        "ocr": True,
        "google_drive": True,
        "web_push": True,
        "whatsapp_api": True,
        "forgot_password_email": True,
        "self_registration": True,
    }


def test_local_capabilities_all_false_and_enforcement_off(monkeypatch):
    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("SUBSCRIPTION_ENFORCEMENT_MODE", "enforce")
    assert get_subscription_enforcement_mode() == "off"
    caps = get_edition_capabilities()
    assert all(v is False for v in caps.values())


def test_global_settings_exposes_edition_and_capabilities_in_saas(monkeypatch):
    monkeypatch.delenv("DENTIX_EDITION", raising=False)
    with TestClient(main_module.app) as client:
        res = client.get("/api/v1/global-settings")
        assert res.status_code == 200
        body = res.json()["data"]
        assert body["edition"] == "saas"
        assert body["capabilities"]["super_admin"] is True
        assert body["capabilities"]["ai_assistant"] is True


def test_local_edition_unmounts_cloud_routers_and_gates_endpoints(tmp_path):
    project_root = Path(__file__).resolve().parents[2]
    py_bin = str(project_root / ".venv" / "bin" / "python")
    env = os.environ.copy()
    env["DENTIX_EDITION"] = "local"
    env["ENVIRONMENT"] = "test"
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'l2b_local.db'}"
    env["SECRET_KEY"] = "local-l2b-test-secret-key-at-least-32-chars"
    env["PYTHONPATH"] = str(project_root)

    script = """
import json
from fastapi.testclient import TestClient
from backend.main import app

client = TestClient(app)
paths = {getattr(r, "path", "") for r in app.routes}
expected_absent_prefixes = [
    "/api/v1/admin/tenants",
    "/api/v1/admin/subscriptions",
    "/api/v1/admin/system",
    "/api/v1/admin/audit",
    "/api/v1/admin/stats",
    "/api/v1/admin/security",
    "/api/v1/admin/features",
    "/api/v1/admin/finance",
    "/api/v1/admin/clinical",
    "/api/v1/system",
    "/api/v1/ai",
    "/api/v1/assistant",
    "/api/v1/settings/drive",
    "/api/v1/push",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
]
present = [p for p in paths if any(p.startswith(pref) for pref in expected_absent_prefixes)]
assert present == [], f"Cloud routes unexpectedly mounted in local mode: {present}"

# Clinic doctors router must remain mounted
assert "/api/v1/admin/doctors/visibility" in paths

results = {}
for method, path in [
    ("GET", "/api/v1/admin/tenants"),
    ("GET", "/api/v1/ai/admin/stats"),
    ("POST", "/api/v1/ai/query"),
    ("GET", "/api/v1/settings/drive/auth"),
    ("POST", "/api/v1/push/subscribe"),
    ("POST", "/api/v1/auth/forgot-password"),
    ("POST", "/api/v1/auth/register_clinic"),
    ("GET", "/api/v1/settings/backup/callback?code=x"),
]:
    resp = client.request(method, path, headers={"Authorization": "Bearer dummy-token"})
    results[f"{method} {path}"] = resp.status_code

gs = client.get("/api/v1/global-settings")
assert gs.status_code == 200
print(json.dumps({"statuses": results, "global_settings": gs.json()["data"]}))
"""
    proc = subprocess.run(
        [py_bin, "-c", script],
        env=env,
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    # On POST, FastAPI matches GET /{full_path:path} SPA catch-all -> 405 Method Not Allowed
    # (or 404 when the endpoint itself is mounted and raises 404). Neither route is active!
    expected_codes = {
        "GET /api/v1/admin/tenants": {404},
        "GET /api/v1/ai/admin/stats": {404},
        "POST /api/v1/ai/query": {404, 405},
        "GET /api/v1/settings/drive/auth": {404},
        "POST /api/v1/push/subscribe": {404, 405},
        "POST /api/v1/auth/forgot-password": {404, 405},
        "POST /api/v1/auth/register_clinic": {404, 405},
        "GET /api/v1/settings/backup/callback?code=x": {404},
    }
    for key, code in payload["statuses"].items():
        assert code in expected_codes[key], f"Unexpected status for {key}: got {code}"
    assert payload["global_settings"]["edition"] == "local"
    assert all(v is False for v in payload["global_settings"]["capabilities"].values())
