# Claude Code: JSONL Format

- **Source:** [V-local] (closed source; schema observed via `local_report.json`).
- **Expected schema:** `tests/contract/expected_schemas/claude_code.json`.
- **Rewind fixture:** `tests/contract/claude_code/2.1.x/rewind_provisional.jsonl` (provisional anonymized fixture).

## Location

- `$CLAUDE_CONFIG_DIR` or `~/.claude`: sessions live in `projects/<cwd-slug>/<sessionId>.jsonl`.
- Subagents live in `projects/<slug>/<sessionId>/subagents/agent-<id>.jsonl` (`native_session_id = "{parent}--agent-{id}"`).
- `*.orphaned-*.jsonl` and `*.superseded-*.jsonl` are ignored (`discovery.is_claude_ignored`).

## Line Types

Persisted whitelist: `user`, `assistant`, `system/compact_boundary`, `last-prompt`, `ai-title`, `custom-title`, `summary`.
Ignored metadata types (e.g., `attachment`, `api-request*`, `file-history-*`, `mode`, `queue-operation`) are tracked in `ingest_state.unknown_types` when unknown without failing the parser.

| Type | Required fields |
|---|---|
| `user`, `assistant` | `type`, `uuid`, `parentUuid`, `sessionId`, `timestamp`, `message` |
| `system/compact_boundary` | above minus `message`, plus `subtype`, `logicalParentUuid` |
| `last-prompt` | `type`, `leafUuid` |
| `attachment` | `type`, `uuid`, `parentUuid` |

## Active Branch Resolution

1. Every line with `uuid` enters the ancestry graph (`attachment` nodes bridge chains even when not persisted).
2. If `compact_boundary.logicalParentUuid` is missing, the chain bridges from the last prior non-sidechain `user`/`assistant` node.
3. If `last-prompt.leafUuid` has newer `user`/`assistant` descendants, the active leaf advances to the latest descendant.
4. `user` lines with `isMeta: true` map to `ContentKind.META` (not indexed).
5. `forkedFrom` copies are marked `inherited = true` and excluded from duplicate search hits.

## Tools (`tool_mapping.py`)

| Native name | `canonical_kind` |
|---|---|
| `Edit`, `MultiEdit`, `Write`, `NotebookEdit` | `file_edit` |
| `Read` | `file_read` |
| `Bash`, `PowerShell` | `shell` |
| `Grep`, `Glob` | `search` |
| `TodoWrite`, `ExitPlanMode` | `plan` |
| `WebFetch`, `WebSearch` | `web` |
| `mcp__<server>__<tool>` | `mcp` (anti-echo: `mcp__memkeep__*`) |
| `Agent`/`Task` | `other` (subagent) |
