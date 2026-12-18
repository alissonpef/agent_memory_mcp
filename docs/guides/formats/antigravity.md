# Antigravity (v1): JSONL Transcripts & `conversation_summaries.db`

- **Source:** [V-local] (closed source; schema observed via `local_report.json`).
- **Expected schema:** `tests/contract/expected_schemas/antigravity.json`.
- **Parser:** `src/memkeep/parsers/antigravity.py` (`parser_version` 1.0.0), contract tests in `tests/contract/antigravity/`.

## Location

`~/.gemini/antigravity/`:
- `brain/<conversationId>/.system_generated/logs/transcript_full.jsonl` (fallback: `transcript.jsonl`).
- `conversation_summaries.db` (opened `mode=ro`): table `conversation_summaries` (`conversation_id`, `title`, `workspace_uris`, `last_modified_time`, `step_count`, `parent_conversation_id`, etc.).

## Transcript Records

Required fields: `type`, `step_index`, `created_at`, `source` (`content` is optional).
Observed types: `USER_INPUT`, `PLANNER_RESPONSE`, `GENERIC`, `EPHEMERAL_MESSAGE`, `SYSTEM_MESSAGE`, `ERROR_MESSAGE`, `CHECKPOINT`.

- `native_id = "step-{step_index}"`.
- `tool_calls` lack IDs: assigned `call_id = "step-{n}#{k}"`. Subsequent `GENERIC` lines pair FIFO with pending calls; unpaired `GENERIC` lines become `META`.
- Repository path comes from `workspace_uris` (`file://` URIs normalized via `paths.normalize_path`).
- `EPHEMERAL_MESSAGE`, `SYSTEM_MESSAGE`, and `CHECKPOINT` become `META` (not indexed).

## Tools (`tool_mapping.py`)

| Native name | Arguments | `canonical_kind` |
|---|---|---|
| `run_command` | `CommandLine` | `shell` |
| `edit_file` | `Path`/`Target`/`Replacement` | `file_edit` |
| `write_file` | | `file_edit` |
| `read_file`, `view_file` | | `file_read` |
| `update_steps`, `manage_task` | | `plan` |
| `mcp_<server>_<tool>` | | `mcp` (anti-echo: `mcp_memkeep_`) |
