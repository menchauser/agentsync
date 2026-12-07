"""pi sessions: ~/.pi/agent/sessions/--<cwd>--/<ts>_<id>.jsonl (+ sub-agent runs)."""
from __future__ import annotations

import json
import re

from agentsync.config import Roots
from agentsync.sources.model import (NLlmCall, NMessage, NToolCall, ParsedSession,
                                     SourceFileSpec, from_epoch_ms, parse_iso)

_SESSION_FILE = re.compile(r"^[^_]+_(?P<id>.+)\.jsonl$")
_ARTIFACT = re.compile(r"^(?P<stem>(?P<run>[^_]+)_.+)_transcript\.jsonl$")


def discover_pi(roots: Roots) -> list[SourceFileSpec]:
    specs: list[SourceFileSpec] = []
    base = roots.pi_sessions
    if base.is_dir():
        for d in sorted(base.glob("--*--")):
            if not d.is_dir():
                continue
            run_ids: set[str] = set()
            for f in sorted(d.glob("*.jsonl")):
                m = _SESSION_FILE.match(f.name)
                if not m:
                    continue
                sid = m["id"]
                specs.append(SourceFileSpec("pi", f, f"pi:{sid}", "lines"))
                for run in sorted((d / f.stem).glob("*/run-*/session.jsonl")):
                    run_id, run_n = run.parent.parent.name, run.parent.name
                    run_ids.add(run_id)
                    specs.append(SourceFileSpec("pi", run, f"pi:{sid}/{run_id}/{run_n}", "lines"))
            for art in sorted((d / "subagent-artifacts").glob("*_transcript.jsonl")):
                m = _ARTIFACT.match(art.name)
                if not m or m["run"] in run_ids:
                    continue
                sid = f"pi:artifact/{m['stem']}"
                specs.append(SourceFileSpec("pi", art, sid, "lines"))
                meta = art.with_name(f"{m['stem']}_meta.json")
                if meta.is_file():
                    specs.append(SourceFileSpec("pi", meta, sid, "snapshot"))
    bridge = roots.pi_bridge / "sessions"
    if bridge.is_dir():
        for f in sorted(bridge.glob("*.json")):
            specs.append(SourceFileSpec("pi_bridge", f, None, "snapshot"))
    return specs


def artifact_parent(meta: dict | None) -> str | None:
    if meta and meta.get("parentSessionId"):
        return f"pi:{meta['parentSessionId']}"
    return None


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or []
                     if isinstance(c, dict) and c.get("type") == "text").strip()


def parse_pi(session_id: str, records: list[dict], parent_id: str | None = None) -> ParsedSession:
    native = session_id.removeprefix("pi:")
    if parent_id is None and "/" in native and not native.startswith("artifact/"):
        parent_id = f"pi:{native.split('/')[0]}"
    p = ParsedSession(id=session_id, agent="pi", native_id=native, parent_id=parent_id)
    tools: dict[str, NToolCall] = {}
    items: list[tuple] = []  # (ts, order, item)
    last_ts = None

    for r in records:
        if r.get("type") == "session":
            p.cwd = p.cwd or r.get("cwd")
            continue
        if r.get("type") == "session_info":
            p.native_title = r.get("name") or p.native_title
            continue
        if r.get("type") == "compaction":
            ts = parse_iso(r.get("timestamp")) or last_ts
            if r.get("summary"):
                items.append((ts, len(items), NMessage("summary", r["summary"], ts, r.get("id"), r.get("parentId"))))
            continue
        is_artifact = r.get("recordType") == "message"
        if r.get("type") != "message" and not is_artifact:
            continue
        if is_artifact:
            p.cwd = p.cwd or r.get("cwd")
            if r.get("sourceEventType") == "initial_prompt":
                continue
        m = r.get("message") or {}
        ts = (from_epoch_ms(m.get("timestamp")) if m.get("timestamp") is not None else None) \
            or parse_iso(r.get("timestamp")) or last_ts
        last_ts = ts or last_ts
        role, mid, parent = m.get("role"), r.get("id"), r.get("parentId")

        if role == "user":
            text = _text(m.get("content"))
            if text:
                items.append((ts, len(items), NMessage("user", text, ts, mid, parent)))
        elif role == "assistant":
            for c in m.get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and c.get("text", "").strip():
                    items.append((ts, len(items), NMessage("assistant", c["text"], ts, mid, parent, m.get("model"))))
                elif c.get("type") == "toolCall":
                    call = NToolCall(c.get("name", "?"),
                                     json.dumps(c.get("arguments"), ensure_ascii=False)[:300], ts, c.get("id"))
                    tools[call.call_id] = call
                    items.append((ts, len(items), call))
            u = m.get("usage")
            if u:
                cost = (u.get("cost") or {}).get("total")
                dur = m.get("durationMs")
                p.llm_calls.append(NLlmCall(
                    ts, m.get("provider"), m.get("model"),
                    input_tokens=int(u.get("input") or 0), output_tokens=int(u.get("output") or 0),
                    cache_read_tokens=int(u.get("cacheRead") or 0), cache_write_tokens=int(u.get("cacheWrite") or 0),
                    cost_usd=float(cost) if cost is not None else None,
                    duration_ms=int(float(dur)) if dur is not None else None))
        elif role == "toolResult":
            items.append((ts, len(items), NMessage("tool", _text(m.get("content")), ts, mid, parent)))
            call = tools.get(m.get("toolCallId"))
            if call and m.get("isError") in (True, "true", "True"):
                call.is_error = True

    epoch = from_epoch_ms(0)
    items.sort(key=lambda x: (x[0] or epoch, x[1]))
    p.items = [i for _, _, i in items]
    return p
