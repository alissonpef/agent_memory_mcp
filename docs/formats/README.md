# Formatos de histórico e verificações da Fase 0

Este diretório registra o que foi verificado sobre os formatos de cada agente e as APIs das bibliotecas, com a fonte de cada afirmação.

Legenda das fontes:
- **[V-src]**: código-fonte no commit indicado.
- **[V-local]**: estrutura observada nos históricos reais desta máquina. Só nomes de campos e contagens; o conteúdo nunca sai da máquina. Detalhes em `local_report.json`.
- **[V-run]**: comportamento observado executando a versão instalada.

| Arquivo | Conteúdo |
|---|---|
| [claude_code.md](claude_code.md) | JSONL do Claude Code, algoritmo de ramo ativo, ferramentas |
| [codex.md](codex.md) | Rollouts do Codex, `RolloutItem`/`EventMsg`, rollback, forks, `CODEX_HOME` |
| [gemini_cli.md](gemini_cli.md) | JSONL atual e `.json` legado do Gemini CLI, `$rewindTo`/`$patch`/`$set` |
| [antigravity.md](antigravity.md) | Transcripts e `conversation_summaries.db` do Antigravity (v1) |
| [libraries.md](libraries.md) | MCP SDK 2.3, Chroma 1.5.9, detect-secrets 1.5, `cwd` dos servidores stdio |
| `local_report.json` | Gerado por `scripts/inspect_local_formats.py`: só schema e contagens |

## Commits das fontes

| Projeto | Commit | Licença |
|---|---|---|
| google-gemini/gemini-cli | [`1ae374fd57f77d95d0860c506b7e0c235cc0e085`](https://github.com/google-gemini/gemini-cli/tree/1ae374fd57f77d95d0860c506b7e0c235cc0e085) | Apache-2.0 |
| openai/codex | [`91a93b32ab8c5912135977df3d06accf9bd0258f`](https://github.com/openai/codex/tree/91a93b32ab8c5912135977df3d06accf9bd0258f) | Apache-2.0 |
| gitleaks/gitleaks (regras) | [`5f6ec56cfa6f8c67648d863582c7ae2f206d5c1c`](https://github.com/gitleaks/gitleaks/blob/5f6ec56cfa6f8c67648d863582c7ae2f206d5c1c/config/gitleaks.toml) | MIT |

## Checklist "Verificações pendentes" (PRD, Fase 0)

- [x] Semântica de `$rewindTo` do Gemini CLI (`chatRecordingService.ts`): [gemini_cli.md#rewindto](gemini_cli.md#rewindto).
- [x] Enum `RolloutItem` e `EventMsg` do Codex (rollback/compaction), `CODEX_HOME`, `archived_sessions/`: [codex.md](codex.md).
- [x] Padrão de nome de tool MCP no Codex e no Antigravity (anti-eco): [codex.md#tools-mcp](codex.md#tools-mcp), [antigravity.md#ferramentas](antigravity.md#ferramentas), resumo em [libraries.md#nomes-de-tool-mcp-por-agente-anti-eco](libraries.md#nomes-de-tool-mcp-por-agente-anti-eco).
- [x] Nomes das ferramentas de edição/shell/TODO por agente (`tool_mapping.py`): seções "Ferramentas" de cada arquivo.
- [x] Se cada CLI inicia o servidor stdio com `cwd` = diretório do projeto: [libraries.md#cwd-do-servidor-mcp-stdio](libraries.md#cwd-do-servidor-mcp-stdio).
- [x] Mapeamento Pydantic → `outputSchema` no `mcp` 2.3.x: [libraries.md#mcp-sdk-230](libraries.md#mcp-sdk-230).
- [x] Sintaxe de distância cosseno na versão fixada do Chroma: [libraries.md#chromadb-159](libraries.md#chromadb-159).
- [x] API por linha do detect-secrets: [libraries.md#detect-secrets-150](libraries.md#detect-secrets-150).
