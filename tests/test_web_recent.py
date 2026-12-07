from datetime import datetime, timedelta, timezone

from helpers import add_session

from agentsync.web.app import duration
from agentsync.web.queries import RecentRow, group_by_project, recent_sessions, sort_rows

NOW = datetime.now(timezone.utc)


def test_recent_lists_primaries_only(client, db):
    add_session(db, "pi:main", NOW - timedelta(hours=1), summary={"description": "Main work here"})
    add_session(db, "claude:copy", NOW - timedelta(hours=1), dup="pi:main", title="Copy title")
    add_session(db, "pi:main/r/run-0", NOW - timedelta(hours=1), parent="pi:main", title="Child title")
    add_session(db, "claude:summ", NOW - timedelta(hours=1), excluded=True, title="Summarizer run")
    r = client.get("/")
    assert r.status_code == 200 and "Main work here" in r.text
    for hidden in ("Copy title", "Child title", "Summarizer run"):
        assert hidden not in r.text


def test_recent_range_and_waiting_filter(client, db):
    add_session(db, "pi:old", NOW - timedelta(days=4), title="Four days old")
    add_session(db, "pi:w", NOW - timedelta(hours=2),
                summary={"description": "Waiting one", "waiting": True, "next_action": "Pick a format"})
    add_session(db, "pi:nw", NOW - timedelta(hours=3), summary={"description": "Finished one"})
    assert "Four days old" not in client.get("/?days=3").text
    assert "Four days old" in client.get("/?days=7").text
    r = client.get("/?days=7&waiting=1").text
    assert "Waiting one" in r and "Pick a format" in r and "Finished one" not in r


def test_description_fallbacks(db):
    t = NOW - timedelta(hours=1)
    add_session(db, "pi:a", t, title="Native", summary={"description": "From summary"})
    add_session(db, "pi:b", t, title="Native title")
    add_session(db, "pi:c", t, first="x" * 100)
    add_session(db, "pi:d", t)
    rows = {r.id: r.description for r in recent_sessions(db, 3, False, NOW)}
    assert rows == {"pi:a": "From summary", "pi:b": "Native title", "pi:c": "x" * 60, "pi:d": "(untitled)"}


def _row(id, project, hours, waiting, length_h=0.5, agent="pi"):
    last = NOW - timedelta(hours=hours)
    return RecentRow(id=id, agents=[agent], project=project, last_activity_at=last,
                     description=id, summary=None, waiting=waiting, next_action=None,
                     started_at=last - timedelta(hours=length_h))


def test_group_by_project_order():
    rows = [_row("a1", "A", 1, False), _row("b1", "B", 2, False), _row("b2", "B", 3, True), _row("a2", "A", 4, False)]
    groups = group_by_project(rows)
    assert [g.project for g in groups] == ["A", "B"]           # most recently updated project first
    assert [r.id for r in groups[1].rows] == ["b1", "b2"]       # input order kept inside a group
    assert groups[1].waiting_count == 1 and [r.id for r in groups[0].rows] == ["a1", "a2"]


def test_group_order_independent_of_row_sort():
    rows = [_row("a1", "A", 1, False, length_h=1), _row("b1", "B", 2, False, length_h=9),
            _row("a2", "A", 4, False, length_h=5)]
    groups = group_by_project(sort_rows(rows, "length", desc=True))
    assert [g.project for g in groups] == ["A", "B"]
    assert [r.id for r in groups[0].rows] == ["a2", "a1"]


def test_sort_rows():
    rows = [_row("x", "Q", 1, False, length_h=2, agent="pi"), _row("y", "P", 2, True, length_h=5, agent="kimi"),
            _row("z", "R", 3, False, length_h=1, agent="claude")]
    ids = lambda col, desc: [r.id for r in sort_rows(rows, col, desc)]
    assert ids("updated", True) == ["x", "y", "z"] and ids("updated", False) == ["z", "y", "x"]
    assert ids("length", True) == ["y", "x", "z"] and ids("length", False) == ["z", "x", "y"]
    assert ids("project", False) == ["y", "x", "z"]
    assert ids("agent", False) == ["z", "y", "x"]
    assert ids("session", True) == ["z", "y", "x"]
    assert ids("waiting", True) == ["y", "x", "z"]          # ties fall back to most recently updated


def test_sort_rows_missing_values_last():
    a, b = _row("a", "A", 1, False), _row("b", "B", 2, False)
    b.started_at = None
    assert [r.id for r in sort_rows([b, a], "length", False)] == ["a", "b"]
    assert [r.id for r in sort_rows([b, a], "length", True)] == ["a", "b"]


