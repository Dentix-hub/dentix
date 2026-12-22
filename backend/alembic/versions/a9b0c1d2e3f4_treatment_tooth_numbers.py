"""Add nullable tooth_numbers column on treatments for combined multi-tooth procedures.

Revision ID: a9b0c1d2e3f4
Revises: f8a9b0c1d2e3
"""
from alembic import op
import sqlalchemy as sa

revision: str = "a9b0c1d2e3f4"
down_revision: str = "f8a9b0c1d2e3"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "treatments" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("treatments")}
        if "tooth_numbers" not in cols:
            op.add_column("treatments", sa.Column("tooth_numbers", sa.String(128), nullable=True))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "treatments" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("treatments")}
        if "tooth_numbers" in cols:
            op.drop_column("treatments", "tooth_numbers")
