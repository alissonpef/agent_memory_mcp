# Codex: JSONL Rollouts

- **Source:** [V-src] `openai/codex` at commit [`91a93b32`](https://github.com/openai/codex/tree/91a93b32ab8c5912135977df3d06accf9bd0258f) (Apache-2.0).
- **Expected schema:** `tests/contract/expected_schemas/codex.json`.

Below, `B` = `https://github.com/openai/codex/blob/91a93b32ab8c5912135977df3d06accf9bd0258f`.

## Location

- `CODEX_HOME` (default `~/.codex`): `B/codex-rs/utils/home-dir/src/lib.rs`.
- `sessions` and `archived_sessions` subdirectories (`B/codex-rs/rollout/src/lib.rs`).
- Files `sessions/YYYY/MM/DD/rollout-<timestamp>-<thread_id>.jsonl` (legacy: `.json`).

## Records (`RolloutLine`)

`{timestamp, ordinal?, type, payload}` (`native_id = "item-{ordinal}"` or line index fallback).

| `type` / `payload.type` | Usage |
|---|---|
| `session_meta` | `id`, `timestamp`, `cwd`, `cli_version`, `git`, `forked_from_id`, `forked_from_ordinal_exclusive` |
| `turn_context` | `cwd`, `model` per turn |
| `response_item/message` | `user`/`assistant` text (`input_text`/`output_text`) |
| `response_item/function_call` + `function_call_output` | tool calls (`name`, JSON `arguments`, `call_id`) |
| `response_item/custom_tool_call` + `custom_tool_call_output` | `apply_patch` |
| `response_item/reasoning` | `ContentKind.THINKING` (`encrypted_content` is opaque and never indexed) |
| `event_msg/user_message` | user text in CLI >= 0.118 |
| `event_msg/agent_message` | duplicate of assistant `response_item`: ignored |
| `event_msg/thread_rolled_back` | drops last `num_turns` user turns from active branch |
| `compacted` | compaction summary (`ContentKind.SUMMARY`) |

## Forks & MCP Tools

- `SessionMeta.forked_from_id` / `forked_from_ordinal_exclusive`: copied items with `ordinal < K` are marked `inherited = true`.
- MCP prefix `mcp__<server>__<tool>` (anti-echo: `mcp__memkeep__*`).

## Tools (`tool_mapping.py`)

| Native name | `canonical_kind` |
|---|---|
| `apply_patch` | `file_edit` |
| `shell`, `exec_command`, `local_shell`, `unified_exec` | `shell` |
| `update_plan` | `plan` |
| `web_search` | `web` |
| `mcp__<server>__<tool>` | `mcp` |
