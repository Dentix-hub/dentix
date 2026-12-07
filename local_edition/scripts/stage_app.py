"""Stage Local Edition application tree (backend, scripts/ops, alembic, local frontend dist, bytecode)."""

from __future__ import annotations

import argparse
import compileall
import hashlib
import json
from pathlib import Path
import shutil
import sys


_EXCLUDED_DIR_NAMES = {
    "__pycache__",
    ".pytest_cache",
    "tests",
    "ci_tests",
    "node_modules",
    ".git",
    "htmlcov",
}


def _ignore_files(_src: str, names: list[str]) -> set[str]:
    ignored = {n for n in names if n in _EXCLUDED_DIR_NAMES or n.endswith(".pyc")}
    return ignored


def _generate_dentix_ico(repo_root: Path, dest_ico: Path) -> bool:
    """Build a multi-resolution dentix.ico from frontend/public/icons when available."""
    from PIL import Image

    for candidate in (
        repo_root / "frontend" / "public" / "icons" / "icon-512.png",
        repo_root / "frontend" / "public" / "icons" / "icon-192.png",
    ):
        if candidate.is_file():
            with Image.open(candidate) as img:
                img.convert("RGBA").save(
                    dest_ico,
                    format="ICO",
                    sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                )
            return True
    return False


def _dir_sha256_manifest(root: Path) -> dict[str, str]:
    manifest: dict[str, str] = {}
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(root).as_posix()
        digest = hashlib.sha256()
        with file_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        manifest[rel] = digest.hexdigest()
    return manifest


def stage_local_app(
    *,
    repo_root: Path,
    frontend_dist_dir: Path,
    output_app_dir: Path,
    app_version: str = "1.0.0",
) -> Path:
    """Copy clean runtime artifacts into output_app_dir and precompile bytecode (.pyc)."""
    repo_root = Path(repo_root).resolve()
    frontend_dist = Path(frontend_dist_dir).resolve()
    out_dir = Path(output_app_dir).resolve()

    if not (frontend_dist / "index.html").is_file():
        raise FileNotFoundError(f"Built local frontend not found at {frontend_dist / 'index.html'}")
    if (frontend_dist / "sw.js").exists():
        raise RuntimeError(f"Unexpected sw.js in local frontend build: {frontend_dist / 'sw.js'}")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(repo_root / "backend", out_dir / "backend", ignore=_ignore_files)
    shutil.copytree(repo_root / "scripts" / "ops", out_dir / "scripts" / "ops", ignore=_ignore_files)
    if (repo_root / "scripts" / "__init__.py").is_file():
        shutil.copy2(repo_root / "scripts" / "__init__.py", out_dir / "scripts" / "__init__.py")
    if (repo_root / "rls").is_dir():
        shutil.copytree(repo_root / "rls", out_dir / "rls", ignore=_ignore_files)
    shutil.copytree(frontend_dist, out_dir / "frontend_dist")
    shutil.copy2(repo_root / "local_edition" / "requirements-local.txt", out_dir / "requirements-local.txt")

    if (out_dir / "backend" / "alembic.ini").is_file():
        shutil.copy2(out_dir / "backend" / "alembic.ini", out_dir / "alembic.ini")

    compileall.compile_dir(str(out_dir / "backend"), quiet=1, force=True)
    compileall.compile_dir(str(out_dir / "scripts"), quiet=1, force=True)
    if (out_dir / "rls").is_dir():
        compileall.compile_dir(str(out_dir / "rls"), quiet=1, force=True)

    _generate_dentix_ico(repo_root, out_dir / "dentix.ico")

    manifest = {
        "app_version": app_version,
        "edition": "local",
        "files": _dir_sha256_manifest(out_dir),
    }
    (out_dir / "LOCAL_BUILD_MANIFEST.json").write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )
    return out_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage DENTIX Local Edition app bundle")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--frontend-dist", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--version", default="1.0.0")
    args = parser.parse_args(argv)

    staged = stage_local_app(
        repo_root=Path(args.repo_root),
        frontend_dist_dir=Path(args.frontend_dist),
        output_app_dir=Path(args.output_dir),
        app_version=args.version,
    )
    print(f"Staged Local Edition app at: {staged}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
