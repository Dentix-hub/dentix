#!/usr/bin/env python3
"""
Preflight Migrations Script — Run BEFORE starting the application.

This script is the ONLY way database migrations should be applied in
production.

Legacy note
-----------
The historical Alembic chain starts after Dentix already had a core schema;
its first revision is intentionally a no-op and later revisions assume tables
such as ``tenants`` and ``users`` already exist. Rewriting those applied
historical revisions would be unsafe for existing deployments.

Therefore preflight has two explicit paths:

* Existing versioned schema: run ``alembic upgrade head`` normally.
* Truly empty schema: create the *current* SQLAlchemy model baseline, install
  the PostgreSQL RLS invariants that ``metadata.create_all`` cannot guarantee,
  then stamp Alembic at head. No historical/data migration is skipped for an
  existing versioned database.

Fresh bootstrap is resumable. A private marker table is committed before any
model DDL. If model/RLS/stamp work is interrupted, the next preflight run sees
that marker and resumes the fresh-baseline path instead of mistaking a partial
bootstrap for a legacy production schema.

Usage:
    python -m backend.scripts.preflight_migrations

Exit codes:
    0 — Migrations/bootstrap applied successfully
    1 — Migration/bootstrap/health check failed (deployment should abort)
"""

import logging
import os
import sys
from typing import Iterable

from sqlalchemy import create_engine, inspect, text

# Ensure project root is in path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT_ROOT)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("preflight_migrations")

# Internal marker used only while creating a brand-new current-schema baseline.
# It is intentionally not part of SQLAlchemy metadata or Alembic history.
BOOTSTRAP_MARKER = "_dentix_fresh_bootstrap"

# Canonical current PostgreSQL tenant-isolation contract. It extends the
# historical bf6c75e1c3d3 migration when later/current tenant-owned models need
# the same ENABLE + FORCE + tenant-policy invariants. Fresh databases cannot
# replay the historical chain from base, so this tuple is authoritative for
# the explicit post-create_all RLS installation and health verification.
# `notifications` is intentionally outside this generic tuple. It is still a
# FORCE-RLS table, but its valid visibility contract includes current-tenant
# rows plus deliberately global rows (`is_global = true` or tenant_id NULL).
# `_install_postgresql_rls()` installs that custom policy immediately after the
# generic loop, and `run_migration_health_check()` verifies it explicitly.

# Canonical Clinical VNext G1 additive core tables
CLINICAL_G1_TABLES: tuple[str, ...] = (
    "clinical_work_items",
    "clinical_work_item_targets",
    "clinical_treatment_plans",
    "clinical_treatment_plan_phases",
    "clinical_treatment_plan_items",
    "care_sessions",
    "care_session_steps",
    "clinical_events",
    "clinical_event_targets",
    "care_observations",
    "workflow_templates",
    "next_visit_requests",
    "clinical_attachment_links",
)
CARE_WORKFLOW_TABLES = ("care_session_procedures", "care_session_drafts")

RLS_TABLES = (
    "users",
    "patients",
    "tooth_status",
    "prescriptions",
    "attachments",
    "saved_medications",
    "appointments",
    "treatments",
    "treatment_sessions",
    "laboratories",
    "lab_orders",
    "procedures",
    "procedure_chart_styles",
    "payments",
    "expenses",
    "salary_payments",
    "lab_payments",
    "subscription_payments",
    "subscription_checkouts",
    "subscription_renewal_requests",
    "insurance_providers",
    "price_lists",
    "warehouses",
    "materials",
    "material_categories",
    "batches",
    "stock_items",
    "material_sessions",
    "stock_movements",
    "procedure_material_weights",
    "material_learning_logs",
    "treatment_material_usages",
    "audit_logs",
    "support_messages",
    "tenant_features",
    "tenant_number_counters",
    "background_jobs",
    "system_errors",
    "ai_logs",
    "security_events",
    "domain_events",
    "processed_events",
    "push_subscriptions",
    *CLINICAL_G1_TABLES,
    *CARE_WORKFLOW_TABLES,
    "clinical_projection_coverages",
    "clinical_charges",
    "user_onboarding_state",
    "tenant_data_operations",
    "google_oauth_attempts",
    "commercial_tenant_overrides",
    "ai_quota_windows",
    "ai_reservations",
    "assistant_conversations",
    "assistant_messages",
    "assistant_action_drafts",
    "assistant_executions",
    "assistant_request_runs",
    "assistant_deletion_records",
    "patient_account_adjustments",
    "state_transitions_audit",
    "treatment_recovery_outreach",
    "medical_alert_confirmations",
    "installment_plans",
    "installment_items",
    "installment_payment_allocations",
    "payment_allocations",
    "doctor_compensation_policies",
    "commission_period_locks",
    "doctor_commission_postings",
    "financial_intents",
    "treatment_plan_share_links",
    "share_access_audit",
)

CHILD_TENANT_RELATIONSHIPS = (
    ("tooth_status", "patient_id", "patients", False),
    ("prescriptions", "patient_id", "patients", False),
    ("attachments", "patient_id", "patients", False),
    ("material_sessions", "stock_item_id", "stock_items", False),
    ("stock_movements", "stock_item_id", "stock_items", False),
    ("material_sessions", "patient_id", "patients", True),
    # Phase G1: Clinical VNext Core Child Tenant Relationships
    ("clinical_work_items", "patient_id", "patients", False),
    ("clinical_work_items", "created_by_user_id", "users", True),
    ("clinical_work_item_targets", "work_item_id", "clinical_work_items", False),
    ("clinical_treatment_plans", "patient_id", "patients", False),
    ("clinical_treatment_plans", "created_by_user_id", "users", True),
    ("clinical_treatment_plan_phases", "plan_id", "clinical_treatment_plans", False),
    ("clinical_treatment_plan_items", "phase_id", "clinical_treatment_plan_phases", False),
    ("clinical_treatment_plan_items", "work_item_id", "clinical_work_items", False),
    ("care_sessions", "patient_id", "patients", False),
    ("care_sessions", "appointment_id", "appointments", True),
    ("care_sessions", "provider_user_id", "users", True),
    ("care_session_steps", "care_session_id", "care_sessions", False),
    ("care_session_steps", "work_item_id", "clinical_work_items", True),
    # Care-session workflow tables need the same guards on a fresh bootstrap
    # as on the Alembic upgrade path (b1c2d3e4f5a6).
    ("care_session_procedures", "care_session_id", "care_sessions", False),
    ("care_session_procedures", "work_item_id", "clinical_work_items", False),
    ("care_session_drafts", "patient_id", "patients", False),
    ("care_session_drafts", "care_session_id", "care_sessions", True),
    ("clinical_events", "patient_id", "patients", False),
    ("clinical_events", "work_item_id", "clinical_work_items", True),
    ("clinical_events", "care_session_id", "care_sessions", True),
    ("clinical_events", "actor_user_id", "users", True),
    ("clinical_event_targets", "event_id", "clinical_events", False),
    ("care_observations", "patient_id", "patients", False),
    ("care_observations", "care_session_id", "care_sessions", False),
    ("care_observations", "step_id", "care_session_steps", True),
    ("care_observations", "work_item_id", "clinical_work_items", True),
    ("care_observations", "recorded_by_user_id", "users", True),
    ("next_visit_requests", "patient_id", "patients", False),
    ("next_visit_requests", "care_session_id", "care_sessions", True),
    ("next_visit_requests", "work_item_id", "clinical_work_items", True),
    ("next_visit_requests", "requested_by_user_id", "users", True),
    ("clinical_attachment_links", "attachment_id", "attachments", False),
    ("clinical_attachment_links", "patient_id", "patients", False),
    ("clinical_attachment_links", "work_item_id", "clinical_work_items", True),
    ("clinical_attachment_links", "care_session_id", "care_sessions", True),
    ("clinical_attachment_links", "clinical_event_id", "clinical_events", True),
    # Clinical Projection Coverage
    ("clinical_projection_coverages", "patient_id", "patients", False),
    # Phase G13 / S26: Inventory Usage Care Session & Work Item Links
    ("treatment_material_usages", "care_session_id", "care_sessions", True),
    ("treatment_material_usages", "work_item_id", "clinical_work_items", True),
    # Phase G12 / S27: Lab Order Work Item Link
    ("lab_orders", "work_item_id", "clinical_work_items", True),
    ("lab_orders", "treatment_id", "treatments", True),
    # Lab Debt vs Paid: Lab Payment Order Link (Slice L1)
    ("lab_payments", "lab_order_id", "lab_orders", True),
    # Phase G14 / S32: Clinical Charges
    ("clinical_charges", "patient_id", "patients", False),
    ("clinical_charges", "work_item_id", "clinical_work_items", False),
    ("clinical_charges", "care_session_id", "care_sessions", True),
    ("clinical_charges", "doctor_id", "users", True),
    ("clinical_charges", "legacy_treatment_id", "treatments", True),
    # Onboarding Checklist State User Link
    ("user_onboarding_state", "user_id", "users", False),
    # AI Reservation Ledger Window and User Links (PR-07)
    ("ai_reservations", "window_id", "ai_quota_windows", False),
    ("ai_reservations", "user_id", "users", True),
    # AI Assistant Conversations User & Patient Links (T011 / A03)
    ("assistant_conversations", "owner_user_id", "users", False),
    ("assistant_conversations", "patient_id", "patients", True),
    # AI Assistant Action Drafts & Executions Links (T012 / A03)
    ("assistant_action_drafts", "owner_user_id", "users", False),
    ("assistant_action_drafts", "patient_id", "patients", True),
    ("assistant_action_drafts", "care_session_id", "care_sessions", True),
    ("assistant_executions", "owner_user_id", "users", False),
    ("assistant_executions", "patient_id", "patients", True),
    ("assistant_executions", "care_session_id", "care_sessions", True),
    # AI Assistant Request Runs User Link (T013 / A03)
    ("assistant_request_runs", "owner_user_id", "users", False),
    ("assistant_deletion_records", "owner_user_id", "users", False),
    # Patient Account Adjustments Parent Tenant Links
    ("patient_account_adjustments", "patient_id", "patients", False),
    ("patient_account_adjustments", "counterparty_patient_id", "patients", True),
    ("patient_account_adjustments", "doctor_id", "users", True),
    ("patient_account_adjustments", "created_by_user_id", "users", True),
    ("patient_account_adjustments", "voided_by_user_id", "users", True),
)

# Phase G14 / S32: direct parent-patient checks for clinical_charges (kept separate from
# the G1 tuple, which is locked in parity with migration f4a5b6c7d8e9).
CLINICAL_CHARGES_DIRECT_PARENT_PATIENT_RELATIONSHIPS = (
    ("clinical_charges", "work_item_id", "clinical_work_items", False),
    ("clinical_charges", "care_session_id", "care_sessions", True),
)

CLINICAL_G1_DIRECT_PARENT_PATIENT_RELATIONSHIPS = (
    ("clinical_attachment_links", "attachment_id", "attachments", False),
    ("clinical_attachment_links", "work_item_id", "clinical_work_items", True),
    ("clinical_attachment_links", "care_session_id", "care_sessions", True),
    ("clinical_attachment_links", "clinical_event_id", "clinical_events", True),
    ("care_sessions", "appointment_id", "appointments", True),
    ("care_observations", "care_session_id", "care_sessions", False),
    ("care_observations", "work_item_id", "clinical_work_items", True),
    ("clinical_events", "work_item_id", "clinical_work_items", True),
    ("clinical_events", "care_session_id", "care_sessions", True),
    ("next_visit_requests", "care_session_id", "care_sessions", True),
    ("next_visit_requests", "work_item_id", "clinical_work_items", True),
)

SPECIALIZED_G1_PATIENT_TRIGGERS = (
    ("clinical_treatment_plan_items", "trg_ctpi_phase_work_item_patient"),
    ("care_session_steps", "trg_css_session_work_item_patient"),
    ("care_observations", "trg_co_step_care_session_match"),
)


def _child_patient_trigger_name(table: str, child_key: str) -> str:
    return f"trg_{table}_{child_key}_parent_patient"


def _get_all_g1_patient_triggers() -> set[str]:
    names = {
        _child_patient_trigger_name(table, child_key)
        for table, child_key, _, _ in CLINICAL_G1_DIRECT_PARENT_PATIENT_RELATIONSHIPS
    }
    names.update(trg for _, trg in SPECIALIZED_G1_PATIENT_TRIGGERS)
    return names


def _get_clinical_charges_patient_triggers() -> set[str]:
    return {
        _child_patient_trigger_name(table, child_key)
        for table, child_key, _, _ in CLINICAL_CHARGES_DIRECT_PARENT_PATIENT_RELATIONSHIPS
    }


_OWNERSHIP_PROBE_TABLES: tuple[str, ...] = (
    "treatment_material_usages",
    "lab_orders",
    "tenants",
)


def _normalize_db_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    db_url = raw_url.strip().strip("'").strip('"')
    if not db_url:
        return None
    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)
    # Preflight is synchronous. Normalize an async SQLAlchemy URL if an
    # operator supplied one explicitly.
    if db_url.startswith("postgresql+asyncpg://"):
        db_url = db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return db_url


def _postgresql_probe_url(db_url: str) -> str:
    """Ensure probe connections honor DB_SSL_MODE and Supabase :6543 SSL without mutating stored URLs."""
    try:
        from sqlalchemy.engine.url import make_url

        parsed = make_url(db_url)
        if parsed.get_backend_name() != "postgresql":
            return db_url
        if "sslmode" in parsed.query:
            return db_url
        explicit_ssl = (os.getenv("DB_SSL_MODE") or "").strip()
        if explicit_ssl:
            return parsed.update_query_dict({"sslmode": explicit_ssl}).render_as_string(
                hide_password=False
            )
        if parsed.port == 6543:
            return parsed.update_query_dict({"sslmode": "require"}).render_as_string(
                hide_password=False
            )
    except Exception:
        pass
    return db_url


