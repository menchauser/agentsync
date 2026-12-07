"""Raw -> normalized: load a session's raw records and (re)write its normalized rows."""
from __future__ import annotations

from agentsync.config import Settings
from agentsync.project import project_for_cwd
from agentsync.sources.model import NMessage, ParsedSession
from agentsync.textnorm import cap_text, normalize_text


def load_session_records(conn, session_id: str) -> list[dict]:
    rows = conn.execute(
        "select distinct on (r.file_path, r.line_no) r.data "
        "from raw_record r join source_file f on f.path = r.file_path "
        "where f.session_id = %s "
        "order by r.file_path, r.line_no, r.id desc", (session_id,))
    return [r["data"] for r in rows if r["data"] is not None]


def latest_snapshot(conn, path: str) -> str | None:
    row = conn.execute(
        "select content from raw_file where path=%s order by captured_at desc, id desc limit 1",
        (path,)).fetchone()
    return row["content"] if row else None


def write_session(conn, p: ParsedSession, settings: Settings) -> None:
    stamps = [i.ts for i in p.items if i.ts] + [c.ts for c in p.llm_calls if c.ts]
    first_user = next((i.text for i in p.items if isinstance(i, NMessage) and i.role == "user"), None)
    excluded = bool(p.cwd) and (p.cwd + "/").startswith(str(settings.summarizer_cwd) + "/")
    conn.execute(
        "insert into session(id, agent, native_id, parent_id, cwd, project, git_branch, entrypoint, "
        "native_title, first_user_text, started_at, last_activity_at, excluded) "
        "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do update set "
        "agent=excluded.agent, native_id=excluded.native_id, parent_id=excluded.parent_id, cwd=excluded.cwd, "
        "project=excluded.project, git_branch=excluded.git_branch, entrypoint=excluded.entrypoint, "
        "native_title=excluded.native_title, first_user_text=excluded.first_user_text, "
        "started_at=excluded.started_at, last_activity_at=excluded.last_activity_at, excluded=excluded.excluded",
        (p.id, p.agent, p.native_id, p.parent_id, p.cwd, project_for_cwd(p.cwd, p.agent, projects_dir=settings.projects_dir), p.git_branch,
         p.entrypoint, p.native_title, first_user[:2000] if first_user else None,
         min(stamps) if stamps else None, max(stamps) if stamps else None, excluded))
    for table in ("message", "tool_call", "llm_call"):
        conn.execute(f"delete from {table} where session_id=%s", (p.id,))
    msgs, tools = [], []
    for seq, item in enumerate(p.items):
        if isinstance(item, NMessage):
            msgs.append((p.id, seq, item.native_id, item.parent_native_id, item.role, item.ts, item.model,
                         cap_text(item.text, 100_000), normalize_text(cap_text(item.text, 200_000))))
        else:
            tools.append((p.id, seq, item.ts, item.name, item.input_summary, item.is_error))
    with conn.cursor() as cur:
        if msgs:
            cur.executemany(
                "insert into message(session_id, seq, native_id, parent_native_id, role, ts, model, text, text_norm) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,%s)", msgs)
        if tools:
            cur.executemany(
                "insert into tool_call(session_id, seq, ts, name, input_summary, is_error) "
                "values (%s,%s,%s,%s,%s,%s)", tools)
        if p.llm_calls:
            cur.executemany(
                "insert into llm_call(session_id, ts, provider, model, input_tokens, output_tokens, "
                "cache_read_tokens, cache_write_tokens, cost_usd, duration_ms) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(p.id, c.ts, c.provider, c.model, c.input_tokens, c.output_tokens, c.cache_read_tokens,
                  c.cache_write_tokens, c.cost_usd, c.duration_ms) for c in p.llm_calls])
