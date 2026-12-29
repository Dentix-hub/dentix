"""PR-02 tests for the independent Decimal oracle, test clock, and fixtures (T-005, T-006)."""

from __future__ import annotations

import ast
import json
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from backend.core.disposable_target_guard import assert_no_pii_in_payload
from backend.testing.clock import TestClock
from backend.testing.fixtures.response_fixtures import (
    appointment_fixture,
    conflict_409_envelope_fixture,
    cursor_page_envelope_fixture,
    patient_detail_fixture,
    payment_receipt_fixture,
    upgrade_426_envelope_fixture,
)
from backend.testing.oracle.decimal_math import (
    add_money,
    normalize_zero,
    round_money,
    split_exact,
    sum_money,
    to_decimal,
)
from backend.testing.oracle.event_oracle import (
    IndependentEventOracle,
    IntentOutcome,
    find_first_divergence,
)

ORACLE_DIR = Path(__file__).resolve().parents[1] / "testing" / "oracle"
FORBIDDEN_IMPORT_PREFIXES = (
    "backend.models",
    "backend.services",
    "backend.crud",
    "backend.routers",
    "backend.database",
    "sqlalchemy",
    "fastapi",
)


def test_oracle_imports_no_application_models_or_services():
    py_files = sorted(ORACLE_DIR.glob("*.py"))
    assert len(py_files) >= 2
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in FORBIDDEN_IMPORT_PREFIXES:
                        assert not alias.name.startswith(forbidden), f"{path.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                for forbidden in FORBIDDEN_IMPORT_PREFIXES:
                    assert not node.module.startswith(forbidden), f"{path.name} imports {node.module}"


def test_t005_intent_reject_retry_duplicate_conflict_and_second_intent():
    oracle = IndependentEventOracle()

    # 1. Reject (validation failure) -> 0 state changes.
    out, ref = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-reject", payload={"amount": Decimal("100.00")},
        validation_ok=False,
    )
    assert out == IntentOutcome.REJECTED_VALIDATION and ref is None
    assert oracle.state_change_count == 0

    # 2. Retry (same key now valid) -> 1 state change.
    out, ref1 = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-retry", payload={"amount": Decimal("100.00")},
        validation_ok=False,
    )
    assert out == IntentOutcome.REJECTED_VALIDATION
    out, ref1 = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-retry", payload={"amount": Decimal("100.00")},
        validation_ok=True,
    )
    assert out == IntentOutcome.APPLIED and ref1 is not None
    assert oracle.state_change_count == 1

    # 3. Duplicate replay -> still 1 state change; returns original reference.
    out, ref_dup = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-retry", payload={"amount": Decimal("100.00")},
    )
    assert out == IntentOutcome.REPLAYED and ref_dup == ref1
    assert oracle.state_change_count == 1

    # 3b. Replay after revocation must still be rejected (recheck access afresh).
    out, ref_unauth = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-retry", payload={"amount": Decimal("100.00")},
        authorized=False,
    )
    assert out == IntentOutcome.REJECTED_UNAUTHORIZED and ref_unauth is None

    # 3c. Same key with changed payload -> conflict, 0 extra state changes.
    out, ref_conflict = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-retry", payload={"amount": Decimal("250.00")},
    )
    assert out == IntentOutcome.REJECTED_CONFLICT and ref_conflict is None
    assert oracle.state_change_count == 1

    # 4. Legitimate second intent with distinct key -> 2 state changes.
    out, ref2 = oracle.execute_financial_intent(
        tenant_id=1, actor_id=10, operation="payment", target_id=200,
        idempotency_key="k-second", payload={"amount": Decimal("100.00")},
    )
    assert out == IntentOutcome.APPLIED and ref2 != ref1
    assert oracle.state_change_count == 2


def test_t006_exact_decimal_arithmetic_and_signed_zero():
    assert add_money("0.10", "0.20") == Decimal("0.30")
    assert sum_money(["0.01"] * 1000) == Decimal("10.00")
    for z in (round_money(Decimal("-0.00")), round_money(Decimal("-0.001")), normalize_zero(Decimal("0.00") * Decimal("-1"))):
        assert z == Decimal("0.00")
        assert str(z) == "0.00"
        assert z.is_signed() is False
    assert split_exact("10000.00", 3) == [Decimal("3333.33"), Decimal("3333.33"), Decimal("3333.34")]
    with pytest.raises(TypeError):
        to_decimal(0.1)


