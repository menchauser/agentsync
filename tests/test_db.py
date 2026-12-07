def test_migrate_is_idempotent(db):
    from agentsync.db import migrate
    assert migrate(db) == []          # fixture already migrated
    tables = {r["tablename"] for r in db.execute(
        "select tablename from pg_tables where schemaname='public'")}
    assert {"source_file", "raw_record", "raw_file", "session", "message",
            "llm_call", "tool_call", "session_summary", "schema_migrations",
            "ingest_run", "summary_attempt"} <= tables


def test_message_tsv_is_generated(db):
    db.execute("insert into session(id, agent, native_id) values ('pi:x','pi','x')")
    db.execute("insert into message(session_id, seq, role, text, text_norm) "
               "values ('pi:x', 0, 'user', 'Ἀλλά', 'αλλα')")
    assert db.execute("select count(*) c from message where tsv @@ "
                      "websearch_to_tsquery('simple','αλλα')").fetchone()["c"] == 1


def test_ingest_run_idle_is_generated(db):
    db.execute("insert into ingest_run(started_at) values (now())")
    db.execute("insert into ingest_run(started_at, errors) values (now(), '[{\"stage\": \"read\"}]')")
    db.execute("insert into ingest_run(started_at, new_lines) values (now(), 3)")
    assert [r["idle"] for r in db.execute("select idle from ingest_run order by id")] == [True, False, False]
