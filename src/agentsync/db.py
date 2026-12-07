"""Database connection and migrations."""
from __future__ import annotations

from importlib import resources

import psycopg
from psycopg.rows import dict_row

from agentsync.config import default_dsn


def connect(dsn: str | None = None) -> psycopg.Connection:
    return psycopg.connect(dsn or default_dsn(), row_factory=dict_row, autocommit=False)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply pending migrations/*.sql in filename order; return applied versions."""
    with conn.transaction():
        conn.execute(
            "create table if not exists schema_migrations("
            "version text primary key, applied_at timestamptz default now())")
        done = {r["version"] for r in conn.execute("select version from schema_migrations")}
        files = sorted(
            (f for f in resources.files("agentsync.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name)
        applied = []
        for f in files:
            version = f.name.removesuffix(".sql")
            if version in done:
                continue
            conn.execute(f.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations(version) values (%s)", (version,))
            applied.append(version)
    conn.commit()
    return applied
