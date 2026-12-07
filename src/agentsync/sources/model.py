"""Normalized, agent-independent representation produced by the parsers."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal


@dataclass
class NMessage:
    role: str  # user | assistant | tool | summary
    text: str
    ts: datetime | None
    native_id: str | None = None
    parent_native_id: str | None = None
    model: str | None = None


@dataclass
class NToolCall:
    name: str
    input_summary: str
    ts: datetime | None
    call_id: str | None = None
    is_error: bool = False


@dataclass
class NLlmCall:
    ts: datetime | None
    provider: str | None
    model: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None
    duration_ms: int | None = None


@dataclass
class ParsedSession:
    id: str
    agent: str
    native_id: str
    parent_id: str | None = None
    cwd: str | None = None
    git_branch: str | None = None
    entrypoint: str | None = None
    native_title: str | None = None
    items: list[NMessage | NToolCall] = field(default_factory=list)  # chronological; defines seq
    llm_calls: list[NLlmCall] = field(default_factory=list)


@dataclass
class SourceFileSpec:
    source: str
    path: Path
    session_id: str | None
    kind: Literal["lines", "snapshot"]


def parse_iso(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def from_epoch_ms(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None
