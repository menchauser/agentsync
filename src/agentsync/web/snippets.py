"""Highlighted text windows around search matches (accent/case-insensitive)."""
from __future__ import annotations

import re
from html import escape

from agentsync.textnorm import normalize_text

_WORD = re.compile(r"\w+", re.U)
_TOKEN = re.compile(r'-?"[^"]*"?|\S+')
_BLANK_LINES = re.compile(r"\n\s*\n")


def query_terms(q: str) -> list[str]:
    """Positive search terms of a websearch-style query, normalized."""
    terms: list[str] = []
    for tok in _TOKEN.findall(q):
        if tok.startswith("-"):
            continue
        for w in _WORD.findall(normalize_text(tok)):
            if w != "or":
                terms.append(w)
    return terms


def _windows(text: str, spans: list[tuple[int, int]], width: int, max_snippets: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if out and s < out[-1][1]:
            continue
        start = max(0, s - width // 2)
        end = min(len(text), max(e, start + width))
        # snap to word boundaries
        if start > 0:
            sp = text.find(" ", start)
            start = sp + 1 if 0 <= sp < s else start
        if end < len(text):
            sp = text.rfind(" ", e, end)
            end = sp if sp > e else end
        out.append((start, end))
        if len(out) >= max_snippets:
            break
    return out


def make_snippets(text: str, q: str, width: int = 180, max_snippets: int = 1) -> list[str]:
    terms = query_terms(q)
    spans = [(m.start(), m.end()) for m in _WORD.finditer(text)
             if terms and any(t in normalize_text(m.group()) for t in terms)]
    if not spans:
        head = text[:width]
        return [escape(head) + ("…" if len(text) > width else "")]
    snippets = []
    for start, end in _windows(text, spans, width, max_snippets):
        parts, pos = [], start
        for s, e in spans:
            if s < start or e > end:
                continue
            parts.append(escape(text[pos:s]))
            parts.append(f"<mark>{escape(text[s:e])}</mark>")
            pos = e
        parts.append(escape(text[pos:end]))
        body = _BLANK_LINES.sub("\n", "".join(parts).strip())
        snippets.append(("…" if start > 0 else "") + body + ("…" if end < len(text) else ""))
    return snippets