def _postgresql_database_identity(db_url: str) -> tuple | None:
    """Fetch server-side PostgreSQL identity tuple to match split-host/pooler URLs safely."""
    probe_url = _postgresql_probe_url(db_url)
    if not probe_url.startswith("postgresql://"):
        return None
    id_engine = None
    try:
        id_engine = create_engine(
            probe_url,
            connect_args={"connect_timeout": 10},
        )
        with id_engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT current_database() AS db_name,
                           d.oid AS db_oid,
                           pg_postmaster_start_time() AS server_start,
                           (
                               SELECT c.oid
                                 FROM pg_class c
                                 JOIN pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = current_schema()
                                  AND c.relname = 'alembic_version'
                                LIMIT 1
                           ) AS alembic_oid,
                           (
                               SELECT c.oid
                                 FROM pg_class c
                                 JOIN pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = current_schema()
                                  AND c.relname = 'tenants'
                                LIMIT 1
                           ) AS tenants_oid
                      FROM pg_database d
                     WHERE d.datname = current_database()
                    """
                )
            ).first()
            if not row:
                return None
            return tuple(row)
    except Exception as exc:
        logger.debug("[PREFLIGHT] Database identity probe failed (%s)", type(exc).__name__)
        return None
    finally:
        if id_engine is not None:
            id_engine.dispose()


def _same_database_target(url_a: str | None, url_b: str | None) -> bool:
    if not url_a or not url_b:
        return False
    try:
        from sqlalchemy.engine.url import make_url

        parsed_a = make_url(url_a)
        parsed_b = make_url(url_b)
        if (
            parsed_a.get_backend_name() != "postgresql"
            or parsed_b.get_backend_name() != "postgresql"
        ):
            return False
        db_a = parsed_a.database or ""
        db_b = parsed_b.database or ""
        if not db_a or db_a != db_b:
            return False
        if (parsed_a.host or "").lower() == (parsed_b.host or "").lower():
            return True
    except Exception:
        return False

    ident_a = _postgresql_database_identity(url_a)
    if ident_a is None:
        return False
    ident_b = _postgresql_database_identity(url_b)
    if ident_b is None:
        return False
    return ident_a == ident_b


def _probe_postgresql_candidate(db_url: str) -> dict | None:
    """Inspect current_user and table ownership for a PostgreSQL candidate URL."""
    if not db_url.startswith("postgresql://"):
        return None
    probe_url = _postgresql_probe_url(db_url)
    probe_engine = None
    try:
        probe_engine = create_engine(
            probe_url,
            connect_args={"connect_timeout": 15},
        )
        with probe_engine.connect() as conn:
            user_row = conn.execute(
                text("SELECT current_user, session_user")
            ).first()
            current_user = str(user_row[0]) if user_row else ""
            session_user = str(user_row[1]) if user_row else ""
            rows = conn.execute(
                text(
                    """
                    SELECT tablename,
                           tableowner,
                           pg_has_role(current_user, tableowner, 'USAGE') AS has_usage,
                           pg_has_role(current_user, tableowner, 'MEMBER') AS is_member
                      FROM pg_tables
                     WHERE schemaname = current_schema()
                       AND tablename = ANY(:tables)
                    """
                ),
                {"tables": list(_OWNERSHIP_PROBE_TABLES)},
            ).fetchall()
            tables_info: dict[str, dict[str, object]] = {}
            usage_count = 0
            member_count = 0
            set_role_target: str | None = None
            for tablename, tableowner, has_usage, is_member in rows:
                t_name = str(tablename)
                t_owner = str(tableowner)
                u_ok = bool(has_usage)
                m_ok = bool(is_member)
                tables_info[t_name] = {
                    "owner": t_owner,
                    "has_usage": u_ok,
                    "is_member": m_ok,
                }
                if u_ok:
                    usage_count += 1
                if m_ok:
                    member_count += 1
                if m_ok and not u_ok and not set_role_target:
                    set_role_target = t_owner
            return {
                "current_user": current_user,
                "session_user": session_user,
                "tables": tables_info,
                "usage_count": usage_count,
                "member_count": member_count,
                "total_probed": len(tables_info),
                "set_role_target": set_role_target,
            }
    except Exception as exc:
        logger.debug("[PREFLIGHT] Candidate probe failed (%s)", type(exc).__name__)
        return None
    finally:
        if probe_engine is not None:
            probe_engine.dispose()


def _database_url() -> str | None:
    explicit_url = _normalize_db_url(
        os.getenv("MIGRATION_DATABASE_URL") or os.getenv("OWNER_DATABASE_URL")
    )
    if explicit_url:
        return explicit_url

    app_url = _normalize_db_url(os.getenv("DATABASE_URL"))
    if not app_url:
        return None

    if not app_url.startswith("postgresql://"):
        return app_url

    alt_candidates: list[tuple[str, str]] = []
    for env_name in ("SYSTEM_DATABASE_URL", "BACKUP_SOURCE_DATABASE_URL"):
        alt_url = _normalize_db_url(os.getenv(env_name))
        if alt_url and alt_url != app_url and _same_database_target(app_url, alt_url):
            alt_candidates.append((env_name, alt_url))

    if not alt_candidates:
        return app_url

    app_probe = _probe_postgresql_candidate(app_url)
    if not app_probe:
        return app_url

    total_probed = int(app_probe.get("total_probed", 0))
    app_usage = int(app_probe.get("usage_count", 0))
    if total_probed > 0 and app_usage == total_probed:
        return app_url

    best_source = "DATABASE_URL"
    best_url = app_url
    best_probe = app_probe
    best_score = (app_usage, int(app_probe.get("member_count", 0)))

    for env_name, alt_url in alt_candidates:
        alt_probe = _probe_postgresql_candidate(alt_url)
        if not alt_probe:
            continue
        alt_score = (
            int(alt_probe.get("usage_count", 0)),
            int(alt_probe.get("member_count", 0)),
        )
        logger.info(
            "[PREFLIGHT] PostgreSQL ownership probe: %s user=%r tables=%s (score=%s vs DATABASE_URL user=%r score=%s)",
            env_name,
            alt_probe.get("current_user"),
            alt_probe.get("tables"),
            alt_score,
            app_probe.get("current_user"),
            best_score,
        )
        if alt_score > best_score:
            best_source = env_name
            best_url = alt_url
            best_probe = alt_probe
            best_score = alt_score

    if best_source != "DATABASE_URL":
        logger.info(
            "[PREFLIGHT] Selecting %s (user=%r) for schema migrations because DATABASE_URL (user=%r) does not own existing schema tables.",
            best_source,
            best_probe.get("current_user"),
            app_probe.get("current_user"),
        )

    set_role_target = best_probe.get("set_role_target")
    if isinstance(set_role_target, str) and set_role_target:
        os.environ["DENTIX_MIGRATION_SET_ROLE"] = set_role_target

    return best_url


def _alembic_config(db_url: str | None = None):
    from alembic.config import Config

    ini_candidates = [
        os.path.join(PROJECT_ROOT, "backend", "alembic.ini"),
        os.path.join(PROJECT_ROOT, "alembic.ini"),
        os.path.join(os.getcwd(), "alembic.ini"),
    ]
    ini_path = next((path for path in ini_candidates if os.path.exists(path)), None)
    if not ini_path:
        raise RuntimeError(f"alembic.ini not found; searched: {ini_candidates}")

    logger.info("[PREFLIGHT] Using alembic.ini: %s", ini_path)
    cfg = Config(ini_path)
    resolved_url = db_url or _database_url()
    if resolved_url:
        cfg.set_main_option("sqlalchemy.url", resolved_url.replace("%", "%%"))
    return cfg


def _table_names(engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _user_tables(engine) -> set[str]:
    """Return application tables, excluding migration/bootstrap bookkeeping."""
    return _table_names(engine) - {"alembic_version", BOOTSTRAP_MARKER}


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _ensure_bootstrap_marker(engine) -> None:
    """Persist a resumable marker before any fresh-schema model DDL."""
    with engine.begin() as connection:
        connection.execute(
            text(
                f'''CREATE TABLE IF NOT EXISTS "{BOOTSTRAP_MARKER}" (
                    id INTEGER PRIMARY KEY,
                    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )'''
            )
        )
        if connection.dialect.name == "postgresql":
            connection.execute(
                text(
                    f'''INSERT INTO "{BOOTSTRAP_MARKER}" (id)
                        VALUES (1)
                        ON CONFLICT (id) DO NOTHING'''
                )
            )
        else:
            connection.execute(
                text(
                    f'''INSERT OR IGNORE INTO "{BOOTSTRAP_MARKER}" (id)
                        VALUES (1)'''
                )
            )


def _drop_bootstrap_marker(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text(f'DROP TABLE IF EXISTS "{BOOTSTRAP_MARKER}"'))


def _drop_postgresql_table_policies(connection, table: str) -> None:
    """Remove create_all hook policies before installing the canonical policy."""
    policy_names = list(
        connection.execute(
            text(
                """SELECT policyname
                     FROM pg_policies
                    WHERE schemaname = current_schema()
                      AND tablename = :table"""
            ),
            {"table": table},
        ).scalars()
    )
    preparer = connection.dialect.identifier_preparer
    quoted_table = preparer.quote(table)
    for policy_name in policy_names:
        quoted_policy = preparer.quote(policy_name)
        connection.execute(
            text(f"DROP POLICY IF EXISTS {quoted_policy} ON {quoted_table}")
        )


def _child_tenant_trigger_name(table: str, child_key: str) -> str:
    if table == "material_sessions" and child_key == "patient_id":
        return "trg_material_sessions_patient_tenant"
    if table in ("tooth_status", "prescriptions", "attachments", "material_sessions", "stock_movements") and child_key in ("patient_id", "stock_item_id"):
        return f"trg_{table}_parent_tenant"
    if table == "patient_account_adjustments":
        return f"trg_paa_{child_key}_parent_tenant"
    return f"trg_{table}_{child_key}_parent_tenant"


def _install_postgresql_assistant_owner_policies(connection) -> None:
    """Install fail-closed AS RESTRICTIVE owner policies for assistant tables."""
    if connection.dialect.name != "postgresql":
        return

    existing_tables = set(inspect(connection).get_table_names())
    direct_owner_expr = (
        "owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
    )
    msg_owner_expr = (
        "EXISTS ("
        "SELECT 1 FROM assistant_conversations c "
        "WHERE c.id = assistant_messages.conversation_id "
        "AND c.tenant_id = assistant_messages.tenant_id "
        "AND c.owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
        ")"
    )
    for table_name, expr in (
        ("assistant_conversations", direct_owner_expr),
        ("assistant_messages", msg_owner_expr),
        ("assistant_action_drafts", direct_owner_expr),
        ("assistant_executions", direct_owner_expr),
        ("assistant_request_runs", direct_owner_expr),
        ("assistant_deletion_records", direct_owner_expr),
    ):
        if table_name not in existing_tables:
            continue
        policy_name = f"{table_name}_owner_policy"
        connection.execute(
            text(f'DROP POLICY IF EXISTS "{policy_name}" ON "{table_name}"')
        )
        connection.execute(
            text(
                f'''CREATE POLICY "{policy_name}"
                    ON "{table_name}"
                    AS RESTRICTIVE
                    FOR ALL
                    USING ({expr})
                    WITH CHECK ({expr})'''
            )
        )


def _install_postgresql_assistant_ref_triggers(connection) -> None:
    """Install tenant+owner reference integrity triggers for assistant drafts and executions."""
    if connection.dialect.name != "postgresql":
        return

    existing_tables = set(inspect(connection).get_table_names())
    if "assistant_action_drafts" in existing_tables:
        connection.execute(
            text(
                """
                DO $do$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_proc WHERE proname = 'dentix_assert_assistant_draft_refs'
                    ) THEN
                        EXECUTE $create_func$
                            CREATE FUNCTION dentix_assert_assistant_draft_refs()
                            RETURNS trigger LANGUAGE plpgsql AS $$
                            BEGIN
                                IF NEW.depends_on_draft_id IS NOT NULL AND (
                                    TG_OP = 'INSERT'
                                    OR NEW.depends_on_draft_id IS DISTINCT FROM OLD.depends_on_draft_id
                                    OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                    OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                                ) THEN
                                    IF NOT EXISTS (
                                        SELECT 1
                                        FROM assistant_action_drafts d
                                        WHERE d.id = NEW.depends_on_draft_id
                                          AND d.tenant_id = NEW.tenant_id
                                          AND d.owner_user_id = NEW.owner_user_id
                                    ) THEN
                                        RAISE EXCEPTION 'Draft dependency tenant/owner mismatch on %', TG_TABLE_NAME;
                                    END IF;
                                END IF;
                                RETURN NEW;
                            END;
                            $$;
                        $create_func$;
                    END IF;
                END $do$;
                """
            )
        )
        connection.execute(
            text(
                'DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_refs_owner" '
                'ON "assistant_action_drafts"'
            )
        )
        connection.execute(
            text(
                '''CREATE TRIGGER "trg_assistant_action_drafts_refs_owner"
                    BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, depends_on_draft_id
                    ON "assistant_action_drafts"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_draft_refs()'''
            )
        )

    if "assistant_executions" in existing_tables:
        connection.execute(
            text(
                """
                DO $do$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_proc WHERE proname = 'dentix_assert_assistant_execution_refs'
                    ) THEN
                        EXECUTE $create_func$
                            CREATE FUNCTION dentix_assert_assistant_execution_refs()
                            RETURNS trigger LANGUAGE plpgsql AS $$
                            BEGIN
                                IF NEW.conversation_id IS NOT NULL AND (
                                    TG_OP = 'INSERT'
                                    OR NEW.conversation_id IS DISTINCT FROM OLD.conversation_id
                                    OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                    OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                                ) THEN
                                    IF NOT EXISTS (
                                        SELECT 1
                                        FROM assistant_conversations c
                                        WHERE c.id = NEW.conversation_id
                                          AND c.tenant_id = NEW.tenant_id
                                          AND c.owner_user_id = NEW.owner_user_id
                                    ) THEN
                                        RAISE EXCEPTION 'Execution conversation tenant/owner mismatch on %', TG_TABLE_NAME;
                                    END IF;
                                END IF;

                                IF NEW.draft_id IS NOT NULL AND (
                                    TG_OP = 'INSERT'
                                    OR NEW.draft_id IS DISTINCT FROM OLD.draft_id
                                    OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                    OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                                    OR NEW.action_id IS DISTINCT FROM OLD.action_id
                                    OR NEW.draft_version IS DISTINCT FROM OLD.draft_version
                                    OR NEW.conversation_id IS DISTINCT FROM OLD.conversation_id
                                ) THEN
                                    IF NOT EXISTS (
                                        SELECT 1
                                        FROM assistant_action_drafts d
                                        WHERE d.id = NEW.draft_id
                                          AND d.tenant_id = NEW.tenant_id
                                          AND d.owner_user_id = NEW.owner_user_id
                                          AND d.action_id = NEW.action_id
                                          AND d.version = NEW.draft_version
                                          AND (NEW.conversation_id IS NULL OR d.conversation_id = NEW.conversation_id)
                                    ) THEN
                                        RAISE EXCEPTION 'Execution draft tenant/owner/identity mismatch on %', TG_TABLE_NAME;
                                    END IF;
                                END IF;
                                RETURN NEW;
                            END;
                            $$;
                        $create_func$;
                    END IF;
                END $do$;
                """
            )
        )
        connection.execute(
            text(
                'DROP TRIGGER IF EXISTS "trg_assistant_executions_refs_owner" '
                'ON "assistant_executions"'
            )
        )
        connection.execute(
            text(
                '''CREATE TRIGGER "trg_assistant_executions_refs_owner"
                    BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, conversation_id, draft_id, action_id, draft_version
                    ON "assistant_executions"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_execution_refs()'''
            )
        )

    if "assistant_request_runs" in existing_tables:
        connection.execute(
            text(
                """
                DO $do$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_proc p
                        JOIN pg_namespace n ON n.oid = p.pronamespace
                        WHERE n.nspname = current_schema()
                          AND p.proname = 'dentix_assert_assistant_request_run_refs'
                          AND lower(pg_get_functiondef(p.oid)) NOT LIKE '%r.user_id is null or%'
                          AND lower(pg_get_functiondef(p.oid)) LIKE '%r.user_id is not null%'
                          AND lower(pg_get_functiondef(p.oid)) LIKE '%r.user_id = new.owner_user_id%'
                    ) THEN
                        EXECUTE $create_func$
                            CREATE OR REPLACE FUNCTION dentix_assert_assistant_request_run_refs()
                            RETURNS trigger LANGUAGE plpgsql AS $$
                            BEGIN
                                IF NEW.conversation_id IS NOT NULL AND (
                                    TG_OP = 'INSERT'
                                    OR NEW.conversation_id IS DISTINCT FROM OLD.conversation_id
                                    OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                    OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                                ) THEN
                                    IF NOT EXISTS (
                                        SELECT 1
                                        FROM assistant_conversations c
                                        WHERE c.id = NEW.conversation_id
                                          AND c.tenant_id = NEW.tenant_id
                                          AND c.owner_user_id = NEW.owner_user_id
                                    ) THEN
                                        RAISE EXCEPTION 'Request run conversation tenant/owner mismatch on %', TG_TABLE_NAME;
                                    END IF;
                                END IF;

                                IF NEW.ai_reservation_id IS NOT NULL AND (
                                    TG_OP = 'INSERT'
                                    OR NEW.ai_reservation_id IS DISTINCT FROM OLD.ai_reservation_id
                                    OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
                                    OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
                                ) THEN
                                    IF NOT EXISTS (
                                        SELECT 1
                                        FROM ai_reservations r
                                        WHERE r.reservation_id = NEW.ai_reservation_id
                                          AND r.tenant_id = NEW.tenant_id
                                          AND r.user_id IS NOT NULL
                                          AND r.user_id = NEW.owner_user_id
                                    ) THEN
                                        RAISE EXCEPTION 'Request run AIReservation tenant/owner mismatch on %', TG_TABLE_NAME;
                                    END IF;
                                END IF;
                                RETURN NEW;
                            END;
                            $$;
                        $create_func$;
                    END IF;
                END $do$;
                """
            )
        )
        connection.execute(
            text(
                'DROP TRIGGER IF EXISTS "trg_assistant_request_runs_refs_owner" '
                'ON "assistant_request_runs"'
            )
        )
        connection.execute(
            text(
                '''CREATE TRIGGER "trg_assistant_request_runs_refs_owner"
                    BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, conversation_id, ai_reservation_id
                    ON "assistant_request_runs"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_request_run_refs()'''
            )
        )


def _install_postgresql_provider_windows_isolation(connection) -> None:
    """Enforce default-deny FORCE RLS and revoke non-system privileges on assistant_provider_windows."""
    if connection.dialect.name != "postgresql":
        return

    exists = connection.execute(
        text(
            "SELECT 1 FROM pg_tables WHERE schemaname = current_schema() "
            "AND tablename = 'assistant_provider_windows'"
        )
    ).scalar()
    if not exists:
        return

    connection.execute(text('ALTER TABLE "assistant_provider_windows" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "assistant_provider_windows" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "assistant_provider_windows")
    connection.execute(text('REVOKE ALL ON "assistant_provider_windows" FROM PUBLIC'))

    non_system_grantees = list(
        connection.execute(
            text(
                """
                SELECT DISTINCT r.rolname
                  FROM pg_class c
                  CROSS JOIN LATERAL aclexplode(c.relacl) AS a
                  JOIN pg_roles r ON r.oid = a.grantee
                 WHERE c.oid = 'assistant_provider_windows'::regclass
                   AND a.grantee <> 0
                   AND a.grantee <> c.relowner
                   AND NOT r.rolsuper
                   AND NOT r.rolbypassrls
                """
            )
        ).scalars()
    )
    for role_name in non_system_grantees:
        connection.execute(
            text(f'REVOKE ALL ON "assistant_provider_windows" FROM {_quote_ident(str(role_name))}')
        )


def _install_postgresql_rls(connection) -> None:
    """Install the same strict RLS contract used by the historical migration."""
    if connection.dialect.name != "postgresql":
        return

    existing_tables = set(inspect(connection).get_table_names())
    missing = sorted(set(RLS_TABLES + ("notifications",)) - existing_tables)
    if missing:
        raise RuntimeError(
            "Fresh schema is missing tables required for RLS: " + ", ".join(missing)
        )

    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    for table in RLS_TABLES:
        if table in {"material_categories", "state_transitions_audit", "medical_alert_confirmations", "share_access_audit"}:
            continue
        connection.execute(text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        connection.execute(text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        # register_rls(Base) creates package policies during metadata.create_all.
        # A fresh baseline must not retain those legacy GUC-bypass policies
        # alongside the fail-closed canonical policy.
        _drop_postgresql_table_policies(connection, table)
        connection.execute(
            text(
                f'''CREATE POLICY "{table}_tenant_policy" ON "{table}"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
            )
        )

    # Material categories keep the 28 global catalogue rows readable by every
    # tenant (tenant_id IS NULL) while writes are tenant-owned only.
    global_read_expr = (
        "(tenant_id IS NULL) OR "
        "(tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer)"
    )
    connection.execute(text('ALTER TABLE "material_categories" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "material_categories" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "material_categories")
    connection.execute(
        text(
            f'''CREATE POLICY "material_categories_select_policy" ON "material_categories"
                FOR SELECT USING ({global_read_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "material_categories_insert_policy" ON "material_categories"
                FOR INSERT WITH CHECK ({tenant_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "material_categories_update_policy" ON "material_categories"
                FOR UPDATE USING ({tenant_expr}) WITH CHECK ({tenant_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "material_categories_delete_policy" ON "material_categories"
                FOR DELETE USING ({tenant_expr})'''
        )
    )

    # State transitions audit is append-only for the application role:
    # SELECT and INSERT policies only (no UPDATE/DELETE policy).
    connection.execute(text('ALTER TABLE "state_transitions_audit" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "state_transitions_audit" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "state_transitions_audit")
    connection.execute(
        text(
            f'''CREATE POLICY "state_transitions_audit_select_policy" ON "state_transitions_audit"
                FOR SELECT USING ({tenant_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "state_transitions_audit_insert_policy" ON "state_transitions_audit"
                FOR INSERT WITH CHECK ({tenant_expr})'''
        )
    )

    # Medical alert confirmations are append-only for the application role:
    # SELECT and INSERT policies only (no UPDATE/DELETE policy).
    connection.execute(text('ALTER TABLE "medical_alert_confirmations" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "medical_alert_confirmations" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "medical_alert_confirmations")
    connection.execute(
        text(
            f'''CREATE POLICY "medical_alert_confirmations_select_policy" ON "medical_alert_confirmations"
                FOR SELECT USING ({tenant_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "medical_alert_confirmations_insert_policy" ON "medical_alert_confirmations"
                FOR INSERT WITH CHECK ({tenant_expr})'''
        )
    )

    # Share access audit is append-only for the application role:
    # SELECT and INSERT policies only (no UPDATE/DELETE policy).
    connection.execute(text('ALTER TABLE "share_access_audit" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "share_access_audit" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "share_access_audit")
    connection.execute(
        text(
            f'''CREATE POLICY "share_access_audit_select_policy" ON "share_access_audit"
                FOR SELECT USING ({tenant_expr})'''
        )
    )
    connection.execute(
        text(
            f'''CREATE POLICY "share_access_audit_insert_policy" ON "share_access_audit"
                FOR INSERT WITH CHECK ({tenant_expr})'''
        )
    )

    # Notifications are FORCE-RLS too, but their intentional global-announcement
    # behavior requires this broader policy instead of the generic tenant-only one.
    notif_expr = (
        "(tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer) "
        "OR (is_global = true) OR (tenant_id IS NULL)"
    )
    connection.execute(text('ALTER TABLE "notifications" ENABLE ROW LEVEL SECURITY'))
    connection.execute(text('ALTER TABLE "notifications" FORCE ROW LEVEL SECURITY'))
    _drop_postgresql_table_policies(connection, "notifications")
    connection.execute(
        text(
            f'''CREATE POLICY "notifications_tenant_policy" ON "notifications"
                FOR ALL
                USING ({notif_expr})
                WITH CHECK ({notif_expr})'''
        )
    )

    _install_postgresql_provider_windows_isolation(connection)

    _install_postgresql_assistant_owner_policies(connection)
    _install_postgresql_assistant_ref_triggers(connection)

    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION dentix_assert_parent_tenant()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                child_parent_id integer;
                parent_tenant_id integer;
                allow_null boolean := COALESCE(TG_ARGV[2], 'false')::boolean;
            BEGIN
                child_parent_id := NULLIF(to_jsonb(NEW) ->> TG_ARGV[1], '')::integer;
                IF child_parent_id IS NULL AND allow_null THEN RETURN NEW; END IF;
                IF child_parent_id IS NULL THEN
                    RAISE EXCEPTION 'Missing required parent on %', TG_TABLE_NAME;
                END IF;
                EXECUTE format('SELECT tenant_id FROM %I WHERE id = $1', TG_ARGV[0])
                   INTO parent_tenant_id USING child_parent_id;
                IF parent_tenant_id IS NULL OR NEW.tenant_id IS DISTINCT FROM parent_tenant_id THEN
                    RAISE EXCEPTION 'Tenant mismatch on %', TG_TABLE_NAME;
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    for table, child_key, parent, allow_null in CHILD_TENANT_RELATIONSHIPS:
        trigger = _child_tenant_trigger_name(table, child_key)
        connection.execute(text(f'DROP TRIGGER IF EXISTS "{trigger}" ON "{table}"'))
        connection.execute(
            text(
                f'''CREATE TRIGGER "{trigger}"
                    BEFORE INSERT OR UPDATE OF tenant_id, "{child_key}" ON "{table}"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                        '{parent}', '{child_key}', '{str(allow_null).lower()}'
                    )'''
            )
        )

    # Cross-patient defense-in-depth: direct parent patient verification
    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION dentix_assert_parent_patient()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                child_parent_id integer;
                parent_patient_id integer;
                allow_null boolean := COALESCE(TG_ARGV[2], 'false')::boolean;
            BEGIN
                child_parent_id := NULLIF(to_jsonb(NEW) ->> TG_ARGV[1], '')::integer;
                IF child_parent_id IS NULL AND allow_null THEN RETURN NEW; END IF;
                IF child_parent_id IS NULL THEN
                    RAISE EXCEPTION 'Missing required parent on % for %', TG_TABLE_NAME, TG_ARGV[1];
                END IF;
                EXECUTE format('SELECT patient_id FROM %I WHERE id = $1', TG_ARGV[0])
                   INTO parent_patient_id USING child_parent_id;
                IF parent_patient_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced parent % % not found for %', TG_ARGV[0], child_parent_id, TG_TABLE_NAME;
                END IF;
                IF NEW.patient_id IS DISTINCT FROM parent_patient_id THEN
                    RAISE EXCEPTION 'Patient mismatch on %: row patient % != parent % patient %',
                        TG_TABLE_NAME, NEW.patient_id, TG_ARGV[0], parent_patient_id;
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    for table, child_key, parent, allow_null in (
        CLINICAL_G1_DIRECT_PARENT_PATIENT_RELATIONSHIPS
        + CLINICAL_CHARGES_DIRECT_PARENT_PATIENT_RELATIONSHIPS
    ):
        trigger = _child_patient_trigger_name(table, child_key)
        connection.execute(text(f'DROP TRIGGER IF EXISTS "{trigger}" ON "{table}"'))
        connection.execute(
            text(
                f'''CREATE TRIGGER "{trigger}"
                    BEFORE INSERT OR UPDATE OF patient_id, "{child_key}" ON "{table}"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_patient(
                        '{parent}', '{child_key}', '{str(allow_null).lower()}'
                    )'''
            )
        )

    # Specialized relational traversal cross-patient checks:
    # 1. clinical_treatment_plan_items: phase plan patient == work_item patient
    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION dentix_assert_ctpi_patient()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                v_plan_patient_id integer;
                v_work_item_patient_id integer;
            BEGIN
                SELECT p.patient_id INTO v_plan_patient_id
                  FROM clinical_treatment_plan_phases ph
                  JOIN clinical_treatment_plans p ON p.id = ph.plan_id
                 WHERE ph.id = NEW.phase_id;
                IF v_plan_patient_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced treatment plan phase % not found for clinical_treatment_plan_items', NEW.phase_id;
                END IF;
                SELECT patient_id INTO v_work_item_patient_id
                  FROM clinical_work_items
                 WHERE id = NEW.work_item_id;
                IF v_work_item_patient_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced work item % not found for clinical_treatment_plan_items', NEW.work_item_id;
                END IF;
                IF v_plan_patient_id IS DISTINCT FROM v_work_item_patient_id THEN
                    RAISE EXCEPTION 'Patient mismatch on clinical_treatment_plan_items: plan patient % != work item patient %',
                        v_plan_patient_id, v_work_item_patient_id;
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    connection.execute(text('DROP TRIGGER IF EXISTS "trg_ctpi_phase_work_item_patient" ON "clinical_treatment_plan_items"'))
    connection.execute(
        text(
            """
            CREATE TRIGGER "trg_ctpi_phase_work_item_patient"
            BEFORE INSERT OR UPDATE OF phase_id, work_item_id ON "clinical_treatment_plan_items"
            FOR EACH ROW EXECUTE FUNCTION dentix_assert_ctpi_patient()
            """
        )
    )

    # 2. care_session_steps: session patient == work_item patient
    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION dentix_assert_css_patient()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                v_session_patient_id integer;
                v_work_item_patient_id integer;
            BEGIN
                IF NEW.work_item_id IS NULL THEN
                    RETURN NEW;
                END IF;
                SELECT patient_id INTO v_session_patient_id
                  FROM care_sessions
                 WHERE id = NEW.care_session_id;
                IF v_session_patient_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced care session % not found for care_session_steps', NEW.care_session_id;
                END IF;
                SELECT patient_id INTO v_work_item_patient_id
                  FROM clinical_work_items
                 WHERE id = NEW.work_item_id;
                IF v_work_item_patient_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced work item % not found for care_session_steps', NEW.work_item_id;
                END IF;
                IF v_session_patient_id IS DISTINCT FROM v_work_item_patient_id THEN
                    RAISE EXCEPTION 'Patient mismatch on care_session_steps: session patient % != work item patient %',
                        v_session_patient_id, v_work_item_patient_id;
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    connection.execute(text('DROP TRIGGER IF EXISTS "trg_css_session_work_item_patient" ON "care_session_steps"'))
    connection.execute(
        text(
            """
            CREATE TRIGGER "trg_css_session_work_item_patient"
            BEFORE INSERT OR UPDATE OF care_session_id, work_item_id ON "care_session_steps"
            FOR EACH ROW EXECUTE FUNCTION dentix_assert_css_patient()
            """
        )
    )

    # 3. care_observations: step care_session_id == observation care_session_id
    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION dentix_assert_co_step_session()
            RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                v_step_session_id integer;
            BEGIN
                IF NEW.step_id IS NULL THEN
                    RETURN NEW;
                END IF;
                SELECT care_session_id INTO v_step_session_id
                  FROM care_session_steps
                 WHERE id = NEW.step_id;
                IF v_step_session_id IS NULL THEN
                    RAISE EXCEPTION 'Referenced care session step % not found for care_observations', NEW.step_id;
                END IF;
                IF v_step_session_id IS DISTINCT FROM NEW.care_session_id THEN
                    RAISE EXCEPTION 'Care session mismatch on care_observations: step % belongs to session %, not %',
                        NEW.step_id, v_step_session_id, NEW.care_session_id;
                END IF;
                RETURN NEW;
            END;
            $$
            """
        )
    )
    connection.execute(text('DROP TRIGGER IF EXISTS "trg_co_step_care_session_match" ON "care_observations"'))
    connection.execute(
        text(
            """
            CREATE TRIGGER "trg_co_step_care_session_match"
            BEFORE INSERT OR UPDATE OF care_session_id, step_id ON "care_observations"
            FOR EACH ROW EXECUTE FUNCTION dentix_assert_co_step_session()
            """
        )
    )


