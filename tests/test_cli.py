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


def test_serve_binds_localhost(monkeypatch, fixture_settings):
    import agentsync.service as service
    seen = {}
    monkeypatch.setattr(service.uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(service, "start_background", lambda settings: seen.setdefault("bg", True))
    assert main(["serve"], settings=fixture_settings) == 0
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8780 and seen["bg"] is True
