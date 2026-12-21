"""Phase 4B shareable treatment-plan link service with strict minimization and HMAC audit.

Security controls:
- High-entropy tokens (`secrets.token_urlsafe(32)`), stored strictly as SHA-256 digest.
- Server-keyed HMAC-SHA256 for client IP (secret outside DB; never a plain hash).
- Pre-auth token lookup uses the isolated `system_session_scope()` ONLY to read
  `(id, tenant_id, revoked_at, expires_at)` by `token_hash`, then immediately rebinds
  the request session to `tenant_id` so all reads and writes run under FORCE RLS.
- Strict data minimization: first name only, clinic name/logo/doctor, procedure names,
  tooth keys, cost, and optional active installment schedule. Zero phone, last name,
  medical history, diagnoses, internal notes, or X-ray URLs.
- `approved_snapshot_hash` freezes the presented plan/schedule snapshot at approval.
- Optional phone last-4 gate with 5-attempt / 15-minute lockout.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import os
import secrets
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend import models
from backend.core.money import as_decimal, quantize_money
from backend.core.tenancy import (
    clear_tenant_context,
    set_current_tenant_id,
    set_super_admin_bypass,
)
from backend.database import rebind_session_tenant, system_session_scope
from backend.services.feature_service import FeatureFlagService
from backend.services.patient_access_service import ensure_patient_visible
from backend.services.plan_share_flags import FEATURE_FLAG_PLAN_SHARE_LINKS
from backend.services.treatment_plan_service import ESTIMATE_CURRENCY, TreatmentPlanService

GATE_MAX_FAILED_ATTEMPTS = 5
GATE_LOCKOUT_MINUTES = 15
_PROCESS_EPHEMERAL_HMAC_KEY = secrets.token_bytes(32)


def hash_share_token(raw_token: str) -> str:
    return hashlib.sha256(str(raw_token or "").encode("utf-8")).hexdigest()


def hmac_client_ip(raw_ip: str | None) -> str:
    """Compute a server-keyed HMAC-SHA256 digest of a client IP."""
    secret = os.getenv("PLAN_SHARE_IP_HMAC_SECRET") or os.getenv("SECRET_KEY")
    if secret:
        key = hmac.new(
            secret.encode("utf-8"),
            b"dentix:plan-share:ip-hmac:v1",
            hashlib.sha256,
        ).digest()
    else:
        key = _PROCESS_EPHEMERAL_HMAC_KEY
    normalized = str(raw_ip or "unknown").strip()
    return hmac.new(key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_postgres(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"


def _first_name_only(full_name: str | None) -> str:
    clean = str(full_name or "").strip()
    if not clean:
        return ""
    return clean.split()[0]


def _digits_only(value: str | None) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _canonical_snapshot_hash(snapshot_body: dict[str, Any]) -> str:
    serialized = json.dumps(
        snapshot_body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


async def _ensure_flag_enabled(db: AsyncSession, tenant_id: int | None) -> int:
    if tenant_id is None:
        raise HTTPException(status_code=404, detail="Plan sharing is disabled")
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_PLAN_SHARE_LINKS, tenant_id
    )
    if not enabled:
        raise HTTPException(status_code=404, detail="Plan sharing is disabled")
    return tenant_id


@asynccontextmanager
async def resolve_share_link_scope(db: AsyncSession, raw_token: str):
    """Narrow pre-auth lookup by ``token_hash``, then rebind request session to tenant RLS."""
    token_hash = hash_share_token(raw_token)
    now_utc = datetime.now(timezone.utc)

    if _is_postgres(db):
        async with system_session_scope() as system_db:
            row = (
                await system_db.execute(
                    select(
                        models.TreatmentPlanShareLink.id,
                        models.TreatmentPlanShareLink.tenant_id,
                        models.TreatmentPlanShareLink.revoked_at,
                        models.TreatmentPlanShareLink.expires_at,
                    ).where(models.TreatmentPlanShareLink.token_hash == token_hash)
                )
            ).first()
    else:
        row = (
            await db.execute(
                select(
                    models.TreatmentPlanShareLink.id,
                    models.TreatmentPlanShareLink.tenant_id,
                    models.TreatmentPlanShareLink.revoked_at,
                    models.TreatmentPlanShareLink.expires_at,
                ).where(models.TreatmentPlanShareLink.token_hash == token_hash)
            )
        ).first()

    if row is None:
        raise HTTPException(status_code=404, detail="Share link not found or expired")

    link_id, tenant_id, revoked_at, expires_at = row
    exp_utc = _as_utc(expires_at)
    if revoked_at is not None or exp_utc is None or exp_utc <= now_utc:
        raise HTTPException(status_code=404, detail="Share link not found or expired")

    tenant_token = set_current_tenant_id(tenant_id)
    admin_token = set_super_admin_bypass(False)
    try:
        rebind_session_tenant(db, tenant_id)
        enabled = await FeatureFlagService.is_feature_enabled(
            db, FEATURE_FLAG_PLAN_SHARE_LINKS, tenant_id
        )
        if not enabled:
            raise HTTPException(status_code=404, detail="Share link not found or expired")

        link = (
            await db.execute(
                select(models.TreatmentPlanShareLink).where(
                    models.TreatmentPlanShareLink.id == link_id,
                    models.TreatmentPlanShareLink.tenant_id == tenant_id,
                )
            )
        ).scalars().first()
        if link is None:
            raise HTTPException(status_code=404, detail="Share link not found or expired")
        yield db, link
    finally:
        clear_tenant_context(tenant_token, admin_token)


async def _load_procedure_names(
    db: AsyncSession, tenant_id: int, codes: set[str]
) -> dict[str, str]:
    if not codes:
        return {}
    rows = (
        await db.execute(
            select(models.Procedure)
            .where(
                or_(
                    models.Procedure.tenant_id == tenant_id,
                    models.Procedure.tenant_id.is_(None),
                ),
                models.Procedure.code.in_(sorted(codes)),
            )
            .order_by(models.Procedure.id.asc())
        )
    ).scalars().all()
    mapping: dict[str, str] = {}
    for proc in rows:
        code = str(proc.code or "").strip()
        if not code:
            continue
        if code not in mapping or proc.tenant_id == tenant_id:
            mapping[code] = proc.name
    return mapping


async def _build_minimized_snapshot(
    db: AsyncSession,
    link: models.TreatmentPlanShareLink,
) -> tuple[dict[str, Any], str]:
    tenant = (
        await db.execute(
            select(models.Tenant).where(
                models.Tenant.id == link.tenant_id,
                models.Tenant.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    patient = (
        await db.execute(
            select(models.Patient).where(
                models.Patient.id == link.patient_id,
                models.Patient.tenant_id == link.tenant_id,
                models.Patient.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().first()
    plan = (
        await db.execute(
            select(models.ClinicalTreatmentPlan)
            .options(
                selectinload(models.ClinicalTreatmentPlan.phases)
                .selectinload(models.ClinicalTreatmentPlanPhase.items)
                .selectinload(models.ClinicalTreatmentPlanItem.work_item)
                .selectinload(models.ClinicalWorkItem.targets)
            )
            .where(
                models.ClinicalTreatmentPlan.id == link.plan_id,
                models.ClinicalTreatmentPlan.tenant_id == link.tenant_id,
            )
        )
    ).scalars().first()
    if tenant is None or patient is None or plan is None:
        raise HTTPException(status_code=404, detail="Share link not found or expired")

    codes: set[str] = set()
    for phase in plan.phases or []:
        for item in phase.items or []:
            if item.work_item and item.work_item.code:
                codes.add(item.work_item.code)

    proc_names = await _load_procedure_names(db, link.tenant_id, codes)
    price_service = TreatmentPlanService(db, link.tenant_id)
    price_cache: dict[str, Decimal] = {}

    phases_out: list[dict[str, Any]] = []
    teeth_chart: list[dict[str, str]] = []
    total_estimate = Decimal("0.00")

    for phase in sorted(plan.phases or [], key=lambda p: (p.phase_order, p.id)):
        items_out: list[dict[str, Any]] = []
        for item in sorted(phase.items or [], key=lambda i: (i.item_order, i.id)):
            wi = item.work_item
            code = wi.code if wi else ""
            proc_name = proc_names.get(code, code.replace("_", " ").title())
            if code and code not in price_cache:
                resolved = await price_service.resolve_procedure_price(link.patient_id, code)
                price_cache[code] = quantize_money(as_decimal(resolved or Decimal("0.00")))
            est_price = price_cache.get(code, Decimal("0.00"))
            total_estimate += est_price

            tooth_keys = sorted(
                {t.tooth_key for t in (wi.targets if wi else []) if t.tooth_key}
            )
            for tk in tooth_keys:
                teeth_chart.append({"tooth_key": tk, "procedure_name": proc_name})

            # Strict minimization: names, tooth keys, and estimated price ONLY.
            items_out.append(
                {
                    "procedure_name": proc_name,
                    "tooth_keys": tooth_keys,
                    "estimated_price": str(quantize_money(est_price)),
                }
            )
        phases_out.append({"name": phase.name, "items": items_out})

    # Optional active installment schedule linked to this treatment plan.
    inst_plan = (
        await db.execute(
            select(models.InstallmentPlan)
            .options(selectinload(models.InstallmentPlan.items))
            .where(
                models.InstallmentPlan.tenant_id == link.tenant_id,
                models.InstallmentPlan.treatment_plan_id == link.plan_id,
                models.InstallmentPlan.status == "active",
            )
            .order_by(models.InstallmentPlan.id.desc())
        )
    ).scalars().first()
    installment_schedule = None
    if inst_plan is not None:
        installment_schedule = {
            "total_amount": str(quantize_money(as_decimal(inst_plan.total_amount))),
            "down_payment": str(quantize_money(as_decimal(inst_plan.down_payment))),
            "items": [
                {
                    "sequence_no": it.sequence_no,
                    "due_date": it.due_date.isoformat(),
                    "amount": str(quantize_money(as_decimal(it.amount))),
                    "is_down_payment": bool(it.is_down_payment),
                }
                for it in sorted(inst_plan.items or [], key=lambda r: r.sequence_no)
            ],
        }

    snapshot_body = {
        "title": plan.title,
        "currency": ESTIMATE_CURRENCY,
        "estimated_total": str(quantize_money(total_estimate)),
        "phases": phases_out,
        "installment_schedule": installment_schedule,
    }
    snapshot_hash = _canonical_snapshot_hash(snapshot_body)
    is_approved_current = bool(
        link.approved_at is not None and link.approved_snapshot_hash == snapshot_hash
    )
    plan_changed_since_approval = bool(
        link.approved_at is not None and link.approved_snapshot_hash != snapshot_hash
    )

    payload = {
        "gate_required": False,
        "patient_first_name": _first_name_only(patient.name),
        "clinic": {
            "name": tenant.name,
            "logo": tenant.logo,
            "doctor_name": tenant.doctor_name,
            "doctor_title": tenant.doctor_title,
        },
        "plan": snapshot_body,
        "teeth_chart": teeth_chart,
        "snapshot_hash": snapshot_hash,
        "is_approved_current": is_approved_current,
        "approved_at": _as_utc(link.approved_at).isoformat() if link.approved_at else None,
        "plan_changed_since_approval": plan_changed_since_approval,
        "expires_at": _as_utc(link.expires_at).isoformat() if link.expires_at else None,
        "requires_phone_last4": bool(link.require_phone_last4),
    }
    return payload, snapshot_hash


async def _check_phone_gate(
    db: AsyncSession,
    link: models.TreatmentPlanShareLink,
    *,
    provided_last4: str | None,
    ip_hmac: str,
) -> tuple[bool, bool]:
    """Return ``(unlocked, gate_required_only)``. Raises 429 on lockout."""
    if not link.require_phone_last4:
        return True, False

    now_utc = datetime.now(timezone.utc)
    locked_until = _as_utc(link.locked_until)
    if locked_until is not None and locked_until > now_utc:
        raise HTTPException(
            status_code=429,
            detail="Too many failed verification attempts. Try again later.",
        )
    if locked_until is not None and locked_until <= now_utc:
        link.failed_gate_attempts = 0
        link.locked_until = None

    candidate = _digits_only(provided_last4)
    if not candidate:
        return False, True

    patient_phone = (
        await db.execute(
            select(models.Patient.phone).where(
                models.Patient.id == link.patient_id,
                models.Patient.tenant_id == link.tenant_id,
            )
        )
    ).scalar_one_or_none()
    expected = _digits_only(patient_phone)[-4:]
    if len(expected) == 4 and len(candidate) == 4 and hmac.compare_digest(candidate, expected):
        if link.failed_gate_attempts:
            link.failed_gate_attempts = 0
            link.locked_until = None
        return True, False

    link.failed_gate_attempts = int(link.failed_gate_attempts or 0) + 1
    event_type = "gate_failed"
    if link.failed_gate_attempts >= GATE_MAX_FAILED_ATTEMPTS:
        link.locked_until = now_utc + timedelta(minutes=GATE_LOCKOUT_MINUTES)
        event_type = "gate_locked"
    db.add(
        models.ShareAccessAudit(
            tenant_id=link.tenant_id,
            share_link_id=link.id,
            event_type=event_type,
            ip_hmac=ip_hmac,
        )
    )
    await db.commit()
    if event_type == "gate_locked":
        raise HTTPException(
            status_code=429,
            detail="Too many failed verification attempts. Try again later.",
        )
    raise HTTPException(status_code=403, detail="Invalid verification code")


async def create_plan_share_link(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
    *,
    expires_in_days: int = 7,
    require_phone_last4: bool = False,
) -> dict[str, Any]:
    tenant_id = await _ensure_flag_enabled(db, current_user.tenant_id)
    plan = (
        await db.execute(
            select(models.ClinicalTreatmentPlan).where(
                models.ClinicalTreatmentPlan.id == plan_id,
                models.ClinicalTreatmentPlan.tenant_id == tenant_id,
            )
        )
    ).scalars().first()
    if plan is None:
        raise HTTPException(status_code=404, detail="Treatment plan not found")
    await ensure_patient_visible(db, current_user, plan.patient_id)

    raw_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=expires_in_days)
    link = models.TreatmentPlanShareLink(
        tenant_id=tenant_id,
        patient_id=plan.patient_id,
        plan_id=plan.id,
        token_hash=hash_share_token(raw_token),
        expires_at=expires_at,
        require_phone_last4=bool(require_phone_last4),
        created_by_user_id=current_user.id,
    )
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return {
        "id": link.id,
        "plan_id": link.plan_id,
        "share_token": raw_token,
        "share_path": f"/share/plan/{raw_token}",
        "expires_at": _as_utc(link.expires_at).isoformat(),
        "require_phone_last4": bool(link.require_phone_last4),
    }


async def list_plan_share_links(
    db: AsyncSession,
    current_user: models.User,
    plan_id: int,
) -> dict[str, Any]:
    if current_user.tenant_id is None:
        return {"enabled": False, "links": []}
    enabled = await FeatureFlagService.is_feature_enabled(
        db, FEATURE_FLAG_PLAN_SHARE_LINKS, current_user.tenant_id
    )
    if not enabled:
        return {"enabled": False, "links": []}

    plan = (
        await db.execute(
            select(models.ClinicalTreatmentPlan).where(
                models.ClinicalTreatmentPlan.id == plan_id,
                models.ClinicalTreatmentPlan.tenant_id == current_user.tenant_id,
            )
        )
    ).scalars().first()
    if plan is None:
        raise HTTPException(status_code=404, detail="Treatment plan not found")
    await ensure_patient_visible(db, current_user, plan.patient_id)

    links = (
        await db.execute(
            select(models.TreatmentPlanShareLink)
            .where(
                models.TreatmentPlanShareLink.tenant_id == current_user.tenant_id,
                models.TreatmentPlanShareLink.plan_id == plan.id,
            )
            .order_by(models.TreatmentPlanShareLink.id.desc())
        )
    ).scalars().all()

    if not links:
        return {"enabled": True, "links": []}

    link_ids = [lk.id for lk in links]
    audit_rows = (
        await db.execute(
            select(
                models.ShareAccessAudit.share_link_id,
                func.count(models.ShareAccessAudit.id),
            )
            .where(
                models.ShareAccessAudit.tenant_id == current_user.tenant_id,
                models.ShareAccessAudit.share_link_id.in_(link_ids),
            )
            .group_by(models.ShareAccessAudit.share_link_id)
        )
    ).all()
    audit_counts = {int(lid): int(cnt or 0) for lid, cnt in audit_rows}
    _, current_hash = await _build_minimized_snapshot(db, links[0])

    items: list[dict[str, Any]] = []
    for link in links:
        is_approved_current = bool(
            link.approved_at is not None and link.approved_snapshot_hash == current_hash
        )
        plan_changed_since_approval = bool(
            link.approved_at is not None and link.approved_snapshot_hash != current_hash
        )
        items.append(
            {
                "id": link.id,
                "plan_id": link.plan_id,
                "expires_at": _as_utc(link.expires_at).isoformat() if link.expires_at else None,
                "revoked_at": _as_utc(link.revoked_at).isoformat() if link.revoked_at else None,
                "require_phone_last4": bool(link.require_phone_last4),
                "approved_at": _as_utc(link.approved_at).isoformat() if link.approved_at else None,
                "is_approved_current": is_approved_current,
                "plan_changed_since_approval": plan_changed_since_approval,
                "current_snapshot_hash": current_hash,
                "audit_count": audit_counts.get(link.id, 0),
                "created_at": _as_utc(link.created_at).isoformat() if link.created_at else None,
            }
        )
    return {"enabled": True, "links": items}


async def revoke_plan_share_link(
    db: AsyncSession,
    current_user: models.User,
    link_id: int,
    *,
    client_ip: str | None = None,
) -> dict[str, Any]:
    tenant_id = await _ensure_flag_enabled(db, current_user.tenant_id)
    link = (
        await db.execute(
            select(models.TreatmentPlanShareLink).where(
                models.TreatmentPlanShareLink.id == link_id,
                models.TreatmentPlanShareLink.tenant_id == tenant_id,
            )
        )
    ).scalars().first()
    if link is None:
        raise HTTPException(status_code=404, detail="Share link not found")
    await ensure_patient_visible(db, current_user, link.patient_id, detail="Share link not found")

    if link.revoked_at is None:
        link.revoked_at = datetime.now(timezone.utc)
        db.add(
            models.ShareAccessAudit(
                tenant_id=tenant_id,
                share_link_id=link.id,
                event_type="revoked",
                ip_hmac=hmac_client_ip(client_ip),
            )
        )
        await db.commit()
    return {
        "id": link.id,
        "revoked_at": _as_utc(link.revoked_at).isoformat() if link.revoked_at else None,
    }


async def open_public_plan_share(
    db: AsyncSession,
    raw_token: str,
    *,
    client_ip: str | None,
    phone_last4: str | None = None,
) -> dict[str, Any]:
    ip_hmac = hmac_client_ip(client_ip)
    async with resolve_share_link_scope(db, raw_token) as (scoped_db, link):
        unlocked, gate_only = await _check_phone_gate(
            scoped_db, link, provided_last4=phone_last4, ip_hmac=ip_hmac
        )
        if not unlocked and gate_only:
            tenant = (
                await scoped_db.execute(
                    select(models.Tenant).where(models.Tenant.id == link.tenant_id)
                )
            ).scalars().first()
            scoped_db.add(
                models.ShareAccessAudit(
                    tenant_id=link.tenant_id,
                    share_link_id=link.id,
                    event_type="open",
                    ip_hmac=ip_hmac,
                )
            )
            await scoped_db.commit()
            return {
                "gate_required": True,
                "clinic": {
                    "name": tenant.name if tenant else "",
                    "logo": tenant.logo if tenant else None,
                },
                "expires_at": _as_utc(link.expires_at).isoformat() if link.expires_at else None,
            }

        payload, snapshot_hash = await _build_minimized_snapshot(scoped_db, link)
        scoped_db.add(
            models.ShareAccessAudit(
                tenant_id=link.tenant_id,
                share_link_id=link.id,
                event_type="open",
                ip_hmac=ip_hmac,
                snapshot_hash=snapshot_hash,
            )
        )
        await scoped_db.commit()
        return payload


async def approve_public_plan_share(
    db: AsyncSession,
    raw_token: str,
    *,
    client_ip: str | None,
    phone_last4: str | None = None,
) -> dict[str, Any]:
    ip_hmac = hmac_client_ip(client_ip)
    async with resolve_share_link_scope(db, raw_token) as (scoped_db, link):
        unlocked, gate_only = await _check_phone_gate(
            scoped_db, link, provided_last4=phone_last4, ip_hmac=ip_hmac
        )
        if not unlocked and gate_only:
            raise HTTPException(status_code=403, detail="Phone verification required")

        payload, snapshot_hash = await _build_minimized_snapshot(scoped_db, link)
        now_utc = datetime.now(timezone.utc)
        link.approved_at = now_utc
        link.approved_ip_hash = ip_hmac
        link.approved_snapshot_hash = snapshot_hash
        scoped_db.add(
            models.ShareAccessAudit(
                tenant_id=link.tenant_id,
                share_link_id=link.id,
                event_type="approved",
                ip_hmac=ip_hmac,
                snapshot_hash=snapshot_hash,
            )
        )
        await scoped_db.commit()
        payload["is_approved_current"] = True
        payload["plan_changed_since_approval"] = False
        payload["approved_at"] = now_utc.isoformat()
        return payload
