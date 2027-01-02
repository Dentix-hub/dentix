"""Regression coverage for database values exposed in errors and historical log exports."""

import csv
import io
import logging
import traceback
from unittest.mock import AsyncMock

import anyio
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from backend import database, models
from backend.core.logging_sanitizer import sanitize_stack_trace, sanitize_text
from backend.main import app
from backend.middleware import error_logging
from backend.services.backup_service import backup_engine

MARKER = "SyntheticOnly9136"
LEGACY = (
    f"IntegrityError: duplicate value {MARKER}\n"
    f"DETAIL: Key (label)=({MARKER}) already exists.\n"
    f"[SQL: INSERT INTO example VALUES ('{MARKER}')]\n"
    f"[parameters: [('x]y', '{MARKER}'),\n('{MARKER}', 'z')]]"
)


def test_application_engines_hide_bound_values():
    for engine in (
        database.engine,
        database.async_engine.sync_engine,
        backup_engine.sync_engine,
    ):
        assert engine.hide_parameters


@pytest.mark.asyncio
async def test_real_statement_error_keeps_bound_values_out_of_exception_and_logs():
    async with database.async_engine.connect() as conn:
        with pytest.raises(DBAPIError) as caught:
            await conn.execute(
                text("SELECT :value FROM missing_synthetic_test_table"),
                {"value": MARKER},
            )
    assert MARKER not in str(caught.value)
    assert MARKER not in sanitize_stack_trace(
        "".join(traceback.format_exception(caught.value))
    )


@pytest.mark.parametrize(
    "error",
    [
        LEGACY,
        f"[parameters: ('{MARKER}', ... [TRUNCATED]",
        f"(psycopg2.errors.UniqueViolation) duplicate key\nDETAIL: Key (test)=({MARKER})",
        f"asyncpg.exceptions.DataError: invalid input for query argument $1: '{MARKER}'",
        f"DETAIL: Failing row contains ({MARKER}, null).",
    ],
)
def test_legacy_database_error_is_opaque(error):
    for value in (sanitize_text(error), sanitize_stack_trace(error)):
        assert MARKER not in value
        assert "INSERT INTO" not in value
        assert value


@pytest.mark.asyncio
async def test_database_exception_safe_across_persistence_uvicorn_and_alert(
    monkeypatch,
):
    save, alert = AsyncMock(), AsyncMock()
    monkeypatch.setattr(error_logging, "_persist_system_error", save)
    monkeypatch.setattr(error_logging, "dispatch_operational_alert", alert)
    monkeypatch.setattr(error_logging, "get_trace_id", lambda: "abcde12345")

    async def failing_app(scope, receive, send):
        raise IntegrityError(None, None, ValueError(MARKER))

    with pytest.raises(IntegrityError) as caught:
        await error_logging.ErrorLoggingMiddleware(failing_app)(
            {"type": "http", "method": "POST", "path": "/test", "headers": []},
            AsyncMock(),
            AsyncMock(),
        )
    save.assert_awaited_once()
    alert.assert_awaited_once()
    assert MARKER not in str(alert.await_args)
    assert alert.await_args.kwargs["trace_id"] == "abcde12345"
    assert MARKER not in save.await_args.kwargs["error_msg"]
    assert MARKER not in save.await_args.kwargs["stack_trace"]
    assert "abcde12345" in save.await_args.kwargs["error_msg"]
    # Uvicorn logs the re-raised exception with its own standard formatter.
    exc = caught.value
    logger = logging.getLogger("uvicorn.error")
    record = logger.makeRecord(
        logger.name,
        logging.ERROR,
        __file__,
        1,
        "ASGI error",
        (),
        (type(exc), exc, exc.__traceback__),
    )
    assert logger.filter(record)
    assert MARKER not in logging.Formatter().format(record)


def test_historical_database_error_is_hidden_on_read_and_export(
    client, super_admin_headers
):
    async def seed():
        async for db in app.dependency_overrides[database.get_async_db]():
            db.add(
                models.SystemError(
                    level="ERROR",
                    source="BACKEND",
                    path="/legacy-sql",
                    message=f"driver error {MARKER}",
                    stack_trace=LEGACY,
                )
            )
            await db.commit()
            break

    anyio.run(seed)
    for endpoint in (
        "/admin/system/logs",
        "/system/logs",
        "/appointments/debug-errors",
        "/admin/system/logs/export",
    ):
        response = client.get("/api/v1" + endpoint, headers=super_admin_headers)
        assert response.status_code == 200
        assert "/legacy-sql" in response.text
        assert MARKER not in response.text
        assert "INSERT INTO" not in response.text
    row = next(
        r
        for r in csv.DictReader(io.StringIO(response.text))
        if r["Path"] == "/legacy-sql"
    )
    assert row["Message"] and row["Stack Trace"]


def test_unmarked_driver_exception_as_logging_argument_is_opaque():
    import sqlite3
    from backend.core.logging_sanitizer import BoundedSanitizingFilter, sanitize_dict

    driver_error = sqlite3.IntegrityError(MARKER)
    for msg, args in (("Write failed: %s", (driver_error,)), (driver_error, ())):
        record = logging.LogRecord(
            "fixture", logging.ERROR, __file__, 1, msg, args, None
        )
        assert BoundedSanitizingFilter().filter(record)
        assert MARKER not in record.getMessage()
    assert MARKER not in str(sanitize_dict({"errors": [driver_error]}))


def test_non_database_trace_is_preserved():
    from backend.core.logging_sanitizer import safe_error_details

    ordinary = (
        "HTTP 409 response (payment_period_closed)",
        "RuntimeError: retry later",
    )
    assert safe_error_details(*ordinary) == ordinary


@pytest.mark.asyncio
async def test_unhandled_database_failure_leaves_only_safe_request_state():
    from fastapi import Request
    from backend.main import unhandled_exception_handler

    request = Request({"type": "http", "method": "POST", "path": "/test", "headers": []})
    error = IntegrityError(None, None, ValueError(MARKER))
    response = await unhandled_exception_handler(request, error)
    assert response.status_code == 500
    assert MARKER not in request.state.error_detail
    assert MARKER not in request.state.stack_trace
    assert MARKER.encode() not in response.body
