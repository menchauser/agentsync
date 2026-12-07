"""Operational log for the /stats page: summary attempts and ingest cycles.

These tables are not derived from raw data; `agentsync rebuild` leaves them alone.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from psycopg.types.json import Jsonb

from agentsync.summarize.claude_cli import PROMPT_VERSION

if TYPE_CHECKING:
    from agentsync.ingest.run import IngestStats

MAX_ERRORS = 50
IDLE_RETENTION = timedelta(days=7)


def record_attempt(conn, *, session_id: str, started_at: datetime, duration_ms: int, ok: bool,
                   input_chars: int, error_kind: str | None = None, error: str | None = None,
                   cost_usd: float | None = None, input_tokens: int | None = None,
                   output_tokens: int | None = None, prompt_version: str = PROMPT_VERSION) -> None:
    """Insert one summary_attempt row; the caller commits."""
    conn.execute(
        "insert into summary_attempt(session_id, started_at, duration_ms, ok, error_kind, error, input_chars, "
        "cost_usd, input_tokens, output_tokens, prompt_version) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (session_id, started_at, duration_ms, ok, error_kind, error, input_chars, cost_usd, input_tokens,
         output_tokens, prompt_version))


def attempt_counts(conn, since: datetime) -> tuple[int, int]:
    """(ok, failed) summary attempts started at or after `since`."""
    r = conn.execute("select count(*) filter (where ok) as ok, count(*) filter (where not ok) as failed "
                     "from summary_attempt where started_at >= %s", (since,)).fetchone()
    return r["ok"], r["failed"]


def start_run(conn, started_at: datetime) -> int:
    run_id = conn.execute("insert into ingest_run(started_at) values (%s) returning id",
                          (started_at,)).fetchone()["id"]
    conn.commit()
    return run_id


def finish_run(conn, run_id: int, finished_at: datetime, stats: IngestStats, summaries_ok: int,
               summaries_failed: int) -> None:
    errors = [asdict(e) for e in stats.errors[:MAX_ERRORS]]
    conn.execute(
        "update ingest_run set finished_at=%s, files=%s, new_lines=%s, snapshots=%s, sessions_rebuilt=%s, "
        "summaries_ok=%s, summaries_failed=%s, errors=%s where id=%s",
        (finished_at, stats.files, stats.new_lines, stats.snapshots, stats.sessions_rebuilt, summaries_ok,
         summaries_failed, Jsonb(errors), run_id))
    conn.commit()


def prune_idle_runs(conn, now: datetime) -> int:
    """Drop idle cycles older than IDLE_RETENTION; busy cycles are kept for good."""
    n = conn.execute("delete from ingest_run where idle and started_at < %s",
                     (now - IDLE_RETENTION,)).rowcount
    conn.commit()
    return n
