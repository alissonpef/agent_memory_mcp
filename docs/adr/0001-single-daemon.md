# ADR-0001: Single Index-Owner Daemon; Stdio MCP Servers Are Shims

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

Each coding agent CLI (Claude Code, Codex CLI, Gemini CLI) starts its own stdio MCP process. With three agents open concurrently, three separate processes would attempt to write to the same index. `chromadb.PersistentClient` is not safe across concurrent writer processes, and running three filesystem watchers would duplicate ingestion work.

## Decision

- `memkeep serve` runs as a **single** daemon process guarded by `<data_dir>/daemon.lock` (`filelock`). It is the sole writer for SQLite and Chroma and hosts the watcher, ingestion pipeline, embedding worker, consolidation, FastAPI Web/REST server, and streamable HTTP MCP endpoint (`/mcp`).
- `memkeep mcp` is a lightweight stdio MCP shim that exposes the same tools and forwards requests to the daemon over loopback HTTP:
  - If the daemon is unreachable, the shim attempts to auto-start it (`memkeep serve --detach`, 15 s timeout).
  - If auto-start fails, it falls back to **read-only degraded mode** using SQLite `mode=ro` lexical search (safe across processes under WAL), setting `"degraded": true` in responses.
- Tool schemas and handlers live in `memkeep.mcp_server.tools` and are shared across both HTTP and stdio transports.

## Rejected Alternatives

- **Per-process index:** Triples ingestion and embedding cost and causes results to diverge across agents.
- **Separate Chroma client/server (`chroma run`):** Adds another supervised process without solving concurrent SQLite writes (FTS5, decisions, ingest state).
- **Per-write file locking:** Fragile with Chroma's HNSW index state buffered in memory.

## Consequences

- Write tools (`remember`, `forget`, `review_decision`) require the daemon and return `DAEMON_UNAVAILABLE` in degraded mode.
- Contract tests verify both direct HTTP and stdio-shim paths in-process.
