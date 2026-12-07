"""The web UI's only write: drop a waiting session (or undo the drop)."""
from __future__ import annotations

from datetime import datetime


def set_dropped(conn, session_id: str, dropped: bool, seen_at: datetime | None = None) -> bool:
    """Drop covers the session's activity so far; later activity cancels it. False if no such session.

    seen_at: the last activity the user saw on the page; a drop never covers activity after it.
    """
    cur = conn.execute(
        "update session set dropped_activity_at = "
        "case when %s then least(last_activity_at, %s::timestamptz) end where id = %s",
        (dropped, seen_at, session_id))
    conn.commit()
    return cur.rowcount == 1
