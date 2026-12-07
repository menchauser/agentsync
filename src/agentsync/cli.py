"""Command line: serve | ingest [--once] | rebuild | summarize <session_id> | migrate."""
from __future__ import annotations

import argparse
import logging
import sys
import threading
from dataclasses import replace

from agentsync.config import Settings


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentsync", description="Local index of coding-agent sessions.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="web UI on 127.0.0.1 plus background ingest and summaries")
    ing = sub.add_parser("ingest", help="read new session data")
    ing.add_argument("--once", action="store_true", help="one pass, then exit")
    sub.add_parser("rebuild", help="re-derive normalized tables from raw records")
    summ = sub.add_parser("summarize", help="summarize one session now")
    summ.add_argument("session_id")
    summ.add_argument("--model", help="model name to pass to the summarizer")
    sub.add_parser("migrate", help="apply database migrations")
    return p


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = settings or Settings()

    from agentsync import service
    from agentsync.db import connect, migrate

    if args.cmd == "serve":
        service.serve(settings)
        return 0
    if args.cmd == "ingest" and not args.once:
        service.background_loop(settings, threading.Event())
        return 0

    conn = connect(settings.dsn)
    try:
        migrate(conn)
        if args.cmd == "migrate":
            print("migrations up to date")
        elif args.cmd == "ingest":
            print(service.run_cycle(conn, settings, summarize=False))
        elif args.cmd == "rebuild":
            from agentsync.ingest.run import rebuild
            print(f"rebuilt {rebuild(conn, settings)} sessions")
        elif args.cmd == "summarize":
            from agentsync.summarize.worker import summarize_session
            if args.model is not None:
                try:
                    settings = replace(settings, summary_model=args.model)
                except ValueError as e:
                    print(f"invalid --model: {e}", file=sys.stderr)
                    return 2
            if not summarize_session(conn, args.session_id, settings):
                print(f"could not summarize {args.session_id}", file=sys.stderr)
                return 1
            row = conn.execute("select description, waiting_on_user, next_action from session_summary "
                               "where session_id=%s order by id desc limit 1", (args.session_id,)).fetchone()
            print(f"{row['description']} | waiting={row['waiting_on_user']} | {row['next_action'] or ''}")
    finally:
        conn.close()
    return 0
