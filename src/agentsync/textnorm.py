"""Text normalization for accent- and case-insensitive search."""
from __future__ import annotations

import re
import unicodedata

_WS = re.compile(r"\s+")


def normalize_text(s: str) -> str:
    """NFKD, drop combining marks, casefold, collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", s)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _WS.sub(" ", stripped.casefold()).strip()


def cap_text(s: str, limit: int = 200_000) -> str:
    if len(s) <= limit:
        return s
    return s[:limit] + f" […truncated {len(s) - limit} chars]"
