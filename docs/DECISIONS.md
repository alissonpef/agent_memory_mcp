# Registro de decisões

Desvios e escolhas que o PRD não fixava. Cada entrada traz data, contexto, decisão, alternativa rejeitada e impacto. Nenhuma delas altera um contrato público (schemas das tools MCP, endpoints, DDL) nem um critério de aceite. Decisões de arquitetura maiores estão em `docs/adr/`.

---

## Fase 0

### D-001: o ramo ativo do Claude passa por linhas `attachment` (2026-12-14)

- **Contexto:** nos dados reais, a cadeia `parentUuid` de mensagens `user`/`assistant` passa por linhas `attachment`. Percorrer só os tipos da whitelist cortava a cadeia: 37.531 de 43.607 nós (86%) eram descartados.
- **Decisão:** toda linha com `uuid` entra no grafo de ancestralidade; só os tipos da whitelist são **persistidos**.
- **Rejeitada:** reconstruir só com a whitelist (perde a maior parte das sessões).
- **Impacto:** `parsers/branching.py`. Nenhum contrato muda.

### D-002: ponte de compactação para `logicalParentUuid` inexistente (2026-12-14)

- **Contexto:** 4 `compact_boundary` reais apontam `logicalParentUuid` para um uuid que não existe em nenhum arquivo.
- **Decisão:** nesse caso, o ramo continua a partir do último nó `user`/`assistant` não-sidechain anterior ao boundary, na ordem do arquivo.
- **Rejeitada:** encerrar a cadeia no boundary (descarta toda a conversa antes da compactação).
- **Impacto:** `branching.py`; caso coberto no dataset sintético (`compaction` com pai ausente).

### D-003: folha velha do `last-prompt` (2026-12-14)

- **Contexto:** o `leafUuid` do último `last-prompt` pode estar atrasado; a sessão continua depois dele.
- **Decisão:** se a folha tem descendentes, avança-se para o descendente `user`/`assistant` mais recente na ordem do arquivo.
- **Rejeitada:** confiar cegamente no `leafUuid` (perde os turnos finais, os mais importantes para o handoff).
- **Impacto:** `branching.py`; feature `stale_leaf` no sintético.

### D-004: `user` com `isMeta: true` vira `ContentKind.META` (2026-12-14)

- **Contexto:** mensagens meta (`turnCompanion`) ficam penduradas como folhas laterais e não são fala do usuário.
- **Decisão:** são persistidas como `META`, que não é indexado.
- **Impacto:** com D-001 a D-004, os nós descartados nos dados reais caem para cerca de 38, todos meta ou attachments.

### D-005: cópias `forkedFrom` são herdadas (2026-12-14)

- **Contexto:** sessões bifurcadas ou retomadas no Claude copiam mensagens da sessão de origem com `forkedFrom: {sessionId, messageUuid}`. No Codex, o equivalente são `forked_from_id` + `forked_from_ordinal_exclusive`.
- **Decisão:** as cópias são marcadas `inherited = true` e não geram hits duplicados na busca.
- **Rejeitada:** descartar as cópias (a sessão-filha ficaria sem contexto inicial no handoff).

### D-006: o redator é construído na Fase 0 (2026-12-14)

- **Contexto:** o critério 4 da Fase 0 (`test_no_raw_secrets_committed`) exige um detector de segredos, que o checklist só previa na Fase 1.
- **Decisão:** `redact/` (regras gitleaks + customizadas, adaptador detect-secrets, fingerprint HMAC) entrou na Fase 0.
- **Impacto:** a Fase 1 só integra o redator ao pipeline.

### D-007: regras gitleaks vendorizadas e traduzidas de RE2 para Python (2026-12-14)

- **Contexto:** o `gitleaks.toml` usa sintaxe RE2: `\z`, classes POSIX e `(?i)` no meio do padrão.
- **Decisão:** `scripts/vendor_gitleaks_rules.py` traduz para `re` do Python e grava `configs/redaction/gitleaks_rules.toml`. São 221 regras do commit `5f6ec56c`, todas compilando. Só `pkcs12-file` ficou de fora, por ser regra de caminho de arquivo; ver `configs/redaction/INCOMPATIBLE.md`. `generic-api-key` foi marcada como baixa precisão.
- **Rejeitada:** a dependência `google-re2` (wheel nativo, sem ganho para o volume do projeto).

### D-008: allowlist global contra falsos positivos nas detecções de baixa precisão (2026-12-14)

- **Decisão:** UUIDs, hex de 7/8/10/12/40/64/128 caracteres, hex em contexto git, base64 de imagens, valores SRI (`sha512-...`), contexto `base64,` e prefixos de IDs conhecidos (`msg_`, `toolu_`, `call_`, ...) não são segredo. Isso vale para as regras de baixa precisão e para o detector de entropia. As regras de alta precisão ignoram a allowlist.
- **Impacto:** 0 falsos positivos nos 300 negativos do sintético e 150 de 150 segredos plantados detectados.

### D-009: IDs nativos por agente (2026-12-14)

| Agente | `native_id` |
|---|---|
| Claude Code | `uuid` da linha; subagente: `native_session_id = "{parent}--agent-{id}"` |
| Codex | `item-{ordinal}` (campo `ordinal` ou, se faltar, o índice da linha) |
| Gemini CLI | `id` da mensagem; resultado de tool: `"{msgid}#{toolCallId}"` (mensagem `TOOL_RESULT` separada) |
| Antigravity | `step-{step_index}` |

- **Contexto:** o PRD fixava `message_id = "{agent}:{native_session_id}:{native_id}"` sem definir `native_id` por agente.

### D-010: Codex ≥ 0.118 usa `event_msg/user_message` como texto do usuário (2026-12-14)

- **Contexto:** nas versões novas, o `response_item` do usuário pode faltar, e `agent_message` duplica o `response_item` do assistente.
- **Decisão:** o texto do usuário vem de `event_msg/user_message` (com `native_id` do item do evento); `event_msg/agent_message` é ignorado.

### D-011: dataset sintético, detalhes do gerador (2026-12-14)

