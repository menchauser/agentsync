"""FastAPI app: recent sessions, search, session pages. Bound to localhost by the service."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from agentsync.config import Settings
from agentsync.db import connect
from agentsync.web import queries, stats
from agentsync.web.drop import set_dropped

HERE = Path(__file__).parent
DAYS_CHOICES = ("1", "3", "7", "30", "90", "all")
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver"]
AGENT_CHOICES = ("all", "claude", "pi", "kimi")
SORT_CHOICES = tuple(queries.SORT_COLUMNS)
DIR_CHOICES = ("asc", "desc")
SEARCH_DAYS = ("1", "3", "7", "30", "365")
STATS_RANGES = ("7", "30", "90")
STATE_LABEL = {"ok": "up to date", "stale": "stale", "never": "never", "failing": "failing",
               "active": "active", "no_prompts": "no prompts"}
AGENT_LABEL = {"claude": "CC", "pi": "pi", "kimi": "Kimi"}
AGENT_CLASS = {"claude": "cc", "pi": "pi", "kimi": "kimi"}
ROLE_LABEL = {"user": "prompt", "assistant": "reply", "summary": "summary", "tool": "tool output",
              "description": "summary"}
COOKIE_AGE = 60 * 60 * 24 * 365


def when(dt: datetime | None, now: datetime) -> str:
    if dt is None:
        return ""
    local, local_now = dt.astimezone(), now.astimezone()
    if local.date() == local_now.date():
        return local.strftime("%H:%M")
    fmt = "%b %-d" if local.year == local_now.year else "%b %-d, %Y"
    return local.strftime(fmt)


def duration(td: timedelta | None) -> str:
    """Compact human-readable length: 3d5h, 1h27m, 12m, <1m."""
    if td is None:
        return ""
    secs = max(int(td.total_seconds()), 0)
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d{h}h" if h else f"{d}d"
    if h:
        return f"{h}h{m}m" if m else f"{h}h"
    return f"{m}m" if m else "<1m"


def filesize(n: int | None) -> str:
    """1024-based size: 1023 B, 1.5 KB, 107 MB."""
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    if unit == "B":
        return f"{n} B"
    return f"{size:.1f} {unit}" if size < 10 else f"{size:.0f} {unit}"


def took(td: timedelta | None) -> str:
    """Cycle duration: 2.4s under a minute, else the compact duration."""
    if td is None:
        return ""
    s = td.total_seconds()
    return f"{s:.1f}s" if s < 60 else duration(td)


def num(n: int | None) -> str:
    return "" if n is None else f"{n:,}".replace(",", " ")


def _pick(request: Request, name: str, allowed: tuple[str, ...], default: str,
          cookie: str | None = None) -> tuple[str, bool]:
    """Return (value, explicit) from query param, else cookie, else default."""
    q = request.query_params.get(name)
    if q in allowed:
        return q, True
    c = request.cookies.get(cookie or name)
    return (c if c in allowed else default), False


def _same_origin(request: Request) -> bool:
    """Refuse browser requests made from other sites; non-browser clients send neither header."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        return False
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).hostname in ALLOWED_HOSTS


def _seen_at(request: Request) -> datetime | None:
    """Last activity shown on the page that posted the drop; ignored when missing or malformed."""
    try:
        at = datetime.fromisoformat(request.query_params.get("at", ""))
    except ValueError:
        return None
    return at if at.tzinfo else None


