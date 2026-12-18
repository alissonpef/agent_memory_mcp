# Codex: rollouts JSONL

- **Fonte:** [V-src] openai/codex no commit [`91a93b32`](https://github.com/openai/codex/tree/91a93b32ab8c5912135977df3d06accf9bd0258f) (Apache-2.0). Nenhuma sessão Codex existe nesta máquina, então não há [V-local].
- **Schema esperado:** `tests/contract/expected_schemas/codex.json` (montado a partir da fonte).

Abaixo, `B` = `https://github.com/openai/codex/blob/91a93b32ab8c5912135977df3d06accf9bd0258f`.

## Localização

- `CODEX_HOME` (padrão `~/.codex`): `B/codex-rs/utils/home-dir/src/lib.rs` (`find_codex_home`). Quando a variável está definida, ela precisa apontar para um diretório que existe.
- Subdiretórios `sessions` e `archived_sessions`: constantes `SESSIONS_SUBDIR` e `ARCHIVED_SESSIONS_SUBDIR` em `B/codex-rs/rollout/src/lib.rs` (linhas 95–96).
- Arquivos `sessions/YYYY/MM/DD/rollout-<timestamp>-<thread_id>.jsonl`. Versões antigas usavam `.json`.

## Linha (`RolloutLine`)

`B/codex-rs/history/src/lib.rs` (linhas 453 e 701): `{timestamp, ordinal?, type, payload}`. O item é achatado com tag `type` em snake_case.

Variantes de `RolloutItem`: `session_meta`, `dynamic_tools_updated`, `response_item`, `inter_agent_communication`, `compacted`, `turn_context`, `token_usage_record`, `world_state`, `security_risk_score`, `retained_context`, `event_msg`, `realtime_item`.

Usadas pelo parser:

| `type` / `payload.type` | Uso |
|---|---|
| `session_meta` | `id`, `timestamp`, `cwd`, `cli_version`, `git`, `forked_from_id`, `forked_from_ordinal_exclusive` |
| `turn_context` | `cwd`, `model` por turno |
| `response_item/message` | texto user/assistant (`input_text`/`output_text`) |
| `response_item/function_call` + `function_call_output` | tool calls (`name`, `arguments` em JSON string, `call_id`) |
| `response_item/custom_tool_call` + `custom_tool_call_output` | `apply_patch` (patch em texto livre) |
| `response_item/reasoning` | `ContentKind.THINKING` (resumo; `encrypted_content` é opaco e nunca indexado) |
| `event_msg/user_message` | texto do usuário nas versões ≥ 0.118, em que o `response_item` do usuário pode faltar |
| `event_msg/agent_message` | duplicata do `response_item` assistant: ignorada |
| `event_msg/thread_rolled_back` | rollback (abaixo) |
| `compacted` | resumo de compactação (`ContentKind.SUMMARY`) |

`native_id` de cada item = `item-{ordinal}`, onde `ordinal` é o campo da linha ou, se faltar, o índice da linha no arquivo.

## Rollback

`EventMsg::ThreadRolledBack { num_turns }` (`B/codex-rs/protocol/src/protocol.rs`, linhas 1589 e 4238). Na reconstrução, `history.drop_last_n_user_turns(num_turns)` (`B/codex-rs/core/src/session/rollout_reconstruction.rs`, linha 646). O parser faz o mesmo: os últimos `n` turnos de usuário antes do evento, e tudo o que veio depois deles até o evento, saem do ramo ativo.

## Forks

`SessionMeta.forked_from_id` e `forked_from_ordinal_exclusive` (`protocol.rs`, linhas 3639–3646). Itens copiados da sessão-mãe com `ordinal < K` são marcados `inherited = true`.

## Tools MCP

Prefixo `mcp__` e delimitador `__` (`B/codex-rs/codex-mcp/src/tools.rs`, linhas 24 e 266): `mcp__<server>__<tool>`. Anti-eco: `mcp__memkeep__*`.

## Ferramentas (`tool_mapping.py`)

| Nome nativo | `canonical_kind` |
|---|---|
| `apply_patch` (custom tool) | `file_edit` |
| `shell`, `exec_command`, `local_shell`, `unified_exec` | `shell`. Leituras via `sed -n`/`cat` continuam `shell`; os caminhos são extraídos do comando quando possível |
| `update_plan` (`{explanation, plan: [{step, status}]}`, `B/codex-rs/protocol/src/plan_tool.rs`) | `plan` |
| `web_search` | `web` |
| `mcp__<server>__<tool>` | `mcp` |
