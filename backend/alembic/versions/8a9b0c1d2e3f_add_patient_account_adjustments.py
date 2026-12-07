"""Add patient_account_adjustments ledger table with RLS & parent-tenant guards.

Revision ID: 8a9b0c1d2e3f
Revises: 7f8a9b0c1d2e
Create Date: 2026-12-07 22:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "8a9b0c1d2e3f"
down_revision: Union[str, Sequence[str], None] = "7f8a9b0c1d2e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_NAME = "patient_account_adjustments"
PARENT_TENANT_RELATIONS = (
    ("patient_id", "patients", False),
    ("counterparty_patient_id", "patients", True),
    ("doctor_id", "users", True),
    ("created_by_user_id", "users", True),
    ("voided_by_user_id", "users", True),
)


def _table_exists(table_name: str) -> bool:
    bind = op.get_bind()
    return sa.inspect(bind).has_table(table_name)


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if not _table_exists(TABLE_NAME):
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("patient_id", sa.Integer(), nullable=False),
            sa.Column("adjustment_type", sa.String(length=32), nullable=False),
            sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
            sa.Column("doctor_id", sa.Integer(), nullable=True),
            sa.Column("counterparty_patient_id", sa.Integer(), nullable=True),
            sa.Column("transfer_group_id", sa.String(length=36), nullable=True),
            sa.Column(
                "date",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_by_user_id", sa.Integer(), nullable=True),
            sa.Column(
                "is_voided",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            sa.Column("voided_at", sa.DateTime(), nullable=True),
            sa.Column("voided_by_user_id", sa.Integer(), nullable=True),
            sa.Column("void_reason", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
            sa.ForeignKeyConstraint(["patient_id"], ["patients.id"]),
            sa.ForeignKeyConstraint(["doctor_id"], ["users.id"]),
            sa.ForeignKeyConstraint(["counterparty_patient_id"], ["patients.id"]),
            sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
            sa.ForeignKeyConstraint(["voided_by_user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint(
                "amount > 0",
                name="ck_patient_account_adjustments_amount_positive",
            ),
            sa.CheckConstraint(
                "adjustment_type IN ('general_discount', 'refund', 'transfer_out', 'transfer_in')",
                name="ck_patient_account_adjustments_type_valid",
            ),
            sa.CheckConstraint(
                "counterparty_patient_id IS NULL OR counterparty_patient_id <> patient_id",
                name="ck_patient_account_adjustments_no_self_transfer",
            ),
            sa.CheckConstraint(
                "(adjustment_type IN ('transfer_out', 'transfer_in') "
                "AND counterparty_patient_id IS NOT NULL "
                "AND transfer_group_id IS NOT NULL AND transfer_group_id <> '') "
                "OR (adjustment_type IN ('general_discount', 'refund') "
                "AND counterparty_patient_id IS NULL AND transfer_group_id IS NULL)",
                name="ck_patient_account_adjustments_transfer_fields",
            ),
        )
        op.create_index("ix_patient_account_adjustments_id", TABLE_NAME, ["id"], unique=False)
        op.create_index("ix_patient_account_adjustments_tenant_id", TABLE_NAME, ["tenant_id"], unique=False)
        op.create_index("ix_patient_account_adjustments_patient_id", TABLE_NAME, ["patient_id"], unique=False)
        op.create_index("ix_patient_account_adjustments_adjustment_type", TABLE_NAME, ["adjustment_type"], unique=False)
        op.create_index("ix_patient_account_adjustments_doctor_id", TABLE_NAME, ["doctor_id"], unique=False)
        op.create_index(
            "ix_patient_account_adjustments_counterparty_patient_id",
            TABLE_NAME,
            ["counterparty_patient_id"],
            unique=False,
        )
        op.create_index("ix_patient_account_adjustments_transfer_group_id", TABLE_NAME, ["transfer_group_id"], unique=False)
        op.create_index("ix_patient_account_adjustments_date", TABLE_NAME, ["date"], unique=False)
        op.create_index("ix_patient_account_adjustments_created_by_user_id", TABLE_NAME, ["created_by_user_id"], unique=False)
        op.create_index("ix_patient_account_adjustments_is_voided", TABLE_NAME, ["is_voided"], unique=False)
        op.create_index(
            "ix_patient_acct_adj_tenant_patient_date",
            TABLE_NAME,
            ["tenant_id", "patient_id", "date"],
            unique=False,
        )
        op.create_index(
            "ix_patient_acct_adj_tenant_type_date",
            TABLE_NAME,
            ["tenant_id", "adjustment_type", "date"],
            unique=False,
        )
        op.create_index(
            "ix_patient_acct_adj_tenant_transfer_group",
            TABLE_NAME,
            ["tenant_id", "transfer_group_id"],
            unique=False,
        )

    if is_postgres:
        tenant_expr = "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
        op.execute(f'ALTER TABLE "{TABLE_NAME}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE_NAME}" FORCE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS "{TABLE_NAME}_tenant_policy" ON "{TABLE_NAME}"')
        op.execute(
            sa.text(
                f'''CREATE POLICY "{TABLE_NAME}_tenant_policy"
                    ON "{TABLE_NAME}"
                    FOR ALL
                    USING ({tenant_expr})
                    WITH CHECK ({tenant_expr})'''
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
            """
        )
        for col_name, parent_table, allow_null in PARENT_TENANT_RELATIONS:
            trg_name = f"trg_paa_{col_name}_parent_tenant"
            legacy_trg = f"trg_{TABLE_NAME}_{col_name}_parent_tenant"
            allow_str = "true" if allow_null else "false"
            op.execute(f'DROP TRIGGER IF EXISTS "{legacy_trg}" ON "{TABLE_NAME}"')
            op.execute(f'DROP TRIGGER IF EXISTS "{trg_name}" ON "{TABLE_NAME}"')
            op.execute(
                f'''CREATE TRIGGER "{trg_name}"
                    BEFORE INSERT OR UPDATE OF tenant_id, "{col_name}" ON "{TABLE_NAME}"
                    FOR EACH ROW EXECUTE FUNCTION dentix_assert_parent_tenant(
                        '{parent_table}', '{col_name}', '{allow_str}'
                    )'''
            )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres and _table_exists(TABLE_NAME):
        for col_name, _, _ in PARENT_TENANT_RELATIONS:
            trg_name = f"trg_paa_{col_name}_parent_tenant"
            legacy_trg = f"trg_{TABLE_NAME}_{col_name}_parent_tenant"
            op.execute(f'DROP TRIGGER IF EXISTS "{trg_name}" ON "{TABLE_NAME}"')
            op.execute(f'DROP TRIGGER IF EXISTS "{legacy_trg}" ON "{TABLE_NAME}"')
        op.execute(f'DROP POLICY IF EXISTS "{TABLE_NAME}_tenant_policy" ON "{TABLE_NAME}"')

    if _table_exists(TABLE_NAME):
        for idx_name in (
            "ix_patient_acct_adj_tenant_transfer_group",
            "ix_patient_acct_adj_tenant_type_date",
            "ix_patient_acct_adj_tenant_patient_date",
            "ix_patient_account_adjustments_is_voided",
            "ix_patient_account_adjustments_created_by_user_id",
            "ix_patient_account_adjustments_date",
            "ix_patient_account_adjustments_transfer_group_id",
            "ix_patient_account_adjustments_counterparty_patient_id",
            "ix_patient_account_adjustments_doctor_id",
            "ix_patient_account_adjustments_adjustment_type",
            "ix_patient_account_adjustments_patient_id",
            "ix_patient_account_adjustments_tenant_id",
            "ix_patient_account_adjustments_id",
        ):
            op.drop_index(idx_name, table_name=TABLE_NAME)
        op.drop_table(TABLE_NAME)
