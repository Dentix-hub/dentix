"""Add Phase 4B treatment_plan_share_links and append-only share_access_audit (FORCE RLS).

Revision ID: f8a9b0c1d2e3
Revises: e7f8a9b0c1d2
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f8a9b0c1d2e3"
down_revision: Union[str, Sequence[str], None] = "e7f8a9b0c1d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FLAG_KEY = "plan_share_links"
FLAG_DESC = (
    "Enables Phase 4B shareable read-only treatment-plan links with HMAC IP audit and preliminary approval (requires privacy review before wide rollout)"
)


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _install_rls(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    op.execute('ALTER TABLE "treatment_plan_share_links" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "treatment_plan_share_links" FORCE ROW LEVEL SECURITY')
    op.execute('DROP POLICY IF EXISTS "treatment_plan_share_links_tenant_policy" ON "treatment_plan_share_links"')
    op.execute(
        f'''CREATE POLICY "treatment_plan_share_links_tenant_policy" ON "treatment_plan_share_links"
            FOR ALL
            USING ({tenant_expr})
            WITH CHECK ({tenant_expr})'''
    )

    # Append-only audit log: SELECT and INSERT policies only.
    op.execute('ALTER TABLE "share_access_audit" ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE "share_access_audit" FORCE ROW LEVEL SECURITY')
    for policy_name in (
        "share_access_audit_select_policy",
        "share_access_audit_insert_policy",
        "share_access_audit_update_policy",
        "share_access_audit_delete_policy",
        "share_access_audit_tenant_policy",
    ):
        op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "share_access_audit"')
    op.execute(
        f'''CREATE POLICY "share_access_audit_select_policy" ON "share_access_audit"
            FOR SELECT USING ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "share_access_audit_insert_policy" ON "share_access_audit"
            FOR INSERT WITH CHECK ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if "treatment_plan_share_links" not in tables:
        op.create_table(
            "treatment_plan_share_links",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
            sa.Column(
                "plan_id",
                sa.Integer(),
                sa.ForeignKey("clinical_treatment_plans.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("require_phone_last4", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("failed_gate_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("approved_ip_hash", sa.String(length=64), nullable=True),
            sa.Column("approved_snapshot_hash", sa.String(length=64), nullable=True),
            sa.Column(
                "created_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint("failed_gate_attempts >= 0", name="ck_tpsl_failed_gate_nonnegative"),
        )
        op.create_index("ix_treatment_plan_share_links_id", "treatment_plan_share_links", ["id"])
        op.create_index("ix_treatment_plan_share_links_tenant_id", "treatment_plan_share_links", ["tenant_id"])
        op.create_index("ix_treatment_plan_share_links_patient_id", "treatment_plan_share_links", ["patient_id"])
        op.create_index("ix_treatment_plan_share_links_plan_id", "treatment_plan_share_links", ["plan_id"])
        op.create_index("ix_treatment_plan_share_links_token_hash", "treatment_plan_share_links", ["token_hash"], unique=True)
        op.create_index("ix_treatment_plan_share_links_created_by_user_id", "treatment_plan_share_links", ["created_by_user_id"])
        op.create_index("ix_tpsl_tenant_plan", "treatment_plan_share_links", ["tenant_id", "plan_id"])

    if "share_access_audit" not in tables:
        op.create_table(
            "share_access_audit",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column(
                "share_link_id",
                sa.Integer(),
                sa.ForeignKey("treatment_plan_share_links.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_type", sa.String(length=32), nullable=False),
            sa.Column("ip_hmac", sa.String(length=64), nullable=False),
            sa.Column("snapshot_hash", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint(
                "event_type IN ('open', 'gate_failed', 'gate_locked', 'approved', 'revoked')",
                name="ck_saa_event_type",
            ),
        )
        op.create_index("ix_share_access_audit_id", "share_access_audit", ["id"])
        op.create_index("ix_share_access_audit_tenant_id", "share_access_audit", ["tenant_id"])
        op.create_index("ix_share_access_audit_share_link_id", "share_access_audit", ["share_link_id"])
        op.create_index(
            "ix_saa_tenant_link_created",
            "share_access_audit",
            ["tenant_id", "share_link_id", "created_at"],
        )

    after_tables = _table_names(bind)
    if "treatment_plan_share_links" in after_tables and "share_access_audit" in after_tables:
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

    if "share_access_audit" in tables:
        if bind.dialect.name == "postgresql":
            for policy_name in (
                "share_access_audit_select_policy",
                "share_access_audit_insert_policy",
                "share_access_audit_update_policy",
                "share_access_audit_delete_policy",
                "share_access_audit_tenant_policy",
            ):
                op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "share_access_audit"')
            op.execute('ALTER TABLE "share_access_audit" NO FORCE ROW LEVEL SECURITY')
            op.execute('ALTER TABLE "share_access_audit" DISABLE ROW LEVEL SECURITY')
        op.drop_table("share_access_audit")

    if "treatment_plan_share_links" in tables:
        if bind.dialect.name == "postgresql":
            op.execute('DROP POLICY IF EXISTS "treatment_plan_share_links_tenant_policy" ON "treatment_plan_share_links"')
            op.execute('ALTER TABLE "treatment_plan_share_links" NO FORCE ROW LEVEL SECURITY')
            op.execute('ALTER TABLE "treatment_plan_share_links" DISABLE ROW LEVEL SECURITY')
        op.drop_table("treatment_plan_share_links")
