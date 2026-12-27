"""Add optimistic version column to patients (PR-09 / M-05).

Revision ID: 20261226a003
Revises: 20261226a002
Create Date: 2026-12-26 21:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226a003"
down_revision = "20261226a002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not any(c["name"] == "version" for c in inspector.get_columns("patients")):
        op.add_column(
            "patients",
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        )


def downgrade() -> None:
    """Retain patients.version to avoid breaking optimistic concurrency checks."""
    return None
