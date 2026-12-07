import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from agentsync.config import Settings
from agentsync.summarize.claude_cli import SummarizerError, run_haiku
from agentsync.summarize.worker import due_sessions, summarize_pass, summarize_session

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
GOOD = {"description": "Fix build and commit", "summary": "User asked to fix the build. It was fixed.",
        "waiting_on_user": True, "next_action": "Approve the commit."}


def fake_runner(returncode=0, stdout=None, calls=None):
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        out = stdout if stdout is not None else json.dumps(
            {"type": "result", "is_error": False, "result": json.dumps(GOOD), "structured_output": GOOD})
        return subprocess.CompletedProcess(cmd, returncode, out, "")
    return run


@pytest.fixture
def settings(tmp_path):
    return Settings(summarizer_cwd=tmp_path / "summ")


def add_session(db, sid, last, *, parent=None, dup=None, excluded=False, user=True):
    db.execute("insert into session(id, agent, native_id, parent_id, duplicate_of, excluded, started_at, last_activity_at) "
               "values (%s,'pi',%s,%s,%s,%s,%s,%s)", (sid, sid, parent, dup, excluded, last - timedelta(minutes=5), last))
    if user:
        db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,0,'user','fix it','fix it')", (sid,))


def test_run_haiku_parses_structured_output(settings):
    calls = []
    r = run_haiku("[user] hi", settings, runner=fake_runner(calls=calls))
    assert r.description == "Fix build and commit" and r.waiting_on_user is True
    cmd, kw = calls[0]
    assert cmd[1:4] == ["-p", "--model", "haiku"] and "--no-session-persistence" in cmd
    assert kw["input"] == "[user] hi" and kw["cwd"] == settings.summarizer_cwd and settings.summarizer_cwd.is_dir()


def test_run_haiku_falls_back_to_result_field(settings):
    out = json.dumps({"type": "result", "is_error": False, "result": json.dumps(GOOD)})
    assert run_haiku("x", settings, runner=fake_runner(stdout=out)).next_action == "Approve the commit."


def test_description_capped_to_six_words(settings):
    out = json.dumps({"structured_output": {**GOOD, "description": "a b c d e f g h"}})
    assert run_haiku("x", settings, runner=fake_runner(stdout=out)).description == "a b c d e f"


@pytest.mark.parametrize("rc,stdout,kind", [
    (1, "Not logged in", "exit"),
    (0, "not json", "unparseable"),
    (0, json.dumps({"is_error": True, "result": "rate limited"}), "cli_error"),
    (0, json.dumps({"structured_output": {**GOOD, "summary": "  "}}), "empty"),
])
def test_run_haiku_errors(settings, rc, stdout, kind):
    with pytest.raises(SummarizerError) as e:
        run_haiku("x", settings, runner=fake_runner(returncode=rc, stdout=stdout))
    assert e.value.kind == kind


def test_run_haiku_timeout(settings):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 120)
    with pytest.raises(SummarizerError) as e:
        run_haiku("x", settings, runner=boom)
    assert e.value.kind == "timeout" and str(e.value) == "timeout after 120s"


