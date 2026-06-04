"""Primary UI bundle manifest for Satellite runtime cache (R7)."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

# Relative URL paths as served by gui_server (`_serve_file(name)` / static prefixes).
_BUNDLE_SKIP_SUFFIXES = {".py", ".pyc"}
_BUNDLE_SKIP_PARTS = {"__pycache__"}


def resolve_gui_dir() -> Path:
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "gui"
    return Path(__file__).resolve().parent / "gui"


def _source_commit() -> str:
    repo_root = Path(__file__).resolve().parents[3]
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "dev"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_gui_asset_relpaths(gui_dir: Path) -> list[str]:
    """Return posix-relative paths for files shipped in the WebView bundle."""
    paths: list[str] = []
    for file_path in sorted(gui_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if any(part in _BUNDLE_SKIP_PARTS for part in file_path.parts):
            continue
        if file_path.suffix.lower() in _BUNDLE_SKIP_SUFFIXES:
            continue
        rel = file_path.relative_to(gui_dir).as_posix()
        paths.append(rel)
    return paths


def build_ui_bundle_manifest(gui_dir: Path | None = None) -> dict:
    root = gui_dir or resolve_gui_dir()
    if not root.is_dir():
        raise FileNotFoundError(f"GUI directory not found: {root}")

    files = []
    for rel in iter_gui_asset_relpaths(root):
        fp = root / rel
        files.append(
            {
                "path": rel,
                "sha256": _sha256_file(fp),
                "size": fp.stat().st_size,
            }
        )

    return {
        "source_commit": _source_commit(),
        "root": "gui",
        "file_count": len(files),
        "files": files,
    }


def diff_bundle_files(
    local: dict | None,
    remote: dict,
) -> list[dict]:
    """Return remote file rows that must be downloaded (R7 incremental sync)."""
    remote_files = remote.get("files") or []
    if not isinstance(remote_files, list):
        return []
    if not local:
        return list(remote_files)

    local_files = local.get("files") or []
    local_by_path = {
        row["path"]: row
        for row in local_files
        if isinstance(row, dict) and row.get("path")
    }
    changed: list[dict] = []
    for row in remote_files:
        if not isinstance(row, dict) or not row.get("path"):
            continue
        prev = local_by_path.get(row["path"])
        if not prev:
            changed.append(row)
            continue
        if prev.get("sha256") != row.get("sha256") or prev.get("size") != row.get("size"):
            changed.append(row)
    return changed


def removed_bundle_paths(local: dict | None, remote: dict) -> list[str]:
    """Paths present in local cache but removed from remote manifest."""
    if not local:
        return []
    remote_paths = {
        row["path"]
        for row in (remote.get("files") or [])
        if isinstance(row, dict) and row.get("path")
    }
    return [
        row["path"]
        for row in (local.get("files") or [])
        if isinstance(row, dict) and row.get("path") and row["path"] not in remote_paths
    ]


def validate_cached_bundle(root: Path) -> bool:
    """Smoke gate before promoting a downloaded bundle (R7 rollback)."""
    index = root / "index.html"
    if not index.is_file():
        return False
    try:
        text = index.read_text(encoding="utf-8")
    except OSError:
        return False
    if "loadUiManifest" not in text and "ui_manifest" not in text:
        return False
    if "resourceGraphWorkbench" not in text:
        return False
    return True
