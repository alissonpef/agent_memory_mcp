# Bibliotecas e integração MCP: verificações da Fase 0

Cada item abaixo também é coberto por um teste de regressão em `tests/contract/test_library_contracts.py`. Assim, uma atualização de versão que quebre o comportamento falha no CI.

## MCP SDK 2.3.0

- **Fonte:** [V-run] `mcp==2.3.0` instalado ([PyPI](https://pypi.org/project/mcp/2.3.0/); código em [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk), licença MIT).
- O servidor é `from mcp.server import MCPServer`; o cliente em processo é `from mcp import Client`, e `Client(server)` conecta direto, sem transporte.
- **Pydantic → `outputSchema`:** uma tool cuja anotação de retorno é um `BaseModel` publica `outputSchema` = JSON Schema do modelo. O resultado de `call_tool` traz `structured_content` (dict validado), `content` (texto serializado) e `is_error`.
- Argumentos inválidos (por exemplo, um `int` onde se espera `str`) **não** levantam exceção no cliente: voltam como `is_error = True` com a mensagem de validação.
- O HTTP sai de `MCPServer.streamable_http_app(streamable_http_path="/mcp", json_response=..., stateless_http=..., transport_security=..., host=...)`, que devolve um app Starlette montável no FastAPI. `run(transport="stdio" | "sse" | "streamable-http")`.
- Exceções ficam em `mcp.server.mcpserver.exceptions` (`ToolError` e outras). O cliente stdio é `mcp.client.stdio.stdio_client` com `StdioServerParameters`.

## ChromaDB 1.5.9

- **Fonte:** [V-run] `chromadb==1.5.9` ([PyPI](https://pypi.org/project/chromadb/1.5.9/); [chroma-core/chroma](https://github.com/chroma-core/chroma), Apache-2.0).
- Cliente: `chromadb.PersistentClient(path=..., settings=Settings(anonymized_telemetry=False))`.
- **Distância cosseno:** `client.get_or_create_collection(name, configuration={"hnsw": {"space": "cosine"}}, embedding_function=None)`. A chave antiga `metadata={"hnsw:space": "cosine"}` não é usada.
- Nomes de coleção: 3 a 512 caracteres de `[a-zA-Z0-9._-]`. O nome `chunks__hash384__v1` é válido.
- Filtros compostos usam `where={"$and": [{...}, {...}]}`. Um `where` com uma única chave não aceita `$and` de um item só.
- Os embeddings são sempre calculados pelo `Embedder` do `memkeep` (`embedding_function=None`), para controlar os prefixos do e5 e o cache.

## detect-secrets 1.5.0

- **Fonte:** [V-run] `detect-secrets==1.5.0` ([PyPI](https://pypi.org/project/detect-secrets/1.5.0/); [Yelp/detect-secrets](https://github.com/Yelp/detect-secrets), Apache-2.0).
- API por linha: `plugin.analyze_line(filename=..., line=..., line_number=...)` devolve um conjunto de `PotentialSecret`, cada um com `.secret_value` e `.type`.
- Plugins usados (`redact/entropy.py`): `Base64HighEntropyString(limit=4.5)`, `HexHighEntropyString(limit=3.0)` e `KeywordDetector()`.
- A API não devolve a posição do segredo na linha. O adaptador localiza `.secret_value` na linha para obter o intervalo.

## `cwd` do servidor MCP stdio

| CLI | Comportamento | Fonte |
|---|---|---|
| Codex | Usa `cwd` da config do servidor. Sem ele, usa o diretório de trabalho do runtime da sessão (`LocalStdioServerLauncher::new(runtime_context.local_process_cwd())`, com `command.current_dir(&cwd)`) | [V-src] [`codex-rs/rmcp-client/src/stdio_server_launcher.rs`](https://github.com/openai/codex/blob/91a93b32ab8c5912135977df3d06accf9bd0258f/codex-rs/rmcp-client/src/stdio_server_launcher.rs) (linhas 342–351 e 467–486) e [`codex-rs/codex-mcp/src/rmcp_client.rs`](https://github.com/openai/codex/blob/91a93b32ab8c5912135977df3d06accf9bd0258f/codex-rs/codex-mcp/src/rmcp_client.rs) (linha 1684) |
| Gemini CLI | `new StdioClientTransport({command, args, env, cwd: mcpServerConfig.cwd})`. Sem `cwd` na config, o processo filho herda o diretório do `gemini`, que é o diretório onde a CLI foi aberta | [V-src] [`packages/core/src/tools/mcp-client.ts`](https://github.com/google-gemini/gemini-cli/blob/1ae374fd57f77d95d0860c506b7e0c235cc0e085/packages/core/src/tools/mcp-client.ts) (linhas 2617–2623) |
| Claude Code | O processo do servidor MCP stdio nasce com o mesmo `cwd` do processo do Claude Code, ou seja, o diretório do projeto | [V-run] Observado nesta máquina (Windows 11, extensão VS Code, 2.1.x) comparando o `cwd` dos processos filhos MCP com o do processo pai (`psutil`), em duas sessões: 3 de 3 iguais. Código fechado, sem fonte |
| Antigravity | Não verificado (código fechado e IDE, não CLI) | — |

**Consequência de design:** a ordem de resolução do repositório do PRD (seção 5.7) continua válida: `repo` explícito → `cwd` explícito → *roots* do cliente MCP → `os.getcwd()` do processo shim → erro `REPO_AMBIGUOUS`. O último passo é confiável para Claude Code, Codex e Gemini CLI quando a config do servidor não define `cwd`. Quem define `cwd` fixo na config (por exemplo, o diretório do `memkeep`) deve passar `repo`/`cwd` nas chamadas.

**Ainda não verificado:** se cada CLI expõe *roots* MCP. Isso fica para a Fase 1, com o shim real registrado; o fallback para `os.getcwd()` cobre a ausência.

## Nomes de tool MCP por agente (anti-eco)

| Agente | Padrão | Fonte |
|---|---|---|
| Claude Code | `mcp__<server>__<tool>` | [V-local] |
| Codex | `mcp__<server>__<tool>` | [V-src] `codex-rs/codex-mcp/src/tools.rs` (linhas 24 e 266) |
| Gemini CLI | `mcp_<server>_<tool>` | [V-src] `packages/core/src/tools/mcp-tool.ts` (linhas 32–49) |
| Antigravity | `mcp_<server>_<tool>` | [V-local] |

O padrão padrão do anti-eco (`ingest.antiecho_pattern`) cobre as duas formas para o servidor `memkeep`.
