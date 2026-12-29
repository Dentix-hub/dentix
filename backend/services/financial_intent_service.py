"""Durable financial intent reservation, payload hashing, and atomic replay (PR-08 / M-03)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
import re
from typing import Any, NoReturn

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend import models
from backend.utils.tenant_time import utc_now_naive


class FinancialIntentError(Exception):
    """Base error for durable financial intent violations."""

    code: str = "financial_intent_error"
    status_code: int = 409

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)

    def to_detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


class IntentPayloadConflictError(FinancialIntentError):
    code = "financial_intent_payload_conflict"
    status_code = 409


class IntentInProgressError(FinancialIntentError):
    code = "financial_intent_in_progress"
    status_code = 409


class RestoreEpochMismatchError(FinancialIntentError):
    code = "restore_epoch_mismatch"
    status_code = 409


class RestoreEpochUnknownError(FinancialIntentError):
    """Raised when the authoritative tenant restore epoch cannot be resolved."""

    code = "restore_epoch_unknown"
    status_code = 503


class IntentReconciliationError(FinancialIntentError):
    """Raised when a completed intent cannot be reconciled to its exact original record."""

    code = "financial_intent_reconciliation_required"
    status_code = 409

    def __init__(
        self,
        message: str,
        *,
        operation: str | None = None,
        reason: str = "original_record_unavailable",
    ) -> None:
        self.operation = operation
        self.reason = reason
        super().__init__(message)

    def to_detail(self) -> dict[str, Any]:
        detail: dict[str, Any] = {
            "code": self.code,
            "reason": self.reason,
            "message": self.message,
            "reconciliation_required": True,
        }
        if self.operation:
            detail["operation"] = self.operation
        return detail


_PG_INT32_MAX = 2_147_483_647
_MONEY_QUANTUM = Decimal("0.01")
_STRICT_REF_MONEY_RE = re.compile(r"^\d+(?:\.\d+)?$")


def _is_strict_positive_int(value: Any) -> bool:
    return type(value) is int and 0 < value <= _PG_INT32_MAX


def parse_strict_ref_money(
    value: Any,
    *,
    operation: str,
    allow_zero: bool = False,
) -> Decimal:
    """Parse a finite non-negative/positive Numeric(14, 2) value without context-precision drift."""
    if isinstance(value, bool) or value is None:
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise IntentReconciliationError(
                "Stored financial intent reference is malformed; manual reconciliation is required.",
                operation=operation,
                reason="malformed_result_reference",
            )
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise IntentReconciliationError(
                "Stored financial intent reference is malformed; manual reconciliation is required.",
                operation=operation,
                reason="malformed_result_reference",
            )
        dec = Decimal(str(value))
    elif isinstance(value, str):
        raw = value.strip()
        if not raw or len(raw) > 64 or not _STRICT_REF_MONEY_RE.fullmatch(raw):
            raise IntentReconciliationError(
                "Stored financial intent reference is malformed; manual reconciliation is required.",
                operation=operation,
                reason="malformed_result_reference",
            )
        try:
            dec = Decimal(raw)
        except (InvalidOperation, ArithmeticError) as exc:
            raise IntentReconciliationError(
                "Stored financial intent reference is malformed; manual reconciliation is required.",
                operation=operation,
                reason="malformed_result_reference",
            ) from exc
    else:
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )

    sign, digits, exponent = dec.as_tuple()
    if not dec.is_finite() or sign != 0 or not isinstance(exponent, int):
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )

    if all(d == 0 for d in digits):
        if allow_zero:
            return Decimal("0.00")
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )

    d_len = len(digits)
    first_nz = next(i for i, d in enumerate(digits) if d != 0)
    last_nz = d_len - 1 - next(i for i, d in enumerate(reversed(digits)) if d != 0)
    eff_lsb_exp = exponent + (d_len - 1 - last_nz)
    eff_msb_exp = exponent + (d_len - 1 - first_nz)
    if eff_lsb_exp < -2 or eff_msb_exp > 11:
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )

    sig_digits = digits[first_nz : last_nz + 1]
    exact_minimal = Decimal((0, sig_digits, eff_lsb_exp))
    return exact_minimal.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _canonical_actual_money(
    value: Any,
    *,
    operation: str,
    allow_zero: bool = False,
) -> Decimal:
    return parse_strict_ref_money(value, operation=operation, allow_zero=allow_zero)


def require_optional_bool_match(
    result_ref: dict[str, Any],
    key: str,
    expected: bool,
    *,
    operation: str,
) -> None:
    if key not in result_ref or result_ref[key] is None:
        return
    val = result_ref[key]
    if type(val) is not bool:
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    if val is not expected:
        raise_reconciliation_missing(operation)


def require_optional_money_match(
    result_ref: dict[str, Any],
    key: str,
    actual_value: Any,
    *,
    operation: str,
    allow_zero: bool = False,
) -> None:
    if key not in result_ref or result_ref[key] is None:
        return
    ref_amount = parse_strict_ref_money(result_ref[key], operation=operation, allow_zero=allow_zero)
    actual_amount = _canonical_actual_money(actual_value, operation=operation, allow_zero=allow_zero)
    if ref_amount != actual_amount:
        raise_reconciliation_missing(operation)


def require_exact_money_match(
    expected_value: Any,
    actual_value: Any,
    *,
    operation: str,
    allow_zero: bool = False,
) -> None:
    expected_amount = _canonical_actual_money(expected_value, operation=operation, allow_zero=allow_zero)
    actual_amount = _canonical_actual_money(actual_value, operation=operation, allow_zero=allow_zero)
    if expected_amount != actual_amount:
        raise_reconciliation_missing(operation)


def require_result_ref_dict(result_ref: Any, *, operation: str) -> dict[str, Any]:
    if not isinstance(result_ref, dict):
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    return result_ref


def require_positive_int_ref(result_ref: Any, key: str, *, operation: str) -> int:
    ref = require_result_ref_dict(result_ref, operation=operation)
    val = ref.get(key)
    if not _is_strict_positive_int(val):
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    return int(val)


def require_optional_positive_int_match(
    result_ref: dict[str, Any], key: str, expected: int | None, *, operation: str
) -> None:
    if key not in result_ref or result_ref[key] is None:
        return
    val = result_ref[key]
    if not _is_strict_positive_int(val):
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    if expected is None or int(val) != int(expected):
        raise IntentReconciliationError(
            "Stored financial intent reference does not match the requested target; manual reconciliation is required.",
            operation=operation,
            reason="original_record_unavailable",
        )


def require_non_empty_str_ref(result_ref: Any, key: str, *, operation: str) -> str:
    ref = require_result_ref_dict(result_ref, operation=operation)
    val = ref.get(key)
    if not isinstance(val, str) or not val.strip():
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    return val.strip()


def require_optional_str_match(
    result_ref: dict[str, Any], key: str, expected: str, *, operation: str
) -> None:
    if key not in result_ref or result_ref[key] is None:
        return
    val = result_ref[key]
    if not isinstance(val, str) or val.strip() != str(expected).strip():
        raise IntentReconciliationError(
            "Stored financial intent reference does not match the requested target; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )


def require_optional_positive_int_pair(
    result_ref: dict[str, Any], key: str, *, operation: str
) -> set[int] | None:
    if key not in result_ref or result_ref[key] is None:
        return None
    val = result_ref[key]
    if (
        not isinstance(val, list)
        or len(val) != 2
        or not all(_is_strict_positive_int(item) for item in val)
        or val[0] == val[1]
    ):
        raise IntentReconciliationError(
            "Stored financial intent reference is malformed; manual reconciliation is required.",
            operation=operation,
            reason="malformed_result_reference",
        )
    return {int(val[0]), int(val[1])}


def raise_reconciliation_missing(operation: str) -> NoReturn:
    raise IntentReconciliationError(
        "Original financial record for this Idempotency-Key cannot be reconciled; manual review is required before retrying.",
        operation=operation,
        reason="original_record_unavailable",
    )


def normalize_utc_naive_datetime(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def require_optional_datetime_match(
    expected: datetime | None,
    actual: datetime | None,
    *,
    operation: str,
) -> None:
    if expected is None:
        return
    if not isinstance(actual, datetime):
        raise_reconciliation_missing(operation)
    if normalize_utc_naive_datetime(expected) != normalize_utc_naive_datetime(actual):
        raise_reconciliation_missing(operation)


@dataclass(frozen=True)
class IntentResolution:
    """Outcome of reserving or replaying a financial intent."""

    replayed: bool
    intent: models.FinancialIntent | None
    result_ref: dict[str, Any] | None


def _normalize_for_hash(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value != 0 else "0"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return format(Decimal(str(value)).normalize(), "f") if value != 0 else "0"
    if isinstance(value, dict):
        return {str(k): _normalize_for_hash(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalize_for_hash(v) for v in value]
    if hasattr(value, "model_dump"):
        return _normalize_for_hash(value.model_dump(mode="python"))
    return value


def canonical_payload_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hash over a financial write payload."""
    normalized = _normalize_for_hash(payload)
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_postgres(db: AsyncSession) -> bool:
    bind = getattr(db, "bind", None)
    if bind is None:
        sync_sess = getattr(db, "sync_session", None)
        if sync_sess is not None:
            bind = getattr(sync_sess, "bind", None)
            if bind is None and callable(getattr(sync_sess, "get_bind", None)):
                try:
                    bind = sync_sess.get_bind()
                except Exception:
                    bind = None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