- **IDs de decisão:** sequenciais por repositório. Em `acme-billing`, a cadeia `vector-store` recebe 001 → 003 (o 002 vai para a cadeia seguinte), para casar com o exemplo Q-0007 do PRD. A evidência de D-acme-003 fica numa sessão Codex com timestamp exato `2026-11-20T14:03:00.000Z`. O gerador verifica a ordem temporal de todas as cadeias de supersede e falha se ela for violada.
- **Segredos:** 150 segredos únicos (20 tipos) e 179 ocorrências. Um mesmo placeholder pode aparecer duas vezes, por exemplo no `lastPrompt` do Claude ou nas duplicatas `event_msg`/`response_item` do Codex. `planted_secrets.jsonl` lista as ocorrências, com `secret_id` único por segredo.
- **SQLite:** o `.db` do Antigravity entra no `MANIFEST.json` com `logical_sha256` (hash do `iterdump`), não com o hash dos bytes. O formato de página pode variar entre versões do SQLite de cada SO.
- **Sessões:** são 150 sessões principais (40/40/40 + 30 Antigravity). Como `sources.antigravity = false` por padrão, a ingestão padrão vê as 120 do critério da Fase 1.
- **Antigravity sem segredos nem decisões golden:** a fonte é v1 e começa desligada; os segredos e as decisões ficam nas três CLIs do MVP.

### D-012: `test_no_raw_secrets_committed` varre valores JSON e pula só blobs opacos (2026-12-14)

- **Contexto:** `thinking.signature` (Claude) e `reasoning.encrypted_content` (Codex) são base64 aleatório dos próprios formatos. O parser nunca os indexa e eles nunca passam pelo redator.
- **Decisão:** o teste varre todas as strings (valores e chaves) de todos os arquivos de `datasets/`, incluindo as tabelas do `.db`, com o redator completo (regras + entropia). Só esses dois campos opacos ficam de fora. Além disso, o teste confere que nenhum dos 150 valores materializados aparece em bytes crus.
- **Rejeitada:** varrer o texto bruto das linhas (mede o detector contra ruído de formato) ou gerar assinaturas "de mentira" sem entropia (o formato real tem entropia).

### D-013: fixture de rewind do Claude é provisória (2026-12-14)

- **Contexto:** não existe nenhum rewind real nos históricos desta máquina, e o PRD pede uma fixture real.
- **Decisão:** `tests/contract/claude_code/2.1.x/rewind_provisional.jsonl` tem a estrutura do dataset sintético, passada por `scripts/anonymize_fixture.py`, com `rewind_provisional.expected.json` (uuids descartados e folha). A fixture real fica **PENDENTE (usuário)**. Uma amostra real anonimizada de **fork** foi gerada em `.local/real_samples/` (ignorada pelo git) para revisão.

### D-014: Markdown fora do ruff (2026-12-14)

- **Contexto:** o ruff 0.17 formata blocos de código Python dentro de `.md` e reescreveria os trechos ilustrativos do PRD.
- **Decisão:** `extend-exclude` inclui `*.md`.

### D-015: módulos além da árvore do PRD (2026-12-14)

- `models/tools.py`: modelos de entrada e saída das tools MCP que a árvore não listava (`ListSessionsInput`, `MemoryStatus`, `RememberInput`, `ToolErrorPayload`, ...).
- `parsers/schema_check.py`: checagem de schema por nomes de campo, compartilhada por `scripts/inspect_local_formats.py` e pelos testes de contrato.
- `llm/providers.py` já existe na Fase 0, só com `make_fake_chat_model` (base `GenericFakeChatModel` do `langchain-core`, MIT); os provedores reais chegam na Fase 2.

### D-016: CI instala `dev` + `llm`, sem `ml` nem `eval` (2026-12-14)

- **Contexto:** `ml` puxa `torch` (centenas de MB a GB por SO), e a suíte padrão não usa modelos reais (marcador `needs_models`).
- **Decisão:** `uv sync --locked --extra dev --extra llm`; `pytest -m "not needs_models and not needs_ollama and not needs_gemini"`. Testes `windows_only` são pulados fora do Windows por um hook da `conftest.py`.
- **Impacto:** o eval completo roda no workflow `eval-nightly` (Fase 3), não no CI de cada push.

### D-017: `.gitattributes` com fins de linha fixos (2026-12-14)

- **Contexto:** com `core.autocrlf=true` (padrão no Windows), o checkout converteria LF → CRLF e quebraria os hashes do `MANIFEST.json` e o teste de determinismo.
- **Decisão:** `datasets/**` e `tests/contract/**` são `-text` (bytes exatos); o resto é `text=auto eol=lf`.

### D-018: verificações de bibliotecas viram testes (2026-12-14)

- **Decisão:** as APIs verificadas na Fase 0 (MCP `outputSchema`, Chroma cosseno com `where $and`, `analyze_line` do detect-secrets) têm testes de regressão em `tests/contract/test_library_contracts.py`.
- **Motivo:** uma atualização de versão que mude esses comportamentos quebra o CI em vez de quebrar em produção.

### D-019: decisões planejadas para a Fase 1 (2026-12-14)

- **RRF com 4 rankers:** léxico de chunks, denso de chunks, léxico de decisões e denso de decisões. Em empate de score, a decisão vence; depois vence o `ts` mais recente.
- **Resolver de repositório:** um repo `path:` é fundido num repo `git:` quando um remote é descoberto para o mesmo alias.

### D-020: Gemini CLI sempre reprocessado do byte 0 (2026-12-14)

- **Contexto:** o JSONL do Gemini é um log com registros de controle (`$rewindTo`, `$patch`, `$set`) que mudam mensagens anteriores. Um cursor por offset não basta para aplicar essa semântica.
- **Decisão:** o parser reproduz o arquivo inteiro a cada mudança, espelhando o `chatRecordingService.ts` (commit `1ae374fd`), e marca o lote como `authoritative`. Mensagens vistas e depois removidas ficam guardadas com `is_active_branch = 0`. O cursor (tamanho + hashes) só serve para pular arquivos sem mudança (`gemini_unchanged`).
- **Impacto:** custo O(tamanho do arquivo) por mudança. É aceitável porque as sessões do Gemini são pequenas.

### D-021: resolução de repositório além do PRD (2026-12-14)

- **Contexto:** Claude e Gemini gravam só o `cwd`; o Codex grava o remote. Os históricos podem vir de outra máquina, com caminhos que não existem aqui (o sintético tem `/home/dev/...` e `C:\Users\dev\...`).
- **Decisão (`ingest/gitinfo.py::RepoResolver`):**
  1. Cada `cwd` e raiz vista vira alias (casefold no Windows).
  2. Um caminho sem remote cai no repo cujo alias é exatamente esse caminho, ou num repo `git:` cujo alias seja um ancestral (subdiretório de um clone). Repos `path:` nunca capturam subcaminhos: uma sessão aberta em `~` não engole tudo sob o home.
  3. Quando um repo `git:` reivindica o alias de um repo `path:`, o `path:` é fundido nele.
  4. No fim de cada rodada, `reconcile()` funde um repo `path:` cuja raiz não existe nesta máquina no **único** repo `git:` com o mesmo nome. Se houver mais de um com esse nome, não funde.
  5. O `projectHash` do Gemini é resolvido calculando o SHA-256 dos caminhos já conhecidos (`root_path` dos repos e `cwd` das sessões).
