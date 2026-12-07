from agentsync.cli import main


def test_cli_ingest_once(db, fixture_settings, capsys):
    assert main(["ingest", "--once"], settings=fixture_settings) == 0
    assert "sessions_rebuilt" in capsys.readouterr().out


def test_cli_rebuild(db, fixture_settings, capsys):
    main(["ingest", "--once"], settings=fixture_settings)
    assert main(["rebuild"], settings=fixture_settings) == 0
    assert "rebuilt" in capsys.readouterr().out


def test_cli_unknown_command():
    assert main(["nope"]) != 0


def test_cli_summarize_unknown_session(db, fixture_settings):
    assert main(["summarize", "pi:missing"], settings=fixture_settings) != 0


def test_cli_summarize_model_override(db, fixture_settings, monkeypatch):
    seen = {}

    def fake_summarize(conn, sid, settings):
        seen["sid"] = sid
        seen["model"] = settings.summary_model
        return False

    monkeypatch.setattr("agentsync.summarize.worker.summarize_session", fake_summarize)
    assert main(["summarize", "pi:abc", "--model", "claude-haiku-5-5"], settings=fixture_settings) == 1
    assert seen == {"sid": "pi:abc", "model": "claude-haiku-5-5"}


def test_cli_summarize_invalid_model(db, fixture_settings, capsys):
    assert main(["summarize", "pi:abc", "--model=-bad"], settings=fixture_settings) == 2
    assert "invalid --model" in capsys.readouterr().err


def test_serve_binds_localhost(monkeypatch, fixture_settings):
    import agentsync.service as service
    seen = {}
    monkeypatch.setattr(service.uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(service, "start_background", lambda settings: seen.setdefault("bg", True))
    assert main(["serve"], settings=fixture_settings) == 0
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8780 and seen["bg"] is True
