"""Report-only scanner flagging destructive Alembic migration operations lacking `# LOCAL-SAFE:`."""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path
import re
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from alembic.config import Config  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402

_RAW_DESTRUCTIVE_SQL_RE = re.compile(
    r"(?is)\b(?:DROP\s+(?:TABLE|COLUMN)|ALTER\s+TABLE\s+\S+\s+RENAME)\b"
)


@dataclass(frozen=True)
class MigrationSafetyFinding:
    revision: str
    filename: str
    lineno: int
    operation: str
    detail: str


def _kwarg_dict(call: ast.Call) -> dict[str, ast.AST]:
    return {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}


def scan_migration_file(file_path: Path, revision: str = "") -> list[MigrationSafetyFinding]:
    """Inspect a single Alembic migration file for unannotated destructive operations."""
    source = file_path.read_text(encoding="utf-8")
    if "# LOCAL-SAFE:" in source:
        return []

    tree = ast.parse(source, filename=str(file_path))
    findings: list[MigrationSafetyFinding] = []

    # Only inspect upgrade() when defined, otherwise entire module
    targets: list[ast.AST] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "upgrade":
            targets.append(node)
    if not targets:
        targets = [tree]

    for root in targets:
        for node in ast.walk(root):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "op"):
                continue

            op_name = func.attr
            kwargs = _kwarg_dict(node)
            if op_name in {"drop_column", "drop_table", "rename_table"}:
                findings.append(
                    MigrationSafetyFinding(
                        revision=revision,
                        filename=file_path.name,
                        lineno=node.lineno,
                        operation=f"op.{op_name}",
                        detail=f"Destructive/breaking schema operation `op.{op_name}` requires `# LOCAL-SAFE: <reason>`.",
                    )
                )
            elif op_name == "alter_column":
                if "new_column_name" in kwargs:
                    findings.append(
                        MigrationSafetyFinding(
                            revision=revision,
                            filename=file_path.name,
                            lineno=node.lineno,
                            operation="op.alter_column(rename)",
                            detail="Column rename breaks backward/forward compatibility; mark `# LOCAL-SAFE: <reason>` if safe.",
                        )
                    )
                if "type_" in kwargs:
                    findings.append(
                        MigrationSafetyFinding(
                            revision=revision,
                            filename=file_path.name,
                            lineno=node.lineno,
                            operation="op.alter_column(type_)",
                            detail="Column type change can fail or truncate data; mark `# LOCAL-SAFE: <reason>` if safe.",
                        )
                    )
                nullable_node = kwargs.get("nullable")
                if (
                    isinstance(nullable_node, ast.Constant)
                    and nullable_node.value is False
                    and "server_default" not in kwargs
                ):
                    findings.append(
                        MigrationSafetyFinding(
                            revision=revision,
                            filename=file_path.name,
                            lineno=node.lineno,
                            operation="op.alter_column(nullable=False without server_default)",
                            detail="Setting NOT NULL without server_default fails on existing NULL clinic rows.",
                        )
                    )
            elif op_name == "execute" and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    if _RAW_DESTRUCTIVE_SQL_RE.search(arg0.value):
                        findings.append(
                            MigrationSafetyFinding(
                                revision=revision,
                                filename=file_path.name,
                                lineno=node.lineno,
                                operation="op.execute(SQL)",
                                detail="Raw SQL DROP TABLE/COLUMN or RENAME requires `# LOCAL-SAFE: <reason>`.",
                            )
                        )

    return findings


def scan_alembic_lineage(
    *,
    alembic_ini: Path | None = None,
    since_revision: str | None = None,
) -> list[MigrationSafetyFinding]:
    """Walk Alembic revisions (strictly newer than `since_revision` if specified) and collect findings."""
    ini_path = Path(alembic_ini or (PROJECT_ROOT / "backend" / "alembic.ini")).resolve()
    script_dir = ScriptDirectory.from_config(Config(str(ini_path)))
    findings: list[MigrationSafetyFinding] = []
    for rev in script_dir.iterate_revisions("heads", "base"):
        if since_revision and rev.revision == since_revision:
            break
        findings.extend(scan_migration_file(Path(rev.path), revision=rev.revision))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report-only Alembic migration safety scanner for DENTIX Local Edition"
    )
    parser.add_argument(
        "--since",
        default=None,
        help="Only inspect revisions strictly newer than this Alembic revision",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return exit code 1 if any unannotated finding is reported",
    )
    args = parser.parse_args(argv)

    findings = scan_alembic_lineage(since_revision=args.since)
    if not findings:
        print("Migration safety scan: 0 unannotated findings.")
        return 0

    print(f"Migration safety report: {len(findings)} finding(s):")
    for item in findings:
        rev_tag = f"[{item.revision}] " if item.revision else ""
        print(f"  - {rev_tag}{item.filename}:{item.lineno} ({item.operation}): {item.detail}")

    return 1 if args.strict else 0


if __name__ == "__main__":
    sys.exit(main())
