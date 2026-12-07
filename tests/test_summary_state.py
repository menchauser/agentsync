from datetime import datetime, timedelta, timezone

from agentsync.summarize.state import STATES, SUMMARY_STATUS

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
HOUR_AGO = NOW - timedelta(hours=1)


def add(db, sid, last, *, user=True, covers=None, error=None, next_try=None, parent=None, dup=None,
        excluded=False):
    db.execute(
        "insert into session(id, agent, native_id, parent_id, duplicate_of, excluded, started_at, last_activity_at, "
        "summary_error, summary_next_try_at, summary_attempts) values (%s,'pi',%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (sid, sid, parent, dup, excluded, last - timedelta(minutes=5) if last else None, last, error, next_try,
         1 if error else 0))
    if user:
        db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,0,'user','x','x')", (sid,))
    if covers is not None:
        db.execute("insert into session_summary(session_id, description, summary, waiting_on_user, model, "
                   "prompt_version, covers_until) values (%s,'d','s',false,'haiku','v1',%s)", (sid, covers))
    db.commit()


def status(db, quiet=10):
    rows = db.execute(f"with st as ({SUMMARY_STATUS}) select id, state, due from st", {"now": NOW, "quiet": quiet})
    return {r["id"]: (r["state"], r["due"]) for r in rows}


def test_states_and_due(db):
    add(db, "pi:ok", HOUR_AGO, covers=HOUR_AGO)
    add(db, "pi:stale", HOUR_AGO, covers=HOUR_AGO - timedelta(hours=1))
    add(db, "pi:never", HOUR_AGO)
    add(db, "pi:fail-wait", HOUR_AGO, error="timeout after 120s", next_try=NOW + timedelta(hours=1))
    add(db, "pi:fail-due", HOUR_AGO, covers=HOUR_AGO - timedelta(hours=1), error="exit 1",
        next_try=NOW - timedelta(minutes=1))
    add(db, "pi:active", NOW - timedelta(minutes=5), error="exit 1")
    add(db, "pi:noprompt", HOUR_AGO, user=False)
    add(db, "pi:nolast", None)
    assert status(db) == {
        "pi:ok": ("ok", False),
        "pi:stale": ("stale", True),
        "pi:never": ("never", True),
        "pi:fail-wait": ("failing", False),
        "pi:fail-due": ("failing", True),
        "pi:active": ("active", False),
        "pi:noprompt": ("no_prompts", False),
        "pi:nolast": ("active", False),
    }
    assert {s for s, _ in status(db).values()} <= set(STATES)


def test_latest_summary_decides(db):
    add(db, "pi:x", HOUR_AGO, covers=HOUR_AGO - timedelta(hours=2))
    db.execute("insert into session_summary(session_id, description, summary, waiting_on_user, model, "
               "prompt_version, covers_until) values ('pi:x','d','s',false,'haiku','v1',%s)", (HOUR_AGO,))
    db.commit()
    assert status(db)["pi:x"] == ("ok", False)


def test_only_primary_sessions(db):
    add(db, "pi:p", HOUR_AGO)
    add(db, "pi:p/run/run-0", HOUR_AGO, parent="pi:p")
    add(db, "pi:copy", HOUR_AGO, dup="pi:p")
    add(db, "pi:ex", HOUR_AGO, excluded=True)
    assert set(status(db)) == {"pi:p"}
