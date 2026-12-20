"""Add processed_events table for Phase 3 outbox idempotency (FORCE RLS).

Revision ID: d8e9f0a1b2c3
Revises: e6f7a8b9c0d1
Create Date: 2026-12-20 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d8e9f0a1b2c3"
down_revision: Union[str, Sequence[str], None] = "e6f7a8b9c0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_NAME = "processed_events"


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
    op.execute(f'DROP POLICY IF EXISTS "{TABLE_NAME}_tenant_policy" ON "{TABLE_NAME}"')
    op.execute(
        f'''CREATE POLICY "{TABLE_NAME}_tenant_policy" ON "{TABLE_NAME}"
            FOR ALL
            USING ({tenant_expr})
            WITH CHECK ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if TABLE_NAME not in tables:
        event_id_type = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=True),
            sa.Column(
                "event_id",
                event_id_type,
                sa.ForeignKey("domain_events.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("handler_name", sa.String(length=128), nullable=False),
            sa.Column("idempotency_key", sa.String(length=192), nullable=True),
            sa.Column(
                "processed_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "event_id",
                "handler_name",
                name="uq_processed_events_event_handler",
            ),
        )
        op.create_index("ix_processed_events_id", TABLE_NAME, ["id"])
        op.create_index("ix_processed_events_tenant_id", TABLE_NAME, ["tenant_id"])
        op.create_index("ix_processed_events_event_id", TABLE_NAME, ["event_id"])
        op.create_index(
            "uq_processed_events_idempotency_key",
            TABLE_NAME,
            ["idempotency_key"],
            unique=True,
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
        )

    if TABLE_NAME in _table_names(bind):
        _install_rls(bind)


def downgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if TABLE_NAME in tables:
        if bind.dialect.name == "postgresql":
            op.execute(f'DROP POLICY IF EXISTS "{TABLE_NAME}_tenant_policy" ON "{TABLE_NAME}"')
            op.execute(f'ALTER TABLE "{TABLE_NAME}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{TABLE_NAME}" DISABLE ROW LEVEL SECURITY')

        existing_indexes = {
            index["name"] for index in sa.inspect(bind).get_indexes(TABLE_NAME)
        }
        for index_name in (
            "uq_processed_events_idempotency_key",
            "ix_processed_events_event_id",
            "ix_processed_events_tenant_id",
            "ix_processed_events_id",
        ):
            if index_name in existing_indexes:
                op.drop_index(index_name, table_name=TABLE_NAME)
        op.drop_table(TABLE_NAME)
