"""Build a condensed, secret-redacted transcript for the summarizer."""
from __future__ import annotations

import re

_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"sk-ant-[\w-]{10,}"),
    re.compile(r"sk-[\w-]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_\w{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[abpr]-[\w-]{10,}"),
]
_BEARER = re.compile(r"(Bearer\s+)[\w.\-]{16,}")
_ASSIGN = re.compile(
    r"((?:api[_-]?key|apikey|access_token|refresh_token|access|refresh|token|secret|password)"
    r"[\"']?\s*[:=]\s*[\"']?)[^\s\"']{8,}", re.I)
R = "[REDACTED]"

MSG_CAP = 4_000
LAST_ASSISTANT_CAP = 8_000
TOOL_OUTPUT_CAP = 300
TAIL_ITEMS = 20
HEAD_MAX_ITEMS = 10


def redact(text: str) -> str:
    for pat in _SECRETS:
        text = pat.sub(R, text)
    text = _BEARER.sub(r"\g<1>" + R, text)
    return _ASSIGN.sub(r"\g<1>" + R, text)


def _items(conn, session_id: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select seq, role, text, null as name from message where session_id=%s "
        "union all select seq, 'call', input_summary, name from tool_call where session_id=%s "
        "order by seq", (session_id, session_id)).fetchall()
    last_assistant = max((i for i, r in enumerate(rows) if r["role"] == "assistant"), default=-1)
    out = []
    for i, r in enumerate(rows):
        text = r["text"] or ""
        role = r["role"]
        if role == "call":
            line = f"[tool: {r['name']}] {text}"
        elif role == "tool":
            line = f"[tool output] {text[:TOOL_OUTPUT_CAP]}"
        else:
            cap = LAST_ASSISTANT_CAP if i == last_assistant else MSG_CAP
            line = f"[{role}] {text[:cap]}"
        out.append((role, redact(line)))
    return out


def _total(lines: list[str]) -> int:
    return sum(len(x) for x in lines) + max(len(lines) - 1, 0)


def condense(conn, session_id: str, max_chars: int = 60_000) -> str:
    items = _items(conn, session_id)
    lines = [line for _, line in items]
    if _total(lines) <= max_chars:
        return "\n".join(lines)

    users = [i for i, (role, _) in enumerate(items) if role == "user"]
    head_end = users[1] + 1 if len(users) > 1 else 1
    head_n = min(head_end, HEAD_MAX_ITEMS)
    tail_start = max(len(items) - TAIL_ITEMS, head_n)
    head, tail = lines[:head_n], lines[tail_start:]

    def build() -> list[str]:
        omitted = tail_start - len(head)
        return head + ([f"[… {omitted} items omitted …]"] if omitted else []) + tail

    out = build()
    while _total(out) > max_chars and len(head) > 1:
        head = head[:-1]
        out = build()
    # still too long: cut the middle out of the longest lines until it fits
    while _total(out) > max_chars:
        i = max(range(len(out)), key=lambda k: len(out[k]))
        keep = max(len(out[i]) // 2, 80)
        shorter = out[i][: keep // 2] + " … " + out[i][-(keep // 2):]
        if len(shorter) >= len(out[i]):
            break
        out[i] = shorter
    return "\n".join(out)
