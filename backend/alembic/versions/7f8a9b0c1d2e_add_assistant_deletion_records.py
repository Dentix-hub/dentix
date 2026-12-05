"""Add assistant_deletion_records table (T014 / Slice A03).

Revision ID: 7f8a9b0c1d2e
Revises: 6e7f8a9b0c1d
Create Date: 2026-11-14 07:10:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "7f8a9b0c1d2e"
down_revision: Union[str, Sequence[str], None] = "6e7f8a9b0c1d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(table_name: str) -> bool:
    bind = op.get_bind()
    return sa.inspect(bind).has_table(table_name)


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if not _table_exists("assistant_deletion_records"):
        op.create_table(
            "assistant_deletion_records",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=False),
            sa.Column("conversation_id", sa.String(length=36), nullable=False),
            sa.Column(
                "safe_reason",
                sa.String(length=64),
                nullable=False,
                server_default="user_deleted",
            ),
            sa.Column(
                "deleted_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column("purge_completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "tenant_id",
                "owner_user_id",
                "conversation_id",
                name="uq_assistant_deletion_records_tenant_owner_conv",
            ),
            sa.CheckConstraint(
                "conversation_id <> ''",
                name="ck_assistant_deletion_records_conv_nonempty",
            ),
            sa.CheckConstraint(
                "safe_reason IN ('user_deleted', 'retention_expired', 'admin_purge', 'backup_reapply')",
                name="ck_assistant_deletion_records_reason",
            ),
            sa.CheckConstraint(
                "expires_at IS NULL OR expires_at > deleted_at",
                name="ck_assistant_deletion_records_expiry_after_deleted",
            ),
            sa.CheckConstraint(
                "purge_completed_at IS NULL OR purge_completed_at >= deleted_at",
                name="ck_assistant_deletion_records_purge_after_deleted",
            ),
        )
        op.create_index(
            "ix_assistant_deletion_records_tenant_owner_conv",
            "assistant_deletion_records",
            ["tenant_id", "owner_user_id", "conversation_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_deletion_records_expiry",
            "assistant_deletion_records",
            ["expires_at"],
            unique=False,
        )

    if is_postgres:
        tenant_expr = (
            "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
        )
        owner_expr = (
            "owner_user_id = NULLIF(current_setting('rls.user_id', true), '')::integer"
        )
        op.execute('ALTER TABLE "assistant_deletion_records" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "assistant_deletion_records" FORCE ROW LEVEL SECURITY')
        op.execute(
            'DROP POLICY IF EXISTS "assistant_deletion_records_tenant_policy" '
            'ON "assistant_deletion_records"'
        )
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_deletion_records_tenant_policy"
                    ON "assistant_deletion_records"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
            )
        )
        op.execute(
            'DROP POLICY IF EXISTS "assistant_deletion_records_owner_policy" '
            'ON "assistant_deletion_records"'
        )
        op.execute(
            sa.text(
                f'''CREATE POLICY "assistant_deletion_records_owner_policy"
                    ON "assistant_deletion_records"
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
            END $do$;

            DROP TRIGGER IF EXISTS "trg_assistant_deletion_records_owner_user_id_parent_tenant" ON "assistant_deletion_records";
            CREATE TRIGGER "trg_assistant_deletion_records_owner_user_id_parent_tenant"
                BEFORE INSERT OR UPDATE OF tenant_id, "owner_user_id" ON "assistant_deletion_records"
                FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                    'users', 'owner_user_id', 'false'
                );
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres and _table_exists("assistant_deletion_records"):
        op.execute(
            'DROP TRIGGER IF EXISTS "trg_assistant_deletion_records_owner_user_id_parent_tenant" '
            'ON "assistant_deletion_records"'
        )
        op.execute(
            'DROP POLICY IF EXISTS "assistant_deletion_records_owner_policy" '
            'ON "assistant_deletion_records"'
        )
        op.execute(
            'DROP POLICY IF EXISTS "assistant_deletion_records_tenant_policy" '
            'ON "assistant_deletion_records"'
        )

    if _table_exists("assistant_deletion_records"):
        op.drop_index(
            "ix_assistant_deletion_records_expiry",
            table_name="assistant_deletion_records",
        )
        op.drop_index(
            "ix_assistant_deletion_records_tenant_owner_conv",
            table_name="assistant_deletion_records",
        )
        op.drop_table("assistant_deletion_records")
