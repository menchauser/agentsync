# AGENTS.md

`agentsync` is a single-user, macOS, read-only local index of Claude Code, pi, and Kimi desktop sessions. It incrementally archives source transcripts into PostgreSQL 18, normalizes them for search, generates Claude Haiku summaries, and serves a server-rendered UI at `http://127.0.0.1:8780/`. Stack: Python 3.14, `uv`, FastAPI, Jinja, htmx, psycopg.

## Commands

```bash
uv sync
createdb agentsync && createdb agentsync_test   # one-time; PostgreSQL must be running
uv run agentsync migrate
uv run pytest                      # or: uv run pytest tests/test_search.py
uv run agentsync serve
uv run agentsync ingest --once
uv run agentsync rebuild
uv run agentsync summarize <session-id>
```

`AGENTSYNC_DSN` defaults to `postgresql:///agentsync`; `AGENTSYNC_PROJECTS_DIR` (unset by default) names projects relative to that folder; `AGENTSYNC_SUMMARY_MODEL` defaults to `haiku`; `AGENTSYNC_SUMMARY_CMD` (unset by default) replaces the built-in `claude` CLI invocation; `AGENTSYNC_SUMMARY_TIMEOUT_S` defaults to `120`; `AGENTSYNC_TEST_DSN` defaults to `postgresql:///agentsync_test`. The launchd agent template is `launchd/agentsync.plist.template` (label `io.github.menchauser.agentsync`, install steps in README); logs go to `~/Library/Logs/agentsync.log`.

## Hard rules

- **Never point `AGENTSYNC_TEST_DSN` at a database with real data.** The test fixture runs `DROP SCHEMA public CASCADE`.
- **Never modify, move, or delete source session files.** Ingestion is read-only.
- **Do not run `ingest`, `rebuild`, or `summarize` against the real database unless the user asks.**
- Raw tables (`raw_record`, `raw_file`) are append-only history; never rewrite them. Fix parsing in normalization, then re-derive with `agentsync rebuild`. Exception: `opslog.py` tables are operational, not derived, and `rebuild` leaves them alone. Likewise `session.dropped_activity_at` is user input: `write_session` must never overwrite it.
- Ingestion must stay incremental and idempotent; never advance offsets past an incomplete trailing line.
- Bridged Claude copies of pi sessions are linked to the primary pi session (`ingest/dedup.py`), never listed separately.
- Summarizer: keep the no-session-persistence invocation and cwd exclusion so its own Claude runs are never ingested; redact secrets before sending transcripts to the Claude CLI or custom summary command.
- Web UI stays read-only except the drop/undrop toggle on the session page (same-origin POST only), bound to `127.0.0.1`, with `TrustedHostMiddleware`. No auth or remote access.
- Search must handle Unicode, accents, and non-English text via `textnorm.py` and the PostgreSQL indexes.
- Test fixtures in `tests/fixtures/` are anonymized; never add real transcripts or credentials.

## Layout (`src/agentsync/`)

Data flow: source files → raw tables → normalized tables → summaries and web queries.

- `sources/`: per-agent discovery and parsing into the shared models in `sources/model.py`.
- `ingest/`: `reader.py` (incremental reads, snapshots), `run.py` (ingest pass, rebuild), `store.py` (writes), `dedup.py` (bridge linking).
- `summarize/`: condensing, redaction, Claude CLI calls, retry/backoff, persistence.
- `web/`: FastAPI routes, queries, snippets, Jinja templates, htmx, static assets.
- `migrations/`: numbered SQL files applied in order, tracked in `schema_migrations`.
- `service.py` (Uvicorn + background ingest/summary loop), `cli.py`, `config.py`, `db.py`, `textnorm.py`, `project.py`, `opslog.py` (`/stats` data).

## Making changes

- New source record shape: add a fixture and a focused parser test. Unknown record types stay in raw storage and are ignored by normalization.
- Schema change: add a new numbered migration; never edit an existing one.
- Use parameterized psycopg queries; connections return dict rows.
- Store timestamps in UTC; convert to local time only for display.
- Style: `from __future__ import annotations`, type hints, dataclasses, small modules, server-rendered HTML (no SPA). No formatter or linter, so match surrounding code and don't reformat unrelated code.
- Run focused tests while iterating, then the full `uv run pytest` before finishing.
