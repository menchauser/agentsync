"""Read-side queries for the web pages."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

LATEST_SUMMARY = """
    select distinct on (session_id) session_id, description, summary, waiting_on_user, next_action
    from session_summary order by session_id, created_at desc, id desc
"""
# a drop covers the session's activity up to the moment it was made (aliases: s = session, l = latest)
DROPPED = "coalesce(s.dropped_activity_at >= s.last_activity_at, false)"
WAITING = f"(coalesce(l.waiting_on_user, false) and not {DROPPED})"


def describe(description: str | None, native_title: str | None, first_user_text: str | None) -> str:
    for text in (description, native_title):
        if text and text.strip():
            return text.strip()
    if first_user_text and first_user_text.strip():
        return " ".join(first_user_text.split())[:60]
    return "(untitled)"


@dataclass
class RecentRow:
    id: str
    agents: list[str]
    project: str | None
    last_activity_at: datetime | None
    description: str
    summary: str | None
    waiting: bool
    next_action: str | None
    started_at: datetime | None = None

    @property
    def length(self) -> timedelta | None:
        if self.started_at is None or self.last_activity_at is None:
            return None
        return self.last_activity_at - self.started_at


@dataclass
class ProjectGroup:
    project: str
    rows: list[RecentRow] = field(default_factory=list)
    waiting_count: int = 0


def recent_sessions(conn, days: int | None, waiting_only: bool, now: datetime,
                    agent: str | None = None) -> list[RecentRow]:
    rows = conn.execute(
        f"""
        with latest as ({LATEST_SUMMARY})
        select s.id, s.agent, s.project, s.started_at, s.last_activity_at, s.native_title, s.first_user_text,
               l.description, l.summary, {WAITING} as waiting, l.next_action,
               array(select distinct d.agent from session d where d.duplicate_of = s.id and d.agent <> s.agent)
                 as dup_agents
        from session s left join latest l on l.session_id = s.id
        where s.parent_id is null and s.duplicate_of is null and not s.excluded
          and (%(since)s::timestamptz is null or s.last_activity_at >= %(since)s::timestamptz)
          and (not %(waiting_only)s or {WAITING})
          and (%(agent)s::text is null or s.agent = %(agent)s::text
               or exists (select 1 from session d where d.duplicate_of = s.id and d.agent = %(agent)s::text))
        order by s.last_activity_at desc nulls last
        """, {"since": None if days is None else now - timedelta(days=days), "waiting_only": waiting_only,
                "agent": agent})
    return [RecentRow(
        id=r["id"], agents=[r["agent"], *sorted(r["dup_agents"])], project=r["project"],
        last_activity_at=r["last_activity_at"], started_at=r["started_at"],
        description=describe(r["description"], r["native_title"], r["first_user_text"]),
        summary=r["summary"], waiting=r["waiting"], next_action=r["next_action"]) for r in rows]


# column -> (sort key, default direction is descending); a None key always sorts last
SORT_COLUMNS: dict[str, tuple[Callable[[RecentRow], Any], bool]] = {
    "waiting": (lambda r: r.waiting, True),
    "updated": (lambda r: r.last_activity_at, True),
    "length": (lambda r: r.length, True),
    "agent": (lambda r: ",".join(r.agents), False),
    "project": (lambda r: (r.project or "").casefold(), False),
    "session": (lambda r: r.description.casefold(), False),
}


def sort_rows(rows: list[RecentRow], column: str, desc: bool) -> list[RecentRow]:
    """Sort by a column; ties (and rows without a value) fall back to most recently updated first."""
    key = SORT_COLUMNS[column][0]
    out = sorted(rows, key=lambda r: (r.last_activity_at is None,
                                      -r.last_activity_at.timestamp() if r.last_activity_at else 0))
    known = [r for r in out if key(r) is not None]
    return sorted(known, key=key, reverse=desc) + [r for r in out if key(r) is None]


def group_by_project(rows: list[RecentRow]) -> list[ProjectGroup]:
    """Group rows by project, keeping their order within a group; most recently updated project first."""
    groups: dict[str, ProjectGroup] = {}
    for r in rows:
        g = groups.setdefault(r.project or "(unknown)", ProjectGroup(r.project or "(unknown)"))
        g.rows.append(r)
        g.waiting_count += r.waiting

    def latest(g: ProjectGroup) -> float:
        return max((r.last_activity_at.timestamp() for r in g.rows if r.last_activity_at), default=float("-inf"))
    return sorted(groups.values(), key=latest, reverse=True)


# ---------------------------------------------------------------- search

@dataclass
class SearchParams:
    q: str = ""
    days: int | None = None
    agent: str | None = None
    project: str | None = None
    prompts: bool = True
    replies: bool = True
    tools: bool = False
    sort: str = "relevance"  # relevance | date

    def roles(self) -> list[str]:
        return (["user"] if self.prompts else []) + (["assistant", "summary"] if self.replies else []) \
            + (["tool"] if self.tools else [])


@dataclass
class Snippet:
    message_id: int
    role: str
    html: str


@dataclass
class SessionHit:
    session_id: str
    description: str
    agents: list[str]
    project: str | None
    last_activity_at: datetime | None
    match_count: int
    snippets: list[Snippet] = field(default_factory=list)


@dataclass
class SearchResult:
    total_sessions: int = 0
    total_matches: int = 0
    hits: list[SessionHit] = field(default_factory=list)


SEARCH_LIMIT = 50
_OPERATORS = re.compile(r'["]|(^|\s)-\S|(^|\s)or(\s|$)')

# Root of every session: follow duplicate_of / parent_id up to a top-level primary.
ROOTS_CTE = """
roots_chain as (
    select id, id as cur, 0 as depth, false as via_copy from session
    union all
    select c.id, coalesce(s.duplicate_of, s.parent_id), c.depth + 1, c.via_copy or s.duplicate_of is not null
    from roots_chain c join session s on s.id = c.cur
    where coalesce(s.duplicate_of, s.parent_id) is not null and c.depth < 20
),
roots as (select distinct on (id) id, cur as root, via_copy from roots_chain order by id, depth desc)
"""


def _like_pattern(qn: str) -> str | None:
    if len(qn) < 3 or _OPERATORS.search(qn):
        return None
    return "%" + qn.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _match_rows(conn, p: SearchParams, now: datetime | None, root: str | None, per_root: int | None):
    from agentsync.textnorm import normalize_text
    qn = normalize_text(p.q)
    roles = p.roles()
    if not qn or not roles:
        return []
    params = {"qn": qn, "like": _like_pattern(qn), "roles": roles, "root": root, "per_root": per_root,
              "since": (now - timedelta(days=p.days)) if (p.days and now) else None,
              "agent": p.agent, "project": p.project}
    return conn.execute(
        f"""
        with recursive {ROOTS_CTE},
        q as (select websearch_to_tsquery('simple', %(qn)s) as tsq),
        hits as (
            select m.id, m.session_id, m.role, m.text, ro.root, ro.via_copy, md5(m.text_norm) as h,
                   (m.tsv @@ q.tsq) as fts,
                   case when m.tsv @@ q.tsq then ts_rank(m.tsv, q.tsq) else 0 end as rank
            from message m join roots ro on ro.id = m.session_id, q
            where m.role = any(%(roles)s)
              and (m.tsv @@ q.tsq or (%(like)s::text is not null and m.text_norm ilike %(like)s::text))
              and (%(root)s::text is null or ro.root = %(root)s::text)
            union all
            -- the session's latest description + summary (English; lower() is enough)
            select -l.id, l.session_id, 'description', l.text, ro.root, false, md5(l.text),
                   (to_tsvector('simple', lower(l.text)) @@ q.tsq),
                   case when to_tsvector('simple', lower(l.text)) @@ q.tsq
                        then ts_rank(to_tsvector('simple', lower(l.text)), q.tsq) else 0 end
            from (select distinct on (session_id) id, session_id, description || E'\n' || summary as text
                  from session_summary order by session_id, created_at desc, id desc) l
            join roots ro on ro.id = l.session_id, q
            where (to_tsvector('simple', lower(l.text)) @@ q.tsq
                   or (%(like)s::text is not null and lower(l.text) ilike %(like)s::text))
              and (%(root)s::text is null or ro.root = %(root)s::text)
        ),
        dedup as (
            select distinct on (root, h) * from hits
            order by root, h, via_copy, (session_id = root) desc, fts desc, rank desc, id
        ),
        ranked as (
            select d.*,
                   row_number() over (partition by root order by fts desc, rank desc, via_copy, id) as rn,
                   count(*) over (partition by root) as cnt,
                   max(rank) over (partition by root) as best,
                   bool_or(fts) over (partition by root) as any_fts
            from dedup d
        )
        select r.id, r.role, r.text, r.root, r.cnt, r.best, r.any_fts, s.last_activity_at
        from ranked r join session s on s.id = r.root
        where not s.excluded
          and (%(per_root)s::int is null or r.rn <= %(per_root)s::int)
          and (%(since)s::timestamptz is null or s.last_activity_at >= %(since)s::timestamptz)
          and (%(project)s::text is null or s.project = %(project)s::text)
          and (%(agent)s::text is null or s.agent = %(agent)s::text
               or exists (select 1 from session d where d.duplicate_of = s.id and d.agent = %(agent)s::text))
        order by r.root, r.rn, r.id
        """, params).fetchall()


def session_cards(conn, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = conn.execute(
        f"""
        with latest as ({LATEST_SUMMARY})
        select s.id, s.agent, s.project, s.last_activity_at, s.native_title, s.first_user_text,
               l.description, l.summary, {WAITING} as waiting, l.next_action,
               coalesce(l.waiting_on_user, false) and {DROPPED} as dropped,
               array(select distinct d.agent from session d where d.duplicate_of = s.id and d.agent <> s.agent)
                 as dup_agents
        from session s left join latest l on l.session_id = s.id where s.id = any(%s)
        """, (ids,))
    return {r["id"]: dict(r, agents=[r["agent"], *sorted(r["dup_agents"])],
                          title=describe(r["description"], r["native_title"], r["first_user_text"]))
            for r in rows}


def search(conn, p: SearchParams, now: datetime) -> SearchResult:
    from agentsync.web.snippets import make_snippets
    rows = _match_rows(conn, p, now, None, 2)
    by_root: dict[str, list] = {}
    for r in rows:
        by_root.setdefault(r["root"], []).append(r)
    if p.sort == "date":
        order = sorted(by_root, key=lambda k: by_root[k][0]["last_activity_at"] or datetime.min, reverse=True)
    else:
        order = sorted(by_root, key=lambda k: (not by_root[k][0]["any_fts"], -by_root[k][0]["best"],
                                               -(by_root[k][0]["last_activity_at"] or now).timestamp()))
    res = SearchResult(total_sessions=len(by_root),
                       total_matches=sum(v[0]["cnt"] for v in by_root.values()))
    top = order[:SEARCH_LIMIT]
    cards = session_cards(conn, top)
    for root in top:
        card = cards.get(root, {})
        res.hits.append(SessionHit(
            session_id=root, description=card.get("title", root), agents=card.get("agents", []),
            project=card.get("project"), last_activity_at=card.get("last_activity_at"),
            match_count=by_root[root][0]["cnt"],
            snippets=[Snippet(r["id"], r["role"], make_snippets(r["text"], p.q)[0]) for r in by_root[root]]))
    return res


def session_matches(conn, session_id: str, p: SearchParams) -> list[Snippet]:
    from agentsync.web.snippets import make_snippets
    return [Snippet(r["id"], r["role"], make_snippets(r["text"], p.q)[0])
            for r in _match_rows(conn, p, None, session_id, None)]


def search_filters(conn) -> dict:
    projects = [r["project"] for r in conn.execute(
        "select distinct project from session where parent_id is null and duplicate_of is null "
        "and not excluded and project is not null order by project")]
    return {"projects": projects, "agents": ["claude", "pi", "kimi"]}


# ---------------------------------------------------------------- session page

@dataclass
class SessionDetail:
    id: str
    agent: str
    description: str
    summary: str | None
    waiting: bool
    next_action: str | None
    agents: list[str]
    models: list[str]
    project: str | None
    cwd: str | None
    started_at: datetime | None
    last_activity_at: datetime | None
    source_files: list[str]
    dropped: bool = False  # waiting per summary, but dropped by the user
    items: list[dict] = field(default_factory=list)
    contains: set[int] = field(default_factory=set)  # message ids anywhere inside (for highlight)


def session_redirect(conn, session_id: str) -> str | None:
    row = conn.execute("select duplicate_of from session where id=%s", (session_id,)).fetchone()
    return row["duplicate_of"] if row else None


def session_detail(conn, session_id: str, _depth: int = 0) -> SessionDetail | None:
    card = session_cards(conn, [session_id]).get(session_id)
    if card is None:
        return None
    models = [r["model"] for r in conn.execute(
        "select model from llm_call where session_id=%s and model is not null "
        "group by model order by min(coalesce(ts, 'epoch'::timestamptz))", (session_id,))]
    files = [r["path"] for r in conn.execute(
        "select path from source_file where session_id=%s or session_id in "
        "(select id from session where duplicate_of=%s) order by path", (session_id, session_id))]
    d = SessionDetail(
        id=session_id, agent=card["agent"], description=card["title"], summary=card["summary"],
        waiting=card["waiting"], next_action=card["next_action"], agents=card["agents"], models=models,
        project=card["project"], cwd=conn.execute("select cwd from session where id=%s", (session_id,)).fetchone()["cwd"],
        started_at=conn.execute("select started_at from session where id=%s", (session_id,)).fetchone()["started_at"],
        last_activity_at=card["last_activity_at"], source_files=files, dropped=card["dropped"])

    rows = conn.execute(
        "select 'msg' as kind, id, seq, role, text, ts, model, null as name, false as is_error "
        "from message where session_id=%s "
        "union all select 'tool', id, seq, null, input_summary, ts, null, name, is_error "
        "from tool_call where session_id=%s order by seq", (session_id, session_id)).fetchall()
    pending: list[dict] = []
    for r in rows:
        if r["kind"] == "tool":
            item = {"kind": "tool", "name": r["name"], "input": r["text"], "is_error": r["is_error"],
                    "ts": r["ts"], "output": None}
            pending.append(item)
            d.items.append(item)
        elif r["role"] == "tool" and pending:
            pending.pop(0)["output"] = dict(r)
            d.contains.add(r["id"])
        else:
            d.items.append(dict(r))
            d.contains.add(r["id"])

    if _depth < 5:
        for c in conn.execute("select id, started_at from session where parent_id=%s order by started_at",
                              (session_id,)):
            child = session_detail(conn, c["id"], _depth + 1)
            if child is None:
                continue
            d.contains |= child.contains
            entry = {"kind": "child", "detail": child}
            pos = len(d.items)
            if c["started_at"] is not None:
                spawned = [i for i, it in enumerate(d.items)
                           if it["kind"] == "tool" and it["ts"] is not None and it["ts"] <= c["started_at"]]
                if spawned:
                    pos = spawned[-1] + 1
                    while pos < len(d.items) and d.items[pos]["kind"] == "child":
                        pos += 1
            d.items.insert(pos, entry)
    return d