RESTORE_GATE_NAMESPACE = 1146377304
RESTORE_WRITE_GATE_TABLES = (
    "users", "appointments", "attachments", "batches", "care_observations",
    "care_session_drafts", "care_session_procedures",
    "care_session_steps", "care_sessions", "clinical_attachment_links",
    "clinical_charges", "clinical_event_targets", "clinical_events",
    "clinical_projection_coverages", "clinical_treatment_plan_items",
    "clinical_treatment_plan_phases", "clinical_treatment_plans",
    "clinical_work_item_targets", "clinical_work_items", "expenses",
    "insurance_providers", "lab_orders", "lab_payments", "laboratories",
    "material_categories", "material_learning_logs", "material_sessions", "materials", "next_visit_requests",
    "patients", "payments", "prescriptions", "price_lists", "procedure_chart_styles",
    "procedure_material_weights", "procedures", "salary_payments", "saved_medications",
    "stock_items", "stock_movements", "tooth_status", "treatment_material_usages",
    "treatment_sessions", "treatments", "warehouses", "workflow_templates",
)


def _install_postgresql_restore_write_gates(connection) -> None:
    """Install per-tenant advisory lock triggers to coordinate exclusive restore transactions."""
    if connection.dialect.name != "postgresql":
        return

    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
    if set_role:
        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))

    connection.execute(
        text(
            f"""
            CREATE OR REPLACE FUNCTION dentix_clinic_write_gate() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE old_tenant integer; new_tenant integer;
            BEGIN
                IF TG_OP <> 'INSERT' THEN old_tenant := OLD.tenant_id; END IF;
                IF TG_OP <> 'DELETE' THEN new_tenant := NEW.tenant_id; END IF;
                IF old_tenant IS NOT NULL AND new_tenant IS NOT NULL AND old_tenant <> new_tenant THEN
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, LEAST(old_tenant, new_tenant));
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, GREATEST(old_tenant, new_tenant));
                ELSIF COALESCE(old_tenant, new_tenant) IS NOT NULL THEN
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, COALESCE(old_tenant, new_tenant));
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END $$
            """
        )
    )

    existing_tables = set(
        connection.execute(
            text(
                """
                SELECT tablename FROM pg_tables
                WHERE schemaname = current_schema()
                """
            )
        ).scalars()
    )

    for table in RESTORE_WRITE_GATE_TABLES:
        if table in existing_tables:
            connection.execute(text(f'DROP TRIGGER IF EXISTS clinic_write_gate ON "{table}"'))
            connection.execute(
                text(
                    f'CREATE TRIGGER clinic_write_gate BEFORE INSERT OR UPDATE OR DELETE ON "{table}" '
                    f'FOR EACH ROW EXECUTE FUNCTION dentix_clinic_write_gate()'
                )
            )

    connection.execute(
        text(
            f"""
            CREATE OR REPLACE FUNCTION dentix_price_item_write_gate() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE old_tenant integer; new_tenant integer;
            BEGIN
                IF TG_OP <> 'INSERT' THEN SELECT tenant_id INTO old_tenant FROM price_lists WHERE id = OLD.price_list_id; END IF;
                IF TG_OP <> 'DELETE' THEN SELECT tenant_id INTO new_tenant FROM price_lists WHERE id = NEW.price_list_id; END IF;
                IF old_tenant IS NOT NULL AND new_tenant IS NOT NULL AND old_tenant <> new_tenant THEN
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, LEAST(old_tenant, new_tenant));
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, GREATEST(old_tenant, new_tenant));
                ELSIF COALESCE(old_tenant, new_tenant) IS NOT NULL THEN
                    PERFORM pg_advisory_xact_lock_shared({RESTORE_GATE_NAMESPACE}, COALESCE(old_tenant, new_tenant));
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END $$
            """
        )
    )

    if "price_list_items" in existing_tables:
        connection.execute(text('DROP TRIGGER IF EXISTS clinic_write_gate ON "price_list_items"'))
        connection.execute(
            text(
                'CREATE TRIGGER clinic_write_gate BEFORE INSERT OR UPDATE OR DELETE ON "price_list_items" '
                'FOR EACH ROW EXECUTE FUNCTION dentix_price_item_write_gate()'
            )
        )


