"""Pick sessions that need a (re)summary and summarize them one by one."""
from __future__ import annotations

import logging
import subprocess
import time
from datetime import datetime, timedelta, timezone

from agentsync.config import Settings
from agentsync.opslog import record_attempt
from agentsync.summarize.claude_cli import PROMPT_VERSION, SummarizerError, run_summary
from agentsync.summarize.condense import condense
from agentsync.summarize.state import SUMMARY_STATUS

log = logging.getLogger("agentsync.summarize")
RECENT = timedelta(days=3)
BACKFILL_PAUSE_S = 30
MAX_CONSECUTIVE_FAILURES = 3


def due_sessions(conn, now: datetime, quiet_minutes: int, limit: int | None) -> list[str]:
    """Sessions to (re)summarize, recent ones first. limit=None means all."""
    rows = conn.execute(
        f"""
        with st as ({SUMMARY_STATUS})
        select id from st where due
        order by (last_activity_at >= %(recent)s) desc, last_activity_at desc
        limit %(limit)s
        """, {"now": now, "quiet": quiet_minutes, "recent": now - RECENT, "limit": limit})
    return [r["id"] for r in rows]


def summarize_session(conn, session_id: str, settings: Settings, runner=subprocess.run,
                      now: datetime | None = None, clock=time.monotonic) -> bool:
    now = now or datetime.now(timezone.utc)
    row = conn.execute("select last_activity_at, summary_attempts from session where id=%s",
                       (session_id,)).fetchone()
    if row is None:
        return False
    transcript = condense(conn, session_id)
    t0 = clock()
    try:
        result = run_summary(transcript, settings, runner=runner)
    except SummarizerError as e:
        attempts = row["summary_attempts"] + 1
        record_attempt(conn, session_id=session_id, started_at=now, duration_ms=round((clock() - t0) * 1000),
                       ok=False, input_chars=len(transcript), error_kind=e.kind, error=str(e))
        conn.execute(
            "update session set summary_attempts=%s, summary_error=%s, summary_next_try_at=%s where id=%s",
            (attempts, str(e), now + timedelta(minutes=min(2 ** attempts, 360)), session_id))
        conn.commit()
        log.warning("summary failed for %s: %s", session_id, e)
        return False
    record_attempt(conn, session_id=session_id, started_at=now, duration_ms=round((clock() - t0) * 1000),
                   ok=True, input_chars=len(transcript), cost_usd=result.cost_usd,
                   input_tokens=result.input_tokens, output_tokens=result.output_tokens)
    conn.execute(
        "insert into session_summary(session_id, description, summary, waiting_on_user, next_action, "
        "model, prompt_version, covers_until) values (%s,%s,%s,%s,%s,%s,%s,%s)",
        (session_id, result.description, result.summary, result.waiting_on_user, result.next_action,
         result.model or settings.summary_model, PROMPT_VERSION, row["last_activity_at"]))
    conn.execute("update session set summary_attempts=0, summary_error=null, summary_next_try_at=null "
                 "where id=%s", (session_id,))
    conn.commit()
    log.info("summarized %s: %s", session_id, result.description)
    return True


def summarize_pass(conn, settings: Settings, now: datetime, runner=subprocess.run, max_items: int = 20,
                   sleep=time.sleep) -> int:
    done = failures = 0
    first = True
    for sid in due_sessions(conn, now, settings.quiet_minutes, max_items):
        last = conn.execute("select last_activity_at from session where id=%s", (sid,)).fetchone()
        backfill = last and last["last_activity_at"] < now - RECENT
        if backfill and not first:
            sleep(BACKFILL_PAUSE_S)
        first = False
        if summarize_session(conn, sid, settings, runner=runner, now=now):
            done += 1
            failures = 0
        else:
            failures += 1
            if failures >= MAX_CONSECUTIVE_FAILURES:
                log.warning("stopping summary pass after %d consecutive failures", failures)
                break
    return done
