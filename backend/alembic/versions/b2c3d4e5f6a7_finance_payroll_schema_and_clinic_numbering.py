"""finance payroll adjustments, non-destructive reversal and clinic numbering

Revision ID: b2c3d4e5f6a7
Revises: 9f1a2b3c4d5e
Create Date: 2026-12-15 00:00:00.000000

Adds payment methods and per-tenant sequential receipt numbers, per-tenant
sequential clinic file numbers (including soft-deleted patients), and salary
adjustment/reversal fields. Both PostgreSQL and SQLite are supported.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "9f1a2b3c4d5e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PAYMENTS_RECEIPT_UNIQUE = "uq_payments_tenant_receipt_number"
PATIENTS_CLINIC_UNIQUE = "uq_patients_tenant_clinic_file_number"

SALARY_COLUMNS = (
    ("allowances", sa.Numeric(14, 2), False, "0"),
    ("bonuses", sa.Numeric(14, 2), False, "0"),
    ("deductions", sa.Numeric(14, 2), False, "0"),
    ("overtime", sa.Numeric(14, 2), False, "0"),
    ("net_amount", sa.Numeric(14, 2), False, "0"),
    ("is_reversed", sa.Boolean(), False, sa.false()),
    ("reversed_at", sa.DateTime(), True, None),
    ("reversal_reason", sa.Text(), True, None),
)


def _has_table(bind, table_name: str) -> bool:
    return sa.inspect(bind).has_table(table_name)


def _table_columns(bind, table_name: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def _unique_constraint_names(bind, table_name: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return set()
    return {
        constraint["name"]
        for constraint in inspector.get_unique_constraints(table_name)
        if constraint.get("name")
    }


def _has_unique_on(bind, table_name: str, columns: list[str]) -> bool:
    """Match by column set too: SQLite reflects UNIQUE as autoindex names."""
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return False
    return any(
        constraint.get("column_names") == columns
        for constraint in inspector.get_unique_constraints(table_name)
    )


def _backfill_per_tenant_sequence(bind, table_name: str, column_name: str) -> None:
    """Assign 1..N per tenant ordered by id, deterministically on both dialects."""
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                f"""
                UPDATE {table_name} AS target
                SET {column_name} = ranked.row_number
                FROM (
                    SELECT
                        id,
                        ROW_NUMBER() OVER (
                            PARTITION BY tenant_id ORDER BY id
                        ) AS row_number
                    FROM {table_name}
                    WHERE tenant_id IS NOT NULL
                      AND {column_name} IS NULL
                ) AS ranked
                WHERE target.id = ranked.id
                """
            )
        )
        return

    # SQLite (and any dialect without a guaranteed window-function support
    # path in old deployments): iterate in tenant/id order and update the
    # sequence one row at a time inside the migration transaction.
    rows = bind.execute(
        sa.text(
            f"""
            SELECT id, tenant_id
            FROM {table_name}
            WHERE tenant_id IS NOT NULL
              AND {column_name} IS NULL
            ORDER BY tenant_id, id
            """
        )
    ).fetchall()
    next_by_tenant: dict[int, int] = {}
    for row_id, tenant_id in rows:
        next_value = next_by_tenant.get(tenant_id, 0) + 1
        next_by_tenant[tenant_id] = next_value
        bind.execute(
            sa.text(
                f"UPDATE {table_name} SET {column_name} = :value WHERE id = :row_id"
            ),
            {"value": next_value, "row_id": row_id},
        )


def _add_payment_columns() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "payments"):
        # Minimal SQLite migration fixtures intentionally omit historical
        # business tables. Real schemas always include payments.
        return
    columns = _table_columns(bind, "payments")
    with op.batch_alter_table("payments") as batch_op:
        if "payment_method" not in columns:
            batch_op.add_column(
                sa.Column(
                    "payment_method",
                    sa.String(32),
                    nullable=False,
                    server_default="cash",
                )
            )
        if "receipt_number" not in columns:
            batch_op.add_column(
                sa.Column("receipt_number", sa.Integer(), nullable=True)
            )

    columns = _table_columns(bind, "payments")
    if {"tenant_id", "receipt_number"}.issubset(columns):
        _backfill_per_tenant_sequence(bind, "payments", "receipt_number")
        if not _has_unique_on(
            bind, "payments", ["tenant_id", "receipt_number"]
        ):
            with op.batch_alter_table("payments") as batch_op:
                batch_op.create_unique_constraint(
                    PAYMENTS_RECEIPT_UNIQUE,
                    ["tenant_id", "receipt_number"],
                )


def _add_patient_columns() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "patients"):
        return
    columns = _table_columns(bind, "patients")
    with op.batch_alter_table("patients") as batch_op:
        if "clinic_file_number" not in columns:
            batch_op.add_column(
                sa.Column("clinic_file_number", sa.Integer(), nullable=True)
            )

    columns = _table_columns(bind, "patients")
    if {"tenant_id", "clinic_file_number"}.issubset(columns):
        # Soft-deleted patients keep their clinic file number, so the backfill
        # deliberately does not filter on is_deleted.
        _backfill_per_tenant_sequence(bind, "patients", "clinic_file_number")
        if not _has_unique_on(
            bind, "patients", ["tenant_id", "clinic_file_number"]
        ):
            with op.batch_alter_table("patients") as batch_op:
                batch_op.create_unique_constraint(
                    PATIENTS_CLINIC_UNIQUE,
                    ["tenant_id", "clinic_file_number"],
                )


def _add_salary_columns() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "salary_payments"):
        return
    columns = _table_columns(bind, "salary_payments")
    with op.batch_alter_table("salary_payments") as batch_op:
        for name, column_type, nullable, server_default in SALARY_COLUMNS:
            if name in columns:
                continue
            batch_op.add_column(
                sa.Column(
                    name,
                    column_type,
                    nullable=nullable,
                    server_default=server_default,
                )
            )

    columns = _table_columns(bind, "salary_payments")
    if {"amount", "net_amount"}.issubset(columns):
        op.execute(
            sa.text(
                "UPDATE salary_payments SET net_amount = COALESCE(amount, 0)"
            )
        )


def upgrade() -> None:
    _add_payment_columns()
    _add_patient_columns()
    _add_salary_columns()


def _named_unique_for_columns(bind, table_name: str, columns: list[str]):
    """Return a reflected unique constraint name, preferring this migration's."""
    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return None
    matches = [
        constraint
        for constraint in inspector.get_unique_constraints(table_name)
        if constraint.get("column_names") == columns and constraint.get("name")
    ]
    for constraint in matches:
        if constraint["name"] in (PAYMENTS_RECEIPT_UNIQUE, PATIENTS_CLINIC_UNIQUE):
            return constraint["name"]
    return matches[0]["name"] if matches else None


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "salary_payments"):
        salary_columns = _table_columns(bind, "salary_payments")
        salary_to_drop = [
            name
            for name, _column_type, _nullable, _server_default in reversed(SALARY_COLUMNS)
            if name in salary_columns
        ]
        if salary_to_drop:
            with op.batch_alter_table("salary_payments") as batch_op:
                for name in salary_to_drop:
                    batch_op.drop_column(name)

    if _has_table(bind, "patients"):
        patient_columns = _table_columns(bind, "patients")
        patient_unique = _named_unique_for_columns(
            bind, "patients", ["tenant_id", "clinic_file_number"]
        )
        if patient_unique or "clinic_file_number" in patient_columns:
            with op.batch_alter_table("patients") as batch_op:
                # SQLite reflects UNIQUE as an autoindex; dropping the column
                # in batch mode removes it, so only name-drop on real names.
                if patient_unique and bind.dialect.name == "postgresql":
                    batch_op.drop_constraint(patient_unique, type_="unique")
                if "clinic_file_number" in patient_columns:
                    batch_op.drop_column("clinic_file_number")

    if _has_table(bind, "payments"):
        payment_columns = _table_columns(bind, "payments")
        payment_unique = _named_unique_for_columns(
            bind, "payments", ["tenant_id", "receipt_number"]
        )
        if (
            payment_unique
            or "receipt_number" in payment_columns
            or "payment_method" in payment_columns
        ):
            with op.batch_alter_table("payments") as batch_op:
                if payment_unique and bind.dialect.name == "postgresql":
                    batch_op.drop_constraint(payment_unique, type_="unique")
                if "receipt_number" in payment_columns:
                    batch_op.drop_column("receipt_number")
                if "payment_method" in payment_columns:
                    batch_op.drop_column("payment_method")
