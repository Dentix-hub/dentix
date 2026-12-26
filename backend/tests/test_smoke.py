"""Core deterministic smoke tests for Dentix money and target-guard contracts (PR-01)."""

from decimal import Decimal

import pytest

from backend.core.money import parse_exact_egp_money
from backend.core.target_guard import UnsafeTargetError, validate_database_target


def test_smoke_exact_egp_money_contract():
    assert parse_exact_egp_money("100.00") == Decimal("100.00")
    assert parse_exact_egp_money("١٢٥٫٥٠") == Decimal("125.50")
    with pytest.raises(ValueError):
        parse_exact_egp_money("0.00")


def test_smoke_target_guard_rejects_hosted_domains():
    with pytest.raises(UnsafeTargetError):
        validate_database_target("postgresql://user:pass@db.dentixs.app:5432/dentix_test")
    sanitized = validate_database_target("postgresql://user:pass@localhost:5432/dentix_test")
    assert "pass" not in sanitized
