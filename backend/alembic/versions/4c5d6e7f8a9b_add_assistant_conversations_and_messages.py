"""add assistant conversations and messages tables with owner isolation

Revision ID: 4c5d6e7f8a9b
Revises: 3b4c5d6e7f8a
Create Date: 2026-11-13

T011 / Slice A03:
- assistant_conversations: tenant- and owner-isolated durable conversation headers
- assistant_messages: encrypted-ready conversation messages bound via composite FK
- PostgreSQL FORCE RLS tenant + restrictive owner policies and child-tenant triggers
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4c5d6e7f8a9b"
down_revision: Union[str, Sequence[str], None] = "3b4c5d6e7f8a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "assistant_conversations" not in tables:
        op.create_table(
            "assistant_conversations",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=True),
            sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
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
                "id",
                "tenant_id",
                name="uq_assistant_conversations_id_tenant",
            ),
            sa.CheckConstraint(
                "kind IN ('general', 'patient')",
                name="ck_assistant_conversations_kind",
            ),
            sa.CheckConstraint(
                "((kind = 'general' AND patient_id IS NULL) OR (kind = 'patient' AND patient_id IS NOT NULL))",
                name="ck_assistant_conversations_kind_patient",
            ),
            sa.CheckConstraint(
                "expires_at > created_at",
                name="ck_assistant_conversations_expiry_after_created",
            ),
            sa.CheckConstraint(
                "deleted_at IS NULL OR deleted_at >= created_at",
                name="ck_assistant_conversations_deleted_after_created",
            ),
            sa.CheckConstraint(
                "version >= 1",
                name="ck_assistant_conversations_version_pos",
            ),
        )
        op.create_index(
            "ix_assistant_conversations_tenant_owner_active",
            "assistant_conversations",
            ["tenant_id", "owner_user_id", "deleted_at", "last_message_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_conversations_tenant_owner_patient",
            "assistant_conversations",
            ["tenant_id", "owner_user_id", "patient_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_conversations_expiry_cleanup",
            "assistant_conversations",
            ["expires_at", "deleted_at"],
            unique=False,
        )

    if "assistant_messages" not in tables:
        op.create_table(
            "assistant_messages",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column("conversation_id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("author", sa.String(length=32), nullable=False),
            sa.Column("encrypted_content", sa.Text(), nullable=False),
            sa.Column("encryption_key_id", sa.String(length=64), nullable=True),
            sa.Column("source_refs", sa.JSON(), nullable=True),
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
            sa.ForeignKeyConstraint(
                ["conversation_id", "tenant_id"],
                ["assistant_conversations.id", "assistant_conversations.tenant_id"],
                name="fk_assistant_messages_conversation_tenant",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "author IN ('user', 'assistant', 'tool')",
                name="ck_assistant_messages_author",
            ),
            sa.CheckConstraint(
                "encrypted_content <> ''",
                name="ck_assistant_messages_content_nonempty",
            ),
        )
        op.create_index(
            "ix_assistant_messages_tenant_conversation_created",
            "assistant_messages",
            ["tenant_id", "conversation_id", "created_at"],
            unique=False,
        )

    if is_postgres:
        tenant_expr = "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
        conv_owner_expr = "owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
        msg_owner_expr = (
            "EXISTS ("
            "SELECT 1 FROM assistant_conversations c "
            "WHERE c.id = assistant_messages.conversation_id "
            "AND c.tenant_id = assistant_messages.tenant_id "
            "AND c.owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
            ")"
        )

        # assistant_conversations RLS (tenant permissive + owner restrictive)
        op.execute('ALTER TABLE "assistant_conversations" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "assistant_conversations" FORCE ROW LEVEL SECURITY')
        op.execute('DROP POLICY IF EXISTS "assistant_conversations_tenant_policy" ON "assistant_conversations"')
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_conversations_tenant_policy"
                    ON "assistant_conversations"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
            )
        )
        op.execute('DROP POLICY IF EXISTS "assistant_conversations_owner_policy" ON "assistant_conversations"')
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_conversations_owner_policy"
                    ON "assistant_conversations"
                    AS RESTRICTIVE
                    FOR ALL
                    USING ({conv_owner_expr})
                    WITH CHECK ({conv_owner_expr})'''
            )
        )

        # assistant_messages RLS (tenant permissive + owner restrictive via parent conversation)
        op.execute('ALTER TABLE "assistant_messages" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "assistant_messages" FORCE ROW LEVEL SECURITY')
        op.execute('DROP POLICY IF EXISTS "assistant_messages_tenant_policy" ON "assistant_messages"')
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_messages_tenant_policy"
                    ON "assistant_messages"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
            )
        )
        op.execute('DROP POLICY IF EXISTS "assistant_messages_owner_policy" ON "assistant_messages"')
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_messages_owner_policy"
                    ON "assistant_messages"
                    AS RESTRICTIVE
                    FOR ALL
                    USING ({msg_owner_expr})
                    WITH CHECK ({msg_owner_expr})'''
            )
        )

        # Parent-tenant consistency triggers for owner_user_id and optional patient_id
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
            END $do$;

            DROP TRIGGER IF EXISTS "trg_assistant_conversations_owner_user_id_parent_tenant" ON "assistant_conversations";
            CREATE TRIGGER "trg_assistant_conversations_owner_user_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "owner_user_id" ON "assistant_conversations"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'users', 'owner_user_id', 'false'
                );

            DROP TRIGGER IF EXISTS "trg_assistant_conversations_patient_id_parent_tenant" ON "assistant_conversations";
            CREATE TRIGGER "trg_assistant_conversations_patient_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "patient_id" ON "assistant_conversations"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'patients', 'patient_id', 'true'
                );
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if is_postgres:
        if "assistant_conversations" in tables:
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_conversations_patient_id_parent_tenant" ON "assistant_conversations"'
            )
            op.execute(
                'DROP TRIGGER IF EXISTS "trg_assistant_conversations_owner_user_id_parent_tenant" ON "assistant_conversations"'
            )
        if "assistant_messages" in tables:
            op.execute('DROP POLICY IF EXISTS "assistant_messages_owner_policy" ON "assistant_messages"')
            op.execute('DROP POLICY IF EXISTS "assistant_messages_tenant_policy" ON "assistant_messages"')
            op.execute('ALTER TABLE "assistant_messages" NO FORCE ROW LEVEL SECURITY')
            op.execute('ALTER TABLE "assistant_messages" DISABLE ROW LEVEL SECURITY')
        if "assistant_conversations" in tables:
            op.execute('DROP POLICY IF EXISTS "assistant_conversations_owner_policy" ON "assistant_conversations"')
            op.execute('DROP POLICY IF EXISTS "assistant_conversations_tenant_policy" ON "assistant_conversations"')
            op.execute('ALTER TABLE "assistant_conversations" NO FORCE ROW LEVEL SECURITY')
            op.execute('ALTER TABLE "assistant_conversations" DISABLE ROW LEVEL SECURITY')

    if "assistant_messages" in tables:
        op.drop_table("assistant_messages")

    if "assistant_conversations" in tables:
        op.drop_table("assistant_conversations")