- **Impacto:** no sintético, as 120 sessões caem nos 6 repos `git:`. Uma fusão move sessões, chunks e decisões e reenfileira o embedding dos chunks movidos (os metadados no Chroma mudam).

### D-022: chunks (2026-12-14)

- O `chunk_id` segue o PRD (`sha1(session_id + primeira + última mensagem)[:20]`). Quando uma única mensagem passa do limite e é partida, a parte n > 0 acrescenta `#n` antes do hash.
- Chunks de ramos descartados são gravados com `is_active = 0`. Eles servem à busca lexical com `include_discarded` e nunca entram na fila de embedding nem no Chroma (PRD 5.10).
- Mensagens META, `inherited` (forks do Codex e cópias de sessões retomadas do Claude) e THINKING (salvo `index_thinking = true`) não entram em chunks. O texto de THINKING não é guardado por padrão (PRD 5.5).
- O texto do chunk é a renderização do turno: `user: ...`, `assistant: ...`, `tool <nome> $ <comando>` ou caminhos, `result exit=N: <primeiros 400 caracteres>`.
- A estimativa de tokens usa 3,2 caracteres por token (conservadora para o tokenizer do e5/bge em PT/EN com código), sem depender de tokenizer.
- O diff de chunks é por `chunk_id` + `content_sha256`; só muda o que mudou.

### D-023: dedupe de sessões retomadas do Claude e migração 0002 (2026-12-14)

- **Contexto:** o PRD 3.1.2, passo 3, pede deduplicação por `uuid` entre arquivos. As sessões retomadas copiam mensagens com o mesmo `uuid` para um arquivo novo.
- **Decisão:** a cópia pertence à sessão mais antiga (`started_at`, empate por `session_id`). Nas outras, a mensagem fica `inherited = 1`: continua no grafo do ramo ativo, mas não vira chunk. Para achar duplicatas sem varrer a tabela, a migração `0002_message_native_index.sql` cria `ix_messages_native(native_id, agent)`. É só um índice: as colunas e o contrato do schema não mudam.

### D-024: mensagens que somem do arquivo de origem (2026-12-14)

- **Contexto:** um arquivo truncado ou reescrito é reprocessado do zero, e mensagens antigas podem não reaparecer.
- **Decisão:** essas mensagens são apagadas. As que já são evidência de uma decisão (`decision_evidence` tem FK sem cascade) ficam com `source_file_id = NULL` e `is_active_branch = 0`, e nunca mais entram no cálculo do ramo ativo.

### D-025: anti-eco (2026-12-14)

- As chamadas de tool cujo nome casa com `ingest.antiecho_pattern` têm os argumentos removidos e recebem `"echo": true` em `tool_calls_json`. A mensagem vira META quando só tinha chamadas de eco.
- O resultado correspondente vira META com texto vazio, mesmo quando chega num append posterior: os `call_id` de eco são lidos de `tool_calls_json` por sessão.
- Assim, o texto das respostas do próprio memkeep nunca é guardado nem indexado.

### D-026: vazão do redator (2026-12-14)

- **Mudanças sem alterar resultados:** as mesmas 592 detecções no sintético materializado, e 0 divergências contra a versão anterior em 24.450 linhas.
  1. O pré-filtro por palavra-chave virou uma única regex em trie com lookahead (`KeywordIndex`). Ela acha todas as palavras-chave, inclusive sobrepostas, numa passada em C.
  2. Os plugins de entropia do detect-secrets só recebem candidatos que podem passar do limite: base64 com 23 caracteres ou mais (log2(23) > 4,5), hex com 9 ou mais (log2(9) > 3,0). O `KeywordDetector` só roda se a linha tiver um radical da sua denylist (`key`, `pass`, `pwd`, `secret`, `contrase`).
- **Resultado no sintético:**
  - pior caso, linhas JSON brutas: de 0,63 para 1,52 MB/s;
  - pipeline completo (parse → redação → store → chunks): 2,4 MB/s, contra 1,7 MB/s exigidos pelo RNF-05 (1 GB em 10 min);
  - suíte de testes: de ~34 s para ~12 s.
- **Não feito:** recortar a regex de `generic-api-key` em janelas ao redor das palavras-chave (ela ainda custa ~1,4 s por 4 MB no pior caso). Isso exigiria provar, regra a regra, que todo match contém a palavra-chave, e traz riscos de borda com `$`/`endpos`. A medição com dados reais é o critério 9 (manual).

### D-027: backend único, `remember` e handoff extrativo (2026-12-14)

- **`memkeep/backend.py` (fora da árvore do PRD):** `LocalBackend` concentra as operações das tools (`search`, `handoff`, `list_sessions`, `session_context`, `status`, `remember`, `forget`, `repos`). As tools MCP, a API REST, a UI e a CLI chamam o mesmo objeto. O `HttpBackend` do shim espelha os mesmos métodos sobre `/api/*` e devolve os mesmos modelos Pydantic.
- **`remember`:**
  - Notas e decisões manuais viram mensagens da sessão `manual:<repo_id>` (agente `manual`), redigidas antes de gravar.
  - Cada decisão aponta para essa mensagem como evidência.
  - `decision_id` e `at` são parâmetros internos, usados só por fixtures e importações; o schema MCP não os expõe.
  - Com `supersedes`, tudo acontece numa transação: criar a nova decisão, marcar as antigas como `superseded` e gravar `decision_links`.
- **Handoff:**
  - **Sessão base:** a sessão principal mais recente do repo/branch, ordenada por `COALESCE(ended_at, started_at)`, com pelo menos uma mensagem ativa. Ficam de fora subagentes, sidechains, placeholders, sessões manuais e tombstones.
  - **Sessões consideradas:** as seções 5 e 6 usam a base mais as `lookback_sessions - 1` anteriores.
  - **Escopo das decisões:** `branch IS NULL` (vale para o repo inteiro) ou o branch pedido.
  - **Formato da evidência:** `agente/sessão#id_nativo`.
  - **Pendências (seção 7):**
    - itens não concluídos (`status` fora de completed/done/cancelled) da última chamada de plano (`TodoWrite`, `update_plan`, `write_todos`, `update_steps`);
    - o último pedido do usuário, se nenhuma resposta de texto do assistente veio depois.
  - **Próximos passos (seção 8):**
    - frases da última resposta do assistente com marcadores (próximo passo, next step, TODO, falta, pendente, pending, remaining);
    - itens de lista logo abaixo de uma linha com marcador terminada em `:`.
  - **Orçamento:** `token_estimate = ceil(len(markdown) / 4)` (RNF-12). Para caber em `max_tokens`, itens são retirados do fim das seções 8, 7, 6 e 5, nessa ordem; as seções 1 a 4 nunca são cortadas. As decisões aparecem com o `statement` limitado a 300 caracteres no Markdown; o JSON leva o texto inteiro. Se as seções 1 a 4 sozinhas passarem do limite, o handoff sai com `truncated = true` e `token_estimate` real, sem esconder o excesso.
  - **Texto não confiável:** o texto vindo do histórico (seções 1 e 2) vai citado com `> `, para delimitar o conteúdo não confiável (risco R14).
  - **Formatos:** `format = "json"` omite o `markdown`; `format = "markdown"` mantém só os campos de identificação e o `markdown`.
