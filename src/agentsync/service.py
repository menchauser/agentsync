"""Long-running service: web UI on localhost plus the ingest + summarize loop."""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from datetime import datetime, timezone

import uvicorn

from agentsync import opslog
from agentsync.config import Settings
from agentsync.db import connect, migrate
from agentsync.ingest.run import IngestStats, ingest_error, ingest_once
from agentsync.summarize.worker import summarize_pass
from agentsync.web.app import create_app

log = logging.getLogger("agentsync.service")
HOST = "127.0.0.1"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_cycle(conn, settings: Settings, *, summarize: bool = True, runner=subprocess.run, sleep=time.sleep,
              clock=_utcnow) -> IngestStats:
    """One ingest (+ summary) cycle, recorded in ingest_run even if it crashes."""
    started = clock()
    run_id = opslog.start_run(conn, started)
    stats = IngestStats()
    ok = failed = 0
    try:
        stats = ingest_once(conn, settings)
        if stats.new_lines or stats.sessions_rebuilt or stats.errors:
            log.info("ingest: %s", stats)
        if summarize:
            done = summarize_pass(conn, settings, clock(), runner=runner, max_items=settings.summaries_per_pass,
                                  sleep=sleep)
            if done:
                log.info("summarized %d sessions", done)
    except Exception as e:
        conn.rollback()
        stats.errors.append(ingest_error("cycle", "", e))
        raise
    finally:
        try:
            if summarize:
                ok, failed = opslog.attempt_counts(conn, started)
            opslog.finish_run(conn, run_id, clock(), stats, ok, failed)
            opslog.prune_idle_runs(conn, clock())
        except Exception:
            conn.rollback()
            log.exception("could not record ingest run")
    return stats


def one_cycle(settings: Settings) -> None:
    conn = connect(settings.dsn)
    try:
        run_cycle(conn, settings)
    finally:
        conn.close()


def background_loop(settings: Settings, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            one_cycle(settings)
        except Exception:
            log.exception("background cycle failed")
        stop.wait(settings.ingest_interval_s)


def start_background(settings: Settings) -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=background_loop, args=(settings, stop), name="agentsync-bg", daemon=True).start()
    return stop


def serve(settings: Settings) -> None:
    conn = connect(settings.dsn)
    try:
        applied = migrate(conn)
        if applied:
            log.info("applied migrations: %s", applied)
    finally:
        conn.close()
    start_background(settings)
    uvicorn.run(create_app(settings), host=HOST, port=settings.port, log_level="warning")
