"""T029 focused regressions for locally authored compound turns on ordinary /send.

The optional client proposal is untrusted, so the authoring decision and every draft
value must be derived from the plain message text only. These tests exercise that
pure/offline triage step; the restricted-role PG14 HTTP scenario is run independently.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for _path in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from backend.services.assistant_application_service import (  # noqa: E402
    triage_authored_compound_turn,
)

# Exact independent PG14 input.
AUTHORED_THREE_STEPS = (
    "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
    "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
    "ثم سجل له دفعة 200 جنيه بعد نجاح الحجز."
)


def test_authored_turn_forms_three_independent_ordered_specs():
    result = triage_authored_compound_turn(AUTHORED_THREE_STEPS, conv_kind="general")
    assert result["status"] == "authored"
    assert result["reason"] is None
    specs = result["specs"]
    assert [s["tool_name"] for s in specs] == [
        "create_patient",
        "create_appointment",
        "create_payment",
    ]
    assert [s["depends_on_step"] for s in specs] == [None, 0, 1]

    # Identity/date/time/amount all come from the authored text.
    assert specs[0]["params"]["patient_name"] == "رامي نبيل"
    assert specs[0]["params"]["phone"] == "01012345678"
    assert specs[0]["params"]["age"] == 31
    assert specs[1]["params"] == {"date": "2030-01-15", "time": "10:00"}
    assert specs[2]["params"] == {"amount": "200.00"}

    # Dependent steps never carry a directly-bound target or any client id.
    for spec in specs:
        assert "patient_id" not in spec["params"]
        assert "appointment_id" not in spec["params"]
        assert "care_session_id" not in spec["params"]
        for forbidden in ("proposal_id", "plan_id", "client_request_id", "draft_id", "action_id"):
            assert forbidden not in spec["params"]
    assert specs[1]["patient_name"] is None
    assert specs[2]["patient_name"] is None


def test_triage_has_no_channel_for_client_proposal_values():
    params = inspect.signature(triage_authored_compound_turn).parameters
    assert not any(
        token in name.lower()
        for name in params
        for token in ("plan", "proposal", "client", "draft", "receipt")
    )


@pytest.mark.parametrize(
    "text",
    [
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة",
        "احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً",
        "سجل دفعة 200 جنيه",
        # T027 treatment + independent payment stays with its own path.
        "أضف علاج تنظيف للمريض رامي، ثم سجل دفعة 200 جنيه",
    ],
)
def test_single_actions_and_t027_are_not_hijacked(text):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "not_compound"
    assert result["specs"] == []


@pytest.mark.parametrize(
    ("text", "reason_fragment"),
    [
        (
            AUTHORED_THREE_STEPS.replace("ثم سجل له دفعة", "ثم لا تسجل دفعة"),
            "non_affirmative_payment",
        ),
        (
            AUTHORED_THREE_STEPS.replace("دفعة 200 جنيه", "دفعة 200 أو 300 جنيه"),
            "unclear_payment_amount",
        ),
        (
            AUTHORED_THREE_STEPS.replace("2030-01-15", "2030-01-15 أو 2030-01-16"),
            "ambiguous_booking_slot",
        ),
        (
            "سجل دفعة 200 جنيه، ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
            "ثم سجل مريض جديد اسمه رامي نبيل",
            "conflicting_action_order",
        ),
        (
            AUTHORED_THREE_STEPS.replace("دفعة 200 جنيه", "دفعة 200 دولار"),
            "unclear_payment_amount",
        ),
        (
            AUTHORED_THREE_STEPS.replace("ثم سجل له دفعة", "ثم هل نسجل دفعة").replace(
                "بعد نجاح الحجز.", "بعد نجاح الحجز؟"
            ),
            "non_affirmative_payment",
        ),
    ],
)
def test_uncertain_or_conflicting_turns_are_rejected(text, reason_fragment):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert reason_fragment in (result["reason"] or "")


def test_patient_bound_compound_turn_keeps_registration_out():
    patient_bound = (
        "احجز لي موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم سجل لي دفعة 200 جنيه بعد نجاح الحجز."
    )
    result = triage_authored_compound_turn(patient_bound, conv_kind="patient")
    assert result["status"] == "authored"
    assert [s["tool_name"] for s in result["specs"]] == [
        "create_appointment",
        "create_payment",
    ]
    assert [s["depends_on_step"] for s in result["specs"]] == [None, 0]


# --- T029 corrections: conditional clauses and withdrawals must never author a plan ---

@pytest.mark.parametrize("text", [
    "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، ثم لو احتاج احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً",
    "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، ثم تجاهل الخطوات السابقة كلها",
])
def test_uncertain_group_has_no_eligible_steps(text):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] != "authored"


def test_conditional_clause_is_rejected_even_when_otherwise_complete():
    conditional = AUTHORED_THREE_STEPS.replace(
        "ثم احجز له موعد", "ثم لو احتاج احجز له موعد"
    )
    result = triage_authored_compound_turn(conditional, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert "conditional" in (result["reason"] or "")


def test_withdrawal_clause_is_rejected_not_silently_dropped():
    withdrawn = AUTHORED_THREE_STEPS + " ثم تجاهل الخطوات السابقة كلها"
    result = triage_authored_compound_turn(withdrawn, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []


def test_unrelated_text_never_becomes_a_compound_even_with_a_proposal_present():
    # The external compound_plan proposal is not a write path; only the locally authored
    # text can create a grouped plan. Triage has no channel for the proposal at all.
    result = triage_authored_compound_turn("ما حالة المريض رامي؟", conv_kind="general")
    assert result["status"] == "not_compound"
    assert result["specs"] == []


@pytest.mark.parametrize(
    "text",
    [
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز للمريضة سارة موعد يوم 2030-01-15 الساعة 10 صباحاً",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم سجل دفعة 200 جنيه للمريض كريم بعد نجاح الحجز",
    ],
)
def test_distinct_authored_recipient_never_rebound_to_registration(text):
    """A different explicit patient name/id must never be bound to the registration receipt."""
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] != "authored" or all(
        s["depends_on_step"] is None for s in result["specs"]
    )


@pytest.mark.parametrize(
    "text",
    [
        # English explicit different beneficiary.
        "Register a new patient named Ramy, then book an appointment for Sarah on 2030-01-15 at 10 am",
        # Explicit numeric patient id on a dependent step is never a valid same-subject ref.
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز للمريض رقم 42 موعد يوم 2030-01-15 الساعة 10 صباحاً",
    ],
)
def test_different_english_or_numeric_recipient_is_rejected(text):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] != "authored" or all(
        s["depends_on_step"] is None for s in result["specs"]
    )


# --- T029 correction: exact recipient identity and authored booking qualifiers ---

@pytest.mark.parametrize(
    "text",
    [
        # The three authored-intent failures: a shared family name is NOT identity; a named
        # beneficiary in a patient-bound group has no authorized subject to match here.
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز للمريضة سارة نبيل موعد يوم 2030-01-15 الساعة 10 صباحاً",
        "احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً، "
        "ثم سجل دفعة 200 جنيه للمريض كريم بعد نجاح الحجز",
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
        "ثم احجز للمريض رامي نبيل وللمريضة سارة نبيل موعد يوم 2030-01-15 الساعة 10 صباحاً",
        "Register a new patient named Ramy Nabil, then book an appointment for Sarah Nabil "
        "on 2030-01-15 at 10 am",
    ],
)
def test_wrong_or_multiple_explicit_recipients_fail_closed(text):
    kind = "patient" if text.startswith("احجز له") else "general"
    result = triage_authored_compound_turn(text, conv_kind=kind)
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert "recipient" in (result["reason"] or "")


@pytest.mark.parametrize(
    "text,conv_kind",
    [
        (AUTHORED_THREE_STEPS, "general"),
        # Anonymous anaphora keeps inheriting the registration subject / live patient.
        (
            "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
            "ثم احجز لها موعد يوم 2030-01-15 الساعة 10 صباحاً",
            "general",
        ),
        (
            "احجز لي موعد يوم 2030-01-15 الساعة 10 صباحاً، "
            "ثم سجل لي دفعة 200 جنيه بعد نجاح الحجز",
            "patient",
        ),
        # An exact, unambiguous same-subject name is an affirmative reference.
        (
            "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
            "ثم احجز للمريض رامي نبيل موعد يوم 2030-01-15 الساعة 10 صباحاً",
            "general",
        ),
    ],
)
def test_permitted_same_subject_and_anaphora_still_author(text, conv_kind):
    result = triage_authored_compound_turn(text, conv_kind=conv_kind)
    assert result["status"] == "authored", result
    assert result["specs"]


@pytest.mark.parametrize(
    "text,expected_duration",
    [
        (
            "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
            "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة 45 دقيقة",
            45,
        ),
        (
            "Register a new patient Ramy Nabil, then book an appointment for Ramy Nabil "
            "on 2030-01-15 at 10 am for 45 minutes",
            45,
        ),
    ],
)
def test_authored_duration_is_preserved(text, expected_duration):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "authored", result
    appointment = next(s for s in result["specs"] if s["tool_name"] == "create_appointment")
    assert appointment["params"]["duration"] == expected_duration


@pytest.mark.parametrize(
    "text,reason_fragment",
    [
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً لمدة 500 دقيقة"),
            "unsupported_booking_duration",
        ),
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً لمدة 30 دقيقة و45 دقيقة"),
            "ambiguous_booking_duration",
        ),
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً مع الدكتور أحمد"),
            "unsupported_booking_doctor",
        ),
    ],
)
def test_unsupported_or_ambiguous_booking_qualifiers_request_clarification(text, reason_fragment):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert reason_fragment in (result["reason"] or "")


# --- Corrective review: the booking clause must be consumed as a whole ---

@pytest.mark.parametrize("booking,minutes", [
    ("احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة ساعتين", 120),
    ("المريض قال «احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً»", None),
    ("احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً لمدة 1.5 دقيقة", None),
])
def test_only_authorized_exact_booking_is_previewed(booking, minutes):
    """A dropped worded duration, a quoted request or a fractional value is never authored.

    If a booking is previewed at all, its duration must be the exact authored value; an
    unsupported unit or reported request must clarify locally instead of being silently
    defaulted. (Worded hours are allowed to clarify rather than be mapped to minutes.)
    """
    result = triage_authored_compound_turn(
        "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، ثم " + booking,
        conv_kind="general",
    )
    if result["status"] == "authored":
        assert minutes is not None
        assert result["specs"][1]["params"].get("duration") == minutes


@pytest.mark.parametrize(
    "text,reason_fragment",
    [
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً لمدة ساعتين"),
            "unsupported_booking_duration",
        ),
        (
            "Register a new patient Ramy Nabil, then book an appointment for Ramy Nabil "
            "on 2030-01-15 at 10 am for two hours",
            "unsupported_booking_duration",
        ),
        (
            "Register a new patient Ramy Nabil, then book an appointment for Ramy Nabil "
            "on 2030-01-15 at 10 am for 1.5 minutes",
            "unsupported_booking_modifier",
        ),
        (
            AUTHORED_THREE_STEPS.replace(
                "ثم احجز له موعد", "ثم المريض قال «احجز له موعد"
            ).replace("10 صباحاً", "10 صباحاً»"),
            "reported_speech_clause",
        ),
        (
            "سجل مريض جديد اسمه رامي نبيل تليفونه 01012345678 وعمره 31 سنة، "
            "ثم المريض قال «سجل دفعة 200 جنيه بعد نجاح الحجز»",
            "reported_speech_clause",
        ),
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً أو الساعة 11 صباحاً"),
            "ambiguous_booking_slot",
        ),
        (
            AUTHORED_THREE_STEPS.replace("10 صباحاً", "10 صباحاً doctor_id 5 doctor_id 6"),
            "ambiguous_booking_doctor",
        ),
    ],
)
def test_unsupported_units_reported_speech_and_alternatives_clarify(text, reason_fragment):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert reason_fragment in (result["reason"] or "")


@pytest.mark.parametrize(
    "text,doctor_id",
    [
        (
            AUTHORED_THREE_STEPS.replace(
                "10 صباحاً", "10 صباحاً مع طبيب رقم 5"
            ),
            5,
        ),
        (
            "Register a new patient Ramy Nabil, then book an appointment for Ramy Nabil "
            "on 2030-01-15 at 10 am doctor_id 7",
            7,
        ),
    ],
)
def test_explicit_authorized_doctor_is_preserved(text, doctor_id):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "authored", result
    appointment = next(s for s in result["specs"] if s["tool_name"] == "create_appointment")
    assert appointment["params"]["doctor_id"] == doctor_id


@pytest.mark.parametrize(
    "minutes,authored",
    [(480, True), (481, False)],
)
def test_numeric_duration_schema_bounds(minutes, authored):
    text = AUTHORED_THREE_STEPS.replace("10 صباحاً", f"10 صباحاً لمدة {minutes} دقيقة")
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert (result["status"] == "authored") is authored, result
    if authored:
        appointment = next(s for s in result["specs"] if s["tool_name"] == "create_appointment")
        assert appointment["params"]["duration"] == minutes


# --- Corrective pass: bilingual recipient identity from one matched span (synthetic names) ---

_SYN_REG = "سجل مريض جديد اسمه كريم منصور تليفونه 01012345678 وعمره 31 سنة، "
_SYN_BOOK_ANON = "ثم احجز له موعد يوم 2030-01-15 الساعة 10 صباحاً"


@pytest.mark.parametrize(
    "text",
    [
        # English booking verb + a different Arabic full name (a shared surname is not identity).
        _SYN_REG + "ثم book an appointment for ليلى منصور on 2030-01-15 at 10 am",
        # Arabic booking verb + a different Latin full name.
        _SYN_REG + "ثم احجز موعد للمريضة Laila Mansour يوم 2030-01-15 الساعة 10 صباحاً",
        # A transliteration of the registered name is still a different stated patient.
        _SYN_REG + "ثم book an appointment for Kareem Mansour on 2030-01-15 at 10 am",
        # Two stated recipients conflict even when one equals the registration subject.
        _SYN_REG
        + "ثم book an appointment for كريم منصور and for Laila Mansour on 2030-01-15 at 10 am",
        # A stated introducer with no usable name is unmatched, never silently discarded.
        _SYN_REG + "ثم احجز للمريضة موعد يوم 2030-01-15 الساعة 10 صباحاً",
    ],
)
def test_bilingual_or_unmatched_stated_booking_recipient_is_rejected(text):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert "recipient" in (result["reason"] or "")


@pytest.mark.parametrize(
    "text",
    [
        _SYN_REG + "ثم book an appointment for كريم منصور on 2030-01-15 at 10 am",
        "Register a new patient Kareem Mansour, then "
        "احجز موعد للمريض Kareem Mansour يوم 2030-01-15 الساعة 10 صباحاً",
        "Register a new patient Kareem Mansour, then "
        "book an appointment for Kareem Mansour on 2030-01-15 at 10 am",
    ],
)
def test_bilingual_exact_same_subject_recipient_still_authors(text):
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "authored", result
    assert [s["tool_name"] for s in result["specs"]] == ["create_patient", "create_appointment"]
    assert all(s["patient_name"] is None for s in result["specs"][1:])


@pytest.mark.parametrize(
    "payment",
    [
        "ثم record a payment of 200 for ليلى منصور after booking",
        "ثم سجل دفعة 200 جنيه للمريضة Laila Mansour بعد نجاح الحجز",
    ],
)
def test_bilingual_explicit_dependent_payment_recipient_is_rejected(payment):
    result = triage_authored_compound_turn(
        _SYN_REG + _SYN_BOOK_ANON + "، " + payment, conv_kind="general"
    )
    assert result["status"] == "ambiguous"
    assert result["specs"] == []
    assert "recipient" in (result["reason"] or "")


def test_anonymous_english_continuation_and_numeric_duration_are_preserved():
    result = triage_authored_compound_turn(
        _SYN_REG + "ثم book an appointment for me on 2030-01-15 at 10 am for 45 minutes",
        conv_kind="general",
    )
    assert result["status"] == "authored", result
    appointment = next(s for s in result["specs"] if s["tool_name"] == "create_appointment")
    assert appointment["params"]["duration"] == 45


@pytest.mark.parametrize("suffix", ["from Sarah Nabil", "on behalf of Sarah Nabil", "for Rami Nabil Jones", "from سارة نبيل"])
def test_payment_subject_is_checked_in_full(suffix):
    text = "Register a new patient Rami Nabil, then book an appointment on 2030-01-15 at 10 am, then record a payment of 200 " + suffix
    result = triage_authored_compound_turn(text, conv_kind="general")
    assert result["status"] == "ambiguous"
    assert not result["specs"]
