import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from agentsync.config import Settings, default_summary_cmd, default_summary_model, default_summary_timeout_s
from agentsync.summarize.claude_cli import PROMPT_VERSION, SUMMARY_SCHEMA, SYSTEM_PROMPT, SummarizerError, run_summary
from agentsync.summarize.worker import due_sessions, summarize_pass, summarize_session

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
GOOD = {"description": "Fix build and commit", "summary": "User asked to fix the build. It was fixed.",
        "waiting_on_user": True, "next_action": "Approve the commit."}


def fake_runner(returncode=0, stdout=None, stderr="", calls=None):
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        out = stdout if stdout is not None else json.dumps(
            {"type": "result", "is_error": False, "result": json.dumps(GOOD), "structured_output": GOOD})
        return subprocess.CompletedProcess(cmd, returncode, out, stderr)
    return run


@pytest.fixture
def settings(tmp_path):
    return Settings(summarizer_cwd=tmp_path / "summ")


def add_session(db, sid, last, *, parent=None, dup=None, excluded=False, user=True):
    db.execute("insert into session(id, agent, native_id, parent_id, duplicate_of, excluded, started_at, last_activity_at) "
               "values (%s,'pi',%s,%s,%s,%s,%s,%s)", (sid, sid, parent, dup, excluded, last - timedelta(minutes=5), last))
    if user:
        db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,0,'user','fix it','fix it')", (sid,))


def test_run_summary_parses_structured_output(settings):
    calls = []
    r = run_summary("[user] hi", settings, runner=fake_runner(calls=calls))
    assert r.description == "Fix build and commit" and r.waiting_on_user is True
    cmd, kw = calls[0]
    assert cmd[1:4] == ["-p", "--model", "haiku"] and "--no-session-persistence" in cmd
    assert kw["input"] == "[user] hi" and kw["cwd"] == settings.summarizer_cwd and settings.summarizer_cwd.is_dir()
    assert kw["timeout"] == 120 and "env" not in kw


def test_run_summary_uses_configured_model_and_timeout(tmp_path):
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_model="sonnet[1m]", summary_timeout_s=240)
    calls = []
    run_summary("x", s, runner=fake_runner(calls=calls))
    cmd, kw = calls[0]
    assert cmd[1:4] == ["-p", "--model", "sonnet[1m]"] and kw["timeout"] == 240


def test_run_summary_falls_back_to_result_field(settings):
    out = json.dumps({"type": "result", "is_error": False, "result": json.dumps(GOOD)})
    assert run_summary("x", settings, runner=fake_runner(stdout=out)).next_action == "Approve the commit."


def test_description_capped_to_six_words(settings):
    out = json.dumps({"structured_output": {**GOOD, "description": "a b c d e f g h"}})
    assert run_summary("x", settings, runner=fake_runner(stdout=out)).description == "a b c d e f"


@pytest.mark.parametrize("rc,stdout,kind", [
    (1, "Not logged in", "exit"),
    (0, "not json", "unparseable"),
    (0, "[]", "unparseable"),
    (0, json.dumps({"is_error": True, "result": "rate limited"}), "cli_error"),
    (0, json.dumps({"is_error": True, "error": "quota exceeded"}), "cli_error"),
    (0, json.dumps({"structured_output": {**GOOD, "summary": "  "}}), "empty"),
    (0, json.dumps({**GOOD, "summary": None}), "unparseable"),
])
def test_run_summary_errors(settings, rc, stdout, kind):
    with pytest.raises(SummarizerError) as e:
        run_summary("x", settings, runner=fake_runner(returncode=rc, stdout=stdout))
    assert e.value.kind == kind


def test_run_summary_exit_includes_stderr_and_stdout(settings):
    with pytest.raises(SummarizerError) as e:
        run_summary("x", settings, runner=fake_runner(returncode=2, stdout="partial", stderr="bad token"))
    assert e.value.kind == "exit" and "bad token" in str(e.value) and "partial" in str(e.value)


def test_run_summary_timeout(tmp_path):
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_timeout_s=45)

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 45)
    with pytest.raises(SummarizerError) as e:
        run_summary("x", s, runner=boom)
    assert e.value.kind == "timeout" and str(e.value) == "timeout after 45s"


