-- user input: last_activity_at at the moment the session was dropped from the waiting list.
-- Not derived; ingest/rebuild must never overwrite it.
ALTER TABLE session ADD COLUMN dropped_activity_at timestamptz;
