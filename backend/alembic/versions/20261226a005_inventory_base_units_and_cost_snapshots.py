"""Upgrade inventory quantities to Numeric(14,4) and add unit cost snapshots (PR-15 / M-08).

Revision ID: 20261226a005
Revises: 20261226a004
Create Date: 2026-12-26 22:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a005"
down_revision = "20261226a004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("stock_movements") or not inspector.has_table("material_sessions"):
        return

    if bind.dialect.name == "postgresql":
        op.alter_column(
            "stock_items",
            "quantity",
            existing_type=sa.Float(),
            type_=sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
            postgresql_using="COALESCE(quantity, 0)::numeric(14,4)",
        )
        op.alter_column(
            "stock_movements",
            "change_amount",
            existing_type=sa.Float(),
            type_=sa.Numeric(14, 4),
            nullable=False,
            postgresql_using="change_amount::numeric(14,4)",
        )
        op.alter_column(
            "material_sessions",
            "remaining_est",
            existing_type=sa.Float(),
            type_=sa.Numeric(14, 4),
            nullable=True,
            server_default="1",
            postgresql_using="remaining_est::numeric(14,4)",
        )
        op.alter_column(
            "material_sessions",
            "total_amount_consumed",
            existing_type=sa.Float(),
            type_=sa.Numeric(14, 4),
            nullable=True,
            postgresql_using="total_amount_consumed::numeric(14,4)",
        )

    inspector = sa.inspect(bind)
    sm_cols = {c["name"] for c in inspector.get_columns("stock_movements")}
    ms_cols = {c["name"] for c in inspector.get_columns("material_sessions")}

    if "unit_cost_snapshot" not in sm_cols:
        op.add_column(
            "stock_movements",
            sa.Column("unit_cost_snapshot", sa.Numeric(18, 6), nullable=True),
        )
    if "is_legacy_unknown_ratio" not in sm_cols:
        op.add_column(
            "stock_movements",
            sa.Column(
                "is_legacy_unknown_ratio",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )
    if "notes" not in sm_cols:
        op.add_column(
            "stock_movements",
            sa.Column("notes", sa.Text(), nullable=True),
        )
    if "opened_quantity" not in ms_cols:
        op.add_column(
            "material_sessions",
            sa.Column("opened_quantity", sa.Numeric(14, 4), nullable=True),
        )
    if "waste_quantity" not in ms_cols:
        op.add_column(
            "material_sessions",
            sa.Column(
                "waste_quantity",
                sa.Numeric(14, 4),
                nullable=False,
                server_default="0",
            ),
        )

    if bind.dialect.name == "postgresql":
        # Explicitly tag legacy PURCHASE movements recorded in package counts instead of base units.
        op.execute(
            """
            UPDATE stock_movements sm
            SET is_legacy_unknown_ratio = TRUE
            FROM stock_items si
            JOIN batches b ON b.id = si.batch_id
            JOIN materials m ON m.id = b.material_id
            WHERE sm.stock_item_id = si.id
              AND sm.reason = 'PURCHASE'
              AND COALESCE(m.packaging_ratio, 1.0) > 1.0
              AND sm.change_amount = 1
            """
        )


def downgrade() -> None:
    """Retain exact decimal inventory ledger and snapshot columns on rollback."""
    return None
