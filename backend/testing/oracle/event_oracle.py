"""Independent Decimal event, accounting, and commission oracle (PR-02).

STRICT ISOLATION: uses Python stdlib only and imports ZERO application modules
(no ``backend.models``, ``backend.services``, ``backend.crud``, ``backend.routers``,
``backend.database``, SQLAlchemy, or FastAPI).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any

from .decimal_math import add_money, round_money, sum_money, to_decimal


class IntentOutcome(str, Enum):
    APPLIED = "applied"
    REPLAYED = "replayed"
    REJECTED_UNAUTHORIZED = "rejected_unauthorized"
    REJECTED_CONFLICT = "rejected_conflict"
    REJECTED_VALIDATION = "rejected_validation"


@dataclass(frozen=True)
class IntentKey:
    tenant_id: int
    actor_id: int
    operation: str
    target_id: int
    idempotency_key: str


@dataclass(frozen=True)
class IntentRecord:
    key: IntentKey
    payload_hash: str
    result_ref: str
    outcome: IntentOutcome


@dataclass
class PaymentRecord:
    payment_id: str
    patient_id: int
    amount: Decimal
    is_voided: bool = False
    void_amount: Decimal = Decimal("0.00")


@dataclass
class TreatmentRecord:
    treatment_id: str
    patient_id: int
    doctor_id: int
    gross: Decimal
    discount: Decimal
    lab_cost: Decimal = Decimal("0.00")
    material_cost: Decimal = Decimal("0.00")
    completed_date: date | None = None
    allocated_net: Decimal = Decimal("0.00")
    rate: Decimal = Decimal("0.00")
    earned_posted: Decimal = Decimal("0.00")
    slices: list[dict[str, Any]] = field(default_factory=list)


def _canonicalize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return f"{round_money(value):.2f}"
    if isinstance(value, dict):
        return {str(k): _canonicalize_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_canonicalize_value(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash over canonicalized JSON payload."""
    canonical = json.dumps(
        _canonicalize_value(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def find_first_divergence(
    oracle_timeline: list[dict[str, Any]],
    observed_timeline: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return the first differing event with prior, expected, and persisted state."""
    limit = max(len(oracle_timeline), len(observed_timeline))
    prior_state: Any = None
    for idx in range(limit):
        expected = oracle_timeline[idx] if idx < len(oracle_timeline) else None
        actual = observed_timeline[idx] if idx < len(observed_timeline) else None
        if expected != actual:
            return {
                "event_index": idx,
                "event_id": (expected or actual or {}).get("event_id"),
                "prior_state": prior_state,
                "request_outcome": (actual or {}).get("outcome"),
                "expected_state": expected,
                "persisted_state": actual,
            }
        prior_state = expected
    return None


class IndependentEventOracle:
    """Standalone accounting and idempotency oracle for Tier A/B verification."""

    def __init__(self) -> None:
        self.intents: dict[IntentKey, IntentRecord] = {}
        self.state_change_count: int = 0
        self.payments: dict[str, PaymentRecord] = {}
        self.treatments: dict[str, TreatmentRecord] = {}
        self.opening_balances: dict[int, Decimal] = {}
        self.charges: dict[int, list[Decimal]] = {}
        self.discounts: dict[int, list[Decimal]] = {}
        self.patient_payments: dict[int, list[Decimal]] = {}
        self.refunds: dict[int, list[Decimal]] = {}
        self.transfers_out: dict[int, list[Decimal]] = {}
        self.transfers_in: dict[int, list[Decimal]] = {}
        self.paid_expenses: Decimal = Decimal("0.00")
        self.non_stock_operating_expenses: Decimal = Decimal("0.00")
        self.paid_stock_purchases: Decimal = Decimal("0.00")
        self.consumed_inventory_cost: Decimal = Decimal("0.00")
        self.incurred_lab_costs: Decimal = Decimal("0.00")
        self.paid_lab_payments: Decimal = Decimal("0.00")
        self.earned_compensation: Decimal = Decimal("0.00")
        self.paid_payroll: Decimal = Decimal("0.00")
        self.exceptions_for_review: list[dict[str, Any]] = []
        self._seq: int = 0

    def _next_ref(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def execute_financial_intent(
        self,
        *,
        tenant_id: int,
        actor_id: int,
        operation: str,
        target_id: int,
        idempotency_key: str,
        payload: dict[str, Any],
        authorized: bool = True,
        validation_ok: bool = True,
    ) -> tuple[IntentOutcome, str | None]:
        """Process one idempotent financial intent with fresh authorization check."""
        key = IntentKey(
            tenant_id=tenant_id,
            actor_id=actor_id,
            operation=operation,
            target_id=target_id,
            idempotency_key=idempotency_key,
        )
        # Always authorize afresh — including on replay.
        if not authorized:
            return (IntentOutcome.REJECTED_UNAUTHORIZED, None)

        payload_hash = canonical_payload_hash(payload)
        existing = self.intents.get(key)
        if existing is not None:
            if existing.payload_hash != payload_hash:
                return (IntentOutcome.REJECTED_CONFLICT, None)
            return (IntentOutcome.REPLAYED, existing.result_ref)

        if not validation_ok:
            return (IntentOutcome.REJECTED_VALIDATION, None)

        result_ref = self._next_ref(operation.upper())
        self.intents[key] = IntentRecord(
            key=key,
            payload_hash=payload_hash,
            result_ref=result_ref,
            outcome=IntentOutcome.APPLIED,
        )
        self.state_change_count += 1
        if operation == "payment":
            self.record_payment(
                payment_id=result_ref,
                patient_id=target_id,
                amount=payload["amount"],
            )
        return (IntentOutcome.APPLIED, result_ref)

    def record_charge(self, patient_id: int, gross: Decimal | int | str, discount: Decimal | int | str = "0.00") -> None:
        g = round_money(gross)
        d = round_money(discount)
        if g < 0 or d < 0 or d > g:
            raise ValueError("Invalid charge/discount bounds.")
        self.charges.setdefault(patient_id, []).append(g)
        if d > 0:
            self.discounts.setdefault(patient_id, []).append(d)

    def record_payment(self, *, payment_id: str, patient_id: int, amount: Decimal | int | str) -> PaymentRecord:
        amt = round_money(amount)
        if amt <= 0:
            raise ValueError("Payment amount must be positive.")
        rec = PaymentRecord(payment_id=payment_id, patient_id=patient_id, amount=amt)
        self.payments[payment_id] = rec
        self.patient_payments.setdefault(patient_id, []).append(amt)
        return rec

    def void_payment(self, *, payment_id: str) -> PaymentRecord:
        rec = self.payments[payment_id]
        if rec.is_voided:
            return rec
        rec.is_voided = True
        rec.void_amount = rec.amount
        self.patient_payments.setdefault(rec.patient_id, []).append(-rec.amount)
        return rec

    def record_adjustment(
        self,
        *,
        adjustment_type: str,
        patient_id: int,
        amount: Decimal | int | str,
        counterparty_patient_id: int | None = None,
    ) -> None:
        amt = round_money(amount)
        if amt <= 0:
            raise ValueError("Adjustment amount must be positive.")
        if adjustment_type == "general_discount":
            self.discounts.setdefault(patient_id, []).append(amt)
        elif adjustment_type == "refund":
            self.refunds.setdefault(patient_id, []).append(amt)
        elif adjustment_type == "transfer":
            if counterparty_patient_id is None or counterparty_patient_id == patient_id:
                raise ValueError("Transfer requires a distinct counterparty patient.")
            self.transfers_out.setdefault(patient_id, []).append(amt)
            self.transfers_in.setdefault(counterparty_patient_id, []).append(amt)
        else:
            raise ValueError(f"Unsupported adjustment_type: {adjustment_type}")

    def record_expense(self, amount: Decimal | int | str, *, paid: bool = True, operating: bool = True) -> None:
        amt = round_money(amount)
        if paid:
            self.paid_expenses = add_money(self.paid_expenses, amt)
        if operating:
            self.non_stock_operating_expenses = add_money(self.non_stock_operating_expenses, amt)

    def record_lab_cost(self, amount: Decimal | int | str) -> None:
        self.incurred_lab_costs = add_money(self.incurred_lab_costs, round_money(amount))

    def record_lab_payment(self, amount: Decimal | int | str) -> None:
        self.paid_lab_payments = add_money(self.paid_lab_payments, round_money(amount))

    def record_inventory_purchase(self, amount: Decimal | int | str, *, paid: bool = True) -> None:
        if paid:
            self.paid_stock_purchases = add_money(self.paid_stock_purchases, round_money(amount))

    def record_inventory_consumption(self, amount: Decimal | int | str) -> None:
        self.consumed_inventory_cost = add_money(self.consumed_inventory_cost, round_money(amount))

    def record_payroll_payout(self, amount: Decimal | int | str) -> None:
        self.paid_payroll = add_money(self.paid_payroll, round_money(amount))

    def patient_closing_position(self, patient_id: int) -> Decimal:
        """opening + charges - discounts - net_payments + refunds + transfer_out - transfer_in."""
        opening = round_money(self.opening_balances.get(patient_id, Decimal("0.00")))
        charges = sum_money(self.charges.get(patient_id, ()))
        discounts = sum_money(self.discounts.get(patient_id, ()))
        net_payments = sum_money(self.patient_payments.get(patient_id, ()))
        refunds = sum_money(self.refunds.get(patient_id, ()))
        t_out = sum_money(self.transfers_out.get(patient_id, ()))
        t_in = sum_money(self.transfers_in.get(patient_id, ()))
        return round_money(opening + charges - discounts - net_payments + refunds + t_out - t_in)

    def receivables_and_liabilities(self) -> dict[str, Decimal]:
        all_ids = (
            set(self.opening_balances)
            | set(self.charges)
            | set(self.discounts)
            | set(self.patient_payments)
            | set(self.refunds)
            | set(self.transfers_out)
            | set(self.transfers_in)
        )
        receivables = Decimal("0.00")
        liabilities = Decimal("0.00")
        for pid in all_ids:
            pos = self.patient_closing_position(pid)
            if pos > 0:
                receivables += pos
            elif pos < 0:
                liabilities += -pos
        receivables = round_money(receivables)
        liabilities = round_money(liabilities)
        return {
            "gross_receivables": receivables,
            "patient_credit_liabilities": liabilities,
            "net_position": round_money(receivables - liabilities),
        }

    def external_cash_collections_net(self) -> Decimal:
        gross_collected = sum_money(p for plist in self.patient_payments.values() for p in plist)
        total_refunds = sum_money(r for rlist in self.refunds.values() for r in rlist)
        return round_money(gross_collected - total_refunds)

    def cash_movement(self) -> Decimal:
        """External cash net of refunds less paid expenses, paid stock, lab payments, and payroll."""
        return round_money(
            self.external_cash_collections_net()
            - self.paid_expenses
            - self.paid_stock_purchases
            - self.paid_lab_payments
            - self.paid_payroll
        )

    def accrual_margin(self) -> Decimal:
        """Net production less incurred lab, earned comp, non-stock opex, and consumed inventory."""
        gross_charges = sum_money(c for clist in self.charges.values() for c in clist)
        total_discounts = sum_money(d for dlist in self.discounts.values() for d in dlist)
        net_production = round_money(gross_charges - total_discounts)
        return round_money(
            net_production
            - self.incurred_lab_costs
            - self.earned_compensation
            - self.non_stock_operating_expenses
            - self.consumed_inventory_cost
        )

    def compute_model_entitlement(
        self,
        *,
        model: str,
        gross: Decimal | int | str,
        discount: Decimal | int | str,
        lab_cost: Decimal | int | str,
        material_cost: Decimal | int | str,
        rate: Decimal | int | str,
        allocation_events: list[dict[str, Any]],
        doctor_departed_on: date | None = None,
        post_departure_policy_ref: str | None = None,
        active_days: int | None = None,
        calendar_days: int | None = None,
        monthly_base: Decimal | int | str = "0.00",
    ) -> dict[str, Any]:
        """Compute doctor entitlements implementing Eslam's 3 approved commission rules.

        Models:
        - ``net_production`` (model 1, bound to completion)
        - ``net_less_lab`` (model 2, bound to completion)
        - ``earned_allocations`` (model 3, bound to allocation date)
        - ``earned_less_lab`` (model 4, cost-first recovery, bound to allocation date)
        - ``earned_less_lab_and_materials`` (model 5, cost-first recovery, bound to allocation date)
        - ``fixed_salary`` (model 6, prorated active_days / calendar_days * monthly_base)
        """
        g = round_money(gross)
        disc = round_money(discount)
        net = round_money(g - disc)
        lab = round_money(lab_cost)
        mat = round_money(material_cost)
        r = to_decimal(rate)

        if model == "fixed_salary":
            if active_days is None or calendar_days is None or calendar_days <= 0:
                raise ValueError("active_days and positive calendar_days are required for fixed_salary.")
            ent = round_money(to_decimal(monthly_base) * Decimal(active_days) / Decimal(calendar_days))
            return {"postings": [{"delta": ent, "policy_ref": "fixed_salary"}], "total": ent, "held": []}

        if model in {"net_production", "net_less_lab"}:
            base = net if model == "net_production" else max(Decimal("0.00"), round_money(net - lab))
            ent = round_money(base * r)
            return {"postings": [{"delta": ent, "basis": "completion", "rate": r}], "total": ent, "held": []}

        if model not in {"earned_allocations", "earned_less_lab", "earned_less_lab_and_materials"}:
            raise ValueError(f"Unknown commission model: {model}")

        cost_deduction = (
            Decimal("0.00")
            if model == "earned_allocations"
            else lab
            if model == "earned_less_lab"
            else add_money(lab, mat)
        )

        cumulative_net_alloc = Decimal("0.00")
        cumulative_earned_total = Decimal("0.00")
        postings: list[dict[str, Any]] = []
        held: list[dict[str, Any]] = []

        # Rule 1 (cost-first recovery) + Rule 2 (allocation date rate/policy) + Rule 3 (post-departure)
        for ev in allocation_events:
            ev_date: date = ev["date"]
            ev_amount = round_money(ev["amount"])
            ev_rate = to_decimal(ev.get("rate", r))
            ev_policy_ref = ev.get("policy_ref", f"{model}:{ev_date.isoformat()}")

            if doctor_departed_on and ev_date > doctor_departed_on and not post_departure_policy_ref:
                held_entry = {
                    "date": ev_date.isoformat(),
                    "amount": ev_amount,
                    "reason": "missing_post_departure_settlement_policy",
                }
                held.append(held_entry)
                self.exceptions_for_review.append(held_entry)
                continue

            prior_base = max(Decimal("0.00"), round_money(cumulative_net_alloc - cost_deduction))
            cumulative_net_alloc = round_money(cumulative_net_alloc + ev_amount)
            new_base = max(Decimal("0.00"), round_money(cumulative_net_alloc - cost_deduction))

            if len({to_decimal(e.get("rate", r)) for e in allocation_events}) == 1:
                # Constant-rate cumulative rounding prevents drift (e.g. 3 x 0.01 @ 30% -> 0.01 total).
                target_cum = round_money(new_base * ev_rate)
                delta = round_money(target_cum - cumulative_earned_total)
                cumulative_earned_total = target_cum
            else:
                # Changing rates preserve per-slice rate & policy reference.
                delta_base = round_money(new_base - prior_base)
                delta = round_money(delta_base * ev_rate)
                cumulative_earned_total = round_money(cumulative_earned_total + delta)

            postings.append(
                {
                    "date": ev_date.isoformat(),
                    "delta": delta,
                    "base_after": new_base,
                    "rate": ev_rate,
                    "policy_ref": post_departure_policy_ref if (doctor_departed_on and ev_date > doctor_departed_on) else ev_policy_ref,
                }
            )

        return {
            "postings": postings,
            "total": round_money(cumulative_earned_total),
            "held": held,
        }