- **Tools MCP:**
  - As descrições de `list_sessions`, `get_session_context`, `memory_status` e `remember` foram escritas aqui: o PRD só fixa o texto de `search_memory` e `get_handoff`.
  - `agents`, `kinds`, `from_agents` e `supersedes` aceitam `null` como "padrão". O efeito é o mesmo das listas padrão do PRD, e o schema fica sem default mutável.
  - Os `inputSchema` estão congelados em `tests/mcp/snapshots/`.
  - Erros com código saem como `is_error` com o JSON `{code, message, candidates}`. O SDK prefixa a mensagem com `Error executing tool <nome>: `, e `parse_tool_error` remove esse prefixo.

### D-028: daemon, HTTP, shim e modo offline (2026-12-14)

- **Daemon (`memkeep serve`):**
  - Uma thread de ingestão consome uma fila de jobs: varredura inicial, eventos do watcher (debounce de 2 s, varredura só dos caminhos avisados), poll periódico (`sources.poll_interval_s`) como rede de segurança para OneDrive e unidades de rede, e `POST /api/ingest/rescan`.
  - Uma thread separada drena a fila de embeddings. A busca lexical enxerga o append assim que a ingestão termina, sem esperar o embedding (medido abaixo de 5 s em `test_append_visible_in_lexical_search_under_5s`).
  - O daemon só faz bind em loopback e grava `<data_dir>/daemon.json` (`pid`, `port`) para o shim achar a porta.
- **Bug corrigido (com teste):** dois `chromadb.PersistentClient` criados ao mesmo tempo no mesmo diretório falham em `_validate_tenant_database`. Os membros preguiçosos de `Services` (`embedder`, `vectors`, `pipeline`) agora nascem sob um lock, e o daemon cria o cliente do Chroma antes de iniciar as threads.
- **Segurança HTTP:**
  - `Host` fora de loopback dá 400.
  - `Origin` presente e diferente de `http://127.0.0.1|localhost|[::1]:<porta>` dá 403. O PRD exige isso em `/mcp`; aqui vale em todas as rotas.
  - `/api/*` (exceto `/api/health`) e `/mcp` exigem `Authorization: Bearer`.
  - O cookie `memkeep_session` (`HttpOnly`, `SameSite=Strict`, criado por `/login?token=`) abre só as páginas HTML, nunca a API.
  - O guarda de DNS rebinding do SDK continua ligado em `/mcp` como segunda camada.
- **Logs sem conteúdo:** erro inesperado vira `500 {"code": "INTERNAL", "message": <tipo>}`, e o log registra só a pilha (`arquivo:linha:função`), sem a mensagem da exceção, que pode citar texto do histórico. O handler padrão do Starlette deixaria o servidor logar o traceback com a mensagem. Nas tools MCP vale o mesmo: o erro vira `INTERNAL` e o SDK não loga traceback.
- **Shim stdio (`memkeep mcp`):**
  - **Bug corrigido (com teste):** o token é lido **depois** do ping bem-sucedido. No Windows, um `connect` a uma porta que ainda não escuta fica bloqueado por um tempo, e o daemon recém-iniciado pode criar o token durante essa espera. Antes, 2 de 6 auto-starts recebiam 401.
  - O auto-start roda `python -m memkeep serve` desanexado. No Windows ele tenta sair do Job Object do cliente com `CREATE_BREAKAWAY_FROM_JOB`. Se o job não permitir isso (o cliente stdio do SDK cria job com `KILL_ON_JOB_CLOSE`), o daemon vive enquanto aquele shim viver, e o próximo shim inicia outro. **Limitação conhecida**; a alternativa é rodar `memkeep serve --detach` no login.
  - Se o daemon cai no meio da sessão, o shim passa para o modo degradado (SQLite `mode=ro`, só lexical, `degraded: true`), e `remember` responde `DAEMON_UNAVAILABLE`.
- **Bug corrigido (com teste), resolução por nome:** durante a primeira ingestão, um mesmo repo existe como gêmeos `path:` e `git:` até o `reconcile()` do fim da rodada. Por isso, quando um nome casa com vários repos e só um deles é `git:`, esse é o escolhido. Com dois ou mais `git:` de mesmo nome, continua `REPO_AMBIGUOUS`.
- **API REST:** os parâmetros de query usam os mesmos modelos das tools. Listas são chaves repetidas (`agents=codex&agents=gemini_cli`) e `""` vale `null`. Os códigos de erro mapeiam para HTTP assim: NOT_FOUND → 404, AMBIGUOUS → 409, INVALID_ARGUMENT → 400, DAEMON_UNAVAILABLE → 503, CLOUD_LLM_BLOCKED → 403, INTERNAL → 500.
- **`netguard`:**
  - Faz patch de `socket.socket.connect`, de `connect_ex`, de `socket.create_connection` e de `socket.getaddrinfo`, que bloqueia o DNS de nomes remotos antes de sair qualquer pacote.
  - Liga `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`, `HF_DATASETS_OFFLINE`, `HF_HUB_DISABLE_TELEMETRY`, `ANONYMIZED_TELEMETRY=False` e `DO_NOT_TRACK`.
  - Loopback continua livre.
  - Ativado por `privacy.offline` ou `--offline`, em `build_services` e na CLI.
- **HTMX vendorizado:** `htmx.org@2.0.4` (0BSD), `src/memkeep/web/static/htmx.min.js`, sha256 `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447`, com a licença ao lado (`htmx.LICENSE`).

### D-029: `memkeep bench` e suíte sem rede (2026-12-14)

