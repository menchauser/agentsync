from agentsync.ingest.reader import read_new_lines, snapshot_file


def test_reads_incrementally(db, tmp_path):
    f = tmp_path / "s.jsonl"; f.write_text('{"a":1}\n{"a":2}\n')
    assert read_new_lines(db, "pi", f, "pi:s") == 2
    with f.open("a") as h: h.write('{"a":3}\n')
    assert read_new_lines(db, "pi", f, "pi:s") == 1
    assert [r["data"]["a"] for r in db.execute(
        "select data from raw_record order by line_no")] == [1, 2, 3]
    assert db.execute("select session_id from source_file").fetchone()["session_id"] == "pi:s"


def test_partial_last_line_deferred(db, tmp_path):
    f = tmp_path / "s.jsonl"; f.write_text('{"a":1}\n{"a":')
    assert read_new_lines(db, "pi", f, "pi:s") == 1
    with f.open("a") as h: h.write('2}\n')
    assert read_new_lines(db, "pi", f, "pi:s") == 1
    assert db.execute("select data from raw_record where line_no=1").fetchone()["data"] == {"a": 2}


def test_invalid_json_kept_as_text(db, tmp_path):
    f = tmp_path / "s.jsonl"; f.write_text('not json\n{"a":1}\n')
    assert read_new_lines(db, "pi", f, None) == 2
    row = db.execute("select data, raw_text from raw_record where line_no=0").fetchone()
    assert row["data"] is None and row["raw_text"] == "not json"


def test_rewritten_file_keeps_old_versions(db, tmp_path):
    f = tmp_path / "s.jsonl"; f.write_text('{"a":1}\n{"a":2}\n')
    read_new_lines(db, "pi", f, None)
    f.write_text('{"a":9}\n')                      # shrank -> re-read from 0
    assert read_new_lines(db, "pi", f, None) == 1
    assert db.execute("select count(*) c from raw_record where line_no=0").fetchone()["c"] == 2


def test_snapshot_only_on_change(db, tmp_path):
    f = tmp_path / "t.json"; f.write_text('{"x":1}')
    assert snapshot_file(db, "kimi", f) is True
    assert snapshot_file(db, "kimi", f) is False
    f.write_text('{"x":2}'); assert snapshot_file(db, "kimi", f) is True
    assert snapshot_file(db, "kimi", tmp_path / "missing.json") is False


def test_nul_chars_sanitized(db, tmp_path):
    # Postgres jsonb/text reject \u0000; the line must still be stored as JSON
    f = tmp_path / "s.jsonl"; f.write_text('{"a":"x\\u0000y"}\n')
    assert read_new_lines(db, "pi", f, None) == 1
    assert db.execute("select data from raw_record").fetchone()["data"] == {"a": "x�y"}


def test_snapshot_reverted_content_is_latest(db, tmp_path):
    f = tmp_path / "t.json"
    for c in ('{"x":1}', '{"x":2}', '{"x":1}'):
        f.write_text(c); assert snapshot_file(db, "kimi", f) is True
    latest = db.execute("select content from raw_file order by captured_at desc, id desc limit 1").fetchone()
    assert latest["content"] == '{"x":1}'
