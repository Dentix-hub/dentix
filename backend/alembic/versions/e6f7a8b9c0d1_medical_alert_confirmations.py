"""Add medical_alert_confirmations table (append-only FORCE RLS) and medical_alert_confirm flag.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e6f7a8b9c0d1"
down_revision: Union[str, Sequence[str], None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_NAME = "medical_alert_confirmations"
FLAG_KEY = "medical_alert_confirm"
FLAG_DESC = (
    "Enables Phase 1B medical alert safety rules, confirmation modal, and audit trail (requires dentist review before enabling)"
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
    # Append-only for the application role: SELECT and INSERT policies only.
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_select_policy" ON "{TABLE_NAME}"
            FOR SELECT USING ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_insert_policy" ON "{TABLE_NAME}"
            FOR INSERT WITH CHECK ({tenant_expr})'''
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
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("alert_key", sa.String(length=64), nullable=False),
            sa.Column("procedure_ref", sa.String(length=128), nullable=False),
            sa.Column(
                "confirmed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.CheckConstraint(
                "alert_key IN ('blood_thinners_surgical', 'pregnancy_radiograph', 'pregnancy_restricted_drug', 'drug_allergy')",
                name="ck_mac_alert_key",
            ),
        )
        op.create_index("ix_medical_alert_confirmations_id", TABLE_NAME, ["id"])
        op.create_index("ix_medical_alert_confirmations_tenant_id", TABLE_NAME, ["tenant_id"])
        op.create_index("ix_medical_alert_confirmations_patient_id", TABLE_NAME, ["patient_id"])
        op.create_index("ix_medical_alert_confirmations_user_id", TABLE_NAME, ["user_id"])
        op.create_index(
            "ix_mac_tenant_patient_confirmed",
            TABLE_NAME,
            ["tenant_id", "patient_id", "confirmed_at"],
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
            "ix_mac_tenant_patient_confirmed",
            "ix_medical_alert_confirmations_user_id",
            "ix_medical_alert_confirmations_patient_id",
            "ix_medical_alert_confirmations_tenant_id",
            "ix_medical_alert_confirmations_id",
        ):
            if index_name in existing_indexes:
                op.drop_index(index_name, table_name=TABLE_NAME)
        op.drop_table(TABLE_NAME)
