"""Derive a display project name from a session's working directory."""
from __future__ import annotations

from pathlib import Path

SCRATCH_MARKER = "/Library/Application Support/Claude/scratch-workspaces/"


def _git_root(path: Path) -> Path | None:
    if not path.exists():
        return None
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return p
    return None


def _display(path: Path, home: Path) -> str:
    if path.is_relative_to(home):
        rel = path.relative_to(home)
        return "~" if str(rel) == "." else f"~/{rel}"
    return str(path)


def project_for_cwd(cwd: str | None, agent: str, home: Path = Path.home(),
                    projects_dir: Path | None = None) -> str:
    if agent == "kimi":
        return "Kimi"
    if not cwd:
        return "(unknown)"
    if SCRATCH_MARKER in cwd + "/":
        return "Claude scratch"
    path = Path(cwd)
    root = _git_root(path) or path
    if projects_dir and root.is_relative_to(projects_dir):
        rel = root.relative_to(projects_dir)
        return str(rel) if str(rel) != "." else _display(projects_dir, home)
    return _display(root, home)
