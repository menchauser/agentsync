"""Shared test helpers (plain functions; fixtures live in conftest.py)."""
from __future__ import annotations

import json

from agentsync.config import Settings

_TS = 1795946500000  # after all fixture timestamps


def _source_file(settings: Settings, session_id: str):
    agent, native = session_id.split(":", 1)
    if agent == "pi":
        return next(settings.roots.pi_sessions.glob(f"*/*_{native}.jsonl"))
    if agent == "claude":
        return next(settings.roots.claude_projects.glob(f"*/{native}.jsonl"))
    raise ValueError(session_id)


def append_line(settings: Settings, session_id: str, record: dict) -> None:
    with _source_file(settings, session_id).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def user_message(text: str, ts: int = _TS) -> dict:
    return {"type": "message", "id": f"u{ts}", "parentId": None,
            "message": {"role": "user", "content": [{"type": "text", "text": text}], "timestamp": ts}}


def tool_result(text: str, ts: int = _TS + 1) -> dict:
    return {"type": "message", "id": f"t{ts}", "parentId": None,
            "message": {"role": "toolResult", "toolCallId": "call_x", "toolName": "bash",
                        "content": [{"type": "text", "text": text}], "isError": False, "timestamp": ts}}


def add_session(db, sid, last, *, project="pet/demo", parent=None, dup=None, excluded=False,
                title=None, first=None, summary=None, commit=True):
    """Insert a session row (and optionally its latest summary) for web tests.

    summary: dict(description, summary, waiting, next_action) or None.
    """
    from datetime import timedelta
    agent, native = sid.split(":", 1)
    db.execute(
        "insert into session(id, agent, native_id, parent_id, duplicate_of, excluded, project, native_title, "
        "first_user_text, started_at, last_activity_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (sid, agent, native, parent, dup, excluded, project, title, first, last - timedelta(minutes=30), last))
    if summary:
        db.execute(
            "insert into session_summary(session_id, description, summary, waiting_on_user, next_action, model, "
            "prompt_version, covers_until) values (%s,%s,%s,%s,%s,'haiku','v1',%s)",
            (sid, summary["description"], summary.get("summary", "S."), summary.get("waiting", False),
             summary.get("next_action"), last))
    if commit:
        db.commit()


def add_message(db, sid, seq, role, text, commit=True):
    from agentsync.textnorm import normalize_text
    row = db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,%s,%s,%s,%s) returning id",
                     (sid, seq, role, text, normalize_text(text))).fetchone()
    if commit:
        db.commit()
    return row["id"]
