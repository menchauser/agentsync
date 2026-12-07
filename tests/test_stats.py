from datetime import datetime, timedelta, timezone

from helpers import add_message, add_session

from agentsync.config import Settings
from agentsync.summarize.state import STATES
from agentsync.summarize.worker import due_sessions
from agentsync.web import stats

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
HOUR_AGO = NOW - timedelta(hours=1)
SETTINGS = Settings(ingest_interval_s=180, quiet_minutes=10, summaries_per_pass=5)


def prompted(db, sid, last, **kw):
    add_session(db, sid, last, **kw)
    add_message(db, sid, 0, "user", "do it")


def fail(db, sid, error="timeout after 120s", next_try=NOW + timedelta(hours=1), attempts=8):
    db.execute("update session set summary_error=%s, summary_next_try_at=%s, summary_attempts=%s where id=%s",
               (error, next_try, attempts, sid))
    db.commit()


def test_archive_totals_empty(db):
    rows = stats.archive_totals(db)
    assert [r.agent for r in rows] == ["claude", "pi", "kimi", None]
    assert all(r.sessions == r.messages == r.bytes == r.raw_records == 0 for r in rows)
    assert rows[-1].first_started is None


def test_archive_totals_counts_primaries(db):
    add_session(db, "pi:a", HOUR_AGO)
    add_session(db, "pi:b", HOUR_AGO - timedelta(days=2))
    add_session(db, "pi:a/run/run-0", HOUR_AGO, parent="pi:a")
    add_session(db, "claude:c", HOUR_AGO, dup="pi:a")
    add_session(db, "claude:x", HOUR_AGO, excluded=True)
    add_session(db, "claude:p", HOUR_AGO)
    add_message(db, "pi:a", 0, "user", "hi")
    add_message(db, "pi:a", 1, "assistant", "hello")
    add_message(db, "claude:c", 0, "user", "hi")
    db.execute("insert into tool_call(session_id, seq, name) values ('pi:a', 0, 'bash')")
    db.execute("insert into source_file(path, source, session_id, size) values "
               "('/a.jsonl','pi','pi:a',100), ('/b.jsonl','pi','pi:b',50), ('/c.jsonl','claude','claude:c',7)")
    db.execute("insert into raw_record(source, file_path, line_no, byte_offset, content_hash, raw_text) values "
               "('pi','/a.jsonl',0,0,'h','x'), ('pi','/a.jsonl',1,2,'h2','y')")
    db.commit()
    by = {r.agent: r for r in stats.archive_totals(db)}
    assert (by["pi"].sessions, by["pi"].children, by["pi"].duplicates) == (2, 1, 0)
    assert (by["claude"].sessions, by["claude"].duplicates, by["claude"].excluded) == (1, 1, 1)
    assert by["pi"].messages == 2 and by["claude"].messages == 1 and by["pi"].tool_calls == 1
    assert (by["pi"].files, by["pi"].bytes, by["pi"].raw_records) == (2, 150, 2)
    assert by["pi"].first_started == HOUR_AGO - timedelta(days=2, minutes=30)
    assert by["pi"].last_activity == HOUR_AGO
    total = by[None]
    assert (total.sessions, total.messages, total.files, total.bytes) == (3, 3, 3, 157)


def _mixed(db):
    prompted(db, "pi:ok", HOUR_AGO, summary={"description": "Done"})
    prompted(db, "pi:never", HOUR_AGO)
    prompted(db, "pi:never2", HOUR_AGO - timedelta(days=5))
    prompted(db, "claude:fail", HOUR_AGO)
    fail(db, "claude:fail")
    prompted(db, "claude:faildue", HOUR_AGO)
    fail(db, "claude:faildue", next_try=NOW - timedelta(minutes=1))
    prompted(db, "kimi:active", NOW - timedelta(minutes=2))
    add_session(db, "kimi:empty", HOUR_AGO)
    prompted(db, "pi:stale", HOUR_AGO, summary={"description": "Old"})
    db.execute("update session set last_activity_at=%s where id='pi:stale'", (HOUR_AGO + timedelta(minutes=20),))
    db.commit()


def test_coverage_counts(db):
    _mixed(db)
    by = {c.agent: c for c in stats.coverage(db, NOW, 10)}
    assert [c.agent for c in stats.coverage(db, NOW, 10)] == ["claude", "pi", "kimi", None]
    assert set(by[None].counts) == set(STATES)
    assert by["pi"].counts == {"ok": 1, "stale": 1, "never": 2, "failing": 0, "active": 0, "no_prompts": 0}
    assert by["claude"].counts["failing"] == 2
    assert by["kimi"].counts["active"] == 1 and by["kimi"].counts["no_prompts"] == 1
    assert by[None].total == 8 and by[None].counts["never"] == 2


