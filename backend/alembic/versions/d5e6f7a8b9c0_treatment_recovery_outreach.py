"""Add treatment_recovery_outreach table (FORCE RLS) and treatment_mining feature flag.

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "c4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_NAME = "treatment_recovery_outreach"
FLAG_KEY = "treatment_mining"
FLAG_DESC = (
    "Enables parked-revenue engine (Treatment Mining V1) recovery candidates, outreach tracking, and dashboard summary"
)


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _install_rls(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    op.execute(f'ALTER TABLE "{TABLE_NAME}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{TABLE_NAME}" FORCE ROW LEVEL SECURITY')
    for policy_name in (
        f"{TABLE_NAME}_select_policy",
        f"{TABLE_NAME}_insert_policy",
        f"{TABLE_NAME}_update_policy",
        f"{TABLE_NAME}_delete_policy",
        f"{TABLE_NAME}_tenant_policy",
    ):
        op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{TABLE_NAME}"')
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_select_policy" ON "{TABLE_NAME}"
            FOR SELECT USING ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_insert_policy" ON "{TABLE_NAME}"
            FOR INSERT WITH CHECK ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_update_policy" ON "{TABLE_NAME}"
            FOR UPDATE USING ({tenant_expr}) WITH CHECK ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_delete_policy" ON "{TABLE_NAME}"
            FOR DELETE USING ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if TABLE_NAME not in tables:
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column(
                "work_item_id",
                sa.Integer(),
                sa.ForeignKey("clinical_work_items.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "legacy_treatment_id",
                sa.Integer(),
                sa.ForeignKey("treatments.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("rule_key", sa.String(length=64), nullable=False),
            sa.Column(
                "target_key",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("''"),
            ),
            sa.Column(
                "estimated_value",
                sa.Numeric(precision=14, scale=2),
                nullable=False,
                server_default=sa.text("0.00"),
            ),
            sa.Column(
                "status",
                sa.String(length=24),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
            sa.Column("contacted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "contacted_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("booked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("converted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("converted_amount", sa.Numeric(precision=14, scale=2), nullable=True),
            sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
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
            sa.CheckConstraint(
                "rule_key IN ('rct_no_crown', 'stale_plan_item', 'started_no_next_visit', 'legacy_pending_treatment')",
                name="ck_tro_rule_key",
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'contacted', 'booked', 'converted', 'dismissed')",
                name="ck_tro_status",
            ),
            sa.CheckConstraint(
                "estimated_value >= 0",
                name="ck_tro_estimated_value_nonnegative",
            ),
            sa.CheckConstraint(
                "converted_amount IS NULL OR converted_amount >= 0",
                name="ck_tro_converted_amount_nonnegative",
            ),
        )
        op.create_index("ix_treatment_recovery_outreach_id", TABLE_NAME, ["id"])
        op.create_index("ix_treatment_recovery_outreach_tenant_id", TABLE_NAME, ["tenant_id"])
        op.create_index("ix_treatment_recovery_outreach_patient_id", TABLE_NAME, ["patient_id"])
        op.create_index("ix_treatment_recovery_outreach_work_item_id", TABLE_NAME, ["work_item_id"])
        op.create_index(
            "ix_treatment_recovery_outreach_legacy_treatment_id",
            TABLE_NAME,
            ["legacy_treatment_id"],
        )
        op.create_index(
            "ix_treatment_recovery_outreach_contacted_by_user_id",
            TABLE_NAME,
            ["contacted_by_user_id"],
        )
        op.create_index("ix_tro_tenant_status", TABLE_NAME, ["tenant_id", "status"])
        op.create_index("ix_tro_tenant_patient", TABLE_NAME, ["tenant_id", "patient_id"])
        op.create_index("ix_tro_tenant_work_item", TABLE_NAME, ["tenant_id", "work_item_id"])
        op.create_index(
            "ix_tro_tenant_rule_target",
            TABLE_NAME,
            ["tenant_id", "rule_key", "target_key"],
        )

    if TABLE_NAME in _table_names(bind):
        _install_rls(bind)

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

    if TABLE_NAME in tables:
        if bind.dialect.name == "postgresql":
            for policy_name in (
                f"{TABLE_NAME}_select_policy",
                f"{TABLE_NAME}_insert_policy",
                f"{TABLE_NAME}_update_policy",
                f"{TABLE_NAME}_delete_policy",
                f"{TABLE_NAME}_tenant_policy",
            ):
                op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{TABLE_NAME}"')
            op.execute(f'ALTER TABLE "{TABLE_NAME}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{TABLE_NAME}" DISABLE ROW LEVEL SECURITY')

        existing_indexes = {
            index["name"] for index in sa.inspect(bind).get_indexes(TABLE_NAME)
        }
        for index_name in (
            "ix_tro_tenant_rule_target",
            "ix_tro_tenant_work_item",
            "ix_tro_tenant_patient",
            "ix_tro_tenant_status",
            "ix_treatment_recovery_outreach_contacted_by_user_id",
            "ix_treatment_recovery_outreach_legacy_treatment_id",
            "ix_treatment_recovery_outreach_work_item_id",
            "ix_treatment_recovery_outreach_patient_id",
            "ix_treatment_recovery_outreach_tenant_id",
            "ix_treatment_recovery_outreach_id",
        ):
            if index_name in existing_indexes:
                op.drop_index(index_name, table_name=TABLE_NAME)
        op.drop_table(TABLE_NAME)
