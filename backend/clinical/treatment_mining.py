"""Deterministic parked-revenue engine (Phase 2 Treatment Mining V1).

Computes recovery candidates without AI, tracks outreach inside
``treatment_recovery_outreach``, and attributes revenue strictly to the
targeted work item (or matching crown/bridge on the same tooth for
``rct_no_crown``) completed or charged within the configured attribution window
(default 30 days, decision E1). Raw ``Payment`` rows are never summed.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models
from backend.clinical.catalog import ProcedureCode
from backend.clinical.legacy_mapping import LEGACY_PROCEDURE_ALLOWLIST
from backend.core.money import as_decimal, quantize_money
from backend.crud.appointment import NON_CONFLICTING_STATUSES
from backend.schemas.treatment_mining import OutreachCreateRequest, OutreachUpdateRequest
from backend.services.clinical_workspace_service import FEATURE_FLAG_CLINICAL_NATIVE_WRITES
from backend.services.feature_service import FeatureFlagService
from backend.services.patient_access_service import (
    ensure_patient_visible,
    visible_patient_ids_query,
)
from backend.services.tenant_time_service import get_tenant_timezone
from backend.services.treatment_mining_flags import FEATURE_FLAG_TREATMENT_MINING
from backend.utils.tenant_time import clinic_local_now_naive

DEFAULT_DAYS_THRESHOLD = 14
DEFAULT_ATTRIBUTION_WINDOW_DAYS = 30

RULE_RCT_NO_CROWN = "rct_no_crown"
RULE_STALE_PLAN_ITEM = "stale_plan_item"
RULE_STARTED_NO_NEXT_VISIT = "started_no_next_visit"
RULE_LEGACY_PENDING = "legacy_pending_treatment"

ALL_RULE_KEYS = (
    RULE_RCT_NO_CROWN,
    RULE_STALE_PLAN_ITEM,
    RULE_STARTED_NO_NEXT_VISIT,
    RULE_LEGACY_PENDING,
)

CROWN_FOLLOWUP_CODES = frozenset(
    {ProcedureCode.PROS_CROWN.value, ProcedureCode.PROS_BRIDGE.value}
)
INACTIVE_WORK_ITEM_STATUSES = frozenset(
    {"cancelled", "entered_in_error", "superseded"}
)
LEGACY_PENDING_STATUSES = (
    "pending",
    "in progress",
    "in_progress",
    "planned",
    "proposed",
)

PROCEDURE_LABELS_AR: dict[str, str] = {
    ProcedureCode.PROS_CROWN.value: "تركيبة / طربوش",
    ProcedureCode.PROS_BRIDGE.value: "جسر ثابت",
    ProcedureCode.ENDO_RCT.value: "علاج عصب",
    ProcedureCode.REST_COMPOSITE.value: "حشو تجميلي",
    ProcedureCode.IMPLANT_FIXTURE.value: "زراعة سن",
    ProcedureCode.IMPLANT_CROWN.value: "تركيبة فوق زراعة",
    ProcedureCode.SURG_EXTRACTION.value: "خلع",
    ProcedureCode.PROS_DENTURE.value: "طقم أسنان",
}

PROCEDURE_LABELS_EN: dict[str, str] = {
    ProcedureCode.PROS_CROWN.value: "Crown Restoration",
    ProcedureCode.PROS_BRIDGE.value: "Fixed Bridge",
    ProcedureCode.ENDO_RCT.value: "Root Canal Treatment",
    ProcedureCode.REST_COMPOSITE.value: "Composite Restoration",
    ProcedureCode.IMPLANT_FIXTURE.value: "Implant Fixture",
    ProcedureCode.IMPLANT_CROWN.value: "Implant Crown",
    ProcedureCode.SURG_EXTRACTION.value: "Extraction",
    ProcedureCode.PROS_DENTURE.value: "Removable Denture",
}

RULE_URGENCY_POINTS: dict[str, int] = {
    RULE_STARTED_NO_NEXT_VISIT: 35,
    RULE_RCT_NO_CROWN: 30,
    RULE_STALE_PLAN_ITEM: 20,
    RULE_LEGACY_PENDING: 15,
}


def resolve_procedure_labels(procedure_code: str | None) -> tuple[str, str]:
    raw = str(procedure_code or "").strip()
    if not raw:
        return ("إجراء علاجي", "Dental Procedure")
    upper = raw.upper()
    ar = PROCEDURE_LABELS_AR.get(upper, raw)
    en = PROCEDURE_LABELS_EN.get(upper, raw)
    return (ar, en)


def compute_candidate_priority_score(
    *,
    rule_key: str,
    days_elapsed: int,
    estimated_value: Decimal,
    has_phone: bool,
    outreach_status: str,
) -> tuple[int, str]:
    """Return (priority_score 0..100, priority_tier 'high'|'medium'|'low')."""
    score = RULE_URGENCY_POINTS.get(rule_key, 15)

    # Recency warmth curve (14-60d converts best; older decays smoothly)
    if days_elapsed <= 30:
        score += 35
    elif days_elapsed <= 60:
        score += 30
    elif days_elapsed <= 90:
        score += 22
    elif days_elapsed <= 180:
        score += 14
    else:
        score += 6

    # Revenue value weight (0..20)
    val = as_decimal(estimated_value)
    if val >= Decimal("3000"):
        score += 20
    elif val >= Decimal("1500"):
        score += 16
    elif val >= Decimal("800"):
        score += 12
    elif val >= Decimal("300"):
        score += 8
    elif val > Decimal("0"):
        score += 4

    # Contactability & outreach freshness (0..10)
    if has_phone:
        score += 6
    if outreach_status == "pending":
        score += 4

    score = max(0, min(100, int(score)))
    tier = "high" if score >= 75 else ("medium" if score >= 50 else "low")
    return score, tier


def _as_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _in_window(
    candidate_dt: datetime | None,
    window_start: datetime,
    window_end: datetime,
) -> bool:
    aware = _as_aware_utc(candidate_dt)
    if aware is None:
        return False
    return window_start <= aware <= window_end


def _extract_tooth_key_from_target(target_key: str | None) -> str | None:
    if not target_key or ":tooth:" not in target_key:
        return None
    tooth_part = target_key.split(":tooth:", 1)[1].strip()
    return tooth_part or None


def _fmt_money(amount: Decimal | None) -> str:
    return str(quantize_money(as_decimal(amount or Decimal("0.00"))))


def _empty_summary(days_threshold: int, attribution_window_days: int) -> dict[str, Any]:
    return {
        "enabled": False,
        "mode": "off",
        "is_approximate": False,
        "days_threshold": days_threshold,
        "attribution_window_days": attribution_window_days,
        "parked_value_egp": "0.00",
        "patients_count": 0,
        "candidates_count": 0,
        "contacted_count": 0,
        "booked_count": 0,
        "converted_count": 0,
        "attributed_revenue_egp": "0.00",
        "by_rule": {
            key: {"count": 0, "parked_value_egp": "0.00"} for key in ALL_RULE_KEYS
        },
    }


def _serialize_outreach(row: models.TreatmentRecoveryOutreach) -> dict[str, Any]:
    return {
        "id": row.id,
        "patient_id": row.patient_id,
        "work_item_id": row.work_item_id,
        "legacy_treatment_id": row.legacy_treatment_id,
        "rule_key": row.rule_key,
        "target_key": row.target_key,
        "estimated_value": _fmt_money(row.estimated_value),
        "status": row.status,
        "contacted_at": _as_aware_utc(row.contacted_at).isoformat() if row.contacted_at else None,
        "booked_at": _as_aware_utc(row.booked_at).isoformat() if row.booked_at else None,
        "converted_at": _as_aware_utc(row.converted_at).isoformat() if row.converted_at else None,
        "converted_amount": _fmt_money(row.converted_amount) if row.converted_amount is not None else None,
        "dismissed_at": _as_aware_utc(row.dismissed_at).isoformat() if row.dismissed_at else None,
        "notes": row.notes,
    }


_LEGACY_NAME_LOWER_TO_CANONICAL: dict[str, str] = {
    name.strip().lower(): canon for name, canon in LEGACY_PROCEDURE_ALLOWLIST.items()
}


class _PriceResolver:
    """Request-local bulk-preloaded procedure price resolver (zero per-candidate SQL)."""

    def __init__(self, db: AsyncSession, tenant_id: int) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self._preloaded = False
        self._patient_price_list_ids: dict[int, int | None] = {}
        self._clinic_default_list_id: int | None = None
        self._price_list_items: dict[tuple[int, int], Decimal] = {}
        self._procs_by_code: dict[str, list[models.Procedure]] = defaultdict(list)
        self._procs_by_name_lower: dict[str, list[models.Procedure]] = defaultdict(list)
        self._procs_by_canonical: dict[str, list[models.Procedure]] = defaultdict(list)
        self._cache: dict[tuple[int, str], Decimal] = {}

    async def preload(self, patient_price_list_ids: dict[int, int | None]) -> None:
        self._patient_price_list_ids = dict(patient_price_list_ids)

        # 1. Clinic active default price list + all relevant price list items (single query)
        patient_list_ids = sorted(
            {
                int(pl_id)
                for pl_id in self._patient_price_list_ids.values()
                if pl_id is not None
            }
        )
        default_filter = and_(
            models.PriceList.is_default == True,  # noqa: E712
            models.PriceList.is_active == True,  # noqa: E712
        )
        pl_where = (
            or_(default_filter, models.PriceList.id.in_(patient_list_ids))
            if patient_list_ids
            else default_filter
        )
        stmt_lists_and_items = (
            select(
                models.PriceList.id,
                models.PriceList.is_default,
                models.PriceList.is_active,
                models.PriceListItem,
            )
            .outerjoin(
                models.PriceListItem,
                models.PriceListItem.price_list_id == models.PriceList.id,
            )
            .where(models.PriceList.tenant_id == self.tenant_id, pl_where)
            .order_by(models.PriceList.id.asc())
        )
        self._clinic_default_list_id = None
        self._price_list_items.clear()
        for pl_id, is_default, is_active, pli in (
            await self.db.execute(stmt_lists_and_items)
        ).all():
            if is_default and is_active and self._clinic_default_list_id is None:
                self._clinic_default_list_id = int(pl_id)
            if pli is not None and pli.procedure_id is not None:
                self._price_list_items[(int(pl_id), int(pli.procedure_id))] = as_decimal(
                    pli.final_price
                )

        # 2. All tenant + global procedures joined with clinic chart style mappings (single query)
        stmt_procs_and_styles = (
            select(models.Procedure, models.ProcedureChartStyle.template)
            .outerjoin(
                models.ProcedureChartStyle,
                and_(
                    models.ProcedureChartStyle.tenant_id == self.tenant_id,
                    func.lower(models.ProcedureChartStyle.procedure_name)
                    == func.lower(models.Procedure.name),
                ),
            )
            .where(
                or_(
                    models.Procedure.tenant_id == self.tenant_id,
                    models.Procedure.tenant_id.is_(None),
                )
            )
            .order_by(models.Procedure.tenant_id.is_(None), models.Procedure.id.asc())
        )

        self._procs_by_code.clear()
        self._procs_by_name_lower.clear()
        self._procs_by_canonical.clear()
        self._cache.clear()

        seen_proc_ids: set[int] = set()
        for proc, template in (await self.db.execute(stmt_procs_and_styles)).all():
            if proc.id in seen_proc_ids:
                continue
            seen_proc_ids.add(proc.id)
            code_key = str(proc.code or "").strip().upper()
            if code_key:
                self._procs_by_code[code_key].append(proc)
            name_clean = str(proc.name or "").strip()
            name_lower = name_clean.lower()
            if name_lower:
                self._procs_by_name_lower[name_lower].append(proc)
            clean_tpl = str(template or "").strip().upper()
            style_canon = (
                clean_tpl if clean_tpl and clean_tpl not in {"NONE", "MARKER"} else None
            )
            canon = (
                LEGACY_PROCEDURE_ALLOWLIST.get(name_clean)
                or _LEGACY_NAME_LOWER_TO_CANONICAL.get(name_lower)
                or style_canon
            )
            if canon:
                self._procs_by_canonical[canon.upper()].append(proc)

        self._preloaded = True

    async def resolve(self, patient_id: int, code: str | None) -> Decimal:
        clean = str(code or "").strip()
        if not clean:
            return Decimal("0.00")
        cache_key = (patient_id, clean.upper())
        if cache_key in self._cache:
            return self._cache[cache_key]

        if not self._preloaded:
            await self.preload({})

        upper_clean = clean.upper()
        lower_clean = clean.lower()

        candidates: list[models.Procedure] = []
        seen_ids: set[int] = set()

        def _append_all(items: list[models.Procedure] | tuple[models.Procedure, ...]) -> None:
            for proc in items:
                if proc.id not in seen_ids:
                    seen_ids.add(proc.id)
                    candidates.append(proc)

        _append_all(self._procs_by_code.get(upper_clean, ()))
        _append_all(self._procs_by_name_lower.get(lower_clean, ()))
        _append_all(self._procs_by_canonical.get(upper_clean, ()))
        mapped_canon = _LEGACY_NAME_LOWER_TO_CANONICAL.get(lower_clean)
        if mapped_canon:
            _append_all(self._procs_by_canonical.get(mapped_canon.upper(), ()))

        patient_list_id = self._patient_price_list_ids.get(patient_id)
        clinic_list_id = self._clinic_default_list_id

        resolved = Decimal("0.00")
        for proc in candidates:
            fee: Decimal | None = None
            if patient_list_id is not None:
                fee = self._price_list_items.get((int(patient_list_id), int(proc.id)))
            if (
                fee is None
                and clinic_list_id is not None
                and clinic_list_id != patient_list_id
            ):
                fee = self._price_list_items.get((int(clinic_list_id), int(proc.id)))
            if fee is None and proc.price is not None:
                fee = as_decimal(proc.price)
            if fee is not None:
                quantized = quantize_money(fee)
                if quantized > Decimal("0.00"):
                    resolved = quantized
                    break

        self._cache[cache_key] = resolved
        return resolved


async def _patients_with_future_appointments(
    db: AsyncSession,
    tenant_id: int,
    *,
    now_local: datetime,
) -> set[int]:
    stmt = (
        select(models.Appointment.patient_id)
        .join(models.Patient, models.Appointment.patient_id == models.Patient.id)
        .where(
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            or_(
                models.Appointment.tenant_id == tenant_id,
                models.Appointment.tenant_id.is_(None),
            ),
            models.Appointment.is_deleted == False,  # noqa: E712
            models.Appointment.date_time >= now_local,
            func.coalesce(func.lower(models.Appointment.status), "").notin_(
                NON_CONFLICTING_STATUSES
            ),
        )
        .distinct()
    )
    return {int(pid) for pid in (await db.execute(stmt)).scalars().all() if pid is not None}


async def _sync_outreach_conversions(
    db: AsyncSession,
    *,
    tenant_id: int,
    outreach_rows: list[models.TreatmentRecoveryOutreach],
    patients_with_future_appt: set[int],
    attribution_window_days: int,
    now_utc: datetime,
) -> None:
    """Reconcile contacted/booked outreach rows strictly against targeted work items."""
    check_rows = [
        row
        for row in outreach_rows
        if row.status in {"contacted", "booked"} and row.contacted_at is not None
    ]
    if not check_rows:
        return

    patient_ids = sorted({row.patient_id for row in check_rows})
    wi_ids = sorted({row.work_item_id for row in check_rows if row.work_item_id is not None})
    tr_ids = sorted(
        {row.legacy_treatment_id for row in check_rows if row.legacy_treatment_id is not None}
    )

    wi_by_id: dict[int, models.ClinicalWorkItem] = {}
    if wi_ids:
        stmt_wi = select(models.ClinicalWorkItem).where(
            models.ClinicalWorkItem.tenant_id == tenant_id,
            models.ClinicalWorkItem.id.in_(wi_ids),
        )
        wi_by_id = {wi.id: wi for wi in (await db.execute(stmt_wi)).scalars().all()}

    crown_items_by_patient_tooth: dict[tuple[int, str], list[models.ClinicalWorkItem]] = defaultdict(list)
    if any(row.rule_key == RULE_RCT_NO_CROWN for row in check_rows):
        stmt_crowns = (
            select(models.ClinicalWorkItem)
            .options(selectinload(models.ClinicalWorkItem.targets))
            .where(
                models.ClinicalWorkItem.tenant_id == tenant_id,
                models.ClinicalWorkItem.patient_id.in_(patient_ids),
                models.ClinicalWorkItem.kind == "procedure",
                models.ClinicalWorkItem.code.in_(CROWN_FOLLOWUP_CODES),
                models.ClinicalWorkItem.status.notin_(INACTIVE_WORK_ITEM_STATUSES),
            )
        )
        for cwi in (await db.execute(stmt_crowns)).scalars().all():
            for target in cwi.targets or []:
                crown_items_by_patient_tooth[(cwi.patient_id, target.tooth_key)].append(cwi)

    all_charge_wi_ids = set(wi_ids)
    for items in crown_items_by_patient_tooth.values():
        for cwi in items:
            all_charge_wi_ids.add(cwi.id)

    charges_by_wi: dict[int, list[models.ClinicalCharge]] = defaultdict(list)
    if all_charge_wi_ids:
        stmt_charges = select(models.ClinicalCharge).where(
            models.ClinicalCharge.tenant_id == tenant_id,
            models.ClinicalCharge.work_item_id.in_(sorted(all_charge_wi_ids)),
            models.ClinicalCharge.status.in_(("pending", "invoiced")),
        )
        for charge in (await db.execute(stmt_charges)).scalars().all():
            charges_by_wi[charge.work_item_id].append(charge)

    tr_by_id: dict[int, models.Treatment] = {}
    if tr_ids:
        stmt_tr = select(models.Treatment).where(
            models.Treatment.tenant_id == tenant_id,
            models.Treatment.id.in_(tr_ids),
            models.Treatment.is_deleted == False,  # noqa: E712
        )
        tr_by_id = {tr.id: tr for tr in (await db.execute(stmt_tr)).scalars().all()}

    mutated = False
    for row in check_rows:
        contacted_utc = _as_aware_utc(row.contacted_at)
        if contacted_utc is None:
            continue
        window_end = contacted_utc + timedelta(days=attribution_window_days)

        matched_at: datetime | None = None
        matched_amount: Decimal | None = None

        if row.rule_key == RULE_RCT_NO_CROWN:
            tooth_key = _extract_tooth_key_from_target(row.target_key)
            candidates = (
                crown_items_by_patient_tooth.get((row.patient_id, tooth_key), [])
                if tooth_key
                else []
            )
            for cwi in candidates:
                for charge in charges_by_wi.get(cwi.id, []):
                    if _in_window(charge.created_at, contacted_utc, window_end):
                        matched_at = _as_aware_utc(charge.created_at)
                        matched_amount = max(
                            Decimal("0.00"),
                            as_decimal(charge.amount) - as_decimal(charge.discount),
                        )
                        break
                if matched_at is not None:
                    break
                if cwi.status == "completed" and _in_window(
                    cwi.updated_at, contacted_utc, window_end
                ):
                    matched_at = _as_aware_utc(cwi.updated_at)
                    matched_amount = as_decimal(row.estimated_value)
                    break
        elif row.work_item_id is not None:
            for charge in charges_by_wi.get(row.work_item_id, []):
                if _in_window(charge.created_at, contacted_utc, window_end):
                    matched_at = _as_aware_utc(charge.created_at)
                    matched_amount = max(
                        Decimal("0.00"),
                        as_decimal(charge.amount) - as_decimal(charge.discount),
                    )
                    break
            if matched_at is None:
                wi = wi_by_id.get(row.work_item_id)
                if (
                    wi is not None
                    and wi.status == "completed"
                    and _in_window(wi.updated_at, contacted_utc, window_end)
                ):
                    matched_at = _as_aware_utc(wi.updated_at)
                    matched_amount = as_decimal(row.estimated_value)
        elif row.legacy_treatment_id is not None:
            tr = tr_by_id.get(row.legacy_treatment_id)
            if (
                tr is not None
                and str(tr.status or "").strip().lower() == "done"
                and _in_window(tr.date, contacted_utc, window_end)
            ):
                matched_at = _as_aware_utc(tr.date)
                matched_amount = max(
                    Decimal("0.00"),
                    as_decimal(tr.cost) - as_decimal(tr.discount),
                )

        if matched_at is not None:
            row.status = "converted"
            row.converted_at = matched_at
            row.converted_amount = quantize_money(matched_amount or Decimal("0.00"))
            mutated = True
        elif row.status == "contacted" and row.patient_id in patients_with_future_appt:
            row.status = "booked"
            row.booked_at = now_utc
            mutated = True

    if mutated:
        await db.commit()


async def _resolve_mining_flags(
    db: AsyncSession,
    tenant_id: int,
) -> tuple[bool, bool]:
    """Batch-resolve treatment_mining and clinical_vnext_native_writes in 1-2 queries."""
    keys = (FEATURE_FLAG_TREATMENT_MINING, FEATURE_FLAG_CLINICAL_NATIVE_WRITES)
    overrides_stmt = select(
        models.TenantFeature.feature_key,
        models.TenantFeature.is_enabled,
    ).where(
        models.TenantFeature.tenant_id == tenant_id,
        models.TenantFeature.feature_key.in_(keys),
    )
    resolved: dict[str, bool] = {
        str(k): bool(v) for k, v in (await db.execute(overrides_stmt)).all()
    }
    missing = [k for k in keys if k not in resolved]
    if missing:
        flags_stmt = select(
            models.FeatureFlag.key,
            models.FeatureFlag.is_global_enabled,
            models.FeatureFlag.rollout_percentage,
        ).where(models.FeatureFlag.key.in_(missing))
        flags_by_key = {
            str(k): (bool(is_global), int(rollout or 0))
            for k, is_global, rollout in (await db.execute(flags_stmt)).all()
        }
        for key in missing:
            flag_meta = flags_by_key.get(key)
            if not flag_meta or not flag_meta[0]:
                resolved[key] = False
            else:
                rollout_pct = flag_meta[1]
                if 0 < rollout_pct < 100:
                    resolved[key] = (tenant_id % 100) < rollout_pct
                else:
                    resolved[key] = True
    return resolved[FEATURE_FLAG_TREATMENT_MINING], resolved[FEATURE_FLAG_CLINICAL_NATIVE_WRITES]


async def evaluate_treatment_mining(
    db: AsyncSession,
    current_user: models.User,
    *,
    days_threshold: int = DEFAULT_DAYS_THRESHOLD,
    attribution_window_days: int = DEFAULT_ATTRIBUTION_WINDOW_DAYS,
    rule_key: str | None = None,
    status_filter: str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compute parked-revenue summary and candidate list for the current user."""
    if current_user.tenant_id is None:
        return {
            "summary": _empty_summary(days_threshold, attribution_window_days),
            "candidates": [],
        }

    tenant_id = current_user.tenant_id
    enabled, vnext_enabled = await _resolve_mining_flags(db, tenant_id)
    if not enabled:
        return {
            "summary": _empty_summary(days_threshold, attribution_window_days),
            "candidates": [],
        }

    now_aware = _as_aware_utc(now_utc) or datetime.now(timezone.utc)
    cutoff_utc = now_aware - timedelta(days=days_threshold)
    cutoff_naive = cutoff_utc.replace(tzinfo=None)
    tz_name = await get_tenant_timezone(db, tenant_id)
    now_local = clinic_local_now_naive(tz_name, now_utc=now_aware)

    # Admin/non-doctor roles see all non-deleted tenant patients; avoid redundant semi-join subquery.
    visible_ids_subq = (
        await visible_patient_ids_query(db, current_user)
        if current_user.role == "doctor"
        else None
    )
    patients_with_future_appt = await _patients_with_future_appointments(
        db, tenant_id, now_local=now_local
    )

    outreach_filters = [
        models.TreatmentRecoveryOutreach.tenant_id == tenant_id,
        models.Patient.tenant_id == tenant_id,
        models.Patient.is_deleted == False,  # noqa: E712
    ]
    if visible_ids_subq is not None:
        outreach_filters.append(models.Patient.id.in_(visible_ids_subq))

    outreach_stmt = (
        select(models.TreatmentRecoveryOutreach)
        .join(models.Patient, models.TreatmentRecoveryOutreach.patient_id == models.Patient.id)
        .where(*outreach_filters)
        .order_by(models.TreatmentRecoveryOutreach.id.desc())
    )
    outreach_rows = (await db.execute(outreach_stmt)).scalars().all()
    await _sync_outreach_conversions(
        db,
        tenant_id=tenant_id,
        outreach_rows=outreach_rows,
        patients_with_future_appt=patients_with_future_appt,
        attribution_window_days=attribution_window_days,
        now_utc=now_aware,
    )

    latest_outreach: dict[tuple[str, str], models.TreatmentRecoveryOutreach] = {}
    for row in outreach_rows:
        key = (row.rule_key, row.target_key)
        if key not in latest_outreach:
            latest_outreach[key] = row

    price_resolver = _PriceResolver(db, tenant_id)
    raw_candidates: list[dict[str, Any]] = []

    if vnext_enabled:
        mode = "vnext"
        is_approximate = False

        # Single consolidated query for Crown/Bridge targets + Rules 1, 2, 3a (replaces 8 queries).
        wi_filters = [
            models.ClinicalWorkItem.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.ClinicalWorkItem.kind == "procedure",
            or_(
                and_(
                    models.ClinicalWorkItem.code.in_(CROWN_FOLLOWUP_CODES),
                    models.ClinicalWorkItem.status.notin_(INACTIVE_WORK_ITEM_STATUSES),
                ),
                and_(
                    models.ClinicalWorkItem.code == ProcedureCode.ENDO_RCT.value,
                    models.ClinicalWorkItem.status == "completed",
                ),
                models.ClinicalWorkItem.status.in_(("proposed", "planned", "active")),
            ),
        ]
        if visible_ids_subq is not None:
            wi_filters.append(models.Patient.id.in_(visible_ids_subq))

        wi_stmt = (
            select(
                models.ClinicalWorkItem,
                models.Patient,
                models.ClinicalWorkItemTarget.tooth_key,
            )
            .join(models.Patient, models.ClinicalWorkItem.patient_id == models.Patient.id)
            .outerjoin(
                models.ClinicalWorkItemTarget,
                models.ClinicalWorkItemTarget.work_item_id == models.ClinicalWorkItem.id,
            )
            .where(*wi_filters)
            .order_by(models.ClinicalWorkItem.id.asc(), models.ClinicalWorkItemTarget.id.asc())
        )
        wi_records: dict[int, tuple[models.ClinicalWorkItem, models.Patient, list[str]]] = {}
        for wi, patient, tooth_key in (await db.execute(wi_stmt)).all():
            rec = wi_records.get(wi.id)
            if rec is None:
                rec = (wi, patient, [])
                wi_records[wi.id] = rec
            if tooth_key:
                rec[2].append(tooth_key)

        patients_tooth_has_crown: set[tuple[int, str]] = set()
        rct_records: list[tuple[models.ClinicalWorkItem, models.Patient, list[str]]] = []
        stale_records: list[tuple[models.ClinicalWorkItem, models.Patient, list[str]]] = []
        active_records: list[tuple[models.ClinicalWorkItem, models.Patient, list[str]]] = []

        for wi, patient, tooth_keys in wi_records.values():
            if wi.code in CROWN_FOLLOWUP_CODES and wi.status not in INACTIVE_WORK_ITEM_STATUSES:
                for tk in tooth_keys:
                    patients_tooth_has_crown.add((wi.patient_id, tk))
            if wi.code == ProcedureCode.ENDO_RCT.value and wi.status == "completed":
                rct_records.append((wi, patient, tooth_keys))
            if wi.status in ("proposed", "planned"):
                stale_records.append((wi, patient, tooth_keys))
            elif wi.status == "active":
                active_records.append((wi, patient, tooth_keys))

        # Rule 3b: Open NextVisitRequest rows not already emitted via active work item.
        nvr_filters = [
            models.NextVisitRequest.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.NextVisitRequest.status == "requested",
        ]
        if visible_ids_subq is not None:
            nvr_filters.append(models.Patient.id.in_(visible_ids_subq))

        nvr_stmt = (
            select(models.NextVisitRequest, models.Patient, models.ClinicalWorkItem)
            .join(models.Patient, models.NextVisitRequest.patient_id == models.Patient.id)
            .outerjoin(
                models.ClinicalWorkItem,
                models.NextVisitRequest.work_item_id == models.ClinicalWorkItem.id,
            )
            .where(*nvr_filters)
        )
        nvr_rows = (await db.execute(nvr_stmt)).all()

        patient_price_list_ids: dict[int, int | None] = {}
        for _, patient, _ in rct_records:
            patient_price_list_ids[patient.id] = patient.default_price_list_id
        for _, patient, _ in stale_records:
            patient_price_list_ids[patient.id] = patient.default_price_list_id
        for _, patient, _ in active_records:
            patient_price_list_ids[patient.id] = patient.default_price_list_id
        for _, patient, _ in nvr_rows:
            patient_price_list_ids[patient.id] = patient.default_price_list_id

        if patient_price_list_ids:
            await price_resolver.preload(patient_price_list_ids)

        for wi, patient, tooth_keys in rct_records:
            updated_utc = _as_aware_utc(wi.updated_at)
            if updated_utc is None or updated_utc > cutoff_utc:
                continue
            if patient.id in patients_with_future_appt:
                continue
            seen_teeth: set[str] = set()
            for tk in tooth_keys:
                if tk in seen_teeth:
                    continue
                seen_teeth.add(tk)
                if (patient.id, tk) in patients_tooth_has_crown:
                    continue
                est = await price_resolver.resolve(patient.id, ProcedureCode.PROS_CROWN.value)
                raw_candidates.append(
                    {
                        "rule_key": RULE_RCT_NO_CROWN,
                        "target_key": f"wi:{wi.id}:tooth:{tk}",
                        "patient_id": patient.id,
                        "patient_name": patient.name,
                        "patient_phone": patient.phone,
                        "work_item_id": wi.id,
                        "legacy_treatment_id": None,
                        "procedure_code": ProcedureCode.PROS_CROWN.value,
                        "tooth_key": tk,
                        "days_elapsed": max(0, (now_aware - updated_utc).days),
                        "estimated_value_decimal": est,
                        "is_approximate": False,
                    }
                )

        for wi, patient, tooth_keys in stale_records:
            updated_utc = _as_aware_utc(wi.updated_at)
            if updated_utc is None or updated_utc > cutoff_utc:
                continue
            tooth_key = tooth_keys[0] if tooth_keys else None
            est = await price_resolver.resolve(patient.id, wi.code)
            raw_candidates.append(
                {
                    "rule_key": RULE_STALE_PLAN_ITEM,
                    "target_key": f"wi:{wi.id}",
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "work_item_id": wi.id,
                    "legacy_treatment_id": None,
                    "procedure_code": wi.code,
                    "tooth_key": tooth_key,
                    "days_elapsed": max(0, (now_aware - updated_utc).days),
                    "estimated_value_decimal": est,
                    "is_approximate": False,
                }
            )

        emitted_active_wi_ids: set[int] = set()
        for wi, patient, tooth_keys in active_records:
            updated_utc = _as_aware_utc(wi.updated_at)
            if updated_utc is None or updated_utc > cutoff_utc:
                continue
            if patient.id in patients_with_future_appt:
                continue
            emitted_active_wi_ids.add(wi.id)
            tooth_key = tooth_keys[0] if tooth_keys else None
            est = await price_resolver.resolve(patient.id, wi.code)
            raw_candidates.append(
                {
                    "rule_key": RULE_STARTED_NO_NEXT_VISIT,
                    "target_key": f"wi:{wi.id}",
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "work_item_id": wi.id,
                    "legacy_treatment_id": None,
                    "procedure_code": wi.code,
                    "tooth_key": tooth_key,
                    "days_elapsed": max(0, (now_aware - updated_utc).days),
                    "estimated_value_decimal": est,
                    "is_approximate": False,
                }
            )

        for nvr, patient, linked_wi in nvr_rows:
            created_utc = _as_aware_utc(nvr.created_at)
            if created_utc is None or created_utc > cutoff_utc:
                continue
            if patient.id in patients_with_future_appt:
                continue
            if nvr.work_item_id is not None and nvr.work_item_id in emitted_active_wi_ids:
                continue
            proc_code = linked_wi.code if linked_wi is not None else nvr.reason
            est = (
                await price_resolver.resolve(patient.id, linked_wi.code)
                if linked_wi is not None
                else Decimal("0.00")
            )
            raw_candidates.append(
                {
                    "rule_key": RULE_STARTED_NO_NEXT_VISIT,
                    "target_key": f"nvr:{nvr.id}",
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "work_item_id": nvr.work_item_id,
                    "legacy_treatment_id": None,
                    "procedure_code": proc_code,
                    "tooth_key": None,
                    "days_elapsed": max(0, (now_aware - created_utc).days),
                    "estimated_value_decimal": est,
                    "is_approximate": False,
                }
            )
    else:
        mode = "legacy_fallback"
        is_approximate = True
        legacy_filters = [
            models.Treatment.tenant_id == tenant_id,
            models.Patient.tenant_id == tenant_id,
            models.Patient.is_deleted == False,  # noqa: E712
            models.Treatment.is_deleted == False,  # noqa: E712
            models.Treatment.date <= cutoff_naive,
            func.coalesce(func.lower(models.Treatment.status), "").in_(
                LEGACY_PENDING_STATUSES
            ),
        ]
        if visible_ids_subq is not None:
            legacy_filters.append(models.Patient.id.in_(visible_ids_subq))

        legacy_stmt = (
            select(models.Treatment, models.Patient)
            .join(models.Patient, models.Treatment.patient_id == models.Patient.id)
            .where(*legacy_filters)
        )
        for tr, patient in (await db.execute(legacy_stmt)).all():
            if patient.id in patients_with_future_appt:
                continue
            tr_dt = _as_aware_utc(tr.date)
            est = quantize_money(
                max(Decimal("0.00"), as_decimal(tr.cost) - as_decimal(tr.discount))
            )
            raw_candidates.append(
                {
                    "rule_key": RULE_LEGACY_PENDING,
                    "target_key": f"tr:{tr.id}",
                    "patient_id": patient.id,
                    "patient_name": patient.name,
                    "patient_phone": patient.phone,
                    "work_item_id": None,
                    "legacy_treatment_id": tr.id,
                    "procedure_code": tr.procedure or tr.diagnosis or "",
                    "tooth_key": tr.tooth_numbers or (str(tr.tooth_number) if tr.tooth_number is not None else None),
                    "days_elapsed": max(0, (now_aware - tr_dt).days) if tr_dt else 0,
                    "estimated_value_decimal": est,
                    "is_approximate": True,
                }
            )

    parked_total = Decimal("0.00")
    active_patient_ids: set[int] = set()
    active_count = 0
    by_rule_counts: dict[str, int] = defaultdict(int)
    by_rule_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    enriched: list[dict[str, Any]] = []

    for item in raw_candidates:
        est_dec = item.pop("estimated_value_decimal")
        outreach = latest_outreach.get((item["rule_key"], item["target_key"]))
        outreach_status = outreach.status if outreach is not None else "pending"
        is_active = outreach_status not in {"dismissed", "converted"}

        if is_active:
            parked_total += est_dec
            active_patient_ids.add(item["patient_id"])
            active_count += 1
            by_rule_counts[item["rule_key"]] += 1
            by_rule_totals[item["rule_key"]] += est_dec

        label_ar, label_en = resolve_procedure_labels(item.get("procedure_code"))
        priority_score, priority_tier = compute_candidate_priority_score(
            rule_key=item["rule_key"],
            days_elapsed=item["days_elapsed"],
            estimated_value=est_dec,
            has_phone=bool((item.get("patient_phone") or "").strip()),
            outreach_status=outreach_status,
        )

        enriched.append(
            {
                **item,
                "procedure_label_ar": label_ar,
                "procedure_label_en": label_en,
                "priority_score": priority_score,
                "priority_tier": priority_tier,
                "estimated_value": _fmt_money(est_dec),
                "outreach_status": outreach_status,
                "outreach": _serialize_outreach(outreach) if outreach is not None else None,
            }
        )

    contacted_count = sum(1 for r in outreach_rows if r.contacted_at is not None)
    booked_count = sum(1 for r in outreach_rows if r.status == "booked")
    converted_count = sum(1 for r in outreach_rows if r.status == "converted")
    attributed_total = sum(
        (as_decimal(r.converted_amount) for r in outreach_rows if r.status == "converted"),
        Decimal("0.00"),
    )

    summary = {
        "enabled": True,
        "mode": mode,
        "is_approximate": is_approximate,
        "days_threshold": days_threshold,
        "attribution_window_days": attribution_window_days,
        "parked_value_egp": _fmt_money(parked_total),
        "patients_count": len(active_patient_ids),
        "candidates_count": active_count,
        "contacted_count": contacted_count,
        "booked_count": booked_count,
        "converted_count": converted_count,
        "attributed_revenue_egp": _fmt_money(attributed_total),
        "by_rule": {
            key: {
                "count": by_rule_counts[key],
                "parked_value_egp": _fmt_money(by_rule_totals[key]),
            }
            for key in ALL_RULE_KEYS
        },
    }

    filtered = enriched
    if rule_key:
        filtered = [c for c in filtered if c["rule_key"] == rule_key]
    if status_filter == "active":
        filtered = [
            c for c in filtered if c["outreach_status"] not in {"dismissed", "converted"}
        ]
    elif status_filter:
        filtered = [c for c in filtered if c["outreach_status"] == status_filter]

    filtered.sort(
        key=lambda c: (-c["priority_score"], -float(c["estimated_value"]), c["days_elapsed"], c["patient_id"])
    )
    return {"summary": summary, "candidates": filtered}


