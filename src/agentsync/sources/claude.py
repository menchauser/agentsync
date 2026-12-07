"""Claude Code transcripts: ~/.claude/projects/<slug>/<sid>.jsonl (+ subagents, tool-results)."""
from __future__ import annotations

import json
import re

from agentsync.config import Roots
from agentsync.sources.model import (NLlmCall, NMessage, NToolCall, ParsedSession,
                                     SourceFileSpec, parse_iso)

_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def discover_claude(roots: Roots) -> list[SourceFileSpec]:
    base = roots.claude_projects
    specs: list[SourceFileSpec] = []
    if not base.is_dir():
        return specs
    for f in sorted(base.glob("*/*.jsonl")):
        sid = f.stem
        specs.append(SourceFileSpec("claude", f, f"claude:{sid}", "lines"))
        for sub in sorted((f.parent / sid / "subagents").glob("*.jsonl")):
            specs.append(SourceFileSpec("claude", sub, f"claude:{sid}/{sub.stem}", "lines"))
        for tr in sorted((f.parent / sid / "tool-results").glob("*")):
            if tr.is_file():
                specs.append(SourceFileSpec("claude", tr, f"claude:{sid}", "snapshot"))
    return specs


def _blocks_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text").strip()
    return ""


def _user_text(text: str) -> str:
    return _REMINDER.sub("", text).strip()


def parse_claude(session_id: str, records: list[dict],
                 known_sessions: set[str] | frozenset[str] = frozenset()) -> ParsedSession:
    """known_sessions: native ids of other CC transcripts on record. A forked/resumed
    transcript starts with records copied from its origin (their sessionId is the
    origin's); when the origin is known those records are skipped here."""
    native = session_id.removeprefix("claude:")
    own_sid = native.split("/")[0]
    parent = f"claude:{own_sid}" if "/" in native else None
    p = ParsedSession(id=session_id, agent="claude", native_id=native, parent_id=parent)
    tools_by_id: dict[str, NToolCall] = {}
    calls_by_msg: dict[str, NLlmCall] = {}

    for r in records:
        t = r.get("type")
        if t == "custom-title" and r.get("customTitle"):
            p.native_title = r["customTitle"]
            continue
        if t not in ("user", "assistant"):
            continue
        rec_sid = r.get("sessionId")
        if rec_sid and rec_sid != own_sid and rec_sid in known_sessions:
            continue
        p.cwd = p.cwd or r.get("cwd")
        p.git_branch = p.git_branch or r.get("gitBranch")
        # bridged copies start with a few `cli` records and then switch to `sdk-ts`
        if r.get("entrypoint") == "sdk-ts" or not p.entrypoint:
            p.entrypoint = r.get("entrypoint") or p.entrypoint
        ts = parse_iso(r.get("timestamp"))
        msg = r.get("message") or {}
        content = msg.get("content")
        uuid, parent_uuid = r.get("uuid"), r.get("parentUuid")

        if t == "user":
            if r.get("isMeta"):
                continue
            if r.get("isCompactSummary"):
                p.items.append(NMessage("summary", _blocks_text(content), ts, uuid, parent_uuid))
                continue
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            texts = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    texts.append(_user_text(b.get("text", "")))
                elif b.get("type") == "tool_result":
                    out = _blocks_text(b.get("content"))
                    p.items.append(NMessage("tool", out, ts, uuid, parent_uuid))
                    call = tools_by_id.get(b.get("tool_use_id"))
                    if call and b.get("is_error"):
                        call.is_error = True
            text = "\n".join(x for x in texts if x)
            if text:
                p.items.append(NMessage("user", text, ts, uuid, parent_uuid))
            continue

        # assistant
        model = msg.get("model")
        for b in content or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and b.get("text", "").strip():
                p.items.append(NMessage("assistant", b["text"], ts, uuid, parent_uuid, model))
            elif b.get("type") == "tool_use":
                call = NToolCall(b.get("name", "?"), json.dumps(b.get("input"), ensure_ascii=False)[:300],
                                 ts, b.get("id"))
                tools_by_id[call.call_id] = call
                p.items.append(call)
        mid, usage = msg.get("id"), msg.get("usage")
        if mid and usage and mid not in calls_by_msg and model != "<synthetic>":
            call = NLlmCall(ts, "anthropic", model,
                            input_tokens=usage.get("input_tokens") or 0,
                            output_tokens=usage.get("output_tokens") or 0,
                            cache_read_tokens=usage.get("cache_read_input_tokens") or 0,
                            cache_write_tokens=usage.get("cache_creation_input_tokens") or 0)
            calls_by_msg[mid] = call
            p.llm_calls.append(call)
    return p
