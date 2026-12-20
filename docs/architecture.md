# Architecture

`memkeep` is a local-first unified memory daemon and MCP server for coding agents (Claude Code, Codex CLI, Gemini CLI, and Antigravity).

## Package Layout (`src/memkeep/`)

```text
cli.py              Typer CLI entry point (daemon, search, ingest, eval, bench, export/backup)
daemon.py           Single-writer daemon (`memkeep serve`), background ingest & embedding workers
backend.py          Unified `LocalBackend` shared by MCP tools, REST API, Web UI, and CLI
config.py           Single `Settings` object (`pydantic-settings`), env + TOML precedence
paths.py            Platform-aware agent transcript discovery, data/config paths, OneDrive check
netguard.py         Socket & env guard blocking non-loopback connections when `--offline` is set
scheduler.py        Persistent one-shot task scheduler for local agent resumption
portability.py      Consistent SQLite backup (`VACUUM INTO`) and JSONL export
metrics.py          In-process Prometheus counters and histograms
logging_setup.py    Structured JSON logger that never emits transcript content

models/             Pure Pydantic contracts (canonical records, search, handoff, decisions, guards)
parsers/            Agent-specific transcript readers (`claude_code`, `codex`, `gemini_cli`, `antigravity`)
redact/             Secret detection (`gitleaks` rules + `detect-secrets` + entropy) & `RedactedText`
store/              SQLite + FTS5 persistence (`db.py`, `repo.py`, migrations) and Chroma `VectorStore`
ingest/             Incremental scanner, watchdog watcher, chunker, git/repo resolver, anti-echo filter
embed/              `Embedder` protocol + `sentence-transformers`, `ollama`, and `HashEmbedder`
search/             Hybrid RRF fusion (`lexical` + `dense`), superseded-decision ordering, budgeted reranker
handoff/            Deterministic extractive handoff builder + optional citation-checked LLM rewrite
llm/                Provider policy (`is_confidential` / `allow_cloud_llm`), rate limiter, gateway
consolidate/        LangGraph decision extraction, supersede verification, and human-review interrupts
mcp_server/         Streamable HTTP MCP server (`/mcp`) and lightweight stdio shim (`memkeep mcp`)
web/                FastAPI app, bearer-protected `/api/*`, Jinja2 + vendored HTMX UI
eval/               Offline evaluation suites, synthetic dataset generator, external converters, MLflow tracker
```

## Data Flow & Boundaries

1. **Ingestion (`parsers/` -> `redact/` -> `ingest/` -> `store/`):**
   Transcripts are parsed incrementally, filtered for anti-echo (`mcp__memkeep__*` calls), redacted before persistence (`RedactedText`), and stored in SQLite (WAL + FTS5) with active-branch flags. Chunks on active branches are queued for dense embedding in Chroma.
2. **Query & Handoff (`mcp_server/` / `web/` / `cli.py` -> `backend.py` -> `search/` / `handoff/`):**
   External boundaries validate inputs with Pydantic models and delegate to `LocalBackend`. Search fuses four rankers (chunk lexical, chunk dense, decision lexical, decision dense) via RRF and enforces superseded-decision ordering before and after optional reranking.
3. **Decision Consolidation (`consolidate/` -> `llm/`):**
   Heuristic pre-filtering selects candidate windows; the LLM gateway enforces `RedactedText`, local-only defaults (`ADR 0003`), and SQLite token-bucket quotas for opt-in cloud calls. Low-confidence or ambiguous links pause in a human-review queue.

## Dependency Rules

- `eval/` (including `eval/synthetic/` and `eval/converters/`) must never be imported by runtime serving paths (`daemon`, `backend`, `mcp_server`, `web`).
- `models/` defines pure data schemas; secret checking at runtime is injected or kept in `redact/`.
- `memkeep serve` is the single writer to SQLite and Chroma (`ADR 0001`). `memkeep mcp` forwards calls over loopback HTTP and falls back to read-only SQLite lexical search if the daemon is unavailable.

## Test Dataset Exception

- `datasets/synthetic/v1/` is versioned at the repository root rather than `tests/fixtures/` (see [ADR-0004](adr/0004-synthetic-dataset-root.md)) so contract fixtures, `MANIFEST.json` byte-exact integrity checks (`assert_cloud_allowed`), and `docker/compose.yaml` demo mounts share a single canonical path. All tests run offline (`_no_network` fixture).