async def _ensure_mining_enabled(db: AsyncSession, tenant_id: int | None) -> int:
    if tenant_id is None:
        raise HTTPException(status_code=404, detail="Treatment mining is disabled")
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_TREATMENT_MINING, tenant_id
    )
    if not enabled:
        raise HTTPException(status_code=404, detail="Treatment mining is disabled")
    return tenant_id


async def record_outreach(
    db: AsyncSession,
    current_user: models.User,
    payload: OutreachCreateRequest,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create or update a non-converted outreach row for a targeted work item."""
    tenant_id = await _ensure_mining_enabled(db, current_user.tenant_id)
    await ensure_patient_visible(db, current_user, payload.patient_id)

    if payload.work_item_id is not None:
        wi = (
            await db.execute(
                select(models.ClinicalWorkItem).where(
                    models.ClinicalWorkItem.id == payload.work_item_id,
                    models.ClinicalWorkItem.tenant_id == tenant_id,
                    models.ClinicalWorkItem.patient_id == payload.patient_id,
                )
            )
        ).scalars().first()
        if not wi:
            raise HTTPException(status_code=404, detail="Work item not found")

    if payload.legacy_treatment_id is not None:
        tr = (
            await db.execute(
                select(models.Treatment).where(
                    models.Treatment.id == payload.legacy_treatment_id,
                    models.Treatment.tenant_id == tenant_id,
                    models.Treatment.patient_id == payload.patient_id,
                    models.Treatment.is_deleted == False,  # noqa: E712
                )
            )
        ).scalars().first()
        if not tr:
            raise HTTPException(status_code=404, detail="Treatment not found")

    now_aware = _as_aware_utc(now_utc) or datetime.now(timezone.utc)
    existing = (
        await db.execute(
            select(models.TreatmentRecoveryOutreach)
            .where(
                models.TreatmentRecoveryOutreach.tenant_id == tenant_id,
                models.TreatmentRecoveryOutreach.patient_id == payload.patient_id,
                models.TreatmentRecoveryOutreach.rule_key == payload.rule_key,
                models.TreatmentRecoveryOutreach.target_key == payload.target_key,
                models.TreatmentRecoveryOutreach.status != "converted",
            )
            .order_by(models.TreatmentRecoveryOutreach.id.desc())
        )
    ).scalars().first()

    if existing is None:
        row = models.TreatmentRecoveryOutreach(
            tenant_id=tenant_id,
            patient_id=payload.patient_id,
            work_item_id=payload.work_item_id,
            legacy_treatment_id=payload.legacy_treatment_id,
            rule_key=payload.rule_key,
            target_key=payload.target_key,
            estimated_value=quantize_money(as_decimal(payload.estimated_value)),
            status=payload.status,
            notes=payload.notes,
        )
        db.add(row)
    else:
        row = existing
        row.estimated_value = quantize_money(as_decimal(payload.estimated_value))
        row.status = payload.status
        if payload.notes is not None:
            row.notes = payload.notes

    if payload.status == "contacted":
        row.contacted_at = row.contacted_at or now_aware
        row.contacted_by_user_id = row.contacted_by_user_id or current_user.id
        row.dismissed_at = None
    elif payload.status == "booked":
        row.booked_at = row.booked_at or now_aware
        row.dismissed_at = None
    elif payload.status == "dismissed":
        row.dismissed_at = now_aware

    await db.commit()
    await db.refresh(row)
    return _serialize_outreach(row)


async def update_outreach(
    db: AsyncSession,
    current_user: models.User,
    outreach_id: int,
    payload: OutreachUpdateRequest,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Update status/notes on an existing outreach tracking row."""
    tenant_id = await _ensure_mining_enabled(db, current_user.tenant_id)
    row = (
        await db.execute(
            select(models.TreatmentRecoveryOutreach).where(
                models.TreatmentRecoveryOutreach.id == outreach_id,
                models.TreatmentRecoveryOutreach.tenant_id == tenant_id,
            )
        )
    ).scalars().first()
    if not row:
        raise HTTPException(status_code=404, detail="Outreach record not found")
    await ensure_patient_visible(db, current_user, row.patient_id, detail="Outreach record not found")

    now_aware = _as_aware_utc(now_utc) or datetime.now(timezone.utc)
    if payload.status is not None:
        row.status = payload.status
        if payload.status == "contacted":
            row.contacted_at = row.contacted_at or now_aware
            row.contacted_by_user_id = row.contacted_by_user_id or current_user.id
            row.dismissed_at = None
        elif payload.status == "booked":
            row.booked_at = row.booked_at or now_aware
            row.dismissed_at = None
        elif payload.status == "dismissed":
            row.dismissed_at = now_aware
    if payload.notes is not None:
        row.notes = payload.notes

    await db.commit()
    await db.refresh(row)
    return _serialize_outreach(row)
