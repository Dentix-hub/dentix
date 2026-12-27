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
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "lab_orders" not in existing_tables:
        return
    cols = {c["name"] for c in inspector.get_columns("lab_orders")}
    checks = {c.get("name") for c in inspector.get_check_constraints("lab_orders")}

    if "supplier_credit_amount" not in cols:
        op.add_column(
            "lab_orders",
            sa.Column(
                "supplier_credit_amount",
                sa.Numeric(14, 2),
                nullable=False,
                server_default=sa.text("0.00"),
            ),
        )
    if "cancellation_settlement_policy" not in cols:
        op.add_column(
            "lab_orders",
            sa.Column("cancellation_settlement_policy", sa.String(length=32), nullable=True),
        )
    if "ck_lab_orders_supplier_credit_nonnegative" not in checks:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("lab_orders") as batch_op:
                batch_op.create_check_constraint(
                    "ck_lab_orders_supplier_credit_nonnegative",
                    "supplier_credit_amount >= 0",
                )
        else:
            op.create_check_constraint(
                "ck_lab_orders_supplier_credit_nonnegative",
                "lab_orders",
                "supplier_credit_amount >= 0",
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "lab_orders" not in set(inspector.get_table_names()):
        return
    checks = {c.get("name") for c in inspector.get_check_constraints("lab_orders")}
    cols = {c["name"] for c in inspector.get_columns("lab_orders")}
    if "ck_lab_orders_supplier_credit_nonnegative" in checks:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("lab_orders") as batch_op:
                batch_op.drop_constraint(
                    "ck_lab_orders_supplier_credit_nonnegative",
                    type_="check",
                )
        else:
            op.drop_constraint(
                "ck_lab_orders_supplier_credit_nonnegative",
                "lab_orders",
                type_="check",
            )
    if "cancellation_settlement_policy" in cols:
        op.drop_column("lab_orders", "cancellation_settlement_policy")
    if "supplier_credit_amount" in cols:
        op.drop_column("lab_orders", "supplier_credit_amount")
