"""Add payment allocations, doctor compensation policies, period locks, and commission postings (PR-17 / M-10, M-11).

Revision ID: 20261226a007
Revises: 20261226a006
Create Date: 2026-12-26 23:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a007"
down_revision = "20261226a006"
branch_labels = None
depends_on = None

_TENANT_TABLES = (
    "payment_allocations",
    "doctor_compensation_policies",
    "commission_period_locks",
    "doctor_commission_postings",
)


def _enable_tenant_rls(table_name: str) -> None:
    op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                WHERE tablename = '{table_name}'
                  AND policyname = 'tenant_isolation_{table_name}'
            ) THEN
                CREATE POLICY tenant_isolation_{table_name}
                    ON {table_name}
                    USING (
                        current_setting('app.bypass_rls', true) = 'on'
                        OR tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::integer
                    )
                    WITH CHECK (
                        current_setting('app.bypass_rls', true) = 'on'
                        OR tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::integer
                    );
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "payment_allocations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("payments.id"), nullable=False),
        sa.Column("treatment_id", sa.Integer(), sa.ForeignKey("treatments.id"), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("allocation_date", sa.Date(), nullable=False),
        sa.Column(
            "allocation_mode",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'oldest_unpaid_first'"),
        ),
        sa.Column(
            "is_reversed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("reversed_at", sa.DateTime(), nullable=True),
        sa.Column(
            "reversal_of_id",
            sa.Integer(),
            sa.ForeignKey("payment_allocations.id"),
            nullable=True,
        ),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint("amount > 0", name="ck_payment_allocations_amount_positive"),
    )
    op.create_index("ix_payment_allocations_tenant_payment", "payment_allocations", ["tenant_id", "payment_id"])
    op.create_index("ix_payment_allocations_tenant_treatment", "payment_allocations", ["tenant_id", "treatment_id"])
    op.create_index("ix_payment_allocations_tenant_date", "payment_allocations", ["tenant_id", "allocation_date"])

    op.create_table(
        "doctor_compensation_policies",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("doctor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("model", sa.String(length=48), nullable=False),
        sa.Column(
            "rate",
            sa.Numeric(7, 4),
            nullable=False,
            server_default=sa.text("0.0000"),
        ),
        sa.Column(
            "monthly_base",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("policy_ref", sa.String(length=64), nullable=False),
        sa.Column("doctor_departed_on", sa.Date(), nullable=True),
        sa.Column("post_departure_policy_ref", sa.String(length=64), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint("rate >= 0 AND rate <= 1", name="ck_doc_comp_policies_rate_bounds"),
        sa.CheckConstraint("monthly_base >= 0", name="ck_doc_comp_policies_monthly_base_nonneg"),
    )
    op.create_index(
        "ix_doc_comp_policies_tenant_doctor_from",
        "doctor_compensation_policies",
        ["tenant_id", "doctor_id", "effective_from"],
    )

    op.create_table(
        "commission_period_locks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column(
            "is_closed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "closed_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("closed_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "period_month", name="uq_commission_period_locks_tenant_month"
        ),
    )

    op.create_table(
        "doctor_commission_postings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("doctor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("treatment_id", sa.Integer(), sa.ForeignKey("treatments.id"), nullable=True),
        sa.Column(
            "payment_allocation_id",
            sa.Integer(),
            sa.ForeignKey("payment_allocations.id"),
            nullable=True,
        ),
        sa.Column(
            "policy_id",
            sa.Integer(),
            sa.ForeignKey("doctor_compensation_policies.id"),
            nullable=True,
        ),
        sa.Column("policy_ref", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=48), nullable=False),
        sa.Column("basis_date", sa.Date(), nullable=False),
        sa.Column("posting_period", sa.String(length=7), nullable=False),
        sa.Column("basis_type", sa.String(length=32), nullable=False),
        sa.Column("rate_snapshot", sa.Numeric(7, 4), nullable=False),
        sa.Column(
            "base_amount_after",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
        sa.Column("delta_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'posted'"),
        ),
        sa.Column("hold_reason", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_doc_comm_postings_tenant_doctor_period",
        "doctor_commission_postings",
        ["tenant_id", "doctor_id", "posting_period"],
    )
    op.create_index(
        "ix_doc_comm_postings_tenant_treatment",
        "doctor_commission_postings",
        ["tenant_id", "treatment_id"],
    )
    op.create_index(
        "ix_doc_comm_postings_tenant_status",
        "doctor_commission_postings",
        ["tenant_id", "status"],
    )

    if bind.dialect.name == "postgresql":
        for table in _TENANT_TABLES:
            _enable_tenant_rls(table)


def downgrade() -> None:
    for table in reversed(_TENANT_TABLES):
        op.drop_table(table)
