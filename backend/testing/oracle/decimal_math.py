"""Exact Decimal math helpers for the independent oracle (stdlib only)."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MONEY_Q = Decimal("0.01")
QTY_Q = Decimal("0.0001")
COST_Q = Decimal("0.000001")
_ZERO_MONEY = Decimal("0.00")


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert exact numeric inputs to a finite Decimal; reject bool and binary float."""
    if isinstance(value, bool):
        raise TypeError("Boolean values are not valid monetary/numeric inputs.")
    if isinstance(value, float):
        raise TypeError("Raw binary float inputs are rejected to prevent precision drift.")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, str)):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal value: {value!r}") from exc
    else:
        raise TypeError(f"Unsupported numeric type: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"Non-finite decimal value is not allowed: {value!r}")
    return result


def normalize_zero(value: Decimal) -> Decimal:
    """Ensure zero always carries a positive sign bit (no '-0.00')."""
    if value == 0:
        return _ZERO_MONEY.quantize(Decimal(1).scaleb(min(value.as_tuple().exponent, -2)))
    return value


def round_money(value: Decimal | int | str) -> Decimal:
    """Round HALF_UP to 0.01 EGP and normalize signed zero."""
    quantized = to_decimal(value).quantize(MONEY_Q, rounding=ROUND_HALF_UP)
    return _ZERO_MONEY if quantized == 0 else quantized


def round_qty(value: Decimal | int | str) -> Decimal:
    """Round HALF_UP to 4 decimal places for base inventory quantities."""
    quantized = to_decimal(value).quantize(QTY_Q, rounding=ROUND_HALF_UP)
    return Decimal("0.0000") if quantized == 0 else quantized


def round_unit_cost(value: Decimal | int | str) -> Decimal:
    """Round HALF_UP to 6 decimal places for inventory unit cost snapshots."""
    quantized = to_decimal(value).quantize(COST_Q, rounding=ROUND_HALF_UP)
    return Decimal("0.000000") if quantized == 0 else quantized


def add_money(*values: Decimal | int | str) -> Decimal:
    """Sum exact monetary inputs and round to 0.01 EGP with normalized zero."""
    total = Decimal("0")
    for val in values:
        total += to_decimal(val)
    return round_money(total)


def sum_money(values: Iterable[Decimal | int | str]) -> Decimal:
    """Sum an iterable of exact monetary inputs and round to 0.01 EGP."""
    total = Decimal("0")
    for val in values:
        total += to_decimal(val)
    return round_money(total)


def split_exact(total: Decimal | int | str, parts: int) -> list[Decimal]:
    """Split ``total`` into ``parts`` pieces summing exactly to ``total``.

    Deterministic residual lands on the final slice (e.g. 10000 / 3 ->
    [3333.33, 3333.33, 3333.34]).
    """
    if isinstance(parts, bool) or not isinstance(parts, int) or parts <= 0:
        raise ValueError("parts must be a positive integer.")
    amount = round_money(total)
    cents = int((amount / MONEY_Q).to_integral_exact())
    base_cents, remainder = divmod(cents, parts)
    base = (Decimal(base_cents) * MONEY_Q).quantize(MONEY_Q)
    shares = [base for _ in range(parts)]
    if remainder:
        shares[-1] = round_money(shares[-1] + Decimal(remainder) * MONEY_Q)
    return shares