def create_app(settings: Settings | None = None, conn_factory: Callable | None = None) -> FastAPI:
    settings = settings or Settings()
    factory = conn_factory or (lambda: connect(settings.dsn))
    app = FastAPI(title="agentsync", docs_url=None, redoc_url=None, openapi_url=None)
    # bound to loopback; also refuse foreign Host headers (DNS rebinding)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["when"] = when
    templates.env.filters["duration"] = duration
    templates.env.filters["filesize"] = filesize
    templates.env.filters["num"] = num
    templates.env.filters["took"] = took
    templates.env.filters["ago"] = stats._ago
    # cache-busting token so browsers pick up stylesheet changes after a restart
    static_v = hashlib.sha256((HERE / "static" / "style.css").read_bytes()).hexdigest()[:10]
    templates.env.globals.update(agent_label=AGENT_LABEL, agent_class=AGENT_CLASS, role_label=ROLE_LABEL,
                                 state_label=STATE_LABEL, static_v=static_v)

    def get_conn():
        conn = factory()
        try:
            yield conn
        finally:
            conn.rollback()
            conn.close()

    @app.get("/", response_class=HTMLResponse)
    def recent(request: Request, conn=Depends(get_conn)):
        now = datetime.now(timezone.utc)
        days, days_x = _pick(request, "days", DAYS_CHOICES, "3")
        waiting, waiting_x = _pick(request, "waiting", ("0", "1"), "0")
        group, group_x = _pick(request, "group", ("flat", "project"), "flat")
        agent, agent_x = _pick(request, "agent", AGENT_CHOICES, "all")
        sort, sort_x = _pick(request, "sort", SORT_CHOICES, "updated")
        default_dir = {c: "desc" if d else "asc" for c, (_, d) in queries.SORT_COLUMNS.items()}
        sort_dir, dir_x = _pick(request, "dir", DIR_CHOICES, default_dir[sort])
        if sort_x and not dir_x:  # new column without explicit direction: use its natural one
            sort_dir, dir_x = default_dir[sort], True
        days_n = None if days == "all" else int(days)
        rows = queries.recent_sessions(conn, days_n, waiting == "1", now, None if agent == "all" else agent)
        rows = queries.sort_rows(rows, sort, sort_dir == "desc")
        resp = templates.TemplateResponse(request, "recent.html", {
            "rows": rows, "groups": queries.group_by_project(rows) if group == "project" else None,
            "days": days, "days_n": days_n, "days_choices": DAYS_CHOICES, "waiting": waiting == "1", "group": group,
            "agent": agent, "agent_choices": AGENT_CHOICES, "now": now, "page": "recent",
            "sort": sort, "sort_dir": sort_dir, "default_dir": default_dir})
        for name, value, explicit in (("days", days, days_x), ("waiting", waiting, waiting_x),
                                      ("group", group, group_x), ("agent", agent, agent_x),
                                      ("sort", sort, sort_x), ("dir", sort_dir, dir_x)):
            if explicit:
                resp.set_cookie(name, value, max_age=COOKIE_AGE, samesite="lax")
        return resp

    def search_params(request: Request) -> queries.SearchParams:
        qp = request.query_params
        days = qp.get("days", "")
        submitted = qp.get("f") == "1"
        return queries.SearchParams(
            q=qp.get("q", "").strip(),
            days=int(days) if days in SEARCH_DAYS else None,
            agent=qp.get("agent") if qp.get("agent") in AGENT_LABEL else None,
            project=qp.get("project") or None,
            prompts=("prompts" in qp) if submitted else True,
            replies=("replies" in qp) if submitted else True,
            tools=("tools" in qp) if submitted else False,
            sort="date" if qp.get("sort") == "date" else "relevance")

    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, conn=Depends(get_conn)):
        now = datetime.now(timezone.utc)
        p = search_params(request)
        result = queries.search(conn, p, now) if p.q else None
        qs = request.url.query
        return templates.TemplateResponse(request, "search.html", {
            "p": p, "q": p.q, "result": result, "now": now, "filters": queries.search_filters(conn),
            "search_days": SEARCH_DAYS, "qs": qs})

    @app.get("/search/matches", response_class=HTMLResponse)
    def search_matches(request: Request, session: str, conn=Depends(get_conn)):
        p = search_params(request)
        return templates.TemplateResponse(request, "_matches.html", {
            "snippets": queries.session_matches(conn, session, p), "session_id": session})

    def toggle_drop(request: Request, session_id: str, dropped: bool, conn) -> Response:
        if not _same_origin(request):
            return Response("cross-origin request refused", status_code=403)
        primary = queries.session_redirect(conn, session_id) or session_id
        if not set_dropped(conn, primary, dropped, _seen_at(request)):
            return Response("no such session", status_code=404)
        return RedirectResponse(f"/s/{primary}", status_code=303)

    # the UI's only writes; registered before the GET catch-all for /s/{id}
    @app.post("/s/{session_id:path}/drop")
    def drop(request: Request, session_id: str, conn=Depends(get_conn)):
        return toggle_drop(request, session_id, True, conn)

    @app.post("/s/{session_id:path}/undrop")
    def undrop(request: Request, session_id: str, conn=Depends(get_conn)):
        return toggle_drop(request, session_id, False, conn)

    @app.get("/s/{session_id:path}", response_class=HTMLResponse)
    def session_page(request: Request, session_id: str, conn=Depends(get_conn)):
        primary = queries.session_redirect(conn, session_id)
        if primary:
            qs = request.url.query
            return RedirectResponse(f"/s/{primary}" + (f"?{qs}" if qs else ""), status_code=307)
        detail = queries.session_detail(conn, session_id)
        if detail is None:
            return templates.TemplateResponse(request, "notfound.html", {"session_id": session_id},
                                              status_code=404)
        m = request.query_params.get("m", "")
        return templates.TemplateResponse(request, "session.html", {
            "d": detail, "hit": int(m) if m.isdigit() else None, "now": datetime.now(timezone.utc)})

    @app.get("/stats", response_class=HTMLResponse)
    def stats_page(request: Request, conn=Depends(get_conn)):
        now = datetime.now(timezone.utc)
        rng, rng_x = _pick(request, "range", STATS_RANGES, "30", cookie="stats_range")
        resp = templates.TemplateResponse(request, "stats.html", {
            "page": "stats", "now": now, "range": rng, "ranges": STATS_RANGES,
            "totals": stats.archive_totals(conn),
            "coverage": stats.coverage(conn, now, settings.quiet_minutes),
            "queue": stats.queue(conn, now, settings),
            "failing": stats.failing_sessions(conn, now, settings.quiet_minutes),
            "ingest_problems": stats.ingest_problems(conn, now),
            "runs": stats.run_log(conn),
            "h": stats.health(conn, now, settings),
            "activity": stats.activity(conn, now, int(rng))})
        if rng_x:
            resp.set_cookie("stats_range", rng, max_age=COOKIE_AGE, samesite="lax")
        return resp

    @app.get("/stats/health", response_class=HTMLResponse)
    def stats_health(request: Request, conn=Depends(get_conn)):
        now = datetime.now(timezone.utc)
        return templates.TemplateResponse(request, "_health.html", {
            "now": now, "h": stats.health(conn, now, settings)})

    return app
