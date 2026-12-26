"""PR-6A: AI readiness diagnostics, Groq ZDR profile generator and clinic settings."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from backend import models
from backend.ai.provider_gateway import ProviderGateway, ProviderRequest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "generate_groq_provider_profile.py"
SYNTHETIC_GROQ_KEY = "gsk_pr6a_synthetic_test_key_never_real_0001"


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_groq_provider_profile_pr6a", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _generate_profile(tmp_path, monkeypatch, capsys, *, api_key: str = SYNTHETIC_GROQ_KEY):
    generator = _load_generator()
    monkeypatch.setenv("GROQ_API_KEY", api_key)
    output = tmp_path / "groq-provider-profile.json"
    exit_code = generator.main([
        "--output", str(output),
        "--account-ref", "org_pr6a_synthetic",
        "--model", "openai/gpt-oss-20b",
        "--model", "openai/gpt-oss-120b",
        "--valid-days", "30",
        "--rpm", "30",
        "--rpd", "1000",
        "--tpm", "8000",
        "--tpd", "200000",
        "--max-concurrency", "4",
        "--max-output-tokens", "1024",
    ])
    captured = capsys.readouterr()
    assert exit_code == 0
    raw = output.read_bytes()
    return generator, output, raw, hashlib.sha256(raw).hexdigest().lower(), captured


def test_groq_profile_generator_matches_gateway_and_never_prints_secret(tmp_path, monkeypatch, capsys):
    _, output, raw, profile_sha, captured = _generate_profile(tmp_path, monkeypatch, capsys)
    printed = captured.out + captured.err
    assert SYNTHETIC_GROQ_KEY not in printed
    assert f"AI_PROVIDER_PROFILE_SHA256={profile_sha}" in captured.out
    assert str(output) in captured.out
    assert "EXTERNAL_AI_PHI_MODE=deidentified" in captured.out

    profile_data = json.loads(raw.decode("utf-8"))
    expected_key_sha = hashlib.sha256(SYNTHETIC_GROQ_KEY.encode("utf-8")).hexdigest().lower()
    assert profile_data["key_sha256"] == expected_key_sha
    assert expected_key_sha not in printed
    assert profile_data["schema"] in {"dentix-provider-profile/v1", "dentix-t002-manual-profile/v1"}
    assert profile_data["inference_apis_zdr"] is True
    assert profile_data["tier"] == "free"

    request = ProviderRequest(
        messages=[{"role": "user", "content": "readiness probe"}],
        model="openai/gpt-oss-20b",
        scope="chat",
        endpoint=profile_data["allowed_endpoint"],
        api_key=SYNTHETIC_GROQ_KEY,
        profile_path=str(output),
        expected_profile_sha256=profile_sha,
    )
    verified, error = ProviderGateway()._load_and_verify_profile(request, api_key=SYNTHETIC_GROQ_KEY)
    assert error is None
    assert verified is not None
    assert verified.key_sha256 == expected_key_sha
    assert verified.profile_sha256 == profile_sha


def test_groq_profile_generator_requires_key_without_leaking(tmp_path, monkeypatch, capsys):
    generator = _load_generator()
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert generator.main(["--output", str(tmp_path / "missing.json")]) == 2
    captured = capsys.readouterr()
    assert "GROQ_API_KEY is not set" in captured.err
    assert not (tmp_path / "missing.json").exists()


def test_super_admin_ai_readiness_reports_gates_without_secrets(
    client, db_session, super_admin_headers, admin_headers, tmp_path, monkeypatch, capsys
):
    _, profile_path, raw, profile_sha, _ = _generate_profile(tmp_path, monkeypatch, capsys)
    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setenv("ENCRYPTION_KEY", encryption_key)
    monkeypatch.setenv("GROQ_API_KEY", SYNTHETIC_GROQ_KEY)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.setenv("AI_PROVIDER_PROFILE_PATH", str(profile_path))
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", profile_sha)
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    monkeypatch.setenv("AI_READ_ONLY", "false")

    response = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers)
    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["ready"] is True
    assert set(payload["gates"]) == {
        "encryption_key",
        "provider_key",
        "phi_mode",
        "provider_profile_path",
        "provider_profile_integrity",
        "rollout",
    }
    assert all(isinstance(gate["ready"], bool) for gate in payload["gates"].values())
    assert all(isinstance(gate["reason"], str) and gate["reason"] for gate in payload["gates"].values())

    body_text = response.text
    for secret in (SYNTHETIC_GROQ_KEY, encryption_key, "org_pr6a_synthetic"):
        assert secret not in body_text
    profile_key_sha = json.loads(raw.decode("utf-8"))["key_sha256"]
    assert profile_key_sha not in body_text

    # Non-super-admins are rejected by server-side RBAC.
    forbidden = client.get("/api/v1/admin/system/ai-readiness", headers=admin_headers)
    assert forbidden.status_code == 403

    # A tampered digest fails closed with a safe reason code, never the digest.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", "0" * 64)
    tampered = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers)
    tampered_payload = tampered.json()["data"]
    assert tampered_payload["ready"] is False
    assert tampered_payload["gates"]["provider_profile_integrity"] == {
        "ready": False,
        "reason": "provider_profile_sha256_mismatch",
    }
    assert "0" * 64 not in tampered.text

    # Denied PHI mode and disabled rollout are surfaced as boolean gates.
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deny")
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "true")
    denied = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers)
    denied_payload = denied.json()["data"]
    assert denied_payload["gates"]["phi_mode"]["reason"] == "phi_mode_denied"
    assert denied_payload["gates"]["rollout"]["reason"] == "ai_globally_disabled"


def test_groq_profile_generator_print_b64_matches_file_and_never_prints_secret(
    tmp_path, monkeypatch, capsys
):
    generator = _load_generator()
    monkeypatch.setenv("GROQ_API_KEY", SYNTHETIC_GROQ_KEY)
    output = tmp_path / "groq-provider-profile.json"
    exit_code = generator.main([
        "--output", str(output),
        "--account-ref", "org_pr6a_b64_synthetic",
        "--model", "openai/gpt-oss-20b",
        "--print-b64",
    ])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert SYNTHETIC_GROQ_KEY not in (captured.out + captured.err)

    raw = output.read_bytes()
    expected_sha = hashlib.sha256(raw).hexdigest().lower()
    assert f"AI_PROVIDER_PROFILE_SHA256={expected_sha}" in captured.out

    b64_lines = [line for line in captured.out.splitlines() if line.startswith("AI_PROVIDER_PROFILE_B64=")]
    assert len(b64_lines) == 1
    b64_value = b64_lines[0].split("=", 1)[1]
    assert base64.b64decode(b64_value.encode("ascii"), validate=True) == raw


def test_provider_gateway_accepts_b64_profile_and_fails_closed(tmp_path, monkeypatch, capsys):
    _, profile_path, raw, profile_sha, _ = _generate_profile(tmp_path, monkeypatch, capsys)
    profile_data = json.loads(raw.decode("utf-8"))
    b64_value = base64.b64encode(raw).decode("ascii")

    monkeypatch.delenv("AI_PROVIDER_PROFILE_PATH", raising=False)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", b64_value)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", profile_sha)

    request = ProviderRequest(
        messages=[{"role": "user", "content": "b64 readiness probe"}],
        model="openai/gpt-oss-20b",
        scope="chat",
        endpoint=profile_data["allowed_endpoint"],
        api_key=SYNTHETIC_GROQ_KEY,
    )
    verified, error = ProviderGateway()._load_and_verify_profile(request, api_key=SYNTHETIC_GROQ_KEY)
    assert error is None
    assert verified is not None
    assert verified.profile_sha256 == profile_sha

    # Invalid base64 fails closed.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", "!!!not-base64!!!")
    verified, error = ProviderGateway()._load_and_verify_profile(request, api_key=SYNTHETIC_GROQ_KEY)
    assert verified is None
    assert error is not None and error[0] == "provider_profile_invalid_b64"

    # SHA-256 mismatch fails closed.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", b64_value)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", "0" * 64)
    verified, error = ProviderGateway()._load_and_verify_profile(request, api_key=SYNTHETIC_GROQ_KEY)
    assert verified is None
    assert error is not None and error[0] == "profile_sha256_mismatch"

    # Both path and base64 configured fails closed.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_PATH", str(profile_path))
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", profile_sha)
    verified, error = ProviderGateway()._load_and_verify_profile(request, api_key=SYNTHETIC_GROQ_KEY)
    assert verified is None
    assert error is not None and error[0] == "provider_profile_ambiguous_config"


def test_super_admin_ai_readiness_supports_b64_profile_without_leaks(
    client, db_session, super_admin_headers, tmp_path, monkeypatch, capsys
):
    _, profile_path, raw, profile_sha, _ = _generate_profile(tmp_path, monkeypatch, capsys)
    encryption_key = Fernet.generate_key().decode()
    b64_value = base64.b64encode(raw).decode("ascii")
    profile_key_sha = json.loads(raw.decode("utf-8"))["key_sha256"]

    monkeypatch.setenv("ENCRYPTION_KEY", encryption_key)
    monkeypatch.setenv("GROQ_API_KEY", SYNTHETIC_GROQ_KEY)
    monkeypatch.setenv("EXTERNAL_AI_PHI_MODE", "deidentified")
    monkeypatch.delenv("AI_PROVIDER_PROFILE_PATH", raising=False)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", b64_value)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", profile_sha)
    monkeypatch.setenv("AI_GLOBAL_DISABLE", "false")
    monkeypatch.setenv("AI_READ_ONLY", "false")

    response = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers)
    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["ready"] is True
    assert payload["gates"]["provider_profile_path"] == {
        "ready": True,
        "reason": "provider_profile_b64_configured",
    }
    assert payload["gates"]["provider_profile_integrity"] == {
        "ready": True,
        "reason": "provider_profile_verified",
    }

    for secret in (
        SYNTHETIC_GROQ_KEY,
        encryption_key,
        b64_value,
        "org_pr6a_synthetic",
        profile_key_sha,
    ):
        assert secret not in response.text

    # Invalid base64 fails closed on both gates.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", "!!!not-base64!!!")
    bad_b64 = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers).json()["data"]
    assert bad_b64["ready"] is False
    assert bad_b64["gates"]["provider_profile_path"] == {
        "ready": False,
        "reason": "provider_profile_invalid_b64",
    }
    assert bad_b64["gates"]["provider_profile_integrity"] == {
        "ready": False,
        "reason": "provider_profile_invalid_b64",
    }

    # Tampered SHA-256 fails closed.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_B64", b64_value)
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", "0" * 64)
    bad_sha = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers).json()["data"]
    assert bad_sha["ready"] is False
    assert bad_sha["gates"]["provider_profile_integrity"] == {
        "ready": False,
        "reason": "provider_profile_sha256_mismatch",
    }

    # Both path and base64 configured fails closed.
    monkeypatch.setenv("AI_PROVIDER_PROFILE_PATH", str(profile_path))
    monkeypatch.setenv("AI_PROVIDER_PROFILE_SHA256", profile_sha)
    both = client.get("/api/v1/admin/system/ai-readiness", headers=super_admin_headers).json()["data"]
    assert both["ready"] is False
    assert both["gates"]["provider_profile_path"] == {
        "ready": False,
        "reason": "provider_profile_ambiguous_config",
    }
    assert both["gates"]["provider_profile_integrity"] == {
        "ready": False,
        "reason": "provider_profile_ambiguous_config",
    }


def test_put_tenant_settings_saves_clinic_profile_fields(client, db_session, test_tenant, admin_headers):
    other_tenant = models.Tenant(name="Untouched Clinic", is_active=True)
    db_session.add(other_tenant)
    db_session.commit()
    db_session.refresh(other_tenant)

    response = client.put(
        "/api/v1/settings/tenant",
        json={
            "name": "Renamed Dental Clinic",
            "clinic_phone": "01012345678",
            "clinic_address": "12 Nile Street, Cairo",
            "logo": "https://cdn.example.com/clinic-logo.png",
        },
        headers=admin_headers,
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["name"] == "Renamed Dental Clinic"
    assert data["clinic_phone"] == "01012345678"
    assert data["clinic_address"] == "12 Nile Street, Cairo"
    assert data["logo"] == "https://cdn.example.com/clinic-logo.png"

    db_session.expire_all()
    saved = db_session.get(models.Tenant, test_tenant.id)
    assert saved.name == "Renamed Dental Clinic"
    assert saved.clinic_phone == "01012345678"
    assert saved.clinic_address == "12 Nile Street, Cairo"
    assert saved.logo == "https://cdn.example.com/clinic-logo.png"

    untouched = db_session.get(models.Tenant, other_tenant.id)
    assert untouched.name == "Untouched Clinic"
    assert untouched.clinic_phone is None

    blank_name = client.put(
        "/api/v1/settings/tenant",
        json={"name": "   "},
        headers=admin_headers,
    )
    assert blank_name.status_code == 422


def test_onboarding_m1_link_targets_subscription_tab(client, db_session, admin_headers):
    flag = db_session.execute(
        select(models.FeatureFlag).where(models.FeatureFlag.key == "onboarding_checklist")
    ).scalar_one_or_none()
    if not flag:
        flag = models.FeatureFlag(
            key="onboarding_checklist",
            description="Onboarding checklist",
            is_global_enabled=True,
            rollout_percentage=100,
        )
        db_session.add(flag)
    else:
        flag.is_global_enabled = True
        flag.rollout_percentage = 100
    db_session.commit()

    response = client.get("/api/v1/onboarding/status", headers=admin_headers)
    assert response.status_code == 200
    steps = {step["key"]: step for step in response.json()["steps"]}
    assert steps["M1"]["link"] == "/settings?tab=subscription"
