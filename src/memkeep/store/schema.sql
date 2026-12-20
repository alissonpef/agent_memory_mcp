-- memkeep cumulative schema (latest version). Must equal applying store/migrations/*.sql in order;
-- tests/unit/test_store.py::test_schema_sql_matches_migrations keeps both in sync.
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE schema_version (version INTEGER NOT NULL, applied_at TEXT NOT NULL);

CREATE TABLE repos (
  repo_id          TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  root_path        TEXT,
  remote_url       TEXT,                         -- sanitizado (sem userinfo)
  is_confidential  INTEGER NOT NULL DEFAULT 1,
  allow_cloud_llm  INTEGER NOT NULL DEFAULT 0 CHECK (allow_cloud_llm IN (0,1)),
  created_at       TEXT NOT NULL,
  CHECK (NOT (is_confidential = 1 AND allow_cloud_llm = 1))
);
CREATE TABLE repo_aliases (
  path_norm  TEXT PRIMARY KEY,                    -- casefold no Windows, separador '/', sem barra final
  repo_id    TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE
);

CREATE TABLE ingest_files (
  file_id           INTEGER PRIMARY KEY,
  agent             TEXT NOT NULL,
  path              TEXT NOT NULL UNIQUE,
  format            TEXT NOT NULL CHECK (format IN ('jsonl','json','sqlite')),
  parser_version    TEXT NOT NULL,
  size_bytes        INTEGER NOT NULL,
  mtime_ns          INTEGER NOT NULL,
  committed_offset  INTEGER NOT NULL DEFAULT 0,
  committed_lines   INTEGER NOT NULL DEFAULT 0,
  head_sha256       TEXT,
  tail_sha256       TEXT,
  content_sha256    TEXT,                         -- only for 'json' format (whole file)
  status            TEXT NOT NULL CHECK (status IN ('ok','partial','error','ignored','quarantined','tombstoned')),
  error_count       INTEGER NOT NULL DEFAULT 0,
  bad_lines         INTEGER NOT NULL DEFAULT 0,
  last_error_code   TEXT,
  last_ingested_at  TEXT NOT NULL
);
CREATE INDEX ix_ingest_agent ON ingest_files(agent, status);

CREATE TABLE sessions (
  session_id              TEXT PRIMARY KEY,
  native_session_id       TEXT NOT NULL,
  agent                   TEXT NOT NULL,
  title                   TEXT,
  started_at              TEXT NOT NULL,
  ended_at                TEXT,
  cwd                     TEXT,
  repo_id                 TEXT REFERENCES repos(repo_id),
  git_branch              TEXT,
  git_commit              TEXT,
  branch_source           TEXT NOT NULL DEFAULT 'unknown' CHECK (branch_source IN ('native','git_head_at_ingest','unknown')),
  parent_session_id       TEXT REFERENCES sessions(session_id),
  forked_from_session_id  TEXT,
  cli_version             TEXT,
  format_version          TEXT NOT NULL,
  status                  TEXT NOT NULL DEFAULT 'live' CHECK (status IN ('live','closed')),
  is_sidechain            INTEGER NOT NULL DEFAULT 0,
  leaf_message_id         TEXT,
  message_count           INTEGER NOT NULL DEFAULT 0,
  active_message_count    INTEGER NOT NULL DEFAULT 0,
  discarded_message_count INTEGER NOT NULL DEFAULT 0,
  tombstoned              INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_sessions_repo_branch ON sessions(repo_id, git_branch, ended_at);

CREATE TABLE session_files (
  session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  file_id    INTEGER NOT NULL REFERENCES ingest_files(file_id) ON DELETE CASCADE,
  PRIMARY KEY (session_id, file_id)
);

CREATE TABLE messages (
  message_id        TEXT PRIMARY KEY,
  native_id         TEXT NOT NULL,
  session_id        TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  parent_id         TEXT,
  agent             TEXT NOT NULL,
  role              TEXT NOT NULL,
  kind              TEXT NOT NULL,
  ts                TEXT NOT NULL,
  text              TEXT NOT NULL,               -- SEMPRE redigido
  tool_calls_json   TEXT,                        -- SEMPRE redigido
  tool_result_for   TEXT,
  api_message_id    TEXT,                        -- Claude message.id (sibling closure)
  is_active_branch  INTEGER NOT NULL DEFAULT 1,
  is_sidechain      INTEGER NOT NULL DEFAULT 0,
  inherited         INTEGER NOT NULL DEFAULT 0,
  model             TEXT,
  cwd               TEXT,
  git_branch        TEXT,
  raw_type          TEXT NOT NULL,
  source_file_id    INTEGER REFERENCES ingest_files(file_id),
  source_line       INTEGER,
  source_offset     INTEGER,
  redaction_count   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_messages_session_ts ON messages(session_id, ts);
CREATE INDEX ix_messages_parent ON messages(parent_id);

CREATE TABLE chunks (
  chunk_rowid     INTEGER PRIMARY KEY,
  chunk_id        TEXT NOT NULL UNIQUE,
  session_id      TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
  repo_id         TEXT,
  branch          TEXT,
  agent           TEXT NOT NULL,
  ts_start        TEXT NOT NULL,
  ts_end          TEXT NOT NULL,
  message_ids     TEXT NOT NULL,                 -- JSON array
  title           TEXT,
  text            TEXT NOT NULL,
  ident           TEXT NOT NULL,
  is_active       INTEGER NOT NULL DEFAULT 1,
  is_sidechain    INTEGER NOT NULL DEFAULT 0,
  token_estimate  INTEGER NOT NULL,
  content_sha256  TEXT NOT NULL,
  embedded_model  TEXT                           -- NULL = pendente
);
CREATE INDEX ix_chunks_filter ON chunks(repo_id, branch, agent, is_active, ts_end);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
  title, text, ident,
  content = 'chunks', content_rowid = 'chunk_rowid',
  tokenize = "unicode61 remove_diacritics 2",
  prefix = '2 3'
);
CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, title, text, ident) VALUES (new.chunk_rowid, new.title, new.text, new.ident);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, title, text, ident) VALUES ('delete', old.chunk_rowid, old.title, old.text, old.ident);
END;
CREATE TRIGGER chunks_au AFTER UPDATE OF title, text, ident ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, title, text, ident) VALUES ('delete', old.chunk_rowid, old.title, old.text, old.ident);
  INSERT INTO chunks_fts(rowid, title, text, ident) VALUES (new.chunk_rowid, new.title, new.text, new.ident);
END;

CREATE TABLE embed_queue (
  chunk_rowid  INTEGER PRIMARY KEY REFERENCES chunks(chunk_rowid) ON DELETE CASCADE,
  model        TEXT NOT NULL,
  enqueued_at  TEXT NOT NULL,
  attempts     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE decisions (
  decision_rowid  INTEGER PRIMARY KEY,
  decision_id     TEXT NOT NULL UNIQUE,
  repo_id         TEXT NOT NULL REFERENCES repos(repo_id),
  branch          TEXT,
  topic           TEXT NOT NULL,
  title           TEXT NOT NULL,
  statement       TEXT NOT NULL,
  rationale       TEXT,
  alternatives    TEXT,                          -- JSON array
  status          TEXT NOT NULL CHECK (status IN ('active','superseded','retracted','pending_review')),
  superseded_by   TEXT REFERENCES decisions(decision_id),
  valid_from      TEXT NOT NULL,
  valid_to        TEXT,
  confidence      REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  created_by      TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  embedded_model  TEXT,
  CHECK ((status = 'superseded') = (superseded_by IS NOT NULL)),
  CHECK (status != 'superseded' OR valid_to IS NOT NULL)
);
CREATE INDEX ix_decisions_scope ON decisions(repo_id, branch, topic, status);

CREATE VIRTUAL TABLE decisions_fts USING fts5(
  title, statement, rationale, topic,
  content = 'decisions', content_rowid = 'decision_rowid',
  tokenize = "unicode61 remove_diacritics 2"
);
CREATE TRIGGER decisions_ai AFTER INSERT ON decisions BEGIN
  INSERT INTO decisions_fts(rowid, title, statement, rationale, topic) VALUES (new.decision_rowid, new.title, new.statement, new.rationale, new.topic);
END;
CREATE TRIGGER decisions_ad AFTER DELETE ON decisions BEGIN
  INSERT INTO decisions_fts(decisions_fts, rowid, title, statement, rationale, topic) VALUES ('delete', old.decision_rowid, old.title, old.statement, old.rationale, old.topic);
END;
CREATE TRIGGER decisions_au AFTER UPDATE OF title, statement, rationale, topic ON decisions BEGIN
  INSERT INTO decisions_fts(decisions_fts, rowid, title, statement, rationale, topic) VALUES ('delete', old.decision_rowid, old.title, old.statement, old.rationale, old.topic);
  INSERT INTO decisions_fts(rowid, title, statement, rationale, topic) VALUES (new.decision_rowid, new.title, new.statement, new.rationale, new.topic);
END;

CREATE TABLE decision_evidence (
  decision_id  TEXT NOT NULL REFERENCES decisions(decision_id) ON DELETE CASCADE,
  message_id   TEXT NOT NULL REFERENCES messages(message_id),
  quote        TEXT NOT NULL,
  PRIMARY KEY (decision_id, message_id)
);

CREATE TABLE decision_links (
  src_decision_id  TEXT NOT NULL REFERENCES decisions(decision_id) ON DELETE CASCADE,
  dst_decision_id  TEXT NOT NULL REFERENCES decisions(decision_id) ON DELETE CASCADE,
  relation         TEXT NOT NULL CHECK (relation IN ('supersedes','duplicates','conflicts','refines')),
  confidence       REAL NOT NULL,
  created_by       TEXT NOT NULL,
  created_at       TEXT NOT NULL,
  PRIMARY KEY (src_decision_id, dst_decision_id, relation),
  CHECK (src_decision_id != dst_decision_id)
);

CREATE TABLE review_queue (
  review_id    TEXT PRIMARY KEY,
  kind         TEXT NOT NULL CHECK (kind IN ('new_decision','supersede','conflict')),
  payload      TEXT NOT NULL,                    -- JSON (DecisionCandidate + RelationJudgement), redigido
  status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','accepted','rejected','edited')),
  created_at   TEXT NOT NULL,
  resolved_at  TEXT
);

CREATE TABLE redaction_events (
  id           INTEGER PRIMARY KEY,
  message_id   TEXT,                             -- NULL se for em tool args antes do message_id
  rule_id      TEXT NOT NULL,
  fingerprint  TEXT NOT NULL,                    -- HMAC-SHA256(secret, sal_local)[:8]; NUNCA o valor
  field        TEXT NOT NULL,                    -- 'text' | 'tool_args' | 'tool_result' | 'title'
  created_at   TEXT NOT NULL
);

CREATE TABLE llm_calls (
  id             INTEGER PRIMARY KEY,
  provider       TEXT NOT NULL,                  -- 'ollama' | 'gemini' | 'fake'
  model          TEXT NOT NULL,
  purpose        TEXT NOT NULL,                  -- 'extract' | 'judge' | 'handoff_summary' | 'eval_judge'
  is_cloud       INTEGER NOT NULL,
  repo_id        TEXT,
  input_tokens   INTEGER,
  output_tokens  INTEGER,
  latency_ms     INTEGER,
  status         TEXT NOT NULL,                  -- 'ok' | 'rate_limited' | 'error' | 'blocked_policy'
  created_at     TEXT NOT NULL
);

CREATE TABLE ratelimit_state (
  bucket       TEXT PRIMARY KEY,                 -- ex. 'gemini:gemini-3.5-flash-lite:rpd'
  window_start TEXT NOT NULL,
  used         INTEGER NOT NULL
);

CREATE TABLE consolidation_state (
  session_id         TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
  last_message_ts    TEXT,
  langgraph_thread   TEXT,
  status             TEXT NOT NULL CHECK (status IN ('pending','running','done','failed','skipped_policy')),
  updated_at         TEXT NOT NULL
);

CREATE TABLE tombstones (
  kind TEXT NOT NULL CHECK (kind IN ('session','repo','file')),
  key  TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (kind, key)
);

-- v2
CREATE INDEX ix_messages_native ON messages(native_id, agent);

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
