"""L3a tests: Ed25519 offline licensing, hardware 2-of-3 binding, 7-day grace, seats, clock rollback."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend import auth, models
from backend.database import Base
from backend.local import state as local_state
from backend.local.licensing.hardware import (
    FakeHardwareFingerprintProvider,
    compute_hw_hashes,
)
from backend.local.licensing.policy import (
    LocalLicensePolicy,
    generate_request_code,
)
from backend.local.licensing.request_code import decode_request_code
from backend.local.licensing.verifier import LicenseFormatError, parse_and_verify_dlic
from backend.services.account_admission_service import (
    AccountAdmissionService,
    AccountCapacityExceededError,
)
from backend.services.commercial_decision import CommercialDecisionEngine, OperationClass
from backend.services.entitlement_service import EntitlementService
from local_edition.tools.sign_license import cmd_gen_keypair, sign_license_document


@pytest.fixture()
def keypair_b64(tmp_path):
    priv_path = tmp_path / "private_test_key"
    pub_path = tmp_path / "public_test_key.b64"
    cmd_gen_keypair(priv_path, pub_path)
    priv = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    pub_b64 = pub_path.read_text(encoding="utf-8").strip()
    return priv, pub_b64


@pytest.fixture()
def sync_state_store(monkeypatch):
    """In-memory system_settings store backed by a synchronous dict for isolated unit tests."""
    store: dict[str, str] = {}
    monkeypatch.setattr(
        local_state,
        "get_local_setting_sync",
        lambda k, default=None: store.get(k, default),
    )
    monkeypatch.setattr(
        local_state,
        "set_local_setting_sync",
        lambda k, v, description=None: store.__setitem__(k, str(v)),
    )
    monkeypatch.setattr(
        local_state,
        "delete_local_setting_sync",
        lambda k: store.pop(k, None),
    )
    # Also patch imported references inside policy.py
    import backend.local.licensing.policy as policy_mod

    monkeypatch.setattr(policy_mod, "get_local_setting_sync", local_state.get_local_setting_sync)
    monkeypatch.setattr(policy_mod, "set_local_setting_sync", local_state.set_local_setting_sync)
    monkeypatch.setattr(policy_mod, "delete_local_setting_sync", local_state.delete_local_setting_sync)
    LocalLicensePolicy.invalidate_cache()
    try:
        yield store
    finally:
        LocalLicensePolicy.invalidate_cache()


def test_old_license_module_retired():
    repo_root = Path(__file__).resolve().parents[2]
    assert not (repo_root / "backend" / "core" / "license.py").exists()


def test_embedded_production_public_key_loads_cleanly():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from backend.local.licensing.keys import EMBEDDED_PUBLIC_KEY_B64, load_public_key

    assert EMBEDDED_PUBLIC_KEY_B64 == "qT2KIX1lMU10QlCuNNpyvH/IDLCruQNwne6Qcoz8d0M="
    pub = load_public_key()
    assert isinstance(pub, Ed25519PublicKey)
    assert len(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)) == 32


def test_request_code_roundtrip_and_crc_catches_typo():
    inst_id = str(uuid.uuid4())
    provider = FakeHardwareFingerprintProvider("G1", "S1", "D1")
    code, returned_id, hw = generate_request_code(installation_id=inst_id, provider=provider)
    assert returned_id == inst_id
    decoded = decode_request_code(code)
    assert decoded.installation_id == inst_id
    assert decoded.hw_hashes == hw

    # Flip one character in the base32 body (avoid flipping prefix)
    chars = list(code)
    pos = len(chars) - 2
    chars[pos] = "A" if chars[pos] != "A" else "B"
    with pytest.raises(ValueError, match="checksum"):
        decode_request_code("".join(chars))


def test_dlic_signature_tamper_and_wrong_key_rejected(keypair_b64):
    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    provider = FakeHardwareFingerprintProvider("G1", "S1", "D1")
    code, _, _ = generate_request_code(installation_id=inst_id, provider=provider)

    doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="عيادة النور",
        tier="clinic",
        license_type="perpetual",
    )
    raw = json.dumps(doc).encode("utf-8")
    parsed = parse_and_verify_dlic(raw, public_key_b64=pub_b64)
    assert parsed.seats == 5
    assert parsed.customer == "عيادة النور"

    # Tamper payload (bump tier/seats without re-signing)
    tampered = json.loads(raw)
    tampered["payload"]["seats"] = 15
    with pytest.raises(LicenseFormatError):
        parse_and_verify_dlic(json.dumps(tampered), public_key_b64=pub_b64)

    # Wrong public key
    other_pub = base64.b64encode(
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    with pytest.raises(LicenseFormatError):
        parse_and_verify_dlic(raw, public_key_b64=other_pub)


def test_hardware_2_of_3_pass_and_7_day_grace_with_monotonic_clock(
    keypair_b64, sync_state_store, tmp_path, monkeypatch
):
    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", inst_id)
    lic_path = tmp_path / "license.dlic"

    orig_hw = FakeHardwareFingerprintProvider("G-ORIG", "S-ORIG", "D-ORIG")
    code, _, _ = generate_request_code(installation_id=inst_id, provider=orig_hw)
    doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Clinic Test",
        tier="clinic",
        license_type="perpetual",
        now=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    lic_path.write_text(json.dumps(doc), encoding="utf-8")

    day0 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    # 3-of-3 match -> active, no component notice
    s3 = LocalLicensePolicy.evaluate_status(
        now=day0, license_path=lic_path, public_key_b64=pub_b64, provider=orig_hw
    )
    assert s3.state == "active"
    assert s3.can_write is True
    assert s3.single_component_changed is False
    assert s3.hw_matches == 3

    # 1 component swapped (disk replaced -> 2-of-3 match) -> passes, NO grace, soft notice only
    one_swap = FakeHardwareFingerprintProvider("G-ORIG", "S-ORIG", "D-NEW-NVME")
    s2 = LocalLicensePolicy.evaluate_status(
        now=day0, license_path=lic_path, public_key_b64=pub_b64, provider=one_swap
    )
    assert s2.state == "active"
    assert s2.can_write is True
    assert s2.single_component_changed is True
    assert s2.hw_matches == 2
    assert "local.hw_mismatch_since" not in sync_state_store

    # 2 components swapped (only 1-of-3 matches) -> 7-day grace starts
    two_swap = FakeHardwareFingerprintProvider("G-NEW", "S-ORIG", "D-NEW-NVME")
    g0 = LocalLicensePolicy.evaluate_status(
        now=day0, license_path=lic_path, public_key_b64=pub_b64, provider=two_swap
    )
    assert g0.state == "hw_mismatch_grace"
    assert g0.can_write is True
    assert g0.grace_days_remaining == 7
    assert "local.hw_mismatch_since" in sync_state_store

    # Day 6 -> still grace (1 day left)
    day6 = day0 + timedelta(days=6)
    g6 = LocalLicensePolicy.evaluate_status(
        now=day6, license_path=lic_path, public_key_b64=pub_b64, provider=two_swap
    )
    assert g6.state == "hw_mismatch_grace"
    assert g6.can_write is True
    assert g6.grace_days_remaining == 1

    # Clock rollback from Day 6 back to Day 0 CANNOT extend grace!
    g_rb = LocalLicensePolicy.evaluate_status(
        now=day0, license_path=lic_path, public_key_b64=pub_b64, provider=two_swap
    )
    assert g_rb.clock_rollback_detected is True
    assert g_rb.grace_days_remaining == 1

    # Day 8 -> read-only! Clinical history reads still permitted!
    day8 = day0 + timedelta(days=8)
    g8 = LocalLicensePolicy.evaluate_status(
        now=day8, license_path=lic_path, public_key_b64=pub_b64, provider=two_swap
    )
    assert g8.state == "hw_mismatch_readonly"
    assert g8.can_write is False
    assert g8.can_read_clinical is True

    # Installing a new valid .dlic for the new hardware clears grace & restores writes
    new_code, _, _ = generate_request_code(installation_id=inst_id, provider=two_swap)
    new_doc = sign_license_document(
        private_key=priv,
        request_code=new_code,
        customer="Clinic Test",
        tier="clinic",
        license_type="perpetual",
        now=day8,
    )
    installed = LocalLicensePolicy.install_license_bytes(
        json.dumps(new_doc).encode("utf-8"),
        license_path=lic_path,
        public_key_b64=pub_b64,
        provider=two_swap,
    )
    assert installed.state == "active"
    assert installed.can_write is True
    assert "local.hw_mismatch_since" not in sync_state_store


def test_trial_expiry_and_perpetual_clock_rollback(keypair_b64, sync_state_store, tmp_path, monkeypatch):
    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", inst_id)
    hw = FakeHardwareFingerprintProvider("G1", "S1", "D1")
    code, _, _ = generate_request_code(installation_id=inst_id, provider=hw)

    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    trial_doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Trial Clinic",
        tier="clinic",
        license_type="trial",
        trial_days=14,
        now=t0,
    )
    trial_path = tmp_path / "trial.dlic"
    trial_path.write_text(json.dumps(trial_doc), encoding="utf-8")

    # Day 10: trial active
    assert LocalLicensePolicy.evaluate_status(
        now=t0 + timedelta(days=10), license_path=trial_path, public_key_b64=pub_b64, provider=hw
    ).can_write is True

    # Day 15: trial expired -> read-only
    exp = LocalLicensePolicy.evaluate_status(
        now=t0 + timedelta(days=15), license_path=trial_path, public_key_b64=pub_b64, provider=hw
    )
    assert exp.state == "trial_expired_readonly"
    assert exp.can_write is False
    assert exp.can_read_clinical is True

    # Rolling clock back to Day 5 does NOT revive expired trial!
    rb = LocalLicensePolicy.evaluate_status(
        now=t0 + timedelta(days=5), license_path=trial_path, public_key_b64=pub_b64, provider=hw
    )
    assert rb.state == "trial_expired_readonly"
    assert rb.can_write is False
    assert rb.clock_rollback_detected is True

    # Perpetual license with past updates_until + clock rollback -> stays writable (warning only)!
    sync_state_store.clear()
    perp_doc = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Perp Clinic",
        tier="center",
        license_type="perpetual",
        updates_until="2025-01-01",
        now=t0,
    )
    perp_path = tmp_path / "perp.dlic"
    perp_path.write_text(json.dumps(perp_doc), encoding="utf-8")
    LocalLicensePolicy.evaluate_status(
        now=t0 + timedelta(days=100), license_path=perp_path, public_key_b64=pub_b64, provider=hw
    )
    perp_rb = LocalLicensePolicy.evaluate_status(
        now=t0, license_path=perp_path, public_key_b64=pub_b64, provider=hw
    )
    assert perp_rb.state == "active"
    assert perp_rb.can_write is True
    assert perp_rb.clock_rollback_detected is True


def test_local_policy_adapts_commercial_decision_and_entitlements(
    keypair_b64, sync_state_store, tmp_path, monkeypatch
):
    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    lic_path = tmp_path / "license.dlic"
    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", inst_id)
    monkeypatch.setenv("DENTIX_LICENSE_PATH", str(lic_path))

    import backend.local.licensing.keys as keys_mod

    monkeypatch.setattr(keys_mod, "EMBEDDED_PUBLIC_KEY_B64", pub_b64)

    class DummyTenant:
        id = 1
        plan = "trial"
        subscription_status = "expired"
        is_active = True
        policy_revision = 1

    # Unlicensed: clinical history read allowed, writes denied
    read_dec = CommercialDecisionEngine.evaluate_capability(
        DummyTenant(), "clinical", operation=OperationClass.READ_HISTORY.value
    )
    assert read_dec.allowed is True
    write_dec = CommercialDecisionEngine.evaluate_capability(
        DummyTenant(), "clinical", operation=OperationClass.WRITE_BUSINESS.value
    )
    assert write_dec.allowed is False
    ent = EntitlementService.evaluate_tenant_entitlements(DummyTenant())
    assert ent.can_read_clinical is True
    assert ent.can_write_clinical is False

    # Install valid license -> writes allowed
    hw = FakeHardwareFingerprintProvider()
    monkeypatch.setattr("backend.local.licensing.policy.get_default_fingerprint_provider", lambda: hw)
    code, _, _ = generate_request_code(installation_id=inst_id, provider=hw)
    doc = sign_license_document(
        private_key=priv, request_code=code, customer="Clinic", tier="clinic", license_type="perpetual"
    )
    LocalLicensePolicy.install_license_bytes(json.dumps(doc).encode("utf-8"), provider=hw)

    ent_ok = EntitlementService.evaluate_tenant_entitlements(DummyTenant())
    assert ent_ok.can_read_clinical is True
    assert ent_ok.can_write_clinical is True
    assert ent_ok.can_write_billable is True


@pytest.mark.asyncio
async def test_local_seat_enforcement_clinic_5_and_center_15(
    keypair_b64, sync_state_store, tmp_path, monkeypatch
):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    lic_path = tmp_path / "license.dlic"
    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", inst_id)
    monkeypatch.setenv("DENTIX_LICENSE_PATH", str(lic_path))
    import backend.local.licensing.keys as keys_mod

    monkeypatch.setattr(keys_mod, "EMBEDDED_PUBLIC_KEY_B64", pub_b64)
    hw = FakeHardwareFingerprintProvider()
    monkeypatch.setattr("backend.local.licensing.policy.get_default_fingerprint_provider", lambda: hw)
    code, _, _ = generate_request_code(installation_id=inst_id, provider=hw)

    # Install Clinic tier (5 seats)
    doc_clinic = sign_license_document(
        private_key=priv, request_code=code, customer="Clinic", tier="clinic", license_type="perpetual"
    )
    LocalLicensePolicy.install_license_bytes(json.dumps(doc_clinic).encode("utf-8"), provider=hw)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seats.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with Session() as db:
        tenant = models.Tenant(name="Local Clinic", subscription_status="active", is_active=True)
        db.add(tenant)
        await db.flush()
        for i in range(5):
            db.add(
                models.User(
                    username=f"doc{i}",
                    email=f"doc{i}@clinic.local",
                    hashed_password="hash",
                    role="doctor" if i > 0 else "admin",
                    tenant_id=tenant.id,
                    is_active=True,
                )
            )
        await db.commit()

        # 6th active user must fail with Arabic seat-limit message
        with pytest.raises(AccountCapacityExceededError) as exc_info:
            await AccountAdmissionService.admit_active_account(db, tenant_id=tenant.id)
        assert "5" in exc_info.value.detail

        # Upgrade to Center (15 seats) -> admission succeeds
        doc_center = sign_license_document(
            private_key=priv, request_code=code, customer="Center", tier="center", license_type="perpetual"
        )
        LocalLicensePolicy.install_license_bytes(json.dumps(doc_center).encode("utf-8"), provider=hw)
        projected = await AccountAdmissionService.admit_active_account(db, tenant_id=tenant.id)
        assert projected == 6

    await engine.dispose()


def test_entitlement_evaluation_reuses_single_license_status_and_caches(
    keypair_b64, sync_state_store, tmp_path, monkeypatch
):
    priv, pub_b64 = keypair_b64
    inst_id = str(uuid.uuid4())
    lic_path = tmp_path / "license.dlic"
    monkeypatch.setenv("DENTIX_EDITION", "local")
    monkeypatch.setenv("DENTIX_INSTALLATION_ID", inst_id)
    monkeypatch.setenv("DENTIX_LICENSE_PATH", str(lic_path))

    import backend.local.licensing.keys as keys_mod
    import backend.local.licensing.policy as policy_mod

    monkeypatch.setattr(keys_mod, "EMBEDDED_PUBLIC_KEY_B64", pub_b64)

    hw_calls = {"count": 0}

    class CountingHwProvider:
        def collect(self):
            hw_calls["count"] += 1
            return FakeHardwareFingerprintProvider("MG-CACHE", "SB-CACHE", "DK-CACHE").collect()

    hw = CountingHwProvider()
    monkeypatch.setattr(policy_mod, "get_default_fingerprint_provider", lambda: hw)

    code, _, _ = generate_request_code(installation_id=inst_id, provider=hw)
    hw_calls["count"] = 0

    doc_clinic = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Clinic",
        tier="clinic",
        license_type="perpetual",
    )
    LocalLicensePolicy.install_license_bytes(
        json.dumps(doc_clinic).encode("utf-8"),
        provider=hw,
    )
    hw_calls["count"] = 0
    LocalLicensePolicy.invalidate_cache()

    eval_calls = {"count": 0}
    orig_eval = LocalLicensePolicy.evaluate_status.__func__

    def spy_evaluate_status(cls, **kwargs):
        eval_calls["count"] += 1
        return orig_eval(cls, **kwargs)

    monkeypatch.setattr(LocalLicensePolicy, "evaluate_status", classmethod(spy_evaluate_status))

    class DummyTenant:
        id = 1
        plan = "local"
        subscription_status = "active"
        is_active = True
        policy_revision = 1

    ent1 = EntitlementService.evaluate_tenant_entitlements(DummyTenant())
    assert eval_calls["count"] == 1
    assert hw_calls["count"] == 1
    assert ent1.plan_name == "clinic"
    assert ent1.can_write_clinical is True

    # Second runtime evaluation hits the 30s status cache without calling hw.collect() again.
    ent2 = EntitlementService.evaluate_tenant_entitlements(DummyTenant())
    assert eval_calls["count"] == 2
    assert hw_calls["count"] == 1
    assert ent2.plan_name == "clinic"

    # Installing a new license invalidates the status cache immediately.
    doc_center = sign_license_document(
        private_key=priv,
        request_code=code,
        customer="Center",
        tier="center",
        license_type="perpetual",
    )
    LocalLicensePolicy.install_license_bytes(
        json.dumps(doc_center).encode("utf-8"),
        provider=hw,
    )
    ent3 = EntitlementService.evaluate_tenant_entitlements(DummyTenant())
    assert ent3.plan_name == "center"


def test_windows_hardware_provider_caches_powershell_calls(monkeypatch):
    import platform
    from backend.local.licensing.hardware import (
        WindowsHardwareFingerprintProvider,
        clear_hardware_fingerprint_cache,
    )

    clear_hardware_fingerprint_cache()
    counts = {"guid": 0, "smbios": 0, "disk": 0}

    def fake_guid(self):
        counts["guid"] += 1
        return "WIN-GUID-1"

    def fake_smbios(self):
        counts["smbios"] += 1
        return "WIN-SMBIOS-1"

    def fake_disk(self):
        counts["disk"] += 1
        return "WIN-DISK-1"

    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(WindowsHardwareFingerprintProvider, "_read_machine_guid", fake_guid)
    monkeypatch.setattr(WindowsHardwareFingerprintProvider, "_read_smbios_uuid", fake_smbios)
    monkeypatch.setattr(WindowsHardwareFingerprintProvider, "_read_system_disk_serial", fake_disk)

    try:
        provider = WindowsHardwareFingerprintProvider()
        c1 = provider.collect()
        c2 = provider.collect()
        c3 = provider.collect()
        assert c1 == c2 == c3
        assert counts == {"guid": 1, "smbios": 1, "disk": 1}

        clear_hardware_fingerprint_cache()
        c4 = provider.collect()
        assert c4 == c1
        assert counts == {"guid": 2, "smbios": 2, "disk": 2}
    finally:
        clear_hardware_fingerprint_cache()


def test_support_whatsapp_url_defaults_to_official_number(monkeypatch):
    from backend.local.routers.license import _support_whatsapp_url

    monkeypatch.delenv("SUPPORT_WHATSAPP", raising=False)
    default_url = _support_whatsapp_url("DNTX1-TEST")
    assert default_url.startswith("https://wa.me/201010285288?text=")
    assert "DNTX1-TEST" in default_url

    monkeypatch.setenv("SUPPORT_WHATSAPP", "+201999999999")
    override_url = _support_whatsapp_url("DNTX1-TEST")
    assert override_url.startswith("https://wa.me/201999999999?text=")
