# Registro do memkeep nos agentes (MCP)

O `memkeep` expõe seis tools MCP: `search_memory`, `get_handoff`, `list_sessions`, `get_session_context`, `memory_status` e `remember`. Há dois modos de conexão.

- **stdio (recomendado):** o agente inicia `memkeep mcp`, um shim leve que repassa as chamadas ao daemon local. Se o daemon não estiver rodando, o shim tenta iniciá-lo (`memkeep serve` em segundo plano, com até 15 s de espera). Se ainda assim falhar, entra em modo degradado: só leitura, busca lexical e `"degraded": true` nas respostas.
- **HTTP:** o agente conecta direto em `http://127.0.0.1:8765/mcp` com o token local.

## Antes de registrar

```bash
uv tool install .                 # instala o comando `memkeep` no PATH
memkeep doctor                    # confere os históricos encontrados e o ambiente
memkeep ingest                    # primeira ingestão (pode demorar na primeira vez)
memkeep serve --detach            # sobe o daemon em segundo plano (opcional: o shim faz isso)
```

No Windows, vale colocar `memkeep serve --detach` na inicialização da sessão (Agendador de Tarefas, gatilho "Ao fazer logon"). O motivo: alguns clientes rodam o servidor stdio dentro de um Job Object que encerra todos os processos filhos quando o cliente fecha. Nesse caso, o daemon iniciado pelo shim morre junto com o cliente, e o próximo shim inicia outro (DECISIONS D-028).

## Claude Code

```bash
claude mcp add --transport stdio --scope user memkeep -- memkeep mcp
claude mcp list                   # deve mostrar "memkeep" conectado
```

As opções vêm antes do nome, e `--` separa o comando do servidor. Alternativa HTTP, com o daemon rodando:

```bash
claude mcp add --transport http --scope user memkeep-http http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(cat "$(memkeep status --json | python -c 'import json,sys;print(json.load(sys.stdin)["data_dir"])')/token")"
```

O token fica em `<data_dir>/token`. O `memkeep status --json` mostra o `data_dir`.

## Codex CLI

```bash
codex mcp add memkeep -- memkeep mcp
```

Ou em `~/.codex/config.toml`:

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

Ou em `~/.gemini/settings.json`:

```json
{"mcpServers": {"memkeep": {"command": "memkeep", "args": ["mcp"], "timeout": 30000}}}
```

No Gemini as tools aparecem como `mcp_memkeep_search_memory` etc. Evite `_` no nome do servidor.

## Antigravity CLI (`agy`)

Em `~/.gemini/config/mcp_config.json`:

```json
{"mcpServers": {"memkeep": {"command": "memkeep", "args": ["mcp"]}}}
```

Para HTTP, use `"serverUrl"`. Confira com `/mcp` dentro do `agy`. O formato desse arquivo não é documentado oficialmente.

## Opções úteis do shim

| Opção | Efeito |
|---|---|
| `memkeep mcp --data-dir <dir>` | usa outro diretório de dados |
| `memkeep mcp --no-autostart` | nunca inicia o daemon: cai direto no modo degradado se ele não estiver no ar |
| `memkeep mcp --offline` | bloqueia qualquer conexão fora de loopback |

## Verificação rápida

Numa sessão do agente, dentro de um repositório já indexado, peça: "use get_handoff". A resposta começa com `# Handoff — <repo>@<branch>`. Pelo terminal, o equivalente é:

```bash
memkeep handoff --branch @current
memkeep search "banco vetorial" --repo <nome-do-repo>
```

## Ferramentas v1: decisões

Além das seis do MVP, o servidor expõe três ferramentas sobre as decisões técnicas que o `memkeep consolidate` extrai das conversas (ativas ou substituídas, sempre com evidência literal):

| Ferramenta | Para que serve |
|---|---|
| `list_decisions` | decisões de um repositório (filtros `branch`, `topic`, `status`), com a evidência |
| `get_decision_history` | cadeia de substituições de uma decisão ou de um tópico, mais um campo `mermaid` (`antiga --> nova`) |
| `review_decision` | aceita, edita ou rejeita uma decisão que ficou na fila de revisão por baixa confiança |

`memkeep mcp --no-v1` registra só as seis do MVP, para clientes que preferem uma superfície menor. As decisões também aparecem na interface web (`memkeep ui`): `/decisions`, `/review` e `/repos`.

### Consolidação (extração de decisões)

```bash
ollama pull qwen2.5:7b-instruct          # modelo local; o padrão não usa nuvem
memkeep consolidate --repo <nome>        # roda aqui, ou enfileira no daemon (HTTP 202)
```

- O LLM é **local por padrão** (Ollama, `llm.ollama_model` em `configs/default.toml`). Repositórios são **confidenciais por padrão**: nada deles vai para a nuvem.
- Gemini é opt-in duplo: `llm.provider = "gemini"` **e** o repositório marcado em `/repos` (ou `PATCH /api/repos/<id>`) com "permitir LLM na nuvem". Só texto redigido sai da máquina, e as chamadas ficam auditadas na tabela `llm_calls`. O limite é de 8 req/min e 250 req/dia; ao estourar, a sessão fica `pending` e o comando seguinte retoma do ponto onde parou.
- `get_handoff(summary_mode="llm")` reescreve só as seções 1, 2 e 8 com o modelo **local** (nunca nuvem) e valida que cada frase cita uma mensagem existente e é sustentada por ela. Se a validação falhar, o handoff volta ao texto extrativo e o aviso `llm_summary_rejected` aparece em `warnings`.

## Anti-eco

As chamadas às tools do próprio memkeep (`mcp__memkeep__*`, `mcp_memkeep_*`, `memkeep:*`) e os resultados delas não são indexados. Assim a memória não se realimenta das próprias respostas. O padrão é configurável em `ingest.antiecho_pattern`.
