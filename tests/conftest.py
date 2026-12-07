import os

import pytest

TEST_DSN = os.environ.get("AGENTSYNC_TEST_DSN", "postgresql:///agentsync_test")


@pytest.fixture(scope="session")
def _migrated_db():
    from agentsync.db import connect, migrate

    conn = connect(TEST_DSN)
    conn.execute("drop schema public cascade")
    conn.execute("create schema public")
    conn.commit()
    migrate(conn)
    conn.close()
    return TEST_DSN


@pytest.fixture
def db(_migrated_db):
    from agentsync.db import connect

    conn = connect(_migrated_db)
    tables = [r["tablename"] for r in conn.execute(
        "select tablename from pg_tables where schemaname='public' "
        "and tablename <> 'schema_migrations'")]
    if tables:
        conn.execute("truncate " + ", ".join(tables) + " restart identity cascade")
    conn.commit()
    yield conn
    conn.rollback()
    conn.close()


FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


def load_fixture(rel: str) -> list[dict]:
    import json
    return [json.loads(l) for l in (FIXTURES / rel).read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture
def roots_fixture():
    from agentsync.config import Roots
    return Roots(claude_projects=FIXTURES / "claude", pi_sessions=FIXTURES / "pi",
                 pi_bridge=FIXTURES / "bridge", kimi_home=FIXTURES / "kimi/home",
                 kimi_agent_dir=FIXTURES / "kimi/agent")


@pytest.fixture
def fixture_settings(tmp_path):
    import shutil

    from agentsync.config import Roots, Settings
    root = tmp_path / "fixtures"
    shutil.copytree(FIXTURES, root)
    roots = Roots(claude_projects=root / "claude", pi_sessions=root / "pi", pi_bridge=root / "bridge",
                  kimi_home=root / "kimi/home", kimi_agent_dir=root / "kimi/agent")
    return Settings(dsn=TEST_DSN, roots=roots, summarizer_cwd=tmp_path / "summ")


@pytest.fixture
def client(db):
    from fastapi.testclient import TestClient

    from agentsync.config import Settings
    from agentsync.web.app import create_app
    return TestClient(create_app(Settings(dsn=TEST_DSN)))