_NUMBER_FENCE_LOCK_NS_FILE = 1346784835  # 0x50464E43 ("PFNC")
_NUMBER_FENCE_LOCK_NS_RECEIPT = 1347571267  # 0x50524E43 ("PRNC")


def _install_postgresql_legacy_number_writer_fences(connection) -> None:
    """Install SECURITY INVOKER triggers fencing legacy MAX+1 number writers (T-016)."""
    import textwrap

    if connection.dialect.name != "postgresql":
        return

    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
    if set_role:
        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))

    connection.execute(
        text(
            textwrap.dedent(
                f"""
                CREATE OR REPLACE FUNCTION public.dentix_assert_managed_number_write(
                    p_table text,
                    p_column text,
                    p_kind text,
                    p_lock_ns integer,
                    p_tenant_id integer,
                    p_number integer
                ) RETURNS void
                LANGUAGE plpgsql
                SECURITY INVOKER
                SET search_path = pg_catalog, public
                AS $$
                DECLARE
                    v_is_super boolean := false;
                    v_is_bypassrls boolean := false;
                    v_counter_found boolean := false;
                    v_counter_last_issued integer;
                    v_any_counter_lock_held boolean := false;
                    v_restore_tenant text;
                    v_restore_lock_held boolean := false;
                    v_guc_name text;
                    v_reserved text;
                    v_token text;
                    v_pos integer;
                    v_remaining text;
                    v_counter_lock_held boolean := false;
                BEGIN
                    -- Guard 1: NULL legacy / NULL tenant writes are allowed.
                    IF p_number IS NULL OR p_tenant_id IS NULL THEN
                        RETURN;
                    END IF;

                    -- Guard 2: PostgreSQL superuser DBA/fixture seeding bypasses the fence.
                    -- Runtime app (NOBYPASSRLS) and system (BYPASSRLS) roles are NOSUPERUSER
                    -- and remain strictly fenced.
                    SELECT r.rolsuper, r.rolbypassrls
                      INTO v_is_super, v_is_bypassrls
                      FROM pg_catalog.pg_roles r
                     WHERE r.rolname = current_user;
                    IF COALESCE(v_is_super, false) THEN
                        RETURN;
                    END IF;

                    -- Guard 3: Authorized historical archive restore path holding GATE_NAMESPACE.
                    -- Evaluated BEFORE counter lookup so fresh restores into tenants without
                    -- a counter row yet always pass explicitly through the restore gate.
                    v_restore_tenant := NULLIF(current_setting('dentix.number_fence_restore_tenant', true), '');
                    IF v_restore_tenant IS NOT NULL
                       AND v_restore_tenant = p_tenant_id::text
                       AND p_tenant_id >= 0 THEN
                        SELECT EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_locks l
                              JOIN pg_catalog.pg_database d ON d.oid = l.database
                             WHERE d.datname = current_database()
                               AND l.pid = pg_backend_pid()
                               AND l.locktype = 'advisory'
                               AND l.classid = {RESTORE_GATE_NAMESPACE}::oid
                               AND l.objid = p_tenant_id::oid
                               AND l.objsubid = 2
                               AND l.mode = 'ExclusiveLock'
                               AND l.granted = true
                        ) INTO v_restore_lock_held;
                        IF v_restore_lock_held THEN
                            RETURN;
                        END IF;
                    END IF;

                    -- Guard 4: Lookup counter row under SECURITY INVOKER (FORCE RLS preserved).
                    -- Runtime NOBYPASSRLS roles fail closed even when no counter row is visible
                    -- yet, closing both uninitialized-tenant bypass and first-issuance MVCC races.
                    -- BYPASSRLS system role may seed pre-counter fixtures ONLY when no backend
                    -- holds an exclusive counter lock for (p_lock_ns, p_tenant_id).
                    SELECT tnc.last_issued
                      INTO v_counter_last_issued
                      FROM public.tenant_number_counters tnc
                     WHERE tnc.tenant_id = p_tenant_id
                       AND tnc.kind = p_kind;
                    v_counter_found := FOUND;

                    IF NOT v_counter_found THEN
                        IF COALESCE(v_is_bypassrls, false) AND p_tenant_id >= 0 THEN
                            SELECT EXISTS (
                                SELECT 1
                                  FROM pg_catalog.pg_locks l
                                  JOIN pg_catalog.pg_database d ON d.oid = l.database
                                 WHERE d.datname = current_database()
                                   AND l.locktype = 'advisory'
                                   AND l.classid = p_lock_ns::oid
                                   AND l.objid = p_tenant_id::oid
                                   AND l.objsubid = 2
                                   AND l.mode = 'ExclusiveLock'
                                   AND l.granted = true
                            ) INTO v_any_counter_lock_held;
                            IF NOT v_any_counter_lock_held THEN
                                RETURN;
                            END IF;
                        END IF;
                    END IF;

                    -- Guard 5: Authorized modern issuance via number_counter_service.reserve_next_number.
                    IF p_kind = 'patient_file' THEN
                        v_guc_name := 'dentix.reserved_patient_files';
                    ELSIF p_kind = 'payment_receipt' THEN
                        v_guc_name := 'dentix.reserved_payment_receipts';
                    ELSE
                        RAISE EXCEPTION
                            'DENTIX_LEGACY_NUMBER_WRITER_FENCED: unsupported counter kind % for %.%',
                            p_kind,
                            p_table,
                            p_column
                            USING ERRCODE = 'P0001';
                    END IF;

                    IF v_counter_found AND p_number <= v_counter_last_issued AND p_tenant_id >= 0 THEN
                        v_reserved := COALESCE(current_setting(v_guc_name, true), '');
                        v_token := ',' || p_tenant_id::text || ':' || p_number::text || ',';
                        v_pos := strpos(v_reserved, v_token);
                        IF v_pos > 0 THEN
                            SELECT EXISTS (
                                SELECT 1
                                  FROM pg_catalog.pg_locks l
                                  JOIN pg_catalog.pg_database d ON d.oid = l.database
                                 WHERE d.datname = current_database()
                                   AND l.pid = pg_backend_pid()
                                   AND l.locktype = 'advisory'
                                   AND l.classid = p_lock_ns::oid
                                   AND l.objid = p_tenant_id::oid
                                   AND l.objsubid = 2
                                   AND l.mode = 'ExclusiveLock'
                                   AND l.granted = true
                            ) INTO v_counter_lock_held;
                            IF v_counter_lock_held THEN
                                v_remaining := left(v_reserved, v_pos - 1) || ',' || substr(v_reserved, v_pos + char_length(v_token));
                                IF v_remaining = ',' THEN
                                    v_remaining := '';
                                END IF;
                                PERFORM set_config(v_guc_name, v_remaining, true);
                                RETURN;
                            END IF;
                        END IF;
                    END IF;

                    RAISE EXCEPTION
                        'DENTIX_LEGACY_NUMBER_WRITER_FENCED: unauthorized write to %.% (value=%, tenant_id=%, kind=%, counter_last_issued=%)',
                        p_table,
                        p_column,
                        p_number,
                        p_tenant_id,
                        p_kind,
                        COALESCE(v_counter_last_issued::text, 'uninitialized')
                        USING ERRCODE = 'P0001',
                              DETAIL = 'Legacy MAX+1 number writes are fenced for clinic file and receipt numbering.',
                              HINT = 'Reserve numbers via number_counter_service.reserve_next_number within the same transaction.';
                END;
                $$
                """
            )
        )
    )

    connection.execute(
        text(
            textwrap.dedent(
                f"""
                CREATE OR REPLACE FUNCTION public.dentix_fence_patient_file_number_writer()
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY INVOKER
                SET search_path = pg_catalog, public
                AS $$
                BEGIN
                    IF TG_OP = 'UPDATE'
                       AND NEW.clinic_file_number IS NOT DISTINCT FROM OLD.clinic_file_number
                       AND NEW.tenant_id IS NOT DISTINCT FROM OLD.tenant_id THEN
                        RETURN NEW;
                    END IF;
                    IF NEW.clinic_file_number IS NULL THEN
                        IF TG_OP = 'INSERT' OR OLD.clinic_file_number IS NULL THEN
                            RETURN NEW;
                        END IF;
                        IF NOT COALESCE(
                            (SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user),
                            false
                        ) THEN
                            RAISE EXCEPTION
                                'DENTIX_LEGACY_NUMBER_WRITER_FENCED: cannot clear immutable patients.clinic_file_number (old_value=%, tenant_id=%)',
                                OLD.clinic_file_number,
                                OLD.tenant_id
                                USING ERRCODE = 'P0001',
                                      DETAIL = 'Issued clinic file numbers are immutable and cannot be cleared to NULL.',
                                      HINT = 'Preserve the issued number; only legacy NULL records may remain unassigned.';
                        END IF;
                        RETURN NEW;
                    END IF;
                    PERFORM public.dentix_assert_managed_number_write(
                        'patients',
                        'clinic_file_number',
                        'patient_file',
                        {_NUMBER_FENCE_LOCK_NS_FILE},
                        NEW.tenant_id,
                        NEW.clinic_file_number
                    );
                    RETURN NEW;
                END;
                $$
                """
            )
        )
    )

    connection.execute(
        text(
            textwrap.dedent(
                f"""
                CREATE OR REPLACE FUNCTION public.dentix_fence_payment_receipt_number_writer()
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY INVOKER
                SET search_path = pg_catalog, public
                AS $$
                BEGIN
                    IF TG_OP = 'UPDATE'
                       AND NEW.receipt_number IS NOT DISTINCT FROM OLD.receipt_number
                       AND NEW.tenant_id IS NOT DISTINCT FROM OLD.tenant_id THEN
                        RETURN NEW;
                    END IF;
                    IF NEW.receipt_number IS NULL THEN
                        IF TG_OP = 'INSERT' OR OLD.receipt_number IS NULL THEN
                            RETURN NEW;
                        END IF;
                        IF NOT COALESCE(
                            (SELECT r.rolsuper FROM pg_catalog.pg_roles r WHERE r.rolname = current_user),
                            false
                        ) THEN
                            RAISE EXCEPTION
                                'DENTIX_LEGACY_NUMBER_WRITER_FENCED: cannot clear immutable payments.receipt_number (old_value=%, tenant_id=%)',
                                OLD.receipt_number,
                                OLD.tenant_id
                                USING ERRCODE = 'P0001',
                                      DETAIL = 'Issued payment receipt numbers are immutable and cannot be cleared to NULL.',
                                      HINT = 'Preserve the issued number; only legacy NULL records may remain unassigned.';
                        END IF;
                        RETURN NEW;
                    END IF;
                    PERFORM public.dentix_assert_managed_number_write(
                        'payments',
                        'receipt_number',
                        'payment_receipt',
                        {_NUMBER_FENCE_LOCK_NS_RECEIPT},
                        NEW.tenant_id,
                        NEW.receipt_number
                    );
                    RETURN NEW;
                END;
                $$
                """
            )
        )
    )

    existing_tables = set(
        connection.execute(
            text(
                """
                SELECT tablename FROM pg_tables
                WHERE schemaname = current_schema()
                """
            )
        ).scalars()
    )

    if "patients" in existing_tables:
        connection.execute(
            text('DROP TRIGGER IF EXISTS trg_patients_fence_legacy_file_number ON "patients"')
        )
        connection.execute(
            text(
                "CREATE TRIGGER trg_patients_fence_legacy_file_number "
                'BEFORE INSERT OR UPDATE OF tenant_id, clinic_file_number ON "patients" '
                "FOR EACH ROW EXECUTE FUNCTION public.dentix_fence_patient_file_number_writer()"
            )
        )

    if "payments" in existing_tables:
        connection.execute(
            text('DROP TRIGGER IF EXISTS trg_payments_fence_legacy_receipt_number ON "payments"')
        )
        connection.execute(
            text(
                "CREATE TRIGGER trg_payments_fence_legacy_receipt_number "
                'BEFORE INSERT OR UPDATE OF tenant_id, receipt_number ON "payments" '
                "FOR EACH ROW EXECUTE FUNCTION public.dentix_fence_payment_receipt_number_writer()"
            )
        )


