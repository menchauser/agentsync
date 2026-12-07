"""Read-side queries for the /stats page: archive totals, summary coverage, queue, problems, activity."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from datetime import date, datetime, timedelta

from agentsync.config import Settings
from agentsync.summarize.state import STATES, SUMMARY_STATUS
from agentsync.summarize.worker import due_sessions
from agentsync.web.queries import LATEST_SUMMARY, describe

AGENTS = ("claude", "pi", "kimi")
PRIMARY = "parent_id is null and duplicate_of is null and not excluded"


@dataclass
class AgentTotals:
    agent: str | None                     # None = total row
    sessions: int = 0                     # primary sessions only
    children: int = 0
    duplicates: int = 0
    excluded: int = 0
    messages: int = 0                     # everything in the archive, incl. children and copies
    tool_calls: int = 0
    files: int = 0
    bytes: int = 0
    raw_records: int = 0
    first_started: datetime | None = None
    last_activity: datetime | None = None


def _min(a, b):
    return b if a is None else a if b is None else min(a, b)


def _max(a, b):
    return b if a is None else a if b is None else max(a, b)


def archive_totals(conn) -> list[AgentTotals]:
    rows = {a: AgentTotals(a) for a in AGENTS}

    def row(agent: str) -> AgentTotals:
        return rows.setdefault(agent, AgentTotals(agent))

    for r in conn.execute(
            f"""select agent,
                  count(*) filter (where {PRIMARY}) as sessions,
                  count(*) filter (where parent_id is not null) as children,
                  count(*) filter (where duplicate_of is not null) as duplicates,
                  count(*) filter (where excluded) as excluded,
                  min(started_at) filter (where {PRIMARY}) as first_started,
                  max(last_activity_at) filter (where {PRIMARY}) as last_activity
               from session group by agent"""):
        t = row(r["agent"])
        for k in ("sessions", "children", "duplicates", "excluded", "first_started", "last_activity"):
            setattr(t, k, r[k])
    for r in conn.execute("select s.agent, count(*) as n from message m join session s on s.id = m.session_id "
                          "group by s.agent"):
        row(r["agent"]).messages = r["n"]
    for r in conn.execute("select s.agent, count(*) as n from tool_call t join session s on s.id = t.session_id "
                          "group by s.agent"):
        row(r["agent"]).tool_calls = r["n"]
    for r in conn.execute("select source, count(*) as n, coalesce(sum(size), 0) as bytes from source_file "
                          "group by source"):
        row(r["source"]).files, row(r["source"]).bytes = r["n"], int(r["bytes"])
    for r in conn.execute("select source, count(*) as n from raw_record group by source"):
        row(r["source"]).raw_records = r["n"]

    total = AgentTotals(None)
    for t in rows.values():
        for f in fields(AgentTotals):
            if f.name == "agent":
                continue
            v = getattr(t, f.name)
            if f.name == "first_started":
                total.first_started = _min(total.first_started, v)
            elif f.name == "last_activity":
                total.last_activity = _max(total.last_activity, v)
            else:
                setattr(total, f.name, getattr(total, f.name) + v)
    return [*rows.values(), total]


@dataclass
class Coverage:
    agent: str | None                     # None = total row
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(STATES, 0))

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def coverage(conn, now: datetime, quiet_minutes: int) -> list[Coverage]:
    rows = {a: Coverage(a) for a in AGENTS}
    total = Coverage(None)
    for r in conn.execute(f"with st as ({SUMMARY_STATUS}) select agent, state, count(*) as n from st "
                          "group by agent, state", {"now": now, "quiet": quiet_minutes}):
        rows.setdefault(r["agent"], Coverage(r["agent"])).counts[r["state"]] = r["n"]
        total.counts[r["state"]] += r["n"]
    return [*rows.values(), total]


@dataclass
class Queue:
    count: int
    eta: timedelta


def queue_eta(count: int, settings: Settings) -> timedelta:
    """Rough time to clear the queue: whole background cycles of summaries_per_pass each."""
    return timedelta(seconds=math.ceil(count / settings.summaries_per_pass) * settings.ingest_interval_s)


def queue(conn, now: datetime, settings: Settings) -> Queue:
    n = len(due_sessions(conn, now, settings.quiet_minutes, None))
    return Queue(n, queue_eta(n, settings))


@dataclass
class FailingSession:
    id: str
    agent: str
    project: str | None
    description: str
    attempts: int
    error: str
    next_try_at: datetime | None


def failing_sessions(conn, now: datetime, quiet_minutes: int) -> list[FailingSession]:
    rows = conn.execute(
        f"""with st as ({SUMMARY_STATUS}), latest as ({LATEST_SUMMARY})
            select st.*, l.description from st left join latest l on l.session_id = st.id
            where st.state = 'failing' order by st.last_activity_at desc""",
        {"now": now, "quiet": quiet_minutes})
    return [FailingSession(
        id=r["id"], agent=r["agent"], project=r["project"],
        description=describe(r["description"], r["native_title"], r["first_user_text"]),
        attempts=r["summary_attempts"], error=r["summary_error"], next_try_at=r["summary_next_try_at"])
        for r in rows]


@dataclass
class Series:
    name: str
    values: list[int]


@dataclass
class Chart:
    title: str
    series: list[Series]                  # stacked bottom-up in this order

    @property
    def max_total(self) -> int:
        days = len(self.series[0].values) if self.series else 0
        return max([sum(s.values[i] for s in self.series) for i in range(days)] + [1])


@dataclass
class Activity:
    days: list[date]                      # local dates, oldest first, ending today
    sessions: Chart
    summaries: Chart
    raw: Chart


def _daily(conn, sql: str, since: datetime, days: list[date], names: tuple[str, ...]) -> list[Series]:
    """Run an hourly (hour, key, n) query and fold it into local-date buckets.

    Hour buckets come from PostgreSQL and are mapped to local dates here, so the server's
    timezone setting doesn't matter; zones with half-hour offsets get slightly fuzzy edges.
    """
    index = {d: i for i, d in enumerate(days)}
    out = {n: [0] * len(days) for n in names}
    for r in conn.execute(sql, {"since": since}):
        i = index.get(r["hour"].astimezone().date())
        if i is not None and r["key"] in out:
            out[r["key"]][i] += r["n"]
    return [Series(n, v) for n, v in out.items()]


def activity(conn, now: datetime, range_days: int) -> Activity:
    today = now.astimezone().date()
    days = [today - timedelta(days=range_days - 1 - i) for i in range(range_days)]
    since = now - timedelta(days=range_days + 1)
    sessions = _daily(conn, f"""
        select date_trunc('hour', started_at) as hour, agent as key, count(*) as n from session
        where {PRIMARY} and started_at >= %(since)s group by 1, 2""", since, days, AGENTS)
    summaries = _daily(conn, """
        select date_trunc('hour', created_at) as hour, 'ok' as key, count(*) as n from session_summary
        where created_at >= %(since)s group by 1, 2
        union all
        select date_trunc('hour', started_at), 'failed', count(*) from summary_attempt
        where not ok and started_at >= %(since)s group by 1, 2""", since, days, ("ok", "failed"))
    raw = _daily(conn, """
        select hour, key, sum(n)::int as n from (
          select date_trunc('hour', ingested_at) as hour, source as key, count(*) as n from raw_record
          where ingested_at >= %(since)s group by 1, 2
          union all
          select date_trunc('hour', captured_at), source, count(*) from raw_file
          where captured_at >= %(since)s group by 1, 2) u
        group by 1, 2""", since, days, AGENTS)
    return Activity(days, Chart("New sessions", sessions), Chart("Summaries", summaries),
                    Chart("Raw records", raw))


# --- ops log -----------------------------------------------------------------------------

@dataclass
class RunRow:
    started_at: datetime
    finished_at: datetime | None
    files: int
    new_lines: int
    snapshots: int
    sessions_rebuilt: int
    summaries_ok: int
    summaries_failed: int
    errors: list[dict]
    idle_before: int = 0                  # idle cycles between this run and the previous busy one

    @property
    def duration(self) -> timedelta | None:
        return None if self.finished_at is None else self.finished_at - self.started_at


def _run_row(r) -> RunRow:
    return RunRow(started_at=r["started_at"], finished_at=r["finished_at"], files=r["files"],
                  new_lines=r["new_lines"], snapshots=r["snapshots"], sessions_rebuilt=r["sessions_rebuilt"],
                  summaries_ok=r["summaries_ok"], summaries_failed=r["summaries_failed"], errors=r["errors"],
                  idle_before=r.get("idle_before", 0))


@dataclass
class Health:
    status: str                           # unknown | ok | warn | down
    reasons: list[str] = field(default_factory=list)
    last_run: RunRow | None = None        # latest finished run
    running_since: datetime | None = None
    last_data: dict[str, datetime | None] = field(default_factory=dict)
    last_summary: datetime | None = None


def _ago(td: timedelta) -> str:
    s = max(int(td.total_seconds()), 0)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{s // size}{unit}"
    return f"{s}s"


def health(conn, now: datetime, settings: Settings) -> Health:
    interval = timedelta(seconds=settings.ingest_interval_s)
    last_data = dict.fromkeys(AGENTS)
    for r in conn.execute("""
            select source, max(ts) as ts from (
              select source, max(ingested_at) as ts from raw_record group by source
              union all
              select source, max(captured_at) from raw_file group by source) u
            group by source"""):
        if r["source"] in last_data:          # skip auxiliary sources such as pi_bridge
            last_data[r["source"]] = r["ts"]
    last_summary = conn.execute("select max(created_at) as ts from session_summary").fetchone()["ts"]
    latest = conn.execute("select * from ingest_run order by started_at desc, id desc limit 1").fetchone()
    h = Health("unknown", last_data=last_data, last_summary=last_summary)
    if latest is None:
        return h
    finished = conn.execute("select * from ingest_run where finished_at is not null "
                            "order by started_at desc, id desc limit 1").fetchone()
    h.last_run = _run_row(finished) if finished else None
    down: list[str] = []
    warn: list[str] = []
    hung_after = max(3 * interval, timedelta(seconds=settings.summary_timeout_s * 3 + 60))
    running = latest["finished_at"] is None
    if running and latest["started_at"] < now - hung_after:
        down.append(f"cycle hung since {latest['started_at'].astimezone():%H:%M} "
                    f"({_ago(now - latest['started_at'])} ago)")
    elif running:
        h.running_since = latest["started_at"]
    if h.last_run:
        errors = h.last_run.errors
        crash = next((e for e in errors if e.get("stage") == "cycle"), None)
        if crash:
            down.append(f"last cycle crashed: {crash.get('message', '')}")
        elif errors:
            warn.append(f"{len(errors)} error{'s' if len(errors) != 1 else ''} in last cycle")
        if not running:
            age = now - h.last_run.finished_at
            if age > 3 * interval:
                down.append(f"no cycle for {_ago(age)}")
            elif age > 2 * interval:
                warn.append(f"last cycle {_ago(age)} ago")
    backoff = conn.execute(
        f"with st as ({SUMMARY_STATUS}) select count(*) as n from st "
        "where state = 'failing' and summary_next_try_at > %(now)s",
        {"now": now, "quiet": settings.quiet_minutes}).fetchone()["n"]
    if backoff:
        warn.append(f"{backoff} session{'s' if backoff != 1 else ''} in summary backoff")
    h.status = "down" if down else "warn" if warn else "ok"
    h.reasons = down + warn
    return h


@dataclass
class RunLog:
    rows: list[RunRow]                    # busy or unfinished runs, newest first
    idle_latest: int                      # idle cycles since the newest busy run


def run_log(conn, limit: int = 20) -> RunLog:
    rows = conn.execute("""
        with busy as (
          select r.*, lead(started_at) over (order by started_at desc, id desc) as prev_started
          from ingest_run r where not idle or finished_at is null)
        select b.*, (select count(*) from ingest_run i
                     where i.idle and i.finished_at is not null and i.started_at < b.started_at
                       and (b.prev_started is null or i.started_at > b.prev_started)) as idle_before
        from busy b order by started_at desc, id desc limit %(limit)s""", {"limit": limit}).fetchall()
    idle_latest = conn.execute("""
        select count(*) as n from ingest_run where idle and finished_at is not null
          and started_at > coalesce((select max(started_at) from ingest_run where not idle or finished_at is null),
                                    '-infinity')""").fetchone()["n"]
    return RunLog([_run_row(r) for r in rows], idle_latest)


@dataclass
class IngestProblem:
    stage: str
    target: str
    message: str
    count: int
    first_seen: datetime
    last_seen: datetime


def ingest_problems(conn, now: datetime, days: int = 7) -> list[IngestProblem]:
    rows = conn.execute("""
        select e->>'stage' as stage, coalesce(e->>'target', '') as target, coalesce(e->>'message', '') as message,
               count(*) as n, min(r.started_at) as first_seen, max(r.started_at) as last_seen
        from ingest_run r cross join jsonb_array_elements(r.errors) e
        where r.started_at >= %(since)s
        group by 1, 2, 3 order by last_seen desc limit 50""", {"since": now - timedelta(days=days)})
    return [IngestProblem(r["stage"], r["target"], r["message"], r["n"], r["first_seen"], r["last_seen"])
            for r in rows]