def test_run_summary_missing_binary(settings):
    def boom(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    with pytest.raises(SummarizerError) as e:
        run_summary("x", settings, runner=boom)
    assert e.value.kind == "os"


def test_run_summary_usage(settings):
    env = {"structured_output": GOOD, "total_cost_usd": 0.00073629,
           "usage": {"input_tokens": 2, "cache_creation_input_tokens": 3016, "cache_read_input_tokens": 649,
                     "output_tokens": 4}}
    r = run_summary("x", settings, runner=fake_runner(stdout=json.dumps(env)))
    assert (r.cost_usd, r.input_tokens, r.output_tokens) == (0.00073629, 3667, 4)


def test_run_summary_model_from_model_usage(settings):
    env = {"structured_output": GOOD, "modelUsage": {
        "router": {"outputTokens": 10},
        "claude-haiku-5-5": {"outputTokens": 217},
    }}
    assert run_summary("x", settings, runner=fake_runner(stdout=json.dumps(env))).model == "claude-haiku-5-5"


@pytest.mark.parametrize("extra", [{}, {"total_cost_usd": "n/a", "usage": "weird"}, {"usage": {"output_tokens": None}}])
def test_run_summary_usage_missing(settings, extra):
    r = run_summary("x", settings, runner=fake_runner(stdout=json.dumps({"structured_output": GOOD, **extra})))
    assert (r.cost_usd, r.input_tokens, r.output_tokens) == (None, None, None)


def test_run_summary_custom_cmd_flat_json(tmp_path):
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_cmd="~/bin/cody --fast",
                 summary_model="claude-haiku-5-5", summary_timeout_s=90)
    calls = []
    out = json.dumps({**GOOD, "model": "claude-haiku-5-5", "cost_usd": 0.00018,
                      "input_tokens": 377, "output_tokens": 217})
    r = run_summary("[user] hi", s, runner=fake_runner(stdout=out, calls=calls))
    cmd, kw = calls[0]
    assert not cmd[0].startswith("~") and cmd[0].endswith("/bin/cody") and cmd[1:] == ["--fast"]
    assert kw["input"] == "[user] hi" and kw["timeout"] == 90 and kw["cwd"] == s.summarizer_cwd
    assert kw["env"]["AGENTSYNC_SYSTEM_PROMPT"] == SYSTEM_PROMPT
    assert json.loads(kw["env"]["AGENTSYNC_SUMMARY_SCHEMA"]) == SUMMARY_SCHEMA
    assert kw["env"]["AGENTSYNC_PROMPT_VERSION"] == PROMPT_VERSION
    assert kw["env"]["AGENTSYNC_SUMMARY_MODEL"] == "claude-haiku-5-5"
    assert (r.description, r.model, r.cost_usd, r.input_tokens, r.output_tokens) == (
        "Fix build and commit", "claude-haiku-5-5", 0.00018, 377, 217)


def test_run_summary_custom_cmd_claude_envelope(tmp_path):
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_cmd="/usr/local/bin/custom-claude")
    out = json.dumps({"structured_output": GOOD, "total_cost_usd": 0.002,
                      "usage": {"input_tokens": 100, "output_tokens": 50},
                      "modelUsage": {"sonnet[1m]": {"outputTokens": 50}}})
    r = run_summary("x", s, runner=fake_runner(stdout=out))
    assert (r.model, r.cost_usd, r.input_tokens, r.output_tokens) == ("sonnet[1m]", 0.002, 100, 50)


def test_summary_settings_env_and_validation(monkeypatch):
    for k in ("AGENTSYNC_SUMMARY_MODEL", "AGENTSYNC_SUMMARY_CMD", "AGENTSYNC_SUMMARY_TIMEOUT_S"):
        monkeypatch.delenv(k, raising=False)
    assert (default_summary_model(), default_summary_cmd(), default_summary_timeout_s()) == ("haiku", None, 120)

    monkeypatch.setenv("AGENTSYNC_SUMMARY_MODEL", "  ")
    monkeypatch.setenv("AGENTSYNC_SUMMARY_CMD", "  ")
    monkeypatch.setenv("AGENTSYNC_SUMMARY_TIMEOUT_S", "")
    assert (default_summary_model(), default_summary_cmd(), default_summary_timeout_s()) == ("haiku", None, 120)

    monkeypatch.setenv("AGENTSYNC_SUMMARY_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("AGENTSYNC_SUMMARY_CMD", "/usr/bin/env cody")
    monkeypatch.setenv("AGENTSYNC_SUMMARY_TIMEOUT_S", "180")
    s = Settings()
    assert (s.summary_model, s.summary_cmd, s.summary_timeout_s) == ("claude-haiku-5-5", "/usr/bin/env cody", 180)

    for bad_model in ("", "-p", "has space", "bad\nline"):
        with pytest.raises(ValueError):
            Settings(summary_model=bad_model)
    with pytest.raises(ValueError):
        Settings(summary_cmd="'unclosed quote")
    for bad_timeout in (0, -5):
        with pytest.raises(ValueError):
            Settings(summary_timeout_s=bad_timeout)
    monkeypatch.setenv("AGENTSYNC_SUMMARY_TIMEOUT_S", "nope")
    with pytest.raises(ValueError):
        default_summary_timeout_s()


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


def test_summary_row_records_custom_model(db, tmp_path):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_model="claude-haiku-5-5")
    summarize_session(db, "pi:x", s, runner=fake_runner(), now=NOW)
    row = db.execute("select model from session_summary where session_id='pi:x'").fetchone()
    assert row["model"] == "claude-haiku-5-5"


def test_summary_row_prefers_returned_model(db, tmp_path):
    add_session(db, "pi:x", NOW - timedelta(hours=1))
    s = Settings(summarizer_cwd=tmp_path / "summ", summary_cmd="/bin/fake")
    out = json.dumps({**GOOD, "model": "gpt-6-luna"})
    summarize_session(db, "pi:x", s, runner=fake_runner(stdout=out), now=NOW)
    row = db.execute("select model from session_summary where session_id='pi:x'").fetchone()
    assert row["model"] == "gpt-6-luna"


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
