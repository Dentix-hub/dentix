"""Typed composite keyset cursor pagination infrastructure (PR-11 / T-032, T-033)."""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime
import json
from typing import Any, Optional, Tuple

from pydantic import BaseModel, Field
from sqlalchemy import tuple_
from sqlalchemy.orm import Query


class MalformedCursorError(ValueError):
    """Raised when a pagination cursor cannot be decoded or fails type validation."""

    code = "invalid_cursor"


class CursorParams(BaseModel):
    cursor: Optional[str] = Field(None, description="Cursor for pagination")
    limit: int = Field(20, ge=1, le=100, description="Number of items to return")


def _resolve_sort_columns(
    sort_column_name: str,
    sort_columns: tuple[str, ...] | None,
) -> tuple[str, ...]:
    if sort_columns:
        return tuple(sort_columns)
    if sort_column_name == "id":
        return ("id",)
    return (sort_column_name, "id")


def encode_cursor(data: dict) -> str:
    """Encode a dictionary to a URL-safe base64 string cursor."""
    json_str = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return base64.urlsafe_b64encode(json_str.encode("utf-8")).decode("utf-8")


def decode_cursor(
    cursor: Optional[str],
    *,
    expected_columns: tuple[str, ...] | None = None,
) -> Optional[dict]:
    """Decode and strictly validate a base64 JSON cursor.

    Raises :class:`MalformedCursorError` on any invalid non-empty cursor so
    callers return HTTP 400 instead of silently resetting to page 1.
    """
    if cursor is None or cursor == "":
        return None
    if not isinstance(cursor, str):
        raise MalformedCursorError("Cursor must be a string.")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise MalformedCursorError("Cursor is malformed or not valid base64 JSON.") from exc

    if not isinstance(parsed, dict) or not parsed:
        raise MalformedCursorError("Cursor payload must be a non-empty JSON object.")

    if expected_columns is not None:
        if set(parsed.keys()) != set(expected_columns):
            raise MalformedCursorError(
                f"Cursor keys must match {list(expected_columns)}."
            )
    return parsed


def _coerce_cursor_value(col_name: str, raw_val: Any) -> Any:
    if col_name == "id":
        if isinstance(raw_val, bool) or not isinstance(raw_val, int):
            raise MalformedCursorError("Cursor 'id' must be an integer.")
        return raw_val
    if col_name in {"date_time", "created_at", "updated_at"}:
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise MalformedCursorError(f"Cursor '{col_name}' must be an ISO datetime string.")
        try:
            dt = datetime.fromisoformat(raw_val.replace("Z", "+00:00"))
        except ValueError as exc:
            raise MalformedCursorError(f"Cursor '{col_name}' is not a valid ISO datetime.") from exc
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    if raw_val is None:
        raise MalformedCursorError(f"Cursor '{col_name}' cannot be null.")
    return raw_val


def apply_cursor_pagination(
    query: Query,
    model: Any,
    cursor_params: CursorParams,
    sort_column_name: str = "id",
    descending: bool = True,
    sort_columns: tuple[str, ...] | None = None,
) -> Query:
    """Apply typed composite keyset cursor pagination to a SQLAlchemy query."""
    cols = _resolve_sort_columns(sort_column_name, sort_columns)
    sa_cols = [getattr(model, name) for name in cols]

    # 1. Deterministic ordering across all composite key columns.
    order_exprs = [col.desc() if descending else col.asc() for col in sa_cols]
    query = query.order_by(*order_exprs)

    # 2. Strict composite keyset filter.
    decoded = decode_cursor(cursor_params.cursor, expected_columns=cols)
    if decoded is not None:
        typed_vals = [_coerce_cursor_value(name, decoded[name]) for name in cols]
        if len(sa_cols) == 1:
            query = query.filter(
                sa_cols[0] < typed_vals[0] if descending else sa_cols[0] > typed_vals[0]
            )
        else:
            query = query.filter(
                tuple_(*sa_cols) < tuple(typed_vals)
                if descending
                else tuple_(*sa_cols) > tuple(typed_vals)
            )

    # 3. Fetch limit + 1 to determine has_more without a COUNT(*).
    return query.limit(cursor_params.limit + 1)


def build_cursor_response(
    items: list,
    limit: int,
    sort_column_name: str = "id",
    sort_columns: tuple[str, ...] | None = None,
) -> Tuple[list, Optional[str], bool]:
    """Slice limit + 1 items and emit a composite cursor only when has_more is True."""
    cols = _resolve_sort_columns(sort_column_name, sort_columns)
    has_more = len(items) > limit
    if has_more:
        items = items[:limit]

    next_cursor = None
    if has_more and items:
        last_item = items[-1]
        cursor_payload: dict[str, Any] = {}
        for name in cols:
            val = (
                getattr(last_item, name, None)
                if not isinstance(last_item, dict)
                else last_item.get(name)
            )
            if isinstance(val, (datetime, date)):
                val = val.isoformat()
            if val is not None:
                cursor_payload[name] = val
        if set(cursor_payload.keys()) == set(cols):
            next_cursor = encode_cursor(cursor_payload)

    return items, next_cursor, has_more
