"""Lab performance metrics in calendar days in clinic time (Phase 1A PR-C, amended O4)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from backend.clinical.lab_fsm import safe_normalize_status
from backend.utils.tenant_time import resolve_timezone


def _safe_is_cancelled(status: Any) -> bool:
    normalized = safe_normalize_status(status)
    if normalized is None:
        return str(status or "").strip().lower() == "cancelled"
    return normalized == "cancelled"


def _local_date_from_utc(value: datetime, tz) -> Any:
    # received_date is stored as naive UTC; convert explicitly instead of using
    # to_clinic_local_naive(), which assumes naive timestamps are already local.
    if value.tzinfo is None:
        utc_dt = value.replace(tzinfo=timezone.utc)
    else:
        utc_dt = value.astimezone(timezone.utc)
    return utc_dt.astimezone(tz).date()


def compute_lab_performance_metrics(
    orders: Iterable[Any],
    tenant_tz: str | None,
) -> dict[str, Any]:
    """Compute average delay (clinic calendar days) and revision rate from lab orders."""
    tz = resolve_timezone(tenant_tz)
    non_cancelled_orders_count = 0
    revised_orders_count = 0
    delays: list[int] = []

    for order in orders:
        if _safe_is_cancelled(getattr(order, "status", None)):
            continue
        non_cancelled_orders_count += 1
        if int(getattr(order, "revision_count", 0) or 0) > 0:
            revised_orders_count += 1

        delivery_date = getattr(order, "delivery_date", None)
        received_date = getattr(order, "received_date", None)
        if delivery_date is None or received_date is None:
            continue

        # delivery_date is a picked calendar date stored at midnight; use its date part as-is.
        due_date = delivery_date.date() if isinstance(delivery_date, datetime) else delivery_date
        received_local_date = _local_date_from_utc(received_date, tz)
        delays.append(max(0, (received_local_date - due_date).days))

    revision_rate = (
        round(revised_orders_count / non_cancelled_orders_count, 4)
        if non_cancelled_orders_count > 0
        else 0.0
    )
    average_delay_days = round(sum(delays) / len(delays), 1) if delays else None

    return {
        "average_delay_days": average_delay_days,
        "delay_sample_size": len(delays),
        "revision_rate": revision_rate,
        "revised_orders_count": revised_orders_count,
        "non_cancelled_orders_count": non_cancelled_orders_count,
    }
