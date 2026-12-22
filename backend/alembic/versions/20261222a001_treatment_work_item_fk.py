"""Add nullable explicit work_item_id FK on treatments referencing clinical_work_items.

Revision ID: 20261222a001
Revises: a9b0c1d2e3f4
"""

from alembic import op
import sqlalchemy as sa

revision: str = "20261222a001"
down_revision: str = "a9b0c1d2e3f4"
branch_labels = None
depends_on = None

FK_NAME = "fk_treatments_work_item_id"
INDEX_NAME = "ix_treatments_tenant_work_item"


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "treatments" not in existing_tables:
        return

    cols = {c["name"] for c in inspector.get_columns("treatments")}
    if "work_item_id" not in cols:
        op.add_column("treatments", sa.Column("work_item_id", sa.Integer(), nullable=True))

    existing_fks = {fk.get("name") for fk in inspector.get_foreign_keys("treatments")}
    existing_fk_cols = {
        tuple(fk.get("constrained_columns") or ())
        for fk in inspector.get_foreign_keys("treatments")
    }
    if (
        "clinical_work_items" in existing_tables
        and FK_NAME not in existing_fks
        and ("work_item_id",) not in existing_fk_cols
    ):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("treatments", reflect_kwargs={"resolve_fks": False}) as batch_op:
                batch_op.create_foreign_key(
                    FK_NAME,
                    "clinical_work_items",
                    ["work_item_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
        else:
            op.create_foreign_key(
                FK_NAME,
                "treatments",
                "clinical_work_items",
                ["work_item_id"],
                ["id"],
                ondelete="SET NULL",
            )

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("treatments")}
    if INDEX_NAME not in existing_indexes:
        op.create_index(INDEX_NAME, "treatments", ["tenant_id", "work_item_id"])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "treatments" not in existing_tables:
        return

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("treatments")}
    if INDEX_NAME in existing_indexes:
        op.drop_index(INDEX_NAME, table_name="treatments")

    work_item_fk_names = [
        fk["name"]
        for fk in inspector.get_foreign_keys("treatments")
        if fk.get("name")
        and (
            fk.get("name") == FK_NAME
            or tuple(fk.get("constrained_columns") or ()) == ("work_item_id",)
        )
    ]
    cols = {c["name"] for c in inspector.get_columns("treatments")}
    if bind.dialect.name == "sqlite":
        if work_item_fk_names or "work_item_id" in cols:
            with op.batch_alter_table("treatments", reflect_kwargs={"resolve_fks": False}) as batch_op:
                for fk_name in work_item_fk_names:
                    batch_op.drop_constraint(fk_name, type_="foreignkey")
                if "work_item_id" in cols:
                    batch_op.drop_column("work_item_id")
    else:
        for fk_name in work_item_fk_names:
            op.drop_constraint(fk_name, "treatments", type_="foreignkey")
        if "work_item_id" in cols:
            op.drop_column("treatments", "work_item_id")
