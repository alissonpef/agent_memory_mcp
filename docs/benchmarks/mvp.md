# Benchmarks do MVP (Fase 1)

Este documento registra os critérios 9 (desempenho local) e 10 (registro real nos agentes) da Fase 1. Os dois rodam **na máquina do usuário, sobre os históricos reais**, e nenhum conteúdo real é copiado para cá: só números e trechos de saída de comandos (`status`, listas de MCP).

## 1. Referência no dataset sintético (medido nesta implementação)

Máquina de desenvolvimento: Windows 11, Python 3.12, só CPU, Chroma em disco, medido em 2026-12-14. Corpus: `datasets/synthetic/v1/homes` (128 arquivos, 3,8 MB, 7.235 mensagens, 918 chunks, 898 ativos). Consultas: as 200 golden queries, `--repeat 5`, ou seja, 1.000 amostras por modo, em processo (`via: in-process`). Duas configurações:

- **falso:** `HashEmbedder`, o embedder determinístico de teste;
- **e5:** `intfloat/multilingual-e5-small`, o padrão, com lote 8 (D-030).

Comandos:

```bash
uv run memkeep ingest --full --homes datasets/synthetic/v1/homes --data-dir .tmp/mvp --embedder fake --profile --json
uv run memkeep bench latency --data-dir .tmp/mvp --embedder fake --queries datasets/synthetic/v1/golden_queries.jsonl --mode hybrid --repeat 5 --json
uv run memkeep bench handoff --data-dir .tmp/mvp --embedder fake --repeat 5 --json
uv run memkeep bench memory  --data-dir .tmp/mvp --embedder fake --repo acme-billing --json
# o mesmo com --data-dir .tmp/mvp-e5 --embedder sentence_transformers
```

| Medida | Meta | falso | e5 (CPU) |
|---|---|---|---|
| ingestão: parse + redação + chunks (`profile.ingest_s`) | — | 2,5 s (1,54 MB/s) | 1,9 s (2,02 MB/s) |
| embeddings de 898 chunks (`profile.embed_s`) | — | 3,4 s | 78,2 s |
| pico de RAM de `ingest --full` com embeddings | ≤ 1.536 MB | 116 MB | 1.430 MB |
| busca híbrida p50 / p95 | ≤ 120 / ≤ 300 ms | 9,4 / 12,5 ms | 28,3 / 38,9 ms |
| busca léxica p50 / p95 | — | 2,7 / 4,8 ms | — |
| busca semântica p50 / p95 | — | — | 23,9 / 30,2 ms |
| `get_handoff` p50 / p95 (16 escopos repo×branch, 80 amostras) | p95 ≤ 800 ms | 1,5 / 3,6 ms | 1,3 / 2,0 ms |
| RSS com índice e embedder carregados (`bench memory`) | ≤ 700 MB (daemon ocioso) | 113 MB | **1.290 MB (não atende)** |

Observações:

- **Pico da ingestão:** antes do D-030 (lote 32, modelo carregado só para ler o slug), o pico da ingestão com e5 foi 1.680 MB, acima da meta. Com lote 8, ficou em 1.430 MB.
- **RSS ocioso:** a meta de 700 MB não é atingível com torch + e5-small no mesmo processo. Só os imports, o tokenizer e os pesos já somam ~1,2 GB. Detalhe e opções em D-030.
- **Execução:** nenhuma consulta falhou (`errors: {}`) e todas rodaram no modo pedido (`modes_used`).
- **Primeira carga do modelo:** a primeira execução com e5 baixa o modelo (~470 MB) para o cache do Hugging Face; as seguintes podem usar `HF_HUB_OFFLINE=1`.

Esses números **não** substituem o critério 9: o corpus sintético é pequeno e cabe inteiro em cache. Servem de linha de base e para detectar regressões.

## 2. Critério 9: desempenho com os históricos reais (PENDENTE (usuário))

Rodar na sua máquina, com o embedder padrão (`intfloat/multilingual-e5-small`):

```bash
uv sync --extra ml                                   # sentence-transformers + torch (CPU)
uv run memkeep ingest --full --profile --json        # ingestão completa dos históricos reais
uv run memkeep bench latency --queries datasets/synthetic/v1/golden_queries.jsonl --mode hybrid --repeat 5 --json
uv run memkeep bench handoff --json
uv run memkeep serve --detach; uv run memkeep bench memory --json   # RSS do daemon ocioso (RNF-06)
```

Metas: ingestão termina sem `files_error`; `p95_ms` ≤ 300 na busca híbrida (RNF-01); `p95_ms` ≤ 800 no handoff (RNF-03); `peak_rss_mb` ≤ 1.536 na ingestão (RNF-06; aparece em `profile.peak_rss_mb` do `ingest --profile` e em `bench`). Se algo falhar, abrir uma issue com o perfil antes de avançar.

As golden queries citam os repositórios sintéticos (`acme-billing` etc.). Sobre o índice real, elas medem a **latência** de consultas típicas, não a relevância. Consultas com `REPO_NOT_FOUND` aparecem em `errors` e não entram nos percentis. Para medir só com os seus repositórios, gere um arquivo JSONL no mesmo formato (`{"query": ..., "filters": {"repo": ...}}`) numa pasta ignorada pelo git (ex.: `.local/`).

| Medida | Meta | Resultado |
|---|---|---|
| `memkeep ingest --full` (arquivos, erros, duração, MB/s) | termina, 0 erros | _preencher_ |
| pico de RAM na ingestão | ≤ 1,5 GB | _preencher_ |
| busca híbrida p50 / p95 | ≤ 120 / ≤ 300 ms | _preencher_ |
| handoff p95 | ≤ 800 ms | _preencher_ |
| RSS do daemon ocioso (`bench memory` com o daemon no ar) | ≤ 700 MB | _preencher_ (esperado ~1,2 GB com e5 em processo; ver D-030) |

## 3. Critério 10: registro real nos agentes (PENDENTE (usuário))

Passo a passo em `docs/mcp_setup.md`. Evidências a anexar aqui (saída de comando, sem conteúdo de conversas):

```bash
claude mcp add --transport stdio --scope user memkeep -- memkeep mcp
claude mcp list                      # colar a linha do memkeep (connected)
codex mcp add memkeep -- memkeep mcp
gemini mcp add --scope user memkeep memkeep mcp   # ou Antigravity via ~/.gemini/config/mcp_config.json
```

Numa sessão de cada agente, dentro de um repositório indexado, pedir "use get_handoff" e anotar se a resposta começou com `# Handoff — <repo>@<branch>`. Não colar o conteúdo do handoff.

| Agente | Registro | `get_handoff` respondeu | Observações |
|---|---|---|---|
| Claude Code | _preencher_ | _preencher_ | |
| Codex CLI | _preencher_ | _preencher_ | |
| Gemini CLI / Antigravity | _preencher_ | _preencher_ | |
