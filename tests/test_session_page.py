from datetime import datetime, timedelta, timezone

from helpers import add_message, add_session

from agentsync.web.queries import session_detail

NOW = datetime.now(timezone.utc)
T = NOW - timedelta(hours=2)


def add_tool(db, sid, seq, name, summary, ts=None, is_error=False):
    db.execute("insert into tool_call(session_id, seq, ts, name, input_summary, is_error) values (%s,%s,%s,%s,%s,%s)",
               (sid, seq, ts, name, summary, is_error))
    db.commit()


def seed(db):
    add_session(db, "pi:abc", T, summary={"description": "Fix the build", "summary": "Fixed it mostly.",
                                          "waiting": True, "next_action": "Approve the commit"})
    add_message(db, "pi:abc", 0, "user", "please fix <the> build")
    add_tool(db, "pi:abc", 1, "bash", '{"command": "make test"}', ts=T - timedelta(minutes=20))
    out = add_message(db, "pi:abc", 2, "tool", "3 tests failed")
    last = add_message(db, "pi:abc", 3, "assistant", "Line one\nLine two")
    db.execute("insert into llm_call(session_id, model) values ('pi:abc','kimi-k2')")
    db.execute("insert into source_file(path, source, session_id) values ('/x/abc.jsonl','pi','pi:abc')")
    db.commit()
    return out, last


def test_session_page_renders(client, db):
    seed(db)
    r = client.get("/s/pi:abc")
    assert r.status_code == 200
    t = r.text
    assert "Fix the build" in t and "Fixed it mostly." in t and "Approve the commit" in t
    assert "please fix &lt;the&gt; build" in t and "kimi-k2" in t and "/x/abc.jsonl" in t
    assert "<details" in t and "bash" in t and "3 tests failed" in t




def test_detail_structure(db):
    out, _ = seed(db)
    d = session_detail(db, "pi:abc")
    kinds = [i["kind"] for i in d.items]
    assert kinds == ["msg", "tool", "msg"]
    assert d.items[1]["output"]["id"] == out and d.models == ["kimi-k2"] and d.waiting is True


def test_duplicate_redirects(client, db):
    seed(db)
    add_session(db, "claude:copy", T, dup="pi:abc")
    r = client.get("/s/claude:copy?m=5", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/s/pi:abc?m=5"


def test_highlight_param(client, db):
    out, last = seed(db)
    t = client.get(f"/s/pi:abc?m={last}").text
    assert f'id="m{last}" class="msg assistant hit"' in t
    t = client.get(f"/s/pi:abc?m={out}").text
    assert 'class="toolcall" open' in t and f'id="m{out}"' in t


def test_unknown_404(client, db):
    r = client.get("/s/pi:nope")
    assert r.status_code == 404 and "not found" in r.text.lower()


def test_child_nested(client, db):
    seed(db)
    # add_session sets started_at = last - 30 min -> child starts at T - 19 min, after the tool call
    add_session(db, "pi:abc/r1/run-0", T + timedelta(minutes=11), parent="pi:abc", title="Child run")
    cm = add_message(db, "pi:abc/r1/run-0", 0, "assistant", "child says hi")
    d = session_detail(db, "pi:abc")
    assert [i["kind"] for i in d.items] == ["msg", "tool", "child", "msg"]
    t = client.get(f"/s/pi:abc?m={cm}").text
    assert "Child run" in t and "child says hi" in t and f'id="m{cm}"' in t
