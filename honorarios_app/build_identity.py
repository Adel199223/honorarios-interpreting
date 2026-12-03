"""Secret-free runtime build identity and deterministic static asset hashing."""

from __future__ import annotations

import hashlib
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any


def compute_static_asset_version(static_dir: Path) -> str:
    """Return a deterministic content hash across static JS/MJS/CSS assets."""
    tracked_suffixes = {".js", ".mjs", ".css"}
    static_root = static_dir.expanduser().resolve()
    if not static_root.is_dir():
        return "static-empty"
    hasher = hashlib.sha256()
    tracked_count = 0
    for path in sorted(static_root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in tracked_suffixes:
            continue
        stat = path.stat()
        relative = path.relative_to(static_root).as_posix()
        hasher.update(relative.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(str(int(stat.st_size)).encode("ascii"))
        hasher.update(b"\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\n")
        tracked_count += 1
    if tracked_count == 0:
        return "static-empty"
    return hasher.hexdigest()[:12]


def _run_git_rev_parse(root: Path, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "rev-parse", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0:
        return ""
    return str(completed.stdout or "").strip()


@lru_cache(maxsize=8)
def _cached_git_identity(resolved_root: str) -> tuple[str, str, bool]:
    root = Path(resolved_root)
    if not (root / ".git").exists():
        return "packaged", "unknown", False
    branch = _run_git_rev_parse(root, "--abbrev-ref", "HEAD") or "unknown"
    short_sha = _run_git_rev_parse(root, "--short", "HEAD") or "unknown"
    vcs_available = branch != "unknown" or short_sha != "unknown"
    return branch, short_sha, vcs_available


def detect_build_identity(project_root: Path, static_dir: Path) -> dict[str, Any]:
    """Return secret-free, path-free runtime build identity metadata."""
    resolved_root = str(project_root.expanduser().resolve())
    branch, short_sha, vcs_available = _cached_git_identity(resolved_root)
    return {
        "branch": branch,
        "short_sha": short_sha,
        "asset_version": compute_static_asset_version(static_dir),
        "vcs_available": vcs_available,
    }
