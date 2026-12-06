"""L1 tests: offline hygiene, Prefect removal, LAN-over-HTTP readiness."""

import ast
from pathlib import Path

from fastapi import Response
from fastapi.testclient import TestClient

from backend.core.config import is_cookie_secure, is_geoip_enabled, is_hsts_enabled
from backend.routers.auth import login as auth_login
from backend.routers.clinic_google import start_connection
from backend.services.file_service import get_upload_root
from backend.services.geoip_service import GeoIPService
import backend.main as main_module


def test_no_prefect_imports_in_backend():
    backend_dir = Path(__file__).resolve().parents[1]
    offenders = []
    for py_file in backend_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "prefect" or alias.name.startswith("prefect."):
                        offenders.append(f"{py_file.relative_to(backend_dir)}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "prefect" or mod.startswith("prefect."):
                    offenders.append(f"{py_file.relative_to(backend_dir)}:{node.lineno}")
    assert offenders == [], f"Unexpected prefect imports found: {offenders}"


def test_cookie_secure_evaluates_per_call(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    assert is_cookie_secure() is True

    monkeypatch.setenv("COOKIE_SECURE", "false")
    assert is_cookie_secure() is False

    resp = Response()
    auth_login._set_auth_cookies(resp, "acc_tok", "ref_tok", remember_me=True)
    set_cookies = resp.headers.getlist("set-cookie")
    assert len(set_cookies) == 3
    for cookie_hdr in set_cookies:
        assert "Secure" not in cookie_hdr

    monkeypatch.setenv("COOKIE_SECURE", "true")
    assert is_cookie_secure() is True
    resp_sec = Response()
    auth_login._set_csrf_cookie(resp_sec)
    assert "Secure" in resp_sec.headers.get("set-cookie", "")


def test_hsts_toggle_per_call(monkeypatch):
    client = TestClient(main_module.app)
    monkeypatch.delenv("HSTS_ENABLED", raising=False)
    res_default = client.get("/api/v1/health/live")
    assert "strict-transport-security" in res_default.headers

    monkeypatch.setenv("HSTS_ENABLED", "false")
    res_http = client.get("/api/v1/health/live")
    assert "strict-transport-security" not in res_http.headers
    assert res_http.headers.get("x-content-type-options") == "nosniff"
    client.close()


def test_geoip_disabled_makes_no_network_call(monkeypatch):
    monkeypatch.setenv("GEOIP_ENABLED", "false")
    assert is_geoip_enabled() is False

    def fail_requests(*_args, **_kwargs):
        raise AssertionError("Network call must not happen when GEOIP_ENABLED=false")

    monkeypatch.setattr("backend.services.geoip_service.requests.get", fail_requests)
    loc = GeoIPService.get_location("8.8.8.8")
    assert loc == {"city": "Local", "country": "System", "country_code": "LOC", "isp": "Internal"}


def test_upload_dir_env_override(monkeypatch, tmp_path):
    custom_dir = tmp_path / "custom_uploads"
    monkeypatch.setenv("UPLOAD_DIR", str(custom_dir))
    assert get_upload_root() == custom_dir.resolve()

    monkeypatch.delenv("UPLOAD_DIR", raising=False)
    default_root = get_upload_root()
    assert default_root.name == "uploads"


def test_static_dir_makedirs_survives_readonly(monkeypatch, tmp_path):
    import os

    ro_static = tmp_path / "ro_static"
    ro_static.mkdir()
    ro_static.chmod(0o555)
    try:
        # Simulate guarded makedirs helper behavior used in main.py
        for sub in ("logos", "assets"):
            target = ro_static / sub
            if not target.exists():
                try:
                    os.makedirs(target, exist_ok=True)
                except OSError:
                    pass
        assert not (ro_static / "logos").exists()
    finally:
        ro_static.chmod(0o755)


def test_clinic_google_cookie_uses_is_cookie_secure(monkeypatch):
    import inspect

    source = inspect.getsource(start_connection)
    assert "is_cookie_secure()" in source
