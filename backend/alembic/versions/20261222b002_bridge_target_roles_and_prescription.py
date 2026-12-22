"""Add bridge target_role on clinical targets, treatments.target_roles, and lab_orders.tooth_prescription.

Revision ID: 20261222b002
Revises: 20261222a001
"""

from alembic import op
import sqlalchemy as sa

revision: str = "20261222b002"
down_revision: str = "20261222a001"
branch_labels = None
depends_on = None

ROLE_CHECK_SQL = "target_role IS NULL OR target_role IN ('abutment', 'pontic', 'retainer')"


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for table_name, ck_name in (
        ("clinical_work_item_targets", "ck_cwit_target_role"),
        ("clinical_event_targets", "ck_cet_target_role"),
    ):
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        cks = {ck.get("name") for ck in inspector.get_check_constraints(table_name)}
        if "target_role" not in cols:
            op.add_column(table_name, sa.Column("target_role", sa.String(24), nullable=True))
        if ck_name not in cks:
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table(table_name, reflect_kwargs={"resolve_fks": False}) as batch_op:
                    batch_op.create_check_constraint(ck_name, ROLE_CHECK_SQL)
            else:
                op.create_check_constraint(ck_name, table_name, ROLE_CHECK_SQL)

    if "treatments" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("treatments")}
        if "target_roles" not in cols:
            op.add_column("treatments", sa.Column("target_roles", sa.JSON(), nullable=True))

    if "lab_orders" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("lab_orders")}
        if "tooth_prescription" not in cols:
            op.add_column("lab_orders", sa.Column("tooth_prescription", sa.Text(), nullable=True))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "lab_orders" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("lab_orders")}
        if "tooth_prescription" in cols:
            op.drop_column("lab_orders", "tooth_prescription")

    if "treatments" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("treatments")}
        if "target_roles" in cols:
            op.drop_column("treatments", "target_roles")

    for table_name, ck_name in (
        ("clinical_event_targets", "ck_cet_target_role"),
        ("clinical_work_item_targets", "ck_cwit_target_role"),
    ):
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(table_name)}
        cks = {ck.get("name") for ck in inspector.get_check_constraints(table_name)}
        if bind.dialect.name == "sqlite":
            if ck_name in cks or "target_role" in cols:
                with op.batch_alter_table(table_name, reflect_kwargs={"resolve_fks": False}) as batch_op:
                    if ck_name in cks:
                        batch_op.drop_constraint(ck_name, type_="check")
                    if "target_role" in cols:
                        batch_op.drop_column("target_role")
        else:
            if ck_name in cks:
                op.drop_constraint(ck_name, table_name, type_="check")
            if "target_role" in cols:
                op.drop_column(table_name, "target_role")
