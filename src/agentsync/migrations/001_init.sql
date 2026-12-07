CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE source_file (
  path text PRIMARY KEY, source text NOT NULL, session_id text,
  inode bigint, size bigint NOT NULL DEFAULT 0,
  read_offset bigint NOT NULL DEFAULT 0, next_line_no int NOT NULL DEFAULT 0,
  last_seen_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE raw_record (
  id bigserial PRIMARY KEY, source text NOT NULL, file_path text NOT NULL,
  line_no int NOT NULL, byte_offset bigint NOT NULL, content_hash text NOT NULL,
  ingested_at timestamptz NOT NULL DEFAULT now(),
  data jsonb, raw_text text,                      -- raw_text only when data IS NULL
  UNIQUE (source, file_path, line_no, content_hash));
CREATE TABLE raw_file (
  id bigserial PRIMARY KEY, source text NOT NULL, path text NOT NULL,
  content_hash text NOT NULL, captured_at timestamptz NOT NULL DEFAULT now(),
  content text NOT NULL, UNIQUE (path, content_hash));
CREATE TABLE session (
  id text PRIMARY KEY, agent text NOT NULL, native_id text NOT NULL,
  parent_id text, duplicate_of text,
  cwd text, project text, git_branch text, entrypoint text, native_title text,
  first_user_text text, started_at timestamptz, last_activity_at timestamptz,
  excluded boolean NOT NULL DEFAULT false,
  summary_attempts int NOT NULL DEFAULT 0, summary_next_try_at timestamptz,
  summary_error text);
CREATE INDEX session_activity ON session (last_activity_at DESC);
CREATE TABLE message (
  id bigserial PRIMARY KEY,
  session_id text NOT NULL REFERENCES session(id) ON DELETE CASCADE,
  seq int NOT NULL, native_id text, parent_native_id text,
  role text NOT NULL CHECK (role IN ('user','assistant','tool','summary')),
  ts timestamptz, model text, text text NOT NULL, text_norm text NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', text_norm)) STORED,
  UNIQUE (session_id, seq));
CREATE INDEX message_tsv ON message USING gin (tsv);
CREATE INDEX message_trgm ON message USING gin (text_norm gin_trgm_ops);
CREATE TABLE llm_call (
  id bigserial PRIMARY KEY,
  session_id text NOT NULL REFERENCES session(id) ON DELETE CASCADE,
  ts timestamptz, provider text, model text,
  input_tokens int NOT NULL DEFAULT 0, output_tokens int NOT NULL DEFAULT 0,
  cache_read_tokens int NOT NULL DEFAULT 0, cache_write_tokens int NOT NULL DEFAULT 0,
  cost_usd numeric, duration_ms int);
CREATE TABLE tool_call (
  id bigserial PRIMARY KEY,
  session_id text NOT NULL REFERENCES session(id) ON DELETE CASCADE,
  seq int NOT NULL, ts timestamptz, name text NOT NULL, input_summary text,
  is_error boolean NOT NULL DEFAULT false);
CREATE TABLE session_summary (
  id bigserial PRIMARY KEY, session_id text NOT NULL REFERENCES session(id),
  description text NOT NULL, summary text NOT NULL,
  waiting_on_user boolean NOT NULL, next_action text,
  model text NOT NULL, prompt_version text NOT NULL,
  covers_until timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
