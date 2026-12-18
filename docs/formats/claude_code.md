# Claude Code: formato JSONL

- **Fonte:** [V-local]. O Claude Code não publica o código do formato. A estrutura foi observada nos históricos reais desta máquina (versões 2.1.318 a 2.1.346; 62 sessões principais e 85 arquivos de subagente; 1,18 GB; maior arquivo com 110 MB). Só nomes de campos e contagens foram extraídos; ver `local_report.json`.
- **Schema esperado:** `tests/contract/expected_schemas/claude_code.json`.
- **Fixture de rewind:** `tests/contract/claude_code/2.1.x/rewind_provisional.jsonl`. É **provisória**: tem a estrutura do dataset sintético, anonimizada por `scripts/anonymize_fixture.py`, porque não existe nenhum rewind real nos históricos desta máquina. A fixture real continua **PENDENTE (usuário)** (ver `docs/phase_reports/phase_0.md`).

## Localização

- `$CLAUDE_CONFIG_DIR` ou `~/.claude`; as sessões ficam em `projects/<slug-do-cwd>/<sessionId>.jsonl`.
- Subagentes ficam em `projects/<slug>/<sessionId>/subagents/agent-<id>.jsonl`. Eles viram sessões-filhas com `native_session_id = "{parent}--agent-{id}"`.
- Arquivos `*.orphaned-*.jsonl` e `*.superseded-*.jsonl` **não** são indexados (`discovery.is_claude_ignored`).

## Tipos de linha

Whitelist persistida: `user`, `assistant`, `system/compact_boundary`, `last-prompt`, `ai-title`, `custom-title`, `summary`.

Tipos observados e ignorados na persistência: `attachment`, `api-request*`, `file-history-*`, `mode`, `queue-operation`, `tools-used`, `cost-state`, `session-owner`, `fork-context-ref`, `frame-link`, `system/api_error`, `system/informational`, `system/local_command` e outros. Tipos desconhecidos são contados em `ingest_state.unknown_types` e não derrubam o parser.

Campos obrigatórios por tipo (todos presentes em 100% das linhas reais):

| Tipo | Obrigatórios |
|---|---|
| `user`, `assistant` | `type`, `uuid`, `parentUuid`, `sessionId`, `timestamp`, `message` |
| `system/compact_boundary` | os acima, menos `message`, mais `subtype`, `logicalParentUuid` |
| `last-prompt` | `type`, `leafUuid` |
| `attachment` | `type`, `uuid`, `parentUuid` |

Blocos de conteúdo de `message.content`: `text`, `thinking` (com `signature` opaca), `tool_use`, `tool_result`, `image`, `tool_addition`, `tool_removal`. `content` também pode ser uma string simples.

Campos relevantes: `isSidechain`, `isMeta`, `isCompactSummary`, `forkedFrom: {sessionId, messageUuid}`, `gitBranch`, `cwd`, `version`, `agentId`.

## Ramo ativo (rewind, compactação, retomada)

Algoritmo do PRD (seção 5.6) com quatro ajustes exigidos pelos dados reais. Sem eles, 37.531 de 43.607 nós (86%) eram descartados por engano; com eles, sobram cerca de 38, todos mensagens meta e attachments. Ver `docs/DECISIONS.md` (D-001 a D-004).

1. **D1:** o encadeamento por `parentUuid` passa por linhas `attachment`. Toda linha com `uuid` entra no grafo, mas só os tipos da whitelist são persistidos.
2. **D2, ponte de compactação:** 4 `compact_boundary` reais têm `logicalParentUuid` que não existe em lugar nenhum. Nesse caso, a cadeia continua a partir do último nó `user`/`assistant` não-sidechain anterior ao boundary, na ordem do arquivo.
3. **D3, folha velha:** o `leafUuid` do último `last-prompt` pode estar atrasado (a sessão continuou depois dele). Se a folha tem descendentes, avança-se para o descendente `user`/`assistant` mais recente na ordem do arquivo.
4. **D4:** `user` com `isMeta: true` (com `turnCompanion`) vira `ContentKind.META`, que não é indexado.

Cópias com `forkedFrom` (sessão bifurcada ou retomada) são marcadas `inherited = true` e não duplicam resultados de busca.

## Ferramentas (`tool_mapping.py`)

| Nome nativo | `canonical_kind` |
|---|---|
| `Edit`, `MultiEdit`, `Write`, `NotebookEdit` | `file_edit` |
| `Read` | `file_read` |
| `Bash`, `PowerShell` | `shell` |
| `Grep`, `Glob` | `search` |
| `TodoWrite`, `ExitPlanMode` | `plan` |
| `WebFetch`, `WebSearch` | `web` |
| `mcp__<server>__<tool>` | `mcp` (anti-eco: `mcp__memkeep__*`) |
| `Agent`/`Task` | `other` (subagente) |
