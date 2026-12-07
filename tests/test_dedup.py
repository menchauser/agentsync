import json
from datetime import datetime, timedelta, timezone

from agentsync.ingest.dedup import link_duplicates

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def session(db, sid, start, end=None, entrypoint=None, parent=None, first=None):
    agent, native = sid.split(":", 1)
    db.execute("insert into session(id, agent, native_id, parent_id, entrypoint, started_at, last_activity_at, first_user_text) "
               "values (%s,%s,%s,%s,%s,%s,%s,%s)",
               (sid, agent, native, parent, entrypoint, start, end or start + timedelta(hours=1), first))


def user_msgs(db, sid, *texts):
    for i, t in enumerate(texts):
        db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,%s,'user',%s,%s)",
                   (sid, i * 2, t, t.lower()))


def mapping(db, cc_id):
    db.execute("insert into raw_file(source, path, content_hash, content) values ('pi_bridge', %s, %s, %s)",
               (f"/b/sessions/{cc_id}.json", cc_id, json.dumps({"ccSessionId": cc_id})))


def dup(db, sid):
    return db.execute("select duplicate_of from session where id=%s", (sid,)).fetchone()["duplicate_of"]


def pi_abc(db):
    session(db, "pi:abc", T0)
    user_msgs(db, "pi:abc", "fix the  build", "now commit")


def test_mapped_copy_linked(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="cli", first="fix the build")
    mapping(db, "c1")
    assert link_duplicates(db) == 1 and dup(db, "claude:c1") == "pi:abc"


def test_unmapped_sdk_ts_copy_linked(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="sdk-ts", first="fix the build")
    link_duplicates(db)
    assert dup(db, "claude:c1") == "pi:abc"


def test_two_copies_one_pi_session(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="sdk-ts", first="fix the build")
    session(db, "claude:c2", T0 + timedelta(minutes=30), entrypoint="sdk-ts", first="now commit")
    assert link_duplicates(db) == 2
    assert dup(db, "claude:c1") == dup(db, "claude:c2") == "pi:abc"


def test_child_copy_links_to_child(db):
    pi_abc(db)
    session(db, "pi:abc/run1/run-0", T0 + timedelta(minutes=10), parent="pi:abc")
    user_msgs(db, "pi:abc/run1/run-0", "review the code")
    session(db, "claude:c3", T0 + timedelta(minutes=10, seconds=1), entrypoint="sdk-ts", first="review the code")
    link_duplicates(db)
    assert dup(db, "claude:c3") == "pi:abc/run1/run-0"


def test_prefers_first_prompt_then_closest(db):
    pi_abc(db)
    session(db, "pi:other", T0 + timedelta(minutes=2))
    user_msgs(db, "pi:other", "something", "fix the build")
    session(db, "claude:c1", T0 + timedelta(minutes=3), entrypoint="sdk-ts", first="fix the build")
    link_duplicates(db)
    assert dup(db, "claude:c1") == "pi:abc"


def test_cli_session_never_linked(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="cli", first="fix the build")
    link_duplicates(db)
    assert dup(db, "claude:c1") is None


def test_time_window(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(days=2), entrypoint="sdk-ts", first="fix the build")
    link_duplicates(db)
    assert dup(db, "claude:c1") is None


def test_links_recomputed(db):
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="sdk-ts", first="unrelated")
    db.execute("update session set duplicate_of='pi:abc' where id='claude:c1'")
    link_duplicates(db)
    assert dup(db, "claude:c1") is None


def test_copy_after_compaction_linked(db):
    pi_abc(db)
    db.execute("insert into message(session_id, seq, role, text, text_norm) values ('pi:abc', 9, 'summary', %s, '')",
               ("## Goal\nBuild agentsync, a local index of sessions " + "x" * 300,))
    first = ("The conversation history before this point was compacted into the following summary:\n\n<summary>\n"
             "## Goal\nBuild agentsync, a local index of sessions " + "x" * 300)
    # bridged copies after a compaction may carry entrypoint "cli" and be missing from the mapping
    session(db, "claude:c9", T0 + timedelta(minutes=50), entrypoint="cli", first=first)
    link_duplicates(db)
    assert dup(db, "claude:c9") == "pi:abc"


def test_mapping_history_is_unioned(db):
    # the bridge overwrites one mapping file per pi session: earlier copies must stay linked
    pi_abc(db)
    session(db, "claude:c1", T0 + timedelta(minutes=1), entrypoint="cli", first="fix the build")
    session(db, "claude:c2", T0 + timedelta(minutes=30), entrypoint="cli", first="now commit")
    for i, cc in enumerate(("c1", "c2")):
        db.execute("insert into raw_file(source, path, content_hash, content, captured_at) "
                   "values ('pi_bridge', '/b/sessions/s-1.json', %s, %s, now() + %s * interval '1 min')",
                   (cc, json.dumps({"ccSessionId": cc}), i))
    assert link_duplicates(db) == 2
