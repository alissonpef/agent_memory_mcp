-- v3: per-call token usage reported by coding agents (deduplicated per call id).
CREATE TABLE token_usage (
  usage_id            TEXT PRIMARY KEY,
  session_id          TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  agent               TEXT NOT NULL,
  model               TEXT,
  ts                  TEXT NOT NULL,
  is_sidechain        INTEGER NOT NULL DEFAULT 0,
  input_tokens        INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens   INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens       INTEGER NOT NULL DEFAULT 0,
  reasoning_tokens    INTEGER NOT NULL DEFAULT 0,
  source_file_id      INTEGER REFERENCES ingest_files(file_id) ON DELETE CASCADE,
  source_line         INTEGER,
  source_offset       INTEGER
);
CREATE INDEX ix_token_usage_ts ON token_usage(ts);
CREATE INDEX ix_token_usage_session ON token_usage(session_id, ts);
CREATE INDEX ix_token_usage_agent_model ON token_usage(agent, model, ts);
