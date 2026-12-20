"""Add lab_orders.revision_count, state_transitions_audit (append-only RLS), and lab FSM flags.

Revision ID: c4d5e6f7a8b9
Revises: b2c3d4e5f6a7
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4d5e6f7a8b9"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

AUDIT_TABLE = "state_transitions_audit"
AUDIT_ID_INDEX = "ix_state_transitions_audit_id"
AUDIT_TENANT_INDEX = "ix_state_transitions_audit_tenant_id"
AUDIT_ENTITY_INDEX = "ix_state_transitions_audit_tenant_entity_created"

LAB_FSM_FLAG_ROWS = (
    (
        "lab_fsm_audit",
        "Enables lab order state-transition auditing (warn_only mode unless enforce is also enabled)",
    ),
    (
        "lab_fsm_enforce",
        "Enforces valid lab order state transitions (implies auditing; rejects illegal transitions with HTTP 422)",
    ),
    (
        "lab_late_badge",
        "Shows an informational badge on upcoming 24-hour appointments for patients with lab work still pending or in progress",
    ),
)


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _table_columns(bind, table_name: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def _install_audit_rls(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    op.execute(f'ALTER TABLE "{AUDIT_TABLE}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{AUDIT_TABLE}" FORCE ROW LEVEL SECURITY')
    for policy_name in (
        "state_transitions_audit_select_policy",
        "state_transitions_audit_insert_policy",
        "state_transitions_audit_update_policy",
        "state_transitions_audit_delete_policy",
        "state_transitions_audit_tenant_policy",
    ):
        op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{AUDIT_TABLE}"')
    # Append-only for the application role: SELECT and INSERT policies only.
    op.execute(
        f'''CREATE POLICY "state_transitions_audit_select_policy" ON "{AUDIT_TABLE}"
            FOR SELECT USING ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "state_transitions_audit_insert_policy" ON "{AUDIT_TABLE}"
            FOR INSERT WITH CHECK ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if "lab_orders" in tables and "revision_count" not in _table_columns(bind, "lab_orders"):
        op.add_column(
            "lab_orders",
            sa.Column(
                "revision_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        )

    if AUDIT_TABLE not in tables:
        op.create_table(
            AUDIT_TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("entity_type", sa.String(length=50), nullable=False),
            sa.Column("entity_id", sa.Integer(), nullable=False),
            sa.Column("from_state", sa.String(length=32), nullable=True),
            sa.Column("to_state", sa.String(length=32), nullable=False),
            sa.Column("triggered_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("source", sa.String(length=32), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column(
                "metadata",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index(AUDIT_ID_INDEX, AUDIT_TABLE, ["id"])
        op.create_index(AUDIT_TENANT_INDEX, AUDIT_TABLE, ["tenant_id"])
        op.create_index(
            AUDIT_ENTITY_INDEX,
            AUDIT_TABLE,
            ["tenant_id", "entity_type", "entity_id", "created_at"],
        )

    if AUDIT_TABLE in _table_names(bind):
        _install_audit_rls(bind)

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
        for key, description in LAB_FSM_FLAG_ROWS:
            exists = bind.execute(
                sa.select(feature_flags.c.id).where(feature_flags.c.key == key)
            ).first()
            if not exists:
                op.bulk_insert(
                    feature_flags,
                    [
                        {
                            "key": key,
                            "description": description,
                            "is_global_enabled": False,
                            "rollout_percentage": 0,
                        }
                    ],
                )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)
    keys = [key for key, _ in LAB_FSM_FLAG_ROWS]

    if "tenant_features" in tables:
        tenant_features = sa.table(
            "tenant_features",
            sa.column("feature_key", sa.String),
        )
        bind.execute(
            sa.delete(tenant_features).where(tenant_features.c.feature_key.in_(keys))
        )

    if "feature_flags" in tables:
        feature_flags = sa.table(
            "feature_flags",
            sa.column("key", sa.String),
        )
        bind.execute(
            sa.delete(feature_flags).where(feature_flags.c.key.in_(keys))
        )

    if AUDIT_TABLE in tables:
        if bind.dialect.name == "postgresql":
            for policy_name in (
                "state_transitions_audit_select_policy",
                "state_transitions_audit_insert_policy",
                "state_transitions_audit_update_policy",
                "state_transitions_audit_delete_policy",
                "state_transitions_audit_tenant_policy",
            ):
                op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{AUDIT_TABLE}"')
            op.execute(f'ALTER TABLE "{AUDIT_TABLE}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{AUDIT_TABLE}" DISABLE ROW LEVEL SECURITY')

        existing_indexes = {
            index["name"] for index in sa.inspect(bind).get_indexes(AUDIT_TABLE)
        }
        for index_name in (AUDIT_ENTITY_INDEX, AUDIT_TENANT_INDEX, AUDIT_ID_INDEX):
            if index_name in existing_indexes:
                op.drop_index(index_name, table_name=AUDIT_TABLE)
        op.drop_table(AUDIT_TABLE)

    if "lab_orders" in tables and "revision_count" in _table_columns(bind, "lab_orders"):
        if bind.dialect.name == "postgresql":
            op.drop_column("lab_orders", "revision_count")
        else:
            with op.batch_alter_table("lab_orders") as batch_op:
                batch_op.drop_column("revision_count")
