"""Focused unit tests for Task T-072 real annual acceptance harness helpers."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from backend.testing.oracle.event_oracle import IndependentEventOracle
from backend.testing.simulation.t072_real_annual_harness import (
    T072_CLINIC_SPECS,
    T072_YEAR,
    _clinic_noon_utc_naive,
    parse_export_csv,
)


def test_t072_clinic_specs_match_pr23_25_checkpoint_distribution() -> None:
    assert len(T072_CLINIC_SPECS) == 3
    by_tz = {tz: months for _, tz, months in T072_CLINIC_SPECS}
    assert by_tz == {
        "Africa/Cairo": (1, 2, 3, 4, 6, 8, 10, 11, 12),
        "Asia/Riyadh": (1, 2, 4, 6, 8, 9, 11, 12),
        "Europe/London": (1, 3, 5, 7, 9, 10, 11, 12),
    }
    pairs = [
        (name, month)
        for name, _, months in T072_CLINIC_SPECS
        for month in months
    ]
    assert len(pairs) == 25
    assert len(set(pairs)) == 25


def test_t072_clinic_noon_utc_naive_2026_dst_boundaries() -> None:
    start = date(T072_YEAR, 1, 1)
    assert (date(T072_YEAR, 12, 31) - start).days + 1 == 365

    # Cairo 2026 DST: spring forward last Friday of April (2026-04-24), fall back last Thursday of Oct (2026-10-29).
    assert _clinic_noon_utc_naive(date(2026, 4, 23), "Africa/Cairo").hour == 10  # EET UTC+2
    assert _clinic_noon_utc_naive(date(2026, 4, 24), "Africa/Cairo").hour == 9   # EEST UTC+3
    assert _clinic_noon_utc_naive(date(2026, 10, 29), "Africa/Cairo").hour == 9  # noon is still EEST UTC+3
    assert _clinic_noon_utc_naive(date(2026, 10, 30), "Africa/Cairo").hour == 10 # EET UTC+2

    # London 2026 DST: spring forward 2026-03-29, fall back 2026-10-25.
    assert _clinic_noon_utc_naive(date(2026, 3, 28), "Europe/London").hour == 12  # GMT UTC+0
    assert _clinic_noon_utc_naive(date(2026, 3, 29), "Europe/London").hour == 11  # BST UTC+1
    assert _clinic_noon_utc_naive(date(2026, 10, 24), "Europe/London").hour == 11 # BST UTC+1
    assert _clinic_noon_utc_naive(date(2026, 10, 25), "Europe/London").hour == 12 # GMT UTC+0

    # Riyadh has no DST (constant AST UTC+3).
    for offset in range(365):
        d = start + timedelta(days=offset)
        assert _clinic_noon_utc_naive(d, "Asia/Riyadh").hour == 9


def test_t072_parse_export_csv_with_bom_and_metadata() -> None:
    raw = (
        "\ufeffPeriod,2026-01-01 → 2026-12-31\r\n"
        "Timezone,Africa/Cairo\r\n"
        "\r\n"
        "Metric,Value\r\n"
        "Net invoiced,1000.50\r\n"
        "Collected,850.25\r\n"
    ).encode("utf-8")
    metadata, rows = parse_export_csv(raw)
    assert metadata == {
        "Period": "2026-01-01 → 2026-12-31",
        "Timezone": "Africa/Cairo",
    }
    assert rows == [
        {"Metric": "Net invoiced", "Value": "1000.50"},
        {"Metric": "Collected", "Value": "850.25"},
    ]


def test_t072_hand_worked_oracle_decimal_with_advance_credit_and_void() -> None:
    """Hand-worked Decimal arithmetic:
    - P1: charge 200.00 - 20.00 = 180.00; payment 150.00; voided payment 99.00;
          refund 25.00; transfer_out 15.00 to P2 -> net_paid = 110.00, pos = +70.00
    - P2: transfer_in 15.00 -> net_paid = 15.00, pos = -15.00 (credit 15.00)
    - P4: advance payment 350.00 -> pos = -350.00 (credit 350.00)
    - Gross receivables = 70.00; credit liabilities = 365.00; net position = -295.00
    - External cash net = 150.00 + 350.00 - 25.00 = 475.00 (void & transfer excluded)
    - Expense 80.00, lab cost 120.00, lab payment 120.00 -> cash movement = 275.00
    - Then P4 charge 100.00 -> P4 pos = -250.00, credit liabilities = 265.00, net pos = -195.00
    """
    ora = IndependentEventOracle()
    ora.record_charge(1, Decimal("200.00"), Decimal("20.00"))
    ora.record_payment(payment_id="p1", patient_id=1, amount=Decimal("150.00"))
    ora.record_payment(payment_id="p_void", patient_id=1, amount=Decimal("99.00"))
    ora.void_payment(payment_id="p_void")
    ora.record_adjustment(adjustment_type="refund", patient_id=1, amount=Decimal("25.00"))
    ora.record_adjustment(
        adjustment_type="transfer",
        patient_id=1,
        counterparty_patient_id=2,
        amount=Decimal("15.00"),
    )
    ora.record_payment(payment_id="p4_adv", patient_id=4, amount=Decimal("350.00"))
    ora.record_expense(Decimal("80.00"))
    ora.record_lab_cost(Decimal("120.00"))
    ora.record_lab_payment(Decimal("120.00"))

    assert ora.receivables_and_liabilities() == {
        "gross_receivables": Decimal("70.00"),
        "patient_credit_liabilities": Decimal("365.00"),
        "net_position": Decimal("-295.00"),
    }
    assert ora.external_cash_collections_net() == Decimal("475.00")
    assert ora.cash_movement() == Decimal("275.00")

    ora.record_charge(4, Decimal("100.00"), Decimal("0.00"))
    assert ora.receivables_and_liabilities() == {
        "gross_receivables": Decimal("70.00"),
        "patient_credit_liabilities": Decimal("265.00"),
        "net_position": Decimal("-195.00"),
    }
