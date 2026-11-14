"""add assistant request runs and provider capacity windows

Revision ID: 6e7f8a9b0c1d
Revises: 5d6e7f8a9b0c
Create Date: 2026-11-13

T013 / Slice A03:
- assistant_provider_windows: system-level aggregate capacity telemetry (no tenant/user/PII)
- assistant_request_runs: tenant- and owner-isolated dispatch/usage telemetry linked
  to AIReservation without replacing AIQuotaService
- PostgreSQL FORCE RLS tenant + restrictive owner policies, public privilege
  revocation on provider windows, and tenant+owner/reservation consistency triggers
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "6e7f8a9b0c1d"
down_revision: Union[str, Sequence[str], None] = "5d6e7f8a9b0c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "assistant_provider_windows" not in tables:
        op.create_table(
            "assistant_provider_windows",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("provider_profile_id", sa.String(length=64), nullable=False),
            sa.Column("limit_group", sa.String(length=64), nullable=False),
            sa.Column("window_kind", sa.String(length=16), nullable=False),
            sa.Column("window_start_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("window_end_utc", sa.DateTime(timezone=True), nullable=False),
            sa.Column("reset_at_utc", sa.DateTime(timezone=True), nullable=True),
            sa.Column("estimated_requests", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("actual_requests", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("actual_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("actual_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("reserved_concurrency", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "provider_profile_id",
                "limit_group",
                "window_kind",
                "window_start_utc",
                name="uq_assistant_provider_windows_identity",
            ),
            sa.CheckConstraint(
                "window_kind IN ('minute', 'day')",
                name="ck_assistant_provider_windows_kind",
            ),
            sa.CheckConstraint(
                "window_start_utc < window_end_utc",
                name="ck_assistant_provider_windows_bounds",
            ),
            sa.CheckConstraint(
                "provider_profile_id <> '' AND limit_group <> ''",
                name="ck_assistant_provider_windows_profile_nonempty",
            ),
            sa.CheckConstraint(
                "estimated_requests >= 0 AND actual_requests >= 0",
                name="ck_assistant_provider_windows_requests_nonneg",
            ),
            sa.CheckConstraint(
                "estimated_input_tokens >= 0 AND estimated_output_tokens >= 0",
                name="ck_assistant_provider_windows_est_tokens_nonneg",
            ),
            sa.CheckConstraint(
                "actual_input_tokens >= 0 AND actual_output_tokens >= 0",
                name="ck_assistant_provider_windows_act_tokens_nonneg",
            ),
            sa.CheckConstraint(
                "reserved_concurrency >= 0",
                name="ck_assistant_provider_windows_concurrency_nonneg",
            ),
            sa.CheckConstraint(
                "version >= 1",
                name="ck_assistant_provider_windows_version_pos",
            ),
        )
        op.create_index(
            "ix_assistant_provider_windows_lookup",
            "assistant_provider_windows",
            ["provider_profile_id", "limit_group", "window_kind", "window_end_utc"],
            unique=False,
        )

    if "assistant_request_runs" not in tables:
        op.create_table(
            "assistant_request_runs",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("client_request_id", sa.String(length=64), nullable=False),
            sa.Column("conversation_id", sa.String(length=36), nullable=True),
            sa.Column("ai_reservation_id", sa.String(length=36), nullable=True),
            sa.Column(
                "provider_window_id",
                sa.String(length=36),
                sa.ForeignKey("assistant_provider_windows.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("provider_profile_id", sa.String(length=64), nullable=False),
            sa.Column("limit_group", sa.String(length=64), nullable=False),
            sa.Column("model_name", sa.String(length=64), nullable=False),
            sa.Column("dispatch_state", sa.String(length=32), nullable=False, server_default="pending"),
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("actual_input_tokens", sa.Integer(), nullable=True),
            sa.Column("actual_output_tokens", sa.Integer(), nullable=True),
            sa.Column("actual_total_tokens", sa.Integer(), nullable=True),
            sa.Column("latency_ms", sa.Integer(), nullable=True),
            sa.Column("provider_request_ref", sa.String(length=128), nullable=True),
            sa.Column("safe_error_code", sa.String(length=64), nullable=True),
            sa.Column("execution_receipt_refs", sa.JSON(), nullable=True),
            sa.Column("diagnostic_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "tenant_id",
                "owner_user_id",
                "client_request_id",
                name="uq_assistant_request_runs_tenant_owner_client_req",
            ),
            sa.CheckConstraint(
                "dispatch_state IN ('pending', 'capacity_blocked', 'dispatched', "
                "'succeeded', 'failed', 'uncertain', 'cancelled')",
                name="ck_assistant_request_runs_dispatch_state",
            ),
            sa.CheckConstraint(
                "attempt_count >= 0",
                name="ck_assistant_request_runs_attempt_nonneg",
            ),
            sa.CheckConstraint(
                "retry_count >= 0",
                name="ck_assistant_request_runs_retry_nonneg",
            ),
            sa.CheckConstraint(
                "estimated_input_tokens >= 0 AND estimated_output_tokens >= 0",
                name="ck_assistant_request_runs_est_tokens_nonneg",
            ),
            sa.CheckConstraint(
                "(actual_input_tokens IS NULL OR actual_input_tokens >= 0) "
                "AND (actual_output_tokens IS NULL OR actual_output_tokens >= 0) "
                "AND (actual_total_tokens IS NULL OR actual_total_tokens >= 0)",
                name="ck_assistant_request_runs_act_tokens_nonneg",
            ),
            sa.CheckConstraint(
                "latency_ms IS NULL OR latency_ms >= 0",
                name="ck_assistant_request_runs_latency_nonneg",
            ),
            sa.CheckConstraint(
                "client_request_id <> ''",
                name="ck_assistant_request_runs_client_req_nonempty",
            ),
            sa.CheckConstraint(
                "provider_profile_id <> '' AND limit_group <> '' AND model_name <> ''",
                name="ck_assistant_request_runs_provider_nonempty",
            ),
            sa.CheckConstraint(
                "diagnostic_expires_at > created_at",
                name="ck_assistant_request_runs_diag_expiry_after_created",
            ),
            sa.CheckConstraint(
                "completed_at IS NULL OR dispatched_at IS NULL OR completed_at >= dispatched_at",
                name="ck_assistant_request_runs_completed_after_dispatched",
            ),
        )
        op.create_index(
            "ix_assistant_request_runs_tenant_owner_created",
            "assistant_request_runs",
            ["tenant_id", "owner_user_id", "created_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_request_runs_tenant_reservation",
            "assistant_request_runs",
            ["tenant_id", "ai_reservation_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_request_runs_diag_expiry",
            "assistant_request_runs",
            ["diagnostic_expires_at"],
            unique=False,
        )

    if is_postgres:
        op.execute('REVOKE ALL ON "assistant_provider_windows" FROM PUBLIC')
        op.execute('ALTER TABLE "assistant_provider_windows" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "assistant_provider_windows" FORCE ROW LEVEL SECURITY')

        tenant_expr = (
            "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
        )
        owner_expr = (
            "owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
        )
        op.execute('ALTER TABLE "assistant_request_runs" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "assistant_request_runs" FORCE ROW LEVEL SECURITY')
        op.execute(
            'DROP POLICY IF EXISTS "assistant_request_runs_tenant_policy" '
            'ON "assistant_request_runs"'
        )
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_request_runs_tenant_policy"
                    ON "assistant_request_runs"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
            )
        )
        op.execute(
            'DROP POLICY IF EXISTS "assistant_request_runs_owner_policy" '
            'ON "assistant_request_runs"'
        )
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_request_runs_owner_policy"
                    ON "assistant_request_runs"
                    AS RESTRICTIVE
                    FOR ALL
                    USING ({owner_expr})
                    WITH CHECK ({owner_expr})'''
            )
        )

        op.execute(
            r"""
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

            DROP TRIGGER IF EXISTS "trg_assistant_request_runs_owner_user_id_parent_tenant" ON "assistant_request_runs";
            CREATE TRIGGER "trg_assistant_request_runs_owner_user_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "owner_user_id" ON "assistant_request_runs"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'users', 'owner_user_id', 'false'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_request_runs_refs_owner" ON "assistant_request_runs";
            CREATE TRIGGER "trg_assistant_request_runs_refs_owner"
                BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, conversation_id, ai_reservation_id ON "assistant_request_runs"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_request_run_refs();
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if is_postgres:
        if "assistant_request_runs" in tables:
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_request_runs_refs_owner" '
                'ON "assistant_request_runs"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_request_runs_owner_user_id_parent_tenant" '
                'ON "assistant_request_runs"'
            )
        op.execute("DROP FUNCTION IF EXISTS dentix_assert_assistant_request_run_refs()")

    if "assistant_request_runs" in tables:
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("assistant_request_runs")
        }
        for idx_name in (
            "ix_assistant_request_runs_diag_expiry",
            "ix_assistant_request_runs_tenant_reservation",
            "ix_assistant_request_runs_tenant_owner_created",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name="assistant_request_runs")
        op.drop_table("assistant_request_runs")

    if "assistant_provider_windows" in tables:
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("assistant_provider_windows")
        }
        if "ix_assistant_provider_windows_lookup" in existing_indexes:
            op.drop_index(
                "ix_assistant_provider_windows_lookup",
                table_name="assistant_provider_windows",
            )
        op.drop_table("assistant_provider_windows")
