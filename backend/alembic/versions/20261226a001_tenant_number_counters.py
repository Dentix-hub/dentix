"""Add tenant_number_counters high-water floor table (PR-05 / M-01).

Revision ID: 20261226a001
Revises: 20261222b002
Create Date: 2026-12-26 20:40:00.000000

Downgrade intentionally retains ``tenant_number_counters`` and its high-water
``last_issued`` values so a rollback never causes patient file numbers or
payment receipt numbers to regress or reuse deleted identifiers (T-014).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a001"
down_revision = "20261222b002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    table_existed = inspector.has_table("tenant_number_counters")

    if not table_existed:
        op.create_table(
            "tenant_number_counters",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("last_issued", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("tenant_id", "kind", name="uq_tenant_number_counters_tenant_kind"),
            sa.CheckConstraint(
                "kind IN ('patient_file', 'payment_receipt')",
                name="ck_tenant_number_counters_kind",
            ),
            sa.CheckConstraint(
                "last_issued >= 0",
                name="ck_tenant_number_counters_nonnegative",
            ),
        )
        op.create_index(
            "ix_tenant_number_counters_id",
            "tenant_number_counters",
            ["id"],
            unique=False,
        )
        op.create_index(
            "ix_tenant_number_counters_tenant_id",
            "tenant_number_counters",
            ["tenant_id"],
            unique=False,
        )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE tenant_number_counters ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE tenant_number_counters FORCE ROW LEVEL SECURITY")
        op.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = 'tenant_number_counters'
                      AND policyname = 'tenant_number_counters_tenant_policy'
                ) THEN
                    CREATE POLICY tenant_number_counters_tenant_policy
                    ON tenant_number_counters
                    FOR ALL
                    USING (tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer)
                    WITH CHECK (tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer);
                END IF;
            END $$;
            """
        )
        # Seed high-water floors from live tables without ever regressing existing values.
        op.execute(
            """
            INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
            SELECT tenant_id, 'patient_file', COALESCE(MAX(clinic_file_number), 0), NOW()
            FROM patients
            WHERE tenant_id IS NOT NULL
            GROUP BY tenant_id
            ON CONFLICT (tenant_id, kind)
            DO UPDATE SET
                last_issued = GREATEST(tenant_number_counters.last_issued, EXCLUDED.last_issued),
                updated_at = NOW()
            """
        )
        op.execute(
            """
            INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
            SELECT tenant_id, 'payment_receipt', COALESCE(MAX(receipt_number), 0), NOW()
            FROM payments
            WHERE tenant_id IS NOT NULL
            GROUP BY tenant_id
            ON CONFLICT (tenant_id, kind)
            DO UPDATE SET
                last_issued = GREATEST(tenant_number_counters.last_issued, EXCLUDED.last_issued),
                updated_at = NOW()
            """
        )


def downgrade() -> None:
    """Retain tenant_number_counters intentionally through rollback (M-01 / T-014).

    Dropping this table on downgrade would erase high-water floors for deleted
    or archived numbers and permit number reuse. Keep both the table and rows.
    """
    return None
