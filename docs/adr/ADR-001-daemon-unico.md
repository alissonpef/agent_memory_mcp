# ADR-001: um único daemon dono do índice; servidores MCP stdio são shims

- **Status:** aceita (Fase 0)
- **Data:** 2026-12-14
- **Fonte:** PRD, seção 5.1; risco R10

## Contexto

Cada CLI de agente (Claude Code, Codex, Gemini CLI) inicia o **seu próprio** processo MCP stdio. Com três agentes abertos, seriam três processos querendo escrever no mesmo índice. O `chromadb.PersistentClient` não é seguro entre processos, segundo o mantenedor no issue #1441 e o cookbook do Chroma. Três watchers também duplicariam a ingestão.

## Decisão

- `memkeep serve` é **um** processo daemon, garantido por um lock de arquivo `<data_dir>/daemon.lock` (`filelock`). Ele é o único escritor de SQLite e Chroma e roda: watcher, ingestão, fila de embeddings, consolidação (v1), FastAPI (Web App e API REST) e MCP streamable HTTP em `/mcp`.
- `memkeep mcp` é um servidor MCP stdio **leve** que expõe as mesmas tools e as encaminha ao daemon por HTTP local.
  - Se o daemon não responder, o shim tenta iniciá-lo (`memkeep serve --detach`, timeout de 15 s).
  - Se não conseguir, cai para o **modo degradado somente leitura**: só busca lexical via SQLite `mode=ro`, que é seguro entre processos com WAL. Toda resposta nesse modo traz `"degraded": true`.
- Os clientes podem registrar o servidor por stdio (mais simples) ou por HTTP (`http://127.0.0.1:8765/mcp`).

## Alternativas rejeitadas

- **Um índice por processo MCP:** triplica o custo de ingestão e de embeddings e as buscas divergem entre agentes.
- **Chroma em modo cliente/servidor (`chroma run`):** é mais um processo para instalar e supervisionar, e o SQLite (FTS5, decisões, estado de ingestão) continuaria com o mesmo problema de escritores concorrentes.
- **Lock por escrita em cada processo:** é frágil com o HNSW do Chroma, cujos arquivos ficam em memória e são persistidos em lote.

## Consequências

- A tool MCP precisa do daemon para escrever (`remember`/`forget`). Sem daemon, essas tools devolvem `DAEMON_UNAVAILABLE`.
- O shim é fino: os schemas e handlers das tools ficam em `mcp_server/tools.py` e são compartilhados pelos transportes HTTP e stdio.
- Um teste de contrato com o SDK `Client` em processo cobre as duas rotas, direta e via shim.
