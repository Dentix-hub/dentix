"""Add Phase 4A installments tables (FORCE RLS) and installments feature flag.

Revision ID: e7f8a9b0c1d2
Revises: d8e9f0a1b2c3
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7f8a9b0c1d2"
down_revision: Union[str, Sequence[str], None] = "d8e9f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = (
    "installment_plans",
    "installment_items",
    "installment_payment_allocations",
)
FLAG_KEY = "installments"
FLAG_DESC = (
    "Enables Phase 4A installment schedules, payment allocations, and due/overdue reminders (no new money path)"
)


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _install_rls(bind, table_name: str) -> None:
    if bind.dialect.name != "postgresql":
        return
    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
    op.execute(f'DROP POLICY IF EXISTS "{table_name}_tenant_policy" ON "{table_name}"')
    op.execute(
        f'''CREATE POLICY "{table_name}_tenant_policy" ON "{table_name}"
            FOR ALL
            USING ({tenant_expr})
            WITH CHECK ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if "installment_plans" not in tables:
        op.create_table(
            "installment_plans",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column(
                "treatment_plan_id",
                sa.Integer(),
                sa.ForeignKey("clinical_treatment_plans.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("title", sa.String(length=200), nullable=False, server_default=sa.text("''")),
            sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=False),
            sa.Column(
                "down_payment",
                sa.Numeric(precision=14, scale=2),
                nullable=False,
                server_default=sa.text("0.00"),
            ),
            sa.Column("status", sa.String(length=24), nullable=False, server_default=sa.text("'active'")),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column(
                "created_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("total_amount > 0", name="ck_ip_total_amount_positive"),
            sa.CheckConstraint("down_payment >= 0", name="ck_ip_down_payment_nonnegative"),
            sa.CheckConstraint("down_payment <= total_amount", name="ck_ip_down_lte_total"),
            sa.CheckConstraint("status IN ('active', 'completed', 'cancelled')", name="ck_ip_status"),
        )
        op.create_index("ix_installment_plans_id", "installment_plans", ["id"])
        op.create_index("ix_installment_plans_tenant_id", "installment_plans", ["tenant_id"])
        op.create_index("ix_installment_plans_patient_id", "installment_plans", ["patient_id"])
        op.create_index("ix_installment_plans_treatment_plan_id", "installment_plans", ["treatment_plan_id"])
        op.create_index("ix_installment_plans_created_by_user_id", "installment_plans", ["created_by_user_id"])
        op.create_index("ix_ip_tenant_patient", "installment_plans", ["tenant_id", "patient_id"])
        op.create_index("ix_ip_tenant_status", "installment_plans", ["tenant_id", "status"])

    if "installment_items" not in tables:
        op.create_table(
            "installment_items",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column(
                "plan_id",
                sa.Integer(),
                sa.ForeignKey("installment_plans.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("sequence_no", sa.Integer(), nullable=False),
            sa.Column("due_date", sa.Date(), nullable=False),
            sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
            sa.Column("is_down_payment", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("notes", sa.String(length=255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("sequence_no >= 1", name="ck_ii_sequence_positive"),
            sa.CheckConstraint("amount > 0", name="ck_ii_amount_positive"),
            sa.UniqueConstraint("plan_id", "sequence_no", name="uq_ii_plan_seq"),
        )
        op.create_index("ix_installment_items_id", "installment_items", ["id"])
        op.create_index("ix_installment_items_tenant_id", "installment_items", ["tenant_id"])
        op.create_index("ix_installment_items_plan_id", "installment_items", ["plan_id"])
        op.create_index("ix_ii_tenant_due_date", "installment_items", ["tenant_id", "due_date"])

    if "installment_payment_allocations" not in tables:
        op.create_table(
            "installment_payment_allocations",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column(
                "payment_id",
                sa.Integer(),
                sa.ForeignKey("payments.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "installment_item_id",
                sa.Integer(),
                sa.ForeignKey("installment_items.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
            sa.Column(
                "created_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("amount > 0", name="ck_ipa_amount_positive"),
        )
        op.create_index("ix_installment_payment_allocations_id", "installment_payment_allocations", ["id"])
        op.create_index("ix_installment_payment_allocations_tenant_id", "installment_payment_allocations", ["tenant_id"])
        op.create_index("ix_installment_payment_allocations_payment_id", "installment_payment_allocations", ["payment_id"])
        op.create_index(
            "ix_installment_payment_allocations_installment_item_id",
            "installment_payment_allocations",
            ["installment_item_id"],
        )
        op.create_index(
            "ix_installment_payment_allocations_created_by_user_id",
            "installment_payment_allocations",
            ["created_by_user_id"],
        )
        op.create_index("ix_ipa_tenant_payment", "installment_payment_allocations", ["tenant_id", "payment_id"])
        op.create_index("ix_ipa_tenant_item", "installment_payment_allocations", ["tenant_id", "installment_item_id"])

    existing_after = _table_names(bind)
    for tbl in TABLES:
        if tbl in existing_after:
            _install_rls(bind, tbl)

    if "feature_flags" in tables:
        metadata = sa.MetaData()
        feature_flags = sa.Table(
            "feature_flags",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("key", sa.String, unique=True),
            sa.Column("description", sa.String),
            sa.Column("is_global_enabled", sa.Boolean),
            sa.Column("rollout_percentage", sa.Integer),
        )
        exists = bind.execute(
            sa.select(feature_flags.c.id).where(feature_flags.c.key == FLAG_KEY)
        ).first()
        if not exists:
            op.bulk_insert(
                feature_flags,
                [
                    {
                        "key": FLAG_KEY,
                        "description": FLAG_DESC,
                        "is_global_enabled": False,
                        "rollout_percentage": 0,
                    }
                ],
            )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if "tenant_features" in tables:
        tenant_features = sa.table("tenant_features", sa.column("feature_key", sa.String))
        bind.execute(sa.delete(tenant_features).where(tenant_features.c.feature_key == FLAG_KEY))

    if "feature_flags" in tables:
        feature_flags = sa.table("feature_flags", sa.column("key", sa.String))
        bind.execute(sa.delete(feature_flags).where(feature_flags.c.key == FLAG_KEY))

    for tbl in reversed(TABLES):
        if tbl in tables:
            if bind.dialect.name == "postgresql":
                op.execute(f'DROP POLICY IF EXISTS "{tbl}_tenant_policy" ON "{tbl}"')
                op.execute(f'ALTER TABLE "{tbl}" NO FORCE ROW LEVEL SECURITY')
                op.execute(f'ALTER TABLE "{tbl}" DISABLE ROW LEVEL SECURITY')
            op.drop_table(tbl)
