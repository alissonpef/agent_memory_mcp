# Gemini CLI: JSONL atual e `.json` legado

- **Fonte:** [V-src] google-gemini/gemini-cli no commit [`1ae374fd`](https://github.com/google-gemini/gemini-cli/tree/1ae374fd57f77d95d0860c506b7e0c235cc0e085) (Apache-2.0). Não há `~/.gemini/tmp` nesta máquina, então não há [V-local].
- **Schema esperado:** `tests/contract/expected_schemas/gemini_cli.json`.

Abaixo, `B` = `https://github.com/google-gemini/gemini-cli/blob/1ae374fd57f77d95d0860c506b7e0c235cc0e085/packages/core/src`.

## Localização

`~/.gemini/tmp/<projectHash>/chats/session-<timestamp>-<id>.jsonl` (atual) ou `.json` (legado). Arquivos `.tmp` são ignorados. Subpastas de `chats/` guardam sessões de subagentes.

## Tipos (`B/services/chatRecordingTypes.ts`)

- `ConversationRecord`: `sessionId`, `projectHash`, `startTime`, `lastUpdated`, `messages`, `summary?`. No `.json` legado é a raiz do arquivo (linha 92).
- `MessageRecord`: `id`, `timestamp`, `type` (`user` | `info` | `error` | `warning` | `gemini`), `content`. Mensagens `gemini` trazem também `toolCalls`, `thoughts`, `tokens` e `model` (linhas 74–77).
- `ToolCallRecord`: `id`, `name`, `args`, `status`, `timestamp`, `result?` (linha 54).

## Registros do JSONL

A reconstrução está em `B/services/chatRecordingService.ts`; o parser reproduz a mesma lógica.

| Registro | Semântica |
|---|---|
| metadados (`sessionId` + `projectHash`) | cabeçalho da sessão |
| mensagem (qualquer objeto com `id` string e sem `$patch`) | insere no mapa ordenado. Reenviar um `id` existente substitui o conteúdo **mantendo a posição** |
| `$set` | mescla os metadados (linha 150). Um array `messages` dentro dele substitui tudo |
| `$patch` | `{id?, content?, toolCalls?: [{id, result}], updates?, removeIds?, orderIds?}` (linha 139). `removeIds` apaga mensagens; `orderIds` reordena; `toolCalls[].result` preenche resultados de tools |

### `$rewindTo`

Leitura em `chatRecordingService.ts`, linhas 323–345; escrita em `rewindTo()`, linhas 1456–1489.

- `{"$rewindTo": "<messageId>"}` remove **a mensagem alvo e todas as posteriores** na ordem do mapa.
- Se o alvo não existe, a leitura **apaga tudo** (`messageIds.length = 0`).
- As mensagens removidas saem do ramo ativo. Como o Gemini não guarda o ramo descartado em outro lugar, elas são preservadas como `is_active = 0`, sem indexação por padrão.

O parser converte cada resultado de tool em uma mensagem `TOOL_RESULT` separada com `native_id = "{msgid}#{toolCallId}"`.

## Tools MCP

`mcp_{server}_{tool}` (prefixo `mcp_`, separador `_`): `B/tools/mcp-tool.ts`, linhas 32–49 e `generateValidName` (linha 725). Anti-eco: prefixo `mcp_memkeep_`.

## Ferramentas (`tool_mapping.py`)

Nomes em `B/tools/definitions/base-declarations.ts`:

| Nome nativo | `canonical_kind` |
|---|---|
| `replace`, `write_file` | `file_edit` |
| `read_file`, `read_many_files`, `list_directory` | `file_read` |
| `run_shell_command` | `shell` |
| `glob`, `grep_search` | `search` |
| `write_todos`, `enter_plan_mode`, `exit_plan_mode`, `tracker_*` | `plan` |
| `web_fetch`, `google_web_search` | `web` |
| `mcp_<server>_<tool>` | `mcp` |
