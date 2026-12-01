"""Finance AI handler facade using the same financial truth as Finance V2.

T032: read outputs carry typed provenance and exact-string money envelopes.
All arithmetic stays in authoritative backend services; this handler only
projects the result for the actor and attaches source metadata.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Dict

from sqlalchemy import func, or_, select

from backend import models
from backend.core.money import as_decimal, format_canonical_money, quantize_money
from backend.services.finance_summary_service import (
    FINANCE_DEFINITION_VERSION,
    FinanceSummaryService,
)
from backend.services.pricing_service import get_pricing_service
from backend.services.visibility_service import get_visibility_service
from backend.utils.patient_search_normalization import (
    escaped_like_pattern,
    normalize_patient_name_for_search,
)

from ..read_provenance import (
    STATE_AMBIGUOUS,
    STATE_MISSING,
    STATE_OK,
    STATE_UNAVAILABLE,
    build_provenance,
    money_envelope,
    text_envelope,
)
from ..tools.security import RiskLevel, risk_level
from .finance_legacy import FinanceHandler as LegacyFinanceHandler


class FinanceHandler(LegacyFinanceHandler):
    """Keep legacy AI tools but reconcile financial reads/writes with Finance V2."""

    _FINANCE_PERIOD = {"scope": "all_time_as_of_now"}

    async def _resolve_patients(self, name: str):
        visibility_service = get_visibility_service(self.db, self.user, self.tenant_id)
        vis_query = await visibility_service.get_visible_patient_query()
        normalized_name = normalize_patient_name_for_search(name.strip())
        pattern = escaped_like_pattern(normalized_name)
        stmt = (
            vis_query.where(
                or_(
                    models.Patient.name_search_normalized.ilike(pattern, escape="\\"),
                    (
                        models.Patient.name_search_normalized.is_(None)
                        & models.Patient.name.ilike(f"%{name.strip()}%")
                    ),
                )
            ).limit(20)
        )
        result = await self.db.execute(stmt)
        return result.scalars().all()

    @risk_level(RiskLevel.SAFE)
    async def get_financial_record(self, params: Dict) -> Dict:
        name = params.get("patient_name", "")
        if not name:
            return {
                "error": "missing_parameter",
                "message": "اسم المريض مطلوب",
                "provenance": build_provenance(
                    "get_financial_record", status=STATE_MISSING, missing_fields=["patient_name"]
                ),
                "display": {},
            }

        patients = await self._resolve_patients(name)

        if not patients:
            return {
                "message": f"لم يتم العثور على مريض باسم '{name}'",
                "provenance": build_provenance("get_financial_record", status=STATE_MISSING),
                "display": {"summary": {"state": STATE_MISSING, "value": None}},
                "missing_data": ["patient"],
            }
        if len(patients) > 1:
            return {
                "message": f"تم العثور على {len(patients)} مريض. يرجى تحديد الاسم بدقة:",
                "patients": [
                    {"id": patient.id, "name": patient.name, "phone": patient.phone}
                    for patient in patients
                ],
                "multiple": True,
                "provenance": build_provenance(
                    "get_financial_record",
                    status=STATE_AMBIGUOUS,
                    source_refs=[{"kind": "patient", "id": p.id} for p in patients],
                ),
                "display": {"summary": {"state": STATE_AMBIGUOUS, "value": None}},
            }

        patient = patients[0]
        invoiced_stmt = (
            select(func.coalesce(func.sum(models.Treatment.cost - models.Treatment.discount), 0))
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(
                models.Treatment.patient_id == patient.id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
                models.Treatment.is_deleted == False,  # noqa: E712
            )
        )
        paid_stmt = (
            select(func.coalesce(func.sum(models.Payment.amount), 0))
            .join(models.Patient, models.Payment.patient_id == models.Patient.id)
            .where(
                models.Payment.patient_id == patient.id,
                models.Patient.tenant_id == self.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
        total_invoiced = quantize_money(as_decimal((await self.db.execute(invoiced_stmt)).scalar()))
        total_paid = quantize_money(as_decimal((await self.db.execute(paid_stmt)).scalar()))

        # Authoritative ledger figure from the same Finance V2 service used by
        # reports and exports.  It is authoritative on the server; the model and
        # the client only receive a projected exact string.
        finance = FinanceSummaryService(self.db, self.tenant_id)
        authoritative_remaining = quantize_money(
            await finance.get_current_patient_debt(patient_id=patient.id)
        )
        remaining = authoritative_remaining if authoritative_remaining > 0 else Decimal("0.00")

        source_refs = [{"kind": "patient", "id": patient.id}]
        provenance = build_provenance(
            "get_financial_record",
            definition_version=FINANCE_DEFINITION_VERSION,
            period=self._FINANCE_PERIOD,
            source_refs=source_refs,
            status=STATE_OK,
            detail={
                "authoritative_metric": "current_patient_debt",
                "currency": "EGP",
                # Only `remaining` comes from FinanceSummaryService; the legacy
                # invoiced/paid totals are handler-side raw sums.
                "invoiced_and_paid_source": "handler_side_treatment_payment_sum",
            },
        )

        legacy_float_invoiced = float(total_invoiced)
        legacy_float_paid = float(total_paid)
        legacy_float_remaining = float(remaining)
        return {
            "message": f"الحساب المالي: {patient.name}",
            # Legacy keys remain for tool compatibility, but their values are
            # now exact Decimal-derived figures from the Finance V2 source.
            "total_cost": legacy_float_invoiced,
            "total_invoiced": legacy_float_invoiced,
            "total_paid": legacy_float_paid,
            "remaining": legacy_float_remaining,
            "status": "مسدد بالكامل" if remaining == 0 else f"متبقي {format_canonical_money(remaining)} جنيه",
            "patient_name": patient.name,
            "patient_id": patient.id,
            "provenance": provenance,
            "display": {
                "total_invoiced": money_envelope(total_invoiced),
                "total_paid": money_envelope(total_paid),
                "remaining": money_envelope(remaining),
                "status": text_envelope("مسدد بالكامل" if remaining == 0 else "متبقي"),
            },
        }

    @risk_level(RiskLevel.SAFE)
    async def get_procedure_price(self, params: Dict) -> Dict:
        """Catalog/price-list backed price read with source authority.

        No average of historical treatment costs is used: a fixed or inferred
        number is never presented as a real clinic report or authoritative price.
        """
        procedure_name = (
            params.get("procedure_name") or params.get("query") or ""
        ).strip()
        if not procedure_name:
            return {
                "message": "يرجى تحديد اسم الإجراء.",
                "provenance": build_provenance(
                    "get_procedure_price", status=STATE_MISSING, missing_fields=["procedure_name"]
                ),
                "display": {},
            }

        stmt = select(models.Procedure).where(
            models.Procedure.tenant_id == self.tenant_id,
            models.Procedure.name.ilike(f"%{procedure_name}%"),
        )
        result = await self.db.execute(stmt)
        procedures = result.scalars().all()
        if not procedures:
            return {
                "message": f"لم يتم العثور على إجراء باسم '{procedure_name}' في اللائحة المعتمدة.",
                "provenance": build_provenance("get_procedure_price", status=STATE_MISSING),
                "display": {"price": money_envelope(None)},
                "missing_data": ["procedure_catalog"],
            }
        if len(procedures) > 1:
            return {
                "message": f"تم العثور على أكثر من إجراء باسم '{procedure_name}'. يرجى التحديد.",
                "procedures": [
                    {"id": p.id, "name": p.name, "price": p.price} for p in procedures[:20]
                ],
                "multiple": True,
                "provenance": build_provenance("get_procedure_price", status=STATE_AMBIGUOUS),
                "display": {"price": {"state": STATE_AMBIGUOUS, "value": None}},
            }

        procedure = procedures[0]
        pricing = get_pricing_service(self.db, self.tenant_id)
        raw_price, resolved_source, detail = await pricing.get_procedure_price_with_source(
            procedure.id
        )
        if raw_price is None or resolved_source is None:
            return {
                "message": "لا يوجد سعر معتمد لهذا الإجراء في اللائحة أو اللائحة غير متاحة؛ السعر غير متاح.",
                "provenance": build_provenance(
                    "get_procedure_price", status=STATE_UNAVAILABLE
                ),
                "display": {"price": {"state": STATE_UNAVAILABLE, "value": None}},
                "unavailable_fields": ["price"],
            }

        exact_price = quantize_money(as_decimal(raw_price))
        exact_text = format_canonical_money(exact_price)
        is_list_price = resolved_source in {
            "pricing_service:price_list_item",
            "pricing_service:default_price_list",
        }
        price_list = await pricing.get_price_list(detail.get("price_list_id")) if is_list_price else None
        if is_list_price:
            detail["price_list_name"] = price_list.name if price_list else None
        else:
            # The value came from Procedure.price (legacy catalog), not a list
            # item.  Keep the accurate fallback source and never show a
            # fabricated list name.
            detail["price_list_name"] = None

        patient_name = params.get("patient_name")
        patient_refs = []
        patient_context = None
        if patient_name:
            patients = await self._resolve_patients(patient_name)
            if len(patients) > 1:
                return {
                    "message": f"تم العثور على أكثر من مريض باسم '{patient_name}'. يرجى التحديد قبل ربط السعر.",
                    "patients": [{"id": p.id, "name": p.name} for p in patients],
                    "multiple": True,
                    "provenance": build_provenance(
                        "get_procedure_price", status=STATE_AMBIGUOUS, detail=detail
                    ),
                    "display": {"price": {"state": STATE_AMBIGUOUS, "value": None}},
                }
            if patients:
                patient_refs = [{"kind": "patient", "id": patients[0].id}]
                patient_context = patients[0].name

        provenance = build_provenance(
            "get_procedure_price",
            source=resolved_source,
            definition_version="pricing-catalog-read-v1",
            status=STATE_OK,
            source_refs=patient_refs,
            detail=detail,
        )
        if is_list_price and price_list is not None:
            list_label = f"من اللائحة **{price_list.name}**"
        else:
            # Truthful labelling of the legacy catalog fallback: no list item
            # exists, so never claim the default list supplied this value.
            list_label = "من سعر الإجراء المعتمد في اللائحة (بدون بند لائحة مطابق)"
        if patient_context:
            message = (
                f"السعر المعتمد لإجراء **{procedure.name}** {list_label}: {exact_text} جنيه."
            )
        else:
            message = (
                f"السعر العام لإجراء **{procedure.name}** {list_label}: {exact_text} جنيه."
            )
        list_id = price_list.id if price_list is not None else None
        list_name = price_list.name if price_list is not None else None
        return {
            "message": message,
            "price": float(exact_price),
            "data": {
                "price_exact": exact_text,
                "price_list_id": list_id,
                "price_list_name": list_name,
                "procedure_id": procedure.id,
                "price_source": resolved_source,
            },
            "patient_name": patient_context,
            "provenance": provenance,
            "display": {
                "price": money_envelope(exact_price),
                "price_list": text_envelope(list_name, authorized=True),
            },
            "suggestions": ["عرض لائحة الأسعار", "تحديد مريض"],
        }

    @risk_level(RiskLevel.SAFE)
    async def get_today_payments(self, params: Dict) -> Dict:
        result = await super().get_today_payments(params)
        if not isinstance(result, dict) or result.get("error"):
            return result
        # The legacy source filters on the server-local datetime and sums raw
        # Payment rows; it is neither clinic-local nor Finance V2.  Disclose the
        # real source/date basis instead of claiming otherwise.
        result["provenance"] = build_provenance(
            "get_today_payments",
            source="payment_repository:server_local_day_rows",
            definition_version="payment-rows-read-v1",
            period={"scope": "server_local_day", "date": datetime.now().date().isoformat()},
            detail={"authoritative_finance_v2": False, "date_basis": "server_local_datetime"},
        )
        # No synthetic zero: when the backend source did not supply a total, the
        # envelope is `missing`, never a fabricated 0.00.
        result["display"] = {"total": money_envelope(result.get("total"))}
        return result

    @risk_level(RiskLevel.SAFE)
    async def get_expenses(self, params: Dict) -> Dict:
        result = await super().get_expenses(params)
        if not isinstance(result, dict) or result.get("error"):
            return result
        result["provenance"] = build_provenance(
            "get_expenses",
            source="expense_repository:manual_expense_rows",
            definition_version="expense-rows-read-v1",
            period={"scope": "period", "period": params.get("period", "month")},
            detail={"authoritative_finance_v2": False, "date_basis": "server_local_datetime"},
        )
        # No synthetic zero: a missing backend total stays `missing`.
        result["display"] = {"total": money_envelope(result.get("total"))}
        return result

    @risk_level(RiskLevel.WRITE)
    async def create_payment(self, params: Dict) -> Dict:
        """Refuse direct unconfirmed payment writes; confirmed action draft review is mandatory."""
        return {
            "error": "confirmation_required",
            "confirmation_required": True,
            "message": "تسجيل الدفعة يتطلب مراجعة مسودة الإجراء وتأكيدها صراحةً قبل التنفيذ.",
        }
