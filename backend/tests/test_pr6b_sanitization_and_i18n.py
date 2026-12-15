"""PR-6B regressions: sanitized identifiers, bilingual copy, unified contacts."""

from pathlib import Path

from backend.services.invoice_service import build_invoice_number

REPO_ROOT = Path(__file__).resolve().parents[2]


def _source(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def test_invoice_number_never_contains_tenant_id():
    number = build_invoice_number(42, 7)
    assert number == "INV-7"
    assert "42" not in number


def test_backup_filenames_use_clinic_fallback_not_tenant_id():
    source = _source("backend/routers/settings.py")
    assert "tenant_{tenant_id}" not in source
    assert 'or "clinic"' in source


def test_onboarding_steps_expose_bilingual_copy():
    source = _source("backend/services/onboarding_service.py")
    assert 'step["title_en"]' in source
    assert 'step["description_en"]' in source
    assert 'section["title_en"]' in source
    assert 'sub_step["title_en"]' in source


def test_default_support_contacts_are_unified():
    source = _source("backend/main.py")
    assert "support@dentixs.app" in source
    assert "201010285288" in source
    assert "support@dentix.com" not in source
    assert "201201301415" not in source
