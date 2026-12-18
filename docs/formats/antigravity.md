# Antigravity (v1): transcripts JSONL e `conversation_summaries.db`

- **Fonte:** [V-local]. O código não é público. A estrutura foi observada nos dados desta máquina: 199 transcripts e um `conversation_summaries.db`. Só nomes de campos e contagens; ver `local_report.json`.
- **Schema esperado:** `tests/contract/expected_schemas/antigravity.json`.
- **Status:** v1. Parser em `src/memkeep/parsers/antigravity.py` (`parser_version` 1.0.0), contrato em `tests/contract/antigravity/`. **Ligado por padrão** desde D-031, depois de validado em 200 conversas reais (só contagens).

## Localização

`~/.gemini/antigravity/`:

- `brain/<conversationId>/.system_generated/logs/transcript_full.jsonl`; se não existir, `transcript.jsonl`.
- `conversation_summaries.db` (SQLite, aberto só em `mode=ro`): tabela `conversation_summaries` com `conversation_id`, `title`, `workspace_uris`, `last_modified_time`, `step_count`, `parent_conversation_id` e outros. Há também um índice FTS próprio (`conversations_fts*`), que não é usado.

## Linhas do transcript

Obrigatórios em 100% das linhas: `type`, `step_index`, `created_at`, `source`. `content` é opcional.

Tipos observados: `USER_INPUT`, `PLANNER_RESPONSE`, `GENERIC`, `EPHEMERAL_MESSAGE`, `SYSTEM_MESSAGE`, `ERROR_MESSAGE`, `CHECKPOINT`.

- `native_id = "step-{step_index}"`.
- `tool_calls` não têm id: `call_id = "step-{n}#{k}"`. Cada `GENERIC` seguinte é o resultado da próxima chamada pendente (FIFO); sem chamada pendente, vira `META` (D-031).
- O repositório vem de `workspace_uris` no db (URIs `file://`, normalizadas por `paths.normalize_path`).
- `EPHEMERAL_MESSAGE`, `SYSTEM_MESSAGE` e `CHECKPOINT` viram `META`, que não é indexado.

## Ferramentas

Observadas nos transcripts:

| Nome nativo | Argumentos | `canonical_kind` |
|---|---|---|
| `run_command` | `CommandLine` | `shell` |
| `edit_file` | `Path`/`Target`/`Replacement` | `file_edit` |
| `write_file` | | `file_edit` |
| `read_file`, `view_file` | | `file_read` |
| `update_steps`, `manage_task` | | `plan` |
| `mcp_<server>_<tool>` | | `mcp` (anti-eco: `mcp_memkeep_`) |
