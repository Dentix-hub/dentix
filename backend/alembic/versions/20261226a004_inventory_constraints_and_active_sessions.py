"""Add inventory non-negative check and unique active session index (PR-14 / M-07).

Revision ID: 20261226a004
Revises: 20261226a003
Create Date: 2026-12-26 22:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a004"
down_revision = "20261226a003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("stock_items") or not inspector.has_table("material_sessions"):
        return

    # Preflight strictly refuses to silently auto-zero corrupted rows.
    neg_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM stock_items WHERE quantity < 0")
    ).scalar() or 0
    if int(neg_count) > 0:
        raise RuntimeError(
            f"Preflight failed: found {neg_count} stock_items row(s) with negative quantity. "
            "Reconcile before applying M-07."
        )

    dup_count = bind.execute(
        sa.text(
            """
            SELECT COUNT(*) FROM (
                SELECT tenant_id, stock_item_id
                FROM material_sessions
                WHERE status = 'ACTIVE'
                GROUP BY tenant_id, stock_item_id
                HAVING COUNT(*) > 1
            ) dups
            """
        )
    ).scalar() or 0
    if int(dup_count) > 0:
        raise RuntimeError(
            f"Preflight failed: found {dup_count} stock item(s) with multiple ACTIVE sessions. "
            "Reconcile before applying M-07."
        )

    inspector = sa.inspect(bind)
    existing_checks = {c["name"] for c in inspector.get_check_constraints("stock_items")}
    if "ck_stock_items_quantity_nonnegative" not in existing_checks:
        if bind.dialect.name == "postgresql":
            op.create_check_constraint(
                "ck_stock_items_quantity_nonnegative",
                "stock_items",
                "quantity >= 0",
            )
        else:
            with op.batch_alter_table("stock_items") as batch_op:
                batch_op.create_check_constraint(
                    "ck_stock_items_quantity_nonnegative",
                    "quantity >= 0",
                )

    existing_indexes = {i["name"] for i in inspector.get_indexes("material_sessions")}
    if "uq_material_sessions_one_active_per_stock_item" not in existing_indexes:
        op.create_index(
            "uq_material_sessions_one_active_per_stock_item",
            "material_sessions",
            ["tenant_id", "stock_item_id"],
            unique=True,
            postgresql_where=sa.text("status = 'ACTIVE'"),
            sqlite_where=sa.text("status = 'ACTIVE'"),
        )


def downgrade() -> None:
    """Retain inventory safety constraints on rollback."""
    return None