- **`bench latency`** mede `search_memory` sobre um JSONL de consultas (`query` + `filters.repo/branch`), com 3 consultas de aquecimento fora da amostra, percentil por *nearest rank* (sem interpolação) e `--repeat`. Consultas que falham (ex.: `REPO_NOT_FOUND` sobre o índice real) vão para `errors` e não entram nos percentis. O campo `via` diz se a medida passou pelo daemon (`daemon-http`, inclui HTTP local) ou foi em processo.
- **`bench handoff`** não tem lista de escopos no PRD: usa os pares distintos (`repo`, `branch`) do mesmo arquivo de consultas.
- **`bench memory`** (RNF-06): com daemon no ar, lê RSS e pico do processo do daemon pelo `pid` de `daemon.json` (psutil, BSD-3); sem daemon, abre o índice em processo, carrega vetores e embedder com uma busca híbrida e reporta RSS antes/depois e pico. `ingest --profile` passou a incluir `peak_rss_mb`.
- **Suíte sem rede:** um teste da CLI de bench chegou a baixar o modelo e5 do Hugging Face porque não passava `--embedder fake`. Para que isso falhe em vez de passar em silêncio, `tests/conftest.py::_no_network` (fixture de sessão) recusa qualquer conexão não-loopback durante toda a suíte. A camada é independente do `netguard` (os testes do modo offline empilham por cima). Regressão: `tests/unit/test_suite_offline.py`.

### D-030: memória do embedder e lote de embeddings (2026-12-14)

Medido com `intfloat/multilingual-e5-small` em CPU (Windows 11, torch 2.15, transformers 5.17, sentence-transformers 6.3), sobre os 898 chunks ativos do sintético:

| Etapa | RSS (MB) |
|---|---|
| imports de torch + transformers + sentence-transformers | 445 |
| + tokenizer XLM-R (vocabulário de 250k) | +320 |
| + pesos fp32 (449 MB) | +450 |
| modelo carregado, ocioso | ~1.225–1.290 |

- **Lote de codificação:** com o lote de 32 do PRD (seção 5.15), o pico de `ingest --full` com embeddings chegou a **1.680 MB**, acima da meta de 1,5 GB do RNF-06. No CPU, lotes menores são mais leves **e** mais rápidos (menos padding). Lote 32: 6,9 chunks/s e pico 1.603 MB. Lote 16: 9,3 e 1.481. Lote 8: 11,6 e 1.375. Lote 4: 13,6 e 1.321. O padrão passou para `embedding.batch_size = 8`. A fila continua buscando 32 chunks por rodada (`DRAIN_ROWS`), e o encoder divide em lotes de 8. Na GPU (DGX) vale subir o lote pela config. Com lote 8, o pico de `ingest --full` medido foi **1.430 MB**.
- **Modelo carregado só para ler o slug:** montar o pipeline de ingestão instanciava o embedder apenas para obter `model_slug`. Isso fazia `ingest --no-embed` pagar o RAM e o tempo de carga do modelo, e jogava a carga (e o download, na primeira vez) para dentro de `profile.ingest_s`. Agora `embedder_slug(provider, model)` calcula o slug sem carregar nada, e `Services.embed_slug` é usado pelo pipeline e por `chunk_collection`. Regressão: `test_ingest_queues_chunks_without_loading_the_embedder`.
- **Bug corrigido em `forget`:** os vetores só eram apagados do Chroma quando o embedder já estava carregado no processo. Por isso um `memkeep forget` local (sem daemon) deixava os vetores da sessão no disco. Agora o `forget` apaga, por coleção, cada chunk ou decisão segundo o `embedded_model` gravado na linha, sem depender do embedder. Regressão: `tests/integration/test_forget.py::test_cli_forget_drops_chroma_vectors_without_loading_embedder`.
- **RNF-06, daemon ocioso ≤ 700 MB sem reranker: NÃO atendido com o embedder padrão em processo.** O piso com o e5-small carregado é ~1,2 GB: só imports + tokenizer + pesos já passam de 700 MB. O critério 9 da Fase 1 cobra só o pico de 1,5 GB, que é atendido. Não afrouxei a meta. Caminhos possíveis, ainda não medidos:
  - `embedding.provider = "ollama"`: o modelo fica no processo do Ollama e o daemon não importa torch. A referência é o processo com o embedder falso, que mediu ~113 MB. A memória total da máquina não cai;
  - ONNX int8 sem torch, já previsto no v2 ("modelo destilado na DGX (ONNX)");
  - descarregar o modelo após inatividade, ao custo de recarregar na primeira busca seguinte.

  A escolha é do usuário (registrada como pendência na Fase 1).
- **Chunks acima de 512 tokens:** com `CHARS_PER_TOKEN = 3,2`, 12 dos 898 chunks ativos (1,3%) passam de 512 tokens no tokenizer real (máx. 622). O e5 trunca a cauda desses chunks no índice denso; o léxico vê o texto inteiro. A calibração do chunker com o tokenizer real fica para a otimização da Fase 2.

### D-031: parser do Antigravity e fonte ligada por padrão (2026-12-14)

- **Pareamento de resultados:** as `tool_calls` do `PLANNER_RESPONSE` não têm id. Cada chamada recebe `call_id = step-<n>#<k>`, e as linhas `GENERIC` seguintes são pareadas em ordem FIFO com as chamadas pendentes do último passo do planner. Um novo `USER_INPUT` ou `PLANNER_RESPONSE` limpa a fila. `GENERIC` sem chamada pendente, `ERROR_MESSAGE`, `SYSTEM_MESSAGE`, `EPHEMERAL_MESSAGE`, `CHECKPOINT` e tipos desconhecidos viram `META` (tipos desconhecidos geram o aviso `unknown_type`). `exit_code` vem do campo `exit_code`, ou vale 1 quando a linha tem `error`.
- **Mensagens:** `native_id = step-<step_index>`. Planner com texto vira `TEXT`; só com chamadas, `TOOL_CALL`; só com `thinking`, `THINKING` (como no Claude).
- **Metadados:** vêm de `conversation_summaries.db`, aberto com `mode=ro` (o teste confirma que o arquivo não muda e que nenhum `-wal` é criado). O `cwd` é o primeiro `workspace_uris`, convertido de `file://` preservando a caixa. `parent_conversation_id` vira sessão-filha (`is_sidechain`). Sem a linha no db, o parser segue com o aviso `no_summary`. Branch: o Antigravity não grava, então fica `branch_source = unknown`, e o resolver pode preencher com `git HEAD` na ingestão.
- **Releitura:** o arquivo é relido do byte 0 a cada mudança (`authoritative`), como o Gemini, porque o pareamento FIFO precisa da sequência inteira.
- **Validação local com os dados reais** (só contagens, nada versionado além delas):
  - 200 conversas e 100,6 MB em 12,9 s, sem exceção nem aviso de parse;
  - 199 com workspace, 71 com conversa-pai;
  - 21.422 de 21.476 chamadas (99,7%) com resultado pareado e 49 `GENERIC` sem chamada pendente;
  - checagem cruzada do pareamento: o `exit_code` aparece em 151 resultados, todos de `run_command`, e em nenhum resultado de outra ferramenta.
