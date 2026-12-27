"""Add financial_intents, restore_epoch, and payment/allocation void columns (PR-08 / M-03, M-04).

Revision ID: 20261226a002
Revises: 20261226a001
Create Date: 2026-12-26 21:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a002"
down_revision = "20261226a001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    def _has_col(table: str, col: str) -> bool:
        if not inspector.has_table(table):
            return True
        return any(c["name"] == col for c in inspector.get_columns(table))

    def _has_idx(table: str, idx: str) -> bool:
        if not inspector.has_table(table):
            return True
        return any(i["name"] == idx for i in inspector.get_indexes(table))

    if not _has_col("tenants", "restore_epoch"):
        op.add_column(
            "tenants",
            sa.Column("restore_epoch", sa.Integer(), nullable=False, server_default="0"),
        )

    if not _has_col("payments", "is_voided"):
        op.add_column(
            "payments",
            sa.Column("is_voided", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )
    if not _has_col("payments", "voided_at"):
        op.add_column("payments", sa.Column("voided_at", sa.DateTime(), nullable=True))
    if not _has_col("payments", "voided_by_user_id"):
        op.add_column(
            "payments",
            sa.Column("voided_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        )
    if not _has_col("payments", "void_reason"):
        op.add_column("payments", sa.Column("void_reason", sa.Text(), nullable=True))
    if not _has_idx("payments", "ix_payments_is_voided"):
        op.create_index("ix_payments_is_voided", "payments", ["is_voided"], unique=False)

    if not _has_col("installment_payment_allocations", "is_voided"):
        op.add_column(
            "installment_payment_allocations",
            sa.Column("is_voided", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )
    if not _has_col("installment_payment_allocations", "voided_at"):
        op.add_column(
            "installment_payment_allocations",
            sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        )
    if not _has_col("installment_payment_allocations", "void_reason"):
        op.add_column(
            "installment_payment_allocations",
            sa.Column("void_reason", sa.Text(), nullable=True),
        )
    if not _has_idx("installment_payment_allocations", "ix_installment_payment_allocations_is_voided"):
        op.create_index(
            "ix_installment_payment_allocations_is_voided",
            "installment_payment_allocations",
            ["is_voided"],
            unique=False,
        )

    if not inspector.has_table("financial_intents"):
        op.create_table(
            "financial_intents",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("operation", sa.String(length=64), nullable=False),
            sa.Column("target_id", sa.String(length=64), nullable=False),
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("payload_hash", sa.String(length=64), nullable=False),
            sa.Column(
                "status",
                sa.String(length=24),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
            sa.Column("result_ref", sa.JSON(), nullable=True),
            sa.Column("restore_epoch", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint(
                "tenant_id",
                "actor_id",
                "operation",
                "target_id",
                "idempotency_key",
                name="uq_financial_intents_scope_key",
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'completed', 'failed')",
                name="ck_financial_intents_status_valid",
            ),
        )
        op.create_index("ix_financial_intents_id", "financial_intents", ["id"], unique=False)
        op.create_index(
            "ix_financial_intents_tenant_id",
            "financial_intents",
            ["tenant_id"],
            unique=False,
        )
        op.create_index(
            "ix_financial_intents_actor_id",
            "financial_intents",
            ["actor_id"],
            unique=False,
        )
        op.create_index(
            "ix_financial_intents_tenant_epoch_status",
            "financial_intents",
            ["tenant_id", "restore_epoch", "status"],
            unique=False,
        )

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE financial_intents ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE financial_intents FORCE ROW LEVEL SECURITY")
        op.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = 'financial_intents'
                      AND policyname = 'financial_intents_tenant_policy'
                ) THEN
                    CREATE POLICY financial_intents_tenant_policy
                    ON financial_intents
                    FOR ALL
                    USING (tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer)
                    WITH CHECK (tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer);
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    """Retain void/audit columns and financial_intents table on rollback (M-03 / M-04)."""
    return None
