# Registering `memkeep` in Coding Agents (MCP)

`memkeep` exposes MCP tools over two transports:

- **stdio (recommended):** the agent spawns `memkeep mcp`, a lightweight shim that forwards calls to the local daemon. If the daemon is not running, the shim attempts to start it (`memkeep serve`, waiting up to 15 s) and falls back to read-only lexical degraded mode (`"degraded": true`) if unavailable.
- **HTTP:** the agent connects directly to `http://127.0.0.1:8765/mcp` using the local bearer token.

## Prerequisites

```bash
uv tool install .
memkeep doctor
memkeep ingest
memkeep serve --detach
```

On Windows, running `memkeep serve --detach` at login is recommended because some stdio MCP clients run child processes inside a Job Object with `KILL_ON_JOB_CLOSE`.

## Claude Code

```bash
claude mcp add --transport stdio --scope user memkeep -- memkeep mcp
claude mcp list
```

HTTP alternative:

```bash
claude mcp add --transport http --scope user memkeep-http http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(cat "$(memkeep status --json | python -c 'import json,sys;print(json.load(sys.stdin)["data_dir"])')/token")"
```

## Codex CLI

```bash
codex mcp add memkeep -- memkeep mcp
```

Or in `~/.codex/config.toml`:

```toml
[mcp_servers.memkeep]
command = "memkeep"
args = ["mcp"]
startup_timeout_sec = 20
tool_timeout_sec = 60
```

## Gemini CLI

```bash
gemini mcp add --scope user memkeep memkeep mcp
```

Or in `~/.gemini/settings.json`:

```json
{"mcpServers": {"memkeep": {"command": "memkeep", "args": ["mcp"], "timeout": 30000}}}
```

In Gemini CLI, tools appear as `mcp_memkeep_search_memory`, etc. Avoid underscores in the server name.

## Antigravity CLI (`agy`)

In `~/.gemini/config/mcp_config.json`:

```json
{"mcpServers": {"memkeep": {"command": "memkeep", "args": ["mcp"]}}}
```

Use `"serverUrl"` for HTTP and check `/mcp` inside `agy`.

## Useful Shim Options

| Option | Effect |
|---|---|
| `memkeep mcp --data-dir <dir>` | Use an alternate data directory |
| `memkeep mcp --no-autostart` | Never start the daemon; enter degraded mode if unreachable |
| `memkeep mcp --offline` | Block all non-loopback network connections |

## Quick Verification

```bash
memkeep handoff --branch @current
memkeep search "vector store" --repo <repo-name>
```

## v1 Decision Tools

In addition to the 6 MVP tools (`search_memory`, `get_handoff`, `list_sessions`, `get_session_context`, `memory_status`, `remember`), `memkeep mcp` exposes:

- `list_decisions`: consolidated decisions for a repository (`branch`, `topic`, `status` filters).
- `get_decision_history`: supersession chain plus a Mermaid diagram (`old --> new`).
- `review_decision`: accept, edit, or reject a pending decision review item.

Pass `--no-v1` to expose only the 6 MVP tools.

### Decision Consolidation

```bash
ollama pull qwen2.5:7b-instruct
memkeep consolidate --repo <repo-name>
```

- Default LLM is **local Ollama**; repositories default to `is_confidential = true`.
- Cloud Gemini requires double opt-in (`llm.provider = "gemini"` and `allow_cloud_llm = true`), receives only `RedactedText`, and is rate-limited (`8 rpm`, `250 rpd`).

## Anti-Echo

Calls and results matching `ingest.antiecho_pattern` (`mcp__memkeep__*`, `mcp_memkeep_*`, `memkeep:*`) are excluded from indexing so `memkeep` never feeds on its own responses.