def test_coverage_empty(db):
    cov = stats.coverage(db, NOW, 10)
    assert all(c.total == 0 for c in cov)


def test_queue_matches_worker(db):
    _mixed(db)
    q = stats.queue(db, NOW, SETTINGS)
    assert q.count == len(due_sessions(db, NOW, 10, None)) == 4   # never x2, stale, faildue


def test_queue_eta():
    assert stats.queue_eta(0, SETTINGS) == timedelta(0)
    assert stats.queue_eta(1, SETTINGS) == timedelta(seconds=180)
    assert stats.queue_eta(5, SETTINGS) == timedelta(seconds=180)
    assert stats.queue_eta(6, SETTINGS) == timedelta(seconds=360)


def test_failing_sessions(db):
    prompted(db, "claude:f", HOUR_AGO, title="Тестовая сессия")
    fail(db, "claude:f")
    prompted(db, "pi:active-fail", NOW - timedelta(minutes=2))
    fail(db, "pi:active-fail", error="exit 1")
    prompted(db, "pi:fine", HOUR_AGO)
    rows = stats.failing_sessions(db, NOW, 10)
    assert [r.id for r in rows] == ["claude:f"]
    f = rows[0]
    assert (f.agent, f.description, f.attempts, f.error) == ("claude", "Тестовая сессия", 8, "timeout after 120s")
    assert f.next_try_at == NOW + timedelta(hours=1)


def test_activity_buckets_local_days(db):
    now = datetime.now(timezone.utc)
    local = now.astimezone()
    late_yesterday = (local - timedelta(days=1)).replace(hour=23, minute=30, second=0, microsecond=0)
    early_today = local.replace(hour=0, minute=10, second=0, microsecond=0)
    for sid, t in (("pi:y", late_yesterday), ("claude:t", early_today), ("pi:old", local - timedelta(days=20))):
        agent, native = sid.split(":")
        db.execute("insert into session(id, agent, native_id, started_at, last_activity_at) values (%s,%s,%s,%s,%s)",
                   (sid, agent, native, t.astimezone(timezone.utc), t.astimezone(timezone.utc)))
    db.execute("insert into session_summary(session_id, description, summary, waiting_on_user, model, "
               "prompt_version, covers_until, created_at) values ('pi:y','d','s',false,'haiku','v1',%s,%s)",
               (now, early_today))
    db.execute("insert into raw_record(source, file_path, line_no, byte_offset, content_hash, raw_text, ingested_at) "
               "values ('pi','/a',0,0,'h','x',%s)", (late_yesterday,))
    db.execute("insert into raw_file(source, path, content_hash, content, captured_at) "
               "values ('kimi','/s.json','h','{}',%s)", (early_today,))
    db.commit()
    a = stats.activity(db, now, 7)
    assert len(a.days) == 7 and a.days[-1] == local.date() and a.days[0] == local.date() - timedelta(days=6)
    s = {x.name: x.values for x in a.sessions.series}
    assert list(s) == ["claude", "pi", "kimi"]
    assert s["pi"][-2:] == [1, 0] and s["claude"][-2:] == [0, 1] and sum(s["pi"]) == 1   # 20-day-old one dropped
    assert {x.name: x.values for x in a.summaries.series}["ok"][-1] == 1
    raw = {x.name: x.values for x in a.raw.series}
    assert raw["pi"][-2] == 1 and raw["kimi"][-1] == 1
    assert a.sessions.max_total == 1


def test_activity_empty(db):
    a = stats.activity(db, NOW, 30)
    assert len(a.days) == 30 and a.sessions.max_total == 1
    assert all(v == 0 for x in a.raw.series for v in x.values)


# --- ops log: health, run log, ingest problems ---------------------------------------------

I = SETTINGS.ingest_interval_s


def run(db, started, finished="auto", errors=(), new_lines=0, summaries_ok=0):
    from psycopg.types.json import Jsonb
    if finished == "auto":
        finished = started + timedelta(seconds=3)
    db.execute("insert into ingest_run(started_at, finished_at, new_lines, summaries_ok, errors) "
               "values (%s,%s,%s,%s,%s)", (started, finished, new_lines, summaries_ok, Jsonb(list(errors))))
    db.commit()


def ago(seconds):
    return NOW - timedelta(seconds=seconds)


def test_health_unknown(db):
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "unknown" and h.last_run is None


def test_health_ok(db):
    run(db, ago(60))
    h = stats.health(db, NOW, SETTINGS)
    assert (h.status, h.reasons) == ("ok", []) and h.last_run.duration == timedelta(seconds=3)


