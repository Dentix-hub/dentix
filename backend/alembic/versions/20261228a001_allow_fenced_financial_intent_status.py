"""Allow 'fenced' status in financial_intents.ck_financial_intents_status_valid (R-006).

Revision ID: 20261228a001
Revises: 20261226a007
Create Date: 2026-12-28 01:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261228a001"
down_revision = "20261226a007"
branch_labels = None
depends_on = None

_CONSTRAINT_NAME = "ck_financial_intents_status_valid"
_UPGRADE_CHECK_EXPR = "status IN ('pending', 'completed', 'failed', 'fenced')"
_DOWNGRADE_CHECK_EXPR = "status IN ('pending', 'completed', 'failed')"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("financial_intents"):
        raise RuntimeError("financial_intents table missing; cannot alter status constraint.")

    if bind.dialect.name == "postgresql":
        # Transactional atomic DDL: preserves all rows, FKs, unique constraints,
        # indexes, ENABLE/FORCE ROW LEVEL SECURITY, and policies, and validates
        # all existing rows against the updated CHECK constraint (convalidated = TRUE).
        op.execute(
            f"""
            ALTER TABLE financial_intents
                DROP CONSTRAINT IF EXISTS {_CONSTRAINT_NAME},
                ADD CONSTRAINT {_CONSTRAINT_NAME}
                CHECK ({_UPGRADE_CHECK_EXPR})
            """
        )
        return

    with op.batch_alter_table("financial_intents") as batch_op:
        batch_op.drop_constraint(_CONSTRAINT_NAME, type_="check")
        batch_op.create_check_constraint(_CONSTRAINT_NAME, _UPGRADE_CHECK_EXPR)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("financial_intents"):
        raise RuntimeError("financial_intents table missing; cannot alter status constraint.")

    if bind.dialect.name == "postgresql":
        # Acquire ACCESS EXCLUSIVE lock before checking rows and swapping the
        # constraint so concurrent writers cannot insert 'fenced' rows in a race
        # window between check and DDL.
        op.execute("LOCK TABLE financial_intents IN ACCESS EXCLUSIVE MODE")
        # Explicit diagnostic guard when rows are visible (e.g. BYPASSRLS owner).
        # Even under FORCE ROW LEVEL SECURITY with a NOBYPASSRLS table owner where
        # this SELECT sees 0 rows, PostgreSQL validates ADD CONSTRAINT CHECK across
        # the full physical heap and atomically rolls back the entire transaction
        # (preserving constraint, revision, and every 'fenced' row) if any exist.
        op.execute(
            """
            DO $$
            DECLARE
                fenced_count bigint;
            BEGIN
                SELECT COUNT(*) INTO fenced_count
                FROM financial_intents
                WHERE status = 'fenced';
                IF fenced_count > 0 THEN
                    RAISE EXCEPTION
                        'Cannot downgrade financial_intents: % fenced row(s) exist; refusing to delete, remap, or convert them.',
                        fenced_count
                        USING ERRCODE = 'check_violation';
                END IF;
            END $$;
            """
        )
        op.execute(
            f"""
            ALTER TABLE financial_intents
                DROP CONSTRAINT IF EXISTS {_CONSTRAINT_NAME},
                ADD CONSTRAINT {_CONSTRAINT_NAME}
                CHECK ({_DOWNGRADE_CHECK_EXPR})
            """
        )
        return

    fenced_count = int(
        bind.execute(
            sa.text("SELECT COUNT(*) FROM financial_intents WHERE status = 'fenced'")
        ).scalar_one()
    )
    if fenced_count > 0:
        raise RuntimeError(
            f"Cannot downgrade financial_intents: {fenced_count} fenced row(s) exist; "
            "refusing to delete, remap, or convert them."
        )
    with op.batch_alter_table("financial_intents") as batch_op:
        batch_op.drop_constraint(_CONSTRAINT_NAME, type_="check")
        batch_op.create_check_constraint(_CONSTRAINT_NAME, _DOWNGRADE_CHECK_EXPR)
