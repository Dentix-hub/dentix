"""Add supplier credit and cancellation settlement policy to lab_orders (PR-16 / M-09).

Revision ID: 20261226a006
Revises: 20261226a005
Create Date: 2026-12-26 23:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a006"
down_revision = "20261226a005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "lab_orders",
        sa.Column(
            "supplier_credit_amount",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
    )
    op.add_column(
        "lab_orders",
        sa.Column("cancellation_settlement_policy", sa.String(length=32), nullable=True),
    )
    op.create_check_constraint(
        "ck_lab_orders_supplier_credit_nonnegative",
        "lab_orders",
        "supplier_credit_amount >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_lab_orders_supplier_credit_nonnegative",
        "lab_orders",
        type_="check",
    )
    op.drop_column("lab_orders", "cancellation_settlement_policy")
    op.drop_column("lab_orders", "supplier_credit_amount")