def test_duration_format():
    assert duration(None) == ""
    assert duration(timedelta(seconds=20)) == "<1m"
    assert duration(timedelta(minutes=12, seconds=59)) == "12m"
    assert duration(timedelta(hours=1, minutes=27)) == "1h27m"
    assert duration(timedelta(hours=2)) == "2h"
    assert duration(timedelta(days=3, hours=5, minutes=40)) == "3d5h"
    assert duration(timedelta(days=2)) == "2d"


def test_length_column_and_default_order(client, db):
    add_session(db, "pi:old", NOW - timedelta(hours=5), title="Older one")
    add_session(db, "pi:new", NOW - timedelta(hours=1), title="Newer one")
    r = client.get("/").text
    assert r.index("Newer one") < r.index("Older one")
    assert '<col class="c-len">' in r and ">30m</td>" in r      # add_session spans 30 minutes
    assert 'href="/?sort=updated&amp;dir=asc"' in r              # clicking active column flips it
    assert 'href="/?sort=length&amp;dir=desc"' in r and 'href="/?sort=session&amp;dir=asc"' in r


def test_sort_by_column_click_and_remembered(client, db):
    add_session(db, "pi:a", NOW - timedelta(hours=1), title="Alpha")
    add_session(db, "pi:b", NOW - timedelta(hours=2), title="Bravo")
    db.execute("update session set started_at = last_activity_at - interval '3 days' where id='pi:b'"); db.commit()
    r = client.get("/?sort=length").text                       # natural direction for length: longest first
    assert r.index("Bravo") < r.index("Alpha") and "3d" in r
    assert 'href="/?sort=length&amp;dir=asc"' in r
    assert client.get("/").text.index("Bravo") < client.get("/").text.index("Alpha")   # remembered
    r = client.get("/?sort=session&dir=desc").text
    assert r.index("Bravo") < r.index("Alpha")
    r = client.get("/?sort=bogus&dir=sideways")                # invalid → remembered values
    assert r.status_code == 200 and r.text.index("Bravo") < r.text.index("Alpha")


def test_project_view_sorts_within_projects(client, db):
    add_session(db, "pi:a1", NOW - timedelta(hours=1), project="Proj-A", title="A newest")
    add_session(db, "pi:a2", NOW - timedelta(hours=5), project="Proj-A", title="A long",
                summary={"description": "A long", "waiting": True, "next_action": "x"})
    add_session(db, "pi:b1", NOW - timedelta(hours=2), project="Proj-B", title="B only")
    db.execute("update session set started_at = last_activity_at - interval '2 days' where id='pi:a2'"); db.commit()
    r = client.get("/?group=project&sort=updated").text
    assert r.index("Proj-A") < r.index("Proj-B") and r.index("A newest") < r.index("A long")
    r = client.get("/?group=project&sort=length").text
    assert r.index("Proj-A") < r.index("Proj-B")                # projects stay ordered by last update
    assert r.index("A long") < r.index("A newest") < r.index("B only")


def test_group_switch_remembered(client, db):
    client.get("/?group=project"); r = client.get("/")
    assert 'data-group="project"' in r.text
    client.get("/?group=flat"); assert 'data-group="flat"' in client.get("/").text


def test_days_remembered_and_invalid_ignored(client, db):
    add_session(db, "pi:old", NOW - timedelta(days=4), title="Four days old")
    client.get("/?days=7")
    assert "Four days old" in client.get("/").text
    assert client.get("/?days=abc").status_code == 200


def test_agent_chips_for_merged(client, db):
    add_session(db, "pi:main", NOW - timedelta(hours=1), title="Merged work")
    add_session(db, "claude:copy", NOW - timedelta(hours=1), dup="pi:main")
    rows = recent_sessions(db, 3, False, NOW)
    assert rows[0].agents == ["pi", "claude"]
    r = client.get("/").text
    assert 'class="chip pi"' in r and 'class="chip cc"' in r


def test_project_mode_renders_groups(client, db):
    add_session(db, "pi:w", NOW - timedelta(hours=2), project="croatian-language",
                summary={"description": "Waiting one", "waiting": True, "next_action": "Pick"})
    r = client.get("/?group=project").text
    assert "croatian-language" in r and "1 waiting" in r


def test_foreign_host_rejected(client, db):
    # DNS-rebinding guard: only loopback host names are served
    assert client.get("/", headers={"host": "evil.example.com"}).status_code == 400
    assert client.get("/", headers={"host": "127.0.0.1:8780"}).status_code == 200
    assert client.get("/", headers={"host": "localhost:8780"}).status_code == 200