def _is_valid_restore_epoch(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class FinancialIntentService:
    """Manages atomic reservation, payload conflict detection, and replay."""

    @staticmethod
    async def acquire_restore_gate_shared(db: AsyncSession, tenant_id: int) -> None:
        """Acquire Level-0 shared restore gate lock in the current transaction."""
        if not _is_strict_positive_int(tenant_id):
            raise RestoreEpochUnknownError(
                f"Cannot acquire restore gate for invalid tenant_id={tenant_id!r}."
            )
        if _is_postgres(db):
            from backend.services.tenant_archive_import import GATE_NAMESPACE

            await db.execute(
                text("SELECT pg_advisory_xact_lock_shared(:namespace, :tenant_id)"),
                {"namespace": GATE_NAMESPACE, "tenant_id": int(tenant_id)},
            )

    @staticmethod
    async def get_tenant_restore_epoch(db: AsyncSession, tenant_id: int) -> int:
        if not _is_strict_positive_int(tenant_id):
            raise RestoreEpochUnknownError(
                f"Authoritative tenant restore epoch could not be resolved for tenant {tenant_id!r}."
            )
        res = await db.execute(
            select(models.Tenant.restore_epoch)
            .where(models.Tenant.id == int(tenant_id))
            .execution_options(populate_existing=True)
        )
        epoch = res.scalar_one_or_none()
        if not _is_valid_restore_epoch(epoch):
            raise RestoreEpochUnknownError(
                f"Authoritative tenant restore epoch could not be resolved for tenant {tenant_id}."
            )
        return int(epoch)

    @staticmethod
    async def verify_restore_gate_and_epoch(
        db: AsyncSession,
        *,
        tenant_id: int,
        expected_restore_epoch: int | None = None,
    ) -> int:
        """Acquire shared restore gate BEFORE reading authoritative restore_epoch."""
        if expected_restore_epoch is not None and not _is_valid_restore_epoch(
            expected_restore_epoch
        ):
            raise RestoreEpochUnknownError(
                f"Invalid expected restore epoch: {expected_restore_epoch!r}."
            )
        await FinancialIntentService.acquire_restore_gate_shared(db, tenant_id)
        current_epoch = await FinancialIntentService.get_tenant_restore_epoch(
            db, tenant_id
        )
        if expected_restore_epoch is not None and int(expected_restore_epoch) != current_epoch:
            raise RestoreEpochMismatchError(
                f"Tenant restore epoch mismatch: expected {expected_restore_epoch}, current {current_epoch}."
            )
        return current_epoch

    @staticmethod
    async def reserve_or_replay(
        db: AsyncSession,
        *,
        tenant_id: int,
        actor_id: int,
        operation: str,
        target_id: str | int,
        idempotency_key: str,
        payload: Any,
        expected_restore_epoch: int | None = None,
    ) -> IntentResolution:
        current_epoch = await FinancialIntentService.verify_restore_gate_and_epoch(
            db,
            tenant_id=tenant_id,
            expected_restore_epoch=expected_restore_epoch,
        )

        clean_key = (idempotency_key or "").strip()
        clean_op = str(operation).strip()[:64]
        clean_target = str(target_id).strip()[:64]
        payload_hash = canonical_payload_hash(payload)
        is_pg = _is_postgres(db)

        if is_pg:
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            ins_stmt = (
                pg_insert(models.FinancialIntent)
                .values(
                    tenant_id=tenant_id,
                    actor_id=actor_id,
                    operation=clean_op,
                    target_id=clean_target,
                    idempotency_key=clean_key,
                    payload_hash=payload_hash,
                    status="pending",
                    result_ref=None,
                    restore_epoch=current_epoch,
                    created_at=utc_now_naive(),
                    completed_at=None,
                )
                .on_conflict_do_nothing(constraint="uq_financial_intents_scope_key")
                .returning(models.FinancialIntent.id)
            )
            inserted_id = (await db.execute(ins_stmt)).scalar_one_or_none()

            sel_stmt = select(models.FinancialIntent).where(
                models.FinancialIntent.tenant_id == tenant_id,
                models.FinancialIntent.actor_id == actor_id,
                models.FinancialIntent.operation == clean_op,
                models.FinancialIntent.target_id == clean_target,
                models.FinancialIntent.idempotency_key == clean_key,
            ).with_for_update()
            row = (await db.execute(sel_stmt)).scalar_one()

            if inserted_id is not None:
                return IntentResolution(replayed=False, intent=row, result_ref=None)
        else:
            sel_stmt = select(models.FinancialIntent).where(
                models.FinancialIntent.tenant_id == tenant_id,
                models.FinancialIntent.actor_id == actor_id,
                models.FinancialIntent.operation == clean_op,
                models.FinancialIntent.target_id == clean_target,
                models.FinancialIntent.idempotency_key == clean_key,
            )
            row = (await db.execute(sel_stmt)).scalar_one_or_none()
            if row is None:
                row = models.FinancialIntent(
                    tenant_id=tenant_id,
                    actor_id=actor_id,
                    operation=clean_op,
                    target_id=clean_target,
                    idempotency_key=clean_key,
                    payload_hash=payload_hash,
                    status="pending",
                    result_ref=None,
                    restore_epoch=current_epoch,
                    created_at=utc_now_naive(),
                    completed_at=None,
                )
                db.add(row)
                await db.flush()
                return IntentResolution(replayed=False, intent=row, result_ref=None)

        if row.payload_hash != payload_hash:
            raise IntentPayloadConflictError(
                "Idempotency-Key already used with a different request payload."
            )

        # PR-19 (T-061): block stale retries from pre-restore epochs even if the
        # client omitted X-Restore-Epoch, preventing phantom success.
        raw_row_epoch = row.restore_epoch
        if not _is_valid_restore_epoch(raw_row_epoch):
            raise RestoreEpochUnknownError(
                "Stored financial intent has an unknown or invalid restore epoch; reconcile before retrying."
            )
        if int(raw_row_epoch) != current_epoch:
            raise RestoreEpochMismatchError(
                f"Financial intent belongs to stale restore epoch {raw_row_epoch} "
                f"(current epoch {current_epoch}); reconcile before retrying."
            )

        if row.status == "completed":
            if not isinstance(row.result_ref, dict):
                raise IntentReconciliationError(
                    "Stored financial intent reference is malformed; manual reconciliation is required.",
                    operation=clean_op,
                    reason="malformed_result_reference",
                )
            return IntentResolution(
                replayed=True,
                intent=row,
                result_ref=dict(row.result_ref),
            )

        if row.status == "failed":
            row.status = "pending"
            row.restore_epoch = current_epoch
            row.completed_at = None
            await db.flush()
            return IntentResolution(replayed=False, intent=row, result_ref=None)

        raise IntentInProgressError(
            "An identical financial operation with this Idempotency-Key is currently in progress."
        )

    @staticmethod
    async def complete_intent(
        db: AsyncSession,
        intent: models.FinancialIntent | None,
        result_ref: dict[str, Any],
    ) -> None:
        if intent is None:
            return
        intent.status = "completed"
        intent.result_ref = result_ref
        intent.completed_at = utc_now_naive()
        await db.flush()

    @staticmethod
    async def list_fenced_or_stale_intents(
        db: AsyncSession,
        tenant_id: int,
    ) -> list[dict[str, Any]]:
        """Surface intents created under an older restore epoch for reconciliation."""
        current_epoch = await FinancialIntentService.get_tenant_restore_epoch(db, tenant_id)
        rows = (
            await db.execute(
                select(models.FinancialIntent)
                .where(
                    models.FinancialIntent.tenant_id == tenant_id,
                    models.FinancialIntent.restore_epoch < current_epoch,
                )
                .order_by(models.FinancialIntent.id.asc())
            )
        ).scalars().all()
        return [
            {
                "id": row.id,
                "actor_id": row.actor_id,
                "operation": row.operation,
                "target_id": row.target_id,
                "idempotency_key": row.idempotency_key,
                "status": row.status,
                "restore_epoch": (
                    int(row.restore_epoch)
                    if _is_valid_restore_epoch(row.restore_epoch)
                    else None
                ),
                "current_epoch": current_epoch,
                "result_ref": dict(row.result_ref or {}) if row.result_ref else None,
            }
            for row in rows
        ]