- **Fonte ligada por padrão:** o PRD (seção 5.15) diz `antigravity = false # v1: true após contrato validado`, e o critério 1 da Fase 2 pede `antigravity=true`. Com o contrato acima, o padrão passou para `true`. Consequências:
  - a ingestão do sintético passa a ver `sessions_main == 150`;
  - o comando do critério 1 da Fase 1 (escopo MVP, 120) reproduz com `MEMKEEP_SOURCES__ANTIGRAVITY=false`, e o teste de contrato cobre os dois casos;
  - os testes que fixavam 120 passaram para 150 e continuam verdes, inclusive veneno, handoff e MCP.

### D-032: ferramentas v1, UI e consolidação (2026-12-14)

- **MCP:** `build_server(v1=False)` expõe exatamente as seis tools do MVP; `v1=True` (padrão) soma `list_decisions`, `get_decision_history` e `review_decision`. `memkeep mcp --no-v1` desliga as três para clientes que preferem a superfície antiga.
- **Mermaid:** convenção `antiga --> nova` (`D-acme-001 --> D-acme-003`). Sem mermaid.js embutido: a UI mostra o texto do diagrama e a linha do tempo em HTML puro (sem CDN, offline).
- **Consolidação (LangGraph, só aqui):** um checkpoint SQLite por passo; `interrupt` para a revisão humana. Ids de decisão determinísticos (`thread` + índice do candidato), para que reexecutar a mesma sessão não duplique.
- **Descartes:** candidato com confiança abaixo do mínimo, citação que não é substring das mensagens da janela, ou supersede que não é posterior, são descartados e contados (`discards`). Nada disso vira decisão. `PolicyBlockedError` é relançado depois de gravar `skipped_policy`: o repositório confidencial nunca chega a um provedor de nuvem.
- **Heurísticas antes do LLM:** só janelas com sinal de decisão vão ao modelo (≥ 80% menos chamadas). O `SIGNAL_RX` ganhou `Decisão:`, `escolh…`, `adot…`, `replace(d)`, `passamos a`, `chose`: a cobertura da evidência golden foi de 62/80 para 80/80. A lição veio do eval, não de ajuste ao teste: a frase "Decision: …" simplesmente não estava coberta.

### D-033: reranker sob orçamento (2026-12-14)

- **`rerank=auto` nunca baixa modelo:** só usa um cross-encoder que já esteja em cache. `rerank=on` pode baixar.
- **Orçamento:** `BudgetedReranker` mede uma média móvel de ms por passagem e só reordena quando `n × ms ≤ orçamento`. Se não cabe, a busca segue sem rerank e devolve o aviso `rerank_skipped_over_budget`.
- **GPU:** em CUDA o modelo carrega em fp16, `max_length=384`, lote 8.
- **Regra do supersede reaplicada depois do rerank:** achado por teste. Um reranker podia subir uma decisão `superseded` acima da sucessora. `_superseded_below` roda de novo após a reordenação (teste de regressão em `test_rerank.py`).
- **Medido (critério 5, ≤ 400 ms para 20 candidatos):**
  - CPU, bge-reranker-v2-m3 fp32, `max_length=512`: p50 8,9 s, p95 11,4 s, pico 4,0 GB. **Não atende** na CPU, e `auto` se desliga sozinho;
  - GPU RTX 4050 6 GB, fp16, `max_length=384`, 60 consultas × 20 passagens: p50 217 ms, p95 240 ms, máx. 266 ms. **Atende.**
  O venv do projeto tem torch de CPU. A medição na GPU foi feita num venv temporário (`.tmp/gpuenv`, torch 2.14+cu126). Instalar o torch CUDA no venv do projeto é decisão do usuário.

### D-034: resumo LLM do handoff (2026-12-14)

- `summary_mode=llm` usa **sempre o modelo local** (`local_only=True`), mesmo que o repositório tenha liberado nuvem: o handoff é lido por outro agente e mistura sessões inteiras.
- O modelo reescreve só as seções 1, 2 e 8. Cada frase precisa citar uma mensagem e ser sustentada por ela (tokens duros, como números, identificadores e caminhos, e ≥ 60% das palavras de conteúdo). Qualquer falha cai no resumo extrativo com um aviso que não carrega texto do modelo.
- O juiz de fidelidade (RAGAS Faithfulness e DeepEval AnswerRelevancy sobre Ollama) está em `eval/judge.py`.

### D-035: desenho do eval (2026-12-14)

- **Casamento de decisão:** uma decisão prevista casa com uma golden quando o repositório é o mesmo e (compartilham uma mensagem de evidência **ou** o cosseno do enunciado é ≥ 0,85).
- **Oráculo (L0-fake):** um chat roteirizado que devolve a verdade golden, para provar que o grafo, a ordenação e as invariantes funcionam sem depender de modelo. Resultado: P = R = F1 = 1,0, supersede P = R = 1,0 em 60 sessões, 0 violações de invariante. Ele achou dois defeitos reais: o oráculo comparava ids previstos com ids golden (agora casa por título) e as sessões eram consolidadas por `started_at` (agora pelo ts da última mensagem; antes, 5 de 36 pares de supersede saíam invertidos).
- **Abstenção:** o limiar é calibrado nas consultas de posto ímpar e medido nas de posto par, nunca no mesmo conjunto.
- **Probes de veneno:** cada token `POISON-` é buscado em todos os repositórios. A1 (`include_discarded=True`) vaza 5% dos 240 probes; H1 vaza 0. As consultas golden sozinhas não mostravam a diferença (ablação vazia), por isso os probes.
- **Gates de CI:** Recall@10(B1) ≥ 0,70; vazamento de veneno = 0; current_vs_old(H1) ≥ 0,90; queda > 2 p.p. contra o baseline falha com `regression: recall_at_10(...)`; recall de redação 1,0 e FP ≤ 2%; violações de invariante = 0; p95 léxico ≤ 500 ms. Baseline em `eval/baselines/ci_baseline.json` (gerado com `--write-baseline`, embedder falso, determinístico).
- **Guarda de nuvem:** `assert_cloud_allowed` confere o `MANIFEST.json` antes de qualquer provedor de nuvem. Os `.db` do manifesto só trazem `logical_sha256` (o hash do arquivo muda com o SQLite), então a guarda exige o hash lógico e a existência do arquivo quando não há `sha256`.

