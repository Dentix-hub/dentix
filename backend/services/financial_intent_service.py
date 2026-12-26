"""Durable financial intent reservation, payload hashing, and atomic replay (PR-08 / M-03)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from typing import Any

from sqlalchemy import select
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


class IntentPayloadConflictError(FinancialIntentError):
    code = "financial_intent_payload_conflict"
    status_code = 409


class IntentInProgressError(FinancialIntentError):
    code = "financial_intent_in_progress"
    status_code = 409


class RestoreEpochMismatchError(FinancialIntentError):
    code = "restore_epoch_mismatch"
    status_code = 409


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
        bind = getattr(sync_sess, "bind", None) if sync_sess is not None else None
    dialect = getattr(bind, "dialect", None) if bind is not None else None
    return getattr(dialect, "name", None) == "postgresql"


class FinancialIntentService:
    """Manages atomic reservation, payload conflict detection, and replay."""

    @staticmethod
    async def get_tenant_restore_epoch(db: AsyncSession, tenant_id: int) -> int:
        res = await db.execute(
            select(models.Tenant.restore_epoch).where(models.Tenant.id == tenant_id)
        )
        epoch = res.scalar_one_or_none()
        return int(epoch) if isinstance(epoch, int) else 0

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
        current_epoch = await FinancialIntentService.get_tenant_restore_epoch(db, tenant_id)
        if expected_restore_epoch is not None and int(expected_restore_epoch) != current_epoch:
            raise RestoreEpochMismatchError(
                f"Tenant restore epoch mismatch: expected {expected_restore_epoch}, current {current_epoch}."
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
        if int(row.restore_epoch or 0) < current_epoch:
            raise RestoreEpochMismatchError(
                f"Financial intent belongs to stale restore epoch {row.restore_epoch} "
                f"(current epoch {current_epoch}); reconcile before retrying."
            )

        if row.status == "completed":
            return IntentResolution(
                replayed=True,
                intent=row,
                result_ref=dict(row.result_ref or {}),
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
                "restore_epoch": int(row.restore_epoch or 0),
                "current_epoch": current_epoch,
                "result_ref": dict(row.result_ref or {}) if row.result_ref else None,
            }
            for row in rows
        ]
