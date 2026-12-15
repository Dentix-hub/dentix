"""Isolate material_categories per tenant with FORCE RLS and data cleanup.

Revision ID: 9f1a2b3c4d5e
Revises: 8a9b0c1d2e3f
Create Date: 2026-12-15 00:00:00.000000

Material categories were previously a single global catalog (operators could
not create per-clinic categories without leaking them to every tenant). This
migration makes ownership explicit while keeping the 28 seeded catalogue rows
available to every clinic as global rows (tenant_id IS NULL).

Non-canonical rows are assigned to their single referencing tenant, cloned for
every referencing tenant when shared, or removed when orphaned. Materials and
procedure material weights are repointed accordingly before the old global
unique constraint on name_en is replaced by two partial unique indexes.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9f1a2b3c4d5e"
down_revision: Union[str, Sequence[str], None] = "8a9b0c1d2e3f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_NAME = "material_categories"
TENANT_TABLES = (TABLE_NAME,)

# Must stay aligned with backend/scripts/seed_material_categories.py.
CANONICAL_MATERIAL_CATEGORIES = (
    "Composite Resin",
    "Dental Adhesive/Bonding",
    "Acid Etchant",
    "Amalgam",
    "Temporary Filling Material",
    "Glass Ionomer Cement",
    "Anesthetic Cartridge",
    "Anesthetic Needle",
    "Gutta Percha Points",
    "Endodontic Files",
    "Root Canal Sealer",
    "Sodium Hypochlorite",
    "EDTA Solution",
    "Paper Points",
    "Suture Material",
    "Surgical Gauze",
    "Hemostatic Agent",
    "Impression Material (Alginate)",
    "Impression Material (Silicone)",
    "Temporary Cement",
    "Permanent Cement",
    "Polishing Paste",
    "Polishing Cup/Brush",
    "Fluoride Varnish",
    "Rubber Dam",
    "Cotton Rolls",
    "Fiber Post",
    "Core Buildup Material",
)

GLOBAL_INDEX = "uq_material_categories_global_name_en"
TENANT_INDEX = "uq_material_categories_tenant_name_en"
TENANT_COLUMN_INDEX = "ix_material_categories_tenant_id"


def _inspector(bind):
    return sa.inspect(bind)


def _table_columns(bind, table_name: str) -> set[str]:
    inspector = _inspector(bind)
    if table_name not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def _drop_old_name_unique(bind) -> None:
    dialect = bind.dialect.name
    if dialect == "postgresql":
        constraints = _inspector(bind).get_unique_constraints(TABLE_NAME)
        for constraint in constraints:
            if constraint.get("column_names") == ["name_en"] and constraint.get("name"):
                op.execute(
                    sa.text(
                        f'ALTER TABLE "{TABLE_NAME}" DROP CONSTRAINT IF EXISTS '
                        f'"{constraint["name"]}"'
                    )
                )
        # Historical installs may have the SQLAlchemy default constraint name
        # reflected differently; drop it explicitly as a safety net.
        op.execute(
            f'ALTER TABLE "{TABLE_NAME}" DROP CONSTRAINT IF EXISTS '
            f'"{TABLE_NAME}_name_en_key"'
        )
        op.execute(f'DROP INDEX IF EXISTS "ix_{TABLE_NAME}_name_en"')
    else:
        # SQLite test fixtures exercise partial schemas; production uses
        # PostgreSQL. Handle a named unique constraint when reflection finds
        # one, otherwise leave SQLite metadata-created schemas untouched.
        constraints = _inspector(bind).get_unique_constraints(TABLE_NAME)
        for constraint in constraints:
            if constraint.get("column_names") == ["name_en"] and constraint.get("name"):
                with op.batch_alter_table(TABLE_NAME) as batch_op:
                    batch_op.drop_constraint(constraint["name"], type_="unique")


def _reference_tables(bind):
    material_columns = _table_columns(bind, "materials")
    weight_columns = _table_columns(bind, "procedure_material_weights")
    return {
        "materials": {"category_id", "tenant_id"}.issubset(material_columns),
        "procedure_material_weights": {"category_id", "tenant_id"}.issubset(weight_columns),
    }


def _fetch_categories(bind, metadata_table):
    rows = bind.execute(
        sa.select(
            metadata_table.c.id,
            metadata_table.c.name_en,
            metadata_table.c.name_ar,
            metadata_table.c.default_type,
            metadata_table.c.default_unit,
            metadata_table.c.tenant_id,
        ).order_by(metadata_table.c.id.asc())
    ).mappings().all()
    return [dict(row) for row in rows]


def _repoint_refs(bind, tables, old_id: int, new_id: int, tenant_id=None) -> None:
    for table_name, exists in tables.items():
        if not exists:
            continue
        params = {"old": old_id, "new": new_id}
        tenant_clause = ""
        if tenant_id is not None:
            tenant_clause = " AND tenant_id = :tenant_id"
            params["tenant_id"] = tenant_id
        bind.execute(
            sa.text(
                f"UPDATE {table_name} SET category_id = :new "
                f"WHERE category_id = :old{tenant_clause}"
            ),
            params,
        )


def _detach_null_tenant_refs(bind, tables, category_id: int) -> None:
    for table_name, exists in tables.items():
        if not exists:
            continue
        bind.execute(
            sa.text(
                f"UPDATE {table_name} SET category_id = NULL "
                "WHERE category_id = :category_id AND tenant_id IS NULL"
            ),
            {"category_id": category_id},
        )


def _referencing_tenants(bind, tables, category_id: int) -> set[int]:
    tenants: set[int] = set()
    for table_name, exists in tables.items():
        if not exists:
            continue
        rows = bind.execute(
            sa.text(
                f"SELECT DISTINCT tenant_id FROM {table_name} "
                "WHERE category_id = :category_id AND tenant_id IS NOT NULL"
            ),
            {"category_id": category_id},
        ).scalars().all()
        tenants.update(int(value) for value in rows)
    return tenants


def _cleanup_categories(bind) -> None:
    metadata = sa.MetaData()
    metadata_table = sa.Table(TABLE_NAME, metadata, autoload_with=bind)
    tables = _reference_tables(bind)
    canonical_by_lower = {name.lower(): name for name in CANONICAL_MATERIAL_CATEGORIES}

    categories = _fetch_categories(bind, metadata_table)
    by_id = {row["id"]: row for row in categories}

    # Group canonical rows case-insensitively. Keep one canonical global row,
    # repoint every reference, and remove duplicate variants that would break
    # the new case-insensitive partial unique indexes.
    canonical_groups: dict[str, list[dict]] = {}
    for row in categories:
        key = str(row["name_en"]).strip().lower()
        if key in canonical_by_lower:
            canonical_groups.setdefault(key, []).append(row)

    for key, rows in canonical_groups.items():
        canonical_name = canonical_by_lower[key]
        rows.sort(key=lambda row: (row["name_en"] != canonical_name, row["tenant_id"] is not None, row["id"]))
        kept = rows[0]
        for duplicate in rows[1:]:
            _repoint_refs(bind, tables, duplicate["id"], kept["id"])
            bind.execute(
                sa.delete(metadata_table).where(metadata_table.c.id == duplicate["id"])
            )
            by_id.pop(duplicate["id"], None)
        bind.execute(
            sa.update(metadata_table)
            .where(metadata_table.c.id == kept["id"])
            .values(tenant_id=None, name_en=canonical_name)
        )
        kept["tenant_id"] = None
        kept["name_en"] = canonical_name

    # Process non-canonical rows (excluding canonical ones already handled).
    remaining = [
        row
        for row in by_id.values()
        if str(row["name_en"]).strip().lower() not in canonical_by_lower
    ]
    for row in sorted(remaining, key=lambda item: item["id"]):
        category_id = row["id"]
        tenants = _referencing_tenants(bind, tables, category_id)
        if not tenants:
            # Nothing tenant-owned depends on this row. Detach any global
            # tenant-less weight reference before deleting it.
            _detach_null_tenant_refs(bind, tables, category_id)
            bind.execute(
                sa.delete(metadata_table).where(metadata_table.c.id == category_id)
            )
        elif len(tenants) == 1:
            tenant_id = next(iter(tenants))
            bind.execute(
                sa.update(metadata_table)
                .where(metadata_table.c.id == category_id)
                .values(tenant_id=tenant_id)
            )
            row["tenant_id"] = tenant_id
        else:
            for tenant_id in sorted(tenants):
                result = bind.execute(
                    metadata_table.insert().values(
                        tenant_id=tenant_id,
                        name_en=row["name_en"],
                        name_ar=row["name_ar"],
                        default_type=row["default_type"],
                        default_unit=row["default_unit"],
                    )
                )
                clone_id = result.inserted_primary_key[0]
                _repoint_refs(bind, tables, category_id, clone_id, tenant_id=tenant_id)
            _detach_null_tenant_refs(bind, tables, category_id)
            bind.execute(
                sa.delete(metadata_table).where(metadata_table.c.id == category_id)
            )

    # Merge any remaining rows sharing the same (tenant_id, lower(name_en)).
    # Tenant-owned duplicates can only collide with each other; global rows
    # were canonicalized above.
    categories = _fetch_categories(bind, metadata_table)
    duplicate_groups: dict[tuple[object, str], list[int]] = {}
    for row in categories:
        if row["tenant_id"] is None:
            continue
        key = (row["tenant_id"], str(row["name_en"]).strip().lower())
        duplicate_groups.setdefault(key, []).append(row["id"])
    for ids in duplicate_groups.values():
        ids.sort()
        kept_id = ids[0]
        for duplicate_id in ids[1:]:
            _repoint_refs(bind, tables, duplicate_id, kept_id)
            bind.execute(
                sa.delete(metadata_table).where(metadata_table.c.id == duplicate_id)
            )


def _merge_categories_for_downgrade(bind) -> None:
    """Collapse cross-tenant duplicate names before restoring UNIQUE(name_en)."""
    metadata = sa.MetaData()
    metadata_table = sa.Table(TABLE_NAME, metadata, autoload_with=bind)
    tables = _reference_tables(bind)
    categories = _fetch_categories(bind, metadata_table)
    groups: dict[str, list[dict]] = {}
    for row in categories:
        groups.setdefault(str(row["name_en"]).strip().lower(), []).append(row)
    for rows in groups.values():
        if len(rows) < 2:
            continue
        # Prefer an existing global row, then the lowest id.
        rows.sort(key=lambda row: (row["tenant_id"] is not None, row["id"]))
        kept = rows[0]
        for duplicate in rows[1:]:
            _repoint_refs(bind, tables, duplicate["id"], kept["id"])
            bind.execute(
                sa.delete(metadata_table).where(metadata_table.c.id == duplicate["id"])
            )


def _create_partial_unique_indexes(bind) -> None:
    # SQLAlchemy metadata tests create the model-declared indexes before
    # running migrations; drop any pre-existing definitions so this step stays
    # idempotent across fresh baselines and upgraded legacy schemas.
    op.execute(f'DROP INDEX IF EXISTS "{TENANT_INDEX}"')
    op.execute(f'DROP INDEX IF EXISTS "{GLOBAL_INDEX}"')
    op.execute(
        sa.text(
            f'CREATE UNIQUE INDEX "{GLOBAL_INDEX}" ON "{TABLE_NAME}" '
            "(lower(name_en)) WHERE tenant_id IS NULL"
        )
    )
    op.execute(
        sa.text(
            f'CREATE UNIQUE INDEX "{TENANT_INDEX}" ON "{TABLE_NAME}" '
            "(tenant_id, lower(name_en)) WHERE tenant_id IS NOT NULL"
        )
    )


def _drop_partial_unique_indexes() -> None:
    op.execute(f'DROP INDEX IF EXISTS "{TENANT_INDEX}"')
    op.execute(f'DROP INDEX IF EXISTS "{GLOBAL_INDEX}"')


def _install_material_category_policies(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    tenant_expr = (
        "tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer"
    )
    global_read_expr = (
        "(tenant_id IS NULL) OR "
        "(tenant_id = NULLIF(current_setting('rls.tenant_id', true), '')::integer)"
    )
    op.execute(f'ALTER TABLE "{TABLE_NAME}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{TABLE_NAME}" FORCE ROW LEVEL SECURITY')
    for policy_name in (
        "material_categories_select_policy",
        "material_categories_insert_policy",
        "material_categories_update_policy",
        "material_categories_delete_policy",
        "material_categories_tenant_policy",
    ):
        op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{TABLE_NAME}"')
    op.execute(
        f'''CREATE POLICY "material_categories_select_policy" ON "{TABLE_NAME}"
            FOR SELECT USING ({global_read_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "material_categories_insert_policy" ON "{TABLE_NAME}"
            FOR INSERT WITH CHECK ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "material_categories_update_policy" ON "{TABLE_NAME}"
            FOR UPDATE USING ({tenant_expr}) WITH CHECK ({tenant_expr})'''
    )
    op.execute(
        f'''CREATE POLICY "material_categories_delete_policy" ON "{TABLE_NAME}"
            FOR DELETE USING ({tenant_expr})'''
    )


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE_NAME not in _inspector(bind).get_table_names():
        # Partial SQLite migration fixtures intentionally omit historical
        # business tables. Real schemas always include material_categories.
        return

    columns = _table_columns(bind, TABLE_NAME)
    if "tenant_id" not in columns:
        if bind.dialect.name == "postgresql":
            op.add_column(
                TABLE_NAME,
                sa.Column(
                    "tenant_id",
                    sa.Integer(),
                    sa.ForeignKey("tenants.id"),
                    nullable=True,
                ),
            )
        else:
            # SQLite batch mode requires a named FK constraint to rebuild the
            # table; production PostgreSQL keeps SQLAlchemy's default naming.
            tenant_column = sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey(
                    "tenants.id",
                    name="fk_material_categories_tenant_id_tenants",
                ),
                nullable=True,
            )
            with op.batch_alter_table(TABLE_NAME) as batch_op:
                batch_op.add_column(tenant_column)
    if not any(
        index.get("name") == TENANT_COLUMN_INDEX
        for index in _inspector(bind).get_indexes(TABLE_NAME)
    ):
        op.create_index(TENANT_COLUMN_INDEX, TABLE_NAME, ["tenant_id"], unique=False)

    _drop_old_name_unique(bind)
    _cleanup_categories(bind)
    _create_partial_unique_indexes(bind)
    _install_material_category_policies(bind)

    if bind.dialect.name == "postgresql":
        has_write_gate = (
            bind.execute(
                sa.text("SELECT to_regprocedure('dentix_clinic_write_gate()')")
            ).scalar()
            is not None
        )
        if has_write_gate:
            op.execute(f'DROP TRIGGER IF EXISTS clinic_write_gate ON "{TABLE_NAME}"')
            op.execute(
                f'''CREATE TRIGGER clinic_write_gate
                    BEFORE INSERT OR UPDATE OR DELETE ON "{TABLE_NAME}"
                    FOR EACH ROW EXECUTE FUNCTION dentix_clinic_write_gate()'''
            )


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE_NAME not in _inspector(bind).get_table_names():
        return

    if bind.dialect.name == "postgresql":
        op.execute(f'DROP TRIGGER IF EXISTS clinic_write_gate ON "{TABLE_NAME}"')
        for policy_name in (
            "material_categories_select_policy",
            "material_categories_insert_policy",
            "material_categories_update_policy",
            "material_categories_delete_policy",
            "material_categories_tenant_policy",
        ):
            op.execute(f'DROP POLICY IF EXISTS "{policy_name}" ON "{TABLE_NAME}"')
        op.execute(f'ALTER TABLE "{TABLE_NAME}" NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE_NAME}" DISABLE ROW LEVEL SECURITY')

    _drop_partial_unique_indexes()

    columns = _table_columns(bind, TABLE_NAME)
    if "tenant_id" in columns:
        _merge_categories_for_downgrade(bind)

    if bind.dialect.name == "postgresql":
        for foreign_key in _inspector(bind).get_foreign_keys(TABLE_NAME):
            if foreign_key.get("constrained_columns") == ["tenant_id"] and foreign_key.get("name"):
                op.execute(
                    f'ALTER TABLE "{TABLE_NAME}" DROP CONSTRAINT IF EXISTS '
                    f'"{foreign_key["name"]}"'
                )
    if any(
        index.get("name") == TENANT_COLUMN_INDEX
        for index in _inspector(bind).get_indexes(TABLE_NAME)
    ):
        op.drop_index(TENANT_COLUMN_INDEX, table_name=TABLE_NAME)
    if "tenant_id" in columns:
        if bind.dialect.name == "postgresql":
            op.drop_column(TABLE_NAME, "tenant_id")
        else:
            # SQLite cannot drop a column referenced by an inline FK without
            # rebuilding the table; batch mode reconstructs it safely.
            with op.batch_alter_table(TABLE_NAME) as batch_op:
                batch_op.drop_column("tenant_id")

    # Restore the legacy global uniqueness contract.
    if bind.dialect.name == "postgresql":
        op.create_unique_constraint(
            f"{TABLE_NAME}_name_en_key", TABLE_NAME, ["name_en"]
        )
    else:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            batch_op.create_unique_constraint(
                f"{TABLE_NAME}_name_en_key", ["name_en"]
            )
