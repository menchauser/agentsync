"""One ingest pass over all sources, and full rebuild from raw."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from agentsync.config import Settings
from agentsync.ingest.dedup import link_duplicates
from agentsync.ingest.reader import read_new_lines, snapshot_file
from agentsync.ingest.store import latest_snapshot, load_session_records, write_session
from agentsync.sources.claude import discover_claude, parse_claude
from agentsync.sources.kimi import discover_kimi, parse_kimi
from agentsync.sources.model import ParsedSession
from agentsync.sources.pi import artifact_parent, discover_pi, parse_pi

log = logging.getLogger("agentsync.ingest")
TITLES_NAME = "conversation-titles.json"


@dataclass
class IngestError:
    stage: str      # read | snapshot | rebuild | dedup | cycle
    target: str     # file path or session id; "" for dedup/cycle
    message: str


def ingest_error(stage: str, target: str, e: BaseException) -> IngestError:
    return IngestError(stage, target, f"{type(e).__name__}: {e}"[:500])


@dataclass
class IngestStats:
    files: int = 0
    new_lines: int = 0
    snapshots: int = 0
    sessions_rebuilt: int = 0
    errors: list[IngestError] = field(default_factory=list)


def _json(text: str | None):
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _source_paths(conn, session_id: str) -> list[str]:
    return [r["path"] for r in conn.execute(
        "select path from source_file where session_id=%s order by path", (session_id,))]


def parse_session(conn, session_id: str) -> ParsedSession:
    records = load_session_records(conn, session_id)
    agent = session_id.split(":", 1)[0]
    if agent == "claude":
        known = {r["native_id"] for r in conn.execute(
            "select distinct split_part(substr(session_id, 8), '/', 1) as native_id from source_file "
            "where session_id like 'claude:%%'")}
        return parse_claude(session_id, records, known_sessions=known)
    if agent == "pi":
        parent = None
        if session_id.startswith("pi:artifact/"):
            for path in _source_paths(conn, session_id):
                meta = path.removesuffix("_transcript.jsonl") + "_meta.json"
                parent = artifact_parent(_json(latest_snapshot(conn, meta)))
        return parse_pi(session_id, records, parent_id=parent)
    if agent == "kimi":
        state = None
        for path in _source_paths(conn, session_id):
            conv_dir = Path(path).parent.parent.parent
            state = _json(latest_snapshot(conn, str(conv_dir / "state.json")))
        row = conn.execute(
            "select content from raw_file where path like %s order by captured_at desc, id desc limit 1",
            ("%/" + TITLES_NAME,)).fetchone()
        return parse_kimi(session_id, records, state, _json(row["content"]) if row else None)
    raise ValueError(f"unknown agent in {session_id}")


def _rebuild_sessions(conn, settings: Settings, ids, errors: list[IngestError] | None = None) -> int:
    done = 0
    for sid in sorted(ids):
        try:
            write_session(conn, parse_session(conn, sid), settings)
            conn.commit()
            done += 1
        except Exception as e:
            conn.rollback()
            log.exception("failed to rebuild session %s", sid)
            if errors is not None:
                errors.append(ingest_error("rebuild", sid, e))
    return done


def _link(conn, errors: list[IngestError] | None = None) -> None:
    try:
        link_duplicates(conn)
        conn.commit()
    except Exception as e:
        conn.rollback()
        log.exception("duplicate linking failed")
        if errors is not None:
            errors.append(ingest_error("dedup", "", e))


def ingest_once(conn, settings: Settings) -> IngestStats:
    roots = settings.roots
    specs = discover_claude(roots) + discover_pi(roots) + discover_kimi(roots)
    stats = IngestStats(files=len(specs))
    touched: set[str] = set()
    titles_changed = False
    for spec in specs:
        try:
            if spec.kind == "lines":
                n = read_new_lines(conn, spec.source, spec.path, spec.session_id)
                stats.new_lines += n
                if n and spec.session_id:
                    touched.add(spec.session_id)
            elif snapshot_file(conn, spec.source, spec.path):
                stats.snapshots += 1
                if spec.session_id:
                    touched.add(spec.session_id)
                if spec.path.name == TITLES_NAME:
                    titles_changed = True
            conn.commit()
        except Exception as e:
            conn.rollback()
            log.exception("failed to read %s", spec.path)
            stats.errors.append(ingest_error("read" if spec.kind == "lines" else "snapshot", str(spec.path), e))
    if titles_changed:
        touched |= {r["session_id"] for r in conn.execute(
            "select session_id from source_file where session_id like 'kimi:%%'")}
    # sessions whose files were read but never normalized (e.g. an earlier failure)
    touched |= {r["session_id"] for r in conn.execute(
        "select distinct f.session_id from source_file f left join session s on s.id = f.session_id "
        "where f.session_id is not null and s.id is null")}
    stats.sessions_rebuilt = _rebuild_sessions(conn, settings, touched, stats.errors)
    _link(conn, stats.errors)
    return stats


def rebuild(conn, settings: Settings) -> int:
    ids = [r["session_id"] for r in conn.execute(
        "select distinct session_id from source_file where session_id is not null")]
    n = _rebuild_sessions(conn, settings, ids)
    _link(conn)
    return n
