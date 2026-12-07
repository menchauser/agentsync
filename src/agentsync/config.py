"""Paths and runtime settings."""
from __future__ import annotations

import os
import shlex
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


DEFAULT_SUMMARY_MODEL = "haiku"
DEFAULT_SUMMARY_TIMEOUT_S = 120


def default_summary_model() -> str:
    return (os.environ.get("AGENTSYNC_SUMMARY_MODEL") or "").strip() or DEFAULT_SUMMARY_MODEL


def default_summary_cmd() -> str | None:
    value = (os.environ.get("AGENTSYNC_SUMMARY_CMD") or "").strip()
    return value or None


def default_summary_timeout_s() -> int:
    raw = (os.environ.get("AGENTSYNC_SUMMARY_TIMEOUT_S") or "").strip()
    if not raw:
        return DEFAULT_SUMMARY_TIMEOUT_S
    try:
        value = int(raw)
    except ValueError as e:
        raise ValueError(f"AGENTSYNC_SUMMARY_TIMEOUT_S must be a positive integer, got {raw!r}") from e
    if value <= 0:
        raise ValueError(f"AGENTSYNC_SUMMARY_TIMEOUT_S must be positive, got {value}")
    return value


@dataclass
class Settings:
    dsn: str = field(default_factory=default_dsn)
    port: int = 8780
    ingest_interval_s: int = 180
    quiet_minutes: int = 10
    summaries_per_pass: int = 5
    summary_model: str = field(default_factory=default_summary_model)
    summary_cmd: str | None = field(default_factory=default_summary_cmd)
    summary_timeout_s: int = field(default_factory=default_summary_timeout_s)
    summarizer_cwd: Path = HOME / ".cache/agentsync/summarizer-cwd"
    projects_dir: Path | None = field(default_factory=default_projects_dir)
    roots: Roots = field(default_factory=Roots)

    def __post_init__(self) -> None:
        m = self.summary_model
        if not m or m.startswith("-") or any(c.isspace() or ord(c) < 32 for c in m):
            raise ValueError(f"invalid summary_model: {m!r}")
        if self.summary_cmd is not None:
            self.summary_cmd = self.summary_cmd.strip() or None
            if self.summary_cmd is not None:
                try:
                    parts = shlex.split(self.summary_cmd)
                except ValueError as e:
                    raise ValueError(f"invalid summary_cmd: {e}") from e
                if not parts:
                    self.summary_cmd = None
        if self.summary_timeout_s <= 0:
            raise ValueError(f"summary_timeout_s must be positive, got {self.summary_timeout_s}")
