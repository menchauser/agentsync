from agentsync.summarize.condense import condense, redact


def test_redact():
    assert "sk-ant-abc" not in redact("key sk-ant-abcdefghijklmn here")
    assert redact("password = hunter2hunter2") == "password = [REDACTED]"
    assert redact("plain text") == "plain text"
    assert "ghp_" not in redact("token ghp_" + "a" * 30)
    assert "AKIA" not in redact("AKIAABCDEFGHIJKLMNOP")
    assert redact("Authorization: Bearer abcdefghijklmnopqrstu") == "Authorization: Bearer [REDACTED]"
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
    assert "MIIabc" not in redact(f"x {pem} y")
    assert redact('API_KEY="abcdefgh1234"') == 'API_KEY="[REDACTED]"'


def insert_session_with_messages(db, sid, n, each_chars):
    db.execute("insert into session(id, agent, native_id) values (%s,'pi',%s)", (sid, sid))
    for i in range(n):
        body = f"msg {i} " + "x" * (each_chars - 2 * len(f"msg {i} ")) + f" msg {i}"
        db.execute("insert into message(session_id, seq, role, text, text_norm) values (%s,%s,%s,%s,%s)",
                   (sid, i, "user" if i % 2 == 0 else "assistant", body, body))


def test_condense_keeps_head_and_tail(db):
    insert_session_with_messages(db, "pi:long", n=300, each_chars=1000)
    out = condense(db, "pi:long", max_chars=60_000)
    assert len(out) <= 60_000 and "items omitted" in out
    assert out.startswith("[user] msg 0") and out.rstrip().endswith("msg 299")
    assert "msg 2 " in out and "msg 3 " not in out          # head ends at 2nd user message
    assert "msg 280 " in out and "msg 279 " not in out      # last 20 items


def test_condense_short_session_untouched(db):
    insert_session_with_messages(db, "pi:short", n=4, each_chars=100)
    out = condense(db, "pi:short")
    assert "omitted" not in out and out.count("\n") == 3


def test_condense_still_too_long_shrinks(db):
    insert_session_with_messages(db, "pi:huge", n=40, each_chars=5000)
    out = condense(db, "pi:huge", max_chars=20_000)
    assert len(out) <= 20_000 and out.rstrip().endswith("msg 39")


def test_condense_formats_tools(db):
    db.execute("insert into session(id, agent, native_id) values ('pi:t','pi','t')")
    db.execute("insert into message(session_id, seq, role, text, text_norm) values ('pi:t',0,'user','go','go')")
    db.execute("insert into tool_call(session_id, seq, name, input_summary) values ('pi:t',1,'Bash','{\"command\": \"ls\"}')")
    db.execute("insert into message(session_id, seq, role, text, text_norm) values ('pi:t',2,'tool',%s,'')", ("o" * 1000,))
    db.execute("insert into message(session_id, seq, role, text, text_norm) values ('pi:t',3,'assistant','done','done')")
    lines = condense(db, "pi:t").splitlines()
    assert lines[1] == '[tool: Bash] {"command": "ls"}'
    assert lines[2].startswith("[tool output] ooo") and len(lines[2]) <= len("[tool output] ") + 301
    assert lines[3] == "[assistant] done"


def test_condense_impossible_budget_terminates(db):
    insert_session_with_messages(db, "pi:many", n=40, each_chars=100)
    out = condense(db, "pi:many", max_chars=500)
    assert out.startswith("[user] msg 0")


def test_redact_json_shaped_and_project_keys():
    assert "abcdefgh12345678" not in redact('{"api_key": "abcdefgh12345678"}')
    assert "hunter2hunter2" not in redact('"password":"hunter2hunter2"')
    assert "eyJhbGciOiJIUzI1" not in redact('{"access": "eyJhbGciOiJIUzI1NiJ9.x"}')
    assert "refreshtok12345" not in redact('{"refresh_token": "refreshtok12345"}')
    assert "AbCdEf" not in redact("key sk-proj-AbCdEfGhIjKlMnOpQrSt-UvWxYz012345")
    assert redact('{"name": "plain value here"}') == '{"name": "plain value here"}'
