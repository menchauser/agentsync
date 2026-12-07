from datetime import datetime, timedelta, timezone

from helpers import add_message, add_session

from agentsync.web.app import filesize

NOW = datetime.now(timezone.utc)


def test_stats_empty_db(client, db):
    r = client.get("/stats")
    assert r.status_code == 200
    for section in ("Archive", "Summaries", "Problems", "Activity"):
        assert section in r.text
    assert "No problems." in r.text


def test_stats_shows_failing_session(client, db):
    add_session(db, "pi:x", NOW - timedelta(hours=1), title="Career strategy")
    add_message(db, "pi:x", 0, "user", "help")
    db.execute("update session set summary_error='timeout after 120s', summary_attempts=8, "
               "summary_next_try_at=%s where id='pi:x'", (NOW + timedelta(hours=3),))
    db.commit()
    t = client.get("/stats").text
    assert "Career strategy" in t and "timeout after 120s" in t and "uv run agentsync summarize pi:x" in t
    assert 'href="/s/pi:x"' in t and "No problems." not in t


def test_stats_counts(client, db):
    add_session(db, "pi:a", NOW - timedelta(hours=1), summary={"description": "Done"})
    add_message(db, "pi:a", 0, "user", "x")
    add_session(db, "pi:b", NOW - timedelta(hours=1))
    add_message(db, "pi:b", 0, "user", "x")
    t = client.get("/stats").text
    assert "1 up to date" in t and "1 never" in t and "Queue: 1" in t


def test_range_param_and_cookie(client, db):
    r = client.get("/stats?range=7")
    assert r.cookies.get("stats_range") == "7" and r.text.count('class="day"') == 7 * 3
    assert client.get("/stats").text.count('class="day"') == 7 * 3          # remembered
    r = client.get("/stats?range=abc")
    assert r.status_code == 200 and r.text.count('class="day"') == 7 * 3    # invalid param ignored, cookie kept
    client.cookies.clear()
    assert client.get("/stats").text.count('class="day"') == 30 * 3         # default


def test_nav_on_all_pages(client, db):
    add_session(db, "pi:a", NOW - timedelta(hours=1), title="A")
    for url in ("/", "/search?q=x", "/s/pi:a", "/stats"):
        assert 'href="/stats"' in client.get(url).text, url
    assert 'class="on" href="/stats"' in client.get("/stats").text


def test_filesize():
    assert filesize(0) == "0 B"
    assert filesize(1023) == "1023 B"
    assert filesize(1536) == "1.5 KB"
    assert filesize(112202515) == "107 MB"
    assert filesize(None) == ""


def test_stats_rejects_foreign_host(client, db):
    assert client.get("/stats", headers={"host": "evil.com"}).status_code == 400


def add_run(db, started, finished="auto", errors=(), new_lines=0):
    from psycopg.types.json import Jsonb
    if finished == "auto":
        finished = started + timedelta(seconds=2.4)
    db.execute("insert into ingest_run(started_at, finished_at, new_lines, errors) values (%s,%s,%s,%s)",
               (started, finished, new_lines, Jsonb(list(errors))))
    db.commit()


def test_health_fragment_empty(client, db):
    r = client.get("/stats/health")
    assert r.status_code == 200 and r.text.lstrip().startswith('<div id="health"')
    assert 'class="health unknown"' in r.text and 'hx-trigger="every 30s"' in r.text
    assert "No ingest cycles recorded yet" in r.text and "<html" not in r.text


def test_health_fragment_ok(client, db):
    add_run(db, NOW - timedelta(seconds=60))
    t = client.get("/stats/health").text
    assert 'class="health ok"' in t and "took 2.4s" in t


def test_stats_has_health_and_cycles(client, db):
    add_run(db, NOW - timedelta(seconds=5000), new_lines=4)
    for s in (4000, 3000, 2000):
        add_run(db, NOW - timedelta(seconds=s))
    add_run(db, NOW - timedelta(seconds=1000), new_lines=2,
            errors=[{"stage": "read", "target": "/x/a.jsonl", "message": "OSError: disk on fire"}])
    t = client.get("/stats").text
    assert 'id="health"' in t and "Recent cycles" in t
    assert "… 3 idle cycles …" in t
    assert "OSError: disk on fire" in t and "/x/a.jsonl" in t and "No problems." not in t


def test_health_rejects_foreign_host(client, db):
    assert client.get("/stats/health", headers={"host": "evil.com"}).status_code == 400
