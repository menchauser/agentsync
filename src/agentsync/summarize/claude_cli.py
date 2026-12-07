"""Summarize a condensed transcript with Claude Haiku via the `claude` CLI.

Verified against claude 2.1.x (2026-12-06):
  claude -p --model haiku --no-session-persistence --output-format json
         --json-schema <schema> --tools "" --strict-mcp-config --setting-sources ""
         --system-prompt <prompt>
run with cwd = an empty dir, transcript on stdin. The JSON envelope carries the
parsed object in `structured_output` (and as a JSON string in `result`); no
session file is written under ~/.claude/projects. The envelope also carries
`total_cost_usd` and `usage` {input_tokens, cache_creation_input_tokens,
cache_read_input_tokens, output_tokens} (verified 2026-12-07).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agentsync.config import Settings

PROMPT_VERSION = "v1"
TIMEOUT_S = 120

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string", "maxLength": 60},
        "summary": {"type": "string"},
        "waiting_on_user": {"type": "boolean"},
        "next_action": {"type": ["string", "null"]},
    },
    "required": ["description", "summary", "waiting_on_user", "next_action"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You summarize a transcript of a session between a user and an AI coding agent.
The transcript arrives on stdin, condensed: [user], [assistant], [summary] lines,
tool calls as "[tool: Name] input", tool output truncated, and possibly a
"[… N items omitted …]" marker where the middle was cut.

Always answer in English, whatever language the transcript is in.

- description: at most 6 words naming the task, like a short title. No trailing period.
- summary: 2-4 sentences: what the user asked for, what got done, and where the session stopped.
- waiting_on_user: true when the session ends with the agent asking the user a question or
  for approval, when the agent was interrupted, when the agent says steps are still open,
  or when errors were left unresolved. false when the work was finished and nothing is asked.
- next_action: if waiting_on_user, one short line telling the user what to do next
  (e.g. "Answer whether to deploy to production"); otherwise null.
"""


class SummarizerError(Exception):
    """kind: timeout | os | exit | cli_error | unparseable | empty | other"""

    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.kind = kind


@dataclass
class SummaryResult:
    description: str
    summary: str
    waiting_on_user: bool
    next_action: str | None
    cost_usd: float | None = None
    input_tokens: int | None = None       # incl. cache creation and cache reads
    output_tokens: int | None = None


def _usage(env: dict) -> tuple[float | None, int | None, int | None]:
    """Cost and token counts from the CLI envelope; None for anything missing or odd."""
    def number(v, kind):
        return kind(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    cost = number(env.get("total_cost_usd"), float)
    usage = env.get("usage") if isinstance(env.get("usage"), dict) else {}
    parts = [number(usage.get(k), int) for k in
             ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
    tokens_in = None if parts[0] is None else sum(p or 0 for p in parts)
    return cost, tokens_in, number(usage.get("output_tokens"), int)


def claude_bin() -> str:
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def run_haiku(transcript: str, settings: Settings, runner=subprocess.run) -> SummaryResult:
    cwd = settings.summarizer_cwd
    cwd.mkdir(parents=True, exist_ok=True)
    cmd = [claude_bin(), "-p", "--model", "haiku", "--no-session-persistence",
           "--output-format", "json", "--json-schema", json.dumps(SUMMARY_SCHEMA),
           "--tools", "", "--strict-mcp-config", "--setting-sources", "",
           "--system-prompt", SYSTEM_PROMPT]
    try:
        proc = runner(cmd, input=transcript, capture_output=True, text=True, timeout=TIMEOUT_S, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        raise SummarizerError(f"timeout after {TIMEOUT_S}s", "timeout") from e
    except OSError as e:
        raise SummarizerError(f"cannot run claude CLI: {e}", "os") from e
    if proc.returncode != 0:
        raise SummarizerError(f"exit {proc.returncode}: {(proc.stdout or proc.stderr or '').strip()[:500]}", "exit")
    try:
        env = json.loads(proc.stdout)
        if env.get("is_error"):
            raise SummarizerError(f"CLI error: {str(env.get('result'))[:500]}", "cli_error")
        data = env.get("structured_output") or json.loads(env["result"])
        result = SummaryResult(
            description=" ".join(str(data["description"]).split()[:6]),
            summary=str(data["summary"]).strip(),
            waiting_on_user=bool(data["waiting_on_user"]),
            next_action=(str(data["next_action"]).strip() or None) if data.get("next_action") else None)
        result.cost_usd, result.input_tokens, result.output_tokens = _usage(env)
    except SummarizerError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SummarizerError(f"unparseable output: {(proc.stdout or '')[:300]}", "unparseable") from e
    if not result.description or not result.summary:
        raise SummarizerError("empty description or summary", "empty")
    return result
