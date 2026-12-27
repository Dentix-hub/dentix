"""Strict guard for disposable synthetic PostgreSQL 15/16 targets (PR-00 / T-001).

Deliberately independent of ``backend.database`` so importing or invoking this
module never triggers implicit ``load_dotenv()`` calls against local ``.env`` files.
Existing callers of ``backend.core.target_guard`` remain untouched.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from backend.core.target_guard import (
    FORBIDDEN_HOST_PATTERNS,
    UnsafeTargetError,
    sanitize_target_url,
)

DISPOSABLE_DB_NAME_RE = re.compile(r"^dentix_synth_[a-z0-9_]{6,48}$")
DISPOSABLE_CLUSTER_PREFIX = "dentix_synth_"
DISPOSABLE_SOCKET_PREFIX = "/tmp/dentix-synth-"
SENTINEL_SCHEMA = "dentix_sentinel"
SENTINEL_TABLE = "_dentix_synthetic_sentinel"
SHARED_SENTINEL_TABLE = "_dentix_shared_target_sentinel"
ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
SUPPORTED_PG_MAJOR_RANGE = (150000, 169999)
DEFAULT_PG_PORT = 5432

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_EGYPT_PHONE_RE = re.compile(r"\b01[0125]\d{8}\b")
_EGYPT_NATIONAL_ID_RE = re.compile(r"\b[23]\d{13}\b")
_CREDENTIAL_URL_RE = re.compile(
    r"postgresql(?:\+\w+)?://[^:\s@/]+:(?!\*{3}@|\[REDACTED\]@)[^@\s/]+@"
)
_SENSITIVE_KEY_RE = re.compile(
    r'"(?:password|passwd|secret|token|api_key|otp_secret|encryption_key|medical_history|patient_name)"\s*:',
    re.IGNORECASE,
)


def _normalize_postgres_url(db_url: str) -> str:
    stripped = (db_url or "").strip()
    if stripped.startswith("postgresql+asyncpg://"):
        return stripped.replace("postgresql+asyncpg://", "postgresql://", 1)
    if stripped.startswith("postgres://"):
        return stripped.replace("postgres://", "postgresql://", 1)
    return stripped


def validate_disposable_url(db_url: str) -> tuple[str, dict[str, Any]]:
    """Validate URL syntax and locality rules for a disposable synthetic PG target.

    Returns ``(sanitized_url, parsed_info)``. Raises ``UnsafeTargetError`` on any
    violation, including default port 5432, non-anchored database names such as
    ``dentix_dev``/``social_prod``/``contest_db``, hosted domains, or missing
    username/database.
    """
    if not db_url or not isinstance(db_url, str) or not db_url.strip():
        raise UnsafeTargetError("Disposable synthetic database URL cannot be empty.")

    raw_scheme = db_url.strip().split("://", 1)[0].lower()
    if raw_scheme not in {"postgresql", "postgresql+asyncpg", "postgres"}:
        raise UnsafeTargetError(
            f"Unsupported database scheme '{raw_scheme}'; PostgreSQL is required."
        )

    norm_url = _normalize_postgres_url(db_url)
    try:
        parsed = urlparse(norm_url)
    except Exception as exc:
        raise UnsafeTargetError(f"Malformed database URL: {exc}") from exc

    query = parse_qs(parsed.query)
    socket_host = (query.get("host") or [""])[0]

    host = (parsed.hostname or "").lower()
    username = parsed.username or ""
    db_name = (parsed.path or "").lstrip("/")

    if not username:
        raise UnsafeTargetError("Disposable synthetic database URL must specify a username.")

    if not db_name:
        raise UnsafeTargetError("Disposable synthetic database URL must specify a database name.")

    if "/" in db_name:
        raise UnsafeTargetError("Database name must not contain path separators.")

    for pattern in FORBIDDEN_HOST_PATTERNS:
        if host and re.search(pattern, host):
            raise UnsafeTargetError(
                f"Database host '{host}' matches forbidden pattern '{pattern}'."
            )
        if socket_host and re.search(pattern, socket_host.lower()):
            raise UnsafeTargetError("Database socket host matches a forbidden pattern.")

    using_socket = False
    if not host and socket_host:
        if not socket_host.startswith(DISPOSABLE_SOCKET_PREFIX) or ".." in socket_host:
            raise UnsafeTargetError(
                f"Unix socket host must be located under '{DISPOSABLE_SOCKET_PREFIX}'."
            )
        using_socket = True
    elif host in ALLOWED_LOOPBACK_HOSTS:
        using_socket = False
    else:
        raise UnsafeTargetError(
            f"Database host '{host}' is not an authorized loopback host "
            f"({', '.join(sorted(ALLOWED_LOOPBACK_HOSTS))})."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeTargetError(f"Invalid database port: {exc}") from exc

    if port is None:
        raise UnsafeTargetError(
            "Disposable synthetic database URL must specify an explicit non-default port."
        )
    if port == DEFAULT_PG_PORT:
        raise UnsafeTargetError(
            f"Default PostgreSQL port {DEFAULT_PG_PORT} is rejected for disposable targets."
        )
    if not (1 <= port <= 65535):
        raise UnsafeTargetError(f"Port {port} is outside valid TCP range.")

    if not DISPOSABLE_DB_NAME_RE.fullmatch(db_name):
        raise UnsafeTargetError(
            f"Database name '{db_name}' does not match required pattern "
            f"{DISPOSABLE_DB_NAME_RE.pattern}."
        )

    sanitized = sanitize_target_url(db_url)
    info: dict[str, Any] = {
        "host": socket_host if using_socket else host,
        "port": port,
        "database": db_name,
        "username": username,
        "is_unix_socket": using_socket,
        "normalized_url": norm_url,
    }
    return sanitized, info


def install_disposable_sentinel(conn, *, pinned_sha: str, run_id: str) -> None:
    """Install the disposable synthetic sentinel table and database comment."""
    if not pinned_sha or not pinned_sha.strip():
        raise ValueError("pinned_sha must be non-empty.")
    if not run_id or not run_id.strip():
        raise ValueError("run_id must be non-empty.")

    from psycopg2 import sql

    clean_sha = pinned_sha.strip()
    clean_run_id = run_id.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{4,80}", clean_run_id):
        raise ValueError("run_id contains unsupported characters.")

    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema}").format(
                schema=sql.Identifier(SENTINEL_SCHEMA)
            )
        )
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {schema}.{tbl} (
                    sentinel_kind TEXT NOT NULL,
                    pinned_sha TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            ).format(
                schema=sql.Identifier(SENTINEL_SCHEMA),
                tbl=sql.Identifier(SENTINEL_TABLE),
            )
        )
        cur.execute(
            sql.SQL("DELETE FROM {schema}.{tbl}").format(
                schema=sql.Identifier(SENTINEL_SCHEMA),
                tbl=sql.Identifier(SENTINEL_TABLE),
            )
        )
        cur.execute(
            sql.SQL(
                "INSERT INTO {schema}.{tbl} (sentinel_kind, pinned_sha, run_id) VALUES (%s, %s, %s)"
            ).format(
                schema=sql.Identifier(SENTINEL_SCHEMA),
                tbl=sql.Identifier(SENTINEL_TABLE),
            ),
            ("disposable_synthetic", clean_sha, clean_run_id),
        )
        cur.execute("SELECT current_database()")
        current_db = cur.fetchone()[0]
        cur.execute(
            sql.SQL("COMMENT ON DATABASE {db} IS %s").format(db=sql.Identifier(current_db)),
            (f"dentix_disposable_synthetic:{clean_run_id}",),
        )
    conn.commit()


def install_shared_target_sentinel(conn, *, label: str = "shared_target") -> None:
    """Install an explicit shared-target sentinel to prove fail-closed rejection."""
    from psycopg2 import sql

    clean_label = (label or "shared_target").strip()
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {schema}").format(
                schema=sql.Identifier(SENTINEL_SCHEMA)
            )
        )
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {schema}.{tbl} (
                    label TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            ).format(
                schema=sql.Identifier(SENTINEL_SCHEMA),
                tbl=sql.Identifier(SHARED_SENTINEL_TABLE),
            )
        )
        cur.execute(
            sql.SQL("INSERT INTO {schema}.{tbl} (label) VALUES (%s)").format(
                schema=sql.Identifier(SENTINEL_SCHEMA),
                tbl=sql.Identifier(SHARED_SENTINEL_TABLE),
            ),
            (clean_label,),
        )
    conn.commit()


def verify_disposable_postgres_target(
    db_url: str, *, expected_sha: str | None = None
) -> dict[str, Any]:
    """Verify URL, PG major version, cluster prefix, and sentinels (read-only).

    Connects directly with ``psycopg2`` in read-only mode and NEVER imports
    ``backend.database``. Returns sanitized metadata on success; raises
    ``UnsafeTargetError`` on any mismatch or missing sentinel.
    """
    sanitized_url, info = validate_disposable_url(db_url)

    import psycopg2

    try:
        conn = psycopg2.connect(
            info["normalized_url"],
            connect_timeout=5,
            options="-c default_transaction_read_only=on",
        )
    except Exception as exc:
        raise UnsafeTargetError(
            f"Unable to connect to disposable PostgreSQL target ({sanitized_url}): {type(exc).__name__}"
        ) from exc

    try:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cur:
            cur.execute("SHOW server_version_num")
            pg_version_num = int(cur.fetchone()[0])
            low, high = SUPPORTED_PG_MAJOR_RANGE
            if not (low <= pg_version_num <= high):
                raise UnsafeTargetError(
                    f"Unsupported PostgreSQL server_version_num {pg_version_num}; "
                    f"expected PG 15 or 16 ({low}..{high})."
                )

            cur.execute("SHOW cluster_name")
            cluster_name = str(cur.fetchone()[0] or "")
            if not cluster_name.startswith(DISPOSABLE_CLUSTER_PREFIX):
                raise UnsafeTargetError(
                    f"Cluster name '{cluster_name}' does not start with "
                    f"required prefix '{DISPOSABLE_CLUSTER_PREFIX}'."
                )

            # Fail closed if any shared-target sentinel is present in either sentinel or public schema.
            cur.execute(
                """
                SELECT
                    (to_regclass(%s) IS NOT NULL)
                    OR (to_regclass(%s) IS NOT NULL)
                """,
                (
                    f"{SENTINEL_SCHEMA}.{SHARED_SENTINEL_TABLE}",
                    f"public.{SHARED_SENTINEL_TABLE}",
                ),
            )
            has_shared_table = bool(cur.fetchone()[0])
            cur.execute(
                """
                SELECT COALESCE(shobj_description(oid, 'pg_database'), '')
                FROM pg_database
                WHERE datname = current_database()
                """
            )
            db_comment = str(cur.fetchone()[0] or "")
            if has_shared_table or "shared_target" in db_comment.lower():
                raise UnsafeTargetError("Shared-target sentinel detected; refusing operation.")

            # Require explicit disposable sentinel table in dedicated schema with exactly one valid row.
            qualified_sentinel = f"{SENTINEL_SCHEMA}.{SENTINEL_TABLE}"
            cur.execute(
                "SELECT to_regclass(%s) IS NOT NULL",
                (qualified_sentinel,),
            )
            has_disposable_table = bool(cur.fetchone()[0])
            if not has_disposable_table:
                raise UnsafeTargetError(
                    f"Missing required disposable sentinel table '{qualified_sentinel}'."
                )

            cur.execute(
                f"SELECT sentinel_kind, pinned_sha, run_id FROM {qualified_sentinel}"
            )
            rows = cur.fetchall()
            if len(rows) != 1:
                raise UnsafeTargetError(
                    f"Expected exactly 1 disposable sentinel row, found {len(rows)}."
                )
            sentinel_kind, pinned_sha, run_id = rows[0]
            if sentinel_kind != "disposable_synthetic":
                raise UnsafeTargetError(
                    f"Unexpected disposable sentinel_kind '{sentinel_kind}'."
                )
            if not run_id or not str(run_id).strip():
                raise UnsafeTargetError("Disposable sentinel run_id is empty.")
            if expected_sha and str(pinned_sha) != str(expected_sha):
                raise UnsafeTargetError(
                    f"Disposable sentinel pinned_sha '{pinned_sha}' does not match "
                    f"expected SHA '{expected_sha}'."
                )

        conn.rollback()
    finally:
        conn.close()

    return {
        "sanitized_url": sanitized_url,
        "pg_version_num": pg_version_num,
        "cluster_name": cluster_name,
        "pinned_sha": str(pinned_sha),
        "run_id": str(run_id),
    }


def assert_no_pii_in_payload(
    payload_text: str, forbidden_tokens: list[str] | None = None
) -> None:
    """Assert that serialized audit/log output contains no credentials or PII."""
    text = payload_text or ""
    if _CREDENTIAL_URL_RE.search(text):
        raise ValueError("Payload leaked credential-bearing database URL.")
    if _EMAIL_RE.search(text):
        raise ValueError("Payload leaked an email address.")
    if _EGYPT_PHONE_RE.search(text):
        raise ValueError("Payload leaked an Egyptian mobile phone number.")
    if _EGYPT_NATIONAL_ID_RE.search(text):
        raise ValueError("Payload leaked an Egyptian national ID.")
    if _SENSITIVE_KEY_RE.search(text):
        raise ValueError("Payload leaked a sensitive key name.")
    for token in forbidden_tokens or []:
        if token and token in text:
            raise ValueError("Payload leaked a forbidden synthetic token.")
