"""add assistant action drafts and durable execution receipts

Revision ID: 5d6e7f8a9b0c
Revises: 4c5d6e7f8a9b
Create Date: 2026-11-13

T012 / Slice A03:
- assistant_action_drafts: erasable encrypted action drafts with version,
  payload digest, dependency links, and 10-minute confirmation expiry
- assistant_executions: bounded durable execution receipts decoupled from
  conversation/draft erasure with DB-level unique execution identity &
  idempotency constraints
- PostgreSQL FORCE RLS tenant + restrictive owner policies and
  tenant+owner consistency triggers
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "5d6e7f8a9b0c"
down_revision: Union[str, Sequence[str], None] = "4c5d6e7f8a9b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "assistant_conversations" in tables:
        existing_uqs = {
            uq.get("name")
            for uq in inspector.get_unique_constraints("assistant_conversations")
        }
        if "uq_assistant_conversations_id_tenant_owner" not in existing_uqs:
            if is_postgres:
                op.create_unique_constraint(
                    "uq_assistant_conversations_id_tenant_owner",
                    "assistant_conversations",
                    ["id", "tenant_id", "owner_user_id"],
                )
            else:
                with op.batch_alter_table("assistant_conversations") as batch_op:
                    batch_op.create_unique_constraint(
                        "uq_assistant_conversations_id_tenant_owner",
                        ["id", "tenant_id", "owner_user_id"],
                    )

    if "assistant_action_drafts" not in tables:
        op.create_table(
            "assistant_action_drafts",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("conversation_id", sa.String(length=36), nullable=False),
            sa.Column("action_id", sa.String(length=64), nullable=False),
            sa.Column("group_id", sa.String(length=36), nullable=True),
            sa.Column("step_index", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("depends_on_draft_id", sa.String(length=36), nullable=True),
            sa.Column("depends_on_action_id", sa.String(length=64), nullable=True),
            sa.Column("tool_name", sa.String(length=128), nullable=False),
            sa.Column("tool_version", sa.String(length=32), nullable=False, server_default="1"),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=True),
            sa.Column(
                "care_session_id",
                sa.Integer(),
                sa.ForeignKey("care_sessions.id"),
                nullable=True,
            ),
            sa.Column("state", sa.String(length=32), nullable=False, server_default="collecting"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("encrypted_parameters", sa.Text(), nullable=False),
            sa.Column("encryption_key_id", sa.String(length=64), nullable=True),
            sa.Column("payload_digest", sa.String(length=64), nullable=False),
            sa.Column("missing_fields_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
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
                "id",
                "tenant_id",
                "owner_user_id",
                name="uq_assistant_action_drafts_id_tenant_owner",
            ),
            sa.UniqueConstraint(
                "tenant_id",
                "owner_user_id",
                "action_id",
                "version",
                name="uq_assistant_action_drafts_identity_version",
            ),
            sa.ForeignKeyConstraint(
                ["conversation_id", "tenant_id", "owner_user_id"],
                [
                    "assistant_conversations.id",
                    "assistant_conversations.tenant_id",
                    "assistant_conversations.owner_user_id",
                ],
                name="fk_assistant_action_drafts_conversation_tenant_owner",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "state IN ('collecting', 'ready', 'executing', 'succeeded', "
                "'failed', 'uncertain', 'cancelled', 'expired', 'superseded')",
                name="ck_assistant_action_drafts_state",
            ),
            sa.CheckConstraint("version >= 1", name="ck_assistant_action_drafts_version_pos"),
            sa.CheckConstraint(
                "step_index >= 0",
                name="ck_assistant_action_drafts_step_index_nonneg",
            ),
            sa.CheckConstraint(
                "missing_fields_count >= 0",
                name="ck_assistant_action_drafts_missing_fields_nonneg",
            ),
            sa.CheckConstraint(
                "action_id <> ''",
                name="ck_assistant_action_drafts_action_id_nonempty",
            ),
            sa.CheckConstraint(
                "tool_name <> ''",
                name="ck_assistant_action_drafts_tool_name_nonempty",
            ),
            sa.CheckConstraint(
                "encrypted_parameters <> ''",
                name="ck_assistant_action_drafts_params_nonempty",
            ),
            sa.CheckConstraint(
                "payload_digest <> ''",
                name="ck_assistant_action_drafts_digest_nonempty",
            ),
            sa.CheckConstraint(
                "expires_at > created_at",
                name="ck_assistant_action_drafts_expiry_after_created",
            ),
            sa.CheckConstraint(
                "depends_on_draft_id IS NULL OR depends_on_draft_id <> id",
                name="ck_assistant_action_drafts_no_self_dep",
            ),
            sa.CheckConstraint(
                "confirmed_at IS NULL OR confirmed_at >= created_at",
                name="ck_assistant_action_drafts_confirmed_after_created",
            ),
            sa.CheckConstraint(
                "invalidated_at IS NULL OR invalidated_at >= created_at",
                name="ck_assistant_action_drafts_invalidated_after_created",
            ),
        )
        op.create_index(
            "ix_assistant_action_drafts_tenant_owner_conv",
            "assistant_action_drafts",
            ["tenant_id", "owner_user_id", "conversation_id", "state"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_action_drafts_tenant_owner_group",
            "assistant_action_drafts",
            ["tenant_id", "owner_user_id", "group_id", "step_index"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_action_drafts_expiry_state",
            "assistant_action_drafts",
            ["expires_at", "state"],
            unique=False,
        )

    if "assistant_executions" not in tables:
        op.create_table(
            "assistant_executions",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("conversation_id", sa.String(length=36), nullable=True),
            sa.Column("draft_id", sa.String(length=36), nullable=True),
            sa.Column("action_id", sa.String(length=64), nullable=False),
            sa.Column("draft_version", sa.Integer(), nullable=False),
            sa.Column("group_id", sa.String(length=36), nullable=True),
            sa.Column("depends_on_action_id", sa.String(length=64), nullable=True),
            sa.Column("tool_name", sa.String(length=128), nullable=False),
            sa.Column("tool_version", sa.String(length=32), nullable=False, server_default="1"),
            sa.Column("idempotency_key_digest", sa.String(length=64), nullable=False),
            sa.Column("payload_digest", sa.String(length=64), nullable=False),
            sa.Column("state", sa.String(length=32), nullable=False, server_default="executing"),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=True),
            sa.Column(
                "care_session_id",
                sa.Integer(),
                sa.ForeignKey("care_sessions.id"),
                nullable=True,
            ),
            sa.Column("target_entity_type", sa.String(length=64), nullable=True),
            sa.Column("target_entity_id", sa.String(length=64), nullable=True),
            sa.Column("outcome_code", sa.String(length=64), nullable=True),
            sa.Column("safe_error_code", sa.String(length=64), nullable=True),
            sa.Column(
                "started_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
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
                "action_id",
                "draft_version",
                name="uq_assistant_executions_identity",
            ),
            sa.UniqueConstraint(
                "tenant_id",
                "owner_user_id",
                "idempotency_key_digest",
                name="uq_assistant_executions_idempotency",
            ),
            sa.CheckConstraint(
                "state IN ('executing', 'succeeded', 'failed', 'uncertain')",
                name="ck_assistant_executions_state",
            ),
            sa.CheckConstraint(
                "draft_version >= 1",
                name="ck_assistant_executions_draft_version_pos",
            ),
            sa.CheckConstraint(
                "action_id <> ''",
                name="ck_assistant_executions_action_id_nonempty",
            ),
            sa.CheckConstraint(
                "tool_name <> ''",
                name="ck_assistant_executions_tool_name_nonempty",
            ),
            sa.CheckConstraint(
                "idempotency_key_digest <> ''",
                name="ck_assistant_executions_idempotency_nonempty",
            ),
            sa.CheckConstraint(
                "payload_digest <> ''",
                name="ck_assistant_executions_digest_nonempty",
            ),
            sa.CheckConstraint(
                "completed_at IS NULL OR completed_at >= started_at",
                name="ck_assistant_executions_completed_after_started",
            ),
        )
        op.create_index(
            "ix_assistant_executions_tenant_owner_state_created",
            "assistant_executions",
            ["tenant_id", "owner_user_id", "state", "created_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_executions_tenant_owner_patient",
            "assistant_executions",
            ["tenant_id", "owner_user_id", "patient_id", "created_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_executions_tenant_group",
            "assistant_executions",
            ["tenant_id", "owner_user_id", "group_id"],
            unique=False,
        )

    if is_postgres:
        tenant_expr = (
            "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
        )
        owner_expr = (
            "owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
        )

        for table_name in ("assistant_action_drafts", "assistant_executions"):
            op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
            op.execute(f'DROP POLICY IF EXISTS "{table_name}_tenant_policy" ON "{table_name}"')
            op.execute(
                sa.text(
                    f'''CREATE POLICY "{table_name}_tenant_policy"
                        ON "{table_name}"
                        FOR ALL
                        USING ({tenant_expr})
                        WITH CHECK ({tenant_expr})'''
                )
            )
            op.execute(f'DROP POLICY IF EXISTS "{table_name}_owner_policy" ON "{table_name}"')
            op.execute(
                sa.text(
                    f'''CREATE POLICY "{table_name}_owner_policy"
                        ON "{table_name}"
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

            DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_owner_user_id_parent_tenant" ON "assistant_action_drafts";
            CREATE TRIGGER "trg_assistant_action_drafts_owner_user_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "owner_user_id" ON "assistant_action_drafts"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'users', 'owner_user_id', 'false'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_patient_id_parent_tenant" ON "assistant_action_drafts";
            CREATE TRIGGER "trg_assistant_action_drafts_patient_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "patient_id" ON "assistant_action_drafts"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'patients', 'patient_id', 'true'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_care_session_id_parent_tenant" ON "assistant_action_drafts";
            CREATE TRIGGER "trg_assistant_action_drafts_care_session_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "care_session_id" ON "assistant_action_drafts"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'care_sessions', 'care_session_id', 'true'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_refs_owner" ON "assistant_action_drafts";
            CREATE TRIGGER "trg_assistant_action_drafts_refs_owner"
                BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, depends_on_draft_id ON "assistant_action_drafts"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_draft_refs();

            DROP TRIGGER IF EXISTS "trg_assistant_executions_owner_user_id_parent_tenant" ON "assistant_executions";
            CREATE TRIGGER "trg_assistant_executions_owner_user_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "owner_user_id" ON "assistant_executions"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'users', 'owner_user_id', 'false'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_executions_patient_id_parent_tenant" ON "assistant_executions";
            CREATE TRIGGER "trg_assistant_executions_patient_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "patient_id" ON "assistant_executions"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'patients', 'patient_id', 'true'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_executions_care_session_id_parent_tenant" ON "assistant_executions";
            CREATE TRIGGER "trg_assistant_executions_care_session_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "care_session_id" ON "assistant_executions"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'care_sessions', 'care_session_id', 'true'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_executions_refs_owner" ON "assistant_executions";
            CREATE TRIGGER "trg_assistant_executions_refs_owner"
                BEFORE INSERT OR UPDATE OF tenant_id, owner_user_id, conversation_id, draft_id, action_id, draft_version ON "assistant_executions"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_assistant_execution_refs();
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if is_postgres:
        if "assistant_executions" in tables:
            op.execute('DROP TRIGGER IF EXISTS "trg_assistant_executions_refs_owner" ON "assistant_executions"')
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_executions_care_session_id_parent_tenant" '
                'ON "assistant_executions"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_executions_patient_id_parent_tenant" '
                'ON "assistant_executions"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_executions_owner_user_id_parent_tenant" '
                'ON "assistant_executions"'
            )
        if "assistant_action_drafts" in tables:
            op.execute('DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_refs_owner" ON "assistant_action_drafts"')
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_care_session_id_parent_tenant" '
                'ON "assistant_action_drafts"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_patient_id_parent_tenant" '
                'ON "assistant_action_drafts"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_action_drafts_owner_user_id_parent_tenant" '
                'ON "assistant_action_drafts"'
            )
        op.execute("DROP FUNCTION IF EXISTS dentix_assert_assistant_execution_refs()")
        op.execute("DROP FUNCTION IF EXISTS dentix_assert_assistant_draft_refs()")

    if "assistant_executions" in tables:
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("assistant_executions")
        }
        for idx_name in (
            "ix_assistant_executions_tenant_group",
            "ix_assistant_executions_tenant_owner_patient",
            "ix_assistant_executions_tenant_owner_state_created",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name="assistant_executions")
        op.drop_table("assistant_executions")

    if "assistant_action_drafts" in tables:
        existing_indexes = {
            idx["name"] for idx in inspector.get_indexes("assistant_action_drafts")
        }
        for idx_name in (
            "ix_assistant_action_drafts_expiry_state",
            "ix_assistant_action_drafts_tenant_owner_group",
            "ix_assistant_action_drafts_tenant_owner_conv",
        ):
            if idx_name in existing_indexes:
                op.drop_index(idx_name, table_name="assistant_action_drafts")
        op.drop_table("assistant_action_drafts")

    if "assistant_conversations" in tables:
        existing_uqs = {
            uq.get("name")
            for uq in inspector.get_unique_constraints("assistant_conversations")
        }
        if "uq_assistant_conversations_id_tenant_owner" in existing_uqs:
            if is_postgres:
                op.drop_constraint(
                    "uq_assistant_conversations_id_tenant_owner",
                    "assistant_conversations",
                    type_="unique",
                )
            else:
                with op.batch_alter_table("assistant_conversations") as batch_op:
                    batch_op.drop_constraint(
                        "uq_assistant_conversations_id_tenant_owner",
                        type_="unique",
                    )
