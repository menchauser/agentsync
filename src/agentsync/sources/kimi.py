"""Kimi desktop agent: wire.jsonl event logs under the kimi-code runtime home."""
from __future__ import annotations

import json
import re

from agentsync.config import Roots
from agentsync.sources.model import (NLlmCall, NMessage, NToolCall, ParsedSession,
                                     SourceFileSpec, from_epoch_ms)

_META = re.compile(r"^\s*<meta\b[^>]*/>\s*\n?")


def discover_kimi(roots: Roots) -> list[SourceFileSpec]:
    specs: list[SourceFileSpec] = []
    home = roots.kimi_home
    for wire in sorted(home.glob("sessions/*/conv-*/agents/main/wire.jsonl")):
        conv = wire.parent.parent.parent
        sid = f"kimi:{conv.name}"
        specs.append(SourceFileSpec("kimi", wire, sid, "lines"))
        if (conv / "state.json").is_file():
            specs.append(SourceFileSpec("kimi", conv / "state.json", sid, "snapshot"))
    for f in (home / "session_index.jsonl", roots.kimi_agent_dir / "conversation-titles.json"):
        if f.is_file():
            specs.append(SourceFileSpec("kimi", f, None, "snapshot"))
    return specs


def _text(content) -> str:
    return "\n".join(c.get("text", "") for c in content or []
                     if isinstance(c, dict) and c.get("type") == "text").strip()


def _args_summary(args) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return args[:300]
    return json.dumps(args, ensure_ascii=False)[:300]


def parse_kimi(session_id: str, records: list[dict], state: dict | None,
               titles: dict | None) -> ParsedSession:
    native = session_id.removeprefix("kimi:")
    p = ParsedSession(id=session_id, agent="kimi", native_id=native)
    if state:
        p.cwd = state.get("cwd")
        key = (state.get("custom") or {}).get("conversationKey")
        if titles and key:
            p.native_title = titles.get(key)
    model = None
    for r in records:
        t = r.get("type")
        ts = from_epoch_ms(r.get("time")) if r.get("time") is not None else None
        if t == "llm.request":
            model = r.get("model") or model
        elif t == "usage.record":
            u = r.get("usage") or {}
            p.llm_calls.append(NLlmCall(
                ts, "kimi", r.get("model") or model,
                input_tokens=int(u.get("inputOther") or 0), output_tokens=int(u.get("output") or 0),
                cache_read_tokens=int(u.get("inputCacheRead") or 0),
                cache_write_tokens=int(u.get("inputCacheCreation") or 0)))
        elif t == "agent.message.appended":
            m = (r.get("message") or {}).get("message") or {}
            role = m.get("role")
            text = _text(m.get("content"))
            if role == "user":
                text = _META.sub("", text).strip()
                if text:
                    p.items.append(NMessage("user", text, ts))
            elif role == "assistant":
                if text:
                    p.items.append(NMessage("assistant", text, ts, model=model))
                for c in m.get("toolCalls") or []:
                    p.items.append(NToolCall(c.get("name", "?"), _args_summary(c.get("arguments")), ts, c.get("id")))
            elif role == "tool":
                p.items.append(NMessage("tool", text, ts))
    return p