def test_oracle_eslam_three_approved_commission_rules():
    oracle = IndependentEventOracle()
    # Rule 1: Cost-first recovery for models 4 & 5.
    events = [
        {"date": date(2025, 1, 10), "amount": "6000.00"},
        {"date": date(2025, 2, 10), "amount": "3000.00"},
    ]
    m1 = oracle.compute_model_entitlement(model="net_production", gross="10000", discount="1000", lab_cost="1500", material_cost="500", rate="0.30", allocation_events=events)
    m2 = oracle.compute_model_entitlement(model="net_less_lab", gross="10000", discount="1000", lab_cost="1500", material_cost="500", rate="0.30", allocation_events=events)
    m3 = oracle.compute_model_entitlement(model="earned_allocations", gross="10000", discount="1000", lab_cost="1500", material_cost="500", rate="0.30", allocation_events=events)
    m4 = oracle.compute_model_entitlement(model="earned_less_lab", gross="10000", discount="1000", lab_cost="1500", material_cost="500", rate="0.30", allocation_events=events)
    m5 = oracle.compute_model_entitlement(model="earned_less_lab_and_materials", gross="10000", discount="1000", lab_cost="1500", material_cost="500", rate="0.30", allocation_events=events)
    assert m1["total"] == Decimal("2700.00")
    assert m2["total"] == Decimal("2250.00")
    assert [p["delta"] for p in m3["postings"]] == [Decimal("1800.00"), Decimal("900.00")]
    assert [p["delta"] for p in m4["postings"]] == [Decimal("1350.00"), Decimal("900.00")]
    assert [p["delta"] for p in m5["postings"]] == [Decimal("1200.00"), Decimal("900.00")]
    assert m5["total"] == Decimal("2100.00")

    # Zero clawback on unearned refund: cost 1500, collect 1000, refund 500.
    refund_case = oracle.compute_model_entitlement(
        model="earned_less_lab", gross="2000", discount="0", lab_cost="1500", material_cost="0", rate="0.30",
        allocation_events=[
            {"date": date(2025, 1, 5), "amount": "1000.00"},
            {"date": date(2025, 1, 12), "amount": "-500.00"},
        ],
    )
    assert [p["delta"] for p in refund_case["postings"]] == [Decimal("0.00"), Decimal("0.00")]

    # Cumulative rounding on 3 x 0.01 at 30% -> 0.01 total (no drift).
    tiny = oracle.compute_model_entitlement(
        model="earned_allocations", gross="0.03", discount="0", lab_cost="0", material_cost="0", rate="0.30",
        allocation_events=[
            {"date": date(2025, 1, 1), "amount": "0.01"},
            {"date": date(2025, 1, 2), "amount": "0.01"},
            {"date": date(2025, 1, 3), "amount": "0.01"},
        ],
    )
    assert tiny["total"] == Decimal("0.01")
    expected_cumulative = (
        sum((Decimal("0.01") for _ in range(3)), Decimal("0.00")) * Decimal("0.30")
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert expected_cumulative == Decimal("0.01")
    assert tiny["total"] == expected_cumulative
    independent_per_line = sum(
        (
            (Decimal("0.01") * Decimal("0.30")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            for _ in range(3)
        ),
        Decimal("0.00"),
    )
    assert independent_per_line == Decimal("0.00")
    assert independent_per_line != expected_cumulative
    assert independent_per_line != tiny["total"]

    # Rule 3: Post-departure without policy holds for review; with policy preserves earned right.
    held_case = oracle.compute_model_entitlement(
        model="earned_allocations", gross="1000", discount="0", lab_cost="0", material_cost="0", rate="0.30",
        allocation_events=[{"date": date(2025, 3, 1), "amount": "1000.00"}],
        doctor_departed_on=date(2025, 2, 1),
    )
    assert held_case["total"] == Decimal("0.00")
    assert len(held_case["held"]) == 1

    settled_case = oracle.compute_model_entitlement(
        model="earned_allocations", gross="1000", discount="0", lab_cost="0", material_cost="0", rate="0.30",
        allocation_events=[{"date": date(2025, 3, 1), "amount": "1000.00"}],
        doctor_departed_on=date(2025, 2, 1),
        post_departure_policy_ref="settlement-policy-v1",
    )
    assert settled_case["total"] == Decimal("300.00")
    assert settled_case["postings"][0]["policy_ref"] == "settlement-policy-v1"


def test_oracle_accounting_positions_and_first_divergence():
    oracle = IndependentEventOracle()
    oracle.record_charge(1, "1000.00")
    oracle.record_charge(2, "0.00")
    oracle.record_payment(payment_id="P2", patient_id=2, amount="400.00")
    oracle.record_charge(3, "600.00")
    rl = oracle.receivables_and_liabilities()
    assert rl == {
        "gross_receivables": Decimal("1600.00"),
        "patient_credit_liabilities": Decimal("400.00"),
        "net_position": Decimal("1200.00"),
    }
    div = find_first_divergence(
        [{"event_id": "e1", "bal": "100.00"}, {"event_id": "e2", "bal": "50.00"}],
        [{"event_id": "e1", "bal": "100.00"}, {"event_id": "e2", "bal": "60.00", "outcome": "ok"}],
    )
    assert div is not None and div["event_index"] == 1 and div["event_id"] == "e2"


def test_clock_dst_detection_and_env_guard(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    clock = TestClock(datetime(2025, 4, 24, 22, 0, tzinfo=timezone.utc))
    with pytest.raises(RuntimeError, match="non-test"):
        clock.activate()

    monkeypatch.setenv("ENVIRONMENT", "test")
    clock.activate()
    clock.advance(timedelta(hours=1))
    assert clock.now_utc() == datetime(2025, 4, 24, 23, 0, tzinfo=timezone.utc)
    assert TestClock.is_dst_gap(datetime(2025, 4, 25, 0, 30), "Africa/Cairo") is True
    assert TestClock.is_ambiguous_fold(datetime(2025, 10, 30, 23, 30), "Africa/Cairo") is True


def test_response_fixtures_are_synthetic_and_pii_free():
    bundle = {
        "patient": patient_detail_fixture(),
        "payment": payment_receipt_fixture(),
        "appointment": appointment_fixture(),
        "page": cursor_page_envelope_fixture(items=[{"id": 5}, {"id": 4}], has_more=True, next_cursor="c-4"),
        "conflict": conflict_409_envelope_fixture(),
        "upgrade": upgrade_426_envelope_fixture(),
    }
    assert_no_pii_in_payload(json.dumps(bundle))
    assert bundle["conflict"]["status_code"] == 409
    assert bundle["upgrade"]["status_code"] == 426
