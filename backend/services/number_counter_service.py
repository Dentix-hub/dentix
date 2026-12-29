"""Serialized, monotonic high-water counter service for file and receipt numbers (PR-05 / M-01)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models

KIND_PATIENT_FILE = "patient_file"
KIND_PAYMENT_RECEIPT = "payment_receipt"
VALID_KINDS = frozenset({KIND_PATIENT_FILE, KIND_PAYMENT_RECEIPT})

_LOCK_NS_FILE = 0x50464E43  # "PFNC"
_LOCK_NS_RECEIPT = 0x50524E43  # "PRNC"
_RESTORE_GATE_NS = 1146377304  # Matches tenant_archive_import.GATE_NAMESPACE (Level-0 gate)

LEGACY_WRITER_FENCE_ERROR_CODE = "DENTIX_LEGACY_NUMBER_WRITER_FENCED"
LEGACY_WRITER_FENCE_SQLSTATE = "P0001"
_RESERVED_GUC_FILE = "dentix.reserved_patient_files"
_RESERVED_GUC_RECEIPT = "dentix.reserved_payment_receipts"


class LegacyAllocatorFencedError(RuntimeError):
    """Raised when a fenced legacy MAX+1 allocator is invoked."""


def assert_legacy_writer_fenced(caller_name: str) -> None:
    """Reject any fenced legacy MAX+1 number writer deterministically."""
    raise LegacyAllocatorFencedError(
        f"Legacy MAX+1 allocator '{caller_name}' is fenced; use number_counter_service.reserve_next_number."
    )


def _validate_kind(kind: str) -> None:
    if kind not in VALID_KINDS:
        raise ValueError(f"Unsupported counter kind: {kind!r}")


def _is_postgresql_session(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    if bind is None:
        sync_sess = getattr(db, "sync_session", None)
        bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


async def _acquire_pg_lock(db: AsyncSession, tenant_id: int, kind: str) -> None:
    if not _is_postgresql_session(db):
        return
    tid = int(tenant_id)
    # Level-0 shared restore gate BEFORE counter lock so concurrent writers
    # and restores strictly agree on GATE_NAMESPACE -> PFNC/PRNC lock order.
    await db.execute(
        text("SELECT pg_advisory_xact_lock_shared(:gate_ns, :tenant_id)"),
        {"gate_ns": _RESTORE_GATE_NS, "tenant_id": tid},
    )
    ns = _LOCK_NS_FILE if kind == KIND_PATIENT_FILE else _LOCK_NS_RECEIPT
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :tenant_id)"),
        {"ns": ns, "tenant_id": tid},
    )


async def _authorize_reserved_number(
    db: AsyncSession, tenant_id: int, kind: str, number: int
) -> None:
    """Issue a single-use transaction-local DB trigger token for the reserved number."""
    if not _is_postgresql_session(db):
        return
    guc_name = _RESERVED_GUC_FILE if kind == KIND_PATIENT_FILE else _RESERVED_GUC_RECEIPT
    entry = f"{int(tenant_id)}:{int(number)}"
    await db.execute(
        text(
            "SELECT set_config("
            ":guc_name, "
            "COALESCE(NULLIF(current_setting(:guc_name, true), ''), ',') || :entry || ',', "
            "true)"
        ),
        {"guc_name": guc_name, "entry": entry},
    )


async def _live_max(db: AsyncSession, tenant_id: int, kind: str) -> int:
    if kind == KIND_PATIENT_FILE:
        stmt = select(func.coalesce(func.max(models.Patient.clinic_file_number), 0)).where(
            models.Patient.tenant_id == int(tenant_id)
        )
    else:
        stmt = select(func.coalesce(func.max(models.Payment.receipt_number), 0)).where(
            models.Payment.tenant_id == int(tenant_id)
        )
    return int((await db.execute(stmt)).scalar_one() or 0)


async def _lock_or_create_counter(
    db: AsyncSession,
    tenant_id: int,
    kind: str,
    seed_floor: int,
) -> models.TenantNumberCounter:
    tid = int(tenant_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    stmt = (
        select(models.TenantNumberCounter)
        .where(
            models.TenantNumberCounter.tenant_id == tid,
            models.TenantNumberCounter.kind == kind,
        )
        .with_for_update()
    )
    counter = (await db.execute(stmt)).scalar_one_or_none()
    if counter is None:
        counter = models.TenantNumberCounter(
            tenant_id=tid,
            kind=kind,
            last_issued=max(0, int(seed_floor)),
            updated_at=now,
        )
        db.add(counter)
        await db.flush()
    return counter


async def advance_counter_floor(
    db: AsyncSession,
    tenant_id: int,
    kind: str,
    *,
    archived_floor: int = 0,
    explicit_floor: int = 0,
) -> int:
    """Advance ``(tenant_id, kind)`` counter floor without ever regressing."""
    _validate_kind(kind)
    await _acquire_pg_lock(db, tenant_id, kind)
    live = await _live_max(db, tenant_id, kind)
    target_floor = max(0, live, int(archived_floor or 0), int(explicit_floor or 0))
    counter = await _lock_or_create_counter(db, tenant_id, kind, target_floor)
    new_floor = max(int(counter.last_issued or 0), target_floor)
    if new_floor != counter.last_issued:
        counter.last_issued = new_floor
        counter.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await db.flush()
    return new_floor


async def reserve_next_number(
    db: AsyncSession,
    tenant_id: int,
    kind: str,
    *,
    min_floor: int = 0,
) -> int:
    """Atomically reserve the next strictly increasing number for ``(tenant_id, kind)``."""
    _validate_kind(kind)
    await _acquire_pg_lock(db, tenant_id, kind)
    live = await _live_max(db, tenant_id, kind)
    floor = max(0, live, int(min_floor or 0))
    counter = await _lock_or_create_counter(db, tenant_id, kind, floor)
    base = max(int(counter.last_issued or 0), floor)
    next_num = base + 1
    counter.last_issued = next_num
    counter.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.flush()
    await _authorize_reserved_number(db, tenant_id, kind, next_num)
    return next_num
