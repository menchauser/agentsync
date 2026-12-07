-- Operational log for the /stats page. Not derived from raw data: `agentsync rebuild`
-- never touches these tables, and sessions are referenced by plain text id (no FK).
CREATE TABLE ingest_run (
  id bigserial PRIMARY KEY,
  started_at timestamptz NOT NULL,
  finished_at timestamptz,                 -- null = still running, or killed mid-cycle
  files int NOT NULL DEFAULT 0,
  new_lines int NOT NULL DEFAULT 0,
  snapshots int NOT NULL DEFAULT 0,
  sessions_rebuilt int NOT NULL DEFAULT 0,
  summaries_ok int NOT NULL DEFAULT 0,
  summaries_failed int NOT NULL DEFAULT 0,
  errors jsonb NOT NULL DEFAULT '[]',      -- [{stage, target, message}], capped at 50
  idle boolean GENERATED ALWAYS AS (
    new_lines = 0 AND snapshots = 0 AND sessions_rebuilt = 0
    AND summaries_ok = 0 AND summaries_failed = 0 AND errors = '[]'::jsonb) STORED);
CREATE INDEX ingest_run_started ON ingest_run (started_at DESC);

CREATE TABLE summary_attempt (
  id bigserial PRIMARY KEY,
  session_id text NOT NULL,
  started_at timestamptz NOT NULL,
  duration_ms int NOT NULL,
  ok boolean NOT NULL,
  error_kind text,                         -- timeout | os | exit | cli_error | unparseable | empty | other
  error text,
  input_chars int NOT NULL,                -- length of the condensed transcript sent to the CLI
  cost_usd numeric, input_tokens int, output_tokens int,
  prompt_version text NOT NULL);
CREATE INDEX summary_attempt_started ON summary_attempt (started_at DESC);
CREATE INDEX summary_attempt_session ON summary_attempt (session_id, started_at DESC);