def _repair_postgresql_rls_policies(connection) -> None:
    """Remove application-controlled GUC bypass from all live PostgreSQL policies."""
    if connection.dialect.name != "postgresql":
        return

    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
    if set_role:
        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))

    connection.execute(
        text(
            r"""
            DO $$
            DECLARE
                policy_row record;
                tenant_expression text;
                alter_clauses text;
            BEGIN
                FOR policy_row IN
                    SELECT tablename, policyname, cmd, qual, with_check
                      FROM pg_policies
                     WHERE schemaname = current_schema()
                       AND (
                           COALESCE(qual, '') LIKE '%rls.bypass_rls%'
                           OR COALESCE(with_check, '') LIKE '%rls.bypass_rls%'
                           -- 20261226a007 used legacy app.* settings on upgrades.
                           -- Match only its named policies; preserve other restrictions.
                           OR (
                               tablename IN ('payment_allocations', 'commission_period_locks',
                                             'doctor_compensation_policies', 'doctor_commission_postings')
                               AND policyname = 'tenant_isolation_' || tablename
                               AND cmd = 'ALL'
                               AND (
                                   COALESCE(qual, '') LIKE '%app.current_tenant_id%'
                                   OR COALESCE(with_check, '') LIKE '%app.current_tenant_id%'
                                   OR COALESCE(qual, '') LIKE '%app.bypass_rls%'
                                   OR COALESCE(with_check, '') LIKE '%app.bypass_rls%'
                               )
                           )
                       )
                LOOP
                    IF policy_row.tablename = 'notifications' THEN
                        tenant_expression :=
                            '((tenant_id = NULLIF(current_setting(''rls.tenant_id'', true), '''')::integer) '
                            'OR (is_global = true) OR (tenant_id IS NULL))';
                    ELSIF policy_row.tablename = 'material_categories'
                          AND policy_row.cmd = 'SELECT' THEN
                        tenant_expression :=
                            '((tenant_id IS NULL) OR (tenant_id = NULLIF(current_setting(''rls.tenant_id'', true), '''')::integer))';
                    ELSE
                        tenant_expression :=
                            '(tenant_id = NULLIF(current_setting(''rls.tenant_id'', true), '''')::integer)';
                    END IF;

                    alter_clauses := '';
                    IF policy_row.qual IS NOT NULL THEN
                        alter_clauses := alter_clauses || ' USING (' || tenant_expression || ')';
                    END IF;
                    IF policy_row.with_check IS NOT NULL THEN
                        alter_clauses := alter_clauses || ' WITH CHECK (' || tenant_expression || ')';
                    END IF;

                    EXECUTE format(
                        'ALTER POLICY %I ON %I%s',
                        policy_row.policyname,
                        policy_row.tablename,
                        alter_clauses
                    );
                END LOOP;
            END
            $$
            """
        )
    )


def _repair_postgresql_child_tenant_triggers(connection) -> None:
    """Additively install any missing child tenant triggers on PostgreSQL."""
    if connection.dialect.name != "postgresql":
        return

    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
    if set_role:
        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))

    existing_tables = set(inspect(connection).get_table_names())
    if existing_tables.intersection(
        {"assistant_action_drafts", "assistant_executions", "assistant_request_runs"}
    ):
        _install_postgresql_assistant_ref_triggers(connection)
    expected = {
        _child_tenant_trigger_name(table, key): (table, key, parent, allow_null)
        for table, key, parent, allow_null in CHILD_TENANT_RELATIONSHIPS
        if table in existing_tables
    }
    present = set(
        connection.execute(
            text(
                """SELECT tgname FROM pg_trigger
                   WHERE NOT tgisinternal AND tgname = ANY(:names)"""
            ),
            {"names": list(expected.keys())},
        ).scalars()
    )
    missing = set(expected.keys()) - present
    if not missing:
        return

    logger.info("[PREFLIGHT] Repairing missing child tenant triggers: %s", sorted(missing))
    connection.execute(
        text(
            """
            DO $do$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_proc WHERE proname = 'dentix_assert_parent_tenant'
                ) THEN
                    EXECUTE $create_func$
                        CREATE FUNCTION dentix_assert_parent_tenant()
                        RETURNS trigger LANGUAGE plpgsql AS $$
                        DECLARE
                            child_parent_id integer;
                            parent_tenant_id integer;
                            allow_null boolean := COALESCE(TG_ARGV[2], 'false')::boolean;
                        BEGIN
                            child_parent_id := NULLIF(to_jsonb(NEW) ->> TG_ARGV[1], '')::integer;
                            IF child_parent_id IS NULL AND allow_null THEN RETURN NEW; END IF;
                            IF child_parent_id IS NULL THEN
                                RAISE EXCEPTION 'Missing required parent on %', TG_TABLE_NAME;
                            END IF;
                            EXECUTE format('SELECT tenant_id FROM %I WHERE id = $1', TG_ARGV[0])
                               INTO parent_tenant_id USING child_parent_id;
                            IF parent_tenant_id IS NULL OR NEW.tenant_id IS DISTINCT FROM parent_tenant_id THEN
                                RAISE EXCEPTION 'Tenant mismatch on %', TG_TABLE_NAME;
                            END IF;
                            RETURN NEW;
                        END;
                        $$;
                    $create_func$;
                END IF;
            END $do$;
            """
        )
    )
    for trigger_name in sorted(missing):
        table, child_key, parent, allow_null = expected[trigger_name]
        connection.execute(text(f'DROP TRIGGER IF EXISTS "{trigger_name}" ON "{table}"'))
        connection.execute(
            text(
                f'''CREATE TRIGGER "{trigger_name}"
                    BEFORE INSERT OR UPDATE OF tenant_id, "{child_key}" ON "{table}"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                        '{parent}', '{child_key}', '{str(allow_null).lower()}'
                    )'''
            )
        )


def _bootstrap_fresh_database(engine, alembic_cfg) -> None:
    """Create/resume the current canonical schema for a brand-new database."""
    from alembic import command
    from backend import models

    logger.warning(
        "[PREFLIGHT] Fresh/resumable bootstrap detected. Building current model baseline."
    )
    _ensure_bootstrap_marker(engine)

    # register_rls(Base) installs SQLAlchemy DDL hooks. Some of those hooks may
    # commit/close the transaction used by create_all, so never assume a single
    # engine.begin() can safely contain both create_all and our explicit RLS
    # verification/replacement phase. create_all itself is idempotent.
    models.Base.metadata.create_all(bind=engine)

    # Use a completely fresh transaction for explicit RLS and restore-gate trigger installation.
    with engine.begin() as connection:
        _install_postgresql_rls(connection)
        _install_postgresql_restore_write_gates(connection)
        _install_postgresql_legacy_number_writer_fences(connection)
        # Fresh metadata baselines are stamped at head, so release-policy
        # data migrations do not run here. Seed the same global default while
        # preserving decisions made before an interrupted bootstrap resumes.
        connection.execute(text("""
            INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
            VALUES ('clinical_vnext_native_writes', 'Unified clinical session recording', true, 100)
            ON CONFLICT (key) DO NOTHING
        """))
        connection.execute(text("""
            INSERT INTO feature_flags (key, description, is_global_enabled, rollout_percentage)
            VALUES
                ('lab_fsm_audit', 'Enables lab order state-transition auditing (warn_only mode unless enforce is also enabled)', false, 0),
                ('lab_fsm_enforce', 'Enforces valid lab order state transitions (implies auditing; rejects illegal transitions with HTTP 422)', false, 0),
                ('lab_late_badge', 'Shows an informational badge on upcoming 24-hour appointments for patients with lab work still pending or in progress', false, 0),
                ('treatment_mining', 'Enables parked-revenue engine (Treatment Mining V1) recovery candidates, outreach tracking, and dashboard summary', false, 0),
                ('medical_alert_confirm', 'Enables Phase 1B medical alert safety rules, confirmation modal, and audit trail (requires dentist review before enabling)', false, 0),
                ('installments', 'Enables Phase 4A installment schedules, payment allocations, and due/overdue reminders (no new money path)', false, 0),
                ('plan_share_links', 'Enables Phase 4B shareable read-only treatment-plan links with HMAC IP audit and preliminary approval (requires privacy review before wide rollout)', false, 0)
            ON CONFLICT (key) DO NOTHING
        """))

    # The model baseline is current by definition. Historical revisions are
    # legacy deltas for pre-existing schemas and cannot safely be replayed from
    # an empty DB. Stamp only after schema + RLS invariants both succeeded.
    command.stamp(alembic_cfg, "head")

    # Drop the marker last. If stamp or any prior phase fails, the next preflight
    # invocation resumes this path instead of attempting legacy migrations.
    _drop_bootstrap_marker(engine)
    logger.info("[PREFLIGHT] Fresh database baseline created and stamped at head.")


def _is_alembic_at_head(engine, alembic_cfg) -> bool:
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    expected = set(ScriptDirectory.from_config(alembic_cfg).get_heads())
    with engine.begin() as connection:
        set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
        if set_role and connection.dialect.name == "postgresql":
            try:
                connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
            except Exception:
                pass
        current = set(MigrationContext.configure(connection).get_current_heads())
    return bool(expected) and current == expected


def _same_db_candidate_urls(reference_url: str) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for env_name in (
        "MIGRATION_DATABASE_URL",
        "OWNER_DATABASE_URL",
        "BACKUP_SOURCE_DATABASE_URL",
        "SYSTEM_DATABASE_URL",
        "DATABASE_URL",
    ):
        raw = _normalize_db_url(os.getenv(env_name))
        if not raw or raw in seen:
            continue
        if raw == reference_url or _same_database_target(reference_url, raw):
            seen.add(raw)
            candidates.append((env_name, raw))
    return candidates


def _release_migration_access(db_url: str, *, needs_ddl: bool) -> bool:
    """Probe an existing login's access without granting it any new rights."""
    probe_engine = create_engine(db_url, connect_args={"connect_timeout": 5})
    try:
        with probe_engine.connect() as conn:
            bypass = conn.execute(text(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            )).scalar()
            if not bypass:
                return False
            for table, privilege in (
                ("feature_flags", "SELECT"), ("feature_flags", "INSERT"),
                ("feature_flags", "UPDATE"), ("tenant_features", "SELECT"),
                ("tenant_features", "UPDATE"), ("alembic_version", "SELECT"),
                ("alembic_version", "UPDATE"),
            ):
                if not conn.execute(text(
                    "SELECT has_table_privilege(current_user, :table, :privilege)"
                ), {"table": table, "privilege": privilege}).scalar():
                    return False
            sequence = conn.execute(text(
                "SELECT pg_get_serial_sequence('feature_flags', 'id')"
            )).scalar()
            if sequence and not conn.execute(text(
                "SELECT has_sequence_privilege(current_user, :sequence, 'USAGE, UPDATE')"
            ), {"sequence": sequence}).scalar():
                return False
            if needs_ddl:
                return bool(conn.execute(text("""
                    SELECT bool_and(pg_has_role(current_user, tableowner, 'USAGE'))
                    FROM pg_tables WHERE schemaname = current_schema()
                """)).scalar())
            return True
    except Exception:
        # Candidate URLs can contain credentials; report only the env name
        # in the caller, never connection exceptions/URLs from this probe.
        return False
    finally:
        probe_engine.dispose()


