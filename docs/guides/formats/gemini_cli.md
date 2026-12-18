# Gemini CLI: JSONL and Legacy `.json`

- **Source:** [V-src] `google-gemini/gemini-cli` at commit [`1ae374fd`](https://github.com/google-gemini/gemini-cli/tree/1ae374fd57f77d95d0860c506b7e0c235cc0e085) (Apache-2.0).
- **Expected schema:** `tests/contract/expected_schemas/gemini_cli.json`.

Below, `B` = `https://github.com/google-gemini/gemini-cli/blob/1ae374fd57f77d95d0860c506b7e0c235cc0e085/packages/core/src`.

## Location

`~/.gemini/tmp/<projectHash>/chats/session-<timestamp>-<id>.jsonl` (or legacy `.json`). `.tmp` files are ignored.

## JSONL Records (`B/services/chatRecordingService.ts`)

| Record | Semantics |
|---|---|
| metadata (`sessionId` + `projectHash`) | session header |
| message (object with string `id` and no `$patch`) | upsert in ordered map preserving position |
| `$set` | merge metadata; a `messages` array replaces all messages |
| `$patch` | `removeIds`, `orderIds`, `updates`, `toolCalls[].result` |
| `$rewindTo` | removes target message and all subsequent messages (clears all if missing); preserved as `is_active = 0` |

Tool results become separate `TOOL_RESULT` messages with `native_id = "{msgid}#{toolCallId}"`.

## MCP & Tools (`tool_mapping.py`)

MCP prefix `mcp_{server}_{tool}` (anti-echo: `mcp_memkeep_`).

| Native name | `canonical_kind` |
|---|---|
| `replace`, `write_file` | `file_edit` |
| `read_file`, `read_many_files`, `list_directory` | `file_read` |
| `run_shell_command` | `shell` |
| `glob`, `grep_search` | `search` |
| `write_todos`, `enter_plan_mode`, `exit_plan_mode`, `tracker_*` | `plan` |
| `web_fetch`, `google_web_search` | `web` |
| `mcp_<server>_<tool>` | `mcp` |
