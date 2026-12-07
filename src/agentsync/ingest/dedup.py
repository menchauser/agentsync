"""Link bridged Claude Code copies (pi's claude-bridge provider) to their pi sessions.

A top-level claude session is a candidate if its id is a `ccSessionId` in a
claude-bridge mapping snapshot, or its entrypoint is `sdk-ts`. It is linked to
the pi session (parent or child) that has a user message equal to the
candidate's first prompt (whitespace-collapsed) and whose time span, padded by
5 minutes, contains the candidate's start. A copy started after a pi compaction
begins with the compaction summary instead, so a candidate whose first prompt
contains the start of a pi `summary` message also matches — for any top-level
claude session, since such copies can carry entrypoint `cli` and be missing from
the mapping, and the summary text is specific enough. Links are recomputed
every call.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

PAD = timedelta(minutes=5)
SUMMARY_PREFIX = 200
_WS = re.compile(r"\s+")


def _key(text: str | None) -> str:
    return _WS.sub(" ", (text or "")[:2000]).strip()


def _mapped_ids(conn) -> set[str]:
    ids = set()
    # every snapshot ever seen: the bridge overwrites one mapping file per pi session,
    # so earlier copies survive only in older snapshots
    for r in conn.execute("select content from raw_file where source='pi_bridge'"):
        try:
            cc = json.loads(r["content"]).get("ccSessionId")
        except (ValueError, AttributeError):
            continue
        if cc:
            ids.add(cc)
    return ids


def link_duplicates(conn) -> int:
    conn.execute("update session set duplicate_of = null where agent='claude' and duplicate_of is not null")
    mapped = _mapped_ids(conn)
    candidates = [dict(r, strong=r["native_id"] in mapped or r["entrypoint"] == "sdk-ts") for r in conn.execute(
        "select id, native_id, entrypoint, started_at, first_user_text from session "
        "where agent='claude' and parent_id is null and started_at is not null")]

    by_text: dict[str, list[dict]] = {}
    for r in conn.execute(
            "select m.session_id, m.text, s.started_at, s.last_activity_at, "
            "m.seq = min(m.seq) over (partition by m.session_id) as is_first "
            "from message m join session s on s.id = m.session_id "
            "where s.agent='pi' and m.role='user' and s.started_at is not null"):
        by_text.setdefault(_key(r["text"]), []).append(r)
    summaries = [(_key(r["text"])[:SUMMARY_PREFIX], r) for r in conn.execute(
        "select m.session_id, m.text, s.started_at, s.last_activity_at, false as is_first "
        "from message m join session s on s.id = m.session_id "
        "where s.agent='pi' and m.role='summary' and s.started_at is not null")]

    linked = 0
    for c in candidates:
        key = _key(c["first_user_text"])
        if not key:
            continue
        pool = (by_text.get(key, []) if c["strong"] else []) + \
            [r for prefix, r in summaries if len(prefix) >= 50 and prefix in key]
        options = [p for p in pool if p["started_at"] - PAD <= c["started_at"] <= p["last_activity_at"] + PAD]
        if not options:
            continue
        best = min(options, key=lambda p: (not p["is_first"], abs(p["started_at"] - c["started_at"])))
        conn.execute("update session set duplicate_of=%s where id=%s", (best["session_id"], c["id"]))
        linked += 1
    return linked
