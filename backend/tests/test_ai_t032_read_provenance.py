"""T032 — source-backed AI read facades, exact values and actor projection.

Verification uses real backend services (FinanceSummaryService, PricingService,
visibility) on the repository's SQLite test fixture.  PostgreSQL-only RLS and
concurrency checks stay in the CI Postgres gates and are reported as a gap.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend import models
from backend.ai.handlers.clinical import ClinicalHandler
from backend.ai.handlers.finance import FinanceHandler
from backend.ai.read_provenance import (
    STATE_AMBIGUOUS,
    STATE_MISSING,
    STATE_REDACTED,
    STATE_UNAVAILABLE,
    STATE_ZERO,
    build_provenance,
    finance_authorized,
    money_envelope,
    project_read_result,
    recheck_stored_read_for_actor,
    safe_stored_message_for_actor,
)
from backend.services.finance_summary_service import (
    FINANCE_DEFINITION_VERSION,
    FinanceSummaryService,
)
from backend.services.pricing_service import PricingService


def _user(role):
    return SimpleNamespace(role=role, id=1, tenant_id=900)


def _patient(pid, tenant_id, name):
    return models.Patient(
        id=pid,
        name=name,
        name_search_normalized=name.strip().lower(),
        age=30,
        phone=f"010{pid:08d}"[-11:],
        medical_history=None,
        tenant_id=tenant_id,
        is_deleted=False,
    )


# ---------------------------------------------------------------------------
# Pure projection contracts (no database)
# ---------------------------------------------------------------------------

def test_money_envelope_keeps_zero_string_decimal_missing_and_redacted_distinct():
    zero = money_envelope(0)
    assert zero["state"] == STATE_ZERO
    assert zero["value"] == "0.00"

    exact = money_envelope("0.10")
    assert exact["state"] == "ok"
    assert exact["value"] == "0.10"
    assert exact["currency"] == "EGP"

    cents = money_envelope(Decimal("1234.56"))
    assert cents["value"] == "1234.56"
    assert "1,234.56" not in cents["value"]

    assert money_envelope(None)["state"] == STATE_MISSING
    assert money_envelope("not-a-number")["state"] == "unknown"
    assert money_envelope(float("nan"))["state"] == STATE_UNAVAILABLE

    redacted = money_envelope("500.00", authorized=False)
    assert redacted["state"] == STATE_REDACTED
    assert redacted["value"] is None
    assert redacted["currency"] is None


def test_doctor_read_projection_strips_finance_wide_data_and_marks_redaction():
    result = {
        "success": True,
        "message": "💳 المرضى المدينين: 2 مريض\nإجمالي المستحق: 1500.00 جنيه",
        "total_outstanding": 1500.0,
        "patients": [
            {"id": 1, "name": "أ", "balance": 1000.0},
            {"id": 2, "name": "ب", "balance": 500.0},
        ],
    }
    projected = project_read_result("get_patients_with_balance", result, user=_user("doctor"))
    assert "total_outstanding" not in projected
    assert all("balance" not in p for p in projected["patients"])
    assert "1500" not in projected["message"]
    assert projected["provenance"]["status"] == STATE_REDACTED
    assert "total_outstanding" in projected["redacted_fields"]
    assert projected["display"]["total_outstanding"]["state"] == STATE_REDACTED


def test_receptionist_read_projection_keeps_authoritative_exact_values():
    result = {
        "success": True,
        "message": "الحساب المالي: مريض",
        "total_invoiced": 900.0,
        "total_paid": 400.0,
        "remaining": 500.0,
        "patient": {"id": 1, "name": "مريض"},
    }
    projected = project_read_result("get_financial_record", result, user=_user("receptionist"))
    assert projected["display"]["remaining"]["value"] == "500.00"
    assert projected["display"]["total_invoiced"]["value"] == "900.00"
    assert projected["provenance"]["source_refs"] == [{"kind": "patient", "id": 1}]
    assert projected["provenance"]["status"] == "ok"
    assert projected["redacted_fields"] == []


def test_multiple_matches_and_missing_identity_do_not_produce_a_confirmed_summary():
    multiple = project_read_result(
        "get_financial_record",
        {
            "success": True,
            "message": "تم العثور على مريضين",
            "multiple": True,
            "patients": [{"id": 1, "name": "أ"}, {"id": 2, "name": "أ"}],
        },
        user=_user("receptionist"),
    )
    assert multiple["provenance"]["status"] == STATE_AMBIGUOUS
    assert multiple["display"]["summary"]["state"] == STATE_AMBIGUOUS
    assert "remaining" not in multiple["display"]
    assert multiple["ambiguous"] is True

    missing = project_read_result(
        "get_patient_file",
        {"success": True, "message": "لا يوجد مريض محدد"},
        user=_user("doctor"),
    )
    assert missing["display"]["summary"]["state"] == STATE_MISSING
    assert missing["provenance"]["source_refs"] == []


def test_unavailable_source_and_explicit_period_policy_are_projected():
    result = {
        "success": True,
        "message": "المصدر غير متاح",
        "unavailable": True,
        "unavailable_fields": ["price"],
        "provenance": {
            "source": "pricing_service:default_price_list",
            "definition_version": "pricing-catalog-read-v1",
            "policy": "REPORT_READ",
            "period": {"scope": "clinic_local_day", "date": "2026-11-19"},
        },
    }
    projected = project_read_result("get_procedure_price", result, user=_user("accountant"))
    assert projected["provenance"]["status"] == STATE_UNAVAILABLE
    assert projected["unavailable"] is True
    assert projected["provenance"]["period"] == {"scope": "clinic_local_day", "date": "2026-11-19"}
    assert projected["provenance"]["policy"] == "REPORT_READ"
    assert "price.unavailable" in projected["missing_data"] or "price" in projected["unavailable_fields"]


def test_finance_permission_comes_from_server_role_not_tool_name():
    assert finance_authorized("get_financial_record", _user("receptionist")) is True
    assert finance_authorized("get_patient_file", _user("doctor")) is False
    assert finance_authorized("get_expenses", _user("doctor")) is False


# ---------------------------------------------------------------------------
# Handler-level checks against the authoritative services
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_financial_record_uses_finance_v2_truth_with_exact_display(async_db_session):
    tenant_id = 901
    admin = models.User(
        id=9011, username="t032_admin", email="t032-admin@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    patient = _patient(9012, tenant_id, "T032 Finance Patient")
    async_db_session.add_all([admin, patient])
    await async_db_session.flush()
    async_db_session.add_all([
        models.Treatment(
            id=9013, patient_id=patient.id, tenant_id=tenant_id,
            procedure="Crown", cost=Decimal("1000.00"), discount=Decimal("100.00"),
            date=datetime.now(timezone.utc).replace(tzinfo=None), is_deleted=False,
        ),
        models.Payment(
            id=9014, patient_id=patient.id, tenant_id=tenant_id,
            amount=Decimal("400.00"), date=datetime.now(timezone.utc).replace(tzinfo=None),
        ),
    ])
    await async_db_session.commit()

    record = await FinanceHandler(async_db_session, admin).get_financial_record(
        {"patient_name": patient.name}
    )
    authoritative = await FinanceSummaryService(async_db_session, tenant_id).get_current_patient_debt(
        patient_id=patient.id
    )

    # Hand-worked: 1000.00 - 100.00 invoiced - 400.00 paid = 500.00 owed.
    assert authoritative == Decimal("500.00")
    assert record["total_invoiced"] == 900.0
    assert record["total_paid"] == 400.0
    assert record["remaining"] == 500.0
    assert record["display"]["total_invoiced"]["value"] == "900.00"
    assert record["display"]["total_paid"]["value"] == "400.00"
    assert record["display"]["remaining"]["value"] == "500.00"
    assert record["provenance"]["definition_version"] == FINANCE_DEFINITION_VERSION
    assert record["provenance"]["source_refs"] == [{"kind": "patient", "id": patient.id}]
    assert record["provenance"]["period"]["scope"] == "all_time_as_of_now"
    assert record["provenance"]["retrieved_at"].endswith("Z")

    projected = project_read_result("get_financial_record", record, user=admin)
    assert projected["display"]["remaining"]["value"] == "500.00"


@pytest.mark.asyncio
async def test_financial_record_multiple_patients_has_no_numbers(async_db_session):
    tenant_id = 902
    admin = models.User(
        id=9021, username="t032_admin2", email="t032-admin2@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    p1 = _patient(9022, tenant_id, "Same Name")
    p2 = _patient(9023, tenant_id, "Same Name")
    async_db_session.add_all([admin, p1, p2])
    await async_db_session.commit()

    record = await FinanceHandler(async_db_session, admin).get_financial_record(
        {"patient_name": "Same Name"}
    )
    assert record["multiple"] is True
    assert record["provenance"]["status"] == STATE_AMBIGUOUS
    assert "remaining" not in record
    assert "total_paid" not in record
    projected = project_read_result("get_financial_record", record, user=admin)
    assert "remaining" not in projected["display"]


@pytest.mark.asyncio
async def test_procedure_price_is_catalog_and_price_list_backed(async_db_session):
    tenant_id = 903
    admin = models.User(
        id=9031, username="t032_admin3", email="t032-admin3@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    procedure = models.Procedure(
        id=9032, tenant_id=tenant_id, name="T032 Extraction", price=Decimal("999.99"),
    )
    price_list = models.PriceList(
        id=9033, tenant_id=tenant_id, name="T032 Cash", type="cash",
        is_default=True, is_active=True,
    )
    item = models.PriceListItem(
        id=9034, price_list_id=price_list.id, procedure_id=procedure.id,
        price=Decimal("1200.25"), discount_percent=Decimal("0"),
    )
    async_db_session.add_all([admin, procedure, price_list, item])
    await async_db_session.commit()

    result = await FinanceHandler(async_db_session, admin).get_procedure_price(
        {"procedure_name": "T032 Extraction"}
    )
    assert result["display"]["price"]["value"] == "1200.25"
    assert result["data"]["price_exact"] == "1200.25"
    assert result["provenance"]["source"] == "pricing_service:default_price_list"
    assert result["provenance"]["detail"]["price_list_id"] == price_list.id
    assert result["provenance"]["status"] == "ok"
    assert "history" not in str(result["provenance"])


@pytest.mark.asyncio
async def test_procedure_price_without_catalog_is_missing_not_fabricated(async_db_session):
    tenant_id = 904
    admin = models.User(
        id=9041, username="t032_admin4", email="t032-admin4@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    async_db_session.add(admin)
    await async_db_session.commit()
    result = await FinanceHandler(async_db_session, admin).get_procedure_price(
        {"procedure_name": "Unknown Procedure"}
    )
    assert result["provenance"]["status"] == STATE_MISSING
    assert "missing_data" in result
    assert result["display"]["price"]["state"] == STATE_MISSING


# ---------------------------------------------------------------------------
# Real HTTP route check: catalog contract is unchanged and typed.
# ---------------------------------------------------------------------------

def test_ai_tools_route_exposes_typed_read_output_contract(db_session, client, auth_headers):
    response = client.get("/api/v1/ai/tools", headers=auth_headers)
    assert response.status_code == 200, response.text
    tools = response.json()["data"]
    assert len([t for t in tools if not t.get("name", "").startswith("_")]) >= 32

    # The unified catalog must still bind the four read facades audited here.
    names = {t["name"] for t in tools}
    for expected in ("get_financial_record", "get_procedure_price", "get_patient_file", "summarize_patient"):
        assert expected in names


# ---------------------------------------------------------------------------
# Independent acceptance regressions (equivalent to codex_t032_acceptance.py).
# These are kept here so the immutable artifact file can be run unchanged by
# Codex while the same assertions are covered by the repository test suite.
# ---------------------------------------------------------------------------


def test_report_projection_omits_unauthorized_finance_fields():
    result = project_read_result(
        "compare_periods",
        {
            "message": "Collections for the previous period were 123.45.",
            "period1": {"value": "123.45"},
            "period2": {"value": "987.65"},
            "total": "1111.10",
        },
        user=_user("doctor"),
    )
    for value in ("123.45", "987.65", "1111.10"):
        assert value not in repr(result)
    assert result["provenance"]["status"] == "permission_redacted"


def test_absent_source_remains_unavailable_through_projection():
    result = project_read_result(
        "get_procedure_price",
        {
            "message": "There is no active price.",
            "provenance": {"source": "pricing_service:default_price_list", "status": "unavailable"},
            "display": {"price": {"state": "unavailable", "value": None}},
        },
        user=_user("admin"),
    )
    assert result["provenance"]["status"] == "unavailable"
    assert result["display"]["price"] == {"state": "unavailable", "value": None}


@pytest.mark.asyncio
async def test_default_price_list_without_item_does_not_claim_default_source(async_db_session):
    tenant_id = 915
    admin = models.User(
        id=9151, username="t032_review_adm", email="t032-review@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    procedure = models.Procedure(
        id=9152, tenant_id=tenant_id, name="Synthetic Unlisted Procedure", price=Decimal("777.77"),
    )
    price_list = models.PriceList(
        id=9153, tenant_id=tenant_id, name="Synthetic List", type="cash",
        is_default=True, is_active=True,
    )
    async_db_session.add_all([admin, procedure, price_list])
    await async_db_session.commit()
    result = await FinanceHandler(async_db_session, admin).get_procedure_price(
        {"procedure_name": procedure.name}
    )
    source = result["provenance"]
    assert not (source["source"] == "pricing_service:default_price_list" and source["status"] == "ok")
    if result["display"]["price"].get("value") is not None:
        assert source.get("detail", {}).get("price_list_id") is None


@pytest.mark.asyncio
async def test_pricing_fallback_labels_procedure_catalog_source_truthfully(async_db_session):
    tenant_id = 916
    admin = models.User(
        id=9161, username="t032_adm_fb", email="t032-fb@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    procedure = models.Procedure(
        id=9162, tenant_id=tenant_id, name="Synthetic Catalog Only", price=Decimal("333.33"),
    )
    price_list = models.PriceList(
        id=9163, tenant_id=tenant_id, name="Synthetic Empty Default", type="cash",
        is_default=True, is_active=True,
    )
    async_db_session.add_all([admin, procedure, price_list])
    await async_db_session.commit()
    result = await FinanceHandler(async_db_session, admin).get_procedure_price(
        {"procedure_name": procedure.name}
    )
    assert result["provenance"]["source"] == "pricing_service:procedure_catalog_price"
    assert result["provenance"]["detail"]["price_list_id"] is None
    assert result["data"]["price_list_id"] is None
    assert result["data"]["price_exact"] == "333.33"
    assert result["display"]["price"]["value"] == "333.33"
    assert "اللائحة **Synthetic Empty Default**" not in result["message"]


@pytest.mark.asyncio
async def test_procedure_price_ambiguous_missing_and_wrong_clinic(async_db_session):
    tenant_id = 917
    other_tenant_id = 918
    admin = models.User(
        id=9171, username="t032_adm_res", email="t032-res@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    other_admin = models.User(
        id=9181, username="t032_other_adm", email="t032-other@example.invalid",
        hashed_password="h", role="admin", tenant_id=other_tenant_id,
    )
    # Distinct names that both ILIKE-match the same query, since procedures are
    # unique by (tenant_id, name).
    ambiguous_query = "Synthetic Duplicate"
    p1 = models.Procedure(id=9172, tenant_id=tenant_id, name="Synthetic Duplicate Alpha", price=Decimal("10.00"))
    p2 = models.Procedure(id=9173, tenant_id=tenant_id, name="Synthetic Duplicate Beta", price=Decimal("20.00"))
    foreign = models.Procedure(id=9182, tenant_id=other_tenant_id, name="Foreign Only Procedure", price=Decimal("999.00"))
    async_db_session.add_all([admin, other_admin, p1, p2, foreign])
    await async_db_session.commit()

    handler = FinanceHandler(async_db_session, admin)
    ambiguous = await handler.get_procedure_price({"procedure_name": ambiguous_query})
    assert ambiguous["provenance"]["status"] == STATE_AMBIGUOUS
    assert ambiguous["display"]["price"]["value"] is None

    missing = await handler.get_procedure_price({"procedure_name": "No Such Procedure"})
    assert missing["provenance"]["status"] == STATE_MISSING
    assert missing["display"]["price"]["state"] == STATE_MISSING

    # A procedure that exists only in another clinic is not visible here.
    wrong_clinic = await handler.get_procedure_price({"procedure_name": "Foreign Only Procedure"})
    assert wrong_clinic["provenance"]["status"] == STATE_MISSING
    assert other_admin.tenant_id != tenant_id


@pytest.mark.asyncio
async def test_procedure_price_ambiguous_patient_produces_no_price(async_db_session):
    tenant_id = 919
    admin = models.User(
        id=9191, username="t032_adm_pat", email="t032-pat@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )
    procedure = models.Procedure(id=9192, tenant_id=tenant_id, name="T032 Priced", price=Decimal("50.00"))
    price_list = models.PriceList(
        id=9193, tenant_id=tenant_id, name="T032 List", type="cash", is_default=True, is_active=True,
    )
    item = models.PriceListItem(
        id=9194, price_list_id=price_list.id, procedure_id=procedure.id,
        price=Decimal("50.00"), discount_percent=Decimal("0"),
    )
    twin_a = _patient(9195, tenant_id, "T032 Twin")
    twin_b = _patient(9196, tenant_id, "T032 Twin")
    async_db_session.add_all([admin, procedure, price_list, item, twin_a, twin_b])
    await async_db_session.commit()
    result = await FinanceHandler(async_db_session, admin).get_procedure_price(
        {"procedure_name": procedure.name, "patient_name": "T032 Twin"}
    )
    assert result["provenance"]["status"] == STATE_AMBIGUOUS
    assert result["display"]["price"]["value"] is None


def test_clinical_negation_survives_authorized_projection_without_finance():
    result = project_read_result(
        "summarize_patient",
        {
            "success": True,
            "message": "لا يوجد سجل سريري مؤكد لهذا المريض.",
            "summary_data": {"age": 30, "history": "لا يوجد", "total_due": Decimal("999.00")},
            "patient_name": "مريض",
            "provenance": {"status": "ok", "policy": "PATIENT_READ", "source_refs": [{"kind": "patient", "id": 41}]},
        },
        user=_user("doctor"),
        authorized_patient_ids={41},
    )
    assert "لا يوجد سجل سريري مؤكد" in result["message"]
    assert result["summary_data"]["history"] == "لا يوجد"
    assert "total_due" not in result["summary_data"]


# ---------------------------------------------------------------------------
# T032 R3: stored-result recheck under the CURRENT actor (no provider, no DB
# rewrite).  These are pure helpers used by GET conversation/request, replay and
# provider-facing history assembly.
# ---------------------------------------------------------------------------


def _stored_expense_result():
    """Shape actually persisted by a finance-authorized owner (raw result + envelopes)."""
    return {
        "success": True,
        "message": "المصروفات (month): 13579.24 جنيه",
        "total": 13579.24,
        "count": 1,
        "by_category": {"Synthetic": 13579.24},
        "expenses": [{"item": "Synthetic", "cost": 13579.24}],
        "provenance": build_provenance("get_expenses", status="ok"),
        "display": {"total": money_envelope(Decimal("13579.24"))},
    }


def test_stored_finance_result_is_rechecked_after_role_change():
    stored = _stored_expense_result()
    # Still-authorized actor keeps the exact stored projection.
    assert recheck_stored_read_for_actor("get_expenses", stored, user=_user("admin")) is stored
    denied = recheck_stored_read_for_actor("get_expenses", stored, user=_user("doctor"))
    assert "13579.24" not in repr(denied)
    assert denied["provenance"]["status"] == STATE_REDACTED
    assert denied["display"]["total"]["state"] == STATE_REDACTED
    # Original is never mutated; another read can still be re-checked.
    assert stored["display"]["total"]["value"] == "13579.24"


def test_stored_patient_file_recheck_redacts_nested_cost_and_display_envelopes():
    stored = {
        "success": True,
        "message": "ملف المريض: مريض",
        "patient": {"id": 41, "name": "مريض", "medical_history": "لا يوجد"},
        "recent_treatments": [{"id": 7, "procedure": "تاج", "cost": 777.77}],
        "provenance": build_provenance("get_patient_file", status="ok"),
        "display": {
            "name": {"state": "ok", "value": "مريض"},
            "treatment_costs": [money_envelope(Decimal("777.77"))],
        },
    }
    denied = recheck_stored_read_for_actor(
        "get_patient_file", stored, user=_user("doctor"), authorized_patient_ids={41}
    )
    assert "cost" not in denied["recent_treatments"][0]
    assert denied["display"]["treatment_costs"][0]["state"] == STATE_REDACTED
    assert denied["display"]["treatment_costs"][0]["value"] is None
    # Clinical, non-financial content survives.
    assert denied["display"]["name"]["value"] == "مريض"
    assert denied["message"] == "ملف المريض: مريض"


def test_stored_recheck_backward_compatibility_and_provenance_rules():
    # Pre-T032 / non-read rows have no tool provenance -> returned unchanged.
    legacy = {"message": "old", "total": 1.0}
    assert recheck_stored_read_for_actor(None, legacy, user=_user("doctor")) is legacy
    assert recheck_stored_read_for_actor("response", legacy, user=_user("doctor")) is legacy
    assert recheck_stored_read_for_actor("get_expenses", "text", user=_user("doctor")) == "text"
    # Once redacted at write time, a later more-privileged role cannot un-redact.
    redacted = {
        "message": "تم حذف البيانات المالية غير المصرح بها لهذا الدور.",
        "provenance": build_provenance("get_expenses", status=STATE_REDACTED),
        "display": {"total": money_envelope(None, authorized=False)},
    }
    again = recheck_stored_read_for_actor("get_expenses", redacted, user=_user("admin"))
    assert again is redacted  # admin is authorized -> stored payload is untouched


def test_stored_message_redaction_is_limited_to_denied_finance_wide_reads():
    text = "المصروفات (month): 13579.24 جنيه"
    assert safe_stored_message_for_actor("get_expenses", text, user=_user("admin")) == text
    assert safe_stored_message_for_actor("get_patient_file", text, user=_user("doctor")) == text
    assert safe_stored_message_for_actor(None, text, user=_user("doctor")) == text
    redacted = safe_stored_message_for_actor("get_expenses", text, user=_user("doctor"))
    assert "13579.24" not in redacted
    assert redacted  # a redaction notice, not an empty string


def test_finance_wrapper_sources_match_the_service_actually_called():
    # PatientService bilateral aggregate and legacy row repositories must not
    # claim the authoritative Finance V2 definition.
    assert build_provenance("get_patients_with_balance")["source"] == (
        "patient_service:bilateral_balance_aggregate"
    )
    assert build_provenance("get_today_payments")["source"] == (
        "payment_repository:server_local_day_rows"
    )
    assert build_provenance("get_expenses")["source"] == (
        "expense_repository:manual_expense_rows"
    )
    # No fabricated service names for repository-backed reads either.
    assert build_provenance("get_appointments")["source"] == (
        "appointment_repository:tenant_visible_rows"
    )
    assert build_provenance("get_users_list")["source"] == "user_repository:tenant_rows"
    # The authoritative debt read keeps its Finance V2 label.
    assert build_provenance("get_financial_record")["source"] == (
        "finance_summary_v2:current_patient_debt"
    )


@pytest.mark.asyncio
async def test_pricing_resolver_scopes_explicit_list_to_tenant_and_active_rules(async_db_session):
    tenant_id = 930
    other_tenant_id = 931
    procedure = models.Procedure(id=9302, tenant_id=tenant_id, name="R3 Priced", price=Decimal("55.00"))
    own_list = models.PriceList(
        id=9303, tenant_id=tenant_id, name="R3 Cash", type="cash", is_default=True, is_active=True
    )
    own_item = models.PriceListItem(
        id=9304, price_list_id=own_list.id, procedure_id=procedure.id,
        price=Decimal("120.00"), discount_percent=Decimal("0"),
    )
    foreign_list = models.PriceList(
        id=9313, tenant_id=other_tenant_id, name="Foreign Cash", type="cash",
        is_default=True, is_active=True,
    )
    foreign_item = models.PriceListItem(
        id=9314, price_list_id=foreign_list.id, procedure_id=procedure.id,
        price=Decimal("999.00"), discount_percent=Decimal("0"),
    )
    async_db_session.add_all([procedure, own_list, own_item, foreign_list, foreign_item])
    await async_db_session.commit()

    other_clinic = PricingService(async_db_session, other_tenant_id)
    price, source, _ = await other_clinic.get_procedure_price_with_source(
        procedure.id, price_list_id=own_list.id
    )
    assert source != "pricing_service:price_list_item"
    assert price != 120.0

    here = PricingService(async_db_session, tenant_id)
    price, source, detail = await here.get_procedure_price_with_source(
        procedure.id, price_list_id=own_list.id
    )
    assert source == "pricing_service:price_list_item"
    assert detail["price_list_id"] == own_list.id
    assert price == 120.0


@pytest.mark.asyncio
async def test_pricing_resolver_honours_active_and_validity_rules(async_db_session):
    tenant_id = 932
    procedure = models.Procedure(id=9322, tenant_id=tenant_id, name="R3 Expired", price=Decimal("44.00"))
    expired = models.PriceList(
        id=9323, tenant_id=tenant_id, name="Expired List", type="cash",
        is_default=True, is_active=True, effective_to=date.today() - timedelta(days=1),
    )
    item = models.PriceListItem(
        id=9324, price_list_id=expired.id, procedure_id=procedure.id,
        price=Decimal("888.00"), discount_percent=Decimal("0"),
    )
    async_db_session.add_all([procedure, expired, item])
    await async_db_session.commit()

    pricing = PricingService(async_db_session, tenant_id)
    price, source, detail = await pricing.get_procedure_price_with_source(procedure.id)
    assert source == "pricing_service:procedure_catalog_price"
    assert detail["price_list_id"] is None
    assert price == 44.0
    # An explicit expired list is also ignored.
    price, source, _ = await pricing.get_procedure_price_with_source(
        procedure.id, price_list_id=expired.id
    )
    assert source == "pricing_service:procedure_catalog_price"
    assert price == 44.0


@pytest.mark.asyncio
async def test_clinical_handlers_strip_raw_cost_before_projection_for_protected_roles(async_db_session):
    tenant_id = 933
    doctor = models.User(
        id=9331, username="r3doc", email="r3doc@example.invalid",
        hashed_password="h", role="doctor", tenant_id=tenant_id,
    )
    admin = models.User(
        id=9332, username="r3adm", email="r3adm@example.invalid",
        hashed_password="h", role="admin", tenant_id=tenant_id,
    )

    class _StubClinical:
        async def get_recent_treatments(self, patient_ids=None):
            return [{"id": 1, "procedure": "Crown", "cost": 321.0}]

        async def get_lab_orders(self, status, patient_ids=None):
            return [{"id": 2, "work_type": "Xray", "cost": 123.0}]

    async_db_session.add_all([doctor, admin])
    await async_db_session.commit()
    doc_handler = ClinicalHandler(async_db_session, doctor)
    doc_handler.clinical = _StubClinical()
    admin_handler = ClinicalHandler(async_db_session, admin)
    admin_handler.clinical = _StubClinical()

    doc_treatments = await doc_handler.get_recent_treatments({})
    admin_treatments = await admin_handler.get_recent_treatments({})
    assert "cost" not in doc_treatments["treatments"][0]
    assert admin_treatments["treatments"][0]["cost"] == 321.0

    doc_orders = await doc_handler.get_lab_orders({})
    admin_orders = await admin_handler.get_lab_orders({})
    assert "cost" not in doc_orders["orders"][0]
    assert admin_orders["orders"][0]["cost"] == 123.0