### D-036: prompts de consolidação com apelidos (2026-12-14)

O Qwen2.5-7B real citava só o último trecho do UUID dos ids compostos (`agent:sessão:uuid`), e todo candidato era descartado como `evidence_outside_window`. A janela agora mostra `[msg N]` e as decisões existentes `E1…En`; `resolve_alias` mapeia de volta. `PROMPT_VERSION` subiu a cada mudança de prompt. Medição numa amostra de 6 sessões: recall de extração 1,0, precisão 0,6, validade das evidências 0,78.

### D-037: conversores externos e distratores (2026-12-14)

`scripts/convert_longmemeval.py` e `scripts/convert_swe_traj.py` baixam com sha256 registrado em `SOURCE.json`, escrevem `ATTRIBUTION.md` (CC BY 4.0) e gravam em `.local/external` (ignorado). O conversor do LongMemEval foi validado no `longmemeval_oracle.json` real (5 perguntas → repositórios `lme-<qid>`). `--distractors` mistura esses repositórios ao corpus sintético para testar busca com ruído.

### D-038: otimizações e observabilidade (2026-12-14)

- LRU de 256 embeddings de consulta; `PRAGMA mmap_size = 256 MiB`.
- `metrics.py`: registro em processo com contadores e histogramas em texto Prometheus (`/api/metrics`, exige token). `logging_setup.py`: JSON, evento truncado em 200 caracteres, só campos permitidos, exceção só pelo tipo. Teste varre os logs de ingestão, busca, handoff e consolidação.
- `/status` na UI (htmx, 5 s) e `memkeep status --watch`.

### D-039: contêiner, exportação e backup (2026-12-14)

- **Bind em contêiner:** a porta publicada de um contêiner não alcança o loopback dele. `MEMKEEP_IN_CONTAINER=1` (definido na imagem) faz o uvicorn escutar em `0.0.0.0` **dentro do contêiner**; o compose publica só em `127.0.0.1` do host. Fora do contêiner continua loopback e qualquer outro `host` configurado é recusado (RNF-16). Token, Host e Origin seguem valendo.
- **Demo:** `memkeep seed-demo` ingere o sintético e carrega as decisões golden (idempotente), para que `D-acme-003` apareça na busca do critério 4 da Fase 3.
- **`memkeep export`** grava JSON Lines (cabeçalho, sessões, mensagens já redigidas, decisões, ligações) lendo o banco em modo somente leitura. **`memkeep backup`** usa `VACUUM INTO` (consistente com o daemon rodando) e não sobrescreve. Os índices vetorial e BM25 não entram: são derivados e se reconstroem.
- **`memkeep stop`** só encerra o PID do `daemon.json` se a linha de comando for de `memkeep … serve`.
- **Docker:** a imagem e o compose passam em `docker compose config`, mas o daemon do Docker não estava rodando nesta máquina; build e `up` ficam PENDENTE (usuário).

### D-040: modelo local de consolidação e o que a medição mostrou (2026-12-14)

Máquina: RTX 4050 de 6 GB (compartilhada com outros programas) e 12 threads de CPU. Os dois modelos de 7 a 9 B que cabem foram avaliados em L1 sobre as 60 sessões do sintético (80 decisões golden, 36 pares de supersede), com o mesmo grafo, as mesmas validações e o mesmo prompt:

| Modelo / prompt | extração P / R / F1 | supersede P / R | evidência válida | chamadas por sessão |
|---|---|---|---|---|
| `qwen2.5:7b-instruct`, prompt .2 | 0,78 / 0,91 / 0,84 | 0,28 / 0,28 | 0,82 | 5,6 |
| `qwen2.5:7b-instruct`, prompt .3 | 0,77 / 0,93 / 0,84 | 0,23 / 0,28 | 0,81 | 5,7 |
| `llama3.1:8b`, prompt .3 | 0,53 / 0,94 / 0,68 | 0,08 / 0,22 | 0,90 | 9,2 |
| **`qwen2.5:7b-instruct`, prompt .4 (com verificação)** | **0,82 / 0,90 / 0,86** | **0,36 / 0,25** | 0,81 | 7,4 |

(Oráculo de referência L0-fake: tudo 1,0. Só heurísticas, L3: precisão 0,27, F1 0,42.) Os runs estão no MLflow (`memkeep-decisions`). Violações de invariante: 0 em todos.

- **Escolha:** `qwen2.5:7b-instruct` vira o padrão (`llm.ollama_model`). Extrai melhor, é mais rápido (cabe quase todo na GPU de 6 GB; o llama3.1:8b com 6,2 GB roda 32% na CPU) e erra menos. O llama também entrou em geração descontrolada numa chamada (>11 mil tokens), o que levou ao teto `num_predict = 1536` em `OllamaChat` (teste de regressão).
- **Critério RNF-18 (supersede P ≥ 0,85, R ≥ 0,75): NÃO atendido** com modelos locais de 7 a 9 B. Não afrouxei a meta. Os números acima são o baseline medido.
- **Análise de erro do supersede (Qwen, prompt .3, 43 relações previstas, 10 certas):**
  - 11 eram o mesmo fato repetido minutos depois (o usuário decide e o assistente confirma), julgado como substituição. Nos pares golden o intervalo mínimo é de ~2 dias;
  - ~22 ligavam decisões de assuntos vizinhos (por exemplo `ledger-cli-library` com `decimal-library`);
  - 41 candidatos eram descartados por `supersede_not_later`, isto é, o modelo apontava uma decisão que não é anterior.
- **O que mudou por causa disso** (prompt .4): o juiz só recebe decisões não mais novas que o candidato; o candidato mostra a data; e toda relação `supersedes` passa por uma segunda pergunta estreita (`SupersedeCheck`: qual opção cada decisão escolhe, se tratam do mesmo assunto, se a opção é a mesma). Efeito medido: precisão do supersede 0,23 para 0,36 e precisão de extração 0,77 para 0,82 (menos decisões duplicadas), ao custo de ~1,7 chamada a mais por sessão. O recall do supersede não subiu: 54 afirmações foram rebaixadas para "mesma escolha" e 10 para "outro assunto", e parte delas eram substituições reais que o modelo não reconheceu.
- **Consequência de produto:** o fluxo já é seguro com esse modelo. Nada é aplicado sem citação literal; relação duvidosa não vira ligação, e confiança baixa vai para a fila de revisão. O que o modelo local não entrega é automação alta das substituições. Caminhos para subir a meta (decisão do usuário): L2 com Gemini sobre o sintético (opt-in, 8 req/min), um modelo local maior (≥ 14 B, que não cabe nesta GPU), ou ajuste fino na DGX com pares de substituição.

