"""Paths and runtime settings."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()
KIMI_ROOT = HOME / "Library/Application Support/kimi-desktop"


@dataclass
class Roots:
    claude_projects: Path = HOME / ".claude/projects"
    pi_sessions: Path = HOME / ".pi/agent/sessions"
    pi_bridge: Path = HOME / ".pi/agent/claude-bridge"
    kimi_home: Path = KIMI_ROOT / "daimon-share/daimon/runtime/kimi-code/home"
    kimi_agent_dir: Path = KIMI_ROOT / "kimi-agent"


def default_dsn() -> str:
    return os.environ.get("AGENTSYNC_DSN", "postgresql:///agentsync")


def default_projects_dir() -> Path | None:
    """Folder holding your projects; sessions under it are named relative to it."""
    value = os.environ.get("AGENTSYNC_PROJECTS_DIR")
    return Path(value).expanduser() if value else None


@dataclass
class Settings:
    dsn: str = field(default_factory=default_dsn)
    port: int = 8780
    ingest_interval_s: int = 180
    quiet_minutes: int = 10
    summaries_per_pass: int = 5
    summarizer_cwd: Path = HOME / ".cache/agentsync/summarizer-cwd"
    projects_dir: Path | None = field(default_factory=default_projects_dir)
    roots: Roots = field(default_factory=Roots)
