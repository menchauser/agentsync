import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from agentsync import opslog, service
from agentsync.ingest.run import IngestError, IngestStats

GOOD = {"description": "Did a thing", "summary": "It was done.", "waiting_on_user": False, "next_action": None}


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch):
    """Any accidental call to the real CLI fails loudly instead of spending money."""
    import agentsync.summarize.claude_cli as cli
    monkeypatch.setattr(cli, "claude_bin", lambda: "/nonexistent/claude")


def ok_runner(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 0, json.dumps({"structured_output": GOOD}), "")


def bad_runner(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 1, "Not logged in", "")


def runs(db):
    return db.execute("select * from ingest_run order by id").fetchall()


def test_run_cycle_records_run(db, fixture_settings):
    stats = service.run_cycle(db, fixture_settings, runner=ok_runner, sleep=lambda s: None)
    [r] = runs(db)
    assert r["finished_at"] >= r["started_at"] and r["files"] == stats.files > 0
    assert r["new_lines"] > 0 and r["sessions_rebuilt"] > 0 and r["snapshots"] > 0
    ok = db.execute("select count(*) c from summary_attempt where ok").fetchone()["c"]
    assert r["summaries_ok"] == ok > 0 and r["summaries_failed"] == 0
    assert r["errors"] == [] and r["idle"] is False


def test_second_cycle_is_idle(db, fixture_settings):
    service.run_cycle(db, fixture_settings, summarize=False)
    service.run_cycle(db, fixture_settings, summarize=False)
    assert [r["idle"] for r in runs(db)] == [False, True]


def test_failed_summaries_counted(db, fixture_settings):
    service.run_cycle(db, fixture_settings, runner=bad_runner, sleep=lambda s: None)
    [r] = runs(db)
    assert r["summaries_failed"] > 0 and r["summaries_ok"] == 0


def test_crashed_cycle_recorded(db, fixture_settings, monkeypatch):
    def boom(conn, settings):
        raise RuntimeError("db gone")
    monkeypatch.setattr(service, "ingest_once", boom)
    with pytest.raises(RuntimeError):
        service.run_cycle(db, fixture_settings, summarize=False)
    [r] = runs(db)
    assert r["finished_at"] is not None
    assert r["errors"] == [{"stage": "cycle", "target": "", "message": "RuntimeError: db gone"}]


def test_errors_capped(db):
    now = datetime.now(timezone.utc)
    run_id = opslog.start_run(db, now)
    stats = IngestStats(errors=[IngestError("read", f"/f{i}", "x") for i in range(60)])
    opslog.finish_run(db, run_id, now, stats, 0, 0)
    assert len(runs(db)[0]["errors"]) == opslog.MAX_ERRORS == 50


def test_prune_idle_runs(db):
    now = datetime.now(timezone.utc)
    for days, lines in ((8, 0), (6, 0), (30, 5)):
        db.execute("insert into ingest_run(started_at, finished_at, new_lines) values (%s,%s,%s)",
                   (now - timedelta(days=days), now - timedelta(days=days), lines))
    db.execute("insert into summary_attempt(session_id, started_at, duration_ms, ok, input_chars, prompt_version) "
               "values ('pi:x', %s, 1, true, 1, 'v1')", (now - timedelta(days=30),))
    db.commit()
    assert opslog.prune_idle_runs(db, now) == 1
    assert [(r["new_lines"], r["idle"]) for r in runs(db)] == [(0, True), (5, False)]
    assert db.execute("select count(*) c from summary_attempt").fetchone()["c"] == 1


def test_cli_ingest_once_records_run(db, fixture_settings):
    from agentsync.cli import main
    assert main(["ingest", "--once"], settings=fixture_settings) == 0
    assert len(runs(db)) == 1
    assert db.execute("select count(*) c from summary_attempt").fetchone()["c"] == 0