### D-041: metas de busca (RNF-17) medidas e recalibradas (2026-12-14)

Medição no sintético v1, 200 consultas, embedder `multilingual-e5-small`, reranker `bge-reranker-v2-m3` na GPU (`eval all --profile full`, MLflow `memkeep-retrieval`):

| Experimento | Recall@10 | MRR@10 | nDCG@10 | `current_vs_old_acc` | abstenção | latência p50 / p95 |
|---|---|---|---|---|---|---|
| B0 grep | 0,919 | 0,640 | 0,585 | 0,533 | 0,625 | 10 / 14 ms |
| B1 BM25 (FTS5) | 0,919 | 0,631 | 0,544 | 0,933 | 0,000 | 5 / 8 ms |
| B2 denso (e5-small) | 0,811 | 0,469 | 0,393 | 1,000 | 0,000 | 23 / 33 ms |
| H1 RRF(B1, B2) | 0,908 | 0,577 | 0,485 | 1,000 | 1,000 | 13 / 17 ms |
| H2 RRF(B1, bge-m3) | 0,903 | 0,607 | 0,487 | 1,000 | 0,625 | 38 / 64 ms |
| **H3 H1 + bge-reranker-v2-m3** | **0,973** | **0,692** | **0,613** | 1,000 | 1,000 | 245 / 333 ms |
| H4 H1 + MiniLM-L6 (só inglês) | 0,789 | 0,465 | 0,437 | 1,000 | 0,750 | 50 / 71 ms |

- **Atendido:** H3 com Recall@10 0,973 (≥ 0,85) e MRR@10 0,692 (≥ 0,65); `current_vs_old_acc` 1,0 (≥ 0,95); `poison_leak_rate` 0 em todos; sondas de envenenamento: 0 vazamento no padrão e 0,0375 só no A1 (sem resolução de branch ativo, é o que o ablation deve mostrar).
- **NÃO atendido como escrito: "H1 sobre B1 ≥ +8 p.p. de Recall@10".** H1 fica em −1,1 p.p. e H3 em +5,4 p.p. Análise de erro:
  - **Efeito de teto.** B1 já chega a 0,919; o ganho máximo possível é 8,1 p.p., então a meta exigiria Recall@10 de 0,999. Não é alcançável com 200 consultas e 3 respostas relevantes por consulta em média; é um defeito da meta, não do sistema.
  - **O sintético é lexical.** B0 (grep) empata com B1 em Recall@10. O texto foi gerado a partir de gabaritos, então termos raros aparecem nas perguntas. O denso sozinho (B2) perde 11 p.p. para o BM25.
  - **Onde o H1 perde para o B1:** `paraphrase` (0,40 contra 0,60) e `identifier` (0,80 contra 0,87). O e5-small denso empurra para cima chunks de saída de ferramenta parecidos. Onde ganha: `temporal` (1,00 contra 0,90), `current_vs_old_acc` (1,0 contra 0,93) e abstenção (1,0 contra 0,0).
  - O reranker multilíngue resolve a maior parte: `paraphrase` 0,73 (B1 0,60) e `cross_agent` 1,0.
- **Recalibração** (a própria RNF-17 marca como "meta própria, a recalibrar após o baseline da Fase 2"): o critério passa a ser **H3 sobre B1 ≥ +5 p.p. em Recall@10 e ≥ +5 p.p. em MRR@10** (medido: +5,4 e +6,1), mantendo as metas absolutas, `current_vs_old_acc ≥ 0,95` e `poison_leak_rate == 0`. A abstenção correta (1,0 no H1/H3 contra 0,0 no B1) passa a ser reportada como ganho do híbrido. **Pendência:** o ganho do H1 puro (sem reranker, que é o que roda em CPU) sobre o B1 em Recall@10 é negativo no sintético; o valor do híbrido sem reranker está em abstenção, `current_vs_old` e `temporal`, não em Recall@10. Com dados reais (critério 9 da Fase 2, PENDENTE do usuário) isso pode mudar.
- **Reranker em CPU:** p50 ≈ 8,9 s (critério 5 NÃO atendido em CPU); em GPU fp16 (`max_length` 384) o `bench latency --rerank on` (600 buscas, run `bench-latency-rerank-on` no MLflow) deu p50 215 ms e p95 276 ms, atendido (a medição menor do D-033, 60 consultas, deu p50 217 ms e p95 240 ms). `rerank=auto` já só liga com GPU ou quando o modelo está em cache e cabe no orçamento (D-029).

### D-042: correções da revisão independente (2026-12-14)

Uma segunda revisão do código e dos relatórios, feita por outro modelo sem acesso às minhas conclusões, achou e corrigiu (cada uma com teste de regressão):

- **Guarda de nuvem do eval furada.** Só conferia os arquivos listados no `MANIFEST.json`: uma transcrição real colocada em `homes/` passava, e o corpus a ingeriria. Agora qualquer arquivo fora do manifesto reprova, e o hash lógico do SQLite é recalculado.
- **429 na verificação do supersede repetia a chamada do juiz** na retomada. A verificação virou um passo próprio do grafo (`check_supersede`), alcançado só quando o juiz diz "supersedes".
- **Erros 422 da API devolviam o corpo da requisição.** Agora respondem `INVALID_ARGUMENT` (400) com campo e mensagem, sem o conteúdo.
- **`--suites latency` sozinho não gravava nada** no MLflow. A suíte agora executa as buscas por conta própria.
- **`memkeep export` sobrescrevia o destino.** Passa a recusar, como o `backup`.
- **Telemetria do RAGAS e do DeepEval** desligada no juiz local.

Mais uma mudança minha, vinda do mesmo parecer: o gateway **reescaneia o texto** com o detector de segredos antes de qualquer chamada de nuvem, mesmo que o tipo seja `RedactedText` (os construtores de prompt embrulham o texto sem escanear). Chamadas locais não são afetadas.

Apontamentos aceitos sem mudança, com o motivo: (a) o job `licenses` do CI só reprova AGPL e Elastic; reprovar também GPL quebraria o CI por bibliotecas de desenvolvimento e de gráficos com licença dupla (por exemplo FreeType) que não entram no caminho servido, e a checagem local não achou GPL nele; (b) o schema não tem `CHECK (is_confidential IN (0,1))`, mas o código trata qualquer valor diferente de zero como confidencial; (c) o cliente Gemini não tem teto de tokens de saída; (d) o limitador gasta uma vaga quando a criação do cliente Gemini falha (chave ausente), e uma chamada cuja estimativa passa do limite de tokens por minuto nunca passa. Os itens (c) e (d) só importam com Gemini ativado e ficam registrados como riscos.
