from datetime import datetime, timedelta, timezone

from helpers import add_session

from agentsync.web import queries
from agentsync.web.drop import set_dropped

NOW = datetime.now(timezone.utc)
T = NOW - timedelta(hours=2)
WAITING = {"description": "W", "waiting": True, "next_action": "Reply"}


def waiting_ids(db) -> list[str]:
    return [r.id for r in queries.recent_sessions(db, None, True, NOW)]


def add_summary(db, sid, waiting, covers):
    db.execute("insert into session_summary(session_id, description, summary, waiting_on_user, next_action, model, "
               "prompt_version, covers_until) values (%s,'W','S.',%s,'Reply','haiku','v1',%s)", (sid, waiting, covers))
    db.commit()


def test_drop_hides_waiting(db):
    add_session(db, "pi:w", T, summary=WAITING)
    assert waiting_ids(db) == ["pi:w"]
    assert set_dropped(db, "pi:w", True) is True
    assert waiting_ids(db) == []
    [row] = queries.recent_sessions(db, None, False, NOW)
    assert row.waiting is False
    d = queries.session_detail(db, "pi:w")
    assert d.waiting is False and d.dropped is True


def test_undrop_restores(db):
    add_session(db, "pi:w", T, summary=WAITING)
    set_dropped(db, "pi:w", True)
    assert set_dropped(db, "pi:w", False) is True
    d = queries.session_detail(db, "pi:w")
    assert d.waiting is True and d.dropped is False
    assert waiting_ids(db) == ["pi:w"]


def test_new_activity_cancels_drop(db):
    add_session(db, "pi:w", T, summary=WAITING)
    set_dropped(db, "pi:w", True)
    later = T + timedelta(hours=1)
    db.execute("update session set last_activity_at=%s where id='pi:w'", (later,))
    add_summary(db, "pi:w", True, later)
    d = queries.session_detail(db, "pi:w")
    assert d.waiting is True and d.dropped is False
    assert waiting_ids(db) == ["pi:w"]


def test_drop_survives_resummary_of_same_activity(db):
    add_session(db, "pi:w", T, summary=WAITING)
    set_dropped(db, "pi:w", True)
    add_summary(db, "pi:w", True, T)
    assert waiting_ids(db) == []
    assert queries.session_detail(db, "pi:w").waiting is False


def test_drop_not_waiting_session_has_no_effect(db):
    add_session(db, "pi:n", T, summary={"description": "N"})
    set_dropped(db, "pi:n", True)
    d = queries.session_detail(db, "pi:n")
    assert d.waiting is False and d.dropped is False


def test_set_dropped_unknown(db):
    assert set_dropped(db, "pi:nope", True) is False


def test_group_count_ignores_dropped(db):
    add_session(db, "pi:w", T, summary=WAITING)
    set_dropped(db, "pi:w", True)
    [group] = queries.group_by_project(queries.recent_sessions(db, None, False, NOW))
    assert group.waiting_count == 0


def test_rebuild_keeps_drop(db, fixture_settings):
    from agentsync.ingest.run import ingest_once, rebuild
    ingest_once(db, fixture_settings)
    set_dropped(db, "pi:abc", True)
    rebuild(db, fixture_settings)
    row = db.execute("select dropped_activity_at, last_activity_at from session where id='pi:abc'").fetchone()
    assert row["dropped_activity_at"] is not None and row["dropped_activity_at"] == row["last_activity_at"]


# ---------------------------------------------------------------- routes

def dropped_at(db, sid):
    db.rollback()
    return db.execute("select dropped_activity_at from session where id=%s", (sid,)).fetchone()["dropped_activity_at"]


def test_drop_route(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    r = client.post("/s/pi:w/drop", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/s/pi:w"
    page = client.get("/s/pi:w").text
    assert "Undrop" in page and "Reply" not in page


def test_undrop_route(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    client.post("/s/pi:w/drop", follow_redirects=False)
    r = client.post("/s/pi:w/undrop", follow_redirects=False)
    assert r.status_code == 303 and dropped_at(db, "pi:w") is None
    page = client.get("/s/pi:w").text
    assert 'action="/s/pi:w/drop?at=' in page and "Reply" in page and "Undrop" not in page


def test_drop_button_only_when_waiting(client, db):
    add_session(db, "pi:n", T, summary={"description": "N"})
    page = client.get("/s/pi:n").text
    assert "/drop" not in page and "Undrop" not in page


def test_drop_rejects_foreign_origin(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    assert client.post("/s/pi:w/drop", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/s/pi:w/drop", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert dropped_at(db, "pi:w") is None


def test_drop_same_origin_ok(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    r = client.post("/s/pi:w/drop", follow_redirects=False,
                    headers={"Origin": "http://127.0.0.1:8780", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 303 and dropped_at(db, "pi:w") is not None


def test_drop_slash_id(client, db):
    add_session(db, "claude:s1/agent-a1", T, summary=WAITING)
    r = client.post("/s/claude:s1/agent-a1/drop", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/s/claude:s1/agent-a1"
    assert dropped_at(db, "claude:s1/agent-a1") is not None


def test_drop_duplicate_applies_to_primary(client, db):
    add_session(db, "pi:p", T, summary=WAITING)
    add_session(db, "claude:d", T, dup="pi:p")
    r = client.post("/s/claude:d/drop", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/s/pi:p"
    assert dropped_at(db, "pi:p") is not None and dropped_at(db, "claude:d") is None


def test_drop_unknown_404(client, db):
    assert client.post("/s/pi:nope/drop").status_code == 404


def test_drop_from_stale_page_keeps_newer_activity_waiting(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    page = client.get("/s/pi:w").text               # user opens the page, then the session moves on
    later = T + timedelta(hours=1)
    db.execute("update session set last_activity_at=%s where id='pi:w'", (later,))
    add_summary(db, "pi:w", True, later)
    import re
    action = re.search(r'action="([^"]*/drop[^"]*)"', page).group(1).replace("&amp;", "&")
    assert client.post(action, follow_redirects=False).status_code == 303
    db.rollback()
    assert waiting_ids(db) == ["pi:w"]


def test_drop_ignores_bad_seen_at(client, db):
    add_session(db, "pi:w", T, summary=WAITING)
    assert client.post("/s/pi:w/drop?at=garbage", follow_redirects=False).status_code == 303
    db.rollback()
    assert waiting_ids(db) == []