def test_health_warn_backoff(db):
    run(db, ago(60))
    prompted(db, "claude:f", HOUR_AGO)
    fail(db, "claude:f")
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "warn" and h.reasons == ["1 session in summary backoff"]


def test_health_warn_late(db):
    run(db, ago(2.5 * I))
    assert stats.health(db, NOW, SETTINGS).status == "warn"


def test_health_warn_errors(db):
    run(db, ago(60), errors=[{"stage": "read", "target": "/x", "message": "OSError: nope"}])
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "warn" and "1 error in last cycle" in h.reasons


def test_health_down_stale(db):
    run(db, ago(4 * I))
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "down" and h.reasons[0].startswith("no cycle for")


def test_health_running(db):
    run(db, ago(5 * 60))
    run(db, ago(60), finished=None)
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "ok" and h.running_since == ago(60) and h.last_run.started_at == ago(5 * 60)


def test_health_hung(db):
    run(db, ago(10 * I))
    run(db, ago(4 * I), finished=None)
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "down" and h.reasons[0].startswith("cycle hung since")


def test_health_hung_scales_with_summary_timeout(db):
    from agentsync.config import Settings
    slow = Settings(summary_timeout_s=300)
    run(db, ago(10 * I))
    run(db, ago(4 * I), finished=None)       # 720s < 3*300 + 60 = 960s
    assert stats.health(db, NOW, slow).status == "ok"
    db.execute("update ingest_run set started_at = %s where finished_at is null", (ago(1000),))
    db.commit()
    assert stats.health(db, NOW, slow).status == "down"


def test_health_crashed(db):
    run(db, ago(60), errors=[{"stage": "cycle", "target": "", "message": "RuntimeError: db gone"}])
    h = stats.health(db, NOW, SETTINGS)
    assert h.status == "down" and h.reasons[0] == "last cycle crashed: RuntimeError: db gone"


def test_health_last_data_and_summary(db):
    db.execute("insert into raw_record(source, file_path, line_no, byte_offset, content_hash, raw_text, ingested_at) "
               "values ('pi','/a',0,0,'h','x',%s)", (ago(600),))
    db.execute("insert into raw_file(source, path, content_hash, content, captured_at) "
               "values ('pi','/m.json','h','{}',%s), ('kimi','/t.json','h','{}',%s), ('pi_bridge','/b.json','h','{}',%s)",
               (ago(60), ago(900), ago(10)))
    prompted(db, "pi:s", HOUR_AGO, summary={"description": "D"})
    db.execute("update session_summary set created_at=%s", (ago(300),))
    db.commit()
    h = stats.health(db, NOW, SETTINGS)
    assert h.last_data == {"claude": None, "pi": ago(60), "kimi": ago(900)}
    assert h.last_summary == ago(300)


def test_run_log_counts_idle_between(db):
    run(db, ago(5000), new_lines=4)
    for s in (4000, 3000, 2000):
        run(db, ago(s))
    run(db, ago(1000), new_lines=2)
    run(db, ago(500))
    log = stats.run_log(db)
    assert [r.new_lines for r in log.rows] == [2, 4]
    assert [r.idle_before for r in log.rows] == [3, 0] and log.idle_latest == 1


def test_run_log_includes_running(db):
    run(db, ago(30), finished=None)
    log = stats.run_log(db)
    assert len(log.rows) == 1 and log.rows[0].finished_at is None and log.rows[0].duration is None


def test_ingest_problems_grouped(db):
    e = {"stage": "read", "target": "/x.jsonl", "message": "OSError: nope"}
    for s in (3000, 2000, 1000):
        run(db, ago(s), errors=[e])
    run(db, ago(8 * 86400), errors=[e])          # older than the window
    [p] = stats.ingest_problems(db, NOW)
    assert (p.stage, p.target, p.message, p.count) == ("read", "/x.jsonl", "OSError: nope", 3)
    assert (p.first_seen, p.last_seen) == (ago(3000), ago(1000))


def test_activity_failed_summaries(db):
    now = datetime.now(timezone.utc)
    db.execute("insert into summary_attempt(session_id, started_at, duration_ms, ok, input_chars, prompt_version) "
               "values ('pi:x', %s, 1, false, 1, 'v1'), ('pi:x', %s, 1, true, 1, 'v1')", (now, now))
    db.commit()
    s = {x.name: x.values for x in stats.activity(db, now, 7).summaries.series}
    assert list(s) == ["ok", "failed"] and s["failed"][-1] == 1 and s["ok"][-1] == 0
