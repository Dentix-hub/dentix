"""Unit tests for backend.core.disposable_target_guard (PR-00 / T-001)."""

import pytest

from backend.core.disposable_target_guard import (
    assert_no_pii_in_payload,
    validate_disposable_url,
)
from backend.core.target_guard import UnsafeTargetError


def test_validate_disposable_url_accepts_strict_synth_url():
    raw = "postgresql://dentix_synth_owner:synthPass123@127.0.0.1:55432/dentix_synth_abc12345"
    sanitized, info = validate_disposable_url(raw)
    assert "synthPass123" not in sanitized
    assert ":***@" in sanitized
    assert info["host"] == "127.0.0.1"
    assert info["port"] == 55432
    assert info["database"] == "dentix_synth_abc12345"
    assert info["username"] == "dentix_synth_owner"
    assert info["is_unix_socket"] is False


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "sqlite:///dentix_synth_abc12345.db",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/dentix_dev",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/dentix_local",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/dentix_test",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/social_prod",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/contest_db",
        "postgresql://dentix_synth_owner:p@127.0.0.1:55432/postgres",
        "postgresql://dentix_synth_owner:p@127.0.0.1:5432/dentix_synth_abc12345",
        "postgresql://dentix_synth_owner:p@127.0.0.1/dentix_synth_abc12345",
        "postgresql://dentix_synth_owner:p@db.dentixs.app:55432/dentix_synth_abc12345",
        "postgresql://dentix_synth_owner:p@aws-0.pooler.supabase.co:55432/dentix_synth_abc12345",
        "postgresql://dentix_synth_owner:p@10.0.0.5:55432/dentix_synth_abc12345",
        "postgresql://:p@127.0.0.1:55432/dentix_synth_abc12345",
    ],
)
def test_validate_disposable_url_rejects_unsafe_targets(bad_url):
    with pytest.raises(UnsafeTargetError):
        validate_disposable_url(bad_url)


def test_assert_no_pii_in_payload_accepts_clean_aggregates():
    assert_no_pii_in_payload('{"possible_id_file_collision_pairs": 1, "read_only": true}')


@pytest.mark.parametrize(
    "payload,forbidden",
    [
        ('{"leak": "alpha.pii@example.invalid"}', None),
        ('{"leak": "01099887766"}', None),
        ('{"leak": "29501011234567"}', None),
        ('{"leak": "postgresql://user:secret@127.0.0.1:55432/dentix_synth_123456"}', None),
        ('{"password": "abc"}', None),
        ('{"note": "PII_SENTINEL_PATIENT_ALPHA"}', ["PII_SENTINEL_PATIENT_ALPHA"]),
    ],
)
def test_assert_no_pii_in_payload_detects_leaks(payload, forbidden):
    with pytest.raises(ValueError):
        assert_no_pii_in_payload(payload, forbidden_tokens=forbidden)
