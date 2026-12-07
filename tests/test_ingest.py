import json
import shutil

from helpers import append_line, tool_result, user_message

from agentsync.ingest.run import ingest_once, rebuild


def test_ingest_fixtures(db, fixture_settings):
    stats = ingest_once(db, fixture_settings)
    ids = {r["id"] for r in db.execute("select id from session")}
    assert {"claude:s1", "claude:s1/agent-a1", "pi:abc", "pi:abc/run1/run-0", "kimi:conv-1"} <= ids
    assert db.execute("select parent_id from session where id='claude:s1/agent-a1'").fetchone()["parent_id"] == "claude:s1"
    assert stats.sessions_rebuilt == len(ids)
    assert ingest_once(db, fixture_settings).new_lines == 0          # idempotent


def test_session_fields(db, fixture_settings):
    ingest_once(db, fixture_settings)
    s = db.execute("select * from session where id='claude:s1'").fetchone()
    assert s["native_title"] == "Demo title" and s["first_user_text"] == "fix the build"
    assert s["project"] == "/Users/x/p/demo" and s["started_at"] < s["last_activity_at"]
    k = db.execute("select * from session where id='kimi:conv-1'").fetchone()
    assert k["native_title"] == "Comparing Grammar Books" and k["project"] == "Kimi"
    a = db.execute("select parent_id from session where id='pi:artifact/run2_delegate_0'").fetchone()
    assert a["parent_id"] == "pi:abc"
    seqs = [r["seq"] for r in db.execute(
        "select seq from message where session_id='pi:abc' union all "
        "select seq from tool_call where session_id='pi:abc' order by 1")]
    assert seqs == list(range(len(seqs)))
    assert db.execute("select count(*) c from llm_call where session_id='claude:s1'").fetchone()["c"] == 2


def test_append_rebuilds_session(db, fixture_settings):
    ingest_once(db, fixture_settings)
    append_line(fixture_settings, "pi:abc", user_message("second question"))
    assert ingest_once(db, fixture_settings).sessions_rebuilt == 1
    assert db.execute("select count(*) c from message where session_id='pi:abc' and text='second question'").fetchone()["c"] == 1


def test_titles_change_rebuilds_kimi(db, fixture_settings):
    ingest_once(db, fixture_settings)
    f = fixture_settings.roots.kimi_agent_dir / "conversation-titles.json"
    f.write_text(json.dumps({"agent:main:main:conversation:uuid-1": "New title"}))
    ingest_once(db, fixture_settings)
    assert db.execute("select native_title from session where id='kimi:conv-1'").fetchone()["native_title"] == "New title"


def test_huge_tool_output_capped(db, fixture_settings):
    append_line(fixture_settings, "pi:abc", tool_result("y " * 3_000_000))   # ~6 MB
    ingest_once(db, fixture_settings)
    assert db.execute("select max(length(text_norm)) m from message").fetchone()["m"] <= 200_100
    assert db.execute("select max(length(text)) m from message").fetchone()["m"] <= 100_100


def test_rebuild_from_raw_only(db, fixture_settings):
    ingest_once(db, fixture_settings); shutil.rmtree(fixture_settings.roots.pi_sessions)
    shutil.rmtree(fixture_settings.roots.kimi_agent_dir)
    db.execute("delete from message"); assert rebuild(db, fixture_settings) >= 5
    assert db.execute("select count(*) c from message where session_id='pi:abc'").fetchone()["c"] > 0
    assert db.execute("select native_title from session where id='kimi:conv-1'").fetchone()["native_title"] == "Comparing Grammar Books"


def test_summarizer_sessions_excluded(db, fixture_settings):
    cwd = str(fixture_settings.summarizer_cwd)
    d = fixture_settings.roots.claude_projects / "-summ"; d.mkdir()
    rec = {"type": "user", "message": {"role": "user", "content": "summarize this"}, "uuid": "x",
           "timestamp": "2026-12-01T11:00:00Z", "cwd": cwd, "sessionId": "sx", "entrypoint": "sdk-cli"}
    (d / "sx.jsonl").write_text(json.dumps(rec) + "\n")
    ingest_once(db, fixture_settings)
    assert db.execute("select excluded from session where id='claude:sx'").fetchone()["excluded"] is True
    assert db.execute("select excluded from session where id='claude:s1'").fetchone()["excluded"] is False


def test_read_error_collected(db, fixture_settings, monkeypatch):
    import agentsync.ingest.run as run
    real = run.read_new_lines

    def flaky(conn, source, path, session_id):
        if session_id == "pi:abc":
            raise OSError("disk on fire")
        return real(conn, source, path, session_id)
    monkeypatch.setattr(run, "read_new_lines", flaky)
    stats = ingest_once(db, fixture_settings)
    errs = [(e.stage, e.message) for e in stats.errors]
    assert errs == [("read", "OSError: disk on fire")]
    assert stats.errors[0].target.endswith("_abc.jsonl")
    assert db.execute("select count(*) c from session where id='claude:s1'").fetchone()["c"] == 1   # others still ingested


def test_rebuild_error_collected(db, fixture_settings, monkeypatch):
    import agentsync.ingest.run as run
    real = run.parse_session

    def flaky(conn, session_id):
        if session_id == "kimi:conv-1":
            raise ValueError("bad shape")
        return real(conn, session_id)
    monkeypatch.setattr(run, "parse_session", flaky)
    stats = ingest_once(db, fixture_settings)
    assert [(e.stage, e.target, e.message) for e in stats.errors] == [("rebuild", "kimi:conv-1", "ValueError: bad shape")]


def test_snapshots_counted(db, fixture_settings):
    assert ingest_once(db, fixture_settings).snapshots > 0
    second = ingest_once(db, fixture_settings)
    assert second.snapshots == 0 and second.errors == []