def _rls_release_migration_url(engine, config, db_url: str) -> tuple[str, bool]:
    """Choose a physically separate privileged login for global release data.

    Ownership alone cannot update FORCE-RLS tables. The deployed release
    migration is immutable; select credentials able to execute it instead of
    disabling RLS or granting BYPASSRLS/membership to the application login.
    """
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    if engine.name != "postgresql":
        return db_url, False
    scripts = ScriptDirectory.from_config(config)
    with engine.begin() as conn:
        try:
            with conn.begin_nested():
                current = MigrationContext.configure(conn).get_current_heads()
        except Exception:
            # A supported NOINHERIT migration login may need its existing
            # owner membership just to read Alembic bookkeeping. Use that
            # role only in this read transaction; do not grant new rights.
            owner = (_probe_postgresql_candidate(db_url) or {}).get("set_role_target")
            if not owner:
                raise
            conn.execute(text(f"SET LOCAL ROLE {_quote_ident(str(owner))}"))
            current = MigrationContext.configure(conn).get_current_heads()
    pending = {rev.revision for rev in scripts.iterate_revisions(scripts.get_heads(), current)}
    release_data_revisions = {"d3e4f5a6b7c8"}
    if not pending.intersection(release_data_revisions):
        return db_url, False
    release_target = "d3e4f5a6b7c8"
    revisions_to_release = {rev.revision for rev in scripts.iterate_revisions(release_target, current)}
    data_only = revisions_to_release.issubset(release_data_revisions)
    if _release_migration_access(db_url, needs_ddl=not data_only):
        os.environ.pop("DENTIX_MIGRATION_SET_ROLE", None)
        return db_url, data_only
    if not (os.getenv("MIGRATION_DATABASE_URL") or os.getenv("OWNER_DATABASE_URL")):
        for source, candidate in _same_db_candidate_urls(db_url):
            if candidate != db_url and _release_migration_access(candidate, needs_ddl=not data_only):
                logger.info(
                    "[PREFLIGHT] Selecting %s for pending global release: verified "
                    "BYPASSRLS and required privileges; runtime login remains unchanged.",
                    source,
                )
                os.environ.pop("DENTIX_MIGRATION_SET_ROLE", None)
                return candidate, data_only
    raise RuntimeError(
        "Pending global session release requires an existing BYPASSRLS migration "
        "login with feature_flags INSERT/SELECT/UPDATE, tenant_features and "
        "alembic_version SELECT/UPDATE, and feature flag sequence access. Configure "
        "MIGRATION_DATABASE_URL/OWNER_DATABASE_URL or a same-database privileged "
        "SYSTEM_DATABASE_URL. Application RLS and roles were not changed."
    )


def _prepare_postgresql_migration_privileges(engine, migration_url: str) -> None:
    """Ensure the migration role has cross-role privileges and table ownership before DDL."""
    if engine.name != "postgresql":
        return

    try:
        with engine.connect() as conn:
            migration_user = str(conn.execute(text("SELECT current_user")).scalar() or "")
            owner_rows = conn.execute(
                text(
                    """
                    SELECT tablename,
                           tableowner,
                           pg_has_role(current_user, tableowner, 'USAGE') AS has_usage,
                           pg_has_role(current_user, tableowner, 'MEMBER') AS is_member
                      FROM pg_tables
                     WHERE schemaname = current_schema()
                    """
                )
            ).fetchall()
    except Exception as exc:
        logger.warning("[PREFLIGHT] Could not inspect PostgreSQL table owners: %s", exc)
        return

    owner_summary: dict[str, int] = {}
    key_owners: dict[str, str] = {}
    missing_owner_roles: list[str] = []
    for tablename, tableowner, has_usage, is_member in owner_rows:
        t_name = str(tablename)
        t_owner = str(tableowner)
        owner_summary[t_owner] = owner_summary.get(t_owner, 0) + 1
        if t_name in {
            "alembic_version",
            "treatment_material_usages",
            "lab_orders",
            "care_sessions",
            "clinical_work_items",
            "tenants",
        }:
            key_owners[t_name] = f"{t_owner}(usage={bool(has_usage)},member={bool(is_member)})"
            if not bool(has_usage) and t_owner not in missing_owner_roles:
                missing_owner_roles.append(t_owner)
        elif bool(is_member) and not bool(has_usage) and t_owner not in missing_owner_roles:
            missing_owner_roles.append(t_owner)

    logger.info(
        "[PREFLIGHT] PostgreSQL pre-upgrade diagnostics: migration_user=%r owner_counts=%s key_tables=%s",
        migration_user,
        owner_summary,
        key_owners,
    )

    target_role = os.getenv("DENTIX_MIGRATION_SET_ROLE") or migration_user
    for env_name, candidate_url in _same_db_candidate_urls(migration_url):
        cand_engine = None
        try:
            cand_engine = create_engine(
                _postgresql_probe_url(candidate_url),
                connect_args={"connect_timeout": 15},
            )
            with cand_engine.begin() as conn:
                actor_user = str(conn.execute(text("SELECT current_user")).scalar() or "")
                actor_priv = conn.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
                    {"r": actor_user},
                ).first()
                actor_is_privileged = bool(actor_priv and (actor_priv[0] or actor_priv[1]))
                logger.info(
                    "[PREFLIGHT] Synchronizing privileges from %s (user=%r) -> target_role=%r",
                    env_name,
                    actor_user,
                    target_role,
                )
                for role_to_grant in {migration_user, target_role}:
                    if not role_to_grant:
                        continue
                    target_priv = conn.execute(
                        text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
                        {"r": role_to_grant},
                    ).first()
                    target_is_privileged = bool(target_priv and (target_priv[0] or target_priv[1]))
                    q_role = _quote_ident(role_to_grant)
                    for stmt in (
                        f"GRANT USAGE, CREATE ON SCHEMA public TO {q_role}",
                        f"GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO {q_role}",
                        f"GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO {q_role}",
                    ):
                        try:
                            with conn.begin_nested():
                                conn.execute(text(stmt))
                        except Exception:
                            pass
                    if not target_is_privileged:
                        try:
                            with conn.begin_nested():
                                conn.execute(
                                    text(f'REVOKE ALL ON "assistant_provider_windows" FROM {q_role}')
                                )
                        except Exception:
                            pass

                    if actor_user and actor_user != role_to_grant:
                        if not (actor_is_privileged and not target_is_privileged):
                            try:
                                with conn.begin_nested():
                                    conn.execute(
                                        text(f"GRANT {_quote_ident(actor_user)} TO {q_role}")
                                    )
                            except Exception:
                                pass

                        owned_tables = list(
                            conn.execute(
                                text(
                                    """
                                    SELECT tablename
                                      FROM pg_tables
                                     WHERE schemaname = current_schema()
                                       AND tableowner = :actor
                                    """
                                ),
                                {"actor": actor_user},
                            ).scalars()
                        )
                        for tbl in owned_tables:
                            try:
                                with conn.begin_nested():
                                    conn.execute(
                                        text(
                                            f"ALTER TABLE public.{_quote_ident(str(tbl))} OWNER TO {q_role}"
                                        )
                                    )
                            except Exception:
                                pass

                        owned_funcs = list(
                            conn.execute(
                                text(
                                    """
                                    SELECT p.oid::regprocedure::text
                                      FROM pg_proc p
                                      JOIN pg_namespace n ON n.oid = p.pronamespace
                                     WHERE n.nspname = current_schema()
                                       AND p.proname LIKE 'dentix_%'
                                       AND pg_get_userbyid(p.proowner) = :actor
                                    """
                                ),
                                {"actor": actor_user},
                            ).scalars()
                        )
                        for fn_sig in owned_funcs:
                            try:
                                with conn.begin_nested():
                                    conn.execute(
                                        text(f"ALTER FUNCTION {fn_sig} OWNER TO {q_role}")
                                    )
                            except Exception:
                                pass
        except Exception as exc:
            logger.debug("[PREFLIGHT] Pre-migration sync for %s skipped: %s", env_name, exc)
        finally:
            if cand_engine is not None:
                cand_engine.dispose()

    if not os.getenv("DENTIX_MIGRATION_SET_ROLE") and missing_owner_roles:
        try:
            with engine.begin() as conn:
                for owner_role in missing_owner_roles:
                    try:
                        with conn.begin_nested():
                            conn.execute(text(f"SET LOCAL ROLE {_quote_ident(owner_role)}"))
                            os.environ["DENTIX_MIGRATION_SET_ROLE"] = owner_role
                            logger.info(
                                "[PREFLIGHT] Enabled DENTIX_MIGRATION_SET_ROLE=%r for Alembic DDL.",
                                owner_role,
                            )
                            break
                    except Exception:
                        pass
        except Exception:
            pass


def _sync_postgresql_runtime_privileges(engine, migration_url: str) -> None:
    """Ensure runtime roles retain table and sequence DML privileges after migration."""
    if engine.name != "postgresql":
        return

    runtime_roles: set[str] = set()
    for env_name in ("DATABASE_URL", "SYSTEM_DATABASE_URL"):
        raw_url = _normalize_db_url(os.getenv(env_name))
        if not raw_url:
            continue
        if not _same_database_target(migration_url, raw_url):
            logger.warning(
                "[PREFLIGHT] Runtime privilege sync skipped for %s: database target did not match migration target.",
                env_name,
            )
            continue
        probe = _probe_postgresql_candidate(raw_url)
        current_user = str((probe or {}).get("current_user") or "")
        if not current_user:
            logger.warning(
                "[PREFLIGHT] Runtime privilege sync skipped for %s: could not probe current_user.",
                env_name,
            )
            continue
        runtime_roles.add(current_user)

    if not runtime_roles:
        return

    def _apply_grants(target_conn, roles: list[str]) -> None:
        for role_name in roles:
            q_role = _quote_ident(role_name)
            for stmt in (
                f"GRANT USAGE ON SCHEMA public TO {q_role}",
                f"GRANT SELECT, INSERT, UPDATE, DELETE, TRIGGER, REFERENCES ON ALL TABLES IN SCHEMA public TO {q_role}",
                f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {q_role}",
            ):
                try:
                    with target_conn.begin_nested():
                        target_conn.execute(text(stmt))
                except Exception as exc:
                    logger.warning(
                        "[PREFLIGHT] Could not apply runtime grant for role=%r (%s)",
                        role_name,
                        type(exc).__name__,
                    )

    sorted_roles = sorted(runtime_roles)
    try:
        with engine.begin() as conn:
            conn_user = str(conn.execute(text("SELECT current_user")).scalar() or "")
            _apply_grants(conn, sorted_roles)

            set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
            if set_role and set_role != conn_user:
                try:
                    with conn.begin_nested():
                        conn.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                        try:
                            _apply_grants(conn, sorted_roles)
                        finally:
                            conn.execute(text("RESET ROLE"))
                except Exception as exc:
                    logger.warning(
                        "[PREFLIGHT] Could not apply runtime grants under role=%r (%s)",
                        set_role,
                        type(exc).__name__,
                    )

            isolated = False
            if set_role and set_role != conn_user:
                try:
                    with conn.begin_nested():
                        conn.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                        try:
                            _install_postgresql_provider_windows_isolation(conn)
                        finally:
                            conn.execute(text("RESET ROLE"))
                        isolated = True
                except Exception as exc:
                    logger.debug(
                        "[PREFLIGHT] Provider windows isolation under role=%r fell back (%s)",
                        set_role,
                        type(exc).__name__,
                    )
            if not isolated:
                try:
                    with conn.begin_nested():
                        _install_postgresql_provider_windows_isolation(conn)
                except Exception as exc:
                    logger.warning(
                        "[PREFLIGHT] Could not enforce assistant_provider_windows isolation: %s",
                        exc,
                    )
        logger.info(
            "[PREFLIGHT] Synchronized PostgreSQL runtime privileges for roles: %s",
            sorted_roles,
        )
    except Exception as exc:
        logger.warning(
            "[PREFLIGHT] Post-migration privilege sync failed (%s)",
            type(exc).__name__,
        )


def _verify_alembic_heads(engine, alembic_cfg) -> bool:
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    expected = set(ScriptDirectory.from_config(alembic_cfg).get_heads())
    with engine.begin() as connection:
        set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
        if set_role and connection.dialect.name == "postgresql":
            try:
                connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
            except Exception:
                pass
        current = set(MigrationContext.configure(connection).get_current_heads())
    if current != expected:
        logger.error(
            "[PREFLIGHT] Alembic revision mismatch. current=%s expected=%s",
            sorted(current),
            sorted(expected),
        )
        return False
    logger.info("[PREFLIGHT] Alembic heads verified: %s", sorted(current))
    return True


