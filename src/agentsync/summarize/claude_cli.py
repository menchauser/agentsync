"""Summarize a condensed transcript via the `claude` CLI or a custom command.

Built-in runner (when AGENTSYNC_SUMMARY_CMD is unset), verified against claude 2.1.x:
  claude -p --model <model> --no-session-persistence --output-format json
         --json-schema <schema> --tools "" --strict-mcp-config --setting-sources ""
         --system-prompt <prompt>
run with cwd = an empty dir, transcript on stdin. The JSON envelope carries the
parsed object in `structured_output` (and as a JSON string in `result`); no
session file is written under ~/.claude/projects. The envelope also carries
`total_cost_usd`, `usage`, and `modelUsage`.

Custom runner (when AGENTSYNC_SUMMARY_CMD is set):
  Executed via shlex.split (no shell) with cwd = summarizer_cwd, transcript on stdin,
  and env vars AGENTSYNC_SYSTEM_PROMPT, AGENTSYNC_SUMMARY_SCHEMA, AGENTSYNC_PROMPT_VERSION,
  AGENTSYNC_SUMMARY_MODEL. Stdout must be a JSON object with `description`, `summary`,
  `waiting_on_user`, `next_action` (plus optional `model`, `cost_usd`, `input_tokens`,
  `output_tokens`) or a Claude CLI JSON envelope.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agentsync.config import DEFAULT_SUMMARY_TIMEOUT_S, Settings

PROMPT_VERSION = "v1"
TIMEOUT_S = DEFAULT_SUMMARY_TIMEOUT_S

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
    model: str | None = None
    cost_usd: float | None = None
    input_tokens: int | None = None       # incl. cache creation and cache reads
    output_tokens: int | None = None


def _number(v, kind):
    return kind(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _usage(env: dict) -> tuple[float | None, int | None, int | None]:
    """Cost and token counts from a CLI envelope or flat JSON; None for anything missing or odd."""
    cost = _number(env.get("total_cost_usd"), float)
    if cost is None:
        cost = _number(env.get("cost_usd"), float)
    usage = env.get("usage") if isinstance(env.get("usage"), dict) else None
    if usage is not None:
        parts = [_number(usage.get(k), int) for k in
                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")]
        tokens_in = None if parts[0] is None else sum(p or 0 for p in parts)
        tokens_out = _number(usage.get("output_tokens"), int)
    else:
        tokens_in = _number(env.get("input_tokens"), int)
        tokens_out = _number(env.get("output_tokens"), int)
    return cost, tokens_in, tokens_out


def _model(env: dict) -> str | None:
    """Resolved model name from flat `model` or Claude CLI `modelUsage`, if present."""
    m = env.get("model")
    if isinstance(m, str) and m.strip():
        return m.strip()
    mu = env.get("modelUsage")
    if isinstance(mu, dict) and mu:
        def rank(item: tuple[str, object]) -> float:
            v = item[1]
            if isinstance(v, dict):
                out = _number(v.get("outputTokens"), float)
                if out is not None:
                    return out
            return -1.0
        best = max(mu.items(), key=rank)[0]
        if isinstance(best, str) and best.strip():
            return best.strip()
    return None


def claude_bin() -> str:
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def _build_invocation(settings: Settings) -> tuple[list[str], dict[str, str] | None]:
    if settings.summary_cmd:
        argv = shlex.split(settings.summary_cmd)
        argv[0] = str(Path(argv[0]).expanduser())
        env = {
            **os.environ,
            "AGENTSYNC_SYSTEM_PROMPT": SYSTEM_PROMPT,
            "AGENTSYNC_SUMMARY_SCHEMA": json.dumps(SUMMARY_SCHEMA),
            "AGENTSYNC_PROMPT_VERSION": PROMPT_VERSION,
            "AGENTSYNC_SUMMARY_MODEL": settings.summary_model,
        }
        return argv, env
    cmd = [claude_bin(), "-p", "--model", settings.summary_model, "--no-session-persistence",
           "--output-format", "json", "--json-schema", json.dumps(SUMMARY_SCHEMA),
           "--tools", "", "--strict-mcp-config", "--setting-sources", "",
           "--system-prompt", SYSTEM_PROMPT]
    return cmd, None


def run_summary(transcript: str, settings: Settings, runner=subprocess.run) -> SummaryResult:
    cwd = settings.summarizer_cwd
    cwd.mkdir(parents=True, exist_ok=True)
    cmd, env = _build_invocation(settings)
    kw: dict = {"input": transcript, "capture_output": True, "text": True,
                "timeout": settings.summary_timeout_s, "cwd": cwd}
    if env is not None:
        kw["env"] = env
    try:
        proc = runner(cmd, **kw)
    except subprocess.TimeoutExpired as e:
        raise SummarizerError(f"timeout after {settings.summary_timeout_s}s", "timeout") from e
    except OSError as e:
        raise SummarizerError(f"cannot run summarizer: {e}", "os") from e
    if proc.returncode != 0:
        detail = "\n".join(s for s in ((proc.stderr or "").strip(), (proc.stdout or "").strip()) if s)[:500]
        raise SummarizerError(f"exit {proc.returncode}: {detail}", "exit")
    try:
        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            raise ValueError("expected JSON object")
        if payload.get("is_error"):
            err = payload.get("result") or payload.get("error") or ""
            raise SummarizerError(f"CLI error: {str(err)[:500]}", "cli_error")
        if payload.get("structured_output") is not None:
            data = payload["structured_output"]
        elif "description" in payload or "summary" in payload:
            data = payload
        else:
            data = json.loads(payload["result"])
        if not isinstance(data, dict):
            raise ValueError("expected JSON object")
        raw_desc, raw_sum = data["description"], data["summary"]
        if raw_desc is None or raw_sum is None:
            raise ValueError("null description or summary")
        result = SummaryResult(
            description=" ".join(str(raw_desc).split()[:6]),
            summary=str(raw_sum).strip(),
            waiting_on_user=bool(data["waiting_on_user"]),
            next_action=(str(data["next_action"]).strip() or None) if data.get("next_action") else None,
            model=_model(payload))
        result.cost_usd, result.input_tokens, result.output_tokens = _usage(payload)
    except SummarizerError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SummarizerError(f"unparseable output: {(proc.stdout or '')[:300]}", "unparseable") from e
    if not result.description or not result.summary:
        raise SummarizerError("empty description or summary", "empty")
    return result