def test_run_haiku_missing_binary(settings):
    def boom(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    with pytest.raises(SummarizerError) as e:
        run_haiku("x", settings, runner=boom)
    assert e.value.kind == "os"


def test_run_haiku_usage(settings):
    env = {"structured_output": GOOD, "total_cost_usd": 0.00073629,
           "usage": {"input_tokens": 2, "cache_creation_input_tokens": 3016, "cache_read_input_tokens": 649,
                     "output_tokens": 4}}
    r = run_haiku("x", settings, runner=fake_runner(stdout=json.dumps(env)))
    assert (r.cost_usd, r.input_tokens, r.output_tokens) == (0.00073629, 3667, 4)


@pytest.mark.parametrize("extra", [{}, {"total_cost_usd": "n/a", "usage": "weird"}, {"usage": {"output_tokens": None}}])
def test_run_haiku_usage_missing(settings, extra):
    r = run_haiku("x", settings, runner=fake_runner(stdout=json.dumps({"structured_output": GOOD, **extra})))
    assert (r.cost_usd, r.input_tokens, r.output_tokens) == (None, None, None)


def test_due_respects_quiet_period(db):
    add_session(db, "pi:recent", NOW - timedelta(minutes=5))
    add_session(db, "pi:quiet", NOW - timedelta(minutes=15))
    assert due_sessions(db, NOW, 10, 10) == ["pi:quiet"]


def test_due_order_recent_first(db):
    add_session(db, "pi:old", NOW - timedelta(days=10))
    add_session(db, "pi:older", NOW - timedelta(days=20))
    add_session(db, "pi:new", NOW - timedelta(hours=1))
    add_session(db, "pi:newer", NOW - timedelta(minutes=30))
    assert due_sessions(db, NOW, 10, 10) == ["pi:newer", "pi:new", "pi:old", "pi:older"]


def test_resummarize_after_new_activity(db, settings):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    assert summarize_session(db, "pi:x", settings, runner=fake_runner(), now=NOW) is True
    assert due_sessions(db, NOW, 10, 10) == []
    db.execute("update session set last_activity_at = %s where id='pi:x'", (NOW - timedelta(minutes=20),))
    assert due_sessions(db, NOW, 10, 10) == ["pi:x"]


def test_duplicates_children_and_excluded_not_due(db):
    t = NOW - timedelta(hours=1)
    add_session(db, "pi:p", t)
    add_session(db, "pi:p/run/run-0", t, parent="pi:p")
    add_session(db, "pi:copy", t, dup="pi:p")
    add_session(db, "pi:ex", t, excluded=True)
    add_session(db, "pi:nouser", t, user=False)
    assert due_sessions(db, NOW, 10, 10) == ["pi:p"]


def test_summary_row_written(db, settings):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    summarize_session(db, "pi:x", settings, runner=fake_runner(), now=NOW)
    s = db.execute("select * from session_summary").fetchone()
    assert s["description"] == "Fix build and commit" and s["model"] == "haiku" and s["prompt_version"] == "v1"
    assert s["covers_until"] == NOW - timedelta(hours=1) and s["waiting_on_user"] is True


def test_cli_failure_backs_off(db, settings):
    now = NOW
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    ok = summarize_session(db, "pi:x", settings, runner=fake_runner(returncode=1, stdout="Not logged in"), now=now)
    row = db.execute("select summary_attempts, summary_error, summary_next_try_at from session where id='pi:x'").fetchone()
    assert ok is False and row["summary_attempts"] == 1 and "Not logged in" in row["summary_error"]
    assert row["summary_next_try_at"] > now
    assert due_sessions(db, now, 10, 10) == []


def test_pass_stops_after_three_failures(db, settings):
    for i in range(5):
        add_session(db, f"pi:s{i}", NOW - timedelta(hours=1 + i))
    calls = []
    n = summarize_pass(db, settings, NOW, runner=fake_runner(returncode=1, stdout="err", calls=calls), sleep=lambda s: None)
    assert n == 0 and len(calls) == 3


def test_pass_paces_backfill(db, settings):
    add_session(db, "pi:new", NOW - timedelta(hours=1))
    add_session(db, "pi:old", NOW - timedelta(days=10))
    slept = []
    assert summarize_pass(db, settings, NOW, runner=fake_runner(), sleep=slept.append) == 2
    assert slept == [30]


def ticker(*values):
    it = iter(values)
    return lambda: next(it)


def attempts(db):
    return db.execute("select * from summary_attempt order by id").fetchall()


def test_success_records_attempt(db, settings):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    env = {"structured_output": GOOD, "total_cost_usd": 0.001, "usage": {"input_tokens": 10, "output_tokens": 5}}
    assert summarize_session(db, "pi:x", settings, runner=fake_runner(stdout=json.dumps(env)), now=NOW,
                             clock=ticker(10.0, 11.5))
    [a] = attempts(db)
    assert a["ok"] is True and a["error_kind"] is None and a["error"] is None
    assert a["session_id"] == "pi:x" and a["started_at"] == NOW and a["duration_ms"] == 1500
    assert a["input_chars"] > 0 and a["prompt_version"] == "v1"
    assert float(a["cost_usd"]) == 0.001 and (a["input_tokens"], a["output_tokens"]) == (10, 5)


def test_failure_records_attempt(db, settings):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    assert not summarize_session(db, "pi:x", settings, runner=fake_runner(returncode=1, stdout="Not logged in"),
                                 now=NOW)
    [a] = attempts(db)
    assert a["ok"] is False and a["error_kind"] == "exit" and "Not logged in" in a["error"]
    assert a["duration_ms"] >= 0 and a["cost_usd"] is None
    row = db.execute("select summary_attempts, summary_error from session where id='pi:x'").fetchone()
    assert row["summary_attempts"] == 1 and "Not logged in" in row["summary_error"]


def test_timeout_records_kind(db, settings):
    add_session(db, "pi:x", NOW - timedelta(hours=1))

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 120)
    summarize_session(db, "pi:x", settings, runner=boom, now=NOW)
    assert [a["error_kind"] for a in attempts(db)] == ["timeout"]


def test_unknown_session_records_nothing(db, settings):
    assert summarize_session(db, "pi:missing", settings, runner=fake_runner(), now=NOW) is False
    assert attempts(db) == []


def test_rebuild_keeps_attempts(db, fixture_settings):
    from agentsync.ingest.run import ingest_once, rebuild
    ingest_once(db, fixture_settings)
    summarize_session(db, "pi:abc", fixture_settings, runner=fake_runner(), now=NOW)
    rebuild(db, fixture_settings)
    assert len(attempts(db)) == 1