def run_alembic_upgrade():
    """Bootstrap an empty DB or upgrade an existing versioned DB to head."""
    from alembic import command

    os.environ.pop("DENTIX_MIGRATION_SET_ROLE", None)
    db_url = _database_url()
    if not db_url:
        logger.error("[PREFLIGHT] DATABASE_URL is not set.")
        return False

    try:
        alembic_cfg = _alembic_config(db_url)
        engine = create_engine(db_url)
    except Exception as exc:
        logger.error("[PREFLIGHT] Failed to initialize migration engine: %s", exc)
        return False

    try:
        all_tables = _table_names(engine)
        tables = all_tables - {"alembic_version", BOOTSTRAP_MARKER}
        bootstrap_in_progress = BOOTSTRAP_MARKER in all_tables

        if bootstrap_in_progress:
            logger.warning(
                "[PREFLIGHT] Incomplete fresh bootstrap marker found; resuming safely."
            )
            _bootstrap_fresh_database(engine, alembic_cfg)
            _sync_postgresql_runtime_privileges(engine, db_url)
        elif not tables:
            _bootstrap_fresh_database(engine, alembic_cfg)
            _sync_postgresql_runtime_privileges(engine, db_url)
        else:
            # Never disguise a partial/corrupt or unknown unversioned database
            # as a fresh one. Existing Dentix schemas must have both the core
            # tenant table and Alembic bookkeeping before historical deltas run.
            if "tenants" not in tables:
                logger.error(
                    "[PREFLIGHT] Non-empty database has no tenants table; refusing "
                    "automatic bootstrap. Existing tables: %s",
                    sorted(tables),
                )
                return False
            if "alembic_version" not in all_tables:
                logger.error(
                    "[PREFLIGHT] Existing Dentix schema is not Alembic-versioned and "
                    "has no fresh-bootstrap marker. Refusing to guess its migration "
                    "state; manual migration review is required."
                )
                return False

            logger.info("[PREFLIGHT] Existing versioned schema detected; running alembic upgrade head ...")
            release_url, release_data_only = _rls_release_migration_url(engine, alembic_cfg, db_url)
            if release_url != db_url:
                release_engine = create_engine(release_url)
                release_alembic_cfg = _alembic_config(release_url)
                if release_engine.name == "postgresql" and not release_data_only:
                    _prepare_postgresql_migration_privileges(release_engine, release_url)
                command.upgrade(release_alembic_cfg, "d3e4f5a6b7c8")
                release_engine.dispose()

            if engine.name == "postgresql" and not release_data_only:
                _prepare_postgresql_migration_privileges(engine, db_url)

            if not _is_alembic_at_head(engine, alembic_cfg):
                command.upgrade(alembic_cfg, "head")
                _sync_postgresql_runtime_privileges(engine, db_url)
            else:
                command.upgrade(alembic_cfg, "head")
                if engine.name == "postgresql":
                    _sync_postgresql_runtime_privileges(engine, db_url)
            logger.info("[PREFLIGHT] Alembic upgrade completed successfully.")

        if engine.name == "postgresql":
            rls_failures = _verify_postgresql_rls(
                engine, tuple(RLS_TABLES) + ("notifications",)
            )
            bypass_failures = [
                f for f in rls_failures if "no_application_bypass=False" in f
            ]
            if bypass_failures:
                logger.warning(
                    "[PREFLIGHT] Legacy application-controlled RLS bypass detected (%s); repairing policies: %s",
                    len(bypass_failures),
                    bypass_failures,
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    _repair_postgresql_rls_policies(connection)
                _sync_postgresql_runtime_privileges(engine, db_url)

            missing_owner_policies = _verify_postgresql_assistant_owner_policies(engine)
            if missing_owner_policies:
                logger.warning(
                    "[PREFLIGHT] Missing assistant owner RLS policies detected (%s); repairing.",
                    len(missing_owner_policies),
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
                    if set_role:
                        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                    _install_postgresql_assistant_owner_policies(connection)
                    _install_postgresql_assistant_ref_triggers(connection)
                _sync_postgresql_runtime_privileges(engine, db_url)

            missing_gates = _verify_postgresql_restore_write_gates(engine)
            if missing_gates:
                logger.warning(
                    "[PREFLIGHT] Missing restore write gates detected (%s); applying additive installation.",
                    len(missing_gates),
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
                    if set_role:
                        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                    _install_postgresql_restore_write_gates(connection)
                _sync_postgresql_runtime_privileges(engine, db_url)
                remaining_missing = _verify_postgresql_restore_write_gates(engine)
                if remaining_missing:
                    logger.error(
                        "[PREFLIGHT] Restore write gates repair failed; %s gates still missing: %s",
                        len(remaining_missing),
                        remaining_missing,
                    )
                    return False

            missing_triggers = _verify_postgresql_child_tenant_triggers(engine)
            if missing_triggers:
                logger.warning(
                    "[PREFLIGHT] Missing child tenant triggers detected (%s); applying additive installation.",
                    len(missing_triggers),
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
                    if set_role:
                        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                    _repair_postgresql_child_tenant_triggers(connection)
                _sync_postgresql_runtime_privileges(engine, db_url)
                remaining_triggers = _verify_postgresql_child_tenant_triggers(engine)
                if remaining_triggers:
                    logger.error(
                        "[PREFLIGHT] Child tenant triggers repair failed; %s triggers still missing: %s",
                        len(remaining_triggers),
                        remaining_triggers,
                    )
                    return False

            system_table_failures = _verify_postgresql_system_table_isolation(engine)
            if system_table_failures:
                logger.warning(
                    "[PREFLIGHT] System table isolation drift detected (%s); repairing: %s",
                    len(system_table_failures),
                    system_table_failures,
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
                    if set_role:
                        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                    _install_postgresql_provider_windows_isolation(connection)
                _sync_postgresql_runtime_privileges(engine, db_url)
                remaining_sys_failures = _verify_postgresql_system_table_isolation(engine)
                if remaining_sys_failures:
                    logger.error(
                        "[PREFLIGHT] System table isolation repair failed: %s",
                        remaining_sys_failures,
                    )
                    return False

            deletion_failures = _verify_postgresql_deletion_record_indefinite_contract(engine)
            if deletion_failures:
                logger.warning(
                    "[PREFLIGHT] Deletion record INDEFINITE retention drift detected (%s); repairing: %s",
                    len(deletion_failures),
                    deletion_failures,
                )
                _prepare_postgresql_migration_privileges(engine, db_url)
                with engine.begin() as connection:
                    set_role = os.getenv("DENTIX_MIGRATION_SET_ROLE")
                    if set_role:
                        connection.execute(text(f"SET LOCAL ROLE {_quote_ident(set_role)}"))
                    _repair_postgresql_deletion_record_indefinite_contract(connection)
                remaining_del_failures = _verify_postgresql_deletion_record_indefinite_contract(engine)
                if remaining_del_failures:
                    logger.error(
                        "[PREFLIGHT] Deletion record INDEFINITE retention repair failed: %s",
                        remaining_del_failures,
                    )
                    return False

            number_fence_failures = _verify_postgresql_legacy_number_writer_fences(engine)
            if number_fence_failures:
                logger.error(
                    "[PREFLIGHT] CRITICAL: legacy number writer fences missing on stamped database; "
                    "refusing silent repair and failing closed before traffic: %s",
                    number_fence_failures,
                )
                return False

        return _verify_alembic_heads(engine, alembic_cfg)
    except BaseException as exc:
        logger.error(
            "[PREFLIGHT] Migration/bootstrap FAILED with base exception: %s",
            exc,
            exc_info=True,
        )
        return False
    finally:
        engine.dispose()


def _verify_postgresql_rls(engine, tables: Iterable[str]) -> list[str]:
    """Return RLS invariant failures for the requested PostgreSQL tables."""
    if engine.name != "postgresql":
        return []

    failures: list[str] = []
    with engine.connect() as connection:
        for table in tables:
            row = connection.execute(
                text(
                    """
                    SELECT c.relrowsecurity, c.relforcerowsecurity,
                           EXISTS (
                               SELECT 1 FROM pg_policies p
                               WHERE p.schemaname = current_schema()
                                 AND p.tablename = :table
                           ) AS has_policy,
                           NOT EXISTS (
                               SELECT 1 FROM pg_policies p
                               WHERE p.schemaname = current_schema()
                                 AND p.tablename = :table
                                 AND (
                                     COALESCE(p.qual, '') LIKE '%rls.bypass_rls%'
                                     OR COALESCE(p.with_check, '') LIKE '%rls.bypass_rls%'
                                     OR COALESCE(p.qual, '') LIKE '%app.bypass_rls%'
                                     OR COALESCE(p.with_check, '') LIKE '%app.bypass_rls%'
                                     OR COALESCE(p.qual, '') LIKE '%app.current_tenant_id%'
                                     OR COALESCE(p.with_check, '') LIKE '%app.current_tenant_id%'
                                 )
                           ) AS no_application_bypass
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = current_schema()
                      AND c.relname = :table
                    """
                ),
                {"table": table},
            ).first()
            if not row:
                failures.append(f"{table}:missing")
            elif not (bool(row[0]) and bool(row[1]) and bool(row[2]) and bool(row[3])):
                failures.append(
                    f"{table}:enabled={bool(row[0])},forced={bool(row[1])},"
                    f"policy={bool(row[2])},no_application_bypass={bool(row[3])}"
                )
    return failures


def _verify_postgresql_assistant_owner_policies(engine) -> list[str]:
    """Verify AS RESTRICTIVE owner policies exist on assistant tables."""
    if engine.name != "postgresql":
        return []

    expected = (
        ("assistant_conversations", "assistant_conversations_owner_policy"),
        ("assistant_messages", "assistant_messages_owner_policy"),
        ("assistant_action_drafts", "assistant_action_drafts_owner_policy"),
        ("assistant_executions", "assistant_executions_owner_policy"),
        ("assistant_request_runs", "assistant_request_runs_owner_policy"),
        ("assistant_deletion_records", "assistant_deletion_records_owner_policy"),
    )
    failures: list[str] = []
    with engine.connect() as connection:
        existing_tables = set(inspect(connection).get_table_names())
        for table, policy_name in expected:
            if table not in existing_tables:
                failures.append(f"{table}:table_missing")
                continue
            row = connection.execute(
                text(
                    """
                    SELECT permissive, qual, with_check
                    FROM pg_policies
                    WHERE schemaname = current_schema()
                      AND tablename = :table
                      AND policyname = :policy
                    """
                ),
                {"table": table, "policy": policy_name},
            ).first()
            if not row:
                failures.append(f"{table}:{policy_name}:missing")
            elif str(row[0]).upper() != "RESTRICTIVE":
                failures.append(f"{table}:{policy_name}:not_restrictive:{row[0]}")
            elif "rls.user_id" not in (row[1] or "") or "rls.user_id" not in (row[2] or ""):
                failures.append(f"{table}:{policy_name}:missing_user_id_predicate")
            elif "rls.bypass_rls" in (row[1] or "") or "rls.bypass_rls" in (row[2] or ""):
                failures.append(f"{table}:{policy_name}:forbidden_bypass")
    return failures


def _verify_postgresql_child_tenant_triggers(engine) -> list[str]:
    if engine.name != "postgresql":
        return []
    expected = {
        _child_tenant_trigger_name(table, key)
        for table, key, _, _ in CHILD_TENANT_RELATIONSHIPS
    }
    with engine.connect() as connection:
        existing_tables = set(inspect(connection).get_table_names())
        if "assistant_action_drafts" in existing_tables:
            expected.add("trg_assistant_action_drafts_refs_owner")
        if "assistant_executions" in existing_tables:
            expected.add("trg_assistant_executions_refs_owner")
        if "assistant_request_runs" in existing_tables:
            expected.add("trg_assistant_request_runs_refs_owner")
        present = set(
            connection.execute(
                text(
                    """SELECT tgname FROM pg_trigger
                       WHERE NOT tgisinternal AND tgname = ANY(:names)"""
                ),
                {"names": list(expected)},
            ).scalars()
        )
        failures = sorted(expected - present)
        if "assistant_request_runs" in existing_tables:
            func_def = connection.execute(
                text(
                    """
                    SELECT pg_get_functiondef(p.oid)
                      FROM pg_proc p
                      JOIN pg_namespace n ON n.oid = p.pronamespace
                     WHERE n.nspname = current_schema()
                       AND p.proname = 'dentix_assert_assistant_request_run_refs'
                    """
                )
            ).scalar()
            if not func_def:
                failures.append("dentix_assert_assistant_request_run_refs:missing")
            else:
                normalized_def = " ".join(str(func_def).lower().split())
                if (
                    "r.user_id is null or" in normalized_def
                    or "r.user_id is not null" not in normalized_def
                    or "r.user_id = new.owner_user_id" not in normalized_def
                ):
                    failures.append("dentix_assert_assistant_request_run_refs:stale_null_actor")
    return failures


def _verify_postgresql_system_table_isolation(engine) -> list[str]:
    """Verify assistant_provider_windows cannot be accessed by non-system runtime roles."""
    if engine.name != "postgresql":
        return []

    failures: list[str] = []
    with engine.connect() as connection:
        existing_tables = set(inspect(connection).get_table_names())
        if "assistant_provider_windows" not in existing_tables:
            return []

        rls_row = connection.execute(
            text(
                """
                SELECT c.relrowsecurity, c.relforcerowsecurity, pg_get_userbyid(c.relowner)
                  FROM pg_class c
                  JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = current_schema()
                   AND c.relname = 'assistant_provider_windows'
                """
            )
        ).first()
        if not rls_row or not bool(rls_row[0]) or not bool(rls_row[1]):
            failures.append("assistant_provider_windows:rls_not_forced")
        table_owner = str(rls_row[2]) if rls_row else ""

        policy_count = int(
            connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                      FROM pg_policies
                     WHERE schemaname = current_schema()
                       AND tablename = 'assistant_provider_windows'
                    """
                )
            ).scalar()
            or 0
        )
        if policy_count > 0:
            failures.append(f"assistant_provider_windows:unexpected_policies:{policy_count}")

        public_acl = connection.execute(
            text(
                """
                SELECT 1
                  FROM pg_class c
                  JOIN pg_namespace n ON n.oid = c.relnamespace
                  CROSS JOIN LATERAL aclexplode(c.relacl) AS a
                 WHERE n.nspname = current_schema()
                   AND c.relname = 'assistant_provider_windows'
                   AND a.grantee = 0
                 LIMIT 1
                """
            )
        ).scalar()
        if public_acl:
            failures.append("assistant_provider_windows:public_privilege_granted")

        non_system_roles = list(
            connection.execute(
                text(
                    """
                    SELECT DISTINCT r.rolname
                      FROM pg_class c
                      JOIN pg_namespace n ON n.oid = c.relnamespace
                      CROSS JOIN LATERAL aclexplode(c.relacl) AS a
                      JOIN pg_roles r ON r.oid = a.grantee
                     WHERE n.nspname = current_schema()
                       AND c.relname = 'assistant_provider_windows'
                       AND a.grantee <> 0
                       AND a.grantee <> c.relowner
                       AND NOT r.rolsuper
                       AND NOT r.rolbypassrls
                    """
                )
            ).scalars()
        )
        for role_name in non_system_roles:
            failures.append(f"assistant_provider_windows:non_system_grant:{role_name}")

        ref_url = str(engine.url.render_as_string(hide_password=False))
        app_url = _normalize_db_url(os.getenv("DATABASE_URL"))
        if app_url and _same_database_target(ref_url, app_url):
            probe = _probe_postgresql_candidate(app_url)
            app_user = str((probe or {}).get("current_user") or "")
            if app_user:
                role_flags = connection.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
                    {"r": app_user},
                ).first()
                if (
                    role_flags
                    and not bool(role_flags[0])
                    and not bool(role_flags[1])
                    and app_user != table_owner
                ):
                    for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                        has_priv = connection.execute(
                            text(
                                "SELECT has_table_privilege(:u, 'assistant_provider_windows', :p)"
                            ),
                            {"u": app_user, "p": priv},
                        ).scalar()
                        if bool(has_priv):
                            failures.append(
                                f"assistant_provider_windows:app_role_has_{priv.lower()}:{app_user}"
                            )

        sys_url = _normalize_db_url(os.getenv("SYSTEM_DATABASE_URL"))
        if sys_url and _same_database_target(ref_url, sys_url):
            probe = _probe_postgresql_candidate(sys_url)
            sys_user = str((probe or {}).get("current_user") or "")
            if sys_user:
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    has_priv = connection.execute(
                        text(
                            "SELECT has_table_privilege(:u, 'assistant_provider_windows', :p)"
                        ),
                        {"u": sys_user, "p": priv},
                    ).scalar()
                    if not bool(has_priv):
                        failures.append(
                            f"assistant_provider_windows:system_role_missing_{priv.lower()}:{sys_user}"
                        )

    return failures


def _verify_postgresql_deletion_record_indefinite_contract(engine) -> list[str]:
    """Verify assistant_deletion_records.expires_at supports NULL (INDEFINITE) retention."""
    if engine.name != "postgresql":
        return []

    failures: list[str] = []
    with engine.connect() as connection:
        existing_tables = set(inspect(connection).get_table_names())
        if "assistant_deletion_records" not in existing_tables:
            return []

        is_nullable = connection.execute(
            text(
                """
                SELECT is_nullable
                  FROM information_schema.columns
                 WHERE table_schema = current_schema()
                   AND table_name = 'assistant_deletion_records'
                   AND column_name = 'expires_at'
                """
            )
        ).scalar()
        if str(is_nullable or "").upper() != "YES":
            failures.append("assistant_deletion_records.expires_at:not_nullable")

        check_def = connection.execute(
            text(
                """
                SELECT pg_get_constraintdef(c.oid)
                  FROM pg_constraint c
                  JOIN pg_class t ON t.oid = c.conrelid
                  JOIN pg_namespace n ON n.oid = t.relnamespace
                 WHERE n.nspname = current_schema()
                   AND t.relname = 'assistant_deletion_records'
                   AND c.conname = 'ck_assistant_deletion_records_expiry_after_deleted'
                """
            )
        ).scalar()
        normalized = " ".join(str(check_def or "").lower().split())
        if "expires_at is null" not in normalized or "expires_at > deleted_at" not in normalized:
            failures.append("ck_assistant_deletion_records_expiry_after_deleted:disallows_null")

    return failures


def _repair_postgresql_deletion_record_indefinite_contract(connection) -> None:
    """Align assistant_deletion_records.expires_at to nullable INDEFINITE without touching rows."""
    if connection.dialect.name != "postgresql":
        return

    exists = connection.execute(
        text(
            "SELECT 1 FROM pg_tables WHERE schemaname = current_schema() "
            "AND tablename = 'assistant_deletion_records'"
        )
    ).scalar()
    if not exists:
        return

    connection.execute(
        text('ALTER TABLE "assistant_deletion_records" ALTER COLUMN "expires_at" DROP NOT NULL')
    )
    connection.execute(
        text(
            'ALTER TABLE "assistant_deletion_records" '
            'DROP CONSTRAINT IF EXISTS "ck_assistant_deletion_records_expiry_after_deleted"'
        )
    )
    connection.execute(
        text(
            'ALTER TABLE "assistant_deletion_records" '
            'ADD CONSTRAINT "ck_assistant_deletion_records_expiry_after_deleted" '
            'CHECK (expires_at IS NULL OR expires_at > deleted_at)'
        )
    )


def _verify_postgresql_child_patient_triggers(engine) -> list[str]:
    if engine.name != "postgresql":
        return []
    expected = _get_all_g1_patient_triggers() | _get_clinical_charges_patient_triggers()
    with engine.connect() as connection:
        present = set(
            connection.execute(
                text(
                    """SELECT tgname FROM pg_trigger
                       WHERE NOT tgisinternal AND tgname = ANY(:names)"""
                ),
                {"names": list(expected)},
            ).scalars()
        )
    return sorted(expected - present)


def _verify_postgresql_restore_write_gates(engine) -> list[str]:
    """Return missing restore write-gate functions or triggers in PostgreSQL."""
    if engine.name != "postgresql":
        return []

    failures: list[str] = []
    with engine.connect() as connection:
        procs = set(
            connection.execute(
                text(
                    """
                    SELECT proname FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = current_schema()
                      AND proname IN ('dentix_clinic_write_gate', 'dentix_price_item_write_gate')
                    """
                )
            ).scalars()
        )
        if "dentix_clinic_write_gate" not in procs:
            failures.append("function:dentix_clinic_write_gate:missing")
        if "dentix_price_item_write_gate" not in procs:
            failures.append("function:dentix_price_item_write_gate:missing")

        existing_tables = set(
            connection.execute(
                text(
                    """
                    SELECT tablename FROM pg_tables
                    WHERE schemaname = current_schema()
                    """
                )
            ).scalars()
        )
        expected_tables = [t for t in RESTORE_WRITE_GATE_TABLES if t in existing_tables]
        if "price_list_items" in existing_tables:
            expected_tables.append("price_list_items")

        triggers = set(
            connection.execute(
                text(
                    """
                    SELECT c.relname FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = current_schema()
                      AND NOT t.tgisinternal
                      AND t.tgname = 'clinic_write_gate'
                    """
                )
            ).scalars()
        )
        for tbl in expected_tables:
            if tbl not in triggers:
                failures.append(f"trigger:{tbl}:clinic_write_gate:missing")

    return failures


def _verify_postgresql_legacy_number_writer_fences(engine) -> list[str]:
    """Return missing legacy number writer fence functions or triggers in PostgreSQL."""
    if engine.name != "postgresql":
        return []

    required_procs = (
        "dentix_assert_managed_number_write",
        "dentix_fence_patient_file_number_writer",
        "dentix_fence_payment_receipt_number_writer",
    )
    required_triggers = (
        ("patients", "trg_patients_fence_legacy_file_number"),
        ("payments", "trg_payments_fence_legacy_receipt_number"),
    )

    failures: list[str] = []
    with engine.connect() as connection:
        procs = set(
            connection.execute(
                text(
                    """
                    SELECT proname FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = current_schema()
                      AND proname = ANY(:names)
                    """
                ),
                {"names": list(required_procs)},
            ).scalars()
        )
        for proc in required_procs:
            if proc not in procs:
                failures.append(f"function:{proc}:missing")

        existing_tables = set(
            connection.execute(
                text(
                    """
                    SELECT tablename FROM pg_tables
                    WHERE schemaname = current_schema()
                    """
                )
            ).scalars()
        )
        present_triggers = {
            (str(row[0]), str(row[1]))
            for row in connection.execute(
                text(
                    """
                    SELECT c.relname, t.tgname FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = current_schema()
                      AND NOT t.tgisinternal
                      AND t.tgenabled <> 'D'
                      AND t.tgname IN (
                          'trg_patients_fence_legacy_file_number',
                          'trg_payments_fence_legacy_receipt_number'
                      )
                    """
                )
            ).fetchall()
        }
        for tbl, trg in required_triggers:
            if tbl in existing_tables and (tbl, trg) not in present_triggers:
                failures.append(f"trigger:{tbl}:{trg}:missing")

    return failures


APPEND_ONLY_AUDIT_TABLES = frozenset(
    {
        "state_transitions_audit",
        "share_access_audit",
    }
)


def _verify_postgresql_runtime_privileges(engine) -> list[str]:
    """Verify DATABASE_URL and SYSTEM_DATABASE_URL roles hold required schema and table privileges."""
    if engine.name != "postgresql":
        return []

    failures: list[str] = []
    ref_url = str(engine.url.render_as_string(hide_password=False))

    for env_name, is_system_env in (("DATABASE_URL", False), ("SYSTEM_DATABASE_URL", True)):
        raw_url = _normalize_db_url(os.getenv(env_name))
        if not raw_url or not _same_database_target(ref_url, raw_url):
            continue
        probe = _probe_postgresql_candidate(raw_url)
        role_name = str((probe or {}).get("current_user") or "")
        if not role_name:
            failures.append(f"{env_name}:probe_failed")
            continue

        with engine.connect() as connection:
            has_usage = connection.execute(
                text("SELECT has_schema_privilege(:u, current_schema(), 'USAGE')"),
                {"u": role_name},
            ).scalar()
            if not bool(has_usage):
                failures.append(f"schema:{role_name}:missing_usage")

            existing_tables = set(inspect(connection).get_table_names())
            full_dml_tables = sorted(
                (
                    (set(RLS_TABLES) | {"notifications"})
                    - APPEND_ONLY_AUDIT_TABLES
                    - ({"assistant_provider_windows"} if not is_system_env else set())
                )
                & existing_tables
            )
            audit_tables = sorted(APPEND_ONLY_AUDIT_TABLES & existing_tables)
            groups: list[tuple[list[str], list[str]]] = [
                (full_dml_tables, ["SELECT", "INSERT", "UPDATE", "DELETE"]),
                (
                    audit_tables,
                    ["SELECT", "INSERT", "DELETE"] if is_system_env else ["SELECT", "INSERT"],
                ),
            ]
            if "tenants" in existing_tables:
                groups.append(
                    (
                        ["tenants"],
                        ["SELECT", "INSERT", "UPDATE", "DELETE"]
                        if is_system_env
                        else ["SELECT", "UPDATE"],
                    )
                )
            if "feature_flags" in existing_tables:
                groups.append(
                    (
                        ["feature_flags"],
                        ["SELECT", "INSERT", "UPDATE"] if is_system_env else ["SELECT"],
                    )
                )

            missing_query = text(
                """
                SELECT t.tbl, p.priv
                  FROM unnest(CAST(:tables AS text[])) AS t(tbl)
                  CROSS JOIN unnest(CAST(:privs AS text[])) AS p(priv)
                 WHERE NOT has_table_privilege(:u, format('%I.%I', current_schema(), t.tbl), p.priv)
                """
            )
            for tables, privs in groups:
                if not tables:
                    continue
                missing_rows = connection.execute(
                    missing_query,
                    {"u": role_name, "tables": tables, "privs": privs},
                ).fetchall()
                for tbl, priv in missing_rows:
                    failures.append(f"{tbl}:missing_{str(priv).lower()}:{role_name}")

    return failures


def run_migration_health_check():
    """Verify critical schema and PostgreSQL tenant-isolation invariants."""
    logger.info("[PREFLIGHT] Running migration health check ...")

    db_url = _database_url()
    if not db_url:
        logger.error("[PREFLIGHT] DATABASE_URL is not set.")
        return False

    try:
        engine = create_engine(db_url)
    except Exception as exc:
        logger.error("[PREFLIGHT] Failed to create sync engine: %s", exc)
        return False

    checks = [
        ("users", "tenant_id"),
        ("patients", "tenant_id"),
        ("appointments", "tenant_id"),
        ("treatments", "tenant_id"),
        ("payments", "tenant_id"),
        ("lab_orders", "tenant_id"),
        ("salary_payments", "tenant_id"),
        ("subscription_payments", "tenant_id"),
        ("tooth_status", "tenant_id"),
        ("prescriptions", "tenant_id"),
        ("attachments", "tenant_id"),
        ("material_categories", "tenant_id"),
        ("material_sessions", "tenant_id"),
        ("stock_movements", "tenant_id"),
        ("subscription_renewal_requests", "tenant_id"),
        ("state_transitions_audit", "tenant_id"),
        ("treatment_recovery_outreach", "tenant_id"),
        ("medical_alert_confirmations", "tenant_id"),
        ("processed_events", "tenant_id"),
        ("installment_plans", "tenant_id"),
        ("installment_items", "tenant_id"),
        ("installment_payment_allocations", "tenant_id"),
        ("treatment_plan_share_links", "tenant_id"),
        ("share_access_audit", "tenant_id"),
        *((table, "tenant_id") for table in CLINICAL_G1_TABLES),
        *((table, "tenant_id") for table in CARE_WORKFLOW_TABLES),
    ]

    missing: list[str] = []
    try:
        inspector = inspect(engine)
        table_names = set(inspector.get_table_names())
        if BOOTSTRAP_MARKER in table_names:
            logger.error(
                "[PREFLIGHT] CRITICAL: fresh-bootstrap marker still present after migration."
            )
            return False

        for table, column in checks:
            if table not in table_names:
                missing.append(f"{table}.{column}")
                continue
            columns = {item["name"] for item in inspector.get_columns(table)}
            if column not in columns:
                missing.append(f"{table}.{column}")

        if missing:
            logger.error("[PREFLIGHT] CRITICAL: Missing schema components: %s", missing)
            return False

        required_nonnull = {
            "tooth_status",
            "prescriptions",
            "attachments",
            "material_sessions",
            "stock_movements",
            "subscription_renewal_requests",
            "state_transitions_audit",
            "treatment_recovery_outreach",
            "medical_alert_confirmations",
            "installment_plans",
            "installment_items",
            "installment_payment_allocations",
            "treatment_plan_share_links",
            "share_access_audit",
            *CLINICAL_G1_TABLES,
            *CARE_WORKFLOW_TABLES,
        }
        nullable = [
            table
            for table in required_nonnull
            if next(
                column
                for column in inspector.get_columns(table)
                if column["name"] == "tenant_id"
            ).get("nullable", True)
        ]
        if nullable:
            logger.error("[PREFLIGHT] CRITICAL: nullable tenant ownership: %s", nullable)
            return False

        rls_failures = _verify_postgresql_rls(
            engine, tuple(RLS_TABLES) + ("notifications",)
        )
        if rls_failures:
            logger.error("[PREFLIGHT] CRITICAL: RLS invariant failures: %s", rls_failures)
            return False

        owner_policy_failures = _verify_postgresql_assistant_owner_policies(engine)
        if owner_policy_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: assistant owner RLS policy failures: %s",
                owner_policy_failures,
            )
            return False

        trigger_failures = _verify_postgresql_child_tenant_triggers(engine)
        if trigger_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: child tenant triggers missing: %s",
                trigger_failures,
            )
            return False

        patient_trigger_failures = _verify_postgresql_child_patient_triggers(engine)
        if patient_trigger_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: G1 child patient triggers missing: %s",
                patient_trigger_failures,
            )
            return False

        gate_failures = _verify_postgresql_restore_write_gates(engine)
        if gate_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: restore write gates missing: %s",
                gate_failures,
            )
            return False

        number_fence_failures = _verify_postgresql_legacy_number_writer_fences(engine)
        if number_fence_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: legacy number writer fences missing: %s",
                number_fence_failures,
            )
            return False

        system_table_failures = _verify_postgresql_system_table_isolation(engine)
        if system_table_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: system table isolation failures: %s",
                system_table_failures,
            )
            return False

        runtime_priv_failures = _verify_postgresql_runtime_privileges(engine)
        if runtime_priv_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: runtime privilege verification failures: %s",
                runtime_priv_failures,
            )
            return False

        deletion_failures = _verify_postgresql_deletion_record_indefinite_contract(engine)
        if deletion_failures:
            logger.error(
                "[PREFLIGHT] CRITICAL: deletion record INDEFINITE contract failures: %s",
                deletion_failures,
            )
            return False

        logger.info("[PREFLIGHT] All critical schema and RLS checks passed.")
        return True
    finally:
        engine.dispose()


def main():
    logger.info("=" * 60)
    logger.info("[PREFLIGHT] Starting Dentix Migration Preflight Check")
    logger.info("=" * 60)

    if not run_alembic_upgrade():
        logger.critical("[PREFLIGHT] MIGRATION FAILED — ABORTING DEPLOYMENT")
        sys.exit(1)

    if not run_legacy_billing_alignment():
        logger.critical("[PREFLIGHT] BILLING COMPATIBILITY FAILED — ABORTING DEPLOYMENT")
        sys.exit(1)

    if not run_migration_health_check():
        logger.critical("[PREFLIGHT] HEALTH CHECK FAILED — ABORTING DEPLOYMENT")
        sys.exit(1)

    logger.info("=" * 60)
    logger.info("[PREFLIGHT] ALL CHECKS PASSED — Safe to start application")
    logger.info("=" * 60)
    sys.exit(0)


def run_legacy_billing_alignment():
    """Use the selected migration connection; a failed write aborts startup atomically."""
    from backend.services.legacy_billing_alignment import align_legacy_billing_terms

    engine = None
    try:
        db_url = _database_url()
        if not db_url:
            return False
        engine = create_engine(db_url)
        environment = os.getenv("DENTIX_DEPLOYMENT_ENVIRONMENT", os.getenv("ENVIRONMENT", "")).lower()
        required = environment in {"production", "prod", "staging"}
        align_legacy_billing_terms(engine, required=required)
        return True
    except Exception:
        logger.exception("[PREFLIGHT] Approved legacy billing terms could not be verified/applied")
        return False
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    import traceback

    try:
        main()
    except SystemExit as exc:
        if exc.code == 0 or exc.code is None:
            sys.exit(0)
        print(
            f"CRITICAL: Captured non-zero SystemExit ({exc.code}) at top level in preflight!",
            file=sys.stderr,
        )
        traceback.print_exc(file=sys.stderr)
        sys.exit(exc.code)
    except BaseException:
        print("CRITICAL: Captured BaseException at top level in preflight!", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        sys.exit(2)