def test_sessions_table_has_fixed_columns(client, db):
    add_session(db, "pi:a", NOW - timedelta(hours=1), title="A", project="some/very/long/project-name")
    flat = client.get("/?group=flat").text
    assert '<col class="c-dot">' in flat and '<col class="c-project">' in flat and '<col class="c-title">' in flat
    assert 'title="some/very/long/project-name"' in flat
    grouped = client.get("/?group=project").text
    assert '<col class="c-agents">' in grouped and '<col class="c-project">' not in grouped
    css = client.get("/static/style.css").text
    assert "table-layout:fixed" in css


def test_recent_range_90_and_all(client, db):
    add_session(db, "pi:m", NOW - timedelta(days=40), title="Forty days old")
    add_session(db, "pi:y", NOW - timedelta(days=200), title="Two hundred days old")
    r30, r90, rall = (client.get(f"/?days={d}").text for d in ("30", "90", "all"))
    assert "Forty days old" not in r30
    assert "Forty days old" in r90 and "Two hundred days old" not in r90
    assert "Forty days old" in rall and "Two hundred days old" in rall
    assert ">90d<" in rall and ">All<" in rall


def test_all_range_remembered(client, db):
    add_session(db, "pi:y", NOW - timedelta(days=200), title="Two hundred days old")
    client.get("/?days=all")
    assert "Two hundred days old" in client.get("/").text


def test_recent_sessions_without_lower_bound(db):
    add_session(db, "pi:y", NOW - timedelta(days=900))
    assert [r.id for r in recent_sessions(db, None, False, NOW)] == ["pi:y"]


def test_empty_message_for_all_range(client, db):
    assert "No sessions waiting on you." in client.get("/?days=all&waiting=1").text


def _titles(html):
    return {t for t in ("Merged work", "CC solo", "Kimi chat") if t in html}


def test_agent_filter(client, db):
    t = NOW - timedelta(hours=1)
    add_session(db, "pi:main", t, title="Merged work")
    add_session(db, "claude:copy", t, dup="pi:main")
    add_session(db, "claude:solo", t, title="CC solo")
    add_session(db, "kimi:k", t, title="Kimi chat")
    assert _titles(client.get("/?agent=all").text) == {"Merged work", "CC solo", "Kimi chat"}
    assert _titles(client.get("/?agent=pi").text) == {"Merged work"}
    cc = client.get("/?agent=claude").text
    assert _titles(cc) == {"Merged work", "CC solo"} and 'class="chip pi"' in cc   # merged row keeps both chips
    assert _titles(client.get("/?agent=kimi").text) == {"Kimi chat"}
    assert [r.id for r in recent_sessions(db, 3, False, NOW, agent="kimi")] == ["kimi:k"]


def test_agent_filter_remembered_and_invalid_ignored(client, db):
    add_session(db, "pi:a", NOW - timedelta(hours=1), title="Pi one")
    add_session(db, "kimi:k", NOW - timedelta(hours=1), title="Kimi chat")
    client.get("/?agent=kimi")
    assert "Pi one" not in client.get("/").text
    r = client.get("/?agent=codex")          # invalid param → falls back to cookie (kimi)
    assert r.status_code == 200 and "Pi one" not in r.text
    client.cookies.clear(); client.cookies.set("agent", "codex")   # garbage cookie → default "all"
    assert "Pi one" in client.get("/").text


def test_filters_combine(client, db):
    t = NOW - timedelta(days=60)
    add_session(db, "pi:w", t, project="P1", summary={"description": "Pi waiting", "waiting": True, "next_action": "x"})
    add_session(db, "pi:d", t, project="P1", summary={"description": "Pi done"})
    add_session(db, "kimi:w", t, project="P2", summary={"description": "Kimi waiting", "waiting": True, "next_action": "y"})
    r = client.get("/?agent=pi&waiting=1&group=project&days=all").text
    assert "Pi waiting" in r and "Pi done" not in r and "Kimi waiting" not in r and "P2" not in r


def test_empty_message_names_agent(client, db):
    assert "No Kimi sessions in the last 3 days." in client.get("/?agent=kimi&days=3").text


def test_stylesheet_url_is_versioned(client, db):
    import re
    m = re.search(r'href="/static/style.css\?v=([0-9a-f]{10})"', client.get("/").text)
    assert m and client.get(f"/static/style.css?v={m.group(1)}").status_code == 200
